"""The try stage's start check (installcheck I5) catches a program that ends right after it starts."""

import subprocess
import time
from types import SimpleNamespace as NS

import pytest

from wjtest.checks import installcheck


class LocalVM:
    """A machine whose shell is this one's (a plain program on "macOS": no desktop session file)."""

    def __init__(self):
        self.g = NS(windows=False, macos=True)

    def argv(self, cmd, *a):
        return ["sh", "-c", cmd]

    def ssh(self, cmd, capture=False, quiet=False, **k):
        return subprocess.run(["sh", "-c", cmd], capture_output=True, text=True)

    def ssh_ok(self, cmd):
        return self.ssh(cmd).returncode == 0

    def screenshot(self, path):
        return False


@pytest.fixture
def vm(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(installcheck, "say", lambda text: None)
    v = LocalVM()
    yield v
    subprocess.run(["pkill", "-f", str(tmp_path / "app")], capture_output=True)


def _app(tmp_path, body):
    p = tmp_path / "app"
    p.write_text("#!/bin/sh\n" + body + "\n")
    p.chmod(0o755)
    return str(p)


def _start(vm, tmp_path, body, **t):
    c = installcheck._Checks(tmp_path)
    t0 = time.time()
    installcheck._start_app(vm, c, tmp_path, installcheck.Try(app=_app(tmp_path, body), screenshot=False, **t))
    r, = c.results
    return r, time.time() - t0


@pytest.mark.parametrize("rc, said", [(134, "aborted (SIGABRT)"), (139, "crashed (SIGSEGV)"), (1, "exited (status 1)"),
                                      (0, "exited (status 0)")])
def test_how_a_program_ended(rc, said):
    assert installcheck.ended(rc) == said


def test_a_program_that_aborts_fails_at_once_saying_how(vm, tmp_path):
    r, took = _start(vm, tmp_path, 'echo "sokol: no GL context" >&2; kill -ABRT $$', wait_s=20)
    assert r["result"] == "FAIL" and "aborted (SIGABRT)" in r["details"][0]
    assert "  sokol: no GL context" in r["details"]
    assert took < 10                                    # not after the whole wait


def test_one_that_exits_with_an_error_fails(vm, tmp_path):
    r, _ = _start(vm, tmp_path, "echo cannot open display; exit 1", wait_s=6)
    assert r["result"] == "FAIL" and "exited (status 1)" in r["details"][0] and "  cannot open display" in r["details"]


def test_one_that_keeps_running_passes(vm, tmp_path):
    r, _ = _start(vm, tmp_path, "exec sleep 30", wait_s=3)
    assert r["result"] == "PASS" and "running after 3 s" in r["details"][0]


def test_waiting_for_its_window_stops_when_it_ends(vm, tmp_path, monkeypatch):
    monkeypatch.setattr(installcheck, "_mac_windows", lambda vm: (True, ["Finder"]))
    r, took = _start(vm, tmp_path, "sleep 1; kill -SEGV $$", window="TIC-80", wait_s=30)
    assert r["result"] == "FAIL" and "crashed (SIGSEGV)" in r["details"][0] and took < 15


def test_its_window_then_a_crash_fails(vm, tmp_path, monkeypatch):
    states = iter([(True, None, "")] + [(False, 134, "Assertion failed\n")] * 20)
    monkeypatch.setattr(installcheck, "_mac_windows", lambda vm: (True, ["TIC-80"]))
    monkeypatch.setattr(installcheck, "_wrapped_state", lambda vm: next(states))
    r, _ = _start(vm, tmp_path, "exec sleep 30", window="TIC-80", wait_s=5)
    assert r["result"] == "FAIL"
    assert r["details"][0].startswith("a window titled like 'TIC-80', then app aborted (SIGABRT)")
    assert "  Assertion failed" in r["details"]


def test_a_bare_program_is_one_to_copy_in_and_start(tmp_path):
    import shutil
    if not shutil.which("gcc"):
        pytest.skip("no gcc")
    (tmp_path / "m.c").write_text("int main(void){return 0;}\n")
    subprocess.run(["gcc", "-o", str(tmp_path / "game"), str(tmp_path / "m.c")], check=True)
    assert installcheck.program_for(tmp_path / "game") == "linux"
    (tmp_path / "notes.txt").write_text("hi")
    assert installcheck.program_for(tmp_path / "notes.txt") == ""
    if shutil.which("x86_64-w64-mingw32-gcc"):
        subprocess.run(["x86_64-w64-mingw32-gcc", "-o", str(tmp_path / "game.exe"), str(tmp_path / "m.c")], check=True)
        assert installcheck.program_for(tmp_path / "game.exe") == "windows"


def test_a_windows_crash_says_its_module_and_code():
    text = ("Faulting application name: tic80.exe, version: 0.0.0.0, time stamp: 0x0\n"
            "Faulting module name: ucrtbase.dll, version: 10.0.26100.1, time stamp: 0x0\n"
            "Exception code: 0xc0000409\nFault offset: 0x00000000000a3b2e\n"
            "Faulting process id: 0x1a2c\nFaulting application path: C:\\x\\tic80.exe\n")
    out = installcheck.windows_crash(text)
    assert out[0] == "Windows recorded it crashing:"
    assert "  Faulting module name: ucrtbase.dll, version: 10.0.26100.1, time stamp: 0x0" in out
    assert any("0xc0000409 (fail-fast" in x for x in out)
    assert not any("process id" in x for x in out)
    assert installcheck.windows_crash("  ") == []
