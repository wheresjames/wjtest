"""This node: settings, engines, the desktop widget, updates from another computer, physical machines' health."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import secrets
import time
from dataclasses import asdict
from pathlib import Path

import aiohttp
from aiohttp import web

from ... import __version__, config
from ...host import hostos
from ...catalog import machines
from ... import util
from .. import pools, server
from ..server import API, Busy, Daemon, Helpers, Refused, caller, number


class Routes:
    """This section's routes (handlers as methods), for daemon d; h: make_app's checks, and
    the helpers sections share."""

    def __init__(self, d: Daemon, h: Helpers) -> None:
        self.d, self.h = d, h
        self.need_admin, self.need_local, self.loop_run = self.h.need_admin, self.h.need_local, self.h.loop_run
        # -- what this computer runs tests on, per engine (engines.py): the Machines page's sections --
        self.engines_cache: dict = {}

    def register(self, r: web.RouteTableDef) -> None:
        """Its routes on r, in the order they match in."""
        r.get(API + "/storage")(self.storage)
        r.post(API + "/storage/clean")(self.storage_clean)
        r.get(API + "/downloads")(self.list_downloads)
        r.get(API + "/downloads/active")(self.downloads_active)
        r.post(API + "/downloads/{name}/cancel")(self.cancel_download)
        r.get(API + "/downloads/{name}")(self.download_info)
        r.post(API + "/downloads/{name}/sha256")(self.download_sha256)
        r.delete(API + "/downloads/{name}")(self.delete_download)
        r.get(API + "/status")(self.status)
        r.get(API + "/engines")(self.engines_report)
        r.post(API + "/engines/{feature:vms|containers|physical}/enable")(self.engine_enable)
        r.post(API + "/engines/{what:qemu|docker}/install")(self.engine_install)
        r.get(API + "/widget")(self.widget_status)
        r.post(API + "/widget")(self.widget_set)
        r.get(API + "/physical/{name}/widget")(self.physical_widget)
        r.post(API + "/physical/{name}/widget/{action:install|uninstall}")(self.physical_widget_act)
        r.get(API + "/activity/hold")(self.activity_hold)
        r.get(API + "/holds")(self.holds)
        r.get(API + "/events")(self.events)
        r.get(API + "/events/poll")(self.poll)
        r.post(API + "/daemon/stop")(self.stop)
        r.post(API + "/daemon/restart")(self.restart)
        r.post(API + "/daemon/update")(self.update)
        r.get(API + "/daemon/update")(self.update_state)
        r.delete(API + "/daemon/update")(self.update_cancel)
        r.post(API + "/nodes/{node}/update")(self.update_node)
        r.get(API + "/physical/{name}/health")(self.physical_health)


    # -- node --
    async def storage(self, request):
        return web.json_response(await self.loop_run().run_in_executor(None, self.d.storage))

    async def storage_clean(self, request):
        self.need_admin(request)
        self.d._storage = None
        return web.json_response(self.d.submit_command(["clean"], None, {}))

    async def list_downloads(self, request):
        return web.json_response(await self.loop_run().run_in_executor(None, self.d.downloads))

    async def downloads_active(self, request):
        return web.json_response(await self.loop_run().run_in_executor(None, self.d.active_downloads))

    async def cancel_download(self, request):
        """Stops a download under way (a build's, Look inside's): its curl is ended and what came
        so far is deleted; the build fails saying it was cancelled."""
        self.need_admin(request)
        name = request.match_info["name"]

        def go():
            dl = self.d.layout.downloads
            for p in dl.glob("*.progress") if dl.is_dir() else []:
                with contextlib.suppress(OSError, ValueError):
                    x = json.loads(p.read_text())
                    if x.get("name") != name or time.time() - float(x.get("updated", 0)) > 30:
                        continue
                    pid, out = int(x["curl_pid"]), Path(x["out"])
                    # Only a curl writing that very file in downloads/ (not whatever pid a file names).
                    cmd = hostos.proc_cmdline(pid)
                    if cmd is None:
                        raise Refused(f"{name} has finished downloading")
                    if out.parent.resolve() != dl.resolve() or not cmd or Path(cmd[0]).name != "curl" \
                            or str(out) not in cmd:
                        raise Refused(f"{name}: not a download of wjtest's")
                    util.cancel_file(out).write_text("cancelled\n")
                    hostos.terminate(pid)
                    return {"cancelled": name}
            raise web.HTTPNotFound(text=f"{name} isn't downloading")
        out = await self.loop_run().run_in_executor(None, go)
        self.d._emit("download", {"event": "cancelled", "name": name})
        return web.json_response(out)

    async def download_info(self, request):
        return web.json_response(await self.loop_run().run_in_executor(None, self.d.download_info, request.match_info["name"]))

    async def download_sha256(self, request):
        return web.json_response(await pools.long(self.d.download_sha256, request.match_info["name"]))

    async def delete_download(self, request):
        self.need_admin(request)
        name = request.match_info["name"]
        f = self.d.layout.downloads / name
        if "/" in name or name.startswith(".") or not f.is_file():
            raise web.HTTPNotFound(text=f"no download {name}")
        busy = self.d.building()
        if busy:
            raise Busy(f"an image build may be reading it: {', '.join(busy)}")
        size = f.stat().st_blocks * 512
        f.unlink()
        self.d._storage = None
        self.d._emit("download", {"event": "deleted", "name": name})
        return web.json_response({"deleted": name, "bytes": size})

    async def status(self, request):
        """The widget's summary; ?lab=1 adds the nodes this computer uses
        and the physical machines it drives (this computer's own users only)."""
        c = caller(request)
        await self.d.status.fresh()
        out = self.d.status.summary(c.remote)
        if request.query.get("lab") and not c.remote:
            out["lab"] = await self.d.status.lab()
        return web.json_response(out)


    async def engines_report(self, request):
        from ...catalog import engines
        hit = self.engines_cache.get("r")
        modes = {e: config.engine_mode(e) for e in config.ENGINES}      # a switch turned: asked again
        if hit and time.time() - hit[0] < 10 and hit[2] == modes and not request.query.get("fresh"):
            return web.json_response(hit[1])
        slots = int(server.node_config().get("macos_slots", 2))
        out = await self.loop_run().run_in_executor(None, engines.report, slots)
        self.engines_cache["r"] = (time.time(), out, modes)
        return web.json_response(out)

    async def engine_enable(self, request):
        """Turns a feature's engines back on: those of them turned off ([engines]) go on."""
        self.need_local(request)
        self.need_admin(request)
        feature = request.match_info["feature"]

        def apply():
            for eid, f in config.ENGINES.items():
                if f == feature and config.engine_mode(eid) == "off":
                    config.set_setting("engines", eid, None if config.engine_default(eid) == "on" else "on")
        await self.loop_run().run_in_executor(None, apply)
        self.engines_cache.clear()
        return web.json_response({"features": sorted(config.features())})

    async def engine_install(self, request):
        """macOS: installs (or starts) the engine with Homebrew, as a job."""
        self.need_local(request)
        c = self.need_admin(request)
        self.engines_cache.clear()
        return web.json_response(self.d.submit_command(["doctor", "install", request.match_info["what"]], None, {},
                                                  user=c.user, remote=False))

    # -- the desktop widget (widgetctl.py, widgetinstall.py): this computer's own users --
    async def widget_status(self, request):
        self.need_local(request)
        from ...desktop import widgetctl
        return web.json_response(await self.loop_run().run_in_executor(None, widgetctl.status, self.d.layout))

    async def widget_set(self, request):
        """{running?: bool, at_login?: bool, stacking?: top|normal|below}: start or stop it now,
        start it at login or not, keep it on top of, among or below other windows."""
        self.need_local(request)
        self.need_admin(request)
        from ...desktop import widgetctl
        body = await request.json()

        def apply():
            if "stacking" in body:
                widgetctl.set_stacking(str(body["stacking"]))
            if "at_login" in body:
                widgetctl.set_login(bool(body["at_login"]), self.d.layout)
            if body.get("running") is True:
                widgetctl.start(self.d.layout)
            elif body.get("running") is False:
                widgetctl.stop()
            return widgetctl.status(self.d.layout)
        try:
            return web.json_response(await self.loop_run().run_in_executor(None, apply))
        except widgetctl.WidgetError as e:
            raise Refused(str(e)) from None

    async def physical_widget(self, request):
        """Whether the widget is installed and runs there (over SSH; a few seconds)."""
        name = request.match_info["name"]
        self.need_local(request)
        if not machines.is_physical(name):
            raise web.HTTPNotFound(text=f"no physical machine {name}")
        from ...desktop import widgetinstall
        from ...providers.physical import PhysicalVM
        out = await pools.long(widgetinstall.query, PhysicalVM(self.d._guest(name), self.d.layout))
        return web.json_response(out)

    async def physical_widget_act(self, request):
        """Installs (or removes) the widget there: a job (`wjtest physical widget <name> <action>`)."""
        name, action = request.match_info["name"], request.match_info["action"]
        c = self.need_local(request)
        argv = ["physical", "widget", name, action] + (["--pip"] if request.query.get("pip") else [])
        return web.json_response(self.d.submit_command(argv, None, {}, user=c.user, remote=False))

    async def activity_hold(self, request):
        """A terminal's long command, listed while its connection is open (activity.py)."""
        c = self.need_local(request)
        ws = web.WebSocketResponse(heartbeat=20)
        await ws.prepare(request)
        aid = "a-" + secrets.token_hex(3)
        self.d.activity[aid] = {"id": aid, "label": (request.query.get("label") or "a command")[:80], "user": c.user,
                           "since": time.time()}
        self.d._emit("activity", {"event": "started", "id": aid})
        try:
            async for _ in ws:
                pass
        finally:
            self.d.activity.pop(aid, None)
            self.d._emit("activity", {"event": "ended", "id": aid})
        return ws

    async def holds(self, request):
        return web.json_response([asdict(h) for h in self.d.holds.values()])

    async def events(self, request):
        ws = web.WebSocketResponse(heartbeat=30)
        await ws.prepare(request)
        self.d.sockets.add(ws)
        try:
            async for _ in ws:
                pass
        finally:
            self.d.sockets.discard(ws)
        return ws

    async def poll(self, request):
        since = number(request.query.get("since", -1), "since")
        if since < 0:
            return web.json_response({"last": self.d.store.last_event(), "events": []})
        evs = self.d.store.events_since(since)
        return web.json_response({"last": evs[-1]["seq"] if evs else since, "events": evs})

    async def stop(self, request):
        self.need_admin(request)
        self.loop_run().call_later(0.2, self.d.stopping.set)
        return web.json_response({"stopping": True})

    async def restart(self, request):
        """This computer's wjtestd started again (new code after an update), and its tray and
        desktop widget if they run: from its admins, here or on another computer (the Remote
        computers page). Refused while it runs jobs or VMs are leased, unless ?force=1."""
        c = self.need_admin(request)
        busy = [f"job {j['id']}: {j['title']}" for j in self.d.store.active_jobs() if j["state"] in ("queued", "running")]
        busy += [f"lease {x.id}: {x.ref} ({x.user})" for x in self.d.leases.current() if not x.kept]
        if busy and not request.query.get("force"):
            raise Busy("busy; restarting now stops these:\n" + "\n".join(busy))
        print(f"wjtestd: restarting, asked by {c.user}{' from another computer' if c.remote else ''}", flush=True)

        async def later():
            from ...desktop import widgetctl
            with contextlib.suppress(Exception):
                for note in await self.loop_run().run_in_executor(None, widgetctl.restart_running, self.d.layout):
                    print(f"wjtestd: {note}", flush=True)
            self.d.restart_requested = True
            self.d.stopping.set()
        self.loop_run().call_later(0.3, lambda: util.background(later()))
        return web.json_response({"restarting": True, "pid": os.getpid(), "started": self.d.started})

    # -- updating a node from another computer (nodeupdate.py; docs/sharing.md, Updating a node) --
    def busy_now(self) -> list[str]:
        out = [f"job {j['id']}: {j['title']}" for j in self.d.store.active_jobs() if j["state"] in ("queued", "running")]
        return out + [f"lease {x.id}: {x.ref} ({x.user})" for x in self.d.leases.current() if not x.kept]

    def restart_soon(self) -> None:
        async def later():
            from ...desktop import widgetctl
            with contextlib.suppress(Exception):
                for note in await self.loop_run().run_in_executor(None, widgetctl.restart_running, self.d.layout):
                    print(f"wjtestd: {note}", flush=True)
            self.d.restart_requested = True
            self.d.stopping.set()
        self.loop_run().call_later(0.3, lambda: util.background(later()))

    async def switch_when_idle(self, rec: dict, force: bool = False) -> None:
        """The staged update switched to once nothing runs here (checked every 5 s; at once
        with force), then a restart."""
        from ...sharing import nodeupdate
        while not force and self.d.update_pending is rec and self.busy_now():
            await asyncio.sleep(5)
        if self.d.update_pending is not rec:
            return                                   # replaced by a newer one, or cancelled
        try:
            await pools.long(nodeupdate.switch, self.d.layout, rec)
        except OSError as e:
            print(f"wjtestd: update {rec['id']} not switched to: {e}", flush=True)
            self.d.update_pending = None
            return
        print(f"wjtestd: updating from {rec['from']} to {rec['to']}: starting again", flush=True)
        self.restart_soon()

    async def update(self, request):
        """New wjtest code for this computer, from another computer's daemon (wjtest node update):
        a tar.gz of its package (nodeupdate.build). Its admins only; [node] updates = "off"
        refuses. Staged and checked here, then switched to when nothing runs (no jobs, no
        leases), or at once with ?now=1; the daemon starts again on it. {id, from, to, restart:
        "now" | "when idle", busy}."""
        from ...sharing import nodeupdate
        c = self.need_admin(request)
        if str(server.node_config().get("updates", "admins")).lower() in ("off", "no", "false", "none"):
            raise Refused("updates from other computers are off here ([node] updates = \"off\")")
        why = nodeupdate.brew_refusal()
        if why:
            raise Refused(why)
        work = nodeupdate.updates_dir(self.d.layout)
        work.mkdir(parents=True, exist_ok=True)
        payload = work / f"incoming-{secrets.token_hex(4)}.tar.gz"
        size = 0
        try:
            with open(payload, "wb") as out:
                async for chunk in request.content.iter_chunked(1 << 20):
                    size += len(chunk)
                    if size > nodeupdate.LIMIT:
                        raise Refused(f"more than {nodeupdate.LIMIT >> 20} MB: not a wjtest update")
                    out.write(chunk)
            try:
                rec = await pools.long(nodeupdate.stage, self.d.layout, payload)
            except nodeupdate.UpdateError as e:
                raise Refused(str(e)) from None
        finally:
            payload.unlink(missing_ok=True)
        old = getattr(self.d, "update_pending", None)
        if old:
            nodeupdate.discard(self.d.layout, old)
        self.d.update_pending = rec
        busy = self.busy_now()
        now = bool(request.query.get("now"))
        print(f"wjtestd: update to {rec['to']} from {c.user}{' on ' + rec['sender'] if rec['sender'] else ''}: staged"
              + ("" if now or not busy else f", switching when idle ({len(busy)} busy)"), flush=True)
        self.d._emit("update", {"staged": rec["to"], "from": rec["from"], "busy": len(busy)})
        util.background(self.switch_when_idle(rec, force=now))
        return web.json_response({"id": rec["id"], "from": rec["from"], "to": rec["to"],
                                  "restart": "now" if now or not busy else "when idle", "busy": busy})

    async def update_state(self, request):
        """The update waiting here (staged, for when nothing runs), and the last one with how
        it ended: {pending, last, version}."""
        from ...sharing import nodeupdate
        self.need_admin(request)
        p = getattr(self.d, "update_pending", None)
        return web.json_response({"pending": p and {k: p[k] for k in ("id", "from", "to", "sender", "staged_at")},
                                  "busy": self.busy_now() if p else [], "last": nodeupdate.last(self.d.layout), "version": __version__})

    async def update_cancel(self, request):
        """The update waiting here, dropped (its staged code removed)."""
        from ...sharing import nodeupdate
        self.need_admin(request)
        p = getattr(self.d, "update_pending", None)
        if not p:
            raise Refused("no update waiting")
        self.d.update_pending = None
        nodeupdate.discard(self.d.layout, p)
        return web.json_response({"cancelled": p["id"]})

    async def update_node(self, request):
        """This computer's wjtest sent to a node (it updates itself: POST /daemon/update there,
        as its admin). This computer's own users. ?now=1: there, without waiting for idle."""
        from ...sharing import nodeupdate
        c = caller(request)
        if c.remote:
            raise Refused("only this computer's own users send its code to a node")
        n = self.d.remote.node(request.match_info["node"])
        await self.d.remote.info(n)
        data = await pools.long(nodeupdate.build, None, self.d.node_name)
        params = {"now": "1"} if request.query.get("now") else {}
        try:
            async with self.d.remote.session(n).post(self.d.remote.url(n, "daemon/update"), params=params, data=data,
                                                headers={"Content-Type": "application/octet-stream"},
                                                timeout=aiohttp.ClientTimeout(total=600)) as r:
                text = await r.text()
                if r.status != 200:
                    raise Refused(f"{n.name}: {text.strip()[:400]}")
                out = json.loads(text)
        except (TimeoutError, aiohttp.ClientError, OSError) as e:
            from ..remote import explain
            raise Refused(explain(n.name, e)) from None
        self.d.remote.checked.pop(n.name, None)            # its version: asked again once it's back
        return web.json_response({**out, "node": n.name, "bytes": len(data)})

    # -- physical machines' health (the Hardware page): read-only, at most once a minute each --
    async def physical_health(self, request):
        from ...providers.physical import PhysicalVM, probe
        name = request.match_info["name"]
        if not machines.is_physical(name):
            raise web.HTTPNotFound(text=f"no physical machine {name}")
        if caller(request).remote:
            raise Refused(f"{name} is a physical machine: only this computer's own users see it")
        cache = self.d.__dict__.setdefault("_health", {})
        hit = cache.get(name)
        if hit and not request.query.get("fresh") and time.time() - hit["checked"] < 60:
            return web.json_response(hit)
        g = self.d._guest(name)
        cache[name] = await pools.long(probe, PhysicalVM(g, self.d.layout))
        return web.json_response(cache[name])


def add(r: web.RouteTableDef, d: Daemon, h: Helpers) -> None:
    """Its routes on r, for daemon d (h: make_app's checks, and helpers sections share)."""
    Routes(d, h).register(r)
