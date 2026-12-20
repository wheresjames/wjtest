"""Runs: what `wjtest run` did, recorded by the daemon of the CLI that ran it.

The CLI runs the command (on this host, in a container, in a VM); the daemon only keeps the
record and the console log, so the UI shows runs next to jobs and a run is still there after
its terminal closed. Artifacts, test reports and the source stay with the client.

The CLI creates the record (POST /runs), sends its output in chunks (POST /runs/<id>/log) and
its changes (PATCH /runs/<id>) as it goes; each answer says whether someone asked it to stop.
A run that stops reporting for LOST_S without a result is "lost" (its terminal closed, the
machine slept); a report after that brings it back.
"""

from __future__ import annotations

import asyncio
import contextlib
import re
import secrets
import time
from collections.abc import Callable
from pathlib import Path

from .. import util
from .leases import CLIENT
from .store import Store

ACTIVE = ("queued", "running")
ENDED = ("done", "failed", "cancelled", "lost")
LOST_S = 90
LOG_CAP = 20 * 1024 ** 2          # past this, the first LOG_HEAD and the latest bytes are kept
LOG_HEAD = 2 * 1024 ** 2
KEEP_RUNS = 1000                   # retention: the newest KEEP_RUNS, or the last KEEP_DAYS
KEEP_DAYS = 90
MARK = b"\n\n[wjtestd: the log was longer; its middle is left out here (the run's directory has all of it)]\n\n"
ID = re.compile(r"^r-[0-9a-f]{6,16}$")

# What the CLI may set after creating a run (the rest is the daemon's).
FIELDS = {"state", "rc", "phase", "status", "progress", "phases", "tests", "failures", "artifacts", "started",
          "ended", "kept", "target", "dir", "source", "note"}
CREATE = FIELDS | {"id", "set", "name", "argv", "env", "secrets", "label", "options", "job"}


class Runs:
    def __init__(self, store: Store, logs: Path, on_event: Callable[[str, dict], None], clock=time.time):
        self.store = store
        self.logs = logs
        self.logs.mkdir(parents=True, exist_ok=True)
        self.on_event = on_event
        self.clock = clock
        self.listeners: dict[str, list[asyncio.Queue]] = {}
        self.stop: set[str] = set()
        self.seen: dict[str, float] = {}

    def log_path(self, rid: str) -> Path:
        return self.logs / f"{rid}.log"

    def get(self, rid: str) -> dict | None:
        return self.store.run(rid)

    def list(self, limit: int = 50, run_set: str | None = None, project: str | None = None,
             before: float | None = None) -> list[dict]:
        out = self.store.runs(max(limit, 1000) if run_set or project else limit, before)
        if run_set:
            out = [r for r in out if r.get("set") == run_set]
        if project:
            out = [r for r in out if (r.get("project") or "").split(" (")[0] == project]
        return out[:limit]

    def _save(self, run: dict, event: str) -> None:
        self.store.save_run(run)
        self.on_event("run", {"event": event, **{k: run.get(k) for k in (
            "id", "set", "name", "state", "rc", "status", "progress", "tests", "user", "origin", "project")},
            "target": (run.get("target") or {}).get("name")})

    def create(self, body: dict, user: str) -> dict:
        now = self.clock()
        rid = str(body.get("id") or "")
        if not ID.match(rid):
            rid = "r-" + secrets.token_hex(3)
        if self.store.run(rid):
            raise ValueError(f"run {rid} exists already")
        client = CLIENT.get()
        run = {k: v for k, v in body.items() if k in CREATE}
        run.update(id=rid, user=user, created=now, state=body.get("state") if body.get("state") in ACTIVE else "queued",
                   origin=client.get("origin") or "cli", project=body.get("project") or client.get("project") or "",
                   command=client.get("command") or "", log_bytes=0)
        if client.get("agent"):
            run["agent"] = client["agent"]
        run.setdefault("started", None)
        run.setdefault("ended", None)
        run.setdefault("rc", None)
        self.log_path(rid).write_bytes(b"")
        self.seen[rid] = now
        self._save(run, "created")
        self.prune()
        return run

    def _alive(self, run: dict) -> None:
        """A report arrived: the run is not lost (any more)."""
        self.seen[run["id"]] = self.clock()
        if run["state"] == "lost":
            run.update(state="running", ended=None)

    def append(self, rid: str, data: bytes) -> bool:
        """Output from the CLI; returns whether it should stop."""
        run = self.store.run(rid)
        if not run:
            raise KeyError(rid)
        was = run["state"]
        self._alive(run)
        if data:
            p = self.log_path(rid)
            with open(p, "ab") as f:
                f.write(data)
            size = p.stat().st_size
            if size > LOG_CAP:
                size = self._trim(p)
            run["log_bytes"] = size
            for q in self.listeners.get(rid, []):
                q.put_nowait(data)
        if data or was != run["state"]:
            self.store.save_run(run)
        if was != run["state"]:
            self._save(run, "state")
        return rid in self.stop

    def _trim(self, p: Path) -> int:
        """The first LOG_HEAD bytes, a marker, and the newest bytes, within LOG_CAP."""
        # Room for 2 MB more before the next trim, so it doesn't rewrite on every chunk.
        tail = LOG_CAP - LOG_HEAD - len(MARK) - 2 * 1024 ** 2
        size = p.stat().st_size
        with open(p, "rb") as f:
            head = f.read(LOG_HEAD)
            start = LOG_HEAD + (len(MARK) if f.read(len(MARK)) == MARK else 0)   # trimmed before
            f.seek(max(start, size - tail))
            rest = f.read()
        tmp = p.with_suffix(".tmp")
        tmp.write_bytes(head + MARK + rest)
        tmp.replace(p)
        return p.stat().st_size

    def update(self, rid: str, fields: dict, *, alive: bool = True) -> bool:
        """Changes from the CLI (alive: a sign of life too), or the daemon's own (kept: None)."""
        run = self.store.run(rid)
        if not run:
            raise KeyError(rid)
        was = run["state"]
        if alive:
            self._alive(run)
        run.update({k: v for k, v in fields.items() if k in FIELDS})
        kept = fields.get("kept") or {}
        if kept.get("device") and kept.get("ref"):
            # A device is one run's: the newest that tried on it (Rebuild & reinstall's runs).
            for other in self.store.runs(300):
                if other["id"] != rid and (other.get("kept") or {}).get("ref") == kept["ref"]:
                    other["kept"] = None
                    self._save(other, "update")
        if run["state"] not in ACTIVE + ENDED:
            run["state"] = was
        if run["state"] == "running" and not run.get("started"):
            run["started"] = self.clock()
        ended = run["state"] in ENDED
        if ended and not run.get("ended"):
            run["ended"] = self.clock()
        self._save(run, "ended" if ended and was not in ENDED else "update")
        if ended:
            self.stop.discard(rid)
            self.seen.pop(rid, None)
            for q in self.listeners.pop(rid, []):
                q.put_nowait(None)
        return rid in self.stop

    def request_stop(self, rid: str) -> bool:
        run = self.store.run(rid)
        if not run or run["state"] not in ACTIVE + ("lost",):
            return False
        self.stop.add(rid)
        self.on_event("run", {"event": "stopping", "id": rid})
        return True

    def delete(self, rid: str) -> None:
        self.store.delete_run(rid)
        with contextlib.suppress(OSError):
            self.log_path(rid).unlink()
        self.on_event("run", {"event": "deleted", "id": rid})

    def tick(self) -> None:
        """Runs that stopped reporting are lost; old ones go (retention)."""
        now = self.clock()
        for run in self.store.runs(200):
            if run["state"] in ACTIVE:
                last = self.seen.setdefault(run["id"], now)   # after a restart: from now
                if now - last > LOST_S:
                    run.update(state="lost", ended=now)
                    self._save(run, "lost")
                    for q in self.listeners.pop(run["id"], []):
                        q.put_nowait(None)

    def prune(self) -> None:
        from .nodesettings import number          # [node] keep_runs, keep_runs_days
        keep, days = int(number("node.keep_runs", KEEP_RUNS)), number("node.keep_runs_days", KEEP_DAYS)
        for rid in self.store.old_runs(keep, self.clock() - days * 86400):
            self.store.delete_run(rid)
            with contextlib.suppress(OSError):
                self.log_path(rid).unlink()

    async def follow(self, rid: str):
        """The log so far, then live until the run ends."""
        q: asyncio.Queue = asyncio.Queue()
        run = self.get(rid)
        live = run and run["state"] in ACTIVE
        if live:
            self.listeners.setdefault(rid, []).append(q)
        p = self.log_path(rid)
        # Up to its size now (no await since registering): what comes after it is in the queue.
        size = util.file_size(p)
        data = await asyncio.get_running_loop().run_in_executor(None, util.read_part, p, 0, size)
        if data:
            yield data
        if not live:
            return
        try:
            while True:
                chunk = await q.get()
                if chunk is None:
                    return
                yield chunk
        finally:
            with contextlib.suppress(ValueError, KeyError):
                self.listeners[rid].remove(q)
