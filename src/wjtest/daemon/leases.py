"""Leases: who may use which instance, for how long.

Pure logic over a clock, so it is tested without VMs. The daemon calls tick() every few
seconds and acts on what it returns (start a granted instance, stop an expired one).

- First come, first served: queued leases are granted in the order they were made, as soon
  as their target is free and the node has the memory (and a slot, for targets that have a
  limit of their own: two macOS VMs per Mac). No priorities, no preemption.
- A kept lease (a guest's default instance, `wjtest vm up`) has no idle or maximum time.
- Other leases end after idle_s without activity, after max_s at the latest (extendable
  once while nobody waits for the target), or grace_s after their holder's last heartbeat
  when the holder sends heartbeats.
"""

from __future__ import annotations

import contextvars
import itertools
import secrets
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field

# Who the request being served came from: {"origin": a terminal, a UI tab, the tray, a
# remote user; "project": the CLI's project (and branch); "command": the wjtest command typed}.
# Set per request by the daemon and stored on the jobs it submits, so the UI groups what one
# client did and says what for. Jobs the daemon starts on its own (a queued lease granted
# later, an idle stop) take their lease's, else origin "daemon".
CLIENT: contextvars.ContextVar[dict] = contextvars.ContextVar("wjtest_client", default={})  # noqa: B039 - never mutated

QUEUED, ACTIVE, RELEASED = "queued", "active", "released"

IDLE_S = 30 * 60
MAX_S = 8 * 3600
GRACE_S = 10 * 60
WARN_S = 5 * 60
PER_USER = 3
STARVE_S = 10 * 60        # a request waiting this long for memory holds back every later one that needs memory
FRESH_S = 60             # a lease granted this recently: its VM may not have taken its memory yet
STOP_S = 10 * 60          # how long a released instance's slot waits for it to stop, at most


@dataclass
class Lease:
    id: str
    target: str            # "qemu:<guest>", "container:<target>" or "host:screen" (the node's own screen)
    instance: str          # qemu: the instance name ("default" or "l-<id>"); container: ""
    user: str
    kept: bool = False
    mem_mb: int = 0
    state: str = QUEUED
    seq: int = 0           # order of the request (FIFO)
    created: float = 0.0
    granted: float | None = None
    last_active: float = 0.0
    heartbeat_at: float | None = None
    idle_s: int | None = IDLE_S
    max_s: int | None = MAX_S
    grace_s: int = GRACE_S
    extended: bool = False
    released: float | None = None
    reason: str = ""
    warned: list[str] = field(default_factory=list)
    info: dict = field(default_factory=dict)   # e.g. ssh port, display, job ids
    slot: str = ""         # a limited kind of target ("macos": at most `slots["macos"]` at once)
    waiting: str = ""      # queued: what it waits for, in words ("" once granted)

    @property
    def ref(self) -> str:
        """qemu:ubuntu-gnome/l-ab12 -> ubuntu-gnome/l-ab12; the default instance -> ubuntu-gnome."""
        kind, _, name = self.target.partition(":")
        if kind == "qemu":
            return name if self.instance == "default" else f"{name}/{self.instance}"
        if kind == "host":                 # the node's own screen (hostscreen.py)
            return f"host-{name}"
        if kind == "device":               # a device (devicelease.py): host/<serial> once it runs
            return self.info.get("ref") or (f"host/{name[6:]}" if name.startswith("phone/") else f"{name}/{self.instance}")
        return name

    @property
    def key(self) -> str:
        """What the lease holds exclusively."""
        return f"{self.target}/{self.instance}" if self.instance else f"{self.target}#{self.id}"

    def ends(self) -> dict[str, float]:
        """When each running timer ends (epoch seconds)."""
        out = {}
        if self.state != ACTIVE:
            return out
        if self.idle_s:
            out["idle"] = self.last_active + self.idle_s
        if self.max_s and self.granted:
            out["max"] = self.granted + self.max_s
        if self.heartbeat_at is not None:
            out["heartbeat"] = self.heartbeat_at + self.grace_s
        return out

    def to_dict(self, now: float | None = None) -> dict:
        d = asdict(self)
        d["ref"] = self.ref
        d["ends"] = self.ends()
        if now is not None:
            d["left_s"] = {k: max(0, int(v - now)) for k, v in d["ends"].items()}
        return d


@dataclass
class Event:
    kind: str      # granted | queued | expired | warning | released
    lease: Lease
    detail: str = ""


class LeaseError(Exception):
    pass


class Leases:
    def __init__(self, capacity_mb: int, clock: Callable[[], float] = time.time, per_user: int = PER_USER,
                 on_change: Callable[[Lease], None] | None = None, slots: dict[str, int] | None = None,
                 slot_of: Callable[[str], str] | None = None):
        self.capacity_mb = capacity_mb
        self.slots = dict(slots or {})                 # slot -> how many may be active at once
        self.slot_of = slot_of or (lambda target: "")  # a target's slot ("" for none)
        # Whether a released lease's instance still runs (it's shutting down): it keeps its slot
        # until it has stopped, or a VM granted meanwhile is one too many (VZErrorDomain 6).
        self.still_up: Callable[[Lease], bool] = lambda lease: False
        self.clock = clock
        self.per_user = per_user                       # leased VMs at once, unless request() gives a limit
        self.grace_s = GRACE_S                         # a heartbeat lease's, after its last heartbeat
        self.on_change = on_change or (lambda lease: None)
        self.agent_rule: Callable[[str, str, bool], float] | None = None    # agents.check_lease
        # Memory taken outside leases, counted in the budget (the Android devices running on this
        # computer: Daemon sets it), and the computer's free memory now (None: not checked).
        self.outside_mb: Callable[[], int] = lambda: 0
        self.free_mb: Callable[[], int | None] = lambda: None
        # How many VMs an agent has at once (agents.vm_limit): one more waits for one to end.
        self.agent_vms: Callable[[], int] | None = None
        self.all: dict[str, Lease] = {}
        self._seq = itertools.count(1)

    # ---- queries ------------------------------------------------------------------------
    def active(self) -> list[Lease]:
        return [x for x in self.all.values() if x.state == ACTIVE]

    def queued(self) -> list[Lease]:
        return sorted((x for x in self.all.values() if x.state == QUEUED), key=lambda x: x.seq)

    def current(self) -> list[Lease]:
        return sorted((x for x in self.all.values() if x.state != RELEASED), key=lambda x: x.seq)

    def leases_mb(self) -> int:
        """The memory the active leases take (each its VM's or container's size)."""
        return sum(x.mem_mb for x in self.active())

    def used_mb(self) -> int:
        """wjtest's memory in use: its leases' and what runs outside them (outside_mb)."""
        return self.leases_mb() + self.outside_mb()

    def slot_free(self, slot: str) -> bool:
        if not slot or slot not in self.slots:
            return True
        now = self.clock()
        stopping = sum(1 for x in self.all.values() if x.state == RELEASED and x.slot == slot
                       and now - (x.released or 0) < STOP_S and self.still_up(x))
        return sum(1 for x in self.active() if x.slot == slot) + stopping < self.slots[slot]

    @staticmethod
    def agent_of(lease: Lease) -> str:
        """The AI agent whose VM or Android device a lease is, or ""."""
        return (lease.info.get("client") or {}).get("agent") or "" if lease.target.startswith(("qemu:", "device:")) else ""

    def agent_full(self, agent: str) -> bool:
        if not agent or not self.agent_vms:
            return False
        return sum(1 for x in self.active() if self.agent_of(x) == agent) >= self.agent_vms()

    def holder(self, key: str) -> Lease | None:
        return next((x for x in self.active() if x.key == key), None)

    def by_ref(self, ref: str) -> Lease | None:
        """The active or queued lease on a guest/instance or container ref."""
        return next((x for x in self.current() if x.ref == ref), None)

    def forget(self, before: float) -> int:
        """Released leases released before `before` leave memory (the store keeps them for
        their history): every query here looks through all of them. The number forgotten."""
        old = [k for k, x in self.all.items() if x.state == RELEASED and (x.released or 0) < before]
        for k in old:
            del self.all[k]
        return len(old)

    def position(self, lease: Lease) -> int:
        q = [x for x in self.queued() if x.target == lease.target]
        return q.index(lease) + 1 if lease in q else 0

    # ---- changes ------------------------------------------------------------------------
    def load(self, lease: Lease) -> None:
        if not lease.slot:
            lease.slot = self.slot_of(lease.target) or ""    # leases stored before slots
        self.all[lease.id] = lease
        self._seq = itertools.count(max(lease.seq + 1, next(self._seq)))

    def request(self, target: str, user: str, *, instance: str | None = None,
                kept: bool = False, mem_mb: int = 0, idle_s: int | None = IDLE_S, max_s: int | None = MAX_S,
                grace_s: int | None = None, heartbeat: bool = False, count_limit: bool = True,
                info: dict | None = None, limit: int | None = None) -> tuple[Lease, list[Event]]:
        """limit: this user's leased VMs at once (0: none), instead of per_user."""
        now = self.clock()
        lid = "l-" + secrets.token_hex(3)
        if instance is None:
            instance = lid if target.startswith(("qemu:", "device:")) else ""
        lease = Lease(id=lid, target=target, instance=instance, user=user, kept=kept,
                      mem_mb=mem_mb, seq=next(self._seq), created=now, last_active=now,
                      idle_s=None if kept else idle_s, max_s=None if kept else max_s,
                      grace_s=self.grace_s if grace_s is None else grace_s,
                      heartbeat_at=now if heartbeat else None, info=dict(info or {}),
                      slot=self.slot_of(target) or "")
        if CLIENT.get():
            # The client that asked: the jobs that start and stop it later group with its own.
            lease.info.setdefault("client", dict(CLIENT.get()))
        # The same holder asking again for what they hold (`wjtest vm up` twice) gets it back;
        # not another process of theirs that holds it (two runs on one phone: one at a time).
        same = next((x for x in self.current() if x.key == lease.key and lease.instance), None)
        if same and same.user == user and same.info.get("pid") == lease.info.get("pid"):
            same.last_active = now
            return same, []
        # An AI agent's VMs: so many at once, for so long (agents.py).
        if CLIENT.get().get("agent") and self.agent_rule:
            most = self.agent_rule(CLIENT.get()["agent"], target, kept)
            if not kept:
                lease.max_s = min(max_s or most, most)
        # The per-user limit counts leased VM instances; kept default instances, the
        # containers of a test run and the node's own screen (host:screen) don't count.
        most = self.per_user if limit is None else limit
        if count_limit and most and not kept and target.startswith("qemu:"):
            held = sum(1 for x in self.current()
                       if x.user == user and not x.kept and x.target.startswith("qemu:"))
            if held >= most:
                raise LeaseError(f"{user} holds {most} leased VMs already (its limit here)")
        if mem_mb > self.capacity_mb:
            raise LeaseError(f"{target} needs {mem_mb} MB; this node gives {self.capacity_mb} MB to wjtest")
        self.all[lid] = lease
        events = [Event("queued", lease)]
        self.on_change(lease)
        return lease, events + self._grant()

    def touch(self, lease: Lease) -> None:
        lease.last_active = self.clock()
        lease.warned = [w for w in lease.warned if w != "idle"]
        self.on_change(lease)

    def heartbeat(self, lease: Lease) -> None:
        now = self.clock()
        lease.heartbeat_at = now
        lease.warned = [w for w in lease.warned if w != "heartbeat"]
        self.on_change(lease)

    def unbind(self, lease: Lease) -> None:
        """No longer ended with its holder's hold (a run that keeps its VM: wjtest run --keep)."""
        lease.info.pop("ends_with_hold", None)
        self.on_change(lease)

    def extend(self, lease: Lease) -> None:
        if lease.state != ACTIVE or not lease.max_s:
            raise LeaseError(f"{lease.id} has no maximum time to extend")
        if lease.extended:
            raise LeaseError(f"{lease.id} was extended once already")
        if any(x.target == lease.target for x in self.queued()):
            raise LeaseError(f"someone is waiting for {lease.target}")
        lease.max_s += MAX_S
        lease.extended = True
        lease.warned = [w for w in lease.warned if w != "max"]
        self.on_change(lease)

    def release(self, lease: Lease, reason: str = "released") -> list[Event]:
        if lease.state == RELEASED:
            return []
        lease.state = RELEASED
        lease.released = self.clock()
        lease.reason = reason
        self.on_change(lease)
        return [Event("released", lease, reason), *self._grant()]

    def tick(self) -> list[Event]:
        """Expiries, warnings and grants due now."""
        now = self.clock()
        events: list[Event] = []
        for lease in self.active():
            ends = lease.ends()
            due = [k for k, t in ends.items() if t <= now]
            if due:
                reason = {"idle": "idle", "max": "maximum time reached",
                          "heartbeat": "holder stopped sending heartbeats"}[due[0]]
                events.append(Event("expired", lease, reason))
                events += self.release(lease, reason)
                continue
            for k, t in ends.items():
                if t - now <= WARN_S and k not in lease.warned:
                    lease.warned.append(k)
                    self.on_change(lease)
                    events.append(Event("warning", lease, f"{k} in {int(t - now)} s"))
        return events + self._grant()

    def _grant(self) -> list[Event]:
        events = []
        # First come, first served: a request waiting for memory keeps later requests for the
        # same target behind it; one waiting for a specific instance (a default instance
        # someone holds) keeps only later requests for that instance behind it. Smaller requests
        # for other targets may go first while it waits, but not for ever: once it has waited
        # STARVE_S, nothing later takes memory until it fits (a big VM isn't starved by small ones).
        now = self.clock()
        starving = False
        # The computer's free memory, less what leases granted lately (this pass's too) are
        # about to take: a VM takes its memory over its first minute.
        free = self.free_mb()
        if free is not None:
            free -= sum(x.mem_mb for x in self.active() if x.granted and now - x.granted < FRESH_S)
        waiting_targets: set[str] = set()
        waiting_keys: set[str] = set()
        waiting_slots: set[str] = set()
        waiting_agents: set[str] = set()
        for lease in self.queued():
            agent = self.agent_of(lease)
            if lease.target in waiting_targets or lease.key in waiting_keys or lease.slot in waiting_slots \
                    or agent in waiting_agents:
                continue
            if self.agent_full(agent):
                waiting_agents.add(agent)              # its VMs at the limit: this one waits, in order
                continue
            if not self.slot_free(lease.slot):
                waiting_slots.add(lease.slot)          # the slot's first in line keeps the rest behind it
                continue
            if self.holder(lease.key) is not None:
                waiting_keys.add(lease.key)
                continue
            if starving and lease.mem_mb > 0:
                continue
            used = self.used_mb()
            short = (f"wjtest's memory: {used} of {self.capacity_mb} MB in use, it needs {lease.mem_mb} MB"
                     if used + lease.mem_mb > self.capacity_mb
                     else f"the computer's free memory: {max(free, 0)} MB, it needs {lease.mem_mb} MB"
                     if free is not None and lease.mem_mb > free else "") if lease.mem_mb > 0 else ""
            if short:
                if lease.waiting != short:
                    lease.waiting = short
                    self.on_change(lease)
                waiting_targets.add(lease.target)
                if now - lease.created >= STARVE_S:
                    starving = True
                continue
            if free is not None:
                free -= lease.mem_mb
            lease.waiting = ""
            lease.state = ACTIVE
            lease.granted = self.clock()
            lease.last_active = lease.granted
            if lease.heartbeat_at is not None:
                lease.heartbeat_at = lease.granted
            self.on_change(lease)
            events.append(Event("granted", lease))
        return events
