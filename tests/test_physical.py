"""Physical machines: tests on real computers instead of VMs, over SSH.

Off until set up on purpose (`wjtest physical enable|add`); leased by one holder at a time;
never powered off; their release deletes what wjtest copied there. The end-to-end test runs a
private sshd as this user on a free port, with its own authorized_keys: nothing of the real
~/.ssh is touched."""

import asyncio
import getpass
import os
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

from wjtest import RECIPES, config
from wjtest.catalog import guests, machines
from wjtest.cli import physicalcmds
from wjtest import ui
from wjtest.daemon import server
from wjtest.providers import physical, qemu

from test_daemon import client_for, fake_command, wait_job


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("WJTEST_CONFIG", str(tmp_path / "cfg" / "wjtest"))
    return config.Layout(tmp_path / "home")


def add(name="box", **kw):
    args = {"address": "10.0.0.5", "user": "alice", "os": "linux", **kw}
    return machines.add_physical(name, **args)


# ---- definitions --------------------------------------------------------------------------------

def test_a_physical_machine_is_defined_by_address_and_account(cfg):
    path = add(port=2200)
    text = path.read_text()
    assert 'kind = "ssh"' in text and "port = 2200" in text and "not a sandbox" in text.lower()
    g = guests.load("box", cfg)
    assert g.physical and g.os == "linux" and (g.ssh_host, g.ssh_user, g.port()) == ("10.0.0.5", "alice", 2200)
    assert g.usable() and g.image() is None
    assert machines.is_physical("box") and "box" in machines.names()


def test_bad_physical_definitions_are_refused(cfg):
    for kw, why in (({"os": "beos"}, "os ="), ({"address": ""}, "address"), ({"user": ""}, "account"),
                    ({"arch": "mips"}, "arch")):
        with pytest.raises(ui.Fatal, match=why):
            add(**kw)
    with pytest.raises(ui.Fatal, match="bad machine name"):
        add(name="Bad Name")
    machines.user_dir().mkdir(parents=True, exist_ok=True)
    (machines.user_dir() / "odd.toml").write_text('kind = "ssh"\naddress = "h"\nuser = "u"\nmemory = "8G"\n')
    with pytest.raises(ui.Fatal, match="has no memory"):
        guests.load("odd", cfg)
    (machines.user_dir() / "odd.toml").write_text('kind = "ssh"\naddress = "h"\nuser = "u"\nshare = true\n')
    with pytest.raises(ui.Fatal, match="paired with the node"):
        guests.load("odd", cfg)
    (machines.user_dir() / "odd.toml").write_text('kind = "ssh"\naddress = "h"\nuser = "u"\nshare = ["no way"]\n')
    with pytest.raises(ui.Fatal, match="paired with the node"):
        guests.load("odd", cfg)
    (machines.user_dir() / "odd.toml").write_text('kind = "ssh"\nos = "windows"\naddress = "h"\nuser = "u"\n'
                                                  'share = ["bob"]\n')
    with pytest.raises(ui.Fatal, match="Windows machine isn't supported"):
        guests.load("odd", cfg)


def test_vms_are_unchanged(cfg):
    g = guests.Guest("vm", {**guests.DEFAULTS}, cfg)
    assert not g.physical and (g.ssh_host, g.ssh_user) == ("127.0.0.1", "tester")
    assert type(qemu.VM(g, cfg)) is qemu.VM


# ---- the provider -------------------------------------------------------------------------------

def test_ssh_goes_to_the_address_as_the_account_with_a_pinned_host_key(cfg):
    add(port=2200)
    vm = qemu.VM(guests.load("box", cfg), cfg)
    assert isinstance(vm, physical.PhysicalVM) and vm.physical
    o = vm.ssh_opts()
    for pair in (["-p", "2200"], ["-o", "HostName=10.0.0.5"], ["-o", "User=alice"],
                 ["-o", "StrictHostKeyChecking=accept-new"], ["-o", "IdentitiesOnly=yes"]):
        assert any(o[i:i + 2] == pair for i in range(len(o)))
    assert f"UserKnownHostsFile={cfg.root / 'physical' / 'known_hosts'}" in o
    assert ["-P", "2200"] == vm.scp_opts()[2:4]
    # ssh lets -o HostName/User override the tester@127.0.0.1 every command gives.
    if shutil.which("ssh"):
        out = subprocess.run(["ssh", "-G", *o, "tester@127.0.0.1"], capture_output=True, text=True).stdout
        assert "user alice" in out and "hostname 10.0.0.5" in out and "port 2200" in out


def test_its_key_is_not_the_guest_key_the_node_hands_out(cfg):
    """Enrolled users are given the VMs' guest key (GET /guest-key), and a VM's network
    reaches this computer's SSH: physical machines trust a key of their own."""
    from wjtest import util
    add()
    k = physical.key_file(guests.load("box", cfg), cfg)
    assert k == cfg.root / "physical" / "id_ed25519" and k.exists()
    assert k.read_bytes() != util.guest_key(cfg).read_bytes()
    assert physicalcmds.public_key(cfg).split()[1] not in util.guest_key(cfg).with_suffix(".pub").read_text()


def test_a_key_of_its_own(cfg, tmp_path):
    add(key=str(tmp_path / "id_x"))
    assert physical.key_file(guests.load("box", cfg), cfg) == tmp_path / "id_x"


def test_never_powered_off_and_nothing_to_build(cfg, monkeypatch):
    add()
    vm = qemu.VM(guests.load("box", cfg), cfg)
    ran = []
    monkeypatch.setattr(vm, "ssh", lambda cmd, **kw: ran.append(cmd) or subprocess.CompletedProcess([], 0))
    monkeypatch.setattr(vm, "reachable", lambda: True)
    vm.up()
    assert vm.running() and vm.g.instance_meta()["physical"]
    assert vm.down() is True and not vm.running()
    vm.kill()
    assert vm.poweroff_inside() is False and not any("poweroff" in c or "shutdown" in c for c in ran)
    for f in (vm.create, vm.suspend, vm.rm, lambda: vm.session("x11"), lambda: vm.save_layer("k", {})):
        with pytest.raises(ui.Fatal, match="physical machine"):
            f()
    with pytest.raises(ui.Fatal, match="no layers"):
        vm.up("myapp-0123")


def test_up_refuses_a_machine_that_does_not_answer(cfg, monkeypatch):
    add()
    vm = qemu.VM(guests.load("box", cfg), cfg)
    monkeypatch.setattr(vm, "reachable", lambda: False)
    with pytest.raises(ui.Fatal, match="does not answer SSH"):
        vm.up()
    assert not vm.running()


@pytest.mark.parametrize("path,ok", [
    ("myapp-src", True), ("src/myapp", True), (".cache/wjtest/checks", True), ("C:\\src\\myapp", True),
    ("C:\\out\\r-1.tar", True), ("", False), ("/etc", False), ("..", False), ("a/../../b", False),
    ("~/x", False), ("C:\\Windows", False), ("D:\\src\\x", False), ("-rf", False), (".", False)])
def test_only_its_own_paths_are_deleted(path, ok):
    assert physical.safe_rel(path) is ok


def test_release_deletes_what_wjtest_copied_there(cfg, monkeypatch):
    add()
    vm = qemu.VM(guests.load("box", cfg), cfg)
    ran = []
    monkeypatch.setattr(vm, "ssh", lambda cmd, **kw: ran.append(cmd) or subprocess.CompletedProcess([], 0))
    monkeypatch.setattr(vm, "reachable", lambda: True)
    vm.up()
    vm.track("myapp-src", "src/myapp", "/etc", "myapp-src")
    assert vm.g.instance_meta()["paths"] == ["myapp-src", "src/myapp"]
    vm.down()
    vm.discard()
    # The lease's session hooks at its start; at its end, what it started stopped, then its files.
    assert ran[0] == physical.session_script() and ran[1].startswith("env -u WJTEST_LEASED sh -c ")
    assert ran[2:] == ["cd && rm -rf -- myapp-src src/myapp .cache/wjtest/checks .cache/wjtest/out"]
    assert not vm.g.instance.exists()


def test_windows_cleanup_stays_in_the_profile_and_c_src(cfg, monkeypatch):
    add(name="win", os="windows")
    vm = qemu.VM(guests.load("win", cfg), cfg)
    ran = []
    monkeypatch.setattr(vm, "ssh", lambda cmd, **kw: ran.append(cmd) or subprocess.CompletedProcess([], 0))
    monkeypatch.setattr(vm, "reachable", lambda: True)
    vm.up()
    vm.track("myapp-src", "C:\\src\\it's")
    vm.down()
    vm.discard()
    assert "(Join-Path $env:USERPROFILE 'myapp-src')" in ran[0] and "'C:\\src\\it''s'" in ran[0]
    assert "-LiteralPath" in ran[0]


# ---- the daemon ---------------------------------------------------------------------------------

@pytest.fixture
def daemon(cfg):
    return server.Daemon(cfg, capacity_mb=1000, command=fake_command, ui_port=0)


def test_holding_one_nobody_leased_says_to_lease_it(daemon):
    """wjtest check <it> without a lease: the hold is refused with what to do (a real computer
    is never "up" as a VM is: no wjtest vm up)."""
    add()

    async def go():
        c, h = await client_for(daemon)
        try:
            ws = await c.ws_connect("/api/v1/instances/box/default/hold?label=check", headers=h)
            msg = await ws.receive_json(timeout=5)
            assert "physical machine nobody holds: wjtest lease box" in msg["error"] and "vm up" not in msg["error"]
            await ws.close()
        finally:
            await c.close()
    asyncio.run(go())


def test_checks_on_it_have_no_progress_endpoint(cfg, monkeypatch, tmp_path):
    """No way back to wjtestd from a real computer: the agent's progress and network reports
    are off (they'd go to 10.0.2.100, QEMU's guests' address, someone else's on a network)."""
    from wjtest.checks import bundle
    from wjtest.cli import guestcmds
    from wjtest import project
    add()
    (tmp_path / "checks").mkdir()
    (tmp_path / "wjtest.toml").write_text('[project]\nname = "p"\n[checks]\ndir = "checks"\n')
    vm = physical.PhysicalVM(guests.load("box", cfg), cfg)
    ran = []
    monkeypatch.setattr(guestcmds, "linux_driver", lambda vm: ("x11", "x11"))
    monkeypatch.setattr(bundle, "build", lambda project, layout: tmp_path / "checks")
    out = tmp_path / "out"
    # The results coming back, as from the guest's out/ (a run without them is an error).
    monkeypatch.setattr(vm, "rsync", lambda *a: a[-1] != f"{out}/" or (out / "results.json").write_text("{}") or True)
    monkeypatch.setattr(vm, "screenshot", lambda path: False)
    monkeypatch.setattr(vm, "ssh", lambda cmd, **kw: ran.append(cmd) or subprocess.CompletedProcess([], 0))
    assert guestcmds._check(vm, project.find(tmp_path), cfg, None, out) == 0
    assert "WJTEST_PROGRESS_URL= " in ran[-1] and "run.py" in ran[-1]


@pytest.mark.parametrize("session, grim, want", [
    ("wayland labwc:wlroots", True, ("wayland", "labwc")),
    ("x11 LXDE", True, ("x11", "x11")),
    ("wayland KDE", True, ("wayland", "kwin")),
    ("wayland labwc:wlroots", False, "sudo apt install grim"),
    ("wayland Hyprland", True, "no check driver"),
])
def test_the_check_driver_follows_the_session(cfg, monkeypatch, session, grim, want):
    from wjtest.cli import guestcmds
    add()
    vm = physical.PhysicalVM(guests.load("box", cfg), cfg)
    kind, desktop = session.split(" ", 1)
    monkeypatch.setattr(vm, "ssh_ok", lambda cmd: grim or "grim" not in cmd)
    monkeypatch.setattr(vm, "ssh_out", lambda cmd: kind if "SESSION_TYPE" in cmd else desktop)
    if isinstance(want, tuple):
        assert guestcmds.linux_driver(vm) == want
    else:
        with pytest.raises(ui.Fatal, match=want):
            guestcmds.linux_driver(vm)


def test_its_login_only_records_the_session(tmp_path):
    """A real computer's login is its owner's: wjtest's login script records the session and
    starts nothing (the projects' session hooks start with a lease: start_session)."""
    from wjtest.checks import sessionrec
    script = sessionrec.RECORDER_SH
    assert script.startswith("#!/bin/sh") and "session.env" in script and "session.d" not in script
    assert "session.d" not in Path(sessionrec.__file__).read_text().split('"""', 2)[2]
    (tmp_path / "session.sh").write_text(script)
    assert subprocess.run(["sh", "-n", str(tmp_path / "session.sh")]).returncode == 0


def _sh(script, home, env=None):
    return subprocess.run(["sh", "-c", script], env={"PATH": os.environ["PATH"], "HOME": str(home), **(env or {})},
                          capture_output=True, text=True)


def test_the_recorder_writes_what_its_shell_copy_writes(tmp_path, monkeypatch):
    """sessionrec.record() (where wjtest runs) and RECORDER_SH (a machine without wjtest) write
    the same session.env: the session's display and bus, quoted for sh, nothing else."""
    from wjtest.checks import sessionrec
    env = {"DISPLAY": ":0", "XDG_SESSION_TYPE": "x11", "XDG_CURRENT_DESKTOP": "it's LXDE",
           "DBUS_SESSION_BUS_ADDRESS": "unix:path=/run/user/1000/bus", "OTHER": "no"}
    monkeypatch.setenv("HOME", str(tmp_path / "a"))
    py = Path(sessionrec.record(env)).read_text()
    r = _sh(sessionrec.RECORDER_SH, tmp_path / "b", env)
    assert r.returncode == 0, r.stderr
    sh = (tmp_path / "b" / ".cache/wjtest/session.env").read_text()
    assert sorted(py.splitlines()) == sorted(sh.splitlines()) and "OTHER" not in py
    got = _sh(f". {tmp_path}/a/.cache/wjtest/session.env; echo \"$XDG_CURRENT_DESKTOP\"", tmp_path).stdout
    assert got == "it's LXDE\n"


def test_where_wjtest_runs_its_login_runs_wjtests_own_recorder(cfg, tmp_path):
    """This computer (physical enable): the login entry runs wjtest's module with wjtest's
    Python, so an update of wjtest updates it."""
    add(name="here", address="127.0.0.1", user=getpass.getuser(), transport="local")
    script = physical.linux_setup(physical.PhysicalVM(guests.load("here", cfg), cfg))
    (tmp_path / ".cache/wjtest").mkdir(parents=True)
    (tmp_path / ".cache/wjtest/session.env").write_text("export DISPLAY=':0'\n")
    r = _sh(script, tmp_path)
    assert r.returncode == 0, r.stderr
    entry = (tmp_path / ".config/autostart/wjtest-session.desktop").read_text()
    assert f"Exec={sys.executable} -m wjtest.checks.sessionrec\n" in entry
    assert "session: recorded" in r.stdout
    r = subprocess.run([sys.executable, "-m", "wjtest.checks.sessionrec"], capture_output=True, text=True,
                       env={"PATH": os.environ["PATH"], "HOME": str(tmp_path), "DISPLAY": ":5"})
    assert r.returncode == 0 and "DISPLAY=':5'" in (tmp_path / ".cache/wjtest/session.env").read_text()


def test_over_ssh_its_login_runs_a_copy_each_lease_refreshes(cfg, tmp_path):
    """A machine reached over SSH may have no wjtest: a shell copy of the recorder, which a
    lease's start brings up to date (as one set up before the recorder changed)."""
    from wjtest.checks import sessionrec
    add()
    script = physical.linux_setup(physical.PhysicalVM(guests.load("box", cfg), cfg))
    r = _sh(script, tmp_path)
    assert r.returncode == 0, r.stderr
    rec = tmp_path / ".local/share/wjtest-session/session.sh"
    assert rec.read_text() == sessionrec.RECORDER_SH and os.access(rec, os.X_OK)
    entry = (tmp_path / ".config/autostart/wjtest-session.desktop").read_text()
    assert f"Exec={tmp_path}/.local/share/wjtest-session/session.sh\n" in entry
    rec.write_text("#!/bin/sh\necho old > \"$HOME/.cache/tb/session.env\"\n")
    (tmp_path / ".cache/wjtest").mkdir(parents=True, exist_ok=True)
    (tmp_path / ".cache/wjtest/session.env").write_text("export DISPLAY=':0'\n")
    lease = physical.session_script().replace(physical.START_SESSION, "")
    assert _sh(lease, tmp_path).returncode == 0
    assert rec.read_text() == sessionrec.RECORDER_SH
    mtime = rec.stat().st_mtime_ns
    _sh(lease, tmp_path)
    assert rec.stat().st_mtime_ns == mtime                 # unchanged: not written again


@pytest.mark.skipif(not os.path.exists("/proc/self/environ"), reason="needs /proc")
def test_with_none_recorded_it_takes_the_running_sessions(tmp_path):
    """No session.env (setup, or a recorder that changed, before the next login): one of the
    account's desktop processes has the session's environment; SSH's and a lease's don't count."""
    from wjtest.checks import sessionrec
    desk = subprocess.Popen(["sleep", "30"], env={"PATH": os.environ["PATH"], "DISPLAY": ":77", "XDG_SESSION_TYPE": "x11"})
    try:
        r = _sh(sessionrec.FROM_RUNNING_SH, tmp_path)
        assert r.returncode == 0 and "taken from the running desktop session" in r.stdout
        rec = (tmp_path / ".cache/wjtest/session.env").read_text()
        assert "export DISPLAY=" in rec and "XDG_SESSION_TYPE=" in rec
        assert _sh(sessionrec.FROM_RUNNING_SH, tmp_path).stdout == ""    # recorded: left as it is
    finally:
        desk.kill()
        desk.wait()


def test_everything_it_runs_carries_the_lease_mark(cfg):
    add(name="here", address="127.0.0.1", user=getpass.getuser(), transport="local")
    vm = physical.PhysicalVM(guests.load("here", cfg), cfg)
    assert "export WJTEST_LEASED=here; echo hi" in vm.argv("echo hi")[-1]
    assert "WJTEST_LEASED=here" in vm.argv(None)[-1] and vm.argv(None)[-1].endswith("-l")
    add()                                       # over SSH: the remote command carries it
    ssh = physical.PhysicalVM(guests.load("box", cfg), cfg).argv("true")
    assert ssh[-1] == "export WJTEST_LEASED=box; true"
    assert physical.marked(guests.Guest("w", {**guests.DEFAULTS, "GUEST_KIND": "ssh", "GUEST_OS": "windows"}, cfg),
                           "dir") == "dir"


def test_the_leases_end_stops_what_it_started_and_nothing_else(cfg):
    """What wjtest's commands started, detached or not (a session hook's player, a deploy's
    app), stops when the lease ends; the account's other processes stay."""
    add(name="here", address="127.0.0.1", user=getpass.getuser(), transport="local")
    g = guests.load("here", cfg)
    vm = physical.PhysicalVM(g, cfg)
    g.instance.mkdir(parents=True, exist_ok=True)
    g.up_file.write_text("x")
    vm.ssh("sleep 300 >/dev/null 2>&1 & setsid sleep 301 >/dev/null 2>&1 </dev/null &")
    other = subprocess.Popen(["sleep", "302"])
    try:
        def ours():
            out = subprocess.run(["pgrep", "-u", str(os.getuid()), "-f", "^sleep 30[01]$"], capture_output=True, text=True).stdout.split()
            return [p for p in out if f"{physical.LEASE_VAR}=here" in Path(f"/proc/{p}/environ").read_bytes().decode(errors="replace")]
        for _ in range(50):
            if len(ours()) == 2:
                break
            time.sleep(0.05)
        assert len(ours()) == 2
        assert vm.down() is True
        assert ours() == [] and other.poll() is None and not g.up_file.exists()
    finally:
        other.kill()
        subprocess.run(["pkill", "-u", str(os.getuid()), "-f", "^sleep 30[01]$"])


def test_a_lease_is_exclusive_needs_no_memory_and_cleans_up(daemon):
    add()

    async def go():
        c, h = await client_for(daemon)
        try:
            a = await (await c.post("/api/v1/leases", json={"target": "qemu:box"}, headers=h)).json()
            assert a["state"] == "active" and a["ref"] == "box" and a["mem_mb"] == 0
            j = await wait_job(c, h, a["info"]["start_job"])
            assert j["argv"] == ["vm", "up", "box"]
            # The next one waits (the same holder asking again gets theirs back).
            server.physical_lease(daemon, server.Caller("bob", admin=False), daemon._guest("box"), {})
            assert [x.state for x in daemon.leases.current()] == ["active", "queued"]
            r = await c.post("/api/v1/leases", json={"target": "qemu:box", "layer": "myapp-0123"}, headers=h)
            assert r.status == 409 and "no layers" in await r.text()
            daemon._guest("box").up_file.parent.mkdir(parents=True, exist_ok=True)
            daemon._guest("box").up_file.write_text("x")      # what the fake `vm up` didn't do
            r = await (await c.delete(f"/api/v1/leases/{a['id']}", headers=h)).json()
            j = await wait_job(c, h, r["jobs"][0])
            assert j["argv"] == ["vm", "down", "box"]
            t = await (await c.get("/api/v1/targets", headers=h)).json()
            box = next(x for x in t["vms"] if x["guest"] == "box")
            assert box["physical"] == {"address": "10.0.0.5", "user": "alice", "port": 22, "this": False}
            assert box["mem_mb"] == 0 and box["versions"] == [] and box["layers"] == []
        finally:
            await c.close()
    asyncio.run(go())


def test_only_this_computers_own_users(daemon, cfg):
    add()
    bob = server.Caller("bob", admin=False, remote=True)
    with pytest.raises(server.Refused, match="own users"):
        server.physical_lease(daemon, bob, daemon._guest("box"), {})
    with pytest.raises(server.Refused, match="own users"):
        daemon.submit_command(["vm", "up", "box"], None, {}, user="bob", remote=True)
    p = {m["name"]: m for m in daemon.placement(None, "bob", remote=True)["machines"]}
    assert p["box"]["physical"] and not p["box"]["can_start"]
    assert p["box"]["reason"] == "a physical machine, this node's own users only (not shared with remote users)"
    assert daemon.machine_detail("box")["built"] is True


def test_shared_with_some_of_the_nodes_users(daemon, cfg):
    """wjtest physical share: the users named lease it from their computers; nobody else."""
    add()
    machines.set_value("box", "share", ["bob"])
    g = daemon._guest("box")
    assert g.shared_with == ["bob"]

    async def go():
        lease = server.physical_lease(daemon, server.Caller("bob", admin=False, remote=True), g, {})
        assert lease["state"] == "active" and lease["user"] == "bob"
        with pytest.raises(server.Refused, match="shares it with"):
            server.physical_lease(daemon, server.Caller("carol", admin=True, remote=True), g, {})
        p = {m["name"]: m for m in daemon.placement(None, "bob", remote=True)["machines"]}
        assert "own users only" not in (p["box"]["reason"] or "")
        for _ in range(200):                 # its start job (the fake command) ends before the loop does
            if all(j["state"] not in ("queued", "running") for j in daemon.store.jobs(20)):
                break
            await asyncio.sleep(0.05)
    asyncio.run(go())


def test_a_shared_machines_ssh_goes_through_the_relay_as_its_account(cfg, monkeypatch, tmp_path):
    """From the user's computer: its account and the key its node hands the holder, through the
    relay, which is all that key reaches it by (from= this node)."""
    from wjtest.sharing import nodes, remotevm
    g = guests.Guest("box", {**guests.DEFAULTS, "GUEST_KIND": "ssh", "GUEST_ADDRESS": "h", "GUEST_USER": "alice"}, cfg)
    rg = remotevm.RemoteGuest(g.name, g.conf, cfg)
    rg.node, rg.detail, rg.info = "lab1", {}, {}
    asked = []

    class C:
        def request(self, method, path, body=None, timeout=60):
            asked.append((method, path, body))
            return "-----BEGIN OPENSSH PRIVATE KEY-----\nx\n-----END OPENSSH PRIVATE KEY-----"
    monkeypatch.setattr(nodes, "need", lambda name, layout: nodes.Node(name, "h:7311", "fp"))
    (cfg.root / "nodes" / "lab1").mkdir(parents=True)
    vm = remotevm.RemoteVM(rg, cfg, client=C())
    o = vm.ssh_opts()
    key = Path(o[o.index("-i") + 1])
    assert key.read_text().startswith("-----BEGIN") and oct(key.stat().st_mode & 0o777) == "0o600"
    assert "User=alice" in o and any(x.startswith("ProxyCommand=") and "relay lab1/box" in x for x in o)
    assert asked == [("GET", "/nodes/lab1/instances/box/default/share-key", None)]
    vm.track("sampleapp-src")
    assert asked[-1] == ("POST", "/nodes/lab1/instances/box/default/track", {"paths": ["sampleapp-src"]})


def test_sharing_puts_its_own_key_in_the_account_and_takes_it_out(cfg, tmp_path, monkeypatch):
    """physical share authorizes a key of the machine's own (from= this node, restrict, pty),
    replacing its line rather than adding another; --off removes it and the key."""
    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / ".ssh").mkdir()
    (tmp_path / ".ssh" / "authorized_keys").write_text("ssh-ed25519 AAAAmine me@laptop\n")
    add(name="here", address="127.0.0.1", user=getpass.getuser(), transport="local")
    vm = physical.PhysicalVM(guests.load("here", cfg), cfg)
    physical.authorize_share(vm)
    physical.authorize_share(vm)
    lines = (tmp_path / ".ssh" / "authorized_keys").read_text().splitlines()
    assert lines[0] == "ssh-ed25519 AAAAmine me@laptop" and len(lines) == 2
    assert lines[1].startswith('from="127.0.0.1,::1",restrict,pty ssh-ed25519 ') and lines[1].endswith(" wjtest-share-here")
    assert physical.share_key(cfg, "here").exists()
    physical.unauthorize_share(vm)
    assert (tmp_path / ".ssh" / "authorized_keys").read_text().splitlines() == ["ssh-ed25519 AAAAmine me@laptop"]
    assert not (cfg.root / "physical" / "share_here").exists()


# ---- enabling a computer ------------------------------------------------------------------------

def run_enable(home: Path, action: str, key: str, frm: str = "") -> subprocess.CompletedProcess:
    text = (RECIPES / "physical" / "enable.sh").read_text().replace("@KEY@", key).replace("@FROM@", frm)
    return subprocess.run(["sh", "-s", action], input=text, text=True, capture_output=True,
                          env={**os.environ, "HOME": str(home)})


def test_enable_adds_the_key_once_and_disable_takes_it_out(tmp_path):
    home = tmp_path / "h"
    (home / ".ssh").mkdir(parents=True)
    (home / ".ssh" / "authorized_keys").write_text("ssh-ed25519 AAAAmine me@laptop\n")
    key = "ssh-ed25519 AAAAwjtest wjtest-guest"
    for _ in range(2):
        r = run_enable(home, "enable", key, "127.0.0.1,::1")
        assert r.returncode == 0, r.stderr
    ak = (home / ".ssh" / "authorized_keys").read_text().splitlines()
    # Only from there, a shell and nothing else (no forwarding of any kind, no ~/.ssh/rc).
    assert ak == ["ssh-ed25519 AAAAmine me@laptop",
                  'from="127.0.0.1,::1",restrict,pty ssh-ed25519 AAAAwjtest wjtest-physical']
    assert oct((home / ".ssh" / "authorized_keys").stat().st_mode & 0o777) == "0o600"
    assert run_enable(home, "disable", key).returncode == 0
    assert (home / ".ssh" / "authorized_keys").read_text().splitlines() == ["ssh-ed25519 AAAAmine me@laptop"]
    assert run_enable(home, "enable", "@KEY@").returncode == 1         # a script printed without its key
    r = run_enable(home, "enable", key)                                 # --from any
    assert "from any address" in r.stderr
    assert (home / ".ssh" / "authorized_keys").read_text().splitlines()[-1] == \
        "restrict,pty ssh-ed25519 AAAAwjtest wjtest-physical"


def test_script_carries_this_wjtests_key_and_addresses(cfg, capsys, monkeypatch):
    monkeypatch.setattr(physicalcmds, "this_computers_addresses", lambda: "192.168.1.5")
    assert physicalcmds.run(["script", "windows"], cfg) == 0
    out = capsys.readouterr().out
    assert physicalcmds.public_key(cfg) in out and "@KEY@" not in out and "$From = '192.168.1.5'" in out
    # This account's own file, its sshd_config block: not the file every administrator shares.
    assert "Match User $account" in out and "'.ssh\\authorized_keys'" in out and "restrict,pty" in out
    assert physicalcmds.run(["script", "linux", "--from", "any"], cfg) == 0
    assert "FROM=''" in capsys.readouterr().out
    assert physicalcmds.default_name().startswith("this-")


# ---- end to end, over a private sshd ------------------------------------------------------------

def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def sshd(tmp_path, cfg):
    exe = shutil.which("sshd") or ("/usr/sbin/sshd" if os.path.exists("/usr/sbin/sshd") else None)
    if not exe or not shutil.which("ssh") or not shutil.which("rsync") or sys.platform != "linux":
        pytest.skip("needs sshd, ssh and rsync")
    d = tmp_path / "sshd"
    d.mkdir()
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(d / "host")], check=True)
    pub = physicalcmds.public_key(cfg)
    (d / "authorized_keys").write_text(f'from="127.0.0.1",restrict,pty {pub} wjtest-physical\n')   # as enable writes it
    os.chmod(d / "authorized_keys", 0o600)
    port = free_port()
    sftp = next((p for p in ("/usr/lib/openssh/sftp-server", "/usr/libexec/openssh/sftp-server",
                             "/usr/libexec/sftp-server") if os.path.exists(p)), "internal-sftp")
    (d / "config").write_text(f"Port {port}\nListenAddress 127.0.0.1\nHostKey {d / 'host'}\nSubsystem sftp {sftp}\n"
                              f"AuthorizedKeysFile {d / 'authorized_keys'}\nPidFile {d / 'pid'}\n"
                              "StrictModes no\nUsePAM no\nPasswordAuthentication no\nKbdInteractiveAuthentication no\n")
    p = subprocess.Popen([exe, "-D", "-e", "-f", str(d / "config")], stderr=subprocess.PIPE)
    for _ in range(50):
        with socket.socket() as s:
            if s.connect_ex(("127.0.0.1", port)) == 0:
                break
        time.sleep(0.1)
    else:
        p.kill()
        pytest.skip(f"sshd did not start: {p.stderr.read().decode()[-300:]}")
    yield port
    p.terminate()
    p.wait(5)


def test_deploy_and_cleanup_over_ssh(sshd, cfg, tmp_path, monkeypatch):
    home = Path.home()
    add(name="here", address="127.0.0.1", user=getpass.getuser(), port=sshd)
    g = guests.load("here", cfg)
    assert physical.detect(g, cfg)[0] == "linux"
    vm = qemu.VM(g, cfg)
    monkeypatch.setattr(vm, "always_clean", ())      # this user's real home: only the test's own files
    vm.up()
    assert vm.ssh_out("echo hi") == "hi" and vm.home() == str(home)
    # The host key is pinned on first contact.
    assert "wjtest-here" in (cfg.root / "physical" / "known_hosts").read_text()
    dest = f".wjtest-physical-test-{os.getpid()}"
    src = tmp_path / "proj"
    src.mkdir()
    (src / "a.txt").write_text("A")
    vm.track(dest)
    try:
        assert vm.rsync("-a", f"{src}/", f"tester@127.0.0.1:{dest}/")
        assert (home / dest / "a.txt").read_text() == "A"
        assert vm.scp(f"tester@127.0.0.1:{dest}/a.txt", str(tmp_path / "back.txt"))
        # restrict,pty: a terminal works (wjtest ssh, runs), port forwarding doesn't.
        r = subprocess.run(["ssh", *vm.ssh_opts(), "-tt", "tester@127.0.0.1", "tty"], capture_output=True, text=True,
                           stdin=subprocess.DEVNULL)
        assert r.returncode == 0 and "/dev/pts" in r.stdout
        r = subprocess.run(["ssh", *vm.ssh_opts(), "-W", f"127.0.0.1:{sshd}", "tester@127.0.0.1"], capture_output=True,
                           text=True, stdin=subprocess.DEVNULL, timeout=20)
        assert r.returncode != 0 and "SSH-2.0" not in r.stdout
        assert vm.down()
        vm.discard()
        assert not (home / dest).exists()
    finally:
        shutil.rmtree(home / dest, ignore_errors=True)


# ---- the Hardware page's data -------------------------------------------------------------------

def test_hardware_page_data(daemon, monkeypatch):
    add(name="this-box", address="127.0.0.1")
    add()
    asked = []

    def probe(vm):
        asked.append(vm.g.name)
        return {"reachable": True, "session": "x11 XFCE", "missing": ["wmctrl"], "checked": time.time()}
    monkeypatch.setattr(physical, "probe", probe)
    run = daemon.runs.create({"id": "r-abc123", "name": "check", "state": "running",
                              "target": {"kind": "physical", "name": "box"}}, "alice")
    daemon.runs.log_path(run["id"]).write_bytes(b"x" * 5000 + b"\nC1 ... ok\nC2 ... ok\n")

    async def go():
        c, h = await client_for(daemon)
        try:
            t = await (await c.get("/api/v1/targets", headers=h)).json()
            this = {x["guest"]: x["physical"]["this"] for x in t["vms"] if x.get("physical")}
            assert this == {"this-box": True, "box": False}
            # The live lines: the last bytes, from a line's start; all of a short log.
            tail = await (await c.get("/api/v1/runs/r-abc123/log?tail=30", headers=h)).text()
            assert tail == "C1 ... ok\nC2 ... ok\n"
            whole = await (await c.get("/api/v1/runs/r-abc123/log?tail=999999", headers=h)).text()
            assert whole.startswith("xxx") and whole.endswith("C2 ... ok\n")
            # Health: asked once, then from the cache for a minute (fresh=1 asks again).
            for q in ("", "", "?fresh=1"):
                r = await (await c.get(f"/api/v1/physical/box/health{q}", headers=h)).json()
                assert r["reachable"] and r["missing"] == ["wmctrl"]
            assert asked == ["box", "box"]
            assert (await c.get("/api/v1/physical/nope/health", headers=h)).status == 404
        finally:
            await c.close()
    asyncio.run(go())


def test_the_tabs_count_what_runs_on_their_pages(daemon, monkeypatch):
    add()
    monkeypatch.setattr("wjtest.util.engine", lambda: "docker")
    real = subprocess.run

    def ps(argv, **kw):
        if argv[:2] == ["docker", "ps"]:
            return subprocess.CompletedProcess(argv, 0, "wjtest-ubuntu-r1\nwjtest-browse-x\npostgres\nwjtest-fedora-r2\n", "")
        if argv[:2] == ["docker", "images"]:
            return subprocess.CompletedProcess(argv, 0, "wjtest-debian-13-xfce:latest\n", "")
        return real(argv, **kw)
    monkeypatch.setattr(subprocess, "run", ps)
    for rid, state, target in (("r-1", "running", {"kind": "physical", "name": "box"}),
                               ("r-2", "running", {"kind": "host", "name": "host"}),
                               ("r-3", "done", {"kind": "physical", "name": "box"}),
                               ("r-4", "running", {"kind": "container", "name": "ubuntu"})):
        r = daemon.runs.create({"id": rid, "name": "check", "state": "running", "target": target}, "alice")
        if state != "running":
            daemon.runs.update(r["id"], {"state": state, **({"rc": 0} if state == "done" else {})})

    async def go():
        c, h = await client_for(daemon)
        try:
            n = await (await c.get("/api/v1/counts", headers=h)).json()
            # wjtest's containers but not the browser's or the engine's others; tests under way
            # on real computers (this one's too), not finished ones or a container's.
            items = n.pop("items")
            assert n == {"vms": 0, "containers": 2, "hardware": 2, "vms_building": 0, "containers_building": 0}
            assert items["docker"] == 1 and items["physical"] == 1
            assert daemon.counts(remote=True)["hardware"] == 0
            # Image builds under way count on their pages too (apart, so the tab can say so):
            # a machine's update and setup, a container target's build; not finished ones.
            jobs = [{"state": "running", "argv": ["vm", "update", "fedora-kde"]},
                    {"state": "queued", "argv": ["vm", "setup", "ubuntu-gnome"]},
                    {"state": "done", "argv": ["vm", "setup", "debian-xfce"]},
                    {"state": "running", "argv": ["vm", "up", "debian-xfce"]},
                    {"state": "running", "argv": ["container", "build", "xfce"]}]
            monkeypatch.setattr(daemon.store, "active_jobs",
                                lambda: [j for j in jobs if j["state"] in ("queued", "running")])
            n = await (await c.get("/api/v1/counts", headers=h)).json()
            assert (n["vms_building"], n["containers_building"]) == (2, 1)
        finally:
            await c.close()
    asyncio.run(go())


def test_runs_on_a_physical_machine_say_so(cfg, monkeypatch):
    from wjtest.run import targets
    add()
    t = targets.resolve("box", cfg)
    assert t.physical and t.describe()["kind"] == "physical"


# ---- this computer without SSH (transport = "local") -------------------------------------------

@pytest.mark.skipif(not shutil.which("rsync"), reason="needs rsync")
def test_local_transport_runs_here_as_this_account(cfg, tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "me"))
    (tmp_path / "me").mkdir()
    add(name="here", address="127.0.0.1", user=getpass.getuser(), transport="local")
    assert 'transport = "local"' in (machines.user_dir() / "here.toml").read_text()
    vm = qemu.VM(guests.load("here", cfg), cfg)
    assert vm.local and vm.where().startswith("directly")
    assert vm.ssh_out("pwd") == str(tmp_path / "me") and vm.reachable()
    argv = vm.argv("echo hi", "-tt")
    assert "ssh" not in argv[0] and argv[-1] == "cd && export WJTEST_LEASED=here; echo hi"
    # rsync and scp: the guest's side is this home.
    src = tmp_path / "src"
    src.mkdir()
    (src / "a.txt").write_text("A")
    assert vm.rsync("-a", f"{src}/", "tester@127.0.0.1:proj/")
    assert (tmp_path / "me" / "proj" / "a.txt").read_text() == "A"
    assert vm.scp("tester@127.0.0.1:proj/a.txt", str(tmp_path / "back.txt"))
    assert (tmp_path / "back.txt").read_text() == "A"
    assert vm.scp(str(src / "a.txt"), "tester@127.0.0.1:deep/er/b.txt")
    assert (tmp_path / "me" / "deep" / "er" / "b.txt").exists()


def test_local_transport_only_as_its_account_and_only_here(cfg):
    add(name="here", address="127.0.0.1", user="someone-else", transport="local")
    vm = qemu.VM(guests.load("here", cfg), cfg)
    with pytest.raises(ui.Fatal, match="run wjtest as someone-else"):
        vm.argv("true")
    add(name="win", os="windows", transport="local")          # a Windows computer testing itself (W2)
    with pytest.raises(ui.Fatal, match="transport"):
        add(name="odd", transport="telnet")


# ---- a computer used for physical machines only (a Raspberry Pi testing on itself) -------------

def test_features_default_to_everything_but_physical(cfg, monkeypatch):
    monkeypatch.setattr(config, "PHYSICAL_DEFAULT", "off")
    assert config.features() == {"vms", "containers"}                  # physical: turned on on purpose
    config.set_setting("host", "features", ["physical", "nonsense"])
    assert config.features() == {"physical"}                           # named: on


def test_info_says_what_it_is_used_for(daemon):
    config.set_setting("host", "features", ["physical"])

    async def go():
        c, h = await client_for(daemon)
        try:
            info = await (await c.get("/api/v1/info", headers=h)).json()
            assert info["features"] == ["physical"]
        finally:
            await c.close()
    asyncio.run(go())


def test_lingering_only_for_a_physical_only_computer(cfg, monkeypatch):
    from wjtest.host import services
    ran = []

    def run(*args, **kw):
        ran.append(args)
        return subprocess.CompletedProcess(args, 0, "no\n", "")
    monkeypatch.setattr(services, "_run", run)
    services.Systemd.linger()
    assert ran == []
    config.set_setting("host", "features", ["physical"])
    services.Systemd.linger()
    assert ran[-1][:2] == ("loginctl", "enable-linger")


def test_local_copy_does_what_scp_did(tmp_path):
    """The local physical machine's copies, in Python (Windows has no cp): into a folder, as a
    file, -r for folders, globs expanded."""
    from wjtest.providers.physical import local_copy
    src = tmp_path / "src"
    (src / "sub").mkdir(parents=True)
    (src / "a.txt").write_text("a")
    (src / "sub" / "b.txt").write_text("b")
    out = tmp_path / "out"
    out.mkdir()
    assert local_copy([str(src / "a.txt"), str(out)], False) and (out / "a.txt").read_text() == "a"
    assert local_copy([str(src / "a.txt"), str(tmp_path / "new" / "renamed.txt")], False)
    assert (tmp_path / "new" / "renamed.txt").read_text() == "a"
    assert not local_copy([str(src / "sub"), str(out)], False)             # a folder needs -r
    assert local_copy([str(src / "sub"), str(out)], True) and (out / "sub" / "b.txt").read_text() == "b"
    dest = tmp_path / "all"
    dest.mkdir()
    assert local_copy([str(src / "*"), str(dest)], True)
    assert sorted(x.name for x in dest.iterdir()) == ["a.txt", "sub"]
    assert not local_copy([str(src / "nothing*"), str(dest)], True)        # nothing matched


def test_a_machine_wjtest_cannot_reach_says_why(cfg, monkeypatch):
    """The health probe gives SSH's own last error line (not its warnings) for the UI."""
    from types import SimpleNamespace
    add()
    vm = physical.PhysicalVM(guests.load("box", cfg), cfg)
    err = "Warning: Permanently added 'box' to the list of known hosts.\nuser@box: Permission denied (publickey).\n"
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: SimpleNamespace(returncode=255, stdout="", stderr=err))
    out = physical.probe(vm)
    assert not out["reachable"] and out["why"].endswith("Permission denied (publickey).")
