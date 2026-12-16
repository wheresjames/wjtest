"""Test windows with known titles, for checks of how an application treats other programs'
windows (decorates, follows focus, moves): opened by the checks, placed by the session's
driver, closed at the end. In the check bundle next to the project's runner:

    import drivers, testwindows
    d = drivers.get(args.driver)
    wins = testwindows.open(d, [
        {"kind": "xterm", "title": "TB xterm", "rect": (120, 140, 900, 420)},
        {"kind": "gtk3", "title": "TB GTK3", "rect": (1100, 140, 640, 360)},
        {"kind": "qt", "title": "TB Qt", "rect": (220, 660, 640, 320)},
    ])
    found = [w for w in wins if w.wid]       # w.title: the title it has (Notepad adds its own)
    ...
    testwindows.close(wins)

Kinds: Linux: xterm, gtk3 (python3-gi with GTK 3), qt (PySide6 or PyQt6: python3-pyqt6); Windows: notepad, cmd,
winforms. `text` (optional) is what each shows. Where a window manager would draw no title bar
for a native Wayland window (GNOME on Wayland), the toolkit windows run on X11
(WJTEST_TEST_ENV, or GDK_BACKEND=x11 QT_QPA_PLATFORM=xcb), as a desktop's own apps there do.

The toolkit windows (gtk3, qt, winforms) note each mouse button pressed in them (on the window
itself, not a field or button in it): clicks(w) is the list, oldest first ("left", "middle",
"right"), for checks of real input such as a right click.

`python3 testwindows.py gtk3|qt "<title>" [text]` is one such window (how open() starts them).
Standard library only (the toolkits only in that window's own process).
"""

import builtins
import contextlib
import os
import shutil
import subprocess
import sys
import tempfile
import time

WINDOWS = sys.platform == "win32"
KINDS = ("notepad", "cmd", "winforms") if WINDOWS else ("xterm", "gtk3", "qt")
HANDS_OFF = {"notepad"}          # its process may end while its window stays (another one's)


class TestWindow:
    def __init__(self, kind, title, proc, rect=None):
        self.kind, self.title, self.proc, self.rect = kind, title, proc, rect
        self.hands_off = kind in HANDS_OFF   # its window isn't (or not only) its process's
        self.wid = 0
        self.placed = False
        self.error = ""

    def __repr__(self):
        return f"TestWindow({self.kind}, {self.title!r}, wid={self.wid})"


def _python():
    """The system's Python, with its toolkits (not one an environment put first on PATH)."""
    for p in ("/usr/bin/python3", "/usr/local/bin/python3"):
        if os.path.exists(p):
            return p
    return shutil.which("python3") or sys.executable


def _gnome_wayland(driver):
    if type(driver).__name__ == "GnomeDriver":
        return True
    return os.environ.get("XDG_SESSION_TYPE") == "wayland" and "GNOME" in os.environ.get("XDG_CURRENT_DESKTOP", "")


def _toolkit_env(driver=None):
    env = dict(os.environ)
    extra = os.environ.get("WJTEST_TEST_ENV", "")
    if not extra and _gnome_wayland(driver):
        extra = "GDK_BACKEND=x11 QT_QPA_PLATFORM=xcb"
    for kv in extra.split():
        if "=" in kv:
            k, v = kv.split("=", 1)
            env[k] = v
    return env


def _start(kind, title, text, env=None):
    text = text or f"{title}: a test window"
    if kind == "xterm":
        return subprocess.Popen(["xterm", "-T", title, "-fa", "Monospace", "-fs", "11", "-e", "sh", "-c",
                                 f"printf '%s\\n' {_sh_quote(text)}; exec sleep infinity"],
                                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                start_new_session=True)
    with contextlib.suppress(OSError):
        os.remove(_clicks_file(title))
    if kind in ("gtk3", "qt"):
        return subprocess.Popen([_python(), os.path.abspath(__file__), kind, title, text], env=env or _toolkit_env(),
                                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                start_new_session=True)
    if kind == "notepad":
        path = os.path.join(tempfile.gettempdir(), f"{title}.txt")
        with builtins.open(path, "w", encoding="utf-8") as f:
            f.write(text + "\n")
        return _win(["notepad.exe", path])
    if kind == "cmd":
        # No space before &&: it would end the title.
        return _win(["cmd.exe", "/k", f"title {title}&& echo {text}"], 0x00000010)  # CREATE_NEW_CONSOLE
    if kind == "winforms":
        import base64
        ps = ("Add-Type -AssemblyName System.Windows.Forms\n"
              "$f = New-Object System.Windows.Forms.Form\n"
              f"$f.Text = '{title.replace(chr(39), chr(39) * 2)}'\n"
              "$f.StartPosition = 'Manual'\n$f.SetBounds(560, 420, 640, 360)\n"
              "$l = New-Object System.Windows.Forms.Label\n"
              f"$l.Text = '{text.replace(chr(39), chr(39) * 2)}'\n"
              "$l.AutoSize = $true\n$l.SetBounds(16, 16, 400, 24)\n$f.Controls.Add($l)\n"
              f"$clicks = '{_clicks_file(title).replace(chr(39), chr(39) * 2)}'\n"
              "$f.Add_MouseDown({ param($s, $e) Add-Content -LiteralPath $clicks -Value $e.Button.ToString().ToLower() })\n"
              "[System.Windows.Forms.Application]::Run($f)\n")
        enc = base64.b64encode(ps.encode("utf-16-le")).decode()
        # powershell's own -WindowStyle Hidden hides only its console, not the form.
        return _win(["powershell.exe", "-NoProfile", "-WindowStyle", "Hidden", "-ExecutionPolicy", "Bypass",
                     "-EncodedCommand", enc])
    raise ValueError(f"no test window kind {kind!r} here ({', '.join(KINDS)})")


HIDDEN_VBS = r"C:\wjtest\wjtest-hidden.vbs"


def elevated():
    """Windows: this process runs elevated (wjtest's checks do: their task's run level is
    Highest)."""
    if not WINDOWS:
        return False
    try:
        import ctypes
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except (AttributeError, OSError):
        return False


def _win(argv, flags=0):
    """A Windows test window's program. From elevated checks, at the session's own level (a
    one-off scheduled task, run level Limited, as wjtest starts the app): an application at
    that level can't reach an elevated program's windows, so it wouldn't treat them as other
    programs' windows. Its process then isn't this Popen's (that's the task's setup)."""
    if not (elevated() and os.path.exists(HIDDEN_VBS)):
        return subprocess.Popen(argv, creationflags=flags)
    import uuid
    ident = uuid.uuid4().hex[:8]
    run = os.path.join(os.path.dirname(HIDDEN_VBS), "run")
    os.makedirs(run, exist_ok=True)
    cmd = os.path.join(run, f"testwindow-{ident}.cmd")
    with builtins.open(cmd, "w", encoding="mbcs" if WINDOWS else "utf-8") as f:
        f.write(f'@start "" {subprocess.list2cmdline(argv)}\r\n')
    name = f"wjtest-testwindow-{ident}"
    ps = ("$u = [Security.Principal.WindowsIdentity]::GetCurrent().Name\n"
          f"$a = New-ScheduledTaskAction -Execute 'wscript.exe' -Argument '\"{HIDDEN_VBS}\" \"{cmd}\"'\n"
          "$p = New-ScheduledTaskPrincipal -UserId $u -LogonType Interactive -RunLevel Limited\n"
          f"Register-ScheduledTask -TaskName '{name}' -Action $a -Principal $p -Force | Out-Null\n"
          f"Start-ScheduledTask -TaskName '{name}'\n"
          "Start-Sleep -Seconds 5\n"
          f"Unregister-ScheduledTask -TaskName '{name}' -Confirm:$false\n"
          f"Remove-Item -Force '{cmd}' -ErrorAction SilentlyContinue\n")
    import base64
    enc = base64.b64encode(ps.encode("utf-16-le")).decode()
    p = subprocess.Popen(["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-EncodedCommand", enc],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    p.limited = True
    return p


def _clicks_file(title):
    """Where a toolkit window notes the buttons pressed in it, one name a line."""
    safe = "".join(c if c.isalnum() or c in "-_" else "_" for c in title)
    return os.path.join(tempfile.gettempdir(), f"wjtest-clicks-{safe}.txt")


def clicks(w):
    """The buttons pressed in a toolkit test window so far ("left", "middle", "right")."""
    try:
        with builtins.open(_clicks_file(w.title), encoding="utf-8") as f:
            return [x.strip().lower() for x in f if x.strip()]
    except OSError:
        return []


def _noted(title, button):
    with builtins.open(_clicks_file(title), "a", encoding="utf-8") as f:
        f.write(button + "\n")


def _sh_quote(s):
    return "'" + s.replace("'", "'\\''") + "'"


def _titles(kind, title):
    """What a window of this kind shows as its title."""
    if kind == "notepad":
        return [f"{title}.txt - Notepad", f"{title} - Notepad", f"*{title}.txt - Notepad"]
    return [title]


def open(driver, specs, timeout=30.0):  # noqa: A001 - the module's verb
    """Starts each window ({kind, title, rect?, text?}), waits for each to show (up to `timeout`
    seconds in all) and places it at rect (x, y, w, h) through the driver. A window that didn't
    show has wid 0 and its `error`."""
    wins = []
    env = _toolkit_env(driver)
    for s in specs:
        w = TestWindow(s["kind"], s["title"], None, s.get("rect"))
        try:
            w.proc = _start(s["kind"], s["title"], s.get("text", ""), env)
            w.hands_off = w.hands_off or getattr(w.proc, "limited", False)
        except (OSError, ValueError) as e:
            w.error = str(e)
        wins.append(w)
    end = time.monotonic() + timeout
    for w in wins:
        if not w.proc:
            continue
        while time.monotonic() < end:
            for t in _titles(w.kind, w.title):
                try:
                    wid = driver.find_window(t)
                except Exception:  # noqa: BLE001 - the window system not ready yet
                    wid = 0
                if wid:
                    w.wid, w.title = wid, t
                    break
            # Windows 11's notepad.exe hands the window to another process and exits.
            if w.wid or (w.proc.poll() is not None and not w.hands_off):
                break
            time.sleep(0.2)
        if not w.wid:
            gone = w.proc.poll() is not None and not w.hands_off
            w.error = f"exited ({w.proc.returncode})" if gone else f"didn't show in {timeout:g} s"
            continue
        if w.rect:
            x, y, width, height = w.rect
            try:
                driver.resize(w.wid, width, height)
                driver.move(w.wid, x, y)
                w.placed = True
            except Exception as e:  # noqa: BLE001 - placed where it opened, then
                w.error = f"not placed: {e}"
    return wins


def close(wins):
    """Ends each window's program (what it started too)."""
    for w in wins:
        p = w.proc
        if WINDOWS and w.wid and w.hands_off:
            subprocess.run(["taskkill", "/F", "/FI", f"WINDOWTITLE eq {w.title}"], capture_output=True)
        if not p or p.poll() is not None:
            continue
        if WINDOWS:
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)], capture_output=True)
        else:
            try:
                os.killpg(p.pid, 15)
            except OSError:
                p.terminate()
        try:
            p.wait(5)
        except subprocess.TimeoutExpired:
            p.kill()


# ---- one window, in its own process -----------------------------------------------------------

def _gtk3(title, text):
    import gi
    gi.require_version("Gtk", "3.0")
    gi.require_version("Gdk", "3.0")        # GTK 3's: with GTK 4 also installed, Gdk alone is 4's
    from gi.repository import Gdk, Gtk
    win = Gtk.Window(title=title)
    win.add_events(Gdk.EventMask.BUTTON_PRESS_MASK)
    names = {1: "left", 2: "middle", 3: "right"}

    seen = set()

    def pressed(_w, e):
        # One press can reach the window twice (X's core and XInput events): once a press.
        if e.type == Gdk.EventType.BUTTON_PRESS and (e.button, e.time) not in seen:
            seen.add((e.button, e.time))
            _noted(title, names.get(e.button, str(e.button)))
        return False                                   # and on to GTK's own handling

    win.connect("button-press-event", pressed)
    win.set_default_size(640, 360)
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, margin=16)
    box.pack_start(Gtk.Label(label=text), False, False, 0)
    box.pack_start(Gtk.Entry(text=title), False, False, 0)
    box.pack_start(Gtk.Button(label="A button"), False, False, 0)
    win.add(box)
    win.connect("destroy", Gtk.main_quit)
    win.show_all()
    Gtk.main()


def _qt(title, text):
    try:                    # whichever the guest has: its distribution's python3-pyqt6, or PySide6
        from PySide6.QtWidgets import QApplication, QLabel, QLineEdit, QPushButton, QVBoxLayout, QWidget
    except ImportError:
        from PyQt6.QtWidgets import QApplication, QLabel, QLineEdit, QPushButton, QVBoxLayout, QWidget
    class Window(QWidget):
        def mousePressEvent(self, e):
            name = e.button().name if hasattr(e.button(), "name") else str(e.button())
            _noted(title, {"LeftButton": "left", "MiddleButton": "middle", "RightButton": "right"}.get(name, name))

    app = QApplication(sys.argv[:1])
    win = Window()
    win.setWindowTitle(title)
    lay = QVBoxLayout(win)
    lay.addWidget(QLabel(text))
    lay.addWidget(QLineEdit(title))
    lay.addWidget(QPushButton("A button"))
    win.resize(640, 360)
    win.show()
    app.exec()


if __name__ == "__main__":
    kind, title = sys.argv[1], sys.argv[2]
    text = sys.argv[3] if len(sys.argv) > 3 else f"{title}: a test window"
    {"gtk3": _gtk3, "qt": _qt}[kind](title, text)
