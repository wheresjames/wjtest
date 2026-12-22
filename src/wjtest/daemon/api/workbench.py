"""The workbench: a VM's tools, layers and checkpoints, VMs of one's own."""

from __future__ import annotations

import datetime as dt
import json
import time

from aiohttp import web

from ...catalog import guests, layers
from ... import ui
from ..leases import LeaseError
from ..server import API, Busy, Daemon, Helpers, Refused, caller, netwatch_ok, number


class Routes:
    """This section's routes (handlers as methods), for daemon d; h: make_app's checks, and
    the helpers sections share."""

    def __init__(self, d: Daemon, h: Helpers) -> None:
        self.d, self.h = d, h
        self.need_admin, self.need_holder, self.need_owner, self.loop_run = self.h.need_admin, self.h.need_holder, self.h.need_owner, self.h.loop_run
        self.instance = self.h.later('instance')   # instances.py's
        self.node_only = self.h.later('node_only')   # named_containers.py's

    def register(self, r: web.RouteTableDef) -> None:
        """Its routes on r, in the order they match in."""
        r.get(API + "/instances/{guest}/{inst}/tools")(self.instance_tools)
        r.post(API + "/instances/{guest}/{inst}/tools")(self.instance_tools_report)
        r.post(API + "/instances/{guest}/{inst}/tools/update")(self.instance_tools_update)
        r.get(API + "/instances/{guest}/{inst}/run")(self.instance_run)
        r.patch(API + "/layers/{guest}/{key}")(self.patch_layer)
        r.patch(API + "/disks/{guest}/settings")(self.patch_disk_settings)
        r.post(API + "/layers/{guest}/{key}/rebuild")(self.rebuild_layer)
        r.post(API + "/layers/{guest}/{key}/rename")(self.rename_layer)
        r.get(API + "/layers/{guest}/{key}")(self.get_layer)
        r.post(API + "/instances/{guest}/{inst}/save-layer")(self.save_layer)
        r.post(API + "/instances/{guest}/{inst}/checkpoint")(self.checkpoint)
        r.post(API + "/instances/{guest}/{inst}/keep")(self.keep)
        r.post(API + "/instances/{guest}")(self.new_instance)


    async def instance_tools(self, request):
        """The wjtest tools in this VM (checked over SSH when it runs), and the commands that
        install them."""
        from ...catalog import guesttools
        from ...providers.qemu import VM
        g = self.instance(request)
        st = await self.loop_run().run_in_executor(None, lambda: VM(g, self.d.layout).tools_status())
        return web.json_response({**st, "lines": guesttools.LINES, "windows": g.windows,
                                  "boots_iso": bool(g.instance_meta().get("iso") or g.image_meta().get("cdrom"))})

    async def instance_tools_report(self, request):
        """The tools' script, done in this running VM (through its http://10.0.2.100/): what it
        reported is kept with the VM. From this machine only (the guest's endpoint runs here)."""
        g = self.instance(request)
        if caller(request).remote:
            raise web.HTTPForbidden(text="reported from inside the VM only")
        body = await request.json()
        report = body.get("report") if isinstance(body.get("report"), dict) else {}
        keep = {k: str(v)[:300] for k, v in report.items() if isinstance(v, (str, int, float))}
        meta = g.instance_meta()
        meta["tools"] = {**keep, "installed": dt.datetime.now().isoformat(timespec="seconds")}
        (g.instance / "instance.json").write_text(json.dumps(meta, indent=2) + "\n")
        self.d._emit("instance", {"event": "tools", "ref": g.ref})
        return web.json_response({"ok": True})

    async def instance_tools_update(self, request):
        """Installs the current tools again over SSH: a job."""
        g = self.instance(request)
        c = self.need_owner(request, g, self.d.leases.by_ref(g.ref))
        return web.json_response(self.d.submit_command(["vm", "tools-update", g.ref], None, {}, user=c.user, remote=c.remote))

    async def instance_run(self, request):
        """How the VM was last started (run.json): its hardware, and QEMU's command line."""
        g = self.instance(request)
        try:
            run = json.loads((g.instance / "run.json").read_text())
        except (OSError, ValueError):
            raise web.HTTPNotFound(text=f"{g.ref} hasn't been started since wjtest recorded how") from None
        return web.json_response({**run, "running": self.d._running(g)})

    async def patch_layer(self, request):
        """A saved layer's note and expiry (YYYY-MM-DD, or null: never)."""
        g = self.d._guest(request.match_info["guest"])
        lay = layers.layer_at(self.d.layout, g.name, request.match_info["key"])
        if not lay or lay.kind != "saved":
            raise web.HTTPNotFound(text="no such saved layer")
        c = caller(request)
        if c.remote and not c.admin and lay.meta.get("owner") != c.user:
            raise web.HTTPForbidden(text=f"{lay.key} is {lay.meta.get('owner')}'s")
        body = await request.json()
        meta = lay.meta
        if "note" in body:
            meta["note"] = str(body["note"] or "")[:500]
        if "expires" in body:
            if body["expires"]:
                try:
                    meta["expires"] = dt.date.fromisoformat(str(body["expires"])).isoformat()
                except ValueError:
                    raise Refused("expires: YYYY-MM-DD") from None
            else:
                meta.pop("expires", None)
        (lay.dir / "layer.json").write_text(json.dumps(meta, indent=2) + "\n")
        self.d._emit("layer", {"event": "changed", "machine": g.name, "key": lay.key})
        return web.json_response(self.d.layer_info(lay, g.image(), g))

    def may_change(self, request, g: guests.Guest, lay: layers.Layer) -> None:
        """A saved layer: its owner or an admin (as Delete). Any other layer: an admin."""
        c = caller(request)
        if lay.kind == "saved" and (not c.remote or c.admin or lay.meta.get("owner") == c.user):
            return
        self.need_admin(request)

    async def patch_disk_settings(self, request):
        """A frozen disk's own settings (the disk dialog's Settings tab), by its spec: {spec,
        label, network, note, expires}, any of them. label "" or null: none. network
        true/false, null: as the disks under it (else the machine). note and expires: a saved
        layer's. From each VM's next start on it (layers.inherited)."""
        g = self.d._guest(request.match_info["guest"])
        body = await request.json()
        lay = layers.resolve(self.d.layout, g, str(body.get("spec") or ""))
        if lay is None:
            raise web.HTTPNotFound(text=f"{g.name} has no disk {body.get('spec')}")
        self.may_change(request, g, lay)
        ch: dict = {}
        if "label" in body:
            label = " ".join(str(body["label"] or "").split())[:80]
            ch["label"] = label or None
        if "network" in body:
            if body["network"] not in (True, False, None):
                raise Refused("network: true, false or null (as the disks under it)")
            ch["network"] = body["network"]
        if ("note" in body or "expires" in body) and lay.kind != "saved":
            raise Refused("note and expiry: a saved layer's")
        if "note" in body:
            ch["note"] = str(body["note"] or "")[:500]
        if "expires" in body:
            try:
                ch["expires"] = dt.date.fromisoformat(str(body["expires"])).isoformat() if body["expires"] else None
            except ValueError:
                raise Refused("expires: YYYY-MM-DD") from None
        if ch:
            try:
                await self.loop_run().run_in_executor(None, layers.write_record, layers.record_file(g, lay), ch)
            except ui.Fatal as e:
                raise Refused(str(e)) from None
            self.d._emit("layer", {"event": "changed", "machine": g.name, "key": lay.key, "spec": lay.spec})
        return web.json_response({"spec": lay.spec, "own": layers.settings_of(g, lay)})

    async def rebuild_layer(self, request):
        """An environment's layer (a list of tools) built again from its own record, as a job: the
        layer its request makes now (today's wjtest, the current setup), in its place."""
        self.need_admin(request)
        self.node_only(request)
        g = self.d._guest(request.match_info["guest"])
        key = request.match_info["key"]
        lay = layers.layer_at(self.d.layout, g.name, key)
        if not lay or not lay.meta.get("tools"):
            raise Refused(f"{g.name} has no environment layer {key}")
        return web.json_response(self.d.submit_command(["vm", "tools", "--rebuild", f"{g.name}/{key}"], None, {},
                                                  user=caller(request).user))

    async def rename_layer(self, request):
        """A saved layer's new name {name}: its owner's or an admin's, while nothing on it runs
        or is being built, and no lease waits to start on it."""
        g = self.d._guest(request.match_info["guest"])
        old = request.match_info["key"]
        lay = layers.layer_at(self.d.layout, g.name, old) if layers.KEY_RE.match(old) else None
        if not lay or lay.kind != "saved":
            raise web.HTTPNotFound(text="no such saved layer")
        self.may_change(request, g, lay)
        body = await request.json()
        new = str(body.get("name") or "").strip().lower()
        if new == old:
            return web.json_response({"key": old, "was": old, "spec": lay.spec})
        new = self.d.layer_name(g, new, caller(request))      # as a saved layer's when saved
        if f"layer:{g.name}/{old}" in self.d.holds:
            raise Busy(f"{old} is being built")
        waiting = [x.ref for x in self.d.leases.active() + self.d.leases.queued()
                   if x.target == f"qemu:{g.name}" and (x.info or {}).get("layer") == old]
        if waiting:
            raise Refused(f"{', '.join(waiting)} start{'s' if len(waiting) == 1 else ''} on {old}: rename it once they're done")

        def go():
            users = sorted({w for f, ws in layers.users(self.d.layout, g.name).items() if f == lay.disk.resolve() for w in ws})
            on = [w.removeprefix("instance ") for w in users if w.startswith("instance ")]
            # A macOS VM is a clone (no backing file): by the layer it was made on.
            on += [i for i in guests.instances(g.name, self.d.layout) if i not in on and any(
                x.dir == lay.dir for x in layers.lineage(self.d.layout, self.d._guest(f"{g.name}/{i}"),
                                                          layers.start_layer(self.d.layout, self.d._guest(f"{g.name}/{i}"))))]
            running = [f"{g.name}/{i}" for i in on if self.d._running(self.d._guest(f"{g.name}/{i}"))]
            if running:
                raise Refused(f"{', '.join(running)} run{'s' if len(running) == 1 else ''} on {old}: stop {'it' if len(running) == 1 else 'them'} first")
            building = [w for w in users if w.startswith("layer ") and f"layer:{g.name}/{w.removeprefix('layer ')}" in self.d.holds]
            if building:
                raise Busy(f"{', '.join(building)} on {old} is being built")
            self.d.looks.close_under(lay.dir)
            return layers.rename_saved(self.d.layout, g, old, new)
        try:
            out = await self.loop_run().run_in_executor(None, go)
        except ui.Fatal as e:
            raise Refused(str(e)) from None
        self.d._storage = None
        self.d._emit("layer", {"event": "renamed", "machine": g.name, "key": out.key, "was": old})
        return web.json_response({"key": out.key, "was": old, "spec": out.spec})

    async def get_layer(self, request):
        g = self.d._guest(request.match_info["guest"])
        lay = layers.project_layer(self.d.layout, g.name, request.match_info["key"])
        if not lay:
            raise web.HTTPNotFound(text="no such layer")
        if request.query.get("touch"):
            lay.touch()
        return web.json_response(self.d.layer_info(lay, g.image(), g))

    async def save_layer(self, request):
        """{key, meta}: a project layer, built by a remote CLI. {name, note, continue}:
        a saved layer from any instance (the workbench)."""
        g = self.instance(request)
        lease = self.d.leases.by_ref(g.ref)
        body = await request.json()
        if "key" in body:
            if not lease:
                raise Refused(f"{g.ref}: only a leased instance can become a project layer")
            c = self.need_holder(request, lease, g.ref)
            return web.json_response(self.d.save_layer(g, lease, str(body.get("key", "")), dict(body.get("meta") or {}),
                                                  c.user))
        c = self.need_owner(request, g, lease)
        return web.json_response(self.d.save_saved(g, lease, str(body.get("name", "")), str(body.get("note", "")), c,
                                              cont=bool(body.get("continue"))))

    async def checkpoint(self, request):
        g = self.instance(request)
        lease = self.d.leases.by_ref(g.ref)
        c = self.need_owner(request, g, lease)
        body = await request.json()
        return web.json_response(self.d.save_saved(g, lease, str(body.get("name", "")), str(body.get("note", "")), c,
                                              checkpoint=True))

    async def keep(self, request):
        g = self.instance(request)
        lease = self.d.leases.by_ref(g.ref)
        c = self.need_owner(request, g, lease)
        body = await request.json()
        if body.get("kept"):
            self.d.check_caps(c, kept=True)
        return web.json_response(self.d.set_kept(g, bool(body.get("kept"))))

    async def new_instance(self, request):
        """A VM of one's own on any layer (the workbench):
        {on, name, life: readonly|temporary|kept, display: window|headless, memory_mb, iso: <version>,
        network, as: its name there, new_network: made with it}."""
        c = caller(request)
        body = await request.json()
        name = self.d.instance_name(str(body.get("name") or ""), c)
        g = self.d._guest(f"{request.match_info['guest']}/{name}")
        mem = body.get("memory_mb")
        if mem:
            mem = max(1024, min(number(mem, "memory_mb"), self.d.capacity_mb))
        extra = {}
        if body.get("netwatch"):
            if not netwatch_ok(g):
                raise Refused(f"{g.name}'s network can't be watched here")
            extra["netwatch"] = True
        if body.get("network"):
            extra.update(self.d.check_network(g, str(body["network"]), str(body.get("as") or ""), c.remote,
                                              new=bool(body.get("new_network"))))
        try:
            lease = self.d.start_on(g, str(body.get("on") or ""), str(body.get("life") or "temporary"), c,
                               display=str(body.get("display") or ""), mem_mb=mem,
                               forwards=body.get("forwards") or None, lab=str(body.get("lab") or ""),
                               iso=str(body.get("iso") or ""), extra=extra)
        except LeaseError as e:
            raise Refused(str(e)) from None
        return web.json_response(dict(lease.to_dict(time.time()), position=self.d.leases.position(lease)))


def add(r: web.RouteTableDef, d: Daemon, h: Helpers) -> None:
    """Its routes on r, for daemon d (h: make_app's checks, and helpers sections share)."""
    Routes(d, h).register(r)
