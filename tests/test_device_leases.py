"""Android devices on a computer as leases (daemon/devicelease.py, mobile/devleases.py): the
queue, memory, a phone one holder at a time, the end of a holder's process, the Devices setting."""

from __future__ import annotations

import asyncio
import os
import subprocess

import pytest
from test_daemon import client_for, fake_command

from wjtest import config
from wjtest.daemon import devicelease, server
from wjtest.mobile import android, phones, profiles

SERIAL = "R5CT1234ABC"


@pytest.fixture
def d(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    layout = config.Layout(tmp_path / "home")
    monkeypatch.setattr(config, "Layout", lambda root=None: layout)
    config.set_setting("engines", "devices", "on")
    monkeypatch.setattr(profiles, "need_mb", lambda p: 3000)
    monkeypatch.setattr(android, "host_devices", lambda layout=None: [])
    return server.Daemon(layout, capacity_mb=7000, command=fake_command, ui_port=0)


def _phone(d):
    folder = phones.folder(d.layout)
    folder.mkdir(parents=True, exist_ok=True)
    phones._save({"serial": SERIAL, "name": "pixel", "model": "Pixel 8", "awake": True, "tidy": True,
                  "api": 35, "release": "15"}, d.layout)


def _ask(d, user, body, admin=True, remote=False):
    lease, ev = devicelease.ask(d, server.Caller(user, admin=admin, remote=remote), body)
    d._lease_events(ev)
    return lease


def test_emulators_wait_for_memory_in_turn(d, monkeypatch):
    started = []
    monkeypatch.setattr(devicelease, "start", lambda dd, lease: started.append(lease.id))
    a = _ask(d, "alice", {"target": "device:android-35", "autostart": True})
    b = _ask(d, "bob", {"target": "device:android-35", "autostart": True})
    c = _ask(d, "carol", {"target": "device:android-35"})
    assert (a.state, b.state, c.state) == ("active", "active", "queued")       # 3 x 3000 MB of 7000
    assert a.instance != b.instance and "memory" in c.waiting
    assert started == [a.id, b.id]                                              # autostart: the daemon's
    devicelease.bind(d, a, "emulator-5600")
    assert a.ref == "host/emulator-5600" and devicelease.find(d, "host/emulator-5600") is a
    assert d.memory()["devices_mb"] == 6000 and d.memory()["leases_mb"] == 0
    d._lease_events(d.leases.release(b))
    assert c.state == "active" and started == [a.id, b.id]                      # not autostarted: its holder starts it


def test_a_kept_device_has_one_lease_at_a_time(d, monkeypatch):
    monkeypatch.setattr(devicelease, "start", lambda dd, lease: None)
    a = _ask(d, "alice", {"target": "device:android-35", "kept": "k1"})
    b = _ask(d, "bob", {"target": "device:android-35", "kept": "k1"})
    assert (a.state, b.state) == ("active", "queued")
    monkeypatch.setattr(android, "kept_devices", lambda layout=None: [{"name": "k2", "owner": "alice"}])
    with pytest.raises(PermissionError):
        _ask(d, "bob", {"target": "device:android-35", "kept": "k2"}, admin=False, remote=True)


def test_a_phone_is_one_process_at_a_time_and_ends_with_it(d, monkeypatch):
    _phone(d)
    dead = subprocess.Popen(["true"])
    dead.wait()
    a = _ask(d, "alice", {"target": "device:phone/pixel", "pid": dead.pid, "label": "run 1"})
    b = _ask(d, "alice", {"target": "device:phone/" + SERIAL, "pid": os.getpid(), "label": "run 2"})
    assert (a.state, b.state, a.mem_mb, a.idle_s) == ("active", "queued", 0, None)
    assert a.ref == f"host/{SERIAL}"
    d._lease_events(devicelease.gone(d))                                        # run 1's process ended
    assert (a.state, a.reason, b.state) == ("released", "its holder's process ended", "active")
    with pytest.raises(LookupError):
        _ask(d, "alice", {"target": "device:phone/nokia"})


def test_an_emulator_that_stopped_ends_its_lease(d, monkeypatch):
    monkeypatch.setattr(devicelease, "start", lambda dd, lease: None)
    a = _ask(d, "alice", {"target": "device:android-35"})
    devicelease.bind(d, a, "emulator-5600")
    jobs = []
    monkeypatch.setattr(d.jobs, "submit", lambda argv, **k: jobs.append(argv) or {"id": "j-1"})
    d._lease_events(devicelease.gone(d))                                        # host_devices: none run
    assert (a.state, a.reason, jobs) == ("released", "the device stopped", [])
    b = _ask(d, "alice", {"target": "device:android-35"})
    devicelease.bind(d, b, "emulator-5602")
    d._lease_events(d.leases.release(b, "idle"))
    assert jobs == [["android", "down", "host/emulator-5602", "--lease-ended"]]


def test_the_lease_routes_take_devices_and_the_devices_setting_gates_them(d, monkeypatch):
    monkeypatch.setattr(devicelease, "start", lambda dd, lease: asyncio.get_running_loop().call_later(
        0.05, lambda: devicelease.bind(dd, lease, "emulator-5600")))

    async def go():
        c, h = await client_for(d)
        try:
            r = await c.post("/api/v1/host-devices", json={"device": "android-35"}, headers=h)
            got = await r.json()
            assert (r.status, got["serial"]) == (200, "emulator-5600")
            lease = await (await c.get(f"/api/v1/leases/{got['lease']}", headers=h)).json()
            assert (lease["target"], lease["state"], lease["ref"]) == ("device:android-35", "active", "host/emulator-5600")
            r = await c.post("/api/v1/leases", json={"target": "device:android-35"}, headers=h)
            second = await r.json()
            r = await c.post(f"/api/v1/leases/{second['id']}/bind", json={"serial": "emulator-5602"}, headers=h)
            assert (await r.json())["info"]["serial"] == "emulator-5602"
            r = await c.post("/api/v1/host-devices", json={"device": "android-35"}, headers=h)
            assert r.status == 202 and "memory" in (await r.json())["waiting"]
            assert (await c.post("/api/v1/leases", json={"target": "device:android-x"}, headers=h)).status == 400
            config.set_setting("engines", "devices", "off")
            r = await c.post("/api/v1/leases", json={"target": "device:android-35"}, headers=h)
            assert r.status == 409 and "Devices are turned off" in await r.text()
        finally:
            await c.close()
    asyncio.run(go())


def test_devices_are_on_by_default_where_the_hardware_runs_them(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setattr(config.sys, "platform", "linux")
    monkeypatch.setattr(config.os.path, "exists", lambda p: p == "/dev/kvm")
    assert config.engine_mode("devices") == "on"
    monkeypatch.setattr(config.os.path, "exists", lambda p: False)
    assert config.engine_mode("devices") == "off"
