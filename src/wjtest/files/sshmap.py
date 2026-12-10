"""A folder of this computer mapped into a VM over its SSH connection (wjtest term without
--copy, on a Linux or macOS VM, or a Windows VM on another computer): sshfs in the VM, the
folder served here (sftpserve.py: that folder only); in a macOS VM, macOS's own WebDAV client
(mount_webdav), nothing installed there, the folder served here over WebDAV (davserve.py).

The shell's own SSH connection carries it: a port in the VM (127.0.0.1 there) forwarded back
here (ssh -R) to a socket where this command serves the folder; sshfs in the VM connects to it
(directport: SFTP on the port, no SSH of its own). Nothing connects to this computer, nothing
listens on its network, and the path through a node is the one the shell takes. On Windows the
mount is made in the shell's own session, the only one that sees a drive mounted from SSH.

The VM needs sshfs: a Linux VM's own package (its package manager, when it isn't there);
Windows, SSHFS-Win (and WinFsp, which it needs), each a pinned release fetched once here and
checked. The sshfs tool in an environment has them in its layer, and nothing is installed.
The mount lasts as long as the shell: it ends with the connection.
"""

from __future__ import annotations

import os
import random
import shlex
import socket
import tempfile
import threading
from pathlib import Path

from .. import config
from . import davserve, sftpserve
from .. import toolsets, ui

DRIVE = "W:"
SSHFS_EXE = r"C:\Program Files\SSHFS-Win\bin\sshfs.exe"
_PIN = toolsets.entry("sshfs", "windows")
SSHFSWIN_VERSION = _PIN["version"]
SSHFSWIN_URL = _PIN["url"].format(version=SSHFSWIN_VERSION)
SSHFSWIN_SHA256 = _PIN["sha256"]["amd64"]


class Served:
    """The folder served on a Unix socket of this computer (only this user can reach it), each
    connection by its own thread, until close(): over SFTP (sshfs), or WebDAV for macOS."""

    def __init__(self, folder: Path, dav: bool = False):
        self.folder = str(folder)
        self.dav = davserve.Folder(self.folder) if dav else None
        base = os.environ.get("XDG_RUNTIME_DIR") or None
        self.dir = tempfile.mkdtemp(prefix="wjtest-map-", dir=base)
        self.path = os.path.join(self.dir, "sftp.sock")
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.bind(self.path)
        os.chmod(self.path, 0o600)
        self.sock.listen(4)
        self.lock = threading.Lock()      # one request at a time, whichever connection asks
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self) -> None:
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self._one, args=(conn,), daemon=True).start()

    def _one(self, conn: socket.socket) -> None:
        if self.dav is not None:
            with conn:
                davserve.serve(self.dav, conn)
            return
        with conn, conn.makefile("rb") as r, conn.makefile("wb") as w:
            sftpserve.serve(self.folder, r, w, self.lock)

    def close(self) -> None:
        try:
            self.sock.close()
        finally:
            for p in (self.path, self.dir):
                try:
                    (os.unlink if p == self.path else os.rmdir)(p)
                except OSError:
                    pass


def forward(served: Served, port: int) -> tuple[str, ...]:
    """ssh's options for the shell: the VM's port to the served socket, the shell refused when
    the port is taken there."""
    return ("-R", f"127.0.0.1:{port}:{served.path}", "-o", "ExitOnForwardFailure=yes")


def pick_port() -> int:
    return random.randint(42000, 58999)


# ---- sshfs in the VM -------------------------------------------------------------------------

def linux_install_script() -> str:
    """sshfs from the VM's package manager, when it isn't there (the sshfs tool's packages)."""
    e = toolsets.catalog()["sshfs"]
    ways = []
    for mgr, cmd in (("apt-get", "sudo -n env DEBIAN_FRONTEND=noninteractive apt-get install -y -q"),
                     ("dnf", "sudo -n dnf install -y -q"), ("zypper", "sudo -n zypper -n install"),
                     ("pacman", "sudo -n pacman -S --noconfirm"), ("apk", "sudo -n apk add")):
        fam = "apt" if mgr == "apt-get" else mgr
        pk = " ".join(e.get(fam) or [])
        if not pk:
            continue
        retry = f" || {{ sudo -n apt-get update -q && {cmd} {pk}; }}" if mgr == "apt-get" else ""
        ways.append(f"if command -v {mgr} >/dev/null; then {cmd} {pk}{retry}")
    return ("command -v sshfs >/dev/null && exit 0\n"
            "echo 'wjtest: installing sshfs'\n"
            + "\nel".join(ways) + "\nelse echo 'wjtest: no package manager for sshfs'; exit 1; fi\n"
            "command -v sshfs >/dev/null || { echo 'wjtest: sshfs failed to install'; exit 1; }\n")


WIN_CHECK_PS = r"""
$ProgressPreference = 'SilentlyContinue'
$need = @()
if (-not (Test-Path (Join-Path ${env:ProgramFiles(x86)} 'WinFsp\bin\winfsp-x64.dll'))) { $need += 'winfsp' }
if (-not (Test-Path '@EXE@')) { $need += 'sshfs' }
Write-Output "wjtest: need: $($need -join ' ')"
""".replace("@EXE@", SSHFS_EXE)

WIN_INSTALL_PS = r"""
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
foreach ($m in @('wjtest-winfsp.msi', 'wjtest-sshfs-win.msi')) {
  if (-not (Test-Path $m)) { continue }
  Write-Output "wjtest: installing $m"
  $p = Start-Process msiexec.exe -Wait -PassThru -ArgumentList '/i', (Resolve-Path $m).Path, '/qn', '/norestart'
  Remove-Item $m
  if ($p.ExitCode -ne 0 -and $p.ExitCode -ne 3010) { Write-Output "wjtest: installing $m failed: $($p.ExitCode)"; exit 1 }
}
if (-not (Test-Path '@EXE@')) { Write-Output 'wjtest: no @EXE@ after installing'; exit 1 }
Write-Output 'wjtest: installed'
""".replace("@EXE@", SSHFS_EXE)


def ps(script: str, flags: str = "-NoProfile -NonInteractive") -> str:
    """A PowerShell script as one command line (-EncodedCommand: whatever its quoting)."""
    import base64
    return f"powershell {flags} -EncodedCommand " + base64.b64encode(script.encode("utf-16-le")).decode()


def sshfs_win_msi(layout: config.Layout) -> Path:
    from .winmap import pinned
    return pinned(layout, f"sshfs-win-{SSHFSWIN_VERSION}-x64.msi", SSHFSWIN_URL, SSHFSWIN_SHA256, f"SSHFS-Win {SSHFSWIN_VERSION}")


def ensure_sshfs(vm, layout: config.Layout, windows: bool) -> None:
    """sshfs in the VM: installed when it isn't there."""
    if not windows:
        r = vm.ssh(linux_install_script(), capture=True)
        if "wjtest: installing sshfs" in r.stdout:
            ui.log("installed sshfs in the VM (the sshfs tool in the environment puts it in its layer, and saves this)")
        if r.returncode != 0:
            said = "\n".join(x for x in (r.stdout + r.stderr).splitlines() if x.strip())[-800:]
            ui.die(f"mapping the folder in needs sshfs in the VM, and installing it failed:\n{said}\n"
                   "--copy copies the folder in instead (what changes there stays there)")
        return
    from .winmap import WINFSP_VERSION, winfsp_msi
    r = vm.ssh(ps(WIN_CHECK_PS), capture=True)
    need = next((x.split(":", 2)[2].split() for x in r.stdout.splitlines() if x.startswith("wjtest: need:")), None)
    if need is None:
        ui.die(f"checking the VM for SSHFS-Win failed: {(r.stdout + r.stderr).strip()[-400:]}")
    if not need:
        return
    ui.log(f"installing {' and '.join({'winfsp': f'WinFsp {WINFSP_VERSION}', 'sshfs': f'SSHFS-Win {SSHFSWIN_VERSION}'}[n] for n in need)} "
           "in the VM (the sshfs tool in the environment puts it in its layer, and saves this)")
    for n in need:
        f = winfsp_msi(layout) if n == "winfsp" else sshfs_win_msi(layout)
        if not vm.scp(str(f), f"tester@127.0.0.1:wjtest-{'winfsp' if n == 'winfsp' else 'sshfs-win'}.msi"):
            ui.die(f"copying {f.name} in failed (scp)")
    r = vm.ssh(ps(WIN_INSTALL_PS), capture=True)
    if r.returncode != 0 or "wjtest: installed" not in r.stdout:
        said = "\n".join(x for x in (r.stdout + r.stderr).splitlines() if x.strip())[-800:]
        ui.die(f"installing SSHFS-Win in the VM failed:\n{said}")


# ---- the mount, in the shell's command -----------------------------------------------------------

def linux_dest(folder: Path) -> str:
    return f"work/{folder.name or 'root'}"


def linux_mount(port: int, dest: str) -> str:
    """sh: mounts the folder at ~/dest (or says why not, and exits)."""
    d = f'"$HOME"/{shlex.quote(dest)}'
    o = f"directport={port},idmap=user,reconnect"
    # One left from a connection that dropped (a VM kept, --keep) is stale: let go of first.
    return (f"{{ fusermount3 -uz {d} || fusermount -uz {d}; }} 2>/dev/null; "
            # no_contain_symlinks: Debian's sshfs (CVE-2026-47187) hides links with .. or / in them
            # from a server it doesn't trust; this one is this computer, and serves nothing outside
            # the folder anyway. An sshfs without that option refuses it: then it's mounted without.
            f"mkdir -p {d} && {{ sshfs -o {o},no_contain_symlinks 127.0.0.1:/ {d} 2>/dev/null || sshfs -o {o} 127.0.0.1:/ {d}; }}"
            f" || {{ echo 'wjtest: mounting the folder failed (sshfs)' >&2; exit 97; }}")


def linux_unmount(dest: str, port: int) -> str:
    """sh: unmounts it; when it's busy, ends its sshfs and lets go of the mount, since an sshfs
    still connected would keep this SSH connection, and the command, from ending."""
    d = f'"$HOME"/{shlex.quote(dest)}'
    return (f"cd /; {{ fusermount3 -u {d} || fusermount -u {d} || {{ sleep 1; fusermount3 -u {d} || fusermount -u {d}; }} || "
            f"{{ pkill -f '^[^ ]*sshfs -o directport={port},'; fusermount3 -uz {d} || fusermount -uz {d}; }}; }} 2>/dev/null")


def mac_mount(port: int, dest: str) -> str:
    """sh (zsh): macOS's own WebDAV client mounts the folder at ~/dest (or says why not, and
    exits). -S: no dialogs (there's no one at the screen to answer them)."""
    d = f'"$HOME"/{shlex.quote(dest)}'
    name = shlex.quote(dest.rsplit("/", 1)[-1] or "wjtest")
    return (f"{{ umount {d} || diskutil unmount force {d}; }} >/dev/null 2>&1; "
            f"mkdir -p {d} && /sbin/mount_webdav -S -v {name} http://127.0.0.1:{port}/ {d}"
            f" || {{ echo 'wjtest: mounting the folder failed (mount_webdav)' >&2; exit 97; }}")


def mac_unmount(dest: str) -> str:
    """sh: unmounts it, forced when something still holds it (its connection would keep the
    shell's SSH connection open otherwise)."""
    d = f'"$HOME"/{shlex.quote(dest)}'
    return f"cd /; {{ umount {d} || {{ sleep 1; umount {d}; }} || diskutil unmount force {d}; }} >/dev/null 2>&1"


def windows_mount(port: int, drive: str = DRIVE) -> str:
    """PowerShell, one line: sshfs mounts the folder as the drive (W:) in this session (its errors
    in a file of the VM's TEMP), then it waits for it; or says why not, and exits."""
    opts = f"directport={port},idmap=user,uid=-1,gid=-1,umask=000,create_umask=000,follow_symlinks,FileSystemName=SSHFS"
    err = "$env:TEMP\\wjtest-sshfs.txt"
    return ("$wjS = Start-Process -FilePath '" + SSHFS_EXE + f"' -WindowStyle Hidden -PassThru -RedirectStandardError \"{err}\" "
            f"-ArgumentList '-f','-o','{opts}','127.0.0.1:/','{drive}'; "
            f"for ($wjI = 0; $wjI -lt 80 -and -not (Test-Path '{drive}\\')) {{ $wjI++; Start-Sleep -Milliseconds 250; "
            "if ($wjS.HasExited) { break } }; "
            f"if (-not (Test-Path '{drive}\\')) {{ [Console]::Error.WriteLine('wjtest: mounting the folder failed (SSHFS-Win): ' + "
            f"((Get-Content \"{err}\" -ErrorAction SilentlyContinue) -join ' ')); exit 97 }}")
