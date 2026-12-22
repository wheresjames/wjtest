"""The widget's model (widgetmodel.py), its settings and its installer on physical machines
. The Qt half (widget.py) is checked by hand on each platform."""

import ast
import json
import os
import subprocess
import sys
import time

from wjtest import PACKAGE_DIR
from wjtest.host import services
from wjtest.desktop import widgetinstall
from wjtest.desktop import widgetmodel as wm


def status(**kw):
    base = {"node": "lab-pc", "tests": [], "running": [], "leases": [], "queued": [], "builds": [], "jobs_running": 0,
            "resources": {"cpu": 12.0, "mem_used": 4 << 30, "mem_total": 16 << 30, "disk_free": 50 << 30,
                          "disk_total": 100 << 30, "cpu_history": [1, 2, 3]},
            "desktop_busy": False, "desktop_by": ""}
    base.update(kw)
    return base


# ---- what it shows -------------------------------------------------------------------------------

def test_idle_is_this_machine_with_its_load():
    v = wm.build_view(status(), [], None)
    assert v.state == "idle" and v.title == "lab-pc" and v.summary == "idle · CPU 12%"
    [this] = v.rows
    assert (this.kind, this.text, this.status, this.dot, this.right) == ("node", "this machine", "idle", "ok", "CPU 12%  MEM 25%")
    assert this.extra["this"] and this.history == [1, 2, 3]          # its CPU line, in place of the word


def test_tests_with_who_progress_and_the_page_they_open():
    now = 1000.0
    v = wm.build_view(status(tests=[
        {"ref": "debian-13-xfce/l-ab12", "label": "myapp check", "user": "alice", "since": now - 130,
         "progress": 62, "status": "running the checks"},
        {"ref": "fedora-41", "label": "deploy", "user": "bob", "since": now - 5, "progress": None, "status": ""}]),
        [], None, now=now)
    a, b = [r for r in v.rows if r.kind == "test"]
    assert (a.text, a.right, a.progress, a.busy, a.status) == ("debian-13-xfce/l-ab12", "alice", 62,
                                                               False, "running the checks")
    assert a.extra["label"] == "myapp check" and a.extra["tag"] == "running"
    assert a.page == "instance/debian-13-xfce/l-ab12" and a.extra["since"] == "2m"
    assert b.busy and b.page == "instance/fedora-41/default"
    assert v.state == "testing" and v.summary == "2 testing · myapp check (alice)"


def test_queue_builds_and_leases_are_items_under_this_machine():
    v = wm.build_view(status(queued=[{"ref": "win11", "user": "carol", "position": 1}], builds=[{"title": "building arch/x", "ref": "arch/x", "state": "running"}],
                             leases=[{"ref": "fedora-41", "user": "dave", "since": 950.0}]), [], None, now=1000.0)
    items = [(r.kind, r.text, r.right, r.extra.get("tag"), r.extra.get("live")) for r in v.rows if r.extra.get("depth")]
    assert items == [("instance", "fedora-41", "dave", "leased · starting", False),
                     ("instance", "win11", "carol", "queued · next", False),
                     ("test", "arch/x", "", "building", True)]
    assert v.rows[0].status == "building" and v.state == "busy"
    v = wm.build_view(status(leases=[{"ref": "fedora-41", "user": "dave", "since": 100.0}]), [], None, now=1000.0)
    assert v.rows[1].extra["tag"] == "leased · not running"


def test_builds_are_rows_with_how_far_they_are():
    v = wm.build_view(status(builds=[
        {"title": "vm create macos-26", "state": "running", "ref": "macos-26", "user": "alice", "since": 900.0,
         "progress": 60, "status": "downloading UniversalMac_26.6.2_25G83_Restore.ipsw: 60% of 18856 MB"},
        {"title": "vm create macos-27", "state": "queued", "ref": "macos-27", "user": "alice", "since": 950.0,
         "progress": None, "status": "waiting: 2 builds at a time (next)"}]), [], None, now=1000.0)
    rows = [r for r in v.rows if r.extra.get("depth")]
    assert [(r.kind, r.text, r.progress, r.busy, r.extra["label"]) for r in rows] == [
        ("test", "macos-26", 60, False, "building"), ("test", "macos-27", None, False, "waiting to build")]
    assert rows[0].status.startswith("downloading") and rows[1].status.startswith("waiting")
    # Building isn't testing: this computer is busy, its entry says building.
    assert v.state == "busy" and v.rows[0].status == "2 building"


def test_it_stays_where_it_was_dropped_and_grows_toward_the_farther_edge():
    p = wm.place_vertical                      # a screen whose usable area is 0..1000, margin 12
    assert p(100, 200, 0, 1000, 300) == (100, 300)        # more room below: its top stays
    assert p(700, 200, 0, 1000, 300) == (600, 300)        # more room above: its bottom (900) stays
    assert p(800, 100, 0, 1000, 850) == (50, 850)         # growing up from its bottom
    assert p(100, 200, 0, 1000, 950) == (38, 950)         # past the bottom margin: moved up just enough
    assert p(100, 200, 0, 1000, 5000) == (12, 976)        # never taller than the screen less its margins
    assert p(500, 100, 40, 960, 300)[0] >= 52             # a panel at the top: its area starts at 40
    # A corner is a drop of no height at that margin: the same rule.
    assert p(12, 0, 0, 1000, 300) == (12, 300) and p(988, 0, 0, 1000, 300) == (688, 300)
    assert wm.place_horizontal(1900, 400, 0, 1920) == (1520, 400)
    assert wm.place_horizontal(-50, 3000, 0, 1920) == (0, 1920)


def test_width_and_drop_height_settings(tmp_path):
    f = tmp_path / "config.toml"
    wm.save_setting("width", 520, f)
    wm.save_setting("drop_h", 140, f)
    s = wm.load_settings(f)
    assert (s["width"], s["drop_h"]) == (520, 140)
    wm.save_setting("width", "wide", f)
    assert wm.load_settings(f)["width"] == 0


def test_its_state_is_the_labs_not_only_this_computers():
    busy_node = {"kind": "node", "name": "mac1", "ok": True, "items": {"running": [], "leases": [], "queued": [],
                 "builds": [{"title": "vm create macos-26", "state": "running", "ref": "macos-26", "progress": 40,
                             "status": "downloading"}]}}
    v = wm.build_view(status(lab=[busy_node, {"kind": "node", "name": "pi", "ok": True, "items": {}}]), [], None, now=1000.0)
    assert (v.state, v.summary, v.where) == ("busy", "in use · 1 of 3", "1 of 3")
    v = wm.build_view(status(lab=[{"kind": "node", "name": "pi", "ok": True, "items": {}}]), [], None, now=1000.0)
    assert v.state == "idle" and v.where == ""


def test_markers_from_computers_testing_it_over_ssh():
    m = {"controller": "xbox", "machine": "lab-pc", "lease": {"user": "alice", "since": 1.0},
         "tests": [{"label": "myapp check", "user": "alice", "since": 2.0, "progress": 10, "status": "copying"}],
         "stale": False}
    v = wm.build_view(None, [m], {"cpu": 5.0, "mem_used": 1, "mem_total": 2})
    [t] = [r for r in v.rows if r.kind == "test"]
    assert t.right == "alice@xbox" and t.text == "lab-pc" and t.extra["label"] == "myapp check" and v.state == "testing"
    assert v.desktop_busy and v.desktop_by == "alice@xbox (myapp check)"
    # Leased, nothing running yet: who has it.
    v = wm.build_view(None, [{**m, "tests": []}], None)
    [x] = [r for r in v.rows if r.kind == "instance"]
    assert (x.text, x.right, x.extra["tag"]) == ("lab-pc", "alice@xbox", "leased") and v.state == "busy"
    assert not v.desktop_busy
    # Stale (its controller stopped writing): ignored.
    v = wm.build_view(None, [{**m, "stale": True}], None)
    assert [r.kind for r in v.rows] == ["node"] and v.state == "idle"


def test_this_computers_desktop_under_test():
    v = wm.build_view(status(desktop_busy=True, desktop_by="bob (myapp check)"), [], None)
    assert v.desktop_busy and v.desktop_by == "bob (myapp check)"
    assert wm.during_tests({"during_tests": "auto"}) == ("dot" if sys.platform in ("darwin", "win32") else "hide")
    assert wm.during_tests({"during_tests": "show"}) == "show"


def test_the_lab_each_computer_with_its_items_under_it():
    lab = [{"name": "mac1", "kind": "node", "ok": True, "tests": [{"ref": "macos-15/l-1", "label": "check", "user": "bob"}],
            "cpu": 34.4, "mem_used": 8, "mem_total": 32, "cpu_history": [30, 34],
            "items": {"running": [{"ref": "debian/l-2", "user": "eve", "since": 900.0}]}},
           {"name": "pi", "kind": "node", "ok": True, "tests": [], "builds": 1, "cpu": 2, "mem_used": 1, "mem_total": 4,
            "items": {"builds": [{"title": "building pi-xfce", "ref": "pi-xfce", "state": "running"}]}},
           {"name": "gone", "kind": "node", "ok": False, "error": "no answer"},
           {"name": "lab-pc", "kind": "physical", "ok": True, "tests": [], "leased_by": "alice"}]
    v = wm.build_view(status(lab=lab, tests=[{"ref": "lab-pc", "label": "mine", "user": "me"}]), [], None, now=1000.0)
    got = [(r.kind, r.text, r.extra.get("depth", 0)) for r in v.rows]
    assert got == [("node", "this machine", 0),                                  # lab-pc's test: under lab-pc
                   ("node", "mac1", 0), ("test", "macos-15/l-1", 1), ("instance", "debian/l-2", 1),
                   ("node", "pi", 0), ("test", "pi-xfce", 1),
                   ("node", "gone", 0),
                   ("node", "lab-pc", 0), ("instance", "lab-pc", 1)]
    nodes = {r.text: (r.dot, r.status, r.right, r.page) for r in v.rows if r.kind == "node"}
    assert nodes["mac1"] == ("testing", "testing", "CPU 34%  MEM 25%", "@mac1/")
    assert nodes["pi"] == ("ok", "1 building", "CPU 2%  MEM 25%", "@pi/")
    assert nodes["gone"] == ("down", "unreachable", "", "@gone/")
    assert nodes["lab-pc"][:2] == ("live", "leased")
    assert [r.history for r in v.rows if r.text in ("mac1", "gone")] == [[30, 34], []]


def test_nothing_at_all_is_offline():
    v = wm.build_view(None, [], None, daemon_error="wjtestd isn't running here")
    assert v.state == "offline" and [r.kind for r in v.rows] == ["node"]


# ---- the markers and the settings -------------------------------------------------------------------

def test_markers_are_read_and_stale_by_their_files_age(tmp_path):
    d = tmp_path / wm.MARK_DIR
    d.mkdir(parents=True)
    (d / "xbox.json").write_text(json.dumps({"controller": "xbox", "tests": []}))
    (d / "old.json").write_text(json.dumps({"controller": "old", "tests": []}))
    (d / "bad.json").write_text("{not json")
    t = time.time()
    os.utime(d / "old.json", (t - 600, t - 600))
    got = {m["controller"]: m["stale"] for m in wm.read_markers(tmp_path, now=t)}
    assert got == {"xbox": False, "old": True}
    assert wm.read_markers(tmp_path / "nowhere") == []


def test_settings_round_trip_and_keep_the_rest_of_the_file(tmp_path):
    f = tmp_path / "config.toml"
    f.write_text("# mine\n[node]\nname = \"box\"\n")
    assert wm.load_settings(f) == wm.DEFAULTS
    wm.save_setting("stacking", "below", f)
    wm.save_setting("pos", [10, 20], f)
    wm.save_setting("opacity", 0.75, f)
    wm.save_setting("lab", False, f)
    s = wm.load_settings(f)
    assert (s["stacking"], s["pos"], s["opacity"], s["lab"]) == ("below", [10, 20], 0.75, False)
    assert f.read_text().startswith("# mine\n[node]\nname = \"box\"\n")
    wm.save_setting("pos", None, f)
    assert wm.load_settings(f)["pos"] == []
    assert wm._widget_table(f.read_text()) == {"stacking": "below", "opacity": 0.75, "lab": False}
    wm.save_setting("theme", "light", f)
    assert wm.load_settings(f)["theme"] == "light"
    f.write_text("[widget]\nstacking = \"sideways\"\nopacity = 7\ncorner = 3\ntheme = \"pink\"\n")
    s = wm.load_settings(f)
    assert (s["stacking"], s["opacity"], s["corner"], s["theme"]) == ("top", 1.0, "top-right", "auto")


def test_the_widget_needs_nothing_of_wjtest_but_its_three_files():
    """`wjtest physical widget` copies them onto machines without wjtest."""
    for name in widgetinstall.FILES:
        tree = ast.parse((PACKAGE_DIR / "desktop" / name).read_text())
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.level:
                assert {a.name for a in node.names} <= {"sysstat", "widgetmodel"}, name
            if isinstance(node, ast.Import) or (isinstance(node, ast.ImportFrom) and not node.level):
                mods = [a.name for a in node.names] if isinstance(node, ast.Import) else [node.module]
                assert not any(m.startswith("wjtest") for m in mods), name


# ---- the installer on physical machines --------------------------------------------------------------

def run_installer(tmp_path, action):
    env = {"HOME": str(tmp_path), "PATH": os.environ.get("PATH", ""), "XDG_CONFIG_HOME": str(tmp_path / ".config")}
    return subprocess.run([sys.executable, "-"], input=widgetinstall.script(action), capture_output=True,
                          text=True, env=env, timeout=60)


def test_installer_status_and_uninstall_run_in_the_machines_own_python(tmp_path):
    r = run_installer(tmp_path, "status")
    st = json.loads(r.stdout.split("status: ", 1)[1])
    assert r.returncode == 0 and st["installed"] is False and st["running"] is False
    # What install leaves, taken away again.
    (tmp_path / ".local/share/wjtest/widget/wjtest_widget").mkdir(parents=True)
    (tmp_path / ".config/autostart").mkdir(parents=True)
    (tmp_path / ".config/autostart/wjtest-widget.desktop").write_text("x")
    if sys.platform == "linux":
        r = run_installer(tmp_path, "uninstall")
        assert r.returncode == 0 and "removed" in r.stdout
        assert not (tmp_path / ".local/share/wjtest/widget").exists()
        assert not (tmp_path / ".config/autostart/wjtest-widget.desktop").exists()


def test_the_installer_carries_the_files():
    s = widgetinstall.script("install")
    args = json.loads(__import__("base64").b64decode(s.split("ARGS = '", 1)[1].split("'", 1)[0]))
    assert set(args["files"]) == set(widgetinstall.FILES) and args["action"] == "install"
    compile(s, "installer", "exec")


# ---- at login on this computer ----------------------------------------------------------------------------

def test_widget_install_writes_its_own_login_entry(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    m = services.Systemd()
    f = m.write(services.WIDGET, ["/usr/bin/python3", "-m", "wjtest", "widget"], {"WJTEST_HOME": "/h"})
    assert f == tmp_path / "autostart" / "wjtest-widget.desktop"
    text = f.read_text()
    assert "Name=wjtest widget" in text and "Exec=env WJTEST_HOME=/h /usr/bin/python3 -m wjtest widget" in text
    t = m.write(services.TRAY, ["wjtest", "tray"], {})
    assert t.name == "wjtest-tray.desktop" and "Name=wjtest\n" in t.read_text()
    import plistlib
    lm = services.Launchd(home=tmp_path)
    p = plistlib.loads(lm.write(services.WIDGET, ["py", "-m", "wjtest", "widget"], {}).read_bytes())
    assert p["Label"] == "com.wjtest.widget" and p["LimitLoadToSessionType"] == "Aqua"
    assert p["ProcessType"] == "Interactive" and "KeepAlive" not in p


# ---- switching it on and off: the tray, the System page, the Hardware page ------------------------------

def test_the_daemon_starts_stops_and_sets_it_at_login(tmp_path, monkeypatch):
    import asyncio

    from test_daemon import client_for, fake_command
    from wjtest import config
    from wjtest.desktop import widgetctl
    from wjtest.daemon import server
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("WJTEST_SERVICE_MANAGER", "systemd")
    d = server.Daemon(config.Layout(tmp_path / "home"), capacity_mb=1000, command=fake_command, ui_port=0)
    running = []
    monkeypatch.setattr(widgetctl, "pids", lambda: list(running))
    monkeypatch.setattr(widgetctl, "qt_python", lambda: "/usr/bin/python3")
    monkeypatch.setattr(widgetctl, "session_env", lambda: {"DISPLAY": ":0"})
    monkeypatch.setattr(widgetctl, "_mac_gui", lambda: "gui/501")

    def start(layout):
        if not layout.root.exists():
            raise widgetctl.WidgetError("no")
        running.append(42)
    monkeypatch.setattr(widgetctl, "start", start)
    monkeypatch.setattr(widgetctl, "stop", lambda: running.clear())

    async def go():
        c, h = await client_for(d)
        try:
            w = await (await c.get("/api/v1/widget", headers=h)).json()
            assert w == {**w, "running": False, "at_login": False, "qt": True, "session": True}
            w = await (await c.post("/api/v1/widget", json={"running": True, "at_login": True}, headers=h)).json()
            assert w["running"] and w["at_login"]
            entry = tmp_path / "cfg" / "autostart" / "wjtest-widget.desktop"
            assert "-m wjtest widget" in entry.read_text()
            w = await (await c.post("/api/v1/widget", json={"at_login": False}, headers=h)).json()
            assert w["running"] and not w["at_login"] and not entry.exists()       # still running
            w = await (await c.post("/api/v1/widget", json={"running": False}, headers=h)).json()
            assert not w["running"]
            assert w["stacking"] == "top"
            w = await (await c.post("/api/v1/widget", json={"stacking": "below"}, headers=h)).json()
            assert w["stacking"] == "below" and 'stacking = "below"' in (tmp_path / "wjtest-config" / "config.toml").read_text()
            r = await c.post("/api/v1/widget", json={"stacking": "sideways"}, headers=h)
            assert r.status == 409 and "top, normal, below" in await r.text()
        finally:
            await c.close()
    asyncio.run(go())


def test_the_widget_on_a_physical_machine_is_a_job_of_this_computers_users(tmp_path, monkeypatch):
    import pytest

    from test_daemon import fake_command
    from wjtest import config
    from wjtest.catalog import machines
    from wjtest.daemon import server
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    d = server.Daemon(config.Layout(tmp_path / "home"), capacity_mb=1000, command=fake_command, ui_port=0)
    machines.add_physical("lab-pc", address="10.0.0.7", user="tester", os="linux")
    with pytest.raises(server.Refused):
        d.submit_command(["physical", "widget", "lab-pc", "install"], None, {}, user="bob", remote=True)
    with pytest.raises(server.Refused):
        d.submit_command(["physical", "widget", "fedora-kde", "install"], None, {})
    with pytest.raises(server.Refused):                          # nothing else of `physical`
        d.submit_command(["physical", "remove", "lab-pc"], None, {})

    async def go():
        j = d.submit_command(["physical", "widget", "lab-pc", "install", "--pip"], None, {})
        assert j["argv"] == ["physical", "widget", "lab-pc", "install", "--pip"]
        assert j["locks"] == ["physical-widget:lab-pc"]
    import asyncio
    asyncio.run(go())


def test_set_login_writes_and_removes_only_the_entry(tmp_path, monkeypatch):
    from wjtest import config
    from wjtest.desktop import widgetctl
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setenv("WJTEST_SERVICE_MANAGER", "systemd")
    layout = config.Layout(tmp_path / "home")
    widgetctl.set_login(True, layout)
    f = tmp_path / "autostart" / "wjtest-widget.desktop"
    assert f.exists()
    widgetctl.set_login(False, layout)
    widgetctl.set_login(False, layout)
    assert not f.exists()


def test_running_vms_are_rows_of_their_own():
    st = status(running=[{"ref": "debian-xfce/l-1", "user": "alice", "since": 700.0, "kept": False},
                         {"ref": "windows11", "user": "alice", "since": None, "kept": True}],
                leases=[{"ref": "debian-xfce/l-1", "user": "alice"}])
    v = wm.build_view(st, [], None, now=1000.0)
    inst = [r for r in v.rows if r.kind == "instance"]
    assert [(r.text, r.right, r.extra["tag"], r.page) for r in inst] == [
        ("debian-xfce/l-1", "alice", "running", "instance/debian-xfce/l-1"),
        ("windows11", "alice", "running · kept", "instance/windows11/default")]
    assert inst[0].extra["since"] == "5m"
    assert not [r for r in v.rows if r.kind == "line"]            # not "leased:" again
    assert v.state == "busy"
    lab = wm.node_row({"name": "mac1", "kind": "node", "ok": True, "tests": [], "running": 2}, 0)
    assert (lab.status, lab.dot) == ("2 running", "live")


def test_a_tested_vm_keeps_its_running_line():
    """Its lease's who and since, as when nothing tests it: the row looks the same either way."""
    st = status(tests=[{"ref": "debian-xfce/l-1", "label": "sampleapp deploy", "user": "alice", "since": 990.0,
                        "progress": 15, "status": "deploy", "lease_user": "alice", "lease_since": 700.0, "kept": False}])
    [t] = [r for r in wm.build_view(st, [], None, now=1000.0).rows if r.kind == "test"]
    assert (t.text, t.right, t.extra["since"], t.extra["took"], t.extra["tag"]) == ("debian-xfce/l-1", "alice", "5m", "10s", "running")


def test_the_tray_is_on_by_default_where_there_is_a_desktop(tmp_path, monkeypatch):
    from wjtest import config
    from wjtest.desktop import widgetctl
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    monkeypatch.setenv("WJTEST_SERVICE_MANAGER", "systemd")
    monkeypatch.delenv("WJTEST_TRAY")
    monkeypatch.setattr(widgetctl.hostos, "MACOS", False)
    monkeypatch.setattr(widgetctl, "qt_python", lambda: "/usr/bin/python3")
    started = []
    monkeypatch.setattr(widgetctl, "start", lambda layout, app="widget": started.append(app))
    monkeypatch.setattr(widgetctl, "pids", lambda app="widget": [])
    layout = config.Layout(tmp_path / "home")
    entry = tmp_path / "xdg" / "autostart" / "wjtest-tray.desktop"
    # No desktop (a server): nothing.
    monkeypatch.setattr(widgetctl, "has_desktop", lambda: False)
    assert widgetctl.tray_default(layout) == [] and not entry.exists()
    # A desktop, nobody at it (booted, not logged in yet): at login from now on.
    monkeypatch.setattr(widgetctl, "has_desktop", lambda: True)
    monkeypatch.setattr(widgetctl, "session_env", lambda: None)
    notes = widgetctl.tray_default(layout)
    assert entry.exists() and "-m wjtest tray" in entry.read_text() and "starts at login" in notes[0]
    assert started == []
    # Someone at the desktop: started now too.
    monkeypatch.setattr(widgetctl, "session_env", lambda: {"DISPLAY": ":0"})
    assert widgetctl.tray_default(layout) == ["tray started"] and started == ["tray"]
    # Turned off (wjtest tray uninstall): left alone, for good.
    config.set_setting("host", "tray", "off")
    entry.unlink()
    assert widgetctl.tray_default(layout) == [] and not entry.exists()
    monkeypatch.setenv("WJTEST_TRAY", "off")
    config.set_setting("host", "tray", None)
    assert widgetctl.tray_default(layout) == []


def test_tray_uninstall_turns_the_default_off_and_install_on(tmp_path, monkeypatch):
    from wjtest.cli import clientcmds
    from wjtest import config
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    monkeypatch.setenv("WJTEST_SERVICE_MANAGER", "systemd")
    layout = config.Layout(tmp_path / "home")
    clientcmds.autostart("uninstall", layout, "tray")
    assert config.settings("host").get("tray") == "off"
    clientcmds.autostart("install", layout, "tray")
    assert "tray" not in config.settings("host")


def test_a_running_container_is_a_row_with_its_page():
    from wjtest.desktop import widgetmodel as wm
    st = {"running": [{"ref": "debian-13-xfce/term-proj-1a2b", "user": "", "since": 1000.0, "kept": False,
                       "container": "wjtest-debian-13-xfce-term-proj-1a2b"}]}
    rows = wm.machine_items(st, 1060.0)
    assert len(rows) == 1 and rows[0].text == "debian-13-xfce/term-proj-1a2b"
    assert rows[0].page == "running/container/wjtest-debian-13-xfce-term-proj-1a2b"
    assert rows[0].extra["tag"] == "running · container" and rows[0].extra["live"]


def test_a_group_is_one_row_however_many_nodes_it_has():
    from wjtest.run import grouppart
    each = [{"ref": f"image:x/{n}", "user": "", "since": 1000.0 + k, "container": f"wjtest-group-{n}"}
            for k, n in enumerate(["mesh-node30", "mesh-node2", "mesh-gateway", "mesh.lab-pc-node31"])]
    one = {"ref": "debian-13-xfce/term", "user": "", "since": 1.0, "container": "wjtest-debian-13-xfce-term"}
    folded = grouppart.folded([each[0], one, *each[1:]])
    assert [(x["ref"], x.get("nodes"), x["since"]) for x in folded] == [("mesh", 2, 1000.0), ("debian-13-xfce/term", None, 1.0), ("mesh", 1, 1003.0)]
    assert grouppart.folded(folded) == folded
    rows = wm.machine_items({"running": folded}, 1060.0)
    assert [(r.text, r.right, r.extra["tag"]) for r in rows] == [
        ("mesh", "", "group · 2 nodes"), ("debian-13-xfce/term", "", "running · container"), ("mesh", "from lab-pc", "group · 1 node")]
    # The counts say the same: one for a group on a computer.
    assert grouppart.entries([x["container"] for x in [*each, one]]) == 3


def test_a_terminals_work_is_shown():
    st = status(activity=[{"id": "a-1", "label": "image push", "user": "alice", "since": 0}],
                builds=[{"title": "building win/tools-1", "state": "running", "ref": "win/tools-1", "layer": True,
                         "since": 0, "user": "alice", "progress": 30, "status": "installing"}])
    rows = wm.build_view(status(), [], None).rows
    more = wm.build_view(st, [], None).rows
    text = [r.text for r in more]
    assert len(more) == len(rows) + 2 and "image push" in text and "win/tools-1" in text
    assert next(r for r in more if r.text == "win/tools-1").page == "instance/win/default"


def test_windows_desktop_session_counts_as_a_desktop(monkeypatch):
    # Its session's environment is {} (nothing to borrow): still a desktop, so the tray is set up.
    from wjtest.desktop import widgetctl
    from wjtest.host import hostos
    monkeypatch.setattr(hostos, "MACOS", False)
    monkeypatch.setattr(widgetctl, "session_env", lambda: {})
    assert widgetctl.has_desktop()
    monkeypatch.setattr(widgetctl, "session_env", lambda: None)
    monkeypatch.setattr(widgetctl, "Path", lambda p: type("P", (), {"is_dir": lambda self: False})())
    assert not widgetctl.has_desktop()


def test_a_tray_is_known_by_its_module_or_on_windows_by_wjtest_tray():
    from wjtest.desktop import widgetctl
    assert widgetctl.runs_app(["/usr/bin/python3", "-m", "wjtest.desktop.tray"], "tray")
    assert widgetctl.runs_app(["python", "-m", "wjtest.tray"], "tray")                     # from before desktop/
    assert widgetctl.runs_app(["C:\\py\\python.exe", "-m", "wjtest", "tray"], "tray")       # Windows: no exec
    assert not widgetctl.runs_app(["python", "-m", "wjtest", "tray", "install"], "tray")  # a command, not the tray
    assert not widgetctl.runs_app(["python", "-m", "wjtest", "tray"], "widget")
    assert not widgetctl.runs_app(["python", "-m", "wjtest", "daemon", "run"], "tray")


def test_ai_agents_in_the_widget():
    """wjtestd's agents (/status): a row each under this computer, the one asking first, in the
    header's summary too."""
    from wjtest.desktop import widgetmodel as wm
    now = 1000.0
    st = {"node": "n", "tests": [], "running": [], "leases": [], "queued": [], "builds": [], "resources": {},
          "agents": [{"agent": "claude-code:1", "vms": 0, "containers": 1, "jobs": 0, "asking": ["keeping a VM", "x"], "last": now - 30},
                     {"agent": "codex:2", "vms": 2, "containers": 0, "jobs": 1, "asking": [], "last": None}]}
    v = wm.build_view(st, [], None, now=now)
    rows = [r for r in v.rows if r.kind == "agent"]
    assert [(r.text, r.extra["tag"], r.right, r.page) for r in rows] == [
        ("claude-code", "asks: keeping a VM (+1)", "30s", "agents"), ("codex", "2 VMs · 1 job", "", "agents")]
    assert rows[0].extra["asking"] and rows[0].extra["depth"] == 1 and v.summary == "AI agent asks · claude-code"


def test_a_reinstall_keeps_the_qt_binding_the_tool_has_pyside6_first(monkeypatch):
    from importlib import metadata

    from wjtest.cli import clientcmds

    def have(*dists):
        def version(name):
            if name in dists:
                return "6.8.0"
            raise metadata.PackageNotFoundError(name)
        monkeypatch.setattr(metadata, "version", version)

    have("PyQt6", "PySide6-Essentials")
    assert clientcmds.tool_qt() == ["--with", "PySide6-Essentials"]
    have("PySide6")
    assert clientcmds.tool_qt() == ["--with", "PySide6"]
    have("PyQt6")
    assert clientcmds.tool_qt() == ["--with", "PyQt6"]
    have()
    assert clientcmds.tool_qt() == []
