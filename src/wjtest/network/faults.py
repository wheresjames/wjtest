"""The network of a network's member as it should be: cut off, separated from some of the others, or
bad; and its route to the members on other computers.

A short-lived helper container (its image: network/switch.py) joins the member's network
(--network container:<member>, with NET_ADMIN) and sets nftables rules and a tc netem queue
there. The member needs no privileges and no tools of its own. The rules belong to its network
namespace, so a restart clears them: whoever starts it again applies them again
(run/grouppart.py).

A VM's are set in the network's switch, on its card's way to the network (vm_script).

A member's network is described by {"route": [range, gateway] | None, "down": bool, "block":
[addresses], "qdisc": {delay, jitter, loss, corrupt, duplicate, rate}}."""

from __future__ import annotations

import shlex
import subprocess

from .. import ui
from .switch import image


def plain(net: dict | None) -> bool:
    """Whether a member's network needs nothing done to it when it starts."""
    return not net or not (net.get("route") or net.get("down") or net.get("block") or net.get("qdisc"))


def script(net: dict) -> str:
    """The commands that make a member's network what `net` says, whatever it was."""
    lines = ["set -e"]
    if net.get("route"):
        to, via = net["route"]
        lines.append(f"ip route replace {shlex.quote(to)} via {shlex.quote(via)}")
    lines.append("nft delete table inet wj 2>/dev/null || true")
    rules = {"i": [], "o": []}
    if net.get("down"):
        rules = {"i": ['iif != "lo" drop'], "o": ['oif != "lo" drop']}
    elif net.get("block"):
        who = "{ " + ", ".join(net["block"]) + " }"
        rules = {"i": [f"ip saddr {who} drop"], "o": [f"ip daddr {who} drop"]}
    if rules["i"]:
        table = ("table inet wj {\n"
                 f" chain i {{ type filter hook input priority 0; policy accept; {rules['i'][0]}; }}\n"
                 f" chain o {{ type filter hook output priority 0; policy accept; {rules['o'][0]}; }}\n}}")
        lines.append(f"printf '%s\\n' {shlex.quote(table)} | nft -f -")
    dev = "dev=$(ip -o link | awk -F': ' '$2 !~ /^lo/ { sub(/@.*/, \"\", $2); print $2; exit }')"
    lines += [dev, 'tc qdisc del dev "$dev" root 2>/dev/null || true']
    if net.get("qdisc"):
        lines.append(f'tc qdisc add dev "$dev" root netem {netem(net["qdisc"])}')
    return "\n".join(lines)


def netem(q: dict) -> str:
    words = []
    for k in ("delay", "loss", "corrupt", "duplicate", "rate"):
        if k in q:
            words += [k, q[k], *([q["jitter"]] if k == "delay" and q.get("jitter") else [])]
    return shlex.join(words)


def vm_script(net: dict, n: int) -> str:
    """The commands, in the switch, that make a VM's network what `net` says (its devices there:
    network/switch.py). Its route to other computers is given with its address."""
    lines = ["set -e", f"nft delete table bridge wj{n} 2>/dev/null || true", f"ip link set p{n} {'down' if net.get('down') else 'up'}",
             f"tc qdisc del dev q{n} root 2>/dev/null || true"]
    if net.get("block") and not net.get("down"):
        who = "{ " + ", ".join(net["block"]) + " }"
        table = (f"table bridge wj{n} {{\n"
                 f' chain i {{ type filter hook prerouting priority 0; policy accept; iifname "p{n}" ip daddr {who} drop; }}\n'
                 f' chain o {{ type filter hook postrouting priority 0; policy accept; oifname "p{n}" ip saddr {who} drop; }}\n}}')
        lines.append(f"printf '%s\\n' {shlex.quote(table)} | nft -f -")
    if net.get("qdisc"):
        lines.append(f"tc qdisc add dev q{n} root netem {netem(net['qdisc'])}")
    return "\n".join(lines) + "\n"


def apply(e: str, container: str, net: dict) -> None:
    """Makes a running container's network what `net` says."""
    r = subprocess.run([e, "run", "--rm", "--network", f"container:{container}", "--cap-add", "NET_ADMIN",
                        "--label", "wjtest.group.helper=1", image(e), "sh", "-c", script(net)],
                       capture_output=True, text=True)
    if r.returncode != 0:
        ui.die(f"{container}: its network could not be changed: {(r.stderr or r.stdout).strip()[-500:]}")
