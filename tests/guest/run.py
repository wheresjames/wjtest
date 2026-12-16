#!/usr/bin/env python3
"""wjtest's own checks of its guest side: the agent (image.py, drivers/) on windows of its
own, a music player when one is given, and the progress endpoint, inside a running guest.

`wjtest check` runs this like any project's checks (wjtest.toml [checks] in wjtest's
repository): next to wjtest's agent in the check bundle, in the guest's desktop session,
with --driver, --target and --out. Writes results.json (wjtest's results format, through the
agent's report.py) and screenshots into --out; wjtest makes the report from them. Stdlib only
(python3 >= 3.8), like the agent.

    wjtest test windows11            # a fresh lease, wjtest's layer, these checks
"""

from __future__ import annotations

import argparse
import json
import os
import re
import socket
import subprocess
import sys
import time
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from image import Image, Rect, changed_fraction, diff  # noqa: E402
from report import Check as Result, Results  # noqa: E402  (wjtest's results format)

try:
    from progress import URL as PROGRESS_URL  # noqa: E402
    from progress import report as progress  # noqa: E402
except ImportError:  # a bundle without wjtest's progress module
    PROGRESS_URL = ""

    def progress(progress=None, status=""):
        return False

CHECKS = {
    "G1": "Images: PNG, crop, diff",
    "G2": "Windows open",
    "G3": "Screenshots",
    "G4": "Focus",
    "G5": "Move and resize",
    "G6": "Drag by the title bar",
    "G7": "Fullscreen",
    "G8": "Progress to wjtest's UI",
    "G9": "A music player (--player)",
    "G10": "Maximize and restore",
    "G11": "A click focuses a window",
    "G12": "Right and middle clicks",
}
ORDER = list(CHECKS)


class Context:
    def __init__(self, args: argparse.Namespace, driver):
        self.args = args
        self.d = driver
        self.out = args.out
        self.windows = [w.strip() for w in args.windows.split(",") if w.strip()]
        os.makedirs(os.path.join(self.out, "shots"), exist_ok=True)

    def shot(self, r: Result, name: str, img: Image, label: str) -> None:
        rel = f"shots/{name}.png"
        img.save_png(os.path.join(self.out, rel))
        r.evidence.append((label, rel))

    def wid(self, title: str) -> int:
        return self.d.find_window(title)

    def first_window(self, r: Result) -> int:
        """The window the moving checks use: the last of --windows (on Windows the WinForms
        one, which nothing else in the session types into)."""
        for title in reversed(self.windows):
            wid = self.wid(title)
            if wid:
                return wid
        r.skip("none of the windows is open")
        return 0

    def screen(self) -> Rect:
        img = self.d.screenshot()
        return Rect(0, 0, img.width, img.height)


def has_geometry(ctx: Context) -> bool:
    """Whether the window system tells where windows are and lets them be moved (not labwc)."""
    return getattr(ctx.d, "geometry", True)


def near(a: int, b: int, tol: int = 3) -> bool:
    return abs(a - b) <= tol


def wait_for(cond, seconds: float = 3.0, step: float = 0.1) -> bool:
    deadline = time.monotonic() + seconds
    while True:
        if cond():
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(step)


# ---- the checks ------------------------------------------------------------------------------

def g1_images(ctx: Context, r: Result) -> None:
    w, h = 64, 48
    data = bytearray(w * h * 3)
    for y in range(h):
        for x in range(w):
            i = (y * w + x) * 3
            data[i:i + 3] = bytes((x * 4 % 256, y * 5 % 256, (x ^ y) % 256))
    img = Image(w, h, bytes(data))
    back = Image.from_png(img.png())
    r.expect((back.width, back.height) == (w, h) and back.data == img.data, "PNG round trip keeps every pixel")
    part = img.crop(Rect(10, 5, 20, 10))
    r.expect((part.width, part.height) == (20, 10), f"crop is 20x10 ({part.width}x{part.height})")
    r.expect(part.data[:3] == img.data[(5 * w + 10) * 3:(5 * w + 10) * 3 + 3], "crop starts at the right pixel")
    edge = img.crop(Rect(w - 5, h - 5, 20, 20))
    r.expect((edge.width, edge.height) == (5, 5), f"crop past the edge is clipped (5x5: {edge.width}x{edge.height})")
    r.expect(diff(img, img) == 0 and changed_fraction(img, img) == 0, "an image doesn't differ from itself")
    inv = Image(w, h, bytes(255 - v for v in img.data))
    r.expect(diff(img, inv) > 50 and changed_fraction(img, inv) > 0.5, "its inverse differs")


def g2_windows(ctx: Context, r: Result) -> None:
    if not ctx.windows:
        r.skip("no --windows given")
        return
    screen = ctx.screen()
    for title in ctx.windows:
        if not r.expect(wait_for(lambda t=title: ctx.wid(t), ctx.args.wait), f"{title!r} is open"):
            continue
        wid = ctx.wid(title)
        got = ctx.d.title(wid)
        # An elevated session's console reads "Administrator:  <title>" (Windows 11 IoT Enterprise).
        same = got == title or re.sub(r"^Administrator:\s+", "", got) == title or got == os.path.splitext(title)[0]
        r.expect(same, f"{title!r}: title() reads it back" + (f" ({got!r})" if got != title else ""))
        app = ctx.d.app(wid)
        r.expect(bool(app), f"{title!r}: app() names its program ({app or 'nothing'})")
        if not has_geometry(ctx):
            continue
        f, c = ctx.d.frame_rect(wid), ctx.d.client_rect(wid)
        r.expect(f.area > 0 and f.intersect(screen).area > 0, f"{title!r}: frame {f} is on the screen")
        r.expect(c.area > 0 and c.intersect(f).area == c.area, f"{title!r}: client area {c} is inside the frame")
        tb = ctx.d.title_bar(wid)
        r.expect(tb.h > 0 and near(tb.y, f.y), f"{title!r}: a title bar at the frame's top ({tb})")
    if not has_geometry(ctx):
        r.note("where they are and how big: not told by this window system (labwc)")


def g3_screenshots(ctx: Context, r: Result) -> None:
    img = ctx.d.screenshot()
    ctx.shot(r, "G3-screen", img, "the screen")
    r.expect(img.width >= 640 and img.height >= 480, f"the screen is {img.width}x{img.height}")
    r.expect(len(img.data) == img.width * img.height * 3, "3 bytes a pixel")
    sd = img.stddev()
    r.expect(sd > 5, f"it shows something (stddev {sd:.1f})")
    wid = ctx.first_window(r)
    if not wid:
        return
    ctx.d.activate(wid)
    ctx.d.park_pointer()
    time.sleep(0.5)
    # The window's frame; without geometry (labwc), the middle of the screen.
    f = ctx.d.frame_rect(wid).intersect(Rect(0, 0, img.width, img.height)) if has_geometry(ctx) \
        else Rect(img.width // 4, img.height // 4, img.width // 2, img.height // 2)
    full = ctx.d.screenshot()
    region = ctx.d.screenshot(f)
    r.expect((region.width, region.height) == (f.w, f.h), f"a region screenshot is the region's size ({f})")
    ch = changed_fraction(full.crop(f), region)
    r.expect(ch < 0.05, f"it matches that part of the whole screen ({ch:.1%} of pixels differ)")
    ctx.shot(r, "G3-window", region, "a window, as a region screenshot" if has_geometry(ctx) else "a region screenshot")


def g4_focus(ctx: Context, r: Result) -> None:
    wids = [(t, ctx.wid(t)) for t in ctx.windows]
    wids = [(t, w) for t, w in wids if w]
    if len(wids) < 2:
        r.skip("fewer than two of the windows are open")
        return
    for title, wid in wids + wids[:1]:
        ctx.d.activate(wid)
        r.expect(wait_for(lambda w=wid: ctx.d.active_window() == w, 3), f"activating {title!r} focuses it")


def g5_move_resize(ctx: Context, r: Result) -> None:
    wid = ctx.first_window(r)
    if not wid:
        return
    f0 = ctx.d.frame_rect(wid)
    try:
        x, y = f0.x + 40, f0.y + 30
        ctx.d.move(wid, x, y)
        ok = wait_for(lambda: near(ctx.d.frame_rect(wid).x, x) and near(ctx.d.frame_rect(wid).y, y))
        r.expect(ok, f"moved from {f0.x},{f0.y} to {x},{y} (at {ctx.d.frame_rect(wid)})")
        w, h = max(200, f0.w - 60), max(150, f0.h - 40)
        ctx.d.resize(wid, w, h)
        # A window that resizes in steps (a terminal's character cell, X11's size hints) lands
        # within a step of what was asked.
        sx, sy = getattr(ctx.d, "size_step", lambda _w: (1, 1))(wid)
        ok = wait_for(lambda: near(ctx.d.frame_rect(wid).w, w, max(4, sx)) and near(ctx.d.frame_rect(wid).h, h, max(4, sy)))
        r.expect(ok, f"resized to {w}x{h} (is {ctx.d.frame_rect(wid)})")
    finally:
        ctx.d.resize(wid, f0.w, f0.h)
        ctx.d.move(wid, f0.x, f0.y)
    r.expect(wait_for(lambda: ctx.d.frame_rect(wid) == f0 or (near(ctx.d.frame_rect(wid).x, f0.x)
                                                               and near(ctx.d.frame_rect(wid).w, f0.w, 4))),
             f"put back at {f0}")


def g6_drag(ctx: Context, r: Result) -> None:
    """Real input: the pointer presses on the title bar and drags the window."""
    wid = ctx.first_window(r)
    if not wid:
        return
    ctx.d.activate(wid)
    f0 = ctx.d.frame_rect(wid)
    tb = ctx.d.title_bar(wid)
    if tb.h <= 0:
        r.skip("the window has no title bar")
        return
    # Left of the middle: away from the caption buttons on the right.
    px, py = tb.x + tb.w // 3, tb.y + tb.h // 2
    try:
        ctx.d.drag(px, py, 60, 40)
        ok = wait_for(lambda: near(ctx.d.frame_rect(wid).x, f0.x + 60, 6) and near(ctx.d.frame_rect(wid).y, f0.y + 40, 6))
        r.expect(ok, f"dragging the title bar by 60,40 moved it (from {f0.x},{f0.y} to "
                     f"{ctx.d.frame_rect(wid).x},{ctx.d.frame_rect(wid).y})")
    finally:
        ctx.d.move(wid, f0.x, f0.y)
        ctx.d.park_pointer()


def g7_fullscreen(ctx: Context, r: Result) -> None:
    wid = ctx.first_window(r)
    if not wid:
        return
    if not has_geometry(ctx):
        g7_fullscreen_by_state(ctx, r, wid)
        return
    screen = ctx.screen()
    f0 = ctx.d.frame_rect(wid)
    try:
        ctx.d.set_fullscreen(wid, True)
        ok = wait_for(lambda: ctx.d.frame_rect(wid).intersect(screen).area >= 0.95 * screen.area, 5)
        r.expect(ok, f"fullscreen covers the screen ({ctx.d.frame_rect(wid)} of {screen})")
        r.expect("FULLSCREEN" in ctx.d.states(wid) or ok, "and says so")
    finally:
        ctx.d.set_fullscreen(wid, False)
    # A window that resizes in steps (a terminal) may come back a step off.
    sx, sy = getattr(ctx.d, "size_step", lambda _w: (1, 1))(wid)
    r.expect(wait_for(lambda: near(ctx.d.frame_rect(wid).w, f0.w, max(6, sx)) and near(ctx.d.frame_rect(wid).h, f0.h, max(6, sy)), 5),
             f"back to {f0} ({ctx.d.frame_rect(wid)})")


def g7_fullscreen_by_state(ctx: Context, r: Result, wid: int) -> None:
    """Fullscreen where the window system doesn't tell a window's size (labwc): its state, and
    the screen it covers changing, then both back."""
    ctx.d.activate(wid)
    ctx.d.park_pointer()
    time.sleep(0.5)
    before = ctx.d.screenshot()
    try:
        ctx.d.set_fullscreen(wid, True)
        r.expect(wait_for(lambda: "FULLSCREEN" in ctx.d.states(wid), 5), f"it says it's fullscreen ({sorted(ctx.d.states(wid))})")
        time.sleep(0.5)
        full = ctx.d.screenshot()
        ch = changed_fraction(before, full)
        r.expect(ch > 0.2, f"and the screen changed ({ch:.0%} of pixels)")
        ctx.shot(r, "G7-fullscreen", full, "fullscreen")
    finally:
        ctx.d.set_fullscreen(wid, False)
    r.expect(wait_for(lambda: "FULLSCREEN" not in ctx.d.states(wid), 5), "and back")
    time.sleep(0.5)
    ch = changed_fraction(before, ctx.d.screenshot())
    r.expect(ch < 0.05, f"the screen as it was ({ch:.1%} of pixels differ)")


def g8_progress(ctx: Context, r: Result) -> None:
    """Through http://10.0.2.100/ to wjtestd and back: what this sends is what it reads."""
    if not PROGRESS_URL:
        r.skip("no progress endpoint here (WJTEST_PROGRESS_URL is empty: a container, or a macOS guest)")
        return
    token = f"G8 probe {os.getpid()}-{int(time.time())}"
    sent = progress(88, token)
    if not r.expect(sent, f"posted to {PROGRESS_URL}"):
        return
    try:
        with urllib.request.urlopen(PROGRESS_URL, timeout=5) as resp:
            shown = json.loads(resp.read().decode() or "null") or {}
    except (OSError, ValueError) as e:
        r.expect(False, f"read it back ({e})")
        return
    r.expect(shown.get("status") == token, f"wjtestd shows the status sent ({shown.get('status')!r})")
    r.expect(shown.get("progress") == 88, f"and the percentage ({shown.get('progress')!r})")
    r.expect(shown.get("by") == "the guest", f"as the guest's ({shown.get('by')!r})")


def g9_player(ctx: Context, r: Result) -> None:
    spec = ctx.args.player
    if not spec:
        r.skip("no --player given")
        return
    if not spec.startswith("tcp:"):
        r.skip(f"only tcp:PORT players are checked here ({spec})")
        return
    port = int(spec[4:])

    def ask(cmd: str) -> str:
        with socket.create_connection(("127.0.0.1", port), timeout=5) as s:
            s.sendall((cmd + "\n").encode())
            s.shutdown(socket.SHUT_WR)
            out = b""
            while True:
                chunk = s.recv(4096)
                if not chunk:
                    return out.decode(errors="replace").strip()
                out += chunk
    try:
        state = ask("state")
    except OSError as e:
        r.expect(False, f"the player answers on 127.0.0.1:{port} ({e})")
        return
    r.expect(True, f"the player answers on 127.0.0.1:{port} (state: {state})")
    r.expect(ask("pause") == "ok" and wait_for(lambda: ask("state") != "Playing", 3), "it pauses")
    r.expect(ask("play") == "ok" and wait_for(lambda: ask("state") == "Playing", 5), "and plays again")


def g10_maximize(ctx: Context, r: Result) -> None:
    """set_maximized: the window fills the screen less its panels (or says it's maximized, where
    the window system tells no geometry), then goes back."""
    wid = ctx.first_window(r)
    if not wid:
        return
    maxed = lambda: {"MAXIMIZED_VERT", "MAXIMIZED_HORZ"} <= ctx.d.states(wid)  # noqa: E731
    if not has_geometry(ctx):
        try:
            ctx.d.set_maximized(wid, True)
            r.expect(wait_for(maxed, 5), f"it says it's maximized ({sorted(ctx.d.states(wid))})")
        finally:
            ctx.d.set_maximized(wid, False)
        r.expect(wait_for(lambda: not maxed(), 5), "and back")
        return
    screen = ctx.screen()
    f0 = ctx.d.frame_rect(wid)
    try:
        ctx.d.set_maximized(wid, True)
        # Less than the screen by its panels, a taskbar, a menu bar and a Dock: most of it.
        big = lambda: ctx.d.frame_rect(wid).w >= 0.7 * screen.w and ctx.d.frame_rect(wid).h >= 0.6 * screen.h  # noqa: E731
        r.expect(wait_for(big, 5), f"maximized, it fills most of the screen ({ctx.d.frame_rect(wid)} of {screen})")
        r.expect(wait_for(maxed, 3), f"and says so ({sorted(ctx.d.states(wid))})")
    finally:
        ctx.d.set_maximized(wid, False)
    sx, sy = getattr(ctx.d, "size_step", lambda _w: (1, 1))(wid)
    r.expect(wait_for(lambda: near(ctx.d.frame_rect(wid).w, f0.w, max(6, sx)) and near(ctx.d.frame_rect(wid).h, f0.h, max(6, sy)), 5),
             f"restored, back to {f0} ({ctx.d.frame_rect(wid)})")
    r.expect(not maxed(), f"and no longer says it's maximized ({sorted(ctx.d.states(wid))})")


def g11_click(ctx: Context, r: Result) -> None:
    """Real input: a click in a window that hasn't the focus gives it the focus."""
    if not has_geometry(ctx):
        r.skip("the window system tells no window's place: nowhere to aim a click")
        return
    wids = [w for w in (ctx.wid(t) for t in ctx.windows) if w]
    if len(wids) < 2:
        r.skip("fewer than two of the windows are open")
        return
    target, other = wids[-1], wids[0]
    ctx.d.activate(other)
    if not wait_for(lambda: ctx.d.active_window() == other, 3):
        r.skip("the other window didn't take the focus first (G4 says more)")
        return
    # Somewhere in it that the other window (now on top) doesn't cover: its middle, else the
    # middle of a quarter of it, else a corner.
    c, cover = ctx.d.client_rect(target), ctx.d.frame_rect(other)
    spots = [(c.x + c.w * fx // 4, c.y + c.h * fy // 4) for fx, fy in ((2, 2), (1, 1), (3, 1), (1, 3), (3, 3))]
    spots += [(c.x + 8, c.y + 8), (c.x + c.w - 8, c.y + 8), (c.x + 8, c.y + c.h - 8), (c.x + c.w - 8, c.y + c.h - 8)]
    def uncovered():
        cover = ctx.d.frame_rect(other)
        return [(x, y) for x, y in spots if not (cover.x <= x < cover.x + cover.w and cover.y <= y < cover.y + cover.h)]
    moved = None
    if not uncovered():
        # Opened where the other is (XFCE centres both): that one aside for the click, then back.
        moved = cover
        ctx.d.move(other, c.x + c.w + 20 if c.x < cover.w + 20 else c.x - cover.w - 20, cover.y)
        if not wait_for(lambda: bool(uncovered()), 3):
            ctx.d.move(other, moved.x, moved.y)
            r.skip(f"the other window covers all of it ({cover} over {c}) and won't move aside")
            return
        ctx.d.activate(other)
        wait_for(lambda: ctx.d.active_window() == other, 3)
    x, y = uncovered()[0]
    try:
        ctx.d.click(x, y)
        r.expect(wait_for(lambda: ctx.d.active_window() == target, 3),
                 f"clicking {ctx.d.title(target)!r} at {x},{y} focused it (focused: {ctx.d.title(ctx.d.active_window())!r})")
    finally:
        ctx.d.park_pointer()
        if moved:
            ctx.d.move(other, moved.x, moved.y)


def g12_buttons(ctx: Context, r: Result) -> None:
    """Real input with the other buttons: a right and a middle click reach a toolkit window
    (testwindows notes each button pressed in it)."""
    if sys.platform == "darwin":
        r.skip("no test window of wjtest's notes its clicks on macOS")
        return
    if not has_geometry(ctx):
        r.skip("the window system tells no window's place: nowhere to aim a click")
        return
    import testwindows
    kind = "winforms" if os.name == "nt" else "gtk3"
    wins = testwindows.open(ctx.d, [{"kind": kind, "title": "wjtest buttons", "rect": (240, 200, 640, 360)}])
    try:
        w = wins[0]
        if not w.wid:
            r.skip(f"the {kind} test window didn't open ({w.error})")
            return
        ctx.d.activate(w.wid)
        wait_for(lambda: ctx.d.active_window() == w.wid, 3)
        # Low on its right: the window itself, below the label, field and button at its top.
        c = ctx.d.client_rect(w.wid)
        x, y = c.x + c.w * 3 // 4, c.y + c.h * 3 // 4
        for button in ("right", "middle"):
            ctx.d.click(x, y, button)
            r.expect(wait_for(lambda b=button: b in testwindows.clicks(w), 3),
                     f"a {button} click at {x},{y} reached the {kind} window (it noted {testwindows.clicks(w)})")
    finally:
        ctx.d.park_pointer()
        testwindows.close(wins)


FUNCS = {"G1": g1_images, "G2": g2_windows, "G3": g3_screenshots, "G4": g4_focus, "G5": g5_move_resize,
         "G6": g6_drag, "G7": g7_fullscreen, "G8": g8_progress, "G9": g9_player, "G10": g10_maximize,
         "G11": g11_click, "G12": g12_buttons}


# ---- running and reporting -------------------------------------------------------------------

# Windows of the checks' own: two plain ones every desktop has (a clean machine opens none),
# opened before the checks and closed after them. The moving checks use the last.
OWN_WINDOWS = {"nt": ["wjtest cmd", "wjtest checks.txt - Notepad"], "posix": ["wjtest xterm 1", "wjtest xterm 2"],
               "darwin": ["wjtest checks 1.txt", "wjtest checks 2.txt"]}   # TextEdit documents


def own_kind() -> str:
    return "nt" if os.name == "nt" else "darwin" if sys.platform == "darwin" else "posix"


def open_windows(out: str, driver=None) -> list[subprocess.Popen]:
    procs = []
    if os.name == "nt":
        note = os.path.join(os.path.abspath(out), "wjtest checks.txt")
        with open(note, "w") as f:
            f.write("wjtest guest checks\n")
        procs.append(subprocess.Popen(["cmd.exe", "/k", "title wjtest cmd&& echo wjtest guest checks"],
                                      creationflags=subprocess.CREATE_NEW_CONSOLE))
        procs.append(subprocess.Popen(["notepad.exe", note]))
    elif sys.platform == "darwin":
        files = []
        for title in OWN_WINDOWS["darwin"]:
            files.append(os.path.join(os.path.abspath(out), title))
            with open(files[-1], "w") as f:
                f.write("wjtest guest checks\n")
        subprocess.run(["open", "-a", "TextEdit", *files], check=False)
        if driver is not None:
            for title in OWN_WINDOWS["darwin"]:
                wait_for(lambda t=title: driver.find_window(t), 10)
    else:
        for title in OWN_WINDOWS["posix"]:
            procs.append(subprocess.Popen(["xterm", "-T", title, "-geometry", "90x20", "-e", "sleep", "infinity"],
                                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
            # One at a time: labwc (0.20, through Xwayland) shows only one of two X11 windows
            # mapped at the same moment; each is on the screen before the next starts.
            if driver is not None:
                wait_for(lambda t=title: driver.find_window(t), 10)
    return procs


def close_windows(procs: list[subprocess.Popen]) -> None:
    for pr in procs:
        pr.terminate()
    if os.name == "nt":   # cmd's console and Notepad outlive their launchers
        subprocess.run(["taskkill", "/F", "/FI", "WINDOWTITLE eq wjtest*"], capture_output=True)
    elif sys.platform == "darwin":
        subprocess.run(["osascript", "-e", 'tell application "TextEdit" to quit saving no'], capture_output=True)
        # Gone before the next run opens its documents: an `open` that reaches a TextEdit still
        # quitting opens none (--repeat's runs, one after another).
        wait_for(lambda: subprocess.run(["pgrep", "-x", "TextEdit"], capture_output=True).returncode != 0, 10)


def run(ctx: Context, selected: list[str], results: Results) -> None:
    for cid in selected:
        with results.check(cid, CHECKS[cid]) as r:
            FUNCS[cid](ctx, r)
        print(f"  {cid:4} {CHECKS[cid]:32} {r.result}", flush=True)


def load_driver(name: str):
    if name == "win32":
        from drivers.win32 import Win32Driver
        return Win32Driver()
    if name == "kwin":
        from drivers.kwin import KWinDriver
        return KWinDriver()
    if name == "macos":
        from drivers.macos import MacDriver
        return MacDriver()
    if name == "gnome":
        from drivers.gnome import GnomeDriver
        return GnomeDriver()
    if name == "labwc":
        from drivers.labwc import LabwcDriver
        return LabwcDriver()
    from drivers.x11 import X11Driver
    return X11Driver()


def main(argv=None, driver=None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--driver", default=os.environ.get("WJTEST_DRIVER", "x11"), choices=["x11", "kwin", "gnome", "labwc", "win32", "macos"])
    p.add_argument("--target", default="local")
    p.add_argument("--out", default="out")
    p.add_argument("--only", default="", help="comma-separated check ids (G1,G3)")
    p.add_argument("--windows", default="",
                   help="windows already open in the session to use, by title (comma-separated); "
                        "by default the checks open two of their own")
    p.add_argument("--player", default="", help="the session's music player: tcp:PORT (Windows)")
    p.add_argument("--wait", type=float, default=90, help="seconds to wait for the windows")
    args = p.parse_args(argv)
    selected = [c.strip().upper() for c in args.only.split(",") if c.strip()] or ORDER
    unknown = [c for c in selected if c not in CHECKS]
    if unknown:
        p.error(f"unknown checks: {', '.join(unknown)} (known: {', '.join(ORDER)})")
    driver = driver or load_driver(args.driver)
    own = []
    if not args.windows:
        args.windows = ",".join(OWN_WINDOWS[own_kind()])
        os.makedirs(args.out, exist_ok=True)
        own = open_windows(args.out, driver)
    ctx = Context(args, driver)
    info = {"target": args.target, "driver": args.driver, "platform": driver.describe(),
            "date": time.strftime("%Y-%m-%d %H:%M:%S %Z")}
    print(f"checks: {args.target}: waiting for the windows", flush=True)
    results = Results(args.out, info, total=len(selected), driver=driver)
    try:
        run(ctx, selected, results)
    finally:
        close_windows(own)
    results.write()
    bad = results.failed()
    print(f"checks: {args.target}: {len(results.checks) - len(bad)}/{len(results.checks)} without failures", flush=True)
    return results.exit_code()


if __name__ == "__main__":
    sys.exit(main())
