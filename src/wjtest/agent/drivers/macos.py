"""macOS driver: the window system's view through CoreGraphics' window list, windows changed
through the Accessibility API (AXUIElement), input through CGEvent, screenshots with
screencapture (ctypes and the system's tools only). Runs in the desktop
session it checks. Its Python needs Screen Recording (window titles, screenshots) and
Accessibility (moving, resizing, focusing), which wjtest's macOS images grant it
(recipes/setup/macos-tcc.sh); on a Mac of one's own they're given once in System Settings.

Window ids are CGWindowIDs. Coordinates are in pixels, top-left origin, as screenshots are:
the driver scales the window system's points by the display's backing scale.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import os
import platform
import subprocess
import tempfile
import time
from ctypes import c_bool, c_double, c_int, c_int32, c_int64, c_long, c_uint32, c_void_p

from image import Image, Rect

cf = ctypes.CDLL(ctypes.util.find_library("CoreFoundation"))
cg = ctypes.CDLL(ctypes.util.find_library("CoreGraphics"))
ax = ctypes.CDLL(ctypes.util.find_library("ApplicationServices"))


class CGPoint(ctypes.Structure):
    _fields_ = [("x", c_double), ("y", c_double)]


class CGSize(ctypes.Structure):
    _fields_ = [("width", c_double), ("height", c_double)]


class CGRect(ctypes.Structure):
    _fields_ = [("origin", CGPoint), ("size", CGSize)]


# ---- CoreFoundation ---------------------------------------------------------------------------
kCFStringEncodingUTF8 = 0x08000100
kCFNumberSInt64Type = 4
kCFNumberDoubleType = 13
cf.CFStringCreateWithCString.restype = c_void_p
cf.CFStringCreateWithCString.argtypes = [c_void_p, ctypes.c_char_p, c_uint32]
cf.CFStringGetCString.argtypes = [c_void_p, ctypes.c_char_p, c_long, c_uint32]
cf.CFStringGetCString.restype = c_bool
cf.CFStringGetLength.argtypes = [c_void_p]
cf.CFStringGetLength.restype = c_long
cf.CFArrayGetCount.argtypes = [c_void_p]
cf.CFArrayGetCount.restype = c_long
cf.CFArrayGetValueAtIndex.argtypes = [c_void_p, c_long]
cf.CFArrayGetValueAtIndex.restype = c_void_p
cf.CFDictionaryGetValue.argtypes = [c_void_p, c_void_p]
cf.CFDictionaryGetValue.restype = c_void_p
cf.CFNumberGetValue.argtypes = [c_void_p, c_int, c_void_p]
cf.CFNumberGetValue.restype = c_bool
cf.CFRelease.argtypes = [c_void_p]
cf.CFGetTypeID.argtypes = [c_void_p]
cf.CFGetTypeID.restype = c_long
cf.CFStringGetTypeID.restype = c_long
cf.CFBooleanGetValue.argtypes = [c_void_p]
cf.CFBooleanGetValue.restype = c_bool
kCFBooleanTrue = c_void_p.in_dll(cf, "kCFBooleanTrue")
kCFBooleanFalse = c_void_p.in_dll(cf, "kCFBooleanFalse")

_strings: dict[str, int] = {}


def S(text: str) -> int:
    """A CFString (kept for the process's life: the keys and attribute names it uses)."""
    if text not in _strings:
        _strings[text] = cf.CFStringCreateWithCString(None, text.encode(), kCFStringEncodingUTF8)
    return _strings[text]


def py_str(ref) -> str:
    if not ref or cf.CFGetTypeID(ref) != cf.CFStringGetTypeID():
        return ""
    n = cf.CFStringGetLength(ref) * 4 + 1
    buf = ctypes.create_string_buffer(n)
    return buf.value.decode("utf-8", "replace") if cf.CFStringGetCString(ref, buf, n, kCFStringEncodingUTF8) else ""


def py_num(ref, kind=kCFNumberSInt64Type) -> float:
    if not ref:
        return 0
    v = c_int64() if kind == kCFNumberSInt64Type else c_double()
    cf.CFNumberGetValue(ref, kind, ctypes.byref(v))
    return v.value


# ---- CoreGraphics -----------------------------------------------------------------------------
kCGWindowListOptionOnScreenOnly = 1
kCGWindowListExcludeDesktopElements = 16
kCGNullWindowID = 0
cg.CGWindowListCopyWindowInfo.argtypes = [c_uint32, c_uint32]
cg.CGWindowListCopyWindowInfo.restype = c_void_p
cg.CGRectMakeWithDictionaryRepresentation.argtypes = [c_void_p, ctypes.POINTER(CGRect)]
cg.CGRectMakeWithDictionaryRepresentation.restype = c_bool
cg.CGMainDisplayID.restype = c_uint32
cg.CGDisplayBounds.argtypes = [c_uint32]
cg.CGDisplayBounds.restype = CGRect
cg.CGDisplayPixelsWide.argtypes = [c_uint32]
cg.CGDisplayPixelsWide.restype = ctypes.c_size_t
cg.CGEventCreateMouseEvent.argtypes = [c_void_p, c_uint32, CGPoint, c_uint32]
cg.CGEventCreateMouseEvent.restype = c_void_p
cg.CGEventPost.argtypes = [c_uint32, c_void_p]
cg.CGWarpMouseCursorPosition.argtypes = [CGPoint]
kCGEventLeftMouseDown, kCGEventLeftMouseUp, kCGEventMouseMoved, kCGEventLeftMouseDragged = 1, 2, 5, 6
# Each button's (down, up, CGMouseButton), in click()'s order: left, middle (an "other"), right.
MOUSE_BUTTONS = ((1, 2, 0), (25, 26, 2), (3, 4, 1))
kCGHIDEventTap = 0

# ---- Accessibility ------------------------------------------------------------------------------
ax.AXUIElementCreateApplication.argtypes = [c_int32]
ax.AXUIElementCreateApplication.restype = c_void_p
ax.AXUIElementCreateSystemWide.restype = c_void_p
ax.AXUIElementCopyAttributeValue.argtypes = [c_void_p, c_void_p, ctypes.POINTER(c_void_p)]
ax.AXUIElementCopyAttributeValue.restype = c_int32
ax.AXUIElementSetAttributeValue.argtypes = [c_void_p, c_void_p, c_void_p]
ax.AXUIElementSetAttributeValue.restype = c_int32
ax.AXUIElementPerformAction.argtypes = [c_void_p, c_void_p]
ax.AXUIElementPerformAction.restype = c_int32
ax.AXValueCreate.argtypes = [c_uint32, c_void_p]
ax.AXValueCreate.restype = c_void_p
ax.AXValueGetValue.argtypes = [c_void_p, c_uint32, c_void_p]
ax.AXValueGetValue.restype = c_bool
ax.AXIsProcessTrusted.restype = c_bool
kAXValueCGPointType, kAXValueCGSizeType = 1, 2
# The window number of an AX window: private, but what every window manager tool uses.
_AXUIElementGetWindow = ax._AXUIElementGetWindow
_AXUIElementGetWindow.argtypes = [c_void_p, ctypes.POINTER(c_uint32)]
_AXUIElementGetWindow.restype = c_int32

TITLE_BAR = 28          # a standard macOS title bar, in points


def visible_frame_pt():
    """The main screen less the menu bar and the Dock (NSScreen's visibleFrame), in points with
    the origin top-left as Quartz has it; None when AppKit can't be asked."""
    try:
        objc = ctypes.CDLL(ctypes.util.find_library("objc"))
        ctypes.CDLL(ctypes.util.find_library("AppKit"))            # NSScreen's class, loaded
        objc.objc_getClass.restype = c_void_p
        objc.objc_getClass.argtypes = [ctypes.c_char_p]
        objc.sel_registerName.restype = c_void_p
        objc.sel_registerName.argtypes = [ctypes.c_char_p]
        send = ctypes.CFUNCTYPE(c_void_p, c_void_p, c_void_p)(("objc_msgSend", objc))
        screen = send(objc.objc_getClass(b"NSScreen"), objc.sel_registerName(b"mainScreen"))
        if not screen:
            return None
        # A struct back: objc_msgSend on arm64; objc_msgSend_stret for one this big on x86_64.
        name = "objc_msgSend" if platform.machine() == "arm64" else "objc_msgSend_stret"
        frame_of = ctypes.CFUNCTYPE(CGRect, c_void_p, c_void_p)((name, objc))
        full = frame_of(screen, objc.sel_registerName(b"frame"))
        vis = frame_of(screen, objc.sel_registerName(b"visibleFrame"))
    except (OSError, AttributeError, TypeError):
        return None
    # Cocoa's origin is bottom-left.
    top = full.size.height - (vis.origin.y + vis.size.height)
    return Rect(round(vis.origin.x), round(top), round(vis.size.width), round(vis.size.height))


def _attr(el, name: str):
    out = c_void_p()
    if ax.AXUIElementCopyAttributeValue(el, S(name), ctypes.byref(out)) != 0:
        return None
    return out.value


class MacDriver:
    name = "macos"

    def __init__(self):
        did = cg.CGMainDisplayID()
        b = cg.CGDisplayBounds(did)
        self.scale = (cg.CGDisplayPixelsWide(did) / b.size.width) if b.size.width else 1.0
        self.screen_pt = Rect(0, 0, int(b.size.width), int(b.size.height))
        self._fs_before: dict[int, Rect] = {}
        self._max_before: dict[int, Rect] = {}   # set_maximized: the frame to go back to (points)

    def describe(self) -> str:
        trusted = "" if ax.AXIsProcessTrusted() else " (no Accessibility permission)"
        return f"macOS {platform.mac_ver()[0]}, Quartz{trusted}"

    # ---- points and pixels --------------------------------------------------------------------
    def _px(self, r: CGRect) -> Rect:
        s = self.scale
        return Rect(round(r.origin.x * s), round(r.origin.y * s), round(r.size.width * s), round(r.size.height * s))

    def _pt(self, v: float) -> float:
        return v / self.scale

    # ---- the window list -------------------------------------------------------------------------
    def _windows(self) -> list[dict]:
        """On-screen app windows (layer 0), front to back: id, pid, owner, title, bounds."""
        arr = cg.CGWindowListCopyWindowInfo(kCGWindowListOptionOnScreenOnly | kCGWindowListExcludeDesktopElements,
                                            kCGNullWindowID)
        out = []
        if not arr:
            return out
        try:
            for i in range(cf.CFArrayGetCount(arr)):
                d = cf.CFArrayGetValueAtIndex(arr, i)
                if py_num(cf.CFDictionaryGetValue(d, S("kCGWindowLayer"))) != 0:
                    continue
                r = CGRect()
                cg.CGRectMakeWithDictionaryRepresentation(cf.CFDictionaryGetValue(d, S("kCGWindowBounds")), ctypes.byref(r))
                out.append({"id": int(py_num(cf.CFDictionaryGetValue(d, S("kCGWindowNumber")))),
                            "pid": int(py_num(cf.CFDictionaryGetValue(d, S("kCGWindowOwnerPID")))),
                            "owner": py_str(cf.CFDictionaryGetValue(d, S("kCGWindowOwnerName"))),
                            "title": py_str(cf.CFDictionaryGetValue(d, S("kCGWindowName"))),
                            "bounds": r})
        finally:
            cf.CFRelease(arr)
        return out

    def _info(self, wid: int) -> dict | None:
        return next((w for w in self._windows() if w["id"] == wid), None)

    def _ax_window(self, wid: int):
        """The window's AXUIElement (through its app's window list)."""
        w = self._info(wid)
        if not w:
            return None
        app = ax.AXUIElementCreateApplication(w["pid"])
        wins = _attr(app, "AXWindows")
        if not wins:
            return None
        for i in range(cf.CFArrayGetCount(wins)):
            el = cf.CFArrayGetValueAtIndex(wins, i)
            n = c_uint32()
            if _AXUIElementGetWindow(el, ctypes.byref(n)) == 0 and n.value == wid:
                return el
        return None

    # ---- windows ------------------------------------------------------------------------------
    def active_window(self) -> int:
        app = _attr(ax.AXUIElementCreateSystemWide(), "AXFocusedApplication")
        win = _attr(app, "AXFocusedWindow") if app else None
        n = c_uint32()
        if win and _AXUIElementGetWindow(win, ctypes.byref(n)) == 0:
            return int(n.value)
        ws = self._windows()                    # without Accessibility: the frontmost window
        return ws[0]["id"] if ws else 0

    def find_window(self, title: str) -> int:
        """A window by its title; a document's title with or without its extension (Finder's
        setting decides which a window shows) counts as the same."""
        return next((w["id"] for w in self._windows() if w["title"] in (title, os.path.splitext(title)[0])), 0)

    def activate(self, wid: int) -> None:
        w = self._info(wid)
        if not w:
            return
        app = ax.AXUIElementCreateApplication(w["pid"])
        ax.AXUIElementSetAttributeValue(app, S("AXFrontmost"), kCFBooleanTrue)
        el = self._ax_window(wid)
        if el:
            ax.AXUIElementPerformAction(el, S("AXRaise"))
            ax.AXUIElementSetAttributeValue(el, S("AXMain"), kCFBooleanTrue)
        for _ in range(20):
            if self.active_window() == wid:
                return
            time.sleep(0.05)

    def title(self, wid: int) -> str:
        w = self._info(wid)
        return w["title"] if w else ""

    def app(self, wid: int) -> str:
        w = self._info(wid)
        return w["owner"].lower() if w else ""

    def frame_rect(self, wid: int) -> Rect:
        w = self._info(wid)
        return self._px(w["bounds"]) if w else Rect(0, 0, 0, 0)

    def title_bar(self, wid: int) -> Rect:
        f = self.frame_rect(wid)
        return Rect(f.x, f.y, f.w, min(f.h, round(TITLE_BAR * self.scale)))

    def client_rect(self, wid: int) -> Rect:
        """macOS has no client area of its own: the frame below the title bar."""
        f, t = self.frame_rect(wid), self.title_bar(wid)
        return Rect(f.x, f.y + t.h, f.w, f.h - t.h)

    def _set(self, wid: int, attr: str, kind: int, value) -> None:
        el = self._ax_window(wid)
        if not el:
            return
        v = ax.AXValueCreate(kind, ctypes.byref(value))
        ax.AXUIElementSetAttributeValue(el, S(attr), v)
        cf.CFRelease(v)

    def move(self, wid: int, x: int, y: int) -> None:
        self._set(wid, "AXPosition", kAXValueCGPointType, CGPoint(self._pt(x), self._pt(y)))

    def resize(self, wid: int, w: int, h: int) -> None:
        self._set(wid, "AXSize", kAXValueCGSizeType, CGSize(self._pt(w), self._pt(h)))

    def states(self, wid: int) -> set[str]:
        el = self._ax_window(wid)
        out = set()
        if el:
            fs = _attr(el, "AXFullScreen")
            if fs and cf.CFBooleanGetValue(fs):
                out.add("FULLSCREEN")
            mini = _attr(el, "AXMinimized")
            if mini and cf.CFBooleanGetValue(mini):
                out.add("HIDDEN")
        if "FULLSCREEN" not in out and self._maximized(wid):
            out |= {"MAXIMIZED_VERT", "MAXIMIZED_HORZ"}
        return out

    def _frame_pt(self, wid: int) -> Rect:
        f = self.frame_rect(wid)
        return Rect(round(self._pt(f.x)), round(self._pt(f.y)), round(self._pt(f.w)), round(self._pt(f.h)))

    def _maximized(self, wid: int) -> bool:
        v = visible_frame_pt()
        if not v:
            return False
        f = self._frame_pt(wid)
        return all(abs(a - b) <= 2 for a, b in ((f.x, v.x), (f.y, v.y), (f.w, v.w), (f.h, v.h)))

    def set_maximized(self, wid: int, on: bool) -> None:
        """macOS has no maximized state: the window fills the screen less the menu bar and the
        Dock (as Window › Fill does), and goes back to its frame before on off."""
        if on:
            v = visible_frame_pt()
            if not v:
                raise RuntimeError("the screen's visible frame couldn't be read (AppKit)")
            if not self._maximized(wid):
                self._max_before[wid] = self._frame_pt(wid)
            r = v
        else:
            r = self._max_before.pop(wid, None)
            if r is None:
                return
        self._set(wid, "AXPosition", kAXValueCGPointType, CGPoint(r.x, r.y))
        self._set(wid, "AXSize", kAXValueCGSizeType, CGSize(r.w, r.h))

    def set_fullscreen(self, wid: int, on: bool) -> None:
        """macOS's own fullscreen (the window gets a Space of its own; it animates)."""
        el = self._ax_window(wid)
        if el:
            ax.AXUIElementSetAttributeValue(el, S("AXFullScreen"), kCFBooleanTrue if on else kCFBooleanFalse)
            time.sleep(1.5)

    # ---- input --------------------------------------------------------------------------------
    def _mouse(self, kind: int, x: float, y: float, button: int = 0) -> None:
        e = cg.CGEventCreateMouseEvent(None, kind, CGPoint(self._pt(x), self._pt(y)), button)
        cg.CGEventPost(kCGHIDEventTap, e)
        cf.CFRelease(e)

    def click(self, x: int, y: int, button: str = "left") -> None:
        """A click at (x, y): left, middle or right (pixels, as everywhere: the driver converts
        to points)."""
        from drivers import button_index
        down, up, n = MOUSE_BUTTONS[button_index(button)]
        self._mouse(kCGEventMouseMoved, x, y)
        time.sleep(0.05)
        self._mouse(down, x, y, n)
        time.sleep(0.05)
        self._mouse(up, x, y, n)

    def drag(self, x: int, y: int, dx: int, dy: int) -> None:
        self._mouse(kCGEventMouseMoved, x, y)
        time.sleep(0.15)
        self._mouse(kCGEventLeftMouseDown, x, y)
        time.sleep(0.1)
        # Where an app moves its window itself (part of TextEdit's title bar on macOS 27), the
        # drag starts once the pointer is past a threshold, and the event that crosses it moves
        # nothing: with 8 even steps the window went 7/8 of the way. A pixel at a time first,
        # so what's lost is about a pixel.
        dist = max(abs(dx), abs(dy)) or 1
        path = [min(k / dist, 1.0) for k in range(1, 6)]
        steps = 8
        path += [i / steps for i in range(1, steps + 1) if i / steps > path[-1]]
        for t in path:
            self._mouse(kCGEventLeftMouseDragged, x + dx * t, y + dy * t)
            time.sleep(0.03)
        time.sleep(0.15)
        self._mouse(kCGEventLeftMouseUp, x + dx, y + dy)

    def park_pointer(self) -> None:
        """Bottom-left, above the Dock's reach: no window or button there."""
        cg.CGWarpMouseCursorPosition(CGPoint(2, self.screen_pt.h / 2))

    # ---- screenshots ------------------------------------------------------------------------------
    def screenshot(self, region: Rect | None = None) -> Image:
        fd, path = tempfile.mkstemp(suffix=".png")
        os.close(fd)
        try:
            cmd = ["screencapture", "-x", "-t", "png"]
            if region is not None:
                s = self.scale
                cmd += ["-R", f"{region.x / s:.0f},{region.y / s:.0f},{region.w / s:.0f},{region.h / s:.0f}"]
            subprocess.run([*cmd, path], check=True, timeout=30)
            with open(path, "rb") as f:
                img = Image.from_png(f.read())
        finally:
            os.unlink(path)
        if region is not None and (img.width, img.height) != (region.w, region.h) and img.width and img.height:
            img = img.crop(Rect(0, 0, min(img.width, region.w), min(img.height, region.h)))
        return img
