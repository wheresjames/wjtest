"""The check bundle: the project's checks plus wjtest's guest agent, in one directory.

The agent (agent/image.py, agent/drivers/) sits next to the project's runner, so the
runner imports it as `from image import ...` and `from drivers.x11 import ...`. The bundle is mounted at /checks in
containers and copied to ~/.cache/wjtest/checks in guests. It is built in the project's output
directory.
"""

from __future__ import annotations

import shutil
from pathlib import Path

from .. import AGENT, config, ui
from ..project import Project

IGNORE = shutil.ignore_patterns("__pycache__", "*.pyc")


def build(project: Project, layout: config.Layout) -> Path:
    src = project.checks_dir
    if not src or not src.is_dir():
        ui.die(f"{project.root / 'wjtest.toml'}: [checks] dir is missing or not a directory")
    out = project.output / "bundle" / "checks"
    if out.exists():
        shutil.rmtree(out)
    shutil.copytree(src, out, ignore=IGNORE)
    for item in AGENT.rglob("*"):
        if "__pycache__" in item.parts or item.suffix == ".pyc" or item.is_dir():
            continue
        rel = item.relative_to(AGENT)
        dest = out / rel
        if dest.exists():
            # A project carrying its own copy of the agent is fine as
            # long as it is the same file.
            if dest.read_bytes() != item.read_bytes():
                ui.die(f"{src / rel} differs from wjtest's agent file of the same name")
            continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(item, dest)
    return out
