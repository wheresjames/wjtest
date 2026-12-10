"""The web UI on the local network (daemon/lan.py): pairing with one-time codes, paired devices
only on its HTTPS listener, the certificate for it."""

import asyncio
import os
import socket
import stat
import time

import aiohttp
import pytest

from wjtest import config
from wjtest.sharing import identity
from wjtest.daemon import lan, server

from test_daemon import client_for, daemon  # noqa: F401 (fixture)


def test_pairing_codes_work_once_and_not_for_long(tmp_path, monkeypatch):
    devs = lan.Devices(config.Layout(tmp_path))
    code, expires = devs.new_code()
    assert expires - time.time() == pytest.approx(lan.PAIR_SECONDS, abs=2)
    token, dev = devs.claim(code, "Android phone (Chrome)", "192.168.1.20")
    assert devs.check(token)["id"] == dev["id"] and devs.claim(code, "again", "192.168.1.20") is None
    # Only a hash of the token is kept, in a file for this user only.
    text = devs.file.read_text()
    assert token not in text and dev["sha256"] in text and stat.S_IMODE(os.stat(devs.file).st_mode) == 0o600
    assert lan.Devices(config.Layout(tmp_path)).check(token)["name"] == "Android phone (Chrome)"   # kept across restarts
    old, _ = devs.new_code()
    monkeypatch.setattr(lan.time, "time", lambda: expires + lan.PAIR_SECONDS + 5)
    assert devs.claim(old, "late", "x") is None                   # expired
    monkeypatch.undo()
    for _ in range(10):
        devs.claim("wrong", "", "10.0.0.9")
    assert devs.limited("10.0.0.9") and not devs.limited("10.0.0.10")
    assert devs.revoke(dev["id"]) and devs.check(token) is None and not devs.revoke(dev["id"])
    assert "sha256" not in str(devs.public())


def test_the_lan_certificate_covers_this_machines_addresses(tmp_path):
    from cryptography import x509
    ident = identity.Identity(config.Layout(tmp_path)).ensure()
    assert ident.ensure_lan_cert(["192.168.1.5"]) and not ident.ensure_lan_cert(["192.168.1.5"])   # kept
    pem = ident.lan_cert.read_bytes()
    leaf = x509.load_pem_x509_certificate(pem)
    san = leaf.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    assert {str(a) for a in san.get_values_for_type(x509.IPAddress)} == {"127.0.0.1", "192.168.1.5"}
    assert not leaf.extensions.get_extension_for_class(x509.BasicConstraints).value.ca       # a website's, not a CA
    assert leaf.issuer == x509.load_pem_x509_certificate(ident.cert.read_bytes()).subject
    assert pem.count(b"BEGIN CERTIFICATE") == 2                  # sent with the identity that issued it
    assert ident.lan_fingerprint == identity.fingerprint_der(leaf.public_bytes(__import__(
        "cryptography.hazmat.primitives.serialization", fromlist=["Encoding"]).Encoding.DER))
    assert ident.ensure_lan_cert(["192.168.1.5", "10.0.0.7"])   # a new network: issued again
    ident.lan_context(["192.168.1.5"])                           # loads


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_only_paired_devices_get_in_on_the_local_network(daemon, monkeypatch):  # noqa: F811
    monkeypatch.setattr(lan, "addresses", lambda: [{"ip": "127.0.0.1", "iface": "lo", "reachable": True}])

    async def go():
        c, h = await client_for(daemon)          # this machine's own UI (127.0.0.1)
        daemon.runner = c.server.runner
        daemon.lan.port = free_port()
        try:
            r = await c.post("/api/v1/lan", json={"enabled": True}, headers=h)
            info = await r.json()
            assert r.status == 200 and info["running"] and info["urls"] == [f"https://127.0.0.1:{daemon.lan_port}/"]
            base = f"https://127.0.0.1:{daemon.lan_port}"
            jar = aiohttp.CookieJar(unsafe=True)           # cookies for an address, not only a name
            async with aiohttp.ClientSession(cookie_jar=jar, connector=aiohttp.TCPConnector(ssl=False)) as s:
                async with s.get(base + "/") as r:
                    assert r.status == 200 and "wjtest" in await r.text()           # the page, for anyone
                async with s.get(base + "/api/v1/info") as r:
                    assert r.status == 401                                          # not the API
                async with s.post(base + "/api/v1/devices/claim", json={"code": "nope"}) as r:
                    assert r.status == 409
                p = await (await c.post("/api/v1/devices/pair", headers=h)).json()
                assert p["urls"][0].startswith(base + "/#pair=") and p["expires_in"] > 500
                code = p["urls"][0].split("#pair=")[1]
                async with s.post(base + "/api/v1/devices/claim", json={"code": code, "name": "test phone"}) as r:
                    assert r.status == 200 and "secure" in r.headers["Set-Cookie"].lower()
                    assert "samesite=strict" in r.headers["Set-Cookie"].lower()
                async with s.get(base + "/api/v1/info") as r:
                    assert r.status == 200                                          # paired
                async with s.get(base + "/api/v1/info", headers={"Origin": "https://evil.example"}) as r:
                    assert r.status == 403
                async with s.post(base + "/api/v1/devices/pair") as r:
                    assert r.status == 403                     # more devices: from the computer itself
                async with s.post(base + "/api/v1/lan", json={"enabled": False}) as r:
                    assert r.status == 403
                devs = await (await c.get("/api/v1/devices", headers=h)).json()
                assert [x["name"] for x in devs["devices"]] == ["test phone"]
                await c.delete(f"/api/v1/devices/{devs['devices'][0]['id']}", headers=h)
                async with s.get(base + "/api/v1/info") as r:
                    assert r.status == 401                                          # removed
            r = await c.post("/api/v1/lan", json={"enabled": False}, headers=h)
            assert not (await r.json())["running"] and daemon.lan_port is None
            assert (await c.post("/api/v1/devices/pair", headers=h)).status == 409   # off: nothing to pair with
        finally:
            await daemon.stop_lan()
            await c.close()
    asyncio.run(go())


def test_addresses_put_the_reachable_ones_first(monkeypatch):
    found = [("docker0", "172.17.0.1"), ("wlp2s0", "192.168.1.5"), ("wlp2s0", "fd00::5")]
    monkeypatch.setattr(lan.hostos, "interface_addresses", lambda: found)

    class Route:                                   # where the default route leaves from
        def __init__(self, *a):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def connect(self, addr):
            pass

        def getsockname(self):
            return ("192.168.1.5", 40000)
    monkeypatch.setattr(lan.socket, "socket", Route)
    out = lan.addresses()
    assert [a["ip"] for a in out][:2] == ["192.168.1.5", "fd00::5"] and out[-1] == {"ip": "172.17.0.1", "iface": "docker0", "reachable": False}
    assert lan.url("fd00::5", 7311, "pair=x") == "https://[fd00::5]:7311/#pair=x"


def test_the_ui_listener_on_this_machine_is_unchanged(daemon, monkeypatch):  # noqa: F811
    from wjtest.daemon import localpeer
    monkeypatch.setattr(localpeer, "same_user", lambda *a: False)     # not this user's: the token it is
    server._PEERS.clear()

    async def go():
        c, h = await client_for(daemon)
        try:
            assert (await c.get("/api/v1/info")).status == 401
            assert (await c.get("/api/v1/info", headers=h)).status == 200
        finally:
            await c.close()
    asyncio.run(go())
    assert server.lan.COOKIE == "wjtest_device"


def test_the_old_default_port_moves_off_sharings(tmp_path):
    """7311 was the LAN UI's default; sharing (System › Sharing) listens there: a saved 7311 moves
    to the new default, other ports stay."""
    import json
    from wjtest import config
    layout = config.Layout(tmp_path)
    layout.state.mkdir(parents=True)
    f = layout.state / "lan-ui.json"
    f.write_text(json.dumps({"enabled": True, "port": 7311}))
    s = lan.Settings(layout)
    assert s.port == lan.LAN_PORT == 7314 and s.enabled and json.loads(f.read_text())["port"] == 7314
    f.write_text(json.dumps({"enabled": True, "port": 8443}))
    assert lan.Settings(layout).port == 8443
