"""The widget's data: the machine's load (sysstat.py), the daemon's /status,
the lab, and the markers it keeps on physical machines."""

import asyncio
import json
import subprocess
import time

import pytest

from wjtest import config
from wjtest.catalog import machines
from wjtest.desktop import sysstat
from wjtest.daemon import server, status

from test_daemon import client_for, fake_command, fake_running


# ---- sysstat ------------------------------------------------------------------------------------

def test_cpu_from_proc_stat():
    a = sysstat.parse_proc_stat("cpu  100 0 100 700 100 0 0 0 0 0\ncpu0 1 2 3 4\n")
    assert a == (200, 1000)                    # idle and iowait are idle
    assert sysstat.parse_proc_stat("intr 1 2 3\n") is None


def test_memory_from_meminfo():
    text = "MemTotal:       16000000 kB\nMemFree:  1000000 kB\nMemAvailable:   12000000 kB\n"
    assert sysstat.parse_meminfo(text) == (4000000 * 1024, 16000000 * 1024)
    old = "MemTotal: 1000 kB\nMemFree: 100 kB\nBuffers: 100 kB\nCached: 300 kB\n"
    assert sysstat.parse_meminfo(old) == (500 * 1024, 1000 * 1024)
    assert sysstat.parse_meminfo("nothing\n") is None


def test_memory_from_vm_stat():
    text = """Mach Virtual Memory Statistics: (page size of 16384 bytes)
Pages free:                               10000.
Pages wired down:                         100000.
Pages purgeable:                          1000.
"Translation faults":                     5.
Anonymous pages:                          301000.
Pages occupied by compressor:             50000.
"""
    used, total = sysstat.parse_vm_stat(text, 32 << 30)
    assert used == (300000 + 100000 + 50000) * 16384 and total == 32 << 30


def test_a_sample_has_the_cpu_from_the_second_on():
    s = sysstat.Sampler()
    first = s.sample()
    assert first["cpu"] is None and first["ncpu"] >= 1
    assert first["disk_total"] and first["disk_free"] is not None
    second = s.sample()
    assert second["mem_total"] and 0 < second["mem_used"] <= second["mem_total"]
    assert second["cpu"] is None or 0.0 <= second["cpu"] <= 100.0
    assert len(s.history) == 2


def test_sysstat_needs_nothing_of_wjtest():
    """The widget copies it onto machines without wjtest (`wjtest physical widget`)."""
    src = (config.Path(sysstat.__file__)).read_text()
    assert "from ." not in src and "import wjtest" not in src


# ---- /status -------------------------------------------------------------------------------------

@pytest.fixture
def daemon(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    return server.Daemon(config.Layout(tmp_path / "home"), capacity_mb=20000, command=fake_command, ui_port=0)


def test_status_says_who_tests_what_and_the_load(daemon):
    fake_running(daemon.layout, "fedora-kde")

    async def go():
        c, h = await client_for(daemon)
        try:
            st = await (await c.get("/api/v1/status", headers=h)).json()
            assert st["tests"] == [] and st["desktop_busy"] is False and "runs" in st
            assert st["resources"]["mem_total"] and "cpu_history" in st["resources"]
            ws = await c.ws_connect("/api/v1/instances/fedora-kde/default/hold?label=myapp+check", headers=h)
            assert (await ws.receive_json())["held"]
            await ws.send_json({"progress": 40, "status": "running the checks"})
            await asyncio.sleep(0.1)
            st = await (await c.get("/api/v1/status", headers=h)).json()
            [t] = st["tests"]
            assert (t["ref"], t["label"], t["user"], t["kind"]) == ("fedora-kde", "myapp check", daemon.user, "qemu")
            assert t["progress"] == 40 and t["status"] == "running the checks" and t["desktop"] is False
            assert st["desktop_busy"] is False      # a VM's desktop is not this computer's
            assert "run" not in t                       # a hold without a run: no link to one
            await ws.close()
            await asyncio.sleep(0.1)
            assert (await (await c.get("/api/v1/status", headers=h)).json())["tests"] == []
            # A hold taken inside a recorded run (wjtest test) names it: its row links there.
            ws = await c.ws_connect("/api/v1/instances/fedora-kde/default/hold?label=x&run=r-abc123", headers=h)
            assert (await ws.receive_json())["held"]
            [t] = (await (await c.get("/api/v1/status", headers=h)).json())["tests"]
            assert t["run"] == "r-abc123"
            await ws.close()
            ws = await c.ws_connect("/api/v1/instances/fedora-kde/default/hold?label=x&run=../nope", headers=h)
            assert (await ws.receive_json())["held"]
            [t] = (await (await c.get("/api/v1/status", headers=h)).json())["tests"]
            assert "run" not in t                       # not a run's id: ignored
            await ws.close()
        finally:
            await c.close()
    asyncio.run(go())


def test_a_remote_caller_sees_no_runs_and_maybe_no_names(daemon, monkeypatch):
    fake_running(daemon.layout, "fedora-kde")
    daemon.holds["qemu:fedora-kde/default"] = server.Hold("h-1", "qemu:fedora-kde/default", "fedora-kde",
                                                           "myapp check", "alice", 1.0)
    st = daemon.status.summary(remote=True)
    assert "runs" not in st and st["tests"][0]["user"] == "alice"
    monkeypatch.setattr(status, "node_setting", lambda k, default: False if k == "status_users" else default)
    assert daemon.status.summary(remote=True)["tests"][0]["user"] == ""
    assert daemon.status.summary(remote=False)["tests"][0]["user"] == "alice"


def test_queued_leases_and_builds(daemon):
    a, _ = daemon.leases.request("qemu:fedora-kde", "alice", instance="l-1", mem_mb=15000)
    b, _ = daemon.leases.request("qemu:fedora-gnome", "bob", instance="l-2", mem_mb=15000)
    daemon.holds["layer:ubuntu-gnome/myapp-1"] = server.Hold("h-2", "layer:ubuntu-gnome/myapp-1",
                                                              "ubuntu-gnome/myapp-1", "myapp prepare", "carol", 1.0)
    st = daemon.status.summary()
    assert [x["ref"] for x in st["leases"]] == [a.ref]
    assert [(x["ref"], x["user"], x["position"]) for x in st["queued"]] == [(b.ref, "bob", 1)]
    assert st["builds"][0]["title"] == "building ubuntu-gnome/myapp-1" and st["tests"] == []
    assert st["builds"][0]["ref"] == "ubuntu-gnome/myapp-1" and st["builds"][0]["layer"] and st["builds"][0]["since"] == 1.0


def test_a_test_on_this_computers_own_desktop_makes_it_busy(daemon):
    machines.add_physical("this-box", address="127.0.0.1", user=daemon.user, os="linux", transport="local")
    daemon.holds["qemu:this-box/default"] = server.Hold("h-3", "qemu:this-box/default", "this-box",
                                                         "myapp check", "bob", 1.0)
    st = daemon.status.summary()
    assert st["tests"][0]["kind"] == "physical" and st["tests"][0]["desktop"] is True
    assert st["desktop_busy"] is True and st["desktop_by"] == "bob (myapp check)"


def test_the_lab_has_the_nodes_and_the_physical_machines(daemon):
    machines.add_physical("lab-pc", address="10.0.0.7", user="tester", os="linux")
    daemon.holds["qemu:lab-pc/default"] = server.Hold("h-4", "qemu:lab-pc/default", "lab-pc", "myapp check",
                                                       "alice", 1.0)

    async def go():
        c, h = await client_for(daemon)
        try:
            st = await (await c.get("/api/v1/status?lab=1", headers=h)).json()
            [row] = st["lab"]
            assert row["name"] == "lab-pc" and row["kind"] == "physical" and row["address"] == "10.0.0.7"
            assert row["tests"][0]["label"] == "myapp check" and row["tests"][0]["user"] == "alice"
        finally:
            await c.close()
    asyncio.run(go())


# ---- markers on physical machines ----------------------------------------------------------------

def test_a_marker_while_leased_and_none_after(daemon):
    machines.add_physical("lab-pc", address="10.0.0.7", user="tester", os="linux")
    machines.add_physical("this-box", address="127.0.0.1", user=daemon.user, os="linux", transport="local")
    assert daemon.status.wanted_marks() == {"lab-pc": None}      # this computer: none
    lease, _ = daemon.leases.request("qemu:lab-pc", "alice", instance="default", kept=True)
    m = daemon.status.wanted_marks()["lab-pc"]
    assert m["lease"]["user"] == "alice" and m["tests"] == [] and m["controller"] == daemon.node_name
    daemon.holds["qemu:lab-pc/default"] = server.Hold("h-5", "qemu:lab-pc/default", "lab-pc", "myapp check",
                                                       "alice", 2.0)
    daemon.progress["lab-pc"] = {"progress": 10, "status": "copying"}
    m = daemon.status.wanted_marks()["lab-pc"]
    assert m["tests"] == [{"label": "myapp check", "user": "alice", "since": 2.0, "progress": 10, "status": "copying"}]


def test_the_marker_scripts_write_and_remove(tmp_path):
    body = json.dumps({"label": "it's a check"})
    script, shell = status.mark_script(False, status.mark_name("my host!"), body)
    assert shell == "sh -s"
    env = {"HOME": str(tmp_path), "PATH": "/usr/bin:/bin"}
    subprocess.run(["sh", "-s"], input=script, text=True, env=env, check=True)
    f = tmp_path / ".local/share/wjtest/active/my_host_.json"
    assert json.loads(f.read_text()) == {"label": "it's a check"}
    script, _ = status.mark_script(False, "my_host_.json", None)
    subprocess.run(["sh", "-s"], input=script, text=True, env=env, check=True)
    assert not f.exists()
    ps, shell = status.mark_script(True, "x.json", body)
    assert shell.startswith("powershell") and "it''s a check" in ps and ".local\\share\\wjtest\\active" in ps


def test_markers_are_written_when_they_change_and_removed(daemon, monkeypatch):
    machines.add_physical("lab-pc", address="10.0.0.7", user="tester", os="linux")
    wrote = []
    monkeypatch.setattr(daemon.status, "write_mark", lambda name, body: wrote.append((name, body)) or True)
    monkeypatch.setattr(status, "SAMPLE_S", 0.05)

    async def go():
        task = asyncio.ensure_future(daemon.status.marking())
        await asyncio.sleep(0.2)
        assert wrote == []                     # nothing leased, nothing there
        lease, _ = daemon.leases.request("qemu:lab-pc", "alice", instance="default", kept=True)
        await asyncio.sleep(0.2)
        assert len(wrote) == 1 and wrote[0][1]["lease"]["user"] == "alice"
        daemon.holds["qemu:lab-pc/default"] = server.Hold("h-6", "qemu:lab-pc/default", "lab-pc", "check",
                                                           "alice", 2.0)
        await asyncio.sleep(0.2)
        assert len(wrote) == 2 and wrote[1][1]["tests"][0]["label"] == "check"   # a test starting: at once
        daemon.progress["lab-pc"] = {"progress": 50, "status": "half"}
        await asyncio.sleep(0.2)
        assert len(wrote) == 2                 # only progress: not within 5 s
        daemon.holds.clear()
        daemon.leases.release(lease, "done")
        await asyncio.sleep(0.2)
        assert wrote[-1] == ("lab-pc", None) and daemon.status.marks == {}
        daemon.stopping.set()
        await task
    asyncio.run(go())


def test_status_lists_the_running_vms_with_who_has_them(daemon):
    daemon._seen_running = {"fedora-kde", "debian-xfce/l-1"}
    daemon.leases.request("qemu:debian-xfce", "alice", instance="l-1", mem_mb=1000)
    daemon.holds["qemu:fedora-kde/default"] = server.Hold("h-7", "qemu:fedora-kde/default", "fedora-kde", "check", "bob", 1.0)
    st = daemon.status.summary()
    assert [(x["ref"], x["user"], x["kept"]) for x in st["running"]] == [("debian-xfce/l-1", "alice", False)]
    assert [t["ref"] for t in st["tests"]] == ["fedora-kde"]      # held: a test, not a running row


def test_summary_never_samples_on_the_event_loop(daemon, monkeypatch):
    """summary() gives the last sample; only fresh() (in an executor) and the sampling loop take one."""
    calls = []
    monkeypatch.setattr(daemon.status.sampler, "sample", lambda: calls.append(1) or {"t": time.time(), "cpu": 1.0})
    assert daemon.status.summary()["resources"] == {"cpu_history": []} and calls == []

    async def go():
        await daemon.status.fresh()
        await daemon.status.fresh()            # recent enough: no second sample
    asyncio.run(go())
    assert len(calls) == 1 and daemon.status.summary()["resources"]["cpu"] == 1.0


def test_a_builds_mac_slot_is_no_lease_in_the_summary(daemon):  # noqa: F811
    """A macOS image build holds one of the Mac's slots (a build:<machine>/image lease): the
    summary lists the build, not a leased VM that isn't running."""
    lease, _ = daemon.leases.request("build:macos-27/image", daemon.user, mem_mb=1024, idle_s=None, max_s=None,
                                     count_limit=False)
    daemon.store.save_job({"id": "j-00000b1d", "argv": ["vm", "create", "macos-27"], "title": "vm create macos-27",
                           "state": "running", "pool": "build", "refs": ["macos-27"], "created": 1.0, "started": 2.0,
                           "user": daemon.user})
    s = daemon.status.summary()
    assert not any(x["ref"].startswith("macos-27") for x in s["leases"] + s["queued"])
    b = next(x for x in s["builds"] if x.get("id") == "j-00000b1d")
    assert b["ref"] == "macos-27" and b["state"] == "running"


def test_sections_count_everything_once_as_every_badge_shows_it(daemon):
    """/status's sections: what runs and is built in each Machines section, the one count the
    UI's badges all show. A VM held by a test counts once; wjtest's own containers (the Docker
    Hub mirror) count with the rest and are listed as running."""
    daemon._seen_running = {"fedora-kde", "debian-xfce/l-1"}
    daemon.holds["qemu:fedora-kde/default"] = server.Hold("h-7", "qemu:fedora-kde/default", "fedora-kde", "check", "bob", 1.0)
    daemon.status._ctr_cache = (time.time(), [
        {"name": "wjtest-debian-13-xfce-t1", "target": "debian-13-xfce", "short": "t1", "since": 1.0, "kept": False,
         "service": False},
        {"name": "wjtest-registry-dockerhub", "target": "", "short": "registry-dockerhub", "since": 1.0, "kept": False,
         "service": True}])
    daemon.store.save_job({"id": "j-00000c01", "argv": ["container", "build", "fedora-45-console"], "title": "build",
                           "state": "running", "pool": "build", "refs": ["fedora-45-console"], "created": 1.0,
                           "started": 2.0, "user": daemon.user})
    daemon.store.save_job({"id": "j-00000c02", "argv": ["vm", "create", "debian-xfce"], "title": "vm create",
                           "state": "queued", "pool": "build", "refs": ["debian-xfce"], "created": 1.0,
                           "user": daemon.user})
    st = daemon.status.summary()
    assert st["sections"]["qemu"] == {"run": 2, "building": 1}           # fedora-kde once, though tested
    assert st["sections"]["docker"] == {"run": 2, "building": 1}         # the mirror too
    assert st["sections"]["physical"] == {"run": 0, "building": 0}
    reg = next(x for x in st["running"] if x.get("container") == "wjtest-registry-dockerhub")
    assert reg["ref"] == "registry-dockerhub" and reg["service"] is True


def test_android_devices_on_the_computer_itself_count_as_physical_and_are_listed(daemon, monkeypatch):
    """A device running here (mobile/android.py) is in use on Physical: its badge counts it, and
    /status lists it (the dashboards' lines), its holder as the status's other names are."""
    from wjtest.mobile import android
    monkeypatch.setattr(android, "host_devices", lambda layout=None: [
        {"serial": "emulator-5600", "device": "android-35", "holder": "bob", "started": 5.0, "kept": "", "window": False}])
    st = daemon.status.summary()
    assert st["sections"]["physical"]["run"] == 1
    assert st["devices"] == [{"serial": "emulator-5600", "device": "android-35", "holder": "bob", "started": 5.0,
                              "kept": "", "window": False}]
    assert daemon.counts(False)["hardware"] == 1
