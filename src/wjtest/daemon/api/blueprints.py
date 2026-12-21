"""Blueprints: the catalog, editing, sources, machines from them."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

from aiohttp import web

from ... import PACKAGE_DIR, agents
from ...catalog import disktree, guests, layers, machines
from ... import ui, util
from ...providers.container import TARGETS as CONTAINER_TARGETS
from ..leases import CLIENT
from .. import pools
from ..server import API, Busy, Daemon, Helpers, Refused, caller, disk_dirs, hold_run, machine_sizes, rmtree_quietly


class Routes:
    """This section's routes (handlers as methods), for daemon d; h: make_app's checks, and
    the helpers sections share."""

    def __init__(self, d: Daemon, h: Helpers) -> None:
        self.d, self.h = d, h
        self.need_admin, self.node_path, self.loop_run = self.h.need_admin, self.h.node_path, self.h.loop_run
        self.node_only = self.h.later('node_only')   # named_containers.py's
        # Used by other sections too (h.later).
        self.h.cp_image_id = self.cp_image_id

    def register(self, r: web.RouteTableDef) -> None:
        """Its routes on r, in the order they match in."""
        r.get(API + "/catalog")(self.catalog)
        r.get(API + "/blueprints")(self.list_blueprints)
        r.get(API + "/blueprints/{name}")(self.get_blueprint)
        r.get(API + "/wjtest-files/{rel:.+}")(self.wjtest_file)
        r.get(API + "/toolsets")(self.list_toolsets)
        r.get(API + "/toolsets/bundle")(self.toolsets_bundle)
        r.get(API + "/toolsets/own")(self.own_toolsets)
        r.get(API + "/toolsets/{id}")(self.get_toolset)
        r.put(API + "/toolsets/{id}")(self.save_toolset)
        r.post(API + "/toolsets/{id}/review")(self.review_toolset)
        r.delete(API + "/toolsets/{id}")(self.delete_toolset)
        r.post(API + "/blueprints/preview")(self.preview_blueprint)
        r.get(API + "/blueprints/{name}/files/{path:.+}")(self.blueprint_file)
        r.put(API + "/blueprints/{name}")(self.save_blueprint)
        r.delete(API + "/blueprints/{name}")(self.delete_blueprint)
        r.get(API + "/blueprints/{name}/texts")(self.blueprint_texts)
        r.put(API + "/blueprints/{name}/texts")(self.save_blueprint_texts)
        r.post(API + "/blueprints/{name}/copy")(self.copy_blueprint)
        r.get(API + "/blueprints/{name}/export")(self.export_blueprint)
        r.post(API + "/blueprints/import")(self.import_blueprints)
        r.post(API + "/blueprints/import/{id}/save")(self.save_import)
        r.post(API + "/blueprints/{name}/updates")(self.blueprint_updates)
        r.post(API + "/blueprints/{name}/verify")(self.verify_blueprint)
        r.post(API + "/blueprints/container-source")(self.container_source)
        r.post(API + "/blueprints/inspect")(self.inspect_source)
        r.post(API + "/blueprints/custom")(self.custom_blueprint)
        r.post(API + "/blueprints/source")(self.check_source)
        r.get(API + "/machines")(self.list_machines)
        r.post(API + "/machines")(self.add_machine)
        r.post(API + "/machines/from-iso")(self.machine_from_iso)
        r.delete(API + "/machines/leftover/{name}")(self.remove_leftover_machine)
        r.delete(API + "/machines/{name}")(self.remove_machine)
        r.get(API + "/layers")(self.list_layers)
        r.delete(API + "/layers/{guest}/{key}")(self.delete_layer)
        r.delete(API + "/layers/{guest}/{key}/hold")(self.cancel_layer_build)
        r.delete(API + "/layers/{guest}/{key}/on")(self.delete_on_layer)
        r.get(API + "/layers/{guest}/{key}/hold")(self.layer_hold)


    # -- machines and layers --
    async def catalog(self, request):
        return web.json_response(machines.catalog())

    # -- blueprints --
    def cp_image_id(self, e: str, ref: str) -> str:
        from ...providers import container as cp
        return cp.image_id(e, ref)

    def blueprint_users(self) -> dict[str, list[str]]:
        """{blueprint: the machines made from it or from a blueprint extending it}."""
        from ...catalog import blueprints
        out: dict[str, list[str]] = {}
        for mname, (defn, _) in machines.definitions().items():
            frm = defn.get("from")
            if frm and blueprints.find(frm):
                with contextlib.suppress(ui.Fatal):
                    for bname in blueprints.load(frm).chain:
                        out.setdefault(bname, []).append(mname)
        # Container targets with images built (their blueprint, and what it extends): one listing.
        e = util.engine()
        built = set()
        if e:
            r = subprocess.run([e, "images", "--format", "{{.Repository}}:{{.Tag}}"], capture_output=True, text=True, timeout=30)
            built = {ln.rsplit(":", 1)[0] for ln in r.stdout.splitlines() if ln.endswith(":latest")}
        for t in CONTAINER_TARGETS:
            if f"wjtest-{t}" in built:
                with contextlib.suppress(ui.Fatal):
                    for bname in blueprints.load(t).chain:
                        out.setdefault(bname, []).append(f"container {t}")
        return out

    def blueprint_summary(self, bp, users: dict) -> dict:
        from ...catalog import blueprints
        m = bp.manifest
        return {"name": bp.name, "builtin": bp.builtin, "extends": bp.extends, "chain": bp.chain,
                "version": bp.version, "description": m.get("blueprint", {}).get("description", ""),
                "extra": bool(m.get("blueprint", {}).get("extra")),
                "source": m.get("source", {}), "access": m.get("access", {}).get("kind", "cloud-init"),
                "system": m.get("system", {}), "desktops": list(m.get("desktops") or {}),
                "verified": m.get("verified", {}), "used_by": users.get(bp.name, []), "dir": str(bp.dir),
                "hash": bp.content_hash()[:16], "files": sorted(bp.files), "has_errors": False,
                "kind": "container" if bp.kind == "container" else blueprints.entry(bp).get("install"),
                "target": bp.kind, "needs": bp.needs, "origin": bp.own.get("origin", {}),
                "verification": blueprints.verification(bp), "abstract": bp.abstract}

    def blueprint_preview(self, bp, desktop: str) -> dict:
        """What building a machine from it with that desktop would send and run: the settings,
        the user-data (cloud-init), the base script and the hooks."""
        from ...catalog import blueprints
        from ...providers import qemu
        if bp.kind == "container":
            from ...providers import container as cp
            return {"dockerfile": cp.base_dockerfile(bp.name),
                    "dockerfile_from": bp.file_owner.get("Dockerfile", "generated by wjtest"),
                    "setup_dockerfile": (PACKAGE_DIR / "recipes" / "docker" / "common" / "setup.Dockerfile").read_text(),
                    "setup_files": [rel for rel, _ in cp._setup_files(bp.name)],
                    "dockerfile_problems": cp.check_dockerfile(cp.base_dockerfile(bp.name)) if "Dockerfile" in bp.files else [],
                    "needs": bp.needs, "unmet": blueprints.unmet(bp)}
        defn = {"from": bp.name, **({"desktop": desktop} if desktop else {})}
        conf = {**guests.DEFAULTS, **machines.settings(f"{bp.name}-preview", defn)}
        g = guests.Guest(f"{bp.name}-{desktop}" if desktop else bp.name, conf, self.d.layout)
        vm = qemu.VM(g, self.d.layout)
        out = {"settings": {k: v for k, v in sorted(conf.items()) if k.startswith("GUEST_")},
               "base_script": vm.base_script(bp).decode(errors="replace"),
               "base_script_from": bp.file_owner.get("base.sh", "wjtest"),
               "staged": [{"path": p, "bytes": len(data)} for p, _, data in vm.blueprint_files(bp, preview=True)],
               "needs": bp.needs, "unmet": blueprints.unmet(bp)}
        if conf.get("GUEST_OS", "linux") != "windows":
            out["user_data"] = vm.user_data(preview=True)
            out["writes"] = written_files(vm, bp, out["user_data"])
            # Its files by name, not as base64 (each is in writes, decoded).
            out["user_data_shown"] = re.sub(r"encoding: b64, content: ([A-Za-z0-9+/=]+)",
                                            lambda m: f"encoding: b64, content: <{len(base64.b64decode(m.group(1)))} bytes: above>",
                                            out["user_data"])
        return out

    async def list_blueprints(self, request):
        from ...catalog import blueprints

        def go():
            users = self.blueprint_users()
            out = []
            for name in blueprints.names():
                try:
                    out.append(self.blueprint_summary(blueprints.load(name), users))
                except ui.Fatal as e:
                    out.append({"name": name, "has_errors": True, "error": str(e)})
            return out
        return web.json_response(await self.loop_run().run_in_executor(None, go))

    async def get_blueprint(self, request):
        """A blueprint: its own manifest, the resolved one, its files (and which blueprint each
        comes from), who uses it, and (?desktop=) the preview of a build."""
        from ...catalog import blueprints
        name, desktop = request.match_info["name"], request.query.get("desktop", "")

        def go():
            bp = blueprints.load(name)
            out = {**self.blueprint_summary(bp, self.blueprint_users()), "own": bp.own, "manifest": bp.manifest,
                   "file_owner": bp.file_owner, "wjtest_files": wjtest_files(bp)}
            if bp.abstract:
                return out                 # a family: its versions are built, not it
            if desktop or not bp.manifest.get("desktops") or bp.kind == "container":
                if desktop and desktop != machines.CONSOLE and desktop not in (bp.manifest.get("desktops") or {}):
                    raise web.HTTPNotFound(text=f"{name} has no desktop {desktop}")
                out["preview"] = self.blueprint_preview(bp, desktop)
            return out
        return web.json_response(await self.loop_run().run_in_executor(None, go))

    async def wjtest_file(self, request):
        """One of wjtest's own files a build uses (the Files tab's read-only part): under
        recipes/, not a blueprint's."""
        root = (PACKAGE_DIR / "recipes").resolve()
        p = (root / request.match_info["rel"]).resolve()
        if not p.is_relative_to(root) or p.is_relative_to(root / "blueprints") or not p.is_file():
            raise web.HTTPNotFound(text="not one of wjtest's files")
        return web.Response(text=p.read_text(errors="replace"))

    async def list_toolsets(self, request):
        """The toolsets an environment can have (recipes/toolsets.toml), in a container, a VM or
        on a computer (the conda families): ?family= says each one's packages there (null: not
        available) and what it lacks there."""
        from ... import toolsets
        fam = request.query.get("family") or None
        if fam and fam not in (*toolsets.ALL_FAMILIES, *toolsets.CONDA):
            raise web.HTTPBadRequest(text=f"family: one of {', '.join((*toolsets.ALL_FAMILIES, *toolsets.CONDA))}")
        # As this computer builds them: a tool another architecture's only is said to be so.
        arch = await self.loop_run().run_in_executor(None, toolsets.build_arch)
        return web.json_response(toolsets.listing(fam, request.query.get("distro", ""), arch))

    async def toolsets_bundle(self, request):
        """?ids=a,b: the toolsets of this computer's own among them (and what they require), as a
        request to another computer brings them (usertoolsets.bundle: {id: {entry, scripts,
        digest}}); {} when there are none. This computer's own user's: refused (409) for one not
        reviewed yet."""
        from ... import usertoolsets
        c = caller(request)
        if c.remote or c.device:
            raise web.HTTPForbidden(text="this computer's own toolsets: for its own user")
        ids = [x for x in request.query.get("ids", "").split(",") if x]
        try:
            return web.json_response(await self.loop_run().run_in_executor(None, usertoolsets.bundle, ids))
        except ui.Fatal as e:
            raise Refused(str(e)) from None

    def _toolset_user(self, request, what: str) -> None:
        """This computer's own toolsets are changed by its own user, here: not from another
        computer, a paired device or an AI agent (a toolset's script runs here as that user)."""
        c = caller(request)
        if c.remote or c.device:
            raise web.HTTPForbidden(text="this computer's own toolsets: changed on this computer, by its user")
        if agent := CLIENT.get().get("agent"):
            raise web.HTTPForbidden(text=f"{what} is the user's to do, not an AI agent's ({str(agent).split(':')[0]}): "
                                         "a toolset's script runs on this computer as its user",
                                     headers={"X-Wjtest-Code": "refused"})

    async def own_toolsets(self, request):
        """This computer's own toolsets: [{id, label, group, review} or {id, error}]."""
        from ... import usertoolsets
        return web.json_response(await self.loop_run().run_in_executor(None, usertoolsets.page, self.d.layout))

    async def get_toolset(self, request):
        """A toolset as the Toolsets page shows it (usertoolsets.detail)."""
        from ... import usertoolsets
        tid = request.match_info["id"]
        got = await self.loop_run().run_in_executor(None, usertoolsets.detail, tid, self.d.layout)
        if got is None:
            raise web.HTTPNotFound(text=f"no toolset {tid}")
        return web.json_response(got)

    async def save_toolset(self, request):
        """{toml, scripts: {name: text}, new}: one of this computer's own toolsets made or changed
        (usertoolsets.save; 422 says what's wrong). It's reviewed before it's built here."""
        from ... import usertoolsets
        tid = request.match_info["id"]
        self._toolset_user(request, "changing a toolset")
        body = await request.json()
        scripts = body.get("scripts") or {}
        if not isinstance(body.get("toml"), str) or not isinstance(scripts, dict) or not all(isinstance(v, str) for v in scripts.values()):
            raise web.HTTPBadRequest(text="{toml: its keys as TOML, scripts: {name: text}}")
        try:
            await self.loop_run().run_in_executor(None, usertoolsets.save, tid, body["toml"], scripts, bool(body.get("new")))
        except ValueError as e:
            raise web.HTTPUnprocessableEntity(text=str(e)) from None
        return web.json_response(await self.loop_run().run_in_executor(None, usertoolsets.detail, tid, self.d.layout))

    async def review_toolset(self, request):
        """{digest}: one of this computer's own toolsets accepted as it was shown (409 when it
        changed since: shown again)."""
        from ... import usertoolsets
        tid = request.match_info["id"]
        self._toolset_user(request, "accepting a toolset")
        body = await request.json()
        if tid not in usertoolsets.own()[0]:
            raise web.HTTPNotFound(text=f"no toolset {tid} of this computer's own")
        if body.get("digest") != usertoolsets.digest(tid):
            raise Refused(f"{tid} changed since it was shown: look at it again")
        return web.json_response({"id": tid, "digest": usertoolsets.mark_reviewed(tid, self.d.layout)})

    async def delete_toolset(self, request):
        """One of this computer's own toolsets taken out (its scripts stay in the config's toolsets/)."""
        from ... import usertoolsets
        tid = request.match_info["id"]
        self._toolset_user(request, "removing a toolset")
        try:
            usertoolsets.remove(tid)
        except ValueError as e:
            raise web.HTTPNotFound(text=str(e)) from None
        return web.json_response({"removed": tid})

    async def preview_blueprint(self, request):
        """A container blueprint's base Dockerfile before it's saved: {name, manifest} (a layer
        names what it extends), or {name, text}: an existing blueprint's blueprint.toml as
        edited, with its own files (the Blueprints page's Preview of unsaved edits). 422 with
        why when it wouldn't validate."""
        import tomllib

        from ...catalog import blueprints
        from ...providers import container as cp
        body = await request.json()
        name, manifest = str(body.get("name") or "preview"), body.get("manifest") or {}
        if not blueprints.NAME_RE.match(name):
            name = "preview"

        def go():
            own = manifest
            if "text" in body:
                try:
                    own = tomllib.loads(str(body["text"]))
                except tomllib.TOMLDecodeError as e:
                    raise ui.Fatal(f"blueprint.toml isn't valid TOML: {e}") from None
            bp = blueprints.unsaved(name, own, own_files="text" in body)
            if bp.kind != "container":
                raise ui.Fatal("only a container blueprint has a Dockerfile to preview")
            return {"dockerfile": cp.base_dockerfile(name, bp)}
        try:
            return web.json_response(await self.loop_run().run_in_executor(None, go))
        except ui.Fatal as e:
            raise web.HTTPUnprocessableEntity(text=str(e)) from None

    async def blueprint_file(self, request):
        from ...catalog import blueprints
        bp = await self.loop_run().run_in_executor(None, blueprints.load, request.match_info["name"])
        f = bp.files.get(request.match_info["path"])
        if not f:
            raise web.HTTPNotFound(text=f"{bp.name} has no file {request.match_info['path']}")
        return web.Response(text=f.read_text(errors="replace"), headers={"Cache-Control": "no-store"})

    async def save_blueprint(self, request):
        """Saves a user blueprint: {manifest, files: {path: text | null}}. A layer names what it
        extends in manifest.blueprint.extends and carries only what differs."""
        self.need_admin(request)
        from ...catalog import blueprints
        body = await request.json()
        name = request.match_info["name"]
        files = {str(k): (None if v is None else str(v)) for k, v in (body.get("files") or {}).items()}
        path = await self.loop_run().run_in_executor(None, lambda: blueprints.save(name, body.get("manifest") or {}, files))
        self.d._emit("blueprint", {"event": "saved", "name": name})
        return web.json_response({"name": name, "dir": str(path)})

    async def delete_blueprint(self, request):
        self.need_admin(request)
        from ...catalog import blueprints
        name = request.match_info["name"]
        users = (await self.loop_run().run_in_executor(None, self.blueprint_users)).get(name)
        if users:
            raise Refused(f"{', '.join(users)} {'is' if len(users) == 1 else 'are'} made from {name}"
                          " (remove those first)")
        path = await self.loop_run().run_in_executor(None, blueprints.delete, name)
        self.d._emit("blueprint", {"event": "deleted", "name": name})
        return web.json_response({"deleted": name, "dir": str(path)})

    def import_dir(self, iid: str) -> Path:
        if not re.fullmatch(r"[0-9a-f]{16}", iid):
            raise web.HTTPNotFound(text="no such import")
        p = self.d.layout.state / "blueprint-imports" / iid
        if not p.is_dir():
            raise web.HTTPNotFound(text="that import is gone (start it again)")
        return p

    async def blueprint_texts(self, request):
        """Its own files as text (?snap=<a previous save>), and the resolved manifest of what it
        extends (for the diffs)."""
        from ...catalog import blueprints
        name, snap = request.match_info["name"], request.query.get("snap", "")

        def go():
            bp = blueprints.load(name)
            out = {"name": name, "texts": blueprints.history_texts(name, snap) if snap else blueprints.texts(bp),
                   "history": [] if bp.builtin else blueprints.history(name)}
            def values(m: dict) -> str:   # to compare: without its own name and what it extends
                return blueprints.dumps({**m, "blueprint": {k: v for k, v in m.get("blueprint", {}).items()
                                                            if k not in ("name", "extends")}})
            if bp.extends:
                parent = blueprints.load(bp.extends)
                out["parent"] = {"name": parent.name, "manifest": values(parent.manifest),
                                 # Its [system] as values (the Tools tab: what it has already).
                                 "system": parent.manifest.get("system", {}),
                                 "files": {rel: p.read_text(errors="replace") for rel, p in parent.files.items()}}
                out["resolved_values"] = values(bp.manifest)
            out["resolved"] = blueprints.dumps(bp.manifest)
            out["builtin"] = bp.builtin
            return out
        return web.json_response(await self.loop_run().run_in_executor(None, go))

    async def save_blueprint_texts(self, request):
        """Saves a blueprint from its files as text: {texts: {"blueprint.toml": ..., path: text |
        null}} (the page's editor)."""
        self.need_admin(request)
        import tomllib

        from ...catalog import blueprints
        body = await request.json()
        texts = dict(body.get("texts") or {})
        try:
            manifest = tomllib.loads(texts.pop("blueprint.toml", "") or "")
        except tomllib.TOMLDecodeError as e:
            raise Refused(f"blueprint.toml: {e}") from None
        name = request.match_info["name"]
        path = await self.loop_run().run_in_executor(None, lambda: blueprints.save(name, manifest, texts))
        self.d._emit("blueprint", {"event": "saved", "name": name})
        return web.json_response({"name": name, "dir": str(path)})

    async def copy_blueprint(self, request):
        """{to, layer}: a layer on it (only what will differ, none yet), or a copy of all of it."""
        self.need_admin(request)
        from ...catalog import blueprints
        body = await request.json()
        name, to = request.match_info["name"], str(body.get("to") or "")

        def go():
            bp = blueprints.load(name)
            if blueprints.find(to):
                raise Refused(f"there is a blueprint {to} already")
            if body.get("layer", True):
                return blueprints.save(to, {"blueprint": {"extends": name, "version": "1"}}, replace=False)
            man = blueprints.merge(bp.manifest, {"blueprint": {"version": "1", "description":
                                                 bp.manifest.get("blueprint", {}).get("description", "") + " (a copy)"}})
            man["blueprint"].pop("extends", None)
            man.pop("verified", None)
            man.pop("origin", None)
            return blueprints.save(to, man, {rel: p.read_text() for rel, p in bp.files.items()}, replace=False)
        path = await self.loop_run().run_in_executor(None, go)
        self.d._emit("blueprint", {"event": "saved", "name": to})
        return web.json_response({"name": to, "dir": str(path)})

    async def export_blueprint(self, request):
        from ...catalog import blueprints

        def go():
            with tempfile.TemporaryDirectory() as tmp:
                out = blueprints.export(request.match_info["name"], Path(tmp))
                return out.name, out.read_bytes()
        fname, data = await self.loop_run().run_in_executor(None, go)
        return web.Response(body=data, content_type="application/gzip",
                            headers={"Content-Disposition": f'attachment; filename="{fname}"', "Cache-Control": "no-store"})

    async def import_blueprints(self, request):
        """Stages an import for its review: {source: url | git-url[#path]} or {upload: base64 of a
        .wjbp.tar.gz, filename}. Nothing is saved, nothing is run."""
        self.need_admin(request)
        import base64
        import secrets as _secrets

        from ...catalog import blueprints
        body = await request.json()

        def go():
            iid = _secrets.token_hex(8)
            stage = self.d.layout.state / "blueprint-imports" / iid
            stage.mkdir(parents=True)
            # Old staged imports go (a day).
            for old in stage.parent.iterdir():
                if old != stage and time.time() - old.stat().st_mtime > 86400:
                    shutil.rmtree(old, ignore_errors=True)
            try:
                if body.get("upload"):
                    data = base64.b64decode(body["upload"])
                    if len(data) > blueprints.MAX_IMPORT_BYTES:
                        raise Refused("that file is too big for a blueprint")
                    arch = stage / ".upload.tar.gz"
                    arch.write_bytes(data)
                    origin = f"upload:{Path(str(body.get('filename') or 'upload')).name}"
                    dirs = blueprints.unpack(arch, stage / "in")
                    arch.unlink()
                else:
                    origin = str(body.get("source") or "").strip()
                    if origin.startswith("/") or not origin:
                        raise Refused("import from a URL or a git repository here (a file: upload it)")
                    dirs = blueprints.fetch(origin, stage / "in")
            except (ui.Fatal, Refused):
                shutil.rmtree(stage, ignore_errors=True)
                raise
            (stage / "origin").write_text(origin)
            if not dirs:
                shutil.rmtree(stage, ignore_errors=True)
                raise Refused(f"no blueprint in {origin}")
            return {"id": iid, "origin": origin, "blueprints": [blueprints.review(x) for x in dirs]}
        return web.json_response(await self.loop_run().run_in_executor(None, go))

    async def save_import(self, request):
        """{dir, name}: one reviewed blueprint of a staged import saved as the user's."""
        self.need_admin(request)
        from ...catalog import blueprints
        stage = self.import_dir(request.match_info["id"])
        body = await request.json()
        sub, name = str(body.get("dir") or ""), str(body.get("name") or "")
        src = stage / "in" / sub
        if not sub or "/" in sub or not (src / "blueprint.toml").is_file():
            raise web.HTTPNotFound(text=f"no {sub} in that import")
        origin = (stage / "origin").read_text()
        path = await pools.long(blueprints.save_import, src, name, origin)
        self.d._emit("blueprint", {"event": "saved", "name": name})
        return web.json_response({"name": name, "dir": str(path)})

    async def blueprint_updates(self, request):
        """Fetches an imported blueprint's origin again into a staged import, for the same review
        (with what changed); {changed: false} when it's the same."""
        self.need_admin(request)
        import secrets as _secrets

        from ...catalog import blueprints
        name = request.match_info["name"]

        def go():
            bp = blueprints.load(name)
            origin = bp.own.get("origin", {}).get("from", "")
            if not origin or origin.startswith("upload:"):
                raise Refused(f"{name} came from {origin or 'nowhere'}: nothing to check")
            iid = _secrets.token_hex(8)
            stage = self.d.layout.state / "blueprint-imports" / iid
            dirs = blueprints.fetch(origin, stage / "in")
            (stage / "origin").write_text(origin)
            rvs = [blueprints.review(x) for x in dirs]
            rv = next((r for r in rvs if r["name"] == name), rvs[0] if len(rvs) == 1 else None)
            if not rv:
                raise Refused(f"{origin} no longer has {name}")
            if rv["hash"] == bp.own.get("origin", {}).get("hash"):
                shutil.rmtree(stage, ignore_errors=True)
                return {"changed": False, "version": rv["version"]}
            return {"changed": True, "id": iid, "origin": origin, "blueprints": [rv], "current": blueprints.texts(bp),
                    "current_version": bp.version}
        return web.json_response(await self.loop_run().run_in_executor(None, go))

    async def verify_blueprint(self, request):
        self.need_admin(request)
        body = await request.json() if request.can_read_body else {}
        argv = ["blueprint", "verify", request.match_info["name"]] + (["--desktop", body["desktop"]] if body.get("desktop") else [])
        c = caller(request)
        job = self.d.submit_command(argv, None, {}, user=c.user, remote=c.remote)
        return web.json_response(job)

    async def container_source(self, request):
        """{image}: pulls it and reads its /etc/os-release (in the image, no network): the family
        and the distribution, for a container blueprint made from one's own image."""
        self.need_admin(request)
        body = await request.json()
        from ...catalog import blueprints
        image = str(body.get("image") or "").strip()
        if not blueprints.IMAGE_RE.match(image):
            raise Refused(f"'{image}' is not an image reference (like ubuntu:22.04)")

        from ...containers import imagerefs
        typed, image = image, imagerefs.full(image)   # docker.io/library/ubuntu:22.04: Podman reads it too

        def go():
            e = util.need_engine()
            err = imagerefs.pull(e, image)
            if err:
                raise Refused(err)
            r = subprocess.run([e, "run", "--rm", "--network", "none", "--entrypoint", "cat", image, "/etc/os-release"],
                               capture_output=True, text=True, timeout=120)
            osr = dict(re.findall(r'^([A-Z_]+)="?([^"\n]*)"?$', r.stdout, re.M))
            like = f"{osr.get('ID', '')} {osr.get('ID_LIKE', '')}"
            fam = ("apt" if re.search(r"\b(debian|ubuntu)\b", like) else
                   "dnf" if re.search(r"\b(fedora|rhel|centos)\b", like) else
                   "zypper" if re.search(r"\b(suse|opensuse|opensuse-leap|opensuse-tumbleweed|sles)\b", like) else
                   "pacman" if re.search(r"\b(arch|archlinux)\b", like) else
                   "apk" if re.search(r"\balpine\b", like) else "")
            return {"image": image, "typed": typed, "family": fam, "distro": f"{osr.get('ID', '')}-{osr.get('VERSION_ID', '')}".strip("-"),
                    "name": osr.get("PRETTY_NAME", ""), "digest": imagerefs.digest_of(e, image),
                    "supported": bool(fam)}
        return web.json_response(await self.loop_run().run_in_executor(None, go))

    def fetch_source(self, url: str, path: str) -> tuple[Path, dict]:
        """A source as a local file: a file on the node, or a URL downloaded into downloads/."""
        if path:
            f = Path(path)
            if not path.startswith("/") or not f.is_file():
                raise Refused(f"no file {path} on this node")
            return f, {"file": str(f)}
        if not re.match(r"^https?://", url):
            raise Refused("a source is an http(s) URL or an absolute path on this node")
        name = Path(url.split("?", 1)[0]).name
        if not name or not re.fullmatch(r"[A-Za-z0-9._+-]+", name):
            raise Refused(f"can't name a download after {url}")
        f = self.d.layout.downloads / name
        if not f.exists():
            self.d.layout.downloads.mkdir(parents=True, exist_ok=True)
            part = f.with_name(f.name + ".part")
            if not util.curl(url, part):
                part.unlink(missing_ok=True)
                raise Refused(f"couldn't download {url}")
            part.rename(f)
        return f, {"url": url}

    async def inspect_source(self, request):
        """{url | file}: looks inside an image (downloading it into downloads/ first: minutes for
        a big one), says what it is, and suggests a blueprint for it."""
        self.need_admin(request)
        from ...catalog import blueprints
        body = await request.json()
        if str(body.get("file") or "").strip():
            self.node_path(request, str(body["file"]))

        def go():
            try:
                f, src = self.fetch_source(str(body.get("url") or "").strip(), str(body.get("file") or "").strip())
            except ui.Fatal as e:
                if "cancelled" in str(e):
                    return {"cancelled": True}      # the user's Cancel: not an error
                raise
            from ...providers import qemu
            sha = disktree.sha256_file(f)
            base = {"source": {**src, "sha256": sha}, "size": f.stat().st_size, "image": f.name}
            if f.suffix.lower() == ".iso" or qemu._is_iso(f):
                # An installer: nothing installed to look at. A blank disk booting it, installed by
                # hand at one's own pace; wjtest tools installed later (Install wjtest tools), or never.
                # Short enough for the machine's name too (<name>-console, up to 48 characters).
                stem = re.sub(r"[^a-z0-9.-]+", "-", f.stem.lower()).strip("-.")[:32].strip("-.") or "custom"
                return {**base, "iso": True, "source_kind": "iso", "access": "none", "family": "",
                        "firmware": qemu.iso_firmware(f), "system": {}, "closest": "", "name": stem,
                        "description": f.stem, "known_manager": False}
            disk = qemu.prepare_disk_source(f)
            found = blueprints.inspect_image(disk)
            fw = qemu.guess_firmware(disk)
            return {**found, **base, "source_kind": "disk" if disk.suffix not in (".qcow2", ".img") or disk != f else "cloud-image",
                    "access": "cloud-init" if found.get("cloud_init") else "bootstrap", "firmware": fw}
        return web.json_response(await self.loop_run().run_in_executor(None, go))

    async def custom_blueprint(self, request):
        """{name, source: {url | file, sha256}, description, system, closest}: one's own image as a
        blueprint (a copy, with the closest built-in's desktops for apt and dnf)."""
        self.need_admin(request)
        from ...catalog import blueprints
        body = await request.json()
        name = str(body.get("name") or "")
        src = {k: v for k, v in (body.get("source") or {}).items() if k in ("url", "file", "sha256") and v}

        def go():
            found = blueprints.find(name)
            if found:
                # One of the user's from the same image (an earlier try): used again, not refused.
                d_, builtin = found
                old = {} if builtin else blueprints._read(d_ / "blueprint.toml").get("source", {})
                if not builtin and any(src.get(k) and old.get(k) == src[k] for k in ("url", "file")):
                    return d_, True
                raise Refused(f"there is a blueprint {name} already, from another image (Blueprints page): "
                              "give this one another name")
            return blueprints.save(name, blueprints.custom_manifest(name, src, body), replace=False), False
        path, reused = await self.loop_run().run_in_executor(None, go)
        if not reused:
            self.d._emit("blueprint", {"event": "saved", "name": name})
        return web.json_response({"name": name, "dir": str(path), "reused": reused})

    async def check_source(self, request):
        """Checks a source before it's saved: {url} (reachable, its size; its sha256 when the
        file is in downloads already) or {file} (a disk on the node: its size, format, sha256)."""
        self.need_admin(request)
        body = await request.json()
        if str(body.get("file") or "").strip():
            self.node_path(request, str(body["file"]))

        def go():
            url, path = str(body.get("url") or "").strip(), str(body.get("file") or "").strip()
            if path:
                f = Path(path)
                if not path.startswith("/") or not f.is_file():
                    raise Refused(f"no file {path} on this node")
                info = subprocess.run([util.need_qemu_img(), "info", "--output=json", str(f)], capture_output=True,
                                      text=True, timeout=60)
                fmt = json.loads(info.stdout).get("format", "") if info.returncode == 0 else ""
                return {"file": str(f), "name": f.name, "size": f.stat().st_size, "format": fmt,
                        "sha256": disktree.sha256_file(f)}
            if not re.match(r"^https?://", url):
                raise Refused("a source is an http(s) URL or an absolute path on this node")
            import urllib.request
            req = urllib.request.Request(url, method="HEAD")
            try:
                with urllib.request.urlopen(req, timeout=30) as r:
                    size = int(r.headers.get("Content-Length") or 0)
                    final = r.geturl()
            except Exception as e:  # noqa: BLE001 - what the server said
                raise Refused(f"{url}: {e}") from None
            name = Path(final.split("?", 1)[0]).name or Path(url.split("?", 1)[0]).name
            here = self.d.layout.downloads / name
            return {"url": url, "name": name, "size": size,
                    "sha256": disktree.sha256_file(here) if here.is_file() and (not size or here.stat().st_size == size) else "",
                    "in_downloads": here.is_file()}
        return web.json_response(await self.loop_run().run_in_executor(None, go))

    async def list_machines(self, request):
        defs = machines.definitions()
        out = []
        for name in sorted(defs):
            g = self.d._guest(name)
            out.append({"name": name, "desc": g.desc, "catalog": g["GUEST_CATALOG"], "desktop": g["GUEST_DESKTOP_NAME"],
                        "file": str(defs[name][1]), "built": g.usable(), "physical": g.physical,
                        "builtin": False})
        return web.json_response(out)

    async def add_machine(self, request):
        c = self.need_admin(request)
        body = await request.json()
        size = machine_sizes(body)
        env, alias = str(body.get("env") or ""), str(body.get("alias") or "").strip()
        from ...catalog import aliases
        from ...containers import envs
        try:
            # What could be refused, before the machine is there.
            if env:
                self.node_only(request)
                if env not in envs.user_envs():
                    raise Refused(f"no environment {env} on this computer")
            if alias:
                aliases.check_name(alias.lower())
                agent = CLIENT.get().get("agent")
                if agent and alias.lower() in {**aliases.table(), **aliases.layer_aliases()} \
                        and not self.d.agent_owns(agent, f"alias:{alias.lower()}") and not agents.allowed(self.d.layout, "change"):
                    raise agents.refuse(agent, "change", f"changing the alias {alias}")
            name, path = machines.add(str(body.get("from", "")), desktop=body.get("desktop") or None,
                                      name=body.get("name") or None, arch=body.get("arch") or None,
                                      made_by=str(body.get("made_by") or ""), **size)
            if env:
                envs.place(env, f"vm:{name}")
            if alias and env:
                aliases.name_env(alias, f"env:{env}@vm:{name}")
            elif alias:
                aliases.set_alias(alias, name)
            if body.get("aliases"):
                for n in body["aliases"] if isinstance(body["aliases"], list) else [str(body["aliases"])]:
                    aliases.set_alias(str(n), name)
        except agents.NotAllowed:
            raise
        except ui.Fatal as e:
            raise Refused(str(e)) from None
        self.d.agent_made(f"machine:{name}", *([f"alias:{alias.lower()}"] if alias else []))
        self.d._emit("machine", {"event": "added", "name": name})

        def then(job: dict) -> None:
            # Its environment, once the machine is there.
            if job.get("state") == "done":
                with contextlib.suppress(Refused):
                    self.d.submit_command(["vm", "tools", f"{env}@vm:{name}"], None, {}, user=c.user)
        job = self.d.submit_command(["vm", "create", name], None, {}, after=then if env else None) if body.get("build", True) else None
        from ...catalog import targets as tg
        return web.json_response({"name": name, "file": str(path), "job": job, "same_as": tg.same_as(name)})

    async def machine_from_iso(self, request):
        """A machine from an ISO, to install by hand at one's own pace: {name, iso (a file in
        downloads, a path on the node or an http(s) URL) or source {url | file, sha256} (Look
        inside's), blueprint (its name; the machine's when not given), description, memory, disk
        (4G, 32G), cpus, hardware: modern|compatible, firmware: auto|uefi|bios}. The blueprint
        (the ISO as it is, access none) is made, or used again when one of that name is from the
        same ISO (several machines from one ISO); then the machine, built: a blank disk booting it."""
        self.need_admin(request)
        from ...catalog import blueprints
        body = await request.json()
        name = str(body.get("name") or "").strip()
        if not machines.NAME_RE.match(name):
            raise Refused("the machine's name: lowercase letters, digits, '.' and '-', up to 48 characters")
        bp_name = str(body.get("blueprint") or name).strip()
        if not machines.NAME_RE.match(bp_name):
            raise Refused("the blueprint's name: lowercase letters, digits, '.' and '-', up to 48 characters")
        given = {k: str(v) for k, v in (body.get("source") or {}).items() if k in ("url", "file", "sha256") and v}
        iso = str(body.get("iso") or given.get("url") or given.get("file") or "").strip()
        if re.match(r"^https?://", iso):
            source = {"url": iso}
        elif iso.startswith("/"):
            self.node_path(request, iso)
            source = {"file": iso}
        elif iso and "/" not in iso and not iso.startswith("."):
            source = {"file": str(self.d.layout.downloads / iso)}
        else:
            raise Refused("which ISO? A file in Downloads, a path on this node, or an http(s) address")
        if "file" in source and not Path(source["file"]).is_file():
            raise Refused(f"no file {source['file']} on this node")
        if given.get("sha256") and re.fullmatch(r"[0-9a-f]{64}", given["sha256"]):
            source["sha256"] = given["sha256"]       # pinned: only this exact file
        firmware = str(body.get("firmware") or "auto")
        if firmware not in ("auto", "uefi", "bios"):
            raise Refused("firmware: auto, uefi or bios")
        size = machine_sizes({"memory": "4G", "disk": "32G", "cpus": "2", "hardware": "compatible",
                              **{k: v for k, v in body.items() if v not in (None, "")}})
        hardware = size.pop("hardware")
        if name in machines.names():
            raise Refused(f"there is a machine {name} already: give this one another name")
        system = {"hardware": hardware, **({"firmware": firmware} if firmware != "auto" else {})}
        where = source.get("url") or source.get("file")
        desc = str(body.get("description") or "").strip()[:200] or f"from {os.path.basename(where.split('?', 1)[0])}"

        def go():
            made = False
            found = blueprints.find(bp_name)
            if found:
                d_, builtin = found
                old = {} if builtin else blueprints._read(d_ / "blueprint.toml")
                if builtin or old.get("source", {}).get("kind") != "iso" or \
                        not any(old["source"].get(k) == source.get(k) for k in ("url", "file") if source.get(k)):
                    raise Refused(f"there is a blueprint {bp_name} already, from something else (Blueprints page): "
                                  "give this one another name")
            else:
                blueprints.save(bp_name, blueprints.custom_manifest(bp_name, source, {
                    "description": desc, "source_kind": "iso", "access": "none", "system": system}), replace=False)
                made = True
            try:
                # The machine's own hardware and firmware: a blueprint used again keeps its own.
                extra = {} if made else {"hardware": hardware, **({"firmware": firmware} if firmware != "auto" else {})}
                return machines.add(bp_name, name=name, **size, **extra)[0], made
            except BaseException:
                if made:
                    blueprints.delete(bp_name)       # not half made: a retry makes it anew
                raise
        try:
            _, made = await self.loop_run().run_in_executor(None, go)
        except ui.Fatal as e:
            raise Refused(str(e)) from None
        if made:
            self.d._emit("blueprint", {"event": "saved", "name": bp_name})
        self.d._emit("machine", {"event": "added", "name": name})
        job = self.d.submit_command(["vm", "create", name], None, {}) if body.get("build", True) else None
        return web.json_response({"name": name, "blueprint": bp_name, "reused": not made, "job": job})

    async def remove_leftover_machine(self, request):
        """A left-over machine's disk folders (images, layers, instances of a name no machine
        here has): deleted, unless a VM still runs from them."""
        self.need_admin(request)
        name = request.match_info["name"]
        try:
            removed = await self.loop_run().run_in_executor(None, machines.remove_leftover, self.d.layout, name)
        except ValueError as ex:
            raise web.HTTPNotFound(text=str(ex)) from ex
        except RuntimeError as ex:
            raise Refused(str(ex)) from ex
        self.d._emit("machine", {"event": "removed", "name": name})
        return web.json_response({"removed": removed})

    async def remove_machine(self, request):
        """A machine's definition; with ?images=1 its disks first (images, layers, instances: a
        `vm rm` job), then the definition when that has worked."""
        self.need_admin(request)
        name = request.match_info["name"]
        if name not in machines.names():
            raise web.HTTPNotFound(text=f"no machine {name}")
        g = self.d._guest(name)
        if g.physical:
            if self.d._running(g) or self.d.leases.by_ref(g.name):
                raise Busy(f"{name} is held or leased: release it first")
            await self.loop_run().run_in_executor(None, rmtree_quietly, self.d.layout.instances / name)
            path = machines.remove(name)
            self.d._emit("machine", {"event": "removed", "name": name})
            return web.json_response({"removed": str(path)})
        if disk_dirs(g, self.d.layout):
            if not request.query.get("images"):
                raise Refused(f"{name} has disks: remove it with its disks (or delete its images first)")

            async def after(job: dict) -> None:
                if job.get("state") == "done":
                    machines.remove(name)
                    await asyncio.get_running_loop().run_in_executor(
                        None, rmtree_quietly, self.d.layout.state / f"install-{name}")
                    self.d._emit("machine", {"event": "removed", "name": name})
            return web.json_response(self.d.submit_command(["vm", "rm", name], None, {}, user=caller(request).user, after=after))
        await self.loop_run().run_in_executor(None, rmtree_quietly, self.d.layout.state / f"install-{name}")
        for empty in (g.images_dir, self.d.layout.layers / name, self.d.layout.instances / name):
            with contextlib.suppress(OSError):
                empty.rmdir()                      # only when empty: anything in it, it stays
        path = machines.remove(name)
        if not path:
            raise Refused(f"{name} has no definition of its own to remove")
        self.d._emit("machine", {"event": "removed", "name": name})
        return web.json_response({"removed": str(path)})

    async def list_layers(self, request):
        out = {}
        for name in guests.names():
            g = self.d._guest(name)
            pls = layers.all_layers(self.d.layout, name)
            if pls:
                out[name] = [self.d.layer_info(x, g.image(), g) for x in pls]
        return web.json_response(out)

    async def delete_layer(self, request):
        """A project layer: admins. A saved layer: its owner too (the workbench)."""
        g = self.d._guest(request.match_info["guest"])
        lay = layers.layer_at(self.d.layout, g.name, request.match_info["key"])
        if not lay:
            raise web.HTTPNotFound(text="no such layer")
        c = caller(request)
        if not (c.admin or (lay.kind == "saved" and lay.meta.get("owner") == c.user)):
            raise web.HTTPForbidden(text=f"{lay.key} is {lay.meta.get('owner') or 'a project'}'s")
        if f"layer:{g.name}/{lay.key}" in self.d.holds:
            raise Busy(f"{lay.key} is being built")
        def on_it() -> list[str]:
            return sorted({w for f, ws in layers.users(self.d.layout, g.name).items() if f == lay.disk.resolve() for w in ws})

        # ?with=1: what stands on it goes first (its stopped VMs, project layers; a saved layer
        # on it refuses); an admin's only, as another's VMs may go.
        cascade = request.query.get("with") == "1"
        if cascade and on_it():
            self.need_admin(request)
        events: list[tuple[str, dict]] = []

        def go():
            from ...catalog import vmenvs
            called = vmenvs.aliases_of(g.name, lay.key)
            if called:
                raise Refused(f"{lay.key} is named by {', '.join(called)}: remove or move that alias first (wjtest alias)")
            users = on_it()
            if users and cascade:
                self.d.clear_users(g, users, lay.key, events)
                users = on_it()
            if users:
                raise Refused(f"{lay.key} is in use: {', '.join(users)}")
            self.d.looks.close_under(lay.dir)
            shutil.rmtree(lay.dir)
        try:
            await self.loop_run().run_in_executor(None, go)
        finally:
            for kind, ev in events:
                self.d._emit(kind, ev)
        self.d._storage = None
        self.d._emit("layer", {"event": "deleted", "machine": g.name, "key": lay.key})
        return web.json_response({"deleted": lay.key})


    async def delete_on_layer(self, request):
        """What's built on a layer deleted, the layer kept (Delete what's on it): its project
        layers and stopped VMs, as Delete with them takes them; a saved layer on it, an alias
        naming one, or a VM that can't go refuses, and then nothing goes. Admins."""
        self.need_admin(request)
        g = self.d._guest(request.match_info["guest"])
        lay = layers.layer_at(self.d.layout, g.name, request.match_info["key"])
        if not lay:
            raise web.HTTPNotFound(text="no such layer")
        events: list[tuple[str, dict]] = []

        def mac_vms(keys: set[str]) -> set[str]:
            """VMs on these layers that no backing file names (a macOS VM: instance.json's on)."""
            out, inst = set(), self.d.layout.instances / g.name
            for d in sorted(inst.iterdir()) if inst.is_dir() else []:
                with contextlib.suppress(OSError, ValueError):
                    if json.loads((d / "instance.json").read_text()).get("on") in keys:
                        out.add(f"instance {d.name}")
            return out

        def go() -> list[str]:
            from ...catalog import vmenvs
            on = vmenvs.layers_on(self.d.layout, g.name, lay.key)
            disks = {lay.disk.resolve(), *(y.disk.resolve() for y in on)}
            users = sorted({w for f, ws in layers.users(self.d.layout, g.name).items() if f in disks for w in ws}
                           | {f"layer {y.key}" for y in on} | mac_vms({y.key for y in on}))
            if not users:
                raise Refused(f"nothing is built on {lay.key}")
            called = [a for y in on for a in vmenvs.aliases_of(g.name, y.key)]
            if called:
                raise Refused(f"named by {', '.join(called)}: remove or move those aliases first (wjtest alias)")
            self.d.clear_users(g, users, lay.key, events)
            return users
        try:
            gone = await self.loop_run().run_in_executor(None, go)
        finally:
            for kind, ev in events:
                self.d._emit(kind, ev)
        self.d._storage = None
        return web.json_response({"key": lay.key, "deleted": gone})

    async def cancel_layer_build(self, request):
        """A layer's build under a CLI's hold (wjtest term, lease, check, prepare): its CLI asked to
        stop, as with Ctrl+C (its build VM stopped, what it built kept as <key>.failed)."""
        self.need_admin(request)
        self.node_only(request)
        g = self.d._guest(request.match_info["guest"])
        hk = f"layer:{g.name}/{request.match_info['key']}"
        ws = self.d.hold_sockets.get(hk)
        if not ws or ws.closed:
            raise web.HTTPNotFound(text=f"nothing is building {request.match_info['key']} on {g.name}")
        await ws.send_json({"cancel": caller(request).user})
        return web.json_response({"cancelling": hk})

    async def layer_hold(self, request):
        """A layer's build lock, held by the CLI that builds it (wjtest prepare), with a lease
        for the memory its build machine uses."""
        g = self.d._guest(request.match_info["guest"])
        key = request.match_info["key"]
        if not layers.KEY_RE.match(key):
            raise web.HTTPBadRequest(text="bad layer key")
        c = caller(request)
        ws = web.WebSocketResponse(heartbeat=20)
        await ws.prepare(request)
        # A build on a node runs in a leased instance (lease=0), which has its memory already.
        lease = None
        if request.query.get("lease") != "0":
            lease, ev = self.d.leases.request(f"build:{g.name}/{key}", c.user, mem_mb=self.d._mem(g), idle_s=None,
                                         max_s=None, count_limit=False)
            self.d._lease_events(ev)
        # The layer it goes on (a stack's level below, an environment's under a project's): its row is there.
        on = request.query.get("on") or ""
        if layers.KEY_RE.match(on):
            self.d.building_on[f"{g.name}/{key}"] = on
        try:
            await self.d.hold(ws, f"layer:{g.name}/{key}", f"{g.name}/{key}", request.query.get("label") or "prepare",
                         lease=lease, user=c.user, run=hold_run(request))
        finally:
            self.d.building_on.pop(f"{g.name}/{key}", None)
            if lease:
                self.d._lease_events(self.d.leases.release(lease, "build ended"))
            await ws.close()
        return ws


def wjtest_files(bp) -> list[dict]:
    """wjtest's own files a build from this blueprint uses (its protocol: how wjtest gets in and
    drives the guest), each with what it does: shown read-only in
    the Files tab, changed with wjtest."""
    root = PACKAGE_DIR / "recipes"
    os_ = (bp.manifest.get("system") or {}).get("os", "linux")
    if bp.kind == "container":
        rows = [(p.relative_to(root).as_posix(), "wjtest's setup image: its session, VNC, audio, the checks' tools")
                for d in (root / "docker" / "common", root / "gnome") for p in sorted(d.rglob("*"))
                if p.is_file() and "__pycache__" not in p.parts]
    elif os_ == "macos":
        rows = [("macos/bootstrap.sh", "lets wjtest in: the command Setup Assistant's last steps type ({bootstrap})"),
                ("macos/vsock-relay.pl", "SSH over the VM's virtio socket (bootstrap.sh installs it)"),
                ("setup/macos.sh", "the setup layer, over SSH: automatic login, no sleep, screen lock or updates, Python"),
                ("setup/macos-tcc.sh", "the agent's screen and accessibility permissions")]
    elif os_ == "windows":
        rows = [("setup/windows.ps1", "the setup layer, over SSH: automatic login, no first-run prompts"),
                ("windows/wjtest-session.ps1", "the session script: what runs a test in the desktop"),
                ("windows/wjtest-desktop.ps1", "the session's desktop side"),
                ("windows/wjtest-hidden.vbs", "starts the session without a console window")]
    else:
        rows = ([] if "base.sh" in bp.files else
                [("cloud-init/base.sh", "the base script: repositories, packages, the desktop (a blueprint's base.sh replaces it)")]) + [
            ("setup/linux.sh", "the setup layer, over SSH: the tester's session, automatic login, the checks' tools"),
            ("bootstrap/clipboard.sh", "the packages the screen's clipboard menu uses"),
            ("setup/wjtest-session", "the session script: what runs a test in the desktop"),
            ("setup/wjtest-set-session", "picks X11 or Wayland for the next login"),
            ("setup/wjtest-gnome-extensions", "GNOME Shell's extensions for the checks"),
            ("setup/wjtest-session.desktop", "the session's autostart entry")]
    return [{"rel": rel, "what": what} for rel, what in rows if (root / rel).is_file()]


WJ_ROOT = "/usr/local/share/wjtest-blueprint/"


def written_files(vm, bp, user_data: str) -> list[dict]:
    """What the base build's cloud-init writes into the machine, each decoded with where it
    comes from and where it's changed: the Preview tab lists them (not as base64)."""
    texts = {m.group(1).strip(): (m.group(2), base64.b64decode(m.group(3))) for m in re.finditer(
        r"\{path: ([^,]+), (?:permissions: '([0-7]+)', )?encoding: b64, content: ([A-Za-z0-9+/=]+)\}", user_data)}
    desk = ((bp.manifest.get("desktops") or {}).get(vm.g["GUEST_DESKTOP_NAME"]) or {}).get("script", "")
    own_base = "base.sh" in bp.files
    out = []
    for path, (mode, data) in texts.items():
        src = {"what": "", "rel": "", "tab": "", "add": ""}
        rel = path[len(WJ_ROOT):] if path.startswith(WJ_ROOT) else ""
        if path == "/usr/local/share/wjtest/guest.env":
            src.update(what="wjtest's settings for the machine (the GUEST_* above): from the blueprint's values "
                            "and the machine's definition", tab="values")
        elif path == "/usr/local/sbin/wjtest-base":
            whose = "the blueprint's base.sh" if own_base else \
                "wjtest's, made from the blueprint's values (repositories, packages, desktop)"
            src.update(what=f"the base script, which cloud-init runs once: {whose}",
                       rel="base.sh" if own_base else "", add="" if own_base else "base.sh")
        elif rel == "blueprint.env":
            src.update(what="the blueprint's name, version and values, for its scripts: from blueprint.toml", rel="blueprint.toml")
        elif rel == "needs.env":
            src.update(what="what it needs (tokens, keys): the values come from the secrets file and are only "
                            "written when it builds; shown here by name")
        elif rel == "desktop.sh":
            src.update(what=f"the chosen desktop's script: {desk}", rel=desk)
        elif rel:
            src.update(what=f"the blueprint's {rel}", rel=rel)
        elif path == "/etc/wjtest-blueprint":
            src.update(what="a stamp: which blueprint, version and desktop the machine was built from (wjtest writes it)")
        try:
            text = data.decode()
        except UnicodeDecodeError:
            text = None
        out.append({"path": path, "mode": mode or "", "bytes": len(data), "text": text, **src})
    return out


def add(r: web.RouteTableDef, d: Daemon, h: Helpers) -> None:
    """Its routes on r, for daemon d (h: make_app's checks, and helpers sections share)."""
    Routes(d, h).register(r)
