"""A program started apart from this process, with what it starts in turn, as one group: the
emulator (whose qemu is its child), found again by its id after wjtestd restarts.

    detached()      Popen's arguments for a program of its own group, without a console
    alive(leader)   whether any process of its group runs
    end(leader, force)  the group asked to end (force: killed)

POSIX: a session of its own (setsid), the leader's id its process group's; alive and end by
killpg. Windows: a process group of its own without a console window; alive while the leader
or any process descended from it runs (the emulator's qemu outlives an emulator.exe that's
gone), end by taskkill /T, whose /F kills.
"""

from __future__ import annotations

import contextlib
import os
import signal
import subprocess
import sys

WINDOWS = sys.platform == "win32"


def detached() -> dict:
    if WINDOWS:
        return {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW}
    return {"start_new_session": True}


def alive(leader) -> bool:
    if not leader:
        return False
    try:
        leader = int(leader)
    except (TypeError, ValueError):
        return False
    if WINDOWS:
        return bool(tree(leader, processes()))
    # The leader is reaped first when this process started it (a run, a lease): a zombie still
    # counts for killpg.
    with contextlib.suppress(ChildProcessError, OSError):
        os.waitpid(leader, os.WNOHANG)
    try:
        os.killpg(leader, 0)
        return True
    except PermissionError:
        return True
    except OSError:
        return False


def end(leader, force: bool = False) -> None:
    if not leader:
        return
    if WINDOWS:
        subprocess.run(["taskkill", "/PID", str(int(leader)), "/T", *(["/F"] if force else [])],
                       capture_output=True, timeout=60)
        return
    with contextlib.suppress(OSError):
        os.killpg(int(leader), signal.SIGKILL if force else signal.SIGTERM)


def tree(leader: int, procs: dict[int, int]) -> set[int]:
    """The leader and every process descended from it that runs, of procs ({pid: parent})."""
    out = {leader} if leader in procs else set()
    kids: dict[int, list[int]] = {}
    for pid, parent in procs.items():
        kids.setdefault(parent, []).append(pid)
    todo = [leader]
    while todo:
        for k in kids.get(todo.pop(), []):
            if k not in out and k != leader:
                out.add(k)
                todo.append(k)
    return out


def processes() -> dict[int, int]:
    """Windows: every process running, {pid: its parent's pid} (a Toolhelp snapshot)."""
    import ctypes
    from ctypes import wintypes

    class Entry(ctypes.Structure):
        _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("th32ProcessID", wintypes.DWORD),
                    ("th32DefaultHeapID", ctypes.c_size_t), ("th32ModuleID", wintypes.DWORD),
                    ("cntThreads", wintypes.DWORD), ("th32ParentProcessID", wintypes.DWORD),
                    ("pcPriClassBase", ctypes.c_long), ("dwFlags", wintypes.DWORD), ("szExeFile", ctypes.c_char * 260)]
    k32 = ctypes.windll.kernel32
    k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    snap = k32.CreateToolhelp32Snapshot(0x2, 0)          # TH32CS_SNAPPROCESS
    if snap in (None, wintypes.HANDLE(-1).value):
        return {}
    out: dict[int, int] = {}
    try:
        e = Entry()
        e.dwSize = ctypes.sizeof(Entry)
        ok = k32.Process32First(snap, ctypes.byref(e))
        while ok:
            out[e.th32ProcessID] = e.th32ParentProcessID
            ok = k32.Process32Next(snap, ctypes.byref(e))
    finally:
        k32.CloseHandle(snap)
    return out
