"""wjtest ssh: a command runs in /bin/sh on macOS guests, whose login shell is zsh."""

import shutil
import subprocess
from types import SimpleNamespace

import pytest

from wjtest import ui
from wjtest.cli import guestcmds

SPLIT = 'P="echo split into words"; $P'


def test_on_macos_the_command_runs_in_sh_elsewhere_as_given():
    assert guestcmds.remote_line(SPLIT, macos=False) == SPLIT
    assert guestcmds.remote_line(SPLIT, macos=True) == "/bin/sh -c 'P=\"echo split into words\"; $P'"
    assert guestcmds.remote_line("echo 'it''s'", macos=True) == "/bin/sh -c 'echo '\"'\"'it'\"'\"''\"'\"'s'\"'\"''"


@pytest.mark.skipif(not shutil.which("zsh"), reason="no zsh here")
def test_zsh_given_the_line_splits_words_as_sh_does():
    # What macOS's sshd does with it: the login shell (zsh) runs the line.
    plain = subprocess.run(["zsh", "-c", SPLIT], capture_output=True, text=True)
    assert plain.returncode != 0                                   # zsh: "echo split into words": not found
    wrapped = subprocess.run(["zsh", "-c", guestcmds.remote_line(SPLIT, macos=True)], capture_output=True, text=True)
    assert wrapped.returncode == 0 and wrapped.stdout == "split into words\n"


@pytest.mark.parametrize("macos", [True, False])
def test_ssh_passes_the_line_to_the_vm(monkeypatch, macos):
    seen = {}
    vm = SimpleNamespace(g=SimpleNamespace(macos=macos),
                         argv=lambda line, tty="": seen.setdefault("line", line) and ["ssh", "guest", line])
    monkeypatch.setattr(guestcmds, "running_vm", lambda name, layout: vm)
    monkeypatch.setattr(ui, "JSON", True)
    monkeypatch.setattr(subprocess, "run", lambda cmd: SimpleNamespace(returncode=0))
    assert guestcmds.ssh("macos-27", ["--", "make", "-j4"], None) == 0
    assert seen["line"] == ("/bin/sh -c 'make -j4'" if macos else "make -j4")


def test_a_stopped_vm_says_when_and_why():
    import datetime as dt
    from wjtest.catalog import guests
    now = dt.datetime(2026, 12, 14, 12, 0).timestamp()                  # local time, whatever the zone
    assert guests.stop_note({}) == "" and guests.stop_note({"last_stop": None}) == ""
    today = dt.datetime(2026, 12, 14, 11, 2).timestamp()
    assert guests.stop_note({"last_stop": {"at": today, "reason": "idle"}}, now=now) == "stopped at 11:02: idle"
    before = dt.datetime(2026, 12, 11, 9, 30).timestamp()
    assert guests.stop_note({"last_stop": {"at": before, "reason": "the VM stopped by itself"}}, now=now) == \
        "stopped at Dec 11 09:30: the VM stopped by itself"


def test_a_command_on_a_stopped_vm_says_why(monkeypatch):
    from wjtest import ui
    from wjtest.providers import qemu
    g = SimpleNamespace(ref="debian-13/work", instance_meta=lambda: {"last_stop": {"at": 1797249600, "reason": "wjtest vm down by bob"}})
    vm = SimpleNamespace(g=g, running=lambda: False)
    with pytest.raises(ui.Fatal) as e:
        qemu.VM.need_running(vm)
    assert "debian-13/work is not running (stopped at" in str(e.value) and "wjtest vm down by bob)" in str(e.value)
