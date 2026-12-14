"""providers/checkrun.py: a guest's run.py that crashes still leaves a report saying so."""

import json
import os
import subprocess

from wjtest.providers import checkrun


class FakeVM:
    def __init__(self, text: str, rc: int):
        self.text, self.rc, self.commands = text, rc, []

    def ssh(self, command, *, stdout=None, **kw):
        self.commands.append(command)
        os.write(stdout, self.text.encode())
        return subprocess.CompletedProcess([command], self.rc)


TRACEBACK = ("C1 ok\nTraceback (most recent call last):\n  File \"run.py\", line 9, in <module>\n"
             "    proc.pids()\nFileNotFoundError: [Errno 2] No such file or directory: '/proc'\n")


def test_a_crash_before_any_results_is_an_error_with_its_traceback(tmp_path, capfd):
    vm = FakeVM(TRACEBACK, 1)
    rc = checkrun.run(vm, "python3 run.py 2>&1", tmp_path)
    assert TRACEBACK in capfd.readouterr().out          # still shown as it comes
    assert (tmp_path / "logs" / "checks.log").read_text() == TRACEBACK
    assert checkrun.finish(tmp_path, rc) == 1
    r = json.loads((tmp_path / "results.json").read_text())
    (only,) = r["results"]
    assert only["result"] == "ERROR" and only["id"] == "run.py"
    assert "exit status 1" in only["details"][0] and "No such file or directory: '/proc'" in only["details"][1]
    assert only["evidence"] == [["checks.log", "logs/checks.log"]]


def test_no_results_is_never_a_pass(tmp_path):
    assert checkrun.finish(tmp_path, checkrun.run(FakeVM("", 0), "true", tmp_path)) == 1


def test_results_from_the_guest_are_left_alone(tmp_path):
    (tmp_path / "results.json").write_text("stale")       # an earlier run's: removed at the start
    rc = checkrun.run(FakeVM("C1 FAIL\n", 1), "run", tmp_path)
    assert not (tmp_path / "results.json").exists()
    (tmp_path / "results.json").write_text('{"results": []}')  # what the rsync brought back
    assert checkrun.finish(tmp_path, rc) == 1
    assert (tmp_path / "results.json").read_text() == '{"results": []}'
