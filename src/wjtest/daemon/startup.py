"""Starting the daemon: the lock, its listeners, ui.json, the scheduler and the rest, and
whether one answers already (serve, take_lock, answers)."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import signal
import socket
import sys
import time

from aiohttp import web

from .. import __version__, agents, config
from ..containers import containerfs
from ..host import hostos
from ..sharing import identity
from .. import util
from . import lan, pools
from .common import API, ENROL_PORT, LISTEN_PORT, RESTART_EXIT, Refused
from .server import Daemon, bound_port, make_app, socket_path, ui_info_path


async def start_network(d: Daemon, runner: web.AppRunner) -> None:
    """The network listener: mutual TLS, paired computers only; and the pairing port beside
    it when something needs it (enrolment_needed: visible, a pairing code, a request)."""
    host, port = identity.split_address(d.listen, LISTEN_PORT)
    site = web.TCPSite(runner, host or None, port, ssl_context=d.tls.front)
    await site.start()
    d.network_site = site
    d.listen_port = bound_port(site) or port
    if not d.enrolment_needed():
        return
    try:
        await d.open_enrolment()
    except Refused as e:             # its port taken: pairing waits, the rest works
        print(f"wjtestd: no pairing port: {e}", flush=True)


def answers(layout: config.Layout) -> bool:
    """Whether a wjtestd answers for this WJTEST_HOME on the local transport: its socket, or
    over TCP its UI port with its token (an authenticated request: a stale ui.json's port may
    be someone else's now)."""
    if config.local_transport() == "tcp":
        import http.client
        with contextlib.suppress(OSError, ValueError, KeyError, http.client.HTTPException):
            info = json.loads(ui_info_path(layout).read_text())
            c = http.client.HTTPConnection("127.0.0.1", int(info["port"]), timeout=2)
            c.request("GET", API + "/info", headers={"Authorization": f"Bearer {info['token']}"})
            ok = c.getresponse().status == 200
            c.close()
            return ok
        return False
    with contextlib.suppress(OSError), socket.socket(socket.AF_UNIX) as s:
        s.settimeout(2)
        s.connect(util.short_sock(socket_path(layout)))
        return True
    return False


def where_local(layout: config.Layout) -> str:
    """Where this computer's own clients reach the daemon, for messages."""
    if config.local_transport() == "tcp":
        return f"127.0.0.1, port and token in {ui_info_path(layout)}"
    return str(socket_path(layout))


async def take_lock(layout: config.Layout, wait_s: float = 20):
    """One wjtestd per WJTEST_HOME: a lock it holds until its process ends. A daemon still
    shutting down (closing its connections) holds it a little longer; a new one waits for it
    rather than running beside it."""
    layout.state.mkdir(parents=True, exist_ok=True)
    lock = layout.state / "wjtestd.lock"
    deadline = time.time() + wait_s
    while True:
        try:
            f = util.lock_file(lock)                    # flock, or msvcrt.locking on Windows
            f.seek(0)
            f.truncate()
            f.write(f"{os.getpid()}\n")
            f.flush()
            return f
        except OSError:
            if answers(layout):
                raise SystemExit(f"wjtestd already runs ({where_local(layout)})") from None
            if time.time() > deadline:
                pid = ""
                with contextlib.suppress(OSError):
                    pid = lock.read_text().strip()
                raise SystemExit(f"another wjtestd (pid {pid or '?'}) holds {lock} "
                                 "and doesn't answer; stop it, or wait until it has stopped") from None
            await asyncio.sleep(0.2)


async def serve(layout: config.Layout, *, ui: bool = True) -> None:
    agents.forget_environment(os.environ)      # started by an agent or not, it's nobody's
    lock = await take_lock(layout)
    pools.install(asyncio.get_running_loop())
    d = Daemon(layout)
    tcp = config.local_transport() == "tcp"
    sock = socket_path(layout)
    sock_ino = None
    if not tcp and sock.exists():
        sock.unlink()                            # stale: the lock says no other wjtestd runs
    d.reconcile()
    app = make_app(d)
    # Stopping doesn't wait long for open connections (the UI's event streams, relays).
    runner = web.AppRunner(app, access_log=None, shutdown_timeout=3)
    await runner.setup()
    if not tcp:
        old = os.umask(0o077)
        try:
            # Through a short link when WJTEST_HOME is deep (macOS's $TMPDIR is): clients connect the same way.
            await web.UnixSite(runner, util.short_sock(sock)).start()
        finally:
            os.umask(old)
        sock_ino = sock.stat().st_ino
    d.runner = runner
    if ui and d.lan.enabled:
        try:
            await d.start_lan()
        except OSError as e:
            print(f"wjtestd: the web UI on the local network couldn't listen on port {d.lan.port}: {e}", flush=True)
    if ui or tcp:
        # The UI's listener; over TCP (Windows) also how this computer's own clients reach the
        # daemon, with the token in ui.json: started even without the UI.
        port = d.ui_port
        # Past a taken UI port, never onto wjtest's network ports: a second wjtestd on a node's
        # machine took 7312 and the node then couldn't open its enrolment port.
        reserved = {LISTEN_PORT, ENROL_PORT, d.enrol_port, d.listen_port, lan.LAN_PORT, d.lan.port} - {port}
        for cand in (c for c in range(port, port + 30) if c not in reserved):
            try:
                site = web.TCPSite(runner, "127.0.0.1", cand)
                await site.start()
                # Port 0 (tests): the one the system gave, which clients and the Host check need.
                d.ui_port = cand or site._server.sockets[0].getsockname()[1]
                break
            except OSError:
                continue
        else:
            # Never a ui.json naming a port this daemon doesn't hold: clients would send its
            # token to whatever does.
            raise SystemExit(f"wjtestd: no free port for the UI from {port} to {port + 29} "
                             "([node] ui_port or WJTEST_UI_PORT for another)")
        info = ui_info_path(layout)
        # Private from the start (0600 as it's made, not after): it holds the token.
        tmp = info.with_suffix(".tmp")
        tmp.unlink(missing_ok=True)
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as fh:
            fh.write(json.dumps({"port": d.ui_port, "token": d.token, "pid": os.getpid()}))
        util.make_private(tmp)                   # Windows: its ACL
        os.replace(tmp, info)
    listening = ""
    if d.listen:
        await start_network(d, runner)
        (layout.state / "request-window").unlink(missing_ok=True)     # an older node install's
        host = identity.split_address(d.listen, LISTEN_PORT)[0]
        listening = f", network on {identity.join_address(host or '*', d.listen_port)} (mutual TLS, " \
                    f"{len(d.paired.computers)} paired)"
    loop = asyncio.get_event_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, d.stopping.set)
        except NotImplementedError:      # Windows' event loop has none: Python's own handler
            signal.signal(sig, lambda *_: loop.call_soon_threadsafe(d.stopping.set))
    print(f"wjtestd {__version__}: {where_local(layout)}" + (f", UI on http://127.0.0.1:{d.ui_port}/" if ui else "") + listening
          + (f", local network UI on https://*:{d.lan_port}/ (paired browsers)" if d.lan_port else ""), flush=True)
    print(f"  this daemon's certificate: {identity.show_fp(d.identity.fingerprint)}", flush=True)
    sched = asyncio.ensure_future(d.scheduler())
    cevents = asyncio.ensure_future(d.container_events())
    # The Docker listing made once now: the first page that asks for it gets it at once.
    warm = asyncio.ensure_future(d.containers_now())
    warm.add_done_callback(lambda f: f.exception() if not f.cancelled() else None)
    asyncio.get_running_loop().run_in_executor(None, containerfs.leftovers)
    beats = asyncio.ensure_future(d.remote.heartbeats())
    watching = asyncio.ensure_future(d.remote.watching())
    sampling = asyncio.ensure_future(d.status.sampling())

    def tray_default():
        # The tray, on by default where there's a desktop (widgetctl.tray_default).
        from ..desktop import widgetctl
        with contextlib.suppress(Exception):
            for note in widgetctl.tray_default(layout):
                print(f"wjtestd: {note}", flush=True)
    asyncio.get_running_loop().run_in_executor(None, tray_default)
    with contextlib.suppress(Exception):       # macOS only (nodemac needs pwd)
        from ..sharing import nodemac
        for note in (nodemac.firewall_note(), nodemac.keep_awake()):
            if note:
                print(f"wjtestd: {note}", flush=True)
    # An update switched to (POST /daemon/update): this start confirms it (its watchdog stops).
    from ..sharing import nodeupdate
    for rec in nodeupdate.started(layout):
        print(f"wjtestd: updated from {rec['from']} to {rec['to']}"
              + (f"; the old code is left at {rec['left']} (not this user's to remove)" if rec.get("left") else ""), flush=True)
        d._emit("update", {"from": rec["from"], "to": rec["to"], "sender": rec.get("sender", "")})
    marking = asyncio.ensure_future(d.status.marking())
    await d.stopping.wait()
    sched.cancel()
    sampling.cancel()
    marking.cancel()
    cevents.cancel()
    beats.cancel()
    watching.cancel()
    await d.networks.close()
    await d.ports.close()
    await d.terminals.close()
    d.looks.close_all()
    d.cfs.close_all()
    await d.close_enrolment()
    await d.remote.close()
    for ws in list(d.sockets):
        with contextlib.suppress(Exception):
            await ws.close()
    # Its jobs end with it (nothing would read their output or finish their records).
    with contextlib.suppress(Exception):
        await d.jobs.shutdown()
    await runner.cleanup()
    # Only what is still this daemon's: a daemon started after this one began stopping has
    # its own socket and UI file by now.
    with contextlib.suppress(OSError):
        if sock_ino is not None and sock.stat().st_ino == sock_ino:
            sock.unlink()
    with contextlib.suppress(OSError, ValueError):
        info = ui_info_path(layout)
        if json.loads(info.read_text()).get("pid") == os.getpid():
            info.unlink()
    lock.close()
    if getattr(d, "restart_requested", False):
        # Started again in this same process (its service manager sees nothing stop), with the
        # code now on disk: POST /daemon/restart.
        argv = [sys.executable, *(getattr(sys, "orig_argv", None) or [sys.executable, *sys.argv])[1:]]
        print(f"wjtestd: starting again: {' '.join(argv)}", flush=True)
        sys.stdout.flush()
        if hostos.WINDOWS and os.environ.get("WJTEST_SUPERVISED"):
            # Windows only imitates execv (a new process, this one gone), which a task or a
            # launcher would see as the end: its loop starts wjtestd again on this code instead.
            # os._exit: exactly this code (the CLI would make a SystemExit an error); all is closed.
            sys.stderr.flush()
            os._exit(RESTART_EXIT)
        os.execv(sys.executable, argv)
