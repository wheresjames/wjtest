"""Ports of VMs (another computer's too) and containers opened on this computer (daemon/ports.py:
their pages' Ports tab)."""

from __future__ import annotations

import re

from aiohttp import web

from .. import ports
from ...catalog import guests
from ...containers import containerfs
from ..server import API, Daemon, Helpers, Refused, may_input


class Routes:
    """This section's routes (handlers as methods), for daemon d; h: make_app's checks, and
    the helpers sections share."""

    def __init__(self, d: Daemon, h: Helpers) -> None:
        self.d, self.h = d, h
        self.need_local, self.loop_run = self.h.need_local, self.h.loop_run
        self.instance = self.h.later('instance')   # instances.py's

    def register(self, r: web.RouteTableDef) -> None:
        """Its routes on r, in the order they match in (before the ones passed on to another computer:
        its VMs' ports open here)."""
        for at in ("/instances/{guest}/{inst}/ports", "/nodes/{node}/instances/{guest}/{inst}/ports", "/docker/containers/{name}/ports"):
            r.get(API + at)(self.list)
            r.get(API + at + "/listening")(self.listening)
            r.post(API + at)(self.add)
            r.put(API + at + "/network")(self.network)
            r.patch(API + at + "/{port:[0-9]+}")(self.turn)
            r.delete(API + at + "/{port:[0-9]+}")(self.remove)

    def of(self, request):
        """Whose ports: this computer's own user only (they open here), who may use its terminal."""
        m = request.match_info
        c = self.need_local(request)
        if "node" in m:
            if not guests.INSTANCE_RE.match(m["inst"]) or not re.fullmatch(r"[a-z0-9][a-z0-9._-]*", m["guest"]):
                raise web.HTTPNotFound(text=f"no VM {m['guest']}/{m['inst']}")
            self.d.remote.node(m["node"])
            return ports.NodeVm(self.d, m["node"], m["guest"], m["inst"])
        if "name" in m:
            if not self.h.CONTAINER_NAME.fullmatch(m["name"]) or m["name"].startswith(containerfs.BROWSE_PREFIX):
                raise web.HTTPNotFound(text=f"no container {m['name']}")
            return ports.Container(self.d, m["name"])
        g = self.instance(request)
        if not may_input(c, self.d.leases.by_ref(g.ref)):
            raise web.HTTPForbidden(text=f"{g.ref}: only its lease's holder opens its ports")
        if g.physical:
            raise Refused(f"{g.ref} is a physical machine: ports are opened for VMs only")
        return ports.Vm(self.d, g)

    async def on(self, request) -> bool:
        on = (await request.json()).get("on")
        if not isinstance(on, bool):
            raise Refused("on: true or false")
        return on

    async def list(self, request):
        """{running, network, address, firewall, ports: [{port, host, on, state, why}], fixed}."""
        return web.json_response(await self.d.ports.state(self.of(request)))

    async def listening(self, request):
        """What listens in it while it runs: [{port, program, system}]."""
        p = self.of(request)
        up = (await p.look())["up"]
        return web.json_response(await self.loop_run().run_in_executor(None, p.listening) if up else [])

    async def add(self, request):
        """{port, host?}: its port opened here, on host or a free one."""
        p = self.of(request)
        body = await request.json()
        return web.json_response(await self.d.ports.add(p, body.get("port"), body.get("host")))

    async def turn(self, request):
        p = self.of(request)
        return web.json_response(await self.d.ports.turn(p, int(request.match_info["port"]), await self.on(request)))

    async def remove(self, request):
        p = self.of(request)
        return web.json_response(await self.d.ports.remove(p, int(request.match_info["port"])))

    async def network(self, request):
        """{on}: its ports on this computer's network addresses too, or on 127.0.0.1 alone."""
        p = self.of(request)
        return web.json_response(await self.d.ports.network(p, await self.on(request)))


def add(r: web.RouteTableDef, d: Daemon, h: Helpers) -> None:
    """Its routes on r, for daemon d (h: make_app's checks, and helpers sections share)."""
    Routes(d, h).register(r)
