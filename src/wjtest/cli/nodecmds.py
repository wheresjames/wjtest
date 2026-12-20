"""Remote nodes and pairing: pair, paired,
node add|list|rm|install, id, cert rotate."""

from __future__ import annotations

import argparse
import os
import re
import shlex
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

from .. import config
from ..host import hostos
from ..sharing import identity, nodes
from .. import ui
from ..client import Client, DaemonError
from .. import util

NODE_HOME = Path("/var/lib/wjtest")
NODE_USER = "wjtest"
UNIT = Path("/etc/systemd/system/wjtestd.service")


def call(c: Client, method: str, path: str, body=None, timeout: float = 60):
    try:
        return c.request(method, path, body, timeout=timeout)
    except DaemonError as e:
        ui.die(e.args[0])


def at(node: str | None, layout: config.Layout) -> str:
    if not node:
        return ""
    nodes.need(node, layout)
    return f"/nodes/{node}"


def run(argv: list[str], layout: config.Layout) -> int:
    cmd, rest = argv[0], argv[1:]
    if cmd == "id":
        return show_id(rest, layout)
    if cmd == "cert":
        return cert(rest, layout)
    if cmd == "node":
        return node(rest, layout)
    if cmd == "paired":
        return paired_cmd(rest, layout)
    if cmd == "settings":
        return settings_cmd(rest, layout)
    if cmd == "lan":
        return lan_cmd(rest, layout)
    if cmd == "share":
        return share_cmd(rest, layout)
    if cmd == "locations":
        return locations_cmd(rest, layout)
    if cmd == "where":
        return where_cmd(rest, layout)
    if cmd == "pair":
        return pair(rest, layout)
    if cmd == "scan":
        return scan_cmd(rest, layout)
    if cmd == "screen":
        return screen(rest, layout)
    ui.die(f"unknown command {cmd}")


# ---- pairing (daemon/paired.py) ---------------------------------------------

def pair_node(rest: list[str], layout: config.Layout) -> int:
    """wjtest pair <address | pairing code> [--name N]: pairs this computer with a node. By
    address: asks it, and it's allowed there after comparing the 6-digit code shown here; by a
    code made there (wjtest paired code): paired at once."""
    p = util.Parser(prog="wjtest pair", description=pair_node.__doc__)
    p.add_argument("what", help="the node's address (host or host:port), or a pairing code (wjtest-pair:...)")
    p.add_argument("--name", help="what to call the node here (default: its own name)")
    p.add_argument("--pair-port", type=int, default=7312, help="the node's pairing port (7312)")
    p.add_argument("--no-wait", action="store_true", help="don't wait for the answer (wjtestd keeps asking)")
    a = p.parse_args(rest)
    c = Client(layout).ensure()
    if identity.is_code(a.what):
        return _added(call(c, "POST", "/nodes", {"name": a.name, "code": a.what}, timeout=90))
    r = call(c, "POST", "/nodes/requests", {"address": a.what, "name": a.name, "enrol_port": a.pair_port})
    if r["state"] == "approved":
        ui.log(f"{r['name']} at {r['address']} has this computer paired already: added again here")
        if r.get("warning"):
            ui.warn(r["warning"])
        return 0
    ui.log(f"asked {r['address']} to pair; it will be {r['name']} here")
    print(f"\n    verification code:  {r['code']}\n")
    ui.log("it's allowed on the node after checking it shows the same code (its Lab, or "
           "wjtest paired there)")
    if a.no_wait:
        return 0
    ui.log("waiting for the answer (Ctrl+C stops waiting; wjtestd keeps asking)")
    try:
        while True:
            time.sleep(3)
            x = next((q for q in call(c, "GET", "/nodes/requests") if q["id"] == r["id"]), None)
            if x is None or x["state"] == "pending":
                continue
            if x["state"] == "approved":
                ui.log(f"paired: {r['name']} added (wjtest node list)")
                return 0
            ui.die(f"{x['state']}" + (f": {x['error']}" if x.get("error") else ""))
    except KeyboardInterrupt:
        print()
        return 130


def _added(r: dict) -> int:
    ui.log(f"paired with {r['name']} at {r['address']} ({identity.show_fp(r['fingerprint'])[:19]}...)")
    if r.get("warning"):
        ui.warn(r["warning"])
        return 1
    info = r.get("info", {})
    may = "test and control" if info.get("control", info.get("admin")) else "test" if info.get("test", True) else "nothing yet (paused)"
    ui.log(f"{r['name']}: wjtest {info.get('version')} on {info.get('node')}; it lets this computer {may}; "
           f"its machines: wjtest lease {r['name']}/<machine>")
    return 0


def _limits(lim: dict, defaults: dict | None = None) -> str:
    """A paired computer's limits in words: its own, else the node's defaults (marked so)."""
    out = []
    for k, what in (("vms", "VMs at once"), ("kept", "kept VMs"), ("kept_gb", "GiB kept")):
        v = lim.get(k, None if defaults is None else defaults.get(k))
        if v is not None:
            out.append(f"{what} {v:g}" if v else f"{what} unlimited")
    return ", ".join(out)


def settings_cmd(rest: list[str], layout: config.Layout) -> int:
    """wjtest settings [<key> [<value> | --reset]] [--node N]: this computer's limits and
    policies (the UI's Settings › System › Limits and Access › Policies)."""
    node_name, rest = _node_opt(rest)
    p = util.Parser(prog="wjtest settings", description=settings_cmd.__doc__)
    p.add_argument("key", nargs="?", help="a setting (table.key, or its key alone): idle_s, per_user, ...")
    p.add_argument("value", nargs="?", help="its new value, in the unit shown")
    p.add_argument("--reset", action="store_true", help="back to its default")
    a = p.parse_args(rest)
    c = Client(layout).ensure()
    base = f"{at(node_name, layout)}/settings"
    if a.key and (a.value is not None or a.reset):
        x = call(c, "PATCH", base, {a.key: None if a.reset else a.value})
    else:
        x = call(c, "GET", base)
    rows = [s for s in x["settings"] if not a.key or a.key in (s["key"], s["key"].split(".", 1)[1])]
    if a.key and not rows:
        ui.die(f"no setting {a.key} (wjtest settings lists them)")
    show = lambda s, v: ("on" if v else "off") if s["kind"] == "switch" else (     # noqa: E731
        dict(s["choices"]).get(v, v) if s["kind"] == "choice" else
        (s["zero"] if v == 0 and s["zero"] else f"{v:g} {s['unit']}".rstrip()))
    for g in x["groups"]:
        mine = [s for s in rows if s["group"] == g["key"]]
        if not mine:
            continue
        print(g["label"])
        for s in mine:
            v = s["value"] if s["value"] is not None else s["default"]
            note = "" if s["value"] is not None else "  (default)"
            print(f"  {s['key']:<30} {show(s, v):<24} {s['label']}{note}")
    return 0


def _access(x: dict) -> str:
    """What a node lets a computer do (an older node's row says admin, and nothing of test)."""
    return "test, control" if x.get("control", x.get("admin")) else "test" if x.get("test", True) else "paused"


def paired_cmd(rest: list[str], layout: config.Layout) -> int:
    """wjtest paired [list | allow <id> [--control] | deny <id> | set <name> ... | rename <name> <new>
    | unpair <name> | code [--control]] [--node N]."""
    node_name, rest = _node_opt(rest)
    sub = rest[0] if rest and not rest[0].startswith("-") else "list"
    args = rest[1:] if rest and rest[0] == sub else rest
    p = util.Parser(prog=f"wjtest paired {sub}")
    if sub in ("allow", "deny"):
        p.add_argument("id", help="the request's id (wjtest paired)")
        if sub == "allow":
            p.add_argument("--control", action="store_true", help="it may manage this node too, not only test on it")
            p.add_argument("--name", help="another name for it here than the one it asked under")
    elif sub == "set":
        p.add_argument("name")
        p.add_argument("--test", action=argparse.BooleanOptionalAction, default=None,
                       help="it may lease and use this node's machines")
        p.add_argument("--control", action=argparse.BooleanOptionalAction, default=None,
                       help="it may manage this node (includes test)")
        for k, what in (("vms", "leased VMs at once"), ("kept", "kept VMs"), ("kept-gb", "GiB of kept VMs and saved layers")):
            p.add_argument(f"--{k}", metavar="N|default", help=f"its own limit: {what} (0: none; default: the node's)")
    elif sub == "rename":
        p.add_argument("name")
        p.add_argument("new")
    elif sub == "unpair":
        p.add_argument("name")
    elif sub == "code":
        p.add_argument("--control", action="store_true", help="the computer using it gets control too")
        p.add_argument("--address", help="the address to reach this node at (default: [node] address, else its name)")
    elif sub != "list":
        ui.die("wjtest paired [list | allow <id> [--control] | deny <id> | set <name> [--test|--no-test] "
               "[--control|--no-control] | rename <name> <new> | unpair <name> | code [--control]] [--node N]")
    a = p.parse_args(args)
    c = Client(layout).ensure()
    base = f"{at(node_name, layout)}/paired"
    if sub == "allow":
        r = call(c, "POST", f"{base}/requests/{a.id}/allow", {"control": a.control, "name": a.name})
        ui.log(f"paired with {r['name']}: it may {_access(r)}")
        return 0
    if sub == "deny":
        r = call(c, "DELETE", f"{base}/requests/{a.id}")
        ui.log(f"denied {r['name']}'s request")
        return 0
    if sub in ("set", "rename"):
        body = {"test": a.test, "control": a.control} if sub == "set" else {"name": a.new}
        body = {k: v for k, v in body.items() if v is not None}
        if sub == "set":
            lim = {k: (None if v == "default" else v) for k, v in
                   (("vms", a.vms), ("kept", a.kept), ("kept_gb", a.kept_gb)) if v is not None}
            if lim:
                body["limits"] = lim
        r = call(c, "PATCH", f"{base}/{a.name}", body)
        ui.log(f"{r['name']}: {_access(r)}" + (f"; limits {_limits(r['limits'])}" if r.get("limits") else ""))
        return 0
    if sub == "unpair":
        call(c, "DELETE", f"{base}/{a.name}")
        ui.log(f"unpaired {a.name}; its connections are closed")
        return 0
    if sub == "code":
        r = call(c, "POST", f"{base}/code", {"control": a.control, "address": a.address})
        left = int((r["expires"] - time.time()) / 60)
        ui.log(f"a pairing code ({'test and control' if r['control'] else 'test'}), valid {left} minutes, once; "
               "on the computer to pair:")
        print(f"wjtest pair {r['code']}")
        return 0
    x = call(c, "GET", base)
    if not x["on"]:
        print("remote access is off: nothing can pair or connect (wjtest share on)")
    elif not x.get("visible"):
        print("not visible: requests to pair are refused (wjtest share visible)")
    for r in x["requests"]:
        print(f"request {r['id']}  code {r['code']}  {r['name']:<16} {r['device'] or '?':<20} from {r['ip']}")
    if x["requests"]:
        print("compare the code with the one the computer shows, then: wjtest paired allow <id> [--control]\n")
    if not x["computers"]:
        print("no paired computers (wjtest share visible here; then on the other computer: wjtest pair "
              f"{(x.get('listen') or '<this address>').split(':')[0]})")
    for r in x["computers"]:
        when = time.strftime("%Y-%m-%d", time.localtime(r.get("added") or 0))
        own = f"  limits: {_limits(r['limits'])}" if r.get("limits") else ""
        print(f"{r['name']:<20} {_access(r):<14} {r.get('device') or '-':<20} paired {when}{own}")
    return 0


# ---- the machine's own screen in the UI (daemon/hostscreen.py) -------------

def screen(rest: list[str], layout: config.Layout) -> int:
    """wjtest screen [status] | password [<pw>|-] [--clear] [--node <n>] | policy admins|users|off:
    the host's VNC server, which wjtestd relays to the UI's Screen page, and who on other
    computers may use it."""
    p = util.Parser(prog="wjtest screen", description=screen.__doc__)
    p.add_argument("what", nargs="?", default="status", choices=["status", "password", "policy"])
    p.add_argument("password", nargs="?", help="the VNC server's password; - reads it from stdin; "
                                               "left out: asked for. With policy: admins, users or off")
    p.add_argument("--clear", action="store_true", help="remove the password")
    p.add_argument("--node", help="a node this computer has control of")
    a = p.parse_args(rest)
    c = Client(layout).ensure()
    base = at(a.node, layout)
    if a.what == "policy":
        if a.node:
            ui.die("the policy is the node's own setting: set it on that computer")
        if a.password not in ("admins", "users", "off"):
            ui.die("wjtest screen policy admins|users|off")
        call(c, "PUT", "/host/screen/policy", {"policy": a.password})
        ui.log({"admins": "computers with control may take control of this screen",
                "users": "every paired computer may take control of this screen",
                "off": "no paired computer sees this screen (phones paired with the UI still do: they act as the node's user)"}[a.password])
        return 0
    if a.what == "password":
        if a.clear:
            pw = ""
        elif a.password == "-":
            pw = sys.stdin.readline().rstrip("\n")
        elif a.password:
            pw = a.password
        else:
            import getpass
            pw = getpass.getpass("the VNC server's password: ")
        if not a.clear and not pw:
            ui.die("no password given")
        call(c, "PUT", f"{base}/host/screen/password", {"password": pw})
        ui.log("password removed" if a.clear else "password set: the Screen page logs in with it")
        return 0
    x = call(c, "GET", f"{base}/host/screen")
    if "vnc" in x:
        print(f"VNC server   {x['vnc']}: {x['server'] or 'nothing answers'}")
        print(f"password     {'set' if x['password'] else 'not set (wjtest screen password)'}")
    print(f"who          host_screen = {x['policy']}; this computer: {x['access'] or 'no access'}")
    print(f"control      {x['holder'] or 'none'}" + (f" (paired with {x['pair']})" if x.get("pair") else ""))
    return 0


# ---- the web UI on the local network (daemon/lan.py) ------------------------------------------

def lan_cmd(rest: list[str], layout: config.Layout) -> int:
    """wjtest lan [on|off|status] [--port N]: the web UI on this machine's local network."""
    c = Client(layout).ensure()
    sub = rest[0] if rest and not rest[0].startswith("-") else "status"
    port = rest[rest.index("--port") + 1] if "--port" in rest and rest.index("--port") + 1 < len(rest) else None
    if sub not in ("on", "off", "status"):
        ui.die("wjtest lan [on|off|status] [--port N]")
    if sub == "status":
        x = call(c, "GET", "/lan")
    else:
        x = call(c, "POST", "/lan", {"enabled": sub == "on", **({"port": port} if port else {})})
    if not x["running"]:
        print("the web UI on the local network is off (wjtest lan on)")
    else:
        print(f"the web UI on the local network: port {x['port']}, paired browsers only")
        for u in x["urls"]:
            print(f"  {u}")
        print(f"  its certificate: {identity.show_fp(x['fingerprint'])}" if x.get("fingerprint") else "", end="")
        print("\npair a phone or another computer: wjtest pair")
    for dev in x.get("devices", []):
        print(f"  device {dev['id']}: {dev['name']} (paired {dev['paired']}, last seen {dev['last_seen']} from {dev.get('ip', '?')})")
    return 0


def share_cmd(rest: list[str], layout: config.Layout) -> int:
    """wjtest share [on|off|status] | visible [<time>|off] [--node N]: whether other computers may
    use this one's machines (the UI's Lab); off keeps the paired computers, for when it's on
    again. Visible (10 minutes unless a time is given: 90s, 10m, 1h): remote access on, and other
    computers find this one (wjtest scan) and ask to pair; it ends by itself, or once one is
    paired."""
    c = Client(layout).ensure()
    words = [w for w in rest if not w.startswith("--node") and w not in _node_value(rest)]
    base = at(_node_value(rest)[0] if _node_value(rest) else None, layout)
    sub = words[0] if words else "status"
    if sub == "visible":
        how = words[1] if len(words) > 1 else "10m"
        seconds = 0 if how == "off" else duration(how)
        x = call(c, "POST", f"{base}/sharing/visible", {"seconds": seconds})
    elif sub not in ("on", "off", "status"):
        ui.die("wjtest share [on|off|status] | visible [<time>|off] [--node N]")
    elif base and sub != "status":
        ui.die("remote access is switched on the computer itself (only visible works with --node)")
    else:
        x = call(c, "GET", "/sharing") if sub == "status" else call(c, "POST", "/sharing", {"on": sub == "on"})
    people = f"{x['paired']} paired computer{'' if x['paired'] == 1 else 's'}"
    if x["on"]:
        print(f"remote access: on, listening on {x['address']} ({people})")
    else:
        print(f"remote access: off, no connections accepted ({people}, retained; turn on: wjtest share on)")
    if x.get("visible_until"):
        left = max(0, int(x["visible_until"] - time.time()))
        print(f"visible as {x.get('name', '?')} for {left // 60}:{left % 60:02d}: on the other computer, wjtest scan, "
              f"then wjtest pair {x['address'].split(':')[0]}")
    elif x["on"]:
        print("not visible: requests to pair are refused (wjtest share visible makes it visible for 10 minutes)")
    return 0


def _node_value(rest: list[str]) -> list[str]:
    """--node N or --node=N among the words: [N], or []."""
    for i, w in enumerate(rest):
        if w.startswith("--node="):
            return [w.split("=", 1)[1]]
        if w == "--node" and i + 1 < len(rest):
            return [rest[i + 1]]
    return []


def duration(text: str) -> float:
    """90, 90s, 10m, 1h: seconds."""
    m = re.fullmatch(r"(\d+(?:\.\d+)?)\s*([smh]?)", text.strip().lower())
    if not m:
        ui.die(f"a time like 90s, 10m or 1h, not {text!r}")
    return float(m.group(1)) * {"": 1, "s": 1, "m": 60, "h": 3600}[m.group(2)]


def scan_cmd(rest: list[str], layout: config.Layout) -> int:
    """wjtest scan: the computers visible on the local network now (wjtest share visible there),
    to pair with by their address."""
    c = Client(layout).ensure()
    found = call(c, "GET", "/nodes/scan")
    ui.emit(found)
    if not found:
        print("no visible computers found on this network: make one visible (its Lab, or wjtest share visible "
              "there), or pair by its address (wjtest pair <host>)")
        return 0
    print(f"{'COMPUTER':<20} {'ADDRESS':<24} {'SYSTEM':<8} {'VERSION':<9} HERE")
    for x in found:
        here = f"node {x['node_here']}" if x.get("node_here") else x.get("asked") or ""
        print(f"{x.get('node', '?'):<20} {x['ip'] + ':' + str(x.get('port', 7311)):<24} {x.get('os', ''):<8} "
              f"{x.get('version', ''):<9} {here}")
    print("pair: wjtest pair <address>; compare the 6-digit code shown here with the one shown there")
    return 0


def locations_cmd(rest: list[str], layout: config.Layout) -> int:
    """wjtest locations [MACHINE...] [--json] | locations order NAME...: the computers a test can
    run on, in the preferred order (placement.py); with machine names, their state on each."""
    from ..catalog import placement
    c = Client(layout).ensure()
    if rest[:1] == ["order"]:
        names = rest[1:]
        known = [placement.LOCAL, *[n["name"] for n in call(c, "GET", "/nodes")]]
        unknown = [n for n in names if n not in known]
        if unknown:
            ui.die(f"unknown: {', '.join(unknown)} (computers: {', '.join(known)})")
        placement.set_order(names)
        print("preferred order:", " > ".join(placement.ordered(known[1:])))
        return 0
    names = [x for x in rest if not x.startswith("-")]
    locs = placement.locations(c, names or None)
    ui.emit([{"name": x.name, "online": x.online, "error": x.error, **x.info} for x in locs])
    print(f"{'#':<3} {'COMPUTER':<14} {'STATE':<9} {'CPU':<8} {'MEMORY FREE':<17} {'SLOTS':<10} "
          + ("  ".join(f"{n:<24}" for n in names) if names else "MACHINES BUILT"))
    for i, x in enumerate(locs, 1):
        if not x.online:
            print(f"{i:<3} {x.name:<14} {'offline':<9} {x.error}")
            continue
        info = x.info
        mem = f"{info['free_mb'] // 1024}/{info['capacity_mb'] // 1024} GiB" + (" WSL" if info.get("wsl") else "")
        slots = ", ".join(f"{k} {v['used']}/{v['limit']}" for k, v in info.get("slots", {}).items()) or "-"
        if names:
            cells = []
            for n in names:
                m = x.machine(n) or {}
                cells.append("not defined" if not m.get("defined") else "not built" if not m.get("built")
                             else ("ready" if m["can_start"] else m["reason"]) + ("" if m.get("native") else " (emulated)"))
            tail = "  ".join(f"{t[:24]:<24}" for t in cells)
        else:
            built = [m["name"] for m in info.get("machines", []) if m.get("built")]
            tail = ", ".join(built) or "-"
        print(f"{i:<3} {x.name:<14} {'online':<9} {info.get('host_arch', '?'):<8} {mem:<17} {slots:<10} {tail}")
    print(f"\norder: {' > '.join(x.name for x in locs)}  (change: wjtest locations order NAME...)")
    return 0


def where_cmd(rest: list[str], layout: config.Layout) -> int:
    """wjtest where MACHINE... [--emulated]: the computer each would run on now, and why."""
    from ..catalog import placement
    names = [x for x in rest if not x.startswith("-")]
    if not names:
        ui.die("wjtest where MACHINE... [--emulated]")
    emulated = "--emulated" in rest
    c = Client(layout).ensure()
    plain = [n for n in names if nodes.split(n, layout)[0] is None]
    locs = placement.locations(c, plain or None) if plain else []
    rc = 0
    for n in names:
        node, machine = nodes.split(n, layout)
        if node:
            print(f"{n} -> {n} (named with its computer)")
            continue
        chosen, verdicts = placement.decide(machine, locs, emulated=emulated)
        if chosen is None:
            print(f"{n} -> nowhere")
            rc = 1
        else:
            how = next(v.reason for v in verdicts if v.location is chosen)
            print(f"{n} -> {chosen.ref(machine)} ({how})")
        for i, v in enumerate(verdicts, 1):
            mark = {"chosen": "*", "queue": "*", "candidate": "+", "skipped": "-"}[v.state]
            print(f"  {mark} {i} {v.location.name:<14} {v.reason}")
    return rc


def pair(rest: list[str], layout: config.Layout) -> int:
    """wjtest pair <address | code>: pairs with a node (pair_node). wjtest pair alone: a one-time
    code (10 minutes) for a phone, as a QR code to scan with it (qrencode draws it in the terminal
    when installed), and as an address to type."""
    if rest:
        return pair_node(rest, layout)
    c = Client(layout).ensure()
    x = call(c, "POST", "/devices/pair")
    if not x["urls"]:
        ui.die("this machine has no address on a network to pair from")
    first = x["urls"][0]
    if shutil.which("qrencode"):
        subprocess.run(["qrencode", "-t", "ANSIUTF8", "-m", "2", first])
    else:
        print("(install qrencode to see a QR code here; or open Lab › Browsers in the UI)")
    print(f"open on the device (within {x['expires_in'] // 60} minutes, once):")
    for u in x["urls"]:
        print(f"  {u}")
    if x.get("fingerprint"):
        print(f"the browser asks whether to trust this machine's certificate: {identity.show_fp(x['fingerprint'])}")
    return 0


# ---- this machine's identity -----------------------------------------------------------------

def show_id(rest: list[str], layout: config.Layout) -> int:
    layout.init()
    me = identity.Identity(layout).ensure()
    if "--cert" in rest:
        print(identity.cert_token(me.pem))
        return 0
    print(f"fingerprint: {identity.show_fp(me.fingerprint)}")
    print(f"  ({me.fingerprint})")
    print("the 6-digit code of a pairing request comes from this and the node's fingerprint")
    return 0


def cert(rest: list[str], layout: config.Layout) -> int:
    if rest[:1] != ["rotate"]:
        ui.die("wjtest cert rotate")
    c = Client(layout)
    if c.alive():
        r = call(c, "POST", "/identity/rotate")
        old, new = r["old"], r["new"]
    else:
        layout.init()
        old, new = identity.Identity(layout).rotate()
    ui.log(f"new certificate: {identity.show_fp(new)}")
    if old:
        ui.log(f"(was {identity.show_fp(old)})")
    ui.warn("pair again with every node this computer uses (wjtest node rm <node>; wjtest pair <host>), and every "
            "computer paired with this one must pair again too")
    return 0


# ---- nodes this machine uses -----------------------------------------------------------------

def node(rest: list[str], layout: config.Layout) -> int:
    sub = rest[0] if rest else "list"
    args = rest[1:]
    if sub == "install":
        return install(args, layout)
    if sub == "uninstall":
        if sys.platform != "darwin":
            ui.die("node uninstall: on Linux, systemctl disable --now wjtestd, then remove "
                   f"{UNIT} (and the user {NODE_USER} with {NODE_HOME} when no longer needed)")
        pu = util.Parser(prog="wjtest node uninstall")
        pu.add_argument("--purge", action="store_true", help="also delete the wjtest user and its data")
        from ..sharing import nodemac
        return nodemac.uninstall(pu.parse_args(args))
    c = Client(layout).ensure()
    if sub == "add":
        # wjtest pair <code> by another name (pair_node); by address: wjtest pair <address>.
        p = util.Parser(prog="wjtest node add")
        p.add_argument("name", nargs="?", help="what to call the node here (default: its own name)")
        p.add_argument("code", nargs="?", help="a pairing code from the node (wjtest paired code there)")
        a = p.parse_args(args)
        if a.name and identity.is_code(a.name) and not a.code:
            a.name, a.code = None, a.name
        if not a.code or not identity.is_code(a.code):
            ui.die("wjtest node add [<name>] <pairing code>; by address: wjtest pair <host>")
        return _added(call(c, "POST", "/nodes", {"name": a.name, "code": a.code}, timeout=90))
    if sub == "list":
        rows = call(c, "GET", "/nodes?status=1", timeout=30)
        if not rows:
            print("no nodes (wjtest pair <host>)")
            return 0
        print(f"{'NODE':<12} {'ADDRESS':<28} {'MAY':<14} {'STATE':<8} {'VERSION':<8} {'MEMORY':<18} LEASES")
        for x in rows:
            # A node inside WSL2 has the memory of WSL's VM (.wslconfig), not the computer's.
            mem = (f"{x.get('used_mb', 0)}/{x.get('capacity_mb', 0)} MB" + (" WSL" if x.get("wsl") else "")
                   if x.get("ok") else "")
            state = "ok" if x.get("ok") else "error"
            may = _access(x) if x.get("ok") else "-"
            print(f"{x['name']:<12} {x['address']:<28} {may:<14} {state:<8} "
                  f"{(x.get('version') or '-'):<8} {mem:<18} {x.get('leases', 0)}")
            if not x.get("ok"):
                print(f"  {x.get('error')}")
        return 0
    if sub == "update":
        return node_update(c, args, layout)
    if sub == "rm":
        if not args:
            ui.die("wjtest node rm <name>")
        call(c, "DELETE", f"/nodes/{args[0]}")
        ui.log(f"removed {args[0]} (its leases from here end after the node's grace period)")
        return 0
    ui.die("wjtest node add|list|update|rm|install")


def node_update(c: Client, args: list[str], layout: config.Layout) -> int:
    """This computer's wjtest sent to a node, which checks it and switches to it when nothing
    runs there (nodeupdate.py); then waits until it's back on it (or put the old code back)."""
    import time
    p = util.Parser(prog="wjtest node update",
                                description="Send this computer's wjtest to a node: it updates itself (this computer has control of it).")
    p.add_argument("name", help="the node")
    p.add_argument("--now", action="store_true", help="switch at once, stopping what runs there (else: when it's idle)")
    p.add_argument("--no-wait", action="store_true", help="don't wait for it to come back on the new code")
    a = p.parse_args(args)
    nodes.need(a.name, layout)
    ui.log(f"sending this computer's wjtest to {a.name}")
    r = call(c, "POST", f"/nodes/{a.name}/update" + ("?now=1" if a.now else ""), timeout=660)
    ui.log(f"{a.name}: {r['from']} -> {r['to']}, checked there ({r.get('bytes', 0) // 1024} KB)")
    if r["restart"] == "when idle":
        ui.log(f"{a.name} switches to it when nothing runs there; now: " + "; ".join(r["busy"][:5])
               + ("" if len(r["busy"]) <= 5 else f" (and {len(r['busy']) - 5} more)"))
        if a.no_wait:
            return 0
    elif a.no_wait:
        ui.log(f"{a.name} is starting again on it")
        return 0
    # Back on it: its last update is this one and up (or rolled back: the old code again).
    end = time.time() + (3600 if r["restart"] == "when idle" else 300)
    while time.time() < end:
        time.sleep(3)
        try:
            st = c.request("GET", f"/nodes/{a.name}/daemon/update", timeout=15, quiet=True)
        except DaemonError:
            continue                                   # restarting
        last = st.get("last") or {}
        if last.get("id") == r["id"] and last.get("state") == "up":
            ui.log(f"{a.name} runs wjtest {st.get('version')} now")
            return 0
        if last.get("id") == r["id"] and last.get("state") == "rolled back":
            ui.die(f"{a.name}'s new daemon didn't come up: it's back on {r['from']} (its log says why: wjtestd.log)")
    ui.die(f"{a.name} isn't back on the new code yet: wjtest node list shows its version")


def _node_opt(args: list[str]) -> tuple[str | None, list[str]]:
    if "--node" in args:
        i = args.index("--node")
        if i + 1 >= len(args):
            ui.die("--node NAME")
        return args[i + 1], args[:i] + args[i + 2:]
    return None, args


# ---- node install ----------------------------------------------------------------------------

def unit_text(python: str, home: Path, user_name: str) -> str:
    return f"""[Unit]
Description=wjtest daemon (shared test node)
After=network-online.target
Wants=network-online.target

[Service]
User={user_name}
Group={user_name}
Environment=WJTEST_HOME={home}
Environment=XDG_CONFIG_HOME={home}/.config
WorkingDirectory={home}
ExecStart={python} -m wjtest daemon run
Restart=on-failure
# Stopping or restarting it stops wjtestd alone: the VMs and Android devices it started are in
# its control group too, and systemd's default (control-group) would end them all.
KillMode=process
UMask=0077
NoNewPrivileges=yes
PrivateTmp=yes

[Install]
WantedBy=multi-user.target
"""


def config_text(listen: str, name: str, enrol_port: int = 7312, extra: str = "") -> str:
    return f"""# wjtest node settings
[node]
name = "{name}"
# The network listener: mutual TLS, paired computers' certificates only.
listen = "{listen}"
# The address dev boxes reach it at, as written into invites (default: this host's name).
# address = "lab1.example.com:{identity.split_address(listen)[1]}"
# The enrolment port, open only while an invite is pending.
enrol_port = {enrol_port}
{extra}"""


def install(args: list[str], layout: config.Layout) -> int:
    """Runs this machine as a shared node: a system service as an
    unprivileged wjtest user (groups kvm and docker), WJTEST_HOME at /var/lib/wjtest (0700)."""
    p = util.Parser(prog="wjtest node install")
    p.add_argument("--listen", default=f"0.0.0.0:{7311}", help="network address (default 0.0.0.0:7311)")
    p.add_argument("--name", default=socket.gethostname().split(".")[0], help="the node's name in invites")
    p.add_argument("--enrol-port", type=int, default=7312, help="the enrolment port (default 7312)")
    p.add_argument("--set", action="append", default=[], metavar="KEY=VALUE",
                   help="another [node] setting for a new config.toml, e.g. vm_display=\"none\"")
    p.add_argument("--print", action="store_true", help="show what would be done; change nothing")
    if sys.platform == "darwin" or os.environ.get("WJTEST_NODE_PLATFORM") == "darwin":
        p.add_argument("--no-autologin", action="store_true", help="don't log in as the node user automatically")
        p.add_argument("--no-containers", action="store_true", help="no Colima for the node user (VMs only)")
        p.add_argument("--screen", action="store_true",
                       help="the node's screen in the UI: Screen Sharing on, its VNC password given to wjtestd, "
                            "and a pf rule so it's reachable only through wjtestd")
        p.add_argument("--screen-open", action="store_true", help="with --screen: no pf rule (stays reachable)")
        p.add_argument("--screen-password", metavar="PW", help="with --screen: the VNC password (8 characters used; "
                                                               "default random)")
        p.add_argument("--password", metavar="PW|-",
                       help="the node user's password (- reads it from stdin); default: kept when automatic "
                            "login knows it, else random and printed once")
        from ..sharing import nodemac
        return nodemac.install(p.parse_args(args))
    if sys.platform == "win32" or os.environ.get("WJTEST_NODE_PLATFORM") == "win32":
        from ..sharing import nodewin
        return nodewin.install(p.parse_args(args))
    a = p.parse_args(args)
    python = hostos.stable_python()
    unit = unit_text(python, NODE_HOME, NODE_USER)
    cfg_file = NODE_HOME / ".config" / "wjtest" / "config.toml"
    groups = [g for g in ("kvm", "docker") if _group(g)]
    steps = [
        f"user {NODE_USER} (system, home {NODE_HOME}, groups {', '.join(groups) or '-'})",
        f"{NODE_HOME} (0700, owned by {NODE_USER})",
        f"{cfg_file} (listen = {a.listen}, unless it exists)",
        f"{UNIT} (runs {python} -m wjtest daemon run)",
        "systemctl enable --now wjtestd",
    ]
    if a.print:
        ui.log("wjtest node install would set up:")
        for s in steps:
            print(f"  {s}")
        print("\n" + unit)
        return 0
    if os.geteuid() != 0:
        ui.die("node install sets up a system service: run it as root (sudo wjtest node install), "
               "or --print to see what it does")
    if not shutil.which("systemctl"):
        ui.die("no systemd here: run `wjtest daemon run` as the node user from another service manager")
    if not _user(NODE_USER):
        subprocess.run(["useradd", "--system", "--home-dir", str(NODE_HOME), "--shell", "/usr/sbin/nologin",
                        "--user-group", NODE_USER], check=True)
        ui.log(f"created the user {NODE_USER}")
    for g in groups:
        subprocess.run(["usermod", "-aG", g, NODE_USER], check=True)
    import pwd                                    # Unix only (not on Windows)
    pw = pwd.getpwnam(NODE_USER)
    NODE_HOME.mkdir(parents=True, exist_ok=True)
    cfg_file.parent.mkdir(parents=True, exist_ok=True)
    if not cfg_file.exists():
        cfg_file.write_text(config_text(a.listen, a.name, a.enrol_port, "".join(f"{kv}\n" for kv in a.set)),
                            encoding="utf-8")
        ui.log(f"wrote {cfg_file}")
    else:
        ui.log(f"kept {cfg_file} (check its listen setting)")
    for d in (NODE_HOME, *NODE_HOME.rglob("*")):
        with _suppress():
            os.chown(d, pw.pw_uid, pw.pw_gid)
    os.chmod(NODE_HOME, 0o700)
    # The service user must be able to run this wjtest (not one inside someone's home).
    probe = subprocess.run(["runuser", "-u", NODE_USER, "--", python, "-c", "import wjtest, aiohttp, cryptography"],
                           capture_output=True, text=True)
    if probe.returncode != 0:
        ui.die(f"the {NODE_USER} user can't run {python} with wjtest ({probe.stderr.strip()[-200:]}). Install "
               f"wjtest where every user can read it, then run that one's `wjtest node install`: e.g. a venv in "
               f"/opt/wjtest owned by {NODE_USER} (so `wjtest node update` can update it), or as root "
               "pipx install --global wjtest (updated by hand)")
    # `wjtest node update` replaces the package as the node's user (nodeupdate.stage): say now
    # if it won't be able to, rather than at the first update.
    can = subprocess.run(["runuser", "-u", NODE_USER, "--", python, "-c", UPDATABLE], capture_output=True, text=True)
    if can.returncode == 0 and can.stdout.strip() != "yes":
        ui.log(update_note(can.stdout.strip(), sys.prefix))
    UNIT.write_text(unit)
    subprocess.run(["systemctl", "daemon-reload"], check=True)
    subprocess.run(["systemctl", "enable", "--now", "wjtestd.service"], check=True)
    ui.log(f"wjtestd runs as {NODE_USER}, listening on {a.listen}")
    ports = [identity.split_address(a.listen)[1], a.enrol_port]
    open_firewall(ports)
    if hostos.wsl() == 2:
        # The Windows side: .wslconfig, the Hyper-V firewall rule, the startup task (wslwin.py).
        from ..sharing import wslwin
        if not wslwin.setup(ports):
            wsl_firewall_hint(ports)
    admin = f"sudo -u {NODE_USER} env WJTEST_HOME={NODE_HOME} XDG_CONFIG_HOME={NODE_HOME}/.config {shlex.quote(python)} -m wjtest"
    ui.log("on this machine (to pair another computer with it: make it visible, then on that computer Lab › "
           "Add a computer, or wjtest scan and wjtest pair <this machine>):")
    print(f"  {admin} share visible         # found by scans, requests to pair taken, for 10 minutes")
    print(f"  {admin} paired                # requests to pair (allow <id> [--control]), paired computers")
    print(f"  {admin} doctor                # includes the network exposure check")
    print(f"  {admin} vm create ubuntu-gnome")
    ui.log("also: disk encryption (LUKS with TPM2 unlock), a default-deny firewall allowing the listen port "
           "(and TCP and UDP 7312 while pairing: visible), key-only admin SSH")
    return 0


# Run as the node's user: "yes", or the package folder it can't change.
UPDATABLE = ("import os; from wjtest.sharing.nodeupdate import package_dir; p = package_dir(); "
             "print('yes' if os.access(p, os.W_OK) and os.access(p.parent, os.W_OK) else p)")


def update_note(pkg: str, prefix: str) -> str:
    """What to do so `node update` works, when the node's user can't change `pkg`."""
    own = prefix if pkg.startswith(prefix.rstrip("/") + "/") else str(Path(pkg).parent)
    return (f"note: {NODE_USER} can't change {pkg}, so `wjtest node update` can't update this node; to let it: "
            f"chown -R {NODE_USER}:{NODE_USER} {own} (or update wjtest here by hand)")


def open_firewall(ports: list[int]) -> None:
    """The node's ports through the system's firewall, when it is firewalld (Fedora, RHEL
    and their kin enable it) or ufw; otherwise a reminder. Found by the lab: on
    Fedora the node ran and nobody could reach it."""
    def active(unit: str) -> bool:
        return subprocess.run(["systemctl", "is-active", "--quiet", unit]).returncode == 0
    if shutil.which("firewall-cmd") and active("firewalld"):
        for p in ports:
            subprocess.run(["firewall-cmd", "--quiet", "--permanent", f"--add-port={p}/tcp"], check=False)
        subprocess.run(["firewall-cmd", "--quiet", "--reload"], check=False)
        ui.log(f"firewalld: opened {', '.join(f'{p}/tcp' for p in ports)} (permanently, in the default zone)")
    elif shutil.which("ufw") and "Status: active" in subprocess.run(["ufw", "status"], capture_output=True,
                                                                    text=True).stdout:
        for p in ports:
            subprocess.run(["ufw", "allow", f"{p}/tcp"], capture_output=True, check=False)
        ui.log(f"ufw: allowed {', '.join(f'{p}/tcp' for p in ports)}")
    else:
        ui.log(f"no firewalld or ufw active: if another firewall runs, allow {', '.join(map(str, ports))}/tcp")


def wsl_firewall_hint(ports: list[int]) -> None:
    """Inside WSL2 without interop: other computers come through Windows' Hyper-V firewall,
    which blocks them by default; only Windows, as an admin, opens it."""
    ui.log("WSL: let other computers in through Windows' Hyper-V firewall, once, in an elevated "
           "PowerShell on Windows (and networkingMode=mirrored in %UserProfile%\\.wslconfig):")
    print("  New-NetFirewallHyperVRule -Name wjtest -DisplayName wjtest -Direction Inbound "
          "-VMCreatorId '{40E0AC32-46A5-438A-A0B2-2B479E8F2E90}' -Protocol TCP "
          f"-LocalPorts {','.join(map(str, ports))}")


def _group(name: str) -> bool:
    try:
        import grp
        grp.getgrnam(name)
        return True
    except KeyError:
        return False


def _user(name: str) -> bool:
    try:
        import pwd
        pwd.getpwnam(name)
        return True
    except KeyError:
        return False


def _suppress():
    import contextlib
    return contextlib.suppress(OSError)
