"""Where a test runs: the computers it could run on, and which one a machine name lands on.

A target with a computer in front (`mac1/macos-15`, or `--node mac1`) runs there. A plain name
(`macos-15`) is placed: the candidates are this machine and the remote computers it is
enrolled on, in the preferred order ([placement] order in config.toml, `wjtest locations
order ...`; default: this machine, then the remote computers as added). Each answers
GET /placement (daemon/server.py: Daemon.placement). The first candidate where the machine
is built, runs natively (unless emulation is allowed) and can start now is chosen; if none
can start now, the first where it could run, where the lease then queues. A name that
means a different machine on another computer (another blueprint, desktop or CPU than the
first built candidate's) is never a candidate. Nothing is built automatically.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

from .. import config

LOCAL = "local"


@dataclass
class Location:
    name: str                     # "local" or a remote computer's name
    online: bool = True
    error: str = ""
    info: dict = field(default_factory=dict)       # its /placement answer

    @property
    def node(self) -> str | None:
        return None if self.name == LOCAL else self.name

    def machine(self, name: str) -> dict | None:
        return next((m for m in self.info.get("machines", []) if m.get("name") == name), None)

    def ref(self, machine: str) -> str:
        return machine if self.name == LOCAL else f"{self.name}/{machine}"


@dataclass
class Verdict:
    location: Location
    state: str                    # chosen | candidate | queue | skipped
    reason: str


def preferred_order() -> list[str]:
    order = config.settings("placement").get("order", [])
    return [str(x) for x in order] if isinstance(order, list) else []


def set_order(names: list[str]) -> None:
    config.set_setting("placement", "order", names or None)


def ordered(remote: list[str]) -> list[str]:
    """This machine and the remote computers, in the preferred order (unlisted ones after it,
    this machine first among them); names no longer known are dropped."""
    known = [LOCAL, *remote]
    pref = [n for n in preferred_order() if n in known]
    return pref + [n for n in known if n not in pref]


def locations(c, names: list[str] | None = None) -> list[Location]:
    """Every computer a test could run on, in the preferred order, each with its answer (asked
    in parallel; one that doesn't answer is listed as offline)."""
    remote = [n["name"] for n in c.request("GET", "/nodes", timeout=10)]
    q = "/placement" + ("?machine=" + ",".join(names) if names else "")

    def ask(name: str) -> Location:
        try:
            return Location(name, info=c.request("GET", (f"/nodes/{name}" if name != LOCAL else "") + q, timeout=8))
        except Exception as e:  # noqa: BLE001 (unreachable, refused, timed out: offline for this decision)
            msg = str(getattr(e, "args", [e])[-1] if getattr(e, "args", None) else e)[:160]
            if getattr(e, "status", None) == 404 or msg.startswith("404"):
                msg = ("its wjtestd predates placement queries: restart it (wjtest dev reload)" if name == LOCAL
                       else "its wjtestd predates placement queries: update wjtest there")
            return Location(name, online=False, error=msg)

    order = ordered(remote)
    with ThreadPoolExecutor(max_workers=min(8, len(order))) as pool:
        return list(pool.map(ask, order))


def identity(m: dict) -> tuple:
    return (m.get("blueprint") or m.get("name"), m.get("desktop") or "", m.get("arch") or "x86_64")


def decide(machine: str, locs: list[Location], *, emulated: bool = False) -> tuple[Location | None, list[Verdict]]:
    """Where `machine` (a plain name) would land, and why the others weren't picked."""
    verdicts: list[Verdict] = []
    first_id = None
    for loc in locs:
        m = loc.machine(machine) if loc.online else None
        if m and m.get("built") and first_id is None:
            first_id = identity(m)
    eligible: list[tuple[Location, dict]] = []
    for loc in locs:
        if not loc.online:
            verdicts.append(Verdict(loc, "skipped", f"unreachable ({loc.error})" if loc.error else "unreachable"))
            continue
        m = loc.machine(machine)
        if not m or not m.get("defined"):
            verdicts.append(Verdict(loc, "skipped", "not defined there"))
        elif not m.get("built"):
            verdicts.append(Verdict(loc, "skipped", "not built there"))
        elif first_id is not None and identity(m) != first_id:
            bp, desk, arch = identity(m)
            verdicts.append(Verdict(loc, "skipped", f"a different machine by that name ({bp}, {desk or 'no desktop'}, {arch})"))
        elif m.get("reason") in ("macOS runs on a Mac only", "a physical machine, this node's own users only",
                                 "a physical machine, this node's own users only (not shared with remote users)"):
            verdicts.append(Verdict(loc, "skipped", m["reason"]))
        elif not m.get("native") and not emulated:
            verdicts.append(Verdict(loc, "skipped", f"{m.get('arch')} would be emulated there (--emulated allows it)"))
        else:
            eligible.append((loc, m))
            verdicts.append(Verdict(loc, "candidate", "can start now" if m.get("can_start") else f"busy: {m.get('reason')}"))
    chosen = next((loc for loc, m in eligible if m.get("can_start")), None)
    if chosen is None and eligible:
        chosen = eligible[0][0]
        for v in verdicts:
            if v.location is chosen:
                v.state, v.reason = "queue", f"queues here ({v.reason.removeprefix('busy: ')}): the first in order where it runs"
    elif chosen is not None:
        for v in verdicts:
            if v.location is chosen:
                v.state, v.reason = "chosen", "the first in order where it can start now"
    return chosen, verdicts


def resolve(c, target: str, *, emulated: bool = False) -> tuple[str, list[Verdict]]:
    """The ref a plain machine name lands on (`macos-15` -> `mac1/macos-15`); raises LookupError
    with the reasons when it can't run anywhere."""
    locs = locations(c, [target])
    chosen, verdicts = decide(target, locs, emulated=emulated)
    if chosen is None:
        raise LookupError(explain(target, verdicts))
    return chosen.ref(target), verdicts


def explain(target: str, verdicts: list[Verdict]) -> str:
    lines = [f"{target}: no computer can run it"]
    lines += [f"  {v.location.name}: {v.reason}" for v in verdicts]
    lines.append("  (build it: wjtest machine add <blueprint>, here or with the computer's name in front)")
    return "\n".join(lines)


def auto_default() -> bool:
    """[placement] auto = true: plain machine names are placed without --auto."""
    return bool(config.settings("placement").get("auto"))


def place(c, layout, target: str, *, node: str | None = None, auto: bool | None = None,
          emulated: bool = False, log=None) -> str:
    """The ref a command's target means: `--node N` puts it on N (`local`: this machine), a
    target already naming its computer stays, and a plain name is placed when automatic
    placement is asked for (--auto, or [placement] auto); otherwise it stays on this machine."""
    from ..sharing import nodes
    from .. import ui
    have, machine = nodes.split(target, layout)
    if not have:
        from . import aliases
        first, sep, inst = machine.partition("/")
        machine = aliases.resolve(first, "vm") + sep + inst
        target = machine
    if node:
        if have and have != node:
            ui.die(f"{target} names its computer ({have}); --node {node} disagrees")
        if node != LOCAL:
            nodes.need(node, layout)
        return machine if node == LOCAL else f"{node}/{machine}"
    if have or not (auto if auto is not None else auto_default()):
        return target
    try:
        ref, verdicts = resolve(c, machine, emulated=emulated)
    except LookupError as e:
        ui.die(str(e))
    why = next((v.reason for v in verdicts if v.state in ("chosen", "queue")), "")
    (log or ui.log)(f"{machine} -> {ref} ({why}; wjtest where {machine} shows the others)")
    return ref
