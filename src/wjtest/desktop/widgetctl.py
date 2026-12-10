"""This computer's desktop widget, switched on and off from the tray and the web UI (System page):
whether it runs, whether it starts at login, starting and stopping it now.

wjtestd usually runs as a service with no desktop of its own, so starting the widget from it
takes the desktop session's environment: on Linux from one of the session's processes
(DISPLAY, WAYLAND_DISPLAY, XAUTHORITY...), in a systemd user unit of its own when there's a
user manager (so restarting wjtestd doesn't take it along); on macOS through launchd, in the
GUI session (gui/<uid>). The tray runs in the session and starts it the same way.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

from .. import config
from ..host import hostos, services

# Each app (the widget, the tray) started from here runs in a systemd user unit of its own,
# wjtest-<app>, or a launchd job com.wjtest.<app>-now (the login one is services.WIDGET/TRAY).
SESSION_KEYS = ("DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY", "XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS",
                "XDG_SESSION_TYPE", "XDG_CURRENT_DESKTOP")


class WidgetError(Exception):
    pass


def runs_app(cmd: list[str], app: str) -> bool:
    """A command line that is the widget, or the tray: `python -m wjtest.desktop.<app>` (`wjtest <app>`
    execs into it; wjtest.<app>: one started before the move to desktop/), or on Windows, where
    nothing execs, `python -m wjtest <app>` itself (and not `wjtest <app> install`)."""
    if "-m" not in cmd:
        return False
    i = cmd.index("-m")
    mod = cmd[i + 1] if i + 1 < len(cmd) else ""
    return mod in (f"wjtest.desktop.{app}", f"wjtest.{app}") or (mod == "wjtest" and cmd[i + 2:] == [app])


def pids(app: str = "widget") -> list[int]:
    """This user's running widgets, or trays (runs_app)."""
    out = []
    for pid in hostos.user_pids():
        if pid == os.getpid():
            continue
        if runs_app(hostos.proc_cmdline(pid) or [], app):
            out.append(pid)
    return out


def qt_python() -> str | None:
    """A Python with Qt for Python: this one, else the system's (clientcmds.qt_app's choice)."""
    from ..cli.clientcmds import QT_PROBE
    for p in (sys.executable, shutil.which("python3"), "/usr/bin/python3"):
        if p and subprocess.run([p, "-c", QT_PROBE], capture_output=True).returncode == 0:
            return p
    return None


def session_env() -> dict[str, str] | None:
    """The desktop session's environment: this process's when it's in one, else (Linux) that of
    one of the user's processes that is. None when nobody of this user is at a desktop."""
    if hostos.WINDOWS:
        # Windows: the desktop at the screen, when this process is in its session (not over SSH).
        return {} if hostos.in_console_session() else None
    if os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"):
        return {k: os.environ[k] for k in SESSION_KEYS if k in os.environ}
    if hostos.MACOS or not Path("/proc").is_dir():
        return None
    uid = os.getuid()
    for p in sorted(Path("/proc").iterdir(), key=lambda x: x.name):
        if not p.name.isdigit():
            continue
        try:
            if p.stat().st_uid != uid:
                continue
            env = dict(x.split("=", 1) for x in (p / "environ").read_bytes().decode(errors="replace").split("\0")
                       if "=" in x)
        except OSError:
            continue
        if env.get("DISPLAY") or env.get("WAYLAND_DISPLAY"):
            return {k: env[k] for k in SESSION_KEYS if k in env}
    return None


def _mac_gui() -> str | None:
    dom = f"gui/{os.getuid()}"
    r = subprocess.run(["launchctl", "print", dom], capture_output=True)
    return dom if r.returncode == 0 else None


def status(layout: config.Layout) -> dict:
    from . import widgetmodel
    m = services.manager() or services.Systemd()
    running = bool(pids())
    return {"running": running, "at_login": m.path(services.WIDGET).exists(),
            "stacking": widgetmodel.load_settings()["stacking"],
            "qt": qt_python() is not None,
            "session": running or (_mac_gui() is not None if hostos.MACOS else session_env() is not None),
            "where": str(m.path(services.WIDGET))}


def set_login(on: bool, layout: config.Layout) -> None:
    m = services.manager() or services.Systemd()
    if not on:
        m.path(services.WIDGET).unlink(missing_ok=True)      # only the entry: a running one stays
        return
    env = {"WJTEST_HOME": str(layout.root)} if os.environ.get("WJTEST_HOME") else {}
    # wjtest's own Python, not the tray's (the system's, with Qt but wjtest only through a
    # PYTHONPATH shim the entry wouldn't have): `wjtest widget` finds a Qt Python itself.
    m.write(services.WIDGET, _argv("widget"), env,
            log=layout.state / "widget.log" if m.name == "launchd" else None)


def set_stacking(stacking: str) -> None:
    """On top, normal or below other windows; a running widget takes it up within a second."""
    from . import widgetmodel
    if stacking not in widgetmodel.STACKINGS:
        raise WidgetError(f"stacking: {', '.join(widgetmodel.STACKINGS)}")
    widgetmodel.save_setting("stacking", stacking)


def _argv(app: str = "widget") -> list[str]:
    py = os.environ.get("WJTEST_PYTHON") or hostos.stable_python()  # the tray runs with Qt's Python
    return [py, "-m", "wjtest", app]


def start(layout: config.Layout, app: str = "widget") -> None:
    """Starts the widget (or the tray) in the desktop session, unless it runs already.
    WidgetError says why not."""
    if pids(app):
        return
    unit, now_label = f"wjtest-{app}", f"com.wjtest.{app}-now"
    if not qt_python():
        from . import QT_NEEDED
        raise WidgetError(f"the widget needs {QT_NEEDED}")
    home = {"WJTEST_HOME": str(layout.root)}
    logf = layout.state / f"{app}.log"
    offset = logf.stat().st_size if logf.exists() else 0
    if hostos.MACOS:
        dom = _mac_gui()
        if not dom:
            raise WidgetError("nobody is logged in at this Mac's screen")
        import plistlib
        f = layout.state / f"{app}-now.plist"
        with open(f, "wb") as out:
            plistlib.dump({"Label": now_label, "ProgramArguments": _argv(app), "RunAtLoad": True,
                           "ProcessType": "Interactive", "LimitLoadToSessionType": "Aqua",
                           "EnvironmentVariables": {"PATH": services.service_path(), **home},
                           "StandardOutPath": str(logf), "StandardErrorPath": str(logf)}, out)
        subprocess.run(["launchctl", "bootout", f"{dom}/{now_label}"], capture_output=True)
        r = subprocess.run(["launchctl", "bootstrap", dom, str(f)], capture_output=True, text=True)
        if r.returncode != 0:
            raise WidgetError(f"launchctl bootstrap: {(r.stderr or r.stdout).strip()}")
    else:
        env = session_env()
        if env is None:
            raise WidgetError("not in the desktop session at this computer's screen (start it from there, or "
                              "sign in at the screen)" if hostos.WINDOWS else
                              "nobody is logged in at this computer's desktop (no DISPLAY or WAYLAND_DISPLAY in "
                              "any of this user's processes)")
        full = {**os.environ, **env, **home}
        if shutil.which("systemd-run") and os.environ.get("XDG_RUNTIME_DIR") and \
                Path(os.environ["XDG_RUNTIME_DIR"], "systemd").exists():
            # A unit of its own: restarting wjtestd (its service's processes) leaves it running.
            subprocess.run(["systemctl", "--user", "reset-failed", f"{unit}.service"], capture_output=True)
            sets = [f"--setenv={k}={v}" for k, v in {**env, **home, "PATH": os.environ.get("PATH", "")}.items()]
            r = subprocess.run(["systemd-run", "--user", "--collect", "--quiet", f"--unit={unit}", *sets, *_argv(app)],
                               capture_output=True, text=True, env=full)
            if r.returncode != 0:
                raise WidgetError(f"systemd-run: {(r.stderr or r.stdout).strip()}")
        else:
            with open(logf, "ab") as log:
                hostos.popen_detached(_argv(app), daemon=True, env=full, stdin=subprocess.DEVNULL, stdout=log,
                                      stderr=log)
    for _ in range(40):
        if pids(app):
            return
        time.sleep(0.1)
    from ..host.diagnose import log_tail
    tail = log_tail(logf, offset, lines=5).strip() if logf.exists() else ""
    raise WidgetError(f"the {app} didn't stay up" + (f": {tail}" if tail else ""))


def stop(app: str = "widget") -> None:
    if hostos.MACOS:
        dom = _mac_gui()
        if dom:
            subprocess.run(["launchctl", "bootout", f"{dom}/com.wjtest.{app}-now"], capture_output=True)
            subprocess.run(["launchctl", "bootout", f"{dom}/{services.Launchd.LABELS[app]}"], capture_output=True)
    elif shutil.which("systemctl"):
        subprocess.run(["systemctl", "--user", "stop", f"wjtest-{app}.service"], capture_output=True)
    left = pids(app)
    for pid in left:
        try:
            hostos.terminate(pid)
        except OSError:
            pass
    for _ in range(30):
        if not pids(app):
            return
        time.sleep(0.1)


def restart_running(layout: config.Layout) -> list[str]:
    """The tray and the widget, each restarted if it runs (new code after an update); what
    couldn't be, said."""
    notes = []
    for app in ("tray", "widget"):
        if not pids(app):
            continue
        stop(app)
        try:
            start(layout, app)
            notes.append(f"{app} restarted")
        except WidgetError as e:
            notes.append(f"{app}: {e}")
    return notes


# ---- the tray, on by default -----------------------------------------------------------------------

def has_desktop() -> bool:
    """Whether this computer has a desktop: a Mac; Windows from its desktop session; a Linux one
    with a graphical session now, or desktop sessions installed (a display manager offers them)."""
    if hostos.MACOS:
        return True
    if session_env() is not None:            # Windows' desktop is {}: no environment to borrow
        return True
    return any(Path(d).is_dir() and any(Path(d).glob("*.desktop"))
               for d in ("/usr/share/xsessions", "/usr/share/wayland-sessions"))


def tray_wanted() -> bool:
    """The tray unless turned off: WJTEST_TRAY=off, or [host] tray = "off" (wjtest tray uninstall)."""
    v = os.environ.get("WJTEST_TRAY") or str(config.settings("host").get("tray", "on"))
    return v.strip().lower() not in ("off", "false", "0", "no")


def tray_default(layout: config.Layout) -> list[str]:
    """At wjtestd's start: on a computer with a desktop, the tray set to start at login (once:
    `wjtest tray uninstall` turns that off for good), and started now when someone is at the
    desktop and none runs. What it did, for wjtestd's log."""
    if not tray_wanted() or not has_desktop() or not qt_python():
        return []
    notes = []
    m = services.manager() or services.Systemd()
    if not m.path(services.TRAY).exists():
        env = {"WJTEST_HOME": str(layout.root)} if os.environ.get("WJTEST_HOME") else {}
        m.write(services.TRAY, _argv("tray"), env,
                log=layout.state / "tray.log" if m.name == "launchd" else None)
        notes.append(f"the tray starts at login from now on ({m.path(services.TRAY)}; wjtest tray uninstall: not)")
    at_desktop = _mac_gui() is not None if hostos.MACOS else session_env() is not None
    if at_desktop and not pids("tray"):
        try:
            start(layout, "tray")
            notes.append("tray started")
        except WidgetError as e:
            notes.append(f"the tray didn't start: {e}")
    return notes
