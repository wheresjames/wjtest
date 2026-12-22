"""Groups: N instances of an application on a network, started, broken, tested and stopped together (`wjtest group`; docs/groups.md).

    [groups.cluster] in wjtest.toml, or options   Definition
    where each node goes                          place()
    install once, commit, start, wait             up()
    a running group                               Group: act, faults, exec, logs, down

A group is on this computer, or across it and the computers it has control of: a part on each
(run/grouppart.py), the same operations asked of here or there. The network, with the nodes' names,
addresses and faults, is run/networks.py's: one of the group's own, or a named one it joins.

What the engine can't say is kept in state/groups/<name>.json: where the parts are, how a node is
known to be ready and which nodes were stopped on purpose."""

from __future__ import annotations

import contextlib
import gzip
import json
import os
import re
import subprocess
import tarfile
import tempfile
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import quote

from .. import agents, config, ui, util
from . import grouppart, groupsteps, networks, parts
from . import source as sources
from .networks import EXPIRES_S, PARTS_MAX
from .parts import LOCAL
from .spec import expand
from .stepping import StepFailed, Stepper, check_test

PER_PART_MAX = 200
VERBS = (*groupsteps.ACTS, *groupsteps.NETS, "split", "heal", "net")


@dataclass
class Definition:
    name: str
    on: str
    command: str
    count: int = 1
    packages: object = None
    install: str = ""
    env: dict[str, str] = field(default_factory=dict)
    port: int = 0
    ready: str = ""
    ready_timeout: float = 60
    in_order: bool = False
    root: bool = False
    memory: str = ""
    per_computer: int = 0
    across: list[str] = field(default_factory=list)
    source: bool = True
    network: str = ""                      # "": one of its own
    test: dict = field(default_factory=dict)
    kind = "group"

    @property
    def stock(self) -> bool:
        """The image as it is, with its own command."""
        return not self.command

    @property
    def info(self) -> dict:
        return {"group": self.name, "nodes": self.count, "on": self.on}


# ---- what a group is ------------------------------------------------------------------------------

def defined(proj) -> dict[str, dict]:
    """[groups]. The network a group joins is said where it is started (--network, [networks])."""
    return {k: {x: y for x, y in v.items() if x != "network"} for k, v in (proj.section("groups") if proj else {}).items() if isinstance(v, dict)}


def check_name(name: str) -> str:
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,39}", name):
        ui.die(f"a group's name: small letters, digits and - ({name})", ui.USAGE)
    if name == "links":
        ui.die("links: a group can't have that name")
    return name


def definition(name: str, table: dict, where: str = "", testing: bool = False) -> Definition:
    """A [groups.<name>] table (with the command line's options over it), checked; its test only
    when testing (`up --count 2` is no matter of a test written for three)."""
    at = f"{where or f'group {name}'}: "

    def bad(what: str):
        ui.die(at + what, ui.USAGE)

    def whole(key: str, least: int, most: int, default: int) -> int:
        v = table.get(key, default)
        if not isinstance(v, int) or isinstance(v, bool) or not least <= v <= most:
            bad(f"{key}: a whole number from {least} to {most}, not {v!r}")
        return v
    for key in ("on", "command", "install", "ready", "memory"):
        if not isinstance(table.get(key, ""), str):
            bad(f"{key}: a string")
    on, command = table.get("on", "").strip(), table.get("command", "").strip()
    if not on:
        bad("on is missing: what the nodes run on (a container target or image:<ref>)")
    if not command:
        if not on.startswith("image:"):
            bad("command is missing: what every node runs (only on = \"image:<ref>\" can do without: it runs the image's own)")
        if odd := [k for k in ("packages", "install", "source") if table.get(k)]:
            bad(f"{' and '.join(odd)} without command: an image that runs its own command is used as it is")
    env = table.get("env") or {}
    if not isinstance(env, dict):
        bad('env: a table (env = { NODE_NAME = "Node{n}" })')
    for k in env:
        if not re.fullmatch(r"[A-Za-z_]\w*", str(k)):
            bad(f"env: {k} is not a variable's name")
    memory = table.get("memory", "")
    if memory and not re.fullmatch(r"\d+[mMgG]", memory):
        bad(f"memory: written 512M or 2G, not {memory}")
    how = table.get("start", "together")
    if how not in ("together", "in-order"):
        bad(f'start: "together" or "in-order", not {how!r}')
    across = table.get("across") or []
    across = [across] if isinstance(across, str) else [str(x) for x in across]
    if len(set(across)) != len(across):
        bad("across: a computer is named twice")
    if len(across) > PARTS_MAX:
        bad(f"across: at most {PARTS_MAX} computers")
    try:
        ready_s = groupsteps.seconds(str(table.get("ready_timeout", 60)))
    except groupsteps.StepError as e:
        bad(f"ready_timeout: {e}")
    d = Definition(name=check_name(name), on=on, command=command,
                   count=whole("count", 1, PARTS_MAX * PER_PART_MAX, 1), packages=table.get("packages"),
                   install=table.get("install", "").strip(), env={str(k): str(v) for k, v in env.items()},
                   port=whole("port", 0, 65535, 0), ready=table.get("ready", "").strip(), ready_timeout=ready_s,
                   in_order=how == "in-order", root=table.get("root") is True, memory=memory,
                   per_computer=whole("per_computer", 0, PER_PART_MAX, 0), across=across,
                   source=bool(command) and table.get("source") is not False, network=str(table.get("network") or ""), test=table.get("test") or {})
    if not isinstance(d.test, dict):
        bad("test: a table ([groups.<name>.test])")
    if testing and d.test:
        check_test(d.test, at, d.count)
    place(d)
    return d


# ---- where the nodes go ------------------------------------------------------------------------------

def place(d: Definition) -> list[dict]:
    """The parts, [{at: a computer ("local": this one), nodes: [n, ...]}]: nodes in blocks, 1 to 3
    on the first computer, 4 to 6 on the second. Refused when they don't fit."""
    where = d.across or [LOCAL]
    each = d.per_computer or -(-d.count // len(where))
    if each * len(where) < d.count:
        ui.die(f"group {d.name}: {d.count} nodes do not fit on {len(where)} computer{'s' if len(where) != 1 else ''} with at "
               f"most {each} on each: name more computers (across), or raise per_computer", ui.USAGE)
    if each > PER_PART_MAX and d.count > PER_PART_MAX:
        ui.die(f"group {d.name}: at most {PER_PART_MAX} nodes on one computer", ui.USAGE)
    out = []
    for i, at in enumerate(where):
        ns = list(range(i * each + 1, min((i + 1) * each, d.count) + 1))
        if ns:
            out.append({"at": at, "nodes": ns})
    return out


def names(d: Definition) -> dict[int, str]:
    """{n: its name on the network}: a group of one by the group's name, else app1, app2, ..."""
    return {1: d.name} if d.count == 1 else {n: f"{d.name}{n}" for n in range(1, d.count + 1)}


def called(d: Definition) -> dict[int, str]:
    """{n: what the node itself, and its peers, go by}: node1, node2, ... in a group with a network of its
    own; its name on a network it shares, where another group has a node1 too."""
    return names(d) if d.network else {n: f"node{n}" for n in range(1, d.count + 1)}


# ---- its record ----------------------------------------------------------------------------------------

def folder(layout: config.Layout) -> Path:
    return layout.state / "groups"


def record_file(layout: config.Layout, name: str) -> Path:
    return folder(layout) / f"{name}.json"


def read_record(layout: config.Layout, name: str) -> dict | None:
    with contextlib.suppress(OSError, ValueError):
        d = json.loads(record_file(layout, name).read_text())
        if isinstance(d, dict) and d.get("parts") and d.get("network"):
            return d
    return None


def records(layout: config.Layout) -> list[dict]:
    d = folder(layout)
    return [r for f in sorted(d.glob("*.json")) if (r := read_record(layout, f.stem))] if d.is_dir() else []


def write_record(layout: config.Layout, rec: dict) -> None:
    f = record_file(layout, rec["name"])
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_suffix(f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(rec, indent=1))
    os.replace(tmp, f)


# ---- one computer's part ----------------------------------------------------------------------------------

class There(parts.There):
    def send_image(self, e: str, image: str, say: Callable[[str], None]) -> str:
        """The image there, unless it is (two parts can share an engine): without the layers that
        computer has; whole when its engine doesn't take it so. The name it has there."""
        from ..client import API, DaemonError
        if there := self.call("loaded", image=image)["image"]:
            return there
        have = self.call("layers")["chains"]
        mine = json.loads(grouppart.run([e, "image", "inspect", image]).stdout)[0]["RootFS"]["Layers"]
        known = max((common(mine, c) for c in have), default=0)
        with tempfile.TemporaryDirectory(dir=scratch()) as tmp:
            whole = Path(tmp) / "image.tar"
            r = grouppart.run([e, "save", "-o", str(whole), image])
            if r.returncode != 0:
                ui.die(f"docker save: {r.stderr.strip()[-300:]}")
            for skip in dict.fromkeys((known, 0)):
                f = Path(tmp) / f"send-{skip}.gz"
                pack(whole, f, skip)
                say(f"copying the image to {self.at} ({f.stat().st_size / 1e6:.0f} MB)")
                conn, auth = self.c.connection(3600)
                try:
                    with open(f, "rb") as data:
                        conn.request("POST", API + self.path(f"image?name={quote(image, safe='')}"), body=data, headers={
                            **self.c.client_headers(), **auth, "Content-Type": "application/octet-stream",
                            "Content-Length": str(f.stat().st_size)})
                        resp = conn.getresponse()
                        text = resp.read().decode(errors="replace")
                finally:
                    conn.close()
                if resp.status < 400:
                    return json.loads(text)["image"]
                if not skip:
                    raise self.error(DaemonError(resp.status, text, resp.getheader("X-Wjtest-Code", "")))
        raise AssertionError("the whole image was sent or refused")


def scratch() -> str | None:
    """Where an image being sent is kept: with wjtest's state, not in a /tmp in memory."""
    d = config.Layout().state
    return str(d) if d.is_dir() else None


def common(a: list[str], b: list[str]) -> int:
    n = 0
    for x, y in zip(a, b, strict=False):
        if x != y:
            break
        n += 1
    return n


def pack(whole: Path, to: Path, skip: int) -> None:
    """A saved image, compressed, without the files of its first `skip` layers."""
    with tarfile.open(whole) as src:
        man = json.loads(src.extractfile("manifest.json").read())
        rest = {x for m in man for x in m["Layers"][skip:]}
        out = {x for m in man for x in m["Layers"][:skip]} - rest
        with gzip.open(to, "wb", compresslevel=1) as gz, tarfile.open(fileobj=gz, mode="w|") as dst:
            for m in src:
                if m.name not in out:
                    dst.addfile(m, src.extractfile(m) if m.isfile() else None)


# ---- a group that is up ---------------------------------------------------------------------------------------

class Group(Stepper):
    """A running group, by its record (read afresh for each change: a test's host script and a
    terminal may change the same group)."""

    def __init__(self, layout: config.Layout, rec: dict, client=None):
        self.layout, self.rec, self._client = layout, rec, client
        self._parts: dict = {}
        self._network: networks.Network | None = None

    @property
    def name(self) -> str:
        return self.rec["name"]

    @property
    def count(self) -> int:
        return self.rec["count"]

    @property
    def network(self) -> networks.Network:
        """The network it is on."""
        if self._network is None:
            rec = networks.read_record(self.layout, self.rec["network"])
            if rec is None:
                ui.die(f"the network of the group {self.name} ({self.rec['network']}) is gone: wjtest group down {self.name}")
            self._network = networks.Network(self.layout, rec, self._client)
        return self._network

    @property
    def spans(self) -> bool:
        """Whether any of it is on another computer."""
        return any(p["at"] != LOCAL for p in self.rec["parts"])

    @property
    def client(self):
        if self._client is None:
            from ..client import Client
            self._client = Client(self.layout).ensure()
        return self._client

    def part(self, at: str):
        if at not in self._parts:
            self._parts[at] = parts.Here(self.name, grouppart.OPS) if at == LOCAL else There(at, self.name, self.client)
        return self._parts[at]

    def where(self, n) -> str:
        """The computer a node (or the test's container) is on."""
        if str(n) == "test":
            return self.rec["parts"][0]["at"]
        return next(p["at"] for p in self.rec["parts"] if int(n) in p["nodes"])

    def by_part(self, nodes: Iterable) -> dict[str, list]:
        out: dict[str, list] = {}
        for n in nodes:
            out.setdefault(self.where(n), []).append(n)
        return out

    def each(self, op: str, nodes: Iterable, **kw) -> dict:
        """An operation on nodes wherever they are, at the same time; the results as one. A value
        of kw that is a function is called with a part's nodes."""
        def one(item) -> dict:
            at, ns = item
            return self.part(at).call(op, nodes=ns, **{k: v(ns) if callable(v) else v for k, v in kw.items()})
        return {k: v for r in grouppart.together(one, self.by_part(nodes).items()) for k, v in r.items()}

    def nodes(self) -> list[int]:
        return list(range(1, self.count + 1))

    def label(self, n) -> str:
        return grouppart.node_name(n)

    def placeholders(self, n) -> dict[str, int]:
        return placeholders(n)

    @contextlib.contextmanager
    def changing(self):
        """Its record, held while it is read, changed and written back."""
        f = record_file(self.layout, self.name).with_suffix(".lock")
        f.parent.mkdir(parents=True, exist_ok=True)
        try:
            lock = util.lock_file(f, wait_s=15)
        except BlockingIOError:
            raise ui.Busy(f"group {self.name} is being changed by another command") from None
        try:
            self.fresh()
            yield self.rec
            write_record(self.layout, self.rec)
        finally:
            lock.close()

    def fresh(self) -> dict:
        rec = read_record(self.layout, self.name)
        if rec is None or rec["id"] != self.rec["id"]:
            ui.die(f"group {self.name} is no longer up")
        self.rec = rec
        return rec

    # -- its network ----------------------------------------------------------------------------------
    def member(self, n) -> str:
        """A node's name on the network (the test's container: <group>-test)."""
        return f"{self.name}-test" if str(n) == "test" else self.rec["names"][str(n)]

    def nets(self, ns: list) -> dict[str, dict]:
        """The nodes' networks as they should be (network/faults.py)."""
        self.network.fresh()
        return {str(n): self.network.net(self.member(n)) for n in ns}

    def faults_in_force(self) -> dict[int, str]:
        """{n: "netdown, split, delay=200ms"} for the nodes with any."""
        self.network.fresh()
        return {n: what for n in self.nodes() if (what := self.network.in_force(self.member(n)))}

    def fault(self, verb: str, nodes: list[int] = (), sides: list[list[int]] = (), net: dict | None = None) -> None:
        """netdown, netup, split, heal, net."""
        self.network.fault(verb, [self.member(n) for n in nodes], [[self.member(n) for n in s] for s in sides], net)

    # -- its nodes -----------------------------------------------------------------------------------------
    def act(self, verb: str, nodes: list[int]) -> None:
        """stop, kill, start, pause, resume. What is stopped on purpose is written down before it
        is, so its end is never taken for a crash."""
        if verb in ("stop", "kill", "start"):
            st = self.each("state", nodes)
            with self.changing() as rec:
                for n in map(str, nodes):
                    rec["touched"][n] = rec["touched"].get(n, 0) + 1
                    if st.get(n, {}).get("state") == "exited" and n not in rec["off"]:
                        rec["exited"][n] = st[n]["exit"]
                    if verb != "start":
                        rec["off"][n] = verb
        if verb == "start":
            nets = self.nets(nodes)
            for at in self.by_part(nodes):
                self.network.part(at).call("wake")
        self.each("act", nodes, verb=verb, **({"net": lambda ns: {str(n): nets[str(n)] for n in ns}} if verb == "start" else {}))
        if verb == "start":
            with self.changing() as rec:
                for n in map(str, nodes):
                    rec["off"].pop(n, None)

    def states(self, nodes: Iterable) -> dict[str, dict]:
        return self.each("state", nodes)

    def marks(self) -> dict:
        """What the commands have done to its nodes: off (stopped on purpose), touched (how often),
        exited (with what status one had ended before a command came to it)."""
        rec = self.fresh()
        return {k: rec[k] for k in ("off", "touched", "exited")}

    def check(self, nodes: Iterable[int]) -> dict:
        ready = self.rec.get("ready")
        return self.each("check", nodes, port=self.rec.get("port") or 0,
                         ready=(lambda ns: {str(n): expand(ready, placeholders(n)) for n in ns}) if ready else None)

    def wait_ready(self, nodes: Iterable[int], timeout: float | None = None, tick: Callable[[], None] | None = None) -> None:
        """Until the nodes are ready; StepFailed says which isn't and why."""
        left = list(nodes)
        end = time.time() + (self.rec["ready_timeout"] if timeout is None else timeout)
        while left:
            got = self.check(left)
            for n in left:
                if got[str(n)]["ended"]:
                    raise StepFailed(f"node{n} is not ready: {got[str(n)]['why']}", n)
            left = [n for n in left if not got[str(n)]["ready"]]
            if left and time.time() > end:
                raise StepFailed("; ".join(f"node{n} is not ready: {got[str(n)]['why']}" for n in left), left[0])
            if tick:
                tick()
            if left:
                time.sleep(0.2)

    def execute(self, n, command: str, timeout: float = 600) -> dict:
        return self.part(self.where(n)).call("execute", node=n, command=command, timeout=timeout)

    def logs(self, nodes: Iterable, since: dict | None = None, tail: int = 0) -> list[tuple[int, str, str]]:
        """[(nanoseconds by this computer's clock, the node's name, line)] in order. since: updated
        to where each node's log is read up to."""
        since = {} if since is None else since
        got = self.each("logs", nodes, since=lambda ns: {str(n): since[str(n)] for n in ns if str(n) in since}, tail=tail)
        rows = []
        for n, lines in got.items():
            off = int(self.rec["offsets"].get(self.where(n), 0) * 1e9)
            rows += [(t - off, grouppart.node_name(n), text) for t, text in lines]
            if lines:
                since[str(n)] = lines[-1][0]
        return sorted(rows, key=lambda x: x[0])

    def links(self) -> dict:
        """The ways between its network's computers (Network.links)."""
        return self.network.links()

    # -- the end ------------------------------------------------------------------------------------------------------
    def down(self, leave: bool = True, image: Callable[[str], bool] = lambda at: True) -> None:
        """Everything of it removed, on every computer: its own network too, or its place on a named
        one (without leave: that one is ending too). A computer that doesn't answer is said: its part
        goes by itself (daemon/netlinks.py). image: whether a computer's image goes."""
        net = networks.read_record(self.layout, self.rec["network"])
        net = networks.Network(self.layout, net, self._client) if net else None

        def one(p) -> None:
            try:
                self.part(p["at"]).call("remove", image=image(p["at"]))
            except (ui.Fatal, OSError) as e:
                if p["at"] == LOCAL:
                    raise
                ui.warn(f"{e}. The group's part there is removed when that computer finds it alone")
        if net and net.rec["own"]:
            net.unlink()                               # first: a gateway in a container that goes is an error to its link
        grouppart.together(one, self.rec["parts"])
        if net and net.rec["own"]:
            net.down()
        elif net and leave:
            try:
                net.leave(net.of_group(self.name))
            except ui.Fatal as e:
                ui.warn(str(e))
        if self.rec["parts"][0]["at"] != LOCAL and image(LOCAL) and (e := util.engine()):
            grouppart.remove_images(e, self.name)
        forget(self.layout, self.name, self.rec["id"])


def placeholders(n: int) -> dict[str, int]:
    return {"n": n, "i": n - 1}


def forget(layout: config.Layout, name: str, rid: str = "") -> None:
    rec = read_record(layout, name)
    if rec and rid and rec["id"] != rid:
        return
    for f in (record_file(layout, name), record_file(layout, name).with_suffix(".lock")):
        f.unlink(missing_ok=True)
    agents.gone(layout, f"group:{name}")


def find(layout: config.Layout, name: str) -> Group:
    rec = read_record(layout, name)
    if not rec:
        up_ = [r["name"] for r in records(layout)]
        ui.die(f"no group {name} is up" + (f" (up: {', '.join(up_)})" if up_ else " (wjtest group up)"))
    return Group(layout, rec)


# ---- starting one ----------------------------------------------------------------------------------------------------

def variables(d: Definition, ips: dict[str, str], n: int) -> dict[str, str]:
    """A node's environment: wjtest's, then the group's own."""
    who = called(d)
    peers = [name + (f":{d.port}" if d.port else "") for x, name in who.items() if x != n]
    home = {} if d.stock else {"HOME": "/root" if d.root else "/home/runner", "PYTHONUNBUFFERED": "1"}
    return {**home, "WJTEST_GROUP": d.name, "WJTEST_NETWORK": d.network or d.name, "WJTEST_NODE": str(n),
            "WJTEST_NODES": str(d.count), "WJTEST_NODE_NAME": who.get(n, ""), "WJTEST_NODE_IP": ips[str(n)],
            "WJTEST_PEERS": ",".join(peers), **expand(d.env, placeholders(n))}


def stock(d: Definition) -> tuple[str, list[str]]:
    """(image, its own command) of a group without one: the image as it is, under the group's name."""
    e, ref = util.need_engine(), d.on.removeprefix("image:")
    if grouppart.run([e, "image", "inspect", ref]).returncode != 0:
        ui.log(f"getting the image {ref}")
        r = grouppart.run([e, "pull", ref])
        if r.returncode != 0:
            ui.die(f"the image {ref} could not be had: {r.stderr.strip()[-300:]}")
    conf = json.loads(grouppart.run([e, "image", "inspect", ref]).stdout)[0]["Config"]
    argv = [*(conf.get("Entrypoint") or []), *(conf.get("Cmd") or [])]
    if not argv:
        ui.die(f"the image {ref} has no command of its own: give one (command, or -- <command>)")
    if grouppart.run([e, "run", "--rm", "--network", "none", "--entrypoint", "sh", ref, "-c", "true"]).returncode != 0:
        ui.die(f"the image {ref} has no shell (sh), which holds its command back until the network is ready")
    name = f"{grouppart.REPO}/{d.name}:{util.run_id()[-6:]}"
    made = grouppart.run([e, "create", ref])
    cid = made.stdout.strip()
    try:
        # A layer of its own, empty: its label says until when the image is kept.
        r = made if made.returncode else grouppart.run([e, "commit", "--change", f"LABEL wjtest.expires={int(time.time() + EXPIRES_S)}", cid, name])
        if r.returncode != 0:
            ui.die(f"the image {ref} could not be used: {r.stderr.strip()[-300:]}")
    finally:
        if cid:
            grouppart.run([e, "rm", "-f", "-v", cid])
    return name, argv


def install(d: Definition, proj, root: Path, layout: config.Layout, log: Path) -> tuple[str, str]:
    """(image, working directory): the target's image with the packages, the source copied in and
    `install` run, as a temporary image every node starts from. The one with the packages stays, for the next
    time; without packages it holds nothing worth that, and has a name of its own, as groups are made side by side."""
    from .targets import Container
    rid = "r-" + util.run_id()[-6:]
    src = sources.from_dir(root, proj.exclude if proj else []) if d.source else sources.none()
    if d.source:
        src.check_size(yes=False)
    t = Container(d.on, proj)
    log.parent.mkdir(parents=True, exist_ok=True)
    ctx = SimpleNamespace(out=log.parent, rid=rid, sink=SimpleNamespace(note=lambda m: None), name=(proj.name if proj else root.name) + ("" if d.packages else f"-{rid}"),
                          use=f"group {d.name}" if d.packages else "", packages=d.packages,
                          setup=None, setup_files=None, sudo=False, source=src, offline=False, mount=False, cache_key="", network="", as_name="")
    try:
        t.start(ctx)
        if d.install:
            ui.log("installing")
            with open(log, "wb") as f:
                rc = subprocess.run([t.e, "exec", "-u", "0:0", "-w", t.work, "-e", "HOME=/root", t.cname, "sh", "-c", d.install],
                                    stdout=f, stderr=subprocess.STDOUT).returncode
            if rc:
                tail = "\n".join(log.read_text(errors="replace").splitlines()[-20:])
                ui.die(f"install failed with status {rc}:\n{tail}")
            t._exec(["chown", "-R", f"{t.uid}:{t.gid}", t.work])
        labels = {"wjtest.expires": str(int(time.time() + EXPIRES_S)), "wjtest.layer": "group"}
        image = f"{grouppart.REPO}/{d.name}:{rid[2:]}"
        r = grouppart.run([t.e, "commit", *[x for k, v in labels.items() for x in ("--change", f"LABEL {k}={json.dumps(v)}")],
                           t.cname, image])
        if r.returncode != 0:
            ui.die(f"the installed container could not be kept as an image: {r.stderr.strip()[-300:]}")
        return image, t.work
    finally:
        if t.cname:
            grouppart.run([t.e, "rm", "-f", t.cname])
        if t.image and not d.packages:
            grouppart.run([t.e, "rmi", t.image])


def _megabytes(text: str) -> int:
    return int(text[:-1]) * (1024 if text[-1] in "gG" else 1) if text else 0


def look(d: Definition, g: Group, layout: config.Layout) -> tuple[dict[str, dict], dict[str, float]]:
    """What each computer has, before anything is started: refused when one can't take its nodes.
    ({computer: its facts}, {computer: its clock's offset})."""
    from ..sharing import nodes as computers
    for p in g.rec["parts"]:
        if p["at"] != LOCAL and not computers.get(p["at"], layout):
            ui.die(f"across: no computer {p['at']} here (wjtest node list)")

    def one(p) -> tuple[str, dict, float]:
        part, best = g.part(p["at"]), None
        for _ in range(3 if p["at"] != LOCAL else 1):
            t0 = time.time()
            f = part.call("facts")
            t1 = time.time()
            if best is None or t1 - t0 < best[0]:
                best = (t1 - t0, f, f["now"] - (t0 + t1) / 2)
        return p["at"], best[1], best[2] if p["at"] != LOCAL else 0.0
    got = grouppart.together(one, g.rec["parts"])
    have = {at: f for at, f, _ in got}
    here = grouppart.arch()
    for p in g.rec["parts"]:
        f = have[p["at"]]
        if f["arch"] != here:
            ui.die(f"{p['at']} has another kind of processor ({f['arch']}, not {here}): the image installed here does not run there")
        need = _megabytes(d.memory) * len(p["nodes"])
        if need and f["free_mb"] is not None and need > f["free_mb"]:
            where = "this computer" if p["at"] == LOCAL else p["at"]
            ui.die(f"{len(p['nodes'])} nodes with {d.memory} each need {need} MB, and {where} has {f['free_mb']} MB free")
    return have, {at: off for at, _, off in got}


def up(d: Definition, proj, root: Path, layout: config.Layout, log: Path | None = None) -> Group:
    """Installs the project once, starts the nodes and returns the group when all are ready. A
    group of that name from the same folder is replaced. On a failure nothing is left."""
    from .. import project
    from ..containers import envs
    from ..providers.container import TARGETS, network_allowed
    project.refuse_local(proj, f"the group {d.name}")
    where = place(d)
    old = read_record(layout, d.name)
    if old and old["root"] != str(root):
        ui.die(f"a group {d.name} is up from {old['root']}: --name for another one, or wjtest group down {d.name}")
    who = agents.current()
    if old and who and not agents.owns(layout, who, f"group:{d.name}") and not agents.allowed(layout, "others"):
        raise agents.refuse(who, "others", f"replacing the group {d.name}, which it didn't start", layout)
    shared = networks.to_join(layout, d.network) if d.network else None
    if shared:
        shared.tidy()
        shared.taken(names(d).values(), but_group=d.name)
    elif (there := networks.read_record(layout, d.name)) and not there["own"]:
        ui.die(f"a network {d.name} is up, and the group's own would have that name: --network {d.name} to join it, or --name")
    # An agent's containers have less time (agents.limits): its group ends whole, with them; and none
    # outlasts the network it is on.
    until = min(time.time() + networks.lasts(), shared.rec["expires"] if shared else float("inf"))
    rec = {"id": util.run_id(), "name": d.name, "root": str(root), "project": proj.name if proj else root.name, "count": d.count,
           "on": d.on, "parts": where, "network": d.network or d.name, "names": {str(n): x for n, x in names(d).items()}, "ips": {},
           "offsets": {}, "port": d.port, "ready": d.ready, "ready_timeout": d.ready_timeout, "created": time.time(), "expires": until,
           "agent": who, "off": {}, "exited": {}, "touched": {}}
    g = Group(layout, rec)
    e = util.need_engine()
    if who:
        agents.check_group(layout, who, e, d.name, d.count)
    target = "" if d.on.startswith("image:") else envs.resolve(d.on.removeprefix("docker:"), proj).target
    closed = bool(target) and target in TARGETS and not network_allowed(target)
    if closed and g.spans:
        ui.die(f"{target}'s network is off here, and a group on several computers needs one")
    if closed and shared and not shared.rec["internal"]:
        ui.die(f"{target}'s network is off here, and {d.network} has a way out: it can join a network made with --internal")
    have, rec["offsets"] = look(d, g, layout)
    log = log or folder(layout) / f"{d.name}.log"
    argv: list[str] = []
    if d.stock:
        (image, argv), work = stock(d), ""
    else:
        image, work = install(d, proj, root, layout, log)
    net: networks.Network | None = None
    try:
        if old:
            ui.log(f"replacing the group {d.name} that is up")
            Group(layout, old).down(image=lambda at: at != LOCAL and not any(x["at"] == at for x in where))
        remove_but_image(e, d.name, image)              # the earlier group's, or what one that was cut short left
        ranges = {at: f["networks"] for at, f in have.items()}
        net = shared or networks.make(layout, d.name, own=True, internal=closed, root=str(root), ranges=ranges)
        g._network = net
        # Nothing is started before its record: a group cut short from here on can be taken down.
        rec["work"] = work
        write_record(layout, rec)
        if who:
            agents.made(layout, who, f"group:{d.name}")
        net.extend([p["at"] for p in where], ranges)
        if left := net.of_group(d.name):                 # of one that was cut short
            net.leave(left)
        rows = net.join({rec["names"][str(n)]: {"at": p["at"], "kind": "group", "group": d.name, "n": n} for p in where for n in p["nodes"]})
        rec["ips"] = {str(m["n"]): m["ip"] for m in rows.values()}
        write_record(layout, rec)
        _start(d, g, e, image, work, argv)
        return g
    except BaseException:
        ui.log(f"removing the group {d.name}")
        with contextlib.suppress(Exception):
            g.down()
        with contextlib.suppress(Exception):
            grouppart.remove(e, d.name)
        if net and net.rec["own"]:
            with contextlib.suppress(Exception):
                net.down()
            networks.forget(layout, d.name, net.rec["id"])
        forget(layout, d.name)
        raise


def remove_but_image(e: str, gid: str, image: str) -> None:
    """What is left here of a group, its new image kept."""
    grouppart.remove(e, gid, image=False)
    grouppart.remove_images(e, gid, keep=image)


def on_network(g: Group, at: str) -> dict:
    """What grouppart.start needs of the network, on a computer."""
    return {"network": g.network.name, "dns": g.network.switch_ip(at), "domain": g.network.domain}


def hosts(d: Definition, ips: dict[str, str]) -> dict[str, str]:
    """The group's own nodes, for each one's hosts file: they find each other also while they are cut off
    from the switch, and by node1, node2, ... whatever the network."""
    return {name: ips[str(n)] for n, own in called(d).items() for name in (f"node{n}", own)}


def _start(d: Definition, g: Group, e: str, image: str, work: str, argv: list[str]) -> None:
    rec, layout = g.rec, g.layout
    uid, gid_ = util.container_ids()
    user = "0:0" if d.root else "" if d.stock else f"{uid}:{gid_}"

    def one(p) -> tuple[str, str]:
        part = g.part(p["at"])
        return p["at"], part.send_image(e, image, ui.log) if isinstance(part, There) else image
    rec["images"] = dict(grouppart.together(one, rec["parts"]))
    n_ = f"{d.count} node{'s' if d.count != 1 else ''}"
    on = "" if not g.spans else " on " + ", ".join(f"{p['at']} ({len(p['nodes'])})" for p in rec["parts"])
    ui.log(f"starting {n_}{on}")
    who = called(d)

    def nodes_of(p) -> dict:
        ns = [{"n": n, "ip": rec["ips"][str(n)], "host": who[n], "env": variables(d, rec["ips"], n),
               **({"argv": argv} if d.stock else {"command": expand(d.command, placeholders(n))})} for n in p["nodes"]]
        ids = g.part(p["at"]).call("start", image=rec["images"][p["at"]], nodes=ns, hosts=hosts(d, rec["ips"]), user=user, work=work,
                                   expires=rec["expires"], memory=d.memory, net=nets[p["at"]], **on_network(g, p["at"]))
        return ids if p["at"] == LOCAL else {}
    nets = {p["at"]: g.nets(p["nodes"]) for p in rec["parts"]}
    for ids in grouppart.together(nodes_of, rec["parts"]):
        for n, cid in ids.items():
            agents.made_container(layout, rec["agent"], grouppart.cname(d.name, grouppart.node_name(n)), cid)
    rec["started"] = time.time()
    write_record(layout, rec)
    try:
        for batch in ([[n] for n in g.nodes()] if d.in_order else [g.nodes()]):
            g.each("go", batch)
            g.wait_ready(batch)
    except StepFailed as x:
        tail = "\n".join(f"  {text}" for _, _, text in g.logs([x.node], tail=25))
        ui.die(f"{x}" + (f"\nthe end of node{x.node}'s log:\n{tail}" if tail else f"\nnode{x.node} has written nothing"))


def start_test(d: Definition, g: Group, command: str) -> None:
    """The test's command in one more container on the group's network, as "test"."""
    rec, at = g.rec, g.rec["parts"][0]["at"]
    uid, gid_ = util.container_ids()
    env = {k: v for k, v in variables(d, {**rec["ips"], "0": ""}, 0).items() if k not in ("WJTEST_NODE", "WJTEST_NODE_NAME", "WJTEST_NODE_IP")
           and k not in d.env}
    env.update({k: v for k, v in d.env.items() if not re.search(r"(?<!\$)\{[ni]\}", v)})
    name = g.member("test")
    row = g.network.join({name: {"at": at, "kind": "group", "group": d.name, "n": "test"}})[name]
    g.part(at).call("start", image=rec["images"][at], nodes=[{"n": "test", "ip": row["ip"], "host": "test", "env": env, "command": command}],
                    hosts=hosts(d, rec["ips"]), user="0:0" if d.root else "" if d.stock else f"{uid}:{gid_}", work=rec["work"],
                    expires=rec["expires"], net=g.nets(["test"]), **on_network(g, at))
    g.part(at).call("go", nodes=["test"])


# ---- clean-up by wjtestd ---------------------------------------------------------------------------------------------------

def expire(layout: config.Layout, e: str) -> list[str]:
    """Groups past their time removed, by their labels: this computer's, and the parts others have
    here. Their ids."""
    now, out = time.time(), []
    for gid, x in grouppart.listing(e).items():
        if x["expires"] and x["expires"] < now:
            with contextlib.suppress(ui.Fatal):
                grouppart.remove(e, gid)
                out.append(gid)
    for rec in records(layout):
        if rec["expires"] < now:
            forget(layout, rec["name"])
            out.append(rec["name"])
    return sorted(set(out))
