"""The machine's appearance (its definition's theme and background) in a macOS guest: light or
dark, and a solid background colour. wjtest copies this in over SSH and runs it in the desktop
session (launchctl asuser) each time a VM starts (appearance.py).

    python3 macos.py <theme> <background>     theme: light | dark | "" (the system's own)
                                              background: #rrggbb | "" (macOS's own picture)

No Apple Events (they would ask for Automation permission): dark mode through SkyLight, the
window server's framework, as System Settings sets it; the picture through AppKit's NSWorkspace,
a one-colour PNG made here. Empty values put back what an earlier run changed.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import os
import struct
import subprocess
import sys
import zlib
from pathlib import Path

theme, bg = (sys.argv[1:] + ["", ""])[:2]
cache = Path.home() / ".cache" / "wjtest"
mark = cache / "appearance.applied"
if not theme and not bg and not mark.exists():
    print("appearance: the system's own")
    sys.exit(0)


def set_dark(on: bool) -> None:
    """Dark or light mode, at once: SkyLight's setter (what System Settings uses), else the
    preference alone (apps follow at their next start)."""
    try:
        sl = ctypes.CDLL("/System/Library/PrivateFrameworks/SkyLight.framework/SkyLight")
        fn = sl.SLSSetAppearanceThemeLegacy
        fn.argtypes, fn.restype = [ctypes.c_bool], None
        fn(on)
        return
    except (OSError, AttributeError):
        pass
    if on:
        subprocess.run(["defaults", "write", "-g", "AppleInterfaceStyle", "-string", "Dark"], check=False)
    else:
        subprocess.run(["defaults", "delete", "-g", "AppleInterfaceStyle"], check=False, stderr=subprocess.DEVNULL)


def png(path: Path, rgb: tuple[int, int, int], size: int = 64) -> None:
    """A one-colour PNG (macOS scales it to each screen)."""
    row = b"\x00" + bytes(rgb) * size
    raw = zlib.compress(row * size)

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0))
                     + chunk(b"IDAT", raw) + chunk(b"IEND", b""))


def set_picture(path: str) -> int:
    """NSWorkspace's desktop image on every screen, through the Objective-C runtime."""
    objc = ctypes.CDLL(ctypes.util.find_library("objc"))
    ctypes.CDLL(ctypes.util.find_library("AppKit"))
    objc.objc_getClass.restype = objc.sel_registerName.restype = ctypes.c_void_p
    objc.objc_getClass.argtypes = objc.sel_registerName.argtypes = [ctypes.c_char_p]

    def send(restype, obj, sel, *args):
        f = ctypes.CFUNCTYPE(restype, ctypes.c_void_p, ctypes.c_void_p, *[a[0] for a in args])(("objc_msgSend", objc))
        return f(obj, objc.sel_registerName(sel), *[a[1] for a in args])
    cls = objc.objc_getClass
    vp = ctypes.c_void_p
    pool = send(vp, send(vp, cls(b"NSAutoreleasePool"), b"alloc"), b"init")
    s = send(vp, cls(b"NSString"), b"stringWithUTF8String:", (ctypes.c_char_p, path.encode()))
    url = send(vp, cls(b"NSURL"), b"fileURLWithPath:", (vp, s))
    ws = send(vp, cls(b"NSWorkspace"), b"sharedWorkspace")
    screens = send(vp, cls(b"NSScreen"), b"screens")
    n = send(ctypes.c_ulong, screens, b"count")
    opts = send(vp, cls(b"NSDictionary"), b"dictionary")
    done = 0
    for i in range(n):
        screen = send(vp, screens, b"objectAtIndex:", (ctypes.c_ulong, i))
        done += bool(send(ctypes.c_bool, ws, b"setDesktopImageURL:forScreen:options:error:",
                          (vp, url), (vp, screen), (vp, opts), (vp, None)))
    send(None, pool, b"drain")
    return done


cache.mkdir(parents=True, exist_ok=True)
if theme in ("light", "dark"):
    set_dark(theme == "dark")
elif mark.exists():
    set_dark(False)
if bg:
    rgb = tuple(int(bg[i:i + 2], 16) for i in (1, 3, 5))
    f = cache / f"background-{bg[1:].lower()}.png"
    png(f, rgb)
    screens = set_picture(str(f))
    if not screens:
        print("appearance: no screen took the picture", file=sys.stderr)
elif mark.exists():
    default = next((p for p in ("/System/Library/CoreServices/DefaultDesktop.heic",
                                "/System/Library/Desktop Pictures/Sequoia.heic") if os.path.exists(p)), None)
    if default:
        set_picture(default)
if theme or bg:
    mark.write_text(f"{theme} {bg}\n")
else:
    mark.unlink(missing_ok=True)
print(f"appearance: theme {theme or 'its own'}, background {bg or 'its own'}")
