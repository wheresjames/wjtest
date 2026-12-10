"""Whose program a connection to the UI port (on 127.0.0.1) comes from.

The browser on this computer, run by the user wjtestd runs as, gets the UI without signing in:
the same trust as wjtestd's Unix socket, which any program of that user can open too. Another
user's program on this computer, which can reach 127.0.0.1 just as well, doesn't.

same_user(peer_port, our_port): True (one of this user's programs), False (another user's), or
None (can't tell here: the caller falls back to `wjtest ui`'s one-time code). Linux reads
/proc/net/tcp; macOS asks lsof, which shows only this user's own processes; Windows asks for
the TCP table's owning process and compares its user with ours.
"""

from __future__ import annotations

import os
import subprocess
import sys

ESTABLISHED = "01"


def same_user(peer_port: int, our_port: int) -> bool | None:
    try:
        if sys.platform.startswith("linux"):
            return _linux(peer_port, our_port)
        if sys.platform == "darwin":
            return _macos(peer_port, our_port)
        if sys.platform == "win32":
            return _windows(peer_port, our_port)
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    return None


def _linux(peer_port: int, our_port: int) -> bool | None:
    """The client's end of the connection: its local port is peer_port, its remote our_port."""
    found = False
    for table in ("/proc/net/tcp", "/proc/net/tcp6"):
        try:
            with open(table) as f:
                next(f)
                for ln in f:
                    p = ln.split()
                    if len(p) < 8 or p[3] != ESTABLISHED:
                        continue
                    if int(p[1].rsplit(":", 1)[1], 16) == peer_port and int(p[2].rsplit(":", 1)[1], 16) == our_port:
                        if int(p[7]) != os.getuid():
                            return False
                        found = True
        except FileNotFoundError:
            continue
    return True if found else None


def _macos(peer_port: int, our_port: int) -> bool | None:
    """lsof lists only this user's processes' sockets (unless run as root): the client's end
    there ("127.0.0.1:<peer>->127.0.0.1:<ours>") is one of ours. wjtestd's own end of the same
    connection is the other way round, and doesn't count."""
    if os.geteuid() == 0:
        return None
    r = subprocess.run(["lsof", "-nP", "-a", f"-iTCP:{peer_port}", "-sTCP:ESTABLISHED", "-Fn"],
                       capture_output=True, text=True, timeout=5)
    for ln in r.stdout.splitlines():
        if ln.startswith("n") and ln[1:].endswith(f":{our_port}") and f":{peer_port}->" in ln:
            return True
    return False


def _windows(peer_port: int, our_port: int) -> bool | None:  # pragma: no cover - Windows only
    import ctypes
    from ctypes import wintypes
    iphlp, k32, adv = ctypes.windll.iphlpapi, ctypes.windll.kernel32, ctypes.windll.advapi32

    class ROW(ctypes.Structure):
        _fields_ = [("state", wintypes.DWORD), ("laddr", wintypes.DWORD), ("lport", wintypes.DWORD),
                    ("raddr", wintypes.DWORD), ("rport", wintypes.DWORD), ("pid", wintypes.DWORD)]

    size = wintypes.DWORD(0)
    AF_INET, TCP_TABLE_OWNER_PID_ALL = 2, 5
    iphlp.GetExtendedTcpTable(None, ctypes.byref(size), False, AF_INET, TCP_TABLE_OWNER_PID_ALL, 0)
    buf = ctypes.create_string_buffer(size.value)
    if iphlp.GetExtendedTcpTable(buf, ctypes.byref(size), False, AF_INET, TCP_TABLE_OWNER_PID_ALL, 0):
        return None
    n = wintypes.DWORD.from_buffer(buf).value
    rows = (ROW * n).from_buffer(buf, ctypes.sizeof(wintypes.DWORD))
    port = lambda v: ((v & 0xFF) << 8) | ((v >> 8) & 0xFF)  # noqa: E731 - network byte order
    pid = next((r.pid for r in rows if port(r.lport) == peer_port and port(r.rport) == our_port), None)
    if pid is None:
        return None

    def user_sid(process) -> bytes | None:
        token = wintypes.HANDLE()
        if not adv.OpenProcessToken(process, 0x0008, ctypes.byref(token)):       # TOKEN_QUERY
            return None
        try:
            need = wintypes.DWORD(0)
            adv.GetTokenInformation(token, 1, None, 0, ctypes.byref(need))       # TokenUser
            info = ctypes.create_string_buffer(need.value)
            if not adv.GetTokenInformation(token, 1, info, need, ctypes.byref(need)):
                return None
            sid = ctypes.c_void_p.from_buffer(info).value
            return ctypes.string_at(sid, adv.GetLengthSid(ctypes.c_void_p(sid)))
        finally:
            k32.CloseHandle(token)

    ours = user_sid(k32.GetCurrentProcess())
    h = k32.OpenProcess(0x1000, False, pid)                                      # QUERY_LIMITED_INFORMATION
    if not h:
        return False                                  # not ours to look at: another user's
    try:
        theirs = user_sid(h)
    finally:
        k32.CloseHandle(h)
    if ours is None or theirs is None:
        return None
    return ours == theirs
