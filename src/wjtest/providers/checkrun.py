"""Running a guest's checks (its run.py) so that whatever happens, the report says so.

Linux, Windows and macOS guests all run run.py over SSH and copy its out/ back. When run.py
raised before writing results.json, the traceback was only on the console and the report had
nothing in it. Here: the console output is kept as logs/checks.log as it goes, and a run that
left no results.json gets one, with a single ERROR naming how run.py ended and its last lines.
"""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path

LOG = Path("logs") / "checks.log"
TAIL = 25


def run(vm, command: str, out: Path) -> int:
    """vm.ssh(command): its output on the console as before, and kept in out/logs/checks.log.
    The command should send its stderr to stdout (2>&1) for a traceback to be kept."""
    log = out / LOG
    log.parent.mkdir(parents=True, exist_ok=True)
    (out / "results.json").unlink(missing_ok=True)   # an earlier run's: this one brings its own
    r, w = os.pipe()
    with open(log, "wb") as f:
        def pump():
            while chunk := os.read(r, 65536):
                f.write(chunk)
                f.flush()
                view = memoryview(chunk)
                try:
                    while view:              # fd 1: where ssh's output went before (--json moves it)
                        view = view[os.write(1, view):]
                except OSError:
                    pass
        t = threading.Thread(target=pump, name="checks-log", daemon=True)
        t.start()
        try:
            rc = vm.ssh(command, stdout=w).returncode
        finally:
            os.close(w)
            t.join(timeout=30)
            os.close(r)
    return rc


def finish(out: Path, rc: int) -> int:
    """After the results came back: a run with no results.json gets one saying run.py ended
    without results, and how (its exit status, the log's last lines). The exit status to keep:
    rc, never 0 for a run without results."""
    results = out / "results.json"
    if results.is_file():
        return rc
    lines = []
    try:
        lines = (out / LOG).read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        pass
    tail = "\n".join(ln.rstrip() for ln in lines[-TAIL:])
    how = f"exit status {rc}" if rc else "exit status 0"
    details = [f"run.py ended ({how}) without writing results.json: the checks didn't run, or "
               f"it crashed before reporting them. Its output is in {LOG.as_posix()}."]
    if tail:
        details.append(tail)
    out.mkdir(parents=True, exist_ok=True)
    results.write_text(json.dumps({"format": "wjtest-results/1", "info": {},
                                   "results": [{"id": "run.py", "name": "The checks' runner", "result": "ERROR",
                                                "seconds": 0, "details": details,
                                                "evidence": [["checks.log", LOG.as_posix()]]}]},
                                  indent=2) + "\n")
    return rc or 1
