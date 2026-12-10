"""What the Machines page's sections say about each engine (engines.py), and its endpoints."""

import asyncio

import pytest

from wjtest import config
from wjtest.catalog import engines
from wjtest.host import hostos
from wjtest import util
from wjtest.daemon import server

from test_daemon import client_for, fake_command


@pytest.fixture
def linux(monkeypatch, tmp_path):
    monkeypatch.setattr(hostos, "MACOS", False)
    monkeypatch.setattr(hostos, "host_arch", lambda: "x86_64")
    monkeypatch.setattr(hostos, "mem_total_mb", lambda: 32768)
    monkeypatch.setattr(engines, "os_family", lambda: "apt")
    # KVM is there (a stand-in for /dev/kvm), whatever this computer has: a CI runner may, a
    # container doesn't.
    kvm = tmp_path / "kvm"
    kvm.touch()
    real = engines.Path
    monkeypatch.setattr(engines, "Path", lambda p: kvm if str(p) == "/dev/kvm" else real(p))
    return tmp_path


def test_os_family(tmp_path, monkeypatch):
    f = tmp_path / "os-release"
    real = engines.Path

    def at(text):
        f.write_text(text)
        monkeypatch.setattr(engines, "Path", lambda p: f if p == "/etc/os-release" else real(p))
        return engines.os_family()
    assert at('ID=raspbian\nID_LIKE=debian\n') == "apt"
    assert at('ID="opensuse-leap"\nID_LIKE="suse opensuse"\n') == "zypper"
    assert at("ID=fedora\n") == "dnf"
    assert at("ID=arch\n") == "pacman"
    assert at("ID=gentoo\n") == ""


def test_docker_missing_installed_or_without_access(linux, monkeypatch):
    monkeypatch.setattr(util, "engine", lambda **k: None)
    monkeypatch.setattr(util, "have", lambda x: False)
    d = engines.docker()
    assert d["state"] == "missing" and d["commands"][0] == "sudo apt install docker.io" and d["install"] is None
    monkeypatch.setattr(util, "have", lambda x: x == "docker")
    monkeypatch.setattr(engines.shutil, "which", lambda x: "/usr/bin/systemctl" if x == "systemctl" else None)
    monkeypatch.setattr(engines.subprocess, "run", lambda *a, **k: type("R", (), {"returncode": 3})())
    assert engines.docker()["state"] == "not-running"
    monkeypatch.setattr(engines.subprocess, "run", lambda *a, **k: type("R", (), {"returncode": 0})())
    d = engines.docker()
    assert d["state"] == "no-access" and "usermod -aG docker" in d["commands"][0]
    monkeypatch.setattr(util, "engine", lambda **k: "podman")
    assert engines.docker()["state"] == "ok" and engines.docker()["label"] == "Podman"


@pytest.fixture
def mac(monkeypatch):
    """An Apple silicon Mac that can run VMs, with Homebrew and nothing from it yet."""
    monkeypatch.setattr(hostos, "MACOS", True)
    monkeypatch.setattr(hostos, "host_arch", lambda: "aarch64")
    monkeypatch.setattr(hostos, "mem_total_mb", lambda: 32768)
    monkeypatch.setattr(hostos, "hvf_available", lambda: True)
    monkeypatch.setattr(hostos, "mac_is_vm", lambda: False)
    monkeypatch.setattr(hostos, "brew_prefix", lambda: "/nonexistent/homebrew")
    monkeypatch.setattr(util, "engine", lambda **k: None)
    monkeypatch.setattr(util, "have", lambda x: False)


def test_docker_on_a_mac_installs_with_homebrew(mac, monkeypatch):
    d = engines.docker()
    assert d["state"] == "missing" and d["install"] == {"what": "docker", "label": "Install with Homebrew"}
    assert "brew install colima docker" in d["commands"]
    monkeypatch.setattr(util, "have", lambda x: x in ("docker", "colima"))
    assert engines.docker()["install"]["label"] == "Start Colima"


def test_qemu_and_apple_virt(linux, monkeypatch):
    monkeypatch.setattr(util, "have", lambda x: False)
    q = engines.qemu()
    assert q["state"] == "missing" and q["commands"][0].startswith("sudo apt install qemu-system-x86")
    monkeypatch.setattr(util, "have", lambda x: True)
    monkeypatch.setattr(engines, "Path", lambda p: type("P", (), {"exists": lambda self: False, "is_dir": lambda self: True})())
    assert engines.qemu()["state"] == "unsupported"
    a = engines.applevirt()
    assert a["state"] == "unsupported" and "Mac" in a["summary"]


def test_a_raspberry_pi(linux, monkeypatch):
    """An arm64 computer with 4 GiB: x86 guests emulated, room for one small VM."""
    monkeypatch.setattr(hostos, "host_arch", lambda: "aarch64")
    monkeypatch.setattr(hostos, "mem_total_mb", lambda: 3789)
    monkeypatch.setattr(util, "have", lambda x: False)
    q = engines.qemu()
    assert q["commands"][0] == "sudo apt install qemu-system-arm qemu-utils qemu-efi-aarch64 xorriso"
    assert any("emulated" in n for n in q["notes"]) and any("one small VM" in n for n in q["notes"])


def test_turned_off_engines_and_turning_them_on(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    config.set_setting("host", "features", ["physical"])
    assert {e["id"]: e["enabled"] for e in engines.report()} == {"applevirt": False, "qemu": False, "docker": False,
                                                                  "physical": True}
    d = server.Daemon(config.Layout(tmp_path / "home"), capacity_mb=1000, command=fake_command, ui_port=0)

    async def go():
        c, h = await client_for(d)
        try:
            r = await (await c.get("/api/v1/engines", headers=h)).json()
            assert [e["id"] for e in r] == ["applevirt", "qemu", "docker", "physical"]
            r = await (await c.post("/api/v1/engines/containers/enable", headers=h)).json()
            assert r["features"] == ["containers", "physical"]
            r = await (await c.post("/api/v1/engines/vms/enable", headers=h)).json()
            assert r["features"] == ["containers", "physical", "vms"]
            assert config.settings("engines") == {"applevirt": "on", "qemu": "on", "docker": "on"}   # [engines] says so
            if not hostos.MACOS:
                r = await c.post("/api/v1/engines/docker/install", headers=h)
                assert r.status == 409 and "on a Mac" in await r.text()
        finally:
            await c.close()
    asyncio.run(go())


def test_docker_and_podman_both_installed_blames_neither(linux, monkeypatch):
    monkeypatch.setattr(util, "engine", lambda **k: None)
    monkeypatch.setattr(util, "have", lambda x: x in ("docker", "podman"))
    d = engines.docker()
    assert d["state"] == "no-access" and "both installed" in d["summary"]
    assert any(c.startswith("podman info") for c in d["commands"]) and any(c.startswith("docker info") for c in d["commands"])


def test_brew_install_sees_qemu_is_there(monkeypatch):
    monkeypatch.setattr(hostos, "host_arch", lambda: "aarch64")
    assert engines.brew_binary("qemu") == "qemu-system-aarch64" and engines.brew_binary("colima") == "colima"


def test_on_a_mac_without_homebrew_the_checklist_starts_with_it(mac, monkeypatch):
    monkeypatch.setattr(hostos, "brew_prefix", lambda: None)
    for e in (engines.qemu(), engines.docker()):
        assert [x["label"] for x in e["steps"]][:2] == ["Apple's Hypervisor framework", "Homebrew"]
        assert [x["ok"] for x in e["steps"]][:3] == [True, False, False]
        # What to do now: Homebrew's installer, then its shellenv (Apple silicon); no button yet.
        assert "Homebrew/install" in e["commands"][0] and "brew shellenv" in e["commands"][1]
        assert e["state"] == "missing" and e["install"] is None and e["steps"][2]["install"] is None
    monkeypatch.setattr(hostos, "brew_prefix", lambda: "/opt/homebrew")
    q = engines.qemu()
    assert [x["ok"] for x in q["steps"]] == [True, True, False]
    assert q["commands"] == ["brew install qemu"] and q["install"]["what"] == "qemu"
    monkeypatch.setattr(util, "have", lambda x: True)
    assert engines.qemu()["state"] == "ok"


def test_a_mac_that_is_a_vm_runs_qemu_emulated_and_nothing_else(mac, monkeypatch):
    monkeypatch.setattr(hostos, "hvf_available", lambda: False)
    monkeypatch.setattr(hostos, "mac_is_vm", lambda: True)
    for e in (engines.docker(), engines.applevirt()):
        assert e["state"] == "unsupported" and "virtual machine itself" in e["summary"]
        assert len(e["steps"]) == 1 and not e["steps"][0]["ok"] and not e["commands"] and not e["install"]
    # QEMU: the Hypervisor framework a warning, passed over; Homebrew and QEMU still to get.
    q = engines.qemu()
    assert q["steps"][0]["warn"] and "emulates" in q["steps"][0]["detail"]
    assert q["state"] == "missing" and q["commands"] == ["brew install qemu"]
    monkeypatch.setattr(util, "have", lambda x: True)
    q = engines.qemu()
    assert q["state"] == "ok" and q["steps"][0]["warn"] and "emulated" in q["notes"][0]
