"""Holds: a CLI's claim on an instance while it tests. Daemon has
Holds' methods."""

from __future__ import annotations

import asyncio
import contextlib
import json
import secrets
import time
from dataclasses import asdict

from aiohttp import WSMsgType, web

from .. import util

from .common import TOUCH_S, Hold
from .leases import ACTIVE, QUEUED, Lease

# How long a run's lease outlives its hold: time for the run to release it (or keep it) itself.
UNHELD_S = 30


class Holds:
    """Daemon's methods for holds (self: the Daemon)."""

    # ---- holds -----------------------------------------------------------------------------
    async def hold(self, ws: web.WebSocketResponse, key: str, ref: str, label: str,
                   lease: Lease | None = None, user: str | None = None, run: str = "") -> None:
        """Holds `key` for as long as the client's WebSocket stays open."""
        lock = self.jobs.locks.setdefault(key, asyncio.Lock())
        if lease is not None and lease.state == QUEUED:
            await ws.send_json({"waiting": f"queued for {lease.target} (position {self.leases.position(lease)})"})
            if not await self._wait_granted(lease):
                await ws.send_json({"error": f"lease ended: {lease.reason}"})
                return
        if lock.locked():
            other = self.holds.get(key)
            await ws.send_json({"waiting": f"{ref} is busy" + (f": {other.label} by {other.user}" if other else
                                                                " with a job")})
        acquire = asyncio.ensure_future(lock.acquire())
        closed = asyncio.ensure_future(ws.receive())
        done, _ = await asyncio.wait({acquire, closed}, return_when=asyncio.FIRST_COMPLETED)
        if closed in done:  # the client gave up while waiting
            acquire.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await acquire
            if acquire.done() and not acquire.cancelled():
                lock.release()
            return
        h = Hold(id="h-" + secrets.token_hex(3), key=key, ref=ref, label=label, user=user or self.user,
                 since=time.time(), run=run)
        self.holds[key] = h
        self.hold_sockets[key] = ws                  # to ask its holder to stop (a build's Cancel)
        self._emit("hold", {"event": "held", "hold": asdict(h)})
        try:
            await ws.send_json({"held": True, "id": h.id})
            while True:
                try:
                    msg = await asyncio.wait_for(asyncio.shield(closed), TOUCH_S)
                except TimeoutError:
                    lease_now = self.leases.by_ref(ref) if lease is None else lease
                    if lease_now and lease_now.state == ACTIVE:
                        self.leases.touch(lease_now)  # holding is activity
                    continue
                if msg.type in (WSMsgType.CLOSE, WSMsgType.CLOSED, WSMsgType.ERROR, WSMsgType.CLOSING):
                    break
                if msg.type == WSMsgType.TEXT:
                    # The holder's progress: {"progress": 0-100 | null, "status": "..."}.
                    with contextlib.suppress(ValueError, TypeError, AttributeError):
                        m = json.loads(msg.data)
                        if "progress" in m or "status" in m:
                            self.set_progress(ref, m.get("progress"), m.get("status"), by=f"{h.user} ({h.label})",
                                              hold=h.id)
                closed = asyncio.ensure_future(ws.receive())
        finally:
            self.holds.pop(key, None)
            if self.hold_sockets.get(key) is ws:
                self.hold_sockets.pop(key, None)
            self.clear_progress(ref, hold=h.id)
            lock.release()
            self._emit("hold", {"event": "released", "hold": asdict(h)})
            lease_now = self.leases.by_ref(ref) if lease is None else lease
            if lease_now and lease_now.state == ACTIVE and lease is None:
                self.leases.touch(lease_now)
            if lease_now and lease_now.state == ACTIVE and lease_now.info.get("ends_with_hold"):
                util.background(self._end_unheld(lease_now, key))

    async def _end_unheld(self, lease: Lease, key: str) -> None:
        """A lease taken by a run (wjtest run, test) whose hold ended: released unless the run
        released it itself (it does once its hold ends), held it again, or kept it (unbind) in
        the meantime. So a killed run's VM is released soon, not after its idle time."""
        await asyncio.sleep(UNHELD_S)
        if lease.state == ACTIVE and lease.info.get("ends_with_hold") and key not in self.holds:
            self._lease_events(self.leases.release(lease, "its run ended without releasing it"))
