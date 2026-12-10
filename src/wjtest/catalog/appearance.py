"""A machine's appearance: its definition's `theme` (light | dark) and `background` (#rrggbb),
applied to its VMs' desktops each time one starts, and at once to running ones when the
machine's settings change (wjtest vm appearance <ref>).

Nothing of it is in the machine's images: the scripts (recipes/appearance/) are copied in over
SSH and run in the desktop session, which keeps what they set in the user's own settings. So
a change needs no rebuild, and VMs on older images get it too. Empty values put back what an
earlier run changed.

Linux: GNOME, Cinnamon, Xfce and KDE Plasma each their own way; other desktops get GTK's dark
preference. Windows: the registry and the session (no picture, a solid colour). macOS: SkyLight
for dark mode, NSWorkspace for the picture (no Apple Events, so no Automation prompt).
"""

from __future__ import annotations

import re
import shlex
import tempfile
from pathlib import Path

from .. import RECIPES, ui

THEMES = ("light", "dark")
COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
# A machine's background unless its definition says otherwise: a solid colour, which a VNC
# viewer gets far faster, in far fewer bytes, than a picture (the colour of wjtest's containers).
DEFAULT_BACKGROUND = "#2b3440"
PICTURE = "picture"                          # background = "picture": the desktop's own
SCRIPTS = RECIPES / "appearance"


def check(theme: str | None, background: str | None) -> None:
    """Dies unless theme is light, dark or empty and background #rrggbb, picture or empty."""
    if theme and theme not in THEMES:
        ui.die(f"theme: light or dark, not {theme!r}")
    if background and background.lower() != PICTURE and not COLOR_RE.match(background):
        ui.die(f"background: a colour as #rrggbb, or picture (the desktop's own), not {background!r}")


def of(g) -> tuple[str, str]:
    """(theme, background) a machine's VMs get: its definition's theme ("": the desktop's own)
    and background colour, DEFAULT_BACKGROUND when it sets none ("": picture, the desktop's own)."""
    theme, bg = g["GUEST_THEME"].lower(), g["GUEST_BACKGROUND"].lower()
    return (theme if theme in THEMES else ""), ("" if bg == PICTURE else bg if COLOR_RE.match(bg) else DEFAULT_BACKGROUND)


def apply(vm, *, wait: bool = False) -> bool:
    """Applies the machine's appearance to a running VM's desktop. Linux and macOS wait for
    this boot's desktop session in the guest, in the background unless `wait` (a VM just
    started: its session may not be up yet); Windows runs it in the session now. Never fatal:
    False (with a warning) when it couldn't."""
    g = vm.g
    theme, bg = of(g)
    if g.physical:
        return False                    # a real computer's look is its owner's
    try:
        if g.windows:
            return _windows(vm, theme, bg)
        if g.macos:
            return _macos(vm, theme, bg, wait)
        if g["GUEST_DESKTOP_NAME"] == "console":
            return False
        return _linux(vm, theme, bg, wait)
    except (OSError, ui.Fatal) as e:
        ui.warn(f"{g.ref}: appearance not applied: {e}")
        return False


def _linux(vm, theme: str, bg: str, wait: bool) -> bool:
    script = (SCRIPTS / "linux.sh").read_text()
    run = f"sh ~/.cache/wjtest/appearance.sh {shlex.quote(theme)} {shlex.quote(bg)}"
    cmd = ("mkdir -p ~/.cache/wjtest && cat > ~/.cache/wjtest/appearance.sh && "
           + (f"{run} 2>&1 | tee ~/.cache/wjtest/appearance.log" if wait
              else f"(nohup {run} > ~/.cache/wjtest/appearance.log 2>&1 &)"))
    return _ssh_stdin(vm, cmd, script)


def _macos(vm, theme: str, bg: str, wait: bool) -> bool:
    from ..providers.vz import IN_SESSION
    script = (SCRIPTS / "macos.py").read_text()
    # tester's desktop session (autologin, a moment after SSH answers), then the script in it.
    run = ("for i in $(seq 180); do launchctl print gui/$(id -u tester) >/dev/null 2>&1 && break; sleep 1; done; "
           f"{IN_SESSION}/usr/local/bin/python3.12 ~/.cache/wjtest/appearance.py {shlex.quote(theme)} {shlex.quote(bg)}")
    cmd = ("mkdir -p ~/.cache/wjtest && cat > ~/.cache/wjtest/appearance.py && "
           + (f"sh -c {shlex.quote(run)} 2>&1 | tee ~/.cache/wjtest/appearance.log" if wait
              else f"(nohup sh -c {shlex.quote(run)} > ~/.cache/wjtest/appearance.log 2>&1 &)"))
    return _ssh_stdin(vm, cmd, script)


def _windows(vm, theme: str, bg: str) -> bool:
    import time

    from ..providers.windows import WIN_PS
    if not vm.ssh_ok('powershell -NoProfile -Command "New-Item -ItemType Directory -Force C:\\wjtest\\run | Out-Null"'):
        return False
    # The session it runs in: tester's automatic login, a moment after SSH answers.
    for _ in range(45):
        if vm.ssh_ok('powershell -NoProfile -Command "if (Get-Process explorer -ErrorAction SilentlyContinue) { exit 0 } else { exit 1 }"'):
            break
        time.sleep(2)
    with tempfile.TemporaryDirectory() as tmp:
        ps1, cmd = Path(tmp) / "appearance.ps1", Path(tmp) / "appearance.cmd"
        ps1.write_bytes((SCRIPTS / "windows.ps1").read_bytes())
        cmd.write_bytes((f'@powershell -NoProfile -ExecutionPolicy Bypass -File C:\\wjtest\\run\\appearance.ps1 '
                         f'-Theme "{theme}" -Background "{bg}"\r\n').encode())
        if not vm.scp(str(ps1), str(cmd), "tester@127.0.0.1:C:/wjtest/run/"):
            return False
    r = vm.ssh(f"{WIN_PS} C:\\wjtest\\wjtest-desktop.ps1 run C:\\wjtest\\run\\appearance.cmd 120", capture=True)
    if r.returncode != 0:
        ui.warn(f"{vm.g.ref}: appearance not applied (is someone logged in?): {(r.stdout or r.stderr).strip()[-300:]}")
        return False
    if r.stdout.strip():
        ui.log(f"{vm.g.ref}: {r.stdout.strip().splitlines()[-1]}")
    return True


def _ssh_stdin(vm, command: str, text: str) -> bool:
    import subprocess

    from ..providers.qemu import ssh_env
    r = subprocess.run(vm.argv(command), input=text, text=True, capture_output=True, env=ssh_env())
    out = (r.stdout or "").strip()
    if r.returncode != 0:
        ui.warn(f"{vm.g.ref}: appearance not applied: {(out or r.stderr or '').strip()[-300:]}")
        return False
    if out:
        ui.log(f"{vm.g.ref}: {out.splitlines()[-1]}")
    return True
