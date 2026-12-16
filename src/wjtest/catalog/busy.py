"""Long steps in a machine that print nothing for minutes (a vcpkg library building, an installer
unpacking): their output passed on as it comes, and while there's none, a note every few minutes
saying what the guest is busy with, so working reads apart from hung (in this terminal, the
job's log and the UI's progress).

What it's busy with: the processes that used the most CPU time over a few seconds, measured
in the guest (ps on Linux and macOS, Get-Process on Windows), by name.
"""

from __future__ import annotations

import os
import subprocess
import sys
import threading
import time

from .. import progress, ui

QUIET_S = 180.0        # this long without output, then a note
EVERY_S = 120.0        # and again this often while it stays quiet
SAMPLE_S = 3.0         # the two samples a note compares, this far apart

WINDOWS_PS = ("Get-Process | ForEach-Object { \"$($_.Id)`t$($_.ProcessName)`t$([math]::Round([double]$_.CPU, 2))\" }")
POSIX_PS = "ps -Ao pid=,time=,comm="


def cpu_seconds(text: str) -> float:
    """ps's TIME ([DD-]HH:MM:SS, MM:SS.ss): seconds."""
    days, _, rest = text.rpartition("-")
    secs = 0.0
    for part in rest.split(":"):
        secs = secs * 60 + float(part or 0)
    return secs + (int(days) * 86400 if days.isdigit() else 0)


def parse(out: str, windows: bool) -> dict[int, tuple[str, float]]:
    """{pid: (name, CPU seconds so far)} from the guest's process list."""
    procs = {}
    for line in out.splitlines():
        try:
            if windows:
                pid, name, cpu = line.split("\t")
                procs[int(pid)] = (name, float(cpu or 0))
            else:
                pid, cpu, comm = line.split(None, 2)
                procs[int(pid)] = (os.path.basename(comm.strip()), cpu_seconds(cpu))
        except ValueError:
            continue
    return procs


def busiest(before: dict[int, tuple[str, float]], after: dict[int, tuple[str, float]], most: int = 3) -> str:
    """The names that used the most CPU between two samples, with their share of one core:
    "cl.exe 190%, link.exe 12%"; "" when nothing did."""
    used: dict[str, float] = {}
    for pid, (name, cpu) in after.items():
        was = before.get(pid)
        d = cpu - (was[1] if was and was[0] == name else cpu)
        if d > 0:
            used[name] = used.get(name, 0.0) + d
    top = sorted(used.items(), key=lambda x: -x[1])[:most]
    return ", ".join(f"{n} {round(100 * d / SAMPLE_S)}%" for n, d in top if d / SAMPLE_S >= 0.02)


def guest_busy(vm) -> str:
    """What the guest is busy with now, in a few words ("" when it can't be told)."""
    windows = bool(getattr(vm.g, "windows", False))
    cmd = WINDOWS_PS if windows else POSIX_PS

    def sample():
        try:
            r = vm.ssh(cmd, capture=True)
        except (OSError, subprocess.SubprocessError):
            return {}
        return parse(r.stdout or "", windows) if r.returncode == 0 else {}
    a = sample()
    time.sleep(SAMPLE_S)
    b = sample()
    if not b:
        return ""
    return busiest(a, b) or "nothing using the CPU"


def ssh(vm, command: str, label: str = "") -> int:
    """vm.ssh(command) for a long step: its output passed on to this process's stdout as it
    comes; while there is none for QUIET_S, what the guest is busy with every EVERY_S.
    Returns its exit status."""
    argv = getattr(vm, "argv", None)
    if argv is None:                                   # a VM object without a command line: as it was
        return vm.ssh(command).returncode
    from ..providers.qemu import ssh_env
    sys.stdout.flush()
    p = subprocess.Popen(argv(command), env=ssh_env(), stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    last = [time.monotonic()]

    def pump():
        out = getattr(sys.stdout, "buffer", None)
        while data := p.stdout.read1(65536) if hasattr(p.stdout, "read1") else p.stdout.read(65536):
            last[0] = time.monotonic()
            if out is not None:
                out.write(data)
                out.flush()
            else:
                sys.stdout.write(data.decode(errors="replace"))
                sys.stdout.flush()
    t = threading.Thread(target=pump, daemon=True)
    t.start()
    noted = 0.0
    try:
        while p.poll() is None:
            time.sleep(1)
            now = time.monotonic()
            quiet = now - last[0]
            if quiet >= QUIET_S and now - noted >= EVERY_S:
                noted = now
                what = guest_busy(vm)
                if p.poll() is not None:
                    break
                note = f"{label + ': ' if label else ''}still working ({int(quiet // 60)} min without output)" + \
                       (f": {what}" if what else "")
                ui.log(note)
                progress.report(None, note, force=True)
    except BaseException:
        p.terminate()
        raise
    finally:
        rc = p.wait()
        t.join(5)
    return rc
