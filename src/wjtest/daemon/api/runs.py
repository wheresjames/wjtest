"""Jobs, runs (recorded here, run by the CLI) and the node user's run recipes."""

from __future__ import annotations

import contextlib
import os
import re
import secrets
import subprocess
import tempfile
import time
from pathlib import Path
from urllib.parse import quote, unquote

from aiohttp import web

from ... import agents, util
from ...run import options
from ..runs import ACTIVE as RUN_ACTIVE
from ..server import API, Caller, Daemon, Helpers, Refused, caller, form_options, has_build, number, timestamp


class Routes:
    """This section's routes (handlers as methods), for daemon d; h: make_app's checks, and
    the helpers sections share."""

    def __init__(self, d: Daemon, h: Helpers) -> None:
        self.d, self.h = d, h
        self.need_admin, self.node_path, self.loop_run = self.h.need_admin, self.h.node_path, self.h.loop_run

    def register(self, r: web.RouteTableDef) -> None:
        """Its routes on r, in the order they match in."""
        r.get(API + "/run-options")(self.run_options)
        r.post(API + "/jobs")(self.new_job)
        r.get(API + "/jobs")(self.list_jobs)
        r.get(API + "/jobs/{id}/status")(self.job_status)
        r.get(API + "/jobs/{id}")(self.get_job)
        r.get(API + "/jobs/{id}/log")(self.job_log)
        r.delete(API + "/jobs/{id}")(self.cancel_job)
        r.post(API + "/runs")(self.new_run)
        r.get(API + "/runs")(self.list_runs)
        r.get(API + "/runs/{id}")(self.get_run)
        r.get(API + "/runs/{id}/files/{path:.+}")(self.run_file)
        r.get(API + "/runs/{id}/artifacts/{path:.+}")(self.run_artifact)
        r.patch(API + "/runs/{id}")(self.patch_run)
        r.post(API + "/runs/{id}/log")(self.run_output)
        r.get(API + "/runs/{id}/log")(self.run_log)
        r.delete(API + "/runs/{id}")(self.stop_or_delete_run)
        r.post(API + "/runs/start")(self.start_run)
        r.post(API + "/runs/sequence")(self.start_sequence)
        r.get(API + "/recipes")(self.list_recipes)
        r.put(API + "/recipes/{name}")(self.save_recipe)
        r.post(API + "/recipes/{name}/preview")(self.preview_recipe)
        r.get(API + "/recipes/{name}/files/{path:.+}")(self.recipe_file)
        r.get(API + "/templates")(self.list_templates)
        r.delete(API + "/recipes/{name}")(self.delete_recipe)
        r.post(API + "/recipes/{name}/run")(self.run_recipe)
        r.get(API + "/examples")(self.list_examples)
        r.post(API + "/runs/{id}/again")(self.run_again)
        r.post(API + "/runs/{id}/rebuild")(self.rebuild_run)
        r.get(API + "/git/refs")(self.git_refs)
        r.post(API + "/runs/detect")(self.detect_run)
        r.get(API + "/runs/detect/{id}")(self.detect_run_get)
        r.post(API + "/runs/{id}/discard")(self.discard_run)


    async def run_options(self, request):
        """`wjtest run`'s options table (run/options.py): what the UI's Start shows as a command line."""
        return web.json_response({"options": options.describe(), "extras": list(options.EXTRAS)})

    # -- jobs --
    async def new_job(self, request):
        c = self.need_admin(request)
        body = await request.json()
        job = self.d.submit_command(list(body.get("argv", [])), body.get("cwd"), body.get("env", {}),
                               force=bool(body.get("force")), user=c.user, remote=c.remote)
        return web.json_response(job)

    async def list_jobs(self, request):
        """The newest jobs; ?before=<time> the ones before (the Activity page's older history)."""
        q = request.query
        return web.json_response(self.d.store.jobs(max(1, min(number(q.get("limit", 50), "limit"), 1000)),
                                              timestamp(q.get("before"), "before")))

    async def job_status(self, request):
        """A job's state and the latest line of its log (a build's row in a tree shows it)."""
        job = self.d.jobs.get(request.match_info["id"])
        if not job:
            raise web.HTTPNotFound(text="no such job")
        line = ""
        with contextlib.suppress(OSError):
            with open(self.d.jobs.log_path(job["id"]), "rb") as f:
                f.seek(0, os.SEEK_END)
                f.seek(max(0, f.tell() - 8192))
                text = f.read().decode(errors="replace")
            text = re.sub(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07]*\x07", "", text)
            lines = [ln.rsplit("\r", 1)[-1].strip() for ln in text.replace("\r\n", "\n").split("\n")]
            line = next((ln for ln in reversed(lines) if ln), "")
        if job["state"] == "queued" and not line:
            line = job.get("note") or ""     # waiting its turn: why
        # A download's line (util.curl: "downloading <name>: 45% of 570 MB (...)"): its percent,
        # for the row's bar.
        m = re.match(r"(?:==> )?downloading (\S+): (?:(\d+)% of|\d+ MB)", line)
        if not m:
            # A container build pulling its base image (BuildKit: "#4 sha256:… 12.58MB / 30.07MB 0.8s").
            dm = re.search(r"([\d.]+)\s*([kMG]B) / ([\d.]+)\s*([kMG]B)", line)
            if dm:
                unit = {"kB": 1e3, "MB": 1e6, "GB": 1e9}
                done, total = float(dm.group(1)) * unit[dm.group(2)], float(dm.group(3)) * unit[dm.group(4)]
                if total > 0:
                    return web.json_response({"id": job["id"], "state": job["state"], "rc": job.get("rc"), "title": job.get("title"),
                                              "started": job.get("started"), "line": f"pulling the image: {dm.group(1)}{dm.group(2)} of {dm.group(3)}{dm.group(4)}",
                                              "progress": min(100, int(100 * done / total)), "download": None})
        return web.json_response({"id": job["id"], "state": job["state"], "rc": job.get("rc"), "title": job.get("title"),
                                  "started": job.get("started"), "line": line[:300],
                                  "progress": int(m.group(2)) if m and m.group(2) else None,
                                  "download": m.group(1).rstrip(":") if m and job["state"] == "running" else None})

    async def get_job(self, request):
        job = self.d.jobs.get(request.match_info["id"])
        if not job:
            raise web.HTTPNotFound(text="no such job")
        return web.json_response(job)

    async def job_log(self, request):
        jid = request.match_info["id"]
        if not self.d.jobs.get(jid):
            raise web.HTTPNotFound(text="no such job")
        resp = web.StreamResponse(headers={"Content-Type": "text/plain; charset=utf-8", "Cache-Control": "no-store"})
        await resp.prepare(request)
        if request.query.get("follow"):
            async for chunk in self.d.jobs.follow(jid):
                await resp.write(chunk)
        else:
            # Off the event loop: a build's log runs to megabytes.
            await resp.write(await self.loop_run().run_in_executor(None, util.read_part, self.d.jobs.log_path(jid)))
        await resp.write_eof()
        return resp

    async def cancel_job(self, request):
        c = caller(request)
        job = self.d.jobs.get(request.match_info["id"])
        if job and c.remote and not c.admin and job.get("user") != c.user:
            raise web.HTTPForbidden(text=f"{job['id']} is {job.get('user')}'s")
        return web.json_response({"cancelled": self.d.jobs.cancel(request.match_info["id"])})

    # -- runs: recorded here, run by the CLI --
    @staticmethod
    def done_for(run: dict | None, c: Caller) -> bool:
        """A run this computer did for a paired computer (--on <node>/host, its Android devices:
        its target's "for"): the only runs here that computer sees."""
        return bool(run and run.get("user") == c.user and (run.get("target") or {}).get("for") == c.user)

    def own_run(self, request) -> dict:
        """A run of the caller's: its own user's here; for a paired computer, only a run this
        computer did for it (done_for)."""
        c = caller(request)
        run = self.d.runs.get(request.match_info["id"])
        if c.remote and not self.done_for(run, c):
            raise web.HTTPForbidden(text="runs are recorded on the node of the CLI that runs them")
        if not run:
            raise web.HTTPNotFound(text="no such run")
        if not c.admin and run.get("user") != c.user:
            raise web.HTTPForbidden(text=f"{run['id']} is {run.get('user')}'s")
        return run

    async def new_run(self, request):
        c = caller(request)
        if c.remote:
            raise web.HTTPForbidden(text="runs are recorded on the node of the CLI that runs them")
        try:
            return web.json_response(self.d.runs.create(await request.json(), c.user))
        except ValueError as e:
            raise Refused(str(e)) from e

    async def list_runs(self, request):
        """The runs, newest first. A paired computer: only those this computer did for it (its
        dashboard there shows them running)."""
        c = caller(request)
        q = request.query
        limit = max(1, min(number(q.get("limit", 50), "limit"), 1000))
        if c.remote:
            return web.json_response([r for r in self.d.runs.list(1000) if self.done_for(r, c)][:limit])
        return web.json_response(self.d.runs.list(limit, q.get("set") or None, q.get("project") or None,
                                                  timestamp(q.get("before"), "before")))

    def report_root(self, run: dict) -> Path | None:
        """The folder with the run's report (wjtest-report.html): its own, or its run's (a
        target's folder in a test run, a run on several targets)."""
        from ...reporting import HTML
        if not run.get("dir"):
            return None
        d = Path(run["dir"])
        return next((p for p in (d, d.parent) if (p / HTML).is_file()), None)

    async def get_run(self, request):
        from ...reporting import PDF
        run = self.own_run(request)
        root = await self.loop_run().run_in_executor(None, self.report_root, run)
        return web.json_response({**run, "report": {"pdf": (root / PDF).is_file()} if root else None})

    async def run_file(self, request):
        """A file of the run's report folder: the report (wjtest-report.html, .pdf) and what it
        links to (logs, artifacts, screenshots). Served sandboxed: no script runs with the UI's
        rights, whatever the file is."""
        run = self.own_run(request)
        root = self.report_root(run)
        if root is None:
            raise web.HTTPNotFound(text="this run has no report")
        f = (root / unquote(request.match_info["path"])).resolve()
        if not f.is_relative_to(root.resolve()) or not f.is_file():
            raise web.HTTPNotFound(text="no such file")
        headers = {"Content-Security-Policy": "sandbox; default-src 'self' data:; style-src 'unsafe-inline'; img-src 'self' data:",
                   "X-Content-Type-Options": "nosniff", "Cache-Control": "no-store"}
        if f.suffix.lower() in (".txt", ".log", ".md", ".json", ".xml"):
            headers["Content-Type"] = "text/plain; charset=utf-8"
        elif f.suffix.lower() == ".pdf":
            # Browsers' PDF viewers don't open under a sandbox policy; a PDF runs no script here.
            headers = {"Content-Type": "application/pdf", "X-Content-Type-Options": "nosniff", "Cache-Control": "no-store"}
        return web.FileResponse(f, headers=headers)

    async def run_artifact(self, request):
        """One of the run's artifacts, to download: a file of its artifacts folder, whatever it is,
        saved rather than shown (no script runs with the UI's rights)."""
        run = self.own_run(request)
        if not run.get("dir"):
            raise web.HTTPNotFound(text="this run kept no artifacts")
        root = (Path(run["dir"]) / "artifacts").resolve()
        f = (root / unquote(request.match_info["path"])).resolve()
        if not f.is_relative_to(root) or not f.is_file():
            raise web.HTTPNotFound(text="no such artifact")
        name = f.name.replace('"', "")
        return web.FileResponse(f, headers={
            "Content-Type": "application/octet-stream", "X-Content-Type-Options": "nosniff", "Cache-Control": "no-store",
            "Content-Security-Policy": "sandbox; default-src 'none'",
            "Content-Disposition": f"attachment; filename=\"{name}\"; filename*=UTF-8''{quote(f.name)}"})

    async def patch_run(self, request):
        run = self.own_run(request)
        return web.json_response({"stop": self.d.runs.update(run["id"], await request.json())})

    async def run_output(self, request):
        run = self.own_run(request)
        return web.json_response({"stop": self.d.runs.append(run["id"], await request.read())})

    async def run_log(self, request):
        run = self.own_run(request)
        resp = web.StreamResponse(headers={"Content-Type": "text/plain; charset=utf-8", "Cache-Control": "no-store"})
        await resp.prepare(request)
        if request.query.get("follow"):
            async for chunk in self.d.runs.follow(run["id"]):
                await resp.write(chunk)
        else:
            p = self.d.runs.log_path(run["id"])
            tail = number(request.query["tail"], "tail") if request.query.get("tail") else 0

            def read() -> bytes:              # off the event loop: a run's log runs to 20 MB
                if not tail:
                    return util.read_part(p)
                # The last bytes only (the Hardware page's live lines), from a line's start.
                size = util.file_size(p)
                data = util.read_part(p, max(0, size - tail))
                return data if size <= tail else data.split(b"\n", 1)[-1]
            await resp.write(await self.loop_run().run_in_executor(None, read))
        await resp.write_eof()
        return resp

    async def stop_or_delete_run(self, request):
        """A running run is asked to stop (its CLI does what Ctrl+C does); an ended one is
        deleted (record and log; never its directory)."""
        run = self.own_run(request)
        if run["state"] in RUN_ACTIVE:
            return web.json_response({"stopping": self.d.runs.request_stop(run["id"])})
        if run.get("kept"):
            await self.loop_run().run_in_executor(None, self.d.discard_run, run)
        self.d.runs.delete(run["id"])
        return web.json_response({"deleted": run["id"]})

    async def start_run(self, request):
        """New run from the UI: {git, ref, on, packages, command, setup,
        artifacts, keep_failed, env, save, name} → the job that runs it."""
        c = self.need_admin(request)
        b = await request.json()
        from ...run import core
        if not b.get("git"):
            if not b.get("source"):
                raise Refused("a git URL, or a folder of this computer")
            self.node_path(request, b["source"])             # this computer's own user only
        try:
            opts = form_options(b)
        except ValueError as e:
            raise Refused(str(e)) from None
        if not has_build(opts):
            raise Refused("which command?")
        # On the event loop: a job's task is made there (parsing the options is quick).
        return web.json_response(self.d.submit_command(["run", *core.to_argv(opts)], None, {}, user=c.user, remote=c.remote))

    async def start_sequence(self, request):
        """Runs one after another: {name, items: [/runs/start's body, with
        its title]} → [the jobs], queued at once, each starting when the one before ends well."""
        c = self.need_admin(request)
        b = await request.json()
        from ...run import core
        items = b.get("items")
        if not isinstance(items, list) or not items or not all(isinstance(x, dict) for x in items):
            raise Refused("items: a list of runs")
        rests, titles = [], []
        for i, x in enumerate(items, 1):
            title = str(x.get("title") or f"run {i}")[:80]
            if not x.get("git"):
                raise Refused(f"{title}: a git URL")
            try:
                opts = form_options(x)
            except ValueError as e:
                raise Refused(f"{title}: {e}") from None
            if not has_build(opts):
                raise Refused(f"{title}: which command?")
            opts.pop("save", None)
            rests.append(core.to_argv(opts))
            titles.append(title)
        name = str(b.get("name") or "sequence")[:60]
        return web.json_response(self.d.submit_sequence(rests, name=name, titles=titles, user=c.user, remote=c.remote))

    # -- recipes: the node user's ~/.config/wjtest/runs.d --
    def own_node(self, request) -> Caller:
        c = self.need_admin(request)
        if c.remote:
            raise web.HTTPForbidden(text="recipes are the node user's own")
        return c

    async def list_recipes(self, request):
        self.own_node(request)
        from ...run import recipes
        return web.json_response([{"name": k, **{kk: vv for kk, vv in v.items() if not kk.startswith("_")},
                                   "from": v.get("_from"), "editable": recipes.editable(v),
                                   "files": recipes.pack_files(v), "notes": v.get("_notes") or []}
                                  for k, v in recipes.load_all(None).items()])

    async def save_recipe(self, request):
        self.own_node(request)
        from ...run import recipes
        r, files = self.recipe_of(await request.json())
        f = recipes.save(request.match_info["name"], r, files)
        self.d.agent_made(f"recipe:{request.match_info['name']}")
        return web.json_response({"name": request.match_info["name"], "file": str(f)})

    async def preview_recipe(self, request):
        """What Save recipe would write, written nowhere: Start's Review, As a file."""
        self.own_node(request)
        from ...run import recipes
        name = request.match_info["name"]
        r, files = self.recipe_of(await request.json())
        f, text, is_pack = recipes.planned(name, r, files)
        loose = recipes.recipes_dir() / f"{name}.toml"
        return web.json_response({"name": name, "file": str(f), "text": text, "exists": f.is_file(),
                                  "pack": str(f.parent) if is_pack else None,
                                  "files": sorted(k for k, v in (files or {}).items() if v is not None),
                                  "deletes": sorted(k for k, v in (files or {}).items() if v is None)
                                  + ([str(loose)] if is_pack and loose.is_file() else [])})

    def recipe_of(self, b: dict) -> tuple[dict, dict | None]:
        """A PUT /recipes body as the recipe saved, and the pack's files ({path: text})."""
        if b.get("action"):
            # A Start recipe: what it brings in, the action, where.
            from ...checks import launch
            try:
                p = launch.plan(b)
            except launch.LaunchError as e:
                raise Refused(str(e)) from None
            if p.get("src") == "upload":
                raise Refused("an uploaded file isn't kept: save a recipe with a link or a path")
            on = [x for x in (b.get("on") or []) if isinstance(x, str) and x]
            r = {"description": (b.get("description") or "").strip() or None, "action": p["action"], "on": on,
                 "git": p.get("git"), "ref": p.get("ref") or None, "url": p.get("url"), "path": p.get("path"),
                 "writable": True if p.get("writable") else None, "show": b.get("show") or None}
            return {k: v for k, v in r.items() if v not in (None, "", [], {})}, None
        def form_recipe(x: dict) -> dict:
            try:
                opts = form_options(x)
            except ValueError as e:
                raise Refused(str(e)) from None
            r = {"description": (x.get("description") or "").strip() or None, "on": opts["on"],
                 "command": opts["command"], "packages": opts.get("packages"), "env": opts.get("env"),
                 **options.recipe_from_form(x),               # setup, artifacts, after, timeout, keep_failed
                 **{k: v for k, v in opts.items() if k in options.FORM_EXTRAS}}
            win = {k: v for k, v in (("setup", opts.get("setup_windows")), ("command", opts.get("command_windows"))) if v}
            if win:
                oso = dict(r.get("on_os") or {})
                oso["windows"] = {**(oso.get("windows") or {}), **win}
                r["on_os"] = oso
            return {k: v for k, v in r.items() if v not in (None, "", [], {})}
        if b.get("sequence") is not None:
            # A sequence: its runs in order, each in full; the source is the sequence's.
            seq = b["sequence"]
            if not isinstance(seq, list) or len(seq) < 2 or not all(isinstance(x, dict) for x in seq):
                raise Refused("sequence: a list of two runs or more")
            parts = []
            for i, x in enumerate(seq, 1):
                one = {"name": str(x.get("title") or f"run {i}")[:80], **form_recipe(x)}
                if not has_build(one):
                    raise Refused(f"{one['name']}: which command?")
                parts.append(one)
            r = {"description": (b.get("description") or "").strip() or None, "sequence": parts}
        else:
            r = form_recipe(b)
        files = b.get("files")
        if files is not None and (not isinstance(files, dict)
                                  or not all(isinstance(v, (str, type(None))) for v in files.values())):
            raise Refused("files: {path: text} (null deletes one)")
        if b.get("git"):
            r["git"], r["ref"] = b["git"].strip(), (b.get("ref") or "").strip() or None
        elif b.get("source"):
            r["source"] = b["source"]
        else:
            raise Refused("a git URL or a directory")
        return {k: v for k, v in r.items() if v not in (None, "", [], {})}, files or None

    async def recipe_file(self, request):
        """A pack's file, for Start's Files section (a project's wjtest/ folder's too)."""
        self.own_node(request)
        from ...run import recipes
        r = recipes.find(request.match_info["name"])
        root = recipes.pack_root(r or {})
        if not r or not root:
            raise web.HTTPNotFound(text="no such pack")
        if str(r.get("_from", "")).endswith("wjtest.toml"):
            root = root / "wjtest"
        rel = request.match_info["path"]
        if rel not in recipes.pack_files(r):
            raise web.HTTPNotFound(text="no such file in the pack")
        f = root / rel
        with open(f, "rb") as fh:
            data = fh.read(1_000_000)           # what's shown: the start of a large one
        try:
            text = data.decode()
        except UnicodeDecodeError:
            return web.json_response({"path": rel, "binary": True, "bytes": f.stat().st_size})
        return web.json_response({"path": rel, "text": text, "bytes": f.stat().st_size,
                                  "editable": recipes.editable(r)})

    async def list_templates(self, request):
        self.own_node(request)
        from ...run import recipes
        return web.json_response([{"name": k, **{kk: vv for kk, vv in v.items() if not kk.startswith("_")}}
                                  for k, v in recipes.load_templates().items()])

    async def delete_recipe(self, request):
        self.own_node(request)
        from ...run import recipes
        if not recipes.delete(request.match_info["name"]):
            raise web.HTTPNotFound(text="no such recipe (one in a project's wjtest.toml is edited there)")
        agents.gone(self.d.layout, f"recipe:{request.match_info['name']}")
        return web.json_response({"deleted": request.match_info["name"]})

    async def run_recipe(self, request):
        """A recipe with a git source, started by wjtestd (one from a directory: a terminal's)."""
        c = self.own_node(request)
        from ...run import recipes
        name = request.match_info["name"]
        r = recipes.find(name) or {}
        if r.get("action"):
            raise Refused("a Start recipe: Start runs it (POST /start with its settings)")
        b = await request.json() if request.can_read_body else {}
        if r.get("sequence"):
            # Each of its runs a job (wjtest run NAME --part N), one after another.
            try:
                items = recipes.sequence_items(r)
            except ValueError as e:
                raise Refused(f"{name}: {e}") from None
            return web.json_response(self.d.submit_sequence([[name, "--part", str(i)] for i in range(1, len(items) + 1)],
                                                            name=name, titles=[x["name"] for x in items],
                                                            user=c.user, remote=c.remote))
        on = [x for x in (b or {}).get("on") or [] if isinstance(x, str) and x and not x.startswith("-")]
        return web.json_response(self.d.submit_command(["run", request.match_info["name"], *(["--on", ",".join(on)] if on else [])],
                                                  None, {}, user=c.user, remote=c.remote))

    # -- examples (Start › Examples): recipes shipped with wjtest, run by wjtestd --
    async def list_examples(self, request):
        self.own_node(request)
        from ...run import recipes
        return web.json_response([{"name": k, **{kk: vv for kk, vv in v.items() if not kk.startswith("_")},
                                   "example": v["_example"], "from": v["_from"], "files": recipes.pack_files(v)}
                                  for k, v in recipes.load_examples().items()])

    async def run_again(self, request):
        """Run again: a git run with the same commit (or, latest: the ref's newest);
        a run from a directory can only be started again from a terminal."""
        run = self.own_run(request)
        c = caller(request)
        b = await request.json() if request.can_read_body else {}
        src = run.get("source") or {}
        opts = dict(run.get("options") or {})
        if src.get("kind") != "git" or not src.get("url"):
            raise Refused(f"its source is a directory: wjtest runs again {run['id']} (in a terminal)")
        if not opts:
            raise Refused(f"{run['id']} has no options recorded")
        at = (src.get("ref") or "") if b.get("latest") else (src.get("commit") or src.get("ref") or "")
        opts["git"] = src["url"] + (f"#{at}" if at else "")
        opts.pop("save", None)
        from ...run import core
        # On the event loop: a job's task is made there (parsing the options is quick).
        return web.json_response(self.d.submit_command(["run", *core.to_argv(opts)], None, {}, user=c.user, remote=c.remote))

    async def rebuild_run(self, request):
        """Rebuild & reinstall: a run's set again, its source as it is now (a git source's ref at
        its newest; a folder's, for this computer's own user), built where it was and tried on
        the device the run kept, the app installed over the one there and started again. The
        device then is the new run's. A run (the try's) that kept no Android device: 409."""
        run = self.own_run(request)
        c = caller(request)
        kept = run.get("kept") or {}
        ref, device = str(kept.get("ref") or ""), str(kept.get("device") or "")
        node, _, serial = ref.rpartition("host/")
        if not device or not serial:
            raise Refused(f"{run['id']} kept no Android device to install on again")
        build = next((x for x in self.d.store.runs(300) if x.get("set") == run.get("set") and x["id"] != run["id"]
                      and (x.get("target") or {}).get("kind") != "android" and x.get("options")), None)
        if not build:
            raise Refused(f"the build of {run['id']}'s set isn't recorded any more")
        src, opts = build.get("source") or {}, dict(build.get("options") or {})
        if src.get("kind") == "git" and src.get("url"):
            opts["git"] = src["url"] + (f"#{src['ref']}" if src.get("ref") else "")
        elif src.get("kind") == "dir" and src.get("path"):
            if c.remote:
                raise Refused(f"{run['id']}'s source is a folder of {self.d.node_name}'s: rebuilt by its own user only")
            opts["src"] = src["path"]
        else:
            raise Refused(f"{run['id']}'s build has no source to build again")
        for k in ("save", "keep", "keep_failed"):
            opts.pop(k, None)
        from ...run import core
        argv = ["run", "--try-on", f"{node}{device}@host/{serial}", *core.to_argv(opts)]     # before a `-- command`
        return web.json_response(self.d.submit_command(argv, None, {}, user=c.user, remote=c.remote))

    async def git_refs(self, request):
        """A repository's branches and tags, for the New run form (git ls-remote)."""
        self.need_admin(request)
        url = request.query.get("url", "")
        if not re.match(r"^(https?://|/)", url):
            raise Refused("an https:// URL")
        if url.startswith("/"):
            self.node_path(request, url)

        def ls() -> dict:
            p = subprocess.run(["git", "ls-remote", "--symref", "--", url, "HEAD", "refs/heads/*", "refs/tags/*"],
                               capture_output=True, text=True, timeout=30,
                               env={**os.environ, "GIT_TERMINAL_PROMPT": "0"})
            if p.returncode != 0:
                raise Refused(p.stderr.strip().splitlines()[-1] if p.stderr.strip() else "git ls-remote failed")
            heads, tags, default = [], [], ""
            for line in p.stdout.splitlines():
                if line.startswith("ref:"):
                    default = line.split()[1].removeprefix("refs/heads/")
                    continue
                ref = line.split("\t")[-1]
                if ref.startswith("refs/heads/"):
                    heads.append(ref.removeprefix("refs/heads/"))
                elif ref.startswith("refs/tags/") and not ref.endswith("^{}"):
                    tags.append(ref.removeprefix("refs/tags/"))
            # Newest versions first (v3.10 after v3.9, not before v3.1).
            tags.sort(key=lambda t: [int(x) if x.isdigit() else x for x in re.split(r"(\d+)", t)], reverse=True)
            return {"default": default, "branches": heads, "tags": tags[:50]}
        return web.json_response(await self.loop_run().run_in_executor(None, ls))

    async def detect_run(self, request):
        """The command a repository's build system suggests, from its top folder alone
        (run/peek.py: no history, no checkout): {git, ref} -> {id}; or {source}, a folder on
        this computer, read where it is. GET /runs/detect/<id> says how it goes ({state:
        working | done | failed, step, since, result, error})."""
        self.need_admin(request)
        b = await request.json()
        url, ref = str(b.get("git") or ""), str(b.get("ref") or "")
        folder = str(b.get("source") or "")
        src = Path(folder).expanduser() if folder else None
        if folder:
            self.node_path(request, folder)
            if not src.is_dir():
                raise Refused(f"{folder}: not a folder on this computer")
        elif not re.match(r"^(https?://|/)", url):
            raise Refused("an https:// URL")
        elif url.startswith("/"):
            self.node_path(request, url)
        if ref.startswith("-"):
            raise Refused(f"{ref}: not a branch, tag or commit")
        rec = {"id": "dt-" + secrets.token_hex(4), "user": caller(request).user, "state": "working", "step": "starting",
               "since": time.time(), "result": None, "error": "", "how": ""}
        for old in sorted(self.d.detects.values(), key=lambda x: x["since"])[:-20]:
            self.d.detects.pop(old["id"], None)
        self.d.detects[rec["id"]] = rec

        def go() -> None:
            from ...run import peek, recipes
            try:
                if src:                                 # a folder: read where it is, nothing copied
                    rec.update(step="reading the folder", how="folder")
                    rec["result"] = recipes.detect(src) or {}
                    rec["result"]["suggest"] = recipes.suggest(src, "")
                    rec.update(state="done", step="done")
                    return
                with tempfile.TemporaryDirectory(prefix="wjtest-detect-") as tmp:
                    rec["how"] = peek.top_folder(self.d.layout, url, ref, Path(tmp), say=lambda st: rec.update(step=st))
                    rec["result"] = recipes.detect(Path(tmp)) or {}
                    # A whole recipe too: a known project, its wjtest.toml, its CI.
                    rec["result"]["suggest"] = recipes.suggest(Path(tmp), url)
                rec.update(state="done", step="done")
            except peek.PeekError as e:
                rec.update(state="failed", error=str(e))
            except Exception as e:  # noqa: BLE001 - said on the page, as it is
                rec.update(state="failed", error=f"{type(e).__name__}: {e}")
        self.loop_run().run_in_executor(None, go)
        return web.json_response(rec)

    async def detect_run_get(self, request):
        rec = self.d.detects.get(request.match_info["id"])
        if not rec or rec["user"] != caller(request).user:
            raise web.HTTPNotFound(text="no such suggestion")
        return web.json_response(rec)

    async def discard_run(self, request):
        run = self.own_run(request)
        kept = run.get("kept") or {}
        node, _, serial = str(kept.get("ref", "")).partition("/host/")
        if kept.get("device") and node and serial:
            # A try's device on a node's computer: stopped there (its holder is this computer's user).
            with contextlib.suppress(Exception):
                n = self.d.remote.node(node)
                async with self.d.remote.session(n).delete(self.d.remote.url(n, f"host-devices/{serial}")) as r:
                    await r.read()
        await self.loop_run().run_in_executor(None, self.d.discard_run, run)
        return web.json_response(self.d.runs.get(run["id"]))


def add(r: web.RouteTableDef, d: Daemon, h: Helpers) -> None:
    """Its routes on r, for daemon d (h: make_app's checks, and helpers sections share)."""
    Routes(d, h).register(r)
