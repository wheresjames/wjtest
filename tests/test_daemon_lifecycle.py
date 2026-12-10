"""One wjtestd per WJTEST_HOME, also across quick stop/start cycles: a daemon still shutting
down used to delete the socket of the one started after it, and the next command started yet
another (five were found running at once)."""

import asyncio
import os
import subprocess
import sys
from pathlib import Path

import pytest

from wjtest import config
from wjtest.daemon import server


def test_the_lock_keeps_a_second_daemon_out(tmp_path):
    layout = config.Layout(tmp_path / "h")

    async def go():
        first = await server.take_lock(layout)
        with pytest.raises(SystemExit, match="holds"):
            await server.take_lock(layout, wait_s=0.3)
        first.close()
        (await server.take_lock(layout, wait_s=0.3)).close()
    asyncio.run(go())


def daemons_of(home: Path) -> list[int]:
    if sys.platform == "darwin":                  # ps -E: each process's environment after its command
        rows = subprocess.run(["ps", "-E", "-ww", "-U", str(os.getuid()), "-o", "pid=,command="],
                              capture_output=True, text=True).stdout.splitlines()
        return [int(r.split()[0]) for r in rows
                if " daemon run" in r and f"WJTEST_HOME={home} " in r + " " and r.split()[0].isdigit()]
    out = []
    for p in Path("/proc").iterdir():
        if not p.name.isdigit():
            continue
        try:
            cmd = (p / "cmdline").read_bytes().split(b"\0")
            env = (p / "environ").read_bytes().split(b"\0")
        except OSError:
            continue
        if b"daemon" in cmd and b"run" in cmd and f"WJTEST_HOME={home}".encode() in env:
            out.append(int(p.name))
    return out


def test_stop_and_start_in_a_row_leave_one_daemon(tmp_path):
    home = tmp_path / "h"
    env = {**os.environ, "WJTEST_HOME": str(home), "WJTEST_CONFIG": str(tmp_path / "cfg"),
           "WJTEST_UI_PORT": "0", "NO_COLOR": "1"}
    env.pop("WJTEST_LISTEN", None)

    def run(*args):
        return subprocess.run([sys.executable, "-m", "wjtest", *args], env=env, capture_output=True, text=True,
                              timeout=60)
    try:
        assert run("daemon", "start").returncode == 0
        for _ in range(3):
            assert run("daemon", "stop").returncode == 0
            assert run("daemon", "start").returncode == 0
        r = run("daemon", "status")
        assert r.returncode == 0, r.stdout + r.stderr
        assert len(daemons_of(home)) == 1
        # A second `daemon run` beside a live one refuses.
        r = run("daemon", "run")
        assert r.returncode != 0 and "already runs" in r.stdout + r.stderr
        assert len(daemons_of(home)) == 1
    finally:
        run("daemon", "stop")
        for pid in daemons_of(home):
            os.kill(pid, 9)


def test_over_tcp_the_daemon_has_no_socket_and_clients_use_the_token(tmp_path):
    """WJTEST_TRANSPORT=tcp, as on Windows: no Unix socket; the CLI
    reaches wjtestd on 127.0.0.1 with ui.json's token; one daemon per home still."""
    home = tmp_path / "h"
    env = {**os.environ, "WJTEST_HOME": str(home), "WJTEST_CONFIG": str(tmp_path / "cfg"),
           "WJTEST_UI_PORT": "0", "NO_COLOR": "1", "WJTEST_TRANSPORT": "tcp"}
    env.pop("WJTEST_LISTEN", None)

    def run(*args):
        return subprocess.run([sys.executable, "-m", "wjtest", *args], env=env, capture_output=True, text=True,
                              timeout=60)
    try:
        r = run("daemon", "start")
        assert r.returncode == 0, r.stdout + r.stderr
        assert not (home / "state" / "wjtestd.sock").exists()
        import json
        info = json.loads((home / "state" / "ui.json").read_text())
        assert info["port"] > 0 and info["token"]
        r = run("daemon", "status")
        assert r.returncode == 0, r.stdout + r.stderr
        r = run("jobs")                                   # a request over TCP with the token
        assert r.returncode == 0, r.stdout + r.stderr
        r = run("daemon", "run")                          # a second one sees the first over TCP
        assert r.returncode != 0 and "already runs" in r.stdout + r.stderr
        # Without the token: this user's own programs are let in (localpeer.py), but not a
        # request from another port's page.
        import http.client
        c = http.client.HTTPConnection("127.0.0.1", info["port"], timeout=5)
        c.request("GET", "/api/v1/info")
        assert c.getresponse().status == 200
        c = http.client.HTTPConnection("127.0.0.1", info["port"], timeout=5)
        c.request("GET", "/api/v1/info", headers={"Sec-Fetch-Site": "same-site"})
        assert c.getresponse().status == 403
        assert run("daemon", "stop").returncode == 0
        assert run("daemon", "start").returncode == 0     # and starts again
        assert len(daemons_of(home)) == 1
    finally:
        run("daemon", "stop")
        for pid in daemons_of(home):
            os.kill(pid, 9)


FAKE_SYSTEMCTL = """#!/bin/sh
# A stand-in for `systemctl --user`: logs its arguments; start/restart run the unit's
# ExecStart in the background, is-active answers from a state file.
echo "$@" >> "$FAKE_DIR/calls"
shift   # --user
case "$1" in
  is-active) [ -f "$FAKE_DIR/active" ] ;;
  start|restart)
    [ -f "$FAKE_DIR/pid" ] && kill "$(cat "$FAKE_DIR/pid")" 2>/dev/null && sleep 1
    cmd=$(sed -n 's/^ExecStart=//p' "$XDG_CONFIG_HOME/systemd/user/wjtestd.service")
    nohup sh -c "exec $cmd" > "$FAKE_DIR/log" 2>&1 < /dev/null &
    echo $! > "$FAKE_DIR/pid"; touch "$FAKE_DIR/active" ;;
  *) : ;;
esac
"""


def test_service_install_twice_restarts_it(tmp_path):
    fake = tmp_path / "bin"
    fake.mkdir()
    (fake / "systemctl").write_text(FAKE_SYSTEMCTL)
    (fake / "systemctl").chmod(0o755)
    home = tmp_path / "h"
    env = {**os.environ, "WJTEST_HOME": str(home), "WJTEST_CONFIG": str(tmp_path / "cfg"),
           "XDG_CONFIG_HOME": str(tmp_path / "xdg"), "WJTEST_UI_PORT": "0", "NO_COLOR": "1",
           "PATH": f"{fake}:{os.environ['PATH']}", "FAKE_DIR": str(tmp_path), "WJTEST_SERVICE_MANAGER": "systemd"}
    env.pop("WJTEST_LISTEN", None)

    def run(*args):
        return subprocess.run([sys.executable, "-m", "wjtest", *args], env=env, capture_output=True, text=True,
                              timeout=90)
    try:
        # A daemon started by hand gives way to the service.
        assert run("daemon", "start").returncode == 0
        first = daemons_of(home)
        r = run("service", "install")
        assert r.returncode == 0 and "installed" in r.stderr, r.stdout + r.stderr
        second = daemons_of(home)
        assert len(second) == 1 and second != first
        # Again: restarted, still one daemon, a new one.
        r = run("service", "install")
        assert r.returncode == 0 and "restarted" in r.stderr, r.stdout + r.stderr
        third = daemons_of(home)
        assert len(third) == 1 and third != second
        calls = (tmp_path / "calls").read_text()
        assert "--user start wjtestd.service" in calls and "--user restart wjtestd.service" in calls
    finally:
        run("daemon", "stop")
        for pid in daemons_of(home):
            os.kill(pid, 9)


def test_tray_pids_finds_only_trays(tmp_path):
    from wjtest.cli.clientcmds import tray_pids
    p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)", "-m", "wjtest.desktop.tray"])
    q = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)", "wjtest.desktop.tray"])
    try:
        import time
        time.sleep(0.2)
        found = tray_pids()
        assert p.pid in found and q.pid not in found
    finally:
        p.kill()
        q.kill()


FAKE_LAUNCHCTL = """#!/usr/bin/env python3
# A stand-in for launchctl: logs its arguments; bootstrap/kickstart run the plist's program in
# the background, bootout stops it, print answers from a state file.
import os, plistlib, signal, subprocess, sys, time
d = os.environ["FAKE_DIR"]
open(os.path.join(d, "calls"), "a").write(" ".join(sys.argv[1:]) + "\\n")
cmd, args = sys.argv[1], sys.argv[2:]
state = os.path.join(d, "loaded")
def stop():
    if os.path.exists(state):
        pid = int(open(state).read().split()[1])
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass
        time.sleep(1)
        os.unlink(state)
def start(plist):
    p = plistlib.load(open(plist, "rb"))
    env = {**os.environ, **p.get("EnvironmentVariables", {})}
    log = open(p.get("StandardOutPath", os.devnull), "ab")
    proc = subprocess.Popen(p["ProgramArguments"], env=env, stdout=log, stderr=log, stdin=subprocess.DEVNULL,
                            start_new_session=True)
    open(state, "w").write(plist + " " + str(proc.pid))
if cmd == "print":
    if args[0].count("/") == 1:
        sys.exit(0)                               # the domain gui/<uid> exists
    if not os.path.exists(state):
        sys.exit(113)
    print("state = running")
elif cmd == "bootstrap":
    if os.path.exists(state):
        sys.exit(5)                               # already loaded: launchd refuses
    start(args[1])
elif cmd == "bootout":
    stop()
elif cmd == "kickstart":
    plist = open(state).read().split()[0]
    stop()
    start(plist)
"""


def test_service_install_with_launchd(tmp_path):
    import plistlib
    fake = tmp_path / "bin"
    fake.mkdir()
    (fake / "launchctl").write_text(FAKE_LAUNCHCTL.replace("/usr/bin/env python3", sys.executable))
    (fake / "launchctl").chmod(0o755)
    home = tmp_path / "h"
    env = {**os.environ, "WJTEST_HOME": str(home), "WJTEST_CONFIG": str(tmp_path / "cfg"), "HOME": str(tmp_path),
           "WJTEST_UI_PORT": "0", "NO_COLOR": "1", "PATH": f"{fake}:{os.environ['PATH']}",
           "FAKE_DIR": str(tmp_path), "WJTEST_SERVICE_MANAGER": "launchd"}
    env.pop("WJTEST_LISTEN", None)
    agent = tmp_path / "Library" / "LaunchAgents" / "com.wjtest.wjtestd.plist"

    def run(*args):
        return subprocess.run([sys.executable, "-m", "wjtest", *args], env=env, capture_output=True, text=True,
                              timeout=90)
    try:
        assert run("daemon", "start").returncode == 0
        first = daemons_of(home)
        r = run("service", "install")
        assert r.returncode == 0 and "installed" in r.stderr, r.stdout + r.stderr
        p = plistlib.loads(agent.read_bytes())
        assert p["Label"] == "com.wjtest.wjtestd" and p["ProgramArguments"][-3:] == ["wjtest", "daemon", "run"]
        assert p["KeepAlive"] == {"SuccessfulExit": False} and p["EnvironmentVariables"]["WJTEST_HOME"] == str(home)
        assert "/usr/bin" in p["EnvironmentVariables"]["PATH"].split(":")
        assert p["StandardOutPath"] == str(home / "state" / "wjtestd.log")
        second = daemons_of(home)
        assert len(second) == 1 and second != first
        r = run("service", "install")                 # again: unloaded and loaded, a new daemon
        assert r.returncode == 0 and "restarted" in r.stderr, r.stdout + r.stderr
        third = daemons_of(home)
        assert len(third) == 1 and third != second
        calls = (tmp_path / "calls").read_text()
        assert f"bootstrap gui/{os.getuid()} {agent}" in calls and f"bootout gui/{os.getuid()}/com.wjtest.wjtestd" in calls
        r = run("tray", "install")
        assert r.returncode == 0
        t = plistlib.loads((agent.parent / "com.wjtest.tray.plist").read_bytes())
        assert t["ProgramArguments"][-3:] == ["-m", "wjtest", "tray"] and "KeepAlive" not in t
        r = run("service", "uninstall")
        assert r.returncode == 0 and not agent.exists() and not daemons_of(home)
    finally:
        run("daemon", "stop")
        for pid in daemons_of(home):
            os.kill(pid, 9)
