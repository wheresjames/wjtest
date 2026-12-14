"""A small Wayland client in plain Python (the agent uses only the standard library): enough of
the wire protocol to see and act on a wlroots compositor's windows (labwc, sway, Wayfire) the
way a taskbar does, and to move and press a virtual pointer.

- zwlr_foreign_toplevel_manager_v1: every window's title, app_id and state (maximized,
  minimized, activated, fullscreen); activate, set and unset fullscreen, minimize, close.
  Each window is a protocol object; its object id is the window's id for the agent.
- zwlr_virtual_pointer_manager_v1: absolute motion and button presses, so a drag is real
  input the compositor handles like a mouse's.

No client is told where a window is or how big (the compositor keeps that to itself): see
drivers/labwc.py. The wire format is the protocol's: each message is the sender's object id
(u32), then size << 16 | opcode (u32), then the arguments, 4-byte aligned, in host byte order.
"""

from __future__ import annotations

import os
import select
import socket
import struct
import time
from dataclasses import dataclass, field

# Object ids the server creates (a new toplevel announced in an event) start here.
SERVER_IDS = 0xFF000000

# zwlr_foreign_toplevel_handle_v1's state values.
MAXIMIZED, MINIMIZED, ACTIVATED, FULLSCREEN = 0, 1, 2, 3
STATE_NAMES = {MAXIMIZED: "MAXIMIZED", MINIMIZED: "HIDDEN", ACTIVATED: "FOCUSED", FULLSCREEN: "FULLSCREEN"}

BTN_LEFT = 0x110


class WaylandError(RuntimeError):
    pass


def _string(s: str) -> bytes:
    b = s.encode() + b"\0"
    return struct.pack("=I", len(b)) + b + b"\0" * (-len(b) % 4)


@dataclass
class Toplevel:
    id: int
    title: str = ""
    app_id: str = ""
    states: set = field(default_factory=set)
    closed: bool = False
    done: bool = False          # its first `done`: title and states have all arrived


class Client:
    """One connection to the compositor ($XDG_RUNTIME_DIR/$WAYLAND_DISPLAY)."""

    def __init__(self, display: str | None = None):
        name = display or os.environ.get("WAYLAND_DISPLAY") or "wayland-0"
        path = name if name.startswith("/") else os.path.join(os.environ.get("XDG_RUNTIME_DIR", ""), name)
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            self.sock.connect(path)
        except OSError as e:
            raise WaylandError(f"no Wayland compositor at {path} ({e})") from None
        self.buf = b""
        self.next_id = 2                     # 1 is wl_display
        self.handlers: dict[int, object] = {}
        self.globals: dict[str, tuple[int, int]] = {}   # interface -> (name, version)
        self.toplevels: dict[int, Toplevel] = {}
        self.callbacks: set[int] = set()
        self.registry = self.new_id(self._on_registry)
        self.send(1, 1, struct.pack("=I", self.registry))          # wl_display.get_registry
        self.roundtrip()
        self.seat = self.bind("wl_seat", 1, lambda *a: None)
        self.manager = 0
        if "zwlr_foreign_toplevel_manager_v1" in self.globals:
            self.manager = self.bind("zwlr_foreign_toplevel_manager_v1", 3, self._on_manager)
            self.roundtrip()
            self.roundtrip()                 # each toplevel's events, after its announcement
        self.pointer = 0

    # ---- the wire ------------------------------------------------------------------------

    def new_id(self, handler) -> int:
        oid = self.next_id
        self.next_id += 1
        self.handlers[oid] = handler
        return oid

    def send(self, obj: int, opcode: int, args: bytes = b"") -> None:
        self.sock.sendall(struct.pack("=II", obj, (8 + len(args)) << 16 | opcode) + args)

    def bind(self, interface: str, version: int, handler) -> int:
        if interface not in self.globals:
            raise WaylandError(f"the compositor doesn't offer {interface}")
        name, have = self.globals[interface]
        oid = self.new_id(handler)
        self.send(self.registry, 0, struct.pack("=I", name) + _string(interface)
                  + struct.pack("=II", min(version, have), oid))          # wl_registry.bind
        return oid

    def _read(self, timeout: float) -> bool:
        r, _, _ = select.select([self.sock], [], [], timeout)
        if not r:
            return False
        data = self.sock.recv(65536)
        if not data:
            raise WaylandError("the compositor closed the connection")
        self.buf += data
        while len(self.buf) >= 8:
            obj, word = struct.unpack_from("=II", self.buf)
            size, opcode = word >> 16, word & 0xFFFF
            if len(self.buf) < size:
                break
            body, self.buf = self.buf[8:size], self.buf[size:]
            self._dispatch(obj, opcode, body)
        return True

    def _dispatch(self, obj: int, opcode: int, body: bytes) -> None:
        if obj == 1:                                                    # wl_display
            if opcode == 0:
                oid, code = struct.unpack_from("=II", body)
                raise WaylandError(f"protocol error on object {oid} (code {code}): {_read_string(body, 8)[0]}")
            return
        h = self.handlers.get(obj)
        if obj in self.callbacks and opcode == 0:                       # wl_callback.done
            self.callbacks.discard(obj)
        elif h:
            h(obj, opcode, body)

    def roundtrip(self, timeout: float = 5.0) -> None:
        """Everything the compositor had to say up to now has arrived (wl_display.sync)."""
        cb = self.new_id(None)
        self.callbacks.add(cb)
        self.send(1, 0, struct.pack("=I", cb))
        end = time.monotonic() + timeout
        while cb in self.callbacks:
            left = end - time.monotonic()
            if left <= 0:
                raise WaylandError("the compositor didn't answer")
            self._read(left)

    # ---- events ----------------------------------------------------------------------------

    def _on_registry(self, obj, opcode, body):
        if opcode == 0:                                                 # global
            name = struct.unpack_from("=I", body)[0]
            iface, off = _read_string(body, 4)
            self.globals[iface] = (name, struct.unpack_from("=I", body, off)[0])

    def _on_manager(self, obj, opcode, body):
        if opcode == 0:                                                 # toplevel(new_id)
            tid = struct.unpack_from("=I", body)[0]
            self.toplevels[tid] = Toplevel(tid)
            self.handlers[tid] = self._on_toplevel

    def _on_toplevel(self, obj, opcode, body):
        t = self.toplevels.get(obj)
        if t is None:
            return
        if opcode == 0:
            t.title = _read_string(body, 0)[0]
        elif opcode == 1:
            t.app_id = _read_string(body, 0)[0]
        elif opcode == 4:                                               # state(array of u32)
            n = struct.unpack_from("=I", body)[0]
            t.states = set(struct.unpack_from(f"={n // 4}I", body, 4))
        elif opcode == 5:
            t.done = True
        elif opcode == 6:                                               # closed
            t.closed = True
            self.send(obj, 7)                                           # destroy
            self.toplevels.pop(obj, None)

    # ---- windows ---------------------------------------------------------------------------

    def refresh(self) -> list[Toplevel]:
        """The windows as they are now (new ones, titles and states changed meanwhile)."""
        if not self.manager:
            raise WaylandError("the compositor doesn't offer zwlr_foreign_toplevel_manager_v1 "
                               "(no window list for clients)")
        while self._read(0):
            pass
        self.roundtrip()
        return [t for t in self.toplevels.values() if t.done and not t.closed]

    def activate(self, tid: int) -> None:
        self.send(tid, 4, struct.pack("=I", self.seat))
        self.roundtrip()

    def set_maximized(self, tid: int, on: bool) -> None:
        self.send(tid, 0) if on else self.send(tid, 1)                       # set_maximized; unset
        self.roundtrip()

    def set_fullscreen(self, tid: int, on: bool) -> None:
        self.send(tid, 8, struct.pack("=I", 0)) if on else self.send(tid, 9)   # any output; unset
        self.roundtrip()

    def close(self, tid: int) -> None:
        self.send(tid, 5)
        self.roundtrip()

    # ---- the pointer -----------------------------------------------------------------------

    def _pointer(self) -> int:
        if not self.pointer:
            mgr = self.bind("zwlr_virtual_pointer_manager_v1", 1, lambda *a: None)
            self.pointer = self.new_id(lambda *a: None)
            self.send(mgr, 0, struct.pack("=II", self.seat, self.pointer))   # create_virtual_pointer
            self.roundtrip()
        return self.pointer

    @staticmethod
    def _ms() -> int:
        return int(time.monotonic() * 1000) & 0xFFFFFFFF

    def move_to(self, x: int, y: int, width: int, height: int) -> None:
        """The pointer to (x, y) of a width x height screen (the whole output layout)."""
        p = self._pointer()
        x, y = max(0, min(x, width - 1)), max(0, min(y, height - 1))
        self.send(p, 1, struct.pack("=IIIII", self._ms(), x, y, width, height))   # motion_absolute
        self.send(p, 4)                                                            # frame
        self.roundtrip()

    def button(self, pressed: bool, button: int = BTN_LEFT) -> None:
        p = self._pointer()
        self.send(p, 2, struct.pack("=III", self._ms(), button, 1 if pressed else 0))
        self.send(p, 4)
        self.roundtrip()


def _read_string(body: bytes, off: int) -> tuple[str, int]:
    n = struct.unpack_from("=I", body, off)[0]
    s = body[off + 4:off + 4 + max(0, n - 1)].decode(errors="replace")
    return s, off + 4 + n + (-n % 4)
