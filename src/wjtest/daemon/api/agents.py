"""AI agents (agents.py): who has what running, what they asked to be allowed, and what they did
on screens (agentlog.py). The UI's Agents page and the tray. Answering a request and stopping an
agent's things are the user's: never an agent's own."""

from __future__ import annotations

import json
import subprocess
import sys

from aiohttp import web

from ... import agents
from ..leases import CLIENT
from ..server import API, Daemon, Helpers, Refused


class Routes:
    def __init__(self, d: Daemon, h: Helpers) -> None:
        self.d, self.h = d, h
        self.need_admin, self.loop_run = self.h.need_admin, self.h.loop_run

    def register(self, r: web.RouteTableDef) -> None:
        r.get(API + "/agents")(self.listing)
        r.get(API + "/agents/requests")(self.requests)
        r.get(API + "/agents/requests/{id}")(self.request_one)
        r.post(API + "/agents/requests/{id}")(self.answer)
        r.post(API + "/agents/stop")(self.stop)
        r.get(API + "/agents/allowances")(self.allowances)
        r.post(API + "/agents/allowances/{perm}")(self.allow)
        r.delete(API + "/agents/allowances/{perm}")(self.take_back)
        r.put(API + "/agents/lab")(self.set_lab)
        r.get(API + "/agents/log/{agent}")(self.log)
        r.delete(API + "/agents/log/{agent}")(self.forget)
        r.get(API + "/agents/log/{agent}/{frame}.png")(self.frame)

    def a_person(self, request) -> None:
        """The user's own, from this computer: not an agent's, nor a paired computer's."""
        self.need_admin(request)
        self.h.need_local(request)
        if CLIENT.get().get("agent"):
            raise Refused("that's the user's to do, not an AI agent's")

    async def listing(self, request):
        """{agents: [{agent, running: [{what, name}], record: {entries, shots, first, last} | None,
        requests: n, seen, active, command, project, recent: [its latest entries, newest first]}],
        requests: [...]}: the active ones first, then by when each was last seen."""
        from ...cli import agentcmds
        rows = await self.loop_run().run_in_executor(None, agentcmds.running, self.d.layout, "")
        log = self.d.agent_log
        records = {x["agent"]: x for x in log.agents()}
        pending = agents.requests(self.d.layout)
        names = {*(x["agent"] for x in rows), *records, *(r["agent"] for r in pending), *log.seen}
        out = []
        for a in names:
            now = log.active(a, (records.get(a) or {}).get("last", 0))
            recent = [shown(e) for e in reversed(log.entries(a, limit=6))]
            out.append({"agent": a, "running": [{k: v for k, v in x.items() if k != "agent"} for x in rows if x["agent"] == a],
                        "record": records.get(a), "requests": sum(1 for r in pending if r["agent"] == a), **now,
                        "recent": recent})
        out.sort(key=lambda x: (not (x["active"] or x["running"]), -x["seen"]))
        return web.json_response({"agents": out, "requests": pending, "allowances": agents.allowances(self.d.layout),
                                  "warn_s": agents.WARN_S, "lab": agents.lab_mode()})

    async def set_lab(self, request):
        """{mode: controller | own}: whether agents of a computer with control of this one follow
        that computer's allowances here, or this computer's own ([agents] lab)."""
        self.a_person(request)
        mode = str((await request.json()).get("mode") or "")
        if mode not in ("controller", "own"):
            raise web.HTTPBadRequest(text="mode: controller or own")
        from ... import config
        await self.loop_run().run_in_executor(None, config.set_setting, "agents", "lab", None if mode == "controller" else "own")
        self.d._emit("agent", {"event": "lab", "mode": mode})
        return web.json_response({"lab": mode})

    async def allowances(self, request):
        """[{perm, what, always, until}]: what every agent may do now, and until when."""
        return web.json_response(agents.allowances(self.d.layout))

    async def allow(self, request):
        """{minutes} (1 to 1440), {add_minutes} (on top of what's left) or {always: true}: the
        user allows every agent this, ahead of any request."""
        self.a_person(request)
        b = await request.json() if request.can_read_body else {}
        perm = request.match_info["perm"]
        if perm not in agents.PERMISSIONS:
            raise web.HTTPNotFound(text=f"no permission {perm} (there are: {', '.join(agents.PERMISSIONS)})")
        add = b.get("add_minutes") is not None
        if b.get("always"):
            seconds = None
        else:
            try:
                minutes = float(b["add_minutes"] if add else b.get("minutes"))
            except (KeyError, TypeError, ValueError):
                raise web.HTTPBadRequest(text="minutes (or add_minutes): a number, or always: true") from None
            if not 1 <= minutes <= 24 * 60:
                raise web.HTTPBadRequest(text="minutes: 1 to 1440")
            seconds = minutes * 60
        row = await self.loop_run().run_in_executor(None, lambda: agents.set_allowance(self.d.layout, perm, seconds, add=add))
        self.d._emit("agent", {"event": "allowed", "perm": perm, "always": row["always"], "until": row["until"]})
        return web.json_response(row)

    async def take_back(self, request):
        self.a_person(request)
        perm = request.match_info["perm"]
        if perm not in agents.PERMISSIONS:
            raise web.HTTPNotFound(text=f"no permission {perm}")
        await self.loop_run().run_in_executor(None, agents.deny, self.d.layout, perm)
        self.d._emit("agent", {"event": "allowance-ended", "perm": perm, "why": "taken back"})
        return web.json_response({"perm": perm, "always": False, "until": None})

    async def requests(self, request):
        return web.json_response(agents.requests(self.d.layout, pending=request.query.get("all") != "1"))

    async def request_one(self, request):
        r = agents.request(self.d.layout, request.match_info["id"])
        if not r:
            raise web.HTTPNotFound(text=f"no request {request.match_info['id']}")
        return web.json_response(r)

    async def answer(self, request):
        """{grant: true | false, minutes? | always?}: the user's answer."""
        self.a_person(request)
        b = await request.json()
        minutes: float | None = None
        if not (b.get("grant") and b.get("always")):
            try:
                minutes = float(b.get("minutes") or agents.GRANT_MIN)
            except (TypeError, ValueError):
                raise web.HTTPBadRequest(text="minutes: a number") from None
            if not 1 <= minutes <= 24 * 60:
                raise web.HTTPBadRequest(text="minutes: 1 to 1440")
        try:
            r = agents.answer(self.d.layout, request.match_info["id"], bool(b.get("grant")), minutes)
        except KeyError:
            raise web.HTTPNotFound(text=f"no request {request.match_info['id']}") from None
        self.d._emit("agent", {"event": "answered", "agent": r["agent"], "request": r["id"], "state": r["state"]})
        return web.json_response(r)

    async def stop(self, request):
        """{agent?}: end what this agent (or every agent) has running: wjtest agent cleanup."""
        self.a_person(request)
        b = await request.json() if request.can_read_body else {}
        argv = [sys.executable, "-m", "wjtest", "--json", "agent", "cleanup"] + (["--agent", b["agent"]] if b.get("agent") else [])

        def go():
            import os
            r = subprocess.run(argv, capture_output=True, text=True, timeout=900, env={**os.environ, "WJTEST_AGENT": "off"})
            try:
                return json.loads(r.stdout.strip().splitlines()[-1])
            except (ValueError, IndexError):
                return {"ok": False, "error": (r.stderr or r.stdout).strip()[-2000:]}
        res = await self.loop_run().run_in_executor(None, go)
        self.d._emit("agent", {"event": "stopped", "agent": b.get("agent", "")})
        return web.json_response(res)

    async def log(self, request):
        """?since, ?before (times) and ?limit: the newest `limit` entries between them, oldest first."""
        try:
            since, limit = float(request.query.get("since") or 0), int(request.query.get("limit") or 100)
            before = float(request.query["before"]) if request.query.get("before") else None
        except ValueError:
            raise web.HTTPBadRequest(text="since, before: times; limit: a number") from None
        rows = self.d.agent_log.entries(request.match_info["agent"], since, max(1, min(limit, 1000)), before)
        return web.json_response([shown(e) for e in rows])

    async def forget(self, request):
        self.a_person(request)
        return web.json_response({"forgotten": self.d.agent_log.forget(request.match_info["agent"])})

    async def frame(self, request):
        f = self.d.agent_log.frame(request.match_info["agent"], request.match_info["frame"])
        if not f:
            raise web.HTTPNotFound(text="no such picture")
        return web.FileResponse(f, headers={"Cache-Control": "max-age=86400"})


def shown(e: dict) -> dict:
    """A log entry for the page: without its agent (the page knows), its folder as ~/…."""
    from ..agentlog import tilde
    out = {k: v for k, v in e.items() if k != "agent"}
    if out.get("cwd"):
        out["cwd"] = tilde(out["cwd"])
    return out


def add(r: web.RouteTableDef, d: Daemon, h: Helpers) -> None:
    Routes(d, h).register(r)
