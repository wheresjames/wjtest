"""Ports of VMs and containers opened on this computer (daemon/ports.py): their lists, the
listening programs read, and the ports carried over a real SSH server and into real containers."""

import asyncio
import getpass
import json
import secrets
import shutil
import socket
import subprocess
import sys
import types

import pytest

from wjtest import config
from wjtest.cli import workbench
from wjtest.daemon import ports, server
from wjtest.providers import qemu

from test_daemon import client_for, fake_running

M = "debian-xfce"
AT = f"/api/v1/instances/{M}/a/ports"
SSHD = shutil.which("sshd") or shutil.which("sshd", path="/usr/sbin:/usr/local/sbin")


@pytest.fixture
def daemon(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    return server.Daemon(config.Layout(tmp_path / "home"), capacity_mb=20000, ui_port=0)


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_listening_programs_are_read_from_each_systems_own_list():
    def seen(text):
        return [(x["port"], x["program"], x["system"]) for x in ports.parse_listening(text)]
    assert seen('LISTEN 0 4096   127.0.0.1:9876  0.0.0.0:* users:(("rerun",pid=9,fd=3))\n'
                'LISTEN 0 128      0.0.0.0:22    0.0.0.0:* users:(("sshd",pid=1,fd=3))\n'
                'LISTEN 0 128         [::]:22       [::]:* users:(("sshd",pid=1,fd=4))\n'
                'LISTEN 0 5          [::1]:3000     [::]:*\n'
                'LISTEN 0 5  127.0.0.53%lo:53    0.0.0.0:* users:(("systemd-resolve",pid=2,fd=3))\n'
                'LISTEN 0 5      10.0.2.15:7000  0.0.0.0:* users:(("lan",pid=2,fd=3))\n') == [
        (22, "sshd", True), (53, "systemd-resolve", True), (3000, "", False), (9876, "rerun", False)]
    assert seen("Active Internet connections (only servers)\nProto Recv-Q Send-Q Local Address  Foreign Address State PID/Program name\n"
                "tcp   0  0 0.0.0.0:8000   0.0.0.0:*   LISTEN   12/python3\ntcp   0  0 :::8080   :::*   LISTEN   -\n") == [
        (8000, "python3", False), (8080, "", False)]
    assert seen("p1\nclaunchd\nf3\nn*:22\np50\ncnode\nf9\nn127.0.0.1:5173\nf10\nn[::1]:5173\n") == [
        (22, "launchd", True), (5173, "node", False)]
    assert seen("0.0.0.0 135 svchost\r\n:: 445 System\r\n127.0.0.1 5000 my app\r\n10.0.2.15 139 System\r\n") == [
        (135, "svchost", True), (445, "System", True), (5000, "my app", False)]


def test_an_active_firewall_is_named(tmp_path, monkeypatch):
    monkeypatch.setattr(ports.shutil, "which", lambda *_: None)
    monkeypatch.setattr(ports.hostos, "LINUX", True)
    conf = tmp_path / "ufw.conf"
    assert ports.firewall(conf) == ""
    conf.write_text("# ufw\nENABLED=yes\nLOGLEVEL=low\n")
    assert ports.firewall(conf) == "ufw"
    conf.write_text("ENABLED=no\n")
    assert ports.firewall(conf) == ""


def test_the_list_is_kept_and_refuses_what_cant_be(daemon):
    async def go():
        c, h = await client_for(daemon)

        async def ask(method, path="", body=None):
            r = await c.request(method, AT + path, headers=h, json=body)
            return r.status, await (r.json() if r.status == 200 else r.text())
        try:
            assert (await ask("POST", "", {"port": 80}))[0] == 409            # no such VM
            (daemon.layout.instances / M / "a").mkdir(parents=True)
            (daemon.layout.instances / M / "a" / "instance.json").write_text(json.dumps({"forwards": [[8088, 80]]}))
            st, x = await ask("POST", "", {"port": 80})
            [p] = x["ports"]
            assert st == 200 and p["port"] == 80 and p["host"] >= 8080 and (p["on"], p["state"]) == (True, "stopped")
            assert x["network"] is False and x["fixed"] == [{"port": 80, "host": 8088}]
            for bad in ({"port": 0}, {"port": "x"}, {"port": True}, {"port": 81, "host": 80}, {"port": 81, "host": p["host"]}):
                assert (await ask("POST", "", bad))[0] == 409, bad
            with socket.socket() as s:
                s.bind(("127.0.0.1", 0))
                s.listen()
                st, text = await ask("POST", "", {"port": 81, "host": s.getsockname()[1]})
                assert st == 409 and "in use" in text
            st, x = await ask("PATCH", "/80", {"on": False})
            assert x["ports"][0]["state"] == "off" and (await ask("PATCH", "/80", {"on": 1}))[0] == 409
            assert (await ask("PATCH", "/81", {"on": True}))[0] == 409
            assert (await ask("PUT", "/network", {"on": True}))[1]["network"] is True
            assert ports.read(daemon.layout.instances / M / "a" / "ports.json") == {
                "network": True, "ports": [{"port": 80, "host": p["host"], "on": False}]}
            assert (await ask("DELETE", "/80"))[1]["ports"] == [] and not daemon.ports.open
        finally:
            await c.close()
    asyncio.run(go())


@pytest.mark.skipif(not SSHD or sys.platform == "win32", reason="needs an SSH server")
def test_a_port_opens_moves_to_the_network_and_closes_at_once(daemon, tmp_path, monkeypatch):
    """Over a real SSH server (this user's own, on a free port) as the guest."""
    key, hostkey = tmp_path / "k", tmp_path / "hk"
    for k in (key, hostkey):
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(k)], check=True)
    sshp = free_port()
    (tmp_path / "sshd_config").write_text(
        f"Port {sshp}\nListenAddress 127.0.0.1\nHostKey {hostkey}\nAuthorizedKeysFile {key}.pub\nStrictModes no\n"
        f"UsePAM no\nPidFile none\nPasswordAuthentication no\n")
    sshd = subprocess.Popen([SSHD, "-D", "-e", "-f", str(tmp_path / "sshd_config")], stderr=subprocess.DEVNULL)
    monkeypatch.setattr(qemu.VM, "argv", lambda self, command=None, tty="", extra=(): [
        "ssh", "-F", "none", "-i", str(key), "-p", str(self.g.port()), "-o", "StrictHostKeyChecking=no", "-o", "UserKnownHostsFile=/dev/null",
        "-o", "LogLevel=ERROR", "-o", "BatchMode=yes", *extra, f"{getpass.getuser()}@127.0.0.1"])

    async def go():
        async def hello(reader, writer):
            writer.write(b"hello " + await reader.read(100))
            await writer.drain()
        app = await asyncio.start_server(hello, "127.0.0.1", 0)              # the guest's program: its loopback only
        port = app.sockets[0].getsockname()[1]
        fake_running(daemon.layout, M, "a", sshp)
        c, h = await client_for(daemon)
        t = daemon.ports

        async def ask(method, path="", body=None):
            return await (await c.request(method, AT + path, headers=h, json=body)).json()

        async def said(host):
            r, w = await asyncio.wait_for(asyncio.open_connection("127.0.0.1", host), 5)
            w.write(b"you")
            return await asyncio.wait_for(r.read(100), 5), r, w

        async def opened():
            for _ in range(100):
                [p] = (await ask("GET"))["ports"]
                if p["state"] == "open":
                    return p
                await asyncio.sleep(0.1)
            raise AssertionError(p)
        try:
            host = (await ask("POST", "", {"port": port}))["ports"][0]["host"]
            assert host != port                                              # taken here by the program itself
            await opened()
            text, r, w = await said(host)
            assert text == b"hello you" and not ports.free(host)
            # Off: at once, with what's connected.
            assert (await ask("PATCH", f"/{port}", {"on": False}))["ports"][0]["state"] == "off"
            assert await asyncio.wait_for(r.read(1), 5) == b"" and ports.free(host)
            w.close()
            # Shared: on every address instead of 127.0.0.1.
            await ask("PATCH", f"/{port}", {"on": True})
            assert t.open[f"{M}/a", port].at.startswith("127.0.0.1:")
            await ask("PUT", "/network", {"on": True})
            assert (await opened())["host"] == host and t.open[f"{M}/a", port].at.startswith("0.0.0.0:")
            assert (await said(host))[0] == b"hello you"
            # Its connection lost: made again. The VM stopped: closed; running again: open.
            monkeypatch.setattr(ports, "RETRY_S", 0.2)
            pid = json.loads((t.folder / f"{host}.pid").read_text())["pid"]
            subprocess.run(["kill", str(pid)], check=True)
            for _ in range(100):
                f = t.folder / f"{host}.pid"
                if f.exists() and json.loads(f.read_text() or "{}").get("pid") not in (pid, None):
                    break
                await asyncio.sleep(0.1)
            await opened()
            await t.sync(set())
            assert not t.open and ports.free(host)
            await t.sync({f"{M}/a"})
            await opened()
            # wjtestd's end closes them; a killed one's ssh is ended by the next.
            left = subprocess.Popen(["sleep", "60"])
            (t.folder / "1.pid").write_text(json.dumps({"pid": left.pid, "spec": "60"}))
            (t.folder / "2.pid").write_text(json.dumps({"pid": sshd.pid, "spec": "another process now"}))
            ports.end_left_over(t.folder)
            assert left.wait(5) != 0 and sshd.poll() is None
            await t.close()
            assert ports.free(host)
        finally:
            await t.close()
            await c.close()
            app.close()
    try:
        asyncio.run(go())
    finally:
        sshd.terminate()
        sshd.wait(5)


def test_a_containers_programs_are_read_from_proc():
    head = "  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode\n"

    def sock(addr, inode, st="0A"):
        return f"   0: {addr} 00000000:0000 {st} 00000000:00000000 00:00000000 00000000  0  0 {inode} 1 0 100\n"
    text = (head + sock("0100007F:2694", 11) + sock("00000000:0050", 12) + sock("0B00007F:9C41", 13) + sock("020011AC:1F90", 14)
            + sock("0100007F:2695", 15, "01") + sock("0100007F:170C", 16) + head
            + sock("00000000000000000000000001000000:0BB8", 17) + sock("0" * 32 + ":0050", 18) + "P 11 rerun\nP 11 child\nP 16 x11vnc\nP 17 my app\n")
    assert [(x["port"], x["program"], x["system"]) for x in ports.parse_proc(text)] == [
        (80, "", False), (3000, "my app", False), (5900, "x11vnc", True), (9876, "rerun", False)]


def docker_image(ref):
    return bool(shutil.which("docker")) and subprocess.run(["docker", "image", "inspect", ref], capture_output=True).returncode == 0


# What answers one connection in each image, on its loopback alone, and what carries it there.
SERVE = {"alpine:latest": "while :; do printf hello | nc -l -p 7000 -s 127.0.0.1; done",
         "debian:13": "perl -MIO::Socket::INET -e '$s=IO::Socket::INET->new(LocalAddr=>q(127.0.0.1),LocalPort=>7000,Listen=>5,ReuseAddr=>1);"
                      "while($c=$s->accept){print $c q(hello);close $c}'"}


@pytest.mark.parametrize("image", SERVE)
def test_a_containers_port_opens_with_what_the_container_has(daemon, image):
    if not docker_image(image):
        pytest.skip(f"no {image} here")
    name = f"wjtest-selftest-{secrets.token_hex(4)}"

    def run():
        subprocess.run(["docker", "run", "-d", "--rm", "--name", name, "--network", "none", "--init", image, "sh", "-c", SERVE[image]],
                       check=True, capture_output=True)

    async def go():
        c, h = await client_for(daemon)
        t = daemon.ports

        async def ask(method, path="", body=None):
            r = await c.request(method, f"/api/v1/docker/containers/{name}/ports{path}", headers=h, json=body)
            return await r.json() if r.status == 200 else (r.status, await r.text())

        async def said(host):
            for _ in range(20):                      # busybox's nc serves one at a time, started again after each
                r, w = await asyncio.open_connection("127.0.0.1", host)
                got = await asyncio.wait_for(r.read(100), 10)
                w.close()
                if got:
                    return got
                await asyncio.sleep(0.2)
        try:
            assert [x["port"] for x in await ask("GET", "/listening")] == [7000]
            [p] = (await ask("POST", "", {"port": 7000}))["ports"]
            assert p["state"] == "open" and await said(p["host"]) == b"hello"
            assert (await ask("PATCH", "/7000", {"on": False}))["ports"][0]["state"] == "off" and ports.free(p["host"])
            await ask("PATCH", "/7000", {"on": True})
            # Another container of that name has none of its ports; one that's gone, no list.
            subprocess.run(["docker", "rm", "-f", name], check=True, capture_output=True)
            await t.sync(set())
            assert not t.open and ports.free(p["host"]) and not list(t.lists.glob("*"))
            run()
            assert (await ask("GET"))["ports"] == []
            assert (await c.post("/api/v1/docker/containers/wjtest-none/ports", headers=h, json={"port": 1})).status == 409
        finally:
            await t.close()
            await c.close()
    run()
    try:
        asyncio.run(go())
    finally:
        subprocess.run(["docker", "rm", "-f", name], capture_output=True)


def test_a_vm_on_another_computer_opens_here_while_it_runs_there(daemon, monkeypatch):
    """Its list and its port are this computer's; the other is only asked whether it runs."""
    info = {"running": True, "input": True, "disk": True}
    opened = []

    class Kept:
        state, why = "open", ""

        def __init__(self, at):
            self.at = at
            opened.append(at)

        async def close(self):
            opened.remove(self.at)
    monkeypatch.setattr(daemon.remote, "node", lambda name: types.SimpleNamespace(name=name))
    monkeypatch.setattr(ports.NodeVm, "opener", lambda self, at, port: lambda: Kept(at))

    class Answer:
        status = 200

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            pass

        async def json(self):
            return info

    async def ok(_n):
        return {}
    monkeypatch.setattr(daemon.remote, "info", ok)
    monkeypatch.setattr(daemon.remote, "url", lambda n, tail: tail)
    monkeypatch.setattr(daemon.remote, "session", lambda n: types.SimpleNamespace(get=lambda url, timeout: Answer()))

    async def go():
        c, h = await client_for(daemon)
        t = daemon.ports
        at = "/api/v1/nodes/lab1/instances/deb/a/ports"

        async def ask(method, path="", body=None):
            r = await c.request(method, at + path, headers=h, json=body)
            return r.status, await (r.json() if r.status == 200 else r.text())
        try:
            st, x = await ask("POST", "", {"port": 9876})
            assert st == 200 and x["ports"][0]["state"] == "open" and opened == [f"127.0.0.1:{x['ports'][0]['host']}"]
            [f] = t.lists.glob("*.json")
            # Not reached for a while: left as it is. Stopped there: closed; running again: open.
            daemon.remote.down["lab1"] = "no answer"
            await t.sync(set())
            assert opened and (await ask("GET"))[1]["ports"][0]["state"] == "unreachable"
            del daemon.remote.down["lab1"]
            info["running"] = False
            await t.sync(set())
            assert not opened and (await ask("GET"))[1]["ports"][0]["state"] == "stopped" and f.exists()
            info["running"] = True
            await t.sync(set())
            assert opened
            # Someone else's there; then discarded: its list goes.
            info["input"] = False
            assert (await ask("GET"))[0] == 403
            info.update(running=False, disk=False)
            await t.sync(set())
            assert not opened and not f.exists() and (await ask("POST", "", {"port": 1}))[0] == 409
        finally:
            await t.close()
            await c.close()
    asyncio.run(go())


def test_the_command_asks_for_each_change(monkeypatch, tmp_path, capsys):
    calls = []
    state = {"running": True, "network": True, "address": "192.0.2.5", "fixed": [{"port": 80, "host": 8080}],
             "ports": [{"port": 9876, "host": 9876, "on": True, "state": "open", "why": ""}]}

    def request(method, path, body=None):
        calls.append((method, path.partition("/ports")[2], body))
        return [{"port": 9876, "program": "rerun", "system": False}, {"port": 3000, "program": "node", "system": False},
                {"port": 22, "program": "sshd", "system": True}] if path.endswith("/listening") else state
    c = types.SimpleNamespace(request=request)

    def run(*a):
        return workbench.port(["vm", "port", *a], c, config.Layout(tmp_path))
    assert run(f"{M}/a") == run(f"{M}/a", "add", "80", "8081") == run(f"{M}/a", "off", "80") == 0
    assert run(f"{M}/a", "rm", "80") == run(f"{M}/a", "network", "on") == 0
    assert calls == [("GET", "", None), ("GET", "/listening", None), ("POST", "", {"port": "80", "host": "8081"}),
                     ("PATCH", "/80", {"on": False}), ("DELETE", "/80", None), ("PUT", "/network", {"on": True})]
    out = capsys.readouterr().out
    assert "192.0.2.5:9876" in out and "node listens" in out and "sshd" not in out and "set at its start" in out
    calls.clear()
    assert workbench.port(["container", "port", "my.app", "add", "80"], c, config.Layout(tmp_path)) == 0
    assert calls == [("POST", "", {"port": "80", "host": None})]
    assert run(f"{M}/a", "on") == run(f"{M}/a", "add") == run() == 2


def test_one_place_that_cant_be_looked_at_stops_no_other(daemon, monkeypatch):
    fake_running(daemon.layout, M, "a")
    opened = []

    class Opened:
        state, why = "open", ""

        def __init__(self, at):
            self.at = at
            opened.append(at)

        async def close(self):
            opened.remove(self.at)

    async def go():
        await client_for(daemon)
        p = ports.Vm(daemon, daemon._guest(f"{M}/a"))
        monkeypatch.setattr(ports.Vm, "opener", lambda self, at, port: lambda: Opened(at))
        daemon.ports.failed["gone/x", 1] = "it failed"
        ports.write(p.file, {"network": False, "ports": [{"port": 9876, "host": 19876, "on": True}]})
        running = {"no-such-machine/x", f"{M}/a"}
        await daemon.ports.sync(running)
        assert opened == ["127.0.0.1:19876"] and not daemon.ports.failed

        async def broken(self):
            raise RuntimeError("not now")
        monkeypatch.setattr(ports.Vm, "look", broken)
        await daemon.ports.sync(running)
        assert opened == ["127.0.0.1:19876"]
        await daemon.ports.close()
    asyncio.run(go())
