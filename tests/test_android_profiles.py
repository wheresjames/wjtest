"""Android versions and device profiles: a device's hardware (mobile/profiles.py), its spec
(android-34:tablet), its Android version's environment, and its AVD made at its first start."""

import json
import subprocess

import pytest

from wjtest import config, ui
from wjtest.mobile import android, profiles


REAL_END_LEFTOVERS = android.end_leftovers     # before conftest's stand-in


def test_the_built_in_profiles_are_a_phone_a_small_phone_a_tablet_and_a_foldable():
    got = {p["id"]: p for p in profiles.listing()}
    assert list(got) == ["phone", "small-phone", "tablet", "foldable"]
    assert all(p["builtin"] and p["memory"] >= 2560 and p["cpus"] >= 2 for p in got.values())
    assert got["phone"]["device"] == "pixel_6" and got["tablet"]["device"] == "pixel_tablet"
    assert profiles.get("") == got["phone"]                                        # the default
    assert profiles.need_mb(got["phone"]) == android.DEVICE_MB                  # the environment's own device


def test_a_computers_own_profile_is_checked_saved_and_removed():
    with pytest.raises(ValueError, match="the environment's own device"):
        profiles.put("phone", {"device": "pixel_9", "memory": 4096, "cpus": 4, "storage": 8})
    with pytest.raises(ValueError, match="lower-case"):
        profiles.put("My Phone", {"device": "pixel_9", "memory": 4096, "cpus": 4, "storage": 8})
    with pytest.raises(ValueError, match="memory: 2560 to 16384"):
        profiles.put("big", {"device": "pixel_9", "memory": 99999, "cpus": 4, "storage": 8})
    with pytest.raises(ValueError, match="both, or neither"):
        profiles.put("big", {"device": "pixel_9", "memory": 4096, "cpus": 4, "storage": 8, "width": 1080})
    with pytest.raises(ValueError, match="device definitions"):
        profiles.put("big", {"device": "pixel 9; rm", "memory": 4096, "cpus": 4, "storage": 8})
    p = profiles.put("big", {"device": "pixel_9", "memory": "6144", "cpus": "6", "storage": "16", "width": "1440",
                             "height": "3120", "density": "", "label": "A big phone"})
    assert {k: p[k] for k in ("device", "memory", "cpus", "storage", "width", "height", "density", "label", "builtin")} == {
        "device": "pixel_9", "memory": 6144, "cpus": 6, "storage": 16, "width": 1440, "height": 3120, "density": 0,
        "label": "A big phone", "builtin": False}
    assert [x["id"] for x in profiles.listing()][-1] == "big" and profiles.get("big") == p     # read again from config.toml
    with pytest.raises(ValueError, match="built-in"):
        profiles.remove("phone")
    profiles.remove("big")
    with pytest.raises(ValueError, match="no Android device profile 'big'"):
        profiles.get("big")


def test_a_profile_is_made_again_when_its_hardware_changes():
    p = profiles.get("tablet")
    assert profiles.stamp(p, 35) == profiles.stamp(dict(p, label="other"), 35)         # its label isn't hardware
    assert profiles.stamp(p, 35) != profiles.stamp(dict(p, memory=6144), 35) != profiles.stamp(p, 34)


def test_a_device_spec_names_its_android_version_and_its_profile():
    assert (android.api_of("android-34:tablet"), android.profile_of("android-34:tablet")) == (34, "tablet")
    assert android.profile_of("android-35") == "" and android.profile_of("android-35:phone") == ""   # the default
    assert android.device_spec(36, "foldable") == "android-36:foldable" and android.device_spec(35, "phone") == "android-35"
    assert (android.avd(35), android.avd(34, "tablet")) == ("wjtest-35", "wjtest-34-tablet")
    with pytest.raises(ui.Fatal, match="no Android device profile 'huge'.*phone, small-phone, tablet, foldable"):
        android.profile_of("android-35:huge")
    assert android.DEVICE_REF_RE.match("android-34:tablet@host/emulator-5600")


def test_android_versions_are_the_emulator_toolsets_own():
    """recipes/toolsets.toml's android-emulator says them: its version the default, first."""
    from wjtest import toolsets
    offered = [v["version"] for v in toolsets.offered("android-emulator")]
    assert android.API_LEVELS[0] == android.DEFAULT_API == int(toolsets.default_version("android-emulator"))
    assert sorted(android.API_LEVELS) == sorted(int(v) for v in offered)
    assert android.VERSION_NAMES[android.DEFAULT_API] == f"Android {android.DEFAULT_API - 20}"


def test_a_toolset_takes_only_the_versions_it_declares(monkeypatch, tmp_path):
    from wjtest import toolsets
    from wjtest.catalog import toolversions
    monkeypatch.setattr(toolversions, "_cache_file", lambda: tmp_path / "v.json")
    p = toolsets.plan(["android-sdk", "android-emulator=34"], "apt", "", "amd64")
    assert next(st for st in p.steps if st.id == "android-emulator").env["VERSION"] == "34"
    with pytest.raises(ValueError, match="no android-emulator version 21"):
        toolsets.plan(["android-sdk", "android-emulator=21"], "apt", "", "amd64")
    row = next(t for t in toolsets.listing() if t["id"] == "android-emulator")
    assert row["default_version"] == "35" and row["offered"][0] == {"version": "36", "name": "Android 16"}
    assert row["method"]["conda-linux"] == "script" and "conda-linux" not in row["why_not"]   # on a computer too


def test_each_android_version_is_an_environment_of_its_own(monkeypatch):
    """The default the named android-emulator environment; another its toolsets with the
    emulator's version, each its own key."""
    from wjtest import hostenvs
    from wjtest.containers import envs
    monkeypatch.setattr(envs, "_builtin", None)                  # wjtest's own environments
    default = android.env_request(android.DEFAULT_API)
    assert default == hostenvs.request(android.ENV)
    k34, k36 = hostenvs.key(android.env_request(34)), hostenvs.key(android.env_request(36))
    assert len({hostenvs.key(default), k34, k36}) == 3
    # The named environment with the version: the same environment as its toolsets with it, and
    # the default's version given is the default.
    assert android.env_name(34) == "android-emulator+android-emulator=34"
    assert android.env_request(34) == hostenvs.request(tools=["android-sdk", "android-emulator=34"])
    assert android.env_request(34) == hostenvs.request(android.ENV, tools=["android-emulator=34"])
    assert hostenvs.key(hostenvs.request(android.ENV, tools=["android-emulator=35"])) == hostenvs.key(default)


class FakeEnv:
    name = "android-sdk-android-emulator-0123456789ab"

    def __init__(self, path):
        self.path = path
        self.prefix = path / "env"
        (path / "basics").mkdir(parents=True, exist_ok=True)


def test_a_profiles_device_is_made_at_its_first_start_and_started_from_its_own_avd(monkeypatch, tmp_path):
    """The make script run once (its AVD and snapshot in the environment's profiles/), again only
    when the profile changed, and never under a device running from it as it was."""
    from wjtest import hostenvs
    layout = config.Layout(tmp_path / "home")
    he = FakeEnv(tmp_path / "env")
    monkeypatch.setattr(hostenvs, "environ", lambda he, layout=None, **k: {"PATH": "/x", "ANDROID_AVD_HOME": str(tmp_path / "env-avd")})
    monkeypatch.setattr(hostenvs.HostEnv, "complete", property(lambda self: True))
    monkeypatch.setattr(android, "_port_free", lambda p: True)
    monkeypatch.setattr(android, "available_mb", lambda: 16000)
    monkeypatch.setattr(android, "desktop_session", lambda: None)
    made, cleared = [], []
    monkeypatch.setattr(android, "end_leftovers", lambda avd, layout, wait_s=0, within="": cleared.append((avd, wait_s, within)))

    def run(argv, input=None, env=None, **k):
        if input and b"avdmanager" in input:             # the make script: its AVD, its snapshot
            made.append((argv[-1], env["ANDROID_AVD_HOME"] if "ANDROID_AVD_HOME" in env else ""))
            (android.profiles_dir(he) / "wjtest-35-tablet.avd" / "snapshots" / "default_boot").mkdir(parents=True, exist_ok=True)
        return subprocess.CompletedProcess(argv, 0, b"1\n", b"")
    monkeypatch.setattr(android.subprocess, "run", run)
    started = []

    class P:
        pid = 900
    monkeypatch.setattr(android.subprocess, "Popen", lambda argv, **k: started.append((argv, k["env"])) or P())
    monkeypatch.setattr(android, "_group_alive", lambda pg: pg == 900)
    monkeypatch.setattr(android.time, "sleep", lambda s: None)
    dev = android.Device(android.LocalHost(he, layout, profile="tablet"), 35, "tablet")
    dev.start(window=False, holder="alice")
    assert len(made) == 1 and "AVD=wjtest-35-tablet" in made[0][0] and "DEVICE=pixel_tablet" in made[0][0]
    assert "MEMORY=4096" in made[0][0]
    # Its qemu, should it outlive the script, ended (given time to save) before the device
    # starts from that AVD, and any other left over then.
    assert cleared == [("wjtest-35-tablet", 300, str(he.path)), ("wjtest-35-tablet", 0, str(he.path))]
    argv, env = started[-1]
    assert argv[argv.index("-avd") + 1] == "wjtest-35-tablet" and env["ANDROID_AVD_HOME"] == str(android.profiles_dir(he))
    rec = json.loads((layout.state / "android" / "devices" / f"{dev.serial}.json").read_text())
    assert (rec["device"], rec["profile"]) == ("android-35:tablet", "tablet")
    assert android.LocalHost.current(layout, dev.serial).profile == "tablet"           # its record says so
    android.LocalHost(he, layout, profile="tablet").make_profile(35, "tablet")
    assert len(made) == 1                                                                # made already
    # The profile's hardware changed (a computer's own, say): not while its device runs.
    monkeypatch.setattr(profiles, "get", lambda pid: dict(profiles.builtin()["tablet"], memory=6144))
    with pytest.raises(ui.Fatal, match="stop it first"):
        android.LocalHost(he, layout, profile="tablet").make_profile(35, "tablet")
    monkeypatch.setattr(android, "_group_alive", lambda pg: False)
    android.LocalHost(he, layout, profile="tablet").make_profile(35, "tablet")
    assert len(made) == 2 and "MEMORY=6144" in made[1][0]


def test_a_device_of_a_profile_needs_the_memory_of_its_profile(monkeypatch, tmp_path):
    from wjtest import hostenvs
    layout = config.Layout(tmp_path / "home")
    he = FakeEnv(tmp_path / "env")
    monkeypatch.setattr(hostenvs, "environ", lambda he, layout=None, **k: {"PATH": "/x"})
    monkeypatch.setattr(android, "_port_free", lambda p: True)
    monkeypatch.setattr(android, "available_mb", lambda: 3500)         # a phone's 3 GB, not a tablet's 4.5
    with pytest.raises(ui.Fatal, match="not enough memory"):
        android.LocalHost(he, layout, profile="tablet").launch(["-avd", "wjtest-35-tablet"], window=False)


def test_a_vms_device_of_any_android_version_stands_on_that_versions_environment(monkeypatch):
    from wjtest.containers import envs
    from wjtest.run import targets as T
    monkeypatch.setattr(envs, "_builtin", None)                  # wjtest's own environments
    t = T._resolve("android-34:tablet@vm:debian-xfce", config.Layout())
    assert (t.api, t.profile, t.named.env) == (34, "tablet", "android-emulator+android-emulator=34")
    assert t.named.request["toolsets"] == ["android-sdk", "android-emulator=34"]
    assert T._resolve("android-35@vm:debian-xfce", config.Layout()).named.env == "android-emulator"   # the default as it was


def test_android_versions_and_profiles_are_listed_and_edited_by_someone_with_control(tmp_path, monkeypatch):
    import asyncio

    from test_daemon import client_for, fake_command

    from wjtest.daemon import server
    from wjtest.daemon.api import container_layers as ct
    layout = config.Layout(tmp_path / "home")
    monkeypatch.setattr(config, "Layout", lambda root=None: layout)
    config.set_setting("engines", "physical", "on")
    monkeypatch.setattr(android, "installed_apis", lambda layout=None: {35: "android-sdk-android-emulator-0123"})
    monkeypatch.setattr(android, "available_mb", lambda: 9000)
    who = {"c": server.Caller("bob", admin=False, remote=True)}
    monkeypatch.setattr(ct, "caller", lambda _r: who["c"])
    monkeypatch.setattr(server, "caller", lambda _r: who["c"])
    d = server.Daemon(layout, capacity_mb=1000, command=fake_command, ui_port=0)
    body = {"device": "pixel_9", "memory": 4096, "cpus": 4, "storage": 8}

    async def go():
        c, h = await client_for(d)
        try:
            got = await (await c.get("/api/v1/android/devices", headers=h)).json()
            assert [(v["api"], v["name"], bool(v["env"]), v["default"]) for v in got["versions"]] == [
                (36, "Android 16", False, False), (35, "Android 15", True, True), (34, "Android 14", False, False),
                (33, "Android 13", False, False)]
            assert [v["spec"] for v in got["versions"]][1:3] == ["android-emulator", "android-emulator+android-emulator=34"]
            assert [p["id"] for p in got["profiles"]][:1] == ["phone"] and got["profiles"][0]["need_mb"] == 3072
            assert got["can_edit"] is False and got["free_mb"] == 9000
            assert (await c.put("/api/v1/android/profiles/big", headers=h, json=body)).status == 403
            who["c"] = server.Caller("root", admin=True, remote=False)
            r = await c.put("/api/v1/android/profiles/big", headers=h, json=body)
            assert r.status == 200 and (await r.json())["need_mb"] == 4608
            assert (await c.put("/api/v1/android/profiles/phone", headers=h, json=body)).status == 400
            r = await c.put("/api/v1/android/profiles/tablet", headers=h, json={**body, "level": "lab"})
            assert r.status == 200 and (await r.json())["level"] == "lab"           # in place of the built-in one
            assert (await c.delete("/api/v1/android/profiles/tablet?level=lab", headers=h)).status == 200
            got = await (await c.get("/api/v1/android/devices", headers=h)).json()
            assert got["can_edit"] and "big" in [p["id"] for p in got["profiles"]]
            assert (await c.delete("/api/v1/android/profiles/big", headers=h)).status == 200
            assert (await c.delete("/api/v1/android/profiles/big", headers=h)).status == 404
        finally:
            await c.close()
    asyncio.run(go())


def test_a_kept_device_may_be_started_by_its_owner_or_someone_with_control(tmp_path, monkeypatch):
    import asyncio
    import json

    from test_daemon import client_for, fake_command

    from wjtest.daemon import server
    from wjtest.daemon.api import container_layers as ct
    layout = config.Layout(tmp_path / "home")
    monkeypatch.setattr(config, "Layout", lambda root=None: layout)
    config.set_setting("engines", "physical", "on")
    k = layout.root / "android" / "kept" / "k1"
    k.mkdir(parents=True)
    (k / "kept.json").write_text(json.dumps({"device": "android-35", "env": "e", "made": 1, "owner": "alice"}))
    monkeypatch.setattr(android, "host_devices", lambda layout=None: [])
    monkeypatch.setattr(android, "available_mb", lambda: 9000)
    who = {"c": server.Caller("bob", admin=False, remote=True)}
    monkeypatch.setattr(ct, "caller", lambda _r: who["c"])
    monkeypatch.setattr(server, "caller", lambda _r: who["c"])
    d = server.Daemon(layout, capacity_mb=1000, command=fake_command, ui_port=0)

    async def go():
        c, h = await client_for(d)
        try:
            out = []
            for c_ in (server.Caller("bob", admin=False, remote=True), server.Caller("bob", admin=True, remote=True),
                       server.Caller("alice", admin=False, remote=True)):
                who["c"] = c_
                kept = (await (await c.get("/api/v1/host-devices", headers=h)).json())["kept"]
                out.append((kept[0]["mine"], kept[0]["may_start"]))
            return out
        finally:
            await c.close()
    assert asyncio.run(go()) == [(False, False), (False, True), (True, True)]


def test_a_device_on_the_computer_is_refused_past_wjtests_memory(tmp_path, monkeypatch):
    import asyncio

    from test_daemon import client_for, fake_command

    from wjtest.daemon import server
    from wjtest.daemon.api import container_layers as ct
    layout = config.Layout(tmp_path / "home")
    monkeypatch.setattr(config, "Layout", lambda root=None: layout)
    config.set_setting("engines", "devices", "on")
    who = server.Caller("root", admin=True, remote=False)
    monkeypatch.setattr(ct, "caller", lambda _r: who)
    monkeypatch.setattr(server, "caller", lambda _r: who)
    monkeypatch.setattr(android, "installed_on_host", lambda *a, **k: (_ for _ in ()).throw(AssertionError("not reached")))
    d = server.Daemon(layout, capacity_mb=3000, command=fake_command, ui_port=0)

    async def go():
        c, h = await client_for(d)
        try:
            r = await c.post("/api/v1/host-devices", headers=h, json={"device": "android-35"})
            return r.status, await r.text()
        finally:
            await c.close()
    status, text = asyncio.run(go())
    assert status == 400 and "wjtest's memory" in text and "takes 3072 MB" in text


def test_an_emulator_no_device_of_wjtests_is_is_a_leftover(monkeypatch, tmp_path):
    layout = config.Layout(tmp_path / "home")
    ps = ("  101 /env/emulator/qemu/qemu-system-aarch64-headless -avd wjtest-35-tablet -port 5680 -no-window\n"
          "  102 /env/emulator/qemu/qemu-system-aarch64-headless -avd wjtest-35-tablet -port 5600 -read-only\n"
          "  103 /env/emulator/qemu/qemu-system-aarch64-headless -avd wjtest-35 -port 5682 -no-window\n"
          "  104 vim notes-avd\n")
    monkeypatch.setattr(android.procgroup, "WINDOWS", False)
    monkeypatch.setattr(android.subprocess, "run", lambda argv, **k: subprocess.CompletedProcess(argv, 0, ps, ""))
    monkeypatch.setattr(android, "host_devices", lambda layout: [{"serial": "emulator-5600"}])
    assert android.leftovers("wjtest-35-tablet", layout) == [101]      # 5600 is a device of wjtest's
    assert android.leftovers("wjtest-35-tablet", layout, within="/env") == [101]
    assert android.leftovers("wjtest-35-tablet", layout, within="/another-env") == []    # its own AVD of that name
    killed = []
    monkeypatch.setattr(android.os, "kill", lambda pid, sig: killed.append(pid))
    monkeypatch.setattr(android.time, "sleep", lambda s: None)
    REAL_END_LEFTOVERS("wjtest-35-tablet", layout)
    assert killed == [101]
