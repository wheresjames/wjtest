"""The part of a group that is on one computer: its containers and its image, by operations with
plain arguments and results (JSON's), so the same ones run here (run/groups.py) and on another
computer (POST /groups/<group>/<operation>: daemon/api/groups.py). The network they are on is a part
of its own (run/netpart.py).

A part's containers carry the label wjtest.group=<id>, its image is wjtest-group/<id>:...; the label
wjtest.expires says until when. An id is the group's name here, and <name>.<computer> on
the computers it spans.

A node's command is its container's main process. It waits for a file in /dev/shm, which is empty
after every start, until the node's network is as it should be (network/faults.py): a node that
comes back during a partition is on its side of it before its command runs, and nodes started
together find each other's names and addresses in place."""

from __future__ import annotations

import base64
import contextlib
import ipaddress
import json
import platform
import re
import shutil
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime

from .. import ui
from ..network import faults

ID = re.compile(r"[a-z0-9][a-z0-9-]{0,39}(\.[a-z0-9][a-z0-9-]{0,39})?")
NAME = re.compile(r"node\d{1,4}|test")
REPO = "wjtest-group"            # the images of groups: wjtest-group/<id>:<token>
GO = "/dev/shm/.wjtest-go"
FMT_EXPIRES = '{{index .Config.Labels "wjtest.expires"}}'
NET_LABEL = "wjtest.network"     # on every container of a network, by its part's id
WAIT = f'while [ ! -e {GO} ]; do sleep 0.05 2>/dev/null || sleep 1; done; '
GATE = WAIT + 'exec sh -c "$0"'
GATE_ARGV = WAIT + 'exec "$@"'
SETTLED_S = 3                  # a node without port or ready is taken for ready after this long
STOP_S = 10                    # from SIGTERM to SIGKILL
WORKERS = 12                   # engine commands at once
FETCH_MAX = 64 << 20


def run(argv: list[str], **kw) -> subprocess.CompletedProcess:
    return subprocess.run(argv, capture_output=True, text=True, **kw)


def together(fn, items) -> list:
    """fn over the items side by side; the first error is raised once all have ended."""
    items = list(items)
    if len(items) < 2:
        return [fn(x) for x in items]
    with ThreadPoolExecutor(min(WORKERS, len(items))) as pool:
        return [f.result() for f in [pool.submit(fn, x) for x in items]]


def cname(gid: str, name: str) -> str:
    return f"wjtest-group-{gid}-{name}"


MEMBER = re.compile(rf"wjtest-group-({ID.pattern})-(node\d{{1,4}}|test|gateway)")


def member(name: str) -> tuple[str, str] | None:
    """(the group's id, node3 | test | gateway) of a container's name; None: not a group's."""
    m = MEMBER.fullmatch(name)
    return (m.group(1), m.group(m.lastindex)) if m else None


def entries(names) -> int:
    """How many things in use containers of these names are: a group is one, however many nodes."""
    return len({(m[0], "group") if (m := member(n)) else (n, "") for n in names})


def folded(rows: list[dict]) -> list[dict]:
    """/status's running rows with a group's containers as one, where its first was: {ref, group,
    nodes (how many), from (the computer that started it; "": this one), since}."""
    out: list[dict] = []
    groups: dict[str, dict] = {}
    for x in rows:
        m = member(x.get("container") or "")
        if not m:
            out.append(x)
            continue
        gid, part = m
        if gid not in groups:
            name, _, hub = gid.partition(".")
            groups[gid] = {"ref": name, "group": gid, "nodes": 0, "from": hub, "user": "", "since": None, "kept": False, "physical": False}
            out.append(groups[gid])
        g = groups[gid]
        g["nodes"] += part.startswith("node")
        g["since"] = min((t for t in (g["since"], x.get("since")) if t), default=None)
    return out


def netname(nid: str) -> str:
    """The engine's name of a network's part (run/netpart.py)."""
    return f"wjtest-net-{nid}"


def net_id(network: str, hub: str = "") -> str:
    """The id a network of the computer `hub` ("": this one) has here."""
    from .env import slug
    nid = f"{network}.{slug(hub)}" if hub else network
    if not ID.fullmatch(nid):
        ui.die("a network's name: small letters, digits and -")
    return nid


def joined(nid: str, ip: str, dns: str, domain: str) -> list[str]:
    """What a container is started with to be on a network: its names are asked of the switch. ndots:1:
    an image with musl looks a short name up in the network's domain only with it."""
    return ["--network", netname(nid), "--ip", ip, "--dns", dns, "--dns-search", domain, "--dns-opt", "ndots:1", "--label", f"{NET_LABEL}={nid}"]


def node_name(n) -> str:
    return "test" if str(n) == "test" else f"node{n}"


def _labels(gid: str, expires: float, hub: str = "", **more) -> list[str]:
    all_ = {"wjtest.group": gid, "wjtest.expires": str(int(expires)), **({"wjtest.hub": hub} if hub else {}), **more}
    return [x for k, v in all_.items() for x in ("--label", f"{k}={v}")]


# ---- what a computer has --------------------------------------------------------------------------

def networks(e: str) -> list[str]:
    """The IPv4 ranges in use here: the engine's networks, and this computer's routes in every
    table (a VPN's are often in one of its own)."""
    out: list[str] = []
    ids = run([e, "network", "ls", "-q"]).stdout.split()
    if ids:
        with contextlib.suppress(ValueError):
            for x in json.loads(run([e, "network", "inspect", *ids]).stdout or "[]"):
                out += [c["Subnet"] for c in (x.get("IPAM") or {}).get("Config") or [] if c.get("Subnet")]
                out += [c["subnet"] for c in x.get("subnets") or [] if c.get("subnet")]
    if shutil.which("ip"):
        for line in run(["ip", "-4", "route", "show", "table", "all"]).stdout.splitlines():
            words = line.split()
            to = words[1] if words[:1] and words[0] in ("local", "broadcast", "unreachable", "blackhole") and len(words) > 1 \
                else words[0] if words else ""
            if re.match(r"\d+\.", to):
                out.append(to if "/" in to else to + "/32")
    nets = []
    for s in out:
        with contextlib.suppress(ValueError):
            n = ipaddress.ip_network(s, strict=False)
            if n.version == 4 and n.prefixlen:
                nets.append(str(n))
    return sorted(set(nets))


def arch() -> str:
    return platform.machine().lower().replace("amd64", "x86_64").replace("arm64", "aarch64")


def facts(e: str, gid: str) -> dict:
    """What placing a group here needs to know."""
    from ..desktop import sysstat
    used_total = None
    with contextlib.suppress(Exception):
        used_total = sysstat.Sampler()._mem()
    return {"now": time.time(), "arch": arch(),
            "engine": e, "networks": networks(e), "free_mb": (used_total[1] - used_total[0]) >> 20 if used_total else None}


# ---- starting ---------------------------------------------------------------------------------------

def start(e: str, gid: str, image: str, nodes: list[dict], hosts: dict[str, str], user: str, work: str, expires: float,
          network: str, dns: str, domain: str, memory: str = "", hub: str = "", net: dict | None = None) -> dict:
    """Containers for `nodes` ({n, ip, host, env, command}) on the network, their commands not let go
    yet (go()): {n: container id}. A node with argv in place of command runs that as the image has
    it: as its first process, and with user and work "" as the image's own user in its own folder."""
    nid = net_id(network, hub)
    if not all(NAME.fullmatch(node_name(x["n"])) for x in nodes):
        ui.die("a group's node has a number")
    if any(not faults.plain((net or {}).get(str(x["n"]))) for x in nodes):
        faults.image(e)

    def one(x: dict) -> tuple[str, str]:
        name = node_name(x["n"])
        own, host = "argv" in x, x["host"]
        argv = [e, "run", "-d", *([] if own else ["--init"]), "--name", cname(gid, name), "--hostname", host,
                *joined(nid, x["ip"], dns, domain), *[a for k, v in hosts.items() if k != host for a in ("--add-host", f"{k}:{v}")],
                *_labels(gid, expires, hub, **{"wjtest.node": str(x["n"])}), "--shm-size=512m",
                *(["--memory", memory] if memory else []), *(["--user", user] if user else []), *(["--workdir", work] if work else []),
                *[a for k, v in x["env"].items() for a in ("-e", f"{k}={v}")],
                "--entrypoint", "sh", image, "-c", *([GATE_ARGV, "sh", *x["argv"]] if own else [GATE, x["command"]])]
        r = run(argv)
        if r.returncode != 0:
            ui.die(f"{name} could not be started: {r.stderr.strip()[-500:]}")
        if not faults.plain(d := (net or {}).get(str(x["n"]))):
            faults.apply(e, cname(gid, name), d)
        return str(x["n"]), r.stdout.strip()
    return dict(together(one, nodes))


def go(e: str, gid: str, nodes: list) -> dict:
    """Lets the nodes' commands start."""
    def one(n) -> None:
        r = run([e, "exec", "-u", "0:0", cname(gid, node_name(n)), "sh", "-c", f": >{GO}"])
        if r.returncode != 0:
            ui.die(f"{node_name(n)}: {r.stderr.strip()[-300:]}")
    together(one, nodes)
    return {}


# ---- the image ----------------------------------------------------------------------------------------

def layers(e: str, gid: str) -> dict:
    """The chains of layers of the images here, as [diff id, ...] each: what an image sent here
    can leave out."""
    ids = sorted(set(run([e, "images", "-q", "--no-trunc"]).stdout.split()))
    out = []
    if ids:
        with contextlib.suppress(ValueError):
            for x in json.loads(run([e, "image", "inspect", *ids]).stdout or "[]"):
                out.append((x.get("RootFS") or {}).get("Layers") or [])
    return {"ids": ids, "chains": out}


def loaded(e: str, gid: str, image: str) -> dict:
    """The name an image has here ("": it isn't here). An image from another engine goes by its
    name: engines give one image different ids, and a registry in front of its name."""
    for name in (image, f"localhost/{image}", f"docker.io/library/{image}"):
        if run([e, "image", "inspect", name]).returncode == 0:
            return {"image": name}
    return {"image": ""}


def adopt(e: str, gid: str, image: str) -> dict:
    """An image that was just loaded, as the part's own. A container is made of it, not started: an
    engine may take an image whose layers aren't all there."""
    name = loaded(e, gid, image)["image"]
    if not name:
        ui.die("the engine took the image but doesn't have it")
    mine = f"{REPO}/{gid}:{image.rpartition(':')[2]}"
    probe = run([e, "create", "--entrypoint", "sh", name])
    if probe.returncode == 0:
        run([e, "rm", "-f", probe.stdout.strip().splitlines()[-1]])
        run([e, "tag", name, mine])
        remove_images(e, gid, keep=mine)
    run([e, "rmi", name])
    if probe.returncode != 0:
        ui.die(f"the image can't be used: {probe.stderr.strip()[-300:]}")
    return {"image": mine}


# ---- a running part --------------------------------------------------------------------------------------

def _inspect(e: str, gid: str, nodes: list | None = None) -> list[dict]:
    if nodes is not None:
        names = [cname(gid, node_name(n)) for n in nodes]
    else:
        names = run([e, "ps", "-aq", "--filter", f"label=wjtest.group={gid}", "--filter", "label=wjtest.node"]).stdout.split()
    if not names:
        return []
    r = run([e, "container", "inspect", *names])
    try:
        return json.loads(r.stdout or "[]")
    except ValueError:
        return []


def when(text: str) -> int:
    """An RFC 3339 time as nanoseconds (0: none)."""
    m = re.fullmatch(r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(?:\.(\d{1,9}))?\d*(Z|[+-]\d\d:?\d\d)?", text.strip().replace(" ", "T", 1))
    if not m or m.group(1).startswith("0001"):
        return 0
    zone = (m.group(3) or "Z").replace("Z", "+00:00")
    return int(datetime.fromisoformat(m.group(1) + zone).timestamp()) * 10**9 + int((m.group(2) or "0").ljust(9, "0"))


def state(e: str, gid: str, nodes: list | None = None) -> dict:
    """{n: {state: running | paused | exited | ..., exit, oom, ip, container}}, the test's container as "test"."""
    out = {}
    for x in _inspect(e, gid, nodes):
        s = x.get("State") or {}
        nets = (x.get("NetworkSettings") or {}).get("Networks") or {}
        out[(x["Config"].get("Labels") or {}).get("wjtest.node", "?")] = {
            "state": "paused" if s.get("Paused") else str(s.get("Status") or "?"), "exit": s.get("ExitCode"),
            "oom": bool(s.get("OOMKilled")), "container": str(x.get("Name") or "").lstrip("/"),
            "ip": next((v.get("IPAddress", "") for v in nets.values()), "")}
    return out


LOOPBACK = ("0100007F", "00000000000000000000000001000000", "0000000000000000FFFF00000100007F")


def listening(text: str, port: int) -> str:
    """What /proc/net/tcp, tcp6, udp and udp6 say of a port: "yes", "loopback" (on 127.0.0.1 or ::1
    only) or ""."""
    found = ""
    for line in text.splitlines():
        w = line.split()
        if len(w) < 4 or w[3] not in ("0A", "07") or ":" not in w[1]:
            continue
        addr, _, p = w[1].partition(":")
        if int(p, 16) != port:
            continue
        if addr not in LOOPBACK:
            return "yes"
        found = "loopback"
    return found


def check(e: str, gid: str, nodes: list, port: int = 0, ready: dict | None = None) -> dict:
    """{n: {ready, ended, why}}: each node now. ready: {n: a command that says so}; else the port;
    else a process that has survived 3 seconds."""
    st = state(e, gid, nodes)

    def one(n) -> tuple[str, dict]:
        s = st.get(str(n))
        if s is None:
            return str(n), {"ready": False, "ended": True, "why": "it is gone"}
        if s["state"] in ("exited", "dead"):
            why = f"it exited with status {s['exit']}" + (" (out of memory)" if s["oom"] else "")
            return str(n), {"ready": False, "ended": True, "why": why}
        if s["state"] != "running":
            return str(n), {"ready": False, "ended": False, "why": f"it is {s['state']}"}
        c = cname(gid, node_name(n))
        if ready:
            try:
                r = run([e, "exec", c, "sh", "-c", ready[str(n)]], timeout=30)
            except subprocess.TimeoutExpired:
                return str(n), {"ready": False, "ended": False, "why": "its ready command did not end within 30 s"}
            last = (r.stdout + r.stderr).strip().splitlines()[-1:]
            return str(n), {"ready": r.returncode == 0, "ended": False,
                            "why": f"its ready command exits with status {r.returncode}" + (f": {last[0][:200]}" if last else "")}
        if port:
            r = run([e, "exec", c, "sh", "-c", "cat /proc/net/tcp /proc/net/tcp6 /proc/net/udp /proc/net/udp6 2>/dev/null"])
            on = listening(r.stdout, port)
            return str(n), {"ready": on == "yes", "ended": False,
                            "why": f"port {port} is open on its loopback address only (127.0.0.1), where the other nodes "
                                   "cannot reach it: the application has to listen on 0.0.0.0" if on else
                                   f"nothing listens on port {port}"}
        # Since its command was let go (go()), not since its container was made.
        r = run([e, "exec", c, "sh", "-c", f"echo $(($(date +%s) - $(stat -c %Y {GO})))"])
        return str(n), {"ready": r.stdout.strip().isdigit() and int(r.stdout) > SETTLED_S, "ended": False, "why": "it has just started"}
    return dict(together(one, nodes))


def act(e: str, gid: str, verb: str, nodes: list, net: dict | None = None) -> dict:
    """stop, kill, start, pause or resume the nodes. start: with their network as `net` says
    before their commands run."""
    st = state(e, gid, nodes)

    def one(n) -> None:
        now, c = st.get(str(n), {}).get("state", ""), cname(gid, node_name(n))
        if not now:
            ui.die(f"{node_name(n)} is gone")
        if verb in ("stop", "kill") and now not in ("running", "paused") or verb == "pause" and now == "paused" \
                or verb == "resume" and now == "running":
            return
        if verb == "start" and now in ("running", "paused"):
            ui.die(f"{node_name(n)} is {now} already" + (": resume it" if now == "paused" else ""))
        argv = {"stop": ["stop", "-t", str(STOP_S)], "kill": ["kill"], "start": ["start"], "pause": ["pause"], "resume": ["unpause"]}[verb]
        if verb == "stop" and now == "paused":
            run([e, "unpause", c])                   # a frozen process can't act on SIGTERM
        r = run([e, *argv, c])
        if r.returncode != 0:
            ui.die(f"{verb} {node_name(n)}: {r.stderr.strip()[-300:]}")
        if verb == "kill":
            run([e, "wait", c], timeout=30)
        if verb == "start":
            if not faults.plain(d := (net or {}).get(str(n))):
                faults.apply(e, c, d)
            go(e, gid, [n])
    if verb not in ("stop", "kill", "start", "pause", "resume"):
        ui.die(f"{verb}: no such action")
    together(one, nodes)
    return {}


def execute(e: str, gid: str, node, command: str, timeout: float = 600, user: str = "") -> dict:
    """A command in a node, run by its shell as the node's user: {rc, out}."""
    return execute_in(e, cname(gid, node_name(node)), command, timeout, user)


def execute_in(e: str, container: str, command: str, timeout: float = 600, user: str = "") -> dict:
    try:
        r = subprocess.run([e, "exec", *(["-u", user] if user else []), container, "sh", "-c", command],
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=max(0.1, timeout))
    except subprocess.TimeoutExpired as x:
        return {"rc": 124, "out": (x.stdout or b"").decode(errors="replace"), "timeout": True}
    return {"rc": r.returncode, "out": r.stdout.decode(errors="replace")}


def execute_all(e: str, gid: str, nodes: list, command: str, timeout: float = 600, user: str = "") -> dict:
    """The command in each of the nodes: {n: {rc, out}}."""
    return dict(together(lambda n: (str(n), execute(e, gid, n, command, timeout, user)), nodes))


def exec_argv(e: str, gid: str, node, command: str, tty: bool, user: str = "") -> list[str]:
    """The engine's command for a command, or a shell, in a node, with this standard input."""
    shell = ["sh", "-c", command] if command else ["sh", "-c", "if command -v bash >/dev/null; then exec bash; else exec sh; fi"]
    return [e, "exec", "-it" if tty else "-i", *(["-u", user] if user else []), cname(gid, node_name(node)), *shell]


def logs(e: str, gid: str, nodes: list, since: dict | None = None, tail: int = 0) -> dict:
    """{n: [[nanoseconds, line], ...]}: what the nodes have written, after since[n] (nanoseconds)."""
    def one(n) -> tuple[str, list]:
        after = int((since or {}).get(str(n)) or 0)
        argv = [e, "logs", "--timestamps"]
        if after:
            at = datetime.fromtimestamp(after // 10**9, UTC).strftime("%Y-%m-%dT%H:%M:%S")
            argv += ["--since", f"{at}.{after % 10**9:09d}Z"]
        if tail:
            argv += ["--tail", str(tail)]
        r = subprocess.run([*argv, cname(gid, node_name(n))], capture_output=True)
        rows = []
        if r.returncode == 0:
            for raw in (r.stdout + b"\n" + r.stderr).split(b"\n"):
                stamp, _, text = raw.decode(errors="replace").rstrip("\r").partition(" ")
                t = when(stamp) if stamp else 0
                if t > after:
                    rows.append([t, text])
        return str(n), sorted(rows, key=lambda x: x[0])
    return dict(together(one, nodes))


def fetch(e: str, gid: str, node, patterns: list[str]) -> dict:
    """The files of a node's working directory that match, as a tar in base64."""
    import io
    import tarfile

    from .reports import matches
    c = cname(gid, node_name(node))
    work = run([e, "container", "inspect", "--format", "{{.Config.WorkingDir}}", c]).stdout.strip()
    if work in ("", "/"):                            # no folder of its own: not the whole file system
        return {"tar": ""}
    p = subprocess.Popen([e, "cp", f"{c}:{work}/.", "-"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    out, size = io.BytesIO(), 0
    with contextlib.suppress(tarfile.TarError), tarfile.open(fileobj=p.stdout, mode="r|") as src, tarfile.open(fileobj=out, mode="w") as dst:
        for m in src:
            rel = m.name.removeprefix("./")
            if m.isfile() and matches(rel, patterns) and size + m.size <= FETCH_MAX:
                m.name, size = rel, size + m.size
                dst.addfile(m, src.extractfile(m))
    p.stdout.close()
    p.wait()
    return {"tar": base64.b64encode(out.getvalue()).decode()}


# ---- the end ------------------------------------------------------------------------------------------

def remove(e: str, gid: str, image: bool = True) -> dict:
    """The part's containers and image (kept without `image`: the next one stands on the
    same layers, and adopt() removes it). {containers: how many there were}."""
    mine = f"label=wjtest.group={gid}"
    ids = run([e, "ps", "-aq", "--filter", mine]).stdout.split()
    if ids:
        run([e, "rm", "-f", "-v", *ids])
    left = run([e, "ps", "-aq", "--filter", mine]).stdout.split()
    if left:
        r = run([e, "rm", "-f", "-v", *left])
        if r.returncode != 0:
            ui.die(f"the group's containers could not be removed: {r.stderr.strip()[-300:]}")
    if image:
        remove_images(e, gid)
    return {"containers": len(ids)}


def images(e: str) -> list[tuple[str, str]]:
    """The groups' images: [(the group's id, the image's name)]."""
    out = []
    for name in run([e, "images", "--format", "{{.Repository}}:{{.Tag}}"]).stdout.split():
        m = re.fullmatch(rf"(?:.*/)?{REPO}/([^/:]+):[^/:]+", name)
        if m and ID.fullmatch(m.group(1)):
            out.append((m.group(1), name))
    return out


def remove_images(e: str, gid: str, keep: str = "") -> None:
    """The group's images, but the one named `keep`."""
    for g, name in images(e):
        if g == gid and (not keep or not name.endswith(keep)):
            run([e, "rmi", "-f", name])


def is_switch(name: str) -> bool:
    """A named network's switch (netpart.switch_name()): part of the network, not a container in use."""
    m = re.fullmatch(r"wjtest-net-(.+)-switch", name)
    return bool(m and ID.fullmatch(m.group(1)))


def listing(e: str) -> dict[str, dict]:
    """Every group with something here: {id: {expires, hub}}."""
    out: dict[str, dict] = {}
    fmt = '{{.Label "wjtest.group"}}|{{.Label "wjtest.expires"}}|{{.Label "wjtest.hub"}}'
    lines = run([e, "ps", "-a", "--filter", "label=wjtest.group", "--format", fmt]).stdout.splitlines()
    for gid, name in images(e):
        lines.append(f"{gid}|{run([e, 'image', 'inspect', '--format', FMT_EXPIRES, name]).stdout.strip()}|")
    for line in lines:
        gid, _, rest = line.partition("|")
        exp, _, hub = rest.partition("|")
        if ID.fullmatch(gid):
            row = out.setdefault(gid, {"expires": 0.0, "hub": ""})
            row["expires"] = max(row["expires"], float(exp) if exp.isdigit() else 0)
            row["hub"] = row["hub"] or hub
    return out


# What another computer may ask for (daemon/api/groups.py), by name.
OPS = {f.__name__: f for f in (facts, start, go, layers, loaded, state, check, act, execute, execute_all, logs, fetch, remove)}
