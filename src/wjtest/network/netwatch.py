"""A QEMU VM's network activity (the VM page's Network tab): what the guest sends and gets
back, summed up per destination, from packet headers QEMU writes as it passes them on.

QEMU's filter-dump object, put on the VM's user-mode network backend (by QMP while it runs, or
on the command line from boot for a machine with its network blocked), writes each packet to a
pcap file: only its first SNAP bytes, which hold the Ethernet, IP and TCP/UDP headers and a
DNS message's question. A filter sees what the guest sends before the backend drops it, so a
VM whose network is blocked (restrict=on) shows what it tried: lookups and connections that
got no answer.

Watcher reads the file as it grows (a thread), parses it (Pcap) and sums it up (Activity);
past ROTATE bytes it moves QEMU on to a new file and removes the old one, so watching a busy
VM for hours takes no more than that. A recording (Recorder) is the other kind: whole packets
to a pcap file to keep, for Wireshark, while asked for.

QEMU's user networking (slirp): the guest is 10.0.2.15 (fec0::/64 for IPv6), this computer
10.0.2.2, its DNS 10.0.2.3; wjtest's progress endpoint is 10.0.2.100. What slirp sends comes
from a MAC address starting 52:55, so a packet from anything else came from the guest.

macOS VMs (Apple's Virtualization framework, providers/vz.py) are watched the same way through
wjtest-vz (VzCapture): with the machine's network blocked, the VM's network card is a socket
wjtest-vz reads and nothing answers, and it writes the same pcap files. Their addresses differ
(Net): a frame's direction comes from the guest's MAC address.
"""

from __future__ import annotations

import contextlib
import ipaddress
import re
import struct
import threading
import time
from pathlib import Path

SNAP = 1514                      # bytes kept of each watched packet: a whole frame, for a TLS hello's name
ROTATE = 32 * 1024 * 1024        # a watch file's size before QEMU moves on to a new one
MAX_FLOWS = 2000                 # destinations kept; past that, the least recent go
MAX_MARKS = 500                  # marks kept per watch (two per check); past that, the oldest go
MAX_DNS = 1000

HOST, DNS, PROGRESS = "10.0.2.2", "10.0.2.3", "10.0.2.100"
HOST6, DNS6 = "fec0::2", "fec0::3"
SLIRP_MAC = b"\x52\x55"

WATCH_ID, RECORD_ID = "wjtest-netwatch", "wjtest-netrecord"


def is_capture_helper(name: str) -> bool:
    """A container's capture helper (ContainerCapture: <container>-wjtest-netwatch-<n>, ...-netrecord),
    which runs on its image in its network: part of that container, not one of its own."""
    return bool(re.search(rf"-(?:{WATCH_ID}|{RECORD_ID})(?:-\d+)?$", name))


class Net:
    """A VM's network as the watcher needs to know it: this computer's addresses, the DNS
    server's, wjtest's progress endpoint, and the guest's MAC address (where a frame's sender
    can't be told apart otherwise: anything but slirp's 52:55 is the guest's on QEMU)."""

    def __init__(self, host=(), dns=(), progress: str = "", guest_mac: bytes | None = None):
        self.host, self.dns, self.progress, self.guest_mac = tuple(host), tuple(dns), progress, guest_mac

    def from_guest(self, frame: bytes) -> bool:
        return frame[6:12] == self.guest_mac if self.guest_mac else frame[6:8] != SLIRP_MAC


SLIRP = Net(host=(HOST, HOST6), dns=(DNS, DNS6), progress=PROGRESS)


def mac_bytes(text: str) -> bytes:
    """"02:77:6a:01:02:03" -> its six bytes."""
    b = bytes(int(x, 16) for x in text.split(":"))
    if len(b) != 6:
        raise ValueError(f"not a MAC address: {text}")
    return b


# ---- reading pcap ---------------------------------------------------------------------------

class Pcap:
    """A pcap stream fed in pieces (a file read as it grows): whole records out, the rest kept
    for the next piece."""

    def __init__(self):
        self.buf = b""
        self.endian: str | None = None
        self.nano = False
        self.linktype = 1

    def feed(self, data: bytes) -> list[tuple[float, int, bytes]]:
        """(time, the packet's length on the wire, the bytes kept of it), for each whole record."""
        self.buf += data
        out = []
        if self.endian is None:
            if len(self.buf) < 24:
                return out
            magic = self.buf[:4]
            known = {b"\xd4\xc3\xb2\xa1": ("<", False), b"\xa1\xb2\xc3\xd4": (">", False),
                     b"\x4d\x3c\xb2\xa1": ("<", True), b"\xa1\xb2\x3c\x4d": (">", True)}
            if magic not in known:
                raise ValueError("not a pcap file")
            self.endian, self.nano = known[magic]
            self.linktype = struct.unpack(self.endian + "I", self.buf[20:24])[0]
            self.buf = self.buf[24:]
        at = 0
        while len(self.buf) - at >= 16:
            sec, frac, incl, orig = struct.unpack(self.endian + "IIII", self.buf[at:at + 16])
            if len(self.buf) - at - 16 < incl:
                break
            out.append((sec + frac / (1e9 if self.nano else 1e6), orig, self.buf[at + 16:at + 16 + incl]))
            at += 16 + incl
        self.buf = self.buf[at:]
        return out


# ---- packets --------------------------------------------------------------------------------

def _name(msg: bytes, at: int, depth: int = 0) -> tuple[str, int]:
    """A DNS name at `at` (compression followed), and where what follows it starts."""
    labels, end = [], None
    while at < len(msg) and depth < 20:
        n = msg[at]
        if n == 0:
            at += 1
            break
        if n & 0xC0 == 0xC0:
            if at + 1 >= len(msg):
                raise ValueError("cut short")
            end = end if end is not None else at + 2
            at = ((n & 0x3F) << 8) | msg[at + 1]
            depth += 1
            continue
        labels.append(msg[at + 1:at + 1 + n].decode("ascii", "replace"))
        at += 1 + n
    else:
        raise ValueError("cut short")
    return ".".join(labels), end if end is not None else at


def tls_server_name(data: bytes) -> str | None:
    """A TLS ClientHello's server name (SNI), as far as the bytes go; None when it isn't one or
    the name lies past them."""
    try:
        if data[0] != 0x16 or data[5] != 0x01:
            return None
        i = 5 + 4 + 2 + 32                       # record and handshake headers, version, random
        i += 1 + data[i]                         # session id
        i += 2 + int.from_bytes(data[i:i + 2], "big")      # cipher suites
        i += 1 + data[i]                         # compression methods
        end = min(len(data), i + 2 + int.from_bytes(data[i:i + 2], "big"))
        i += 2
        while i + 4 <= end:
            kind, size = int.from_bytes(data[i:i + 2], "big"), int.from_bytes(data[i + 2:i + 4], "big")
            if kind == 0:                        # server_name: a list of (type, name); host names are 0
                j = i + 4 + 2
                if data[j] == 0:
                    n = int.from_bytes(data[j + 1:j + 3], "big")
                    name = data[j + 3:j + 3 + n]
                    if len(name) == n:
                        return _hostname(name.decode("ascii", "replace"))
                return None
            i += 4 + size
    except IndexError:
        return None
    return None


_METHODS = (b"GET ", b"POST ", b"HEAD ", b"PUT ", b"DELETE ", b"OPTIONS ", b"PATCH ", b"CONNECT ")


def http_host(data: bytes) -> str | None:
    """Plain HTTP's Host header, when the bytes are the start of a request."""
    if not data.startswith(_METHODS):
        return None
    m = re.search(rb"\r\nhost:[ \t]*([^\r\n]+)", data[:2048], re.I)
    if not m:
        return None
    v = m.group(1).decode("ascii", "replace").strip()
    if v.startswith("["):                        # an IPv6 address, with or without a port
        v = v[1:].split("]", 1)[0]
    elif v.count(":") == 1:                      # host:port
        v = v.split(":", 1)[0]
    return _hostname(v)


def _hostname(s: str) -> str | None:
    s = s.strip().rstrip(".").lower()
    return s if re.fullmatch(r"[a-z0-9_.\[\]:-]{1,253}", s) else None


QTYPES = {1: "A", 28: "AAAA", 5: "CNAME", 12: "PTR", 15: "MX", 16: "TXT", 33: "SRV", 65: "HTTPS", 64: "SVCB",
          255: "ANY"}


def dns(msg: bytes) -> dict | None:
    """A DNS message's id, whether it's an answer, its question, and the addresses it answers
    with (as far as the bytes kept go). An answer without a question (mDNS's) is named after
    its first record."""
    if len(msg) < 12:
        return None
    ident, flags, qd, an = struct.unpack("!HHHH", msg[:8])
    if qd < 1 and not (an and flags & 0x8000):
        return None
    try:
        at, q, qtype, questions = 12, "", 0, []
        for k in range(min(qd, 16)):             # one in unicast DNS; mDNS asks several at once
            name, at = _name(msg, at)
            t = struct.unpack("!H", msg[at:at + 2])[0] if at + 2 <= len(msg) else 0
            at += 4
            questions.append((name, QTYPES.get(t, str(t))))
            if k == 0:
                q, qtype = name, t
        if qd > 16:
            an = 0                               # the answers are past questions not read
        addrs = []
        for _ in range(min(an, 50)):
            rname, at = _name(msg, at)
            if at + 10 > len(msg):
                break
            rtype, _, _, rdlen = struct.unpack("!HHIH", msg[at:at + 10])
            if not q:
                q, qtype = rname, rtype
            at += 10
            rd = msg[at:at + rdlen]
            if rtype == 1 and rdlen == 4 and len(rd) == 4:
                addrs.append(str(ipaddress.IPv4Address(rd)))
            elif rtype == 28 and rdlen == 16 and len(rd) == 16:
                addrs.append(str(ipaddress.IPv6Address(rd)))
            at += rdlen
    except (ValueError, IndexError, struct.error):
        return None
    return {"id": ident, "answer": bool(flags & 0x8000), "rcode": flags & 0xF, "name": q,
            "type": QTYPES.get(qtype, str(qtype)), "addrs": addrs, "answers": an,
            "questions": questions or [(q, QTYPES.get(qtype, str(qtype)))]}


def mdns(msg: bytes) -> dict | None:
    """An mDNS message that's a lookup: a question or an answer for a host's name under
    .local (A, AAAA, ANY). Service browsing (_ssh._tcp.local and the like) and anything else
    is the network's own chatter: None."""
    m = dns(msg)
    if not m:
        return None

    def host(name: str, t: str) -> bool:
        n = name.rstrip(".").lower()
        return t in ("A", "AAAA", "ANY") and n.endswith(".local") and not n.startswith("_") and "._" not in n
    qs = [(n, t) for n, t in m["questions"] if host(n, t)]
    if not qs:
        return None
    return {**m, "name": qs[0][0], "type": qs[0][1], "questions": qs, "mdns": True}


def packet(frame: bytes, length: int, net: Net = SLIRP) -> dict | None:
    """An Ethernet frame's gist: who sent it (the guest or the network), the protocol, the
    addresses and ports, TCP flags, and the DNS message in it. None for what isn't IP (ARP)."""
    if len(frame) < 14:
        return None
    out = {"from_guest": net.from_guest(frame), "len": length}
    etype, at = struct.unpack("!H", frame[12:14])[0], 14
    if etype == 0x8100 and len(frame) >= 18:             # a VLAN tag
        etype, at = struct.unpack("!H", frame[16:18])[0], 18
    if etype == 0x0800:
        if len(frame) < at + 20:
            return None
        ihl = (frame[at] & 0x0F) * 4
        proto = frame[at + 9]
        out["src"] = str(ipaddress.IPv4Address(frame[at + 12:at + 16]))
        out["dst"] = str(ipaddress.IPv4Address(frame[at + 16:at + 20]))
        at += ihl
    elif etype == 0x86DD:
        if len(frame) < at + 40:
            return None
        proto = frame[at + 6]
        out["src"] = str(ipaddress.IPv6Address(frame[at + 8:at + 24]))
        out["dst"] = str(ipaddress.IPv6Address(frame[at + 24:at + 40]))
        at += 40
        # Extension headers (hop-by-hop, routing, destination options): skipped over.
        while proto in (0, 43, 60) and len(frame) >= at + 2:
            proto, at = frame[at], at + 8 + frame[at + 1] * 8
    else:
        return None
    if proto == 6 and len(frame) >= at + 14:
        out["proto"] = "tcp"
        out["sport"], out["dport"] = struct.unpack("!HH", frame[at:at + 4])
        flags = frame[at + 13]
        out["syn"], out["ack"], out["rst"] = bool(flags & 0x02), bool(flags & 0x10), bool(flags & 0x04)
        # The name the guest asked for, from the start of what it sends: TLS's server name
        # (in the clear in its hello), or plain HTTP's Host header.
        payload = frame[at + (frame[at + 12] >> 4) * 4:]
        if out["from_guest"] and len(payload) > 5:
            host = tls_server_name(payload) if payload[0] == 0x16 else http_host(payload)
            if host:
                out["host"], out["host_via"] = host, "tls" if payload[0] == 0x16 else "http"
    elif proto == 17 and len(frame) >= at + 8:
        out["proto"] = "udp"
        out["sport"], out["dport"] = struct.unpack("!HH", frame[at:at + 4])
        if 53 in (out["sport"], out["dport"]):
            out["dns"] = dns(frame[at + 8:])
        elif out["dport"] == 5353:
            out["dns"] = mdns(frame[at + 8:])
    elif proto in (1, 58):
        out["proto"] = "icmp" if proto == 1 else "icmpv6"
        out["icmp_type"] = frame[at] if len(frame) > at else None
    else:
        out["proto"] = str(proto)
    return out


# ---- summing up -----------------------------------------------------------------------------

def kind_of(remote: str, rport: int | None, proto: str, forwards: set[int], guest_port: int | None,
            net: Net = SLIRP) -> str:
    """What a destination is: internet (anything beyond slirp), host (this computer through
    10.0.2.2), dns (slirp's resolver), wjtest (SSH in, the forwards, the progress endpoint),
    setup (DHCP, IPv6 neighbour and router discovery, link-local addresses)."""
    if (net.progress and remote == net.progress
            or guest_port is not None and (guest_port == 22 or guest_port in forwards) and remote in net.host):
        return "wjtest"
    if proto == "udp" and (rport in (67, 68, 546, 547)):
        return "setup"
    if proto == "icmpv6":
        return "setup"
    if remote in net.dns and rport == 53:
        return "dns"
    if remote in net.host:
        return "host"
    with contextlib.suppress(ValueError):
        a = ipaddress.ip_address(remote)
        if a.is_multicast or remote in ("255.255.255.255", "0.0.0.0", "::"):
            return "setup"
        if a.is_link_local and net is not SLIRP:
            return "setup"                       # no DHCP answer (a blocked network): self-assigned
    return "internet"


class Activity:
    """Packets summed up: per destination (protocol, address, port: what the guest talks to),
    and the guest's DNS lookups."""

    def __init__(self, forwards: list[int] | tuple = (), net: Net = SLIRP):
        self.net = net
        self.flows: dict[tuple, dict] = {}
        self.lookups: dict[tuple, dict] = {}
        self.names: dict[str, str] = {}          # address -> the name a lookup gave it
        self.forwards = set(forwards)
        self.packets = 0
        self.skipped = 0                         # packets that couldn't be read
        self.since: float | None = None
        self.last: float | None = None

    def add(self, ts: float, p: dict | None) -> None:
        if p is None or "proto" not in p:
            return
        self.packets += 1
        self.since = self.since or ts
        self.last = ts
        out = p["from_guest"]
        remote = p["dst"] if out else p["src"]
        rport = p.get("dport" if out else "sport")
        gport = p.get("sport" if out else "dport")
        proto = p["proto"]
        # A connection in through a forward (SSH): the guest's port is what it's about; the
        # host's is a different one each time.
        inbound_fwd = remote in self.net.host and gport is not None and (gport == 22 or gport in self.forwards)
        key = (proto, remote, gport if inbound_fwd else rport)
        f = self.flows.get(key)
        if f is None:
            if len(self.flows) >= MAX_FLOWS:
                del self.flows[min(self.flows, key=lambda k: self.flows[k]["last"])]
            f = self.flows[key] = {"proto": proto, "addr": remote, "port": key[2], "first": ts, "last": ts,
                                   "out_packets": 0, "in_packets": 0, "out_bytes": 0, "in_bytes": 0,
                                   "attempts": 0, "refused": 0, "inbound": inbound_fwd,
                                   "kind": kind_of(remote, rport, proto, self.forwards, gport, self.net)}
        f["last"] = ts
        side = "out" if out else "in"
        f[f"{side}_packets"] += 1
        f[f"{side}_bytes"] += p["len"]
        if proto == "tcp":
            if out and p.get("syn") and not p.get("ack"):
                f["attempts"] += 1                       # a connection started (or retried)
            if not out and p.get("rst"):
                f["refused"] += 1
        elif out and proto == "udp" and not p.get("dns"):
            f["attempts"] = f["attempts"] or 1
        if p.get("host") and not f.get("host"):
            f["host"], f["host_via"] = p["host"], p["host_via"]
        m = p.get("dns")
        if m:
            self._dns(ts, m, out)

    def _dns(self, ts: float, m: dict, out: bool) -> None:
        for name, t in m.get("questions") or [(m["name"], m["type"])]:
            self._question(ts, {**m, "name": name, "type": t}, out)

    def _question(self, ts: float, m: dict, out: bool) -> None:
        key = (m["name"].lower(), m["type"])
        x = self.lookups.get(key)
        if x is None and m.get("mdns") and (m["answer"] or not out):
            return                               # mDNS: an answer (or a guest's own) for a name nobody here asked
        if x is None:
            if len(self.lookups) >= MAX_DNS:
                del self.lookups[min(self.lookups, key=lambda k: self.lookups[k]["last"])]
            x = self.lookups[key] = {"name": m["name"], "type": m["type"], "first": ts, "last": ts, "asked": 0,
                                     "answered": 0, "failed": 0, "addrs": []}
            if m.get("mdns"):
                x["mdns"] = True                 # multicast DNS (.local): asked of the local network
        x["last"] = ts
        if out and not m["answer"]:
            x["asked"] += 1
        elif not out and m["answer"]:
            x["answered"] += 1
            if m["rcode"]:
                x["failed"] += 1
            for a in m["addrs"]:
                self.names[a] = m["name"]
                if a not in x["addrs"]:
                    x["addrs"] = (x["addrs"] + [a])[-8:]

    FLOW_COUNTS = ("out_packets", "in_packets", "out_bytes", "in_bytes", "attempts", "refused")
    LOOKUP_COUNTS = ("asked", "answered", "failed")

    def snapshot(self) -> dict:
        """The counts now, to sum up only what comes after (summary(base=)): a mark."""
        return {"packets": self.packets, "at": self.last, "wall": time.time(),
                "flows": {k: {c: f[c] for c in self.FLOW_COUNTS} for k, f in self.flows.items()},
                "lookups": {k: {c: x[c] for c in self.LOOKUP_COUNTS} for k, x in self.lookups.items()}}

    def summary(self, base: dict | None = None, top: dict | None = None) -> dict:
        """Everything so far, or with `base` (a snapshot) only what changed since: each count
        less what it was then, the destinations and lookups that didn't change left out. With
        `top` (a later snapshot), what changed between the two (one check's, say)."""
        flows = []
        for k, f in self.flows.items():
            if top is not None:
                if k not in top["flows"]:
                    continue                     # not seen yet by then
                f = {**f, **top["flows"][k]}
            if base is not None:
                was = base["flows"].get(k)
                if was:
                    f = {**f, **{c: f[c] - was[c] for c in self.FLOW_COUNTS}}
                    if not f["out_packets"] and not f["in_packets"]:
                        continue
            answered = f["in_packets"] > 0 and not (f["proto"] == "tcp" and f["refused"] and f["in_packets"] == f["refused"])
            state = "answered" if answered else "refused" if f["refused"] else "no answer" if f["out_packets"] else "in only"
            # Its name: what the guest asked the server for (TLS, HTTP), else what a lookup gave
            # for the address (which may be another name of a shared server).
            name, via = (f["host"], f["host_via"]) if f.get("host") else (self.names.get(f["addr"], ""), "dns")
            flows.append({**f, "name": name, "name_via": via if name else "", "state": state})
        flows.sort(key=lambda f: -f["last"])
        lookups = []
        for k, x in self.lookups.items():
            if top is not None:
                if k not in top["lookups"]:
                    continue
                x = {**x, **top["lookups"][k]}
            if base is not None:
                was = base["lookups"].get(k)
                if was:
                    x = {**x, **{c: x[c] - was[c] for c in self.LOOKUP_COUNTS}}
                    if not x["asked"] and not x["answered"]:
                        continue
            lookups.append({**x, "state": "answered" if x["answered"] > x["failed"] else "failed" if x["failed"] else "no answer"})
        lookups.sort(key=lambda x: -x["last"])
        packets = (top["packets"] if top else self.packets) - (base["packets"] if base else 0)
        return {"packets": packets, "since": base["at"] if base else self.since,
                "last": top["at"] if top else self.last, "flows": flows, "lookups": lookups}


# ---- QEMU -----------------------------------------------------------------------------------

def user_netdev(sock: str) -> str:
    """The id of the VM's user-mode network backend (slirp): `info network` lists it, also for
    a VM started without naming it (QEMU makes one up then, #net<N>)."""
    from ..providers import qmp
    text = qmp.command(sock, "human-monitor-command", {"command-line": "info network"}, timeout=10)
    for line in str(text).splitlines():
        m = re.match(r"^\s*\\?\s*(\S+?):\s*index=\d+,type=user\b", line)
        if m:
            return m.group(1)
    raise RuntimeError("the VM has no user-mode network to watch")


def objects(sock: str) -> set[str]:
    from ..providers import qmp
    return {o["name"] for o in qmp.command(sock, "qom-list", {"path": "/objects"}, timeout=10)}


def add_dump(sock: str, ident: str, netdev: str, file: Path, maxlen: int | None) -> None:
    from ..providers import qmp
    args = {"qom-type": "filter-dump", "id": ident, "netdev": netdev, "file": str(file)}
    if maxlen:
        args["maxlen"] = maxlen
    qmp.command(sock, "object-add", args, timeout=10)


def del_dump(sock: str, ident: str) -> None:
    from ..providers import qmp
    qmp.command(sock, "object-del", {"id": ident}, timeout=10)


def boot_args(netdev: str, file: Path) -> list[str]:
    """Watching from boot (a machine with its network blocked): the filter on QEMU's command
    line, adopted by the first Watcher."""
    return ["-object", f"filter-dump,id={WATCH_ID},netdev={netdev},file={file},maxlen={SNAP}"]


class QemuCapture:
    """Captures of a QEMU VM's packets: filter-dump objects on its user-mode network, by QMP."""

    def __init__(self, sock: str):
        self.sock = sock

    def ids(self) -> set[str]:
        return objects(self.sock)

    def add(self, ident: str, file: Path, snap: int | None) -> None:
        add_dump(self.sock, ident, user_netdev(self.sock), file, snap)

    def remove(self, ident: str) -> None:
        del_dump(self.sock, ident)

    def alive(self) -> bool:
        return Path(self.sock).exists()


class VzCapture:
    """Captures of a macOS VM's packets, by wjtest-vz (its control socket): only while the
    machine's network is blocked (its frames come through wjtest-vz then; on Apple's NAT they
    don't)."""

    def __init__(self, sock: Path):
        self.sock = sock

    def _ctl(self, cmd: str, **args) -> dict:
        from ..providers import vz
        out = vz.control(self.sock, cmd, timeout=10, **args)
        if out.get("error"):
            raise RuntimeError(out["error"])
        return out

    def ids(self) -> set[str]:
        return set(self._ctl("captures").get("ids") or [])

    def add(self, ident: str, file: Path, snap: int | None) -> None:
        self._ctl("capture", id=ident, file=str(file), snap=int(snap or 0))

    def remove(self, ident: str) -> None:
        self._ctl("uncapture", id=ident)

    def alive(self) -> bool:
        return self.sock.exists()


# A macOS VM on Apple's NAT: its packets on the host's NAT bridge, by tcpdump through the root
# helper node install puts there (recipes/macos/wjtest-netcap): one tcpdump per capture, its
# frames filtered by the VM's MAC address.
NETCAP = Path("/usr/local/libexec/wjtest-netcap")
NETCAP_VIA = ["sudo", "-n"]        # how it's run (the tests run a stand-in directly)
NAT_NET = "192.168.64."            # Apple's NAT (vmnet's shared network), its default
_host_caps: dict[tuple[str, str], tuple] = {}   # (mac, id) -> (Popen, file)


def nat_bridge() -> tuple[str, str]:
    """(the bridge Apple's NAT runs on, its address: the VMs' gateway and DNS), ("", "") when
    none runs (no VM on NAT yet)."""
    import subprocess
    out = subprocess.run(["ifconfig"], capture_output=True, text=True).stdout
    for block in re.split(r"\n(?=\S)", out):
        name = block.split(":", 1)[0]
        m = re.search(r"\binet (\d+\.\d+\.\d+\.\d+)", block)
        if re.fullmatch(r"bridge\d+", name) and m and (m.group(1).startswith(NAT_NET) or "member: vmenet" in block):
            return name, m.group(1)
    return "", ""


class HostCapture:
    """Captures of a macOS VM's packets on Apple's NAT, from the host's bridge (wjtest-netcap,
    through sudo): the same ids, files and snapshot lengths as the other sources."""

    def __init__(self, mac: str, sock: Path):
        self.mac, self.sock = mac.lower(), sock

    def ids(self) -> set[str]:
        return {i for (m, i), (p, _f) in list(_host_caps.items()) if m == self.mac and p.poll() is None}

    def add(self, ident: str, file: Path, snap: int | None) -> None:
        import subprocess
        if not NETCAP.exists():
            raise RuntimeError("this Mac can't watch VMs on Apple's NAT yet: sudo wjtest node install sets it up "
                               "(or block the machine's network: those are watched without it)")
        bridge, _ = nat_bridge()
        if not bridge:
            raise RuntimeError("no NAT bridge on this Mac (the VM's network isn't up yet)")
        self.remove(ident)
        p = subprocess.Popen([*NETCAP_VIA, str(NETCAP), bridge, self.mac, str(snap or 0), str(file)],
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        for _ in range(20):                      # it opens the bridge and the file, or says why not
            if p.poll() is not None or Path(file).exists():
                break
            time.sleep(0.1)
        if p.poll() is not None:
            err = (p.stderr.read() or b"").decode(errors="replace").strip()
            raise RuntimeError(f"wjtest-netcap: {err[-300:] or 'it stopped at once'}"
                               + (" (its sudoers rule: sudo wjtest node install)" if "password" in err else ""))
        _host_caps[(self.mac, ident)] = (p, Path(file))

    def remove(self, ident: str) -> None:
        import subprocess
        x = _host_caps.pop((self.mac, ident), None)
        if not x:
            return
        p, file = x
        # tcpdump runs as this user once it has opened the bridge (-Z): stopped by its file's name.
        subprocess.run(["pkill", "-TERM", "-U", str(__import__("os").getuid()), "-f", f"tcpdump .*-w {file} "],
                       capture_output=True)
        with contextlib.suppress(Exception):
            p.wait(5)

    def alive(self) -> bool:
        return Path(self.sock).exists()


class ContainerCapture:
    """Captures of a container's packets: a container sharing its network, as root with NET_RAW,
    running the agent's netcap.py (from the check bundle it mounts) and writing pcap to a file
    here; one per capture, named after it. Gone when the container is."""

    def __init__(self, engine: str, container: str, image: str, bundle: Path):
        self.engine, self.container, self.image, self.bundle = engine, container, image, bundle
        self._procs: dict[str, tuple] = {}

    def _name(self, ident: str) -> str:
        return f"{self.container}-{ident}"[:120]

    def ids(self) -> set[str]:
        return {i for i, (p, _f) in self._procs.items() if p.poll() is None}

    def add(self, ident: str, file: Path, snap: int | None) -> None:
        import subprocess
        self.remove(ident)
        fh = open(file, "wb")
        p = subprocess.Popen([self.engine, "run", "--rm", "--name", self._name(ident), "--network", f"container:{self.container}",
                              "--user", "0", "--cap-add", "NET_RAW", "--entrypoint", "/wjtest/python",
                              "-v", f"{self.bundle}:/checks:ro", self.image, "/checks/netcap.py", str(snap or SNAP)],
                             stdin=subprocess.DEVNULL, stdout=fh, stderr=subprocess.PIPE)
        fh.close()
        for _ in range(150):                     # its pcap header: it captures from then on
            if p.poll() is not None or Path(file).stat().st_size >= 24:
                break
            time.sleep(0.1)
        if p.poll() is not None or Path(file).stat().st_size < 24:
            err = (p.stderr.read() if p.poll() is not None else b"") or b""
            with contextlib.suppress(Exception):
                p.kill()
            raise RuntimeError(f"capturing {self.container}'s packets failed: {err.decode(errors='replace').strip()[-300:] or 'no start'}")
        self._procs[ident] = (p, Path(file))

    def remove(self, ident: str) -> None:
        import subprocess
        x = self._procs.pop(ident, None)
        subprocess.run([self.engine, "rm", "-f", self._name(ident)], capture_output=True)
        if x:
            with contextlib.suppress(Exception):
                x[0].wait(5)

    def alive(self) -> bool:
        import subprocess
        r = subprocess.run([self.engine, "inspect", "-f", "{{.State.Running}}", self.container], capture_output=True, text=True)
        return r.stdout.strip() == "true"

    def remove_all(self) -> None:
        """Every capture of its container's, the ones this one started or not (one a rotation
        started as the watch ended): they outlive the container otherwise."""
        for ident in list(self._procs):
            self.remove(ident)
        for name in helpers(self.engine, self.container):
            import subprocess
            subprocess.run([self.engine, "rm", "-f", name], capture_output=True)


def helpers(engine: str, container: str = "") -> list[str]:
    """The capture helpers there are (of that container, or every one), running or not."""
    import subprocess
    r = subprocess.run([engine, "ps", "-a", "--filter", f"name={container or 'wjtest-'}", "--format", "{{.Names}}"],
                       capture_output=True, text=True)
    return [n for n in r.stdout.split() if is_capture_helper(n) and (not container or n.startswith(f"{container}-"))]


def remove_orphan_helpers(engine: str) -> list[str]:
    """Capture helpers whose container is gone (left by a watch that ended badly): removed."""
    import subprocess
    found = helpers(engine)
    if not found:
        return []
    r = subprocess.run([engine, "ps", "-a", "--format", "{{.Names}}"], capture_output=True, text=True)
    have = set(r.stdout.split())
    gone = [n for n in found if re.sub(rf"-(?:{WATCH_ID}|{RECORD_ID})(?:-\d+)?$", "", n) not in have]
    for n in gone:
        subprocess.run([engine, "rm", "-f", n], capture_output=True)
    return gone


def container_net(engine: str, container: str) -> Net:
    """A running container's network as the watcher reads it: its gateway (this computer), its
    DNS servers (/etc/resolv.conf there), its MAC address (which frames are its own)."""
    import json as _json
    import subprocess
    r = subprocess.run([engine, "inspect", container], capture_output=True, text=True)
    try:
        info = _json.loads(r.stdout)[0].get("NetworkSettings") or {}
    except (ValueError, IndexError):
        info = {}
    nets = list((info.get("Networks") or {}).values())
    gw = info.get("Gateway") or next((n.get("Gateway") for n in nets if n.get("Gateway")), "")
    mac = info.get("MacAddress") or next((n.get("MacAddress") for n in nets if n.get("MacAddress")), "")
    conf = subprocess.run([engine, "exec", container, "cat", "/etc/resolv.conf"], capture_output=True, text=True).stdout
    dns = [ln.split()[1] for ln in conf.splitlines() if ln.startswith("nameserver") and len(ln.split()) > 1]
    try:
        guest = mac_bytes(mac) if mac else None
    except ValueError:
        guest = None
    return Net(host=[gw] if gw else (), dns=dns, guest_mac=guest)


def capture_of(x) -> QemuCapture | VzCapture:
    """A capture source, from one or from a QEMU VM's QMP socket path."""
    return QemuCapture(x) if isinstance(x, str) else x


# ---- which process: from inside a Linux guest -------------------------------------------------

TRACE = Path(__file__).parent.parent / "recipes" / "netwatch" / "connections.bt"
TRACE_WINDOWS = TRACE.with_name("connections.ps1")
TRACE_MACOS = TRACE.with_name("connections-macos.pl")
MAX_PROC_KEYS = 4000
ANCESTORS = 5                    # names kept above a process's parent (grandparent first)
IDLE = 15 * 60                   # a watch nobody asked about for this long stops (recordings aside)


def norm_addr(a: str) -> str:
    """One spelling of an address on both sides (an IPv4-mapped IPv6 one as IPv4)."""
    try:
        ip = ipaddress.ip_address(a)
    except ValueError:
        return a
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        return str(ip.ipv4_mapped)
    return str(ip)


def _is_addr(a: str) -> bool:
    try:
        ipaddress.ip_address(a)
        return True
    except ValueError:
        return False


def _loopback(a: str) -> bool:
    with contextlib.suppress(ValueError):
        return ipaddress.ip_address(a).is_loopback
    return False


class ProcLog:
    """Which process made each connection and lookup in a guest, for as long as the watch lasts,
    its lines read as they come over SSH. `argv(command)` is the SSH command line (on Linux
    with a terminal, so the trace ends with the connection).

    Linux: connections.bt run by bpftrace as root (wjtest's setup installs it where it can).
    Windows (windows=True): connections.ps1 in PowerShell as tester, an administrator: the
    Filtering Platform's and the DNS client's events, which it switches on, and stop() sets
    back. Its lines carry the event's time by the guest's clock, which its keep-alives
    (". <ms>" each second) give the difference to: so a check's start and end (marks) divide
    them as closely as they're timed, not by when they arrived.

    macOS (macos=True): tcpdump on Apple's pktap interface, which gives each packet's process,
    as root (tester's sudo), through connections-macos.pl: the same lines, timed the same way.
    Only what reaches an interface: a connection refused inside the guest (no route) isn't seen."""

    def __init__(self, argv, env: dict | None = None, windows: bool = False, macos: bool = False,
                 container: bool = False):
        """container: in a container, the agent's netprocs.py (its sockets, sampled)."""
        self.argv, self.env, self.windows, self.macos, self.container = argv, env, windows, macos, container
        self.state = "starting"          # starting, running, unavailable (no bpftrace), failed
        self.error = ""
        self.ran = False                 # it was running at some point (a container's ends with it)
        self.conns: dict[tuple, dict] = {}     # (proto, address, port) -> {procs: {(comm, pid): {...}}}
        self.names: dict[str, dict] = {}       # name (lower case) -> {name, procs}
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._proc = None
        self._skews: list[float] = []          # this computer's clock less the guest's, per keep-alive
        self.heard = 0.0                       # the guest's latest keep-alive, in this computer's time
        self.restored = threading.Event()      # Windows: the auditing set back (stop())

    def start(self) -> None:
        threading.Thread(target=self._run, daemon=True, name="netwatch-procs").start()

    def stop(self) -> None:
        if self._stop.is_set():
            return
        self._stop.set()
        p = self._proc
        if p and p.poll() is None:
            with contextlib.suppress(OSError):
                p.terminate()
        if self.windows:
            # Windows' sshd leaves the trace running: end it, and set the auditing back as it was.
            threading.Thread(target=self._restore, daemon=True, name="netwatch-restore").start()

    def _restore(self) -> None:
        import subprocess
        with contextlib.suppress(Exception):
            subprocess.run(self.argv(self.command("restore")), stdin=subprocess.DEVNULL, capture_output=True,
                           env=self.env, timeout=60)
        self.restored.set()

    def command(self, mode: str = "trace") -> str:
        import base64
        if self.container:
            return "exec env -u PYTHONPATH -u PYTHONHOME /wjtest/python /checks/netprocs.py"
        if self.windows:
            # One command line (PowerShell is the guest's SSH shell): the script as UTF-16, base64.
            text = f"$Mode = '{'restore' if mode == 'restore' else 'trace'}'\n" + TRACE_WINDOWS.read_text()
            script = base64.b64encode(text.encode("utf-16-le")).decode()
            return f"powershell -NoProfile -NonInteractive -ExecutionPolicy Bypass -EncodedCommand {script}"
        if self.macos:
            script = base64.b64encode(TRACE_MACOS.read_bytes()).decode()
            # tcpdump as root, the script as tester (a file of its own, as below).
            return ("sudo -n true 2>/dev/null || { echo WJTEST-NO-ADMIN; exit 3; }; "
                    "f=$(mktemp -t wjtest-connections) || exit 4; "
                    f"echo {script} | base64 -D > \"$f\" && "
                    "sudo -n tcpdump -i pktap,all -k -n -l --immediate-mode -tt -s 256 2>/dev/null | perl \"$f\"")
        script = base64.b64encode(TRACE.read_bytes()).decode()
        # A file of its own (mktemp), not a fixed name in /tmp another account could swap
        # between writing it and running it as root.
        return ("command -v bpftrace >/dev/null || { echo WJTEST-NO-BPFTRACE; exit 3; }; "
                "f=$(mktemp \"${TMPDIR:-/tmp}/wjtest-connections.XXXXXX\") || exit 4; "
                f"echo {script} | base64 -d > \"$f\" && exec sudo -n bpftrace \"$f\"")

    def _run(self) -> None:
        import subprocess
        while not self._stop.is_set():
            try:
                self._proc = subprocess.Popen(self.argv(self.command()), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                              stderr=subprocess.STDOUT, env=self.env)
                tail = []
                for raw in self._proc.stdout:
                    line = raw.decode(errors="replace").rstrip("\r\n")
                    if line.startswith("WJTEST-NO-BPFTRACE"):
                        self.state, self.error = "unavailable", "bpftrace isn't in the guest (wjtest's setup installs it: rebuild the setup)"
                        return
                    if line.startswith("WJTEST-NO-ADMIN"):
                        self.state, self.error = "unavailable", (
                            "the guest's account can't use sudo without a password (for tcpdump)" if self.macos else
                            "the guest's account can't read its audit events (not an administrator)")
                        return
                    if line == "." or line.startswith(". "):     # the Windows trace's keep-alive
                        self.keepalive(line, time.time())
                        continue
                    if line.startswith("Attaching"):
                        self.state, self.error, self.ran = "running", "", True
                        continue
                    if not self.feed(line, time.time()) and line.strip():
                        tail = (tail + [line])[-5:]
                rc = self._proc.wait()
            except Exception as e:  # noqa: BLE001 - no SSH port yet (booting), ssh missing: tried again
                rc, tail = -1, [str(e)]
            if self._stop.is_set():
                return
            if rc == 0 and self.windows and self.state == "running":
                continue                         # the Windows trace's ten minutes are up: the next one
            self.state, self.error = "failed", (" ".join(tail) or f"the trace ended (exit {rc})")[-400:]
            self._stop.wait(15)                  # SSH not up yet (booting), or a hiccup: again

    def keepalive(self, line: str, now: float) -> None:
        """". <ms>": the guest is there, and its clock (the least difference of the last 30, as
        the one that came quickest)."""
        self.heard = now
        ms = line[2:].strip()
        if ms.isdigit():
            self._skews = (self._skews + [now - int(ms) / 1000])[-30:]

    def when(self, ms: str, now: float) -> float:
        """An event's time (the guest's Unix ms) in this computer's time; `now` if it can't say."""
        if not ms.isdigit() or not self._skews:
            return now
        return min(now, int(ms) / 1000 + min(self._skews))

    def wait_heard(self, t: float, timeout: float = 4.0) -> None:
        """A trace with keep-alives (Windows, macOS): waits (a few seconds at most) for one after
        t, so the events up to t have come (they're sent before it)."""
        t0 = time.time()
        while (self._skews and self.state == "running" and self.heard < t + 0.5
               and time.time() - t0 < timeout and not self._stop.is_set()):
            time.sleep(0.1)

    def feed(self, line: str, now: float) -> bool:
        """One line of connections.bt's; False when it isn't one. The guest writes these: each
        field is cut short (names, a looked-up name) so none can grow the daemon's memory.
        "@<ms>\t" first: when it happened, by the guest's clock (the Windows trace)."""
        if len(line) > 2048:
            return False
        f = [x[:255] for x in line.split("\t")]
        if f[0].startswith("@"):
            now, f = self.when(f[0][1:], now), f[1:]
            if not f:
                return False
        if f[0] == "N" and len(f) >= 10 and f[2].isdigit() and f[6].isdigit():
            key, proc = (f[1], norm_addr(f[5]), int(f[6])), (f[3], int(f[2]), f[8], _ancestors(f[9:]))
            with self._lock:
                self._add(self.conns, key, proc, now, {})
            return True
        if f[0] == "D" and len(f) >= 8 and f[2].isdigit():
            name = f[4].strip().rstrip(".")
            if name and not _is_addr(name):          # an address "looked up" (sshd's reverse check): no lookup
                with self._lock:
                    self._add(self.names, name.lower(), (f[3], int(f[2]), f[6], _ancestors(f[7:])), now, {"name": name})
            return True
        return False

    @staticmethod
    def _add(table: dict, key, proc: tuple, now: float, extra: dict) -> None:
        x = table.get(key)
        if x is None:
            if len(table) >= MAX_PROC_KEYS:
                del table[min(table, key=lambda k: table[k]["last"])]
            x = table[key] = {**extra, "first": now, "last": now, "procs": {}}
        x["first"], x["last"] = min(x["first"], now), max(x["last"], now)     # the guest's times may come out of order
        comm, pid, parent, ancestors = proc
        p = x["procs"].get((comm, pid))
        if p is None:
            p = x["procs"][(comm, pid)] = {"comm": comm, "pid": pid, "parent": parent,
                                           "grandparent": ancestors[0] if ancestors else "?",
                                           "ancestors": list(ancestors), "first": now, "last": now, "count": 0}
        p["first"], p["last"] = min(p["first"], now), max(p["last"], now)
        p["count"] += 1

    def attach(self, summary: dict, since: float | None, kinds, until: float | None = None) -> dict:
        """The summary with each destination's and lookup's processes, plus what the guest tried
        that never reached the wire: connections as "not sent", lookups as "not sent" or
        "cached" (looked up on the wire earlier in the watch). With since and until, only what
        was seen between them (from a process's first to its last time, as far as it's known)."""
        def within(x) -> bool:
            return (since is None or x["last"] >= since) and (until is None or x["first"] <= until)

        def procs(x):
            return sorted((dict(p) for p in x["procs"].values() if within(p)), key=lambda p: -p["last"])

        def before(x):
            # A destination on the wire in the range with no process seen in it: one seen
            # earlier still sending (a UDP send is told once per ten seconds, a TCP connection once).
            ps = [p for p in x["procs"].values() if until is None or p["first"] <= until]
            return sorted((dict(p) for p in ps), key=lambda p: -p["last"])[:3]
        with self._lock:
            seen = set()
            for f in summary["flows"]:
                key = (f["proto"], norm_addr(f["addr"]), f["port"])
                seen.add(key)
                x = self.conns.get(key)
                f["processes"] = (procs(x) or before(x)) if x else []
            for key, x in self.conns.items():
                if key in seen or not within(x):
                    continue
                proto, addr, port = key
                local = _loopback(addr)
                if local and port != 53:
                    continue                     # within the guest: not the network
                ps = procs(x)
                summary["flows"].append({"proto": proto, "addr": addr, "port": port, "first": x["first"], "last": x["last"],
                                         "out_packets": 0, "in_packets": 0, "out_bytes": 0, "in_bytes": 0,
                                         "attempts": sum(p["count"] for p in ps), "refused": 0, "inbound": False,
                                         "kind": "dns" if local else kinds(addr, port, proto), "name": "",
                                         # A lookup through the guest's own resolver (127.0.0.53): it asks on.
                                         "state": "local resolver" if local else "not sent", "processes": ps})
            names = {}
            for x in summary["lookups"]:
                names.setdefault(x["name"].lower().rstrip("."), []).append(x)
            for name, x in self.names.items():
                if not within(x):
                    continue
                ps = procs(x)
                if name in names:
                    for lk in names[name]:
                        lk["processes"] = ps
                else:
                    summary["lookups"].append({"name": x["name"], "type": "", "first": x["first"], "last": x["last"],
                                               "asked": sum(p["count"] for p in ps), "answered": 0, "failed": 0, "addrs": [],
                                               "state": "cached" if name in kinds.wire_names else "not sent",
                                               "processes": ps})
            for lk in summary["lookups"]:
                lk.setdefault("processes", [])
        summary["flows"].sort(key=lambda f: -f["last"])
        summary["lookups"].sort(key=lambda x: -x["last"])
        summary["procs"] = {"state": self.state, "error": self.error}
        return summary


def _ancestors(fields: list[str]) -> tuple[str, ...]:
    """The names above a parent, as a trace gives them: without the unknown, and without the
    kernel's swapper (above init, on Linux)."""
    out = []
    for a in fields[:ANCESTORS]:
        a = a.strip()
        if not a or a == "?" or a.startswith("swapper"):
            break
        out.append(a)
    return tuple(out)


class Watcher:
    """One VM's network, watched while it runs: QEMU writes headers to <instance>/net/watch-*.pcap,
    a thread reads them into an Activity. Ends when the VM stops (its QMP socket goes). With
    `proclog` (a guest's ProcLog), each destination says which processes it was. Stops by itself
    when nobody has asked about it for `idle` seconds (the Network tab closed, a check run
    over): `stopped_idle` then."""

    def __init__(self, sock, folder: Path, pid: int | None, forwards: list[int] | tuple = (),
                 booted: float | None = None, proclog: ProcLog | None = None, idle: float | None = IDLE,
                 net: Net = SLIRP):
        """sock: the capture source (QemuCapture, VzCapture), or a QEMU VM's QMP socket."""
        self.capture = capture_of(sock)
        self.folder, self.pid, self.booted = folder, pid, booted
        self.net = net
        self.proclog = proclog
        self.idle = idle
        self.touched = time.time()               # the last time anyone asked (summary, mark, ranges)
        self.stopped_idle = False
        self._io = threading.Lock()              # the file being read: the reader's, or a mark's catching up
        self._fh = None
        self._file: Path | None = None
        self._parser = Pcap()
        self.activity = Activity(forwards, net)
        self.started = time.time()
        self.error = ""
        self.running = False
        self._ident = ""
        self._n = 0
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._passes = 0                         # the reader's passes over the file, for flush()
        self.marks: dict[str, dict] = {}         # mark -> snapshot (summary(since=mark))

    def start(self) -> None:
        """Adopts the filter put there at boot, else adds one. Raises when QEMU refuses."""
        self.folder.mkdir(parents=True, exist_ok=True)
        boot = self.folder / "boot.pcap"
        if WATCH_ID in self.capture.ids() and boot.exists():
            self._ident, file = WATCH_ID, boot
            self.started = self.booted or self.started          # watched since the VM started
        else:
            file = self._next_file()
            self._ident = f"{WATCH_ID}-{self._n}"
            self.capture.add(self._ident, file, SNAP)
        self.running = True
        self._file = file
        self._thread = threading.Thread(target=self._run, daemon=True, name="netwatch")
        self._thread.start()
        if self.proclog:
            self.proclog.start()

    def _next_file(self) -> Path:
        self._n += 1
        return self.folder / f"watch-{self._n}.pcap"

    def stop(self, wait: float = 0) -> None:
        """Ends the watch. wait: up to that long for its thread to end, so a capture it was
        starting (a rotation's) is there to be removed."""
        self._stop.set()
        if self.proclog:
            self.proclog.stop()
        th = getattr(self, "_thread", None)
        if wait and th is not None and th is not threading.current_thread():
            th.join(wait)

    def flush(self) -> None:
        """Takes in what QEMU has written by now, here and now (QEMU writes each packet as it
        passes it on), rather than waiting for the reader's next pass."""
        with self._io:
            self._open()
            if self._fh is not None:
                self._read(self._fh, self._parser)

    def _open(self) -> None:
        if self._fh is None and self._file is not None and self._file.exists():
            self._fh = open(self._file, "rb")

    def mark(self) -> str:
        """A point to sum up from (summary(since=)): what the checks did, say. Exact for the
        packets (the file is read up to now first)."""
        self.touched = time.time()
        self.flush()
        with self._lock:
            if len(self.marks) >= MAX_MARKS:
                del self.marks[next(iter(self.marks))]
            ident = f"m{int(time.time() * 1000):x}{len(self.marks)}"
            self.marks[ident] = self.activity.snapshot()
        return ident

    def summary(self, since: str | None = None, until: str | None = None) -> dict:
        """Everything watched, or only what came after a mark, or between two (KeyError: a mark
        that isn't this watcher's)."""
        self.touched = time.time()
        if since and not until:
            self.flush()
        with self._lock:
            base = self.marks[since] if since else None
            top = self.marks[until] if until else None
            out = {**self.activity.summary(base, top), "watching": self.running, "started": self.started,
                   "error": self.error, "mark": since, "idle": self.stopped_idle}
            wire = {k[0] for k in self.activity.lookups}
        if self.proclog:
            fwd = self.activity.forwards

            def kinds(addr, port, proto):
                return kind_of(addr, port, proto, fwd, None, self.net)
            kinds.wire_names = wire
            out = self.proclog.attach(out, base["wall"] if base else None, kinds, top["wall"] if top else None)
        return classify(out)

    def ranges(self, pairs: list[tuple[str, str]]) -> list[dict | None]:
        """summary(since=a, until=b) for each pair (one per check); None for a pair with a mark
        that isn't this watcher's."""
        tops = [self.marks[b]["wall"] for _, b in pairs if b in self.marks]
        if self.proclog and tops:
            self.proclog.wait_heard(max(tops))       # the last check's events, from a trace that sends them in time
        out = []
        for a, b in pairs:
            try:
                out.append(self.summary(a, b))
            except KeyError:
                out.append(None)
        return out

    def _read(self, fh, parser: Pcap) -> None:
        data = fh.read()
        if data:
            recs = parser.feed(data)
            with self._lock:
                for ts, length, frame in recs:
                    try:
                        self.activity.add(ts, packet(frame, length, self.net))
                    except Exception:  # noqa: BLE001 - one odd packet (the guest's) never ends the watch
                        self.activity.skipped += 1

    def _run(self) -> None:
        try:
            while not self._stop.is_set():
                with self._io:
                    self._open()
                    if self._fh is not None:
                        self._read(self._fh, self._parser)
                        if self._fh.tell() > ROTATE:
                            self._rotate()
                if not (_alive(self.pid) if self.pid else self.capture.alive()):
                    break                                  # the VM stopped
                if self.idle and time.time() - self.touched > self.idle:
                    self.stopped_idle = True               # nobody's looking: the filter goes, as by hand
                    self._stop.set()
                    break
                self._passes += 1
                self._stop.wait(0.5)
            self.flush()
        except Exception as e:  # noqa: BLE001 - a broken file or QMP: said on the tab
            self.error = str(e)
        finally:
            with self._io:
                if self._fh is not None:
                    self._fh.close()
                    self._fh = None
            if self._stop.is_set():                        # stopped by hand: the filter goes too
                with contextlib.suppress(Exception):
                    self.capture.remove(self._ident)
            if self.proclog:
                self.proclog.stop()
            self.running = False
            for f in self.folder.glob("watch-*.pcap"):
                f.unlink(missing_ok=True)
            (self.folder / "boot.pcap").unlink(missing_ok=True)

    def _rotate(self) -> None:
        """QEMU on to a new file (the new filter first, so nothing is missed), the old one read
        to its end and removed. With _io held."""
        new = self._next_file()
        ident = f"{WATCH_ID}-{self._n}"
        self.capture.add(ident, new, SNAP)
        self.capture.remove(self._ident)
        self._ident = ident
        self._read(self._fh, self._parser)
        self._fh.close()
        self._file.unlink(missing_ok=True)
        self._fh, self._parser, self._file = None, Pcap(), new


def _alive(pid: int | None) -> bool:
    from ..host import hostos
    return bool(pid) and hostos.pid_alive(pid)


# ---- recordings -----------------------------------------------------------------------------

RECORDING = re.compile(r"^rec-\d{8}-\d{6}\.pcap$")


def recordings(folder: Path) -> list[dict]:
    out = []
    for f in sorted(folder.glob("rec-*.pcap"), reverse=True):
        if RECORDING.match(f.name):
            st = f.stat()
            out.append({"name": f.name, "size": st.st_size, "modified": st.st_mtime})
    return out


def start_recording(sock, folder: Path) -> str:
    """Whole packets to rec-<when>.pcap until stopped (or the VM stops). sock: a capture
    source, or a QEMU VM's QMP socket."""
    folder.mkdir(parents=True, exist_ok=True)
    name = time.strftime("rec-%Y%m%d-%H%M%S.pcap")
    capture_of(sock).add(RECORD_ID, folder / name, None)
    return name


def stop_recording(sock) -> None:
    capture_of(sock).remove(RECORD_ID)


def recording_now(sock) -> bool:
    try:
        return RECORD_ID in capture_of(sock).ids()
    except Exception:  # noqa: BLE001 - not running
        return False


# ---- a project's processes and what they may reach ([network] in wjtest.toml) ---------------

def involves(procs: list[dict], names: list[str]) -> list[dict]:
    """The processes among `procs` that are one of `names` or started by one, however far down
    (as far as the trace tells: the parent and five above it); names as the kernel keeps them
    (15 characters at most)."""
    # Linux keeps 15 characters, macOS 16 (and 15 for whom a packet was sent for); Windows the whole name.
    want = {x.lower() for n in names for x in (n, n[:15], n[:16])}
    return [p for p in procs if want & lineage(p)]


def lineage(p: dict) -> set[str]:
    """A traced process's name and its parents' (lower case)."""
    names = [p.get("comm"), p.get("parent"), p.get("grandparent"), *(p.get("ancestors") or [])]
    return {str(x).lower() for x in names if x}


def allowed(host: str, expect) -> bool:
    import fnmatch
    if expect in (None, "none", []):
        return False
    pats = [expect] if isinstance(expect, str) else list(expect)
    return any(fnmatch.fnmatch(host.lower(), str(p).lower()) for p in pats)


def judge(activity: dict, processes: list[str], expect=None) -> dict:
    """What the project's processes did on the network, and whether it was what `expect` allows
    ("none", or host and address patterns: "api.example.com", "*.example.org", "10.0.2.2"):
    {state: ok|failed|unknown|reported, used: [...], breaches: [...]}. unknown: no process names
    (not a Linux guest, or no bpftrace)."""
    procs_state = (activity.get("procs") or {}).get("state")
    if procs_state != "running":
        why = (activity.get("procs") or {}).get("error") or "processes aren't traced on this machine (Linux guests with bpftrace)"
        return {"state": "unknown", "processes": processes, "expect": expect, "used": [], "breaches": [], "why": why}
    used = []
    for f in activity.get("flows", []):
        if f.get("kind") == "wjtest":
            continue
        who = involves(f.get("processes", []), processes)
        if who:
            host = f.get("name") or f["addr"]
            used.append({"what": "connection", "host": host, "addr": f["addr"], "proto": f["proto"], "port": f.get("port"),
                         "state": f["state"], "processes": sorted({p["comm"] for p in who}),
                         "ok": allowed(f["addr"], expect) or bool(f.get("name")) and allowed(f["name"], expect)})
    for x in activity.get("lookups", []):
        who = involves(x.get("processes", []), processes)
        if who:
            used.append({"what": "lookup", "host": x["name"], "addr": "", "proto": "dns", "port": 53, "state": x["state"],
                         "processes": sorted({p["comm"] for p in who}), "ok": allowed(x["name"], expect)})
    breaches = [u for u in used if not u["ok"]]
    state = "reported" if expect is None else "failed" if breaches else "ok"
    return {"state": state, "processes": processes, "expect": expect, "used": used, "breaches": breaches}


def judge_line(v: dict) -> str:
    """A verdict in a few words, for the summary and the terminal."""
    names = ", ".join(v["processes"])
    if v["state"] == "unknown":
        return f"{names}: not traced"
    if not v["used"]:
        return f"{names}: no network use"
    hosts = sorted({u["host"] for u in (v["breaches"] or v["used"])})
    shown = ", ".join(hosts[:4]) + ("…" if len(hosts) > 4 else "")
    if v["state"] == "failed":
        return f"{names}: unexpected {shown}"
    return f"{names}: {shown}"


# ---- the system's own traffic (recipes/netwatch/system.toml) ---------------------------------

SYSTEM_FILE = Path(__file__).parent.parent / "recipes" / "netwatch" / "system.toml"
_system_cache: tuple | None = None


def system_lists() -> tuple[set[str], list[str]]:
    """The built-in system processes (lower case) and host patterns."""
    global _system_cache
    if _system_cache is None:
        import tomllib
        d = tomllib.loads(SYSTEM_FILE.read_text())
        # As traces cut names: Linux at 15 characters, macOS at 16 (15 for whom it was sent for).
        procs = {x for p in d.get("processes", []) for x in (str(p).lower(), str(p).lower()[:15], str(p).lower()[:16])}
        _system_cache = (procs, [str(h).lower() for h in d.get("hosts", [])])
    return _system_cache


def classify(activity: dict, extra: list[str] | tuple = (), project: list[str] | tuple = ()) -> dict:
    """Marks each destination and lookup that is the system's own ("system": true): every process
    behind it a known system one, or, when processes aren't known, its name a known system
    host. `extra`: more patterns (a project's [network] system), for names and processes alike.
    Anything the project's own processes (`project`) take part in is never the system's."""
    import fnmatch
    procs, hosts = system_lists()
    pats = [str(x).lower() for x in extra]

    def proc_is(p: dict) -> bool:
        n = str(p.get("comm") or "").lower()
        return n in procs or any(fnmatch.fnmatchcase(n, x) for x in pats)

    def host_is(h: str) -> bool:
        h = (h or "").lower().rstrip(".")
        return bool(h) and any(fnmatch.fnmatchcase(h, x) for x in hosts + pats)

    def judge(item: dict, name: str, dns: bool) -> bool:
        ps = item.get("processes") or []
        if project and involves(ps, list(project)):
            return False
        if ps:
            return all(proc_is(p) for p in ps)
        return host_is(name) or dns
    for f in activity.get("flows", []):
        f["system"] = f.get("kind") not in ("wjtest", "setup") and judge(f, f.get("name", ""), f.get("kind") == "dns")
    for x in activity.get("lookups", []):
        x["system"] = judge(x, x.get("name", ""), False)
    return activity
