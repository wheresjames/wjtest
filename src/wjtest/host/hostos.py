"""What differs between the host systems wjtest runs on: Linux and macOS.

Each function has a Linux and a macOS branch. The parsers take command output as text, so
both are tested on any system with recorded output (tests/data/hostos/). Standard library
only, like the rest of wjtest.
"""

from __future__ import annotations

import contextlib
import ctypes
import ctypes.util
import os
import re
import shutil
import struct
import subprocess
import sys
from pathlib import Path

MACOS = sys.platform == "darwin"
LINUX = sys.platform.startswith("linux")
WINDOWS = sys.platform == "win32"


def my_uid() -> int:
    """This user's uid (-1 on Windows, which has SIDs instead: callers that compare uids
    check WINDOWS first)."""
    return os.getuid() if hasattr(os, "getuid") else -1


def _run(*args: str, timeout: float = 10) -> str:
    """A command's stdout, or "" when it's missing or fails."""
    with contextlib.suppress(OSError, subprocess.SubprocessError):
        return subprocess.run(args, capture_output=True, text=True, timeout=timeout).stdout
    return ""


# ---- processes -------------------------------------------------------------------------------

def pid_alive(pid: int) -> bool:
    """Whether a process runs. Not os.kill(pid, 0) on Windows: there any signal but the two
    console events terminates the process."""
    if WINDOWS:
        return _win_pid_alive(pid)
    try:
        os.kill(pid, 0)
        return True
    except PermissionError:
        return True                      # someone else's: it runs
    except OSError:
        return False


def detached(*, daemon: bool = False) -> dict:
    """Popen's keywords for a process of its own: a new session on Linux and macOS (signals to
    this terminal don't reach it; signal_group() reaches it and its children); on Windows a new
    process group without a console window, and for a daemon detached from this console and,
    where allowed, from the job it runs in (an SSH session's ends everything in it)."""
    if not WINDOWS:
        return {"start_new_session": True}
    flags = subprocess.CREATE_NEW_PROCESS_GROUP
    flags |= subprocess.DETACHED_PROCESS | subprocess.CREATE_BREAKAWAY_FROM_JOB if daemon else subprocess.CREATE_NO_WINDOW
    return {"creationflags": flags}


def hide_console_windows() -> bool:
    """Windows, in a process with no console (the tray and the widget, a daemon started
    detached, anything under pythonw.exe): each console program it starts (tasklist, taskkill,
    PowerShell, wjtest's own commands) would open a console window of its own on the user's
    desktop. From here on they get none, unless a call says otherwise (DETACHED_PROCESS,
    CREATE_NEW_CONSOLE). True if it applied."""
    if not WINDOWS or getattr(subprocess.Popen, "_wjtest_no_window", False):
        return False
    import ctypes
    if ctypes.windll.kernel32.GetConsoleWindow():
        return False                           # a console, even a hidden one: children share it
    init = subprocess.Popen.__init__
    own = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_CONSOLE | subprocess.CREATE_NO_WINDOW

    def no_window(self, *args, creationflags: int = 0, **kw):
        if not creationflags & own:
            creationflags |= subprocess.CREATE_NO_WINDOW
        init(self, *args, creationflags=creationflags, **kw)
    subprocess.Popen.__init__ = no_window
    subprocess.Popen._wjtest_no_window = True
    return True


def popen_detached(argv, *, daemon: bool = False, **kw) -> subprocess.Popen:
    """subprocess.Popen with detached(): on Windows without leaving the job when its job
    doesn't allow that (CreateProcess refuses breakaway then)."""
    try:
        return subprocess.Popen(argv, **detached(daemon=daemon), **kw)
    except PermissionError:
        if not (WINDOWS and daemon):
            raise
        flags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS
        return subprocess.Popen(argv, creationflags=flags, **kw)


def signal_group(pid: int, how: str) -> None:
    """A process group started with detached() (its leader's pid): how = "int" (Ctrl+C),
    "term" or "kill". Windows: "int" is Ctrl+Break, delivered where a console is shared (best
    effort); "term" and "kill" end the whole process tree (taskkill /T /F). Gone: nothing."""
    import signal as sig
    if WINDOWS:
        if how == "int":
            with contextlib.suppress(OSError, ValueError):
                os.kill(pid, sig.CTRL_BREAK_EVENT)
            return
        _run("taskkill", "/PID", str(pid), "/T", "/F", timeout=30)
        return
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(pid, {"int": sig.SIGINT, "term": sig.SIGTERM, "kill": sig.SIGKILL}[how])


def terminate(pid: int, *, force: bool = False) -> None:
    """One process: SIGTERM (SIGKILL with force); on Windows TerminateProcess either way
    (taskkill /F), as Windows has no polite signal for a process without a window."""
    import signal as sig
    if WINDOWS:
        _run("taskkill", "/PID", str(pid), "/F", timeout=30)
        return
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.kill(pid, sig.SIGKILL if force else sig.SIGTERM)


def proc_cmdline(pid: int) -> list[str] | None:
    """A process's argv, or None when it's gone or not ours to read."""
    if MACOS:
        return _darwin_procargs(pid)
    if WINDOWS:
        return _win_cmdline(pid)
    try:
        raw = Path(f"/proc/{pid}/cmdline").read_bytes()
    except OSError:
        return None
    return [a.decode(errors="replace") for a in raw.split(b"\0")[:-1]] if raw else []


def parse_procargs2(buf: bytes) -> list[str] | None:
    """macOS's KERN_PROCARGS2: argc (int32), the executable's path, NUL padding, then argv."""
    if len(buf) < 4:
        return None
    argc = struct.unpack_from("i", buf)[0]
    rest = buf[4:]
    end = rest.find(b"\0")
    if end < 0:
        return None
    i = end
    while i < len(rest) and rest[i] == 0:      # the padding after the executable's path
        i += 1
    args = rest[i:].split(b"\0")[:argc]
    return [a.decode(errors="replace") for a in args]


def _darwin_procargs(pid: int) -> list[str] | None:
    try:
        libc = ctypes.CDLL(ctypes.util.find_library("c"), use_errno=True)
        CTL_KERN, KERN_ARGMAX, KERN_PROCARGS2 = 1, 8, 49
        argmax = ctypes.c_int(0)
        size = ctypes.c_size_t(ctypes.sizeof(argmax))
        mib = (ctypes.c_int * 2)(CTL_KERN, KERN_ARGMAX)
        if libc.sysctl(mib, 2, ctypes.byref(argmax), ctypes.byref(size), None, 0) != 0:
            return None
        buf = ctypes.create_string_buffer(argmax.value)
        size = ctypes.c_size_t(argmax.value)
        mib3 = (ctypes.c_int * 3)(CTL_KERN, KERN_PROCARGS2, pid)
        if libc.sysctl(mib3, 3, buf, ctypes.byref(size), None, 0) != 0:
            return None
        return parse_procargs2(buf.raw[:size.value])
    except (OSError, AttributeError):
        return None


def user_pids(uid: int | None = None) -> list[int]:
    """The pids of a user's processes (this user by default; on Windows always this user)."""
    if WINDOWS:
        user = os.environ.get("USERNAME", "")
        return parse_tasklist(_run("tasklist", "/fi", f"USERNAME eq {user}", "/fo", "csv", "/nh", timeout=20))
    uid = my_uid() if uid is None else uid
    if MACOS:
        return [int(x) for x in _run("ps", "-U", str(uid), "-o", "pid=").split() if x.isdigit()]
    out = []
    for p in Path("/proc").iterdir():
        if p.name.isdigit():
            with contextlib.suppress(OSError):
                if p.stat().st_uid == uid:
                    out.append(int(p.name))
    return out


# ---- memory, disks ---------------------------------------------------------------------------

def mem_total_mb() -> int:
    """The machine's memory in MiB (8192 when it can't be read)."""
    if WINDOWS:
        return _win_mem_total_mb() or 8192
    if MACOS:
        out = _run("sysctl", "-n", "hw.memsize").strip()
        return int(out) // (1024 * 1024) if out.isdigit() else 8192
    with contextlib.suppress(OSError, ValueError, IndexError):
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemTotal:"):
                return int(line.split()[1]) // 1024
    return 8192


def disk_usage(path: Path, apparent: bool = False) -> int:
    """Bytes taken on disk, or (apparent) the files' sizes added up, as a file manager does:
    more for the sparse VM disks. 0 when it can't be read."""
    if WINDOWS:
        return _win_disk_usage(path, apparent)
    if not MACOS:
        out = _run("du", "-s", "-B1", *(["--apparent-size"] if apparent else []), str(path), timeout=60)
        with contextlib.suppress(ValueError, IndexError):
            return int(out.split()[0])
        return 0
    if not apparent:                            # BSD du: no -B1; 1 KiB blocks
        out = _run("du", "-sk", str(path), timeout=60)
        with contextlib.suppress(ValueError, IndexError):
            return int(out.split()[0]) * 1024
        return 0
    total = 0
    for root, _dirs, files in os.walk(path):
        for f in files:
            with contextlib.suppress(OSError):
                total += os.lstat(os.path.join(root, f)).st_size
    return total


def clone_file(src: Path, dst: Path) -> None:
    """A copy that shares blocks where the file system can (a reflink on Btrfs/XFS, a clone
    on APFS), else a plain copy. Raises CalledProcessError on failure (OSError on Windows,
    where it's a plain copy for now: ReFS's block cloning later)."""
    if WINDOWS:
        shutil.copyfile(src, dst)
        return
    flag = "-c" if MACOS else "--reflink=auto"
    r = subprocess.run(["cp", flag, str(src), str(dst)], capture_output=True, text=True)
    if r.returncode != 0 and MACOS:           # not APFS (an external disk): a plain copy
        r = subprocess.run(["cp", str(src), str(dst)], capture_output=True, text=True)
    if r.returncode != 0:
        raise subprocess.CalledProcessError(r.returncode, r.args, r.stdout, r.stderr)


# ---- network ---------------------------------------------------------------------------------

# Interfaces a phone can't reach (bridges for containers and VMs, tunnels, Apple's peer links):
# their addresses go last.
VIRTUAL = ("docker", "br-", "virbr", "veth", "podman", "cni", "lxc", "tun", "tap", "wg", "vnet",
           "bridge", "utun", "vmenet", "awdl", "llw", "anpi", "ap1", "gif", "stf",
           # Windows: Hyper-V's and WSL's switches, loopback, tunnels
           "vEthernet", "Loopback", "isatap", "Teredo", "Bluetooth")


def interface_addresses() -> list[tuple[str, str]]:
    """[(interface, address)] of every global address on an interface that's up."""
    if MACOS:
        return parse_ifconfig(_run("ifconfig", timeout=5))
    if WINDOWS:
        return parse_netipaddress(_run(windows_powershell(), "-NoProfile", "-NonInteractive", "-Command",
                                       NETIP_PS, timeout=20))
    import json
    found = []
    with contextlib.suppress(ValueError):
        for iface in json.loads(_run("ip", "-j", "addr", "show", "scope", "global", "up", timeout=5) or "[]"):
            for a in iface.get("addr_info") or []:
                if a.get("local"):
                    found.append((iface.get("ifname", ""), a["local"]))
    return found


def parse_ifconfig(text: str) -> list[tuple[str, str]]:
    """macOS's ifconfig: global IPv4 and IPv6 addresses of interfaces that are up (no loopback,
    no link-local)."""
    out, iface, up = [], "", False
    for line in text.splitlines():
        m = re.match(r"^(\S+?):\s+flags=\w+<([^>]*)>", line)
        if m:
            iface, flags = m.group(1), m.group(2).split(",")
            up = "UP" in flags and "LOOPBACK" not in flags
            continue
        if not up:
            continue
        f = line.split()
        if len(f) >= 2 and f[0] == "inet" and not f[1].startswith(("127.", "169.254.")):
            out.append((iface, f[1]))
        elif len(f) >= 2 and f[0] == "inet6":
            addr = f[1].split("%")[0]
            if not addr.lower().startswith("fe80") and addr != "::1":
                out.append((iface, addr))
    return out


def listening() -> list[tuple[str, str, int]] | None:
    """[(tcp|udp, address, port)] of every listening socket; None when it can't be listed."""
    if WINDOWS:
        return [row for proto in ("TCP", "TCPv6", "UDP", "UDPv6")
                for row in parse_netstat_windows(_run("netstat", "-ano", "-p", proto, timeout=20))]
    if MACOS:
        if not shutil.which("netstat"):
            return None
        return (parse_netstat(_run("netstat", "-an", "-p", "tcp"), "tcp")
                + parse_netstat(_run("netstat", "-an", "-p", "udp"), "udp"))
    if not shutil.which("ss"):
        return None
    return parse_ss(_run("ss", "-H", "-l", "-t", "-u", "-n"))


def parse_ss(text: str) -> list[tuple[str, str, int]]:
    rows = []
    for line in text.splitlines():
        f = line.split()
        if len(f) < 5:
            continue
        addr, _, port = f[4].rpartition(":")
        with contextlib.suppress(ValueError):
            rows.append((f[0], addr, int(port)))
    return rows


def parse_netstat(text: str, proto: str) -> list[tuple[str, str, int]]:
    """macOS's `netstat -an -p tcp|udp`: TCP sockets in LISTEN, every bound UDP socket.
    Addresses end in .<port> (`127.0.0.1.7310`, `*.22`, `::1.631`)."""
    rows = []
    for line in text.splitlines():
        f = line.split()
        if len(f) < 4 or not f[0].startswith(proto):
            continue
        if proto == "tcp" and (len(f) < 6 or f[5] != "LISTEN"):
            continue
        addr, _, port = f[3].rpartition(".")
        with contextlib.suppress(ValueError):
            rows.append((proto, addr, int(port)))
    return rows


# ---- tools -----------------------------------------------------------------------------------

# A Homebrew install of wjtest: <prefix>/Cellar/wjtest/<version>/..., which `brew upgrade`
# deletes. <prefix>/opt/wjtest is the link Homebrew keeps pointing at the installed version.
_CELLAR = re.compile(r"^(?P<prefix>/.+?)/Cellar/wjtest/[^/]+(?:/(?P<rest>.*))?$")


def brew_wjtest(path: str | os.PathLike | None = None) -> str | None:
    """The Homebrew prefix when path (default: this wjtest package) is in Homebrew's Cellar,
    i.e. wjtest was installed with `brew install`; None otherwise."""
    if path is None:
        from .. import PACKAGE_DIR
        path = PACKAGE_DIR
    m = _CELLAR.match(os.path.abspath(path))
    return m.group("prefix") if m else None


def stable_python(exe: str | None = None) -> str:
    """The interpreter to write into a launchd agent, a service unit or another command that
    outlives this process: this one (exe), except that in a Homebrew install its path is the
    version's folder, gone after `brew upgrade`; then the same through <prefix>/opt/wjtest."""
    exe = exe or sys.executable
    m = _CELLAR.match(os.path.abspath(exe))
    if not m or not m.group("rest"):
        return exe
    opt = os.path.join(m.group("prefix"), "opt", "wjtest", m.group("rest"))
    return opt if os.path.exists(opt) else exe


def brew_prefix() -> str | None:
    """Homebrew's prefix on macOS (/opt/homebrew, /usr/local), None elsewhere or without it."""
    if not MACOS:
        return None
    for p in (os.environ.get("HOMEBREW_PREFIX", ""), "/opt/homebrew", "/usr/local"):
        if p and os.path.isfile(os.path.join(p, "bin", "brew")):
            return p
    return None


def firmware_dirs() -> list[str]:
    """Where QEMU's UEFI firmware may be, besides the Linux distributions' fixed paths. On
    Windows: QEMU's own share folder, next to its executables."""
    out = []
    if WINDOWS:
        q = shutil.which("qemu-system-x86_64")
        for d in ([os.path.join(os.path.dirname(q), "share")] if q else []) + [r"C:\Program Files\qemu\share"]:
            if os.path.isdir(d) and d not in out:
                out.append(d)
        return out
    bp = brew_prefix()
    if bp:
        out.append(os.path.join(bp, "share", "qemu"))
    return out


MAC_VNC_APPS = ("/Applications/TigerVNC Viewer*.app/Contents/MacOS/TigerVNC Viewer",
                "/Applications/TigerVNC.app/Contents/MacOS/TigerVNC Viewer")


def vnc_viewer_mac() -> str | None:
    """TigerVNC.app's binary when installed; else macOS's own viewer through `open vnc://`."""
    import glob
    for pattern in MAC_VNC_APPS:
        for p in sorted(glob.glob(pattern)):
            if os.access(p, os.X_OK):
                return p
    return "open" if shutil.which("open") else None


WINDOWS_VNC_VIEWERS = (("TigerVNC", "vncviewer.exe"), ("TightVNC", "tvnviewer.exe"),
                       ("RealVNC", "VNC Viewer", "vncviewer.exe"), ("uvnc bvba", "UltraVNC", "vncviewer.exe"))


def vnc_viewer_windows() -> str | None:
    """Windows: an installed VNC viewer (TigerVNC, TightVNC, RealVNC, UltraVNC; none is on PATH
    there). Each takes host::port as its argument."""
    roots = [os.environ.get(k, "") for k in ("ProgramFiles", "ProgramFiles(x86)")]
    return next((p for rel in WINDOWS_VNC_VIEWERS for r in roots if r
                 for p in [os.path.join(r, *rel)] if os.path.isfile(p)), None)


def audio_backends() -> tuple[str, ...]:
    """QEMU audio backends worth using on this system, best first."""
    return ("coreaudio",) if MACOS else ("dsound",) if WINDOWS else ("pipewire", "pa")


def hide_from_dock() -> bool:
    """macOS: makes this process a menu-bar-only app (no Dock icon, no app menu), as the tray
    should be. Call it after the GUI toolkit has made the application object (Qt sets
    "regular" when it starts). False when not on macOS or it couldn't be done."""
    if not MACOS:
        return False
    try:
        objc = ctypes.cdll.LoadLibrary(ctypes.util.find_library("objc"))
        ctypes.cdll.LoadLibrary("/System/Library/Frameworks/AppKit.framework/AppKit")
        objc.objc_getClass.restype = ctypes.c_void_p
        objc.objc_getClass.argtypes = [ctypes.c_char_p]
        objc.sel_registerName.restype = ctypes.c_void_p
        objc.sel_registerName.argtypes = [ctypes.c_char_p]
        get = ctypes.CFUNCTYPE(ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)(("objc_msgSend", objc))
        set_policy = ctypes.CFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_long)(
            ("objc_msgSend", objc))
        app = get(objc.objc_getClass(b"NSApplication"), objc.sel_registerName(b"sharedApplication"))
        ACCESSORY = 1                       # NSApplicationActivationPolicyAccessory
        return bool(app) and bool(set_policy(app, objc.sel_registerName(b"setActivationPolicy:"), ACCESSORY))
    except (OSError, AttributeError, TypeError):
        return False


def parse_console_users(data: bytes) -> list[dict]:
    """The desktop sessions in `ioreg -n Root -d1 -a`'s plist (its IOConsoleUsers)."""
    import plistlib
    try:
        root = plistlib.loads(data)
    except (plistlib.InvalidFileException, ValueError, TypeError):
        return []
    if isinstance(root, list):
        root = root[0] if root else {}
    users = root.get("IOConsoleUsers") if isinstance(root, dict) else None
    return [u for u in users or [] if isinstance(u, dict)]


def session_locked(uid: int | None = None) -> bool | None:
    """Whether the desktop session of `uid` (this process's user by default) has its screen
    locked (macOS): True, False, or None when there's no such session or it can't be told.
    While it's locked, that user's keybag is too (with no grace period), and what needs a key
    from it fails: saving a VM's state (Virtualization makes a Secure Enclave key) is one."""
    if WINDOWS:
        return _win_session_locked()
    if not MACOS:
        return None
    uid = my_uid() if uid is None else uid
    with contextlib.suppress(OSError, subprocess.SubprocessError):
        out = subprocess.run(["ioreg", "-n", "Root", "-d1", "-a"], capture_output=True, timeout=10).stdout
        for u in parse_console_users(out):
            if u.get("kCGSSessionUserIDKey") == uid:
                return bool(u.get("CGSSessionScreenIsLocked", False))
    return None


def hvf_available() -> bool:
    """macOS: Apple's Hypervisor framework can be used (what QEMU's -accel hvf needs)."""
    return MACOS and _run("sysctl", "-n", "kern.hv_support").strip() == "1"


def mac_is_vm() -> bool:
    """macOS running in a virtual machine itself (kern.hv_vmm_present): no Hypervisor framework
    there on Apple silicon before M3, so no VMs and no Colima."""
    return MACOS and _run("sysctl", "-n", "kern.hv_vmm_present").strip() == "1"


def real_rsync() -> bool:
    """The rsync on the PATH is rsync itself (3.x), not macOS's openrsync."""
    out = _run("rsync", "--version")
    return "openrsync" not in out and bool(re.search(r"rsync\s+version\s+3", out))


def colima_mounts(profile: str = "default") -> list[str] | None:
    """The host directories Colima shares into its VM (its home directory unless told
    otherwise); None when Colima isn't what runs the containers."""
    cfg = Path.home() / ".colima" / profile / "colima.yaml"
    if not MACOS or not cfg.exists() or "colima" not in _run("docker", "context", "show"):
        return None
    mounts, inside = [], False
    for line in cfg.read_text().splitlines():
        if re.match(r"^mounts:\s*\[\]\s*$", line):
            return [str(Path.home())]
        if re.match(r"^mounts:\s*$", line):
            inside = True
            continue
        if inside:
            m = re.match(r"^\s*-\s*location:\s*(.+?)\s*$", line)
            if m:
                mounts.append(os.path.realpath(os.path.expanduser(m.group(1).strip("'\""))))
            elif re.match(r"^\S", line):
                break
    return mounts or [str(Path.home())]


KCPASSWORD_KEY = bytes.fromhex("7d895223d2bcddeaa3b91f")


def kcpassword(password: str) -> bytes:
    """macOS's /etc/kcpassword, which automatic login reads: the password XORed with a fixed
    key, NUL-padded to a multiple of 12 bytes. (An obfuscation, not encryption: the file is
    root-only, and automatic login means anyone at the machine is logged in anyway.)"""
    p = password.encode()
    n = len(p) + (12 - len(p) % 12 if len(p) % 12 else 12)
    b = p + bytes(n - len(p))
    return bytes(c ^ KCPASSWORD_KEY[i % len(KCPASSWORD_KEY)] for i, c in enumerate(b))


def kcpassword_decode(data: bytes) -> str:
    """The password in a /etc/kcpassword (the inverse of kcpassword())."""
    b = bytes(c ^ KCPASSWORD_KEY[i % len(KCPASSWORD_KEY)] for i, c in enumerate(data))
    return b.split(b"\0", 1)[0].decode(errors="replace")


def host_name() -> str:
    """This machine's name for others to reach it by (invites, a node's advertised address).
    macOS: its Bonjour name (gethostname() is already Name.local); getfqdn() there does a
    reverse lookup through mDNS that can block for seconds and may come back as an .arpa name.
    Elsewhere: getfqdn(), unless it gives nothing useful."""
    import socket
    name = socket.gethostname()
    if MACOS:
        return name if "." in name else f"{name}.local"
    if WINDOWS:
        return os.environ.get("COMPUTERNAME") or name
    fqdn = socket.getfqdn()
    if not fqdn or fqdn.endswith(".arpa") or fqdn.startswith("localhost"):
        return name
    return fqdn


def parse_os_release(text: str) -> dict:
    """/etc/os-release's KEY=value lines (quotes taken off)."""
    out = {}
    for line in text.splitlines():
        k, sep, v = line.strip().partition("=")
        if sep and k and not k.startswith("#"):
            out[k] = v.strip().strip('"').strip("'")
    return out


def system() -> dict:
    """This computer's system, for the UI's icon beside its name: {"os": linux | macos |
    windows, "id": the distro (os-release's ID, e.g. debian; "" elsewhere), "like": its ID_LIKE
    (debian for raspbian), "name": how it calls itself}. Inside WSL: windows, the distro its Linux."""
    if MACOS:
        import platform
        v = platform.mac_ver()[0]
        return {"os": "macos", "id": "", "like": "", "name": f"macOS {v}".strip()}
    if WINDOWS:
        return {"os": "windows", "id": "", "like": "", "name": "Windows"}
    rel = {}
    for p in ("/etc/os-release", "/usr/lib/os-release"):
        with contextlib.suppress(OSError):
            rel = parse_os_release(Path(p).read_text())
            break
    name = rel.get("PRETTY_NAME") or rel.get("NAME") or "Linux"
    w = wsl()
    return {"os": "windows" if w else "linux", "id": rel.get("ID", "").lower(), "like": rel.get("ID_LIKE", "").lower(),
            "name": f"Windows (WSL{w}: {name})" if w else name}


# ---- WSL: Linux under Windows -----------------------------------------

WSL_INTEROP = ("/proc/sys/fs/binfmt_misc/WSLInterop", "/proc/sys/fs/binfmt_misc/WSLInterop-late")


def wsl_kind(osrelease: str, interop: bool = False) -> int:
    """Which WSL a kernel release names: 2 (…-microsoft-standard-WSL2), 1 (WSL 1's
    …-Microsoft), 0 for none. Interop's binfmt entry (WSL either way) counts as 2 unless the
    release says 1, for a custom WSL2 kernel without "microsoft" in its name."""
    r = osrelease.strip().lower()
    if "wsl2" in r:
        return 2
    if "microsoft" in r:
        return 1 if osrelease.strip().endswith("Microsoft") else 2
    return 2 if interop else 0


def wsl() -> int:
    """2 inside WSL2, 1 inside WSL 1, 0 elsewhere. Read from /proc, not WSL_DISTRO_NAME, which a
    systemd service (wjtestd as a node) doesn't have."""
    if not LINUX:
        return 0
    try:
        osr = Path("/proc/sys/kernel/osrelease").read_text()
    except OSError:
        osr = ""
    return wsl_kind(osr, any(Path(p).exists() for p in WSL_INTEROP))


def wsl_networking() -> str | None:
    """WSL's networking mode (nat, mirrored, virtioproxy, none) from wslinfo (WSL 2.0 and
    later); None when it can't tell."""
    if not util_have("wslinfo"):
        return None
    out = _run("wslinfo", "--networking-mode").strip().lower()
    return out or None


def parse_windows_mounts(mounts: str) -> list[str]:
    """The mount points of Windows drives in /proc/mounts: WSL2's drvfs over 9P (aname=drvfs),
    or WSL 1's drvfs. Octal escapes (\\040 for a space) decoded."""
    points = []
    for line in mounts.splitlines():
        f = line.split()
        if len(f) >= 4 and (f[2] == "drvfs" or (f[2] == "9p" and "aname=drvfs" in f[3])):
            points.append(re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), f[1]))
    return points


def on_windows_drive(path: Path) -> bool:
    """Whether a path is on a Windows drive seen from WSL (/mnt/c…): slow for VM disks."""
    try:
        points = parse_windows_mounts(Path("/proc/mounts").read_text())
    except OSError:
        return False
    p = str(Path(path).resolve())
    return any(p == m or p.startswith(m.rstrip("/") + "/") for m in points)


def wsl_windows_free_gb() -> tuple[str, int] | None:
    """Inside WSL: the Windows drive WSL's virtual disk normally lives on (C:, /mnt/c) and its
    free GiB. WSL's own / reports the virtual disk's size (1 TB), not what's left under it."""
    try:
        points = parse_windows_mounts(Path("/proc/mounts").read_text())
    except OSError:
        return None
    for m in sorted(points, key=lambda m: m != "/mnt/c"):
        with contextlib.suppress(OSError):
            st = os.statvfs(m)
            return m, int(st.f_bavail * st.f_frsize / (1024 ** 3))
    return None


WSL_VM_CREATOR = "{40E0AC32-46A5-438A-A0B2-2B479E8F2E90}"     # WSL's VMs, for Hyper-V's firewall
WINDOWS_POWERSHELL = "/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe"
HYPERV_RULES_PS = ("@(Get-NetFirewallHyperVRule -Direction Inbound -Action Allow -ErrorAction SilentlyContinue | "
                   "Where-Object Enabled -eq True | Select-Object Name,VMCreatorId,Protocol,"
                   "@{n='LocalPorts';e={@($_.LocalPorts)}}) | ConvertTo-Json -Compress")


def hyperv_rules() -> list[dict] | None:
    """Inside WSL: Windows' enabled inbound Hyper-V firewall rules, asked through interop
    (no admin needed); None when Windows can't be asked."""
    if not Path(WINDOWS_POWERSHELL).exists():
        return None
    return parse_hyperv_rules(_run(WINDOWS_POWERSHELL, "-NoProfile", "-NonInteractive", "-Command",
                                   HYPERV_RULES_PS, timeout=30))


def parse_hyperv_rules(text: str) -> list[dict] | None:
    """[{name, vm, protocol, ports}] from HYPERV_RULES_PS's JSON (Windows PowerShell 5 writes
    an array as {"value": [...]}, one port as a bare string)."""
    import json
    try:
        data = json.loads(text.strip() or "null")
    except ValueError:
        return None
    if data is None:
        return None
    out = []
    for r in data if isinstance(data, list) else [data]:
        ports = r.get("LocalPorts")
        if isinstance(ports, dict):
            ports = ports.get("value") or []
        ports = [str(p) for p in (ports if isinstance(ports, list) else [ports]) if p is not None]
        out.append({"name": str(r.get("Name", "")), "vm": str(r.get("VMCreatorId", "")),
                    "protocol": str(r.get("Protocol", "")), "ports": ports})
    return out


def hyperv_allows(rules: list[dict], port: int) -> str | None:
    """The first rule that lets TCP `port` into WSL's VMs (its name), else None."""
    for r in rules:
        if r["vm"].upper() not in ("ANY", WSL_VM_CREATOR) or r["protocol"].upper() not in ("TCP", "6", "ANY"):
            continue
        for p in r["ports"]:
            lo, _, hi = p.partition("-")
            if p.upper() == "ANY" or (lo.isdigit() and int(lo) <= port <= int(hi if hi.isdigit() else lo)):
                return r["name"]
    return None


def init_name() -> str:
    """The name of process 1 (systemd, init, launchd); '' when unknown."""
    if MACOS:
        return "launchd"
    if WINDOWS:
        return ""
    try:
        return Path("/proc/1/comm").read_text().strip()
    except OSError:
        return ""


def util_have(cmd: str) -> bool:
    return shutil.which(cmd) is not None


# ---- architectures and accelerators ---------------------------------

ARCHES = ("x86_64", "aarch64")


def macos_major() -> int:
    """This Mac's macOS major version (27 for 27.2.1); 0 off a Mac."""
    if not MACOS:
        return 0
    import platform
    try:
        return int((platform.mac_ver()[0] or "0").split(".")[0])
    except ValueError:
        return 0


def host_arch() -> str:
    """This machine's CPU as QEMU names it: x86_64 or aarch64 (macOS says arm64, Windows
    AMD64 or ARM64)."""
    import platform
    m = platform.machine()
    return {"arm64": "aarch64", "amd64": "x86_64"}.get(m.lower(), m)


def accel(arch: str) -> str:
    """How QEMU runs a guest of this arch here: kvm (Linux, same arch, /dev/kvm usable), hvf
    (macOS, same arch), whpx (Windows, the Windows Hypervisor Platform on), else tcg
    (emulation: correct but many times slower)."""
    forced = os.environ.get("WJTEST_ACCEL", "")     # kvm | hvf | whpx | tcg: what QEMU is told, as it is
    if forced:
        return forced
    if arch != host_arch():
        return "tcg"
    if MACOS:
        return "hvf" if hvf_available() else "tcg"
    if WINDOWS:
        return "whpx" if whpx_available() else "tcg"
    kvm = Path("/dev/kvm")
    return "kvm" if kvm.exists() and os.access(kvm, os.R_OK | os.W_OK) else "tcg"


def native_arches() -> list[str]:
    """The guest arches this machine runs at native speed (a node offers these)."""
    return [a for a in ARCHES if accel(a) != "tcg"]


# ---- Windows: Win32 through ctypes, Windows' tools through parsers ---

def windows_powershell() -> str:
    root = os.environ.get("SystemRoot", r"C:\Windows")
    return os.path.join(root, "System32", "WindowsPowerShell", "v1.0", "powershell.exe")


QEMU_WINDOWS_DIRS = (r"C:\Program Files\qemu", r"C:\Program Files (x86)\qemu")


def setup_path() -> None:
    """Windows: QEMU's folder on PATH when it isn't (its installer doesn't add it), so
    qemu-system-*, qemu-img and the rest are found as on Linux. Elsewhere nothing."""
    if not WINDOWS or shutil.which("qemu-system-x86_64"):
        return
    for d in QEMU_WINDOWS_DIRS:
        if os.path.isfile(os.path.join(d, "qemu-system-x86_64.exe")):
            os.environ["PATH"] = d + os.pathsep + os.environ.get("PATH", "")
            return


def long_paths_enabled() -> bool | None:
    """Windows: paths past MAX_PATH (260) allowed (LongPathsEnabled); None elsewhere or unknown."""
    if not WINDOWS:
        return None
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\FileSystem") as k:
            return bool(winreg.QueryValueEx(k, "LongPathsEnabled")[0])
    except OSError:
        return None


def probe_accel(accel: str, timeout: float = 4) -> str:
    """Whether QEMU starts with this accelerator: "" when it runs, else its complaint (the
    Windows Hypervisor Platform off, WHPX refusing...). A paused machine, killed again."""
    try:
        p = subprocess.Popen(["qemu-system-x86_64", "-accel", accel, "-machine", "q35", "-nodefaults",
                              "-display", "none", "-S"], stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                             stdin=subprocess.DEVNULL)
    except OSError as e:
        return str(e)
    try:
        p.wait(timeout)
        return (p.stderr.read().decode(errors="replace").strip() or f"exit {p.returncode}")[-300:]
    except subprocess.TimeoutExpired:
        p.kill()
        p.wait()
        return ""


def parse_tasklist(text: str) -> list[int]:
    """The pids in `tasklist /fo csv /nh` ("Image","PID","Session Name","Session#","Mem Usage");
    "INFO: No tasks ..." when the filter matches nothing."""
    import csv
    out = []
    for row in csv.reader(text.splitlines()):
        if len(row) >= 2 and row[1].strip().isdigit():
            out.append(int(row[1]))
    return out


# Get-NetIPAddress as JSON: each address with its interface and its state as a word (enums are
# numbers in ConvertTo-Json otherwise).
NETIP_PS = ("@(Get-NetIPAddress -ErrorAction SilentlyContinue | Select-Object InterfaceAlias,IPAddress,"
            "@{n='State';e={\"$($_.AddressState)\"}}) | ConvertTo-Json -Compress")


def parse_netipaddress(text: str) -> list[tuple[str, str]]:
    """[(interface, address)] from NETIP_PS: preferred addresses, no loopback or link-local."""
    import json
    try:
        data = json.loads(text.strip() or "[]")
    except ValueError:
        return []
    out = []
    for a in data if isinstance(data, list) else [data]:
        addr = str(a.get("IPAddress") or "").split("%")[0]
        if a.get("State") != "Preferred" or not addr:
            continue
        if addr.startswith(("127.", "169.254.")) or addr == "::1" or addr.lower().startswith("fe80"):
            continue
        out.append((str(a.get("InterfaceAlias") or ""), addr))
    return out


def parse_netstat_windows(text: str) -> list[tuple[str, str, int]]:
    """`netstat -ano -p TCP|TCPv6|UDP|UDPv6`: TCP sockets LISTENING, every bound UDP socket.
    Addresses are host:port, IPv6 in brackets ([::]:135)."""
    rows = []
    for line in text.splitlines():
        f = line.split()
        if len(f) < 4 or f[0].upper() not in ("TCP", "UDP"):
            continue
        proto = f[0].lower()
        if proto == "tcp" and (len(f) < 5 or f[3] != "LISTENING"):
            continue
        addr, _, port = f[1].rpartition(":")
        with contextlib.suppress(ValueError):
            rows.append((proto, addr[1:-1] if addr.startswith("[") else addr, int(port)))
    return rows


PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
STILL_ACTIVE = 259


def _win_kernel32():
    from ctypes import wintypes
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.OpenProcess.restype = wintypes.HANDLE
    k.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k.CloseHandle.argtypes = [wintypes.HANDLE]
    k.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    return k


def _win_pid_alive(pid: int) -> bool:
    from ctypes import wintypes
    k = _win_kernel32()
    h = k.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not h:
        return ctypes.get_last_error() == 5          # access denied: it runs, as someone else
    try:
        code = wintypes.DWORD()
        return bool(k.GetExitCodeProcess(h, ctypes.byref(code))) and code.value == STILL_ACTIVE
    finally:
        k.CloseHandle(h)


def _win_cmdline(pid: int) -> list[str] | None:
    """NtQueryInformationProcess(ProcessCommandLineInformation), split as Windows does
    (CommandLineToArgvW)."""
    from ctypes import wintypes
    try:
        k = _win_kernel32()
        ntdll = ctypes.WinDLL("ntdll")
        ntdll.NtQueryInformationProcess.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p,
                                                    wintypes.ULONG, ctypes.POINTER(wintypes.ULONG)]
        h = k.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not h:
            return None
        try:
            size = wintypes.ULONG(0)
            ntdll.NtQueryInformationProcess(h, 60, None, 0, ctypes.byref(size))
            if not size.value:
                return None
            buf = ctypes.create_string_buffer(size.value)
            if ntdll.NtQueryInformationProcess(h, 60, buf, size, ctypes.byref(size)) != 0:
                return None
        finally:
            k.CloseHandle(h)

        class UNICODE_STRING(ctypes.Structure):
            _fields_ = [("Length", wintypes.USHORT), ("MaximumLength", wintypes.USHORT),
                        ("Buffer", ctypes.c_void_p)]
        us = UNICODE_STRING.from_buffer(buf)
        line = ctypes.wstring_at(us.Buffer, us.Length // 2) if us.Buffer else ""
        return split_windows_cmdline(line)
    except (OSError, AttributeError, ValueError):
        return None


def split_windows_cmdline(line: str) -> list[str]:
    """A command line split as Windows splits it: CommandLineToArgvW on Windows; elsewhere
    (tests) the same rules: whitespace separates, quotes group, 2n backslashes before a quote
    are n and the quote groups, 2n+1 are n and a literal quote."""
    if not line:
        return []
    if WINDOWS:
        from ctypes import wintypes
        shell32 = ctypes.WinDLL("shell32")
        shell32.CommandLineToArgvW.restype = ctypes.POINTER(wintypes.LPWSTR)
        shell32.CommandLineToArgvW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_int)]
        n = ctypes.c_int(0)
        argv = shell32.CommandLineToArgvW(line, ctypes.byref(n))
        if argv:
            try:
                return [argv[i] for i in range(n.value)]
            finally:
                ctypes.WinDLL("kernel32").LocalFree(ctypes.cast(argv, ctypes.c_void_p))
    out: list[str] = []
    cur: list[str] = []
    quoted = have = False
    i = 0
    while i < len(line):
        c = line[i]
        if c == "\\":
            j = i
            while j < len(line) and line[j] == "\\":
                j += 1
            n = j - i
            if j < len(line) and line[j] == '"':
                cur.append("\\" * (n // 2))
                if n % 2:
                    cur.append('"')
                    j += 1
                i, have = j, True
                continue
            cur.append("\\" * n)
            i, have = j, True
            continue
        if c == '"':
            quoted, have = not quoted, True
        elif c in " \t" and not quoted:
            if have:
                out.append("".join(cur))
                cur, have = [], False
        else:
            cur.append(c)
            have = True
        i += 1
    if have:
        out.append("".join(cur))
    return out


def _win_mem_total_mb() -> int:
    from ctypes import wintypes

    class MEMORYSTATUSEX(ctypes.Structure):
        _fields_ = [("dwLength", wintypes.DWORD), ("dwMemoryLoad", wintypes.DWORD),
                    ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]
    m = MEMORYSTATUSEX()
    m.dwLength = ctypes.sizeof(m)
    with contextlib.suppress(OSError, AttributeError):
        if ctypes.WinDLL("kernel32").GlobalMemoryStatusEx(ctypes.byref(m)):
            return int(m.ullTotalPhys // (1024 * 1024))
    return 0


def _win_disk_usage(path: Path, apparent: bool) -> int:
    """The files' sizes, or what they take (GetCompressedFileSizeW: less for sparse VM disks)."""
    on_disk = None
    if not apparent:
        from ctypes import wintypes
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.GetCompressedFileSizeW.restype = wintypes.DWORD
        k.GetCompressedFileSizeW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(wintypes.DWORD)]

        def on_disk(p: str) -> int | None:
            high = wintypes.DWORD(0)
            ctypes.set_last_error(0)
            low = k.GetCompressedFileSizeW(p, ctypes.byref(high))
            if low == 0xFFFFFFFF and ctypes.get_last_error():
                return None
            return (high.value << 32) + low
    total = 0
    for root, _dirs, files in os.walk(path):
        for f in files:
            p = os.path.join(root, f)
            with contextlib.suppress(OSError):
                n = on_disk(p) if on_disk else None
                total += n if n is not None else os.lstat(p).st_size
    return total


def _win_session_locked() -> bool | None:
    """The input desktop can't be opened while the workstation is locked (or the secure
    desktop shows); None in session 0 (a service), which has no desktop of its own."""
    from ctypes import wintypes
    try:
        k = ctypes.WinDLL("kernel32")
        session = wintypes.DWORD(0)
        if k.ProcessIdToSessionId(os.getpid(), ctypes.byref(session)) and session.value == 0:
            return None
        u = ctypes.WinDLL("user32")
        u.OpenInputDesktop.restype = wintypes.HANDLE
        DESKTOP_SWITCHDESKTOP = 0x0100
        h = u.OpenInputDesktop(0, False, DESKTOP_SWITCHDESKTOP)
        if not h:
            return True
        u.CloseDesktop(wintypes.HANDLE(h))
        return False
    except (OSError, AttributeError):
        return None


ADMINISTRATORS_SID = "S-1-5-32-544"


def parse_whoami_groups(text: str) -> tuple[bool, bool]:
    """(an administrator, elevated now) from `whoami /groups /fo csv /nh`: Administrators in
    the token at all means the user can elevate (UAC); "Group used for deny only" there means
    this process isn't elevated."""
    import csv
    for row in csv.reader(text.splitlines()):
        if len(row) >= 4 and row[2] == ADMINISTRATORS_SID:
            return True, "deny only" not in row[3].lower()
    return False, False


def windows_admin() -> tuple[bool, bool]:
    """Windows: (this user is an administrator, this process is elevated); (False, False)
    elsewhere."""
    if not WINDOWS:
        return False, False
    return parse_whoami_groups(_run("whoami", "/groups", "/fo", "csv", "/nh", timeout=20))


def in_console_session() -> bool:
    """Windows: this process runs in the session of the desktop at the screen (the console's),
    where a window or tray icon shows; not over SSH or as a service (their own sessions)."""
    if not WINDOWS:
        return False
    from ctypes import wintypes
    try:
        k = ctypes.WinDLL("kernel32")
        mine = wintypes.DWORD(0)
        if not k.ProcessIdToSessionId(os.getpid(), ctypes.byref(mine)):
            return False
        k.WTSGetActiveConsoleSessionId.restype = wintypes.DWORD
        return mine.value != 0 and mine.value == k.WTSGetActiveConsoleSessionId()
    except (OSError, AttributeError):
        return False


def whpx_available() -> bool:
    """Windows: the Windows Hypervisor Platform is on (WHvGetCapability says a hypervisor is
    present): QEMU's -accel whpx can be used."""
    if not WINDOWS:
        return False
    try:
        whv = ctypes.WinDLL("WinHvPlatform")
    except OSError:
        return False                      # the feature is off: no WinHvPlatform.dll
    present = ctypes.c_int(0)
    written = ctypes.c_uint32(0)
    WHvCapabilityCodeHypervisorPresent = 0
    try:
        hr = whv.WHvGetCapability(WHvCapabilityCodeHypervisorPresent, ctypes.byref(present),
                                  ctypes.sizeof(present), ctypes.byref(written))
    except (OSError, AttributeError):
        return False
    return hr == 0 and bool(present.value)
