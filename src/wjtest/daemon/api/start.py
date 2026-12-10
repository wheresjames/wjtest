"""Start: uploads, plans and staged starts."""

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

import aiohttp
from aiohttp import web

from ...host import hostos
from ...catalog import layers, machines
from ...sharing import nodes
from ... import ui, util
from ...providers.container import TARGETS as CONTAINER_TARGETS
from .. import pools, server
from ..leases import LeaseError
from ..server import API, Caller, Daemon, Helpers, Refused, caller, form_options, has_build


class StageError(Exception):
    pass


class Routes:
    """This section's routes (handlers as methods), for daemon d; h: make_app's checks, and
    the helpers sections share."""

    def __init__(self, d: Daemon, h: Helpers) -> None:
        self.d, self.h = d, h
        self.loop_run = self.h.loop_run
        # -- Start's staged starts: what's picked made ready first, then started --
        # A pick: {where: "" | <node>, kind: vm | docker, machine (a machine's or a Docker target's
        # name) or make: {blueprint, desktop, arch} (a VM machine like that, found or added), env:
        # this computer's environment on it}. This computer prepares each: the machine added (marked
        # made_by = "start") or built, the environment's layer built (on a node, through its API:
        # the environments are this computer's); then each computer starts its own, or (a run) the
        # run starts here. One at a time per pick, the picks side by side.
        self.STAGED_KEEP = 50

    def register(self, r: web.RouteTableDef) -> None:
        """Its routes on r, in the order they match in."""
        r.post(API + "/uploads")(self.upload)
        r.post(API + "/uploads/forward")(self.upload_forward)
        r.post(API + "/start")(self.start_something)
        r.post(API + "/start/staged")(self.start_staged)
        r.get(API + "/start/staged")(self.start_staged_list)
        r.get(API + "/start/staged/{id}")(self.start_staged_get)
        r.get(API + "/disks/{guest}")(self.disk_detail)


    async def upload(self, request):
        """A file for Start, sent as it comes (application/octet-stream),
        ?name=its name. Kept until the starts that use it have it in their machines, or 24
        hours; at most [node] start_upload_mb (2048). {id, name, bytes}."""
        from ...checks import launch
        c = caller(request)
        name = launch.safe_name(request.query.get("name") or "", "upload")
        limit = int(server.node_config().get("start_upload_mb", 2048)) * 1024 * 1024
        await self.loop_run().run_in_executor(None, self.d.uploads_clean)
        await self.loop_run().run_in_executor(None, self.d.uploads_room, request.content_length or 0)
        uid = "u-" + secrets.token_hex(6)
        folder = self.d.uploads_dir() / uid
        folder.mkdir(parents=True)
        f = folder / name
        size = looked = 0
        try:
            with open(f, "wb") as out:
                async for chunk in request.content.iter_chunked(1 << 20):
                    size += len(chunk)
                    if size > limit:
                        raise Refused(f"{name}: more than {limit >> 20} MB ([node] start_upload_mb)")
                    out.write(chunk)
                    if size - looked >= 16 << 20:            # with whatever else is being sent
                        looked = size
                        out.flush()
                        await self.loop_run().run_in_executor(None, self.d.uploads_room, 0)
        except BaseException:
            # Off the event loop (a large partial file); it finishes even if this is cancelled.
            await self.loop_run().run_in_executor(None, server.rmtree_quietly, folder)
            raise
        (folder / "upload.json").write_text(json.dumps({"user": c.user, "name": name, "bytes": size,
                                                        "created": time.time()}))
        return web.json_response({"id": uid, "name": name, "bytes": size})

    async def upload_forward(self, request):
        """A file of this computer to a node's uploads, for a Start there (the browser only has
        its path; docs/web-ui.md, Start): {path, node}. This computer's own users. The node's
        {id, name, bytes}, as its POST /uploads answers. A folder: not yet."""
        c = caller(request)
        if c.remote:
            raise Refused("a path is a file of this computer: only its own users can send one on")
        body = await request.json()
        src = Path(os.path.expanduser(str(body.get("path") or ""))).resolve()
        if src.is_dir():
            raise Refused(f"{src} is a folder: copying a folder to another computer isn't possible yet")
        if not src.is_file():
            raise Refused(f"{src}: no such file here")
        n = self.d.remote.node(str(body.get("node") or ""))
        await self.d.remote.info(n)

        async def chunks():
            with open(src, "rb") as f:
                while True:
                    b = await self.loop_run().run_in_executor(None, f.read, 1 << 20)
                    if not b:
                        return
                    yield b
        headers = {"Content-Type": "application/octet-stream"}
        if request.headers.get("X-Wjtest-Origin"):
            headers["X-Wjtest-Origin"] = request.headers["X-Wjtest-Origin"]
        try:
            async with self.d.remote.session(n).post(self.d.remote.url(n, "uploads"), params={"name": src.name}, data=chunks(),
                                                 headers=headers) as r:
                text = await r.text()
                if r.status != 200:
                    raise Refused(f"{n.name}: {text.strip()[:300]}")
                return web.json_response(json.loads(text))
        except (TimeoutError, aiohttp.ClientError, OSError) as e:
            from ..remote import explain
            raise Refused(explain(n.name, e)) from None

    async def start_plan(self, c: Caller, body: dict) -> dict:
        """What a start brings in (launch.plan), its file looked at here: a path (this
        computer's own user), an upload, a link."""
        from ...checks import launch
        try:
            p = launch.plan(body)
            if p.get("src") == "path":
                if c.remote:
                    raise Refused("a path is a file or folder of the computer running wjtestd, for its own user: "
                                  "upload the file instead")
                path = Path(p["path"]).expanduser()
                if not path.exists():
                    raise Refused(f"{p['path']}: no such file or folder on {self.d.node_name}")
                p = launch.finish(p, path.name, path.is_dir())
                p["path"] = p["local"] = str(path.resolve())
                if p["action"] == "run" and launch.run_dir_of(p["path"]):
                    p["run_dir"] = launch.run_dir_of(p["path"])     # its [try]: the program to start
            elif p.get("src") == "upload":
                f = self.d.upload_file(p["upload"], c.user)
                p = launch.finish(p, f.name, False)
                p["local"] = str(f)
            elif p.get("src") == "url":
                p = launch.finish(p, p["name"], False)
        except launch.LaunchError as e:
            raise Refused(str(e)) from None
        return p

    def start_items(self, on) -> list[tuple[str, str, str]]:
        """A start's `on`: [(vm | container, machine or target, layer key or image)]. Each is a
        machine's name (vm:<machine>), container:<target> (docker:<target>), {machine, layer}
        (a layer of it: an environment's, Start's staged starts) or {container, image} (a tools
        image on the target)."""
        if isinstance(on, (str, dict)):
            on = [on]
        if not isinstance(on, list) or not on:
            raise Refused("on: the machines to start it on")
        if len(on) > 8:
            raise Refused("on: at most 8 machines at once")
        out = []
        for m in on:
            if isinstance(m, dict) and m.get("container"):
                out.append(("container", str(m["container"]), str(m.get("image") or "")))
            elif isinstance(m, dict) and m.get("machine"):
                out.append(("vm", str(m["machine"]), str(m.get("layer") or "")))
            elif isinstance(m, str) and m.startswith(("container:", "docker:")):
                out.append(("container", m.split(":", 1)[1], ""))
            elif isinstance(m, str) and m:
                out.append(("vm", m.removeprefix("vm:"), ""))
            else:
                raise Refused(f"on: {str(m)[:80]}: a machine, container:<target>, {{machine, layer}} or {{container, image}}")
        return list(dict.fromkeys(out))

    async def start_on_items(self, c: Caller, p: dict, items: list[tuple[str, str, str]], emulated: bool = False) -> dict:
        """The start itself: a container each, a lease each. {plan, leases, containers}."""
        from ...checks import launch
        from ...providers import qemu as qp
        vms, conts = [], []
        for kind, m, extra in items:
            if kind == "container":
                why = launch.fits(p, "linux", "", container=True)
                if why or m not in CONTAINER_TARGETS:
                    raise Refused(f"{m}: {why or 'not a container target'}")
                if c.remote and not c.admin:
                    raise web.HTTPForbidden(text="containers on this computer are for computers with control of it")
                conts.append((m, extra))
                continue
            g0 = self.d._guest(m)
            if "/" in m or g0.physical:
                raise Refused(f"{m}: a VM machine's name (real computers and running VMs come later)")
            if not g0.image():
                raise Refused(f"{m} isn't built yet")
            if extra and not layers.resolve(self.d.layout, g0, extra):
                raise Refused(f"{m} has no layer {extra}")
            from ...catalog.machines import CONSOLE
            why = launch.fits(p, g0.os, CONSOLE if g0["GUEST_DESKTOP_NAME"] == CONSOLE else "desktop")
            if why:
                raise Refused(f"{m}: {why}")
            if hostos.accel(g0.arch) == "tcg" and not emulated:
                raise Refused(f"{m} would run emulated here ({g0.arch} on {hostos.host_arch()}): many times slower")
            vms.append((m, extra))
        if p["action"] == "map" and vms and not qp.virtiofsd():
            raise Refused("mapping a folder into a VM needs virtiofsd on this computer: sudo apt install virtiofsd "
                          "(dnf install virtiofsd, pacman -S virtiofsd); or copy it instead")
        out, made = [], []
        for t, image in conts:
            made.append(await self.start_container(c, t, p, image))
        for m, layer in vms:
            g = self.d._guest(f"{m}/{self.d.instance_name('start-' + secrets.token_hex(2), c)}")
            extra = {"start": p}
            if p["action"] == "map":
                extra.update(share=p["path"], **({"share_rw": True} if p.get("writable") else {}))
            try:
                lease = self.d.start_on(g, layer or "setup", "temporary", c, display="headless", extra=extra)
            except LeaseError as e:
                raise Refused(str(e)) from None
            out.append(dict(lease.to_dict(time.time()), position=self.d.leases.position(lease)))
        return {"plan": p, "leases": out, "containers": made}

    async def start_something(self, request):
        """Something brought into machines, then handed over or checked:
        {action, git+ref | url | path | upload, writable?, on: [machine | container:<target> |
        {machine, layer} | {container, image}, ...]}. A temporary VM for each machine, on its
        current image (or the layer named), headless (watched in the browser); once it runs,
        `wjtest open` brings the thing in (lease.info: start, setup_job). A container target
        gets a shell container of its image (or of the tools image named), set up at once; from
        another computer, its admins'. {plan, leases, containers}."""
        c = caller(request)
        body = await request.json()
        p = await self.start_plan(c, body)
        return web.json_response(await self.start_on_items(c, p, self.start_items(body.get("on")), bool(body.get("emulated"))))

    async def start_container(self, c: Caller, target: str, p: dict, tools: str = "") -> dict:
        """Start on a container target: a shell container of its image, or of a tools image on it
        (an environment's: wjtest-tools:<key>), kept running, removed when stopped; the folder
        mounted (map) or the thing brought in by a job; {name, job}."""
        from ...containers import envs
        from ...checks import launch
        from ...providers import container as cp
        e = await self.loop_run().run_in_executor(None, util.engine)
        image = tools or f"wjtest-{target}"
        if tools and (not re.fullmatch(r"wjtest-tools:[0-9a-f]{8,64}", tools) or not e
                      or await self.loop_run().run_in_executor(None, envs.target_of, e, tools) != target):
            raise Refused(f"{tools}: not a tools image on {target}")
        if not e or (await self.loop_run().run_in_executor(None, lambda: subprocess.run(
                [e, "image", "inspect", image], capture_output=True))).returncode != 0:
            raise Refused(f"{target} isn't built (Machines › Docker)")
        name = f"wjtest-{target}-s{secrets.token_hex(3)}"
        work = launch.container_dir(p)
        mounts = ["-v", f"{p['path']}:{work}{'' if p.get('writable') else ':ro'}"] if p["action"] == "map" else []
        cmd = [e, "run", "-d", "--name", name, "--label", "wjtest.started=start", "--init", "--rm",
               *cp.network_args(target), *mounts, "-w", launch.CONTAINER_WORK, "--entrypoint", "sleep", image, "infinity"]
        r = await pools.long(subprocess.run, cmd, capture_output=True, text=True, timeout=300)
        if r.returncode != 0:
            raise Refused(r.stderr.strip() or f"could not start a container from {image}")
        self.d._emit("container", {"event": "started", "name": name, "image": image})
        argv = launch.open_argv(f"container:{name}", p, p.get("local", ""), dest=work)
        upload = p.get("upload")

        def done(_job: dict) -> None:
            if upload:
                self.d.upload_done(upload)
        job = self.d.jobs.submit(argv, cwd=str(self.d.layout.root), env=self.d._env(), title=f"{launch.describe(p)} in {name}",
                            user=c.user, refs=[name], after=done)
        # Its terminal opens in the folder: the one brought in, or the one a file went into.
        cwd = work if p["action"] in ("terminal", "map") or p.get("is_dir") \
            else launch.unpack_dir(work) if p.get("unpack") else launch.CONTAINER_WORK
        return {"name": name, "job": job["id"], "dir": cwd}


    def staged_save(self, rec: dict, **kw) -> None:
        rec.update(kw, updated=time.time())
        with contextlib.suppress(OSError):
            path = self.d.layout.state / "staged.json"
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps([self.staged_view(x) for x in sorted(self.d.staged.values(), key=lambda x: x["created"])], indent=1))
            tmp.replace(path)
        self.d._emit("start",{"event": rec["state"], "id": rec["id"], "error": rec.get("error", "")})

    async def node_call(self, node: str, method: str, path: str, body=None):
        """A node's API, as this computer (its user there)."""
        from ..remote import explain
        n = self.d.remote.node(node)
        try:
            async with self.d.remote.session(n).request(method, self.d.remote.url(n, path), json=body,
                                                   timeout=aiohttp.ClientTimeout(total=120)) as r:
                text = await r.text()
                if r.status != 200:
                    raise StageError(f"{node}: {text.strip()[:300] or r.status}")
                return json.loads(text) if text.strip() else None
        except (TimeoutError, aiohttp.ClientError, OSError) as e:
            raise StageError(explain(node, e)) from None

    async def wait_staged_job(self, pk: dict, where: str, jid: str, what: str) -> dict:
        """Until a job here or on the node ends; its state in the pick (the UI shows its progress)."""
        pk.update(step=what, job=jid, job_where=where)
        rec = pk["_rec"]
        self.staged_save(rec)
        while True:
            j = await self.node_call(where, "GET", f"jobs/{jid}") if where else self.d.jobs.get(jid)
            if j and j.get("state") not in ("queued", "running"):
                if j.get("state") != "done":
                    raise StageError(f"{what} {j.get('state')} (job {jid}{f' on {where}' if where else ''})")
                return j
            await asyncio.sleep(2)

    def job_output(self, jid: str) -> str:
        with contextlib.suppress(OSError):
            return self.d.jobs.log_path(jid).read_text(errors="replace")
        return ""

    async def staged_vms(self, where: str) -> list[dict]:
        t = await self.node_call(where, "GET", "targets") if where else await self.loop_run().run_in_executor(None, self.d.targets)
        return [g for g in (t or {}).get("vms") or [] if not g.get("physical")]

    async def staged_machine(self, pk: dict) -> str:
        """The VM machine a pick is on: its own, or (make) one like it there, added when there's none."""
        where = pk["where"]
        rows = await self.staged_vms(where)
        mk = pk.get("make")
        if not mk:
            row = next((g for g in rows if g["guest"] == pk["machine"]), None)
            if not row:
                raise StageError(f"no machine {pk['machine']}{f' on {where}' if where else ''}")
            return row["guest"]
        bp, desk, arch = mk["blueprint"], mk.get("desktop") or "", mk["arch"]
        like = [g for g in rows if g.get("catalog") == bp and (g.get("desktop") or "") == desk and g.get("arch") == arch]
        like.sort(key=lambda g: (not g.get("image"), g["guest"]))           # a built one first
        if like:
            pk["note"] = f"uses {like[0]['guest']}, which is there already"
            return like[0]["guest"]
        base = machines.default_name(bp, desk or None)
        taken = {g["guest"] for g in rows} | (set(machines.names()) if not where else set())
        name = next(n for n in [base, f"{base}-{arch}", *(f"{base}-{i}" for i in range(2, 50))] if n not in taken)
        pk.update(step=f"adding the machine {name}")
        self.staged_save(pk["_rec"])
        if where:
            await self.node_call(where, "POST", "machines", {"from": bp, "desktop": desk or None, "arch": arch, "name": name,
                                                       "made_by": "start", "build": False})
        else:
            try:
                await self.loop_run().run_in_executor(None, lambda: machines.add(bp, desktop=desk or None, name=name, arch=arch,
                                                                            made_by="start"))
            except ui.Fatal as e:
                raise StageError(str(e)) from None
            self.d._emit("machine", {"event": "added", "name": name})
        pk["note"] = f"added {name} (marked: made by Start)"
        pk["made"] = name
        return name

    async def staged_vm_built(self, pk: dict, m: str) -> None:
        """The machine built: now, when it isn't (or its build that's running, waited for)."""
        where = pk["where"]
        row = next((g for g in await self.staged_vms(where) if g["guest"] == m), None)
        if row and row.get("image"):
            return
        running = next((b for b in (row or {}).get("building") or [] if b.get("id") and b.get("action") in ("create", "update")), None)
        if running:
            jid = running["id"]
        elif where:
            jid = (await self.node_call(where, "POST", f"images/{m}/create"))["id"]
        else:
            jid = self.d.submit_command(["vm", "create", m], None, {}, user=pk["_rec"]["user"])["id"]
        await self.wait_staged_job(pk, where, jid, f"building {m}")

    async def staged_vm_env(self, pk: dict, m: str) -> str:
        """The environment's layer on the machine (built here, or on the node through its API): its key."""
        from ...containers import envs
        where, env = pk["where"], pk["env"]
        ref = f"vm:{where}/{m}" if where else f"vm:{m}"
        if pk.get("make"):
            # Made for it: put there, as Machines shows it (Add machine's environment does the same).
            with contextlib.suppress(ui.Fatal):
                await self.loop_run().run_in_executor(None, envs.place, env, ref)
        job = self.d.submit_command(["vm", "tools", f"{env}@{ref}"], None, {}, user=pk["_rec"]["user"])
        await self.wait_staged_job(pk, "", job["id"], f"{env} on {m}")
        keys = re.findall(r"\btools-[0-9a-f]{8}-[0-9a-f]{12}\b", self.job_output(job["id"]))
        if not keys:
            raise StageError(f"{env} on {m}: its build said no layer (job {job['id']})")
        return keys[-1]

    async def staged_docker(self, pk: dict) -> str:
        """The Docker target built (here or on the node); with an environment (this computer's
        Docker only), its tools image."""
        from ...containers import envs
        from ...providers import container as cp
        where, t, env = pk["where"], pk["machine"], pk.get("env") or ""
        if where:
            c = await self.node_call(where, "GET", "containers")
            row = next((x for x in (c or {}).get("targets") or [] if x["target"] == t), None)
            if not row:
                raise StageError(f"no Docker target {t} on {where}")
            if not row.get("built"):
                job = await self.node_call(where, "POST", f"containers/{t}/build")
                await self.wait_staged_job(pk, where, job["id"], f"building {t}")
            return ""
        if t not in CONTAINER_TARGETS:
            raise StageError(f"no Docker target {t}")
        e = await self.loop_run().run_in_executor(None, util.engine)
        if not e:
            raise StageError("no container engine here")
        if not env:
            if not await self.loop_run().run_in_executor(None, cp.image_id, e, cp.image_name(t)):
                job = self.d.submit_command(["container", "build", t], None, {}, user=pk["_rec"]["user"])
                await self.wait_staged_job(pk, "", job["id"], f"building {t}")
            return ""
        if pk.get("make"):
            with contextlib.suppress(ui.Fatal):
                await self.loop_run().run_in_executor(None, envs.place, env, t)
        job = self.d.submit_command(["container", "tools", f"{env}@{t}"], None, {}, user=pk["_rec"]["user"])
        await self.wait_staged_job(pk, "", job["id"], f"{env} on {t}")
        imgs = re.findall(r"\bwjtest-tools:[0-9a-f]{8,64}\b", self.job_output(job["id"]))
        if not imgs:
            raise StageError(f"{env} on {t}: its build said no image (job {job['id']})")
        return imgs[-1]

    async def staged_pick(self, pk: dict) -> None:
        pk["state"] = "working"
        try:
            if pk["kind"] == "vm":
                m = await self.staged_machine(pk)
                await self.staged_vm_built(pk, m)
                key = await self.staged_vm_env(pk, m) if pk.get("env") else ""
                pk["item"] = {"machine": m, "layer": key} if key else m
                w = f"{pk['where']}/" if pk["where"] else ""
                pk["spec"] = f"{pk['env']}@vm:{w}{m}" if key else f"vm:{w}{m}"
                pk["machine"] = m
            else:
                image = await self.staged_docker(pk)
                pk["item"] = {"container": pk["machine"], "image": image} if image else f"container:{pk['machine']}"
                pk["spec"] = f"docker:{pk['env']}@{pk['machine']}" if pk.get("env") else f"docker:{pk['machine']}"
            pk.update(state="ready", step="ready", job="", job_where="")
        except (StageError, Refused, web.HTTPException, ui.Fatal) as e:
            pk.update(state="failed", error=getattr(e, "text", None) or str(e))
        except Exception as e:  # noqa: BLE001
            pk.update(state="failed", error=f"{type(e).__name__}: {e}")
        self.staged_save(pk["_rec"])

    async def staged_go(self, rec: dict, c: Caller, p: dict | None, opts: dict | None) -> None:
        picks = rec["picks"]
        await asyncio.gather(*(self.staged_pick(pk) for pk in picks))
        bad = [pk for pk in picks if pk["state"] != "ready"]
        if bad:
            self.staged_save(rec, state="failed", error="; ".join(f"{pk['label']}: {pk.get('error')}" for pk in bad))
            return
        self.staged_save(rec, state="starting")
        try:
            if rec["mode"] == "run":
                from ...run import core
                o = {**opts, "on": [pk["spec"] for pk in picks] + list(opts.get("on") or [])}
                job = self.d.submit_command(["run", *core.to_argv(o)], None, {}, user=c.user, remote=c.remote)
                self.staged_save(rec, state="started", job=job["id"])
                return
            results = []
            by: dict[str, list] = {}
            for pk in picks:
                by.setdefault(pk["where"], []).append(pk["item"])
            for where, items in by.items():
                if where:
                    body = {**rec["request"], "on": items}
                    body.pop("path", None)
                    if rec["uploads"].get(where):
                        body["upload"] = rec["uploads"][where]
                    results.append({"w": where, "r": await self.node_call(where, "POST", "start", body)})
                else:
                    results.append({"w": "", "r": await self.start_on_items(c, p, self.start_items(items), bool(rec["request"].get("emulated")))})
            self.staged_save(rec, state="started", results=results)
        except (StageError, Refused, web.HTTPException) as e:
            self.staged_save(rec, state="failed", error=getattr(e, "text", None) or str(e))

    def staged_view(self, rec: dict) -> dict:
        return {k: v for k, v in rec.items() if not k.startswith("_")} | {
            "picks": [{k: v for k, v in pk.items() if not k.startswith("_") and k != "item"} for pk in rec["picks"]]}

    async def start_staged(self, request):
        """Start with what isn't ready yet (Start's Where): {mode: start | run, request (POST
        /start's body without on; a run: /runs/start's), picks: [pick], uploads: {node: its
        upload id}}. This computer's own users. {id, ...}: GET /start/staged/<id> as it goes."""
        from ...containers import envs
        c = caller(request)
        if c.remote:
            raise web.HTTPForbidden(text="a staged start is its computer's own user's (it uses that computer's environments)")
        body = await request.json()
        mode = body.get("mode") or "start"
        if mode not in ("start", "run"):
            raise Refused("mode: start or run")
        req = body.get("request") or {}
        picks = body.get("picks") or []
        if not isinstance(picks, list) or not 1 <= len(picks) <= 8:
            raise Refused("picks: 1 to 8")
        known = {n.name for n in nodes.all_nodes(self.d.layout)}
        have_envs = await self.loop_run().run_in_executor(None, envs.user_envs)
        out = []
        for x in picks:
            x = x if isinstance(x, dict) else {}
            where, kind, env = str(x.get("where") or ""), x.get("kind"), str(x.get("env") or "")
            mk = x.get("make") if isinstance(x.get("make"), dict) else None
            if where and where not in known:
                raise Refused(f"no computer {where} (Settings › remote computers)")
            if kind not in ("vm", "docker"):
                raise Refused("a pick's kind: vm or docker")
            if env and env not in have_envs:
                if not envs.is_combined(env):
                    raise Refused(f"no environment {env} here")
                try:
                    envs.levels_of(env, have_envs)          # a+b, a@b: each of them here, and they go together
                except ValueError as ex:
                    raise Refused(f"{env}: {ex}") from None
            if kind == "docker" and env and where:
                raise Refused(f"{env} on {where}'s Docker: environments go on this computer's Docker, and on any computer's VMs")
            if kind == "docker" and where and mode == "run":
                raise Refused(f"a run from here uses this computer's Docker: start it from {where}'s own Start page")
            if mk:
                if kind != "vm" or not mk.get("blueprint") or not mk.get("arch"):
                    raise Refused("make: {blueprint, desktop, arch}, for a VM")
                mk = {"blueprint": str(mk["blueprint"]), "desktop": str(mk.get("desktop") or ""), "arch": str(mk["arch"])}
                label = mk["blueprint"] + (f" ({mk['desktop']})" if mk["desktop"] else "")
            elif x.get("machine"):
                label = str(x["machine"])
            else:
                raise Refused("a pick: a machine, or make")
            label = (f"{envs.label(env)} on " if env else "") + label + (f" on {where}" if where else "")
            out.append({"where": where, "kind": kind, "machine": str(x.get("machine") or ""), "env": env,
                        **({"make": mk} if mk else {}), "label": label, "state": "waiting", "step": "", "job": "",
                        "job_where": "", "error": "", "note": ""})
        p = opts = None
        if mode == "run":
            if not req.get("git"):
                if not req.get("source"):
                    raise Refused("a git URL, or a folder of this computer")
                self.h.node_path(request, req["source"])     # this computer's own user only
            try:
                opts = form_options(req)
            except ValueError as e:
                raise Refused(str(e)) from None
            if not has_build(opts):
                raise Refused("which command?")
        elif any(not pk["where"] for pk in out):
            p = await self.start_plan(c, req)                           # refused now, not after a build
        rid = "s-" + secrets.token_hex(4)
        rec = {"id": rid, "mode": mode, "user": c.user, "created": time.time(), "updated": time.time(),
               "state": "preparing", "error": "", "picks": out, "request": req, "results": [], "job": "",
               "uploads": {str(k): str(v) for k, v in (body.get("uploads") or {}).items()}}
        for pk in out:
            pk["_rec"] = rec
        self.d.staged[rid] = rec
        for old in sorted(self.d.staged.values(), key=lambda x: x["created"])[:-self.STAGED_KEEP]:
            if old["state"] in ("started", "failed"):
                self.d.staged.pop(old["id"], None)
        rec["_task"] = asyncio.create_task(self.staged_go(rec, c, p, opts))
        self.staged_save(rec)
        return web.json_response(self.staged_view(rec))

    async def start_staged_list(self, request):
        """The caller's staged starts, newest first (Start's Recent: one that failed before it
        started anything has no job of its own to list it by)."""
        c = caller(request)
        if c.remote:
            return web.json_response([])
        mine = [x for x in self.d.staged.values() if x["user"] == c.user]
        return web.json_response([self.staged_view(x) for x in sorted(mine, key=lambda x: -x["created"])])

    async def start_staged_get(self, request):
        c = caller(request)
        rec = self.d.staged.get(request.match_info["id"])
        if not rec or (c.remote or rec["user"] != c.user and not c.admin):
            raise web.HTTPNotFound(text="no such start")
        return web.json_response(self.staged_view(rec))

    async def disk_detail(self, request):
        g = self.d._guest(request.match_info["guest"])
        return web.json_response(await self.loop_run().run_in_executor(None, self.d.disk_detail, g,
                                                                  request.query.get("id", "")))


def add(r: web.RouteTableDef, d: Daemon, h: Helpers) -> None:
    """Its routes on r, for daemon d (h: make_app's checks, and helpers sections share)."""
    Routes(d, h).register(r)
