"""deploy and check as runs of their own (run.core.recorded): what the block and the commands
it starts write reaches the terminal, log.txt and the daemon's record, which ends with the
block's result; Stop in the UI is Ctrl+C for it."""

import json
import signal
import subprocess
import sys
import threading
import time

import pytest

from wjtest import config, ui
from wjtest.run import core


class FakeClient:
    def __init__(self, stop_after: float | None = None):
        self.calls = []
        self.lock = threading.Lock()
        self.t0 = time.time()
        self.stop_after = stop_after

    def ensure(self):
        return self

    def request(self, method, path, body=None, timeout=60):
        with self.lock:
            self.calls.append((method, path, body))
        if self.stop_after is not None and time.time() - self.t0 > self.stop_after:
            return {"stop": True}
        return {}

    def log(self) -> bytes:
        return b"".join(b for m, p, b in self.calls if m == "POST" and p.endswith("/log") and b)

    def created(self) -> dict:
        return next(b for m, p, b in self.calls if (m, p) == ("POST", "/runs"))

    def final(self) -> dict:
        return [b for m, p, b in self.calls if m == "PATCH"][-1]


def real_stdio(monkeypatch):
    """As in the CLI: Python's own output written to file descriptors 1 and 2. pytest gives
    sys.stdout and sys.stderr objects of its own (set again as each test starts, so this is
    called in the test), which never reach them."""
    monkeypatch.setattr(sys, "stdout", open(1, "w", closefd=False, buffering=1))
    monkeypatch.setattr(sys, "stderr", open(2, "w", closefd=False, buffering=1))


@pytest.fixture
def fake(monkeypatch):
    def use(**kw):
        c = FakeClient(**kw)
        monkeypatch.setattr("wjtest.client.Client", lambda layout: c)
        monkeypatch.setattr(core, "LOCAL", False)
        return c
    return use


TARGET = {"kind": "physical", "name": "this-pi", "ref": "this-pi", "os": "linux"}


def test_the_block_and_its_commands_are_recorded(fake, tmp_path, capfd, monkeypatch):
    real_stdio(monkeypatch)
    c = fake()
    out = tmp_path / "out"
    with core.recorded(config.Layout(tmp_path), "deploy", TARGET, out, label="myapp deploy", project="myapp") as r:
        ui.log("copying the source")
        subprocess.run([sys.executable, "-c", "import sys; print('from a command'); print('and its stderr', file=sys.stderr)"])
        print("plain print", flush=True)
    assert r.rc == 0
    seen = capfd.readouterr()
    shown = seen.out + seen.err          # the terminal: all of it, stdout and stderr
    assert "copying the source" in shown and "from a command" in shown and "and its stderr" in shown
    rec = c.created()
    assert rec["target"] == TARGET and rec["label"] == "myapp deploy" and rec["project"] == "myapp"
    assert rec["source"] == {"kind": "project", "name": "myapp"} and rec["state"] == "running"
    for text in (b"copying the source", b"from a command", b"and its stderr", b"plain print"):
        assert text in c.log()
    assert c.final()["state"] == "done" and c.final()["rc"] == 0
    log = (out / "log.txt").read_text()
    assert "from a command" in log and "\x1b" not in log
    assert json.loads((out / "run.json").read_text())["state"] == "done"


def test_a_failure_ends_the_run_failed_with_its_error(fake, tmp_path):
    c = fake()
    with pytest.raises(ui.Fatal):
        with core.recorded(config.Layout(tmp_path), "deploy", TARGET, tmp_path / "out"):
            ui.die("install failed in this-pi")
    assert c.final()["state"] == "failed" and c.final()["rc"] == 1
    assert b"error: install failed in this-pi" in c.log()
    assert "error: install failed" in (tmp_path / "out" / "log.txt").read_text()


def test_a_check_s_exit_code_is_its_result(fake, tmp_path):
    c = fake()
    with core.recorded(config.Layout(tmp_path), "check", TARGET, tmp_path / "out") as r:
        r.rc = 3
    assert c.final()["state"] == "failed" and c.final()["rc"] == 3


def test_stop_in_the_ui_is_ctrl_c_for_the_block(fake, tmp_path, request):
    before = signal.signal(signal.SIGINT, signal.default_int_handler)     # ignored in a shell's background job
    request.addfinalizer(lambda: signal.signal(signal.SIGINT, before))
    c, t0 = fake(stop_after=0.2), time.time()
    with pytest.raises(KeyboardInterrupt):
        with core.recorded(config.Layout(tmp_path), "check", TARGET, tmp_path / "out"):
            # Stop arrives in the daemon's answer to the output (or the 15 s heartbeat when quiet).
            subprocess.run([sys.executable, "-c", "import time\nfor _ in range(300): print('.', flush=True); time.sleep(0.1)"])
    assert c.final()["state"] == "cancelled" and c.final()["rc"] == 130
    assert time.time() - t0 < 20                       # the command was ended, not waited for (30 s)


def test_inner_blocks_are_not_recorded_again_and_local_records_nothing(fake, tmp_path, monkeypatch):
    real_stdio(monkeypatch)
    c = fake()
    with core.recorded(config.Layout(tmp_path), "test", TARGET, tmp_path / "a"):
        with core.recorded(config.Layout(tmp_path), "check", TARGET, tmp_path / "b") as inner:
            assert inner.id == ""
    assert [p for m, p, b in c.calls if m == "POST" and p == "/runs"] == ["/runs"]
    monkeypatch.setattr(core, "LOCAL", True)
    c.calls.clear()
    with core.recorded(config.Layout(tmp_path), "deploy", TARGET, tmp_path / "c"):
        print("local")
    assert c.calls == [] and "local" in (tmp_path / "c" / "log.txt").read_text()


def test_a_run_folder_removed_while_it_runs(fake, tmp_path, capsys):
    """.wjtest/ deleted during a run: the run still ends, its record made again in a new
    folder; a command that then misses a file there gets one line, not a traceback."""
    import shutil

    from wjtest.cli import dispatch
    c = fake()
    out = tmp_path / ".wjtest" / "runs" / "r1" / ".console"
    with core.recorded(config.Layout(tmp_path), "test", TARGET, out):
        shutil.rmtree(tmp_path / ".wjtest")
    assert c.final()["state"] == "done"
    assert json.loads((out / "run.json").read_text())["state"] == "done"

    gone = str(tmp_path / ".wjtest" / "runs" / "r2" / "summary.md")
    assert dispatch.removed_under_wjtest(FileNotFoundError(2, "No such file", gone)) == \
        f"{tmp_path / '.wjtest'} was removed while wjtest used it ({gone} is gone)"
    assert dispatch.removed_under_wjtest(FileNotFoundError(2, "No such file", "/elsewhere/x")) == ""

    def boom(argv):
        raise FileNotFoundError(2, "No such file", gone)
    from unittest import mock
    with mock.patch.object(dispatch, "guarded", boom):
        assert dispatch.main(["test"]) == ui.ERROR
        assert "was removed while wjtest used it" in capsys.readouterr().err
        assert dispatch.main(["--json", "test"]) == ui.ERROR
        res = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
        assert "was removed while wjtest used it" in res["error"]
