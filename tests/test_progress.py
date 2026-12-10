"""Progress for the UI: what the guest's endpoint and `wjtest progress`
accept, the daemon keeping it (from a hold, or with a time to live), the guest's endpoint as
QEMU runs it, the CLI's reports on its holds."""

import asyncio
import io
import sys
import time

from wjtest import config
from wjtest.catalog import guests
from wjtest import progress
from wjtest.providers import qemu

from test_daemon import client_for, daemon, fake_image, fake_running  # noqa: F401 (fixture)


def test_what_a_guest_or_script_may_send():
    assert progress.parse("40 building") == {"progress": 40.0, "status": "building", "ttl": None}
    assert progress.parse("40% building") == {"progress": 40.0, "status": "building", "ttl": None}
    assert progress.parse("C3 music") == {"progress": None, "status": "C3 music", "ttl": None}
    assert progress.parse('{"progress": 5, "status": "x", "ttl": 60}') == {"progress": 5, "status": "x", "ttl": 60}
    assert progress.parse("progress=7&status=y") == {"progress": "7", "status": "y", "ttl": None}
    assert progress.parse("", "progress=9&status=q")["progress"] == "9"
    assert progress.parse("") is None and progress.parse("-") is None and progress.parse("{}") is None


def test_the_daemon_keeps_progress(daemon):  # noqa: F811
    fake_image(daemon.layout, "ubuntu-gnome")
    fake_running(daemon.layout, "ubuntu-gnome", "default")

    async def go():
        c, h = await client_for(daemon)
        try:
            base = "/api/v1/instances/ubuntu-gnome/default/progress"
            r = await (await c.post(base, json={"progress": 40, "status": "building", "ttl": 30}, headers=h)).json()
            assert (r["progress"], r["status"], r["hold"]) == (40.0, "building", None) and r["until"] > time.time()
            assert (await (await c.get(base, headers=h)).json())["status"] == "building"
            info = await (await c.get("/api/v1/instances/ubuntu-gnome/default", headers=h)).json()
            assert info["progress"]["progress"] == 40.0
            assert (await c.post(base, json={"progress": "lots"}, headers=h)).status == 409
            # It ends after its time to live.
            daemon.progress["ubuntu-gnome"]["until"] = time.time() - 1
            daemon.expire_progress()
            assert await (await c.get(base, headers=h)).json() is None
            # From a hold: it ends with the hold.
            ws = await c.ws_connect("/api/v1/instances/ubuntu-gnome/default/hold?label=check", headers=h)
            assert (await ws.receive_json(timeout=5))["held"]
            await ws.send_json({"progress": 70, "status": "C7"})
            for _ in range(50):
                if daemon.progress.get("ubuntu-gnome"):
                    break
                await asyncio.sleep(0.02)
            p = daemon.progress["ubuntu-gnome"]
            assert (p["progress"], p["status"]) == (70.0, "C7") and p["hold"] and "check" in p["by"]
            await ws.close()
            for _ in range(50):
                if "ubuntu-gnome" not in daemon.progress:
                    break
                await asyncio.sleep(0.02)
            assert "ubuntu-gnome" not in daemon.progress
            # The guest's updates during a hold end with it too.
            ws = await c.ws_connect("/api/v1/instances/ubuntu-gnome/default/hold?label=check", headers=h)
            assert (await ws.receive_json(timeout=5))["held"]
            r = await (await c.post(base, json={"progress": 90, "status": "C9", "by": "the guest"}, headers=h)).json()
            assert r["hold"] and r["until"] is None
            await ws.close()
            for _ in range(50):
                if "ubuntu-gnome" not in daemon.progress:
                    break
                await asyncio.sleep(0.02)
            assert "ubuntu-gnome" not in daemon.progress
            await asyncio.sleep(0.6)
            kinds = [e for e in daemon.store.events_since(0) if e["kind"] == "progress"]
            assert kinds and kinds[-1]["progress"] is None           # the UI hears it ended
        finally:
            await c.close()
    asyncio.run(go())


def test_the_guests_endpoint(monkeypatch):
    calls = []

    class FakeClient:
        def __init__(self, layout):
            pass

        def request(self, method, path, body=None, timeout=None):
            calls.append((method, path, body))
            return {"ok": True}
    monkeypatch.setattr("wjtest.client.Client", FakeClient)

    def http(raw: bytes) -> bytes:
        out = io.BytesIO()
        monkeypatch.setattr(sys, "stdin", type("I", (), {"buffer": io.BytesIO(raw)})())
        monkeypatch.setattr(sys, "stdout", type("O", (), {"buffer": out})())
        progress.guest_endpoint("ubuntu-gnome/l-ab12")
        return out.getvalue()
    body = b"40 building"
    r = http(b"POST / HTTP/1.1\r\nHost: 10.0.2.100\r\nContent-Length: %d\r\n\r\n" % len(body) + body)
    assert r.startswith(b"HTTP/1.0 200") and calls[-1] == ("POST", "/instances/ubuntu-gnome/l-ab12/progress",
                                                          {"progress": 40.0, "status": "building", "ttl": None,
                                                           "by": "the guest"})
    http(b"POST / HTTP/1.1\r\nContent-Length: 0\r\n\r\n")
    assert calls[-1][2] == {"clear": True}
    http(b"GET / HTTP/1.1\r\n\r\n")
    assert calls[-1][0] == "GET"
    assert http(b"garbage\r\n\r\n").startswith(b"HTTP/1.0 400")


def test_every_vm_gets_the_endpoint(tmp_path):
    g = guests.load("ubuntu-gnome/l-1", config.Layout(tmp_path / "h"))
    files = qemu.Files(disk=tmp_path / "d", vars=tmp_path / "v", qmp=tmp_path / "q", pid=tmp_path / "p",
                       serial=tmp_path / "s")
    cmd = qemu.build_command(g, "run", files, port=2222, ovmf_code="/x", name="n", progress_cmd="a,b c")
    nic = cmd[cmd.index("-nic") + 1]
    assert nic.endswith(",guestfwd=tcp:10.0.2.100:80-cmd:a,,b c")        # a comma doubled for QEMU
    assert "guest-progress ubuntu-gnome/l-1" in qemu.progress_command(g, config.Layout(tmp_path / "h"))


def test_the_cli_reports_on_its_holds():
    sent = []

    class FakeWS:
        closed = False

        async def send_json(self, m):
            sent.append(m)
    loop = asyncio.new_event_loop()
    import threading
    th = threading.Thread(target=loop.run_forever, daemon=True)
    th.start()
    try:
        progress.attach(loop, [FakeWS()])
        progress.scope("debian-xfce (2/4): ", 25, 50)
        progress.report(50, "check: running", force=True)
        time.sleep(0.1)
        assert sent == [{"progress": 37.5, "status": "debian-xfce (2/4): check: running"}]
        progress.scope()
        progress.report(10, "x")                   # too soon after the last: dropped
        time.sleep(0.1)
        assert len(sent) == 1
    finally:
        progress.detach(loop)
        progress.scope()
        loop.call_soon_threadsafe(loop.stop)
        th.join(2)
    progress.report(1, "nobody holds anything", force=True)    # nothing open: nothing happens


def test_the_agents_helper_turns_itself_off(monkeypatch):
    import importlib.util
    from wjtest import AGENT
    spec = importlib.util.spec_from_file_location("agent_progress", AGENT / "progress.py")
    mod = importlib.util.module_from_spec(spec)
    monkeypatch.setenv("WJTEST_PROGRESS_URL", "http://127.0.0.1:9/")   # nothing listens
    spec.loader.exec_module(mod)
    assert mod.report(10, "x") is False and mod._off[0] and mod.report(20, "y") is False


def test_the_guests_endpoint_turns_a_flood_away(tmp_path, monkeypatch):
    monkeypatch.setenv("WJTEST_HOME", str(tmp_path / "h"))
    a, b = progress._slot("m/x"), progress._slot("m/x")
    assert a is not None and b is not None
    assert progress._slot("m/x") is None                 # a third at once: turned away
    assert progress._slot("m/y") is not None             # another VM's are its own
    a.close()
    assert progress._slot("m/x") is not None             # one ended: room again


def test_the_guests_endpoint_serves_the_tools_and_takes_their_report(monkeypatch, tmp_path):
    from wjtest.catalog import guesttools
    from wjtest import util
    calls = []

    class FakeClient:
        def __init__(self, layout):
            pass

        def request(self, method, path, body=None, timeout=None):
            calls.append((method, path, body))
            return {"ok": True}
    monkeypatch.setattr("wjtest.client.Client", FakeClient)
    key = tmp_path / "id"
    key.with_name("id.pub").write_text("ssh-ed25519 AAAA test\n")
    monkeypatch.setattr(util, "guest_key", lambda layout: key)

    def http(raw: bytes) -> bytes:
        out = io.BytesIO()
        monkeypatch.setattr(sys, "stdin", type("I", (), {"buffer": io.BytesIO(raw)})())
        monkeypatch.setattr(sys, "stdout", type("O", (), {"buffer": out})())
        progress.guest_endpoint("odd/default")
        return out.getvalue()
    r = http(b"GET /bootstrap HTTP/1.1\r\n\r\n")
    assert r.startswith(b"HTTP/1.0 200") and b"KEY='ssh-ed25519 AAAA test'" in r and b"STAY='1'" in r
    assert f"VERSION='{guesttools.version()}'".encode() in r and not calls
    assert b"$Stay = '1'" in http(b"GET /bootstrap.ps1 HTTP/1.1\r\n\r\n")
    body = b'{"os": "linux", "name": "Gentoo", "tools_version": "x"}'
    r = http(b"POST /report HTTP/1.1\r\nContent-Length: %d\r\n\r\n" % len(body) + body)
    assert b"wjtest: reported" in r                     # what the script looks for
    assert calls == [("POST", "/instances/odd/default/tools", {"report": {"os": "linux", "name": "Gentoo", "tools_version": "x"}})]
    assert http(b"POST /report HTTP/1.1\r\nContent-Length: 3\r\n\r\n[1]").startswith(b"HTTP/1.0 400")


def test_the_tools_scripts_are_valid_with_their_values_filled_in(monkeypatch, tmp_path):
    import subprocess
    from wjtest.catalog import guesttools
    from wjtest import util
    key = tmp_path / "id"
    key.with_name("id.pub").write_text("ssh-ed25519 AAAA test\n")
    monkeypatch.setattr(util, "guest_key", lambda layout: key)
    for stay in (False, True):
        text = guesttools.script(config.Layout(tmp_path / "h"), stay=stay)
        assert not any(p in text for p in ("@SSH_KEY@", "@STAY@", "@VERSION@"))
        assert subprocess.run(["sh", "-n"], input=text, text=True).returncode == 0
    assert len(guesttools.version()) == 12


def test_the_guests_endpoint_takes_its_slot_before_reading(tmp_path, monkeypatch):
    """A third connection is turned away without reading anything, /bootstrap included."""
    held = [progress._slot("m/x"), progress._slot("m/x")]

    class NoRead:
        def readline(self, *a):
            raise AssertionError("read while turned away")
        read = readline
    out = io.BytesIO()
    monkeypatch.setattr(sys, "stdin", type("I", (), {"buffer": NoRead()})())
    monkeypatch.setattr(sys, "stdout", type("O", (), {"buffer": out})())
    progress.guest_endpoint("m/x")
    assert out.getvalue().startswith(b"HTTP/1.0 429")
    for h in held:
        h.close()


def test_the_guests_endpoint_limits_headers_and_time(monkeypatch):
    out = io.BytesIO()
    raw = b"GET / HTTP/1.1\r\n" + b"X-A: b\r\n" * (progress.MAX_HEADERS + 5) + b"\r\n"
    monkeypatch.setattr(sys, "stdin", type("I", (), {"buffer": io.BytesIO(raw)})())
    monkeypatch.setattr(sys, "stdout", type("O", (), {"buffer": out})())
    progress.guest_endpoint("m/x")
    assert out.getvalue().startswith(b"HTTP/1.0 431")
    ended = []
    monkeypatch.setattr("os._exit", lambda code: ended.append(code))
    progress._deadline(0.05)
    time.sleep(0.3)
    assert ended == [0]
