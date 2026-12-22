"""What must not be lost: container layers in use, their record, aliases and settings; and what
must end or stay small (jobs, uploads, /status). Docker's answers are faked, but for drop_tag's."""

import asyncio
import json
import shutil
import subprocess
import sys
import time
import types

import pytest

from wjtest.catalog import aliases
from wjtest import config
from wjtest.containers import envs
from wjtest import toolsets, ui
from wjtest.desktop import widgetmodel
from wjtest.daemon import jobs, server, status
from wjtest.providers import container as cp
from wjtest.run import env as runenv
from wjtest.run import source

K, K2 = "a" * 16, "c" * 16
IMG, IMG2, TW = "sha256:" + "b" * 64, "sha256:" + "d" * 64, "sha256:" + "e" * 64
SETUP = "sha256:" + "5" * 64
T = "debian-13-xfce"


def rec(k, image, **kw):
    with envs.layers_db(write=True) as d:
        d["layers"][k] = {"key": k, "target": T, "image": image, "images": [image], "parent": SETUP, "refs": {}, **kw}


class FakeDocker:
    """rmi, tag and inspect over {image id: set of tags}; ids in `held` can't be removed."""

    def __init__(self, images, held=()):
        self.images, self.held = images, set(held)

    def run(self, cmd, **kw):
        out = types.SimpleNamespace(returncode=0, stdout="", stderr="")
        verb = cmd[1]
        find = next((i for i, tags in self.images.items() if cmd[-1] == i or cmd[-1] in tags), None)
        if verb == "image":
            out.returncode, out.stdout = (0, " ".join(sorted(self.images[find]))) if find else (1, "")
        elif verb == "tag":
            self.images[cmd[2]].add(cmd[3])
        elif verb == "rmi":
            if not find:
                out.returncode, out.stderr = 1, "No such image"
            elif cmd[-1] != find and len(self.images[find]) > 1:
                self.images[find].discard(cmd[-1])
            elif find in self.held:
                out.returncode, out.stderr = 1, "conflict: a container is using it"
            else:
                del self.images[find]
        return out


# ---- 1, 11: the parent's temporary tag ------------------------------------------------------

def test_dropping_a_tag_never_uses_rmi_on_the_image(monkeypatch):
    calls = []

    def run(cmd, **kw):
        calls.append(cmd[1])
        return types.SimpleNamespace(returncode=1 if cmd[1] == "import" else 0)
    monkeypatch.setattr(envs.subprocess, "run", run)
    envs.drop_tag("docker", "x:y")
    assert calls == ["import"]              # it couldn't be moved off: left, rather than risk the image


def _docker_ready():
    return shutil.which("docker") and subprocess.run(["docker", "info"], capture_output=True).returncode == 0


@pytest.mark.skipif(not _docker_ready(), reason="needs Docker")
def test_dropping_an_images_only_tag_keeps_the_image():
    import os
    tag = f"wjtest-pytest:{os.getpid()}"
    made = subprocess.run(["docker", "import", "-c", f"LABEL p={tag}", "-", tag], input=b"\0" * 10240, capture_output=True, text=False)
    image = made.stdout.decode().strip()
    try:
        envs.drop_tag("docker", tag)
        tags = subprocess.run(["docker", "image", "inspect", "-f", "{{.RepoTags}}", image], capture_output=True, text=True)
        assert tags.returncode == 0 and tags.stdout.strip() == "[]"
        assert subprocess.run(["docker", "image", "inspect", tag], capture_output=True).returncode != 0
    finally:
        subprocess.run(["docker", "rmi", "-f", image], capture_output=True)


def test_each_build_has_a_parent_tag_of_its_own(monkeypatch):
    tags = []

    def run(cmd, **kw):
        if cmd[1] == "tag":
            tags.append(cmd[3])
        return types.SimpleNamespace(returncode=1 if cmd[1] == "build" else 0, stdout="", stderr="")
    monkeypatch.setattr(envs.subprocess, "run", run)
    monkeypatch.setattr(cp, "image_id", lambda e, ref: SETUP if ref == SETUP else "")
    for _ in range(2):
        with pytest.raises(ui.Fatal, match="failed"):
            envs.ensure("docker", SETUP, T, {"toolsets": ["git"]})
    assert len(set(tags)) == 2


# ---- 2: what uses a layer -------------------------------------------------------------------

def test_a_layer_is_in_use_by_its_key_and_by_its_image():
    rec(K, IMG)
    aliases.set_layer_alias("mine", "image:" + "b" * 12)
    envs.touch(K, "project", "app")
    assert {u["name"] for u in envs.refs(K)} == {u["name"] for u in envs.refs(IMG)} == {"mine", "app"}
    # The alias naming its image keeps it; the project doesn't (its next run builds its image again).
    assert {u["name"]: u["blocks"] for u in envs.refs(K)} == {"mine": True, "app": False}
    with pytest.raises(ui.Fatal, match="kept by alias mine"):
        envs.remove_image("docker", IMG)


def test_what_is_built_again_doesnt_keep_a_layer(monkeypatch):
    """Runs, projects and environments are said when a layer goes, and don't keep it: a run keeps
    its results, the others are built again. A container saved on it, or made from it, does."""
    rec(K, IMG)
    envs.touch(K, "run", "r-1")
    envs.touch(K, "project", "app")
    assert envs.blocking(envs.refs(K)) == []
    fake = FakeDocker({IMG: {envs.tag(K)}})
    monkeypatch.setattr(envs.subprocess, "run", fake.run)
    monkeypatch.setattr(envs, "containers_on", lambda e, imgs: ["app-1"] if IMG in imgs else [])
    with pytest.raises(ui.Fatal, match="container app-1 was made from it"):
        envs.remove("docker", K)
    monkeypatch.setattr(envs, "containers_on", lambda e, imgs: [])
    assert envs.remove("docker", K) == [IMG] and envs.record(K) is None


def test_a_saved_container_keeps_what_its_on():
    rec(K, IMG)
    with envs.layers_db(write=True) as d:
        d["tweaks"]["sha256:" + "7" * 64] = {"parent": IMG, "name": "by hand"}
    assert [(u["kind"], u["blocks"]) for u in envs.refs(K)] == [("tweak", True)]
    with pytest.raises(ui.Fatal, match="kept by tweak by hand"):
        envs.remove("docker", K)


def test_an_environments_layer_is_in_use(monkeypatch):
    monkeypatch.setattr(envs.util, "engine", lambda: "docker")
    monkeypatch.setattr(cp, "image_id", lambda e, ref: SETUP)
    envs.set_user_env("qt", {"toolsets": ["git"], "packages": []})
    aliases.set_layer_alias("qt", f"env:qt@{T}")
    now = envs.names_now()[0]["key"]
    rec(K, IMG, request={"toolsets": ["git"], "packages": []})
    assert [u["name"] for u in envs.refs(K)] == ["qt"]          # the one it has, until it's built again
    rec(now, IMG2, request={"toolsets": ["git"], "packages": []})
    assert [u["name"] for u in envs.refs(now)] == ["qt"]
    assert envs.refs(K) == []                                   # replaced: free to clean up


def test_a_layer_under_a_used_one_is_in_use():
    rec(K, IMG)
    rec(K2, IMG2, parent=IMG)
    assert envs.refs(K) == []
    with envs.layers_db(write=True) as d:
        d["tweaks"][TW] = {"image": TW, "parent": IMG2, "name": "saved", "target": T}
    aliases.set_layer_alias("s", f"image:{TW}")
    assert [(u["kind"], u["name"]) for u in envs.refs(K2)] == [("tweak", "saved")]
    assert [(u["kind"], u["name"]) for u in envs.refs(K)] == [("tools layer", K2)]


# ---- 5: the record --------------------------------------------------------------------------

def test_a_damaged_record_is_kept_and_put_back():
    rec(K, IMG)
    rec(K2, IMG2)                                     # the copy has what was there before this
    envs._db_path().write_text('{"layers": {"bro')
    envs.touch("x", "run", "r")
    assert K in envs.layers()
    kept = list(envs._db_path().parent.glob("layers.damaged-*.json"))
    assert len(kept) == 1 and kept[0].read_text() == '{"layers": {"bro'


def test_a_damaged_record_without_a_copy_is_still_kept():
    envs.layers()
    envs._db_path().write_text("[]")
    assert envs.layers() == {}
    assert len(list(envs._db_path().parent.glob("layers.damaged-*.json"))) == 1


# ---- 6: removing ----------------------------------------------------------------------------

def test_what_docker_keeps_stays_recorded_and_tagged(monkeypatch):
    rec(K, IMG)
    fd = FakeDocker({IMG: {envs.tag(K)}}, held=[IMG])
    monkeypatch.setattr(envs.subprocess, "run", fd.run)
    with pytest.raises(ui.Fatal, match="a container is using it"):
        envs.remove("docker", K)
    with pytest.raises(ui.Fatal, match="a container is using it"):
        envs.remove_image("docker", IMG)
    assert K in envs.layers() and fd.images == {IMG: {envs.tag(K)}}
    fd.held.clear()
    assert envs.remove("docker", K) == [IMG] and K not in envs.layers() and not fd.images


# ---- 7, 8: the key and the request ----------------------------------------------------------

def test_how_a_tool_is_installed_is_part_of_the_key(monkeypatch, tmp_path):
    cat = toolsets.catalog()
    monkeypatch.setattr(toolsets, "catalog", lambda: cat)
    seen = [envs.spec({"toolsets": ["uv"]}, "apt", "", "amd64")]
    for k, v in (("path", ["/elsewhere"]), ("check", "other"), ("env", {"A": "1"}), ("profile", "true")):
        monkeypatch.setitem(cat["uv"], k, v)
        seen.append(envs.spec({"toolsets": ["uv"]}, "apt", "", "amd64"))
    shutil.copytree(toolsets.SCRIPTS, tmp_path / "s")
    monkeypatch.setattr(toolsets, "SCRIPTS", tmp_path / "s")
    with open(tmp_path / "s" / "lib.sh", "a") as f:
        f.write("# changed\n")
    seen.append(envs.spec({"toolsets": ["uv"]}, "apt", "", "amd64"))
    keys = [envs.key(SETUP, s) for s in seen]
    assert len(set(keys)) == len(keys)


def test_a_string_isnt_a_list_of_packages():
    for bad in ({"packages": "jq"}, {"packages": {"apt": "jq"}}, {"toolsets": "git"}, {"packages": [1]}):
        with pytest.raises(ValueError, match="a list of names"):
            envs.spec(bad, "apt")
    for bad in ("jq", {"apt": "jq"}):
        with pytest.raises(ui.Fatal, match="a list of names"):
            runenv.packages_for(bad, "apt")
    assert runenv.packages_for({"apt": ["a"]}, "apt") == ["a"] and runenv.packages_for(None, "apt") == []


# ---- 9: saved layers ------------------------------------------------------------------------

def test_a_saved_layer_on_a_setup_is_shown_and_offered(monkeypatch):
    with envs.layers_db(write=True) as d:
        d["tweaks"][TW] = {"image": TW, "parent": SETUP, "name": "mine", "target": T}
        d["tweaks"][IMG2] = {"image": IMG2, "parent": IMG, "name": "on tools", "target": T}
    tools = {"Id": IMG, "Size": 1, "Config": {"Labels": {"wjtest.layer": "tools", "wjtest.key": K}}}
    monkeypatch.setattr(envs, "tools_images", lambda e: [tools, *({"Id": i, "Size": 5, "Config": {"Labels": {"wjtest.layer": "tweak"}}} for i in (TW, IMG2))])
    monkeypatch.setattr(cp, "engine_inspect", lambda e, ids: [{"RepoTags": [f"wjtest-{T}:latest"]}])
    got = envs.loose_tweaks("docker")
    assert [(x["name"], x["on"]) for x in got[T]] == [("mine", f"wjtest-{T}:latest")]
    monkeypatch.setattr(envs, "listing", lambda e: {})
    assert [x["full"] for x in envs.unreferenced("docker")] == [TW]
    aliases.set_layer_alias("keep", f"image:{TW}")
    assert envs.unreferenced("docker") == []


def test_a_saved_layer_starts_as_its_image_does():
    image = {"Entrypoint": ["sh", "/wjtest/session.sh"], "Cmd": None, "User": "", "WorkingDir": "", "Env": ["PATH=/a", "HOME=/root"],
             "Labels": {"wjtest.target": T}}
    ctr = {"Entrypoint": ["sleep"], "Env": ["PATH=/a", "HOME=/tmp/h", "WJTEST_THEME=dark", "MINE=1"],
           "Labels": {"wjtest.target": T, "wjtest.run": "r-1"}}
    assert envs.restore(image, ctr) == [
        'ENTRYPOINT ["sh", "/wjtest/session.sh"]', "CMD []", "USER root", "WORKDIR /", 'ENV HOME="/root"', 'ENV WJTEST_THEME=""',
        'LABEL wjtest.run=""', 'LABEL wjtest.layer="tweak"']
    assert 'ENV A="\\$x \\"q\\""' in envs.restore({"Env": ['A=$x "q"']}, {"Env": ["A=1"]})


@pytest.mark.skipif(not _docker_ready(), reason="needs Docker")
def test_a_container_really_saved(monkeypatch):
    import os
    name = f"wjtest-pytest-{os.getpid()}"
    do = lambda *a, **k: subprocess.run(["docker", *a], capture_output=True, **k)  # noqa: E731
    made = do("import", "-c", 'ENTRYPOINT ["sh","/wjtest/session.sh"]', "-c", "ENV HOME=/root", "-", f"{name}:p", input=b"\0" * 10240)
    parent = made.stdout.decode().strip()
    image = ""
    monkeypatch.setattr(envs, "target_of", lambda e, ref: T)
    monkeypatch.setattr(cp, "desktop_check", lambda *a: (True, "ok"))
    try:
        do("create", "--name", name, "--label", "wjtest.run=r-1", "-e", "HOME=/tmp/x", "--user", "1000:1000", "--entrypoint", "sleep", f"{name}:p", "9")
        image = envs.save_tweak("docker", name)["image"]
        cfg = json.loads(do("image", "inspect", "-f", "{{json .Config}}", image).stdout)
        assert cfg["Entrypoint"] == ["sh", "/wjtest/session.sh"] and not cfg.get("Cmd") and cfg["User"] == "root"
        assert "HOME=/root" in cfg["Env"] and cfg["Labels"] == {"wjtest.layer": "tweak", "wjtest.run": ""}
        assert envs.tweaks()[image]["parent"] == parent
    finally:
        do("rm", "-f", name)
        for x in filter(None, (image, parent)):
            do("rmi", "-f", x)


# ---- tools/check-toolsets --------------------------------------------------------------------

def test_check_toolsets_builds_the_tools(monkeypatch):
    import importlib.machinery
    import importlib.util
    from pathlib import Path
    path = str(Path(__file__).resolve().parents[1] / "tools" / "check-toolsets")
    spec = importlib.util.spec_from_loader("check_toolsets", importlib.machinery.SourceFileLoader("check_toolsets", path))
    mod = importlib.util.module_from_spec(spec)
    monkeypatch.setattr(sys, "dont_write_bytecode", True)
    spec.loader.exec_module(mod)
    seen = []

    def run(cmd, **kw):
        if cmd[1] == "build":
            seen.append((Path(cmd[-1]) / "Dockerfile").read_text())
            assert (Path(cmd[-1]) / "toolsets" / "lib.sh").is_file()
        return types.SimpleNamespace(returncode=0, stdout="", stderr="")
    monkeypatch.setattr(mod.subprocess, "run", run)
    assert mod.build("apt", "debian:13", ["cmake", "uv"])[2] == "ok"
    assert "cmake" in seen[0] and "uv --version" in seen[0] and "toolsets/lib.sh" in seen[0]


# ---- 10: aliases ----------------------------------------------------------------------------

def test_a_bad_new_alias_leaves_the_old_ones():
    aliases.set_layer_alias("old", f"image:{IMG}")
    aliases.set_alias("deb", T)
    for bad in ("not.ok", T):
        with pytest.raises(ui.Fatal):
            aliases.set_layer_for(f"image:{IMG}", ["fine", bad])
        with pytest.raises(ui.Fatal):
            aliases.set_for(T, ["fine", bad])
    assert list(aliases.layer_aliases()) == ["old"] and "deb" in aliases.of(T) and "fine" not in aliases.of(T)


# ---- 12: /status ----------------------------------------------------------------------------

def test_a_stuck_docker_doesnt_hold_up_status(monkeypatch, tmp_path):
    monkeypatch.setattr(status, "LIST_WAIT_S", 0.1)
    s = status.Status(types.SimpleNamespace(layout=config.Layout(tmp_path / "h")))
    s.last = {"t": time.time()}
    calls = []
    monkeypatch.setattr(s, "_list_containers", lambda: (calls.append(1), time.sleep(1)))

    async def go():
        t0 = time.time()
        await s.fresh()
        await s.fresh()
        return time.time() - t0
    assert asyncio.run(go()) < 0.9 and len(calls) == 1


# ---- the rest -------------------------------------------------------------------------------

def test_two_programs_changing_config_keep_both_changes():
    code = ("import sys\nfrom wjtest import config\nfrom wjtest.desktop import widgetmodel\n"
            "for i in range(15):\n"
            "    (widgetmodel.save_setting(f'k{i}', i) if sys.argv[1] == 'w' else config.set_setting(sys.argv[1], f'k{i}', str(i)))\n")
    ps = [subprocess.Popen([sys.executable, "-c", code, who]) for who in ("one", "two", "w")]
    assert [p.wait(60) for p in ps] == [0, 0, 0]
    assert [len(config.settings(t)) for t in ("one", "two", "widget")] == [15, 15, 15]
    assert widgetmodel.config_dir() == config.config_dir()


def test_a_job_that_ignores_being_asked_to_stop_is_made_to(tmp_path, monkeypatch):
    class Store:
        def __init__(self):
            self.j = {}

        def save_job(self, j):
            self.j[j["id"]] = j

        def job(self, i):
            return self.j.get(i)
    stubborn = [sys.executable, "-c", "import signal,time\nsignal.signal(signal.SIGINT, signal.SIG_IGN)\n"
                "signal.signal(signal.SIGTERM, signal.SIG_IGN)\nprint('on', flush=True)\ntime.sleep(60)"]

    async def go():
        j = jobs.Jobs(Store(), tmp_path / "logs", lambda *a: None, command=lambda argv: list(stubborn))
        loop = asyncio.get_running_loop()
        later = loop.call_later
        monkeypatch.setattr(loop, "call_later", lambda s, *a, **k: later(0.2 if s == 10 else s, *a, **k))
        job = j.submit(["x"], cwd=str(tmp_path), env={}, title="x", user="u")
        while b"on" not in j.log_path(job["id"]).read_bytes():
            await asyncio.sleep(0.05)
        task = j.tasks[job["id"]]
        j.cancel(job["id"])
        await asyncio.wait_for(task, 5)
        return j.get(job["id"])["state"]
    assert asyncio.run(go()) == "cancelled"


def test_uploads_together_have_a_limit(tmp_path, monkeypatch):
    d = server.Daemon(config.Layout(tmp_path / "home"), capacity_mb=1000, ui_port=0)
    from wjtest.daemon import transfers        # uploads_room's module (split out of server.py)
    monkeypatch.setattr(transfers, "node_config", lambda: {"start_uploads_total_mb": 1})
    (d.uploads_dir() / "u-1").mkdir(parents=True)
    (d.uploads_dir() / "u-1" / "f").write_bytes(b"x" * 700_000)
    d.uploads_room(100_000)
    with pytest.raises(server.Refused, match="add up to more than 1 MB"):
        d.uploads_room(400_000)
    monkeypatch.setattr(server.shutil, "disk_usage", lambda p: types.SimpleNamespace(free=1 << 20))
    with pytest.raises(server.Refused, match="disk"):
        d.uploads_room(0)


def test_a_git_address_is_never_an_option(tmp_path):
    for spec in ("--upload-pack=x", "https://h/r.git#--orphan"):
        with pytest.raises(ui.Fatal, match="not a repository"):
            source.from_git(config.Layout(tmp_path / "h"), spec, tmp_path / "w", [])


# ---- environments ---------------------------------------------------------------------------

def test_an_environment_listed_changed_and_removed():
    f = config.config_dir() / "config.toml"
    f.write_text('# mine\n[node]\nname = "n"\n\n[envs.orphan]\ntoolsets = ["git"]\npackages = [\n  "jq",\n]\n\n# about aliases\n[aliases]\nw = "x"\n')
    envs.set_user_env("qt", {"toolsets": ["git"], "packages": ["jq"]})
    aliases.set_layer_alias("qt", f"env:qt@{T}")
    with pytest.raises(ui.Fatal, match="gone-image"):
        aliases.set_layer_alias("qt2", "env:qt@gone-image")
    got = {x["name"]: x for x in envs.list_envs()}
    assert got["orphan"]["on"] == [] and [(x["target"], x["alias"]) for x in got["qt"]["on"]] == [(T, "qt")]
    assert envs.remove_user_env("qt") == ["qt"] and not aliases.layer_aliases()
    assert envs.remove_user_env("orphan") == []
    assert envs.user_envs() == {}
    text = f.read_text()
    assert "# mine" in text and "# about aliases" in text and 'w = "x"' in text and "envs" not in text
    with pytest.raises(ui.Fatal):
        envs.remove_user_env("qt")


def test_a_handwritten_environment_can_be_changed():
    (config.config_dir() / "config.toml").write_text('[envs.a]\ntoolsets = [\n  "git",\n]\n')
    envs.set_user_env("a", {"toolsets": ["cmake"], "packages": {"apt": ["jq"]}})
    assert envs.user_envs()["a"] == {"toolsets": ["cmake"], "packages": {"apt": ["jq"]}}
    (config.config_dir() / "config.toml").write_text('[envs]\nb = { toolsets = ["git"] }\n')
    envs.set_user_env("b", {"toolsets": ["cmake"]})
    assert envs.user_envs()["b"]["toolsets"] == ["cmake"]
    with pytest.raises(ValueError):
        envs.set_user_env("b", {"toolsets": ["nope"]})
    assert envs.user_envs()["b"]["toolsets"] == ["cmake"]


def test_environments_over_the_api(tmp_path):
    from test_daemon import client_for

    async def go():
        d = server.Daemon(config.Layout(tmp_path / "home"), capacity_mb=1000, ui_port=0)
        c, h = await client_for(d)
        try:
            r = await c.put("/api/v1/envs/qt", headers=h, json={"toolsets": ["git"], "packages": ["jq"]})
            assert r.status == 200, await r.text()
            assert [x["name"] for x in await (await c.get("/api/v1/envs", headers=h)).json()] == ["qt"]
            for bad in ({"packages": "jq"}, {"packages": ["a b"]}, {"toolsets": ["nope"]}):
                assert (await c.put("/api/v1/envs/qt", headers=h, json=bad)).status == 409
            assert (await c.delete("/api/v1/envs/qt", headers=h)).status == 200
            assert (await c.delete("/api/v1/envs/qt", headers=h)).status == 409
        finally:
            await c.close()
    asyncio.run(go())


def test_wjtest_env(capsys):
    from wjtest.cli import layercmds
    layercmds.env(["set", "qt", "git", "--packages", "jq", "--on", T])
    assert aliases.layer_aliases() == {} and envs.placed() == [("qt", T)]        # no alias unless one is given
    layercmds.env(["list"])
    assert f"on {T}, not built" in capsys.readouterr().out
    layercmds.env(["on", "qt", "fedora-45-xfce"])
    layercmds.env(["off", "qt", T])
    assert envs.placed() == [("qt", "fedora-45-xfce")]
    layercmds.env(["rm", "qt"])
    assert envs.user_envs() == {} and json.dumps(aliases.layer_aliases()) == "{}"


def test_an_environment_has_one_alias_in_each_place():
    envs.set_user_env("qt", {"toolsets": ["git"]})
    envs.place("qt", T)
    assert aliases.layer_aliases() == {}                                  # none until one is given
    aliases.name_env("a", f"env:qt@{T}")
    aliases.name_env("b", f"env:qt@{T}")
    assert aliases.layer_aliases() == {"b": f"env:qt@{T}"}
    aliases.name_env("", f"env:qt@{T}")
    assert aliases.layer_aliases() == {} and envs.placed() == [("qt", T)]


def test_an_alias_moves_and_says_from_where():
    envs.set_user_env("qt", {"toolsets": ["git"]})
    envs.set_user_env("cc", {"toolsets": ["c"]})
    for n in ("qt", "cc"):
        envs.place(n, T)
    assert aliases.name_env("deb", f"env:qt@{T}") == ""
    assert aliases.name_env("deb", f"env:cc@{T}") == f"qt on {T}"
    assert aliases.name_env("deb", f"env:cc@{T}") == ""                    # the same again: nothing moved
    assert aliases.layer_aliases() == {"deb": f"env:cc@{T}"}
    for bad in (T, "no.dots"):
        with pytest.raises(ui.Fatal):
            aliases.name_env(bad, f"env:cc@{T}")
    with pytest.raises(ui.Fatal):
        aliases.name_env("x", f"layer:{K}")
    assert aliases.layer_aliases() == {"deb": f"env:cc@{T}"}


def test_an_environment_renamed_everywhere(monkeypatch):
    envs.set_user_env("long-name", {"toolsets": ["git"], "packages": {"apt": ["jq"]}})
    aliases.name_env("deb", f"env:long-name@{T}")
    aliases.name_env("fed", "env:long-name@fedora-45-xfce")
    rec(K, IMG, envs=["long-name"])
    envs.set_user_env("there", {"toolsets": ["c"]})
    for bad in ("there", "no.dots"):
        with pytest.raises(ui.Fatal):
            envs.rename_env("long-name", bad)
    envs.rename_env("long-name", "short")
    assert envs.user_envs()["short"] == {"toolsets": ["git"], "packages": {"apt": ["jq"]}, "on": [T, "fedora-45-xfce"]}
    assert "long-name" not in envs.user_envs()
    assert aliases.layer_aliases() == {"deb": f"env:short@{T}", "fed": "env:short@fedora-45-xfce"}
    assert envs.layers()[K]["envs"] == ["short"]


# ---- an environment's row -------------------------------------------------------------------

def put(monkeypatch, *names, tools=("git",)):
    monkeypatch.setattr(envs.util, "engine", lambda: "docker")
    monkeypatch.setattr(cp, "image_id", lambda e, ref: SETUP)
    for n in names:
        envs.set_user_env(n, {"toolsets": list(tools)})
        envs.place(n, T)
    return envs.names_now()[0]["key"]


def listed(*recs):
    return {T: [{"key": k, "full": i, "current": True, "target": T, "envs": e, "built": b} for k, i, e, b in recs]}


def row(rows, env="qt"):
    r = next(x for x in envs.env_rows(rows, "docker")[T] if x["env"] == env)
    return r["state"], r["why"], r["id"]


def test_a_row_says_not_built_built_or_out_of_date(monkeypatch):
    now = put(monkeypatch, "qt")
    assert row({}) == ("none", "", "")
    rec(now, IMG, envs=["qt"], request={"toolsets": ["git"], "packages": []})
    rows = listed((now, IMG, ["qt"], 1))
    assert row(rows) == ("built", "", IMG)
    envs.set_user_env("qt", {"toolsets": ["c"]})
    assert row(rows) == ("old", "its tools changed", IMG)
    envs.set_user_env("qt", {"toolsets": ["git"]})
    monkeypatch.setattr(cp, "image_id", lambda e, ref: "sha256:" + "9" * 64)
    assert row(rows) == ("old", "the setup under it was rebuilt", IMG)
    monkeypatch.setattr(cp, "image_id", lambda e, ref: SETUP)
    monkeypatch.setattr(envs, "key", lambda *a: "f" * 16)
    assert row(rows) == ("old", "wjtest installs its tools another way now", IMG)


def test_deleting_an_image_leaves_the_row(monkeypatch):
    now = put(monkeypatch, "qt")
    rec(now, IMG, envs=["qt"], request={"toolsets": ["git"], "packages": []})
    envs.touch(now, "project", "app")                                     # builds it again: not in the way
    monkeypatch.setattr(envs, "listing", lambda e: listed((now, IMG, ["qt"], 1)) if now in envs.layers() else {})
    fd = FakeDocker({IMG: {envs.tag(now)}})
    monkeypatch.setattr(envs.subprocess, "run", fd.run)
    assert envs.delete_image("docker", "qt", T) == [IMG] and not fd.images
    assert envs.placed() == [("qt", T)] and row({}) == ("none", "", "")


def test_a_shared_image_stays_while_another_row_needs_it(monkeypatch):
    now = put(monkeypatch, "qt", "same")
    rec(now, IMG, envs=["qt", "same"], request={"toolsets": ["git"], "packages": []})
    monkeypatch.setattr(envs, "listing", lambda e: listed((now, IMG, ["qt", "same"], 1)))
    with pytest.raises(ui.Fatal, match="also used by environment same"):
        envs.delete_image("docker", "qt", T)
    envs.unplace("same", T)
    monkeypatch.setattr(envs.subprocess, "run", FakeDocker({IMG: {envs.tag(now)}}).run)
    assert envs.delete_image("docker", "qt", T) == [IMG]


def test_building_keeps_what_was_there_beside_it(monkeypatch):
    """An environment built again (its definition changed): its older layers there stay, said to
    be older (changed_since's replaced), until they're removed; only this layer's own older images
    (Get newer packages) go."""
    now = put(monkeypatch, "qt")
    old_img = "sha256:" + "8" * 64
    rec(now, IMG2, envs=["qt"], images=[old_img, IMG2], request={"toolsets": ["git"], "packages": []})
    rec(K, IMG, envs=["qt"], request={"toolsets": ["c"], "packages": []})
    fd = FakeDocker({IMG: {envs.tag(K)}, IMG2: {envs.tag(now)}, old_img: set()})
    monkeypatch.setattr(envs.subprocess, "run", fd.run)
    envs.drop_older_images("docker", now)
    assert set(envs.layers()) == {now, K} and IMG in fd.images and old_img not in fd.images
    have = {"qt": {"toolsets": ["git"]}}
    older = envs.changed_since(envs.record(K), have, [(["qt"], {"toolsets": ["git"], "packages": []})])
    assert older == [{"name": "qt", "added": ["git"], "removed": ["c"], "vcpkg": False, "replaced": True}]
    assert envs.changed_since(envs.record(K), have, [])[0]["replaced"] is False


def test_removing_an_image_takes_its_environments_along(monkeypatch):
    now = put(monkeypatch, "qt", "same")
    envs.place("qt", "fedora-45-xfce")
    aliases.name_env("deb", f"env:qt@{T}")
    rec(now, IMG, envs=["qt"], request={"toolsets": ["git"], "packages": []})
    envs.touch(now, "run", "r-1")
    fd = FakeDocker({IMG: {envs.tag(now)}})
    monkeypatch.setattr(envs.subprocess, "run", fd.run)
    assert envs.clear_target("docker", T) == 0
    assert not fd.images and envs.layers() == {} and aliases.layer_aliases() == {}
    assert envs.placed() == [("qt", "fedora-45-xfce")] and set(envs.user_envs()) == {"qt", "same"}


def test_removing_an_image_keeps_whats_saved_by_hand(monkeypatch):
    now = put(monkeypatch, "qt")
    rec(now, IMG, envs=["qt"], request={"toolsets": ["git"], "packages": []})
    with envs.layers_db(write=True) as d:
        d["tweaks"][TW] = {"image": TW, "parent": IMG, "name": "mine", "target": T}
    aliases.set_layer_alias("keep", f"image:{TW}")
    fd = FakeDocker({IMG: {envs.tag(now)}})
    monkeypatch.setattr(envs.subprocess, "run", fd.run)
    assert envs.clear_target("docker", T) == 1 and IMG in fd.images and envs.placed() == []


def test_rows_over_the_api(tmp_path, monkeypatch):
    from test_daemon import client_for
    monkeypatch.setattr(envs.util, "engine", lambda: "")

    async def go():
        d = server.Daemon(config.Layout(tmp_path / "home"), capacity_mb=1000, ui_port=0)
        c, h = await client_for(d)
        try:
            await c.put("/api/v1/envs/qt", headers=h, json={"toolsets": ["git"]})
            assert (await c.post("/api/v1/envs/qt/places", headers=h, json={"target": "nothing"})).status == 409
            r = await c.post("/api/v1/envs/qt/places", headers=h, json={"target": T})
            assert r.status == 200, await r.text()
            r = await c.post("/api/v1/names", headers=h, json={"name": "deb", "value": f"env:qt@{T}"})
            assert (await r.json())["moved"] == ""
            await c.put("/api/v1/envs/qt", headers=h, json={"toolsets": ["c"]})
            assert envs.placed() == [("qt", T)]                           # an edit leaves it where it is
            r = await c.delete(f"/api/v1/envs/qt/places?target={T}", headers=h)
            assert r.status == 200 and envs.placed() == [] and aliases.layer_aliases() == {}
        finally:
            await c.close()
    asyncio.run(go())


def test_a_layer_keeps_which_environment_it_was_built_for(monkeypatch):
    envs.set_user_env("qt", {"toolsets": ["git"]})
    aliases.name_env("deb", f"env:qt@{T}")
    monkeypatch.setattr(envs.util, "need_engine", lambda: "docker")
    monkeypatch.setattr(cp, "image_id", lambda e, ref: SETUP)
    monkeypatch.setattr(envs, "check_protocol", lambda *a: None)
    monkeypatch.setattr(envs, "chain", lambda *a: [])
    rec(K, IMG)
    monkeypatch.setattr(envs, "ensure", lambda *a, **k: dict(envs.layers()[K]))
    monkeypatch.setattr(envs, "drop_older_images", lambda *a: None)
    envs.build(envs.resolve("deb"))
    assert envs.layers()[K]["envs"] == ["qt"]


def test_clean_up_offers_what_no_run_would_use_again(monkeypatch):
    """A run keeps a layer for reuse only while a run could use it: not one no environment makes
    now (left over), an older one, or one on an old setup."""
    run = [{"kind": "run", "name": "r-1", "blocks": False}]
    row = lambda key, **kw: {"key": key, "id": key[:12], "full": "sha256:" + key, "toolsets": ["git"], "size": 1,  # noqa: E731
                             "created": "", "users": run, "tweaks": [], "current": True, "envs": [], "current_for": [], **kw}
    monkeypatch.setattr(envs, "listing", lambda e: {T: [row("a" * 16), row("b" * 16, envs=["gone"]), row("c" * 16, current=False),
                                                        row("d" * 16, on_old_setup=True), row("e" * 16, envs=["qt"], current_for=["qt"])]})
    monkeypatch.setattr(envs, "loose_tweaks", lambda e: {})
    assert [x["key"][0] for x in envs.unreferenced("docker")] == ["b", "c", "d"]


class _JobStore:
    def __init__(self):
        self.j = {}

    def save_job(self, j):
        self.j[j["id"]] = dict(j)

    def job(self, i):
        return self.j.get(i)


def test_a_job_cancelled_while_its_process_starts_is_stopped(tmp_path, monkeypatch):
    """cancel() while the process is being made: no task cancelled under it, no orphan left."""
    sleeper = [sys.executable, "-c", "import signal, time\nsignal.signal(signal.SIGINT, signal.SIG_DFL)      # ignored in a shell's background job\n"
               "print('up', flush=True)\ntime.sleep(60)"]

    async def go():
        j = jobs.Jobs(_JobStore(), tmp_path / "logs", lambda *a: None, command=lambda argv: list(sleeper))
        real = asyncio.create_subprocess_exec
        starting = asyncio.Event()
        made = []

        async def slow(*a, **k):
            made.append(await real(*a, **k))       # the process exists...
            starting.set()
            await asyncio.sleep(0.3)               # ...before _run has it: the window cancel() lands in
            return made[0]
        monkeypatch.setattr(jobs.asyncio, "create_subprocess_exec", slow)
        job = j.submit(["x"], cwd=str(tmp_path), env={}, title="x", user="u")
        task = j.tasks[job["id"]]
        await starting.wait()
        assert j.get(job["id"])["state"] == "running" and job["id"] not in j.procs
        assert j.cancel(job["id"])
        await asyncio.wait_for(task, 10)
        await asyncio.wait_for(made[0].wait(), 5)  # the process was interrupted, not left running
        return j.get(job["id"])["state"]
    assert asyncio.run(go()) == "cancelled"


def test_a_watcher_joining_a_quiet_job_sees_what_it_wrote(tmp_path):
    quiet = [sys.executable, "-c", "import time\nprint('first', flush=True)\ntime.sleep(1)\nprint('second', flush=True)"]

    async def go():
        j = jobs.Jobs(_JobStore(), tmp_path / "logs", lambda *a: None, command=lambda argv: list(quiet))
        job = j.submit(["x"], cwd=str(tmp_path), env={}, title="x", user="u")
        for _ in range(100):                       # on disk soon after, though nothing more came
            if b"first" in j.log_path(job["id"]).read_bytes():
                break
            await asyncio.sleep(0.05)
        else:
            raise AssertionError("never written")
        got = b"".join([c async for c in j.follow(job["id"])])
        assert got.replace(b"\r\n", b"\n") == b"first\nsecond\n"
    asyncio.run(go())


def test_a_watcher_that_falls_behind_is_let_go(tmp_path, monkeypatch):
    monkeypatch.setattr(jobs, "FOLLOW_QUEUE", 2)
    j = jobs.Jobs(_JobStore(), tmp_path / "logs", lambda *a: None)
    q = asyncio.Queue(maxsize=2)
    j.listeners["j-1"] = [q]
    for piece in (b"a", b"b", b"c"):
        j._tell("j-1", q, piece)
    assert not j.listeners["j-1"]
    assert b"faster than this was read" in q.get_nowait() and q.get_nowait() is None
