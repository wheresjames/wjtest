"""wjtest's own guest checks (tests/guest/run.py), run on the host against a fake window
system: the runner's logic and report, without a VM. The real thing: wjtest test windows11."""

from __future__ import annotations

import importlib
import json
import socketserver
import sys
import threading
from http.server import BaseHTTPRequestHandler
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
AGENT = ROOT / "src" / "wjtest" / "agent"
GUEST = ROOT / "tests" / "guest"


@pytest.fixture
def run_module(monkeypatch):
    """A fresh import of run.py (and the agent's progress, which reads its URL at import, and report, which uses it)."""
    def load(url: str = ""):
        monkeypatch.setenv("WJTEST_PROGRESS_URL", url)
        monkeypatch.syspath_prepend(str(AGENT))
        monkeypatch.syspath_prepend(str(GUEST))
        for m in ("run", "progress", "report", "net"):
            sys.modules.pop(m, None)
        return importlib.import_module("run")
    yield load
    for m in ("run", "progress", "report", "net"):
        sys.modules.pop(m, None)


class FakeDriver:
    """Three windows on an 800x600 screen; each draws its own colour, title bars darker."""
    W, H, TB = 800, 600, 24

    def __init__(self, Rect, Image):
        self.Rect, self.Image = Rect, Image
        self.wins = {101: ["TB one", Rect(20, 20, 300, 200)], 102: ["TB two", Rect(350, 40, 300, 250)],
                     103: ["TB three", Rect(100, 300, 400, 220)]}
        self.active = 101
        self.full: dict[int, object] = {}
        self.maxed: dict[int, object] = {}
        self.pressed: list[tuple[int, str]] = []

    def describe(self):
        return "fake"

    def find_window(self, title):
        return next((w for w, (t, _) in self.wins.items() if t == title), 0)

    def active_window(self):
        return self.active

    def activate(self, wid):
        self.active = wid

    def title(self, wid):
        return self.wins[wid][0]

    def app(self, wid):
        return "fakeapp"

    def frame_rect(self, wid):
        return self.wins[wid][1]

    def client_rect(self, wid):
        f = self.frame_rect(wid)
        return self.Rect(f.x, f.y + self.TB, f.w, f.h - self.TB)

    def title_bar(self, wid):
        f = self.frame_rect(wid)
        return self.Rect(f.x, f.y, f.w, self.TB)

    def move(self, wid, x, y):
        f = self.wins[wid][1]
        self.wins[wid][1] = self.Rect(x, y, f.w, f.h)

    def resize(self, wid, w, h):
        f = self.wins[wid][1]
        self.wins[wid][1] = self.Rect(f.x, f.y, w, h)

    def states(self, wid):
        return ({"FULLSCREEN"} if wid in self.full else set()) | \
            ({"MAXIMIZED_VERT", "MAXIMIZED_HORZ"} if wid in self.maxed else set())

    def set_maximized(self, wid, on):        # a 30-pixel panel at the top
        if on and wid not in self.maxed:
            self.maxed[wid] = self.wins[wid][1]
            self.wins[wid][1] = self.Rect(0, 30, self.W, self.H - 30)
        elif not on and wid in self.maxed:
            self.wins[wid][1] = self.maxed.pop(wid)

    def click(self, x, y, button="left"):    # the topmost window there takes the focus
        for wid in sorted(self.wins, key=lambda w: w != self.active):
            f = self.frame_rect(wid)
            if f.x <= x < f.x + f.w and f.y <= y < f.y + f.h:
                self.active = wid
                self.pressed.append((wid, button))
                return

    def set_fullscreen(self, wid, on):
        if on and wid not in self.full:
            self.full[wid] = self.wins[wid][1]
            self.wins[wid][1] = self.Rect(0, 0, self.W, self.H)
        elif not on and wid in self.full:
            self.wins[wid][1] = self.full.pop(wid)

    def drag(self, x, y, dx, dy):
        for wid in sorted(self.wins, key=lambda w: w != self.active):
            tb = self.title_bar(wid)
            if tb.x <= x < tb.x + tb.w and tb.y <= y < tb.y + tb.h:
                f = self.frame_rect(wid)
                self.move(wid, f.x + dx, f.y + dy)
                return

    def park_pointer(self):
        pass

    def screenshot(self, region=None):
        px = bytearray(b"\x30\x30\x30" * (self.W * self.H))
        order = sorted(self.wins, key=lambda w: w == self.active)
        for wid in order:
            f = self.frame_rect(wid).intersect(self.Rect(0, 0, self.W, self.H))
            colour = bytes(((wid * 70) % 256, (wid * 130) % 256, (wid * 190) % 256))
            for y in range(f.y, f.y + f.h):
                c = bytes(v // 2 for v in colour) if y < f.y + self.TB else colour
                px[(y * self.W + f.x) * 3:(y * self.W + f.x + f.w) * 3] = c * f.w
        img = self.Image(self.W, self.H, bytes(px))
        return img.crop(region) if region else img


def fake(run):
    return FakeDriver(run.Rect, run.Image)


class FakeTestWindows:
    """testwindows for the fake: its toolkit window is window 104 of the driver's, and the
    buttons it notes are the clicks that landed in it."""
    WID = 104

    def __init__(self):
        self.driver = None

    def open(self, driver, specs, timeout=30.0):
        from types import SimpleNamespace
        self.driver = driver
        x, y, w, h = specs[0]["rect"]
        driver.wins[self.WID] = [specs[0]["title"], driver.Rect(x, y, w, h)]
        return [SimpleNamespace(wid=self.WID, title=specs[0]["title"], error="")]

    def clicks(self, w):
        return [b for wid, b in self.driver.pressed if wid == self.WID]

    def close(self, wins):
        self.driver.wins.pop(self.WID, None)


@pytest.fixture(autouse=True)
def fake_test_windows(monkeypatch):
    monkeypatch.setitem(sys.modules, "testwindows", FakeTestWindows())


ARGS = ["--windows", "TB one,TB two,TB three", "--wait", "1", "--target", "fake"]


def test_every_check_passes_on_a_well_behaved_window_system(tmp_path, run_module):
    run = run_module()
    rc = run.main(ARGS + ["--out", str(tmp_path)], driver=fake(run))
    res = json.loads((tmp_path / "results.json").read_text())["results"]
    got = {r["id"]: r["result"] for r in res}
    assert got == {**{c: "PASS" for c in run.ORDER}, "G8": "SKIP", "G9": "SKIP"}, res
    assert rc == 0
    # wjtest's results format, through the agent's report.py; wjtest makes the report from it.
    assert json.loads((tmp_path / "results.json").read_text())["format"] == "wjtest-results/1"
    assert not (tmp_path / "report.md").exists() and (tmp_path / "shots" / "G3-screen.png").stat().st_size > 100
    from wjtest.reporting import model
    checks = model.checks_section(tmp_path)
    assert checks["counts"] == {"PASS": 10, "FAIL": 0, "SKIP": 2, "ERROR": 0}
    assert ["Screenshot", "shots/G3-screen.png"] in [e for x in checks["results"] for e in x["evidence"]] or \
        any(e[1] == "shots/G3-screen.png" for x in checks["results"] for e in x["evidence"])


def test_a_click_that_lands_nowhere_and_a_maximize_that_does_nothing_fail(tmp_path, run_module):
    run = run_module()
    d = fake(run)
    d.click = lambda x, y, button="left": None
    d.set_maximized = lambda wid, on: None
    assert run.main(ARGS + ["--out", str(tmp_path), "--only", "G10,G11,G12"], driver=d) == 1
    res = {r["id"]: r for r in json.loads((tmp_path / "results.json").read_text())["results"]}
    assert res["G10"]["result"] == "FAIL" and res["G11"]["result"] == "FAIL" and res["G12"]["result"] == "FAIL"
    assert any("a right click" in x and "noted []" in x for x in res["G12"]["details"])
    assert any("focused: 'TB one'" in x for x in res["G11"]["details"])


def test_windows_put_back_after_the_moving_checks(tmp_path, run_module):
    run = run_module()
    d = fake(run)
    before = {w: f for w, (_, f) in d.wins.items()}
    run.main(ARGS + ["--out", str(tmp_path), "--only", "G5,G6,G7"], driver=d)
    assert {w: f for w, (_, f) in d.wins.items()} == before


def test_a_window_that_resizes_in_steps_lands_within_one(tmp_path, run_module):
    """A terminal resizes in character cells (X11's size hints): G5 asks for a size it can't
    have exactly, and takes one within a step; without size_step, 4 px is all it allows."""
    run = run_module()
    d = fake(run)
    plain_resize = d.resize

    def stepped(wid, w, h):
        plain_resize(wid, w - w % 6, h - h % 13)
    d.resize = stepped
    d.size_step = lambda wid: (6, 13)
    assert run.main(ARGS + ["--out", str(tmp_path), "--only", "G5"], driver=d) == 0
    del d.size_step
    assert run.main(ARGS + ["--out", str(tmp_path), "--only", "G5"], driver=d) == 1


def test_the_x11_drivers_frame_size_and_steps(monkeypatch):
    """frame_rect is the client plus the window manager's frame; resize sizes the whole window,
    leaving the client what the frame doesn't take (Openbox, as on a Raspberry Pi)."""
    monkeypatch.syspath_prepend(str(AGENT))
    sys.modules.pop("drivers.x11", None)
    from drivers import x11
    answers = {
        "xwininfo": "  Absolute upper-left X:  128\n  Absolute upper-left Y:  140\n  Width: 544\n  Height: 264\n",
        "_NET_FRAME_EXTENTS": "_NET_FRAME_EXTENTS(CARDINAL) = 1, 2, 28, 3\n",
        "WM_NORMAL_HINTS": "WM_NORMAL_HINTS(WM_SIZE_HINTS):\n\t\tprogram specified resize increment: 6 by 13\n",
    }
    ran = []

    def fake_run(*args, check=True, timeout=10):
        ran.append(args)
        return next((v for k, v in answers.items() if k in args or k == args[0]), "")
    monkeypatch.setattr(x11, "_run", fake_run)
    d = x11.X11Driver()
    f = d.frame_rect(0x1a)
    assert (f.x, f.y, f.w, f.h) == (127, 112, 547, 295)
    assert d.size_step(0x1a) == (6, 13)
    monkeypatch.setattr(x11.X11Driver, "_settle", lambda *a, **k: None)
    d.resize(0x1a, 484, 252)
    assert ("xdotool", "windowsize", str(0x1a), "481", "221") in ran
    ran.clear()
    d.resize(0x1a, 550, 295)  # the client would be 547 x 264: within a step of what it is
    assert not [a for a in ran if a[0] == "xdotool"]
    answers["WM_NORMAL_HINTS"] = "WM_NORMAL_HINTS(WM_SIZE_HINTS):\n\t\tprogram specified size: 10 by 10\n"
    assert d.size_step(0x1a) == (1, 1)


def test_the_x11_drivers_move_never_hangs_on_a_window_already_there(monkeypatch):
    """xdotool's --sync waited for a move that a window already in place never makes, and
    raised TimeoutExpired (Mutter): move() skips that, and otherwise waits a while for the
    window to land, or to stop where the window manager put it, without raising."""
    monkeypatch.syspath_prepend(str(AGENT))
    sys.modules.pop("drivers.x11", None)
    from drivers import x11
    clock = [0.0]
    monkeypatch.setattr(x11.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(x11.time, "sleep", lambda s: clock.__setitem__(0, clock[0] + s))
    where = {"x": 128, "y": 140}   # the client; the frame is 1 left and 28 above it
    honours = [True]
    ran = []

    def fake_run(*args, check=True, timeout=10):
        ran.append(args)
        if args[:2] == ("xdotool", "windowmove"):
            assert "--sync" not in args
            if honours[0]:
                where.update(x=int(args[3]) + 1, y=int(args[4]) + 28)
            return ""
        if args[0] == "xwininfo":
            return f"  Absolute upper-left X:  {where['x']}\n  Absolute upper-left Y:  {where['y']}\n  Width: 544\n  Height: 264\n"
        if "_NET_FRAME_EXTENTS" in args:
            return "_NET_FRAME_EXTENTS(CARDINAL) = 1, 2, 28, 3\n"
        return ""
    monkeypatch.setattr(x11, "_run", fake_run)
    d = x11.X11Driver()

    d.move(0x1a, 127, 112)          # already there: nothing to ask for, nothing to wait for
    assert not [a for a in ran if a[0] == "xdotool"] and clock[0] == 0
    d.move(0x1a, 300, 200)
    assert (d.frame_rect(0x1a).x, d.frame_rect(0x1a).y) == (300, 200) and clock[0] < 0.5
    honours[0] = False              # a window manager that won't (off screen): gives up, quietly
    clock[0] = 0.0
    d.move(0x1a, -5000, -5000)
    assert 2.0 <= clock[0] < 2.5


def test_without_geometry_the_checks_that_need_it_skip_and_the_rest_pass(tmp_path, run_module):
    """A window system that tells no client where windows are (labwc): G2 checks titles and
    apps, G3 a region of the screen, G7 fullscreen by the window's state and the screen; G5 and
    G6 skip with the driver's reason."""
    run = run_module()
    from report import Skip
    d = fake(run)
    d.geometry = False
    shown = {"on": True}
    real = {k: getattr(d, k) for k in ("frame_rect", "client_rect", "title_bar", "move", "resize")}

    def hidden(name):
        def f(*a):
            if shown["on"]:
                raise Skip("no geometry here")
            return real[name](*a)
        return f
    for k in real:
        setattr(d, k, hidden(k))
    shot = d.screenshot

    def screenshot(region=None):               # the fake draws from its own geometry
        shown["on"] = False
        try:
            return shot(region)
        finally:
            shown["on"] = True
    d.screenshot = screenshot
    assert run.main(ARGS + ["--out", str(tmp_path)], driver=d) == 0
    res = {r["id"]: r for r in json.loads((tmp_path / "results.json").read_text())["results"]}
    assert {k: r["result"] for k, r in res.items()} == {"G1": "PASS", "G2": "PASS", "G3": "PASS", "G4": "PASS",
                                                        "G5": "SKIP", "G6": "SKIP", "G7": "PASS", "G8": "SKIP",
                                                        "G9": "SKIP", "G10": "PASS", "G11": "SKIP",
                                                        "G12": "SKIP"}
    assert res["G5"]["details"] == ["no geometry here"]
    assert any("it says it's maximized" in x for x in res["G10"]["details"])
    assert any("it says it's fullscreen" in x for x in res["G7"]["details"])
    assert any("not told by this window system" in x for x in res["G2"]["details"])


def test_its_own_windows_open_one_at_a_time(tmp_path, run_module, monkeypatch):
    """labwc shows only one of two X11 windows mapped at once: each is waited for before the next."""
    run = run_module()
    order = []
    monkeypatch.setattr(run.subprocess, "Popen", lambda argv, **kw: order.append(("open", argv[2])) or object())
    monkeypatch.setattr(run, "os", type("os", (), {"name": "posix", "path": run.os.path, "makedirs": run.os.makedirs}))
    monkeypatch.setattr(run.sys, "platform", "linux")

    class D:
        def find_window(self, title):
            order.append(("seen", title))
            return 1
    run.open_windows(str(tmp_path), D())
    assert order == [("open", "wjtest xterm 1"), ("seen", "wjtest xterm 1"), ("open", "wjtest xterm 2"),
                     ("seen", "wjtest xterm 2")]


def test_a_driver_that_ignores_input_fails_the_drag(tmp_path, run_module):
    run = run_module()
    d = fake(run)
    d.drag = lambda *a: None
    assert run.main(ARGS + ["--out", str(tmp_path), "--only", "G6"], driver=d) == 1
    res = json.loads((tmp_path / "results.json").read_text())["results"]
    assert res[0]["result"] == "FAIL" and any("dragging" in x for x in res[0]["details"])


def test_a_missing_window_and_a_crash_are_reported(tmp_path, run_module):
    run = run_module()
    d = fake(run)
    d.app = lambda wid: (_ for _ in ()).throw(RuntimeError("boom"))
    rc = run.main(["--windows", "TB one,TB gone", "--wait", "0.2", "--out", str(tmp_path), "--only", "G2"], driver=d)
    r = json.loads((tmp_path / "results.json").read_text())["results"][0]
    assert rc == 1 and r["result"] == "ERROR" and "boom" in r["details"][-1]


def test_progress_goes_through_the_endpoint_and_back(tmp_path, run_module):
    """G8 against a stand-in for http://10.0.2.100/: what it posts is what it reads."""
    shown: dict = {}

    class H(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])) or b"{}")
            shown.clear()
            shown.update({**body, "by": "the guest"})
            self._reply()

        def do_GET(self):
            self._reply()

        def _reply(self):
            data = json.dumps(shown or None).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *a):
            pass

    srv = socketserver.TCPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        run = run_module(f"http://127.0.0.1:{srv.server_address[1]}/")
        assert run.main(ARGS + ["--out", str(tmp_path), "--only", "G8"], driver=fake(run)) == 0
    finally:
        srv.shutdown()
        srv.server_close()
    assert shown["progress"] == 100 and "1/1" in shown["status"]      # the run's last report


def test_the_project_file_names_what_exists():
    import tomllib
    data = tomllib.loads((ROOT / "wjtest.toml").read_text())
    assert (ROOT / data["checks"]["dir"] / "run.py").is_file()
    assert (ROOT / data["prepare"]["windows"]["script"]).is_file()
    assert data["targets"]["vms"] == ["windows11"]


def test_the_drivers_click_each_button(monkeypatch):
    """click(x, y, button): X11's buttons 1, 2 and 3; a name it doesn't know is an error, not a
    left click."""
    monkeypatch.syspath_prepend(str(AGENT))
    sys.modules.pop("drivers.x11", None)
    from drivers import x11
    ran = []
    monkeypatch.setattr(x11, "_run", lambda *a, **k: ran.append(a) or "")
    d = x11.X11Driver()
    for button, n in (("left", "1"), ("middle", "2"), ("right", "3")):
        ran.clear()
        d.click(5, 6, button)
        assert ran[-1] == ("xdotool", "click", n)
    with pytest.raises(ValueError, match="left, middle, right"):
        d.click(5, 6, "back")


def test_the_x11_drivers_drag_returns_once_the_window_manager_is_done(monkeypatch):
    """drag presses at (x, y), moves there by (dx, dy) in steps, releases, and only then waits
    DRAG_SETTLE before returning: the pointer stays where the drag ended while the window
    manager finishes the move or resize."""
    monkeypatch.syspath_prepend(str(AGENT))
    sys.modules.pop("drivers.x11", None)
    from drivers import x11
    events = []
    monkeypatch.setattr(x11, "_run", lambda *a, **k: events.append(a) or "")
    monkeypatch.setattr(x11.time, "sleep", lambda s: events.append(("sleep", s)))
    x11.X11Driver().drag(100, 50, 80, 40)
    xdo = [e for e in events if e[0] == "xdotool"]
    assert xdo[0] == ("xdotool", "mousemove", "100", "50") and xdo[1] == ("xdotool", "mousedown", "1")
    assert xdo[-2] == ("xdotool", "mousemove", "180", "90") and xdo[-1] == ("xdotool", "mouseup", "1")
    after = events[events.index(("xdotool", "mouseup", "1")) + 1:]
    assert after == [("sleep", x11.X11Driver.DRAG_SETTLE)] and x11.X11Driver.DRAG_SETTLE >= 0.3
