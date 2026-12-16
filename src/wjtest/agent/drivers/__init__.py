"""The window-system drivers: one per kind of session. A runner gets the one wjtest says:

    import drivers
    d = drivers.get(args.driver)        # --driver, else $WJTEST_DRIVER, else x11

wjtest passes --driver to run.py on VMs and real computers (x11, kwin, gnome, labwc, win32,
macos); in a container, WJTEST_DRIVER is set in its image.
"""

import os

NAMES = ("x11", "kwin", "gnome", "labwc", "win32", "macos")
BUTTONS = ("left", "middle", "right")


def button_index(button):
    """click()'s button by name: 0 left, 1 middle, 2 right. ValueError for another."""
    if button not in BUTTONS:
        raise ValueError(f"button: {', '.join(BUTTONS)} (not {button!r})")
    return BUTTONS.index(button)


def get(name=None, **kwargs):
    """The driver for a session: name, else WJTEST_DRIVER, else x11. kwargs go to its
    constructor (X11Driver(display=...))."""
    name = name or os.environ.get("WJTEST_DRIVER") or "x11"
    if name == "kwin":
        from drivers.kwin import KWinDriver
        return KWinDriver(**kwargs)
    if name == "gnome":
        from drivers.gnome import GnomeDriver
        return GnomeDriver(**kwargs)
    if name == "labwc":
        from drivers.labwc import LabwcDriver
        return LabwcDriver(**kwargs)
    if name == "win32":
        from drivers.win32 import Win32Driver
        return Win32Driver(**kwargs)
    if name == "macos":
        from drivers.macos import MacDriver
        return MacDriver(**kwargs)
    if name == "x11":
        from drivers.x11 import X11Driver
        return X11Driver(**kwargs)
    raise ValueError(f"no driver {name!r} (wjtest's: {', '.join(NAMES)})")
