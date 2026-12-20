"""Globs with ** and the test reports a run leaves behind.

An exit status says something failed; a report says what. After the command, the files
matching the report globs (written during the run) are copied back and read: JUnit XML,
CTest's Test.xml, TAP and `go test -json`. Unknown files are skipped.
"""

from __future__ import annotations

import json
import re
import xml.etree.ElementTree as ET
from functools import lru_cache
from pathlib import Path

DEFAULT = ["**/junit*.xml", "**/TEST-*.xml", "**/test-results/**/*.xml", "build*/Testing/*/Test.xml", "**/*.tap"]
MAX_FAILURES = 50


@lru_cache(maxsize=256)
def _regex(pattern: str) -> re.Pattern:
    """A glob as a regex over '/'-separated relative paths: ** any number of directories,
    * and ? within one, [..] a character class. A pattern without '/' matches a file name
    anywhere (as .gitignore does)."""
    p = pattern.strip()
    p = p[2:] if p.startswith("./") else p.lstrip("/")
    if "/" not in p.rstrip("/"):
        p = "**/" + p
    out, i = [], 0
    while i < len(p):
        c = p[i]
        if p.startswith("**/", i):
            out.append("(?:[^/]+/)*")
            i += 3
            continue
        if p.startswith("**", i):
            out.append(".*")
            i += 2
            continue
        if c == "*":
            out.append("[^/]*")
        elif c == "?":
            out.append("[^/]")
        elif c == "[":
            j = p.find("]", i + 1)
            if j < 0:
                out.append(re.escape(c))
            else:
                body = p[i + 1:j].replace("\\", "\\\\")
                out.append("[" + ("^" + body[1:] if body.startswith("!") else body) + "]")
                i = j
        else:
            out.append(re.escape(c))
        i += 1
    if p.endswith("/"):
        out.append(".*")     # a directory: everything under it
    return re.compile("".join(out) + "$")


def matches(rel: str, patterns: list[str]) -> bool:
    rel = rel.removeprefix("./")
    return any(_regex(p).match(rel) for p in patterns)


def select(files: list[str], patterns: list[str]) -> list[str]:
    return [f for f in files if matches(f, patterns)]


# ---- parsing --------------------------------------------------------------------------------

WHY_CHARS = 600           # of each failed test's message kept (an agent reads them: not whole tracebacks)


def _why(text: str) -> str:
    """A failure's message, short: its first lines and its last (where the assertion usually is)."""
    t = (text or "").strip()
    if len(t) <= WHY_CHARS:
        return t
    return t[:WHY_CHARS // 3].rstrip() + "\n…\n" + t[-(WHY_CHARS * 2 // 3):].lstrip()


def _junit(root: ET.Element) -> dict:
    out = {"format": "junit", "passed": 0, "failed": 0, "skipped": 0, "failures": [], "why": {}}
    for tc in root.iter("testcase"):
        name = ".".join(x for x in (tc.get("classname"), tc.get("name")) if x)
        bad = tc.find("failure") if tc.find("failure") is not None else tc.find("error")
        if bad is not None:
            out["failed"] += 1
            out["failures"].append(name)
            msg = "\n".join(x for x in (bad.get("message"), bad.text) if x and x.strip())
            if msg:
                out["why"][name] = _why(msg)
        elif tc.find("skipped") is not None:
            out["skipped"] += 1
        else:
            out["passed"] += 1
    return out


def _ctest(root: ET.Element) -> dict:
    out = {"format": "ctest", "passed": 0, "failed": 0, "skipped": 0, "failures": []}
    for t in root.iter("Test"):
        status = t.get("Status")
        if status is None:
            continue          # the <TestList> entries
        name = (t.findtext("Name") or "").strip()
        if status == "passed":
            out["passed"] += 1
        elif status == "notrun":
            out["skipped"] += 1
        else:
            out["failed"] += 1
            out["failures"].append(name)
    return out


TAP_LINE = re.compile(r"^\s*(not ok|ok)\b\s*(\d+)?\s*(?:-\s*)?([^#]*)(#\s*(\w+))?", re.I)


def _tap(text: str) -> dict:
    out = {"format": "tap", "passed": 0, "failed": 0, "skipped": 0, "failures": []}
    for line in text.splitlines():
        m = TAP_LINE.match(line)
        if not m:
            continue
        directive = (m.group(5) or "").upper()
        if directive in ("SKIP", "TODO"):
            out["skipped"] += 1
        elif m.group(1).lower() == "ok":
            out["passed"] += 1
        else:
            out["failed"] += 1
            out["failures"].append(m.group(3).strip() or f"test {m.group(2)}")
    return out


def _gojson(text: str) -> dict | None:
    out = {"format": "go", "passed": 0, "failed": 0, "skipped": 0, "failures": [], "why": {}}
    seen, said = False, {}
    for line in text.splitlines():
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if not isinstance(ev, dict) or not ev.get("Test"):
            continue
        seen = True
        name = f"{ev.get('Package', '')}.{ev['Test']}".lstrip(".")
        action = ev.get("Action")
        if action == "output" and len(said.get(name, "")) < 20000:
            said[name] = said.get(name, "") + str(ev.get("Output") or "")
        if action == "pass":
            out["passed"] += 1
        elif action == "fail":
            out["failed"] += 1
            out["failures"].append(name)
            if said.get(name, "").strip():
                out["why"][name] = _why(said[name])
        elif action == "skip":
            out["skipped"] += 1
    return out if seen else None


def parse(path: Path) -> dict | None:
    """One report's counts and failed tests' names (and what they said: why, where the format
    keeps it); None for an unrecognized format."""
    r = _parse(path)
    if r is not None and not r.get("why"):
        r.pop("why", None)
    return r


def _parse(path: Path) -> dict | None:
    try:
        text = path.read_text(errors="replace")
    except OSError:
        return None
    if path.suffix.lower() == ".xml" or text.lstrip().startswith("<"):
        # A report comes from the guest: no DTD, so no entities to expand (Expat limits them
        # since Python 3.11; JUnit and CTest XML never declare any).
        if re.search(r"<!(DOCTYPE|ENTITY)", text[:65536], re.I):
            return None
        try:
            root = ET.fromstring(text)
        except ET.ParseError:
            return None
        if root.tag in ("testsuites", "testsuite"):
            return _junit(root)
        if root.tag == "Site":
            return _ctest(root)
        return None
    if path.suffix.lower() == ".tap" or re.search(r"^(not )?ok \d", text, re.M):
        return _tap(text)
    if path.suffix.lower() in (".json", ".jsonl"):
        return _gojson(text)
    return None


def summarize(paths: list[Path]) -> dict | None:
    """All reports' counts together: {passed, failed, skipped, formats, failures (first 50)}."""
    total = {"passed": 0, "failed": 0, "skipped": 0, "formats": [], "failures": [], "reports": 0, "why": {}}
    for p in paths:
        r = parse(p)
        if not r:
            continue
        total["reports"] += 1
        for k in ("passed", "failed", "skipped"):
            total[k] += r[k]
        if r["format"] not in total["formats"]:
            total["formats"].append(r["format"])
        total["failures"] += r["failures"]
        total["why"].update(r.get("why") or {})
    if not total["reports"]:
        return None
    total["failures"] = total["failures"][:MAX_FAILURES]
    total["why"] = {k: v for k, v in total["why"].items() if k in total["failures"]}
    if not total["why"]:
        del total["why"]
    return total


def describe(tests: dict | None) -> str:
    """'142 passed, 3 failed, 1 skipped (ctest)'."""
    if not tests:
        return ""
    parts = [f"{tests['passed']} passed"]
    if tests.get("failed"):
        parts.append(f"{tests['failed']} failed")
    if tests.get("skipped"):
        parts.append(f"{tests['skipped']} skipped")
    return ", ".join(parts) + f" ({', '.join(tests.get('formats', []))})"
