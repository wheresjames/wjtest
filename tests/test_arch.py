"""Guests of another CPU: arm64 images from the blueprints, the arm64
QEMU command line (virt, UEFI, virtio throughout), and the accelerator: KVM, HVF or emulated."""

from pathlib import Path

import pytest

from wjtest import config
from wjtest.catalog import guests
from wjtest.host import hostos
from wjtest.catalog import machines
from wjtest import ui
from wjtest.providers import qemu


def files():
    return qemu.Files(disk=Path("{DISK}"), vars=Path("{VARS}"), qmp=Path("{QMP}"), pid=Path("{PID}"),
                      serial=Path("{SERIAL}"), seed=Path("{SEED}"))


def guest(tmp_path, defn):
    return guests.Guest("t", {**guests.DEFAULTS, **machines.settings("t", defn)}, config.Layout(tmp_path))


def test_an_arm64_machine_starts_from_the_blueprints_arm64_image():
    s = machines.settings("d", {"from": "debian-13", "desktop": "xfce", "arch": "aarch64"})
    assert s["GUEST_ARCH"] == "aarch64" and s["GUEST_IMAGE_URL"].endswith("debian-13-generic-arm64.qcow2")
    assert not any(k.endswith("_AARCH64") or k == "GUEST_ARCHES" for k in s)
    x = machines.settings("d", {"from": "debian-13", "desktop": "xfce"})
    assert x["GUEST_IMAGE_URL"].endswith("amd64.qcow2") and not x.get("GUEST_ARCH")
    f = machines.settings("f", {"from": "fedora-45", "desktop": "gnome", "arch": "aarch64"})
    assert "/aarch64/" in f["GUEST_IMAGE_INDEX"] and "aarch64" in f["GUEST_IMAGE_PATTERN"]


def test_a_blueprint_without_that_arch_is_refused():
    only_x86 = {"GUEST_ARCH": "aarch64", "GUEST_IMAGE_URL": "https://example.org/x86.qcow2"}
    with pytest.raises(ui.Fatal, match="no aarch64 image"):
        machines.apply_arch("m", only_x86)
    only_arm = {"GUEST_ARCH": "x86_64", "GUEST_ARCHES": "aarch64", "GUEST_IMAGE_URL_AARCH64": "https://example.org/arm.qcow2"}
    with pytest.raises(ui.Fatal, match="no x86_64 image"):
        machines.apply_arch("m", only_arm)
    # No CPU named and the blueprint has one other: that one (macOS's are aarch64 only).
    only_arm = {"GUEST_ARCHES": "aarch64", "GUEST_IMAGE_URL_AARCH64": "https://example.org/arm.qcow2"}
    machines.apply_arch("m", only_arm)
    assert only_arm["GUEST_ARCH"] == "aarch64" and only_arm["GUEST_IMAGE_URL"] == "https://example.org/arm.qcow2"
    mac = machines.settings("mac", {"from": "macos-15"})
    assert mac["GUEST_ARCH"] == "aarch64" and mac["GUEST_IMAGE_URL"].endswith("UniversalMac_15.6.1_24G90_Restore.ipsw")   # pinned
    w = machines.settings("w", {"from": "windows-11", "arch": "aarch64"})     # Windows on ARM
    assert "linkid=2269595" in w["GUEST_ISO_URL"] and w["GUEST_VIRTIO_URL"].endswith("virtio-win.iso")
    with pytest.raises(ui.Fatal, match="x86_64 or aarch64"):
        machines.settings("d", {"from": "debian-13", "desktop": "xfce", "arch": "riscv64"})


def test_machine_add_defaults_to_this_hosts_arch(tmp_path, monkeypatch):
    monkeypatch.setenv("WJTEST_CONFIG", str(tmp_path / "cfg"))
    machines.catalog.cache_clear() if hasattr(machines.catalog, "cache_clear") else None
    monkeypatch.setattr(hostos, "host_arch", lambda: "aarch64")
    name, path = machines.add("debian-13", desktop="xfce", name="d13")
    assert 'arch = "aarch64"' in path.read_text()
    name, path = machines.add("windows-11", name="w11")            # Windows on ARM too
    assert 'arch = "aarch64"' in path.read_text()
    monkeypatch.setattr(hostos, "host_arch", lambda: "x86_64")
    name, path = machines.add("debian-13", desktop="xfce", name="d13x")
    assert "arch" not in path.read_text()
    name, path = machines.add("windows-11", name="w11x", arch="x86_64")
    assert "arch" not in path.read_text()


def test_the_arm64_command_line(tmp_path):
    g = guest(tmp_path, {"from": "debian-13", "desktop": "xfce", "arch": "aarch64"})
    run = qemu.build_command(g, "run", files(), port=2222, ovmf_code="{CODE}", name="{NAME}", display="none",
                             audio="none", vnc=Path("{VNC}"), accel="hvf")
    assert run[0] == "qemu-system-aarch64"
    assert run[run.index("-machine") + 1] == "virt,accel=hvf" and run[run.index("-cpu") + 1] == "host"
    assert "if=pflash,format=raw,readonly=on,file={CODE}" in run and "if=pflash,format=raw,file={VARS}" in run
    assert "virtio-gpu-pci" in run and "-vga" not in run and "usb-kbd" in run and "qemu-xhci,id=usb" in run
    assert "virtio-blk-pci,drive=hd0,bootindex=0" in run and not any("ide" in a for a in run)
    assert not any("media=cdrom" in a for a in run) and "virtio-scsi-pci,id=scsi0" not in run   # no ISO: no CD
    prov = qemu.build_command(g, "provision", files(), port=2222, ovmf_code="{CODE}", name="{NAME}", accel="tcg")
    assert "if=virtio,format=raw,readonly=on,file={SEED}" in prov and "-no-reboot" in prov
    assert prov[prov.index("-machine") + 1] == "virt" and prov[prov.index("-accel") + 1] == "tcg,thread=multi" and prov[prov.index("-cpu") + 1] == "max"


def test_an_emulated_x86_guest(tmp_path):
    g = guest(tmp_path, {"from": "debian-13", "desktop": "xfce"})
    cmd = qemu.build_command(g, "run", files(), port=2222, ovmf_code="{CODE}", name="{NAME}", display="none",
                             audio="none", accel="tcg")
    assert cmd[0] == "qemu-system-x86_64"
    assert cmd[cmd.index("-machine") + 1] == "q35" and cmd[cmd.index("-accel") + 1] == "tcg,thread=multi" and cmd[cmd.index("-cpu") + 1] == "max"
    w = guest(tmp_path, {"from": "windows-11"})
    cmd = qemu.build_command(w, "run", qemu.Files(disk=Path("d"), vars=Path("v"), qmp=Path("q"), pid=Path("p"),
                                                  serial=Path("s"), tpm_sock=Path("t")),
                             port=2222, ovmf_code="c", name="n", display="none", audio="none", accel="hvf")
    assert cmd[cmd.index("-cpu") + 1] == "host"                    # no Hyper-V enlightenments without KVM


def test_accel_follows_the_host(monkeypatch):
    monkeypatch.delenv("WJTEST_ACCEL", raising=False)           # conftest pins it for the other tests
    monkeypatch.setattr(hostos, "host_arch", lambda: "aarch64")
    monkeypatch.setattr(hostos, "MACOS", True)
    monkeypatch.setattr(hostos, "hvf_available", lambda: True)
    assert hostos.accel("aarch64") == "hvf" and hostos.accel("x86_64") == "tcg"
    assert hostos.native_arches() == ["aarch64"]
    assert qemu.host_display("gtk") == "cocoa" and qemu.host_audio("pipewire") == "coreaudio"
    monkeypatch.setattr(hostos, "MACOS", False)
    assert qemu.host_display("gtk") == "gtk" and qemu.host_audio("pipewire") == "pipewire"


def test_wjtest_accel_overrides(monkeypatch):
    monkeypatch.setenv("WJTEST_ACCEL", "tcg")
    assert hostos.accel(hostos.host_arch()) == "tcg"


def test_a_lease_of_an_emulated_machine_is_opt_in(tmp_path, monkeypatch):
    import asyncio

    from test_daemon import client_for, fake_image
    from wjtest.daemon import server
    from test_daemon import fake_command
    d = server.Daemon(config.Layout(tmp_path / "h"), capacity_mb=20000, command=fake_command, ui_port=0)
    fake_image(d.layout, "ubuntu-gnome")
    monkeypatch.setenv("WJTEST_ACCEL", "tcg")                   # as an x86 machine on an Apple Silicon Mac

    async def go():
        c, h = await client_for(d)
        try:
            r = await c.post("/api/v1/leases", json={"target": "qemu:ubuntu-gnome"}, headers=h)
            text = await r.text()
            assert r.status == 409 and "--emulated" in text and "emulated" in text
            r = await c.post("/api/v1/leases", json={"target": "qemu:ubuntu-gnome", "emulated": True}, headers=h)
            assert r.status == 200, await r.text()
        finally:
            await c.close()
    asyncio.run(go())


def test_windows_on_arm_command_line(tmp_path):
    g = guest(tmp_path, {"from": "windows-11", "arch": "aarch64"})
    f = qemu.Files(disk=Path("{DISK}"), vars=Path("{VARS}"), qmp=Path("{QMP}"), pid=Path("{PID}"), serial=Path("{SERIAL}"),
                   tpm_sock=Path("{TPM}"), seed=Path("{SEED}"), install_iso=Path("{INST}"), virtio_iso=Path("{VIRTIO}"))
    cmd = qemu.build_command(g, "provision", f, port=2222, ovmf_code="{CODE}", name="n", accel="hvf")
    assert cmd[0] == "qemu-system-aarch64" and "ramfb" in cmd and "virtio-gpu-pci" not in cmd
    assert "tpm-tis-device,tpmdev=tpm0" not in cmd                 # HVF refuses it (16 KiB pages)
    assert "tpm-tis-device,tpmdev=tpm0" in qemu.build_command(g, "provision", f, port=2222, ovmf_code="c", name="n",
                                                              accel="kvm")
    assert "nvme,drive=hd0,bootindex=0,serial=wjtest-hd0" in cmd
    assert "usb-storage,drive=inst,bootindex=1" in cmd and "usb-storage,drive=virtio" in cmd and "usb-storage,drive=seed" in cmd
    assert cmd.index("qemu-xhci,id=usb") < cmd.index("usb-storage,drive=inst,bootindex=1")


def test_windows_on_arm_answer_file():
    from wjtest import RECIPES
    from wjtest.providers import windows
    x = (RECIPES / "blueprints" / "windows" / "install" / "autounattend.xml").read_text()
    y = windows.arm64_answers(x)
    assert 'processorArchitecture="amd64"' not in y and 'processorArchitecture="arm64"' in y
    assert "\\w11\\ARM64</Path>" in y and "amd64</Path>" not in y
    assert "BypassTPMCheck" in y and "BypassSecureBootCheck" in y
    assert "<DynamicUpdate><Enable>false</Enable>" in y
    pe = y[y.index("<RunSynchronous>"):y.index("</RunSynchronous>")]
    import re
    assert [int(n) for n in re.findall(r"<Order>(\d+)</Order>", pe)] == [1, 2, 3, 4]   # no gaps: Setup refuses them
    import xml.dom.minidom
    xml.dom.minidom.parseString(y)


def test_a_machine_without_network_runs_isolated(tmp_path):
    """network = "off" (or false): its VMs' user networking gets restrict=on (SSH's forward
    still works); the image builds don't pass isolated, so they keep the network."""
    for arch in ("x86_64", "aarch64"):
        for net, want in (({}, False), ({"network": "off"}, True), ({"network": False}, True)):
            g = guest(tmp_path, {"from": "debian-13", "desktop": "xfce", "arch": arch, **net})
            assert qemu.network_of(g) is not want
            cmd = qemu.build_command(g, "run", files(), port=2222, ovmf_code="{CODE}", name="{NAME}", display="none",
                                     audio="none", accel="tcg", isolated=not qemu.network_of(g))
            nic = cmd[cmd.index("-nic") + 1]
            assert ("restrict=on" in nic) is want and "hostfwd=tcp:127.0.0.1:2222-:22" in nic
