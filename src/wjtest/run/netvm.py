"""VMs on a network (run/networks.py): Linux ones, on QEMU.

It has a second network card for it (providers/qemu.py), connected to the network's switch
(network/switch.py), beside the first, which goes on carrying SSH and the internet. What the VM knows of
the network is written into it over SSH, once it has started and whenever a member joins or leaves:
the members' names in /etc/hosts, and WJTEST_NETWORK, WJTEST_NODE_NAME and WJTEST_NODE_IP in
/etc/environment.

instance.json says which network a VM is on ("network", and the name asked for, "as"). It is on it
while the network is up, stopped or running, and starts without it otherwise.

One on another computer is leased there for the network (lease_there): it joins that computer's part,
by the copy of the network's record there, and is on it until its lease ends."""

from __future__ import annotations

import contextlib
import hashlib
import json
import re
import shlex
import subprocess
import time

from .. import config, ui, util
from ..host import hostos
from ..network import switch
from .parts import LOCAL

SSH_S = 15
MEMBER_S = 60                    # for the network's computer to name a VM leased on this one
ADDRESS_S = 12                   # for the VM to take its address by itself
QEMU_MIN = (8, 0)                # the first whose -netdev stream connects again by itself
BEGIN, END = "# wjtest network: begin", "# wjtest network: end"


def mac_of(ref: str) -> str:
    """The address of a VM's card on a network: its own, whichever network it is."""
    h = hashlib.sha256(f"network {ref}".encode()).hexdigest()
    return "52:54:00:" + ":".join(h[i:i + 2] for i in (0, 2, 4))


def here(rec: dict) -> dict[str, dict]:
    """The members that are VMs of this computer, by their names on the network."""
    return {k: m for k, m in rec["members"].items() if m["kind"] == "vm" and m["at"] == LOCAL}


def far(rec: dict) -> dict[str, dict]:
    """Those that are VMs leased on other computers, for the computer the network was made on."""
    return {k: m for k, m in rec["members"].items() if m.get("lease")}


def name_of(rec: dict, ref: str) -> str:
    """A VM of this computer's name on the network, "" when it isn't on it."""
    return next((k for k, m in here(rec).items() if m["vm"] == ref), "")


def default_name(machine: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", machine.lower()).strip("-")[:36]


def refusal(g) -> str:
    """Why this VM can't be on a network, "" when it can."""
    if g.physical or g.os != "linux":
        return f"{g.name} can't join a network: only Linux VMs can"
    if not hostos.LINUX:
        return "a VM can join a network only on a Linux computer"
    from ..providers.qemu import qemu_version
    have = tuple(int(x) for x in re.findall(r"\d+", qemu_version())[:2])
    if have and have < QEMU_MIN:
        return f"a VM can join a network only with QEMU {QEMU_MIN[0]}.{QEMU_MIN[1]} or later (this computer has {qemu_version()})"
    return ""


def check(layout: config.Layout, g, network: str, name: str = "", agent: str = "", tidy: bool = True):
    """The network a VM is asked to be on: refused before anything starts. tidy: names whose member is
    gone are free (they are looked at)."""
    from . import networks
    if why := refusal(g):
        ui.die(why)
    net = networks.to_join(layout, network, agent)
    if name:
        networks.check_name(name, "a name on a network")
        if tidy:
            net.tidy()
        mine = net.rec["members"].get(name)
        if mine and name != name_of(net.rec, g.ref) and (tidy or mine["kind"] == "group"):
            net.taken([name])
    from ..providers.qemu import network_of
    if not network_of(g) and not net.rec["internal"]:
        ui.die(f"{g.name}'s network is off here, and {network} has a way out: it can join a network made with --internal")
    return net


def check_new(layout: config.Layout, g, network: str, name: str = "") -> None:
    """check(), of a network that is made with the VM (networks.make_here)."""
    from . import networks
    from ..providers.qemu import network_of
    if why := refusal(g):
        ui.die(why)
    networks.check_name(network)
    if name:
        networks.check_name(name, "a name on a network")
    if old := networks.read_record(layout, network):
        ui.die(f"a network {network} is up already" + (": it is the group's of that name" if old["own"] else ""))
    if not network_of(g):
        ui.die(f"{g.name}'s network is off here: it can join a network made with --internal (wjtest network up)")


def meta(layout: config.Layout, ref: str) -> dict:
    guest, _, inst = ref.partition("/")
    try:
        d = json.loads((layout.instances / guest / inst / "instance.json").read_text())
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def on(layout: config.Layout, ref: str, network: str) -> bool:
    """Whether the VM is there, and made for this network."""
    return meta(layout, ref).get("network") == network


def joined(layout: config.Layout, ref: str, network: str) -> bool:
    """Whether it is on this network, which is up."""
    at = place(layout, ref)
    return bool(at) and at["up"] and at["network"] == network


def join(layout: config.Layout, g, network: str, name: str = ""):
    """A VM that is about to start, on the network: (the network, its name there). None when the
    network isn't up."""
    from . import networks
    rec = networks.read_record(layout, network)
    if not rec or rec.get("ending"):
        return None
    net = networks.Network(layout, rec)
    if rec.get("hub"):
        # Its lease was granted a moment ago: the network's computer names it then.
        end = time.time() + MEMBER_S
        while not (have := name_of(rec, g.ref)):
            if time.time() > end:
                ui.die(f"{g.ref}: {rec['hub']} has not put it on its network {net.called}")
            time.sleep(0.2)
            if not (rec := networks.read_record(layout, network)):
                return None
        net.rec = rec
        if rec["members"][have].get("ready"):
            with net.changing() as r:                # started again: told once it answers
                r["members"].get(have, {}).pop("ready", None)
        switch.plugged(util.need_engine(), net.name, mac_of(g.ref))
        return net, have                             # its faults are set by the network's computer
    net.extend([LOCAL])
    have = name_of(net.rec, g.ref)
    if have:
        with net.changing() as r:
            r["members"][have].pop("ready", None)
            net.tell()
    else:
        (have, _), = net.join({name or default_name(g.name): {"at": LOCAL, "kind": "vm", "vm": g.ref, "mac": mac_of(g.ref)}}, number=not name).items()
    try:
        switch.plugged(util.need_engine(), net.name, mac_of(g.ref))
    except ui.Fatal:
        net.leave([have])
        raise
    net.shape([have])                                # also without faults: the switch keeps those of who had the address
    return net, have


def gone(layout: config.Layout, network: str) -> None:
    """A VM of the network's is discarded: its name and address free again."""
    from . import networks
    if (rec := networks.read_record(layout, network)) and not rec.get("hub"):
        with contextlib.suppress(ui.Fatal, OSError):
            networks.Network(layout, rec).tidy()


def lease(c, layout: config.Layout, node: str | None, body: dict, network: str | None = None, name: str | None = None) -> dict:
    """The lease of a VM (POST /leases with body), here or on a node, on a network of this computer's when one is given."""
    if network and node:
        return lease_there(c, layout, node, body, network, name or "")
    return c.request("POST", f"/nodes/{node}/leases" if node else "/leases",
                     {**body, **({"network": network, "as": name or ""} if network else {})})


def lease_there(c, layout: config.Layout, node: str, body: dict, network: str, name: str = "") -> dict:
    """A VM leased on another computer (POST /leases with body), on a network of this one: its lease. The
    network's part there is made first; the VM waits for its name and address (join)."""
    from . import networks
    net = networks.to_join(layout, network)
    net._client = c
    if name:
        networks.check_name(name, "a name on a network")
        net.tidy()
        net.taken([name])
    net.extend([node])
    got = c.request("POST", f"/nodes/{node}/leases", {**body, "network": network})
    try:
        machine = got["ref"].partition("/")[0]
        rows = net.join({name or default_name(machine): {"at": node, "kind": "vm", "vm": got["ref"], "mac": mac_of(got["ref"]),
                                                  "lease": got["id"]}}, number=not name)
        net.shape(list(rows))                        # as join() does
    except BaseException:
        with contextlib.suppress(Exception):
            c.request("DELETE", f"/nodes/{node}/leases/{got['id']}")
        raise
    return got


def over(c, m: dict) -> bool:
    """Whether the lease of a VM on another computer has ended. False while that computer doesn't answer."""
    from ..client import DaemonError
    try:
        return c.request("GET", f"/nodes/{m['at']}/leases/{m['lease']}", timeout=15)["state"] == "released"
    except DaemonError as e:
        return e.status == 404
    except OSError:
        return False


def card(g, network: str) -> tuple[str, str]:
    """(the card's address, the socket it connects to), whether or not the network is up."""
    return mac_of(g.ref), str(switch.socket_path(network, mac_of(g.ref)))


# ---- what the VM knows ----------------------------------------------------------------------------

def vm_of(layout: config.Layout, ref: str):
    from ..catalog import guests
    from ..providers.qemu import VM
    return VM(guests.load(ref, layout), layout)


def state(layout: config.Layout, ref: str) -> str:
    return "running" if util.pid_alive(layout.instances / ref / "pid") else "stopped"


def _root(vm, script: str, text: str = "", timeout: float = SSH_S) -> subprocess.CompletedProcess:
    from ..providers.qemu import ssh_env
    return subprocess.run(vm.argv(f"sudo -n sh -c {shlex.quote(script)}"), input=text, capture_output=True, text=True, errors="replace",
                          env=ssh_env(), timeout=timeout)


def block(lines: list[str]) -> str:
    return "\n".join([BEGIN, *lines, END, ""]) if lines else ""


# Standard input: a block for /etc/hosts, a line with a dot, a block for /etc/environment.
WRITE = f"""set -e
t=$(mktemp -d); trap 'rm -rf "$t"' EXIT
awk -v d="$t" 'BEGIN {{ f = d "/hosts" }} $0 == "." {{ f = d "/environment"; next }} {{ print > f }}'
for f in hosts environment; do
  touch /etc/$f "$t/$f"
  {{ sed '/^{BEGIN}$/,/^{END}$/d' /etc/$f; cat "$t/$f"; }} >"$t/new"
  cmp -s "$t/new" /etc/$f || cat "$t/new" >/etc/$f
done"""


def knows(net, name: str) -> str:
    """What is written into the VM (WRITE's standard input)."""
    m = net.rec["members"][name]
    rows = [x for x in net.names() if x["ip"] != m["ip"]]
    env = [f"WJTEST_NETWORK={net.called}", f"WJTEST_NODE_NAME={name}", f"WJTEST_NODE_IP={m['ip']}"]
    own = [f"{m['ip']} {name}.{net.domain} {name}"]
    return block(own + switch.text(rows).splitlines()) + ".\n" + block(env)


def tell(net, ref: str) -> None:
    """The names as they are now, into a VM that is on the network and running."""
    name = name_of(net.rec, ref)
    if not name or not on(net.layout, ref, net.name):
        return
    vm = vm_of(net.layout, ref)
    if not vm.running():
        return
    try:
        r = _root(vm, WRITE, knows(net, name))
        why = r.stderr.strip()[-200:] if r.returncode else ""
    except subprocess.TimeoutExpired:
        why = "no answer over SSH"
    if why:
        ui.warn(f"{ref}: the names on {net.name} couldn't be written into it ({why}). They are there as they were")


def untell(layout: config.Layout, ref: str) -> None:
    """What was written into a VM taken out again: its network has ended, or it has none."""
    try:
        vm = vm_of(layout, ref)
        if vm.running():
            _root(vm, WRITE, ".\n")
    except (ui.Fatal, OSError, subprocess.TimeoutExpired):
        pass                                       # nothing depends on it: its next start does it again


# A VM takes its address by itself (DHCP) where something in it looks after every card; elsewhere it is set.
ADDRESS = """i=$(ip -o link | awk -F': ' -v m="$1" 'index($0, m) { sub(/@.*/, "", $2); print $2; exit }')
[ -n "$i" ] || { echo "it doesn't see its card" >&2; exit 1; }
ip link set "$i" up
n=0; while [ $n -lt $5 ]; do
  ip -4 -o addr show dev "$i" | grep -q " $2/" && ip route show "$3" | grep -q . && exit 0
  n=$((n + 1)); sleep 0.5
done
ip addr replace "$2/24" dev "$i"
ip route replace "$3" via "$4" dev "$i"
echo set"""


def arrived(net, name: str, vm) -> None:
    """The VM has started and answers: its address made sure of, the names written into it."""
    m = net.rec["members"][name]
    args = shlex.join(["sh", "-c", ADDRESS, "sh", m["mac"], m["ip"], net.rec["range"], net.switch_ip(LOCAL), str(ADDRESS_S * 2)])
    r = _root(vm, args, timeout=ADDRESS_S + SSH_S)
    if r.returncode != 0:
        ui.die(f"{vm.g.ref}: its address on {net.name} couldn't be set: {(r.stderr or r.stdout).strip()[-300:]}")
    with net.changing() as rec:
        if name in rec["members"]:
            rec["members"][name]["ready"] = True
            tell(net, vm.g.ref)                    # held: a member that joins now tells it after this


def execute(layout: config.Layout, ref: str, command: str, timeout: float = 600) -> dict:
    """A command in the VM, as its user: {rc, out}."""
    from ..providers.qemu import ssh_env
    vm = vm_of(layout, ref)
    vm.need_running()
    try:
        r = subprocess.run(vm.argv(command), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=ssh_env(),
                           timeout=max(0.1, timeout))
    except subprocess.TimeoutExpired as x:
        return {"rc": 124, "out": (x.stdout or b"").decode(errors="replace"), "timeout": True}
    return {"rc": r.returncode, "out": r.stdout.decode(errors="replace")}


def place(layout: config.Layout, ref: str) -> dict | None:
    """Where a VM is on a network, for its page: {network, up, name, ip, faults}; None: on none."""
    from . import networks
    name = meta(layout, ref).get("network")
    if not name:
        return None
    rec = networks.read_record(layout, name)
    if rec and (k := name_of(rec, ref)):
        return {"network": name, "up": True, "name": k, "ip": rec["members"][k]["ip"], "faults": networks.Network(layout, rec).in_force(k)}
    return {"network": name, "up": False, "name": "", "ip": "", "faults": ""}
