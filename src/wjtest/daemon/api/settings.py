"""The settings the UI's Limits tab and Access › Policies change (daemon/nodesettings.py): GET lists them with their values, PATCH writes config.toml and applies them
at once. And the licences a toolset needs (licenses.py), which Settings › Licences accepts: this
computer's own user's, never another computer's or an AI agent's."""

from __future__ import annotations

from aiohttp import web

from .. import nodesettings
from ..server import API, Daemon, Helpers, caller, request_client


class Routes:
    def __init__(self, d: Daemon, h: Helpers) -> None:
        self.d, self.h = d, h

    def register(self, r: web.RouteTableDef) -> None:
        r.get(API + "/settings")(self.get_settings)
        r.patch(API + "/settings")(self.set_settings)
        r.get(API + "/licenses")(self.get_licenses)
        r.post(API + "/licenses/{id}")(self.set_license)

    def view(self, c) -> dict:
        # Everyone paired may read them; computers with control change them, but policies,
        # which only the computer's own user changes.
        return {**nodesettings.listing(), "can_change": not c.remote or c.admin, "can_change_local": not c.remote}

    async def get_settings(self, request):
        return web.json_response(self.view(caller(request)))

    async def set_settings(self, request):
        c = caller(request)
        if c.remote and not c.admin:
            raise web.HTTPForbidden(text=f"only computers with control of {self.d.node_name} change its settings")
        try:
            body = await request.json()
        except ValueError:
            raise web.HTTPBadRequest(text="expected a JSON body") from None
        if not isinstance(body, dict) or not body:
            raise web.HTTPBadRequest(text='{"<table>.<key>": value, ...}; null resets one')
        try:
            changed = nodesettings.write(body, local=not c.remote)
        except PermissionError as e:
            raise web.HTTPForbidden(text=f"{e}, not from another computer") from None
        except ValueError as e:
            raise web.HTTPBadRequest(text=str(e)) from None
        self.d._lease_events(self.d.apply_settings())
        self.d._emit("settings", {"changed": [s.id for s in changed], "by": c.user})
        return web.json_response(self.view(c))


    def _may_accept(self, request) -> str:
        """Why this caller may not accept or withdraw a licence here ("": it may)."""
        c = caller(request)
        if c.remote:
            return f"a licence is accepted by {self.d.node_name}'s own user, there"
        if agent := request_client(request, c).get("agent"):
            return f"accepting a licence is the user's to do, not an AI agent's ({agent.split(':')[0]})"
        return ""

    async def get_licenses(self, request):
        from ... import licenses
        why = self._may_accept(request)
        return web.json_response({"licenses": licenses.rows(), "can_accept": not why, "why_not": why})

    async def set_license(self, request):
        """{accept: true}: accepted here at its current version; {accept: false}: withdrawn."""
        from ... import licenses
        lic = request.match_info["id"]
        if lic not in licenses.catalog():
            raise web.HTTPNotFound(text=f"no licence {lic}")
        if why := self._may_accept(request):
            raise web.HTTPForbidden(text=why)
        try:
            body = await request.json()
        except ValueError:
            raise web.HTTPBadRequest(text='expected {"accept": true|false}') from None
        if not isinstance(body, dict) or not isinstance(body.get("accept"), bool):
            raise web.HTTPBadRequest(text='expected {"accept": true|false}')
        if body["accept"]:
            licenses.accept(lic)
        else:
            licenses.withdraw(lic)
        self.d._emit("settings", {"license": lic, "accepted": body["accept"], "by": caller(request).user})
        return web.json_response({"licenses": licenses.rows(), "can_accept": True, "why_not": ""})


def add(r: web.RouteTableDef, d: Daemon, h: Helpers) -> None:
    Routes(d, h).register(r)
