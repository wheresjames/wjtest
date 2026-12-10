"""Targets by what they need: the short form, tables, which machine fits, and
names left as they were."""

import json
import types

import pytest

from wjtest import config
from wjtest.containers import envs
from wjtest.catalog import machines
from wjtest import project
from wjtest.catalog import targets
from wjtest import ui
from wjtest.catalog import vmenvs


def machine(lo, name, defn, image="20260101", plain=False):
    (config.config_dir() / "machines" / f"{name}.toml").write_text(defn)
    if image:
        v = lo.images / name / image
        (v / "setup").mkdir(parents=True)
        (v / "base.qcow2").write_bytes(b"")
        (v / "image.json").write_text(json.dumps({"plain": True} if plain else {}))
        (v / "setup" / "layer.json").write_text(json.dumps({"hash": "s1"}))
        cur = v.parent / "current"
        if cur.is_symlink():
            cur.unlink()
        cur.symlink_to(image)


@pytest.fixture
def lo(monkeypatch):
    monkeypatch.setattr(targets.nodes, "all_nodes", lambda layout: [])
    return config.Layout()


def test_the_short_form():
    w = targets.parse("ubuntu-24.04+gnome+x11")
    assert (w.blueprint, w.desktop, w.session, w.arch) == ("ubuntu-24.04", "gnome", "x11", "")
    w = targets.parse("app@ubuntu-24.04+kde+arm64+memory=8G")
    assert (w.env, w.desktop, w.arch, w.memory, w.label) == ("app", "kde", "aarch64", "8G", "app@ubuntu-24.04+kde+arm64+memory=8G")
    assert targets.parse("blueprint=ubuntu-24.04+desktop=gnome").short == "ubuntu-24.04+gnome"
    assert targets.is_description("ubuntu-24.04+gnome") and targets.is_description("app@windows-11+amd64")
    assert not targets.is_description("windows-11") and not targets.is_description("app@windows-11")
    for bad, why in [("ubuntu-24.04+gnome+gnome", "twice"), ("ubuntu-24.04+nope", "no desktop nope"),
                     ("nope+gnome", "no blueprint nope"), ("windows-11+x11", "for Linux"),
                     ("ubuntu-24.04++gnome", "empty part"), ("ubuntu-24.04+colour=red", "no key colour"),
                     ("ubuntu-24.04+arch=mips", "amd64 or arm64")]:
        with pytest.raises(ui.Fatal, match=why):
            targets.parse(bad)


def test_tables_and_a_projects_list(tmp_path):
    p = project.Project(tmp_path, {"targets": {
        "vms": ["windows-11", "ubuntu-24.04+gnome", "app@windows-11", "container:x"],
        "containers": ["debian-13-xfce"], "reuse": "more",
        "vm": [{"blueprint": "ubuntu-24.04", "desktop": "kde", "name": "kde-big", "memory": "8G"}]}})
    got = targets.project_targets(p)
    assert got[0] == "windows-11" and got[1].short == "ubuntu-24.04+gnome" and got[2] == "app@windows-11"
    assert got[3].label == "kde-big" and got[3].memory == "8G" and len(got) == 4
    assert targets.by_name(p, "kde-big") == got[3] and targets.by_name(p, "ubuntu-24.04+gnome").desktop == "gnome"
    with pytest.raises(ui.Fatal, match="no key colour"):
        targets.from_table({"blueprint": "windows-11", "colour": "red"})
    with pytest.raises(ui.Fatal, match="blueprint"):
        targets.from_table({"desktop": "kde"})


def test_which_machine_fits(lo):
    machine(lo, "u-gnome", 'from = "ubuntu-24.04"\ndesktop = "gnome"\n', image="20260101")
    machine(lo, "u-gnome-new", 'from = "ubuntu-24.04"\ndesktop = "gnome"\n', image="20260301")
    machine(lo, "u-kde", 'from = "ubuntu-24.04"\ndesktop = "kde"\n')
    machine(lo, "u-plain", 'from = "ubuntu-24.04"\ndesktop = "gnome"\n', plain=True)
    machine(lo, "u-unbuilt", 'from = "ubuntu-24.04"\ndesktop = "gnome"\n', image=None)
    w = targets.parse("ubuntu-24.04+gnome")
    assert [f.ref for f in targets.fits(w, lo)] == ["u-gnome-new", "u-gnome"]          # the newest image first
    assert targets.why_not(w, "u-kde", lo) == "its desktop is kde"
    assert targets.why_not(w, "u-plain", lo) == "its wjtest tools were added by hand"
    assert targets.why_not(w, "u-unbuilt", lo) == "not built"
    assert targets.fits(targets.parse("ubuntu-24.04+gnome+memory=64G"), lo) == []
    assert [f.ref for f in targets.fits(targets.parse("ubuntu-24.04"), lo)][-1] in ("u-kde", "u-gnome")
    assert {"u-gnome-new", "u-plain", "u-unbuilt"} <= set(targets.same_as("u-gnome"))
    assert not {"u-gnome", "u-gnome-new"} & set(targets.same_as("u-kde"))


def test_names_as_the_commands_take_them(lo, tmp_path):
    machine(lo, "win", 'from = "windows-11"\n')
    machine(lo, "windows-11b", 'from = "windows-11"\n', image=None)
    p = targets.concrete
    assert p("win", lo).want is None and p("win", lo).spec == "win"                     # a machine: as it was
    assert p("debian-13-xfce", lo).want is None                                        # a Docker target too
    assert p("windows-11", lo).spec == "win"                                           # a bare blueprint
    assert p("app@windows-11", lo).spec == "app@vm:win"
    assert p("windows-11+amd64", lo).spec == "win"
    with pytest.raises(ui.Fatal, match="no machine here fits.*targets --build adds ubuntu-24.04 with gnome"):
        p("ubuntu-24.04+gnome", lo)
    proj = project.Project(tmp_path, {"targets": {"vm": [{"blueprint": "windows-11", "name": "w11", "env": "e"}]}})
    assert p("w11", lo, proj).spec == "e@vm:win"


def test_another_computers_machines(lo, monkeypatch):
    monkeypatch.setattr(targets.nodes, "all_nodes", lambda layout: [types.SimpleNamespace(name="mac1")])

    class View(vmenvs.NodeView):
        def of(self, node):
            return {"vms": [{"guest": "macos-26", "catalog": "macos-26", "image": "v1", "arch": "aarch64", "instances": []},
                            {"guest": "byhand", "catalog": "macos-26", "image": "v1", "install": "bootstrap"}]}
    monkeypatch.setattr(vmenvs, "NodeView", View)
    assert [f.ref for f in targets.fits(targets.parse("macos-26"), lo)] == ["mac1/macos-26"]
    assert targets.concrete("macos-26", lo).spec == "mac1/macos-26"
    machine(lo, "mac-here", 'from = "macos-26"\n')
    assert targets.concrete("macos-26", lo).spec == "mac-here"                         # this computer's first
    assert targets.concrete("mac1/macos-26+arm64", lo).spec == "mac1/macos-26"         # ... unless it names one


def test_a_layer_with_more(lo):
    machine(lo, "deb", 'from = "debian-13"\ndesktop = "console"\n')
    req = {"toolsets": ["cmake"], "packages": []}
    for key, tools in [("tools-00000000-000000000001", {"toolsets": ["cmake", "ninja", "uv"], "packages": []}),
                       ("tools-00000000-000000000002", {"toolsets": ["cmake", "uv"], "packages": []}),
                       ("tools-00000000-000000000003", {"toolsets": ["git"], "packages": []})]:
        d = lo.layers / "deb" / key
        d.mkdir(parents=True)
        (d / "disk.qcow2").write_bytes(b"")
        (d / "layer.json").write_text(json.dumps({"kind": "project", "key": key, "image": "20260101", "hash": key[-12:],
                                                  "tools": envs.normalize_request(tools),
                                                  "parent": {"kind": "setup", "key": "setup"}}))
    from wjtest.catalog import guests
    n = vmenvs.Named("e@vm:deb", "deb", env="e", request=req)
    assert vmenvs.bigger(n, guests.load("deb", lo), lo) == ("tools-00000000-000000000002", ["uv"])
    n.request = {"toolsets": ["cmake", "uv"], "packages": []}
    assert vmenvs.bigger(n, guests.load("deb", lo), lo) == ("tools-00000000-000000000001", ["ninja"])   # not itself


def test_machine_names_never_hold_a_plus():
    assert not machines.NAME_RE.match("a+b")
