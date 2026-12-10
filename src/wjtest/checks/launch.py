"""Start: something brought into machines, then handed over or checked.

    {action: terminal, git, ref?}          a repository cloned in, a terminal in its folder
    {action: browser, url}                 a web page in the VM's browser, its screen shown
    {action: install, <file>}              an installer copied in and started
    {action: copy, <file or folder>}       copied in, a terminal beside it
    {action: openfile, <file>}             copied in, opened with the desktop's own app
    {action: map, path, writable?}         a folder of this computer mapped in (containers,
                                           Linux VMs through virtiofs), a terminal in it
    {action: check, <installer>}           installed and checked, a run with a report
    {action: run, <installer or archive>}  installed (or unpacked) and started, checked as a run
                                           with a report, then its screen handed over: the
                                           program the run that made it names ([try] app), else
                                           the installer's own launcher

<file> is one of url (fetched in the guest, or here when its network is blocked), path (on
the computer running wjtestd: its own user only) or upload (a file the browser sent,
POST /uploads). wjtestd leases a temporary VM for each machine (or starts a container), and
once it runs a job (`wjtest open <ref> ...`) brings the thing in. What's here is checked input,
which machines fit, and the commands that run in the guest; the daemon and the CLI do the rest.
"""

from __future__ import annotations

import posixpath
import re
import shlex

ACTIONS = ("terminal", "browser", "install", "copy", "openfile", "map", "check", "run")
MANUAL = ("terminal", "browser", "install", "copy", "openfile", "map", "run")
# Actions a container can take (no desktop to hand over: Q12).
CONTAINER_ACTIONS = ("terminal", "copy", "map")

# git: https://, http://, ssh://, git://, or scp-like user@host:path. No local paths here.
GIT_RE = re.compile(r"^(?:(?:https?|ssh|git)://[^\s/]+/\S+|[\w.-]+@[\w.-]+:[^\s]+)$")
URL_RE = re.compile(r"^https?://[^\s/]+(?:/\S*)?$")
REF_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/+-]{0,199}$")
UPLOAD_RE = re.compile(r"^u-[0-9a-f]{12}$")
NAME_RE = re.compile(r"^[^/\\\x00-\x1f]{1,200}$")

# Installers, by extension: the OS that takes them. .tar.gz/.zip aren't installers.
INSTALLERS = {".deb": "linux", ".rpm": "linux", ".appimage": "linux", ".flatpak": "linux", ".flatpakref": "linux",
              ".snap": "linux", ".msi": "windows", ".exe": "windows", ".pkg": "macos", ".dmg": "macos"}
# What "install and run checks" can install without anyone at the screen.
CHECKABLE = (".deb", ".rpm", ".appimage", ".flatpak", ".snap", ".msi", ".exe", ".pkg", ".dmg")


class LaunchError(ValueError):
    pass


def check_git(url: str) -> str:
    url = (url or "").strip()
    if not GIT_RE.match(url):
        raise LaunchError(f"not a git repository's address: {url[:120]!r} (https://…, ssh://… or user@host:path)")
    return url


def check_ref(ref: str) -> str:
    ref = (ref or "").strip()
    if ref and (not REF_RE.match(ref) or ".." in ref):
        raise LaunchError(f"not a branch, tag or commit: {ref[:80]!r}")
    return ref


def check_url(url: str) -> str:
    url = (url or "").strip()
    if not URL_RE.match(url) or any(c in url for c in "\"'`\n\r"):
        raise LaunchError(f"not a web address: {url[:120]!r} (http:// or https://)")
    return url


def safe_name(name: str, fallback: str = "file") -> str:
    """A file or folder name to use in a guest: its last part, without what shells and
    Windows choke on."""
    name = re.split(r"[/\\]", (name or "").strip().rstrip("/\\"))[-1]
    name = re.sub(r"[^A-Za-z0-9._+@-]", "_", name).lstrip(".-")
    return name[:120] or fallback


def url_name(url: str) -> str:
    path = url.split("?", 1)[0].split("#", 1)[0]
    return safe_name(posixpath.basename(path.rstrip("/")) or "download", "download")


def installer_ext(name: str) -> str:
    """The installer extension of a file name ("" when it isn't one)."""
    low = name.lower()
    return next((e for e in INSTALLERS if low.endswith(e)), "")


# Archives a start unpacks (copy, openfile): the longest suffix first. tar's own read the
# rest (gzip, bzip2, xz, zstd); a lone .gz and the like hold one file, unpacked beside it.
TAR_EXTS = (".tar.gz", ".tgz", ".tar.bz2", ".tbz2", ".tbz", ".tar.xz", ".txz", ".tar.zst", ".tzst", ".tar")
ONE_FILE_EXTS = (".gz", ".bz2", ".xz", ".zst")
ARCHIVE_EXTS = (*TAR_EXTS, ".zip", *ONE_FILE_EXTS)


def archive_ext(name: str) -> str:
    """The archive kind of a file's name (".tar.gz", ".zip", ".gz"…), or ""."""
    low = name.lower()
    return next((x for x in ARCHIVE_EXTS if low.endswith(x) and len(low) > len(x)), "")


def unpack_dir(dest: str) -> str:
    """Where an archive at `dest` is unpacked: beside it, its name without the extension
    (~/Downloads/app-1.2.tar.gz -> ~/Downloads/app-1.2)."""
    head, _, name = dest.rpartition("/")
    stem = name[:-len(archive_ext(name))] if archive_ext(name) else name + "-files"
    return f"{head}/{stem}" if head else stem


def run_dir_of(path: str) -> str:
    """The run that made a file of its artifacts (<run>/artifacts/...: its run.json), or "".
    Its [try] says which program to start, with what."""
    from pathlib import Path
    parts = Path(path).parts
    for i in range(len(parts) - 1, 0, -1):
        if parts[i] == "artifacts" and (Path(*parts[:i]) / "run.json").is_file():
            return str(Path(*parts[:i]))
    return ""


def repo_dir(git: str) -> str:
    """The folder a repository is cloned into, in the guest user's home: its name, as git
    clone would make it (`~/<name>`)."""
    tail = re.split(r"[/:]", git.rstrip("/"))[-1]
    if tail.endswith(".git"):
        tail = tail[:-4]
    name = re.sub(r"[^A-Za-z0-9._-]", "_", tail).lstrip(".-") or "project"
    return f"~/{name[:100]}"


def plan(body: dict) -> dict:
    """A start's checked plan, from POST /start's body (a path or an upload is the daemon's
    to resolve): {action, ...}."""
    action = str(body.get("action") or "")
    if action not in ACTIONS:
        raise LaunchError(f"action: {', '.join(ACTIONS)}")
    if action == "terminal":
        git = check_git(str(body.get("git") or ""))
        return {"action": action, "git": git, "ref": check_ref(str(body.get("ref") or "")), "dir": repo_dir(git)}
    if action == "browser":
        return {"action": action, "url": check_url(str(body.get("url") or ""))}
    given = [k for k in ("url", "path", "upload") if body.get(k)]
    if len(given) != 1:
        raise LaunchError("what to bring in: one of url, path or upload")
    src = given[0]
    if action == "map" and src != "path":
        raise LaunchError("map: a folder of this computer (path)")
    p: dict = {"action": action, "src": src}
    if src == "url":
        p["url"] = check_url(str(body["url"]))
        p["name"] = url_name(p["url"])
    elif src == "upload":
        if not UPLOAD_RE.match(str(body["upload"])):
            raise LaunchError("upload: an id from POST /uploads")
        p["upload"] = str(body["upload"])
    else:
        path = str(body["path"]).strip()
        if not path or "\x00" in path or "\n" in path:
            raise LaunchError("path: a file or folder of this computer")
        p["path"] = path
    if action == "map":
        p["writable"] = bool(body.get("writable"))
    return p


def finish(p: dict, name: str, is_dir: bool) -> dict:
    """The plan with what it brings in named, once the daemon knows (its file's name, whether
    it's a folder): where it goes in the guest, and what kind of installer it is."""
    p = dict(p)
    p["name"] = safe_name(name)
    p["is_dir"] = is_dir
    if p["action"] in ("install", "check", "openfile", "run") and is_dir:
        raise LaunchError(f"{p['action']}: a file, not a folder")
    if p["action"] == "map" and not is_dir:
        raise LaunchError("map: a folder, not a file")
    if p["action"] in ("install", "check"):
        ext = installer_ext(p["name"])
        if not ext:
            raise LaunchError(f"{p['name']} isn't an installer wjtest knows ({', '.join(sorted(INSTALLERS))})")
        if p["action"] == "check" and ext not in CHECKABLE:
            raise LaunchError(f"{ext} installers need someone at the screen: Install and hand over instead "
                              f"(checked without anyone: {', '.join(CHECKABLE)})")
        p["os"] = INSTALLERS[ext]
    if p["action"] == "run":
        ext = installer_ext(p["name"])
        if not ext and archive_ext(p["name"]) not in (*TAR_EXTS, ".zip"):
            raise LaunchError(f"{p['name']}: an installer ({', '.join(sorted(INSTALLERS))}) or an archive (.tar.gz, .zip…) to start")
        if ext and ext not in CHECKABLE:
            raise LaunchError(f"{ext} installers need someone at the screen: Install and hand over instead")
        if ext:
            p["os"] = INSTALLERS[ext]
    p["dir"] = f"~/{p['name']}" if is_dir else f"~/Downloads/{p['name']}"
    p["cwd"] = p["dir"] if is_dir else "~/Downloads"      # where its terminal opens: the folder it's in
    if p["action"] in ("copy", "openfile") and not is_dir and archive_ext(p["name"]):
        # An archive: unpacked once it's in, its terminal (or its desktop's file browser) there.
        p["unpack"] = unpack_dir(p["dir"])
        p["cwd"] = p["unpack"]
    return p


def fits(p: dict, os_: str, desktop: str, container: bool = False) -> str:
    """Why a machine can't take this start ("" when it can)."""
    a = p["action"]
    if container:
        return "" if a in CONTAINER_ACTIONS else "a container has no desktop to hand over"
    if p.get("os") and os_ != p["os"]:
        return f"{p.get('name', 'it')} is for {p['os']}"
    if a == "terminal" and os_ == "windows":
        return "Windows: opening a repository in a terminal works on Linux and macOS for now"
    if a == "map" and os_ != "linux":
        return "mapping a folder works on Linux machines (virtiofs); copy it instead"
    if p.get("unpack") and os_ == "windows" and archive_ext(p.get("name", "")) in ONE_FILE_EXTS:
        return f"unpacking a lone {archive_ext(p['name'])} file on Windows: zip and tar archives work"
    if a == "copy" and p.get("is_dir") and os_ == "windows":
        return "copying a folder into Windows comes later: a file works"
    if a == "run" and os_ == "windows" and archive_ext(p.get("name", "")) in TAR_EXTS:
        return "a tar archive on Windows: a .zip works"
    if a in ("browser", "install", "openfile", "check", "run") and desktop == "console" and os_ == "linux":
        return "no desktop (console only)"
    return ""


def open_argv(ref: str, p: dict, local_file: str = "", dest: str = "") -> list[str]:
    """The job that brings it in, once the VM runs: `wjtest open <ref> ...`. local_file: the
    file or folder on this computer (a path, an upload's spool file); dest: where it goes (a
    container's /work/…; else the plan's)."""
    a = p["action"]
    d = dest or p.get("dir", "")
    if a == "terminal":
        return ["open", ref, "--git", p["git"], "--dir", d] + (["--ref", p["ref"]] if p.get("ref") else [])
    if a == "browser":
        return ["open", ref, "--url", p["url"]]
    if a == "map":
        return ["open", ref, "--mount", "--dir", d, "--from", p["path"]] + ([] if p.get("writable") else ["--read-only"])
    argv = ["open", ref, "--file", local_file or p.get("url", ""), "--name", p["name"]] + (["--dir", dest] if dest else [])
    if a in ("install", "check", "run"):
        argv.append("--install")
    if a == "openfile":
        argv.append("--show")
    if p.get("unpack"):
        argv.append("--unpack")
    if a in ("check", "run"):
        argv.append("--check")
    if a == "run":
        argv.append("--hand-over")
        if p.get("run_dir"):
            argv += ["--try-from", p["run_dir"]]
    return argv


def describe(p: dict) -> str:
    a = p["action"]
    if a == "terminal":
        return f"clone {p['git']}" + (f" ({p['ref']})" if p.get("ref") else "")
    if a == "browser":
        return f"open {p['url']}"
    what = p.get("name") or p.get("url") or p.get("path") or "it"
    if p.get("unpack"):
        return f"unpack {what}"
    return {"install": f"install {what}", "copy": f"copy {what}", "openfile": f"open {what}",
            "map": f"map {p.get('path', what)}", "check": f"install and check {what}",
            "run": f"install and start {what}"}[a]


# ---- in the guest ----------------------------------------------------------------------------

def home_path(path: str) -> str:
    """A path for a POSIX shell: ~/… keeps the ~ unquoted (so it expands), the rest quoted."""
    if path == "~":
        return "~"
    if path.startswith("~/"):
        return "~/" + shlex.quote(path[2:])
    return shlex.quote(path)


INSTALL_GIT = (
    "if command -v git >/dev/null 2>&1; then exit 0; fi\n"
    "echo 'installing git'\n"
    "if command -v apt-get >/dev/null; then sudo -n env DEBIAN_FRONTEND=noninteractive apt-get install -y git"
    " || { sudo -n apt-get update && sudo -n env DEBIAN_FRONTEND=noninteractive apt-get install -y git; }\n"
    "elif command -v dnf >/dev/null; then sudo -n dnf install -y git\n"
    "elif command -v zypper >/dev/null; then sudo -n zypper --non-interactive install git\n"
    "elif command -v pacman >/dev/null; then sudo -n pacman -S --noconfirm git\n"
    "elif command -v apk >/dev/null; then sudo -n apk add git\n"
    "elif command -v brew >/dev/null; then brew install git\n"
    "else echo 'no git, and no package manager wjtest knows to install it with' >&2; exit 1; fi\n"
)


def clone_script(git: str, dest: str, ref: str = "") -> str:
    """Clones `git` into `dest` (~/name), at `ref` when given (a branch or tag; a commit:
    checked out after the clone)."""
    d = home_path(dest)
    lines = [f"if [ -e {d} ]; then echo {shlex.quote(dest + ' is there already: kept as it is')}; exit 0; fi",
             f"git clone --progress {shlex.quote(git)} {d}"]
    if ref:
        lines.append(f"git -C {d} checkout --quiet {shlex.quote(ref)} || "
                     f"{{ git -C {d} fetch --quiet origin {shlex.quote(ref)} && git -C {d} checkout --quiet FETCH_HEAD; }}")
    lines.append(f"echo; echo \"ready: $(cd {d} && pwd)\"; git -C {d} log -1 --format='at %h %s' 2>/dev/null || true")
    return "set -e\n" + "\n".join(lines) + "\n"


def fetch_script(url: str, dest: str) -> str:
    """Downloads `url` to `dest` in the guest (curl, else wget, else Python)."""
    d, u = home_path(dest), shlex.quote(url)
    return ("set -e\n"
            f'mkdir -p "$(dirname {d})"\n'
            f"echo {shlex.quote('downloading ' + url)}\n"
            f"if command -v curl >/dev/null; then curl -fL --retry 2 -o {d} {u}\n"
            f"elif command -v wget >/dev/null; then wget -q -O {d} {u}\n"
            f"else python3 -c 'import sys, urllib.request; urllib.request.urlretrieve(sys.argv[1], sys.argv[2])' {u} {d}; fi\n"
            f'echo "downloaded: $(cd "$(dirname {d})" && pwd)/$(basename {d}) ($(du -h {d} | cut -f1))"\n')


# Installing, by extension (Linux): what runs, without anyone at the screen; the output is
# the setup job's (the VM page's Output tab). An AppImage is made runnable (started after).
def install_script_linux(dest: str, name: str) -> str:
    d = home_path(dest)
    ext = installer_ext(name)
    if ext == ".deb":
        cmd = (f"sudo -n env DEBIAN_FRONTEND=noninteractive apt-get install -y {d} || "
               f"{{ sudo -n apt-get update && sudo -n env DEBIAN_FRONTEND=noninteractive apt-get install -y {d}; }}")
    elif ext == ".rpm":
        cmd = (f"if command -v dnf >/dev/null; then sudo -n dnf install -y {d}; "
               f"elif command -v zypper >/dev/null; then sudo -n zypper --non-interactive --no-gpg-checks install {d}; "
               f"else sudo -n rpm -i {d}; fi")
    elif ext == ".appimage":
        cmd = f"chmod +x {d} && echo 'ready to run: {name}'"
    elif ext in (".flatpak", ".flatpakref"):
        flag = "--from" if ext == ".flatpakref" else "--bundle"
        cmd = (f"command -v flatpak >/dev/null || {{ echo 'no flatpak here (install it, or pick another machine)' >&2; exit 1; }}\n"
               "flatpak remote-add --user --if-not-exists flathub https://dl.flathub.org/repo/flathub.flatpakrepo || true\n"
               f"flatpak install --user -y --noninteractive {flag} {d}")
    elif ext == ".snap":
        cmd = (f"command -v snap >/dev/null || {{ echo 'no snapd here (install it, or pick another machine)' >&2; exit 1; }}\n"
               f"sudo -n snap install --dangerous {d}")
    else:
        raise LaunchError(f"{name}: not a Linux installer")
    return "set -e\n" + f"echo {shlex.quote('installing ' + name)}\n" + cmd + "\n"


SESSION_FRESH = ('f=~/.cache/wjtest/session.env; [ -f "$f" ] && '
                 '[ "$(stat -c %Y "$f" 2>/dev/null || stat -f %m "$f")" -ge '
                 '"$(( $(date +%s) - $(cut -d. -f1 /proc/uptime 2>/dev/null || echo 999999) ))" ]')


def open_linux(target: str, what: str = "") -> str:
    """Opens a URL or a file with the desktop's own handler, in its session, detached. An
    AppImage is started itself."""
    q = shlex.quote(target) if URL_RE.match(target) else home_path(target)
    run = f"setsid {q} >/dev/null 2>&1 < /dev/null &" if target.lower().endswith(".appimage") else \
        f"setsid $opener {q} >/dev/null 2>&1 < /dev/null &"
    return (". ~/.cache/wjtest/session.env\n"
            "if command -v xdg-open >/dev/null; then opener=xdg-open\n"
            "elif command -v gio >/dev/null; then opener='gio open'\n"
            "else echo 'no xdg-open or gio here to open it with' >&2; exit 1; fi\n"
            f"{run}\n"
            f"echo {shlex.quote('opened ' + (what or target))}\n")


def open_url_linux(url: str) -> str:
    return open_linux(url)


def windows_path(dest: str) -> str:
    """~/Downloads/x on Windows: under tester's profile."""
    rest = dest[2:] if dest.startswith("~/") else dest
    return "C:\\Users\\tester\\" + rest.replace("/", "\\")


def open_windows_cmd(target: str, install: bool = False) -> str:
    """A batch file that opens a URL or a file with Windows' own handler (run on the desktop
    by wjtest-desktop.ps1); an .msi through msiexec, so its installer shows. % doubled: batch
    files expand it."""
    t = target.replace("%", "%%")
    if install and target.lower().endswith(".msi"):
        return f'@echo off\r\nstart "" msiexec /i "{t}"\r\n'
    return f'@echo off\r\nstart "" "{t}"\r\n'


def open_url_windows_cmd(url: str) -> str:
    return open_windows_cmd(url)


def mount_script(dest: str, writable: bool, tag: str = "wjtest") -> str:
    """Mounts the VM's shared folder (virtiofs, `tag`) at `dest`, owned as it is here."""
    d = home_path(dest)
    opts = "" if writable else "-o ro "
    return ("set -e\n"
            f"mkdir -p {d}\n"
            f"if mountpoint -q {d}; then echo {shlex.quote(dest + ' is mounted already')}; exit 0; fi\n"
            f"sudo -n mount -t virtiofs {opts}{tag} {d}\n"
            f'echo "mapped: $(cd {d} && pwd) ({"writable" if writable else "read-only"})"; ls {d} | head -20\n')


def unpack_script(archive: str, out: str) -> str:
    """Unpacks `archive` into the folder `out` (Linux, macOS, a container): with what's there
    (tar, unzip, bsdtar, Python; ditto on macOS). An archive of one folder: that folder is `out`,
    not a folder in it."""
    ext = archive_ext(archive)
    src, dst = home_path(archive), home_path(out)
    if ext == ".zip":
        how = ('if command -v unzip >/dev/null; then unzip -q -o "$src" -d "$tmp"\n'
               'elif command -v bsdtar >/dev/null; then bsdtar -xf "$src" -C "$tmp"\n'
               'elif command -v ditto >/dev/null; then ditto -x -k "$src" "$tmp"\n'
               'elif command -v python3 >/dev/null; then python3 -m zipfile -e "$src" "$tmp"\n'
               "else echo 'nothing here unpacks a zip (unzip, bsdtar or python3)' >&2; exit 1; fi")
    elif ext in TAR_EXTS:
        how = ('tar -xf "$src" -C "$tmp" 2>/dev/null || { command -v python3 >/dev/null && '
               'python3 -m tarfile -e "$src" "$tmp"; } || { echo "could not unpack it (tar)" >&2; exit 1; }')
    else:
        tool = {".gz": "gzip", ".bz2": "bzip2", ".xz": "xz", ".zst": "zstd"}[ext]
        name = shlex.quote(archive.rsplit("/", 1)[-1][:-len(ext)])
        how = f'{tool} -dc "$src" > "$tmp"/{name}'
    return ("set -e\n"
            f"src={src}\nout={dst}\ntmp=\"$out.wjtest-unpack\"\n"
            'rm -rf "$tmp" "$out"\nmkdir -p "$tmp"\n'
            f"{how}\n"
            # One folder at its top (app-1.2/…): that's the folder, not app-1.2/app-1.2/.
            'set -- "$tmp"/* "$tmp"/.[!.]*\n'
            'top=""; n=0; for x in "$@"; do [ -e "$x" ] || continue; n=$((n+1)); top="$x"; done\n'
            'if [ "$n" = 1 ] && [ -d "$top" ]; then mv "$top" "$out"; rmdir "$tmp"; else mv "$tmp" "$out"; fi\n'
            'echo "unpacked into $out:"\nls -la "$out" | head -40\n')


def unpack_ps(archive: str, out: str) -> str:
    """The same in Windows (PowerShell): zip and tar archives, with Expand-Archive or tar.exe."""
    src, dst = archive.replace("'", "''"), out.replace("'", "''")
    how = ("Expand-Archive -LiteralPath $src -DestinationPath $tmp -Force" if archive_ext(archive) == ".zip"
           else "tar.exe -xf $src -C $tmp; if ($LASTEXITCODE) { throw 'tar could not unpack it' }")
    return ("$ErrorActionPreference = 'Stop'\n$ProgressPreference = 'SilentlyContinue'\n"
            f"$src = '{src}'\n$out = '{dst}'\n$tmp = \"$out.wjtest-unpack\"\n"
            "foreach ($d in @($tmp, $out)) { if (Test-Path $d) { Remove-Item -Recurse -Force $d } }\n"
            "New-Item -ItemType Directory -Force $tmp | Out-Null\n"
            f"{how}\n"
            "$items = @(Get-ChildItem -Force $tmp)\n"
            "if ($items.Count -eq 1 -and $items[0].PSIsContainer) { Move-Item $items[0].FullName $out; Remove-Item $tmp }\n"
            "else { Move-Item $tmp $out }\n"
            "\"unpacked into ${out}:\"\nGet-ChildItem $out | Select-Object -First 40 | Format-Table -AutoSize | Out-String\n")


def terminal_command(cwd: str) -> str:
    """The remote command of a terminal that starts in `cwd` (a login shell there)."""
    d = home_path(cwd)
    return (f"cd {d} 2>/dev/null || echo {shlex.quote('(no ' + cwd + ' here: in the home folder)')}; "
            'exec "${SHELL:-/bin/sh}" -l')


# ---- containers: a shell container from a target's image, things under /work -------------

CONTAINER_WORK = "/work"


def container_dir(p: dict) -> str:
    """Where it goes in a container (an archive goes there too, unpacked beside it)."""
    if p["action"] == "terminal":
        return f"{CONTAINER_WORK}/{p['dir'][2:]}"
    return f"{CONTAINER_WORK}/{p['name']}"
