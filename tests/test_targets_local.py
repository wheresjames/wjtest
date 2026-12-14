"""[targets] local = false: VMs only; the key isn't a target list."""

import pytest

from wjtest import project, ui
from wjtest.catalog import targets


def proj(tmp_path, body):
    (tmp_path / "wjtest.toml").write_text('[project]\nname = "p"\n' + body)
    return project.find(tmp_path)


def test_local_false_refuses_and_is_no_target(tmp_path):
    p = proj(tmp_path, '[targets]\nlocal = false\nvms = ["debian-13-xfce"]\n')
    assert not project.local_allowed(p)
    with pytest.raises(ui.Fatal, match=r"local = false \(VMs only\)"):
        project.refuse_local(p, "--on host")
    assert targets.project_targets(p) == ["debian-13-xfce"]


def test_without_it_everything_runs(tmp_path):
    p = proj(tmp_path, '[targets]\nvms = ["debian-13-xfce"]\n')
    assert project.local_allowed(p) and project.local_allowed(None)
    project.refuse_local(p, "--on host")
