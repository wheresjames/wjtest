"""A recipe beyond one command (run/spec.py): its keys per system, its
parameters, its steps and their shells, its cached steps' layer, its toolsets' environment."""

import base64
import json
import re

import pytest

from wjtest.containers import envs
from wjtest import ui
from wjtest.run import core
from wjtest.run import spec as S


def test_keys_per_system():
    doc = {"command": "make", "toolsets": ["go"], "env": {"A": "1", "B": "2"},
           "on_os": {"windows": {"command": "nmake", "toolsets_add": "msys2", "env": {"B": "w"}},
                     "dnf": {"command": "make -j"}, "fedora-*": {"env": {"F": "1"}}}}
    w = S.for_os(doc, "windows")
    assert (w["command"], w["toolsets"], w["env"]) == ("nmake", ["go", "msys2"], {"A": "1", "B": "w"})
    assert "on_os" not in w and doc["toolsets"] == ["go"]          # the recipe's own isn't changed
    lx = S.for_os(doc, "linux", "dnf", "fedora-kde")
    assert (lx["command"], lx["env"]["F"]) == ("make -j", "1")
    assert S.for_os(doc, "linux", "apt", "ubuntu")["command"] == "make"
    assert S.check_on_os({"windows": "x"}, "on_os")


def test_parameters_and_names():
    doc = {"params": {"version": "2.1", "tag": "v{version}"}, "ref": "{tag}", "command": "echo {version} ${HOME} { x }"}
    r = S.apply_params(doc)
    assert (r["ref"], r["params"]) == ("v2.1", {"version": "2.1", "tag": "v2.1"})
    assert S.apply_params(doc, {"version": "3"})["ref"] == "v3"
    # The rest on each target: its system's params over the top's, given ones over both.
    doc["on_os"] = {"windows": {"params": {"version": "2.1-win"}}}
    eff = S.for_os(S.apply_params(doc), "windows")
    vals = S.target_values(eff, S.builtins("windows", "x64", "w", "d"))
    assert S.expand(eff["command"], vals) == "echo 2.1-win ${HOME} { x }"
    assert S.target_values(eff, {}, {"version": "9"})["version"] == "9"
    with pytest.raises(ui.Fatal, match="no such parameter"):
        S.apply_params(doc, {"nope": "1"})
    b = S.builtins("windows", "AMD64", "win11", "demo")
    assert S.expand("out/{os}-{arch}-{goarch}/{name} {unknown}", b) == "out/windows-x86_64-amd64/demo {unknown}"


def test_setup_command_and_after_are_steps():
    st = S.steps_of({"setup": "apt-get install x", "command": "make", "after": "ls", "dir": "sub"}, "linux")
    assert [(s.name, s.cache, s.always, s.legacy, s.dir) for s in st] == [
        ("setup", True, False, True, ""), ("command", False, False, True, "sub"), ("after", False, True, True, "sub")]
    assert S.steps_of({"command": "x"}, "windows")[0].shell == "pwsh"


def test_steps_by_system_and_shell(monkeypatch):
    doc = {"steps": [{"name": "deps", "run": "pacman -S x", "shell": "msys2", "os": "windows", "cache": "layer"},
                     {"name": "build", "run": "make", "continue": True},
                     {"name": "mac", "run": "xcodebuild", "os": ["macos"]}]}
    w = S.steps_of(doc, "windows")
    assert [(s.name, s.shell, s.cache, s.root) for s in w] == [("deps", "msys2", True, True), ("build", "pwsh", False, False)]
    assert [s.name for s in S.steps_of(doc, "linux")] == ["build"] and S.steps_of(doc, "linux")[0].cont
    with pytest.raises(ui.Fatal, match="Windows'"):
        S.steps_of({"steps": [{"run": "x", "shell": "cmd"}]}, "linux")
    with pytest.raises(ui.Fatal, match="one of them"):
        S.steps_of({"steps": [{"name": "a"}]}, "linux")
    got = S.steps_of({"steps": [{"script": "build.sh"}]}, "linux", read=lambda p: f"# {p}\nmake\n")
    assert got[0].run.startswith("# build.sh")
    # optional: Start's Plan leaves it unticked; a run given it runs it, without a warning.
    said = []
    monkeypatch.setattr(ui, "warn", said.append)
    assert [s.name for s in S.steps_of({"steps": [{"name": "dmg", "run": "make dmg", "optional": True}]}, "macos")] == ["dmg"]
    assert not said


def test_powershell_stops_at_the_first_failure():
    out = S.ps_failfast("cmake -B b\nif ($x) {\n  make\n} else {\n  nmake\n}\n"
                        "$v = @'\nnot code\n'@\nGet-Item x |\n  Select y\nninja `\n  -C b\n")
    lines = out.splitlines()
    check = "if ($LASTEXITCODE) { exit $LASTEXITCODE }"
    # After each whole top-level statement, never inside a block, string or continued line.
    assert lines[:3] == ["$global:LASTEXITCODE = 0", "cmake -B b", check]
    assert lines[lines.index("} else {") - 1] == "  make" and lines[lines.index("}") + 1] == check
    assert lines[lines.index("'@") + 1] == check and lines[lines.index("  Select y") + 1] == check
    assert lines[-1] == check and lines[-2] == "  -C b" and out.count(check) == 5
    assert S.ps_failfast("param($a)\nx")[:9] == "param($a)"


def test_how_each_shell_runs():
    text, sh = S.command_for(S.Step("b", "make\nmake test", "bash", env={"A": "x y"}, dir="sub"), "linux")
    assert sh == "bash" and text == "export A='x y'\ncd sub || exit 1\nset -e\nmake\nmake test"
    text, _ = S.command_for(S.Step("dep s", "pacman -S x\n", "msys2"), "windows")
    b64 = re.search(r"FromBase64String\('([^']+)'\)", text)[1]
    assert base64.b64decode(b64).decode() == "pacman -S x\n" and "bash -e ./.wjtest-step-dep-s.sh" in text
    text, _ = S.command_for(S.Step("v", "cl x.c", "vsdev"), "windows")
    assert text.startswith("vsdev set") and "cl x.c" in text
    legacy, _ = S.command_for(S.Step("command", "a\nb", "pwsh", legacy=True), "windows")
    assert legacy == "a\nb"                                    # a recipe's command: as it always ran


def test_cached_steps_build_the_layer():
    st = S.steps_of({"steps": [{"name": "tools", "run": "apt-get install -y x", "cache": "layer", "files": ["src:deps.txt"]},
                               {"name": "build", "run": "make"}]}, "linux")
    setup, files = S.setup_files(st, "linux", lambda p: b"libfoo\n")
    assert files == {"deps.txt": b"libfoo\n", "steps/01-tools.sh": b"apt-get install -y x"}
    assert "sh -e steps/01-tools.sh" in setup and "make" not in setup
    assert S.setup_files(S.steps_of({"setup": "x"}, "linux"), "linux", None) == ("x", {})   # as before: its key too
    w, wf = S.setup_files(S.steps_of({"steps": [{"name": "m", "run": "pacman -S x", "shell": "msys2", "cache": "layer"}]},
                                     "windows"), "windows", None)
    assert "msys2.cmd" in w and "steps/01-m.sh" in wf


def test_toolsets_make_an_environment_without_a_name():
    assert S.tools_request({"packages": ["gcc"]}, "linux") is None
    assert S.tools_request({"toolsets": ["go"], "packages": ["gcc"]}, "linux") == {"toolsets": ["go"], "packages": []}
    assert S.tools_request({"packages": {"msys2": ["mingw-w64-ucrt-x86_64-SDL2"]}}, "windows") == \
        {"toolsets": ["msys2"], "packages": {"msys2": ["mingw-w64-ucrt-x86_64-SDL2"]}}
    assert S.tools_request({"toolsets": ["node"], "packages": {"brew": ["sdl2"]}}, "macos")["toolsets"] == ["node", "homebrew"]
    assert S.linux_packages({"packages": {"apt": ["a"], "msys2": ["b"]}}) == {"apt": ["a"]}
    req = {"toolsets": ["go"], "packages": []}
    name = S.env_name(req)
    assert name == S.env_name(dict(req)) and envs.ENV_NAME_RE.fullmatch(name)
    levels = envs.levels_of(name, None, S.WithEnvs(None, {name: req}))
    assert levels[-1]["request"]["toolsets"] == ["go"]


def test_recipe_keys_reach_the_run():
    o = core.parse(["--on", "host", "--toolsets", "go,node", "--recipe-json",
                    json.dumps({"steps": [{"name": "a", "run": "x"}], "on_os": {"macos": {"command": "y"}}})])
    assert o.toolsets == ["go", "node"] and o.steps[0]["name"] == "a" and o.has_build()
    a = core.to_argv(o.recorded())
    back = core.parse(a)
    assert (back.toolsets, back.steps, back.on_os) == (o.toolsets, o.steps, o.on_os)
    # A command on the command line is the build: the recipe's steps go.
    assert core.parse(["--on", "host", "--recipe-json", json.dumps({"steps": [{"run": "x"}]}), "--", "make"]).steps is None


# ---- recipes: packs, [runs.*], the format's version, wjtest.toml, templates ----------------------

from wjtest.run import recipes as R  # noqa: E402


def test_packs_and_their_runs(tmp_path, monkeypatch):
    monkeypatch.setenv("WJTEST_CONFIG", str(tmp_path / "cfg"))
    pk = tmp_path / "cfg" / "runs.d" / "app"
    (pk / "ci").mkdir(parents=True)
    (pk / "ci" / "win.ps1").write_text("cmake -B b\n")
    (pk / "recipe.toml").write_text('schema = 2\ngit = "https://e.com/app.git"\ntoolsets = ["go"]\ncommand = "make"\n'
                                    '[runs.release]\ncommand = "make release"\n')
    (tmp_path / "cfg" / "runs.d" / "future.toml").write_text("schema = 9\ncommand = 'x'\n")
    got = R.load_all()
    assert set(got) == {"app", "app.release"}                         # schema 9: skipped, said so
    assert got["app.release"]["toolsets"] == ["go"] and got["app.release"]["command"] == "make release"
    assert R.pack_root(got["app"]) == pk and R.pack_files(got["app"]) == ["ci/win.ps1"]
    o = core.from_recipe(R.find("app"))
    assert o.pack == str(pk) and o.toolsets == ["go"]


def test_saving_writes_a_pack_once_there_are_files(tmp_path, monkeypatch):
    monkeypatch.setenv("WJTEST_CONFIG", str(tmp_path / "cfg"))
    r = {"git": "https://e.com/a.git", "steps": [{"name": "deps", "run": "x", "cache": "layer"},
                                                 {"name": "build", "script": "build.sh", "env": {"A": "1"}}],
         "on_os": {"windows": {"toolsets_add": ["msys2"], "env": {"B": "2"}}}, "install": {"windows": "*.exe"}}
    f = R.save("a", r)
    assert f.name == "a.toml" and "schema = 2" in f.read_text().splitlines()[0]
    back = R.load_all()["a"]
    assert {k: v for k, v in back.items() if not k.startswith("_") and k != "schema"} == r     # [[steps]], nested tables
    f = R.save("a", r, {"build.sh": "make\n"})
    assert f == tmp_path / "cfg" / "runs.d" / "a" / "recipe.toml" and not (tmp_path / "cfg" / "runs.d" / "a.toml").exists()
    assert R.pack_files(R.load_all()["a"]) == ["build.sh"]
    with pytest.raises(ui.Fatal):
        R.save("a", r, {"../x": "no"})
    assert R.delete("a") and not R.load_all()


def test_a_projects_wjtest_toml_is_a_recipe(tmp_path, monkeypatch):
    monkeypatch.setenv("WJTEST_CONFIG", str(tmp_path / "cfg"))
    (tmp_path / "wjtest.toml").write_text('''
[project]
name = "demo"
[targets]
vms = ["dev@ubuntu-24.04"]
[[targets.vm]]
blueprint = "windows-11"
env = "devwin"
[envs.devwin]
toolsets = ["msvc2022", "cmake"]
[envs.dev]
toolsets = ["c"]
[vars]
app = "demo"
[vars.windows]
app = "demo.exe"
[prepare.linux]
script = "wjtest/prep.sh"
session_hooks = ["wjtest/s.sh"]
[prepare.linux.packages]
apt = ["libx11-dev"]
[deploy.linux]
command = "cmake -B b && cmake --build b"
[deploy.windows]
commands = ["cmake -B b", "cmake --build b"]
[check.linux]
command = "ctest --test-dir b --output-junit j.xml"
reports = ["~/demo-src/b/j.xml"]
[check.windows]
app = "{app}"
[runs.quick]
command = "make quick"
''')
    got = R.load_all(tmp_path)
    p = got["project"]
    assert p["on"] == ["dev@ubuntu-24.04", "devwin@windows-11"] and p["envs"]["devwin"]["toolsets"][0] == "msvc2022"
    assert p["packages"] == {"apt": ["libx11-dev"]} and p["params"] == {"app": "demo"}
    st = {(s["name"], s["os"]): s for s in p["steps"]}
    assert st[("prepare-linux", "linux")]["cache"] == "layer"
    assert st[("build-windows", "windows")] == {"name": "build-windows", "run": "cmake -B b\ncmake --build b",
                                                 "os": "windows", "shell": "vsdev"}
    assert st[("test", "linux")]["reports"] == ["b/j.xml"] and p["try"] == {"app": {"windows": "{app}"}}
    assert "session_hooks" in p["_notes"][0] and got["quick"]["command"] == "make quick"
    # A named build takes the project's settings (its machines, packages), not its test (its try, its steps).
    q = got["quick"]
    assert q["on"] == p["on"] and q["packages"] == p["packages"] and "try" not in q and "steps" not in q
    # Suggest offers it beside the project's own recipe.
    sg = R.suggest(tmp_path)
    assert sg["why"] == "its wjtest.toml" and sg["recipe"]["steps"]
    assert [(c["name"], c["recipe"]["command"]) for c in sg["choices"]] == [("quick", "make quick")]
    eff = S.for_os(S.apply_params(p), "windows")
    assert S.expand(eff["try"]["app"]["windows"], S.target_values(eff, {})) == "demo.exe"
    o = core.from_recipe(p)
    assert o.pack == str(tmp_path) and o.envs["dev"] == {"toolsets": ["c"]}


def test_templates_under_a_recipe():
    r = R.extend({"extends": "template:cmake", "params": {"config": "Debug"},
                  "steps": [{"name": "build", "run": "make"}, {"name": "docs", "run": "doxygen", "after": "build"}]})
    assert [(s["name"], s.get("os")) for s in r["steps"]] == [
        ("configure", ["linux", "macos"]), ("configure", "windows"), ("build", None), ("docs", None), ("test", None)]
    assert r["params"] == {"config": "Debug", "options": ""} and r["toolsets"][0] == "c" and r["_extends"] == "template:cmake"
    for name, t in R.load_templates().items():                   # each gives steps on each system
        for os_ in S.OSES:
            assert S.steps_of(S.for_os(t, os_), os_), (name, os_)
    with pytest.raises(ui.Fatal, match="no such template"):
        R.extend({"extends": "template:nope"})


# ---- after the build: kinds, [install], [try], [stages] -------------------------------------------

from types import SimpleNamespace  # noqa: E402

from wjtest.checks import products  # noqa: E402
from wjtest.run import targets as T  # noqa: E402


def test_what_a_build_makes_by_kind():
    assert products.kind_of("App-1.2.tar.gz") == ("", "tar") and products.kind_of("x.AppImage") == ("linux", "appimage")
    assert products.stem("Lite XL-2.1.tar.gz") == "Lite-XL-2.1"
    files = ["dist/app.deb", "dist/app-setup.exe", "dist/app.zip", "dist/app.dmg", "dist/notes.txt"]
    assert products.pick(files, "windows") == "dist/app-setup.exe" and products.pick(files, "macos") == "dist/app.dmg"
    assert products.pick(files, "linux") == "dist/app.deb" and products.pick(files, "windows", "*.zip") == "dist/app.zip"
    assert products.exe_kind(b"..Inno Setup Setup Data..") == "inno" and products.exe_kind(b"Nullsoft Install") == "nsis"
    assert products.install_spec({"windows": {"file": "*.exe", "args": "/q"}}, "windows") == {"file": "*.exe", "args": "/q"}


def _vm(name, os_):
    t = object.__new__(T.VM)
    t.name, t.spec, t.os, t.arch, t.machine, t.node = name, name, os_, "x86_64", name, ""
    t.physical, t.instance, t.kind = False, None, "vm"
    return t


def test_the_try_stage_picks_a_machine_and_a_file(monkeypatch, tmp_path):
    o = core.Opts(on=["build-win"], name="demo", params={"v": "2"},
                  install={"windows": "demo-{v}-*.exe"}, stages={"from": {"macos": "linux"}},
                  try_={"app": {"windows": "{programs}/Demo/demo.exe"}, "window": "Demo {v}", "wait": "20s",
                        "args": {"windows": ["--safe"]}})
    built = [SimpleNamespace(state="done", ctx=SimpleNamespace(target=_vm("build-win", "windows"), out=tmp_path / "w"),
                             artifacts=[{"path": "out/demo-2-setup.exe"}, {"path": "out/demo-1-setup.exe"}]),
             SimpleNamespace(state="done", ctx=SimpleNamespace(target=_vm("build-lx", "linux"), out=tmp_path / "l"),
                             artifacts=[{"path": "demo.zip"}])]
    monkeypatch.setattr(T, "resolve", lambda spec, layout, project=None: _vm(spec.removeprefix("vm:"),
                                                                            "macos" if "mac" in spec else "windows"))
    o.try_on = ["vm:win11", "vm:mac", "vm:win11"]
    got = core.plan_tries(o, built, None, None)
    assert [(t.name, f.name, b) for t, f, _, b in got] == [("win11", "demo-2-setup.exe", "build-win"),
                                                         ("mac", "demo.zip", "build-lx")]
    tr = got[0][2]
    assert (tr.app, tr.window, tr.wait_s, tr.args) == ("{programs}/Demo/demo.exe", "Demo 2", 20.0, ["--safe"])
    assert got[1][2].app == ""                         # nothing for macOS: its .app is found
    # Without --try-on or [stages] try: the build's own machines, plain.
    o.try_on = []
    assert [t.name for t, *_ in core.plan_tries(o, built[:1], None, None)] == ["build-win"]


def test_what_a_recipe_needs_of_a_machine():
    t = _vm("m", "linux")
    t.g = {"GUEST_MEMORY": "4G", "GUEST_CPUS": "2", "GUEST_DISK": "40G", "GUEST_DESKTOP_NAME": "xfce"}
    assert T.check_needs(t, {"memory": "4G", "arch": "amd64", "desktop": True}) == []
    bad = T.check_needs(t, {"memory": "8G", "cpus": 4, "disk": "100G", "arch": "arm64"})
    assert len(bad) == 4 and "memory 4G" in bad[1]


# ---- Suggest from CI ------------------------------------------------------------------------------

from wjtest.run import workflows as W  # noqa: E402

WORKFLOW = """
name: CI   # a comment
on: { push: { branches: [main] } }
jobs:
  docs:
    runs-on: ubuntu-latest
    steps:
      - run: make docs
  build:
    strategy:
      matrix:
        os: [ubuntu-22.04, windows-latest]
    runs-on: ${{ matrix.os }}
    steps:
      - uses: actions/checkout@v4
        with:
          submodules: recursive
      - uses: actions/setup-go@v5
        with: { go-version: "1.22" }
      - uses: msys2/setup-msys2@v2
        with:
          install: mingw-w64-ucrt-x86_64-gcc make
      - uses: actions/cache@v4
      - name: "Build: all"
        run: go build ./...
      - name: Linux deps
        if: runner.os == 'Linux'
        run: |
          sudo apt-get install -y libx11-dev
          echo done
      - name: Windows
        shell: msys2 {0}
        run: make win
"""


def test_a_workflow_proposes_a_recipe(tmp_path):
    d = W.loads(WORKFLOW)
    assert d["jobs"]["build"]["steps"][4]["name"] == "Build: all" and d["on"]["push"]["branches"] == ["main"]
    r = W.to_recipe(d, "ci.yml")
    assert r["submodules"] and r["_oses"] == ["linux", "windows"] and r["packages"] == {"msys2": ["mingw-w64-ucrt-x86_64-gcc", "make"]}
    assert r["on_os"] == {"linux": {"toolsets": ["go=1.22.*"]}, "windows": {"toolsets": ["go=1.22.*", "msys2"]}}
    assert [(s["name"], s.get("os"), s.get("shell")) for s in r["steps"]] == [
        ("Build: all", None, None), ("Linux deps", "linux", None), ("Windows", "windows", "msys2")]
    assert r["steps"][1]["run"] == "sudo apt-get install -y libx11-dev\necho done\n"
    assert any("caches" in x for x in r["_skipped"])
    (tmp_path / ".github" / "workflows").mkdir(parents=True)
    (tmp_path / ".github" / "workflows" / "ci.yml").write_text(WORKFLOW)
    (tmp_path / "go.mod").write_text("module x\n")
    got = R.suggest(tmp_path)
    assert got["workflow"] == "ci.yml" and got["recipe"]["steps"][0]["run"] == "go build ./..."
    (tmp_path / ".github" / "workflows" / "ci.yml").unlink()
    assert R.suggest(tmp_path)["recipe"]["toolsets"] == ["go", "git"]


def test_suggest_lists_every_candidate_in_order(tmp_path, monkeypatch):
    """Suggest's candidates: its wjtest.toml first, then CI (build and test jobs before release
    ones), then build files, newest build system first."""
    monkeypatch.setenv("WJTEST_CONFIG", str(tmp_path / "cfg"))
    (tmp_path / "wjtest.toml").write_text('''
[runs.installer]
description = "the setup program"
on = ["vm:windows-11"]
command = "make dist"
[runs.release]
[[runs.release.sequence]]
run = "installer"
[[runs.release.sequence]]
name = "after"
command = "echo done"
''')
    (tmp_path / "Makefile").write_text("all:\n\techo\ntest:\n\techo\n")
    (tmp_path / "CMakeLists.txt").write_text("add_test(x x)\n")
    (tmp_path / "package.json").write_text('{"scripts": {"test": "jest", "lint": "eslint ."}}')
    wf = tmp_path / ".github" / "workflows"
    wf.mkdir(parents=True)
    (wf / "ci.yml").write_text("jobs:\n  release:\n    runs-on: ubuntu-latest\n    steps:\n      - run: echo r\n"
                               "  build:\n    runs-on: windows-latest\n    steps:\n      - run: cmake -B b\n")
    cs = R.candidates(tmp_path)
    assert [c["id"] for c in cs] == ["toml:installer", "toml:release", "ci:ci.yml#build", "ci:ci.yml#release",
                                     "file:CMakeLists.txt", "npm:test", "npm:lint", "make:all", "make:test"]
    rel = cs[1]
    assert [i["title"] for i in rel["items"]] == ["installer", "after"] and rel["items"][0]["recipe"]["command"] == "make dist"
    assert cs[4]["recipe"]["command"].endswith("ctest --test-dir build --output-junit junit.xml")
    assert cs[2]["systems"] == ["windows"] and R.suggest(tmp_path)["candidates"] == cs
    # the systems each runs on, when it says: None is any
    sy = {c["id"]: c["systems"] for c in cs}
    assert sy["toml:installer"] is None and sy["make:test"] == ["linux", "macos"] and sy["npm:test"] is None
    assert R.systems_of({"on_os": {"windows": {"command": "build.ps1"}}}) == ["windows"]
    assert R.systems_of({"steps": [{"run": "a", "os": "linux"}, {"run": "b", "os": ["linux", "macos"]}]}) == ["linux", "macos"]


def test_a_sequence_recipe_and_its_parts(tmp_path, monkeypatch):
    monkeypatch.setenv("WJTEST_CONFIG", str(tmp_path / "cfg"))
    monkeypatch.chdir(tmp_path)
    R.save("build", {"git": "https://e.com/p", "on": ["xfce"], "command": "make"})
    R.save("rel", {"git": "https://e.com/q", "sequence": [{"run": "build", "timeout": "5m"},
                                                          {"name": "pack", "on": ["xfce"], "command": "make dist"}]})
    items = R.sequence_items(R.find("rel"))
    assert [(x["name"], x["git"], x.get("timeout")) for x in items] == [("build", "https://e.com/p", "5m"),
                                                                        ("pack", "https://e.com/q", None)]
    o = core.parse(["rel", "--part", "2"])
    assert (o.name, o.command, o.git, o.on) == ("pack", "make dist", "https://e.com/q", ["xfce"])
    for argv, why in ((["rel"], "--part N one"), (["rel", "--part", "3"], "--part 1 to 2"), (["build", "--part", "1"], "isn't a sequence")):
        with pytest.raises(ui.Fatal, match=why):
            core.parse(argv)
    R.save("bad", {"sequence": [{"run": "nothing"}]})
    with pytest.raises(ValueError, match="no recipe nothing"):
        R.sequence_items(R.find("bad"))
