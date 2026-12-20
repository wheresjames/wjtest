"""A node and dev boxes in one process, over real mutual TLS on 127.0.0.1: pairing by code and by request, forwarding, leases and
heartbeats, holds and the SSH relay across daemons, who may do what, view-only VNC, and unpairing."""

import asyncio
import json
import ssl
import struct

import aiohttp
import pytest
from aiohttp.test_utils import TestClient, TestServer

from wjtest import config
from wjtest.sharing import identity
from wjtest import util
from wjtest.daemon.common import Refused
from wjtest.daemon import server
from wjtest.daemon.server import start_network

from test_daemon import fake_command, fake_image, fake_running, wait_job

API = "/api/v1"


def daemon(tmp_path, name):
    return server.Daemon(config.Layout(tmp_path / name), capacity_mb=20000, command=fake_command, ui_port=0)


async def local(d):
    """The daemon's local API (the UI listener, so: its own user, an admin), as a test client."""
    srv = TestServer(server.make_app(d), host="127.0.0.1")
    await srv.start_server()
    d.ui_port = srv.port
    c = TestClient(srv)
    await c.start_server()
    c.session.headers["Authorization"] = f"Bearer {d.token}"
    return c, srv


class Net:
    """node + alice's computer (paired by a code) + bob's (paired by a request)."""

    async def start(self, tmp_path):
        self.node = daemon(tmp_path, "node")
        self.node.listen = "127.0.0.1:0"
        self.node.enrol_port = 0
        fake_image(self.node.layout, "ubuntu-gnome")
        self.n, nsrv = await local(self.node)
        await start_network(self.node, nsrv.runner)
        self.alice_d = daemon(tmp_path, "alice")
        self.alice_d.node_name = "alice"
        self.alice, _ = await local(self.alice_d)
        self.bob_d = daemon(tmp_path, "bob")
        self.bob_d.node_name = "bob"
        self.bob, _ = await local(self.bob_d)
        return self

    async def enrol_alice(self, admin=False):
        """alice pairs by a code made on the node (with control: admin)."""
        r = await self.n.post(f"{API}/paired/code", json={"control": admin})
        assert r.status == 200, await r.text()
        code = (await r.json())["code"]
        assert self.node.enrol_runner is not None
        r = await self.alice.post(f"{API}/nodes", json={"name": "lab1", "code": code})
        assert r.status == 200, await r.text()
        return await r.json()

    async def enrol_bob(self, control=False):
        """bob asks to pair (the node made visible); the node allows it."""
        await self.node.set_visible(600)
        r = await self.bob.post(f"{API}/nodes/requests", json={"address": self.node.advertised(), "name": "lab1",
                                                               "enrol_port": self.node.enrol_bound})
        assert r.status == 200, await r.text()
        mine = await r.json()
        theirs = (await (await self.n.get(f"{API}/paired")).json())["requests"]
        assert [x["code"] for x in theirs] == [mine["code"]] and theirs[0]["name"] == "bob"
        r = await self.n.post(f"{API}/paired/requests/{theirs[0]['id']}/allow", json={"control": control})
        assert r.status == 200, await r.text()
        added = await self.bob_d.remote.poll_requests()
        assert [x["name"] for x in added] == ["lab1"]
        return added[0]

    async def lease(self, who, inst_running=True):
        r = await who.post(f"{API}/nodes/lab1/leases", json={"target": "qemu:ubuntu-gnome", "display": "gtk",
                                                             "env": {"DISPLAY": ":9"}})
        assert r.status == 200, await r.text()
        lease = await r.json()
        if inst_running:
            fake_running(self.node.layout, "ubuntu-gnome", lease["instance"])
        # Its start job, so the instance is free for holds.
        await wait_job(self.n, {}, self.node.leases.all[lease["id"]].info["start_job"])
        return lease

    async def close(self):
        for d in (self.node, self.alice_d, self.bob_d):
            await d.remote.close()
            await d.close_enrolment()
        for c in (self.n, self.alice, self.bob):
            await c.close()


def run(tmp_path, body):
    async def go():
        net = await Net().start(tmp_path)
        try:
            await body(net)
        finally:
            await net.close()
    asyncio.run(go())


def test_a_code_pairs_and_forwards(tmp_path):
    async def body(net):
        added = await net.enrol_alice()
        assert added["user"] == "alice" and added["info"]["you"] == "alice" and not added["info"]["admin"]
        assert added["info"]["test"] and not added["info"]["control"]
        assert added["fingerprint"] == net.node.identity.fingerprint
        # The secret is spent; the pairing port stays open while remote access is on.
        assert not net.node.paired.pending_codes() and net.node.enrol_runner is not None
        r = await net.alice.get(f"{API}/nodes/lab1/info")
        info = await r.json()
        assert info["you"] == "alice" and "home" not in info and info["api"] == 1
        assert info["wsl"] == 0                                 # not inside WSL: its own memory
        r = await net.alice.get(f"{API}/nodes?status=1")
        row = (await r.json())[0]
        assert row["ok"] and row["name"] == "lab1" and row["wsl"] == 0 and row["test"] and not row["control"]
        # alice has no control there: images, pairings and generic jobs are refused.
        assert (await net.alice.post(f"{API}/nodes/lab1/images/ubuntu-gnome/create")).status == 403
        assert (await net.alice.get(f"{API}/nodes/lab1/paired")).status == 403
        r = await net.alice.post(f"{API}/nodes/lab1/jobs", json={"argv": ["vm", "list"]})
        assert r.status == 403
        # Nothing chains: the node's links to its nodes are not offered on the network (its list
        # is, read-only, to its admins: alice isn't one).
        assert (await net.alice.get(f"{API}/nodes/lab1/nodes/x/info")).status == 404
        assert (await net.alice.get(f"{API}/nodes/lab1/nodes")).status == 403
    run(tmp_path, body)


def test_lease_hold_relay_across_nodes(tmp_path):
    async def body(net):
        await net.enrol_alice()
        lease = await net.lease(net.alice)
        x = net.node.leases.all[lease["id"]]
        # The node's lease is alice's, headless, renewed by alice's daemon, and has none of
        # alice's environment.
        assert x.user == "alice" and x.info["remote"] and x.info["display"] == "" and x.heartbeat_at
        assert "DISPLAY" not in net.node.store.get("session_env", {})
        assert net.alice_d.remote.leases == {"lab1": [lease["id"]]}
        j = await wait_job(net.n, {}, x.info["start_job"])
        assert j["state"] == "done" and j["user"] == "alice"
        before = x.heartbeat_at
        await asyncio.sleep(0.01)
        await net.alice_d.remote.beat()
        assert x.heartbeat_at > before

        # A hold through both daemons.
        ref = f"ubuntu-gnome/{lease['instance']}"
        async with net.alice.ws_connect(f"{API}/nodes/lab1/instances/{ref}/hold?label=myapp%20check") as ws:
            msg = await ws.receive_json(timeout=5)
            assert msg.get("held")
            h = next(iter(net.node.holds.values()))
            assert (h.user, h.label) == ("alice", "myapp check")
        for _ in range(50):
            if not net.node.holds:
                break
            await asyncio.sleep(0.1)
        assert not net.node.holds          # the hold ends with its connection

        # The SSH relay through both daemons, to a fake guest SSH (an echo server).
        async def echo(reader, writer):
            while data := await reader.read(1024):
                writer.write(data.upper())
                await writer.drain()
            writer.close()
        srv = await asyncio.start_server(echo, "127.0.0.1", 0)
        port = srv.sockets[0].getsockname()[1]
        (net.node.layout.instances / "ubuntu-gnome" / lease["instance"] / "port").write_text(f"{port}\n")
        async with net.alice.ws_connect(f"{API}/nodes/lab1/instances/{ref}/ssh") as ws:
            await ws.send_bytes(b"ssh-2.0 hello")
            msg = await ws.receive(timeout=5)
            assert msg.data == b"SSH-2.0 HELLO"
        srv.close()

        # Release through the dev box: the heartbeat list forgets it.
        r = await net.alice.delete(f"{API}/nodes/lab1/leases/{lease['id']}")
        assert r.status == 200, await r.text()
        assert net.alice_d.remote.leases.get("lab1", []) == []
    run(tmp_path, body)


def test_only_the_holder(tmp_path):
    async def body(net):
        await net.enrol_alice()
        await net.enrol_bob()
        lease = await net.lease(net.alice)
        ref = f"ubuntu-gnome/{lease['instance']}"
        # bob sees it ...
        r = await net.bob.get(f"{API}/nodes/lab1/leases")
        assert [x["user"] for x in await r.json()] == ["alice"]
        # ... but can't hold it, relay to it, stop it, release or renew it.
        for path in (f"instances/{ref}/hold", f"instances/{ref}/ssh"):
            with pytest.raises(aiohttp.WSServerHandshakeError) as e:
                await net.bob.ws_connect(f"{API}/nodes/lab1/{path}")
            assert e.value.status == 403
        assert (await net.bob.post(f"{API}/nodes/lab1/instances/{ref}/stop")).status == 403
        assert (await net.bob.delete(f"{API}/nodes/lab1/leases/{lease['id']}")).status == 403
        assert (await net.bob.post(f"{API}/nodes/lab1/leases/{lease['id']}/heartbeat")).status == 403
        # The default VM is an ordinary one: whoever makes it (by the bare name) owns it.
        r = await net.bob.post(f"{API}/nodes/lab1/instances/ubuntu-gnome/default/start")
        assert r.status == 200, await r.text()
        assert (await r.json())["argv"][-2:] == ["--owner", "bob"]
        (net.node.layout.instances / "ubuntu-gnome" / "default").mkdir(parents=True, exist_ok=True)
        (net.node.layout.instances / "ubuntu-gnome" / "default" / "instance.json").write_text(
            json.dumps({"life": "kept", "owner": "bob"}))
        await asyncio.sleep(0.3)
        assert (await net.alice.post(f"{API}/nodes/lab1/instances/ubuntu-gnome/default/stop")).status == 403
        # Containers stay on dev boxes.
        with pytest.raises(aiohttp.WSServerHandshakeError) as e:
            await net.bob.ws_connect(f"{API}/nodes/lab1/containers/debian-13-xfce/hold")
        assert e.value.status == 403
        # A computer with control may release it.
        await net.n.patch(f"{API}/paired/bob", json={"control": True})
        r = await net.bob.delete(f"{API}/nodes/lab1/leases/{lease['id']}")
        assert r.status == 200, await r.text()
    run(tmp_path, body)


def test_vnc_input_only_from_the_holder(tmp_path):
    async def body(net):
        await net.enrol_alice()
        await net.enrol_bob()
        lease = await net.lease(net.alice)
        inst = net.node.layout.instances / "ubuntu-gnome" / lease["instance"]
        got = []

        async def vnc(reader, writer):
            writer.write(b"RFB 003.008\n")
            await writer.drain()
            while data := await reader.read(4096):
                got.append(data)
            writer.close()
        srv = await asyncio.start_unix_server(vnc, util.short_sock(inst / "vnc.sock"))   # as QEMU makes it
        hello = b"RFB 003.008\n\x01\x01"
        key = b"\x04\x01\x00\x00" + struct.pack(">I", 0x61)
        fb = b"\x03\x00" + struct.pack(">HHHH", 0, 0, 10, 10)
        ref = f"ubuntu-gnome/{lease['instance']}"
        for who, expect in ((net.bob, hello + fb), (net.alice, hello + key + fb)):
            got.clear()
            async with who.ws_connect(f"{API}/nodes/lab1/instances/{ref}/vnc", protocols=("binary",)) as ws:
                assert (await ws.receive(timeout=5)).data == b"RFB 003.008\n"
                await ws.send_bytes(hello + key + fb)
                await asyncio.sleep(0.3)
            await asyncio.sleep(0.2)
            assert b"".join(got) == expect
        # alice pairs with bob: now bob's keys arrive too.
        r = await net.alice.post(f"{API}/nodes/lab1/leases/{lease['id']}/pair", json={"user": "bob"})
        assert r.status == 200
        got.clear()
        async with net.bob.ws_connect(f"{API}/nodes/lab1/instances/{ref}/vnc", protocols=("binary",)) as ws:
            await ws.receive(timeout=5)
            await ws.send_bytes(hello + key)
            await asyncio.sleep(0.3)
        await asyncio.sleep(0.2)
        assert b"".join(got) == hello + key
        srv.close()
    run(tmp_path, body)


def test_revocation_cuts_off_at_once(tmp_path):
    async def body(net):
        await net.enrol_alice()
        lease = await net.lease(net.alice)
        ref = f"ubuntu-gnome/{lease['instance']}"
        ws = await net.alice.ws_connect(f"{API}/nodes/lab1/instances/{ref}/hold?label=x")
        assert (await ws.receive_json(timeout=5)).get("held")
        r = await net.n.delete(f"{API}/paired/alice")
        assert r.status == 200
        msg = await ws.receive(timeout=5)
        assert msg.type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.ERROR)
        await ws.close()
        await asyncio.sleep(0.2)
        assert not net.node.holds
        # New connections fail at the handshake: the dev box says why.
        await net.alice_d.remote.drop("lab1")
        r = await net.alice.get(f"{API}/nodes/lab1/info")
        assert r.status == 502 and "not be paired" in await r.text()
    run(tmp_path, body)


def test_paused_and_control(tmp_path):
    """Both switches off pauses a computer: it's told so, and does nothing else; control on
    turns test on, and lets it manage the node; it can't take its own control away unasked."""
    async def body(net):
        await net.enrol_bob()
        r = await net.n.patch(f"{API}/paired/bob", json={"test": False})
        assert (await r.json())["control"] is False
        info = await (await net.bob.get(f"{API}/nodes/lab1/info")).json()
        assert not info["test"] and not info["control"]
        r = await net.bob.get(f"{API}/nodes/lab1/machines")
        assert r.status == 403 and "paused" in await r.text()
        r = await net.n.patch(f"{API}/paired/bob", json={"control": True})
        row = await r.json()
        assert row["test"] and row["control"]
        r = await net.bob.get(f"{API}/nodes/lab1/paired")
        assert r.status == 200 and [x["name"] for x in (await r.json())["computers"]] == ["bob"]
        r = await net.bob.patch(f"{API}/nodes/lab1/paired/bob", json={"control": False})
        assert r.status == 409 and "own control" in await r.text()
        r = await net.bob.patch(f"{API}/nodes/lab1/paired/bob", json={"name": "bobs-mac"})
        assert (await r.json())["name"] == "bobs-mac"
        # Asking again under another name, a node here already: refused; a stranger's request is denied.
        await net.node.set_visible(600)
        r = await net.bob.post(f"{API}/nodes/requests", json={"address": net.node.advertised(), "name": "lab9",
                                                              "enrol_port": net.node.enrol_bound})
        assert r.status == 400 and "a node here already, as lab1" in await r.text()
        r = await net.alice.post(f"{API}/nodes/requests", json={"address": net.node.advertised(),
                                                                "enrol_port": net.node.enrol_bound})
        rid = (await (await net.n.get(f"{API}/paired")).json())["requests"][0]["id"]
        assert (await net.n.delete(f"{API}/paired/requests/{rid}")).status == 200
        await net.alice_d.remote.poll_requests()
        assert [x["state"] for x in net.alice_d.remote.requests()] == ["denied"]
    run(tmp_path, body)


def test_engines_off_or_kept_to_this_computer(tmp_path):
    """[engines]: an engine for this computer's own user only is neither listed nor started for a
    paired computer, whatever its access; one turned off starts for no one. Only the computer
    itself turns them."""
    async def body(net):
        await net.enrol_bob()
        await net.n.patch(f"{API}/paired/bob", json={"control": True})
        assert (await net.n.patch(f"{API}/settings", json={"engines.qemu": "local"})).status == 200
        r = await net.bob.post(f"{API}/nodes/lab1/leases", json={"target": "qemu:ubuntu-gnome"})
        assert r.status >= 400 and "isn't shared with other computers" in await r.text()
        assert (await (await net.bob.get(f"{API}/nodes/lab1/targets")).json())["vms"] == []
        assert (await net.bob.get(f"{API}/nodes/lab1/instances/ubuntu-gnome")).status == 403
        assert (await (await net.bob.get(f"{API}/nodes/lab1/counts")).json())["items"]["qemu"] == 0
        p = net.node.placement(["ubuntu-gnome"], "bob", remote=True)
        assert not p["machines"][0]["can_start"] and "own user" in p["machines"][0]["reason"]
        assert (await net.bob.patch(f"{API}/nodes/lab1/settings", json={"engines.qemu": "on"})).status == 403
        assert (await net.n.post(f"{API}/leases", json={"target": "qemu:ubuntu-gnome"})).status == 200
        eng = {e["id"]: e for e in await (await net.n.get(f"{API}/engines")).json()}
        assert eng["qemu"]["mode"] == "local" and eng["qemu"]["enabled"]
        # Off: not for this computer either.
        assert (await net.n.patch(f"{API}/settings", json={"engines.qemu": "off"})).status == 200
        r = await net.n.post(f"{API}/leases", json={"target": "qemu:ubuntu-gnome"})
        assert r.status >= 400 and "turned off" in await r.text()
        with pytest.raises(Refused, match="turned off"):
            net.node.submit_command(["vm", "create", "ubuntu-gnome"], None, {})
        net.node.submit_command(["vm", "down", "ubuntu-gnome"], None, {})          # stopping stays possible
        assert not {e["id"]: e for e in await (await net.n.get(f"{API}/engines")).json()}["qemu"]["enabled"]
        # Docker kept here: a paired computer sees no images and reaches none of its routes.
        await net.n.patch(f"{API}/settings", json={"engines.docker": "local"})
        x = await (await net.bob.get(f"{API}/nodes/lab1/containers")).json()
        assert x["engine"] is None and not x["targets"]
        assert (await net.bob.post(f"{API}/nodes/lab1/containers/xfce/build")).status == 403
    run(tmp_path, body)


def test_limits_per_computer_and_settings(tmp_path):
    """A paired computer's own VM limit, else the node's default; the node's own user has none.
    Settings change at once, from the node or a computer with control; policies only here."""
    async def body(net):
        await net.enrol_bob()
        net.node.leases.per_user = 1
        # The node's own user: memory only.
        for _ in range(2):
            assert (await net.n.post(f"{API}/leases", json={"target": "qemu:ubuntu-gnome"})).status == 200
        # bob: the default (1), then one of its own (2).
        await net.lease(net.bob, inst_running=False)
        r = await net.bob.post(f"{API}/nodes/lab1/leases", json={"target": "qemu:ubuntu-gnome"})
        assert r.status == 409 and "1 leased VMs" in await r.text()
        r = await net.n.patch(f"{API}/paired/bob", json={"limits": {"vms": 2}})
        assert (await r.json())["limits"] == {"vms": 2}
        assert net.node.limits_of("bob", True)["vms"] == 2 and net.node.limits_of("x", False)["vms"] == 0
        assert (await net.bob.post(f"{API}/nodes/lab1/leases", json={"target": "qemu:ubuntu-gnome"})).status == 200

        # Settings: read by bob, changed only with control; applied at once.
        x = await (await net.bob.get(f"{API}/nodes/lab1/settings")).json()
        assert not x["can_change"] and any(s["key"] == "node.idle_s" for s in x["settings"])
        r = await net.bob.patch(f"{API}/nodes/lab1/settings", json={"node.idle_s": 45})
        assert r.status == 403
        r = await net.n.patch(f"{API}/settings", json={"node.idle_s": 45, "node.per_user": 4, "node.grace_s": 120})
        assert r.status == 200, await r.text()
        assert net.node.leases_idle_s == 45 * 60 and net.node.leases.per_user == 4 and net.node.leases.grace_s == 7200
        assert (await net.n.patch(f"{API}/settings", json={"node.idle_s": 1})).status == 400
        await net.n.patch(f"{API}/paired/bob", json={"control": True})
        assert (await net.bob.patch(f"{API}/nodes/lab1/settings", json={"node.idle_s": 20})).status == 200
        r = await net.bob.patch(f"{API}/nodes/lab1/settings", json={"node.host_terminal": "off"})
        assert r.status == 403 and "on the computer itself" in await r.text()
        assert (await net.n.patch(f"{API}/settings", json={"node.host_terminal": "off"})).status == 200
    run(tmp_path, body)


def test_a_licence_is_accepted_by_this_computers_own_user_only(tmp_path):
    """Settings › Licences: this computer's own user accepts and withdraws one; another
    computer (even with control) and an AI agent are refused, and see why."""
    async def body(net):
        await net.enrol_bob()
        await net.n.patch(f"{API}/paired/bob", json={"control": True})
        x = await (await net.n.get(f"{API}/licenses")).json()
        sdk = next(r for r in x["licenses"] if r["id"] == "android-sdk")
        assert x["can_accept"] and sdk["state"] == "" and sdk["url"].startswith("https://")
        r = await net.n.post(f"{API}/licenses/android-sdk", json={"accept": True})
        assert r.status == 200
        assert next(r for r in (await r.json())["licenses"] if r["id"] == "android-sdk")["state"] == "accepted"
        assert config.settings("licenses")["android-sdk"]["version"] == "1"
        agent = {"X-Wjtest-Agent": "claude-code:11111111"}
        r = await net.n.post(f"{API}/licenses/android-sdk", json={"accept": False}, headers=agent)
        assert r.status == 403 and "AI agent" in await r.text()
        assert not (await (await net.n.get(f"{API}/licenses", headers=agent)).json())["can_accept"]
        r = await net.bob.post(f"{API}/nodes/lab1/licenses/android-sdk", json={"accept": False})
        assert r.status == 403 and "own user" in await r.text()
        assert (await net.n.post(f"{API}/licenses/nope", json={"accept": True})).status == 404
        assert (await net.n.post(f"{API}/licenses/android-sdk", json={"accept": "yes"})).status == 400
        assert (await net.n.post(f"{API}/licenses/android-sdk", json={"accept": False})).status == 200
        assert "android-sdk" not in config.settings("licenses")
    run(tmp_path, body)


def test_unenrolled_device_never_reaches_http(tmp_path):
    async def body(net):
        stranger = daemon(tmp_path, "stranger")
        ctx = stranger.identity.client_context(net.node.identity.pem)
        host, port = "127.0.0.1", net.node.listen_port
        r, w = await asyncio.open_connection(host, port, ssl=ctx, server_hostname="wjtestd")
        w.write(b"GET /api/v1/info HTTP/1.1\r\nHost: x\r\n\r\n")
        await w.drain()
        with pytest.raises((ConnectionResetError, ssl.SSLError, asyncio.IncompleteReadError, OSError)):
            data = await asyncio.wait_for(r.read(100), 5)
            if not data:
                raise ConnectionResetError("closed")
        w.close()
        # A device that presents no certificate at all fails too.
        plain = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        plain.check_hostname = False
        plain.load_verify_locations(cadata=net.node.identity.pem)
        r, w = await asyncio.open_connection(host, port, ssl=plain, server_hostname="wjtestd")
        w.write(b"GET /api/v1/info HTTP/1.1\r\nHost: x\r\n\r\n")
        with pytest.raises((ConnectionResetError, ssl.SSLError, asyncio.IncompleteReadError, OSError)):
            data = await asyncio.wait_for(r.read(100), 5)
            if not data:
                raise ConnectionResetError("closed")
        w.close()
    run(tmp_path, body)


def test_wrong_fingerprint_is_refused(tmp_path):
    async def body(net):
        # A code naming another certificate: pairing never sends the secret on.
        r = await net.n.post(f"{API}/paired/code", json={})
        inv = identity.read_invite((await r.json())["code"])
        forged = identity.make_invite(node="lab1", address=inv["a"], enrol_port=inv["e"],
                                      fingerprint="cd" * 32, secret=inv["s"], user="alice")
        r = await net.alice.post(f"{API}/nodes", json={"name": "lab1", "code": forged})
        assert r.status == 400 and "another certificate" in await r.text()
        assert net.node.paired.computers == {}
        assert len(net.node.paired.pending_codes()) == 1
    run(tmp_path, body)


def test_a_code_for_a_bare_address_keeps_the_main_port(tmp_path):
    """--address 192.0.2.5: the code names the node's listening port with it; a code without a
    port (an older node's) is stored with the default one, never as a bare host (port 443)."""
    async def body(net):
        r = await net.n.post(f"{API}/paired/code", json={"address": "lab1.example"})
        port = net.node.listen_port
        assert identity.read_invite((await r.json())["code"])["a"] == f"lab1.example:{port}"
        r = await net.n.post(f"{API}/paired/code", json={})
        inv = identity.read_invite((await r.json())["code"])
        host, _ = identity.split_address(inv["a"])
        bare = identity.make_invite(node="lab1", address=host, enrol_port=inv["e"], fingerprint=inv["f"],
                                    secret=inv["s"])
        r = await net.alice.post(f"{API}/nodes", json={"name": "lab1", "code": bare})
        assert r.status == 200 and (await r.json())["address"] == f"{host}:7311"
    run(tmp_path, body)


def test_wrong_secret_is_refused(tmp_path):
    async def body(net):
        r = await net.n.post(f"{API}/paired/code", json={})
        inv = identity.read_invite((await r.json())["code"])
        forged = identity.make_invite(node="lab1", address=inv["a"], enrol_port=inv["e"], fingerprint=inv["f"],
                                      secret="guess")
        r = await net.alice.post(f"{API}/nodes", json={"name": "lab1", "code": forged})
        assert r.status == 400 and "invalid or expired" in await r.text()
        assert net.node.paired.computers == {}
    run(tmp_path, body)


def test_save_layer_and_machine_detail(tmp_path):
    async def body(net):
        await net.enrol_alice()
        r = await net.alice.get(f"{API}/nodes/lab1/machines/ubuntu-gnome")
        m = await r.json()
        assert m["built"] and m["base"]["flat"] and m["settings"]["GUEST_FAMILY"] == "apt"
        r = await net.alice.get(f"{API}/nodes/lab1/layers/ubuntu-gnome/myapp-0123456789ab")
        assert r.status == 404
        r = await net.alice.get(f"{API}/nodes/lab1/guest-key")
        assert "PRIVATE KEY" in await r.text()
        lease = await net.lease(net.alice)
        ref = f"ubuntu-gnome/{lease['instance']}"
        # The build lock without a memory lease of its own (the instance has one).
        async with net.alice.ws_connect(f"{API}/nodes/lab1/layers/ubuntu-gnome/myapp-0123456789ab/hold"
                                        "?lease=0&label=prepare") as ws:
            assert (await ws.receive_json(timeout=5)).get("held")
            assert not any(x.target.startswith("build:") for x in net.node.leases.current())
            r = await net.alice.post(f"{API}/nodes/lab1/instances/{ref}/save-layer",
                                     json={"key": "myapp-0123456789ab",
                                           "meta": {"project": "myapp", "evil": "x", "hash": "0123456789ab"}})
            assert r.status == 200, await r.text()
            job = await r.json()
            assert job["argv"][:4] == ["vm", "save-layer", ref, "myapp-0123456789ab"]
            assert json.loads(job["argv"][4]) == {"project": "myapp", "hash": "0123456789ab"}
            j = await wait_job(net.n, {}, job["id"])
            assert j["state"] == "done"
        # The lease ends with its instance, without a stop job.
        x = net.node.leases.all[lease["id"]]
        assert x.state == "released" and "saved as layer" in x.reason
    run(tmp_path, body)


def test_paired_api_and_rotation(tmp_path):
    async def body(net):
        await net.enrol_alice(admin=True)
        r = await net.alice.get(f"{API}/nodes/lab1/paired")
        rows = (await r.json())["computers"]
        assert rows[0]["name"] == "alice" and rows[0]["control"] and rows[0]["how"] == "code"
        # Control over the network may make codes; rotating the identity is the node's own business.
        assert (await net.alice.post(f"{API}/nodes/lab1/paired/code", json={})).status == 200
        assert (await net.alice.post(f"{API}/nodes/lab1/identity/rotate")).status == 403
        old = net.node.identity.fingerprint
        r = await net.n.post(f"{API}/identity/rotate")
        assert (await r.json())["old"] == old != net.node.identity.fingerprint
        # alice pinned the old certificate: the node is now refused, with a clear message.
        await net.alice_d.remote.drop("lab1")
        r = await net.alice.get(f"{API}/nodes/lab1/info")
        assert r.status == 502 and "not the pinned one" in await r.text()
    run(tmp_path, body)


def test_workbench_across_a_node_belongs_to_its_owner(tmp_path):
    """Saved layers on a node: a user's VMs and saved layers carry their name, others see them but
    can't save, keep or delete them."""
    async def body(net):
        await net.enrol_alice()
        await net.enrol_bob()
        lay = net.node.layout.layers / "ubuntu-gnome" / "bob.fix"
        lay.mkdir(parents=True)
        (lay / "disk.qcow2").write_bytes(b"")
        (lay / "layer.json").write_text(json.dumps({"kind": "saved", "key": "bob.fix", "owner": "bob",
                                                    "image": "wjtest-import"}))
        # Everyone sees it; only bob (or an admin) changes or deletes it.
        ls = await (await net.alice.get(f"{API}/nodes/lab1/layers")).json()
        assert [(x["key"], x["owner"]) for x in ls["ubuntu-gnome"]] == [("bob.fix", "bob")]
        assert (await net.alice.delete(f"{API}/nodes/lab1/layers/ubuntu-gnome/bob.fix")).status == 403
        assert (await net.alice.patch(f"{API}/nodes/lab1/layers/ubuntu-gnome/bob.fix", json={"note": "x"})).status == 403
        r = await net.bob.patch(f"{API}/nodes/lab1/layers/ubuntu-gnome/bob.fix", json={"note": "mine"})
        assert r.status == 200 and (await r.json())["note"] == "mine"
        # alice's own VM on a layer: her name in front, headless, hers.
        r = await net.alice.post(f"{API}/nodes/lab1/instances/ubuntu-gnome",
                                 json={"on": "bob.fix", "name": "dbg", "life": "kept", "display": "window"})
        assert r.status == 200, await r.text()
        lease = await r.json()
        assert lease["ref"] == "ubuntu-gnome/alice-dbg" and lease["user"] == "alice" and lease["kept"]
        assert lease["info"]["vm_display"] == "headless" and lease["info"]["owner"] == "alice"
        await wait_job(net.n, {}, net.node.leases.all[lease["id"]].info["start_job"])
        r = await net.bob.post(f"{API}/nodes/lab1/instances/ubuntu-gnome/alice-dbg/keep", json={"kept": False})
        assert r.status == 403
        r = await net.bob.post(f"{API}/nodes/lab1/instances/ubuntu-gnome/alice-dbg/save-layer", json={"name": "x"})
        assert r.status == 403
        r = await net.alice.post(f"{API}/nodes/lab1/instances/ubuntu-gnome/alice-dbg/keep", json={"kept": False})
        assert r.status == 200 and (await r.json())["kept"] is False
        # A saved layer of hers gets her name in front too (the job is the fake one here).
        (net.node.layout.instances / "ubuntu-gnome" / "alice-dbg").mkdir(parents=True, exist_ok=True)
        (net.node.layout.instances / "ubuntu-gnome" / "alice-dbg" / "disk.qcow2").write_bytes(b"")
        r = await net.alice.post(f"{API}/nodes/lab1/instances/ubuntu-gnome/alice-dbg/save-layer", json={"name": "fix"})
        assert r.status == 200 and (await r.json())["layer"] == "alice.fix"
        assert (await net.bob.delete(f"{API}/nodes/lab1/layers/ubuntu-gnome/bob.fix")).status == 200
    run(tmp_path, body)


def test_the_codes_address_is_the_one_kept(tmp_path):
    """Behind a port forward or NAT the node's own idea of its address doesn't reach it: the
    computer keeps the address the code was made for (found by the lab)."""
    async def body(net):
        alias = f"localhost:{net.node.listen_port}"
        r = await net.n.post(f"{API}/paired/code", json={"address": alias})
        assert r.status == 200, await r.text()
        r = await net.alice.post(f"{API}/nodes", json={"name": "lab1", "code": (await r.json())["code"]})
        assert r.status == 200, await r.text()
        assert (await r.json())["address"] == alias != net.node.advertised()
        r = await net.alice.get(f"{API}/nodes?status=1")
        assert (await r.json())[0]["ok"]
    run(tmp_path, body)


def test_exports_are_their_owners(tmp_path):
    """An export of a VM's disk is that VM's files: only its owner (and admins) lists,
    downloads or deletes it."""
    async def body(net):
        await net.enrol_alice()
        await net.enrol_bob()
        out = net.node.layout.state / "exports"
        out.mkdir(parents=True)
        for who in ("alice", "bob"):
            (out / f"m-{who}.qcow2").write_bytes(b"disk")
            (out / f"m-{who}.json").write_text(json.dumps({"owner": who}))
        names = [x["name"] for x in await (await net.alice.get(f"{API}/nodes/lab1/exports")).json()]
        assert names == ["m-alice.qcow2"]
        assert (await net.alice.get(f"{API}/nodes/lab1/exports/m-bob.qcow2")).status == 403
        assert (await net.alice.delete(f"{API}/nodes/lab1/exports/m-bob.qcow2")).status == 403
        r = await net.alice.get(f"{API}/nodes/lab1/exports/m-alice.qcow2")
        assert r.status == 200 and await r.read() == b"disk"
        assert (await net.bob.delete(f"{API}/nodes/lab1/exports/m-bob.qcow2")).status == 200
        assert not (out / "m-bob.json").exists()
        # The node's own user sees them all.
        assert len(await (await net.n.get(f"{API}/exports")).json()) == 1
    run(tmp_path, body)


def test_a_remote_admin_names_no_path_on_the_node(tmp_path):
    """Paths on the node (a file to hash or look inside, a local repository, an ISO there) are
    for its own user: a remote admin gives URLs."""
    async def body(net):
        await net.enrol_alice(admin=True)
        secret = net.node.layout.root / "secret.txt"
        secret.write_text("x")
        for method, path, kw in (
                ("post", "blueprints/source", {"json": {"file": str(secret)}}),
                ("post", "blueprints/inspect", {"json": {"file": str(secret)}}),
                ("get", "git/refs", {"params": {"url": str(net.node.layout.root)}}),
                ("post", "runs/detect", {"json": {"git": str(net.node.layout.root)}}),
                ("post", "machines/from-iso", {"json": {"name": "m", "iso": str(secret)}})):
            r = await getattr(net.alice, method)(f"{API}/nodes/lab1/{path}", **kw)
            assert r.status == 403 and "for its own user" in await r.text(), (path, r.status)
        # Its own user may (the file is looked at with qemu-img).
        if util.qemu_img():
            r = await net.n.post(f"{API}/blueprints/source", json={"file": str(secret)})
            assert r.status == 200, await r.text()
    run(tmp_path, body)


def test_a_controllers_agents_go_by_its_allowances(tmp_path):
    """An AI agent's request through a computer with control of the node: the node goes by what
    that computer allows, and a refusal is asked there, naming the node; through a computer
    without control: the node's own, asked on the node."""
    from wjtest import agents
    agent = {"X-Wjtest-Agent": "claude-code:11111111"}

    async def body(net):
        await net.enrol_alice(admin=True)
        await net.enrol_bob()
        r = await net.alice.delete(f"{API}/nodes/lab1/machines/nosuch", headers=agent)
        assert r.status == 403 and "on lab1:" in await r.text()
        assert [x["why"] for x in agents.requests(net.alice_d.layout)] == ["on lab1: stopping or deleting machine nosuch, which it didn't make"]
        assert agents.requests(net.node.layout) == []                    # nothing asked on the node
        agents.set_allowance(net.alice_d.layout, "others", 600)          # alice allows it, on her computer
        r = await net.alice.delete(f"{API}/nodes/lab1/machines/nosuch", headers=agent)
        assert r.status != 403, await r.text()
        # bob's computer has no control: the node's own allowances, asked on the node
        r = await net.bob.delete(f"{API}/nodes/lab1/machines/nosuch", headers=agent)
        assert r.status == 403
        assert agents.requests(net.bob_d.layout) == []
        assert [x["agent"] for x in agents.requests(net.node.layout)] == ["bob/claude-code:11111111"]
    run(tmp_path, body)


def test_exports_count_as_kept_storage_and_are_pruned(tmp_path, monkeypatch):
    """A disk export is its owner's kept storage; old ones, and what failed ones left, go."""
    import os
    import time as _time
    from wjtest.daemon import server
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    d = server.Daemon(config.Layout(tmp_path / "home"), capacity_mb=20000, ui_port=0)
    out = d.layout.state / "exports"
    out.mkdir(parents=True)
    now = _time.time()
    for name, who, age in (("new", "alice", 60), ("old", "alice", 3 * 86400), ("bobs", "bob", 60)):
        (out / f"{name}.qcow2").write_bytes(b"d" * 8192)
        (out / f"{name}.json").write_text(json.dumps({"owner": who}))
        os.utime(out / f"{name}.qcow2", (now - age, now - age))
    (out / "failed.qcow2.part").write_bytes(b"half")           # its job is gone
    (out / "failed.json").write_text(json.dumps({"owner": "alice"}))
    os.utime(out / "failed.json", (now - 7200, now - 7200))
    (out / "queued.json").write_text(json.dumps({"owner": "alice"}))   # just asked for: stays
    assert d.owned_bytes("alice")[1] >= 2 * 8192 and d.owned_bytes("carol") == (0, 0)
    gone = set(d.prune_exports(now))
    assert gone == {"old.qcow2", "old.json", "failed.qcow2.part", "failed.json"}
    assert sorted(p.name for p in out.iterdir()) == ["bobs.json", "bobs.qcow2", "new.json", "new.qcow2", "queued.json"]


def test_an_export_being_written_is_never_pruned(tmp_path, monkeypatch):
    from wjtest.daemon import server
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    d = server.Daemon(config.Layout(tmp_path / "home"), capacity_mb=20000, ui_port=0)
    out = d.layout.state / "exports"
    out.mkdir(parents=True)
    (out / "w.qcow2.part").write_bytes(b"half")
    monkeypatch.setattr(d, "exporting", lambda user=None: [{"argv": ["disk", "export", "src", str(out / "w.qcow2")]}])
    assert d.prune_exports(__import__("time").time()) == []


def _source_tar(files: dict[str, str]) -> bytes:
    import io
    import tarfile
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as t:
        d = tarfile.TarInfo("src")
        d.type = tarfile.DIRTYPE
        t.addfile(d)
        for name, text in files.items():
            data = text.encode()
            x = tarfile.TarInfo(f"src/{name}")
            x.size = len(data)
            t.addfile(x, io.BytesIO(data))
    return buf.getvalue()


def test_a_run_on_the_nodes_own_computer(tmp_path):
    """--on <node>/host (run/nodehost.py, api/hostwork.py): the source as an upload, unpacked
    in a work folder there; a command registered, then run on a terminal as the node's user,
    its output and exit code back; its files fetched. For computers with control, while
    Physical is shared there; each work folder its owner's."""
    async def body(net):
        await net.enrol_alice(admin=True)
        await net.enrol_bob()

        async def upload(who):
            r = await who.post(f"{API}/nodes/lab1/uploads?name=source.tar", data=_source_tar({"hello.txt": "hello there\n"}))
            assert r.status == 200, await r.text()
            return (await r.json())["id"]
        # Physical: off, then the node's own user's only, then shared.
        await net.n.patch(f"{API}/settings", json={"engines.physical": "off"})
        r = await net.alice.post(f"{API}/nodes/lab1/hostwork", json={"upload": await upload(net.alice)})
        assert r.status >= 400 and "turned off" in await r.text()
        await net.n.patch(f"{API}/settings", json={"engines.physical": "local"})
        r = await net.alice.post(f"{API}/nodes/lab1/hostwork", json={"upload": await upload(net.alice)})
        assert r.status >= 400 and "own user only" in await r.text()
        await net.n.patch(f"{API}/settings", json={"engines.physical": "on"})
        r = await net.bob.post(f"{API}/nodes/lab1/hostwork", json={"upload": await upload(net.bob)})
        assert r.status == 403 and "control" in await r.text()                  # bob has no control
        r = await net.alice.post(f"{API}/nodes/lab1/hostwork", json={"upload": await upload(net.alice), "spec": "host",
                                                                     "name": "hello", "rid": "r-abc123"})
        assert r.status == 200, await r.text()
        made = await r.json()
        # The node's own record of it: a run for alice, on its dashboards (its status's tests).
        rec = net.node.runs.get(made["run"])
        assert rec["state"] == "running" and rec["target"] == {"kind": "host", "name": "host", "for": "alice", "work": made["id"],
                                                               "for_run": "r-abc123"}
        st = await (await net.n.get(f"{API}/status")).json()
        assert [(t["ref"], t["for"], t["run"]) for t in st["tests"]] == [("host", "alice", made["run"])]
        assert st["sections"]["physical"]["run"] == 1
        # Its dashboard seen from alice's computer: that run in the list, and none of the node's own.
        own = net.node.runs.create({"name": "the node's own", "target": {"kind": "host", "name": "host"}}, net.node.user)
        net.node.runs.update(own["id"], {"state": "done", "ended": own["created"]})
        listed = await (await net.alice.get(f"{API}/nodes/lab1/runs?limit=300")).json()
        assert [x["id"] for x in listed] == [made["run"]]
        assert await (await net.bob.get(f"{API}/nodes/lab1/runs")).json() == []
        wid = made["id"]
        assert made["path"].endswith(f"host-work/{wid}/src") and made["os"] in ("linux", "macos", "windows")
        assert not list(net.node.uploads_dir().iterdir())                       # the upload, gone
        # A command: registered (its variables in the body), then run once.
        r = await net.alice.post(f"{API}/nodes/lab1/hostwork/{wid}/command", json={
            "spec": "host", "command": "cat hello.txt; echo x=$X t=$TOKEN; echo made > \"$WJTEST_OUT/a.txt\"; exit 3",
            "vars": {"X": "7", "TOKEN": "s3cret-value"}, "secrets": ["TOKEN"]})
        assert r.status == 200, await r.text()
        token = (await r.json())["token"]
        ws = await net.alice.ws_connect(f"{API}/nodes/lab1/hostwork/{wid}/exec?token={token}")
        out, code = b"", None
        async for msg in ws:
            if msg.type == aiohttp.WSMsgType.BINARY:
                out += msg.data
            elif msg.type == aiohttp.WSMsgType.TEXT:
                code = json.loads(msg.data).get("exit", code)
        assert code == 3 and b"hello there" in out and b"x=7 t=s3cret-value" in out, out    # the run there masks its own
        log = net.node.runs.log_path(made["run"]).read_bytes()
        assert b"x=7 t=***" in log and b"s3cret" not in log and b"$ cat hello.txt" in log, log
        r = await net.alice.get(f"{API}/nodes/lab1/hostwork/{wid}/exec?token={token}")
        assert r.status == 404                                                   # each runs once
        # Its files, and fetching them.
        listed = await (await net.alice.get(f"{API}/nodes/lab1/hostwork/{wid}/files")).json()
        assert [f for f, _ in listed["out"]] == ["a.txt"] and "hello.txt" in [f for f, _ in listed["src"]]
        r = await net.alice.post(f"{API}/nodes/lab1/hostwork/{wid}/fetch", json={"files": ["out/a.txt", "src/../../x", "/etc/passwd"]})
        import io
        import tarfile
        with tarfile.open(fileobj=io.BytesIO(await r.read())) as t:
            assert t.getnames() == ["out/a.txt"]                                 # nothing outside it
        # Licences: what alice's computer accepted, stamped with where it's from; nothing from the
        # node's own user (its own settings apply), nothing once [node] licences_from_others is off.
        brought = {"android-sdk": {"version": "1", "accepted": "2026-12-17", "from": "bob"}}

        async def sent(who):
            r = await who.post(f"{API}/nodes/lab1/hostwork/{wid}/command" if who is not net.n else f"{API}/hostwork/{wid}/command",
                               json={"command": "true", "licenses": brought})
            if r.status != 200:
                return r.status
            f = net.node.layout.root / "host-work" / wid / f"cmd-{(await r.json())['token']}.json"
            return json.loads(f.read_text())["licenses"]
        assert await sent(net.alice) == {"android-sdk": {"version": "1", "accepted": "2026-12-17", "from": "alice"}}
        await net.n.patch(f"{API}/settings", json={"node.licences_from_others": False})
        assert await sent(net.alice) == {}
        await net.n.patch(f"{API}/settings", json={"node.licences_from_others": True})
        # Another computer's: not bob's to use, even with control.
        await net.n.patch(f"{API}/paired/bob", json={"control": True})
        assert (await net.bob.get(f"{API}/nodes/lab1/hostwork/{wid}/files")).status == 403
        assert (await net.bob.post(f"{API}/nodes/lab1/hostwork/{wid}/command", json={"command": "true"})).status == 403
        r = await net.alice.post(f"{API}/nodes/lab1/hostwork/{wid}/command", json={"spec": "x", "command": "true"})
        assert r.status >= 400 and "host or <env>@host" in await r.text()
        # The record: alice's computer reads it (the lab dashboard's link), bob's doesn't.
        assert (await net.alice.get(f"{API}/nodes/lab1/runs/{made['run']}")).status == 200
        assert (await net.bob.get(f"{API}/nodes/lab1/runs/{made['run']}")).status == 403
        assert (await net.alice.delete(f"{API}/nodes/lab1/hostwork/{wid}")).status == 200
        assert (await net.alice.get(f"{API}/nodes/lab1/hostwork/{wid}/files")).status == 404
        rec = net.node.runs.get(made["run"])
        assert rec["state"] == "failed" and rec["rc"] == 3                     # as its last command
        assert not (await (await net.n.get(f"{API}/status")).json())["tests"]

        # Stopped by the node's own user: the command ended, the next refused, the record cancelled.
        r = await net.alice.post(f"{API}/nodes/lab1/hostwork", json={"upload": await upload(net.alice), "spec": "host"})
        made = await r.json()
        wid = made["id"]
        token = (await (await net.alice.post(f"{API}/nodes/lab1/hostwork/{wid}/command",
                                             json={"command": "echo started; sleep 30"})).json())["token"]
        ws = await net.alice.ws_connect(f"{API}/nodes/lab1/hostwork/{wid}/exec?token={token}")
        out, code = b"", None
        async for msg in ws:
            if msg.type == aiohttp.WSMsgType.BINARY:
                out += msg.data
                if b"started" in out and b"stopped" not in out and code is None and not net.node.runs.stop:
                    assert (await net.n.delete(f"{API}/runs/{made['run']}")).status == 200
            elif msg.type == aiohttp.WSMsgType.TEXT:
                code = json.loads(msg.data).get("exit", code)
        assert f"[stopped on {net.node.node_name} by its user]".encode() in out and code == 143, (out, code)
        r = await net.alice.post(f"{API}/nodes/lab1/hostwork/{wid}/command", json={"command": "true"})
        assert r.status >= 400 and f"stopped on {net.node.node_name} by its user" in await r.text()
        assert (await net.alice.post(f"{API}/nodes/lab1/hostwork/{wid}/end", json={"kept": False})).status == 200
        assert net.node.runs.get(made["run"])["state"] == "cancelled"
        assert (await net.alice.delete(f"{API}/nodes/lab1/hostwork/{wid}")).status == 200
    run(tmp_path, body)
