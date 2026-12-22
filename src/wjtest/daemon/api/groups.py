"""Groups on several computers (run/groups.py): this computer's part of a group started from
another one, for the computers with control of this one.

A part's id here is <the group's name>.<that computer>: a computer reaches its own groups only."""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import json
import os
import re

from aiohttp import web

from ... import ui, util
from ...run import grouppart
from ...run.env import slug
from ..server import API, Daemon, Helpers, Refused, caller, run_pty

BODY_MAX = 32 << 20


class PartRoutes:
    """What another computer may ask of its part of a group, or of a network, here."""

    kind = ""
    ops: dict = {}

    def __init__(self, d: Daemon, h: Helpers) -> None:
        self.d, self.h = d, h
        self.loop_run = h.loop_run

    def part(self, request) -> tuple[str, str]:
        """(the part's id here, the computer it is for), for a computer with control of this one."""
        c = caller(request)
        if not c.remote or c.device:
            raise web.HTTPForbidden(text=f"a {self.kind}'s part here is for the computer the {self.kind} was started from")
        if not c.admin:
            raise web.HTTPForbidden(text=f"a {self.kind}'s part on {self.d.node_name} is for computers with control of it")
        self.d.engine_gate("docker", True)
        gid = f"{request.match_info['name']}.{slug(c.user)}"
        if not grouppart.ID.fullmatch(gid):
            raise web.HTTPBadRequest(text=f"a {self.kind}'s name: small letters, digits and -")
        return gid, c.user

    async def run(self, fn, *args, **kw):
        try:
            return await self.loop_run().run_in_executor(None, lambda: fn(*args, **kw))
        except ui.Fatal as e:
            raise Refused(str(e)) from None

    async def op(self, request):
        """POST /<kind>s/<name>/<operation> with its arguments: its result."""
        gid, hub = self.part(request)
        fn = self.ops.get(request.match_info["op"])
        if fn is None:
            raise web.HTTPNotFound(text=f"no operation {request.match_info['op']} on a {self.kind}")
        body = bytearray()
        async for chunk in request.content.iter_any():
            body += chunk
            if len(body) > BODY_MAX:
                raise web.HTTPRequestEntityTooLarge(max_size=BODY_MAX, actual_size=len(body))
        kw = json.loads(bytes(body) or b"{}")
        takes = inspect.signature(fn).parameters
        if not isinstance(kw, dict) or set(kw) - set(takes) or {"e", "gid", "nid"} & set(kw):
            raise web.HTTPBadRequest(text=f"{fn.__name__}: arguments this wjtest doesn't know; the two computers need the same version")
        if "hub" in takes:
            kw["hub"] = hub                       # whose it is: the caller, whatever it says
        e = await self.run(util.need_engine)
        out = await self.run(fn, e, gid, **kw)
        self.done(fn.__name__, gid)
        return web.json_response(out)

    def done(self, op: str, pid: str) -> None:
        """After an operation on the part `pid`."""


class Routes(PartRoutes):
    kind, ops = "group", grouppart.OPS

    def register(self, r: web.RouteTableDef) -> None:
        r.get(API + "/groups/{name}/exec")(self.exec)
        r.post(API + "/groups/{name}/image")(self.image)
        r.post(API + "/groups/{name}/{op}")(self.op)

    async def image(self, request):
        """?name=: the group's image, as an engine saves it (compressed or not), loaded as it comes:
        {image: its name here}."""
        gid, _ = self.part(request)
        name = request.query.get("name", "")
        if not re.fullmatch(rf"{grouppart.REPO}/[a-z0-9-]+:[a-z0-9]+", name):
            raise web.HTTPBadRequest(text="name: a group's image")
        e = await self.run(util.need_engine)
        p = await asyncio.create_subprocess_exec(e, "load", stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                                                 stderr=asyncio.subprocess.STDOUT)
        said = asyncio.ensure_future(p.stdout.read())
        try:
            async for chunk in request.content.iter_chunked(1 << 20):
                with contextlib.suppress(ConnectionError):          # it ended early: its status says why
                    p.stdin.write(chunk)
                    await p.stdin.drain()
            with contextlib.suppress(ConnectionError):
                p.stdin.close()
            rc = await p.wait()
        except BaseException:
            with contextlib.suppress(ProcessLookupError):
                p.kill()
            raise
        text = (await said).decode(errors="replace").strip()
        if rc:
            raise Refused(f"docker load: {text[-300:]}")
        return web.json_response(await self.run(grouppart.adopt, e, gid, name))

    async def exec(self, request):
        """?node=&command=&root=: a command, or a shell, in a node, on a terminal."""
        gid, _ = self.part(request)
        n = request.query.get("node", "")
        if not n.isdigit():
            raise web.HTTPBadRequest(text="node: its number")
        e = await self.run(util.need_engine)
        ws = web.WebSocketResponse(heartbeat=30)
        await ws.prepare(request)
        argv = grouppart.exec_argv(e, gid, n, request.query.get("command", ""), True, "0:0" if request.query.get("root") else "")
        await run_pty(ws, argv, {**os.environ, "TERM": "xterm-256color"}, exit_frame=True)
        return ws


def add(r: web.RouteTableDef, d: Daemon, h: Helpers) -> None:
    Routes(d, h).register(r)
