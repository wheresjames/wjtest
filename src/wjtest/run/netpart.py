"""The part of a network (run/networks.py) that is on one computer: its bridge and its switch, by
operations with plain arguments and results, as a group's part has them (run/grouppart.py): here,
or on another computer (POST /networks/<network>/<operation>: daemon/api/networks.py).

A part's bridge, its switch and every container on it carry the label wjtest.network=<id>; the
label wjtest.expires says until when. An id is the network's name here, and <name>.<computer> on the
other computers it is on."""

from __future__ import annotations

import shutil
import time

from .. import config, ui
from ..network import faults, switch
from . import grouppart, netvm
from .grouppart import facts, netname, run, together

SEPARATOR = "|"


def switch_name(nid: str, own: bool) -> str:
    """A group's own network belongs to the group everywhere things are listed: so does its switch."""
    return grouppart.cname(nid, "gateway") if own else f"{netname(nid)}-switch"


def _labels(nid: str, expires: float, hub: str) -> list[str]:
    all_ = {grouppart.NET_LABEL: nid, "wjtest.expires": str(int(expires)), **({"wjtest.hub": hub} if hub else {})}
    return [x for k, v in all_.items() for x in ("--label", f"{k}={v}")]


def up(e: str, nid: str, subnet: str, ip: str, domain: str, expires: float, names: list[dict], own: bool = False,
       internal: bool = False, hub: str = "", range_: str = "", copy: dict | None = None) -> dict:
    """The part's bridge and its switch, with the members' names. copy: another computer's network as it
    is (networks.take_copy)."""
    if not grouppart.ID.fullmatch(nid):
        ui.die("a network's name: small letters, digits and -")
    switch.image(e)
    r = run([e, "network", "create", "--driver", "bridge", "--subnet", subnet, *(["--internal"] if internal else []),
             *_labels(nid, expires, hub), netname(nid)])
    if r.returncode != 0:
        ui.die(f"the network could not be made: {r.stderr.strip()[-500:]}")
    switch.start(e, switch_name(nid, own), nid, netname(nid), ip, domain, internal, _labels(nid, expires, hub), names,
                 subnet, range_ or subnet)
    _keep(nid, hub, copy)
    return {}


def _keep(nid: str, hub: str, copy: dict | None) -> None:
    if copy and hub:
        from . import networks
        networks.take_copy(config.Layout(), nid, hub, copy)


def names(e: str, nid: str, names: list[dict], cards: list[dict] | None = None, hub: str = "", copy: dict | None = None) -> dict:
    """The members' names from now on: [{ip, names}]; and the VMs on the part: [{mac, ip}] (None: as they were)."""
    switch.names(e, nid, names, cards)
    _keep(nid, hub, copy)
    return {}


def vms(e: str, nid: str) -> dict:
    """{ref: running, stopped or starting} of the VMs here that are on it."""
    from . import networks
    layout = config.Layout()
    rec = networks.read_record(layout, nid) or {"members": {}}
    return {m["vm"]: netvm.state(layout, m["vm"]) if netvm.on(layout, m["vm"], nid) else "starting" for m in netvm.here(rec).values()}


def execute(e: str, nid: str, vm: str, command: str, timeout: float = 600) -> dict:
    """A command in a VM here that is on it: {rc, out}."""
    from . import networks
    layout = config.Layout()
    rec = networks.read_record(layout, nid)
    if not rec or not netvm.name_of(rec, vm) or not netvm.on(layout, vm, nid):
        ui.die(f"{vm} is not on the network")
    return netvm.execute(layout, vm, command, timeout)


def wake(e: str, nid: str) -> dict:
    """The switch started again where it is stopped (a restart of the engine stops it)."""
    switch.find(e, nid)
    return {}


def shape(e: str, nid: str, members: list[dict], hub: str = "", copy: dict | None = None) -> dict:
    """The networks of the members that run, as `net` says (network/faults.py): [{group, n, net}], or
    {container, net} for one of this computer's own that is no group's; {vm, net} for a VM, vm the
    last number of its address."""
    _keep(nid, hub, copy)
    vms, members = [x for x in members if x.get("vm")], [x for x in members if not x.get("vm")]
    for x in vms:
        switch.faults(e, nid, int(x["vm"]), faults.vm_script(x["net"], int(x["vm"])))
    if not members:
        return {}
    def container(x: dict) -> str:
        if x.get("group"):
            return grouppart.cname(x["group"] + nid[len(nid.partition(".")[0]):], grouppart.node_name(x["n"]))
        if "." in nid:
            ui.die("another computer's network has groups' nodes only here")
        return x["container"]
    want = {container(x): x["net"] for x in members}
    r = run([e, "container", "inspect", "--format", "{{.Name}}" + SEPARATOR + "{{.State.Status}}", *want])
    states = dict(line.lstrip("/").rsplit(SEPARATOR, 1) for line in r.stdout.splitlines())
    switch.image(e)
    together(lambda c: faults.apply(e, c, want[c]), [c for c in want if states.get(c) in ("running", "paused")])
    return {}


def down(e: str, nid: str) -> dict:
    """The groups on it removed, every other container disconnected, the switch and the bridge
    removed: {groups: how many, disconnected: [names]}."""
    mine = f"label={grouppart.NET_LABEL}={nid}"
    rows = [line.split(SEPARATOR) for line in run(
        [e, "ps", "-a", "--filter", mine, "--format", SEPARATOR.join(
            ("{{.Names}}", '{{.Label "wjtest.group"}}', f'{{{{.Label "{switch.LABEL}"}}}}'))]).stdout.splitlines()]
    groups = sorted({g for _, g, _ in rows if g})
    for gid in groups:
        grouppart.remove(e, gid)
    others = [n for n, g, s in rows if not g and not s]
    for n in others:
        run([e, "network", "disconnect", "-f", netname(nid), n])
    if switches := [n for n, g, s in rows if s]:
        run([e, "rm", "-f", "-v", *switches])
    for net in run([e, "network", "ls", "-q", "--filter", mine]).stdout.split():
        r = run([e, "network", "rm", net])
        if r.returncode != 0:
            ui.die(f"the network could not be removed: {r.stderr.strip()[-300:]}")
    shutil.rmtree(switch.folder(nid), ignore_errors=True)
    from . import networks
    networks.drop_copy(config.Layout(), nid)
    return {"groups": len(groups), "disconnected": others}


def gateway(e: str, nid: str, range_: str) -> list[str]:
    """The command that is the part's way to the other computers'."""
    return switch.gateway(e, nid, range_)


def listing(e: str) -> dict[str, dict]:
    """Every network with something here: {id: {expires, hub}}."""
    out: dict[str, dict] = {}
    fmt = SEPARATOR.join(f'{{{{.Label "{x}"}}}}' for x in (grouppart.NET_LABEL, "wjtest.expires", "wjtest.hub"))
    lines = run([e, "network", "ls", "--filter", f"label={grouppart.NET_LABEL}", "--format", fmt]).stdout.splitlines()
    lines += run([e, "ps", "-a", "--filter", f"label={switch.LABEL}", "--format", fmt]).stdout.splitlines()
    for line in lines:
        nid, exp, hub = line.split(SEPARATOR)
        if grouppart.ID.fullmatch(nid):
            row = out.setdefault(nid, {"expires": 0.0, "hub": ""})
            row["expires"] = max(row["expires"], float(exp) if exp.isdigit() else 0)
            row["hub"] = row["hub"] or hub
    return out


def there(e: str) -> set[str]:
    """The names of every container here."""
    return set(run([e, "ps", "-a", "--format", "{{.Names}}"]).stdout.split())


def expired(e: str) -> list[str]:
    now = time.time()
    return [nid for nid, x in listing(e).items() if x["expires"] and x["expires"] < now]


# What another computer may ask for (daemon/api/networks.py), by name.
OPS = {f.__name__: f for f in (facts, up, names, wake, shape, vms, execute, down)}
