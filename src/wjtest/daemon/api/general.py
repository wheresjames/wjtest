"""This computer's info, report theme, placement and targets."""

from __future__ import annotations

import asyncio
import os
import socket

from aiohttp import web

from ... import __version__, config
from ...host import hostos
from ..remote import API_VERSION
from ..server import API, MIN_CLIENT, Daemon, Helpers, Refused, caller


class Routes:
    """This section's routes (handlers as methods), for daemon d; h: make_app's checks, and
    the helpers sections share."""

    def __init__(self, d: Daemon, h: Helpers) -> None:
        self.d, self.h = d, h
        self.need_admin, self.loop_run = self.h.need_admin, self.h.loop_run

    def register(self, r: web.RouteTableDef) -> None:
        """Its routes on r, in the order they match in."""
        r.post(API + "/ui/code")(self.ui_code)
        r.post(API + "/ui/session")(self.ui_session)
        r.post(API + "/ui/ticket")(self.ui_ticket)
        r.delete(API + "/ui/sessions")(self.ui_sign_out)
        r.get(API + "/info")(self.info)
        r.put(API + "/report/theme")(self.put_report_theme)
        r.get(API + "/placement")(self.placement)
        r.get(API + "/targets")(self.targets)


    # -- the web UI's sessions on 127.0.0.1 (uisession.py) --
    def this_user(self, request):
        c = caller(request)
        if c.remote or c.device or not c.admin:
            raise web.HTTPForbidden(text="the UI's sessions are this computer's own user's")
        return c

    async def ui_code(self, request):
        """A one-time code for `wjtest ui` to open the UI with (a minute, used once)."""
        self.this_user(request)
        from ..leases import CLIENT
        return web.json_response({"code": self.d.ui_sessions.new_code(CLIENT.get().get("agent") or "")})

    async def ui_session(self, request):
        """{code}: the browser's own session for a one-time code (anyone on the UI listener)."""
        try:
            code = str((await request.json()).get("code") or "")
        except (ValueError, AttributeError):
            raise web.HTTPBadRequest(text="not JSON") from None
        token = self.d.ui_sessions.redeem(code)
        if not token:
            raise web.HTTPForbidden(text="that code is used or too old: open the UI again with `wjtest ui`")
        return web.json_response({"session": token})

    async def ui_ticket(self, request):
        """{path}: a ticket for one GET of that path without a header (a WebSocket, a download)."""
        self.this_user(request)
        try:
            path = str((await request.json()).get("path") or "")
        except (ValueError, AttributeError):
            raise web.HTTPBadRequest(text="not JSON") from None
        if not path.startswith(API + "/"):
            raise Refused("a ticket is for a path under " + API)
        from ..leases import CLIENT
        return web.json_response({"ticket": self.d.ui_sessions.new_ticket(path, CLIENT.get().get("agent") or "")})

    async def ui_sign_out(self, request):
        """Every browser's session ends (`wjtest ui --sign-out`)."""
        self.this_user(request)
        return web.json_response({"ended": self.d.ui_sessions.end_all()})

    async def info(self, request):
        c = caller(request)
        from ...sharing import nodeupdate
        code = await asyncio.to_thread(nodeupdate.code_id)     # a stat of each file; hashed when one changed
        out = {"version": __version__, "code": code, "api": API_VERSION, "min_client": MIN_CLIENT, "node": socket.gethostname(),
               "name": self.d.node_name, "user": self.d.user, **self.d.memory(),
               "started": self.d.started, "fingerprint": self.d.identity.fingerprint, "you": c.user, "admin": c.admin,
               # What this caller may do here; the node's own user: everything.
               "test": self.d.paired.by_fp(c.fp).get("test", False) if c.remote and self.d.paired.by_fp(c.fp) else True,
               "control": c.admin,
               "listen": self.d.listen and self.d.advertised(), "enrolment": self.d.enrol_bound if self.d.enrol_runner else None,
               # The CPUs it runs guests of at native speed; others are emulated.
               "host_arch": hostos.host_arch(), "arches": hostos.native_arches(),
               # Inside WSL2: its memory is WSL's VM's, not the computer's.
               "wsl": hostos.wsl(),
               # Its own system (os-release's distro): the UI's icon beside its name.
               "system": hostos.system(),
               # What it's used for ([host] features): the UI leaves out the pages of the rest.
               "features": sorted(config.features()),
               # Android devices on it (Physical's Devices switch): on, local or off.
               "devices": config.engine_mode("devices")}
        from ..leases import CLIENT
        if agent := CLIENT.get().get("agent"):
            out["agent"] = agent             # an AI agent's (its own UI session: held to its rules)
        if not c.remote:
            out.update(home=str(self.d.layout.root), pid=os.getpid(), ui_port=self.d.ui_port,
                       # Reports' theme on this computer ([report] theme in config.toml).
                       report_theme=config.settings("report").get("theme") or "light",
                       # Whether a folder here can be mapped into a VM (wjtest term asks first).
                       virtiofsd=bool(self.qemu_virtiofsd()))
        return web.json_response(out)

    def qemu_virtiofsd(self):
        from ...providers import qemu
        return qemu.virtiofsd()

    async def put_report_theme(self, request):
        """{theme: light|dark|auto}: this computer's default for reports (a project's own
        [report] theme still wins). From this computer's own users."""
        from ...reporting.model import THEMES
        c = caller(request)
        if c.remote:
            raise web.HTTPForbidden(text="a computer's report theme is set on it")
        self.need_admin(request)
        t = str((await request.json()).get("theme") or "")
        if t not in THEMES:
            raise Refused(f"theme: {', '.join(THEMES)}")
        await self.loop_run().run_in_executor(None, config.set_setting, "report", "theme", None if t == "light" else t)
        return web.json_response({"theme": t})

    async def placement(self, request):
        c = caller(request)
        names = [n for v in request.query.getall("machine", []) for n in v.split(",") if n] or None
        return web.json_response(await self.loop_run().run_in_executor(None, self.d.placement, names, c.user or self.d.user, c.remote))

    async def targets(self, request):
        out = await self.loop_run().run_in_executor(None, self.d.targets)
        if caller(request).remote:
            # A paired computer sees only the machines of engines shared with it ([engines]).
            def eid(x):                    # as the UI's engineOf
                return "physical" if x.get("physical") else "applevirt" if x.get("os") == "macos" else "qemu"
            out["vms"] = [x for x in out["vms"] if self.d.engine_shared(eid(x))]
            out["leftovers"] = [x for x in out.get("leftovers", []) if self.d.engine_shared(x.get("engine") or "qemu")]
        return web.json_response(out)


def add(r: web.RouteTableDef, d: Daemon, h: Helpers) -> None:
    """Its routes on r, for daemon d (h: make_app's checks, and helpers sections share)."""
    Routes(d, h).register(r)
