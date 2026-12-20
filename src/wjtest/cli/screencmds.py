"""Looking at and using a screen: wjtest shot, click, type, key (docs/agents.md).

    wjtest shot  <ref> [-o FILE]               a picture of a VM's or container's screen
    wjtest click <ref> X Y [--double] [--right | --middle]
    wjtest click <ref> X Y --drag X2 Y2 | --scroll up|down [--times N] | --move
    wjtest type  <ref> TEXT [--enter]
    wjtest key   <ref> KEY...                   e.g. return, ctrl+s, alt+f4, super

<ref> is a VM (<machine>/<name>) or container:<name>. X and Y are pixels of the picture `shot`
takes, from its top left. Each of click, type and key takes --shot FILE: a picture after it
(--wait seconds later, 1 by default).

wjtestd does it, over the screen's VNC (play): the same for a VM, a container and a node's VM.
"""

from __future__ import annotations

import argparse
import contextlib
import time
from pathlib import Path
from urllib.parse import quote

from .. import config, ui, util

MAX_TEXT, MAX_STEPS, MAX_WAIT = 4000, 50, 30.0
BUTTONS = {"left": 1, "middle": 2, "right": 3}
# RFB's keysyms by what they do on each system: on a Mac its own (rfbclient.KEYSYMS).
PC_KEYS = {"alt": 0xFFE9, "option": 0xFFE9, "meta": 0xFFE7, "super": 0xFFEB, "win": 0xFFEB, "windows": 0xFFEB,
           "cmd": 0xFFEB, "command": 0xFFEB, "menu": 0xFF67, "insert": 0xFF63, "print": 0xFF61, "capslock": 0xFFE5,
           "page_up": 0xFF55, "page_down": 0xFF56}


# ---- wjtestd's side --------------------------------------------------------------------------------

def _ints(v, n: int, what: str) -> list[int]:
    try:
        out = [int(x) for x in v]
    except (TypeError, ValueError):
        out = []
    if len(out) != n or any(not 0 <= x < 65536 for x in out):
        ui.die(f"{what}: {n} whole numbers, pixels from the top left")
    return out


def parse(do) -> list[dict]:
    """The steps asked for, checked."""
    if not isinstance(do, list) or not do or len(do) > MAX_STEPS:
        ui.die(f"do: a list of 1 to {MAX_STEPS} steps")
    out = []
    for s in do:
        s = s if isinstance(s, dict) else {}
        if "click" in s:
            if s.get("button", "left") not in BUTTONS:
                ui.die("button: left, middle or right")
            x, y = _ints(s["click"], 2, "click")
            out.append({"do": "click", "x": x, "y": y, "button": BUTTONS[s.get("button", "left")], "double": bool(s.get("double"))})
        elif "move" in s:
            x, y = _ints(s["move"], 2, "move")
            out.append({"do": "move", "x": x, "y": y})
        elif "drag" in s:
            x, y, x2, y2 = _ints(s["drag"], 4, "drag")
            out.append({"do": "drag", "x": x, "y": y, "x2": x2, "y2": y2})
        elif "scroll" in s:
            v = s["scroll"]
            if not isinstance(v, list) or len(v) != 4 or v[2] not in ("up", "down"):
                ui.die("scroll: [x, y, up or down, times]")
            x, y, n = _ints([v[0], v[1], v[3]], 3, "scroll")
            out.append({"do": "scroll", "x": x, "y": y, "down": v[2] == "down", "times": min(max(1, n), 100)})
        elif "type" in s:
            text = s["type"]
            if not isinstance(text, str) or not text or len(text) > MAX_TEXT:
                ui.die(f"type: text of 1 to {MAX_TEXT} characters")
            out.append({"do": "type", "text": text})
        elif "key" in s:
            out.append({"do": "key", "keys": _keys(str(s["key"]))})
        elif "wait" in s:
            try:
                out.append({"do": "wait", "s": min(max(0.0, float(s["wait"])), MAX_WAIT)})
            except (TypeError, ValueError):
                ui.die("wait: seconds")
        else:
            ui.die("a step is one of click, move, drag, scroll, type, key, wait")
    return out


def _keys(combo: str) -> list[str]:
    """ctrl+shift+s -> its keys, known ones only. A + itself: plus."""
    from ..screen.rfbclient import KEYSYMS
    keys = [k.strip() for k in combo.split("+")]
    for k in keys:
        if not (len(k) == 1 or k.lower() in KEYSYMS or k.lower() in PC_KEYS or k.lower() == "plus"):
            ui.die(f"no key {k!r} (letters, digits, {', '.join(sorted({*KEYSYMS, *PC_KEYS} - {'command', 'option', 'control'}))})")
    return keys


def _open(kind: str, where, password: str | None):
    from ..screen.rfbclient import RFB, RFBError
    try:
        return RFB.connect_unix(where, password=password, timeout=20) if kind == "unix" else \
            RFB.connect(where[0], where[1], password=password, timeout=20)
    except (OSError, RFBError) as e:
        ui.die(f"its screen didn't answer: {e}")


def picture(kind: str, where, password: str | None, view: dict | None = None) -> bytes:
    """A screen's picture as PNG; view (parse_view's): only part of it, or smaller."""
    from ..screen.rfbclient import RFBError
    with _open(kind, where, password) as v:
        try:
            img = v.screenshot(timeout=15)
        except (OSError, RFBError) as e:
            ui.die(f"its screen gave no picture: {e}")
    return shape(img, view)[0].png() if view else img.png()


# ---- part of a screen, smaller: what an agent looks at (its pixels cost it) -------------------------

def parse_view(region: str = "", scale: str = "", max_size: str = "") -> dict | None:
    """region "X,Y,W,H", scale (0 to 1), max_size (the longest side's most pixels) as a view, or
    None for the whole screen as it is."""
    out: dict = {}
    if region:
        r = _ints(str(region).replace(" ", "").split(","), 4, "region")
        if r[2] < 1 or r[3] < 1:
            ui.die("region: a width and a height of 1 or more")
        out["region"] = r
    for key, v, low, high in (("scale", scale, 0.05, 1.0), ("max_size", max_size, 64, 65535)):
        if v not in ("", None):
            try:
                n = float(v)
            except ValueError:
                ui.die(f"{key}: a number")
            if not low <= n <= high:
                ui.die(f"{key}: {low:g} to {high:g}")
            out[key] = n
    return out or None


def shape(img, view: dict | None):
    """(the picture, {region: [x, y, w, h] of the screen it shows, scale: its pixels per the
    screen's, screen: [width, height]})."""
    from ..agent.image import Rect
    full = {"region": [0, 0, img.width, img.height], "scale": 1.0, "screen": [img.width, img.height]}
    if not view:
        return img, full
    if r := view.get("region"):
        img = img.crop(Rect(*r))
        if not img.width or not img.height:
            ui.die(f"region {','.join(map(str, r))} is off the screen ({full['screen'][0]} by {full['screen'][1]})")
        full["region"] = [max(0, r[0]), max(0, r[1]), img.width, img.height]
    f = float(view.get("scale") or 1.0)
    if view.get("max_size"):
        f = min(f, view["max_size"] / max(img.width, img.height))
    if f < 1:
        img = img.scaled(f)
        full["scale"] = round(img.width / full["region"][2], 4)
    return img, full


def to_screen(x: float, y: float, info: dict | None) -> tuple[int, int]:
    """A point of a picture shape() made, as the screen's pixels."""
    if not info:
        return int(x), int(y)
    s = float(info.get("scale") or 1.0)
    rx, ry = (info.get("region") or [0, 0])[:2]
    return int(round(rx + x / s)), int(round(ry + y / s))


def play(kind: str, where, password: str | None, steps: list[dict], system: str) -> dict:
    """Does the steps on a screen. {"width", "height", "done"}."""
    from ..screen.rfbclient import KEYSYMS, RFBError
    import struct

    def sym(k: str) -> int:
        low = k.lower()
        if low == "plus":
            return ord("+")
        if system != "macos" and low in PC_KEYS:
            return PC_KEYS[low]
        if low in KEYSYMS:
            return KEYSYMS[low]
        if low in PC_KEYS:
            return PC_KEYS[low]
        return ord(k)
    with _open(kind, where, password) as v:
        for s in steps:
            for x, y in ((s.get("x"), s.get("y")), (s.get("x2"), s.get("y2"))):
                if x is not None and (x >= v.width or y >= v.height):
                    ui.die(f"{x}, {y} is off the screen ({v.width} by {v.height})")
        try:
            for s in steps:
                if s["do"] == "click":
                    v.click(s["x"], s["y"], s["button"])
                    if s["double"]:
                        mask = 1 << (s["button"] - 1)
                        for m in (mask, 0):
                            v.s.sendall(struct.pack(">BBHH", 5, m, s["x"], s["y"]))
                            time.sleep(0.05)
                elif s["do"] == "move":
                    v.move(s["x"], s["y"])
                elif s["do"] == "drag":
                    v.move(s["x"], s["y"])
                    time.sleep(0.15)
                    for i in range(21):
                        x = s["x"] + (s["x2"] - s["x"]) * i // 20
                        y = s["y"] + (s["y2"] - s["y"]) * i // 20
                        v.s.sendall(struct.pack(">BBHH", 5, 1, x, y))
                        time.sleep(0.03)
                    time.sleep(0.15)
                    v.move(s["x2"], s["y2"])
                elif s["do"] == "scroll":
                    v.move(s["x"], s["y"])
                    time.sleep(0.1)
                    for _ in range(s["times"]):
                        for m in (16 if s["down"] else 8, 0):
                            v.s.sendall(struct.pack(">BBHH", 5, m, s["x"], s["y"]))
                            time.sleep(0.02)
                elif s["do"] == "type":
                    v.type(s["text"])
                elif s["do"] == "key":
                    syms = [sym(k) for k in s["keys"]]
                    for k in syms:
                        v._key_event(k, True)
                        time.sleep(0.02)
                    time.sleep(0.05)
                    for k in reversed(syms):
                        v._key_event(k, False)
                        time.sleep(0.02)
                elif s["do"] == "wait":
                    time.sleep(s["s"])
            time.sleep(0.1)                  # taken before the connection closes
        except (OSError, RFBError) as e:
            ui.die(f"its screen stopped answering: {e}")
        return {"width": v.width, "height": v.height, "done": len(steps)}


def moved(a, b, cell: int = 16) -> float:
    """The share of the screen that differs (0 to 1), by cells of 16 pixels: a blinking cursor or
    a clock is a cell or a few. Another size: all of it."""
    if a is None or (a.width, a.height) != (b.width, b.height):
        return 1.0
    bpp = getattr(a, "bpp", 3)                  # bytes a pixel: 3 (RGB), 4 (a phone's RGBA)
    step, n, hit = cell * bpp, 0, 0
    row = a.width * bpp
    for y in range(0, a.height, cell):
        # One line of two in each cell: quick, and nothing that moves is one line high.
        lines = [(a.data[o:o + row], b.data[o:o + row]) for o in range(y * row, min(y + cell, a.height) * row, row * 2)]
        lines = [(p, q) for p, q in lines if p != q]
        n += (a.width + cell - 1) // cell
        if lines:
            hit += sum(1 for x in range(0, row, step) if any(p[x:x + step] != q[x:x + step] for p, q in lines))
    return hit / n if n else 0.0


STILL = 0.002                  # the share of the screen that may move on a screen that's still


def wait_for(kind: str, where, password: str | None, still: float, seconds: float) -> dict:
    """Watches a screen until nothing has moved for `still` seconds (0: until something does), or
    for `seconds`: {"ok"}."""
    from ..screen.rfbclient import RFBError
    end = time.time() + seconds
    with _open(kind, where, password) as v:
        try:
            last = v.screenshot(timeout=15)
            first, since = last, time.time()
            while time.time() < end:
                time.sleep(0.3)
                now = v.screenshot(timeout=15, quiet=0.2)
                if not still:
                    if moved(first, now) > STILL:
                        return {"ok": True}
                elif moved(last, now) > STILL:
                    last, since = now, time.time()
                elif time.time() - since >= still:
                    return {"ok": True}
            return {"ok": False}
        except (OSError, RFBError) as e:
            ui.die(f"its screen stopped answering: {e}")


# ---- the commands ----------------------------------------------------------------------------------

def where(ref: str, layout: config.Layout) -> str:
    """The request path of a ref's screen: container:<name>, an Android device (devicecmds.py),
    or a VM here or on a node."""
    from . import devicecmds
    device = devicecmds.at(ref, layout)
    if device:
        return device
    if ref.startswith("container:"):
        return f"/docker/containers/{quote(ref.removeprefix('container:'))}"
    from ..catalog import aliases, guests
    from ..sharing import nodes
    node, local = nodes.split(ref, layout)
    name, inst = guests.split_ref(local)
    if not node:
        name = aliases.resolve(name, "vm")
    return (f"/nodes/{node}" if node else "") + f"/instances/{quote(name)}/{quote(inst)}"


def take(c, at: str, ref: str, dest: str | None, view: dict | None = None) -> Path:
    """A picture into a file (view: part of the screen, or smaller). take.info: what it shows."""
    from urllib.parse import urlencode

    from ..client import DaemonError
    slug = "".join(x if x.isalnum() else "-" for x in ref.removeprefix("container:")).strip("-")
    f = Path(dest).expanduser().resolve() if dest else Path.cwd() / f"{slug}-{util.run_id()}.png"
    q = {k: (",".join(map(str, v)) if isinstance(v, list) else f"{v:g}") for k, v in (view or {}).items()}
    try:
        data = c.request("GET", at + "/screenshot" + (f"?{urlencode(q)}" if q else ""), timeout=120)
    except DaemonError as e:
        ui.die(e.args[0])
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_bytes(data)
    take.info = _view_header(c)
    return f


take.info = None


def _view_header(c) -> dict | None:
    """What wjtestd said the picture shows (X-Wjtest-View): {region, scale, screen}."""
    import json
    with contextlib.suppress(ValueError, TypeError):
        return json.loads((getattr(c, "last_headers", None) or {}).get("x-wjtest-view") or "null")
    return None


def add_view(p: argparse.ArgumentParser, coordinates: bool) -> None:
    """--region, --scale, --max-size: part of the screen, or smaller (coordinates: X and Y are
    that picture's pixels)."""
    what = "X and Y are pixels of a picture of " if coordinates else "the picture: "
    p.add_argument("--region", metavar="X,Y,W,H", help=f"{what}only this part of the screen")
    p.add_argument("--scale", metavar="F", help=f"{what}the screen made smaller by F (0.5: half)")
    p.add_argument("--max-size", metavar="N", help=f"{what}the screen made smaller, its longest side N pixels at most")


def view_args(a) -> dict | None:
    return parse_view(a.region or "", a.scale or "", a.max_size or "")


def screen_point(x: int, y: int, view: dict | None, screen: tuple[int, int] | None) -> tuple[int, int]:
    """A point of a picture with this view, as the screen's pixels. A max_size view needs the
    screen's size (scale isn't known without it)."""
    if not view:
        return x, y
    r = view.get("region") or [0, 0, *(screen or (0, 0))]
    f = float(view.get("scale") or 1.0)
    if view.get("max_size") and r[2] and r[3]:
        f = min(f, view["max_size"] / max(r[2], r[3]))
    return to_screen(x, y, {"region": r, "scale": min(f, 1.0)})


def size_of(c, at: str) -> tuple[int, int] | None:
    """A screen's size, from a small picture of it."""
    from ..client import DaemonError
    try:
        c.request("GET", at + "/screenshot?max_size=64", timeout=120)
    except DaemonError as e:
        ui.die(e.args[0])
    info = _view_header(c)
    return tuple(info["screen"]) if info and info.get("screen") else None


TYPE_GUEST = r'''
import json, shutil, subprocess
exe = shutil.which("xdotool")
if not exe:
    print(MARK + json.dumps({"error": "no xdotool in its desktop"}))
else:
    r = subprocess.run([exe, "type", "--delay", "12", "--file", "-"], input=ARGS["text"], capture_output=True, text=True)
    print(MARK + json.dumps({"error": r.stderr.strip()[-300:] if r.returncode else ""}))
'''


def type_in_session(ref: str, text: str, layout: config.Layout) -> int:
    """Text typed by the desktop session's own xdotool: its keyboard layout, any character."""
    from . import guestcmds, winlist
    mark = "wjtest-type:"
    if ref.startswith("container:"):
        r = winlist.in_container(ref.removeprefix("container:"), winlist.script("", TYPE_GUEST, mark, {"text": text}))
    else:
        vm = guestcmds.running_vm(ref, layout)
        if vm.g.windows or vm.g.macos:
            ui.die("--in-session types on a Linux desktop (X11); on Windows and macOS leave it out", code=ui.USAGE)
        r = winlist.in_vm_session(vm, ref, TYPE_GUEST, mark, {"text": text})
    got = winlist.answer(r.stdout, r.stderr, ref, mark, "type on {ref}")
    if got.get("error"):
        ui.die(f"could not type on {ref}: {got['error']}")
    ui.emit({"ref": ref, "typed": len(text), "by": "xdotool"})
    return 0


def compare(a_png: bytes, b_png: bytes, out: Path | None = None, cell: int = 16) -> dict:
    """How two pictures (PNG or PPM) differ: {same, changed (share of the picture), regions:
    [{x, y, width, height}], diff?: a copy of the second with what changed outlined}."""
    from ..agent.image import Image, changed_cells, marked, regions

    def load(b: bytes) -> Image:
        return Image.from_ppm(b) if b[:2] == b"P6" else Image.from_png(b)
    a, b = load(a_png), load(b_png)
    if (a.width, a.height) != (b.width, b.height):
        return {"same": False, "error": f"different sizes: {a.width}x{a.height} and {b.width}x{b.height}"}
    cells = changed_cells(a, b, cell)
    rects = regions(cells, cell, b.width, b.height)
    total = -(-a.width // cell) * -(-a.height // cell)
    r = {"same": not cells, "changed": round(len(cells) / total, 4) if total else 0.0,
         "regions": [{"x": x.x, "y": x.y, "width": x.w, "height": x.h} for x in rects[:30]]}
    if out and cells:
        out.write_bytes(marked(b, rects[:30]).png())
        r["diff"] = str(out)
    return r


def compare_command(argv: list[str]) -> int:
    p = util.Parser(prog="wjtest compare", description="How two pictures (wjtest shot's) differ, and where.")
    p.add_argument("a", help="a picture (PNG)")
    p.add_argument("b", help="another of the same size")
    p.add_argument("--out", metavar="FILE", help="write the second, with what changed outlined in red")
    a = p.parse_args(argv)
    try:
        r = compare(Path(a.a).read_bytes(), Path(a.b).read_bytes(), Path(a.out) if a.out else None)
    except OSError as e:
        ui.die(str(e), code=ui.USAGE)
    except ValueError as e:
        ui.die(f"not a picture wjtest reads: {e}")
    ui.emit(r)
    if r.get("error"):
        ui.die(r["error"])
    print("the same" if r["same"] else f"{r['changed']:.1%} changed, in {len(r['regions'])} place(s):")
    for x in r["regions"]:
        print(f"  {x['x']},{x['y']} {x['width']}x{x['height']}")
    if r.get("diff"):
        print(r["diff"])
    return 0


def window_region(ref: str, title: str, layout: config.Layout) -> list[int]:
    """The region of the window with this in its title."""
    from . import winlist
    ws = [w for w in winlist.windows(ref, layout)["windows"] if title.lower() in (w["title"] or "").lower() and "x" in w]
    if not ws:
        ui.die(f"no window with {title!r} in its title shows where it is (wjtest windows {ref})")
    w = next((w for w in ws if w.get("active")), ws[0])
    return [max(0, w["x"]), max(0, w["y"]), w["width"], w["height"]]


def size(f: Path) -> dict:
    with contextlib.suppress(OSError):
        b = f.read_bytes()[:24]
        if b[:4] == b"\x89PNG":
            return {"width": int.from_bytes(b[16:20], "big"), "height": int.from_bytes(b[20:24], "big")}
    return {}


def command(argv: list[str], layout: config.Layout) -> int:
    from ..client import Client, DaemonError
    cmd, rest = argv[0], argv[1:]
    p = util.Parser(prog=f"wjtest {cmd}", description={
        "shot": "A picture of a VM's or container's screen.", "click": "Click on a VM's or container's screen.",
        "type": "Type text into a VM or container.", "key": "Press a key, or a combination, in a VM or container."}[cmd])
    p.add_argument("ref", help="a VM (<machine>/<name>), or container:<name>")
    if cmd == "shot":
        p.add_argument("-o", "--output", help="the PNG to write (default: ./<name>-<time>.png)")
        p.add_argument("--window", metavar="TITLE", help="only the window with this in its title")
    add_view(p, cmd != "shot")
    if cmd != "shot":
        p.add_argument("--shot", metavar="FILE", help="take a picture after it")
        p.add_argument("--wait", type=float, default=1.0, metavar="S", help="seconds before that picture (default 1)")
    if cmd == "click":
        p.add_argument("x", type=int, nargs="?")
        p.add_argument("y", type=int, nargs="?", help="pixels from the top left, as in the picture `shot` takes")
        p.add_argument("--on", metavar="TEXT", help="instead of X Y: the element (or, with tesseract here, the text) "
                       "with this in its name (wjtest find)")
        p.add_argument("--role", help="--on: only an element of this role (push button, menu item, Edit ...)")
        p.add_argument("--screen-xy", action="store_true", help="X Y are the screen's pixels: --region, --scale and "
                       "--max-size are only for --shot's picture")
        p.add_argument("--double", action="store_true")
        p.add_argument("--right", action="store_true")
        p.add_argument("--middle", action="store_true")
        p.add_argument("--move", action="store_true", help="only move there")
        p.add_argument("--drag", nargs=2, type=int, metavar=("X2", "Y2"), help="drag from X Y to there")
        p.add_argument("--scroll", choices=["up", "down"])
        p.add_argument("--times", type=int, default=3, help="--scroll: how far (default 3)")
    elif cmd == "type":
        p.add_argument("text", help="what to type (as on a US keyboard; put -- before text that starts with a dash)")
        p.add_argument("--enter", action="store_true", help="press Return after it")
        p.add_argument("--in-session", action="store_true", help="typed by the desktop itself (xdotool), whatever its "
                       "keyboard layout and whatever the characters: a container, or a Linux VM on X11")
    elif cmd == "key":
        p.add_argument("keys", nargs="+", help="one after another: return, tab, ctrl+s, alt+f4, super ...")
    a = p.parse_args(rest)
    if cmd == "click" and (a.on is None) == (a.x is None or a.y is None):
        ui.die("click: X Y, or --on TEXT", code=ui.USAGE)
    if cmd == "type" and a.in_session:
        return type_in_session(a.ref, a.text + ("\n" if a.enter else ""), layout)
    c = Client(layout).ensure()
    at = where(a.ref, layout)
    view = view_args(a)
    found = None
    if cmd == "click" and a.on is not None:
        from . import elements
        d = elements.find(a.ref, a.on, layout, a.role or "")
        if not d["found"]:
            ui.die(f"no {a.on!r} on its screen" + (f" ({d['note']})" if d.get("note") else ""))
        found = d["found"][0]
        a.x, a.y, a.screen_xy = found["cx"], found["cy"], True
    if cmd == "shot":
        if a.window:
            view = dict(view or {}, region=window_region(a.ref, a.window, layout))
        f = take(c, at, a.ref, a.output, view)
        ui.emit({"ref": a.ref, "file": str(f), **size(f), **({"view": take.info} if view and take.info else {})})
        print(f)
        return 0
    screen = None
    if view and (view.get("max_size") or not view.get("region")) and not (cmd == "click" and (a.screen_xy or a.on)):
        # Its scale is the screen's size's: asked for once.
        screen = size_of(c, at)
    if cmd == "click":
        pts = None if a.screen_xy else view
        x, y = screen_point(a.x, a.y, pts, screen)
        drag = list(screen_point(*a.drag, pts, screen)) if a.drag else None
        step = {"drag": [x, y, *drag]} if drag else {"scroll": [x, y, a.scroll, a.times]} if a.scroll else \
            {"move": [x, y]} if a.move else \
            {"click": [x, y], "button": "right" if a.right else "middle" if a.middle else "left", "double": a.double}
        do = [step]
    elif cmd == "type":
        do = [{"type": a.text}] + ([{"key": "return"}] if a.enter else [])
    else:
        do = [{"key": k} for k in a.keys]
    try:
        r = c.request("POST", at + "/input", {"do": do}, timeout=180)
    except DaemonError as e:
        ui.die(e.args[0])
    out = {"ref": a.ref, "width": r["width"], "height": r["height"]}
    if cmd == "click":
        out["at"] = step.get("click") or step.get("move") or step.get("drag", step.get("scroll", [None, None]))[:2]
        if found:
            out["clicked"] = {k: found[k] for k in ("role", "name", "text", "by") if found.get(k)}
    if a.shot:
        time.sleep(min(max(0.0, a.wait), 60))
        f = take(c, at, a.ref, a.shot, view)
        out["file"] = str(f)
        if view and take.info:
            out["view"] = take.info
        print(out["file"])
    ui.emit(out)
    return 0
