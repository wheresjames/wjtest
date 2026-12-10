"""The Errors page."""

from __future__ import annotations

from aiohttp import web

from ..server import API, Daemon, Helpers


class Routes:
    """This section's routes (handlers as methods), for daemon d; h: make_app's checks, and
    the helpers sections share."""

    def __init__(self, d: Daemon, h: Helpers) -> None:
        self.d, self.h = d, h
        self.need_admin = self.h.need_admin

    def register(self, r: web.RouteTableDef) -> None:
        """Its routes on r, in the order they match in."""
        r.get(API + "/errors")(self.list_errors)
        r.post(API + "/errors")(self.ui_error)
        r.delete(API + "/errors")(self.clear_errors)
        r.delete(API + "/errors/{id}")(self.remove_error)


    # -- errors (the Errors page) --
    async def list_errors(self, request):
        self.need_admin(request)
        return web.json_response(self.d.errors.listing())

    async def ui_error(self, request):
        """An error the UI saw in the browser (a script error): {title, message}."""
        self.need_admin(request)
        body = await request.json()
        e = self.d.errors.add("ui", str(body.get("title") or "the UI")[:300], str(body.get("message") or "")[:20000],
                         origin=request.headers.get("X-Wjtest-Origin", ""), page=str(body.get("page") or "")[:300])
        return web.json_response(e)

    async def clear_errors(self, request):
        """All of them; ?ids=e-1,e-2: those (a combined row's, dismissed)."""
        self.need_admin(request)
        ids = {x for x in request.query.get("ids", "").split(",") if x}
        if ids:
            return web.json_response({"removed": self.d.errors.remove_many(ids)})
        return web.json_response({"cleared": self.d.errors.clear()})

    async def remove_error(self, request):
        self.need_admin(request)
        if not self.d.errors.remove(request.match_info["id"]):
            raise web.HTTPNotFound(text=f"no error {request.match_info['id']}")
        return web.json_response({"removed": request.match_info["id"]})


def add(r: web.RouteTableDef, d: Daemon, h: Helpers) -> None:
    """Its routes on r, for daemon d (h: make_app's checks, and helpers sections share)."""
    Routes(d, h).register(r)
