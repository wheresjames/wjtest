"""The node's own screen in the UI: wjtestd relays the host's VNC server
(macOS Screen Sharing, wayvnc, x11vnc; 127.0.0.1:5900 by default) to the browser, as it relays
a VM's screen.

    [node] host_screen_vnc = "127.0.0.1:5900"   where the host's VNC server listens
    [node] host_screen = "admins"               who may take control: admins | users | off
    WJTEST_HOME/identity/host-screen-password   the server's VNC password (0600), wjtestd's

wjtestd logs in itself (rfb.server_login) and offers the browser a connection without a
password: the browser is authenticated already. Who may do what:

    the node's own user (local)      input, always
    the host lease's holder (pair)   input       host:screen, exclusive, queued, timed like a VM lease
    an admin                         watch; input by taking the lease
    others                           nothing; with host_screen = "users" they may take the lease

The node's desktop is logged in as its user: input there is control of the node, hence admins
by default. When the lease changes hands, open connections close, and the UI reconnects with
its new rights.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import struct
from pathlib import Path

from aiohttp import WSMsgType, web

from .. import config
from ..sharing import identity
from .. import util
from . import rfb
from .leases import ACTIVE, Lease

TARGET, INSTANCE = "host:screen", "screen"
DEFAULT_VNC = "127.0.0.1:5900"
POLICIES = ("admins", "users", "off")


def password_file(layout: config.Layout) -> Path:
    return layout.identity / "host-screen-password"


def get_password(layout: config.Layout) -> str | None:
    try:
        return password_file(layout).read_text().rstrip("\n") or None
    except OSError:
        return None


def set_password(layout: config.Layout, password: str | None) -> None:
    f = password_file(layout)
    if not password:
        f.unlink(missing_ok=True)
        return
    f.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(f, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as out:
        out.write(password + "\n")
    os.chmod(f, 0o600)


def settings(cfg: dict) -> tuple[str, int, str]:
    """(host, port, policy) from the [node] settings."""
    host, port = identity.split_address(str(cfg.get("host_screen_vnc") or DEFAULT_VNC), 5900)
    policy = str(cfg.get("host_screen") or "admins")
    return host, port, policy if policy in POLICIES else "admins"


def access(c, lease: Lease | None, policy: str) -> str | None:
    """"input", "watch" or None for a caller (server.Caller)."""
    if not c.remote:
        return "input"
    if policy == "off":
        return None
    if lease is not None and lease.state == ACTIVE and c.user in (lease.user, lease.info.get("pair")):
        return "input"
    return "watch" if c.admin else None


def may_lease(c, policy: str) -> bool:
    return not c.remote or (policy != "off" and (c.admin or policy == "users"))


async def probe(host: str, port: int, timeout: float = 1.5) -> str:
    """The VNC server's version line, or "" when nothing answers there."""
    try:
        reader, writer = await asyncio.wait_for(asyncio.open_connection(host, port), timeout)
    except (TimeoutError, OSError):
        return ""
    try:
        return (await asyncio.wait_for(reader.readexactly(12), timeout)).decode(errors="replace").strip()
    except (TimeoutError, OSError, asyncio.IncompleteReadError):
        return ""
    finally:
        writer.close()
        with contextlib.suppress(Exception):
            await writer.wait_closed()


async def try_login(host: str, port: int, password: str | None, timeout: float = 3) -> str:
    """"" when wjtestd can log in to the VNC server there and it sends a picture's size
    (ServerInit), else why not, for the Settings tab: no login it can do, a wrong password, or
    a server that hangs up (wayvnc on an X11 desktop does, after the login)."""
    try:
        reader, writer = await asyncio.wait_for(asyncio.open_connection(host, port), timeout)
    except (TimeoutError, OSError):
        return f"nothing answers at {host}:{port}"
    try:
        await asyncio.wait_for(rfb.server_login(reader, writer, password), timeout)
        writer.write(b"\x01")                    # ClientInit (shared): the server answers with ServerInit
        await writer.drain()
        await asyncio.wait_for(reader.readexactly(24), timeout)
        return ""
    except rfb.RfbError as e:
        return str(e)
    except asyncio.IncompleteReadError:
        return ("the VNC server hangs up after the login, before a picture: it can't show this desktop "
                "(wayvnc can't show an X11 desktop; x11vnc can)")
    except (TimeoutError, OSError) as e:
        return f"the VNC server doesn't finish the login ({type(e).__name__})"
    finally:
        writer.close()
        with contextlib.suppress(Exception):
            await writer.wait_closed()


LOGIN_CHECK_S = 60.0
# (host, port) -> (event loop, password, when, the try): one answer per server, for one password
_login_checks: dict[tuple[str, int], tuple[object, str | None, float, asyncio.Future]] = {}


async def check_login(host: str, port: int, password: str | None, ttl: float = LOGIN_CHECK_S) -> str:
    """try_login's answer, at most once every `ttl` seconds for a server and password (the UI
    polls /host/screen every few seconds: a login each time would trip VNC servers' blacklists
    after a few wrong passwords, and take the one session some allow). Callers at the same
    time share one try; a new password tries again at once."""
    loop = asyncio.get_running_loop()
    now = loop.time()
    hit = _login_checks.get((host, port))
    if hit is None or hit[0] is not loop or hit[1] != password or now - hit[2] > ttl:
        hit = (loop, password, now, asyncio.ensure_future(try_login(host, port, password)))
        _login_checks[(host, port)] = hit
    return await asyncio.shield(hit[3])


class Screens:
    """The open screen connections, closed when the host lease changes hands."""

    def __init__(self):
        self.open: set[web.WebSocketResponse] = set()

    def close_all(self) -> None:
        for ws in list(self.open):
            util.background(ws.close(code=4000, message=b"the screen's control changed hands"))


class _WSBuffer:
    """Bytes from a WebSocket, read in exact amounts (the browser's side of the handshake)."""

    def __init__(self, ws: web.WebSocketResponse):
        self.ws, self.buf = ws, b""

    async def read(self, n: int, timeout: float = 30) -> bytes:
        while len(self.buf) < n:
            msg = await asyncio.wait_for(self.ws.receive(), timeout)
            if msg.type != WSMsgType.BINARY:
                raise rfb.RfbError("the browser closed the connection during the handshake")
            self.buf += msg.data
        out, self.buf = self.buf[:n], self.buf[n:]
        return out


async def relay(request: web.Request, ws: web.WebSocketResponse, host: str, port: int, password: str | None,
                view_only: bool, lease: Lease | None, d, pump) -> None:
    """The browser's WebSocket (prepared) to the host's VNC server: wjtestd logs in to the
    server, then tells the browser it needs no password, then relays (pump: server.pump)."""
    try:
        reader, writer = await asyncio.wait_for(asyncio.open_connection(host, port), 5)
    except (TimeoutError, OSError) as e:
        await ws.close(code=4001, message=f"no VNC server at {host}:{port} ({e})".encode()[:120])
        return
    try:
        await rfb.server_login(reader, writer, password)
    except rfb.RfbError as e:
        writer.close()
        await ws.close(code=4002, message=str(e).encode()[:120])
        return
    # The browser's side: version, security (None), result; it sends ClientInit next, which
    # goes to the server as it is, and everything after.
    buf = _WSBuffer(ws)
    try:
        await ws.send_bytes(rfb.CLIENT_VERSION)
        version = await buf.read(12)
        if not version.startswith(b"RFB 003."):
            raise rfb.RfbError("not an RFB client")
        minor = int(version[8:11])
        if minor >= 7:
            await ws.send_bytes(rfb.CLIENT_SECURITY)
            if (await buf.read(1))[0] != rfb.NONE:
                raise rfb.RfbError("the browser chose a security type that wasn't offered")
            await ws.send_bytes(rfb.CLIENT_OK)
        else:                                   # 3.3: the server names the type, no result
            await ws.send_bytes(struct.pack(">I", rfb.NONE))
        consumed = version + (bytes([rfb.NONE]) if minor >= 7 else b"")
    except (TimeoutError, rfb.RfbError, ValueError):
        writer.close()
        await ws.close()
        return
    # What the browser sent beyond the handshake goes to the server (through the filter).
    await pump(ws, reader, writer, lease, d, view_only=view_only, prefeed=consumed, pending=buf.buf)
