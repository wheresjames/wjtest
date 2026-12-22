"""Groups: N instances of an application on a network of their own, started, broken, tested and
stopped together (`wjtest group`; docs/groups.md).

    [groups.cluster] in wjtest.toml, or options   Definition
    where each node goes                          place()
    install once, commit, start, wait             up()
    a running group                               Group: act, faults, exec, logs, down

A group is on this computer, or across it and the computers it has control of: a part on each
(run/grouppart.py), the same operations asked of here or there. wjtestd here carries the packets
between the parts (daemon/grouplinks.py).

What the engine can't say is kept in state/groups/<name>.json: where the parts are, how a node is
known to be ready, the network faults in force (a node that is started again gets them back) and
which nodes were stopped on purpose."""

from __future__ import annotations

import contextlib
import gzip
import ipaddress
import json
import os
import random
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
from . import groupsteps, grouppart
from . import source as sources
from .spec import expand

EXPIRES_S = 8 * 3600
PARTS_MAX = 15                 # /24 parts of a group's /20, the first left out
PER_PART_MAX = 200
FIRST_HOST = 10                # a part's nodes from .10; .1 the engine's, .2 the gateway, .5 the test
LOCAL = "local"
LINK_WAIT_S = 30
VERBS = (*groupsteps.ACTS, *groupsteps.NETS, "split", "heal", "net")


class StepFailed(Exception):
    """An assertion (exec, until, ready) that didn't hold."""


class Away(ui.Fatal):
    """A computer with a part of the group doesn't answer."""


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
    test: dict = field(default_factory=dict)


# ---- what a group is ------------------------------------------------------------------------------

def defined(proj) -> dict[str, dict]:
    return {k: v for k, v in (proj.section("groups") if proj else {}).items() if isinstance(v, dict)}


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
    for key in ("on", "command"):
        if not isinstance(table.get(key), str) or not table[key].strip():
            bad(f"{key} is missing: " + ("what the nodes run on (a container target or image:<ref>)" if key == "on"
                                         else "what every node runs"))
    env = table.get("env") or {}
    if not isinstance(env, dict):
        bad('env: a table (env = { NODE_NAME = "Node{n}" })')
    for k in env:
        if not re.fullmatch(r"[A-Za-z_]\w*", str(k)):
            bad(f"env: {k} is not a variable's name")
    for key in ("install", "ready", "memory"):
        if not isinstance(table.get(key, ""), str):
            bad(f"{key}: a string")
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
    d = Definition(name=check_name(name), on=table["on"].strip(), command=table["command"].strip(),
                   count=whole("count", 1, PARTS_MAX * PER_PART_MAX, 1), packages=table.get("packages"),
                   install=table.get("install", "").strip(), env={str(k): str(v) for k, v in env.items()},
                   port=whole("port", 0, 65535, 0), ready=table.get("ready", "").strip(), ready_timeout=ready_s,
                   in_order=how == "in-order", root=table.get("root") is True, memory=memory,
                   per_computer=whole("per_computer", 0, PER_PART_MAX, 0), across=across,
                   source=table.get("source") is not False, test=table.get("test") or {})
    if not isinstance(d.test, dict):
        bad("test: a table ([groups.<name>.test])")
    if testing and d.test:
        check_test(d, at)
    place(d)
    return d


def check_test(d: Definition, at: str) -> None:
    t = d.test
    if not any(t.get(k) for k in ("steps", "command", "host")):
        ui.die(f"{at}its test needs steps, command or host", ui.USAGE)
    if t.get("host") and (t.get("steps") or t.get("command")):
        ui.die(f"{at}its test has host and {'steps' if t.get('steps') else 'command'}: a host script runs alone "
               "(it can run the steps: wjtest group do)", ui.USAGE)
    try:
        groupsteps.parse(str(t.get("steps") or ""), d.count)
        groupsteps.seconds(str(t.get("timeout", "10m")))
    except groupsteps.StepError as e:
        ui.die(f"{at}its test: {e}", ui.USAGE)


# ---- where the nodes go ------------------------------------------------------------------------------

def place(d: Definition) -> list[dict]:
    """The parts, [{at: a computer ("local": this one), k, nodes: [n, ...]}]: nodes in blocks, 1 to 3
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
            out.append({"at": at, "k": i + 1, "nodes": ns})
    return out


def free_range(taken: Iterable[str]) -> str:
    """A /20 that overlaps none of the ranges in use on any of the group's computers."""
    nets = [ipaddress.ip_network(t) for t in set(taken)]
    private = ["10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"]
    for big in private:
        cands = list(ipaddress.ip_network(big).subnets(new_prefix=20))
        random.shuffle(cands)                                   # two groups starting at once: apart
        for c in cands:
            if not any(c.overlaps(n) for n in nets):
                return str(c)
    ui.die("no private address range is free here for the group's network")


def part_net(range_: str, k: int) -> ipaddress.IPv4Network:
    return ipaddress.ip_network((int(ipaddress.ip_network(range_).network_address) + k * 256, 24))


def address(range_: str, part: dict, n: int) -> str:
    return str(part_net(range_, part["k"])[FIRST_HOST + part["nodes"].index(n)])


# ---- its record ----------------------------------------------------------------------------------------

def folder(layout: config.Layout) -> Path:
    return layout.state / "groups"


def record_file(layout: config.Layout, name: str) -> Path:
    return folder(layout) / f"{name}.json"


def read_record(layout: config.Layout, name: str) -> dict | None:
    with contextlib.suppress(OSError, ValueError):
        d = json.loads(record_file(layout, name).read_text())
        if isinstance(d, dict) and d.get("parts"):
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

class Here:
    """A part on this computer."""

    def __init__(self, gid: str):
        self.at, self.gid = LOCAL, gid
        self.e = util.need_engine()

    def call(self, op: str, **kw) -> dict:
        return grouppart.OPS[op](self.e, self.gid, **kw)


class There:
    """A part on a computer this one has control of, through wjtestd here."""

    def __init__(self, at: str, name: str, client):
        self.at, self.name, self.c = at, name, client

    def path(self, op: str) -> str:
        return f"/nodes/{quote(self.at, safe='')}/groups/{self.name}/{op}"

    def call(self, op: str, **kw) -> dict:
        from ..client import DaemonError
        try:
            # As bytes: a large group's nodes are more than wjtestd takes as JSON.
            return self.c.request("POST", self.path(op), json.dumps(kw).encode(), timeout=900)
        except DaemonError as e:
            raise self.error(e) from None

    def error(self, e) -> ui.Fatal:
        text = str(e.args[0])
        if e.status == 404 and "group" not in text:
            text = "its wjtest has no groups: update it (wjtest node update)"
        if e.status == 403 and not e.code:
            text = f"{text} (a group's part on another computer needs control of it)"
        text = text.removeprefix(f"{self.at}: ")
        if e.status in (502, 504):
            return Away(f"{self.at}: {text}")
        return ui.Fatal(f"{self.at}: {text}", ui.REFUSED if e.code == "refused" else None)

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

class Group:
    """A running group, by its record (read afresh for each change: a test's host script and a
    terminal may change the same group)."""

    def __init__(self, layout: config.Layout, rec: dict, client=None):
        self.layout, self.rec, self._client = layout, rec, client
        self._parts: dict[str, Here | There] = {}

    @property
    def name(self) -> str:
        return self.rec["name"]

    @property
    def count(self) -> int:
        return self.rec["count"]

    @property
    def spans(self) -> bool:
        return len(self.rec["parts"]) > 1

    @property
    def client(self):
        if self._client is None:
            from ..client import Client
            self._client = Client(self.layout).ensure()
        return self._client

    def part(self, at: str) -> Here | There:
        if at not in self._parts:
            self._parts[at] = Here(self.name) if at == LOCAL else There(at, self.name, self.client)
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
    def net(self, n: int) -> dict:
        """A node's network as it should be (network/faults.py), from the faults in force."""
        f, ips = self.rec["faults"], self.rec["ips"]
        side = next((s for s in f["split"] if n in s), None)
        part = next(p for p in self.rec["parts"] if n in p["nodes"])
        return {"route": [self.rec["range"], str(part_net(self.rec["range"], part["k"])[2])] if self.spans else None,
                "down": n in f["down"],
                "block": [ips[str(x)] for s in f["split"] if s is not side for x in s] if side else [],
                "qdisc": f["net"].get(str(n)) or {}}

    def nets(self, ns: list) -> dict[str, dict]:
        return {str(n): self.net(int(n)) for n in ns}

    def faults_in_force(self) -> dict[int, str]:
        """{n: "netdown, split, delay=200ms"} for the nodes with any."""
        f, out = self.rec["faults"], {}
        for n in self.nodes():
            what = [*(["netdown"] if n in f["down"] else []),
                    *(["split"] if any(n in s for s in f["split"]) else []),
                    *[f"{k}={v}" for k, v in (f["net"].get(str(n)) or {}).items()]]
            if what:
                out[n] = ", ".join(what)
        return out

    def fault(self, verb: str, nodes: list[int] = (), sides: list[list[int]] = (), net: dict | None = None) -> None:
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
                    f["net"].pop(str(n), None)
                    if net:
                        f["net"][str(n)] = dict(net)
            if nodes:
                write_record(self.layout, rec)         # a node started meanwhile gets them too
                grouppart.together(lambda x: self.part(x[0]).call("shape", net=self.nets(x[1])), self.by_part(nodes).items())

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
        self.each("act", nodes, verb=verb, **({"net": self.nets} if verb == "start" else {}))
        if verb == "start":
            with self.changing() as rec:
                for n in map(str, nodes):
                    rec["off"].pop(n, None)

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
                    raise StepFailed(f"node{n} is not ready: {got[str(n)]['why']}")
            left = [n for n in left if not got[str(n)]["ready"]]
            if left and time.time() > end:
                raise StepFailed("; ".join(f"node{n} is not ready: {got[str(n)]['why']}" for n in left))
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

    def step(self, s: groupsteps.Step, show: Callable[[str, str], None] = lambda who, text: None,
             tick: Callable[[], None] | None = None) -> None:
        """One step (run/groupsteps.py). StepFailed: an assertion that didn't hold. show(node, line):
        what an exec wrote. tick: called while it waits (a test looks at its timeout there)."""
        def pause(secs: float) -> None:
            end = time.time() + secs
            while (left := end - time.time()) > 0:
                time.sleep(min(0.2, left) if tick else left)
                if tick:
                    tick()
        if s.verb == "sleep":
            pause(s.seconds)
        elif s.verb == "ready":
            self.wait_ready(s.nodes, tick=tick)
        elif s.verb in groupsteps.ACTS:
            self.act(s.verb, s.nodes)
            if s.verb == "start":
                self.wait_ready(s.nodes, tick=tick)
        elif s.verb in ("exec", "until"):
            end = time.time() + s.seconds
            for n in s.nodes:
                while True:
                    left = end - time.time()
                    r = self.execute(n, expand(s.command, placeholders(n)), max(1.0, left) if s.verb == "until" else 600)
                    late = s.verb == "exec" or time.time() >= end
                    if r["rc"] == 0 or late:
                        break
                    pause(min(0.3, max(0.0, end - time.time())))
                for line in r["out"].splitlines():
                    show(f"node{n}", line)
                if r["rc"]:
                    raise StepFailed(f"on node{n}: " + ("no end" if r.get("timeout") else f"exit status {r['rc']}")
                                     + (f" after {s.seconds:g} s of tries" if s.verb == "until" else ""))
        else:
            self.fault(s.verb, s.nodes, s.sides, s.net)

    # -- between computers -------------------------------------------------------------------------------------
    def links(self) -> dict:
        """{computer: {up, lost, why}}: the ways to its parts, as wjtestd here has them."""
        return self.client.request("GET", f"/groups/links/{self.name}")["parts"] if self.spans else {}

    def link_up(self) -> None:
        self.client.request("POST", f"/groups/links/{self.name}", {})
        end = time.time() + LINK_WAIT_S
        while True:
            down = {k: v for k, v in self.links().items() if not v["up"]}
            if not down:
                return
            if time.time() > end:
                ui.die("; ".join(f"{k}: the group's network could not be joined ({v['why'] or 'no answer'})" for k, v in down.items()))
            time.sleep(0.1)

    # -- the end ------------------------------------------------------------------------------------------------------
    def unlink(self) -> None:
        """The links between its computers ended for good: the record says so first, or wjtestd
        makes them again (daemon/grouplinks.py) while the networks are being removed."""
        if not self.spans:
            return
        rec = read_record(self.layout, self.name)
        if rec and rec["id"] == self.rec["id"]:
            self.rec["ending"] = True
            write_record(self.layout, {**rec, "ending": True})
        with contextlib.suppress(Exception):
            self.client.request("DELETE", f"/groups/links/{self.name}")

    def down(self) -> None:
        """Everything of it removed, on every computer. A computer that doesn't answer is said: its
        part goes by itself (daemon/api/groups.py)."""
        self.unlink()

        def one(p) -> None:
            try:
                self.part(p["at"]).call("remove")
            except (ui.Fatal, OSError) as e:
                if p["at"] == LOCAL:
                    raise
                ui.warn(f"{e}. The group's part there is removed when that computer finds it alone")
        grouppart.together(one, self.rec["parts"])
        if self.rec["parts"][0]["at"] != LOCAL and (e := util.engine()):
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
    peers = [f"node{x}" + (f":{d.port}" if d.port else "") for x in range(1, d.count + 1) if x != n]
    return {"HOME": "/root" if d.root else "/home/runner", "WJTEST_GROUP": d.name, "WJTEST_NODE": str(n),
            "WJTEST_NODES": str(d.count), "WJTEST_NODE_NAME": f"node{n}", "WJTEST_NODE_IP": ips[str(n)],
            "WJTEST_PEERS": ",".join(peers), "PYTHONUNBUFFERED": "1", **expand(d.env, placeholders(n))}


def install(d: Definition, proj, root: Path, layout: config.Layout, log: Path) -> tuple[str, str]:
    """(image, working directory): the target's image with the packages, the source copied in and
    `install` run, as a temporary image every node starts from."""
    from .targets import Container
    rid = "r-" + util.run_id()[-6:]
    src = sources.from_dir(root, proj.exclude if proj else []) if d.source else sources.none()
    if d.source:
        src.check_size(yes=False)
    t = Container(d.on, proj)
    log.parent.mkdir(parents=True, exist_ok=True)
    ctx = SimpleNamespace(out=log.parent, rid=rid, sink=SimpleNamespace(note=lambda m: None), name=proj.name if proj else root.name, packages=d.packages,
                          setup=None, setup_files=None, sudo=False, source=src, offline=False, mount=False, cache_key="")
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
    parts = place(d)
    old = read_record(layout, d.name)
    if old and old["root"] != str(root):
        ui.die(f"a group {d.name} is up from {old['root']}: --name for another one, or wjtest group down {d.name}")
    who = agents.current()
    if old and who and not agents.owns(layout, who, f"group:{d.name}") and not agents.allowed(layout, "others"):
        raise agents.refuse(who, "others", f"replacing the group {d.name}, which it didn't start", layout)
    # An agent's containers have less time (agents.limits): its group ends whole, with them.
    lasts = min(EXPIRES_S, agents.limits()[1] * 3600) if who and not agents.allowed(layout, "keep") else EXPIRES_S
    rec = {"id": util.run_id(), "name": d.name, "root": str(root), "project": proj.name if proj else root.name, "count": d.count,
           "on": d.on, "parts": parts, "range": "", "ips": {}, "offsets": {}, "port": d.port, "ready": d.ready,
           "ready_timeout": d.ready_timeout, "created": time.time(), "expires": time.time() + lasts,
           "agent": who, "faults": {"down": [], "split": [], "net": {}}, "off": {}, "exited": {}, "touched": {}}
    g = Group(layout, rec)
    e = util.need_engine()
    if rec["agent"]:
        agents.check_group(layout, rec["agent"], e, d.name, d.count)
    target = "" if d.on.startswith("image:") else envs.resolve(d.on.removeprefix("docker:"), proj).target
    internal = bool(target) and target in TARGETS and not network_allowed(target)
    if internal and g.spans:
        ui.die(f"{target}'s network is off here, and a group on several computers needs one")
    have, rec["offsets"] = look(d, g, layout)
    log = log or folder(layout) / f"{d.name}.log"
    image, work = install(d, proj, root, layout, log)
    try:
        if old:
            ui.log(f"replacing the group {d.name} that is up")
            stale = Group(layout, old)
            stale.unlink()
            for p in old["parts"]:
                try:
                    if p["at"] == LOCAL:
                        remove_but_image(e, d.name, image)
                    else:
                        stale.part(p["at"]).call("remove", image=not any(x["at"] == p["at"] for x in parts))
                except ui.Fatal as x:
                    ui.warn(str(x))
        else:
            remove_but_image(e, d.name, image)          # what a group that was cut short left
        # Nothing is started before its record: a group cut short from here on can be taken down.
        rec["range"] = free_range(x for f in have.values() for x in f["networks"] if not old or x != old.get("range"))
        rec["ips"] = {str(n): address(rec["range"], p, n) for p in parts for n in p["nodes"]}
        rec["work"] = work
        write_record(layout, rec)
        if rec["agent"]:
            agents.made(layout, rec["agent"], f"group:{d.name}")
        _start(d, g, e, image, work, internal)
        return g
    except BaseException:
        ui.log(f"removing the group {d.name}")
        with contextlib.suppress(Exception):
            g.down()
        with contextlib.suppress(Exception):
            grouppart.remove(e, d.name)
        forget(layout, d.name)
        raise


def remove_but_image(e: str, gid: str, image: str) -> None:
    """What is left here of a group, its new image kept."""
    grouppart.remove(e, gid, image=False)
    grouppart.remove_images(e, gid, keep=image)


def _start(d: Definition, g: Group, e: str, image: str, work: str, internal: bool) -> None:
    rec, layout = g.rec, g.layout
    hosts = {f"node{n}": ip for n, ip in rec["ips"].items()}
    uid, gid_ = util.container_ids()
    user = "0:0" if d.root else f"{uid}:{gid_}"

    def one(p) -> tuple[str, str]:
        part = g.part(p["at"])
        there = part.send_image(e, image, ui.log) if isinstance(part, There) else image
        part.call("network", subnet=str(part_net(rec["range"], p["k"])), expires=rec["expires"], internal=internal)
        return p["at"], there
    rec["images"] = dict(grouppart.together(one, rec["parts"]))
    if g.spans:
        g.link_up()
    n_ = f"{d.count} node{'s' if d.count != 1 else ''}"
    on = "" if not g.spans else " on " + ", ".join(f"{p['at']} ({len(p['nodes'])})" for p in rec["parts"])
    ui.log(f"starting {n_}{on}")

    def nodes_of(p) -> dict:
        ns = [{"n": n, "ip": rec["ips"][str(n)], "env": variables(d, rec["ips"], n), "command": expand(d.command, placeholders(n))}
              for n in p["nodes"]]
        ids = g.part(p["at"]).call("start", image=rec["images"][p["at"]], nodes=ns, hosts=hosts, user=user, work=work, expires=rec["expires"],
                                   memory=d.memory, net=g.nets(p["nodes"]))
        return ids if p["at"] == LOCAL else {}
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
        n = re.match(r"node(\d+)", str(x)).group(1)
        tail = "\n".join(f"  {text}" for _, _, text in g.logs([n], tail=25))
        ui.die(f"{x}" + (f"\nthe end of node{n}'s log:\n{tail}" if tail else f"\nnode{n} has written nothing"))


def start_test(d: Definition, g: Group, command: str) -> None:
    """The test's command in one more container on the group's network, as "test"."""
    rec, p = g.rec, g.rec["parts"][0]
    uid, gid_ = util.container_ids()
    env = {k: v for k, v in variables(d, {**rec["ips"], "0": ""}, 0).items() if k not in ("WJTEST_NODE", "WJTEST_NODE_NAME", "WJTEST_NODE_IP")
           and k not in d.env}
    env.update({k: v for k, v in d.env.items() if not re.search(r"(?<!\$)\{[ni]\}", v)})
    g.part(p["at"]).call(
        "start", image=rec["images"][p["at"]], nodes=[{"n": "test", "ip": str(part_net(rec["range"], p["k"])[5]), "env": env, "command": command}],
        hosts={f"node{n}": ip for n, ip in rec["ips"].items()}, user="0:0" if d.root else f"{uid}:{gid_}", work=rec["work"],
        expires=rec["expires"], net={"test": {"route": [rec["range"], str(part_net(rec["range"], p["k"])[2])] if g.spans else None}})
    g.part(p["at"]).call("go", nodes=["test"])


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
