"""Networks: containers, VMs and groups that find each other by name, whatever each one is, started,
broken, tested and removed together (`wjtest network`; docs/networks.md).

    make()                    A network, by name
    Network                   One that is up: who is on it, its faults, its links, its end
    [networks.<name>]         Groups to start on it in order, and a test across them: Definition, up()

A network is on this computer and on those its members are on: a part on each (run/netpart.py), a
bridge and a switch that answers names. wjtestd here carries the packets between the parts
(daemon/netlinks.py). A group started without a network has one of its own, of the group's name,
that ends with it.

state/networks/<name>.json says what the engine can't: the parts and their ranges, each member's name
and address, and the faults in force. A member is a group's node, a terminal's container or a run's,
or a VM, of this computer or leased on another (run/netvm.py).

Each other computer has a copy of it (Network.copy), sent with every change, by its part's id:
state/networks/<name>.<the computer it was made on>.json, with "hub". Its VMs join by the copy and are told
the names from it. Only the network's own computer changes who is on it."""

from __future__ import annotations

import contextlib
import ipaddress
import json
import os
import random
import re
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path

from .. import agents, config, ui, util
from ..host import hostos
from ..network import faults
from . import netpart, netvm, parts
from .grouppart import together
from .parts import LOCAL
from .stepping import StepFailed, Stepper, check_test

EXPIRES_S = 8 * 3600
PARTS_MAX = 15                 # /24 parts of a network's /20, the first left out
FIRST_HOST = 10                # a part's members from .10; .1 is the engine's, .2 the switch
LAST_HOST = 250
LINK_WAIT_S = 30
NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,39}")


def defined(proj) -> dict[str, dict]:
    return {k: v for k, v in (proj.section("networks") if proj else {}).items() if isinstance(v, dict)}


def check_name(name: str, what: str = "a network's name") -> str:
    if not NAME.fullmatch(name):
        ui.die(f"{what}: small letters, digits and - ({name})", ui.USAGE)
    if name == "links":
        ui.die(f"{what} can't be links")
    return name


# ---- addresses -----------------------------------------------------------------------------------

def free_range(taken: Iterable[str]) -> str:
    """A /20 that overlaps none of the ranges in use on any of the network's computers."""
    nets = [ipaddress.ip_network(t) for t in set(taken)]
    private = ["10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"]
    for big in private:
        cands = list(ipaddress.ip_network(big).subnets(new_prefix=20))
        random.shuffle(cands)                                   # two networks made at once: apart
        for c in cands:
            if not any(c.overlaps(n) for n in nets):
                return str(c)
    ui.die("no private address range is free here for the network")


def overlaps(range_: str, taken: Iterable[str]) -> bool:
    r = ipaddress.ip_network(range_)
    return any(r.overlaps(ipaddress.ip_network(t)) for t in taken)


def part_net(range_: str, k: int) -> ipaddress.IPv4Network:
    return ipaddress.ip_network((int(ipaddress.ip_network(range_).network_address) + k * 256, 24))


# ---- its record ----------------------------------------------------------------------------------------

def folder(layout: config.Layout) -> Path:
    return layout.state / "networks"


def record_file(layout: config.Layout, name: str) -> Path:
    return folder(layout) / f"{name}.json"


def read_record(layout: config.Layout, name: str) -> dict | None:
    with contextlib.suppress(OSError, ValueError):
        d = json.loads(record_file(layout, name).read_text())
        if isinstance(d, dict) and d.get("range"):
            return d
    return None


def records(layout: config.Layout, copies: bool = False) -> list[dict]:
    """The networks made here. copies: those of other computers with a part here instead."""
    d = folder(layout)
    have = [r for f in sorted(d.glob("*.json")) if (r := read_record(layout, f.stem))] if d.is_dir() else []
    return [r for r in have if bool(r.get("hub")) == copies]


@contextlib.contextmanager
def held(layout: config.Layout, name: str):
    """A network's record kept from every other command's changes."""
    f = record_file(layout, name).with_suffix(".lock")
    f.parent.mkdir(parents=True, exist_ok=True)
    try:
        lock = util.lock_file(f, wait_s=30)
    except BlockingIOError:
        raise ui.Busy(f"network {name} is being changed by another command") from None
    try:
        yield
    finally:
        lock.close()


def take_copy(layout: config.Layout, nid: str, hub: str, copy: dict) -> None:
    """Another computer's network as it is now, for its part here, and the VMs here told of it."""
    with held(layout, nid):
        old = read_record(layout, nid) or {}
        rec = {**copy, "name": nid, "hub": hub}
        if old.get("id") == rec["id"]:
            for k, m in rec["members"].items():          # which have started is known here
                was = old["members"].get(k) or {}
                if m.get("vm") and was.get("vm") == m["vm"] and was.get("ready"):
                    m["ready"] = True
        write_record(layout, rec)
        ips = [{k: m["ip"] for k, m in r.get("members", {}).items()} for r in (old, rec)]
        if ips[0] != ips[1] or old.get("id") != rec["id"]:
            Network(layout, rec).tell_vms()


def drop_copy(layout: config.Layout, nid: str) -> None:
    """The part here is gone: the copy with it, and what its VMs were told."""
    rec = read_record(layout, nid)
    if rec and rec.get("hub"):
        ended(layout, rec)


def ended(layout: config.Layout, rec: dict) -> None:
    """The record of a network, or of a part here, that is removed: gone, and what this computer's VMs were told."""
    forget(layout, rec["name"], rec["id"])
    together(lambda ref: netvm.untell(layout, ref), [m["vm"] for m in netvm.here(rec).values() if m.get("ready")])


def write_record(layout: config.Layout, rec: dict) -> None:
    f = record_file(layout, rec["name"])
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_suffix(f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(rec, indent=1))
    os.replace(tmp, f)


def forget(layout: config.Layout, name: str, rid: str = "") -> None:
    rec = read_record(layout, name)
    if rec and rid and rec["id"] != rid:
        return
    for f in (record_file(layout, name), record_file(layout, name).with_suffix(".lock")):
        f.unlink(missing_ok=True)
    agents.gone(layout, f"network:{name}")


def spans(rec: dict) -> bool:
    """Whether any of it is on another computer."""
    return any(p["at"] != LOCAL for p in rec["parts"])


class There(parts.There):
    kind = "network"


# ---- a network that is up -------------------------------------------------------------------------------

class Network(Stepper):
    """A running network, by its record (read afresh for each change: several commands may change
    the same one)."""

    def __init__(self, layout: config.Layout, rec: dict, client=None):
        self.layout, self.rec, self._client = layout, rec, client
        self._parts: dict = {}
        self._groups: dict = {}

    @property
    def name(self) -> str:
        return self.rec["name"]

    @property
    def domain(self) -> str:
        """What its members' full names end in. .test is reserved for such uses (RFC 6761)."""
        return f"{self.called}.test"

    @property
    def called(self) -> str:
        """Its name on the computer it was made on (a copy's is its part's id)."""
        return self.name.partition(".")[0]

    @property
    def spans(self) -> bool:
        return spans(self.rec)

    @property
    def client(self):
        if self._client is None:
            from ..client import Client
            self._client = Client(self.layout).ensure()
        return self._client

    def part(self, at: str):
        if at not in self._parts:
            self._parts[at] = parts.Here(self.name, netpart.OPS) if at == LOCAL else There(at, self.name, self.client)
        return self._parts[at]

    @contextlib.contextmanager
    def changing(self):
        """Its record, held while it is read, changed and written back."""
        with held(self.layout, self.name):
            self.fresh()
            yield self.rec
            write_record(self.layout, self.rec)

    def copy(self, at: str) -> dict:
        """The record as the computer `at` has it: its own members local, the others by address and name."""
        def member(m: dict) -> dict:
            mine = m["at"] == at
            keep = ("ip", "kind", "group", "n", *(("vm", "mac") if mine else ()))
            return {"at": LOCAL if mine else "hub" if m["at"] == LOCAL else m["at"], **{k: m[k] for k in keep if k in m}}
        return {**{k: self.rec[k] for k in ("id", "own", "internal", "created", "expires", "range", "faults")}, "root": "", "agent": "",
                "parts": [{"at": LOCAL, "k": p["k"]} for p in self.rec["parts"] if p["at"] == at],
                "members": {k: member(m) for k, m in self.rec["members"].items()}}

    def fresh(self) -> dict:
        rec = read_record(self.layout, self.name)
        if rec is None or rec["id"] != self.rec["id"]:
            ui.die(f"network {self.name} is no longer up")
        self.rec = rec
        return rec

    # -- who is on it ---------------------------------------------------------------------------------------
    def subnet(self, at: str) -> ipaddress.IPv4Network:
        return part_net(self.rec["range"], next(p["k"] for p in self.rec["parts"] if p["at"] == at))

    def switch_ip(self, at: str) -> str:
        return str(self.subnet(at)[2])

    def names(self) -> list[dict]:
        """What the switch answers: every member by its name, short and full; in a group's own network
        its nodes by node1, node2, ... too."""
        out = []
        for name, m in self.rec["members"].items():
            also = [f"node{m['n']}"] if self.rec["own"] and m["kind"] == "group" and m["n"] != "test" else []
            out.append({"ip": m["ip"], "names": [f"{name}.{self.domain}", name, *also]})
        return out

    def extend(self, ats: list[str], ranges: dict[str, list[str]] | None = None) -> None:
        """Its part on each of these computers, made where there is none. ranges: the ranges in use on
        them, where that is known."""
        with self.changing() as rec:
            new = [at for at in dict.fromkeys(ats) if at not in {p["at"] for p in rec["parts"]}]
            if not new:
                return
            if len(rec["parts"]) + len(new) > PARTS_MAX:
                ui.die(f"network {self.name}: at most {PARTS_MAX} computers")
            if rec["internal"] and len(rec["parts"]) + len(new) > 1:
                ui.die(f"network {self.name} has no way out, and one on several computers needs it")
            if rec["parts"]:
                for at in new:
                    used = ranges[at] if ranges and at in ranges else self.part(at).call("facts")["networks"]
                    if overlaps(rec["range"], used):
                        ui.die(f"network {self.name}: its addresses ({rec['range']}) are in use on {at}: take it down and up again "
                               "for others")
            k = max((p["k"] for p in rec["parts"]), default=0)
            fresh = [{"at": at, "k": k + i} for i, at in enumerate(new, 1)]
            rec["parts"] += fresh
            write_record(self.layout, rec)           # nothing is made before its record: it can be taken down

            def one(p: dict) -> None:
                self.part(p["at"]).call("up", subnet=str(part_net(rec["range"], p["k"])), ip=self.switch_ip(p["at"]), domain=self.domain,
                                        expires=rec["expires"], names=self.names(), own=rec["own"], internal=rec["internal"],
                                        range_=rec["range"], **({} if p["at"] == LOCAL else {"copy": self.copy(p["at"])}))
            try:
                together(one, fresh)
            except BaseException:
                rec["parts"] = [p for p in rec["parts"] if p not in fresh]
                write_record(self.layout, rec)
                for p in fresh:
                    with contextlib.suppress(Exception):
                        self.part(p["at"]).call("down")
                raise
        if self.spans:
            self.link_up()
            self.shape(list(self.rec["members"]))       # those that were there: the way to the new part

    def taken(self, names: Iterable[str], but_group: str = "") -> None:
        """Refused when one of the names is a member's (of another group than but_group)."""
        for name in names:
            m = self.rec["members"].get(name)
            if m and not (but_group and m.get("group") == but_group):
                whose = f"a node of the group {m['group']}" if m["kind"] == "group" else f"a {m['kind']}"
                ui.die(f"network {self.name} has {name} already ({whose})")

    def prune(self, rec: dict) -> bool:
        """Terminals and runs whose container is gone, VMs that are discarded and nodes whose group is no longer
        up, left out. Whether any was."""
        from . import groups
        if rec.get("hub"):
            return False                             # the computer it was made on says who is on it
        gone = [k for k, m in netvm.here(rec).items() if not netvm.on(self.layout, m["vm"], self.name)]
        gone += [k for k, over in together(lambda x: (x[0], netvm.over(self.client, x[1])), netvm.far(rec).items()) if over]
        up_ = {r["name"] for r in groups.records(self.layout) if r["network"] == self.name}
        gone += [k for k, m in rec["members"].items() if m["kind"] == "group" and m["group"] not in up_]
        mine = {k: m for k, m in rec["members"].items() if m["kind"] not in ("group", "vm")}
        e = util.engine() if mine else None
        have = netpart.there(e) if e else None
        gone += [k for k, m in mine.items() if have is not None and m["container"] not in have
                and not (m.get("pid") and hostos.pid_alive(m["pid"]))]         # pid: it is being started
        for k in gone:
            _drop(rec, k)
        return bool(gone)

    def tidy(self) -> None:
        """prune(), now."""
        with self.changing() as rec:
            if self.prune(rec):
                write_record(self.layout, rec)
                self.tell()

    def of_group(self, group: str) -> list[str]:
        return [k for k, m in self.rec["members"].items() if m.get("group") == group]

    def join(self, members: dict[str, dict], number: bool = False) -> dict[str, dict]:
        """New members, {name: {at, kind, ...}}: their rows, with the address each has. number: a name
        that is taken gets a number (the rows are by the names given then)."""
        with self.changing() as rec:
            self.prune(rec)
            out = {}
            if not number:
                self.taken(members)
            for name, m in members.items():
                check_name(name, "a name on a network")
                real, i = name, 2
                while real in rec["members"]:
                    real, i = f"{name[:36]}-{i}", i + 1
                net, used = self.subnet(m["at"]), {x["ip"] for x in rec["members"].values()}
                # In turn, one that was given back last of all: the switch's DHCP server keeps it for the VM
                # that had it for an hour, and others know it by that member's card.
                last = rec.setdefault("last", {})
                turn = sorted(range(FIRST_HOST, LAST_HOST + 1), key=lambda h: (h <= last.get(m["at"], 0), h))
                host = next((h for h in turn if str(net[h]) not in used), 0)
                last[m["at"]], ip = host, str(net[host])
                if not host:
                    ui.die(f"network {self.name}: no address is left on {'this computer' if m['at'] == LOCAL else m['at']}")
                rec["members"][real] = out[real] = {**m, "ip": ip}
            write_record(self.layout, rec)
            try:
                self.tell({m["at"] for m in members.values()})
                # An address may have been another member's: the sides of a split let its new owner through.
                self.shape([x for s in rec["faults"]["split"] for x in s])
            except BaseException:
                for name in out:
                    _drop(rec, name)
                write_record(self.layout, rec)
                raise
        return out

    def leave(self, names: Iterable[str]) -> None:
        with self.changing() as rec:
            for name in list(names):
                _drop(rec, name)
            write_record(self.layout, rec)
            self.tell()

    def tell(self, need: Iterable[str] = ()) -> None:
        """Every switch and every VM, the names as they are now. A computer whose part can't be told is said;
        an error for this one, and for those in `need`."""
        def one(p: dict) -> None:
            cards = [{"mac": m["mac"], "ip": m["ip"]} for m in self.rec["members"].values() if m["kind"] == "vm" and m["at"] == p["at"]]
            try:
                self.part(p["at"]).call("names", names=self.names(), cards=cards,
                                        **({} if p["at"] == LOCAL else {"copy": self.copy(p["at"])}))
            except (ui.Fatal, OSError) as e:
                if p["at"] == LOCAL or p["at"] in need:
                    raise
                ui.warn(f"{e}. The names there are as they were")
        together(one, self.rec["parts"])
        self.tell_vms()

    def tell_vms(self) -> None:
        """The names, into this computer's VMs that have started."""
        together(lambda ref: netvm.tell(self, ref), [m["vm"] for m in netvm.here(self.rec).values() if m.get("ready")])

    def vm_states(self) -> dict[str, str]:
        """{name: running, stopped...} of its VMs, as the computers they are on say."""
        out = {k: netvm.state(self.layout, m["vm"]) for k, m in netvm.here(self.rec).items()}
        far = netvm.far(self.rec)

        def ask(at: str) -> dict:
            try:
                got = self.part(at).call("vms")
            except (ui.Fatal, OSError):
                got = {}
            return {k: got.get(m["vm"], "unknown") for k, m in far.items() if m["at"] == at}
        for x in together(ask, sorted({m["at"] for m in far.values()})):
            out.update(x)
        return out

    def groups(self) -> dict:
        """{name: its Group} of those with nodes on it."""
        from . import groups
        for g in dict.fromkeys(m["group"] for m in self.rec["members"].values() if m["kind"] == "group"):
            if g not in self._groups and (r := groups.read_record(self.layout, g)) and r["network"] == self.name:
                self._groups[g] = groups.Group(self.layout, r, self._client)
                self._groups[g]._network = self
        return self._groups

    def words(self) -> dict[str, list[str]]:
        """What the steps may call its members: {word: [names]}."""
        return words({g: list(x.rec["names"].values()) for g, x in self.groups().items()},
                     [k for k, m in self.rec["members"].items() if m["kind"] != "group"])

    # -- faults -------------------------------------------------------------------------------------------------
    def net(self, name: str) -> dict:
        """A member's network as it should be (network/faults.py), from the faults in force."""
        f, members = self.rec["faults"], self.rec["members"]
        side = next((s for s in f["split"] if name in s), None)
        return {"route": [self.rec["range"], self.switch_ip(members[name]["at"])] if self.spans else None,
                "down": name in f["down"],
                "block": [members[x]["ip"] for s in f["split"] if s is not side for x in s if x in members] if side else [],
                "qdisc": f["net"].get(name) or {}}

    def in_force(self, name: str) -> str:
        """ "netdown, split, delay=200ms" """
        f = self.rec["faults"]
        return ", ".join([*(["netdown"] if name in f["down"] else []), *(["split"] if any(name in s for s in f["split"]) else []),
                          *[f"{k}={v}" for k, v in (f["net"].get(name) or {}).items()]])

    def shape(self, names: list[str]) -> None:
        by: dict[str, list[dict]] = {}
        for x in names:
            if m := self.rec["members"].get(x):
                who = {"group": m["group"], "n": m["n"]} if m["kind"] == "group" else \
                    {"vm": m["ip"].rsplit(".", 1)[1]} if m["kind"] == "vm" else {"container": m["container"]}
                by.setdefault(m["at"], []).append({**who, "net": self.net(x)})
        far = {m["at"] for m in netvm.far(self.rec).values()}            # a computer with VMs on it shows their faults too
        together(lambda x: self.part(x[0]).call("shape", members=x[1], **({"copy": self.copy(x[0])} if x[0] in far else {})), by.items())

    def fault(self, verb: str, nodes: list[str] = (), sides: list[list[str]] = (), net: dict | None = None) -> None:
        """netdown, netup, split, heal, net."""
        with self.changing() as rec:
            f = rec["faults"]
            if verb == "netdown":
                f["down"] = sorted({*f["down"], *nodes})
            elif verb == "netup":
                f["down"] = [n for n in f["down"] if n not in nodes]
            elif verb in ("split", "heal"):
                nodes = sorted({n for s in [*f["split"], *sides] for n in s})
                f["split"] = [list(s) for s in sides]
            elif verb == "net":
                for n in nodes:
                    f["net"].pop(n, None)
                    if net:
                        f["net"][n] = dict(net)
            if nodes:
                write_record(self.layout, rec)         # a member started meanwhile gets them too
                self.shape(list(nodes))

    # -- its groups' nodes, by their names (run/stepping.py) -----------------------------------------------------
    def label(self, n: str) -> str:
        return n

    def nodes(self) -> list[str]:
        return [k for k, m in self.rec["members"].items() if m["kind"] == "group" and m["n"] != "test"]

    def node(self, name: str) -> tuple:
        """(its group, its number)"""
        m = self.rec["members"].get(name)
        if m and m["kind"] == "group" and (g := self.groups().get(m["group"])):
            return g, m["n"]
        ui.die(f"{name} is no group's node: only its network can be changed from here")

    def placeholders(self, n: str) -> dict[str, int]:
        m = self.rec["members"].get(n) or {}
        i = m.get("n") if isinstance(m.get("n"), int) else 1
        return {"n": i, "i": i - 1}

    def by_group(self, names: Iterable[str]) -> list[tuple]:
        """[(a group, [its nodes' numbers])]"""
        out: dict[str, tuple] = {}
        for name in names:
            g, n = self.node(name)
            out.setdefault(g.name, (g, []))[1].append(n)
        return list(out.values())

    def act(self, verb: str, nodes: list[str]) -> None:
        together(lambda x: x[0].act(verb, x[1]), self.by_group(nodes))

    def wait_ready(self, nodes: Iterable[str], timeout: float | None = None, tick: Callable[[], None] | None = None) -> None:
        for g, ns in self.by_group(nodes):
            try:
                g.wait_ready(ns, timeout, tick)
            except StepFailed as e:
                raise StepFailed(re.sub(r"\bnode(\d+)(?= is not ready)", lambda m, own=g.rec["names"]: own.get(m[1], m[0]), str(e))) from None

    def execute(self, n: str, command: str, timeout: float = 600) -> dict:
        m = self.rec["members"].get(n)
        if m and m["kind"] == "vm":
            if m["at"] != LOCAL:
                return self.part(m["at"]).call("execute", vm=m["vm"], command=command, timeout=timeout)
            return netvm.execute(self.layout, m["vm"], command, timeout)
        if m and m["kind"] != "group":
            from . import grouppart
            return grouppart.execute_in(util.need_engine(), m["container"], command, timeout)
        g, k = self.node(n)
        return g.execute(k, command, timeout)

    def states(self, nodes: Iterable[str]) -> dict[str, dict]:
        """{name: its state} of the nodes that are there."""
        got = together(lambda x: (x[0], x[0].states(x[1])), self.by_group(nodes))
        return {g.rec["names"][n]: s for g, st in got for n, s in st.items()}

    def marks(self) -> dict:
        """What the commands have done to its nodes, by name (Group.marks)."""
        self.fresh()
        out: dict = {"off": {}, "touched": {}, "exited": {}}
        for g in self.groups().values():
            for what, by in g.marks().items():
                out[what].update({g.rec["names"][n]: v for n, v in by.items() if n in g.rec["names"]})
        return out

    def logs(self, nodes: Iterable[str], since: dict | None = None, tail: int = 0) -> list[tuple[int, str, str]]:
        """Group.logs, over its groups, each line under its node's name."""
        since = {} if since is None else since
        rows = []
        for g, ns in self.by_group(nodes):
            rows += [(t, g.rec["names"][who.removeprefix("node")], text) for t, who, text in g.logs(ns, since.setdefault(g.name, {}), tail)]
        return sorted(rows, key=lambda x: x[0])

    # -- between computers -------------------------------------------------------------------------------------
    def links(self) -> dict:
        """{computer: {up, lost, why}}: the ways to its parts, as wjtestd here has them."""
        return self.client.request("GET", f"/networks/links/{self.name}")["parts"] if self.spans else {}

    def link_up(self) -> None:
        self.client.request("POST", f"/networks/links/{self.name}", {})
        end = time.time() + LINK_WAIT_S
        while True:
            links = self.links()
            down = {p["at"]: links.get(p["at"]) or {"why": ""} for p in self.rec["parts"] if not (links.get(p["at"]) or {}).get("up")}
            if not down:
                return
            if time.time() > end:
                ui.die("; ".join(f"{k}: the network could not be joined ({v['why'] or 'no answer'})" for k, v in down.items()))
            time.sleep(0.1)

    def unlink(self) -> None:
        """The links between its computers ended for good: the record says so first, or wjtestd
        makes them again (daemon/netlinks.py) while the network is being removed."""
        if not self.spans:
            return
        rec = read_record(self.layout, self.name)
        if rec and rec["id"] == self.rec["id"]:
            self.rec["ending"] = True
            write_record(self.layout, {**rec, "ending": True})
        with contextlib.suppress(Exception):
            self.client.request("DELETE", f"/networks/links/{self.name}")

    # -- the end -----------------------------------------------------------------------------------------------------
    def down(self) -> None:
        """Its groups removed, what else is on it disconnected, the network removed on every computer. A
        computer that doesn't answer is said: its part goes by itself (daemon/netlinks.py)."""
        if not self.rec["own"]:
            for g in list(self.groups().values()):
                g.down(leave=False)
        self.unlink()

        def one(p: dict) -> None:
            try:
                self.part(p["at"]).call("down")
            except (ui.Fatal, OSError) as e:
                if p["at"] == LOCAL:
                    raise
                ui.warn(f"{e}. The network's part there is removed when that computer finds it alone")
        together(one, self.rec["parts"])
        ended(self.layout, self.rec)


def _drop(rec: dict, name: str) -> None:
    """A member left out of a record, and of the faults in force."""
    rec["members"].pop(name, None)
    f = rec["faults"]
    f["down"] = [x for x in f["down"] if x != name]
    f["net"].pop(name, None)
    f["split"] = [[x for x in s if x != name] for s in f["split"]]


def words(groups: dict[str, list[str]], others: Iterable[str] = ()) -> dict[str, list[str]]:
    """What steps may call the nodes of these groups, and other members: each by its name, a group
    for all of its nodes, all for everything."""
    out = {n: [n] for names in groups.values() for n in names}
    out.update({x: [x] for x in others})
    for g, names in groups.items():
        out.setdefault(g, names)
    return {**out, "all": list(dict.fromkeys(n for v in out.values() for n in v))}


# ---- finding and making one ----------------------------------------------------------------------------------

def find(layout: config.Layout, name: str) -> Network:
    rec = read_record(layout, name)
    if not rec:
        up_ = [r["name"] for r in records(layout) if not r["own"]]
        ui.die(f"no network {name} is up" + (f" (up: {', '.join(up_)})" if up_ else f" (wjtest network up {name})"))
    return Network(layout, rec)


def to_join(layout: config.Layout, name: str, agent: str = "") -> Network:
    """The network a container, a VM or a group is asked to go on. An agent's go on its own networks."""
    net, who = find(layout, name), agent or agents.current()
    if net.rec.get("hub"):
        return net                                   # asked of the computer it was made on
    if who and not agents.owns(layout, who, f"network:{name}") and not agents.allowed(layout, "others"):
        raise agents.refuse(who, "others", f"joining the network {name}, which it didn't make", layout)
    return net


def lasts() -> float:
    """How long what is made now may stay: an agent's ends with its time for containers."""
    who = agents.current()
    return min(EXPIRES_S, agents.limits()[1] * 3600) if who and not agents.allowed(config.Layout(), "keep") else EXPIRES_S


def make(layout: config.Layout, name: str, own: bool = False, internal: bool = False, root: str = "",
         ranges: dict[str, list[str]] | None = None) -> Network:
    """A network's record; its parts are made by extend(). ranges: what is in use on the computers it
    is known to go on."""
    check_name(name)
    if old := read_record(layout, name):
        ui.die(f"a network {name} is up already" + (": it is the group's of that name" if old["own"] else ""))
    e = util.need_engine()
    who = agents.current()
    taken = [x for v in (ranges or {LOCAL: netpart.facts(e, name)["networks"]}).values() for x in v]
    rec = {"id": util.run_id(), "name": name, "own": own, "internal": internal, "root": root, "agent": who, "created": time.time(),
           "expires": time.time() + lasts(), "range": free_range(taken), "parts": [], "members": {},
           "faults": {"down": [], "split": [], "net": {}}}
    if name in netpart.listing(e):                        # what one that was cut short left
        netpart.down(e, name)
    write_record(layout, rec)
    if who:
        agents.made(layout, who, f"network:{name}")
    return Network(layout, rec)


def make_here(layout: config.Layout, name: str, internal: bool = False, root: str = "") -> Network:
    """A network with its part on this computer."""
    net = make(layout, name, internal=internal, root=root)
    try:
        net.extend([LOCAL])
    except BaseException:
        forget(layout, name, net.rec["id"])
        raise
    return net


# ---- one more container of this computer's --------------------------------------------------------------------

class Seat:
    """A terminal's or a run's container on a network: its name and address from before it is
    started (args), its place in the faults once it is there (arrived), given up at its end."""

    def __init__(self, layout: config.Layout, network: str, kind: str, container: str, name: str = "", default: str = "", allowed: bool = True):
        self.net = to_join(layout, network)
        if not allowed and not self.net.rec["internal"]:
            ui.die(f"{default}'s network is off here, and {network} has a way out: it can join a network made with --internal")
        slug = re.sub(r"[^a-z0-9]+", "-", default.lower()).strip("-")[:36] or kind
        self.net.extend([LOCAL])
        got = self.net.join({name or slug: {"at": LOCAL, "kind": kind, "container": container, "pid": os.getpid()}}, number=not name)
        (self.name, self.row), = got.items()

    def args(self) -> list[str]:
        from .grouppart import joined
        return joined(self.net.name, self.row["ip"], self.net.switch_ip(LOCAL), self.net.domain)

    def arrived(self) -> None:
        with self.net.changing() as rec:
            rec["members"].get(self.name, {}).pop("pid", None)
        if self.name in self.net.rec["members"] and not faults.plain(self.net.net(self.name)):
            self.net.shape([self.name])

    def leave(self) -> None:
        """Its name free again (the network may be gone before it)."""
        with contextlib.suppress(ui.Fatal, OSError):
            self.net.leave([self.name])


# ---- [networks.<name>] ------------------------------------------------------------------------------------------

@dataclass
class Definition:
    name: str
    members: list = field(default_factory=list)            # groups.Definition, in the order they start
    internal: bool = False
    test: dict = field(default_factory=dict)
    kind = "network"

    @property
    def info(self) -> dict:
        return {"network": self.name, "groups": ", ".join(d.name for d in self.members)}


def definition(name: str, proj, testing: bool = False) -> Definition:
    """[networks.<name>], checked, with its groups; its test when testing."""
    from . import groups
    at, table, have = f"[networks.{name}]: ", defined(proj)[name], groups.defined(proj)
    members = table.get("members") or []
    if not isinstance(members, list) or not all(isinstance(x, str) for x in members):
        ui.die(f"{at}members: a list of groups", ui.USAGE)
    if len(set(members)) != len(members):
        ui.die(f"{at}members: a group is named twice", ui.USAGE)
    for m in members:
        if m not in have:
            ui.die(f"{at}members: there is no [groups.{m}]" + (f" (there is {', '.join(have)})" if have else ""), ui.USAGE)
    d = Definition(check_name(name), [groups.definition(m, {**have[m], "network": name}, f"[groups.{m}]") for m in members],
                   table.get("internal") is True, table.get("test") or {})
    names = [n for m in d.members for n in groups.names(m).values()]
    if twice := sorted({n for n in names if names.count(n) > 1}):
        ui.die(f"{at}two of its nodes would be called {twice[0]}", ui.USAGE)
    if not isinstance(d.test, dict):
        ui.die(f"{at}test: a table ([networks.{name}.test])", ui.USAGE)
    if testing and d.test:
        if not d.members:
            ui.die(f"{at}its test needs members", ui.USAGE)
        check_test(d.test, at, of(d), command=False)
    return d


def of(d: Definition) -> dict[str, list[str]]:
    """What the steps of its test may call its nodes."""
    from . import groups
    return words({m.name: list(groups.names(m).values()) for m in d.members})


def up(d: Definition, proj, root: Path, layout: config.Layout, log: Path | None = None) -> Network:
    """The network, and its groups in order, each started once the one before is ready. One of that
    name from the same folder is replaced; one that was made with a VM, and so has no folder, stays as it
    is with who is on it, and gets the groups. On a failure nothing is left of what was started. log: a
    test's, which needs a network of its own."""
    from . import groups
    old = read_record(layout, d.name)
    there = bool(old) and not old["own"] and not old["root"] and not log and old["internal"] == d.internal
    if there:
        net = to_join(layout, d.name)
        ui.log(f"on the network {d.name} that is up")
    elif old:
        if old["own"] or old["root"] != str(root):
            ui.die(f"a network {d.name} is up" + (": it is the group's of that name" if old["own"] else f" from {old['root'] or 'elsewhere'}")
                   + f" (wjtest {'group' if old['own'] else 'network'} down {d.name})")
        to_join(layout, d.name)                      # an agent replaces its own
        ui.log(f"replacing the network {d.name} that is up")
        Network(layout, old).down()
    if not there:
        net = make_here(layout, d.name, d.internal, str(root))
    try:
        for m in d.members:
            ui.log(f"group {m.name}")
            try:
                groups.up(m, proj, root, layout, log.with_name(f"install-{m.name}.log") if log else None)
            except ui.Fatal as e:
                e.args = (f"group {m.name}: {e}", *e.args[1:])
                raise
        with net.changing() as rec:
            rec["started"] = min((g.rec["started"] for g in net.groups().values()), default=time.time())
        return net
    except BaseException:
        with contextlib.suppress(Exception):
            net.fresh()
        if there:
            for g in [g for k, g in net.groups().items() if k in {m.name for m in d.members}]:
                with contextlib.suppress(Exception):
                    g.down()
            raise
        ui.log(f"removing the network {d.name}")
        with contextlib.suppress(Exception):
            net.down()
        raise


def left(layout: config.Layout, node: str, lease: str) -> None:
    """A lease on another computer has ended: its VM is on no network any more."""
    for rec in records(layout):
        if names := [k for k, m in rec["members"].items() if m["at"] == node and m.get("lease") == lease]:
            with contextlib.suppress(ui.Fatal, OSError):
                Network(layout, rec).leave(names)


# ---- clean-up by wjtestd -------------------------------------------------------------------------------------------

def expire(layout: config.Layout, e: str) -> list[str]:
    """Networks past their time removed, by their labels: this computer's, and the parts others have
    here. Their ids."""
    out = []
    for nid in netpart.expired(e):
        with contextlib.suppress(ui.Fatal):
            netpart.down(e, nid)
            out.append(nid)
    for rec in [*records(layout), *records(layout, copies=True)]:
        if rec["expires"] < time.time():
            ended(layout, rec)
            out.append(rec["name"])
    return sorted(set(out))
