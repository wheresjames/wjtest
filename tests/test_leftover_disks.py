"""Left over: disk folders of no machine defined here (the Machines pages' "Left over" group)."""

import json

import pytest

from wjtest import config
from wjtest.catalog import machines


def _layout(tmp_path):
    lay = config.Layout(tmp_path / "home")
    lay.init()
    return lay


def test_disks_of_no_machine_are_left_over(tmp_path):
    lay = _layout(tmp_path)
    defined = machines.names()[0]
    for root in (lay.images, lay.layers):
        (root / defined / "x").mkdir(parents=True)
    v = lay.images / "gone-mac" / "20260101"
    v.mkdir(parents=True)
    (v / "image.json").write_text(json.dumps({"catalog": "macos-15"}))
    (lay.instances / "gone-linux" / "default").mkdir(parents=True)
    left = {x["name"]: x for x in machines.leftover_disks(lay)}
    assert set(left) == {"gone-mac", "gone-linux"}
    assert left["gone-mac"]["engine"] == "applevirt" and left["gone-mac"]["catalog"] == "macos-15"
    assert left["gone-linux"]["engine"] == "qemu"
    assert [d["kind"] for d in left["gone-linux"]["dirs"]] == ["instances"]
    assert not left["gone-linux"]["running"]


def test_remove_leftover(tmp_path):
    lay = _layout(tmp_path)
    for root in (lay.images, lay.instances):
        (root / "gone" / "v").mkdir(parents=True)
    removed = machines.remove_leftover(lay, "gone")
    assert len(removed) == 2 and not (lay.images / "gone").exists() and not (lay.instances / "gone").exists()
    assert machines.leftover_disks(lay) == []


def test_remove_leftover_refuses_a_defined_machine_and_bad_names(tmp_path):
    lay = _layout(tmp_path)
    defined = machines.names()[0]
    (lay.images / defined).mkdir(parents=True)
    with pytest.raises(ValueError):
        machines.remove_leftover(lay, defined)
    assert (lay.images / defined).exists()
    with pytest.raises(ValueError):
        machines.remove_leftover(lay, "..")
    with pytest.raises(ValueError):
        machines.remove_leftover(lay, "nothing-here")
