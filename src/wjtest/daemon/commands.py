"""Jobs and runs: infrastructure commands a client submits (submit_command), runs, and the UI's run
form (form_options). Daemon has Commands' methods."""

from __future__ import annotations

import asyncio
import contextlib
import os
import re
import secrets
import shlex
import subprocess
import time
from pathlib import Path

from .. import ui
from ..catalog import guests
from ..host import hostos
from ..catalog import machines
from ..providers.container import TARGETS as CONTAINER_TARGETS
from .common import (
    CONTAINER_ACTIONS,
    HELD_REFUSES,
    VM_ACTIONS,
    Busy,
    Caller,
    Refused,
    headless_display,
    node_config,
    parse_forwards,
    physical_refusal,
    session_env,
    up_options,
)
from .leases import ACTIVE, CLIENT


def form_options(b: dict) -> dict:
    """`wjtest run` options from the UI's run form: lists from text (commas, new lines), and
    packages per family when written `apt=a,b dnf=c`."""
    def items(text) -> list[str]:
        if isinstance(text, list):
            return [str(x).strip() for x in text if str(x).strip()]
        return [x.strip() for x in re.split(r"[\n,]+", text or "") if x.strip()]
    pk_text = b.get("packages") or ""
    if isinstance(pk_text, (list, dict)):
        packages = pk_text or None
    elif re.search(r"(^|\s)[a-z]+=", pk_text):
        packages = {fam: [p for p in re.split(r"[,\s]+", names) if p]
                    for fam, names in re.findall(r"([a-z]+)=([^=]*?)(?=\s+[a-z]+=|$)", pk_text.strip())}
    else:
        packages = [p for p in re.split(r"[,\s]+", pk_text) if p] or None
    env = b.get("env") or {}
    if isinstance(env, str):
        env = dict(x.split("=", 1) for x in items(env) if "=" in x)
    git = (b.get("git") or "").strip()
    src = (b.get("source") or "").strip()
    from ..run import options
    return {"git": git + (f"#{b['ref'].strip()}" if git and (b.get("ref") or "").strip() else "") or None,
            # A folder of this computer (its own user's: the caller checks it), when not a repository.
            **({"src": str(Path(src).expanduser())} if src and not git else {}),
            "on": items(b.get("on")), "packages": packages, "command": (b.get("command") or "").strip(), "env": env,
            **options.from_form(b, core_duration),       # setup, artifacts, after, timeout, keep_failed, save
            # Windows targets (a recipe's [on_os.windows]): PowerShell, for the setup and the command.
            "setup_windows": (b.get("setup_windows") or "").strip() or None,
            "command_windows": (b.get("command_windows") or "").strip() or None,
            **form_extras(b)}


def has_build(opts: dict) -> bool:
    """A command anywhere in a form's options: the top's, Windows', a system's, or steps."""
    return bool(opts.get("command") or opts.get("command_windows") or opts.get("steps")
                or any(isinstance(v, dict) and (v.get("command") or v.get("steps")) for v in (opts.get("on_os") or {}).values()))


def form_extras(b: dict) -> dict:
    """toolsets (a list, or text: commas, spaces, new lines), params (a table, or NAME=VALUE
    lines), steps (a list of tables), dir, submodules, lfs, and the tables: checked for shape,
    passed on as a recipe has them."""
    out: dict = {}
    ts = b.get("toolsets")
    if isinstance(ts, str):
        ts = [x for x in re.split(r"[,\s]+", ts) if x]
    if ts:
        out["toolsets"] = [str(x) for x in ts]
    pr = b.get("params")
    if isinstance(pr, str):
        pr = dict(x.split("=", 1) for x in re.split(r"\n+", pr) if "=" in x)
    if pr:
        out["params"] = {str(k).strip(): str(v).strip() for k, v in pr.items() if str(k).strip()}
    st = b.get("steps")
    if st:
        if not isinstance(st, list) or not all(isinstance(x, dict) for x in st):
            raise ValueError("steps: a list of tables")
        out["steps"] = [{k: v for k, v in x.items() if v not in (None, "", [], {})} for x in st]
    if (b.get("dir") or "").strip():
        out["dir"] = b["dir"].strip()
    if b.get("submodules") is False:
        out["submodules"] = False
    if b.get("lfs"):
        out["lfs"] = True
    from ..run.options import FORM_TABLES  # the recipe tables a form may send, as a recipe has them
    for k in FORM_TABLES:
        v = b.get(k)
        if v:
            if not isinstance(v, dict):
                raise ValueError(f"{k}: a table")
            out[k] = v
    return out


def core_duration(text):
    if not text:
        return None
    from ..run.core import duration
    return duration(str(text))


class Commands:
    """Daemon's methods for commands (self: the Daemon)."""

    # ---- runs -----------------------------------------------------------
    def discard_run(self, run: dict) -> None:
        """Ends what a run kept for a look: its container, or its VM's lease."""
        kept = run.get("kept") or {}
        if kept.get("kind") == "container" and kept.get("name"):
            from ..util import engine
            e = engine()
            if e:
                subprocess.run([e, "rm", "-f", kept["name"]], capture_output=True)
        elif kept.get("kind") == "vm" and kept.get("lease"):
            lease = self.leases.all.get(kept["lease"])
            if lease and lease.state != "released":
                self._lease_events(self.leases.release(lease, f"run {run['id']} discarded"))
        elif kept.get("device") and str(kept.get("ref", "")).startswith("host/"):
            from ..mobile import android                # a try's device on this computer
            with contextlib.suppress(ValueError, ui.Fatal):
                android.stop_host_device(kept["ref"].partition("/")[2], self.layout)
        self.runs.update(run["id"], {"kept": None}, alive=False)

    def expire_kept_runs(self) -> None:
        """Kept containers past their time go (VMs: their lease's timeouts end them)."""
        now = time.time()
        for run in self.store.runs(300):
            kept = run.get("kept") or {}
            if kept.get("kind") == "container" and kept.get("expires") and kept["expires"] < now:
                self.discard_run(run)
            elif kept.get("kind") == "vm" and kept.get("lease"):
                lease = self.leases.all.get(kept["lease"])
                if not lease or lease.state == "released":
                    self.runs.update(run["id"], {"kept": None}, alive=False)

    def shared(self) -> bool:
        """Others use this node (paired computers)."""
        return bool(self.paired.computers)

    def job_line(self, job: dict) -> tuple[str, int | None]:
        """A job's latest log line (its progress as it says it) and a percentage when that line
        has one ("downloading x: 45% of 570 MB", "installing macOS: 45%"), else None."""
        line = ""
        with contextlib.suppress(OSError):
            with open(self.jobs.log_path(job["id"]), "rb") as f:
                f.seek(0, os.SEEK_END)
                f.seek(max(0, f.tell() - 8192))
                text = f.read().decode(errors="replace")
            text = re.sub(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07]*\x07", "", text)
            lines = [ln.rsplit("\r", 1)[-1].strip() for ln in text.replace("\r\n", "\n").split("\n")]
            line = next((ln for ln in reversed(lines) if ln), "")
        if job["state"] == "queued" and not line:
            line = job.get("note") or ""
        line = line.removeprefix("==> ")
        m = re.search(r"(\d{1,3})%", line)
        return line[:300], (min(100, int(m.group(1))) if m else None)

    def submit_slotted(self, argv: list[str], g: guests.Guest, *, after=None, **common) -> dict:
        """An image build of a macOS machine: it runs a macOS VM, so it takes one of the Mac's
        slots (a lease of build:<machine>/image), waiting in the queue like a lease while both
        are in use, and gives it back when the build ends."""
        lease, ev = self.leases.request(f"build:{g.name}/image", common["user"], mem_mb=self._mem(g), idle_s=None,
                                        max_s=None, count_limit=False)
        self._lease_events(ev)

        async def done(job: dict):
            self._lease_events(self.leases.release(lease, "build ended"))
            if after is not None:
                r = after(job)
                if asyncio.iscoroutine(r):
                    await r
        return self.jobs.submit(argv, locks=[f"image:{g.name}"], refs=[g.name], wait_for=self._wait_granted(lease),
                                after=done, pool="build", **common)

    def submit_run(self, rest: list[str], *, user: str, remote: bool) -> dict:
        return self.jobs.submit(**self._run_job(rest, user=user, remote=remote))

    def submit_sequence(self, rests: list[list[str]], *, name: str, titles: list[str], user: str, remote: bool) -> list[dict]:
        """A sequence's runs: each a run job as submit_run's (every one
        checked before any is queued), queued at once; each starts when the one before ends
        well, and one that fails or is stopped leaves the rest not started, saying so."""
        if not rests:
            raise Refused("a sequence of no runs")
        kws = [self._run_job(r, user=user, remote=remote) for r in rests]
        sid = "s-" + secrets.token_hex(4)
        loop = asyncio.get_running_loop()
        ends = [loop.create_future() for _ in kws]
        out = []
        for i, kw in enumerate(kws):
            def after(job, i=i):
                if ends[i].done():
                    return
                ok = job["state"] == "done"
                why = "" if ok else f"not started: run {i + 1} ({titles[i]}) {'was stopped' if job['state'] == 'cancelled' else 'failed'}"
                if not ok and job.get("note", "").startswith("not started:"):
                    why = job["note"]                     # the first failure's, passed on
                ends[i].set_result(True if ok else why)
            kw["title"] = f"{name} {i + 1}/{len(kws)}: {kw['title']}"
            out.append(self.jobs.submit(**kw, after=after,
                                        wait_for=asyncio.shield(ends[i - 1]) if i else None,
                                        waiting=f"waiting for run {i}: {titles[i - 1]}" if i else "",
                                        extra={"sequence": {"id": sid, "name": name, "n": i + 1, "of": len(kws),
                                                            "title": titles[i]}}))
        return out

    def _run_job(self, rest: list[str], *, user: str, remote: bool) -> dict:
        """A run the daemon starts: a job running `wjtest run` (not
        --local: it records itself and leases like a terminal's), within these limits: a git
        source only (or, for this computer's own user on a node nobody else uses, a folder of it:
        --src), never this host, a mount, no secrets (they'd be the daemon's); on a node shared
        with others only when its config says daemon_runs = true."""
        from ..run import core
        cfg = node_config()
        if self.shared() and not cfg.get("daemon_runs"):
            raise Refused("this node is shared: runs it starts itself are off (daemon_runs = true in [node] of "
                          "its config.toml turns them on, for admins)")
        if cfg.get("daemon_runs") is False:
            raise Refused("runs started by wjtestd are off on this node (daemon_runs = false)")
        argv, cmd = core.split_command(rest)
        bad = {"--src": "a directory", "--mount": "a mount", "-o": "an output directory",
               "--output": "an output directory", "--secret": "secrets (they'd be wjtestd's)"}
        local = not remote and not self.shared()
        if local:
            bad.pop("--src")
        for a in argv:
            k = a.split("=", 1)[0]
            if k in bad:
                raise Refused(f"a run wjtestd starts takes no {bad[k]}")
        try:
            o = core.parse(rest)
        except ui.Fatal as e:
            raise Refused(str(e)) from None
        if not o.git and not (local and o.src):
            raise Refused("a run wjtestd starts needs a git source (--git URL#REF): it reads a folder here only "
                          "for this computer's own user, on a node nobody else uses")
        if not o.git and not Path(o.src).is_dir():
            raise Refused(f"{o.src}: not a folder on this computer")
        url = o.git.split("#", 1)[0] if o.git else str(o.src)
        if url.startswith(("git@", "ssh://")) or (":" in url and "://" not in url and not url.startswith("/")):
            raise Refused(f"wjtestd has no SSH agent for {url}: use the repository's HTTPS URL "
                          "(private ones through a git credential helper)")
        if "host" in o.on:
            raise Refused("a run wjtestd starts runs in a container or a VM, never on this host (--on host)")
        if not o.on:
            raise Refused("where? --on <target>")
        for t in o.on:
            self.engine_gate(self.engine_of_name(t.split("/", 1)[0].removeprefix("container:")), remote)
        if not o.has_build() and not o.recipe:
            raise Refused("which command? (after --)")
        from ..run.source import repo_name
        # Its project as the run records it (run/core.py: the repository, and the ref): on its
        # job and on the leases it takes (WJTEST_ORIGIN_PROJECT), so they show together.
        ref = o.git.split("#", 1)[1] if o.git and "#" in o.git else ""
        project = repo_name(url) + (f" ({ref})" if ref else "")
        client = {**CLIENT.get(), "project": project}
        env = {"WJTEST_ORIGIN": client.get("origin") or "ui", "WJTEST_ORIGIN_PROJECT": project, "WJTEST_DAEMON_RUN": "1"}
        name = o.name or repo_name(url)
        argv = ["run", *argv, *([] if "--yes" in argv else ["--yes"]), *(["--", cmd] if cmd else [])]
        return dict(argv=argv, cwd=str(self.layout.root), env=self._env(env), title=f"run {name} on {', '.join(o.on)}",
                    user=user, refs=list(o.on), local=False, client=client)

    # What a command starts or builds on an engine turned off here, or kept to this computer's
    # own user (a paired computer asking): refused before it's a job. Stopping and removing what's
    # there stays possible on an engine turned off.
    def _command_engine_gate(self, cmd: str, rest: list[str], remote: bool) -> None:
        eid = None
        if cmd == "container" and rest and (remote or rest[0] not in ("list", "rm")):
            eid = "docker"
        elif cmd == "blueprint" and rest[:1] == ["verify"] and len(rest) >= 2:
            from ..catalog import blueprints
            with contextlib.suppress(Exception):
                bp = blueprints.load(rest[1])
                eid = "docker" if bp.kind == "container" else \
                    "applevirt" if bp.manifest.get("system", {}).get("os") == "macos" else "qemu"
        elif cmd == "vm" and len(rest) >= 2 and rest[0] != "tools" and (
                remote or rest[0] not in ("list", "down", "kill", "rm", "discard", "forget-state")):
            eid = self.engine_of_name(guests.split_ref(rest[1])[0])
        self.engine_gate(eid, remote)

    # ---- infrastructure jobs ---------------------------------------------------------------
    def submit_command(self, argv: list[str], cwd: str | None, env: dict[str, str], *, force: bool = False,
                       user: str | None = None, remote: bool = False, after=None, job_env: dict | None = None) -> dict:
        """Runs an infrastructure command as a job, with the leases and locks it needs. A
        remote user's environment is not this machine's: it is ignored. job_env: variables
        wjtestd itself sets for the job (whoever asked)."""
        if not argv:
            raise Refused("empty command")
        user = user or self.user
        env = {} if remote else session_env(env)
        if env.get("DISPLAY") or env.get("WAYLAND_DISPLAY"):
            self.store.put("session_env", env)
        # Jobs from the UI send no environment: they get the desktop session last seen from
        # the CLI (windows and sound for VMs started here).
        env = {**self.store.get("session_env", {}), **env}
        env.setdefault("WJTEST_VM_HEADLESS", headless_display())
        env.update(job_env or {})
        if remote:
            # Someone else's instance: no window or sound on this machine.
            env.update(WJTEST_VM_DISPLAY=headless_display(), WJTEST_VM_AUDIO="none")
        cmd, rest = argv[0], argv[1:]
        self._command_engine_gate(cmd, rest, remote)
        common = {"cwd": str(self.layout.root), "env": env, "title": shlex.join(argv), "user": user}
        if cmd == "run":
            return self.submit_run(rest, user=user, remote=remote)

        if cmd == "vm" and rest[:1] == ["tools"]:
            # A tools layer on a VM (vmenvs.py): not --local, it takes the layer's lock and the
            # memory its build needs from here, as a terminal's does.
            from ..catalog import vmenvs
            if rest[1:2] == ["--rebuild"] and len(rest) == 3 and not remote:
                # An environment's layer built again from its record (the layer's Rebuild).
                machine = rest[2].partition("/")[0]
                return self.jobs.submit(argv, refs=[machine], after=after, local=False, **common)
            n = vmenvs.parse(rest[1], self.layout) if len(rest) == 2 and not remote else None
            if not n or n.layer:
                raise Refused("wjtest vm tools <env>@vm:<machine> (an environment on a VM)")
            return self.jobs.submit(argv, refs=[n.ref], after=after, local=False, **common)
        if cmd == "container" and rest[:1] == ["tools"]:
            # A tools layer: built on its target's setup, one at a time per target
            # (the tools lock is the key's: envs.ensure), in the build pool.
            from ..containers import envs
            opts = {"--update", "--rebuild", "--rm"}
            key = next((rest[i + 1] for i, x in enumerate(rest[:-1]) if x in opts), "")
            if key:
                rec = envs.record(key)
                if not rec:
                    raise Refused(f"no tools layer {key} recorded here")
                target = rec["target"]
            else:
                pos = [x for x in rest[1:] if not x.startswith("-")]
                if not pos:
                    raise Refused("wjtest container tools <name> <toolset>...")
                target = envs.resolve(pos[0]).target
            return self.jobs.submit(argv, locks=[f"container-image:{target}"], refs=[target], after=after,
                                    pool="build", **common)
        if cmd == "container":
            if not rest or rest[0] not in CONTAINER_ACTIONS:
                raise Refused(f"wjtest container {'|'.join(sorted(CONTAINER_ACTIONS))} [target]")
            from ..catalog import aliases
            targets = [aliases.resolve(t, "docker") for t in rest[1:]] or ([] if rest[0] == "list" else list(CONTAINER_TARGETS))
            argv = [*argv[:2], *targets] if rest[1:] else argv
            # rm run:<tag>: a run's image on another image (Runs on other images' Remove image).
            if any(t.split(":", 1)[0] not in CONTAINER_TARGETS and not (rest[0] == "rm" and t.startswith("run:") and t[4:])
                   for t in targets):
                raise Refused(f"container targets: {' '.join(CONTAINER_TARGETS)}")
            targets = sorted({t.split(":", 1)[0] for t in targets})
            if rest[0] == "build":
                from ..providers import container as cp
                there = set(cp.built_targets())
                self.agent_made(*[f"image:{t}" for t in targets if t not in there])
            return self.jobs.submit(argv, locks=[f"container-image:{t}" for t in targets], refs=targets, after=after,
                                    pool="build" if rest[0] != "list" else None, **common)
        if cmd == "hostenv" and rest[:1] == ["build"] and len(rest) >= 2:
            # An environment installed on this computer (hostenvs.py), from the UI: in the build
            # pool, one build of a request at a time (its own lock, hostenvs.build), Physical's
            # setting deciding as for runs here.
            self.engine_gate("physical", remote)
            return self.jobs.submit(argv, refs=["host"], after=after, pool="build", **common)
        if cmd == "android" and rest[:1] == ["open"]:
            # An APK on a device (POST /android/open): on this computer, Physical's setting
            # decides; in a VM, its machine's engine (the lease asks for itself too).
            on = rest[rest.index("--on") + 1] if "--on" in rest[:-1] else "host"
            where = re.sub(r"^android-\d+(?::[a-z0-9-]+)?@", "", on)
            if where.startswith("vm:"):
                self.engine_gate(self.engine_of_name(where[3:]), remote)
            else:
                self.engine_gate("physical", remote)
            return self.jobs.submit(argv, refs=[on], after=after, **common)
        if cmd == "clean":
            return self.jobs.submit(argv, **common)
        if cmd == "blueprint" and rest[:1] == ["verify"] and len(rest) >= 2:
            # A throwaway machine (or the target's images) built from it, then the guest checks.
            from ..catalog import blueprints
            bp = blueprints.load(rest[1])
            lock = f"container-image:{bp.name}" if bp.kind == "container" else f"image:verify-{bp.name}"
            return self.jobs.submit(argv, locks=[lock], refs=[bp.name], pool="build", **common)
        if cmd == "doctor" and rest[:1] == ["install"] and len(rest) == 2:
            # An engine for the Machines page, with Homebrew (macOS; no sudo): this computer's own users.
            from ..catalog import engines
            if remote or not hostos.MACOS or rest[1] not in engines.INSTALLS:
                raise Refused("installing an engine: on a Mac, by its own users (elsewhere: the commands shown)")
            return self.jobs.submit(argv, locks=["engine-install"], **common)
        if cmd == "physical" and rest[:1] == ["widget"] and len(rest) >= 3 and rest[2] in ("install", "uninstall") \
                and set(rest[3:]) <= {"--pip"}:
            # The widget on a physical machine (widgetinstall.py), over SSH: this computer's own users.
            if remote or not machines.is_physical(rest[1]):
                raise Refused(f"{rest[1]}: not a physical machine of this computer")
            return self.jobs.submit(argv, locks=[f"physical-widget:{rest[1]}"], refs=[rest[1]], **common)
        if cmd == "image" and rest[:1] == ["gc"] and set(rest[1:]) <= {"--dry-run"}:
            return self.jobs.submit(argv, locks=[f"image:{n}" for n in guests.names()], **common)
        if cmd != "vm" or not rest or rest[0] not in VM_ACTIONS:
            raise Refused(f"wjtestd runs infrastructure operations only; `wjtest {cmd}` runs in a terminal, "
                          "in the project's directory")

        sub, ref = rest[0], (rest[1] if len(rest) > 1 else None)
        extra = rest[2:]
        up_opts = up_options(extra) if sub == "up" else None
        if extra and up_opts is None:
            raise Refused(f"wjtest vm {sub}: unexpected {' '.join(extra)}")
        if sub == "list" or not ref:
            return self.jobs.submit(argv, **common)
        g = self._guest(ref)
        key = self._key(g)
        self.looks.close_under(g.instance)
        held = self.holds.get(key)
        if held and sub in HELD_REFUSES and not force:
            raise Busy(f"{g.ref} is held by {held.user} ({held.label}); force it to stop anyway")
        if sub in ("rm", "create", "update", "setup", "bootstrap"):
            leased = [x.ref for x in self.leases.current() if x.target == f"qemu:{g.name}"]
            if sub == "rm" and leased:
                raise Busy(f"{g.name} has leases: {', '.join(leased)}")
            if sub != "rm" and g.macos:
                return self.submit_slotted(argv, g, after=after, **common)
            return self.jobs.submit(argv, locks=[f"image:{g.name}"], refs=[g.name], after=after,
                                    pool=None if sub == "rm" else "build", **common)
        if sub == "up" and g.physical:
            physical_refusal(g, Caller(user, admin=True, remote=remote))
        if sub == "up":
            lease = self.leases.by_ref(g.ref)
            new = not lease and not g.instance.exists()
            share = []
            if up_opts.get("share"):
                # A folder of this computer, for its own user (as a lease's share).
                if remote:
                    raise Refused("share: a folder of the computer running wjtestd, for its own user: copy it in instead")
                path = Path(up_opts["share"]).expanduser()
                if not path.is_dir():
                    raise Refused(f"share: {up_opts['share']}: no such folder on {self.node_name}")
                share = ["--share", str(path.resolve()), *(["--share-rw"] if up_opts.get("share_rw") else [])]
            joins = []
            if up_opts.get("network"):
                if not new and self._running(g):
                    raise Refused(f"{g.ref} is running: stop it first (a VM joins a network when it starts)")
                self.check_network(g, up_opts["network"], up_opts.get("as_name", ""), remote)
                joins = ["--network", up_opts["network"], *(["--as", up_opts["as_name"]] if up_opts.get("as_name") else [])]
            if up_opts.get("forwards"):
                # More ports from 127.0.0.1 here into the guest: this computer's own users, as
                # start_on's; on an existing VM from its next start, so not while it runs.
                if remote:
                    raise Refused("port forwards are for this machine's own user")
                if not new and self._running(g):
                    raise Refused(f"{g.ref} is running: stop it first (forwards apply from its next start)")
            if lease and lease.info.get("autostart") and not g.instance.exists():
                # Asked for already (start_on: an earlier `vm up --on` that's still waiting for
                # memory, or starting): the same wait, not a second start racing it without
                # its --life and --owner (it made a kept VM temporary and ownerless).
                return self.jobs.get(lease.info["start_job"]) if lease.info.get("start_job") else \
                    {"id": "", "state": "queued", "title": f"{g.ref} waits for memory", "lease": lease.id}
            if new and (up_opts.get("layer") or up_opts.get("life")) and not g.is_default:
                # A VM of one's own on a layer (the workbench): `vm up <guest>/<name> --on X`.
                lease = self.start_on(g, up_opts.get("layer") or "setup", up_opts.get("life") or "temporary",
                                      Caller(user, admin=True, remote=remote),
                                      forwards=parse_forwards(up_opts["forwards"]) if up_opts.get("forwards") else None,
                                      extra={**({"share": share[1], **({"share_rw": True} if len(share) > 2 else {})} if share else {}),
                                             **{k: up_opts[k] for k in ("network", "as_name") if up_opts.get(k)}})
                return self.jobs.get(lease.info["start_job"]) if lease.info.get("start_job") else \
                    {"id": "", "state": "queued", "title": f"{g.ref} waits for memory", "lease": lease.id}
            if new and not g.is_default:
                raise Refused(f"{g.ref} doesn't exist: wjtest vm up {g.ref} --on <layer> [--keep] makes it "
                              f"(or wjtest lease {g.name})")
            if not lease and not new and g.life != "kept":
                raise Refused(f"{g.ref} is temporary and its lease has ended; wjtest vm discard {g.ref}")
            if new and up_opts.get("life") not in (None, "kept"):
                raise Refused(f"{g.name}'s default VM is made kept; make it temporary afterwards (wjtest vm keep)")
            if lease and lease.state == ACTIVE and self._running(g):
                self.leases.touch(lease)
                return self.jobs.submit(argv, locks=[key], refs=[g.ref], **common)
            if not lease:
                lease, ev = self.leases.request(f"qemu:{g.name}", g.instance_meta().get("owner") or user,
                                                instance=g.instance_name, kept=True, mem_mb=self._mem(g))
                self._lease_events(ev)
            if new:
                # Made now (the bare machine name): its owner is who made it.
                argv = [*argv, "--owner", user]
            port = lease.info.get("port") or self._alloc_port()
            lease.info["port"] = port
            self.store.save_lease(lease)
            common["env"] = {**env, "WJTEST_SSH_PORT": str(port)}
            if up_opts:
                argv = ["vm", "up", g.ref] + (["--layer", up_opts["layer"]] if up_opts.get("layer") else []) + \
                    (["--forwards", up_opts["forwards"]] if up_opts.get("forwards") else []) + \
                    (["--owner", user] if new else []) + share + joins
            return self.jobs.submit(argv, locks=[key], refs=[g.ref], wait_for=self._wait_granted(lease),
                                    after=lambda job, lid=lease.id: self._after_start(lid, job), **common)
        if sub == "appearance":
            # Its desktop's look, now: alongside whatever holds it (a test sees the change).
            return self.jobs.submit(argv, refs=[g.ref], **common)
        if sub in ("down", "kill"):
            lease = self.leases.by_ref(g.ref)
            if lease:
                job = self._stop_instance(lease, how=sub, force=force)
                lease.info["no_stop"] = True
                self._lease_events(self.leases.release(lease, f"wjtest vm {sub}" + (f" by {user}" if user else "")))
                if job:
                    return job
            # A kill cuts through: it doesn't wait for a stop under way (that one ends as soon
            # as QEMU is gone), nor for a CLI's hold when forced.
            return self.jobs.submit(argv, locks=[] if force or sub == "kill" else [key], refs=[g.ref], **common)
        return self.jobs.submit(argv, locks=[] if force else [key], refs=[g.ref], **common)
