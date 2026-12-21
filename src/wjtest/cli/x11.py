"""wjtest term --x11: programs started in a Linux VM's shell open on this desktop (SSH's X11
forwarding, trusted: untrusted, most programs fail). The shell is this terminal's own ssh, so
the display is the one this terminal has; wjtestd has no part in it. While it's connected, a
program in the VM can see this desktop's screen and keys: only when asked, never for an AI agent."""

from __future__ import annotations

import os
import shutil

from .. import ui
from ..host import hostos

OPTS = ("-Y", "-o", "ControlMaster=no", "-o", "ControlPath=none")

# xauth in the VM (sshd forwards nothing without it), and an sshd that forwards: some
# distributions' doesn't unless told.
GUEST = r"""
if ! command -v xauth >/dev/null 2>&1; then
  echo "wjtest: installing xauth"
  if command -v apt-get >/dev/null; then a="sudo -n env DEBIAN_FRONTEND=noninteractive apt-get install -y -q xauth"; $a || { sudo -n apt-get update -q && $a; }
  elif command -v dnf >/dev/null; then sudo -n dnf install -y -q xorg-x11-xauth || sudo -n dnf install -y -q xauth
  elif command -v pacman >/dev/null; then sudo -n pacman -S --noconfirm --needed xorg-xauth
  elif command -v zypper >/dev/null; then sudo -n zypper -n install xauth
  elif command -v apk >/dev/null; then sudo -n apk add xauth
  fi
  command -v xauth >/dev/null 2>&1 || exit 1
fi
if sudo -n "$(command -v sshd || echo /usr/sbin/sshd)" -T 2>/dev/null | grep -qi '^x11forwarding no'; then
  echo "wjtest: turning on sshd's X11 forwarding"
  echo 'X11Forwarding yes' | sudo -n tee /etc/ssh/sshd_config.d/00-wjtest-x11.conf >/dev/null || exit 1
  sudo -n systemctl reload sshd 2>/dev/null || sudo -n systemctl reload ssh || exit 1
fi
"""

# In the session: sshd refused, which ssh doesn't say.
CHECK = '[ -n "$DISPLAY" ] || echo "wjtest: the VM\'s sshd gave this shell no display: X11 programs will not open" >&2; '


def check_here(g=None) -> None:
    """Refused, with why, before anything is leased. g: the machine, when it's known."""
    from .. import agents
    if agents.current():
        ui.die("--x11: not for an AI agent (programs in the VM could see this desktop's screen and keys)", code=ui.REFUSED)
    check_guest(g)
    if not os.environ.get("DISPLAY"):
        ui.die("--x11: this terminal has no X11 display (DISPLAY isn't set)"
               + (": install XQuartz, then log in again" if hostos.MACOS else ": run it in a terminal on the desktop"))
    if not hostos.WINDOWS and not shutil.which("xauth", path=os.environ.get("PATH", "") + ":/opt/X11/bin"):
        ui.die("--x11 needs xauth on this computer: sudo apt install xauth (dnf install xorg-x11-xauth, pacman -S xorg-xauth)")


def check_guest(g) -> None:
    if g is not None and (g.windows or g.macos or g.physical):
        ui.die(f"--x11: for a Linux VM, and {g.name} isn't one", code=ui.USAGE)


def ready(vm) -> None:
    """The started VM able to forward."""
    check_guest(vm.g)
    r = vm.ssh(GUEST, capture=True)
    for line in r.stdout.splitlines():
        if line.startswith("wjtest: "):
            ui.log(line.removeprefix("wjtest: ") + " in the VM")
    if r.returncode != 0:
        said = "\n".join(x for x in (r.stdout + r.stderr).splitlines() if x.strip())[-800:]
        ui.die(f"--x11 needs xauth and X11 forwarding in the VM, and setting them up failed:\n{said}")
