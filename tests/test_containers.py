"""Containers' project images: which packages, the key, the
generated Dockerfile. Building them for real: wjtest test in a project."""

from __future__ import annotations

import os
import subprocess

import pytest

from wjtest import project, ui
from wjtest.providers import container

from test_daemon import daemon  # noqa: F401,E402 (fixture)


def make(tmp_path, toml: str):
    root = tmp_path / "proj"
    (root / "wjtest/prepare").mkdir(parents=True)
    (root / "wjtest/prepare/linux.sh").write_text("echo vm\n")
    (root / "wjtest/prepare/container.sh").write_text("echo container\n")
    (root / "wjtest.toml").write_text('[project]\nname = "Demo App"\n' + toml)
    return project.find(root)


LINUX = ('[prepare.linux]\nscript = "wjtest/prepare/linux.sh"\n'
         '[prepare.linux.packages]\napt = ["cmake", "qt6-base-dev"]\ndnf = ["cmake"]\n"ubuntu-24.04" = ["cmake", "qt6-base-dev", "x"]\n')


@pytest.fixture
def fake_engine(monkeypatch):
    """`image inspect` answers with an id per image in `ids` (missing: not built)."""
    ids = {"wjtest-debian-13-xfce": "sha256:aaa", "wjtest-ubuntu-24.04-cinnamon": "sha256:bbb"}
    real = subprocess.run

    def run(cmd, *a, **k):
        if cmd[:3] == ["docker", "image", "inspect"]:
            ref = cmd[-1]
            return subprocess.CompletedProcess(cmd, 0 if ref in ids else 1, stdout=ids.get(ref, "") + "\n", stderr="")
        return real(cmd, *a, **k)
    monkeypatch.setattr(container.subprocess, "run", run)
    return ids


def test_packages_come_from_prepare_linux_by_distribution(tmp_path):
    p = make(tmp_path, LINUX)
    assert container.project_packages(p, "debian-13-xfce") == ["cmake", "qt6-base-dev"]          # debian-13: apt
    assert container.project_packages(p, "ubuntu-24.04-cinnamon") == ["cmake", "qt6-base-dev", "x"]  # ubuntu-24.04
    # The VM's script isn't the container's.
    assert container.prepare_section(p)["script"] is None


def test_prepare_container_overrides_and_adds_a_script(tmp_path):
    p = make(tmp_path, LINUX + '[prepare.container]\npackages = ["only-this"]\nscript = "wjtest/prepare/container.sh"\n')
    assert container.project_packages(p, "debian-13-i3") == ["only-this"]
    assert container.prepare_section(p)["script"] == "wjtest/prepare/container.sh"


def test_no_apt_packages_is_an_error_naming_the_target(tmp_path):
    p = make(tmp_path, '[prepare.linux.packages]\ndnf = ["cmake"]\n')
    with pytest.raises(ui.Fatal, match="xfce.*debian-13"):
        container.project_packages(p, "debian-13-xfce")


def test_the_key_follows_its_inputs(tmp_path, fake_engine):
    p = make(tmp_path, LINUX)
    tag, names, files = container.project_tag("docker", p, "debian-13-xfce")
    assert tag.startswith("wjtest-debian-13-xfce:demo-app-") and len(tag.split("-")[-1]) == 12
    assert names == ["cmake", "qt6-base-dev"] and files == []
    assert container.project_tag("docker", p, "debian-13-xfce")[0] == tag                     # stable
    assert container.project_tag("docker", p, "ubuntu-24.04-cinnamon")[0].split("-")[-1] != tag.split("-")[-1]
    fake_engine["wjtest-debian-13-xfce"] = "sha256:new"                                       # container update
    assert container.project_tag("docker", p, "debian-13-xfce")[0] != tag
    p2 = make(tmp_path / "2", LINUX.replace('"cmake", "qt6', '"cmake", "ninja-build", "qt6'))
    assert container.project_tag("docker", p2, "debian-13-xfce")[0] != tag


def test_a_script_is_part_of_the_key(tmp_path, fake_engine):
    p = make(tmp_path, '[prepare.container]\nscript = "wjtest/prepare/container.sh"\n')
    tag, names, files = container.project_tag("docker", p, "debian-13-xfce")
    assert names == [] and [f.name for f in files] == ["container.sh"]
    (p.root / "wjtest/prepare/container.sh").write_text("echo changed\n")
    assert container.project_tag("docker", p, "debian-13-xfce")[0] != tag


def test_no_packages_and_no_script_runs_on_the_desktop_image(tmp_path, fake_engine):
    p = make(tmp_path, "")
    assert container.project_tag("docker", p, "debian-13-xfce") is None
    assert container.ensure_project_image("docker", p, "debian-13-xfce", tmp_path / "log") == "wjtest-debian-13-xfce"


def test_an_existing_project_image_is_reused(tmp_path, fake_engine):
    p = make(tmp_path, LINUX)
    tag = container.project_tag("docker", p, "debian-13-xfce")[0]
    fake_engine[tag] = "sha256:proj"
    assert container.ensure_project_image("docker", p, "debian-13-xfce", tmp_path / "log") == tag


def test_the_dockerfile(tmp_path):
    df = container.dockerfile("debian-13-i3", ["qt6-base-dev", "cmake", "cmake"], "wjtest/prepare/c.sh")
    lines = df.splitlines()
    assert lines[0] == "FROM wjtest-debian-13-i3" and lines[1] == "USER root"
    assert "apt-get install -y -qq --no-install-recommends -o Acquire::Retries=5 cmake qt6-base-dev &&" in lines[2]
    assert "dpkg-query" in lines[3] and "exit 1" in lines[3]
    assert lines[4] == "COPY stage/ /tmp/wjtest-prepare/" and "sh wjtest/prepare/c.sh" in lines[5]
    assert container.dockerfile("debian-13-xfce", [], None).splitlines() == ["FROM wjtest-debian-13-xfce", "USER root"]


def test_the_desktop_images_carry_no_build_tools():
    from wjtest import RECIPES
    from wjtest.providers import container
    text = "\n".join([*(f.read_text() for f in (RECIPES / "docker").rglob("*") if f.name in ("Dockerfile", "install.sh")),
                      *(container.base_dockerfile(t) for t in container.TARGETS)])
    for pkg in ("cmake", "build-essential", "qt6-base-dev", "libx11-dev", "libwayland-dev", "ccache"):
        assert pkg not in text, pkg


# ---- inside images and containers ----------------------------------------------------

def test_the_listing_scripts_answer_like_diskinfo(tmp_path):
    import json as _json
    import os
    import sys

    from wjtest.containers import containerfs
    (tmp_path / "d").mkdir()
    (tmp_path / "f.txt").write_text("hello")
    os.symlink("f.txt", tmp_path / "ln")
    rows = _json.loads(subprocess.run([sys.executable, "-c", containerfs.LS, str(tmp_path)], capture_output=True).stdout)
    got = {r[0]: (r[1], r[2], r[5]) for r in rows}
    assert got["d"][0] == "d" and got["f.txt"] == ("f", 5, "") and got["ln"] == ("l", 5, "f.txt")
    r = subprocess.run([sys.executable, "-c", containerfs.CAT, str(tmp_path / "f.txt"), "3"], capture_output=True)
    assert r.stdout == b"5\nhel"
    r = subprocess.run([sys.executable, "-c", containerfs.CAT, str(tmp_path / "d"), "3"], capture_output=True)
    assert r.returncode != 0 and b"is a directory" in r.stderr     # the UI opens it as a folder instead
    r = subprocess.run([sys.executable, "-c", containerfs.LS, str(tmp_path / "nope")], capture_output=True)
    assert r.returncode != 0 and b"no such file" in r.stderr


def _have_image(ref):
    from wjtest import util
    e = util.engine()
    return bool(e) and subprocess.run([e, "image", "inspect", ref], capture_output=True).returncode == 0


def test_without_python_find_and_head_answer_the_same(tmp_path):
    """Images without python3 (a run's on image:debian:13): the shell scripts' answers are
    the python scripts' (GNU find and coreutils, as on this machine)."""
    import json as _json
    import os
    import sys

    from wjtest.containers import containerfs
    from wjtest.catalog.diskinfo import Entry
    (tmp_path / "d").mkdir()
    (tmp_path / "f.txt").write_text("hello")
    (tmp_path / "odd name\nx").write_text("1")
    os.symlink("f.txt", tmp_path / "ln")
    os.chmod(tmp_path / "f.txt", 0o640)
    key = lambda e: e.name  # noqa: E731
    py = sorted((Entry(*r) for r in _json.loads(
        subprocess.run([sys.executable, "-c", containerfs.LS, str(tmp_path)], capture_output=True).stdout)), key=key)
    sh = sorted(containerfs.find_entries(
        subprocess.run(["sh", "-c", containerfs.LS_SH, "ls", str(tmp_path)], capture_output=True).stdout), key=key)
    assert sh == py and any(e.name == "odd name\nx" for e in sh)
    r = subprocess.run(["sh", "-c", containerfs.CAT_SH, "cat", str(tmp_path / "f.txt"), "3"], capture_output=True)
    assert r.stdout == b"5\nhel"
    for path, err in (("d", b"is a directory"), ("nope", b"no such file")):
        r = subprocess.run(["sh", "-c", containerfs.CAT_SH, "cat", str(tmp_path / path), "3"], capture_output=True)
        assert r.returncode != 0 and err in r.stderr
    for path, err in (("nope", b"no such file"), ("f.txt", b"not a directory")):
        r = subprocess.run(["sh", "-c", containerfs.LS_SH, "ls", str(tmp_path / path)], capture_output=True)
        assert r.returncode != 0 and err in r.stderr
    assert containerfs._no_python(containerfs.DiskError("exit 127"))
    assert containerfs._no_python(containerfs.DiskError('exec: "python3": executable file not found in $PATH'))
    assert not containerfs._no_python(containerfs.DiskError("no such file or directory: /x"))


@pytest.mark.skipif(not _have_image("debian:13"), reason="needs the debian:13 image")
def test_reading_a_stopped_container_leaves_it_as_it_was():
    """A run kept for a look: stopped, read through a throwaway image of it, which goes with
    the reader; the container is neither started nor changed. debian:13 has no python3."""
    from wjtest.containers import containerfs
    name = "wjtest-run-test-" + os.urandom(3).hex()
    subprocess.run(["docker", "run", "--name", name, "debian:13", "sh", "-c", "mkdir /kd && echo hi > /kd/f"],
                   check=True, capture_output=True)
    readers = containerfs.Readers()
    try:
        r = readers.container(name)
        assert [(e.name, e.kind, e.size) for e in r.ls("/kd")] == [("f", "f", 3)] and r.python is False
        assert r.cat("/kd/f", 10) == (b"hi\n", 3)
        assert readers.container(name) is r                          # kept open while it stays stopped
        state = subprocess.run(["docker", "inspect", "-f", "{{.State.Status}}", name], capture_output=True, text=True)
        assert state.stdout.strip() == "exited"
    finally:
        readers.close_all()
        subprocess.run(["docker", "rm", "-f", name], capture_output=True)
    assert not subprocess.run(["docker", "images", "-q", containerfs.BROWSE_IMAGE], capture_output=True, text=True).stdout.strip()


def test_compare_finds_what_was_added_changed_and_removed():
    from wjtest.containers import containerfs
    f = lambda t, s, m, p, **k: {"type": t, "size": s, "mtime": m, "path": p, **k}  # noqa: E731
    a = {"/usr": f("d", 4096, 1, "/usr"), "/usr/a": f("-", 10, 1, "/usr/a"), "/gone": f("-", 1, 1, "/gone"),
         "/same": f("-", 3, 1, "/same")}
    b = {"/usr": f("d", 4096, 2, "/usr"), "/usr/a": f("-", 12, 1, "/usr/a"), "/new": f("l", 5, 1, "/new", link="x"),
         "/same": f("-", 3, 1, "/same")}
    out = {x["path"]: x for x in containerfs.compare(a, b)}
    assert set(out) == {"/usr/a", "/gone", "/new"}                 # a directory's mtime alone isn't news
    assert out["/usr/a"]["op"] == "changed" and out["/usr/a"]["old_size"] == 10 and out["/usr/a"]["fields"] == ["size"]
    assert out["/gone"]["op"] == "removed" and out["/new"]["op"] == "added" and out["/new"]["link"] == "x"


@pytest.mark.skipif(not _have_image("wjtest-debian-13-xfce"), reason="needs the wjtest-debian-13-xfce container image")
def test_reading_a_real_image():
    from wjtest.containers import containerfs
    readers = containerfs.Readers()
    try:
        r = readers.image("wjtest-debian-13-xfce")
        names = {e.name: e for e in r.ls("/etc")}
        assert names["os-release"].kind == "l" and names["apt"].kind == "d"
        data, size = r.cat("/etc/debian_version", 100)
        assert data.strip() and size == len(data)
        assert readers.image("wjtest-debian-13-xfce") is r                      # the same reader again
        files = r.files()
        assert "/usr/bin/python3" in files and not any(p.startswith("/proc/") for p in files)
        assert "python3" in r.packages() and r.os_name()["distro"] == "debian"
    finally:
        readers.close_all()
    assert not subprocess.run(["docker", "ps", "-q", "--filter", f"name=^{containerfs.BROWSE_PREFIX}"],
                              capture_output=True, text=True).stdout.strip()


# ---- live updates and progress -------------------------------------------------------------------

def test_engine_events_about_wjtest_become_container_events():
    from wjtest.daemon.server import container_event
    dock = lambda t, a, n: {"Type": t, "Action": a, "Actor": {"Attributes": {"name": n}}}  # noqa: E731
    assert container_event(dock("container", "start", "wjtest-debian-13-xfce-20261119-1")) == \
        {"what": "container", "name": "wjtest-debian-13-xfce-20261119-1", "action": "start"}
    assert container_event(dock("container", "die", "wjtest-debian-13-xfce-1"))["action"] == "die"
    # Others' start, stop and removal (the page lists them too); nothing else of theirs.
    assert container_event(dock("container", "start", "postgres")) == {"what": "other", "name": "postgres", "action": "start"}
    assert container_event(dock("container", "exec_die", "postgres")) is None
    assert container_event(dock("container", "start", "wjtest-browse-ab12")) is None    # the browser's own
    assert container_event(dock("container", "exec_start: python3 -c", "wjtest-debian-13-xfce-1")) is None
    assert container_event(dock("image", "tag", "wjtest-debian-13-xfce:myapp-0123456789ab"))["what"] == "image"
    assert container_event(dock("image", "tag", "nginx:latest")) is None
    assert container_event(dock("image", "untag", "sha256:abc")) is not None             # names only its id
    assert container_event(dock("network", "connect", "bridge")) is None
    # Podman's shape
    assert container_event({"Type": "container", "Status": "start", "Name": "wjtest-debian-13-i3-1"})["name"] == "wjtest-debian-13-i3-1"


def test_the_agent_writes_progress_to_a_file_in_a_container(tmp_path, monkeypatch):
    import importlib
    import sys

    from wjtest import AGENT
    f = tmp_path / "progress.json"
    monkeypatch.setenv("WJTEST_PROGRESS_FILE", str(f))
    monkeypatch.setenv("WJTEST_PROGRESS_URL", "http://10.0.2.100/")      # the file wins
    monkeypatch.syspath_prepend(str(AGENT))
    sys.modules.pop("progress", None)
    try:
        agent = importlib.import_module("progress")
        assert agent.URL == "" and agent.report(40, "C4 (4/10): Follows focus") is True
        import json as _j
        assert _j.loads(f.read_text()) == {"progress": 40, "status": "C4 (4/10): Follows focus"}
        assert not (tmp_path / "progress.json.tmp").exists()
    finally:
        sys.modules.pop("progress", None)


def test_progress_can_go_to_one_hold(monkeypatch):
    """wjtest test holds every container target at once: each target's progress goes on its own hold."""
    import asyncio

    from wjtest import progress

    class WS:
        closed = False

        def __init__(self):
            self.sent = []

        def send_json(self, m):              # what run_coroutine_threadsafe would run
            self.sent.append(m["status"])
    loop = asyncio.new_event_loop()
    a, b = WS(), WS()
    monkeypatch.setattr(asyncio, "run_coroutine_threadsafe", lambda sent, lp: None)
    progress.attach(loop, [a, b], {"/containers/debian-13-xfce/hold": a, "/containers/debian-13-i3/hold": b})
    try:
        progress.report(10, "x", force=True, to="/containers/debian-13-xfce/hold")
        assert a.sent == ["x"] and b.sent == []
        progress.report(20, "y", force=True)                                # no `to`: every hold
        assert a.sent == ["x", "y"] and b.sent == ["y"]
        progress.report(30, "z", force=True, to="/containers/nope/hold")    # not held here: nothing
        assert a.sent == ["x", "y"] and b.sent == ["y"]
    finally:
        progress.detach(loop)
        loop.close()


def test_the_watcher_reads_the_session_then_the_checks(tmp_path, monkeypatch):
    out = tmp_path / "debian-13-xfce"
    (out / "logs").mkdir(parents=True)
    w = container.Watcher({"debian-13-xfce": out})
    assert w.now("debian-13-xfce") == (None, "starting")
    (out / "logs" / "session.log").write_bytes(b"noise\nsession: debian-13-xfce: building MyApp\n-- cmake\n")
    assert w.now("debian-13-xfce") == (None, "building MyApp")
    (out / "logs" / "session.log").write_bytes(b"session: debian-13-xfce: building MyApp\nsession: debian-13-xfce: built in 12 s\n")
    assert w.now("debian-13-xfce") == (None, "built in 12 s")
    (out / "progress.json").write_text('{"progress": 30, "status": "C3 (3/10): Buttons stay usable"}')
    assert w.now("debian-13-xfce") == (30, "C3 (3/10): Buttons stay usable")
    sent = []
    monkeypatch.setattr(container.progress, "report", lambda p, s, force, to: sent.append((p, s, to)))
    w.tick()
    w.tick()                                                   # unchanged: not sent again
    assert sent == [(30, "C3 (3/10): Buttons stay usable", "/containers/debian-13-xfce/hold")]
    (out / "results.json").write_text('{"results": [{"result": "PASS"}, {"result": "SKIP"}]}')
    w.done("debian-13-xfce", 0)
    assert sent[-1] == (100, "passed: 1 pass, 1 skip", "/containers/debian-13-xfce/hold")


def test_an_environments_progress_goes_to_its_targets_hold(tmp_path, monkeypatch):
    """app-linux@debian-13-xfce's container is debian-13-xfce's: its hold is the one the UI reads."""
    n = "app-linux@debian-13-xfce"
    (tmp_path / n / "logs").mkdir(parents=True)
    w = container.Watcher({n: tmp_path / n}, {n: "debian-13-xfce"})
    sent = []
    monkeypatch.setattr(container.progress, "report", lambda p, s, force, to: sent.append((p, s, to)))
    (tmp_path / n / "progress.json").write_text('{"progress": 50, "status": "C5"}')
    w.tick()
    assert sent == [(50, "C5", "/containers/debian-13-xfce/hold")]


def test_each_target_says_what_it_is():
    for t in container.TARGETS:
        d = container.describe(t)
        assert d and d.endswith(".") and not d.startswith(t), (t, d)
    assert container.describe("debian-13-kde-wayland").startswith("Debian 13 with kwin_wayland")


def test_base_then_setup_images(monkeypatch, tmp_path):
    """A target's clean desktop base, then wjtest's setup on it, each labelled with its recipe."""
    import subprocess as sp

    from wjtest.providers import container as cp
    calls = []

    def run(cmd, **kw):
        if cmd[1] == "build":
            calls.append(cmd)
        return sp.CompletedProcess(cmd, 0, "", "")
    have = {}
    monkeypatch.setattr(cp.subprocess, "run", run)
    monkeypatch.setattr(cp, "image_id", lambda e, ref: have.get(ref, ""))

    def built(mode, **kw):
        calls.clear()
        assert cp.build_image("docker", "debian-13-gnome-wayland", tmp_path / "log", mode=mode, **kw)
        return [(c[c.index("-t") + 1], [a for a in c if a.startswith("--") and a not in ("--label", "--build-arg")])
                for c in calls]

    assert built("build") == [("wjtest-debian-13-gnome-wayland:base", []), ("wjtest-debian-13-gnome-wayland", [])]
    base, setup = calls
    # Each from a context of only what it copies in (the generated base Dockerfile; wjtest's setup).
    assert "wjtest-debian-13-gnome-wayland-base-" in base[base.index("-f") + 1] and base[-1] in base[base.index("-f") + 1]
    assert "wjtest-debian-13-gnome-wayland-setup-" in setup[setup.index("-f") + 1]
    assert "wjtest.blueprint=debian-13-gnome-wayland" in base
    assert "BASE=wjtest-debian-13-gnome-wayland:base" in setup and "DRIVER=gnome" in setup and "TARGET=debian-13-gnome-wayland" in setup
    assert f"wjtest.recipe={cp.recipe_hash('setup', 'debian-13-gnome-wayland')}" in setup
    assert f"wjtest.recipe={cp.recipe_hash('base', 'debian-13-gnome-wayland')}" in base
    # Update setup: on the base there is (built only when missing), the setup without the cache.
    have["wjtest-debian-13-gnome-wayland:base"] = "sha256:b"
    assert built("setup") == [("wjtest-debian-13-gnome-wayland", ["--no-cache"])]
    # Update image: a fresh distribution image under a new base, then the setup.
    assert built("update") == [("wjtest-debian-13-gnome-wayland:base", ["--pull", "--no-cache"]), ("wjtest-debian-13-gnome-wayland", ["--no-cache"])]
    # The recipes: the setup's covers the common files and the target's wm.sh, not the base's.
    assert cp.recipe_hash("setup", "debian-13-xfce") != cp.recipe_hash("setup", "debian-13-gnome-wayland")
    files = cp._setup_files("debian-13-xfce")
    assert any(rel == "docker/common/session.sh" for rel, _ in files) and ("wm.sh", cp.blueprint("debian-13-xfce").files["desktops/xfce/wm.sh"]) in files
    assert not any("__pycache__" in rel for rel, _ in files)


def test_outdated_images(monkeypatch):
    from wjtest.providers import container as cp
    lab = {"wjtest-debian-13-xfce": {"wjtest.recipe": cp.recipe_hash("setup", "debian-13-xfce")},
           "wjtest-debian-13-xfce:base": {"wjtest.recipe": "older"}}
    monkeypatch.setattr(cp, "labels", lambda e, ref: lab.get(ref, {}))
    assert cp.outdated("docker", "debian-13-xfce") == {"setup_outdated": False, "base_outdated": True, "built_version": ""}
    lab["wjtest-debian-13-xfce:base"]["wjtest.blueprint_version"] = "1"      # what the base was built from
    assert cp.outdated("docker", "debian-13-xfce")["built_version"] == "1"
    lab.clear()   # built before base and setup were separate: no labels, no base
    assert cp.outdated("docker", "debian-13-xfce") == {"setup_outdated": True, "base_outdated": False, "built_version": ""}


def test_image_chain_follows_the_labels(monkeypatch):
    from wjtest.providers import container as cp
    ids = {"wjtest-debian-13-xfce": "sha256:" + "5" * 64, "wjtest-debian-13-xfce:base": "sha256:" + "b" * 64,
           "wjtest-debian-13-xfce:run-demo-1": "sha256:" + "d" * 64}
    lab = {"wjtest-debian-13-xfce:run-demo-1": {"wjtest.project": "run:demo", "wjtest.target": "debian-13-xfce", "wjtest.base": "sha256:" + "4" * 64},
           "sha256:" + "4" * 64: {"wjtest.layer": "setup", "wjtest.base": ids["wjtest-debian-13-xfce:base"]}}
    monkeypatch.setattr(cp, "image_id", lambda e, ref: ids.get(ref, ""))
    monkeypatch.setattr(cp, "labels", lambda e, ref: lab.get(ref, {}))
    c = cp.chain("docker", "wjtest-debian-13-xfce:run-demo-1")
    assert [(x["kind"], x["name"]) for x in c] == [("project", "run-demo-1"), ("setup", "wjtest-debian-13-xfce"), ("base", "wjtest-debian-13-xfce:base")]
    assert c[1]["current"] is False and c[1]["id"] == "4" * 12   # built on a setup image since replaced
    assert c[2]["current"] is True


def test_layer_tree_places_images_where_docker_has_them(monkeypatch):
    """Project images under the setup image they're built on (by label, else by layers), old
    untagged setups too (Make current can switch back to one), a setup whose base is gone apart."""
    import subprocess as sp

    from wjtest.providers import container as cp
    L = lambda *xs: {"Layers": list(xs)}  # noqa: E731
    imgs = {
        "wjtest-debian-13-xfce": {"Id": "sha256:" + "5" * 64, "RootFS": L("a", "b", "s2"), "Created": "2026-11-23T10:00:00",
                        "Config": {"Env": ["WJTEST_TARGET=debian-13-xfce"], "Labels": {"wjtest.layer": "setup", "wjtest.base": "sha256:" + "b" * 64}}},
        "wjtest-debian-13-xfce:base": {"Id": "sha256:" + "b" * 64, "RootFS": L("a", "b"), "Config": {"Labels": {"wjtest.layer": "base"}}},
        "wjtest-debian-13-xfce:p-new": {"Id": "sha256:1", "RootFS": L("a", "b", "s2", "p"), "Config": {"Labels": {"wjtest.project": "p"}}},
        "wjtest-debian-13-xfce:p-unlabelled": {"Id": "sha256:2", "RootFS": L("a", "b", "s2", "q"), "Config": {"Labels": {"wjtest.project": "q", "wjtest.base": ""}}},
        "wjtest-debian-13-xfce:p-old": {"Id": "sha256:3", "RootFS": L("a", "b", "s1", "p"), "Config": {"Labels": {"wjtest.project": "p", "wjtest.base": "sha256:" + "4" * 64}}},
        "wjtest-debian-13-xfce:p-gone": {"Id": "sha256:6", "RootFS": L("z", "y"), "Config": {"Labels": {"wjtest.project": "r"}}},
        # untagged: an older setup (something is on it), an older one nothing is on, an old project image
        "sha256:" + "4" * 64: {"Id": "sha256:" + "4" * 64, "RootFS": L("a", "b", "s1"), "Created": "2026-11-20T10:00:00",
                               "Config": {"Env": ["WJTEST_TARGET=debian-13-xfce"], "Labels": {"wjtest.layer": "setup", "wjtest.target": "debian-13-xfce"}}},
        "sha256:" + "7" * 64: {"Id": "sha256:" + "7" * 64, "RootFS": L("a", "s0"), "Config": {}},     # not wjtest's
        "sha256:" + "8" * 64: {"Id": "sha256:" + "8" * 64, "RootFS": L("a", "b", "s2", "q"),
                               "Config": {"Labels": {"wjtest.project": "q", "wjtest.layer": "project", "wjtest.target": "debian-13-xfce"}}},
    }
    dangling = ["sha256:" + c * 64 for c in "478"]

    def run(cmd, **kw):
        out = "\n".join(dangling) if cmd[1] == "images" else json.dumps([imgs[r] for r in cmd[3:] if r in imgs])
        return sp.CompletedProcess(cmd, 0, out, "")
    import json
    monkeypatch.setattr(cp.subprocess, "run", run)
    projects = [{"tag": t} for t in ("p-new", "p-unlabelled", "p-old", "p-gone")]
    tree = cp.layer_tree("docker", "debian-13-xfce", projects)
    # One base (the older setup's layers start with it too: a Rebuild setup), both setups on it;
    # the old project image not taken for a setup, an image not wjtest's left out.
    [base] = tree["bases"]
    assert base["current"] and base["id"] == "b" * 12
    assert [(s["id"], s["current"], s["projects"]) for s in base["setups"]] == [
        ("5" * 12, True, ["p-new", "p-unlabelled"]), ("4" * 12, False, ["p-old"])]
    assert tree["unplaced"] == ["p-gone"]
    # Setups whose base image is gone: apart.
    del imgs["wjtest-debian-13-xfce:base"]
    tree = cp.layer_tree("docker", "debian-13-xfce", projects)
    assert [b["id"] for b in tree["bases"]] == [""] and {s["id"] for s in tree["bases"][0]["setups"]} == {"5" * 12, "4" * 12}


def test_starting_a_container_from_an_image(daemon, monkeypatch):  # noqa: F811
    """POST /docker/run: wjtest's images run their desktop (or a shell only), under a wjtest-
    name (shown under the image on the Docker page); others their own command unless asked for a
    shell."""
    import asyncio
    import subprocess as sp

    from test_daemon import client_for

    from wjtest import config, util
    from wjtest.daemon import server
    calls = []

    def run(cmd, **kw):
        calls.append(cmd)
        return sp.CompletedProcess(cmd, 0, "", "")
    monkeypatch.setattr(util, "engine", lambda any_mode=False: "docker")
    monkeypatch.setattr(server.subprocess, "run", run)

    async def go():
        c, h = await client_for(daemon)
        # wjtest's: its desktop by default (its screen over VNC, published on 127.0.0.1 only).
        r = await (await c.post("/api/v1/docker/run", json={"image": "wjtest-debian-13-xfce:myapp-0123456789ab", "name": "look"},
                                headers=h)).json()
        assert r["name"] == "wjtest-debian-13-xfce-look" and r["shell"] and r["desktop"]
        cmd = calls[-1]
        assert cmd[cmd.index("--entrypoint") + 1:cmd.index("--entrypoint") + 4][:2] == ["sh", "wjtest-debian-13-xfce:myapp-0123456789ab"]
        assert "127.0.0.1::5900" in cmd and "WJTEST_TARGET=debian-13-xfce" in cmd and "--rm" in cmd
        # Without it: a shell only.
        r = await (await c.post("/api/v1/docker/run", json={"image": "wjtest-debian-13-xfce:myapp-0123456789ab", "desktop": False},
                                headers=h)).json()
        assert not r["desktop"] and calls[-1][-4:] == ["--entrypoint", "sleep", "wjtest-debian-13-xfce:myapp-0123456789ab", "infinity"]
        r = await (await c.post("/api/v1/docker/run", json={"image": "redis:7-alpine", "keep": True}, headers=h)).json()
        assert r["name"].startswith("redis-7-alpine-") and not r["shell"]
        assert calls[-1][-1] == "redis:7-alpine" and "--rm" not in calls[-1] and "--entrypoint" not in calls[-1]
        for bad in ("wjtest-mine", "-x", "a/b"):
            resp = await c.post("/api/v1/docker/run", json={"image": "redis:7-alpine", "name": bad}, headers=h)
            assert resp.status == 409, bad
        # The target's network blocked (PATCH /containers/<target>): its containers start without one.
        assert "--network" not in calls[-1]
        r = await (await c.patch("/api/v1/containers/debian-13-xfce", json={"network": False}, headers=h)).json()
        assert r == {"target": "debian-13-xfce", "network": False, "theme": "", "background": "", "aliases": []}
        await c.post("/api/v1/docker/run", json={"image": "wjtest-debian-13-xfce:myapp-0123456789ab"}, headers=h)
        assert calls[-1][calls[-1].index("--network") + 1] == "none"
        await c.post("/api/v1/docker/run", json={"image": "redis:7-alpine"}, headers=h)
        assert "--network" not in calls[-1]                       # not wjtest's: as it is
        assert (await c.patch("/api/v1/containers/debian-13-xfce", json={"network": "no"}, headers=h)).status == 409
        assert (await c.patch("/api/v1/containers/nope", json={"network": True}, headers=h)).status == 404
        await c.patch("/api/v1/containers/debian-13-xfce", json={"network": True}, headers=h)
        assert "offline" not in (config.config_dir() / "config.toml").read_text()
        # Its look: passed to its containers' session (appearance.sh), "" back to their own.
        r = await (await c.patch("/api/v1/containers/debian-13-xfce", json={"theme": "dark", "background": "#AABBCC"}, headers=h)).json()
        assert (r["theme"], r["background"]) == ("dark", "#aabbcc")
        await c.post("/api/v1/docker/run", json={"image": "wjtest-debian-13-xfce:myapp-0123456789ab"}, headers=h)
        assert "WJTEST_THEME=dark" in calls[-1] and "WJTEST_BACKGROUND=#aabbcc" in calls[-1]
        assert (await c.patch("/api/v1/containers/debian-13-xfce", json={"theme": "pink"}, headers=h)).status == 409
        assert (await c.patch("/api/v1/containers/debian-13-xfce", json={"background": "blue"}, headers=h)).status == 409
        r = await (await c.patch("/api/v1/containers/debian-13-xfce", json={"theme": "", "background": ""}, headers=h)).json()
        assert (r["theme"], r["background"]) == ("", "")
        await c.post("/api/v1/docker/run", json={"image": "wjtest-debian-13-xfce:myapp-0123456789ab"}, headers=h)
        assert not any(str(a).startswith(("WJTEST_THEME", "WJTEST_BACKGROUND")) for a in calls[-1])
        await c.close()
    asyncio.run(go())


class FakeDocker:
    """Images (id, tags, layers) and containers (made from an image), as the docker CLI shows
    them: images, image inspect (JSON, or its tags with -f), ps, inspect, rm, rmi, tag. An image
    something else is built on, or a container was made from, isn't removed."""

    def __init__(self, images: dict, containers: dict | None = None):
        import json as _json
        self.json = _json
        self.images = {i: {"Id": "sha256:" + i * 64, "RepoTags": list(tags), "RootFS": {"Layers": list(layers)}}
                       for i, (tags, layers) in images.items()}
        self.containers = dict(containers or {})       # name -> image id (one char)
        self.removed: list[str] = []

    def find(self, ref):
        ref = ref.removeprefix("sha256:")
        return next((x for i, x in self.images.items() if ref in x["RepoTags"] or x["Id"][7:].startswith(ref) or ref == i), None)

    def run(self, cmd, **kw):
        import subprocess as sp
        ok = lambda out="": sp.CompletedProcess(cmd, 0, out, "")  # noqa: E731
        if cmd[1] == "images":
            return ok("\n".join(x["Id"] for x in self.images.values()))
        if cmd[1:3] == ["image", "inspect"]:
            if cmd[3] == "-f":
                x = self.find(cmd[5])
                return ok(" ".join(x["RepoTags"])) if x else sp.CompletedProcess(cmd, 1, "", "No such image")
            return ok(self.json.dumps([x for x in (self.find(r) for r in cmd[3:]) if x]))
        if cmd[1] == "ps":
            return ok("\n".join(self.containers))
        if cmd[1] == "inspect":
            return ok("\n".join(f"{n} sha256:{i * 64} /{n}" for n, i in self.containers.items()))
        if cmd[1] == "rm":
            self.containers.pop(cmd[-1], None)
            return ok()
        if cmd[1] == "rmi":
            x = self.find(cmd[2])
            if not x:
                return sp.CompletedProcess(cmd, 1, "", "No such image")
            mine = x["RootFS"]["Layers"]
            if cmd[2] in x["RepoTags"]:
                x["RepoTags"].remove(cmd[2])
                if x["RepoTags"]:
                    return ok()
            kids = [y for y in self.images.values() if y is not x and y["RootFS"]["Layers"][:len(mine)] == mine]
            if kids or any(i == x["Id"][7] for i in self.containers.values()):
                return sp.CompletedProcess(cmd, 1, "", "conflict: image has dependent child images")
            del self.images[x["Id"][7]]
            self.removed.append(x["Id"][7])
            return ok()
        return ok()


def fake_docker(monkeypatch, images, containers=None):
    import subprocess as sp

    from wjtest.containers import envs
    from wjtest.providers import container as cp
    d = FakeDocker(images, containers)
    monkeypatch.setattr(sp, "run", d.run)
    monkeypatch.setattr(cp, "engine_inspect", lambda e, refs: [x for x in (d.find(r) for r in refs) if x])
    monkeypatch.setattr(envs, "refs", lambda key, **kw: [])
    return d


T = "ubuntu-24.04-cinnamon"
# The current base and setup; an older setup with an environment layer on it, another on that,
# a project image on the first; an image of someone else's elsewhere.
IMAGES = {"b": ([f"wjtest-{T}:base"], ["l1"]), "5": ([f"wjtest-{T}:latest"], ["l1", "s5"]),
          "4": ([], ["l1", "s4"]),
          "e": (["wjtest-tools:tools-aaaa"], ["l1", "s4", "e"]), "f": ([], ["l1", "s4", "e", "f"]),
          "9": ([f"wjtest-{T}:myapp-x"], ["l1", "s4", "e", "p"]),
          "x": (["redis:7"], ["r"])}


def test_removing_an_older_setup_image(monkeypatch):
    """With everything built on it: the environment layers on it (and those on them), the
    project images, the containers made from any, deepest first; never the current setup."""
    import pytest as _pytest

    from wjtest.providers import container as cp
    tree = {"bases": [{"id": "b" * 12, "current": True, "setups": [{"id": "5" * 12, "current": True, "projects": []},
                                                                    {"id": "4" * 12, "current": False, "projects": ["myapp-x"]}]}],
            "unplaced": []}
    monkeypatch.setattr(cp, "layer_tree", lambda e, t, p: tree)
    monkeypatch.setattr(cp, "project_images", lambda e, t: [])
    d = fake_docker(monkeypatch, IMAGES, {"look": "9"})
    out = cp.remove_old_setup("docker", T, "4" * 12)
    assert out["removed"][0] == "container look" and set(d.removed) == {"4", "e", "f", "9"}
    assert d.removed[-1] == "4" and set(d.images) == {"b", "5", "x"}
    with _pytest.raises(ValueError):
        cp.remove_old_setup("docker", T, "5" * 12)     # the current one


def test_a_layer_goes_with_everything_built_on_it(monkeypatch):
    """remove_branch: the layer, the layers and project images on it, the containers made from
    them; refused (nothing removed) when the current setup, someone else's image, or what can't
    be had again (an alias, a saved layer) is among them."""
    import pytest as _pytest

    from wjtest.containers import envs
    from wjtest.providers import container as cp
    d = fake_docker(monkeypatch, IMAGES, {"look": "f"})
    out = cp.remove_branch("docker", ["sha256:" + "e" * 64])
    assert set(d.removed) == {"e", "f", "9"} and d.removed[-1] == "e" and out["removed"][0] == "container look"
    assert set(d.images) == {"b", "5", "4", "x"}

    d = fake_docker(monkeypatch, IMAGES)
    with _pytest.raises(RuntimeError, match="current"):
        cp.remove_branch("docker", ["sha256:" + "b" * 64])          # the base: the current setup is on it
    d = fake_docker(monkeypatch, {**IMAGES, "y": (["mine:dev"], ["l1", "s4", "e", "y"])})
    with _pytest.raises(RuntimeError, match="not wjtest's.*mine:dev"):
        cp.remove_branch("docker", ["sha256:" + "e" * 64])
    d = fake_docker(monkeypatch, IMAGES)
    monkeypatch.setattr(envs, "refs", lambda key, **kw: [{"kind": "alias", "name": "dev", "blocks": True}] if "f" * 10 in key else [])
    with _pytest.raises(RuntimeError, match="kept by alias dev"):
        cp.remove_branch("docker", ["sha256:" + "e" * 64])
    assert d.removed == [] and set(d.images) == set(IMAGES)


def test_removing_an_older_base_image(monkeypatch):
    """Its containers (made from it or any image on it, found by the image each was made
    from: Docker's ancestor filter doesn't see through BuildKit's images), its setups' project
    images, its setups, any other untagged image built on it, then it; never the current base."""
    import subprocess as sp

    from wjtest.providers import container as cp
    tree = {"bases": [{"id": "b" * 12, "current": True, "setups": [{"id": "5" * 12, "current": True, "projects": []}]},
                      {"id": "a" * 12, "current": False, "setups": [{"id": "4" * 12, "current": False, "projects": ["myapp-x"]}]}],
            "unplaced": []}
    img = lambda c, layers: {"Id": "sha256:" + c * 64, "RootFS": {"Layers": layers}}  # noqa: E731
    imgs = {"a" * 12: img("a", ["l1", "l2"]), "4" * 12: img("4", ["l1", "l2", "s"]),
            "wjtest-ubuntu-24.04-cinnamon:myapp-x": img("9", ["l1", "l2", "s", "p"]),
            "dangling-stray": img("6", ["l1", "l2", "l3"]),      # an old setup the tree leaves out
            "dangling-other": img("7", ["l1", "x"])}             # not built on it
    gone: set[str] = set()
    calls = []

    def inspect(e, refs):
        return [imgs[r] if r in imgs else next(v for v in imgs.values() if v["Id"] == r) for r in refs
                if r not in gone and (r in imgs or any(v["Id"] == r for v in imgs.values()))]

    def run(cmd, **kw):
        calls.append(cmd)
        if cmd[1] == "images":
            return sp.CompletedProcess(cmd, 0, "dangling-stray\ndangling-other\n", "")
        if cmd[1] == "ps":
            return sp.CompletedProcess(cmd, 0, "c" * 64 + "\n" + "d" * 64 + "\n", "")
        if cmd[1] == "inspect":     # one made from the project image (in the branch), one from elsewhere
            return sp.CompletedProcess(cmd, 0, f"{'c' * 64} sha256:{'9' * 64}\n{'d' * 64} sha256:{'8' * 64}\n", "")
        if cmd[1] == "rmi":
            gone.add(cmd[2])
        return sp.CompletedProcess(cmd, 0, "", "")
    monkeypatch.setattr(cp, "layer_tree", lambda e, t, p: tree)
    monkeypatch.setattr(cp, "project_images", lambda e, t: [])
    monkeypatch.setattr(cp, "engine_inspect", inspect)
    monkeypatch.setattr(cp.subprocess, "run", run)
    out = cp.remove_old_base("docker", "ubuntu-24.04-cinnamon", "a" * 12)
    assert out["removed"] == ["container " + "c" * 12, "wjtest-ubuntu-24.04-cinnamon:myapp-x", "4" * 12, "6" * 12, "a" * 12]
    assert ["rm", "-f", "d" * 64] not in [c[1:] for c in calls]           # not the branch's: left alone
    with pytest.raises(ValueError):
        cp.remove_old_base("docker", "ubuntu-24.04-cinnamon", "b" * 12)     # the current one
    gone.clear()
    monkeypatch.setattr(cp.subprocess, "run", lambda cmd, **kw: sp.CompletedProcess(cmd, 1, "", "conflict: unable to remove"))
    with pytest.raises(RuntimeError, match="unable to remove"):
        cp.remove_old_base("docker", "ubuntu-24.04-cinnamon", "a" * 12)


def test_clean_up_takes_only_wjtests_unused_untagged_images(monkeypatch):
    import json as _json
    import subprocess as sp

    from wjtest.providers import container as cp
    L = lambda *xs: {"Layers": list(xs)}  # noqa: E731
    img = lambda i, layers, labels=None, env=None: {"Id": "sha256:" + i * 64, "RootFS": L(*layers), "Created": "2026-11-17T12:00",  # noqa: E731
                                                    "Size": 100, "Config": {"Labels": labels or {}, "Env": env or []}}
    imgs = {
        "1": img("1", ["a", "s1"], {"wjtest.layer": "setup", "wjtest.target": "debian-13-xfce"}),      # old setup, nothing on it: goes
        "2": img("2", ["a", "s2"], {"wjtest.layer": "setup", "wjtest.target": "debian-13-xfce"}),      # a project image is built on it
        "3": img("3", ["a", "s2", "p"], {"wjtest.project": "demo"}),                          # tagged: not dangling
        "4": img("4", ["a", "s4"], {"wjtest.layer": "setup", "wjtest.target": "debian-13-i3"}),   # a container uses it
        "5": img("5", ["x"]),                                                                  # someone else's
    }
    dangling = ["1", "2", "4", "5"]

    def run(cmd, **kw):
        if cmd[1] == "images":
            ids = dangling if "dangling=true" in cmd else list(imgs)
            return sp.CompletedProcess(cmd, 0, "\n".join("sha256:" + i * 64 for i in ids), "")
        if cmd[1] == "ps":
            return sp.CompletedProcess(cmd, 0, "sha256:" + "4" * 64 + "\n", "")
        if cmd[1:3] == ["image", "inspect"]:
            return sp.CompletedProcess(cmd, 0, _json.dumps([imgs[r[7]] for r in cmd[3:]]), "")
        return sp.CompletedProcess(cmd, 0, "", "")
    monkeypatch.setattr(cp.subprocess, "run", run)
    unused = cp.unused_images("docker")
    assert [(x["id"], x["target"], x["what"]) for x in unused] == [("1" * 12, "debian-13-xfce", "setup")]
    # Removing: what Docker refuses is skipped, with why.
    monkeypatch.setattr(cp, "unused_images", lambda e: unused)
    monkeypatch.setattr(cp.subprocess, "run", lambda cmd, **kw: sp.CompletedProcess(cmd, 1, "", "conflict: in use"))
    out = cp.clean_unused("docker")
    assert out["removed"] == [] and out["skipped"][0]["why"] == "conflict: in use"


def test_a_containers_screen_is_its_published_vnc():
    from wjtest.daemon import server
    ports = lambda m: {"NetworkSettings": {"Ports": m}}  # noqa: E731
    assert server.vnc_port(ports({"5900/tcp": [{"HostIp": "127.0.0.1", "HostPort": "49153"}]})) == 49153
    assert server.vnc_port(ports({"5900/tcp": None, "80/tcp": [{"HostIp": "0.0.0.0", "HostPort": "8080"}]})) is None
    assert server.vnc_port(ports({"5900/tcp": [{"HostIp": "10.1.2.3", "HostPort": "5901"}]})) is None   # not this machine's
    assert server.vnc_port({}) is None
    # GNOME runs headless: its port is published, but there's no screen behind it.
    gnome = {**ports({"5900/tcp": [{"HostIp": "127.0.0.1", "HostPort": "49153"}]}), "Config": {"Env": ["WJTEST_DRIVER=gnome"]}}
    assert server.vnc_port(gnome) is None


def test_the_desktop_run_script_is_valid_shell():
    import subprocess
    from wjtest.providers import container
    assert subprocess.run(["sh", "-n"], input=container.DESKTOP_RUN, text=True).returncode == 0
    assert "x11vnc -display \"${WJTEST_SCREEN_DISPLAY:-:99}\"" in container.DESKTOP_RUN and "xterm " in container.DESKTOP_RUN
    assert container.DESKTOP_RUN.rstrip().endswith("'")


def test_making_an_older_setup_image_current(monkeypatch):
    """The target's two tags move onto the older setup and its base; never the current one, and
    not a setup whose base is gone (no base to tag)."""
    import subprocess as sp

    from wjtest.providers import container as cp
    tree = {"bases": [{"id": "b" * 12, "current": True, "setups": [{"id": "5" * 12, "current": True, "projects": []}]},
                      {"id": "a" * 12, "current": False, "setups": [{"id": "4" * 12, "current": False, "projects": ["myapp-x"]}]},
                      {"id": "", "current": False, "setups": [{"id": "3" * 12, "current": False, "projects": []}]}],
            "unplaced": []}
    calls = []
    monkeypatch.setattr(cp, "layer_tree", lambda e, t, p: tree)
    monkeypatch.setattr(cp, "project_images", lambda e, t: [])
    monkeypatch.setattr(cp, "engine_inspect", lambda e, refs: [{"Id": "sha256:" + ("5" if refs == ["wjtest-ubuntu-24.04-cinnamon"] else "b") * 64}])
    monkeypatch.setattr(cp.subprocess, "run", lambda cmd, **kw: (calls.append(cmd), sp.CompletedProcess(cmd, 0, "", ""))[1])
    out = cp.make_current("docker", "ubuntu-24.04-cinnamon", "4" * 12)
    assert calls == [["docker", "tag", "a" * 12, "wjtest-ubuntu-24.04-cinnamon:base"], ["docker", "tag", "4" * 12, "wjtest-ubuntu-24.04-cinnamon"]]
    assert out == {"setup": "4" * 12, "base": "a" * 12, "was": {"setup": "5" * 12, "base": "b" * 12}}
    with pytest.raises(ValueError):
        cp.make_current("docker", "ubuntu-24.04-cinnamon", "5" * 12)            # the current one
    with pytest.raises(RuntimeError, match="base image is gone"):
        cp.make_current("docker", "ubuntu-24.04-cinnamon", "3" * 12)
    # The second tag fails: the first goes back where it was.
    calls.clear()
    monkeypatch.setattr(cp.subprocess, "run", lambda cmd, **kw: (calls.append(cmd), sp.CompletedProcess(
        cmd, 1 if cmd[-1] == "wjtest-ubuntu-24.04-cinnamon" else 0, "", "no space left"))[1])
    with pytest.raises(RuntimeError, match="no space left"):
        cp.make_current("docker", "ubuntu-24.04-cinnamon", "4" * 12)
    assert calls[-1] == ["docker", "tag", "b" * 12, "wjtest-ubuntu-24.04-cinnamon:base"]


def test_images_for_another_platform_have_their_own_names(monkeypatch):
    from wjtest.providers import container
    monkeypatch.delenv("WJTEST_CONTAINER_PLATFORM", raising=False)
    assert container.image_name("debian-13-xfce") == "wjtest-debian-13-xfce" and container.platform_args() == []
    monkeypatch.setenv("WJTEST_CONTAINER_PLATFORM", "linux/amd64")
    assert container.image_name("debian-13-xfce") == "wjtest-debian-13-xfce-amd64"
    assert container.base_name("debian-13-xfce") == "wjtest-debian-13-xfce-amd64:base"
    assert container.platform_args() == ["--platform", "linux/amd64"]


def test_a_target_without_a_desktop_is_for_run_and_term(tmp_path):
    from wjtest.catalog import blueprints
    from wjtest import ui as _ui
    from wjtest.providers import container as cp
    blueprints.save("deb-cli", {"blueprint": {"version": "1", "description": "debian:13, no desktop"},
                                "source": {"kind": "container", "image": "debian:13"},
                                "system": {"family": "apt", "distro": "debian-13"}})
    assert "deb-cli" in cp.TARGETS and not cp.has_desktop("deb-cli") and cp.driver("deb-cli") == "none"
    df = cp.base_dockerfile("deb-cli")
    assert "FROM debian:13" in df and "RUN" not in df                   # nothing of its own to install
    assert cp.has_desktop("debian-13-xfce") and cp.driver("debian-13-xfce") == "x11"
    with pytest.raises(_ui.Fatal, match="no desktop"):
        cp.check_containers(None, None, ["deb-cli"], False, "", False, "r", tmp_path)
    m = {"blueprint": {"name": "two"}, "source": {"kind": "container", "image": "debian:13"}, "system": {"family": "apt"},
         "desktops": {"a": {"wm": "a.sh"}, "b": {"wm": "b.sh"}}}
    assert any("one desktop, or none" in e for e in blueprints.validate(m))


def test_leftover_images_say_why():
    from wjtest.providers.container import _leftover_why
    assert "file browser" in _leftover_why("browse")
    assert "setup image is missing" in _leftover_why("debian-13-i3")
    assert "arm64" in _leftover_why("debian-13-xfce-arm64")
    assert "no blueprint" in _leftover_why("xfce-alpine")
    assert "no blueprint" in _leftover_why("something-arm64")


def test_docker_sizes_as_bytes():
    from wjtest.providers.container import _bytes
    assert _bytes("10.63GB") == 10_630_000_000 and _bytes("512kB") == 512_000 and _bytes("0B") == 0
    assert _bytes("1.5MB") == 1_500_000 and _bytes("2TB") == 2 * 10**12 and _bytes("n/a") == 0


def test_remove_unused_only_removes_unused_images(monkeypatch):
    import pytest

    from wjtest.providers import container as cp
    monkeypatch.setattr(cp, "unused_images", lambda e: [{"id": "abcdef123456", "full": "sha256:abcdef123456ff"}])
    ran = []
    monkeypatch.setattr(cp.subprocess, "run", lambda cmd, **k: ran.append(cmd) or type("R", (), {"returncode": 0, "stderr": ""})())
    with pytest.raises(ValueError):
        cp.remove_unused("docker", "0123456789ab")
    assert not ran
    cp.remove_unused("docker", "abcdef123456")
    assert ran == [["docker", "rmi", "sha256:abcdef123456ff"]]


def test_each_step_shows_in_the_terminal_once(tmp_path, monkeypatch, capsys):
    n = "app-linux@debian-13-xfce"
    (tmp_path / n / "logs").mkdir(parents=True)
    w = container.Watcher({n: tmp_path / n}, {n: "debian-13-xfce"})
    monkeypatch.setattr(container.progress, "report", lambda *a, **k: None)
    w.tick()                                                              # "starting": not said
    (tmp_path / n / "logs" / "session.log").write_bytes(b"session: debian-13-xfce: building sampleapp\n")
    w.tick()
    w.tick()
    (tmp_path / n / "progress.json").write_text('{"progress": 9, "status": "C1 (1/11): Starts"}')
    w.tick()
    (tmp_path / n / "progress.json").write_text('{"progress": 12, "status": "C1 (1/11): Starts"}')
    w.tick()                                                              # only the bar moved
    assert capsys.readouterr().err.splitlines() == [f"  {n}: building sampleapp", f"  {n}: C1 (1/11): Starts"]


def test_an_image_builds_steps_are_said_as_they_run(tmp_path, monkeypatch, capsys):
    log = tmp_path / "image.log"
    sent = []
    monkeypatch.setattr(container.progress, "report", lambda p, s, force, to: sent.append(s))
    b = container.BuildSteps("app-linux@debian-13-xfce", [log, tmp_path / "project-image.log"], "/containers/debian-13-xfce/hold")
    log.write_text("#1 [internal] load build definition from Dockerfile\n#4 [1/3] FROM docker.io/library/debian:13\n#4 DONE 0.0s\n"
                   "#5 [2/3] COPY docker/common/ /wjtest/\n#5 CACHED\n"
                   "#6 [3/3] RUN export DEBIAN_FRONTEND=noninteractive && apt-get update -qq &&     apt-get install -y -qq "
                   "--no-install-recommends -o Acquire::Retries=5 ccache libegl-dev libx11-dev a b c d &&     apt-get clean\n"
                   "#6 0.31 Get:1 http://deb.debian.org\n#6 4.2 more\n")
    b.read()
    with open(log, "a") as f:
        f.write("#6 DONE 9.1s\n#7 [stage-1 2/2] RUN [ ! -f /wjtest/blueprint/after-setup.sh ] || (cd /wjtest/blueprint && sh ./after-setup.sh)\n#7 DONE")
    b.read()                                                     # #7's DONE: its line isn't done yet
    assert capsys.readouterr().err.splitlines() == ["  app-linux@debian-13-xfce: 3/3 installing ccache libegl-dev libx11-dev a b c +1"]
    with open(log, "a") as f:
        f.write(" 0.2s\n")
    b.stop()
    out = capsys.readouterr().err
    assert out.splitlines() == ["  app-linux@debian-13-xfce: 2/2 its blueprint's after-setup"]
    assert container.step_text("COPY " + "x" * 90).endswith("…") and len(container.step_text("COPY " + "x" * 90)) == 70
    assert sent[0] == "image: 3/3 installing ccache libegl-dev libx11-dev a b c +1"


def test_podmans_build_steps(tmp_path, capsys):
    log = tmp_path / "image.log"
    b = container.BuildSteps("x", [log])
    log.write_text("STEP 1/3: FROM debian:13\nSTEP 2/3: COPY a /a\n--> Using cache 123\nSTEP 3/3: RUN make\nbuilding...\n")
    b.read()
    assert capsys.readouterr().err.splitlines() == ["  x: 3/3 run make"]


def test_a_runs_image_on_another_image_can_be_removed(monkeypatch):
    """Runs and groups on other images' Remove image: wjtest container rm run:<tag>."""
    ran = []
    monkeypatch.setattr(container.util, "need_engine", lambda: "docker")
    monkeypatch.setattr(container, "image_id", lambda e, ref: "sha256:1" if ref == "wjtest-run:run-proj-f76429763def" else "")
    monkeypatch.setattr(container.subprocess, "run", lambda cmd, **k: ran.append(cmd) or type("R", (), {"returncode": 0})())
    assert container.manage("rm", ["run:run-proj-f76429763def"]) == 0
    assert ran == [["docker", "rmi", "wjtest-run:run-proj-f76429763def"]]
    with pytest.raises(ui.Fatal, match="no run image"):
        container.manage("rm", ["run:nope"])
    with pytest.raises(ui.Fatal, match="only rm"):
        container.manage("build", ["run:run-proj-f76429763def"])


def test_run_images_say_what_they_are_for_and_are_offered_once_unused(monkeypatch):
    import datetime
    import time

    from wjtest.containers import envs
    from wjtest.run import env
    ago = lambda days: datetime.datetime.fromtimestamp(time.time() - days * 86400, datetime.UTC).isoformat()  # noqa: E731

    def image(id_, tag, target, days, packages=""):
        return {"Id": id_, "RepoTags": [tag], "Size": 1500, "Created": ago(days),
                "Config": {"Labels": {"wjtest.target": target, "wjtest.packages": packages, "wjtest.base": "sha256:base"}}}
    h = "0123456789ab"
    have = [image("i1", f"wjtest-run:run-shop-{h}", "image:python:3.13", 40, "git jq"), image("i2", f"wjtest-run:run-old-{h}", "image:alpine", 40),
            image("i3", f"wjtest-debian-13-xfce:run-app-{h}", "debian-13-xfce", 40), image("i4", f"wjtest-run:run-new-{h}", "image:alpine", 1)]
    tags = [t for x in have for t in x["RepoTags"]]
    listed = "\n".join([*tags, "wjtest-run:kept-r-1", "wjtest-debian-13-xfce:latest", f"other:run-x-{h}"])
    monkeypatch.setattr(env.subprocess, "run", lambda *a, **k: type("R", (), {"returncode": 0, "stdout": listed})())
    monkeypatch.setattr(container, "engine_inspect", lambda e, refs: [x for x in [*have, {"Id": "sha256:base", "Size": 1000}]
                                                                      if x["Id"] in refs or set(x.get("RepoTags", [])) & set(refs)])
    monkeypatch.setattr(envs, "containers_on", lambda e, ids: ["c"] if ids == {"i3"} else [])
    env.used(tags[0], "group db")
    env.used("wjtest-run:run-gone-" + h, "run gone")
    shop = env.run_images("eng")[0]
    assert (shop["name"], shop["on"], shop["packages"], shop["size"], shop["use"]) == ("shop", "python:3.13", ["git", "jq"], 500, "group db")
    assert [x["tag"] for x in env.run_images("eng")] == tags
    with envs.layers_db() as d:
        assert list(d["run_images"]) == tags[:1]                          # one that is gone isn't remembered
    # Used lately, made lately, or with a container: kept.
    assert [x["name"] for x in env.unused_run_images("eng")] == ["old"]


def test_what_was_on_a_setup_thats_gone_goes_in_one(daemon, monkeypatch):  # noqa: F811
    """DELETE /containers/<target>/gone: the tools layers and project images the Docker page
    shows under "one that's gone", each with what's built on it."""
    import asyncio

    from test_daemon import client_for
    from wjtest import util
    from wjtest.containers import envs
    from wjtest.providers import container as cp
    tree = {"bases": [{"id": "b" * 12, "current": True, "setups": [{"id": "5" * 12, "current": True, "projects": []}]}],
            "unplaced": ["myapp-old"]}
    rows = [{"full": "sha256:" + "e" * 64, "parent": "4" * 12, "tweaks": []},          # its setup is gone
            {"full": "sha256:" + "a" * 64, "parent": "5" * 12, "tweaks": []}]          # on the current one
    got = []
    monkeypatch.setattr(util, "engine", lambda any_mode=False: "docker")
    monkeypatch.setattr(cp, "project_images", lambda e, t: [])
    monkeypatch.setattr(cp, "dangling_images", lambda e: [])
    monkeypatch.setattr(cp, "layer_tree", lambda e, t, p, d=None: {**tree, "bases": [dict(b) for b in tree["bases"]]})
    monkeypatch.setattr(envs, "listing", lambda e: {T: [dict(r) for r in rows]})
    monkeypatch.setattr(cp, "remove_branch", lambda e, roots: got.append(roots) or {"removed": roots})

    async def go():
        c, h = await client_for(daemon)
        r = await c.delete(f"/api/v1/containers/{T}/gone", headers=h)
        assert r.status == 200, await r.text()
        assert got == [["sha256:" + "e" * 64, f"wjtest-{T}:myapp-old"]]
        assert (await c.delete("/api/v1/containers/nope/gone", headers=h)).status == 404
        await c.close()
    asyncio.run(go())
