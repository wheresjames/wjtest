"""Windows driver: the window system's view, input and screenshots through user32, gdi32
and dwmapi (ctypes, stdlib only). Runs in the desktop session it checks (wjtest check starts it
there through a scheduled task), per-monitor DPI aware, so every coordinate is in device
pixels, as a DPI-aware app sees them.

Window ids are HWND values."""

from __future__ import annotations

import ctypes
import re
import os
import time
from ctypes import wintypes

from image import Image, Rect

user32 = ctypes.WinDLL("user32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
dwmapi = ctypes.WinDLL("dwmapi")
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

# Device pixels, as a per-monitor DPI-aware app (Qt's default) sees them.
try:
    user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))  # PER_MONITOR_AWARE_V2
except (AttributeError, OSError):
    pass

HWND = wintypes.HWND
user32.GetForegroundWindow.restype = HWND
user32.GetWindowTextLengthW.argtypes = [HWND]
user32.GetWindowTextW.argtypes = [HWND, wintypes.LPWSTR, ctypes.c_int]
user32.IsWindowVisible.argtypes = [HWND]
user32.GetWindowRect.argtypes = [HWND, ctypes.POINTER(wintypes.RECT)]
user32.GetClientRect.argtypes = [HWND, ctypes.POINTER(wintypes.RECT)]
user32.ClientToScreen.argtypes = [HWND, ctypes.POINTER(wintypes.POINT)]
user32.SetForegroundWindow.argtypes = [HWND]
user32.ShowWindow.argtypes = [HWND, ctypes.c_int]
user32.BringWindowToTop.argtypes = [HWND]
user32.SetWindowPos.argtypes = [HWND, HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.UINT]
user32.GetWindowLongPtrW.argtypes = [HWND, ctypes.c_int]
user32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
user32.SetWindowLongPtrW.argtypes = [HWND, ctypes.c_int, ctypes.c_ssize_t]
user32.SetWindowLongPtrW.restype = ctypes.c_ssize_t
user32.GetWindowThreadProcessId.argtypes = [HWND, ctypes.POINTER(wintypes.DWORD)]
user32.MonitorFromWindow.argtypes = [HWND, wintypes.DWORD]
user32.MonitorFromWindow.restype = wintypes.HMONITOR
user32.GetDC.argtypes = [HWND]
user32.GetDC.restype = wintypes.HDC
user32.ReleaseDC.argtypes = [HWND, wintypes.HDC]
user32.IsZoomed.argtypes = [HWND]
user32.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
dwmapi.DwmGetWindowAttribute.argtypes = [HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]
gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
gdi32.CreateCompatibleDC.restype = wintypes.HDC
gdi32.CreateCompatibleBitmap.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
gdi32.CreateCompatibleBitmap.restype = wintypes.HBITMAP
gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
gdi32.SelectObject.restype = wintypes.HGDIOBJ
gdi32.BitBlt.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.HDC,
                         ctypes.c_int, ctypes.c_int, wintypes.DWORD]
gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
gdi32.DeleteDC.argtypes = [wintypes.HDC]
gdi32.GetDIBits.argtypes = [wintypes.HDC, wintypes.HBITMAP, wintypes.UINT, wintypes.UINT, ctypes.c_void_p,
                            ctypes.c_void_p, wintypes.UINT]
kernel32.OpenProcess.restype = wintypes.HANDLE
kernel32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                                                 ctypes.POINTER(wintypes.DWORD)]

DWMWA_EXTENDED_FRAME_BOUNDS = 9
GWL_STYLE, GWL_EXSTYLE = -16, -20
WS_CAPTION, WS_THICKFRAME, WS_MAXIMIZEBOX, WS_MINIMIZEBOX, WS_SYSMENU = 0x00C00000, 0x00040000, 0x10000, 0x20000, 0x80000
SWP_NOZORDER, SWP_NOACTIVATE, SWP_FRAMECHANGED, SWP_NOSIZE, SWP_NOMOVE = 0x4, 0x10, 0x20, 0x1, 0x2
SW_MAXIMIZE, SW_RESTORE = 3, 9
INPUT_MOUSE, INPUT_KEYBOARD = 0, 1
MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP = 0x2, 0x4
# Each button's (down, up), in click()'s order: left, middle, right.
MOUSEEVENTF_BUTTONS = ((0x2, 0x4), (0x20, 0x40), (0x8, 0x10))
KEYEVENTF_KEYUP = 0x2
VK_MENU = 0x12
SRCCOPY, CAPTUREBLT = 0x00CC0020, 0x40000000


class MONITORINFO(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT), ("rcWork", wintypes.RECT),
                ("dwFlags", wintypes.DWORD)]


class TITLEBARINFO(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("rcTitleBar", wintypes.RECT), ("rgstate", wintypes.DWORD * 6)]


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG), ("biHeight", wintypes.LONG),
                ("biPlanes", wintypes.WORD), ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
                ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", wintypes.LONG),
                ("biYPelsPerMeter", wintypes.LONG), ("biClrUsed", wintypes.DWORD), ("biClrImportant", wintypes.DWORD)]


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD),
                ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("pad", ctypes.c_byte * 32)]


class INPUT(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("u", _INPUTUNION)]


user32.MonitorFromWindow.argtypes = [HWND, wintypes.DWORD]
user32.GetMonitorInfoW.argtypes = [wintypes.HMONITOR, ctypes.POINTER(MONITORINFO)]
user32.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
user32.GetTitleBarInfo.argtypes = [HWND, ctypes.POINTER(TITLEBARINFO)]


def _h(wid: int) -> HWND:
    return HWND(wid)


def _rect(r: wintypes.RECT) -> Rect:
    return Rect(r.left, r.top, r.right - r.left, r.bottom - r.top)


def _send(*inputs: INPUT) -> None:
    arr = (INPUT * len(inputs))(*inputs)
    user32.SendInput(len(inputs), arr, ctypes.sizeof(INPUT))


def _mouse(flags: int) -> INPUT:
    i = INPUT(type=INPUT_MOUSE)
    i.u.mi = MOUSEINPUT(0, 0, 0, flags, 0, 0)
    return i


def _key(vk: int, up: bool) -> INPUT:
    i = INPUT(type=INPUT_KEYBOARD)
    i.u.ki = KEYBDINPUT(vk, 0, KEYEVENTF_KEYUP if up else 0, 0, 0)
    return i


class Win32Driver:
    name = "win32"

    def __init__(self):
        self._restore: dict[int, tuple[int, Rect]] = {}  # fullscreen: style and frame to go back to

    def describe(self) -> str:
        v = sys_version()
        return f"Windows {v}, DWM"

    # ---- windows --------------------------------------------------------------------

    def active_window(self) -> int:
        return user32.GetForegroundWindow() or 0

    def find_window(self, title: str) -> int:
        """A visible top-level window by its title. A console of an elevated session reads
        "Administrator:  <title>" (Windows puts that in front where programs run elevated, as on
        Windows 11 IoT Enterprise's auto-logged-in user): that counts as the same title."""
        found = []

        @ctypes.WINFUNCTYPE(wintypes.BOOL, HWND, wintypes.LPARAM)
        def each(hwnd, _):
            if user32.IsWindowVisible(hwnd) and same_title(self.title(hwnd), title):
                found.append(hwnd)
                return False
            return True

        user32.EnumWindows(each, 0)
        return int(found[0]) if found else 0

    def activate(self, wid: int) -> None:
        """Brings the window to the foreground. Windows only lets the process that has the
        last input do that, so an Alt key press first (the usual way round it)."""
        h = _h(wid)
        if user32.IsIconic(h):
            user32.ShowWindow(h, SW_RESTORE)
        for _ in range(3):
            _send(_key(VK_MENU, False), _key(VK_MENU, True))
            user32.SetForegroundWindow(h)
            user32.BringWindowToTop(h)
            time.sleep(0.05)
            if user32.GetForegroundWindow() == wid:
                return

    def title(self, wid) -> str:
        h = wid if isinstance(wid, HWND) else _h(wid)
        n = user32.GetWindowTextLengthW(h)
        buf = ctypes.create_unicode_buffer(n + 1)
        user32.GetWindowTextW(h, buf, n + 1)
        return buf.value

    def app(self, wid: int) -> str:
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(_h(wid), ctypes.byref(pid))
        h = kernel32.OpenProcess(0x1000, False, pid.value)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return ""
        try:
            buf = ctypes.create_unicode_buffer(1024)
            size = wintypes.DWORD(1024)
            if not kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
                return ""
            name = os.path.basename(buf.value)
            return name[:-4].lower() if name.lower().endswith(".exe") else name.lower()
        finally:
            kernel32.CloseHandle(h)

    def frame_rect(self, wid: int) -> Rect:
        """The visible frame (DWM's extended frame bounds, without the invisible borders)."""
        r = wintypes.RECT()
        if dwmapi.DwmGetWindowAttribute(_h(wid), DWMWA_EXTENDED_FRAME_BOUNDS, ctypes.byref(r), ctypes.sizeof(r)):
            user32.GetWindowRect(_h(wid), ctypes.byref(r))
        return _rect(r)

    def client_rect(self, wid: int) -> Rect:
        r = wintypes.RECT()
        user32.GetClientRect(_h(wid), ctypes.byref(r))
        p = wintypes.POINT(0, 0)
        user32.ClientToScreen(_h(wid), ctypes.byref(p))
        return Rect(p.x, p.y, r.right - r.left, r.bottom - r.top)

    def title_bar(self, wid: int) -> Rect:
        """The title bar: the visible frame above the client area, down to the caption's
        bottom (a menu bar belongs to the app); empty without a caption."""
        style = user32.GetWindowLongPtrW(_h(wid), GWL_STYLE)
        f, c = self.frame_rect(wid), self.client_rect(wid)
        if style & WS_CAPTION != WS_CAPTION:
            return Rect(f.x, f.y, f.w, 0)
        bottom = c.y
        tbi = TITLEBARINFO(cbSize=ctypes.sizeof(TITLEBARINFO))
        if user32.GetTitleBarInfo(_h(wid), ctypes.byref(tbi)) and f.y < tbi.rcTitleBar.bottom < c.y:
            bottom = tbi.rcTitleBar.bottom
        return Rect(f.x, f.y, f.w, max(0, bottom - f.y))

    def move(self, wid: int, x: int, y: int) -> None:
        """Moves the visible frame's top-left corner to (x, y)."""
        f = self.frame_rect(wid)
        r = wintypes.RECT()
        user32.GetWindowRect(_h(wid), ctypes.byref(r))
        dx, dy = x - f.x, y - f.y
        user32.SetWindowPos(_h(wid), None, r.left + dx, r.top + dy, 0, 0, SWP_NOZORDER | SWP_NOACTIVATE | SWP_NOSIZE)

    def resize(self, wid: int, w: int, h: int) -> None:
        r = wintypes.RECT()
        user32.GetWindowRect(_h(wid), ctypes.byref(r))
        f = self.frame_rect(wid)
        extra_w, extra_h = (r.right - r.left) - f.w, (r.bottom - r.top) - f.h
        user32.SetWindowPos(_h(wid), None, 0, 0, w + extra_w, h + extra_h, SWP_NOZORDER | SWP_NOACTIVATE | SWP_NOMOVE)

    def states(self, wid: int) -> set[str]:
        out = set()
        if wid in self._restore:
            out.add("FULLSCREEN")
        if user32.IsZoomed(_h(wid)):
            out |= {"MAXIMIZED_VERT", "MAXIMIZED_HORZ"}
        return out

    def set_fullscreen(self, wid: int, on: bool) -> None:
        """What fullscreen is on Windows: no caption or borders, covering the monitor (as
        browsers and players do it; Windows has no fullscreen state of its own)."""
        h = _h(wid)
        if on and wid not in self._restore:
            style = user32.GetWindowLongPtrW(h, GWL_STYLE)
            r = wintypes.RECT()
            user32.GetWindowRect(h, ctypes.byref(r))
            self._restore[wid] = (style, _rect(r))
            mi = MONITORINFO(cbSize=ctypes.sizeof(MONITORINFO))
            user32.GetMonitorInfoW(user32.MonitorFromWindow(h, 2), ctypes.byref(mi))
            m = _rect(mi.rcMonitor)
            user32.SetWindowLongPtrW(h, GWL_STYLE, style & ~(WS_CAPTION | WS_THICKFRAME))
            user32.SetWindowPos(h, None, m.x, m.y, m.w, m.h, SWP_NOZORDER | SWP_FRAMECHANGED)
        elif not on and wid in self._restore:
            style, r = self._restore.pop(wid)
            user32.SetWindowLongPtrW(h, GWL_STYLE, style)
            user32.SetWindowPos(h, None, r.x, r.y, r.w, r.h, SWP_NOZORDER | SWP_FRAMECHANGED)

    def set_maximized(self, wid: int, on: bool) -> None:
        """Maximized (the work area: the screen less the taskbar), or restored."""
        user32.ShowWindow(_h(wid), SW_MAXIMIZE if on else SW_RESTORE)

    # ---- input ----------------------------------------------------------------------

    def click(self, x: int, y: int, button: str = "left") -> None:
        """A click at (x, y): left, middle or right."""
        from drivers import button_index
        down, up = MOUSEEVENTF_BUTTONS[button_index(button)]
        user32.SetCursorPos(x, y)
        time.sleep(0.05)
        _send(_mouse(down))
        _send(_mouse(up))

    def drag(self, x: int, y: int, dx: int, dy: int) -> None:
        """Presses the left button at (x, y), moves by (dx, dy) in steps, releases."""
        user32.SetCursorPos(x, y)
        time.sleep(0.15)
        _send(_mouse(MOUSEEVENTF_LEFTDOWN))
        time.sleep(0.1)
        steps = 8
        for i in range(1, steps + 1):
            user32.SetCursorPos(x + dx * i // steps, y + dy * i // steps)
            time.sleep(0.03)
        time.sleep(0.15)
        _send(_mouse(MOUSEEVENTF_LEFTUP))

    def park_pointer(self) -> None:
        """Moves the pointer out of the way (hover effects change button looks)."""
        mi = MONITORINFO(cbSize=ctypes.sizeof(MONITORINFO))
        user32.GetMonitorInfoW(user32.MonitorFromWindow(user32.GetForegroundWindow(), 1), ctypes.byref(mi))
        # The desktop's bottom-left, above the taskbar: no title bar or button there.
        user32.SetCursorPos(mi.rcWork.left + 5, mi.rcWork.bottom - 5)

    # ---- screenshots ----------------------------------------------------------------

    def screenshot(self, region: Rect | None = None) -> Image:
        """The screen as shown, layered windows (overlays) included."""
        if region is None:
            region = Rect(user32.GetSystemMetrics(76), user32.GetSystemMetrics(77),  # the virtual screen
                          user32.GetSystemMetrics(78), user32.GetSystemMetrics(79))
        w, h = max(1, region.w), max(1, region.h)
        screen = user32.GetDC(None)
        dc = gdi32.CreateCompatibleDC(screen)
        bmp = gdi32.CreateCompatibleBitmap(screen, w, h)
        old = gdi32.SelectObject(dc, bmp)
        try:
            gdi32.BitBlt(dc, 0, 0, w, h, screen, region.x, region.y, SRCCOPY | CAPTUREBLT)
            bi = BITMAPINFOHEADER(biSize=ctypes.sizeof(BITMAPINFOHEADER), biWidth=w, biHeight=-h, biPlanes=1,
                                  biBitCount=32, biCompression=0)
            buf = ctypes.create_string_buffer(w * h * 4)
            gdi32.SelectObject(dc, old)
            gdi32.GetDIBits(dc, bmp, 0, h, buf, ctypes.byref(bi), 0)
        finally:
            gdi32.DeleteObject(bmp)
            gdi32.DeleteDC(dc)
            user32.ReleaseDC(None, screen)
        bgra = buf.raw
        rgb = bytearray(w * h * 3)
        rgb[0::3] = bgra[2::4]
        rgb[1::3] = bgra[1::4]
        rgb[2::3] = bgra[0::4]
        return Image(w, h, bytes(rgb))


def sys_version() -> str:
    import platform
    return f"{platform.release()} (build {platform.version()})"


ELEVATED = re.compile(r"^Administrator:\s+")


def same_title(actual: str, wanted: str) -> bool:
    """The title asked for, also with an elevated console's "Administrator:" in front."""
    return actual == wanted or ELEVATED.sub("", actual) == wanted
