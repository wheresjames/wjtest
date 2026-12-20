"""wjtest mcp (cli/mcpserver.py): MCP over stdio, each tool a wjtest --json command, pictures as images."""

import base64
import io
import json
import sys
import time

import pytest

from wjtest.cli import mcpserver

PNG = b"\x89PNG\r\n\x1a\nfake"

# Stands in for wjtest: says what it was asked, writes a picture where -o or --shot says. "needs"
# is refused with a request until "agent wait" (the user allowing it) has been asked.
FAKE = r"""
import json, os, sys
argv = sys.argv[1:]
assert argv[0] == "--json"
argv = argv[1:]
for flag in ("-o", "--shot"):
    if flag in argv:
        open(argv[argv.index(flag) + 1], "wb").write(PNG_BYTES)
granted = os.path.join(os.path.dirname(os.path.abspath(__file__)), "granted")
if argv[:2] == ["agent", "wait"]:
    open(granted, "w").close()
if argv[:1] == ["needs"] and not os.path.exists(granted):
    print(json.dumps({"ok": False, "status": "refused", "exit": 77, "command": argv, "data": None,
                      "error": "x: not allowed for an AI agent (claude-code). Asked the user (request q-0123abcd); wait"}))
    sys.exit(77)
ok = argv[:1] not in (["fail"], ["usage"])
print("usage: wjtest something" if argv[:1] == ["usage"] else "a log line", file=sys.stderr)
print(json.dumps({"ok": ok, "status": "done" if ok else "usage" if argv[:1] == ["usage"] else "refused",
                  "exit": 0 if ok else 77, "command": argv, "data": {"argv": argv, "file": "/tmp/x.png"},
                  "output": "" if argv[:1] == ["usage"] else "printed\n/tmp/x.png\n", "error": "not allowed" if argv[:1] == ["fail"] else None}))
""".replace("PNG_BYTES", repr(PNG))


def serve(tmp_path, *msgs):
    fake = tmp_path / "fake.py"
    fake.write_text(FAKE)
    out = io.StringIO()
    s = mcpserver.Server(out, [sys.executable, str(fake)])
    s.serve(json.dumps({"jsonrpc": "2.0", **m}) for m in msgs)
    want = sum(1 for m in msgs if "id" in m)
    t0 = time.time()
    while len(out.getvalue().splitlines()) < want and time.time() - t0 < 20:
        time.sleep(0.05)                                   # tools/call answers from its thread
    return {r["id"]: r for r in map(json.loads, out.getvalue().splitlines())}


def call(i, name, **args):
    return {"id": i, "method": "tools/call", "params": {"name": name, "arguments": args}}


def test_the_handshake_and_the_tools(tmp_path):
    got = serve(tmp_path, {"id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
                {"method": "notifications/initialized"}, {"id": 2, "method": "tools/list"}, {"id": 3, "method": "ping"},
                {"id": 4, "method": "prompts/list"},
                {"id": 5, "method": "initialize", "params": {"protocolVersion": "1999-01-01"}})
    init = got[1]["result"]
    assert init["protocolVersion"] == "2025-06-18" and init["serverInfo"]["name"] == "wjtest" and "tools" in init["capabilities"]
    assert got[5]["result"]["protocolVersion"] == mcpserver.VERSIONS[-1]          # one it doesn't speak: its newest
    names = {t["name"] for t in got[2]["result"]["tools"]}
    assert {"wjtest_guide", "wjtest_run", "wjtest_shot", "wjtest_click", "wjtest_wait", "wjtest_app", "wjtest_command"} <= names
    assert all(t["inputSchema"]["type"] == "object" for t in got[2]["result"]["tools"])
    assert got[3]["result"] == {} and got[4]["error"]["code"] == -32601


def test_a_tool_is_a_command_and_a_picture_comes_back(tmp_path):
    got = serve(tmp_path, call(1, "wjtest_run", target="debian-13", command="make test", no_src=True),
                call(2, "wjtest_shot", ref="debian-13/l-1"),
                call(3, "wjtest_click", ref="c", x=10, y=20, button="right", shot=True),
                call(4, "wjtest_command", args=["fail"]), call(5, "wjtest_wait"), call(6, "nosuch"))
    r = got[1]["result"]
    assert r["structuredContent"]["data"]["argv"] == ["run", "--on", "debian-13", "--no-src", "--", "make test"]
    assert not r["isError"] and len(r["content"]) == 1
    # what costs context for nothing goes: the words, the text when there's data
    assert set(r["structuredContent"]) == {"ok", "status", "exit", "data"}
    assert json.loads(r["content"][0]["text"]) == r["structuredContent"]
    img = got[2]["result"]["content"][1]
    assert img["type"] == "image" and img["mimeType"] == "image/png" and base64.b64decode(img["data"]) == PNG
    assert "file" not in got[2]["result"]["structuredContent"]["data"]          # the picture's in the answer
    click = got[3]["result"]
    assert click["structuredContent"]["data"]["argv"][:5] == ["click", "c", "10", "20", "--right"] and len(click["content"]) == 2
    failed = got[4]["result"]["structuredContent"]
    assert got[4]["result"]["isError"] and failed["status"] == "refused" and failed["command"] == ["fail"]
    assert failed["output"] == "printed\n/tmp/x.png\n"                         # a failure keeps what it printed
    assert got[5]["result"]["isError"] and "a ref" in got[5]["result"]["content"][0]["text"]
    assert got[6]["error"]["code"] == -32602


def test_a_failure_says_why(tmp_path):
    """A usage error prints nothing on stdout: what it said on stderr is its error."""
    fake = tmp_path / "fake.py"
    fake.write_text(FAKE)
    s = mcpserver.Server(io.StringIO(), [sys.executable, str(fake)])
    res = s.run(1, ["usage"])
    assert res["status"] == "usage" and "usage: wjtest something" in res["error"]
    assert "error" not in mcpserver.trimmed({"ok": True, "data": {"a": 1}, "error": None, "output": "x"}, False)


def test_the_guide_is_short():
    d = {"agent": "a", "made": [], "machines": [{"name": "m", "physical": False, "vms": [], "built": True}],
         "containers": [{"name": "x", "built": True, "desktop": True, "screen": True},
                        {"name": "g", "built": False, "desktop": True, "screen": False}],
         "environments": [{"name": "go", "tools": ["git", "go"], "on": []},
                          {"name": "qt", "tools": ["qt6"], "on": [{"target": "debian-13", "alias": "", "state": "built"}]}]}
    g = mcpserver.guide_data(d)
    assert g["containers"] == {"built": ["x"], "not built (built on first use)": ["g"], "desktop, no screen (use a VM)": ["g"]}
    assert g["environments"] == {"go": "git go", "qt": "qt6 (on debian-13)"}
    assert g["machines"] == [{"name": "m", "built": True}] and "made" not in g and "android" not in g
    d["android"] = {"versions": ["android-35"], "running": [], "phones": [{"ref": "host/galaxy", "model": "Samsung", "held_by": ""}],
                    "kept": []}
    assert mcpserver.guide_data(d)["android"] == {"versions": ["android-35"], "phones": d["android"]["phones"]}


def test_an_apps_tool_is_wjtest_android():
    a = mcpserver.argv_for
    ref = "host/emulator-5600"
    assert a("wjtest_app", {"ref": ref, "action": "install", "apk": "build/app.apk"}, "") == \
        ["android", "install", ref, "build/app.apk"]
    assert a("wjtest_app", {"ref": ref, "action": "start", "package": "com.example.app"}, "") == \
        ["android", "start", ref, "com.example.app"]
    assert a("wjtest_app", {"ref": ref, "action": "start", "package": "com.example.app", "activity": ".Main"}, "") == \
        ["android", "start", ref, "com.example.app", ".Main"]
    assert a("wjtest_app", {"ref": ref, "action": "stop", "package": "com.example.app"}, "") == \
        ["android", "stop", ref, "com.example.app"]
    assert a("wjtest_app", {"ref": ref, "action": "log", "package": "com.example.app", "lines": 50}, "") == \
        ["android", "log", ref, "com.example.app", "--lines", "50"]
    assert a("wjtest_app", {"ref": ref, "action": "log"}, "") == ["android", "log", ref]
    for bad in ({"action": "install"}, {"action": "start"}, {"action": "uninstall", "package": "p"}):
        with pytest.raises(ValueError):
            a("wjtest_app", {"ref": ref, **bad}, "")


def test_what_each_tool_asks_wjtest():
    a = mcpserver.argv_for
    assert a("wjtest_lease", {"machine": "debian-13", "detach": True}, "") == ["lease", "debian-13", "--detach"]
    assert a("wjtest_wait", {"id": "b-1", "timeout": 30}, "") == ["wait", "b-1", "--timeout", "30"]
    assert a("wjtest_wait", {"ref": "c", "window": "Save"}, "s.png") == ["wait", "c", "--window", "Save", "--shot", "s.png",
                                                                         "--max-size", str(mcpserver.MAX_SIZE)]
    assert a("wjtest_key", {"ref": "c", "keys": ["ctrl+s"]}, "") == ["key", "c", "ctrl+s"]
    assert a("wjtest_cleanup", {"dry_run": True}, "") == ["agent", "cleanup", "--dry-run"]
    assert a("wjtest_cp", {"source": "a", "dest": "c:/tmp", "recursive": True}, "") == ["cp", "-r", "a", "c:/tmp"]


def test_a_refusal_waits_for_the_user_then_goes_on(tmp_path):
    got = serve(tmp_path, call(1, "wjtest_command", args=["needs", "it"]))
    r = got[1]["result"]
    assert not r["isError"] and r["structuredContent"]["data"]["argv"] == ["needs", "it"]
    assert (tmp_path / "granted").exists()


def test_a_long_call_says_how_it_goes(tmp_path):
    fake = tmp_path / "fake.py"
    fake.write_text(FAKE)
    out = io.StringIO()
    s = mcpserver.Server(out, [sys.executable, str(fake)])
    s.call(7, {"name": "wjtest_lease", "arguments": {"machine": "m"}, "_meta": {"progressToken": "tok"}})
    msgs = [json.loads(x) for x in out.getvalue().splitlines()]
    prog = [m for m in msgs if m.get("method") == "notifications/progress"]
    assert prog and prog[0]["params"] == {"progressToken": "tok", "progress": 1, "message": "a log line"}
    assert msgs[-1]["id"] == 7


def test_pictures_are_smaller_and_clicks_are_their_pixels():
    a = mcpserver.argv_for
    last = {"region": [100, 50, 800, 600], "scale": 0.5, "screen": [1920, 1080]}
    # x, y of a half-size picture of part of the screen: the screen's
    assert a("wjtest_click", {"ref": "c", "x": 10, "y": 20}, "", last)[:4] == ["click", "c", "120", "90"]
    assert a("wjtest_click", {"ref": "c", "x": 0, "y": 0, "drag_to": [100, 100]}, "", last)[-3:] == ["--drag", "300", "250"]
    assert a("wjtest_click", {"ref": "c", "on": "Save", "role": "button"}, "")[2:] == ["--on", "Save", "--role", "button"]
    # a picture after it shows what the last one did
    assert a("wjtest_click", {"ref": "c", "x": 1, "y": 1}, "s.png", last)[-7:] == ["--screen-xy", "--shot", "s.png", "--region", "100,50,800,600",
                                                                                     "--max-size", str(mcpserver.MAX_SIZE)]
    assert a("wjtest_shot", {"ref": "c", "max_size": 0}, "s.png") == ["shot", "c", "-o", "s.png"]
    assert a("wjtest_shot", {"ref": "c", "window": "Gedit"}, "s.png")[-4:] == ["--window", "Gedit", "--max-size", str(mcpserver.MAX_SIZE)]
    assert a("wjtest_type", {"ref": "c", "text": "ü", "in_session": True}, "") == ["type", "c", "ü", "--in-session"]
    assert a("wjtest_desktop", {"target": "debian-13-xfce", "command": "xterm"}, "")[-1] == "xterm >/tmp/wjtest-app.log 2>&1 &"
    assert "--no-map" in a("wjtest_desktop", {"target": "debian-13-xfce", "command": "xterm"}, "")      # no folder unless asked
    assert "--copy" in a("wjtest_desktop", {"target": "debian-13-xfce", "command": "./app", "folder": "copy"}, "")
    assert "--map" in a("wjtest_desktop", {"target": "debian-13-xfce", "command": "./app", "folder": "map"}, "")
    # what elements and find say, as the picture's pixels
    e = mcpserver.as_picture([{"x": 200, "y": 150, "width": 40, "height": 20, "cx": 220, "cy": 160}], last)[0]
    assert (e["x"], e["y"], e["cx"], e["cy"], e["width"]) == (50, 50, 60, 55, 20)
    assert mcpserver.screen_xy(60, 55, last) == (220, 160)


def test_compare_says_what_changed(tmp_path):
    from wjtest.agent.image import Image
    a = Image(64, 64, bytes(64 * 64 * 3))
    d = bytearray(a.data)
    d[(10 * 64 + 10) * 3:(10 * 64 + 20) * 3] = b"\xff" * 30
    b = Image(64, 64, bytes(d))
    res, pic = mcpserver.compared({"ok": True}, a.png(), b.png(), True)
    assert not res["data"]["same"] and res["data"]["regions"] == [{"x": 0, "y": 0, "width": 32, "height": 16}]
    assert pic != b.png()                                    # outlined
    assert mcpserver.compared({"ok": True}, None, b.png(), True)[0]["data"]["note"].startswith("no picture")
    assert mcpserver.compared({"ok": True}, a.png(), a.png(), True)[0]["data"]["same"]
