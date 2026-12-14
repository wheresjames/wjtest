"""Install and run checks: an installer installed in a fresh VM with nobody
at the screen, then checked. A run of its own (Activity, its log, Stop), with a report: the
standard results.json, a report.md and a screenshot, in ~/.local/share/wjtest/runs/starts/.

    I1  copied in       the file reached the VM (a link: fetched there, or here and copied)
    I2  installed       the installer ran and said so (its exit status)
    I3  what it added   the files (deb/rpm: the package's list), the apps (flatpak, snap),
                        the programs (Windows: Add/Remove Programs), before and after
    I4  launcher        its application menu entry (.desktop; Windows: a new Start menu shortcut)
    I5  starts          launched in the desktop session, still running 12 s later (a new process
                        of tester's; with [try] window, a window with that in its title), a
                        screenshot either way. One that ends first fails it, at once, saying
                        how: aborted, crashed, its exit status, its last output (a [try] app
                        on Linux and macOS), or Windows' or macOS's record of the crash

Every kind products.py knows: Linux (.deb, .rpm, .AppImage, .flatpak, .snap, archives), Windows
(.msi, Inno Setup and NSIS .exe, others with [install] args, .zip), macOS (.pkg, .dmg, .zip).
A recipe's [try] (the try stage) says which program to start, with what, and the window
to wait for; a run's try stage calls check() with them (run/core.py).
"""

from __future__ import annotations

import json
import re
import shlex
import subprocess
import threading
import time
from dataclasses import dataclass, field, replace
from pathlib import Path

from .. import config
from . import launch, products
from .. import ui, util
from ..providers import qemu

_pq = util.ps_quote          # a PowerShell string in single quotes

WAIT_S = 12
_out = threading.local()         # a run's try stage: its log instead of the terminal (say())


def say(text: str) -> None:
    f = getattr(_out, "say", None)
    if f:
        for line in text.rstrip().splitlines():
            f(line)
    else:
        print(text.rstrip(), flush=True)


@dataclass
class Try:
    """[try] for one system: the program (a path in the guest; ~ and {programs} put in), its
    arguments, a window title to wait for, how long, and whether to take a screenshot;
    install_args: an installer's own ([install] args); env: variables set for the app;
    software_gl: on Windows, Mesa's software OpenGL (llvmpipe) put beside the app."""
    app: str = ""
    args: list[str] = field(default_factory=list)
    window: str = ""
    wait_s: float = WAIT_S
    screenshot: bool = True
    install_args: str = ""
    env: dict[str, str] = field(default_factory=dict)      # set for the app ([try] env)
    software_gl: bool = False                               # Windows: Mesa's OpenGL beside the app
    gl_files: list = field(default_factory=list)            # ...its DLLs, fetched here (_check)


class _Checks:
    def __init__(self, out: Path):
        self.out = out
        self.results: list[dict] = []

    def add(self, cid: str, name: str, result: str, t0: float, details=(), evidence=()) -> str:
        self.results.append({"id": cid, "name": name, "result": result, "seconds": round(time.time() - t0, 1),
                             "details": [str(x) for x in details], "evidence": [list(e) for e in evidence]})
        line = f"{cid} {name}: {result}" + (f" ({details[0]})" if details else "")
        if getattr(_out, "say", None):
            say(("✓ " if result == "PASS" else "- " if result == "SKIP" else "✗ ") + line)
        else:
            (ui.ok if result == "PASS" else ui.meh if result == "SKIP" else ui.bad)(line)
        return result


def try_from_run(run_dir: str, vm: qemu.VM) -> Try | None:
    """The [try] of the run in run_dir (its run.json's options), for vm's system: the program
    to start and with what. None when it has none."""
    from types import SimpleNamespace
    from ..run import core, spec
    try:
        r = json.loads((Path(run_dir) / "run.json").read_text())
    except (OSError, ValueError):
        say(f"{run_dir}: no run.json there: started without its [try]")
        return None
    o = r.get("options") or {}
    if not o.get("try") and not o.get("install"):
        return None
    values = spec.builtins(vm.g.os, vm.g.arch, vm.g.name, str(r.get("name") or ""))
    try:
        return core.try_spec(SimpleNamespace(try_=o.get("try") or {}, install=o.get("install") or {}), vm.g.os, values)
    except ui.Fatal as e:
        say(f"its [try]: {e}")
        return None


def run(vm: qemu.VM, layout: config.Layout, file: str, fname: str, dest: str, t: Try | None = None,
        hand_over: bool = False) -> int:
    """Installs `file` (a path here or a link) in the running VM and checks it, as a recorded
    run with a report. t: the program to start (a run's [try]); hand_over: the machine is used
    afterwards (said in the run). Its exit status: 0 when nothing failed."""
    from .. import reporting
    from ..cli.guestcmds import run_target
    from ..run.core import recorded
    root = layout.root / "runs" / "starts" / util.run_id()
    out = root / vm.g.slug
    what = "install and start" if hand_over else "install and check"
    with recorded(layout, "install-check", run_target(vm), out, label=f"{what} {fname}",
                  command=f"wjtest open {vm.g.ref} --file {file} --install --check" + (" --hand-over" if hand_over else "")) as rec:
        rec.rc = check(vm, layout, file, fname, dest, out, t)
        if hand_over:
            say(f"{vm.g.ref} stays up for interactive use: its screen is in Running (released when closed there, or when idle)")
    reporting.finish(root, "check", None)        # never fails the run: a warning at worst
    return rec.rc


def _sh(vm: qemu.VM, script: str) -> tuple[int, str]:
    r = subprocess.run(vm.argv("sh -s"), input=script, text=True, capture_output=True, env=qemu.ssh_env())
    out = (r.stdout or "") + (r.stderr or "")
    if out.strip():
        say(out)
    return r.returncode, out


def _ps(vm: qemu.VM, script: str) -> tuple[int, str]:
    from ..cli.guestcmds import windows_ps
    return windows_ps(vm, script)


def check(vm: qemu.VM, layout: config.Layout, file: str, fname: str, dest: str, out: Path,
          t: Try | None = None, log=None) -> int:
    """I1-I5 for one file on a running machine. t: a recipe's [try] for its system. log: where
    the lines go (a run's log), instead of the terminal."""
    _out.say = log
    try:
        return _check(vm, layout, file, fname, dest, out, t or Try())
    finally:
        _out.say = None


def program_for(path: Path) -> str:
    """The system a program file is for (linux, macos, windows), "" if it isn't one."""
    from . import pkgcheck
    b = pkgcheck.read(path, path.name)
    return {"elf": "linux", "macho": "macos", "pe": "windows"}.get(b.fmt, "") if b and b.program else ""


def _program(vm, c: _Checks, dest: str, fname: str, out: Path, t: Try) -> None:
    """A program copied into a folder of its own (~/Applications/<name>, on Windows
    %LOCALAPPDATA%\\Programs\\<name>) and started: [try] app, else it."""
    t0 = time.time()
    name = Path(fname).name
    if vm.g.windows:
        to = "C:\\Users\\tester\\AppData\\Local\\Programs\\" + products.stem(fname)
        rc, log = _ps(vm, f"$ErrorActionPreference = 'Stop'\nNew-Item -ItemType Directory -Force {_pq(to)} | Out-Null\n"
                          f"Copy-Item -Force {_pq(launch.windows_path(dest))} {_pq(to + chr(92) + name)}\n'copied'")
        app = f"{to}\\{name}"
    else:
        to = f"~/Applications/{products.stem(fname)}"
        rc, log = _sh(vm, f"set -e\nmkdir -p {to}\ncp {launch.home_path(dest)} {to}/{shlex.quote(name)}\n"
                          f"chmod +x {to}/{shlex.quote(name)}\n")
        app = f"{to}/{name}"
    if c.add("I2", "installed", "PASS" if rc == 0 else "FAIL", t0, [f"copied into {to}" if rc == 0 else f"exit status {rc}",
                                                                   *log.strip().splitlines()[-3:]]) != "PASS":
        return
    c.add("I3", "what it added", "PASS", time.time(), [app])
    t.app = t.app or app
    if _app_there(vm, c, t):
        _start_app(vm, c, out, t)


# Mesa for Windows (mesa-dist-win), whose opengl32.dll beside a program gives it OpenGL 4.5 drawn
# by the CPU (llvmpipe), where Windows without a GPU driver (a VM) has 1.1.
MESA_VERSION = "26.3.1"
MESA_URL = f"https://github.com/pal1000/mesa-dist-win/releases/download/{MESA_VERSION}/mesa3d-{MESA_VERSION}-release-msvc.7z"
MESA_SHA256 = "64e84cf13d67dd354640bf443ed0445e6a83afd06a5729f0750b3744d633b3f1"
MESA_FILES = ("opengl32.dll", "libgallium_wgl.dll")


def mesa_files(layout: config.Layout) -> list[Path]:
    """Mesa's x64 OpenGL DLLs, fetched once into downloads/ (checked against MESA_SHA256)."""
    import hashlib
    import shutil
    import subprocess
    d = layout.downloads / f"mesa-{MESA_VERSION}"
    files = [d / n for n in MESA_FILES]
    if all(f.exists() for f in files):
        return files
    sz = shutil.which("7zz") or shutil.which("7z")
    if not sz:
        raise ui.Fatal("software OpenGL on Windows: unpacking Mesa needs 7-Zip (7z) on this computer")
    arc = layout.downloads / Path(MESA_URL).name
    if not arc.exists():
        say(f"downloading Mesa {MESA_VERSION} (software OpenGL for Windows)")
        part = arc.with_name(arc.name + ".part")
        if not util.curl(MESA_URL, part, "-C", "-"):
            raise ui.Fatal(f"software OpenGL on Windows: couldn't download {MESA_URL}")
        part.rename(arc)
    h = hashlib.sha256()
    with open(arc, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    if h.hexdigest() != MESA_SHA256:
        arc.unlink()
        raise ui.Fatal(f"software OpenGL on Windows: {arc.name} isn't the expected file (sha256)")
    tmp = d.with_name(d.name + ".tmp")
    shutil.rmtree(tmp, ignore_errors=True)
    r = subprocess.run([sz, "e", "-y", f"-o{tmp}", str(arc), *[f"x64/{n}" for n in MESA_FILES]],
                       capture_output=True, text=True, timeout=300)
    if r.returncode or not all((tmp / n).exists() for n in MESA_FILES):
        shutil.rmtree(tmp, ignore_errors=True)
        raise ui.Fatal(f"software OpenGL on Windows: couldn't unpack {arc.name}")
    shutil.rmtree(d, ignore_errors=True)
    tmp.rename(d)
    return files


def _check(vm: qemu.VM, layout: config.Layout, file: str, fname: str, dest: str, out: Path, t: Try) -> int:
    from ..cli.guestcmds import bring_in
    c = _Checks(out)
    if t.software_gl and vm.g.windows and t.app:
        try:
            t = replace(t, gl_files=mesa_files(layout))
        except ui.Fatal as e:
            say(f"{e}: trying it without")
    out.mkdir(parents=True, exist_ok=True)
    (out / "shots").mkdir(exist_ok=True)
    want, kind = products.kind_of(fname)
    ext = products.ext_of(fname)
    info = {"installer": fname, "source": file, "machine": vm.g.ref, "os": vm.g.os, "kind": kind,
            **({"app": t.app} if t.app else {}), **({"window": t.window} if t.window else {})}
    local = None if launch.URL_RE.match(file) else Path(file).expanduser()
    # A program of the machine's system, not an installer: copied into a folder of its own and
    # started (a bare build output; a Windows .exe that's neither Inno Setup nor NSIS, without
    # [install] args, is taken for a portable program).
    if local is not None and (not kind or kind == "exe" and not t.install_args and not products.exe_kind_of(local)) \
            and program_for(local) == vm.g.os:
        kind = info["kind"] = "program"
    if not kind or (want and want != vm.g.os) or (kind == "tar" and vm.g.windows):
        t0 = time.time()
        c.add("I1", "copied in", "ERROR", t0, [f"{fname} can't be checked on {vm.g.os} ({want or kind or 'not an installer'})"])
        return _write(c, out, info)
    t0 = time.time()
    try:
        bring_in(vm, file, local, dest, layout)
    except ui.Fatal as e:
        c.add("I1", "copied in", "FAIL", t0, [str(e)])
        return _write(c, out, info)
    c.add("I1", "copied in", "PASS", t0, [dest])
    if kind == "program":
        _program(vm, c, dest, fname, out, t)
    elif vm.g.windows:
        if kind == "exe" and not t.install_args and local is not None:
            info["installer_kind"] = products.exe_kind_of(local)
        _windows(vm, c, launch.windows_path(dest), fname, out, kind, t, info)
    elif vm.g.macos:
        _macos(vm, c, dest, fname, out, kind, t)
    else:
        _linux(vm, c, dest, fname, ext, out, kind, t)
    return _write(c, out, info)


# ---- a program started, and its window --------------------------------------------------------

def _home(vm, path: str) -> str:
    """~ and {programs} in [try] app for the guest's shell or PowerShell."""
    if vm.g.windows:
        return (path.replace("{programs}", r"C:\Program Files").replace("{localprograms}", r"C:\Users\tester\AppData\Local\Programs")
                .replace("~/", "C:\\Users\\tester\\").replace("/", "\\"))
    return path.replace("{programs}", "/Applications" if vm.g.macos else "/usr/bin")


def _pgrep(vm, name: str) -> str:
    """sh: whether this user runs a process of this name (pgrep -x). Linux keeps 15 characters of
    a name (comm); macOS 26 matches the whole name, older macOS only its first 16 (p_comm): both
    asked."""
    me = '-u "$(id -u)"'
    if not vm.g.macos:
        return f"pgrep -x {me} {shlex.quote(name[:15])}"
    if len(name) <= 16:
        return f"pgrep -x {me} {shlex.quote(name)}"
    return f"{{ pgrep -x {me} {shlex.quote(name)} || pgrep -x {me} {shlex.quote(name[:16])}; }}"


def _mac_exe(vm, app: str) -> str:
    """An .app's executable (CFBundleExecutable), or its name without .app."""
    r = vm.ssh(f"defaults read {shlex.quote(app.rstrip('/') + '/Contents/Info')} CFBundleExecutable", capture=True)
    return (r.stdout or "").strip() or Path(app.rstrip("/")).name.removesuffix(".app")


def _linux_windows(vm) -> tuple[bool, list[str]]:
    """(could list them, the session's window titles): wmctrl or xdotool (X11; KDE and GNOME
    on Wayland have none of these: the process check stands)."""
    r = vm.ssh(". ~/.cache/wjtest/session.env; if command -v wmctrl >/dev/null; then wmctrl -l | cut -d' ' -f5-; "
               "elif command -v xdotool >/dev/null; then for w in $(xdotool search --onlyvisible --name . 2>/dev/null); "
               "do xdotool getwindowname $w; done; else exit 3; fi", capture=True)
    return r.returncode != 3, [x for x in (r.stdout or "").splitlines() if x.strip()]


def _windows_windows(vm) -> tuple[bool, list[str]]:
    """The desktop's window titles: listed in the logged-in session (SSH's has none)."""
    import tempfile
    from ..providers.windows import WIN_PS
    cmd = ('@echo off\r\npowershell -NoProfile -Command "Get-Process | Where-Object MainWindowTitle | '
           'ForEach-Object { $_.MainWindowTitle } | Out-File -Encoding utf8 C:\\wjtest\\run\\titles.txt"\r\n')
    with tempfile.NamedTemporaryFile("w", suffix=".cmd", delete=False, newline="") as f:
        f.write(cmd)
    try:
        if not vm.scp(f.name, "tester@127.0.0.1:C:/wjtest/run/titles.cmd"):
            return False, []
    finally:
        Path(f.name).unlink(missing_ok=True)
    vm.ssh("Remove-Item C:\\wjtest\\run\\titles.txt -ErrorAction SilentlyContinue", quiet=True)
    if vm.ssh(f"{WIN_PS} C:\\wjtest\\wjtest-desktop.ps1 run C:\\wjtest\\run\\titles.cmd 30", quiet=True).returncode != 0:
        return False, []
    for _ in range(10):
        rc, text = _ps(vm, "Get-Content C:\\wjtest\\run\\titles.txt -ErrorAction Stop")
        if rc == 0:
            return True, [x.strip().lstrip("\ufeff") for x in text.splitlines() if x.strip()]
        time.sleep(1)
    return False, []


def _mac_windows(vm) -> tuple[bool, list[str]]:
    r = vm.ssh("osascript -e 'tell application \"System Events\" to get name of every window of "
               "(every process whose background only is false)'", capture=True)
    if r.returncode != 0:
        return False, []
    return True, [x.strip() for x in re.split(r",\s*", (r.stdout or "").strip()) if x.strip() and x.strip() != "missing value"]


def _wait_window(vm, t: Try, t0: float, gone=lambda: "") -> tuple[str, str]:
    """(PASS/FAIL/"", what was seen): a window with t.window in its title within t.wait_s; ""
    when the session's windows can't be listed (the process check decides). gone(): why the
    program is no longer running ("" while it is): a FAIL at once, not after the wait."""
    lister = _windows_windows if vm.g.windows else _mac_windows if vm.g.macos else _linux_windows
    seen: list[str] = []
    while True:
        why = gone()
        if why:
            return "FAIL", why
        ok, seen = lister(vm)
        if not ok:
            return "", "the session's windows couldn't be listed"
        if any(t.window.lower() in w.lower() for w in seen):
            return "PASS", f"a window titled like {t.window!r}"
        if time.time() - t0 > t.wait_s:
            return "FAIL", f"no window titled like {t.window!r} after {int(t.wait_s)} s (windows: {', '.join(seen[:8]) or 'none'})"
        time.sleep(2)


def _shot(vm, out: Path, t: Try) -> list:
    return [["screen", "shots/screen.png"]] if t.screenshot and vm.screenshot(out / "shots" / "screen.png") else []


def one_colour(path: Path) -> bool:
    """Whether a screenshot is all one colour: nothing drawn on the screen it shows."""
    from ..agent.image import Image
    try:
        d = Image.from_png(path.read_bytes()).data
    except (OSError, ValueError, IndexError):
        return False
    return len(d) >= 3 and d == d[:3] * (len(d) // 3)


def _passed_shot(vm, out: Path, t: Try, res: str, details: list[str]) -> tuple[str, list[str], list]:
    """The screenshot for I5, and what it says about a pass: a screen all one colour has nothing
    on it (no display, or the app drew nothing), which fails it, but on macOS, whose VM
    screenshots are black while its session is locked: said, not failed."""
    ev = _shot(vm, out, t)
    if res == "PASS" and ev and one_colour(out / "shots" / "screen.png"):
        if vm.g.macos:
            details = [*details, "the screenshot is all one colour (a Mac VM's often is while its session is locked)"]
        else:
            return "FAIL", [f"{details[0]}, but the screen is all one colour: nothing drawn on it", *details[1:]], ev
    return res, details, ev


# A program started so that how it ends is known: its pid, then its exit status and its output
# (stdout and stderr) in ~/.cache/wjtest/try/. sh -c TRY_WRAP <dir> <program> <args...>
TRY_DIR = "$HOME/.cache/wjtest/try"
TRY_WRAP = '"$@" >"$0/out.txt" 2>&1; echo $? >"$0/rc"'
SIGNALS = {4: "SIGILL", 5: "SIGTRAP", 6: "SIGABRT", 7: "SIGBUS", 8: "SIGFPE", 9: "SIGKILL", 11: "SIGSEGV", 15: "SIGTERM"}
ENDINGS = {"SIGABRT": "aborted", "SIGKILL": "was killed", "SIGTERM": "was stopped"}


def ended(rc: int) -> str:
    """How a program with this exit status (a shell's: 128 + a signal) ended, in words."""
    if rc > 128 and rc - 128 in SIGNALS:
        sig = SIGNALS[rc - 128]
        return f"{ENDINGS.get(sig, 'crashed')} ({sig})"
    return f"exited (status {rc})"


# Exception codes an Application Error event names, in words.
NTSTATUS = {"c0000005": "access violation", "c0000409": "fail-fast: a security check, or abort()",
            "40000015": "abort()", "c0000135": "a DLL it needs is missing", "c000007b": "a DLL of the wrong kind",
            "c0000139": "a DLL lacks a function it needs", "c00000fd": "stack overflow",
            "c000001d": "an instruction this CPU hasn't", "80000003": "a breakpoint (an assert)"}


def windows_crash(text: str) -> list[str]:
    """The lines of an Application Error event (1000) that say how it ended."""
    if not text.strip():
        return []
    want = ("Faulting module name", "Exception code", "Fault offset", "Faulting module path")
    lines = [ln.strip() for ln in text.splitlines() if ln.strip().startswith(want)]
    for i, ln in enumerate(lines):
        m = re.match(r"Exception code:\s*0x([0-9a-fA-F]+)", ln)
        if m and m.group(1).lower() in NTSTATUS:
            lines[i] = f"{ln} ({NTSTATUS[m.group(1).lower()]})"
    return ["Windows recorded it crashing:", *[f"  {ln}" for ln in (lines or _tail(text, 6))]]


def _wrapped_start(vm, app: str, args: list[str], session: bool, where: str | None = None,
                   env: dict[str, str] | None = None) -> bool:
    """app started through TRY_WRAP, in its own folder (as a file manager starts it) or where,
    in a session of its own (on Linux, with the desktop's environment)."""
    q = " ".join(shlex.quote(a) for a in args)
    path = launch.home_path(app) if app.startswith("~/") else shlex.quote(app)
    where = where or (app.rsplit("/", 1)[0] if "/" in app else "~")
    return _sh(vm, (". ~/.cache/wjtest/session.env\n" if session else "")
               + f'd="{TRY_DIR}"; rm -rf "$d"; mkdir -p "$d"\n'
               + f"cd {launch.home_path(where) if where.startswith('~') else shlex.quote(where)}\n"
               + "".join(f"export {k}={shlex.quote(v)}\n" for k, v in (env or {}).items())
               # macOS has no setsid: nohup keeps it going after SSH leaves.
               + f'{"setsid" if session else "nohup"} sh -c {shlex.quote(TRY_WRAP)} "$d" {path} {q} </dev/null >/dev/null 2>&1 &\n'
               + 'echo $! >"$d/pid"\n')[0] == 0


def _wrapped_state(vm) -> tuple[bool, int | None, str]:
    """(still running, its exit status once it has one, the end of its output)."""
    r = vm.ssh(f'd="{TRY_DIR}"; if [ -f "$d/rc" ]; then echo "rc=$(cat "$d/rc")"; '
               f'elif kill -0 "$(cat "$d/pid" 2>/dev/null)" 2>/dev/null; then echo running; else echo gone; fi; '
               f'tail -c 2000 "$d/out.txt" 2>/dev/null', capture=True)
    first, _, rest = (r.stdout or "").partition("\n")
    v = first.strip()[3:]
    rc = int(v) if first.startswith("rc=") and v.lstrip("-").isdigit() else None
    return first.strip() == "running", rc, rest


def _tail(text: str, n: int = 8) -> list[str]:
    return [f"  {x}" for x in text.strip().splitlines()[-n:]]


class _Started:
    """An app started for I5, on one kind of system: start() it, then gone() (why it isn't
    running: "" while it is, or can't tell yet), running(), and why_not() (the system's record
    of its crash). details: what it printed, once known."""

    def __init__(self, vm, app: str, t: Try, t0: float):
        self.vm, self.app, self.t, self.t0 = vm, app, t, t0
        self.name = Path(app.replace("\\", "/")).name
        self.details: list[str] = []

    def start(self) -> bool:
        raise NotImplementedError

    def gone(self) -> str:
        return ""

    def running(self) -> bool:
        return not self.gone()

    def why_not(self) -> list[str]:
        return []

    def after(self) -> str:
        return f"{int(time.time() - self.t0)} s after it was started"


class _WindowsStarted(_Started):
    """Windows: started by a hidden PowerShell in the desktop session that keeps its process: its
    id (to follow it, and a launcher's child it hands over to) and, once it ends, its exit code."""
    DIR = "C:\\wjtest\\run\\try"

    def start(self) -> bool:
        import tempfile
        from ..providers.windows import WIN_PS
        if self.t.gl_files:
            self.put_gl()
        vm, app, d = self.vm, self.app, self.DIR
        args = " ".join(f'"{a}"' if " " in a else a for a in self.t.args)
        watch = (f"$d = {_pq(d)}\r\nRemove-Item -Recurse -Force $d -ErrorAction SilentlyContinue\r\n"
                 "New-Item -ItemType Directory -Force $d | Out-Null\r\n"
                 + "".join(f"$env:{k} = {_pq(v)}\r\n" for k, v in self.t.env.items())
                 + f"try {{ $p = Start-Process -FilePath {_pq(app)} -WorkingDirectory {_pq(app.rsplit(chr(92), 1)[0])} -PassThru"
                 + (f" -ArgumentList {_pq(args)}" if args else "") + " }\r\n"
                 "catch { Set-Content -Encoding UTF8 \"$d\\error.txt\" $_.Exception.Message; exit 1 }\r\n"
                 "$null = $p.Handle\r\n"                     # else ExitCode stays empty
                 "Set-Content -Encoding ASCII \"$d\\pid\" $p.Id\r\n"
                 "$p.WaitForExit()\r\nSet-Content -Encoding ASCII \"$d\\rc\" $p.ExitCode\r\n")
        cmd = ('@echo off\r\nstart "" /MIN powershell -NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass '
               '-File C:\\wjtest\\run\\try-watch.ps1\r\n')
        for body, to in ((watch, "try-watch.ps1"), (cmd, "try-app.cmd")):
            with tempfile.NamedTemporaryFile("w", suffix=Path(to).suffix, delete=False, newline="",
                                             encoding="utf-8-sig" if to.endswith(".ps1") else None) as f:
                f.write(body)
            try:
                vm.scp(f.name, f"tester@127.0.0.1:C:/wjtest/run/{to}")
            finally:
                Path(f.name).unlink(missing_ok=True)
        return vm.ssh(f"{WIN_PS} C:\\wjtest\\wjtest-desktop.ps1 run C:\\wjtest\\run\\try-app.cmd 60", quiet=True).returncode == 0

    def put_gl(self) -> None:
        """Mesa's opengl32.dll (and its driver) beside the app: Windows loads a program's own
        before its 1.1 one. llvmpipe asked for, unless [try] env says otherwise."""
        folder = self.app.rsplit("\\", 1)[0]
        for f in self.t.gl_files:
            self.vm.scp(str(f), f"tester@127.0.0.1:C:/wjtest/run/{f.name}")
        rc, text = _ps(self.vm, "".join(f"Copy-Item -Force {_pq('C:/wjtest/run/' + f.name)} {_pq(folder)}\n"
                                        for f in self.t.gl_files) + "'ok'")
        if "ok" in text:
            self.t = replace(self.t, env={"GALLIUM_DRIVER": "llvmpipe", **self.t.env})
            self.details.append(f"with Mesa {MESA_VERSION}'s software OpenGL (llvmpipe) beside it")
        else:
            self.details.append(f"couldn't put Mesa's OpenGL beside it: {text.strip()[:200]}")

    def state(self) -> tuple[str, str]:
        """(running | handed | gone | error | starting, what goes with it)."""
        stem = Path(self.name).stem
        _, text = _ps(self.vm, f"$d = {_pq(self.DIR)}\n"
                               "if (Test-Path \"$d\\error.txt\") { 'error ' + (Get-Content -Raw \"$d\\error.txt\"); exit }\n"
                               "if (-not (Test-Path \"$d\\pid\")) { 'starting'; exit }\n"
                               "$id = [int](Get-Content \"$d\\pid\" | Select-Object -First 1)\n"
                               "if (-not (Test-Path \"$d\\rc\") -and (Get-Process -Id $id -ErrorAction SilentlyContinue)) { 'running'; exit }\n"
                               # a launcher that started its app and left: a child of it, or one of its name
                               "if ((Get-CimInstance Win32_Process -Filter \"ParentProcessId=$id\" -ErrorAction SilentlyContinue) -or "
                               f"(Get-Process -Name {_pq(stem)} -ErrorAction SilentlyContinue)) {{ 'handed'; exit }}\n"
                               "'gone ' + (Get-Content \"$d\\rc\" -ErrorAction SilentlyContinue | Select-Object -First 1)")
        word, _, rest = text.strip().partition(" ")
        return word, rest.strip()

    def gone(self) -> str:
        word, rest = self.state()
        if word in ("running", "handed", "starting", ""):
            return ""
        if word == "error":
            return f"{self.name} didn't start: {rest}"
        if not rest.lstrip("-").isdigit():
            return f"{self.name} is gone (how it ended wasn't recorded)"
        rc = int(rest) & 0xFFFFFFFF
        code = f"{rc:08x}"
        how = f"exited (status {rc})" if rc < 0x10000 else \
            f"crashed (0x{code}{': ' + NTSTATUS[code] if code in NTSTATUS else ''})"
        return f"{self.name} {how} {self.after()}"

    def running(self) -> bool:
        return self.state()[0] in ("running", "handed")

    def why_not(self) -> list[str]:
        """Application Error (event 1000) about it, since it was started."""
        stem = Path(self.name).stem
        _, text = _ps(self.vm, "Get-WinEvent -FilterHashtable @{LogName='Application'; Id=1000; "
                               f"StartTime=[DateTimeOffset]::FromUnixTimeSeconds({int(self.t0)}).LocalDateTime}} -ErrorAction SilentlyContinue | "
                               f"Where-Object {{ $_.Message -like {_pq('*' + stem + '*')} }} | Select-Object -First 1 | ForEach-Object {{ $_.Message }}")
        return windows_crash(text)


class _MacAppStarted(_Started):
    """A macOS .app: through the wrapper with open -W, which waits while the app runs (whatever
    its process is called) and ends when it does; its output kept (open --stdout/--stderr)."""

    def start(self) -> bool:
        self.exe = _mac_exe(self.vm, self.app)
        self.vm.ssh("mkdir -p ~/.cache/wjtest && touch ~/.cache/wjtest/try-start", quiet=True)
        return _wrapped_start(self.vm, "open", ["-W", "--stdout", f"{TRY_DIR}/app.txt", "--stderr", f"{TRY_DIR}/app.txt",
                                                *[x for k, v in self.t.env.items() for x in ("--env", f"{k}={v}")],
                                                "-a", self.app, *(["--args", *self.t.args] if self.t.args else [])],
                              session=False, where="~")

    def gone(self) -> str:
        up, _, _ = _wrapped_state(self.vm)
        # Or another of its name it handed over to before it left (by name: -f would find the
        # shell asking, whose command line has it too).
        if up or self.vm.ssh_ok(_pgrep(self.vm, self.exe)):
            return ""
        return f"{self.name} ended {self.after()}"

    def why_not(self) -> list[str]:
        """Its crash report (DiagnosticReports, since it was started), and what it printed."""
        vm = self.vm
        r = vm.ssh(f"find ~/Library/Logs/DiagnosticReports -newer ~/.cache/wjtest/try-start -name {shlex.quote(self.exe + '*')} "
                   "2>/dev/null | head -1", capture=True)
        f = (r.stdout or "").strip()
        out_ = vm.ssh(f'tail -c 2000 "{TRY_DIR}/app.txt" 2>/dev/null', capture=True).stdout or ""
        if not f:
            return _tail(out_)
        text = vm.ssh(f"cat {shlex.quote(f)}", capture=True).stdout or ""
        m = re.search(r'"signal"\s*:\s*"(\w+)"', text) or re.search(r"Exception Type:\s*(.+)", text)
        # What the program said as it aborted (Application Specific Information: "asi").
        said: list[str] = []
        try:                                      # an .ips: a line of JSON, then the report's JSON
            asi = json.loads(text.split("\n", 1)[1]).get("asi") or {}
            said = [str(x) for v in asi.values() for x in (v if isinstance(v, list) else [v])]
        except (ValueError, IndexError, AttributeError):
            pass
        return [f"macOS wrote a crash report: {f}" + (f" ({m.group(1)})" if m else ""),
                *[f"  {x[:300]}" for x in said[:4]], *_tail(out_)]


class _WrappedStarted(_Started):
    """Linux, and a plain program on macOS: through the wrapper, so how it ends is known."""

    def start(self) -> bool:
        return _wrapped_start(self.vm, self.app, self.t.args, session=not self.vm.g.macos, env=self.t.env)

    def gone(self) -> str:
        up, rc, text = _wrapped_state(self.vm)
        if up:
            return ""
        if rc is None:
            return f"{self.name} is gone (how it ended wasn't recorded)"
        if rc == 0 and self.vm.ssh_ok(_pgrep(self.vm, self.name)):
            return ""                                    # a launcher that handed over to it and left
        if not self.details:
            self.details.extend(_tail(text))
        return f"{self.name} {ended(rc)} {self.after()}"


def _started(vm, app: str, t: Try, t0: float) -> _Started:
    if vm.g.windows:
        return _WindowsStarted(vm, app, t, t0)
    if vm.g.macos and app.rstrip("/").endswith(".app"):
        return _MacAppStarted(vm, app, t, t0)
    return _WrappedStarted(vm, app, t, t0)


def _start_app(vm, c: _Checks, out: Path, t: Try) -> None:
    """I5 for [try] app: started on the desktop with its arguments, then its window (or, with
    none asked for, still running after the wait). A program that ends before then fails it,
    saying how (aborted, crashed, its exit status) and what it printed, or Windows' or macOS's
    record of its crash."""
    t0 = time.time()
    app = _home(vm, t.app)
    s = _started(vm, app, t, t0)
    if not s.start():
        c.add("I5", "starts", "FAIL", t0, [f"couldn't start {app} on the desktop (someone logged in?)"], _shot(vm, out, t))
        return
    if t.window:
        res, what = _wait_window(vm, t, t0, s.gone)
        if res == "PASS":
            why = s.gone()                               # its window showed, then it ended
            if why:
                res, what = "FAIL", f"{what}, then {why}"
        if res:
            res, lines, ev = _passed_shot(vm, out, t, res, [what, *s.details, *([] if res == "PASS" else s.why_not())])
            c.add("I5", "starts", res, t0, lines, ev)
            return
        say(f"window: {what}; checking the process instead")
    while time.time() - t0 < t.wait_s and not s.gone():
        time.sleep(min(2.0, max(0.0, t.wait_s - (time.time() - t0))))
    why = s.gone()
    up = not why and s.running()
    if not up and not why:
        why = f"{s.name} not running after {int(t.wait_s)} s"
    res, lines, ev = _passed_shot(vm, out, t, "PASS" if up else "FAIL",
                                  [f"{s.name} running after {int(t.wait_s)} s" if up else why, *s.details,
                                   *([] if up else s.why_not())])
    c.add("I5", "starts", res, t0, lines, ev)


def _app_there(vm, c: _Checks, t: Try) -> bool:
    """I4 with [try] app: the program is where the recipe says."""
    t0 = time.time()
    app = _home(vm, t.app)
    if vm.g.windows:
        ok = _ps(vm, f"if (Test-Path -LiteralPath {_pq(app)}) {{ 'yes' }}")[1].strip() == "yes"
    else:
        ok = vm.ssh_ok(f"test -e {launch.home_path(app) if app.startswith('~/') else shlex.quote(app)}")
    return c.add("I4", "launcher", "PASS" if ok else "FAIL", t0, [f"{app} {'is there' if ok else 'is missing'}"]) == "PASS"


# ---- Linux -------------------------------------------------------------------------------------

def _linux(vm: qemu.VM, c: _Checks, dest: str, fname: str, ext: str, out: Path, kind: str = "", t: Try | None = None) -> None:
    t = t or Try()
    d = launch.home_path(dest)
    if kind in ("tar", "zip"):
        _linux_archive(vm, c, d, fname, kind, out, t)
        return
    before_apps = ""
    if ext in (".flatpak", ".snap"):
        before_apps = _sh(vm, "flatpak list --user --app --columns=application 2>/dev/null; snap list 2>/dev/null | "
                              "awk 'NR>1{print $1}'")[1]
    t0 = time.time()
    rc, log = _sh(vm, launch.install_script_linux(dest, fname))
    if c.add("I2", "installed", "PASS" if rc == 0 else "FAIL", t0, [f"exit status {rc}", *log.strip().splitlines()[-5:]]) != "PASS":
        return
    if t.app:
        c.add("I3", "what it added", "PASS", time.time(), [f"{fname} installed"])
        if _app_there(vm, c, t):
            _start_app(vm, c, out, t)
        return
    # What it added, and its launcher.
    t0 = time.time()
    files: list[str] = []
    launcher, desktop_id = "", ""
    if ext in (".deb", ".rpm"):
        q = (f"pkg=$(dpkg-deb -f {d} Package) && dpkg -L \"$pkg\"" if ext == ".deb"
             else f"pkg=$(rpm -qp --qf '%{{NAME}}' {d} 2>/dev/null) && rpm -ql \"$pkg\"")
        r = vm.ssh(q, capture=True)
        files = [x for x in (r.stdout or "").splitlines() if x.startswith("/")]
        desktops = [x for x in files if x.startswith("/usr/share/applications/") and x.endswith(".desktop")]
        if desktops:
            desktop_id = Path(desktops[0]).name
            launcher = desktops[0]
        c.add("I3", "what it added", "PASS" if files else "FAIL", t0,
              [f"{len(files)} files and folders", *files[:40]])
    elif ext == ".appimage":
        c.add("I3", "what it added", "PASS", t0, [f"{dest}, runnable"])
        launcher = dest
    else:
        after = _sh(vm, "flatpak list --user --app --columns=application 2>/dev/null; snap list 2>/dev/null | awk 'NR>1{print $1}'")[1]
        new = sorted(set(after.split()) - set(before_apps.split()))
        c.add("I3", "what it added", "PASS" if new else "FAIL", t0, [f"new: {', '.join(new) or 'nothing'}"])
        if new:
            launcher = new[0]
    t0 = time.time()
    if ext in (".deb", ".rpm"):
        c.add("I4", "launcher", "PASS" if launcher else "SKIP", t0,
              [launcher or "no application menu entry (/usr/share/applications): a command-line tool?"])
    else:
        c.add("I4", "launcher", "PASS" if launcher else "SKIP", t0, [launcher or "nothing to start"])
    # It starts: in the desktop session, still running a little later.
    t0 = time.time()
    shot = out / "shots" / "screen.png"
    if not launcher:
        c.add("I5", "starts", "SKIP", t0, ["nothing to start"])
        return
    if not vm.ssh_ok(launch.SESSION_FRESH):
        for _ in range(40):
            time.sleep(3)
            if vm.ssh_ok(launch.SESSION_FRESH):
                break
        else:
            c.add("I5", "starts", "SKIP", t0, ["no desktop session to start it in"])
            return
    procs = "ps -u tester -o pid= | sort -n"
    before = set(vm.ssh(procs, capture=True).stdout.split())
    if ext in (".deb", ".rpm"):
        start = (f"if command -v gtk-launch >/dev/null; then setsid gtk-launch {shlex.quote(desktop_id[:-8])} >/dev/null 2>&1 & "
                 f"else exe=$(sed -n 's/^Exec=//p' {shlex.quote(launcher)} | head -1 | sed 's/ %[a-zA-Z]//g'); "
                 'setsid sh -c "$exe" >/dev/null 2>&1 & fi')
    elif ext == ".appimage":
        start = f"APPIMAGE_EXTRACT_AND_RUN=1 setsid {d} >/dev/null 2>&1 &"
    elif ext == ".flatpak":
        start = f"setsid flatpak run {shlex.quote(launcher)} >/dev/null 2>&1 &"
    else:
        start = f"setsid snap run {shlex.quote(launcher)} >/dev/null 2>&1 &"
    _sh(vm, ". ~/.cache/wjtest/session.env\n" + start + "\n")
    time.sleep(WAIT_S)
    after = set(vm.ssh(procs, capture=True).stdout.split())
    new = sorted(after - before, key=int)
    names = vm.ssh(f"ps -o comm= -p {','.join(new)}", capture=True).stdout.split() if new else []
    # Not the program: what starting anything brings up (a crashed app's helpers aren't it running).
    names = [n for n in names if n not in LINUX_NOISE and not n.startswith(("gvfs", "xdg-", "at-spi"))]
    evidence = [["screen", "shots/screen.png"]] if t.screenshot and vm.screenshot(shot) else []
    c.add("I5", "starts", "PASS" if names else "FAIL", t0,
          [f"running after {WAIT_S} s: {', '.join(names)}" if names else f"nothing of it running after {WAIT_S} s"], evidence)


LINUX_NOISE = {"ps", "sh", "sort", "setsid", "sshd", "bash", "gtk-launch", "dbus-daemon", "dbus-launch", "dconf-service",
               "pipewire", "wireplumber", "pipewire-pulse", "gio", "kioclient5", "kioclient", "systemd", "(sd-pam)"}


def _linux_archive(vm, c: _Checks, d: str, fname: str, kind: str, out: Path, t: Try) -> None:
    """An archive unpacked into ~/Applications/<name>; its program: [try] app, else the one
    runnable file near its top."""
    t0 = time.time()
    to = f"~/Applications/{products.stem(fname)}"
    unpack = (f"tar -xf {d} -C {to}" if kind == "tar" else
              f"if command -v unzip >/dev/null; then unzip -q -o {d} -d {to}; else python3 -m zipfile -e {d} {to}; fi")
    rc, log = _sh(vm, f"set -e\nrm -rf {to} && mkdir -p {to}\n{unpack}\necho \"unpacked: $(find {to} -type f | wc -l) files\"\n")
    if c.add("I2", "installed", "PASS" if rc == 0 else "FAIL", t0, [f"unpacked into {to}" if rc == 0 else f"exit status {rc}",
                                                                   *log.strip().splitlines()[-3:]]) != "PASS":
        return
    c.add("I3", "what it added", "PASS", time.time(), [log.strip().splitlines()[-1] if log.strip() else to])
    if not t.app:
        r = vm.ssh(f"find {to} -maxdepth 3 -type f -perm -u+x ! -name '*.so*' ! -name '*.dylib' ! -name '*.sh' | head -5",
                   capture=True)
        exes = (r.stdout or "").split()
        if len(exes) != 1:
            c.add("I4", "launcher", "SKIP", time.time(), [f"{len(exes)} programs in it: [try] app says which" if exes else
                                                          "no program in it"])
            return
        t.app = exes[0]
    if _app_there(vm, c, t):
        _start_app(vm, c, out, t)


# ---- Windows (.msi) ----------------------------------------------------------------------------

UNINSTALL = (r"Get-ItemProperty HKLM:\Software\Microsoft\Windows\CurrentVersion\Uninstall\*, "
             r"HKLM:\Software\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\* "
             r"-ErrorAction SilentlyContinue | Where-Object DisplayName | ForEach-Object { $_.DisplayName }")
SHORTCUTS = (r"Get-ChildItem -Recurse -Filter *.lnk ($env:ProgramData + '\Microsoft\Windows\Start Menu\Programs'), "
             r"($env:APPDATA + '\Microsoft\Windows\Start Menu\Programs') -ErrorAction SilentlyContinue | "
             r"ForEach-Object { $_.FullName }")


# What Windows starts by itself now and then: not the program under test.
WINDOWS_NOISE = {"microsoftedgeupdate", "mpsigstub", "taskhostw", "wuaucltcore", "svchost", "conhost", "runtimebroker",
                 "backgroundtaskhost", "searchprotocolhost", "searchfilterhost", "dllhost", "wmiprvse", "tiworker",
                 "trustedinstaller", "msiexec", "powershell", "sshd", "cmd", "wscript", "mousocoreworker", "smartscreen",
                 "compattelrunner", "sppsvc", "audiodg", "werfault", "consent"}


def _windows(vm: qemu.VM, c: _Checks, path: str, fname: str, out: Path, kind: str = "msi", t: Try | None = None,
             info: dict | None = None) -> None:
    t = t or Try()
    if kind == "zip":
        _windows_zip(vm, c, path, fname, out, t)
        return
    progs0 = set(_ps(vm, UNINSTALL)[1].splitlines())
    links0 = set(_ps(vm, SHORTCUTS)[1].splitlines())
    t0 = time.time()
    if kind == "exe":
        made = (info or {}).get("installer_kind") or ("" if t.install_args else _exe_kind_there(vm, path))
        args = t.install_args or products.SILENT.get(made, "")
        if not args:
            c.add("I2", "installed", "ERROR", t0, [f"{fname}: not an Inno Setup or NSIS installer, whose silent switches wjtest "
                                                   "knows: [install] windows = { file = \"...\", args = \"...\" } gives them"])
            return
        if info is not None:
            info["installer_kind"], info["install_args"] = made or "given", args
        argv = ", ".join(_pq(a) for a in shlex.split(args, posix=False))
        _, log = _ps(vm, f"$p = Start-Process {_pq(path)} -ArgumentList {argv} -Wait -PassThru\n'installer: ' + $p.ExitCode")
        m = re.search(r"installer: (-?\d+)", log)
        what = f"{made or 'the installer'} ({args})"
    else:
        _, log = _ps(vm, f"$p = Start-Process msiexec -ArgumentList '/i', '\"{path}\"', '/qn', '/norestart' -Wait -PassThru\n"
                         "'installer: ' + $p.ExitCode")
        m = re.search(r"installer: (-?\d+)", log)
        what = "msiexec"
    # Its own exit code, from the output: SSH carries only part of a Windows one.
    rc = int(m.group(1)) if m else -1
    ok = rc in (0, 3010)
    if c.add("I2", "installed", "PASS" if ok else "FAIL", t0, [f"{what} exit status {rc}" + (" (restart needed)" if rc == 3010 else ""),
                                                               *log.strip().splitlines()[-6:]]) != "PASS":
        return
    t0 = time.time()
    progs = sorted(set(_ps(vm, UNINSTALL)[1].splitlines()) - progs0)
    c.add("I3", "what it added", "PASS" if progs else "FAIL", t0, [f"programs: {', '.join(progs) or 'none new'}"])
    if t.app:
        if _app_there(vm, c, t):
            _start_app(vm, c, out, t)
        return
    t0 = time.time()
    links = sorted(set(_ps(vm, SHORTCUTS)[1].splitlines()) - links0)
    c.add("I4", "launcher", "PASS" if links else "SKIP", t0, [links[0] if links else "no new Start menu shortcut"])
    t0 = time.time()
    if not links:
        c.add("I5", "starts", "SKIP", t0, ["nothing to start"])
        return
    procs0 = set(_ps(vm, "Get-Process | ForEach-Object { $_.Id }")[1].split())
    from ..cli.guestcmds import desktop_open
    try:
        desktop_open(vm, links[0], 120, what=Path(links[0].replace("\\", "/")).stem)
    except ui.Fatal as e:
        c.add("I5", "starts", "FAIL", t0, [str(e)])
        return
    time.sleep(WAIT_S)
    new = set(_ps(vm, "Get-Process | ForEach-Object { $_.Id }")[1].split()) - procs0
    names = sorted(set(_ps(vm, f"Get-Process -Id {','.join(new)} -ErrorAction SilentlyContinue | ForEach-Object {{ $_.ProcessName }}")[1].split())) if new else []
    names = [n for n in names if n.lower() not in WINDOWS_NOISE]
    # The shortcut's program, when it names one (an MSI's advertised shortcuts don't): that one runs.
    target = _ps(vm, f"(New-Object -ComObject WScript.Shell).CreateShortcut({_pq(links[0])}).TargetPath")[1].strip()
    stem = Path(target.replace("\\", "/")).stem if target.lower().endswith(".exe") else ""
    ok = (stem.lower() in (n.lower() for n in names)) if stem else bool(names)
    evidence = _shot(vm, out, t)
    c.add("I5", "starts", "PASS" if ok else "FAIL", t0,
          [f"{stem or 'it'} running after {WAIT_S} s" if ok else f"{stem or 'nothing of it'} not running after {WAIT_S} s",
           f"new: {', '.join(names) or 'none'}"], evidence)


def _exe_kind_there(vm, path: str) -> str:
    """inno or nsis, from the installer's first 4 MB in the guest (a link: not here to read)."""
    _, text = _ps(vm, f"$f = [IO.File]::OpenRead({_pq(path)}); $b = New-Object byte[] 4194304; $n = $f.Read($b, 0, $b.Length); "
                      "$f.Close(); $s = [Text.Encoding]::ASCII.GetString($b, 0, $n)\n"
                      "if ($s.Contains('Inno Setup')) { 'kind: inno' } elseif ($s.Contains('Nullsoft')) { 'kind: nsis' } "
                      "else { 'kind: ' }")
    m = re.search(r"kind: (\w*)", text)
    return m.group(1) if m else ""


def _windows_zip(vm, c: _Checks, path: str, fname: str, out: Path, t: Try) -> None:
    """A .zip unpacked into %LOCALAPPDATA%\\Programs\\<name>; its program: [try] app, else its
    one .exe near the top."""
    t0 = time.time()
    to = "C:\\Users\\tester\\AppData\\Local\\Programs\\" + products.stem(fname)
    rc, log = _ps(vm, f"$ErrorActionPreference = 'Stop'\nRemove-Item -Recurse -Force {_pq(to)} -ErrorAction SilentlyContinue\n"
                      f"Expand-Archive -LiteralPath {_pq(path)} -DestinationPath {_pq(to)} -Force\n"
                      f"'unpacked: ' + (Get-ChildItem -Recurse -File {_pq(to)}).Count + ' files'")
    if c.add("I2", "installed", "PASS" if rc == 0 else "FAIL", t0, [f"unpacked into {to}" if rc == 0 else f"exit status {rc}",
                                                                   *log.strip().splitlines()[-3:]]) != "PASS":
        return
    c.add("I3", "what it added", "PASS", time.time(), [log.strip().splitlines()[-1] if log.strip() else to])
    if not t.app:
        _, text = _ps(vm, f"Get-ChildItem -Recurse -Depth 2 -Filter *.exe {_pq(to)} | Where-Object {{ $_.Name -notmatch "
                          "'unins|setup|crash|update' } | ForEach-Object { $_.FullName }")
        exes = [x.strip() for x in text.splitlines() if x.strip().lower().endswith(".exe")]
        if len(exes) != 1:
            c.add("I4", "launcher", "SKIP", time.time(), [f"{len(exes)} programs in it: [try] app says which" if exes else
                                                          "no program in it"])
            return
        t.app = exes[0]
    if _app_there(vm, c, t):
        _start_app(vm, c, out, t)


# ---- macOS (.pkg) ------------------------------------------------------------------------------

def _macos(vm: qemu.VM, c: _Checks, dest: str, fname: str, out: Path, kind: str = "pkg", t: Try | None = None) -> None:
    t = t or Try()
    if kind == "tar" or kind == "zip" and not vm.ssh_ok(f"unzip -l {launch.home_path(dest)} | grep -q '[.]app/'"):
        _linux_archive(vm, c, launch.home_path(dest), fname, kind, out, t)      # a folder: unpacked as on Linux
        return
    if kind in ("dmg", "zip"):
        _macos_app(vm, c, launch.home_path(dest), fname, out, kind, t)
        return
    t0 = time.time()
    d = launch.home_path(dest)
    rc, log = _sh(vm, f"sudo -n installer -pkg {d} -target /")
    if c.add("I2", "installed", "PASS" if rc == 0 else "FAIL", t0, [f"exit status {rc}", *log.strip().splitlines()[-5:]]) != "PASS":
        return
    t0 = time.time()
    r = vm.ssh(f"pkgutil --payload-files {d} 2>/dev/null | head -200", capture=True)
    files = (r.stdout or "").splitlines()
    c.add("I3", "what it added", "PASS" if files else "SKIP", t0, [f"{len(files)} files", *files[:40]])
    apps = sorted({f.split("/")[2 if f.startswith("./") else 1] for f in files
                   if f.startswith("./Applications/") or f.startswith("Applications/")})
    if t.app or apps:
        t.app = t.app or f"/Applications/{apps[0]}"
        if _app_there(vm, c, t):
            _start_app(vm, c, out, t)
        return
    c.add("I4", "launcher", "SKIP", time.time(), ["no app in /Applications"])
    if apps:
        t0 = time.time()
        vm.ssh(f"open -a {shlex.quote(apps[0].removesuffix('.app'))}", quiet=True)
        time.sleep(WAIT_S)
        # By its executable's name (a path given to pgrep -f is a regex, and the shell asking
        # has it in its own command line).
        exe = _mac_exe(vm, f"/Applications/{apps[0]}")
        ok = vm.ssh_ok(_pgrep(vm, exe))
        evidence = _shot(vm, out, t)
        c.add("I5", "starts", "PASS" if ok else "FAIL", t0, [f"{apps[0]} {'running' if ok else 'not running'} after {WAIT_S} s"], evidence)


def _macos_app(vm, c: _Checks, d: str, fname: str, out: Path, kind: str, t: Try) -> None:
    """A .dmg (mounted, its .app copied to /Applications) or a .zip holding an .app."""
    t0 = time.time()
    if kind == "dmg":
        script = ("set -e\nmnt=$(mktemp -d /tmp/wjtest-dmg.XXXX)\n"
                  f"hdiutil attach -nobrowse -readonly -noautoopen -mountpoint \"$mnt\" {d} >/dev/null\n"
                  'app=$(ls -d "$mnt"/*.app | head -1)\n'
                  '[ -n "$app" ] || { hdiutil detach "$mnt" >/dev/null; echo "no .app in it" >&2; exit 1; }\n'
                  'rm -rf "/Applications/$(basename "$app")" 2>/dev/null || sudo -n rm -rf "/Applications/$(basename "$app")"\n'
                  'cp -R "$app" /Applications/ 2>/dev/null || sudo -n cp -R "$app" /Applications/\n'
                  'hdiutil detach "$mnt" >/dev/null || true\necho "app: $(basename "$app")"\n')
    else:
        script = ("set -e\ntmp=$(mktemp -d /tmp/wjtest-zip.XXXX)\n"
                  f"ditto -x -k {d} \"$tmp\"\n"
                  'app=$(find "$tmp" -maxdepth 2 -name "*.app" -type d | head -1)\n'
                  '[ -n "$app" ] || { echo "no .app in it" >&2; exit 1; }\n'
                  'rm -rf "/Applications/$(basename "$app")"; ditto "$app" "/Applications/$(basename "$app")"\n'
                  'echo "app: $(basename "$app")"\n')
    rc, log = _sh(vm, script)
    m = re.search(r"^app: (.+)$", log, re.M)
    if c.add("I2", "installed", "PASS" if rc == 0 and m else "FAIL", t0,
             [f"/Applications/{m.group(1)}" if m else f"exit status {rc}", *log.strip().splitlines()[-3:]]) != "PASS":
        return
    c.add("I3", "what it added", "PASS", time.time(), [f"/Applications/{m.group(1)}"])
    t.app = t.app or f"/Applications/{m.group(1)}"
    if _app_there(vm, c, t):
        _start_app(vm, c, out, t)


# ---- the results ---------------------------------------------------------------------------------

def _write(c: _Checks, out: Path, info: dict) -> int:
    (out / "results.json").write_text(json.dumps({"format": "wjtest-results/1", "info": info, "results": c.results},
                                                 indent=1) + "\n")
    rows = "\n".join(f"| {r['id']} | {r['name']} | {r['result']} | {(r['details'] or [''])[0]} |" for r in c.results)
    failed = [r for r in c.results if r["result"] in ("FAIL", "ERROR")]
    (out / "report.md").write_text(f"# Install and check: {info['installer']}\n\n"
                                   f"On {info['machine']} ({info['os']}), from {info['source']}.\n\n"
                                   f"| | Check | Result | |\n|---|---|---|---|\n{rows}\n\n"
                                   f"**{'Failed' if failed else 'Passed'}**\n")
    return 1 if failed else 0
