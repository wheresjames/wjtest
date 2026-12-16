"""labwc (Wayland) driver, as on Raspberry Pi OS: it works on any wlroots compositor that
offers the protocols it uses (wayland.py), and grim for screenshots.

- Windows: zwlr_foreign_toplevel_manager_v1, as a taskbar sees them. Their ids are the
  protocol objects' ids, so they last while the checks run. Titles, apps, focus,
  fullscreen, minimized and maximized all come from there.
- Pointer: zwlr_virtual_pointer_manager_v1, absolute motion and button presses (a drag is
  real input).
- Screenshots: grim (wlr-screencopy), as PPM on its standard output.

labwc tells no client where a window is or how big, and offers no way to move or resize
one (no IPC, no protocol). frame_rect, client_rect, title_bar, move and resize raise Skip
with that reason, so a check that needs them ends as skipped instead of failing. `geometry`
says so up front for checks that can do without.
"""

from __future__ import annotations

import os
import subprocess
import time

from image import Image, Rect
from wayland import STATE_NAMES, Client, WaylandError

try:                                    # the agent's results format, beside it in the bundle
    from report import Skip
except ImportError:                     # pragma: no cover - a runner without report.py
    class Skip(Exception):
        pass

NO_GEOMETRY = ("labwc doesn't tell clients where a window is or how big, nor let them move or "
               "resize one (no IPC, no Wayland protocol for it)")


class LabwcDriver:
    name = "labwc"
    geometry = False

    def __init__(self):
        self.wl = Client()
        self.wl.refresh()
        self._screen: tuple[int, int] | None = None

    def describe(self) -> str:
        desktop = os.environ.get("XDG_CURRENT_DESKTOP", "").split(":")[0] or "wlroots"
        return f"Wayland, window manager: {desktop}"

    def wm_name(self) -> str:
        return os.environ.get("XDG_CURRENT_DESKTOP", "").split(":")[0] or "wlroots"

    # ---- windows --------------------------------------------------------------------

    def _windows(self):
        return self.wl.refresh()

    def _get(self, wid: int):
        return next((t for t in self._windows() if t.id == wid), None)

    def clients(self) -> list[int]:
        return [t.id for t in self._windows()]

    def find_window(self, title: str) -> int:
        """The window whose title is exactly title (0 if none); a visible one first."""
        found = [t for t in self._windows() if t.title == title]
        found.sort(key=lambda t: 1 in t.states)          # minimized last
        return found[0].id if found else 0

    def active_window(self) -> int:
        return next((t.id for t in self._windows() if 2 in t.states), 0)

    def activate(self, wid: int) -> None:
        if self._get(wid):
            self.wl.activate(wid)

    def title(self, wid: int) -> str:
        t = self._get(wid)
        return t.title if t else ""

    def app(self, wid: int) -> str:
        t = self._get(wid)
        return t.app_id if t else ""

    def states(self, wid: int) -> set[str]:
        t = self._get(wid)
        out = {STATE_NAMES[s] for s in t.states if s in STATE_NAMES} if t else set()
        return out | {"MAXIMIZED_VERT", "MAXIMIZED_HORZ"} if "MAXIMIZED" in out else out

    def set_fullscreen(self, wid: int, on: bool) -> None:
        if self._get(wid):
            self.wl.set_fullscreen(wid, on)

    def set_maximized(self, wid: int, on: bool) -> None:
        if self._get(wid):
            self.wl.set_maximized(wid, on)

    def close(self, wid: int) -> None:
        if self._get(wid):
            self.wl.close(wid)

    # ---- what labwc keeps to itself ---------------------------------------------------

    def frame_rect(self, wid: int) -> Rect:
        raise Skip(NO_GEOMETRY)

    def client_rect(self, wid: int) -> Rect:
        raise Skip(NO_GEOMETRY)

    def title_bar(self, wid: int) -> Rect:
        raise Skip(NO_GEOMETRY)

    def move(self, wid: int, x: int, y: int) -> None:
        raise Skip(NO_GEOMETRY)

    def resize(self, wid: int, w: int, h: int) -> None:
        raise Skip(NO_GEOMETRY)

    # ---- input ----------------------------------------------------------------------

    def screen_size(self) -> tuple[int, int]:
        if self._screen is None:
            img = self.screenshot()
            self._screen = (img.width, img.height)
        return self._screen

    def pointer_to(self, x: int, y: int) -> None:
        w, h = self.screen_size()
        self.wl.move_to(x, y, w, h)

    def click(self, x: int, y: int, button: str = "left") -> None:
        """A click at (x, y): left, middle or right (Linux's BTN_LEFT, BTN_MIDDLE, BTN_RIGHT)."""
        from drivers import button_index
        code = (0x110, 0x112, 0x111)[button_index(button)]
        self.pointer_to(x, y)
        time.sleep(0.05)
        self.wl.button(True, code)
        self.wl.button(False, code)

    def drag(self, x: int, y: int, dx: int, dy: int) -> None:
        """Presses the left button at (x, y), moves by (dx, dy) in steps, releases."""
        self.pointer_to(x, y)
        time.sleep(0.15)
        self.wl.button(True)
        steps = 8
        for i in range(1, steps + 1):
            self.pointer_to(x + dx * i // steps, y + dy * i // steps)
            time.sleep(0.03)
        time.sleep(0.15)
        self.wl.button(False)

    def park_pointer(self) -> None:
        """Moves the pointer out of the way (hover effects change button looks)."""
        try:
            self.pointer_to(5, 5)
        except WaylandError:
            pass

    # ---- screenshots ----------------------------------------------------------------

    def screenshot(self, region: Rect | None = None) -> Image:
        args = ["grim", "-t", "ppm"]
        if region is not None:
            args += ["-g", f"{region.x},{region.y} {region.w}x{region.h}"]
        r = subprocess.run([*args, "-"], capture_output=True, timeout=20)
        if r.returncode != 0:
            raise RuntimeError(f"grim failed: {r.stderr.decode(errors='replace').strip()}")
        return Image.from_ppm(r.stdout)
