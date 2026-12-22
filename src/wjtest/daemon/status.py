"""What this computer is doing, at a glance: the widget's one call.

    GET /status          who tests what here, leases and the queue, builds, the last runs,
                         the machine's load (sysstat.py), whether its own desktop is under test
    GET /status?lab=1    and a line for each node this computer uses, and each physical
                         machine it drives over SSH

And the markers on physical machines: while a physical machine reached over SSH is
leased, this daemon keeps ~/.local/share/wjtest/active/<this computer>.json there, so the
widget on that machine shows who tests it. Written when what it says changes (at most every
5 s) and at least every 30 s; removed when the lease ends. A widget treats one not written for
2 minutes as stale (the file's own time on that machine, so the clocks needn't agree).
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime
import json
import re
import shlex
import socket
import subprocess
import threading
import time

import aiohttp

from .. import __version__, config
from ..catalog import guests, machines
from ..network import netwatch
from ..run import grouppart
from ..sharing import nodes
from ..desktop import sysstat
from .. import util
from .leases import ACTIVE, QUEUED
from .runs import ACTIVE as RUN_ACTIVE

SAMPLE_S = 2.0            # how often the machine is sampled while someone looks
SAMPLE_IDLE_S = 60.0      # sampling stops this long after the last /status
LAB_CACHE_S = 5.0
FAILED_S = 3 * 86400      # how far back /status lists failed jobs
LAB_TIMEOUT_S = 4.0
MARK_REFRESH_S = 30.0     # a marker is written at least this often while its lease lasts
MARK_MIN_S = 5.0          # and at most this often when only progress changes
MARK_DIR = ".local/share/wjtest/active"


AGENT_ACTIVE_S = 600     # an agent that used a screen this lately counts as active (the widget)

def node_setting(key: str, default):
    v = config.settings("node").get(key)
    return default if v is None else v


LIST_WAIT_S = 1.5       # how long /status waits for Docker's list of containers


class Status:
    def __init__(self, d):
        self.d = d
        self.sampler = sysstat.Sampler(d.layout.state)
        self.last_ask = 0.0
        self.last: dict = {}
        self._lab: tuple[float, list] | None = None
        self._phys: tuple[float, list[str], set[str]] = (0.0, [], set())
        self.marks: dict[str, dict] = {}        # guest -> {"body": str, "at": float, "busy": bool}
        self._lock = threading.Lock()
        self._ctr_task: asyncio.Future | None = None

    # ---- the machine's load --------------------------------------------------------------------
    def _sample(self) -> dict:
        """A sample, with the sparkline's history (in an executor thread: on macOS without Mach
        through ctypes it runs vm_stat; the lock keeps the CPU % between two samples whole)."""
        with self._lock:
            s = self.sampler.sample()
            self.last = {**s, "cpu_history": self.sampler.cpu_history(60)}
            return self.last

    async def fresh(self) -> None:
        """A sample for /status when the last is old (the first look, or sampling had stopped)."""
        self.last_ask = time.time()
        if not self.last or time.time() - self.last["t"] > SAMPLE_S * 2:
            await asyncio.get_running_loop().run_in_executor(None, self._sample)
        cached = getattr(self, "_ctr_cache", None)
        if not cached or time.time() - cached[0] >= 5:
            # A stuck Docker never holds up the answer (the widget waits 5 seconds and would say
            # wjtest has stopped): one listing at a time, the last one's result until it's done.
            if self._ctr_task is None or self._ctr_task.done():
                self._ctr_task = asyncio.get_running_loop().run_in_executor(None, self._list_containers)
            await asyncio.wait({self._ctr_task}, timeout=LIST_WAIT_S)

    def resources(self) -> dict:
        """The last sample (fresh() takes one first): never sampled here, on the event loop."""
        self.last_ask = time.time()
        return dict(self.last) if self.last else {"cpu_history": []}

    async def sampling(self) -> None:
        """Samples every SAMPLE_S while someone asked for /status in the last minute."""
        loop = asyncio.get_running_loop()
        while not self.d.stopping.is_set():
            if time.time() - self.last_ask < SAMPLE_IDLE_S:
                with contextlib.suppress(Exception):
                    await loop.run_in_executor(None, self._sample)
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self.d.stopping.wait(), SAMPLE_S)

    # ---- the summary -------------------------------------------------------------------------
    def _physical(self) -> tuple[list[str], set[str]]:
        """Physical machines defined here, and those of them that are this computer (transport
        = "local"). Cached 30 s: definitions are files."""
        t, names, local = self._phys
        if time.time() - t > 30:
            names, local = [], set()
            for n in guests.names():
                if not machines.is_physical(n):
                    continue
                names.append(n)
                with contextlib.suppress(Exception):
                    if self.d._guest(n).conf.get("GUEST_TRANSPORT") == "local":
                        local.add(n)
            self._phys = (time.time(), names, local)
        return names, local

    def physical_names(self) -> list[str]:
        return self._physical()[0]

    def _local_physical(self) -> set[str]:
        return self._physical()[1]

    def _containers(self) -> list[dict]:
        """The running containers as fresh() last listed them (never asked on the event loop)."""
        cached = getattr(self, "_ctr_cache", None)
        return cached[1] if cached else []

    def _list_containers(self) -> None:
        """wjtest's running containers ({name, target, short, since, kept, service}): a target's
        (its wjtest.target label), and wjtest's own services (the Docker Hub mirror: no target,
        service), not the file browser's; listed by fresh() at most every 5 seconds (the widget
        asks every few)."""
        out = []
        with contextlib.suppress(Exception):
            from .. import util
            e = util.engine()
            if e:
                r = subprocess.run([e, "ps", "--format", "{{json .}}"], capture_output=True, text=True, timeout=10)
                for line in r.stdout.splitlines():
                    with contextlib.suppress(ValueError):
                        x = json.loads(line)
                        name = str(x.get("Names", ""))
                        labels = dict(kv.split("=", 1) for kv in str(x.get("Labels") or "").split(",") if "=" in kv)
                        target = labels.get("wjtest.target", "")
                        if not name.startswith("wjtest-") or name.startswith("wjtest-browse-"):
                            continue
                        if netwatch.is_capture_helper(name) or grouppart.is_switch(name):
                            continue                # a test container's network capture, a network's switch: part of those
                        since = None
                        with contextlib.suppress(ValueError):
                            since = datetime.datetime.strptime(str(x.get("CreatedAt", ""))[:25], "%Y-%m-%d %H:%M:%S %z").timestamp()
                        out.append({"name": name, "target": target,
                                    "short": name.removeprefix(f"wjtest-{target}-") if target else name.removeprefix("wjtest-"),
                                    "since": since, "kept": bool(labels.get("wjtest.run")), "service": not target})
        self._ctr_cache = (time.time(), out)

    def _engine_of(self, name: str) -> str:
        """The Machines section a machine is in: physical, applevirt (macOS) or qemu. Cached."""
        cache = self.__dict__.setdefault("_engines", {})
        if name not in cache:
            if name in self.physical_names():
                cache[name] = "physical"
            else:
                try:
                    cache[name] = "applevirt" if self.d._guest(name).macos else "qemu"
                except Exception:                     # gone, or broken: as most are
                    return "qemu"
        return cache[name]

    def _devices(self, who) -> list[dict]:
        """The Android devices running on this computer itself (mobile/android.py): {serial,
        device, holder, started, kept, window}."""
        from ..mobile import android
        try:
            devs = android.host_devices(self.d.layout)
        except Exception:                     # noqa: BLE001 - never the status's whole answer
            return []
        return [{"serial": x["serial"], "device": x.get("device") or "", "holder": who(x.get("holder") or ""),
                 "started": x.get("started"), "kept": x.get("kept") or "", "window": bool(x.get("window"))} for x in devs]

    def _sections(self, tests: list[dict], builds: list[dict], devices: int = 0) -> dict:
        """What runs and is being built in each Machines section, {section: {run, building}}:
        the one count the UI's badges all show (each computer's is the sum).
        run: each VM running or held by a test (once, whichever it is), each wjtest container
        running (a test's, a terminal's, a kept run's, wjtest's own services; a group's are one), each real computer
        held or tested, runs on this computer itself and its Android devices. building: each build job under way or
        waiting (by its machine's section; a container target's: docker), each layer built."""
        n = {k: {"run": 0, "building": 0} for k in ("qemu", "applevirt", "docker", "physical")}
        vms = set(getattr(self.d, "_seen_running", None) or ())
        containers = self._containers()
        running_targets = {c["target"] for c in containers if c["target"] and not grouppart.member(c["name"])}
        n["docker"]["run"] = grouppart.entries(c["name"] for c in containers)
        for t in tests:
            if t.get("kind") == "host":
                continue                                 # counted below, from the runs
            if t.get("kind") == "container":
                if t["ref"] not in running_targets:      # starting: its container isn't up yet
                    n["docker"]["run"] += 1
            else:
                vms.add(t["ref"])
        for ref in vms:
            n[self._engine_of(ref.split("/", 1)[0])]["run"] += 1
        for r in self.d.runs.list(300):
            if r.get("state") not in RUN_ACTIVE:
                continue
            tg = r.get("target") or {}
            tg = {"name": tg} if isinstance(tg, str) else tg
            if tg.get("kind") == "host" and not tg.get("node"):     # on this computer itself, no machine
                n["physical"]["run"] += 1
        n["physical"]["run"] += devices
        for b in builds:
            if b.get("container"):
                n["docker"]["building"] += 1
            else:
                n[self._engine_of((b.get("ref") or "").split("/", 1)[0])]["building"] += 1
        return n

    def _terminal_runs(self) -> int:
        """Runs under way that no job of this daemon's runs (a terminal's `wjtest run`)."""
        return sum(1 for r in self.d.store.runs(200) if r.get("state") == "running" and not r.get("job"))

    def agents(self) -> list[dict]:
        """AI agents active here (the widget's AI rows): each with something running (VMs,
        containers, jobs), a request waiting for the user, or a screen used in the last
        AGENT_ACTIVE_S. {agent, vms, containers, jobs, asking: [why...], last}, asking first."""
        from .. import agents as ag
        from .leases import ACTIVE as LEASED
        now = time.time()
        rows: dict[str, dict] = {}

        def row(a: str) -> dict:
            return rows.setdefault(a, {"agent": a, "vms": 0, "containers": 0, "jobs": 0, "asking": [], "last": None})
        for x in self.d.leases.current():
            a = ((x.info or {}).get("client") or {}).get("agent")
            if a and x.state == LEASED and not x.target.startswith(("container:", "build:")):
                row(a)["vms"] += 1
        for j in self.d.store.active_jobs():
            if j.get("agent"):
                row(j["agent"])["jobs"] += 1
        made = ag.load(self.d.layout).get("made", {})
        for c in self._containers():
            a = (made.get(f"container:{c['name']}") or {}).get("agent")
            if a:
                row(a)["containers"] += 1
        for r in ag.requests(self.d.layout):
            row(r["agent"])["asking"].append(r["why"])
        cached = getattr(self, "_agents_seen", None)
        if not cached or now - cached[0] > 5:            # the records' files: read now and then
            cached = self._agents_seen = (now, {x["agent"]: x["last"] for x in self.d.agent_log.agents()})
        for a, last in cached[1].items():
            if now - last < AGENT_ACTIVE_S or a in rows:
                row(a)["last"] = last
        return sorted(rows.values(), key=lambda r: (not r["asking"], -(r["last"] or 0)))

    def summary(self, remote: bool = False) -> dict:
        d = self.d
        now = time.time()
        names = remote and not node_setting("status_users", True)
        who = (lambda u: "") if names else (lambda u: u or "")
        local_phys = self._local_physical()
        tests, builds = [], []
        for h in list(d.holds.values()):
            p = d.progress.get(h.ref) or {}
            row = {"ref": h.ref, "label": h.label, "user": who(h.user), "since": h.since,
                   "progress": p.get("progress"), "status": p.get("status") or "",
                   "kind": h.key.split(":", 1)[0]}
            if h.run:
                row["run"] = h.run          # the run its CLI records (wjtest test's): Activity
            # Its machine's lease (who has it, since when), as its running line says between tests.
            lease = d.leases.by_ref(h.ref)
            if lease:
                row.update(lease_user=who(lease.user), lease_since=lease.granted or lease.created, kept=bool(lease.kept))
            if h.key.startswith("layer:"):
                builds.append({"title": f"building {h.ref}", "state": "running", "user": who(h.user),
                               "ref": h.ref, "since": h.since, "layer": True, "label": h.label,
                               "progress": row["progress"], "status": row["status"]})
                continue
            name = h.ref.split("/", 1)[0]
            if name in self.physical_names():
                row["kind"] = "physical"
            row["desktop"] = name in local_phys
            tests.append(row)
        # Runs on this computer itself (--on host, and a paired computer's --on <node>/host here):
        # no machine to hold, so a test of their own. A run here on another computer is that one's.
        for r in d.runs.list(300):
            tg = r.get("target") or {}
            if r.get("state") in RUN_ACTIVE and isinstance(tg, dict) and tg.get("kind") == "host" and not tg.get("node"):
                tests.append({"ref": tg.get("name") or "host", "label": r.get("name") or "", "user": who(r.get("user")),
                              "since": r.get("started") or r.get("created"), "progress": r.get("progress"),
                              "status": r.get("status") or "", "kind": "host", "run": r["id"], "desktop": False,
                              **({"for": who(tg["for"])} if tg.get("for") else {})})
        tests.sort(key=lambda x: x["since"] or 0)
        leases, queued = [], []
        for x in d.leases.current():
            if x.target.startswith(("container:", "build:")):
                continue                       # a run's or check's container, a build's macOS slot: its hold or build says it
            row = {"ref": x.ref, "user": who(x.user), "since": x.granted or x.created, "kept": x.kept,
                   "screen": x.target == "host:screen"}
            if x.state == QUEUED:
                queued.append({**row, "position": d.leases.position(x)})
            elif x.state == ACTIVE and not x.kept:
                leases.append(row)
        jobs_running = 0
        # What Activity's Live lists as running: jobs of every kind, runs without a job (a
        # terminal's), and a terminal's builds and long commands (In a terminal). Not what's queued.
        under_way = 0
        failed = []        # failed lately: Activity's tab marks the ones its viewer hasn't seen
        for j in d.store.jobs(200):
            if j["state"] == "failed" and now - (j.get("ended") or j.get("created") or 0) < FAILED_S and len(failed) < 30:
                failed.append({"id": j["id"], "title": j.get("title") or " ".join(j.get("argv") or []),
                               "ended": j.get("ended") or j.get("created")})
        for j in d.store.active_jobs():          # every one under way, however many came since
            under_way += j["state"] == "running"
            if j.get("pool") == "build":
                # Its machine (or target), and how far it is: its log's latest line.
                line, pct = d.job_line(j) if j["state"] == "running" else ((j.get("note") or "waiting its turn"), None)
                ref = (j.get("refs") or [""])[0]
                # Installed by hand and its install VM up: waiting for a person, on its install screen.
                by_hand = bool(ref) and j["state"] == "running" and (d.layout.state / f"install-{ref}" / "install.json").is_file()
                builds.append({"title": j.get("title") or " ".join(j.get("argv") or []), "state": j["state"],
                               "ref": ref, "id": j["id"], "since": j.get("started") or j.get("created"),
                               **({"container": True} if (j.get("argv") or [])[:1] == ["container"] else {}),
                               "user": who(j.get("user")), "progress": pct, "status": line,
                               **({"by_hand": True} if by_hand else {})})
            elif j["state"] == "running":
                jobs_running += 1
        # The VMs running (as the scheduler last saw them, every few seconds), kept ones too: who
        # has each (its lease, else its owner), since when. One being tested is a test above.
        held = {t["ref"] for t in tests}
        running = []
        for ref in sorted(getattr(d, "_seen_running", None) or ()):
            if ref in held:
                continue
            lease = d.leases.by_ref(ref)
            owner = ""
            if not lease:
                with contextlib.suppress(Exception):
                    owner = d._guest(ref).instance_meta().get("owner") or ""
            running.append({"ref": ref, "user": who(lease.user if lease else owner),
                            "since": (lease.granted or lease.created) if lease else None,
                            "kept": bool(lease.kept) if lease else True,
                            "physical": ref.split("/", 1)[0] in self.physical_names()})
        # wjtest's containers running (a term's, one started from the Docker page, a kept run's),
        # each as a running machine is: its target, its name, since when. A test run's or a
        # check's is its test above (its target is held), so it isn't listed twice. A group's: one row.
        held_targets = {t["ref"] for t in tests if t.get("kind") == "container"}
        for c in self._containers():
            if c["target"] in held_targets and not grouppart.member(c["name"]):
                continue
            running.append({"ref": f"{c['target']}/{c['short']}" if c["target"] else c["short"], "user": "",
                            "since": c["since"], "kept": c["kept"], "physical": False, "container": c["name"],
                            **({"service": True} if c["service"] else {})})
        running = [{**x, "from": who(x["from"])} if x.get("group") else x for x in grouppart.folded(running)]
        screen = next((x for x in d.leases.current() if x.target == "host:screen" and x.state == ACTIVE), None)
        on_desktop = [t for t in tests if t["desktop"]]
        busy_by = ""
        if on_desktop:
            busy_by = f"{on_desktop[0]['user']} ({on_desktop[0]['label']})".replace(" ()", "")
        elif screen:
            busy_by = f"{who(screen.user)} (the screen)"
        devices = self._devices(who)
        out = {"v": 1, "node": d.node_name, "host": socket.gethostname(), "version": __version__,
               "time": now, "tests": tests, "running": running, "leases": leases, "queued": queued, "builds": builds,
               "sections": self._sections(tests, builds, len(devices)), "devices": devices,
               "activity": [{**a, "user": who(a["user"])} for a in list(d.activity.values())],
               "jobs_running": jobs_running, "under_way": under_way + self._terminal_runs() + sum(1 for b in builds if b.get("layer")) + len(d.activity), "failed": failed, **d.memory(),
               "resources": self.resources(),
               "desktop_busy": bool(on_desktop or screen), "desktop_by": busy_by.strip()}
        if not remote:
            runs = []
            for r in d.runs.list(20):
                tg = r.get("target") or {}
                runs.append({"id": r["id"], "name": r.get("name") or r["id"], "state": r.get("state"),
                             "target": tg.get("name") if isinstance(tg, dict) else tg,
                             "ended": r.get("ended"), "created": r.get("created"), "status": r.get("status") or ""})
                if len(runs) == 5:
                    break
            out["runs"] = runs
            with contextlib.suppress(Exception):          # never the widget's whole answer
                out["agents"] = self.agents()
        return out

    # ---- the lab -----------------------------------------------------------------------------
    def physical_rows(self) -> list[dict]:
        """A line for each physical machine this computer drives over SSH."""
        d = self.d
        rows = []
        for n in self.physical_names():
            try:
                g = d._guest(n)
            except Exception:  # noqa: BLE001 - a broken definition: the UI says so
                continue
            if g.conf.get("GUEST_TRANSPORT") == "local":
                continue
            h = d.holds.get(d._key(g))
            lease = next((x for x in d.leases.current() if x.target == f"qemu:{n}" and x.state == ACTIVE), None)
            p = d.progress.get(g.ref) or {}
            rows.append({"name": n, "kind": "physical", "ok": True, "address": g.ssh_host,
                         "tests": [{"ref": g.ref, "label": h.label, "user": h.user, "since": h.since,
                                    "progress": p.get("progress"), "status": p.get("status") or ""}] if h else [],
                         "leased_by": lease.user if lease else ""})
        return rows

    async def node_row(self, n: nodes.Node) -> dict:
        r = self.d.remote
        row = {"name": n.name, "kind": "node", "address": n.address, "color": n.color}
        if why := r.down.get(n.name):
            row.update(ok=False, error=why)          # not asked: remote.watching() is, in the background
            return row
        try:
            await r.info(n, timeout=LAB_TIMEOUT_S)
            s = r.session(n)
            async with s.get(r.url(n, "status"), timeout=aiohttp.ClientTimeout(total=LAB_TIMEOUT_S)) as resp:
                if resp.status != 200:
                    raise RuntimeError(f"/status: {resp.status} {(await resp.text())[:120]}")
                st = await resp.json()
        except Exception as e:  # noqa: BLE001
            from .remote import explain
            row.update(ok=False, error=explain(n.name, e))
            return row
        res = st.get("resources") or {}
        st["running"] = grouppart.folded(st.get("running") or [])          # an older wjtestd lists each node
        # What's on it, item by item (the widget trees them under the node), and as counts.
        row.update(items={k: (st.get(k) or [])[:8] for k in ("running", "leases", "queued", "builds", "activity")})
        row.update(ok=True, tests=st.get("tests") or [], devices=st.get("devices") or [], running=len(st.get("running") or []), queued=len(st.get("queued") or []),
                   sections=st.get("sections"),
                   builds=len(st.get("builds") or []), leases=len(st.get("leases") or []), under_way=st.get("under_way") or 0,
                   cpu=res.get("cpu"), mem_used=res.get("mem_used"), mem_total=res.get("mem_total"),
                   cpu_history=(res.get("cpu_history") or [])[-40:],
                   host=st.get("host"), failed=st.get("failed") or [])
        return row

    async def lab(self) -> list[dict]:
        hit = self._lab
        if hit and time.time() - hit[0] < LAB_CACHE_S:
            return hit[1]
        ns = nodes.all_nodes(self.d.layout)
        rows = list(await asyncio.gather(*(self.node_row(n) for n in ns)))
        rows += await asyncio.get_running_loop().run_in_executor(None, self.physical_rows)
        self._lab = (time.time(), rows)
        return rows

    # ---- markers on physical machines ----------------------------------------------------------
    def wanted_marks(self) -> dict[str, dict | None]:
        """For each physical machine reached over SSH: what its marker should say (None: none)."""
        d = self.d
        out: dict[str, dict | None] = {}
        for n in self.physical_names():
            try:
                g = d._guest(n)
            except Exception:  # noqa: BLE001
                continue
            if g.conf.get("GUEST_TRANSPORT") == "local":
                continue                       # this computer: its widget asks this daemon
            lease = next((x for x in d.leases.current() if x.target == f"qemu:{n}" and x.state == ACTIVE), None)
            h = d.holds.get(d._key(g))
            if not lease and not h:
                out[n] = None
                continue
            p = d.progress.get(g.ref) or {}
            out[n] = {"v": 1, "controller": d.node_name, "machine": n,
                      "lease": {"user": lease.user, "since": lease.granted or lease.created} if lease else None,
                      "tests": [{"label": h.label, "user": h.user, "since": h.since, "progress": p.get("progress"),
                                 "status": p.get("status") or ""}] if h else []}
        return out

    def write_mark(self, name: str, body: dict | None) -> bool:
        """Writes (or with None removes) the marker on `name`, over SSH. True when it worked."""
        from ..providers import qemu
        from ..providers.physical import PhysicalVM
        g = self.d._guest(name)
        vm = PhysicalVM(g, self.d.layout)
        fn = mark_name(self.d.node_name)
        script, shell = mark_script(g.windows, fn, None if body is None else json.dumps(body))
        try:
            r = subprocess.run(vm.argv(shell), input=script, capture_output=True, text=True,
                               timeout=20, env=qemu.ssh_env())
        except (OSError, subprocess.SubprocessError):
            return False
        return r.returncode == 0

    async def marking(self) -> None:
        loop = asyncio.get_running_loop()
        busy: set[str] = set()

        async def one(name: str, body: dict | None, text: str | None) -> None:
            try:
                ok = await loop.run_in_executor(None, self.write_mark, name, body)
            except Exception:  # noqa: BLE001
                ok = False
            if ok:
                if body is None:
                    self.marks.pop(name, None)
                else:
                    self.marks[name] = {"body": text, "at": time.time(), "tests": bool(body["tests"])}
            else:
                # Tried again on a later tick; a removal that keeps failing (the machine is off)
                # gives up after 10 minutes: its widget sees the marker stale anyway.
                m = self.marks.get(name)
                if body is None and m and time.time() - m["at"] > 600:
                    self.marks.pop(name, None)
            busy.discard(name)

        while not self.d.stopping.is_set():
            with contextlib.suppress(Exception):
                want = await loop.run_in_executor(None, self.wanted_marks)
                now = time.time()
                for name, body in want.items():
                    if name in busy:
                        continue
                    have = self.marks.get(name)
                    if body is None:
                        if have is None:
                            continue
                        text = None
                    else:
                        text = json.dumps(body, sort_keys=True)
                        if have and have["body"] == text and now - have["at"] < MARK_REFRESH_S:
                            continue
                        # Only progress changed: at most every MARK_MIN_S. A test starting or
                        # ending goes out at once.
                        if have and have["tests"] == bool(body["tests"]) and now - have["at"] < MARK_MIN_S:
                            continue
                    busy.add(name)
                    util.background(one(name, body, text))
                for name in [n for n in self.marks if n not in want and n not in busy]:
                    busy.add(name)                 # a machine removed while leased
                    util.background(one(name, None, None))
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self.d.stopping.wait(), SAMPLE_S)


def mark_name(node: str) -> str:
    return (re.sub(r"[^A-Za-z0-9._-]", "_", node) or "wjtest") + ".json"


def mark_script(windows: bool, fn: str, text: str | None) -> tuple[str, str]:
    """(script, shell) that writes `text` to the marker `fn` (None: removes it), in the
    account's ~/.local/share/wjtest/active/."""
    if windows:
        def q(s: str) -> str:
            return "'" + s.replace("'", "''") + "'"
        head = (f"$d = Join-Path $env:USERPROFILE {q(MARK_DIR.replace('/', chr(92)))}\n"
                f"$f = Join-Path $d {q(fn)}\n")
        if text is None:
            body = "Remove-Item -Force -ErrorAction SilentlyContinue $f\n"
        else:
            body = ("New-Item -ItemType Directory -Force $d | Out-Null\n"
                    f"[IO.File]::WriteAllText(\"$f.tmp\", {q(text)})\n"
                    "Move-Item -Force \"$f.tmp\" $f\n")
        return head + body, "powershell -NoProfile -Command -"
    head = f'd="$HOME/{MARK_DIR}"\nf="$d/{fn}"\n'
    if text is None:
        return head + 'rm -f "$f"\n', "sh -s"
    return head + f'mkdir -p "$d" && printf %s {shlex.quote(text)} >"$f.tmp" && mv -f "$f.tmp" "$f"\n', "sh -s"

