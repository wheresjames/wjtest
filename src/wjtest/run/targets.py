"""Where a run runs: this host, a container, or a VM.

Each target gets the environment ready and the source in (start), runs a command through a
pty (proc), copies artifacts and test reports back (collect), opens a shell for a look
(shell), and at the end removes what it made or keeps it (finish).
"""

from __future__ import annotations

import base64
import contextlib
import os
import shlex
import subprocess
import tarfile
import tempfile
import threading
import time
from pathlib import Path

from .. import config
from ..catalog import guests
from ..host import hostos
from ..sharing import nodes
from .. import progress, ui, util
from . import env as envmod
from .record import Proc
from .reports import select

KEEP_S = 24 * 3600


def _q(s: str) -> str:
    return shlex.quote(s)


_ps = util.ps_quote          # a PowerShell string in single quotes


# After a command on Windows: its exit status. A program's own; else 1 when the last thing it did
# failed (a program's note on stderr, as PowerShell 5.1 reports it, isn't a failure).
WINDOWS_STATUS = """
$wjtestOk = $?
if ($LASTEXITCODE) { exit $LASTEXITCODE }
if (-not $wjtestOk -and -not ($Error.Count -and "$($Error[0].FullyQualifiedErrorId)" -like 'NativeCommandError*')) { exit 1 }
exit 0
"""


# A command's input: nothing, so a prompt fails at once rather than
# waiting for a reply nobody types. Its terminal stays its output's and its controlling one, so
# Ctrl+C still reaches it. sh -c NO_INPUT <shell> <command>.
NO_INPUT = 'exec "$0" -lc "$1" </dev/null'


def windows_remote(files: dict[str, str], work: str = "") -> str:
    """What SSH runs for a command on Windows, with files = {env, run, status}: names in the user's
    home. The variables and the command come from files, read as text and deleted: Windows doesn't
    let script files run by default, and a command line would lose the double quotes (so there are
    none here). The command has a PowerShell of its own, so its `exit` leaves this one to write its
    status: Windows' SSH says 0 for anything run through a terminal (-tt). A command PowerShell
    can't read is a failure. work: where it starts (else the home)."""
    at = {k: f"(Join-Path $HOME {_ps(v)})" for k, v in files.items()}
    inner = ("$ErrorActionPreference = 'Stop'; "
             f"$wjtestRun = [IO.File]::ReadAllText({at['run']}); Remove-Item {at['run']}; "
             "try { $wjtestRun = [scriptblock]::Create($wjtestRun) } catch { Write-Host $_.Exception.Message; exit 1 }; "
             "$ErrorActionPreference = 'Continue'; $Error.Clear(); . $wjtestRun")
    return (f"$ErrorActionPreference = 'Stop'; $wjtestEnv = [IO.File]::ReadAllText({at['env']}); "
            f"Remove-Item {at['env']}; " + (f"Set-Location {_ps(work)}; " if work else "") + "Invoke-Expression $wjtestEnv; "
            f"powershell -NonInteractive -EncodedCommand {base64.b64encode(inner.encode('utf-16-le')).decode()}; "
            f"[IO.File]::WriteAllText({at['status']}, [string]$LASTEXITCODE); exit $LASTEXITCODE")


def put_text(vm, text: str, name: str, problem: str) -> None:
    """Text into a file in the guest's home."""
    fd, tmp = tempfile.mkstemp()
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(text.encode())
        if not vm.scp(tmp, f"tester@127.0.0.1:{name}"):
            ui.die(problem)
    finally:
        os.unlink(tmp)


def windows_proc(vm, command: str, rid: str, variables: dict[str, str] | None = None, work: str = "") -> WindowsProc:
    """A command on a Windows guest, through a terminal, with its real status (`wjtest run`, `wjtest task`)."""
    from ..providers.qemu import ssh_env
    files = {"env": f".wjtest-env-{rid}.ps1", "run": f".wjtest-run-{rid}.ps1", "status": f".wjtest-status-{rid}"}
    # A line of its own, so an empty list of variables is still something to run.
    env = "$null = 1\r\n" + "".join(f"$env:{k} = {_ps(v)}\r\n" for k, v in (variables or {}).items())
    put_text(vm, env, files["env"], "could not pass the environment in")
    put_text(vm, command + "\n" + WINDOWS_STATUS, files["run"], "could not pass the command in")
    p = WindowsProc(vm.argv(windows_remote(files, work), "-tt"), env=ssh_env(), tty_stdin=True)
    done = f"(Join-Path $HOME {_ps(files['status'])})"
    p.status = lambda: vm.ssh_out(f"if (Test-Path {done}) {{ Get-Content {done}; Remove-Item {done} }}")
    return p


class WindowsProc(Proc):
    """A command on Windows: its status is what it wrote (status()), not what SSH says. None
    written: it was stopped, or SSH failed, and SSH's 0 isn't a success."""

    status = staticmethod(lambda: "")

    def pump(self, sink) -> int:
        from .record import ConPTYSink
        text = ConPTYSink(sink)
        rc = super().pump(text)
        text.end()
        try:
            return int(self.status().strip())
        except ValueError:
            return rc or 1


def _extract(src, dest: Path) -> list[str]:
    """A tar's files and folders into dest, as it's read (src: a stream, or a file's path): never
    the whole tar in memory. Its file names."""
    dest.mkdir(parents=True, exist_ok=True)
    names = []
    with (tarfile.open(src, mode="r:") if isinstance(src, (str, Path)) else tarfile.open(fileobj=src, mode="r|")) as t:
        for m in t:
            if m.isfile() or m.isdir():
                t.extract(m, dest, filter="data")
                if m.isfile():
                    names.append(m.name.removeprefix("./"))
    return names


def _listed(dest: Path) -> list[dict]:
    out = []
    for p in sorted(dest.rglob("*")) if dest.is_dir() else []:
        if p.is_file():
            out.append({"path": p.relative_to(dest).as_posix(), "bytes": p.stat().st_size})
    return out


class Target:
    kind = ""
    os = "linux"
    hold_path = ""

    def __init__(self, spec: str):
        self.spec = spec
        self.name = spec

    def describe(self) -> dict:
        return {"kind": self.kind, "name": self.name}

    def status(self, text: str, pct: float | None = None) -> None:
        if self.hold_path:
            progress.report(pct, text, force=True, to=self.hold_path)

    def start(self, ctx) -> None: ...

    def cpus(self) -> int | None:
        """How many CPUs a command has there (None: not known)."""
        return os.cpu_count()

    def proc(self, ctx, command: str) -> Proc: ...

    def mark(self, ctx) -> None:
        """Before the command: what counts as written by the run (reports)."""

    def collect(self, ctx) -> tuple[list[dict], list[Path]]:
        return [], []

    def shell(self, ctx) -> None: ...

    def stop_hard(self, ctx) -> None:
        """After Ctrl+C was ignored for a while."""

    def finish(self, ctx, keep: bool) -> dict | None:
        return None


# ---- this host ----------------------------------------------------------------------------------

class Host(Target):
    """In place, as typing the command would: wjtest adds the record."""

    kind = "host"
    # This computer's own system: on Windows the command is PowerShell (or command_windows).
    os = "windows" if hostos.WINDOWS else "macos" if hostos.MACOS else "linux"

    def start(self, ctx) -> None:
        self.work = ctx.source.root or Path.cwd()

    def variables(self, ctx) -> dict[str, str]:
        out = ctx.out / "artifacts"
        out.mkdir(parents=True, exist_ok=True)
        v = {**ctx.base_vars(), "WJTEST_OUT": str(out)}
        if ctx.cache_key:
            cache = ctx.layout.root / "cache" / "host" / envmod.slug(ctx.cache_key)
            v["WJTEST_CACHE"] = str(cache)
        return v

    def proc(self, ctx, command: str) -> Proc:
        if hostos.WINDOWS and not ctx.o.shell:
            argv = util.host_shell(command)                  # PowerShell
        else:
            argv = [ctx.shell_path(), "-lc", command]
        return Proc(argv, cwd=str(self.work), env={**os.environ, **self.variables(ctx), **ctx.secret_values})

    def mark(self, ctx) -> None:
        self.t0 = time.time() - 1

    def _walk(self) -> list[tuple[str, float]]:
        out = []
        for dirpath, dirs, files in os.walk(self.work):
            dirs[:] = [d for d in dirs if d not in (".git", ".wjtest")]
            rel = os.path.relpath(dirpath, self.work)
            rel = "" if rel == "." else rel.replace(os.sep, "/") + "/"
            for f in files:
                with contextlib.suppress(OSError):
                    out.append((rel + f, os.lstat(os.path.join(dirpath, f)).st_mtime))
        return out

    def collect(self, ctx) -> tuple[list[dict], list[Path]]:
        import shutil
        files = self._walk()
        names = [f for f, _ in files]
        new = [f for f, t in files if t >= self.t0]
        arts = ctx.out / "artifacts"
        for rel in select(names, ctx.artifacts):
            d = arts / rel
            d.parent.mkdir(parents=True, exist_ok=True)
            with contextlib.suppress(OSError):
                shutil.copy2(self.work / rel, d)
        reps = []
        for rel in select(new, ctx.reports):
            d = ctx.out / "reports" / rel
            d.parent.mkdir(parents=True, exist_ok=True)
            with contextlib.suppress(OSError):
                shutil.copy2(self.work / rel, d)
                reps.append(d)
        return _listed(arts), reps

    def shell(self, ctx) -> None:
        argv = util.login_shell() if hostos.WINDOWS else [os.environ.get("SHELL") or "sh"]
        subprocess.run(argv, cwd=str(self.work), env={**os.environ, **self.variables(ctx)})


# ---- containers ---------------------------------------------------------------------------------

class Container(Target):
    """A container target's image (without its session) or any image (image:<ref>), with the
    run's packages on it; one container per run and target, which commands exec into."""

    kind = "container"

    def __init__(self, spec: str, project=None):
        super().__init__(spec)
        self.project = project
        from ..providers.container import TARGETS
        if spec.startswith("image:"):
            self.target, self.base = None, spec.split(":", 1)[1]
            if not self.base:
                ui.die("image:<reference>, e.g. image:debian:13")
        else:
            # A target, an alias (of a target or a layer), <env>@<target>.
            from ..containers import envs
            self.resolved = envs.resolve(spec.removeprefix("docker:"), project)
            t = self.resolved.target
            if t not in TARGETS:
                ui.die(f"unknown container target {spec}")
            self.target, self.base = t, f"wjtest-{t}"
            self.hold_path = f"/containers/{t}/hold"
        self.cname = ""
        self.image = ""

    def describe(self) -> dict:
        r = getattr(self, "resolved", None)
        return {"kind": "container", "name": self.name, "image": self.image, "container": self.cname,
                "chain": self.chain(), **({"env": r.describe()} if r else {})}

    def chain(self) -> list[dict]:
        """What the run's image stands on (its run image, setup, base), once it has one."""
        if getattr(self, "_chain", None) is None and self.image and getattr(self, "e", None):
            from ..containers import envs
            with contextlib.suppress(Exception):
                self._chain = envs.chain(self.e, self.image)
        return getattr(self, "_chain", None) or []

    def _exec(self, args: list[str], *, root: bool = True, data: bytes | None = None,
              capture: bool = True) -> subprocess.CompletedProcess:
        u = ["-u", "0:0"] if root else ["-u", f"{self.uid}:{self.gid}"]
        return subprocess.run([self.e, "exec", *(["-i"] if data is not None else []), *u, self.cname, *args],
                              input=data, capture_output=capture)

    def start(self, ctx) -> None:
        from .. import util
        from ..providers import container as cp
        self.e = util.need_engine()
        self.uid, self.gid = util.container_ids()
        log = ctx.out / "image.log"
        if self.target:
            from ..containers import envs
            r = self.resolved
            if not cp.image_id(self.e, self.base):
                ui.log(f"building the {self.target} image (first use)")
                ctx.sink.note(f"building the {self.target} image")
            # Its target's images, its tools layer (when it names one): the run's own layer on that.
            envs.build(r, log=log, say=lambda m: (ui.log(m), ctx.sink.note(m)))
            self.base = r.image
            for k in r.keys:
                envs.touch(k, "run", ctx.rid)
        self.status("environment")
        ctx.sink.note("environment: image")
        self.image = envmod.ensure_image(self.e, self.base, f"wjtest-{self.target}" if self.target else "wjtest-run", ctx.name,
                                         ctx.packages, ctx.setup, self.uid, self.gid, log, self.name,
                                         files=ctx.setup_files, sudo=ctx.sudo)
        self.work = f"/src/{ctx.source.name}"
        self.cname = f"wjtest-run-{ctx.rid.removeprefix('r-')}-{envmod.slug(self.target or self.base)}"[:63]
        args = [self.e, "run", "-d", "--init", "--name", self.cname, "--label", f"wjtest.run={ctx.rid}",
                "--shm-size=512m", "--entrypoint", "sleep"]
        if self.e == "podman":
            args.append("--userns=keep-id")
        if ctx.offline or (self.target and not cp.network_allowed(self.target)):
            args += ["--network", "none"]           # --offline, or the target's network setting
        if ctx.mount and ctx.source.root:
            args += ["-v", f"{ctx.source.root}:{self.work}"]
        if ctx.cache_key:
            vol = f"wjtest-cache-{envmod.slug(ctx.cache_key)}-{envmod.slug(self.target or self.base)}"
            args += ["-v", f"{vol}:/cache"]
        r = subprocess.run([*args, self.image, "infinity"], capture_output=True, text=True)
        if r.returncode != 0:
            ui.die(f"could not start a container from {self.image}: {r.stderr.strip()}")
        self._exec(["sh", "-c", f"mkdir -p {_q(self.work)} /out /cache /home/runner && "
                                f"chown {self.uid}:{self.gid} {_q(self.work)} /out /cache /home/runner"])
        if ctx.source.root and not ctx.mount:
            self.status("copying the source")
            ctx.sink.note(f"source: {len(ctx.source.files())} files")
            data = ctx.source.tar(ctx.source.name, self.uid, self.gid)
            r = subprocess.run([self.e, "cp", "-", f"{self.cname}:/src"], input=data, capture_output=True)
            if r.returncode != 0:
                ui.die(f"copying the source in failed: {r.stderr.decode(errors='replace').strip()}")
            self._exec(["chown", "-R", f"{self.uid}:{self.gid}", self.work])

    def variables(self, ctx) -> dict[str, str]:
        v = {**ctx.base_vars(), "WJTEST_OUT": "/out"}
        if not ctx.root:
            v["HOME"] = "/home/runner"
        if ctx.cache_key:
            v.update(envmod.cache_env("/cache"), WJTEST_CACHE="/cache")
        return v

    def proc(self, ctx, command: str) -> Proc:
        user = "0:0" if ctx.root or getattr(ctx, "step_root", False) else f"{self.uid}:{self.gid}"
        v = {**self.variables(ctx), **ctx.secret_values}
        argv = [self.e, "exec", "-it", "-u", user, "-w", self.work, *[a for k in v for a in ("-e", k)],
                self.cname, "sh", "-c", NO_INPUT, ctx.shell_path(), command]
        # -e NAME takes the value from docker's own environment: secrets stay off the command line.
        return Proc(argv, env={**os.environ, **v}, tty_stdin=True)

    def mark(self, ctx) -> None:
        self._exec(["touch", "/tmp/.wjtest-start"])

    def collect(self, ctx) -> tuple[list[dict], list[Path]]:
        def find(*extra: str) -> list[str]:
            r = subprocess.run([self.e, "exec", "-u", "0:0", "-w", self.work, self.cname, "find", ".", "-type", "f",
                                *extra], capture_output=True, text=True)
            return [x.removeprefix("./") for x in r.stdout.splitlines() if x]
        files = find()
        new = find("-newer", "/tmp/.wjtest-start")
        arts = ctx.out / "artifacts"
        reps: list[Path] = []
        for wanted, dest in ((select(files, ctx.artifacts), arts), (select(new, ctx.reports), ctx.out / "reports")):
            if not wanted:
                continue
            got = self._tar_back(wanted, dest)
            if got is None:   # no tar in the image: one file at a time
                got = []
                for rel in wanted:
                    (dest / rel).parent.mkdir(parents=True, exist_ok=True)
                    if subprocess.run([self.e, "cp", f"{self.cname}:{self.work}/{rel}", str(dest / rel)],
                                      capture_output=True).returncode == 0:
                        got.append(rel)
            if dest != arts:
                reps = [dest / g for g in got]
        if self._exec(["sh", "-c", "[ -n \"$(ls -A /out)\" ]"]).returncode == 0:
            arts.mkdir(parents=True, exist_ok=True)
            subprocess.run([self.e, "cp", f"{self.cname}:/out/.", str(arts)], capture_output=True)
        return _listed(arts), reps

    def _tar_back(self, wanted: list[str], dest: Path) -> list[str] | None:
        """The files through tar, extracted as they come (not held in memory); None when tar
        fails (none in the image). Names one to a line, or NUL-separated when one has a new line
        in it (GNU tar's --null; busybox's tar has no --null)."""
        null = any("\n" in w for w in wanted)
        argv = [self.e, "exec", "-i", "-u", "0:0", "-w", self.work, self.cname, "tar", *(["--null"] if null else []),
                "-cf", "-", "-T", "-"]
        p = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        def write() -> None:
            with contextlib.suppress(OSError):       # tar gone early: its status says so
                p.stdin.write(("\0" if null else "\n").join(wanted).encode(errors="surrogateescape"))
                p.stdin.close()
        feed = threading.Thread(target=write, daemon=True)
        feed.start()
        try:
            got = _extract(p.stdout, dest)
        except tarfile.TarError:
            got = []
        finally:
            p.stdout.close()
            rc = p.wait()
            feed.join(5)
        return got if rc == 0 else None

    def shell(self, ctx) -> None:
        user = "0:0" if ctx.root else f"{self.uid}:{self.gid}"
        subprocess.run([self.e, "exec", "-it", "-u", user, "-w", self.work, "-e", "HOME=/home/runner",
                        self.cname, "sh", "-l"])

    def stop_hard(self, ctx) -> None:
        if self.cname:
            subprocess.run([self.e, "stop", "-t", "2", self.cname], capture_output=True)

    def finish(self, ctx, keep: bool) -> dict | None:
        if not self.cname:
            return None
        if keep:
            subprocess.run([self.e, "stop", "-t", "5", self.cname], capture_output=True)
            return {"kind": "container", "name": self.cname, "expires": time.time() + ctx.keep_s}
        subprocess.run([self.e, "rm", "-f", self.cname], capture_output=True)
        return None


# ---- VMs ----------------------------------------------------------------------------------------

class VM(Target):
    """A machine (a fresh lease, on the run's layer) or a running instance (held)."""

    kind = "vm"
    want = None               # the target it was picked for
    reuse = False             # a layer with more is fine (reuse = "more")

    def __init__(self, spec: str, layout: config.Layout, project=None):
        spec = placed(spec, layout)
        super().__init__(spec)
        self.layout = layout
        from .. import project as projects
        from ..catalog import vmenvs
        self.project = project if project is not None else projects.find()
        self.named = vmenvs.parse(spec, layout, self.project)     # the project's [envs] too
        if self.named and self.named.instance:
            ui.die(f"{spec}: a run leases its own VM; name a running one by its machine ({self.named.ref}/{self.named.instance})")
        self.node, local = nodes.split(self.named.ref if self.named else spec, layout)
        self.machine, inst = guests.split_ref(local)
        self.instance = inst if "/" in local else None
        self.at = f"/nodes/{self.node}" if self.node else ""
        self.lease: dict | None = None
        self.ref = ""
        self.key = None
        self.vm = None
        self.stack = contextlib.ExitStack()
        g = self._machine()
        self.os = "windows" if g.windows else "macos" if g.macos else "linux"
        self.family = g["GUEST_FAMILY"] or "apt"
        self.blueprint = g["GUEST_CATALOG"] or self.machine
        self.arch = getattr(g, "arch", "") or ""
        self.physical = g.physical
        self.g = g

    def _machine(self):
        from ..sharing import remotevm
        if self.node:
            from ..client import Client
            return remotevm.load(f"{self.node}/{self.machine}", self.layout, Client(self.layout).ensure(),
                                 instance=False)
        return guests.load(self.machine, self.layout)

    def cpus(self) -> int | None:
        n = str(self.g["GUEST_CPUS"] or "").strip()
        return int(n) if n.isdigit() else None if self.physical else 2

    def describe(self) -> dict:
        return {"kind": "physical" if self.physical else "vm", "name": self.name if self.instance else (f"{self.node}/{self.machine}" if self.node
                                                                      else self.machine),
                "ref": self.ref, "layer": self.key, "os": self.os, "chain": self.chain()}

    def chain(self) -> list[dict]:
        """What the VM stands on (its layer, setup, base), once it has one; a node's VMs: not known here."""
        if getattr(self, "_chain", None) is None and self.ref and not self.node:
            from ..catalog import disktree
            with contextlib.suppress(Exception):
                g = guests.load(self.ref, self.layout)
                if g.disk.exists():
                    self._chain = disktree.chain_names(guests.load(self.machine, self.layout), self.layout, g.disk)
        return getattr(self, "_chain", None) or []

    def _wait_job(self, c, jid: str, ctx, stoppable: bool = True) -> int:
        while True:
            j = c.request("GET", f"{self.at}/jobs/{jid}")
            if j["state"] not in ("queued", "running"):
                if j.get("rc"):
                    with contextlib.suppress(Exception):
                        log = c.request("GET", f"{self.at}/jobs/{jid}/log")
                        if isinstance(log, bytes):
                            log = log.decode(errors="replace")
                        tail = str(log).splitlines()[-15:]
                        ctx.sink.write(("\n".join(tail) + "\n").replace("\n", "\r\n").encode())
                return int(j["rc"] if j["rc"] is not None else 1)
            if stoppable and ctx.stopping.is_set():
                with contextlib.suppress(Exception):
                    c.request("DELETE", f"{self.at}/jobs/{jid}")
            time.sleep(1)

    def _vm(self, ref: str):
        from ..sharing import remotevm
        from ..providers.qemu import VM as QVM
        if self.node:
            return remotevm.vm(ref, self.layout, self.c)
        return QVM(guests.load(ref, self.layout), self.layout)

    def start(self, ctx) -> None:
        from ..catalog import prepare
        from ..client import DaemonError
        if not ctx.client:
            ui.die("runs in VMs go through wjtestd (leave out --local)")
        self.c = ctx.client
        if self.instance:
            self.ref = self.spec
            self.vm = self._vm(self.ref)
            if not self.vm.running():
                ui.die(f"{self.ref} isn't running (wjtest vm up {self.ref})")
        else:
            g = self._machine()
            if not self.node and not g.usable():
                ui.die(f"{self.machine} isn't built (wjtest vm create {self.machine})")
            if self.physical and (ctx.packages or ctx.setup or ctx.setup_windows or ctx.setup_macos):
                # No layers on a real computer, and nothing installed on it behind its owner's back.
                ui.die(f"{self.machine} is a physical machine: --packages and setup steps aren't installed "
                       "there (install them on it once, by hand)")
            if self.named:
                from ..catalog import vmenvs
                self.status("environment")
                ctx.sink.note(f"environment: {self.named.label}")
                if self.node and on_top(self.os, ctx):
                    ui.die(f"{self.spec}: --packages and --setup on top of an environment work on this computer's own "
                           "machines only, for now")
                self.key = vmenvs.ensure(self.named, self.layout, self.c, reuse_more=self.reuse)
                ctx.sink.note(f"layer {self.key}")
                if self.reuse and not self.node:
                    from ..containers import envs
                    from ..catalog import layers
                    lay = layers.layer_at(self.layout, self.machine, self.key)
                    have = (lay.meta.get("tools") if lay else None) or {}
                    if have and envs.normalize_request(have) != envs.normalize_request(self.named.request):
                        ctx.sink.note(f"reuse = more: {self.key} has more than {self.named.env} asks for "
                                      "(not what a check would use)")
            setup = ctx.setup
            if self.os == "linux" and wants_docker(ctx.packages):
                # Docker in the VM, for the run's user, pulling through the host's mirror.
                from ..containers import registry
                setup = (setup or "") + registry.DOCKER_SETUP
                if not self.node:
                    registry.ensure(self.layout)
            if self.os != "linux" and ctx.packages:
                ui.warn(f"{self.machine}: packages for Linux are left out on {self.os} (packages.msys2 on Windows, "
                        "packages.brew on macOS, with toolsets)")
            mine = {"linux": (ctx.packages or setup), "windows": ctx.setup_windows, "macos": ctx.setup_macos}[self.os]
            if mine:
                self.status("environment")
                ctx.sink.note("environment: layer")
                with tempfile.TemporaryDirectory() as tmp:
                    proj = envmod.layer_project(ctx.name, ctx.packages if self.os == "linux" else None,
                                                setup if self.os == "linux" else None,
                                                ctx.setup_windows if self.os == "windows" else None, Path(tmp),
                                                setup_macos=ctx.setup_macos if self.os == "macos" else None,
                                                files=ctx.setup_files)
                    self.key = prepare.ensure(proj, g, self.layout, hold=self.c.hold, on=self.key or "") or self.key
                    if self.key:
                        ctx.sink.note(f"layer {self.key}")
            ctx.sink.note(f"lease: {self.machine}")
            try:
                self.lease = self.c.request("POST", f"{self.at}/leases", {"target": f"qemu:{self.machine}",
                                                                           "env": dict(os.environ),
                                                                           "layer": self.key or "",
                                                                           # Ended by wjtestd should this run die
                                                                           # holding it (killed: no release of ours).
                                                                           "ends_with_hold": True})
            except DaemonError as e:
                ui.die(e.args[0])
            self.ref = f"{self.node}/{self.lease['ref']}" if self.node else self.lease["ref"]
            ctx.sink.note(f"{self.ref}: starting")
            said = False
            while True:
                x = self.c.request("GET", f"{self.at}/leases/{self.lease['id']}")
                if x["state"] == "queued" and not said:
                    said = True               # behind others: a Mac's two VMs, an agent's limit, memory
                    self.status("waiting for its turn")
                    ctx.sink.note(f"{self.ref}: waiting for its turn (wjtest leases shows what's ahead)")
                if x["state"] == "released":
                    ui.die(f"{self.lease['id']} ended: {x.get('reason')}")
                if x["state"] == "active" and x.get("info", {}).get("start_job"):
                    if self._wait_job(self.c, x["info"]["start_job"], ctx) != 0:
                        ui.die(f"{self.ref} did not start")
                    break
                if ctx.stopping.is_set():
                    ui.die("stopped while waiting for the lease")
                time.sleep(1)
            self.vm = self._vm(self.ref)
            if not self.vm.wait_ssh(900 if self.os == "windows" else 300):
                ui.die(f"{self.ref} does not answer SSH")
            if self.want:
                from ..catalog import targets as tg
                ctx.sink.note(f"target: {self.want.label}, on {self.machine}")
                tg.apply_session(self.want, self.vm)
        g = self.vm.g
        self.hold_path = f"{self.at}/instances/{g.name}/{g.instance_name}/hold"
        self.stack.enter_context(self.c.hold([self.hold_path], f"run {ctx.name}"))
        self.status("copying the source")
        self.n = ctx.source.name
        rid = ctx.rid
        # $WJTEST_OUT is absolute: the account's home as the guest has it (/Users/tester on a
        # Mac: /home isn't writable there, and the command's output never came back).
        if self.physical and not self.node:
            self.home = self.vm.home()
        elif self.os == "windows":
            self.home = "C:\\Users\\tester"
        else:
            self.home = self.vm.ssh_out('printf %s "$HOME"') or "/home/tester"
        if self.os == "windows":
            self.vm.track(f"C:\\src\\{self.n}", f"C:\\out\\{rid}", f"C:\\out\\{rid}.tar", f"C:\\out\\{rid}-list.txt",
                          f"C:\\out\\.wjtest-start-{rid}")
        else:
            self.vm.track(f"src/{self.n}", f"out/{rid}", f".wjtest-start-{rid}")
        if self.os == "windows":
            self.work = f"C:\\src\\{self.n}"
            self.vm.ssh(f"Remove-Item -Recurse -Force {_ps(self.work)} -ErrorAction SilentlyContinue; "
                        f"New-Item -ItemType Directory -Force {_ps(self.work)}, 'C:\\out\\{rid}' | Out-Null", quiet=True)
            if ctx.source.root:
                ctx.sink.note(f"source: {len(ctx.source.files())} files")
                with tempfile.TemporaryDirectory() as tmp:
                    tf = Path(tmp) / "src.tar"
                    tf.write_bytes(ctx.source.tar("."))
                    if not self.vm.scp(str(tf), "tester@127.0.0.1:C:/src/wjtest-src.tar"):
                        ui.die("copying the source failed")
                if self.vm.ssh(f"tar -xf C:\\src\\wjtest-src.tar -C {_ps(self.work)}; $r = $LASTEXITCODE; "
                               "Remove-Item C:\\src\\wjtest-src.tar; exit $r").returncode != 0:
                    ui.die("unpacking the source failed")
        else:
            self.work = f"src/{self.n}"
            self.vm.ssh(f"rm -rf {_q(self.work)} && mkdir -p {_q(self.work)} out/{rid} .cache/wjtest", quiet=True)
            if ctx.source.root:
                ctx.sink.note(f"source: {len(ctx.source.files())} files")
                with tempfile.NamedTemporaryFile("wb", suffix=".list") as lf:
                    lf.write(b"\0".join(f.encode(errors="surrogateescape") for f in ctx.source.files()))
                    lf.flush()
                    if not self.vm.rsync("-a", "--from0", f"--files-from={lf.name}", f"{ctx.source.root}/",
                                         f"tester@127.0.0.1:{self.work}/"):
                        ui.die("copying the source failed (rsync)")
            if self._local_cache(ctx) and self._local_cache(ctx).is_dir():
                ctx.sink.note("build cache in")
                self.vm.rsync("-a", f"{self._local_cache(ctx)}/", "tester@127.0.0.1:.cache/wjtest/")

    def _local_cache(self, ctx) -> Path | None:
        # Not on a physical machine: its ~/.cache/wjtest is its owner's, not wjtest's to replace.
        if not ctx.cache_key or self.node or self.os != "linux" or self.physical:
            return None
        return self.layout.root / "cache" / self.machine / envmod.slug(ctx.cache_key)

    def variables(self, ctx) -> dict[str, str]:
        if self.os == "windows":
            v = {**ctx.base_vars(), "WJTEST_OUT": f"C:\\out\\{ctx.rid}"}
        else:
            home = getattr(self, "home", "/home/tester")
            v = {**ctx.base_vars(), "WJTEST_OUT": f"{home}/out/{ctx.rid}"}
            if self._local_cache(ctx):
                v.update(envmod.cache_env(f"{home}/.cache/wjtest"), WJTEST_CACHE=f"{home}/.cache/wjtest")
        return v

    def _env_file(self, ctx) -> str:
        """The variables (secrets too) in a file in a Linux or macOS guest, read and deleted by the
        command, so their values aren't on any command line."""
        name = f".wjtest-env-{ctx.rid}"
        v = {**self.variables(ctx), **ctx.secret_values}
        put_text(self.vm, "".join(f"export {k}={_q(val)}\n" for k, val in v.items()), name, "could not pass the environment in")
        return name

    def proc(self, ctx, command: str) -> Proc:
        from ..providers.qemu import ssh_env
        if self.os == "windows":
            return windows_proc(self.vm, command, ctx.rid, {**self.variables(ctx), **ctx.secret_values}, self.work)
        f = self._env_file(ctx)
        sudo = "sudo -n -E " if getattr(ctx, "step_root", False) else ""        # a step's root = true
        remote = (f'cd {_q(self.work)} && . "$HOME/{f}" && rm -f "$HOME/{f}" && '
                  f"exec {sudo}{ctx.shell_path()} -lc {_q(command)} </dev/null")
        return Proc(self.vm.argv(remote, "-tt"), env=ssh_env(), tty_stdin=True)

    def mark(self, ctx) -> None:
        if self.os == "windows":
            self.vm.ssh(f"New-Item -Force C:\\out\\.wjtest-start-{ctx.rid} | Out-Null", quiet=True)
        else:
            self.vm.ssh(f"touch .wjtest-start-{ctx.rid}", quiet=True)

    def _list(self, ctx, newer: bool) -> list[str]:
        if self.os == "windows":
            cond = (f" | Where-Object {{ $_.LastWriteTime -gt (Get-Item C:\\out\\.wjtest-start-{ctx.rid}).LastWriteTime }}"
                    if newer else "")
            # In UTF-8: PowerShell writes the console's code page otherwise, which a name's
            # non-ASCII characters (TIC-80's carts) don't come through.
            out = self.vm.ssh_out(f"[Console]::OutputEncoding = [Text.Encoding]::UTF8; "
                                  f"$b = (Resolve-Path {_ps(self.work)}).Path.Length + 1; Get-ChildItem -Recurse -File "
                                  f"{_ps(self.work)}{cond} | ForEach-Object {{ $_.FullName.Substring($b) }}")
            return [x.strip().replace("\\", "/") for x in out.splitlines() if x.strip()]
        extra = f' -newer "$HOME/.wjtest-start-{ctx.rid}"' if newer else ""
        out = self.vm.ssh_out(f"cd {_q(self.work)} && find . -type f{extra}")
        return [x.removeprefix("./") for x in out.splitlines() if x]

    def _fetch(self, ctx, rels: list[str], dest: Path) -> list[str]:
        if not rels:
            return []
        dest.mkdir(parents=True, exist_ok=True)
        if self.os == "windows":
            with tempfile.TemporaryDirectory() as tmp:
                lf = Path(tmp) / "list.txt"
                lf.write_text("\n".join(rels) + "\n")
                self.vm.scp(str(lf), f"tester@127.0.0.1:C:/out/{ctx.rid}-list.txt")
                self.vm.ssh(f"tar -cf C:\\out\\{ctx.rid}.tar -C {_ps(self.work)} -T C:\\out\\{ctx.rid}-list.txt",
                            quiet=True)
                tf = Path(tmp) / "back.tar"
                if not self.vm.scp(f"tester@127.0.0.1:C:/out/{ctx.rid}.tar", str(tf)):
                    return []
                return _extract(tf, dest)
        with tempfile.NamedTemporaryFile("wb", suffix=".list") as lf:
            lf.write(b"\0".join(r.encode(errors="surrogateescape") for r in rels))
            lf.flush()
            self.vm.rsync("-a", "--from0", f"--files-from={lf.name}", f"tester@127.0.0.1:{self.work}/", f"{dest}/")
        return [r for r in rels if (dest / r).exists()]

    def collect(self, ctx) -> tuple[list[dict], list[Path]]:
        arts = ctx.out / "artifacts"
        self._fetch(ctx, select(self._list(ctx, False), ctx.artifacts), arts)
        got = self._fetch(ctx, select(self._list(ctx, True), ctx.reports), ctx.out / "reports")
        if self.os == "windows":
            arts.mkdir(parents=True, exist_ok=True)
            if self.vm.ssh_ok(f"if ((Get-ChildItem C:\\out\\{ctx.rid}).Count -eq 0) {{ exit 1 }}"):
                self.vm.scp("-r", f"tester@127.0.0.1:C:/out/{ctx.rid}/*", f"{arts}/")
        else:
            arts.mkdir(parents=True, exist_ok=True)
            self.vm.rsync("-a", f"tester@127.0.0.1:out/{ctx.rid}/", f"{arts}/")
            cache = self._local_cache(ctx)
            if cache:
                cache.mkdir(parents=True, exist_ok=True)
                self.vm.rsync("-a", "--delete", "tester@127.0.0.1:.cache/wjtest/", f"{cache}/")
        return _listed(arts), [ctx.out / "reports" / g for g in got]

    def shell(self, ctx) -> None:
        from ..providers.qemu import ssh_env
        cmd = (f"Set-Location {_ps(self.work)}; powershell -NoLogo" if self.os == "windows"
               else f"cd {_q(self.work)} && exec ${{SHELL:-sh}} -l")
        subprocess.run(self.vm.argv(cmd, "-t"), env=ssh_env())

    def finish(self, ctx, keep: bool) -> dict | None:
        from ..client import DaemonError
        if keep and self.lease:
            # Before the hold ends: wjtestd ends a run's lease shortly after its hold otherwise.
            try:
                self.c.request("POST", f"{self.at}/leases/{self.lease['id']}/unbind")
            except (OSError, DaemonError) as e:
                ui.warn(f"{self.lease['id']} may end soon: {e}")
        self.stack.close()
        if not self.lease:
            return None
        if keep:
            return {"kind": "vm", "ref": self.ref, "lease": self.lease["id"], "node": self.node}
        try:
            r = self.release_lease()
            for jid in r.get("jobs", []):
                # A run told to stop still shuts its VM down: that job isn't to be stopped with it.
                self._wait_job(self.c, jid, ctx, stoppable=False)
        except (OSError, DaemonError) as e:
            ui.warn(f"could not release {self.lease['id']}: {e}")
        return None

    def release_lease(self, wait_s: float = 15) -> dict:
        """The lease released. Our hold was closed just before (stack.close()); a node hears
        of that through this computer's daemon, so its release can arrive first and be refused
        as held (by this run). Asked again for a while; any other refusal at once."""
        from ..client import DaemonError
        end = time.monotonic() + wait_s
        while True:
            try:
                return self.c.request("DELETE", f"{self.at}/leases/{self.lease['id']}")
            except DaemonError as e:
                if "is held by" not in str(e) or time.monotonic() >= end:
                    raise
                time.sleep(0.5)


def check_needs(t: Target, needs: dict) -> list[str]:
    """What a recipe's needs (memory, cpus, disk, arch, desktop) say about a target: why it
    doesn't fit, each. Only machines are known well enough to say (a container shares this
    computer; the host is what it is)."""
    from ..catalog.targets import size_mb
    from .spec import arch_name
    if not needs or not isinstance(t, VM) or not getattr(t, "g", None):
        return []
    g, bad = t.g, []
    if needs.get("arch") and arch_name(str(needs["arch"])) != arch_name(t.arch):
        bad.append(f"it's {arch_name(t.arch)}, the recipe needs {arch_name(str(needs['arch']))}")
    if needs.get("memory") and size_mb(g["GUEST_MEMORY"] or "4G") < size_mb(str(needs["memory"])):
        bad.append(f"memory {g['GUEST_MEMORY'] or '4G'} (needs {needs['memory']})")
    if needs.get("disk") and size_mb(g["GUEST_DISK"] or "0") and size_mb(g["GUEST_DISK"]) < size_mb(str(needs["disk"])):
        bad.append(f"disk {g['GUEST_DISK']} (needs {needs['disk']})")
    if needs.get("cpus") and int(g["GUEST_CPUS"] or 2) < int(needs["cpus"]):
        bad.append(f"{g['GUEST_CPUS'] or 2} CPUs (needs {needs['cpus']})")
    if needs.get("desktop") and t.os == "linux":
        from ..catalog.machines import CONSOLE
        if g["GUEST_DESKTOP_NAME"] == CONSOLE:
            bad.append("no desktop (the recipe needs one)")
    return bad


def placed(spec: str, layout: config.Layout, place=None) -> str:
    """A VM target naming a machine this computer doesn't have, and no computer
    (`c-cmake@vm:macos-26`): on the computer placement picks for it (placement.py: built there,
    in the preferred order), `c-cmake@vm:mac1/macos-26`. Here it could only fail. Anything
    else, or nowhere to put it, stays as it is (the error then says what's here)."""
    from ..catalog import aliases, machines
    head, at, tail = spec.rpartition("@")
    pre = "vm:" if tail.startswith("vm:") else ""
    ref = tail[len(pre):]
    if not ref or "/" in ref or ":" in ref:
        return spec                                  # a computer, an instance, or not a VM's
    if ref in aliases.table() or ref in aliases.layer_aliases():
        return spec                                  # an alias: it says where it is
    if machines.load_settings(ref) is not None or nodes.split(ref, layout)[0]:
        return spec
    if place is None:
        from ..catalog import placement
        from ..client import Client

        def place(name):
            return placement.resolve(Client(layout).ensure(), name)[0]
    try:
        where = place(ref)
    except Exception:                                # noqa: BLE001 - no daemon, no node has it: as it was
        return spec
    if not where or where == ref:
        return spec
    ui.log(f"{ref} isn't on this computer: {where}")
    return f"{head}{at}{pre}{where}"


def on_top(os_: str, ctx) -> bool:
    """Whether a run puts something of its own on top of an environment on a machine of this
    system: Linux's packages and setup on Linux, the system's own setup elsewhere (Linux's
    packages are left out there)."""
    return bool({"linux": ctx.packages or ctx.setup, "windows": ctx.setup_windows,
                 "macos": ctx.setup_macos}.get(os_))


def wants_docker(spec) -> bool:
    names = spec if isinstance(spec, list) else [p for v in (spec or {}).values() for p in v]
    return any(n in ("docker", "docker.io", "moby-engine", "docker-ce") for n in names or [])


def resolve(spec: str, layout: config.Layout, *, reuse: bool = False, project=None) -> Target:
    """host, image:<ref>, a container target, a machine (fresh lease), or an instance ref; or a
    target by what it needs (a description, a bare blueprint, a project's target)."""
    from ..catalog import targets as tg
    picked = tg.concrete(spec, layout, project) if spec != "host" and not spec.startswith(("docker:", "image:")) else None
    if picked and picked.want:
        t = VM(picked.spec.removeprefix("vm:"), layout, project)
        t.want, t.reuse = picked.want, reuse
        return t
    t = _resolve(spec, layout, project)
    t.reuse = reuse
    return t


def with_tools(t: Target, ctx, layout: config.Layout, project=None) -> Target:
    """The target with the recipe's toolsets as an environment without a name under the run's
    layer: <run-hash>@<target>, on top of the environment it names, if any.
    Its layer is keyed by what it asks for, so recipes asking the same share it."""
    req = ctx.tools
    if not req:
        return t
    from . import spec as specmod
    name = specmod.env_name(req)
    proj = specmod.WithEnvs(project, {name: req})
    what = ", ".join(req["toolsets"])
    if isinstance(t, Host):
        ui.warn(f"host: toolsets ({what}) aren't installed on this computer; it uses what it has")
        return t
    if isinstance(t, Container):
        r = getattr(t, "resolved", None)
        if not r:
            ui.die(f"{t.spec}: toolsets ({what}) go on a container target, not an image (image:)")
        if r.kind == "tools" and not r.env:
            ui.die(f"{t.spec}: toolsets ({what}) on a layer named by an alias: use <env>@<target> instead")
        n = Container(f"docker:{name}@{r.env + '@' if r.env else ''}{r.target}", proj)
    elif isinstance(t, VM):
        if t.physical:
            ui.die(f"{t.machine} is a physical machine: toolsets ({what}) aren't installed there (install them on it "
                   "once, by hand, and leave toolsets out for it: on_os)")
        if t.instance:
            ui.warn(f"{t.spec}: a running instance; toolsets ({what}) aren't installed on it")
            return t
        if t.named and not t.named.env:
            ui.die(f"{t.spec}: toolsets ({what}) on a layer named by an alias: use <env>@<machine> instead")
        on = f"vm:{t.node + '/' if t.node else ''}{t.machine}"
        n = VM(f"{name}@{t.named.env + '@' if t.named else ''}{on}", layout, proj)
        n.want, n.reuse = t.want, t.reuse
    else:
        return t
    n.name, n.reuse = t.name, t.reuse
    ctx.sink.note(f"toolsets: {what}")
    return n


def _resolve(spec: str, layout: config.Layout, project=None) -> Target:
    from ..catalog import machines
    from ..providers.container import TARGETS
    from ..catalog import aliases
    if spec == "host":
        # This computer, as the Physical page's: off with it ([engines] physical).
        from ..catalog import engines
        engines.refuse_off("physical")
        return Host(spec)
    # docker:<name> and vm:<name> say which, where a name is both a Docker target (or one's
    # alias) and a machine.
    if spec.startswith("docker:"):
        return Container(spec, project)
    if spec.startswith("vm:"):
        return VM(spec.removeprefix("vm:"), layout, project)
    target = aliases.resolve(spec, "docker")
    # A container layer by name: an alias naming one, or <env>@<target>.
    from ..catalog import vmenvs
    on = aliases.layer_aliases().get(spec, "").removeprefix("env:") if spec in aliases.layer_aliases() else spec
    if "@" in on and "vm:" not in on:
        t = on.rpartition("@")[2]
        if vmenvs.is_docker(t) and vmenvs.is_machine(t) and on == spec:
            ui.die(f"{spec}: {t} is both a Docker target and a machine: --on docker:{spec} or --on {on.rpartition('@')[0]}@vm:{t}")
    if project is None:
        from .. import project as projects
        project = projects.find()
    if vmenvs.parse(spec, layout, project, vm=False):
        return VM(spec, layout, project)
    layer = spec in aliases.layer_aliases() or ("@" in spec and "/" not in spec)
    node, local = nodes.split(spec, layout) if not layer else ("", spec)
    name = guests.split_ref(local)[0]
    machine = not layer and (bool(node) or aliases.resolve(name, "vm") in machines.names())
    if layer:
        return Container(spec, project)
    if spec.startswith("image:") or target in TARGETS:
        if machine and not spec.startswith("image:"):
            ui.die(f"{spec} is both a Docker target{f' ({target})' if target != spec else ''} and a machine: "
                   f"--on docker:{spec} or --on vm:{spec}")
        return Container(spec, project)
    if machine:
        return VM(spec, layout, project)
    from ..containers import envs
    envs.need_full_name(spec, "an image or machine")
    ui.die(f"unknown target {spec}: host, image:<ref>, a container target ({' '.join(TARGETS)}), "
           f"or a machine ({' '.join(machines.names()) or 'none added'})")
