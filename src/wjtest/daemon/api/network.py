"""A VM's network (netwatch.py: the VM page's Network tab)."""

from __future__ import annotations

import asyncio
import contextlib

from aiohttp import web

from ...catalog import guests
from ... import util
from ..server import API, Caller, Daemon, Helpers, Refused, caller, header_name, may_input, request_client, run_terminal


class Routes:
    """This section's routes (handlers as methods), for daemon d; h: make_app's checks, and
    the helpers sections share."""

    def __init__(self, d: Daemon, h: Helpers) -> None:
        self.d, self.h = d, h
        self.need_owner, self.loop_run = self.h.need_owner, self.h.loop_run
        self.instance = self.h.later('instance')   # instances.py's
        self.d.net_watcher = self.net_watch

    def register(self, r: web.RouteTableDef) -> None:
        """Its routes on r, in the order they match in."""
        r.get(API + "/instances/{guest}/{inst}/net")(self.net_get)
        r.post(API + "/instances/{guest}/{inst}/net/mark")(self.net_mark)
        r.get(API + "/instances/{guest}/{inst}/net/ranges")(self.net_ranges)
        r.post(API + "/instances/{guest}/{inst}/net/{action:watch|unwatch|record|unrecord}")(self.net_action)
        r.get(API + "/instances/{guest}/{inst}/net/recordings/{name}")(self.net_recording)
        r.delete(API + "/instances/{guest}/{inst}/net/recordings/{name}")(self.net_recording_delete)
        r.get(API + "/instances/{guest}/{inst}/console")(self.console)
        r.get(API + "/instances/{guest}/{inst}/terminal")(self.terminal)
        r.get(API + "/instances/{guest}/{inst}/terminals")(self.terminals)
        r.get(API + "/guest-key")(self.guest_key)
        r.get(API + "/guest-keys")(self.guest_keys)


    # -- a VM's network (netwatch.py: the VM page's Network tab) --
    def net_vm(self, request) -> tuple[guests.Guest, Caller]:
        g = self.instance(request)
        c = self.need_owner(request, g, self.d.leases.by_ref(g.ref))
        if g.physical:
            raise Refused(f"{g.ref}'s network can't be watched (VMs only)")
        return g, c

    def net_capture(self, g: guests.Guest):
        """Where the VM's packets are captured: QEMU's filters; a macOS VM's from wjtest-vz with
        its network blocked, else from the host's NAT bridge (wjtest-netcap)."""
        from ...network import netwatch
        from ...providers import qemu
        if g.macos and qemu.network_of(g):
            return netwatch.HostCapture(g.instance_meta().get("mac") or "", g.instance / "control.sock")
        if g.macos:
            return netwatch.VzCapture(g.instance / "control.sock")
        return netwatch.QemuCapture(str(g.qmp))

    def net_profile(self, g: guests.Guest):
        """The VM's network as the watcher reads it: slirp's, or a macOS VM's (by its MAC)."""
        from ...network import netwatch
        if not g.macos:
            return netwatch.SLIRP
        from ...providers import qemu
        # On Apple's NAT its gateway is the host and the DNS server (the bridge's address).
        gw = netwatch.nat_bridge()[1] if qemu.network_of(g) else ""
        with contextlib.suppress(ValueError, TypeError):
            return netwatch.Net(host=[gw] if gw else (), dns=[gw] if gw else (),
                                guest_mac=netwatch.mac_bytes(g.instance_meta().get("mac") or ""))
        return netwatch.Net()

    def net_pid(self, g: guests.Guest) -> int | None:
        with contextlib.suppress(OSError, ValueError):
            return int(g.pid_file.read_text().strip())
        return None

    def net_state(self, g: guests.Guest, since: str | None = None) -> dict:
        from ...network import netwatch
        from ...providers import qemu
        running = self.d._running(g)
        w = self.d.netwatch.get(g.ref)
        if w is not None and running and w.pid != self.net_pid(g):
            w.stop()                              # from a run before this one
            del self.d.netwatch[g.ref]
            w = None
        folder = g.instance / "net"
        rec = self.d.netrec.get(g.ref)
        recording = rec if rec and running and netwatch.recording_now(self.net_capture(g)) else None
        return {"running": running, "network": qemu.network_of(g),
                "booted": g.pid_file.stat().st_mtime if running and g.pid_file.exists() else None,
                **(self.net_summary(w, since) if w else {"watching": False, "flows": [], "lookups": [], "packets": 0}),
                "recording": recording, "recordings": netwatch.recordings(folder) if folder.is_dir() else []}

    def net_summary(self, w, since: str | None) -> dict:
        try:
            return w.summary(since)
        except KeyError:
            raise Refused(f"no mark {since} (watching started again since: the VM restarted?)") from None

    def net_watch(self, g: guests.Guest):
        """The VM's watcher, started when it has none (or one from an earlier run)."""
        from ...network import netwatch
        w = self.d.netwatch.get(g.ref)
        if w is None or not w.running or w.pid != self.net_pid(g):
            if w is not None and w.proclog and w.proclog.windows and w.pid == self.net_pid(g):
                w.proclog.restored.wait(30)       # the last trace's setting back first, or it would end the new one
            m = g.instance_meta()
            fwd = [int(f[1]) for f in m.get("forwards") or [] if len(f) > 1 and str(f[1]).isdigit()]
            # Which process made each connection, traced inside the guest over SSH.
            proclog = None
            if g.os in ("linux", "windows") or g.macos:
                from ...providers.qemu import VM, ssh_env
                vm = VM(g, self.d.layout)
                # Linux and macOS with a terminal (bpftrace, tcpdump end with it); Windows'
                # PowerShell ends on its own when a write to the closed connection fails.
                tty = "" if g.windows else "-tt"
                proclog = netwatch.ProcLog(lambda cmd: vm.argv(cmd, tty, ("-o", "ServerAliveInterval=15")), ssh_env(),
                                           windows=g.windows, macos=g.macos)
            # Watched from boot (Start's checkbox): kept up while it runs, looked at or not.
            lease = self.d.leases.by_ref(g.ref)
            idle = None if lease and lease.info.get("netwatch") else netwatch.IDLE
            w = netwatch.Watcher(self.net_capture(g), g.instance / "net", self.net_pid(g), fwd, idle=idle,
                                 booted=g.pid_file.stat().st_mtime if g.pid_file.exists() else None, proclog=proclog,
                                 net=self.net_profile(g))
            w.start()
            self.d.netwatch[g.ref] = w
        return w

    async def net_get(self, request):
        """What the VM's network watcher has seen: {watching, since, packets, flows: [per
        destination], lookups: [DNS], recording, recordings}; ?since=<mark>: only what came
        after the mark (POST …/net/mark)."""
        g, _ = self.net_vm(request)
        since = request.query.get("since") or None
        return web.json_response(await self.loop_run().run_in_executor(None, self.net_state, g, since))

    async def net_mark(self, request):
        """Watches the running VM's network (if not yet) and marks now: {mark}, for GET
        …/net?since=<mark> later (what a check run did, say)."""
        from ...providers import qemu
        g, _ = self.net_vm(request)
        if not self.d._running(g):
            raise Refused(f"{g.ref} isn't running")
        try:
            mark = await self.loop_run().run_in_executor(None, lambda: self.net_watch(g).mark())
        except (RuntimeError, OSError) as e:
            raise Refused(f"{g.ref}: {e}") from None
        return web.json_response({"mark": mark, "network": qemu.network_of(g)})

    async def net_ranges(self, request):
        """?marks=a:b,c:d: what happened between each pair of marks (each check's, from its start
        to its end), in one answer: [summary or null]."""
        g, _ = self.net_vm(request)
        w = self.d.netwatch.get(g.ref)
        pairs = [tuple(p.split(":", 1)) for p in (request.query.get("marks") or "").split(",") if ":" in p]
        if not w:
            raise Refused(f"{g.ref}'s network isn't watched")
        if len(pairs) > 200:
            raise Refused("at most 200 pairs")
        return web.json_response(await self.loop_run().run_in_executor(None, w.ranges, pairs))

    async def net_action(self, request):
        """watch: start watching the running VM's network (headers only, while it runs); unwatch:
        stop. record: whole packets to a pcap file to download; unrecord: stop that."""
        from ...network import netwatch
        g, _ = self.net_vm(request)
        action = request.match_info["action"]
        if not self.d._running(g):
            raise Refused(f"{g.ref} isn't running")
        sock = self.net_capture(g)

        def act():
            if action == "watch":
                self.net_watch(g)
            elif action == "unwatch":
                w = self.d.netwatch.get(g.ref)
                if w:
                    w.stop()
            elif action == "record":
                if not netwatch.recording_now(sock):
                    self.d.netrec[g.ref] = netwatch.start_recording(sock, g.instance / "net")
            elif action == "unrecord":
                with contextlib.suppress(RuntimeError):
                    netwatch.stop_recording(sock)
            return self.net_state(g)
        try:
            return web.json_response(await self.loop_run().run_in_executor(None, act))
        except (RuntimeError, OSError) as e:
            raise Refused(f"{g.ref}: {e}") from None

    async def net_recording(self, request):
        from ...network import netwatch
        g, _ = self.net_vm(request)
        name = request.match_info["name"]
        f = g.instance / "net" / name
        if not netwatch.RECORDING.match(name) or not f.is_file():
            raise web.HTTPNotFound(text=f"no recording {name}")
        return web.FileResponse(f, headers={"Content-Type": "application/vnd.tcpdump.pcap",
                                            "Content-Disposition": f'attachment; filename="{header_name(f"{g.name}-{g.instance_name}-{name}")}"'})

    async def net_recording_delete(self, request):
        from ...network import netwatch
        g, _ = self.net_vm(request)
        name = request.match_info["name"]
        f = g.instance / "net" / name
        if not netwatch.RECORDING.match(name) or not f.is_file():
            raise web.HTTPNotFound(text=f"no recording {name}")
        if self.d._running(g) and self.d.netrec.get(g.ref) == name and netwatch.recording_now(self.net_capture(g)):
            raise Refused("it's still being recorded: stop it first")
        f.unlink()
        return web.json_response({"deleted": name})

    async def console(self, request):
        """The instance's serial console log (the end of it); ?follow=1 keeps sending while it
        runs."""
        g = self.instance(request)
        f = g.console_log
        resp = web.StreamResponse(headers={"Content-Type": "text/plain; charset=utf-8", "Cache-Control": "no-store"})
        await resp.prepare(request)
        pos = max(0, f.stat().st_size - 64000) if f.is_file() else 0
        try:
            while True:
                if f.is_file() and f.stat().st_size > pos:
                    with open(f, "rb") as fh:
                        fh.seek(pos)
                        data = fh.read()
                    pos += len(data)
                    await resp.write(data)
                if not request.query.get("follow") or not self.d._running(g) or self.d.stopping.is_set():
                    break
                await asyncio.sleep(0.5)
            await resp.write_eof()
        except ConnectionResetError:
            pass                    # the page was left (its browser hung up): not an error
        return resp

    async def terminal(self, request):
        """A shell in the guest for the browser (xterm.js): SSH with a terminal, as tester.
        Binary frames carry the bytes both ways; a text frame {"resize": [cols, rows]}
        resizes. Only for who may give the instance input. ?session=: one that outlives the
        page (daemon/terminals.py); never this computer's own shell (transport = "local")."""
        g, c = self._terminal_of(request)
        cwd = request.query.get("cwd") or ""
        if request.query.get("session") and self.d._running(g) and g.conf.get("GUEST_TRANSPORT") != "local":
            return await self.d.terminals.serve(request, f"vm:{g.ref}", c, request_client(request, c).get("agent", ""),
                                                lambda s, stop: run_terminal(s, self.d, g, cwd, stop), cwd)
        ws = web.WebSocketResponse(heartbeat=30)
        await ws.prepare(request)
        if not self.d._running(g):
            await ws.send_bytes(f"{g.ref} is not running\r\n".encode())
            await ws.close()
            return ws
        await run_terminal(ws, self.d, g, cwd)
        return ws

    def _terminal_of(self, request):
        g = self.instance(request)
        c = caller(request)
        if not may_input(c, self.d.leases.by_ref(g.ref)):
            raise web.HTTPForbidden(text=f"{g.ref}: only its lease's holder gets a terminal")
        return g, c

    async def terminals(self, request):
        """Its pinned terminals: [{id, n, pinned, cwd, size}]."""
        g, c = self._terminal_of(request)
        return web.json_response(self.d.terminals.pinned(f"vm:{g.ref}", request_client(request, c).get("agent", "")))

    async def guest_key(self, request):
        """The key the guests trust, for a remote CLI's SSH through the relay. Guests' SSH is
        reachable only from this machine and through the relay, which only a lease's holder
        may open."""
        from ...util import guest_key as key_path
        k = await self.loop_run().run_in_executor(None, key_path, self.d.layout)
        return web.Response(text=k.read_text(), content_type="text/plain", headers={"Cache-Control": "no-store"})

    async def guest_keys(self, request):
        """Every key the guests here may trust (this node's own first; images copied here bring
        theirs: util.guest_keys), for a remote CLI's SSH as /guest-key is."""
        def read():
            return [{"id": k, "private": p.read_text(), "public": util.pub_of(p)}
                    for k, p in util.guest_keys(self.d.layout).items()]
        return web.json_response(await self.loop_run().run_in_executor(None, read), headers={"Cache-Control": "no-store"})


def add(r: web.RouteTableDef, d: Daemon, h: Helpers) -> None:
    """Its routes on r, for daemon d (h: make_app's checks, and helpers sections share)."""
    Routes(d, h).register(r)
