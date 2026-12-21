"""Machines, the catalog, layer keys, instances on layers and image gc.
No VMs: images are small qcow2 files (qemu-img) or empty files."""

import asyncio
import json
import subprocess

import tomllib

import pytest

from wjtest import config
from wjtest.catalog import guests, layers, machines, prepare
from wjtest import project, ui, util
from wjtest.providers import qemu

from test_daemon import client_for, daemon  # noqa: F401 (fixture)

need_qemu_img = pytest.mark.skipif(not util.qemu_img(), reason="qemu-img not installed")


# ---- machines and the catalog ------------------------------------------------------------------

def test_machines_resolve_from_the_catalog():
    s = machines.load_settings("ubuntu-gnome")
    assert s["GUEST_DESKTOP"] == "ubuntu-desktop-minimal gnome-shell-extension-appindicator"
    assert s["GUEST_DESC"] == "Ubuntu 24.04 LTS, GNOME 46" and s["GUEST_SESSION_DEFAULT"] == "x11"
    assert machines.load_settings("debian-xfce")["GUEST_DISK"] == "24G"   # the machine's own value wins
    w = machines.load_settings("windows11")
    assert w["GUEST_OS"] == "windows" and w["GUEST_MEMORY"] == "8G" and "GUEST_DESKTOP" not in w


def test_every_catalog_entry_resolves():
    cat = machines.catalog()
    for name, e in cat.items():
        for desk in e.get("desktops", {}) or [None]:
            s = machines.settings(name, {"from": name, **({"desktop": desk} if desk else {})}, cat)
            assert s.get("GUEST_FAMILY") or s["GUEST_OS"] in ("windows", "macos"), name
            # A download, except Windows from an ISO of one's own (WJTEST_WIN_ISO: windows-10).
            assert s.get("GUEST_IMAGE_URL") or s.get("GUEST_IMAGE_INDEX") or s.get("GUEST_ISO_URL") \
                or s["GUEST_OS"] == "windows", name
            if desk:
                assert s["GUEST_DM"] and (s.get("GUEST_SESSION_X11") or s.get("GUEST_SESSION_WAYLAND")), (name, desk)
                assert s[f"GUEST_SESSION_{s['GUEST_SESSION_DEFAULT'].upper()}"], (name, desk)


def test_add_writes_a_definition_and_remove_deletes_it():
    name, path = machines.add("alma-10")      # one desktop: picked without asking
    assert name == "alma-10-gnome" and path.parent == machines.user_dir()
    assert guests.load(name, config.Layout()).desc == "AlmaLinux 10, GNOME"
    assert "dnf -y install epel-release" in machines.load_settings(name)["GUEST_REPOS"].splitlines()
    with pytest.raises(ui.Fatal, match="exists"):
        machines.add("alma-10")
    with pytest.raises(ui.Fatal, match="which desktop"):
        machines.add("debian-13")
    with pytest.raises(ui.Fatal, match="no desktop"):
        machines.add("debian-13", desktop="lxqt")
    n2, _ = machines.add("debian-13", desktop="kde", name="deb-kde", memory="8G")
    assert machines.load_settings(n2)["GUEST_MEMORY"] == "8G"
    assert machines.remove(name) == path and name not in machines.names()


def test_custom_machine():
    name, _ = machines.add("custom", name="mint-22", custom={
        "desc": "Linux Mint 22", "install": "cloud-image", "family": "apt", "image_url": "https://example/x.img",
        "desktop": {"packages": ["cinnamon", "lightdm"], "dm": "lightdm", "x11": "cinnamon", "default": "x11"}})
    s = machines.load_settings(name)
    assert s["GUEST_DESKTOP"] == "cinnamon lightdm" and s["GUEST_SESSION_X11"] == "cinnamon"
    assert s["GUEST_IMAGE_URL"] == "https://example/x.img" and s["GUEST_DESC"] == "Linux Mint 22"


def test_no_machines_until_added(tmp_path, monkeypatch):
    """Decided 2026-11-19: the machine list starts empty."""
    monkeypatch.setenv("WJTEST_CONFIG", str(tmp_path / "empty-config"))
    assert machines.names() == []


# ---- layers ----------------------------------------------------------------------------------

def qcow(path, backing=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [util.qemu_img(), "create", "-q", "-f", "qcow2"]
    if backing:
        import os
        cmd += ["-b", os.path.relpath(backing, path.parent), "-F", "qcow2"]
    subprocess.run([*cmd, str(path), "16M"], check=True)


def layered_image(layout, machine, version, current=True):
    img = layout.images / machine / version
    qcow(img / "base.qcow2")
    (img / "OVMF_VARS.base.fd").write_bytes(b"vars")
    (img / "image.json").write_text(json.dumps({"guest": machine, "layout": "layered"}))
    qcow(img / "setup" / "disk.qcow2", img / "base.qcow2")
    (img / "setup" / "OVMF_VARS.fd").write_bytes(b"vars")
    (img / "setup" / "layer.json").write_text(json.dumps({"kind": "setup", "hash": "s1", "image": version}))
    if current:
        link = layout.images / machine / "current"
        link.unlink(missing_ok=True)
        link.symlink_to(version)
    return img


def fake_project_layer(layout, machine, key, image, built="2026-11-18T10:00:00"):
    parent = layers.top_of(layout.images / machine / image)
    d = layers.project_dir(layout, machine, key)
    qcow(d / "disk.qcow2", parent.disk)
    (d / "OVMF_VARS.fd").write_bytes(b"vars")
    (d / "layer.json").write_text(json.dumps({"kind": "project", "key": key, "image": image, "hash": "x",
                                              "project": key.rsplit("-", 1)[0], "built": built}))
    return layers.project_layer(layout, machine, key)


def make_project(tmp_path, prepare_toml):
    root = tmp_path / "proj"
    (root / "wjtest/prepare").mkdir(parents=True)
    (root / "wjtest/prepare/linux.sh").write_text("echo hi\n")
    (root / "wjtest.toml").write_text('[project]\nname = "demo"\n' + prepare_toml)
    return project.find(root)


PREP = '[prepare.linux]\nscript = "wjtest/prepare/linux.sh"\n[prepare.linux.packages]\napt = ["cmake"]\n' \
       'dnf = ["cmake"]\n"alma-10" = ["cmake3"]\n'


@need_qemu_img
def test_layer_keys_follow_their_inputs(tmp_path):
    layout = config.Layout(tmp_path / "home")
    layered_image(layout, "ubuntu-gnome", "v1")
    g = guests.load("ubuntu-gnome", layout)
    p = make_project(tmp_path, PREP)
    k1 = prepare.key_for(p, g)
    assert k1.startswith("demo-") and k1 == prepare.key_for(p, g)
    (p.root / "wjtest/prepare/linux.sh").write_text("echo changed\n")
    k2 = prepare.key_for(p, g)
    assert k2 != k1                                           # the script changed
    layered_image(layout, "ubuntu-gnome", "v2")
    assert prepare.key_for(p, guests.load("ubuntu-gnome", layout)) != k2   # a new image version
    assert prepare.key_for(make_project(tmp_path / "b", ""), g) is None    # no [prepare]


def test_flat_image_with_the_projects_packages_needs_no_layer(tmp_path):
    layout = config.Layout(tmp_path / "home")
    img = layout.images / "ubuntu-gnome" / "wjtest-import"
    img.mkdir(parents=True)
    (img / "base.qcow2").write_bytes(b"")
    (img / "image.json").write_text(json.dumps({"includes_prepare": ["demo"]}))
    (layout.images / "ubuntu-gnome" / "current").symlink_to("wjtest-import")
    g = guests.load("ubuntu-gnome", layout)
    assert prepare.key_for(make_project(tmp_path, PREP), g) is None
    assert prepare.key_for(make_project(tmp_path / "o", PREP.replace("demo", "other")), g) is None
    other = tmp_path / "o2"
    (other / "wjtest/prepare").mkdir(parents=True)
    (other / "wjtest/prepare/linux.sh").write_text("")
    (other / "wjtest.toml").write_text('[project]\nname = "other"\n' + PREP)
    assert prepare.key_for(project.find(other), g).startswith("other-")   # not its packages: a layer


def test_packages_by_catalog_entry_then_family(tmp_path):
    machines.add("alma-10")
    sec = make_project(tmp_path, PREP).section("prepare", "linux")
    layout = config.Layout(tmp_path / "home")
    assert prepare.packages_for(sec, guests.load("alma-10-gnome", layout)) == ["cmake3"]
    assert prepare.packages_for(sec, guests.load("fedora-gnome", layout)) == ["cmake"]
    assert prepare.packages_for({"packages": {"apt": ["x"]}}, guests.load("fedora-gnome", layout)) is None


@need_qemu_img
def test_instances_start_on_the_requested_layer(tmp_path):
    layout = config.Layout(tmp_path / "home")
    img = layered_image(layout, "ubuntu-gnome", "v1")
    lay = fake_project_layer(layout, "ubuntu-gnome", "demo-abc", "v1")
    vm = qemu.VM(guests.load("ubuntu-gnome/l-1", layout), layout)
    vm.ensure_instance("demo-abc")
    assert layers.chain(vm.g.disk)[1:] == [lay.disk.resolve(), (img / "setup/disk.qcow2").resolve(),
                                           (img / "base.qcow2").resolve()]
    assert vm.g.instance_meta()["layer"] == "demo-abc" and vm.g.instance_meta()["image"] == "v1"
    plain = qemu.VM(guests.load("ubuntu-gnome/l-2", layout), layout)
    plain.ensure_instance()
    assert plain.g.instance_meta()["layer"] == "setup"
    with pytest.raises(ui.Fatal, match="no layer"):
        qemu.VM(guests.load("ubuntu-gnome/l-3", layout), layout).ensure_instance("demo-nope")


@need_qemu_img
def test_gc_keeps_what_is_used(tmp_path):
    layout = config.Layout(tmp_path / "home")
    m = "ubuntu-gnome"
    layered_image(layout, m, "v1")
    fake_project_layer(layout, m, "demo-old", "v1")          # on v1, unused: goes
    fake_project_layer(layout, m, "keep-old", "v1")          # on v1, an instance uses it: stays, keeps v1
    layered_image(layout, m, "v2")
    fake_project_layer(layout, m, "demo-new", "v2", "2026-11-18T12:00:00")   # newest on the current image: the cache
    fake_project_layer(layout, m, "demo-mid", "v2", "2026-11-18T11:00:00")   # superseded, unused: goes
    layered_image(layout, m, "v0", current=False)            # unused old version: goes
    (layout.images / m / "current").unlink()
    (layout.images / m / "current").symlink_to("v2")
    qemu.VM(guests.load(f"{m}/l-1", layout), layout).ensure_instance("keep-old")
    (layout.layers / m / "x.failed").mkdir()
    gone = {p.name for p, _ in layers.gc(layout, m, dry_run=True)}
    assert gone == {"demo-old", "demo-mid", "v0", "x.failed"}
    layers.gc(layout, m)
    assert not (layout.layers / m / "demo-old").exists() and (layout.images / m / "v1").exists()
    assert {x.key for x in layers.project_layers(layout, m)} == {"keep-old", "demo-new"}


# ---- wjtestd ------------------------------------------------------------------------------------

def test_layer_build_lock_is_a_lease(daemon):  # noqa: F811
    async def go():
        c, h = await client_for(daemon)
        try:
            ws = await c.ws_connect("/api/v1/layers/ubuntu-gnome/demo-abc/hold?label=demo+prepare", headers=h)
            assert (await ws.receive_json())["held"]
            leases = await (await c.get("/api/v1/leases", headers=h)).json()
            assert [x["target"] for x in leases] == ["build:ubuntu-gnome/demo-abc"]
            second = await c.ws_connect("/api/v1/layers/ubuntu-gnome/demo-abc/hold", headers=h)
            assert "busy" in (await second.receive_json())["waiting"]
            await ws.close()
            assert (await second.receive_json())["held"]
            await second.close()
            await asyncio.sleep(0.05)
            assert await (await c.get("/api/v1/leases", headers=h)).json() == []
            r = await c.post("/api/v1/jobs", json={"argv": ["vm", "up", "ubuntu-gnome", "--layer", "../x"]},
                             headers=h)
            assert r.status == 409
            r = await c.post("/api/v1/machines", json={"from": "alma-10", "build": False}, headers=h)
            assert (await r.json())["name"] == "alma-10-gnome"
            r = await c.post("/api/v1/machines", json={"from": "alma-10", "name": "r9c", "cpus": "6", "memory": "8",
                                                        "hardware": "compatible", "build": False}, headers=h)
            assert r.status == 200, await r.text()
            conf = machines.settings("r9c", tomllib.loads(machines.user_dir().joinpath("r9c.toml").read_text()))
            assert (conf["GUEST_CPUS"], conf["GUEST_MEMORY"], conf["GUEST_HARDWARE"]) == ("6", "8G", "compatible")
            # Its hardware changed later (the machine card's Hardware…): the file keeps the rest.
            r = await c.patch("/api/v1/machines/r9c", json={"hardware": "modern"}, headers=h)
            assert r.status == 200, await r.text()
            text = machines.user_dir().joinpath("r9c.toml").read_text()
            assert text.count("hardware =") == 1 and 'cpus = "6"' in text and text.startswith("# Written by")
            assert machines.load_settings("r9c")["GUEST_HARDWARE"] == "modern"
            assert (await c.patch("/api/v1/machines/r9c", json={"hardware": "turbo"}, headers=h)).status == 409
            # Parts on their own: kept when they differ from the preset, dropped when they match it.
            r = await c.patch("/api/v1/machines/r9c", json={"hardware": "compatible", "video": "virtio", "nic": "e1000",
                                                             "qemu_args": "-device virtio-keyboard-pci"}, headers=h)
            hw = await r.json()
            assert r.status == 200 and hw["custom"] and (hw["preset"], hw["video"], hw["nic"]) == ("compatible", "virtio", "e1000")
            text = machines.user_dir().joinpath("r9c.toml").read_text()
            assert 'video = "virtio"' in text and "nic =" not in text and 'qemu_args = "-device virtio-keyboard-pci"' in text
            r = await c.patch("/api/v1/machines/r9c", json={"video": "std", "qemu_args": ""}, headers=h)
            hw = await r.json()
            assert not hw["custom"] and "video" not in machines.user_dir().joinpath("r9c.toml").read_text()
            # Network access: blocked is written as network = "off"; allowed again removes it.
            hw = await (await c.patch("/api/v1/machines/r9c", json={"network": False}, headers=h)).json()
            assert hw["network"] is False and hw["network_supported"] and not hw["custom"]
            assert 'network = "off"' in machines.user_dir().joinpath("r9c.toml").read_text()
            assert machines.load_settings("r9c")["GUEST_NETWORK"] == "off"
            hw = await (await c.patch("/api/v1/machines/r9c", json={"network": True}, headers=h)).json()
            assert hw["network"] and "network" not in machines.user_dir().joinpath("r9c.toml").read_text()
            for bad in ({"disk_bus": "floppy"}, {"firmware": "coreboot"}, {"qemu_args": "-a 'unclosed"}, {"network": "no"}):
                assert (await c.patch("/api/v1/machines/r9c", json=bad, headers=h)).status == 409, bad
            assert (await c.patch("/api/v1/machines/nope", json={"hardware": "modern"}, headers=h)).status == 404
            assert (await c.delete("/api/v1/machines/r9c", headers=h)).status == 200
            r = await c.post("/api/v1/machines", json={"from": "alma-10", "name": "r9d", "hardware": "turbo", "build": False}, headers=h)
            assert r.status == 409
            # Custom hardware from the Add page: the preset and the parts that differ from it.
            r = await c.post("/api/v1/machines", json={"from": "alma-10", "name": "r9e", "hardware": "compatible",
                                                        "video": "virtio", "build": False}, headers=h)
            assert r.status == 200, await r.text()
            assert machines.load_settings("r9e")["GUEST_VIDEO"] == "virtio"
            assert (await c.delete("/api/v1/machines/r9e", headers=h)).status == 200
            r = await c.post("/api/v1/machines", json={"from": "alma-10", "name": "r9f", "nic": "tulip", "build": False}, headers=h)
            assert r.status == 409
            names = [x["name"] for x in await (await c.get("/api/v1/machines", headers=h)).json()]
            assert "alma-10-gnome" in names
            assert (await c.delete("/api/v1/machines/alma-10-gnome", headers=h)).status == 200
            # A machine without disks can be removed (none is built in any more).
            assert (await c.delete("/api/v1/machines/fedora-gnome", headers=h)).status == 200
            assert "fedora-gnome" not in machines.names()
        finally:
            await c.close()
    asyncio.run(go())


def test_console_steps_reach_the_output_once(tmp_path, capsys):
    serial = tmp_path / "console.log"
    serial.write_text("[  5.9] cloud-init[1]: + set -x\r\nWJTEST-PROVISION: adding repositories\r\n")
    shown = qemu.console_steps(serial, 0, 0)
    with serial.open("a") as f:
        f.write("[ 9.1] noise WJTEST-PROVISION: installing the desktop (x)\nWJTEST-PROVISION: OK\n")
    shown = qemu.console_steps(serial, 0, shown)
    assert qemu.console_steps(serial, 0, shown) == shown == 2
    err = capsys.readouterr()
    out = err.out + err.err
    assert out.count("adding repositories") == 1 and "installing the desktop (x)" in out and " OK" not in out


@need_qemu_img
def test_save_layer_moves_a_stopped_instance_into_layers(tmp_path):
    """A remote build: the node turns the leased instance into the layer."""
    layout = config.Layout(tmp_path / "home")
    layout.init()
    img = layout.images / "ubuntu-gnome" / "20261119"
    setup = img / "setup"
    setup.mkdir(parents=True)
    qi = util.need_qemu_img()
    subprocess.run([qi, "create", "-q", "-f", "qcow2", str(img / "base.qcow2"), "64M"], check=True)
    subprocess.run([qi, "create", "-q", "-f", "qcow2", "-b", "../base.qcow2", "-F", "qcow2",
                    str(setup / "disk.qcow2")], check=True)
    (img / "OVMF_VARS.base.fd").write_bytes(b"v")
    (setup / "OVMF_VARS.fd").write_bytes(b"v")
    (setup / "layer.json").write_text(json.dumps({"kind": "setup", "hash": "s1"}))
    (img.parent / "current").symlink_to("20261119")
    g = guests.load("ubuntu-gnome/l-abc123", layout)
    vm = qemu.VM(g, layout)
    vm.ensure_instance()
    assert g.instance_meta()["layer"] == "setup"
    vm.save_layer("demo-0123456789ab", {"project": "demo", "hash": "0123456789ab", "packages": ["gcc"]})
    lay = layers.project_layer(layout, "ubuntu-gnome", "demo-0123456789ab")
    assert lay and not g.instance.exists()
    m = lay.meta
    assert (m["project"], m["image"], m["parent"]["key"], m["saved_from"]) == \
        ("demo", "20261119", "setup", "ubuntu-gnome/l-abc123")
    assert m["parent"]["ident"] == layers.setup_of(img).ident
    # Its backing file resolves from its new place.
    assert layers.chain(lay.disk)[1:] == [(setup / "disk.qcow2").resolve(), (img / "base.qcow2").resolve()]
    with pytest.raises(ui.Fatal, match="already"):
        g2 = guests.load("ubuntu-gnome/l-def456", layout)
        qemu.VM(g2, layout).ensure_instance()
        qemu.VM(g2, layout).save_layer("demo-0123456789ab", {})
    # One made on that layer (a stack's next level) is saved on it, with what it was asked for below.
    g3 = guests.load("ubuntu-gnome/l-789abc", layout)
    qemu.VM(g3, layout).ensure_instance("demo-0123456789ab")
    qemu.VM(g3, layout).save_layer("top-0123456789ab", {"project": "top", "below": [{"toolsets": ["git"]}]})
    top = layers.project_layer(layout, "ubuntu-gnome", "top-0123456789ab")
    assert (top.meta["parent"]["kind"], top.meta["parent"]["key"], top.meta["image"]) == ("project", "demo-0123456789ab", "20261119")
    assert top.meta["below"] == [{"toolsets": ["git"]}] and layers.chain(top.disk)[1] == lay.disk.resolve()
    # Not one on a layer saved by hand: it couldn't be made again.
    g4 = guests.load("ubuntu-gnome/l-aaaaaa", layout)
    qemu.VM(g4, layout).ensure_instance("demo-0123456789ab")
    qemu.VM(g4, layout).save_layer("hand", {"kind": "saved"})
    g5 = guests.load("ubuntu-gnome/l-bbbbbb", layout)
    qemu.VM(g5, layout).ensure_instance("hand")
    with pytest.raises(ui.Fatal, match="isn't a project layer"):
        qemu.VM(g5, layout).save_layer("more-0123456789ab", {"project": "more"})


@need_qemu_img
def test_a_node_describes_its_machine_for_the_same_key(tmp_path, monkeypatch):
    """A CLI computes a project layer's key for a machine on a node from what the node says
    (GET /machines/<name>), and gets the key the node's own CLI would."""
    from wjtest.daemon import server
    from wjtest.sharing.remotevm import RemoteGuest
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    layout = config.Layout(tmp_path / "home")
    layered_image(layout, "ubuntu-gnome", "v1")
    d = server.Daemon(layout, capacity_mb=20000, ui_port=0)
    detail = json.loads(json.dumps(d.machine_detail("ubuntu-gnome")))
    g = RemoteGuest("ubuntu-gnome", {**guests.DEFAULTS, **detail["settings"]}, config.Layout(tmp_path / "dev"))
    g.node, g.detail, g.info = "lab1", detail, {}
    p = make_project(tmp_path, PREP)
    assert prepare.key_for(p, g) == prepare.key_for(p, guests.load("ubuntu-gnome", layout))
    assert g.ref == "lab1/ubuntu-gnome" and g.slug == "lab1@ubuntu-gnome"


# ---- the disk tree (the UI's machines page) ------------------------------------------------------

@need_qemu_img
def test_disk_tree_follows_the_backing_files(tmp_path):
    from wjtest.catalog import disktree
    layout = config.Layout(tmp_path / "home")
    m = "ubuntu-gnome"
    old = layered_image(layout, m, "v1")
    json.dump({"guest": m, "source": "wjtest vm create", "sources": [
        {"file": "noble.img", "url": "https://example/noble.img", "kind": "cloud image", "bytes": 123}]},
        open(old / "image.json", "w"))
    fake_project_layer(layout, m, "demo-old", "v1")
    qemu.VM(guests.load(f"{m}/l-1", layout), layout).ensure_instance("demo-old")
    new = layered_image(layout, m, "v2")
    (new / "image.json").write_text(json.dumps({"guest": m, "source": "an old image store (/x)"}))
    qemu.VM(guests.load(f"{m}/l-2", layout), layout).ensure_instance()
    (layout.instances / m / "default").mkdir(parents=True)             # no disk yet
    qcow(tmp_path / "gone.qcow2")
    qcow(layout.instances / m / "l-9" / "disk.qcow2", tmp_path / "gone.qcow2")   # its backing file is gone
    (tmp_path / "gone.qcow2").unlink()

    nodes = disktree.tree(guests.load(m, layout), layout)
    by = {(n["kind"], n.get("version") or n.get("key") or n.get("instance")): n for n in nodes}
    parent = lambda k: next((n for n in nodes if n["id"] == by[k]["parent"]), None)  # noqa: E731
    assert [n["version"] for n in nodes if n["kind"] == "base"] == ["v2", "v1"]       # current first
    assert by["base", "v2"]["current"] and not by["base", "v1"]["current"]
    assert parent(("base", "v1"))["kind"] == "source"
    assert parent(("setup", "v1")) is by["base", "v1"]
    assert parent(("project", "demo-old")) is by["setup", "v1"]
    assert parent(("instance", "l-1")) is by["project", "demo-old"]
    assert parent(("instance", "l-2")) is by["setup", "v2"]
    assert by["instance", "default"]["empty"] and parent(("instance", "default")) is by["setup", "v2"]
    assert by["instance", "l-9"]["parent"] is None and by["instance", "l-9"]["broken"].endswith("gone.qcow2")
    # Parents come before their children.
    seen = set()
    for n in nodes:
        assert n["parent"] is None or n["parent"] in seen
        seen.add(n["id"])
    # What each version was built from: recorded files (gone from downloads), or the import.
    src = parent(("base", "v1"))
    assert src["files"] == [{"file": "noble.img", "url": "https://example/noble.img", "kind": "cloud image",
                             "format": "img", "present": False, "bytes": 123}]     # gone: by its extension
    assert parent(("base", "v2"))["imported"] == "an old image store (/x)"
    assert by["base", "v2"]["bytes"] > 0


def test_backing_reads_the_qcow2_header(tmp_path):
    from wjtest.catalog import disktree
    f = tmp_path / "x.qcow2"
    f.write_bytes(b"not a qcow2")
    assert disktree.backing(f) is None
    assert disktree.backing(tmp_path / "missing") is None


def test_downloads_list_and_delete(daemon):  # noqa: F811
    from test_daemon import client_for
    layout = daemon.layout
    img = layout.images / "debian-xfce" / "v1"
    img.mkdir(parents=True)
    (img / "base.qcow2").write_bytes(b"")
    (img / "image.json").write_text(json.dumps({"source": "wjtest vm create", "sources": [
        {"file": "debian-13-generic-amd64.qcow2", "url": "u", "kind": "cloud image"}]}))
    (layout.images / "debian-xfce" / "current").symlink_to("v1")
    layout.downloads.mkdir(parents=True, exist_ok=True)
    (layout.downloads / "debian-13-generic-amd64.qcow2").write_bytes(b"x" * 5000)
    (layout.downloads / "other.img.part").write_bytes(b"x")

    async def go():
        c, h = await client_for(daemon)
        dl = await (await c.get("/api/v1/downloads", headers=h)).json()
        f = {x["name"]: x for x in dl["files"]}
        assert f["debian-13-generic-amd64.qcow2"]["built"] == [{"machine": "debian-xfce", "version": "v1",
                                                                "current": True}]
        assert "debian-xfce" in f["debian-13-generic-amd64.qcow2"]["wanted"]
        assert f["other.img.part"]["partial"]
        r = await c.delete("/api/v1/downloads/..%2Fstate", headers=h)
        assert r.status == 404
        r = await c.delete("/api/v1/downloads/debian-13-generic-amd64.qcow2", headers=h)
        assert r.status == 200, await r.text()
        assert not (layout.downloads / "debian-13-generic-amd64.qcow2").exists()
        assert (img / "base.qcow2").exists()
        await c.close()
    asyncio.run(go())


@need_qemu_img
def test_setup_again_builds_a_new_version_on_the_same_base(tmp_path, monkeypatch):
    import os
    import types

    from wjtest.catalog import disktree
    from wjtest.daemon import server
    layout = config.Layout(tmp_path / "home")
    m = "ubuntu-gnome"
    old = layered_image(layout, m, "20261118")
    meta = {"guest": m, "layout": "layered", "base_hash": "an older base recipe"}
    (old / "image.json").write_text(json.dumps(meta))
    qemu.VM(guests.load(f"{m}/default", layout), layout).ensure_instance()
    inst_disk = layout.instances / m / "default" / "disk.qcow2"
    built = []

    def fake_setup(self, image):   # what layers.build leaves behind
        built.append(image.name)
        qcow(image / "setup" / "disk.qcow2", image / "base.qcow2")
        (image / "setup" / "OVMF_VARS.fd").write_bytes(b"vars")
        (image / "setup" / "layer.json").write_text(json.dumps({"kind": "setup", "hash": self.setup_hash()}))
    monkeypatch.setattr(qemu.VM, "setup_layer", fake_setup)

    g = guests.load(m, layout)
    d = types.SimpleNamespace(layout=layout)
    flags = server.Daemon.outdated(d, g, g.image())
    assert flags == {"setup_outdated": True, "base_outdated": True}   # other recipes
    (old / "image.json").write_text(json.dumps(meta))
    qemu.VM(g, layout).setup_again()
    new = guests.load(m, layout).image()
    assert new.name != "20261118" and built == [new.name]
    # The same base disk (no copy), its own setup layer; the old version as it was.
    assert os.stat(new / "base.qcow2").st_ino == os.stat(old / "base.qcow2").st_ino
    assert json.loads((new / "image.json").read_text())["base_from"] == "20261118"
    assert (old / "setup" / "layer.json").is_file()
    assert disktree.backing(inst_disk) == old / "setup" / "disk.qcow2"   # the VM stays on its version
    assert server.Daemon.outdated(d, g, new)["setup_outdated"] is False
    # The disk tree counts the shared base once.
    # The disk tree: the base once (one disk), each version's setup on it.
    tree = disktree.tree(guests.load(m, layout), layout)
    bases = [n for n in tree if n["kind"] == "base"]
    assert [(b["version"], b["versions"], b["current"]) for b in bases] == [("20261118", [new.name, "20261118"], True)]
    setups = {n["version"]: n for n in tree if n["kind"] == "setup"}
    assert setups[new.name]["parent"] == bases[0]["id"] == setups["20261118"]["parent"]
    assert setups[new.name]["current"] and not setups["20261118"]["current"]
    assert [n["version"] for n in tree if n["kind"] == "source"] == ["20261118"]

    # A setup that fails leaves the current version alone; the next try finishes that version.
    monkeypatch.setattr(qemu.VM, "setup_layer", lambda self, image: ui.die("boom"))
    with pytest.raises(ui.Fatal, match="boom"):
        qemu.VM(guests.load(m, layout), layout).setup_again()
    assert guests.load(m, layout).image() == new
    pending = sorted(p for p in (layout.images / m).iterdir() if p.is_dir() and not p.is_symlink())[-1]
    assert pending not in (old, new) and not (pending / "setup").exists()
    monkeypatch.setattr(qemu.VM, "setup_layer", fake_setup)
    qemu.VM(guests.load(m, layout), layout).setup_again()
    assert guests.load(m, layout).image() == pending and built[-1] == pending.name
    assert json.loads((pending / "image.json").read_text())["base_from"] == "20261118"   # the first's base


def test_windows_has_its_setup_layer_built_again_like_linux(tmp_path):
    # Windows' setup is a layer of its own now: `vm setup` builds it again on
    # the base there is, and says so when there's none yet.
    layout = config.Layout(tmp_path / "home")
    with pytest.raises(ui.Fatal, match="no image with a finished base"):
        qemu.VM(guests.load("windows11", layout), layout).setup_again()


@need_qemu_img
def test_chain_names_what_a_vm_stands_on(tmp_path):
    import os

    from wjtest.catalog import disktree
    layout = config.Layout(tmp_path / "home")
    m = "ubuntu-gnome"
    old = layered_image(layout, m, "20261118", current=False)
    new = layered_image(layout, m, "20261123")
    (new / "base.qcow2").unlink()
    os.link(old / "base.qcow2", new / "base.qcow2")          # vm setup: the same base
    (new / "image.json").write_text(json.dumps({"guest": m, "layout": "layered", "base_from": "20261118"}))
    qcow(new / "setup" / "disk.qcow2", new / "base.qcow2")
    fake_project_layer(layout, m, "demo-abc", "20261123")
    g = guests.load(m, layout)
    qemu.VM(guests.load(f"{m}/l-1", layout), layout).ensure_instance("demo-abc")
    qemu.VM(guests.load(f"{m}/l-2", layout), layout).ensure_instance()
    names = lambda i: [(c["kind"], c["name"]) for c in disktree.chain_names(g, layout, layout.instances / m / i / "disk.qcow2")]  # noqa: E731
    assert names("l-1") == [("project", "demo-abc"), ("setup", "20261123"), ("base", "20261118")]
    assert names("l-2") == [("setup", "20261123"), ("base", "20261118")]


def test_versions_sort_in_the_order_they_were_made(tmp_path):
    d = tmp_path / "images"
    for name in ["20261123.10", "20261123", "20261123.2", "20261122", "wjtest-import", "20261123.9"]:
        (d / name).mkdir(parents=True)
    (d / "current").symlink_to("20261123.10")
    assert [v.name for v in layers.versions(d)] == ["wjtest-import", "20261122", "20261123", "20261123.2",
                                                    "20261123.9", "20261123.10"]
    assert layers.versions(tmp_path / "none") == []


def test_a_download_in_detail(daemon):  # noqa: F811
    import hashlib

    from test_daemon import client_for

    from wjtest.catalog import disktree
    layout = daemon.layout
    layout.downloads.mkdir(parents=True, exist_ok=True)
    f = layout.downloads / "debian-13-generic-amd64.qcow2"
    f.write_bytes(b"x" * 5000)
    rec = disktree.record_source(f, "https://cloud.debian.org/x.qcow2", "cloud image")   # what vm create keeps
    assert rec["sha256"] == hashlib.sha256(b"x" * 5000).hexdigest() and rec["size"] == 5000 and rec["downloaded"]
    img = layout.images / "debian-xfce" / "v1"
    img.mkdir(parents=True)
    (img / "base.qcow2").write_bytes(b"")
    (img / "image.json").write_text(json.dumps({"source": "wjtest vm create", "sources": [rec]}))
    (layout.images / "debian-xfce" / "current").symlink_to("v1")

    async def go():
        c, h = await client_for(daemon)
        x = await (await c.get(f"/api/v1/downloads/{f.name}", headers=h)).json()
        assert x["present"] and x["url"] == "https://cloud.debian.org/x.qcow2" and x["kind"] == "cloud image"
        assert x["size"] == 5000 and x["path"] == str(f) and x["built"][0]["version"] == "v1"
        assert x["sha256"] is None and x["recorded_sha256"] == rec["sha256"] and x["matches"] is None
        x = await (await c.post(f"/api/v1/downloads/{f.name}/sha256", headers=h)).json()
        assert x["sha256"] == rec["sha256"] and x["matches"] is True
        assert (await (await c.get(f"/api/v1/downloads/{f.name}", headers=h)).json())["sha256"] == rec["sha256"]  # kept
        f.write_bytes(b"y" * 5000)          # another file under the same name: read again, it differs
        x = await (await c.get(f"/api/v1/downloads/{f.name}", headers=h)).json()
        assert x["sha256"] is None
        x = await (await c.post(f"/api/v1/downloads/{f.name}/sha256", headers=h)).json()
        assert x["matches"] is False
        # Deleted: still described from what was recorded.
        assert (await c.delete(f"/api/v1/downloads/{f.name}", headers=h)).status == 200
        x = await (await c.get(f"/api/v1/downloads/{f.name}", headers=h)).json()
        assert not x["present"] and x["recorded_sha256"] == rec["sha256"] and x["recorded"][0]["size"] == 5000
        assert (await c.get("/api/v1/downloads/nothing.iso", headers=h)).status == 404
        assert (await c.get("/api/v1/downloads/..%2Fstate", headers=h)).status == 404
        await c.close()
    asyncio.run(go())


@need_qemu_img
def test_deleting_an_older_version_with_what_stands_on_it(daemon):  # noqa: F811
    """Plain: refused while a VM stands on it. ?with=1: its stopped VMs and project layers go
    first, then it; a running VM refuses (nothing is deleted), the current version stays."""
    old = layered_image(daemon.layout, "ubuntu-gnome", "20261118", current=False)
    layered_image(daemon.layout, "ubuntu-gnome", "20261124")
    vm = daemon.layout.instances / "ubuntu-gnome" / "default"
    qcow(vm / "disk.qcow2", old / "setup" / "disk.qcow2")
    fake_project_layer(daemon.layout, "ubuntu-gnome", "myapp-0123456789ab", "20261118")
    lay = layers.project_dir(daemon.layout, "ubuntu-gnome", "myapp-0123456789ab")

    async def go():
        c, h = await client_for(daemon)
        r = await c.delete("/api/v1/images/ubuntu-gnome/versions/20261118", headers=h)
        assert r.status == 409 and "in use" in await r.text()
        orig = qemu.VM.running
        qemu.VM.running = lambda self: True
        try:
            r = await c.delete("/api/v1/images/ubuntu-gnome/versions/20261118?with=1", headers=h)
            assert r.status == 409 and "running" in await r.text()
            assert vm.exists() and lay.exists() and old.exists()
        finally:
            qemu.VM.running = orig
        r = await c.delete("/api/v1/images/ubuntu-gnome/versions/20261118?with=1", headers=h)
        assert r.status == 200, await r.text()
        assert not vm.exists() and not lay.exists() and not old.exists()
        assert (daemon.layout.images / "ubuntu-gnome" / "20261124").exists()
        await c.close()
    asyncio.run(go())


@need_qemu_img
def test_making_an_older_finished_version_current(daemon):  # noqa: F811
    """An older finished version becomes current at once; an unfinished one, an unknown one or
    one while the machine builds refuses; the CLI's default is the one before."""
    from wjtest.cli import dispatch as cli
    layered_image(daemon.layout, "ubuntu-gnome", "20261118", current=False)
    layered_image(daemon.layout, "ubuntu-gnome", "20261124")
    half = daemon.layout.images / "ubuntu-gnome" / "20261125"
    qcow(half / "base.qcow2")                                  # no image.json: stopped half-way
    g = guests.load("ubuntu-gnome", daemon.layout)
    assert [v.name for v in g.usable_versions()] == ["20261118", "20261124"]

    async def go():
        c, h = await client_for(daemon)
        r = await c.post("/api/v1/images/ubuntu-gnome/make-current", json={"version": "20261125"}, headers=h)
        assert r.status == 404 and "no finished version" in await r.text()
        r = await c.post("/api/v1/images/ubuntu-gnome/make-current", json={"version": "../x"}, headers=h)
        assert r.status == 404
        r = await c.post("/api/v1/images/ubuntu-gnome/make-current", json={"version": "20261118"}, headers=h)
        assert r.status == 200 and await r.json() == {"current": "20261118", "was": "20261124"}
        assert g.image().name == "20261118"
        t = (await (await c.get("/api/v1/targets", headers=h)).json())["vms"]
        assert next(v for v in t if v["guest"] == "ubuntu-gnome")["usable_versions"] == ["20261118", "20261124"]
        await c.close()
    asyncio.run(go())
    g.make_current("20261124")
    import os
    os.environ["WJTEST_HOME"] = str(daemon.layout.root)        # the CLI's own layout: the same files
    try:
        assert cli.main(["--local", "vm", "make-current", "ubuntu-gnome"]) == 0 and g.image().name == "20261118"
    finally:
        del os.environ["WJTEST_HOME"]


@need_qemu_img
def test_deleting_a_layer_with_the_vms_on_it(daemon):  # noqa: F811
    """A project layer with a VM on it: plain Delete refuses, ?with=1 discards the VM first; a
    saved layer on it refuses even then."""
    layered_image(daemon.layout, "ubuntu-gnome", "20261124")
    lay = fake_project_layer(daemon.layout, "ubuntu-gnome", "myapp-0123456789ab", "20261124")
    vm = daemon.layout.instances / "ubuntu-gnome" / "l-abc"
    qcow(vm / "disk.qcow2", lay.disk)

    async def go():
        c, h = await client_for(daemon)
        r = await c.delete("/api/v1/layers/ubuntu-gnome/myapp-0123456789ab", headers=h)
        assert r.status == 409 and "in use" in await r.text()
        saved = layers.project_dir(daemon.layout, "ubuntu-gnome", "keep")   # saved layers live beside them
        qcow(saved / "disk.qcow2", lay.disk)
        (saved / "layer.json").write_text(json.dumps({"kind": "saved", "key": "keep", "image": "20261124"}))
        r = await c.delete("/api/v1/layers/ubuntu-gnome/myapp-0123456789ab?with=1", headers=h)
        assert r.status == 409 and "saved layers" in await r.text() and vm.exists() and lay.dir.exists()
        import shutil
        shutil.rmtree(saved)
        r = await c.delete("/api/v1/layers/ubuntu-gnome/myapp-0123456789ab?with=1", headers=h)
        assert r.status == 200, await r.text()
        assert not vm.exists() and not lay.dir.exists()
        await c.close()
    asyncio.run(go())


def test_an_update_downloads_a_newer_source_but_never_breaks_the_one_there_is(tmp_path, monkeypatch):
    """Update: a newer file on the server replaces the download, checked first against the
    distribution's checksum list (a bad one keeps the old); any build: a cached file the list no
    longer names is fetched again; a pinned checksum never refreshes."""
    import hashlib

    layout = config.Layout(tmp_path / "home")
    g = guests.load("ubuntu-gnome", layout)
    vm = qemu.VM(g, layout)
    vm.refresh_source = True
    url = "https://e.com/noble.img"
    monkeypatch.setattr(vm, "image_url", lambda: url)
    layout.downloads.mkdir(parents=True)
    img = layout.downloads / "noble.img"
    img.write_bytes(b"old")
    monkeypatch.setattr(util, "remote_newer", lambda u, f: "published 2026-11-23")
    served = {"data": b"new"}

    def curl(u, out, *a):
        out.write_bytes(served["data"])
        return True
    monkeypatch.setattr(util, "curl", curl)
    sums = {"text": ""}
    monkeypatch.setattr(qemu, "fetch_text", lambda u: sums["text"])
    conf = dict(g.conf)

    def with_conf(**kw):
        g.conf = {**conf, "GUEST_IMAGE_FILE": "", "GUEST_SOURCE_KIND": "", **kw}
    # The distribution's list names the new file: it replaces the old.
    with_conf(GUEST_IMAGE_SHA256_URL="https://e.com/SHA256SUMS")
    sums["text"] = f"{hashlib.sha256(b'new').hexdigest()} *noble.img\n"
    assert vm.source_file()[0] == img and img.read_bytes() == b"new"
    # A download that doesn't match the list: thrown away, the old one stays and is used.
    img.write_bytes(b"old")
    served["data"] = b"corrupt"
    sums["text"] = f"{hashlib.sha256(b'old').hexdigest()} *noble.img\n"
    assert vm.source_file()[0] == img and img.read_bytes() == b"old"
    assert not (layout.downloads / "noble.img.part").exists()
    # A first build (not an update), its cached file no longer the one the list names: fetched
    # again even so; one the list still names: used as it is, the server not even asked.
    vm.refresh_source = False
    monkeypatch.setattr(util, "remote_newer", lambda u, f: pytest.fail("a build that isn't an update asked the server"))
    served["data"] = b"newest"
    sums["text"] = f"{hashlib.sha256(b'newest').hexdigest()} *noble.img\n"
    assert vm.source_file()[0] == img and img.read_bytes() == b"newest"
    assert vm.source_file()[0] == img and img.read_bytes() == b"newest"
    vm.refresh_source = True
    img.write_bytes(b"old")
    # Pinned: never fetched again.
    with_conf(GUEST_IMAGE_SHA256=hashlib.sha256(b"old").hexdigest())
    served["data"] = b"newer still"
    assert vm.source_file()[0] == img and img.read_bytes() == b"old"


def test_waiting_for_ssh_is_never_silent(tmp_path, monkeypatch, capsys):
    """The boot's wait for SSH: its progress line counts the seconds (for the UI), and every 15 s
    the terminal says it's still booting, with the console log to look at."""
    from wjtest import progress
    layout = config.Layout(tmp_path / "home")
    vm = qemu.VM(guests.load("ubuntu-gnome", layout), layout)
    clock = {"t": 1000.0}
    monkeypatch.setattr(qemu.time, "time", lambda: clock["t"])
    monkeypatch.setattr(qemu.time, "sleep", lambda s: clock.__setitem__("t", clock["t"] + s))
    tries = {"n": 0}

    def ssh_ok(cmd):
        tries["n"] += 1
        return tries["n"] > 14                      # answers after about 40 s
    monkeypatch.setattr(vm, "ssh_ok", ssh_ok)
    monkeypatch.setattr(vm, "running", lambda: True)
    sent = []
    monkeypatch.setattr(progress, "report", lambda p=None, status="", **kw: sent.append(status))
    assert vm.wait_ssh(300, "project layer: booting")
    cap = capsys.readouterr()
    out = cap.out + cap.err
    assert out.count("still booting: no SSH yet") == 2 and "console:" in out
    assert "project layer: booting: waiting for SSH (39 s)" in sent and sent[-1] == "project layer: booting: up after 42 s"
    # It never answers: false after the limit, still saying so on the way.
    tries["n"], clock["t"] = -10 ** 6, 1000.0
    capsys.readouterr()
    assert not vm.wait_ssh(60)
    cap = capsys.readouterr()
    assert (cap.out + cap.err).count("still booting") == 3                # at 15, 30 and 45 s


def test_one_download_is_hashed_at_a_time(daemon):  # noqa: F811
    from wjtest.daemon.server import Refused
    daemon.layout.downloads.mkdir(parents=True, exist_ok=True)
    f = daemon.layout.downloads / "big.iso"
    f.write_bytes(b"z" * 100)
    with daemon._hashing:                       # another being read
        with pytest.raises(Refused, match="another download"):
            daemon.download_sha256("big.iso")
    assert daemon.download_sha256("big.iso")["sha256"]
    with daemon._hashing:                       # the same file again: from what was kept, no read
        assert daemon.download_sha256("big.iso")["sha256"]
