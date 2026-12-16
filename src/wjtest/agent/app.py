"""The application under test, as wjtest runs it ([check.<os>] app in wjtest.toml): started in
the desktop session after each deploy, again by `wjtest check` when it isn't running, and in a
container's session before the checks. Its output goes to one log. From a runner, in the check
bundle:

    import app
    if app.configured():
        app.running(); app.pid()        # it, or a process of its program's name
        app.stop(); app.start()         # e.g. after a check that quit it
        app.restart()
        print(app.log())                # its output

wjtest uses it too (`python3 app.py start|stop|restart|ensure|status [--fresh]`) on Linux
machines, on Macs (in the session, through launchctl asuser) and in containers; on Windows this calls C:\\wjtest\\wjtest-app.ps1, which starts the
app through a scheduled task in the logged-in session (and at each login).

Where things are: the command is $WJTEST_APP (else ~/.cache/wjtest/app.cmd, written by
deploy), the log $WJTEST_APP_LOG (else ~/.cache/wjtest/app.log), its pid ~/.cache/wjtest/app.pid.
Standard library only.
"""

import os
import shlex
import signal
import subprocess
import sys
import time

WINDOWS = sys.platform == "win32"
WIN_DIR = "C:\\wjtest"


def _cache():
    return os.path.join(os.path.expanduser("~"), ".cache", "wjtest")


def command():
    """The app's command line ("" when the project has none)."""
    if os.environ.get("WJTEST_APP"):
        return os.environ["WJTEST_APP"]
    path = os.path.join(WIN_DIR, "run", "app.cmd") if WINDOWS else os.path.join(_cache(), "app.cmd")
    try:
        with open(path, encoding="utf-8") as f:
            text = f.read().strip()
    except OSError:
        return ""
    if WINDOWS:   # @<command> >> "<log>" 2>&1
        text = text.lstrip("@").rsplit(" >> ", 1)[0]
    return text


def configured():
    return bool(command())


def log():
    """The app's log: its output, from wjtest's starts and this module's."""
    if os.environ.get("WJTEST_APP_LOG"):
        return os.environ["WJTEST_APP_LOG"]
    return os.path.join(_cache(), "app.log")


# Programs that run others: never looked for by name (that would find the checks themselves).
INTERPRETERS = {"sh", "bash", "dash", "zsh", "python", "python3", "pythonw", "py", "node", "java", "javaw", "dotnet",
                "pwsh", "powershell", "cmd", "perl", "ruby", "wine", "flatpak", "snap", "xvfb-run", "dbus-run-session"}


def program(cmd=None):
    """The program a command line runs, by name: its first word after `exec`, `env` and
    VAR=value, without its folder (and .exe): what running() looks for when the process wjtest
    started is gone (the app restarted itself, say). "" for an interpreter (python3 app.py):
    then only the process wjtest started counts."""
    cmd = command() if cmd is None else cmd
    try:
        words = shlex.split(cmd, posix=not WINDOWS)
    except ValueError:
        words = cmd.split()
    for w in words:
        w = w.strip('"')
        if w in ("exec", "env", "nohup", "setsid", "@", "start", "call") or ("=" in w and not w.startswith(("/", "$", "%"))):
            continue
        w = os.path.expandvars(os.path.expanduser(w))
        base = os.path.basename(w.replace("\\", "/"))
        base = base[:-4] if base.lower().endswith(".exe") else base
        return "" if base.lower() in INTERPRETERS else base
    return ""


def _pidfile():
    return os.path.join(_cache(), "app.pid")


def _proc():
    """The agent's proc module, next to this one (wherever the importer's path points)."""
    import importlib
    here = os.path.dirname(os.path.abspath(__file__))
    if here not in sys.path:
        sys.path.insert(0, here)
    return importlib.import_module("proc")


def pid():
    """The app's pid: the process wjtest started, else one running its program; 0 when none."""
    proc = _proc()
    if not WINDOWS:
        try:
            with open(_pidfile()) as f:
                p = int(f.read().strip() or 0)
            if proc.alive(p):
                return p
        except (OSError, ValueError):
            pass
    name = program()
    found = proc.pids(name) if name else []
    return found[0] if found else 0


def running():
    return bool(pid())


def _windows(action, fresh=False):
    r = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
                        os.path.join(WIN_DIR, "wjtest-app.ps1"), action, *(["-Fresh"] if fresh else [])],
                       capture_output=True, text=True, timeout=120)
    if r.returncode != 0:
        raise RuntimeError(f"wjtest-app.ps1 {action}: {(r.stdout + r.stderr).strip()[-400:]}")
    return r.stdout.strip()


# Run by start() in a short-lived process: starts the app in a session of its own (it leads its
# process group, which stop() ends), prints its pid and exits, so the app is nobody's child here:
# the system adopts and reaps it. A child of the caller's would stay a zombie once it quit, alive
# to `kill -0` and /proc until the caller ended.
_LAUNCH = ("import os, subprocess, sys\n"
           "cmd, path, mode = sys.argv[1:4]\n"
           "with open(path, mode) as out:\n"
           "    p = subprocess.Popen(['sh', '-c', cmd], stdin=subprocess.DEVNULL, stdout=out,\n"
           "                         stderr=subprocess.STDOUT, cwd=os.path.expanduser('~'), start_new_session=True)\n"
           "print(p.pid)\n")


def start(fresh=False):
    """Starts the app (fresh: with a new log), in its own session and detached, so it outlives
    the caller and is never its child; returns its pid (0 on Windows, where the session starts it
    a moment later)."""
    cmd = command()
    if not cmd:
        raise RuntimeError("no app: the project's wjtest.toml has no [check.<os>] app")
    if WINDOWS:
        _windows("start", fresh)
        return 0
    path = log()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    os.makedirs(_cache(), exist_ok=True)
    r = subprocess.run([sys.executable or "python3", "-c", _LAUNCH, cmd, path, "wb" if fresh else "ab"],
                       stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30)
    try:
        p = int(r.stdout.strip())
    except ValueError:
        raise RuntimeError(f"app: could not start it: {(r.stdout + r.stderr).strip()[-400:]}") from None
    with open(_pidfile(), "w") as f:
        f.write(f"{p}\n")
    return p


def stop(timeout=5.0):
    """Stops it: the process group wjtest started, and any other process of its program."""
    if WINDOWS:
        _windows("stop")
        return
    proc = _proc()
    targets = []
    try:
        with open(_pidfile()) as f:
            p = int(f.read().strip() or 0)
        if proc.alive(p):
            try:
                os.killpg(p, signal.SIGTERM)
            except OSError:
                os.kill(p, signal.SIGTERM)
            targets.append(p)
    except (OSError, ValueError):
        pass
    name = program()
    for p in (proc.pids(name) if name else []):
        if p != os.getpid():
            try:
                os.kill(p, signal.SIGTERM)
                targets.append(p)
            except OSError:
                pass
    end = time.monotonic() + timeout
    while time.monotonic() < end and any(proc.alive(p) for p in targets):
        time.sleep(0.05)
    for p in targets:
        if proc.alive(p):
            try:
                os.kill(p, signal.SIGKILL)
            except OSError:
                pass
    try:
        os.unlink(_pidfile())
    except OSError:
        pass


def restart(fresh=False):
    stop()
    return start(fresh)


def ensure():
    """Starts it unless it runs; whether it started it."""
    if running():
        return False
    start()
    return True


def main(argv):
    action = argv[0] if argv else "status"
    fresh = "--fresh" in argv
    if not configured():
        print("app: none ([check.<os>] app)")
        return 0
    if action == "start":
        print(f"app: started {start(fresh) or ''}".rstrip())
    elif action == "stop":
        stop()
        print("app: stopped")
    elif action == "restart":
        print(f"app: restarted {restart(fresh) or ''}".rstrip())
    elif action == "ensure":
        print("app: started" if ensure() else f"app: running (pid {pid()})")
    elif action == "status":
        p = pid()
        print(f"app: running (pid {p})" if p else "app: not running")
        return 0 if p else 3
    else:
        print(f"app: no action {action} (start, stop, restart, ensure, status)", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    sys.exit(main(sys.argv[1:]))
