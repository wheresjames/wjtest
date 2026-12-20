"""An environment as a file (the Environments page's Files tab): its keys as TOML, read back and
saved as they are, where it's put kept apart."""

from __future__ import annotations

import pytest

from wjtest import config
from wjtest.containers import envs


def test_a_built_in_environment_reads_back_from_its_file():
    for name in envs.builtin_envs():
        got = envs.from_toml(envs.env_toml(name))
        assert got["toolsets"] == envs.builtin_envs()[name]["toolsets"], name


def test_an_environment_saved_from_its_file_keeps_where_it_is_put(tmp_path):
    envs.set_user_env("mine", {"toolsets": ["git"], "packages": [], "on": ["debian-13"]})
    text = 'description = "Git and CMake"\ntoolsets = ["git", "cmake=3.31.*"]\npackages = { apt = ["zip"] }\n'
    envs.set_user_env("mine", envs.from_toml(text))
    env = envs.user_envs()["mine"]
    assert env["on"] == ["debian-13"] and env["description"] == "Git and CMake" and env["toolsets"] == ["git", "cmake=3.31.*"]
    assert envs.from_toml(envs.env_toml("mine")) == envs.from_toml(text)
    assert not any(line.startswith("on ") for line in envs.env_toml("mine").splitlines())
    assert "debian-13" in (config.config_dir() / "config.toml").read_text()


@pytest.mark.parametrize("text, says", [
    ("toolsets = ", "not TOML"),
    ('on = ["x"]\n', "where it's put"),
    ('tools = ["git"]\n', "unknown key tools"),
    ('toolsets = "git"\n', "a list of toolset ids"),
    ("packages = { apt = 1 }\n", "packages:"),
])
def test_a_file_that_isnt_an_environment_says_why(text, says):
    with pytest.raises(ValueError, match=says):
        envs.from_toml(text)


def test_an_environment_built_by_a_run_is_listed_where_it_was_built(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from wjtest.catalog import layers as vmlayers
    lay = config.Layout(tmp_path / "home")
    (lay.images / "win11").mkdir(parents=True)
    envs.set_user_env("git-python", {"toolsets": ["git", "python"], "packages": []})
    now = envs.levels_of("git-python")[-1]["request"]
    old = SimpleNamespace(meta={"envs": ["git-python"], "tools": {"toolsets": ["git"], "packages": []}}, last_used=1)
    new = SimpleNamespace(meta={"envs": ["git-python"], "tools": now}, last_used=2)
    monkeypatch.setattr(vmlayers, "project_layers", lambda _l, m: [old, new])
    rows = {"debian-13": [{"current": True, "envs": ["git-python"], "outdated": True}, {"current": False, "envs": ["node"]}]}
    got = envs.built_unplaced(rows, lay)
    assert [(p["target"], p["state"]) for p in got["git-python"]] == [("debian-13", "old"), ("vm:win11", "built")]
    assert "node" not in got                                     # an image no longer current
