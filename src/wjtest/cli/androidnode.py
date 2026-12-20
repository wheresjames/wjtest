"""wjtest android on another computer of the lab: a device ref with the node's name in front
(lab1/host/emulator-5600, lab1/host/pixel; a VM leased there, lab1/<machine>/<lease>, is reached
as any VM is), or --node NAME for what lists or joins (list, seen,
add, set, remove, kept). Each goes to the node's own routes (/host-devices, /phones and the
device page's: daemon/api/devices.py), so the node's permissions apply as in its UI: a device
watched there is watched here.

On a node, `adb` takes `shell` only (the device page's shell), `start` a package's launcher
(no activity), and `log` the log's last lines (no following).
"""

from __future__ import annotations

import shlex
import sys
import time
from pathlib import Path
from urllib.parse import quote

from .. import config, ui

NODE_SUBS = ("list", "seen", "add", "pair", "set", "remove", "kept")      # what takes --node
REF_SUBS = ("down", "shot", "tap", "swipe", "text", "key", "elements", "find", "install", "start", "stop", "log", "adb")


def split(ref: str, layout: config.Layout) -> tuple[str, str]:
    """(node, its local ref) for a node's device ref; ("", ref) for this computer's."""
    from ..sharing import nodes
    node, local = nodes.split(ref, layout)
    return node or "", local or ""


def _req(method: str, path: str, layout: config.Layout, body=None, timeout: float = 120):
    from ..client import Client, DaemonError
    try:
        return Client(layout).ensure().request(method, path, body, timeout=timeout)
    except DaemonError as e:
        said = str(e.args[0] if e.args else e)
        node = path.split("/")[2] if path.startswith("/nodes/") else ""
        # The node's own words: "this computer" is the node.
        ui.die(f"{node}: {said.replace('this computer', node)}" if node else said)


def _opt(args: list[str], name: str, default=None):
    if name in args:
        i = args.index(name)
        if i + 1 >= len(args):
            ui.die(f"{name}: a value", code=ui.USAGE)
        return args[:i] + args[i + 2:], args[i + 1]
    return args, default


def _flag(args: list[str], name: str) -> tuple[list[str], bool]:
    return [a for a in args if a != name], name in args


def _need(args: list[str], n: int, what: str) -> None:
    if len(args) < n:
        ui.die(f"usage: wjtest android {what}", code=ui.USAGE)


def by_node(sub: str, node: str, args: list[str], layout: config.Layout) -> int:
    """sub of wjtest android with --node: what lists or joins devices there."""
    from ..sharing import nodes
    nodes.need(node, layout)
    base = f"/nodes/{quote(node)}"
    if sub == "list":
        devs = _req("GET", base + "/host-devices", layout)
        ph = _req("GET", base + "/phones", layout)
        rows = [{**d, "ref": f"{node}/host/{d['serial']}"} for d in devs.get("devices", [])]
        phones = [{**p, "ref": f"{node}/host/{p['name']}"} for p in ph.get("phones", [])]
        ui.emit(rows + phones)
        if not rows and not phones:
            print(f"no Android devices on {node}")
        for d in rows:
            print(f"{d['ref']:<28} {d.get('device') or '-':<12} {d.get('holder') or '-':<14} {'window' if d.get('window') else 'headless'}")
        for p in phones:
            h = p.get("health") or {}
            what = " ".join(x for x in (p.get("make", ""), p.get("model", "")) if x) or p["serial"]
            state = (f"in use ({p['held']})" if p.get("held") else h.get("state", "?")) + (f" ({h['why']})" if h.get("why") and not p.get("held") else "")
            print(f"{p['ref']:<28} {p.get('device') or '-':<12} {p.get('holder') or '-':<14} phone: {what}, {state}")
        return 0
    if sub == "seen":
        ph = _req("GET", base + "/phones", layout)
        ui.emit(ph.get("seen", []))
        if ph.get("tools"):
            ui.die(f"{node}: {ph['tools']}")
        if not ph.get("seen"):
            print(f"nothing plugged into {node} that isn't joined already")
        for d in ph.get("seen", []):
            print(f"{d['serial']:<20} {d.get('model') or '-':<22} {'ready to add' if d['adb'] == 'device' else d['adb']}")
        return 0
    if sub == "pair":
        _need(args, 2, "pair HOST:PORT CODE --node NODE")
        _req("POST", base + "/phones/connect", layout, {"pair": args[0], "code": args[1]})
        ui.emit({"paired": args[0], "node": node})
        print(f"{node} paired with {args[0]}: wjtest android add NAME <its HOST:PORT> --node {node}")
        return 0
    if sub == "add":
        args, no_awake = _flag(args, "--no-awake")
        args, no_tidy = _flag(args, "--no-tidy")
        _need(args, 2, "add NAME SERIAL --node NODE")
        rec = _req("POST", base + "/phones", layout, {"serial": args[1], "name": args[0], "awake": not no_awake, "tidy": not no_tidy})
        # Allowed on the phone yet? Its prompt, waited for a while.
        until, said = time.time() + 120, False
        while True:
            p = next((x for x in _req("GET", base + "/phones", layout).get("phones", []) if x["name"] == rec["name"]), {})
            h = p.get("health") or {}
            if h.get("state") != "unauthorized" or time.time() >= until:
                break
            if not said:
                ui.log(f"{args[1]}: tap Allow on the phone's \"Allow USB debugging?\" prompt; waiting up to 2 minutes")
                said = True
            time.sleep(3)
        ui.emit({**p, "ref": f"{node}/host/{rec['name']}"})
        what = " ".join(x for x in (p.get("make", ""), p.get("model", "")) if x) or args[1]
        print(f"{node}/host/{rec['name']}: {what}, {h.get('state', '?')}" + (f" ({h['why']})" if h.get("why") else ""))
        return 0
    if sub == "set":
        args, new = _opt(args, "--name")
        args, awake = _opt(args, "--awake")
        args, tidy = _opt(args, "--tidy")
        _need(args, 1, "set NAME [--name NEW] [--awake on|off] [--tidy on|off] --node NODE")
        body: dict = {}
        for k, v in (("awake", awake), ("tidy", tidy)):
            if v is not None:
                if v not in ("on", "off"):
                    ui.die(f"--{k} {v}: on or off", code=ui.USAGE)
                body[k] = v == "on"
        if new:
            body["name"] = new
        rec = _req("PATCH", f"{base}/phones/{quote(args[0])}", layout, body)
        ui.emit(rec)
        print(f"{node}/host/{rec['name']}: screen kept on {'yes' if rec.get('awake', True) else 'no'}, "
              f"apps removed after a run {'yes' if rec.get('tidy', True) else 'no'}")
        return 0
    if sub == "remove":
        _need(args, 1, "remove NAME --node NODE")
        _req("DELETE", f"{base}/phones/{quote(args[0])}", layout)
        ui.emit({"removed": args[0]})
        print(f"{args[0]} removed from {node} (the phone itself is left as it is)")
        return 0
    if sub == "kept":
        kept = _req("GET", base + "/host-devices", layout).get("kept", [])
        ui.emit(kept)
        if not kept:
            print(f"no kept devices on {node}")
        for k in kept:
            print(f"{k['name']:<20} {k.get('device') or '-':<14} {k.get('owner') or '-':<14} {'running: ' + k['running'] if k.get('running') else 'stopped'}")
        return 0
    ui.die(f"wjtest android {sub} --node: not for another computer", code=ui.USAGE)
    return 2


def on_ref(sub: str, node: str, local: str, args: list[str], layout: config.Layout) -> int:
    """sub of wjtest android on a node's device (local: host/<serial or name>)."""
    from ..mobile import android
    from ..sharing import nodes
    nodes.need(node, layout)
    serial = android.device_serial(local)
    if not serial:
        ui.die(f"{node}/{local}: a device there is {node}/host/<serial> or {node}/host/<phone> (wjtest android list --node {node})",
               code=ui.USAGE)
    ref = f"{node}/host/{serial}"
    at = f"/nodes/{quote(node)}/host-devices/{quote(serial)}"
    if sub == "down":
        _req("DELETE", at, layout, timeout=180)
        ui.emit({"ref": ref, "stopped": True})
        print(f"stopped {ref}")
    elif sub == "shot":
        args, dest = _opt(args, "-o", f"{node}-{serial}-android.png")
        png = _req("GET", at + "/screenshot", layout, timeout=60)
        if not isinstance(png, bytes) or not png.startswith(b"\x89PNG"):
            ui.die(f"no picture from {ref}")
        Path(dest).write_bytes(png)
        ui.emit({"file": str(Path(dest).resolve())})
        print(dest)
    elif sub in ("tap", "swipe", "text", "key"):
        steps = _steps(sub, args)
        _req("POST", at + "/input", layout, {"do": steps}, timeout=120)
        ui.emit({"ref": ref, "do": steps})
    elif sub in ("elements", "find"):
        args, everything = _flag(args, "--all")
        args, tap = _flag(args, "--tap")
        found = _req("GET", at + "/elements" + ("?all=1" if everything else ""), layout, timeout=120)["elements"]
        if sub == "elements":
            ui.emit(found)
            for e in found:
                x, y, w, h = e["rect"]
                print(f"{e['class']:<16} {e['name'][:40]!r:<42} {e['id'][:28]:<28} {x},{y} {w}x{h}"
                      + (f"  [{' '.join(e['states'])}]" if e["states"] else ""))
            return 0
        _need(args, 1, "find <ref> TEXT [--tap]")
        e = android.find(found, " ".join(args))
        if not e:
            ui.emit(None)
            ui.die(f"nothing named {' '.join(args)!r} on the screen (wjtest android elements {ref})", code=ui.FAILED)
        if tap:
            _req("POST", at + "/input", layout, {"do": [{"click": list(e["center"])}]}, timeout=120)
        ui.emit(e)
        print(f"{e['center'][0]} {e['center'][1]}  {e['name'] or e['id']} ({e['class']})" + ("  tapped" if tap else ""))
    elif sub == "install":
        _need(args, 1, "install <ref> APK")
        apk = Path(args[0]).expanduser()
        if not apk.is_file():
            ui.die(f"{apk}: no such file")
        up = _req("POST", f"/nodes/{quote(node)}/uploads?name={quote(apk.name)}", layout, apk.read_bytes(), timeout=600)
        r = _req("POST", at + "/apps", layout, {"upload": up["id"]}, timeout=600)
        # As on a device of this computer's or a VM's: packages, output.
        ui.emit({"ref": ref, **r, "packages": [r["package"]] if r.get("package") else [], "output": r.get("out", "")})
        print(f"{r.get('package') or apk.name} installed on {ref}" + (f"\n{r['out']}" if r.get("out") else ""))
    elif sub in ("start", "stop"):
        _need(args, 1, f"{sub} <ref> PACKAGE")
        if sub == "start" and len(args) > 1:
            # An activity of its own choosing, as on this computer's device: am start, in the device's shell.
            comp = f"{args[0]}/{args[1]}"
            r = _req("POST", at + "/shell", layout, {"command": f"am start -W -n {shlex.quote(comp)}"}, timeout=120)
            out = r.get("output", "")
            rc = 1 if "Error" in out or r.get("exit") else 0
            ui.emit({"ref": ref, "component": comp, "rc": rc, "output": out})
            print(out, end="")
            return 0 if rc == 0 else ui.FAILED
        r = _req("POST", f"{at}/apps/{quote(args[0])}/{'launch' if sub == 'start' else 'stop'}", layout, timeout=120)
        ui.emit({"ref": ref, **r})
        if r.get("out"):
            print(r["out"])
    elif sub == "log":
        args, lines = _opt(args, "--lines", "200")
        if not str(lines).isdigit():
            ui.die("--lines: a number", code=ui.USAGE)
        cmd = f"logcat -d -t {int(lines)} -v threadtime"
        if args:
            cmd = f"logcat -d -t {int(lines)} -v threadtime --pid=$(pidof -s {args[0]} || echo 0)"
        r = _req("POST", at + "/shell", layout, {"command": cmd}, timeout=120)
        ui.emit({"log": r["output"]})
        print(r["output"], end="")
    elif sub == "adb":
        if args[:1] == ["--"]:
            args = args[1:]
        if args[:1] != ["shell"] or len(args) < 2:
            ui.die(f"on {node}: adb takes `shell COMMAND` (wjtest android adb {ref} -- shell getprop); other adb "
                   "commands run on that computer itself", code=ui.USAGE)
        r = _req("POST", at + "/shell", layout, {"command": " ".join(args[1:])}, timeout=660)
        sys.stdout.write(r["output"])
        ui.emit({"rc": r["exit"], "output": r["output"][-20000:]})
        return int(r["exit"])
    else:
        ui.die(f"wjtest android {sub}: not on another computer's device", code=ui.USAGE)
    return 0


def _steps(sub: str, args: list[str]) -> list[dict]:
    """The input route's steps (screencmds.parse's) for tap, swipe, text and key."""
    def ints(vals: list[str], what: str) -> list[int]:
        try:
            return [int(v) for v in vals]
        except ValueError:
            ui.die(f"{what}: numbers", code=ui.USAGE)
            return []
    if sub == "tap":
        _need(args, 2, "tap <ref> X Y")
        return [{"click": ints(args[:2], "X Y")}]
    if sub == "swipe":
        args, _ms = _opt(args, "--ms", "300")
        _need(args, 4, "swipe <ref> X Y X2 Y2")
        return [{"drag": ints(args[:4], "X Y X2 Y2")}]
    if sub == "text":
        _need(args, 1, "text <ref> TEXT")
        return [{"type": " ".join(args)}]
    _need(args, 1, "key <ref> KEY...")
    return [{"key": k} for k in args]


def wants_node(sub: str, args: list[str], layout: config.Layout) -> tuple[str, str, list[str]] | None:
    """(node, local ref or "", the rest of args) when sub is for another computer: --node NAME,
    or a ref with a node's name in front; None for this computer."""
    if sub in NODE_SUBS and "--node" in args:
        rest, node = _opt(args, "--node")
        return str(node), "", rest
    if sub in REF_SUBS and args:
        node, local = split(args[0], layout)
        # A VM of the node's (<node>/<machine>/<lease>) is reached as a VM is: not here.
        if node and (local == "host" or local.startswith("host/")):
            return node, local, args[1:]
    return None

