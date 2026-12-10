"""A small RFB (VNC) client: screenshots and input for screens wjtest reaches over VNC, macOS
guests through Virtualization.framework's server above all: their
installs are driven by typing into Setup Assistant.

    with RFB.connect("127.0.0.1", 59101, password="...") as v:
        v.screenshot().save_png("shot.png")
        v.type("tester\\n")
        v.key("cmd", "space")
        v.click(960, 600)

Security types: none, or VNC authentication (rfb.vnc_response). Encodings: Raw, with the
pseudo-encodings DesktopSize and ExtendedDesktopSize, which VZ's server wants announced (it drops
a client that doesn't). Standard library and cryptography only.
"""

from __future__ import annotations

import select
import socket
import struct
import time

from ..agent.image import Image
from ..daemon.rfb import vnc_response

# X11 keysyms for keys by name (RFB uses them); characters map to their own code points.
KEYSYMS = {
    "return": 0xFF0D, "enter": 0xFF0D, "tab": 0xFF09, "escape": 0xFF1B, "esc": 0xFF1B, "backspace": 0xFF08,
    "delete": 0xFFFF, "space": 0x20, "left": 0xFF51, "up": 0xFF52, "right": 0xFF53, "down": 0xFF54,
    "home": 0xFF50, "end": 0xFF57, "pageup": 0xFF55, "pagedown": 0xFF56,
    "shift": 0xFFE1, "ctrl": 0xFFE3, "control": 0xFFE3,
    # Virtualization.framework's server makes Alt_L macOS's Command key (measured: Alt-Space
    # opens Spotlight, Super-Space doesn't), and Meta_L its Option.
    "cmd": 0xFFE9, "command": 0xFFE9, "alt": 0xFFE7, "option": 0xFFE7, "meta": 0xFFE7, "super": 0xFFEB,
    **{f"f{n}": 0xFFBE + n - 1 for n in range(1, 13)},
}
# Characters that need Shift on a US keyboard: sent with it, as a person types them.
SHIFTED = set('~!@#$%^&*()_+{}|:"<>?ABCDEFGHIJKLMNOPQRSTUVWXYZ')


class RFBError(Exception):
    pass


class RFB:
    def __init__(self, sock: socket.socket):
        self.s = sock
        self.buf = b""
        self.width = self.height = 0
        self.name = ""
        self.fb: bytearray | None = None      # the screen as the client knows it (RGB)
        self.covered = 0

    # ---- connection -----------------------------------------------------------------------------
    @classmethod
    def connect(cls, host: str, port: int, *, password: str | None = None, timeout: float = 30) -> RFB:
        s = socket.create_connection((host, port), timeout=timeout)
        v = cls(s)
        v._handshake(password)
        return v

    @classmethod
    def connect_unix(cls, path: str, *, password: str | None = None, timeout: float = 30) -> RFB:
        s = socket.socket(socket.AF_UNIX)
        s.settimeout(timeout)
        s.connect(path)
        v = cls(s)
        v._handshake(password)
        return v

    def __enter__(self) -> RFB:
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def close(self) -> None:
        try:
            self.s.close()
        except OSError:
            pass

    def _recv(self, n: int) -> bytes:
        while len(self.buf) < n:
            chunk = self.s.recv(max(65536, n - len(self.buf)))
            if not chunk:
                raise RFBError("the VNC server closed the connection")
            self.buf += chunk
        out, self.buf = self.buf[:n], self.buf[n:]
        return out

    def _handshake(self, password: str | None) -> None:
        version = self._recv(12)
        if not version.startswith(b"RFB 003."):
            raise RFBError(f"not a VNC server ({version!r})")
        self.s.sendall(b"RFB 003.008\n")
        n = self._recv(1)[0]
        if n == 0:
            raise RFBError("refused: " + self._recv(struct.unpack(">I", self._recv(4))[0]).decode(errors="replace"))
        types = list(self._recv(n))
        if 1 in types and not password:
            self.s.sendall(b"\x01")
        elif 2 in types and password:
            self.s.sendall(b"\x02")
            self.s.sendall(vnc_response(password, self._recv(16)))
        else:
            raise RFBError(f"no usable security type ({types}; a password {'was' if password else 'was not'} given)")
        if struct.unpack(">I", self._recv(4))[0] != 0:
            raise RFBError("the VNC server refused the password")
        self.s.sendall(b"\x01")                                   # shared
        self.width, self.height = struct.unpack(">HH", self._recv(4))
        self._recv(16)
        self.name = self._recv(struct.unpack(">I", self._recv(4))[0]).decode(errors="replace")
        # 32 bpp, little-endian, true colour (blue in the low byte); Raw plus the size pseudo-encodings.
        self.s.sendall(struct.pack(">BxxxBBBBHHHBBBxxx", 0, 32, 24, 0, 1, 255, 255, 255, 16, 8, 0))
        encs = [0, -223, -308]
        self.s.sendall(struct.pack(">BxH", 2, len(encs)) + b"".join(struct.pack(">i", e) for e in encs))

    # ---- the screen ----------------------------------------------------------------------------
    # VZ's server answers the first full request, then only sends what changes (an unchanged
    # screen gets no reply, full request or not): the client keeps the screen and applies updates.
    def _waiting(self, timeout: float) -> bool:
        """A server message is (at least partly) here or arrives within `timeout`."""
        if self.buf:
            return True
        r, _, _ = select.select([self.s], [], [], timeout)
        return bool(r)

    def _message(self) -> None:
        t = self._recv(1)[0]
        if t == 2:                                                # Bell
            return
        if t == 3:                                                # ServerCutText
            self._recv(3)
            self._recv(struct.unpack(">I", self._recv(4))[0])
            return
        if t == 1:                                                # SetColourMapEntries
            self._recv(3)
            self._recv(6 * struct.unpack(">H", self._recv(2))[0])
            return
        if t != 0:
            raise RFBError(f"unexpected server message {t}")
        self._recv(1)
        for _ in range(struct.unpack(">H", self._recv(2))[0]):
            x, y, rw, rh, enc = struct.unpack(">HHHHi", self._recv(12))
            if enc in (-223, -308):                               # the screen's size changed
                if enc == -308:
                    self._recv(16 * self._recv(4)[0])
                if (rw, rh) != (self.width, self.height):
                    self.width, self.height = rw, rh
                    self.fb = bytearray(rw * rh * 3)
                    self.covered = 0
                continue
            if enc != 0:
                raise RFBError(f"encoding {enc} (asked for Raw only)")
            data = self._recv(rw * rh * 4)
            w = self.width
            for row in range(rh):
                line = data[row * rw * 4:(row + 1) * rw * 4]
                o = ((y + row) * w + x) * 3
                rgb = bytearray(rw * 3)
                rgb[0::3], rgb[1::3], rgb[2::3] = line[2::4], line[1::4], line[0::4]
                self.fb[o:o + rw * 3] = rgb
            self.covered += rw * rh

    def screenshot(self, timeout: float = 30, quiet: float = 0.5, ask_again: float = 2) -> Image:
        """The whole screen as it is now (RGB): the first time in full, after that with what
        changed since (whatever arrives until `quiet` seconds pass without a message). The first
        full request is made again every `ask_again` quiet seconds: TightVNC on Windows ignores
        one sent right after the handshake (a Windows node's screen)."""
        if self.fb is None:
            self.fb = bytearray(self.width * self.height * 3)
            self.covered = 0
            full = struct.pack(">BBHHHH", 3, 0, 0, 0, self.width, self.height)
            self.s.sendall(full)
            deadline = time.time() + timeout
            while self.covered < self.width * self.height:
                left = deadline - time.time()
                if left <= 0:
                    self.fb = None
                    raise RFBError("no full screen from the VNC server in time")
                if not self._waiting(min(ask_again, left)):
                    if self.covered == 0:
                        self.s.sendall(full)
                    continue
                self._message()
        else:
            self.s.sendall(struct.pack(">BBHHHH", 3, 1, 0, 0, self.width, self.height))
        while self._waiting(quiet):
            self._message()
        return Image(self.width, self.height, bytes(self.fb))

    # ---- input -----------------------------------------------------------------------------------
    def _keysym(self, k: str) -> int:
        if k.lower() in KEYSYMS:
            return KEYSYMS[k.lower()]
        if len(k) == 1:
            return ord(k)
        raise RFBError(f"unknown key {k!r}")

    def _key_event(self, sym: int, down: bool) -> None:
        self.s.sendall(struct.pack(">BBxxI", 4, 1 if down else 0, sym))

    def key(self, *keys: str, hold: float = 0.05) -> None:
        """A key or a combination, pressed and released: key("cmd", "space"), key("return")."""
        syms = [self._keysym(k) for k in keys]
        for s in syms:
            self._key_event(s, True)
            time.sleep(0.02)
        time.sleep(hold)
        for s in reversed(syms):
            self._key_event(s, False)
            time.sleep(0.02)

    def type(self, text: str, delay: float = 0.012) -> None:
        """Text as typed on a US keyboard ("\\n" is Return, "\\t" Tab), about 40 characters a
        second (a recipe types a whole script: a thousand characters and more)."""
        for ch in text:
            # Past Latin-1, X's keysym for a character is 0x01000000 + its code point.
            sym = KEYSYMS["return"] if ch == "\n" else KEYSYMS["tab"] if ch == "\t" else \
                ord(ch) if ord(ch) < 0x100 else 0x01000000 | ord(ch)
            shift = ch in SHIFTED
            if shift:
                self._key_event(KEYSYMS["shift"], True)
                time.sleep(0.006)
            self._key_event(sym, True)
            time.sleep(0.006)
            self._key_event(sym, False)
            if shift:
                time.sleep(0.004)
                self._key_event(KEYSYMS["shift"], False)
            time.sleep(delay)

    def move(self, x: int, y: int) -> None:
        self.s.sendall(struct.pack(">BBHH", 5, 0, x, y))

    def click(self, x: int, y: int, button: int = 1) -> None:
        """Moves there (from a pixel off, so the guest sees the pointer arrive), then a press
        long enough for macOS to take as a click."""
        mask = 1 << (button - 1)
        self.move(max(0, x - 1), max(0, y - 1))
        time.sleep(0.1)
        self.move(x, y)
        time.sleep(0.25)
        self.s.sendall(struct.pack(">BBHH", 5, mask, x, y))
        time.sleep(0.15)
        self.s.sendall(struct.pack(">BBHH", 5, 0, x, y))
        time.sleep(0.1)
