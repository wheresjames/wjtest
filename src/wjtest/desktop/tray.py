"""The tray icon: wjtestd on/off, the UI, the user's leases, notifications.

Standard library and Qt only (PySide6, or PyQt6), so `wjtest tray` can run it with the
system's Python and its distribution-packaged Qt. It talks to wjtestd over the Unix socket.

Whatever goes wrong (wjtestd not starting or stopping by itself, a failed request or job,
an error in the tray) goes to its error log (traylog.py): a notification, a red icon and
"Errors…" in the menu, which opens the details to copy or save.
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
import traceback
import webbrowser

try:  # PySide6 (what wjtest installs: LGPL, like Qt), else PyQt6 (a distribution's python3-pyqt6)
    from PySide6.QtCore import QLockFile, QPointF, Qt, QTimer
    from PySide6.QtGui import QAction, QActionGroup, QColor, QCursor, QIcon, QPainter, QPen, QPixmap
    from PySide6.QtWidgets import QApplication, QMenu, QSystemTrayIcon
except ImportError:  # pragma: no cover - whichever binding is installed
    from PyQt6.QtCore import QLockFile, QPointF, Qt, QTimer
    from PyQt6.QtGui import QAction, QActionGroup, QColor, QCursor, QIcon, QPainter, QPen, QPixmap
    from PyQt6.QtWidgets import QApplication, QMenu, QSystemTrayIcon

from .. import config
from ..client import Client, DaemonError
from ..cli.clientcmds import fmt_left, ui_url
from ..host import services
from .traylog import ErrorDialog, ErrorLog, diagnose, log_tail

COLORS = {"stopped": "#888888", "idle": "#3a7bd5", "leases": "#2e9e5b", "running": "#e0a020", "failed": "#d64545"}
POLL_MS = 3000
ASKING = "#ff2d75"     # the badge of an AI agent's request waiting for an answer
BLINK_MS = 700
START_WAIT_S = 25      # how long a start may take before it counts as failed (it may wait for a stopping daemon)


def icon(state: str, asking: bool = False) -> QIcon:
    """The icon in its state's colour; asking: an AI agent's request waits for the user (a badge,
    blinked by the tray while it waits)."""
    pm = QPixmap(64, 64)
    pm.fill(QColor(0, 0, 0, 0))
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(COLORS[state]))
    p.drawRoundedRect(4, 4, 56, 56, 14, 14)
    # The mark: a window with a tick in it, as the UI's header draws it.
    pen = QPen(QColor("#ffffff"), 4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawRoundedRect(13, 16, 38, 32, 5, 5)
    p.drawLine(13, 25, 51, 25)
    pen.setWidthF(5)
    p.setPen(pen)
    p.drawPolyline([QPointF(23, 36.5), QPointF(29, 42), QPointF(41, 30)])
    if asking:
        p.setPen(QPen(QColor("#ffffff"), 3))
        p.setBrush(QColor(ASKING))
        p.drawEllipse(QPointF(48, 16), 15, 15)
        p.setPen(QPen(QColor("#ffffff"), 5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawLine(QPointF(48, 9), QPointF(48, 17))
        p.drawPoint(QPointF(48, 24))
    p.end()
    return QIcon(pm)


def allow_choices() -> list[tuple[str, dict]]:
    """How long the menu allows: 30 min, 2 hours, the rest of the day (to midnight here), always."""
    now = time.localtime()
    to_midnight = max(1, min(1440, 1440 - (now.tm_hour * 60 + now.tm_min)))
    return [("30 min", {"minutes": 30}), ("2 hours", {"minutes": 120}), ("the rest of the day", {"minutes": to_midnight}),
            ("always", {"always": True})]


def allow_label(label: str, how: dict) -> str:
    return f"Allow for {label}" if "minutes" in how else "Allow always (until taken back)"


def allowance_text(a: dict) -> str:
    """A permission's line in the menu: its name and what's allowed now."""
    if a["always"]:
        how = "allowed always"
    elif a["until"]:
        s = max(0, int(a["until"] - time.time()))
        m = -(-s // 60)                             # minutes, rounded up
        how = f"allowed, {m // 60} h {m % 60} min left" if m >= 60 else f"allowed, {max(1, m)} min left"
    else:
        how = "asks first"
    return f"{'● ' if a['always'] or a['until'] else '○ '}{a['perm']}: {how}"


class Tray:
    def __init__(self, app: QApplication):
        self.app = app
        self.layout = config.Layout()
        self.client = Client(self.layout, origin="tray")
        self.tray = QSystemTrayIcon(icon("stopped"))
        self.menu = QMenu()
        # A Mac shows an attached menu on any click: there it's shown on a right click (on_click),
        # so a left click can open the page, as on Windows and Linux.
        if sys.platform != "darwin":
            self.tray.setContextMenu(self.menu)
        self.tray.activated.connect(self.on_click)
        self.last_event = -1
        self.failed_since_open = False
        self.errors = ErrorLog(self.layout, self.on_error)
        self.dialog: ErrorDialog | None = None
        self.was_alive: bool | None = None
        self.stop_requested = False
        self.starting: dict | None = None      # the start being watched
        self.after_start = None
        self.start_timer = QTimer()
        self.start_timer.timeout.connect(self.check_start)
        self.tray.messageClicked.connect(self.on_message_clicked)
        self.widget_state = {"running": False, "at_login": False, "stacking": "top"}
        self.menu.aboutToShow.connect(self.look_at_widget)
        self.menu_stale = False
        # Rebuilt after it closes (not in aboutToHide itself: a picked item is still to run then).
        self.menu.aboutToHide.connect(lambda: QTimer.singleShot(0, self.rebuild_if_stale))
        self.message_is_error = False
        self.message_run: str | None = None    # the run a notification is about (click: its page)
        self.message_page: str | None = None   # ... or the page it's about
        self.asks: list[dict] = []             # AI agents' requests, waiting for the user's answer
        self.asks_seen: set[str] = set()
        self.blink_on = False
        self.blink = QTimer()                  # the badge blinks while a request waits
        self.blink.timeout.connect(self.blink_icon)
        self.tray.show()
        self.timer = QTimer()
        self.timer.timeout.connect(self.refresh)
        self.timer.start(POLL_MS)
        self.refresh()

    # ---- actions --------------------------------------------------------------------------
    def service_installed(self) -> bool:
        m = services.manager()
        return bool(m and m.installed(services.DAEMON))

    @property
    def daemon_py(self) -> str:
        return os.environ.get("WJTEST_PYTHON") or sys.executable

    @property
    def log_path(self):
        return self.layout.state / "wjtestd.log"

    def start(self, then=None) -> None:
        """Starts wjtestd and watches it come up: if it exits or doesn't answer within
        START_WAIT_S, the error log gets why (its log since this start, or the service's)."""
        if then:
            self.after_start = then
        if self.starting:
            return
        try:
            self.layout.init()
            offset = self.log_path.stat().st_size if self.log_path.exists() else 0
        except OSError as e:
            self.error("Can't prepare wjtestd's directory", f"{self.layout.root}: {e}")
            return
        proc = None
        service = self.service_installed()
        try:
            if service:
                r = services.manager().start()
                if r.returncode != 0:
                    self.error("Could not start the wjtestd service",
                               f"{' '.join(r.args)}: exit {r.returncode}\n\n"
                               f"{(r.stderr + r.stdout).strip()}\n\n{self.journal()}")
                    return
            else:
                with open(self.log_path, "ab") as log:
                    from ..host import hostos
                    proc = hostos.popen_detached([self.daemon_py, "-m", "wjtest", "daemon", "run"], daemon=True,
                                                 stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                                 cwd=str(self.layout.root))
        except (OSError, subprocess.SubprocessError) as e:
            self.error("Could not start wjtestd", f"{self.daemon_py} -m wjtest daemon run: {e}")
            return
        self.starting = {"t0": time.time(), "offset": offset, "proc": proc, "service": service}
        self.stop_requested = False
        self.tray.setToolTip("wjtest: starting wjtestd…")
        self.start_timer.start(300)

    def check_start(self) -> None:
        st = self.starting
        if not st:
            self.start_timer.stop()
            return
        if self.client.alive():
            self.start_timer.stop()
            self.starting = None
            self.refresh()
            then, self.after_start = self.after_start, None
            if then:
                then()
            return
        proc = st["proc"]
        rc = proc.poll() if proc else None
        waited = time.time() - st["t0"]
        if rc is None and waited < START_WAIT_S:
            return
        self.start_timer.stop()
        self.starting = None
        self.after_start = None
        if proc and rc is None:
            title = f"wjtestd did not answer within {START_WAIT_S} s"
        elif proc:
            title = f"wjtestd exited at start (exit code {rc})"
        else:
            title = "The wjtestd service did not come up"
        out = log_tail(self.log_path, st["offset"])
        if st["service"]:
            out += "\n\n" + self.journal()
        self.error(title, f"{self.daemon_py} -m wjtest daemon run\nlog: {self.log_path}\n\n{out}",
                   hint=diagnose(out, self.daemon_py))
        self.refresh()

    def journal(self) -> str:
        m = services.manager()
        return m.logs() if m else ""

    def stop(self) -> None:
        self.stop_requested = True
        try:
            if self.service_installed():
                r = services.manager().stop()
                if r.returncode != 0:
                    self.error("Could not stop the wjtestd service", (r.stderr + r.stdout).strip())
            else:
                self.client.request("POST", "/daemon/stop", timeout=5)
        except (OSError, DaemonError, subprocess.SubprocessError) as e:
            self.error("Could not stop wjtestd", str(e))
        QTimer.singleShot(1000, self.refresh)

    def open_ui(self, page: str = "") -> None:
        if not self.client.alive():
            self.start(then=lambda: self.open_ui(page))   # once it is up; a failed start is reported instead
            return
        self.failed_since_open = False
        try:
            url = ui_url(self.layout, page, client=self.client)
        except (OSError, ValueError, KeyError, DaemonError) as e:
            self.error("Can't open the UI", f"wjtestd runs but gave no UI address "
                                            f"({self.layout.state / 'ui.json'}: {e}). Was it started with --no-ui?")
            return
        if not webbrowser.open(url):
            self.error("No web browser found to open the UI", f"open this address in a browser:\n{url}")

    def stop_run(self, rid: str) -> None:
        """Asks the run's terminal to stop it (as Ctrl+C there would)."""
        try:
            self.client.request("DELETE", f"/runs/{rid}", timeout=10)
        except (OSError, DaemonError) as e:
            self.error(f"Could not stop {rid}", str(e))
        self.refresh()

    def release(self, lid: str) -> None:
        try:
            self.client.request("DELETE", f"/leases/{lid}", timeout=10)
        except (OSError, DaemonError) as e:
            self.error(f"Could not release {lid}", str(e))
        self.refresh()

    # ---- the desktop widget (widgetctl.py) ------------------------------------------------
    def look_at_widget(self) -> None:
        """Whether it runs and starts at login: read as the menu opens (not every refresh)."""
        from . import widgetctl
        try:
            m = services.manager() or services.Systemd()
            from . import widgetmodel
            self.widget_state = {"running": bool(widgetctl.pids()), "at_login": m.path(services.WIDGET).exists(),
                                 "stacking": widgetmodel.load_settings()["stacking"]}
        except OSError:
            return
        for a, key in ((getattr(self, "w_show", None), "running"), (getattr(self, "w_login", None), "at_login")):
            if a is not None:
                a.setChecked(self.widget_state[key])
        for v, a in getattr(self, "w_stack", {}).items():
            a.setChecked(self.widget_state["stacking"] == v)

    def widget_show(self, on: bool) -> None:
        from . import widgetctl
        try:
            widgetctl.start(self.layout) if on else widgetctl.stop()
        except (widgetctl.WidgetError, OSError, subprocess.SubprocessError) as e:
            self.error("Could not start the widget" if on else "Could not stop the widget", str(e))
        self.look_at_widget()

    def widget_stacking(self, stacking: str) -> None:
        from . import widgetctl
        try:
            widgetctl.set_stacking(stacking)
        except (widgetctl.WidgetError, OSError) as e:
            self.error("Could not change where the widget stays", str(e))
        self.look_at_widget()

    def widget_login(self, on: bool) -> None:
        from . import widgetctl
        try:
            widgetctl.set_login(on, self.layout)
        except OSError as e:
            self.error("Could not change whether the widget starts at login", str(e))
        self.look_at_widget()

    # ---- errors ---------------------------------------------------------------------------
    def error(self, title: str, detail: str = "", hint: str = "") -> None:
        self.errors.add(title, detail, hint)

    def on_error(self, entry) -> None:
        """A new error: a notification (click it for the details), a red icon, the menu."""
        if entry is not None:
            self.message_is_error = True
            self.tray.showMessage("wjtest: error", f"{entry.title}\n(click for details)",
                                  QSystemTrayIcon.MessageIcon.Critical, 10000)
        if self.dialog and self.dialog.isVisible():
            self.dialog.reload()
        self.refresh_icon()

    def on_message_clicked(self) -> None:
        if self.message_is_error:
            self.show_errors()
        elif self.message_run:
            self.open_ui(f"run/{self.message_run}")
        elif self.message_page:
            self.open_ui(self.message_page)

    def answer(self, rid: str, grant: bool, how: dict | None = None) -> None:
        """An agent's request: allowed (for agents.GRANT_MIN minutes, or `how`: {minutes} or
        {always: true}) or refused."""
        try:
            self.client.request("POST", f"/agents/requests/{rid}", {"grant": grant, **(how or {})}, timeout=10)
        except (OSError, DaemonError) as e:
            self.error("Could not answer the agent's request", str(e))
        self.refresh()

    def set_allowance(self, perm: str, how: dict | None) -> None:
        """What every agent may do: {minutes}, {add_minutes}, {always: true}; None takes it back."""
        try:
            if how is None:
                self.client.request("DELETE", f"/agents/allowances/{perm}", timeout=10)
            else:
                self.client.request("POST", f"/agents/allowances/{perm}", how, timeout=10)
        except (OSError, DaemonError) as e:
            self.error("Could not change what AI agents may do", str(e))
        self.refresh()

    def show_errors(self) -> None:
        if self.dialog is None:
            self.dialog = ErrorDialog(self.errors)
        self.dialog.present()
        self.refresh_icon()
        self.rebuild_menu()

    def excepthook(self, kind, value, tb) -> None:
        """An error in the tray itself: logged rather than ending it."""
        self.error(f"Internal error in the tray: {kind.__name__}: {value}",
                   "".join(traceback.format_exception(kind, value, tb)))

    def on_click(self, reason) -> None:
        # A left click opens the page; a right click (or Control-click) the menu, which Windows
        # and Linux show themselves (setContextMenu) and a Mac's tray here, under the icon.
        R = QSystemTrayIcon.ActivationReason
        mac = sys.platform == "darwin"
        ctrl = mac and bool(QApplication.keyboardModifiers() & Qt.KeyboardModifier.MetaModifier)  # Qt's Meta: the Control key
        if reason == R.Trigger and not ctrl:
            self.open_ui()
        elif mac and (reason == R.Context or ctrl):
            at = self.tray.geometry()
            self.menu.popup(at.bottomLeft() if at.isValid() else QCursor.pos())

    # ---- state ----------------------------------------------------------------------------
    def refresh(self) -> None:
        alive = self.client.alive()
        if not alive:
            self.asks = []
        leases, jobs = [], []
        self.runs: list[dict] = []
        if alive:
            try:
                leases = self.client.request("GET", "/leases", timeout=5)
                jobs = self.client.request("GET", "/jobs?limit=10", timeout=5)
                self.runs = [x for x in self.client.request("GET", "/runs?limit=20", timeout=5)
                             if x["state"] in ("running", "queued")]
                self.notify()
                self.notify_asks()
            except (OSError, DaemonError) as e:
                self.error("wjtestd answered with an error", f"{type(e).__name__}: {e}")
                alive = False
        if self.was_alive and not alive and not self.stop_requested and not self.starting:
            self.error("wjtestd stopped unexpectedly", f"log: {self.log_path}\n\n{log_tail(self.log_path, lines=60)}",
                       hint=diagnose(log_tail(self.log_path, lines=60), self.daemon_py))
        if alive:
            self.stop_requested = False
        self.was_alive = alive
        self.state = (alive, leases, jobs)
        self.refresh_icon()
        self.rebuild_menu()

    def refresh_icon(self) -> None:
        alive, leases, jobs = getattr(self, "state", (False, [], []))
        mine = [x for x in leases if not x["target"].startswith("container:")]
        running = [j for j in jobs if j["state"] in ("running", "queued")] + getattr(self, "runs", [])
        if self.errors.unseen or (alive and self.failed_since_open):
            state = "failed"
        elif not alive:
            state = "stopped"
        elif running:
            state = "running"
        elif mine:
            state = "leases"
        else:
            state = "idle"
        self.state_name = state
        if self.asks and not self.blink.isActive():
            self.blink_on = True
            self.blink.start(BLINK_MS)
        elif not self.asks and self.blink.isActive():
            self.blink.stop()
            self.blink_on = False
        shown = (state, self.blink_on)
        if shown != getattr(self, "icon_state", None):     # re-sent only on change (a panel redraws)
            self.icon_state = shown
            self.tray.setIcon(icon(state, self.blink_on))
        if self.starting:
            tip = "wjtest: starting wjtestd…"
        else:
            tip = "wjtest: " + ("wjtestd stopped" if not alive else
                                f"{len(mine)} lease(s), {len(running)} job(s) or run(s) running")
        if self.errors.unseen:
            tip += f"; {self.errors.unseen} new error(s)"
        if self.asks:
            tip = f"wjtest: an AI agent asks to be allowed ({len(self.asks)}): see the menu. " + tip.removeprefix("wjtest: ")
        if tip != self.tray.toolTip():
            self.tray.setToolTip(tip)

    def blink_icon(self) -> None:
        self.blink_on = not self.blink_on
        shown = (getattr(self, "state_name", "idle"), self.blink_on)
        if shown != getattr(self, "icon_state", None):
            self.icon_state = shown
            self.tray.setIcon(icon(*shown))

    def rebuild_menu(self) -> None:
        # Never while it's open: clearing it deletes the submenu under the mouse (the refresh
        # runs every POLL_MS). It's rebuilt as it closes instead.
        if self.menu.isVisible():
            self.menu_stale = True
            return
        self.menu_stale = False
        alive, leases, jobs = getattr(self, "state", (False, [], []))
        mine = [x for x in leases if not x["target"].startswith("container:")]
        running = [j for j in jobs if j["state"] in ("running", "queued")]
        self.build_menu(alive, mine, running)

    def rebuild_if_stale(self) -> None:
        if self.menu_stale:
            self.rebuild_menu()

    def notify(self) -> None:
        r = self.client.request("GET", f"/events/poll?since={self.last_event}", timeout=5)
        first = self.last_event < 0
        self.last_event = r["last"]
        if first:
            return
        for e in r["events"]:
            if e["kind"] == "lease" and e.get("event") in ("granted", "warning", "expired"):
                lease = e["lease"]
                if lease["target"].startswith("container:"):
                    continue
                text = {"granted": f"{lease['ref']} is ready",
                        "warning": f"{lease['ref']}: lease ends soon ({e.get('detail')})",
                        "expired": f"{lease['ref']}: lease ended ({e.get('detail')})"}[e["event"]]
                self.message_is_error = False
                self.message_run = self.message_page = None
                self.tray.showMessage("wjtest", text)
            elif e["kind"] == "agent" and e.get("event") == "allowance-ending":
                self.message_is_error, self.message_run, self.message_page = False, None, "agents"
                self.tray.showMessage("wjtest: an allowance for AI agents ends soon",
                                      f"{e.get('perm')}: {e.get('what', '')}, for {max(1, int(e.get('left', 0)) // 60)} more min. "
                                      "More time: the tray's menu (AI agents may…), or click for the Agents page.",
                                      QSystemTrayIcon.MessageIcon.Warning, 20000)
            elif e["kind"] == "run" and e.get("event") == "ended":
                self.run_ended(e)
            elif e["kind"] == "job" and e.get("state") in ("done", "failed"):
                if e["state"] == "failed":
                    self.failed_since_open = True
                    self.error(f"Job failed: {e['title']}", self.job_log(e["id"]))
                else:
                    self.message_is_error = False
                    self.message_run = self.message_page = None
                    self.tray.showMessage("wjtest", f"{e['title']}: finished")

    def notify_asks(self) -> None:
        """A new request of an AI agent's: said once (click: the Agents page, where it's answered)."""
        try:
            self.asks = self.client.request("GET", "/agents/requests", timeout=5)
        except DaemonError:                        # an older wjtestd
            self.asks = []
        try:
            self.allowances = self.client.request("GET", "/agents/allowances", timeout=5)
        except DaemonError:
            self.allowances = []
        for r in self.asks:
            if r["id"] not in self.asks_seen:
                self.asks_seen.add(r["id"])
                self.message_is_error, self.message_run, self.message_page = False, None, "agents"
                self.tray.showMessage("wjtest: an AI agent asks to be allowed", f"{r['agent'].split(':')[0]}: {r['why']}. "
                                      "Allow it? (the tray's menu, or click for the Agents page)",
                                      QSystemTrayIcon.MessageIcon.Warning, 30000)

    def run_ended(self, e: dict) -> None:
        """A run longer than a minute ended: say how; click: its page."""
        try:
            run = self.client.request("GET", f"/runs/{e['id']}", timeout=5)
        except (OSError, DaemonError):
            return
        if (run.get("ended") or time.time()) - run["created"] < 60:
            return
        t = run.get("tests") or {}
        how = {"done": "passed", "failed": "failed", "cancelled": "stopped", "lost": "lost"}.get(run["state"], run["state"])
        if t:
            how += f": {t.get('passed', 0)} passed" + (f", {t['failed']} failed" if t.get("failed") else "")
        elif run.get("rc") not in (None, 0):
            how += f" (exit {run['rc']})"
        self.message_is_error = False
        self.message_run, self.message_page = run["id"], None
        bad = run["state"] in ("failed", "lost")
        self.tray.showMessage(f"wjtest: {run.get('name', run['id'])} on {(run.get('target') or {}).get('name', '')}",
                              how + "\n(click for the run)", QSystemTrayIcon.MessageIcon.Warning if bad
                              else QSystemTrayIcon.MessageIcon.Information, 10000)

    def job_log(self, jid: str) -> str:
        try:
            raw = self.client.request("GET", f"/jobs/{jid}/log", timeout=10)
        except (OSError, DaemonError) as e:
            return f"{jid}: no log ({e})"
        text = raw.decode(errors="replace") if isinstance(raw, bytes) else str(raw)
        tail = "\n".join(text.strip().splitlines()[-60:])
        return f"{jid} (all of it: wjtest job {jid}, or the UI's Jobs page)\n\n{tail}"

    def build_menu(self, alive: bool, leases: list[dict], running: list[dict]) -> None:
        """The menu, rebuilt only when what's in it changes (a lease, run or job comes or goes,
        wjtestd starts or stops); otherwise its texts are updated in place. A desktop that draws
        the menu itself (StatusNotifierItem: XFCE, KDE, GNOME's AppIndicator) closes an open
        submenu whenever the menu is rebuilt, and the refresh runs every POLL_MS."""
        runs = getattr(self, "runs", [])[:5]
        jobs = [j for j in running if not j.get("set")][:5]
        daemon = "starting" if self.starting else "stop" if alive else "start"
        asks = getattr(self, "asks", [])[:5]
        allowed = getattr(self, "allowances", []) if alive else []
        key = (tuple(x["id"] for x in leases), tuple(x["id"] for x in runs), tuple(j["id"] for j in jobs), daemon,
               tuple(r["id"] for r in asks), tuple((a["perm"], a["always"], bool(a["until"])) for a in allowed))
        texts = {f"lease:{x['id']}": f"{x['ref']}  ({x['state']}, {fmt_left(x)})" for x in leases}
        texts.update({f"run:{x['id']}": f"▶ {x.get('name', x['id'])} on {(x.get('target') or {}).get('name', '')}"
                      + (f"  ({x['status']})" if x.get("status") else "") for x in runs})
        texts.update({f"job:{j['id']}": f"▶ {j['title']}" for j in jobs})
        texts.update({f"allow:{a['perm']}": allowance_text(a) for a in allowed})
        n = len(self.errors.entries)
        texts["errors"] = f"Errors ({n})…" if n else "Errors…"
        if key == getattr(self, "menu_key", None):
            for k, text in texts.items():
                a = self.menu_items.get(k)
                if a is not None and a.text() != text:
                    a.setText(text)
            self._errors_bold()
            return
        self.menu_key = key
        self.menu_items: dict[str, QAction] = {}
        m = self.menu
        m.clear()
        a = QAction("Open wjtest", m)
        a.triggered.connect(self.open_ui)
        m.addAction(a)
        m.addSeparator()
        for r in asks:
            sub = m.addMenu(f"⚠ {r['agent'].split(':')[0]} asks: {r['why'][:60]}")
            yes = QAction("Allow for 30 min", sub)
            yes.triggered.connect(lambda _=False, rid=r["id"]: self.answer(rid, True))
            sub.addAction(yes)
            for label, how in allow_choices()[1:]:
                a = QAction(allow_label(label, how), sub)
                a.triggered.connect(lambda _=False, rid=r["id"], h=how: self.answer(rid, True, h))
                sub.addAction(a)
            sub.addSeparator()
            no = QAction("Refuse", sub)
            no.triggered.connect(lambda _=False, rid=r["id"]: self.answer(rid, False))
            sub.addAction(no)
        if asks:
            m.addSeparator()
        if allowed:
            agm = m.addMenu("AI agents may…")
            for a in allowed:
                sub = agm.addMenu(texts[f"allow:{a['perm']}"])
                self.menu_items[f"allow:{a['perm']}"] = sub.menuAction()
                if a["until"] and not a["always"]:
                    more = QAction("Add 30 min", sub)
                    more.triggered.connect(lambda _=False, p=a["perm"]: self.set_allowance(p, {"add_minutes": 30}))
                    sub.addAction(more)
                    sub.addSeparator()
                if not a["always"]:
                    for label, how in allow_choices():
                        x = QAction(allow_label(label, how), sub)
                        x.triggered.connect(lambda _=False, p=a["perm"], h=how: self.set_allowance(p, h))
                        sub.addAction(x)
                if a["always"] or a["until"]:
                    sub.addSeparator()
                    back = QAction("Take back", sub)
                    back.triggered.connect(lambda _=False, p=a["perm"]: self.set_allowance(p, None))
                    sub.addAction(back)
            agm.addSeparator()
            page = QAction("Open the AI agents page", agm)
            page.triggered.connect(lambda _=False: self.open_ui("agents"))
            agm.addAction(page)
            m.addSeparator()
        if leases:
            for x in leases:
                sub = m.addMenu(texts[f"lease:{x['id']}"])
                self.menu_items[f"lease:{x['id']}"] = sub.menuAction()
                rel = QAction("Release", sub)
                rel.triggered.connect(lambda _=False, lid=x["id"]: self.release(lid))
                sub.addAction(rel)
        else:
            none = QAction("No leases", m)
            none.setEnabled(False)
            m.addAction(none)
        for x in runs:
            sub = m.addMenu(texts[f"run:{x['id']}"])
            self.menu_items[f"run:{x['id']}"] = sub.menuAction()
            op = QAction("Open", sub)
            op.triggered.connect(lambda _=False, rid=x["id"]: self.open_ui(f"run/{rid}"))
            sub.addAction(op)
            st = QAction("Stop", sub)
            st.triggered.connect(lambda _=False, rid=x["id"]: self.stop_run(rid))
            sub.addAction(st)
        for j in jobs:
            ja = QAction(texts[f"job:{j['id']}"], m)
            ja.setEnabled(False)
            m.addAction(ja)
            self.menu_items[f"job:{j['id']}"] = ja
        m.addSeparator()
        m.addMenu(self.widget_menu())
        m.addSeparator()
        if self.starting:
            s = QAction("Starting wjtestd…", m)
            s.setEnabled(False)
        elif alive:
            s = QAction("Stop wjtestd", m)
            s.triggered.connect(self.stop)
        else:
            s = QAction("Start wjtestd", m)
            s.triggered.connect(lambda _=False: self.start())
        m.addAction(s)
        e = QAction(texts["errors"], m)
        e.triggered.connect(self.show_errors)
        m.addAction(e)
        self.menu_items["errors"] = e
        self._errors_bold()
        q = QAction("Quit tray", m)
        q.triggered.connect(self.app.quit)
        m.addAction(q)

    def _errors_bold(self) -> None:
        e = self.menu_items.get("errors")
        if e is not None and e.font().bold() != bool(self.errors.unseen):
            f = e.font()
            f.setBold(bool(self.errors.unseen))
            e.setFont(f)

    def widget_menu(self) -> QMenu:
        """The Desktop widget submenu: made once, kept across rebuilds (it's no child of the
        main menu, so clearing that leaves it); its checks are set as the menu opens."""
        if getattr(self, "w_menu", None) is not None:
            return self.w_menu
        w = self.w_menu = QMenu("Desktop widget")
        self.w_show = QAction("Show widget", w)
        self.w_show.setCheckable(True)
        self.w_show.setChecked(self.widget_state["running"])
        self.w_show.setToolTip("who tests what on this computer, its load, the lab: on the desktop")
        self.w_show.triggered.connect(self.widget_show)
        w.addAction(self.w_show)
        self.w_login = QAction("Start at login", w)
        self.w_login.setCheckable(True)
        self.w_login.setChecked(self.widget_state["at_login"])
        self.w_login.triggered.connect(self.widget_login)
        w.addAction(self.w_login)
        w.addSeparator()
        group = QActionGroup(w)
        self.w_stack = {}
        for v, label in (("top", "Always on top"), ("normal", "Among other windows"), ("below", "Below other windows")):
            a = QAction(label, w)
            a.setCheckable(True)
            a.setChecked(self.widget_state.get("stacking", "top") == v)
            a.triggered.connect(lambda _=False, v=v: self.widget_stacking(v))
            group.addAction(a)
            w.addAction(a)
            self.w_stack[v] = a
        return w

def main() -> int:
    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    from ..host import hostos
    hostos.hide_from_dock()                    # macOS: a menu-bar item only, no Dock icon
    if not QSystemTrayIcon.isSystemTrayAvailable():
        print("wjtest tray: this desktop has no system tray", file=sys.stderr)
        return 1
    # One tray: at login its login entry and wjtestd may both start one at once.
    state = config.Layout().state
    state.mkdir(parents=True, exist_ok=True)
    lock = QLockFile(str(state / "tray.lock"))
    lock.setStaleLockTime(0)                   # held while it runs; a dead one's is taken over
    if not lock.tryLock(100):
        print("wjtest tray: already running", file=sys.stderr)
        return 0
    t = Tray(app)
    sys.excepthook = t.excepthook
    rc = app.exec()
    lock.unlock()
    return rc


if __name__ == "__main__":
    sys.exit(main())
