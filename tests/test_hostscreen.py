"""The node's own screen: wjtestd logs in to the host's VNC server with its
password, the browser gets a connection without one, a watcher's input is dropped, and who may
do what."""

import asyncio
import struct

import aiohttp

from test_daemon import client_for, daemon  # noqa: F401 (fixture)
from wjtest.daemon import hostscreen, rfb, server
from wjtest.daemon.leases import ACTIVE, Lease

PASSWORD = "s3cret"


class FakeVNC:
    """A VNC server that wants a password (as macOS Screen Sharing with its VNC password), then
    records what the client sends after ClientInit."""

    def __init__(self, password=PASSWORD):
        self.password, self.received, self.logins = password, b"", []

    async def handle(self, reader, writer):
        writer.write(b"RFB 003.008\n")
        await reader.readexactly(12)
        writer.write(bytes([1, 2]))                   # one type: VNC authentication
        await reader.readexactly(1)
        challenge = bytes(range(16))
        writer.write(challenge)
        ok = await reader.readexactly(16) == rfb.vnc_response(self.password, challenge)
        self.logins.append(ok)
        if not ok:
            reason = b"Authentication failure"
            writer.write(struct.pack(">II", 1, len(reason)) + reason)
            writer.close()
            return
        writer.write(struct.pack(">I", 0))
        await reader.readexactly(1)                   # ClientInit
        name = b"fake host"
        writer.write(struct.pack(">HH", 4, 2) + bytes(16) + struct.pack(">I", len(name)) + name)
        await writer.drain()
        while True:
            data = await reader.read(4096)
            if not data:
                break
            self.received += data

    async def start(self):
        self.srv = await asyncio.start_server(self.handle, "127.0.0.1", 0)
        return self.srv.sockets[0].getsockname()[1]


class Browser:
    """noVNC's side of the stream, over the WebSocket."""

    def __init__(self, ws):
        self.ws, self.buf = ws, b""

    async def read(self, n):
        while len(self.buf) < n:
            msg = await asyncio.wait_for(self.ws.receive(), 5)
            assert msg.type == aiohttp.WSMsgType.BINARY, msg
            self.buf += msg.data
        out, self.buf = self.buf[:n], self.buf[n:]
        return out

    async def handshake(self):
        assert await self.read(12) == b"RFB 003.008\n"
        await self.ws.send_bytes(b"RFB 003.008\n")
        assert await self.read(2) == bytes([1, 1])       # one security type: None
        await self.ws.send_bytes(b"\x01")
        assert await self.read(4) == bytes(4)            # OK
        await self.ws.send_bytes(b"\x01")                # ClientInit (shared)
        w, h = struct.unpack(">HH", await self.read(4))
        await self.read(16)
        name = await self.read(struct.unpack(">I", await self.read(4))[0])
        return w, h, name


KEY = struct.pack(">BBxxI", 4, 1, 0x61)                  # KeyEvent: 'a' down
UPDATE = struct.pack(">BBHHHH", 3, 0, 0, 0, 4, 2)        # FramebufferUpdateRequest


def run_screen(daemon, monkeypatch, fake, port, access="input"):  # noqa: F811
    monkeypatch.setattr(server, "node_config", lambda: {"host_screen_vnc": f"127.0.0.1:{port}"})
    if access != "input":
        monkeypatch.setattr(hostscreen, "access", lambda c, lease, policy: access)

    async def go():
        c, h = await client_for(daemon)
        try:
            ws = await c.ws_connect("/api/v1/host/screen/vnc", headers=h, protocols=("binary",))
            out = await Browser(ws).handshake()
            await ws.send_bytes(KEY + UPDATE)
            await asyncio.sleep(0.3)
            await ws.close()
            return out
        finally:
            await c.close()
    return asyncio.run(go())


def test_the_screen_is_relayed_after_wjtestd_logs_in(daemon, monkeypatch):  # noqa: F811
    hostscreen.set_password(daemon.layout, PASSWORD)
    assert (hostscreen.password_file(daemon.layout).stat().st_mode & 0o777) == 0o600
    fake = FakeVNC()

    async def serve():
        port = await fake.start()
        return port
    loop = asyncio.new_event_loop()
    port = loop.run_until_complete(serve())
    import threading
    t = threading.Thread(target=loop.run_forever, daemon=True)
    t.start()
    try:
        w, h, name = run_screen(daemon, monkeypatch, fake, port)
        assert (w, h, name) == (4, 2, b"fake host") and fake.logins == [True]
        assert fake.received == KEY + UPDATE                 # input passes for whoever may give it
        fake.received = b""
        run_screen(daemon, monkeypatch, fake, port, access="watch")
        assert fake.received == UPDATE                       # a watcher's key never reaches the host
    finally:
        loop.call_soon_threadsafe(loop.stop)


def test_a_wrong_password_closes_the_browsers_connection_with_the_reason(daemon, monkeypatch):  # noqa: F811
    hostscreen.set_password(daemon.layout, "wrong")
    fake = FakeVNC()
    loop = asyncio.new_event_loop()
    port = loop.run_until_complete(fake.start())
    import threading
    threading.Thread(target=loop.run_forever, daemon=True).start()
    monkeypatch.setattr(server, "node_config", lambda: {"host_screen_vnc": f"127.0.0.1:{port}"})

    async def go():
        c, h = await client_for(daemon)
        try:
            ws = await c.ws_connect("/api/v1/host/screen/vnc", headers=h, protocols=("binary",))
            msg = await asyncio.wait_for(ws.receive(), 5)
            return msg, ws.close_code
        finally:
            await c.close()
    try:
        msg, code = asyncio.run(go())
        assert code == 4002 and "refused the password" in (msg.extra or "")
    finally:
        loop.call_soon_threadsafe(loop.stop)


def test_the_info_says_what_the_caller_may_do(daemon, monkeypatch):  # noqa: F811
    monkeypatch.setattr(server, "node_config", lambda: {"host_screen_vnc": "127.0.0.1:9"})   # nothing there

    async def go():
        c, h = await client_for(daemon)
        try:
            return await (await c.get("/api/v1/host/screen", headers=h)).json()
        finally:
            await c.close()
    info = asyncio.run(go())
    assert info["access"] == "input" and info["manage"] and info["server"] == "" and info["vnc"] == "127.0.0.1:9"
    assert info["policy"] == "admins" and info["holder"] is None


def test_who_may_do_what():
    me = server.Caller("me", admin=True)
    admin = server.Caller("ann", admin=True, remote=True)
    dev = server.Caller("dev", admin=False, remote=True)
    lease = Lease(id="l-1", target=hostscreen.TARGET, instance=hostscreen.INSTANCE, user="dev", state=ACTIVE)
    assert hostscreen.access(me, None, "admins") == "input"              # the node's own user, always
    assert hostscreen.access(admin, None, "admins") == "watch"           # admins watch; input by the lease
    assert hostscreen.access(dev, None, "admins") is None
    assert hostscreen.access(dev, lease, "users") == "input"             # the holder
    assert hostscreen.access(admin, lease, "users") == "watch"
    lease.info["pair"] = "ann"
    assert hostscreen.access(admin, lease, "users") == "input"           # paired
    assert hostscreen.access(admin, None, "off") is None
    assert hostscreen.may_lease(admin, "admins") and not hostscreen.may_lease(dev, "admins")
    assert hostscreen.may_lease(dev, "users") and not hostscreen.may_lease(admin, "off")
    assert hostscreen.settings({}) == ("127.0.0.1", 5900, "admins")
    assert hostscreen.settings({"host_screen": "bogus"})[2] == "admins"
    assert lease.ref == "host-screen"


def test_vnc_response_matches_the_rfc_example():
    # DES of the challenge keyed by the bit-reversed password, as every VNC client computes it.
    from cryptography.hazmat.primitives.ciphers import Cipher, modes
    import warnings
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        try:
            from cryptography.hazmat.decrepit.ciphers.algorithms import TripleDES
        except ImportError:
            from cryptography.hazmat.primitives.ciphers.algorithms import TripleDES
        key = bytes(int(f"{b:08b}"[::-1], 2) for b in b"pw\0\0\0\0\0\0")
        dec = Cipher(TripleDES(key), modes.ECB()).decryptor()
        ch = bytes(range(16))
        assert dec.update(rfb.vnc_response("pw", ch)) + dec.finalize() == ch


def test_the_policy_is_set_from_this_machine(daemon):  # noqa: F811
    from wjtest import config

    async def go():
        c, h = await client_for(daemon)
        try:
            assert (await (await c.get("/api/v1/host/screen", headers=h)).json())["policy"] == "admins"
            r = await c.put("/api/v1/host/screen/policy", headers=h, json={"policy": "off"})
            assert r.status == 200 and (await r.json())["policy"] == "off"
            assert 'host_screen = "off"' in (config.config_dir() / "config.toml").read_text()
            assert (await (await c.get("/api/v1/host/screen", headers=h)).json())["policy"] == "off"
            assert (await c.put("/api/v1/host/screen/policy", headers=h, json={"policy": "all"})).status == 400
        finally:
            await c.close()
    asyncio.run(go())


def test_why_no_picture_comes(tmp_path):
    """try_login: a server offering only wayvnc's own logins, and one that hangs up after it."""
    import asyncio as aio

    from wjtest.daemon import hostscreen

    async def go():
        async def wayvnc(reader, writer):
            writer.write(b"RFB 003.008\n" + bytes([3, 19, 129, 5]))
            await writer.drain()
            await reader.read(100)
            writer.close()

        async def hangs_up(reader, writer):
            writer.write(b"RFB 003.008\n" + bytes([1, 1]))
            await writer.drain()
            await reader.readexactly(12 + 1)
            writer.write(b"\0\0\0\0")
            await writer.drain()
            await reader.readexactly(1)
            writer.close()

        out = []
        for handler in (wayvnc, hangs_up):
            srv = await aio.start_server(handler, "127.0.0.1", 0)
            port = srv.sockets[0].getsockname()[1]
            out.append(await hostscreen.try_login("127.0.0.1", port, None))
            srv.close()
        out.append(await hostscreen.try_login("127.0.0.1", 1, None))
        return out
    a, b, c = aio.run(go())
    assert "VeNCrypt, RSA-AES (wayvnc, RealVNC), RA2" in a and "enable_auth=false" in a
    assert "hangs up after the login" in b and "x11vnc" in b
    assert c.startswith("nothing answers")


def test_the_login_check_is_cached_per_server_and_password(monkeypatch):
    """The Screen page polls /host/screen every 3 s: wjtestd logs in to the VNC server at most
    once a minute for it (a VNC server blacklists after a few wrong passwords), and again at
    once for a new password."""
    import asyncio as aio

    from wjtest.daemon import hostscreen

    tries = []

    async def fake_try(host, port, password, timeout=3):
        tries.append(password)
        await aio.sleep(0.01)
        return f"answer for {password}"

    monkeypatch.setattr(hostscreen, "try_login", fake_try)
    monkeypatch.setattr(hostscreen, "_login_checks", {})

    async def go():
        a = await aio.gather(*(hostscreen.check_login("127.0.0.1", 5900, "pw") for _ in range(3)))
        b = await hostscreen.check_login("127.0.0.1", 5900, "pw")
        c = await hostscreen.check_login("127.0.0.1", 5900, "new")
        d = await hostscreen.check_login("127.0.0.1", 5900, "new", ttl=0)
        return a, b, c, d
    a, b, c, d = aio.run(go())
    assert a == ["answer for pw"] * 3 and b == "answer for pw" and c == d == "answer for new"
    assert tries == ["pw", "new", "new"]


def test_a_vms_screen_over_tcp_is_logged_in_to_by_wjtestd(daemon, monkeypatch):  # noqa: F811
    """WJTEST_TRANSPORT=tcp (Windows): a VM's VNC on 127.0.0.1 with a password, its
    address where the socket would be (util.endpoint); wjtestd logs in, the browser needs none."""
    import threading
    from test_daemon import fake_running
    from wjtest.catalog import guests
    from wjtest import util
    fake_running(daemon.layout, "fedora-gnome")
    fake = FakeVNC()
    loop = asyncio.new_event_loop()
    port = loop.run_until_complete(fake.start())
    t = threading.Thread(target=loop.run_forever, daemon=True)
    t.start()
    g = guests.load("fedora-gnome", daemon.layout)
    util.write_endpoint(g.vnc, port, PASSWORD)

    async def go():
        c, h = await client_for(daemon)
        try:
            ws = await c.ws_connect("/api/v1/instances/fedora-gnome/default/vnc", headers=h, protocols=("binary",))
            out = await Browser(ws).handshake()
            await ws.close()
            return out
        finally:
            await c.close()
    try:
        assert asyncio.run(go()) == (4, 2, b"fake host") and fake.logins == [True]
    finally:
        loop.call_soon_threadsafe(loop.stop)
