"""Container layers and their names, environments."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import secrets
import subprocess
import time
from pathlib import Path

from aiohttp import web

from ... import agents, config, ui, util
from ...providers.container import TARGETS as CONTAINER_TARGETS
from ..leases import CLIENT
from .. import hostscreen, pools
from ..server import API, Daemon, Helpers, Refused, caller, header_name, number, pump



def brought_toolsets(d: Daemon, c, body: dict) -> list[str]:
    """The toolsets another computer's caller brought ({toolsets_defs: usertoolsets.bundle()'s}),
    kept here: their folders. Only from a caller with control of this computer, and while
    [node] toolsets_from_others is on (their scripts run here as this computer's user)."""
    from ... import usertoolsets
    from ..nodesettings import find
    defs = body.get("toolsets_defs")
    if not defs:
        return []
    if not c.remote:
        raise web.HTTPBadRequest(text="toolsets_defs: another computer's; this computer's own are its config's")
    if not c.admin:
        raise web.HTTPForbidden(text=f"toolsets of {c.user}'s own ({', '.join(defs)}): only from a computer with "
                                     f"control of {d.node_name}, as their scripts run here")
    if not find("node.toolsets_from_others").value():
        raise Refused(f"{d.node_name} takes no toolsets from other computers (its Toolsets from other "
                      f"computers setting): {', '.join(defs)}")
    try:
        return usertoolsets.receive(defs, c.user, d.layout)
    except ValueError as e:
        raise web.HTTPBadRequest(text=str(e)) from None

class Routes:
    """This section's routes (handlers as methods), for daemon d; h: make_app's checks, and
    the helpers sections share."""

    def __init__(self, d: Daemon, h: Helpers) -> None:
        self.d, self.h = d, h
        self.need_admin, self.loop_run = self.h.need_admin, self.h.loop_run
        self.CONTAINER_NAME = self.h.CONTAINER_NAME        # named_containers.py's (added before this one)
        self.container_for = self.h.later('container_for')   # named_containers.py's
        self.containers_from = self.h.later('containers_from')   # named_containers.py's
        self.node_only = self.h.later('node_only')   # named_containers.py's

    def register(self, r: web.RouteTableDef) -> None:
        """Its routes on r, in the order they match in."""
        r.get(API + "/aliases")(self.get_aliases)
        r.put(API + "/aliases/{name}")(self.put_alias)
        r.post(API + "/names")(self.name_env)
        r.post(API + "/envs/{name}/places")(self.place_env)
        r.delete(API + "/envs/{name}/places")(self.unplace_env)
        r.post(API + "/envs/{name}/rename")(self.rename_env)
        r.put(API + "/layer-aliases")(self.put_layer_aliases)
        r.delete(API + "/aliases/{name}")(self.delete_alias)
        r.post(API + "/containers/tools")(self.build_tools_layer)
        r.get(API + "/envs/check")(self.check_env)
        r.post(API + "/envs/parse")(self.parse_env)
        r.get(API + "/envs/combinations")(self.env_combinations)
        r.get(API + "/envs")(self.get_envs)
        r.get(API + "/env-places")(self.env_places)
        r.get(API + "/env-rows")(self.env_rows_on)
        r.get(API + "/hostenvs")(self.get_hostenvs)
        r.delete(API + "/hostenvs/{name}")(self.delete_hostenv)
        r.post(API + "/hostenvs")(self.build_hostenv)
        r.get(API + "/hostenvs/options")(self.hostenv_options)
        r.post(API + "/hostenvs/{name}/keep")(self.keep_hostenv)
        r.get(API + "/hostenvs/{name}/ls")(self.hostenv_ls)
        r.get(API + "/hostenvs/{name}/cat")(self.hostenv_cat)
        r.get(API + "/hostenvs/{name}")(self.hostenv_details)       # after /hostenvs/options
        r.get(API + "/host-devices")(self.get_host_devices)
        r.post(API + "/host-devices")(self.start_host_device)
        r.delete(API + "/host-devices/{serial}")(self.stop_host_device)
        r.get(API + "/host-devices/{serial}/screen")(self.host_device_screen)
        r.get(API + "/host-devices/{serial}/audio")(self.host_device_audio)
        r.get(API + "/host-devices/{serial}/screenshot")(self.host_device_screenshot)
        r.delete(API + "/host-devices/kept/{name}")(self.forget_kept_device)
        r.post(API + "/android/open")(self.android_open)
        r.get(API + "/android/targets")(self.android_targets)
        r.get(API + "/android/devices")(self.android_devices)
        r.put(API + "/android/profiles/{id}")(self.put_android_profile)
        r.delete(API + "/android/profiles/{id}")(self.delete_android_profile)
        r.delete(API + "/envs/{name}")(self.delete_env)
        r.put(API + "/envs/{name}")(self.put_env)
        r.post(API + "/containers/tools/preview")(self.preview_tools_layer)
        r.get(API + "/containers/tools/{key}")(self.tools_layer)
        r.post(API + "/containers/tools/{key}/{action:update|rebuild}")(self.tools_layer_action)
        r.delete(API + "/containers/tools/{key}")(self.remove_tools_layer)
        r.post(API + "/docker/containers/{name}/save")(self.save_container_layer)
        r.delete(API + "/docker/layers/{id}")(self.remove_layer_image)
        r.get(API + "/docker/unused-layers")(self.unused_layers)
        r.get(API + "/docker/unused")(self.docker_unused)
        r.post(API + "/docker/unused/clean")(self.docker_clean)
        r.delete(API + "/docker/unused/{id}")(self.docker_unused_delete)
        r.get(API + "/docker/buildcache")(self.docker_build_cache)
        r.post(API + "/docker/buildcache/prune")(self.docker_build_cache_prune)
        r.post(API + "/docker/run")(self.docker_run)
        r.get(API + "/docker/containers/{name}")(self.docker_info)
        r.get(API + "/docker/containers/{name}/vnc")(self.docker_vnc)
        r.get(API + "/docker/containers/{name}/logs")(self.docker_logs)


    # -- container layers and their names --------------------------------------
    async def get_aliases(self, request):
        """The aliases (of targets and machines; of container layers) and their changes."""
        from ...catalog import aliases

        def go():
            return {"aliases": aliases.table(), "layers": aliases.layer_aliases(), "history": aliases.history(limit=300)}
        return web.json_response(await self.loop_run().run_in_executor(None, go))

    async def put_alias(self, request):
        """{value}: a target, a machine, env:<env>@<target>, image:<id> or layer:<machine>/<saved layer>."""
        self.need_admin(request)
        self.node_only(request)
        from ...catalog import aliases
        name, value = request.match_info["name"], str((await request.json()).get("value") or "")
        try:
            await self.loop_run().run_in_executor(None, aliases.set_alias, name, value)
        except ui.Fatal as ex:
            raise Refused(str(ex)) from None
        self.d._emit("container", {"event": "alias", "name": name})
        return web.json_response({"name": name, "value": aliases.current(name)})

    async def name_env(self, request):
        """{name, value: env:<env>@<place>}: the alias of an environment somewhere, given, changed or
        (name "") taken away. {moved}: what the name ran before, when it was somewhere else."""
        self.need_admin(request)
        self.node_only(request)
        from ...catalog import aliases
        body = await request.json()
        name, value = (str(body.get(k) or "") for k in ("name", "value"))
        try:
            moved = await self.loop_run().run_in_executor(None, aliases.name_env, name, value)
        except ui.Fatal as ex:
            raise Refused(str(ex)) from None
        self.d._emit("container", {"event": "alias", "name": name})
        return web.json_response({"name": name, "value": value, "moved": moved})

    async def place_env(self, request):
        """{target}: an environment put on an image or a VM (vm:<machine>); built when asked for."""
        self.need_admin(request)
        self.node_only(request)
        from ...containers import envs
        target = str((await request.json()).get("target") or "")
        try:
            t = await self.loop_run().run_in_executor(None, envs.place, request.match_info["name"], target)
        except (ui.Fatal, ValueError) as ex:
            raise Refused(str(ex)) from None
        self.d._emit("container", {"event": "env", "name": request.match_info["name"]})
        return web.json_response({"name": request.match_info["name"], "target": t})

    async def unplace_env(self, request):
        """?target=: an environment taken off an image or a VM, its alias there too; its image
        (or layer) goes when nothing else needs it. ?image=1: only that goes."""
        self.need_admin(request)
        self.node_only(request)
        from ...containers import envs
        from ...catalog import vmenvs
        name, target = request.match_info["name"], request.query.get("target", "")
        only = request.query.get("image") == "1"

        def go():
            def drop() -> list[str]:
                if not target.startswith("vm:"):
                    return envs.delete_image(util.engine(), name, target)
                m = target.removeprefix("vm:")
                if "/" in m:                               # on a node: its layer there
                    return vmenvs.delete_node_layer(name, target, self.d.layout)
                return [vmenvs.delete_layer(m, name, self.d.layout, busy=lambda k: f"layer:{m}/{k}" in self.d.holds)]
            if only:
                return drop()
            if (name, target) not in envs.placed():
                envs.unplace(name, target)                   # says it isn't there
            gone = []
            if target.startswith("vm:") or util.engine():
                with contextlib.suppress(ui.Fatal):
                    gone = drop()
            envs.unplace(name, target)
            return gone
        try:
            gone = await self.loop_run().run_in_executor(None, go)
        except (ui.Fatal, ValueError) as ex:
            raise Refused(str(ex)) from None
        self.d._emit("container", {"event": "env", "name": name})
        return web.json_response({"name": name, "target": target, "images": gone})

    async def rename_env(self, request):
        """{name}: an environment under another name."""
        self.need_admin(request)
        self.node_only(request)
        from ...containers import envs
        new = str((await request.json()).get("name") or "").strip()
        try:
            await self.loop_run().run_in_executor(None, envs.rename_env, request.match_info["name"], new)
        except ui.Fatal as ex:
            raise Refused(str(ex)) from None
        self.d._emit("container", {"event": "env", "name": new})
        return web.json_response({"name": new})

    async def put_layer_aliases(self, request):
        """{value, names}: the aliases naming a layer made exactly these (the Docker page's edit)."""
        self.need_admin(request)
        self.node_only(request)
        from ...catalog import aliases
        body = await request.json()
        names = body.get("names")
        if not isinstance(names, list) or not all(isinstance(n, str) for n in names):
            raise Refused("names: a list of aliases")
        try:
            out = await self.loop_run().run_in_executor(None, aliases.set_layer_for, str(body.get("value") or ""), names)
        except ui.Fatal as ex:
            raise Refused(str(ex)) from None
        self.d._emit("container", {"event": "alias"})
        return web.json_response({"value": body.get("value"), "names": out})

    async def delete_alias(self, request):
        self.need_admin(request)
        self.node_only(request)
        from ...catalog import aliases
        name = request.match_info["name"]
        try:
            await self.loop_run().run_in_executor(None, aliases.remove, name)
        except ui.Fatal as ex:
            raise Refused(str(ex)) from None
        self.d._emit("container", {"event": "alias", "name": name})
        return web.json_response({"removed": name})

    async def build_tools_layer(self, request):
        """{name, toolsets, packages, env?}: a tools layer on a target (or on what a name
        resolves to), as a job; env keeps the request as this computer's [envs.<env>] named by
        an alias of that name."""
        self.need_admin(request)
        self.node_only(request)
        from ...containers import envs
        from ... import toolsets
        from ...catalog import vmenvs
        body = await request.json()
        name = str(body.get("name") or "")
        ts = [str(x) for x in body.get("toolsets") or []]
        pk = [str(x) for x in body.get("packages") or []]
        bad = [t for t in ts if t not in toolsets.catalog()] + [x for x in pk if not toolsets.PACKAGE_RE.match(x)]
        if not name or bad:
            raise Refused(f"a name and toolsets or packages{(': not ' + ', '.join(bad)) if bad else ''}")
        if not ts and not pk and await self.loop_run().run_in_executor(None, lambda: vmenvs.parse(name, self.d.layout, vm=False)):
            return web.json_response(self.d.submit_command(["vm", "tools", name], None, {}, user=caller(request).user))
        if not ts and not pk:
            # A name that says its tools itself (an environment's alias, <env>@<target>): built as it says.
            r = await self.loop_run().run_in_executor(None, envs.resolve, name)
            if r.kind != "tools":
                raise Refused(f"{name} has no tools of its own: which toolsets?")
        argv = ["container", "tools", name, *ts]
        if pk:
            argv += ["--packages", " ".join(pk)]
        if body.get("env"):
            argv += ["--env", str(body["env"])]
        await self.loop_run().run_in_executor(None, envs.resolve, name)       # an unknown name: refused here, not in a job
        return web.json_response(self.d.submit_command(argv, None, {}, user=caller(request).user))

    async def check_env(self, request):
        """?name=<a, a+b, a@b>&target=<vm:machine | vm:computer/machine | Docker target>: a
        combination's levels, whether each is built there, or why it can't be (Start's Combine…)."""
        if caller(request).remote:
            raise web.HTTPForbidden(text="this computer's environments are its own users'")
        from ...containers import envs
        name = (request.query.get("name") or "").strip()
        if not name:
            raise Refused("name: an environment, a+b or a@b")
        return web.json_response(await self.loop_run().run_in_executor(None, envs.check, name, request.query.get("target") or ""))

    async def env_combinations(self, request):
        """The combinations (a+b, a@b) built on this computer's VMs and Docker images, and their state."""
        if caller(request).remote:
            return web.json_response([])
        from ...containers import envs
        return web.json_response(await self.loop_run().run_in_executor(None, envs.combinations))

    async def get_envs(self, request):
        """This computer's environments ([envs] in config.toml): {name, toolsets, packages,
        aliases: {alias: target}, built: {target: key}, problem}."""
        self.need_admin(request)
        self.node_only(request)
        from ...containers import envs
        out = await self.loop_run().run_in_executor(None, envs.list_envs)
        # Each place's build under way, if any (vm tools / container tools <env>@<place>).
        jobs = [j for j in self.d.store.active_jobs() if j["state"] in ("queued", "running") and (j.get("argv") or [])[1:2] == ["tools"]]
        for x in out:
            for p in x["on"]:
                p["building"] = next((j["id"] for j in jobs if j["argv"][2:3] == [f"{x['name']}@{p['target']}"]
                                      or p["alias"] and j["argv"][2:3] == [p["alias"]]), "")
        return web.json_response(out)

    async def get_hostenvs(self, request):
        """The environments built on this computer itself (hostenvs.py: <env>@host): {name,
        toolsets, built, used, kept, bytes, complete, envs: the named environments it is, in_use,
        devices: the Android devices running from it, kept_devices: its kept devices not running}. A node's to its admins too (computers
        with control), as its containers are."""
        c = self.need_admin(request)
        from ... import hostenvs
        from ...containers import envs
        from ...mobile import android

        def go():
            rows = hostenvs.listing(self.d.layout)
            named: dict[tuple, list[str]] = {}
            for x in envs.list_envs():
                with contextlib.suppress(ValueError, ui.Fatal):
                    named.setdefault(tuple(hostenvs.request(x["name"])["toolsets"]), []).append(x["name"])
            busy = hostenvs.in_use(self.d.layout)
            devs = android.host_devices(self.d.layout)
            running = {d["kept"]: d["serial"] for d in devs if d["kept"]}
            kept = [{**k, "running": running.get(k["name"], ""), "mine": self._holds(c, {"holder": k.get("owner") or ""}),
                 "may_start": self._holds(c, {"holder": k.get("owner") or ""}) or c.admin}
                    for k in android.kept_devices(self.d.layout)]
            return [{**r, "envs": named.get(tuple(r.get("toolsets") or []), []), "in_use": r["name"] in busy,
                     "devices": [{**d, "mine": self._holds(c, d), "lease": devicelease.view(leased.get(d["serial"]))}
                                 for d in devs if d["env"] == r["name"]],
                     "kept_devices": [k for k in kept if k.get("env") == r["name"] and not k["running"]]} for r in rows]
        from .. import devicelease
        leased = {x.info["serial"]: x for x in self.d.leases.current() if devicelease.is_device(x) and x.info.get("serial")}
        # Devices waiting for their turn (their lease queued: memory, a kept device in use):
        # {queued_device: true, id, device, user, waiting, position, kept, mine}, first.
        waiting = [{"queued_device": True, **devicelease.view(x), "device": x.info.get("device", ""),
                    "position": self.d.leases.position(x), "mine": x.user == c.user or c.admin}
                   for x in self.d.leases.current() if devicelease.is_device(x) and x.state == "queued"]
        # Builds under way (POST /hostenvs): {job, title, building: true, state}, first.
        jobs = [{"job": j["id"], "title": " ".join(x for x in (j.get("argv") or [])[2:] if x not in ("--keep", "--toolsets")), "building": True,
                 "state": j["state"]}
                for j in self.d.store.active_jobs()
                if j["state"] in ("queued", "running") and (j.get("argv") or [])[:2] == ["hostenv", "build"]]
        return web.json_response(waiting + jobs + await self.loop_run().run_in_executor(None, go))

    async def delete_hostenv(self, request):
        """One environment on this computer removed (built again when next asked for)."""
        self.need_admin(request)
        from ... import hostenvs
        name = request.match_info["name"]
        if name in hostenvs.in_use(self.d.layout):
            raise Refused(f"{name}: an Android device runs from it (wjtest android down host)")
        try:
            await self.loop_run().run_in_executor(None, hostenvs.remove, name, self.d.layout)
        except ValueError as e:
            raise web.HTTPNotFound(text=str(e)) from None
        except OSError as e:                        # being built: its lock (BlockingIOError)
            raise Refused(f"{name}: not removed (being built?): {e}") from None
        self.d._emit("container", {"event": "hostenv", "name": name})
        return web.json_response({"removed": name})

    async def build_hostenv(self, request):
        """{env?, toolsets?: [id or id=version], keep?, licenses?, toolsets_defs?}: an environment
        installed on this computer, as a job (wjtest hostenv build). toolsets_defs: the toolsets of
        the asking computer's own it needs (_brought_toolsets). What a host can't have is refused here,
        not in the job. licenses: the asking computer's own acceptances ({id: {version,
        accepted}}), used for a computer with control as a run on a node uses them, unless [node]
        licences_from_others is off; this computer's own user's are its config's."""
        c = self.need_admin(request)
        from ... import hostenvs
        body = await request.json()
        env = str(body.get("env") or "")
        ts = [str(x) for x in body.get("toolsets") or []]
        if not env and not ts:
            raise Refused("an environment, or toolsets")
        from ... import usertoolsets
        dirs = brought_toolsets(self.d, c, body)

        def check():
            with usertoolsets.using(dirs):
                req = hostenvs.request(env, tools=ts)
                hostenvs.plan(req)
                return req
        try:
            req = await self.loop_run().run_in_executor(None, check)
        except (ValueError, ui.Fatal) as e:
            raise Refused(str(e)) from None
        argv = ["hostenv", "build", *([env, *ts] if env else ["--toolsets", *ts])] + (["--keep"] if body.get("keep") else [])
        job_env = {**self._brought(c, body), **({usertoolsets.ENV: json.dumps(dirs)} if dirs else {})}
        job = self.d.submit_command(argv, None, {}, user=c.user, remote=c.remote, job_env=job_env)
        return web.json_response({**job, "toolsets": req["toolsets"]})

    async def hostenv_options(self, request):
        """What can be installed on this computer: {family, envs: [{name, description, toolsets,
        packages, builtin, why}],
        toolsets: [{id, label, why}]}; why: "" when it can, else what stops it (a host can't
        have distribution packages, deb, flatpak, msvc...)."""
        self.need_admin(request)
        from ... import hostenvs, toolsets
        from ...containers import envs

        def go():
            fam = toolsets.host_family()

            def why(**kw) -> str:
                try:
                    hostenvs.plan(hostenvs.request(**kw), fam)
                    return ""
                except (ValueError, ui.Fatal) as e:
                    return str(e)
            cat = toolsets.catalog()
            return {"family": fam,
                    "envs": [{"name": x["name"], "description": x.get("description") or "", "toolsets": x.get("toolsets") or [],
                              "packages": x.get("packages") or [], "builtin": bool(x.get("builtin")), "why": why(text=x["name"])}
                             for x in envs.list_envs()],
                    "toolsets": [{"id": t, "label": (cat[t].get("label") if isinstance(cat[t], dict) else "") or t,
                                  "why": why(tools=[t])} for t in sorted(cat)]}
        return web.json_response(await self.loop_run().run_in_executor(None, go))

    async def hostenv_details(self, request):
        """One environment on this computer in detail (its Details on Physical): hostenvs.details's
        facts, the named environments it is, whether something uses it, its devices and kept
        devices, and its latest build job here (job: its id, or null when it was built from the
        command line or by a run). Its admins', as GET /hostenvs is."""
        c = self.need_admin(request)
        from ... import hostenvs
        from ...containers import envs
        from ...mobile import android
        name = request.match_info["name"]

        def go():
            x = hostenvs.details(name, self.d.layout)
            named = []
            for e in envs.list_envs():
                with contextlib.suppress(ValueError, ui.Fatal):
                    if tuple(hostenvs.request(e["name"])["toolsets"]) == tuple(x.get("toolsets") or []):
                        named.append(e["name"])
            devs = [{**d, "mine": self._holds(c, d)} for d in android.host_devices(self.d.layout) if d["env"] == name]
            kept = [k for k in android.kept_devices(self.d.layout) if k.get("env") == name]
            # Its build job: the latest `hostenv build` here whose request is this environment.
            job = None
            for j in self.d.store.jobs(limit=500):
                a = j.get("argv") or []
                if a[:2] != ["hostenv", "build"]:
                    continue
                rest = [t for t in a[2:] if t != "--keep"]
                env, tools = ("", rest[1:]) if rest[:1] == ["--toolsets"] else (rest[0] if rest else "", rest[1:])
                with contextlib.suppress(ValueError, ui.Fatal, IndexError):
                    if hostenvs.get(hostenvs.request(env, tools), self.d.layout).name == name:
                        job = {"id": j["id"], "state": j.get("state"), "created": j.get("created")}
                        break
            # An emulator environment's Android version: its pin, else the default.
            emu = next((t for t in x.get("toolsets") or [] if t.split("=")[0] == android.ENV), None)
            api_ = int(emu.split("=")[1]) if emu and "=" in emu else android.DEFAULT_API if emu else None
            return {**x, "envs": named, "in_use": name in hostenvs.in_use(self.d.layout), "devices": devs,
                    "kept_devices": kept, "job": job,
                    "android": {"api": api_, "name": android.VERSION_NAMES.get(api_, f"API {api_}")} if api_ else None}
        try:
            return web.json_response(await pools.long(go))
        except ValueError as e:
            raise web.HTTPNotFound(text=str(e)) from None

    async def hostenv_ls(self, request):
        """A folder of an environment: {path, entries}, read-only (its Details › Files)."""
        self.need_admin(request)
        from ... import hostenvs
        path = request.query.get("path", "/")
        try:
            entries = await pools.long(hostenvs.ls, request.match_info["name"], path, self.d.layout)
        except (ValueError, OSError) as e:
            raise web.HTTPNotFound(text=str(e)) from None
        return web.json_response({"source": request.match_info["name"], "path": "/" + "/".join(x for x in path.split("/") if x),
                                  "entries": entries})

    async def hostenv_cat(self, request):
        """A file of an environment: its first ?limit bytes (1 MiB; 64 MiB at most), X-File-Size
        its size; ?download=1 as an attachment."""
        self.need_admin(request)
        from ... import hostenvs
        limit = max(1, min(number(request.query.get("limit") or 1024 ** 2, "limit"), 64 * 1024 ** 2))
        fpath = request.query.get("path", "")
        try:
            data, size = await pools.long(hostenvs.cat, request.match_info["name"], fpath, limit, self.d.layout)
        except (ValueError, OSError) as e:
            raise web.HTTPNotFound(text=str(e)) from None
        headers = {"X-File-Size": str(size), "Cache-Control": "no-store"}
        if request.query.get("download"):
            headers["Content-Disposition"] = f'attachment; filename="{header_name(Path(fpath).name)}"'
        return web.Response(body=data, content_type="application/octet-stream", headers=headers)

    async def keep_hostenv(self, request):
        """?on=1 (default): an environment kept on this computer, never cleaned up; on=0: a
        cache again (removed when unused for [host] unused_tools_days)."""
        self.need_admin(request)
        from ... import hostenvs
        name, on = request.match_info["name"], request.query.get("on", "1") not in ("0", "false", "")
        try:
            await self.loop_run().run_in_executor(None, hostenvs.keep, name, on, self.d.layout)
        except ValueError as e:
            raise web.HTTPNotFound(text=str(e)) from None
        self.d._emit("container", {"event": "hostenv", "name": name})
        return web.json_response({"name": name, "kept": on})

    async def get_host_devices(self, request):
        """The Android devices running on this computer, every caller's (Running lists them):
        devices [{serial, device, env, started, window, holder, kept, mine}] (mine: the caller
        holds it), and kept [{name, device, owner, made, running, mine, may_start}], the kept devices (may_start:
        its owner, or someone with control of this computer)."""
        from ...mobile import android
        c = caller(request)
        devs = await self.loop_run().run_in_executor(None, android.host_devices, self.d.layout)
        running = {d["kept"]: d["serial"] for d in devs if d["kept"]}
        kept = [{**k, "running": running.get(k["name"], ""), "mine": self._holds(c, {"holder": k.get("owner") or ""}),
                 "may_start": self._holds(c, {"holder": k.get("owner") or ""}) or c.admin}
                for k in android.kept_devices(self.d.layout)]
        from ...mobile import phones
        phone_recs = [x for p in phones.joined(self.d.layout) if (x := android.host_device(p["serial"], self.d.layout))]
        from .. import devicelease
        queued = [x.to_dict(time.time()) | {"position": self.d.leases.position(x)}
                  for x in self.d.leases.current() if devicelease.is_device(x) and x.state == "queued"]
        return web.json_response({"devices": [{**d, "mine": self._holds(c, d), "lease": devicelease.view(devicelease.find(self.d, d["serial"]))}
                                              for d in devs], "kept": kept,
                                  "phones": [{**d, "mine": self._holds(c, d), "lease": devicelease.view(devicelease.find(self.d, d["serial"]))}
                                             for d in phone_recs],     # a phone's: _holds says
                                  "queued": queued,
                                  "free_mb": await self.loop_run().run_in_executor(None, android.available_mb),
                                  "device_mb": android.DEVICE_MB})

    @staticmethod
    def _holds(c, d: dict) -> bool:
        """Whether caller c holds device d: its holder, or this computer's own user for a device
        started here from the command line (held by that account's name or an agent's). A phone
        joined here that no run holds: whoever manages its phones (this computer's own user, and
        computers with control of it); one a run holds: watched until the run lets it go."""
        import getpass
        if d.get("phone"):
            return not d["holder"] and (c.admin or (not c.remote and not c.device))
        return d["holder"] == c.user or (not c.remote and not c.device and d["holder"] in (getpass.getuser(), ""))

    async def start_host_device(self, request):
        """A new Android device on this computer: {device?} (android-<API>[:<profile>]), an
        instance of the installed android-emulator environment of its Android version, of its
        preset (made at its first start; presets: the lab's another computer sends); {kept: name}: a kept device (made the first time,
        owned by the caller; another's only by someone with control). It's a lease's
        (daemon/devicelease.py: the memory it waits for, its idle and maximum times): answered
        once it runs ({serial, device, boot_s, holder, lease}), or 202 {lease, waiting} while
        it waits its turn (it starts then; GET /leases/<id> follows it). The Devices setting
        decides who may; refused without the environment installed (POST /hostenvs)."""
        from ...mobile import android
        from ..leases import ACTIVE, QUEUED
        from .leases import device_lease
        c = caller(request)
        try:
            body = await request.json() if request.can_read_body else {}
        except ValueError:
            body = {}
        body = {**request.query, **(body or {})}                     # a button's: ?kept=&device=
        device = str(body.get("device") or f"android-{android.DEFAULT_API}")
        lease = await device_lease(self.d, c, {"target": "device:" + device, "kept": body.get("kept") or "",
                                               "autostart": True, "label": str(body.get("label") or ""),
                                               **({"presets": body["presets"]} if isinstance(body.get("presets"), dict) else {})})
        if lease.state == QUEUED:
            return web.json_response({"lease": lease.to_dict(time.time()), "waiting": lease.waiting,
                                      "position": self.d.leases.position(lease)}, status=202)
        until = time.time() + 600
        while lease.state == ACTIVE and not lease.info.get("serial") and time.time() < until:
            await asyncio.sleep(0.5)
        if lease.state != ACTIVE or not lease.info.get("serial"):
            raise Refused(lease.info.get("failed") or lease.reason or f"{device} didn't start in 10 minutes")
        return web.json_response({"serial": lease.info["serial"], "device": lease.info["device"],
                                  "boot_s": lease.info.get("boot_s"), "holder": lease.user, "lease": lease.id})

    async def host_device_screen(self, request):
        """A device's screen, live (WebSocket; mobile/scrcpy.py says what goes over it): everyone
        Physical is shared with may watch, its holder (or this computer's own user) gives input."""
        return await self._device_stream(request, audio=False)

    async def host_device_audio(self, request):
        """A device's sound, live (WebSocket; mobile/scrcpy.py), for everyone who may watch its
        screen: a capture of its own for each viewer that turns it on."""
        return await self._device_stream(request, audio=True)

    async def _device_stream(self, request, audio: bool):
        from ...mobile import android, scrcpy
        c = caller(request)
        self.d.engine_gate("devices", c.remote)
        serial = request.match_info["serial"]
        dev = await self.loop_run().run_in_executor(None, android.host_device, serial, self.d.layout)
        if dev is None:
            raise web.HTTPNotFound(text=f"no device {serial} runs on this computer")
        try:
            host = android.LocalHost.current(self.d.layout, serial)
        except ui.Fatal as e:
            raise Refused(str(e)) from None
        ws = web.WebSocketResponse(heartbeat=30, max_msg_size=1 << 16)
        await ws.prepare(request)
        await scrcpy.relay(ws, host, self.d.layout, self._holds(c, dev), audio=audio)
        return ws

    _shots: dict = {}                     # serial -> (when, PNG): one picture for every viewer, a few seconds

    async def host_device_screenshot(self, request):
        """A device's screen as a PNG, at its own size, for everyone Physical is shared with, as
        its live screen is (wjtest shot: ?region, ?scale, ?max_size as a VM's). ?preview=1
        (Running's tiles): the same picture for a few seconds, whoever asks."""
        from ...mobile import android
        from .instances import shaped, view_headers, view_of
        c = caller(request)
        self.d.engine_gate("devices", c.remote)
        serial = request.match_info["serial"]
        if await self.loop_run().run_in_executor(None, android.host_device, serial, self.d.layout) is None:
            raise web.HTTPNotFound(text=f"no device {serial} runs on this computer")
        preview, view = request.query.get("preview") == "1", view_of(request)
        at, png = self._shots.get(serial, (0.0, b"")) if preview else (0.0, b"")
        if time.time() - at > 4:
            def go() -> bytes:
                return android.Device(android.LocalHost.current(self.d.layout, serial)).screen_png(timeout=30)
            try:
                png = await self.loop_run().run_in_executor(None, go)
            except (ui.Fatal, OSError) as e:
                raise web.HTTPServiceUnavailable(text=str(e)) from None
            if not png:
                raise web.HTTPServiceUnavailable(text=f"{serial}: no picture of its screen")
            if preview:
                self._shots[serial] = (time.time(), png)
        info = None
        if view:
            png, info = await self.loop_run().run_in_executor(None, shaped, png, view)
        if not preview:
            self.d.agent_frame(f"host/{serial}", png)
        return web.Response(body=png, content_type="image/png", headers=view_headers(info))

    @staticmethod
    def _brought(c, body: dict) -> dict:
        """A job's variables for the licences another computer's caller brought ({licenses:
        {id: {version, accepted}}}): its own acceptances, used by the job as for a run there,
        unless this node's [node] licences_from_others is off."""
        import json
        from ...cli import hostenvcmds
        from ..nodesettings import find
        brought = body.get("licenses") if isinstance(body.get("licenses"), dict) else {}
        if not (c.remote and brought and find("node.licences_from_others").value()):
            return {}
        return {hostenvcmds.BROUGHT: json.dumps(
            {str(k): {"version": str(v.get("version") or ""), "accepted": str(v.get("accepted") or ""), "from": c.user}
             for k, v in brought.items() if isinstance(v, dict) and v.get("accepted")})}

    async def android_targets(self, request):
        """Where an APK can go on this computer, for the Start page: {apis: the Android versions
        installed here (API levels, newest first), default_api, versions: [{api, name}] (every
        one a device can be, here or in a VM), profiles: [{id, label, note}],
        host: {ok, why, installed, env}, devices: the caller's running ones, kept: the caller's
        kept ones, vm_ready: the machines whose android-emulator layer is built (a device of the
        default version starts there without a build; another version's layer is built first)}.
        Other VMs' devices are the Start page's from the machines it lists (a Linux one)."""
        from ... import hostenvs
        from ...catalog import engines
        from ...mobile import android
        c = caller(request)

        def go():
            why, installed, env = "", False, ""
            mode = config.engine_mode("devices")
            if mode == "off":
                why = engines.off_text("devices") if not c.remote else f"Devices are turned off on {self.d.node_name}"
            elif mode == "local" and c.remote:
                why = f"Devices on {self.d.node_name} are for its own user only"
            try:
                req = hostenvs.request(android.ENV)
                hostenvs.plan(req)
                he = hostenvs.get(req, self.d.layout)
                installed, env = he.complete, he.name
            except ValueError as e:
                why = why or str(e)
            devs = android.host_devices(self.d.layout)
            running = {d["kept"] for d in devs if d["kept"]}
            from ...containers import envs
            ready: list[str] = []
            with contextlib.suppress(ValueError, OSError, ui.Fatal):
                for x in envs.list_envs():
                    if x["name"] == android.ENV:
                        ready = sorted({p["target"][3:] for p in x.get("on") or []
                                        if p.get("state") == "built" and str(p.get("target", "")).startswith("vm:")})
            from ...mobile import profiles
            apis = sorted(android.installed_apis(self.d.layout), reverse=True)
            return {"apis": apis, "default_api": android.DEFAULT_API,
                    "versions": [{"api": a, "name": android.VERSION_NAMES.get(a, f"API {a}")}
                                 for a in sorted(android.API_LEVELS, reverse=True)],
                    "profiles": [{"id": p["id"], "label": p["label"], "note": p["note"]} for p in profiles.listing()],
                    "host": {"ok": not why, "why": why, "installed": installed, "env": env,
                             "free_mb": android.available_mb(), "device_mb": android.DEVICE_MB},
                    "devices": [d for d in devs if self._holds(c, d)], "vm_ready": ready,
                    "kept": [{**k, "running": k["name"] in running} for k in android.kept_devices(self.d.layout)
                             if self._holds(c, {"holder": k.get("owner") or ""})]}
        return web.json_response(await self.loop_run().run_in_executor(None, go))

    async def android_open(self, request):
        """An APK on a device, as a job (wjtest android open): {path (this computer's own user:
        a file here) | upload (an id of POST /uploads, the caller's) | url (https://…/x.apk,
        downloaded by the job), on: android-35@host | android-35@host/<serial> |
        android-35@vm:<machine> (or without android-35@), check?, licenses? (as POST /hostenvs takes them, for an environment built
        for it)}. The job's log ends with its result (androidcmds.RESULT)."""
        c = caller(request)
        body = await request.json()
        if body.get("upload"):
            try:
                f = self.d.upload_file(str(body["upload"]), c.user)
            except (OSError, ValueError, KeyError) as e:
                raise web.HTTPNotFound(text=f"no such upload: {e}") from None
        elif body.get("path") and not c.remote and not c.device:
            f = Path(str(body["path"])).expanduser()
        elif body.get("url"):
            f = str(body["url"])
            if not re.fullmatch(r"https?://[^\s]+\.apk([?#]\S*)?", f, re.I):
                raise web.HTTPBadRequest(text=f"{f}: a link to an .apk file (http or https)")
        else:
            raise web.HTTPBadRequest(text="path (a file here), upload or url")
        if isinstance(f, Path) and (f.suffix.lower() != ".apk" or not f.is_file()):
            raise web.HTTPBadRequest(text=f"{f.name}: an .apk file")
        on = str(body.get("on") or "host")
        if not re.fullmatch(r"(android-\d+(:[a-z0-9][a-z0-9-]*)?@)?(host(/emulator-\d+)?|vm:[\w.@:/-]+)", on):
            raise web.HTTPBadRequest(text=f"on {on!r}: android-<API>@host, android-<API>@host/<serial> or android-<API>@vm:<machine>")
        argv = ["android", "open", str(f), "--on", on, "--holder", c.user, *(["--check"] if body.get("check") else [])]
        try:
            job = self.d.submit_command(argv, None, {}, user=c.user, remote=c.remote, job_env=self._brought(c, body))
        except ValueError as e:
            raise Refused(str(e)) from None
        return web.json_response(job)

    async def android_devices(self, request):
        """What an Android device here can be: {versions: [{api, name (Android 15), env
        (installed: its environment's name, else ""), spec (the environment to install:
        android-emulator+android-emulator=34), default}] (the android-emulator toolset's), profiles: [profiles.listing()'s, each with
        need_mb, the memory a device of it takes; level: computer, lab or builtin], free_mb, can_edit (may change the profiles:
        someone with control)}. Everyone Physical is shared with."""
        from ...mobile import android, profiles
        c = caller(request)
        self.d.engine_gate("devices", c.remote)

        def go():
            have = android.installed_apis(self.d.layout)
            return {"versions": [{"api": a, "name": android.VERSION_NAMES.get(a, f"API {a}"), "env": have.get(a, ""),
                                  "spec": android.env_name(a), "default": a == android.DEFAULT_API}
                                 for a in sorted(android.API_LEVELS, reverse=True)],
                    "profiles": [{**p, "need_mb": profiles.need_mb(p)} for p in profiles.listing()],
                    "free_mb": android.available_mb(), "can_edit": bool(c.admin)}
        return web.json_response(await self.loop_run().run_in_executor(None, go))

    async def put_android_profile(self, request):
        """{device, memory, cpus, storage, width?, height?, density?, label?, note?, level?:
        computer (default) | lab}: a device preset of this computer's own or of the lab's, saved
        (by someone with control)."""
        self.need_admin(request)
        from ...mobile import profiles
        body = await request.json()
        level = str(body.pop("level", "") or "computer")
        try:
            p = await self.loop_run().run_in_executor(None, profiles.put, request.match_info["id"], body, level)
        except ValueError as e:
            raise web.HTTPBadRequest(text=str(e)) from None
        self.d._emit("container", {"event": "hostenv", "profile": p["id"]})
        return web.json_response({**p, "need_mb": profiles.need_mb(p)})

    async def delete_android_profile(self, request):
        """?level=computer (default) | lab: that level's preset of the name removed."""
        self.need_admin(request)
        from ...mobile import profiles
        try:
            await self.loop_run().run_in_executor(None, profiles.remove, request.match_info["id"],
                                                  request.query.get("level") or "computer")
        except ValueError as e:
            raise web.HTTPNotFound(text=str(e)) from None
        self.d._emit("container", {"event": "hostenv", "profile": request.match_info["id"]})
        return web.json_response({"removed": request.match_info["id"]})

    async def forget_kept_device(self, request):
        """A kept device removed, with its state: by its owner, or someone with control."""
        from ...mobile import android
        c = caller(request)
        name = request.match_info["name"]
        have = next((k for k in android.kept_devices(self.d.layout) if k["name"] == name), None)
        if have is None:
            raise web.HTTPNotFound(text=f"no kept device {name}")
        if not self._holds(c, {"holder": have.get("owner") or ""}) and not c.admin:
            raise web.HTTPForbidden(text=f"the kept device {name} is {have.get('owner')}'s")
        try:
            await self.loop_run().run_in_executor(None, android.forget_kept, name, self.d.layout)
        except ValueError as e:
            raise Refused(str(e)) from None
        self.d._emit("container", {"event": "hostenv", "kept": name})
        return web.json_response({"removed": name})

    async def stop_host_device(self, request):
        """An Android device running on this computer stopped (wjtest android down host/<serial>):
        by its holder, or an admin."""
        from ...mobile import android
        c = caller(request)
        serial = request.match_info["serial"]
        dev = next((d for d in android.host_devices(self.d.layout) if d["serial"] == serial), None)
        if dev is None:
            if android.host_device(serial, self.d.layout):
                raise Refused(f"{serial} is a phone: it isn't stopped (Physical › its card › Remove forgets it)")
            raise web.HTTPNotFound(text=f"no device {serial} runs on this computer")
        if not self._holds(c, dev) and not c.admin:
            raise web.HTTPForbidden(text=f"{serial} is {dev['holder'] or 'another user'}'s: its holder, or someone with control "
                                         f"of {self.d.node_name}, stops it")
        from .. import devicelease
        if (lease := devicelease.find(self.d, serial)) is not None:
            # Its lease ends, and with it the device (a job: devicelease.stop), waited for here.
            self.d._lease_events(self.d.leases.release(lease, "released"))
            job = lease.info.get("stop_job")
            for _ in range(360):
                if not job or (self.d.store.job(job) or {}).get("state") not in ("queued", "running"):
                    break
                await asyncio.sleep(0.5)
            return web.json_response({"stopped": serial, "lease": lease.id})
        try:
            await self.loop_run().run_in_executor(None, android.stop_host_device, serial, self.d.layout)
        except ValueError as e:
            raise web.HTTPNotFound(text=str(e)) from None
        except ui.Fatal as e:
            raise Refused(f"{serial}: {e}") from None
        self.d._emit("container", {"event": "hostenv", "device": serial})
        self.d.devices_changed()                    # its memory: for the VMs waiting
        return web.json_response({"stopped": serial})

    async def env_places(self, request):
        """What an environment can be put on here: {value, name, kind: docker | vm, family, distro}."""
        self.need_admin(request)
        self.node_only(request)
        from ...catalog import vmenvs

        def go():
            return vmenvs.places(self.d.layout) + vmenvs.node_places(self.d.layout)
        return web.json_response(await self.loop_run().run_in_executor(None, go))

    async def env_rows_on(self, request):
        """?node=: this computer's environments put on a node's machines, for its Machines page:
        {machine: [row]}, a row as /targets' env_rows has it."""
        self.need_admin(request)
        self.node_only(request)
        from ...catalog import vmenvs
        try:
            out = await self.loop_run().run_in_executor(None, vmenvs.node_env_rows, request.query.get("node", ""), self.d.layout)
        except (ui.Fatal, ValueError) as ex:
            raise Refused(str(ex)) from None
        for rows in out.values():
            self.d.building_envs(rows, "vm")
        return web.json_response(out)

    async def delete_env(self, request):
        """Takes an environment out of config.toml, and the aliases that name it ({aliases}); its
        layers stay until Clean up offers them."""
        self.need_admin(request)
        self.node_only(request)
        from ...containers import envs
        name = request.match_info["name"]
        try:
            gone = await self.loop_run().run_in_executor(None, envs.remove_user_env, name)
        except ui.Fatal as ex:
            raise Refused(str(ex)) from None
        self.d._emit("container", {"event": "env", "name": name})
        return web.json_response({"removed": name, "aliases": gone})

    async def parse_env(self, request):
        """{toml}: an environment's file read ({toolsets, packages, base, description, vcpkg?}),
        as the page's Tools tab shows it; 409 says what's wrong with it."""
        self.need_admin(request)
        from ...containers import envs
        try:
            return web.json_response(envs.from_toml(str((await request.json()).get("toml") or "")))
        except ValueError as ex:
            raise Refused(str(ex)) from None

    async def put_env(self, request):
        """{toolsets, packages, base?}: one of this computer's environments ([envs.<name>] in config.toml),
        named by an alias env:<name>@<target> (Add image's Tools step). base: what it's built on:
        as it was when not given, "" for nothing."""
        self.need_admin(request)
        self.node_only(request)
        from ...catalog import aliases
        from ...containers import envs
        body = await request.json()
        if isinstance(body.get("toml"), str):            # its file, as the page's Files tab has it
            try:
                env = envs.from_toml(body["toml"])
            except ValueError as ex:
                raise Refused(str(ex)) from None
        else:
            env = {"toolsets": [str(x) for x in body.get("toolsets") or []], "packages": body.get("packages") or []}
            for k in ("base", "description"):
                if k in body:
                    env[k] = str(body.get(k) or "").strip()
        try:
            # Its alias gets this name next: a taken one is refused before anything is saved.
            if request.match_info["name"] not in envs.user_envs():
                await self.loop_run().run_in_executor(None, aliases.check_name, request.match_info["name"])
            await self.loop_run().run_in_executor(None, envs.set_user_env, request.match_info["name"], env)
        except (ui.Fatal, ValueError) as ex:
            raise Refused(str(ex)) from None
        self.d._emit("container", {"event": "env", "name": request.match_info["name"]})
        return web.json_response({"name": request.match_info["name"], **env})

    async def preview_tools_layer(self, request):
        """{target, family, distro, toolsets, packages}: the Dockerfile of that tools layer on the
        target's setup image (before anything's built or saved), and what it installs."""
        from ...containers import envs
        from ... import toolsets
        body = await request.json()
        target = str(body.get("target") or "target")
        req = {"toolsets": [str(x) for x in body.get("toolsets") or []], "packages": body.get("packages") or []}

        def go():
            fam, distro = str(body.get("family") or "apt"), str(body.get("distro") or "")
            sp = envs.spec(req, fam, distro, toolsets.build_arch())
            tp = toolsets.plan(envs.with_pins(sp), fam, distro, toolsets.build_arch())
            return {"dockerfile": envs.dockerfile(f"wjtest-{target}", sp, tp), "spec": sp}
        try:
            return web.json_response(await self.loop_run().run_in_executor(None, go))
        except ValueError as ex:
            raise web.HTTPUnprocessableEntity(text=str(ex)) from None

    async def tools_layer(self, request):
        """A tools layer's record, its state and what it got (its package list)."""
        from ...containers import envs
        k = request.match_info["key"]

        def go():
            rec = envs.record(k)
            if not rec:
                raise web.HTTPNotFound(text=f"no tools layer {k} recorded here")
            e = util.engine()
            f = Path((rec.get("contents") or {}).get("file") or "/nonexistent")
            return {**rec, "users": envs.refs(k), **(envs.status(e, k, rec) if e else {}),
                    "contents_text": f.read_text(errors="replace") if f.is_file() else ""}
        return web.json_response(await self.loop_run().run_in_executor(None, go))

    async def tools_layer_action(self, request):
        """update: built again with fresh indexes (the same key); rebuild: its request on its
        target's current setup."""
        self.need_admin(request)
        self.node_only(request)
        from ...containers import envs
        k, action = request.match_info["key"], request.match_info["action"]
        if not envs.record(k):
            raise web.HTTPNotFound(text=f"no tools layer {k} recorded here")
        argv = ["container", "tools", f"--{action}", k]
        return web.json_response(self.d.submit_command(argv, None, {}, user=caller(request).user))

    async def remove_tools_layer(self, request):
        self.need_admin(request)
        self.node_only(request)
        from ...containers import envs
        e = await self.loop_run().run_in_executor(None, util.engine)
        try:
            gone = await self.loop_run().run_in_executor(None, lambda: envs.remove(e, request.match_info["key"],
                                                                             force=bool(request.query.get("force"))))
        except ui.Fatal as ex:
            raise Refused(str(ex)) from None
        self.d._emit("container", {"event": "removed", "images": gone})
        return web.json_response({"removed": gone})

    async def save_container_layer(self, request):
        """{alias?, name?}: one of wjtest's containers saved as a layer (a tweak), checked by
        wjtest's session check; alias names it by its image id."""
        self.need_admin(request)
        self.node_only(request)
        from ...containers import envs
        body = await request.json() if request.can_read_body else {}
        e = await self.loop_run().run_in_executor(None, util.engine)
        try:
            rec = await pools.long(lambda: envs.save_tweak(
                e, request.match_info["name"], str(body.get("name") or ""), str(body.get("alias") or "")))
        except ui.Fatal as ex:
            raise Refused(str(ex)) from None
        self.d._emit("container", {"event": "saved", "image": rec["image"]})
        return web.json_response(rec)

    async def remove_layer_image(self, request):
        """A tools layer's or saved layer's image nothing refers to (Clean up, Left over, a tweak's
        Remove); ?with_above=1: with everything built on it (providers/container.remove_branch)."""
        self.need_admin(request)
        self.node_only(request)
        from ...containers import envs
        iid = request.match_info["id"]
        e = await self.loop_run().run_in_executor(None, util.engine)
        full = await self.loop_run().run_in_executor(None, lambda: next(
            (x["Id"] for x in envs.tools_images(e) if x["Id"].removeprefix("sha256:").startswith(iid.removeprefix("sha256:"))), ""))
        if not full or len(iid.removeprefix("sha256:")) < 12:
            raise web.HTTPNotFound(text=f"no tools or saved layer {iid}")
        if request.query.get("with_above"):
            from ...providers import container as cp
            try:
                out = await self.loop_run().run_in_executor(None, cp.remove_branch, e, [full])
            except (ValueError, RuntimeError) as ex:
                raise Refused(str(ex)) from None
            self.d._emit("container", {"event": "removed", "images": out["removed"]})
            return web.json_response(out)
        try:
            await self.loop_run().run_in_executor(None, envs.remove_image, e, full)
        except ui.Fatal as ex:
            raise Refused(str(ex)) from None
        self.d._emit("container", {"event": "removed", "images": [full]})
        return web.json_response({"removed": full})

    async def unused_layers(self, request):
        """Tools layers and saved layers nothing refers to, and run images nothing has started from lately (Clean up's)."""
        self.node_only(request)
        from ...containers import envs
        from ...run import env as runenv

        def unused(e: str) -> list[dict]:
            return envs.unreferenced(e) + [{**x, "kind": "run", "full": x["id"], "id": x["id"][7:19], "target": x["on"]} for x in runenv.unused_run_images(e)]
        e = await self.loop_run().run_in_executor(None, util.engine)
        return web.json_response(await self.loop_run().run_in_executor(None, unused, e) if e else [])

    async def docker_unused(self, request):
        """wjtest's untagged images nothing uses (what Clean up would remove)."""
        self.node_only(request)
        from ...providers import container as cp
        e = await self.loop_run().run_in_executor(None, util.engine)
        return web.json_response(await self.loop_run().run_in_executor(None, cp.unused_images, e) if e else [])

    async def docker_clean(self, request):
        self.need_admin(request)
        self.node_only(request)
        from ...providers import container as cp
        e = await self.loop_run().run_in_executor(None, util.engine)
        if not e:
            raise web.HTTPNotFound(text="no container engine")
        out = await self.loop_run().run_in_executor(None, cp.clean_unused, e)
        self.d._emit("container", {"event": "cleaned", "removed": len(out["removed"])})
        return web.json_response(out)

    async def docker_unused_delete(self, request):
        """One of wjtest's unused untagged images (the Reclaimable card's Remove)."""
        self.need_admin(request)
        self.node_only(request)
        from ...providers import container as cp
        e = await self.loop_run().run_in_executor(None, util.engine)
        if not e:
            raise web.HTTPNotFound(text="no container engine")
        try:
            out = await self.loop_run().run_in_executor(None, cp.remove_unused, e, request.match_info["id"])
        except ValueError as ex:
            raise web.HTTPNotFound(text=str(ex)) from ex
        except RuntimeError as ex:
            raise Refused(str(ex)) from ex
        self.d._emit("container", {"event": "cleaned", "removed": 1})
        return web.json_response(out)

    async def docker_build_cache(self, request):
        """Docker's build cache: {size, reclaimable, count}; null for an engine without one."""
        self.node_only(request)
        from ...providers import container as cp
        e = await self.loop_run().run_in_executor(None, util.engine)
        return web.json_response(await self.loop_run().run_in_executor(None, cp.build_cache, e) if e else None)

    async def docker_build_cache_prune(self, request):
        """docker builder prune: ?all=1 the whole cache, else what no image holds."""
        self.need_admin(request)
        self.node_only(request)
        from ...providers import container as cp
        everything = bool(request.query.get("all"))
        e = await self.loop_run().run_in_executor(None, util.engine)
        if not e:
            raise web.HTTPNotFound(text="no container engine")
        try:
            out = await self.loop_run().run_in_executor(None, cp.prune_build_cache, e, everything)
        except RuntimeError as ex:
            raise Refused(str(ex)) from ex
        self.d._emit("container", {"event": "cleaned", "removed": 0})
        return web.json_response(out)

    async def docker_run(self, request):
        """A new container from an image (the Docker page's Start): {image, name?, keep, shell,
        desktop}. shell: kept running with nothing but a shell to come in with (sleep), not the
        image's own command; always so for wjtest's images, whose own is a test run's session.
        desktop (wjtest's images; the default): their desktop runs in it too, its screen over VNC
        on a port of 127.0.0.1 (the container page shows it). keep: it stays when stopped (else
        it's removed then, with what it wrote)."""
        self.need_admin(request)
        self.containers_from(request)
        body = await request.json()
        image = str(body.get("image") or "")
        e = await self.loop_run().run_in_executor(None, util.engine)
        if not e or not image or (await self.loop_run().run_in_executor(None, lambda: subprocess.run(
                [e, "image", "inspect", image], capture_output=True))).returncode != 0:
            raise web.HTTPNotFound(text=f"no image {image}")
        target = next((t for t in CONTAINER_TARGETS if image == f"wjtest-{t}" or image.startswith(f"wjtest-{t}:")), None)
        shell = bool(body.get("shell")) or target is not None
        name = str(body.get("name") or "").strip()
        if name and not self.CONTAINER_NAME.fullmatch(name):
            raise Refused(f"bad container name {name!r} (letters, digits, . _ -)")
        if not name:
            stem = f"wjtest-{target}-c" if target else re.sub(r"[^a-z0-9]+", "-", image.split("/")[-1].lower()).strip("-")
            name = f"{stem}-{secrets.token_hex(3)}"
        elif target and not name.startswith("wjtest-"):
            name = f"wjtest-{target}-{name}"   # wjtest's: shown under its image on the Docker page
        elif not target and name.startswith("wjtest-"):
            raise Refused("wjtest- names are for containers of wjtest's own images: pick another")
        from ...providers import container as cp
        desktop = target is not None and body.get("desktop", True) is not False and cp.has_desktop(target)
        if desktop:
            # As a test run's session runs it: the host user, the same shared memory.
            from ...providers import container as cp
            user = util.container_user(e)
            run = [*user, "--shm-size=512m", "-p", "127.0.0.1::5900", "-e", f"WJTEST_TARGET={target}", "-e", cp.VNC_PASSWORD,
                   "--entrypoint", "sh", image, "-c", cp.DESKTOP_RUN]
        else:
            run = ["--entrypoint", "sleep", image, "infinity"] if shell else [image]
        from ...providers import container as cp
        if agent := CLIENT.get().get("agent"):
            await self.loop_run().run_in_executor(None, agents.check_container, self.d.layout, agent, e)
        cmd = [e, "run", "-d", "--name", name, "--label", "wjtest.started=ui", "--init",
               *([] if body.get("keep") else ["--rm"]), *cp.network_args(target), *cp.appearance_args(target), *run]
        r = await pools.long(subprocess.run, cmd, capture_output=True, text=True, timeout=300,
                             env={**os.environ, cp.VNC_PASSWORD: cp.vnc_password()} if desktop else None)
        if r.returncode != 0:
            raise Refused(r.stderr.strip() or f"could not start a container from {image}")
        agents.made_container(self.d.layout, CLIENT.get().get("agent") or "", name, r.stdout.strip())
        self.d._emit("container", {"event": "started", "name": name, "image": image})
        return web.json_response({"name": name, "image": image, "shell": shell, "desktop": desktop})

    async def docker_info(self, request):
        self.containers_from(request)
        x = await self.container_for(request, request.match_info["name"])
        return web.json_response({k: v for k, v in x.items() if k != "vnc_password"})   # wjtestd's to use

    async def docker_vnc(self, request):
        """A container's screen: its published VNC port, relayed (this machine's own users;
        input from its admins, as with the install screen)."""
        self.containers_from(request)
        x = await self.container_for(request, request.match_info["name"])
        if not x.get("vnc_port") or not x.get("running"):
            raise Refused(f"{x.get('name')} has no screen (no VNC published on port 5900)")
        ws = web.WebSocketResponse(protocols=("binary",), max_msg_size=0)
        await ws.prepare(request)
        # wjtestd logs in (its password, if it has one) and the browser needs none.
        await hostscreen.relay(request, ws, "127.0.0.1", x["vnc_port"], x.get("vnc_password"),
                               not caller(request).admin, None, self.d, pump)
        return ws

    async def docker_logs(self, request):
        """Its output, stdout and stderr together (?follow=1: as it comes, until it stops)."""
        self.containers_from(request)
        name = request.match_info["name"]
        await self.container_for(request, name)
        e = await self.loop_run().run_in_executor(None, util.engine)
        tail = max(1, min(number(request.query.get("tail") or 2000, "tail"), 20000))
        proc = await asyncio.create_subprocess_exec(
            e, "logs", "--tail", str(tail), *(["--follow"] if request.query.get("follow") else []), name,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
        resp = web.StreamResponse(headers={"Content-Type": "text/plain; charset=utf-8", "Cache-Control": "no-store"})
        await resp.prepare(request)
        try:
            while chunk := await proc.stdout.read(65536):
                await resp.write(chunk)
        except (ConnectionResetError, asyncio.CancelledError):
            pass
        finally:
            with contextlib.suppress(ProcessLookupError):
                proc.terminate()
        return resp


def add(r: web.RouteTableDef, d: Daemon, h: Helpers) -> None:
    """Its routes on r, for daemon d (h: make_app's checks, and helpers sections share)."""
    Routes(d, h).register(r)
