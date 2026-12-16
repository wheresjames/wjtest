"""X11 driver: the window system's view, input and screenshots through xdotool, xprop,
xwininfo, wmctrl and ImageMagick's import. Runs in the session it checks (DISPLAY set)."""

from __future__ import annotations

import os
import re
import subprocess
import time

from image import Image, Rect


_env: dict | None = None  # set by X11Driver(display=...): the X display the tools talk to


def _run(*args: str, check: bool = True, timeout: float = 10) -> str:
    r = subprocess.run(args, capture_output=True, text=True, timeout=timeout, env=_env)
    if check and r.returncode != 0:
        raise RuntimeError(f"{' '.join(args)}: {r.stderr.strip() or r.returncode}")
    return r.stdout


class X11Driver:
    name = "x11"

    def __init__(self, display: str | None = None):
        """display: the X display to use instead of $DISPLAY (the KWin driver points
        this at the X server its nested compositor shows on)."""
        global _env
        if display:
            _env = dict(os.environ, DISPLAY=display)

    def describe(self) -> str:
        wm = self.wm_name() or "unknown"
        return f"X11, window manager: {wm}"

    def wm_name(self) -> str:
        try:
            out = _run("xprop", "-root", "_NET_SUPPORTING_WM_CHECK")
            m = re.search(r"window id # (0x[0-9a-f]+)", out)
            if not m:
                return ""
            out = _run("xprop", "-id", m.group(1), "_NET_WM_NAME")
            m = re.search(r'= "(.*)"', out)
            return m.group(1) if m else ""
        except Exception:
            return ""

    # ---- windows --------------------------------------------------------------------

    def active_window(self) -> int:
        out = _run("xprop", "-root", "_NET_ACTIVE_WINDOW")
        m = re.search(r"window id # (0x[0-9a-f]+)", out)
        return int(m.group(1), 16) if m else 0

    def clients(self) -> list[int]:
        """The window manager's managed client windows (_NET_CLIENT_LIST)."""
        out = _run("xprop", "-root", "_NET_CLIENT_LIST", check=False)
        return [int(x, 16) for x in re.findall(r"0x[0-9a-f]+", out)]

    def find_window(self, title: str) -> int:
        """A managed client window whose title is exactly title (0 if none). Frame windows
        with the same title (Mutter's mutter-x11-frames draws X11 frames as clients of
        their own) are not in _NET_CLIENT_LIST, so they never match."""
        pattern = re.sub(r"([.^$*+?()\[\]{}|\\])", r"\\\1", title)  # POSIX ERE, not Python's re.escape
        out = _run("xdotool", "search", "--onlyvisible", "--name", f"^{pattern}$", check=False)
        ids = [int(x) for x in out.split()]
        managed = set(self.clients())
        for wid in ids:
            if wid in managed:
                return wid
        return ids[0] if ids and not managed else 0

    def activate(self, wid: int) -> None:
        _run("xdotool", "windowactivate", str(wid), check=False)

    def title(self, wid: int) -> str:
        return _run("xdotool", "getwindowname", str(wid), check=False).rstrip("\n")

    def app(self, wid: int) -> str:
        out = _run("xprop", "-id", hex(wid), "WM_CLASS", check=False)
        m = re.findall(r'"([^"]*)"', out)
        return m[1] if len(m) > 1 else (m[0] if m else "")

    def client_rect(self, wid: int) -> Rect:
        out = _run("xwininfo", "-id", hex(wid))
        g = {k: int(v) for k, v in re.findall(r"(Absolute upper-left [XY]|Width|Height):\s+(-?\d+)", out)}
        return Rect(g["Absolute upper-left X"], g["Absolute upper-left Y"], g["Width"], g["Height"])

    def frame_extents(self, wid: int) -> tuple[int, int, int, int]:
        """left, right, top, bottom from _NET_FRAME_EXTENTS (zeros when unset)."""
        out = _run("xprop", "-id", hex(wid), "_NET_FRAME_EXTENTS", check=False)
        m = re.search(r"=\s*(\d+),\s*(\d+),\s*(\d+),\s*(\d+)", out)
        return tuple(int(v) for v in m.groups()) if m else (0, 0, 0, 0)  # type: ignore[return-value]

    def frame_rect(self, wid: int) -> Rect:
        """The whole window as drawn: its client area and the window manager's frame around it."""
        c = self.client_rect(wid)
        left, right, top, bottom = self.frame_extents(wid)
        return Rect(c.x - left, c.y - top, c.w + left + right, c.h + top + bottom)

    def title_bar(self, wid: int) -> Rect:
        """The WM's title bar: the frame above the client (empty for app-drawn title bars)."""
        c = self.client_rect(wid)
        left, right, top, _ = self.frame_extents(wid)
        return Rect(c.x - left, c.y - top, c.w + left + right, top)

    def size_step(self, wid: int) -> tuple[int, int]:
        """The steps the window resizes in (WM_NORMAL_HINTS' resize increment: a terminal's
        character cell), (1, 1) without one: a resize lands within a step of what was asked."""
        out = _run("xprop", "-id", hex(wid), "WM_NORMAL_HINTS", check=False)
        m = re.search(r"resize increment:\s*(\d+) by (\d+)", out)
        return (max(1, int(m.group(1))), max(1, int(m.group(2)))) if m else (1, 1)

    # Not xdotool's --sync: it waits for the window to report a new position or size, and one
    # that is already there (as the window manager places it) never does, so the wait timed
    # out and raised TimeoutExpired (Mutter on X11, restoring a window to where it was).
    # Instead: nothing to do when it's already there, else ask and wait a while to see it land.

    def move(self, wid: int, x: int, y: int) -> None:
        """Moves the frame's top-left corner to (x, y)."""
        before = self.frame_rect(wid)
        if (before.x, before.y) == (x, y):
            return
        _run("xdotool", "windowmove", str(wid), str(x), str(y), check=False)
        self._settle(wid, before, lambda r: (r.x, r.y) == (x, y))

    def resize(self, wid: int, w: int, h: int) -> None:
        """The whole window to w x h, frame included (as the Windows and macOS drivers do): the
        client gets what the window manager's frame leaves."""
        left, right, top, bottom = self.frame_extents(wid)
        cw, ch = max(1, w - left - right), max(1, h - top - bottom)
        sx, sy = self.size_step(wid)
        def arrived(r):  # within a step: a terminal can't be sized between character cells
            return abs(r.w - cw) < sx and abs(r.h - ch) < sy
        before = self.client_rect(wid)
        if arrived(before):
            return
        _run("xdotool", "windowsize", str(wid), str(cw), str(ch), check=False)
        self._settle(wid, before, arrived, frame=False)

    def _settle(self, wid: int, before: Rect, arrived, frame: bool = True, timeout: float = 2.0) -> None:
        """Waits until the window has arrived, or has changed and then held still (a window
        manager may keep it on screen, a terminal sizes in character cells), or timeout.
        Never raises for a window that won't go: the caller checks where it ended up."""
        rect = self.frame_rect if frame else self.client_rect
        last, deadline = before, time.monotonic() + timeout
        while time.monotonic() < deadline:
            time.sleep(0.05)
            try:
                now = rect(wid)
            except (RuntimeError, KeyError, subprocess.TimeoutExpired):
                return  # gone, or the X server's busy: nothing more to wait for
            if arrived(now) or (now != before and now == last):
                return
            last = now

    def states(self, wid: int) -> set[str]:
        out = _run("xprop", "-id", hex(wid), "_NET_WM_STATE", check=False)
        return set(re.findall(r"_NET_WM_STATE_(\w+)", out))

    def set_fullscreen(self, wid: int, on: bool) -> None:
        action = "add" if on else "remove"
        try:
            _run("wmctrl", "-i", "-r", hex(wid), "-b", f"{action},fullscreen")
        except (RuntimeError, FileNotFoundError):
            _run("xdotool", "windowstate", f"--{action}", "FULLSCREEN", str(wid))

    def set_maximized(self, wid: int, on: bool) -> None:
        """Maximized both ways (EWMH), or back to its size before."""
        action = "add" if on else "remove"
        try:
            _run("wmctrl", "-i", "-r", hex(wid), "-b", f"{action},maximized_vert,maximized_horz")
        except (RuntimeError, FileNotFoundError):
            for state in ("MAXIMIZED_VERT", "MAXIMIZED_HORZ"):
                _run("xdotool", "windowstate", f"--{action}", state, str(wid))

    # ---- input ----------------------------------------------------------------------

    def click(self, x: int, y: int, button: str = "left") -> None:
        """A click at (x, y): left, middle or right. (Not mousemove's --sync: it waits for a move,
        and a pointer already there never makes one.)"""
        from drivers import button_index
        n = button_index(button) + 1                  # X's buttons: 1 left, 2 middle, 3 right
        _run("xdotool", "mousemove", str(x), str(y))
        time.sleep(0.05)
        _run("xdotool", "click", str(n))

    # How long a window manager may go on with a move or resize after the button comes up.
    DRAG_SETTLE = 0.5

    def drag(self, x: int, y: int, dx: int, dy: int) -> None:
        """Presses the left button at (x, y), moves by (dx, dy) in steps, releases, and returns
        once the window manager is done with it: a move or resize the window asked for
        (_NET_WM_MOVERESIZE) goes on for a moment after the release in Mutter, and a pointer
        moved before then (park_pointer into GNOME Shell's hot corner) takes the window along,
        and opens the Activities overview."""
        _run("xdotool", "mousemove", str(x), str(y))
        time.sleep(0.15)
        _run("xdotool", "mousedown", "1")
        steps = 8
        for i in range(1, steps + 1):
            _run("xdotool", "mousemove", str(x + dx * i // steps), str(y + dy * i // steps))
            time.sleep(0.03)
        time.sleep(0.15)
        _run("xdotool", "mouseup", "1")
        time.sleep(self.DRAG_SETTLE)

    def park_pointer(self) -> None:
        """Moves the pointer out of the way (hover effects change button looks)."""
        _run("xdotool", "mousemove", "5", "5", check=False)

    # ---- screenshots ----------------------------------------------------------------

    def screenshot(self, region: Rect | None = None) -> Image:
        args = ["import", "-silent", "-window", "root"]
        if region is not None:
            args += ["-crop", f"{region.w}x{region.h}+{region.x}+{region.y}", "+repage"]
        args += ["-depth", "8", "ppm:-"]
        r = subprocess.run(args, capture_output=True, timeout=20, env=_env)
        if r.returncode != 0:
            raise RuntimeError(f"import failed: {r.stderr.decode(errors='replace').strip()}")
        return Image.from_ppm(r.stdout)
