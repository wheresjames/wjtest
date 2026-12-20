"""The lab of nodes: extra port forwards and the lab network on a
VM's command line, the options that carry them, the node's settings, the lab's state. The
lab itself (VMs, nested KVM) runs by hand: wjtest dev lab up && wjtest dev lab check."""

import asyncio
import json
import socket

import pytest

from wjtest import config
from wjtest.catalog import guests
from wjtest.sharing import lab
from wjtest.cli import nodecmds
from wjtest import ui
from wjtest.daemon import server
from wjtest.providers import qemu

from test_daemon import client_for, daemon, wait_job  # noqa: F401 (fixture)
from test_layers import layered_image, need_qemu_img


def files(tmp_path):
    return qemu.Files(disk=tmp_path / "d", vars=tmp_path / "v", qmp=tmp_path / "q", pid=tmp_path / "p",
                      serial=tmp_path / "s")


def test_forwards_and_lab_network_on_the_command_line(tmp_path):
    g = guests.load("ubuntu-gnome", config.Layout(tmp_path / "h"))
    plain = qemu.build_command(g, "run", files(tmp_path), port=2222, ovmf_code="/x", name="n")
    cmd = qemu.build_command(g, "run", files(tmp_path), port=2222, ovmf_code="/x", name="n",
                             forwards=[(7411, 7411), (17312, 7312)], lab_mac="52:54:00:01:02:03")
    nic = cmd[cmd.index("-nic") + 1]
    assert nic == ("user,model=virtio-net-pci,hostfwd=tcp:127.0.0.1:2222-:22,hostfwd=tcp:127.0.0.1:7411-:7411,"
                   "hostfwd=tcp:127.0.0.1:17312-:7312")
    assert f"socket,id=lab,mcast={qemu.LAB_MCAST},localaddr=127.0.0.1" in cmd
    assert "virtio-net-pci,netdev=lab,mac=52:54:00:01:02:03" in cmd
    # Without them, the command line is as it was (the golden files).
    assert plain[plain.index("-nic") + 1] == "user,model=virtio-net-pci,hostfwd=tcp:127.0.0.1:2222-:22"
    assert "-netdev" not in plain


def test_lab_macs_are_stable_and_distinct():
    a, b = qemu.lab_mac("debian-xfce/lab-node1"), qemu.lab_mac("debian-xfce/lab-dev1")
    assert a == qemu.lab_mac("debian-xfce/lab-node1") and a != b and a.startswith("52:54:00:")


def test_up_options_carry_forwards_and_the_lab_address():
    from wjtest.cli.dispatch import up_options
    rest, opts = up_options(["m/x", "--forwards", "7411:7411,7412:7412", "--lab", "10.77.0.1"])
    assert rest == ["m/x"] and opts == {"forwards": [[7411, 7411], [7412, 7412]], "lab": "10.77.0.1"}
    with pytest.raises(ui.Fatal):
        up_options(["--forwards", "80:22"])          # host ports from 1024


@need_qemu_img
def test_instances_remember_their_forwards_and_lab_address(tmp_path):
    layout = config.Layout(tmp_path / "h")
    layered_image(layout, "ubuntu-gnome", "v1")
    g = guests.load("ubuntu-gnome/lab-node1", layout)
    qemu.VM(g, layout).ensure_instance("setup", life="kept", forwards=[[7411, 7411]], lab="10.77.0.1")
    m = g.instance_meta()
    assert m["forwards"] == [[7411, 7411]] and m["lab"] == "10.77.0.1"


@need_qemu_img
def test_daemon_starts_a_vm_with_forwards_and_a_lab_address(daemon):  # noqa: F811
    layered_image(daemon.layout, "ubuntu-gnome", "v1")
    with socket.socket() as busy:
        busy.bind(("127.0.0.1", 0))
        taken = busy.getsockname()[1]
        with socket.socket() as probe:              # a port the system calls free (not taken + 1: macOS
            probe.bind(("127.0.0.1", 0))            # gives out ports in sequence, to the client next)
            free = probe.getsockname()[1]

        async def go():
            c, h = await client_for(daemon)
            try:
                r = await c.post("/api/v1/instances/ubuntu-gnome", json={
                    "on": "setup", "name": "n1", "forwards": [[taken, 7411]]}, headers=h)
                assert r.status == 409 and "in use" in await r.text()
                r = await c.post("/api/v1/instances/ubuntu-gnome", json={"on": "setup", "name": "n1", "lab": "8.8.8.8"},
                                 headers=h)
                assert r.status == 409
                lease = await (await c.post("/api/v1/instances/ubuntu-gnome", json={
                    "on": "setup", "name": "n1", "life": "kept", "forwards": [[free, 7411]], "lab": "10.77.0.1"},
                    headers=h)).json()
                j = await wait_job(c, h, lease["info"]["start_job"])
                assert j["argv"][-4:] == ["--forwards", f"{free}:7411", "--lab", "10.77.0.1"]
                # Start's "Watch its network from boot": QEMU captures from its first packet.
                lease = await (await c.post("/api/v1/instances/ubuntu-gnome", json={
                    "on": "setup", "name": "n2", "netwatch": True}, headers=h)).json()
                assert lease["info"]["netwatch"] is True
                j = await wait_job(c, h, lease["info"]["start_job"])
                assert j["argv"][-1] == "--netwatch"
            finally:
                await c.close()
        asyncio.run(go())


def test_node_settings_for_a_lab_node():
    text = nodecmds.config_text("0.0.0.0:7411", "lab1", 7412, 'vm_display = "none"\n')
    import tomllib
    cfg = tomllib.loads(text)["node"]
    assert (cfg["listen"], cfg["enrol_port"], cfg["vm_display"], cfg["name"]) == ("0.0.0.0:7411", 7412, "none", "lab1")


def test_headless_display_follows_the_node_setting(tmp_path, monkeypatch):
    monkeypatch.setenv("WJTEST_CONFIG", str(tmp_path))
    assert server.headless_display() == "egl-headless"
    (tmp_path / "config.toml").write_text('[node]\nvm_display = "none"\n')
    assert server.headless_display() == "none"


def test_lab_state_and_report(tmp_path, capsys):
    layout = config.Layout(tmp_path / "h")
    layout.init()
    assert lab.load(layout) is None
    lab.save(layout, lab.Lab(node="debian-xfce/lab-node1", port=7411, guest="debian-xfce"))
    assert lab.load(layout).port == 7411 and json.loads(lab.state_file(layout).read_text())["guest"] == "debian-xfce"
    ok = lab.Checks()
    ok("one", True)
    ok("two", False, "why")
    assert lab.report(ok) == 1 and "1 of 2 checks passed; failed: two" in capsys.readouterr().err


def test_node_install_opens_firewalld_or_ufw(monkeypatch, capsys):
    calls = []

    def run(args, **kw):
        calls.append(args)
        out = "Status: active\n" if args[:2] == ["ufw", "status"] else ""
        rc = 0 if args[:4] == ["systemctl", "is-active", "--quiet", "firewalld"] and fw == "firewalld" else 1
        return __import__("subprocess").CompletedProcess(args, rc if args[0] == "systemctl" else 0, out, "")
    monkeypatch.setattr(nodecmds.subprocess, "run", run)
    fw = "firewalld"
    monkeypatch.setattr(nodecmds.shutil, "which", lambda x: f"/usr/bin/{x}" if x == "firewall-cmd" else None)
    nodecmds.open_firewall([7411, 7412])
    assert ["firewall-cmd", "--quiet", "--permanent", "--add-port=7411/tcp"] in calls
    assert ["firewall-cmd", "--quiet", "--reload"] in calls
    calls.clear()
    fw = "ufw"
    monkeypatch.setattr(nodecmds.shutil, "which", lambda x: f"/usr/sbin/{x}" if x == "ufw" else None)
    nodecmds.open_firewall([7411, 7412])
    assert ["ufw", "allow", "7412/tcp"] in calls
    calls.clear()
    monkeypatch.setattr(nodecmds.shutil, "which", lambda x: None)
    nodecmds.open_firewall([7411])
    assert calls == [] and "allow 7411/tcp" in capsys.readouterr().err



def test_node_install_in_wsl_gives_the_hyper_v_firewall_rule(monkeypatch, capsys):
    nodecmds.wsl_firewall_hint([7311, 7312])          # without interop (else wslwin.setup does it)
    out = capsys.readouterr().out
    assert "New-NetFirewallHyperVRule" in out and "-LocalPorts 7311,7312" in out
    monkeypatch.setattr(nodecmds.shutil, "which", lambda x: None)
    nodecmds.open_firewall([7311])
    assert "New-NetFirewallHyperVRule" not in capsys.readouterr().out


def test_firmware_fits_the_images_variables(tmp_path, monkeypatch):
    from wjtest import util
    g = guests.load("ubuntu-gnome", config.Layout(tmp_path / "h"))
    have = {"/usr/share/edk2/ovmf/OVMF_CODE.fd", "/usr/share/edk2/ovmf/OVMF_CODE_4M.qcow2"}     # Fedora's
    monkeypatch.setattr(util, "first_file", lambda c: next((f for f in c if f in have), None))
    four, two = tmp_path / "v4", tmp_path / "v2"
    four.write_bytes(b"\0" * 540672)
    two.write_bytes(b"\0" * 131072)
    assert qemu.ovmf_code_for(g, four) == "/usr/share/edk2/ovmf/OVMF_CODE_4M.qcow2"
    assert qemu.ovmf_code_for(g, two) == "/usr/share/edk2/ovmf/OVMF_CODE.fd"
    cmd = qemu.build_command(g, "run", files(tmp_path), port=2222, ovmf_code="/x/OVMF_CODE_4M.qcow2", name="n")
    assert "if=pflash,format=qcow2,readonly=on,file=/x/OVMF_CODE_4M.qcow2" in cmd
    have = set()
    with pytest.raises(ui.Fatal, match="528 KiB"):
        qemu.ovmf_code_for(g, four)


def test_node_install_says_when_node_update_wont_work():
    note = nodecmds.update_note("/opt/wjtest/lib/python3.13/site-packages/wjtest", "/opt/wjtest")
    assert "chown -R wjtest:wjtest /opt/wjtest " in note and "node update" in note
    # Not inside this Python's prefix (a system package): the folder that holds it.
    note = nodecmds.update_note("/usr/lib/python3/dist-packages/wjtest", "/opt/wjtest")
    assert "chown -R wjtest:wjtest /usr/lib/python3/dist-packages " in note


def test_node_list_marks_a_wsl_nodes_memory(monkeypatch, capsys):
    """A node inside WSL2 has WSL's VM's memory (.wslconfig): `node list` says so."""
    rows = [{"name": "winwsl", "address": "127.0.0.1:7311", "user": "devbox", "ok": True, "version": "1.0.0",
             "used_mb": 0, "capacity_mb": 7461, "leases": 0, "wsl": 2},
            {"name": "pi", "address": "192.168.1.61:7311", "user": "alice", "ok": True, "version": "1.0.0",
             "used_mb": 0, "capacity_mb": 2841, "leases": 0, "wsl": 0}]
    monkeypatch.setattr(nodecmds, "call", lambda c, method, path, **kw: rows)
    monkeypatch.setattr(nodecmds, "Client", lambda layout: type("C", (), {"ensure": lambda self: self})())
    nodecmds.node(["list"], config.Layout(__import__("pathlib").Path("/tmp/x")))
    out = capsys.readouterr().out.splitlines()
    assert "0/7461 MB WSL" in out[1] and "WSL" not in out[2]


# ---- Windows: the user's services and a node of its own -------------------------

def test_windows_service_launcher_and_where_it_goes(monkeypatch, tmp_path):
    from pathlib import Path
    from wjtest.host import services
    text = services.windows_launcher([r"C:\Program Files\Py\python.exe", "-m", "wjtest", "daemon", "run"],
                                     {"WJTEST_HOME": r"C:\wj\home"}, Path(r"C:\wj\home\state\wjtestd.log"))
    assert 'sh.Environment("Process")("WJTEST_HOME") = "C:\\wj\\home"' in text
    assert ('sh.Run "cmd /c """"C:\\Program Files\\Py\\python.exe"" -m wjtest daemon run >> '
            '""C:\\wj\\home\\state\\wjtestd.log"" 2>&1""", 0, False') in text
    monkeypatch.setenv("WJTEST_SERVICE_MANAGER", "windows")
    monkeypatch.setenv("APPDATA", str(tmp_path))
    m = services.manager()
    assert m.name == "windows" and m.path("daemon").name == "wjtest-daemon.vbs"
    assert m.path("tray").parent.name == "Startup"


def test_windows_service_files_keep_an_accented_name(tmp_path, monkeypatch):
    # C:\Users\Zoë: cmd.exe read wjtestd-start.cmd in code page 437, and wjtestd didn't start.
    from wjtest.host import services
    monkeypatch.setenv("APPDATA", str(tmp_path))
    log = tmp_path / "Zoë" / "state" / "wjtestd.log"
    log.parent.mkdir(parents=True)
    f = services.Windows().write("daemon", [r"C:\Users\Zoë\python.exe", "-m", "wjtest", "daemon", "run"],
                                 {"WJTEST_HOME": "C:\\Users\\Zoë"}, log=log)
    cmd = (log.parent / "wjtestd-start.cmd").read_bytes()
    assert cmd.startswith(b"@echo off\r\nchcp 65001 >nul\r\n") and "Zoë".encode() in cmd
    vbs = f.read_bytes()
    assert vbs.startswith(b"\xff\xfe") and "Zoë" in vbs.decode("utf-16")


def test_windows_node_launcher_and_setup():
    from pathlib import PureWindowsPath
    from wjtest.sharing import nodewin
    home = PureWindowsPath(r"C:\ProgramData\wjtest")              # as on Windows, here too
    t = nodewin.launcher_text(r"C:\Python313\python.exe", home)
    assert 'set "WJTEST_HOME=C:\\ProgramData\\wjtest"' in t and 'set "WJTEST_CONFIG=C:\\ProgramData\\wjtest\\config"' in t
    assert '"C:\\Python313\\python.exe" -m wjtest daemon run >>' in t and t.endswith("\r\n")
    s = nodewin.setup_script("wjtest", home, home / "wjtestd.cmd", [7311, 7312])
    assert "$env:WJTEST_NODE_PW" in s and "-LocalPort 7311,7312" in s and "-AtStartup" in s
    assert "-Protocol UDP -LocalPort 7312" in s           # found by scans while visible
    assert "*S-1-5-32-544:(OI)(CI)F" in s and "SpecialAccounts\\UserList" in s


def test_windows_node_install_refuses_settings_that_arent_toml():
    import pytest
    from wjtest.cli import nodecmds
    from wjtest.sharing import nodewin
    from wjtest import ui
    nodewin.check_config(nodecmds.config_text("0.0.0.0:7311", "n", 7312, 'address = "127.0.0.1:7311"\n'))
    with pytest.raises(ui.Fatal, match="valid TOML"):                 # the quotes PowerShell 5 drops
        nodewin.check_config(nodecmds.config_text("0.0.0.0:7311", "n", 7312, "address = 127.0.0.1:7311\n"))


def test_wslconfig_is_merged_keeping_what_was_there():
    from wjtest.sharing import wslwin
    old = "[wsl2]\r\nmemory=24GB\r\nnetworkingMode=nat   # was\r\n\r\n[experimental]\r\nautoMemoryReclaim=gradual\r\n"
    new, changed = wslwin.merge_wslconfig(old)
    lines = new.split("\r\n")
    assert "memory=24GB" in lines and "autoMemoryReclaim=gradual" in lines
    assert "networkingMode=mirrored" in lines and "nestedVirtualization=true" in lines
    assert "[general]" in lines and "instanceIdleTimeout=-1" in lines
    assert sorted(changed) == ["general.instanceIdleTimeout = -1", "wsl2.nestedVirtualization = true",
                               "wsl2.networkingMode = mirrored", "wsl2.vmIdleTimeout = -1"]
    assert wslwin.merge_wslconfig(new) == (new, [])                       # again: nothing to change
    fresh, changed = wslwin.merge_wslconfig("")
    assert fresh.startswith("[wsl2]\r\nnetworkingMode=mirrored") and len(changed) == 4


def test_wsl_nodes_elevated_part():
    from wjtest.sharing import wslwin
    s = wslwin.elevated_script("Debian", [7311, 7312])
    assert "New-NetFirewallHyperVRule -Name 'wjtest'" in s and "-LocalPorts 7311,7312" in s
    assert "-Argument '-d Debian --exec /bin/true'" in s and "-LogonType S4U" in s and "-UserId (whoami)" in s
