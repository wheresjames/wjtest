"""Pairing requests: a node made visible takes them; a computer asks it to pair, both sides show
the same verification code, the node allows it (here, or remotely through the relay, from a
computer with control) or denies it, and the computer adds the node when it hears the answer. A
computer paired there already is added again at once. Over real TLS on 127.0.0.1. And the
store: its rules."""

import re

import pytest

from test_remote import API, run
from wjtest.sharing import identity
from wjtest.daemon.paired import PairError, Paired


async def ask(net, who, name="lab1"):
    return await who.post(f"{API}/nodes/requests", json={"address": net.node.advertised(), "name": name,
                                                         "enrol_port": net.node.enrol_bound})


def test_request_allow_and_deny(tmp_path):
    async def body(net):
        # Remote access on, not visible: no pairing port. Visible: open, and asks are taken.
        assert net.node.enrol_runner is None
        r = await net.n.post(f"{API}/sharing/visible", json={"seconds": 600})
        assert r.status == 200 and (await r.json())["visible_until"] > 0
        assert net.node.enrol_runner is not None and net.node.visible()
        r = await ask(net, net.alice)
        assert r.status == 200, await r.text()
        mine = await r.json()
        assert mine["state"] == "pending" and mine["name"] == "lab1" and mine["user"] == "alice"
        assert mine["code"] == identity.verification_code(net.node.identity.fingerprint, net.alice_d.identity.fingerprint)
        r = await ask(net, net.bob, name="lab1")
        assert r.status == 200, await r.text()

        # The node sees both, under the names they asked with, with the codes they see.
        reqs = (await (await net.n.get(f"{API}/paired")).json())["requests"]
        by = {x["name"]: x for x in reqs}
        assert by["alice"]["code"] == mine["code"] and "secret" not in by["alice"] and "pem" not in by["alice"]
        r = await net.n.post(f"{API}/paired/requests/{by['alice']['id']}/allow", json={"control": True})
        assert r.status == 200 and (await r.json())["control"]
        # Paired: hidden again, as Bluetooth; the port stays open for the answers to be collected.
        assert not net.node.visible() and net.node.enrol_runner is not None
        assert (await net.n.delete(f"{API}/paired/requests/{by['bob']['id']}")).status == 200

        # The computers hear the answer on their next tick.
        added = await net.alice_d.remote.poll_requests()
        assert [a["name"] for a in added] == ["lab1"] and added[0]["user"] == "alice"
        assert added[0]["info"]["control"] and added[0]["info"]["admin"]
        assert await net.bob_d.remote.poll_requests() == []
        bobs = await (await net.bob.get(f"{API}/nodes/requests")).json()
        assert bobs[0]["state"] == "denied" and "secret" not in bobs[0]
        ns = await (await net.alice.get(f"{API}/nodes")).json()
        assert [(n["name"], n["user"], n["color"]) for n in ns] == [("lab1", "alice", "teal")]
        # Its color in the UI: one of the palette's.
        r = await net.alice.patch(f"{API}/nodes/lab1", json={"color": "orange"})
        assert r.status == 200 and (await r.json())["color"] == "orange"
        assert (await net.alice.patch(f"{API}/nodes/lab1", json={"color": "red"})).status == 400
        assert (await net.alice.patch(f"{API}/nodes/nope", json={"color": "teal"})).status == 404
        assert (await (await net.alice.get(f"{API}/nodes")).json())[0]["color"] == "orange"
        assert "lab1" not in [n["name"] for n in await (await net.bob.get(f"{API}/nodes")).json()]

        # Not visible now: bob's next request is refused, whatever it says.
        r = await ask(net, net.bob)
        assert r.status == 400 and "isn't visible" in await r.text()
        # alice has control there now: she makes it visible through the relay, and allows bob's
        # next request there too.
        r = await net.alice.post(f"{API}/nodes/lab1/sharing/visible", json={})
        assert r.status == 200, await r.text()
        assert net.node.visible() and 590 < net.node.visible_until - __import__("time").time() <= 600
        r = await ask(net, net.bob)
        assert r.status == 200, await r.text()
        rid = (await (await net.alice.get(f"{API}/nodes/lab1/paired")).json())["requests"][0]["id"]
        r = await net.alice.post(f"{API}/nodes/lab1/paired/requests/{rid}/allow", json={})
        assert r.status == 200 and (await r.json())["by"] == "alice"
        assert [a["name"] for a in await net.bob_d.remote.poll_requests()] == ["lab1"]
    run(tmp_path, body)


def test_test_only_may_not_see_requests(tmp_path):
    async def body(net):
        await net.enrol_alice(admin=False)
        assert (await net.alice.get(f"{API}/nodes/lab1/paired")).status == 403
    run(tmp_path, body)


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def pem_for(tmp_path, name):
    from wjtest import config
    return identity.Identity(config.Layout(tmp_path / name)).ensure().pem


def test_paired_requests(tmp_path):
    clock = Clock()
    p = Paired(tmp_path / "paired.json", clock=clock)
    a, b, c, d = (pem_for(tmp_path, n) for n in "abcd")
    r = p.request("Ann's Mac", a, "box", "10.0.0.1", "ff" * 32)
    assert r.name == "ann-s-mac"
    with pytest.raises(PairError, match="asked already"):
        p.request("ann", a, "box", "10.0.0.1", "ff" * 32)
    p.request("x", b, "", "10.0.0.1", "ff" * 32)
    p.request("y", c, "", "10.0.0.1", "ff" * 32)
    with pytest.raises(PairError, match="too many"):            # 3 per address
        p.request("z", d, "", "10.0.0.1", "ff" * 32)
    assert p.answer(r.secret).state == "pending" and p.answer("nope") is None
    p.add("ann-s-mac", d)                                        # the name's taken: the next one gets -2
    got, row = p.allow(r.id, control=False, by="root")
    assert got.state == "allowed" and row["name"] == "ann-s-mac-2" and row["test"] and not row["control"]
    with pytest.raises(PairError, match="allowed already"):
        p.allow(r.id, control=False, by="root")
    with pytest.raises(PairError, match="paired already"):
        p.request("ann2", a, "", "10.0.0.2", "ff" * 32)
    clock.t += 31 * 60                                           # requests wait 30 minutes
    assert p.live_requests() == []
    assert oct((tmp_path / "paired.json").stat().st_mode & 0o777) == "0o600"


def test_switches_codes_and_unpairing(tmp_path):
    clock = Clock()
    p = Paired(tmp_path / "paired.json", clock=clock)
    a, b = pem_for(tmp_path, "a"), pem_for(tmp_path, "b")
    p.add("mac1", a)
    assert p.set_access("mac1", control=True)["test"]               # control includes test
    row = p.set_access("mac1", test=False)
    assert not row["test"] and not row["control"]                    # paused
    with pytest.raises(PairError, match="bad name"):
        p.set_access("mac1", rename="Not OK")
    code = p.new_code(control=True, by="root")
    with pytest.raises(PairError, match="invalid or expired"):
        p.redeem("guess", b)
    row = p.redeem(code.secret, b, "pi")
    assert row["name"] == "pi" and row["control"] and row["how"] == "code"
    with pytest.raises(PairError, match="invalid or expired"):        # once
        p.redeem(code.secret, b)
    stale = p.new_code(control=False, by="root")
    clock.t += 16 * 60
    with pytest.raises(PairError, match="invalid or expired"):
        p.redeem(stale.secret, b)
    fp = p.remove("pi")
    assert p.by_fp(fp) is None and len(p.trusted_pems()) == 1
    assert Paired(tmp_path / "paired.json").by_name("mac1")[1]["test"] is False     # kept on disk


def test_a_computers_own_limits(tmp_path):
    p = Paired(tmp_path / "paired.json")
    p.add("mac1", pem_for(tmp_path, "a"))
    row = p.set_limits("mac1", {"vms": 5, "kept_gb": "12.5"})
    assert row["limits"] == {"vms": 5, "kept_gb": 12.5}
    assert p.set_limits("mac1", {"vms": None})["limits"] == {"kept_gb": 12.5}     # None: the default again
    for bad, why in (({"vms": -1}, "from 0"), ({"vms": "x"}, "a number"), ({"cpus": 2}, "no limit cpus")):
        with pytest.raises(PairError, match=why):
            p.set_limits("mac1", bad)
    p.set_limits("mac1", {"kept_gb": None})
    assert "limits" not in Paired(tmp_path / "paired.json").by_name("mac1")[1]
    assert p.listing()[0]["limits"] == {}


def test_engine_modes(tmp_path, monkeypatch):
    from wjtest import config, util
    from wjtest.catalog import engines
    from wjtest.ui import Fatal
    monkeypatch.setattr(config, "PHYSICAL_DEFAULT", "off")
    assert config.engine_mode("qemu") == "on" and config.engine_mode("physical") == "off"
    assert config.features() == {"vms", "containers"}
    config.set_setting("engines", "physical", "on")
    config.set_setting("host", "features", ["physical"])            # the older setting: the default
    assert config.engine_mode("docker") == "off" and config.features() == {"physical"}
    config.set_setting("host", "features", None)
    config.set_setting("engines", "docker", "off")
    config.set_setting("engines", "qemu", "local")
    assert config.features() == {"vms", "physical"} and util.engine() is None
    with pytest.raises(Fatal, match="Docker is turned off"):
        util.need_engine()
    engines.refuse_off("qemu")                                       # this computer only: on here
    config.set_setting("engines", "qemu", "off")
    with pytest.raises(Fatal, match="QEMU is turned off"):
        engines.refuse_off("qemu")
    config.set_setting("engines", "applevirt", "off")
    assert "vms" not in config.features()


def test_settings_parse_and_write(tmp_path, monkeypatch):
    from wjtest import config
    from wjtest.daemon import nodesettings as ns
    from wjtest.host import hostos
    monkeypatch.setattr(hostos, "mem_total_mb", lambda: 32768)              # whatever this computer has
    s = ns.find("idle_s")
    assert s.id == "node.idle_s" and s.parse("45") == 45 * 60 and s.show(45 * 60) == 45
    assert ns.find("node.capacity_mb").parse(12.5) == 12800
    assert ns.find("per_user").parse(0) == 0                                  # 0: no limit
    assert ns.find("vm_display").parse("None") == "none" and ns.find("status_users").parse("off") is False
    for key, v, why in (("idle_s", 2, "at least 5"), ("idle_s", "x", "a number"), ("per_user", -1, "0 \\(no limit\\), or at least 1"),
                        ("vm_display", "vga", "one of")):
        with pytest.raises(ValueError, match=why):
            ns.find(key).parse(v)
    with pytest.raises(ValueError, match="no setting"):
        ns.write({"nope": 1})
    with pytest.raises(PermissionError):
        ns.write({"host_terminal": "off"}, local=False)                        # a policy: the computer's own
    with pytest.raises(ValueError):
        ns.write({"node.per_user": 5, "node.idle_s": 1})                       # all or nothing
    assert config.settings("node").get("per_user") is None
    ns.write({"node.per_user": 5, "host.builds": 3})
    assert config.settings("node")["per_user"] == 5 and config.build_limit() == 3
    d = {x["key"]: x for x in ns.listing()["settings"]}
    assert d["node.per_user"]["value"] == 5 and d["node.per_user"]["default"] == 3 and d["node.idle_s"]["value"] is None
    ns.write({"node.per_user": None})
    assert "per_user" not in config.settings("node")


def test_sharing_off_and_on_from_the_ui(tmp_path):
    """Lab: off stops the listener and the pairing port at once (a paired computer's
    connection fails, config.toml loses `listen`), on brings them back with the same computers;
    never from the network."""
    from wjtest import config

    async def body(net):
        net.node.runner = net.node.network_site._runner
        await net.enrol_alice()
        assert (await net.alice.get(f"{API}/nodes/lab1/info")).status == 200
        st = await (await net.n.get(f"{API}/sharing")).json()
        assert st["on"] and st["paired"] == 1

        r = await net.n.post(f"{API}/sharing", json={"on": False})
        assert r.status == 200 and not (await r.json())["on"]
        assert net.node.network_site is None and net.node.listen == "" and net.node.enrol_runner is None
        assert "listen" not in (config.config_dir() / "config.toml").read_text()
        assert (await net.alice.get(f"{API}/nodes/lab1/info")).status != 200

        r = await net.n.post(f"{API}/sharing", json={"on": True})
        assert r.status == 200 and (await r.json())["on"] and net.node.enrol_runner is None     # until visible
        assert 'listen = "127.0.0.1:0"' in (config.config_dir() / "config.toml").read_text()
        # A new port (the test listens on :0): alice's record of the node follows it.
        import json
        f = net.alice_d.layout.root / "nodes" / "lab1" / "node.json"
        rec = json.loads(f.read_text())
        rec["address"] = net.node.advertised()
        f.write_text(json.dumps(rec))
        await net.alice_d.remote.close()
        assert (await net.alice.get(f"{API}/nodes/lab1/info")).status == 200    # alice is still paired

        # Through the relay, an admin can't switch it: that could cut them off.
        r = await net.alice.post(f"{API}/nodes/lab1/sharing", json={"on": False})
        assert r.status in (403, 404)
    run(tmp_path, body)


def test_paired_there_already_is_added_again_at_once(tmp_path):
    """A node removed here only: asking again adds it back without a new answer there (its
    first connection, over mutual TLS, proves this computer still holds the certificate)."""
    async def body(net):
        await net.enrol_alice()
        assert (await net.alice.delete(f"{API}/nodes/lab1")).status == 200
        assert (await net.n.post(f"{API}/sharing/visible", json={})).status == 200
        r = await ask(net, net.alice, name="again")
        assert r.status == 200, await r.text()
        out = await r.json()
        assert out["state"] == "approved" and out["again"] and out["name"] == "again"
        assert (await net.alice.get(f"{API}/nodes/again/info")).status == 200
        # Nothing waits there, and it's still visible (nothing was paired).
        assert (await (await net.n.get(f"{API}/paired")).json())["requests"] == []
        assert net.node.visible()
        # Visible ends by itself, or when asked; the pairing port closes once nothing needs it.
        assert (await net.n.post(f"{API}/sharing/visible", json={"seconds": 0})).status == 200
        assert not net.node.visible() and net.node.beacon is None and net.node.enrol_runner is None
    run(tmp_path, body)


def test_set_node_setting_keeps_the_rest(tmp_path, monkeypatch):
    from wjtest import config
    monkeypatch.setenv("WJTEST_CONFIG", str(tmp_path))
    (tmp_path / "config.toml").write_text('# mine\n[node]\nname = "lab"\nidle_s = 60\n\n[ui]\nport = 7400\n')
    config.set_node_setting("listen", "0.0.0.0:7311")
    t = (tmp_path / "config.toml").read_text()
    assert t.startswith("# mine\n[node]\nlisten = \"0.0.0.0:7311\"\nname = \"lab\"") and "[ui]\nport = 7400" in t
    config.set_node_setting("listen", None)
    assert "listen" not in (tmp_path / "config.toml").read_text() and "idle_s = 60" in (tmp_path / "config.toml").read_text()
    (tmp_path / "config.toml").unlink()
    config.set_node_setting("listen", "x:1")
    assert (tmp_path / "config.toml").read_text() == '[node]\nlisten = "x:1"\n'


def test_a_nodes_admins_read_its_sharing_settings_but_change_none(tmp_path):
    async def body(net):
        await net.enrol_alice(admin=True)
        # The node's own remote computers and LAN UI (its paired devices): readable by its admins.
        r = await net.alice.get(f"{API}/nodes/lab1/nodes")
        assert r.status == 200 and await r.json() == []
        r = await net.alice.get(f"{API}/nodes/lab1/nodes?status=1")       # no status on a remote caller's behalf
        assert r.status == 200 and await r.json() == []
        r = await net.alice.get(f"{API}/nodes/lab1/lan")
        assert r.status == 200 and (await r.json())["devices"] == []
        # Changing them stays the node's own.
        assert (await net.alice.post(f"{API}/nodes/lab1/lan", json={"enabled": True})).status == 403
        assert (await net.alice.post(f"{API}/nodes/lab1/sharing", json={"on": False})).status == 403
        assert (await net.alice.put(f"{API}/nodes/lab1/host/screen/policy", json={"policy": "users"})).status == 403
        assert (await net.alice.post(f"{API}/nodes/lab1/nodes", json={"name": "x", "code": "y"})).status == 404
        # Nor through it to the nodes it uses: only the list is offered on the network.
        for path in ("nodes/other/info", "nodes/requests"):
            assert (await net.alice.get(f"{API}/nodes/lab1/{path}")).status == 404
    run(tmp_path, body)


def test_a_non_admin_reads_none_of_them(tmp_path):
    async def body(net):
        await net.enrol_alice(admin=False)
        assert (await net.alice.get(f"{API}/nodes/lab1/nodes")).status == 403
        assert (await net.alice.get(f"{API}/nodes/lab1/lan")).status == 403
    run(tmp_path, body)


def test_testers_password_resolves_and_marks_the_setup(tmp_path):
    """The tester password: the machine's choice, else this computer's, else tester; kept outside
    config.toml (0600); the setup layer's hash follows it (tester: as before)."""
    import stat

    from wjtest import config
    from wjtest.catalog import guests, passwords
    from wjtest.providers import qemu
    assert passwords.resolve("m") == ("tester", "default") and passwords.stamp("m") == ""
    lay = config.Layout(tmp_path)
    vm = qemu.VM(guests.Guest("m", {**guests.DEFAULTS, "GUEST_FAMILY": "apt"}, lay), lay)
    before = vm.setup_hash()
    passwords.set_node("random")
    pw, src = passwords.resolve("m")
    assert src == "computer" and pw != "tester" and passwords.password("m") == pw          # made once, kept
    assert passwords.password("other") not in (pw, "tester")                                 # one per machine
    assert re.fullmatch(r"[A-Z][a-z2-9]{3}-[a-z2-9]{3}[2-9]-[a-z2-9]{4}", pw)
    assert stat.S_IMODE(passwords.path().stat().st_mode) == 0o600 and pw not in (config.config_dir() / "config.toml").read_text()
    after = vm.setup_hash()
    assert after != before and pw not in passwords.stamp("m")
    passwords.set_machine("m", "own", "Hunter-22")
    assert passwords.resolve("m") == ("Hunter-22", "machine") and vm.setup_hash() not in (before, after)
    passwords.set_machine("m", "own", 'q"uo\\te\'s #x')
    assert passwords.password("m") == 'q"uo\\te\'s #x'                                       # the file round-trips
    passwords.set_machine("m", "default")
    assert passwords.resolve("m") == ("tester", "machine") and vm.setup_hash() == before
    passwords.set_machine("m", "computer")
    assert passwords.resolve("m")[1] == "computer"
    for bad in ("", " x", "a\nb", "x" * 65):
        with pytest.raises(ValueError):
            passwords.set_machine("m", "own", bad)
    with pytest.raises(ValueError, match="give the password"):
        passwords.set_node("own")
    passwords.set_node("own", "Ours-123")
    assert passwords.resolve("m") == ("Ours-123", "computer") and config.settings("guests")["password"] == "own"
    passwords.forget("m")
    passwords.set_node("default")
    assert passwords.resolve("m") == ("tester", "default") and "password" not in config.settings("guests")
    # What an image's setup recorded: tester for one built before.
    img = tmp_path / "img"
    img.mkdir()
    (img / "image.json").write_text("{}")
    assert passwords.recorded(img) == "tester" and passwords.recorded(None) is None
    passwords.record(img, "Hunter-22")
    assert passwords.recorded(img) == "Hunter-22" and stat.S_IMODE((img / "password").stat().st_mode) == 0o600
