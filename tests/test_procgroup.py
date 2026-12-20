import subprocess
import sys
import time

import pytest

from wjtest.mobile import procgroup


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX process groups")
def test_a_detached_group_runs_until_it_is_ended_with_its_children():
    p = subprocess.Popen(["sh", "-c", "sleep 60 & sleep 60"], **procgroup.detached())
    try:
        assert procgroup.alive(p.pid)
        procgroup.end(p.pid)
        for _ in range(40):
            if not procgroup.alive(p.pid):
                break
            time.sleep(0.1)
        assert not procgroup.alive(p.pid)
    finally:
        procgroup.end(p.pid, force=True)
    assert not procgroup.alive(None) and not procgroup.alive("x")


def test_on_windows_a_group_is_its_leaders_tree_and_ends_by_taskkill(monkeypatch):
    procs = {4: 0, 100: 4, 200: 100, 201: 200, 300: 4}       # 100 the emulator, 200 its qemu, 201 qemu's
    assert procgroup.tree(100, procs) == {100, 200, 201}
    assert procgroup.tree(100, {200: 100, 201: 200}) == {200, 201}     # its qemu outlives it
    assert procgroup.tree(100, {300: 4}) == set()
    monkeypatch.setattr(procgroup, "WINDOWS", True)
    monkeypatch.setattr(procgroup, "processes", lambda: {200: 100})
    assert procgroup.alive(100)
    monkeypatch.setattr(procgroup, "processes", lambda: {300: 4})
    assert not procgroup.alive(100)
    ran = []
    monkeypatch.setattr(procgroup.subprocess, "run", lambda argv, **kw: ran.append(argv))
    procgroup.end(100)
    procgroup.end(100, force=True)
    assert ran == [["taskkill", "/PID", "100", "/T"], ["taskkill", "/PID", "100", "/T", "/F"]]
    if not hasattr(subprocess, "CREATE_NO_WINDOW"):
        monkeypatch.setattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200, raising=False)
        monkeypatch.setattr(subprocess, "CREATE_NO_WINDOW", 0x8000000, raising=False)
    assert procgroup.detached() == {"creationflags": 0x200 | 0x8000000}
