"""Runs on this computer for the computers paired with it: --on <node>/host and
<node>/<env>@host there (run/nodehost.py). Its own user and the computers with control of it,
while Physical isn't off here (nor kept to its own user: [engines] physical = "local").

Each work folder is a run in this computer's own records too (daemon/runs.py; its Activity and
dashboards): which computer it's for, its commands' output (their secrets masked), its state.
Its own user stops it there (DELETE /runs/<id>): the command running is ended, and the next is
refused, so the computer it's for sees it stopped."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import time
from dataclasses import dataclass, field

from aiohttp import web

from ...host import hostos
from ...run import nodehost
from ...run.record import Masker
from ..runs import ACTIVE
from ..server import API, Caller, Daemon, Helpers, Refused, caller, run_pty, rmtree_quietly

ALIVE_S = 20            # how often a command running tells its record it is (runs.LOST_S)


@dataclass
class Work:
    """What this daemon keeps of a work folder while it's used: its run, the secrets to mask in
    its record, its last command's exit code."""
    rid: str
    secrets: list[str] = field(default_factory=list)
    rc: int | None = None


class Routes:
    def __init__(self, d: Daemon, h: Helpers) -> None:
        self.d, self.h = d, h
        self.loop_run = h.loop_run
        self.works: dict[str, Work] = {}

    def register(self, r: web.RouteTableDef) -> None:
        r.post(API + "/hostwork")(self.make)
        r.get(API + "/hostwork/{id}")(self.info)
        r.get(API + "/hostwork/{id}/files")(self.files)
        r.post(API + "/hostwork/{id}/command")(self.command)
        r.get(API + "/hostwork/{id}/exec")(self.exec)
        r.post(API + "/hostwork/{id}/fetch")(self.fetch)
        r.post(API + "/hostwork/{id}/end")(self.end)
        r.delete(API + "/hostwork/{id}")(self.remove)

    def allowed(self, request) -> Caller:
        """Who may run on this computer itself: its own user, a computer with control of it;
        Physical on (shared, for a paired computer)."""
        c = caller(request)
        if c.device:
            raise web.HTTPForbidden(text="a run on this computer isn't for devices paired over the network")
        if c.remote and not c.admin:
            raise web.HTTPForbidden(text=f"a run on {self.d.node_name} itself is for computers with control of it")
        self.d.engine_gate("physical", c.remote)
        return c

    def mine(self, request) -> tuple[Caller, str]:
        """The caller's own work folder (its id)."""
        c = self.allowed(request)
        wid = request.match_info["id"]
        try:
            who = nodehost.owner(self.d.layout, wid)
        except (ValueError, OSError):
            raise web.HTTPNotFound(text=f"no work folder {wid}") from None
        if who != c.user:
            raise web.HTTPForbidden(text=f"{wid} is {who}'s")
        return c, wid

    def work(self, wid: str) -> Work | None:
        """The work folder's run here (after a restart: from its work.json, secrets unknown
        until its next command)."""
        w = self.works.get(wid)
        if w is None:
            with contextlib.suppress(OSError, ValueError):
                if rid := str(nodehost.work(self.d.layout, wid).get("run") or ""):
                    w = self.works[wid] = Work(rid)
        return w

    def stopped(self, w: Work | None) -> bool:
        """Its run stopped here, by this computer's user (DELETE /runs/<id>)."""
        if w is None:
            return False
        run = self.d.runs.get(w.rid)
        return w.rid in self.d.runs.stop or bool(run and run.get("state") == "cancelled")

    def record(self, w: Work, data: bytes) -> None:
        with contextlib.suppress(KeyError):
            self.d.runs.append(w.rid, Masker(w.secrets)(data, final=True) if data else b"")

    async def make(self, request):
        """{upload: an upload's id (POST /uploads: the source, Source.tar), spec, name: the run's,
        rid: its id there} → {id, path, run}: a work folder with the source unpacked, and its
        run here. The caller's upload is removed either way."""
        c = caller(request)
        body = await request.json()
        uid = str(body.get("upload") or "")
        up = self.d.uploads_dir() / uid
        if not uid.startswith("u-") or "/" in uid or not (up / "upload.json").is_file():
            raise Refused(f"no upload {uid}")
        meta = json.loads((up / "upload.json").read_text())
        if meta.get("user") != c.user:
            raise web.HTTPForbidden(text=f"{uid} is another user's upload")
        try:
            self.allowed(request)
            made = await self.loop_run().run_in_executor(None, nodehost.prepare, self.d.layout, up / meta["name"], c.user)
        except (OSError, ValueError) as e:
            raise Refused(f"the source couldn't be unpacked: {e}") from None
        finally:
            await self.loop_run().run_in_executor(None, rmtree_quietly, up)
        print(f"wjtestd: a run on this computer for {c.user}{' from another computer' if c.remote else ''}: {made['id']}",
              flush=True)
        spec = str(body.get("spec") or "host")
        run = self.d.runs.create({
            "name": str(body.get("name") or spec), "state": "running", "status": "starting",
            "label": f"for {c.user}", "note": f"a run of {c.user}'s ({body.get('rid') or '?'}) on this computer",
            "target": {"kind": "host", "name": spec, "for": c.user, "work": made["id"], "for_run": str(body.get("rid") or "")}},
            c.user)
        self.d.runs.update(run["id"], {"started": time.time()})
        nodehost.set_run(self.d.layout, made["id"], run["id"])
        self.works[made["id"]] = Work(run["id"])
        return web.json_response({**made, "os": hostos.system()["os"], "run": run["id"]})

    async def info(self, request):
        self.mine(request)
        return web.json_response({"now": time.time()})

    async def files(self, request):
        _, wid = self.mine(request)
        return web.json_response(await self.loop_run().run_in_executor(None, nodehost.files, self.d.layout, wid))

    async def command(self, request):
        """{spec, tools, command, vars, secrets: the names of those that are, cache_key, shell,
        rid} → {token}: run by GET .../exec. Refused once its run is stopped here."""
        _, wid = self.mine(request)
        w = self.work(wid)
        if self.stopped(w):
            raise Refused(f"stopped on {self.d.node_name} by its user")
        body = await request.json()
        from ..nodesettings import find
        c = caller(request)
        brought = body.get("licenses") if isinstance(body.get("licenses"), dict) else {}
        body["licenses"] = ({str(k): {"version": str(v.get("version") or ""), "accepted": str(v.get("accepted") or ""), "from": c.user}
                             for k, v in brought.items() if isinstance(v, dict) and v.get("accepted")}
                            if c.remote and find("node.licences_from_others").value() else {})
        from .container_layers import brought_toolsets
        body["toolset_dirs"] = brought_toolsets(self.d, c, body)     # the toolsets of the asking computer's own
        if body.get("device_presets") and c.remote:                 # the lab's device presets it uses
            from ...mobile import profiles
            try:
                await self.loop_run().run_in_executor(None, profiles.receive, body["device_presets"], c.user)
            except ValueError as e:
                raise web.HTTPBadRequest(text=str(e)) from None
        try:
            token = nodehost.register(self.d.layout, wid, body)
        except ValueError as e:
            raise Refused(str(e)) from None
        if w:
            vars_ = body.get("vars") or {}
            w.secrets = [*w.secrets, *(str(vars_[n]) for n in body.get("secrets") or [] if n in vars_)]
            line = Masker(w.secrets).text(str(body.get("command") or ""))
            self.record(w, f"\r\n$ {line}\r\n".encode())
            with contextlib.suppress(KeyError):
                self.d.runs.update(w.rid, {"status": f"$ {line}"[:200]})
        return web.json_response({"token": token})

    async def exec(self, request):
        """A registered command (?token=), on a terminal: its output, keys typed into it, its exit
        code last ({"exit": n})."""
        _, wid = self.mine(request)
        try:
            f = nodehost.command_file(self.d.layout, wid, request.query.get("token", ""))
        except ValueError as e:
            raise web.HTTPNotFound(text=str(e)) from None
        ws = web.WebSocketResponse(heartbeat=30)
        await ws.prepare(request)
        w = self.work(wid)
        stop = asyncio.Event()
        masker = Masker(w.secrets) if w else None

        def output(data: bytes) -> None:
            if w and masker:
                with contextlib.suppress(KeyError):
                    self.d.runs.append(w.rid, masker(data))

        async def watch() -> None:
            # Alive while it runs (a quiet command isn't a lost run), stopped when asked here.
            n = 0
            while True:
                if self.stopped(w):
                    with contextlib.suppress(Exception):
                        await ws.send_bytes(f"\r\n[stopped on {self.d.node_name} by its user]\r\n".encode())
                    stop.set()
                    return
                if w and n % ALIVE_S == 0:
                    self.record(w, b"")
                n += 1
                await asyncio.sleep(1)
        watching = asyncio.ensure_future(watch())
        try:
            code = await run_pty(ws, nodehost.runner(f), {**os.environ, "TERM": "xterm-256color"}, cwd=str(f.parent / "src"),
                                 exit_frame=True, on_output=output, stop=stop)
        finally:
            watching.cancel()
        if w and masker:
            with contextlib.suppress(KeyError):
                self.d.runs.append(w.rid, masker(b"", final=True))
            if code is not None:
                w.rc = code
        return ws

    async def fetch(self, request):
        """{files: [src/<path> | out/<path>]} → a tar of them."""
        _, wid = self.mine(request)
        rels = [str(x) for x in (await request.json()).get("files") or []]
        data = await self.loop_run().run_in_executor(None, nodehost.fetch, self.d.layout, wid, rels)
        return web.Response(body=data, content_type="application/x-tar")

    def close(self, wid: str, kept: bool = False) -> None:
        """Its run ended here: stopped, else as its last command did."""
        w = self.work(wid)
        if not w:
            return
        run = self.d.runs.get(w.rid)
        if run and run.get("state") in ACTIVE:
            state = "cancelled" if self.stopped(w) else "failed" if w.rc else "done"
            with contextlib.suppress(KeyError):
                self.d.runs.update(w.rid, {"state": state, "rc": w.rc, "status": state,
                                           **({"note": f"kept here: {nodehost.folder(self.d.layout, wid)}"} if kept else {})})

    async def end(self, request):
        """{kept}: its run is over (the work folder kept, or removed next)."""
        _, wid = self.mine(request)
        body = await request.json() if request.can_read_body else {}
        self.close(wid, bool(body.get("kept")))
        return web.json_response({"ended": wid})

    async def remove(self, request):
        _, wid = self.mine(request)
        self.close(wid)
        await self.loop_run().run_in_executor(None, nodehost.remove, self.d.layout, wid)
        self.works.pop(wid, None)
        return web.json_response({"removed": wid})


def add(r: web.RouteTableDef, d: Daemon, h: Helpers) -> None:
    Routes(d, h).register(r)
