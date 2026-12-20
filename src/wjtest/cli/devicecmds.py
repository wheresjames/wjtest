"""wjtest's own commands on an Android device running on a computer (mobile/android.py): shot,
click, type, key and wait go through screencmds as a VM's screen does, to the device's routes
(daemon/api/devices.py); elements, find, windows, ssh, lease and release are here.

A device's ref is what `wjtest android lease android-35@host` and `wjtest lease android-35@host`
print: host/<serial> (or android-35@host/<serial>), with a node's name in front for one on
another computer (lin1/host/emulator-5600).
"""

from __future__ import annotations

import contextlib
import re
from urllib.parse import quote

from .. import config, ui

LEASE_RE = re.compile(r"^(?:([\w.-]+)/)?(android-\d+(?::[a-z0-9][a-z0-9-]*)?)@host$")


def at(ref: str | None, layout: config.Layout) -> str | None:
    """The request path of a device's ref (/host-devices/<serial>, a node's in front), None for
    a ref that isn't a device's."""
    from ..mobile import android
    from ..sharing import nodes
    if not ref or "host/" not in ref:
        return None
    node, local = nodes.split(ref, layout)
    serial = android.device_serial(local)
    if not serial:
        return None
    return (f"/nodes/{quote(node)}" if node else "") + f"/host-devices/{quote(serial)}"


def _client(layout: config.Layout):
    from ..client import Client
    return Client(layout).ensure()


def _request(method: str, path: str, layout: config.Layout, body: dict | None = None, timeout: float = 120):
    from ..client import DaemonError
    try:
        return _client(layout).request(method, path, body, timeout=timeout)
    except DaemonError as e:
        ui.die(e.args[0])


def elements(ref: str, layout: config.Layout, everything: bool = False) -> dict:
    """What's on its screen as `wjtest elements` gives a VM's: {"desktop": android, "elements":
    [{role (the view's class), name (its text, else its description, else its id), id, app
    (its package), states, x, y, width, height, cx, cy}], "note"}. Places are the device's
    pixels, as in the picture `wjtest shot` takes."""
    d = _request("GET", at(ref, layout) + "/elements" + ("?all=1" if everything else ""), layout, timeout=120)
    out = []
    for e in d["elements"]:
        x, y, w, h = e["rect"]
        out.append({"role": e["class"], "name": e["name"] or e["id"], "id": e["id"], "app": e["package"], "window": "",
                    "depth": 0, "states": e["states"], "x": x, "y": y, "width": w, "height": h,
                    "cx": e["center"][0], "cy": e["center"][1]})
    return {"desktop": "android", "elements": out, "note": "", "truncated": False}


def windows(ref: str, layout: config.Layout) -> dict:
    """Its activities, as `wjtest windows` lists a desktop's windows (the one in front: active)."""
    acts = _request("GET", at(ref, layout) + "/windows", layout, timeout=60)
    return {"desktop": "android", "windows": [{**a, "minimized": False} for a in acts]}


def ssh(ref: str, args: list[str], layout: config.Layout) -> int:
    """A command on the device (adb shell, its holder's): its output, and its exit status as
    this command's. No command: an interactive shell is the device page's Terminal, or
    `wjtest android adb <ref> -- shell` on its own computer."""
    if args and args[0] == "--":
        args = args[1:]
    if not args:
        ui.die(f"wjtest ssh {ref} -- COMMAND: one command on the device (an interactive shell: the device's "
               "Terminal tab on Running)", code=ui.USAGE)
    r = _request("POST", at(ref, layout) + "/shell", layout, {"command": " ".join(args)}, timeout=660)
    ui.emit({"ref": ref, "exit": r["exit"], "output": r["output"]})
    if not ui.JSON:
        print(r["output"], end="" if r["output"].endswith("\n") or not r["output"] else "\n")
    return r["exit"]


def lease(machine: str, layout: config.Layout) -> int | None:
    """wjtest lease android-35@host (or <node>/android-35@host): a new device on that computer,
    held by the caller; prints its ref. None when machine isn't such a spec."""
    m = LEASE_RE.match(machine)
    if not m:
        return None
    node, device = m.group(1), m.group(2)
    if node:
        from ..sharing import nodes
        if not nodes.split(f"{node}/x", layout)[0]:
            return None
    body: dict = {"device": device}
    if node:
        from ..mobile import android, profiles
        with contextlib.suppress(ValueError, ui.Fatal):
            if sent := profiles.carried((android.SPEC_RE.match(device) or [None, None, ""])[2] or ""):
                body["presets"] = sent                     # the lab's preset it names, as defined here
    r = _request("POST", (f"/nodes/{quote(node)}" if node else "") + "/host-devices", layout, body, timeout=600)
    ref = (f"{node}/" if node else "") + f"host/{r['serial']}"
    ui.emit({"ref": ref, "device": r.get("device"), "boot_s": r.get("boot_s"), "holder": r.get("holder")})
    print(ref)
    return 0


def release(ref: str, layout: config.Layout) -> int | None:
    """wjtest release <device ref>: the device stopped (its holder's). None for another ref."""
    path = at(ref, layout)
    if not path:
        return None
    _request("DELETE", path, layout, timeout=180)
    ui.emit({"released": ref, "ref": ref})
    print(f"released {ref}")
    return 0
