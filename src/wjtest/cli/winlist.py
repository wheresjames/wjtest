"""wjtest windows: the windows on a VM's or container's desktop, with where each is.

The checks' own drivers (agent/drivers) list them, in the desktop's session: copied there for
the moment, nothing installed. Positions are pixels of the picture `wjtest shot` takes; Wayland
on labwc doesn't tell them.
"""

from __future__ import annotations

import base64
import json
import shlex
import subprocess

from .. import config, ui, util
from ..checks.bundle import AGENT

MARK = "wjtest-windows:"

# Run in the guest, FILES (the agent's modules) put in front of it: prints MARK and the list.
GUEST = r'''
import base64, json, os, shutil, sys, tempfile
d = tempfile.mkdtemp(prefix="wjtest-win-")
try:
    for name, data in FILES.items():
        p = os.path.join(d, *name.split("/"))
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "wb") as f:
            f.write(base64.b64decode(data))
    sys.path.insert(0, d)
    sys.dont_write_bytecode = True
    def rect(r):
        return {"x": int(r["x"]), "y": int(r["y"]), "width": int(r["w"]), "height": int(r["h"])} if r else None
    def boxed(r):
        return rect({"x": r.x, "y": r.y, "w": r.w, "h": r.h})
    kind = DRIVER or os.environ.get("WJTEST_DRIVER", "")
    if not kind:
        desk = os.environ.get("XDG_CURRENT_DESKTOP", "").lower()
        kind = "x11" if os.environ.get("XDG_SESSION_TYPE") != "wayland" else "kwin" if "kde" in desk else "gnome" if "gnome" in desk else "labwc"
    out = []
    if kind == "kwin":
        from drivers.kwin import KWinDriver
        k = KWinDriver()
        active = k.active_window()
        for w in k.script("return workspace.windowList().filter(w => w.normalWindow || w.dialog).map(info);"):
            out.append({"title": w["caption"], "app": w["app"], **(rect(w["frame"]) or {}), "active": k._remember(w) == active,
                        "minimized": bool(w["minimized"])})
    elif kind == "gnome":
        from drivers.gnome import GnomeDriver
        g = GnomeDriver(wait=10)
        active = g.active_window()
        for w in g._windows():
            if w["normal"]:
                out.append({"title": w["caption"], "app": w["app"], **(rect(w["frame"]) or {}), "active": g._remember(w) == active,
                            "minimized": bool(w["minimized"])})
    elif kind == "labwc":
        from drivers.labwc import LabwcDriver
        for t in LabwcDriver()._windows():
            out.append({"title": t.title, "app": t.app_id, "active": 2 in t.states, "minimized": 1 in t.states})
    elif kind == "macos":
        from drivers.macos import MacDriver
        m = MacDriver()
        active = m.active_window()
        for w in m._windows():
            if w["title"] or w["id"] == active:
                out.append({"title": w["title"], "app": w["owner"], **boxed(m.frame_rect(w["id"])), "active": w["id"] == active, "minimized": False})
    elif kind == "win32":
        import ctypes
        from ctypes import wintypes
        from drivers import win32
        w32 = win32.Win32Driver()
        hs, u = [], win32.user32
        @ctypes.WINFUNCTYPE(wintypes.BOOL, win32.HWND, wintypes.LPARAM)
        def each(h, _):
            if u.IsWindowVisible(h) and w32.title(win32._h(h)):
                hs.append(int(h))
            return True
        u.EnumWindows(each, 0)
        active = w32.active_window()
        for h in hs:
            r = w32.frame_rect(h)
            if r.w and r.h and w32.app(h) not in ("textinputhost", "applicationframehost", "progman") and w32.title(h) != "Program Manager":
                out.append({"title": w32.title(h), "app": w32.app(h), **boxed(r), "active": h == active, "minimized": bool(u.IsIconic(win32._h(h)))})
    else:
        from drivers.x11 import X11Driver, _run
        x = X11Driver()
        active = x.active_window()
        for wid in x.clients():
            try:
                # Panels, docks and the desktop itself aren't windows to anyone looking.
                kind_of = _run("xprop", "-id", hex(wid), "_NET_WM_WINDOW_TYPE", check=False)
                if "_TYPE_DOCK" in kind_of or "_TYPE_DESKTOP" in kind_of:
                    continue
                hidden = "HIDDEN" in x.states(wid)
                out.append({"title": x.title(wid), "app": x.app(wid), **boxed(x.frame_rect(wid)), "active": wid == active, "minimized": hidden})
            except Exception:
                pass                        # it closed meanwhile
    print(MARK + json.dumps({"desktop": kind, "windows": out}), flush=True)
finally:
    shutil.rmtree(d, ignore_errors=True)
'''


def script(driver: str = "", body: str = GUEST, mark: str = MARK, args: dict | None = None) -> str:
    """A Python program for the guest's desktop session: the agent's modules (FILES), the driver,
    where its answer starts (MARK), ARGS, then body."""
    files = {str(f.relative_to(AGENT).as_posix()): base64.b64encode(f.read_bytes()).decode()
             for f in sorted(AGENT.rglob("*.py")) if "__pycache__" not in f.parts}
    return f"FILES = {files!r}\nDRIVER = {driver!r}\nMARK = {mark!r}\nARGS = {args or {}!r}\n" + body


def answer(text: str, err: str, ref: str, mark: str = MARK, what: str = "list {ref}'s windows") -> dict:
    line = next((ln for ln in reversed(text.splitlines()) if ln.startswith(mark)), "")
    if not line:
        last = [x for x in (err or text).strip().splitlines() if x.strip()][-1:] or ["no answer"]
        ui.die(f"could not {what.format(ref=ref)}: {last[0][:300]}")
    return json.loads(line.removeprefix(mark))


def in_container(name: str, program: str, timeout: float = 60) -> subprocess.CompletedProcess:
    """A Python program run in a container's desktop session."""
    e = util.need_engine()
    r = subprocess.run([e, "container", "inspect", name], capture_output=True, text=True)
    if r.returncode != 0:
        ui.die(f"no container {name}")
    x = json.loads(r.stdout)[0]
    if not (x.get("State") or {}).get("Running"):
        ui.die(f"{name} isn't running")
    run = ("[ -f /tmp/session.env ] || { echo 'it was not started with its desktop' >&2; exit 1; }; . /tmp/session.env; "
           "export HOME=/tmp/home; exec env -u PYTHONPATH -u PYTHONHOME /wjtest/python -")
    try:
        return subprocess.run([e, "exec", "-i", name, "sh", "-c", run], input=program, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        ui.die(f"{name}'s desktop didn't answer")


def of_container(name: str) -> dict:
    r = in_container(name, script())
    return answer(r.stdout, r.stderr, name)


def vm_ssh(vm, ref: str, timeout: float = 90):
    from ..providers import qemu

    def ssh(cmd: str, data: str = "") -> subprocess.CompletedProcess:
        try:
            return subprocess.run(vm.argv(cmd), input=data, capture_output=True, text=True, timeout=timeout, env=qemu.ssh_env())
        except subprocess.TimeoutExpired:
            ui.die(f"{ref}'s desktop didn't answer")
    return ssh


def in_vm_session(vm, ref: str, body: str, mark: str, args: dict | None = None, timeout: float = 90) -> subprocess.CompletedProcess:
    """A Python program (script()'s) run in a Linux or macOS VM's desktop session."""
    from . import guestcmds
    g, ssh = vm.g, vm_ssh(vm, ref, timeout)
    if g.macos:
        from ..providers import vz
        if g.physical:
            from ..providers.physical import mac_session, python
            inside, py = mac_session(vm), python(vm)
        else:
            inside, py = vz.IN_SESSION, "/usr/local/bin/python3.12"
        return ssh(f"{inside}{py} -", script("macos", body, mark, args))
    _, driver = guestcmds.linux_driver(vm)
    return ssh(f". ~/.cache/wjtest/session.env; exec {shlex.quote(g['GUEST_PYTHON'] or 'python3')} -", script(driver, body, mark, args))


def of_vm(ref: str, layout: config.Layout) -> dict:
    from . import guestcmds
    vm = guestcmds.running_vm(ref, layout)
    if vm.g.windows:
        return _of_windows(vm, ref, vm_ssh(vm, ref))
    r = in_vm_session(vm, ref, GUEST, MARK)
    return answer(r.stdout, r.stderr, ref)


def _of_windows(vm, ref: str, ssh) -> dict:
    """In its desktop session (SSH's own has no windows), as its checks run."""
    import tempfile
    from pathlib import Path

    from ..providers.windows import WIN_PS
    py = vm.g["GUEST_PYTHON"] or "python"
    with tempfile.TemporaryDirectory() as tmp:
        (Path(tmp) / "windows.py").write_text(script("win32"), encoding="utf-8")
        (Path(tmp) / "windows.cmd").write_bytes(
            f'@set PYTHONIOENCODING=utf-8\r\n@{py} C:\\wjtest\\run\\windows.py > C:\\wjtest\\run\\windows.txt 2>&1\r\n'.encode())
        ssh("New-Item -ItemType Directory -Force C:\\wjtest\\run | Out-Null")
        if not vm.scp(str(Path(tmp) / "windows.py"), str(Path(tmp) / "windows.cmd"), "tester@127.0.0.1:C:/wjtest/run/"):
            ui.die(f"could not reach {ref}")
    ssh(f"{WIN_PS} C:\\wjtest\\wjtest-desktop.ps1 run C:\\wjtest\\run\\windows.cmd 60")
    r = ssh("Get-Content -Encoding UTF8 C:\\wjtest\\run\\windows.txt")
    return answer(r.stdout, r.stderr, ref)


def windows(ref: str, layout: config.Layout) -> dict:
    """{"desktop", "windows": [{title, app, x, y, width, height, active, minimized}]}; an
    Android device's activities (devicecmds.py)."""
    from . import devicecmds
    if devicecmds.at(ref, layout):
        return devicecmds.windows(ref, layout)
    return of_container(ref.removeprefix("container:")) if ref.startswith("container:") else of_vm(ref, layout)


def line(w: dict) -> str:
    where = f"{w['x']},{w['y']} {w['width']}x{w['height']}" if "x" in w else "position unknown"
    state = "active" if w["active"] else "minimized" if w["minimized"] else ""
    return f"{where:<22} {state:<10} {w['app'] or '-':<22} {w['title']}"


def command(argv: list[str], layout: config.Layout) -> int:
    p = util.Parser(prog="wjtest windows", description="The windows on a VM's or container's desktop: where each is "
                                "(x,y and size, as in the picture `wjtest shot` takes), its app and its title.")
    p.add_argument("ref", help="a VM (<machine>/<name>), or container:<name>")
    a = p.parse_args(argv)
    d = windows(a.ref, layout)
    ui.emit({"ref": a.ref, **d})
    for w in d["windows"]:
        print(line(w))
    if not d["windows"]:
        print("no windows are open")
    return 0
