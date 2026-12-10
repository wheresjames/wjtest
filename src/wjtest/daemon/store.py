"""The daemon's state in SQLite (state/wjtestd.sqlite): leases, jobs, runs, events, settings."""

from __future__ import annotations

import json
import sqlite3
import threading
from dataclasses import fields
from pathlib import Path

from .leases import Lease

LEASE_FIELDS = {f.name for f in fields(Lease)}


class Store:
    def __init__(self, path: Path | str):
        self.db = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self.lock = threading.Lock()
        with self.lock:
            self.db.execute("pragma journal_mode=wal")
            self.db.executescript("""
                create table if not exists leases (id text primary key, state text, data text);
                create table if not exists jobs (id text primary key, created real, data text);
                create table if not exists runs (id text primary key, created real, data text);
                create table if not exists events (seq integer primary key autoincrement, at real, data text);
                create table if not exists kv (k text primary key, v text);
                create index if not exists jobs_created on jobs (created);
                create index if not exists runs_created on runs (created);
            """)
            # Jobs' state in a column of its own (active_jobs: every queued or running one, not
            # those of the newest so many); a store from before it gets it filled in once.
            cols = {r[1] for r in self.db.execute("pragma table_info(jobs)")}
            if "state" not in cols:
                self.db.execute("alter table jobs add column state text")
                rows = self.db.execute("select id, data from jobs").fetchall()
                for jid, data in rows:
                    try:
                        state = json.loads(data).get("state")
                    except ValueError:
                        state = None
                    self.db.execute("update jobs set state = ? where id = ?", (state, jid))
            self.db.execute("create index if not exists jobs_state on jobs (state)")

    # ---- leases --------------------------------------------------------------------------
    def save_lease(self, lease: Lease) -> None:
        with self.lock:
            self.db.execute("insert or replace into leases values (?, ?, ?)",
                            (lease.id, lease.state, json.dumps(lease.to_dict())))

    def leases(self, include_released: bool = False, limit: int = 200) -> list[Lease]:
        q = "select data from leases" + ("" if include_released else " where state != 'released'")
        with self.lock:
            rows = self.db.execute(q + " order by rowid desc limit ?", (limit,)).fetchall()
        out = []
        for (data,) in rows:
            d = json.loads(data)
            out.append(Lease(**{k: v for k, v in d.items() if k in LEASE_FIELDS}))
        return list(reversed(out))

    def prune_leases(self, keep: int, before: float) -> int:
        """Released leases past the newest `keep` released and released before `before` go
        (retention keeps either); the number gone."""
        with self.lock:
            rows = self.db.execute("select id, data from leases where state = 'released' order by rowid desc").fetchall()
        gone = []
        for i, (lid, data) in enumerate(rows):
            if i < keep:
                continue
            try:
                released = json.loads(data).get("released") or 0
            except ValueError:
                released = 0
            if released < before:
                gone.append(lid)
        with self.lock:
            self.db.executemany("delete from leases where id = ?", [(x,) for x in gone])
        return len(gone)

    # ---- jobs ----------------------------------------------------------------------------
    def save_job(self, job: dict) -> None:
        with self.lock:
            self.db.execute("insert or replace into jobs (id, created, data, state) values (?, ?, ?, ?)",
                            (job["id"], job["created"], json.dumps(job), job.get("state")))

    def active_jobs(self) -> list[dict]:
        """Every queued or running job, newest first (however many others came since)."""
        with self.lock:
            rows = self.db.execute("select data from jobs where state in ('queued', 'running') "
                                   "order by created desc").fetchall()
        return [json.loads(r[0]) for r in rows]

    def jobs(self, limit: int = 50, before: float | None = None) -> list[dict]:
        """The newest `limit`, or with `before` the newest made before that time (older pages)."""
        with self.lock:
            if before is None:
                rows = self.db.execute("select data from jobs order by created desc limit ?", (limit,)).fetchall()
            else:
                rows = self.db.execute("select data from jobs where created < ? order by created desc limit ?",
                                       (before, limit)).fetchall()
        return [json.loads(r[0]) for r in rows]

    def old_jobs(self, keep: int, before: float) -> list[str]:
        """Ended jobs past the newest `keep` and made before `before`: retention keeps either."""
        with self.lock:
            rows = self.db.execute("select id from jobs where created < ? and coalesce(state, '') not in "
                                   "('queued', 'running') and id not in "
                                   "(select id from jobs order by created desc limit ?)", (before, keep)).fetchall()
        return [r[0] for r in rows]

    def delete_jobs(self, ids: list[str]) -> None:
        with self.lock:
            self.db.executemany("delete from jobs where id = ?", [(x,) for x in ids])

    def job(self, jid: str) -> dict | None:
        with self.lock:
            row = self.db.execute("select data from jobs where id = ?", (jid,)).fetchone()
        return json.loads(row[0]) if row else None

    # ---- runs ------------------------------------------------------------
    def save_run(self, run: dict) -> None:
        with self.lock:
            self.db.execute("insert or replace into runs values (?, ?, ?)", (run["id"], run["created"], json.dumps(run)))

    def runs(self, limit: int = 50, before: float | None = None) -> list[dict]:
        """The newest `limit`, or with `before` the newest made before that time (older pages)."""
        with self.lock:
            if before is None:
                rows = self.db.execute("select data from runs order by created desc limit ?", (limit,)).fetchall()
            else:
                rows = self.db.execute("select data from runs where created < ? order by created desc limit ?",
                                       (before, limit)).fetchall()
        return [json.loads(r[0]) for r in rows]

    def run(self, rid: str) -> dict | None:
        with self.lock:
            row = self.db.execute("select data from runs where id = ?", (rid,)).fetchone()
        return json.loads(row[0]) if row else None

    def delete_run(self, rid: str) -> None:
        with self.lock:
            self.db.execute("delete from runs where id = ?", (rid,))

    def old_runs(self, keep: int, before: float) -> list[str]:
        """Runs past the newest `keep` and older than `before`: retention keeps either."""
        with self.lock:
            rows = self.db.execute("select id from runs where created < ? and id not in "
                                   "(select id from runs order by created desc limit ?)", (before, keep)).fetchall()
        return [r[0] for r in rows]

    # ---- events --------------------------------------------------------------------------
    def add_event(self, at: float, data: dict) -> int:
        with self.lock:
            cur = self.db.execute("insert into events (at, data) values (?, ?)", (at, json.dumps(data)))
            self.db.execute("delete from events where seq < ?", (cur.lastrowid - 2000,))
            return cur.lastrowid

    def events_since(self, seq: int, limit: int = 500) -> list[dict]:
        with self.lock:
            rows = self.db.execute("select seq, at, data from events where seq > ? order by seq limit ?",
                                   (seq, limit)).fetchall()
        return [{"seq": s, "at": a, **json.loads(d)} for s, a, d in rows]

    def last_event(self) -> int:
        with self.lock:
            row = self.db.execute("select max(seq) from events").fetchone()
        return row[0] or 0

    # ---- key/value: the desktop session's environment ---------------------------------------
    def get(self, k: str, default=None):
        with self.lock:
            row = self.db.execute("select v from kv where k = ?", (k,)).fetchone()
        return json.loads(row[0]) if row else default

    def put(self, k: str, v) -> None:
        with self.lock:
            self.db.execute("insert or replace into kv values (?, ?)", (k, json.dumps(v)))
