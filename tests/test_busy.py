"""Long silent steps in a machine (catalog/busy.py): output passed on, and while there's none,
what the guest is busy with, so working reads apart from hung."""

import subprocess
import sys

import pytest

from wjtest.catalog import busy


def test_cpu_time_as_ps_prints_it():
    assert busy.cpu_seconds("00:01:05") == 65 and busy.cpu_seconds("2-01:00:00") == 2 * 86400 + 3600
    assert busy.cpu_seconds("3:07.50") == 187.5                           # macOS


def test_the_busiest_by_cpu_between_two_samples():
    linux = "  10 00:00:01 /usr/bin/cc1plus\n  11 00:00:30 sshd\n  12 00:00:00 make\n"
    later = "  10 00:00:07 /usr/bin/cc1plus\n  11 00:00:30 sshd\n  13 00:00:01 cc1plus\n"
    a, b = busy.parse(linux, False), busy.parse(later, False)
    assert b[10] == ("cc1plus", 7.0)
    # 13 is new: what it used before the first sample is unknown, so it isn't counted
    assert busy.busiest(a, b) == "cc1plus 200%"
    win = "4\tcl\t12.5\n5\tlink\t1\n"
    assert busy.busiest(busy.parse(win, True), busy.parse("4\tcl\t15.5\n5\tlink\t1.3\n", True)) == "cl 100%, link 10%"
    assert busy.busiest(a, a) == ""


@pytest.mark.skipif(sys.platform == "win32", reason="sh")
def test_a_quiet_step_says_what_the_guest_is_busy_with(monkeypatch, capfd):
    """Its output reaches stdout as before; after QUIET_S without any, a note every EVERY_S."""
    monkeypatch.setattr(busy, "QUIET_S", 1.0)
    monkeypatch.setattr(busy, "EVERY_S", 1.0)
    monkeypatch.setattr(busy, "SAMPLE_S", 0.1)
    seen = []
    monkeypatch.setattr(busy.ui, "log", seen.append)

    class G:
        windows = False

    class VM:
        g = G()
        samples = iter(["1 00:00:01 vcpkg\n", "1 00:00:03 vcpkg\n"] * 10)

        def argv(self, command):
            return ["sh", "-c", command]

        def ssh(self, command, capture=False):
            return subprocess.CompletedProcess([], 0, next(self.samples), "")
    rc = busy.ssh(VM(), "echo started; sleep 3.5; echo done; exit 3", "building angle")
    assert rc == 3
    out = capfd.readouterr().out
    assert "started" in out and "done" in out
    assert seen and all(n.startswith("building angle: still working (0 min without output): vcpkg") for n in seen)
