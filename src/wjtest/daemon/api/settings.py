"""The settings the UI's Limits tab and Access › Policies change (daemon/nodesettings.py): GET lists them with their values, PATCH writes config.toml and applies them
at once."""

from __future__ import annotations

from aiohttp import web

from .. import nodesettings
from ..server import API, Daemon, Helpers, caller


class Routes:
    def __init__(self, d: Daemon, h: Helpers) -> None:
        self.d, self.h = d, h

    def register(self, r: web.RouteTableDef) -> None:
        r.get(API + "/settings")(self.get_settings)
        r.patch(API + "/settings")(self.set_settings)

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


def add(r: web.RouteTableDef, d: Daemon, h: Helpers) -> None:
    Routes(d, h).register(r)
