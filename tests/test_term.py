"""wjtest term (termcmd.py): a shell in a container with the current folder mapped in, named
after the target and the folder so a second run comes back to it."""

import contextlib
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from wjtest.sharing import remotevm
from wjtest.cli import termcmd
from wjtest import ui, util  # remotevm: imported before tests patch qemu.VM


def test_the_same_folder_and_target_give_the_same_name():
    a = termcmd.container_name("xfce", "wjtest-xfce", Path("/home/u/My Project"))
    assert a == termcmd.container_name("xfce", "wjtest-xfce", Path("/home/u/My Project"))
    assert a.startswith("wjtest-xfce-term-my-project-")               # under its image on the Docker page
    assert termcmd.container_name("xfce", "wjtest-xfce", Path("/home/u/other")) != a
    assert termcmd.container_name(None, "docker.io/library/fedora:45", Path("/x/p")).startswith("term-fedora-45-p-")


def test_options():
    a, cmd = termcmd.parse(["--on", "xfce", "--keep", "--", "make", "test"])
    assert (a.on, a.keep, a.desktop, cmd) == ("xfce", True, False, ["make", "test"])
    with pytest.raises(SystemExit):
        termcmd.parse([])                                               # --on is needed


def test_a_run_mounts_the_folder_and_goes_with_its_last_terminal(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(util, "need_engine", lambda: "docker")
    monkeypatch.setattr(util, "container_ids", lambda: (1000, 1000))
    calls, alive = [], {"state": ""}

    def fake(cmd, *a, **k):
        calls.append(cmd)
        out = ""
        if cmd[1:3] == ["image", "inspect"]:
            return subprocess.CompletedProcess(cmd, 0, "", "")
        if cmd[1] == "inspect":
            fmt = cmd[3]
            out = {"{{.State.Status}}": alive["state"], "{{len .ExecIDs}}": "0", "{{.HostConfig.AutoRemove}}": "true"}[fmt]
            return subprocess.CompletedProcess(cmd, 0 if alive["state"] else 1, out + "\n", "")
        if cmd[1] == "run":
            alive["state"] = "running"
        if cmd[1] == "rm":
            alive["state"] = ""
        return subprocess.CompletedProcess(cmd, 0, out, "")
    monkeypatch.setattr(termcmd.subprocess, "run", fake)
    assert termcmd.run(["--on", "image:alpine:3.22", "--", "true"]) == 0
    run = next(c for c in calls if c[1] == "run")
    assert ["-v", f"{tmp_path}:{tmp_path}"] == run[run.index("-v"):run.index("-v") + 2]
    assert "--rm" in run and ["--entrypoint", "sleep", "alpine:3.22", "infinity"] == run[-4:]
    shell = next(c for c in calls if c[1] == "exec" and "-w" in c)
    assert shell[shell.index("-w") + 1] == str(tmp_path) and shell[shell.index("-u") + 1] == "1000:1000"
    assert calls[-1][:3] == ["docker", "rm", "-f"]                       # the last terminal left: gone


@pytest.mark.skipif(not shutil.which("docker"), reason="needs docker")
def test_desktop_is_a_targets(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(util, "need_engine", lambda: "docker")
    monkeypatch.setattr(termcmd, "resolve", lambda e, on: (None, "alpine"))
    with pytest.raises(ui.Fatal, match="target"):
        termcmd.run(["--on", "image:alpine", "--desktop"])


def test_an_image_needs_no_prefix_and_a_distributions_name_gets_a_hint():
    assert termcmd.resolve("docker", "debian:13") == (None, "debian:13")
    assert termcmd.resolve("docker", "ghcr.io/x/y") == (None, "ghcr.io/x/y")
    with pytest.raises(ui.Fatal, match=r"Debian 13 itself: --on debian:13"):
        termcmd.resolve("docker", "debian13")
    with pytest.raises(ui.Fatal, match=r"--on ubuntu:24.04"):
        termcmd.resolve("docker", "ubuntu-24.04")


def test_its_host_name_is_the_images_or_targets():
    assert termcmd.host_name(None, "debian:13") == "debian-13"
    assert termcmd.host_name(None, "ghcr.io/org/tool:1.2") == "tool-1-2"
    assert termcmd.host_name("xfce", "wjtest-xfce") == "xfce"


# ---- a VM: the folder copied in ---------------------------------------------------------------

def test_a_copy_takes_gits_files_and_never_dot_git(tmp_path):
    tmp_path = tmp_path / "p"
    tmp_path.mkdir()
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "a.c").write_text("int a;")
    (tmp_path / "build.log").write_text("x")
    (tmp_path / ".gitignore").write_text("*.log\n")
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "config").write_text("")
    # Not a repository (that .git is only a folder): everything but .git.
    assert termcmd.files_of(tmp_path) == [".gitignore", "build.log", "src/a.c"]
    import shutil
    shutil.rmtree(tmp_path / ".git")
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    # A repository: tracked and untracked files, not the ignored ones.
    assert termcmd.files_of(tmp_path) == [".gitignore", "src/a.c"]


def _g(windows=False, macos=False, physical=False, name="m"):
    return type("G", (), {"windows": windows, "macos": macos, "physical": physical, "name": name})()


def test_how_a_folder_goes_in_depends_on_the_machine_and_where_it_runs():
    assert termcmd.map_how(None, _g(windows=True)) == "virtiofs"           # a Windows VM here
    assert termcmd.map_how("lab1", _g(windows=True)) == "ssh"              # one on another computer
    assert termcmd.map_how(None, _g()) == "ssh"                            # Linux, here
    assert termcmd.map_how("lab1", _g()) == "ssh"                          # Linux, there
    assert termcmd.map_how("mac1", _g(macos=True, name="mac15")) == "ssh"   # WebDAV, over the same
    with pytest.raises(ui.Fatal, match="a computer, not a VM"):
        termcmd.map_how("pi", _g(physical=True))


def test_no_vm_takes_desktop_or_root(monkeypatch):
    monkeypatch.setattr(termcmd, "is_vm", lambda on: True)
    monkeypatch.setattr(termcmd, "vm_machine", lambda on: (None, _g(windows=True)))
    for argv in (["--on", "win11-msys2", "--desktop"], ["--on", "win11-msys2", "--copy", "--root"]):
        with pytest.raises(ui.Fatal, match=argv[-1].replace("-", "\\-")):
            termcmd.run(argv)


@pytest.mark.parametrize("windows", [False, True])
def test_a_vm_on_another_computer_has_the_folder_mapped_over_the_shells_ssh(tmp_path, monkeypatch, windows):
    from wjtest.files import sshmap
    folder = tmp_path / "proj"
    folder.mkdir()
    monkeypatch.chdir(folder)
    monkeypatch.setattr(termcmd, "is_vm", lambda on: True)
    monkeypatch.setattr(termcmd, "vm_machine", lambda on: ("lab1", _g(windows=windows)))
    vm = FakeVM(windows)
    requests, leased = _fake_lease(monkeypatch, vm, {}, at="/nodes/lab1")
    monkeypatch.setattr(remotevm, "vm", lambda ref, layout, c: vm)
    ensured = []
    monkeypatch.setattr(sshmap, "ensure_sshfs", lambda vm, layout, w: ensured.append(w))
    monkeypatch.setattr(sshmap, "pick_port", lambda: 45678)
    shells = []
    monkeypatch.setattr(subprocess, "run", lambda argv, **k: shells.append(argv) or subprocess.CompletedProcess(argv, 0))
    assert termcmd.run(["--on", "lab1/m"]) == 0
    assert leased == [{"no_prepare": True}]                    # nothing shared by wjtestd
    assert ensured == [windows] and vm.sent == []
    argv = shells[-1]
    r = argv.index("-R")
    assert argv[r + 1].startswith("127.0.0.1:45678:") and argv[r + 1].endswith("/sftp.sock")
    assert not Path(argv[r + 1].split(":", 2)[2]).exists()      # the socket goes with the shell
    if windows:
        import base64
        script = base64.b64decode(argv[1].split()[-1]).decode("utf-16-le")
        assert "-NoExit" in argv[1] and "directport=45678" in script and "'W:'" in script
        assert script.endswith("Set-Location -LiteralPath 'W:\\'")
    else:
        assert "sshfs -o directport=45678,idmap=user,reconnect,attr_timeout=0,dir_cache=no,no_contain_symlinks 127.0.0.1:/ \"$HOME\"/work/proj" in argv[1]
        assert "fusermount3 -u" in argv[1] and "exit $wjrc" in argv[1]
    assert requests == [("DELETE", "/nodes/lab1/leases/l-ab12")]


def test_docker_names_are_not_vms(monkeypatch):
    assert not termcmd.is_vm("image:fedora:45")
    assert not termcmd.is_vm("docker:xfce")
    assert termcmd.is_vm("vm:windows-11")


class FakeVM:
    def __init__(self, windows):
        self.g = type("G", (), {"windows": windows, "macos": False, "physical": False, "name": "m"})()
        self.sent, self.ran = [], []

    def wait_ssh(self, s):
        return True

    def scp(self, src, dest):
        import tarfile
        with tarfile.open(src) as t:
            self.sent = sorted(t.getnames())
        return True

    def ssh(self, command):
        self.ran.append(command)
        return subprocess.CompletedProcess(command, 0)

    def argv(self, command, tty="", extra=()):
        return ["ssh", command, *extra]


@pytest.mark.parametrize("windows", [False, True])
@pytest.mark.parametrize("keep", [False, True])
def test_a_vm_term_copies_the_folder_in_and_releases_it_after(tmp_path, monkeypatch, windows, keep):
    from wjtest.cli import clientcmds
    from wjtest import client
    proj = tmp_path / "my proj"
    proj.mkdir()
    (proj / "main.c").write_text("int main;")
    monkeypatch.chdir(proj)
    monkeypatch.setattr(termcmd, "is_vm", lambda on: True)
    vm = FakeVM(windows)
    requests, leased = [], []
    monkeypatch.setattr(client.Client, "ensure", lambda self: self)
    monkeypatch.setattr(client.Client, "request", lambda self, method, path, body=None: requests.append((method, path)) or {})
    monkeypatch.setattr(clientcmds, "lease_vm", lambda c, layout, on, **k: leased.append(k) or (0, "windows-11/l-ab12", {"id": "l-ab12", "expires": 0}, ""))
    monkeypatch.setattr("wjtest.catalog.guests.load", lambda ref, layout: None)
    monkeypatch.setattr("wjtest.providers.qemu.VM", lambda g, layout: vm)
    shells = []
    monkeypatch.setattr(subprocess, "run", lambda argv, **k: shells.append(argv) or subprocess.CompletedProcess(argv, 3))
    assert termcmd.run(["--on", "win11-msys2", "--copy", *(["--keep"] if keep else [])]) == 3     # the shell's code
    assert leased == [{"no_prepare": True}]                            # the environment as it is
    assert vm.sent == ["main.c"]
    assert "work/my proj" in vm.ran[0] or "work\\my proj" in vm.ran[0]
    remote = shells[-1][1]
    assert ("Set-Location -LiteralPath 'work\\my proj'" in remote) if windows else remote.startswith("cd 'work/my proj' && exec")
    assert requests == ([] if keep else [("DELETE", "/leases/l-ab12")])


def _fake_lease(monkeypatch, vm, info, daemon=None, at=""):
    from wjtest.cli import clientcmds
    from wjtest import client
    requests, leased = [], []
    daemon = {"virtiofsd": True} if daemon is None else daemon

    def request(self, method, path, body=None):
        if path == "/info":
            return daemon
        requests.append((method, path))
        return {}
    monkeypatch.setattr(client.Client, "ensure", lambda self: self)
    monkeypatch.setattr(client.Client, "request", request)
    monkeypatch.setattr(clientcmds, "lease_vm", lambda c, layout, on, **k: leased.append(k)
                        or (0, "windows-11/l-ab12", {"id": "l-ab12", "expires": 0, "info": info}, at))
    monkeypatch.setattr("wjtest.catalog.guests.load", lambda ref, layout: None)
    monkeypatch.setattr("wjtest.providers.qemu.VM", lambda g, layout: vm)
    return requests, leased


def test_a_windows_vm_here_has_the_folder_mapped_in_as_a_drive(tmp_path, monkeypatch):
    from wjtest.files import winmap
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(termcmd, "is_vm", lambda on: True)
    monkeypatch.setattr(termcmd, "vm_machine", lambda on: (None, type("G", (), {"windows": True, "macos": False, "physical": False, "name": "windows-11"})()))
    vm = FakeVM(True)
    requests, leased = _fake_lease(monkeypatch, vm, {"share": str(tmp_path)})
    monkeypatch.setattr(winmap, "mount", lambda vm, layout: "W:")
    shells = []
    monkeypatch.setattr(subprocess, "run", lambda argv, **k: shells.append(argv) or subprocess.CompletedProcess(argv, 0))
    assert termcmd.run(["--on", "win11-msys2"]) == 0
    assert leased == [{"no_prepare": True, "share": str(tmp_path), "share_rw": True}]
    assert vm.sent == []                                                # nothing copied
    assert "Set-Location -LiteralPath 'W:\\'" in shells[-1][1]
    assert requests == [("DELETE", "/leases/l-ab12")]


def test_a_daemon_that_didnt_map_it_says_to_restart_it_and_releases_the_vm(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(termcmd, "is_vm", lambda on: True)
    monkeypatch.setattr(termcmd, "vm_machine", lambda on: (None, type("G", (), {"windows": True, "macos": False, "physical": False, "name": "windows-11"})()))
    requests, _ = _fake_lease(monkeypatch, FakeVM(True), {})
    with pytest.raises(ui.Fatal, match="older than this wjtest. Restart it"):
        termcmd.run(["--on", "win11-msys2"])
    assert requests == [("DELETE", "/leases/l-ab12")]


@pytest.mark.parametrize("daemon, said", [({"virtiofsd": False}, "needs virtiofsd on this computer"),
                                           ({}, "older than this wjtest: it can.t map")])
def test_a_folder_that_cant_be_mapped_is_refused_before_anything_is_leased(tmp_path, monkeypatch, daemon, said):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(termcmd, "is_vm", lambda on: True)
    monkeypatch.setattr(termcmd, "vm_machine", lambda on: (None, type("G", (), {"windows": True, "macos": False, "physical": False, "name": "windows-11"})()))
    requests, leased = _fake_lease(monkeypatch, FakeVM(True), {}, daemon)
    with pytest.raises(ui.Fatal, match=said):
        termcmd.run(["--on", "win11-msys2"])
    assert leased == [] and requests == []


def test_a_vm_named_with_its_kind_is_leased_by_its_name(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(termcmd, "is_vm", lambda on: True)
    from wjtest.cli import clientcmds
    named = []
    monkeypatch.setattr("wjtest.client.Client.ensure", lambda self: self)
    monkeypatch.setattr(clientcmds, "lease_vm", lambda c, layout, on, **k: named.append(on) or (1, "windows-11/l-1", {"id": "l-1"}, ""))
    monkeypatch.setattr("wjtest.client.Client.request", lambda self, *a, **k: {})
    with pytest.raises(ui.Fatal, match="did not start"):
        termcmd.run(["--on", "vm:windows-11", "--copy"])
    assert named == ["windows-11"]


def test_the_mount_script_installs_winfsp_only_when_missing_and_waits_for_the_drive():
    from wjtest.files import winmap
    ps = winmap.MOUNT_PS
    assert "need-winfsp" in ps and "MountPoint -Value 'W:'" in ps and "Test-Path 'W:\\'" in ps
    assert winmap.WINFSP_URL.endswith(f"winfsp-{winmap.WINFSP_VERSION}.msi") and len(winmap.WINFSP_SHA256) == 64


@pytest.mark.parametrize("name", ["wjtest-debian-13-xfce", "debian-13-xfce", "wjtest-debian-13-xfce:latest"])
def test_a_docker_target_named_on_a_node_says_term_runs_docker_here(monkeypatch, name):
    from wjtest import client
    monkeypatch.setattr(client.Client, "request", lambda self, m, path, body=None, timeout=None:
                        {"targets": [{"target": "debian-13-xfce"}]} if path == "/nodes/mac1/containers" else {})
    with pytest.raises(ui.Fatal, match="debian-13-xfce is a Docker target on mac1, not a machine there: wjtest term runs "
                                       "Docker targets on this computer only \\(--on debian-13-xfce\\)"):
        termcmd.docker_on_node("mac1", name)
    termcmd.docker_on_node("mac1", "nothing-like-it")      # anything else: the error it had


def test_a_name_the_node_resolves_itself_is_leased_and_the_vm_says_what_it_is(monkeypatch):
    from wjtest.sharing import nodes
    from wjtest.catalog import vmenvs
    monkeypatch.setattr(vmenvs, "parse", lambda *a, **k: None)
    monkeypatch.setattr(nodes, "split", lambda ref, layout: ("mac1", "mac15"))
    monkeypatch.setattr(termcmd, "_remote", lambda ref, layout: ui.die("no machine mac15"))
    monkeypatch.setattr(termcmd, "docker_on_node", lambda node, name: None)
    assert termcmd.vm_machine("mac1/mac15") == ("mac1", None)
    assert termcmd.map_how("mac1", None) == "ssh"


def _node_here(monkeypatch, names=("pi",), me="box"):
    from wjtest.sharing import nodes
    monkeypatch.setattr(nodes, "get", lambda n, layout: object() if n in names else None)
    monkeypatch.setattr(nodes, "need", lambda n, layout: object() if n in names else ui.die(f"no node {n}"))
    monkeypatch.setattr(termcmd, "this_node", lambda: me)


def test_a_nodes_name_is_a_shell_on_that_computer_and_this_one_is_refused(monkeypatch):
    _node_here(monkeypatch, names=("pi", "box"))
    assert termcmd.host_node("pi") == "pi" and termcmd.host_node("node:pi") == "pi"
    assert termcmd.host_node("xfce") is None and termcmd.host_node("pi/debian-13") is None
    assert termcmd.host_node("image:pi") is None
    for on in ("box", "node:box", "BOX"):
        with pytest.raises(ui.Fatal, match="this computer"):
            termcmd.host_node(on)
    with pytest.raises(ui.Fatal, match="no node"):
        termcmd.host_node("node:nope")


class _HostClient:
    def __init__(self, info):
        self.info, self.asked = info, []

    def ensure(self):
        pass

    def request(self, method, path, **kw):
        self.asked.append((method, path))
        return self.info


@pytest.mark.parametrize("flag", ["--keep", "--root", "--desktop"])
def test_a_node_shell_takes_no_lease_options(monkeypatch, flag):
    _node_here(monkeypatch)
    with pytest.raises(ui.Fatal, match=flag):
        termcmd.run(["--on", "pi", flag])


def test_a_node_shell_asks_its_wjtestd_and_says_what_it_refuses(monkeypatch, tmp_path):
    from wjtest import client
    _node_here(monkeypatch)
    monkeypatch.setenv("HOME", str(tmp_path))           # from the home folder: no folder goes along
    monkeypatch.chdir(tmp_path)
    sessions = []
    monkeypatch.setattr(termcmd, "host_session", lambda c, path, q, label: sessions.append((path, q)) or 7)
    info = {"allowed": True, "user": "rpi", "shells": ["sh"], "cmd": True}
    monkeypatch.setattr(client, "Client", lambda layout: _HostClient(info))
    assert termcmd.run(["--on", "pi", "--", "ls", "-l", "a b"]) == 7
    assert sessions[-1] == ("/nodes/pi/host/terminal", {"exit": "1", "cmd": "ls -l 'a b'"})
    assert termcmd.run(["--on", "node:pi"]) == 7 and sessions[-1][1] == {"exit": "1"}
    with pytest.raises(ui.Fatal, match="offers sh"):
        termcmd.run(["--on", "pi", "--shell", "powershell"])
    info.pop("cmd")                                                     # an older wjtestd there
    with pytest.raises(ui.Fatal, match="older"):
        termcmd.run(["--on", "pi", "--", "ls"])
    assert termcmd.run(["--on", "pi"]) == 7                             # a shell it still opens
    info.update(allowed=False, why="a terminal on pi is for its admins")
    with pytest.raises(ui.Fatal, match="for its admins"):
        termcmd.run(["--on", "pi"])


def test_a_node_shell_takes_the_folder_only_when_asked(monkeypatch, tmp_path):
    import contextlib
    from wjtest import client
    _node_here(monkeypatch)
    monkeypatch.setenv("HOME", str(tmp_path))
    proj = tmp_path / "notes"
    proj.mkdir()
    monkeypatch.chdir(proj)
    sessions, brought = [], []
    monkeypatch.setattr(termcmd, "host_session", lambda c, path, q, label: sessions.append((path, q)) or 0)

    @contextlib.contextmanager
    def folder(c, node, here, copy=False):
        brought.append((node, here, copy))
        yield "/var/lib/wjtest/state/term-folders/notes-ab12cd"
    monkeypatch.setattr(termcmd, "NodeFolder", folder)
    info = {"allowed": True, "user": "rpi", "shells": ["sh"], "cmd": True, "folder": True}
    monkeypatch.setattr(client, "Client", lambda layout: _HostClient(info))
    assert termcmd.run(["--on", "pi", "--", "uptime"]) == 0              # by default: a plain shell, in its home
    assert brought == [] and sessions[-1][1] == {"exit": "1", "cmd": "uptime"}
    assert termcmd.run(["--on", "pi", "--map", "--", "wjtest", "test"]) == 0
    assert brought == [("pi", proj, False)]
    assert sessions[-1][1] == {"exit": "1", "cmd": "wjtest test", "cwd": "/var/lib/wjtest/state/term-folders/notes-ab12cd"}
    assert termcmd.run(["--on", "pi", "--copy"]) == 0 and brought[-1] == ("pi", proj, True)
    with pytest.raises(ui.Fatal, match="for a macOS VM"):
        termcmd.run(["--on", "pi", "--map", "nfs"])
    info.pop("folder")                                                  # an older wjtestd there
    with pytest.raises(ui.Fatal, match="older"):
        termcmd.run(["--on", "pi", "--map"])
    assert termcmd.run(["--on", "pi"]) == 0                             # a plain shell it still opens
    monkeypatch.chdir(tmp_path)
    with pytest.raises(ui.Fatal, match="cd into the folder"):
        termcmd.run(["--on", "pi", "--copy"])


def test_a_physical_machine_on_a_node_points_at_its_shell():
    class G:
        physical, windows, name = True, False, "this-raspberrypi"
    with pytest.raises(ui.Fatal, match="wjtest term --on pi"):
        termcmd.map_how("pi", G())


def test_the_session_pipes_bytes_both_ways_and_ends_with_the_exit_code(tmp_path, monkeypatch):
    """host_session against a pty WebSocket that echoes, then says {"exit": 5}: what's piped in
    goes up (with ^D at its end), what comes down is written out."""
    import asyncio
    import json
    import os
    import sys
    import threading

    from aiohttp import WSMsgType, web
    got = []

    async def handler(request):
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        assert request.query["exit"] == "1"
        async for msg in ws:
            if msg.type == WSMsgType.BINARY:
                got.append(msg.data)
                if msg.data.endswith(b"\x04"):
                    break
        await ws.send_bytes(b"".join(got).upper())
        await ws.send_str(json.dumps({"exit": 5}))
        await ws.close()
        return ws

    loop = asyncio.new_event_loop()
    app = web.Application()
    app.router.add_get("/api/v1/x", handler)
    runner = web.AppRunner(app)
    loop.run_until_complete(runner.setup())
    site = web.TCPSite(runner, "127.0.0.1", 0)
    loop.run_until_complete(site.start())
    port = runner.addresses[0][1]
    threading.Thread(target=loop.run_forever, daemon=True).start()

    class C:
        def aio(self):
            import aiohttp
            return aiohttp.TCPConnector(), f"http://127.0.0.1:{port}", {}

        def client_headers(self):
            return {}

    r, w = os.pipe()
    os.write(w, b"hello")
    os.close(w)
    out = open(tmp_path / "out", "wb")

    class F:
        def __init__(self, fd):
            self.fd = fd

        def fileno(self):
            return self.fd
    monkeypatch.setattr(sys, "stdin", F(r))
    monkeypatch.setattr(sys, "stdout", F(out.fileno()))
    try:
        assert termcmd.host_session(C(), "/x", {"exit": "1"}, "pi") == 5
    finally:
        out.close()
        os.close(r)
        loop.call_soon_threadsafe(loop.stop)
    assert (tmp_path / "out").read_bytes() == b"HELLO\x04"


def test_a_name_that_is_a_node_and_something_here_is_refused_saying_each_prefix(monkeypatch):
    """A node named as a target, a machine or an alias here: neither is guessed. Each prefix
    picks one (node:, docker:, vm:), and the prefixed forms resolve as before."""
    from wjtest.catalog import aliases, machines
    machines.add("debian-13", desktop="xfce", name="debian-13-xfce")       # a machine and a target
    aliases.set_alias("deb", "debian-13-i3")                               # a Docker target's alias
    aliases.set_alias("work", "debian-13-xfce")                            # a machine's (and a target's)
    _node_here(monkeypatch, names=("deb", "debian-13-xfce", "work", "plain", "box"))
    with pytest.raises(ui.Fatal, match=r"node deb \(--on node:deb\).*alias of debian-13-i3 here \(--on docker:deb\)"):
        termcmd.host_node("deb")
    with pytest.raises(ui.Fatal, match=r"--on node:debian-13-xfce.*Docker target here \(--on docker:debian-13-xfce\)"
                                       r".*a machine here \(--on vm:debian-13-xfce\)"):
        termcmd.host_node("debian-13-xfce")
    with pytest.raises(ui.Fatal, match="more than one thing"):
        termcmd.host_node("work")
    assert termcmd.host_node("node:deb") == "deb" and termcmd.host_node("plain") == "plain"
    for on in ("docker:deb", "vm:debian-13-xfce", "docker:debian-13-xfce", "deb/x"):
        assert termcmd.host_node(on) is None
    assert termcmd.is_vm("vm:debian-13-xfce") and not termcmd.is_vm("docker:deb")


def test_this_computers_name_is_refused_only_when_it_means_nothing_else(monkeypatch):
    from wjtest.catalog import machines
    machines.add("debian-13", desktop="xfce", name="debian-13-xfce")
    _node_here(monkeypatch, names=(), me="debian-13-xfce")
    assert termcmd.host_node("debian-13-xfce") is None                    # the machine, as before
    with pytest.raises(ui.Fatal, match="this computer"):
        termcmd.host_node("node:debian-13-xfce")


def test_vm_layer_aliases_take_vm_and_container_ones_docker(monkeypatch):
    from wjtest.catalog import aliases, vmenvs
    monkeypatch.setattr(aliases, "layer_aliases", lambda: {"a": "env:x@vm:windows-11", "b": "env:y@debian-13-xfce"})
    monkeypatch.setattr(aliases, "taken", lambda n: n)
    monkeypatch.setattr(vmenvs, "alias_on_vm", lambda v, layout: "@vm:" in v)
    assert termcmd.local_meanings("a")[0][1] == "vm:a" and termcmd.local_meanings("b")[0][1] == "docker:b"


def test_a_terminal_on_a_targets_layer_is_named_as_that_targets_but_never_as_its_own(monkeypatch):
    """wjtest term --on wjtest-tools:<key> (or <env>@<target>): wjtest-<target>-term-…, so the
    Docker page, the Dashboard and the widget show it under the target; its image in the hash,
    so it's never the container of a terminal on the target itself in the same folder."""
    folder = Path("/home/u/proj")
    own = termcmd.container_name("debian-13-xfce", "wjtest-debian-13-xfce", folder)
    layer = termcmd.container_name("debian-13-xfce", "wjtest-tools:a8763809b898e882", folder)
    other = termcmd.container_name("debian-13-xfce", "wjtest-tools:82a9a87ef56c0ee2", folder)
    assert own.startswith("wjtest-debian-13-xfce-term-proj-") and layer.startswith("wjtest-debian-13-xfce-term-proj-")
    assert len({own, layer, other}) == 3
    assert own == termcmd.container_name("debian-13-xfce", "wjtest-debian-13-xfce:latest", folder)    # as before

    def inspect(args, **kw):
        label = {"wjtest-tools:k": "debian-13-xfce", "wjtest-tools:gone": "no-such-target"}.get(args[-1], "")
        return subprocess.CompletedProcess(args, 0 if args[-1] != "missing" else 1, label + "\n", "")
    monkeypatch.setattr(subprocess, "run", inspect)
    assert termcmd.image_target("docker", "wjtest-tools:k") == "debian-13-xfce"
    for image in ("fedora:45", "wjtest-tools:gone", "missing"):
        assert termcmd.image_target("docker", image) is None


# ---- a named VM: made once, then come back to ----------------------------------------------

def test_a_vm_of_your_own_is_named_by_its_instance():
    from wjtest.containers import envs
    assert termcmd.own_vm("windows11/work") == ("windows11/work", None)
    assert termcmd.own_vm("vm:windows11/work") == ("windows11/work", None)
    assert termcmd.own_vm("windows11") is None                       # a fresh one is leased, as before
    assert termcmd.own_vm("lab1/m") is None                          # not a machine here: the lease says
    envs.set_user_env("a", {"toolsets": ["git"], "packages": []})
    envs.set_user_env("b", {"toolsets": ["cmake"], "packages": []})
    ref, n = termcmd.own_vm("b@a@vm:windows11/work")
    assert ref == "windows11/work" and (n.env, n.instance, [x["name"] for x in n.levels]) == ("b@a", "work", ["a", "b@a"])
    assert termcmd.own_vm("a@vm:windows11") is None
    assert termcmd.is_vm("windows11/work")


def _node(name="lab1"):
    import json
    from wjtest import config
    d = config.Layout().root / "nodes" / name
    d.mkdir(parents=True, exist_ok=True)
    (d / "node.json").write_text(json.dumps({"name": name, "address": "x", "fingerprint": "0" * 64}))


def test_a_vm_of_your_own_on_a_node_is_named_there_with_this_computers_name():
    _node()
    assert termcmd.own_vm("lab1/macos-27/installTest") == ("lab1/macos-27/installTest", None)
    assert termcmd.own_vm("lab1/macos-27") is None                   # a fresh one is leased there, as before
    assert termcmd.is_vm("lab1/macos-27/installTest")
    # Lowercase, and its name on the node starts with this computer's name there.
    assert termcmd.remote_name("dev_box", "installTest") == "dev-box-installtest"
    assert termcmd.remote_name("dev_box", "dev-box-installtest") == "dev-box-installtest"


def _own_remote(monkeypatch, tmp_path, st):
    """run_own_remote with lab1's wjtestd, the VM and the shell faked: the requests sent there."""
    from wjtest import client
    from wjtest.cli import clientcmds
    from wjtest.files import sshmap
    _node()
    folder = tmp_path / "proj"
    folder.mkdir(exist_ok=True)
    monkeypatch.chdir(folder)
    sent = []

    def request(self, method, path, body=None):
        sent.append((method, path, body))
        if path == "/nodes/lab1/info":
            return {"you": "dev_box"}
        if path == "/nodes/lab1/instances/macos-27/dev-box-installtest":
            return {"disk": st["made"], "running": st["running"], "life": "kept" if st["made"] else "temporary",
                    "owner": st.get("owner", "dev_box") if st["made"] else None, "os": "macos", "lease": None}
        if method == "POST" and path.endswith("/start"):
            st["running"] = True
            return {"id": "j-1"}
        if method == "POST" and path == "/nodes/lab1/instances/macos-27":
            st.update(made=True, running=True)
            return {"id": "l-ab12", "info": {"start_job": "j-2"}}
        raise AssertionError(path)
    monkeypatch.setattr(client.Client, "ensure", lambda self: self)
    monkeypatch.setattr(client.Client, "request", request)
    monkeypatch.setattr(client.Client, "follow", lambda self, job, at="": 0)
    monkeypatch.setattr(clientcmds, "wait_lease", lambda c, lease, at="": 0)
    vm = FakeVM(False)
    vm.g.macos = True
    monkeypatch.setattr(remotevm, "vm", lambda ref, layout, c: vm)
    monkeypatch.setattr(sshmap, "pick_port", lambda: 45678)
    shells = []
    monkeypatch.setattr(subprocess, "run", lambda argv, **k: shells.append(argv) or subprocess.CompletedProcess(argv, 0))
    return sent, shells


def test_on_a_node_the_first_run_makes_it_kept_and_the_next_come_back(monkeypatch, tmp_path):
    st = {"made": False, "running": False}
    sent, shells = _own_remote(monkeypatch, tmp_path, st)
    on = ["--on", "lab1/macos-27/installTest"]
    assert termcmd.run(on) == 0
    made = [x for x in sent if x[0] == "POST"]
    assert made == [("POST", "/nodes/lab1/instances/macos-27",
                     {"name": "dev-box-installtest", "on": "setup", "life": "kept", "display": "headless"})]
    assert "mount_nfs" in shells[-1][1]                            # the folder over SSH (macOS: NFS)
    # Running: joined, nothing made or started.
    sent.clear()
    assert termcmd.run(on) == 0
    assert not [x for x in sent if x[0] == "POST"]
    # Stopped: started again, as it is.
    st["running"] = False
    sent.clear()
    assert termcmd.run(on) == 0
    assert [x[1] for x in sent if x[0] == "POST"] == ["/nodes/lab1/instances/macos-27/dev-box-installtest/start"]


def test_on_a_node_someone_elses_vm_by_that_name_is_refused(monkeypatch, tmp_path):
    st = {"made": True, "running": True, "owner": "other_pc"}
    sent, shells = _own_remote(monkeypatch, tmp_path, st)
    with pytest.raises(ui.Fatal, match="other_pc's, not this computer's"):
        termcmd.run(["--on", "lab1/macos-27/installTest"])
    assert not [x for x in sent if x[0] == "POST"] and not shells


class OwnG:
    windows, macos, physical, name = True, False, False, "windows11"

    def __init__(self, st):
        self.st = st
        self.disk = type("D", (), {"exists": lambda _: st["made"]})()

    def instance_meta(self):
        return {"layer": self.st.get("layer", ""), **({"share": self.st["share"]} if self.st.get("share") else {})}


def _own(monkeypatch, tmp_path, st):
    """run_own with the VM, wjtestd and the shell faked: (jobs run, environments built, drives mounted, shells)."""
    from wjtest import client
    from wjtest.catalog import guests
    from wjtest.files import sshmap
    from wjtest.catalog import vmenvs
    from wjtest.files import winmap
    folder = tmp_path / "proj"
    folder.mkdir(exist_ok=True)
    monkeypatch.chdir(folder)
    jobs, built, mounted, shells = [], [], [], []

    class OwnVM(FakeVM):
        def running(self):
            return st["running"]
    vm = OwnVM(True)

    def run_job(self, argv):
        jobs.append(argv)
        st.update(made=True, running=True, share=argv[argv.index("--share") + 1] if "--share" in argv else st.get("share"))
        return 0
    monkeypatch.setattr(client.Client, "ensure", lambda self: self)
    monkeypatch.setattr(client.Client, "request", lambda self, m, p, b=None: {"virtiofsd": True})
    monkeypatch.setattr(client.Client, "run_job", run_job)
    monkeypatch.setattr(guests, "load", lambda ref, layout: OwnG(st))
    monkeypatch.setattr("wjtest.providers.qemu.VM", lambda g, layout: vm)
    monkeypatch.setattr(vmenvs, "ensure", lambda n, layout, c=None, **k: built.append(n.env) or "tools-00000000-0000000000aa")
    monkeypatch.setattr(vmenvs, "chain_key", lambda g, reqs: "tools-00000000-0000000000aa")
    monkeypatch.setattr(winmap, "mount", lambda vm, layout: mounted.append("W:") or "W:")
    monkeypatch.setattr(sshmap, "ensure_sshfs", lambda vm, layout, w: mounted.append("sshfs"))
    monkeypatch.setattr(sshmap, "pick_port", lambda: 45678)
    monkeypatch.setattr(subprocess, "run", lambda argv, **k: shells.append(argv) or subprocess.CompletedProcess(argv, 0))
    return str(folder), jobs, built, mounted, shells


def test_the_first_run_makes_it_and_the_next_comes_back(monkeypatch, tmp_path):
    from wjtest.containers import envs
    envs.set_user_env("a", {"toolsets": ["git"], "packages": []})
    st = {"made": False, "running": False}
    folder, jobs, built, mounted, shells = _own(monkeypatch, tmp_path, st)
    on = ["--on", "a@vm:windows11/work"]
    assert termcmd.run(on) == 0
    # Made: its environment built first, kept, the folder given at its start (W:).
    assert built == ["a"] and mounted == ["W:"]
    assert jobs == [["vm", "up", "windows11/work", "--keep", "--layer", "tools-00000000-0000000000aa", "--share", folder, "--share-rw"]]
    # Running, from the same folder: joined, nothing started or built.
    assert termcmd.run(on) == 0
    assert len(jobs) == 1 and built == ["a"] and mounted == ["W:", "W:"]
    # Stopped: started again (on the layer it was made on), the folder given again.
    st["running"] = False
    assert termcmd.run(on) == 0
    assert jobs[-1] == ["vm", "up", "windows11/work", "--keep", "--share", folder, "--share-rw"] and built == ["a"]


def test_coming_back_from_another_folder_maps_it_over_ssh(monkeypatch, tmp_path):
    st = {"made": True, "running": True, "share": "/elsewhere"}
    folder, jobs, built, mounted, shells = _own(monkeypatch, tmp_path, st)
    assert termcmd.run(["--on", "windows11/work"]) == 0
    assert jobs == [] and mounted == ["sshfs"]                     # W: is /elsewhere's: this one is X:
    import base64
    script = base64.b64decode(shells[-1][1].split()[-1]).decode("utf-16-le")
    assert "'X:'" in script and script.endswith("Set-Location -LiteralPath 'X:\\'")


def test_a_vm_made_on_an_older_layer_is_said_and_kept(monkeypatch, tmp_path):
    from wjtest.containers import envs
    envs.set_user_env("a", {"toolsets": ["git"], "packages": []})
    st = {"made": True, "running": True, "layer": "tools-11111111-111111111111"}
    folder, jobs, built, mounted, shells = _own(monkeypatch, tmp_path, st)
    st["share"] = folder
    said = []
    monkeypatch.setattr(ui, "warn", said.append)
    assert termcmd.run(["--on", "a@vm:windows11/work"]) == 0
    assert built == [] and "it's tools-00000000-0000000000aa now" in said[0] and "vm discard windows11/work" in said[0]


def test_wjtestd_takes_a_folder_for_its_own_user_only():
    from wjtest.daemon import server
    assert server.up_options(["--keep", "--share", "/home/u/p", "--share-rw"]) == {"life": "kept", "share": "/home/u/p", "share_rw": "1"}
    assert server.up_options(["--share", "relative"]) is None


def test_wjtestd_refuses_a_folder_it_cant_share(tmp_path):
    from test_daemon import fake_command

    from wjtest import config
    from wjtest.daemon import server
    d = server.Daemon(config.Layout(), capacity_mb=8000, command=fake_command, ui_port=0)
    for remote, folder, why in ((True, str(tmp_path), "for its own user"), (False, str(tmp_path / "nope"), "no such folder")):
        with pytest.raises(server.Refused, match=why):
            d.submit_command(["vm", "up", "windows11/work", "--keep", "--share", folder], None, {}, user="me", remote=remote)


@pytest.mark.skipif(sys.platform == "win32", reason="ptys: Linux and macOS")
def test_a_terminals_command_has_the_pty_as_its_terminal():
    # sudo's password prompt opens /dev/tty: the pty must be the session's controlling terminal.
    import asyncio
    import pty
    from wjtest.daemon import ptys

    async def run(argv):
        m, s = pty.openpty()
        p = await asyncio.create_subprocess_exec(*argv, stdin=s, stdout=s, stderr=s, start_new_session=True)
        os.close(s)
        await p.wait()
        out = b""
        with contextlib.suppress(OSError):
            while chunk := os.read(m, 4096):
                out += chunk
        os.close(m)
        return p.returncode, out.decode()
    probe = ["sh", "-c", "if (exec </dev/tty) 2>/dev/null; then echo has-tty; else echo no-tty; fi"]
    assert asyncio.run(run(ptys.with_ctty(probe)))[1].strip() == "has-tty"
    rc, out = asyncio.run(run(ptys.with_ctty(["wjtest-no-such-command"])))
    assert rc == 127 and "wjtest-no-such-command" in out


def test_a_folder_on_a_node_hides_what_the_project_excludes(tmp_path):
    from wjtest.cli import termcmd
    (tmp_path / "wjtest.toml").write_text('[project]\nname = "p"\nexclude = ["/keys/", "nohup.out"]\n')
    (tmp_path / "app").mkdir()
    hidden = termcmd._hidden_in(tmp_path)
    assert hidden("keys/") and hidden("keys/release.keystore") and hidden("nohup.out") and not hidden("app/")
    sub = termcmd._hidden_in(tmp_path / "app")            # from a subfolder: the project's paths still
    assert sub("nohup.out") and not sub("main.c")
    (tmp_path / "wjtest.toml").write_text('[project]\nname = "p"\n')
    hidden = termcmd._hidden_in(tmp_path)
    assert hidden is None or not hidden("keys/release.keystore")


def test_a_node_that_refuses_the_folder_is_said_not_crashed(monkeypatch, tmp_path):
    """The node's answer ends the connection before the folder is used: its reason, whether or
    not the connection's loop has closed by then."""
    import asyncio
    folder = termcmd.NodeFolder(None, "pi", tmp_path)

    def run(query):
        async def main():
            folder.loop, folder.stop = asyncio.get_running_loop(), asyncio.Event()
            folder.result["error"] = "sshfs isn't installed on pi"
        asyncio.run(main())                                 # its loop closed, as after the node's answer
        folder.ready.set()
    monkeypatch.setattr(folder, "_run", run)
    with pytest.raises(ui.Fatal, match="sshfs isn't installed on pi"):
        folder.__enter__()


def test_the_folder_goes_along_as_asked_and_an_agent_asks(monkeypatch):
    from wjtest import agents
    mode = lambda *argv: termcmd.folder_mode(termcmd.parse(["--on", "x", *argv])[0], "map")  # noqa: E731
    assert mode() == "map" and mode("--copy") == "copy" and mode("--no-map") == "none" and mode("--map") == "map"
    assert termcmd.parse(["--on", "x", "--map", "sync"])[0].map == "sync"
    assert termcmd.folder_mode(termcmd.parse(["--on", "x"])[0], "none") == "none"      # a node's default
    with pytest.raises(ui.Fatal, match="one of them"):
        mode("--copy", "--no-map")
    with pytest.raises(SystemExit):
        termcmd.parse(["--on", "x", "--map", "ftp"])
    monkeypatch.setattr(agents, "current", lambda: "claude-code")
    assert mode() == "none"                                             # an agent: only when it asks
    assert mode("--map") == "map" and mode("--copy") == "copy"


def test_a_container_without_the_folder_is_never_the_one_with_it(tmp_path):
    with_it = termcmd.container_name("debian-13-xfce", "wjtest/debian-13-xfce", tmp_path / "notes")
    without = termcmd.container_name("debian-13-xfce", "wjtest/debian-13-xfce", tmp_path / "notes", bare=True)
    assert with_it != without and without.startswith("wjtest-debian-13-xfce-term-notes-nomap-")


def test_x11_opens_a_linux_vms_programs_on_this_desktop(tmp_path, monkeypatch):
    from wjtest import agents
    from wjtest.cli import x11
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DISPLAY", ":0")
    monkeypatch.setattr(agents, "current", lambda: "")
    monkeypatch.setattr(x11.shutil, "which", lambda *a, **k: "/usr/bin/xauth")
    monkeypatch.setattr(termcmd, "is_vm", lambda on: on != "xfce")
    on = [_g()]
    monkeypatch.setattr(termcmd, "vm_machine", lambda _on: ("lab1", on[0]))
    vm = FakeVM(False)
    asked = []
    vm.ssh = lambda script, **k: asked.append(script) or subprocess.CompletedProcess([], 0, "wjtest: installing xauth\n", "")
    requests, leased = _fake_lease(monkeypatch, vm, {}, at="/nodes/lab1")
    monkeypatch.setattr(remotevm, "vm", lambda ref, layout, c: vm)
    shells = []
    monkeypatch.setattr(subprocess, "run", lambda argv, **k: shells.append(argv) or subprocess.CompletedProcess(argv, 0))
    go = ["--on", "lab1/m", "--no-map", "--x11"]
    assert termcmd.run(go) == 0
    assert asked == [x11.GUEST] and "-Y" in shells[-1] and any(x11.CHECK in x for x in shells[-1])
    assert termcmd.run(go[:-1]) == 0 and "-Y" not in shells[-1] and len(asked) == 1        # only when asked
    # Refused before anything is leased.
    leased.clear()

    def refused(match, argv=go):
        with pytest.raises(ui.Fatal, match=match):
            termcmd.run(argv)
        assert leased == []
    refused("isn't one", ["--on", "xfce", "--x11"])
    on[0] = _g(windows=True)
    refused("isn't one")
    on[0] = _g()
    monkeypatch.setattr(agents, "current", lambda: "claude-code")
    refused("AI agent")
    monkeypatch.setattr(agents, "current", lambda: "")
    monkeypatch.delenv("DISPLAY")
    refused("no X11 display")
