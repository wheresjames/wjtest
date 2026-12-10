"""wjtest tools in a VM: the `tester` user with wjtest's SSH key and sudo, and an SSH server
(recipes/bootstrap/). Built into machines made from cloud images; installed by hand otherwise,
either in the install VM (the machine's base) or in a running VM, from its Tools tab: the
command fetches the script from http://10.0.2.100/ (progress.guest_endpoint), which serves it
with STAY=1, and the script reports back there when it's done. Per VM: layers saved from it carry
them."""

from __future__ import annotations

import hashlib
from pathlib import Path

from .. import RECIPES, config, util
from ..progress import GUEST_ADDR

# What to run in the guest, as root (Linux) or in an elevated PowerShell (Windows).
LINES = {"linux": f"curl -fsSL http://{GUEST_ADDR}/bootstrap | sudo sh",
         "linux_wget": f"wget -qO- http://{GUEST_ADDR}/bootstrap | su -c sh",
         "windows": f"irm http://{GUEST_ADDR}/bootstrap.ps1 | iex"}
# Where the script leaves its version in the guest.
VERSION_FILE = {"linux": "/usr/local/share/wjtest/tools-version", "windows": r"C:\ProgramData\wjtest\tools-version"}


def _source(windows: bool) -> str:
    return (RECIPES / "bootstrap" / ("bootstrap.ps1" if windows else "bootstrap.sh")).read_text()


def version() -> str:
    """The tools' version: of the scripts themselves (any change to them is a new version)."""
    return hashlib.sha256((_source(False) + _source(True)).encode()).hexdigest()[:12]


def script(layout: config.Layout, windows: bool = False, stay: bool = False) -> str:
    """The script with wjtest's key in it; stay: for a running VM (no power-off at the end)."""
    key = Path(str(util.guest_key(layout)) + ".pub").read_text().strip()
    return (_source(windows).replace("@SSH_KEY@", key).replace("@STAY@", "1" if stay else "")
            .replace("@VERSION@", version()))
