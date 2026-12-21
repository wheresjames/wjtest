"""A machine's appearance (appearance.py): its definition's theme and background, checked,
written by machine add and PATCH /machines, applied to its VMs' desktops by scripts copied in
over SSH (recipes/appearance/), and to its running VMs at once when it changes."""

import asyncio
import subprocess

import pytest

from wjtest.catalog import appearance
from wjtest import config
from wjtest.catalog import guests, machines
from wjtest import ui

from test_daemon import client_for, daemon  # noqa: F401 (fixture)


def test_values_are_checked():
    appearance.check("dark", "#1e1e2e")
    appearance.check("", "")
    with pytest.raises(ui.Fatal, match="light or dark"):
        appearance.check("blue", "")
    with pytest.raises(ui.Fatal, match="rrggbb"):
        appearance.check("", "red")


def test_machine_add_writes_them_and_guests_read_them():
    name, path = machines.add("debian-13", desktop="xfce", name="look", theme="dark", background="#AA0011")
    text = path.read_text()
    assert 'theme = "dark"' in text and 'background = "#aa0011"' in text
    g = guests.load(name, config.Layout())
    assert (g["GUEST_THEME"], g["GUEST_BACKGROUND"]) == ("dark", "#aa0011")
    assert appearance.of(g) == ("dark", "#aa0011")
    with pytest.raises(ui.Fatal, match="light or dark"):
        machines.add("debian-13", desktop="xfce", name="look2", theme="grey")
    # Set later, and back to the desktop's own.
    machines.set_values(name, {"theme": None, "background": "#000000"})
    assert appearance.of(guests.load(name, config.Layout())) == ("", "#000000")
    # None set: a solid colour (VNC sends it fast); "picture": the desktop's own.
    machines.set_values(name, {"background": None})
    assert appearance.of(guests.load(name, config.Layout())) == ("", appearance.DEFAULT_BACKGROUND)
    machines.set_values(name, {"background": "picture"})
    assert appearance.of(guests.load(name, config.Layout())) == ("", "")
    appearance.check("", "picture")
    name2, _ = machines.add("debian-13", desktop="xfce", name="look3")
    assert appearance.of(guests.load(name2, config.Layout())) == ("", "#2b3440")


class FakeVM:
    def __init__(self, g, ok=True):
        self.g, self.ok, self.calls, self.scps = g, ok, [], []

    def argv(self, command=None):
        self.calls.append(command)
        return ["sh", "-c", "cat >/dev/null; echo applied" if self.ok else "exit 3"]

    def ssh_ok(self, command):
        self.calls.append(command)
        return self.ok

    def scp(self, *args):
        self.scps.append(args)
        return self.ok

    def ssh(self, command, capture=False, **k):
        self.calls.append(command)
        return subprocess.CompletedProcess(command, 0 if self.ok else 1, "appearance: done\n", "")


def test_apply_copies_the_script_for_the_guests_desktop(monkeypatch):
    name, _ = machines.add("debian-13", desktop="xfce", name="lk", theme="dark", background="#102030")
    vm = FakeVM(guests.load(name, config.Layout()))
    assert appearance.apply(vm)
    cmd = vm.calls[-1]
    assert "cat > ~/.cache/wjtest/appearance.sh" in cmd and "appearance.sh dark '#102030'" in cmd and "nohup" in cmd
    vm.calls.clear()
    assert appearance.apply(vm, wait=True) and "tee ~/.cache/wjtest/appearance.log" in vm.calls[-1]
    # Never fatal: a warning, and False.
    assert not appearance.apply(FakeVM(vm.g, ok=False))
    # A console machine has no desktop to change.
    c, _ = machines.add("debian-13", desktop="console", name="lk-c", theme="dark")
    v = FakeVM(guests.load(c, config.Layout()))
    assert not appearance.apply(v) and v.calls == []


def test_xfce_sets_the_monitors_there_are_not_only_those_listed(tmp_path):
    """Debian's defaults list a monitor0 that isn't there: the connected output gets the colour."""
    home, bin_, out = tmp_path / "home", tmp_path / "bin", tmp_path / "set"
    (home / ".cache/wjtest").mkdir(parents=True)
    (home / ".cache/wjtest/session.env").write_text("XDG_CURRENT_DESKTOP=XFCE\n")
    bin_.mkdir()
    for name, body in {
        "sleep": "",
        "xrandr": "echo 'Screen 0: current 1280 x 800'; echo 'Virtual-1 connected 1280x800+0+0'; echo 'Virtual-2 disconnected'",
        "xfconf-query": f"""case "$*" in
  *workspace_count) echo 2 ;;
  "-c xfce4-desktop -l") echo /backdrop/screen0/monitor0/last-image ;;
  *) echo "$*" >> {out} ;;
esac"""}.items():
        (bin_ / name).write_text(f"#!/bin/sh\n{body}\n")
        (bin_ / name).chmod(0o755)

    def run(bg):
        out.write_text("")
        subprocess.run(["sh", str(appearance.SCRIPTS / "linux.sh"), "", bg], check=True, timeout=20,
                       env={"HOME": str(home), "PATH": f"{bin_}:/usr/bin:/bin"})
        return out.read_text()
    dirs = [f"/backdrop/screen0/{d}" for d in ("monitor0", "monitorVirtual-1/workspace0", "monitorVirtual-1/workspace1")]
    got = run("#ff0000")
    assert all(f"-p {d}/image-style -n -t int -s 0" in got and f"-p {d}/rgba1 -n" in got for d in dirs)
    assert "Virtual-2" not in got and "1.000000 -s 0.000000 -s 0.000000 -s 1" in got
    got = run("")                                    # the picture again
    assert all(f"-p {d}/image-style -r" in got for d in dirs)


def test_windows_runs_it_in_the_desktop_session(monkeypatch):
    name, _ = machines.add("windows-11", name="w", theme="light", background="#ffffff")
    vm = FakeVM(guests.load(name, config.Layout()))
    assert appearance.apply(vm)
    assert vm.scps and vm.scps[0][-1] == "tester@127.0.0.1:C:/wjtest/run/"
    assert "wjtest-desktop.ps1 run C:\\wjtest\\run\\appearance.cmd" in vm.calls[-1]


def test_api_patch_applies_to_running_vms(daemon, monkeypatch):  # noqa: F811
    async def go():
        c, h = await client_for(daemon)
        try:
            r = await c.post("/api/v1/machines", json={"from": "debian-13", "desktop": "xfce", "name": "lkd", "theme": "dark",
                                                       "background": "#123456", "build": False}, headers=h)
            assert r.status == 200
            assert 'theme = "dark"' in (machines.user_dir() / "lkd.toml").read_text()
            r = await c.post("/api/v1/machines", json={"from": "debian-13", "desktop": "xfce", "name": "lkx", "theme": "x",
                                                       "build": False}, headers=h)
            assert r.status == 409
            submitted = []
            monkeypatch.setattr(guests, "instances", lambda name, layout: ["default", "l-1"])
            monkeypatch.setattr(daemon, "_running", lambda g: g.instance_name == "l-1")
            monkeypatch.setattr(daemon, "submit_command", lambda argv, *a, **k: submitted.append(argv) or {"id": "j"})
            hw = await (await c.patch("/api/v1/machines/lkd", json={"theme": "light", "background": ""}, headers=h)).json()
            assert (hw["theme"], hw["background"]) == ("light", "#2b3440")     # none: the solid default
            assert submitted == [["vm", "appearance", "lkd/l-1"]]
            hw = await (await c.patch("/api/v1/machines/lkd", json={"background": "picture"}, headers=h)).json()
            assert hw["background"] == "picture"
            assert (await c.patch("/api/v1/machines/lkd", json={"background": "#12"}, headers=h)).status == 409
        finally:
            await c.close()
    asyncio.run(go())


def test_api_a_macos_machines_hardware_is_its_network_and_sound(daemon):  # noqa: F811
    """A macOS machine's Hardware: none of QEMU's parts, its network access and sound card."""
    machines.add("macos-26", name="mac-hw")
    machines.add("debian-13", desktop="xfce", name="lin-hw")

    async def go():
        c, h = await client_for(daemon)
        try:
            hw = await (await c.patch("/api/v1/machines/mac-hw", json={}, headers=h)).json()
            assert hw["vz"] and hw["sound"] is False and "disk_bus" not in hw
            hw = await (await c.patch("/api/v1/machines/mac-hw", json={"sound": True}, headers=h)).json()
            assert hw["sound"] is True
            text = (machines.user_dir() / "mac-hw.toml").read_text()
            assert "sound = true" in text and "hardware" not in text
            assert guests.load("mac-hw", config.Layout())["GUEST_SOUND"]
            hw = await (await c.patch("/api/v1/machines/mac-hw", json={"sound": False, "network": False}, headers=h)).json()
            assert hw["sound"] is False and hw["network"] is False
            assert "sound" not in (machines.user_dir() / "mac-hw.toml").read_text()
            # QEMU's parts aren't a Mac's; sound isn't a QEMU machine's.
            assert (await c.patch("/api/v1/machines/mac-hw", json={"nic": "e1000"}, headers=h)).status == 409
            assert (await c.patch("/api/v1/machines/mac-hw", json={"sound": "yes"}, headers=h)).status == 409
            assert (await c.patch("/api/v1/machines/lin-hw", json={"sound": True}, headers=h)).status == 409
        finally:
            await c.close()
    asyncio.run(go())
