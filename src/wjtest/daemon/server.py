"""wjtestd: the HTTP API on a Unix socket for the CLI and tray, and on
127.0.0.1 for the web UI, plus the scheduler that turns lease events into jobs.

This module has the daemon (Daemon), who may call (the guards) and make_app; the routes are in
daemon/api/, a module per section, each adding its own (api/__init__.py: their order).

The daemon manages infrastructure only: images, instances,
containers, leases, holds and relays. It never reads a project's wjtest.toml and keeps no
project's results; projects run their tests from the CLI and take a *hold* on an instance
while they do.

Who is asking:
- The Unix socket (state/wjtestd.sock, 0600 in a 0700 directory): the node's own user, an
  admin. No further authentication.
- The UI listener on 127.0.0.1: the same user, Host and Origin checked, no CORS headers
 . Local programs send ui.json's token (0600); a browser its own session, from
  `wjtest ui`'s one-time code, as a header, never a cookie (uisession.py).
- The network listener ([node] listen in config.toml), when set: TLS 1.3 with a client
  certificate required; only paired computers' certificates complete the handshake, and each
  one is a computer here, by its name. Leases, holds and relays belong
  to it; it needs test to use the machines, control for what manages the node.
  Unpairing reloads the trust list and closes its connections.
- The pairing listener, while the network listener runs: TLS without a client certificate;
  a pairing code's secret, or a pairing request (paired.py), nothing else.
- The web UI on the local network (lan.py), only when turned on: HTTPS on every address, a
  paired device's cookie for the API (devices pair with a one-time code from this machine's own
  UI or CLI); the page itself for anyone, and the claim that pairs a device. Same-origin only.

As a dev box, the daemon also forwards /nodes/<node>/... to the nodes it was added to
(remote.py).
"""

from __future__ import annotations

import asyncio
import contextlib
import getpass
import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import threading
import time
import urllib.parse
from dataclasses import asdict
from pathlib import Path
from urllib.parse import unquote

from aiohttp import WSMsgType, web

from .. import __version__, agents, config
from ..containers import containerfs
from ..catalog import diskinfo, disktree, engines, guests
from ..host import hostos
from ..sharing import discover, identity
from ..catalog import layers, machines
from ..network import netwatch
from ..run import netvm
from .. import ui, util
from ..providers.container import TARGETS as CONTAINER_TARGETS
from . import agentlog, devicelease, hostscreen, lan, netlinks, pools, ports, rfb, terminals

# Split out of this module (2026-12-09 review, R2); every name stays importable from here.
from .commands import Commands, core_duration, form_extras, form_options, has_build  # noqa: F401
from .common import (  # noqa: F401
    API,
    CONTAINER_ACTIONS,
    CONTAINER_MB,
    ENROL_PORT,
    FORGET_LEASE_S,
    HELD_REFUSES,
    KEEP_JOB_DAYS,
    KEEP_JOBS,
    KEEP_LEASE_DAYS,
    KEEP_LEASES,
    LISTEN_PORT,
    MIN_CLIENT,
    PROGRESS_TTL_S,
    PRUNE_S,
    RESTART_EXIT,
    SESSION_VARS,
    TICK_S,
    TOUCH_S,
    UI_DIR,
    VM_ACTIONS,
    Busy,
    Caller,
    Helpers,
    Hold,
    Refused,
    du_bytes,
    headless_display,
    hold_run,
    mem_total_mb,
    node_config,
    parse_forwards,
    physical_refusal,
    session_env,
    shell_refusal,
    size_mb,
    up_options,
)
from .errors import Errors
from .holds import Holds
from .jobs import Jobs, default_command
from .leases import ACTIVE, CLIENT, IDLE_S, MAX_S, QUEUED, RELEASED, Event, Lease, LeaseError, Leases
from .remote import Remotes
from .runs import ACTIVE as RUN_ACTIVE
from .runs import Runs
from .status import Status
from .store import Store
from .transfers import WINDOWS_ISO, Transfers  # noqa: F401
from .uisession import UiSessions
from .paired import REQUEST_S, PairError, Paired


def socket_path(layout: config.Layout) -> Path:
    return layout.state / "wjtestd.sock"


def ui_info_path(layout: config.Layout) -> Path:
    return layout.state / "ui.json"


def ui_token(layout: config.Layout) -> str:
    """The UI's session token. Kept across daemon restarts (in the state directory, 0600), so
    a page left open carries on after `wjtest dev reload` or a service restart."""
    f = layout.state / "ui-token"
    with contextlib.suppress(OSError):
        tok = f.read_text().strip()
        if len(tok) >= 32:
            return tok
    tok = secrets.token_urlsafe(24)
    layout.state.mkdir(parents=True, exist_ok=True)
    fd = os.open(f, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        fh.write(tok + "\n")
    return tok


def headless_desktop(x: dict) -> bool:
    """Whether a container's desktop has no screen to show: GNOME Shell runs headless in wjtest's
    images, on a virtual monitor of its own, not on the X display their VNC server shows. By
    WJTEST_DRIVER, which a tools layer or saved layer inherits. From `inspect`."""
    return "WJTEST_DRIVER=gnome" in ((x.get("Config") or {}).get("Env") or [])


def vnc_port(x: dict) -> int | None:
    """The host port a container's VNC (5900) is published on, on this machine (a watched test
    run's, a wjtest image started with its desktop, any container that does so), from `inspect`; none when its desktop
    has no screen to show."""
    if headless_desktop(x):
        return None
    for p in (((x.get("NetworkSettings") or {}).get("Ports") or {}).get("5900/tcp") or []):
        if p.get("HostIp") in ("127.0.0.1", "0.0.0.0", "", "::1", "::") and str(p.get("HostPort", "")).isdigit():
            return int(p["HostPort"])
    return None


def vnc_password(x: dict) -> str | None:
    """A container's VNC password ($WJTEST_VNC_PASSWORD in its environment), from `inspect`."""
    for kv in (x.get("Config") or {}).get("Env") or []:
        if kv.startswith("WJTEST_VNC_PASSWORD="):
            return kv.split("=", 1)[1] or None
    return None


CONTAINER_ACTIONS_SEEN = {"start", "die", "destroy", "tag", "untag", "delete", "remove", "died", "untagged", "tagged"}


def container_event(x: dict) -> dict | None:
    """One of the engine's events, if it's about wjtest's containers or images: {what, name,
    action}. Docker's JSON (Type, Action, Actor.Attributes.name) and Podman's (Type, Status,
    Name) alike. The file browser's own containers (wjtest-browse-*) are left out."""
    kind = (x.get("Type") or x.get("type") or "").lower()
    action = (x.get("Action") or x.get("Status") or x.get("status") or "").split(":")[0].lower()
    name = (x.get("Actor") or {}).get("Attributes", {}).get("name") or x.get("Name") or x.get("from") or ""
    if kind not in ("container", "image") or action not in CONTAINER_ACTIONS_SEEN:
        return None
    if kind == "container" and name.startswith("wjtest-browse-"):
        return None
    if kind == "container" and not name.startswith("wjtest-"):
        # Another container (the Containers page lists them too): its start, stop and removal.
        return {"what": "other", "name": name, "action": action} if action in ("start", "die", "destroy", "died", "remove") else None
    # An image's untag and delete name only its id: rare enough to pass on whatever they are.
    if kind == "image" and "wjtest-" not in name and action not in ("untag", "delete", "remove", "untagged"):
        return None
    return {"what": kind, "name": name, "action": action}


def number(v, what: str) -> int:
    """A whole number from a request, or a 409 that says which one wasn't."""
    try:
        return int(v)
    except (TypeError, ValueError):
        raise Refused(f"{what}: a whole number, not {str(v)[:40]!r}") from None


def timestamp(v, what: str) -> float | None:
    """A time (seconds since the epoch) from a request, None when not given, or a 409."""
    if v in (None, ""):
        return None
    try:
        t = float(v)
    except (TypeError, ValueError):
        raise Refused(f"{what}: a time in seconds, not {str(v)[:40]!r}") from None
    if t != t or t in (float("inf"), float("-inf")):
        raise Refused(f"{what}: a time in seconds, not {str(v)[:40]!r}")
    return t


SIZE_RE = re.compile(r"^[1-9][0-9]{0,6}[MG]$")


def machine_sizes(body: dict) -> dict:
    """A new machine's memory and disk (4G, 512M), CPUs and hardware from a request: those
    given, checked (a 409 says which isn't right)."""
    out = {}
    for k in ("memory", "disk"):
        v = str(body.get(k) or "").strip().upper()
        if v and not SIZE_RE.match(v if v[-1] in "MG" else v + "G"):
            raise Refused(f"{k}: a size such as 4G or 512M, not {v[:20]!r}")
        if v:
            out[k] = v if v[-1] in "MG" else v + "G"
    if str(body.get("cpus") or "").strip():
        cpus = number(body["cpus"], "cpus")
        if not 1 <= cpus <= 256:
            raise Refused("cpus: 1 to 256")
        out["cpus"] = str(cpus)
    hw = str(body.get("hardware") or "")
    if hw and hw not in ("modern", "compatible"):
        raise Refused("hardware: modern or compatible")
    if hw:
        out["hardware"] = hw
    # Parts chosen on their own (the Add page's Custom hardware).
    from ..providers import qemu
    for key, allowed in (("disk_bus", qemu.DISK_BUSES), ("nic", tuple(qemu.NICS)), ("video", qemu.VIDEOS)):
        v = str(body.get(key) or "")
        if v and v not in allowed:
            raise Refused(f"{key}: {', '.join(allowed)}")
        if v:
            out[key] = v
    # Its desktop's look (appearance.py): light or dark, a solid background colour.
    from ..catalog import appearance
    theme, bg = str(body.get("theme") or ""), str(body.get("background") or "")
    try:
        appearance.check(theme, bg)
    except ui.Fatal as e:
        raise Refused(str(e)) from None
    if theme:
        out["theme"] = theme
    if bg:
        out["background"] = bg.lower()
    if body.get("by_hand"):
        out["by_hand"] = True             # a Mac set up by hand (machines.add)
    return out


def header_name(name: str) -> str:
    """A file name for Content-Disposition: what a guest's file system allows (quotes, line
    breaks) can't break the header."""
    return re.sub(r'[^A-Za-z0-9._+-]', "_", name)[:200] or "file"


async def zip_response(request, start, top: str, strip_first: bool, errors=None, reader=None) -> web.StreamResponse:
    """A folder as a .zip download, streamed: start() gives a process writing a tar of it to
    its stdout (archive.tar_to_zip turns that into the zip as it reads). Nothing is buffered
    but a few chunks; a client that goes away stops the process. A reader that fails part way
    leaves the zip unfinished (it won't open), and the Errors page says why. reader (a disk's
    session, a container reader) is kept from being closed as idle while the download runs."""
    import queue
    import threading

    from ..files import archive
    q: queue.Queue = queue.Queue(maxsize=32)
    stop = threading.Event()

    def put(item) -> None:
        while not stop.is_set():
            try:
                q.put(item, timeout=0.5)
                return
            except queue.Full:
                continue
        raise BrokenPipeError("the download was stopped")

    class Pipe:
        def write(self, b) -> int:
            if reader is not None:
                reader.used = time.time()
            put(bytes(b))
            return len(b)

        def flush(self) -> None:
            pass

    def work() -> None:
        proc = None
        try:
            proc = start()
            archive.tar_to_zip(proc.stdout, Pipe(), top, strip_first)
            rc = proc.wait(timeout=60)
            if rc:
                raise RuntimeError(proc.stderr.read().decode(errors="replace").strip() or f"exit {rc}")
            put(None)
        except BaseException as e:  # noqa: BLE001 - said on the Errors page, the stream ends
            # What the reader said beats what reading its output said ("empty file").
            if proc and not isinstance(e, BrokenPipeError):
                with contextlib.suppress(Exception):
                    if proc.wait(timeout=10):
                        e = RuntimeError(proc.stderr.read().decode(errors="replace").strip() or str(e))
            with contextlib.suppress(BrokenPipeError):
                put(e)
        finally:
            if proc and proc.poll() is None:
                proc.kill()

    resp = web.StreamResponse(headers={"Content-Type": "application/zip", "Cache-Control": "no-store",
                                       "Content-Disposition": f'attachment; filename="{header_name(top)}.zip"'})
    await resp.prepare(request)
    threading.Thread(target=work, daemon=True, name="zip").start()
    try:
        while True:
            item = await pools.long(q.get)
            if item is None:
                await resp.write_eof()
                break
            if isinstance(item, BaseException):
                if errors is not None and not isinstance(item, BrokenPipeError):
                    errors.add("request", f"downloading {top}.zip stopped part way", str(item))
                break
            await resp.write(item)
    finally:
        stop.set()
    return resp


# What makes the Docker page's listing (containers()) old: Docker's own events about wjtest's
# containers and images, leases, holds and jobs (builds). Anything else (another program's
# containers) shows within LISTING_S.
LISTING_CHANGES = frozenset({"container", "lease", "hold", "job"})
LISTING_S = 15.0
LISTING_STALE_S = 300.0   # older (nothing changed): still answered with at once, made again meanwhile
MEM_TTL_S = 2.0           # how long a reading of the devices' and the free memory is used again
# Requests that change nothing the listing shows (the UI's session and tickets, answers to agents,
# progress, errors, a lease's heartbeat): the listing as kept stays.
LISTING_SAME = re.compile(r"/(ui/|agents|progress|errors|activity|leases/[^/]+/(heartbeat|touch))")

class Daemon(Commands, Holds, Transfers):
    def __init__(self, layout: config.Layout, *, capacity_mb: int | None = None, clock=time.time,
                 command=default_command, ui_port: int | None = None):
        self.layout = layout
        layout.init()                               # identity/ and state/ private (util.make_private)
        self.user = getpass.getuser()
        cfg = node_config()
        self.capacity_mb = capacity_mb or int(cfg.get("capacity_mb") or mem_total_mb() * 3 // 4)
        self.store = Store(layout.state / "wjtestd.sqlite")
        self.leases = Leases(self.capacity_mb, clock=clock, per_user=int(cfg.get("per_user", 3)),
                             on_change=self.store.save_lease,
                             # Apple's licence and Virtualization.framework: two macOS VMs per Mac
                             # (a third fails to start, VZErrorDomain 6): the rest wait their turn.
                             slots={"macos": int(cfg.get("macos_slots", 2))}, slot_of=self._slot_of)
        # The budget counts the Android devices running on this computer (they take no lease);
        # with the computer's own capacity (not one given, as tests and embedders give), a lease
        # also waits for the computer's free memory.
        self._mem_seen: dict[str, tuple[float, int | None]] = {}
        self.leases.outside_mb = lambda: self._mem_now("devices", self.devices_mb)
        if capacity_mb is None:
            from ..mobile import android as _android
            self.leases.free_mb = lambda: self._mem_now("free", _android.available_mb)
        for lease in self.store.leases():
            self.leases.load(lease)
        self.leases.agent_rule = self.agent_lease
        self.leases.agent_vms = agents.vm_limit
        self.leases.still_up = self._still_up
        self.screens = hostscreen.Screens()     # the node's own screen, open in browsers
        self.leases_idle_s = int(cfg.get("idle_s") or IDLE_S)
        self.leases_max_s = int(cfg.get("max_s") or MAX_S)
        self.fixed_capacity = capacity_mb              # given (tests): settings don't change it
        self.apply_settings(grant=False)
        # What went wrong, for the UI's Errors page (refused requests, failed jobs, the UI's own).
        self.errors = Errors(layout.state / "errors.json", on_change=lambda event, entry: self._emit(
            "error", {"event": event, "id": entry.get("id"), "count": self.errors.failed()}))
        self.jobs = Jobs(self.store, layout.state / "jobs", self._emit, command=command,
                         pools={"build": config.build_limit()})
        self.runs = Runs(self.store, layout.state / "runs", self._emit, clock=clock)
        # Jobs a previous daemon left queued or running (it was killed, or crashed): none of
        # this daemon's, and nothing will finish them. Left as they were, they would show as
        # running for ever and keep `dev reload` and download deletes waiting on them.
        for j in self.store.active_jobs():
            if j["state"] in ("queued", "running"):
                j.update(state="cancelled", rc=j.get("rc"), ended=j.get("ended") or time.time(),
                         note="wjtestd stopped while it ran")
                self.store.save_job(j)
        self.holds: dict[str, Hold] = {}
        self.hold_sockets: dict[str, web.WebSocketResponse] = {}   # each hold's client, by its key
        self.activity: dict[str, dict] = {}      # terminals' long commands (activity.py)
        self.waiters: dict[str, list[asyncio.Future]] = {}
        self.sockets: set[web.WebSocketResponse] = set()
        self.ui_port = ui_port if ui_port is not None else int(os.environ.get("WJTEST_UI_PORT") or
                                                               cfg.get("ui_port") or 7310)
        self.token = ui_token(layout)
        self.ui_sessions = UiSessions(layout.state / "ui-sessions.json")
        self.agent_log = agentlog.AgentLog(layout.state / "agent-sessions",
                                           on_change=lambda agent, e: self._emit("agent", {"event": e["kind"], "agent": agent, "ref": e.get("ref")}))
        self.started = time.time()
        self.networks = netlinks.Links(self)         # networks on several computers (wjtest network, group)
        self.update_pending: dict | None = None      # a staged update (POST /daemon/update), for when idle
        self.stopping = asyncio.Event()
        self._storage: tuple[float, dict] | None = None
        # Network identity and the computers paired with this one.
        self.identity = identity.Identity(layout).ensure()
        self.paired = Paired(layout.state / "paired.json")
        self.tls = identity.ReloadableServer(self.identity, self.paired.trusted_pems())
        # The web UI on the local network (lan.py): off until turned on; paired devices only.
        self.lan = lan.Settings(layout)
        self.devices = lan.Devices(layout)
        self.lan_site: web.TCPSite | None = None
        self.lan_port: int | None = None
        self.runner: web.AppRunner | None = None
        self.listen = os.environ.get("WJTEST_LISTEN") or str(cfg.get("listen") or "")
        self.listen_port: int | None = None
        self.network_site: web.TCPSite | None = None     # the listener, while sharing is on
        self.address = str(cfg.get("address") or "")
        self.enrol_port = int(cfg.get("enrol_port") or ENROL_PORT)
        self.enrol_runner: web.AppRunner | None = None
        self.enrol_bound: int | None = None
        self.visible_until = 0.0                         # visible (set_visible): asks to pair are taken until then
        self.beacon = None                               # answering scans (discover.py), while visible
        self.node_name = str(cfg.get("name") or socket.gethostname().split(".")[0])
        self.peers: dict[str, set] = {}
        self.remote = Remotes(self)
        self.ports = ports.Ports(self)      # VMs' and containers' ports opened here
        self.terminals = terminals.Terminals(self)     # the pages' terminals
        self.looks = diskinfo.Sessions()     # disks being browsed (libguestfs)
        self.cfs = containerfs.Readers()     # container images being browsed
        self._python: dict[str, bool] = {}   # other containers: has python3 (by container id)
        self._listing: asyncio.Future | None = None   # containers() under way, for requests meanwhile
        # The last containers() and when (its generation: what changed since, by events, makes it old).
        self._listing_kept: tuple[int, float, dict] | None = None
        self._listing_gen = 0
        self.netwatch: dict[str, object] = {}  # VMs' network watchers (netwatch.Watcher), by ref
        # Start's staged starts (POST /start/staged), by id: kept in state/staged.json, so Start's
        # Recent lists one that failed before it started anything (it has no job of its own).
        self.detects: dict[str, dict] = {}     # Start's Suggest from the repository, by id (POST /runs/detect)
        self.building_on: dict[str, str] = {}   # a layer being built under a hold (<machine>/<key>): the layer it goes on
        self.staged: dict[str, dict] = {}
        try:
            for x in json.loads((layout.state / "staged.json").read_text()):
                if x.get("state") not in ("started", "failed"):
                    x.update(state="failed", error=x.get("error") or "wjtestd stopped while it was being made ready")
                self.staged[x["id"]] = x
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            pass
        self.net_watcher = None                # starts one (make_app's net_watch)
        self._hashing = threading.Lock()       # a download's SHA-256 being read (one at a time)
        self.netrec: dict[str, str] = {}       # and the recording each is making (its file's name)
        # What runs against an instance (or container target), shown in the UI: {ref: {...}}.
        self.progress: dict[str, dict] = {}
        # Copies run from here (wjtest copy, image pull/push; their jobs): how far each is, as
        # they report it (POST /copies), for the web UI's bars. Kept in memory only.
        self.copies: dict[str, dict] = {}
        self._progress_sent: dict[str, float] = {}
        self._progress_pending: set[str] = set()
        self._sends: set[asyncio.Future] = set()
        # The event loop the daemon serves on: _emit is called from worker threads too (handlers'
        # run_in_executor), and a websocket is only written to from it.
        try:
            self.loop: asyncio.AbstractEventLoop | None = asyncio.get_running_loop()
        except RuntimeError:
            self.loop = None
        # The widget's summary, the machine's load, markers on physical machines.
        self.status = Status(self)

    # ---- paired computers ------------------------------------------------------------------
    def track_peer(self, fp: str, transport) -> None:
        self.peers.setdefault(fp, set()).add(transport)

    def revoke(self, fps: list[str]) -> None:
        """New handshakes trust the paired computers only; open connections of these
        certificates end now."""
        self.tls.reload(self.paired.trusted_pems())
        for fp in fps:
            for t in self.peers.pop(fp, set()):
                with contextlib.suppress(Exception):
                    t.close()

    def _prune_peers(self) -> None:
        for fp in list(self.peers):
            self.peers[fp] = {t for t in self.peers[fp] if not t.is_closing()}
            if not self.peers[fp]:
                del self.peers[fp]

    def advertised(self) -> str:
        """The address dev boxes use for the main port: [node] address, else this host's
        name and the listening port."""
        if self.address:                        # a bare host: on the port this daemon listens on
            return identity.join_address(*identity.split_address(self.address, self.listen_port or LISTEN_PORT))
        host, port = identity.split_address(self.listen or f":{LISTEN_PORT}", LISTEN_PORT)
        if host in ("", "0.0.0.0", "::"):
            # Once: it's asked for on every /info, and a name lookup can block the whole daemon.
            if not getattr(self, "_host_name", None):
                self._host_name = hostos.host_name()
            host = self._host_name
        return identity.join_address(host, self.listen_port or port)

    async def set_sharing(self, on: bool) -> None:
        """Sharing on or off (Sharing › Access to this machine): the mutual-TLS listener started or stopped now,
        and `listen` in config.toml's [node] so it stays that way. Off: connections already
        open end, the pairing port closes; paired computers stay, for when it's on again."""
        if os.environ.get("WJTEST_LISTEN"):
            raise Refused("sharing is set by WJTEST_LISTEN for this daemon; change it there")
        if on:
            if self.network_site:
                return
            self.listen = self.listen or getattr(self, "listen_before", "") or f"0.0.0.0:{LISTEN_PORT}"
            from .startup import start_network
            try:
                await start_network(self, self.runner)
            except OSError as e:
                self.listen = ""
                raise Refused(f"can't listen on port {LISTEN_PORT}: {e}") from None
            config.set_node_setting("listen", self.listen)
        else:
            site, self.network_site = self.network_site, None
            if site:
                await site.stop()
            for fp in list(self.peers):
                for t in self.peers.pop(fp, set()):
                    with contextlib.suppress(Exception):
                        t.close()
            await self.end_visible("remote access off")
            await self.close_enrolment()
            self.listen_before = self.listen          # on again: the same address
            self.listen, self.listen_port = "", None
            config.set_node_setting("listen", None)
        self._emit("sharing", {"on": on})

    async def open_enrolment(self) -> None:
        if self.enrol_runner:
            return
        host, _ = identity.split_address(self.listen, LISTEN_PORT)
        runner = web.AppRunner(make_enrol_app(self), access_log=None)
        await runner.setup()
        site = web.TCPSite(runner, host or None, self.enrol_port, ssl_context=self.identity.enrol_context())
        try:
            await site.start()
        except OSError as e:
            await runner.cleanup()
            raise Refused(f"can't open the pairing port {self.enrol_port}: {e}") from None
        self.enrol_runner = runner
        self.enrol_bound = bound_port(site) or self.enrol_port
        self._emit("enrolment", {"open": True, "port": self.enrol_bound})

    def enrolment_needed(self) -> bool:
        """The pairing port is open while remote access is on and something needs it: this
        computer visible, a pairing code not yet used, or a request whose answer isn't collected."""
        return bool(self.network_site) and (self.visible() or bool(self.paired.pending_codes())
                                            or bool(self.paired.live_requests()))

    # ---- visible: other computers find this one and ask to pair, as with Bluetooth -------------
    def visible(self) -> bool:
        return bool(self.network_site) and time.time() < self.visible_until

    def visible_about(self) -> dict:
        """What a scan hears of this computer (discover.py)."""
        return {"node": self.node_name, "address": self.advertised(), "port": self.listen_port or LISTEN_PORT,
                "pair_port": self.enrol_bound or self.enrol_port, "fingerprint": self.identity.fingerprint,
                "version": __version__, "os": discover.os_name(), "until": int(self.visible_until)}

    async def set_visible(self, seconds: float) -> None:
        """Visible for `seconds` (remote access turned on first): the pairing port takes requests
        to pair, and scans on the local network find it. 0: not visible any more; requests already
        made are still answered."""
        if seconds <= 0:
            await self.end_visible("stopped")
            return
        if not self.network_site:
            await self.set_sharing(True)
        self.visible_until = time.time() + seconds
        await self.open_enrolment()
        if self.beacon is None:
            try:
                self.beacon = await discover.answer(self.visible_about, self.enrol_bound or self.enrol_port)
            except OSError as e:       # its port taken: found by address only
                print(f"wjtestd: visible, but scans can't find it: UDP port {self.enrol_bound or self.enrol_port}: {e}", flush=True)
        self._emit("sharing", {"on": True, "visible_until": self.visible_until})

    async def end_visible(self, why: str) -> None:
        was = self.visible_until
        self.visible_until = 0.0
        beacon, self.beacon = self.beacon, None
        if beacon:
            beacon.close()
        if self.enrol_runner and not self.enrolment_needed():
            await self.close_enrolment()
        if was:
            self._emit("sharing", {"on": bool(self.network_site), "visible_until": 0, "why": why})

    async def close_enrolment(self) -> None:
        runner, self.enrol_runner = self.enrol_runner, None
        if runner:
            await runner.cleanup()
            self._emit("enrolment", {"open": False})

    # ---- events --------------------------------------------------------------------------
    def _emit(self, kind: str, data: dict) -> None:
        if kind in LISTING_CHANGES:
            self._listing_gen += 1                 # containers() as kept is old now
        seq = self.store.add_event(time.time(), {"kind": kind, **data})
        msg = json.dumps({"seq": seq, "kind": kind, **data})
        if not self.sockets:
            return
        try:
            asyncio.get_running_loop()
        except RuntimeError:          # a worker thread: the sends are the loop's to start
            if self.loop is not None and not self.loop.is_closed():
                self.loop.call_soon_threadsafe(self._send_all, msg)
            return
        self._send_all(msg)

    def _send_all(self, msg: str) -> None:
        for ws in list(self.sockets):
            if not ws.closed:
                # Kept until done: the event loop holds only a weak reference to a task.
                t = asyncio.ensure_future(ws.send_str(msg))
                self._sends.add(t)
                t.add_done_callback(self._sends.discard)

    def _lease_events(self, events: list[Event]) -> None:
        for ev in events:
            self._emit("lease", {"event": ev.kind, "detail": ev.detail, "lease": ev.lease.to_dict(time.time())})
            if ev.lease.target == hostscreen.TARGET and ev.kind in ("granted", "released"):
                self.screens.close_all()            # reconnected with the rights they have now
            if ev.kind == "granted":
                for f in self.waiters.pop(ev.lease.id, []):
                    if not f.done():
                        f.set_result(True)
                if ev.lease.info.get("autostart"):
                    if devicelease.is_device(ev.lease):
                        devicelease.start(self, ev.lease)
                    else:
                        self._start_instance(ev.lease)
            elif ev.kind == "released":
                for f in self.waiters.pop(ev.lease.id, []):
                    if not f.done():
                        f.set_result(False)
                if devicelease.is_device(ev.lease):
                    devicelease.stop(self, ev.lease)
                if ev.lease.target.startswith("qemu:"):
                    self._note_stop(ev.lease, ev.detail)
                    if not ev.lease.info.get("no_stop"):
                        self._stop_instance(ev.lease)

    def _note_stop(self, lease: Lease, reason: str) -> None:
        """When the VM's lease ended and why, kept with the VM (instance.json's last_stop): a
        command that finds it stopped later can say why (guests.stop_note)."""
        with contextlib.suppress(Exception):            # a machine since removed, a disk gone
            g = self._guest(lease.ref)
            if g.physical or not g.instance.is_dir():
                return
            m = g.instance_meta()
            m["last_stop"] = {"at": int(time.time()), "reason": reason or "released"}
            (g.instance / "instance.json").write_text(json.dumps(m, indent=2) + "\n")

    def _wait_granted(self, lease: Lease) -> asyncio.Future:
        f = asyncio.get_event_loop().create_future()
        if lease.state == ACTIVE:
            f.set_result(True)
        elif lease.state == QUEUED:
            self.waiters.setdefault(lease.id, []).append(f)
        else:
            f.set_result(False)
        return f

    # ---- instances -----------------------------------------------------------------------
    def _guest(self, ref: str) -> guests.Guest:
        return guests.load(ref, self.layout)

    def _slot_of(self, target: str) -> str:
        """A lease target's slot: "macos" for a macOS machine's VM (or its layer build)."""
        kind, _, rest = target.partition(":")
        if kind not in ("qemu", "build") or not rest:
            return ""
        try:
            return "macos" if self._guest(rest.split("/", 1)[0]).macos else ""
        except Exception:                          # a machine since removed: no slot
            return ""

    def _still_up(self, lease: Lease) -> bool:
        """A released lease's VM still running (it's being shut down): it holds its slot."""
        if not lease.slot or lease.info.get("no_stop"):
            return False
        try:
            return self._running(self._guest(lease.ref))
        except Exception:                          # a machine since removed, a ref that isn't a VM's
            return False

    @staticmethod
    def _key(g: guests.Guest) -> str:
        return f"qemu:{g.name}/{g.instance_name}"

    def _running(self, g: guests.Guest) -> bool:
        from ..util import pid_alive
        if g.physical:
            return g.up_file.exists()          # held (providers/physical.py): a computer is never "off"
        return pid_alive(g.pid_file)

    def _alloc_port(self) -> int:
        taken = {int(x.info["port"]) for x in self.leases.current() if x.info.get("port")}
        port = 2222
        while port < 2999:
            if port not in taken:
                with socket.socket() as s:
                    try:
                        s.bind(("127.0.0.1", port))
                        return port
                    except OSError:
                        pass
            port += 1
        raise LeaseError("no free SSH port (2222-2999)")

    def _env(self, extra: dict | None = None) -> dict[str, str]:
        return {**self.store.get("session_env", {}), "WJTEST_VM_HEADLESS": headless_display(), **(extra or {})}

    def _start_instance(self, lease: Lease) -> dict:
        self.looks.close_under(self._guest(lease.ref).instance)
        port = lease.info.get("port") or (self._guest(lease.ref).port() if self._guest(lease.ref).physical
                                          else self._alloc_port())
        lease.info["port"] = port
        env = {"WJTEST_SSH_PORT": str(port)}
        if lease.info.get("display"):
            env["WJTEST_VM_DISPLAY"] = lease.info["display"]
        if lease.info.get("remote"):
            # Someone else's instance: no window or sound on this machine, watched through VNC.
            env.update(WJTEST_VM_DISPLAY=headless_display(), WJTEST_VM_AUDIO="none")
        if lease.info.get("memory_mb"):
            env["WJTEST_VM_MEMORY"] = f"{int(lease.info['memory_mb'])}M"
        g = self._guest(lease.ref)
        argv = ["vm", "up", lease.ref] + (["--layer", lease.info["layer"]] if lease.info.get("layer") else [])
        for opt, k in (("--life", "life"), ("--owner", "owner"), ("--display", "vm_display"),
                       ("--forwards", "forwards"), ("--lab", "lab"), ("--iso", "iso"), ("--share", "share"),
                       ("--network", "network"), ("--as", "as_name")):
            if lease.info.get(k):
                argv += [opt, lease.info[k]]
        if lease.info.get("share_rw"):
            argv.append("--share-rw")
        if lease.info.get("netwatch"):
            argv.append("--netwatch")
        if lease.info.get("new_network"):
            argv.append("--new-network")
        job = self.jobs.submit(argv, cwd=str(self.layout.root), env=self._env(env),
                               title=f"start {lease.ref}", user=lease.user, locks=[self._key(g)], refs=[lease.ref],
                               client=lease.info.get("client"), after=lambda j, lid=lease.id: self._after_start(lid, j))
        lease.info["start_job"] = job["id"]
        self.store.save_lease(lease)
        return job

    def _after_start(self, lid: str, job: dict) -> None:
        lease = self.leases.all.get(lid)
        if not lease or lease.state != ACTIVE:
            return
        if job["state"] != "done":
            self._lease_events(self.leases.release(lease, f"start failed ({job['id']})"))
        else:
            # The idle time counts from when the instance is ready, not from the grant.
            self.leases.touch(lease)
            if lease.info.get("netwatch") and self.net_watcher:
                # Watched from boot: QEMU's capture since its first packet, adopted now (a macOS
                # VM's from here); kept up whether or not anyone looks.
                g = self._guest(lease.ref)

                def watch():
                    with contextlib.suppress(Exception):
                        self.net_watcher(g)
                threading.Thread(target=watch, daemon=True, name="netwatch-start").start()
            if lease.info.get("start") and not lease.info.get("setup_job"):
                self._setup_start(lease)

    def _setup_start(self, lease: Lease) -> dict:
        """A started VM (POST /start): what it was started with brought in,
        as a job of its lease's holder (its log is the VM page's Output)."""
        from ..checks import launch
        p = lease.info["start"]
        job = self.jobs.submit(launch.open_argv(lease.ref, p, p.get("local", "")), cwd=str(self.layout.root),
                               env=self._env(), title=f"{launch.describe(p)} in {lease.ref}", user=lease.user,
                               refs=[lease.ref], client=lease.info.get("client"),
                               # A check records itself as a run: through this daemon, not --local.
                               local=p["action"] not in ("check", "run"),
                               after=lambda j, lid=lease.id: self._after_setup(lid, j))
        lease.info["setup_job"] = job["id"]
        self.store.save_lease(lease)
        self._emit("lease", {"event": "setup", "lease": lease.to_dict(time.time())})
        return job

    def _after_setup(self, lid: str, job: dict) -> None:
        """A start's setup ended: its upload goes once no start waits for it; a check's VM is
        released (nobody takes it over: its run has the report). Install and start (run) keeps
        it: its screen is handed over, the program running."""
        lease = self.leases.all.get(lid)
        p = (lease.info.get("start") if lease else None) or {}
        if p.get("upload"):
            self.upload_done(p["upload"])
        if lease and p.get("action") == "check" and lease.state == ACTIVE:
            self._lease_events(self.leases.release(lease, f"checked ({job['state']})"))

    def _stop_instance(self, lease: Lease, how: str = "down", force: bool = False) -> dict | None:
        g = self._guest(lease.ref)
        # Given up while it starts: it runs by the time this has the instance, so it's stopped too.
        start = self.store.job(lease.info.get("start_job") or "") or {}
        up = self._running(g) or start.get("state") in ("queued", "running")
        steps = [["vm", how, lease.ref]] if up else []
        if not lease.kept:
            steps.append(["vm", "discard", lease.ref])
        if not steps:
            return None
        # A forced stop doesn't wait for a CLI's hold on the instance; a kill doesn't wait for a
        # stop under way.
        locks = [] if force or how == "kill" else [self._key(g)]
        client = lease.info.get("client")
        job = self.jobs.submit(steps[0], cwd=str(self.layout.root), env=self._env(), title=f"{how} {lease.ref}",
                               user=lease.user, locks=locks, refs=[lease.ref], client=client,
                               after=(lambda j, r=lease.ref, rest=steps[1:], o=client:
                                      self._chain(r, rest, o)) if steps[1:] else None)
        lease.info["stop_job"] = job["id"]
        self.store.save_lease(lease)
        return job

    def _chain(self, ref: str, steps: list[list[str]], client: dict | None = None) -> None:
        g = self._guest(ref)
        for argv in steps:
            self.jobs.submit(argv, cwd=str(self.layout.root), env=self._env(), title=f"{argv[1]} {ref}",
                             user=self.user, locks=[self._key(g)], refs=[ref], client=client)

    # -- the web UI on the local network (lan.py) --
    async def start_lan(self) -> None:
        """HTTPS on every address, its certificate covering this machine's addresses."""
        if self.lan_site or not self.runner:
            return
        ips = [a["ip"] for a in lan.addresses()]
        ctx = await asyncio.get_event_loop().run_in_executor(None, self.identity.lan_context, ips)
        site = web.TCPSite(self.runner, None, self.lan.port, ssl_context=ctx)
        await site.start()
        self.lan_site, self.lan_port = site, bound_port(site) or self.lan.port

    async def stop_lan(self) -> None:
        if self.lan_site:
            await self.lan_site.stop()
        self.lan_site, self.lan_port = None, None

    def lan_info(self) -> dict:
        addrs = lan.addresses()
        return {"enabled": self.lan.enabled, "running": self.lan_site is not None, "port": self.lan_port or self.lan.port,
                "addresses": addrs,
                "urls": [lan.url(a["ip"], self.lan_port) for a in addrs if a["reachable"]] if self.lan_site else [],
                "fingerprint": self.identity.lan_fingerprint, "devices": self.devices.public()}

    def reconcile(self) -> None:
        """After a restart: leases whose instance is gone end; running instances without a
        lease (started by `--local`, or while the daemon was down) get a lease."""
        for lease in list(self.leases.active()):
            if lease.target.startswith("qemu:"):
                if not self._running(self._guest(lease.ref)):
                    lease.info["no_stop"] = True
                    self._lease_events(self.leases.release(lease, "instance not running after a daemon restart"))
            elif lease.target.startswith("container:"):
                self._lease_events(self.leases.release(lease, "daemon restarted during the run"))
        for lease in list(self.leases.queued()):
            self._lease_events(self.leases.release(lease, "daemon restarted"))
        for name in guests.names():
            for inst in guests.instances(name, self.layout):
                g = self._guest(f"{name}/{inst}")
                if self._running(g) and not self.leases.holder(f"qemu:{name}/{inst}"):
                    kept = g.life == "kept"
                    lease, ev = self.leases.request(f"qemu:{name}", g.instance_meta().get("owner") or self.user,
                                                    instance=inst, kept=kept,
                                                    mem_mb=self._mem(g), count_limit=False,
                                                    info={"port": g.port(), "adopted": True})
                    self._lease_events(ev)

    def _mem_now(self, what: str, fn) -> int | None:
        """fn(), at most once every MEM_TTL_S (the lease queue asks often)."""
        hit = self._mem_seen.get(what)
        if hit and time.monotonic() - hit[0] < MEM_TTL_S:
            return hit[1]
        try:
            v = fn()
        except Exception:  # noqa: BLE001 (a reading that fails is no reading)
            v = hit[1] if hit else (0 if what == "devices" else None)
        self._mem_seen[what] = (time.monotonic(), v)
        return v

    def memory(self) -> dict:
        """wjtest's memory on this computer, for its meters. Reserved: capacity_mb (its budget),
        used_mb (reserved of it), leases_mb (VMs' and containers' of that; containers_mb the
        containers'), devices_mb (Android devices'). The computer: total_mb, free_mb (None when it
        can't say). Taken: rss_mb {vms, devices}, what wjtest's VMs and devices hold now (None
        where it can't be read)."""
        from ..mobile import android
        total = self._mem_now("total", mem_total_mb)
        # A leased device's memory is its lease's: shown with the devices', not the VMs'.
        leased_devices = sum(x.mem_mb for x in self.leases.active() if devicelease.is_device(x))
        return {"capacity_mb": self.capacity_mb, "used_mb": self.leases.used_mb(),
                "leases_mb": self.leases.leases_mb() - leased_devices,
                "containers_mb": sum(x.mem_mb for x in self.leases.active() if x.target.startswith("container:")),
                "devices_mb": self.leases.outside_mb() + leased_devices, "free_mb": self._mem_now("free", android.available_mb),
                "total_mb": total, "rss_mb": self._mem_now("rss", self.taken_mb)}

    def taken_mb(self) -> dict | None:
        """What wjtest's VMs (QEMU and Apple Virt processes of its data folder) and Android
        devices (their emulators' process groups) hold now, MB: {vms, devices}; None without ps."""
        from ..mobile import android
        try:
            r = subprocess.run(["ps", "-A", "-o", "pgid=,rss=,args="], capture_output=True, text=True, timeout=5)
        except (OSError, subprocess.SubprocessError):
            return None
        if r.returncode != 0:
            return None
        groups = {int(d["pgid"]) for d in android.host_devices(self.layout) if d.get("pgid")}
        root, vms, devs = str(self.layout.root), 0, 0
        for line in r.stdout.splitlines():
            parts = line.split(None, 2)
            if len(parts) < 3 or not parts[0].isdigit() or not parts[1].isdigit():
                continue
            pgid, kb, args = int(parts[0]), int(parts[1]), parts[2]
            exe = Path(args.split(" ", 1)[0]).name
            if pgid in groups:
                devs += kb
            elif (exe.startswith("qemu-system") or exe == "wjtest-vz") and root in args:
                vms += kb
        return {"vms": vms // 1024, "devices": devs // 1024}

    def devices_changed(self) -> None:
        """An Android device on this computer started or stopped: its memory read again, and
        queued leases that fit now start."""
        self._mem_seen.pop("devices", None)
        self._mem_seen.pop("free", None)
        self._lease_events(self.leases._grant())

    def devices_mb(self) -> int:
        """The memory the Android devices running on this computer take: each its profile's
        (profiles.need_mb), or DEVICE_MB for a profile no longer defined."""
        from ..mobile import android, profiles
        total = 0
        leased = devicelease.leased_serials(self)          # their memory is their lease's
        for d in android.host_devices(self.layout):
            if d["serial"] in leased:
                continue
            try:
                total += profiles.need_mb(profiles.get(d.get("profile") or "phone"))
            except (ValueError, KeyError, ui.Fatal):
                total += android.DEVICE_MB
        return total

    def _mem(self, g: guests.Guest) -> int:
        if g.physical:
            return 0                           # its own memory, not this node's
        return size_mb(config.env("VM_MEMORY") or g["GUEST_MEMORY"] or "6G", 6144)

    def running_refs(self) -> set[str]:
        out = set()
        for name in guests.names():
            for inst in guests.instances(name, self.layout):
                g = self._guest(f"{name}/{inst}")
                if self._running(g):
                    out.add(g.ref)
        return out

    def watch_instances(self, now: set[str]) -> None:
        """VMs that stopped by themselves (the guest shut down, QEMU crashed) end their lease
        (a temporary VM is discarded with it); VMs started or stopped outside the daemon are
        announced. The UI hears of it either way."""
        before, self._seen_running = getattr(self, "_seen_running", None), now
        for lease in list(self.leases.active()):
            if not lease.target.startswith("qemu:") or lease.ref in now or lease.info.get("saving"):
                continue
            g = self._guest(lease.ref)
            lock = self.jobs.locks.get(self._key(g))
            start = self.jobs.get(lease.info["start_job"]) if lease.info.get("start_job") else None
            if (lock and lock.locked()) or (start and start["state"] in ("queued", "running")):
                continue    # a job is starting, stopping or saving it
            if not start and not lease.info.get("adopted") and not lease.info.get("port"):
                continue    # never started by the daemon (a CLI hold, a queued start)
            if start is None and time.time() - (lease.granted or 0) < 60:
                continue
            self._lease_events(self.leases.release(lease, "the VM stopped by itself"))
        if before is not None and now != before:
            for ref in sorted(now ^ before):
                self._emit("instance", {"event": "running" if ref in now else "stopped", "ref": ref})

    async def container_events(self) -> None:
        """wjtest's containers and images starting, stopping, built and removed, as "container"
        events (the UI's Containers page redraws on them): from the engine's own event stream,
        so a test run's containers show the moment they start, not at the next lease event."""
        while not self.stopping.is_set():
            e = util.engine()
            if not e:
                return
            proc = None
            try:
                proc = await asyncio.create_subprocess_exec(e, "events", "--format", "{{json .}}", stdout=asyncio.subprocess.PIPE,
                                                            stderr=asyncio.subprocess.DEVNULL)
                while line := await proc.stdout.readline():
                    with contextlib.suppress(ValueError, AttributeError):
                        ev = container_event(json.loads(line))
                        if ev:
                            self._emit("container", ev)
            except (OSError, asyncio.CancelledError):
                if proc and proc.returncode is None:
                    proc.kill()
                if self.stopping.is_set():
                    return
            finally:
                if proc and proc.returncode is None:
                    proc.kill()
            # The engine restarted (or isn't up yet): try again shortly.
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self.stopping.wait(), 5)

    def blueprints_changed(self) -> bool:
        """Whether the blueprints changed on disk since the last look, by anyone (the CLI's
        `blueprint delete`, an editor, a folder removed): the scheduler then sends an event, so
        open pages (Blueprints, Add machine, Docker) show it."""
        from ..catalog import blueprints
        sig = []
        for root, _ in blueprints._dirs():
            if root.is_dir():
                for d in root.iterdir():
                    f = d / "blueprint.toml"
                    with contextlib.suppress(OSError):
                        sig.append((d.name, f.stat().st_mtime_ns))
        sig = tuple(sorted(sig))
        last, self._bp_sig = getattr(self, "_bp_sig", None), sig
        return last is not None and sig != last

    def prune(self) -> None:
        """Retention, off the event loop: old jobs (records and logs), released leases' records,
        old runs. None that is still running."""
        now = time.time()
        old = [j for j in self.store.old_jobs(KEEP_JOBS, now - KEEP_JOB_DAYS * 86400) if j not in self.jobs.tasks]
        self.store.delete_jobs(old)
        for jid in old:
            with contextlib.suppress(OSError):
                self.jobs.log_path(jid).unlink()
        self.store.prune_leases(KEEP_LEASES, now - KEEP_LEASE_DAYS * 86400)
        self.runs.prune()
        for name in self.prune_exports(now):
            if name.endswith(".qcow2"):
                self._emit("export", {"event": "deleted", "name": name})

    async def scheduler(self) -> None:
        pruned = 0.0
        while not self.stopping.is_set():
            if time.time() - pruned > PRUNE_S:
                pruned = time.time()
                with contextlib.suppress(Exception):
                    self.leases.forget(pruned - FORGET_LEASE_S)       # on the loop: it's the loop's
                with contextlib.suppress(Exception):
                    await asyncio.get_running_loop().run_in_executor(None, self.prune)
            with contextlib.suppress(Exception):
                self._lease_events(self.leases.tick())
            with contextlib.suppress(Exception):
                self._lease_events(devicelease.gone(self))
            with contextlib.suppress(Exception):
                # Looking at the pid files off the event loop; acting on what changed on it.
                running = await asyncio.get_running_loop().run_in_executor(None, self.running_refs)
                self.watch_instances(running)
                self.ports.tick(running)
                self.terminals.tick()
            with contextlib.suppress(Exception):
                await asyncio.get_running_loop().run_in_executor(None, self.looks.reap)
            with contextlib.suppress(Exception):
                await asyncio.get_running_loop().run_in_executor(None, self.cfs.reap)
            with contextlib.suppress(Exception):
                # Read off the event loop; told about on it (events go out from the loop only).
                if await asyncio.get_running_loop().run_in_executor(None, self.blueprints_changed):
                    self._emit("blueprint", {"event": "changed"})
            with contextlib.suppress(Exception):
                self.expire_progress()
            with contextlib.suppress(Exception):
                self.runs.tick()
            with contextlib.suppress(Exception):
                await asyncio.get_running_loop().run_in_executor(None, self.expire_kept_runs)
            with contextlib.suppress(Exception):
                soon, ended = await asyncio.get_running_loop().run_in_executor(None, agents.expiring, self.layout)
                for x in soon:
                    self._emit("agent", {"event": "allowance-ending", **x})
                for p in ended:
                    self._emit("agent", {"event": "allowance-ended", "perm": p, "why": "time's up"})
            with contextlib.suppress(Exception):
                for name in await asyncio.get_running_loop().run_in_executor(None, agents.expire_containers, self.layout):
                    self._emit("container", {"event": "removed", "name": name})
            with contextlib.suppress(Exception):
                await self.networks.tick()
            with contextlib.suppress(Exception):
                for added in await self.remote.poll_requests():
                    self._emit("node", {"event": "added", "name": added["name"], "by": "request"})
            with contextlib.suppress(Exception):
                self._prune_peers()
                if self.visible_until and not self.visible():
                    await self.end_visible("time's up")
                if self.enrol_runner and not self.enrolment_needed():
                    await self.close_enrolment()
                elif not self.enrol_runner and self.enrolment_needed():
                    await self.open_enrolment()          # its port was taken at the start
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self.stopping.wait(), TICK_S)

    # ---- progress (what runs against an instance, for the UI) ----------------------------------
    def set_progress(self, ref: str, progress, status, *, by: str, hold: str | None = None,
                     ttl: float | None = None) -> dict:
        """A percentage (0-100, or None: under way) and a status line for `ref`. From a hold
        (the CLI's check, deploy...: it ends with the hold), from `wjtest progress` or from
        inside the guest (http://10.0.2.100/: it ends after `ttl` without updates)."""
        try:
            p = None if progress in (None, "", "-") else max(0.0, min(100.0, float(progress)))
        except (TypeError, ValueError):
            raise Refused("progress: a number from 0 to 100, or none") from None
        if hold is None:
            # While someone holds it (a check running), the guest's updates are that check's:
            # they end with the hold, not minutes later.
            hold = next((h.id for h in self.holds.values() if h.ref == ref), None)
        entry = {"ref": ref, "progress": p, "status": str(status or "")[:200], "by": by[:80],
                 "updated": time.time(), "hold": hold,
                 "until": time.time() + (ttl or PROGRESS_TTL_S) if hold is None else None}
        self.progress[ref] = entry
        self._send_progress(ref)
        return entry

    def clear_progress(self, ref: str, hold: str | None = None) -> None:
        cur = self.progress.get(ref)
        if cur and (hold is None or cur.get("hold") == hold):
            del self.progress[ref]
            self._send_progress(ref)

    def _send_progress(self, ref: str) -> None:
        """At most two events a second per ref; the last state always goes out."""
        now = time.time()
        last = self._progress_sent.get(ref, 0.0)
        if now - last >= 0.5:
            self._progress_sent[ref] = now
            self._emit("progress", {"ref": ref, "progress": self.progress.get(ref)})
        elif ref not in self._progress_pending:
            self._progress_pending.add(ref)

            def later(r=ref):
                self._progress_pending.discard(r)
                self._progress_sent[r] = time.time()
                self._emit("progress", {"ref": r, "progress": self.progress.get(r)})
            with contextlib.suppress(RuntimeError):
                asyncio.get_running_loop().call_later(0.5 - (now - last), later)

    def expire_progress(self) -> None:
        for ref, e in list(self.progress.items()):
            if e.get("until") and e["until"] < time.time():
                self.clear_progress(ref)

    def save_layer(self, g: guests.Guest, lease: Lease, key: str, meta: dict, user: str) -> dict:
        """The instance becomes the project layer `key`: a build on a
        node, done by a remote CLI through the relay. The job shuts it down cleanly and moves
        its disk under layers/; the lease ends with it."""
        if not layers.KEY_RE.match(key):
            raise Refused(f"bad layer key '{key}'")
        if layers.project_layer(self.layout, g.name, key):
            raise Refused(f"{g.name} has a layer {key} already")
        allowed = {"project", "packages", "script", "hash", "minutes", "tools", "installed",
                   "toolset_versions", "vcpkg_installed", "below"}
        meta = {k: v for k, v in meta.items() if k in allowed}
        if len(json.dumps(meta)) > 16000:
            raise Refused("layer metadata too large")
        argv = ["vm", "save-layer", g.ref, key, json.dumps(meta, separators=(",", ":"))]
        lease.info["saving"] = key

        def after(job: dict, lid=lease.id) -> None:
            x = self.leases.all.get(lid)
            if x is None:
                return
            x.info.pop("saving", None)
            if job["state"] == "done":
                x.info["no_stop"] = True
                self._lease_events(self.leases.release(x, f"saved as layer {key}"))
            self.store.save_lease(x)
        return self.jobs.submit(argv, cwd=str(self.layout.root), env=self._env(), title=f"save {g.ref} as {key}",
                                user=user, locks=[self._key(g)], refs=[g.ref, g.name], after=after)

    # ---- the workbench ------------------------------------
    def instance_name(self, name: str, c: Caller) -> str:
        """A name for a VM of one's own: free on this machine; on a node it starts with its
        owner's name, so two users can't collide."""
        name = (name or "").strip().lower()
        if not name:
            name = "dbg-" + secrets.token_hex(2)
        if c.remote and not name.startswith(f"{c.user.replace('_', '-')}-"):
            name = f"{c.user.replace('_', '-')}-{name}"
        if not guests.INSTANCE_RE.match(name) or name == "build" or name.startswith("l-"):
            raise Refused(f"bad name '{name}': lowercase letters, digits and -, at most 32, not l-…")
        return name

    def layer_name(self, g: guests.Guest, name: str, c: Caller) -> str:
        """A saved layer's name: not a project key's shape (<project>-<12 hex>), not taken;
        on a node prefixed with its owner."""
        name = (name or "").strip().lower()
        if c.remote and not name.startswith(f"{c.user}."):
            name = f"{c.user}.{name}"
        if not layers.KEY_RE.match(name) or re.search(r"-[0-9a-f]{12}$", name) or name.endswith((".build", ".failed")):
            raise Refused(f"bad layer name '{name}': lowercase letters, digits, . _ -; not like a project "
                          "layer's key (<project>-<12 hex digits>)")
        if (self.layout.layers / g.name / name).exists():
            raise Refused(f"{g.name} has a layer {name} already")
        return name

    def owned_bytes(self, user: str) -> tuple[int, int]:
        """(kept instances, bytes of kept instances, saved layers and disk exports) a user owns here."""
        count, size = 0, 0
        for name in guests.names():
            for inst in guests.instances(name, self.layout):
                x = self._guest(f"{name}/{inst}")
                m = x.instance_meta()
                if m.get("owner") == user and m.get("life") == "kept":
                    count += 1
                    size += disktree.allocated(x.disk)
            for lay in layers.saved_layers(self.layout, name):
                if lay.meta.get("owner") == user:
                    size += disktree.allocated(lay.disk)
        for f, owner in self.exports():
            if owner == user:
                size += disktree.allocated(f)
        return count, size

    # -- disk exports (state/exports/<name>.qcow2, its .part while written, its .json: whose) --
    def exports(self) -> list[tuple[Path, str]]:
        """Every export here, finished or being written, with its owner ("" when unknown)."""
        out = []
        d = self.layout.state / "exports"
        for f in sorted(d.glob("*.qcow2")) + sorted(d.glob("*.qcow2.part")) if d.is_dir() else []:
            try:
                owner = json.loads(f.with_name(f.name.removesuffix(".part")).with_suffix(".json").read_text())["owner"]
            except (OSError, ValueError, KeyError, TypeError):
                owner = ""
            out.append((f, owner))
        return out

    def exporting(self, user: str | None = None) -> list[dict]:
        """Disk export jobs queued or running (a user's, or everyone's)."""
        return [j for j in self.store.active_jobs() if j.get("argv", [])[:2] == ["disk", "export"]
                and (user is None or j.get("user") == user)]

    def prune_exports(self, now: float) -> list[str]:
        """Exports older than [node] exports_s, and what failed ones left: their names."""
        from . import nodesettings as ns
        d = self.layout.state / "exports"
        if not d.is_dir():
            return []
        keep_s = ns.number("node.exports_s")
        writing = {Path(j["argv"][3]).name for j in self.exporting() if len(j.get("argv", [])) > 3}
        gone = []
        for f in d.iterdir():
            base = f.name.removesuffix(".part").removesuffix(".json").removesuffix(".qcow2")
            if f"{base}.qcow2" in writing:
                continue
            try:
                age = now - f.stat().st_mtime
            except OSError:
                continue
            old = (f.suffix == ".qcow2" and keep_s and age > keep_s
                   or f.name.endswith(".qcow2.part")                     # its job ended without it
                   or f.suffix == ".json" and not (d / f"{base}.qcow2").exists() and age > 3600)
            if old:
                with contextlib.suppress(OSError):
                    f.unlink()
                    gone.append(f.name)
                if f.suffix == ".qcow2":
                    with contextlib.suppress(OSError):
                        (d / f"{base}.json").unlink()
                        gone.append(f"{base}.json")
        return gone

    def agent_owns(self, agent: str, key: str) -> bool:
        """Whether this agent made what `key` names (agents.py): its leases, runs and jobs by
        their records here, the rest as it's kept in state/agents.json."""
        kind, _, name = key.partition(":")
        if kind == "lease":
            lease = self.leases.all.get(name) or self.leases.by_ref(name)
            return bool(lease) and (lease.info.get("client") or {}).get("agent") == agent
        if kind == "vm":
            lease = self.leases.by_ref(name)
            if lease:
                return (lease.info.get("client") or {}).get("agent") == agent
        if kind in ("run", "job"):
            rec = self.runs.get(name) if kind == "run" else self.jobs.get(name)
            return bool(rec) and rec.get("agent") == agent
        if kind in ("device", "kept"):
            return agents.owns_device(self.layout, agent, key, [{"info": x.info} for x in self.leases.current()])
        return agents.owns(self.layout, agent, key)

    # ---- what agents did on screens (the UI's Agents page): their pictures and their input ----
    def agent_action(self, ref: str, steps: list[dict]) -> None:
        """An agent's clicks, text and keys on a screen, kept in its session's record."""
        if agent := CLIENT.get().get("agent"):
            self.agent_log.add(agent, {"kind": "input", "ref": ref, "did": agentlog.describe(steps)})

    def agent_frame(self, ref: str, png: bytes) -> None:
        """A picture of a screen an agent looked at, kept in its session's record."""
        if agent := CLIENT.get().get("agent"):
            self.agent_log.add(agent, {"kind": "shot", "ref": ref}, png)

    def agent_made(self, *keys: str) -> None:
        """The request under way made these: its agent's, if an agent's."""
        agents.made(self.layout, CLIENT.get().get("agent") or "", *keys)

    def agent_lease(self, agent: str, target: str, kept: bool) -> float:
        """A lease asked for by an agent: refused, or its time (leases.request)."""
        return agents.check_lease(self.layout, agent, target, kept)

    # ---- settings and limits -----------------------------------------------
    def apply_settings(self, grant: bool = True) -> list[Event]:
        """What the daemon holds of config.toml, from it again (nodesettings: the UI's Limits):
        capacity, macOS slots, lease times, the default VM limit. Queued leases that fit now
        start (the events)."""
        from . import nodesettings as ns
        if not self.fixed_capacity:
            self.capacity_mb = int(ns.number("node.capacity_mb"))
        self.leases.capacity_mb = self.capacity_mb
        self.leases.slots["macos"] = int(ns.number("node.macos_slots"))
        self.leases.per_user = int(ns.number("node.per_user"))
        self.leases.grace_s = int(ns.number("node.grace_s"))
        self.leases_idle_s = int(ns.number("node.idle_s"))
        self.leases_max_s = int(ns.number("node.max_s"))
        return self.leases._grant() if grant else []

    def limits_of(self, user: str, remote: bool) -> dict:
        """A caller's limits here: {vms, kept, kept_gb}, 0 for none. The node's own user has
        none; a paired computer has its own (Lab), else the node's defaults."""
        if not remote:
            return {"vms": 0, "kept": 0, "kept_gb": 0}
        from . import nodesettings as ns
        own = {}
        try:
            own = self.paired.by_name(user)[1].get("limits") or {}
        except PairError:
            pass
        pick = lambda k, key: own[k] if own.get(k) is not None else ns.number(key)   # noqa: E731
        vms = own["vms"] if own.get("vms") is not None else self.leases.per_user      # as applied
        return {"vms": int(vms), "kept": int(pick("kept", "node.kept_per_user")),
                "kept_gb": float(pick("kept_gb", "node.kept_gb"))}

    # -- engines turned off, or kept to this computer's own user ([engines]) --
    def engine_gate(self, eid: str | None, remote: bool) -> None:
        """Refused: the engine is turned off here, or a paired computer asks for one kept to this
        computer's own user."""
        if not eid:
            return
        mode = config.engine_mode(eid)
        label = config.ENGINE_LABELS.get(eid, eid)
        if mode == "off":
            raise Refused(f"{label} is turned off on {self.node_name}" if remote else engines.off_text(eid))
        if mode == "local" and remote:
            raise Refused(f"{label} on {self.node_name} is for its own user only: it isn't shared with other computers")

    def engine_shared(self, eid: str) -> bool:
        return config.engine_mode(eid) == "on"

    def engine_of_name(self, name: str) -> str | None:
        """A machine's engine by its name; docker for a container target; None: neither."""
        if name in guests.names():
            with contextlib.suppress(Exception):
                return engines.of_guest(self._guest(name))
            return "qemu"
        from ..catalog import aliases
        with contextlib.suppress(Exception):
            if aliases.resolve(name, "docker").split(":", 1)[0] in CONTAINER_TARGETS:
                return "docker"
        return None

    def vm_limit(self, c: Caller) -> int:
        """Leased VMs at once for this caller (0: no limit; memory and slots still decide)."""
        return self.limits_of(c.user, c.remote)["vms"]

    def check_caps(self, c: Caller, *, kept: bool = False) -> None:
        """Per-computer caps on a node: kept instances, and disk kept by them and by saved
        layers. The node's own user and computers with control have none; 0 is none."""
        if not c.remote or c.admin:
            return
        lim = self.limits_of(c.user, True)
        count, size = self.owned_bytes(c.user)
        limit_n, limit_gb = lim["kept"], lim["kept_gb"]
        if kept and limit_n and count >= limit_n:
            raise Refused(f"{c.user} keeps {count} instances already (the limit is {limit_n}); discard one")
        if limit_gb and size >= limit_gb * 1024 ** 3:
            raise Refused(f"{c.user} keeps {size / 1024 ** 3:.1f} GiB in instances and saved layers already "
                          f"(the limit is {limit_gb:g} GiB); delete some")

    def check_network(self, g: guests.Guest, network: str, name: str, remote: bool, new: bool = False) -> dict:
        """What a lease's info has for a VM on a network (run/netvm.py), or why it can't be on it.
        new: one that is made when the VM starts."""
        if remote:
            raise Refused(f"{network}: a VM kept here joins the networks of this computer; for one of another computer's, lease a VM here (wjtest lease)")
        try:
            if new:
                netvm.check_new(self.layout, g, network, name)
            else:
                netvm.check(self.layout, g, network, name, CLIENT.get().get("agent") or "", tidy=False)
        except agents.NotAllowed:
            raise
        except ui.Fatal as e:
            raise Refused(str(e)) from None
        return {"network": network, **({"as_name": name} if name else {}), **({"new_network": True} if new else {})}

    def check_part(self, g: guests.Guest, network: str, c: Caller) -> dict:
        """check_network(), of a lease from another computer for a network of its own: on that network's
        part here (run/networks.py: take_copy)."""
        from ..providers.qemu import network_of
        from ..run import networks
        from ..run.env import slug
        if not c.admin or c.device:
            raise Refused(f"a VM of {self.node_name} on a network of another computer is for computers with control of it")
        nid = f"{network}.{slug(c.user)}"
        if not (networks.read_record(self.layout, nid) or {}).get("hub"):
            raise Refused(f"no part of {c.user}'s network {network} is here")
        if why := netvm.refusal(g):
            raise Refused(why)
        if not network_of(g):
            raise Refused(f"{g.name}'s network is off here, and {network} has a way out")
        return {"network": nid}

    def start_on(self, g: guests.Guest, spec: str, life: str, c: Caller, *, display: str = "",
                 mem_mb: int | None = None, forwards: list | None = None, lab: str = "", iso: str = "",
                 extra: dict | None = None) -> Lease:
        """A VM of the caller's own on any layer of the machine: read-only, temporary (a lease
        with the idle and maximum times) or kept (until discarded). With `iso` (an image
        version), that version's installer ISO is attached and boots first."""
        if life not in ("readonly", "temporary", "kept"):
            raise Refused("life: readonly, temporary or kept")
        self.engine_gate(engines.of_guest(g), c.remote)
        lay = layers.resolve(self.layout, g, spec)
        if not lay:
            raise Refused(f"{g.name} has no layer {spec}")
        if g.instance.exists() or self.leases.by_ref(g.ref):
            raise Refused(f"{g.ref} exists already; pick another name")
        self.check_caps(c, kept=life == "kept")
        if display not in ("", "window", "headless"):
            raise Refused("display: window or headless")
        if c.remote:
            display = "headless"
        if (forwards or lab) and c.remote:
            raise Refused("port forwards and the lab network are for this machine's own user")
        fw = []
        for f in forwards or []:
            try:
                h, gp = int(f[0]), int(f[1])
            except (TypeError, ValueError, IndexError):
                raise Refused("forwards: [[host port, guest port], ...]") from None
            if not (1024 <= h < 65536 and 0 < gp < 65536):
                raise Refused(f"forward {h}:{gp}: host ports 1024-65535")
            with socket.socket() as s:
                try:
                    s.bind(("127.0.0.1", h))
                except OSError:
                    raise Refused(f"host port {h} is in use") from None
            fw.append([h, gp])
        from ..providers.qemu import LAB_NET
        if lab and not re.fullmatch(re.escape(LAB_NET) + r"\.(\d{1,3})", lab):
            raise Refused(f"lab: an address {LAB_NET}.<n>")
        iso_path = None
        if iso:
            iso_path = disktree.iso_of(g, iso, self.layout.downloads)
            if not iso_path:
                raise Refused(f"{g.name}'s version {iso} has no installer ISO in downloads")
        mem = mem_mb or self._mem(g)
        info = {"autostart": True, "layer": lay.spec, "life": life, "owner": c.user,
                "vm_display": display or "headless", "display": "gtk" if display == "window" else ""}
        if mem_mb:
            info["memory_mb"] = mem
        if fw:
            info["forwards"] = ",".join(f"{h}:{gp}" for h, gp in fw)
        if lab:
            info["lab"] = lab
        if iso_path:
            info["iso"] = str(iso_path)
        if c.remote:
            info["remote"] = True
        info.update(extra or {})
        lease, ev = self.leases.request(f"qemu:{g.name}", c.user, instance=g.instance_name, kept=life == "kept",
                                        mem_mb=mem, idle_s=self.leases_idle_s, max_s=self.leases_max_s, info=info,
                                        limit=self.vm_limit(c))
        self._lease_events(ev)
        return lease

    def owner_of(self, g: guests.Guest, lease: Lease | None) -> str:
        return (lease.user if lease else "") or g.instance_meta().get("owner", "")

    def save_saved(self, g: guests.Guest, lease: Lease | None, name: str, note: str, c: Caller, *,
                   checkpoint: bool = False, cont: bool = False) -> dict:
        """A saved layer from an instance: stopped and saved (and with cont, started again on
        it), or a checkpoint of a running one, which carries on."""
        m = g.instance_meta()
        if m.get("life") == "readonly":
            raise Refused(f"{g.ref} is read-only: it keeps nothing to save")
        self.agent_made(f"layer:{g.name}/{name}")
        if checkpoint and not self._running(g):
            raise Refused(f"{g.ref} is not running; save it as a layer instead")
        if not checkpoint and not g.disk.exists():
            raise Refused(f"{g.ref} has no disk yet (it was never started, or was reset)")
        name = self.layer_name(g, name, c)
        self.check_caps(c)
        self.looks.close_under(g.instance)
        meta = {"kind": "saved", "owner": c.user, "note": str(note or "")[:500]}
        argv = ["vm", "checkpoint" if checkpoint else "save-layer", g.ref, name, json.dumps(meta, separators=(",", ":"))]
        restart = {"life": g.life,
                   "owner": m.get("owner") or c.user,
                   "display": m.get("display", "")}
        if lease and not checkpoint:
            lease.info["saving"] = name

        def after(job: dict, lid=lease.id if lease else None, ref=g.ref) -> None:
            x = self.leases.all.get(lid) if lid else None
            if x is not None:
                x.info.pop("saving", None)
                self.store.save_lease(x)
            if job["state"] != "done" or checkpoint:
                if x is not None and job["state"] == "done":
                    self.leases.touch(x)
                return
            self._storage = None
            if cont:
                self._restart_on(ref, name, restart, x, c)
            elif x is not None:
                x.info["no_stop"] = True
                self._lease_events(self.leases.release(x, f"saved as layer {name}"))
        job = self.jobs.submit(argv, cwd=str(self.layout.root), env=self._env(),
                               title=f"{'checkpoint' if checkpoint else 'save'} {g.ref} as {name}", user=c.user,
                               locks=[self._key(g)], refs=[g.ref, g.name], after=after)
        return {**job, "layer": name}

    def _restart_on(self, ref: str, spec: str, restart: dict, lease: Lease | None, c: Caller) -> None:
        """After save-and-continue: the same instance again, on the layer it just became."""
        g = self._guest(ref)
        if lease is not None and lease.state == ACTIVE:
            lease.info.update(layer=spec, life=restart["life"], owner=restart["owner"],
                              vm_display=restart["display"] or lease.info.get("vm_display", ""))
            self._start_instance(lease)
            return
        with contextlib.suppress(Refused, LeaseError):
            self.start_on(g, spec, restart["life"], c, display=restart["display"])

    def set_kept(self, g: guests.Guest, kept: bool) -> dict:
        """Keep a VM until discarded, or make it temporary (a lease's idle and maximum times;
        discarded when it ends)."""
        lease = self.leases.by_ref(g.ref)
        m = g.instance_meta()
        if not lease and not kept:
            raise Refused(f"{g.ref} is not running: start it, or discard it")
        if m.get("life") == "readonly" and kept:
            raise Refused(f"{g.ref} is read-only: it keeps nothing")
        if lease:
            lease.kept = kept
            lease.idle_s = None if kept else self.leases_idle_s
            lease.max_s = None if kept else self.leases_max_s
            lease.info["life"] = "kept" if kept else "temporary"
            if not kept:
                lease.last_active = time.time()
            self.store.save_lease(lease)
            self._emit("lease", {"event": "kept" if kept else "temporary", "lease": lease.to_dict(time.time())})
        if g.instance.is_dir():
            m["life"] = "kept" if kept else "temporary"
            (g.instance / "instance.json").write_text(json.dumps(m, indent=2) + "\n")
        self._emit("instance", {"event": "kept" if kept else "temporary", "ref": g.ref})
        return {"ref": g.ref, "kept": kept, "idle_s": 0 if kept else self.leases_idle_s}

    # ---- looking inside disks (diskinfo: libguestfs, qemu-img) --------------------------------
    def disk_node(self, g: guests.Guest, disk_id: str = "", ref: str = "") -> dict:
        """A disk of the machine's tree, by its id (the UI) or by name (the CLI): a layer spec
        (base, setup, base@<version>, a project or saved layer's key) or vm:<name>."""
        tree = disktree.tree(g, self.layout)
        if disk_id:
            node = next((n for n in tree if n["id"] == disk_id), None)
        elif ref.startswith("vm:"):
            node = next((n for n in tree if n["kind"] == "instance" and n["instance"] == ref[3:]), None)
        else:
            lay = layers.resolve(self.layout, g, ref) if ref else None
            key = disktree._key(lay.disk) if lay else None
            node = next((n for n in tree if n["id"] == key), None)
        if node is None or not node.get("path"):
            raise web.HTTPNotFound(text=f"{g.name} has no disk {disk_id or ref}")
        return node

    def disk_readable(self, g: guests.Guest, node: dict, c: Caller) -> Path:
        """The file to read, if it may be read now: a VM's disk only while it is stopped (QEMU
        holds it), and on a node only by the VM's owner or an admin. Layers (base, setup,
        project, saved) are everyone's on the node to read, as to start VMs on: whoever can
        start one can read all of it anyway. A saved layer's owner alone changes or deletes
        it."""
        if node["kind"] == "instance":
            vm = self._guest(f"{g.name}/{node['instance']}")
            if c.remote and not c.admin and c.user != self.owner_of(vm, self.leases.by_ref(vm.ref)):
                raise web.HTTPForbidden(text=f"{vm.ref} is owned by {self.owner_of(vm, None) or 'another user'}")
            if self._running(vm):
                raise Refused(f"{vm.ref} is running: stop it, or checkpoint it and look at the checkpoint")
        return Path(node["path"])

    def clear_users(self, g: guests.Guest, used: list[str], what: str, events: list) -> None:
        """Deletes what stands on a disk (layers.users' "instance X" / "layer K"), for a Delete
        that takes it along: its VMs, stopped and neither leased nor held, then its project
        layers. A saved layer refuses (it can't be made again), as does a VM that can't go;
        then nothing is deleted. Off the event loop; events to send afterwards go in `events`."""
        from ..providers import qemu
        insts = [w.removeprefix("instance ") for w in used if w.startswith("instance ")]
        lays = [x for x in (layers.layer_at(self.layout, g.name, w.removeprefix("layer ")) for w in used
                            if w.startswith("layer ")) if x]
        saved = [x.key for x in lays if x.kind == "saved"]
        if saved:
            raise Refused(f"{what} has saved layers on it ({', '.join(saved)}): delete them first, they can't be made again")
        busy = [x.key for x in lays if f"layer:{g.name}/{x.key}" in self.holds]
        if busy:
            raise Busy(f"{', '.join(busy)} on {what} is being built")
        vms = [self._guest(f"{g.name}/{i}") for i in insts]
        for vg in vms:
            if self.leases.by_ref(vg.ref) or self.holds.get(self._key(vg)):
                raise Busy(f"{vg.ref} is leased or held: release it first")
            if qemu.VM(vg, self.layout).running():
                raise Refused(f"{vg.ref} is running: stop it first")
        for vg in vms:                          # the VMs first: they may stand on the layers
            self.looks.close_under(vg.instance)
            qemu.VM(vg, self.layout).discard()
            events.append(("instance", {"event": "deleted", "ref": vg.ref}))
        for x in lays:
            self.looks.close_under(x.dir)
            shutil.rmtree(x.dir)
            events.append(("layer", {"event": "deleted", "machine": g.name, "key": x.key}))

    def disk_job(self, argv: list[str], title: str, c: Caller, refs: list[str]) -> dict:
        return self.jobs.submit(argv, cwd=str(self.layout.root), env=self._env(), title=title, user=c.user,
                                refs=refs)

    def layer_ident(self, lay: layers.Layer | None) -> dict | None:
        """A layer as the disk dialog names it: {kind, name} (base and setup by version)."""
        if lay is None:
            return None
        return {"kind": lay.kind, "name": lay.image if lay.kind in ("base", "setup") else lay.key}

    def disk_settings(self, g: guests.Guest, node: dict) -> dict:
        """A disk's Settings tab: its own settings (a frozen disk's: base, setup, project,
        saved), and what each would be without them (from the disks under it, else the
        machine). A VM's disk: what it runs with, and where that comes from."""
        from ..providers import qemu
        machine = {"network": qemu.machine_network(g)}
        if node["kind"] == "instance":
            vm = self._guest(f"{g.name}/{node['instance']}")
            start = layers.start_layer(self.layout, vm)
            v, frm = layers.inherited(self.layout, vm, start, "network")
            return {"editable": False, "in_force": {"network": machine["network"] if v is None else bool(v)},
                    "from": {"network": self.layer_ident(frm)}}
        lay = layers.resolve(self.layout, g, node["spec"]) if node.get("spec") else None
        if lay is None:
            return {"editable": False}
        under = layers.parent_of(self.layout, g, lay)
        v, frm = layers.inherited(self.layout, g, under, "network")
        return {"editable": True, "own": layers.settings_of(g, lay), "spec": lay.spec, "renamable": lay.kind == "saved",
                "inherited": {"network": machine["network"] if v is None else bool(v)},
                "from": {"network": self.layer_ident(frm)}}

    def disk_detail(self, g: guests.Guest, disk_id: str) -> dict:
        """One disk of the tree in detail: qemu-img's view, its record, and the end of its log."""
        node = next((n for n in disktree.tree(g, self.layout) if n["id"] == disk_id), None)
        if node is None:
            raise web.HTTPNotFound(text="no such disk")
        out: dict = {"node": node, "settings": self.disk_settings(g, node)}
        path = Path(node["path"]) if node.get("path") else None
        if path:
            from ..util import qemu_img
            qi = qemu_img()
            if qi:
                r = subprocess.run([qi, "info", "-U", "--output=json", str(path)], capture_output=True, text=True,
                                   timeout=30)
                with contextlib.suppress(ValueError):
                    x = json.loads(r.stdout)
                    out["virtual_bytes"] = x.get("virtual-size")
                    out["format"] = x.get("format")
                    out["backing"] = x.get("backing-filename")
            d = path.parent
            for rec in ("layer.json", "image.json", "instance.json"):
                with contextlib.suppress(OSError, ValueError):
                    out["record"] = json.loads((d / rec).read_text())
                    break
            if node.get("kind") == "base" and (d / "base-packages.txt").is_file():
                # What it installed, and what changed since the previous base built (an image
                # version made by `vm setup` shares its base: the same list, passed over).
                from ..catalog import blueprints
                now = (d / "base-packages.txt").read_text()
                before, before_v = None, ""
                vs = [v for v in layers.versions(g.images_dir) if v.name < d.name and (v / "base-packages.txt").is_file()]
                for v in reversed(vs):
                    text = (v / "base-packages.txt").read_text()
                    if text != now:
                        before, before_v = text, v.name
                        break
                out["packages"] = {**blueprints.package_diff(now, before), "previous": before_v}
            elif got := (out.get("record") or {}).get("installed"):
                # What MSYS2 and Microsoft's installer put in a Windows tools layer, and what changed since the one before.
                from ..catalog import blueprints
                prev = out["record"].get("installed_before") or {}
                out["packages"] = {**blueprints.package_diff("\n".join(got), "\n".join(prev["list"]) if prev else None),
                                   "previous": prev.get("built", "")}
            for log in ("console.log", "provision-console.log"):
                f = d / log
                if f.is_file():
                    out["log"] = str(f)
                    with open(f, "rb") as fh:
                        fh.seek(max(0, f.stat().st_size - 16000))
                        out["log_tail"] = fh.read().decode(errors="replace")
                    break
        return out

    def machine_detail(self, name: str) -> dict:
        """What a remote CLI needs to know about a machine here: its settings and the layer a
        project layer would build on (prepare.py computes the key from that)."""
        g = self._guest(name)
        image = g.image()
        base = None
        if image:
            top = layers.top_of(image)
            base = {"image": image.name, "ident": top.ident, "kind": top.kind, "flat": layers.is_flat(image),
                    "includes_prepare": g.image_meta(image).get("includes_prepare", [])}
        return {"name": g.name, "settings": dict(g.conf), "built": g.usable(), "base": base,
                "mem_mb": self._mem(g)}

    # ---- views -----------------------------------------------------------------------------
    def instance_info(self, g: guests.Guest) -> dict:
        running = self._running(g)
        lease = self.leases.by_ref(g.ref)
        port = None
        if running:
            with contextlib.suppress(Exception):
                port = g.port()
        hold = self.holds.get(self._key(g))
        m = g.instance_meta()                      # read once: one version of the file throughout
        uptime = None
        if running:
            with contextlib.suppress(OSError):
                uptime = int(time.time() - (g.up_file if g.physical else g.pid_file).stat().st_mtime)
        return {"ref": g.ref, "guest": g.name, "instance": g.instance_name, "os": g.os, "running": running, "port": port,
                # The key its image trusts when not this computer's own (one copied here).
                "guest_key": g.image_meta().get("guest_key", ""),
                "layer": m.get("layer"), "on": m.get("on"),
                "life": g.life_in(m), "last_stop": m.get("last_stop"),
                "owner": m.get("owner"), "disk": g.disk.exists(),
                # It boots an ISO (started with one, or its machine is a live CD): what's done in
                # a live system is in its memory, not on its disk.
                "boots_iso": bool(m.get("iso") or g.image_meta().get("cdrom")),
                # Suspended: its memory saved (vm suspend), resumed by its next start.
                **self._suspend_info(g, running),
                "forwards": m.get("forwards") or [], "lab": m.get("lab"), "joined": netvm.place(self.layout, g.ref) if m.get("network") else None,
                "progress": self.progress.get(g.ref),
                "vnc": running and g.vnc.exists(), "uptime_s": uptime,
                "netwatch": netwatch_ok(g), "ports": not g.physical,
                "lease": lease.to_dict(time.time()) if lease else None, "hold": asdict(hold) if hold else None}

    def machine_hw(self, g: guests.Guest) -> dict:
        """A machine's hardware for its Hardware… dialog: the parts it gets now, each preset's
        parts, the firmware it has without its own setting, its extra QEMU arguments. A macOS
        machine (vz: true) has none of those: its network access and sound card only."""
        from ..providers import qemu
        from ..catalog import appearance
        from ..catalog.aliases import of as aliases_of
        theme, bg = appearance.of(g)
        common = {"theme": theme, "background": bg or appearance.PICTURE,     # the colour its VMs get, or picture
                  "aliases": aliases_of(g.name), "os": g.os, "windows": g.windows,
                  "console": g["GUEST_DESKTOP_NAME"] == "console",
                  "network": qemu.machine_network(g), "network_supported": True}
        if g.os == "macos" and not g.physical:
            # Virtualization.framework's (providers/vz.py): none of QEMU's parts, but a sound card
            # or not (`sound`: virtio sound, played through this Mac's output).
            return {**common, "vz": True, "sound": bool(g["GUEST_SOUND"]), "sound_supported": True, "custom": False}
        try:
            parts = qemu.hardware_parts(g)
        except ui.Fatal as e:
            return {"error": str(e)}
        own = machines.own_settings(g.name)
        fw_default = parts["firmware"]
        if "firmware" in own:
            without = guests.Guest(g.name, {**g.conf, "GUEST_FIRMWARE": ""}, g.layout)
            entry = machines.definitions().get(g.name, ({}, None))[0].get("from")
            cat = machines.catalog().get(entry or "", {})
            fw_default = cat.get("firmware") or qemu.firmware_of(without)
        # Network access: QEMU's restrict=on.
        return {**common, **parts, "firmware_default": fw_default, "sound_supported": False,
                "presets": {p: qemu.preset_parts(p, g.windows) for p in qemu.HARDWARE},
                "custom": any(k in own for k in ("disk_bus", "nic", "video", "qemu_args"))}

    def _suspend_info(self, g: guests.Guest, running: bool) -> dict:
        """{suspended: when it was saved (or None), suspend_refusal: why a running VM can't be
        suspended ("" when it can)}."""
        from ..providers.qemu import VM
        if g.windows:
            return {"suspended": None, "suspend_refusal": "Windows VMs can't be suspended yet" if running else ""}
        vm = VM(g, self.layout)
        saved = None if running else vm.saved_state()
        return {"suspended": (saved or {}).get("saved") or (True if saved is not None else None),
                "suspend_refusal": vm.suspend_refusal() if running else ""}

    def last_active(self, name: str, insts: list[dict], jobs: list[dict], leases: list[Lease]) -> float | None:
        """When the machine was last used (the UI orders and folds the machines by it): now if
        an instance runs or is held, else the latest of its jobs, leases and instance disk
        writes (a VM the CLI ran without the daemon, too)."""
        if any(i["running"] or i["hold"] or i["progress"] for i in insts):
            return time.time()
        times = [j.get("ended") or j.get("started") or j["created"] for j in jobs
                 if any(r == name or r.startswith(name + "/") for r in j.get("refs", []))]
        times += [max(x.last_active, x.released or 0) for x in leases if x.target == f"qemu:{name}"]
        for i in insts:
            with contextlib.suppress(OSError):
                times.append(self._guest(i["ref"]).disk.stat().st_mtime)
        return max((t for t in times if t), default=None)

    def building_envs(self, rows: list[dict], cmd: str) -> list[dict]:
        """Environments' rows (envs.env_rows, vmenvs.env_rows), each with the job building it, if any."""
        jobs = [j for j in self.store.active_jobs() if j["state"] in ("queued", "running") and (j.get("argv") or [])[:2] == [cmd, "tools"]]
        for r in rows:
            r["building"] = next((j["id"] for j in jobs if j["argv"][2:3] in ([f"{r['env']}@{r['target']}"], [r["alias"] or "-"])
                                  or (r["key"] and j["argv"][2:4] == ["--update", r["key"]])), "")
        return rows

    @staticmethod
    def _layer_busy(key: str, env_rows: list[dict]) -> str:
        """What a layer being built makes its machine busy with ("": a job's title says it)."""
        from ..catalog import vmenvs
        mine = [r for r in env_rows if r["want"] == key]
        if any(r["building"] for r in mine):
            return ""
        return "building " + (", ".join(r["env"] for r in mine) or ("an unnamed environment" if vmenvs.is_tools_key(key) else key))

    def targets(self) -> dict:
        from ..catalog import vmenvs
        vms = []
        jobs = self.store.jobs(500)              # for when each was last used
        active = self.store.active_jobs()        # what runs now: every one, not just the newest
        leases = self.store.leases(include_released=True, limit=500)
        from ..catalog import targets as tg
        same = {}
        with contextlib.suppress(Exception):
            same = {n: tg.same_as(n) for n in machines.names()}
        defs = machines.definitions()
        for name in guests.names():
            g = self._guest(name)
            if g.physical:
                vms.append(self.physical_info(g, jobs, leases, active))
                continue
            image = g.image()
            versions = []
            if g.images_dir.is_dir():
                for v in layers.versions(g.images_dir):
                    meta = g.image_meta(v)
                    base = v / "base.qcow2"
                    setup = layers.setup_of(v)
                    versions.append({"version": v.name, "current": image is not None and v == image,
                                     "created": meta.get("created"), "expires": meta.get("expires"),
                                     "bytes": base.stat().st_blocks * 512 if base.exists() else 0,
                                     "setup_bytes": setup.disk.stat().st_blocks * 512 if setup else 0,
                                     "layout": "layered" if setup else "flat",
                                     "failed": (v / "base.failed.qcow2").exists() or (v / "setup.failed").exists()
                                     or not base.exists(),
                                     "incomplete": base.exists() and not (v / "image.json").exists()})
            insts = [self.instance_info(self._guest(f"{name}/{i}")) for i in guests.instances(name, self.layout)]
            pls = [self.layer_info(x, image, g) for x in layers.all_layers(self.layout, name)]
            disks = disktree.tree(g, self.layout)
            env_rows = self.building_envs(vmenvs.env_rows(name, self.layout), "vm")
            vms.append({"guest": name, "env_rows": env_rows, "desc": g.desc, "os": g.os, "image": image.name if image else None,
                        "arch": g.arch, "emulated": hostos.accel(g.arch) == "tcg",
                        "catalog": g["GUEST_CATALOG"], "desktop": g["GUEST_DESKTOP_NAME"],
                        "built_from": built_from(image),
                        "has_disks": bool(disk_dirs(g, self.layout)),
                        "installing": (self.layout.state / f"install-{name}" / "vnc.sock").exists()
                        and any(j["state"] == "running" and name in j.get("refs", []) for j in active),
                        "install": g["GUEST_INSTALL"] or "cloud-image",
                        "plain": bool(image and g.image_meta(image).get("plain")),
                        "live": bool(image and g.image_meta(image).get("cdrom")),
                        "hardware": g["GUEST_HARDWARE"] or "modern", "hw": self.machine_hw(g),
                        "user_defined": (machines.user_dir() / f"{name}.toml").exists(), "layers": pls, "disks": disks,
                        "same_as": same.get(name, []),
                        "disk_bytes": sum(n["bytes"] for n in disks if n["kind"] != "source"),
                        "expires": g.expires(), "mem_mb": self._mem(g), "versions": versions, "instances": insts,
                        "netwatch": netwatch_ok(g), "joins": not netvm.refusal(g),
                        # Added by Start for a pick it had to make (machines.MADE_BY).
                        "made_by": (defs.get(name) or ({},))[0].get("made_by", ""),
                        # The versions Make current can switch to (built to the end).
                        "usable_versions": [v.name for v in g.usable_versions()],
                        "queued": [x.to_dict() for x in self.leases.queued() if x.target == f"qemu:{name}"],
                        "busy": [j["title"] for j in active if name in j.get("refs", [])]
                        + [b for k in self.holds if k.startswith(f"layer:{name}/")
                           if (b := self._layer_busy(k.split("/", 1)[1], env_rows))],
                        # Layers being built under a hold (a CLI's prepare, wjtest test): shown in
                        # the tree with their progress (the hold's, ref <machine>/<key>).
                        "layer_builds": [{"key": h.ref.split("/", 1)[1], "label": h.label, "user": h.user, "since": h.since,
                                          "tools": vmenvs.is_tools_key(h.ref.split("/", 1)[1]),
                                          "on": self.building_on.get(h.ref, ""),
                                          "progress": self.progress.get(h.ref)}
                                         for k, h in self.holds.items() if k.startswith(f"layer:{name}/")],
                        # Its image builds under way (create, update: a new base; setup: a new setup
                        # layer on the base there is), for a row in its tree while they run.
                        "building": [{"id": j["id"], "action": j["argv"][1], "state": j["state"], "started": j.get("started"),
                                      "note": j.get("note", "")}
                                     for j in active if j.get("argv", [])[:1] == ["vm"]
                                     and j["argv"][1:2] in (["create"], ["update"], ["setup"]) and j["argv"][2:3] == [name]],
                        "last_active": self.last_active(name, insts, jobs, leases),
                        **self.outdated(g, image)})
        return {"vms": vms, **self.memory(),
                # Disk folders of no machine defined here (a definition deleted by hand).
                "leftovers": machines.leftover_disks(self.layout)}

    def placement(self, names: list[str] | None, user: str, remote: bool = False) -> dict:
        """Where a test could start (the CLI's `wjtest locations` and `wjtest where` ask every
        computer this): this one's capacity, and for each machine (or the ones named) whether
        it is built, what it is (blueprint, desktop, arch), whether it runs natively here, and
        whether a lease of it could start now for `user`, with the reason when not."""
        free = self.capacity_mb - self.leases.used_mb()
        held = sum(1 for x in self.leases.active() if x.user == user and not x.kept and x.target.startswith("qemu:"))
        most = self.limits_of(user, remote)["vms"]
        slots = {k: {"limit": v, "used": sum(1 for x in self.leases.active() if x.slot == k)} for k, v in self.leases.slots.items()}
        out = []
        for name in (names or guests.names()):
            if name not in guests.names():
                out.append({"name": name, "defined": False})
                continue
            g = self._guest(name)
            image = g.image()
            native = hostos.accel(g.arch) != "tcg" or g.physical
            mem = self._mem(g)
            slot = "macos" if g.macos else ""
            queued = sum(1 for x in self.leases.queued() if x.target == f"qemu:{name}")
            why = ""
            mode = config.engine_mode(engines.of_guest(g))
            if mode == "off" or (remote and mode == "local"):
                why = f"{config.ENGINE_LABELS[engines.of_guest(g)]} is " + ("turned off here" if mode == "off"
                                                                          else "for this node's own user only")
            elif g.physical:
                holder = self.leases.holder(f"qemu:{name}/default")
                if remote and user not in g.shared_with:
                    why = "a physical machine, this node's own users only (not shared with remote users)"
                elif queued:
                    why = f"{queued} queued"
                elif holder:
                    why = f"held by {holder.user}"
            elif not image:
                why = "not built"
            elif g.macos and not hostos.MACOS:
                why = "macOS runs on a Mac only"
            elif queued:
                why = f"{queued} queued"
            elif most and held >= most:
                why = f"lease limit reached ({held} of {most})"
            elif mem > free:
                why = f"memory: {mem} MiB needed, {max(free, 0)} MiB free"
            elif slot and not self.leases.slot_free(slot):
                why = f"no free {slot} slot ({slots[slot]['used']} of {slots[slot]['limit']} in use)"
            out.append({"name": name, "defined": True, "built": g.usable(), "image": image.name if image else None,
                        "physical": g.physical,
                        "os": g.os, "arch": g.arch, "native": native, "blueprint": g["GUEST_CATALOG"],
                        "desktop": g["GUEST_DESKTOP_NAME"], "desc": g.desc, "mem_mb": mem, "slot": slot,
                        "queued": queued, "can_start": not why, "reason": why})
        return {"node": self.node_name, "version": __version__, "host_arch": hostos.host_arch(),
                "arches": hostos.native_arches(), "capacity_mb": self.capacity_mb, "free_mb": max(free, 0),
                "wsl": hostos.wsl(),
                "per_user": most, "held": held, "machines": out,
                # macOS VMs' slots only where there are any (a Mac): not an ARM Linux node's (a Pi).
                "slots": {k: v for k, v in slots.items() if k != "macos" or hostos.MACOS}}

    def physical_info(self, g: guests.Guest, jobs: list[dict], leases: list[Lease], active: list[dict] | None = None) -> dict:
        """A physical machine on the Hardware page: what it is and who holds it; no images,
        layers or disks (the keys the UI reads for a VM, empty)."""
        insts = [self.instance_info(self._guest(f"{g.name}/{i}")) for i in guests.instances(g.name, self.layout)]
        return {"guest": g.name, "desc": g.desc, "os": g.os, "image": None, "arch": g.arch, "emulated": False,
                "catalog": "", "desktop": "", "built_from": {}, "has_disks": False, "installing": False,
                "install": "physical", "plain": False, "live": False, "hardware": "", "hw": {},
                "user_defined": True, "layers": [], "disks": [], "disk_bytes": 0, "expires": None, "mem_mb": 0,
                "versions": [], "instances": insts, "usable_versions": [],
                "physical": {"address": g.ssh_host, "user": g.ssh_user, "port": g.port(),
                             # This computer itself (SSH to its own loopback): its card has the host's runs too.
                             "this": g.ssh_host in ("127.0.0.1", "::1", "localhost")},
                "queued": [x.to_dict() for x in self.leases.queued() if x.target == f"qemu:{g.name}"],
                "busy": [j["title"] for j in (self.store.active_jobs() if active is None else active)
                         if g.name in j.get("refs", [])],
                "layer_builds": [], "building": [], "last_active": self.last_active(g.name, insts, jobs, leases),
                "setup_outdated": False, "base_outdated": False}

    def outdated(self, g: guests.Guest, image: Path | None) -> dict:
        """Whether the current image's layers were built from older recipes than wjtest's now:
        setup_outdated (Update setup: a new version on the same base, minutes) and
        base_outdated (Rebuild base: a fresh install)."""
        if image is None:
            return {"setup_outdated": False, "base_outdated": False}
        from ..providers import qemu
        vm = qemu.VM(g, self.layout)
        setup = layers.setup_of(image)
        try:
            base_hash = vm.base_hash()
            setup_hash = vm.setup_hash()
        except OSError:
            return {"setup_outdated": False, "base_outdated": False}
        recorded = g.image_meta(image).get("base_hash")
        layered = setup is not None
        return {"setup_outdated": bool(setup and setup.meta.get("hash") != setup_hash),
                "base_outdated": layered and recorded != base_hash}

    def vm_layer_changed(self, x: layers.Layer) -> list[dict]:
        """envs.changed_since for a machine's environment layer: each environment (this computer's)
        that asks for something else now, whether that's built beside it, and the job building it."""
        from ..containers import envs
        m, machine = x.meta, x.dir.parent.name
        # below: a stack's level is compared with the level as high as it.
        out = envs.changed_since({"request": m["tools"], "below": m.get("below") or [],
                                  "envs": [e for e in m.get("envs") or [] if e not in (m.get("env_projects") or {})]},
                                 others=[(o.meta.get("envs") or [], o.meta.get("tools") or {})
                                         for o in layers.all_layers(self.layout, machine) if o.key != x.key and o.meta.get("tools")])
        if out:
            jobs = [j for j in self.store.active_jobs() if j["state"] in ("queued", "running") and (j.get("argv") or [])[:2] == ["vm", "tools"]]
            for ch in out:
                ch["building"] = next((j["id"] for j in jobs if j["argv"][2:3] == [f"{ch['name']}@vm:{machine}"]), "")
        return out

    def layer_info(self, x: layers.Layer, image: Path | None, g: guests.Guest | None = None) -> dict:
        m = x.meta
        key = f"layer:{x.dir.parent.name}/{x.key}"
        from ..catalog import vmenvs
        return {"key": x.key, "kind": x.kind, "tools": m.get("tools"), "aliases": vmenvs.aliases_of(x.dir.parent.name, x.key),
                "envs": m.get("envs") or [],
                # Where each environment it was built for is defined: {env: project} (else config.toml's).
                "env_projects": m.get("env_projects") or {},
                # An environment's layer: out of date by its own record ({outdated, why, now, replaced}).
                **(vmenvs.tools_state(self.layout, g, x) if g and m.get("tools") else {}),
                # The environments (this computer's) it was built for that ask for something else now.
                "changed": self.vm_layer_changed(x) if m.get("tools") else [],
                "project": m.get("project"), "image": x.image, "built": m.get("built"),
                "owner": m.get("owner"), "note": m.get("note"), "expires": m.get("expires"),
                "consistency": m.get("consistency"), "saved_from": m.get("saved_from"),
                "bytes": x.disk.stat().st_blocks * 512 if x.disk.exists() else 0,
                "stale": not image or x.image != image.name,
                "building": key in self.holds}

    def counts(self, remote: bool) -> dict:
        """What runs now on each of the UI's main pages, for the counts on their tabs: VMs
        running, wjtest's containers running (not the browser's own; a group's are one), and deploys, checks and
        runs under way on real computers (none for a remote caller, which sees no runs); and the
        image builds under way on the VMs and Docker pages (<page>_building). items: what each
        page lists (its machines, its images), running or not."""
        from ..providers.container import image_name
        from ..run import grouppart
        from ..util import engine
        feats = config.features()
        vms, phys = 0, set()
        items = {"qemu": 0, "applevirt": 0, "docker": 0, "physical": 0}
        for name in guests.names():
            try:
                g = self._guest(name)
            except Exception:                  # a broken definition: the VMs page says so
                continue
            if g.physical:
                phys.add(name)
                items["physical"] += 1
                continue
            items["applevirt" if g.macos else "qemu"] += 1
            if "vms" in feats:
                vms += sum(1 for i in guests.instances(name, self.layout) if self._running(self._guest(f"{name}/{i}")))
        containers = 0
        e = engine() if "containers" in feats else None
        if e:
            with contextlib.suppress(OSError, subprocess.SubprocessError):
                out = subprocess.run([e, "ps", "--format", "{{.Names}}"], capture_output=True, text=True, timeout=10).stdout
                containers = grouppart.entries(n for n in out.split() if n.startswith("wjtest-") and not n.startswith("wjtest-browse-")
                                               and not netwatch.is_capture_helper(n) and not grouppart.is_switch(n))
                have = set(subprocess.run([e, "images", "--format", "{{.Repository}}:{{.Tag}}"], capture_output=True, text=True,
                                          timeout=10).stdout.split())
                # As the Docker page's cards: the targets built, and the user's own, built or not.
                items["docker"] = sum(1 for t in CONTAINER_TARGETS
                                      if f"{image_name(t)}:latest" in have or target_blueprint(t).get("custom"))
        hardware = 0
        if not remote:
            for r in self.runs.list(300):
                tg = r.get("target") or {}
                tg = {"name": tg} if isinstance(tg, str) else tg
                if r.get("state") in RUN_ACTIVE and (
                        tg.get("kind") in ("physical", "host") or tg.get("name") in phys or tg.get("ref") in phys):
                    hardware += 1
        with contextlib.suppress(Exception):              # its Android devices: Physical's too
            from ..mobile import android
            hardware += len(android.host_devices(self.layout))
        # Image builds under way, which run a VM or container of their own: a machine's create,
        # update or setup, its environments' layers (tools) and its project layers (held while
        # built); a container target's build, setup, update or environment. Counted apart, so the
        # tab can say which.
        vm_builds = container_builds = 0
        for j in self.store.active_jobs():
            argv = j.get("argv") or []
            if argv[:1] == ["vm"] and argv[1:2] in (["create"], ["update"], ["setup"], ["tools"]):
                vm_builds += 1
            elif argv[:1] == ["container"] and argv[1:2] in (["build"], ["setup"], ["update"], ["tools"]):
                container_builds += 1
        vm_builds += sum(1 for k in self.holds if k.startswith("layer:"))
        return {"vms": vms, "containers": containers, "hardware": hardware, "items": items,
                "vms_building": vm_builds if "vms" in feats else 0,
                "containers_building": container_builds if "containers" in feats else 0}

    def containers(self) -> dict:
        from ..run import grouppart
        from ..util import engine
        # Listed with Docker turned off too (the page shows what's there; nothing starts on it:
        # engine_gate refuses that).
        e = engine(any_mode=True)
        images, running, others, run_images = [], [], [], []
        bases: dict[str, dict] = {}
        if e:
            # A listing that fails (the engine busy with a build, Colima's VM slow to answer)
            # would show every image gone, and a building target as not built yet, until the
            # next one: the last good listing stands in for it.
            r = listing([e, "images", "--format", "{{json .}}"])
            if r.returncode == 0:
                self._images_out = r.stdout
            out = r.stdout if r.returncode == 0 else getattr(self, "_images_out", "")
            for line in out.splitlines():
                with contextlib.suppress(ValueError):
                    x = json.loads(line)
                    if x.get("Repository", "").startswith("wjtest-") and x.get("Tag") in ("latest", None, ""):
                        images.append({"target": x["Repository"].removeprefix("wjtest-"), "id": x.get("ID"),
                                       "size": x.get("Size"), "created": x.get("CreatedSince") or x.get("CreatedAt")})
                    elif x.get("Repository") == "wjtest-run":
                        # Run images on other images (image:<ref>): no target's.
                        run_images.append({"tag": x.get("Tag"), "id": x.get("ID"), "size": x.get("Size"),
                                           "created": x.get("CreatedSince") or x.get("CreatedAt")})
                    elif x.get("Repository", "").startswith("wjtest-") and x.get("Tag") == "base":
                        bases[x["Repository"].removeprefix("wjtest-")] = {
                            "id": x.get("ID"), "size": x.get("Size"), "created": x.get("CreatedSince") or x.get("CreatedAt")}
            r = listing([e, "ps", "-a", "--format", "{{json .}}"])
            if r.returncode == 0:
                self._ps_out = r.stdout
            out = r.stdout if r.returncode == 0 else getattr(self, "_ps_out", "")
            seen: set[str] = set()
            for line in out.splitlines():
                with contextlib.suppress(ValueError):
                    x = json.loads(line)
                    seen.add(str(x.get("ID") or ""))
                    name = str(x.get("Names", ""))
                    up = str(x.get("State", "")).lower() == "running"
                    if name.startswith("wjtest-") and (netwatch.is_capture_helper(name) or grouppart.is_switch(name)):
                        continue       # a test container's network capture, a network's switch: part of those
                    if name.startswith("wjtest-"):
                        # wjtest's containers, running or stopped (a run kept for a look); the
                        # UI shows each under the image it was made from. A run's says which
                        # run, and a kept one until when (wjtest run --keep).
                        labels = dict(kv.split("=", 1) for kv in str(x.get("Labels") or "").split(",") if "=" in kv)
                        row = {"name": name, "status": x.get("Status"), "image": x.get("Image"),
                               "since": x.get("RunningFor") or "", "up": up, "state": x.get("State"),
                               # Its image's (labels are inherited): the target, and the layer it's
                               # on (a tools layer's key, a saved layer).
                               "target": labels.get("wjtest.target", ""), "layer": labels.get("wjtest.layer", ""),
                               "key": labels.get("wjtest.key", "")}
                        if rid := labels.get("wjtest.run"):
                            row["run"] = rid
                            kept = (self.runs.get(rid) or {}).get("kept") or {}
                            if kept.get("kind") == "container" and kept.get("name") == name:
                                row["kept"] = {"expires": kept.get("expires")}
                        running.append(row)
                    else:
                        others.append(self._other_row(e, x))
            if r.returncode == 0:
                # Containers since removed: what was asked about them goes too.
                self._python = {k: v for k, v in self._python.items() if k in seen}
        leases = [x.to_dict(time.time()) for x in self.leases.current() if x.target.startswith("container:")]
        have = {i["target"] for i in images}
        from ..catalog.aliases import layer_aliases as aliases_layer
        from ..catalog.aliases import of as aliases_of
        from ..providers.container import appearance_of, describe, layer_tree, network_allowed, outdated, project_images
        # Image builds under way (wjtest container build|update <target>): the page shows the
        # target while it builds, like a machine's.
        jobs = [j for j in self.store.active_jobs() if j["state"] in ("queued", "running")
                and j.get("argv", [])[:1] == ["container"] and j["argv"][1:2] in (["build"], ["setup"], ["update"])]
        busy = {t: j["id"] for j in jobs for t in (j["argv"][2:] or CONTAINER_TARGETS)}
        # Queued (waiting its turn: the build pool, another build of the image) or running.
        build_state = {t: {"state": j["state"], "note": j.get("note", "")} for j in jobs for t in (j["argv"][2:] or CONTAINER_TARGETS)}
        build_action = {t: j["argv"][1] for j in jobs for t in (j["argv"][2:] or CONTAINER_TARGETS)}
        past_jobs = self.store.jobs(500)
        past_leases = [x for x in self.store.leases(include_released=True, limit=500) if x.target.startswith("container:")]
        # Each built target's images (its projects, its tree, whether outdated): a few docker
        # calls each, the time is in starting them, so the targets at once (a second one by one).
        from concurrent.futures import ThreadPoolExecutor

        from ..providers.container import dangling_images, leftover_images
        dangling = dangling_images(e) if e and have else []

        def images_of(t: str) -> tuple[list, dict | None, dict]:
            if not (e and t in have):
                return [], None, {}
            projs = project_images(e, t)
            return projs, layer_tree(e, t, projs, dangling), outdated(e, t)
        with ThreadPoolExecutor(max_workers=8) as pool:
            per = dict(zip(CONTAINER_TARGETS, pool.map(images_of, CONTAINER_TARGETS), strict=True))
        # Tools layers and saved layers, each under the setup it's on in its
        # target's tree; the project images built on one go under it.
        from ..containers import envs
        tools = envs.listing(e) if e else {}
        env_rows = {t: self.building_envs(rs, "container") for t, rs in (envs.env_rows(tools, e) if e else {}).items()}
        # An environment that has changed, being built again there (its layer's Rebuild): that job.
        tools_jobs = [j for j in self.store.active_jobs() if j["state"] in ("queued", "running") and (j.get("argv") or [])[:2] == ["container", "tools"]]
        for t, rows in tools.items():
            for row in rows:
                for ch in row.get("changed") or []:
                    ch["building"] = next((j["id"] for j in tools_jobs if j["argv"][2:3] == [f"{ch['name']}@{t}"]), "")
        for t, rows in tools.items():
            tree = (per.get(t) or (None, None, None))[1]
            tools[t] = place_tools(rows, (per.get(t) or ([],))[0], tree)

        def last_active(t: str) -> float | None:
            """When the target was last used (the UI orders and folds them by it): now while a
            test run's container runs or it builds, else its latest lease or job."""
            if t in busy or any(r["up"] and r["name"].startswith(f"wjtest-{t}-") and not r["name"].startswith("wjtest-browse-")
                                for r in running):
                return time.time()
            times = [max(x.last_active, x.released or 0) for x in past_leases if x.target == f"container:{t}"]
            times += [j.get("ended") or j.get("started") or j["created"] for j in past_jobs if t in j.get("refs", [])]
            return max((x for x in times if x), default=None)
        return {"engine": e, "targets": [{"target": t, "image": next((i for i in images if i["target"] == t), None),
                                          # Built on it per project: {tag, project, packages, size, created}
                                          "projects": per[t][0],
                                          # What each image is built on: bases, setups, projects.
                                          "tree": per[t][1],
                                          # Its clean desktop base (wjtest-<t>:base), when built
                                          # since base and setup were separate.
                                          "base": bases.get(t),
                                          "built": t in have, "progress": self.progress.get(t),
                                          "desc": describe(t), "env_rows": env_rows.get(t, []),
                                          # Its environments' images when the image under them is gone.
                                          "loose_tools": [] if per[t][1] else tools.get(t, []),
                                          "building": busy.get(t), "build_action": build_action.get(t),
                                          "build_state": (build_state.get(t) or {}).get("state"),
                                          "build_note": (build_state.get(t) or {}).get("note", ""),
                                          # Its blueprint: built in or custom, its
                                          # version now and the one its base was built from.
                                          **target_blueprint(t),
                                          "leases": [x for x in leases if x["target"] == f"container:{t}"],
                                          "last_active": last_active(t),
                                          # Whether its containers may reach the network.
                                          "network": network_allowed(t),
                                          # Its nicknames (aliases.py): accepted wherever it's named.
                                          "aliases": aliases_of(t),
                                          # Its containers' look (theme, background: "" their own).
                                          **dict(zip(("theme", "background"), appearance_of(t), strict=True)),
                                          **per[t][2]}
                                         for t in CONTAINER_TARGETS],
                "running": running, "others": others, "run_images": self.run_image_facts(e, run_images),
                # wjtest's images of targets with no blueprint now (renamed or removed ones).
                "leftovers": leftover_images(e, {t: per[t][0] for t in CONTAINER_TARGETS if t in have}) if e else {},
                # Tools layers and saved layers no record explains.
                "layer_leftovers": envs.leftovers(e) if e else [],
                # Saved layers on something other than a tools layer (a setup, a run's image).
                "saved_layers": envs.loose_tweaks(e) if e else {},
                # Aliases naming a layer, and the environments of this computer's [envs].
                "layer_aliases": aliases_layer(), "envs": envs.user_envs()}

    @staticmethod
    def run_image_facts(e: str, rows: list[dict]) -> list[dict]:
        """The run images on other images with what they are for: on, packages, own (size), last, use (run/env.py)."""
        if not rows:
            return rows
        from ..run import env as runenv
        known = {x["tag"]: x for x in runenv.run_images(e)}
        return [{**r, **{k: x[k] for k in ("on", "packages", "last", "use")}, "own": x["size"]} if (x := known.get(f"wjtest-run:{r['tag']}")) else r
                for r in rows]

    async def containers_now(self, fresh: bool = False) -> dict:
        """containers(), off the event loop: the last one while nothing has changed since (no
        container, lease, hold or job event, no request that changes something). Under LISTING_S
        old: as it is; under LISTING_STALE_S: as it is, and made again meanwhile (what Docker
        doesn't say as an event, another program's containers, shows at the next ask); else, or
        changed, made again first. Requests while one is made share it (the UI's pages all ask,
        and listing the engine's images takes a second or more). Read it, don't change it."""
        kept = self._listing_kept
        if fresh:
            self._listing_gen += 1
        elif kept and kept[0] == self._listing_gen:
            age = time.monotonic() - kept[1]
            if age < LISTING_S:
                return kept[2]
            if age < LISTING_STALE_S:
                if self._listing is None or self._listing.done():
                    self._listing = asyncio.get_running_loop().run_in_executor(None, self._listing_made)
                return kept[2]
        if self._listing is None or self._listing.done():
            self._listing = asyncio.get_running_loop().run_in_executor(None, self._listing_made)
        return await asyncio.shield(self._listing)

    def _listing_made(self) -> dict:
        """containers(), kept with the generation it was made in (a change meanwhile: not kept as current)."""
        gen = self._listing_gen
        out = self.containers()
        self._listing_kept = (gen, time.monotonic(), out)
        return out

    def has_python(self, e: str, cid: str, up: bool) -> bool | None:
        """Whether a running container has python3 (the file browser needs it), asked once per
        container; None while stopped (unknown, and it can't be browsed anyway)."""
        if not up or not cid:
            return None
        if cid not in self._python:
            r = subprocess.run([e, "exec", cid, "sh", "-c", "command -v python3"], capture_output=True, timeout=10)
            self._python[cid] = r.returncode == 0
        return self._python[cid]

    def _other_row(self, e: str, x: dict) -> dict:
        """One of the engine's containers that isn't wjtest's (a line of `ps --format json`):
        shown, not owned."""
        labels = dict(kv.split("=", 1) for kv in str(x.get("Labels") or "").split(",") if "=" in kv)
        up = str(x.get("State", "")).lower() == "running"
        return {"name": str(x.get("Names", "")), "id": x.get("ID"), "image": x.get("Image"), "state": x.get("State"),
                "status": x.get("Status"), "ports": x.get("Ports") or "",
                "project": labels.get("com.docker.compose.project", ""),
                "service": labels.get("com.docker.compose.service", ""),
                "python": self.has_python(e, x.get("ID"), up)}

    def other_container(self, name: str) -> dict:
        """One of the engine's containers that isn't wjtest's, by name (else a 404): asked of the
        engine by that name alone, not the whole listing."""
        from ..util import engine
        e = engine()
        if e and not name.startswith("wjtest-"):
            r = listing([e, "ps", "-a", "--filter", f"name=^/?{re.escape(name)}$", "--format", "{{json .}}"], timeout=10)
            for line in r.stdout.splitlines() if r.returncode == 0 else []:
                with contextlib.suppress(ValueError):
                    x = json.loads(line)
                    if str(x.get("Names", "")) == name:
                        return self._other_row(e, x)
        raise web.HTTPNotFound(text=f"no container {name} (other than wjtest's)")

    def building(self) -> list[str]:
        """Image builds queued or running (they read downloads/)."""
        return [j["title"] for j in self.store.active_jobs() if j["state"] in ("queued", "running")
                and j.get("argv", [])[:2] in (["vm", "create"], ["vm", "update"], ["vm", "setup"])]

    def storage(self) -> dict:
        """Disk use of WJTEST_HOME (cached for a minute: du over the images takes a while)."""
        if self._storage and time.time() - self._storage[0] < 60:
            return self._storage[1]
        root = self.layout.root
        dirs = [d for d in sorted(root.iterdir()) if d.is_dir()]
        parts = {d.name: du_bytes(d) for d in dirs}
        parts_files = {d.name: du_bytes(d, apparent=True) for d in dirs}
        per, per_files = {}, {}
        # Per machine; and what runs keep: build caches per machine, git mirrors
        # per host, results of runs with no project directory per source.
        for kind in ("images", "layers", "instances", "cache", "src", "runs", "registry"):
            base = root / kind
            if base.is_dir():
                gs = [g for g in sorted(base.iterdir()) if g.is_dir()]
                per[kind] = {g.name: du_bytes(g) for g in gs}
                per_files[kind] = {g.name: du_bytes(g, apparent=True) for g in gs}
        if hostos.MACOS:
            # du counts an APFS clone's shared blocks in every clone (each layer as big as the
            # disk): each block once instead, in the first folder that has it (images, then
            # layers, then VMs: a layer's what it adds).
            from ..catalog import disktree
            order = [(kind, g) for kind in ("images", "layers", "instances") for g in per.get(kind, {})]
            for (kind, g), n in zip(order, disktree.apfs_usage([root / kind / g for kind, g in order]), strict=True):
                per[kind][g] = n
            for kind in ("images", "layers", "instances"):
                if kind in per and kind in parts:
                    loose = [f for f in (root / kind).iterdir() if not f.is_dir()] if (root / kind).is_dir() else []
                    parts[kind] = sum(per[kind].values()) + sum(disktree.allocated(f) for f in loose)
        st = os.statvfs(root)
        # parts/per: space taken on disk (what fills it); *_files: the files' sizes added up.
        data = {"root": str(root), "parts": parts, "per": per, "parts_files": parts_files, "per_files": per_files,
                "free": st.f_bavail * st.f_frsize, "total": st.f_blocks * st.f_frsize}
        self._storage = (time.time(), data)
        return data


# ---- HTTP ------------------------------------------------------------------------------

DAEMON: web.AppKey = web.AppKey("daemon")
CALLER = web.RequestKey("caller", Caller) if hasattr(web, "RequestKey") else "wjtest.caller"


def rmtree_quietly(path: Path) -> None:
    """A folder and all in it, gone (if it's there); for a worker thread: a large one takes a while."""
    shutil.rmtree(path, ignore_errors=True)


def listing(argv: list[str], timeout: float = 20) -> subprocess.CompletedProcess:
    """A container engine's listing; one that doesn't answer in time counts as failed (the
    caller keeps its last good one) instead of holding a worker thread until it does."""
    try:
        return subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(argv, 124, "", "timed out")


def bound_port(site) -> int | None:
    with contextlib.suppress(Exception):
        return site._server.sockets[0].getsockname()[1]
    return None


def target_blueprint(target: str) -> dict:
    """A container target's blueprint: {custom, version, extends} (the version its base was
    built from, built_version, comes with outdated(): from the labels it reads)."""
    from ..catalog import blueprints
    try:
        bp = blueprints.load(target)
    except ui.Fatal:
        return {}
    return {"custom": not bp.builtin, "version": bp.version, "extends": bp.extends}


def physical_lease(d: Daemon, c: Caller, g: guests.Guest, body: dict) -> dict:
    """A lease of a physical machine: its one instance, one holder at a time (the next one
    queued), no layer, no memory of this node's. Its start checks SSH and marks it held; its
    release deletes the files wjtest copied there."""
    physical_refusal(g, c)
    if body.get("layer"):
        raise Refused(f"{g.name} is a physical machine: no layers (its [prepare] is installed on it by hand)")
    idle = d.leases_idle_s
    if body.get("idle_s"):
        idle = max(60, min(number(body["idle_s"], "idle_s"), idle))
    info = {"autostart": True, "physical": True}
    if c.remote:
        info["remote"] = True
    lease, ev = d.leases.request(f"qemu:{g.name}", c.user, instance="default", mem_mb=0,
                                 heartbeat=bool(body.get("heartbeat")), idle_s=idle, max_s=d.leases_max_s, info=info)
    d._lease_events(ev)
    return dict(lease.to_dict(time.time()), position=d.leases.position(lease))


def disk_dirs(g: guests.Guest, layout: config.Layout) -> list[Path]:
    """A machine's folders that hold something (images, layers, instances). An empty one (a
    stopped build's, cleaned up) doesn't count: it goes with the machine."""
    return [d for d in (g.images_dir, layout.layers / g.name, layout.instances / g.name)
            if d.is_dir() and any(d.iterdir())]


def place_tools(rows: list[dict], projs: list[dict], tree: dict | None) -> list[dict]:
    """A target's tools layers (envs.listing's rows) for the Docker page's tree: each with the
    project images built on it (or on a layer saved on it) and the tools layers on it (children);
    the top ones returned. A project image under one goes from its setup's list in the tree (and
    from tree["unplaced"]); each setup gets the layers on it (st["tools"]), and tree["tools_unplaced"]
    those whose setup isn't there any more."""
    for row in rows:
        row["projects"] = [p["tag"] for p in projs if p.get("built_on") == row["full"]
                           or any(p.get("built_on") == tw["full"] for tw in row["tweaks"])]
        row["children"] = []
    # A tools layer on another (a project's [prepare] toolsets on its environment's): under it.
    by_full = {row["full"][7:19]: row for row in rows}
    nested = []
    for row in rows:
        up = by_full.get(row["parent"])
        if up is not None and up is not row:
            up["children"].append(row)
            nested.append(row)
    top = [row for row in rows if row not in nested]
    if not tree:
        return top
    # Under any tools layer, one on another's included: shown there, not on the setup too.
    placed = {tag for row in rows for tag in row["projects"]}
    for b in tree["bases"]:
        for st in b["setups"]:
            st["projects"] = [x for x in st["projects"] if x not in placed]
            st["tools"] = [row for row in top if st["id"] and row["parent"].startswith(st["id"])]
    tree["unplaced"] = [x for x in tree["unplaced"] if x not in placed]
    # On a layer whose setup isn't in the tree any more (removed): kept in sight.
    shown = {id(row) for b in tree["bases"] for st in b["setups"] for row in st.get("tools", [])}
    tree["tools_unplaced"] = [row for row in top if id(row) not in shown]
    return top


def netwatch_ok(g: guests.Guest) -> bool:
    """Its network can be watched (the VM page's Network tab): QEMU's VMs, and macOS ones with
    their network blocked, or on Apple's NAT where node install put the capture helper."""
    return not g.physical and (not g.macos or g["GUEST_NETWORK"] == "off" or netwatch_nat_ok())


def netwatch_nat_ok() -> bool:
    """This Mac can watch its macOS VMs on Apple's NAT (node install's wjtest-netcap)."""
    from ..network import netwatch
    return netwatch.NETCAP.exists()


def built_from(image: Path | None) -> dict:
    """The blueprint a machine's current image was built from (its image.json): name, version, hash; {} without a record."""
    try:
        meta = json.loads((image / "image.json").read_text()) if image else {}
    except (OSError, ValueError):
        return {}
    return {k: meta[f"blueprint{s}"] for k, s in (("name", ""), ("version", "_version"), ("hash", "_hash"))
            if meta.get(f"blueprint{s}")}


def caller(request: web.Request) -> Caller:
    return request[CALLER]


def may_input(c: Caller, lease: Lease | None) -> bool:
    """Input to a screen: the lease's holder or whoever they pair with; an instance without a
    lease, only the node's own user."""
    if lease is None:
        return not c.remote
    return c.user in (lease.user, lease.info.get("pair"))


def is_unix(request: web.Request) -> bool:
    return isinstance(request.transport.get_extra_info("sockname"), str) if request.transport else False


def _header(request: web.Request, name: str, limit: int) -> str:
    """A client header: percent-encoded UTF-8 (a project or command may be any text), shown
    as plain printable text."""
    raw = unquote(request.headers.get(name, ""), errors="replace")
    return "".join(ch for ch in raw if ch.isprintable())[:limit]


UI_AGENT = web.RequestKey("ui_agent", str) if hasattr(web, "RequestKey") else "ui_agent"


def request_client(request: web.Request, c: Caller) -> dict:
    """The client a request came from: X-Wjtest-Origin (the CLI: its terminal; the UI: its
    tab; the tray), a remote user's prefixed with who they are; X-Wjtest-Project and
    X-Wjtest-Command from the CLI."""
    o = _header(request, "X-Wjtest-Origin", 80)
    if c.remote:
        o = f"remote:{c.user}:{c.fp[:8]}" + (f":{o}" if o else "")
    out = {"origin": o or ("ui" if not is_unix(request) else "cli")}
    for key, name, limit in (("project", "X-Wjtest-Project", 80), ("command", "X-Wjtest-Command", 160)):
        if v := _header(request, name, limit):
            out[key] = v
    if v := _header(request, "X-Wjtest-Agent", 60):
        out["agent"] = f"{c.user}/{v}" if c.remote else v
    elif v := request.get(UI_AGENT, ""):
        out["agent"] = v                 # the UI, in an agent's session (uisession.py)
    return out


def lab_given(request: web.Request, agent: str) -> dict | None:
    """The allowances an agent's request goes by when they're another computer's (agents.GIVEN): a
    computer with control of this one sends its own with its agents' requests; that agent's jobs
    here get what it was last sent. None: this computer's own."""
    if not agent or agents.lab_mode() != "controller":
        return None
    c = caller(request)
    if c.remote:
        if not c.admin or agents.ALLOWED_HEADER not in request.headers:
            return None
        given = agents.parse_given(request.headers[agents.ALLOWED_HEADER])
        agents.LAB[agent] = (given, time.time())
        return given
    return agents.lab_given(agent) if "/" in agent else None


def refused_headers(e: Exception) -> dict:
    """A refusal; for an agent of a controlling computer, what it needs, for that computer to ask."""
    h = {"X-Wjtest-Code": "refused"}
    if getattr(e, "perm", None):
        h.update({"X-Wjtest-Perm": e.perm, "X-Wjtest-Why": urllib.parse.quote(e.why[:300])})
    return h


async def agent_rules(request: web.Request, agent: str) -> None:
    """What an AI agent may not send (agents.py): raises agents.NotAllowed."""
    d: Daemon = request.app[DAEMON]
    path = request.path.removeprefix(API)
    if not request.path.startswith(API + "/"):
        return
    force = bool(request.query.get("force"))
    if request.method == "POST" and path == "/jobs":
        body = await request.json()
        argv = [str(x) for x in body.get("argv", [])]
        words = [a for a in argv if not a.startswith("-")]
        if words[:1] == ["vm"] and len(words) > 2 and words[1] in STOPS and nothing_to_stop(d, words[2]):
            return                          # its job only says it isn't running
        agents.check(argv + (["--force"] if body.get("force") and "--force" not in argv else []), d.layout, agent,
                     lambda key: d.agent_owns(agent, key))
    if (request.method == "POST" and (m := re.fullmatch(r"/instances/([^/]+)/([^/]+)/(stop|kill|suspend)", path))
            and nothing_to_stop(d, f"{m.group(1)}/{m.group(2)}")):
        return
    agents.check_request(request.method, path, d.layout, agent, lambda key: d.agent_owns(agent, key), force=force)


# What stops a VM: asked of one that isn't running, there's nothing to allow (nobody is asked).
STOPS = ("down", "kill", "suspend")


def nothing_to_stop(d: Daemon, ref: str) -> bool:
    """ref is a VM of this computer's that isn't running, and no lease of it is under way (a lease
    starts its VM: stopping it then is stopping someone's start)."""
    try:
        g = d._guest(ref.removeprefix("vm:"))
    except Exception:  # noqa: BLE001 - not a machine here: the usual checks say so
        return False
    if g.physical or d._running(g):
        return False
    lease = d.leases.by_ref(g.ref)
    return not (lease and lease.state != RELEASED)


# A request about one engine's machines, by its path: its group 1 the Docker side, group 2 a
# machine's name (the engine is that machine's). The lists (/targets, /containers, /counts) leave
# out what isn't shared instead; leases, starts, runs and jobs say what they start in their body,
# and check it there (engine_gate).
ENGINE_PATH = re.compile(API + r"/(?:(containers/|docker/|copy/docker/)|"
                         r"(?:instances|disks|images|layers|machines|physical)/([^/]+)|copy/(?:image|layer|vm)/([^/]+)/)")


def remote_engine_gate(d: Daemon, request: web.Request) -> None:
    """A paired computer's request about an engine turned off here, or kept to this computer's
    own user ([engines]): refused, whatever its access."""
    m = ENGINE_PATH.match(request.path)
    if not m:
        return
    eid = "docker" if m.group(1) else d.engine_of_name(m.group(2) or m.group(3))
    if eid and config.engine_mode(eid) != "on":
        try:
            d.engine_gate(eid, True)
        except Refused as e:
            raise web.HTTPForbidden(text=str(e), headers={"X-Wjtest-Code": "refused"}) from None


@web.middleware
async def guard(request: web.Request, handler):
    """Who is calling (guard_caller), and from where: CLIENT for the jobs the request submits."""
    async def with_client(req):
        if caller(req).remote and caller(req).user:
            remote_engine_gate(req.app[DAEMON], req)
        client = request_client(req, caller(req))
        token = CLIENT.set(client)
        given = agents.GIVEN.set(lab_given(req, client.get("agent") or ""))
        log = req.app[DAEMON].agent_log
        try:
            if agent := client.get("agent"):
                # Seen now, what it's doing and where (the Agents page). Its process: only an
                # agent of this computer's (a pid means nothing here otherwise).
                local = not caller(req).remote
                log.note(agent, client.get("command", ""), client.get("project", ""),
                         cwd=_header(req, "X-Wjtest-Cwd", 300) if local else "", origin=client.get("origin", ""),
                         process=_header(req, "X-Wjtest-Agent-Process", 60) if local else "")
                try:
                    await agent_rules(req, agent)
                except agents.NotAllowed as e:
                    log.refused(agent, str(e), client.get("command", ""))
                    raise web.HTTPForbidden(text=str(e), headers=refused_headers(e)) from e
                except ValueError as e:
                    raise web.HTTPBadRequest(text="not JSON") from e
            try:
                return await handler(req)
            except agents.NotAllowed as e:
                if getattr(e, "perm", None) is None:
                    raise
                if agent:
                    log.refused(agent, str(e), client.get("command", ""))
                raise web.HTTPForbidden(text=str(e), headers=refused_headers(e)) from e
            finally:
                # A request that changes something: the Docker listing as kept may be old now
                # (another program's container started, a name given): made again when next asked.
                if req.method not in ("GET", "HEAD", "OPTIONS") and not LISTING_SAME.match(req.path.removeprefix(API)):
                    req.app[DAEMON]._listing_gen += 1
        finally:
            agents.GIVEN.reset(given)
            CLIENT.reset(token)
    return await guard_caller(request, with_client)


async def guard_caller(request: web.Request, handler):
    """Unix socket: trusted. TLS (the network listener): an enrolled certificate, which the
    handshake already required. Plain TCP (the UI): 127.0.0.1 only, Host, and a same-origin
    request (Origin, Sec-Fetch-Site: not a page of another port, a web app under test); then a
    program of this user's (the browser here: localpeer.py), else a session from `wjtest ui`'s
    one-time code, or the token."""
    d: Daemon = request.app[DAEMON]
    if is_unix(request):
        request[CALLER] = Caller(d.user, admin=True)
        return await handler(request)
    t = request.transport
    sockname = t.get_extra_info("sockname") if t is not None else None
    if d.lan_port and isinstance(sockname, tuple) and len(sockname) > 1 and sockname[1] == d.lan_port:
        return await guard_lan(request, handler, d)
    if t is not None and t.get_extra_info("ssl_object") is not None:
        fp = identity.peer_fingerprint(t)
        found = d.paired.by_fp(fp) if fp else None
        if not found:
            # Trusted at the handshake, unpaired since: this connection ends here.
            t.close()
            raise web.HTTPForbidden(text="this computer isn't paired here")
        # This node's own links to other nodes are never offered on the network (no relaying
        # through it to them), but for their list, read-only (list_nodes: its admins only).
        listing = request.method == "GET" and request.path == API + "/nodes"
        if not request.path.startswith(API + "/") or (request.path.startswith(API + "/nodes") and not listing):
            raise web.HTTPNotFound(text="not offered on the network")
        # Paused (neither test nor control): it may ask what it may do (/info), nothing else.
        if not (found.get("test") or found.get("control")) and request.path != API + "/info":
            raise web.HTTPForbidden(text=f"{d.node_name} has paused this computer's access (its Lab)")
        request[CALLER] = Caller(found["name"], admin=bool(found.get("control")), remote=True, fp=fp)
        d.track_peer(fp, t)
        return await handler(request)
    host = request.headers.get("Host", "")
    allowed = {f"127.0.0.1:{d.ui_port}", f"localhost:{d.ui_port}"}
    if host not in allowed:
        raise web.HTTPForbidden(text="wrong Host (wjtest's UI answers only on 127.0.0.1)")
    origin = request.headers.get("Origin")
    if origin and origin not in {f"http://{h}" for h in allowed}:
        raise web.HTTPForbidden(text="cross-origin request refused")
    page = request.method == "GET" and (request.path == "/" or request.path.startswith("/ui/"))
    # A browser says where a request comes from: the UI's own page (same-origin) or the address
    # bar and bookmarks (none). Another port's page on 127.0.0.1 is "same-site": refused.
    site = request.headers.get("Sec-Fetch-Site")
    if site and site not in ("same-origin", "none") and not page:
        raise web.HTTPForbidden(text="cross-site request refused")
    # The page and its files hold nothing private: anyone here may load them.
    if page:
        request[CALLER] = Caller("", admin=False, remote=True)
    elif request.method == "POST" and request.path == API + "/ui/session":
        request[CALLER] = Caller("", admin=False, remote=True)
    else:
        have = request.headers.get("Authorization", "").removeprefix("Bearer ").strip()
        ticket = request.query.get("ticket", "") if request.method == "GET" else ""
        took = d.ui_sessions.take_ticket(ticket, request.path) if ticket else None
        # A session or ticket first: the lookup of whose program it is can take a moment (macOS: lsof).
        if not ((have and (secrets.compare_digest(have, d.token) or d.ui_sessions.check(have)))
                or took is not None
                or await local_user(d, t)):
            raise web.HTTPUnauthorized(text="not this computer's user: open the UI with `wjtest ui`")
        request[CALLER] = Caller(d.user, admin=True)
        # An AI agent's session (its own link, from `wjtest ui --print`): held to its rules.
        if agent := (d.ui_sessions.agent_of(have) if have else "") or took or "":
            request[UI_AGENT] = agent
    resp = await handler(request)
    with contextlib.suppress(Exception):
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["X-Frame-Options"] = "DENY"
        resp.headers.setdefault("Content-Security-Policy", ui_csp(host, tls=False))
    return resp


def ui_csp(host: str, tls: bool) -> str:
    """The UI's Content-Security-Policy: its own scripts only (no inline ones, no eval), so text
    that slipped into markup unescaped can't run. Responses with their own (a run's report, a
    download) keep theirs. Its WebSockets are named: older Safari doesn't count them as 'self'."""
    ws = f" {'wss' if tls else 'ws'}://{host}" if re.fullmatch(r"[A-Za-z0-9.:\[\]-]{1,255}", host or "") else ""
    return ("default-src 'self'; script-src 'self'; object-src 'none'; base-uri 'none'; form-action 'self'; "
            "frame-ancestors 'none'; img-src 'self' data: blob:; media-src 'self' blob:; style-src 'self' 'unsafe-inline'; "
            f"font-src 'self' data:; connect-src 'self'{ws}")


# Per connection (a browser keeps it open): the peer's port, its transport, and the answer.
_PEERS: dict[int, tuple[object, bool | None]] = {}


async def local_user(d: Daemon, t) -> bool:
    """Whether the connection comes from a program of the user wjtestd runs as (localpeer.py):
    looked up off the event loop (macOS runs lsof), once per connection."""
    from . import localpeer
    peer = t.get_extra_info("peername") if t is not None else None
    if not (isinstance(peer, tuple) and len(peer) > 1 and peer[0] in ("127.0.0.1", "::1", "::ffff:127.0.0.1")):
        return False
    port = int(peer[1])
    got = _PEERS.get(port)
    if got is None or got[0] is not t:
        if len(_PEERS) > 256:
            for k in [k for k, (tr, _) in _PEERS.items() if tr.is_closing()]:
                del _PEERS[k]
        ok = await asyncio.get_running_loop().run_in_executor(None, localpeer.same_user, port, d.ui_port)
        got = _PEERS[port] = (t, ok)
    return got[1] is True


async def guard_lan(request: web.Request, handler, d: Daemon):
    """The web UI on the local network (lan.py): HTTPS, same-origin requests only; the page
    itself for anyone (it says how to pair), the API only for a paired device's cookie, but for
    the claim that pairs one."""
    host = request.headers.get("Host", "")
    origin = request.headers.get("Origin")
    if origin and origin != f"https://{host}":
        raise web.HTTPForbidden(text="cross-origin request refused")
    peer = (request.transport.get_extra_info("peername") or ("",))[0] if request.transport else ""
    dev = d.devices.check(request.cookies.get(lan.COOKIE, ""), peer)
    if dev:
        request[CALLER] = Caller(d.user, admin=True, device=dev["id"])
    elif request.path == API + "/devices/claim" and request.method == "POST":
        request[CALLER] = Caller("", admin=False, device="(pairing)")
    elif request.method == "GET" and not request.path.startswith(API):
        request[CALLER] = Caller("", admin=False, device="(not paired)")      # the page and its files
    else:
        raise web.HTTPUnauthorized(text="this device isn't paired: scan the pairing code from wjtest on that computer")
    resp = await handler(request)
    with contextlib.suppress(Exception):
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["X-Frame-Options"] = "DENY"
        resp.headers["Referrer-Policy"] = "no-referrer"
        resp.headers.setdefault("Content-Security-Policy", ui_csp(host, tls=True))
    return resp


@web.middleware
async def errors(request: web.Request, handler):
    """ui.die() inside shared code (an unknown guest, ...) is the client's error; refusals and
    lease errors are conflicts. Each is kept for the Errors page, as is anything unexpected,
    except a missing session (401) and a thing that isn't there (404: often just gone)."""
    try:
        try:
            return await handler(request)
        except agents.NotAllowed as e:
            raise web.HTTPForbidden(text=str(e), headers={"X-Wjtest-Code": "refused"}) from e
        except ui.Busy as e:
            raise web.HTTPConflict(text=str(e), headers={"X-Wjtest-Code": "busy"}) from e
        except ui.Fatal as e:
            raise web.HTTPBadRequest(text=str(e)) from e
        except (Busy, LeaseError) as e:
            raise web.HTTPConflict(text=str(e), headers={"X-Wjtest-Code": "busy"}) from e
        except (Refused, PairError) as e:
            raise web.HTTPConflict(text=str(e)) from e
    except web.HTTPException as e:
        if e.status >= 400 and e.status not in (401, 404) and e.headers.get("X-Wjtest-Code") != "refused":
            note_error(request, e.status, e.text or e.reason)
        raise
    except ConnectionResetError:
        raise                                # the client went away (a page left a stream): not an error
    except Exception as e:  # noqa: BLE001 - recorded, then aiohttp's own 500
        note_error(request, 500, f"{type(e).__name__}: {e}")
        raise


def note_error(request: web.Request, status: int, message: str) -> None:
    d: Daemon | None = request.app.get(DAEMON)
    if d is None or not request.path.startswith(API):
        return
    # A request that expects it may fail (a lab-wide fetch, a computer starting again asked
    # whether it's back): refused as usual, not kept as an error.
    if request.headers.get("X-Wjtest-Quiet"):
        return
    with contextlib.suppress(Exception):
        c = request.get(CALLER)
        d.errors.add("request", f"{request.method} {request.path.removeprefix(API)} → {status}", message or "",
                     status=status, user=getattr(c, "user", ""), origin=request.headers.get("X-Wjtest-Origin", ""))


def make_app(d: Daemon) -> web.Application:
    app = web.Application(middlewares=[guard, errors])
    app[DAEMON] = d
    r = web.RouteTableDef()
    loop_run = asyncio.get_event_loop

    def need_admin(request) -> Caller:
        c = caller(request)
        if not c.admin:
            raise web.HTTPForbidden(text=f"{c.user} doesn't have control of {d.node_name} (its Lab)")
        return c

    def need_local(request) -> Caller:
        c = caller(request)
        if c.remote:
            raise web.HTTPForbidden(text="only on the node itself")
        return c

    def need_holder(request, lease: Lease | None, ref: str, *, admin_ok: bool = False) -> Caller:
        """Leases, holds, relays and input belong to the lease's holder;
        admins may also stop and release. The node's own user may do anything."""
        c = caller(request)
        if not c.remote or (lease is not None and lease.user == c.user) or (admin_ok and c.admin):
            return c
        who = f"leased to {lease.user}" if lease else "not leased (only computers with control manage default instances)"
        raise web.HTTPForbidden(text=f"{ref} is {who}")

    def node_path(request, what: str) -> None:
        """A path on this computer in a request (a file, a folder, a local repository): its own
        users only. A remote admin reads no file of the node through it (its hash, its format, a
        repository's branches): they give an http(s) URL instead."""
        if caller(request).remote:
            raise web.HTTPForbidden(text=f"{what}: a path on {d.node_name} is for its own user; give an http(s) URL")

    def need_owner(request, g: guests.Guest, lease: Lease | None) -> Caller:
        """Saving, checkpoints and keeping: the lease's holder or the instance's owner; admins
        and the node's own user too."""
        c = caller(request)
        if not c.remote or c.admin or c.user == d.owner_of(g, lease):
            return c
        raise web.HTTPForbidden(text=f"{g.ref} is owned by {d.owner_of(g, lease) or 'another user'}")

    # The routes, by section (daemon/api/): each module adds its own on r, in this order (the
    # catch-all /nodes/<node>/... and the page itself come last). h gives them the checks above
    # and the helpers one section defines for others.
    h = Helpers(need_admin=need_admin, need_local=need_local, need_holder=need_holder, need_owner=need_owner,
                node_path=node_path, loop_run=loop_run)
    from . import api
    for section in api.SECTIONS:
        section.add(r, d, h)

    app.add_routes(r)
    app.router.add_static("/ui/", UI_DIR, show_index=False)

    async def ui_revalidated(request: web.Request, response: web.StreamResponse) -> None:
        # The UI's files (its modules above all): asked again each time (a 304 when unchanged),
        # never taken from a cache by guesswork, so a reload after an update runs the new code.
        if request.path.startswith("/ui/") and "Cache-Control" not in response.headers:
            response.headers["Cache-Control"] = "no-cache"
    app.on_response_prepare.append(ui_revalidated)
    return app


async def relay_vnc(request: web.Request, ws: web.WebSocketResponse, at: Path, lease: Lease | None, d: Daemon,
                    view_only: bool) -> None:
    """A QEMU VNC server to the browser's (prepared) WebSocket: its Unix socket, relayed as it
    is; or over TCP (Windows: util.endpoint) with a password, which wjtestd gives itself and
    the browser doesn't need (hostscreen.relay, as for the node's own screen)."""
    kind, where, password = util.endpoint(at)
    if kind == "tcp":
        await hostscreen.relay(request, ws, where[0], where[1], password, view_only, lease, d, pump)
        return
    try:
        reader, writer = await asyncio.open_unix_connection(where)
    except OSError:
        await ws.close()
        return
    await pump(ws, reader, writer, lease, d, view_only=view_only)


async def pump(ws: web.WebSocketResponse, reader: asyncio.StreamReader, writer: asyncio.StreamWriter,
               lease: Lease | None, d: Daemon, view_only: bool = False, prefeed: bytes = b"",
               pending: bytes = b"") -> None:
    """Relays bytes between a WebSocket and a stream until either side closes; an open relay
    counts as activity on the lease. view_only: the stream is VNC and
    the client's input is dropped (rfb.py). prefeed: the client's bytes a handshake already
    used up (the filter follows the stream from its start); pending: client bytes read beyond
    that handshake, sent first."""
    flt = rfb.ViewOnly() if view_only else None
    if flt and prefeed:
        flt.feed(prefeed)

    async def up():
        if pending:
            data = flt.feed(pending) if flt else pending
            if data:
                writer.write(data)
                await writer.drain()
        async for msg in ws:
            if msg.type == WSMsgType.BINARY:
                data = msg.data
                if flt:
                    try:
                        data = flt.feed(data)
                    except rfb.RfbError:
                        break
                if data:
                    writer.write(data)
                    await writer.drain()
            elif msg.type in (WSMsgType.CLOSE, WSMsgType.ERROR):
                break
        with contextlib.suppress(OSError):
            writer.write_eof()

    async def down():
        while True:
            data = await reader.read(65536)
            if not data:
                break
            await ws.send_bytes(data)

    async def keepalive():
        while True:
            # Watching counts as activity only for the one who may use the instance.
            if lease and lease.state == ACTIVE and not view_only:
                d.leases.touch(lease)
            await asyncio.sleep(TOUCH_S)
    async def close_both():
        writer.close()
        with contextlib.suppress(Exception):
            await ws.close()

    tasks = [asyncio.ensure_future(c) for c in (up(), down(), keepalive())]
    try:
        await asyncio.wait(tasks[:2], return_when=asyncio.FIRST_COMPLETED)
    finally:
        # Also when aiohttp cancels the handler because the client went away.
        for t in tasks:
            t.cancel()
        await asyncio.shield(util.background(close_both()))


def make_enrol_app(d: Daemon) -> web.Application:
    """The pairing port: TLS without client certificates, open while remote
    access is on. A pairing code pairs at once; a request waits for this node's answer."""
    app = web.Application(client_max_size=64 * 1024)

    def access(row: dict) -> dict:
        # "user" and "admin": what controllers before pairing read.
        return {"user": row["name"], "admin": bool(row["control"]), "test": bool(row["test"]),
                "control": bool(row["control"])}

    async def enrol(request):
        """A pairing code's secret, a certificate and the computer's name: paired."""
        try:
            body = await request.json()
        except ValueError:
            raise web.HTTPBadRequest(text="expected a JSON body") from None
        try:
            row = d.paired.redeem(str(body.get("secret", "")), str(body.get("cert", "")),
                                  str(body.get("name") or ""), str(body.get("device") or ""), ip=request.remote or "")
        except PairError as e:
            await asyncio.sleep(0.5)
            raise web.HTTPForbidden(text=str(e)) from None
        d.revoke([])
        d._emit("paired", {"event": "paired", "name": row["name"], "how": "code"})
        return web.json_response({**access(row), "node": d.node_name, "fingerprint": d.identity.fingerprint,
                                  "cert": d.identity.pem, "address": d.advertised()})

    async def ask(request):
        """A pairing request: taken while this computer is visible; waits for its user (or a
        computer with control) to answer. From a computer paired already: what it needs to add
        this one again at once (it proves it holds that certificate on its first connection)."""
        try:
            body = await request.json()
        except ValueError:
            raise web.HTTPBadRequest(text="expected a JSON body") from None
        if not d.visible():
            await asyncio.sleep(0.5)
            raise web.HTTPForbidden(text=f"{d.node_name} isn't visible: make it visible there first (its Lab, or "
                                         "wjtest share visible), or use a pairing code made there")
        pem = str(body.get("cert", ""))
        with contextlib.suppress(ValueError):
            row = d.paired.computers.get(identity.fingerprint_pem(pem))
            if row:
                fp = identity.fingerprint_pem(pem)
                return web.json_response({"paired": True, **access(row), "node": d.node_name,
                                          "code": identity.verification_code(d.identity.fingerprint, fp),
                                          "fingerprint": d.identity.fingerprint, "cert": d.identity.pem,
                                          "address": d.advertised()})
        try:
            r = d.paired.request(str(body.get("name") or body.get("user") or ""), str(body.get("cert", "")),
                                 str(body.get("device") or ""), request.remote or "", d.identity.fingerprint)
        except PairError as e:
            await asyncio.sleep(0.5)
            raise web.HTTPForbidden(text=str(e)) from None
        d._emit("paired", {"event": "requested", "name": r.name, "device": r.device, "ip": r.ip, "id": r.id})
        return web.json_response({"secret": r.secret, "id": r.id, "node": d.node_name, "code": r.code,
                                  "fingerprint": d.identity.fingerprint, "cert": d.identity.pem,
                                  "address": d.advertised(), "expires": r.created + REQUEST_S})

    async def answer(request):
        r = d.paired.answer(request.match_info["secret"])
        if r is None:
            await asyncio.sleep(0.5)
            raise web.HTTPNotFound(text="no such request (expired, or the node restarted)")
        out = {"state": "approved" if r.state == "allowed" else r.state, "node": d.node_name, "address": d.advertised(),
               **access({"name": r.name, "test": r.test, "control": r.control})}
        if r.state != "pending":                    # collected
            d.paired.requests.pop(r.secret, None)
        return web.json_response(out)

    app.router.add_post(API + "/enrol", enrol)
    app.router.add_post(API + "/enrol/request", ask)
    app.router.add_get(API + "/enrol/request/{secret}", answer)
    return app


# Terminals (ptys.py) and starting the daemon (startup.py) import this module: theirs are
# looked up here when first asked for (server.serve, from .server import pump, ...).
_LATER = {"run_terminal": "ptys", "run_pty": "ptys", "run_conpty": "ptys", "start_network": "startup",
          "answers": "startup", "where_local": "startup", "take_lock": "startup", "serve": "startup"}


def __getattr__(name: str):
    if name in _LATER:
        import importlib
        return getattr(importlib.import_module(f".{_LATER[name]}", __package__), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
