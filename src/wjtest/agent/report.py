"""Results in wjtest's standard format, for a project's runner (docs/reports.md): wjtest's
report shows them as its Checks section. In the check bundle next to the runner:

    from report import Results
    r = Results(out, info={"app": "MyApp 1.2"})
    for cid, name in CHECKS.items():
        with r.check(cid, name) as c:          # timed; an exception makes it ERROR, with its trace
            c.expect(ok, "the window opened")  # ✓ or ✗; a ✗ makes it FAIL
            c.note("took 40 ms")               # a plain line
            c.shot("Title bar", image)         # an Image, PNG bytes or a file: saved in shots/, shown with it
    r.write()                                  # results.json
    sys.exit(r.exit_code())

Each check's progress goes to wjtest's UI as it starts (progress.report), when r knows how
many there are (total=, or the count of `plan`). Standard library only.

The file, wjtest-results/1:

    {"format": "wjtest-results/1", "info": {...},
     "results": [{"id", "name", "result": PASS|FAIL|SKIP|ERROR, "seconds", "details": [...],
                  "evidence": [[label, path in the output folder]], "group",
                  "network": {"flows": [...], "lookups": [...], "traced", "packets"}}]}

"network" (optional) is what the VM's network did while that check ran, in a VM wjtest
watches: marks at the check's start and end (net.py), filled in by write().
"""

import contextlib
import json
import os
import re
import shutil
import time
import traceback

FORMAT = "wjtest-results/1"

try:
    from progress import report as _progress
except ImportError:  # outside a bundle
    def _progress(progress=None, status=""):
        return False

try:
    import net as _net
except ImportError:  # outside a bundle
    _net = None


class Skip(Exception):
    """Raised in a check to end it as skipped: raise Skip("off by default")."""


class Check:
    def __init__(self, results, cid, name, group=""):
        self._results = results
        self.id, self.name, self.group = cid, name, group
        self.result = "PASS"
        self.details = []
        self.evidence = []
        self.seconds = 0.0
        self.network = None              # what the VM's network did during it (write() fills it in)
        self.marks = (None, None)

    def note(self, text):
        self.details.append(str(text))

    def expect(self, ok, text):
        self.details.append(("✓ " if ok else "✗ ") + str(text))
        if not ok and self.result == "PASS":
            self.result = "FAIL"
        return bool(ok)

    def fail(self, text):
        return self.expect(False, text)

    def skip(self, why):
        self.result = "SKIP"
        self.details.append(str(why))

    def shot(self, label, image, name=None):
        """Evidence: an image (an agent Image, PNG bytes, or a file's path) saved under shots/."""
        stem = re.sub(r"[^A-Za-z0-9_.-]+", "_", name or f"{self.id}-{label}").strip("_")[:80] or self.id
        rel = f"shots/{stem}.png"
        path = os.path.join(self._results.out, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        if hasattr(image, "save_png"):
            image.save_png(path)
        elif isinstance(image, (bytes, bytearray)):
            with open(path, "wb") as f:
                f.write(image)
        else:
            src = str(image)
            ext = os.path.splitext(src)[1].lower() or ".png"
            rel = f"shots/{stem}{ext}"
            path = os.path.join(self._results.out, rel)
            if os.path.abspath(src) != os.path.abspath(path):
                shutil.copyfile(src, path)
        self.evidence.append([str(label), rel])
        return rel

    def file(self, label, path):
        """Evidence that isn't an image (a log, a dump): linked from the report. A path in the
        output folder, or a file copied into its files/."""
        out = os.path.abspath(self._results.out)
        p = os.path.abspath(path)
        if not p.startswith(out + os.sep):
            dest = os.path.join(out, "files", os.path.basename(p))
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            shutil.copyfile(p, dest)
            p = dest
        rel = os.path.relpath(p, out).replace(os.sep, "/")
        self.evidence.append([str(label), rel])
        return rel

    def as_dict(self):
        d = {"id": self.id, "name": self.name, "result": self.result, "seconds": round(self.seconds, 2),
             "details": self.details, "evidence": self.evidence}
        if self.group:
            d["group"] = self.group
        if self.network is not None:
            d["network"] = self.network
        return d


class Results:
    def __init__(self, out, info=None, total=None, network=True):
        """network: each check's network use, in a VM wjtest watches (marks at its start and
        end; nothing elsewhere)."""
        self.out = out
        self.info = dict(info or {})
        self.total = total
        self.checks = []
        self._watch = None
        self._network = network and _net is not None
        os.makedirs(out, exist_ok=True)

    def _mark(self):
        if not self._network:
            return None
        if self._watch is None:
            self._watch = _net.watch() or False
            if not self._watch:
                self._network = False            # not a watched VM: never asked again
                return None
        return self._watch.mark()

    @contextlib.contextmanager
    def check(self, cid, name, group=""):
        c = Check(self, cid, name, group)
        if self.total:
            n = len(self.checks)
            _progress(100 * n / self.total, f"{cid} ({n + 1}/{self.total}): {name}")
        start = self._mark()
        t0 = time.monotonic()
        try:
            yield c
        except Skip as e:
            c.skip(str(e) or "skipped")
        except Exception:  # noqa: BLE001 - reported as the check's error
            c.result = "ERROR"
            c.note(traceback.format_exc())
        finally:
            c.seconds = time.monotonic() - t0
            c.marks = (start, self._mark() if start else None)
            self.checks.append(c)

    def add(self, check):
        """A check run some other way (the runner's own loop)."""
        self.checks.append(check)

    def counts(self):
        out = {"PASS": 0, "FAIL": 0, "SKIP": 0, "ERROR": 0}
        for c in self.checks:
            out[c.result] = out.get(c.result, 0) + 1
        return out

    def failed(self):
        return [c for c in self.checks if c.result in ("FAIL", "ERROR")]

    def exit_code(self):
        return 1 if self.failed() else 0

    def network_by_check(self):
        """Each check's network use, from its marks: one request for them all."""
        if not self._watch:
            return
        todo = [c for c in self.checks if all(c.marks)]
        got = self._watch.ranges([c.marks for c in todo]) or []
        for c, act in zip(todo, got):
            c.network = _net.compact(act)

    def write(self):
        self.network_by_check()
        path = os.path.join(self.out, "results.json")
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"format": FORMAT, "info": self.info, "results": [c.as_dict() for c in self.checks]},
                      f, indent=2, ensure_ascii=False)
        os.replace(tmp, path)
        n = self.counts()
        _progress(100, f"{n['PASS']}/{len(self.checks)} checks passed" if not self.failed()
                  else f"{len(self.failed())} of {len(self.checks)} checks failed")
        return path
