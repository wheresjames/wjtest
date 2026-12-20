"""Device definitions in toolsets (mobile/drivers.py) and toolsets of the user's own
(usertoolsets.py): a driver's contract, the catalog, the review before a build here, and a
definition brought to another computer."""

from __future__ import annotations

import asyncio
import json
import subprocess

import pytest

from wjtest import config, hostenvs, toolsets, ui, usertoolsets
from wjtest.hostenvs import devices_usable          # the real one (conftest stands in for it)
from wjtest.mobile import drivers, profiles

TOOL = """label = "My tool"

[conda-linux]
script = "host-mytool.sh"
version = "1.2"
url = "https://example.com/mytool-{version}.tar.gz"
sha256 = "0000000000000000000000000000000000000000000000000000000000000000"
path = ["opt/mytool/bin"]
check = "mytool --version"
"""


@pytest.fixture(autouse=True)
def _nothing_brought(monkeypatch):
    monkeypatch.setattr(usertoolsets, "BROUGHT", {})


def _add(tmp_path, tid="mytool", script="echo installing\n"):
    (tmp_path / "t.toml").write_text(TOOL)
    (tmp_path / "host-mytool.sh").write_text(script)
    import tomllib
    return usertoolsets.add(tid, tomllib.loads(TOOL), {"host-mytool.sh": tmp_path / "host-mytool.sh"})


# ---- device definitions -------------------------------------------------------------------------

def test_the_android_emulator_toolset_defines_its_devices():
    d = drivers.definition("android-emulator")
    assert (d["driver"], d["contract"], d["default"], d["overhead_mb"]) == ("android", 1, "phone", 512)
    assert list(d["presets"]) == ["phone", "small-phone", "tablet", "foldable"]
    assert profiles.builtin()["tablet"]["memory"] == 4096 and profiles.LIMITS["memory"] == (2560, 16384)
    assert drivers.start_args(d, "wjtest-35", read_only=True)[:4] == ["emulator", "-avd", "wjtest-35", "-read-only"]
    assert "-read-only" not in drivers.start_args(d, "wjtest-35-k1", read_only=False)     # a kept device keeps its state
    assert drivers.make_script(d).name == "android-device.sh" and drivers.with_devices() == ["android-emulator"]


@pytest.mark.parametrize("change, says", [
    ({"driver": "android@2"}, "this wjtest's android driver is android@1"),
    ({"driver": "ios@1"}, "no device driver ios"),
    ({"driver": "android"}, "<driver>@<contract>"),
    ({"start": ["emulator", "{port}"]}, "no {port}"),
    ({"default": "watch"}, "default names one of its presets"),
    ({"limits": {"memory": [4096, 1024]}}, "[lowest, highest]"),
])
def test_a_device_definition_this_wjtest_cant_use_says_why(change, says):
    d = {**toolsets.builtin_catalog()["android-emulator"]["device"], **change}
    with pytest.raises(drivers.DefinitionError, match=says.replace("[", r"\[").replace("{", r"\{")):
        drivers.check("tv-emulator", d)


def test_the_driver_probes_an_environment():
    defn = drivers.definition("android-emulator")

    def run(have):
        return lambda cmd: subprocess.CompletedProcess(cmd, 0 if any(h in cmd for h in have) else 1, b"", b"adb: broken\n")
    assert drivers.probe(defn, run(["adb", "emulator"]))[0] is True
    ok, why = drivers.probe(defn, run(["adb"]))
    assert not ok and why.startswith("emulator not in the environment")
    ok, why = drivers.probe(defn, lambda cmd: subprocess.CompletedProcess(cmd, 0 if "command -v" in cmd else 1, b"", b"adb: broken\n"))
    assert not ok and "`adb version` failed: adb: broken" in why


def test_an_environment_built_before_the_check_is_checked_at_its_first_device(tmp_path, monkeypatch):
    he = hostenvs.HostEnv("android-emulator-abc", tmp_path / "e")
    he.path.mkdir()
    he.record_file.write_text(json.dumps({"name": he.name, "path": [], "env": {}}))
    monkeypatch.setattr(hostenvs, "run", lambda he_, cmd, layout=None, **k: subprocess.CompletedProcess(cmd, 0 if "adb" in cmd else 1, b"", b""))
    ok, why = devices_usable(he, "android-emulator")
    assert not ok and "emulator not in the environment" in why
    assert he.record()["devices"]["android-emulator"]["driver"] == "android@1"          # kept: not asked again
    monkeypatch.setattr(hostenvs, "run", lambda *a, **k: (_ for _ in ()).throw(AssertionError("asked again")))
    assert devices_usable(he, "android-emulator") == (False, why)


# ---- a toolset of the user's own ----------------------------------------------------------------

def test_a_users_toolset_joins_the_catalog_with_its_own_script(tmp_path):
    t = _add(tmp_path)
    assert (t["group"], t["_origin"]) == ("Custom", "this computer")
    assert "mytool" in toolsets.catalog() and "mytool" not in toolsets.builtin_catalog()
    p = toolsets.plan(["mytool"], "conda-linux", arch="amd64")
    assert [s.script for s in p.steps] == ["host-mytool.sh"]
    assert toolsets.script_files(p)["host-mytool.sh"] == usertoolsets.scripts_dir() / "host-mytool.sh"
    assert [r for r in toolsets.listing() if r["id"] == "mytool"][0]["custom"] == "this computer"


def test_a_users_toolset_is_checked(tmp_path):
    with pytest.raises(ValueError, match="built-in toolset"):
        usertoolsets.add("cmake", {"label": "x"}, {})
    with pytest.raises(ValueError, match="unknown key scrpt"):
        usertoolsets.add("x1", {"label": "x", "scrpt": "a.sh"}, {})
    with pytest.raises(ValueError, match="isn't in"):
        usertoolsets.add("x2", {"label": "x", "script": "missing.sh"}, {})
    with pytest.raises(ValueError, match="one of wjtest's licences"):
        usertoolsets.add("x3", {"label": "x", "accept": "mine"}, {})
    config.set_setting("toolsets", "x4", {"label": "x", "requires": ["nothing"]})
    config.set_setting("toolsets", "mirrors", {"https://github.com/": "https://mirror.example/"})
    assert "x4" in usertoolsets.own()[1] and "mirrors" not in usertoolsets.own()[1]       # wrong ones said, not used
    assert "x4" not in toolsets.catalog()


def test_its_script_is_reviewed_before_it_runs_here_and_again_after_a_change(tmp_path):
    _add(tmp_path)
    with pytest.raises(ui.Fatal, match="wjtest toolset review mytool"):
        usertoolsets.need_reviewed(["mytool", "cmake"])
    assert "echo installing" in usertoolsets.text("mytool")
    usertoolsets.mark_reviewed("mytool")
    usertoolsets.need_reviewed(["mytool"])
    req = {"toolsets": ["mytool"], "packages": []}
    before = hostenvs.key(req, "conda-linux", "amd64")
    (usertoolsets.scripts_dir() / "host-mytool.sh").write_text("echo something else\n")
    with pytest.raises(ui.Fatal, match="changed since it was reviewed"):
        usertoolsets.need_reviewed(["mytool"])
    assert hostenvs.key(req, "conda-linux", "amd64") != before          # another environment, beside the old
    assert hostenvs.key({"toolsets": ["cmake"], "packages": []}, "conda-linux", "amd64") == \
        hostenvs.key({"toolsets": ["cmake"], "packages": []}, "conda-linux", "amd64")


def test_a_definition_goes_to_another_computer_with_the_request(tmp_path, monkeypatch):
    _add(tmp_path)
    with pytest.raises(ui.Fatal, match="review"):
        usertoolsets.bundle(["mytool"])
    usertoolsets.mark_reviewed("mytool")
    got = usertoolsets.bundle(["mytool", "cmake"])
    assert list(got) == ["mytool"] and got["mytool"]["scripts"] == {"host-mytool.sh": "echo installing\n"}
    # The node: kept in its state, used by the request's checks and its job, never its own.
    node = config.Layout(tmp_path / "node")
    config.set_setting("toolsets", "mytool", None)
    dirs = usertoolsets.receive(got, "alice", node)
    assert "mytool" not in toolsets.catalog()
    with usertoolsets.using(dirs):
        assert toolsets.catalog()["mytool"]["_origin"] == "from alice"
        usertoolsets.need_reviewed(["mytool"])                          # reviewed where it came from
    assert "mytool" not in toolsets.catalog()
    monkeypatch.setenv(usertoolsets.ENV, json.dumps(dirs))
    usertoolsets.load_from_env()
    assert toolsets.script_path("mytool", "host-mytool.sh").read_text() == "echo installing\n"
    with pytest.raises(ValueError, match="script"):
        usertoolsets.receive({"bad": {"entry": {"label": "x"}, "scripts": {"../x.sh": ""}}}, "alice", node)


def test_a_node_takes_toolsets_only_from_a_computer_with_control(tmp_path, monkeypatch):
    from test_daemon import client_for, fake_command

    from wjtest.daemon import server
    from wjtest.daemon.api import container_layers as ct
    _add(tmp_path)
    usertoolsets.mark_reviewed("mytool")
    defs = usertoolsets.bundle(["mytool"])
    config.set_setting("toolsets", "mytool", None)
    who = {"c": server.Caller("bob", admin=False, remote=True)}
    monkeypatch.setattr(ct, "caller", lambda _r: who["c"])
    monkeypatch.setattr(server, "caller", lambda _r: who["c"])
    d = server.Daemon(config.Layout(tmp_path / "home"), capacity_mb=4000, command=fake_command, ui_port=0)
    jobs = []
    monkeypatch.setattr(d, "submit_command", lambda argv, *a, **k: jobs.append((argv, k.get("job_env"))) or {"id": "j-1"})

    async def go():
        c, h = await client_for(d)
        try:
            body = {"toolsets": ["mytool"], "toolsets_defs": defs}
            assert (await c.post("/api/v1/hostenvs", json=body, headers=h)).status == 403      # no control here
            who["c"] = server.Caller("alice", admin=True, remote=True)
            r = await c.post("/api/v1/hostenvs", json=body, headers=h)
            assert r.status == 200, await r.text()
            argv, env = jobs[-1]
            assert argv[:3] == ["hostenv", "build", "--toolsets"] and json.loads(env[usertoolsets.ENV])
            config.set_setting("node", "toolsets_from_others", False)
            r = await c.post("/api/v1/hostenvs", json=body, headers=h)
            assert r.status == 409 and "takes no toolsets from other computers" in await r.text()
        finally:
            await c.close()
    asyncio.run(go())


def test_the_toolset_command(tmp_path, capsys, monkeypatch):
    from wjtest.cli import toolsetcmds
    (tmp_path / "t.toml").write_text(TOOL)
    (tmp_path / "host-mytool.sh").write_text("echo hi\n")
    assert toolsetcmds.command(["add", "mytool", "--from", str(tmp_path / "t.toml"), "--script", str(tmp_path / "host-mytool.sh")]) == 0
    assert "wjtest toolset review mytool" in capsys.readouterr().out
    toolsetcmds.command(["list", "--custom"])
    assert "not reviewed" in capsys.readouterr().out
    assert toolsetcmds.command(["review", "mytool", "--yes"]) == 0
    assert "echo hi" in capsys.readouterr().out
    toolsetcmds.command(["show", "android-emulator"])
    assert "driver android@1" in capsys.readouterr().out
    monkeypatch.setenv("CLAUDECODE", "1")
    from wjtest import agents
    if agents.current():
        with pytest.raises(agents.NotAllowed):
            toolsetcmds.command(["remove", "mytool"])
        monkeypatch.delenv("CLAUDECODE")
    assert toolsetcmds.command(["remove", "mytool"]) == 0 and "mytool" not in toolsets.catalog()


# ---- the Toolsets page --------------------------------------------------------------------------

def test_every_built_in_definition_reads_back_from_its_toml():
    import tomllib
    for tid in toolsets.builtin_catalog():
        d = usertoolsets.detail(tid)
        assert tomllib.loads(d["toml"]) == d["entry"], tid
    d = usertoolsets.detail("android-emulator")
    assert d["device"]["driver"] == "android" and "tablet" in d["device"]["presets"]
    assert len({s["name"] for s in d["scripts"]}) == len(d["scripts"]) and "android-device.sh" in {s["name"] for s in d["scripts"]}


def test_the_editor_saves_a_definition_with_its_scripts(tmp_path):
    with pytest.raises(ValueError, match="doesn't name it"):
        usertoolsets.save("mytool", TOOL, {"other.sh": "true\n"}, new=True)
    with pytest.raises(ValueError, match="host-mytool.sh isn't given"):
        usertoolsets.save("mytool", TOOL, {}, new=True)
    with pytest.raises(ValueError, match="isn't TOML"):
        usertoolsets.save("mytool", "label = ", {}, new=True)
    assert "mytool" not in usertoolsets.own()[0]                 # nothing written when it's wrong
    usertoolsets.save("mytool", TOOL, {"host-mytool.sh": "echo one\n"}, new=True)
    assert (usertoolsets.scripts_dir() / "host-mytool.sh").read_text() == "echo one\n"
    assert usertoolsets.review_state("mytool") == "new"
    with pytest.raises(ValueError, match="already a toolset mytool"):
        usertoolsets.save("mytool", TOOL, {}, new=True)
    usertoolsets.mark_reviewed("mytool")
    # A change keeps the scripts not given, and asks for the review again.
    usertoolsets.save("mytool", TOOL.replace('"1.2"', '"1.3"'), {}, new=False)
    assert usertoolsets.review_state("mytool") == "changed"
    assert (usertoolsets.scripts_dir() / "host-mytool.sh").read_text() == "echo one\n"
    d = usertoolsets.detail("mytool")
    assert d["review"] == "changed" and d["scripts"] == [{"name": "host-mytool.sh", "text": "echo one\n"}]
    assert usertoolsets.page()[0] == {"id": "mytool", "label": "My tool", "group": "Custom", "review": "changed"}


def test_a_toolset_is_changed_and_accepted_by_this_computers_user_only(tmp_path, monkeypatch):
    from test_daemon import client_for, fake_command

    from wjtest.daemon import server
    d = server.Daemon(config.Layout(tmp_path / "home"), capacity_mb=4000, command=fake_command, ui_port=0)

    async def go():
        c, h = await client_for(d)
        try:
            body = {"toml": TOOL, "scripts": {"host-mytool.sh": "echo hi\n"}, "new": True}
            r = await c.put("/api/v1/toolsets/mytool", json=body, headers={**h, "X-Wjtest-Agent": "some-agent"})
            assert r.status == 403 and r.headers["X-Wjtest-Code"] == "refused"
            r = await c.put("/api/v1/toolsets/mytool", json={**body, "scripts": {}}, headers=h)
            assert r.status == 422 and "isn't given" in await r.text()
            r = await c.put("/api/v1/toolsets/mytool", json=body, headers=h)
            assert r.status == 200 and (await r.json())["review"] == "new"
            got = await (await c.get("/api/v1/toolsets/mytool", headers=h)).json()
            assert (await c.post("/api/v1/toolsets/mytool/review", json={"digest": "0" * 16}, headers=h)).status == 409
            r = await c.post("/api/v1/toolsets/mytool/review", json={"digest": got["digest"]}, headers={**h, "X-Wjtest-Agent": "some-agent"})
            assert r.status == 403
            assert (await c.post("/api/v1/toolsets/mytool/review", json={"digest": got["digest"]}, headers=h)).status == 200
            assert (await (await c.get("/api/v1/toolsets/own", headers=h)).json())[0]["review"] == "accepted"
            assert (await c.get("/api/v1/toolsets/nothing", headers=h)).status == 404
            assert (await c.delete("/api/v1/toolsets/mytool", headers=h)).status == 200
            assert "mytool" not in usertoolsets.own()[0]
        finally:
            await c.close()
    asyncio.run(go())


def test_every_built_in_toolset_can_be_copied_as_this_computers_own(tmp_path):
    # As the page's Copy does: its definition, its scripts under their own names.
    for tid in toolsets.builtin_catalog():
        d = usertoolsets.detail(tid)
        text, scripts = d["toml"], {}
        for s in d["scripts"]:
            name = s["name"].rsplit("/", 1)[-1]
            text = text.replace(json.dumps(s["name"]), json.dumps(name))
            scripts[name] = s["text"]
        usertoolsets.save(f"{tid}-custom"[:32], text, scripts, new=True)
    assert len(usertoolsets.own()[0]) == len(toolsets.builtin_catalog()) and not usertoolsets.own()[1]
