"""Terminals: on this computer, in VMs and containers."""

from __future__ import annotations

import contextlib
import os
import subprocess
from pathlib import Path

from aiohttp import web

from ... import agents
from ...containers import containerfs
from ...host import hostos
from ... import util
from ...providers.container import TARGETS as CONTAINER_TARGETS
from .. import server
from ..server import API, CONTAINER_MB, Caller, Daemon, Helpers, Refused, caller, hold_run, run_pty, shell_refusal


class Routes:
    """This section's routes (handlers as methods), for daemon d; h: make_app's checks, and
    the helpers sections share."""

    def __init__(self, d: Daemon, h: Helpers) -> None:
        self.d, self.h = d, h
        self.need_admin, self.loop_run = self.h.need_admin, self.h.loop_run
        self.container_for = self.h.later('container_for')   # named_containers.py's
        self.container_reader = self.h.later('container_reader')   # containers.py's
        self.containers_from = self.h.later('containers_from')   # named_containers.py's
        self.looking = self.h.later('looking')   # disks.py's

    def register(self, r: web.RouteTableDef) -> None:
        """Its routes on r, in the order they match in."""
        r.get(API + "/host/terminal/info")(self.host_terminal_info)
        r.get(API + "/host/terminal")(self.host_terminal)
        r.get(API + "/docker/containers/{name}/terminal")(self.docker_terminal)
        r.post(API + "/docker/containers/{name}/{action:start|stop|restart|pause|unpause}")(self.docker_action)
        r.delete(API + "/docker/containers/{name}")(self.docker_remove)
        r.post(API + "/containers/{target}/stop")(self.container_stop)
        r.get(API + "/containers/{target}/added")(self.container_added)
        r.get(API + "/containers/{target}/hold")(self.container_hold)


    # -- a shell on this computer itself (the UI's "Run in a terminal": install commands) --------
    def host_shell_refusal(self, c: Caller) -> str:
        return shell_refusal(c, str(server.node_config().get("host_terminal", "admins")), self.d.node_name)

    def host_shells(self) -> list[str]:
        """The shells the host terminal offers: the user's own, and inside WSL2 Windows' PowerShell;
        on Windows itself PowerShell (the user's own shell there)."""
        if hostos.WINDOWS:
            return ["powershell"]
        return ["sh"] + (["powershell"] if hostos.wsl() == 2 and Path(hostos.WINDOWS_POWERSHELL).exists() else [])

    def host_can_sudo(self) -> bool:
        """Whether this daemon's user may become root with sudo (its groups say so; the
        password, if any, is asked in the terminal). Windows: an administrator, elevated or able
        to elevate."""
        if hostos.WINDOWS:
            return hostos.windows_admin()[0]
        if os.geteuid() == 0:
            return True
        import grp
        names = set()
        for gid in os.getgroups():
            with contextlib.suppress(KeyError):
                names.add(grp.getgrgid(gid).gr_name)
        return bool(names & {"sudo", "wheel", "admin"})

    async def host_terminal_info(self, request):
        """Whether the caller may open a terminal on this computer, and as whom: {allowed, why,
        user, sudo, shells, cmd}. sudo: the daemon's user may run install commands (else they need an admin
        of this computer)."""
        c = caller(request)
        why = self.host_shell_refusal(c)
        return web.json_response({"allowed": not why, "why": why, "user": self.d.user, "node": self.d.node_name,
                                  "sudo": self.host_can_sudo(), "shells": self.host_shells(),
                                  "cmd": True})            # ?cmd= and ?exit=1 (wjtest term --on <node> -- cmd)

    async def host_terminal(self, request):
        """A login shell on this computer, as the daemon's user, in its home (xterm.js, as a
        VM's terminal): host_shell_refusal says who may. Each one is logged."""
        c = caller(request)
        why = self.host_shell_refusal(c)
        if why:
            raise web.HTTPForbidden(text=why)
        home = str(Path.home())
        argv = util.login_shell()                 # the user's shell; PowerShell on Windows
        powershell = hostos.WINDOWS
        if request.query.get("shell") == "powershell" and not hostos.WINDOWS:
            # Inside WSL2: Windows' own PowerShell, as the Windows user WSL runs for.
            if "powershell" not in self.host_shells():
                raise web.HTTPBadRequest(text="no PowerShell here (only inside WSL2 on Windows)")
            argv, powershell = [hostos.WINDOWS_POWERSHELL, "-NoLogo"], True
        # ?cmd=<line>: that command line instead of a shell (wjtest term --on <node> -- cmd), run
        # by the same shell as a login one would; ?exit=1: its exit code last, as {"exit": n}.
        line = request.query.get("cmd")
        if line is not None:
            if not line.strip() or "\x00" in line:
                raise web.HTTPBadRequest(text="cmd: a command line")
            argv = [*argv, "-Command", line] if powershell else [argv[0], "-l", "-c", line]
        print(f"wjtestd: a terminal on this computer for {c.user}{' from another computer' if c.remote else ''}"
              + (f": {line}" if line is not None else ""), flush=True)
        self.d._emit("host_terminal", {"user": c.user, "remote": c.remote})
        ws = web.WebSocketResponse(heartbeat=30)
        await ws.prepare(request)
        await run_pty(ws, argv, {**os.environ, "TERM": "xterm-256color", "HOME": home}, cwd=home,
                      exit_frame=request.query.get("exit") == "1")
        return ws

    async def docker_terminal(self, request):
        """A shell in a running container for the browser (xterm.js): docker exec on a
        pseudo-terminal, bash where it has it, else sh."""
        self.need_admin(request)
        self.containers_from(request)
        name = request.match_info["name"]
        info = await self.container_for(request, name)
        ws = web.WebSocketResponse(heartbeat=30)
        await ws.prepare(request)
        if not info["running"]:
            await ws.send_bytes(f"{name} is not running\r\n".encode())
            await ws.close()
            return ws
        e = await self.loop_run().run_in_executor(None, util.engine)
        # ?cwd=: a terminal that starts there (Start's /work/<name>).
        cwd = request.query.get("cwd") or ""
        workdir = ["-w", cwd] if cwd.startswith("/") and "\x00" not in cwd else []
        await run_pty(ws, [e, "exec", "-it", *workdir, "-e", "TERM=xterm-256color", name, "sh", "-c",
                           "command -v bash >/dev/null 2>&1 && exec bash -l || exec sh -l"],
                      {**os.environ, "TERM": "xterm-256color"})
        return ws

    async def docker_action(self, request):
        self.need_admin(request)
        self.containers_from(request)
        name, action = request.match_info["name"], request.match_info["action"]
        await self.container_for(request, name)
        e = await self.loop_run().run_in_executor(None, util.engine)
        r = await self.loop_run().run_in_executor(None, lambda: subprocess.run([e, action, name], capture_output=True,
                                                                          text=True, timeout=120))
        if r.returncode != 0:
            raise Refused(r.stderr.strip() or f"could not {action} {name}")
        self.d._emit("container", {"event": action, "name": name})
        return web.json_response({action: name})

    async def docker_remove(self, request):
        """Removes a container (stopping it first): what it wrote goes with it."""
        self.need_admin(request)
        self.containers_from(request)
        name = request.match_info["name"]
        await self.container_for(request, name)
        e = await self.loop_run().run_in_executor(None, util.engine)
        r = await self.loop_run().run_in_executor(None, lambda: subprocess.run([e, "rm", "-f", name], capture_output=True,
                                                                          text=True, timeout=120))
        if r.returncode != 0:
            raise Refused(r.stderr.strip() or f"could not remove {name}")
        agents.gone(self.d.layout, f"container:{name}")
        self.d._emit("container", {"event": "removed", "name": name})
        return web.json_response({"removed": name})

    async def container_stop(self, request):
        """Stops a test run's container (?container=<name>): that target's part of the run
        ends as failed; a --watch run waiting for its viewer is the usual one."""
        self.need_admin(request)
        how, name = await self.container_reader(request)
        if how not in ("running", "container"):        # wjtest's own (container_reader: "container")
            raise Refused("?container=<a running test container>")
        e = await self.loop_run().run_in_executor(None, util.engine)
        r = await self.loop_run().run_in_executor(None, lambda: subprocess.run([e, "rm", "-f", name], capture_output=True, text=True))
        if r.returncode != 0:
            raise Refused(r.stderr.strip() or f"could not stop {name}")
        self.d._emit("container", {"event": "stopped", "name": name})
        return web.json_response({"stopped": name})

    async def container_added(self, request):
        """What a project image adds to the desktop image it was built on: files and packages,
        in a disk diff's shape."""
        how, ref = await self.container_reader(request)
        if how != "image" or ":" not in ref:
            raise Refused("?image=<project image tag>: what a project image adds to its desktop")
        from ...providers.container import base_of_project
        base = await self.loop_run().run_in_executor(None, base_of_project, ref)
        r = await self.looking(lambda: containerfs.diff(self.d.cfs, base["ref"], ref))()
        return web.json_response({**r, "base_note": base["note"]})

    async def container_hold(self, request):
        """A container lease for as long as the CLI's connection is open (wjtest test)."""
        t = request.match_info["target"]
        if t not in CONTAINER_TARGETS:
            raise web.HTTPNotFound(text=f"no container target {t}")
        if caller(request).remote:
            raise web.HTTPForbidden(text="containers run on the local computer only")
        ws = web.WebSocketResponse(heartbeat=20)
        await ws.prepare(request)
        lease, ev = self.d.leases.request(f"container:{t}", self.d.user, mem_mb=CONTAINER_MB, idle_s=None, max_s=None)
        self.d._lease_events(ev)
        try:
            await self.d.hold(ws, f"container:{t}#{lease.id}", t, request.query.get("label") or "test", lease=lease,
                         run=hold_run(request))
        finally:
            self.d._lease_events(self.d.leases.release(lease, "run ended"))
            await ws.close()
        return ws


def add(r: web.RouteTableDef, d: Daemon, h: Helpers) -> None:
    """Its routes on r, for daemon d (h: make_app's checks, and helpers sections share)."""
    Routes(d, h).register(r)
