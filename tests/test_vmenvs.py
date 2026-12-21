"""Environments and named layers on VMs (vmenvs.py): what a name means, what its layer is made
of and kept for. The machines and their images are files; nothing is booted."""

import json
import subprocess
import sys
import time
import types

import pytest

from wjtest.catalog import aliases
from wjtest import config
from wjtest.catalog import disktree
from wjtest.containers import envs
from wjtest.catalog import guests, layers
from wjtest.cli import machinecmds
from wjtest.catalog import prepare
from wjtest import project, toolsets, ui
from wjtest.catalog import vmenvs
from wjtest.run import targets

M = "debvm"
REQ = {"toolsets": ["cmake", "uv"], "packages": ["jq"]}


@pytest.fixture
def layout():
    lo = config.Layout()
    (config.config_dir() / "machines" / f"{M}.toml").write_text('from = "debian-13"\ndesktop = "console"\n')
    v = lo.images / M / "20260101"
    (v / "setup").mkdir(parents=True)
    (v / "base.qcow2").write_bytes(b"")
    (v / "image.json").write_text("{}")
    (v / "setup" / "layer.json").write_text(json.dumps({"hash": "s1"}))
    (v.parent / "current").symlink_to("20260101")
    return lo


def made(lo, key, *, kind="project", parent=None, **meta):
    d = lo.layers / M / key
    d.mkdir(parents=True)
    (d / "disk.qcow2").write_bytes(b"")
    (d / "layer.json").write_text(json.dumps({"kind": kind, "key": key, "image": "20260101", "hash": key[-12:],
                                              "built": "2026-01-01T00:00:00", "parent": parent or {"kind": "setup", "key": "setup"}, **meta}))
    return d


def tools_key(lo):
    return vmenvs.key_for(guests.load(M, lo), REQ)


# ---- names -----------------------------------------------------------------------------------

def test_what_a_name_means(layout):
    envs.set_user_env("qt", REQ)
    for spec in (f"qt@{M}", f"qt@vm:{M}", f"vm:qt@{M}"):
        n = vmenvs.parse(spec, layout)
        assert (n.machine, n.node, n.instance, n.env, n.request) == (M, "", "", "qt", REQ)
    assert vmenvs.parse(f"qt@{M}/work", layout).instance == "work"
    (layout.root / "nodes" / "lab1").mkdir(parents=True)
    (layout.root / "nodes" / "lab1" / "node.json").write_text("{}")
    n = vmenvs.parse("qt@vm:lab1/other", layout)
    assert (n.machine, n.node) == ("other", "lab1")
    n = vmenvs.parse("qt@lab1/other", layout)
    assert (n.node, n.machine, n.instance) == ("lab1", "other", "")
    for plain in (M, f"{M}/work", "debian-13-xfce", "qt@debian-13-xfce", "image:a/b@sha256:00"):
        assert vmenvs.parse(plain, layout, vm=False) is None, plain
    with pytest.raises(ui.Fatal, match="no environment nope"):
        vmenvs.parse(f"nope@{M}", layout)


def test_a_projects_environment_comes_first(layout, tmp_path):
    envs.set_user_env("qt", REQ)
    p = project.Project(tmp_path, {"envs": {"qt": {"toolsets": ["git"]}}})
    assert vmenvs.parse(f"qt@{M}", layout, p).request["toolsets"] == ["git"]


def test_aliases_naming_vm_layers(layout, monkeypatch):
    envs.set_user_env("qt", REQ)
    aliases.set_alias("q", f"env:qt@vm:{M}")
    aliases.set_alias("mine", f"layer:{M}/mysave")
    assert vmenvs.parse("q/work", layout).instance == "work"
    n = vmenvs.parse("mine", layout)
    assert (n.machine, n.layer) == (M, "mysave")
    assert guests.load("q/work", layout).ref == f"{M}/work"
    with pytest.raises(ui.Fatal, match="layer of a machine"):
        guests.load("q", layout)                     # never the machine itself: vm rm q
    monkeypatch.setattr(envs.util, "need_engine", lambda: ui.die("no Docker here"))      # said without Docker too
    for name in ("q", "mine"):
        with pytest.raises(ui.Fatal, match="VM"):
            envs.resolve(name)
        assert isinstance(targets.resolve(name, layout), targets.VM)
    with pytest.raises(ui.Fatal, match="isn't there any more"):
        vmenvs.ensure(n, layout)
    aliases.forget(M)
    assert aliases.layer_aliases() == {}


def test_a_machine_and_a_docker_target_of_one_name(layout):
    (config.config_dir() / "machines" / "debian-13-xfce.toml").write_text('from = "debian-13"\ndesktop = "console"\n')
    envs.set_user_env("qt", REQ)
    spec = "qt@debian-13-xfce"
    assert vmenvs.parse(spec, layout).machine == "debian-13-xfce"           # lease, vm up: machines only
    with pytest.raises(ui.Fatal, match="both a Docker target and a machine"):
        targets.resolve(spec, layout)
    assert isinstance(targets.resolve(f"vm:{spec}", layout), targets.VM)
    aliases.set_alias("d", f"env:{spec}")
    assert vmenvs.parse("d", layout) is None and envs.resolve("d").target == "debian-13-xfce"     # as it always was


# ---- the layer -------------------------------------------------------------------------------

def test_one_request_is_one_layer(layout):
    g = guests.load(M, layout)
    k = tools_key(layout)
    assert vmenvs.KEY_RE.match(k)
    assert vmenvs.key_for(g, {"toolsets": ["uv", "cmake"], "packages": ["jq"]}) == k
    assert vmenvs.key_for(g, {"toolsets": ["cmake"], "packages": ["jq"]}) != k
    (layout.images / M / "20260101" / "setup" / "layer.json").write_text(json.dumps({"hash": "s2"}))
    assert tools_key(layout) != k


def test_what_its_made_of(layout, tmp_path):
    p = vmenvs.made_up_project(guests.load(M, layout), REQ, tmp_path / "s")
    sec = p.section("prepare", "linux")
    assert {"cmake", "jq"} <= set(sec["packages"]["apt"]) and "toolsets/uv.sh" in sec["files"]
    text = (tmp_path / "s" / "tools.sh").read_text()
    assert "/opt/uv/bin" in text and "uv --version" in text and "SHA256=" in text
    assert subprocess.run(["sh", "-n", str(tmp_path / "s" / "tools.sh")]).returncode == 0
    only = vmenvs.made_up_project(guests.load(M, layout), {"packages": ["jq"]}, tmp_path / "t")
    assert "script" not in only.section("prepare", "linux")


@pytest.mark.skipif(sys.platform != "linux", reason="a Linux VM's script (GNU sed)")
def test_path_is_added_to_what_was_there(layout, tmp_path):
    tp = vmenvs.plan_for(guests.load(M, layout), {"toolsets": ["uv"]})[1]
    tp.steps, tp.checks = [], []
    for before, after in (('PATH="/x:/y"\nLANG=C\n', 'LANG=C\nPATH="/opt/uv/bin:/x:/y"\n'), ("", None)):
        (tmp_path / "environment").write_text(before)
        text = vmenvs.script(tp).replace("/etc/environment", str(tmp_path / "environment")).replace("/etc/profile.d", str(tmp_path))
        subprocess.run(["sh", "-c", text], check=True)
        got = (tmp_path / "environment").read_text()
        assert got == after if after else got.startswith('PATH="/opt/uv/bin:/usr/local/sbin:') and got.count("PATH=") == 1


def windows():
    (config.config_dir() / "machines" / "win.toml").write_text('from = "windows-11"\n')


def test_a_windows_vms_layer(layout, tmp_path):
    windows()
    g = guests.load("win", layout)
    p = vmenvs.made_up_project(g, {"toolsets": ["node", "git"]}, tmp_path / "s")
    sec = p.section("prepare", "windows")
    assert sec == {"script": "tools.ps1", "files": ["toolsets/lib.ps1", "toolsets/git.ps1", "toolsets/node.ps1"]}
    raw = (tmp_path / "s" / "tools.ps1").read_bytes()
    text = raw.decode("ascii")
    assert b"\r" not in raw and text.endswith("exit 0\n")
    assert r"$add = @('C:\tools\git\cmd', 'C:\tools\node')" in text and "cmd.exe /d /c 'node --version && npm --version'" in text
    assert vmenvs._ps("it's") == "'it''s'"


def test_a_macos_vms_layer(layout, tmp_path):
    import plistlib
    (config.config_dir() / "machines" / "mac.toml").write_text('from = "macos-26"\n')
    g = guests.load("mac", layout)
    p = vmenvs.made_up_project(g, {"toolsets": ["node", "git"]}, tmp_path / "s")
    assert p.section("prepare", "macos") == {"script": "tools.sh", "files": [
        "toolsets/mac-lib.sh", "toolsets/mac-apple.sh", "toolsets/mac-unpack.sh"]}
    f = tmp_path / "s" / "tools.sh"
    text = f.read_text()
    assert subprocess.run(["sh", "-n", str(f)]).returncode == 0
    assert "/etc/zshenv" in text and "/etc/zprofile" in text and text.count("node --version && npm --version") >= 2
    tp = vmenvs.plan_for(g, {"toolsets": ["node", "cmake"]})[1]
    task = plistlib.loads(vmenvs._mac_login_task(tp).encode())
    assert task["RunAtLoad"] and "/etc/wjtest-tools.sh" in task["ProgramArguments"][2]


def test_a_macos_layer_on_another_keeps_its_path(tmp_path):
    """A layer on another (Homebrew's on c-cmake's) adds to the PATH and variables the one below
    wrote, for shells and for the desktop's programs (the login task), rather than replacing
    them: CMake stays on PATH."""
    import plistlib
    root = tmp_path / "root"
    (root / "etc").mkdir(parents=True)
    log = tmp_path / "setenv.txt"
    fake = tmp_path / "launchctl"
    fake.write_text(f'#!/bin/sh\necho "$2=$3" >> {log}\n')
    fake.chmod(0o755)
    def here(text):
        return text.replace("/etc/", f"{root}/etc/").replace("/Library/", f"{root}/Library/").replace("/bin/launchctl", str(fake))
    below = toolsets.Plan(ids=["cmake"], path=["/opt/cmake/bin"], env={"CMAKE_X": "1"})
    above = toolsets.Plan(ids=["homebrew"], path=["/opt/homebrew/bin"], env={"BREW_X": "2"})
    for tp in (below, above, above):                     # the top one twice: nothing doubles
        f = tmp_path / "tools.sh"
        f.write_text(here(vmenvs.script_macos(tp)).replace("set -eu", "set -u", 1))
        assert subprocess.run(["sh", str(f)], capture_output=True).returncode == 0
    got = subprocess.run(["sh", "-c", f". {root}/etc/wjtest-tools.sh; echo $PATH; echo $CMAKE_X $BREW_X"],
                         env={"PATH": "/usr/bin:/bin"}, capture_output=True, text=True).stdout.split("\n")
    assert got[0].startswith("/opt/homebrew/bin:/opt/cmake/bin:") and got[1] == "1 2"
    assert (root / "etc" / "wjtest-tools.sh").read_text().count('export PATH="/opt/homebrew/bin') == 1
    task = plistlib.loads((root / "Library" / "LaunchAgents" / "dev.wjtest.tools.plist").read_bytes())
    assert subprocess.run(["/bin/sh", "-c", task["ProgramArguments"][2]], capture_output=True).returncode == 0
    sets = log.read_text()
    assert "PATH=/opt/homebrew/bin:/opt/cmake/bin:/usr/local/bin" in sets and "CMAKE_X=1" in sets and "BREW_X=2" in sets


def test_what_windows_vms_cant_have(layout):
    windows()
    (config.config_dir() / "machines" / "mac.toml").write_text('from = "macos-26"\n')
    g = guests.load("win", layout)
    for pk in (["jq"], {"all": ["jq"]}, {"windows": ["jq"]}, {"windows": ["jq"], "msys2": ["x"]}):
        with pytest.raises(ui.Fatal, match="Windows has no package manager"):
            vmenvs.plan_for(g, {"toolsets": ["git"], "packages": pk})
    assert vmenvs.plan_for(g, {"toolsets": ["git"], "packages": {"apt": ["jq"]}})[1].ids == ["git"]
    with pytest.raises(ui.Fatal, match="not on Windows"):
        vmenvs.plan_for(g, {"toolsets": ["gtk"]})
    with pytest.raises(ui.Fatal, match="no tools for Windows"):
        vmenvs.key_for(g, {"packages": {"apt": ["jq"]}})
    for pk in (["jq"], {"all": ["jq"]}):
        with pytest.raises(ui.Fatal, match="by where they're from"):
            vmenvs.plan_for(guests.load("mac", layout), {"toolsets": ["cmake"], "packages": pk})
    with pytest.raises(ui.Fatal, match="need the homebrew tool"):
        vmenvs.plan_for(guests.load("mac", layout), {"toolsets": ["cmake"], "packages": {"macos": ["jq"]}})
    sp, tp = vmenvs.plan_for(guests.load("mac", layout), {"toolsets": ["homebrew"], "packages": {"macos": ["jq"], "all": ["x"]}})
    assert sp["other"] == ["jq"] and next(st for st in tp.steps if st.id == "homebrew").env["PACKAGES"] == "jq"
    assert vmenvs.plan_for(guests.load("mac", layout), {"toolsets": ["cmake"], "packages": {"apt": ["jq"]}})[1].ids == ["cmake"]
    with pytest.raises(ui.Fatal, match="not on macOS"):
        vmenvs.plan_for(guests.load("mac", layout), {"toolsets": ["gtk"]})
    with pytest.raises(ui.Fatal, match="no tools for macOS"):
        vmenvs.key_for(guests.load("mac", layout), {"packages": {"apt": ["jq"]}})
    with pytest.raises(ui.Fatal, match="unknown toolsets"):
        vmenvs.plan_for(guests.load(M, layout), {"toolsets": ["nope"]})


def test_packages_on_homebrew_or_msys2_from_a_level_below(layout, tmp_path):
    """A level that lists homebrew with its packages, on a level that has Homebrew already: no
    Homebrew step here, the packages are installed with the one below and the image's list is
    recorded. MSYS2's can't be (its step installs them): refused, never left out."""
    (config.config_dir() / "machines" / "mac.toml").write_text('from = "macos-26"\n')
    mac = guests.load("mac", layout)
    for req in ({"toolsets": ["homebrew"], "packages": {"macos": ["jq"]}},
                {"toolsets": ["homebrew", "cmake"], "packages": {"macos": ["jq"]}}):
        sp, tp = vmenvs.plan_for(mac, req, ["homebrew"])
        assert not any(st.id == "homebrew" for st in tp.steps) and tp.own_packages == ["jq"]
        text = vmenvs.script_macos(tp)
        assert "/opt/homebrew/bin/brew install --quiet jq" in text and "/opt/wjtest-brew.txt" in text
        stage = tmp_path / str(len(req["toolsets"]))
        proj = vmenvs.made_up_project(mac, req, stage, [{"toolsets": ["homebrew"]}])
        assert "brew install --quiet jq" in (stage / "tools.sh").read_text() and proj.tools["toolsets"]
    windows()
    with pytest.raises(ui.Fatal, match="in the level that installs MSYS2"):
        vmenvs.plan_for(guests.load("win", layout), {"toolsets": ["msys2"], "packages": {"msys2": ["jq"]}}, ["msys2"])


def test_only_what_works_here_is_offered(layout, monkeypatch):
    from wjtest.catalog import engines
    (config.config_dir() / "machines" / "win.toml").write_text('from = "windows-11"\n')
    state = {"docker": ("ok", True), "qemu": ("ok", True)}
    for k in state:
        monkeypatch.setattr(engines, k, lambda k=k: {"id": k, "state": state[k][0], "enabled": state[k][1]})

    def kinds():
        got = vmenvs.places(layout)
        assert {p["family"] for p in got if p["value"] == "vm:win"} == ({"windows"} if state["qemu"] == ("ok", True) else set())
        return {p["kind"] for p in got}
    assert kinds() == {"docker", "vm"}
    state["docker"] = ("missing", True)
    assert kinds() == {"vm"}
    state.update(docker=("ok", True), qemu=("ok", False))
    assert kinds() == {"docker"}


def test_packages_for_each_linux():
    req = {"packages": {"all": ["jq"], "dnf": ["SDL2-devel"], "apk": []}}
    assert [envs.spec(req, f)["other"] for f in ("apt", "dnf", "apk")] == [["jq"], ["SDL2-devel"], []]
    envs.set_user_env("p", req)
    assert envs.user_envs()["p"]["packages"] == req["packages"]


def test_ensure_builds_it_and_the_projects_layer_on_it(layout, tmp_path, monkeypatch):
    built = []

    def build(g, lo, parent, out, *, kind, key, hashed, work, extra_meta=None):
        built.append((parent.key, key))
        made(lo, key, parent={"kind": parent.kind, "key": parent.key}, **(extra_meta or {}))
    monkeypatch.setattr(layers, "build", build)
    n = vmenvs.Named("x", M, request=REQ)
    k = vmenvs.ensure(n, layout)
    assert built == [("setup", k)] and layers.layer_at(layout, M, k).meta["tools"] == REQ
    app = project.Project(tmp_path, {"project": {"name": "app"}, "prepare": {"linux": {"packages": {"apt": ["sl"]}}}})
    top = vmenvs.ensure(n, layout, project=app)
    assert built[1:] == [(k, top)] and top.startswith("app-")
    assert vmenvs.ensure(n, layout, project=app) == top and len(built) == 2
    assert top != prepare.key_for(app, guests.load(M, layout))
    # A VM on it isn't said to be on an older layer.
    warned = []
    monkeypatch.setattr(ui, "warn", warned.append)
    g = guests.load(f"{M}/w", layout)
    g.instance.mkdir(parents=True)
    (g.instance / "instance.json").write_text(json.dumps({"layer": top}))
    prepare.check_instance(app, g)
    assert warned == []
    (g.instance / "instance.json").write_text(json.dumps({"layer": k}))
    prepare.check_instance(app, g)
    assert len(warned) == 1


def test_a_projects_prepare_on_a_nodes_environment_goes_on_its_layer(layout, tmp_path, monkeypatch):
    class Remote(dict):
        node, os, windows, macos = "lab1", "linux", False, False
    monkeypatch.setattr(vmenvs, "load", lambda *a: Remote(GUEST_FAMILY="apt"))
    app = project.Project(tmp_path, {"prepare": {"linux": {"packages": {"apt": ["sl"]}}}})
    monkeypatch.setattr(vmenvs, "made_up_project", lambda *a: types.SimpleNamespace())
    asked = []

    def ensure(proj, g, lo, **k):
        asked.append((proj is app, k.get("on", "")))
        return "app-k" if proj is app else "tools-k"
    monkeypatch.setattr(prepare, "ensure", ensure)
    got = vmenvs.ensure(vmenvs.Named("x", M, "lab1", request=REQ), layout, types.SimpleNamespace(hold=None), project=app)
    assert got == "app-k" and asked == [(False, ""), (True, "tools-k")]    # built there, on the environment's layer


# ---- kept while it's needed ------------------------------------------------------------------

def test_cleaning_up(layout, monkeypatch):
    monkeypatch.setattr(layers, "users", lambda *a: {})
    k = "tools-00000000-000000000001"
    made(layout, k, project="tools-00000000", tools=REQ)
    made(layout, "tools-00000001-000000000002", project="tools-00000001", tools={"toolsets": ["git"], "packages": []})
    made(layout, "app-00000000000a", project="app")
    made(layout, "app-00000000000b", project="app", parent={"kind": "project", "key": k})
    gone = lambda: {p.name for p, _ in layers.gc(layout, M, dry_run=True)}    # noqa: E731
    assert gone() == {k, "tools-00000001-000000000002"}                     # long unused; a project's layers on each stay
    envs.set_user_env("qt", REQ)
    aliases.set_alias("qt", f"env:qt@vm:{M}")
    with pytest.raises(ui.Fatal, match="a project's own layer"):
        aliases.set_alias("g", f"layer:{M}/app-00000000000a")
    aliases.set_alias("g", f"layer:{M}/tools-00000001-000000000002")          # an environment's layer: named
    assert gone() == set()                                                  # its alias keeps it
    aliases.remove("g")
    assert gone() == {"tools-00000001-000000000002"}
    envs.unplace("qt", f"vm:{M}")
    assert "qt" not in aliases.layer_aliases()                             # its alias there went too
    layers.layer_at(layout, M, k).touch()
    assert gone() == {"tools-00000001-000000000002"}                                                   # used just now
    assert vmenvs.unused(layout, M, layers.layer_at(layout, M, k), time.time() + 31 * 86400)


def test_a_renamed_layer_keeps_its_names(layout, monkeypatch):
    made(layout, "old", kind="saved")
    aliases.set_alias("n", f"layer:{M}/old")
    monkeypatch.setattr(disktree, "backing", lambda f: None)
    monkeypatch.setattr(layers.util, "need_qemu_img", lambda: "qemu-img")
    layers.rename_saved(layout, guests.load(M, layout), "old", "new")
    assert aliases.layer_aliases() == {"n": f"layer:{M}/new"}


def test_listed_with_what_is_built(layout, monkeypatch):
    envs.set_user_env("qt", REQ)
    aliases.set_alias("qt", f"env:qt@{M}")
    on = lambda: envs.list_envs()[0]["on"]    # noqa: E731
    assert on() == [{"target": f"vm:{M}", "vm": True, "alias": "qt", "state": "none", "why": "", "problem": ""}]
    made(layout, tools_key(layout), tools=REQ)
    assert on()[0]["state"] == "built"
    k = tools_key(layout)
    vmenvs.built_for(vmenvs.Named("qt", M, env="qt", request=REQ), k, layout)
    envs.set_user_env("qt", {"toolsets": ["git"]})
    r = vmenvs.env_rows(M, layout)[0]
    assert (r["state"], r["why"], r["id"]) == ("old", "its tools changed", k)
    assert r["want"] not in ("", k) and vmenvs.is_tools_key(r["want"])
    assert not vmenvs.is_tools_key("tools-app-0123456789ab")
    envs.set_user_env("qt", REQ)
    # Built again as something else: the one before goes, unless a VM stands on it.
    made(layout, "tools-00000000-000000000009", tools=REQ, envs=["qt"])
    made(layout, "tools-00000000-000000000008", tools=REQ, envs=["qt"])
    used = layers.layer_at(layout, M, "tools-00000000-000000000008").disk.resolve()
    monkeypatch.setattr(layers, "users", lambda *a: {used: ["instance x"]})
    vmenvs.built_for(vmenvs.Named("qt", M, env="qt", request=REQ), k, layout)
    assert {x.key for x in layers.project_layers(layout, M)} == {k, "tools-00000000-000000000008"}
    app = project.Project(config.config_dir(), {"targets": {"vms": [f"qt@{M}"]}})
    assert machinecmds.env_state(vmenvs.parse("qt", layout), app, layout)["state"] == "ready"


def test_over_the_api(layout, tmp_path, monkeypatch):
    import asyncio

    from test_daemon import client_for
    from wjtest.daemon import server
    envs.set_user_env("qt", REQ)
    aliases.set_alias("qt", f"env:qt@vm:{M}")
    made(layout, "mysave", kind="saved")
    aliases.set_alias("s", f"layer:{M}/mysave")

    async def go():
        d = server.Daemon(layout, capacity_mb=1000, ui_port=0)
        sent = []
        monkeypatch.setattr(d.jobs, "submit", lambda argv, **k: sent.append((argv, k["local"])) or {"id": "j"})
        c, h = await client_for(d)
        try:
            r = await c.post("/api/v1/containers/tools", headers=h, json={"name": "qt"})
            assert r.status == 200 and sent == [(["vm", "tools", "qt"], False)], await r.text()
            r = await c.delete(f"/api/v1/layers/{M}/mysave", headers=h)
            assert r.status == 409 and "named by s" in await r.text()
            got = await (await c.get("/api/v1/layers", headers=h)).json()
            assert got[M][0]["aliases"] == ["s"]
            with pytest.raises(server.Refused):
                d.submit_command(["vm", "tools", "qt"], None, {}, remote=True)
        finally:
            await c.close()
    asyncio.run(go())


# ---- removing, and adding with an environment ------------------------------------------------

def test_removing_a_machine_takes_its_environments_off(layout):
    from wjtest.catalog import machines
    envs.set_user_env("qt", REQ)
    envs.place("qt", "debian-13-xfce")
    aliases.name_env("q", f"env:qt@vm:{M}")
    aliases.set_alias("work", M)
    machines.remove(M)
    assert envs.placed() == [("qt", "debian-13-xfce")] and aliases.layer_aliases() == {} and aliases.table() == {}


def test_deleting_an_environments_layer(layout, monkeypatch):
    envs.set_user_env("qt", REQ)
    envs.place("qt", f"vm:{M}")
    with pytest.raises(ui.Fatal, match="isn't built"):
        vmenvs.delete_layer(M, "qt", layout)
    d = made(layout, tools_key(layout), tools=REQ)
    with pytest.raises(ui.Fatal, match="being built"):
        vmenvs.delete_layer(M, "qt", layout, busy=lambda k: k == tools_key(layout))
    monkeypatch.setattr(layers, "users", lambda *a: {(d / "disk.qcow2").resolve(): ["instance work"]})
    with pytest.raises(ui.Fatal, match="also used by instance work"):
        vmenvs.delete_layer(M, "qt", layout)
    monkeypatch.setattr(layers, "users", lambda *a: {})
    envs.set_user_env("same", REQ)
    envs.place("same", f"vm:{M}")
    with pytest.raises(ui.Fatal, match="also used by environment same"):
        vmenvs.delete_layer(M, "qt", layout)
    envs.unplace("same", f"vm:{M}")
    vmenvs.delete_layer(M, "qt", layout)
    assert not d.exists() and envs.placed() == [("qt", f"vm:{M}")]


def test_a_machine_added_with_an_environment(layout, monkeypatch):
    import asyncio

    from test_daemon import client_for
    from wjtest.daemon import server
    envs.set_user_env("qt", REQ)

    async def go():
        d = server.Daemon(layout, capacity_mb=1000, ui_port=0)
        sent = []
        monkeypatch.setattr(d, "submit_command", lambda argv, *a, after=None, **k: sent.append((argv, after)) or {"id": "j"})
        c, h = await client_for(d)
        try:
            base = {"from": "debian-13", "desktop": "console"}
            for bad in ({"env": "nope"}, {"alias": "no.dots"}):
                r = await c.post("/api/v1/machines", headers=h, json={**base, "name": "m1", **bad})
                assert r.status == 409 and guests.machines.load_settings("m1") is None
            r = await c.post("/api/v1/machines", headers=h, json={**base, "name": "m1", "env": "qt", "alias": "q"})
            assert r.status == 200, await r.text()
            assert envs.placed() == [("qt", "vm:m1")] and aliases.layer_aliases() == {"q": "env:qt@vm:m1"}
            assert [a for a, _ in sent] == [["vm", "create", "m1"]]
            sent[0][1]({"state": "failed"})                              # the machine failed: no tools
            assert len(sent) == 1
            sent[0][1]({"state": "done"})
            assert sent[1][0] == ["vm", "tools", "qt@vm:m1"]
            r = await c.post("/api/v1/machines", headers=h, json={**base, "name": "m2", "alias": "plain", "build": False})
            assert aliases.table() == {"plain": "m2"}
            made(layout, tools_key(layout), tools=REQ)
            envs.place("qt", f"vm:{M}")
            r = await c.delete(f"/api/v1/envs/qt/places?target=vm:{M}", headers=h)
            assert (await r.json())["images"] == [tools_key(layout)] and ("qt", f"vm:{M}") not in envs.placed()
        finally:
            await c.close()
    asyncio.run(go())


def test_msys2_packages(layout, tmp_path):
    from wjtest.cli import layercmds
    from wjtest.catalog import prepare
    windows()
    g = guests.load("win", layout)
    req = {"toolsets": ["msys2"], "packages": {"msys2": ["mingw-w64-ucrt-x86_64-zlib"], "all": ["jq"]}}
    sp, tp = vmenvs.plan_for(g, req)
    assert sp["other"] == ["mingw-w64-ucrt-x86_64-zlib"] and tp.steps[0].env["PACKAGES"] == "mingw-w64-ucrt-x86_64-zlib"
    p = vmenvs.made_up_project(g, req, tmp_path / "s")
    assert "$env:PACKAGES = 'mingw-w64-ucrt-x86_64-zlib'" in (tmp_path / "s" / "tools.ps1").read_text()
    vmenvs.made_up_project(g, {"toolsets": ["msys2"]}, tmp_path / "n")       # none: nothing to remove after
    assert "Remove-Item Env:PACKAGES" not in (tmp_path / "n" / "tools.ps1").read_text()
    with pytest.raises(ui.Fatal, match="need the msys2 tool"):
        vmenvs.plan_for(g, {"toolsets": ["git"], "packages": {"msys2": ["x"]}})
    with pytest.raises(ui.Fatal, match="not package names"):
        vmenvs.plan_for(g, {"toolsets": ["msys2"], "packages": {"msys2": ["x; rm -rf /"]}})
    with pytest.raises(ui.Fatal, match="not on apt"):
        vmenvs.plan_for(guests.load(M, layout), {"toolsets": ["msys2"]})
    assert layercmds.packages_arg("jq,tree x") == ["jq", "tree", "x"]
    assert layercmds.packages_arg("msys2=a,b") == {"msys2": ["a", "b"]}
    assert layercmds.packages_arg("jq msys2=a") == {"all": ["jq"], "msys2": ["a"]}
    assert layercmds.packages_arg("macos=jq,tree msys2=a") == {"macos": ["jq", "tree"], "msys2": ["a"]}

    class Vm:
        def ssh_out(self, cmd):
            return "zlib 1-1\r\ngcc 2-1\r\n"
    got = prepare._installed(p, g, Vm())
    assert got == {"installed": ["zlib 1-1", "gcc 2-1"]}
    p.tools = {"toolsets": ["git"], "packages": []}
    assert prepare._installed(p, g, Vm()) == {}


def test_an_environments_name_alone(layout):
    from wjtest.run import targets
    envs.set_user_env("qt", REQ)
    with pytest.raises(ui.Fatal, match=r"qt is an environment, not a machine. Say where: qt@vm:<machine>$"):
        guests.load("qt", layout)
    envs.place("qt", f"vm:{M}")
    envs.place("qt", "debian-13-xfce")
    with pytest.raises(ui.Fatal) as x:
        guests.load("qt/work", layout)
    assert f"qt@vm:{M}" in str(x.value) and "debian-13-xfce" not in str(x.value)
    assert f"wjtest alias set <short name> env:qt@vm:{M}" in str(x.value)
    with pytest.raises(ui.Fatal) as x:
        envs.resolve("qt")
    assert "qt@debian-13-xfce" in str(x.value) and "vm:" not in str(x.value)
    with pytest.raises(ui.Fatal) as x:
        targets.resolve("qt", layout)
    assert f"qt@vm:{M}" in str(x.value) and "qt@debian-13-xfce" in str(x.value)
    from wjtest.cli import layercmds
    with pytest.raises(ui.Fatal, match=f"qt@vm:{M}"):
        layercmds.vm_tools(["qt"], local=True)
    with pytest.raises(ui.Fatal, match="unknown machine 'nope'"):
        guests.load("nope", layout)
    aliases.set_alias("short", f"env:qt@vm:{M}")
    assert vmenvs.parse("short", layout).env == "qt"


def test_a_restart_asked_for_by_an_installer(layout, tmp_path, monkeypatch):
    from types import SimpleNamespace

    from wjtest.catalog import prepare
    windows()
    g = guests.load("win", layout)
    p = vmenvs.made_up_project(g, {"toolsets": ["msvc2022", "git"]}, tmp_path / "a")
    text = (tmp_path / "a" / "tools.ps1").read_text()
    assert p.data["prepare"]["windows"]["restarts"] == 1 and f"exit {prepare.RESTART_RC}" in text and "done-msvc2022" in text and "done-git" in text
    q = vmenvs.made_up_project(g, {"toolsets": ["git"]}, tmp_path / "b")
    assert "restarts" not in q.data["prepare"]["windows"] and "done-" not in (tmp_path / "b" / "tools.ps1").read_text()
    monkeypatch.setattr("time.sleep", lambda s: None)

    class Vm:
        def __init__(self, codes, boots):
            self.codes, self.boots, self.ran = list(codes), list(boots), []

        def ssh(self, cmd, quiet=False):
            self.ran.append(cmd)
            return SimpleNamespace(returncode=self.codes.pop(0) if "tools.ps1" in cmd else 0)

        def ssh_out(self, cmd):
            return self.boots.pop(0)

        def wait_ssh(self, s, what=""):
            return True

        def scp(self, *a):
            return True
    sec = p.data["prepare"]["windows"]
    again = Vm([prepare.RESTART_RC, 0], ["1", "1", "", "2"])              # still going down, not quite up, up
    prepare._windows(again, tmp_path / "a", sec)
    assert again.codes == [] and again.boots == [] and sum("shutdown.exe /r" in c for c in again.ran) == 1
    with pytest.raises(layers.BuildError, match="failed"):
        prepare._windows(Vm([prepare.RESTART_RC] * 2, ["1", "2"]), tmp_path / "a", sec)     # one restart at most
    with pytest.raises(layers.BuildError, match="failed"):
        prepare._windows(Vm([prepare.RESTART_RC], []), tmp_path / "b", q.data["prepare"]["windows"])


# ---- on another computer's machines ----------------------------------------------------------

class FakeView(vmenvs.NodeView):
    def __init__(self, layout, targets, deleted=None):
        super().__init__(layout, c=None)
        self.targets = targets
        self.deleted = [] if deleted is None else deleted
        outer = self

        class C:
            def request(self, method, path, **kw):
                assert method == "DELETE"
                outer.deleted.append(path)
        self.c = C()

    def guest(self, node, machine):
        return guests.load(M, self.layout)


def test_an_environment_on_a_nodes_machine(layout, monkeypatch):
    envs.set_user_env("qt", REQ)
    envs.place("qt", f"vm:lab1/{M}")
    want = vmenvs.key_for(guests.load(M, layout), envs.normalize_request(REQ))
    vm = lambda layers_: {"vms": [{"guest": M, "os": "linux", "image": "v1", "layers": layers_}]}    # noqa: E731
    row = lambda v: vmenvs.node_row("qt", f"vm:lab1/{M}", layout, v)                                 # noqa: E731
    assert row(FakeView(layout, {"lab1": vm([])}))["state"] == "none"
    assert row(FakeView(layout, {"lab1": vm([{"key": want, "tools": REQ}])}))["state"] == "built"
    old = row(FakeView(layout, {"lab1": vm([{"key": "tools-x-1", "tools": envs.normalize_request(REQ)}])}))
    assert (old["state"], old["key"]) == ("old", "tools-x-1")
    gone = row(FakeView(layout, {"lab1": "lab1 doesn't answer (timeout)"}))
    assert gone["state"] == "" and "doesn't answer" in gone["problem"]
    # Removed there, unless another environment here has the same layer.
    v = FakeView(layout, {"lab1": vm([{"key": want, "tools": REQ}])})
    assert vmenvs.delete_node_layer("qt", f"vm:lab1/{M}", layout, v) == [want] and v.deleted == [f"/nodes/lab1/layers/{M}/{want}"]
    envs.set_user_env("qt2", REQ)
    envs.place("qt2", f"vm:lab1/{M}")
    with pytest.raises(ui.Fatal, match="also used by environment qt2"):
        vmenvs.delete_node_layer("qt", f"vm:lab1/{M}", layout, FakeView(layout, {"lab1": vm([{"key": want, "tools": REQ}])}))


def test_a_nodes_page_has_this_computers_environments_there(layout):
    envs.set_user_env("qt", REQ)
    envs.set_user_env("top", {"toolsets": ["ninja"], "packages": [], "base": "qt"})
    asked = FakeView(layout, {})
    asked.of = lambda node: pytest.fail("asked for nothing")
    envs.place("qt", f"vm:{M}")                                                      # here, not there
    assert vmenvs.node_env_rows("lab1", layout, asked) == {}
    envs.place("top", f"vm:lab1/{M}")
    qt = vmenvs.key_for(guests.load(M, layout), envs.normalize_request(REQ))
    v = FakeView(layout, {"lab1": {"vms": [{"guest": M, "os": "linux", "image": "v1", "layers": [{"key": qt, "tools": REQ}]}]}})
    [r] = vmenvs.node_env_rows("lab1", layout, v)[M]
    assert (r["env"], r["base"], r["state"], r["on"], r["on_name"]) == ("top", "qt", "none", qt, "qt") and r["want"] not in ("", qt)
    assert vmenvs.node_env_rows("lab2", layout, asked) == {}


def test_a_nodes_machines_are_places(layout, monkeypatch):
    monkeypatch.setattr(vmenvs.nodes, "all_nodes", lambda lo: [types.SimpleNamespace(name="lab1")])
    vms = [{"guest": M, "os": "linux", "image": "v1", "catalog": "debian-13"},
           {"guest": "mac", "os": "macos", "image": "v1", "catalog": "macos-26"},
           {"guest": "win", "os": "windows", "image": "v1", "install": "unattended"},
           {"guest": "byhand", "os": "windows", "image": "v1", "install": "manual"},
           {"guest": "none", "os": "macos", "image": None},
           {"guest": "pc", "os": "linux", "image": "v1", "physical": True}]
    got = vmenvs.node_places(layout, FakeView(layout, {"lab1": {"vms": vms}}))
    assert [(p["value"], p["family"]) for p in got] == [(f"vm:lab1/{M}", "apt"), ("vm:lab1/mac", "macos"), ("vm:lab1/win", "windows")]
    assert vmenvs.node_places(layout, FakeView(layout, {"lab1": "lab1 doesn't answer"})) == []


# ---- out of date, by a layer's own record ------------------------------------------------------

def test_an_environments_layer_is_out_of_date_by_its_own_record(layout):
    g = guests.load(M, layout)
    now = tools_key(layout)
    current = layers.layer_at(layout, M, made(layout, now, tools=REQ).name)
    assert vmenvs.tools_state(layout, g, current) == {}                            # what today's wjtest makes
    old = layers.layer_at(layout, M, made(layout, "tools-00000000-0000000000aa", tools=REQ, envs=["app"]).name)
    st = vmenvs.tools_state(layout, g, old)
    assert st["outdated"] and st["now"] == now and st["replaced"]                   # another one's built already
    assert st["why"] == "wjtest installs its tools another way now"
    gone = layers.layer_at(layout, M, made(layout, "tools-00000000-0000000000bb", tools=REQ, image="20250101").name)
    assert vmenvs.tools_state(layout, g, gone)["why"] == "the setup under it was rebuilt"
    plain = layers.layer_at(layout, M, made(layout, "app-00000000000a", project="app").name)
    assert vmenvs.tools_state(layout, g, plain) == {}                              # a project's own layer: no record of tools


def test_what_changed_between_two_requests():
    assert vmenvs.request_changes({"toolsets": ["cmake"], "packages": ["jq"]},
                                  {"toolsets": ["cmake", "ninja"], "packages": []}) == ["adds ninja", "packages: removes jq"]
    v = lambda *d: {"toolsets": ["cmake"], "packages": [], "vcpkg": {"manifest": {"dependencies": list(d)}}}   # noqa: E731
    assert vmenvs.request_changes(v("gtest"), v("gtest", "zlib")) == ["vcpkg: adds zlib"]


def test_building_in_place_of_an_out_of_date_layer_says_why(layout, monkeypatch):
    g = guests.load(M, layout)
    made(layout, "tools-00000000-0000000000aa", tools=REQ, envs=["app"])
    said = []
    monkeypatch.setattr(ui, "warn", said.append)
    n = vmenvs.Named("app@vm:debvm", M, env="app", request=REQ, project="sampleapp")
    vmenvs.warn_replaced(n, g, layout, tools_key(layout))
    assert said == ["app's layer on debvm (tools-00000000-0000000000aa) is out of date: wjtest installs its tools another way "
                    "now. Building a new one in its place"]
    said.clear()
    vmenvs.warn_replaced(vmenvs.Named("x", M, env="app", request={**REQ, "toolsets": ["cmake"]}, project="sampleapp"),
                         g, layout, "tools-11111111-111111111111")
    assert said == ["app's layer on debvm (tools-00000000-0000000000aa) is out of date: sampleapp's wjtest.toml changed it "
                    "(removes uv). Building a new one in its place"]
    said.clear()
    vmenvs.warn_replaced(vmenvs.Named("x", M, env="other", request=REQ), g, layout, tools_key(layout))
    assert said == []                                                               # nothing built for it before


def test_a_rebuild_puts_the_layer_in_place_of_the_old_one_with_its_names_and_aliases(layout, monkeypatch):
    old = "tools-00000000-0000000000aa"
    made(layout, old, tools=REQ, envs=["app"], env_projects={"app": "sampleapp"})
    aliases.set_alias("app", f"layer:{M}/{old}")
    monkeypatch.setattr(layers, "users", lambda *a: {})
    now = tools_key(layout)

    def build(proj, g, lo, **k):
        made(lo, now, tools=REQ)
        return now
    monkeypatch.setattr(prepare, "ensure", build)
    assert vmenvs.rebuild(layout, M, old) == now
    lay = layers.layer_at(layout, M, now)
    assert lay.meta["envs"] == ["app"] and lay.meta["env_projects"] == {"app": "sampleapp"}
    assert aliases.layer_aliases()["app"] == f"layer:{M}/{now}"                     # the alias followed it
    assert layers.layer_at(layout, M, old) is None                                  # nothing used the old one


def test_a_project_environment_records_its_project(layout):
    app = project.Project(layout.root / "app", {"project": {"name": "sampleapp"}, "envs": {"app": REQ}})
    n = vmenvs.parse(f"app@vm:{M}", layout, app)
    assert n.project == "sampleapp"
    envs.set_user_env("mine", REQ)
    assert vmenvs.parse(f"mine@vm:{M}", layout, app).project == ""                # config.toml's


def test_a_machine_named_by_the_nodes_alias_goes_by_its_own_name(monkeypatch, tmp_path):
    from wjtest import config
    from wjtest.sharing import nodes
    from wjtest.catalog import vmenvs
    monkeypatch.setattr(nodes, "split", lambda ref, layout: ("mac1", ref.split("/", 1)[1]))
    monkeypatch.setattr(nodes, "need", lambda node, layout: None)

    class C:
        def ensure(self):
            return self

        def request(self, method, path, body=None, timeout=None):
            assert path == "/nodes/mac1/machines/mac15"          # the node resolves its alias
            return {"name": "macos-15", "settings": {"GUEST_OS": "macos"}}
    n = vmenvs.Named(named="c-cmake@mac1/mac15", machine="mac15", node="mac1", env="c-cmake")
    g = vmenvs.load(n, config.Layout(tmp_path), C())
    assert g.name == "macos-15" and n.machine == "macos-15" and n.ref == "mac1/macos-15"


# ---- built-in environments (recipes/envs.toml) -----------------------------------------------

def test_builtin_environments_are_valid():
    """Each of recipes/envs.toml's: known toolsets that can be together, and somewhere to go."""
    import tomllib
    table = tomllib.loads(envs.BUILTIN_ENVS.read_text())
    assert table
    for name, e in table.items():
        envs.normalize_request({"toolsets": e["toolsets"], "packages": e.get("packages", [])})
        assert e.get("description"), name
        assert any(not toolsets.why_not_together(e["toolsets"], f)
                   for f in ("apt", "dnf", "zypper", "pacman", "apk", "windows", "macos")), name


def test_builtin_environment_put_and_taken_off(monkeypatch):
    monkeypatch.setattr(envs, "_builtin", {"rust": {"description": "Rust", "toolsets": ["git", "rust"], "packages": []},
                                           "c-cmake": {"description": "C", "toolsets": ["c", "cmake"], "packages": []}})
    assert envs.user_envs()["rust"]["builtin"] is True
    assert envs.place("rust", "vm:debian-xfce") == "vm:debian-xfce"
    assert envs.place("rust", "vm:windows11") == "vm:windows11"
    # Only where it's put is this computer's.
    assert config.settings("envs")["rust"] == {"on": ["vm:debian-xfce", "vm:windows11"]}
    assert envs.user_envs()["rust"]["toolsets"] == ["git", "rust"]
    # Refused where its tools can't be had: the C compiler isn't Windows'.
    with pytest.raises(ui.Fatal, match="can't go on windows11"):
        envs.place("c-cmake", "vm:windows11")
    assert "c-cmake" not in (config.settings("envs") or {})
    envs.unplace("rust", "vm:debian-xfce")
    envs.unplace("rust", "vm:windows11")
    assert "rust" not in (config.settings("envs") or {})
    assert [e["name"] for e in envs.list_envs() if e["builtin"]] == ["c-cmake", "rust"]


def test_builtin_environment_not_changed_renamed_or_removed(monkeypatch):
    monkeypatch.setattr(envs, "_builtin", {"rust": {"description": "Rust", "toolsets": ["git", "rust"], "packages": []}})
    with pytest.raises(ui.Fatal, match="built-in"):
        envs.set_user_env("rust", {"toolsets": ["go"]})
    envs.set_user_env("mine", {"toolsets": ["go"]})
    with pytest.raises(ui.Fatal, match="built-in"):
        envs.rename_env("mine", "rust")
    with pytest.raises(ui.Fatal, match="built in"):
        envs.rename_env("rust", "other")
    with pytest.raises(ui.Fatal, match="built in"):
        envs.remove_user_env("rust")


def test_the_targets_table_lines_up(capsys):
    rows = [{"kind": "container", "name": "a@debian-13-xfce", "state": "to build", "on": "wjtest-tools:1", "detail": ""},
            {"kind": "machine", "name": "a@ubuntu-24.04+gnome+x11", "state": "missing", "on": "-", "detail": "no machine here fits"},
            {"kind": "machine", "name": "w", "state": "ready", "on": "windows-11", "detail": "its layer is built"}]
    machinecmds.print_targets(rows)
    lines = capsys.readouterr().out.splitlines()
    assert lines[0].startswith("Containers") and lines[3].startswith("Machines") and lines[2] == ""
    states = {ln.index(r["state"]) for ln, r in zip([lines[1], lines[4], lines[5]], rows, strict=True)}
    col = states.pop() + len("to build")                            # after the widest state
    ons = {ln.index(r["on"], col) for ln, r in zip([lines[4], lines[5]], rows[1:], strict=True)}
    states.add(col)
    assert len(states) == 1 and len(ons) == 1                      # one column each, both sections
    assert lines[5].endswith("its layer is built")


def test_a_merge_that_rebuilds_a_built_environment_says_so(layout):
    """a+b on a machine where a has a layer of its own: a new layer with both, a's tools built
    again (about as long as a's took), and the stack (b@a) that builds only b's on a's layer."""
    envs.set_user_env("big", REQ)
    envs.set_user_env("small", {"toolsets": ["ninja"], "packages": []})
    made(layout, "tools-aaaaaaaa-aaaaaaaaaaaa", envs=["big"], minutes=21.5)
    n = vmenvs.parse(f"big+small@vm:{M}", layout)
    note = vmenvs.merged_note(n, layout)
    assert "a new layer with all of their tools" in note and "about 21.5 min" in note
    assert note.endswith(f"stack them: small@big@vm:{M}")
    stacked = vmenvs.parse(f"small@big@vm:{M}", layout)
    assert [lv["names"] for lv in stacked.levels] == [["big"], ["small"]]        # big's layer at the bottom
    assert vmenvs.merged_note(stacked, layout) == ""
    assert vmenvs.merged_note(vmenvs.parse(f"big@vm:{M}", layout), layout) == ""
    envs.set_user_env("other", {"toolsets": ["go"], "packages": []})
    assert vmenvs.merged_note(vmenvs.parse(f"small+other@vm:{M}", layout), layout) == ""   # neither built
