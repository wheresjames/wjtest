"""Identity, sharing, and the computers paired with this node."""

from __future__ import annotations

import os
import time

from aiohttp import web

from ...sharing import identity
from ..paired import PairError
from ..server import API, LISTEN_PORT, Daemon, Helpers, Refused, caller

VISIBLE_S = 10 * 60              # how long a computer stays visible unless told otherwise
VISIBLE_MAX_S = 60 * 60


class Routes:
    """This section's routes (handlers as methods), for daemon d; h: make_app's checks, and
    the helpers sections share."""

    def __init__(self, d: Daemon, h: Helpers) -> None:
        self.d, self.h = d, h
        self.need_admin, self.need_local = self.h.need_admin, self.h.need_local

    def register(self, r: web.RouteTableDef) -> None:
        """Its routes on r, in the order they match in."""
        r.get(API + "/identity")(self.get_identity)
        r.post(API + "/identity/rotate")(self.rotate)
        r.get(API + "/sharing")(self.sharing_get)
        r.post(API + "/sharing")(self.sharing_set)
        r.post(API + "/sharing/visible")(self.visible_set)
        r.get(API + "/paired")(self.list_paired)
        r.post(API + "/paired")(self.add_paired)
        r.post(API + "/paired/code")(self.new_code)
        r.delete(API + "/paired/code")(self.cancel_codes)
        r.post(API + "/paired/requests/{id}/allow")(self.allow)
        r.delete(API + "/paired/requests/{id}")(self.deny)
        r.patch(API + "/paired/{name}")(self.set_paired)
        r.delete(API + "/paired/{name}")(self.unpair)

    # -- identity --
    async def get_identity(self, request):
        pem = self.d.identity.pem
        return web.json_response({"fingerprint": self.d.identity.fingerprint, "cert": pem,
                                  "token": identity.cert_token(pem), "name": self.d.node_name,
                                  "listen": self.d.listen and self.d.advertised()})

    async def rotate(self, request):
        self.need_local(request)
        old, new = self.d.identity.rotate()
        self.d.tls.rotated(self.d.paired.trusted_pems())
        await self.d.remote.close()
        self.d._emit("identity", {"event": "rotated", "fingerprint": new})
        return web.json_response({"old": old, "new": new})

    # Sharing (Lab): whether other computers may use this one's machines.
    async def sharing_get(self, request):
        caller(request)
        return web.json_response({"on": bool(self.d.network_site), "address": self.d.advertised() if self.d.network_site else "",
                                  "visible_until": self.d.visible_until if self.d.visible() else 0, "name": self.d.node_name,
                                  "port": self.d.listen_port or LISTEN_PORT, "enrol_port": self.d.enrol_port,
                                  "paired": len(self.d.paired.computers), "locked": bool(os.environ.get("WJTEST_LISTEN"))})

    async def sharing_set(self, request):
        self.need_local(request)               # never from the network: it could cut off whoever asks
        body = await request.json()
        await self.d.set_sharing(bool(body.get("on")))
        return await self.sharing_get(request)

    async def visible_set(self, request):
        """{seconds}: visible that long (VISIBLE_S when not given), remote access turned on first;
        0 ends it. With control from another computer too: it can't cut anyone off (a headless
        node made visible from a computer that controls it)."""
        c = self.need_admin(request)
        body = await self.body(request)
        seconds = float(body.get("seconds", VISIBLE_S))
        if seconds > 0 and c.remote and not self.d.network_site:
            raise Refused("remote access is off there")
        await self.d.set_visible(min(seconds, VISIBLE_MAX_S))
        return await self.sharing_get(request)

    # -- paired computers (paired.py) --
    def view(self) -> dict:
        from .. import nodesettings as ns
        p = self.d.paired
        return {"computers": p.listing(), "now": time.time(),
                "defaults": {"vms": int(ns.number("node.per_user")), "kept": int(ns.number("node.kept_per_user")),
                             "kept_gb": ns.number("node.kept_gb")},
                "requests": [r.to_dict() for r in p.live_requests() if r.state == "pending"],
                "codes": [c.to_dict() for c in p.pending_codes()], "on": bool(self.d.network_site),
                "visible": self.d.visible(), "visible_until": self.d.visible_until if self.d.visible() else 0,
                "listen": self.d.listen and self.d.advertised(), "port": self.d.enrol_bound if self.d.enrol_runner else None}

    async def list_paired(self, request):
        self.need_admin(request)
        return web.json_response(self.view())

    @staticmethod
    async def body(request) -> dict:
        try:
            return await request.json() if request.can_read_body else {}
        except ValueError:
            raise web.HTTPBadRequest(text="expected a JSON body") from None

    async def add_paired(self, request):
        """A certificate paired directly (scripts and tests; the UI and CLI pair by request or code)."""
        c = self.need_admin(request)
        b = await self.body(request)
        try:
            row = self.d.paired.add(str(b.get("name", "")), str(b.get("cert", "")), test=bool(b.get("test", True)),
                                    control=bool(b.get("control")), how="added", by=c.user,
                                    device=str(b.get("device") or ""))
        except PairError as e:
            raise Refused(str(e)) from None
        self.d.revoke([])
        self.d._emit("paired", {"event": "paired", "name": row["name"], "how": "added", "by": c.user})
        return web.json_response(row)

    async def set_paired(self, request):
        """{test?, control?, name?}. A computer taking its own control away: only with "self": true."""
        c = self.need_admin(request)
        b = await self.body(request)
        name = request.match_info["name"]
        dropping = b.get("control") is False or b.get("test") is False      # test off: control too
        if c.remote and name == c.user and dropping and not b.get("self"):
            raise Refused("that's this computer's own control of the node: it couldn't give it back (\"self\": true to do it)")
        try:
            if isinstance(b.get("limits"), dict):
                self.d.paired.set_limits(name, b["limits"])
            row = self.d.paired.set_access(name, test=b.get("test"), control=b.get("control"), rename=b.get("name"))
        except PairError as e:
            raise Refused(str(e)) from None
        row["limits"] = dict(row.get("limits") or {})
        self.d._emit("paired", {"event": "changed", "name": row["name"], "test": row["test"], "control": row["control"],
                                "by": c.user})
        return web.json_response(row)

    async def unpair(self, request):
        c = self.need_admin(request)
        name = request.match_info["name"]
        try:
            fp = self.d.paired.remove(name)
        except PairError as e:
            raise Refused(str(e)) from None
        self.d.revoke([fp])
        self.d._emit("paired", {"event": "unpaired", "name": name, "by": c.user})
        return web.json_response({"unpaired": name, "fingerprint": fp})

    async def new_code(self, request):
        """A one-time pairing code (15 minutes): pairs at once, with Test (and Control if asked)."""
        c = self.need_admin(request)
        if not self.d.network_site:
            raise Refused("remote access is off: a pairing code couldn't be used (turn it on in the Lab, "
                          "or with `wjtest share on`)")
        b = await self.body(request)
        code = self.d.paired.new_code(control=bool(b.get("control")), by=c.user)
        try:
            await self.d.open_enrolment()
        except Refused:
            self.d.paired.codes.pop(code.secret, None)
            raise
        address = str(b.get("address") or self.d.advertised())
        address = identity.join_address(*identity.split_address(address, self.d.listen_port or LISTEN_PORT))
        text = identity.make_invite(node=self.d.node_name, address=address,
                                    enrol_port=self.d.enrol_bound or self.d.enrol_port,
                                    fingerprint=self.d.identity.fingerprint, secret=code.secret, user="")
        self.d._emit("paired", {"event": "code", "control": code.control, "by": c.user})
        return web.json_response({**code.to_dict(), "code": text, "address": address, "port": self.d.enrol_bound})

    async def cancel_codes(self, request):
        self.need_admin(request)
        n = len(self.d.paired.pending_codes())
        self.d.paired.codes.clear()
        return web.json_response({"cancelled": n})

    async def allow(self, request):
        c = self.need_admin(request)
        b = await self.body(request)
        try:
            req, row = self.d.paired.allow(request.match_info["id"], control=bool(b.get("control")), by=c.user,
                                           name=str(b.get("name") or "") or None)
        except PairError as e:
            raise Refused(str(e)) from None
        self.d.revoke([])
        self.d._emit("paired", {"event": "paired", "name": row["name"], "how": "request", "control": row["control"],
                                "by": c.user})
        await self.d.end_visible("paired")             # as Bluetooth: found, paired, hidden again
        return web.json_response({**req.to_dict(), **row})

    async def deny(self, request):
        c = self.need_admin(request)
        try:
            req = self.d.paired.deny(request.match_info["id"], by=c.user)
        except PairError as e:
            raise Refused(str(e)) from None
        self.d._emit("paired", {"event": "denied", "name": req.name, "by": c.user})
        return web.json_response(req.to_dict())


def add(r: web.RouteTableDef, d: Daemon, h: Helpers) -> None:
    """Its routes on r, for daemon d (h: make_app's checks, and helpers sections share)."""
    Routes(d, h).register(r)
