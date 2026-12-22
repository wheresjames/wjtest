"""Where a run runs: this host, a container, or a VM.

Each target gets the environment ready and the source in (start), runs a command through a
pty (proc), copies artifacts and test reports back (collect), opens a shell for a look
(shell), and at the end removes what it made or keeps it (finish).
"""

from __future__ import annotations

import base64
import contextlib
import io
import json
import os
import shlex
import shutil
import subprocess
import sys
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
    """In place, as typing the command would: wjtest adds the record. <env>@host, or a recipe's
    toolsets, run the commands in an environment on this computer (hostenvs.py): its tools only,
    built once in wjtest's store and reused."""

    kind = "host"
    # This computer's own system: on Windows the command is PowerShell (or command_windows).
    os = "windows" if hostos.WINDOWS else "macos" if hostos.MACOS else "linux"

    def __init__(self, spec: str, project=None):
        super().__init__(spec)
        self.env_name = spec.removesuffix("@host") if spec != "host" else ""
        self.project = project
        self.tools: list[str] = []             # the recipe's toolsets (with_tools)
        self.he = None                         # the environment, once built

    def request(self) -> dict | None:
        """What the environment is asked for (None: the computer as it is). ui.Fatal: not here."""
        if not self.env_name and not self.tools:
            return None
        from .. import hostenvs
        try:
            return hostenvs.request(self.env_name, tools=self.tools, project=self.project)
        except ValueError as e:
            raise ui.Fatal(f"{self.spec}: {e}") from None

    def describe(self) -> dict:
        if not self.he:
            return super().describe()
        rec = self.he.record() or {}
        return {**super().describe(), "env": {"named": self.spec, "target": "host", "key": self.he.name.rsplit("-", 1)[-1],
                                              "note": f"environment on this computer: {' '.join(rec.get('toolsets') or [])}",
                                              "path": str(self.he.path)}}

    def start(self, ctx) -> None:
        self.work = ctx.source.root or Path.cwd()
        req = self.request()
        if req:
            from .. import hostenvs
            self.status("its environment")
            try:
                hostenvs.plan(req)
            except ValueError as e:
                raise ui.Fatal(f"{self.spec}: {e}") from None
            self.he = hostenvs.build(req, ctx.layout)
            ctx.sink.note(f"environment {self.he.name} ({' '.join(req['toolsets'])})")

    def _env(self, ctx) -> dict[str, str]:
        from .. import hostenvs
        base = hostenvs.environ(self.he, layout=ctx.layout) if self.he else dict(os.environ)
        return {**base, **self.variables(ctx), **ctx.secret_values}

    def variables(self, ctx) -> dict[str, str]:
        out = ctx.out / "artifacts"
        out.mkdir(parents=True, exist_ok=True)
        v = {**ctx.base_vars(), "WJTEST_OUT": str(out)}
        if ctx.cache_key:
            cache = ctx.layout.root / "cache" / "host" / envmod.slug(ctx.cache_key)
            v["WJTEST_CACHE"] = str(cache)
        if self.he:                            # the tools' caches there too, not the home folder
            from .. import hostenvs
            d = hostenvs.cache_dir(ctx.cache_key, ctx.layout) if ctx.cache_key else self._run_cache(ctx)
            d.mkdir(parents=True, exist_ok=True)
            v.update(hostenvs.cache_vars(d))
        return v

    def _run_cache(self, ctx) -> Path:
        """--no-cache: the tools' caches for this run only, removed at its end."""
        return ctx.layout.root / "cache" / "host" / f"run-{ctx.rid}"

    def finish(self, ctx, keep: bool) -> dict | None:
        if self.he and not ctx.cache_key:
            from .. import hostenvs
            try:
                hostenvs.remove_tree(self._run_cache(ctx))
            except OSError as e:
                ui.warn(f"{self.spec}: the run's caches ({self._run_cache(ctx)}) weren't all removed: {e}")
        return None

    def proc(self, ctx, command: str) -> Proc:
        if self.he:                                          # not a login shell: the user's profile sets PATH
            from .. import hostenvs
            argv = hostenvs.command(self.he, [ctx.shell_path(), "-c", command])
        elif hostos.WINDOWS and not ctx.o.shell:
            argv = util.host_shell(command)                  # PowerShell
        else:
            argv = [ctx.shell_path(), "-lc", command]
        return Proc(argv, cwd=str(self.work), env=self._env(ctx))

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
        if self.he:
            from .. import hostenvs
            argv = hostenvs.command(self.he, ["sh"])
        subprocess.run(argv, cwd=str(self.work), env={k: v for k, v in self._env(ctx).items() if k not in ctx.secret_values})


# ---- a node's own computer -----------------------------------------------------------------------

class NodeHost(Host):
    """<node>/host and <node>/<env>@host: as --on host and <env>@host, on a node's computer
    (run/nodehost.py): the source sent there, each command run there by its wjtestd as its user,
    in its environments; artifacts and reports fetched back. The node decides whether it may
    (its Physical setting, control of it); this computer's acceptances of the licences its
    environment needs go with each command."""

    kind = "host"

    def __init__(self, spec: str, node: str, local: str, layout: config.Layout, project=None):
        super().__init__(local, project)
        self.spec = self.name = spec
        self.node, self.local, self.layout = node, local, layout
        self.wid = ""
        self.t0 = 0.0
        from ..client import Client
        self.c = Client(layout).ensure()
        try:
            info = self.c.request("GET", f"/nodes/{node}/info", timeout=30)
        except Exception as e:  # noqa: BLE001 - the node's own words
            ui.die(f"{spec}: {node} can't be reached: {e}")
        self.os = str((info.get("system") or {}).get("os") or "linux")

    def request(self) -> dict | None:
        return None                     # the node's environments: it resolves and builds them

    def licences(self) -> list[str]:
        """The licences its environment needs, as this computer resolves it for the node's system:
        asked for here before the run (core.licences_first), sent with each command."""
        from .. import toolsets
        try:
            req = Host.request(self)
        except ui.Fatal:
            return []                       # the node says why
        family = {"macos": "conda-macos", "windows": "conda-windows"}.get(self.os, "conda-linux")
        return toolsets.needs_licences(req["toolsets"], family) if req else []

    def describe(self) -> dict:
        return {"kind": "host", "name": self.name, "node": self.node, "on": self.local,
                **({"work": self.work} if getattr(self, "work", "") else {})}

    def cpus(self) -> int | None:
        return None

    def _api(self, method: str, tail: str, body=None, timeout: float | None = 120):
        try:
            return self.c.request(method, f"/nodes/{self.node}/hostwork{tail}", body, timeout=timeout)
        except Exception as e:  # noqa: BLE001 - the node's own words (refused, not allowed)
            raise ui.Fatal(f"{self.spec}: {e}") from None

    def start(self, ctx) -> None:
        self.status("sending the source")
        self._send(ctx, ctx.source.tar("src") if ctx.source.root else _empty_src())

    def _send(self, ctx, data: bytes) -> None:
        """A work folder on the node with this tar (src/...) as its source."""
        try:
            up = self.c.request("POST", f"/nodes/{self.node}/uploads?name=source.tar", data, timeout=600)
        except Exception as e:  # noqa: BLE001
            raise ui.Fatal(f"{self.spec}: sending the source to {self.node}: {e}") from None
        made = self._api("POST", "", {"upload": up["id"], "spec": self.local, "name": ctx.name, "rid": ctx.rid}, timeout=600)
        self.wid, self.work = made["id"], made["path"]
        ctx.sink.note(f"on {self.node}: {self.work} ({len(data) >> 10} KB of source)"
                      + (f"; {self.node}'s record of it: run {made['run']}" if made.get("run") else ""))

    def variables(self, ctx) -> dict[str, str]:
        return ctx.base_vars()              # the node adds WJTEST_OUT, WJTEST_CACHE and the tools' caches

    def proc(self, ctx, command: str) -> Proc:
        token = self._api("POST", f"/{self.wid}/command", {
            "spec": self.local, "tools": self.tools, "command": command,
            "vars": {**self.variables(ctx), **ctx.secret_values}, "secrets": sorted(ctx.secret_values),
            "licenses": self._licences(),
            **({"toolsets_defs": defs} if (defs := self._toolsets()) else {}),
            **({"device_presets": dp} if (dp := self._presets()) else {}),
            "cache_key": ctx.cache_key or "",
            "shell": ctx.shell_path(), "rid": ctx.rid})["token"]
        return Proc([sys.executable, "-m", "wjtest", "relay-run", self.node, self.wid, token], env=dict(os.environ),
                    tty_stdin=True)

    def _licences(self) -> dict[str, dict]:
        """This computer's own acceptances its environment needs (licenses.to_send)."""
        from .. import licenses
        return licenses.to_send(self.licences())

    def _presets(self) -> dict:
        """The lab's device presets its command uses, as this computer defines them (NodeAndroid's)."""
        return {}

    def _toolsets(self) -> dict:
        """The toolsets of this computer's own its environment has, for the node to build it
        (usertoolsets.bundle: reviewed here first)."""
        from .. import usertoolsets
        try:
            req = Host.request(self)
        except ui.Fatal:
            return {}
        return usertoolsets.bundle(req["toolsets"]) if req else {}

    def mark(self, ctx) -> None:
        self.t0 = float(self._api("GET", f"/{self.wid}")["now"]) - 1

    def collect(self, ctx) -> tuple[list[dict], list[Path]]:
        listed = self._api("GET", f"/{self.wid}/files")
        src = [f for f, _ in listed["src"]]
        new = [f for f, t in listed["src"] if t >= self.t0]
        arts = ctx.out / "artifacts"
        wanted = [*(f"src/{f}" for f in select(src, ctx.artifacts)), *(f"out/{f}" for f, _ in listed["out"])]
        if wanted:
            self._fetch_into(wanted, arts)
        got = self._fetch_into([f"src/{f}" for f in select(new, ctx.reports)], ctx.out / "reports")
        reps = [ctx.out / "reports" / g for g in got]
        return _listed(arts), reps

    def _fetch_into(self, rels: list[str], dest: Path) -> list[str]:
        """Those files from the node into dest, without their src/ or out/ prefix."""
        if not rels:
            return []
        data = self._api("POST", f"/{self.wid}/fetch", {"files": rels}, timeout=600)
        with tempfile.TemporaryDirectory() as tmp:
            names = _extract(io.BytesIO(data), Path(tmp))
            out = []
            for n in names:
                rel = n.split("/", 1)[1] if "/" in n else n
                d = dest / rel
                d.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(Path(tmp) / n), d)
                out.append(rel)
        return out

    def shell(self, ctx) -> None:
        ui.die(f"{self.spec}: a shell on {self.node}'s computer: wjtest term --on {self.node}")

    def finish(self, ctx, keep: bool) -> dict | None:
        if not self.wid:
            return None
        with contextlib.suppress(ui.Fatal):
            self._api("POST", f"/{self.wid}/end", {"kept": keep})       # the node's record of it
        if keep:
            ctx.sink.note(f"kept on {self.node}: {self.work}")
            return None
        with contextlib.suppress(ui.Fatal):
            self._api("DELETE", f"/{self.wid}")
        return None


class NodeAndroid(NodeHost):
    """<node>/android-35@host (or <node>/android-35@host/<serial>): an Android device on a node's
    computer, for a try. The APK goes to the node as the work's only file, and the node's own
    wjtest tries it there (`wjtest android open --check`, checks/androidtry.py): on a device
    started for it and stopped after, or on the running one named (the run's user's). Its
    report (results.json, report.md, shots) comes back into the try's folder."""

    kind = "android"

    def __init__(self, spec: str, node: str, local: str, layout: config.Layout, project=None):
        from ..mobile import android
        super().__init__(spec, node, android.HOST, layout, project)
        self.device, on = android.parse(local) or ("", "")
        self.api = android.api_of(self.device)
        self.attach = on.partition("/")[2]
        self.os = "android"
        from .. import hostenvs
        self.arch = hostenvs._arch()           # not the node's, but its device's image is its own CPU's

    def describe(self) -> dict:
        return {"kind": "android", "name": self.name, "device": self.device, "os": "android", "on": "host",
                "node": self.node, **({"serial": self.attach} if self.attach else {})}

    def _presets(self) -> dict:
        from ..mobile import android, profiles
        m = android.SPEC_RE.match(self.device or "")
        return profiles.carried((m.group(2) if m else "") or "") if not self.attach else {}

    def licences(self) -> list[str]:
        """The licences the node's android-emulator environment needs, if it builds it there."""
        from .. import hostenvs
        from ..mobile import android
        if self.attach:
            return []
        try:
            return hostenvs.licences_needed(android.env_request(self.api))
        except ValueError:
            return []

    def start(self, ctx) -> None:
        self.status("sending the APK")
        f = Path(ctx.o.trying["file"])
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w") as t:
            d = tarfile.TarInfo("src")
            d.type, d.mode = tarfile.DIRTYPE, 0o755
            t.addfile(d)
            t.add(str(f), arcname=f"src/{f.name}", recursive=False)
        self._send(ctx, buf.getvalue())

    def try_command(self, ctx) -> str:
        """What tries the APK on the node: its own wjtest's `android open --check`."""
        from ..mobile import android
        t = ctx.o.trying["try"]
        on = f"{android.HOST}/{self.attach}" if self.attach else android.HOST
        keep = ["--keep"] if ctx.o.keep else ["--keep-failed"] if ctx.o.keep_failed else []
        words = ["android", "open", Path(ctx.o.trying["file"]).name, "--on", on, "--device", self.device, "--check",
                 "--wait", f"{t.wait_s:g}", *(["--app", t.app] if t.app else []), *keep]
        return '"$WJTEST_PYTHON" -m wjtest ' + " ".join(shlex.quote(w) for w in words) + ' --out "$WJTEST_OUT"'

    def collect(self, ctx) -> tuple[list[dict], list[Path]]:
        """The try's report from the node's out/ into the try's own folder (as a try here writes it)."""
        listed = self._api("GET", f"/{self.wid}/files")
        self._fetch_into([f"out/{f}" for f, _ in listed["out"]], ctx.out)
        return [], []

    def finish(self, ctx, keep: bool) -> dict | None:
        """The work folder removed; a device the node left running (--keep) is the run's kept
        one: <node>/host/<serial>."""
        kept = None
        with contextlib.suppress(OSError, ValueError, KeyError):
            d = json.loads((ctx.out / "device.json").read_text())
            kept = {"device": d["device"], "ref": f"{self.node}/{d['ref']}"}
            (ctx.out / "device.json").unlink()
            ctx.sink.note(f"{self.device} left running on {self.node}: wjtest shot {kept['ref']}; wjtest release {kept['ref']}")
        super().finish(ctx, False)
        return kept


def _empty_src() -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as t:
        d = tarfile.TarInfo("src")
        d.type, d.mode = tarfile.DIRTYPE, 0o755
        t.addfile(d)
    return buf.getvalue()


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
        self.seat = None                       # its place on a network (--network)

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
                                         files=ctx.setup_files, sudo=ctx.sudo, use=getattr(ctx, "use", f"run {ctx.name}"))
        self.work = f"/src/{ctx.source.name}"
        self.cname = f"wjtest-run-{ctx.rid.removeprefix('r-')}-{envmod.slug(self.target or self.base)}"[:63]
        args = [self.e, "run", "-d", "--init", "--name", self.cname, "--label", f"wjtest.run={ctx.rid}",
                "--shm-size=512m", "--entrypoint", "sleep"]
        if self.e == "podman":
            args.append("--userns=keep-id")
        allowed = not self.target or cp.network_allowed(self.target)
        if ctx.network:
            from .networks import Seat
            self.seat = Seat(config.Layout(), ctx.network, "run", self.cname, ctx.as_name or "", self.target or self.base.split("/")[-1],
                             allowed)
            args += self.seat.args()
            ctx.sink.note(f"on the network {ctx.network} as {self.seat.name}")
        elif ctx.offline or not allowed:
            args += ["--network", "none"]           # --offline, or the target's network setting
        if ctx.mount and ctx.source.root:
            args += ["-v", f"{ctx.source.root}:{self.work}"]
        if ctx.cache_key:
            vol = f"wjtest-cache-{envmod.slug(ctx.cache_key)}-{envmod.slug(self.target or self.base)}"
            args += ["-v", f"{vol}:/cache"]
        r = subprocess.run([*args, self.image, "infinity"], capture_output=True, text=True)
        if r.returncode != 0:
            if self.seat:
                self.seat.leave()
            ui.die(f"could not start a container from {self.image}: {r.stderr.strip()}")
        if self.seat:
            self.seat.arrived()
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
        if self.seat:
            self.seat.leave()
        return None


# ---- VMs ----------------------------------------------------------------------------------------

class VM(Target):
    """A machine (a fresh lease, on the run's layer) or a running instance (held)."""

    kind = "vm"
    want = None               # the target it was picked for
    reuse = False             # a layer with more is fine (reuse = "more")
    memory_mb = 0             # at least this much memory for its VM (0: the machine's own)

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
            from . import netvm
            try:
                # ends_with_hold: ended by wjtestd should this run die holding it (killed: no release of ours).
                self.lease = netvm.lease(self.c, self.layout, self.node, {
                    "target": f"qemu:{self.machine}", "env": dict(os.environ), "layer": self.key or "",
                    **({"memory_mb": self.memory_mb} if self.memory_mb else {}), "ends_with_hold": True}, ctx.network, ctx.as_name)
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
        """The lease released. This run's hold was closed just before (stack.close()); a node hears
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


# ---- an Android device ------------------------------------------------------------------------------

class AndroidDevice(VM):
    """An Android device (mobile/android.py): a fresh VM of a Linux machine on the android-emulator
    environment of its Android version, with more memory, and its emulator started from the device's clean snapshot
    (android-35@vm:debian-13-xfce). Its system is android: what runs on it is an app (a try's
    APK), through adb."""

    kind = "android"
    profile = ""                    # its hardware (mobile/profiles.py), "" the environment's own device

    def __init__(self, spec: str, layout: config.Layout, project=None):
        from ..mobile import android
        device, on = android.parse(spec) or ("", "")
        if not device:
            ui.die(f"{spec}: an Android device is android-<API>@vm:<machine> (android-35@vm:debian-13-xfce)")
        self.device, self.api = device, android.api_of(device)
        self.profile = android.profile_of(device)
        super().__init__(f"{android.env_name(self.api)}@{on.removeprefix('vm:')}", layout, project)
        if self.os != "linux" or self.physical:
            ui.die(f"{spec}: Android devices run on a Linux machine's VM (nested KVM), not on {self.machine}")
        self.spec = self.name = spec
        self.os = "android"
        self.memory_mb = android.MEMORY_MB
        self.window = True              # in the VM's desktop, seen as its screen
        self.dev = None

    def describe(self) -> dict:
        return {**super().describe(), "kind": "android", "name": self.name, "device": self.device, "os": "android"}

    @contextlib.contextmanager
    def _vm_os(self):
        """The VM's own steps (start, finish) see the Linux machine it is."""
        self.os = "linux"
        try:
            yield
        finally:
            self.os = "android"

    def start(self, ctx) -> None:
        from ..mobile import android
        with self._vm_os():
            super().start(ctx)
        self.status("starting the device")
        ctx.sink.note(f"{self.device}: starting the emulator in {self.ref}")
        self.dev = android.Device(android.VMHost(self.vm), self.api, self.profile)
        secs = self.dev.start(window=self.window)
        ctx.sink.note(f"{self.device}: booted in {secs:.1f} s ({android.SERIAL} in {self.ref})")

    def _local_cache(self, ctx) -> Path | None:
        return None                     # nothing is built on a device: no build cache in or out

    def finish(self, ctx, keep: bool) -> dict | None:
        if self.dev and not keep:
            with contextlib.suppress(Exception):
                self.dev.stop()
        with self._vm_os():
            kept = super().finish(ctx, keep)
        if kept:
            kept["device"] = self.device
        return kept


class AndroidHost(Target):
    """An Android device on this computer (android-35@host): the emulator headless in the
    android-emulator environment here (mobile/android.py: LocalHost), started from its clean
    snapshot for the run and stopped after it (--keep: left running, wjtest android down
    host/<serial>); android-35@host/<serial>: a device running here already (the run's user's,
    a kept one perhaps), used as it is and left running.
    Its system is android: what runs on it is an app (a try's APK), through adb. Physical's
    setting decides whether this computer may be used."""

    kind = "android"
    os = "android"
    on_host = True

    def __init__(self, spec: str, layout: config.Layout, project=None):
        from ..catalog import engines
        from ..mobile import android
        super().__init__(spec)
        engines.refuse_off("devices")
        self.device, on = android.parse(spec) or ("", "")
        self.attach = on.partition("/")[2]          # host/<serial>: a running device (a phone), used and left running
        if self.attach:                             # whichever version it is: android@host/<phone>
            self.api, self.profile = android.version_of(self.device), android.profile_of(self.device)
        else:
            self.api, self.profile = android.api_of(self.device), android.profile_of(self.device)
        self.phone = ""                             # a phone's serial, held for the run (mobile/phones.py)
        self.lease: str | None = None               # the started device's lease (mobile/devleases.py)
        self.layout, self.project = layout, project
        self.dev = None
        from .. import hostenvs
        self.arch = hostenvs._arch()                # the device's image is this computer's CPU's

    def describe(self) -> dict:
        return {"kind": "android", "name": self.name, "device": self.device, "os": "android", "on": "host",
                **({"serial": self.dev.serial} if self.dev else {})}

    def cpus(self) -> int | None:
        return None

    def licences(self) -> list[str]:
        """The licences its environment needs, if it isn't built here yet (asked for before the
        run: core.licences_first)."""
        from .. import hostenvs
        from ..mobile import android
        if self.attach:
            return []                           # a device running already: nothing built
        try:
            return hostenvs.licences_needed(android.env_request(self.api))
        except ValueError:
            return []

    def start(self, ctx) -> None:
        from ..mobile import android
        if self.attach:
            self._attach(ctx)
            return
        from ..mobile import devleases
        self.status("its environment")
        self.dev = android.on_host(self.api, ctx.layout, profile=self.profile)
        # Its lease first: the memory it takes, waited for in turn (Activity shows why).
        self.status("waiting for its turn")
        self.lease = devleases.ask(ctx.layout, "device:" + android.device_spec(self.api, self.profile),
                                   label=f"run {ctx.rid}", say=ctx.sink.note)
        self.status("starting the device")
        ctx.sink.note(f"{self.device}: starting the emulator on this computer (headless)")
        try:
            secs = self.dev.start(window=False, holder=f"run {ctx.rid}")
        except BaseException:
            devleases.end(ctx.layout, self.lease, "it didn't start")
            self.lease = None
            raise
        devleases.bind(ctx.layout, self.lease, self.dev.serial)
        ctx.sink.note(f"{self.device}: booted in {secs:.1f} s ({self.dev.serial} on this computer)")

    def _attach(self, ctx) -> None:
        """The running device of that serial, if it is this device and its holder is who runs
        this (the account, or the agent it runs for): a run never takes another's device."""
        import getpass
        from .. import agents
        from ..mobile import android
        h = android.LocalHost.current(ctx.layout, self.attach)
        d = android.host_device(self.attach, ctx.layout)
        if d is None:
            raise ui.Fatal(f"no device {self.attach} on this computer (wjtest android list)")
        me = {getpass.getuser(), agents.current() or getpass.getuser()}
        if d.get("phone"):
            # A phone: anyone's who may test here, one run at a time (the others wait).
            from ..mobile import phones
            if self.api and d["device"] not in ("android", f"android-{self.api}"):
                raise ui.Fatal(f"{d['phone']} is an {d['device']}, not android-{self.api}")
            ctx.sink.note(f"{d['phone']}: holding it for this run")
            phones.hold(d["serial"], f"run {ctx.rid}", os.getpid(), ctx.layout, label=f"run {ctx.rid}", say=ctx.sink.note)
            self.phone = d["serial"]
        else:
            if d["holder"] and d["holder"] not in me:
                raise ui.Fatal(f"{self.attach} is {d['holder']}'s device: a run uses only its own user's")
            # android-35@host/<serial> takes any profile of that version; android-35:tablet@... that one.
            want = android.device_spec(self.api, self.profile)
            if d["device"] and d["device"] != want and (self.profile or d["device"].split(":")[0] != want):
                raise ui.Fatal(f"{self.attach} is an {d['device']}, not {want}")
        self.dev = android.Device(h, self.api or android.DEFAULT_API)
        if not self.dev.booted():
            if d.get("phone"):
                from ..mobile import phones
                why = phones.health(phones.find(d["serial"], ctx.layout) or {"serial": d["serial"]}, ctx.layout).get("why")
                raise ui.Fatal(f"{d['phone']} isn't answering: {why or 'is it plugged in?'}")
            raise ui.Fatal(f"{self.attach} isn't answering (still booting, or stopped)")
        ctx.sink.note(f"{self.device}: the phone {d['phone']} ({d.get('model') or d['serial']}); the apps the run installs "
                      "removed after" if d.get("phone") else
                      f"{self.device}: the running device {self.attach} on this computer"
                      + (f" (kept device {h.kept})" if h.kept else "") + "; left running after")

    def proc(self, ctx, command: str) -> Proc:
        raise ui.Fatal(f"{self.spec}: an Android device runs an app a build made, not commands")

    def finish(self, ctx, keep: bool) -> dict | None:
        if not self.dev:
            return None
        if self.phone:
            from ..mobile import phones
            with contextlib.suppress(Exception):
                gone = phones.release(self.phone, os.getpid(), ctx.layout)
                if gone:
                    ctx.sink.note(f"removed from the phone: {', '.join(gone)}")
            self.phone = ""
            return None
        if self.attach:
            # The user's running device: left running, as the run's (Rebuild & reinstall on it).
            return {"device": self.device, "ref": f"host/{self.dev.serial}"}
        if keep:
            ref = f"host/{self.dev.serial}"
            ctx.sink.note(f"{self.device} left running on this computer: wjtest android shot {ref}; wjtest android down {ref}"
                          + (" (it stops when idle, as a lease does)" if self.lease else ""))
            return {"device": self.device, "ref": ref}
        with contextlib.suppress(Exception):
            self.dev.stop()
        from ..mobile import devleases
        devleases.end(ctx.layout, self.lease)
        return None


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
    here = spec == "host" or spec.endswith(("@host", "/host"))
    picked = tg.concrete(spec, layout, project) if not here and not spec.startswith(("docker:", "image:")) else None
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
        # In its environment on this computer. Homebrew and MSYS2, added for a recipe's brew or
        # msys2 packages (or --check-formula), stay the computer's own: those aren't installed.
        own = {str(x).split("=")[0] for x in ctx.eff.get("toolsets") or []}
        if req.get("packages"):
            ui.warn(f"{t.spec}: packages ({', '.join(p for v in req['packages'].values() for p in v)}) "
                    "aren't installed on this computer; it uses what it has")
        t.tools = [x for x in req["toolsets"] if x.split("=")[0] not in ("homebrew", "msys2") or x.split("=")[0] in own]
        if t.tools:
            ctx.sink.note(f"toolsets: {', '.join(t.tools)}")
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
    from . import nodehost
    if (on_node := nodehost.parse(spec, layout)):
        return NodeHost(spec, *on_node, layout, project)            # a node's own computer
    if (on_node := nodehost.parse_device(spec, layout)):
        return NodeAndroid(spec, *on_node, layout, project)         # an Android device on a node's computer
    if spec == "host":
        # This computer, as the Physical page's: off with it ([engines] physical).
        from ..catalog import engines
        engines.refuse_off("physical")
        return Host(spec)
    from ..mobile import android
    if (dev := android.parse(spec)) and (dev[1] == android.HOST or dev[1].startswith(android.HOST + "/")):
        return AndroidHost(spec, layout, project)                   # an Android device on this computer
    if spec.endswith("@host") and spec != "@host" and not spec.startswith(("docker:", "vm:")):
        from ..catalog import engines
        engines.refuse_off("physical")
        return Host(spec, project)              # an environment on this computer
    # docker:<name> and vm:<name> say which, where a name is both a Docker target (or one's
    # alias) and a machine.
    if spec.startswith("docker:"):
        return Container(spec, project)
    if spec.startswith("vm:"):
        return VM(spec.removeprefix("vm:"), layout, project)
    if android.parse(spec):
        return AndroidDevice(spec, layout, project)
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
