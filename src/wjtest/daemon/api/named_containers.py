"""Containers by name: started from an image here, watched, a terminal in them."""

from __future__ import annotations

import contextlib
import json
import re
import subprocess

from aiohttp import web

from ...containers import containerfs
from ... import util
from ...providers.container import TARGETS as CONTAINER_TARGETS
from ..server import API, Daemon, Helpers, Refused, caller, headless_desktop, vnc_password, vnc_port


class Routes:
    """This section's routes (handlers as methods), for daemon d; h: make_app's checks, and
    the helpers sections share."""

    def __init__(self, d: Daemon, h: Helpers) -> None:
        self.d, self.h = d, h
        self.loop_run = self.h.loop_run
        # -- containers by name: started from an image here, watched, a terminal in them --
        self.CONTAINER_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}")
        # Used by other sections too (h.later).
        self.h.CONTAINER_NAME = self.CONTAINER_NAME
        self.h.container_for = self.container_for
        self.h.containers_from = self.containers_from
        self.h.node_only = self.node_only

    def register(self, r: web.RouteTableDef) -> None:
        """Its routes on r, in the order they match in."""
        r.get(API + "/docker/image")(self.docker_image_info)
        r.get(API + "/docker/registries")(self.docker_registries)
        r.get(API + "/docker/tags")(self.docker_tags)


    def docker_container(self, name: str) -> dict:
        """A container of the engine's, wjtest's or not, by name: what its page shows."""
        if not self.CONTAINER_NAME.fullmatch(name) or name.startswith(containerfs.BROWSE_PREFIX):
            raise web.HTTPNotFound(text=f"no container {name}")
        e = util.engine()
        if not e:
            raise web.HTTPNotFound(text="no container engine")
        r = subprocess.run([e, "container", "inspect", name], capture_output=True, text=True, timeout=30)
        try:
            x = json.loads(r.stdout)[0]
        except (ValueError, IndexError):
            raise web.HTTPNotFound(text=f"no container {name}") from None
        cfg, st = x.get("Config") or {}, x.get("State") or {}
        ports = sorted({f"{p.get('HostPort')}->{k}" for k, v in ((x.get("NetworkSettings") or {}).get("Ports") or {}).items()
                        for p in (v or []) if p.get("HostPort")})
        return {"name": x.get("Name", "").lstrip("/"), "id": x.get("Id", "")[:12], "image": cfg.get("Image", ""),
                "image_id": x.get("Image", "")[7:19], "state": st.get("Status", ""), "running": bool(st.get("Running")),
                "exit_code": st.get("ExitCode"), "started": st.get("StartedAt", ""), "finished": st.get("FinishedAt", ""),
                "created": x.get("Created", ""), "entrypoint": cfg.get("Entrypoint") or [], "cmd": cfg.get("Cmd") or [],
                "auto_remove": bool((x.get("HostConfig") or {}).get("AutoRemove")), "ports": ports,
                "wjtest": x.get("Name", "").lstrip("/").startswith("wjtest-"),
                "started_here": (cfg.get("Labels") or {}).get("wjtest.started") == "ui",
                "vnc_port": vnc_port(x), "vnc_password": vnc_password(x), "headless": headless_desktop(x)}


    def node_only(self, request) -> None:
        if caller(request).remote:
            raise web.HTTPForbidden(text="only this computer's own user can do that")

    def containers_from(self, request, images: bool = False) -> None:
        """From another computer, this node's containers are its admins' (started, watched, used,
        stopped, removed, looked into), and wjtest's own images everyone's to look into, as a
        VM's layers are (nodes are test servers). Containers that aren't
        wjtest's, and the node's own settings, stay node_only."""
        c = caller(request)
        if c.remote and not images and not c.admin:
            raise web.HTTPForbidden(text="containers on this computer are for computers with control of it")

    async def container_for(self, request, name: str) -> dict:
        """docker_container(name), refused from another computer unless it's one of wjtest's
        (a wjtest image's, or one started on the Docker page): others stay node_only."""
        x = await self.loop_run().run_in_executor(None, self.docker_container, name)
        if caller(request).remote and not (x.get("wjtest") or x.get("started_here")):
            raise web.HTTPForbidden(text=f"{name} isn't one of wjtest's containers: only this computer's own user can use it")
        return x

    def docker_image(self, ref: str) -> dict:
        """An image of the engine's in detail (its Details dialog): what it is, what it stands
        on (wjtest's), what it runs, the containers made from it, the layers it was built in."""
        e = util.engine()
        if not e or not ref or ref.startswith("-") or len(ref) > 300:
            raise web.HTTPNotFound(text=f"no image {ref}")
        r = subprocess.run([e, "image", "inspect", ref], capture_output=True, text=True, timeout=30)
        try:
            x = json.loads(r.stdout)[0]
        except (ValueError, IndexError):
            raise web.HTTPNotFound(text=f"no image {ref}") from None
        cfg = x.get("Config") or {}
        labels = cfg.get("Labels") or {}
        from ...providers import container as cp
        hist = subprocess.run([e, "history", "--no-trunc", "--format", "{{json .}}", x["Id"]], capture_output=True, text=True,
                              timeout=30).stdout.splitlines()
        layers = []
        for line in hist:
            with contextlib.suppress(ValueError):
                h = json.loads(line)
                layers.append({"created_by": re.sub(r"^/bin/sh -c (#\(nop\) )?", "", h.get("CreatedBy", ""))[:600],
                               "size": h.get("Size", ""), "created": h.get("CreatedSince", "") or h.get("CreatedAt", "")})
        ps = subprocess.run([e, "ps", "-a", "--filter", f"ancestor={x['Id']}", "--format", "{{json .}}"], capture_output=True,
                            text=True, timeout=30).stdout.splitlines()
        containers = []
        for line in ps:
            with contextlib.suppress(ValueError):
                c = json.loads(line)
                containers.append({"name": c.get("Names", ""), "state": c.get("State", ""), "status": c.get("Status", "")})
        base_pk = None
        tgt = labels.get("wjtest.target", "")
        if labels.get("wjtest.layer") == "base" and re.fullmatch(r"[a-z0-9][a-z0-9.-]*", tgt):
            # What the base installed (kept at its build), and what changed since the previous one.
            from ...catalog import blueprints
            pdir = cp.packages_dir()
            f = pdir / f"{tgt}-{x['Id'].removeprefix('sha256:')[:16]}.txt"
            if f.is_file():
                now = f.read_text()
                olds = sorted((p for p in pdir.glob(f"{tgt}-*.txt") if p != f and p.stat().st_mtime < f.stat().st_mtime
                               and re.fullmatch(rf"{re.escape(tgt)}-[0-9a-f]{{16}}\.txt", p.name)), key=lambda p: p.stat().st_mtime)
                before = next((p.read_text() for p in reversed(olds) if p.read_text() != now), None)
                base_pk = blueprints.package_diff(now, before)
        # Its target's network setting (the dialog's Settings tab), for wjtest's own images.
        from ...catalog.aliases import of as aliases_of
        net = {"target": tgt, "network": cp.network_allowed(tgt), "aliases": aliases_of(tgt),
               **dict(zip(("theme", "background"), cp.appearance_of(tgt), strict=True))} if tgt in CONTAINER_TARGETS else {}
        # What uses a tools layer or a saved one (what keeps it from being removed).
        from ...containers import envs
        used = {"users": envs.refs(x["Id"])} if labels.get("wjtest.layer") in ("tools", "tweak") else {}
        return {"headless": headless_desktop(x), **used, "ref": ref, "id": x["Id"][7:19], "tags": x.get("RepoTags") or [], "created": x.get("Created", ""),
                "base_packages": base_pk, **net,
                "size": x.get("Size", 0), "platform": f"{x.get('Os', '')}/{x.get('Architecture', '')}",
                "entrypoint": cfg.get("Entrypoint") or [], "cmd": cfg.get("Cmd") or [], "env": cfg.get("Env") or [],
                "workdir": cfg.get("WorkingDir", ""), "user": cfg.get("User", ""), "labels": labels,
                "layer": labels.get("wjtest.layer") or ("project" if labels.get("wjtest.project") else ""),
                "packages": (labels.get("wjtest.packages") or "").split(), "chain": cp.chain(e, x["Id"]) if labels else [],
                "layers": layers, "containers": containers}

    async def docker_image_info(self, request):
        """?ref=<a tag, or an id>: an image in detail. From another computer: wjtest's own images
        only (labelled wjtest.*)."""
        self.containers_from(request, images=True)
        out = await self.loop_run().run_in_executor(None, self.docker_image, request.query.get("ref", ""))
        if caller(request).remote and not any(k.startswith("wjtest.") for k in out.get("labels") or {}):
            raise web.HTTPForbidden(text="only wjtest's own images can be looked at from another computer")
        return web.json_response(out)

    async def docker_registries(self, request):
        """The registries this engine is logged in to: only which, and how (a login or a
        credential helper), read from the keys of its config, never a secret."""
        self.node_only(request)
        from ...containers import imagerefs
        out = await self.loop_run().run_in_executor(None, imagerefs.logins)
        return web.json_response([{**x, "login": imagerefs.login_line(x["registry"]) if x["registry"] != "*" else ""}
                                  for x in out])

    async def docker_tags(self, request):
        """?repo=: a repository's tags, to pick one (Docker Hub's API, else skopeo). Asked only
        once a repository is entered: no search while typing."""
        self.node_only(request)
        from ...catalog import blueprints
        from ...containers import imagerefs
        repo = request.query.get("repo", "").strip()
        if not blueprints.IMAGE_RE.match(repo):
            raise web.HTTPBadRequest(text="repo: a repository, like ubuntu or ghcr.io/acme/build-env")
        try:
            found = await self.loop_run().run_in_executor(None, imagerefs.tags, repo)
        except imagerefs.TagsError as e:
            raise Refused(str(e)) from None
        return web.json_response({"repo": imagerefs.parse(repo).name, "tags": found})


def add(r: web.RouteTableDef, d: Daemon, h: Helpers) -> None:
    """Its routes on r, for daemon d (h: make_app's checks, and helpers sections share)."""
    Routes(d, h).register(r)
