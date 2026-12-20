"""The settings a computer's user may change from the UI or `wjtest settings`:
each one's place in config.toml, its group, label, help line, kind, unit, bounds and default.
The UI draws its Limits tab and Access › Policies from this list, so a new setting is one entry
here (and the code that reads it).

Values are stored in config.toml in the units the code reads (MB, seconds) and shown in the
ones people think in (GiB, minutes): stored = shown * scale. An unset key means its default;
resetting removes the key.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from collections.abc import Callable
from typing import Any

from .. import config
from ..host import hostos

GROUPS = (
    ("capacity", "Capacity", "What this computer gives to the machines it runs."),
    ("leases", "Leases", "How long a leased machine stays, without activity and in all."),
    ("paired", "Paired computers", "The defaults for every computer paired with this one; Lab sets them per "
                                   "computer. This computer's own user is limited by memory only."),
    ("agents", "AI agents", "What an AI agent working through wjtest may start on its own."),
    ("cleanup", "Clean-up", "What's kept, and for how long."),
    ("policy", "Policies", "What reaches this computer itself from other computers and browsers."),
    ("guests", "Machines' sign-in", "The account wjtest's VMs sign in as is tester. Its password applies from each machine's "
                                    "next setup (Update setup: minutes, not a new install); a machine's page can choose its own."),
    ("engines", "Engines", "This computer only: not offered to the computers paired with it. Off: nothing starts on "
                           "it, from here or elsewhere. Each engine's page has these as switches beside its title."),
)


def _engine(eid: str, label: str, what: str, mac: bool = False) -> Setting:
    return Setting("engines", eid, "engines", label, what, kind="choice",
                   default=lambda: config.engine_default(eid),
                   choices=(("on", "On"), ("local", "This computer only"), ("off", "Off")), local=True,
                   shown=(lambda: hostos.MACOS) if mac else None)


def _ram_gib() -> float:
    return hostos.mem_total_mb() / 1024


@dataclass(frozen=True)
class Setting:
    table: str
    key: str
    group: str
    label: str
    help: str
    kind: str = "number"                       # number | choice | switch
    default: Any = None                        # stored units, or a callable giving them
    unit: str = ""
    scale: float = 1                           # stored = shown * scale
    low: float | None = None                   # shown units
    high: float | Callable[[], float] | None = None
    step: float = 1
    whole: bool = True                         # stored as an integer
    choices: tuple[tuple[Any, str], ...] = ()  # (stored value, label)
    zero: str = ""                             # what 0 means ("no limit", "never")
    local: bool = False                        # only the node's own user changes it
    shown: Callable[[], bool] | None = None    # where it applies (macOS slots: a Mac)

    @property
    def id(self) -> str:
        return f"{self.table}.{self.key}"

    def stored_default(self):
        return self.default() if callable(self.default) else self.default

    def raw(self):
        """What config.toml says, or None."""
        return config.settings(self.table).get(self.key)

    def value(self):
        """What applies now, stored units: config.toml's, or the default."""
        v = self.raw()
        return self.stored_default() if v is None else v

    def show(self, v):
        if v is None or self.kind != "number":
            return v
        try:
            x = float(v) / self.scale
        except (TypeError, ValueError):
            return None
        x = round(x, 2)
        return int(x) if x == int(x) else x

    def top(self) -> float | None:
        return self.high() if callable(self.high) else self.high

    def parse(self, v):
        """A value as shown (from the UI or the CLI) as stored; ValueError says why not."""
        if v is None:
            return None
        if self.kind == "switch":
            if isinstance(v, str):
                if v.lower() in ("on", "true", "yes", "1"):
                    return True
                if v.lower() in ("off", "false", "no", "0"):
                    return False
                raise ValueError(f"{self.label}: on or off")
            return bool(v)
        if self.kind == "choice":
            for stored, label in self.choices:
                if v == stored or str(v).lower() in (str(stored).lower(), label.lower()):
                    return stored
            raise ValueError(f"{self.label}: one of " + ", ".join(str(s) for s, _ in self.choices))
        try:
            x = float(v)
        except (TypeError, ValueError):
            raise ValueError(f"{self.label}: a number") from None
        if math.isnan(x) or math.isinf(x):
            raise ValueError(f"{self.label}: a number")
        top = self.top()
        if self.low is not None and x < self.low and not (self.zero and x == 0):
            least = f"at least {self.show(self.low * self.scale)} {self.unit}".rstrip()
            raise ValueError(f"{self.label}: " + (f"0 ({self.zero}), or {least}" if self.zero else least))
        if top is not None and x > top:
            raise ValueError(f"{self.label}: at most {self.show(top * self.scale)} {self.unit}".rstrip())
        stored = x * self.scale
        return int(round(stored)) if self.whole else round(stored, 3)

    def to_dict(self) -> dict:
        return {"key": self.id, "group": self.group, "label": self.label, "help": self.help, "kind": self.kind,
                "unit": self.unit, "low": self.low, "high": self.top(), "step": self.step,
                "choices": [[s, label] for s, label in self.choices], "zero": self.zero, "local": self.local,
                "value": self.show(self.raw()), "default": self.show(self.stored_default())}


MIN, HOUR, DAY = 60, 3600, 86400

SETTINGS: tuple[Setting, ...] = (
    # ---- capacity
    Setting("node", "capacity_mb", "capacity", "Memory for machines",
            "VMs and containers share it. A lease that doesn't fit waits until one ends.",
            default=lambda: hostos.mem_total_mb() * 3 // 4 // 512 * 512, unit="GiB", scale=1024, low=1, high=_ram_gib, step=0.5),
    Setting("node", "macos_slots", "capacity", "macOS VMs at once",
            "Apple's licence allows two per Mac; the rest wait their turn.", default=2, low=1, high=2,
            shown=lambda: hostos.MACOS),
    Setting("host", "builds", "capacity", "Image builds at once",
            "Each takes CPU, disk and often a VM's memory; the rest wait their turn.", default=2, unit="builds",
            low=1, high=16),
    Setting("node", "vm_display", "capacity", "Display of headless VMs",
            "How VMs without a window draw their screen. None suits a computer without a GPU.",
            kind="choice", default="egl-headless", choices=(("egl-headless", "GPU"), ("none", "None"))),
    # ---- leases
    Setting("node", "idle_s", "leases", "End a lease after idle",
            "No activity for this long: its machine stops and the lease ends.",
            default=30 * MIN, unit="minutes", scale=MIN, low=5, high=24 * 60),
    Setting("node", "max_s", "leases", "End a lease after at most",
            "However active it is. Kept VMs have neither time.",
            default=8 * HOUR, unit="hours", scale=HOUR, low=0.5, high=7 * 24, step=0.5),
    Setting("node", "grace_s", "leases", "After losing contact",
            "How long another computer's lease stays when that computer stops answering.",
            default=10 * MIN, unit="minutes", scale=MIN, low=1, high=24 * 60),
    # ---- paired computers' defaults
    Setting("node", "per_user", "paired", "VMs at once",
            "Leased VMs each paired computer may have at the same time.", default=3, unit="VMs", low=1, high=100,
            zero="no limit"),
    Setting("node", "kept_per_user", "paired", "Kept VMs",
            "VMs kept until discarded, for computers without control.", default=3, unit="VMs", low=1, high=100,
            zero="no limit"),
    Setting("node", "kept_gb", "paired", "Kept storage",
            "Kept VMs, saved layers and disk exports together, for computers without control.", default=50, unit="GiB", low=1,
            high=100000, whole=False, zero="no limit"),
    Setting("node", "exports_s", "paired", "Keep disk exports",
            "An exported disk is deleted this long after it was made, if no one has taken it.",
            default=DAY, unit="hours", scale=HOUR, low=1, high=30 * 24, zero="until deleted"),
    # ---- AI agents
    Setting("agents", "max_vms", "agents", "VMs at once", "Leased VMs an agent may have at the same time.",
            default=3, unit="VMs", low=1, high=100, zero="none"),
    Setting("agents", "max_hours", "agents", "Hours each", "How long an agent's VM may run.",
            default=2, unit="hours", low=0.25, high=7 * 24, step=0.25, whole=False),
    Setting("agents", "max_containers", "agents", "Containers at once", "Containers an agent may run at the same time.",
            default=3, unit="containers", low=1, high=100, zero="none"),
    # ---- clean-up
    Setting("node", "keep_runs_days", "cleanup", "Keep run history",
            "Runs older than this leave the Activity list, with their logs.", default=90, unit="days", low=1,
            high=3650),
    Setting("node", "keep_runs", "cleanup", "Keep at most", "The newest runs; older ones go first.",
            default=1000, unit="runs", low=10, high=1000000),
    Setting("host", "unused_tools_days", "cleanup", "Remove unused tool layers",
            "A tool layer no name refers to, or an environment on this computer, unused this long, is removed "
            "when unused images are.", default=30,
            unit="days", low=1, high=3650, zero="never"),
    Setting("containers", "tools_max_age", "cleanup", "Rebuild tool layers older than",
            "Older ones are marked outdated, and rebuilt on their next use.", default=30, unit="days", low=1,
            high=3650, zero="never"),
    Setting("node", "start_upload_mb", "cleanup", "Largest upload",
            "A file a browser may send with Start.", default=2048, unit="GiB", scale=1024, low=0.1, high=1024,
            step=0.5),
    Setting("node", "start_uploads_total_mb", "cleanup", "All uploads together",
            "Uploads waiting on this computer, together.", default=10240, unit="GiB", scale=1024, low=0.1,
            high=4096, step=0.5),
    # ---- policies: the node's own user only
    Setting("node", "host_terminal", "policy", "Terminal on this computer",
            "A shell here, from the Running page of computers with control of this one.", kind="choice",
            default="admins", choices=(("admins", "Computers with control"), ("off", "Off")), local=True),
    Setting("node", "updates", "policy", "Updates from other computers",
            "Computers with control may send this one a new wjtest (it switches when nothing runs).",
            kind="choice", default="admins", choices=(("admins", "Allowed"), ("off", "Off")), local=True),
    Setting("node", "licences_from_others", "policy", "Licences accepted on other computers",
            "A run on this computer for a computer with control of it may use the licences accepted there; "
            "off, only those accepted here.", kind="switch", default=True, local=True),
    Setting("node", "toolsets_from_others", "policy", "Toolsets from other computers",
            "A computer with control of this one may bring its own toolsets to build an environment here "
            "(their scripts run here as this computer's user); off, only this computer's toolsets.",
            kind="switch", default=True, local=True),
    Setting("node", "status_users", "policy", "Show who's testing",
            "Other computers' desktop widgets see which computer tests here; off, only that something does.",
            kind="switch", default=True, local=True),
    Setting("ui", "session_days", "policy", "Browser sessions end after",
            "A browser signed in to this computer's UI with a code, unused this long, signs in again.",
            default=30, unit="days", low=1, high=3650, local=True),
    # ---- machines' sign-in (catalog/passwords.py: the password itself isn't in config.toml)
    Setting("guests", "password", "guests", "tester's password",
            "Keeps out people at a machine's screen or on its network; anyone who can run wjtest can still log in, with its SSH key.",
            kind="choice", default="default", choices=(("default", "tester"), ("own", "Custom"), ("random", "Random, per machine")),
            local=True),
    # ---- engines (each engine's page, beside its title)
    _engine("applevirt", "Apple Virt", "macOS VMs.", mac=True),
    _engine("qemu", "QEMU", "Linux and Windows VMs."),
    _engine("docker", "Docker", "Containers."),
    _engine("physical", "Physical", "Tests on real computers: this one, or others over SSH."),
    _engine("devices", "Devices", "Android devices on this computer: its emulators, and the phones and tablets joined to it."),
)

BY_ID = {s.id: s for s in SETTINGS}


def visible() -> list[Setting]:
    return [s for s in SETTINGS if s.shown is None or s.shown()]


def listing() -> dict:
    return {"groups": [{"key": k, "label": label, "help": h} for k, label, h in GROUPS],
            "settings": [s.to_dict() for s in visible()]}


def find(key: str) -> Setting:
    """A setting by "table.key", or by its key alone when that's unique."""
    if key in BY_ID:
        return BY_ID[key]
    hits = [s for s in SETTINGS if s.key == key]
    if len(hits) == 1:
        return hits[0]
    raise KeyError(f"no setting {key} (wjtest settings lists them)")


def write(changes: dict, *, local: bool = True) -> list[Setting]:
    """Validates every change, then writes them; None removes a key (its default again).
    ValueError: a bad value (nothing written); PermissionError: a policy, not from here."""
    todo = []
    for key, v in changes.items():
        try:
            s = find(key)
        except KeyError as e:
            raise ValueError(e.args[0]) from None
        if s.local and not local:
            raise PermissionError(f"{s.label}: changed on the computer itself")
        todo.append((s, s.parse(v)))
    for s, v in todo:
        config.set_setting(s.table, s.key, v)
    return [s for s, _ in todo]


def get(key: str):
    """What applies now (stored units)."""
    return find(key).value()


def number(key: str, default: float | None = None) -> float:
    """A number setting as it applies now, its default when config.toml's isn't one."""
    s = find(key)
    try:
        return float(s.value())
    except (TypeError, ValueError):
        return float(s.stored_default() if default is None else default)
