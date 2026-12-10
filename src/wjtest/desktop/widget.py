"""The desktop widget: who tests what on this computer, its load, and the
lab, in a small panel that stays on the desktop.

Standard library and Qt only (PySide6, or PyQt6), with widgetmodel.py and sysstat.py: `wjtest
widget` runs it with whichever Python has Qt, and `wjtest physical widget` copies the three
files onto a physical machine without wjtest. Nothing here imports the rest of wjtest.

While a test has this computer's own desktop (a check on it as a physical machine, the host
screen leased) it hides, or shrinks to a dot kept out of screenshots, and it never takes
the focus.
"""

from __future__ import annotations

import contextlib
import ctypes
import dataclasses
import ctypes.util
import os
import sys
import threading
import time
import webbrowser
from pathlib import Path

try:  # PySide6 (what wjtest installs: LGPL, like Qt), else PyQt6 (a distribution's python3-pyqt6)
    from PySide6.QtCore import QLockFile, QPoint, QPointF, QRect, QRectF, Qt, QTimer
    from PySide6.QtGui import QAction, QActionGroup, QColor, QFont, QFontMetrics, QPainter, QPainterPath, QPen
    from PySide6.QtWidgets import QApplication, QMenu, QWidget
except ImportError:  # pragma: no cover - whichever binding is installed
    from PyQt6.QtCore import QLockFile, QPoint, QPointF, QRect, QRectF, Qt, QTimer
    from PyQt6.QtGui import QAction, QActionGroup, QColor, QFont, QFontMetrics, QPainter, QPainterPath, QPen
    from PyQt6.QtWidgets import QApplication, QMenu, QWidget

from . import sysstat
from . import widgetmodel as wm

POLL_MS = 2000
GRACE_S = 20                # a test's line stays this long after it lets go (between a deploy's steps)
LAB_EVERY = 5               # polls: the lab is asked for every 10 s
WIDTH = 380
ASKING = "#e0266b"          # an AI agent's request waiting for the user (as the UI and the tray show it)
# The two looks; "auto" follows the desktop's (light or dark).
PALETTES = {
    "dark": {"bg": "#1c1f24", "fg": "#ecedef", "dim": "#9aa0a8", "bar": "#3a7bd5", "track": "#3a3f47",
             "state": {"testing": "#e0a020", "busy": "#3a7bd5", "idle": "#2e9e5b", "offline": "#888888"},
             "dot": {"testing": "#e0a020", "ok": "#2e9e5b", "down": "#d64545", "live": "#35c6d6"}},
    "light": {"bg": "#f7f8fa", "fg": "#1d2330", "dim": "#5f6878", "bar": "#2f6fd0", "track": "#d9dde4",
              "state": {"testing": "#c98a0b", "busy": "#2f6fd0", "idle": "#23874d", "offline": "#8a909b"},
              "dot": {"testing": "#c98a0b", "ok": "#23874d", "down": "#cf3a3a", "live": "#0b8a9a"}},
}


def system_dark(app: QApplication) -> bool:
    """Whether the desktop is dark: Qt's colour scheme (6.5 and later: macOS, Windows, GNOME and
    KDE say), else the lightness of its window colour."""
    with contextlib.suppress(AttributeError):
        cs = app.styleHints().colorScheme()
        if cs == Qt.ColorScheme.Dark:
            return True
        if cs == Qt.ColorScheme.Light:
            return False
    return app.palette().window().color().lightnessF() < 0.5


def palette(app: QApplication, theme: str) -> dict:
    if theme not in PALETTES:
        theme = "dark" if system_dark(app) else "light"
    return PALETTES[theme]


# ---- platform bits -------------------------------------------------------------------------------

def _objc():
    objc = ctypes.cdll.LoadLibrary(ctypes.util.find_library("objc"))
    ctypes.cdll.LoadLibrary("/System/Library/Frameworks/AppKit.framework/AppKit")
    objc.objc_getClass.restype = ctypes.c_void_p
    objc.objc_getClass.argtypes = [ctypes.c_char_p]
    objc.sel_registerName.restype = ctypes.c_void_p
    objc.sel_registerName.argtypes = [ctypes.c_char_p]
    return objc


def mac_accessory() -> None:
    """macOS: no Dock icon and no app menu (as the tray: hostos.hide_from_dock)."""
    if not wm.MACOS:
        return
    try:
        objc = _objc()
        get = ctypes.CFUNCTYPE(ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)(("objc_msgSend", objc))
        setp = ctypes.CFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_long)(("objc_msgSend", objc))
        app = get(objc.objc_getClass(b"NSApplication"), objc.sel_registerName(b"sharedApplication"))
        if app:
            setp(app, objc.sel_registerName(b"setActivationPolicy:"), 1)
    except (OSError, AttributeError, TypeError):
        pass


def exclude_from_capture(win: QWidget, stacking: str = "top") -> bool:
    """Keeps the window out of screenshots and screen recordings: macOS (NSWindow sharingType
    none), Windows (WDA_EXCLUDEFROMCAPTURE). Elsewhere there's no way: False. On macOS it also
    sets the window's level for `stacking` (Qt makes every tool window a floating panel there)."""
    try:
        wid = int(win.winId())
        if wm.WINDOWS:
            return bool(ctypes.windll.user32.SetWindowDisplayAffinity(ctypes.c_void_p(wid), 0x11))
        if wm.MACOS:
            objc = _objc()
            get = ctypes.CFUNCTYPE(ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)(("objc_msgSend", objc))
            setl = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_ulong)(("objc_msgSend", objc))
            nswin = get(ctypes.c_void_p(wid), objc.sel_registerName(b"window"))
            if not nswin:
                return False
            setl(nswin, objc.sel_registerName(b"setSharingType:"), 0)            # NSWindowSharingNone
            # On every Space, and left where it is by Mission Control.
            setl(nswin, objc.sel_registerName(b"setCollectionBehavior:"), (1 << 0) | (1 << 4) | (1 << 6))
            if stacking != "top":
                level = 0                                                        # NSNormalWindowLevel
                if stacking == "below":
                    cg = ctypes.CDLL("/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics")
                    cg.CGWindowLevelForKey.restype = ctypes.c_int32
                    level = cg.CGWindowLevelForKey(18) + 1                   # just above the desktop's icons
                setlv = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_long)(("objc_msgSend", objc))
                setlv(nswin, objc.sel_registerName(b"setLevel:"), level)
            return True
    except (OSError, AttributeError, TypeError, ValueError):
        return False
    return False


# ---- fetching, off the GUI thread ------------------------------------------------------------------

class Fetcher(threading.Thread):
    """Asks the daemon (or, without one, samples the machine) every POLL_MS; the GUI takes
    the latest result."""

    def __init__(self, settings: dict):
        super().__init__(daemon=True)
        self.daemon_src = wm.Daemon()
        self.sampler = sysstat.Sampler(wm.home() if wm.home().exists() else None)
        self.settings = settings
        self.latest = None
        self.wake = threading.Event()
        self.lab = None
        self.n = 0

    def run(self) -> None:
        while True:
            try:
                self.latest = self.fetch()
            except Exception as e:  # noqa: BLE001 - never ends the widget
                self.latest = (None, [], None, f"{type(e).__name__}: {e}")
            self.wake.wait(POLL_MS / 1000)
            self.wake.clear()

    def fetch(self):
        status = None
        if self.daemon_src.available():
            want_lab = self.settings.get("lab") and self.n % LAB_EVERY == 0
            status = self.daemon_src.get("/status?lab=1" if want_lab else "/status",
                                         timeout=10 if want_lab else 5)
            if status is not None:
                if "lab" in status:
                    self.lab = status["lab"]
                elif self.settings.get("lab") and self.lab is not None:
                    status["lab"] = self.lab
            self.n += 1
        sample = None
        if status is None:
            sample = self.sampler.sample()
            sample = {**sample, "cpu_history": self.sampler.cpu_history(60)}
        return status, wm.read_markers(), sample, self.daemon_src.error


# ---- the window --------------------------------------------------------------------------------

class Widget(QWidget):
    def __init__(self, app: QApplication):
        super().__init__(None)
        self.app = app
        self.settings = wm.load_settings()
        self.view: wm.View | None = None
        self.drag: QPoint | None = None
        self.moved = False
        self.sizing: tuple | None = None           # resizing by an edge: (edge, its start x, the geometry then)
        self.dotted = False
        self.anim = 0.0
        self.excluded = False
        f = QFont(app.font())
        f.setPointSizeF(max(8.5, f.pointSizeF() * 0.92))
        self.setFont(f)
        self.fm = QFontMetrics(f)
        small = QFont(f)
        small.setPointSizeF(f.pointSizeF() * 0.88)
        self.small = small
        self.sfm = QFontMetrics(small)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        # macOS hides a tool window while its app isn't the active one, and the widget's never is.
        self.setAttribute(Qt.WidgetAttribute.WA_MacAlwaysShowToolWindow)
        self.setMouseTracking(True)
        self.apply_flags()
        self.fetcher = Fetcher(self.settings)
        self.fetcher.start()
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.refresh)
        self.timer.start(500)
        self.ticker = QTimer(self)                 # the moving bar of a test without a percentage
        self.ticker.timeout.connect(self.tick)
        self.ticker.start(80)
        self.last_latest = None
        self.recent: dict[str, tuple] = {}         # ref -> (its last test row, when): smooth()
        self.c = PALETTES["dark"]
        with contextlib.suppress(AttributeError):      # Qt 6.5 and later
            app.styleHints().colorSchemeChanged.connect(lambda *_: self.update())

    # ---- settings ----------------------------------------------------------------------------
    def apply_flags(self) -> None:
        # A tool window: no taskbar entry. Not on macOS, where Qt makes those floating panels
        # (always above other windows): there the app has no Dock icon anyway.
        base = Qt.WindowType.Window if wm.MACOS else Qt.WindowType.Tool
        f = (base | Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowDoesNotAcceptFocus
             | Qt.WindowType.NoDropShadowWindowHint)
        st = self.settings["stacking"]
        if st == "top":
            f |= Qt.WindowType.WindowStaysOnTopHint
        elif st == "below":
            f |= Qt.WindowType.WindowStaysOnBottomHint
        visible = self.isVisible()
        self.setWindowFlags(f)
        self.setWindowTitle("wjtest widget")
        if visible:
            self.show()
            self.excluded = exclude_from_capture(self, self.settings["stacking"])

    def set(self, key: str, value) -> None:
        if key == "corner" and self.settings.get("pos"):
            # A corner of the monitor it's on now (not the first one's).
            here = self.screen_of(*self.settings["pos"])
            i = self.app.screens().index(here) if here in self.app.screens() else 0
            self.settings["screen"] = i
            try:
                wm.save_setting("screen", i)
            except OSError:
                pass
        self.settings[key] = value
        try:
            wm.save_setting(key, value)
        except OSError:
            pass
        if key == "stacking":
            self.apply_flags()
        if key in ("corner", "screen"):
            self.settings["pos"] = []
            try:
                wm.save_setting("pos", None)
            except OSError:
                pass
        self.relayout()

    # ---- data ----------------------------------------------------------------------------------
    def composited(self) -> bool:
        """Whether the desktop shows see-through windows: always on macOS, Windows and Wayland;
        on X11 when a compositing manager owns _NET_WM_CM_S<screen>. Asked again every 10 s
        (one can start later)."""
        now = time.monotonic()
        if now - getattr(self, "_comp_at", -100.0) < 10:
            return self._comp
        self._comp_at = now
        self._comp = True
        if self.app.platformName() == "xcb":
            with contextlib.suppress(OSError, AttributeError, TypeError):
                x = ctypes.CDLL(ctypes.util.find_library("X11") or "libX11.so.6")
                x.XOpenDisplay.restype = ctypes.c_void_p
                x.XOpenDisplay.argtypes = [ctypes.c_char_p]
                x.XInternAtom.restype = ctypes.c_ulong
                x.XInternAtom.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int]
                x.XGetSelectionOwner.restype = ctypes.c_ulong
                x.XGetSelectionOwner.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
                x.XDefaultScreen.argtypes = [ctypes.c_void_p]
                x.XCloseDisplay.argtypes = [ctypes.c_void_p]
                dpy = x.XOpenDisplay(None)
                if dpy:
                    try:
                        atom = x.XInternAtom(dpy, f"_NET_WM_CM_S{x.XDefaultScreen(dpy)}".encode(), 0)
                        self._comp = x.XGetSelectionOwner(dpy, atom) != 0
                    finally:
                        x.XCloseDisplay(dpy)
        return self._comp

    def settings_changed(self) -> bool:
        """config.toml changed by someone else (the tray, the System page, an editor): its
        [widget] taken up now. True when anything of it changed."""
        try:
            m = (wm.config_dir() / "config.toml").stat().st_mtime_ns
        except OSError:
            m = 0
        if m == getattr(self, "_cfg_mtime", None):
            return False
        first = not hasattr(self, "_cfg_mtime")
        self._cfg_mtime = m
        new = wm.load_settings()
        if first or new == self.settings:
            return False
        old = dict(self.settings)
        self.settings.clear()                      # the same dict: the fetcher reads it too
        self.settings.update(new)
        if new["stacking"] != old["stacking"]:
            self.apply_flags()
        if new["lab"] and not old["lab"]:
            self.fetcher.n = 0                     # the lab at the next poll
        return True

    def refresh(self) -> None:
        if self.settings_changed():
            self.relayout()
        latest = self.fetcher.latest
        if latest is None or latest is self.last_latest:
            return
        self.last_latest = latest
        status, markers, sample, err = latest
        self.view = self.smooth(wm.build_view(status, markers, sample, daemon_error=err))
        self.relayout()

    def smooth(self, v: wm.View) -> wm.View:
        """A deploy or check holds its machine step by step, letting go in between: for
        GRACE_S after a test lets go of a machine that still runs, its row keeps the test's line
        (dimmed, as it last was), so the widget doesn't flip between the two looks. By computer
        and machine (two computers may have machines of the same name)."""
        now = time.monotonic()
        rows = list(v.rows)
        keys, owner = [], ""
        for r in rows:
            if r.kind == "node":
                owner = r.text
            keys.append(f"{owner}|{r.text}")
        for n, r in enumerate(rows):
            if r.kind == "test":
                self.recent[keys[n]] = (r, now)
        held = False
        for key, (r, t) in list(self.recent.items()):
            if now - t > GRACE_S:
                del self.recent[key]
                continue
            if any(x.kind == "test" and keys[n] == key for n, x in enumerate(rows)):
                continue
            i = next((n for n, x in enumerate(rows) if x.kind == "instance" and keys[n] == key
                      and x.extra.get("live", True)), None)
            if i is None:
                continue                            # not running any more: that test is over
            cur = rows[i]
            rows[i] = dataclasses.replace(r, busy=False, right=cur.right,
                                          extra={**r.extra, "ended": True, "since": cur.extra.get("since", ""),
                                                 "tag": cur.extra.get("tag", r.extra.get("tag"))})
            held = held or key.startswith("this machine|")
        return dataclasses.replace(v, rows=rows, state="testing" if held and v.state != "testing" else v.state)

    def tick(self) -> None:
        if not self.view or not self.isVisible() or self.dotted:
            return
        busy = any((r.kind == "test" and r.busy) or (r.kind == "agent" and r.extra.get("asking")) for r in self.view.rows)
        if busy:
            self.anim = (self.anim + 0.04) % 1.0
        # The running lights breathe (as the web UI's): repainted while there are any.
        if busy or any((r.kind == "instance" and r.extra.get("live", True)) or (r.kind == "node" and r.dot == "live")
                       or r.kind == "test" for r in self.view.rows):
            self.update()

    def live_dot(self, p: QPainter, cx: float, cy: float) -> None:
        """A running light: a teal dot with a ring that swells and fades every 1.8 s."""
        col = QColor(self.c["dot"]["live"])
        t = (time.monotonic() % 1.8) / 1.8
        grow = min(t / 0.7, 1.0)
        halo = QColor(col)
        halo.setAlphaF(0.55 * (1 - grow))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(halo)
        r = 4 + 5 * grow
        p.drawEllipse(QPointF(cx, cy), r, r)
        col.setAlphaF(1.0 if t > 0.7 else 0.75 + 0.25 * (1 - grow))
        p.setBrush(col)
        p.drawEllipse(QPointF(cx, cy), 4, 4)

    def under_test(self) -> str:
        """"" when the desktop is free; else hide or dot (or show)."""
        if not self.view or not self.view.desktop_busy:
            return ""
        return wm.during_tests(self.settings)

    def mode(self) -> str:
        m = self.settings["mode"]
        if m != "auto" or not self.view:
            return m if m != "auto" else "full"
        # Automatic: the whole tree while something is on any computer (or one is down); else
        # only the computers, a line each.
        v = self.view
        busy = any(r.extra.get("depth") for r in v.rows)
        down = any(r.kind == "node" and r.dot == "down" for r in v.rows)
        return "full" if busy or down or v.state in ("testing", "busy") else "idle"

    def shown_rows(self) -> list:
        """The rows of the mode: idle, the computers' entries only (no tree under them)."""
        if not self.view:
            return []
        if self.mode() == "idle":
            return [r for r in self.view.rows if r.kind == "node"]
        return [r for r in self.view.rows if self.settings["lab"] or r.extra.get("this") or
                not self._in_lab(r)]

    def _in_lab(self, row) -> bool:
        """Whether a row belongs to another computer of the lab (Show the lab off: left out)."""
        owner = None
        for r in self.view.rows:
            if r.kind == "node":
                owner = r
            if r is row:
                return owner is not None and not owner.extra.get("this")
        return False

    def row_height(self, r, mode: str) -> int:
        lh, sh = self.fm.height(), self.sfm.height()
        if r.kind == "test":
            return lh + 4 + ((sh + 6) if mode == "full" else 0)
        if r.kind == "line":
            return sh + 4
        if r.kind == "node":
            return lh + 6
        return lh + 4

    # ---- layout --------------------------------------------------------------------------------
    def rows_height(self) -> int:
        lh = self.fm.height()
        if not self.view:
            return lh + 16
        mode = self.mode()
        rows = self.shown_rows()
        h = 10 + lh + 6                            # the header
        h += sum(self.row_height(r, mode) for r in rows)
        h += 9 * sum(1 for k, r in enumerate(rows) if r.kind == "node" and k)    # between computers
        return h + 8

    def default_width(self) -> int:
        return max(WIDTH, self.fm.horizontalAdvance("M") * 34)

    def min_width(self) -> int:
        return max(240, self.fm.horizontalAdvance("M") * 20)

    def relayout(self) -> None:
        how = self.under_test()
        if how == "hide":
            if self.isVisible():
                self.hide()
            return
        self.dotted = how == "dot"
        if self.dotted:
            if self.size().width() != 22 or self.size().height() != 22:
                self.resize(22, 22)
        self.place()
        if not self.isVisible():
            self.show()
            self.excluded = exclude_from_capture(self, self.settings["stacking"])
        self.setToolTip(f"wjtest: {self.view.desktop_by or 'a test'} uses this desktop" if self.dotted else "")
        self.update()

    def screen_geometry(self):
        screens = self.app.screens()
        i = self.settings.get("screen") or 0
        s = screens[i] if 0 <= i < len(screens) else self.app.primaryScreen()
        return s.availableGeometry()

    def screen_of(self, x: int, y: int):
        """The screen a saved position is on (where the widget's top-left quarter is), else the
        nearest one (a monitor unplugged or moved since: it comes back onto one that's there)."""
        w, h = max(self.width(), 40), max(self.height(), 20)
        for px, py in ((x + w // 4, y + h // 4), (x, y), (x + w // 2, y + h // 2)):
            s = self.app.screenAt(QPoint(px, py))
            if s is not None:
                return s

        def dist(s):
            g = s.geometry()
            dx = max(g.left() - x, 0, x - (g.left() + g.width()))
            dy = max(g.top() - y, 0, y - (g.top() + g.height()))
            return dx * dx + dy * dy
        return min(self.app.screens(), key=dist, default=self.app.primaryScreen())

    def place(self) -> None:
        """Where it goes and how big, from where it was dropped (or its corner), its screen's
        usable area and how tall its content is: wm.place_vertical and wm.place_horizontal."""
        if self.drag is not None or self.sizing is not None:
            return                                 # being dragged or resized: where the mouse puts it
        pos = self.settings.get("pos")
        if self.dotted:
            self.place_dot(pos)
            return
        width = max(self.min_width(), self.settings.get("width") or self.default_width())
        needed = self.rows_height()
        if pos and not wm.WAYLAND:
            g = self.screen_of(*pos).availableGeometry()
            drop_top, drop_h = pos[1], self.settings.get("drop_h") or 0
            x = pos[0]
        else:
            g = self.screen_geometry()
            c = self.settings["corner"]
            m = wm.MARGIN
            x = g.left() + m if c.endswith("left") else g.left() + g.width() - width - m
            # A corner: a drop of no height at that edge's margin (the same rule grows it away).
            drop_top, drop_h = (g.top() + m, 0) if c.startswith("top") else (g.top() + g.height() - m, 0)
        y, h = wm.place_vertical(drop_top, drop_h, g.top(), g.height(), needed)
        x, w = wm.place_horizontal(x, width, g.left(), g.width())
        if self.geometry() != QRect(x, y, w, h):
            self.setGeometry(x, y, w, h)

    def place_dot(self, pos) -> None:
        """The dot (a test uses this desktop): the corner of its screen nearest where it was."""
        if pos and not wm.WAYLAND:
            g = self.screen_of(*pos).availableGeometry()
            w = self.settings.get("width") or self.default_width()
            left = pos[0] + w // 2 < g.left() + g.width() // 2
            top = pos[1] < g.top() + g.height() // 2
            x = g.left() + 12 if left else g.left() + g.width() - self.width() - 12
            y = g.top() + 12 if top else g.top() + g.height() - self.height() - 12
            self.move(x, y)
            return
        g = self.screen_geometry()
        m = 12
        c = self.settings["corner"]
        x = g.left() + m if c.endswith("left") else g.left() + g.width() - self.width() - m
        y = g.top() + m if c.startswith("top") else g.top() + g.height() - self.height() - m
        self.move(x, y)

    # ---- painting ------------------------------------------------------------------------------
    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        self.c = c = palette(self.app, self.settings["theme"])
        v = self.view
        state = v.state if v else "offline"
        if self.dotted:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(self.c["state"]["testing"]))
            p.drawEllipse(QRectF(3, 3, 16, 16))
            return
        bg = QColor(c["bg"])
        # No compositor (an X11 desktop without one, as a Raspberry Pi's openbox): no see-through
        # pixels, so rounded corners would show black. Square and solid there instead.
        clear = self.composited()
        bg.setAlphaF(self.settings["opacity"] if clear else 1.0)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(bg)
        p.drawRoundedRect(QRectF(0, 0, self.width(), self.height()), 10 if clear else 0, 10 if clear else 0)
        W = self.width()
        pad = 12
        lh, sh = self.fm.height(), self.sfm.height()
        y = 10
        # The header: this computer, its state.
        p.setFont(self.font())
        p.setPen(QColor(self.c["fg"]))
        title = f"wjtest · {v.title}" if v else "wjtest"
        mode = self.mode()
        right = (v.summary if mode == "idle" else {"busy": "in use"}.get(state, state) + (f" · {v.where}" if v.where else "")) \
            if v else "starting…"
        rw = self.fm.horizontalAdvance(right) + 18
        p.drawText(QRectF(pad, y, W - 2 * pad - rw, lh), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                   self.fm.elidedText(title, Qt.TextElideMode.ElideRight, int(W - 2 * pad - rw)))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(c["state"].get(state, "#888888")))
        p.drawEllipse(QRectF(W - pad - rw, y + lh / 2 - 4, 8, 8))
        p.setPen(QColor(self.c["dim"] if mode == "idle" else self.c["fg"]))
        p.drawText(QRectF(W - pad - rw + 14, y, rw - 14, lh), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                   self.fm.elidedText(right, Qt.TextElideMode.ElideRight, rw - 14))
        y += lh + 6
        if not v:
            return
        rows = self.shown_rows()
        parent_y = None                            # where the tree's line starts: the computer's dot
        bottom = self.height() - 8
        for k, r in enumerate(rows):
            depth = r.extra.get("depth", 0)
            # Taller than its screen allows (place): the rows that fit, with room left for a
            # line saying how many more (it opens wjtest, which shows them all).
            if y + self.row_height(r, mode) + (sh + 4 if k < len(rows) - 1 else 0) > bottom:
                p.setFont(self.small)
                p.setPen(QColor(self.c["dim"]))
                more = QRectF(pad, bottom - sh, W - 2 * pad, sh)
                p.drawText(more, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, f"+{len(rows) - k} more")
                break
            if r.kind == "node":
                if k:                              # a faint rule between two computers
                    y += 4
                    p.setPen(QPen(QColor(self.c["track"]), 1))
                    p.drawLine(QPointF(pad, y), QPointF(W - pad, y))
                    y += 5
                parent_y = y + self.fm.height() / 2 + 5      # under the computer's dot
                y = self.paint_node(p, r, y, W, pad)
                continue
            ind = 18 if depth else 0
            h = self.row_height(r, mode)
            if depth and parent_y is not None:
                # The tree: from the computer's dot down, and across to this row.
                cy = y + (self.fm.height() if r.kind in ("test", "instance") else h) / 2
                tree = QColor(self.c["dim"])
                tree.setAlphaF(0.4)
                p.setPen(QPen(tree, 1))
                p.drawLine(QPointF(pad + 4.5, parent_y), QPointF(pad + 4.5, cy))
                p.drawLine(QPointF(pad + 4.5, cy), QPointF(pad + ind - 2, cy))
                parent_y = cy
            p.save()
            p.translate(ind, 0)
            Wi = W - ind
            if r.kind == "test":
                y = self.paint_test(p, r, y, Wi, pad, mode)
            elif r.kind == "instance":
                y = self.paint_instance(p, r, y, Wi, pad)
            elif r.kind == "agent":
                y = self.paint_agent(p, r, y, Wi, pad)
            elif r.kind == "line":
                p.setFont(self.small)
                p.setPen(QColor(self.c["dim"]))
                t = r.text + (f"  {r.extra['since']}" if r.extra.get("since") else "")
                p.drawText(QRectF(pad, y, Wi - 2 * pad, sh), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                           self.sfm.elidedText(t, Qt.TextElideMode.ElideRight, Wi - 2 * pad))
                y += sh + 4
            p.restore()

    def paint_test(self, p: QPainter, r: wm.Row, y: float, W: int, pad: int, mode: str) -> float:
        """A machine being tested: the same running line as when nothing tests it, then the
        test's (its label, a progress bar, its status). Compact: the label in the running line."""
        sh = self.sfm.height()
        ended = bool(r.extra.get("ended"))          # between two steps (Widget.smooth): dimmed
        y = self.paint_instance(p, r, y, W, pad, tag=r.extra["label"] if mode != "full" else None)
        if mode == "full":
            x0 = pad + 16
            avail = W - pad - x0
            lw = int(avail * 0.36)
            bw = int(avail * 0.26)
            label = r.extra["label"] + (f" · {r.extra['by']}" if r.extra.get("by") and r.extra["by"] != r.right.split("@")[0] else "")
            p.setFont(self.small)
            tc = QColor(self.c["state"]["testing"])
            if ended:
                tc.setAlphaF(0.55)
            p.setPen(tc)
            p.drawText(QRectF(x0, y, lw, sh), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                       self.sfm.elidedText(label, Qt.TextElideMode.ElideRight, lw - 6))
            bx = x0 + lw
            bar = QRectF(bx, y + sh / 2 - 3, bw, 6)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(self.c["track"]))
            p.drawRoundedRect(bar, 3, 3)
            fill = QColor(self.c["state"]["testing"])
            if ended:
                fill.setAlphaF(0.45)
            p.setBrush(fill)
            if r.progress is not None:
                p.drawRoundedRect(QRectF(bar.x(), bar.y(), bw * r.progress / 100, 6), 3, 3)
            elif not ended:
                seg = bw * 0.25
                x = bar.x() + (bw + seg) * self.anim - seg
                clip = QPainterPath()
                clip.addRoundedRect(bar, 3, 3)
                p.save()
                p.setClipPath(clip)
                p.drawRect(QRectF(x, bar.y(), seg, 6))
                p.restore()
            p.setPen(QColor(self.c["dim"]))
            text = (f"{r.progress:.0f}%  " if r.progress is not None else "") + r.status
            sx = bx + bw + 8
            p.drawText(QRectF(sx, y, W - pad - sx, sh), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                       self.sfm.elidedText(text, Qt.TextElideMode.ElideRight, int(W - pad - sx)))
            y += sh + 6
        return y

    def paint_instance(self, p: QPainter, r: wm.Row, y: float, W: int, pad: int, tag: str | None = None) -> float:
        """A machine running here: its light, its name, what it is (running, kept, physical; or
        what tests it, compact), who has it and since when. The first line of a test's row too."""
        lh = self.fm.height()
        if r.extra.get("live", True):
            self.live_dot(p, pad + 4, y + lh / 2)
        else:
            # Leased but not running yet (starting), or waiting its turn: a faint ring, no light.
            ring = QColor(self.c["dim"])
            ring.setAlphaF(0.7)
            p.setPen(QPen(ring, 1.3))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawEllipse(QPointF(pad + 4, y + lh / 2), 3.5, 3.5)
        p.setFont(self.font())
        who = r.right + (f"  {r.extra['since']}" if r.extra.get("since") else "")
        ww = self.fm.horizontalAdvance(who) + 8
        testing = tag is not None
        tag = tag if testing else r.extra.get("tag") or "running"
        tw = min(self.sfm.horizontalAdvance(tag) + 10, int(W * 0.34))
        nx = pad + 16
        name_w = int(W - pad - ww - tw - nx)
        p.setPen(QColor(self.c["fg"]))
        p.drawText(QRectF(nx, y, name_w, lh), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                   self.fm.elidedText(r.text, Qt.TextElideMode.ElideMiddle, name_w))
        used = min(self.fm.horizontalAdvance(r.text), name_w)
        p.setFont(self.small)
        p.setPen(QColor(self.c["state"]["testing"] if testing else self.c["dot"]["live"] if r.extra.get("live", True)
                        else self.c["dim"]))
        p.drawText(QRectF(nx + used + 8, y, tw, lh), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                   self.sfm.elidedText(tag, Qt.TextElideMode.ElideRight, tw))
        p.setFont(self.font())
        p.setPen(QColor(self.c["dim"]))
        p.drawText(QRectF(W - pad - ww, y, ww, lh), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, who)
        return y + lh + 4

    def paint_agent(self, p: QPainter, r: wm.Row, y: float, W: int, pad: int) -> float:
        """An AI agent active here: an AI chip (pink and pulsing while it asks the user), its
        name, what it has or asks, when it last used a screen."""
        lh = self.fm.height()
        asking = r.extra.get("asking")
        p.setFont(self.small)
        cw = self.sfm.horizontalAdvance("AI") + 8
        chip = QRectF(pad, y + (lh - self.sfm.height()) / 2, cw, self.sfm.height())
        if asking:
            fill = QColor(ASKING)
            fill.setAlphaF(0.55 + 0.45 * abs(1 - 2 * self.anim))     # a pulse, with the bars' clock
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(fill)
            p.drawRoundedRect(chip, 4, 4)
            p.setPen(QColor("#ffffff"))
        else:
            p.setPen(QPen(QColor(self.c["dim"]), 1))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(chip, 4, 4)
        p.drawText(chip, Qt.AlignmentFlag.AlignCenter, "AI")
        p.setFont(self.font())
        who = r.right
        ww = self.fm.horizontalAdvance(who) + 8 if who else 0
        nx = pad + cw + 6
        p.setPen(QColor(self.c["fg"]))
        name_w = min(self.fm.horizontalAdvance(r.text) + 4, int((W - nx - pad - ww) * 0.45))
        p.drawText(QRectF(nx, y, name_w, lh), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                   self.fm.elidedText(r.text, Qt.TextElideMode.ElideRight, name_w))
        p.setFont(self.small)
        tx = nx + name_w + 8
        tw = int(W - pad - ww - tx)
        p.setPen(QColor(ASKING if asking else self.c["dim"]))
        p.drawText(QRectF(tx, y, tw, lh), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                   self.sfm.elidedText(r.extra.get("tag", ""), Qt.TextElideMode.ElideRight, tw))
        p.setFont(self.font())
        if who:
            p.setPen(QColor(self.c["dim"]))
            p.drawText(QRectF(W - pad - ww, y, ww, lh), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, who)
        return y + lh + 4

    def paint_node(self, p: QPainter, r: wm.Row, y: float, W: int, pad: int) -> float:
        lh = self.fm.height()
        if r.dot == "live":
            self.live_dot(p, pad + 4, y + lh / 2)
        else:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(self.c["dot"].get(r.dot, "#888888")))
            p.drawEllipse(QRectF(pad, y + lh / 2 - 4, 8, 8))
        bold = QFont(self.font())
        bold.setWeight(QFont.Weight.DemiBold)
        p.setFont(bold)
        nw = int((W - 2 * pad) * 0.30)
        p.setPen(QColor(self.c["fg"]))
        p.drawText(QRectF(pad + 14, y, nw, lh), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                   QFontMetrics(bold).elidedText(r.text, Qt.TextElideMode.ElideRight, nw))
        p.setFont(self.font())
        rw = self.fm.horizontalAdvance(r.right) + 4 if r.right else 0
        p.setPen(QColor(self.c["dim"]))
        if r.right:
            p.drawText(QRectF(W - pad - rw, y, rw, lh), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                       r.right)
        sx = pad + 18 + nw
        room = W - pad - rw - sx - 8
        if len(r.history) > 1 and room > 30:
            # Its CPU over the last minutes, where a word for its state would be.
            self.sparkline(p, r.history, sx, y + 3, min(90, room), lh - 6)
        else:
            p.setPen(QColor(self.c["fg"] if r.dot == "testing" else self.c["dim"]))
            p.drawText(QRectF(sx, y, room + 2, lh), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                       self.fm.elidedText(r.status, Qt.TextElideMode.ElideRight, int(room + 2)))
        return y + lh + 6

    def sparkline(self, p: QPainter, hist: list, x: float, y: float, w: float, h: float) -> None:
        """A line of CPU percentages (0-100), borderless, in the box x, y, w, h."""
        hist = hist[-40:]
        n = max(len(hist) - 1, 1)
        path = QPainterPath()
        for i, c in enumerate(hist):
            px = x + w * i / n
            py = y + h - h * max(0.0, min(100.0, c)) / 100
            path.moveTo(px, py) if i == 0 else path.lineTo(px, py)
        p.setPen(QPen(QColor(self.c["bar"]), 1.5))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(path)

    # ---- the mouse -------------------------------------------------------------------------------
    @staticmethod
    def _gpos(e) -> QPoint:
        return e.globalPosition().toPoint() if hasattr(e, "globalPosition") else e.globalPos()

    @staticmethod
    def _lpos(e) -> QPointF:
        return e.position() if hasattr(e, "position") else QPointF(e.pos())

    EDGE = 6                                       # px at its left and right edges that resize it

    def edge_at(self, x: float) -> str:
        if self.dotted:
            return ""
        return "left" if x < self.EDGE else "right" if x > self.width() - self.EDGE else ""

    def mousePressEvent(self, e) -> None:
        if e.button() == Qt.MouseButton.LeftButton:
            edge = self.edge_at(self._lpos(e).x())
            if edge:
                self.sizing = (edge, self._gpos(e).x(), self.geometry())
                return
            self.drag = self._gpos(e) - self.frameGeometry().topLeft()
            self.moved = False
        elif e.button() == Qt.MouseButton.RightButton:
            self.menu().exec(self._gpos(e))

    def mouseMoveEvent(self, e) -> None:
        if self.sizing is not None and e.buttons() & Qt.MouseButton.LeftButton:
            # Wider or narrower by the edge held: the other edge stays, within its screen.
            edge, x0, g0 = self.sizing
            area = (self.screen() or self.app.primaryScreen()).availableGeometry()
            dx = self._gpos(e).x() - x0
            if edge == "right":
                w = max(self.min_width(), min(g0.width() + dx, area.right() + 1 - g0.left()))
                self.setGeometry(g0.left(), g0.top(), w, g0.height())
            else:
                w = max(self.min_width(), min(g0.width() - dx, g0.right() + 1 - area.left()))
                self.setGeometry(g0.right() + 1 - w, g0.top(), w, g0.height())
            return
        if self.drag is None:
            # The resize cursor over its side edges.
            edge = self.edge_at(self._lpos(e).x())
            want = Qt.CursorShape.SizeHorCursor if edge else Qt.CursorShape.ArrowCursor
            if self.cursor().shape() != want:
                self.setCursor(want)
        if self.drag is not None and e.buttons() & Qt.MouseButton.LeftButton and not self.dotted:
            to = self._gpos(e) - self.drag
            if (to - self.pos()).manhattanLength() > 3 or self.moved:
                self.moved = True
                self.move(to)

    def keep(self, **values) -> None:
        for k, v in values.items():
            self.settings[k] = v
            try:
                wm.save_setting(k, v)
            except OSError:
                pass

    def mouseReleaseEvent(self, e) -> None:
        if e.button() != Qt.MouseButton.LeftButton:
            return
        if self.sizing is not None:
            # Its new width, and its side: where it was dropped moves with the edge held.
            self.sizing = None
            pos = self.settings.get("pos")
            self.keep(width=self.width(), **({"pos": [self.x(), pos[1]]} if pos else {}))
            self.relayout()
            return
        if self.drag is None:
            return
        self.drag = None
        if self.moved:
            # Where it was dropped, and how tall it was then: what it stays anchored to (place).
            self.keep(pos=[self.x(), self.y()], drop_h=self.height())
            self.relayout()                        # kept on the screen it was dropped on
        # A click alone does nothing: the page opens from its menu (a right click), Open wjtest.

    def open_ui(self, page: str = "") -> None:
        url = self.fetcher.daemon_src.ui_url(page)
        if url:
            webbrowser.open(url)

    def menu(self) -> QMenu:
        m = QMenu(self)
        if self.fetcher.daemon_src.has_ui():
            a = m.addAction("Open wjtest")
            a.triggered.connect(lambda: self.open_ui())
            m.addSeparator()

        def choice(title: str, key: str, options: list[tuple[str, object]]) -> None:
            sub = m.addMenu(title)
            g = QActionGroup(sub)
            for label, value in options:
                a = QAction(label, sub)
                a.setCheckable(True)
                a.setChecked(self.settings.get(key) == value)
                a.triggered.connect(lambda _=False, v=value: self.set(key, v))
                g.addAction(a)
                sub.addAction(a)

        choice("Stacking", "stacking", [("Always on top", "top"), ("Normal", "normal"),
                                        ("Below windows", "below")])
        choice("Corner", "corner", [("Top right", "top-right"), ("Top left", "top-left"),
                                    ("Bottom right", "bottom-right"), ("Bottom left", "bottom-left")])
        screens = self.app.screens()
        if len(screens) > 1:
            choice("Screen", "screen", [(f"{i + 1}: {s.name()}", i) for i, s in enumerate(screens)])
        choice("Size", "mode", [("Automatic (one line when idle)", "auto"), ("Full", "full"),
                                ("Compact", "compact")])
        choice("Theme", "theme", [("Automatic (as the desktop)", "auto"), ("Light", "light"), ("Dark", "dark")])
        choice("Opacity", "opacity", [("100%", 1.0), ("90%", 0.9), ("75%", 0.75), ("50%", 0.5)])
        excl = wm.capture_exclusion()
        choice("While a test uses this desktop", "during_tests",
               [(f"Automatic ({'a dot' if excl else 'hide'})", "auto"), ("Hide", "hide"),
                ("A dot" + ("" if excl else " (shows in screenshots)"), "dot"),
                ("Stay" + ("" if excl else " (shows in screenshots)"), "show")])
        lab = QAction("Show the lab", m)
        lab.setCheckable(True)
        lab.setChecked(self.settings["lab"])
        lab.triggered.connect(lambda on: self.set("lab", bool(on)))
        m.addAction(lab)
        if self.settings.get("width"):
            # Dragged wider or narrower (its side edges): back to its own width.
            dw = m.addAction("Default width")
            dw.triggered.connect(lambda: self.set("width", 0))
        m.addSeparator()
        q = m.addAction("Quit widget")
        q.triggered.connect(self.app.quit)
        return m


def main() -> int:
    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    app.setApplicationName("wjtest-widget")
    mac_accessory()
    lock_dir = wm.home() if wm.home().exists() else Path.home()
    lock = QLockFile(str(lock_dir / f"widget-{os.getuid() if hasattr(os, 'getuid') else 0}.lock"))
    lock.setStaleLockTime(0)
    if not lock.tryLock(100):
        print("wjtest widget: already running", file=sys.stderr)
        return 0
    w = Widget(app)
    w.relayout()
    rc = app.exec()
    lock.unlock()
    return rc


if __name__ == "__main__":
    sys.exit(main())
