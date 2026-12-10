"""The whole machine's load, for the widget: CPU %, load average, memory
and disk. Standard library only (no psutil), and nothing else of wjtest's: the widget copies
this file onto physical machines that have no wjtest (`wjtest physical widget`).

    s = Sampler(Path.home())
    s.sample()      # {"t", "cpu", "load", "ncpu", "mem_used", "mem_total", "disk_free", "disk_total"}

CPU % is the share of time not idle since the previous sample (None on the first). Memory is
in bytes: used is what applications hold (Linux: total - MemAvailable; macOS: app memory, wired
and compressed, as Activity Monitor counts it; Windows: total - available).
"""

from __future__ import annotations

import collections
import ctypes
import ctypes.util
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

MACOS = sys.platform == "darwin"
WINDOWS = sys.platform == "win32"


# ---- Linux ----------------------------------------------------------------------------------

def parse_proc_stat(text: str) -> tuple[int, int] | None:
    """(busy, total) jiffies from /proc/stat's first line; idle and iowait count as idle."""
    for line in text.splitlines():
        if line.startswith("cpu "):
            v = [int(x) for x in line.split()[1:]]
            idle = v[3] + (v[4] if len(v) > 4 else 0)
            total = sum(v[:8])                 # guest times are already in user and nice
            return total - idle, total
    return None


def parse_meminfo(text: str) -> tuple[int, int] | None:
    """(used, total) bytes: total - MemAvailable (older kernels: free + buffers + cached)."""
    kb = {}
    for line in text.splitlines():
        k, _, rest = line.partition(":")
        parts = rest.split()
        if parts and parts[0].isdigit():
            kb[k] = int(parts[0])
    if "MemTotal" not in kb:
        return None
    avail = kb.get("MemAvailable")
    if avail is None:
        avail = kb.get("MemFree", 0) + kb.get("Buffers", 0) + kb.get("Cached", 0)
    return (kb["MemTotal"] - avail) * 1024, kb["MemTotal"] * 1024


def _linux_cpu() -> tuple[int, int] | None:
    try:
        return parse_proc_stat(Path("/proc/stat").read_text())
    except OSError:
        return None


def _linux_mem() -> tuple[int, int] | None:
    try:
        return parse_meminfo(Path("/proc/meminfo").read_text())
    except OSError:
        return None


# ---- macOS (Mach, through ctypes) ------------------------------------------------------------

HOST_CPU_LOAD_INFO, HOST_VM_INFO64 = 3, 4


class _VMStats64(ctypes.Structure):
    """vm_statistics64 (mach/vm_statistics.h)."""
    _fields_ = [(n, ctypes.c_uint32) for n in ("free_count", "active_count", "inactive_count", "wire_count")] + \
        [(n, ctypes.c_uint64) for n in ("zero_fill_count", "reactivations", "pageins", "pageouts", "faults",
                                        "cow_faults", "lookups", "hits", "purges")] + \
        [(n, ctypes.c_uint32) for n in ("purgeable_count", "speculative_count")] + \
        [(n, ctypes.c_uint64) for n in ("decompressions", "compressions", "swapins", "swapouts")] + \
        [(n, ctypes.c_uint32) for n in ("compressor_page_count", "throttled_count", "external_page_count",
                                        "internal_page_count")] + \
        [("total_uncompressed_pages_in_compressor", ctypes.c_uint64)]


class _Mach:
    def __init__(self):
        lib = ctypes.CDLL(ctypes.util.find_library("System") or "/usr/lib/libSystem.B.dylib")
        lib.mach_host_self.restype = ctypes.c_uint32
        self.host = lib.mach_host_self()
        self.lib = lib
        self.page = self._sysctl_int(b"hw.pagesize") or 16384
        self.total = self._sysctl_int(b"hw.memsize") or 0

    def _sysctl_int(self, name: bytes) -> int:
        v = ctypes.c_uint64(0)
        size = ctypes.c_size_t(8)
        if self.lib.sysctlbyname(name, ctypes.byref(v), ctypes.byref(size), None, ctypes.c_size_t(0)) != 0:
            return 0
        return v.value if size.value == 8 else v.value & 0xFFFFFFFF

    def cpu(self) -> tuple[int, int] | None:
        ticks = (ctypes.c_uint32 * 4)()        # user, system, idle, nice
        count = ctypes.c_uint32(4)
        if self.lib.host_statistics(self.host, HOST_CPU_LOAD_INFO, ticks, ctypes.byref(count)) != 0:
            return None
        total = sum(ticks)
        return total - ticks[2], total

    def mem(self) -> tuple[int, int] | None:
        st = _VMStats64()
        count = ctypes.c_uint32(ctypes.sizeof(st) // 4)
        if self.lib.host_statistics64(self.host, HOST_VM_INFO64, ctypes.byref(st), ctypes.byref(count)) != 0:
            return None
        return mac_used(st, self.page), self.total


def mac_used(st, page: int) -> int:
    """Activity Monitor's "Memory Used": app memory (internal minus purgeable), wired, compressed."""
    app = max(0, st.internal_page_count - st.purgeable_count)
    return (app + st.wire_count + st.compressor_page_count) * page


# ---- Windows (kernel32, through ctypes) ------------------------------------------------------

class _FileTime(ctypes.Structure):
    _fields_ = [("lo", ctypes.c_uint32), ("hi", ctypes.c_uint32)]

    @property
    def value(self) -> int:
        return (self.hi << 32) | self.lo


class _MemStatusEx(ctypes.Structure):
    _fields_ = [("dwLength", ctypes.c_uint32), ("dwMemoryLoad", ctypes.c_uint32),
                ("ullTotalPhys", ctypes.c_uint64), ("ullAvailPhys", ctypes.c_uint64),
                ("ullTotalPageFile", ctypes.c_uint64), ("ullAvailPageFile", ctypes.c_uint64),
                ("ullTotalVirtual", ctypes.c_uint64), ("ullAvailVirtual", ctypes.c_uint64),
                ("ullAvailExtendedVirtual", ctypes.c_uint64)]


def _win_cpu() -> tuple[int, int] | None:
    idle, kernel, user = _FileTime(), _FileTime(), _FileTime()
    if not ctypes.windll.kernel32.GetSystemTimes(ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user)):
        return None
    total = kernel.value + user.value         # kernel time includes idle time
    return total - idle.value, total


def _win_mem() -> tuple[int, int] | None:
    m = _MemStatusEx()
    m.dwLength = ctypes.sizeof(m)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m)):
        return None
    return m.ullTotalPhys - m.ullAvailPhys, m.ullTotalPhys


# ---- the sampler -----------------------------------------------------------------------------

class Sampler:
    """Samples the machine; keeps the last `keep` samples (the widget's sparkline)."""

    def __init__(self, disk: Path | str | None = None, keep: int = 300):
        self.disk = str(disk or Path.home())
        self.history: collections.deque[dict] = collections.deque(maxlen=keep)
        self._prev: tuple[int, int] | None = None
        self._mach = None
        if MACOS:
            try:
                self._mach = _Mach()
            except (OSError, AttributeError):
                self._mach = None

    def _cpu_raw(self) -> tuple[int, int] | None:
        try:
            if WINDOWS:
                return _win_cpu()
            if MACOS:
                return self._mach.cpu() if self._mach else None
            return _linux_cpu()
        except (OSError, AttributeError, ValueError):
            return None

    def _mem(self) -> tuple[int, int] | None:
        try:
            if WINDOWS:
                return _win_mem()
            if MACOS:
                return (self._mach.mem() if self._mach else None) or _vm_stat_mem()
            return _linux_mem()
        except (OSError, AttributeError, ValueError):
            return None

    def sample(self) -> dict:
        now = self._cpu_raw()
        cpu = None
        if now and self._prev and now[1] > self._prev[1]:
            busy, total = now[0] - self._prev[0], now[1] - self._prev[1]
            cpu = round(max(0.0, min(100.0, 100.0 * busy / total)), 1)
        if now:
            self._prev = now
        mem = self._mem()
        try:
            load = round(os.getloadavg()[0], 2)
        except (OSError, AttributeError):
            load = None
        try:
            du = shutil.disk_usage(self.disk)
            disk = (du.free, du.total)
        except OSError:
            disk = (None, None)
        s = {"t": time.time(), "cpu": cpu, "load": load, "ncpu": os.cpu_count() or 1,
             "mem_used": mem[0] if mem else None, "mem_total": mem[1] if mem else None,
             "disk_free": disk[0], "disk_total": disk[1]}
        self.history.append(s)
        return s

    def cpu_history(self, n: int = 60) -> list[float]:
        return [x["cpu"] for x in list(self.history)[-n:] if x["cpu"] is not None]


def _vm_stat_mem() -> tuple[int, int] | None:
    """macOS without Mach through ctypes: `vm_stat` and `sysctl hw.memsize`."""
    try:
        out = subprocess.run(["vm_stat"], capture_output=True, text=True, timeout=5).stdout
        total = int(subprocess.run(["sysctl", "-n", "hw.memsize"], capture_output=True, text=True,
                                   timeout=5).stdout.strip())
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    return parse_vm_stat(out, total)


def parse_vm_stat(text: str, total: int) -> tuple[int, int] | None:
    page = 4096
    vals: dict[str, int] = {}
    for line in text.splitlines():
        if "page size of" in line:
            digits = [w for w in line.split() if w.isdigit()]
            if digits:
                page = int(digits[0])
            continue
        k, _, v = line.partition(":")
        v = v.strip().rstrip(".")
        if v.isdigit():
            vals[k.strip().strip('"')] = int(v)
    if not vals:
        return None
    app = max(0, vals.get("Anonymous pages", 0) - vals.get("Pages purgeable", 0))
    used = (app + vals.get("Pages wired down", 0) + vals.get("Pages occupied by compressor", 0)) * page
    return used, total
