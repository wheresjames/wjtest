"""Real phones joined to a computer (mobile/phones.py), as devices there."""

import asyncio
import json
import os
import re
import subprocess
import time

import pytest

from wjtest import config, ui
from wjtest.mobile import android, phones

SERIAL = "R1ABC234XYZ"

PROBE_OUT = """samsung
SM-S901B
14
34
==
Current Battery Service state:
  AC powered: false
  USB powered: true
  Wireless powered: false
  status: 2
  level: 81
==
  mWakefulness=Awake
==
    mDreamingLockscreen=false
"""


class FakeAdb:
    """wjtest's adb, as the phone answers it: its state in `adb devices -l`, its apps."""

    def __init__(self):
        self.state = "device"
        self.plugged = True
        self.apps = {"com.example.mine"}
        self.locked = False
        self.calls: list[str] = []
        self.reachable: set[str] = set()       # phones on the network that answer adb connect
        self.connected: set[str] = set()

    def run(self, command, timeout=None, data=None):
        self.calls.append(command)
        out = b""
        if m := re.search(r"adb (connect|disconnect) '?([^' ]+)'?", command):
            addr = m.group(2)
            if m.group(1) == "disconnect":
                self.connected.discard(addr)
                out = f"disconnected {addr}\n".encode()
            elif addr in self.reachable:
                out = f"{'already connected' if addr in self.connected else 'connected'} to {addr}\n".encode()
                self.connected.add(addr)
            else:
                out = f"failed to connect to '{addr}': Connection refused\n".encode()
        elif "adb devices -l" in command:
            out = ("List of devices attached\nemulator-5600          device product:sdk model:sdk transport_id:2\n"
                   + (f"{SERIAL}            {self.state} usb:1-6 product:r0s model:SM_S901B device:r0s transport_id:1\n"
                      if self.plugged else "")
                   + "".join(f"{a}    device product:sdk_gphone64 model:sdk_gphone64_x86_64 transport_id:9\n" for a in sorted(self.connected))).encode()
        elif "pm list packages -3" in command:
            out = "".join(f"package:{p}\n" for p in sorted(self.apps)).encode()
        elif " uninstall " in command:
            self.apps.discard(command.rsplit(" ", 1)[1].strip("'"))
            out = b"Success\n"
        elif "getprop ro.product.manufacturer" in command:
            out = PROBE_OUT.replace("mDreamingLockscreen=false", f"mDreamingLockscreen={str(self.locked).lower()}").encode()
        return subprocess.CompletedProcess(command, 0, out, b"")


@pytest.fixture
def adb(monkeypatch, tmp_path):
    layout = config.Layout(tmp_path / "home")
    fake = FakeAdb()

    class Host:
        def __init__(self, serial=""):
            self.phone, self.port, self.kept, self.holder, self.window, self.profile = serial, 0, "", "", False, ""

        @property
        def serial(self):
            return self.phone

        env = ""

        def run(self, command, **k):
            return fake.run(command, **k)

    monkeypatch.setattr(phones, "host", lambda layout=None, serial="", env="": Host(serial))
    monkeypatch.setattr(phones, "adb_env", lambda layout=None, prefer="": type("He", (), {"name": "android-emulator-abc"})())
    return layout, fake


def test_adb_devices_lists_phones_not_emulators():
    got = phones.parse_devices("""* daemon started successfully
List of devices attached
emulator-5600          device product:sdk_gphone64 model:sdk transport_id:3
R9X                    unauthorized usb:1-6 transport_id:1
0123456789ABCDEF       no permissions (missing udev rules? user is in the plugdev group); see [http://...] usb:1-2
ZY22                   device usb:1-4 product:panther model:Pixel_7 device:panther transport_id:4
""")
    assert [(d["serial"], d["adb"]) for d in got] == [("R9X", "unauthorized"), ("0123456789ABCDEF", "no permissions"),
                                                        ("ZY22", "device")]
    assert got[2]["model"] == "Pixel 7" and got[0]["usb"] == "1-6"


def test_what_a_phone_says_of_itself():
    got = phones.parse_probe(PROBE_OUT)
    assert got == {"make": "samsung", "model": "SM-S901B", "release": "14", "api": 34, "battery": 81, "charging": True,
                   "screen_on": True, "locked": False}
    assert phones.parse_probe(PROBE_OUT.replace("mDreamingLockscreen=false", "mShowingLockscreen=true"))["locked"] is True
    assert phones.parse_probe("")["api"] == 0                      # it said nothing: nothing made up


def test_a_phone_is_joined_once_by_a_name_and_says_how_it_is(adb, monkeypatch):
    layout, fake = adb
    with pytest.raises(ValueError, match="a name is"):
        phones.add(SERIAL, "My Phone", "alice", layout)
    with pytest.raises(ValueError, match="doesn't see"):
        phones.add("OTHER1", "galaxy", "alice", layout)
    rec = phones.add(SERIAL, "galaxy", "alice", layout)
    assert (rec["name"], rec["model"], rec["api"], rec["added_by"], rec["awake"], rec["tidy"]) == \
        ("galaxy", "SM-S901B", 34, "alice", True, True)
    with pytest.raises(ValueError, match="joined already, as galaxy"):
        phones.add(SERIAL, "other", "alice", layout)
    with pytest.raises(ValueError, match="phone R1ABC234XYZ's"):
        phones.add("ZZ9", "galaxy", "alice", layout)
    assert phones.find("galaxy", layout)["serial"] == SERIAL == phones.find(SERIAL, layout)["serial"]
    assert phones.device_spec(rec) == "android-34"
    assert phones.health(rec, layout)["state"] == "ready"
    fake.locked = True
    assert phones.health(rec, layout)["state"] == "locked"
    fake.state = "unauthorized"
    h = phones.health(rec, layout)
    assert h["state"] == "unauthorized" and "tap Allow" in h["why"]
    fake.plugged = False
    monkeypatch.setattr(phones, "other_adb_servers", lambda: [])
    assert phones.health(rec, layout)["state"] == "unplugged"
    monkeypatch.setattr(phones, "other_adb_servers", lambda: [{"pid": 42, "user": "sam", "args": "adb -L tcp:5037 fork-server server"}])
    h = phones.health(rec, layout)
    assert h["state"] == "taken" and "process 42" in h["why"] and "adb kill-server" in h["why"]
    assert phones.update("galaxy", layout, name="s22", tidy=False)["tidy"] is False
    assert phones.find("galaxy", layout) is None and phones.find("s22", layout)
    phones.remove("s22", layout)
    assert phones.joined(layout) == []


def test_a_phone_not_yet_allowed_is_joined_and_says_so(adb):
    layout, fake = adb
    fake.state = "unauthorized"
    rec = phones.add(SERIAL, "galaxy", "alice", layout)            # joined; allowed later, on the phone
    assert "api" not in rec and phones.health(rec, layout)["state"] == "unauthorized"
    fake.state = "device"
    h = phones.health(rec, layout)
    assert phones.refresh(rec, h, layout)["api"] == 34 and phones.find("galaxy", layout)["api"] == 34


def test_a_run_holds_a_phone_alone_and_removes_the_apps_it_installed(adb):
    layout, fake = adb
    phones.add(SERIAL, "galaxy", "alice", layout)
    h = phones.hold(SERIAL, "alice", os.getpid(), layout, label="notes check")
    assert h["packages"] == ["com.example.mine"]
    assert any("svc power stayon usb" in c for c in fake.calls)             # its screen kept on
    assert phones.holder(SERIAL, layout)["label"] == "notes check"
    with subprocess.Popen(["sleep", "30"]) as other:
        try:
            with pytest.raises(ui.Fatal, match="stayed in use"):
                phones.hold(SERIAL, "bob", other.pid, layout, wait_s=0)        # one at a time
            assert phones.release(SERIAL, other.pid, layout) == []              # not its hold: left alone
        finally:
            other.kill()
    with pytest.raises(ValueError, match="in use"):
        phones.remove("galaxy", layout)
    fake.apps |= {"com.example.app", "com.example.app.test"}
    assert phones.release(SERIAL, os.getpid(), layout) == ["com.example.app", "com.example.app.test"]
    assert fake.apps == {"com.example.mine"}                                 # the phone's own left
    assert phones.holder(SERIAL, layout) is None
    assert any("svc power stayon false" in c for c in fake.calls)


def test_a_hold_whose_process_is_gone_is_no_ones(adb):
    layout, fake = adb
    phones.add(SERIAL, "galaxy", "alice", layout)
    p = subprocess.Popen(["true"])
    p.wait()
    phones.hold(SERIAL, "bob", p.pid, layout)
    assert phones.holder(SERIAL, layout) is None
    assert phones.hold(SERIAL, "alice", os.getpid(), layout, wait_s=0)["holder"] == "alice"
    phones.release(SERIAL, os.getpid(), layout)


def test_no_tidy_keeps_what_a_run_installed(adb):
    layout, fake = adb
    phones.add(SERIAL, "galaxy", "alice", layout, tidy=False, awake=False)
    phones.hold(SERIAL, "alice", os.getpid(), layout)
    fake.apps.add("com.example.app")
    assert phones.release(SERIAL, os.getpid(), layout) == [] and "com.example.app" in fake.apps
    assert not any("svc power" in c for c in fake.calls)


def test_a_phone_is_a_device_here_by_its_name(adb, monkeypatch):
    layout, fake = adb
    phones.add(SERIAL, "galaxy", "alice", layout)
    assert android.device_serial("host/galaxy") == "galaxy" == android.device_serial("android@host/galaxy")
    d = android.host_device("galaxy", layout)
    assert (d["serial"], d["phone"], d["device"], d["holder"], d["pgid"]) == (SERIAL, "galaxy", "android-34", "", None)
    assert android.host_device(SERIAL, layout)["phone"] == "galaxy" and android.host_device("nope", layout) is None
    assert android.LocalHost.current(layout, "galaxy").serial == SERIAL
    assert android.host_devices(layout) == []                       # running emulators only

    stopped = []
    h = android.LocalHost.__new__(android.LocalHost)
    h.phone, h.port = SERIAL, 0
    monkeypatch.setattr(android.Device, "adb", lambda self, *a, **k: stopped.append(a))
    android.Device(h).stop()                                        # a phone is never turned off
    assert stopped == []


def test_a_project_holds_a_phone_while_it_checks_on_it():
    from wjtest.mobile import projectapp

    class P:
        name = "notes"

        def section(self, *k):
            return {"command": "./gradlew connectedDebugAndroidTest"} if k == ("check", "android") else {}

        def values(self, *k):
            return {}
    pl = projectapp.Place("android@host/galaxy", "", "android", "host/galaxy")
    assert projectapp.holds(pl) and projectapp.looks_like("android@host/galaxy")
    assert not projectapp.holds(projectapp.Place("x", "", "android-35", "host/emulator-5600"))
    s = projectapp._script(pl, "/a.apk", P(), check=True)
    assert 'serial=$(W android hold "$ref" --pid $$ --label \'notes check\') || exit 3' in s
    assert "ANDROID_SERIAL=${serial:-${ref#host/}}" in s and "W hostenv run android-emulator " in s
    assert s.index("\nfree\n") > s.index("rc=$?")
    assert "android hold" not in projectapp._script(pl, "/a.apk", P(), check=False)     # a deploy leaves its app


def test_the_phone_routes(adb, monkeypatch):
    from test_daemon import client_for, fake_command

    from wjtest.daemon import server
    from wjtest.daemon.api import devices as dv
    layout, fake = adb
    monkeypatch.setattr(config, "Layout", lambda root=None: layout)
    config.set_setting("engines", "devices", "on")
    who = {"c": server.Caller("bob", admin=False, remote=True)}
    monkeypatch.setattr(dv, "caller", lambda _r: who["c"])
    d = server.Daemon(layout, capacity_mb=1000, command=fake_command, ui_port=0)

    async def go():
        c, h = await client_for(d)
        try:
            got = await (await c.get("/api/v1/phones", headers=h)).json()
            assert got["phones"] == [] and got["manage"] is False and got["seen"][0]["serial"] == SERIAL
            body = {"serial": SERIAL, "name": "galaxy"}
            assert (await c.post("/api/v1/phones", json=body, headers=h)).status == 403      # another computer's user
            who["c"] = server.Caller("alice", admin=False)                                    # this computer's
            assert (await (await c.post("/api/v1/phones", json=body, headers=h)).json())["name"] == "galaxy"
            r = await c.post("/api/v1/phones", json=body, headers=h)
            assert r.status == 409 and "is the phone" in await r.text()
            got = await (await c.get("/api/v1/phones", headers=h)).json()
            p = got["phones"][0]
            assert (p["ref"], p["health"]["state"], p["health"]["battery"], got["seen"]) == ("host/galaxy", "ready", 81, [])
            assert (await (await c.patch("/api/v1/phones/galaxy", json={"awake": False}, headers=h)).json())["awake"] is False
            devs = await (await c.get("/api/v1/host-devices", headers=h)).json()
            assert devs["phones"][0]["phone"] == "galaxy" and devs["devices"] == []
            r = await c.delete(f"/api/v1/host-devices/{SERIAL}", headers=h)
            assert r.status == 409 and "is a phone" in await r.text()
            assert (await c.delete("/api/v1/phones/galaxy", headers=h)).status == 200
            assert phones.joined(layout) == []
        finally:
            await c.close()
    asyncio.run(go())


def test_the_cli_joins_and_lists_phones(adb, capsys):
    from wjtest.cli import androidcmds
    layout, fake = adb
    assert androidcmds.command(["seen"], layout) == 0
    assert re.search(rf"{SERIAL}\s+SM S901B\s+ready to add", capsys.readouterr().out)
    assert androidcmds.command(["add", "galaxy", SERIAL, "--no-tidy"], layout) == 0
    assert "host/galaxy: samsung SM-S901B, Android 14, ready" in capsys.readouterr().out
    assert androidcmds.command(["list"], layout) == 0
    assert "host/galaxy" in capsys.readouterr().out
    assert androidcmds.command(["set", "galaxy", "--tidy", "on"], layout) == 0
    assert json.loads(phones._file(SERIAL, layout).read_text())["tidy"] is True
    capsys.readouterr()
    assert androidcmds.command(["hold", "host/galaxy", "--pid", str(os.getpid())], layout) == 0
    assert capsys.readouterr().out.strip() == SERIAL
    assert androidcmds.command(["release", "host/galaxy", "--pid", str(os.getpid())], layout) == 0
    assert androidcmds.command(["hold", "host/emulator-5600", "--pid", "1"], layout) == 0        # not a phone: nothing
    assert androidcmds.command(["remove", "galaxy"], layout) == 0 and phones.joined(layout) == []


def test_another_adb_server_is_found_not_wjtests():
    ps = """  101 sam      adb -L tcp:5037 fork-server server --reply-fd 4
  102 wjtest   /opt/sdk/platform-tools/adb -L tcp:21000 fork-server server --reply-fd 4
  103 sam      vim adb server notes
  104 sam      adb devices
"""
    assert phones.parse_ps(ps, 21000) == [{"pid": 101, "user": "sam", "args": "adb -L tcp:5037 fork-server server --reply-fd 4"}]


def test_check_takes_a_phone_by_its_targets_spelling_too(tmp_path, monkeypatch):
    from wjtest.mobile import projectapp
    from wjtest.sharing import nodes
    layout = config.Layout(tmp_path / "home")
    monkeypatch.setattr(nodes, "split", lambda ref, layout=None: ("lab1", ref.split("/", 1)[1]) if ref.startswith("lab1/") else ("", ref))
    from wjtest.run import nodehost
    monkeypatch.setattr(nodehost, "parse_device", lambda spec, layout: ("lab1", spec.split("/", 1)[1]) if spec.startswith("lab1/") else None)
    pl = projectapp.ref_place("lab1/android@host/pixel", layout)
    assert (pl.node, pl.device, pl.on) == ("lab1", "android", "host/pixel")
    assert projectapp.ref_place("lab1/android-35@host", layout) is None        # one started for it: not a running device


def test_a_free_phone_is_controlled_by_who_manages_it_and_a_held_one_is_watched():
    from wjtest.daemon import server
    from wjtest.daemon.api.container_layers import Routes
    free = {"phone": "galaxy", "holder": ""}
    held = {"phone": "galaxy", "holder": "run 20261218-1"}
    admin, guest = server.Caller("lab", admin=True, remote=True), server.Caller("bob", admin=False, remote=True)
    own = server.Caller("alice", admin=False)
    assert Routes._holds(admin, free) and Routes._holds(own, free) and not Routes._holds(guest, free)
    assert not Routes._holds(admin, held) and not Routes._holds(own, held)


def test_wjtest_android_on_a_node_goes_to_its_routes(tmp_path, monkeypatch, capsys):
    from wjtest.cli import androidcmds, androidnode
    from wjtest.sharing import nodes
    layout = config.Layout(tmp_path / "home")
    monkeypatch.setattr(nodes, "split", lambda ref, layout=None: ("lab1", ref.split("/", 1)[1]) if ref.startswith("lab1/") else (None, ref))
    monkeypatch.setattr(nodes, "need", lambda node, layout=None: None)
    asked = []

    def req(method, path, layout, body=None, timeout=0):
        asked.append((method, path, body))
        if path.endswith("/phones") and method == "GET":
            return {"phones": [{"name": "pixel", "serial": "Z1", "device": "android-35", "make": "Google", "model": "Pixel 8",
                                "health": {"state": "ready", "why": ""}, "holder": "", "held": ""}], "seen": [], "tools": ""}
        if path.endswith("/host-devices"):
            return {"devices": [{"serial": "emulator-5600", "device": "android-35", "holder": "alice", "window": False}], "kept": []}
        if path.endswith("/elements"):
            return {"elements": [{"class": "Button", "name": "Save", "id": "save", "package": "a", "states": [],
                                  "rect": [10, 20, 100, 40], "center": [60, 40]}]}
        if path.endswith("/shell"):
            return {"exit": 0, "output": "14\n"}
        if method == "PATCH":
            return {"name": "pixel", **body}
        return {}
    monkeypatch.setattr(androidnode, "_req", req)
    assert androidcmds.command(["list", "--node", "lab1"], layout) == 0
    out = capsys.readouterr().out
    assert "lab1/host/emulator-5600" in out and "lab1/host/pixel" in out and "Pixel 8, ready" in out
    assert androidcmds.command(["find", "lab1/host/pixel", "Save", "--tap"], layout) == 0
    assert asked[-1] == ("POST", "/nodes/lab1/host-devices/pixel/input", {"do": [{"click": [60, 40]}]})
    assert androidcmds.command(["key", "lab1/host/pixel", "home", "back"], layout) == 0
    assert asked[-1][2] == {"do": [{"key": "home"}, {"key": "back"}]}
    assert androidcmds.command(["adb", "lab1/host/pixel", "--", "shell", "getprop", "x"], layout) == 0
    assert asked[-1][2] == {"command": "getprop x"}
    with pytest.raises(ui.Fatal, match="adb takes `shell COMMAND`"):
        androidcmds.command(["adb", "lab1/host/pixel", "--", "pull", "/sdcard/x"], layout)   # shell only there
    assert androidcmds.command(["start", "lab1/host/pixel", "com.example.app", ".Main"], layout) == 0   # an activity: am start
    assert asked[-1] == ("POST", "/nodes/lab1/host-devices/pixel/shell", {"command": "am start -W -n com.example.app/.Main"})
    assert androidcmds.command(["start", "lab1/host/pixel", "com.example.app"], layout) == 0
    assert asked[-1][:2] == ("POST", "/nodes/lab1/host-devices/pixel/apps/com.example.app/launch")
    assert androidcmds.command(["set", "pixel", "--tidy", "off", "--node", "lab1"], layout) == 0
    assert asked[-1] == ("PATCH", "/nodes/lab1/phones/pixel", {"tidy": False})


def test_a_vm_leased_on_a_node_is_reached_as_a_vm(tmp_path, monkeypatch):
    from wjtest.cli import androidnode
    from wjtest.sharing import nodes
    layout = config.Layout(tmp_path / "home")
    monkeypatch.setattr(nodes, "split", lambda ref, layout=None: ("lab1", ref.split("/", 1)[1]) if ref.startswith("lab1/") else (None, ref))
    assert androidnode.wants_node("adb", ["lab1/host/emulator-5600", "--", "shell", "true"], layout) == \
        ("lab1", "host/emulator-5600", ["--", "shell", "true"])
    assert androidnode.wants_node("find", ["lab1/host", "Save"], layout) == ("lab1", "host", ["Save"])
    for sub in ("adb", "install", "find", "shot"):
        assert androidnode.wants_node(sub, ["lab1/debian-13-xfce/l-ab12", "x"], layout) is None
    assert androidnode.wants_node("adb", ["debian-13-xfce/l-ab12"], layout) is None


def test_a_phone_on_the_network_is_connected_when_added_and_again_when_it_drops(adb, monkeypatch):
    layout, fake = adb
    monkeypatch.setattr(phones, "other_adb_servers", lambda: [])
    assert phones.on_network("192.0.2.7:5555") and phones.on_network("pixel.lan:37011") and not phones.on_network(SERIAL)
    with pytest.raises(ValueError, match="adb can't connect to it .*Connection refused"):
        phones.add("192.0.2.7:5555", "tab", "alice", layout)
    fake.reachable.add("192.0.2.7:5555")
    rec = phones.add("192.0.2.7:5555", "tab", "alice", layout)
    assert rec["serial"] == "192.0.2.7:5555" and rec["api"] == 34
    assert phones.health(rec, layout)["state"] == "ready"
    fake.connected.clear()                                   # dropped (the phone slept, the network went)
    assert phones.health(rec, layout)["state"] == "ready" and "192.0.2.7:5555" in fake.connected
    fake.connected.clear()
    fake.reachable.clear()
    h = phones.health(rec, layout)
    assert h["state"] == "unplugged" and "not reachable at 192.0.2.7:5555" in h["why"]
    # Not asked again on every look while it doesn't answer: once a minute.
    tries = sum("adb connect" in c for c in fake.calls)
    fake.reachable.add("192.0.2.7:5555")
    assert phones.health(rec, layout)["state"] == "unplugged" and sum("adb connect" in c for c in fake.calls) == tries
    now = time.time()
    monkeypatch.setattr(phones.time, "time", lambda: now + phones.RECONNECT_S)
    assert phones.health(rec, layout)["state"] == "ready"
    phones.remove("tab", layout)
    assert "192.0.2.7:5555" not in fake.connected            # forgotten: disconnected too
    assert not any("adb connect" in c for c in fake.calls if SERIAL in c)    # a USB phone: never


def test_pairing_asks_adb_with_the_code(adb):
    layout, fake = adb
    assert phones.pair("192.0.2.7:41234", "12ab56", layout) == "the pairing code is six digits"
    assert phones.pair("nonsense", "123456", layout) == "nonsense: not HOST:PORT"
    assert fake.calls == []
    fake.run = lambda command, **k: subprocess.CompletedProcess(command, 0, b"Successfully paired to 192.0.2.7:41234 [guid=adb-X]\n", b"")
    assert phones.pair("192.0.2.7:41234", "123456", layout) == ""
    fake.run = lambda command, **k: subprocess.CompletedProcess(command, 1, b"", b"error: protocol fault (couldn't read status message): Success\n")
    assert "protocol fault" in phones.pair("192.0.2.7:41234", "123456", layout)


def test_a_phone_on_the_network_is_connected_and_paired_through_the_api(adb, monkeypatch):
    from test_daemon import client_for, fake_command

    from wjtest.daemon import server
    from wjtest.daemon.api import devices as dv
    layout, fake = adb
    monkeypatch.setattr(config, "Layout", lambda root=None: layout)
    config.set_setting("engines", "devices", "on")
    who = {"c": server.Caller("bob", admin=False, remote=True)}
    monkeypatch.setattr(dv, "caller", lambda _r: who["c"])
    paired = []
    monkeypatch.setattr(phones, "pair", lambda a, code, layout=None: paired.append((a, code)) or ("" if code == "123456" else "wrong code"))
    d = server.Daemon(layout, capacity_mb=1000, command=fake_command, ui_port=0)

    async def go():
        c, h = await client_for(d)
        try:
            url = "/api/v1/phones/connect"
            assert (await c.post(url, json={"address": "192.0.2.7:5555"}, headers=h)).status == 403     # another computer's user
            who["c"] = server.Caller("alice", admin=False)
            r = await c.post(url, json={"address": "192.0.2.7"}, headers=h)
            assert r.status == 400 and "HOST:PORT" in await r.text()
            r = await c.post(url, json={"address": "192.0.2.7:5555"}, headers=h)
            assert r.status == 409 and "Connection refused" in await r.text()
            fake.reachable.add("192.0.2.7:5555")
            r = await c.post(url, json={"pair": "192.0.2.7:41234", "code": "12345"}, headers=h)
            assert r.status == 400 and "six digits" in await r.text()
            r = await c.post(url, json={"address": "192.0.2.7:5555", "pair": "192.0.2.7:41234", "code": "000000"}, headers=h)
            assert r.status == 409 and "not paired (wrong code)" in await r.text() and not fake.connected
            assert await (await c.post(url, json={"address": "192.0.2.7:5555", "pair": "192.0.2.7:41234", "code": "123456"},
                                       headers=h)).json() == {"address": "192.0.2.7:5555"}
            got = await (await c.get("/api/v1/phones", headers=h)).json()
            assert any(s["serial"] == "192.0.2.7:5555" for s in got["seen"])          # seen: added as one plugged in
            assert await (await c.post(url, json={"pair": "192.0.2.8:40000", "code": "123456"}, headers=h)).json() == {"paired": "192.0.2.8:40000"}
            assert paired[-1] == ("192.0.2.8:40000", "123456")
        finally:
            await c.close()
    asyncio.run(go())


def test_an_apk_installed_on_a_nodes_device_answers_as_on_any_device(tmp_path, monkeypatch):
    from wjtest.cli import androidcmds, androidnode
    from wjtest.sharing import nodes
    layout = config.Layout(tmp_path / "home")
    monkeypatch.setattr(nodes, "split", lambda ref, layout=None: ("lab1", ref.split("/", 1)[1]))
    monkeypatch.setattr(nodes, "need", lambda node, layout=None: None)
    apk = tmp_path / "app.apk"
    apk.write_bytes(b"PK")

    def req(method, path, layout, body=None, timeout=0):
        return {"id": "u1"} if path.endswith("/uploads?name=app.apk") else {"package": "org.example", "out": "Success"}
    monkeypatch.setattr(androidnode, "_req", req)
    assert androidcmds.command(["install", "lab1/host/emulator-5600", str(apk)], layout) == 0
    assert ui.DATA["packages"] == ["org.example"] and ui.DATA["output"] == "Success"
