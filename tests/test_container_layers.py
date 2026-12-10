"""Container layers and their names: a tools layer's key, what a name resolves
to, aliases naming layers, a project's [envs], reports. Docker
isn't needed: what's asked of it is answered by a fake engine."""

import json

import pytest

from wjtest.catalog import aliases
from wjtest import config
from wjtest.containers import envs
from wjtest import project, toolsets, ui
from wjtest.providers import container as cp


# ---- a tools layer's key: same parent, same spec, same layer, whoever asks ---------------

def test_the_key_is_the_request_not_who_asks():
    a = envs.spec({"toolsets": ["git", "cmake"], "packages": ["jq", "curl"]}, "apt")
    b = envs.spec({"toolsets": ["cmake", "git", "git"], "packages": ["curl", "jq", "jq"]}, "apt")
    assert a == b                                                   # order and repeats don't matter
    assert envs.key("sha256:p1", a) == envs.key("sha256:p1", b)
    assert envs.key("sha256:p1", a) != envs.key("sha256:p2", a)   # another parent, another layer
    assert len(envs.key("sha256:p1", a)) == envs.KEY_LEN


def test_a_spec_says_what_it_installs():
    sp = envs.spec({"toolsets": ["spack"]}, "apt", "debian-13", "amd64")
    assert sp["toolsets"] == ["c", "fortran", "python", "git", "spack"]       # with what it requires
    assert sp["installers"]["spack"]["version"] == toolsets.catalog()["spack"]["version"]
    assert envs.spec({"packages": {"apt": ["libfoo-dev"], "dnf": ["foo-devel"]}}, "dnf")["other"] == ["foo-devel"]
    with pytest.raises(ValueError, match="not package names"):
        envs.spec({"packages": ["ok", "bad;rm"]}, "apt")
    with pytest.raises(ValueError, match="unknown toolsets"):
        envs.spec({"toolsets": ["nope"]}, "apt")


def test_its_dockerfile_and_labels_are_content_only():
    sp = envs.spec({"toolsets": ["uv", "git"], "packages": ["jq"]}, "apt", "", "amd64")
    df = envs.dockerfile("wjtest-parent:x", sp, toolsets.plan(sp["toolsets"], "apt", "", "amd64"))
    assert "FROM wjtest-parent:x" in df and "git ca-certificates" in df and " jq" in df
    assert "sh ./uv.sh" in df and "its check failed: uv --version" in df
    lab = envs._labels("k" * 16, "sha256:p", sp)
    assert lab["wjtest.layer"] == "tools" and json.loads(lab["wjtest.spec"]) == sp
    assert not any(k in lab for k in ("wjtest.project", "wjtest.target", "wjtest.user"))


# ---- names ------------------------------------------------------------------------

def test_a_bare_target_is_its_setup_image():
    r = envs.resolve("debian-13-xfce")
    assert (r.kind, r.target, r.image, r.via) == ("setup", "debian-13-xfce", "wjtest-debian-13-xfce", "target")


def test_env_at_target_from_this_computers_envs_and_a_projects(tmp_path):
    envs.set_user_env("qt-dev", {"toolsets": ["c", "qt6"], "packages": []})
    r = envs.resolve("qt-dev@debian-13-xfce")
    assert (r.kind, r.target, r.via) == ("tools", "debian-13-xfce", "env")
    assert r.request == {"toolsets": ["c", "qt6"], "packages": []} and "this computer's [envs]" in r.note
    (tmp_path / "wjtest.toml").write_text('[project]\nname = "p"\n[envs.qt-dev]\ntoolsets = ["cmake"]\n')
    p = project.need(tmp_path)
    assert envs.resolve("qt-dev@debian-13-xfce", p).request["toolsets"] == ["cmake"]   # the project's wins
    with pytest.raises(ui.Fatal, match="no environment nope"):
        envs.resolve("nope@debian-13-xfce", p)


def test_aliases_naming_layers_are_logged_and_docker_only():
    aliases.set_layer_alias("mybuild", "env:qt-dev@debian-13-xfce")
    aliases.set_layer_alias("mybuild", "image:" + "a" * 16)
    assert aliases.layer_aliases()["mybuild"] == "image:" + "a" * 16
    log = aliases.history("mybuild")
    assert [x["to"] for x in log] == ["env:qt-dev@debian-13-xfce", "image:" + "a" * 16] and log[1]["from"].startswith("env:")
    with pytest.raises(ui.Fatal, match="Docker layer"):
        aliases.resolve("mybuild", "vm")
    with pytest.raises(ui.Fatal, match="env:<env>@<target>"):
        aliases.set_layer_alias("bad", "layer:" + "a" * 16)          # never a tools layer itself
    with pytest.raises(ui.Fatal, match="already taken by a Docker target"):
        aliases.set_layer_alias("debian-13-xfce", "image:" + "b" * 16)
    aliases.remove("mybuild")
    assert "mybuild" not in aliases.layer_aliases() and aliases.history("mybuild")[-1]["to"] is None


def test_an_alias_stands_in_for_a_projects_env(tmp_path, monkeypatch):
    (tmp_path / "wjtest.toml").write_text('[project]\nname = "p"\n[envs.qt-dev]\ntoolsets = ["cmake"]\n')
    p = project.need(tmp_path)
    monkeypatch.setattr(envs.util, "need_engine", lambda: "docker")
    monkeypatch.setattr(cp, "image_id", lambda e, ref: "sha256:img")
    monkeypatch.setattr(envs, "target_of", lambda e, i: "debian-13-xfce")
    monkeypatch.setattr(envs, "ref_for", lambda e, i: "wjtest-tweak:x")
    aliases.set_layer_alias("qt-dev", "image:" + "c" * 16)               # one saved by hand
    r = envs.resolve("qt-dev@debian-13-xfce", p)
    assert (r.kind, r.image) == ("image", "wjtest-tweak:x") and "elsewhere it's built from wjtest.toml" in r.note


def test_a_name_thats_nothing_here_says_why():
    with pytest.raises(ui.Fatal, match="nor an alias of this computer's"):
        envs.resolve("mybuild")


# ---- refs and the record ---------------------------------------------------------------------

def test_refs_from_aliases_and_uses():
    k = "d" * 16
    with envs.layers_db(write=True) as d:
        d["layers"][k] = {"key": k, "target": "debian-13-xfce", "image": "sha256:" + "e" * 64}
    envs.touch(k, "project", "myapp")
    envs.touch(k, "run", "r-1")
    aliases.set_layer_alias("two", "image:" + "e" * 12)
    got = sorted((u["kind"], u["name"]) for u in envs.refs(k))
    assert got == [("alias", "two"), ("project", "myapp"), ("run", "r-1")]


def test_user_envs_written_as_toml():
    envs.set_user_env("pk", {"toolsets": ["git"], "packages": {"apt": ["a"], "dnf": ["b"]}})
    assert envs.user_envs()["pk"] == {"toolsets": ["git"], "packages": {"apt": ["a"], "dnf": ["b"]}}
    assert config.toml_value({"apt": ["a"], "x y": "z"}) == '{ apt = ["a"], "x y" = "z" }'


# ---- projects: [targets] containers, [prepare] toolsets ---------------------------------------

def test_a_projects_containers_and_prepare_toolsets(tmp_path):
    (tmp_path / "wjtest.toml").write_text('[project]\nname = "p"\n[targets]\ncontainers = ["a@debian-13-xfce", "xfce"]\n'
                                          'vms = ["debian-13", "container:old"]\n[prepare.container]\ntoolsets = ["ninja"]\n')
    p = project.need(tmp_path)
    assert cp.project_containers(p) == ["a@debian-13-xfce", "xfce", "old"]
    assert cp.prepare_section(p)["toolsets"] == ["ninja"]
    from wjtest.cli import machinecmds
    assert machinecmds.target_machines(p) == ["debian-13"]                 # containers aren't machines


# ---- what the session runs, and the setup's protocol ---------------------------------

def test_the_session_runs_wjtests_own_python():
    common = cp.RECIPES / "docker" / "common"
    assert "ln -sf" in (common / "install.sh").read_text() and "/wjtest/python" in (common / "install.sh").read_text()
    for f in ("session.sh", "appearance.sh"):
        text = (common / f).read_text()
        assert "wjtest_python()" in text and "env -u PYTHONPATH -u PYTHONHOME" in text
        assert not [ln for ln in text.splitlines() if ln.strip().startswith("python3 ")]
    assert cp.SETUP_PROTOCOL >= 1 and cp.MIN_SETUP_PROTOCOL <= cp.SETUP_PROTOCOL


def test_too_old_a_setup_is_refused(monkeypatch):
    monkeypatch.setattr(cp, "labels", lambda e, ref: {"wjtest.layer": "setup", "wjtest.setup_protocol": "0"})
    monkeypatch.setattr(cp, "MIN_SETUP_PROTOCOL", 1)
    with pytest.raises(ui.Fatal, match="too old for this wjtest"):
        envs.check_protocol("docker", "wjtest-x", "mybuild")


# ---- nothing slips through --------------------------------------------------------------

def test_tools_and_saved_layers_arent_left_over_targets(monkeypatch):
    rows = [{"Repository": r, "Tag": t, "ID": "i", "Size": "1MB", "CreatedSince": "now"}
            for r, t in (("wjtest-tools", "a" * 16), ("wjtest-tweak", "b" * 12), ("wjtest-image", "c" * 16), ("wjtest-gone", "latest"))]
    out = "\n".join(json.dumps(x) for x in rows)
    monkeypatch.setattr(cp.subprocess, "run", lambda *a, **k: type("R", (), {"stdout": out, "returncode": 0})())
    assert list(cp.leftover_images("docker", {})) == ["gone"]


# ---- reports ---------------------------------------------------------------------------

def test_reports_say_what_a_name_ran_on(tmp_path):
    from wjtest.reporting import model
    chain = [{"kind": "tools", "key": "1d74be250911f8ef", "toolsets": ["ninja"], "packages": [], "contents": "4659"},
             {"kind": "setup", "id": "a4768a8e1038"}, {"kind": "base", "id": "ecbe91300632"}]
    rec = {"target": {"kind": "container", "name": "build@x", "ref": "x",
                      "env": {"named": "build@x", "target": "x", "key": "1d74be250911f8ef", "note": ""}, "chain": chain}}
    assert model.layers_line(chain) == "tools 1d74be25, setup a4768a8e1038, base ecbe91300632"
    items = dict(model.environment_section(tmp_path, rec, None)["items"])
    assert items["Named"] == "build@x → layer 1d74be250911f8ef" and items["Tools 1d74be25"] == "ninja (contents 4659)"


def test_an_installers_download_through_a_mirror():
    config.set_setting("toolsets.mirrors", "https://github.com/", "https://mirror.lab/gh/")
    st = next(s for s in toolsets.plan(["uv"], "apt", "", "amd64").steps if s.id == "uv")
    assert st.env["URL"].startswith("https://mirror.lab/gh/astral-sh/uv/releases/download/")
    assert st.env["SHA256"] == toolsets.catalog()["uv"]["sha256"]["amd64"]     # still checked


def test_a_layers_aliases_set_exactly():
    v = "image:" + "f" * 16
    aliases.set_layer_alias("old", v)
    aliases.set_layer_alias("other", "image:" + "0" * 16)
    assert aliases.set_layer_for(v, ["New", "two "]) == ["new", "two"]
    assert "old" not in aliases.layer_aliases() and aliases.layer_aliases()["other"] == "image:" + "0" * 16
    with pytest.raises(ui.Fatal):
        aliases.set_layer_for("debian-13-xfce", ["x"])


def test_a_layer_says_when_its_environment_has_changed():
    """envs.changed_since: a layer built for an environment that asks for more (or less) now."""
    rec = {"request": {"toolsets": ["c", "cmake", "ninja", "git"], "packages": []}, "envs": ["cn", "gone", "same"]}
    have = {"cn": {"toolsets": ["c", "cmake", "ninja", "git", "boost"]},
            "same": {"toolsets": ["git", "ninja", "cmake", "c"]}}                  # another order: the same request
    assert envs.changed_since(rec, have) == [{"name": "cn", "added": ["boost"], "removed": [], "vcpkg": False, "replaced": False}]
    have["cn"] = {"toolsets": ["c", "cmake"], "packages": ["htop"]}
    assert envs.changed_since(rec, have) == [{"name": "cn", "added": ["htop"], "removed": ["ninja", "git"], "vcpkg": False, "replaced": False}]
    assert envs.changed_since({"request": rec["request"], "envs": []}, have) == []


def test_a_layer_its_environment_still_makes_isnt_left_over():
    """envs.current_for: the environments whose definition now is what a layer has (its Docker
    row isn't "left over", placed there or not)."""
    rec = {"request": {"toolsets": ["c", "git"], "packages": []}, "envs": ["a", "b", "gone"]}
    have = {"a": {"toolsets": ["git", "c"]}, "b": {"toolsets": ["c", "git", "boost"]}}
    assert envs.current_for(rec, have) == ["a"]
    assert envs.current_for({**rec, "envs": ["gone"]}, have) == []
