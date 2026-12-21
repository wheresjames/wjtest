"""Combined environments: merged (a+b, one layer) and stacked (a@b, and
an environment's base: a layer each, each on the one below). Resolved, checked as one, keyed,
built level by level on VMs and on Docker images; nothing is booted."""

import json

import pytest

from test_vmenvs import M, layout, made  # noqa: F401 (fixture)

from wjtest.catalog import aliases
from wjtest.containers import envs
from wjtest.catalog import guests, layers, prepare
from wjtest import config, toolsets, ui
from wjtest.catalog import vmenvs

MSVC = {"toolsets": ["msvc2022", "cmake"], "packages": []}
TABLE = {
    "msvc-cmake": MSVC,
    "inst": {"toolsets": ["nsis"], "packages": []},
    "msvc-inst": {"toolsets": ["nsis"], "base": "msvc-cmake"},
    "m26": {"toolsets": ["msvc2026"]},
    "a": {"toolsets": ["cmake"], "packages": ["jq"]},
    "b": {"toolsets": ["git"], "packages": {"apt": ["curl"], "dnf": []}},
    "c": {"toolsets": ["git"], "base": "a"},
    "loop1": {"toolsets": ["git"], "base": "loop2"},
    "loop2": {"toolsets": ["cmake"], "base": "loop1"},
}


def lv(text, table=TABLE):
    return [(x["name"], x["request"]["toolsets"]) for x in envs.levels_of(text, table)]


# ---- names, merged and stacked ---------------------------------------------------------------

def test_a_name_splits_one_way():
    assert envs.parse_levels("a") == [["a"]]
    assert envs.parse_levels("a+b@c@d") == [["d"], ["c"], ["a", "b"]]        # bottom first; + binds tighter
    for bad in ("a@@b", "+a", "A", "a+b c", "a/b"):
        with pytest.raises(ValueError):
            envs.parse_levels(bad)
    assert envs.split("a+b@c@vm:win") == ("a+b@c", "vm:win")                   # the last @ starts the place


def test_a_toolsets_version_beside_an_environment_replaces_its_own():
    """a+cmake=3.31.*: the environment with that CMake (one it has takes the version, one it
    hasn't is added); in a stack, the level that has it takes it."""
    assert envs.parse_levels("a+cmake=3.31.*@c") == [["c"], ["a", "cmake=3.31.*"]]
    assert lv("a+cmake=3.31.*") == [("a+cmake=3.31.*", ["cmake=3.31.*"])]
    assert lv("a+ninja=1.12.*") == [("a+ninja=1.12.*", ["cmake", "ninja=1.12.*"])]
    assert lv("b+cmake=3.31.*@a") == [("a", ["cmake=3.31.*"]), ("b+cmake=3.31.*@a", ["git"])]
    assert lv("c+cmake=3.31.*") == [("a", ["cmake=3.31.*"]), ("c+cmake=3.31.*", ["git"])]       # its base's
    assert lv("cmake=3.31.*") == [("cmake=3.31.*", ["cmake=3.31.*"])]                          # a tool, alone
    with pytest.raises(ValueError, match="no toolset nope"):
        lv("a+nope=1")
    with pytest.raises(ValueError, match="any version"):
        lv("a+cmake=*")


def test_tools_by_their_short_names():
    """pixi@a: a tool where no environment has the name; tool:<name> the tool whichever there is."""
    assert lv("pixi@a") == [("a", ["cmake"]), ("pixi@a", ["pixi"])]
    assert lv("uv+pixi@a") == [("a", ["cmake"]), ("uv+pixi@a", ["uv", "pixi"])]
    assert lv("a+pixi") == [("a+pixi", ["cmake", "pixi"])]
    assert lv("a@pixi") == [("pixi", ["pixi"]), ("a@pixi", ["cmake"])]
    assert lv("pixi") == [("pixi", ["pixi"])]
    # An environment of the name comes first.
    both = {**TABLE, "rust": {"toolsets": ["git", "rust"], "packages": []}}
    assert lv("rust@a", both)[1][1] == ["git", "rust"]
    assert lv("tool:rust@a", both)[1][1] == ["rust"]
    assert lv("a+tool:rust=1.80", both) == [("a+tool:rust=1.80", ["cmake", "rust=1.80"])]
    # One the stack has already is left out, whichever version it has there.
    assert lv("a+cmake=3.31.*+cmake") == [("a+cmake=3.31.*+cmake", ["cmake=3.31.*"])]
    assert lv("pixi+cmake@a")[1][1] == ["pixi"]
    assert envs.levels_of("tool:rust@a", both)[1]["names"] == []                       # no environment's
    assert envs.label("tool:rust+pixi@a") == "rust and pixi on a"
    for bad in ("tool:nope@a", "tool:a"):
        with pytest.raises(ValueError, match="no toolset"):
            lv(bad)
    for bad in ("tool:", "tool:tool:pixi", "a+tool:"):
        with pytest.raises(ValueError):
            envs.parse_levels(bad)


def test_merging_is_order_free_and_one_layer():
    assert lv("msvc-cmake+inst") == [("msvc-cmake+inst", ["cmake", "msvc2022", "nsis"])]
    assert [x["request"] for x in envs.levels_of("inst+msvc-cmake", TABLE)] == \
           [x["request"] for x in envs.levels_of("msvc-cmake+inst", TABLE)]
    # The same as a defined environment with those tools: one request.
    same = {"one": {"toolsets": ["nsis", "cmake", "msvc2022"]}}
    assert envs.levels_of("one", same)[0]["request"] == envs.levels_of("msvc-cmake+inst", TABLE)[0]["request"]


def test_packages_and_vcpkg_merge():
    assert envs.merge_packages(["jq"], ["jq", "curl"]) == ["jq", "curl"]
    m = envs.merge_packages(["jq"], {"apt": ["curl"], "dnf": []})
    assert m == {"apt": ["jq", "curl"], "dnf": ["jq"], "*": ["jq"]}
    # A system's own list takes only what's given for it.
    assert envs.merge_packages(["jq"], {"msys2": ["mingw-w64-ucrt-x86_64-zlib"]})["msys2"] == ["mingw-w64-ucrt-x86_64-zlib"]
    base = "a" * 40
    assert envs.merge_vcpkg([{"baseline": base, "packages": ["zlib"]}, {"baseline": base, "packages": ["gtest", "zlib"]}]) == \
        {"baseline": base, "packages": ["zlib", "gtest"]}
    with pytest.raises(ValueError, match="can't be merged"):
        envs.merge_vcpkg([{"baseline": base, "packages": ["zlib"]}, {"baseline": "b" * 40, "packages": ["zlib"]}])


def test_stacking_keeps_order_and_leaves_out_what_is_below():
    assert lv("inst@msvc-cmake") == [("msvc-cmake", ["cmake", "msvc2022"]), ("inst@msvc-cmake", ["nsis"])]
    assert lv("msvc-cmake@inst") == [("inst", ["nsis"]), ("msvc-cmake@inst", ["cmake", "msvc2022"])]
    # A base is the same stack, by one name.
    assert lv("msvc-inst") == [("msvc-cmake", ["cmake", "msvc2022"]), ("msvc-inst", ["nsis"])]
    # Asked for again higher up: left out there; a level left with nothing goes.
    assert lv("a@msvc-cmake") == [("msvc-cmake", ["cmake", "msvc2022"]), ("a@msvc-cmake", [])]          # jq is still its own
    assert lv("msvc-cmake@msvc-cmake") == [("msvc-cmake@msvc-cmake", ["cmake", "msvc2022"])]
    # Merged with one that has a base: that base goes under the merge.
    assert lv("c+b") == [("a", ["cmake"]), ("c+b", ["git"])]


def test_what_cant_be_together_is_refused_for_the_whole_stack():
    for text, why in (("m26+msvc-cmake", "can't be in one environment"),
                      ("m26@msvc-cmake", "can't be in one environment"),          # across levels too
                      ("c+msvc-inst", "merge only on the same base"),
                      ("loop1", "in a circle"),
                      ("nope@a", "no environment nope")):
        with pytest.raises(ValueError, match=why):
            envs.levels_of(text, TABLE)
    two = {"x": {"toolsets": ["cmake"], "vcpkg": {"baseline": "a" * 40, "packages": ["zlib"]}},
           "y": {"toolsets": ["git"], "vcpkg": {"baseline": "a" * 40, "packages": ["gtest"]}}}
    assert envs.levels_of("x+y", two)[0]["request"]["vcpkg"]["packages"] == ["zlib", "gtest"]
    with pytest.raises(ValueError, match="two levels"):
        envs.levels_of("x@y", two)


def test_a_level_is_planned_with_what_is_below_as_there():
    # vcpkg needs git; Qt on Windows needs MSVC: found below, not installed again.
    p = toolsets.plan(["qt6"], "windows", "", "amd64", have=["msvc2022", "cmake"])
    assert "msvc2022" not in p.ids and "qt6" in p.ids
    with pytest.raises(ValueError, match="needs"):
        toolsets.plan(["qt6"], "windows", "", "amd64")
    assert toolsets.plan(["vcpkg"], "windows", "", "amd64", have=["git"]).ids == ["vcpkg"]
    with pytest.raises(ValueError, match="can't be in one environment"):
        toolsets.plan(["msvc2026"], "windows", "", "amd64", have=["msvc2022"])
    sp = envs.spec({"toolsets": ["git"], "packages": []}, "apt", "debian-13", "amd64", have=["cmake"])
    assert sp["have"] == ["cmake"] and sp["toolsets"] == ["git"]


# ---- this computer's environments: base ------------------------------------------------------

def test_an_environment_built_on_another(layout):  # noqa: F811
    envs.set_user_env("a", {"toolsets": ["cmake"], "packages": []})
    envs.set_user_env("top", {"toolsets": ["git"], "packages": [], "base": "a"})
    assert envs.user_envs()["top"]["base"] == "a"
    envs.set_user_env("top", {"toolsets": ["git", "ninja"], "packages": []})        # not given: kept
    assert envs.user_envs()["top"]["base"] == "a"
    assert [x["name"] for x in envs.levels_of("top")] == ["a", "top"]
    for base, why in (("top", "itself"), ("nope", "no environment nope")):
        with pytest.raises(ValueError, match=why):
            envs.set_user_env("top", {"toolsets": ["git"], "packages": [], "base": base})
    with pytest.raises(ui.Fatal, match="top is built on a"):
        envs.remove_user_env("a")
    # A rename follows it, in what's built on it and in aliases of a combination.
    envs.place("a", f"vm:{M}")
    aliases.set_alias("both", f"env:top+a@vm:{M}")
    envs.rename_env("a", "base1")
    assert envs.user_envs()["top"]["base"] == "base1"
    assert aliases.layer_aliases()["both"] == f"env:top+base1@vm:{M}"
    assert next(r for r in envs.list_envs() if r["name"] == "top")["base"] == "base1"
    envs.set_user_env("top", {"toolsets": ["git"], "packages": [], "base": ""})      # "": none
    assert "base" not in envs.user_envs()["top"]


def test_an_alias_of_a_combination(layout):  # noqa: F811
    envs.set_user_env("a", {"toolsets": ["cmake"], "packages": []})
    envs.set_user_env("b", {"toolsets": ["git"], "packages": []})
    aliases.set_alias("ab", f"env:b@a@vm:{M}")
    n = vmenvs.parse("ab", layout)
    assert (n.env, n.machine, [x["name"] for x in n.levels]) == ("b@a", M, ["a", "b@a"])
    with pytest.raises(ui.Fatal, match="no environment zz"):
        aliases.set_alias("bad", f"env:zz+a@vm:{M}")


def test_a_tool_in_a_name_on_a_machine_and_in_an_alias(layout):  # noqa: F811
    envs.set_user_env("a", {"toolsets": ["cmake"], "packages": []})
    n = vmenvs.parse(f"tool:pixi+uv@a@vm:{M}", layout)
    assert (n.env, n.machine, n.request["toolsets"]) == ("tool:pixi+uv@a", M, ["uv", "pixi"])
    for alias, env in (("one", "pixi"), ("two", "tool:pixi@a"), ("three", "a+cmake=3.31.*")):
        aliases.set_alias(alias, f"env:{env}@vm:{M}")
        assert vmenvs.parse(alias, layout).env == env
    # A new environment doesn't take a tool's name; one that has it already is still changed.
    with pytest.raises(ui.Fatal, match="a tool's name"):
        envs.set_user_env("pixi", {"toolsets": ["pixi"], "packages": []})
    config.set_setting("envs.pixi", "toolsets", ["pixi"])
    envs.set_user_env("pixi", {"toolsets": ["pixi", "git"], "packages": []})
    assert vmenvs.parse(f"pixi@vm:{M}", layout).request["toolsets"] == ["git", "pixi"]


# ---- VMs: a layer per level, each on the one below -------------------------------------------

def test_a_vm_name_means_its_levels(layout):  # noqa: F811
    envs.set_user_env("a", {"toolsets": ["cmake"], "packages": []})
    envs.set_user_env("b", {"toolsets": ["git"], "packages": ["jq"]})
    n = vmenvs.parse(f"b@a@vm:{M}", layout)
    assert (n.env, n.machine) == ("b@a", M)
    assert [x["name"] for x in n.levels] == ["a", "b@a"] and n.below == [envs.levels_of("a")[0]["request"]]
    m = vmenvs.parse(f"a+b@{M}", layout)
    assert len(m.levels) == 1 and m.request["toolsets"] == ["cmake", "git"]
    with pytest.raises(ui.Fatal, match="no environment nope"):
        vmenvs.parse(f"nope+a@vm:{M}", layout)


def test_a_levels_key_is_known_before_the_one_below_is_built(layout):  # noqa: F811
    g = guests.load(M, layout)
    a, b = {"toolsets": ["cmake"], "packages": []}, {"toolsets": ["git"], "packages": []}
    ka = vmenvs.key_for(g, a)
    top = vmenvs.chain_key(g, [a, b])
    assert top and top != vmenvs.key_for(g, b)                                     # on a's layer, not on the setup
    made(layout, ka, tools=a)
    assert vmenvs.chain_key(g, [a, b]) == top                                      # the same once a's is built
    assert vmenvs.chain_key(g, [{"toolsets": ["ninja"], "packages": []}, b]) != top   # another level below: another key


def test_a_stack_builds_level_by_level(layout, monkeypatch):  # noqa: F811
    envs.set_user_env("a", {"toolsets": ["cmake"], "packages": []})
    envs.set_user_env("b", {"toolsets": ["git"], "packages": []})
    built = []

    def build(g, lo, parent, out, *, kind, key, hashed, work, extra_meta=None):
        built.append((parent.key, key))
        made(lo, key, parent={"kind": parent.kind, "key": parent.key}, **(extra_meta or {}))
    monkeypatch.setattr(layers, "build", build)
    monkeypatch.setattr(layers, "users", lambda *a: {})
    n = vmenvs.parse(f"b@a@vm:{M}", layout)
    top = vmenvs.ensure(n, layout)
    g = guests.load(M, layout)
    ka = vmenvs.key_for(g, envs.levels_of("a")[0]["request"])
    assert built == [("setup", ka), (ka, top)]
    low, high = layers.layer_at(layout, M, ka).meta, layers.layer_at(layout, M, top).meta
    assert low["envs"] == ["a"] and "below" not in low                             # a's own layer: the one a alone uses
    assert high["envs"] == ["b@a"] and high["below"] == [envs.levels_of("a")[0]["request"]]
    assert vmenvs.ensure(n, layout) == top and len(built) == 2                     # built: nothing again
    assert vmenvs.ensure(vmenvs.parse(f"a@vm:{M}", layout), layout) == ka and len(built) == 2
    # Its record says when it's out of date, level by level.
    assert vmenvs.tools_state(layout, g, layers.layer_at(layout, M, top)) == {}
    # Put somewhere, its row says it's built.
    envs.set_user_env("ba", {"toolsets": ["git"], "packages": [], "base": "a"})
    envs.place("ba", f"vm:{M}")
    row = next(r for r in vmenvs.env_rows(M, layout) if r["env"] == "ba")
    assert (row["state"], row["key"], row["base"]) == ("built", top, "a")


def test_a_level_on_another_computer_is_leased_on_the_one_below(layout, monkeypatch):  # noqa: F811
    asked = {}

    class Remote:
        node, name, windows, macos, os = "lab1", M, False, False, "linux"

        def base(self):
            return {"image": "20260101", "ident": "20260101:setup:s1", "kind": "setup", "flat": False}

        def __getitem__(self, k):
            return "apt"
    p = tools_project()
    g = Remote()
    k1 = prepare.key_for(p, g, "tools-00000000-0000000000aa")
    k2 = prepare.key_for(p, g, "tools-00000000-0000000000bb")
    assert k1 and k1 != k2 != prepare.key_for(p, g)

    def remote(project, g, lo, key, *, force=False, on=""):
        asked.update(key=key, on=on)
        return key
    monkeypatch.setattr(prepare, "ensure_remote", remote)
    assert prepare.ensure(p, g, layout, on="tools-00000000-0000000000aa") == k1 and asked["on"] == "tools-00000000-0000000000aa"


def tools_project():
    import tempfile
    from pathlib import Path

    from wjtest.project import Project
    return Project(Path(tempfile.mkdtemp()), {"project": {"name": "tools-x"}, "prepare": {"linux": {"packages": {"apt": ["jq"]}}}})


# ---- Docker: a wjtest-tools image per level --------------------------------------------------

def test_docker_builds_a_stack_level_by_level(monkeypatch):
    from wjtest.providers import container as cp
    envs.set_user_env("a", {"toolsets": ["cmake"], "packages": []})
    envs.set_user_env("b", {"toolsets": ["git"], "packages": []})
    calls = []

    def ensure(e, parent, target, req, **k):
        calls.append((parent, req["toolsets"], list(k.get("have") or ()), len(k.get("below") or []), k.get("env")))
        return {"key": f"k{len(calls)}"}
    monkeypatch.setattr(envs, "ensure", ensure)
    monkeypatch.setattr(envs, "check_protocol", lambda *a: None)
    monkeypatch.setattr(envs, "chain", lambda *a: [])
    monkeypatch.setattr(envs, "drop_older_images", lambda *a: None)
    monkeypatch.setattr(cp, "image_id", lambda e, ref: "sha256:x")
    monkeypatch.setattr(envs.util, "need_engine", lambda: "docker")
    t = cp.TARGETS[0] if isinstance(cp.TARGETS, list) else next(iter(cp.TARGETS))
    r = envs.resolve(f"b@a@{t}")
    assert [x["name"] for x in r.levels] == ["a", "b@a"]
    envs.build(r)
    assert calls == [(cp.image_name(t), ["cmake"], [], 0, "a"), (envs.tag("k1"), ["git"], ["cmake"], 1, "b@a")]
    assert r.image == envs.tag("k2")


def test_a_layers_record_names_a_combination_its_own(monkeypatch):
    envs.set_user_env("a", {"toolsets": ["cmake"], "packages": []})
    envs.set_user_env("b", {"toolsets": ["git"], "packages": []})
    have = envs.user_envs()
    low = {"request": envs.normalize_request({"toolsets": ["cmake"], "packages": []}), "envs": ["a"]}
    high = {"request": envs.normalize_request({"toolsets": ["git"], "packages": []}), "envs": ["b@a"], "below": [low["request"]]}
    assert envs.current_for(low, have) == ["a"] and envs.current_for(high, have) == ["b@a"]
    envs.set_user_env("b", {"toolsets": ["git", "ninja"], "packages": []})
    assert envs.changed_since(high, envs.user_envs())[0]["added"] == ["ninja"]
    assert json.dumps(envs.current_for(low, envs.user_envs())) == '["a"]'


def test_a_stacks_top_layer_isnt_out_of_date_for_the_level_below(layout):  # noqa: F811
    """The daemon's check (vm_layer_changed) compares a level with the same level of its name now."""
    from test_daemon import fake_command

    from wjtest.daemon import server
    envs.set_user_env("a", {"toolsets": ["cmake"], "packages": []})
    envs.set_user_env("b", {"toolsets": ["git"], "packages": []})
    low = envs.levels_of("a")[0]["request"]
    made(layout, "tools-00000000-0000000000aa", tools=low, envs=["a"])
    top = made(layout, "tools-00000000-0000000000bb", tools=envs.levels_of("b@a")[-1]["request"], envs=["b@a"], below=[low])
    d = server.Daemon(layout, capacity_mb=1000, command=fake_command, ui_port=0)
    assert d.vm_layer_changed(layers.layer_at(layout, M, top.name)) == []
    envs.set_user_env("b", {"toolsets": ["git", "ninja"], "packages": []})
    assert d.vm_layer_changed(layers.layer_at(layout, M, top.name))[0]["added"] == ["ninja"]


# ---- Start: a combination checked on a place, and the ones built before ---------------------

def test_how_a_combination_reads():
    assert envs.label("installer-windows@msvc-cmake") == "installer-windows on msvc-cmake"
    assert envs.label("a+b@c") == "a and b on c" and envs.label("a") == "a"


def test_a_combination_checked_on_a_vm(layout):  # noqa: F811
    envs.set_user_env("a", {"toolsets": ["cmake"], "packages": []})
    envs.set_user_env("b", {"toolsets": ["git"], "packages": []})
    c = envs.check("b@a")
    assert (c["label"], [x["name"] for x in c["levels"]], c["state"], c["problem"]) == ("b on a", ["a", "b@a"], "", "")
    assert "no environment nope" in envs.check("nope@a")["problem"]
    g = guests.load(M, layout)
    reqs = [x["request"] for x in envs.levels_of("b@a")]
    c = envs.check("b@a", f"vm:{M}")
    assert c["state"] == "none" and [x["state"] for x in c["levels"]] == ["none", "none"]
    made(layout, vmenvs.chain_key(g, reqs[:1]), tools=reqs[0], envs=["a"])
    assert [x["state"] for x in envs.check("b@a", f"vm:{M}")["levels"]] == ["built", "none"]
    made(layout, vmenvs.chain_key(g, reqs), tools=reqs[1], envs=["b@a"], below=reqs[:1])
    assert envs.check("b@a", f"vm:{M}")["state"] == "built"
    # Built before: offered again where it was built.
    assert envs.combinations() == [{"name": "b@a", "target": f"vm:{M}", "label": "b on a", "state": "built", "problem": ""}]
    # What can't go there says why.
    envs.set_user_env("w", {"toolsets": ["msvc2022"], "packages": []})
    assert "can't go on debvm" in envs.check("w@a", f"vm:{M}")["problem"]


def test_start_asks_wjtestd(layout):  # noqa: F811
    import asyncio

    from test_daemon import client_for, fake_command

    from wjtest.daemon import server
    envs.set_user_env("a", {"toolsets": ["cmake"], "packages": []})
    envs.set_user_env("b", {"toolsets": ["git"], "packages": []})
    d = server.Daemon(layout, capacity_mb=1000, command=fake_command, ui_port=0)

    async def go():
        c, h = await client_for(d)
        try:
            r = await (await c.get(f"/api/v1/envs/check?name=b%2Ba&target=vm:{M}", headers=h)).json()
            assert r["label"] == "b and a" and r["state"] == "none" and len(r["levels"]) == 1
            assert await (await c.get("/api/v1/envs/combinations", headers=h)).json() == []
        finally:
            await c.close()
    asyncio.run(go())


# ---- a project: [envs] base, [prepare] toolsets on VMs -----------------------------------------

def _project(tmp_path, text):
    from wjtest import project
    (tmp_path / "wjtest.toml").write_text(text)
    return project.find(tmp_path)


def test_a_projects_environment_built_on_a_built_in_one(layout, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(envs, "_builtin", {"qt6": {"description": "Qt 6", "toolsets": ["c", "qt6", "cmake"], "packages": []}})
    p = _project(tmp_path, '[project]\nname = "demo"\n[envs.mine]\nbase = "qt6"\ntoolsets = ["ccache"]\n')
    lv = envs.levels_of("mine", project=p)
    assert [x["name"] for x in lv] == ["qt6", "mine"]
    assert lv[-1]["request"]["toolsets"] == ["ccache"] and lv[-1]["project"] == "demo"


def test_prepare_toolsets_on_a_vm_are_a_tools_layer_under_the_project_layer(layout, tmp_path, monkeypatch):  # noqa: F811
    built = []

    def build(g, lo, parent, out, *, kind, key, hashed, work, extra_meta=None):
        built.append((parent.key, key))
        made(lo, key, parent={"kind": parent.kind, "key": parent.key}, **(extra_meta or {}))
    monkeypatch.setattr(layers, "build", build)
    monkeypatch.setattr(layers, "users", lambda *a: {})
    g = guests.load(M, layout)
    req = {"toolsets": ["cmake", "git"], "packages": []}
    p = _project(tmp_path, '[project]\nname = "demo"\n[prepare.linux]\ntoolsets = ["cmake", "git"]\n'
                 '[prepare.linux.packages]\napt = ["jq"]\n')
    tools = vmenvs.key_for(g, req)
    want = prepare.key_for(p, g, layout=layout)
    assert want and want.startswith("demo-")
    key = prepare.ensure(p, g, layout)
    assert key == want and built == [("setup", tools), (tools, key)]         # the tools' layer, then the project's on it
    assert layers.layer_at(layout, M, tools).meta["tools"]["toolsets"] == ["cmake", "git"]
    assert prepare.ensure(p, g, layout) == key and len(built) == 2           # built: nothing again
    # With nothing but toolsets: their layer is the project's.
    q = _project(tmp_path, '[project]\nname = "demo"\n[prepare.linux]\ntoolsets = ["cmake", "git"]\n')
    assert prepare.key_for(q, g, layout=layout) == tools and prepare.ensure(q, g, layout) == tools and len(built) == 2


def test_prepare_toolsets_on_an_environment_leave_out_what_it_has(layout, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(layers, "build", lambda g, lo, parent, out, *, kind, key, hashed, work, extra_meta=None:
                        made(lo, key, parent={"kind": parent.kind, "key": parent.key}, **(extra_meta or {})))
    monkeypatch.setattr(layers, "users", lambda *a: {})
    envs.set_user_env("a", {"toolsets": ["cmake"], "packages": []})
    p = _project(tmp_path, '[project]\nname = "demo"\n[prepare.linux]\ntoolsets = ["cmake", "git"]\n'
                 '[prepare.linux.packages]\napt = ["jq"]\n')
    key = vmenvs.ensure(vmenvs.parse(f"a@vm:{M}", layout), layout, project=p)
    lay = layers.layer_at(layout, M, key)
    tools = layers.layer_at(layout, M, lay.meta["parent"]["key"])
    env = layers.layer_at(layout, M, tools.meta["parent"]["key"])
    assert env.meta["tools"]["toolsets"] == ["cmake"]
    assert tools.meta["below"] == [env.meta["tools"]]                         # planned with cmake there already


def test_a_project_on_a_layer_on_another_shows_once():
    """The Docker page's tree: a project image on a tools layer that's on another is under that
    one, and not on its setup as well: shown once."""
    from wjtest.daemon.server import place_tools
    qt = {"full": "sha256:aaaaaaaaaaaa1", "parent": "555555555555", "tweaks": []}
    libs = {"full": "sha256:bbbbbbbbbbbb2", "parent": "aaaaaaaaaaaa", "tweaks": []}
    projs = [{"tag": "sampleapp-1", "built_on": libs["full"]}, {"tag": "other-2", "built_on": "sha256:555555555555"}]
    tree = {"bases": [{"setups": [{"id": "555555555555", "projects": ["sampleapp-1", "other-2"]}]}], "unplaced": []}
    top = place_tools([qt, libs], projs, tree)
    assert top == [qt] and qt["children"] == [libs] and libs["projects"] == ["sampleapp-1"]
    st = tree["bases"][0]["setups"][0]
    assert st["projects"] == ["other-2"] and st["tools"] == [qt] and tree["tools_unplaced"] == []
