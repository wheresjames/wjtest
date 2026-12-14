"""--repeat N: the checks run N times on one target (each into repeat-<i>/ of its folder), then
one results.json of them all, so a flaky check reads as one: "passed 4 of 5 runs; failed in run
3", with the failing runs' details and evidence under it.

A check passes only when it passed in every run, and is skipped only when every run skipped
it. A run that left no results (it crashed before writing them) counts as a failure of every
check, under the id "run.py", as a single run without results does (providers/checkrun.py).
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

FORMAT = "wjtest-results/1"


def folder(out: Path, i: int) -> Path:
    return out / f"repeat-{i}"


def _results(path: Path) -> tuple[dict, list[dict]]:
    try:
        r = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}, [{"id": "run.py", "name": "The checks' runner", "result": "ERROR",
                     "details": ["this run wrote no results.json"], "evidence": []}]
    info = r.get("info") if isinstance(r.get("info"), dict) else {}
    return info, [x for x in r.get("results") or [] if isinstance(x, dict) and x.get("id")]


def merge(out: Path, n: int) -> int:
    """out/repeat-1..n/results.json into out/results.json (and the last run's screen as the
    target's). The exit status: 0 when every check passed (or skipped) in every run."""
    runs = [_results(folder(out, i) / "results.json") for i in range(1, n + 1)]
    order: list[str] = []
    for _, results in runs:
        order += [x["id"] for x in results if x["id"] not in order]
    merged = []
    for cid in order:
        per = [next((x for x in results if x["id"] == cid), None) for _, results in runs]
        first = next(x for x in per if x)
        # Missing from a run: it never got to it (the run ended early), except the runner's own
        # entry, which only a run without results has.
        states = [x.get("result", "ERROR") if x else "PASS" if cid == "run.py" else "MISSING" for x in per]
        passed = sum(s == "PASS" for s in states)
        bad = [i for i, s in enumerate(states, 1) if s not in ("PASS", "SKIP")]
        if not bad:
            result = "SKIP" if all(s == "SKIP" for s in states) else "PASS"
            summary = ("skipped in every run" if result == "SKIP" else
                       f"passed in all {n} runs" if passed == n else f"passed in {passed} of {n} runs, skipped in the rest")
        else:
            result = "FAIL" if any(s in ("FAIL", "MISSING") for s in states) else "ERROR"
            skipped = [i for i, s in enumerate(states, 1) if s == "SKIP"]
            which = lambda ix: f"run{'s' if len(ix) > 1 else ''} {', '.join(map(str, ix))}"  # noqa: E731
            summary = (f"failed in all {n} runs" if len(bad) == n else
                       (f"flaky: passed {passed} of {n} runs; " if passed else "") + f"failed in {which(bad)}"
                       + (f"; skipped in {which(skipped)}" if skipped else ""))
        details = [summary]
        evidence = []
        shown = bad or [1]
        for i in shown:
            x = per[i - 1]
            if not x:
                details.append(f"run {i}: it didn't run (the run ended before it)")
                continue
            if bad:
                details.append(f"run {i} ({states[i - 1]}):")
                details += [f"  {d}" for d in x.get("details") or []]
            for e in x.get("evidence") or []:
                if isinstance(e, (list, tuple)) and len(e) == 2:
                    evidence.append([f"run {i}: {e[0]}" if bad else str(e[0]), f"repeat-{i}/{e[1]}"])
        entry = {"id": cid, "name": first.get("name", cid), "result": result,
                 "seconds": round(sum(float(x.get("seconds") or 0) for x in per if x), 2),
                 "details": details, "evidence": evidence}
        if first.get("group"):
            entry["group"] = first["group"]
        merged.append(entry)
    info = dict(next((i for i, _ in runs if i), {}))
    info["repeat"] = str(n)
    out.mkdir(parents=True, exist_ok=True)
    (out / "results.json").write_text(json.dumps({"format": FORMAT, "info": info, "results": merged},
                                                 indent=2, ensure_ascii=False) + "\n")
    shot = folder(out, n) / "shots" / "screen.png"
    if shot.is_file():
        (out / "shots").mkdir(exist_ok=True)
        shutil.copyfile(shot, out / "shots" / "screen.png")
    return 1 if any(x["result"] in ("FAIL", "ERROR") for x in merged) or not merged else 0
