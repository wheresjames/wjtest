"""A folder of this computer mapped into a VM over its SSH connection (wjtest term without
--copy, on a Linux or macOS VM, or a Windows VM on another computer): sshfs in the VM, the
folder served here (sftpserve.py: that folder only); in a macOS VM, one of macOS's own clients,
nothing installed there.

On macOS, how it's mapped (wjtest term --map): nfs, the default, macOS's own NFS client
(mount_nfs, the folder served here over NFSv3: nfsserve.py); webdav, its WebDAV client
(mount_webdav, served over WebDAV: davserve.py); sync, that mount and a copy of the folder's
files at ~/sync/<name> the VM's own, brought up to date by wjtest-sync (fetched straight from
the server, past macOS's WebDAV client). macOS's WebDAV client can keep
serving a file's old contents (one that was memory-mapped, until it's unmounted): sync and nfs
are the ways round it, and wjtest-remount (each way) mounts the folder afresh.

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
from . import davserve, nfsserve, sftpserve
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

    def __init__(self, folder: Path, dav: bool = False, *, nfs: bool = False, listing=None):
        self.folder = str(folder)
        # WebDAV (listing: its files for wjtest-sync), or NFS with the same folder's rules.
        self.dav = davserve.Folder(self.folder, listing) if dav or nfs else None
        self.nfs = nfsserve.Server(self.dav) if nfs else None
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
        if self.nfs is not None:
            with conn:
                nfsserve.serve(self.nfs, conn)
            return
        if self.dav is not None:
            with conn:
                davserve.serve(self.dav, conn)
            return
        with conn, conn.makefile("rb") as r, conn.makefile("wb") as w:
            sftpserve.serve(self.folder, r, w, self.lock)

    def close(self) -> None:
        try:
            self.sock.close()
            if self.nfs is not None:
                with self.dav.lock:
                    self.nfs.close()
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
    # dir_cache=no: sshfs's own cache of attributes and listings kept a file changed here as it
    # was for up to 20 s (a header saved here built as it was; files gone here still listed),
    # and read a new one cut to the old one's size. attr_timeout=0: the kernel asks a file's
    # size each time too (its 1 s could cut a read the same way). Names stay cached a second
    # (entry_timeout): sshfs goes by path, so a file saved over here reads as the new one.
    o = f"directport={port},idmap=user,reconnect,attr_timeout=0"
    m = f"127.0.0.1:/ {d}"
    # One left from a connection that dropped (a VM kept, --keep) is stale: let go of first.
    return (f"{{ fusermount3 -uz {d} || fusermount -uz {d}; }} 2>/dev/null; "
            # no_contain_symlinks: Debian's sshfs (CVE-2026-47187) hides links with .. or / in them
            # from a server it doesn't trust; this one is this computer, and serves nothing outside
            # the folder anyway. An sshfs without that option refuses it: then it's mounted without;
            # sshfs 2 calls dir_cache cache.
            f"mkdir -p {d} && {{ sshfs -o {o},dir_cache=no,no_contain_symlinks {m} 2>/dev/null || "
            f"sshfs -o {o},dir_cache=no {m} 2>/dev/null || sshfs -o {o},cache=no {m}; }}"
            f" || {{ echo 'wjtest: mounting the folder failed (sshfs)' >&2; exit 97; }}")


def linux_unmount(dest: str, port: int) -> str:
    """sh: unmounts it; when it's busy, ends its sshfs and lets go of the mount, since an sshfs
    still connected would keep this SSH connection, and the command, from ending."""
    d = f'"$HOME"/{shlex.quote(dest)}'
    # Who holds it, from /proc (lsof may not be there): this user's processes with their folder
    # or a file in it. No globs: in zsh (a login shell may be) one that matches nothing is an error.
    who = (f'm={d}; for p in $(ls /proc | grep -E "^[0-9]+$"); do '
           'for f in cwd $(ls /proc/$p/fd 2>/dev/null | sed "s|^|fd/|"); do '
           'case "$(readlink /proc/$p/$f)" in "$m"|"$m"/*) echo "$(cat /proc/$p/comm) (pid $p)"; break;; esac; '
           'done; done 2>/dev/null')
    return (f"cd /; {{ fusermount3 -u {d} || fusermount -u {d} || {{ sleep 1; fusermount3 -u {d} || fusermount -u {d}; }}; }} 2>/dev/null || "
            f"{{ {_say_holders(who, dest)}; {{ pkill -f '^[^ ]*sshfs -o directport={port},'; "
            f"fusermount3 -uz {d} || fusermount -uz {d}; }} 2>/dev/null; }}")


def _say_holders(listing: str, dest: str) -> str:
    """sh: says on stderr which programs (listing's lines: "name (pid N)") still use ~/dest, as
    it's let go of by force: they're left in a folder that's gone."""
    return (f"wjw=$({listing} | awk '{{s = s (s ? \", \" : \"\") $0}} END {{print s}}'); "
            f"[ -z \"$wjw\" ] || echo \"wjtest: ~/{dest} was still in use by $wjw: unmounted by force (start "
            f"programs that outlast the shell from another folder: cd ~ && ...)\" >&2")


MAC_MAPS = ("webdav", "sync", "nfs")


def _mac_dir(dest: str) -> str:
    return f'"$HOME"/{shlex.quote(dest)}'


def sync_dest(dest: str) -> str:
    """Where --map sync keeps the VM's own copy (relative to its home): sync/<name>."""
    return f"sync/{dest.rsplit('/', 1)[-1] or 'root'}"


def mac_mount_cmd(port: int, dest: str, how: str = "nfs") -> str:
    """sh: mounts the folder at ~/dest (nothing else), the way --map says."""
    d = _mac_dir(dest)
    if how == "nfs":
        # Both of its programs on the one forwarded port: no portmapper; locks kept in the VM
        # (no lock manager here). soft, intr: a call fails when the session has gone, rather
        # than hanging. A file's attributes asked each time it's opened, not kept up to a minute
        # (a header saved here would build as it was); a folder's kept a second (each path's
        # every folder is asked about otherwise: builds ten times slower). A user may mount it
        # (resvport isn't asked for); else sudo.
        o = (f"vers=3,tcp,port={port},mountport={port},locallocks,soft,intr,"
             "acregmin=0,acregmax=0,acdirmin=1,acdirmax=1,noexec,nosuid,nodev")
        m = f"/sbin/mount_nfs -o {o} 127.0.0.1:/ {d}"
        return f"{{ {m} 2>/dev/null || sudo -n {m}; }}"
    name = shlex.quote(dest.rsplit("/", 1)[-1] or "wjtest")
    return f"/sbin/mount_webdav -S -v {name} http://127.0.0.1:{port}/ {d}"


def mac_release(dest: str, wait: bool = False) -> str:
    """sh: whatever is mounted at ~/dest let go of (WebDAV or NFS, a user's or root's), forced
    when something still holds it; quiet. wait: a second try a second later first."""
    d = _mac_dir(dest)
    again = f" || {{ sleep 1; umount {d}; }}" if wait else ""
    return f"{{ umount {d}{again} || sudo -n umount {d} || diskutil unmount force {d} || sudo -n umount -f {d}; }} >/dev/null 2>&1"


def mac_mount(port: int, dest: str, how: str = "nfs") -> str:
    """sh (zsh): the folder mounted at ~/dest (or says why not, and exits), the way --map says,
    with wjtest-remount (and for sync, wjtest-sync, run once) on the PATH. -S: no dialogs
    (there's no one at the screen to answer them)."""
    d = _mac_dir(dest)
    tool = "mount_nfs" if how == "nfs" else "mount_webdav"
    out = (f"{mac_release(dest)}; "
           f"mkdir -p {d} && {mac_mount_cmd(port, dest, how)}"
           f" || {{ echo 'wjtest: mounting the folder failed ({tool})' >&2; exit 97; }}; "
           + mac_helpers(port, dest, how))
    if how == "sync":
        out += "; wjtest-sync || echo 'wjtest: the first wjtest-sync failed' >&2"
    return out


def mac_start(dest: str, how: str = "nfs") -> str:
    """sh: the folder the shell starts in (sync: the VM's own copy)."""
    return _mac_dir(sync_dest(dest)) if how == "sync" else _mac_dir(dest)


def mac_unmount(dest: str) -> str:
    """sh: unmounts it, forced when something still holds it (its connection would keep the
    shell's SSH connection open otherwise), saying first which programs those are."""
    d = _mac_dir(dest)
    # lsof given the mount point lists what's open on that file system (folders too), without
    # walking the tree; -w: no warnings.
    who = f"lsof -w -Fpc -- {d} 2>/dev/null | awk '/^p/ {{p = substr($0, 2)}} /^c/ {{print substr($0, 2) \" (pid \" p \")\"}}'"
    return (f"cd /; {{ umount {d} || {{ sleep 1; umount {d}; }} || sudo -n umount {d}; }} >/dev/null 2>&1 || "
            f"{{ {_say_holders(who, dest)}; {{ diskutil unmount force {d} || sudo -n umount -f {d}; }} >/dev/null 2>&1; }}")


def remount_script(port: int, dest: str, how: str) -> str:
    """wjtest-remount: the folder unmounted (forced when something holds it) and mounted again,
    which drops everything macOS kept of it."""
    d = _mac_dir(dest)
    return f"""#!/bin/sh
# wjtest-remount: written by wjtest term (--map {how}) for its session; remounts ~/{dest}.
cd / || exit 1
{mac_release(dest, wait=True)}
D={d}
if mount | grep -qF " on $D ("; then
  echo "wjtest-remount: $D is still mounted (something holds it): close what uses it and try again" >&2
  exit 1
fi
mkdir -p "$D" && {mac_mount_cmd(port, dest, how)} || {{
  echo "wjtest-remount: mounting failed (is the wjtest term session that mapped it still open?)" >&2; exit 97; }}
echo "wjtest-remount: $D mounted again. A shell that was in it: cd $D (programs started there: restart them)"
"""


def sync_script(port: int, dest: str) -> str:
    """wjtest-sync: ~/sync/<name> brought up to date with the folder: what changed or is new
    fetched (a tar, straight from the server), what's gone removed; one way. --all: every file
    again."""
    return f"""#!/bin/sh
# wjtest-sync: written by wjtest term (--map sync) for its session; one way, the folder to ~/{sync_dest(dest)}.
export LC_ALL=C
U=http://127.0.0.1:{port}/
D={_mac_dir(sync_dest(dest))}
M="$D/.wjtest-sync"
mkdir -p "$D" || exit 1
[ "$1" = --all ] && rm -f "$M"
T=$(mktemp -d) || exit 1
trap 'rm -rf "$T"' EXIT
curl -sSf "$U?wjtest=manifest" -o "$T/new" || {{
  echo "wjtest-sync: the folder's server didn't answer (is the wjtest term session that mapped it still open?)" >&2; exit 1; }}
[ -f "$M" ] && sort "$M" > "$T/old" || : > "$T/old"
sort "$T/new" > "$T/news"
comm -13 "$T/old" "$T/news" | cut -f4- > "$T/get"
cut -f4- "$T/old" | sort > "$T/oldp"
cut -f4- "$T/news" | sort > "$T/newp"
comm -23 "$T/oldp" "$T/newp" > "$T/gone"
if [ -s "$T/get" ]; then
  curl -sSf -X POST -H 'Content-Type: text/plain' --data-binary @"$T/get" "$U?wjtest=tar" -o "$T/files.tar" \
    && tar -x -f "$T/files.tar" -C "$D" || {{ echo "wjtest-sync: fetching the changed files failed" >&2; exit 1; }}
fi
while IFS= read -r f; do rm -f "$D/$f"; done < "$T/gone"
cp "$T/new" "$M"
echo "wjtest-sync: $D: $(wc -l < "$T/get" | tr -d ' ') new or changed, $(wc -l < "$T/gone" | tr -d ' ') removed"
"""


def mac_helpers(port: int, dest: str, how: str) -> str:
    """sh: the session's commands (wjtest-remount; with sync, wjtest-sync) written to
    ~/.wjtest/bin, which goes first on the PATH. Each session writes them again: the last one's
    are there."""
    import base64
    scripts = {"wjtest-remount": remount_script(port, dest, how)}
    if how == "sync":
        scripts["wjtest-sync"] = sync_script(port, dest)
    b = '"$HOME"/.wjtest/bin'
    out = [f"mkdir -p {b}"]
    for name, text in scripts.items():
        enc = base64.b64encode(text.encode()).decode()
        out.append(f"printf %s {enc} | base64 -D > {b}/{name} && chmod 755 {b}/{name}")
    return " && ".join(out) + f'; export PATH={b}:"$PATH"'


def windows_mount(port: int, drive: str = DRIVE) -> str:
    """PowerShell, one line: sshfs mounts the folder as the drive (W:) in this session (its errors
    in a file of the VM's TEMP), then it waits for it; or says why not, and exits."""
    # dir_cache=no, FileInfoTimeout=0: neither sshfs nor WinFsp keeps a file's attributes or a
    # folder's listing (as on Linux, linux_mount): with them, a header changed here read cut to its
    # old size or failed ("beyond the end of the stream"), and one new here wasn't found.
    opts = (f"directport={port},idmap=user,uid=-1,gid=-1,umask=000,create_umask=000,follow_symlinks,"
            "dir_cache=no,FileInfoTimeout=0,FileSystemName=SSHFS")
    err = "$env:TEMP\\wjtest-sshfs.txt"
    return ("$wjS = Start-Process -FilePath '" + SSHFS_EXE + f"' -WindowStyle Hidden -PassThru -RedirectStandardError \"{err}\" "
            f"-ArgumentList '-f','-o','{opts}','127.0.0.1:/','{drive}'; "
            f"for ($wjI = 0; $wjI -lt 80 -and -not (Test-Path '{drive}\\')) {{ $wjI++; Start-Sleep -Milliseconds 250; "
            "if ($wjS.HasExited) { break } }; "
            f"if (-not (Test-Path '{drive}\\')) {{ [Console]::Error.WriteLine('wjtest: mounting the folder failed (SSHFS-Win): ' + "
            f"((Get-Content \"{err}\" -ErrorAction SilentlyContinue) -join ' ')); exit 97 }}")
