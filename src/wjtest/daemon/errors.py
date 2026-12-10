"""The errors wjtestd has seen, for the UI's Errors page: wjtest's own failures, not a job's or
a run's (those are in Activity, which marks the ones not seen yet): requests it refused or
failed, something it did for a job that went wrong, and errors the UI reports from the browser. Newest
last, the latest MAX kept, in state/errors.json so they outlive a restart; cleared from the UI.

Each has a class: "failed" (the daemon's own failure (5xx or in a job's aftermath), an error
in the page: what the header counts), "refused" (a request someone was told no to, with why: they saw
it already) or "unreachable" (another computer that didn't answer: 502-504 from the relay).
Refused and unreachable ones go after a week; failed ones stay until removed."""

from __future__ import annotations

import json
import secrets
import time
from pathlib import Path

MAX = 300
NOISE_DAYS = 7          # refused and unreachable ones are kept this long


def error_class(kind: str, status: int | None = None) -> str:
    if kind != "request" or status is None:
        return "failed"
    if status in (502, 503, 504):
        return "unreachable"
    return "failed" if status >= 500 else "refused"


class Errors:
    def __init__(self, path: Path, on_change=None, clock=time.time):
        self.path = path
        self.clock = clock
        self.on_change = on_change or (lambda event, entry: None)
        try:
            self.items: list[dict] = json.loads(path.read_text())
        except (OSError, ValueError):
            self.items = []

    def _save(self) -> None:
        try:
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.items[-MAX:], indent=1) + "\n")
            tmp.replace(self.path)
        except OSError:
            pass

    def add(self, kind: str, title: str, message: str, **extra) -> dict:
        """kind: request | job | ui. title: what failed, in a line; message: what it said."""
        entry = {"id": "e-" + secrets.token_hex(4), "time": self.clock(), "kind": kind, "title": title[:300],
                 "message": message[:20000], **{k: v for k, v in extra.items() if v not in (None, "")}}
        entry.setdefault("class", error_class(kind, entry.get("status")))
        self.items.append(entry)
        self._prune()
        del self.items[:-MAX]
        self._save()
        self.on_change("added", entry)
        return entry

    def _prune(self) -> None:
        """Refused and unreachable ones older than NOISE_DAYS go."""
        cut = self.clock() - NOISE_DAYS * 86400
        self.items = [e for e in self.items if e.get("class") == "failed" or e["time"] >= cut]

    def listing(self) -> list[dict]:
        n = len(self.items)
        self._prune()
        if len(self.items) != n:
            self._save()
        return list(reversed(self.items))

    def failed(self) -> int:
        """What the header counts: the failed ones."""
        return sum(1 for e in self.items if e.get("class") == "failed")

    def remove_many(self, ids: set[str]) -> int:
        n = len(self.items)
        self.items = [e for e in self.items if e["id"] not in ids]
        if len(self.items) != n:
            self._save()
            self.on_change("removed", {"ids": sorted(ids)})
        return n - len(self.items)

    def remove(self, eid: str) -> bool:
        n = len(self.items)
        self.items = [e for e in self.items if e["id"] != eid]
        if len(self.items) != n:
            self._save()
            self.on_change("removed", {"id": eid})
        return len(self.items) != n

    def clear(self) -> int:
        n = len(self.items)
        self.items = []
        self._save()
        self.on_change("cleared", {})
        return n
