"""The CLI's side of the daemon: HTTP over its Unix socket (stdlib only), starting the
daemon when it isn't running."""

from __future__ import annotations

import contextlib
import http.client
import json
import os
import signal
import socket
import subprocess
import sys
import threading
import time
import functools
from functools import cached_property
from pathlib import Path
from urllib.parse import quote

from . import agents, config, ui, util

API = "/api/v1"
# Left as they are in the client headers: what reads plainly in a project name or command.
SAFE = " /:()@=,.+-_~"


def interrupt_main() -> None:
    """This command stopped as Ctrl+C stops it, from another thread: a real SIGINT where there is
    one (it also ends a wait in a system call, as for a VM's boot), else Python's own."""
    if hasattr(signal, "SIGINT") and os.name == "posix":
        os.kill(os.getpid(), signal.SIGINT)
    else:
        import _thread
        _thread.interrupt_main()


def socket_path(layout: config.Layout) -> Path:
    return layout.state / "wjtestd.sock"


class UnixConnection(http.client.HTTPConnection):
    def __init__(self, path: str, timeout: float | None = 30):
        super().__init__("localhost", timeout=timeout)
        self.path = path

    def connect(self):
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        if self.timeout:
            s.settimeout(self.timeout)
        try:
            s.connect(self.path)
        except (FileNotFoundError, ConnectionRefusedError) as e:
            s.close()
            raise DaemonGone(self.path) from e
        self.sock = s


class TCPConnection(http.client.HTTPConnection):
    """The daemon over 127.0.0.1 (WJTEST_TRANSPORT=tcp, Windows): a refused connection is a
    daemon that isn't there, as for the socket."""

    def connect(self):
        try:
            super().connect()
        except (ConnectionRefusedError, TimeoutError) as e:
            raise DaemonGone(f"127.0.0.1:{self.port}") from e


class DaemonGone(ui.Fatal, ConnectionError):
    """wjtestd doesn't answer on its socket: not running, or stopped or restarted while a
    command waited on it (a ConnectionError too, so `alive()` still sees "not running")."""

    def __init__(self, path: str):
        super().__init__(f"wjtestd isn't answering ({path}): it isn't running, or it stopped or restarted "
                         "meanwhile (wjtest dev reload, a service restart), and what it ran for this command "
                         "stopped with it. wjtest daemon status")


CODES = {"busy": ui.BUSY, "refused": ui.REFUSED}


class DaemonError(Exception):
    """A refusal or an error of wjtestd's: its text keeps the exit status it means (ui.Message),
    also when shown with ui.die(e.args[0])."""

    def __init__(self, status: int, text: str, code: str = ""):
        msg = ui.Message(text)
        msg.code = CODES.get(code, ui.ERROR)
        super().__init__(msg)
        self.status = status
        self.code = msg.code


def cli_origin() -> str:
    """This terminal, for the daemon's job grouping: $WJTEST_SESSION if set, else the
    terminal's device (or the session id without one). Every wjtest command typed in one
    terminal shares it."""
    if os.environ.get("WJTEST_ORIGIN"):
        return os.environ["WJTEST_ORIGIN"]   # a run the daemon started: the UI tab that asked
    if os.environ.get("WJTEST_SESSION"):
        return "cli:" + os.environ["WJTEST_SESSION"]
    if sys.platform == "win32":
        # No terminal devices: the shell this command was typed in (the parent process).
        return f"cli:shell {os.getppid()}"
    for fd in (0, 1, 2):
        try:
            return "cli:" + os.ttyname(fd).removeprefix("/dev/")
        except OSError:
            continue
    try:
        return f"cli:sid {os.getsid(0)}"
    except OSError:
        return "cli"


def _git(root: Path, *args: str) -> str:
    with contextlib.suppress(OSError, subprocess.SubprocessError):
        r = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, timeout=2)
        if r.returncode == 0:
            return r.stdout.strip()
    return ""


def cli_context() -> dict[str, str]:
    """What this wjtest command is for, shown with its jobs in the UI: the project here (its
    wjtest.toml name, else the git repository's directory; and the branch) and the command
    as typed. A run wjtestd started ($WJTEST_ORIGIN_PROJECT): its project as the run records
    it, so its leases show with it (its folder here is wjtestd's, no project's)."""
    out = {}
    if os.environ.get("WJTEST_ORIGIN_PROJECT"):
        out["project"] = os.environ["WJTEST_ORIGIN_PROJECT"]
    else:
        out.update(_here_project())
    if len(sys.argv) > 1:
        # One line (a multi-line command from New run reads as `a; b`, not `ab`).
        out["command"] = " ".join(["wjtest", *sys.argv[1:]]).replace("\r", "").replace("\n", "; ")[:160]
    return out


def _here_project() -> dict[str, str]:
    """The project of the folder this command runs in: {"project": name}, or {}."""
    out = {}
    with contextlib.suppress(Exception):     # ui.die on a broken wjtest.toml: not our concern here
        from . import project
        p = project.find()
        root = p.root if p else None
        name = p.name if p else ""
        if not p:
            top = _git(Path.cwd(), "rev-parse", "--show-toplevel")
            if top:
                root, name = Path(top), Path(top).name
        if root:
            branch = _git(root, "rev-parse", "--abbrev-ref", "HEAD")
            if branch and branch != "HEAD":
                name += f" ({branch})"
            out["project"] = name
    return out


@functools.cache
def _agent_process() -> tuple[int, str] | None:
    """The agent program's process (agents.program_process), once for this command."""
    return agents.program_process()


class Client:
    def __init__(self, layout: config.Layout, origin: str | None = None):
        self.layout = layout
        self.sock = util.short_sock(socket_path(layout))   # as the daemon binds it
        self.tcp = config.local_transport() == "tcp"       # Windows: 127.0.0.1 and ui.json's token
        # A terminal's wjtest says where it runs and what for; the tray (origin given) doesn't.
        self.origin = origin or cli_origin()
        self.own_origin = origin is not None

    @cached_property
    def context(self) -> dict[str, str]:
        return {} if self.own_origin else cli_context()

    def client_headers(self) -> dict[str, str]:
        """X-Wjtest-Origin/-Project/-Command, percent-encoded (headers are Latin-1 only)."""
        h = {"X-Wjtest-Origin": quote(self.origin, safe=SAFE)}
        for k, v in self.context.items():
            h[f"X-Wjtest-{k.title()}"] = quote(v, safe=SAFE)
        if not self.own_origin and (agent := agents.current()):
            h["X-Wjtest-Agent"] = quote(agent, safe=SAFE)
            # Where it runs, for the Agents page: this command's folder, and the agent program's
            # process (its pid and start time), which wjtestd reads where it started and whether it runs.
            with contextlib.suppress(OSError):
                h["X-Wjtest-Cwd"] = quote(os.getcwd()[:300], safe=SAFE)
            if proc := _agent_process():
                h["X-Wjtest-Agent-Process"] = quote(f"{proc[0]}:{proc[1]}", safe=SAFE)
        return h

    def endpoint(self) -> tuple[int, str]:
        """TCP: the daemon's port and token (state/ui.json, read each time: a restarted daemon
        may have another port)."""
        info = self.layout.state / "ui.json"
        try:
            d = json.loads(info.read_text())
            return int(d["port"]), str(d["token"])
        except (OSError, ValueError, KeyError) as e:
            raise DaemonGone(str(info)) from e

    def connection(self, timeout: float | None) -> tuple[http.client.HTTPConnection, dict[str, str]]:
        """A connection to the daemon and the headers it needs: the socket, or 127.0.0.1 with
        the token."""
        if not self.tcp:
            return UnixConnection(self.sock, timeout=timeout), {}
        port, token = self.endpoint()
        return TCPConnection("127.0.0.1", port, timeout=timeout), {"Authorization": f"Bearer {token}"}

    def aio(self):
        """For aiohttp: (connector, base URL, headers)."""
        import aiohttp
        if not self.tcp:
            return aiohttp.UnixConnector(path=self.sock), "http://wjtestd", {}
        port, token = self.endpoint()
        return aiohttp.TCPConnector(), f"http://127.0.0.1:{port}", {"Authorization": f"Bearer {token}"}

    def alive(self) -> bool:
        try:
            self.request("GET", "/info", timeout=3)
            return True
        except (OSError, DaemonError):
            return False

    def request(self, method: str, path: str, body=None, timeout: float | None = 60, quiet: bool = False):
        """quiet: a failure here is expected (asked while something starts again): not kept
        as an error by the daemon."""
        conn, auth = self.connection(timeout)
        raw = isinstance(body, bytes)   # a run's output (POST /runs/<id>/log): sent as it is
        data = body if raw else json.dumps(body).encode() if body is not None else None
        headers = {**self.client_headers(), **auth}
        if quiet:
            headers["X-Wjtest-Quiet"] = "1"
        if data is not None:
            headers["Content-Type"] = "application/octet-stream" if raw else "application/json"
        conn.request(method, API + path, body=data, headers=headers)
        resp = conn.getresponse()
        raw = resp.read()
        conn.close()
        self.last_headers = {k.lower(): v for k, v in resp.getheaders()}
        if resp.status >= 400:
            raise DaemonError(resp.status, raw.decode(errors="replace").strip(), resp.getheader("X-Wjtest-Code", ""))
        ctype = resp.getheader("Content-Type", "")
        return json.loads(raw) if "json" in ctype else raw

    def stream(self, path: str):
        """Yields chunks of a streaming response (a job's log)."""
        conn, auth = self.connection(None)
        conn.request("GET", API + path, headers={**self.client_headers(), **auth})
        resp = conn.getresponse()
        if resp.status >= 400:
            raise DaemonError(resp.status, resp.read().decode(errors="replace"))
        try:
            while True:
                chunk = resp.read1(65536)
                if not chunk:
                    break
                yield chunk
        finally:
            conn.close()

    # ---- the daemon process ----------------------------------------------------------------
    def start_daemon(self, quiet: bool = False) -> None:
        if self.alive():
            return
        log = self.layout.state / "wjtestd.log"
        self.layout.init()
        if not quiet:
            ui.log("starting wjtestd")
        offset = log.stat().st_size if log.exists() else 0
        with open(log, "ab") as f:
            # WJTEST_PYTHON: the tray runs with another interpreter; the daemon needs wjtest's.
            py = os.environ.get("WJTEST_PYTHON") or sys.executable
            from .host import hostos
            hostos.popen_detached([py, "-m", "wjtest", "daemon", "run"], daemon=True, stdout=f,
                                  stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, cwd=str(self.layout.root))
        for _ in range(250):   # it may wait for a stopping daemon's lock (serve)
            time.sleep(0.1)
            if self.alive():
                return
        from .host.diagnose import diagnose, log_tail
        tail = log_tail(log, offset, lines=15)
        hint = diagnose(log_tail(log, offset), py)
        ui.die(f"wjtestd did not start. The end of its log ({log}):\n{tail}" + (f"\n\n{hint}" if hint else ""))

    def ensure(self) -> Client:
        if not self.alive():
            self.start_daemon()
        return self

    # ---- jobs ------------------------------------------------------------------------------
    def run_job(self, argv: list[str], force: bool = False) -> int:
        """Runs an infrastructure command in the daemon, showing its output here; returns its
        exit status."""
        try:
            job = self.request("POST", "/jobs", {"argv": argv, "env": dict(os.environ), "force": force})
        except DaemonError as e:
            ui.die(e.args[0])
        return self.follow(job)

    # ---- holds and relays (aiohttp: the CLI runs in wjtest's own environment) ---------------
    @contextlib.contextmanager
    def hold(self, paths: list[str], label: str):
        """Holds instances (/instances/<g>/<i>/hold) or container leases (/containers/<t>/hold)
        while the block runs. The daemon ends a hold when its connection closes, so a CLI that
        dies leaves nothing held."""
        import asyncio
        from urllib.parse import quote

        import aiohttp

        from . import progress
        from .run.core import current_run
        run_id = current_run()    # taken inside a recorded run (wjtest test): the hold names it
        loop = asyncio.new_event_loop()
        ready = threading.Event()
        state: dict = {"error": None}
        taken: set = set()        # the paths held at least once
        stop = asyncio.Event()
        sockets: list = []        # progress.report() sends on these
        by_path: dict = {}        # ... or on one of them (wjtest test's containers: each target's own)

        async def once(session, path, first: bool) -> bool:
            """One connection, until the block ends (True) or it's lost (False)."""
            base = conn_base["base"]
            sep = "&" if "?" in path else "?"
            run_q = f"&run={quote(run_id)}" if run_id else ""
            async with session.ws_connect(f"{base}{API}{path}{sep}label={quote(label)}{run_q}", heartbeat=20) as ws:
                sockets.append(ws)
                by_path[path] = ws
                stopped = asyncio.ensure_future(stop.wait())
                try:
                    # Read all along, held too: reading is what answers wjtestd's pings, and one
                    # that doesn't answer is taken for dead (its hold let go) within 30 s.
                    while True:
                        got = asyncio.ensure_future(ws.receive())
                        await asyncio.wait({got, stopped}, return_when=asyncio.FIRST_COMPLETED)
                        if not got.done():
                            got.cancel()
                            return True
                        msg = got.result()
                        if msg.type != aiohttp.WSMsgType.TEXT:
                            return stop.is_set()
                        m = json.loads(msg.data)
                        if m.get("waiting"):
                            ui.log(f"waiting: {m['waiting']}")
                        elif m.get("cancel"):
                            # Cancelled in the UI (a layer's build): stopped as with Ctrl+C, which a
                            # build answers by stopping its VM and keeping what it made as .failed.
                            ui.warn(f"cancelled by {m['cancel']} (wjtest's UI): stopping")
                            interrupt_main()
                        elif m.get("error"):
                            if first and path not in taken:
                                state["error"] = m["error"]
                                ready.set()
                                return True
                            return False
                        elif m.get("held"):
                            taken.add(path)
                            if len(taken) == len(paths):
                                ready.set()
                finally:
                    stopped.cancel()
                    sockets.remove(ws)

        async def one(session, path):
            if await once(session, path, True):
                return
            if path not in taken:
                state["error"] = state["error"] or f"wjtestd ended the hold of {path} before it began"
                ready.set()
                return
            # Lost while held (wjtestd restarted, a node out of reach): taken again when it answers.
            ui.warn("lost the connection to wjtestd: connecting again")
            while not stop.is_set():
                with contextlib.suppress(Exception):
                    if await once(session, path, False):
                        return
                with contextlib.suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(stop.wait(), 2)

        conn_base: dict = {}

        async def main():
            conn, conn_base["base"], auth = self.aio()
            async with aiohttp.ClientSession(connector=conn, headers={**self.client_headers(), **auth}) as session:
                tasks = [asyncio.ensure_future(one(session, p)) for p in paths]
                done, _ = await asyncio.wait(tasks, return_when=asyncio.ALL_COMPLETED)
                for t in done:
                    if t.exception() and not state["error"]:
                        state["error"] = str(t.exception())
                ready.set()

        def run():
            asyncio.set_event_loop(loop)
            try:
                loop.run_until_complete(main())
            except Exception as e:  # noqa: BLE001 (no daemon to reach, say): told, not waited on forever
                state["error"] = state["error"] or str(e)
                ready.set()

        th = threading.Thread(target=run, daemon=True)
        th.start()
        ready.wait()
        if state["error"]:
            loop.call_soon_threadsafe(stop.set)
            th.join(5)
            ui.die(state["error"])
        progress.attach(loop, sockets, by_path)
        try:
            yield
        finally:
            progress.detach(loop)
            loop.call_soon_threadsafe(stop.set)
            th.join(10)

    def relay(self, ref: str) -> int:
        """stdin/stdout to an instance's SSH through the daemon: SSH's ProxyCommand."""
        import asyncio

        import aiohttp

        from .catalog import guests
        from .sharing import nodes
        node, local = nodes.split(ref, self.layout)
        name, inst = guests.split_ref(local)
        prefix = f"/nodes/{node}" if node else ""

        async def main() -> int:
            loop = asyncio.get_running_loop()
            reader = asyncio.StreamReader()
            await loop.connect_read_pipe(lambda: asyncio.StreamReaderProtocol(reader), sys.stdin)
            out = sys.stdout.buffer
            conn, base, auth = self.aio()
            async with aiohttp.ClientSession(connector=conn, headers={**self.client_headers(), **auth}) as session:
                try:
                    ws = await session.ws_connect(f"{base}{API}{prefix}/instances/{name}/{inst}/ssh",
                                                  max_msg_size=0)
                except aiohttp.WSServerHandshakeError as e:
                    print(f"wjtest relay {ref}: {e.status} {e.message}", file=sys.stderr)
                    return 1

                async def up():
                    while True:
                        data = await reader.read(65536)
                        if not data:
                            break
                        await ws.send_bytes(data)

                async def down():
                    async for msg in ws:
                        if msg.type != aiohttp.WSMsgType.BINARY:
                            break
                        out.write(msg.data)
                        out.flush()
                tasks = [asyncio.ensure_future(up()), asyncio.ensure_future(down())]
                await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                for t in tasks:
                    t.cancel()
                await ws.close()
            return 0
        return asyncio.run(main())

    def follow(self, job: dict, prefix: str = "") -> int:
        """Shows a job's output until it ends; prefix: /nodes/<node> for a job on a node."""
        jid = job["id"]
        shown_note = ""
        cancelled = False

        def on_int(*_):
            nonlocal cancelled
            if cancelled:
                raise KeyboardInterrupt
            cancelled = True
            ui.warn(f"stopping {jid} (Ctrl+C again to leave it running)")
            try:
                self.request("DELETE", f"{prefix}/jobs/{jid}")
            except (OSError, DaemonError):
                pass
        # Only the main thread may (a run builds its environment in one of its own, and handles Ctrl+C itself).
        main = threading.current_thread() is threading.main_thread()
        old = signal.signal(signal.SIGINT, on_int) if main else None
        try:
            while True:
                j = self.request("GET", f"{prefix}/jobs/{jid}")
                if j["state"] != "queued":
                    break
                if j.get("note") and j["note"] != shown_note:
                    shown_note = j["note"]
                    ui.log(f"{jid}: {shown_note}")
                time.sleep(0.5)
            out = sys.stdout.buffer
            for chunk in self.stream(f"{prefix}/jobs/{jid}/log?follow=1"):
                out.write(chunk)
                out.flush()
            j = self.request("GET", f"{prefix}/jobs/{jid}")
            ui.emit({"job": jid, "state": j["state"], "rc": j["rc"], "title": j["title"]})
            return int(j["rc"] if j["rc"] is not None else 1)
        except KeyboardInterrupt:
            ui.log(f"{jid} keeps running in wjtestd (wjtest jobs, or the UI)")
            return 130
        finally:
            if main:
                signal.signal(signal.SIGINT, old)
