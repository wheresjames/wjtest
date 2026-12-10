"""Machines' images: versions, pushes from other computers, copies between computers."""

from __future__ import annotations

import re
import shlex
import shutil
import time
import zlib

from aiohttp import web

from ...sharing import copyunits
from ...catalog import layers
from ... import ui
from .. import incoming, pools
from ..server import API, Busy, Daemon, Helpers, Refused, caller


class Routes:
    """This section's routes (handlers as methods), for daemon d; h: make_app's checks, and
    the helpers sections share."""

    def __init__(self, d: Daemon, h: Helpers) -> None:
        self.d, self.h = d, h
        self.need_admin, self.loop_run = self.h.need_admin, self.h.loop_run

    def register(self, r: web.RouteTableDef) -> None:
        """Its routes on r, in the order they match in."""
        r.delete(API + "/images/{guest}/versions/{version}")(self.delete_version)
        r.post(API + "/images/{guest}/make-current")(self.image_make_current)
        r.post(API + "/images/{guest}/{action:create|update|setup|bootstrap}")(self.image_action)
        r.delete(API + "/images/{guest}")(self.image_delete)
        r.post(API + "/images/gc")(self.image_gc)
        r.post(API + "/images/{guest}/push/{version}")(self.push_begin)
        r.put(API + "/images/{guest}/push/{version}/file")(self.push_piece)
        r.post(API + "/images/{guest}/push/{version}/finish")(self.push_finish)
        r.delete(API + "/images/{guest}/push/{version}")(self.push_abort)
        r.get(API + "/copies")(self.copies_list)
        r.post(API + "/copies")(self.copies_report)
        r.post(API + "/copies/{id}/cancel")(self.copies_cancel)
        r.post(API + "/copy")(self.copy_job)
        r.get(API + "/copy/key")(self.copy_key)
        r.post(API + "/copy/docker/{guest}/{name}/save")(self.copy_docker_save)
        r.delete(API + "/copy/outgoing/{name}")(self.copy_outgoing_drop)
        r.get(API + "/copy/{kind}/{guest}/{name}/manifest")(self.copy_manifest)
        r.get(API + "/copy/{kind}/{guest}/{name}/piece")(self.copy_piece)
        r.post(API + "/copy/{kind}/{guest}/{name}")(self.copy_begin)
        r.put(API + "/copy/{kind}/{guest}/{name}/file")(self.copy_file)
        r.post(API + "/copy/{kind}/{guest}/{name}/finish")(self.copy_finish)
        r.delete(API + "/copy/{kind}/{guest}/{name}")(self.copy_abort)


    # -- images --
    async def delete_version(self, request):
        """One image version that isn't current and nothing stands on (an older one, a failed or
        stopped build): its directory goes. The current one goes with the machine's images.
        ?with=1: what stands on it goes first, its VMs (stopped, not leased or held) and its
        project layers; a saved layer on it refuses (it can't be made again)."""
        self.need_admin(request)
        g = self.d._guest(request.match_info["guest"])
        version = request.match_info["version"]
        cascade = request.query.get("with") == "1"
        v = g.images_dir / version
        if not re.fullmatch(r"[0-9][0-9.]*", version) or not v.is_dir():
            raise web.HTTPNotFound(text=f"{g.name} has no version {version}")
        if g.image() and g.image().resolve() == v.resolve():
            raise Refused(f"{version} is {g.name}'s current version: rebuild first, or remove the machine's images")
        busy = [j["id"] for j in self.d.store.active_jobs() if j["state"] in ("queued", "running") and g.name in j.get("refs", [])]
        if busy:
            raise Busy(f"{g.name} is being built ({', '.join(busy)})")

        def on_it() -> list[str]:
            return sorted({w for f, ws in layers.users(self.d.layout, g.name).items() for w in ws
                           if f.resolve() == v.resolve() or v.resolve() in f.resolve().parents})

        events: list[tuple[str, dict]] = []   # sent from the loop afterwards

        def go():
            used = on_it()
            if used and cascade:
                self.d.clear_users(g, used, version, events)
                used = on_it()
            if used:
                raise Refused(f"{version} is in use: {', '.join(used)}")
            shutil.rmtree(v)
        try:
            await self.loop_run().run_in_executor(None, go)
        finally:
            for kind, ev in events:
                self.d._emit(kind, ev)
        self.d._storage = None
        self.d._emit("image", {"event": "deleted", "guest": g.name, "version": version})
        return web.json_response({"deleted": version})

    async def image_make_current(self, request):
        """{version}: a finished version becomes current (Make current); VMs made from the one
        before keep theirs until reset. Not while the machine is being built."""
        self.need_admin(request)
        g = self.d._guest(request.match_info["guest"])
        version = str((await request.json()).get("version") or "")
        busy = [j["id"] for j in self.d.store.active_jobs() if j["state"] in ("queued", "running") and g.name in j.get("refs", [])]
        if busy:
            raise Busy(f"{g.name} is being built ({', '.join(busy)}): make another version current once it's done")
        before = g.image()
        try:
            v = await self.loop_run().run_in_executor(None, g.make_current, version)
        except ui.Fatal as e:
            raise web.HTTPNotFound(text=str(e)) from None
        self.d._storage = None
        self.d._emit("image", {"event": "current", "guest": g.name, "version": v.name, "was": before.name if before else ""})
        return web.json_response({"current": v.name, "was": before.name if before else ""})

    async def image_action(self, request):
        self.need_admin(request)
        g = self.d._guest(request.match_info["guest"])
        return web.json_response(self.d.submit_command(["vm", request.match_info["action"], g.name], None, {}))

    async def image_delete(self, request):
        self.need_admin(request)
        g = self.d._guest(request.match_info["guest"])
        return web.json_response(self.d.submit_command(["vm", "rm", g.name], None, {}))

    async def image_gc(self, request):
        self.need_admin(request)
        return web.json_response(self.d.submit_command(["image", "gc"], None, {}))

    # -- images pushed here by another computer (wjtest image push; incoming.py) --
    def pushing(self, request) -> tuple[str, str]:
        self.need_admin(request)
        return request.match_info["guest"], request.match_info["version"]

    async def push_call(self, fn, *args, **kw):
        try:
            return await pools.long(fn, *args, **kw)
        except incoming.PushError as e:
            raise Refused(str(e)) from None

    async def push_begin(self, request):
        machine, version = self.pushing(request)
        return web.json_response(await self.push_call(incoming.begin, self.d.layout, machine, version, await request.json()))

    async def push_piece(self, request):
        """A piece of one file: ?path=&offset=[&z=1: zlib], the bytes as the body."""
        machine, version = self.pushing(request)
        try:
            offset = int(request.query.get("offset", ""))
        except ValueError:
            raise web.HTTPBadRequest(text="offset: a whole number") from None
        body = bytearray()
        async for chunk in request.content.iter_chunked(1 << 20):
            body += chunk
            if len(body) > incoming.MAX_PIECE:
                raise web.HTTPRequestEntityTooLarge(max_size=incoming.MAX_PIECE, actual_size=len(body))
        size = await self.push_call(incoming.write_piece, self.d.layout, machine, version, request.query.get("path", ""),
                               offset, bytes(body), request.query.get("z") == "1")
        return web.json_response({"size": size})

    async def push_finish(self, request):
        c = caller(request)
        machine, version = self.pushing(request)
        body = await request.json()
        busy = any(j["state"] in ("queued", "running") and machine in j.get("refs", []) for j in self.d.store.active_jobs())
        out = await self.push_call(incoming.finish, self.d.layout, machine, version, body, busy=busy, pushed_by=c.user)
        self.d._storage = None
        if out["machine_added"]:
            self.d._emit("machine", {"event": "added", "name": machine})
        self.d._emit("image", {"event": "pushed", "guest": machine, "version": version, "by": c.user})
        if out["current"]:
            self.d._emit("image", {"event": "current", "guest": machine, "version": version, "was": out["was"]})
        return web.json_response(out)

    async def push_abort(self, request):
        machine, version = self.pushing(request)
        if not await self.push_call(incoming.abort, self.d.layout, machine, version):
            raise web.HTTPNotFound(text=f"no push of {machine} {version} under way")
        return web.json_response({"aborted": version})

    # -- copying between computers (copyunits.py, incoming.py) --
    def copying(self, request) -> tuple[str, str, str]:
        self.need_admin(request)
        kind = request.match_info["kind"]
        if kind not in copyunits.KINDS:
            raise web.HTTPNotFound(text=f"nothing to copy called {kind}")
        return kind, request.match_info["guest"], request.match_info["name"]

    async def copy_call(self, fn, *args, **kw):
        try:
            return await pools.long(fn, *args, **kw)
        except (incoming.PushError, copyunits.CopyError) as e:
            raise Refused(str(e)) from None
        except ui.Fatal as e:
            raise Refused(str(e)) from None

    async def copies_list(self, request):
        """The copies run from this computer: those under way, and those that ended in the last
        minute (done or failed), newest first."""
        caller(request)
        now = time.time()
        for k, e in list(self.d.copies.items()):
            # Ended a minute ago, or silent for two (the command was killed): gone.
            if now - e["updated"] > (60 if e["state"] in ("done", "failed", "cancelled") else 120):
                del self.d.copies[k]
        return web.json_response(sorted(self.d.copies.values(), key=lambda e: -e["started"]))

    async def copies_report(self, request):
        """A copy run from here saying how far it is: {id, kind, ref, machine, name, unit, from,
        to, done, total, rate, state: sending|checking|done|failed, status}."""
        c = caller(request)
        self.need_admin(request)
        if c.remote:
            raise Refused("copies report to the computer they run on")
        b = await request.json()
        cid = str(b.get("id") or "")[:40]
        if not cid:
            raise Refused("id: the copy's")
        num = lambda k: max(0, int(b.get(k) or 0))      # noqa: E731
        old = self.d.copies.get(cid) or {"started": time.time()}
        self.d.copies[cid] = {**old, "id": cid, "user": c.user, "updated": time.time(),
                         **{k: str(b.get(k) or "")[:200] for k in ("kind", "ref", "machine", "name", "unit", "from", "to",
                                                                   "status", "job")},
                         "state": b.get("state") if b.get("state") in ("sending", "checking", "done", "failed", "cancelled")
                         else "sending",
                         "done": num("done"), "total": num("total"), "rate": num("rate")}
        if old.get("cancel") and self.d.copies[cid]["state"] in ("sending", "checking"):
            self.d.copies[cid]["status"] = "cancelling"
        return web.json_response(self.d.copies[cid])

    async def copies_cancel(self, request):
        """{discard: bool}: the copy stops when it next says how far it is (within a second or
        so); with discard it throws away what the other side has of it, else that stays and the
        same copy carries on from there."""
        c = caller(request)
        self.need_admin(request)
        if c.remote:
            raise Refused("copies are cancelled on the computer they run on")
        e = self.d.copies.get(request.match_info["id"])
        if not e or e["state"] not in ("sending", "checking"):
            raise web.HTTPNotFound(text="no such copy under way")
        body = await request.json() if request.can_read_body else {}
        e.update(cancel="discard" if body.get("discard") else "stop", status="cancelling")
        return web.json_response(e)

    async def copy_job(self, request):
        """{kind, ref, from, to, as?}: `wjtest copy` as a job (the web UI's Copy to…)."""
        c = caller(request)
        self.need_admin(request)
        if c.remote:
            raise Refused("copies are started on the computer whose link they go through")
        body = await request.json()
        kind, ref = str(body.get("kind") or ""), str(body.get("ref") or "")
        if kind not in copyunits.KINDS or not ref:
            raise Refused(f"kind: {', '.join(copyunits.KINDS)}; ref: what's copied")
        argv = ["copy", kind, ref]
        for k in ("from", "to", "as"):
            if body.get(k):
                argv += [f"--{k}", str(body[k])]
        if not body.get("to") and not body.get("from"):
            raise Refused("to: the computer to copy to (a node's name, or here)")
        return web.json_response(self.d.jobs.submit(argv, locks=[f"copy:{kind}:{ref}"], refs=[ref.split("/")[0].split("@")[0]],
                                               local=False, cwd=str(self.d.layout.root), env={}, title=shlex.join(argv), user=c.user))

    async def copy_key(self, request):
        """The guests' SSH key, which an image's setup layer trusts: it goes with the image."""
        self.need_admin(request)
        return web.json_response(await self.copy_call(copyunits.guest_key, self.d.layout, request.query.get("machine", ""),
                                                 request.query.get("version", "")))

    async def copy_docker_save(self, request):
        """A Docker unit's archive made here to be read (name: a tools layer's key or a saved
        container's id; guest: its target, or - when not known), and its manifest."""
        self.need_admin(request)
        return web.json_response(await self.copy_call(copyunits.docker_save, self.d.layout, request.match_info["name"],
                                                 say=lambda *_: None))

    async def copy_outgoing_drop(self, request):
        self.need_admin(request)
        return web.json_response({"dropped": await self.copy_call(copyunits.drop_outgoing, self.d.layout, request.match_info["name"])})

    async def copy_manifest(self, request):
        kind, machine, name = self.copying(request)
        return web.json_response(await self.copy_call(copyunits.manifest, self.d.layout, kind, machine, name, say=lambda *_: None))

    async def copy_piece(self, request):
        """?path=&offset=&length=[&z=1]: a piece of one of a unit's files; its first byte says
        how the rest is (Z: zlib, R: as it is)."""
        kind, machine, name = self.copying(request)
        try:
            offset, length = int(request.query.get("offset", "")), int(request.query.get("length", ""))
        except ValueError:
            raise web.HTTPBadRequest(text="offset, length: whole numbers") from None
        if not 0 < length <= incoming.MAX_PIECE or offset < 0:
            raise web.HTTPBadRequest(text=f"length: up to {incoming.MAX_PIECE}")
        data = await self.copy_call(copyunits.read, self.d.layout, kind, machine, name, request.query.get("path", ""), offset, length)
        out = b"R" + data
        if request.query.get("z") == "1":
            packed = await self.loop_run().run_in_executor(None, zlib.compress, data, 1)
            if len(packed) < len(data):
                out = b"Z" + packed
        return web.Response(body=out, content_type="application/octet-stream")

    async def copy_begin(self, request):
        kind, machine, name = self.copying(request)
        return web.json_response(await self.copy_call(incoming.begin, self.d.layout, machine, name, await request.json(), kind=kind))

    async def copy_file(self, request):
        """A piece of one file: ?path=&offset=[&z=1: zlib], the bytes as the body."""
        kind, machine, name = self.copying(request)
        try:
            offset = int(request.query.get("offset", ""))
        except ValueError:
            raise web.HTTPBadRequest(text="offset: a whole number") from None
        body = bytearray()
        async for chunk in request.content.iter_chunked(1 << 20):
            body += chunk
            if len(body) > incoming.MAX_PIECE:
                raise web.HTTPRequestEntityTooLarge(max_size=incoming.MAX_PIECE, actual_size=len(body))
        size = await self.copy_call(incoming.write_piece, self.d.layout, machine, name, request.query.get("path", ""),
                               offset, bytes(body), request.query.get("z") == "1", kind=kind)
        return web.json_response({"size": size})

    async def copy_finish(self, request):
        c = caller(request)
        kind, machine, name = self.copying(request)
        body = await request.json()
        busy = kind == "image" and any(j["state"] in ("queued", "running") and machine in j.get("refs", [])
                                       for j in self.d.store.active_jobs())
        out = await self.copy_call(incoming.finish, self.d.layout, machine, name, body, busy=busy, pushed_by=c.user, kind=kind)
        self.d._storage = None
        if kind == "image":
            if out["machine_added"]:
                self.d._emit("machine", {"event": "added", "name": machine})
            self.d._emit("image", {"event": "pushed", "guest": machine, "version": name, "by": c.user})
            if out["current"]:
                self.d._emit("image", {"event": "current", "guest": machine, "version": name, "was": out["was"]})
        elif kind == "docker":
            self.d._emit("container", {"event": "copied", "target": machine})
        else:
            self.d._emit("instance" if kind == "vm" else "image", {"event": "copied", "guest": machine, "name": name, "by": c.user})
        return web.json_response(out)

    async def copy_abort(self, request):
        kind, machine, name = self.copying(request)
        if not await self.copy_call(incoming.abort, self.d.layout, machine, name, kind=kind):
            raise web.HTTPNotFound(text=f"no copy of {copyunits.label(kind, machine, name)} under way")
        return web.json_response({"aborted": name})


def add(r: web.RouteTableDef, d: Daemon, h: Helpers) -> None:
    """Its routes on r, for daemon d (h: make_app's checks, and helpers sections share)."""
    Routes(d, h).register(r)
