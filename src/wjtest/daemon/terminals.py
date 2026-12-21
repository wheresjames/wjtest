"""Terminals that outlive the page showing them (a VM's or container's page: its Terminal tabs).

- wjtestd keeps the shell (ptys.run_pty, this module's Session in place of a WebSocket); pages
  attach to it and leave it. One that attaches gets its recent output, then what comes.
- A pinned one is listed to whoever may open a terminal there, and stays without a page. One that
  isn't is known to the page that opened it (by its id) and ends GRACE_S after the last page left.
- A shell has one size and one keyboard: those of the active view, the one last typed in or
  clicked. What the others send is dropped (each xterm.js answers a program's questions).
- It ends with its shell, by its tab's x, when whoever opened it may no longer use the VM's
  terminal (its lease changed hands), and with wjtestd. It doesn't count as use of a lease.

A page's text frames: {resize: [cols, rows]}, {active}, {pin: bool}, {end}. Those to it: {session:
{id, n, pinned, cwd, size}}, then the recent output, {live}; {size, active}, {pinned}, {gone},
{ended, by}.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import re
import secrets
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING

from aiohttp import WSMessage, WSMsgType, web

from ..util import background

if TYPE_CHECKING:
    from .common import Caller
    from .server import Daemon

GRACE_S = 60
KEPT = 1 << 20                         # bytes of its recent output
MOST = 16                              # terminals of one VM or container
BEHIND = 2 << 20                       # bytes a page may be behind before the shell waits for it
SLOW_S = 10                            # and how long it waits: the page is let go then
MODES = re.compile(rb"\x1b\[\?([\d;]+)([hl])")
ALT = (47, 1047, 1049)                 # the full-screen programs' own screen


def modes_in(data: bytes, on: dict[int, bool]) -> None:
    """The terminal modes `data` turns on and off, into `on`."""
    for m in MODES.finditer(data):
        on.update((int(x), m[2] == b"h") for x in m[1].split(b";") if x)


class Output:
    """The recent output, and the modes set by what is no longer kept."""

    def __init__(self) -> None:
        self.data = bytearray()
        self.before: dict[int, bool] = {}

    def add(self, data: bytes) -> None:
        self.data += data
        if len(self.data) > KEPT + KEPT // 4:
            cut = len(self.data) - KEPT
            line = self.data.find(b"\n", cut, cut + 65536)      # not amid a character or a sequence
            cut = line + 1 if line >= 0 else cut
            modes_in(bytes(self.data[:cut]), self.before)
            del self.data[:cut]

    def replay(self) -> bytes:
        return b"".join(b"\x1b[?%d%s" % (k, b"h" if v else b"l") for k, v in self.before.items()) + bytes(self.data)

    def full_screen(self) -> bool:
        on = dict(self.before)
        modes_in(bytes(self.data), on)
        return any(on.get(k) for k in ALT)


class View:
    """A page showing it: what it's sent goes through a queue, so a slow one holds up no other."""

    def __init__(self, ws: web.WebSocketResponse, caller: Caller):
        self.ws, self.caller = ws, caller
        self.size: tuple[int, int] | None = None
        self.told: str = ""
        self.behind = 0
        self.queue: asyncio.Queue[bytes | str | None] = asyncio.Queue()
        self.room = asyncio.Event()
        self.task = asyncio.ensure_future(self._send())

    def put(self, x: bytes | dict) -> None:
        x = json.dumps(x) if isinstance(x, dict) else x
        self.behind += len(x)
        self.queue.put_nowait(x)

    async def _send(self) -> None:
        with contextlib.suppress(ConnectionError, RuntimeError):
            while (x := await self.queue.get()) is not None:
                await (self.ws.send_str if isinstance(x, str) else self.ws.send_bytes)(x)
                self.behind -= len(x)
                if self.behind <= BEHIND:
                    self.room.set()
        self.behind = 0
        self.room.set()
        with contextlib.suppress(Exception):
            await self.ws.close()

    async def caught_up(self) -> bool:
        if self.behind <= BEHIND:
            return True
        self.room.clear()
        with contextlib.suppress(asyncio.TimeoutError):
            await asyncio.wait_for(self.room.wait(), SLOW_S)
            return True
        return False


class Session:
    """One terminal. To ptys.run_pty it is the WebSocket: what it's sent, and the messages from it."""

    def __init__(self, hub: Terminals, key: str, n: int, caller: Caller, agent: str, cwd: str):
        self.hub, self.key, self.n, self.caller, self.agent, self.cwd = hub, key, n, caller, agent, cwd
        self.id = secrets.token_urlsafe(16)
        self.pinned = self.closed = False
        self.by = ""                             # "view": ended by its tab's x
        self.out = Output()
        self.views: list[View] = []
        self.active: View | None = None
        self.size = (80, 24)
        self.inbox: asyncio.Queue[WSMessage] = asyncio.Queue()
        self.stop = asyncio.Event()
        self.expiry: asyncio.TimerHandle | None = None
        self.task: asyncio.Task | None = None

    # ---- what run_pty serves ---------------------------------------------------------------
    async def send_bytes(self, data: bytes) -> None:
        self.out.add(data)
        for v in self.views:
            v.put(data)
        for v in list(self.views):
            if not await v.caught_up():
                self._leave(v)
                v.task.cancel()
                background(v.ws.close())

    async def close(self) -> None:
        self.closed = True

    def __aiter__(self) -> Session:
        return self

    async def __anext__(self) -> WSMessage:
        return await self.inbox.get()

    # ---- its life --------------------------------------------------------------------------
    async def run(self, shell: Callable[[Session, asyncio.Event], Awaitable]) -> None:
        try:
            await shell(self, self.stop)
        finally:
            self.closed = True
            if self.expiry:
                self.expiry.cancel()
            self.hub.sessions.pop(self.id, None)
            for v in self.views:
                v.put({"ended": True, "by": self.by})
                v.queue.put_nowait(None)
            if self.pinned:
                self.hub.changed(self.key)

    async def end(self, by: str = "") -> None:
        self.by = by
        self.stop.set()
        await asyncio.wait([self.task], timeout=5)
        self.task.cancel()                       # nothing once it's done

    def info(self) -> dict:
        return {"id": self.id, "n": self.n, "pinned": self.pinned, "cwd": self.cwd, "size": self.size}

    # ---- its views -------------------------------------------------------------------------
    async def show(self, ws: web.WebSocketResponse, caller: Caller) -> None:
        """This page's view of it, until the page leaves or it ends."""
        v = View(ws, caller)
        v.put({"session": self.info()})
        v.put(self.out.replay())
        v.put({"live": True})
        self.views.append(v)
        if self.expiry:
            self.expiry.cancel()
            self.expiry = None
        if self.out.full_screen():
            background(self._redraw())
        try:
            async for msg in ws:
                if msg.type == WSMsgType.BINARY:
                    if self.active in (v, None):
                        self.inbox.put_nowait(msg)
                elif msg.type == WSMsgType.TEXT:
                    with contextlib.suppress(ValueError, TypeError, AttributeError):
                        self._said(v, json.loads(msg.data))
                else:
                    break
        finally:
            self._leave(v)
            if not self.closed:
                v.task.cancel()

    def _said(self, v: View, x: dict) -> None:
        if x.get("resize"):
            cols, rows = x["resize"]
            v.size = (max(2, min(int(cols), 1000)), max(1, min(int(rows), 1000)))
            if self.active is None:
                self.active = v
        if x.get("active"):
            self.active = v
        if "pin" in x and bool(x["pin"]) != self.pinned:
            self.pinned = bool(x["pin"])
            for w in self.views:
                w.put({"pinned": self.pinned})
            self.hub.changed(self.key)
        if x.get("end"):
            background(self.end("view"))
        self._sized()

    def _sized(self) -> None:
        """The shell in the active view's size, and every view told."""
        a = self.active
        if a and a.size and a.size != self.size:
            self.size = a.size
            self._resize(*self.size)
        for v in self.views:
            told = {"size": self.size, "active": v is a}
            if v.size and v.told != (told := json.dumps(told)):
                v.told = told
                v.put(json.loads(told))

    def _resize(self, cols: int, rows: int) -> None:
        self.inbox.put_nowait(WSMessage(WSMsgType.TEXT, json.dumps({"resize": [cols, rows]}), None))

    async def _redraw(self) -> None:
        """A full-screen program draws itself afresh when its size changes: for a moment, a row less."""
        cols, rows = self.size
        self._resize(cols, max(1, rows - 1))
        await asyncio.sleep(0.2)
        self._resize(*self.size)

    def _leave(self, v: View) -> None:
        if v not in self.views:
            return
        self.views.remove(v)
        if self.active is v:
            self.active = next((x for x in reversed(self.views) if x.size), None)
            self._sized()
        if not self.views:
            self.wait()

    def wait(self) -> None:
        """Without a page: ends in a while, unless it's pinned or one comes."""
        if not self.closed and not self.pinned and not self.expiry:
            self.expiry = asyncio.get_running_loop().call_later(GRACE_S, lambda: background(self.end()))


class Terminals:
    """Every one kept, for daemon d. key: vm:<guest>/<instance>, container:<name>."""

    def __init__(self, d: Daemon):
        self.d = d
        self.sessions: dict[str, Session] = {}

    def changed(self, key: str) -> None:
        self.d._emit("terminal", {"key": key})

    def _theirs(self, key: str, agent: str) -> list[Session]:
        """An AI agent has its own only."""
        return [s for s in self.sessions.values() if s.key == key and (not agent or s.agent == agent)]

    def pinned(self, key: str, agent: str) -> list[dict]:
        return sorted((s.info() for s in self._theirs(key, agent) if s.pinned), key=lambda x: x["n"])

    async def serve(self, request: web.Request, key: str, caller: Caller, agent: str,
                    shell: Callable[[Session, asyncio.Event], Awaitable], cwd: str = "") -> web.WebSocketResponse:
        """A page's WebSocket (?session=new, or the id of one here)."""
        ws = web.WebSocketResponse(heartbeat=30)
        await ws.prepare(request)
        sid = request.query["session"]
        if sid == "new":
            taken = {s.n for s in self.sessions.values() if s.key == key}
            if len(taken) >= MOST:
                await ws.send_bytes(f"{MOST} terminals are open here already\r\n".encode())
                await ws.close()
                return ws
            s = Session(self, key, next(n for n in range(1, MOST + 1) if n not in taken), caller, agent, cwd)
            self.sessions[s.id] = s
            s.task = asyncio.ensure_future(s.run(shell))
        else:
            s = next((s for s in self._theirs(key, agent) if s.id == sid and not s.stop.is_set()), None)
            if s is None:
                await ws.send_str(json.dumps({"gone": True}))
                await ws.close()
                return ws
        await s.show(ws, caller)
        return ws

    def tick(self) -> None:
        """Every few seconds: a VM's whose lease changed hands ends, as does a view of one."""
        from .server import may_input
        for s in list(self.sessions.values()):
            kind, _, ref = s.key.partition(":")
            if kind != "vm" or s.stop.is_set():
                continue
            lease = self.d.leases.by_ref(ref)
            if not may_input(s.caller, lease):
                background(s.end())
                continue
            for v in list(s.views):
                if not may_input(v.caller, lease):
                    background(v.ws.close())

    async def close(self) -> None:
        await asyncio.gather(*(s.end() for s in list(self.sessions.values())))
