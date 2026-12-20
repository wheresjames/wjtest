"""--on <node>/host and <node>/<env>@host here (run/targets.py: NodeHost): which names are one,
what's sent to the node for each command, and what comes back. The node's side is
test_remote.py's (test_a_run_on_the_nodes_own_computer)."""

import io
import json
import tarfile

import pytest

from wjtest import config, ui
from wjtest.run import nodehost, targets


@pytest.fixture
def node(tmp_path):
    layout = config.Layout(tmp_path / "home")
    d = layout.root / "nodes" / "lab1"
    d.mkdir(parents=True)
    (d / "node.json").write_text(json.dumps({"name": "lab1", "address": "127.0.0.1:1", "fingerprint": "x"}))
    return layout


class FakeClient:
    def __init__(self, *a, **k):
        self.calls = []
        self.files = {"now": 100.0, "src": [["hello.txt", 50.0], ["junit.xml", 150.0], ["build/app", 150.0]],
                      "out": [["log.txt", 150.0]]}

    def ensure(self):
        return self

    def request(self, method, path, body=None, timeout=None):
        self.calls.append((method, path, body))
        if path.endswith("/info"):
            return {"system": {"os": "macos"}}
        if "/uploads" in path:
            return {"id": "u-1"}
        if path.endswith("/hostwork"):
            return {"id": "w-1", "path": "/node/host-work/w-1/src", "run": "r-node1"}
        if path.endswith("/command"):
            return {"token": "abc"}
        if path.endswith("/files"):
            return self.files
        if path.endswith("/fetch"):
            buf = io.BytesIO()
            with tarfile.open(fileobj=buf, mode="w") as t:
                for rel in body["files"]:
                    data = f"{rel}\n".encode()
                    x = tarfile.TarInfo(rel)
                    x.size = len(data)
                    t.addfile(x, io.BytesIO(data))
            return buf.getvalue()
        if method == "GET":
            return {"now": 120.0}
        return {}


def test_which_names_are_a_nodes_computer(node):
    assert nodehost.parse("lab1/host", node) == ("lab1", "host")
    assert nodehost.parse("lab1/c-cmake@host", node) == ("lab1", "c-cmake@host")
    assert nodehost.parse("lab1/debian-13-xfce", node) is None          # a VM there
    assert nodehost.parse("nope/host", node) is None                    # not a node
    assert nodehost.parse("lab1/@host", node) is None
    assert nodehost.parse("host", node) is None and nodehost.parse("c-cmake@host", node) is None


def test_a_run_there_sends_the_source_and_each_command(node, monkeypatch, tmp_path):
    from wjtest import client
    monkeypatch.setattr(client, "Client", FakeClient)
    t = targets.resolve("lab1/c-cmake@host", node)
    assert isinstance(t, targets.NodeHost) and t.os == "macos" and t.local == "c-cmake@host" and t.name == "lab1/c-cmake@host"
    assert t.request() is None                                          # the node resolves its environments

    class Ctx:
        class source:
            root = None
        class sink:
            notes = []
            @classmethod
            def note(cls, x):
                cls.notes.append(x)
        secret_values = {"TOKEN": "s3cret"}
        name = "hello"
        cache_key = "proj"
        rid = "r-1"
        artifacts = ["build/*"]
        reports = ["*.xml"]
        out = tmp_path / "out"

        def base_vars(self):
            return {"WJTEST_RUN": "r-1", "X": "1"}

        def shell_path(self):
            return "sh"
    ctx = Ctx()
    t.tools = ["ninja"]
    t.start(ctx)
    assert t.wid == "w-1" and "on lab1: /node/host-work/w-1/src" in Ctx.sink.notes[0] and "run r-node1" in Ctx.sink.notes[0]
    made = next(b for m, path, b in t.c.calls if path == "/nodes/lab1/hostwork")
    assert made == {"upload": "u-1", "spec": "c-cmake@host", "name": "hello", "rid": "r-1"}
    p = t.proc(ctx, "cmake --version")
    sent = next(b for m, path, b in t.c.calls if path.endswith("/command"))
    assert sent["spec"] == "c-cmake@host" and sent["tools"] == ["ninja"] and sent["command"] == "cmake --version"
    assert sent["vars"] == {"WJTEST_RUN": "r-1", "X": "1", "TOKEN": "s3cret"} and sent["cache_key"] == "proj"
    assert sent["secrets"] == ["TOKEN"]                                         # masked in the node's record
    assert p.p.args[-4:] == ["relay-run", "lab1", "w-1", "abc"]                 # no secret on its command line
    p.p.kill()
    # What comes back: artifacts by pattern and all of WJTEST_OUT; reports written since mark.
    t.mark(ctx)
    arts, reps = t.collect(ctx)
    assert sorted(a["path"] for a in arts) == ["build/app", "log.txt"]
    assert [r.name for r in reps] == ["junit.xml"] and reps[0].read_text() == "src/junit.xml\n"
    t.finish(ctx, keep=False)
    assert [(m, p) for m, p, _ in t.c.calls[-2:]] == [("POST", "/nodes/lab1/hostwork/w-1/end"), ("DELETE", "/nodes/lab1/hostwork/w-1")]


def test_a_refusal_there_fails_the_run_with_its_words(node, monkeypatch):
    from wjtest import client

    class Refusing(FakeClient):
        def request(self, method, path, body=None, timeout=None):
            if path.endswith("/hostwork"):
                raise RuntimeError("Physical is turned off on lab1")
            return super().request(method, path, body, timeout)
    monkeypatch.setattr(client, "Client", Refusing)
    t = targets.resolve("lab1/host", node)

    class Ctx:
        name, rid = "hello", "r-1"
        class source:
            root = None
        class sink:
            @staticmethod
            def note(x):
                pass
    with pytest.raises(ui.Fatal, match="lab1/host: Physical is turned off on lab1"):
        t.start(Ctx())


def test_a_run_for_another_computer_never_asks_for_a_licence(tmp_path, monkeypatch):
    """Its terminal is the other computer's (maybe an AI agent's): the node refuses, naming
    where its own user accepts it."""
    from wjtest import hostenvs, licenses, toolsets
    from wjtest.catalog import engines
    monkeypatch.setattr(engines, "refuse_off", lambda eid: None)
    monkeypatch.setattr(licenses, "ASKING", True)
    monkeypatch.setattr(licenses, "GRANTED", {})
    work = tmp_path / "w-1"
    (work / "src").mkdir(parents=True)
    f = work / "cmd-ab.json"
    f.write_text(json.dumps({"spec": "host", "tools": ["android-sdk"], "command": "true", "vars": {}, "cache_key": "",
                             "shell": "sh", "rid": "r-1"}))
    asked = []
    monkeypatch.setattr(licenses, "ask", lambda lic: asked.append(lic) or True)
    monkeypatch.setattr(licenses, "can_ask", licenses.can_ask)
    monkeypatch.setattr("sys.stdin.isatty", lambda: True, raising=False)
    monkeypatch.setattr(toolsets, "host_family", lambda: "conda-macos")
    monkeypatch.setattr(hostenvs, "_arch", lambda: "arm64")
    monkeypatch.chdir(tmp_path)
    with pytest.raises(ui.Fatal, match="Accepted on the computer the run is from, or on this one by its own user"):
        nodehost.hostrun(str(f))
    assert not asked and licenses.ASKING is False and not licenses.can_ask()


def test_a_run_for_another_computer_uses_its_acceptances(tmp_path, monkeypatch):
    """What the computer the run is from accepted (the node's daemon stamps where from): the
    build goes ahead with it, and nothing is written to this computer's own settings."""
    from wjtest import hostenvs, licenses, toolsets
    from wjtest.catalog import engines
    monkeypatch.setattr(engines, "refuse_off", lambda eid: None)
    monkeypatch.setattr(licenses, "GRANTED", {})
    monkeypatch.setattr(licenses, "ASKING", True)
    monkeypatch.setattr(toolsets, "host_family", lambda: "conda-macos")
    monkeypatch.setattr(hostenvs, "_arch", lambda: "arm64")
    work = tmp_path / "w-1"
    (work / "src").mkdir(parents=True)
    f = work / "cmd-ab.json"
    f.write_text(json.dumps({"spec": "host", "tools": ["android-sdk"], "command": "true", "vars": {}, "cache_key": "",
                             "shell": "sh", "rid": "r-1",
                             "licenses": {"android-sdk": {"version": "1", "accepted": "2026-12-17", "from": "alice"}}}))
    seen = []

    def build(req, layout):
        toolsets.need_licences(req["toolsets"], "conda-macos")      # as hostenvs.build does first
        seen.append(licenses.accepted_how("android-sdk"))
        raise ui.Fatal("stop here")
    monkeypatch.setattr(hostenvs, "build", build)
    monkeypatch.chdir(tmp_path)
    with pytest.raises(ui.Fatal, match="stop here"):
        nodehost.hostrun(str(f))
    assert seen == ["on alice, 2026-12-17"] and licenses.own("android-sdk") == {}
    assert licenses.to_send(["android-sdk"]) == {}                       # not this computer's to pass on


def test_this_computers_acceptances_go_with_the_run(node, monkeypatch, tmp_path):
    """--on <node>/android@host: the licences the node's environment needs, resolved here for
    its system, asked for before the run (core.licences_first) and sent with each command."""
    from wjtest import client, licenses
    from wjtest.containers import envs
    monkeypatch.setattr(envs, "_builtin", None)             # the built-in environments (conftest: none)
    monkeypatch.setattr(client, "Client", FakeClient)
    t = targets.resolve("lab1/android@host", node)
    assert t.licences() == ["android-sdk"]
    assert t._licences() == {}
    config.set_setting("licenses", "android-sdk", {"version": "1", "accepted": "2026-12-17"})
    assert t._licences() == {"android-sdk": {"version": "1", "accepted": "2026-12-17"}}
    assert licenses.to_send(["android-sdk", "android-sdk"]) == t._licences()
    assert targets.resolve("lab1/c-cmake@host", node).licences() == []


def test_an_android_device_on_a_nodes_computer_is_a_try_target(node, monkeypatch, tmp_path):
    """<node>/android-35@host: the APK goes to the node as the work's only file, the node's own
    wjtest tries it (android open --check), and its report comes back into the try's folder."""
    from types import SimpleNamespace

    from wjtest import client
    from wjtest.checks.installcheck import Try
    fake = FakeClient()
    monkeypatch.setattr(client, "Client", lambda *a, **k: fake)
    assert nodehost.parse_device("lab1/android-35@host", node) == ("lab1", "android-35@host")
    assert nodehost.parse_device("lab1/android-35@host/emulator-5600", node) == ("lab1", "android-35@host/emulator-5600")
    assert nodehost.parse_device("lab1/host", node) is None and nodehost.parse_device("android-35@host", node) is None
    assert nodehost.parse("lab1/android-35@host", node) is None
    t = targets.resolve("lab1/android-35@host", node)
    assert isinstance(t, targets.NodeAndroid) and (t.os, t.device, t.kind) == ("android", "android-35", "android")
    apk = tmp_path / "app-debug.apk"
    apk.write_bytes(b"apk")
    out = tmp_path / "try"
    ctx = SimpleNamespace(o=SimpleNamespace(trying={"file": str(apk), "try": Try(app="a.b", wait_s=15)}, keep=None,
                                            keep_failed=None), name="x try",
                          rid="r-1", sink=SimpleNamespace(note=lambda s: None), out=out)
    t.start(ctx)
    sent = next(b for m, p, b in fake.calls if "/uploads" in p)
    with tarfile.open(fileobj=io.BytesIO(sent)) as tf:
        assert sorted(tf.getnames()) == ["src", "src/app-debug.apk"]
    assert t.try_command(ctx) == ('"$WJTEST_PYTHON" -m wjtest android open app-debug.apk --on host --device android-35 '
                                  '--check --wait 15 --app a.b --out "$WJTEST_OUT"')
    assert t.collect(ctx) == ([], []) and (out / "log.txt").read_text() == "out/log.txt\n"
    on = targets.resolve("lab1/android-35@host/emulator-5600", node)
    assert "--on host/emulator-5600" in on.try_command(ctx)


def test_a_command_for_another_computer_knows_whose_it_is_and_its_wjtest(tmp_path, monkeypatch):
    """hostrun: WJTEST_PYTHON (the node's wjtest), WJTEST_HOSTWORK_USER (the work's user) and the
    licences brought, whatever the command's own variables say."""
    import sys

    from wjtest import licenses
    from wjtest.catalog import engines
    monkeypatch.setattr(engines, "refuse_off", lambda eid: None)
    monkeypatch.setattr(licenses, "GRANTED", {})                 # hostrun sets both: this process's
    monkeypatch.setattr(licenses, "ASKING", True)
    work = tmp_path / "w-1"
    (work / "src").mkdir(parents=True)
    (work / "work.json").write_text(json.dumps({"user": "alice"}))
    f = work / "cmd-ab.json"
    f.write_text(json.dumps({"spec": "host", "tools": [], "command": "true", "cache_key": "", "shell": "sh", "rid": "r-1",
                             "vars": {"WJTEST_HOSTWORK_USER": "mallory"},
                             "licenses": {"android-sdk": {"version": "1", "accepted": "2026-12-17"}}}))
    got = {}
    monkeypatch.setattr("os.execve", lambda path, argv, env: got.update(env))
    monkeypatch.chdir(tmp_path)
    nodehost.hostrun(str(f))
    assert got["WJTEST_HOSTWORK_USER"] == "alice" and got["WJTEST_PYTHON"] == sys.executable
    assert json.loads(got["WJTEST_JOB_LICENCES"]) == {"android-sdk": {"version": "1", "accepted": "2026-12-17"}}
