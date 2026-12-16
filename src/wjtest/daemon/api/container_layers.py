"""Container layers and their names, environments."""

from __future__ import annotations

import asyncio
import contextlib
import os
import re
import secrets
import subprocess
from pathlib import Path

from aiohttp import web

from ... import agents, ui, util
from ...providers.container import TARGETS as CONTAINER_TARGETS
from ..leases import CLIENT
from .. import hostscreen, pools
from ..server import API, Daemon, Helpers, Refused, caller, number, pump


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
        r.get(API + "/envs/combinations")(self.env_combinations)
        r.get(API + "/envs")(self.get_envs)
        r.get(API + "/env-places")(self.env_places)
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

    async def env_places(self, request):
        """What an environment can be put on here: {value, name, kind: docker | vm, family, distro}."""
        self.need_admin(request)
        self.node_only(request)
        from ...catalog import vmenvs

        def go():
            return vmenvs.places(self.d.layout) + vmenvs.node_places(self.d.layout)
        return web.json_response(await self.loop_run().run_in_executor(None, go))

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

    async def put_env(self, request):
        """{toolsets, packages, base?}: one of this computer's environments ([envs.<name>] in config.toml),
        named by an alias env:<name>@<target> (Add image's Tools step). base: what it's built on:
        as it was when not given, "" for nothing."""
        self.need_admin(request)
        self.node_only(request)
        from ...catalog import aliases
        from ...containers import envs
        body = await request.json()
        env = {"toolsets": [str(x) for x in body.get("toolsets") or []], "packages": body.get("packages") or []}
        if "base" in body:
            env["base"] = str(body.get("base") or "").strip()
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
        """Tools layers and saved layers nothing refers to (Clean up's)."""
        self.node_only(request)
        from ...containers import envs
        e = await self.loop_run().run_in_executor(None, util.engine)
        return web.json_response(await self.loop_run().run_in_executor(None, envs.unreferenced, e) if e else [])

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
