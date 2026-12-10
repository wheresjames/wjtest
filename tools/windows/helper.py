"""The Windows setup program's helper (tools/windows/wjtest.nsi): the steps that are easier and
safer in Python than in NSIS. Run by the installed copy's own Python, isolated:

    python.exe -I helper.py <step> [args]

  busy                 what runs (jobs, leases not kept): one per line, exit 1; exit 0 when idle or stopped
  stop                 stops wjtestd, the tray and the widget run from this install; prints what ran
  path add|remove DIR  DIR first on the user's PATH, or off it, keeping the rest as it is
  unhook               removes the Startup folder entries that run this install (daemon, tray, widget)
  hooked               exit 0 if this install's wjtestd starts at login
  node                 exit 0 if this computer is a node (wjtest node install): the uninstall refuses
  sizes                the data folders and their sizes, one per line (the uninstall's question)
  others               other wjtest commands on PATH, one per line (an earlier uv tool install)
  doctor               wjtest doctor, for the setup program's details: ASCII (NSIS reads the
                       Windows code page), the open ports (a node's concern) as one line

Never deletes the user's data: the uninstaller does, only when asked.
"""
from __future__ import annotations

import contextlib
import ctypes
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent              # <install>\setup
INSTALL = HERE.parent
PYTHON = INSTALL / "python" / "python.exe"
STARTUP = Path(os.environ.get("APPDATA", "")) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"
JOBS = ("daemon", "tray", "widget")


def ours(text: str) -> bool:
    """A Startup entry or command line that runs this install's Python."""
    return str(INSTALL / "python").lower() in text.lower()


# ---- what runs ------------------------------------------------------------------------------

def client():
    from wjtest import config
    from wjtest.client import Client
    return Client(config.Layout())


def busy() -> int:
    with contextlib.suppress(Exception):
        c = client()
        if not c.alive():
            return 0
        out = [f"build or job {j['id']}: {j.get('title', '')}" for j in c.request("GET", "/jobs?limit=200", quiet=True)
               if j.get("state") in ("queued", "running")]
        out += [f"lease of {x.get('ref') or x.get('target', '')} by {x.get('user', '')}"
                for x in c.request("GET", "/leases", quiet=True) if not x.get("kept")]
        if out:
            print("\n".join(out))
            return 1
    return 0


def processes() -> list[tuple[int, str]]:
    """This install's Python processes: (pid, command line)."""
    from wjtest.host import hostos
    out = []
    for pid in hostos.user_pids():
        if pid == os.getpid():
            continue
        cmd = hostos.proc_cmdline(pid) or []
        if cmd and ours(cmd[0]):
            out.append((pid, " ".join(cmd)))
    return out


def stop() -> int:
    """wjtestd through its own stop (it ends its jobs, saves its state), then whatever else of
    this install still runs (the tray, the widget, a command left open): its files can be replaced."""
    from wjtest.host import hostos
    ran = []
    with contextlib.suppress(Exception):
        c = client()
        if c.alive():
            ran.append("wjtestd")
            subprocess.run([str(PYTHON), "-m", "wjtest", "daemon", "stop"], capture_output=True, timeout=120)
    for pid, cmd in processes():
        ran.append("the tray" if " tray" in cmd else "the widget" if " widget" in cmd else "wjtest")
        hostos.terminate(pid)
    for _ in range(100):
        if not processes():
            break
        time.sleep(0.1)
    for pid, _cmd in processes():
        with contextlib.suppress(Exception):
            subprocess.run(["taskkill", "/F", "/PID", str(pid)], capture_output=True)
    print("\n".join(dict.fromkeys(ran)))
    return 0


# ---- PATH -----------------------------------------------------------------------------------

def path(op: str, d: str) -> int:
    """HKCU\\Environment's Path, as a list: DIR put first (add) or taken out (remove); its type
    (REG_EXPAND_SZ, with %VARS%) and every other entry kept as they are. NSIS's own string
    functions cut a long PATH at 1024 characters: this doesn't."""
    import winreg
    norm = lambda p: os.path.normcase(os.path.normpath(os.path.expandvars(p.strip())))     # noqa: E731
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment", 0, winreg.KEY_READ | winreg.KEY_WRITE) as k:
        try:
            value, kind = winreg.QueryValueEx(k, "Path")
        except FileNotFoundError:
            value, kind = "", winreg.REG_EXPAND_SZ
        parts = [p for p in value.split(";") if p.strip()]
        keep = [p for p in parts if norm(p) != norm(d)]
        new = [d, *keep] if op == "add" else keep
        if new == parts:
            return 0
        if new:
            winreg.SetValueEx(k, "Path", 0, kind, ";".join(new))
        else:
            winreg.DeleteValue(k, "Path")
    # New windows see it (Explorer, the Start menu); open ones keep theirs.
    HWND_BROADCAST, WM_SETTINGCHANGE, SMTO_ABORTIFHUNG = 0xFFFF, 0x1A, 2
    ctypes.windll.user32.SendMessageTimeoutW(HWND_BROADCAST, WM_SETTINGCHANGE, 0, "Environment", SMTO_ABORTIFHUNG,
                                             5000, ctypes.byref(ctypes.c_ulong()))
    return 0


# ---- login entries, nodes, data -------------------------------------------------------------

def read(f: Path) -> str:
    """A .vbs or .cmd as wjtest writes it: UTF-16 with a BOM, UTF-8, or (older ones) the ANSI
    code page."""
    b = f.read_bytes()
    if b[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return b.decode("utf-16", "replace")
    try:
        return b.decode("utf-8")
    except UnicodeDecodeError:
        return b.decode("mbcs" if sys.platform == "win32" else "latin-1", "replace")


def entries() -> list[Path]:
    """This install's Startup entries. wjtestd's runs a .cmd (its restart loop, in wjtest's
    state folder) that names the Python: that is read too."""
    import re
    out = []
    for job in JOBS:
        f = STARTUP / f"wjtest-{job}.vbs"
        with contextlib.suppress(OSError):
            text = read(f)
            for cmd in re.findall(r"[A-Za-z]:\\[^\"\r\n]*?\.cmd", text):
                with contextlib.suppress(OSError):
                    text += read(Path(cmd))
            if ours(text):
                out.append(f)
    return out


def unhook() -> int:
    for f in entries():
        f.unlink(missing_ok=True)
        print(f.name)
    return 0


def hooked() -> int:
    return 0 if any(f.name == "wjtest-daemon.vbs" for f in entries()) else 1


def node() -> int:
    r = subprocess.run(["schtasks", "/query", "/tn", "wjtest node"], capture_output=True)
    return 0 if r.returncode == 0 else 1


def size(p: Path) -> int:
    total = 0
    for root, _dirs, files in os.walk(p):
        for f in files:
            with contextlib.suppress(OSError):
                total += os.lstat(os.path.join(root, f)).st_size
    return total


def sizes() -> int:
    for env, what in (("LOCALAPPDATA", "VMs, images and state"), ("APPDATA", "settings, machines, blueprints, paired computers")):
        p = Path(os.environ.get(env, "")) / "wjtest"
        if p.is_dir():
            n = size(p)
            n_txt = (f"{n / 1024 ** 3:.1f} GB" if n >= 1024 ** 3 else f"{n / 1024 ** 2:.0f} MB" if n >= 1024 ** 2
                     else "under 1 MB")
            print(f"{p}  ({n_txt}: {what})")
    return 0


def others() -> int:
    mine = os.path.normcase(str(INSTALL / "bin"))
    seen = set()
    for d in os.environ.get("PATH", "").split(";"):
        for name in ("wjtest.exe", "wjtest.cmd"):
            f = Path(os.path.expandvars(d.strip())) / name if d.strip() else None
            if f and f.is_file() and os.path.normcase(str(f.parent)) != mine and str(f).lower() not in seen:
                seen.add(str(f).lower())
                print(f)
    w = shutil.which("wjtest")
    if w and os.path.normcase(str(Path(w).parent)) != mine and w.lower() not in seen:
        print(w)
    return 0


ASCII = {"\u2713": "ok", "\u2717": "x", "\u203a": ">", "\u2019": "'", "\u2018": "'", "\u201c": '"', "\u201d": '"',
         "\u2014": "-", "\u2013": "-", "\u2026": "..."}


def doctor() -> int:
    env = {**os.environ, "PYTHONIOENCODING": "utf-8", "NO_COLOR": "1"}
    r = subprocess.run([str(PYTHON), "-m", "wjtest", "doctor"], capture_output=True, text=True, encoding="utf-8",
                       errors="replace", env=env, timeout=300)
    out, ports, section = [], 0, ""
    for line in (r.stdout + r.stderr).splitlines():
        if line and not line.startswith(" ") and not line.startswith("error:"):
            section = line
            if section == "Network exposure":
                continue
        if section == "Network exposure" and line.startswith(" "):
            ports += 1
            continue
        if line.startswith("error: some requirements are missing"):
            continue
        out.append(line)
    if ports:
        out.append(f"Network exposure\n  ! {ports} open ports on this computer: they matter on a node (wjtest doctor lists them)")
    if r.returncode:
        out.append("\nSome of what wjtest can use isn't here (x above): each line says how to add it.\n"
                   "What it's for (VMs, containers) needs it; the rest of wjtest works without.")
    text = "\n".join(out)
    for k, v in ASCII.items():
        text = text.replace(k, v)
    print(text.encode("ascii", "replace").decode())
    return 0


def main(argv: list[str]) -> int:
    steps = {"busy": busy, "stop": stop, "unhook": unhook, "hooked": hooked, "node": node, "sizes": sizes,
             "others": others, "doctor": doctor}
    if argv[:1] == ["path"] and len(argv) == 3 and argv[1] in ("add", "remove"):
        return path(argv[1], argv[2])
    if len(argv) == 1 and argv[0] in steps:
        return steps[argv[0]]()
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
