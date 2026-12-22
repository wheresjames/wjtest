"""Networks on several computers (run/networks.py): this computer's part of one made on another, for
the computers with control of this one; and, for its own user, the networks made here: their state, their
faults and their links (daemon/netlinks.py).

A part's id here is <the network's name>.<that computer>: a computer reaches its own networks only."""

from __future__ import annotations

import asyncio
import contextlib
import time

from aiohttp import WSMsgType, web

from ... import ui, util
from ...client import DaemonError
from ...run import groupsteps, netpart, networks
from ..netlinks import carry, start_gateway
from ..server import API, Daemon, Helpers, Refused, caller
from .groups import PartRoutes


class Routes(PartRoutes):
    kind, ops = "network", netpart.OPS

    def register(self, r: web.RouteTableDef) -> None:
        r.get(API + "/networks")(self.networks)
        r.get(API + "/networks/links/{name}")(self.links)
        r.post(API + "/networks/links/{name}")(self.open_links)
        r.delete(API + "/networks/links/{name}")(self.close_links)
        r.get(API + "/networks/{name}")(self.state)
        r.patch(API + "/networks/{name}")(self.fault)
        r.delete(API + "/networks/{name}")(self.remove)
        r.get(API + "/networks/{name}/link")(self.link)
        r.post(API + "/networks/{name}/{op}")(self.op)

    # -- the hub's side: this computer's own user -------------------------------------------------
    def own(self, request) -> str:
        if caller(request).remote:
            raise web.HTTPForbidden(text="the networks of this computer are its own user's")
        return request.match_info["name"]

    async def networks(self, request):
        """The networks that are up: {name, hub (the computer it was made on, "" for this one), own (a group's), internal,
        members: [{name, kind, at, group, ip, on: its container or VM}]}. Of another computer's, the members here."""
        if caller(request).remote:
            raise web.HTTPForbidden(text="the networks of this computer are its own user's")
        def members(x: dict) -> list[dict]:
            return [{"name": k, "kind": m["kind"], "at": m["at"], "group": m.get("group", ""), "ip": m["ip"], "on": m.get("vm") or m.get("container") or ""}
                    for k, m in x["members"].items() if not x.get("hub") or m["at"] == networks.LOCAL]
        have = [*networks.records(self.d.layout), *networks.records(self.d.layout, copies=True)]
        return web.json_response([{"name": x["name"].partition(".")[0], "hub": x.get("hub", ""), "own": x["own"], "internal": x["internal"],
                                   "members": members(x)} for x in have if not x.get("ending")])

    async def here(self, request, fn):
        """fn(the network), one that was made here, off the event loop."""
        name = self.own(request)

        def work():
            net = networks.find(self.d.layout, networks.check_name(name))
            try:
                return fn(net)
            except (DaemonError, OSError) as e:
                ui.die(str(e))
        return web.json_response(await self.run(work))

    async def state(self, request):
        """A network as `wjtest network ps --json` gives it."""
        from ...cli import networkcmds
        return await self.here(request, lambda net: networkcmds.row(net, change=False))

    async def fault(self, request):
        """{fault: "netdown db" | "netup db" | "split db app1,app2" | "heal" | "net db delay=200ms" | "net db ok"}"""
        body = await request.json()
        text = body.get("fault") if isinstance(body, dict) else None

        def act(net) -> dict:
            try:
                step, = groupsteps.parse(str(text or ""), net.words())
            except ValueError as e:
                ui.die(str(e) if isinstance(e, groupsteps.StepError) else "fault: one at a time")
            if step.verb not in groupsteps.FAULTS:
                ui.die(f"{step.verb}: not a fault of a network ({', '.join(groupsteps.FAULTS)})")
            net.step(step)
            return {}
        return await self.here(request, act)

    async def remove(self, request):
        """`wjtest network down`; a group's own network goes with its group: {disconnected: [what else was on it]}"""
        from ...cli import networkcmds
        name = self.own(request)

        def work() -> dict:
            try:
                return {"disconnected": networkcmds.remove(name, self.d.layout)}
            except (DaemonError, OSError) as e:
                ui.die(str(e))
        return web.json_response(await self.run(work))

    async def links(self, request):
        """{parts: {computer: {up, lost, why, dropped}}}"""
        try:
            return web.json_response(self.d.networks.state(self.own(request)))
        except ui.Fatal as e:
            raise Refused(str(e)) from None

    async def open_links(self, request):
        try:
            await self.d.networks.open(self.own(request))
        except ui.Fatal as e:
            raise Refused(str(e)) from None
        return web.json_response({})

    async def close_links(self, request):
        await self.d.networks.shut(self.own(request))
        return web.json_response({})

    # -- another computer's part here ----------------------------------------------------------------
    def done(self, op: str, pid: str) -> None:
        if op == "up":
            self.d.networks.parts[pid] = time.time()
            name, _, hub = pid.partition(".")
            print(f"wjtestd: a part of {hub}'s network {name} on this computer", flush=True)
        if op == "down":
            self.d.networks.parts.pop(pid, None)

    async def link(self, request):
        """?range=: the part's gateway, its packets on the WebSocket, as long as it is open."""
        nid, _ = self.part(request)
        e = await self.run(util.need_engine)
        argv = await self.run(netpart.gateway, e, nid, request.query.get("range", ""))
        ws = web.WebSocketResponse(heartbeat=30, max_msg_size=0)
        await ws.prepare(request)
        came: asyncio.Queue[bytes] = asyncio.Queue(64)

        async def receive() -> None:
            async for msg in ws:
                if msg.type == WSMsgType.BINARY:
                    await came.put(msg.data)
        with self.d.networks.link(nid):
            carrying = asyncio.ensure_future(carry(await start_gateway(argv), came.get, ws.send_bytes))
            receiving = asyncio.ensure_future(receive())
            try:
                await asyncio.wait([carrying, receiving], return_when=asyncio.FIRST_COMPLETED)
                if carrying.done() and carrying.exception():
                    with contextlib.suppress(ConnectionError):
                        await ws.send_str(str(carrying.exception()))
            finally:
                for t in (carrying, receiving):
                    t.cancel()
                await asyncio.gather(carrying, receiving, return_exceptions=True)
                await ws.close()
        return ws


def add(r: web.RouteTableDef, d: Daemon, h: Helpers) -> None:
    Routes(d, h).register(r)
