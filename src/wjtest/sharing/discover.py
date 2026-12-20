"""Finding computers that are visible on the local network, as Bluetooth finds devices.

A computer made visible (its Lab, or `wjtest share visible`) answers a question broadcast over
UDP on the pairing port's number (7312): its name, addresses, ports, version and certificate's
fingerprint. One that isn't visible doesn't listen at all. The answer only says where to ask:
pairing itself still goes over TLS to the pairing port, and both sides compare the 6-digit code
made from both certificates, so a forged answer can't pair with anything.

A scan asks by broadcast, and each address of the networks this computer is on one by one
too: a stateful firewall on the scanning computer (ufw, Windows Firewall) lets in only answers
from an address it sent to, which a broadcast's answer isn't; and some networks drop broadcasts.
Only networks this computer is on are reached: a computer on another subnet or behind a VPN is
added by its address instead.
"""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import json
import re
import time
from collections.abc import Callable

from ..host import hostos

PORT = 7312
SCAN_S = 1.5                       # how long a scan listens for answers
QUERY = {"wjtest": "scan", "v": 1}
MAX = 2048                         # a datagram's size, either way


class _Responder(asyncio.DatagramProtocol):
    """Answers each well-formed question with about(); everything else is ignored."""

    def __init__(self, about: Callable[[], dict]):
        self.about = about
        self.transport: asyncio.DatagramTransport | None = None

    def connection_made(self, transport):
        self.transport = transport

    def datagram_received(self, data: bytes, addr):
        try:
            q = json.loads(data[:MAX])
        except ValueError:
            return
        if not isinstance(q, dict) or q.get("wjtest") != "scan":
            return
        with contextlib.suppress(Exception):
            self.transport.sendto(json.dumps({"wjtest": "visible", "v": 1, **self.about()}).encode()[:MAX], addr)


async def answer(about: Callable[[], dict], port: int = PORT, host: str = "0.0.0.0") -> asyncio.DatagramTransport:
    """Starts answering scans on UDP port; close() the transport returned to stop. OSError when
    the port is taken."""
    loop = asyncio.get_running_loop()
    transport, _ = await loop.create_datagram_endpoint(lambda: _Responder(about), local_addr=(host, port),
                                                       allow_broadcast=True)
    return transport


class _Collector(asyncio.DatagramProtocol):
    def __init__(self):
        self.found: dict[str, dict] = {}

    def datagram_received(self, data: bytes, addr):
        try:
            x = json.loads(data[:MAX])
        except ValueError:
            return
        if not isinstance(x, dict) or x.get("wjtest") != "visible" or not isinstance(x.get("fingerprint"), str):
            return
        # By certificate: a computer heard on two addresses once, at the first one that answered.
        self.found.setdefault(x["fingerprint"], {**{k: v for k, v in x.items() if k not in ("wjtest", "v")},
                                                 "ip": addr[0], "seen": time.time()})


async def scan(port: int = PORT, wait: float = SCAN_S, targets: list[str] | None = None) -> list[dict]:
    """The visible computers that answer within `wait` seconds: [{node, ip, address, port,
    pair_port, fingerprint, version, os, until}], by name. Asked twice, a datagram may get lost."""
    loop = asyncio.get_running_loop()
    transport, proto = await loop.create_datagram_endpoint(_Collector, local_addr=("0.0.0.0", 0), allow_broadcast=True)
    to = targets if targets is not None else await loop.run_in_executor(None, scan_targets)
    q = json.dumps(QUERY).encode()
    try:
        for _ in range(2):
            for ip in to:
                with contextlib.suppress(OSError):
                    transport.sendto(q, (ip, port))
            await asyncio.sleep(wait / 2)
    finally:
        transport.close()
    return sorted(proto.found.values(), key=lambda x: (str(x.get("node", "")).lower(), x["ip"]))


SWEEP_MAX = 1024                   # a network bigger than a /22: its broadcast only


def scan_targets() -> list[str]:
    """Where a scan is sent: the broadcasts (broadcast_addresses), then every other address of
    each network this computer is on, up to a /22 (a /24 when its prefix isn't known)."""
    out = broadcast_addresses()
    mine = set()
    for iface, ip, prefix in ipv4_networks():
        if iface.startswith(hostos.VIRTUAL):
            continue
        mine.add(ip)
        with contextlib.suppress(ValueError):
            net = ipaddress.ip_network(f"{ip}/{prefix or 24}", strict=False)
            if net.num_addresses <= SWEEP_MAX:
                out += [str(h) for h in net.hosts() if str(h) != ip]
    return list(dict.fromkeys(x for x in out if x not in mine))


def broadcast_addresses() -> list[str]:
    """Where a scan is sent: everyone on the default route's network (255.255.255.255), and each
    IPv4 network this computer is on, by its own broadcast address (a /24 when its prefix isn't
    known)."""
    out = ["255.255.255.255"]
    for iface, ip, prefix in ipv4_networks():
        if iface.startswith(hostos.VIRTUAL):
            continue
        with contextlib.suppress(ValueError):
            b = str(ipaddress.ip_network(f"{ip}/{prefix or 24}", strict=False).broadcast_address)
            if b not in out:
                out.append(b)
    return out


def ipv4_networks() -> list[tuple[str, str, int]]:
    """[(interface, address, prefix length or 0)] of this computer's IPv4 addresses, loopback and
    link-local left out."""
    found: list[tuple[str, str, int]] = []
    if hostos.MACOS:
        text = hostos._run("ifconfig", timeout=5) or ""
        iface = ""
        for line in text.splitlines():
            m = re.match(r"^(\S+?):\s+flags=", line)
            if m:
                iface = m.group(1)
                continue
            m = re.match(r"\s+inet (\S+) netmask (0x[0-9a-f]+)", line)
            if m:
                found.append((iface, m.group(1), bin(int(m.group(2), 16)).count("1")))
    elif hostos.WINDOWS:
        found = [(iface, ip, 0) for iface, ip in hostos.interface_addresses() if ":" not in ip]
    else:
        with contextlib.suppress(ValueError):
            for iface in json.loads(hostos._run("ip", "-j", "-4", "addr", "show", "scope", "global", "up", timeout=5) or "[]"):
                for a in iface.get("addr_info") or []:
                    if a.get("local"):
                        found.append((iface.get("ifname", ""), a["local"], int(a.get("prefixlen") or 0)))
    return [(i, ip, p) for i, ip, p in found if not ip.startswith(("127.", "169.254."))]


def os_name() -> str:
    """What a scan shows of this computer's system: Linux, macOS, Windows."""
    return "macOS" if hostos.MACOS else "Windows" if hostos.WINDOWS else "Linux"
