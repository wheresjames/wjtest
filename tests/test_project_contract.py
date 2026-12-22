"""What a project tells wjtest, and what wjtest gives its checks: unknown keys said, [vars],
[deploy] files, [prepare] session_hooks, [check.<os>] app, WJTEST_DEPLOY, Windows' deploy
script."""

import os
import subprocess
import sys
import time

import pytest

from wjtest import AGENT
from wjtest.cli import guestcmds
from wjtest.catalog import prepare
from wjtest import project, ui
from wjtest.providers import container, windows


def _proj(tmp_path, toml):
    (tmp_path / "wjtest.toml").write_text(toml)
    return project.find(tmp_path)


# ---- unknown keys -------------------------------------------------------------------------------

def test_what_wjtest_doesnt_read_is_named():
    got = project.unknown_keys({
        "smoke": {"build": "make"},
        "deploy": {"linux": {"comand": "make"}, "files": [], "container": {"command": "x"}},
        "check": {"linx": {"args": ""}, "windows": {"app": "x", "args": ""}},
        "prepare": {"linux": {"packages": {"apt": []}, "session_hooks": []}},
        "envs": {"qt": {"toolsets": [], "pakages": []}},
        "targets": {"vms": ["a"], "vm": [{"blueprint": "b", "desktp": "kde"}]},
        "vars": {"app": "x", "windows": {"app": "y"}},
        "tasks": {"t": {"command": "x", "push": True}},
        "runs": {"r": {"anything": 1}},
    })
    assert got == ["[smoke]", "[deploy.linux] comand (command?)", "[check.linx] (linux?)",
                   "[envs.qt] pakages (packages?)", "[tasks.t] push", "[[targets.vm]] desktp (desktop?)"]


def test_a_file_with_unknown_keys_says_so_once(tmp_path, capsys):
    (tmp_path / "wjtest.toml").write_text('[project]\nname = "p"\n[smoke]\nbuild = "make"\n')
    project.find(tmp_path)
    project.find(tmp_path)
    err = capsys.readouterr().err
    assert err.count("[smoke] isn't something wjtest reads (ignored)") == 1


def test_wjtests_own_file_is_clean():
    import tomllib
    from pathlib import Path
    root = Path(__file__).parent.parent
    assert project.unknown_keys(tomllib.loads((root / "wjtest.toml").read_text())) == []


# ---- [vars] -------------------------------------------------------------------------------------

def test_vars_per_os_over_the_common_ones_and_built_in_names(tmp_path, monkeypatch):
    p = _proj(tmp_path, '[project]\nname = "demo"\n'
                        '[vars]\nbin = "~/.local/bin/demo"\nrun = "{bin} --config {conf}"\nconf = "{project}.toml"\n'
                        '[vars.windows]\nbin = "%LOCALAPPDATA%\\\\demo.exe"\n'
                        '[check.linux]\nhost_env = { SECONDS = "30" }\n')
    lx = p.values("linux", p.section("check", "linux"), guest="vm1")
    # {conf} isn't known yet where run is: values refer to the ones before them.
    assert lx["bin"] == "~/.local/bin/demo" and lx["run"] == "~/.local/bin/demo --config {conf}"
    assert lx["conf"] == "demo.toml" and lx["guest"] == "vm1" and lx["SECONDS"] == "30"
    assert p.values("windows")["bin"] == "%LOCALAPPDATA%\\demo.exe"
    monkeypatch.setenv("WJTEST_SECONDS", "5")
    assert p.values("linux", p.section("check", "linux"))["SECONDS"] == "5"   # this terminal's, over the default


def test_vars_reach_deploy_check_and_the_containers(tmp_path):
    p = _proj(tmp_path, '[vars]\nbin = "$HOME/.local/bin/demo"\n'
                        '[deploy.linux]\ncommand = "make install PREFIX={bin}"\n'
                        '[check.linux]\napp = "exec {bin} --quiet"\n')
    vals = p.values("linux", guest="g")
    assert guestcmds.app_command(p, "linux", vals) == "exec $HOME/.local/bin/demo --quiet"
    assert guestcmds.deploy_command(p, "linux", vals) == "cd && make install PREFIX=$HOME/.local/bin/demo"
    assert guestcmds.deploy_command(_proj(tmp_path, ""), "linux", vals) == ""


# ---- [deploy] files ----------------------------------------------------------------------------

def test_deploy_files_for_every_os_and_its_own(tmp_path):
    p = _proj(tmp_path, '[vars]\nconf = ".config/demo"\n'
                        '[deploy]\nfiles = [{from = "t/c.toml", to = "~/{conf}/c.toml"}]\n'
                        '[deploy.linux]\nfiles = [{from = "t/l.toml", to = "/etc/demo.toml"}]\n')
    assert p.deploy_files("linux") == [{"from": "t/c.toml", "to": "~/.config/demo/c.toml"},
                                       {"from": "t/l.toml", "to": "/etc/demo.toml"}]
    assert p.deploy_files("windows") == [{"from": "t/c.toml", "to": ".config\\demo\\c.toml"}]   # from the home
    assert p.deploy_files("container") == [{"from": "t/c.toml", "to": "~/.config/demo/c.toml"}]
    with pytest.raises(ui.Fatal, match="from ="):
        _proj(tmp_path, '[deploy]\nfiles = [{from = "x"}]\n').deploy_files("linux")


# ---- [prepare] session_hooks -------------------------------------------------------------------

def test_session_hooks_are_named_for_the_project_and_change_the_layer(tmp_path):
    assert prepare.hook_name("My App", "wjtest/session/music.sh", ".sh") == "my-app-music.sh"
    assert prepare.hook_name("demo", "wjtest/windows/session.ps1", ".ps1") == "demo-session.ps1"
    assert prepare.hook_name("demo", "hooks/start", ".sh") == "demo-start.sh"
    (tmp_path / "h.sh").write_text("echo 1\n")
    p = _proj(tmp_path, '[project]\nname = "demo"\n[prepare.linux]\nsession_hooks = ["h.sh"]\n')
    assert [f.name for f in prepare._files(p, p.section("prepare", "linux"))] == ["h.sh"]


def test_container_images_get_the_hooks(tmp_path):
    df = container.dockerfile("debian-13-xfce", [], None, hooks=["wjtest/music.sh"], project="demo")
    assert "COPY stage/" in df and "install -m 0644 wjtest/music.sh /etc/wjtest/session.d/demo-music.sh" in df
    p = _proj(tmp_path, '[prepare.linux]\nsession_hooks = ["a.sh"]\n')
    assert container.prepare_section(p)["session_hooks"] == ["a.sh"]          # [prepare.linux]'s, as its packages
    p = _proj(tmp_path, '[prepare.linux]\nsession_hooks = ["a.sh"]\n[prepare.container]\nsession_hooks = []\n')
    assert container.prepare_section(p)["session_hooks"] == []                # unless the container's says


# ---- macOS: session hooks and tcc ----------------------------------------------------------------

class _MacVM:
    def __init__(self):
        self.cmds, self.staged = [], []

    def rsync(self, *a):
        from pathlib import Path
        self.staged = sorted(p.name for p in Path(a[-2].rstrip("/")).iterdir())
        return True

    def ssh(self, cmd, **kw):
        self.cmds.append(cmd)
        return subprocess.CompletedProcess(cmd, 0)


def test_macos_grants_and_hooks_go_in_after_the_script(tmp_path):
    sec = {"script": "p.sh", "session_hooks": ["wjtest/player.sh"],
           "tcc": [{"service": "Microphone", "client": "~/.local/bin/my app"},
                   {"service": "kTCCServiceScreenCapture", "client": "com.example.App"}]}
    assert prepare.tcc(sec) == [("kTCCServiceMicrophone", "/Users/tester/.local/bin/my app"),
                                ("kTCCServiceScreenCapture", "com.example.App")]
    vm = _MacVM()
    (tmp_path / "stage").mkdir()
    prepare._macos(vm, tmp_path / "stage", sec, project_name="demo")
    assert vm.staged == [".wjtest-com.wjtest.session.plist", ".wjtest-tcc-grant.sh", ".wjtest-wjtest-session.sh"]
    script, grant, hooks = vm.cmds
    assert "sh p.sh" in script
    assert "tcc-grant.sh kTCCServiceMicrophone '/Users/tester/.local/bin/my app' kTCCServiceScreenCapture com.example.App" in grant
    assert "/Library/LaunchAgents/com.wjtest.session.plist" in hooks
    assert "wjtest/player.sh '/Library/Application Support/wjtest/session.d/demo-player.sh'" in hooks


def test_a_wrong_tcc_entry_is_said(tmp_path):
    assert prepare.tcc({"tcc": {"service": "AudioCapture", "client": "ssh"}}) == [
        ("kTCCServiceAudioCapture", "/usr/libexec/sshd-keygen-wrapper"), ("kTCCServiceAudioCapture", "/usr/libexec/sshd-session")]
    with pytest.raises(ui.Fatal, match="isn't a TCC service"):
        prepare.tcc({"tcc": [{"service": "Mic phone", "client": "/x"}]})
    with pytest.raises(ui.Fatal, match="a table"):
        prepare.tcc({"tcc": ["Microphone"]})
    assert not project.unknown_keys({"prepare": {"macos": {"tcc": []}}})
    assert not prepare._only_tools({"toolsets": ["c"], "tcc": [{"service": "Camera", "client": "/x"}]})


# ---- Windows ------------------------------------------------------------------------------------

def test_windows_deploy_script_sets_the_compiler_up_and_stops_on_a_failure():
    s = windows.deploy_script(["cmake -P build.cmake install", "Write-Host 'it''s done'"])
    assert "Get-Command vsdev" in s and "cmd.exe /d /c 'vsdev set'" in s
    assert s.index("cmake -P build.cmake install") < s.index("Write-Host 'it''s done'")
    assert s.count("if (-not $? -or $LASTEXITCODE)") == 2 and "\r\n" in s
    assert "deploy: failed: Write-Host ''it''''s done''" in s


def test_the_windows_app_and_redeploy_for_the_checks(tmp_path):
    p = _proj(tmp_path, '[deploy.windows]\ncommands = ["build.ps1"]\n[check.windows]\napp = \'"%LOCALAPPDATA%\\x\\demo.exe" -q\'\n')
    vals = p.values("windows")
    assert guestcmds.app_command(p, "windows", vals) == '"%LOCALAPPDATA%\\x\\demo.exe" -q'
    assert guestcmds.deploy_command(p, "windows", vals).endswith("-File C:\\wjtest\\run\\deploy.ps1")
    assert "wjtest-app.ps1" in windows.SESSION_SCRIPTS


# ---- the agent's app.py ---------------------------------------------------------------------------

def _agent(name):
    import importlib
    sys.path.insert(0, str(AGENT))
    try:
        return importlib.import_module(name)
    finally:
        sys.path.remove(str(AGENT))


def test_app_program_is_what_it_runs_by_name():
    app = _agent("app")
    assert app.program('exec "$HOME/.local/bin/demo" --config x') == "demo"
    assert app.program('"%LOCALAPPDATA%\\Programs\\Demo\\bin\\demo.exe" --config y') == "demo"
    assert app.program("FOO=1 env BAR=2 /usr/bin/xeyes -fg red") == "xeyes"
    assert app.program("python3 app.py") == ""            # an interpreter: never looked for by name


def test_app_starts_stops_and_is_ensured(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    # A program by a name nothing else runs: when its pid is gone, the app is found by name. A
    # script, not a renamed copy of sleep: a multi-call coreutils (Ubuntu's Rust one) goes by its name.
    prog = tmp_path / "wjtest-test-sleeper"
    prog.write_text('#!/bin/sh\nsleep "$1"\n')
    prog.chmod(0o755)
    monkeypatch.setenv("WJTEST_APP", f"exec {prog} 307")
    monkeypatch.setenv("WJTEST_APP_LOG", str(tmp_path / "app.log"))
    app = _agent("app")
    py = [sys.executable, str(AGENT / "app.py")]
    run = lambda *a: subprocess.run([*py, *a], capture_output=True, text=True)   # noqa: E731
    try:
        assert run("status").returncode == 3
        assert "started" in run("start", "--fresh").stdout
        pid = app.pid()
        assert pid and app.running()
        assert "running" in run("ensure").stdout and app.pid() == pid          # once
        run("restart")
        assert app.pid() not in (0, pid)
        run("stop")
        end = time.time() + 5
        while app.running() and time.time() < end:
            time.sleep(0.05)
        assert not app.running()
    finally:
        subprocess.run([*py, "stop"], capture_output=True)


# ---- the agent's drivers, proc, testwindows --------------------------------------------------------

def test_drivers_by_name():
    drivers = _agent("drivers")
    with pytest.raises(ValueError, match="no driver 'wayfire'"):
        drivers.get("wayfire")
    assert set(drivers.NAMES) >= {"x11", "kwin", "gnome", "win32", "macos", "labwc"}


def test_proc_measures_a_process_and_its_sockets():
    import socket
    proc = _agent("proc")
    me = os.getpid()
    assert proc.alive(me) and not proc.alive(0) and proc.cpu_seconds(me) > 0 and proc.rss_mb(me) > 1
    assert proc.parent(me) == os.getppid()
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen()
    c = socket.create_connection(srv.getsockname())
    try:
        mine = proc.sockets([me])
        assert any(s[3] and s[1][1] == srv.getsockname()[1] for s in mine)                   # listening
        assert any(s[2] == ("127.0.0.1", srv.getsockname()[1]) for s in mine)                # connected
        port = srv.getsockname()[1]                                      # the process may have others open
        ours = [s for s in mine if port in (s[1][1], s[2] and s[2][1])]
        assert len(ours) >= 2 and not any(proc.network_use(s) for s in ours)                 # all loopback
    finally:
        c.close()
        srv.close()
    assert proc.network_use(("tcp", ("10.0.0.5", 40000), ("1.2.3.4", 443), False))
    assert proc.network_use(("udp", ("127.0.0.1", 40000), ("127.0.0.53", 53), False))         # DNS, even here
    assert proc.network_use(("tcp", ("0.0.0.0", 8080), ("0.0.0.0", 0), True))                 # listening for all
    assert proc.describe(("tcp", ("10.0.0.5", 1), ("1.2.3.4", 443), False)) == "tcp 10.0.0.5:1 → 1.2.3.4:443"


class FakeDriver:
    def __init__(self, shows):
        self.shows, self.moved = shows, []

    def find_window(self, title):
        return self.shows.get(title, 0)

    def move(self, wid, x, y):
        self.moved.append(("move", wid, x, y))

    def resize(self, wid, w, h):
        self.moved.append(("resize", wid, w, h))


def test_test_windows_open_place_and_close(monkeypatch):
    tw = _agent("testwindows")
    started = []

    def start(kind, title, text, env=None):
        started.append((kind, title))
        return subprocess.Popen(["sleep", "30"], start_new_session=True)
    monkeypatch.setattr(tw, "_start", start)
    monkeypatch.setattr(tw, "WINDOWS", False)
    d = FakeDriver({"A": 11, "B.txt - Notepad": 12})
    wins = tw.open(d, [{"kind": "xterm", "title": "A", "rect": (1, 2, 30, 40)},
                       {"kind": "notepad", "title": "B"}, {"kind": "qt", "title": "C"}], timeout=1)
    try:
        assert [(w.wid, w.title) for w in wins] == [(11, "A"), (12, "B.txt - Notepad"), (0, "C")]
        assert wins[0].placed and d.moved == [("resize", 11, 30, 40), ("move", 11, 1, 2)]
        assert "didn't show" in wins[2].error
    finally:
        tw.close(wins)
    assert all(w.proc.poll() is not None for w in wins)


# ---- a container's network ------------------------------------------------------------------------

class FakeWatcher:
    def __init__(self):
        self.n = 0

    def mark(self):
        self.n += 1
        return f"m{self.n}"

    def summary(self, since=None, until=None):
        if since not in (None, "m1", "m2"):
            raise KeyError(since)
        return {"flows": [{"addr": "1.2.3.4"}], "mark": since}

    def ranges(self, pairs):
        return [self.summary(a, b) for a, b in pairs]

    def stop(self, wait=0):
        pass


def test_the_checks_ask_a_containers_watch_on_its_socket(monkeypatch):
    from wjtest.network import containernet
    w = containernet.Watch("docker", "c", "img", AGENT, True)
    try:
        w.watcher = FakeWatcher()
        w.serve()
        assert w.run_args()[-1] == "WJTEST_NET_SOCKET=/run/wjtest-net/net.sock"
        net = _agent("net")
        monkeypatch.setattr(net, "SOCKET", str(w.folder / "net.sock"))
        monkeypatch.setattr(net, "URL", "")
        got = net._request("POST", "/net/mark")
        assert got == {"mark": "m1", "network": True}
        assert net._request("GET", "/net?since=m1")["flows"] == [{"addr": "1.2.3.4"}]
        assert [r["mark"] for r in net._request("GET", "/net/ranges?marks=m1:m2")] == ["m1"]
        with pytest.raises(OSError, match="404"):
            net._request("GET", "/net?since=nope")
    finally:
        w.stop()
    assert not w.folder.exists()


def test_a_containers_processes_are_sampled_by_the_agent():
    from wjtest.network import netwatch
    pl = netwatch.ProcLog(lambda c: ["sh", "-c", c], container=True)
    assert pl.command() == "exec env -u PYTHONPATH -u PYTHONHOME /wjtest/python /checks/netprocs.py"


def test_netcap_writes_pcap(monkeypatch, capsysbinary):
    import struct
    netcap = _agent("netcap")
    frames = [(b"\x01" * 60, ("eth0",)), (b"\x02" * 40, ("lo",)), (b"\x03" * 2000, ("eth0",))]

    class Sock:
        def recvfrom(self, n):
            if not frames:
                raise KeyboardInterrupt
            return frames.pop(0)
    monkeypatch.setattr(netcap.socket, "socket", lambda *a: Sock())
    with pytest.raises(KeyboardInterrupt):
        netcap.main(["1514"])
    out = capsysbinary.readouterr().out
    assert struct.unpack("<IHHiIII", out[:24]) == (0xA1B2C3D4, 2, 4, 0, 0, 1514, 1)
    rec1 = struct.unpack("<IIII", out[24:40])
    assert rec1[2:] == (60, 60)
    rec2 = struct.unpack("<IIII", out[100:116])                  # lo's frame left out
    assert rec2[2:] == (1514, 2000) and len(out) == 116 + 1514
