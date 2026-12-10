"""View-only VNC, enforced by the daemon.

Anyone on the node may watch an instance; only the lease's holder (or whoever the holder
pairs with) may give it input. A viewer's browser could send input anyway, so the daemon
reads the client's side of the RFB stream and drops key, pointer, clipboard and resize
messages before they reach QEMU. A message it doesn't know ends the connection: it fails
closed rather than pass something it can't measure.

Client to server (RFC 6143): ProtocolVersion (12 bytes); with 3.7 and 3.8 the security
type chosen (1 byte) and, for VNC authentication, the 16-byte response; ClientInit (1 byte);
then messages, each starting with its type.
"""

from __future__ import annotations

import struct


class RfbError(Exception):
    pass


# Messages a viewer may send: type -> fixed size, or None (sized by _size()).
PASS = {0: 20, 2: None, 3: 10, 150: 10, 248: None}
# Input: dropped for viewers.
DROP = {4: 8, 5: 6, 6: None, 251: None, 255: None}


class ViewOnly:
    """feed(client bytes) -> the bytes to pass to the server."""

    def __init__(self):
        self.buf = b""
        self.stage = "version"
        self.minor = 8

    def feed(self, data: bytes) -> bytes:
        self.buf += data
        out = bytearray()
        while True:
            n = self._next()
            if n is None:
                break
            size, keep = n
            if keep:
                out += self.buf[:size]
            self.buf = self.buf[size:]
        return bytes(out)

    def _next(self) -> tuple[int, bool] | None:
        b = self.buf
        if self.stage == "version":
            if len(b) < 12:
                return None
            if not b.startswith(b"RFB 003."):
                raise RfbError("not an RFB client")
            try:
                self.minor = int(b[8:11])
            except ValueError:
                raise RfbError("bad RFB version") from None
            self.stage = "security" if self.minor >= 7 else "init"
            return 12, True
        if self.stage == "security":
            if len(b) < 1:
                return None
            if b[0] == 1:          # None
                self.stage = "init"
            elif b[0] == 2:        # VNC authentication: a 16-byte response follows
                self.stage = "auth"
            else:
                raise RfbError(f"security type {b[0]} not relayed")
            return 1, True
        if self.stage == "auth":
            if len(b) < 16:
                return None
            self.stage = "init"
            return 16, True
        if self.stage == "init":
            if len(b) < 1:
                return None
            self.stage = "messages"
            return 1, True
        if not b:
            return None
        kind = b[0]
        if kind in PASS:
            size = PASS[kind] or self._size(kind)
            if size is None or len(b) < size:
                return None
            return size, True
        if kind in DROP:
            size = DROP[kind] or self._size(kind)
            if size is None or len(b) < size:
                return None
            return size, False
        raise RfbError(f"unknown RFB message {kind}")

    def _size(self, kind: int) -> int | None:
        b = self.buf
        if kind == 2:              # SetEncodings: 4 + 4n
            if len(b) < 4:
                return None
            return 4 + 4 * struct.unpack(">H", b[2:4])[0]
        if kind == 6:              # ClientCutText: 8 + length (negative: extended clipboard)
            if len(b) < 8:
                return None
            return 8 + abs(struct.unpack(">i", b[4:8])[0])
        if kind == 248:            # ClientFence: 9 + payload
            if len(b) < 9:
                return None
            return 9 + b[8]
        if kind == 251:            # SetDesktopSize: 8 + 16 per screen
            if len(b) < 8:
                return None
            return 8 + 16 * b[6]
        if kind == 255:            # QEMU: extended key event, audio
            if len(b) < 2:
                return None
            sub = b[1]
            if sub == 0:
                return 12
            if sub == 1:
                if len(b) < 4:
                    return None
                op = struct.unpack(">H", b[2:4])[0]
                if op in (0, 1):
                    return 4
                if op == 2:
                    return 10
                raise RfbError(f"unknown QEMU audio operation {op}")
            raise RfbError(f"unknown QEMU message {sub}")
        raise RfbError(f"unknown RFB message {kind}")


# ---- logging in to a host's VNC server (the node's own screen) ------------
#
# wjtestd connects to the host's VNC server (macOS Screen Sharing, wayvnc, x11vnc) and logs in
# itself, with the password only it knows; the browser then gets a connection that needs no
# password (it is authenticated already: the UI's token, or mutual TLS through a node).

NONE, VNC_AUTH = 1, 2


def vnc_response(password: str, challenge: bytes) -> bytes:
    """VNC authentication: the 16-byte challenge encrypted with DES, keyed by the password's
    first 8 bytes with each byte's bits reversed (RFC 6143 §7.2.2)."""
    return _des(password.encode()[:8].ljust(8, b"\0"), challenge)


# The fixed key VNC viewers' password files are obfuscated with (vncpasswd -f, TigerVNC's and
# TightVNC's -passwd FILE).
PASSWD_FILE_KEY = bytes([23, 82, 107, 6, 35, 78, 88, 7])


def passwd_file(password: str) -> bytes:
    """A VNC password file's 8 bytes, as vncpasswd -f writes them: for a viewer's -passwd."""
    return _des(PASSWD_FILE_KEY, password.encode()[:8].ljust(8, b"\0"))


def _des(key8: bytes, data: bytes) -> bytes:
    """DES in ECB with VNC's key convention (each key byte's bits reversed, as d3des does)."""
    import warnings
    from cryptography.hazmat.primitives.ciphers import Cipher, modes
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        try:
            from cryptography.hazmat.decrepit.ciphers.algorithms import TripleDES
        except ImportError:                  # cryptography < 43
            from cryptography.hazmat.primitives.ciphers.algorithms import TripleDES
        key = bytes(int(f"{b:08b}"[::-1], 2) for b in key8)
        enc = Cipher(TripleDES(key), modes.ECB()).encryptor()   # one 8-byte key: plain DES
        return enc.update(data) + enc.finalize()


SECURITY_NAMES = {5: "RA2", 6: "RA2ne", 16: "Tight", 18: "TLS", 19: "VeNCrypt", 30: "Apple's (ARD)",
                  129: "RSA-AES (wayvnc, RealVNC)"}


def no_login(types: list[int]) -> str:
    """Why wjtest can't log in to a server offering only `types`, and what to change there."""
    names = ", ".join(SECURITY_NAMES.get(t, str(t)) for t in types)
    hint = ("on macOS: System Settings › Sharing › Screen Sharing › \"VNC viewers may control screen with password\""
            if 30 in types else
            "an X11 desktop: x11vnc with a password instead (wjtest screen password); a Wayland one: wayvnc with "
            "enable_auth=false and address=127.0.0.1 in /etc/wayvnc/config (only wjtestd reaches it then)"
            if 129 in types or 19 in types else
            "give it a VNC password (wjtest screen password), or no password on 127.0.0.1 only")
    return f"the VNC server offers no login wjtest can do ({names}; it needs none, or a VNC password): {hint}"


async def server_login(reader, writer, password: str | None) -> str:
    """Logs in to a VNC server on (reader, writer), asyncio streams, up to and excluding
    ClientInit (which the browser sends). No password needed when the server offers that;
    else VNC authentication. Returns the server's version line. RfbError says why not."""
    import asyncio
    try:
        version = await asyncio.wait_for(reader.readexactly(12), 10)
        if not version.startswith(b"RFB 003."):
            raise RfbError("not a VNC server")
        writer.write(b"RFB 003.008\n")
        await writer.drain()
        n = (await reader.readexactly(1))[0]
        if n == 0:
            size = struct.unpack(">I", await reader.readexactly(4))[0]
            raise RfbError("the VNC server refused: " + (await reader.readexactly(size)).decode(errors="replace"))
        types = list(await reader.readexactly(n))
        if NONE in types:
            writer.write(bytes([NONE]))
        elif VNC_AUTH in types and password:
            writer.write(bytes([VNC_AUTH]))
            challenge = await reader.readexactly(16)
            writer.write(vnc_response(password, challenge))
        elif VNC_AUTH in types:
            raise RfbError("the VNC server wants a password and none is set (wjtest screen password)")
        else:
            raise RfbError(no_login(types))
        await writer.drain()
        result = struct.unpack(">I", await reader.readexactly(4))[0]
        if result != 0:
            reason = ""
            try:
                size = struct.unpack(">I", await asyncio.wait_for(reader.readexactly(4), 2))[0]
                reason = (await reader.readexactly(size)).decode(errors="replace")
            except (TimeoutError, asyncio.IncompleteReadError, struct.error):
                pass
            raise RfbError("the VNC server refused the password" + (f": {reason}" if reason else ""))
        return version.decode(errors="replace").strip()
    except asyncio.IncompleteReadError:
        raise RfbError("the VNC server closed the connection during login") from None
    except TimeoutError:
        raise RfbError("the VNC server didn't answer") from None


# What the browser is told: version 3.8, one security type (None), and that it succeeded.
CLIENT_VERSION = b"RFB 003.008\n"
CLIENT_SECURITY = bytes([1, NONE])
CLIENT_OK = struct.pack(">I", 0)
