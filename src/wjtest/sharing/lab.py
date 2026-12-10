"""A lab of nodes in wjtest's own VMs: a rehearsal of shared
nodes on this machine, before a real second one.

    wjtest dev lab up [--node MACHINE] [--guest MACHINE] [--devbox MACHINE]
    wjtest dev lab up --node-host NODE [--guest MACHINE]   # a real node with admin access
    wjtest dev lab check
    wjtest dev lab update     # this checkout into the lab's VMs again, the node restarted
    wjtest dev lab status
    wjtest dev lab down

`up` starts a node VM (a kept VM of MACHINE, default debian-xfce, on its setup layer, 12 GiB,
nested KVM), installs wjtest in it from this checkout and runs `wjtest node install` there,
then enrols this machine as the node's admin and pushes its image of the guest machine there
(`wjtest image push`), so the node can lease it without building it; the guests' SSH key
goes with it. With --devbox, a second VM joins
the lab network as another developer's machine. This machine is the first dev box: it
reaches the node through forwarded ports (127.0.0.1:<port>); the dev-box VM reaches it on
the lab network (10.77.0.1). `check` runs the step's checks and prints what passed. `down`
discards the lab's VMs and forgets the node.

With --node-host: a real node instead of a node VM, one this machine
is paired with and has control of (Settings › Remote computers › Add a computer). Everything goes
through the relay, as a developer's would: the guest machine is built on the node when it
lacks it (natively, for the node's CPU), and a throwaway second developer (a wjtestd in a
temporary WJTEST_HOME here) pairs by a code and by a request, and is unpaired. Not
checked that way: queueing (a real node has room) and the node's own doctor.
"""

from __future__ import annotations

import argparse
import json
import re
import shlex
import socket
import subprocess
import sys
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

from .. import PACKAGE_DIR, config
from ..catalog import guests
from .. import ui
from ..client import Client, DaemonError

NODE = "lab1"                   # the node's name, here and in its invites
NODE_ADDR = "10.77.0.1"         # on the lab network
DEVBOX_ADDR = "10.77.0.2"
NODE_MEM = 12288                # MiB: room for one desktop guest of its own
VENV = "/opt/wjtest"            # wjtest in a lab VM (readable by the node's wjtest user)
NODE_HOME = "/var/lib/wjtest"


@dataclass
class Lab:
    node: str = ""              # the node VM's ref here, e.g. debian-xfce/lab-node1
    port: int = 0               # its main port; port + 1 is the enrolment port (same on both sides)
    guest: str = ""             # the machine the node leases (its image copied in)
    devbox: str = ""            # the dev-box VM's ref, if any
    notes: list[str] = field(default_factory=list)
    remote: str = ""            # --node-host: the real node's name here (no VMs of the lab's own)


def state_file(layout: config.Layout) -> Path:
    return layout.state / "lab.json"


def load(layout: config.Layout) -> Lab | None:
    try:
        return Lab(**json.loads(state_file(layout).read_text()))
    except (OSError, ValueError, TypeError):
        return None


def save(layout: config.Layout, lab: Lab) -> None:
    state_file(layout).write_text(json.dumps(asdict(lab), indent=2) + "\n")


def vm_of(ref: str, layout: config.Layout):
    from ..providers.qemu import VM
    return VM(guests.load(ref, layout), layout)


def sh(vm, cmd: str, *, check: bool = True, timeout: int = 1800) -> str:
    """A command in a lab VM (as tester, sudo allowed); its output."""
    r = subprocess.run(["ssh", *vm.ssh_opts(), "tester@127.0.0.1", cmd], capture_output=True, text=True,
                       timeout=timeout)
    if check and r.returncode != 0:
        ui.die(f"{vm.g.ref}: `{cmd[:80]}` failed ({r.returncode}):\n{(r.stderr or r.stdout).strip()[-1500:]}")
    return r.stdout


def node_admin(vm, args: str, *, check: bool = True) -> str:
    """wjtest as the node's admin, inside the node VM (its own Unix socket)."""
    return sh(vm, f"sudo -u wjtest env WJTEST_HOME={NODE_HOME} XDG_CONFIG_HOME={NODE_HOME}/.config NO_COLOR=1 "
                  f"{VENV}/bin/python -m wjtest {args}", check=check)


def wjtest_here(*args: str, timeout: int = 900, check: bool = True) -> subprocess.CompletedProcess:
    """This machine's wjtest (the dev box)."""
    r = subprocess.run([sys.executable, "-m", "wjtest", *args], capture_output=True, text=True, timeout=timeout,
                       env={**__import__("os").environ, "NO_COLOR": "1"})
    if check and r.returncode != 0:
        ui.die(f"wjtest {' '.join(args)}: {(r.stderr or r.stdout).strip()[-1500:]}")
    return r


def free_pair(start: int = 7411) -> int:
    for p in range(start, start + 400, 2):
        ok = True
        for q in (p, p + 1):
            with socket.socket() as s:
                try:
                    s.bind(("127.0.0.1", q))
                except OSError:
                    ok = False
        if ok:
            return p
    ui.die("no two free ports from 7411 on")
    return 0


# ---- up -------------------------------------------------------------------------------------

def start_vm(c: Client, machine: str, name: str, *, memory: int, lab: str, forwards: list | None = None) -> str:
    try:
        # On the image's top layer: setup, or the base of a flat image (an imported one).
        from ..catalog import layers
        image = guests.load(machine, config.Layout()).image()
        on = "setup" if image and layers.setup_of(image) else "base"
        lease = c.request("POST", f"/instances/{machine}", {
            "on": on, "name": name, "life": "kept", "display": "headless", "memory_mb": memory,
            "forwards": forwards or [], "lab": lab})
    except DaemonError as e:
        ui.die(e.args[0])
    ref = lease["ref"]
    ui.log(f"{ref}: starting ({memory // 1024} GiB, lab address {lab})")
    for _ in range(600):
        lease = c.request("GET", f"/leases/{lease['id']}")
        jid = lease["info"].get("start_job")
        if jid:
            j = c.request("GET", f"/jobs/{jid}")
            if j["state"] == "done":
                return ref
            if j["state"] not in ("queued", "running"):
                ui.die(f"{ref} didn't start ({jid}): wjtest job {jid}")
        if lease["state"] == "released":
            ui.die(f"{ref}: its lease ended: {lease.get('reason')}")
        time.sleep(2)
    ui.die(f"{ref} didn't start in 20 minutes")
    return ref


def lab_ip(vm, addr: str) -> None:
    """The lab NIC (the one with the VM's lab MAC) gets its fixed address."""
    from ..providers.qemu import lab_mac
    mac = lab_mac(vm.g.ref)
    # A desktop's NetworkManager runs DHCP on every card and drops an address set by hand:
    # there, the address is a NetworkManager connection of its own; elsewhere, ip addr.
    sh(vm, f"""set -e
IF=$(ip -br link | awk '/{mac}/{{print $1}}'); test -n "$IF"
if command -v nmcli >/dev/null && nmcli -g DEVICE dev | grep -qx "$IF"; then
  nmcli -g NAME,DEVICE con show | awk -F: -v d="$IF" '$2==d && $1!="wjtest-lab"{{print $1}}' |
    while read -r c; do sudo nmcli con delete "$c" >/dev/null; done
  sudo nmcli con delete wjtest-lab >/dev/null 2>&1 || true
  sudo nmcli con add type ethernet ifname "$IF" con-name wjtest-lab ipv4.method manual \
    ipv4.addresses {addr}/24 ipv6.method link-local >/dev/null
  sudo nmcli con up wjtest-lab >/dev/null
else
  sudo ip addr replace {addr}/24 dev "$IF"; sudo ip link set "$IF" up
fi
ip -br addr show "$IF" | grep -q '{addr}/'""")


def packages(vm, *, node: bool) -> None:
    """Python's venv, and on a node QEMU, OVMF and qemu-img (Debian/Ubuntu or Fedora)."""
    debs = "python3-venv rsync" + (" qemu-system-x86 qemu-utils ovmf swtpm" if node else "")
    rpms = "python3 rsync" + (" qemu-system-x86-core qemu-img edk2-ovmf swtpm" if node else "")
    ui.log(f"{vm.g.ref}: installing {'QEMU, OVMF and ' if node else ''}Python's venv (a few minutes)")
    sh(vm, "if command -v apt-get >/dev/null; then sudo DEBIAN_FRONTEND=noninteractive apt-get -qq update && "
           f"sudo DEBIAN_FRONTEND=noninteractive apt-get -qq install -y {debs}; "
           f"else sudo dnf -q install -y {rpms}; fi >/tmp/wjtest-lab-packages.log 2>&1 || "
           "{ tail -20 /tmp/wjtest-lab-packages.log; exit 1; }")


def install_wjtest(vm) -> None:
    """This checkout into the VM, installed in a venv every user can run."""
    repo = PACKAGE_DIR.parent.parent
    if not (repo / "pyproject.toml").exists():
        ui.die(f"the lab installs wjtest from its checkout; {PACKAGE_DIR} isn't in one")
    ui.log(f"{vm.g.ref}: copying wjtest in and installing it in {VENV}")
    sh(vm, "rm -rf /tmp/wjtest-src && mkdir -p /tmp/wjtest-src")
    if not vm.rsync("-a", "--delete", "--exclude", ".venv", "--exclude", ".git", "--exclude", "__pycache__",
                    "--exclude", ".pytest_cache", "--exclude", ".ruff_cache",
                    f"{repo}/", "tester@127.0.0.1:/tmp/wjtest-src/"):
        ui.die(f"copying wjtest into {vm.g.ref} failed")
    sh(vm, f"sudo python3 -m venv {VENV} && sudo {VENV}/bin/pip -q install --upgrade /tmp/wjtest-src "
           f">/tmp/wjtest-lab-pip.log 2>&1 || {{ tail -20 /tmp/wjtest-lab-pip.log; exit 1; }}")


def push_image(vm, lab: Lab) -> None:
    """This machine's current image of the guest machine onto the node with `wjtest image
    push`, as a real dev box gives a node its images: this machine pairs with
    control first (the push needs it), through the forwarded port. The image's guest key and
    the machine's definition go with it. `check` pairs this machine again, with test only, for
    its own checks."""
    wjtest_here("node", "rm", NODE, check=False)
    code = pair_code(vm, f"127.0.0.1:{lab.port}", control=True)
    wjtest_here("pair", code, "--name", NODE)
    ui.log(f"{lab.node}: wjtest image push {NODE} {lab.guest}")
    # Not captured: the push shows its progress here.
    r = subprocess.run([sys.executable, "-m", "wjtest", "image", "push", NODE, lab.guest], timeout=7200)
    if r.returncode != 0:
        ui.die(f"pushing {lab.guest} to the lab node failed (the same command carries on: "
               f"wjtest image push {NODE} {lab.guest})")


def up(args: list[str], layout: config.Layout) -> int:
    p = argparse.ArgumentParser(prog="wjtest dev lab up")
    p.add_argument("--node", default="debian-xfce", help="the node VM's machine (default debian-xfce)")
    p.add_argument("--guest", help="the machine the node leases (default: the node's own)")
    p.add_argument("--devbox", help="also a dev-box VM of this machine, a second developer")
    p.add_argument("--node-host", metavar="NODE", help="a real node this machine uses, as its admin, instead of a node VM")
    a = p.parse_args(args)
    if load(layout):
        ui.die("a lab is up already (wjtest dev lab status; wjtest dev lab down)")
    if a.node_host:
        return up_remote(a.node_host, a.guest or "debian-13-xfce", layout)
    c = Client(layout).ensure()
    port = free_pair()
    lab = Lab(port=port, guest=a.guest or a.node)
    lab.node = start_vm(c, a.node, "lab-node1", memory=NODE_MEM, lab=NODE_ADDR,
                        forwards=[[port, port], [port + 1, port + 1]])
    save(layout, lab)
    vm = vm_of(lab.node, layout)
    if not vm.wait_ssh(300):
        ui.die(f"{lab.node}: no SSH")
    lab_ip(vm, NODE_ADDR)
    packages(vm, node=True)
    install_wjtest(vm)
    ui.log(f"{lab.node}: wjtest node install (listening on {port}, enrolment on {port + 1})")
    out = node_install(vm, port)
    lab.notes.append(out.strip().splitlines()[0] if out.strip() else "node install ran")
    push_image(vm, lab)
    if a.devbox:
        lab.devbox = start_vm(c, a.devbox, "lab-dev1", memory=4096, lab=DEVBOX_ADDR)
        save(layout, lab)
        dvm = vm_of(lab.devbox, layout)
        if not dvm.wait_ssh(300):
            ui.die(f"{lab.devbox}: no SSH")
        lab_ip(dvm, DEVBOX_ADDR)
        packages(dvm, node=False)
        install_wjtest(dvm)
    save(layout, lab)
    ui.log(f"the lab is up: node {NODE} in {lab.node} (127.0.0.1:{port} from here, {NODE_ADDR}:{port} on "
           f"the lab network){f', a dev box in {lab.devbox}' if lab.devbox else ''}. Next: wjtest dev lab check")
    return 0


# ---- check ----------------------------------------------------------------------------------

class Checks:
    def __init__(self):
        self.results: list[tuple[bool, str, str]] = []

    def __call__(self, name: str, ok: bool, detail: str = "") -> bool:
        self.results.append((ok, name, detail))
        (ui.ok if ok else ui.bad)(name + (f": {detail}" if detail else ""))
        return ok


def my_name() -> str:
    """This computer's name, as nodes it pairs with call it."""
    return Client(config.Layout()).ensure().request("GET", "/info")["name"]


def pair_code(vm, address: str, *, control: bool = False, who: str = "") -> str:
    """A pairing code made on the node VM (who, a computer paired before: unpaired first)."""
    node_admin(vm, f"paired unpair {who or my_name()}", check=False)
    out = node_admin(vm, f"paired code --address {address}" + (" --control" if control else ""))
    m = re.search(r"(wjtest-pair:\S+)", out)
    if not m:
        ui.die(f"no pairing code in:\n{out}")
    return m.group(1)


def check(args: list[str], layout: config.Layout) -> int:
    lab = load(layout)
    if not lab:
        ui.die("no lab: wjtest dev lab up")
    if lab.remote:
        return check_remote(lab, layout)
    vm = vm_of(lab.node, layout)
    ok = Checks()
    if not ok("the node VM answers", vm.running() and vm.wait_ssh(60)):
        return 1
    # The lab addresses (again: a VM that restarted may have lost them).
    lab_ip(vm, NODE_ADDR)
    if lab.devbox:
        dvm = vm_of(lab.devbox, layout)
        lab_ip(dvm, DEVBOX_ADDR)
        r = sh(dvm, f"ping -c1 -W3 {NODE_ADDR} >/dev/null && echo up", check=False)
        ok("the dev-box VM reaches the node on the lab network", r.strip() == "up")
    ok("wjtestd runs on the node as a system service",
       sh(vm, "systemctl is-active wjtestd", check=False).strip() == "active")
    # This machine joins as a developer, through the forwarded port.
    wjtest_here("node", "rm", NODE, check=False)
    code = pair_code(vm, f"127.0.0.1:{lab.port}")
    r = wjtest_here("pair", code, "--name", NODE, check=False)
    ok("this machine pairs with a code", r.returncode == 0, (r.stderr or "").strip().splitlines()[-1:] and
       (r.stderr or "").strip().splitlines()[-1])
    r = wjtest_here("node", "list", check=False)
    ok("the node answers over mutual TLS", re.search(rf"{NODE}\s.*\bok\b", r.stdout) is not None)
    # A lease on the node: its own VM in it, nested.
    r = wjtest_here("lease", f"{NODE}/{lab.guest}", timeout=1200, check=False)
    ref = r.stdout.strip().splitlines()[-1] if r.returncode == 0 and r.stdout.strip() else ""
    if not ok("a lease on the node starts its VM (nested)", bool(ref), (r.stderr or "").strip()[-300:] if not ref else ref):
        return report(ok)
    r = wjtest_here("ssh", ref, "--", "echo", "relay-ok", check=False)
    ok("SSH through the relay into the node's VM", r.stdout.strip() == "relay-ok", r.stderr.strip()[-200:])
    machine, inst = ref.split("/")[1], ref.split("/")[2]
    c = Client(layout).ensure()
    try:
        info = c.request("GET", f"/nodes/{NODE}/instances/{machine}/{inst}")
        # A desktop has come up when its screenshot holds more than a blank screen does.
        for _ in range(20):
            shot = c.request("GET", f"/nodes/{NODE}/instances/{machine}/{inst}/screenshot", timeout=60)
            if isinstance(shot, bytes) and len(shot) > 20000:
                break
            time.sleep(6)
        ok("its screen reaches this machine (VNC, screenshot)", bool(info.get("vnc")) and
           isinstance(shot, bytes) and shot[:4] == b"\x89PNG", f"{len(shot) if isinstance(shot, bytes) else 0} bytes")
    except DaemonError as e:
        ok("its screen reaches this machine (VNC, screenshot)", False, e.args[0][-200:])
    # The node is full now (one desktop VM): the next request waits, the dev box's too.
    try:
        q = c.request("POST", f"/nodes/{NODE}/leases", {"target": f"qemu:{lab.guest}"})
        ok("a second request queues while the node is full", q["state"] == "queued", f"#{q.get('position')}")
        c.request("DELETE", f"/nodes/{NODE}/leases/{q['id']}")
    except DaemonError as e:
        ok("a second request queues while the node is full", False, e.args[0][-200:])
    if lab.devbox:
        dvm = vm_of(lab.devbox, layout)
        dw = f"env NO_COLOR=1 {VENV}/bin/wjtest"
        devname = sh(dvm, "hostname -s", check=False).strip().lower() or "dev"
        code = pair_code(vm, f"{NODE_ADDR}:{lab.port}", who=devname)
        r = sh(dvm, f"{dw} pair {shlex.quote(code)} --name {NODE} 2>&1", check=False)
        ok("the dev-box VM pairs over the lab network", "paired with" in r, r.strip()[-200:])
        out = sh(dvm, f"{dw} lease {NODE}/{lab.guest} --no-wait 2>&1; {dw} leases 2>&1", check=False)
        ok("the second developer's request queues behind the first", "queued" in out, out.strip()[-200:])
        sh(dvm, f"{dw} leases 2>/dev/null | awk '/queued/{{print $1}}' | xargs -r -n1 {dw} release", check=False)
    # Revoked: an open session is cut at once, and new ones fail at the handshake.
    hold = subprocess.Popen([sys.executable, "-m", "wjtest", "ssh", ref, "--", "sleep", "120"],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    time.sleep(4)
    node_admin(vm, f"paired unpair {my_name()}")
    try:
        hold.wait(30)
        cut = True
    except subprocess.TimeoutExpired:
        hold.kill()
        cut = False
    ok("unpairing this machine cuts its open session", cut)
    r = wjtest_here("node", "list", check=False)
    ok("and the node refuses it afterwards", "not be paired" in r.stdout or "error" in r.stdout)
    # The node's exposure: nothing but wjtest's ports (and SSH, a warning) beyond loopback.
    out = node_admin(vm, "doctor", check=False)
    net = out.split("Network exposure", 1)[-1]
    ok("doctor's exposure check finds nothing bad on the node", "✗" not in net,
       " ".join(x.strip() for x in net.splitlines() if "✗" in x)[:200])
    # node install a second time keeps it working.
    r = sh(vm, f"sudo {VENV}/bin/wjtest node install --name {NODE} --listen 0.0.0.0:{lab.port} "
               f"--enrol-port {lab.port + 1} >/dev/null 2>&1; systemctl is-active wjtestd", check=False)
    ok("node install again leaves the node running", r.strip() == "active")
    # Tidy: the node's admin ends the lease.
    node_admin(vm, f"release {inst} --force", check=False)
    return report(ok)


def report(ok: Checks) -> int:
    bad = [n for good, n, _ in ok.results if not good]
    print()
    ui.log(f"{len(ok.results) - len(bad)} of {len(ok.results)} checks passed" + (f"; failed: {', '.join(bad)}" if bad else ""))
    return 1 if bad else 0


def node_install(vm, port: int) -> str:
    return sh(vm, f"sudo {VENV}/bin/wjtest node install --name {NODE} --listen 0.0.0.0:{port} "
                  f"--enrol-port {port + 1} --set 'vm_display = \"none\"' 2>&1")


def update(args: list[str], layout: config.Layout) -> int:
    """After changing wjtest: this checkout into the lab's VMs again, node install again, the
    node's service restarted on the new code."""
    lab = load(layout)
    if not lab:
        ui.die("no lab: wjtest dev lab up")
    if lab.remote:
        ui.die(f"{lab.remote} is a real node: update its wjtest there (and restart its wjtestd)")
    vm = vm_of(lab.node, layout)
    install_wjtest(vm)
    node_install(vm, lab.port)
    sh(vm, "sudo systemctl restart wjtestd")
    if lab.devbox:
        install_wjtest(vm_of(lab.devbox, layout))
    ui.log("the lab runs this checkout's wjtest")
    return 0


# ---- status, down ---------------------------------------------------------------------------

def status(args: list[str], layout: config.Layout) -> int:
    lab = load(layout)
    if not lab:
        print("no lab")
        return 3
    if lab.remote:
        print(f"node {lab.remote} (a real node, through the relay); it leases {lab.guest}")
        return 0
    for ref in filter(None, (lab.node, lab.devbox)):
        vm = vm_of(ref, layout)
        print(f"{ref:<28} {'running' if vm.running() else 'stopped'}")
    print(f"node {NODE}: 127.0.0.1:{lab.port} from here, {NODE_ADDR}:{lab.port} on the lab network; "
          f"it leases {lab.guest}")
    return 0


def down(args: list[str], layout: config.Layout) -> int:
    lab = load(layout)
    if not lab:
        ui.log("no lab")
        return 0
    if lab.remote:                          # a real node: only what the lab made goes
        c = Client(layout).ensure()
        with __import__("contextlib").suppress(DaemonError):
            for x in c.request("GET", f"/nodes/{lab.remote}/leases"):
                if x["user"] == c.request("GET", f"/nodes/{lab.remote}/info")["you"] and x["ref"].startswith(lab.guest):
                    c.request("DELETE", f"/nodes/{lab.remote}/leases/{x['id']}?force=1")
        state_file(layout).unlink(missing_ok=True)
        ui.log(f"the lab is down ({lab.remote} itself stays as it is)")
        return 0
    wjtest_here("node", "rm", NODE, check=False)
    for ref in filter(None, (lab.devbox, lab.node)):
        wjtest_here("vm", "kill", ref, "--force", check=False)
        r = wjtest_here("vm", "discard", ref, check=False)
        ui.log(f"{ref}: " + ("discarded" if r.returncode == 0 else (r.stderr.strip() or "?")[-200:]))
    state_file(layout).unlink(missing_ok=True)
    return 0


def run(args: list[str], layout: config.Layout) -> int:
    sub = args[0] if args else ""
    fns = {"up": up, "check": check, "update": update, "status": status, "down": down}
    if sub not in fns:
        print(__doc__.split("\n\n")[1])
        return 2
    return fns[sub](args[1:], layout)


# ---- a real node through the relay (--node-host) -------------------------------------------

def up_remote(node: str, guest: str, layout: config.Layout) -> int:
    """A real node as the lab's: this machine must have control of it; the guest machine is
    added and built there when it lacks it (as the node's own CPU)."""
    from . import nodes
    nodes.need(node, layout)
    c = Client(layout).ensure()
    try:
        info = c.request("GET", f"/nodes/{node}/info")
    except DaemonError as e:
        ui.die(f"{node} doesn't answer: {e.args[0]}")
    if not info.get("admin"):
        ui.die(f"this computer ({info.get('you')} there) doesn't have control of {node}: the lab pairs and "
               "unpairs computers there")
    have = {v["guest"]: v for v in c.request("GET", f"/nodes/{node}/targets").get("vms", [])}
    if guest not in have:
        entry, _, desktop = guest.rpartition("-")
        ui.log(f"{node} has no machine {guest}: adding it ({entry}, {desktop}) and building it there")
        r = c.request("POST", f"/nodes/{node}/machines", {"from": entry, "desktop": desktop, "name": guest, "build": True})
        wait_job(c, node, r["job"]["id"] if isinstance(r.get("job"), dict) else r.get("job"))
    elif not have[guest].get("image"):
        ui.log(f"{node}: building {guest}")
        r = c.request("POST", f"/nodes/{node}/jobs", {"argv": ["vm", "create", guest]})
        wait_job(c, node, r["id"])
    lab = Lab(guest=guest, remote=node)
    save(layout, lab)
    ui.log(f"the lab is up: node {node} (real, through the relay), leasing {guest}. Next: wjtest dev lab check")
    return 0


def wait_job(c: Client, node: str, jid: str | None, limit_s: int = 7200) -> None:
    if not jid:
        ui.die("no build job came back")
    t0, last = time.time(), ""
    while time.time() - t0 < limit_s:
        j = c.request("GET", f"/nodes/{node}/jobs/{jid}")
        if j["state"] not in ("queued", "running"):
            if j["state"] != "done":
                ui.die(f"{node}: the build ended {j['state']} (job {jid}: its log in the UI, on {node})")
            return
        msg = f"{node}: building ({int(time.time() - t0) // 60} min)"
        if msg != last:
            ui.log(msg)
            last = msg
        time.sleep(30)
    ui.die(f"{node}: the build takes over {limit_s // 60} minutes")


class Scratch:
    """A second developer: a wjtestd here in a temporary WJTEST_HOME, its own certificate."""

    def __init__(self, name: str):
        import os
        import tempfile
        self.name = name
        self.dir = Path(tempfile.mkdtemp(prefix="wjtest-lab-dev-"))
        (self.dir / "cfg").mkdir()
        (self.dir / "cfg" / "config.toml").write_text(f'[node]\nname = "{name}"\n')    # its name on the node
        self.env = {**os.environ, "WJTEST_HOME": str(self.dir / "home"), "WJTEST_CONFIG": str(self.dir / "cfg"),
                    "WJTEST_UI_PORT": "0", "NO_COLOR": "1"}
        self.env.pop("WJTEST_LISTEN", None)

    def run(self, *args: str, timeout: int = 120) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, "-m", "wjtest", *args], capture_output=True, text=True,
                              timeout=timeout, env=self.env)

    def close(self) -> None:
        import shutil
        self.run("daemon", "stop", timeout=30)
        shutil.rmtree(self.dir, ignore_errors=True)


def check_remote(lab: Lab, layout: config.Layout) -> int:
    from . import nodes
    node, ok = lab.remote, Checks()
    c = Client(layout).ensure()
    r = wjtest_here("node", "list", check=False)
    if not ok("the node answers over mutual TLS", re.search(rf"^{re.escape(node)}\s.*\bok\b", r.stdout, re.M) is not None):
        return report(ok)
    info = c.request("GET", f"/nodes/{node}/info")
    ok("this machine has control there", bool(info.get("control", info.get("admin"))), info.get("you", ""))
    ok(f"{node} says which CPUs it runs natively", bool(info.get("arches")), ", ".join(info.get("arches") or []))
    # A lease on the node: its VM, natively for its CPU.
    r = wjtest_here("lease", f"{node}/{lab.guest}", timeout=1800, check=False)
    ref = r.stdout.strip().splitlines()[-1] if r.returncode == 0 and r.stdout.strip() else ""
    if not ok("a lease on the node starts its VM", bool(ref), (r.stderr or "").strip()[-300:] if not ref else ref):
        return report(ok)
    machine, inst = ref.split("/")[1], ref.split("/")[2]
    try:
        r = wjtest_here("ssh", ref, "--", "uname", "-m", check=False, timeout=600)
        ok("SSH through the relay into the node's VM", r.returncode == 0 and r.stdout.strip() in ("aarch64", "x86_64"),
           r.stdout.strip() or r.stderr.strip()[-200:])
        shot = b""
        for _ in range(30):
            shot = c.request("GET", f"/nodes/{node}/instances/{machine}/{inst}/screenshot", timeout=60)
            if isinstance(shot, bytes) and len(shot) > 20000:
                break
            time.sleep(6)
        ok("its screen reaches this machine (VNC, screenshot)", isinstance(shot, bytes) and shot[:4] == b"\x89PNG",
           f"{len(shot) if isinstance(shot, bytes) else 0} bytes")
        # The node's own screen: reachable for an admin.
        hs = c.request("GET", f"/nodes/{node}/host/screen")
        ok("the node's own screen is relayed (Screen page)", bool(hs.get("server")) and hs.get("access") in ("watch", "input"),
           f"{hs.get('server') or 'nothing at ' + str(hs.get('vnc'))}, access: {hs.get('access')}")
        # A second developer: by a code, then (another one) by a request; both unpaired.
        address = nodes.need(node, layout).address
        dev = Scratch("lab-dev")
        try:
            inv = c.request("POST", f"/nodes/{node}/paired/code", {})
            r = dev.run("pair", inv["code"], "--name", "labnode")
            ok("a second developer pairs with a code", r.returncode == 0, (r.stderr or "").strip()[-200:])
            r = dev.run("lease", f"labnode/{lab.guest}", "--no-wait", timeout=120)
            ok("they lease there too (their own instance)", r.returncode == 0, (r.stderr or r.stdout).strip()[-200:])
            for x in c.request("GET", f"/nodes/{node}/leases"):
                if x["user"] == "lab-dev":
                    c.request("DELETE", f"/nodes/{node}/leases/{x['id']}?force=1")
            c.request("DELETE", f"/nodes/{node}/paired/lab-dev")
            r = dev.run("node", "list")
            ok("unpaired, the node refuses them at once", "error" in r.stdout and "labnode" in r.stdout)
        finally:
            dev.close()
        dev = Scratch("lab-req")
        try:
            r = dev.run("pair", address, "--name", "labnode", "--no-wait")
            mine = re.search(r"verification code:\s+(\d{3} \d{3})", r.stdout)
            reqs = c.request("GET", f"/nodes/{node}/paired")["requests"]
            theirs = next((q for q in reqs if q["name"] == "lab-req"), None)
            ok("a pairing request shows the same code on both sides", bool(mine and theirs and mine.group(1) == theirs["code"]),
               f"{mine.group(1) if mine else '?'} / {theirs['code'] if theirs else '?'}")
            if theirs:
                c.request("POST", f"/nodes/{node}/paired/requests/{theirs['id']}/allow", {})
                added, state = False, ""
                for _ in range(30):                  # its daemon asks every tick (5 s), its first one later
                    time.sleep(2)
                    if re.search(r"^labnode\s.*\bok\b", dev.run("node", "list").stdout, re.M):
                        added = True
                        break
                if not added:                         # what the requester's daemon knows of it
                    r = dev.run("node", "list")
                    state = (r.stdout + r.stderr).strip().splitlines()[-1:] and (r.stdout + r.stderr).strip().splitlines()[-1]
                ok("allowed, the requester adds the node by itself", added, state)
                c.request("DELETE", f"/nodes/{node}/paired/lab-req")
        finally:
            dev.close()
    finally:
        r = wjtest_here("release", f"{node}/{inst}", check=False)
    ok("the lease is released", r.returncode == 0, (r.stderr or "").strip()[-200:])
    return report(ok)
