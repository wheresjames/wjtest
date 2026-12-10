"""util: pid files (a process counts only when it is the one the file is for), run ids, expand."""

import subprocess
import sys

from wjtest import util


def test_a_process_with_the_folder_in_its_command_line_is_running(tmp_path):
    pid_file = tmp_path / "inst" / "pid"
    pid_file.parent.mkdir()
    p = subprocess.Popen([sys.executable, "-c", "import time, sys; time.sleep(30)", str(pid_file)])
    try:
        pid_file.write_text(f"{p.pid}\n")
        assert util.pid_alive(pid_file)
    finally:
        p.kill()
        p.wait()
    assert not util.pid_alive(pid_file)                    # gone


def test_a_stale_pid_file_naming_another_process_is_not_running(tmp_path):
    # After a crash: the number was taken since by something else (here: not naming the folder).
    pid_file = tmp_path / "inst" / "pid"
    pid_file.parent.mkdir()
    other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        pid_file.write_text(f"{other.pid}\n")
        assert not util.pid_owns(other.pid, pid_file)
        assert not util.pid_alive(pid_file)
    finally:
        other.kill()
        other.wait()


def test_no_or_bad_pid_file(tmp_path):
    assert not util.pid_alive(tmp_path / "pid")
    (tmp_path / "pid").write_text("nope")
    assert not util.pid_alive(tmp_path / "pid")


def test_run_ids_sort_by_time_and_never_repeat():
    import re
    a, b = util.run_id(), util.run_id()
    assert a != b and a[:15] <= b[:15]
    assert re.fullmatch(r"\d{8}-\d{6}-[0-9a-f]{6}", a)


def test_expand_puts_values_in_once():
    assert util.expand("{a} {b} ${x} {c}", {"a": "{b}", "b": "B"}) == "{b} B ${x} {c}"
    assert util.expand("{a}", {}) == "{a}"
