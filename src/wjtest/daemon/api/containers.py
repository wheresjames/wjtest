"""Containers: targets, their images and files, other containers."""

from __future__ import annotations

import contextlib
import re
import subprocess
from dataclasses import asdict
from pathlib import Path

from aiohttp import web

from ...containers import containerfs
from ...catalog import diskinfo
from ... import ui, util
from ...providers.container import TARGETS as CONTAINER_TARGETS
from ..server import API, Busy, Daemon, Helpers, Refused, caller, header_name, number, zip_response


class Routes:
    """This section's routes (handlers as methods), for daemon d; h: make_app's checks, and
    the helpers sections share."""

    def __init__(self, d: Daemon, h: Helpers) -> None:
        self.d, self.h = d, h
        self.need_admin, self.loop_run = self.h.need_admin, self.h.loop_run
        self.containers_from = self.h.later('containers_from')   # named_containers.py's
        self.cp_image_id = self.h.later('cp_image_id')   # blueprints.py's
        self.looking = self.h.later('looking')   # disks.py's
        self.node_only = self.h.later('node_only')   # named_containers.py's
        # Used by other sections too (h.later).
        self.h.container_reader = self.container_reader

    def register(self, r: web.RouteTableDef) -> None:
        """Its routes on r, in the order they match in."""
        r.get(API + "/counts")(self.counts)
        r.get(API + "/containers")(self.containers)
        r.get(API + "/docker/networks")(self.networks)
        r.post(API + "/containers/{target}/{action:build|setup|update}")(self.container_action)
        r.delete(API + "/containers/{target}")(self.container_delete)
        r.patch(API + "/containers/{target}")(self.container_settings)
        r.post(API + "/containers/{target}/make-current")(self.container_make_current)
        r.delete(API + "/containers/leftover/{target}")(self.container_leftover_delete)
        r.delete(API + "/containers/{target}/setups/{id}")(self.container_old_setup_delete)
        r.delete(API + "/containers/{target}/gone")(self.container_gone_delete)
        r.delete(API + "/containers/{target}/bases/{id}")(self.container_old_base_delete)
        r.delete(API + "/containers/{target}/images/{tag}")(self.container_image_delete)
        r.get(API + "/containers/{target}/ls")(self.container_ls)
        r.get(API + "/containers/{target}/cat")(self.container_cat)
        r.get(API + "/containers/{target}/zip")(self.container_zip)
        r.get(API + "/containers/other/{name}/logs")(self.other_logs)
        r.post(API + "/containers/other/{name}/{action:start|stop|restart|pause|unpause}")(self.other_action)


    # -- containers --
    async def counts(self, request):
        remote = caller(request).remote
        out = await self.loop_run().run_in_executor(None, self.d.counts, remote)
        if remote:
            # What isn't shared with paired computers ([engines]): not counted for them.
            for eid in out["items"]:
                if not self.d.engine_shared(eid):
                    out["items"][eid] = 0
            if not (self.d.engine_shared("qemu") or self.d.engine_shared("applevirt")):
                out["vms"] = out["vms_building"] = 0
            if not self.d.engine_shared("docker"):
                out["containers"] = out["containers_building"] = 0
        return web.json_response(out)

    async def containers(self, request):
        out = await self.d.containers_now()
        if caller(request).remote and not self.d.engine_shared("docker"):
            # Docker kept to this computer's own user ([engines]): nothing of it for paired computers.
            out = {k: [] if isinstance(v, list) else {} if isinstance(v, dict) else v for k, v in out.items()}
            out["engine"] = None
        return web.json_response(out)

    async def networks(self, request):
        """Every network of the engine, with its containers (network/enginenets.py); as with /containers, nothing of
        a Docker kept to this computer's own user for paired computers."""
        from ...network import enginenets
        e = await self.loop_run().run_in_executor(None, util.engine)
        if not e or caller(request).remote and not self.d.engine_shared("docker"):
            return web.json_response([])
        return web.json_response(await self.loop_run().run_in_executor(None, enginenets.listing, e))

    async def container_action(self, request):
        from ...catalog import aliases
        self.need_admin(request)
        t = aliases.resolve(request.match_info["target"], "docker")
        if t not in CONTAINER_TARGETS:
            raise web.HTTPNotFound(text=f"no container target {t}")
        return web.json_response(self.d.submit_command(["container", request.match_info["action"], t], None, {}))

    async def container_delete(self, request):
        from ...catalog import aliases
        self.need_admin(request)
        t = aliases.resolve(request.match_info["target"], "docker")
        if t not in CONTAINER_TARGETS:
            raise web.HTTPNotFound(text=f"no container target {t}")
        # ?blueprint=1 (a custom target): its blueprint goes too, once its images have.
        from ...catalog import blueprints
        with_bp = bool(request.query.get("blueprint"))
        found = blueprints.find(t)
        if with_bp and (not found or found[1]):
            raise Refused(f"{t} is a built-in target: its blueprint stays")
        if with_bp and not (await self.loop_run().run_in_executor(None, lambda: bool(util.engine()) and bool(self.cp_image_id(util.engine(), f"wjtest-{t}")))):
            # Nothing built: only the blueprint.
            await self.loop_run().run_in_executor(None, blueprints.delete, t)
            self.d._emit("blueprint", {"event": "deleted", "name": t})
            return web.json_response({"deleted": t})

        def after(job: dict) -> None:
            if with_bp and job.get("state") == "done":
                try:
                    blueprints.delete(t)
                    self.d._emit("blueprint", {"event": "deleted", "name": t})
                except (ui.Fatal, OSError) as e:      # its images went; why the blueprint stayed: the Errors page
                    self.d.errors.add("job", f"{t}'s images are removed, its blueprint stays", str(e), job=job.get("id"))
        return web.json_response(self.d.submit_command(["container", "rm", t], None, {}, after=after))

    async def container_settings(self, request):
        """A target's settings: {network: true|false}, whether its containers may reach the
        network (from the next one started; images are built with it either way); {theme:
        light|dark|"", background: "#rrggbb"|""}, its containers' look ("": their own); {aliases:
        [name...]}, its nicknames (aliases.py), exactly these."""
        from ...catalog import aliases
        from ...providers import container as cp
        self.need_admin(request)
        t = aliases.resolve(request.match_info["target"], "docker")
        if t not in CONTAINER_TARGETS:
            raise web.HTTPNotFound(text=f"no container target {t}")
        body = await request.json()
        if "network" in body:
            if not isinstance(body["network"], bool):
                raise Refused("network: true or false")
            await self.loop_run().run_in_executor(None, cp.set_network_allowed, t, body["network"])
        if "theme" in body or "background" in body:
            theme = str(body.get("theme") or "") if "theme" in body else None
            bg = str(body.get("background") or "") if "background" in body else None
            try:
                await self.loop_run().run_in_executor(None, lambda: cp.set_appearance(t, theme, bg))
            except ui.Fatal as e:
                raise Refused(str(e)) from None
        if "aliases" in body:
            names = body["aliases"]
            if not isinstance(names, list) or not all(isinstance(n, str) for n in names):
                raise Refused("aliases: a list of names")
            try:
                await self.loop_run().run_in_executor(None, aliases.set_for, t, names)
            except ui.Fatal as e:
                raise Refused(str(e)) from None
        self.d._emit("container", {"event": "changed", "target": t})
        theme, bg = cp.appearance_of(t)
        return web.json_response({"target": t, "network": cp.network_allowed(t), "theme": theme, "background": bg,
                                  "aliases": aliases.of(t)})

    async def container_make_current(self, request):
        """{setup}: an older setup image of a target and its base become the current ones (the
        target's tags move onto them). Not while the target is being built."""
        self.need_admin(request)
        t = request.match_info["target"]
        sid = str((await request.json()).get("setup") or "")
        if t not in CONTAINER_TARGETS or not re.fullmatch(r"[0-9a-f]{12,64}", sid):
            raise web.HTTPNotFound(text=f"no setup image {sid} of {t}")
        busy = [j["id"] for j in self.d.store.active_jobs() if j["state"] in ("queued", "running")
                and j.get("argv", [])[:1] == ["container"] and t in (j["argv"][2:] or CONTAINER_TARGETS)]
        if busy:
            raise Busy(f"{t} is being built ({', '.join(busy)}): make another image current once it's done")
        from ...providers import container as cp
        e = await self.loop_run().run_in_executor(None, util.engine)
        try:
            out = await self.loop_run().run_in_executor(None, cp.make_current, e, t, sid)
        except ValueError as ex:
            raise web.HTTPNotFound(text=str(ex)) from ex
        except RuntimeError as ex:
            raise Refused(str(ex)) from ex
        self.d._emit("container", {"event": "current", "target": t, **out})
        return web.json_response(out)

    async def container_leftover_delete(self, request):
        """A leftover target's images (one with no blueprint now: renamed or removed) and the
        containers made from them."""
        self.need_admin(request)
        t = request.match_info["target"]
        from ...providers import container as cp
        e = await self.loop_run().run_in_executor(None, util.engine)
        if not e:
            raise Refused("no container engine")
        try:
            out = await self.loop_run().run_in_executor(None, cp.remove_leftover, e, t)
        except ValueError as ex:
            raise web.HTTPNotFound(text=str(ex)) from ex
        except RuntimeError as ex:
            raise Refused(str(ex)) from ex
        self.d._emit("container", {"event": "removed", "target": t, "images": out["removed"]})
        return web.json_response(out)

    async def container_old_setup_delete(self, request):
        """An older, untagged setup image of a target, with the project images still on it
        (their next runs build them again on the current setup), and its older base when
        nothing else is built on that."""
        self.need_admin(request)
        t, sid = request.match_info["target"], request.match_info["id"]
        if t not in CONTAINER_TARGETS or not re.fullmatch(r"[0-9a-f]{12,64}", sid):
            raise web.HTTPNotFound(text=f"no setup image {sid} of {t}")
        from ...providers import container as cp
        e = await self.loop_run().run_in_executor(None, util.engine)
        try:
            out = await self.loop_run().run_in_executor(None, cp.remove_old_setup, e, t, sid)
        except ValueError as ex:
            raise web.HTTPNotFound(text=str(ex)) from ex
        except RuntimeError as ex:
            raise Refused(str(ex)) from ex
        self.d._emit("container", {"event": "removed", "target": t, "images": out["removed"]})
        return web.json_response(out)

    async def container_gone_delete(self, request):
        """What the Docker page shows under a target's "one that's gone": the tools layers and
        project images whose setup image isn't there any more, each with everything built on it
        (providers/container.remove_branch)."""
        self.need_admin(request)
        t = request.match_info["target"]
        if t not in CONTAINER_TARGETS:
            raise web.HTTPNotFound(text=f"no target {t}")
        from ...containers import envs
        from ...providers import container as cp
        from ..server import place_tools
        e = await self.loop_run().run_in_executor(None, util.engine)

        def roots() -> list[str]:
            projs = cp.project_images(e, t)
            tree = cp.layer_tree(e, t, projs, cp.dangling_images(e))
            place_tools(envs.listing(e).get(t, []), projs, tree)
            return [row["full"] for row in tree.get("tools_unplaced", [])] + \
                [f"{cp.image_name(t)}:{tag}" for tag in tree.get("unplaced", [])]
        tops = await self.loop_run().run_in_executor(None, roots)
        if not tops:
            raise web.HTTPNotFound(text=f"nothing of {t}'s is on a setup that's gone")
        try:
            out = await self.loop_run().run_in_executor(None, cp.remove_branch, e, tops)
        except ValueError as ex:
            raise web.HTTPNotFound(text=str(ex)) from ex
        except RuntimeError as ex:
            raise Refused(str(ex)) from ex
        self.d._emit("container", {"event": "removed", "target": t, "images": out["removed"]})
        return web.json_response(out)

    async def container_old_base_delete(self, request):
        """An older, untagged base image of a target and everything on it: the containers made
        from it or what's built on it, its setups and their project images (their next runs
        build them again on the current setup)."""
        self.need_admin(request)
        t, bid = request.match_info["target"], request.match_info["id"]
        if t not in CONTAINER_TARGETS or not re.fullmatch(r"[0-9a-f]{12,64}", bid):
            raise web.HTTPNotFound(text=f"no base image {bid} of {t}")
        from ...providers import container as cp
        e = await self.loop_run().run_in_executor(None, util.engine)
        try:
            out = await self.loop_run().run_in_executor(None, cp.remove_old_base, e, t, bid)
        except ValueError as ex:
            raise web.HTTPNotFound(text=str(ex)) from ex
        except RuntimeError as ex:
            raise Refused(str(ex)) from ex
        self.d._emit("container", {"event": "removed", "target": t, "images": out["removed"]})
        return web.json_response(out)

    async def container_image_delete(self, request):
        """One project image; the next test run of that project builds it again."""
        self.need_admin(request)
        t, tag = request.match_info["target"], request.match_info["tag"]
        if t == "run":          # a run's on another image (wjtest-run:<tag>: Runs on other images)
            if not re.fullmatch(r"[a-z0-9][a-z0-9._-]*", tag):
                raise web.HTTPNotFound(text=f"no run image {tag}")
        elif t not in CONTAINER_TARGETS or not re.fullmatch(r"[a-z0-9][a-z0-9-]*-[0-9a-f]{12}", tag):
            raise web.HTTPNotFound(text=f"no project image {t}:{tag}")
        return web.json_response(self.d.submit_command(["container", "rm", f"{t}:{tag}"], None, {}))

    # -- inside container images and running containers --
    async def container_reader(self, request, need_python: bool = True) -> tuple[str, str]:
        """(how, what): ("image", ref) for a desktop or project image, ("container", name) for
        one of wjtest's containers, running or stopped (a test run's, a run's, one kept for a
        look), ("running", name) for another one. From another computer: wjtest's images,
        anyone's; wjtest's containers, its admins'; others, the node's own user's.
        A run's container belongs to the target its image is of; target "run" is for runs on
        other images (image:<ref>, wjtest-run:*). need_python: listing and reading run python3
        in another container; a folder's zip (`docker cp`) doesn't."""
        t = request.match_info["target"]
        name = request.query.get("container", "")
        if t == "other":
            self.node_only(request)
            # A container that isn't wjtest's: read the same way, while it runs.
            x = await self.loop_run().run_in_executor(None, self.d.other_container, name)
            if x["state"] != "running":
                raise Refused(f"{name} isn't running: only a running container can be read")
            if x["python"] is False and need_python:
                raise Refused(f"{name} has no python3, which the file browser needs inside it")
            return "running", name
        if t not in CONTAINER_TARGETS and t != "run":
            raise web.HTTPNotFound(text=f"no container target {t}")
        if name:
            ours = {x["name"]: x for x in (await self.d.containers_now())["running"]}
            if name not in ours:              # started a moment ago: not in the listing as kept
                ours = {x["name"]: x for x in (await self.d.containers_now(fresh=True))["running"]}
            x = ours.get(name)
            image = str((x or {}).get("image") or "")
            of_t = (image.startswith("wjtest-run:") if t == "run"
                    else name.startswith(f"wjtest-{t}-") or image in (f"wjtest-{t}", f"wjtest-{t}:latest")
                    or image.startswith(f"wjtest-{t}:"))
            if not x or name.startswith(containerfs.BROWSE_PREFIX) or not of_t:
                raise web.HTTPNotFound(text=f"no {t} container {name}")
            self.containers_from(request)
            return "container", name
        if t == "run":
            raise web.HTTPNotFound(text="a run's container: which one (?container=)")
        tag = request.query.get("image", "")
        if tag and tag != "base" and not re.fullmatch(r"[a-z0-9][a-z0-9-]*-[0-9a-f]{12}", tag):
            raise web.HTTPNotFound(text=f"no project image {t}:{tag}")
        return "image", f"wjtest-{t}:{tag}" if tag else f"wjtest-{t}"

    def reader_for(self, how: str, ref: str):
        return (self.d.cfs.image(ref) if how == "image" else self.d.cfs.container(ref) if how == "container"
                else containerfs.Readers.running(ref))

    async def container_ls(self, request):
        how, ref = await self.container_reader(request)
        path = request.query.get("path", "/")
        entries = await self.looking(lambda: [asdict(e) for e in self.reader_for(how, ref).ls(path)])()
        return web.json_response({"source": ref, "path": diskinfo.norm(path), "entries": entries})

    async def container_cat(self, request):
        how, ref = await self.container_reader(request)
        limit = max(1, min(number(request.query.get("limit") or 1024 ** 2, "limit"), 64 * 1024 ** 2))
        fpath = request.query.get("path", "")
        data, size = await self.looking(lambda: self.reader_for(how, ref).cat(fpath, limit))()
        headers = {"X-File-Size": str(size), "Cache-Control": "no-store"}
        if request.query.get("download"):
            headers["Content-Disposition"] = f'attachment; filename="{header_name(Path(diskinfo.norm(fpath)).name)}"'
        return web.Response(body=data, content_type="application/octet-stream", headers=headers)

    def x_python(self, name: str) -> bool:
        """Whether a running container can be listed (python3 in it): the zip's check that the
        folder is there first; without it, `docker cp` itself says when it isn't."""
        with contextlib.suppress(Exception):
            return self.d.other_container(name).get("python") is not False
        return True

    async def container_zip(self, request):
        """A folder of a container image or running container as a .zip, streamed."""
        how, ref = await self.container_reader(request, need_python=False)
        fpath = diskinfo.norm(request.query.get("path", "/"))
        reader = await self.looking(lambda: self.reader_for(how, ref))()
        if how in ("image", "container") or await self.loop_run().run_in_executor(None, self.x_python, ref):
            await self.looking(lambda: reader.ls(fpath))()    # a folder that's there, before the download starts
        top = Path(fpath).name or re.sub(r"[:/]", "-", ref)
        return await zip_response(request, lambda: reader.tar_out(fpath), top, strip_first=True, errors=self.d.errors, reader=reader)

    # -- other containers: shown, their logs, started and stopped (never removed) --
    async def other_logs(self, request):
        self.node_only(request)
        name = request.match_info["name"]
        await self.loop_run().run_in_executor(None, self.d.other_container, name)
        tail = max(1, min(number(request.query.get("tail") or 1000, "tail"), 20000))
        e = await self.loop_run().run_in_executor(None, util.engine)
        r = await self.loop_run().run_in_executor(None, lambda: subprocess.run(
            [e, "logs", "--timestamps", "--tail", str(tail), name], capture_output=True, timeout=30))
        # Their stdout and stderr interleaved by time (each line starts with its timestamp).
        lines = (r.stdout + r.stderr).decode(errors="replace").splitlines()
        lines.sort(key=lambda ln: ln[:35])
        return web.Response(text="\n".join(lines[-tail:]), headers={"Cache-Control": "no-store"})

    async def other_action(self, request):
        self.need_admin(request)
        self.node_only(request)
        name, action = request.match_info["name"], request.match_info["action"]
        await self.loop_run().run_in_executor(None, self.d.other_container, name)
        e = await self.loop_run().run_in_executor(None, util.engine)
        r = await self.loop_run().run_in_executor(None, lambda: subprocess.run([e, action, name], capture_output=True,
                                                                          text=True, timeout=120))
        if r.returncode != 0:
            raise Refused(r.stderr.strip() or f"could not {action} {name}")
        return web.json_response({action: name})


def add(r: web.RouteTableDef, d: Daemon, h: Helpers) -> None:
    """Its routes on r, for daemon d (h: make_app's checks, and helpers sections share)."""
    Routes(d, h).register(r)
