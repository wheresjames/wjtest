"""wjtest test (testcmd.py): the project's checks on its targets, containers then machines, as
one run with one summary and one report."""

import json

import pytest

from wjtest.cli import dispatch as cli
from wjtest import config
from wjtest.containers import envs
from wjtest.catalog import machines
from wjtest.cli import testcmd
from wjtest import ui
from wjtest.providers import container


def _project(tmp_path, monkeypatch, toml=""):
    root = tmp_path / "p"
    (root / "c").mkdir(parents=True, exist_ok=True)
    (root / "c" / "run.py").write_text("")
    (root / "wjtest.toml").write_text('[project]\nname = "p"\n[checks]\ndir = "c"\n' + toml)
    monkeypatch.chdir(root)
    from wjtest import project
    return project.find(root)


class Phases:
    """Both phases faked: what each was given; each target's result as said."""

    def __init__(self, monkeypatch, results=None):
        self.calls, self.results = [], results or {}
        monkeypatch.setattr(container, "check_containers", self.containers)
        monkeypatch.setattr(testcmd, "check_machines", self.machines)
        monkeypatch.setattr(cli, "hold", lambda paths, label: _nothing())
        monkeypatch.setattr(envs, "resolve", lambda n, proj=None: type("R", (), {"target": n.split("@")[-1]})())

    def containers(self, proj, layout, names, watch, only, rebuild, run, out, repeat=1):
        self.calls.append(("containers", list(names), run, out))
        return [{"target": n, "result": self.results.get(n, "passed"), "rc": 0, "checks": None, "dir": str(out / n),
                 "log": "", "why": ""} for n in names]

    def machines(self, proj, layout, items, only, keep_failed, hold_instance, run, out, **kw):
        self.calls.append(("machines", list(items), run, out))
        return [{"name": n, "result": self.results.get(n, "passed"), "checks": "", "minutes": "1", "report": "", "data": {}}
                for n in items]


def _nothing():
    import contextlib
    return contextlib.nullcontext()


@pytest.fixture
def quiet_report(monkeypatch):
    from wjtest import reporting
    got = []
    monkeypatch.setattr(reporting, "finish", lambda out, kind, proj: got.append((out, kind)))
    return got


def test_targets_are_containers_then_machines_in_one_run(tmp_path, monkeypatch, quiet_report):
    _project(tmp_path, monkeypatch, '[targets]\nvms = ["fedora-kde"]\ncontainers = ["debian-13-xfce"]\n')
    ph = Phases(monkeypatch)
    assert cli.main(["test", "--all"]) == 0
    (k1, n1, run1, out1), (k2, n2, run2, out2) = ph.calls
    assert (k1, n1, k2, n2) == ("containers", ["debian-13-xfce"], "machines", ["fedora-kde"])
    assert run1 == run2 and out1 == out2                                   # one run folder
    summary = (out1 / "summary.md").read_text()
    assert summary.startswith(f"# wjtest test {run1}")
    assert "| debian-13-xfce | container | passed |" in summary and "| fedora-kde | machine | passed |" in summary
    assert quiet_report == [(out1, "test")]                                # one report, of kind test


def test_containers_or_vms_only(tmp_path, monkeypatch, quiet_report):
    _project(tmp_path, monkeypatch, '[targets]\nvms = ["fedora-kde"]\ncontainers = ["debian-13-xfce"]\n')
    ph = Phases(monkeypatch)
    assert cli.main(["test", "--containers"]) == 0 and [c[0] for c in ph.calls] == ["containers"]
    ph.calls.clear()
    assert cli.main(["test", "--vms"]) == 0 and [c[0] for c in ph.calls] == ["machines"]
    with pytest.raises(SystemExit):
        cli.main(["test", "--containers", "--vms"])                        # one or the other


def test_one_failure_fails_the_run_and_skipped_doesnt(tmp_path, monkeypatch, quiet_report):
    _project(tmp_path, monkeypatch, '[targets]\nvms = ["a", "b"]\ncontainers = ["debian-13-xfce"]\n')
    Phases(monkeypatch, {"a": "skipped"})
    assert cli.main(["test", "--all"]) == 0
    Phases(monkeypatch, {"debian-13-xfce": "build failed"})
    assert cli.main(["test", "--all"]) == 1
    Phases(monkeypatch, {"b": "error"})
    assert cli.main(["test", "--all"]) == 1


def test_watch_is_for_containers_alone(tmp_path, monkeypatch, quiet_report, capsys):
    _project(tmp_path, monkeypatch, '[targets]\nvms = ["fedora-kde"]\ncontainers = ["debian-13-xfce"]\n')
    ph = Phases(monkeypatch)
    assert cli.main(["test", "--all", "--watch"]) != 0 and not ph.calls          # the machines would never start
    assert "--containers --watch" in capsys.readouterr().err
    assert cli.main(["test", "--containers", "--watch"]) == 0


def test_names_are_split_by_what_they_are(tmp_path, monkeypatch):
    p = _project(tmp_path, monkeypatch)
    layout = config.Layout()
    assert testcmd.split_targets(["debian-13-xfce", "fedora-kde", "docker:debian-13-i3", "vm:debian-13-i3",
                                  "pi/this-raspberrypi"], p, layout) == (
        ["debian-13-xfce", "debian-13-i3"], ["fedora-kde", "vm:debian-13-i3", "pi/this-raspberrypi"])
    machines.add("debian-13", desktop="xfce", name="debian-13-xfce")       # a machine and a Docker target
    with pytest.raises(ui.Fatal, match="docker:debian-13-xfce or vm:debian-13-xfce"):
        testcmd.split_targets(["debian-13-xfce"], p, layout)


def test_without_targets_the_built_containers_else_it_says_what_to_do(tmp_path, monkeypatch, quiet_report, capsys):
    _project(tmp_path, monkeypatch)
    monkeypatch.setattr(container, "built_targets", lambda: ["debian-13-xfce", "debian-13-console"])
    ph = Phases(monkeypatch)
    assert cli.main(["test"]) == 0 and ph.calls[0][1] == ["debian-13-xfce"]   # with a desktop only
    monkeypatch.setattr(container, "built_targets", lambda: [])
    assert cli.main(["test"]) != 0
    assert "no targets to test" in capsys.readouterr().err
    assert cli.main(["test", "--vms"]) != 0
    assert "no machines to test" in capsys.readouterr().err


def test_it_needs_the_projects_checks(tmp_path, monkeypatch, capsys):
    root = tmp_path / "p"
    root.mkdir()
    (root / "wjtest.toml").write_text('[project]\nname = "p"\n[targets]\ncontainers = ["debian-13-xfce"]\n')
    monkeypatch.chdir(root)
    assert cli.main(["test"]) != 0 and "[checks] dir" in capsys.readouterr().err


def test_json_has_both_kinds(tmp_path, monkeypatch, quiet_report, capsys):
    _project(tmp_path, monkeypatch, '[targets]\nvms = ["fedora-kde"]\ncontainers = ["debian-13-xfce"]\n')
    Phases(monkeypatch, {"fedora-kde": "failed"})
    assert cli.main(["--json", "test", "--all"]) == 1
    d = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    data = d["data"]
    assert [c["target"] for c in data["containers"]] == ["debian-13-xfce"]
    assert [(m["machine"], m["result"]) for m in data["machines"]] == [("fedora-kde", "failed")]


def test_the_container_sections(tmp_path, monkeypatch):
    p = _project(tmp_path, monkeypatch, '[deploy.container]\ncommand = "make"\n[check.container]\napp = "./app"\n'
                                       'args = "--x"\nenv = "A=1 B=\'two words\'"\n')
    dep, chk = container.container_sections(p)
    assert dep["command"] == "make" and chk["app"] == "./app" and chk["args"] == "--x"
    assert chk["env"] == {"A": "1", "B": "two words"}                      # a string, as [check.linux]'s
    p = _project(tmp_path, monkeypatch, '[check.container]\nenv = {A = 1}\n')
    assert container.container_sections(p)[1]["env"] == {"A": "1"}         # or a table


def test_check_is_one_instance_and_smoke_is_gone():
    assert "smoke" not in cli.USAGE and "check --all" not in cli.USAGE
    assert cli.main(["smoke"]) != 0


# ---- with nothing named: pick from the list (a terminal), else say what to give ---------------

def test_answers_to_which(monkeypatch):
    assert testcmd.parse_pick("a", 4) == [0, 1, 2, 3] and testcmd.parse_pick(" ALL ", 2) == [0, 1]
    assert testcmd.parse_pick("3", 4) == [2] and testcmd.parse_pick("1,3 2-4", 4) == [0, 2, 1, 3]
    assert testcmd.parse_pick("", 4) is None
    for bad in ("5", "0", "x", "3-2", "1-9"):
        with pytest.raises(ValueError):
            testcmd.parse_pick(bad, 4)


def _items(monkeypatch):
    from wjtest.cli import machinecmds
    rows = [({"kind": "container", "name": "debian-13-xfce", "state": "ready", "on": "img", "detail": ""}, "debian-13-xfce"),
            ({"kind": "machine", "name": "fedora-kde", "state": "ready", "on": "fedora-kde", "detail": ""}, "fedora-kde"),
            ({"kind": "machine", "name": "windows11", "state": "to build", "on": "windows-11", "detail": ""}, "windows11")]
    monkeypatch.setattr(machinecmds, "target_items", lambda proj, layout: (rows, []))


def test_a_terminal_picks_which(tmp_path, monkeypatch, quiet_report, capsys):
    _project(tmp_path, monkeypatch, '[targets]\nvms = ["fedora-kde", "windows11"]\ncontainers = ["debian-13-xfce"]\n')
    _items(monkeypatch)
    monkeypatch.setattr(testcmd, "interactive", lambda: True)
    answers = iter(["9", "3"])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(answers))
    ph = Phases(monkeypatch)
    assert cli.main(["test"]) == 0
    assert [(k, n) for k, n, *_ in ph.calls] == [("machines", ["windows11"])]          # 9 asked again; 3: windows11
    out = capsys.readouterr()
    assert "  1  debian-13-xfce" in out.out and "  3  windows11" in out.out
    assert "the targets are 1 to 3" in out.err and "next time: wjtest test windows11" in out.err
    ph.calls.clear()
    monkeypatch.setattr("builtins.input", lambda prompt="": "a")
    assert cli.main(["test"]) == 0 and [k for k, *_ in ph.calls] == ["containers", "machines"]
    ph.calls.clear()
    monkeypatch.setattr("builtins.input", lambda prompt="": "")
    assert cli.main(["test"]) == 0 and ph.calls == []                                  # Enter: none


def test_not_at_a_terminal_it_asks_for_names_or_all(tmp_path, monkeypatch, quiet_report, capsys):
    _project(tmp_path, monkeypatch, '[targets]\nvms = ["fedora-kde", "windows11"]\ncontainers = ["debian-13-xfce"]\n')
    _items(monkeypatch)
    monkeypatch.setattr(testcmd, "interactive", lambda: False)
    ph = Phases(monkeypatch)
    assert cli.main(["test"]) == ui.USAGE and ph.calls == []
    assert "--all for every one: debian-13-xfce fedora-kde windows11" in capsys.readouterr().err
    assert cli.main(["test", "fedora-kde", "--all"]) == ui.USAGE


# ---- a test is a run in Activity --------------------------------------------------------------

def test_a_test_is_recorded_as_a_run(tmp_path, monkeypatch, quiet_report):
    import contextlib

    from wjtest.run import core as runcore
    _project(tmp_path, monkeypatch, '[targets]\nvms = ["fedora-kde"]\ncontainers = ["debian-13-xfce"]\n')
    Phases(monkeypatch, {"fedora-kde": "failed"})
    got = {}

    @contextlib.contextmanager
    def recorded(layout, name, target, out, **kw):
        r = runcore.Recorded("r-1", out)
        got.update(name=name, target=target, out=out, **kw)
        yield r
        got["rc"], got["fields"] = r.rc, r.fields
    monkeypatch.setattr(runcore, "recorded", recorded)
    assert cli.main(["test", "--all"]) == 1
    assert got["name"] == got["label"] == "p test" and got["project"] == "p" and got["nest"] is True
    assert got["out"].name == ".console" and (got["out"].parent / "summary.md").exists()   # not a target's folder
    assert got["target"]["name"] == "2 targets" and got["command"] == "wjtest test --all"
    assert got["rc"] == 1 and got["fields"]["tests"] == {"passed": 1, "skipped": 0, "failed": 1}
    assert got["fields"]["failures"] == ["fedora-kde: failed"]


def test_a_nesting_record_lets_the_ones_inside_record_too(tmp_path, monkeypatch):
    from wjtest import config
    from wjtest.run import core as runcore
    made = []
    monkeypatch.setattr(runcore.Reporter, "create", lambda self, rec: made.append(rec["name"]))
    with runcore.recorded(config.Layout(), "outer", {"name": "x"}, tmp_path / "a", nest=True):
        with runcore.recorded(config.Layout(), "deploy", {"name": "m"}, tmp_path / "b"):
            with runcore.recorded(config.Layout(), "inner", {"name": "m"}, tmp_path / "c"):
                pass
    with runcore.recorded(config.Layout(), "plain", {"name": "x"}, tmp_path / "d"):
        with runcore.recorded(config.Layout(), "not", {"name": "m"}, tmp_path / "e"):
            pass
    assert made == ["outer", "deploy", "plain"]


def test_stop_on_a_machines_run_ends_that_part_alone(tmp_path, monkeypatch):
    """Inside wjtest test, Stop on a machine's deploy (the UI) fails that block (ui.Fatal: the
    machine's result is an error); the test's own run carries on. Outside one it's Ctrl+C."""
    import time

    from wjtest import config
    from wjtest.run import core as runcore

    import threading

    def create(self, rec):
        if rec["name"] == "deploy":
            threading.Timer(0.3, self.stop_asked.set).start()     # its Stop, pressed in the UI
    monkeypatch.setattr(runcore.Reporter, "create", create)
    seen = {}
    with runcore.recorded(config.Layout(), "outer", {"name": "x"}, tmp_path / "a", nest=True) as outer:
        seen["outer"] = runcore.current_run()
        with pytest.raises(ui.Fatal, match="deploy stopped from wjtest's UI"):
            with runcore.recorded(config.Layout(), "deploy", {"name": "m"}, tmp_path / "b"):
                seen["inner"] = runcore.current_run()
                time.sleep(5)
        seen["after"] = runcore.current_run()             # back to the test's own
    assert seen["outer"] == outer.id and seen["inner"] not in ("", outer.id) and seen["after"] == outer.id
    assert runcore.current_run() == "" and not getattr(runcore._recording, "nesting", False)
    assert json.loads((tmp_path / "b" / "run.json").read_text())["state"] == "cancelled"
    with pytest.raises(KeyboardInterrupt):                # not nested: Stop is Ctrl+C
        with runcore.recorded(config.Layout(), "deploy", {"name": "m"}, tmp_path / "c"):
            time.sleep(5)


def test_a_stop_before_the_block_starts_waits_for_it(tmp_path, monkeypatch):
    """A Stop already asked when the record is made is the block's Ctrl+C, inside it: never one
    that lands while the output is being redirected (fds 1 and 2 left on a pipe)."""
    import os
    import time

    from wjtest import config
    from wjtest.run import core as runcore
    monkeypatch.setattr(runcore.Reporter, "create", lambda self, rec: self.stop_asked.set())
    before = os.fstat(1).st_ino
    with pytest.raises(KeyboardInterrupt):
        with runcore.recorded(config.Layout(), "deploy", {"name": "m"}, tmp_path / "a"):
            time.sleep(5)
    assert os.fstat(1).st_ino == before
    assert json.loads((tmp_path / "a" / "run.json").read_text())["state"] == "cancelled"


def test_a_machine_that_fails_unexpectedly_gives_its_lease_back(tmp_path, monkeypatch):
    """Not only Ctrl+C: anything a machine's part raises (not wjtest's own failure, which is its
    result) releases its lease before the test ends, so the machine isn't held until idle."""
    import contextlib

    from wjtest import client
    from wjtest.cli import clientcmds
    from wjtest.catalog import guests, placement, vmenvs
    proj = _project(tmp_path, monkeypatch)
    calls = []

    class C:
        def ensure(self):
            return self

        def request(self, method, path, body=None, **kw):
            calls.append((method, path))
            return {"id": "l-1", "ref": "fedora-kde/l-1"} if method == "POST" else {"jobs": []}
    monkeypatch.setattr(client, "Client", lambda layout: C())
    monkeypatch.setattr(placement, "place", lambda c, layout, ref, **kw: ref)
    monkeypatch.setattr(vmenvs, "parse", lambda n, layout, proj=None: None)
    monkeypatch.setattr(clientcmds, "project_layer", lambda c, name, layout: "L")
    monkeypatch.setattr(guests.Guest, "usable", lambda self: True)

    def boom(c, lease, at=""):
        raise RuntimeError("the connection went")
    monkeypatch.setattr(clientcmds, "wait_lease", boom)
    with pytest.raises(RuntimeError):
        testcmd.check_machines(proj, config.Layout(), ["fedora-kde"], None, False,
                               lambda ref, label: contextlib.nullcontext(), "run", tmp_path / "out")
    assert calls == [("POST", "/leases"), ("DELETE", "/leases/l-1")]


def test_a_target_that_never_started_is_skipped_with_why(tmp_path, monkeypatch, quiet_report, capsys):
    """A lease refused (an AI agent without the permission) or a computer that doesn't answer:
    skipped with the reason, apart from targets that ran and failed; an error says its reason in
    the summary too. A refusal and nothing failed: 77, the agent's sign to ask the user."""
    import contextlib

    from wjtest import client
    from wjtest.client import DaemonError
    from wjtest.cli import clientcmds
    from wjtest.catalog import guests, placement, vmenvs
    proj = _project(tmp_path, monkeypatch)
    answer = {}

    class C:
        def ensure(self):
            return self

        def request(self, method, path, body=None, **kw):
            raise answer["e"]
    monkeypatch.setattr(client, "Client", lambda layout: C())
    monkeypatch.setattr(placement, "place", lambda c, layout, ref, **kw: ref)
    monkeypatch.setattr(vmenvs, "parse", lambda n, layout, proj=None: None)
    monkeypatch.setattr(clientcmds, "project_layer", lambda c, name, layout: "L")
    monkeypatch.setattr(guests.Guest, "usable", lambda self: True)

    def rows(e):
        answer["e"] = e
        return testcmd.check_machines(proj, config.Layout(), ["fedora-kde"], None, False,
                                      lambda ref, label: contextlib.nullcontext(), "run", tmp_path / "out")
    refused = rows(DaemonError(403, "an AI agent may not use fedora-kde", "refused"))
    assert [(r["result"], r["checks"]) for r in refused] == [("skipped", "needs the user's permission")]
    away = rows(DaemonError(502, "pi: can't connect (no route to host)"))
    assert [(r["result"], r["checks"]) for r in away] == [("skipped", "not reachable")]
    broken = rows(DaemonError(500, "the layer's build failed"))
    assert [r["result"] for r in broken] == ["error"] and "build failed" in broken[0]["data"]["why"]

    out = tmp_path / "o"
    out.mkdir()
    assert testcmd.finish(proj, "r", out, [], refused, 0) == ui.REFUSED
    assert testcmd.finish(proj, "r", out, [], away, 0) == 0
    assert testcmd.finish(proj, "r", out, [], away + broken, 0) == 1
    shown = capsys.readouterr().out
    assert "needs the user's permission" in shown and "not reachable" in shown and "the layer's build failed" in shown


def test_a_task_on_a_fresh_lease(tmp_path, monkeypatch):
    """`wjtest task --lease <name> <machine>` (--lease among those words) or the task's
    lease = true: on a lease of its own; words after the machine are the task's, --lease too."""
    from wjtest.cli import guestcmds
    _project(tmp_path, monkeypatch, '[tasks.unit]\ncommand = "true"\n[tasks.always]\ncommand = "true"\nlease = true\n')
    got = []
    monkeypatch.setattr(guestcmds, "task_on_lease",
                        lambda name, ref, proj, layout, args, hold: got.append(("lease", name, ref, args)) or 0)
    monkeypatch.setattr(guestcmds, "task", lambda name, ref, proj, layout, args: got.append(("running", name, ref, args)) or 0)
    monkeypatch.setattr(cli, "hold_instance", lambda ref, label: _nothing())
    for argv in (["task", "--lease", "unit", "m"], ["task", "unit", "--lease", "m"], ["task", "unit", "m", "--lease"]):
        assert cli.main(argv) == 0
    assert cli.main(["task", "unit", "m", "x", "--lease"]) == 0
    assert cli.main(["task", "always", "m"]) == 0
    assert got == [("lease", "unit", "m", [])] * 3 + [("running", "unit", "m", ["x", "--lease"]),
                                                       ("lease", "always", "m", [])]
