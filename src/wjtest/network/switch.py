"""The switch of a network (run/networks.py): one container on each computer the network is on.

It answers names (dnsmasq): the members' from /names/members, which names() writes and has read
again; every other from the engine's own server, or, on a network without a way out, as a name
that doesn't exist. And it is the way to the network's parts on other computers: GATEWAY, run in it
by the engine's exec, is a network device whose packets go through its standard input and output,
each behind its length (two bytes, big-endian), an empty one first. wjtestd carries them
(daemon/netlinks.py).

It also joins this computer's VMs (run/netvm.py). VMS, started with the first one, has a socket for
each in a folder shared with this computer, which QEMU connects a network card of the VM's to
(-netdev stream), and passes its frames to the network. A VM has its address by DHCP, by its card
(/names/cards). Inside the switch a VM <n> (the last number of its address) is a chain of devices:

    t<n>, a tap: the socket's frames | b<n>, a bridge | q<n> - p<n>, a pair | br0, with eth0

A VM's faults are set on the pair, so nothing in the VM knows of them (faults()).

Its image is the one the faults are set with (network/faults.py) too."""

from __future__ import annotations

import hashlib
import ipaddress
import secrets
import shlex
import shutil
import stat
import subprocess
import tempfile
import time
from pathlib import Path

from .. import config, ui, util

MTU = 1400                       # of the way between computers
LABEL = "wjtest.switch"
NAMES = "/names/members"
CARDS = "/names/cards"
SOCKETS = "/vms"
SOCKET_WAIT_S = 10
SOCKET_PATH_MAX = 107             # bytes: the kernel's limit

GATEWAY = r'''
import fcntl, os, signal, struct, subprocess, sys, threading, time
PID = "/run/gateway.pid"
try:                                       # one that is still here: its connection is gone
    old = open(PID).read()
    if "gateway.py" in open("/proc/%s/cmdline" % old).read():
        os.kill(int(old), signal.SIGKILL)
except (OSError, ValueError):
    pass
open(PID, "w").write(str(os.getpid()))
tun = os.open("/dev/net/tun", os.O_RDWR)
for left in range(40, -1, -1):
    try:
        fcntl.ioctl(tun, 0x400454CA, struct.pack("16sH", b"wj0", 0x1001))      # TUNSETIFF, IFF_TUN | IFF_NO_PI
        break
    except OSError:
        if not left:
            raise
        time.sleep(0.05)
subprocess.check_call(["ip", "link", "set", "wj0", "up", "mtu", sys.argv[2]])
subprocess.check_call(["ip", "route", "replace", sys.argv[1], "dev", "wj0"])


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

VMS = r'''
import fcntl, json, os, socket, struct, subprocess, threading, time


def ip(*args, check=True):
    return subprocess.run(["ip", *args], check=check, capture_output=True, text=True).stdout


def bridge():
    # eth0's address moves to a bridge it is a port of, with the same card address: who knows it still does.
    if os.path.exists("/sys/class/net/br0"):
        return
    eth = json.loads(ip("-j", "addr", "show", "eth0"))[0]
    addr = next(a for a in eth["addr_info"] if a["family"] == "inet")
    routes = [r for r in json.loads(ip("-j", "route", "show", "default")) if r.get("gateway")]
    ip("link", "add", "br0", "address", eth["address"], "type", "bridge")
    ip("addr", "flush", "dev", "eth0")
    ip("link", "set", "eth0", "master", "br0")
    ip("addr", "add", "%s/%d" % (addr["local"], addr["prefixlen"]), "dev", "br0")
    ip("link", "set", "br0", "up")
    for r in routes[:1]:
        ip("route", "replace", "default", "via", r["gateway"], "dev", "br0")


class Vm:
    def __init__(self, mac, n):
        self.path, self.n, self.conn, self.over = "/vms/" + mac.replace(":", ""), n, None, False
        for d in ("t", "b", "p"):                       # one that was here before
            ip("link", "del", d + n, check=False)
        self.tap = os.open("/dev/net/tun", os.O_RDWR)
        fcntl.ioctl(self.tap, 0x400454CA, struct.pack("16sH", ("t" + n).encode(), 0x1002))      # TUNSETIFF, IFF_TAP | IFF_NO_PI
        ip("link", "add", "b" + n, "type", "bridge")
        ip("link", "add", "p" + n, "type", "veth", "peer", "name", "q" + n)
        for d, m in (("t", "b" + n), ("q", "b" + n), ("p", "br0")):
            ip("link", "set", d + n, "master", m, "up")
        ip("link", "set", "b" + n, "up")
        if os.path.exists("/names/faults-" + n):
            subprocess.run(["sh", "/names/faults-" + n])
        self.server = socket.socket(socket.AF_UNIX)
        if os.path.exists(self.path):
            os.unlink(self.path)
        self.server.bind(self.path)
        os.chmod(self.path, 0o666)                      # the folder is its user's alone
        self.server.listen(1)
        threading.Thread(target=self.accept, daemon=True).start()
        threading.Thread(target=self.leave, daemon=True).start()

    def accept(self):
        while True:
            try:
                conn = self.server.accept()[0]
            except OSError:
                return
            old, self.conn = self.conn, conn
            if old:
                self.hang_up(old)
            threading.Thread(target=self.arrive, args=(conn,), daemon=True).start()

    def hang_up(self, conn):
        try:
            conn.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass

    def arrive(self, conn):                             # each frame behind its length, four bytes
        src = conn.makefile("rb", 1 << 18)
        try:
            while len(head := src.read(4)) == 4:
                frame = src.read(struct.unpack("!I", head)[0])
                try:
                    os.write(self.tap, frame)
                except OSError:
                    pass
        except OSError:
            pass

    def leave(self):
        while not self.over:
            try:
                frame = os.read(self.tap, 65535)
            except OSError:
                return
            if conn := self.conn:
                try:
                    conn.sendall(struct.pack("!I", len(frame)) + frame)
                except OSError:
                    if self.conn is conn:
                        self.conn = None

    def end(self):
        self.over = True
        if self.conn:
            self.hang_up(self.conn)
        self.hang_up(self.server)
        self.server.close()
        if os.path.exists(self.path):
            os.unlink(self.path)
        for d in ("t", "b", "p"):
            ip("link", "del", d + self.n, check=False)


alone = open("/run/vms.lock", "w")
try:
    fcntl.flock(alone, fcntl.LOCK_EX | fcntl.LOCK_NB)
except OSError:
    raise SystemExit                                    # it runs already
vms = {}
bridge()
while True:
    want = {}
    try:
        for line in open("/names/cards"):
            mac, addr = line.strip().split(",")[:2]
            want[mac] = addr.rsplit(".", 1)[1]
    except (OSError, ValueError):
        pass
    for mac in [m for m, v in vms.items() if want.get(m) != v.n]:
        vms.pop(mac).end()
    for mac, n in want.items():
        if mac not in vms:
            vms[mac] = Vm(mac, n)
    time.sleep(0.1)
'''

DOCKERFILE = """FROM docker.io/library/alpine:3.23
RUN apk add --no-cache nftables iproute2 iproute2-tc python3 dnsmasq
COPY gateway.py vms.py /
RUN mkdir /names
LABEL wjtest.layer=group-net
"""


def image(e: str) -> str:
    """Its image, built the first time."""
    from ..providers.container import image_id
    tag = "wjtest-group-net:" + hashlib.sha256((DOCKERFILE + GATEWAY + VMS).encode()).hexdigest()[:12]
    if image_id(e, tag):
        return tag
    ui.log("building the image of the networks' switch (first use)")
    with tempfile.TemporaryDirectory() as tmp:
        util.write_lf(Path(tmp) / "Dockerfile", DOCKERFILE)
        util.write_lf(Path(tmp) / "gateway.py", GATEWAY)
        util.write_lf(Path(tmp) / "vms.py", VMS)
        r = subprocess.run([e, "build", "-t", tag, tmp], capture_output=True, text=True)
    if r.returncode != 0:
        ui.die(f"building the image of the networks' switch failed:\n{(r.stdout + r.stderr).strip()[-1500:]}")
    return tag


def folder(nid: str) -> Path:
    """The part's folder on this computer that its VMs' sockets are in."""
    return config.Layout().state / "networks" / f"{nid}.vms"


def socket_path(nid: str, mac: str) -> Path:
    return folder(nid) / mac.replace(":", "")


def serve(domain: str, internal: bool, subnet: str, range_: str, ip: str) -> list[str]:
    """The command of the name server, which also gives the VMs their addresses: with the way to the
    network's other parts, and neither a default route nor a name server, which a VM has already."""
    net = ipaddress.ip_network(subnet)
    return ["dnsmasq", "--keep-in-foreground", "--user=root", "--no-hosts", f"--addn-hosts={NAMES}", "--domain-needed",
            f"--local=/{domain}/", "--local-ttl=0",
            f"--dhcp-range={net.network_address},static,{net.netmask},1h", f"--dhcp-hostsfile={CARDS}", "--dhcp-authoritative", "--no-ping",
            "--dhcp-option=3", "--dhcp-option=6", f"--dhcp-option=121,{range_},{ip}", *(["--no-resolv", "--address=/#/"] if internal else [])]


def text(rows: list[dict]) -> str:
    """The members' names as a hosts file: [{ip, names: [...]}]."""
    return "".join(f"{x['ip']} {' '.join(x['names'])}\n" for x in rows)


def mac_of(ip: str) -> str:
    """The switch's own card address, by its address on the network: the same when it is started again.
    A VM sends the packets for other computers to it, and learns of another one only after about 40 s."""
    return "02:57:" + ":".join(f"{int(x):02x}" for x in ip.split("."))


def start(e: str, name: str, nid: str, network: str, ip: str, domain: str, internal: bool, labels: list[str], rows: list[dict],
          subnet: str, range_: str) -> None:
    """The switch of the part `nid`, on its network, with the members' names. Without the device its
    gateway and its VMs need, where the engine has none."""
    # Started again after a restart of the engine, it goes on with the names and VMs it had.
    line = (f"[ -e {NAMES} ] || printf %s {shlex.quote(text(rows))} >{NAMES}; touch {CARDS}; [ -s {CARDS} ] && python3 /vms.py & "
            f"while [ ! -e {CARDS} ]; do sleep 0.02; done; exec {shlex.join(serve(domain, internal, subnet, range_, ip))}")
    shutil.rmtree(folder(nid), ignore_errors=True)
    folder(nid).mkdir(parents=True, mode=0o700)
    for device in (["--device", "/dev/net/tun"], []):
        subprocess.run([e, "rm", "-f", name], capture_output=True)
        r = subprocess.run([e, "run", "-d", "--init", "--name", name, "--network", network, "--ip", ip, "--mac-address", mac_of(ip), *device, "--cap-add", "NET_ADMIN",
                            "--cap-add", "NET_RAW", "-v", f"{folder(nid)}:{SOCKETS}", "--security-opt", "label=disable",
                            "--sysctl", "net.ipv4.ip_forward=1", *labels, "--label", f"{LABEL}={nid}", image(e), "sh", "-c", line],
                           capture_output=True, text=True)
        if r.returncode == 0:
            return
    ui.die(f"the network's switch could not be started: {r.stderr.strip()[-500:]}")


def find(e: str, nid: str) -> str:
    """The part's switch, running (started when it is stopped, as after a restart of the engine)."""
    ids = subprocess.run([e, "ps", "-aq", "--filter", f"label={LABEL}={nid}"], capture_output=True, text=True).stdout.split()
    if not ids:
        ui.die(f"the switch of the network {nid} is gone: take the network down and up again")
    r = subprocess.run([e, "start", ids[0]], capture_output=True, text=True)
    if r.returncode != 0:
        ui.die(f"the switch of the network {nid} could not be started: {r.stderr.strip()[-300:]}")
    return ids[0]


def names(e: str, nid: str, rows: list[dict], cards: list[dict] | None = None) -> None:
    """The members' names from now on, and its VMs here: [{mac, ip}] (None: as they were). The name server has read them
    when this returns."""
    sid = find(e, nid)
    if cards is not None:
        subprocess.run([e, "exec", "-i", sid, "sh", "-c", f"cat >{CARDS}.new; cmp -s {CARDS}.new {CARDS} || mv {CARDS}.new {CARDS}"],
                       input="".join(f"{x['mac']},{x['ip']}\n" for x in cards), capture_output=True, text=True)
    if cards:
        subprocess.run([e, "exec", "-d", sid, "python3", "/vms.py"], capture_output=True)       # one that runs already goes on
    # The server reads the file again in its own time: a name of this version's alone says it has.
    mark = f"wj-{secrets.token_hex(6)}"
    r = subprocess.run([e, "exec", "-i", sid, "sh", "-c",
                        f"cat >{NAMES}.new && mv {NAMES}.new {NAMES} && killall -HUP dnsmasq || exit 1; for i in $(seq 40); do "
                        f"nslookup -type=a {mark} 127.0.0.1 2>/dev/null | grep -q 127.0.0.9 && exit 0; sleep 0.05; done; "
                        "echo the name server does not answer >&2; exit 1"],
                       input=text([*rows, {"ip": "127.0.0.9", "names": [mark]}]), capture_output=True, text=True)
    if r.returncode != 0:
        ui.die(f"the names of the network {nid} could not be set: {r.stderr.strip()[-300:]}")


def gateway(e: str, nid: str, range_: str) -> list[str]:
    """The engine's command for the part's way to the other computers', its packets on standard input
    and output. It ends when its input does."""
    return [e, "exec", "-i", find(e, nid), "python3", "-u", "/gateway.py", range_, str(MTU)]


def plugged(e: str, nid: str, mac: str) -> Path:
    """The socket a VM's card connects to, once the switch has it."""
    at = socket_path(nid, mac)
    if len(str(at).encode()) > SOCKET_PATH_MAX:
        ui.die(f"{at}: too long for a socket's path; a VM can't join from this folder (WJTEST_HOME)")
    end = time.time() + SOCKET_WAIT_S
    while time.time() < end:
        try:
            if stat.S_ISSOCK(at.stat().st_mode):
                return at
        except OSError:
            pass
        time.sleep(0.05)
    sid = find(e, nid)
    if subprocess.run([e, "exec", sid, "test", "-S", f"{SOCKETS}/{at.name}"], capture_output=True).returncode == 0:
        ui.die("a VM can't join: the container engine runs in a virtual machine of its own (Docker Desktop), which shares no sockets "
               "with this computer")
    if subprocess.run([e, "exec", sid, "test", "-e", "/dev/net/tun"], capture_output=True).returncode != 0:
        ui.die("a VM can't join: the container engine has no /dev/net/tun to give the network's switch")
    ui.die(f"a VM can't join: the switch of the network {nid} doesn't take it ({e} logs {sid[:12]})")


def faults(e: str, nid: str, n: int, script: str) -> None:
    """A VM's faults from now on (network/faults.py: vm_script), and after the switch's restart."""
    r = subprocess.run([e, "exec", "-i", find(e, nid), "sh", "-c", f"cat >/names/faults-{n}; [ ! -e /sys/class/net/p{n} ] || sh /names/faults-{n}"],
                       input=script, capture_output=True, text=True)
    if r.returncode != 0:
        ui.die(f"a VM's network could not be changed: {(r.stderr or r.stdout).strip()[-500:]}")
