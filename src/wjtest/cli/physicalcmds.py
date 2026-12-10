"""wjtest physical: real computers as test machines.

Off until someone turns it on, per computer:
- `enable` makes this computer one, as the current account: the machine `this-<hostname>` (or
  --name), leased and checked like any other. Its commands run here directly (transport =
  "local": no SSH server, no key); with --ssh, over SSH to 127.0.0.1 instead, with wjtest's
  physical-machine key in authorized_keys (`from="127.0.0.1,::1",restrict,pty`).
- `add` adds another computer that already lets wjtest's key in (`script` prints what to run
  there once: a shell script for Linux and macOS, PowerShell for Windows).
- `disable` / `remove` undo them.

A physical machine is leased by one holder at a time; leasing it means a shell as its account
for the holder, so only this computer's own users may. The key is wjtest's own for physical
machines (providers/physical.py), never the VMs' guest key, which paired computers are given.

Not a sandbox: tests run as the account, with everything it may do, and what they change
outside the files wjtest copies there stays.
"""

from __future__ import annotations

import argparse
import getpass
import os
import re
import shutil
import socket
import subprocess
import sys

from .. import config
from ..catalog import guests
from ..host import hostos
from ..catalog import machines
from .. import ui, util
from ..providers import physical

USAGE = """\
usage: wjtest physical <command>

  enable [--name N] [--ssh]       this computer as a test machine, as the current account: its commands
                                  run here directly (--ssh: over SSH to 127.0.0.1, with a key
                                  in the account's authorized_keys that only works from here)
  disable [--name N]              undo it: the key out of authorized_keys, the machine removed
  add <name> <user>@<host>[:port] [--key FILE] [--desc TEXT]
                                  another computer that lets wjtest's key (or FILE) in; its OS
                                  and CPU are asked over SSH
  remove <name>                   forget a physical machine (it keeps wjtest's key: run its
                                  script with `disable` there)
  script linux|macos|windows [--from ADDR,...|any]
                                  what to run once on a computer to let wjtest in (with this
                                  wjtest's key in it, which logs in only from this computer's
                                  addresses unless --from says otherwise)
  key                             wjtest's public key (what the computers trust)
  setup <name>                    the light setup again (session recording, C:\\wjtest, what's missing)
  test <name>                     whether wjtest reaches it, and what its checks would lack
  list                            the physical machines and who holds them
  widget <name> [install [--pip] | uninstall | status]
                                  the desktop widget there: who tests it from here, and its load
  share <name> <user>... | share <name> --off
                                  let these computers paired with this node lease it from
                                  there (deploy, check and ssh through the node's relay),
                                  or nobody's again; Linux and macOS machines

Leasing one gives its holder a shell as its account, one holder at a time, this computer's
own users only unless shared (share); its release deletes the files wjtest copied there. Nothing is ever powered
off, logged out or rebuilt.

NOT A SANDBOX: tests run as that account with everything it may do (its files, keys, network
and desktop; root where sudo asks no password, and an elevated administrator on Windows).
What they change outside the files wjtest copies stays. Use a dedicated account without
sudo for it where possible.
"""


def default_name() -> str:
    h = re.sub(r"[^a-z0-9-]+", "-", socket.gethostname().split(".")[0].lower()).strip("-") or "this"
    return f"this-{h}"[:48]


def public_key(layout: config.Layout) -> str:
    k = physical.physical_key(layout)
    pub = k.with_name(k.name + ".pub")
    if not pub.exists():
        r = subprocess.run(["ssh-keygen", "-y", "-f", str(k)], capture_output=True, text=True, check=True)
        pub.write_text(r.stdout)
    return " ".join(pub.read_text().split()[:2])


def this_computers_addresses() -> str:
    """Where this computer's SSH to another computer comes from: its own addresses."""
    from ..daemon import lan
    return ",".join(a["ip"] for a in lan.addresses() if a["reachable"] and a["ip"] not in ("127.0.0.1", "::1"))


def script(os_name: str, layout: config.Layout, frm: str = "") -> str:
    text = physical.enable_scripts()[os_name]
    return text.replace("@KEY@", public_key(layout)).replace("@FROM@", frm)


def _guest(name: str, layout: config.Layout) -> guests.Guest:
    if not machines.is_physical(name):
        ui.die(f"{name} is not a physical machine (wjtest physical list)")
    return guests.load(name, layout)


def _not_held(g: guests.Guest, force: bool) -> None:
    if g.up_file.exists() and not force:
        ui.die(f"{g.name} is held (a lease, or wjtest vm up): release it first, or --force")


def _forget(g: guests.Guest) -> None:
    if g.shared_with:                      # its shared key out of the account, where it answers
        vm = physical.PhysicalVM(g, g.layout)
        if vm.reachable():
            physical.unauthorize_share(vm)
    shutil.rmtree(g.layout.instances / g.name, ignore_errors=True)
    machines.remove(g.name)


def _report(g: guests.Guest, layout: config.Layout) -> int:
    """Reachable? The desktop session checks would run in, and the tools they'd lack. Changes
    nothing there (`wjtest physical setup` is what sets it up)."""
    vm = physical.PhysicalVM(g, layout)
    if not vm.reachable():
        if vm.local:
            ui.bad(f"{g.name}: its commands don't run here ({vm.where()})")
            return 1
        ui.bad(f"{g.name}: no {vm.where()} with {physical.key_file(g, layout)}")
        r = subprocess.run(vm.argv("exit"), capture_output=True, text=True,
                           env={k: v for k, v in os.environ.items() if not k.startswith("LC_")})
        if r.stderr.strip():
            ui.log(f"  ssh says: {r.stderr.strip().splitlines()[-1]}")
        ui.log(f"  on {g.name}, as {g.ssh_user}: wjtest physical script {g.os} shows what lets wjtest in")
        return 1
    ui.ok(f"{g.name}: {vm.where()}")
    h = physical.probe(vm)
    if h["session"]:
        ui.ok(f"{g.name}: desktop session {h['session']}")
    else:
        ui.meh(f"{g.name}: no desktop session recorded for checks yet ({g.ssh_user} logs in to the desktop "
               f"after wjtest physical setup {g.name}; deploy, task and runs work without one)")
    if h["missing"]:
        ui.meh(f"{g.name}: checks need {', '.join(h['missing'])} there")
    return 0


def engine_on() -> None:
    """Physical is off unless turned on ([engines] physical): adding a computer to test on turns
    it on, for this computer's own user (its page's Remote access shares it)."""
    if config.engine_mode("physical") == "off":
        config.set_setting("engines", "physical", "local")
        ui.log("Physical turned on, for this computer's own user (Machines › Physical: Remote access shares it)")


def enable(a, layout: config.Layout) -> int:
    if hostos.WINDOWS and a.ssh:
        ui.die("--ssh isn't for Windows: this computer takes tests directly (wjtest physical enable); for "
               "another Windows computer over SSH, run `wjtest physical script windows` there")
    if not (hostos.LINUX or hostos.MACOS or hostos.WINDOWS):
        ui.die("wjtest physical enable is for Linux, macOS and Windows")
    name = a.name or default_name()
    me = getpass.getuser()
    if name in machines.names() and not machines.is_physical(name):
        ui.die(f"machine {name} exists and is a VM: pick another --name")
    os_name = "macos" if hostos.MACOS else "windows" if hostos.WINDOWS else "linux"
    engine_on()
    if a.ssh:
        # Over SSH to 127.0.0.1: the key may log in from this computer only.
        r = subprocess.run(["sh", "-s", "enable"], input=script(os_name, layout, "127.0.0.1,::1"), text=True)
        if r.returncode != 0:
            ui.die("adding wjtest's key to the account's authorized_keys failed")
    # Else its commands run here directly (transport = "local"): no SSH server, no key.
    path = machines.add_physical(name, address="127.0.0.1", user=me, os=os_name, arch=hostos.host_arch(),
                                 desc=f"this computer ({socket.gethostname()}), as {me}",
                                 transport="ssh" if a.ssh else "local", overwrite=machines.is_physical(name))
    g = guests.load(name, layout)
    vm = physical.PhysicalVM(g, layout)
    if not vm.reachable():
        ui.warn(f"{name} is added ({path}), but SSH to 127.0.0.1 doesn't answer yet: turn on the SSH server "
                f"(above), then wjtest physical test {name}")
        return 1
    physical.setup(vm)
    # In the desktop session now (not over SSH): this one, at once rather than at the next login.
    if os_name == "linux" and (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")) \
            and not os.environ.get("SSH_CONNECTION"):
        from ..checks import sessionrec
        sessionrec.record()
    # Neither Docker nor QEMU here (a Raspberry Pi testing on itself): used for physical
    # machines only, unless the user said otherwise already.
    if "features" not in config.settings("host") and not util.engine() and not util.have("qemu-img"):
        cfg = config.set_setting("host", "features", ["physical"])
        ui.log(f"no Docker or QEMU here: this computer is used for physical machines only ([host] features "
               f"in {cfg}; doctor and the UI leave VMs and containers out)")
    ui.ok(f"{name}: this computer takes tests as {me} ({path})")
    ui.log(f"  wjtest lease {name} · wjtest test {name} · wjtest run --on {name} -- '<command>'")
    ui.warn(f"not a sandbox: tests on {name} run as {me}, with this account's files, keys and desktop "
            "(a dedicated account without sudo is the safer choice: wjtest physical add)")
    return 0


def disable(a, layout: config.Layout) -> int:
    name = a.name or default_name()
    if machines.is_physical(name):
        g = guests.load(name, layout)
        _not_held(g, a.force)
        _forget(g)
        ui.log(f"{name} removed")
    elif not a.name:
        ui.log(f"no machine {name} here (its key is removed anyway)")
    else:
        ui.die(f"{name} is not a physical machine")
    r = subprocess.run(["sh", "-s", "disable"], input=script("macos" if hostos.MACOS else "linux", layout), text=True)
    return r.returncode


def add(a, layout: config.Layout) -> int:
    m = re.fullmatch(r"([^@\s]+)@(\[[^\]]+\]|[^:\s]+)(?::(\d+))?", a.where)
    if not m:
        ui.die(f"{a.where}: <user>@<host>[:port]")
    user, host, port = m.group(1), m.group(2).strip("[]"), int(m.group(3) or 22)
    if a.name in machines.names():
        ui.die(f"machine {a.name} exists (wjtest physical remove {a.name} first)")
    engine_on()
    key = os.path.abspath(os.path.expanduser(a.key)) if a.key else ""
    if key and not os.path.isfile(key):
        ui.die(f"--key {a.key}: no such file")
    probe = guests.Guest(a.name, {**guests.DEFAULTS, "GUEST_KIND": "ssh", "GUEST_ADDRESS": host, "GUEST_USER": user,
                                  "GUEST_PORT": str(port), "GUEST_KEY": key}, layout)
    found = physical.detect(probe, layout)
    if not found:
        ui.bad(f"{user}@{host}:{port} doesn't let wjtest in (with {physical.key_file(probe, layout)})")
        ui.log("  run this there once, as that account (it adds wjtest's key):")
        ui.log("    Linux, macOS: wjtest physical script linux > enable.sh; then on it: sh enable.sh")
        ui.log("    Windows:      wjtest physical script windows > enable.ps1; then on it, elevated:")
        ui.log("                  powershell -ExecutionPolicy Bypass -File enable.ps1")
        return 1
    os_name, arch = a.os or found[0], a.arch or found[1]
    path = machines.add_physical(a.name, address=host, user=user, os=os_name, arch=arch, port=port, key=key,
                                 desc=a.desc or "")
    ui.ok(f"{a.name}: {os_name} ({arch}) at {host}, as {user} ({path})")
    physical.setup(physical.PhysicalVM(guests.load(a.name, layout), layout))
    return 0


def share(a: argparse.Namespace, layout: config.Layout) -> int:
    """Which computers paired with this node may lease the machine from elsewhere. They get a key of
    its own (physical.share_key) that logs in only from this node, so only through its relay,
    which opens for the lease's holder; --off takes the key out of the account again."""
    g = _guest(a.name, layout)
    if g.windows:
        ui.die(f"{g.name}: sharing a physical Windows machine isn't supported (Linux and macOS)")
    vm = physical.PhysicalVM(g, layout)
    if a.off or not a.users:
        if not a.off:
            ui.die(f"who? wjtest physical share {g.name} <user>... (or --off)")
        machines.set_value(g.name, "share", None)
        if vm.reachable():
            physical.unauthorize_share(vm)
        else:
            ui.warn(f"{g.name} doesn't answer: its shared key stays in {g.ssh_user}'s authorized_keys "
                    f"(marked wjtest-share-{g.name}) until this runs again")
        ui.ok(f"{g.name} is this node's own users' again")
        return 0
    known = _enrolled()
    unknown = [u for u in a.users if known is not None and u not in known]
    if unknown:
        ui.warn(f"not paired with this node (yet): {', '.join(unknown)} (wjtest paired)")
    if not vm.reachable():
        ui.die(f"{g.name} doesn't answer (wjtest physical test {g.name}): its account gets the shared key first")
    machines.set_value(g.name, "share", list(dict.fromkeys(a.users)))
    physical.authorize_share(vm)
    if vm.local and not _port_open("127.0.0.1", g.port()):
        ui.warn(f"no SSH server answers on 127.0.0.1:{g.port()}: the relay reaches {g.name} through it "
                "(sudo apt install openssh-server; on a Mac, Remote Login)")
    ui.ok(f"{g.name} is shared with {', '.join(a.users)}: from their computers, wjtest lease <node>/{g.name}")
    ui.warn(f"not a sandbox: whoever holds it has a shell as {g.ssh_user} here")
    return 0


def _enrolled() -> set[str] | None:
    from ..client import Client, DaemonError
    try:
        return {x["name"] for x in Client(config.Layout()).request("GET", "/paired", timeout=5)["computers"]}
    except (OSError, DaemonError, KeyError, TypeError):
        return None


def _port_open(host: str, port: int) -> bool:
    try:
        socket.create_connection((host, port), timeout=3).close()
        return True
    except OSError:
        return False


def listing(layout: config.Layout) -> int:
    names = [n for n in machines.names() if machines.is_physical(n)]
    if not names:
        print("no physical machines (wjtest physical enable: this computer; add: another)")
        return 0
    print(f"{'MACHINE':<24} {'OS':<8} {'WHERE':<32} STATE")
    for n in names:
        g = guests.load(n, layout)
        st = "held" if g.up_file.exists() else "free"
        if g.shared_with:
            st += f", shared with {', '.join(g.shared_with)}"
        print(f"{n:<24} {g.os:<8} {g.ssh_user + '@' + g.ssh_host + ':' + str(g.port()):<32} {st}")
    return 0


def run(argv: list[str], layout: config.Layout) -> int:
    sub = argv[0] if argv else ""
    rest = argv[1:]
    if sub in ("", "-h", "--help", "help"):
        print(USAGE, end="")
        return 0
    p = argparse.ArgumentParser(prog=f"wjtest physical {sub}")
    if sub == "enable":
        p.add_argument("--name")
        p.add_argument("--ssh", action="store_true",
                       help="reach it over SSH to 127.0.0.1 (a key in authorized_keys, an SSH server running), "
                            "not directly")
        return enable(p.parse_args(rest), layout)
    if sub == "disable":
        p.add_argument("--name")
        p.add_argument("--force", action="store_true")
        return disable(p.parse_args(rest), layout)
    if sub == "add":
        p.add_argument("name")
        p.add_argument("where", metavar="USER@HOST[:PORT]")
        p.add_argument("--key", help="the private key that account trusts (default: wjtest's own)")
        p.add_argument("--os", choices=machines.PHYSICAL_OS, help="default: asked over SSH")
        p.add_argument("--arch", choices=("x86_64", "aarch64"), help="default: asked over SSH")
        p.add_argument("--desc")
        return add(p.parse_args(rest), layout)
    if sub == "remove":
        p.add_argument("name")
        p.add_argument("--force", action="store_true")
        a = p.parse_args(rest)
        g = _guest(a.name, layout)
        _not_held(g, a.force)
        _forget(g)
        ui.log(f"{a.name} removed" + ("" if g["GUEST_KEY"] else
                                      " (it still trusts wjtest's key: its script with `disable` takes it out)"))
        return 0
    if sub == "script":
        p.add_argument("os", choices=machines.PHYSICAL_OS)
        p.add_argument("--from", dest="frm", default=None,
                       help="addresses the key may log in from, comma-separated (default: this computer's; any: anywhere)")
        a = p.parse_args(rest)
        frm = this_computers_addresses() if a.frm is None else "" if a.frm == "any" else a.frm
        if not frm:
            ui.warn("the key in this script logs in from any address")
        else:
            ui.log(f"the key logs in only from {frm} (--from to change it)")
        sys.stdout.write(script(a.os, layout, frm))
        return 0
    if sub == "key":
        print(public_key(layout))
        return 0
    if sub == "setup":
        p.add_argument("name")
        g = _guest(p.parse_args(rest).name, layout)
        physical.setup(physical.PhysicalVM(g, layout))
        return 0
    if sub == "test":
        p.add_argument("name")
        return _report(_guest(p.parse_args(rest).name, layout), layout)
    if sub == "list":
        return listing(layout)
    if sub == "widget":
        p.add_argument("name")
        p.add_argument("action", nargs="?", default="status", choices=("install", "uninstall", "status"))
        p.add_argument("--pip", action="store_true", help="install: PySide6 with pip for the account, when there is no Qt for Python")
        a = p.parse_args(rest)
        g = _guest(a.name, layout)
        vm = physical.PhysicalVM(g, layout)
        if vm.local:
            ui.die(f"{g.name} is this computer: wjtest widget (and wjtest widget install, at login)")
        from ..desktop import widgetinstall
        rc = widgetinstall.run(vm, a.action, pip=a.pip)
        return 0 if rc == 0 else 1
    if sub == "share":
        p.add_argument("name")
        p.add_argument("users", nargs="*")
        p.add_argument("--off", action="store_true", help="nobody's but this node's own users")
        return share(p.parse_args(rest), layout)
    print(USAGE, end="", file=sys.stderr)
    return 2

