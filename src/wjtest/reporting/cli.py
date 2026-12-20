"""wjtest report [RUN] [--pdf] [--rebuild] [--theme T] [--print]: a run's report, made when it has none or
when asked, then opened (or its path printed).

RUN is a run's folder, a run id in the project's .wjtest/runs/, or nothing: the latest there.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

from .. import project as projmod
from .. import ui
from . import HTML, JSON, PDF, model, write
from .. import util


def _runs_dir(proj) -> Path:
    return proj.output / "runs" if proj else Path.cwd() / ".wjtest" / "runs"


def find_run(arg: str | None, proj) -> Path:
    if arg:
        p = Path(arg).expanduser()
        if p.is_dir():
            return p.resolve()
        p = _runs_dir(proj) / arg
        if p.is_dir():
            return p
        ui.die(f"no run {arg} (a run's folder, or an id in {_runs_dir(proj)})")
    runs = _runs_dir(proj)
    found = sorted((d for d in runs.iterdir() if d.is_dir() and model.target_dirs(d)), key=lambda d: d.name) \
        if runs.is_dir() else []
    if not found:
        ui.die(f"no runs in {runs}")
    return found[-1]


def kind_of(run_dir: Path) -> str:
    """What made the run: its summary's, else its report's."""
    with contextlib.suppress(OSError):
        head = (run_dir / "summary.md").read_text().split("\n", 1)[0]
        if head.startswith("# wjtest test"):
            return "test"
    with contextlib.suppress(OSError, ValueError, KeyError):
        return json.loads((run_dir / JSON).read_text())["run"]["kind"]
    return ""


def open_file(path: Path) -> bool:
    opener = "open" if sys.platform == "darwin" else "xdg-open" if shutil.which("xdg-open") else None
    if sys.platform == "win32":
        os.startfile(str(path))  # noqa: S606 - the user's own report
        return True
    if not opener or (sys.platform.startswith("linux") and not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))):
        return False
    from ..host import hostos
    subprocess.Popen([opener, str(path)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **hostos.detached())
    return True


def command(argv: list[str]) -> int:
    p = util.Parser(prog="wjtest report", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("run", nargs="?", help="a run's folder or id (default: the latest)")
    p.add_argument("--pdf", action="store_true", help="the PDF (made if missing; an error without an engine)")
    p.add_argument("--html", action="store_true", help="the HTML, even when there's a PDF")
    p.add_argument("--rebuild", action="store_true", help="make it again from the run's files")
    p.add_argument("--theme", choices=model.THEMES, help="make it again in this theme (light, dark, or auto: the HTML "
                                                         "follows the viewer's system)")
    p.add_argument("--print", dest="print_only", action="store_true", help="print the path, don't open it")
    a = p.parse_args(argv)
    proj = projmod.find()
    run_dir = find_run(a.run, proj)
    have = run_dir / (PDF if a.pdf else HTML)
    if a.theme:
        os.environ["WJTEST_REPORT_THEME"] = a.theme
    if a.rebuild or a.theme or not have.exists() or not (run_dir / JSON).exists():
        try:
            out = write(run_dir, kind_of(run_dir), proj, make_pdf="always" if a.pdf else None)
        except RuntimeError as e:
            ui.die(str(e))
        if out["pdf_error"] and not a.html:
            ui.log(f"HTML only: {out['pdf_error']}")
    path = run_dir / PDF if (a.pdf or not a.html) and (run_dir / PDF).exists() else run_dir / HTML
    if a.print_only or not open_file(path):
        print(path)
    else:
        ui.log(f"opening {path}")
    return 0
