"""Device presets at three levels (built in, the lab's, this computer's), what a request to another
computer carries, the toolset's make script making the default device too, and the driver's check
of an environment built in a VM."""

from __future__ import annotations

import subprocess
from types import SimpleNamespace

import pytest

from wjtest import config, toolsets
from wjtest.mobile import drivers, profiles

BIG = {"device": "pixel_tablet", "memory": 6144, "cpus": 6, "storage": 16}


def test_the_nearest_preset_of_a_name_is_used():
    assert profiles.get("tablet")["level"] == "builtin"
    profiles.put("tablet", {**BIG, "memory": 5120}, "lab")
    got = profiles.get("tablet")
    assert (got["level"], got["memory"], got["overrides"]) == ("lab", 5120, ["builtin"])
    profiles.put("tablet", BIG, "computer")
    got = profiles.get("tablet")
    assert (got["level"], got["memory"], got["overrides"]) == ("computer", 6144, ["lab", "builtin"])
    rows = {p["id"]: p for p in profiles.listing()}
    assert list(rows).count("tablet") == 1 and rows["tablet"]["level"] == "computer"
    profiles.remove("tablet", "computer")
    assert profiles.get("tablet")["level"] == "lab"            # the next nearest again
    with pytest.raises(ValueError, match="built-in profile"):
        profiles.remove("small-phone", "lab")


def test_the_default_preset_is_the_environments_own_at_every_level():
    for level in ("lab", "computer"):
        with pytest.raises(ValueError, match="the environment's own device"):
            profiles.put("phone", BIG, level)
    with pytest.raises(ValueError, match="level"):
        profiles.put("big", BIG, "everywhere")


def test_only_the_labs_presets_go_with_a_request_to_another_computer():
    profiles.put("big", BIG, "computer")
    assert profiles.carried("big") == {}                       # this computer's hardware's, not the other's
    assert profiles.carried("tablet") == {}                    # built in: the other has it
    profiles.put("big", {**BIG, "label": "Big tablet"}, "lab")
    assert profiles.carried("big") == {"big": {**BIG, "width": 0, "height": 0, "density": 0, "label": "Big tablet"}}


def test_a_node_keeps_the_labs_presets_a_request_brought_below_its_own():
    assert profiles.receive({"wall": {**BIG, "label": "Wall tablet"}}, "alice") == ["wall"]
    got = profiles.get("wall")
    assert (got["level"], got["from"], got["memory"], got["label"]) == ("lab", "alice", 6144, "Wall tablet")
    profiles.put("wall", {**BIG, "memory": 4096}, "lab")          # its own definition of the lab's
    assert profiles.get("wall")["memory"] == 4096
    profiles.put("wall", {**BIG, "memory": 3072}, "computer")
    assert profiles.get("wall")["memory"] == 3072
    for bad, why in (({"phone": BIG}, "the environment's own"), ({"Big One": BIG}, "lower-case"),
                     ({"huge": {**BIG, "memory": 999999}}, "huge: memory: 2560 to 16384"),
                     ({"x": "pixel"}, "its fields")):
        with pytest.raises(ValueError, match=why):
            profiles.receive(bad, "alice")


def test_a_device_lease_takes_the_labs_presets_only_from_another_computer(monkeypatch):
    from wjtest.daemon import devicelease
    from wjtest.mobile import android
    monkeypatch.setattr(android, "kept_devices", lambda layout=None: [])
    asked = []
    leases = SimpleNamespace(capacity_mb=100000,
                             request=lambda ref, user, **kw: asked.append((ref, kw["mem_mb"])) or ("lease", []))
    d = SimpleNamespace(leases=leases, layout=config.Layout(), node_name="n1", leases_idle_s=60, leases_max_s=600)
    body = {"target": "device:android-35:wall", "presets": {"wall": BIG}}
    with pytest.raises(ValueError, match="another computer's"):
        devicelease.ask(d, SimpleNamespace(remote=False, user="me", admin=True, device=False), body)
    devicelease.ask(d, SimpleNamespace(remote=True, user="alice", admin=False, device=False), body)
    assert asked == [("device:android-35:wall", 6144 + profiles.OVERHEAD_MB)]


def test_the_default_device_is_made_by_the_toolsets_make_script():
    p = toolsets.plan(["android-emulator"], "apt")
    st = next(s for s in p.steps if s.id == "android-emulator")
    phone = profiles.builtin()["phone"]
    assert st.env["MAKE"] == "android-device.sh"
    assert {k: st.env[k] for k in ("DEVICE", "MEMORY", "CPUS", "STORAGE")} == {
        "DEVICE": phone["device"], "MEMORY": str(phone["memory"]), "CPUS": str(phone["cpus"]), "STORAGE": str(phone["storage"])}
    files = toolsets.script_files(p)
    assert files["android-device.sh"] == drivers.make_script(drivers.definition("android-emulator"))
    for script in ("android-emulator.sh", "host-android-emulator.sh"):
        text = (toolsets.SCRIPTS / script).read_text()
        assert "$MAKE" in text and "avdmanager create" not in text      # one make script, for every preset
    from wjtest.catalog import vmenvs
    assert "toolsets/android-device.sh" in vmenvs.script(p)


def test_a_vms_environment_keeps_the_drivers_check_and_a_failed_one_doesnt_fail_the_build(tmp_path):
    from wjtest.catalog import vmenvs
    text = vmenvs.script(toolsets.plan(["android-emulator"], "apt"))
    probe = text[text.index(f"mkdir -p {drivers.PROBED}"):]
    out = tmp_path / "probed"
    local = probe.replace(drivers.PROBED, str(out)).replace('su "$WJTEST_USER" -s /bin/sh -c', "sh -c")
    bins = tmp_path / "bin"
    bins.mkdir()
    for name, body in (("adb", "echo adb: bad ELF; exit 2"), ("emulator", "true")):
        (bins / name).write_text(f"#!/bin/sh\n{body}\n")
        (bins / name).chmod(0o755)
    r = subprocess.run(["sh", "-c", "set -eu\n" + local], capture_output=True, text=True,
                       env={"PATH": f"{bins}:/usr/bin:/bin"})
    assert r.returncode == 0                                   # the build goes on
    assert (out / "android-emulator").read_text().strip() == "`adb version` failed: adb: bad ELF"
    assert "its devices can not run here" in r.stderr


def test_a_vms_device_is_refused_when_its_environments_check_failed(monkeypatch):
    from wjtest import ui
    from wjtest.mobile import android
    said = {"cat": subprocess.CompletedProcess([], 0, b"adb not in the environment\n", b"")}
    h = android.VMHost(SimpleNamespace(g=SimpleNamespace(ref="vm1")))
    monkeypatch.setattr(h, "run", lambda cmd, **kw: said["cat"] if cmd.startswith("cat ") else pytest.fail(cmd))
    with pytest.raises(ui.Fatal, match="vm1: its environment can't run devices: adb not in the environment"):
        h.launch(["-avd", "x"], window=False)
    # A layer built before the check was kept: checked now.
    said["cat"] = subprocess.CompletedProcess([], 1, b"", b"")
    ran = []
    monkeypatch.setattr(h, "run", lambda cmd, **kw: said["cat"] if cmd.startswith("cat ")
                        else ran.append(cmd) or subprocess.CompletedProcess([], 0, b"ok", b""))
    assert h.usable() == (True, "")
    assert any("adb version" in c for c in ran)
