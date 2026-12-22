"""What the daemon's modules share: its constants, the request's caller, refusals, holds' records,
and small helpers (server.py re-exports them)."""

from __future__ import annotations

import re
import tomllib
import types
from dataclasses import dataclass
from pathlib import Path

from aiohttp import web

from .. import PACKAGE_DIR, config
from ..catalog import guests
from ..host import hostos
from ..catalog import layers
from .runs import ID as RUN_ID

API = "/api/v1"
# The oldest wjtest a dev box may run to use this node.
MIN_CLIENT = "0.1.0"
LISTEN_PORT = 7311
ENROL_PORT = 7312
UI_DIR = PACKAGE_DIR / "ui"
CONTAINER_MB = 1536
# Client environment passed to jobs: the desktop session (windows, audio) and settings.
SESSION_VARS = ("DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY", "XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS",
                "PULSE_SERVER", "PIPEWIRE_RUNTIME_DIR", "XDG_SESSION_TYPE", "XDG_CURRENT_DESKTOP", "PATH",
                "NO_COLOR", "TERM")
TICK_S = 5
PROGRESS_TTL_S = 300   # progress not from a hold ends this long after its last update
# Retention (Daemon.prune, hourly): jobs and their logs, released leases. Either keeps a record:
# among the newest KEEP_*, or younger than KEEP_*_DAYS. Released leases leave memory sooner.
PRUNE_S = 3600
KEEP_JOBS, KEEP_JOB_DAYS = 2000, 30
KEEP_LEASES, KEEP_LEASE_DAYS = 2000, 90
FORGET_LEASE_S = 24 * 3600
TOUCH_S = 30
# What jobs may do: infrastructure only. A project's tests run in the CLI.
VM_ACTIONS = {"list", "create", "update", "setup", "bootstrap", "up", "down", "kill", "reset", "rm", "session", "discard",
              "suspend", "forget-state", "tools-update", "appearance"}
CONTAINER_ACTIONS = {"list", "build", "setup", "update", "rm"}
# Actions refused while a CLI holds the instance, unless forced.
HELD_REFUSES = {"down", "kill", "reset", "discard", "session", "rm", "suspend"}


def session_env(env: dict[str, str]) -> dict[str, str]:
    return {k: v for k, v in env.items()
            if k in SESSION_VARS or k.startswith("WJTEST_") and k not in ("WJTEST_HOME", "WJTEST_AGENT", "WJTEST_JOB")}


RESTART_EXIT = 75          # Windows: "start me again" to the launcher's loop (nodewin, services)

def parse_forwards(spec: str) -> list[list[int]] | None:
    """--forwards HOST:GUEST[,HOST:GUEST...] (host ports 1024-65535); None if malformed."""
    try:
        fw = [[int(x) for x in f.split(":")] for f in spec.split(",") if f]
    except ValueError:
        return None
    ok = fw and all(len(f) == 2 and 1024 <= f[0] < 65536 and 0 < f[1] < 65536 for f in fw)
    return fw if ok else None


NETWORK_NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,39}")


def up_options(extra: list[str]) -> dict | None:
    """`vm up`'s options a client may send: --layer/--on SPEC, --keep, --read-only,
    --temporary, --forwards HOST:GUEST,..., --share FOLDER [--share-rw] (a folder of this
    computer mapped in: wjtest term on a VM of one's own), --network NAME [--as NAME]. None if anything else is there."""
    out: dict[str, str] = {}
    i = 0
    while i < len(extra):
        a = extra[i]
        if a == "--share" and i + 1 < len(extra) and extra[i + 1].startswith("/"):
            out["share"] = extra[i + 1]
            i += 2
            continue
        if a == "--share-rw":
            out["share_rw"] = "1"
            i += 1
            continue
        if a in ("--layer", "--on") and i + 1 < len(extra) and layers.is_spec(extra[i + 1]):
            out["layer"] = extra[i + 1]
            i += 2
            continue
        if a in ("--network", "--as") and i + 1 < len(extra) and NETWORK_NAME.fullmatch(extra[i + 1]):
            out["network" if a == "--network" else "as_name"] = extra[i + 1]
            i += 2
            continue
        if a == "--forwards" and i + 1 < len(extra) and parse_forwards(extra[i + 1]):
            out["forwards"] = extra[i + 1]
            i += 2
            continue
        flags = {"--keep": "kept", "--read-only": "readonly", "--temporary": "temporary"}
        if a not in flags:
            return None
        out["life"] = flags[a]
        i += 1
    return out

def headless_display() -> str:
    """How VMs without a window show their screen (to VNC): egl-headless (GL), or "none" on a
    node without a GPU render device ([node] vm_display; a VM node in the lab)."""
    return str(node_config().get("vm_display") or "egl-headless")


def node_config() -> dict:
    p = config.config_dir() / "config.toml"
    try:
        return tomllib.loads(config.read_config_text(p)).get("node", {})
    except (OSError, tomllib.TOMLDecodeError):
        return {}


def mem_total_mb() -> int:
    return hostos.mem_total_mb()


def size_mb(s: str, default: int) -> int:
    s = (s or "").strip().upper()
    try:
        if s.endswith("G"):
            return int(float(s[:-1]) * 1024)
        if s.endswith("M"):
            return int(float(s[:-1]))
        return int(s) if s else default
    except ValueError:
        return default


def du_bytes(path: Path, apparent: bool = False) -> int:
    """Bytes taken on disk, or (apparent) the files' sizes added up, as a file manager does:
    more for the sparse VM disks."""
    return hostos.disk_usage(path, apparent)


@dataclass
class Hold:
    """A CLI's claim on an instance (or a container target) while it tests."""
    id: str
    key: str
    ref: str
    label: str
    user: str
    since: float
    run: str = ""          # the run its CLI records (wjtest test's: Activity), when it says


def hold_run(request: web.Request) -> str:
    """The run a hold is for (?run=, a run's id), else ""."""
    v = request.query.get("run", "")
    return v if RUN_ID.match(v) else ""


class Helpers(types.SimpleNamespace):
    """What the route modules (daemon/api/) share: make_app's checks (need_admin, need_local,
    need_holder, need_owner, node_path) and loop_run, and the helpers one section defines for
    others (instance, container_for, ...), set on it as that section is added."""

    def later(self, name: str):
        """A helper another section defines, looked up when it's called: whichever of the two
        is added first."""
        def call(*a, **kw):
            return getattr(self, name)(*a, **kw)
        call.__name__ = name
        return call


class Refused(Exception):
    """A request the daemon won't run (shown to the client as 409)."""


class Busy(Refused):
    """... for now: held, leased, being built (the client's exit status says so)."""


@dataclass
class Caller:
    """Who sent a request: the node's own user (Unix socket, UI) or a paired computer over the
    network (user: its name here; admin: it has control)."""
    user: str
    admin: bool
    remote: bool = False
    fp: str = ""
    device: str = ""       # a paired device on the local network (lan.py): this machine's own user


def shell_refusal(c: Caller, setting: str, node: str) -> str:
    """Why a shell on this computer (GET /host/terminal) is refused, "" when it isn't. Its own
    UI, from this computer (not a device paired over the network), and its admins from other
    computers (who may already send it new code); [node] host_terminal = "off": no one."""
    if setting.lower() in ("off", "no", "false", "none"):
        return "a terminal on this computer is off here ([node] host_terminal = \"off\")"
    if c.device:
        return "a terminal on this computer isn't for devices paired over the network: use its own UI"
    if c.remote and not c.admin:
        return f"a terminal on {node} is for computers with control of it"
    return ""

def physical_refusal(g: guests.Guest, c: Caller) -> None:
    """Leasing a physical machine gives a shell as its account: only this computer's own users,
    and the paired computers it's shared with (wjtest physical share; providers/physical.py)."""
    if c.remote and c.user not in g.shared_with:
        raise Refused(f"{g.name} is a physical machine: only its node's own users may lease it, and those "
                      f"its node shares it with (wjtest physical share {g.name} {c.user}, there)")
