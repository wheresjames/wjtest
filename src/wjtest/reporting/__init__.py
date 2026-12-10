"""wjtest's standard report for every run (docs/reports.md): wjtest-report.json (the model),
wjtest-report.html (one file, images in it), wjtest-report.pdf (when this computer has an
engine: pdf.py) and wjtest-junit.xml (the checks, for CI), at the top of the run's folder.

finish() is called at the end of check, test, run and task; `wjtest report`
makes (or opens) one for any run folder. A report never fails a run:
what goes wrong making it is a warning.
"""

from __future__ import annotations

import json
import os
import shlex
import sys
from pathlib import Path

from .. import ui
from . import junit, model, pdf, render

JSON, HTML, PDF, JUNIT = "wjtest-report.json", "wjtest-report.html", "wjtest-report.pdf", "wjtest-junit.xml"


def settings(project) -> dict:
    """[report] in wjtest.toml: pdf = auto|always|never, junit = true|false (and the branding:
    model.brand)."""
    sec = project.section("report") if project else {}
    mode = str(sec.get("pdf", "auto")).lower()
    return {"pdf": mode if mode in ("auto", "always", "never") else "auto", "junit": sec.get("junit", True) is not False}


def write(run_dir: Path, kind: str = "", project=None, command: str = "", make_pdf: str | None = None) -> dict:
    """Writes the report's files; {json, html, pdf, junit: paths or None, pdf_error: why not}."""
    run_dir = Path(run_dir)
    conf = settings(project)
    mode = make_pdf or conf["pdf"]
    rep = model.build(run_dir, kind, project, command)
    out = {"json": run_dir / JSON, "html": run_dir / HTML, "pdf": None, "junit": None, "pdf_error": "", "report": rep}
    out["json"].write_text(json.dumps(rep, indent=1) + "\n")
    tmp = run_dir / (HTML + ".tmp")
    tmp.write_text(render.to_html(rep, run_dir))
    os.replace(tmp, out["html"])
    if conf["junit"] and junit.has_cases(rep):
        out["junit"] = run_dir / JUNIT
        out["junit"].write_text(junit.to_xml(rep))
    if mode != "never":
        try:
            out["engine"] = pdf.make(out["html"], run_dir / PDF)
            out["pdf"] = run_dir / PDF
        except Exception as e:  # noqa: BLE001 - no engine, or it failed: the HTML stands
            out["pdf_error"] = str(e)
            if mode == "always":
                raise
    return out


def finish(run_dir: Path, kind: str, project=None, command: str = "") -> Path | None:
    """At the end of a run: the report written and named, or a warning. The file to open.
    The command shown is the one typed, unless the caller says otherwise."""
    if not command and sys.argv[1:]:
        command = "wjtest " + shlex.join(sys.argv[1:])
    try:
        out = write(run_dir, kind, project, command)
    except Exception as e:  # noqa: BLE001
        ui.warn(f"no report: {e}")
        return None
    shown = out["pdf"] or out["html"]
    rel = _short(shown)
    ui.log(f"report: {rel}")
    if not out["pdf"] and out["pdf_error"] and settings(project)["pdf"] != "never":
        ui.log(f"  (HTML only: {out['pdf_error']})")
    return shown


def _short(p: Path) -> str:
    try:
        return str(p.relative_to(Path.cwd()))
    except ValueError:
        return str(p)
