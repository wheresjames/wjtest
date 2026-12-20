"""Small host helpers."""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import os
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

from . import config
from .host import hostos
from . import ui


class Parser(argparse.ArgumentParser):
    """wjtest's command-line parser: an option is written out in full. A shortened one (--on for
    --only) is refused instead of taken for the option it starts. Subcommands' parsers are of
    the same class, so they refuse them too."""

    def __init__(self, *args, **kwargs) -> None:
        kwargs.setdefault("allow_abbrev", False)
        super().__init__(*args, **kwargs)


def have(cmd: str) -> bool:
    return shutil.which(cmd) is not None


def run_id() -> str:
    """Sortable by when it started, and unique: two runs started in the same second (two
    terminals, a script) get folders of their own."""
    import secrets
    return time.strftime("%Y%m%d-%H%M%S") + "-" + secrets.token_hex(3)


def free_gb(path: Path) -> int:
    p = path
    while not p.exists():
        p = p.parent
    return int(shutil.disk_usage(p).free / (1024 ** 3))       # statvfs isn't there on Windows


def free_port(start: int) -> int:
    """A free TCP port on 127.0.0.1, from start upwards."""
    port = start
    while port < 65000:
        with socket.socket() as s:
            try:
                s.bind(("127.0.0.1", port))
                return port
            except OSError:
                port += 1
    ui.die(f"no free port from {start}")


def size_bytes(size: str) -> int:
    """"32G", "512M", "2T" (qemu-img's units, binary) as bytes; a plain number as bytes."""
    import re
    m = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*([KMGT]?)i?B?\s*", str(size), re.I)
    if not m:
        raise ValueError(f"not a size: {size}")
    return int(float(m.group(1)) * 1024 ** "_KMGT".index(m.group(2).upper() or "_"))


def remote_size(url: str) -> int:
    """A URL's size in bytes (HEAD, redirects followed); 0 when the server doesn't say."""
    import urllib.request
    try:
        with urllib.request.urlopen(urllib.request.Request(url, method="HEAD"), timeout=15) as r:
            return int(r.headers.get("Content-Length") or 0)
    except Exception:  # noqa: BLE001 - only a hint for the progress bar
        return 0


def remote_newer(url: str, have: Path) -> str | None:
    """Whether the server has a different file at url than the one downloaded to have (HEAD,
    redirects followed): why (newer, another size) when it has, "" when not, None when the
    server can't be asked or says neither."""
    import email.utils
    import urllib.request
    try:
        with urllib.request.urlopen(urllib.request.Request(url, method="HEAD"), timeout=15) as r:
            size, modified = r.headers.get("Content-Length"), r.headers.get("Last-Modified")
    except Exception:  # noqa: BLE001 - offline, refused: keep the one there is
        return None
    st = have.stat()
    when = None
    if modified:
        with contextlib.suppress(TypeError, ValueError):
            when = email.utils.parsedate_to_datetime(modified).timestamp()
    if when is not None and when > st.st_mtime:
        return "published " + time.strftime("%Y-%m-%d", time.localtime(when))
    if size and size.isdigit() and int(size) != st.st_size:
        return "another size"
    return "" if when is not None or size else None


SOCK_MAX = 100     # a Unix socket's path (sun_path): 107 bytes at most on Linux, 103 on macOS; with room


def short_sock(path) -> str:
    """The path to create or reach a Unix socket at: itself when short enough, else the same
    file through a short symlink to its directory (in XDG_RUNTIME_DIR, else a private /tmp
    directory), so a deep WJTEST_HOME or a long machine name still works. QEMU, swtpm and
    whoever connects all call this, and get the same path for the same socket."""
    import hashlib
    p = str(path)
    if len(p.encode()) <= SOCK_MAX:
        return p
    d = Path(p).parent
    name = hashlib.sha256(str(d).encode()).hexdigest()[:16]
    tail = len(f"/wjtest-sock/{name}/{Path(p).name}")
    run = os.environ.get("XDG_RUNTIME_DIR", "")
    # The runtime directory, unless it is itself too deep for the path to come out short.
    base = Path(run if run and len(run) + tail <= SOCK_MAX else f"/tmp/wjtest-{os.getuid()}") / "wjtest-sock"
    try:
        base.mkdir(parents=True, exist_ok=True, mode=0o700)
        st = base.stat()
        if st.st_uid != os.getuid() or st.st_mode & 0o077:
            return p              # not a directory of this user's alone: nothing goes through it
        link = base / name
        if not link.is_symlink() or os.readlink(link) != str(d):
            tmp = link.with_name(link.name + f".{os.getpid()}")
            tmp.unlink(missing_ok=True)
            tmp.symlink_to(d)
            tmp.replace(link)
    except OSError:
        return p
    return str(link / Path(p).name)


def progress_file(out: Path) -> Path:
    """Where a download says how far it is (read by wjtestd: the Downloads page, build rows)."""
    return out.with_name(out.name + ".progress")


def cancel_file(out: Path) -> Path:
    """Left by wjtestd's Cancel before it stops the download's curl: curl() then says so."""
    return out.with_name(out.name + ".cancel")


def curl(url: str, out: Path, *extra: str) -> bool:
    """Downloads url to out. On a terminal, curl's own progress meter; in a job's log (the UI),
    a line every few percent ("downloading <name>: 45% of 570 MB (12.3 MB/s)"), and always a
    progress file beside it (<out>.progress, JSON) for wjtestd's progress bars."""
    import json
    import os
    import sys
    tty = sys.stderr.isatty()
    t0 = time.time()
    name = out.name.removesuffix(".part")
    total = remote_size(url)
    start = out.stat().st_size if "-C" in extra and out.exists() else 0
    prog = progress_file(out)
    proc = subprocess.Popen(["curl", "-fL", "--retry", "3", *([] if tty else ["--no-progress-meter"]), *extra,
                             "-o", str(out), url])
    shown, last_line = -1, 0.0
    try:
        while proc.poll() is None:
            time.sleep(0.5)
            now = time.time()
            size = out.stat().st_size if out.exists() else 0
            speed = (size - start) / max(0.5, now - t0)
            pct = min(100, int(size * 100 / total)) if total else None
            with contextlib.suppress(OSError):
                tmp = prog.with_name(prog.name + ".tmp")
                tmp.write_text(json.dumps({"name": name, "url": url, "bytes": size, "total": total, "speed": speed,
                                           "percent": pct, "started": t0, "updated": now, "pid": os.getpid(),
                                           "curl_pid": proc.pid, "out": str(out)}))
                tmp.replace(prog)
            if not tty and ((pct is not None and pct // 5 > shown) or (pct is None and now - last_line > 10)):
                shown = pct // 5 if pct is not None else shown
                last_line = now
                of = f"{pct}% of {total / 1024 ** 2:.0f} MB" if pct is not None else f"{size / 1024 ** 2:.0f} MB"
                ui.log(f"downloading {name}: {of} ({speed / 1024 ** 2:.1f} MB/s)")
    finally:
        if proc.poll() is None:
            proc.kill()
        prog.unlink(missing_ok=True)
    if cancel_file(out).exists():
        # Cancelled (the Downloads page, a build's row, Look inside): what came so far goes.
        cancel_file(out).unlink(missing_ok=True)
        out.unlink(missing_ok=True)
        ui.die(f"download of {name} cancelled")
    ok = proc.returncode == 0
    if ok and not tty and out.exists():
        mb = out.stat().st_size / 1024 ** 2
        secs = max(1.0, time.time() - t0)
        ui.log(f"downloaded {mb:.0f} MB in {int(secs)} s ({mb / secs:.1f} MB/s)")
    return ok


def hash_files(paths, extra: str = "", root: Path | None = None) -> str:
    """sha256 over files' names (relative to root, else their own names) and contents, plus extra."""
    import hashlib
    h = hashlib.sha256(extra.encode())
    for p in paths:
        p = Path(p)
        name = str(p.relative_to(root)) if root else p.name
        h.update(b"\0" + name.encode() + b"\0")
        h.update(p.read_bytes())
    return h.hexdigest()


def du(path: Path) -> str:
    """Human-readable disk use, like du -sh."""
    if hostos.WINDOWS:                          # no du: what the files take, counted here
        n = hostos.disk_usage(Path(path))
        for unit in ("B", "K", "M", "G", "T"):
            if n < 1024 or unit == "T":
                return f"{n:.0f}{unit}" if unit == "B" else f"{n:.1f}{unit}"
            n /= 1024
    try:
        out = subprocess.run(["du", "-sh", str(path)], capture_output=True, text=True, check=True).stdout
        return out.split()[0]
    except (subprocess.CalledProcessError, IndexError, FileNotFoundError):
        return "-"


def write_lf(path: Path, text: str) -> None:
    """A text file with Unix line ends, whatever this system's (Windows would write CRLF): for
    what runs in a Linux container or VM (scripts, Dockerfiles, cloud-init's seed)."""
    Path(path).write_text(text, newline="\n")


def container_ids() -> tuple[int, int]:
    """The uid and gid a run's container user gets: this user's, so its files come out as
    theirs; on Windows (Docker Desktop shares files through its VM, no uids here) 1000:1000."""
    if hasattr(os, "getuid"):
        return os.getuid(), os.getgid()
    return 1000, 1000


def container_user(e: str) -> list[str]:
    """The engine's options to run a container as this user (bind mounts' files stay theirs):
    podman's keep-id, docker's --user uid:gid; on Windows none (Docker Desktop: the image's
    user, files shared through its VM)."""
    if e == "podman":
        return ["--userns=keep-id"]
    if hostos.WINDOWS:
        return []
    uid, gid = container_ids()
    return ["--user", f"{uid}:{gid}"]


def engine(any_mode: bool = False) -> str | None:
    """Container engine: WJTEST_ENGINE, else whichever works (docker first). None while Docker is
    turned off on this computer ([engines] docker = "off"), unless any_mode."""
    if not any_mode and config.engine_mode("docker") == "off":
        return None
    e = config.env("ENGINE")
    if e:
        return e
    for cand in ("docker", "podman"):
        if have(cand) and subprocess.run([cand, "info"], capture_output=True).returncode == 0:
            return cand
    return None


def need_engine() -> str:
    e = engine()
    if not e:
        if config.engine_mode("docker") == "off":
            from .catalog import engines
            ui.die(engines.off_text("docker"))
        ui.die("no usable docker or podman (wjtest doctor)")
    return e


def guest_key(layout: config.Layout) -> Path:
    """The SSH key the guests trust (created on first use)."""
    k = layout.guest_key
    if not k.exists():
        k.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "wjtest-guest", "-f", str(k)],
                       check=True)
    return k


# Keys of images copied here that trust another computer's key (wjtest copy, image push): kept
# beside this computer's own, as guest_ed25519.also-<id>, and offered after it (or first, for
# such an image's VMs). This computer's own stays the one its builds use.
def key_id(pub: str) -> str:
    """A public key's short id: the first 12 hex digits of its SHA-256."""
    parts = pub.strip().split()
    return hashlib.sha256(parts[1].encode() if len(parts) > 1 else pub.encode()).hexdigest()[:12]


def guest_keys(layout: config.Layout) -> dict[str, Path]:
    """Every key the guests here may trust, by id: this computer's own first."""
    own = guest_key(layout)
    out = {key_id(pub_of(own)): own}
    for p in sorted(own.parent.glob(own.name + ".also-*")):
        if not p.name.endswith(".pub") and p.with_name(p.name + ".pub").exists():
            out.setdefault(p.name.rsplit("-", 1)[-1], p)
    return out


def pub_of(key: Path) -> str:
    try:
        return Path(str(key) + ".pub").read_text().strip()
    except OSError:
        return ""


def add_guest_key(layout: config.Layout, private: str, public: str) -> str:
    """Another computer's guest key, kept beside this one's (its id)."""
    kid = key_id(public)
    own = guest_key(layout)
    if kid in guest_keys(layout):
        return kid
    p = own.with_name(f"{own.name}.also-{kid}")
    fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(private if private.endswith("\n") else private + "\n")
    Path(str(p) + ".pub").write_text(public.strip() + "\n")
    return kid


def key_opts(keys: list[Path] | dict[str, Path], first: str = "") -> list[str]:
    """ssh's -i for each key (the one with id `first` first): ssh tries them in turn."""
    items = list(keys.items()) if isinstance(keys, dict) else [("", k) for k in keys]
    items.sort(key=lambda kv: kv[0] != first if first else False)
    return [a for _, k in items for a in ("-i", str(k))]


def vnc_viewer() -> str | None:
    cands = [config.env("VNC_VIEWER") or "", "vncviewer", "xtightvncviewer", "xvnc4viewer", "gvncviewer",
             "remmina", "krdc", "vinagre"]
    for v in cands:
        if v and have(v):
            return v
    if sys.platform == "darwin":
        return hostos.vnc_viewer_mac()
    if hostos.WINDOWS:
        return hostos.vnc_viewer_windows()
    return None


def open_viewer(port: int, password: str = "") -> None:
    """A VNC viewer on 127.0.0.1:port. With a password: given to TigerVNC's and TightVNC's
    vncviewer in a password file (private, removed a minute later); other viewers ask for it,
    and it's said here."""
    v = vnc_viewer()
    if not v:
        ui.warn(f"no VNC viewer found; connect one to 127.0.0.1:{port}" + (f" (password {password})" if password else ""))
        return
    args = [v, f"vnc://127.0.0.1:{port}"] if v in ("remmina", "open") else [v, f"127.0.0.1::{port}"]
    if password and Path(v).name.lower().removesuffix(".exe") in ("vncviewer", "xtightvncviewer", "tvnviewer"):
        import tempfile
        import threading
        from .daemon.rfb import passwd_file
        fd, f = tempfile.mkstemp(prefix="wjtest-vnc-")         # 0600
        with os.fdopen(fd, "wb") as fh:
            fh.write(passwd_file(password))
        args[1:1] = ["-passwd", f]
        threading.Timer(60, lambda: Path(f).unlink(missing_ok=True)).start()
    elif password:
        ui.log(f"the screen's VNC password: {password}")
    subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **hostos.detached())


def first_file(paths: list[str]) -> str | None:
    for p in paths:
        if os.path.isfile(p):
            return p
    return None


OVMF_CODE = ["/usr/share/OVMF/OVMF_CODE_4M.fd", "/usr/share/OVMF/OVMF_CODE.fd",
             "/usr/share/edk2/ovmf/OVMF_CODE.fd", "/usr/share/edk2/x64/OVMF_CODE.4m.fd"]
OVMF_VARS = ["/usr/share/OVMF/OVMF_VARS_4M.fd", "/usr/share/OVMF/OVMF_VARS.fd",
             "/usr/share/edk2/ovmf/OVMF_VARS.fd", "/usr/share/edk2/x64/OVMF_VARS.4m.fd"]
OVMF_SECURE_CODE = ["/usr/share/OVMF/OVMF_CODE_4M.secboot.fd", "/usr/share/OVMF/OVMF_CODE_4M.ms.fd",
                    "/usr/share/edk2/ovmf/OVMF_CODE.secboot.fd",
                    "/usr/share/edk2/x64/OVMF_CODE.secboot.4m.fd"]
OVMF_SECURE_VARS = ["/usr/share/OVMF/OVMF_VARS_4M.ms.fd", "/usr/share/edk2/ovmf/OVMF_VARS.secboot.fd",
                    "/usr/share/edk2/x64/OVMF_VARS.4m.fd"]
# By build: a variables file fits only the build that made it (qemu.ovmf_code_for).
OVMF_CODE_4M = ["/usr/share/OVMF/OVMF_CODE_4M.fd", "/usr/share/edk2/x64/OVMF_CODE.4m.fd",
                "/usr/share/edk2/ovmf/OVMF_CODE_4M.qcow2"]
OVMF_CODE_2M = ["/usr/share/edk2/ovmf/OVMF_CODE.fd", "/usr/share/OVMF/OVMF_CODE.fd", "/usr/share/qemu/OVMF.fd"]
OVMF_SECURE_CODE_4M = ["/usr/share/OVMF/OVMF_CODE_4M.secboot.fd", "/usr/share/OVMF/OVMF_CODE_4M.ms.fd",
                       "/usr/share/edk2/x64/OVMF_CODE.secboot.4m.fd", "/usr/share/edk2/ovmf/OVMF_CODE_4M.secboot.qcow2"]
OVMF_SECURE_CODE_2M = ["/usr/share/edk2/ovmf/OVMF_CODE.secboot.fd"]
# What doctor looks for.
OVMF_ANY = ["/usr/share/OVMF/OVMF_CODE_4M.fd", "/usr/share/OVMF/OVMF_CODE.fd",
            "/usr/share/edk2/ovmf/OVMF_CODE.fd", "/usr/share/qemu/OVMF.fd"]
# arm64 guests: code and a blank variables template, both 64 MiB pflash images.
AAVMF_CODE = ["/usr/share/AAVMF/AAVMF_CODE.fd", "/usr/share/edk2/aarch64/QEMU_EFI-pflash.raw",
              "/usr/share/qemu-efi-aarch64/QEMU_EFI.fd"]
AAVMF_VARS = ["/usr/share/AAVMF/AAVMF_VARS.fd", "/usr/share/edk2/aarch64/vars-template-pflash.raw"]
# Homebrew's QEMU (macOS) ships its own builds: x86_64 code is the 4 MB build.
for _d in hostos.firmware_dirs():
    for _names, _lists in ((["edk2-x86_64-code.fd"], (OVMF_CODE, OVMF_CODE_4M, OVMF_ANY)),
                           (["edk2-x86_64-secure-code.fd"], (OVMF_SECURE_CODE, OVMF_SECURE_CODE_4M)),
                           (["edk2-i386-vars.fd"], (OVMF_VARS,)),
                           (["edk2-aarch64-code.fd"], (AAVMF_CODE,)), (["edk2-arm-vars.fd"], (AAVMF_VARS,))):
        for _lst in _lists:
            _lst.extend(os.path.join(_d, n) for n in _names)


def qemu_img() -> str | None:
    """The qemu-img that ships with qemu-system (other copies, e.g. Android SDK's, lag behind)."""
    q = shutil.which("qemu-system-x86_64")
    if q:
        cand = Path(q).resolve().parent / "qemu-img"
        if os.access(cand, os.X_OK):
            return str(cand)
        cand = Path(q).parent / "qemu-img"
        if os.access(cand, os.X_OK):
            return str(cand)
    return shutil.which("qemu-img")


def need_qemu_img() -> str:
    q = qemu_img()
    if not q:
        ui.die("qemu-img not found")
    return q


def iso_tool() -> str | None:
    for t in ("cloud-localds", "genisoimage", "mkisofs", "xorriso"):
        if have(t):
            return t
    return None


def make_iso(out: Path, volid: str, files: list[Path] | Path, joliet_long: bool = False) -> None:
    """An ISO 9660 image of files (or of a directory's contents), with genisoimage, mkisofs or xorriso."""
    src = [str(files)] if isinstance(files, Path) else [str(f) for f in files]
    opts = ["-quiet", "-output", str(out), "-volid", volid, "-joliet"]
    if joliet_long:
        opts.append("-joliet-long")
    opts.append("-rock")
    if have("genisoimage"):
        cmd = ["genisoimage", *opts, *src]
    elif have("mkisofs"):
        cmd = ["mkisofs", *opts, *src]
    elif have("xorriso"):
        cmd = ["xorriso", "-as", "mkisofs", *opts, *src]
    else:
        ui.die("no ISO tool (genisoimage, xorriso or cloud-localds)")
    subprocess.run(cmd, check=True)


def pid_alive(pid_file: Path) -> bool:
    """The process a pid file names runs, and it is the one the file is for: its command line
    names the file's folder (QEMU's -pidfile, wjtest-vz's --pid). A pid file a crash or a power
    cut left behind may name a process that took the number since; that one isn't it, so it's
    never taken for a VM, nor stopped as one."""
    try:
        pid = int(Path(pid_file).read_text().strip())
    except (OSError, ValueError):
        return False
    return hostos.pid_alive(pid) and pid_owns(pid, Path(pid_file))


def pid_owns(pid: int, pid_file: Path) -> bool:
    """Whether process `pid` was started with `pid_file`'s folder in its command line."""
    cmd = hostos.proc_cmdline(pid)
    if not cmd:
        return False        # gone, a zombie, or another user's: not a process of ours

    def norm(s: str) -> str:
        return s.replace("\\", "/").lower() if hostos.WINDOWS else s
    want = norm(str(Path(pid_file).parent))
    return any(want in norm(a) for a in cmd)


# ---- locks, shells, private files: the same on Linux, macOS and Windows ----

LOCK_AT = 1 << 30      # Windows: the byte locked, far past what's written (a pid stays readable)


def lock_file(path: Path, *, wait_s: float = 0):
    """An exclusive lock on `path` (made if missing), held until the returned file is closed or
    the process ends: flock on Linux and macOS, msvcrt.locking on Windows. Waits up to `wait_s`
    seconds for another holder; raises BlockingIOError when it can't have it."""
    f = open(path, "a+")  # noqa: SIM115 (the caller holds it)
    deadline = time.time() + wait_s
    while True:
        try:
            if hostos.WINDOWS:
                import msvcrt
                f.seek(LOCK_AT)
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
                f.seek(0)
            else:
                import fcntl
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return f
        except OSError:
            if time.time() >= deadline:
                f.close()
                raise BlockingIOError(f"{path} is locked by another process") from None
            time.sleep(0.1)


def host_shell(cmd: str) -> list[str]:
    """The argv that runs a command line on this computer: sh -c, or PowerShell on Windows."""
    if hostos.WINDOWS:
        return [windows_powershell(), "-NoProfile", "-NonInteractive", "-Command", cmd]
    return ["sh", "-c", cmd]


def login_shell() -> list[str]:
    """The argv of an interactive shell on this computer, as its user: their login shell, or
    PowerShell on Windows (pwsh when installed)."""
    if hostos.WINDOWS:
        return [shutil.which("pwsh") or windows_powershell(), "-NoLogo"]
    import pwd
    shell = os.environ.get("SHELL") or ""
    with contextlib.suppress(KeyError):
        shell = shell or pwd.getpwuid(os.getuid()).pw_shell
    return [shell if shell and os.path.exists(shell) else "/bin/sh", "-l"]


def windows_powershell() -> str:
    root = os.environ.get("SystemRoot", r"C:\Windows")
    return os.path.join(root, "System32", "WindowsPowerShell", "v1.0", "powershell.exe")


def write_private(path: Path, text: str) -> None:
    """A file only this user may read, from its first byte (0600 at creation; an ACL on Windows)."""
    p = Path(path)
    p.unlink(missing_ok=True)
    if hostos.WINDOWS:
        p.write_text(text)
        make_private(p)
        return
    fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(text)


# QEMU's control (QMP) and screen (VNC) over TCP where there are no Unix sockets (Windows,
# Windows): the file where the socket would be holds the address instead (and the
# VNC password), so whoever looks there finds either.

def write_endpoint(path: Path, port: int, password: str | None = None) -> None:
    import json
    data = {"tcp": f"127.0.0.1:{port}", **({"password": password} if password else {})}
    write_private(path, json.dumps(data) + "\n")


def endpoint(path) -> tuple[str, object, str | None]:
    """("unix", socket path, None), or ("tcp", (host, port), password) when the file at `path`
    is an endpoint (a regular file: a Unix socket isn't)."""
    import json
    p = Path(path)
    if p.is_file():
        d = json.loads(p.read_text())
        host, _, port = str(d["tcp"]).rpartition(":")
        return "tcp", (host, int(port)), d.get("password")
    return "unix", short_sock(p), None


def make_private(path: Path) -> None:
    """Only this user may read or change `path` (a folder, with what's in it, or a file):
    mode 0700 or 0600, or on Windows an ACL with this user, Administrators and SYSTEM (inheritance off, so a
    folder's files get the same). wjtest's identity, state and keys rely on it."""
    if not hostos.WINDOWS:
        os.chmod(path, 0o700 if Path(path).is_dir() else 0o600)
        return
    # This user, and Administrators and SYSTEM as root on Linux (a node's admin reads the token
    # of the node account's daemon that way).
    user = os.environ.get("USERNAME") or os.getlogin()
    flags = "(OI)(CI)F" if Path(path).is_dir() else "F"
    grants = [f"{who}:{flags}" for who in (user, "*S-1-5-32-544", "*S-1-5-18")]
    subprocess.run(["icacls", str(path), "/inheritance:r", "/grant:r", *grants, "/q"],
                   capture_output=True, check=True)


def expand(template: str, values: dict[str, str]) -> str:
    """Replaces {name} for the given names only; other braces (shell, PowerShell) stay. In one
    pass: a value that holds "{other}" is put in as it is, not expanded again."""
    if not values:
        return template
    import re
    pat = re.compile("|".join(re.escape("{" + k + "}") for k in sorted(values, key=len, reverse=True)))
    return pat.sub(lambda m: values[m.group(0)[1:-1]], template)


def read_part(path: Path, start: int = 0, end: int | None = None) -> bytes:
    """Bytes `start` to `end` of a file (to its end when None); b"" when it isn't there."""
    try:
        with open(path, "rb") as f:
            f.seek(start)
            return f.read() if end is None else f.read(max(0, end - start))
    except OSError:
        return b""


def file_size(path: Path) -> int:
    try:
        return os.path.getsize(path)
    except OSError:
        return 0


_BACKGROUND: set = set()


def background(coro):
    """A task left to run on its own: kept here until it ends (the event loop holds tasks only
    weakly, so one nobody keeps can be collected before it finishes)."""
    import asyncio
    t = asyncio.ensure_future(coro)
    _BACKGROUND.add(t)
    t.add_done_callback(_BACKGROUND.discard)
    return t


def ps_quote(s: str) -> str:
    """s as a PowerShell string in single quotes: each quote doubled, the curly ones too
    (PowerShell takes them for quotes as well). As shlex.quote is for sh."""
    import re
    return "'" + re.sub("['‘’‚‛]", lambda m: m[0] * 2, str(s)) + "'"
