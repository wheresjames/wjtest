"""The agent's Wayland client (agent/wayland.py) and the labwc driver (agent/drivers/labwc.py),
against a fake compositor speaking the wire protocol on a Unix socket: the window list, focus,
fullscreen on and off, closing, the virtual pointer. The real thing: a Raspberry Pi's labwc
."""

from __future__ import annotations

import socket
import struct
import sys
import threading
from pathlib import Path

import pytest

AGENT = Path(__file__).resolve().parents[1] / "src" / "wjtest" / "agent"


def _s(text: str) -> bytes:
    b = text.encode() + b"\0"
    return struct.pack("=I", len(b)) + b + b"\0" * (-len(b) % 4)


def _str_at(body: bytes, off: int) -> tuple[str, int]:
    n = struct.unpack_from("=I", body, off)[0]
    return body[off + 4:off + 3 + n].decode(), off + 4 + n + (-n % 4)


class FakeCompositor:
    """Just enough of a wlroots compositor: wl_registry, wl_callback, wl_seat, the foreign
    toplevel manager (windows, their states) and a virtual pointer that records what it got."""
    GLOBALS = [(1, "wl_seat", 7), (2, "zwlr_foreign_toplevel_manager_v1", 3),
               (3, "zwlr_virtual_pointer_manager_v1", 2)]

    def __init__(self, path: Path, windows: list[tuple[str, str]]):
        self.srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.srv.bind(str(path))
        self.srv.listen()
        self.windows = {0xFF000000 + i: {"title": t, "app": a, "states": set()} for i, (t, a) in enumerate(windows)}
        self.kinds: dict[int, str] = {}       # client object id -> what it is
        self.pointer: list[tuple] = []
        self.conns: list[socket.socket] = []
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        while True:
            try:
                c, _ = self.srv.accept()
            except OSError:
                return
            self.conns.append(c)
            threading.Thread(target=self._client, args=(c,), daemon=True).start()

    @staticmethod
    def _send(c, obj, op, body=b""):
        c.sendall(struct.pack("=II", obj, (8 + len(body)) << 16 | op) + body)

    def _window_events(self, c, wid):
        w = self.windows[wid]
        st = b"".join(struct.pack("=I", s) for s in sorted(w["states"]))
        self._send(c, wid, 0, _s(w["title"]))
        self._send(c, wid, 1, _s(w["app"]))
        self._send(c, wid, 4, struct.pack("=I", len(st)) + st)
        self._send(c, wid, 5)

    def _client(self, c):
        buf = b""
        kinds: dict[int, str] = {}
        while True:
            data = c.recv(65536)
            if not data:
                return
            buf += data
            while len(buf) >= 8:
                obj, word = struct.unpack_from("=II", buf)
                size, op = word >> 16, word & 0xFFFF
                if len(buf) < size:
                    break
                body, buf = buf[8:size], buf[size:]
                self._request(c, kinds, obj, op, body)

    def _request(self, c, kinds, obj, op, body):
        if obj == 1 and op == 1:                                   # get_registry
            reg = struct.unpack("=I", body)[0]
            kinds[reg] = "registry"
            for name, iface, ver in self.GLOBALS:
                self._send(c, reg, 0, struct.pack("=I", name) + _s(iface) + struct.pack("=I", ver))
        elif obj == 1 and op == 0:                                 # sync
            self._send(c, struct.unpack("=I", body)[0], 0, struct.pack("=I", 0))
        elif kinds.get(obj) == "registry" and op == 0:             # bind
            name = struct.unpack_from("=I", body)[0]
            iface, off = _str_at(body, 4)
            _ver, oid = struct.unpack_from("=II", body, off)
            kinds[oid] = iface
            if iface == "zwlr_foreign_toplevel_manager_v1":
                for wid in self.windows:
                    self._send(c, oid, 0, struct.pack("=I", wid))
                    self._window_events(c, wid)
        elif kinds.get(obj) == "zwlr_virtual_pointer_manager_v1" and op == 0:
            kinds[struct.unpack_from("=II", body)[1]] = "pointer"
        elif kinds.get(obj) == "pointer":
            self.pointer.append((op, *struct.unpack(f"={len(body) // 4}I", body)))
        elif obj in self.windows:
            w = self.windows[obj]
            if op == 4:                                            # activate
                for x in self.windows.values():
                    x["states"].discard(2)
                w["states"].add(2)
                for wid in self.windows:
                    self._window_events(c, wid)
                return
            if op in (8, 9):                                       # set / unset fullscreen
                (w["states"].add if op == 8 else w["states"].discard)(3)
            elif op == 5:                                          # close
                self._send(c, obj, 6)
                return
            self._window_events(c, obj)

    def close(self):
        self.srv.close()
        for c in self.conns:
            c.close()


@pytest.fixture
def compositor(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-9")
    monkeypatch.setenv("XDG_CURRENT_DESKTOP", "labwc:wlroots")
    monkeypatch.syspath_prepend(str(AGENT))
    for m in ("wayland", "drivers.labwc"):
        sys.modules.pop(m, None)
    fc = FakeCompositor(tmp_path / "wayland-9", [("wjtest xterm 1", "XTerm"), ("wjtest xterm 2", "XTerm")])
    yield fc
    fc.close()


def test_windows_focus_and_fullscreen(compositor):
    from drivers.labwc import LabwcDriver
    d = LabwcDriver()
    assert d.describe() == "Wayland, window manager: labwc"
    a, b = d.find_window("wjtest xterm 1"), d.find_window("wjtest xterm 2")
    assert a and b and a != b and d.find_window("nope") == 0
    assert (d.title(a), d.app(a)) == ("wjtest xterm 1", "XTerm") and sorted(d.clients()) == sorted([a, b])
    d.activate(b)
    assert d.active_window() == b and d.states(b) == {"FOCUSED"}
    d.activate(a)
    assert d.active_window() == a and "FOCUSED" not in d.states(b)
    d.set_fullscreen(a, True)
    assert "FULLSCREEN" in d.states(a)
    d.set_fullscreen(a, False)                        # what wlrctl can't do
    assert "FULLSCREEN" not in d.states(a)
    d.close(b)
    assert d.find_window("wjtest xterm 2") == 0 and d.clients() == [a]


def test_geometry_is_a_skip_with_its_reason(compositor):
    from drivers.labwc import NO_GEOMETRY, LabwcDriver
    from report import Skip
    d = LabwcDriver()
    assert d.geometry is False
    for call in (lambda: d.frame_rect(1), lambda: d.client_rect(1), lambda: d.title_bar(1),
                 lambda: d.move(1, 0, 0), lambda: d.resize(1, 9, 9)):
        with pytest.raises(Skip, match="labwc doesn't tell"):
            call()
    assert "no IPC" in NO_GEOMETRY


def test_a_drag_presses_moves_and_releases(compositor, monkeypatch):
    from drivers.labwc import LabwcDriver
    d = LabwcDriver()
    monkeypatch.setattr(d, "screen_size", lambda: (800, 480))
    monkeypatch.setattr("time.sleep", lambda s: None)
    d.drag(100, 50, 80, 40)
    d.wl.roundtrip()
    moves = [p[2:4] for p in compositor.pointer if p[0] == 1]        # motion_absolute: x, y
    buttons = [p[2:4] for p in compositor.pointer if p[0] == 2]      # button, state
    assert moves[0] == (100, 50) and moves[-1] == (180, 90) and len(moves) == 9
    assert buttons == [(0x110, 1), (0x110, 0)]
    assert all(p[4:] == (800, 480) for p in compositor.pointer if p[0] == 1)   # the screen's extent
    assert sum(1 for p in compositor.pointer if p[0] == 4) == len(moves) + len(buttons)   # a frame each


def test_no_compositor_says_so(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-none")
    monkeypatch.syspath_prepend(str(AGENT))
    sys.modules.pop("wayland", None)
    import wayland
    with pytest.raises(wayland.WaylandError, match="no Wayland compositor"):
        wayland.Client()
