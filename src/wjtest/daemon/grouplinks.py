"""The network of a group on several computers, between its parts (run/groups.py).

On each computer a gateway container of the group's network passes the packets for the other
parts through its standard input and output (network/faults.py). The computer the group was
started from is the hub: its wjtestd runs its own part's gateway, reaches the others' over its
connections to those computers (GET /groups/<group>/link, a WebSocket), and hands each packet to the part
its address is in. A packet for a part that can't be reached is dropped, as a network does.

A link that ends is made again, as long as the group is there; wjtestd started again makes them
all again (tick())."""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import struct
import time
from collections import deque
from dataclasses import dataclass, field

import aiohttp

from .. import ui, util
from ..run import grouppart, groups
from ..sharing import nodes

QUEUE_MAX = 4 << 20            # bytes waiting for one part: more is dropped, as a full router does
BATCH = 256 << 10
RETRY_S = 1
HEARTBEAT_S = 10
SWEEP_S = 300
HUB_GONE_S = 600               # a part whose hub has been away this long is removed


class Packets:
    """Packets out of a stream of them, each behind its length, however it is cut."""

    def __init__(self) -> None:
        self.buf = bytearray()

    def feed(self, data: bytes) -> list[bytes]:
        self.buf += data
        out, at, n = [], 0, len(self.buf)
        while n - at >= 2:
            size = self.buf[at] << 8 | self.buf[at + 1]
            if n - at - 2 < size:
                break
            out.append(bytes(self.buf[at + 2:at + 2 + size]))
            at += 2 + size
        del self.buf[:at]
        return out


@dataclass
class Way:
    """The way to one part."""
    at: str
    k: int
    up: bool = False
    lost: int = 0                       # how often it ended after it was up
    why: str = ""
    queue: deque = field(default_factory=deque)
    bytes: int = 0
    some: asyncio.Event = field(default_factory=asyncio.Event)
    dropped: int = 0

    def put(self, packet: bytes) -> None:
        if not self.up or self.bytes + len(packet) > QUEUE_MAX:
            self.dropped += 1
            return
        self.queue.append(packet)
        self.bytes += len(packet)
        self.some.set()

    async def take(self) -> bytes:
        """What waits, as one piece to send."""
        while not self.queue:
            self.some.clear()
            await self.some.wait()
        out = bytearray()
        while self.queue and len(out) < BATCH:
            p = self.queue.popleft()
            self.bytes -= len(p)
            out += struct.pack("!H", len(p)) + p
        return bytes(out)

    def clear(self) -> None:
        self.queue.clear()
        self.bytes = 0


class Hub:
    """The ways between the parts of one group."""

    def __init__(self, links: Links, rec: dict):
        self.links, self.rec = links, rec
        self.ways = {p["k"]: Way(p["at"], p["k"]) for p in rec["parts"]}
        self.base = int(ipaddress.ip_network(rec["range"]).network_address)
        self.tasks = [asyncio.ensure_future(self.keep(w)) for w in self.ways.values()]

    def route(self, packet: bytes, came: Way) -> None:
        if not packet:                          # the gateway's first: it is there
            came.up, came.why = True, ""
        elif len(packet) >= 20 and packet[0] >> 4 == 4:
            to = self.ways.get((int.from_bytes(packet[16:20], "big") - self.base) >> 8)
            if to and to is not came:
                to.put(packet)

    async def keep(self, way: Way) -> None:
        while True:
            why = ""
            try:
                await (self.here(way) if way.at == groups.LOCAL else self.there(way))
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001 - said, and tried again
                from .remote import explain
                why = explain(way.at, e) if isinstance(e, aiohttp.ClientError | OSError | TimeoutError) else str(e) or type(e).__name__
            way.lost += way.up
            way.up, way.why = False, why or way.why or "the connection closed"
            way.clear()
            await asyncio.sleep(RETRY_S)

    async def here(self, way: Way) -> None:
        def argv() -> list[str]:
            e = util.need_engine()
            return grouppart.gateway(e, self.rec["name"], self.rec["range"], self.ip(way), self.rec["expires"])
        proc = await start_gateway(await asyncio.get_running_loop().run_in_executor(None, argv))
        packets = Packets()

        def give(data: bytes) -> None:
            for p in packets.feed(data):
                self.route(p, way)
        await carry(proc, way.take, give)

    async def there(self, way: Way) -> None:
        d = self.links.d
        n = nodes.get(way.at, d.layout)
        if n is None:
            raise ui.Fatal(f"{way.at} is no longer one of this computer's nodes")
        ws = await d.remote.session(n).ws_connect(
            d.remote.url(n, f"groups/{self.rec['name']}/link"), max_msg_size=0, heartbeat=HEARTBEAT_S,
            params={"range": self.rec["range"], "ip": self.ip(way), "expires": str(int(self.rec["expires"]))})
        packets = Packets()

        async def send() -> None:
            while True:
                await ws.send_bytes(await way.take())
        sending = asyncio.ensure_future(send())
        try:
            async for msg in ws:
                if msg.type == aiohttp.WSMsgType.BINARY:
                    for p in packets.feed(msg.data):
                        self.route(p, way)
                elif msg.type == aiohttp.WSMsgType.TEXT:           # why it ends
                    way.why = msg.data
        finally:
            sending.cancel()
            await ws.close()

    def ip(self, way: Way) -> str:
        return str(groups.part_net(self.rec["range"], way.k)[2])

    async def close(self) -> None:
        for t in self.tasks:
            t.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)


async def start_gateway(argv: list[str]) -> asyncio.subprocess.Process:
    return await asyncio.create_subprocess_exec(*argv, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                                                stderr=asyncio.subprocess.PIPE, limit=1 << 20)


async def carry(proc: asyncio.subprocess.Process, take, give) -> None:
    """Between a gateway's process and the rest: what take() returns goes in, give(data) gets what comes
    out, until it ends or this is cancelled. An error when it ended with one."""
    async def feed() -> None:
        while True:
            proc.stdin.write(await take())
            await proc.stdin.drain()
    feeding = asyncio.ensure_future(feed())
    try:
        while data := await proc.stdout.read(BATCH):
            r = give(data)
            if asyncio.iscoroutine(r):
                await r
        err = (await proc.stderr.read()).decode(errors="replace").strip()
        if await proc.wait():
            raise ui.Fatal(f"the gateway of the group's network ended: {err[-300:]}")
    finally:
        feeding.cancel()
        await asyncio.gather(feeding, return_exceptions=True)
        await asyncio.shield(util.background(end(proc)))


async def end(proc: asyncio.subprocess.Process) -> None:
    """Its input closed (the gateway ends with it), and killed when that isn't enough."""
    if proc.returncode is None:
        with contextlib.suppress(OSError):
            proc.stdin.close()
        try:
            await asyncio.wait_for(proc.wait(), 5)
        except TimeoutError:
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
            await proc.wait()


class Links:
    """Every group on several computers this one is the hub of; and the parts of other hubs' here."""

    def __init__(self, d) -> None:
        self.d = d
        self.hubs: dict[str, Hub] = {}
        self.parts: dict[str, float] = {}        # a part here: when its hub was last there (0: it is)
        self.swept = 0.0

    async def open(self, name: str) -> None:
        rec = groups.read_record(self.d.layout, name)
        if rec is None or len(rec["parts"]) < 2 or rec.get("ending"):
            raise ui.Fatal(f"no group {name} on several computers is up")
        old = self.hubs.get(name)
        if old and old.rec["id"] == rec["id"]:
            return
        await self.shut(name)
        self.hubs[name] = Hub(self, rec)

    async def shut(self, name: str) -> None:
        if hub := self.hubs.pop(name, None):
            await hub.close()

    def state(self, name: str) -> dict:
        hub = self.hubs.get(name)
        if hub is None:
            raise ui.Fatal(f"group {name} has no links between its computers")
        return {"parts": {w.at: {"up": w.up, "lost": w.lost, "why": "" if w.up else w.why, "dropped": w.dropped}
                          for w in hub.ways.values()}}

    async def close(self) -> None:
        for name in list(self.hubs):
            await self.shut(name)

    async def tick(self) -> None:
        """The hubs as the groups that are up need them, and, now and then, what has run out."""
        loop = asyncio.get_running_loop()
        recs = {r["name"]: r for r in await loop.run_in_executor(None, groups.records, self.d.layout)
                if len(r["parts"]) > 1 and r.get("started") and not r.get("ending")}
        for name in recs:
            with contextlib.suppress(ui.Fatal):          # taken down meanwhile
                await self.open(name)
        for name in [n for n in self.hubs if groups.read_record(self.d.layout, n) is None]:
            await self.shut(name)
        if time.time() - self.swept > SWEEP_S:
            self.swept = time.time()
            for gid in await loop.run_in_executor(None, self.sweep):
                print(f"wjtestd: removed the group {gid}: its time was up, or the computer it was started from is gone", flush=True)

    def sweep(self) -> list[str]:
        e = util.engine()
        if not e:
            return []
        out, now = groups.expire(self.d.layout, e), time.time()
        for gid, x in grouppart.listing(e).items():
            if x["hub"]:
                last = self.parts.setdefault(gid, now)
                if last and now - last > HUB_GONE_S:
                    grouppart.remove(e, gid)
                    self.parts.pop(gid, None)
                    out.append(gid)
        return out
