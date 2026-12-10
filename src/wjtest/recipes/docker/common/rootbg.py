"""The X screen's background as one colour, the way wallpaper setters leave it: a pixmap of the
colour as the root window's background, and its id in _XROOTPMAP_ID and ESETROOT_PMAP_ID, which
compositing window managers (xfwm4's, Muffin, KWin on X11) draw from. xsetroot alone sets only
the root's background pixel, which they paint over in black. libX11 through ctypes: nothing
else needed in the image.

    python3 rootbg.py '#rrggbb' [display]
"""

import ctypes
import ctypes.util
import os
import sys

color = sys.argv[1].lstrip("#")
display = (sys.argv[2] if len(sys.argv) > 2 else os.environ.get("DISPLAY", ":0")).encode()
r, g, b = (int(color[i:i + 2], 16) for i in (0, 2, 4))

x = ctypes.CDLL(ctypes.util.find_library("X11") or "libX11.so.6")
VP, UL, INT, UINT = ctypes.c_void_p, ctypes.c_ulong, ctypes.c_int, ctypes.c_uint
for name, res, args in (
        ("XOpenDisplay", VP, [ctypes.c_char_p]), ("XDefaultScreen", INT, [VP]), ("XRootWindow", UL, [VP, INT]),
        ("XDisplayWidth", INT, [VP, INT]), ("XDisplayHeight", INT, [VP, INT]), ("XDefaultDepth", INT, [VP, INT]),
        ("XCreatePixmap", UL, [VP, UL, UINT, UINT, UINT]), ("XCreateGC", VP, [VP, UL, UL, VP]),
        ("XSetForeground", INT, [VP, VP, UL]), ("XFillRectangle", INT, [VP, UL, VP, INT, INT, UINT, UINT]),
        ("XSetWindowBackgroundPixmap", INT, [VP, UL, UL]), ("XClearWindow", INT, [VP, UL]),
        ("XInternAtom", UL, [VP, ctypes.c_char_p, INT]),
        ("XChangeProperty", INT, [VP, UL, UL, UL, INT, INT, VP, INT]), ("XSetCloseDownMode", INT, [VP, INT]),
        ("XFreeGC", INT, [VP, VP]), ("XCloseDisplay", INT, [VP])):
    f = getattr(x, name)
    f.restype, f.argtypes = res, args

d = x.XOpenDisplay(display)
if not d:
    sys.exit(f"rootbg: no display {display.decode()}")
scr = x.XDefaultScreen(d)
root = x.XRootWindow(d, scr)
w, h = x.XDisplayWidth(d, scr), x.XDisplayHeight(d, scr)
pm = x.XCreatePixmap(d, root, w, h, x.XDefaultDepth(d, scr))
gc = x.XCreateGC(d, pm, 0, None)
x.XSetForeground(d, gc, (r << 16) | (g << 8) | b)          # TrueColor, as Xvfb's 24-bit screen
x.XFillRectangle(d, pm, gc, 0, 0, w, h)
x.XFreeGC(d, gc)
x.XSetWindowBackgroundPixmap(d, root, pm)
x.XClearWindow(d, root)
XA_PIXMAP, PROP_MODE_REPLACE, RETAIN_PERMANENT = 20, 0, 1
data = (UL * 1)(pm)
for atom in (b"_XROOTPMAP_ID", b"ESETROOT_PMAP_ID"):
    x.XChangeProperty(d, root, x.XInternAtom(d, atom, 0), XA_PIXMAP, 32, PROP_MODE_REPLACE,
                      ctypes.cast(data, VP), 1)
x.XSetCloseDownMode(d, RETAIN_PERMANENT)                    # the pixmap outlives this process
x.XCloseDisplay(d)
