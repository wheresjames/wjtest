"""wjtestd and the tray as services of the user's session: systemd user units on Linux,
launchd agents on macOS, the Startup folder on Windows. One interface, used by `wjtest service`,
`wjtest tray install`, `wjtest dev reload` and the tray.

Two jobs:
    daemon   wjtestd, kept running (restarted when it fails), started with the session
    tray     the tray, started at login (systemd: an XDG autostart entry, not a unit)
    widget   the desktop widget, started at login (the same)

WJTEST_SERVICE_MANAGER=systemd|launchd|windows picks a back end (tests use it); by default it's
launchd on macOS, systemd where systemctl is.
"""

from __future__ import annotations

import os
import plistlib
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

from . import hostos
from .. import ui

DAEMON, TRAY, WIDGET = "daemon", "tray", "widget"
AT_LOGIN = (TRAY, WIDGET)       # started with the desktop session, not kept running
COMMENTS = {TRAY: "wjtest tray: test machines, leases and the UI",
            WIDGET: "wjtest widget: who tests what on this computer, its load, the lab"}


class Manager:
    name = ""

    def path(self, job: str) -> Path:
        raise NotImplementedError

    def installed(self, job: str = DAEMON) -> bool:
        return self.path(job).exists()

    def write(self, job: str, argv: list[str], env: dict[str, str], log: Path | None = None) -> Path:
        """Writes the job's definition (installing it); nothing is started."""
        raise NotImplementedError

    def reload(self) -> None:
        """Makes the manager read definitions written since (systemd's daemon-reload)."""

    def active(self, job: str = DAEMON) -> bool:
        raise NotImplementedError

    def enable(self, job: str = DAEMON) -> None:
        """Starts with the session from now on."""

    def start(self, job: str = DAEMON) -> subprocess.CompletedProcess:
        raise NotImplementedError

    def restart(self, job: str = DAEMON) -> subprocess.CompletedProcess:
        raise NotImplementedError

    def stop(self, job: str = DAEMON) -> subprocess.CompletedProcess:
        raise NotImplementedError

    def remove(self, job: str = DAEMON) -> None:
        """Stops the job and removes its definition."""
        raise NotImplementedError

    def status(self, job: str = DAEMON) -> int:
        raise NotImplementedError

    def logs(self, job: str = DAEMON, lines: int = 40) -> str:
        """The manager's own record of the job (the journal), "" when it keeps none."""
        return ""

    def logs_hint(self, job: str = DAEMON) -> str:
        """Where to look when the job didn't come up, for an error message."""
        return ""


def _run(*args: str, quiet: bool = True, timeout: float = 60) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(args, capture_output=quiet, text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError) as e:
        return subprocess.CompletedProcess(args, 127, "", str(e))


# ---- systemd -------------------------------------------------------------------------------

class Systemd(Manager):
    name = "systemd"
    UNIT = "wjtestd.service"

    def path(self, job: str) -> Path:
        base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
        if job in AT_LOGIN:
            return base / "autostart" / f"wjtest-{job}.desktop"
        return base / "systemd" / "user" / self.UNIT

    def write(self, job: str, argv: list[str], env: dict[str, str], log: Path | None = None) -> Path:
        f = self.path(job)
        f.parent.mkdir(parents=True, exist_ok=True)
        if job in AT_LOGIN:
            pre = ("env " + " ".join(f"{k}={shlex.quote(v)}" for k, v in env.items()) + " ") if env else ""
            f.write_text(f"""[Desktop Entry]
Type=Application
Name={"wjtest" if job == TRAY else "wjtest widget"}
Comment={COMMENTS[job]}
Exec={pre}{shlex.join(argv)}
Icon=computer
Terminal=false
X-GNOME-Autostart-enabled=true
""")
            return f
        envs = "".join(f"Environment={k}={v}\n" for k, v in env.items())
        f.write_text(f"""[Unit]
Description=wjtest daemon (leases, instances and jobs for wjtest)

[Service]
ExecStart={" ".join(argv)}
{envs}Restart=on-failure
# Stopping or restarting it stops wjtestd alone: the VMs it started (QEMU, swtpm, virtiofsd)
# are in its control group too, and systemd's default (control-group) would end them all.
# wjtestd ends its own jobs as it stops (daemon/jobs.py, Jobs.shutdown).
KillMode=process

[Install]
WantedBy=default.target
""")
        return f

    def reload(self) -> None:
        _run("systemctl", "--user", "daemon-reload")

    def active(self, job: str = DAEMON) -> bool:
        return _run("systemctl", "--user", "is-active", "--quiet", self.UNIT).returncode == 0

    def enable(self, job: str = DAEMON) -> None:
        _run("systemctl", "--user", "enable", "--quiet", self.UNIT)
        if job == DAEMON:
            self.linger()

    @staticmethod
    def linger() -> None:
        """A computer used for physical machines only (a Raspberry Pi testing on itself) often
        boots without anyone logging in: its user's services, wjtestd among them, start at boot
        then (systemd's lingering). Elsewhere it's left as it is: they start at login."""
        import getpass

        from .. import config
        if config.features() != {"physical"}:
            return
        me = getpass.getuser()
        r = _run("loginctl", "show-user", me, "--property=Linger", "--value")
        if r.stdout.strip() == "yes":
            return
        if _run("loginctl", "enable-linger", me).returncode == 0:
            ui.log(f"wjtestd starts at boot now, before anyone logs in (loginctl enable-linger {me})")
        else:
            ui.warn(f"wjtestd starts when {me} logs in; to start it at boot: sudo loginctl enable-linger {me}")

    def start(self, job: str = DAEMON) -> subprocess.CompletedProcess:
        return _run("systemctl", "--user", "start", self.UNIT, timeout=30)

    def restart(self, job: str = DAEMON) -> subprocess.CompletedProcess:
        return _run("systemctl", "--user", "restart", self.UNIT)

    def stop(self, job: str = DAEMON) -> subprocess.CompletedProcess:
        return _run("systemctl", "--user", "stop", self.UNIT)

    def remove(self, job: str = DAEMON) -> None:
        if job == DAEMON:
            _run("systemctl", "--user", "disable", "--now", self.UNIT)
        self.path(job).unlink(missing_ok=True)
        if job == DAEMON:
            self.reload()

    def status(self, job: str = DAEMON) -> int:
        return _run("systemctl", "--user", "status", "--no-pager", self.UNIT, quiet=False).returncode

    def logs(self, job: str = DAEMON, lines: int = 40) -> str:
        if not shutil.which("journalctl"):
            return ""
        r = _run("journalctl", "--user", "-u", self.UNIT, "-n", str(lines), "--no-pager")
        return f"journalctl --user -u {self.UNIT}:\n" + (r.stdout or r.stderr).strip()

    def logs_hint(self, job: str = DAEMON) -> str:
        return "journalctl --user -u wjtestd -n 30"


# ---- launchd -------------------------------------------------------------------------------

class Launchd(Manager):
    """Per-user agents in ~/Library/LaunchAgents. Loaded ("bootstrapped") means started (RunAtLoad);
    stopping unloads it ("bootout"), and macOS loads it again at the next login, as a stopped
    but enabled systemd unit starts with the next session."""
    name = "launchd"
    LABELS = {DAEMON: "com.wjtest.wjtestd", TRAY: "com.wjtest.tray", WIDGET: "com.wjtest.widget"}

    def __init__(self, home: Path | None = None):
        self.home = home                         # another user's (node install), else this user's

    def path(self, job: str) -> Path:
        return self.label_path(self.LABELS[job])

    def label_path(self, label: str) -> Path:
        return (self.home or Path.home()) / "Library" / "LaunchAgents" / f"{label}.plist"

    def domain(self) -> str:
        """gui/<uid> in a desktop session (where agents normally live), else user/<uid>
        (over SSH with nobody logged in at the screen)."""
        uid = os.getuid()
        return f"gui/{uid}" if _run("launchctl", "print", f"gui/{uid}").returncode == 0 else f"user/{uid}"

    def target(self, job: str) -> str:
        return f"{self.domain()}/{self.LABELS[job]}"

    def write(self, job: str, argv: list[str], env: dict[str, str], log: Path | None = None,
              gui_only: bool = False) -> Path:
        return self.write_label(self.LABELS[job], argv, env, log, keep_alive="failed" if job == DAEMON else False,
                                interactive=job in AT_LOGIN, gui_only=gui_only or job == WIDGET)

    def write_label(self, label: str, argv: list[str], env: dict[str, str], log: Path | None = None,
                    keep_alive: bool | str = False, interactive: bool = False, gui_only: bool = False) -> Path:
        """An agent's plist. keep_alive: True (always running), "failed" (restarted when it fails, as
        systemd's Restart=on-failure) or False. gui_only: loaded only in a desktop session (Aqua),
        not in a background one, so it runs once, at the user's login."""
        f = self.label_path(label)
        f.parent.mkdir(parents=True, exist_ok=True)
        plist: dict = {
            "Label": label,
            "ProgramArguments": argv,
            "RunAtLoad": True,
            "EnvironmentVariables": {"PATH": service_path(self.home), **env},
            "ProcessType": "Interactive" if interactive else "Standard",
        }
        if keep_alive:
            plist["KeepAlive"] = {"SuccessfulExit": False} if keep_alive == "failed" else True
            plist["ThrottleInterval"] = 5
        if gui_only:
            plist["LimitLoadToSessionType"] = "Aqua"
        if log:
            plist["StandardOutPath"] = plist["StandardErrorPath"] = str(log)
        with open(f, "wb") as out:
            plistlib.dump(plist, out)
        return f

    def loaded(self, job: str) -> bool:
        return _run("launchctl", "print", self.target(job)).returncode == 0

    def active(self, job: str = DAEMON) -> bool:
        r = _run("launchctl", "print", self.target(job))
        return r.returncode == 0 and "state = running" in r.stdout

    def start(self, job: str = DAEMON) -> subprocess.CompletedProcess:
        if self.loaded(job):
            return _run("launchctl", "kickstart", self.target(job))
        return _run("launchctl", "bootstrap", self.domain(), str(self.path(job)))

    def restart(self, job: str = DAEMON) -> subprocess.CompletedProcess:
        # Unload and load again, so a changed definition (a new Python, PATH) takes effect.
        if self.loaded(job):
            _run("launchctl", "bootout", self.target(job))
            for _ in range(50):                 # bootout returns before the job has quite gone
                if not self.loaded(job):
                    break
                _sleep(0.1)
        return _run("launchctl", "bootstrap", self.domain(), str(self.path(job)))

    def stop(self, job: str = DAEMON) -> subprocess.CompletedProcess:
        if not self.loaded(job):
            return subprocess.CompletedProcess([], 0, "", "")
        return _run("launchctl", "bootout", self.target(job))

    def remove(self, job: str = DAEMON) -> None:
        self.stop(job)
        self.path(job).unlink(missing_ok=True)

    def status(self, job: str = DAEMON) -> int:
        return _run("launchctl", "print", self.target(job), quiet=False).returncode

    def logs_hint(self, job: str = DAEMON) -> str:
        return f"launchctl print {self.target(job)}, and wjtestd's log in WJTEST_HOME/state/wjtestd.log"


# ---- Windows -------------------------------------------------------------------------------

# The loop that keeps wjtestd running on Windows (nodewin, services): exit 0 (a stop) ends it;
# 75 starts it again at once (an update, Restart wjtest: daemon.server.RESTART_EXIT); anything
# else (it failed) after 10 s. ping waits: `timeout` needs a console, which a task hasn't.
# cmd.exe reads a .cmd in the console's code page (437 and the like), not the ANSI one Python
# writes in: a path with "ë" in it (C:\Users\Zoë\...) came out wrong, and wjtestd didn't start.
# UTF-8 both ways (chcp 65001 before any path); a .vbs is read as UTF-16 when it has a BOM.
CMD_HEAD = "@echo off\r\nchcp 65001 >nul\r\n"
CMD_ENCODING = "utf-8"
VBS_ENCODING = "utf-16"         # with a BOM: wscript reads any name

LOOP_TAIL = ("set code=%ERRORLEVEL%\r\n"
             "if %code%==0 exit /b 0\r\n"
             "if not %code%==75 ping -n 11 127.0.0.1 >nul\r\n"
             "goto run\r\n")


def vbs_quote(s: str) -> str:
    return '"' + s.replace('"', '""') + '"'


def windows_launcher(argv: list[str], env: dict[str, str], log: Path | None) -> str:
    """A VBScript that starts argv with no window, env set, its output appended to log:
    what the Startup folder runs at login (wscript.exe, no console)."""
    import subprocess as sp
    line = sp.list2cmdline(argv)
    if log:
        # cmd /c ""prog" args >> "log" 2>&1": cmd's own rule for a quoted command line.
        line = f'cmd /c "{line} >> "{log}" 2>&1"'
    out = ['Set sh = CreateObject("WScript.Shell")']
    out += [f'sh.Environment("Process")({vbs_quote(k)}) = {vbs_quote(v)}' for k, v in env.items()]
    out.append(f"sh.Run {vbs_quote(line)}, 0, False")
    return "\r\n".join(out) + "\r\n"


class Windows(Manager):
    """The user's Startup folder: a hidden-window launcher per job, run at their login. Not a
    logon Scheduled Task, which needs an administrator to create; so no restart when wjtestd
    fails (it doesn't, as a rule; the tray starts it again when asked)."""
    name = "windows"
    MODULES = {DAEMON: ("daemon", "run"), TRAY: ("tray",), WIDGET: ("widget",)}

    def path(self, job: str) -> Path:
        appdata = Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming")
        return appdata / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup" / f"wjtest-{job}.vbs"

    def write(self, job: str, argv: list[str], env: dict[str, str], log: Path | None = None) -> Path:
        f = self.path(job)
        f.parent.mkdir(parents=True, exist_ok=True)
        if job in AT_LOGIN and argv and argv[0].lower().endswith("python.exe"):
            gui = str(Path(argv[0]).with_name("pythonw.exe"))      # no console for a window's app
            argv = [gui if os.path.isfile(gui) else argv[0], *argv[1:]]
        if job == DAEMON and log:
            # The daemon through a loop of its own: it exits 75 to start again (an update, Restart
            # wjtest), as Windows has no execv (server.RESTART_EXIT).
            import subprocess as sp
            loop = log.parent / "wjtestd-start.cmd"
            loop.write_text(CMD_HEAD + "set WJTEST_SUPERVISED=1\r\n:run\r\n"
                            f'{sp.list2cmdline(argv)} >> "{log}" 2>&1\r\n' + LOOP_TAIL, newline="", encoding=CMD_ENCODING)
            argv, log = ["cmd.exe", "/c", str(loop)], None
        f.write_text(windows_launcher(argv, env, log if job == DAEMON else None), newline="", encoding=VBS_ENCODING)
        return f

    def _pids(self, job: str) -> list[int]:
        want = self.MODULES[job]
        out = []
        for pid in hostos.user_pids():
            cmd = hostos.proc_cmdline(pid) or []
            if pid != os.getpid() and "wjtest" in cmd and cmd[cmd.index("wjtest") + 1:][:len(want)] == list(want):
                out.append(pid)
        return out

    def active(self, job: str = DAEMON) -> bool:
        return bool(self._pids(job))

    def start(self, job: str = DAEMON) -> subprocess.CompletedProcess:
        f = self.path(job)
        if not f.exists():
            return subprocess.CompletedProcess([str(f)], 1, "", f"{f} isn't there (wjtest service install)")
        # As at login, out of this console's job: what an SSH session started would end with it.
        hostos.popen_detached(["wscript.exe", "//B", str(f)], daemon=True, stdin=subprocess.DEVNULL,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return subprocess.CompletedProcess([str(f)], 0, "", "")

    def stop(self, job: str = DAEMON) -> subprocess.CompletedProcess:
        for pid in self._pids(job):
            hostos.terminate(pid)
        return subprocess.CompletedProcess([job], 0, "", "")

    def restart(self, job: str = DAEMON) -> subprocess.CompletedProcess:
        self.stop(job)
        for _ in range(50):
            if not self._pids(job):
                break
            _sleep(0.1)
        return self.start(job)

    def remove(self, job: str = DAEMON) -> None:
        self.stop(job)
        self.path(job).unlink(missing_ok=True)

    def status(self, job: str = DAEMON) -> int:
        f, pids = self.path(job), self._pids(job)
        print(f"{job}: {'installed' if f.exists() else 'not installed'} ({f}); "
              f"{'running, pid ' + ', '.join(map(str, pids)) if pids else 'not running'}")
        return 0 if pids else 3

    def logs_hint(self, job: str = DAEMON) -> str:
        return "see wjtestd.log in WJTEST_HOME's state folder"


def _sleep(s: float) -> None:
    import time
    time.sleep(s)


def service_path(home: Path | None = None) -> str:
    """PATH for a job started by launchd (whose own is /usr/bin:/bin:/usr/sbin:/sbin): this
    shell's, with Homebrew's and ~/.local/bin sure to be on it (QEMU, Docker, colima, uv tools).
    For another user's agent (home), no entries from this user's home."""
    mine = str(Path.home())
    parts = [p for p in os.environ.get("PATH", "").split(os.pathsep)
             if p and not (home and (p == mine or p.startswith(mine + os.sep)))]
    extra = [str((home or Path.home()) / ".local" / "bin")]
    bp = hostos.brew_prefix()
    if bp:
        extra += [os.path.join(bp, "bin"), os.path.join(bp, "sbin")]
    for p in extra + ["/usr/local/bin", "/usr/bin", "/bin", "/usr/sbin", "/sbin"]:
        if p not in parts:
            parts.append(p)
    return os.pathsep.join(parts)


def manager() -> Manager | None:
    """The session's service manager, None when there's none wjtest knows."""
    forced = os.environ.get("WJTEST_SERVICE_MANAGER", "")
    if forced == "windows" or (not forced and sys.platform == "win32"):
        return Windows()
    if forced == "launchd" or (not forced and sys.platform == "darwin"):
        return Launchd() if shutil.which("launchctl") or forced else None
    if forced == "systemd" or shutil.which("systemctl"):
        return Systemd()
    return None
