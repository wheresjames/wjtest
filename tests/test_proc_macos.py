"""agent/proc.py on macOS: ps and lsof's output read the way Linux's /proc is."""

import subprocess
import sys

import pytest

from wjtest import AGENT


@pytest.fixture
def proc(monkeypatch):
    monkeypatch.syspath_prepend(str(AGENT))
    sys.modules.pop("proc", None)
    import proc
    monkeypatch.setattr(proc, "MACOS", True)
    yield proc
    sys.modules.pop("proc", None)


def answer(monkeypatch, proc, out, rc=0):
    seen = []

    def fake(args, **kw):
        seen.append(args)
        return subprocess.CompletedProcess(args, rc, out, "")
    monkeypatch.setattr(proc.subprocess, "run", fake)
    return seen


def test_lsof_sockets(monkeypatch, proc):
    # lsof -F PnT, as macOS 27 gives it: a listener, a connection on loopback, UDP on all.
    out = ("p501\nf3\nPTCP\nn*:65231\nTST=LISTEN\nTQR=0\nf4\nPTCP\nn127.0.0.1:65232->127.0.0.1:65231\n"
           "TST=ESTABLISHED\nf5\nPUDP\nn*:59466\nf6\nPTCP\nn[::1]:7000->[::1]:443\nTST=ESTABLISHED\n")
    seen = answer(monkeypatch, proc, out)
    got = proc.sockets([501])
    assert seen[0][:5] == ["lsof", "-a", "-p", "501", "-i"]
    assert got == {("tcp", ("0.0.0.0", 65231), ("", 0), True),
                   ("tcp", ("127.0.0.1", 65232), ("127.0.0.1", 65231), False),
                   ("udp", ("0.0.0.0", 59466), ("", 0), False),
                   ("tcp", ("::1", 7000), ("::1", 443), False)}
    assert proc.sockets([]) == set()


def test_cpu_time_and_pids(monkeypatch, proc):
    answer(monkeypatch, proc, "1-02:03:04.50\n")
    assert proc.cpu_seconds(7) == 86400 + 2 * 3600 + 3 * 60 + 4.5
    answer(monkeypatch, proc, "", rc=1)
    with pytest.raises(OSError):
        proc.cpu_seconds(7)
    monkeypatch.setattr(proc.os, "getuid", lambda: 501)
    answer(monkeypatch, proc, "  10   501 S    /Applications/My App.app/Contents/MacOS/averyveryverylongprogramname\n"
                              "  11   502 S    /usr/local/bin/averyveryverylongprogramname\n"
                              "  12   501 Z    /usr/local/bin/averyveryverylongprogramname\n"
                              "  13   501 S    /usr/bin/other\n")
    assert proc.pids("averyveryverylongprogramname") == [10]
    assert proc.pids("averyveryverylongprogramname", mine=False) == [10, 11]
