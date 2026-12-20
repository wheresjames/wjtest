"""wjtest run: globs, test reports, masking, the source's files, recipes,
options, the daemon's run records, and a whole run on the host against a daemon."""

import asyncio
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from wjtest import config, util
from wjtest.daemon import runs as runsmod
from wjtest.daemon import server
from wjtest.run import core, recipes, reports, source
from wjtest.run.record import Masker, strip

GIT = ["git", "-c", "user.email=t@t", "-c", "user.name=t"]


def fake_command(argv):
    return [sys.executable, "-c", "print('ran')", *argv]


@pytest.fixture
def daemon(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("WJTEST_CONFIG", str(tmp_path / "cfg" / "wjtest"))
    layout = config.Layout(tmp_path / "home")
    return server.Daemon(layout, capacity_mb=20000, command=fake_command, ui_port=0)


def repo(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q", str(path)], check=True)
    return path


# ---- globs and reports ------------------------------------------------------------------------------

def test_globs():
    m = reports.matches
    assert m("build/libx.so", ["build/*.so"]) and not m("build/sub/libx.so", ["build/*.so"])
    assert m("build/sub/libx.so", ["build/**/*.so"]) and m("build/libx.so", ["build/**/*.so"])
    assert m("a/b/junit-unit.xml", ["junit*.xml"])        # no '/': anywhere, as .gitignore
    assert m("node_modules/x/y.js", ["node_modules/"]) and not m("src/x.js", ["node_modules/"])
    assert m("build-arm/x", ["build-*/"]) and m("x.c", ["[a-z].c"]) and not m("1.c", ["[!0-9].c"])
    assert m("Testing/20261120/Test.xml", ["Testing/*/Test.xml"])


def test_reports(tmp_path):
    (tmp_path / "junit.xml").write_text(
        '<testsuites><testsuite><testcase classname="a" name="ok"/><testcase classname="a" name="bad">'
        '<failure/></testcase><testcase name="err"><error/></testcase><testcase name="s"><skipped/></testcase>'
        '</testsuite></testsuites>')
    (tmp_path / "Test.xml").write_text(
        '<Site><Testing><TestList><Test>./x</Test></TestList><Test Status="passed"><Name>t1</Name></Test>'
        '<Test Status="failed"><Name>t2</Name></Test><Test Status="notrun"><Name>t3</Name></Test></Testing></Site>')
    (tmp_path / "r.tap").write_text("1..4\nok 1 - one\nnot ok 2 - two\nok 3 # SKIP no\nok 4\n")
    (tmp_path / "go.json").write_text('{"Action":"pass","Package":"p","Test":"TestA"}\n'
                                      '{"Action":"fail","Package":"p","Test":"TestB"}\n{"Action":"pass","Package":"p"}\n')
    (tmp_path / "other.xml").write_text("<project/>")
    assert reports.parse(tmp_path / "junit.xml") == {"format": "junit", "passed": 1, "failed": 2, "skipped": 1,
                                                     "failures": ["a.bad", "err"]}
    assert reports.parse(tmp_path / "Test.xml")["failures"] == ["t2"]
    assert reports.parse(tmp_path / "r.tap") == {"format": "tap", "passed": 2, "failed": 1, "skipped": 1,
                                                 "failures": ["two"]}
    assert reports.parse(tmp_path / "go.json")["failures"] == ["p.TestB"]
    assert reports.parse(tmp_path / "other.xml") is None
    s = reports.summarize(sorted(tmp_path.iterdir()))
    assert (s["passed"], s["failed"], s["skipped"], s["reports"]) == (5, 5, 3, 4)
    assert reports.describe(s).startswith("5 passed, 5 failed, 3 skipped (")


def test_masking_and_log_text():
    m = Masker(["hunter22"])
    assert m(b"pass: hun") + m(b"ter22 ok") + m(b"", final=True) == b"pass: *** ok"
    assert strip(b"\x1b[32mgreen\x1b[0m\r\nstep 1\rstep 2\n") == b"green\nstep 2\n"


# ---- source --------------------------------------------------------------------------------------

def test_source_in_git(tmp_path):
    r = repo(tmp_path / "p")
    (r / ".gitignore").write_text("build/\n*.o\n")
    (r / "a.c").write_text("int a;")
    (r / "build").mkdir()
    (r / "build" / "x").write_text("x")
    (r / "a.o").write_text("o")
    subprocess.run([*GIT, "-C", str(r), "add", "-A"], check=True)
    subprocess.run([*GIT, "-C", str(r), "commit", "-qm", "i"], check=True)
    (r / "new.c").write_text("int n;")              # untracked: goes in
    (r / ".wjtest").mkdir()
    (r / ".wjtest" / "r").write_text("results")     # never goes in
    s = source.from_dir(r, ["*.md"])
    assert s.files() == [".gitignore", "a.c", "new.c"]
    assert s.info["commit"] and s.info.get("dirty")
    import io
    import tarfile
    with tarfile.open(fileobj=io.BytesIO(s.tar("p", uid=1234, gid=1234))) as t:
        names = t.getnames()
        assert "p/a.c" in names and t.getmember("p/a.c").uid == 1234


def test_source_without_git(tmp_path):
    d = tmp_path / "q"
    (d / "node_modules" / "x").mkdir(parents=True)
    (d / "node_modules" / "x" / "i.js").write_text("")
    (d / "src").mkdir()
    (d / "src" / "m.c").write_text("")
    s = source.from_dir(d, ["*.tmp"])
    assert s.files() == ["src/m.c"] and not s.info


def test_git_mirror_names(tmp_path):
    layout = config.Layout(tmp_path)
    assert source.mirror_dir(layout, "https://github.com/org/proj.git") == tmp_path / "src/github.com/org/proj.git"
    assert source.mirror_dir(layout, "git@github.com:org/proj.git") == tmp_path / "src/github.com/org/proj.git"
    assert source.repo_name("https://example.com/a/libdemo") == "libdemo"


def test_git_source_checks_out_a_ref(tmp_path):
    up = repo(tmp_path / "up")
    (up / "f").write_text("1")
    subprocess.run([*GIT, "-C", str(up), "add", "-A"], check=True)
    subprocess.run([*GIT, "-C", str(up), "commit", "-qm", "one"], check=True)
    subprocess.run([*GIT, "-C", str(up), "tag", "v1"], check=True)
    (up / "f").write_text("2")
    subprocess.run([*GIT, "-C", str(up), "commit", "-qam", "two"], check=True)
    layout = config.Layout(tmp_path / "home")
    s = source.from_git(layout, f"{up}#v1", tmp_path / "work", [])
    assert (s.root / "f").read_text() == "1" and s.info["ref"] == "v1" and s.name == "up"
    s = source.from_git(layout, str(up), tmp_path / "work", [])   # the mirror again: fetched, not cloned
    assert (s.root / "f").read_text() == "2"


# ---- recipes and options ---------------------------------------------------------------------------

def test_recipes(tmp_path, monkeypatch):
    monkeypatch.setenv("WJTEST_CONFIG", str(tmp_path / "cfg"))
    r = {"source": "/x/libdemo", "on": ["xfce", "fedora-kde"], "command": "cmake -B build",
         "packages": {"apt": ["g++"], "dnf": ["gcc-c++"]}, "on_os": {"windows": {"command": "cmake -B b"}},
         "artifacts": ["build/*.so"], "timeout": "30m"}
    f = recipes.save("libdemo-build", r)
    got = recipes.find("libdemo-build")
    assert f.exists() and {k: v for k, v in got.items() if k != "_from"} == r
    assert recipes.for_dir(Path("/x/libdemo")) == ["libdemo-build"]
    o = core.parse(["libdemo-build", "--on", "win11", "--env", "A=1", "--", "make"])
    assert (o.on, o.command, o.env, o.timeout, o.recipe) == (["win11"], "make", {"A": "1"}, 1800.0, "libdemo-build")
    o = core.parse(["libdemo-build"])
    assert o.command_windows == "cmake -B b" and o.packages == {"apt": ["g++"], "dnf": ["gcc-c++"]}


def test_detection(tmp_path):
    (tmp_path / "CMakeLists.txt").write_text("project(x)\nenable_testing()\n")
    assert "ctest" in recipes.detect(tmp_path)["command"]
    (tmp_path / "CMakeLists.txt").unlink()
    (tmp_path / "package.json").write_text('{"scripts": {"smoketest": "node x.js"}}')
    d = recipes.detect(tmp_path)
    assert d["command"] == "npm install && npm run smoketest" and d["choices"] == ["npm run smoketest"]
    assert recipes.detect(tmp_path / "nothing") is None


def test_command_and_options():
    assert core.split_command(["--on", "x", "--", "make && make check"]) == (["--on", "x"], "make && make check")
    assert core.split_command(["--", "npm", "ci", "&&", "echo", "a b"])[1] == "npm ci && echo 'a b'"
    o = core.parse(["--on", "xfce,host", "--packages", "cmake,g++", "--packages", "git", "--keep", "--", "make"])
    assert o.on == ["xfce", "host"] and o.packages == ["cmake", "g++", "git"] and o.keep == 86400
    assert core.duration("90s") == 90 and core.duration("2h") == 7200


def test_packages_per_family():
    from wjtest.run import env
    assert env.packages_for(["g++", "cmake", "docker"], "dnf") == ["gcc-c++", "cmake", "moby-engine"]
    assert env.packages_for(["git"], "apt") == ["git", "ca-certificates"]
    assert env.packages_for({"apt": ["a"], "dnf": ["b"]}, "dnf") == ["b"]
    df = env.dockerfile("debian:13", ["g++"], "echo hi", 1000, 1000)
    assert "apt-get install" in df and "dnf -y install" in df and "gcc-c++" in df and "runner:x:1000" in df


# ---- the daemon's records ----------------------------------------------------------------------------

async def client_for(d):
    srv = TestServer(server.make_app(d), host="127.0.0.1")
    await srv.start_server()
    d.ui_port = srv.port
    c = TestClient(srv)
    await c.start_server()
    return c, {"Authorization": f"Bearer {d.token}"}


def test_run_records(daemon):
    async def go():
        c, h = await client_for(daemon)
        try:
            r = await c.post("/api/v1/runs", json={"id": "r-abc123", "name": "libdemo", "set": "s1",
                                                    "target": {"kind": "container", "name": "xfce"}},
                             headers={**h, "X-Wjtest-Origin": "cli:pts/3", "X-Wjtest-Project": "libdemo (main)"})
            run = await r.json()
            assert (run["id"], run["state"], run["origin"], run["project"]) == ("r-abc123", "queued", "cli:pts/3",
                                                                                "libdemo (main)")
            assert (await c.post("/api/v1/runs", json={"id": "r-abc123"}, headers=h)).status == 409
            follow = asyncio.ensure_future(c.get("/api/v1/runs/r-abc123/log?follow=1", headers=h))
            await asyncio.sleep(0.1)
            ans = await (await c.post("/api/v1/runs/r-abc123/log", data=b"hello ", headers=h)).json()
            assert ans == {"stop": False}
            await c.patch("/api/v1/runs/r-abc123", json={"state": "running", "user": "evil"}, headers=h)
            assert (await (await c.delete("/api/v1/runs/r-abc123", headers=h)).json()) == {"stopping": True}
            ans = await (await c.post("/api/v1/runs/r-abc123/log", data=b"world", headers=h)).json()
            assert ans == {"stop": True}
            await c.patch("/api/v1/runs/r-abc123", json={"state": "cancelled", "rc": 130,
                                                          "tests": {"passed": 3, "failed": 0}}, headers=h)
            assert await (await follow).text() == "hello world"
            run = await (await c.get("/api/v1/runs/r-abc123", headers=h)).json()
            assert run["state"] == "cancelled" and run["ended"] and run["user"] != "evil" and run["log_bytes"] == 11
            assert [x["id"] for x in await (await c.get("/api/v1/runs?set=s1", headers=h)).json()] == ["r-abc123"]
            assert await (await c.get("/api/v1/runs?project=libdemo", headers=h)).json()
            assert await (await c.get("/api/v1/runs?project=other", headers=h)).json() == []
            assert (await c.delete("/api/v1/runs/r-abc123", headers=h)).status == 200   # ended: deleted
            assert (await c.get("/api/v1/runs/r-abc123", headers=h)).status == 404
            assert not daemon.runs.log_path("r-abc123").exists()
        finally:
            await c.close()
    asyncio.run(go())


def test_runs_lost_kept_and_retention(tmp_path, monkeypatch):
    from wjtest.daemon.store import Store
    now = [1000.0]
    events = []
    st = Store(tmp_path / "s.sqlite")
    r = runsmod.Runs(st, tmp_path / "logs", lambda k, d: events.append(d.get("event")), clock=lambda: now[0])
    r.create({"id": "r-000001"}, "u")
    r.update("r-000001", {"state": "running"})
    now[0] += runsmod.LOST_S + 1
    r.tick()
    assert r.get("r-000001")["state"] == "lost" and "lost" in events
    r.append("r-000001", b"back")                       # it reported again
    assert r.get("r-000001")["state"] == "running"
    r.update("r-000001", {"state": "done"})
    r.update("r-000001", {"kept": None}, alive=False)
    assert r.get("r-000001")["state"] == "done"
    # retention: the newest [node] keep_runs, or younger than keep_runs_days (90)
    from wjtest import config
    config.set_setting("node", "keep_runs", 2)
    for i in range(2, 6):
        now[0] += 1
        r.create({"id": f"r-00000{i}"}, "u")
    assert len(st.runs(100)) == 5                       # all young
    now[0] += runsmod.KEEP_DAYS * 86400
    r.create({"id": "r-000009"}, "u")
    assert [x["id"] for x in st.runs(100)] == ["r-000009", "r-000005"]


def test_run_log_is_capped(tmp_path, monkeypatch):
    from wjtest.daemon.store import Store
    monkeypatch.setattr(runsmod, "LOG_CAP", 4 * 1024 ** 2)
    monkeypatch.setattr(runsmod, "LOG_HEAD", 1024 ** 2)
    r = runsmod.Runs(Store(tmp_path / "s.sqlite"), tmp_path / "logs", lambda *a: None)
    r.create({"id": "r-00000a"}, "u")
    for i in range(12):
        r.append("r-00000a", bytes([65 + i]) * (512 * 1024))
    data = r.log_path("r-00000a").read_bytes()
    assert len(data) <= 4 * 1024 ** 2 and data.startswith(b"A" * 1024) and data.endswith(b"L" * 1024)
    assert data.count(runsmod.MARK) == 1


# ---- a whole run on the host, against a daemon on its Unix socket ------------------------------------

@pytest.fixture
def running(daemon):
    loop = asyncio.new_event_loop()
    ready = threading.Event()

    def serve():
        asyncio.set_event_loop(loop)
        runner = web.AppRunner(server.make_app(daemon))
        loop.run_until_complete(runner.setup())
        loop.run_until_complete(web.UnixSite(runner, util.short_sock(server.socket_path(daemon.layout))).start())
        ready.set()
        loop.run_forever()
        loop.run_until_complete(runner.cleanup())
    t = threading.Thread(target=serve, daemon=True)
    t.start()
    ready.wait(5)
    yield daemon
    loop.call_soon_threadsafe(loop.stop)
    t.join(5)


def test_host_run_is_recorded(running, tmp_path, monkeypatch, capsys):
    d = running
    monkeypatch.setenv("WJTEST_HOME", str(d.layout.root))
    monkeypatch.setenv("MYSECRET", "hunter22")
    r = repo(tmp_path / "proj")
    (r / "t.sh").write_text(
        'echo "on $WJTEST_TARGET, CI=$CI, A=$A, secret $MYSECRET"\nmkdir -p out && echo lib > out/lib.so\n'
        "printf '<testsuite><testcase name=\"a\"/><testcase name=\"b\"><failure/></testcase></testsuite>' > junit.xml\n"
        "exit 3\n")
    monkeypatch.chdir(r)
    core.LOCAL = False
    rc = core.run_set(core.parse(["--on", "host", "--secret", "MYSECRET", "--env", "A=1", "--artifacts", "out/*.so",
                                  "--", "sh t.sh"]), d.layout)
    assert rc == 3
    runs = d.runs.list(10)
    assert len(runs) == 1
    run = runs[0]
    assert (run["state"], run["rc"], run["tests"]["passed"], run["tests"]["failed"]) == ("failed", 3, 1, 1)
    assert run["failures"] == ["b"] and run["artifacts"] == [{"path": "out/lib.so", "bytes": 4}]
    assert run["secrets"] == ["MYSECRET"] and run["env"] == ["A"] and run["source"]["name"] == "proj"
    log = d.runs.log_path(run["id"]).read_text()
    assert "on host, CI=true, A=1, secret ***" in log and "hunter22" not in log
    out = Path(run["dir"])
    assert out.is_relative_to(r / ".wjtest" / "runs") and (out / "artifacts/out/lib.so").exists()
    assert "hunter22" not in (out / "log.txt").read_text() and json.loads((out / "run.json").read_text())["rc"] == 3
    assert ".wjtest/" in (r / ".git" / "info" / "exclude").read_text()
    assert subprocess.run(["git", "-C", str(r), "status", "--porcelain"], capture_output=True,
                          text=True).stdout.count(".wjtest") == 0


def test_stop_from_the_ui_stops_the_command(running, tmp_path, monkeypatch):
    d = running
    monkeypatch.setenv("WJTEST_HOME", str(d.layout.root))
    monkeypatch.chdir(repo(tmp_path / "p"))
    core.LOCAL = False

    def stop_soon():
        for _ in range(100):
            time.sleep(0.1)
            active = [x for x in d.runs.list(5) if x["state"] == "running"]
            if active:
                d.runs.request_stop(active[0]["id"])
                return
    threading.Thread(target=stop_soon, daemon=True).start()
    t0 = time.time()
    rc = core.run_set(core.parse(["--on", "host", "--", "sleep 30"]), d.layout)
    assert rc != 0 and time.time() - t0 < 15
    assert d.runs.list(5)[0]["state"] == "cancelled"


def test_track_records_a_task(running, tmp_path, monkeypatch):
    d = running
    core.LOCAL = False
    rc = core.track(d.layout, "task tests", {"kind": "host", "name": "host"}, ["sh", "-c", "echo task out; exit 2"],
                    tmp_path / "out")
    assert rc == 2
    run = d.runs.list(5)[0]
    assert (run["name"], run["state"], run["rc"]) == ("task tests", "failed", 2)
    assert "task out" in d.runs.log_path(run["id"]).read_text()


def test_runs_command_lists_and_shows(running, tmp_path, monkeypatch, capsys):
    d = running
    monkeypatch.chdir(repo(tmp_path / "p"))
    core.LOCAL = False
    core.run_set(core.parse(["--on", "host", "--", "echo hi"]), d.layout)
    capsys.readouterr()
    assert core.runs_command([], d.layout) == 0
    out = capsys.readouterr().out
    rid = d.runs.list(1)[0]["id"]
    assert rid in out and "done" in out
    assert core.runs_command(["log", rid], d.layout) == 0
    assert "hi" in capsys.readouterr().out
    assert os.path.isdir(d.runs.list(1)[0]["dir"])


# ---- phase R2: runs wjtestd starts, the registry mirror, run again ----------------------------------

def test_options_round_trip():
    opts = {"on": ["xfce", "image:debian:13"], "git": "https://example.com/p.git#v1", "packages": ["cmake", "g++"],
            "env": {"A": "1"}, "artifacts": ["build/*.so"], "timeout": 1800.0, "keep_failed": 86400.0,
            "command": "make && make check", "exclude": ["data/"]}
    o = core.parse(core.to_argv(opts))
    assert (o.on, o.git, o.packages, o.env, o.artifacts, o.timeout, o.keep_failed, o.command, o.exclude) == (
        opts["on"], opts["git"], opts["packages"], opts["env"], opts["artifacts"], 1800.0, 86400.0,
        opts["command"], opts["exclude"])


def test_daemon_starts_runs_within_limits(daemon, monkeypatch, tmp_path):
    async def go():
        c, h = await client_for(daemon)
        try:
            async def job(argv):
                return await c.post("/api/v1/jobs", json={"argv": argv}, headers=h)
            r = await job(["run", "--on", "xfce", "--git", "https://example.com/org/proj.git#main", "--", "make"])
            j = await r.json()
            assert r.status == 200 and j["local"] is False and j["title"] == "run proj on xfce"
            assert j["argv"][-3:] == ["--yes", "--", "make"]
            for argv, why in (
                    (["run", "--on", "xfce", "--", "make"], "git source"),
                    (["run", "--on", "host", "--git", "https://e.com/p", "--", "make"], "never on this host"),
                    (["run", "--on", "xfce", "--src", str(tmp_path / "nope"), "--", "make"], "not a folder"),
                    (["run", "--on", "xfce", "--secret", "HOME", "--git", "https://e.com/p", "--", "make"], "secrets"),
                    (["run", "--on", "xfce", "--git", "git@github.com:o/p.git", "--", "make"], "HTTPS URL")):
                r = await job(argv)
                assert r.status == 409 and why in await r.text(), argv
            # a folder of this computer, for its own user on a node nobody else uses
            src = tmp_path / "proj"
            src.mkdir()
            r = await job(["run", "--on", "xfce", "--src", str(src), "--", "make"])
            j = await r.json()
            assert r.status == 200 and j["title"] == "run proj on xfce" and core.parse(j["argv"][1:]).src == str(src)
            monkeypatch.setattr(daemon, "shared", lambda: True)
            r = await job(["run", "--on", "xfce", "--git", "https://e.com/p", "--", "make"])
            assert r.status == 409 and "daemon_runs = true" in await r.text()
            monkeypatch.setattr(daemon, "shared", lambda: False)
            # the UI's New run
            envs, submit = [], daemon.jobs.submit
            monkeypatch.setattr(daemon.jobs, "submit", lambda *a, **k: (envs.append(k["env"]), submit(*a, **k))[1])
            r = await c.post("/api/v1/runs/start", json={"git": "https://e.com/org/lib", "ref": "v2", "on": ["xfce"],
                                                         "command": "cmake -B b", "packages": "cmake, g++",
                                                         "artifacts": "b/*.so", "keep_failed": True}, headers=h)
            j = await r.json()
            o = core.parse(j["argv"][1:])
            assert (o.git, o.on, o.packages, o.artifacts, o.command, bool(o.keep_failed)) == (
                "https://e.com/org/lib#v2", ["xfce"], ["cmake", "g++"], ["b/*.so"], "cmake -B b", True)
            # its job has the run's project (as run/core.py records it), and so do its leases
            assert j["project"] == "lib (v2)" and envs[-1]["WJTEST_ORIGIN_PROJECT"] == "lib (v2)"
            # Start's folder: run by wjtestd, from where it is
            j = await (await c.post("/api/v1/runs/start", json={"source": str(src), "on": ["xfce"], "command": "make"}, headers=h)).json()
            assert core.parse(j["argv"][1:]).src == str(src) and j["project"] == "proj"
            r = await c.post("/api/v1/runs/start", json={"on": ["xfce"], "command": "make"}, headers=h)
            assert r.status == 409 and "a folder of this computer" in await r.text()
            # run again: a git run with its commit; a directory run only from a terminal
            for rid, src in (("r-000aa1", {"kind": "git", "url": "https://e.com/org/lib", "commit": "abc123", "ref": "v2"}),
                             ("r-000aa2", {"kind": "dir", "path": "/x"})):
                daemon.runs.create({"id": rid, "source": src, "options": {"on": ["xfce"], "command": "make",
                                                                          "git": "https://e.com/org/lib#v2"}}, "u")
                daemon.runs.update(rid, {"state": "done"})
            j = await (await c.post("/api/v1/runs/r-000aa1/again", headers=h)).json()
            assert core.parse(j["argv"][1:]).git == "https://e.com/org/lib#abc123"
            j = await (await c.post("/api/v1/runs/r-000aa1/again", json={"latest": True}, headers=h)).json()
            assert core.parse(j["argv"][1:]).git == "https://e.com/org/lib#v2"
            r = await c.post("/api/v1/runs/r-000aa2/again", headers=h)
            assert r.status == 409 and "wjtest runs again r-000aa2" in await r.text()
        finally:
            await c.close()
    asyncio.run(go())


def test_a_kept_device_is_rebuilt_onto_and_belongs_to_the_newest_run(daemon, monkeypatch):
    """POST /runs/<try>/rebuild: its set's build again (a git source at its ref's newest), tried
    on the device the try kept (attached: installed over); a run that kept no device, 409. A
    device is one run's: the newest to record it."""
    async def go():
        c, h = await client_for(daemon)
        try:
            src = {"kind": "git", "url": "https://e.com/org/app", "commit": "abc123", "ref": "main"}
            daemon.runs.create({"id": "r-0000b1", "set": "s1", "source": src, "target": {"kind": "host", "name": "lab1/host"},
                                "options": {"on": ["lab1/host"], "command": "./gradlew assembleDebug", "keep": 86400.0,
                                            "git": "https://e.com/org/app#abc123"}}, "u")
            daemon.runs.create({"id": "r-0000c1", "set": "s1", "source": {"kind": "none"}, "target": {"kind": "android"},
                                "options": {"no_src": True}}, "u")
            daemon.runs.update("r-0000c1", {"state": "done", "kept": {"device": "android-35", "ref": "lab1/host/emulator-5600"}})
            daemon.runs.update("r-0000b1", {"state": "done"})
            j = await (await c.post("/api/v1/runs/r-0000c1/rebuild", headers=h)).json()
            o = core.parse(j["argv"][1:])
            assert (o.try_on, o.git, o.on, o.command, o.keep) == (
                ["lab1/android-35@host/emulator-5600"], "https://e.com/org/app#main", ["lab1/host"], "./gradlew assembleDebug", None)
            r = await c.post("/api/v1/runs/r-0000b1/rebuild", headers=h)
            assert r.status == 409 and "no Android device" in await r.text()
            # the rebuild's try records the device: the run before lets go of it
            daemon.runs.create({"id": "r-0000c2", "set": "s2", "source": {"kind": "none"}}, "u")
            daemon.runs.update("r-0000c2", {"state": "done", "kept": {"device": "android-35", "ref": "lab1/host/emulator-5600"}})
            assert daemon.runs.get("r-0000c1")["kept"] is None and daemon.runs.get("r-0000c2")["kept"]["ref"] == "lab1/host/emulator-5600"
        finally:
            await c.close()
    asyncio.run(go())


def test_jobs_run_without_local_and_know_their_id(tmp_path):
    from wjtest.daemon.jobs import Jobs
    from wjtest.daemon.store import Store
    seen = []

    def command(argv):
        return ["--local", sys.executable, "-c", "import os; print(os.environ['WJTEST_JOB'])"]
    jobs = Jobs(Store(tmp_path / "s.sqlite"), tmp_path / "logs", lambda *a: seen.append(a), command=command)
    assert jobs._command({"argv": [], "local": False})[0] == sys.executable
    assert jobs._command({"argv": []})[0] == "--local"

    async def go():
        j = jobs.submit(["x"], cwd=str(tmp_path), env={}, title="t", user="u", local=False)
        await jobs.tasks[j["id"]]
        return j["id"]
    jid = asyncio.run(go())
    assert jobs.log_path(jid).read_text().strip() == jid


def test_origin_from_the_daemon(monkeypatch):
    from wjtest import client
    monkeypatch.setenv("WJTEST_ORIGIN", "ui:ab12cd")
    assert client.cli_origin() == "ui:ab12cd"
    # its project: the run's, not the folder's (wjtestd's)
    monkeypatch.setenv("WJTEST_ORIGIN_PROJECT", "lib (v2)")
    assert client.cli_context()["project"] == "lib (v2)"


def test_a_machine_only_a_node_has_is_found_there(monkeypatch, tmp_path):
    """`c-cmake@vm:macos-26` from a computer without macos-26: where placement puts it."""
    from wjtest.catalog import machines
    from wjtest.run.targets import placed
    monkeypatch.setattr(machines, "load_settings", lambda n: {} if n == "debian-13" else None)
    lay = config.Layout(tmp_path)
    to_mac1 = lambda n: f"mac1/{n}"  # noqa: E731
    assert placed("c-cmake@vm:macos-26", lay, to_mac1) == "c-cmake@vm:mac1/macos-26"
    assert placed("vm:macos-26", lay, to_mac1) == "vm:mac1/macos-26"
    assert placed("c-cmake@vm:debian-13", lay, to_mac1) == "c-cmake@vm:debian-13"     # here: stays
    assert placed("c-cmake@vm:lab1/macos-26", lay, to_mac1) == "c-cmake@vm:lab1/macos-26"
    assert placed("docker:debian-13", lay, to_mac1) == "docker:debian-13"

    def nowhere(n):
        raise LookupError("no computer can run it")
    assert placed("c-cmake@vm:macos-26", lay, nowhere) == "c-cmake@vm:macos-26"      # its own error then


def test_linux_packages_dont_count_on_a_nodes_mac_or_windows():
    """An environment on another computer's machine takes nothing on top yet: Linux's packages
    and setup count on Linux only (they're left out elsewhere), each system's own setup there."""
    import types
    from wjtest.run.targets import on_top
    ctx = lambda **k: types.SimpleNamespace(**{"packages": None, "setup": "", "setup_windows": "", "setup_macos": "", **k})  # noqa: E731
    debs = ctx(packages={"apt": ["libsdl2-dev"]}, setup="apt-get update")
    assert on_top("linux", debs) and not on_top("macos", debs) and not on_top("windows", debs)
    assert on_top("macos", ctx(setup_macos="brew install x")) and not on_top("linux", ctx(setup_macos="x"))
    assert on_top("windows", ctx(setup_windows="choco install x"))


def test_docker_in_vms_uses_the_mirror():
    from wjtest.containers import registry
    from wjtest.run.targets import wants_docker
    assert wants_docker(["cmake", "docker"]) and wants_docker({"apt": ["docker.io"]}) and not wants_docker(["git"])
    assert "registry-mirrors" in registry.DOCKER_SETUP and "10.0.2.2:5000" in registry.DOCKER_SETUP
    assert 'usermod -aG docker "${WJTEST_USER:-tester}"' in registry.DOCKER_SETUP


def test_runs_again_from_the_record(running, tmp_path, monkeypatch, capsys):
    d = running
    monkeypatch.chdir(repo(tmp_path / "p"))
    core.LOCAL = False
    core.run_set(core.parse(["--on", "host", "--env", "X=7", "--", "echo x=$X"]), d.layout)
    first = d.runs.list(1)[0]
    assert first["options"]["env"] == {"X": "7"} and first["options"]["command"] == "echo x=$X"
    monkeypatch.chdir(tmp_path)
    assert core.runs_command(["again", first["id"]], d.layout) == 0
    again = d.runs.list(1)[0]
    assert again["id"] != first["id"] and "x=7" in d.runs.log_path(again["id"]).read_text()
    assert again["source"]["path"] == first["source"]["path"]


def _have_image(ref: str) -> bool:
    import shutil
    return bool(shutil.which("docker")) and subprocess.run(["docker", "image", "inspect", ref],
                                                           capture_output=True).returncode == 0


@pytest.mark.skipif(not _have_image("debian:13"), reason="needs docker and the debian:13 image")
def test_a_run_wjtestd_starts_end_to_end(tmp_path, monkeypatch):
    """New run's path for real: a job running `wjtest run --git ... --on image:debian:13`,
    recording itself with the daemon that started it."""
    from wjtest.daemon.jobs import default_command
    monkeypatch.setenv("WJTEST_HOME", str(tmp_path / "h"))
    monkeypatch.setenv("WJTEST_CONFIG", str(tmp_path / "cfg"))
    d = server.Daemon(config.Layout(tmp_path / "h"), capacity_mb=20000, command=default_command, ui_port=0)
    up = repo(tmp_path / "up")
    (up / "hello.sh").write_text("echo hello from $(cat /etc/debian_version)\n")
    subprocess.run([*GIT, "-C", str(up), "add", "-A"], check=True)
    subprocess.run([*GIT, "-C", str(up), "commit", "-qm", "one"], check=True)
    loop = asyncio.new_event_loop()
    ready = threading.Event()

    def serve():
        asyncio.set_event_loop(loop)
        runner = web.AppRunner(server.make_app(d))
        loop.run_until_complete(runner.setup())
        loop.run_until_complete(web.UnixSite(runner, util.short_sock(server.socket_path(d.layout))).start())
        ready.set()
        loop.run_forever()
    threading.Thread(target=serve, daemon=True).start()
    ready.wait(5)
    try:
        from wjtest.client import Client
        c = Client(d.layout)
        job = c.request("POST", "/jobs", {"argv": ["run", "--on", "image:debian:13", "--git", str(up), "--",
                                                   "sh hello.sh"]})
        for _ in range(240):
            j = c.request("GET", f"/jobs/{job['id']}")
            if j["state"] not in ("queued", "running"):
                break
            time.sleep(0.5)
        assert j["state"] == "done", c.request("GET", f"/jobs/{job['id']}/log")
        run = d.runs.list(1)[0]
        assert (run["state"], run["job"], run["source"]["kind"], run["project"]) == ("done", job["id"], "git", "up")
        assert "hello from 13" in d.runs.log_path(run["id"]).read_text()
    finally:
        loop.call_soon_threadsafe(loop.stop)
        out = subprocess.run(["docker", "images", "--format", "{{.Repository}}:{{.Tag}}", "wjtest-run"],
                             capture_output=True, text=True).stdout.split()
        for ref in [x for x in out if x.startswith("wjtest-run:run-up-")]:
            subprocess.run(["docker", "rmi", ref], capture_output=True)


def test_form_options():
    o = server.form_options({"git": "https://e.com/p ", "ref": "v1", "on": ["xfce", "image:debian:13"],
                             "packages": "cmake, g++ make", "artifacts": "a/*.so\nb/*.a", "env": "A=1\nB=x=y",
                             "timeout": "30m", "keep_failed": True, "command": " make "})
    assert (o["git"], o["packages"], o["artifacts"], o["env"], o["timeout"], o["command"]) == (
        "https://e.com/p#v1", ["cmake", "g++", "make"], ["a/*.so", "b/*.a"], {"A": "1", "B": "x=y"}, 1800.0, "make")
    o = server.form_options({"packages": "apt=g++,make dnf=gcc-c++, make"})
    assert o["packages"] == {"apt": ["g++", "make"], "dnf": ["gcc-c++", "make"]}
    assert server.form_options({})["git"] is None


def test_recipes_api(daemon):
    async def go():
        c, h = await client_for(daemon)
        try:
            body = {"git": "https://e.com/org/demolib.git", "ref": "main", "on": ["gnome-wayland"],
                    "command": "cmake -B build && cmake --build build", "packages": "apt=cmake,g++,make dnf=cmake,gcc-c++,make",
                    "artifacts": "build/*.a", "keep_failed": True, "description": "demolib"}
            # Review's As a file: the text Save recipe writes, with nothing written
            pv = await (await c.post("/api/v1/recipes/demolib/preview", json=body, headers=h)).json()
            assert pv["file"].endswith("/demolib.toml") and not pv["exists"] and pv["pack"] is None
            assert 'command = "cmake -B build && cmake --build build"' in pv["text"]
            assert await (await c.get("/api/v1/recipes", headers=h)).json() == []
            pk = await (await c.post("/api/v1/recipes/demolib/preview", json={**body, "files": {"x.sh": "echo"}}, headers=h)).json()
            assert pk["file"].endswith("/demolib/recipe.toml") and pk["files"] == ["x.sh"]
            assert (await c.put("/api/v1/recipes/demolib", json=body, headers=h)).status == 200
            saved = await (await c.post("/api/v1/recipes/demolib/preview", json=body, headers=h)).json()
            assert saved["exists"] and saved["text"] == Path(saved["file"]).read_text() == pv["text"]
            got = {x["name"]: x for x in await (await c.get("/api/v1/recipes", headers=h)).json()}["demolib"]
            assert got["editable"] and got["git"] == body["git"] and got["ref"] == "main"
            assert got["packages"] == {"apt": ["cmake", "g++", "make"], "dnf": ["cmake", "gcc-c++", "make"]}
            assert got["keep_failed"] == "24h" and got["on"] == ["gnome-wayland"]
            j = await (await c.post("/api/v1/recipes/demolib/run", headers=h)).json()
            assert j["argv"][:2] == ["run", "demolib"] and j["local"] is False
            # per-family packages run from Start too: in --recipe-json, back as the recipe had them
            r = await (await c.post("/api/v1/runs/start", json={**body, "on": ["xfce"]}, headers=h)).json()
            back = core.parse(r["argv"][1:])
            assert "--packages" not in r["argv"] and back.packages == got["packages"]
            assert (await c.delete("/api/v1/recipes/demolib", headers=h)).status == 200
            assert await (await c.get("/api/v1/recipes", headers=h)).json() == []
            assert (await c.delete("/api/v1/recipes/demolib", headers=h)).status == 404
        finally:
            await c.close()
    asyncio.run(go())


def test_examples_are_recipes_shipped_with_wjtest(tmp_path, monkeypatch):
    """Start › Examples: each example is a recipe (its [example] apart); example:<name> finds it,
    and a bare name does when no custom recipe has it."""
    monkeypatch.setenv("WJTEST_CONFIG", str(tmp_path / "cfg"))
    ex = recipes.load_examples()
    assert "lite-xl" in ex
    lx = ex["lite-xl"]
    assert "example" not in lx and lx["git"] == "https://github.com/lite-xl/lite-xl" and lx["ref"]
    win = [st for st in lx["steps"] if st.get("os") == "windows"]          # its parts: MSYS2's tools, then the build
    assert [st["name"] for st in win] == ["MSYS2 tools", "build"] and win[0]["cache"] == "layer"
    meta = lx["_example"]
    assert meta["title"] == "Lite XL" and meta["targets"]
    assert {t["os"] for t in meta["targets"]} >= {"linux", "windows"}
    assert recipes.find("example:lite-xl")["_from"] == lx["_from"]
    assert recipes.find("lite-xl")["_from"] == lx["_from"]
    recipes.save("lite-xl", {"git": "https://e.com/mine.git", "command": "make"})
    assert recipes.find("lite-xl")["git"] == "https://e.com/mine.git"           # custom first
    assert recipes.find("example:lite-xl")["_from"] == lx["_from"]
    o = core.from_recipe(lx)
    assert o.steps == lx["steps"] and o.git.endswith("#" + lx["ref"])


def test_every_example_says_what_it_is_and_where_it_runs():
    """Each example: a pinned git source, what it is, what it makes, how to try it, and its
    targets, each with a system Start knows; one that ran there says how long it took."""
    ex = recipes.load_examples()
    assert {"lite-xl", "sl", "cmatrix", "tinyrenderer", "bubbletea", "brogue"} <= set(ex)
    for name, r in ex.items():
        meta = r["_example"]
        steps = r.get("steps") or []
        assert r["git"].startswith("https://") and r["ref"], name
        assert r.get("artifacts") or any(st.get("artifacts") for st in steps), f"{name}: what it makes, brought back"
        assert meta["title"] and meta["summary"] and meta["makes"] and meta["try"] and meta["home"], name
        assert meta["targets"] and r["on"][0] in {t["on"] for t in meta["targets"]}, name
        for t in meta["targets"]:
            assert t["os"] in {"linux", "windows", "macos", "android"} and t["label"], (name, t)
            assert not t.get("tried") or t.get("time"), (name, t)
        if any(t["os"] == "windows" for t in meta["targets"]):
            assert (r.get("on_os") or {}).get("windows", {}).get("command") \
                or any("windows" in [st.get("os") or "windows"][0] for st in steps), f"{name}: a Windows target needs a PowerShell command"
        if any(t["os"] == "android" for t in meta["targets"]):
            # Built on Linux, its APK tried on a device: [install] android, [stages] try one.
            from wjtest.mobile import android
            assert (r.get("install") or {}).get("android"), f"{name}: an Android target names its APK"
            assert any(android.parse(x) for x in (r.get("stages") or {}).get("try") or []), f"{name}: tried on a device"


def test_examples_use_only_built_in_environments():
    """An example's targets name environments wjtest ships (envs.toml), nothing of a user's."""
    import tomllib
    from wjtest.containers import envs
    builtin = set(tomllib.loads(envs.BUILTIN_ENVS.read_text()))
    for name, r in recipes.load_examples().items():
        for t in r["_example"]["targets"]:
            env = t["on"].rpartition("@")[0]
            for part in env.replace("@", "+").split("+") if env else []:
                assert part in builtin, f"{name}: {t['on']}: {part} isn't a built-in environment"


def test_examples_api(daemon):
    async def go():
        c, h = await client_for(daemon)
        try:
            got = {x["name"]: x for x in await (await c.get("/api/v1/examples", headers=h)).json()}["lite-xl"]
            assert got["example"]["title"] == "Lite XL" and got["git"] and got["from"].endswith("lite-xl.toml")
            assert {t["os"] for t in got["example"]["targets"]} >= {"linux", "windows"}
            assert any(st.get("os") == "windows" for st in got["steps"])    # what the Plan fills in
            assert (await c.post("/api/v1/examples/lite-xl/run", json={}, headers=h)).status in (404, 405)
        finally:
            await c.close()
    asyncio.run(go())

def test_windows_setup_and_command_from_the_form_to_the_run(daemon, tmp_path, monkeypatch):
    """Start's form (and so an example, or a recipe opened there) carries a recipe's [on_os.windows]:
    to `wjtest run --windows-setup/--windows-command`, and into a recipe saved from it."""
    o = server.form_options({"git": "https://e.com/x.git", "command": "make", "setup_windows": "choco install x ",
                             "command_windows": " msbuild "})
    assert o["setup_windows"] == "choco install x" and o["command_windows"] == "msbuild"
    argv = core.to_argv(o)
    assert argv[argv.index("--windows-setup") + 1] == "choco install x"
    assert argv[argv.index("--windows-command") + 1] == "msbuild" and argv[-2:] == ["--", "make"]
    back = core.parse(argv)
    assert (back.setup_windows, back.command_windows, back.command) == ("choco install x", "msbuild", "make")
    assert core.parse(["--on", "x", "--windows-command", "dir"]).command_windows == "dir"
    assert core.to_argv(back.recorded())[-2:] == ["--", "make"] and "--windows-setup" in core.to_argv(back.recorded())

    async def go():
        c, h = await client_for(daemon)
        try:
            body = {"git": "https://e.com/org/demolib.git", "on": ["windows-11"], "command": "make",
                    "setup_windows": "choco install cmake", "command_windows": "cmake -B build"}
            assert (await c.put("/api/v1/recipes/mine", json=body, headers=h)).status == 200
            got = {x["name"]: x for x in await (await c.get("/api/v1/recipes", headers=h)).json()}["mine"]
            assert got["on_os"] == {"windows": {"setup": "choco install cmake", "command": "cmake -B build"}}
            r = recipes.find("mine")
            assert core.from_recipe(r).setup_windows == "choco install cmake"
            # A Windows command alone is a command
            j = await c.post("/api/v1/runs/start", json={**body, "command": ""}, headers=h)
            assert j.status == 200, await j.text()
            assert "--windows-command" in (await j.json())["argv"]
        finally:
            await c.close()
    asyncio.run(go())

def test_builds_wait_their_turn_in_the_order_they_came(tmp_path):
    """At most so many image builds at once ([host] builds): the rest queue, first come first,
    each saying how many are before it; one cancelled while it waits leaves the line."""
    from wjtest.daemon.jobs import Jobs
    from wjtest.daemon.store import Store
    started = []

    def command(argv):
        return [sys.executable, "-c", "import time; time.sleep(0.3)"]
    jobs = Jobs(Store(tmp_path / "s.sqlite"), tmp_path / "logs", lambda *a: None, command=command, pools={"build": 2})

    async def go():
        sub = lambda n, **kw: jobs.submit([n], cwd=str(tmp_path), env={}, title=n, user="u", **kw)  # noqa: E731
        js = [sub(f"b{i}", pool="build") for i in range(5)]
        other = sub("down", locks=["vm:x"])               # not a build: never waits for one
        await asyncio.sleep(0.15)
        state = {j["title"]: (j["state"], j["note"]) for j in js + [other]}
        assert [state[f"b{i}"][0] for i in range(5)] == ["running", "running", "queued", "queued", "queued"]
        assert state["b2"][1] == "waiting: 2 builds at a time (next)"
        assert state["b4"][1] == "waiting: 2 builds at a time (2 more before it)"
        assert state["down"][0] == "running"
        assert jobs.cancel(js[3]["id"])                   # b3 leaves the line
        await asyncio.sleep(0)
        assert js[4]["note"] == "waiting: 2 builds at a time (1 more before it)"
        while any(j["state"] in ("queued", "running") for j in js):
            started.append(sorted(j["title"] for j in js if j["state"] == "running"))
            assert len(started[-1]) <= 2
            await asyncio.sleep(0.02)
        await asyncio.gather(*jobs.tasks.values())
        return [(j["title"], j["state"], j["started"]) for j in js]
    out = asyncio.run(go())
    assert [s for _, s, _ in out] == ["done", "done", "done", "cancelled", "done"]
    order = sorted((t for t in out if t[2]), key=lambda t: t[2])
    assert [t[0] for t in order] == ["b0", "b1", "b2", "b4"]
    assert not jobs.in_pool["build"] and not jobs.waiting["build"]


def test_a_vm_runs_release_waits_out_its_own_hold_on_a_node(monkeypatch):
    """The run's hold closes just before the release; on a node that news comes through this
    computer's daemon and can land second, so a 'held' refusal is asked again; others aren't."""
    from wjtest.client import DaemonError
    from wjtest.run import targets
    monkeypatch.setattr(targets.time, "sleep", lambda s: None)

    class C:
        def __init__(self, refusals):
            self.refusals, self.calls = list(refusals), 0

        def request(self, method, path):
            self.calls += 1
            if self.refusals:
                raise DaemonError(409, self.refusals.pop(0))
            return {"jobs": []}

    vm = object.__new__(targets.VM)
    vm.at, vm.lease = "/nodes/winwsl", {"id": "l-1"}
    held = "debian-console/l-1 is held by devbox (run wjtest); force it to release anyway"
    vm.c = C([held, held])
    assert vm.release_lease() == {"jobs": []} and vm.c.calls == 3
    vm.c = C(["no lease l-1"])
    with pytest.raises(DaemonError):
        vm.release_lease()
    assert vm.c.calls == 1
    vm.c = C([held] * 1000)
    with pytest.raises(DaemonError):
        vm.release_lease(wait_s=0)


def test_a_stopped_run_still_shuts_its_vm_down():
    """It waits for the shutdown and doesn't cancel it (the VM stayed running, without a lease)."""
    import threading
    from types import SimpleNamespace

    from wjtest.run import targets
    sent, states = [], iter(["running", "done"])

    class C:
        def request(self, method, path, *a, **k):
            sent.append((method, path))
            return {"jobs": ["j-1"]} if "leases" in path else {"state": next(states), "rc": 0}
    vm = targets.VM.__new__(targets.VM)
    vm.c, vm.at, vm.lease, vm.node, vm.ref = C(), "", {"id": "l-1"}, None, "m/l-1"
    vm.stack = SimpleNamespace(close=lambda: None)
    stopping = threading.Event()
    stopping.set()
    vm.finish(SimpleNamespace(stopping=stopping, sink=None), False)
    assert ("DELETE", "/leases/l-1") in sent and ("DELETE", "/jobs/j-1") not in sent


# ---- a command on Windows -------------------------------------------------------------------------

def test_a_windows_command_travels_in_a_file(monkeypatch, tmp_path):
    from types import SimpleNamespace as NS
    from wjtest.run import targets
    sent, argv = {}, []
    vm = targets.VM.__new__(targets.VM)
    vm.os, vm.work = "windows", r"C:\src\it's"

    class Guest:
        def scp(self, src, dest):
            sent[dest.partition(":")[2]] = open(src, "rb").read().decode()
            return True

        def argv(self, remote, tty):
            argv.append(remote)
            return ["true"]
    vm.vm = Guest()
    made = NS()
    monkeypatch.setattr(targets, "WindowsProc", lambda *a, **k: made)
    vm.vm.ssh_out = lambda c: "7\r\n" if ".wjtest-status-r-1" in c else ""
    ctx = NS(rid="r-1", secret_values={"TOKEN": "a'b\u2019c\"d"}, base_vars=lambda: {"CI": "true"})
    vm.proc(ctx, 'echo "two words"')
    env, cmd = sent[".wjtest-env-r-1.ps1"], sent[".wjtest-run-r-1.ps1"]
    assert "$env:TOKEN = 'a''b\u2019\u2019c\"d'" in env and "$env:CI = 'true'" in env
    assert cmd.startswith('echo "two words"\n') and cmd.endswith("exit 0\n")
    remote, = argv
    assert '"' not in remote and "TOKEN" not in remote and "two words" not in remote
    assert made.status().strip() == "7"
    assert ". 'C:" not in remote                            # never a script file run as one: Windows blocks it
    assert remote.index("Remove-Item") < remote.index("Invoke-Expression") and r"'C:\src\it''s'" in remote


@pytest.mark.parametrize("wrote, ssh, want", [("3\r\n", 0, 3), ("0\r\n", 0, 0), ("", 0, 1), ("", 255, 255), ("-1073741510", 0, -1073741510)])
def test_a_windows_commands_status_is_what_it_wrote(monkeypatch, wrote, ssh, want):
    # Windows' SSH says 0 for whatever runs through a terminal.
    from wjtest.run import targets
    monkeypatch.setattr(targets.Proc, "pump", lambda self, sink: ssh)
    p = targets.WindowsProc.__new__(targets.WindowsProc)
    p.status = lambda: wrote
    assert p.pump(None) == want


def test_a_windows_task_reports_its_real_status(tmp_path, monkeypatch):
    from types import SimpleNamespace as NS
    from wjtest.cli import guestcmds
    from wjtest import reporting
    from wjtest.run import targets
    made = {}

    class P:
        p = NS(poll=lambda: 0)

        def pump(self, sink):
            return 5

    def proc(vm, command, rid, variables=None, work=""):
        made.update(command=command, rid=rid, work=work)
        return P()
    monkeypatch.setattr(targets, "windows_proc", proc)
    monkeypatch.setattr(reporting, "finish", lambda *a, **k: None)
    monkeypatch.setattr(core, "LOCAL", True)
    vm = NS(g=NS(ref="win/a", name="win", os="windows", windows=True), argv=lambda c, tty: ["true"])
    monkeypatch.setattr(guestcmds, "running_vm", lambda name, layout: vm)
    proj = NS(root=tmp_path, tasks=lambda: {"t": {"command": 'echo "a b"'}}, run_dir=lambda i: tmp_path / i,
              values=lambda os_, sec=None, **names: names)
    assert guestcmds.task("t", "win/a", proj, None, []) == 5
    assert made["command"] == 'echo "a b"' and made["rid"].startswith("r-") and made["work"] == ""


def test_stopping_wjtestd_ends_its_jobs(tmp_path):
    """Jobs.shutdown: a running job gets Ctrl+C (one that ignores it is made to end), a queued
    one is cancelled; none is left running once the daemon has gone."""
    from wjtest.daemon.jobs import Jobs
    from wjtest.daemon.store import Store
    stubborn = "import signal, time; signal.signal(signal.SIGINT, signal.SIG_IGN); print('up', flush=True); time.sleep(60)"

    def command(argv):
        return [sys.executable, "-c", stubborn if argv == ["stubborn"] else "import time; time.sleep(60)"]
    jobs = Jobs(Store(tmp_path / "s.sqlite"), tmp_path / "logs", lambda *a: None, command=command)

    async def go():
        sub = lambda n, **kw: jobs.submit([n], cwd=str(tmp_path), env={}, title=n, user="u", **kw)  # noqa: E731
        a, b = sub("plain", locks=["vm:x"]), sub("stubborn")
        c = sub("queued", locks=["vm:x"])                  # waits for a's lock
        for _ in range(100):
            if b"up" in jobs.log_path(b["id"]).read_bytes() and a["state"] == "running":
                break
            await asyncio.sleep(0.05)
        t0 = time.time()
        await jobs.shutdown(grace_s=1)
        return a, b, c, time.time() - t0
    a, b, c, took = asyncio.run(go())
    assert (a["state"], b["state"], c["state"]) == ("cancelled", "cancelled", "cancelled")
    assert not jobs.tasks and not jobs.procs and not jobs.cancelled and took < 5


def test_emit_from_a_worker_thread_reaches_the_ui(daemon):
    """A handler's run_in_executor work (discarding a run) emits from a worker thread: the event
    is still sent to the open websockets, from the event loop (it raised 'no current event loop')."""
    async def go():
        daemon.loop = asyncio.get_running_loop()
        sent = []

        class Socket:
            closed = False

            async def send_str(self, msg):
                sent.append((json.loads(msg), threading.current_thread() is threading.main_thread()))

        daemon.sockets.add(Socket())
        await daemon.loop.run_in_executor(None, daemon._emit, "run", {"event": "update", "id": "r-1"})
        for _ in range(50):
            if sent:
                break
            await asyncio.sleep(0.01)
        return sent
    sent = asyncio.run(go())
    assert [(m["kind"], m["id"]) for m, _ in sent] == [("run", "r-1")]
    assert sent[0][1]                       # written from the loop's thread


def test_steps_run_in_order_on_the_host(running, tmp_path, monkeypatch):
    d = running
    monkeypatch.setenv("WJTEST_HOME", str(d.layout.root))
    r = repo(tmp_path / "proj")
    (r / "sub").mkdir()
    monkeypatch.chdir(r)
    core.LOCAL = False
    steps = [{"name": "lint", "run": "echo linting; exit 4", "continue": True},
             {"name": "build", "run": "echo in $(basename $PWD) $V; false; echo not-here", "dir": "sub", "env": {"V": "{os}"}},
             {"name": "test", "run": "echo never"},
             {"name": "tidy", "run": "echo tidied", "always": True}]
    rc = core.run_set(core.parse(["--on", "host", "--recipe-json", json.dumps({"steps": steps})]), d.layout)
    assert rc == 1
    run = d.runs.list(10)[0]
    log = d.runs.log_path(run["id"]).read_text()
    assert "linting" in log and "lint failed (exit 4)" in log and "in sub linux" in log
    assert "\nnot-here" not in log and "\nnever" not in log and "test: not run" in log and "\ntidied" in log


def test_start_saves_steps_toolsets_and_a_packs_files(daemon):
    async def go():
        c, h = await client_for(daemon)
        try:
            body = {"git": "https://e.com/org/app.git", "on": ["debian-13"], "toolsets": "go, node",
                    "params": "version=1.2\n", "steps": [{"name": "build", "script": "build.sh", "shell": ""}],
                    "on_os": {"windows": {"toolsets": ["go", "msys2"]}}, "command_windows": "make win",
                    "install": {"windows": "*.exe"}, "try": {"window": "App"}, "files": {"build.sh": "make\n"}}
            assert (await c.put("/api/v1/recipes/app", json=body, headers=h)).status == 200
            got = {x["name"]: x for x in await (await c.get("/api/v1/recipes", headers=h)).json()}["app"]
            assert got["toolsets"] == ["go", "node"] and got["params"] == {"version": "1.2"} and got["schema"] == 2
            assert got["steps"] == [{"name": "build", "script": "build.sh"}] and got["files"] == ["build.sh"]
            assert got["on_os"]["windows"] == {"toolsets": ["go", "msys2"], "command": "make win"}
            f = await (await c.get("/api/v1/recipes/app/files/build.sh", headers=h)).json()
            assert f["text"] == "make\n" and f["editable"]
            assert (await c.get("/api/v1/recipes/app/files/..%2Fx", headers=h)).status == 404
            # A run from the form: the steps travel to the CLI as a recipe would have them.
            j = await (await c.post("/api/v1/runs/start", json={k: v for k, v in body.items() if k != "files"},
                                    headers=h)).json()
            a = j["argv"]
            extra = json.loads(a[a.index("--recipe-json") + 1])
            assert extra["steps"][0]["script"] == "build.sh" and a[a.index("--toolsets") + 1] == "go,node"
            assert (await c.delete("/api/v1/recipes/app", headers=h)).status == 200
            assert (await (await c.get("/api/v1/templates", headers=h)).json())[0]["name"] == "cmake"
        finally:
            await c.close()
    asyncio.run(go())


def test_a_key_under_packages_is_said_not_taken(tmp_path, monkeypatch, capsys):
    """TOML puts a key written after [packages] in that table: a command there would be no
    command at all, so it's said and left out of the packages."""
    monkeypatch.setenv("WJTEST_CONFIG", str(tmp_path / "cfg"))
    r = recipes._check("x", {"git": "https://e.com/x.git", "packages": {"apt": ["gcc"], "brew": ["sdl2"], "command": "make"}}, "x.toml")
    assert r["packages"] == {"apt": ["gcc"], "brew": ["sdl2"]}
    assert "[packages] has command" in capsys.readouterr().err


def test_a_submodules_own_submodules_go_in(tmp_path, monkeypatch):
    """A source's files: its submodules' files, and theirs (glslViewer's vera has GLFW)."""
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", "protocol.file.allow")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", "always")
    def repo(name, files, subs=()):
        d = tmp_path / name
        d.mkdir()
        g = lambda *a: subprocess.run(  # noqa: E731
            ["git", "-C", str(d), "-c", "user.name=t", "-c", "user.email=t@e", *a],
                                      check=True, capture_output=True)
        g("init", "-q")
        for f in files:
            (d / f).write_text(f)
        for path, src in subs:
            g("submodule", "add", "-q", str(src), path)
        g("add", "-A")
        g("commit", "-qm", "x")
        return d
    inner = repo("inner", ["deep.c"])
    mid = repo("mid", ["mid.c"], [("deps/inner", inner), ("deps/skipped", inner)])
    outer = repo("outer", ["main.c"], [("deps/mid", mid)])
    subprocess.run(["git", "-C", str(outer), "submodule", "update", "--init", "--recursive", "-q"], check=True)
    # One not checked out lists itself as "./" (TIC-80's quickjs and its test262): nothing of it.
    subprocess.run(["git", "-C", str(outer / "deps" / "mid"), "submodule", "deinit", "-f", "deps/skipped"],
                   check=True, capture_output=True)
    src = source.Source("git", outer, "outer", git_root=outer)
    assert {"main.c", "deps/mid/mid.c", "deps/mid/deps/inner/deep.c"} <= set(src.files())
    assert "deps/mid" not in src.files() and "deps/mid/deps/inner" not in src.files()
    assert not [f for f in src.files() if f.startswith("deps/mid/deps/skipped")]


def test_a_long_setup_is_a_command_not_a_file(tmp_path):
    """--setup FILE|CMD: a command longer than a file name can be (an MSYS2 pacman line) is the
    command, not an error; a file's text is read."""
    from wjtest.run import env as envmod
    long = "& C:\\tools\\msys2\\msys2.cmd 'pacman -S " + "mingw-w64-ucrt-x86_64-x " * 20 + "'\nif ($LASTEXITCODE) { exit 1 }"
    assert envmod.read_setup(long) == long + "\n"
    assert envmod.read_setup("x" * 300) == "x" * 300 + "\n"
    f = tmp_path / "setup.sh"
    f.write_text("apt-get install -y jq\n")
    assert envmod.read_setup(str(f)) == "apt-get install -y jq\n"


def test_a_sequence_runs_in_order_and_stops_at_a_failure(tmp_path, monkeypatch):
    """A sequence in wjtestd: each run a job, queued at once; each starts when the one before
    passes; one that fails leaves the rest not started, saying why."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("WJTEST_CONFIG", str(tmp_path / "cfg" / "wjtest"))
    started = []

    def command(argv):
        started.append(argv)
        return [sys.executable, "-c", f"import sys; sys.exit(3 if {'fails' in argv[-1]!r} else 0)"]
    d = server.Daemon(config.Layout(tmp_path / "home"), capacity_mb=20000, command=command, ui_port=0)
    from wjtest.run import recipes

    async def go():
        c, h = await client_for(d)
        try:
            git = "https://e.com/org/lib"
            r = await c.post("/api/v1/runs/sequence", json={"name": "lib", "items": [
                {"git": git, "on": ["xfce"], "command": "make", "title": "build"},
                {"git": git, "on": ["xfce"], "command": "fails", "title": "tests"},
                {"git": git, "on": ["xfce"], "command": "make install", "title": "installer"}]}, headers=h)
            jobs = await r.json()
            assert r.status == 200 and [j["sequence"]["n"] for j in jobs] == [1, 2, 3]
            assert jobs[0]["title"] == "lib 1/3: run lib on xfce" and jobs[2]["sequence"]["title"] == "installer"
            await asyncio.gather(*[t for t in list(d.jobs.tasks.values())], return_exceptions=True)
            got = [d.jobs.get(j["id"]) for j in jobs]
            assert [g["state"] for g in got] == ["done", "failed", "cancelled"]
            assert got[2]["note"] == "not started: run 2 (tests) failed" and len(started) == 2
            # each run is checked before any is queued
            r = await c.post("/api/v1/runs/sequence", json={"items": [{"git": git, "on": ["xfce"], "command": "a"},
                                                                    {"on": ["xfce"], "command": "b", "title": "two"}]}, headers=h)
            assert r.status == 409 and "two: a git URL" in await r.text()
            # a saved sequence: a job for each of its runs (wjtest run NAME --part N)
            recipes.save("rel", {"git": git, "sequence": [{"name": "a", "on": ["xfce"], "command": "make"},
                                                          {"name": "b", "on": ["xfce"], "command": "make check"}]})
            jobs = await (await c.post("/api/v1/recipes/rel/run", headers=h)).json()
            assert [j["argv"][1:4] for j in jobs] == [["rel", "--part", "1"], ["rel", "--part", "2"]]
            assert [j["sequence"]["title"] for j in jobs] == ["a", "b"]
            await asyncio.gather(*[t for t in list(d.jobs.tasks.values())], return_exceptions=True)
        finally:
            await c.close()
    asyncio.run(go())


def test_sigterm_stops_a_run_as_ctrl_c_does():
    """kill, a service manager or an MCP cancel (SIGTERM) gets the run's stop handler, as Ctrl+C
    does: its leases released, not left until their idle time; the old handlers come back."""
    import signal

    from wjtest.run import core
    seen = []
    before = signal.getsignal(signal.SIGTERM), signal.getsignal(signal.SIGINT)
    old = core._on_stop(lambda sig, _f: seen.append(sig))
    try:
        signal.raise_signal(signal.SIGTERM)
        signal.raise_signal(signal.SIGINT)
    finally:
        core._restore(old)
    assert seen == [signal.SIGTERM, signal.SIGINT]
    assert (signal.getsignal(signal.SIGTERM), signal.getsignal(signal.SIGINT)) == before


def test_prompts_nobody_can_answer_are_recognised():
    from wjtest.run.record import waiting_prompt
    for text in (b"[sudo] password for runner: ", b"building\r\nPassword:", b"Enter passphrase for key '/k': ",
                 b"Are you sure you want to continue connecting (yes/no/[fingerprint])? ", b"\x1b[1mPassword:\x1b[0m "):
        assert waiting_prompt(text), text
    for text in (b"Password: ok\r\n", b"using the password from $PW\n", b"[100%] Linking\r\n", b""):
        assert not waiting_prompt(text), text


@pytest.mark.skipif(sys.platform == "win32", reason="a pty")
def test_a_command_waiting_at_a_password_prompt_is_stopped(monkeypatch):
    """Output stopped at a password prompt (sudo asks on the terminal, not stdin): said, and the
    command stopped, not left waiting for an answer nobody types; quiet output elsewhere isn't."""
    from wjtest.run import record
    monkeypatch.setattr(record, "PROMPT_QUIET_S", 0.5)

    class Sink:
        def __init__(self):
            self.out, self.notes = b"", []

        def write(self, data, final=False):
            self.out += data

        def note(self, text):
            self.notes.append(text)

    s = Sink()
    p = record.Proc([sys.executable, "-c", "import sys, time; sys.stdout.write('[sudo] password for runner: '); "
                                           "sys.stdout.flush(); time.sleep(60)"])
    t0 = time.monotonic()
    rc = p.pump(s)
    assert time.monotonic() - t0 < 15 and rc != 0
    assert p.waiting == "[sudo] password for runner:" and "nobody can type" in s.notes[0]

    s = Sink()
    p = record.Proc([sys.executable, "-c", "import time; print('working', flush=True); time.sleep(1.5); print('done')"])
    assert p.pump(s) == 0 and not p.waiting and not s.notes and b"done" in s.out


def test_sudo_gives_the_run_user_passwordless_sudo_in_its_image(monkeypatch):
    """--sudo (or sudo = true): the run image installs sudo where it's missing, makes the
    user's account usable (not locked: sudo's PAM account check) and adds a NOPASSWD rule; its
    own tag, so a run without it keeps its image."""
    from wjtest.run import core, env, options
    plain = env.dockerfile("img", None, None, 1000, 1000)
    with_sudo = env.dockerfile("img", None, None, 1000, 1000, sudo=True)
    assert "sudoers" not in plain and with_sudo.startswith(plain[:-1])
    rule = with_sudo.splitlines()[-1]
    assert "command -v sudo" in rule and "apt-get install" in rule and "pacman -Sy" in rule
    assert "$3 == 1000" in rule and "$u:*:" in rule and "NOPASSWD: ALL" in rule and "chmod 0440" in rule
    monkeypatch.setattr("wjtest.providers.container.image_id", lambda e, ref: "sha256:b")
    tags = {env.image_tag("docker", "img", "t", "n", None, None, 1000, 1000, sudo=s) for s in (False, True)}
    assert len(tags) == 2 and env.image_tag("docker", "img", "t", "n", None, None, 1000, 1000) in tags
    o = core.Opts()
    options.from_recipe(o, {"sudo": True}, core.duration)
    assert o.sudo and "sudo" in options.RECIPE_KEYS


def test_check_formula_is_a_last_step_on_macos(tmp_path):
    """--check-formula (recipe check_formula): a last step on macOS targets, check-formula.sh
    with FORMULA (and FORMULA_SOURCE); Homebrew in the run's tools; recipe keys too."""
    from wjtest.run import core, options, spec
    st = core.formula_step("Formula/x.rb", "dist/x-*.tar.gz")
    assert st.name == "check-formula" and st.shell == "sh"
    assert st.env == {"FORMULA": "Formula/x.rb", "FORMULA_SOURCE": "dist/x-*.tar.gz"}
    assert "brew tap-new --no-git" in st.run and "brew audit --strict" in st.run and "brew linkage --test" in st.run
    assert core.formula_step("Formula/x.rb").env == {"FORMULA": "Formula/x.rb"}
    text, shell = spec.command_for(st, "macos")
    assert text.startswith("export FORMULA=Formula/x.rb\nexport FORMULA_SOURCE='dist/x-*.tar.gz'\n") and shell == "sh"
    o = core.Opts()
    options.from_recipe(o, {"check_formula": "Formula/x.rb", "formula_source": "x.tar.gz"}, core.duration)
    assert (o.check_formula, o.formula_source) == ("Formula/x.rb", "x.tar.gz")
