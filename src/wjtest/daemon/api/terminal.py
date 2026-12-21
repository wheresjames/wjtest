"""Terminals: on this computer, in VMs and containers."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import secrets
import shlex
import shutil
import subprocess
import time
from pathlib import Path

from aiohttp import web

from ... import agents
from ...containers import containerfs
from ...host import hostos
from ... import util
from ...providers.container import TARGETS as CONTAINER_TARGETS
from .. import server
from ..server import (API, CONTAINER_MB, Caller, Daemon, Helpers, Refused, caller, hold_run, request_client, run_pty,
                      shell_refusal)


def no_new_privileges() -> bool:
    """Whether this process can't gain privileges (systemd's NoNewPrivileges=yes, which `wjtest
    node install`'s service sets): setuid programs (fusermount) can't then do their part."""
    try:
        for line in Path("/proc/self/status").read_text().splitlines():
            if line.startswith("NoNewPrivs:"):
                return line.split()[1] == "1"
    except (OSError, IndexError):
        pass
    return False


async def own_thread(fn, *args) -> None:
    """fn(*args) on a thread of its own, waited for: a folder's cleanup when its terminal ends,
    which the default pool can leave queued behind that terminal's blocking read (until its shell
    has gone)."""
    import threading
    done = asyncio.get_running_loop().create_future()
    loop = asyncio.get_running_loop()

    def go() -> None:
        try:
            fn(*args)
        finally:
            loop.call_soon_threadsafe(lambda: done.done() or done.set_result(None))
    threading.Thread(target=go, daemon=True, name="term-folder-cleanup").start()
    await asyncio.shield(done)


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
        r.get(API + "/host/terminal/folder")(self.host_folder)
        r.get(API + "/docker/containers/{name}/terminal")(self.docker_terminal)
        r.get(API + "/docker/containers/{name}/terminals")(self.docker_terminals)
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
                                  "cmd": True,             # ?cmd= and ?exit=1 (wjtest term --on <node> -- cmd)
                                  "folder": True})         # GET /host/terminal/folder, ?cwd= in it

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
        if powershell:
            argv = [*argv, "-Command", line] if line is not None else argv
        else:
            argv = self.own_wjtest_first(argv[0], line)
        print(f"wjtestd: a terminal on this computer for {c.user}{' from another computer' if c.remote else ''}"
              + (f": {line}" if line is not None else ""), flush=True)
        self.d._emit("host_terminal", {"user": c.user, "remote": c.remote})
        ws = web.WebSocketResponse(heartbeat=30)
        await ws.prepare(request)
        # ?cwd=: one of the folders GET /host/terminal/folder made (a computer's folder, mapped or copied).
        cwd = home
        if (want := request.query.get("cwd")):
            real = os.path.realpath(want)
            if not real.startswith(str(self.folders_root().resolve()) + os.sep) or not os.path.isdir(real):
                raise web.HTTPBadRequest(text="cwd: a folder wjtest term brought here")
            cwd = real
        await run_pty(ws, argv, {**os.environ, "TERM": "xterm-256color", "HOME": home}, cwd=cwd,
                      exit_frame=request.query.get("exit") == "1")
        return ws

    def own_wjtest_first(self, shell: str, line: str | None) -> list[str]:
        """The shell's argv: a login shell (its profile read), then this wjtestd's own wjtest first
        on PATH (the same version, the same WJTEST_HOME: this daemon), ahead of any other the
        profile puts there (an older one installed for the user); then the command, or an
        interactive shell. A shell that doesn't take sh's syntax (fish, csh) is left as it is."""
        if Path(shell).name not in ("sh", "bash", "dash", "zsh", "ksh", "mksh"):
            return [shell, "-l", "-c", line] if line is not None else [shell, "-l"]
        bin_ = self.wjtest_bin()
        first = f'PATH={shlex.quote(str(bin_))}:"$PATH"; export PATH; ' if bin_ else ""
        return [shell, "-l", "-c", first + (line if line is not None else 'exec "$0" -i'), shell]

    def wjtest_bin(self) -> Path | None:
        """A folder with only this wjtestd's wjtest in it (its interpreter, not its venv's whole bin:
        python3 and pip stay the user's own). None when it can't be made."""
        import sys
        d = self.d.layout.state / "term-bin"
        f = d / "wjtest"
        text = f'#!/bin/sh\nexec {shlex.quote(sys.executable)} -m wjtest "$@"\n'
        try:
            if not f.is_file() or f.read_text() != text:
                d.mkdir(parents=True, exist_ok=True)
                f.write_text(text)
                f.chmod(0o755)
        except OSError:
            return None
        return d

    # -- a computer's folder here, for its terminal (wjtest term --on <node>) ---------------------
    def folders_root(self) -> Path:
        return self.d.layout.state / "term-folders"

    async def host_folder(self, request):
        """A folder of the caller's computer here, for the terminal it opens next (?cwd=), while
        this connection lasts. ?upload=<id> (POST /uploads: a source tar, under src/): a copy,
        removed when it ends. Else mapped: sshfs here in passive mode, its SFTP carried by this
        connection's binary frames (the caller's computer serves the folder: files/sftpserve.py),
        unmounted when it ends. The first text frame: {"path"}, or {"error"} and the end."""
        c = caller(request)
        why = self.host_shell_refusal(c)
        if why:
            raise web.HTTPForbidden(text=why)
        name = re.sub(r"[^\w.-]", "_", request.query.get("name") or "folder")[:60]
        d = self.folders_root() / f"{name}-{secrets.token_hex(3)}"
        upload = request.query.get("upload") or ""
        ws = web.WebSocketResponse(heartbeat=30, max_msg_size=0)
        await ws.prepare(request)
        print(f"wjtestd: a folder of {c.user}'s{' from another computer' if c.remote else ''} "
              f"{'copied' if upload else 'mapped'} to {d}", flush=True)
        try:
            if upload:
                await self._copied(ws, c, upload, d)
            else:
                await self._mapped(ws, d)
        finally:
            await own_thread(self._gone, d)
        return ws

    async def _copied(self, ws, c: Caller, upload: str, d: Path) -> None:
        from ...run import nodehost
        try:
            f = self.d.upload_file(upload, c.user)
            await self.loop_run().run_in_executor(None, lambda: (d.mkdir(parents=True), nodehost._extract(f, d)))
        except (Refused, OSError, ValueError) as e:
            await ws.send_str(json.dumps({"error": f"the copy couldn't be unpacked: {e}"}))
            return
        finally:
            with contextlib.suppress(OSError):
                shutil.rmtree(self.d.uploads_dir() / upload)
        (d / "src").mkdir(exist_ok=True)
        await ws.send_str(json.dumps({"path": str(d / "src")}))
        async for _ in ws:                      # until the terminal's done with it
            pass

    async def _mapped(self, ws, d: Path) -> None:
        tool = shutil.which("sshfs")
        if hostos.WINDOWS or not tool:
            hint = ("mapping into Windows itself isn't there" if hostos.WINDOWS else
                    f"sshfs isn't installed on {self.d.node_name}: "
                    + ("macFUSE and sshfs" if hostos.MACOS else "sudo apt install sshfs (or its package) there"))
            await ws.send_str(json.dumps({"error": f"{hint}; --copy copies the folder instead"}))
            return
        if no_new_privileges():
            await ws.send_str(json.dumps({"error": f"wjtestd on {self.d.node_name} runs without new privileges "
                                          "(its service's NoNewPrivileges=yes), so it can't mount a folder (FUSE needs "
                                          "fusermount's); --copy copies the folder instead"}))
            return
        said = (await self.loop_run().run_in_executor(None, lambda: subprocess.run(
            [tool, "-h"], capture_output=True, text=True))).stdout
        mode = "passive" if "passive" in said else "slave"          # sshfs before 3.7: slave
        d.mkdir(parents=True)
        proc = await asyncio.create_subprocess_exec(
            tool, "-f", "-o", f"{mode},idmap=user,attr_timeout=0,dir_cache=no", "wjtest:/", str(d),
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)

        async def down() -> None:               # sshfs's SFTP requests, to the computer serving it
            while (data := await proc.stdout.read(262144)):
                await ws.send_bytes(data)

        async def up() -> None:                 # its answers, to sshfs
            async for msg in ws:
                if msg.type != web.WSMsgType.BINARY:
                    break
                proc.stdin.write(msg.data)
                await proc.stdin.drain()

        said_where = False

        async def mounted() -> None:
            nonlocal said_where
            until = time.time() + 20
            while proc.returncode is None and time.time() < until:
                if os.path.ismount(d):
                    await ws.send_str(json.dumps({"path": str(d)}))
                    said_where = True
                    return
                await asyncio.sleep(0.1)

        tasks = [asyncio.ensure_future(t()) for t in (down, up, mounted)]
        try:
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            await asyncio.wait(tasks[2:], timeout=1)          # sshfs gone: mounted() sees it at once
            if said_where:
                await asyncio.wait(tasks[:2], return_when=asyncio.FIRST_COMPLETED)   # until the terminal's done
            elif not ws.closed:
                # It never mounted (sshfs gone, or not in time): its own words, say why.
                with contextlib.suppress(asyncio.TimeoutError, ProcessLookupError):
                    if proc.returncode is None:
                        proc.terminate()
                    await asyncio.wait_for(proc.wait(), 5)
                err = (await proc.stderr.read()).decode(errors="replace").strip()[-400:]
                await ws.send_str(json.dumps({"error": f"sshfs didn't mount it{': ' + err if err else ''}"}))
        finally:
            for t in tasks:
                t.cancel()
            await own_thread(self._unmount, d)
            with contextlib.suppress(ProcessLookupError):
                proc.terminate()
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(proc.wait(), 5)

    @staticmethod
    def _unmount(d: Path) -> None:
        if not os.path.ismount(d):
            return
        for argv in ([["umount", str(d)]] if hostos.MACOS else
                     [["fusermount3", "-u", "-z", str(d)], ["fusermount", "-u", "-z", str(d)]]):
            with contextlib.suppress(OSError):
                if subprocess.run(argv, capture_output=True).returncode == 0:
                    return

    @staticmethod
    def _gone(d: Path) -> None:
        """The folder made for it removed: a copy with its files, a mount point once unmounted."""
        if os.path.ismount(d):
            return
        from ...hostenvs import remove_tree
        with contextlib.suppress(OSError):
            remove_tree(d)

    async def docker_terminal(self, request):
        """A shell in a running container for the browser (xterm.js): docker exec on a
        pseudo-terminal, bash where it has it, else sh. ?session=: one that outlives the page
        (daemon/terminals.py)."""
        self.need_admin(request)
        self.containers_from(request)
        name = request.match_info["name"]
        info = await self.container_for(request, name)
        e = await self.loop_run().run_in_executor(None, util.engine)
        # ?cwd=: a terminal that starts there (Start's /work/<name>).
        cwd = request.query.get("cwd") or ""
        workdir = ["-w", cwd] if cwd.startswith("/") and "\x00" not in cwd else []

        async def shell(ws, stop=None):
            tag = f"WJTEST_TERMINAL={secrets.token_hex(8)}"
            exited = False
            try:
                code = await run_pty(ws, [e, "exec", "-it", *workdir, "-e", "TERM=xterm-256color", "-e", tag, name, "sh", "-c",
                                          "command -v bash >/dev/null 2>&1 && exec bash -l || exec sh -l"],
                                     {**os.environ, "TERM": "xterm-256color"}, stop=stop, hang_up=True)
                exited = code is not None and not (stop and stop.is_set())
            finally:
                if not exited:
                    self.loop_run().run_in_executor(None, self._hang_up, e, name, tag)
        if request.query.get("session") and info["running"]:
            c = caller(request)
            return await self.d.terminals.serve(request, f"container:{name}", c, request_client(request, c).get("agent", ""), shell, cwd)
        ws = web.WebSocketResponse(heartbeat=30)
        await ws.prepare(request)
        if not info["running"]:
            await ws.send_bytes(f"{name} is not running\r\n".encode())
            await ws.close()
            return ws
        await shell(ws)
        return ws

    @staticmethod
    def _hang_up(e: str, name: str, tag: str) -> None:
        """What still runs in a terminal of the container that was closed (docker exec's end leaves
        it running): hung up on, as a closed terminal does. tag: the variable it was started with."""
        with contextlib.suppress(OSError, subprocess.TimeoutExpired):
            subprocess.run([e, "exec", name, "sh", "-c", 'for p in /proc/[0-9]*; do grep -q "$0" "$p/environ" 2>/dev/null '
                            '&& kill -HUP "${p#/proc/}" 2>/dev/null; done; true', tag], capture_output=True, timeout=20)

    async def docker_terminals(self, request):
        """A container's pinned terminals: [{id, n, pinned, cwd, size}]."""
        self.need_admin(request)
        self.containers_from(request)
        name = request.match_info["name"]
        await self.container_for(request, name)
        return web.json_response(self.d.terminals.pinned(f"container:{name}",
                                                         request_client(request, caller(request)).get("agent", "")))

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
