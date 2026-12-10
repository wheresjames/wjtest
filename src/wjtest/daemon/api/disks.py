"""Inside disks: files, diffs, exports (the workbench)."""

from __future__ import annotations

import json
import re
import secrets
import time
from dataclasses import asdict
from pathlib import Path

from aiohttp import web

from ...catalog import diskinfo, disktree, guests
from ..server import API, Caller, Daemon, Helpers, Refused, caller, header_name, number, zip_response

EXPORTS_AT_ONCE = 2           # disk exports under way at once, per computer without control


class Routes:
    """This section's routes (handlers as methods), for daemon d; h: make_app's checks, and
    the helpers sections share."""

    def __init__(self, d: Daemon, h: Helpers) -> None:
        self.d, self.h = d, h
        self.need_owner, self.loop_run = self.h.need_owner, self.h.loop_run
        self.instance = self.h.later('instance')   # instances.py's
        # Used by other sections too (h.later).
        self.h.looking = self.looking

    def register(self, r: web.RouteTableDef) -> None:
        """Its routes on r, in the order they match in."""
        r.get(API + "/disks/{guest}/ls")(self.disk_ls)
        r.get(API + "/disks/{guest}/cat")(self.disk_cat)
        r.get(API + "/disks/{guest}/zip")(self.disk_zip)
        r.post(API + "/disks/{guest}/diff")(self.disk_diff)
        r.get(API + "/diffs/{did}")(self.get_diff)
        r.post(API + "/disks/{guest}/export")(self.disk_export)
        r.get(API + "/exports")(self.list_exports)
        r.get(API + "/exports/{name}")(self.get_export)
        r.delete(API + "/exports/{name}")(self.delete_export)
        r.get(API + "/instances/{guest}/{inst}/progress")(self.get_progress)
        r.post(API + "/instances/{guest}/{inst}/progress")(self.post_progress)


    # -- inside disks: files, diffs, exports (the workbench) --
    def which_disk(self, request, body: dict | None = None) -> tuple[guests.Guest, dict]:
        g = self.d._guest(request.match_info["guest"])
        q = body if body is not None else request.query
        return g, self.d.disk_node(g, str(q.get("id") or ""), str(q.get("disk") or ""))

    def looking(self, fn):
        """Runs fn off the event loop; libguestfs' errors become 409s with what to do."""
        async def call(*a):
            try:
                return await self.loop_run().run_in_executor(None, fn, *a)
            except diskinfo.DiskError as e:
                raise Refused(str(e)) from None
        return call

    async def disk_ls(self, request):
        g, node = self.which_disk(request)
        path = self.d.disk_readable(g, node, caller(request))

        def go():
            return [asdict(e) for e in self.d.looks.get(path).ls(request.query.get("path", "/"))]
        return web.json_response({"disk": node["id"], "path": diskinfo.norm(request.query.get("path", "/")),
                                  "entries": await self.looking(go)()})

    async def disk_cat(self, request):
        """A file's first MB (?limit= up to 64 MB); ?download=1 sends it as a file."""
        g, node = self.which_disk(request)
        path = self.d.disk_readable(g, node, caller(request))
        limit = max(1, min(number(request.query.get("limit") or 1024 ** 2, "limit"), 64 * 1024 ** 2))
        fpath = request.query.get("path", "")
        data, size = await self.looking(lambda: self.d.looks.get(path).cat(fpath, limit))()
        headers = {"X-File-Size": str(size), "Cache-Control": "no-store"}
        if request.query.get("download"):
            name = Path(diskinfo.norm(fpath)).name or "file"
            headers["Content-Disposition"] = f'attachment; filename="{header_name(name)}"'
        return web.Response(body=data, content_type="application/octet-stream", headers=headers)

    async def disk_zip(self, request):
        """A folder of the disk as a .zip, streamed (the file browser's Download folder)."""
        g, node = self.which_disk(request)
        path = self.d.disk_readable(g, node, caller(request))
        fpath = diskinfo.norm(request.query.get("path", "/"))
        sess = await self.looking(lambda: self.d.looks.get(path))()
        await self.looking(lambda: sess.ls(fpath))()          # a folder that's there, before the download starts
        top = Path(fpath).name or f"{g.name}-{node.get('key') or node.get('instance') or node.get('version') or 'disk'}"
        return await zip_response(request, lambda: sess.tar_out(fpath), top, strip_first=False, errors=self.d.errors, reader=sess)

    async def disk_diff(self, request):
        """{id|disk, other: id|disk (default: the disk it stands on)} → a job; its result at
        GET /diffs/<job id>."""
        if not diskinfo.available():
            raise Refused(diskinfo.INSTALL_HINT)
        body = await request.json()
        c = caller(request)
        g, node = self.which_disk(request, body)
        if body.get("other_id") or body.get("other"):
            other = self.d.disk_node(g, str(body.get("other_id") or ""), str(body.get("other") or ""))
        else:
            other = next((n for n in disktree.tree(g, self.d.layout) if n["id"] == node.get("parent")), None)
            if not other or not other.get("path"):
                raise Refused("it stands on nothing to compare with: name another disk")
        a, b = self.d.disk_readable(g, other, c), self.d.disk_readable(g, node, c)
        out = self.d.layout.state / "diffs"
        out.mkdir(parents=True, exist_ok=True)
        name = lambda n: n.get("key") or (f"vm {n['instance']}" if n["kind"] == "instance" else  # noqa: E731
                                          f"{n['kind']} {n.get('version', '')}")
        for f in sorted(out.glob("d-*.json"), key=lambda f: f.stat().st_mtime)[:-20]:
            f.unlink(missing_ok=True)     # the last 20 diffs are kept
            f.with_suffix(".owner").unlink(missing_ok=True)
        did = "d-" + secrets.token_hex(16)
        # Whose it is: a diff lists the files of the disks it compares, which are the caller's to read.
        (out / f"{did}.owner").write_text(c.user + "\n")
        job = self.d.disk_job(["disk", "diff", str(a), str(b), str(out / f"{did}.json")],
                         f"diff {g.name}: {name(other)} → {name(node)}", c, [g.name])
        return web.json_response({**job, "diff": did, "a": name(other), "b": name(node)})

    async def get_diff(self, request):
        """A diff's result, once its job is done (404 before)."""
        did = request.match_info["did"]
        f = self.d.layout.state / "diffs" / f"{did}.json"
        if not re.fullmatch(r"d-[0-9a-f]{8}|d-[0-9a-f]{32}", did) or not f.exists():
            raise web.HTTPNotFound(text="no such diff (yet)")
        c = caller(request)
        if c.remote and not c.admin:
            try:
                owner = f.with_suffix(".owner").read_text().strip()
            except OSError:
                owner = ""                          # no owner recorded: the node's own user's
            if owner != c.user:
                raise web.HTTPForbidden(text="that diff is someone else's")
        return web.FileResponse(f, headers={"Content-Type": "application/json"})

    async def disk_export(self, request):
        """{id|disk, compress} → a job writing state/exports/<machine>-<name>-<time>.qcow2."""
        body = await request.json()
        c = caller(request)
        g, node = self.which_disk(request, body)
        src = self.d.disk_readable(g, node, c)
        if c.remote and not c.admin:
            # Each is a whole disk on this computer's: kept storage (kept_gb) counts them, and a
            # computer without control has a few made at once at most.
            self.d.check_caps(c)
            if len(self.d.exporting(c.user)) >= EXPORTS_AT_ONCE:
                raise Refused(f"{c.user} has {EXPORTS_AT_ONCE} disk exports under way already: "
                              "wait for one to finish")
        label = node.get("key") or (node["instance"] if node["kind"] == "instance" else
                                    f"{node['kind']}-{node.get('version', '')}")
        out = self.d.layout.state / "exports"
        out.mkdir(parents=True, exist_ok=True)
        dest = out / f"{g.name}-{label}-{time.strftime('%Y%m%d-%H%M%S')}.qcow2"
        # Whose it is: an export of a VM's disk is that VM's files, its owner's to read.
        dest.with_suffix(".json").write_text(json.dumps({"owner": c.user, "machine": g.name, "from": label}))
        argv = ["disk", "export", str(src), str(dest)] + (["--compress"] if body.get("compress") else [])
        return web.json_response({**self.d.disk_job(argv, f"export {g.name} {label}", c, [g.name]), "file": dest.name})

    def export_owner(self, f: Path) -> str:
        try:
            return json.loads(f.with_name(f.name.removesuffix(".part")).with_suffix(".json").read_text())["owner"]
        except (OSError, ValueError, KeyError):
            return ""

    def may_have_export(self, c: Caller, f: Path) -> bool:
        """An export is its owner's, an admin's and the node's own user's."""
        return not c.remote or c.admin or self.export_owner(f) == c.user

    def export_file(self, request) -> Path:
        name = request.match_info["name"]
        f = self.d.layout.state / "exports" / name
        if "/" in name or name.startswith(".") or not name.endswith(".qcow2") or not f.is_file():
            raise web.HTTPNotFound(text=f"no export {name}")
        if not self.may_have_export(caller(request), f):
            raise web.HTTPForbidden(text=f"{name} is owned by {self.export_owner(f) or 'another user'}")
        return f

    async def list_exports(self, request):
        c = caller(request)
        out = self.d.layout.state / "exports"
        files = [(f, f.suffix == ".part") for f in (list(out.glob("*.qcow2")) + list(out.glob("*.part")))
                 if self.may_have_export(c, f)] if out.is_dir() else []
        files.sort(key=lambda x: x[0].stat().st_mtime, reverse=True)
        return web.json_response([{"name": f.name, "bytes": f.stat().st_size, "made": f.stat().st_mtime,
                                   "partial": part, "owner": self.export_owner(f)} for f, part in files])

    async def get_export(self, request):
        f = self.export_file(request)
        return web.FileResponse(f, headers={"Content-Disposition": f'attachment; filename="{header_name(f.name)}"',
                                            "Content-Type": "application/octet-stream"})

    async def delete_export(self, request):
        f = self.export_file(request)
        f.unlink()
        f.with_suffix(".json").unlink(missing_ok=True)
        self.d._emit("export", {"event": "deleted", "name": f.name})
        return web.json_response({"deleted": f.name})

    async def get_progress(self, request):
        g = self.instance(request)
        return web.json_response(self.d.progress.get(g.ref))

    async def post_progress(self, request):
        """{progress: 0-100 | null, status, ttl} (`wjtest progress`, or the guest's endpoint
        through `wjtest guest-progress`); {clear: true} ends it. The instance's holder or
        owner (and the node's own user, which the guest's endpoint is)."""
        g = self.instance(request)
        c = self.need_owner(request, g, self.d.leases.by_ref(g.ref))
        body = await request.json() if request.can_read_body else {}
        if body.get("clear"):
            self.d.clear_progress(g.ref)
            return web.json_response(None)
        ttl = body.get("ttl")
        try:
            ttl = max(5.0, min(float(ttl), 24 * 3600.0)) if ttl else None
        except (TypeError, ValueError):
            ttl = None
        return web.json_response(self.d.set_progress(g.ref, body.get("progress"), body.get("status"),
                                                by=str(body.get("by") or c.user), ttl=ttl))


def add(r: web.RouteTableDef, d: Daemon, h: Helpers) -> None:
    """Its routes on r, for daemon d (h: make_app's checks, and helpers sections share)."""
    Routes(d, h).register(r)
