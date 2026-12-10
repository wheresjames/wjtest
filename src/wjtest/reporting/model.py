"""A run's report as data (wjtest-report.json, docs/reports.md): wjtest's frame (what ran,
where, when, the verdict) around sections, each from one source in the run's folder:

  checks        results.json (the standard results format, wjtest-results/1)
  tests         reports/summary.json (JUnit, CTest, TAP, Go read by run/reports.py)
  notes         report.d/*.md, or the project's own report.md when it has no results.json
  network       network.json (the VM's network, and the [network] verdict)
  environment   the machine, its session and versions
  screenshots   shots/ (the checks' evidence is shown with them; the rest here)
  output        the end of log.txt
  artifacts     artifacts/ (wjtest run)

Built from the files alone, so any run's folder can be reported again (wjtest report <run>).
A run's folder holds one target (its own run.json or results.json at the top) or one
folder per target (wjtest test, a run on several targets).
"""

from __future__ import annotations

import contextlib
import json
import re
import socket
import time
from pathlib import Path

from .. import __version__

FORMAT = "wjtest-report/1"
RESULTS = ("PASS", "FAIL", "SKIP", "ERROR")
OUTPUT_LINES = 200
OUTPUT_BYTES = 8 * 1024 * 1024    # read of a log's end, at most
TARGET_FILES = ("run.json", "results.json", "log.txt", "report.md", "network.json")
REPORT_JSON = "wjtest-report.json"


def _json(p: Path):
    try:
        return json.loads(p.read_text())
    except (OSError, ValueError):
        return None


def target_dirs(run_dir: Path) -> list[Path]:
    """The run's targets: the folder itself when it is one, else its folders that are."""
    if any((run_dir / f).exists() for f in ("run.json", "results.json")):
        return [run_dir]
    return sorted(d for d in run_dir.iterdir() if d.is_dir() and not d.name.startswith(".")
                  and any((d / f).exists() for f in TARGET_FILES))


def _started(run_dir: Path, recs: list[dict]) -> float | None:
    m = re.match(r"(\d{8}-\d{6})", run_dir.name)
    if m:
        with contextlib.suppress(ValueError):
            return time.mktime(time.strptime(m.group(1), "%Y%m%d-%H%M%S"))
    ends = [r["ended"] - sum((r.get("phases") or {}).values()) for r in recs if r.get("ended")]
    return min(ends) if ends else None


# ---- sections ---------------------------------------------------------------------------------

def checks_section(d: Path) -> dict | None:
    r = _json(d / "results.json")
    if not isinstance(r, dict) or not isinstance(r.get("results"), list):
        return None
    results = []
    for x in r["results"]:
        if not isinstance(x, dict):
            continue
        res = str(x.get("result", "")).upper()
        results.append({"id": str(x.get("id", "")), "name": str(x.get("name", "")),
                        "result": res if res in RESULTS else "ERROR", "seconds": x.get("seconds"),
                        "group": x.get("group") or "",
                        "details": [str(t) for t in x.get("details") or []],
                        "evidence": [[str(e[0]), str(e[1])] for e in x.get("evidence") or []
                                     if isinstance(e, (list, tuple)) and len(e) == 2],
                        "network": _check_network(x.get("network"))})
    counts = {k: sum(1 for x in results if x["result"] == k) for k in RESULTS}
    status = "failed" if counts["FAIL"] or counts["ERROR"] else "passed" if results else "none"
    info = r.get("info") if isinstance(r.get("info"), dict) else {}
    return {"kind": "checks", "title": "Checks", "status": status, "counts": counts,
            "info": {str(k): str(v) for k, v in info.items() if v not in (None, "")},
            "format": r.get("format") or "wjtest-results/1", "results": results}


def _check_network(n) -> dict | None:
    """A check's own network use (results.json's "network": the agent's marks around it): what
    the project-side reached apart from the system's own."""
    if not isinstance(n, dict):
        return None
    flows = [f for f in n.get("flows") or [] if isinstance(f, dict)]
    looks = [x for x in n.get("lookups") or [] if isinstance(x, dict)]
    return {"flows": [f for f in flows if not f.get("system")], "lookups": [x for x in looks if not x.get("system")],
            "system": sum(1 for f in flows if f.get("system")) + sum(1 for x in looks if x.get("system")),
            "traced": bool(n.get("traced"))}


def tests_section(d: Path) -> dict | None:
    s = _json(d / "reports" / "summary.json")
    if not isinstance(s, dict) or not s.get("reports"):
        return None
    return {"kind": "tests", "title": "Tests", "status": "failed" if s.get("failed") else "passed",
            "counts": {k: s.get(k, 0) for k in ("passed", "failed", "skipped")}, "formats": s.get("formats", []),
            "failures": s.get("failures", [])}


def notes_sections(d: Path, has_checks: bool) -> list[dict]:
    out = []
    for f in sorted((d / "report.d").glob("*.md")) if (d / "report.d").is_dir() else []:
        text = f.read_text(errors="replace")
        m = re.match(r"#\s+(.+)\n", text)
        out.append({"kind": "notes", "title": m.group(1).strip() if m else f.stem.replace("-", " ").replace("_", " ").title(),
                    "markdown": text[m.end():] if m else text, "base": str(f.parent.relative_to(d))})
    rep = d / "report.md"
    if rep.is_file() and not has_checks:
        out.append({"kind": "notes", "title": "The project's report", "markdown": rep.read_text(errors="replace"),
                    "base": "."})
    return out


def network_section(d: Path, project=None) -> dict | None:
    """What the VM's network did, the system's own (netwatch.classify, with the project's
    [network] system patterns) apart from the rest."""
    from ..network import netwatch
    n = _json(d / "network.json")
    if not isinstance(n, dict):
        return None
    sec = project.section("network") if project else {}
    procs = sec.get("processes") or []
    netwatch.classify(n, sec.get("system") or [], [procs] if isinstance(procs, str) else procs)
    flows = [f for f in n.get("flows", []) if f.get("kind") not in ("wjtest", "setup")]
    v = n.get("verdict")
    status = "failed" if v and v.get("state") == "failed" else "passed" if v and v.get("state") == "ok" else "info"
    return {"kind": "network", "title": "Network", "status": status, "allowed": n.get("network") is not False,
            "packets": n.get("packets", 0), "flows": [f for f in flows if not f.get("system")],
            "lookups": [x for x in n.get("lookups", []) if not x.get("system")],
            "system_flows": [f for f in flows if f.get("system")],
            "system_lookups": [x for x in n.get("lookups", []) if x.get("system")],
            "traced": (n.get("procs") or {}).get("state") == "running",
            "procs_note": (n.get("procs") or {}).get("error") or "", "verdict": v}


def layers_line(chain: list[dict]) -> str:
    """A container's layers, top first: "tools 3f2a9c1e, setup 8b2d4f1a0c3e, base 1a2b3c4d5e6f"."""
    out = []
    for c in chain:
        k = c.get("kind", "")
        ident = (c.get("key") or "")[:8] if k == "tools" else c.get("id", "")
        out.append(f"{k} {ident}".strip() + (f" ({c['name']})" if k == "tweak" and c.get("name") else ""))
    return ", ".join(out)


def environment_section(d: Path, rec: dict, checks: dict | None) -> dict:
    items: list[list[str]] = []
    t = rec.get("target") or {}
    if t.get("ref") or t.get("name"):
        items.append(["Target", f"{t.get('ref') or t.get('name')} ({t.get('kind', '')})".replace(" ()", "")])
    # What a container name resolved to: the name as given, the layer it
    # was (a tools layer's key and what it got, a saved layer), and the chain below it.
    env = t.get("env") or {}
    if env and env.get("named") and env.get("named") != env.get("target"):
        items.append(["Named", f"{env['named']} → {('layer ' + env['key']) if env.get('key') else env.get('image', '')}"
                      + (f" ({env['note']})" if env.get("note") else "")])
    if t.get("chain"):
        items.append(["Layers", layers_line(t["chain"])])
        tools = [c for c in t["chain"] if c.get("kind") == "tools"]
        for c in tools:
            items.append([f"Tools {c.get('key', '')[:8]}", " ".join(c.get("toolsets") or []) + (f" + {' '.join(c['packages'])}" if c.get("packages") else "")
                          + (f" (contents {c['contents']})" if c.get("contents") else "")])
    machine = (t.get("ref") or "").split("/")[0]
    if machine and t.get("kind") in ("vm", "physical"):
        with contextlib.suppress(Exception):
            from ..catalog import machines
            s = machines.load_settings(machine) or {}
            if s.get("GUEST_DESC"):
                items.append(["Machine", s["GUEST_DESC"]])
            if s.get("GUEST_ARCH"):
                items.append(["CPU", s["GUEST_ARCH"]])
    if t.get("os"):
        items.append(["OS", t["os"]])
    if checks:
        for k in ("platform", "session", "desktop"):
            if checks["info"].get(k):
                items.append([k.title(), checks["info"][k]])
    src = rec.get("source") or {}
    if src.get("commit"):
        items.append(["Source", f"{src.get('name', '')} {src['commit']}{' (with changes)' if src.get('dirty') else ''}".strip()])
    return {"kind": "environment", "title": "Environment", "status": "info", "items": items}


def screenshots_section(d: Path, checks: dict | None) -> dict | None:
    used = {e[1] for x in (checks or {}).get("results", []) for e in x["evidence"]}
    shots = sorted(p for p in (d / "shots").glob("*.png")) if (d / "shots").is_dir() else []
    rest = [p for p in shots if str(p.relative_to(d)) not in used]
    # wjtest's own screenshot after the checks last, the others in name order.
    rest.sort(key=lambda p: (p.name == "screen.png", p.name))
    if not rest:
        return None
    return {"kind": "screenshots", "title": "Screenshots", "status": "info",
            "images": [{"label": "The screen afterwards" if p.name == "screen.png" else p.stem, "path": str(p.relative_to(d))}
                       for p in rest]}


# The lines worth pointing at in a failed run's output (as the UI's log view picks them).
FAILURE_LINE = re.compile(r"(?i:(^|\s)(error|fatal)(\[\w+\])?:|CMake Error|undefined reference|make(\[\d+\])?: \*\*\*"
                          r"|^Traceback \(most recent|panic:)|\bFAIL(ED|URE)?\b|\*\*\*Failed|npm ERR!|^\s*✗|\bERROR\b"
                          r"|\b[1-9]\d* tests? failed out of")


def output_section(d: Path, failed: bool) -> dict | None:
    f = next((d / n for n in ("log.txt", "logs/session.log") if (d / n).is_file()), None)   # a test run's: its session
    if f is None:
        return None
    # The end of it (a run's log can be gigabytes): the failures are looked for there too.
    size = f.stat().st_size
    with open(f, "rb") as fh:
        fh.seek(max(0, size - OUTPUT_BYTES))
        data = fh.read()
    lines = data.decode(errors="replace").splitlines()
    if size > OUTPUT_BYTES and lines:
        lines = lines[1:]                        # the first is likely cut
    marked = [i for i, x in enumerate(lines) if FAILURE_LINE.search(x)][:50] if failed else []
    return {"kind": "output", "title": "Output", "status": "info", "total": len(lines), "file": str(f.relative_to(d)),
            "lines": lines[-OUTPUT_LINES:], "first": max(0, len(lines) - OUTPUT_LINES),
            "marked": [[i, lines[i]] for i in marked]}


def artifacts_section(d: Path) -> dict | None:
    a = d / "artifacts"
    if not a.is_dir():
        return None
    files = [{"path": str(p.relative_to(d)), "size": p.stat().st_size} for p in sorted(a.rglob("*")) if p.is_file()]
    if not files:
        return None
    return {"kind": "artifacts", "title": "Artifacts", "status": "info", "files": files[:500], "more": max(0, len(files) - 500)}


# ---- targets and the run ----------------------------------------------------------------------

def _verdict(rec: dict, sections: list[dict]) -> dict:
    state = rec.get("state") or rec.get("status") or ""
    by = {s["kind"]: s for s in sections}
    why = []
    if state in ("cancelled", "stopped"):
        return {"state": "cancelled", "line": "stopped before the end"}
    c = by.get("checks")
    if c and c["status"] == "failed":
        bad = [x["id"] for x in c["results"] if x["result"] in ("FAIL", "ERROR")]
        why.append(f"{len(bad)} check{'s' if len(bad) != 1 else ''} failed ({', '.join(bad[:6])}{'…' if len(bad) > 6 else ''})")
    t = by.get("tests")
    if t and t["status"] == "failed":
        why.append(f"{t['counts']['failed']} test{'s' if t['counts']['failed'] != 1 else ''} failed")
    n = by.get("network")
    if n and n["status"] == "failed":
        why.append("unexpected network use: " + ", ".join(sorted({b["host"] for b in n["verdict"]["breaches"]})[:4]))
    rc = rec.get("rc")
    if why:
        return {"state": "failed", "line": "; ".join(why)}
    if state in ("failed", "error") or rc not in (None, 0):
        return {"state": "failed", "line": f"exit status {rc}" if rc not in (None, 0) else state}
    if not rec and not c and not t:
        return {"state": "unknown", "line": "no record of how it ended"}
    parts = []
    if c:
        parts.append(f"{c['counts']['PASS']} check{'s' if c['counts']['PASS'] != 1 else ''} passed"
                     + (f", {c['counts']['SKIP']} skipped" if c["counts"]["SKIP"] else ""))
    if t:
        parts.append(f"{t['counts']['passed']} tests passed")
    return {"state": "passed", "line": "; ".join(parts) or "finished without errors"}


def target(d: Path, run_dir: Path, project=None) -> dict:
    rec = _json(d / "run.json") or {}
    deploy = _json(d / "deploy" / "run.json") or {}
    checks = checks_section(d)
    sections: list[dict] = []
    if checks:
        sections.append(checks)
    t = tests_section(d)
    if t:
        sections.append(t)
    sections += notes_sections(d, bool(checks))
    n = network_section(d, project)
    if n:
        sections.append(n)
    v = _verdict(rec, sections)
    for s in (screenshots_section(d, checks), environment_section(d, rec, checks),
              output_section(d, v["state"] not in ("passed",)), artifacts_section(d)):
        if s and (s["kind"] != "environment" or s["items"]):
            sections.append(s)
    tgt = rec.get("target") or {}
    # A container by the name it was given (an alias, <env>@<target>), not only its target's.
    name = (tgt.get("env") or {}).get("named") or tgt.get("ref") or tgt.get("name") \
        or (checks or {}).get("info", {}).get("target") or d.name
    phases = []
    for r in (deploy, rec):
        for k, secs in (r.get("phases") or {}).items():
            phases.append({"name": "deploy" if r is deploy and k == "check" else k, "seconds": round(secs, 1)})
    return {"name": name, "machine": name.split("/")[0], "kind": tgt.get("kind", ""),
            "layers": layers_line(tgt["chain"]) if tgt.get("chain") else "",
            "dir": "." if d == run_dir else str(d.relative_to(run_dir)), "verdict": v, "phases": phases,
            "seconds": round(sum(p["seconds"] for p in phases), 1) or None, "sections": sections,
            "label": rec.get("label", ""), "command": " ".join(rec.get("argv") or [])}


def _overall(targets: list[dict]) -> dict:
    states = [t["verdict"]["state"] for t in targets]
    if not targets:
        return {"state": "unknown", "line": "nothing ran"}
    bad = [t for t in targets if t["verdict"]["state"] in ("failed", "error")]
    if not bad and all(s == "passed" for s in states):
        return {"state": "passed", "line": "passed on " + (targets[0]["name"] if len(targets) == 1 else f"all {len(targets)} targets")}
    if bad and len(bad) == len(targets):
        return {"state": "failed", "line": targets[0]["verdict"]["line"] if len(targets) == 1
                else f"failed on all {len(targets)} targets"}
    if bad:
        return {"state": "partial", "line": f"failed on {', '.join(t['name'] for t in bad)}; "
                                            f"{len(targets) - len(bad)} of {len(targets)} passed"}
    return {"state": states[0] if len(set(states)) == 1 else "partial", "line": ", ".join(sorted(set(states)))}


def brand(project) -> dict:
    """[report] in wjtest.toml: title, logo (a file in the project: SVG, PNG or JPEG), accent (a
    CSS colour), footer. wjtest's own when not given."""
    sec = project.section("report") if project else {}
    logo = sec.get("logo")
    path = None
    if logo and project:
        p = (project.root / str(logo)).resolve()
        if p.is_file() and p.suffix.lower() in (".svg", ".png", ".jpg", ".jpeg"):
            path = str(p)
    accent = str(sec.get("accent") or "")
    if not re.fullmatch(r"#[0-9a-fA-F]{3,8}|[a-zA-Z]{3,20}", accent):
        accent = ""
    return {"title": str(sec.get("title") or ""), "logo": path, "accent": accent or "#2f6fdb",
            "footer": str(sec.get("footer") or ""), "custom": bool(sec.get("title") or path or sec.get("accent")),
            "theme": theme(project)}


THEMES = ("light", "dark", "auto")


def theme(project=None) -> str:
    """light, dark or auto (the HTML follows the viewer's system; printed, it's light): the
    project's [report] theme, else this computer's ([report] theme in config.toml: the UI's
    System page sets it), else light. WJTEST_REPORT_THEME overrides both."""
    import os

    from .. import config
    for v in (os.environ.get("WJTEST_REPORT_THEME"), (project.section("report") if project else {}).get("theme"),
              config.settings("report").get("theme")):
        if v and str(v).lower() in THEMES:
            return str(v).lower()
    return "light"


def _family(kind: str | None) -> str:
    """check and test run the same checks: one family for comparing."""
    return "check" if kind in ("check", "test") else kind or ""


def previous(run_dir: Path, kind: str) -> dict | None:
    """The run of the same kind before this one, beside it (its report): for "new failure" and
    "fixed" marks, and comparisons later."""
    parent = run_dir.parent
    with contextlib.suppress(OSError):
        for d in sorted((x for x in parent.iterdir() if x.is_dir() and x.name < run_dir.name), reverse=True):
            r = _json(d / REPORT_JSON)
            if isinstance(r, dict) and _family(r.get("run", {}).get("kind")) == _family(kind):
                return r
    return None


def _compare(rep: dict, prev: dict | None) -> None:
    """Each check's result last time, on the same machine: was (PASS, FAIL...) and change."""
    if not prev:
        return
    # A name that ran on other layers than last time says so (an alias moved, an Update).
    layers_before = {t.get("machine"): t.get("layers", "") for t in prev.get("targets", [])}
    for t in rep["targets"]:
        was = layers_before.get(t["machine"], "")
        if t.get("layers") and was and was != t["layers"]:
            t["layers_changed"] = was
    before = {}
    for t in prev.get("targets", []):
        for s in t.get("sections", []):
            if s.get("kind") == "checks":
                for x in s["results"]:
                    before[(t.get("machine"), x["id"])] = x["result"]
    for t in rep["targets"]:
        for s in t["sections"]:
            if s["kind"] == "checks":
                for x in s["results"]:
                    was = before.get((t["machine"], x["id"]))
                    if was:
                        x["was"] = was
                        bad = ("FAIL", "ERROR")
                        x["change"] = ("new failure" if x["result"] in bad and was not in bad
                                       else "fixed" if was in bad and x["result"] not in bad else "")


def build(run_dir: Path, kind: str = "", project=None, command: str = "") -> dict:
    run_dir = Path(run_dir)
    targets = [target(d, run_dir, project) for d in target_dirs(run_dir)]
    recs = [r for r in (_json(d / "run.json") for d in target_dirs(run_dir)) if r]
    kind = kind or (recs[0].get("name") if recs else "") or "run"
    started = _started(run_dir, recs)
    ended = max((r["ended"] for r in recs if r.get("ended")), default=None)
    name = (project.name if project else "") or next((r.get("project") for r in recs if r.get("project")), "") or \
        next(((r.get("source") or {}).get("name") for r in recs if (r.get("source") or {}).get("name")), "")
    src = next((r.get("source") for r in recs if (r.get("source") or {}).get("commit")), None) or {}
    prev = previous(run_dir, kind)
    rep = {"format": FORMAT, "brand": brand(project),
           "run": {"id": run_dir.name, "kind": kind, "project": name,
                   "command": command or (targets[0]["command"] if len(targets) == 1 else ""),
                   "started": started, "ended": ended, "host": socket.gethostname(), "wjtest": __version__,
                   "source": {k: src[k] for k in ("name", "commit", "dirty", "url") if k in src}},
           "verdict": _overall(targets), "targets": targets,
           "previous": {"id": prev["run"]["id"], "verdict": prev["verdict"]} if prev else None}
    _compare(rep, prev)
    return rep
