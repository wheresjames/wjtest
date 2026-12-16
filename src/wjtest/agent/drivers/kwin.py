"""KWin (Wayland) driver: the window system's view and window actions through short KWin
scripts that answer over D-Bus. Screenshots and input:
- with WJTEST_SCREEN_DISPLAY (the containers' kwin_wayland, nested in Xvfb): through that X
  server, which shows KWin's output 1:1;
- otherwise (a real Plasma session in a VM): screenshots from spectacle (KWin lets it take
  them) and pointer input through ydotool (uinput; YDOTOOL_SOCKET), steered by KWin's
  cursor position so pointer acceleration does not matter.

Needs python3-gi (Gio). Window ids on KWin are
FNV-1a (64 bit) of KWin's internalId string, kept to 53 bits."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import time

from gi.repository import Gio, GLib

from image import Image, Rect
from drivers.x11 import X11Driver

SERVICE = "org.wjtest.KWinDriver"
PATH = "/KWinDriver"
IFACE = "org.wjtest.KWinDriver"
NODE = f"<node><interface name='{IFACE}'><method name='Report'><arg type='s' direction='in'/></method></interface></node>"

# Helpers every query script starts with.
PRELUDE = """
function rectOf(r) { return {x: r.x, y: r.y, w: r.width, h: r.height}; }
function info(w) {
  if (!w) return null;
  return {id: String(w.internalId), caption: w.caption, app: w.resourceClass,
          frame: rectOf(w.frameGeometry), client: rectOf(w.clientGeometry),
          fullScreen: w.fullScreen, minimized: w.minimized, normal: w.normalWindow || w.dialog,
          maximized: maximized(w)};
}
// Maximized both ways: KWin's maximizeMode where scripts see it (3: both), else the frame
// filling the area a maximized window gets.
function maximized(w) {
  if (typeof w.maximizeMode === "number") return w.maximizeMode === 3;
  const a = workspace.clientArea(KWin.MaximizeArea, w), g = w.frameGeometry;
  return Math.abs(g.x - a.x) < 2 && Math.abs(g.y - a.y) < 2 && Math.abs(g.width - a.width) < 2
    && Math.abs(g.height - a.height) < 2;
}
function byId(id) { return workspace.windowList().find(w => String(w.internalId) === id) || null; }
"""


def window_id(internal_id: str) -> int:
    h = 14695981039346656037
    for b in internal_id.encode():
        h ^= b
        h = (h * 1099511628211) & 0xFFFFFFFFFFFFFFFF
    return h & ((1 << 53) - 1)


class KWinDriver:
    name = "kwin"

    def __init__(self):
        display = os.environ.get("WJTEST_SCREEN_DISPLAY")
        self.screen = X11Driver(display=display) if display else None
        if not self.screen:
            os.environ.setdefault("YDOTOOL_SOCKET", "/run/wjtest-ydotool.sock")
        self.bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        self._replies: list[str] = []
        node = Gio.DBusNodeInfo.new_for_xml(NODE)
        self.bus.register_object(PATH, node.interfaces[0], self._on_call, None, None)
        Gio.bus_own_name_on_connection(self.bus, SERVICE, Gio.BusNameOwnerFlags.NONE, None, None)
        self._pump(0.2)
        self._uuids: dict[int, str] = {}
        self._n = 0

    def describe(self) -> str:
        return "Wayland, window manager: KWin"

    def wm_name(self) -> str:
        return "KWin"

    # ---- talking to KWin --------------------------------------------------------------

    def _on_call(self, conn, sender, path, iface, method, params, invocation):
        self._replies.append(params.unpack()[0])
        invocation.return_value(None)

    @staticmethod
    def _pump(seconds: float = 0.0) -> None:
        ctx = GLib.MainContext.default()
        end = time.monotonic() + seconds
        while True:
            while ctx.pending():
                ctx.iteration(False)
            if time.monotonic() >= end:
                return
            time.sleep(0.005)

    def _kwin(self, path: str, iface: str, method: str, args: GLib.Variant | None, reply: str | None):
        r = self.bus.call_sync("org.kde.KWin", path, iface, method, args,
                               GLib.VariantType(reply) if reply else None, Gio.DBusCallFlags.NONE, 5000, None)
        return r.unpack() if r is not None else None

    def script(self, body: str, timeout: float = 3.0):
        """Runs body (JavaScript returning a value) in KWin and returns that value."""
        self._n += 1
        name = f"wjtest-kwin-{os.getpid()}-{self._n}"
        js = (PRELUDE + f"\nconst __r = (function() {{ {body} }})();\n"
              f'callDBus("{SERVICE}", "{PATH}", "{IFACE}", "Report", JSON.stringify(__r === undefined ? null : __r));\n')
        fd, path = tempfile.mkstemp(suffix=".js", prefix="wjtest-kwin-", dir=os.environ.get("XDG_RUNTIME_DIR"))
        with os.fdopen(fd, "w") as f:
            f.write(js)
        self._replies.clear()
        try:
            (sid,) = self._kwin("/Scripting", "org.kde.kwin.Scripting", "loadScript",
                                GLib.Variant("(ss)", (path, name)), "(i)")
            if sid < 0:
                raise RuntimeError("KWin refused the script")
            self._kwin(f"/Scripting/Script{sid}", "org.kde.kwin.Script", "run", None, None)
            end = time.monotonic() + timeout
            while not self._replies and time.monotonic() < end:
                self._pump(0.01)
            if not self._replies:
                raise RuntimeError("no answer from the KWin script")
            return json.loads(self._replies[0])
        finally:
            try:
                self._kwin("/Scripting", "org.kde.kwin.Scripting", "unloadScript", GLib.Variant("(s)", (name,)), "(b)")
            except GLib.Error:
                pass
            os.unlink(path)

    def _info(self, wid: int) -> dict:
        uuid = self._uuids.get(wid)
        w = self.script(f"return info(byId({json.dumps(uuid)}));") if uuid else None
        if not w:
            raise RuntimeError(f"window {wid:#x} not found")
        return w

    def _remember(self, w: dict | None) -> int:
        if not w:
            return 0
        wid = window_id(w["id"])
        self._uuids[wid] = w["id"]
        return wid

    # ---- windows ----------------------------------------------------------------------

    def active_window(self) -> int:
        return self._remember(self.script("return info(workspace.activeWindow);"))

    def clients(self) -> list[int]:
        return [self._remember(w) for w in self.script(
            "return workspace.windowList().filter(w => w.normalWindow || w.dialog).map(info);")]

    def find_window(self, title: str) -> int:
        return self._remember(self.script(
            f"return info(workspace.windowList().find(w => (w.normalWindow || w.dialog) && w.caption === {json.dumps(title)}));"))

    def activate(self, wid: int) -> None:
        uuid = self._uuids.get(wid)
        if uuid:
            self.script(f"const w = byId({json.dumps(uuid)}); if (w) workspace.activeWindow = w; return true;")

    def title(self, wid: int) -> str:
        return self._info(wid)["caption"]

    def app(self, wid: int) -> str:
        return self._info(wid)["app"]

    def client_rect(self, wid: int) -> Rect:
        c = self._info(wid)["client"]
        return Rect(round(c["x"]), round(c["y"]), round(c["w"]), round(c["h"]))

    def frame_rect(self, wid: int) -> Rect:
        """The whole window as drawn, KWin's decoration included."""
        f = self._info(wid)["frame"]
        return Rect(round(f["x"]), round(f["y"]), round(f["w"]), round(f["h"]))

    def frame_extents(self, wid: int) -> tuple[int, int, int, int]:
        w = self._info(wid)
        f, c = w["frame"], w["client"]
        return (round(c["x"] - f["x"]), round(f["x"] + f["w"] - c["x"] - c["w"]),
                round(c["y"] - f["y"]), round(f["y"] + f["h"] - c["y"] - c["h"]))

    def title_bar(self, wid: int) -> Rect:
        w = self._info(wid)
        f, c = w["frame"], w["client"]
        return Rect(round(f["x"]), round(f["y"]), round(f["w"]), round(c["y"] - f["y"]))

    def move(self, wid: int, x: int, y: int) -> None:
        uuid = self._uuids.get(wid)
        self.script(f"""const w = byId({json.dumps(uuid)});
            if (w) {{ const g = w.frameGeometry; w.frameGeometry = {{x: {x}, y: {y}, width: g.width, height: g.height}}; }}
            return true;""")

    def resize(self, wid: int, w: int, h: int) -> None:
        uuid = self._uuids.get(wid)
        self.script(f"""const w = byId({json.dumps(uuid)});
            if (w) {{ const g = w.frameGeometry; w.frameGeometry = {{x: g.x, y: g.y, width: {w}, height: {h}}}; }}
            return true;""")

    def states(self, wid: int) -> set[str]:
        w = self._info(wid)
        out = {s for s, on in (("FULLSCREEN", w["fullScreen"]), ("HIDDEN", w["minimized"])) if on}
        return out | ({"MAXIMIZED_VERT", "MAXIMIZED_HORZ"} if w.get("maximized") else set())

    def set_fullscreen(self, wid: int, on: bool) -> None:
        uuid = self._uuids.get(wid)
        self.script(f"const w = byId({json.dumps(uuid)}); if (w) w.fullScreen = {'true' if on else 'false'}; return true;")

    def set_maximized(self, wid: int, on: bool) -> None:
        uuid = self._uuids.get(wid)
        flag = "true" if on else "false"
        self.script(f"const w = byId({json.dumps(uuid)}); if (w) w.setMaximize({flag}, {flag}); return true;")

    # ---- input and screenshots ----------------------------------------------------------

    def click(self, x: int, y: int, button: str = "left") -> None:
        """A click at (x, y): left, middle or right."""
        from drivers import button_index
        if self.screen:
            return self.screen.click(x, y, button)
        i = button_index(button)
        self._pointer_to(x, y)
        time.sleep(0.05)
        # ydotool's button down and up (0xC0) on its button: 0 left, 1 right, 2 middle.
        self._ydotool("click", hex(0xC0 | (0, 2, 1)[i]))

    def drag(self, x: int, y: int, dx: int, dy: int) -> None:
        if self.screen:
            return self.screen.drag(x, y, dx, dy)
        self._pointer_to(x, y)
        time.sleep(0.15)
        self._ydotool("click", "0x40")  # left button down
        steps = 8
        for i in range(1, steps + 1):
            self._pointer_to(x + dx * i // steps, y + dy * i // steps, tolerance=2)
        time.sleep(0.15)
        self._ydotool("click", "0x80")  # up

    def park_pointer(self) -> None:
        if self.screen:
            return self.screen.park_pointer()
        self._pointer_to(5, 5, tolerance=3)

    def screenshot(self, region: Rect | None = None) -> Image:
        if self.screen:
            return self.screen.screenshot(region)
        fd, path = tempfile.mkstemp(suffix=".png", prefix="wjtest-shot-", dir=os.environ.get("XDG_RUNTIME_DIR"))
        os.close(fd)
        try:
            subprocess.run(["spectacle", "--background", "--nonotify", "--fullscreen", "--output", path],
                           check=True, capture_output=True, timeout=20)
            magick = shutil.which("magick") or "convert"
            args = [magick, path]
            if region is not None:
                args += ["-crop", f"{region.w}x{region.h}+{region.x}+{region.y}", "+repage"]
            r = subprocess.run(args + ["-depth", "8", "ppm:-"], check=True, capture_output=True, timeout=20)
            return Image.from_ppm(r.stdout)
        finally:
            os.unlink(path)

    def _ydotool(self, *args: str) -> None:
        subprocess.run(["ydotool", *args], check=True, capture_output=True, timeout=5)

    def _cursor(self) -> tuple[int, int]:
        p = self.script("return {x: workspace.cursorPos.x, y: workspace.cursorPos.y};")
        return round(p["x"]), round(p["y"])

    def _pointer_to(self, x: int, y: int, tolerance: int = 0) -> None:
        """Relative uinput moves, corrected against where KWin says the pointer is."""
        for _ in range(25):
            cx, cy = self._cursor()
            ex, ey = x - cx, y - cy
            if abs(ex) <= tolerance and abs(ey) <= tolerance:
                return
            # Half the error per step: converges under pointer acceleration up to 2x.
            step = lambda e: e if abs(e) <= 2 else int(e / 2)  # noqa: E731
            self._ydotool("mousemove", "-x", str(step(ex)), "-y", str(step(ey)))
            time.sleep(0.02)
        raise RuntimeError(f"pointer did not reach ({x}, {y})")
