"""Remote nodes, as a dev box, and the UI's page."""

from __future__ import annotations

import asyncio

from aiohttp import web

from ...sharing import discover, nodes
from ..server import API, UI_DIR, Daemon, Helpers, caller


class Routes:
    """This section's routes (handlers as methods), for daemon d; h: make_app's checks, and
    the helpers sections share."""

    def __init__(self, d: Daemon, h: Helpers) -> None:
        self.d, self.h = d, h
        self.need_admin, self.need_local = self.h.need_admin, self.h.need_local

    def register(self, r: web.RouteTableDef) -> None:
        """Its routes on r, in the order they match in."""
        r.get(API + "/nodes")(self.list_nodes)
        r.post(API + "/nodes")(self.add_node)
        r.get(API + "/nodes/requests")(self.node_requests)
        r.get(API + "/nodes/scan")(self.scan)
        r.get(API + "/nodes/waiting")(self.nodes_waiting)
        r.post(API + "/nodes/requests")(self.request_node)
        r.delete(API + "/nodes/requests/{id}")(self.cancel_node_request)
        r.patch(API + "/nodes/{node}")(self.change_node)
        r.delete(API + "/nodes/{node}")(self.remove_node)
        r.route("*", API + "/nodes/{node}/{tail:.*}")(self.forward)
        r.get("/")(self.index)


    # -- remote nodes, as a dev box; never offered on the network --
    async def list_nodes(self, request):
        # The computers this one uses: its own business, but its admins may read the list from
        # elsewhere (the Lab, read-only there). No status for them: that
        # would have this machine reach out to each on a remote caller's behalf.
        c = caller(request)
        if c.remote:
            self.need_admin(request)
        ns = nodes.all_nodes(self.d.layout)
        if request.query.get("status") and not c.remote:
            return web.json_response(list(await asyncio.gather(*(self.d.remote.status(n) for n in ns))))
        return web.json_response([{"name": n.name, "address": n.address, "fingerprint": n.fingerprint,
                                   "user": n.user, "added": n.added, "color": n.color} for n in ns])

    async def add_node(self, request):
        self.need_local(request)
        body = await request.json()
        code = body.get("code") or body.get("invite")
        if not code:
            raise web.HTTPBadRequest(text="a pairing code (or ask by address: POST /nodes/requests)")
        out = await self.d.remote.enrol(body.get("name") or None, str(code))
        self.d._emit("node", {"event": "added", "name": out["name"]})
        return web.json_response(out)

    async def node_requests(self, request):
        self.need_local(request)
        return web.json_response(self.d.remote.requests())

    async def nodes_waiting(self, request):
        """Requests to pair waiting on the nodes this computer has control of: {node: [request]}
        (the Lab's, in one question however many nodes there are)."""
        self.need_local(request)
        return web.json_response(await self.d.remote.waiting())

    async def request_node(self, request):
        self.need_local(request)
        body = await request.json()
        out = await self.d.remote.request(body.get("name") or None, str(body.get("address", "")),
                                          int(body.get("enrol_port") or 7312), str(body.get("fingerprint") or ""))
        self.d._emit("node", {"event": "added" if out["state"] == "approved" else "requested", "name": out["name"]})
        return web.json_response(out)

    async def scan(self, request):
        """The computers visible on the local network now (discover.py), each with what this
        computer knows of it: one of its nodes, or itself; a few hundred milliseconds' wait."""
        self.need_local(request)
        found = await discover.scan(self.d.enrol_port)
        mine = {n.fingerprint: n.name for n in nodes.all_nodes(self.d.layout)}
        asked = {r["fingerprint"]: r["state"] for r in self.d.remote.requests() if r.get("fingerprint")}
        return web.json_response([{**x, "node_here": mine.get(x["fingerprint"], ""), "asked": asked.get(x["fingerprint"], "")}
                                  for x in found if x["fingerprint"] != self.d.identity.fingerprint])

    async def cancel_node_request(self, request):
        self.need_local(request)
        if not self.d.remote.cancel_request(request.match_info["id"]):
            raise web.HTTPNotFound(text=f"no request {request.match_info['id']}")
        return web.json_response({"cancelled": request.match_info["id"]})

    async def change_node(self, request):
        """A remote computer's color in the UI (nodes.PALETTE)."""
        self.need_local(request)
        name = request.match_info["node"]
        if not nodes.get(name, self.d.layout):
            raise web.HTTPNotFound(text=f"no node {name}")
        body = await request.json()
        try:
            n = nodes.set_color(name, str(body.get("color", "")), self.d.layout)
        except ValueError as e:
            raise web.HTTPBadRequest(text=str(e)) from None
        self.d._emit("node", {"event": "changed", "name": name})
        return web.json_response({"name": n.name, "color": n.color})

    async def remove_node(self, request):
        self.need_local(request)
        name = request.match_info["node"]
        if not await self.d.remote.remove(name):
            raise web.HTTPNotFound(text=f"no node {name}")
        self.d._emit("node", {"event": "removed", "name": name})
        return web.json_response({"removed": name})

    async def forward(self, request):
        self.need_local(request)
        return await self.d.remote.forward(request, request.match_info["node"], request.match_info["tail"])

    async def index(self, request):
        return web.FileResponse(UI_DIR / "index.html", headers={"Cache-Control": "no-store"})


def add(r: web.RouteTableDef, d: Daemon, h: Helpers) -> None:
    """Its routes on r, for daemon d (h: make_app's checks, and helpers sections share)."""
    Routes(d, h).register(r)
