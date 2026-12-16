"""agent/app.py: the app it starts is detached (never the caller's child, so never its zombie)."""

import importlib
import os
import sys
import time
from pathlib import Path

import pytest

AGENT = Path(__file__).resolve().parents[1] / "src" / "wjtest" / "agent"

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX start()")


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("WJTEST_APP_LOG", str(tmp_path / "app.log"))
    monkeypatch.syspath_prepend(str(AGENT))
    mod = importlib.import_module("app")
    yield mod
    try:
        mod.stop(timeout=2)
    except Exception:
        pass


def _gone(pid, within=5.0):
    end = time.monotonic() + within
    while time.monotonic() < end:
        if not os.path.exists(f"/proc/{pid}") if sys.platform.startswith("linux") else _kill0(pid):
            return True
        time.sleep(0.05)
    return False


def _kill0(pid):
    try:
        os.kill(pid, 0)
        return False
    except ProcessLookupError:
        return True


def test_started_app_is_not_our_child(app, monkeypatch):
    monkeypatch.setenv("WJTEST_APP", "echo hello; exec sleep 30")
    pid = app.start(fresh=True)
    assert pid > 0 and app.running() and app.pid() == pid
    with pytest.raises(ChildProcessError):
        os.waitpid(pid, os.WNOHANG)
    assert os.getpgid(pid) == pid            # leads its group: stop() ends the group
    app.stop(timeout=2)
    assert not app.running()


def test_app_that_quits_leaves_no_zombie(app, monkeypatch):
    monkeypatch.setenv("WJTEST_APP", "sleep 0.2")
    pid = app.start(fresh=True)
    assert _gone(pid), "a quit app still shows in /proc (or to kill -0): a zombie of ours"


def test_output_goes_to_the_log(app, monkeypatch, tmp_path):
    monkeypatch.setenv("WJTEST_APP", "echo one")
    app.start(fresh=True)
    end = time.monotonic() + 5
    while time.monotonic() < end and "one" not in (tmp_path / "app.log").read_text():
        time.sleep(0.05)
    assert (tmp_path / "app.log").read_text() == "one\n"
    monkeypatch.setenv("WJTEST_APP", "echo two")
    app.start()
    end = time.monotonic() + 5
    while time.monotonic() < end and "two" not in (tmp_path / "app.log").read_text():
        time.sleep(0.05)
    assert (tmp_path / "app.log").read_text() == "one\ntwo\n"
