"""The network of a group's node as it should be: cut off, separated from some of the others, or
bad; and the way to the group's nodes on other computers.

A short-lived helper container joins the node's network (--network container:<node>, with
NET_ADMIN) and sets nftables rules and a tc netem queue there. The node needs no privileges and
no tools of its own. The rules belong to the node's network namespace, so a restart of the node
clears them: whoever starts it again applies them again (run/grouppart.py).

A node's network is described by {"route": [range, gateway] | None, "down": bool, "block":
[addresses], "qdisc": {delay, jitter, loss, corrupt, duplicate, rate}}.

The same image runs the gateway between the parts of a group on several computers: GATEWAY, a
network device whose packets go through its standard input and output, each behind its length
(two bytes, big-endian), an empty one first. wjtestd carries them (daemon/grouplinks.py)."""

from __future__ import annotations

import hashlib
import shlex
import subprocess
import tempfile
from pathlib import Path

from .. import ui, util

MTU = 1400                       # of the way between computers

GATEWAY = r'''
import fcntl, os, struct, subprocess, sys, threading
tun = os.open("/dev/net/tun", os.O_RDWR)
fcntl.ioctl(tun, 0x400454CA, struct.pack("16sH", b"wj0", 0x1001))      # TUNSETIFF, IFF_TUN | IFF_NO_PI
subprocess.check_call(["ip", "link", "set", "wj0", "up", "mtu", sys.argv[2]])
subprocess.check_call(["ip", "route", "add", sys.argv[1], "dev", "wj0"])


def arrive():
    src = sys.stdin.buffer
    while True:
        head = src.read(2)
        if len(head) < 2:
            os._exit(0)
        packet = src.read(struct.unpack("!H", head)[0])
        try:
            os.write(tun, packet)
        except OSError:
            pass


threading.Thread(target=arrive, daemon=True).start()
out = sys.stdout.buffer
out.write(b"\0\0")                         # an empty packet: the way is there
out.flush()
while True:
    packet = os.read(tun, 65535)
    try:
        out.write(struct.pack("!H", len(packet)) + packet)
        out.flush()
    except OSError:
        os._exit(0)
'''

DOCKERFILE = """FROM docker.io/library/alpine:3.23
RUN apk add --no-cache nftables iproute2 iproute2-tc python3
COPY gateway.py /gateway.py
LABEL wjtest.layer=group-net
"""


def image(e: str) -> str:
    """The helper's image, built the first time."""
    from ..providers.container import image_id
    tag = "wjtest-group-net:" + hashlib.sha256((DOCKERFILE + GATEWAY).encode()).hexdigest()[:12]
    if image_id(e, tag):
        return tag
    ui.log("building the group network helper's image (first use)")
    with tempfile.TemporaryDirectory() as tmp:
        util.write_lf(Path(tmp) / "Dockerfile", DOCKERFILE)
        util.write_lf(Path(tmp) / "gateway.py", GATEWAY)
        r = subprocess.run([e, "build", "-t", tag, tmp], capture_output=True, text=True)
    if r.returncode != 0:
        ui.die(f"building the group network helper's image failed:\n{(r.stdout + r.stderr).strip()[-1500:]}")
    return tag


def gateway(e: str, name: str, network: str, ip: str, range_: str, labels: list[str]) -> list[str]:
    """The engine's command for a part's gateway, its packets on standard input and output. It ends
    when its input does."""
    return [e, "run", "--rm", "-i", "--name", name, "--network", network, "--ip", ip, "--device", "/dev/net/tun",
            "--cap-add", "NET_ADMIN", "--sysctl", "net.ipv4.ip_forward=1", *labels, image(e),
            "python3", "-u", "/gateway.py", range_, str(MTU)]


def plain(net: dict | None) -> bool:
    """Whether a node's network needs nothing done to it when it starts."""
    return not net or not (net.get("route") or net.get("down") or net.get("block") or net.get("qdisc"))


def script(net: dict) -> str:
    """The commands that make a node's network what `net` says, whatever it was."""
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
    if q := net.get("qdisc"):
        words = []
        for k in ("delay", "loss", "corrupt", "duplicate", "rate"):
            if k in q:
                words += [k, q[k], *([q["jitter"]] if k == "delay" and q.get("jitter") else [])]
        lines.append(f'tc qdisc add dev "$dev" root netem {shlex.join(words)}')
    return "\n".join(lines)


def apply(e: str, container: str, net: dict) -> None:
    """Makes a running container's network what `net` says."""
    r = subprocess.run([e, "run", "--rm", "--network", f"container:{container}", "--cap-add", "NET_ADMIN",
                        "--label", "wjtest.group.helper=1", image(e), "sh", "-c", script(net)],
                       capture_output=True, text=True)
    if r.returncode != 0:
        ui.die(f"{container}: its network could not be changed: {(r.stderr or r.stdout).strip()[-500:]}")
