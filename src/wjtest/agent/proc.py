"""Processes from outside, for checks that measure an application: its CPU time, memory, whether
it runs, its arguments, the session's compositor, its sockets. Linux (/proc), Windows
(kernel32, netstat) and macOS (ps, lsof). In the check bundle next to the project's runner:

    import proc
    pid = proc.pids("myapp")[0]
    share = proc.cpu_share(pid, 5)              # of one core, over 5 s
    print(proc.rss_mb(pid), proc.args(pid))
    w = proc.SocketWatch(["myapp"]); w.start()  # its sockets, sampled until stop()
    ... the checks ...
    w.stop(); print(w.seen)                     # each socket that was network use, first seen when

Standard library only.
"""

import ipaddress
import os
import re
import subprocess
import sys
import threading
import time

WINDOWS = sys.platform == "win32"
MACOS = sys.platform == "darwin"

if WINDOWS:
    import ctypes
    from ctypes import wintypes

    class _MEMCOUNTERS(ctypes.Structure):
        _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD)] + \
                   [(n, ctypes.c_size_t) for n in ("PeakWorkingSetSize", "WorkingSetSize", "QuotaPeakPagedPoolUsage",
                                                   "QuotaPagedPoolUsage", "QuotaPeakNonPagedPoolUsage",
                                                   "QuotaNonPagedPoolUsage", "PagefileUsage", "PeakPagefileUsage")]

    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _k32.OpenProcess.restype = wintypes.HANDLE
    _psapi = ctypes.WinDLL("psapi")

    def _open(pid):
        h = _k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            raise OSError(f"no process {pid}")
        return h


def _ps(pid, field):
    """macOS: one of ps's fields for a process. OSError: it's gone."""
    r = subprocess.run(["ps", "-o", f"{field}=", "-p", str(int(pid))], capture_output=True, text=True, timeout=10)
    if r.returncode != 0 or not r.stdout.strip():
        raise OSError(f"no process {pid}")
    return r.stdout.strip()


def _mac_args(pid):
    """macOS: a process's whole argv, from the kernel (KERN_PROCARGS2: argc, the executable's
    path, then argv), so arguments with spaces stay whole; ps's when that can't be read."""
    import ctypes
    import struct
    libc = ctypes.CDLL(None, use_errno=True)
    mib = (ctypes.c_int * 3)(1, 49, int(pid))           # CTL_KERN, KERN_PROCARGS2
    size = ctypes.c_size_t(1 << 18)
    buf = ctypes.create_string_buffer(size.value)
    if libc.sysctl(mib, 3, buf, ctypes.byref(size), None, 0) == 0 and size.value > 4:
        raw = buf.raw[:size.value]
        argc = struct.unpack_from("i", raw)[0]
        rest = raw[4:].split(b"\0", 1)[1].lstrip(b"\0")  # past the executable's path and its padding
        return [a.decode(errors="replace") for a in rest.split(b"\0")[:argc]]
    return _ps(pid, "args").split()                     # another user's: no better


def cpu_seconds(pid):
    """The process's CPU time so far (user and system), in seconds. OSError: it's gone (or not
    readable: another account's on Windows)."""
    if WINDOWS:
        h = _open(pid)
        try:
            times = [wintypes.FILETIME() for _ in range(4)]
            _k32.GetProcessTimes(h, *[ctypes.byref(t) for t in times])
            kernel, user = times[2], times[3]
            return ((kernel.dwHighDateTime << 32 | kernel.dwLowDateTime) +
                    (user.dwHighDateTime << 32 | user.dwLowDateTime)) / 1e7
        finally:
            _k32.CloseHandle(h)
    if MACOS:                                   # ps's TIME: [[dd-]hh:]mm:ss.cc, user and system
        t, days = _ps(pid, "time"), 0
        if "-" in t:
            d, t = t.split("-", 1)
            days = int(d)
        secs = 0.0
        for part in t.split(":"):
            secs = secs * 60 + float(part)
        return days * 86400 + secs
    with open(f"/proc/{pid}/stat") as f:
        fields = f.read().rsplit(")", 1)[1].split()
    return (int(fields[11]) + int(fields[12])) / os.sysconf("SC_CLK_TCK")


def rss_mb(pid):
    """Its resident memory (Windows: working set), in MB."""
    if WINDOWS:
        h = _open(pid)
        try:
            m = _MEMCOUNTERS(cb=ctypes.sizeof(_MEMCOUNTERS))
            _psapi.GetProcessMemoryInfo(h, ctypes.byref(m), m.cb)
            return m.WorkingSetSize / (1024 * 1024)
        finally:
            _k32.CloseHandle(h)
    if MACOS:
        return int(_ps(pid, "rss")) / 1024
    with open(f"/proc/{pid}/status") as f:
        for line in f:
            if line.startswith("VmRSS:"):
                return int(line.split()[1]) / 1024
    return 0.0


def _zombie(pid):
    try:
        with open(f"/proc/{pid}/stat") as f:
            return f.read().rsplit(")", 1)[1].split()[0] == "Z"
    except OSError:
        return True


def alive(pid):
    """Running: not gone, not a zombie."""
    if not pid:
        return False
    if WINDOWS:
        try:
            h = _open(pid)
        except OSError:
            return False
        try:
            code = wintypes.DWORD()
            _k32.GetExitCodeProcess(h, ctypes.byref(code))
            return code.value == 259  # STILL_ACTIVE
        finally:
            _k32.CloseHandle(h)
    if MACOS:
        try:
            return "Z" not in _ps(pid, "stat")
        except OSError:
            return False
    return os.path.exists(f"/proc/{pid}") and not _zombie(pid)


def args(pid):
    """Its arguments after the program."""
    if WINDOWS:
        r = subprocess.run(["powershell", "-NoProfile", "-Command",
                            f"(Get-CimInstance Win32_Process -Filter 'ProcessId = {int(pid)}').CommandLine"],
                           capture_output=True, text=True, timeout=20)
        words = [w[1:-1] if w.startswith('"') and w.endswith('"') else w
                 for w in re.findall(r'"[^"]*"|\S+', r.stdout.strip())]
        return words[1:]
    if MACOS:
        return _mac_args(pid)[1:]
    with open(f"/proc/{pid}/cmdline", "rb") as f:
        return [a.decode(errors="replace") for a in f.read().split(b"\0")[1:] if a]


def name(pid):
    """Its program's name (Linux: the kernel's, at most 15 characters; Windows: without .exe;
    macOS: its executable's file name); "" when it's gone."""
    if WINDOWS:
        r = subprocess.run(["tasklist", "/FI", f"PID eq {int(pid)}", "/FO", "CSV", "/NH"],
                           capture_output=True, text=True, timeout=20)
        row = r.stdout.strip().splitlines()[0] if r.stdout.strip() else ""
        return row.split('","')[0].strip('"').removesuffix(".exe") if row.startswith('"') else ""
    if MACOS:
        try:
            return os.path.basename(_ps(pid, "comm"))
        except OSError:
            return ""
    try:
        with open(f"/proc/{pid}/comm") as f:
            return f.read().strip()
    except OSError:
        return ""


def parent(pid):
    """Its parent's pid (0 when unknown)."""
    if WINDOWS:
        r = subprocess.run(["powershell", "-NoProfile", "-Command",
                            f"(Get-CimInstance Win32_Process -Filter 'ProcessId = {int(pid)}').ParentProcessId"],
                           capture_output=True, text=True, timeout=20)
        return int(r.stdout.strip()) if r.stdout.strip().isdigit() else 0
    if MACOS:
        try:
            return int(_ps(pid, "ppid"))
        except (OSError, ValueError):
            return 0
    try:
        with open(f"/proc/{pid}/stat") as f:
            return int(f.read().rsplit(")", 1)[1].split()[1])
    except (OSError, ValueError, IndexError):
        return 0


def pids(program, mine=True):
    """The pids running a program, by its name ("myapp", or "myapp.exe" on Windows); on Linux
    and macOS with `mine`, only this user's."""
    program = os.path.basename(str(program))
    if WINDOWS:
        exe = program if program.lower().endswith(".exe") else program + ".exe"
        r = subprocess.run(["tasklist", "/FI", f"IMAGENAME eq {exe}", "/FO", "CSV", "/NH"],
                           capture_output=True, text=True, timeout=20)
        return sorted(int(row.split('","')[1]) for row in r.stdout.splitlines() if row.startswith('"') and '","' in row)
    if MACOS:
        # ps's comm is the executable's whole path (pgrep's names stop at 16 characters).
        r = subprocess.run(["ps", "-axo", "pid=,uid=,stat=,comm="], capture_output=True, text=True, timeout=10)
        found = []
        for row in r.stdout.splitlines():
            f = row.split(None, 3)
            if (len(f) == 4 and os.path.basename(f[3]) == program and "Z" not in f[2]
                    and (not mine or int(f[1]) == os.getuid())):
                found.append(int(f[0]))
        return sorted(found)
    want, uid, out = program[:15], os.getuid(), []
    for d in os.listdir("/proc"):
        if not d.isdigit():
            continue
        try:
            if mine and os.stat(f"/proc/{d}").st_uid != uid:
                continue
            with open(f"/proc/{d}/comm") as f:
                if f.read().strip() == want and not _zombie(int(d)):
                    out.append(int(d))
        except OSError:
            pass
    return sorted(out)


COMPOSITORS = ["gnome-shell", "kwin_wayland", "kwin_x11", "mutter", "xfwm4", "labwc", "sway", "marco",
               "muffin", "cinnamon", "openbox", "i3"]


def compositor_pid():
    """The session's window manager or compositor, when it runs as this user (Windows: the
    Desktop Window Manager, readable only from an elevated process; macOS: WindowServer, whose
    CPU time ps reads though it isn't ours); 0 when none is found."""
    if WINDOWS:
        r = subprocess.run(["powershell", "-NoProfile", "-Command", "(Get-Process dwm | Select-Object -First 1).Id"],
                           capture_output=True, text=True, timeout=20)
        pid = int(r.stdout.strip()) if r.stdout.strip().isdigit() else 0
        try:
            cpu_seconds(pid)
        except OSError:
            return 0
        return pid
    if MACOS:
        got = pids("WindowServer", mine=False)
        return got[0] if got else 0
    for n in COMPOSITORS:
        got = pids(n)
        if got:
            return got[0]
    return 0


def cpu_share(pid, seconds):
    """The share of one core pid uses over the next `seconds` (0 when it's gone)."""
    try:
        c0, t0 = cpu_seconds(pid), time.monotonic()
        time.sleep(seconds)
        return (cpu_seconds(pid) - c0) / (time.monotonic() - t0)
    except OSError:
        return 0.0


# ---- sockets ------------------------------------------------------------------------------

def _hex_addr(text):
    """/proc/net/{tcp,udp}[6]'s address: (ip, port)."""
    host, port = text.split(":")
    raw = bytes.fromhex(host)
    if len(raw) == 4:
        ip = ipaddress.IPv4Address(raw[::-1])
    else:  # four 32-bit words, each little-endian
        ip = ipaddress.IPv6Address(b"".join(raw[i:i + 4][::-1] for i in range(0, 16, 4)))
        if ip.ipv4_mapped:
            ip = ip.ipv4_mapped
    return str(ip), int(port, 16)


def _socket_inodes(pid):
    out = set()
    try:
        fds = os.listdir(f"/proc/{pid}/fd")
    except OSError:
        return out                                  # gone, or not ours
    for fd in fds:
        try:
            link = os.readlink(f"/proc/{pid}/fd/{fd}")
        except OSError:
            continue                                # closed meanwhile
        if link.startswith("socket:["):
            out.add(link[8:-1])
    return out


def proc_net(pid="self"):
    """Linux: every TCP and UDP socket of the network namespace pid is in: {inode: (proto,
    local, remote, listening)}."""
    out = {}
    for proto in ("tcp", "tcp6", "udp", "udp6"):
        try:
            with open(f"/proc/{pid}/net/{proto}") as f:
                rows = f.read().splitlines()[1:]
        except OSError:
            continue
        for row in rows:
            c = row.split()
            if len(c) > 9:
                out[c[9]] = (proto.rstrip("6"), _hex_addr(c[1]), _hex_addr(c[2]), proto.startswith("tcp") and c[3] == "0A")
    return out


def sockets(pids_):
    """The pids' TCP and UDP sockets: {(proto, local, remote, listening)}, each end (ip, port)."""
    out = set()
    if WINDOWS:
        want = set(pids_)
        r = subprocess.run(["netstat", "-ano"], capture_output=True, text=True, timeout=20)
        for line in r.stdout.splitlines():
            f = line.split()
            if len(f) < 4 or f[0] not in ("TCP", "UDP") or not f[-1].isdigit() or int(f[-1]) not in want:
                continue

            def ep(t):
                host, _, port = t.rpartition(":")
                return host.strip("[]").split("%")[0], int(port) if port.isdigit() else 0
            remote = ep(f[2]) if f[0] == "TCP" else ("", 0)
            out.add((f[0].lower(), ep(f[1]), remote if remote[0] not in ("*", "") else ("", 0),
                     f[0] == "TCP" and f[3] == "LISTENING"))
        return out
    if MACOS:
        return _lsof_sockets(pids_)
    for pid in pids_:
        inodes = _socket_inodes(pid)
        if inodes:
            out |= {s for i, s in proc_net(pid).items() if i in inodes}
    return out


def _lsof_sockets(pids_):
    """macOS: the pids' TCP and UDP sockets, from lsof's fields (P protocol, n addresses,
    T TCP state)."""
    out = set()
    want = [str(int(p)) for p in pids_ if p]
    if not want:
        return out
    r = subprocess.run(["lsof", "-a", "-p", ",".join(want), "-i", "-n", "-P", "-F", "PnT"],
                       capture_output=True, text=True, timeout=10)

    def ep(t):
        host, _, port = t.rpartition(":")
        host = host.strip("[]").split("%")[0]
        return ("0.0.0.0" if host == "*" else host), int(port) if port.isdigit() else 0
    proto, sock = "", None
    for line in r.stdout.splitlines() + ["f"]:           # f: a new file; the last one ends too
        if line[:1] in ("f", "p") and sock:
            out.add(sock)
            sock = None
        if line.startswith("P"):
            proto = line[1:].lower()
        elif line.startswith("n") and proto in ("tcp", "udp"):
            local, _, remote = line[1:].partition("->")
            sock = (proto, ep(local), ep(remote) if remote else ("", 0), False)
        elif line == "TST=LISTEN" and sock:
            sock = (*sock[:3], True)
    return out


def _off_host(ip):
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return True
    return not (a.is_loopback or a.is_unspecified)


def network_use(sock):
    """Whether a socket is network use: connected off this computer, to a DNS port anywhere, or
    open (listening, or UDP bound) on more than loopback."""
    proto, local, remote, listening = sock
    if remote[1] == 53:
        return True
    if remote[1] and _off_host(remote[0]):
        return True
    if listening or (proto.startswith("udp") and not remote[1]):
        return local[0] not in ("127.0.0.1", "::1") and not local[0].startswith("127.")
    return False


def describe(sock):
    """A socket in a few words: "tcp 10.0.0.5:41000 → 1.2.3.4:443"."""
    proto, local, remote, listening = sock
    ep = lambda a: f"[{a[0]}]:{a[1]}" if ":" in a[0] else f"{a[0]}:{a[1]}"  # noqa: E731
    return f"{proto} {ep(local)} listening" if listening else \
        f"{proto} {ep(local)} → {ep(remote)}" if remote[1] else f"{proto} {ep(local)} (open)"


class SocketWatch(threading.Thread):
    """Samples the sockets of every process running one of `programs` until stop() (every 0.25 s
    on Linux, where /proc is cheap; every second on Windows and macOS, where netstat and lsof
    aren't), keeping each
    that's network use: `seen` {socket: "HH:MM:SS" first seen}. A socket open for less than a
    sample's interval can slip through."""

    def __init__(self, programs, interval=None):
        super().__init__(daemon=True)
        self.programs = [programs] if isinstance(programs, str) else list(programs)
        self.interval = interval or (1.0 if WINDOWS or MACOS else 0.25)
        self.seen = {}
        self.samples = 0
        self.processes = set()
        self.error = ""
        self.started_at = time.monotonic()
        self._halt = threading.Event()

    def run(self):
        found, refreshed = set(), 0.0
        try:
            while not self._halt.is_set():
                if time.monotonic() - refreshed > (1 if WINDOWS or MACOS else 2):
                    found = {p for n in self.programs for p in pids(n)}
                    refreshed = time.monotonic()
                    self.processes |= found
                for s in sockets(found):
                    if network_use(s) and s not in self.seen:
                        self.seen[s] = time.strftime("%H:%M:%S")
                self.samples += 1
                self._halt.wait(self.interval)
        except Exception as e:  # noqa: BLE001 - said by whoever reads it
            self.error = f"{type(e).__name__}: {e}"

    def stop(self):
        """Stops sampling; how long it sampled, in seconds."""
        self._halt.set()
        self.join(5)
        return time.monotonic() - self.started_at
