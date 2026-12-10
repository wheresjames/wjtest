"""The workbench: VMs on any layer, kept and read-only
instances, saved layers (from a stopped instance, and a live checkpoint of a running QEMU),
and the daemon's API for them. Disks are small qcow2 files; the checkpoint test runs a real
QEMU (paused, no guest) when qemu-system-x86_64 is there."""

import asyncio
import datetime as dt
import json
import os
import shutil
import subprocess
import time

import pytest

from wjtest import config
from wjtest.catalog import disktree, guests, layers
from wjtest import ui, util
from wjtest.daemon import server
from wjtest.providers import qemu, qmp

from test_daemon import client_for, daemon, wait_job  # noqa: F401 (fixture)
from test_layers import fake_project_layer, layered_image, need_qemu_img

M = "ubuntu-gnome"


def saved(layout, g_ref, name, **meta):
    g = guests.load(g_ref, layout)
    qemu.VM(g, layout).save_layer(name, {"kind": "saved", "owner": "alice", "note": "n", **meta})
    return layers.layer_at(layout, M, name)


@need_qemu_img
def test_resolve_names_any_frozen_disk(tmp_path):
    layout = config.Layout(tmp_path / "home")
    layered_image(layout, M, "v1")
    layered_image(layout, M, "v2")
    fake_project_layer(layout, M, "demo-0123456789ab", "v2")
    g = guests.load(M, layout)
    r = lambda spec: layers.resolve(layout, g, spec)  # noqa: E731
    assert (r("setup").kind, r("setup").image) == ("setup", "v2")
    assert (r("base@v1").kind, r("base@v1").image) == ("base", "v1")
    assert r("setup@v1").spec == "setup@v1"
    assert r("demo-0123456789ab").kind == "project"
    assert r("nope") is None and r("base@v9") is None and r("setup@current") is None and r("../x") is None


@need_qemu_img
def test_instances_on_any_layer_keep_their_layer_life_and_owner(tmp_path):
    layout = config.Layout(tmp_path / "home")
    img = layered_image(layout, M, "v1")
    g = guests.load(f"{M}/dbg-1", layout)
    vm = qemu.VM(g, layout)
    vm.ensure_instance("base@v1", life="kept", owner="alice", display="headless")
    m = g.instance_meta()
    assert (m["on"], m["layer"], m["life"], m["owner"], m["display"]) == ("base@v1", "base", "kept", "alice", "headless")
    assert disktree.backing(g.disk) == (img / "base.qcow2")
    # Reset throws the writes away and keeps the record: the next start is on the same layer.
    vm.reset()
    assert not g.disk.exists() and g.instance_meta()["on"] == "base@v1"
    vm.ensure_instance()
    assert disktree.backing(g.disk) == (img / "base.qcow2") and g.instance_meta()["owner"] == "alice"
    # The default instance's reset still goes back to the current image.
    d = qemu.VM(guests.load(M, layout), layout)
    d.ensure_instance("base@v1")
    d.reset()
    assert not (d.g.instance / "instance.json").exists()


def test_read_only_instances_ask_qemu_for_a_throwaway_overlay(tmp_path):
    layout = config.Layout(tmp_path / "home")
    g = guests.load(M, layout)
    files = qemu.Files(disk=tmp_path / "d.qcow2", vars=tmp_path / "v", qmp=tmp_path / "q", pid=tmp_path / "p",
                       serial=tmp_path / "s")
    cmd = qemu.build_command(g, "run", files, port=2222, ovmf_code="/x", name="n", snapshot=True)
    assert f"file={files.disk},if=virtio,format=qcow2,discard=unmap,snapshot=on" in cmd
    assert not any("snapshot" in a for a in qemu.build_command(g, "run", files, port=2222, ovmf_code="/x", name="n"))



def test_an_instance_started_with_an_iso_boots_it_before_its_disk(tmp_path):
    layout = config.Layout(tmp_path / "home")
    g = guests.load(M, layout)
    files = qemu.Files(disk=tmp_path / "d.qcow2", vars=tmp_path / "v", qmp=tmp_path / "q", pid=tmp_path / "p",
                       serial=tmp_path / "s", boot_iso=tmp_path / "x.iso", live_iso=tmp_path / "live.iso")
    cmd = qemu.build_command(g, "run", files, port=2222, ovmf_code="/x", name="n")
    assert "ide-cd,drive=boot,bus=ide.2,bootindex=0" in cmd
    assert "virtio-blk-pci,drive=hd0,bootindex=1" in cmd
    assert "ide-cd,drive=inst,bus=ide.0,bootindex=2" in cmd
    # The ISO comes from a version's recorded sources, while it's in downloads.
    v = g.images_dir / "v1"
    v.mkdir(parents=True)
    (v / "image.json").write_text('{"sources": [{"file": "inst.iso"}]}')
    assert disktree.iso_of(g, "v1", layout.downloads) is None
    layout.downloads.mkdir(parents=True, exist_ok=True)
    (layout.downloads / "inst.iso").write_text("x")
    assert disktree.iso_of(g, "v1", layout.downloads) == layout.downloads / "inst.iso"
    assert disktree.iso_of(g, "../v1", layout.downloads) is None

@need_qemu_img
def test_save_a_stopped_instance_as_a_layer_and_start_on_it(tmp_path):
    layout = config.Layout(tmp_path / "home")
    layout.init()
    layered_image(layout, M, "v1")
    pl = fake_project_layer(layout, M, "demo-0123456789ab", "v1")
    g = guests.load(f"{M}/dbg-1", layout)
    qemu.VM(g, layout).ensure_instance("demo-0123456789ab", life="kept", owner="alice")
    lay = saved(layout, f"{M}/dbg-1", "my-fix", note="with libfoo")
    assert lay.kind == "saved" and not g.instance.exists()
    m = lay.meta
    assert (m["kind"], m["owner"], m["note"], m["on"], m["parent"]["key"], m["consistency"]) == \
        ("saved", "alice", "with libfoo", "demo-0123456789ab", "demo-0123456789ab", "clean shutdown")
    assert layers.chain(lay.disk)[1] == pl.disk.resolve()
    # Saved layers aren't project layers: a project's key never finds them.
    assert layers.project_layer(layout, M, "my-fix") is None
    assert [x.key for x in layers.saved_layers(layout, M)] == ["my-fix"]
    # A VM on the saved layer, and a saved layer on that.
    g2 = guests.load(f"{M}/dbg-2", layout)
    qemu.VM(g2, layout).ensure_instance("my-fix")
    assert disktree.backing(g2.disk) == lay.disk
    lay2 = saved(layout, f"{M}/dbg-2", "my-fix-2")
    assert lay2.meta["on"] == "my-fix" and layers.chain(lay2.disk)[1] == lay.disk.resolve()
    # The tree shows them where they are, with their spec and owner.
    nodes = {n.get("key") or n.get("instance") or n.get("version"): n for n in disktree.tree(guests.load(M, layout), layout)}
    assert nodes["my-fix"]["kind"] == "saved" and nodes["my-fix"]["parent"] == nodes["demo-0123456789ab"]["id"]
    assert nodes["my-fix-2"]["parent"] == nodes["my-fix"]["id"] and nodes["my-fix"]["owner"] == "alice"
    # Read-only instances keep nothing to save.
    g3 = guests.load(f"{M}/ro", layout)
    qemu.VM(g3, layout).ensure_instance("my-fix", life="readonly")
    with pytest.raises(ui.Fatal, match="read-only"):
        qemu.VM(g3, layout).save_layer("x", {"kind": "saved"})


@need_qemu_img
def test_gc_keeps_saved_layers_and_what_they_stand_on(tmp_path):
    layout = config.Layout(tmp_path / "home")
    layout.init()
    layered_image(layout, M, "v1")
    fake_project_layer(layout, M, "demo-0123456789ab", "v1")
    g = guests.load(f"{M}/dbg-1", layout)
    qemu.VM(g, layout).ensure_instance("demo-0123456789ab")
    saved(layout, f"{M}/dbg-1", "keepme")
    layered_image(layout, M, "v2")                        # v1 and its project layer are old now
    gone = {p.name for p, _ in layers.gc(layout, M, dry_run=True)}
    assert gone == set()                                   # the saved layer keeps both
    # Once its expiry has passed (and nothing uses it), it goes, and then what it stood on.
    lay = layers.layer_at(layout, M, "keepme")
    meta = lay.meta
    meta["expires"] = (dt.date.today() - dt.timedelta(days=1)).isoformat()
    (lay.dir / "layer.json").write_text(json.dumps(meta))
    gone = {p.name for p, _ in layers.gc(layout, M, dry_run=True)}
    assert "keepme" in gone


def qemu_paused(g, tmp_path, drive="virtio0"):
    """A real QEMU on the instance's disk, paused (no guest), with QMP: enough for a live
    checkpoint. The SSH port answers nothing, so the file systems aren't frozen. What its
    qemu-io commands print goes to <tmp>/qemu-out. drive hd0: the disk on its own device, as
    a VM that boots an ISO (or Windows, or compatible hardware) has it."""
    g.port_file.write_text("1\n")
    disk = ["-drive", f"file={g.disk},if=virtio,format=qcow2"] if drive == "virtio0" else \
        ["-drive", f"file={g.disk},if=none,id=hd0,format=qcow2", "-device", "virtio-blk-pci,drive=hd0,bootindex=0"]
    p = subprocess.Popen(["qemu-system-x86_64", "-S", "-display", "none", "-machine", "q35", "-nodefaults", *disk,
                          "-qmp", f"unix:{util.short_sock(g.qmp)},server=on,wait=off", "-pidfile", str(g.pid_file)],
                         stdout=open(tmp_path / "qemu-out", "w"), stderr=subprocess.PIPE, text=True)
    for _ in range(100):
        if g.qmp.exists() and g.pid_file.exists():
            break
        time.sleep(0.05)
    time.sleep(0.2)
    if p.poll() is not None:
        pytest.skip("QEMU didn't start: " + p.stderr.read()[-300:])
    return p


@need_qemu_img
@pytest.mark.skipif(not shutil.which("qemu-system-x86_64") or not shutil.which("qemu-io"), reason="needs QEMU")
@pytest.mark.parametrize("drive", ["virtio0", "hd0"])
def test_checkpoint_of_a_running_vm(tmp_path, drive):
    root = tmp_path / "h"   # short: QMP's socket path has a length limit
    layout = config.Layout(root)
    layout.init()
    img = layered_image(layout, M, "v1")
    g = guests.load(f"{M}/dbg", layout)
    vm = qemu.VM(g, layout)
    vm.ensure_instance("setup", life="kept", owner="alice")
    (g.instance / "OVMF_VARS.fd").write_bytes(b"vars")
    p = qemu_paused(g, tmp_path, drive)
    try:
        hmp = lambda c: qmp.command(str(g.qmp), "human-monitor-command", {"command-line": c.replace("virtio0", drive)})  # noqa: E731
        hmp('qemu-io virtio0 "write -P 0xaa 0 64k"')
        hmp('qemu-io virtio0 "write -P 0x11 1M 64k"')                 # only ever in cp1
        vm.checkpoint("cp1", {"kind": "saved", "owner": "alice", "note": "before"})
        hmp('qemu-io virtio0 "write -P 0xbb 0 64k"')
        vm.checkpoint("cp2", {"kind": "saved", "owner": "alice"})     # again, on the same running QEMU
        hmp('qemu-io virtio0 "write -P 0xcc 0 4k"')
        # The running VM still reads what only the layers below hold (it read garbage once, when
        # QEMU reopened a renamed file by its name).
        hmp('qemu-io virtio0 "read -P 0x11 1M 64k"')
        hmp('qemu-io virtio0 "read -P 0xbb 4k 60k"')
        # While it runs, the tree shows it on the newest checkpoint.
        tree = {n.get("key") or n.get("instance"): n for n in disktree.tree(guests.load(M, layout), layout)}
        assert tree["dbg"]["parent"] == tree["cp2"]["id"] and tree["cp2"]["parent"] == tree["cp1"]["id"]
    finally:
        with __import__("contextlib").suppress(Exception):
            qmp.command(str(g.qmp), "quit")
        p.wait(10)
    out = (tmp_path / "qemu-out").read_text()
    assert "verification failed" not in out and out.count("read 65536/65536") + out.count("read 61440/61440") == 2, out
    g.pid_file.unlink(missing_ok=True)
    vm.settle()                                             # stopped: the names are tidied
    assert sorted(f.name for f in g.instance.glob("disk*")) == ["disk.qcow2"] and "active" not in g.instance_meta()
    cp1, cp2 = layers.layer_at(layout, M, "cp1"), layers.layer_at(layout, M, "cp2")
    assert cp1.meta["consistency"] == "as after a power cut" and cp1.meta["note"] == "before"
    assert cp2.meta["on"] == "cp1" and g.instance_meta()["on"] == "cp2"
    # The files alone, after QEMU is gone: each has its data, through relative backing paths.
    assert layers.chain(g.disk)[1:] == [cp2.disk.resolve(), cp1.disk.resolve(), (img / "setup" / "disk.qcow2").resolve(),
                                        (img / "base.qcow2").resolve()]
    for disk, pattern, length in ((cp1.disk, "0xaa", "64k"), (cp2.disk, "0xbb", "64k"), (g.disk, "0xcc", "4k")):
        r = subprocess.run(["qemu-io", "-r", "-f", "qcow2", "-c", f"read -P {pattern} 0 {length}", str(disk)],
                           capture_output=True, text=True)
        assert r.returncode == 0 and "verification failed" not in r.stdout + r.stderr, (disk, r.stdout, r.stderr)
    assert cp1.disk.stat().st_nlink == 1 and cp2.disk.stat().st_nlink == 1


def test_cli_up_options():
    from wjtest.cli.dispatch import up_options
    assert up_options(["x/y", "--on", "base@v1", "--keep"]) == (["x/y"], {"layer": "base@v1", "life": "kept"})
    assert up_options(["--layer", "k", "--life", "readonly", "--owner", "a", "--display", "headless"])[1] == \
        {"layer": "k", "life": "readonly", "owner": "a", "display": "headless"}
    with pytest.raises(ui.Fatal):
        up_options(["--life", "forever"])
    assert server.up_options(["--on", "setup@v1", "--read-only"]) == {"layer": "setup@v1", "life": "readonly"}
    assert server.up_options(["--owner", "x"]) is None                 # only the daemon sets the owner


# ---- the daemon ------------------------------------------------------------------------------

@need_qemu_img
def test_api_vm_on_a_layer_keep_save_and_edit(daemon):  # noqa: F811
    layout = daemon.layout
    layered_image(layout, M, "v1")
    fake_project_layer(layout, M, "demo-0123456789ab", "v1")

    async def go():
        c, h = await client_for(daemon)
        try:
            r = await c.post(f"/api/v1/instances/{M}", json={"on": "nope", "name": "dbg-1"}, headers=h)
            assert r.status == 409 and "no layer" in await r.text()
            r = await c.post(f"/api/v1/instances/{M}", json={"on": "Bad Name"}, headers=h)
            assert r.status == 409
            lease = await (await c.post(f"/api/v1/instances/{M}", json={
                "on": "demo-0123456789ab", "name": "dbg-1", "life": "kept", "display": "headless",
                "memory_mb": 2048}, headers=h)).json()
            assert lease["ref"] == f"{M}/dbg-1" and lease["kept"] and lease["mem_mb"] == 2048
            j = await wait_job(c, h, lease["info"]["start_job"])
            assert j["argv"] == ["vm", "up", f"{M}/dbg-1", "--layer", "demo-0123456789ab", "--life", "kept",
                                 "--owner", daemon.user, "--display", "headless"]
            # The same name again is refused.
            r = await c.post(f"/api/v1/instances/{M}", json={"on": "setup", "name": "dbg-1"}, headers=h)
            assert r.status == 409 and "exists" in await r.text()
            # Temporary, then kept again.
            (layout.instances / M / "dbg-1").mkdir(parents=True, exist_ok=True)
            (layout.instances / M / "dbg-1" / "instance.json").write_text(json.dumps({"life": "kept", "owner": "me"}))
            r = await (await c.post(f"/api/v1/instances/{M}/dbg-1/keep", json={"kept": False}, headers=h)).json()
            assert r["kept"] is False
            lease = await (await c.get(f"/api/v1/leases/{lease['id']}", headers=h)).json()
            assert not lease["kept"] and lease["idle_s"] and lease["info"]["life"] == "temporary"
            assert json.loads((layout.instances / M / "dbg-1" / "instance.json").read_text())["life"] == "temporary"
            await c.post(f"/api/v1/instances/{M}/dbg-1/keep", json={"kept": True}, headers=h)
            # Save as a layer: a job with the saved layer's record; a project key's shape is refused.
            (layout.instances / M / "dbg-1" / "disk.qcow2").write_bytes(b"")
            r = await c.post(f"/api/v1/instances/{M}/dbg-1/save-layer", json={"name": "fix-0123456789ab"}, headers=h)
            assert r.status == 409 and "project" in await r.text()
            job = await (await c.post(f"/api/v1/instances/{M}/dbg-1/save-layer",
                                      json={"name": "my-fix", "note": "hi", "continue": True}, headers=h)).json()
            assert job["layer"] == "my-fix"
            j = await wait_job(c, h, job["id"])
            assert j["argv"][:4] == ["vm", "save-layer", f"{M}/dbg-1", "my-fix"]
            assert json.loads(j["argv"][4]) == {"kind": "saved", "owner": daemon.user, "note": "hi"}
            # A checkpoint needs a running instance.
            r = await c.post(f"/api/v1/instances/{M}/dbg-1/checkpoint", json={"name": "cp"}, headers=h)
            assert r.status == 409 and "not running" in await r.text()
            # A saved layer's note and expiry; the list shows its kind and owner.
            g = guests.load(f"{M}/dbg-2", layout)
            qemu.VM(g, layout).ensure_instance("setup")
            saved(layout, f"{M}/dbg-2", "kept-one")
            x = await (await c.patch(f"/api/v1/layers/{M}/kept-one", json={"note": "new", "expires": "2030-01-02"},
                                     headers=h)).json()
            assert (x["kind"], x["note"], x["expires"], x["owner"]) == ("saved", "new", "2030-01-02", "alice")
            x = await (await c.patch(f"/api/v1/layers/{M}/kept-one", json={"expires": None}, headers=h)).json()
            assert x["expires"] is None
            r = await c.patch(f"/api/v1/layers/{M}/demo-0123456789ab", json={"note": "x"}, headers=h)
            assert r.status == 404                               # project layers aren't edited
            ls = await (await c.get("/api/v1/layers", headers=h)).json()
            assert {(x["key"], x["kind"]) for x in ls[M]} == {("demo-0123456789ab", "project"), ("kept-one", "saved")}
            # One disk in detail.
            lay = layers.layer_at(layout, M, "kept-one")
            det = await (await c.get(f"/api/v1/disks/{M}", params={"id": os.path.realpath(lay.disk)},
                                     headers=h)).json()
            assert det["node"]["kind"] == "saved" and det["virtual_bytes"] == 16 * 1024 ** 2
            assert det["record"]["owner"] == "alice"
            assert (await c.get(f"/api/v1/disks/{M}", params={"id": "/etc/passwd"}, headers=h)).status == 404
        finally:
            await c.close()
    asyncio.run(go())


def test_caps_and_names_for_users_of_a_node(daemon, tmp_path, monkeypatch):  # noqa: F811
    import os
    from pathlib import Path
    (Path(os.environ["WJTEST_CONFIG"]) / "config.toml").write_text("[node]\nkept_per_user = 1\nkept_gb = 1\n")
    alice = server.Caller("alice", admin=False, remote=True)
    assert daemon.instance_name("dbg", alice) == "alice-dbg"
    assert daemon.instance_name("alice-dbg", alice) == "alice-dbg"
    assert daemon.instance_name("dbg", server.Caller("me", admin=True)) == "dbg"
    g = guests.load(M, daemon.layout)
    assert daemon.layer_name(g, "fix", alice) == "alice.fix"
    assert daemon.instance_name("default", server.Caller("me", admin=True)) == "default"   # an ordinary name
    with pytest.raises(server.Refused):
        daemon.instance_name("l-abc", server.Caller("me", admin=True))
    inst = daemon.layout.instances / M / "alice-a"
    inst.mkdir(parents=True)
    (inst / "instance.json").write_text(json.dumps({"life": "kept", "owner": "alice"}))
    with pytest.raises(server.Refused, match="keeps 1 instances"):
        daemon.check_caps(alice, kept=True)
    daemon.check_caps(alice)                                   # a temporary one is fine
    daemon.check_caps(server.Caller("alice", admin=True, remote=True), kept=True)   # admins have no cap


@need_qemu_img
def test_a_lease_may_name_a_saved_layer(daemon):  # noqa: F811
    """A project uses a saved layer only by naming it (`wjtest lease <machine> --on X`)."""
    layout = daemon.layout
    layered_image(layout, M, "v1")
    g = guests.load(f"{M}/dbg-2", layout)
    qemu.VM(g, layout).ensure_instance("setup")
    saved(layout, f"{M}/dbg-2", "fix")

    async def go():
        c, h = await client_for(daemon)
        try:
            lease = await (await c.post("/api/v1/leases", json={"target": f"qemu:{M}", "layer": "fix"},
                                        headers=h)).json()
            j = await wait_job(c, h, lease["info"]["start_job"])
            assert j["argv"] == ["vm", "up", lease["ref"], "--layer", "fix"]
            r = await c.post("/api/v1/leases", json={"target": f"qemu:{M}", "layer": "nope"}, headers=h)
            assert r.status == 409
        finally:
            await c.close()
    asyncio.run(go())


# ---- the default VM is an ordinary kept VM ---------------------------------------------------

@need_qemu_img
def test_the_default_vm_is_an_ordinary_kept_vm(tmp_path):
    layout = config.Layout(tmp_path / "home")
    img = layered_image(layout, M, "v1")
    d = guests.load(M, layout)
    vm = qemu.VM(d, layout)
    vm.ensure_instance()
    m = d.instance_meta()
    assert (m["life"], m["display"], d.life) == ("kept", "window", "kept")    # kept, in a window
    # Its reset goes to the current image, even when it was made on another layer.
    layered_image(layout, M, "v2")
    vm.reset()
    vm.ensure_instance()
    assert disktree.backing(d.disk) == layout.images / M / "v2" / "setup" / "disk.qcow2"
    # It can be discarded like any VM; its next use makes a new one.
    vm.discard()
    assert not d.instance.exists()
    vm.ensure_instance()
    assert d.disk.exists() and d.life == "kept"
    # And it can be made on any layer, kept or not.
    vm.discard()
    vm.ensure_instance("base@v1", life="temporary")
    assert disktree.backing(d.disk) == img / "base.qcow2" and d.life == "temporary"


@need_qemu_img
def test_forwards_are_kept_and_changed_on_an_existing_instance(tmp_path):
    layout = config.Layout(tmp_path / "home")
    layered_image(layout, M, "v1")
    g = guests.load(f"{M}/fw", layout)
    vm = qemu.VM(g, layout)
    vm.ensure_instance("setup", life="kept", forwards=[[17311, 7311]])
    assert g.instance_meta()["forwards"] == [[17311, 7311]]
    vm.ensure_instance()                                        # none given: kept as they are
    assert g.instance_meta()["forwards"] == [[17311, 7311]]
    vm.ensure_instance(forwards=[[17311, 7311], [17312, 7312]])  # new ones: from this start
    assert g.instance_meta()["forwards"] == [[17311, 7311], [17312, 7312]]


@need_qemu_img
def test_vm_up_forwards_on_an_existing_vm(daemon, monkeypatch):  # noqa: F811
    """`vm up <ref> --forwards H:G` on a stopped VM: passed to its start (instance.json takes them);
    refused while it runs, and when malformed."""
    layout = daemon.layout
    layered_image(layout, M, "v1")
    g = guests.load(f"{M}/fw", layout)
    qemu.VM(g, layout).ensure_instance("setup", life="kept", owner=daemon.user)

    async def go():
        c, h = await client_for(daemon)
        try:
            argv = ["vm", "up", f"{M}/fw", "--forwards", "17311:7311,17312:7312"]
            r = await c.post("/api/v1/jobs", json={"argv": ["vm", "up", f"{M}/fw", "--forwards", "80:22"]}, headers=h)
            assert r.status == 409 and "unexpected" in await r.text()
            job = await (await c.post("/api/v1/jobs", json={"argv": argv}, headers=h)).json()
            assert job["argv"] == ["vm", "up", f"{M}/fw", "--forwards", "17311:7311,17312:7312"]
            await wait_job(c, h, job["id"])
            from wjtest.daemon import server
            monkeypatch.setattr(server.Daemon, "_running", lambda self, g: True)
            r = await c.post("/api/v1/jobs", json={"argv": argv}, headers=h)
            assert r.status == 409 and "stop it first" in await r.text()
        finally:
            await c.close()
    asyncio.run(go())


@need_qemu_img
def test_vm_up_again_while_its_start_is_pending_is_the_same_start(daemon):  # noqa: F811
    """A second `vm up <guest>/<name> --on L --keep` before the first has made the VM (its
    lease waiting or starting) gets the first's start, which keeps --life and --owner; it
    used to submit a second `vm up --layer L` that won the race and made the VM temporary."""
    layout = daemon.layout
    layered_image(layout, M, "v1")

    async def go():
        c, h = await client_for(daemon)
        try:
            argv = ["vm", "up", f"{M}/twice", "--on", "setup", "--keep"]
            first = await (await c.post("/api/v1/jobs", json={"argv": argv}, headers=h)).json()
            got = first["argv"]
            assert got[got.index("--life") + 1] == "kept" and got[got.index("--owner") + 1] == daemon.user
            again = await (await c.post("/api/v1/jobs", json={"argv": argv}, headers=h)).json()
            assert again["id"] == first["id"]
        finally:
            await c.close()
    asyncio.run(go())


@need_qemu_img
def test_daemon_default_vm_rules(daemon):  # noqa: F811
    layout = daemon.layout
    layered_image(layout, M, "v1")

    async def go():
        c, h = await client_for(daemon)
        try:
            # The bare name makes the default VM, owned by who made it.
            job = await (await c.post("/api/v1/jobs", json={"argv": ["vm", "up", M]}, headers=h)).json()
            assert job["argv"] == ["vm", "up", M, "--owner", daemon.user]
            await wait_job(c, h, job["id"])
            # A named VM that doesn't exist needs a layer.
            r = await c.post("/api/v1/jobs", json={"argv": ["vm", "up", f"{M}/nope"]}, headers=h)
            assert r.status == 409 and "--on" in await r.text()
            # The default VM can be made temporary, like any VM.
            g = guests.load(M, layout)
            qemu.VM(g, layout).ensure_instance()
            r = await (await c.post(f"/api/v1/instances/{M}/default/keep", json={"kept": False}, headers=h)).json()
            assert r["kept"] is False and g.life == "temporary"
            # Discarding it is allowed (a job: the fake one here).
            r = await c.post(f"/api/v1/instances/{M}/default/discard", headers=h)
            assert r.status == 200
        finally:
            await c.close()
    asyncio.run(go())


def stub_vm(tmp_path, monkeypatch, *, ssh_ok, stops_after):
    """A VM whose QEMU 'runs' until `stops_after` checks; records what down() asked for."""
    layout = config.Layout(tmp_path / "home")
    g = guests.load(M, layout)
    g.instance.mkdir(parents=True)
    g.port_file.write_text("2222\n")
    vm = qemu.VM(g, layout)
    calls, checks = [], [0]

    def running():
        checks[0] += 1
        return checks[0] <= stops_after
    monkeypatch.setattr(vm, "running", running)
    monkeypatch.setattr(vm, "ssh_ok", lambda cmd: ssh_ok)
    real_run = subprocess.run
    monkeypatch.setattr(qemu.subprocess, "run", lambda args, **kw: calls.append(("ssh", args[-1]))
                        if args[0] == "ssh" else real_run(args, **kw))
    monkeypatch.setattr(qmp, "command", lambda sock, what, *a, **kw: calls.append(("qmp", what)))
    monkeypatch.setattr(qemu.time, "sleep", lambda s: None)
    return vm, calls


def test_stop_shuts_down_from_inside_over_ssh(tmp_path, monkeypatch):
    vm, calls = stub_vm(tmp_path, monkeypatch, ssh_ok=True, stops_after=3)
    assert vm.down() is True
    assert calls == [("ssh", "sudo systemctl poweroff")]          # no ACPI: no dialog to answer


def test_stop_falls_back_to_acpi_then_to_quit(tmp_path, monkeypatch):
    vm, calls = stub_vm(tmp_path, monkeypatch, ssh_ok=False, stops_after=3)
    assert vm.down() is True and calls == [("qmp", "system_powerdown")]
    # SSH answers but the guest doesn't go down: ACPI half-way, QEMU stopped at the end.
    vm, calls = stub_vm(tmp_path / "b", monkeypatch, ssh_ok=True, stops_after=10 ** 6)
    assert vm.down(timeout=20) is False
    assert calls == [("ssh", "sudo systemctl poweroff"), ("qmp", "system_powerdown"), ("qmp", "quit")]


def eltorito_iso(path, platforms):
    """A minimal ISO with an El Torito boot catalog naming these platforms (0: BIOS, 0xEF: EFI)."""
    data = bytearray(2048 * 21)
    data[0x8001:0x8006] = b"CD001"
    brvd = 17 * 2048
    data[brvd:brvd + 6] = b"\0CD001"
    data[brvd + 7:brvd + 30] = b"EL TORITO SPECIFICATION"
    data[brvd + 0x47:brvd + 0x4B] = (20).to_bytes(4, "little")
    cat = 20 * 2048
    data[cat], data[cat + 1] = 1, platforms[0]
    data[cat + 32] = 0x88
    for k, p in enumerate(platforms[1:]):
        off = cat + 64 + 64 * k
        data[off], data[off + 1] = 0x91 if k == len(platforms) - 2 else 0x90, p
    path.write_bytes(bytes(data))
    return path


def test_the_firmware_an_iso_boots_with(tmp_path):
    assert qemu.iso_firmware(eltorito_iso(tmp_path / "bios.iso", [0])) == "bios"
    assert qemu.iso_firmware(eltorito_iso(tmp_path / "both.iso", [0, 0xEF])) == "uefi"
    assert qemu.iso_firmware(eltorito_iso(tmp_path / "efi.iso", [0xEF])) == "uefi"
    (tmp_path / "plain.iso").write_bytes(b"\0" * 0x9000)
    assert qemu.iso_firmware(tmp_path / "plain.iso") == "bios"


def test_compatible_hardware_needs_no_virtio_drivers(tmp_path):
    layout = config.Layout(tmp_path / "home")
    g = guests.Guest("odd", {**guests.load(M, layout).conf, "GUEST_HARDWARE": "compatible", "GUEST_CPUS": "3"}, layout)
    files = qemu.Files(disk=tmp_path / "d.qcow2", vars=tmp_path / "v", qmp=tmp_path / "q", pid=tmp_path / "p",
                       serial=tmp_path / "s", live_iso=tmp_path / "x.iso")
    for display in ("gtk", "egl-headless"):
        cmd = qemu.build_command(g, "run", files, port=2222, ovmf_code="/x", name="n", display=display, lab_mac="52:54:00:00:00:01")
        line = " ".join(cmd)
        assert "virtio" not in line, line
        assert "ide-hd,drive=hd0,bus=ide.4,bootindex=0" in cmd and "ide-cd,drive=inst,bus=ide.0,bootindex=1" in cmd
        assert "-vga std" in line and "model=e1000" in line and "e1000,netdev=lab" in line
        assert cmd[cmd.index("-smp") + 1] == "3"
    inst = qemu.build_command(g, "install", files, port=2222, ovmf_code="/x", name="n")
    assert "virtio" not in " ".join(inst)


def test_each_hardware_part_can_be_set_on_its_own(tmp_path):
    layout = config.Layout(tmp_path / "home")
    base = {**guests.load(M, layout).conf, "GUEST_HARDWARE": "compatible"}
    files = qemu.Files(disk=tmp_path / "d.qcow2", vars=tmp_path / "v", qmp=tmp_path / "q", pid=tmp_path / "p",
                       serial=tmp_path / "s")

    def cmd(**conf):
        g = guests.Guest("odd", {**base, **conf}, layout)
        return " ".join(qemu.build_command(g, "run", files, port=2222, ovmf_code="/x", name="n", display="none"))
    line = cmd(GUEST_VIDEO="virtio", GUEST_DISK_BUS="nvme", GUEST_NIC="rtl8139")
    assert "-device virtio-vga -display none" in line and "-device nvme,drive=hd0,serial=wjtest-hd0,bootindex=0" in line
    assert "model=rtl8139" in line and "ide-hd" not in line
    assert "-vga cirrus" in cmd(GUEST_VIDEO="cirrus") and "model=e1000e" in cmd(GUEST_NIC="e1000e")
    # Extra arguments come last (before the VNC socket), split as a shell would.
    assert cmd(GUEST_QEMU_ARGS="-device virtio-keyboard-pci -global 'a.b=c d'").endswith(
        "-device virtio-keyboard-pci -global a.b=c d")
    parts = qemu.hardware_parts(guests.Guest("odd", {**base, "GUEST_NIC": "rtl8139"}, layout))
    assert parts == {"preset": "compatible", "disk_bus": "sata", "nic": "rtl8139", "video": "std",
                     "firmware": parts["firmware"], "qemu_args": ""}
    with pytest.raises(ui.Fatal, match="nic 'tulip'"):
        cmd(GUEST_NIC="tulip")


@need_qemu_img
def test_a_plain_machine_from_an_iso_is_a_blank_disk_booting_it(tmp_path, monkeypatch):
    layout = config.Layout(tmp_path / "home")
    iso = eltorito_iso(tmp_path / "odd.iso", [0])
    g = guests.Guest("odd", {"GUEST_OS": "linux", "GUEST_INSTALL": "plain", "GUEST_SOURCE_KIND": "iso",
                             "GUEST_IMAGE_FILE": str(iso), "GUEST_DISK": "2G"}, layout)
    vm = qemu.VM(g, layout)
    monkeypatch.setattr(vm, "_vars_for", lambda image: (image / "OVMF_VARS.base.fd").write_bytes(b""))
    vm.create()
    meta = g.image_meta()
    assert meta["plain"] and meta["cdrom"] == str(iso.resolve()) and meta["firmware"] == "bios"
    assert meta["sources"][0]["kind"] == "installer ISO"
    assert qemu.disk_is_blank(g.image() / "base.qcow2")


def test_an_instance_says_when_it_boots_an_iso(daemon):  # noqa: F811
    layout = daemon.layout
    img = layout.images / M / "v1"
    img.mkdir(parents=True)
    (img / "base.qcow2").write_bytes(b"")
    (layout.images / M / "current").symlink_to("v1")
    g = guests.load(f"{M}/dbg", layout)
    g.instance.mkdir(parents=True)
    (g.instance / "instance.json").write_text('{"life": "kept"}')
    assert daemon.instance_info(g)["boots_iso"] is False
    (g.instance / "instance.json").write_text('{"life": "kept", "iso": "/x.iso"}')      # started from the ISO row
    assert daemon.instance_info(g)["boots_iso"] is True
    (g.instance / "instance.json").write_text('{"life": "kept"}')
    (img / "image.json").write_text('{"cdrom": "/x.iso"}')                                # a live machine
    assert daemon.instance_info(g)["boots_iso"] is True
    # Suspended: when it was saved, for the UI's badge and its Resume button.
    assert daemon.instance_info(g)["suspended"] is None
    (g.instance / "memory.state").write_bytes(b"x")
    (g.instance / "state.json").write_text('{"saved": "2026-11-24T12:00:00"}')
    info = daemon.instance_info(g)
    assert info["suspended"] == "2026-11-24T12:00:00" and info["suspend_refusal"] == ""


def kept_instance(tmp_path, run=None):
    root = tmp_path / "h"   # short: QMP's socket path has a length limit
    layout = config.Layout(root)
    layout.init()
    layered_image(layout, M, "v1")
    g = guests.load(f"{M}/sus", layout)
    vm = qemu.VM(g, layout)
    vm.ensure_instance("setup", life="kept", owner="alice")
    (g.instance / "run.json").write_text(json.dumps(run or {"display": "none", "hardware": "modern", "gl": False}))
    return layout, g, vm


@need_qemu_img
def test_what_can_be_suspended(tmp_path):
    layout, g, vm = kept_instance(tmp_path)
    assert vm.suspend_refusal() == ""
    (g.instance / "run.json").write_text('{"gl": true}')
    assert "virtio with GL" in vm.suspend_refusal()
    (g.instance / "run.json").unlink()
    assert "no record of how it was started" in vm.suspend_refusal()
    im = g.instance_meta()
    for life, why in (("temporary", "Keep it first"), ("readonly", "read-only")):
        (g.instance / "instance.json").write_text(json.dumps({**im, "life": life}))
        assert why in vm.suspend_refusal()


@need_qemu_img
def test_a_suspended_vm_keeps_its_state_until_its_disk_changes(tmp_path):
    layout, g, vm = kept_instance(tmp_path)
    vm.state_file.write_bytes(b"x")
    (g.instance / "state.json").write_text('{"saved": "2026-11-24T12:00:00"}')
    assert vm.saved_state()["saved"].startswith("2026")
    with pytest.raises(ui.Fatal, match="suspended"):
        vm.save_layer("mine", {"kind": "saved", "owner": "alice"})
    vm.reset()
    assert vm.saved_state() is None and not vm.state_file.exists()


@need_qemu_img
@pytest.mark.skipif(not shutil.which("qemu-system-x86_64"), reason="needs QEMU")
def test_suspend_and_resume_with_real_qemu(tmp_path):
    layout, g, vm = kept_instance(tmp_path)
    p = qemu_paused(g, tmp_path, "hd0")
    hmp = lambda c: qmp.command(str(g.qmp), "human-monitor-command", {"command-line": c})  # noqa: E731
    try:
        hmp('qemu-io hd0 "write -P 0x5a 0 64k"')
        vm.suspend()
        p.wait(10)
    finally:
        if p.poll() is None:
            p.kill()
    saved = vm.saved_state()
    assert saved and saved["display"] == "none" and saved["bytes"] > 0 and saved["qemu"] == qemu.qemu_version()
    assert not vm.running() and not (g.instance / "memory.state.part").exists()
    # Its next start: QEMU waiting for the state (-incoming defer), loaded, running again.
    def incoming(mem):
        g.qmp.unlink(missing_ok=True)
        q = subprocess.Popen(["qemu-system-x86_64", "-display", "none", "-machine", "q35", "-nodefaults", "-m", mem,
                              "-drive", f"file={g.disk},if=none,id=hd0,format=qcow2", "-device", "virtio-blk-pci,drive=hd0",
                              "-incoming", "defer", "-qmp", f"unix:{util.short_sock(g.qmp)},server=on,wait=off", "-pidfile", str(g.pid_file)],
                             stdout=open(tmp_path / "qemu-out", "a"), stderr=open(g.qemu_log, "w"))
        for _ in range(100):
            if g.qmp.exists() and g.pid_file.exists():
                break
            time.sleep(0.05)
        time.sleep(0.2)
        return q
    q = incoming("128")           # qemu_paused's QEMU has QEMU's default memory: 128 MiB
    try:
        vm._resume(saved)
        assert qmp.command(str(g.qmp), "query-status")["status"] == "running"
        assert vm.saved_state() is None                       # used once
        hmp('qemu-io hd0 "read -P 0x5a 0 64k"')
    finally:
        with __import__("contextlib").suppress(Exception):
            qmp.command(str(g.qmp), "quit")
        q.wait(10)
    assert "read 65536/65536" in (tmp_path / "qemu-out").read_text()
    # Hardware that doesn't match: QEMU can't load it; the state is set aside, the VM stays stopped.
    g.pid_file.unlink(missing_ok=True)
    p = qemu_paused(g, tmp_path, "hd0")
    try:
        vm.suspend()
        p.wait(10)
    finally:
        if p.poll() is None:
            p.kill()
    saved = vm.saved_state()
    q = incoming("256")
    try:
        with pytest.raises(ui.Fatal, match="couldn't resume"):
            vm._resume(saved)
    finally:
        if q.poll() is None:
            q.kill()
    assert (g.instance / "memory.state.failed").exists() and vm.saved_state() is None


def test_how_a_vm_was_started_is_shown(daemon):  # noqa: F811
    layout = daemon.layout
    g = guests.load(f"{M}/dbg", layout)
    g.instance.mkdir(parents=True)

    async def go():
        c, h = await client_for(daemon)
        try:
            r = await c.get(f"/api/v1/instances/{M}/dbg/run", headers=h)
            assert r.status == 404
            (g.instance / "run.json").write_text(json.dumps({"video": "std", "cmd": ["qemu-system-x86_64", "-m", "4G"]}))
            r = await (await c.get(f"/api/v1/instances/{M}/dbg/run", headers=h)).json()
            assert r["cmd"][-1] == "4G" and r["running"] is False
        finally:
            await c.close()
    asyncio.run(go())


def test_a_vm_keeps_what_its_tools_reported(daemon):  # noqa: F811
    layout = daemon.layout
    img = layout.images / M / "v1"
    img.mkdir(parents=True)
    (img / "base.qcow2").write_bytes(b"")
    (img / "image.json").write_text('{"plain": true, "cdrom": "/x.iso"}')
    (layout.images / M / "current").symlink_to("v1")
    g = guests.load(f"{M}/dbg", layout)
    g.instance.mkdir(parents=True)
    (g.instance / "instance.json").write_text('{"life": "kept"}')

    async def go():
        c, h = await client_for(daemon)
        try:
            t = await (await c.get(f"/api/v1/instances/{M}/dbg/tools", headers=h)).json()
            assert t["status"] == "stopped" and not t["record"] and not t["built_in"] and t["boots_iso"]
            assert t["lines"]["linux"].endswith("| sudo sh")
            r = await c.post(f"/api/v1/instances/{M}/dbg/tools", json={"report": {"name": "Gentoo", "package_manager": "emerge",
                                                                                 "nested": {"no": 1}}}, headers=h)
            assert r.status == 200
            rec = g.instance_meta()["tools"]
            assert rec["name"] == "Gentoo" and "nested" not in rec and rec["installed"]
            t = await (await c.get(f"/api/v1/instances/{M}/dbg/tools", headers=h)).json()
            assert t["record"]["package_manager"] == "emerge"
        finally:
            await c.close()
    asyncio.run(go())


def test_tools_status_from_ssh(tmp_path, monkeypatch):
    from wjtest.catalog import guesttools
    layout = config.Layout(tmp_path / "h")
    g = guests.load(f"{M}/dbg", layout)
    g.instance.mkdir(parents=True)
    (g.instance / "instance.json").write_text('{"life": "kept"}')
    vm = qemu.VM(g, layout)
    monkeypatch.setattr(vm, "running", lambda: True)
    monkeypatch.setattr(g, "image_meta", lambda *a: {"plain": True})
    answers = {}
    monkeypatch.setattr(qemu.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, answers["rc"], answers["out"], ""))
    monkeypatch.setattr(vm, "ssh_opts", lambda: [])
    for rc, out, rec, want in ((255, "", None, "missing"), (255, "", {"name": "x"}, "attention"),
                               (0, guesttools.version() + "\n", {"name": "x"}, "ok"), (0, "old\n", {"name": "x"}, "outdated")):
        answers.update(rc=rc, out=out)
        (g.instance / "instance.json").write_text(json.dumps({"life": "kept", **({"tools": rec} if rec else {})}))
        assert vm.tools_status()["status"] == want, (rc, out, rec)


@need_qemu_img
def test_a_layers_own_settings_reach_the_vms_on_it(tmp_path):
    layout = config.Layout(tmp_path / "home")
    layout.init()
    layered_image(layout, M, "v1")
    g = guests.load(f"{M}/dbg-1", layout)
    qemu.VM(g, layout).ensure_instance("setup", life="kept")
    lay = saved(layout, f"{M}/dbg-1", "offline")
    g2 = guests.load(f"{M}/dbg-2", layout)
    qemu.VM(g2, layout).ensure_instance("offline")
    m = guests.load(M, layout)
    base, setup = layers.resolve(layout, m, "base@v1"), layers.resolve(layout, m, "setup@v1")
    assert [x.kind for x in layers.lineage(layout, m, lay)] == ["saved", "setup", "base"]
    # Nothing set: the machine's.
    assert qemu.network_of(g2) and layers.inherited(layout, g2, lay, "network") == (None, None)
    # The nearest disk that says wins: the base, then the saved layer over it.
    layers.write_record(layers.record_file(m, base), {"network": False, "label": "clean install"})
    assert not qemu.network_of(g2) and layers.settings_of(m, base) == {"label": "clean install", "network": False}
    layers.write_record(layers.record_file(m, lay), {"network": True})
    assert qemu.network_of(g2)
    v, frm = layers.inherited(layout, m, setup, "network")
    assert v is False and frm.kind == "base"
    # None removes a setting: inherited again.
    layers.write_record(layers.record_file(m, lay), {"network": None})
    assert not qemu.network_of(g2) and "network" not in lay.meta


@need_qemu_img
def test_renaming_a_saved_layer_keeps_what_stands_on_it(tmp_path):
    layout = config.Layout(tmp_path / "home")
    layout.init()
    layered_image(layout, M, "v1")
    g = guests.load(f"{M}/dbg-1", layout)
    qemu.VM(g, layout).ensure_instance("setup", life="kept")
    saved(layout, f"{M}/dbg-1", "my-fix")
    g2 = guests.load(f"{M}/dbg-2", layout)
    qemu.VM(g2, layout).ensure_instance("my-fix")
    saved(layout, f"{M}/dbg-2", "my-fix-2")
    g3 = guests.load(f"{M}/dbg-3", layout)
    qemu.VM(g3, layout).ensure_instance("my-fix")
    with pytest.raises(ui.Fatal, match="already"):
        layers.rename_saved(layout, g, "my-fix", "my-fix-2")
    with pytest.raises(ui.Fatal, match="bad layer name"):
        layers.rename_saved(layout, g, "my-fix", "Bad Name")
    new = layers.rename_saved(layout, g, "my-fix", "libfoo-fix")
    assert new.key == "libfoo-fix" and new.meta["key"] == "libfoo-fix" and layers.layer_at(layout, M, "my-fix") is None
    # The layer saved on it and the VM made on it follow: their backing files and records.
    lay2 = layers.layer_at(layout, M, "my-fix-2")
    assert layers.chain(lay2.disk)[1] == new.disk.resolve()
    assert lay2.meta["on"] == "libfoo-fix" and lay2.meta["parent"]["key"] == "libfoo-fix"
    assert os.path.normpath(lay2.dir / lay2.meta["parent"]["disk"]) == str(new.disk)
    assert disktree.backing(g3.disk) == new.disk and g3.instance_meta()["on"] == "libfoo-fix"
    assert layers.start_layer(layout, g3).key == "libfoo-fix"
    nodes = {n.get("key"): n for n in disktree.tree(guests.load(M, layout), layout) if n.get("key")}
    assert nodes["my-fix-2"]["parent"] == nodes["libfoo-fix"]["id"]


@need_qemu_img
def test_api_disk_settings_and_rename(daemon):  # noqa: F811
    layout = daemon.layout
    layered_image(layout, M, "v1")
    g = guests.load(f"{M}/dbg-1", layout)
    qemu.VM(g, layout).ensure_instance("setup", life="kept")
    lay = saved(layout, f"{M}/dbg-1", "kept-one")

    async def go():
        c, h = await client_for(daemon)
        try:
            det = await (await c.get(f"/api/v1/disks/{M}", params={"id": os.path.realpath(lay.disk)}, headers=h)).json()
            st = det["settings"]
            assert st["editable"] and st["renamable"] and st["own"] == {} and st["inherited"] == {"network": True}
            assert st["from"]["network"] is None and st["spec"] == "kept-one"
            r = await c.patch(f"/api/v1/disks/{M}/settings", json={"spec": "setup@v1", "network": False, "label": "  a  b "}, headers=h)
            assert (await r.json())["own"] == {"label": "a b", "network": False}
            r = await c.patch(f"/api/v1/disks/{M}/settings", json={"spec": "setup@v1", "note": "x"}, headers=h)
            assert r.status == 409                              # a saved layer's only
            r = await c.patch(f"/api/v1/disks/{M}/settings", json={"spec": "kept-one", "network": "off"}, headers=h)
            assert r.status == 409
            r = await c.patch(f"/api/v1/disks/{M}/settings", json={"spec": "kept-one", "note": "n2", "expires": "2031-02-03"}, headers=h)
            assert r.status == 200 and lay.meta["note"] == "n2" and lay.meta["expires"] == "2031-02-03"
            det = await (await c.get(f"/api/v1/disks/{M}", params={"id": os.path.realpath(lay.disk)}, headers=h)).json()
            assert det["settings"]["inherited"] == {"network": False} and det["settings"]["from"]["network"] == {"kind": "setup", "name": "v1"}
            r = await c.post(f"/api/v1/layers/{M}/kept-one/rename", json={"name": "bad name"}, headers=h)
            assert r.status == 409
            r = await c.post(f"/api/v1/layers/{M}/setup/rename", json={"name": "x"}, headers=h)
            assert r.status == 404
            r = await (await c.post(f"/api/v1/layers/{M}/kept-one/rename", json={"name": "renamed"}, headers=h)).json()
            assert r == {"key": "renamed", "was": "kept-one", "spec": "renamed"}
            assert layers.layer_at(layout, M, "renamed").meta["note"] == "n2"
        finally:
            await c.close()
    asyncio.run(go())
