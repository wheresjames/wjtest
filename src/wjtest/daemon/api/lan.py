"""The web UI on the local network (lan.py): paired devices."""

from __future__ import annotations

import time

from aiohttp import web

from .. import lan
from ..server import API, Daemon, Helpers, Refused, caller, number


class Routes:
    """This section's routes (handlers as methods), for daemon d; h: make_app's checks, and
    the helpers sections share."""

    def __init__(self, d: Daemon, h: Helpers) -> None:
        self.d, self.h = d, h
        self.need_admin, self.loop_run = self.h.need_admin, self.h.loop_run

    def register(self, r: web.RouteTableDef) -> None:
        """Its routes on r, in the order they match in."""
        r.get(API + "/lan")(self.lan_status)
        r.post(API + "/lan")(self.lan_switch)
        r.post(API + "/devices/pair")(self.device_pair)
        r.post(API + "/devices/claim")(self.device_claim)
        r.get(API + "/devices")(self.device_list)
        r.delete(API + "/devices/{id}")(self.device_revoke)


    # -- the web UI on the local network (lan.py) --
    def this_machine(self, request) -> None:
        """Turning it on or off and pairing: from this machine (its own UI, the CLI), not from a
        device already paired, nor a remote user."""
        c = caller(request)
        if c.remote or c.device:
            raise web.HTTPForbidden(text="from this machine's own wjtest only (its UI, or the CLI)")

    async def lan_status(self, request):
        # Read by its admins from other computers too (the Sharing pages, read-only there):
        # switching it and pairing stay this machine's (this_machine).
        self.need_admin(request)
        return web.json_response(await self.loop_run().run_in_executor(None, self.d.lan_info))

    async def lan_switch(self, request):
        """{enabled, port}: the LAN UI on or off (kept across restarts)."""
        self.this_machine(request)
        body = await request.json()
        if body.get("port"):
            port = number(body["port"], "port")
            if not 1024 <= port < 65536:
                raise Refused("port: 1024 to 65535")
            if port != self.d.lan.port:
                await self.d.stop_lan()
                self.d.lan.port = port
        self.d.lan.enabled = bool(body.get("enabled", self.d.lan.enabled))
        self.d.lan.save()
        try:
            await (self.d.start_lan() if self.d.lan.enabled else self.d.stop_lan())
        except OSError as e:
            self.d.lan.enabled = False
            self.d.lan.save()
            raise Refused(f"couldn't listen on port {self.d.lan.port}: {e.strerror or e}") from None
        return web.json_response(await self.loop_run().run_in_executor(None, self.d.lan_info))

    async def device_pair(self, request):
        """A one-time pairing code (10 minutes) and the addresses to open it at."""
        self.this_machine(request)
        if not self.d.lan_site:
            raise Refused("the web UI isn't on the local network: turn it on first (Sharing › Paired devices, or wjtest lan on)")
        code, expires = self.d.devices.new_code()
        info = await self.loop_run().run_in_executor(None, self.d.lan_info)
        return web.json_response({"code": code, "expires_in": int(expires - time.time()),
                                  "urls": [lan.url(a["ip"], self.d.lan_port, f"pair={code}") for a in info["addresses"] if a["reachable"]],
                                  "fingerprint": info["fingerprint"]})

    async def device_claim(self, request):
        """{code, name}: pairs the device this comes from (the LAN UI only): its token in a cookie."""
        c = caller(request)
        if not c.device:
            raise web.HTTPNotFound(text="pairing is for the local network's address")
        peer = (request.transport.get_extra_info("peername") or ("",))[0] if request.transport else ""
        if self.d.devices.limited(peer):
            raise web.HTTPTooManyRequests(text="too many wrong codes: wait a few minutes")
        body = await request.json()
        got = self.d.devices.claim(str(body.get("code") or ""), str(body.get("name") or ""), peer)
        if not got:
            raise Refused("that pairing code isn't valid (used already, or over 10 minutes old): make a new one")
        token, dev = got
        self.d._emit("devices", {"event": "paired", "id": dev["id"]})
        resp = web.json_response({"paired": dev["id"], "name": dev["name"]})
        resp.set_cookie(lan.COOKIE, token, max_age=lan.COOKIE_DAYS * 86400, httponly=True, secure=True,
                        samesite="Strict", path="/")
        return resp

    async def device_list(self, request):
        if caller(request).remote:
            raise web.HTTPForbidden(text="this machine's own")
        return web.json_response({"devices": self.d.devices.public(), "you": caller(request).device})

    async def device_revoke(self, request):
        if caller(request).remote:
            raise web.HTTPForbidden(text="this machine's own")
        if not self.d.devices.revoke(request.match_info["id"]):
            raise web.HTTPNotFound(text="no such device")
        self.d._emit("devices", {"event": "revoked", "id": request.match_info["id"]})
        return web.json_response({"revoked": request.match_info["id"]})


def add(r: web.RouteTableDef, d: Daemon, h: Helpers) -> None:
    """Its routes on r, for daemon d (h: make_app's checks, and helpers sections share)."""
    Routes(d, h).register(r)
