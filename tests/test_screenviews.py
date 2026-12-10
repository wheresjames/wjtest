"""Parts of screens and smaller pictures (screencmds), comparing pictures, the agents' screen
record (daemon/agentlog.py), finding things on screens (cli/elements.py), and what a failed run
says about why (run/reports.py)."""

import pytest

from wjtest import ui
from wjtest.agent.image import Image
from wjtest.cli import elements, screencmds
from wjtest.daemon import agentlog
from wjtest.run import core, reports


def picture(w, h):
    return Image(w, h, bytes((x * 7 + y * 3) % 256 for y in range(h) for x in range(w) for _ in range(3)))


def test_part_of_a_screen_smaller():
    img = picture(400, 300)
    assert screencmds.parse_view() is None
    v = screencmds.parse_view("10,20,200,100", "0.5")
    pic, info = screencmds.shape(img, v)
    assert (pic.width, pic.height) == (100, 50) and info == {"region": [10, 20, 200, 100], "scale": 0.5, "screen": [400, 300]}
    assert screencmds.to_screen(50, 25, info) == (110, 70)
    pic, info = screencmds.shape(img, screencmds.parse_view(max_size="100"))
    assert (pic.width, pic.height) == (100, 75) and info["scale"] == 0.25
    pic, info = screencmds.shape(img, screencmds.parse_view(max_size="1000"))      # never larger
    assert pic is img and info["scale"] == 1.0
    assert screencmds.screen_point(10, 10, {"max_size": 100.0}, (400, 300)) == (40, 40)
    for bad in (("1,2,3",), ("1,2,0,4",), ("", "2"), ("", "", "10")):
        with pytest.raises(ui.Fatal):
            screencmds.parse_view(*bad)
    with pytest.raises(ui.Fatal):
        screencmds.shape(img, {"region": [500, 500, 10, 10]})


def test_comparing_pictures(tmp_path):
    a = picture(100, 60)
    d = bytearray(a.data)
    for y in range(40, 45):
        d[(y * 100 + 70) * 3:(y * 100 + 90) * 3] = b"\x00" * 60
    r = screencmds.compare(a.png(), Image(100, 60, bytes(d)).png(), tmp_path / "diff.png")
    assert not r["same"] and r["regions"] == [{"x": 64, "y": 32, "width": 32, "height": 16}]
    assert Image.from_png((tmp_path / "diff.png").read_bytes()).width == 100
    assert screencmds.compare(a.png(), a.png())["same"]
    assert "different sizes" in screencmds.compare(a.png(), picture(10, 10).png())["error"]


def test_what_agents_did_on_screens(tmp_path, monkeypatch):
    now = [1000.0]
    log = agentlog.AgentLog(tmp_path, clock=lambda: now[0])
    seen = []
    log.on_change = lambda agent, e: seen.append(e["kind"])
    log.add("claude-code:1", {"kind": "shot", "ref": "c"}, b"png")
    now[0] += 1
    log.add("claude-code:1", {"kind": "input", "ref": "c", "did": "click 1,2"})
    assert seen == ["shot", "input"]
    [a] = log.agents()
    assert a["agent"] == "claude-code:1" and a["entries"] == 2 and a["shots"] == 1
    rows = log.entries("claude-code:1")
    assert log.frame("claude-code:1", rows[0]["frame"]).read_bytes() == b"png" and log.frame("claude-code:1", "../x") is None
    assert log.entries("claude-code:1", since=1000.5) == rows[1:]
    monkeypatch.setattr(agentlog, "KEEP", 5)
    for _ in range(10):
        now[0] += 1
        log.add("claude-code:1", {"kind": "shot", "ref": "c"}, b"p")
    assert len(log.entries("claude-code:1", limit=100)) <= 6 and len(list(log._dir("claude-code:1").glob("*.png"))) <= 6
    now[0] += agentlog.KEEP_DAYS * 86400 + 10
    assert log.agents() == [] and not log._dir("claude-code:1").exists()          # old records go
    assert agentlog.describe([{"do": "key", "keys": ["ctrl", "s"]}, {"do": "drag", "x": 1, "y": 2, "x2": 3, "y2": 4}]) == \
        "key ctrl+s; drag 1,2 to 3,4"


def test_finding_things_on_a_screen():
    els = [{"role": "panel", "name": "Save settings", "x": 0, "y": 0, "width": 500, "height": 500, "cx": 250, "cy": 250},
           {"role": "push button", "name": "Save", "x": 10, "y": 10, "width": 40, "height": 20, "cx": 30, "cy": 20},
           {"role": "push button", "name": "Save as", "x": 60, "y": 10, "width": 50, "height": 20, "cx": 85, "cy": 20},
           {"role": "label", "name": "nowhere"}]
    assert [e["name"] for e in elements.matches(els, "save")] == ["Save", "Save as", "Save settings"]
    assert [e["name"] for e in elements.matches(els, "save", "button")] == ["Save", "Save as"]
    assert elements.line({**els[1], "depth": 2, "states": ["enabled", "focused"]}) == "30,20           push button: Save [focused]"


def test_a_failed_run_says_why(tmp_path):
    f = tmp_path / "r.xml"
    f.write_text('<testsuite><testcase classname="t" name="ok"/><testcase classname="t" name="bad">'
                 '<failure message="assert 1 == 2">' + "x" * 2000 + "</failure></testcase></testsuite>")
    t = reports.summarize([f])
    assert t["failures"] == ["t.bad"] and t["why"]["t.bad"].startswith("assert 1 == 2") and len(t["why"]["t.bad"]) < 700
    g = tmp_path / "go.json"
    g.write_text('{"Action":"output","Package":"p","Test":"T","Output":"want 1 got 2\\n"}\n{"Action":"fail","Package":"p","Test":"T"}\n')
    assert reports.summarize([g])["why"] == {"p.T": "want 1 got 2"}
    log = tmp_path / "log.txt"
    log.write_bytes(b"".join(b"line %d\n" % i for i in range(100)) + b"\x1b[31mFAILED\x1b[0m\n")
    tail = core.log_tail(log, lines=3)
    assert tail == "line 98\nline 99\nFAILED"
