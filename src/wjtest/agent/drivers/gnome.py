"""GNOME (Wayland) driver: everything through wjtest's GNOME Shell extension
(recipes/gnome/wjtest-shell@wheresjames.com, D-Bus org.wjtest.Shell),
since on Wayland no outside tool may list windows, take screenshots or send input.

Window ids on GNOME are FNV-1a (64 bit) of Mutter's
window id (as a decimal string), kept to 53 bits."""

from __future__ import annotations

import json
import os
import tempfile
import time

from gi.repository import Gio, GLib

from image import Image, Rect
from drivers.kwin import window_id

NAME = "org.wjtest.Shell"
PATH = "/org/wjtest/Shell"


class GnomeDriver:
    name = "gnome"

    def __init__(self, wait: float = 60.0):
        self.bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        self._ids: dict[int, str] = {}
        # Right after a login (deploy logs in again when an extension changed) GNOME Shell
        # loads extensions a little after the session is up: wait for this one to appear.
        deadline = time.monotonic() + wait
        while not self._has_owner():
            if time.monotonic() > deadline:
                raise RuntimeError(f"wjtest's GNOME Shell extension is not running ({NAME} is not on the session "
                                   f"bus after {wait:.0f} s): is it installed and enabled? "
                                   "(gnome-extensions info wjtest-shell@wheresjames.com)")
            time.sleep(1)

    def _has_owner(self) -> bool:
        r = self.bus.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
                               "NameHasOwner", GLib.Variant("(s)", (NAME,)), GLib.VariantType("(b)"),
                               Gio.DBusCallFlags.NONE, 5000, None)
        return bool(r.unpack()[0])

    def describe(self) -> str:
        return "Wayland, window manager: GNOME Shell"

    def wm_name(self) -> str:
        return "GNOME Shell"

    def _call(self, method: str, args: GLib.Variant | None = None, reply: str | None = None, timeout: int = 5000):
        r = self.bus.call_sync(NAME, PATH, NAME, method, args, GLib.VariantType(reply) if reply else None,
                               Gio.DBusCallFlags.NONE, timeout, None)
        return r.unpack() if r is not None else None

    def _remember(self, w: dict | None) -> int:
        if not w:
            return 0
        wid = window_id(w["id"])
        self._ids[wid] = w["id"]
        return wid

    def _windows(self) -> list[dict]:
        return json.loads(self._call("Windows", None, "(s)")[0])

    def _info(self, wid: int) -> dict:
        mid = self._ids.get(wid)
        w = next((w for w in self._windows() if w["id"] == mid), None)
        if not w:
            raise RuntimeError(f"window {wid:#x} not found")
        return w

    # ---- windows ----------------------------------------------------------------------

    def active_window(self) -> int:
        return self._remember(json.loads(self._call("Active", None, "(s)")[0]))

    def clients(self) -> list[int]:
        return [self._remember(w) for w in self._windows() if w["normal"]]

    def find_window(self, title: str) -> int:
        return self._remember(next((w for w in self._windows() if w["normal"] and w["caption"] == title), None))

    def activate(self, wid: int) -> None:
        if wid in self._ids:
            self._call("Activate", GLib.Variant("(s)", (self._ids[wid],)))

    def title(self, wid: int) -> str:
        return self._info(wid)["caption"]

    def app(self, wid: int) -> str:
        return self._info(wid)["app"]

    def client_rect(self, wid: int) -> Rect:
        c = self._info(wid)["client"]
        return Rect(c["x"], c["y"], c["w"], c["h"])

    def frame_rect(self, wid: int) -> Rect:
        """The whole window as drawn (Mutter's frame rect)."""
        f = self._info(wid)["frame"]
        return Rect(f["x"], f["y"], f["w"], f["h"])

    def frame_extents(self, wid: int) -> tuple[int, int, int, int]:
        w = self._info(wid)
        f, c = w["frame"], w["client"]
        return (c["x"] - f["x"], f["x"] + f["w"] - c["x"] - c["w"], c["y"] - f["y"], f["y"] + f["h"] - c["y"] - c["h"])

    def title_bar(self, wid: int) -> Rect:
        w = self._info(wid)
        f, c = w["frame"], w["client"]
        return Rect(f["x"], f["y"], f["w"], c["y"] - f["y"])

    def move(self, wid: int, x: int, y: int) -> None:
        self._call("Move", GLib.Variant("(sii)", (self._ids[wid], x, y)))

    def resize(self, wid: int, w: int, h: int) -> None:
        """The whole window to w x h (needs wjtest's shell extension from this version)."""
        self._call("Resize", GLib.Variant("(sii)", (self._ids[wid], w, h)))

    def size_step(self, wid: int) -> tuple[int, int]:
        """An X11 client's resize steps (a terminal's character cell, from its WM_NORMAL_HINTS
        through Xwayland), else (1, 1)."""
        import re
        import subprocess
        m = re.match(r"(0x[0-9a-f]+)", self._info(wid).get("x11") or "")
        if not m or not os.environ.get("DISPLAY"):
            return (1, 1)
        try:
            out = subprocess.run(["xprop", "-id", m.group(1), "WM_NORMAL_HINTS"], capture_output=True,
                                 text=True, timeout=5).stdout
        except (OSError, subprocess.SubprocessError):
            return (1, 1)
        s = re.search(r"resize increment:\s*(\d+) by (\d+)", out)
        return (max(1, int(s.group(1))), max(1, int(s.group(2)))) if s else (1, 1)

    def states(self, wid: int) -> set[str]:
        w = self._info(wid)
        out = {s for s, on in (("FULLSCREEN", w["fullScreen"]), ("HIDDEN", w["minimized"])) if on}
        return out | ({"MAXIMIZED_VERT", "MAXIMIZED_HORZ"} if w.get("maximized") else set())

    def set_fullscreen(self, wid: int, on: bool) -> None:
        self._call("SetFullscreen", GLib.Variant("(sb)", (self._ids[wid], on)))

    def set_maximized(self, wid: int, on: bool) -> None:
        """Needs wjtest's shell extension from this version (a session started after the
        deploy that brought it)."""
        self._call("SetMaximized", GLib.Variant("(sb)", (self._ids[wid], on)))

    # ---- input and screenshots ----------------------------------------------------------

    def click(self, x: int, y: int, button: str = "left") -> None:
        """A click at (x, y): left, middle or right (Clutter's buttons 1, 2 and 3)."""
        from drivers import button_index
        n = button_index(button) + 1
        self._call("PointerMove", GLib.Variant("(ii)", (x, y)))
        time.sleep(0.05)
        if n == 1:
            self._call("Button", GLib.Variant("(b)", (True,)))
            self._call("Button", GLib.Variant("(b)", (False,)))
            return
        try:
            self._call("PressButton", GLib.Variant("(ub)", (n, True)))
        except GLib.Error as e:
            if "PressButton" not in str(e):
                raise
            raise RuntimeError("this session's wjtest GNOME Shell extension has no other button than the left "
                               "(an older one): set the machine up again (wjtest vm setup) for a "
                               f"{button} click") from None
        self._call("PressButton", GLib.Variant("(ub)", (n, False)))

    def drag(self, x: int, y: int, dx: int, dy: int) -> None:
        self._call("PointerMove", GLib.Variant("(ii)", (x, y)))
        time.sleep(0.15)
        self._call("Button", GLib.Variant("(b)", (True,)))
        steps = 8
        for i in range(1, steps + 1):
            self._call("PointerMove", GLib.Variant("(ii)", (x + dx * i // steps, y + dy * i // steps)))
            time.sleep(0.03)
        time.sleep(0.15)
        self._call("Button", GLib.Variant("(b)", (False,)))

    def park_pointer(self) -> None:
        self._call("PointerMove", GLib.Variant("(ii)", (5, 300)))

    def screenshot(self, region: Rect | None = None) -> Image:
        if region is None:
            region = Rect(0, 0, 0, 0)  # the whole stage
        fd, path = tempfile.mkstemp(suffix=".png", prefix="wjtest-shot-", dir=os.environ.get("XDG_RUNTIME_DIR"))
        os.close(fd)
        try:
            (ok,) = self._call("Screenshot", GLib.Variant("(iiiis)", (region.x, region.y, region.w, region.h, path)),
                               "(b)", 20000)
            if not ok:
                raise RuntimeError("GNOME Shell did not take the screenshot")
            with open(path, "rb") as f:
                return Image.from_png(f.read())
        finally:
            os.unlink(path)
