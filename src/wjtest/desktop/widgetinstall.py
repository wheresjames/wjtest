"""`wjtest physical widget <name> install|uninstall|status`: the
widget on a physical machine that has no wjtest of its own, where it shows the markers that
this computer's wjtestd keeps there while it tests it, and the machine's load.

One Python script does it on Linux, macOS and Windows: it's piped to the machine's own Python
over SSH (or run here, for this computer), with the three files the widget is (widget.py,
widgetmodel.py, sysstat.py) inside it. It puts them in ~/.local/share/wjtest/widget/, and
starts the widget at login and now, in the desktop session:

    Linux    an XDG autostart entry; now: with the session's DISPLAY / WAYLAND_DISPLAY
    macOS    a LaunchAgent (com.wjtest.widget, Aqua sessions only); now: launchctl bootstrap
    Windows  a script in the Startup folder; now: a one-off scheduled task (the only way from
             SSH into the desktop session), deleted again

The machine needs Qt for Python there (PySide6, or the distribution's PyQt6 or PySide6);
`install --pip` installs PySide6 (PySide6-Essentials) with pip for the account.
"""

from __future__ import annotations

import base64
import json
import subprocess
from pathlib import Path

from .. import ui

FILES = ("widget.py", "widgetmodel.py", "sysstat.py")

# Runs on the machine, with its own Python (3.8 or later): no wjtest there.
INSTALLER = r'''
import base64, json, os, plistlib, shutil, subprocess, sys, time
from pathlib import Path

A = json.loads(base64.b64decode(ARGS).decode())
WIN, MAC = sys.platform == "win32", sys.platform == "darwin"
home = Path.home()
dest = home / ".local" / "share" / "wjtest" / "widget"
launcher = dest / "wjtest-widget.pyw"
log = dest / "widget.log"
LABEL = "com.wjtest.widget"
plist = home / "Library" / "LaunchAgents" / (LABEL + ".plist")
desktop = Path(os.environ.get("XDG_CONFIG_HOME") or home / ".config") / "autostart" / "wjtest-widget.desktop"
startup = Path(os.environ.get("APPDATA", "")) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup" / "wjtest-widget.vbs"


def say(*a):
    print(*a, flush=True)


def has_qt():
    import importlib.util
    return bool(importlib.util.find_spec("PySide6") or importlib.util.find_spec("PyQt6"))


def pythonw():
    if WIN:
        w = Path(sys.executable).with_name("pythonw.exe")
        if w.exists():
            return str(w)
    return sys.executable


def running():
    """pids of this account's widget started from here (its launcher on the command line):
    another account's on the same machine is not ours to report or stop."""
    me = os.getpid()
    out = []
    if WIN:
        r = subprocess.run(["powershell", "-NoProfile", "-Command",
                            "Get-CimInstance Win32_Process | Where-Object { $_.Name -like 'python*' -and "
                            "$_.CommandLine -like '*wjtest-widget.pyw*' -and "
                            "(Invoke-CimMethod -InputObject $_ -MethodName GetOwner).User -eq $env:USERNAME } | "
                            "ForEach-Object { $_.ProcessId }"], capture_output=True, text=True)
        out = [int(x) for x in r.stdout.split() if x.isdigit()]
    elif Path("/proc").is_dir():
        uid = os.getuid()
        for p in Path("/proc").iterdir():
            if p.name.isdigit():
                try:
                    if p.stat().st_uid == uid and b"wjtest-widget.pyw" in (p / "cmdline").read_bytes():
                        out.append(int(p.name))
                except OSError:
                    pass
    else:
        r = subprocess.run(["pgrep", "-u", str(os.getuid()), "-f", "wjtest-widget[.]pyw"], capture_output=True,
                           text=True)
        out = [int(x) for x in r.stdout.split() if x.isdigit()]
    return [p for p in out if p != me]


def stop():
    if MAC and plist.exists():
        subprocess.run(["launchctl", "bootout", "gui/%d/%s" % (os.getuid(), LABEL)], capture_output=True)
    for pid in running():
        if WIN:
            subprocess.run(["taskkill", "/F", "/PID", str(pid)], capture_output=True)
        else:
            try:
                os.kill(pid, 15)
            except OSError:
                pass
    for _ in range(30):
        if not running():
            return
        time.sleep(0.1)


def session_env():
    """The desktop session's environment (Linux), from one of its processes."""
    keys = ("DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY", "XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS",
            "XDG_SESSION_TYPE", "XDG_CURRENT_DESKTOP")
    uid = os.getuid()
    for p in sorted(Path("/proc").iterdir(), key=lambda x: x.name):
        if not p.name.isdigit():
            continue
        try:
            if p.stat().st_uid != uid:
                continue
            env = dict(x.split("=", 1) for x in (p / "environ").read_bytes().decode(errors="replace").split("\0")
                       if "=" in x)
        except OSError:
            continue
        if env.get("DISPLAY") or env.get("WAYLAND_DISPLAY"):
            return {k: env[k] for k in keys if k in env}
    return None


def start_now():
    py = pythonw()
    if MAC:
        dom = "gui/%d" % os.getuid()
        if subprocess.run(["launchctl", "print", dom], capture_output=True).returncode != 0:
            return "nobody is logged in at the screen: it starts at the next login"
        subprocess.run(["launchctl", "bootout", dom + "/" + LABEL], capture_output=True)
        r = subprocess.run(["launchctl", "bootstrap", dom, str(plist)], capture_output=True, text=True)
        return "started" if r.returncode == 0 else "launchctl bootstrap: " + (r.stderr or r.stdout).strip()
    if WIN:
        tn = "wjtest-widget-now"
        cmd = '"%s" "%s"' % (py, launcher)
        r = subprocess.run(["schtasks", "/Create", "/F", "/TN", tn, "/SC", "ONCE", "/ST", "23:59", "/IT",
                            "/TR", cmd], capture_output=True, text=True)
        if r.returncode != 0:
            return "schtasks: " + (r.stderr or r.stdout).strip() + " (it starts at the next login)"
        r = subprocess.run(["schtasks", "/Run", "/TN", tn], capture_output=True, text=True)
        time.sleep(2)
        subprocess.run(["schtasks", "/Delete", "/F", "/TN", tn], capture_output=True)
        return "started" if r.returncode == 0 else "schtasks /Run: " + (r.stderr or r.stdout).strip()
    env = session_env()
    if not env:
        return "no desktop session here now: it starts at the next login"
    full = dict(os.environ)
    full.update(env)
    with open(log, "ab") as out:
        from . import hostos
        hostos.popen_detached([py, str(launcher)], daemon=True, env=full, stdin=subprocess.DEVNULL, stdout=out,
                              stderr=out, cwd=str(home))
    time.sleep(2)
    return "started" if running() else "it didn't stay up: see " + str(log)


def install():
    if not has_qt():
        if A.get("pip"):
            # In a virtual environment (uv's, Homebrew's) into it: pip refuses --user there.
            venv = sys.prefix != getattr(sys, "base_prefix", sys.prefix)
            say("installing PySide6 " + ("into " + sys.prefix if venv else "for this account (pip --user)"))
            r = subprocess.run([sys.executable, "-m", "pip", "install", "--quiet", *([] if venv else ["--user"]),
                                "PySide6-Essentials"])
            if r.returncode != 0 or not has_qt():
                say("missing: PySide6 (pip install failed)")
                sys.exit(3)
        else:
            say("missing: PySide6")
            sys.exit(3)
    stop()
    pkg = dest / "wjtest_widget"
    pkg.mkdir(parents=True, exist_ok=True)
    (pkg / "__init__.py").write_text("")
    for name, data in A["files"].items():
        (pkg / name).write_bytes(base64.b64decode(data))
    launcher.write_text("import os, runpy, sys\n"
                        "sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))\n"
                        "runpy.run_module('wjtest_widget.widget', run_name='__main__')\n")
    py = pythonw()
    if MAC:
        plist.parent.mkdir(parents=True, exist_ok=True)
        with open(plist, "wb") as f:
            plistlib.dump({"Label": LABEL, "ProgramArguments": [py, str(launcher)], "RunAtLoad": True,
                           "ProcessType": "Interactive", "LimitLoadToSessionType": "Aqua",
                           "StandardOutPath": str(log), "StandardErrorPath": str(log)}, f)
        say("at login: " + str(plist))
    elif WIN:
        startup.parent.mkdir(parents=True, exist_ok=True)
        startup.write_text('CreateObject("WScript.Shell").Run """%s"" ""%s""", 0, False\r\n' % (py, launcher),
                           encoding="utf-16")         # a BOM: wscript reads any name (services.VBS_ENCODING)
        say("at login: " + str(startup))
    else:
        desktop.parent.mkdir(parents=True, exist_ok=True)
        desktop.write_text("[Desktop Entry]\nType=Application\nName=wjtest widget\n"
                           "Comment=wjtest widget: who tests this computer, its load\n"
                           'Exec="%s" "%s"\nTerminal=false\nX-GNOME-Autostart-enabled=true\n' % (py, launcher))
        say("at login: " + str(desktop))
    say("now: " + start_now())


def uninstall():
    stop()
    for f in (plist if MAC else None, startup if WIN else None, desktop if not (MAC or WIN) else None):
        if f is not None and f.exists():
            f.unlink()
            say("removed " + str(f))
    if dest.exists():
        shutil.rmtree(dest, ignore_errors=True)
        say("removed " + str(dest))


def status():
    at_login = plist if MAC else startup if WIN else desktop
    say("status: " + json.dumps({"installed": (dest / "wjtest_widget" / "widget.py").exists(),
                                 "at_login": at_login.exists(), "running": bool(running()), "qt": has_qt(),
                                 "python": sys.executable}))


{"install": install, "uninstall": uninstall, "status": status}[A["action"]]()
'''


def script(action: str, pip: bool = False) -> str:
    here = Path(__file__).parent                      # the widget's three files, beside this one
    files = {n: base64.b64encode((here / n).read_bytes()).decode() for n in FILES} if action == "install" else {}
    args = base64.b64encode(json.dumps({"action": action, "files": files, "pip": pip}).encode()).decode()
    return f"ARGS = {args!r}\n" + INSTALLER


def query(vm) -> dict:
    """The installer's status there, as a dict ({installed, at_login, running, qt, python}); with
    "error" when the machine doesn't answer or it fails."""
    from ..providers import physical, qemu
    if vm.local:
        return {"error": "this computer: wjtest widget"}
    try:
        r = subprocess.run(vm.argv(f"{physical.python(vm)} -"), input=script("status"), capture_output=True,
                           text=True, timeout=60, env=qemu.ssh_env())
    except subprocess.TimeoutExpired:
        return {"error": "no answer in 60 s"}
    for x in r.stdout.splitlines():
        if x.startswith("status: "):
            try:
                st = json.loads(x.removeprefix("status: "))
            except ValueError:
                return {"error": f"an answer it doesn't understand: {x[:120]}"}
            return st if isinstance(st, dict) else {"error": f"an answer it doesn't understand: {x[:120]}"}
    if r.returncode == 255:
        return {"error": f"no SSH ({vm.where()})"}
    err = (r.stderr.strip().splitlines() or [f"exit {r.returncode}"])[-1]
    return {"error": f"{physical.python(vm)} there: {err}"}


def run(vm, action: str, pip: bool = False) -> int:
    """Runs the installer on the physical machine `vm` (PhysicalVM). Returns its exit code."""
    from ..providers import physical, qemu
    g = vm.g
    py = physical.python(vm)
    try:
        r = subprocess.run(vm.argv(f"{py} -"), input=script(action, pip), capture_output=True, text=True,
                           timeout=300, env=qemu.ssh_env())
    except subprocess.TimeoutExpired:
        ui.die(f"{g.name}: the widget's {action} didn't finish in 5 minutes")
    if r.returncode == 255 and not vm.local:
        ui.die(f"{g.name} does not answer SSH ({vm.where()})")
    out = [x.strip() for x in r.stdout.splitlines() if x.strip()]
    for x in out:
        if x.startswith("status: "):
            st = json.loads(x.removeprefix("status: "))
            (ui.ok if st["running"] else ui.meh)(
                f"{g.name}: the widget is " + ("running" if st["running"] else "not running")
                + ("" if st["installed"] else " (not installed)") + (", starts at login" if st["at_login"] else ""))
            if not st["qt"]:
                ui.meh(f"{g.name}: no Qt for Python in {st['python']} (wjtest physical widget {g.name} install --pip)")
        elif x.startswith("missing: "):
            hint = {"linux": "sudo apt install python3-pyqt6 (or dnf install python3-pyqt6)",
                    "macos": f"{py} -m pip install --user PySide6-Essentials",
                    "windows": f"{py} -m pip install --user PySide6-Essentials"}
            ui.bad(f"{g.name}: the widget needs Qt for Python in {py} there: {hint.get(g.os, 'PySide6-Essentials')}, "
                   f"or wjtest physical widget {g.name} install --pip")
        else:
            ui.log(f"  {g.name}: {x}")
    if r.returncode not in (0, 3):
        err = r.stderr.strip().splitlines()
        ui.bad(f"{g.name}: the widget's {action} failed" + (f": {err[-1]}" if err else f" (exit {r.returncode})"))
    return r.returncode
