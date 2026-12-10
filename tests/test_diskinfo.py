"""Looking inside disks (the workbench): virt-diff's output, paths, the
browse sessions, and (with libguestfs installed) browsing, exporting and the daemon's API on
small disks made with virt-make-fs."""

import asyncio
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from wjtest.catalog import diskinfo, disktree, guests
from wjtest import util

from test_daemon import client_for, daemon, wait_job  # noqa: F401 (fixture)

need_guestfs = pytest.mark.skipif(not (diskinfo.available() and shutil.which("virt-make-fs")),
                                  reason="needs libguestfs (guestfs-tools, libguestfs-tools)")

CSV = """=,-,0644,1024,1795032931,1795032931,/boot/grub/grubenv
+,l,0777,12,1728546827,1795037327,/etc/alternatives/c++,/usr/bin/g++
-,d,0755,4096,         0,         0,/usr/include
+,d,0755,12288,         0,         0,/usr/include
#,changed:,st_size,st_blocks
+,-,0644,66,1740412397,1795037321,"/usr/share/cmake/Borland Makefiles.rst"
-,-,0644,9175,1743237525,1795032858,/usr/share/wayland-sessions/xfce-wayland.desktop
"""


def test_virt_diff_output():
    got = {f["path"]: f for f in diskinfo.parse_virt_diff(CSV)}
    assert got["/boot/grub/grubenv"]["op"] == "changed"
    assert got["/etc/alternatives/c++"] == {"op": "added", "type": "l", "mode": "0777", "size": 12,
                                            "mtime": 1728546827, "path": "/etc/alternatives/c++", "link": "/usr/bin/g++"}
    inc = got["/usr/include"]
    assert (inc["op"], inc["size"], inc["old_size"], inc["fields"]) == ("changed", 12288, 4096, ["st_size", "st_blocks"])
    assert got["/usr/share/cmake/Borland Makefiles.rst"]["op"] == "added"
    assert got["/usr/share/wayland-sessions/xfce-wayland.desktop"]["op"] == "removed"
    assert len(got) == 5


def test_paths_stay_inside():
    assert diskinfo.norm("") == "/" and diskinfo.norm("etc//apt/./x") == "/etc/apt/x"
    with pytest.raises(diskinfo.DiskError):
        diskinfo.norm("/etc/../../x")


def test_sessions_close_what_a_vm_needs(tmp_path):
    closed = []

    class Fake:
        def __init__(self, disk):
            self.disk, self.used = disk, 0

        def alive(self):
            return True

        def close(self):
            closed.append(self.disk)
    s = diskinfo.Sessions()
    s.open = {str(tmp_path / "instances/m/a/disk.qcow2"): Fake("a"), str(tmp_path / "layers/m/x/disk.qcow2"): Fake("x")}
    s.close_under(tmp_path / "instances/m/a")
    assert closed == ["a"] and list(s.open) == [str(tmp_path / "layers/m/x/disk.qcow2")]


def make_fs(tmp_path, out: Path, files: dict[str, str]) -> Path:
    src = tmp_path / ("src-" + out.name)
    for name, text in files.items():
        (src / name).parent.mkdir(parents=True, exist_ok=True)
        (src / name).write_text(text)
    out.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["virt-make-fs", "--format=qcow2", "--type=ext4", "--size=32M", str(src), str(out)],
                   check=True, env={**__import__("os").environ, **diskinfo.ENV})
    return out


def overlay(disk: Path, backing: Path, writes: dict[str, str]) -> Path:
    disk.parent.mkdir(parents=True, exist_ok=True)
    rel = __import__("os").path.relpath(backing, disk.parent)
    subprocess.run([util.need_qemu_img(), "create", "-q", "-f", "qcow2", "-b", rel, "-F", "qcow2", str(disk)],
                   check=True)
    cmds = "".join(f'write "{p}" "{t}"\n' for p, t in writes.items())
    subprocess.run(["guestfish", "--format=qcow2", "-a", str(disk), "-m", "/dev/sda"], input=cmds, text=True,
                   check=True, env={**__import__("os").environ, **diskinfo.ENV})
    return disk


@need_guestfs
def test_browse_and_export_a_layer(tmp_path):
    base = make_fs(tmp_path, tmp_path / "base.qcow2", {"etc/hello": "hi\n"})
    layer = overlay(tmp_path / "layer" / "disk.qcow2", base, {"/etc/added": "from the layer"})
    s = diskinfo.Session(layer)                       # no OS on it: its file system
    try:
        names = {e.name: e for e in s.ls("/etc")}
        assert {"hello", "added"} <= set(names) and names["added"].kind == "f" and names["added"].size == 14
        assert s.ls("/")[0].kind == "d"              # directories first
        assert s.cat("/etc/added", 1000) == (b"from the layer", 14)
        assert s.cat("/etc/added", 4) == (b"from", 14)
    finally:
        s.close()
    out = diskinfo.export(layer, tmp_path / "out.qcow2", log=lambda *a: None)
    assert disktree.backing(out) is None                # standalone
    s = diskinfo.Session(out)
    try:
        assert s.cat("/etc/hello", 100)[0] == b"hi\n" and s.cat("/etc/added", 100)[0] == b"from the layer"
    finally:
        s.close()


@need_guestfs
def test_daemon_browses_layers_and_refuses_running_vms(daemon, tmp_path):  # noqa: F811
    layout = daemon.layout
    img = layout.images / "ubuntu-gnome" / "v1"
    make_fs(tmp_path, img / "base.qcow2", {"etc/hello": "hi\n"})
    (img / "OVMF_VARS.base.fd").write_bytes(b"v")
    (img / "image.json").write_text(json.dumps({"guest": "ubuntu-gnome"}))
    (layout.images / "ubuntu-gnome" / "current").symlink_to("v1")
    vm = guests.load("ubuntu-gnome/dbg", layout)
    overlay(vm.disk, img / "base.qcow2", {"/etc/mine": "x"})
    (vm.instance / "instance.json").write_text(json.dumps({"life": "kept", "on": "base@v1"}))

    async def go():
        c, h = await client_for(daemon)
        try:
            r = await (await c.get("/api/v1/disks/ubuntu-gnome/ls", params={"disk": "base", "path": "/etc"},
                                   headers=h)).json()
            assert [e["name"] for e in r["entries"]] == ["hello"]
            r = await (await c.get("/api/v1/disks/ubuntu-gnome/ls", params={"disk": "vm:dbg", "path": "/etc"},
                                   headers=h)).json()
            assert sorted(e["name"] for e in r["entries"]) == ["hello", "mine"]
            r = await c.get("/api/v1/disks/ubuntu-gnome/cat", params={"disk": "vm:dbg", "path": "/etc/mine"},
                            headers=h)
            assert await r.read() == b"x" and r.headers["X-File-Size"] == "1"
            # Export and diff are jobs (the fake command here): their arguments.
            job = await (await c.post("/api/v1/disks/ubuntu-gnome/export", json={"disk": "vm:dbg", "compress": True},
                                      headers=h)).json()
            j = await wait_job(c, h, job["id"])
            assert j["argv"][:3] == ["disk", "export", str(vm.disk)] and j["argv"][-1] == "--compress"
            job = await (await c.post("/api/v1/disks/ubuntu-gnome/diff", json={"disk": "vm:dbg"}, headers=h)).json()
            j = await wait_job(c, h, job["id"])
            assert j["argv"][2:4] == [str(img / "base.qcow2"), str(vm.disk)] and job["diff"].startswith("d-")
            # A running VM's disk is QEMU's.
            (vm.instance / "pid").write_text(str(__import__("os").getpid()))
            r = await c.get("/api/v1/disks/ubuntu-gnome/ls", params={"disk": "vm:dbg"}, headers=h)
            assert r.status == 409 and "running" in await r.text()
        finally:
            daemon.looks.close_all()
            await c.close()
    asyncio.run(go())


def test_a_clones_own_bytes_are_the_runs_its_parent_doesnt_cover():
    from wjtest.catalog import disktree
    parent = [(0, 100), (200, 300)]
    assert disktree.runs_not_in([(0, 100), (200, 300)], parent) == 0           # a fresh clone: nothing own
    assert disktree.runs_not_in([(0, 50), (120, 140), (200, 300)], parent) == 20   # wrote 20 bytes elsewhere
    assert disktree.runs_not_in([(50, 250)], parent) == 100                       # straddling: 100..200 own
    assert disktree.runs_not_in([(400, 500)], []) == 100


def test_disk_usage_counts_each_block_once_in_the_first_folder(tmp_path, monkeypatch):
    # APFS clones share blocks: the base's folder has them, a layer's only what it adds.
    from wjtest.catalog import disktree
    monkeypatch.setattr(disktree, "BIG", 10)
    places = {"base.raw": [(0, 1000)], "layer.raw": [(0, 900), (5000, 5100)], "other.raw": [(0, 1000), (5000, 5100)]}
    monkeypatch.setattr(disktree, "extents", lambda f: places[f.name])
    for d, names in (("images", ["base.raw"]), ("layers", ["layer.raw"]), ("instances", ["other.raw"])):
        (tmp_path / d).mkdir()
        for n in names:
            (tmp_path / d / n).write_bytes(b"x" * 20)
    assert disktree.apfs_usage([tmp_path / "images", tmp_path / "layers", tmp_path / "instances"]) == [1000, 100, 0]
