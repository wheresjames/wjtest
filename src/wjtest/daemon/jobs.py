"""Jobs: wjtest commands the daemon runs for its clients, one process each.

A job runs `python -m wjtest --local <argv>` in its own process. The daemon adds what the
command alone can't: locks so two jobs never work on the same
instance at once, waiting for a lease, a log per job, and live output for every client
watching (CLI, UI, tray), and pools: at most so many jobs of a kind at once (image builds),
the rest queued in the order they came.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import secrets
import sys
import time
from collections.abc import Awaitable, Callable
from pathlib import Path

from ..host import hostos
from .. import util
from .leases import CLIENT
from .store import Store

READ_PIECE = 64 * 1024        # a job's output, read this much at a time at most
LOG_BUFFER = 256 * 1024       # and written through a buffer this size,
FLUSH_S = 0.25                # flushed this often (and when a watcher joins, and at the end)
FOLLOW_QUEUE = 1024           # pieces a watcher may fall behind (~64 MiB) before it's let go

RUNNING, QUEUED, DONE, FAILED, CANCELLED = "running", "queued", "done", "failed", "cancelled"


def default_command(argv: list[str]) -> list[str]:
    return [sys.executable, "-m", "wjtest", "--local", *argv]


class Jobs:
    def __init__(self, store: Store, logs: Path, on_event: Callable[[str, dict], None],
                 command: Callable[[list[str]], list[str]] = default_command, pools: dict[str, int] | None = None):
        self.store = store
        self.logs = logs
        self.logs.mkdir(parents=True, exist_ok=True)
        self.on_event = on_event
        self.command = command
        self.locks: dict[str, asyncio.Lock] = {}
        self.procs: dict[str, asyncio.subprocess.Process] = {}
        self.listeners: dict[str, list[asyncio.Queue]] = {}
        self.open_logs: dict[str, object] = {}    # running jobs' log files (follow() flushes them)
        self.cancelled: set[str] = set()
        self.tasks: dict[str, asyncio.Task] = {}
        # A pool's size, the jobs in it, and the ones waiting for a place (first come first).
        self.pools = {k: max(1, int(v)) for k, v in (pools or {}).items()}
        self.in_pool: dict[str, set[str]] = {k: set() for k in self.pools}
        self.waiting: dict[str, list[tuple[dict, asyncio.Future]]] = {k: [] for k in self.pools}

    def _tell(self, jid: str, q: asyncio.Queue, chunk: bytes) -> None:
        """A piece of output for a watcher; one that has fallen far behind is told so and let
        go, instead of its queue growing without end."""
        try:
            q.put_nowait(chunk)
        except asyncio.QueueFull:
            with contextlib.suppress(ValueError, KeyError):
                self.listeners[jid].remove(q)
            self._let_go(q)

    @staticmethod
    def _let_go(q: asyncio.Queue) -> None:
        while not q.empty():
            q.get_nowait()
        q.put_nowait(b"\n[wjtestd: the output came faster than this was read; open the log again for the rest]\n")
        q.put_nowait(None)

    def log_path(self, jid: str) -> Path:
        return self.logs / f"{jid}.log"

    def get(self, jid: str) -> dict | None:
        return self.store.job(jid)

    def _save(self, job: dict) -> None:
        self.store.save_job(job)
        self.on_event("job", {k: job.get(k) for k in ("id", "title", "state", "rc", "user", "refs", "origin",
                                                       "project", "command", "sequence", "note")})

    def submit(self, argv: list[str], *, cwd: str, env: dict[str, str], title: str, user: str,
               locks: list[str] = (), refs: list[str] = (), wait_for: Awaitable | None = None,
               after: Callable[[dict], Awaitable | None] | None = None, client: dict | None = None,
               local: bool = True, pool: str | None = None, waiting: str = "", extra: dict | None = None) -> dict:
        """A job, queued. wait_for: what it waits for first (said as `waiting`): False, or a
        string saying why, and it never starts (cancelled). extra: more of the job's record (a
        sequence's: {id, name, n, of, title})."""
        jid = "j-" + secrets.token_hex(4)
        client = client or CLIENT.get()
        job = {"id": jid, "argv": list(argv), "cwd": cwd, "title": title, "user": user, **({"waiting": waiting} if waiting else {}),
               "origin": client.get("origin") or "daemon", "project": client.get("project") or "",
               "command": client.get("command") or "",
               **({"agent": client["agent"]} if client.get("agent") else {}),
               # Not --local: a run started by the daemon records itself
               # with it and leases through it, as a terminal's does.
               "local": local,
               "refs": list(refs), "locks": sorted(set(locks)), "pool": pool if pool in self.pools else None,
               "state": QUEUED, "rc": None,
               "created": time.time(), "started": None, "ended": None, "note": "", **(extra or {})}
        self.log_path(jid).write_bytes(b"")
        self._save(job)
        self.tasks[jid] = asyncio.ensure_future(self._run(job, env, wait_for, after))
        return job

    async def _run(self, job: dict, env: dict[str, str], wait_for, after) -> None:
        jid = job["id"]
        acquired: list[asyncio.Lock] = []
        pooled = False
        try:
            if wait_for is not None:
                job["note"] = job.get("waiting") or "waiting for a lease"
                self._save(job)
                ok = await wait_for
                if ok is False or isinstance(ok, str):
                    job["note"] = ok or ""
                    raise asyncio.CancelledError
            for key in job["locks"]:
                lock = self.locks.setdefault(key, asyncio.Lock())
                if lock.locked():
                    job["note"] = f"waiting for {key}"
                    self._save(job)
                await lock.acquire()
                acquired.append(lock)
            # After its locks: one waiting behind another build of the same image doesn't keep
            # a place in the pool from the rest.
            if job.get("pool"):
                await self._enter(job)
                pooled = True
            if jid in self.cancelled:
                raise asyncio.CancelledError
            job.update(state=RUNNING, started=time.time(), note="")
            self._save(job)
            proc = await asyncio.create_subprocess_exec(
                *self._command(job), cwd=job["cwd"], env={**os.environ, **env, "WJTEST_JOB": jid,
                     # A command that asks wjtestd itself (a run) asks as the agent it's for.
                     **({"WJTEST_AGENT": job["agent"]} if job.get("agent") else {})},
                stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
                **hostos.detached())
            self.procs[jid] = proc
            if jid in self.cancelled:
                # Cancelled while it was being started: cancel() found no process to stop.
                self._interrupt(jid, proc)
            # Written as it comes, put on disk a few times a second (a chatty build makes many
            # small pieces); a watcher joining flushes it first (follow()).
            with open(self.log_path(jid), "ab", buffering=LOG_BUFFER) as log:
                self.open_logs[jid] = log
                due = [False]                    # a flush is scheduled

                def flush() -> None:
                    due[0] = False
                    with contextlib.suppress(ValueError, OSError):     # closed: the job ended
                        log.flush()
                try:
                    while True:
                        chunk = await proc.stdout.read(READ_PIECE)
                        if not chunk:
                            break
                        log.write(chunk)
                        if not due[0]:               # on disk soon, even if nothing more comes
                            due[0] = True
                            asyncio.get_running_loop().call_later(FLUSH_S, flush)
                        for q in list(self.listeners.get(jid, [])):
                            self._tell(jid, q, chunk)
                finally:
                    self.open_logs.pop(jid, None)
            rc = await proc.wait()
            job.update(rc=rc, state=CANCELLED if jid in self.cancelled else (DONE if rc == 0 else FAILED))
        except asyncio.CancelledError:
            job.update(state=CANCELLED, rc=130)
            if job.get("waiting") and job.get("note") == job["waiting"]:
                job["note"] = "stopped before it started"
        except Exception as e:  # noqa: BLE001 - reported to the job's watchers
            msg = f"\nwjtestd: {type(e).__name__}: {e}\n".encode()
            with open(self.log_path(jid), "ab") as log:
                log.write(msg)
            for q in list(self.listeners.get(jid, [])):
                self._tell(jid, q, msg)
            job.update(state=FAILED, rc=1)
        finally:
            if pooled:
                self._leave(job)
            for lock in reversed(acquired):
                lock.release()
            self.procs.pop(jid, None)
            self.cancelled.discard(jid)
            job["ended"] = time.time()
            self._save(job)
            for q in self.listeners.pop(jid, []):
                if q.full():
                    self._let_go(q)
                else:
                    q.put_nowait(None)
            self.tasks.pop(jid, None)
            if after:
                with contextlib.suppress(Exception):
                    r = after(job)
                    if asyncio.iscoroutine(r):
                        await r

    async def _enter(self, job: dict) -> None:
        pool = job["pool"]
        if len(self.in_pool[pool]) < self.pools[pool] and not self.waiting[pool]:
            self.in_pool[pool].add(job["id"])
            return
        fut = asyncio.get_running_loop().create_future()
        self.waiting[pool].append((job, fut))
        self._waiting_notes(pool)
        try:
            await fut
        except asyncio.CancelledError:
            if fut.done() and not fut.cancelled():
                self._leave(job)         # given its place just as it was cancelled
            else:
                self.waiting[pool] = [(j, f) for j, f in self.waiting[pool] if f is not fut]
                self._waiting_notes(pool)
            raise

    def _leave(self, job: dict) -> None:
        pool = job["pool"]
        self.in_pool[pool].discard(job["id"])
        moved = False
        while self.waiting[pool] and len(self.in_pool[pool]) < self.pools[pool]:
            nxt, fut = self.waiting[pool].pop(0)
            if not fut.done():
                self.in_pool[pool].add(nxt["id"])
                fut.set_result(None)
                moved = True
        if moved:
            self._waiting_notes(pool)

    def _waiting_notes(self, pool: str) -> None:
        n = self.pools[pool]
        for i, (j, _) in enumerate(self.waiting[pool]):
            ahead = f"{i} more before it" if i else "next"
            note = f"waiting: {n} {pool}{'s' if n != 1 else ''} at a time ({ahead})"
            if j.get("note") != note:        # only those whose place changed: a long queue isn't all saved again
                j["note"] = note
                self._save(j)

    def _command(self, job: dict) -> list[str]:
        cmd = self.command(job["argv"])
        if job.get("local", True) is False and "--local" in cmd:
            cmd.remove("--local")
        return cmd

    def cancel(self, jid: str) -> bool:
        job = self.get(jid)
        if not job or job["state"] not in (QUEUED, RUNNING):
            return False
        self.cancelled.add(jid)
        proc = self.procs.get(jid)
        if proc and proc.returncode is None:
            self._interrupt(jid, proc)
        elif job["state"] == QUEUED:
            # Still waiting (a lease, a lock, the pool): nothing started, the task can just end.
            # A running one without its process yet is being started: _run stops it once it
            # has it (cancelling the task then could leave the new process running).
            task = self.tasks.get(jid)
            if task:
                task.cancel()
        return True

    def _interrupt(self, jid: str, proc) -> None:
        """The job's whole process group: Ctrl+C first (test --watch stops its containers)."""
        hostos.signal_group(proc.pid, "int")
        asyncio.get_running_loop().call_later(10, self._kill, jid)

    def _kill(self, jid: str) -> None:
        """A cancelled job that Ctrl+C didn't end: asked to end, then (10 s later) made to."""
        proc = self.procs.get(jid)
        if proc and proc.returncode is None:
            hostos.signal_group(proc.pid, "term")
        if proc:
            asyncio.get_running_loop().call_later(10, self._kill_hard, jid)

    def _kill_hard(self, jid: str) -> None:
        # Its leader may be gone while something it started holds its output open: the job only
        # ends with that, so the group is killed either way.
        proc = self.procs.get(jid)
        if proc:
            hostos.signal_group(proc.pid, "kill")

    async def shutdown(self, grace_s: float = 10) -> None:
        """wjtestd is stopping: its jobs end with it, as with Cancel (Ctrl+C, then made to after
        grace_s), never left running without anyone reading their output. The VMs and containers
        they started are processes of their own and carry on."""
        if not self.tasks:
            return
        for jid in list(self.tasks):
            self.cancelled.add(jid)
            proc = self.procs.get(jid)
            if proc and proc.returncode is None:
                hostos.signal_group(proc.pid, "int")
            elif (task := self.tasks.get(jid)) is not None:
                task.cancel()                       # still waiting: for a lease, a lock, its pool
        for how, wait in (("term", grace_s), ("kill", grace_s / 2), (None, grace_s / 2)):
            tasks = [t for t in self.tasks.values() if not t.done()]
            if not tasks:
                return
            await asyncio.wait(tasks, timeout=wait)
            if how:
                for proc in list(self.procs.values()):
                    if proc.returncode is None:
                        hostos.signal_group(proc.pid, how)

    async def follow(self, jid: str):
        """The job's output so far, then live until it ends."""
        q: asyncio.Queue = asyncio.Queue(maxsize=FOLLOW_QUEUE)
        job = self.get(jid)
        live = job and job["state"] in (QUEUED, RUNNING)
        # No await between registering and taking the log's size, and _run writes a chunk to
        # the log and to the queues in one step: what's in the log up to that size comes from
        # the file (read off the event loop), everything after it from the queue.
        if live:
            self.listeners.setdefault(jid, []).append(q)
            if (log := self.open_logs.get(jid)) is not None:
                log.flush()                  # all written so far in the file; what follows, queued
        size = util.file_size(self.log_path(jid))
        data = await asyncio.get_running_loop().run_in_executor(None, util.read_part, self.log_path(jid), 0, size)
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
            # A watcher that left (a page closed): its queue goes, not filled until the job ends.
            with contextlib.suppress(ValueError, KeyError):
                self.listeners[jid].remove(q)
