"""Ports of VMs and containers opened on this computer (their pages' Ports tab; `wjtest vm port`,
`wjtest container port`): added, turned on and off while they run.

- A VM's: one `ssh -N -L` each, which listens here and carries each connection to the guest's own
  loopback, so a program listening on 127.0.0.1 alone is reached too (QEMU's forwards, `vm up
  --forwards`, arrive at the guest's network card). A VM on another computer: the same, its SSH
  through `wjtest relay`; the port opens here.
- A container's: wjtestd listens, and each connection goes through a `docker exec` of its own to
  the container's loopback (docker publishes ports only as a container starts).
- TCP only. They listen on 127.0.0.1; with `network` on, on every IPv4 address of this computer.
- The list of a VM here is in its folder (ports.json), the others' are in state/ports/lists. The
  ports that are on open whenever the VM or container runs and close when it stops; wjtestd's end
  closes them all, its start opens them again. A VM with one open isn't idle.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import os
import re
import shutil
import socket
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import quote

from aiohttp import web

from .. import ui, util
from ..catalog import guests
from ..host import hostos
from .common import Refused
from .leases import ACTIVE

if TYPE_CHECKING:
    from .server import Daemon

MOST = 32                              # ports of one VM or container
CONNECTIONS = 100                      # at once, to one port of a container
RETRY_S = 3                            # before a connection that ended is made again
LOCAL, ANY = "127.0.0.1", "0.0.0.0"
OWN = range(7310, 7320)                # wjtestd's own ports: never picked for a VM's


# ---- a list ------------------------------------------------------------------------------

def read(f: Path) -> dict:
    """{network, ports: [{port (the VM's), host (this computer's), on}]}, by port."""
    try:
        x = json.loads(f.read_text())
        return {"network": x.get("network") is True,
                "ports": sorted(({"port": int(p["port"]), "host": int(p["host"]), "on": p.get("on") is True}
                                 for p in x.get("ports") or []), key=lambda p: p["port"])}
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return {"network": False, "ports": []}


def write(f: Path, x: dict) -> None:
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_suffix(".tmp")
    tmp.write_text(json.dumps(x, indent=2) + "\n")
    os.replace(tmp, f)


def number(v, low: int, what: str) -> int:
    try:
        n = int(v)
    except (TypeError, ValueError):
        n = 0
    if isinstance(v, bool) or not low <= n < 65536:
        raise Refused(f"{what}: a port from {low} to 65535")
    return n


def free(port: int, address: str = LOCAL) -> bool:
    """Whether this computer's port can be listened on at address."""
    with socket.socket() as s:
        if not hostos.WINDOWS:           # there it would take a port in use
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind((address, port))
            return True
        except OSError:
            return False


def pick(port: int, taken: set[int], address: str = LOCAL) -> int:
    """This computer's port for the VM's: the same number, or the next free one (80: 8080)."""
    first = port if port >= 1024 else port + 8000
    for p in [*range(first, min(first + 500, 65536)), *range(20000, 20500)]:
        if p not in taken and p not in OWN and free(p, address):
            return p
    raise Refused("no free port on this computer")


def firewall(ufw: Path = Path("/etc/ufw/ufw.conf")) -> str:
    """The Linux firewall in force here ("ufw", "firewalld"), "" for none known: other computers
    reach a shared port only when it lets it in, which takes root to change."""
    if not hostos.LINUX:
        return ""
    with contextlib.suppress(OSError):
        if re.search(r"^\s*ENABLED\s*=\s*yes", ufw.read_text(), re.M | re.I):
            return "ufw"
    if shutil.which("firewall-cmd"):
        with contextlib.suppress(OSError, subprocess.TimeoutExpired):
            if subprocess.run(["systemctl", "is-active", "--quiet", "firewalld"], timeout=5).returncode == 0:
                return "firewalld"
    return ""


# ---- what listens in the guest ----------------------------------------------------------------

# Part of every system: not offered (typed in, they open as any other).
SYSTEM = {"sshd", "systemd", "systemd-resolve", "systemd-resolved", "init", "rpcbind", "rpc.statd", "cupsd", "avahi-daemon",
          "exim4", "master", "dnsmasq", "launchd", "rapportd", "controlcenter", "controlce", "ardagent", "remoted", "system", "idle",
          "svchost", "lsass", "wininit", "services", "spoolsv", "x11vnc", "xvnc", "xtigervnc", "wayvnc"}
# netstat and one look at the processes: Get-NetTCPConnection takes several seconds.
_WINDOWS = ("$n = @{}; Get-Process | ForEach-Object { $n[[string]$_.Id] = $_.ProcessName }; netstat -ano | ForEach-Object { "
            "$f = $_.Trim() -split '\\s+'; if ($f[0] -eq 'TCP' -and $f[2] -match ':0$') { $i = $f[1].LastIndexOf(':'); "
            "'{0} {1} {2}' -f $f[1].Substring(0, $i).Trim('[', ']'), $f[1].Substring($i + 1), $n[$f[4]] } }")


def listen_command(g: guests.Guest) -> str:
    """The guest's listening TCP sockets with their programs (parse_listening reads them)."""
    if g.windows:
        return "powershell -NoProfile -EncodedCommand " + base64.b64encode(
            ("$ProgressPreference = 'SilentlyContinue'; " + _WINDOWS).encode("utf-16-le")).decode()
    if g.macos:
        return "sudo -n lsof -nP -iTCP -sTCP:LISTEN -Fpcn"
    # As root, for every program's name; without sudo or ss, what there is.
    return "sh -c 'if command -v ss >/dev/null; then sudo -n ss -Hltnp 2>/dev/null || ss -Hltnp; " \
           "else sudo -n netstat -ltnp 2>/dev/null || netstat -ltnp; fi'"


def parse_listening(text: str) -> list[dict]:
    """ss, netstat, lsof -F or Windows' lines: [{port, program, system}], by port. Only what the
    guest's loopback reaches: a socket on 127.0.0.1, ::1 or every address."""
    found: dict[int, str] = {}
    program = ""

    def add(addr: str, port: str, name: str) -> None:
        addr = addr.strip("[]").partition("%")[0]
        if port.isdigit() and (addr in ("*", "::", ANY, "::1", "") or addr.startswith(("127.", "::ffff:127."))):
            found[int(port)] = found.get(int(port)) or name

    for line in text.splitlines():
        line = line.strip()
        f = line.split()
        if not f:
            continue
        if line[0] == "c" and len(f[0]) > 1 and ":" not in line:              # lsof's fields: c<command>, n<address>
            program = line[1:]
        elif line[0] == "n" and ":" in line:
            add(*line[1:].rpartition(":")[::2], program)
        elif f[0] == "LISTEN" and len(f) >= 4:                                # ss
            m = re.search(r'users:\(\("([^"]+)"', line)
            add(*f[3].rpartition(":")[::2], m.group(1) if m else "")
        elif f[0].startswith("tcp") and len(f) >= 6 and f[5] == "LISTEN":     # netstat
            name = f[6].partition("/")[2] if len(f) > 6 else ""
            add(*f[3].rpartition(":")[::2], name.rstrip(":"))
        elif len(f) >= 2 and f[1].isdigit() and re.fullmatch(r"[0-9a-fA-F:.%]+", f[0]):   # Windows
            add(f[0], f[1], " ".join(f[2:]))
    return [{"port": p, "program": n, "system": p == 22 or n.lower() in SYSTEM} for p, n in sorted(found.items())]


def listening(vm, g: guests.Guest) -> list[dict]:
    from ..providers.qemu import ssh_env
    try:
        r = subprocess.run(vm.argv(listen_command(g)), capture_output=True, text=True, errors="replace", timeout=20,
                           env=ssh_env(), stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired):
        raise Refused(f"{g.ref} doesn't answer over SSH") from None
    if r.returncode == 255:
        raise Refused(f"{g.ref} doesn't answer over SSH")
    return parse_listening(r.stdout)


# A container's, from /proc (a small image has neither ss nor netstat): the sockets, then the
# programs that hold them (its own user's).
PROC_LISTEN = ("cat /proc/net/tcp /proc/net/tcp6 2>/dev/null; for p in /proc/[0-9]*; do read -r c 2>/dev/null <$p/comm || continue; "
               "ls -l $p/fd 2>/dev/null | sed -n \"s|.*socket:\\[\\([0-9]*\\)\\]\\$|P \\1 $c|p\"; done")


def parse_proc(text: str) -> list[dict]:
    """PROC_LISTEN's lines, as parse_listening answers."""
    socks: dict[int, str] = {}
    names: dict[str, str] = {}
    for line in text.splitlines():
        f = line.split()
        if len(f) >= 3 and f[0] == "P":
            names.setdefault(f[1], " ".join(f[2:]))
        elif len(f) >= 10 and f[3] == "0A" and re.fullmatch(r"[0-9A-F]+:[0-9A-F]{4}", f[1]):
            raw, _, port = f[1].partition(":")
            v4 = raw[-8:] if len(raw) == 8 or raw.startswith("0000000000000000FFFF0000") else ""
            # Docker's own DNS is on 127.0.0.11.
            if (v4 and (v4 == "00000000" or v4.endswith("7F") and v4 != "0B00007F")) or raw in ("0" * 32, "0" * 24 + "01000000"):
                socks.setdefault(int(port, 16), f[9])
    return [{"port": p, "program": names.get(n, ""), "system": names.get(n, "").lower() in SYSTEM} for p, n in sorted(socks.items())]


# ---- one open port ----------------------------------------------------------------------------

class Tunnel:
    """One port of a VM, its ssh kept running until close(). state: opening, open, or failed (why;
    it's tried again). at: where it listens, address:port."""

    def __init__(self, at: str, argv: list[str], spec: str, pid_file: Path, env: dict[str, str]):
        self.at, self.argv, self.spec, self.pid_file, self.env = at, argv, spec, pid_file, env
        self.state, self.why = "opening", ""
        self.task = asyncio.ensure_future(self._keep())

    async def _keep(self) -> None:
        while True:
            with contextlib.suppress(OSError, ValueError):       # ValueError: a line of ssh's too long to read
                await self._once()
            await asyncio.sleep(RETRY_S)

    async def _once(self) -> None:
        proc = await asyncio.create_subprocess_exec(*self.argv, env=self.env, stdin=asyncio.subprocess.DEVNULL,
                                                    stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
        try:
            with contextlib.suppress(OSError):
                self.pid_file.parent.mkdir(parents=True, exist_ok=True)
                self.pid_file.write_text(json.dumps({"pid": proc.pid, "spec": self.spec}))
            last = ""
            # ssh -v's own words: when it listens, and why it ended.
            while raw := await proc.stderr.readline():
                line = raw.decode(errors="replace").strip()
                if "Local forwarding listening on" in line:
                    self.state, self.why = "open", ""
                elif line and not line.startswith(("debug", "OpenSSH_", "Authenticated to", "Transferred:", "Bytes per second")):
                    last = line if "in use" not in last else last
            await proc.wait()
            self.state = "failed"
            self.why = "this computer's port is in use" if "in use" in last else last or "the connection ended"
        finally:
            if proc.returncode is None:
                with contextlib.suppress(ProcessLookupError):
                    proc.terminate()
                try:
                    await asyncio.wait_for(proc.wait(), 3)
                except TimeoutError:
                    with contextlib.suppress(ProcessLookupError):
                        proc.kill()
                    await proc.wait()
            self.pid_file.unlink(missing_ok=True)

    async def close(self) -> None:
        self.task.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await self.task


# In a container, between its standard input and output and its own port $1: with what it has.
# A client that is gone (the input ended) leaves nothing running: a minute without data ends it.
_PY = """import os,socket,sys,threading
s=socket.create_connection(("localhost",int(sys.argv[1])))
def up():
 try:
  while 1:
   b=os.read(0,65536)
   if not b: break
   s.sendall(b)
  s.settimeout(60)
  s.shutdown(1)
 except OSError: pass
threading.Thread(target=up,daemon=True).start()
try:
 while 1:
  b=s.recv(65536)
  if not b: break
  w=memoryview(b)
  while w: w=w[os.write(1,w):]
except OSError: pass
os._exit(0)"""
CARRIERS = {
    "python3": ["python3", "-c", _PY],
    "socat": ["sh", "-c", 'exec socat -t60 - "TCP:localhost:$0"'],
    "bash": ["bash", "-c", 'exec 3<>/dev/tcp/localhost/$0 4<&0 || exit 1; { cat <&4 >&3; sleep 60; kill $$; } >/dev/null 2>&1 & '
                           'cat <&3; kill $!'],
    "nc": ["sh", "-c", 'nc 127.0.0.1 "$0" || exec nc localhost "$0"'],       # it tries one address of a name
}


class Relay:
    """One port of a container: listened on here, a carrier in the container for each connection.
    state and at as Tunnel's."""

    def __init__(self, at: str, argv: list[str]):
        self.at, self.argv = at, argv
        self.state, self.why = "opening", ""
        self.conns: set[asyncio.Task] = set()
        self.server: asyncio.Server | None = None
        self.task = asyncio.ensure_future(self._listen())

    async def _listen(self) -> None:
        address, _, port = self.at.rpartition(":")
        while True:
            try:
                self.server = await asyncio.start_server(self._accepted, address, int(port))
                self.state, self.why = "open", ""
                return
            except OSError:
                self.state, self.why = "failed", "this computer's port is in use"
            await asyncio.sleep(RETRY_S)

    async def _accepted(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.current_task()
        self.conns.add(task)
        proc = None
        try:
            if len(self.conns) <= CONNECTIONS:
                proc = await asyncio.create_subprocess_exec(*self.argv, stdin=asyncio.subprocess.PIPE,
                                                            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
                up = asyncio.ensure_future(_copy(reader, proc.stdin))
                try:
                    await _copy(proc.stdout, writer)
                finally:
                    up.cancel()
        except (OSError, asyncio.CancelledError):
            pass                                  # turned off, or the client gone
        finally:
            self.conns.discard(task)
            writer.close()
            if proc is not None:
                proc.stdin.close()
                if proc.returncode is None:
                    with contextlib.suppress(ProcessLookupError):
                        proc.terminate()

    async def close(self) -> None:
        self.task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await self.task
        if self.server:
            self.server.close()
        conns = list(self.conns)
        for t in conns:
            t.cancel()
        await asyncio.gather(*conns, return_exceptions=True)


async def _copy(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    with contextlib.suppress(ConnectionError):
        while data := await reader.read(65536):
            writer.write(data)
            await writer.drain()
        if writer.can_write_eof():
            writer.write_eof()


def end_left_over(folder: Path) -> None:
    """The ssh processes of a wjtestd that was killed: they would keep their ports."""
    for f in folder.glob("*.pid") if folder.is_dir() else ():
        with contextlib.suppress(OSError, ValueError, KeyError, TypeError):
            x = json.loads(f.read_text())
            if x["spec"] in (hostos.proc_cmdline(int(x["pid"])) or []):
                hostos.terminate(int(x["pid"]))
        f.unlink(missing_ok=True)


# ---- whose ports ------------------------------------------------------------------------------

class Vm:
    """A VM of this computer."""

    def __init__(self, d: Daemon, g: guests.Guest):
        self.d, self.g, self.key, self.file = d, g, g.ref, g.instance / "ports.json"

    async def look(self) -> dict:
        """{exists, up, fixed: [{port, host}] set as it started}; up None: not known now."""
        return await asyncio.get_running_loop().run_in_executor(None, self._look)

    def _look(self) -> dict:
        return {"exists": self.g.instance.is_dir(), "up": self.d._running(self.g),
                "fixed": [{"port": int(p), "host": int(h)} for h, p in self.g.instance_meta().get("forwards") or []]}

    def saved(self, _seen: dict) -> dict:
        """What its list's file says besides the list."""
        return {}

    def vm(self):
        from ..providers import qemu
        return qemu.VM(self.g, self.d.layout)

    def opener(self, at: str, port: int):
        """What opens its port at address:port here, once called on the event loop."""
        from ..providers import qemu
        vm = self.vm()
        # A name, for a program on ::1 alone; Windows takes seconds to try an address nothing listens on.
        spec = f"{at}:{LOCAL if vm.g.windows else 'localhost'}:{port}"
        argv = vm.argv(None, "", ("-N", "-v", "-o", "ExitOnForwardFailure=yes", "-o", "ServerAliveInterval=15",
                                  "-o", "ControlMaster=no", "-o", "ControlPath=none", "-L", spec))
        return lambda: Tunnel(at, argv, spec, self.d.ports.folder / f"{at.rpartition(':')[2]}.pid", qemu.ssh_env())

    def listening(self) -> list[dict]:
        vm = self.vm()
        return listening(vm, vm.g)


class NodeVm(Vm):
    """A VM on another computer, its port opened on this one."""

    def __init__(self, d: Daemon, node: str, guest: str, inst: str):
        self.d, self.node, self.path = d, node, f"instances/{guest}/{inst}"
        self.key = f"{node}/{guest}/{inst}"
        self.file = d.ports.lists / f"{quote(self.key, safe='')}.json"
        self.where = ["node", node, guest, inst]

    async def look(self) -> dict:
        import aiohttp
        r = self.d.remote
        n = r.node(self.node)
        try:
            if self.node in r.down:
                raise OSError
            await r.info(n)
            async with r.session(n).get(r.url(n, self.path), timeout=aiohttp.ClientTimeout(total=10)) as a:
                x = await a.json() if a.status == 200 else {} if a.status == 404 else None
        except Exception:  # noqa: BLE001        (unreachable, or not a wjtest this one talks to)
            x = None
        if x is None:
            return {"exists": True, "up": None, "fixed": []}
        if x.get("running") and not x.get("input"):
            raise web.HTTPForbidden(text=f"{self.key}: only its lease's holder opens its ports")
        if x.get("ports") is False:
            raise Refused(f"{self.key} is a physical machine: ports are opened for VMs only")
        return {"exists": bool(x.get("running") or x.get("disk") or x.get("lease")), "up": bool(x.get("running")), "fixed": []}

    def saved(self, _seen: dict) -> dict:
        return {"where": self.where}

    def vm(self):
        from .. import ui
        from ..sharing import remotevm
        try:
            vm = remotevm.vm(self.key, self.d.layout)
        except ui.Fatal as e:
            raise Refused(str(e)) from None
        if vm.g.physical:
            raise Refused(f"{self.key} is a physical machine: ports are opened for VMs only")
        return vm


class Container:
    """A container of this computer's engine. Its list is that container's: another of the same
    name starts without."""

    def __init__(self, d: Daemon, name: str):
        self.d, self.name, self.key = d, name, f"container:{name}"
        self.file = d.ports.lists / f"{quote(self.key, safe='')}.json"
        self.where = ["container", name]

    async def look(self) -> dict:
        return await asyncio.get_running_loop().run_in_executor(None, self._look)

    def _look(self) -> dict:
        from .server import vnc_port
        unknown = {"exists": True, "up": None, "fixed": []}
        e = util.engine()
        if not e:
            return unknown
        try:
            r = subprocess.run([e, "container", "inspect", self.name], capture_output=True, text=True, timeout=20)
        except (OSError, subprocess.TimeoutExpired):
            return unknown
        try:
            x = json.loads(r.stdout)[0]
        except (ValueError, IndexError):
            return {"exists": False, "up": False, "fixed": []} if "no such" in r.stderr.lower() else unknown
        st = x.get("State") or {}
        out = {"exists": True, "id": x.get("Id", ""), "up": bool(st.get("Running")) and not st.get("Paused")}
        with contextlib.suppress(OSError, ValueError, AttributeError):
            if json.loads(self.file.read_text()).get("id") != out["id"]:
                self.file.unlink()
        fixed = {(int(k.partition("/")[0]), int(p["HostPort"])) for k, v in ((x.get("NetworkSettings") or {}).get("Ports") or {}).items()
                 if k.endswith("/tcp") for p in v or [] if str(p.get("HostPort", "")).isdigit()}
        return {**out, "fixed": [{"port": p, "host": h} for p, h in sorted(fixed) if h != vnc_port(x)]}

    def saved(self, seen: dict) -> dict:
        return {"where": self.where, "id": seen.get("id", "")}

    def _exec(self, *argv: str, **kw) -> subprocess.CompletedProcess:
        try:
            return subprocess.run([util.engine() or "docker", "exec", self.name, *argv], capture_output=True, text=True,
                                  errors="replace", timeout=20, **kw)
        except (OSError, subprocess.TimeoutExpired):
            raise Refused(f"{self.name} doesn't answer") from None

    def opener(self, at: str, port: int):
        have = self._exec("sh", "-c", f"for t in {' '.join(CARRIERS)}; do command -v $t >/dev/null 2>&1 && echo $t; done; true").stdout.split()
        tool = next((t for t in CARRIERS if t in have), None)
        if not tool:
            raise Refused(f"the container has none of {', '.join(CARRIERS)}")
        argv = [util.engine() or "docker", "exec", "-i", self.name, *CARRIERS[tool], str(port)]
        return lambda: Relay(at, argv)

    def listening(self) -> list[dict]:
        return parse_proc(self._exec("sh", "-c", PROC_LISTEN).stdout)


# ---- all of them ------------------------------------------------------------------------------

class Ports:
    """Every open port, for daemon d."""

    def __init__(self, d: Daemon):
        self.d = d
        self.open: dict[tuple[str, int], Tunnel | Relay] = {}
        self.failed: dict[tuple[str, int], str] = {}       # one that couldn't even be tried: why
        self.lock = asyncio.Lock()
        self.folder = d.layout.state / "ports"
        self.lists = self.folder / "lists"
        self.ticking: asyncio.Task | None = None
        self.cleaned = self.closed = False

    def tick(self, running: set[str]) -> None:
        """Every few seconds, with this computer's VMs that run: in the background, as another
        computer's answer can take a while."""
        if self.ticking is None or self.ticking.done():
            self.ticking = asyncio.ensure_future(self.sync(running))
            self.ticking.add_done_callback(lambda t: t.cancelled() or t.exception())

    async def sync(self, running: set[str]) -> None:
        """The open ports as what runs and the lists say."""
        async with self.lock:
            if self.closed:
                return
            loop = asyncio.get_running_loop()
            if not self.cleaned:
                self.cleaned = True
                await loop.run_in_executor(None, end_left_over, self.folder)
            places = await loop.run_in_executor(None, self._places, running)
            # One that can't be looked at now stays as it was, and holds up no other.
            wants = [self._as_it_was(p) if isinstance(w, Exception) else w
                     for p, w in zip(places, await asyncio.gather(*(self._want(p) for p in places), return_exceptions=True), strict=True)]
            want = {k: v for w in wants for k, v in w.items()}
            self.failed = {k: why for k, why in self.failed.items() if k in want}
            await self._apply(want, list(self.open))
            for (key, _), t in self.open.items():
                lease = self.d.leases.by_ref(key) if t.state == "open" else None
                if lease and lease.state == ACTIVE:
                    self.d.leases.touch(lease)

    def _places(self, running: set[str]) -> list:
        here, there = [], []
        for ref in running:
            with contextlib.suppress(OSError, ValueError, ui.Fatal):       # its machine's definition is gone, or broken
                g = self.d._guest(ref)
                if not g.physical:
                    here.append(Vm(self.d, g))
        for f in self.lists.glob("*.json") if self.lists.is_dir() else ():
            with contextlib.suppress(OSError, ValueError, KeyError, TypeError):
                kind, *rest = json.loads(f.read_text())["where"]
                there.append((NodeVm if kind == "node" else Container)(self.d, *rest))
        return [p for p in here + there if any(q["on"] for q in read(p.file)["ports"])]

    async def _want(self, p) -> dict:
        """{(whose, its port): (address:port here, whose)} of its ports that are on, while it runs."""
        try:
            seen = await p.look()
        except web.HTTPNotFound:                  # its computer isn't paired any more
            seen = {"exists": False, "up": False}
        except (Refused, web.HTTPException):
            return {}
        if not seen["exists"] and p.file.parent == self.lists:
            p.file.unlink(missing_ok=True)
        if seen["up"] is None:                    # not known now: as it was
            return self._as_it_was(p)
        x = read(p.file)
        return {(p.key, q["port"]): (f"{ANY if x['network'] else LOCAL}:{q['host']}", p) for q in x["ports"] if q["on"]} if seen["up"] else {}

    def _as_it_was(self, p) -> dict:
        return {k: (t.at, p) for k, t in self.open.items() if k[0] == p.key}

    async def _apply(self, want: dict, now: list[tuple[str, int]]) -> None:
        """Closes those of `now` that aren't wanted (so), then opens the missing."""
        gone = [k for k in now if k not in want or want[k][0] != self.open[k].at]
        await asyncio.gather(*(self.open.pop(k).close() for k in gone))
        loop = asyncio.get_running_loop()

        async def one(k, at, p) -> None:
            try:
                self.open[k] = (await loop.run_in_executor(None, p.opener, at, k[1]))()
                self.failed.pop(k, None)
            except Exception as e:  # noqa: BLE001        (tried again at the next look)
                self.failed[k] = str(e)
        await asyncio.gather(*(one(k, at, p) for k, (at, p) in want.items() if k not in self.open))

    async def close(self) -> None:
        async with self.lock:
            self.closed = True
            await asyncio.gather(*(t.close() for t in self.open.values()))
            self.open.clear()

    async def state(self, p, seen: dict | None = None) -> dict:
        seen = seen or await p.look()
        return await asyncio.get_running_loop().run_in_executor(None, self._state, p, seen)

    def _state(self, p, seen: dict) -> dict:
        from .lan import addresses
        x = read(p.file)
        rows = []
        for q in x["ports"]:
            k = (p.key, q["port"])
            t, why = self.open.get(k), self.failed.get(k, "")
            rows.append({**q, "why": (t.why if t else why) if q["on"] and seen["up"] else "",
                         "state": "off" if not q["on"] else "unreachable" if seen["up"] is None else "stopped" if not seen["up"]
                         else t.state if t else "failed" if why else "opening"})
        return {"running": bool(seen["up"]), "network": x["network"], "ports": rows,
                "address": next((a["ip"] for a in addresses() if a["reachable"] and ":" not in a["ip"]), "") if x["network"] else "",
                "firewall": firewall() if x["network"] else "",
                # Set as it started: QEMU's own (vm up --forwards), docker's.
                "fixed": seen["fixed"]}

    async def change(self, p, edit) -> dict:
        """edit(list) changes its list; its open ports follow at once."""
        seen = await p.look()
        if not seen["exists"]:
            raise Refused(f"{p.key.removeprefix('container:')} doesn't exist (yet)")

        def save() -> None:
            x = read(p.file)
            edit(x)
            x["ports"].sort(key=lambda q: q["port"])
            write(p.file, {**p.saved(seen), **x})
        async with self.lock:
            await asyncio.get_running_loop().run_in_executor(None, save)
            await self._apply(await self._want(p), [k for k in self.open if k[0] == p.key])
        # A port usually opens within a second: the answer says so.
        for _ in range(20):
            if not any(t.state == "opening" for (key, _), t in self.open.items() if key == p.key):
                break
            await asyncio.sleep(0.1)
        return await self.state(p, seen)

    async def add(self, p, port, host=None) -> dict:
        port = number(port, 1, "the port in it")
        host = number(host, 1024, "this computer's port") if host not in (None, "") else None

        def edit(x: dict) -> None:
            address = ANY if x["network"] else LOCAL
            mine = next((q for q in x["ports"] if q["port"] == port), None)
            if mine and host in (None, mine["host"]):
                mine["on"] = True
                return
            if not mine and len(x["ports"]) >= MOST:
                raise Refused(f"at most {MOST} ports")
            taken = {q["host"] for q in x["ports"]}
            if host is not None and (host in taken or not free(host, address)):
                raise Refused(f"port {host} is in use on this computer")
            x["ports"] = [q for q in x["ports"] if q is not mine] + [
                {"port": port, "host": host or pick(port, taken, address), "on": True}]
        return await self.change(p, edit)

    async def turn(self, p, port: int, on: bool) -> dict:
        def edit(x: dict) -> None:
            self._one(p, x, port)["on"] = on
        return await self.change(p, edit)

    async def remove(self, p, port: int) -> dict:
        def edit(x: dict) -> None:
            x["ports"].remove(self._one(p, x, port))
        return await self.change(p, edit)

    async def network(self, p, on: bool) -> dict:
        def edit(x: dict) -> None:
            x["network"] = on
        return await self.change(p, edit)

    def _one(self, p, x: dict, port: int) -> dict:
        q = next((q for q in x["ports"] if q["port"] == port), None)
        if q is None:
            raise Refused(f"{p.key.removeprefix('container:')} has no port {port} in its list")
        return q
