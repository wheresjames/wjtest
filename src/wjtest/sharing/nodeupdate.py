"""Updating a node's wjtest from another computer (docs/sharing.md, Updating a node).

The sender packs its own wjtest package (the `wjtest` directory it runs from, without
compiled files) and its PROJECT.txt into a tar.gz, and its daemon posts it to the node's
POST /daemon/update (the node's admins only; [node] updates = "off" refuses). The node:

1. stages it beside its own package (`.wjtest-new-<id>` in the same directory, so the switch
   is a rename), refusing anything but files and folders under `wjtest/`;
2. checks that the staged code imports (wjtest, its CLI and its daemon) with its own Python, in
   a process of its own: a missing dependency stops it here, the running code untouched;
3. switches when nothing runs (no jobs, no leases; or at once, asked to): its package becomes
   `.wjtest-old-<id>`, the staged one takes its place, the checkout's PROJECT.txt (an
   editable install reads that one) is replaced, and the daemon starts again in the same
   process, as POST /daemon/restart does;
4. a watchdog (a small script of its own, started before the switch) waits for the new daemon
   to say it's up; if it doesn't within WATCH_S, it puts the old package back, and the
   service manager's next start runs the old code.

An install works the same whether it's an editable checkout (src/wjtest) or a package in
site-packages: what's replaced is the directory wjtest is imported from. New dependencies
aren't installed: the import check names what's missing.
"""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import secrets
import shutil
import subprocess
import sys
import tarfile
import time
from pathlib import Path

from .. import PACKAGE_DIR, __version__

MANIFEST = "wjtest-update.json"
LIMIT = 300 << 20                     # bytes: the package is a few MB
WATCH_S = 120                         # how long the new daemon has to come up


class UpdateError(Exception):
    pass


def package_dir() -> Path:
    """The wjtest package this process runs from (tests point it elsewhere)."""
    return PACKAGE_DIR


def project_text(pkg: Path | None = None) -> str:
    """The PROJECT.txt this install reads: the checkout's, else the package's copy."""
    pkg = pkg or package_dir()
    for f in (pkg.parent.parent / "PROJECT.txt", pkg / "PROJECT.txt"):
        if f.is_file():
            return f.read_text(encoding="utf-8")
    return f"version  {__version__}\n"


def _skip(ti: tarfile.TarInfo) -> tarfile.TarInfo | None:
    parts = ti.name.split("/")
    if "__pycache__" in parts or ti.name.endswith((".pyc", ".pyo")):
        return None
    if not (ti.isfile() or ti.isdir()):
        return None                    # a link or a device: not part of an update
    ti.uid = ti.gid = 0
    ti.uname = ti.gname = ""
    return ti


def _files(pkg: Path) -> list[Path]:
    """The package's files an update carries (as _skip keeps them), in a fixed order; not its
    PROJECT.txt copy (code_id takes the PROJECT.txt the install reads)."""
    out = []
    for f in sorted(pkg.rglob("*")):
        rel = f.relative_to(pkg).parts
        if ("__pycache__" in rel or f.suffix in (".pyc", ".pyo") or f.is_symlink() or not f.is_file()
                or rel == ("PROJECT.txt",)):
            continue
        out.append(f)
    return out


_code_cache: dict[str, tuple[tuple, str]] = {}


def code_id(pkg: Path | None = None) -> str:
    """The code on disk, as 12 hex digits: a sha256 of the files an update carries (their paths
    and contents) and the PROJECT.txt it carries. Two installs with the same one have the same
    code, whatever their version says. Hashed again when a file's path, size or time changes."""
    pkg = pkg or package_dir()
    files = _files(pkg)
    project = project_text(pkg).encode()
    stamp = tuple((str(f), st.st_size, st.st_mtime_ns) for f in files for st in [f.stat()]) + (project,)
    hit = _code_cache.get(str(pkg))
    if hit and hit[0] == stamp:
        return hit[1]
    h = hashlib.sha256()
    for f in files:
        h.update(f.relative_to(pkg).as_posix().encode() + b"\0" + f.read_bytes() + b"\0")
    h.update(b"PROJECT.txt\0" + project)
    out = h.hexdigest()[:12]
    _code_cache[str(pkg)] = (stamp, out)
    return out


def build(pkg: Path | None = None, sender: str = "") -> bytes:
    """This install's package and its PROJECT.txt, as an update for a node: a tar.gz."""
    pkg = pkg or package_dir()
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as t:
        t.add(str(pkg), arcname="wjtest", filter=_skip)
        now = int(time.time())
        extra = {"wjtest/PROJECT.txt": project_text(pkg).encode(),
                 MANIFEST: json.dumps({"version": __version__, "code": code_id(pkg), "from": sender, "time": now}).encode()}
        for name, data in extra.items():
            ti = tarfile.TarInfo(name)
            ti.size, ti.mtime, ti.mode = len(data), now, 0o644
            t.addfile(ti, io.BytesIO(data))
    return buf.getvalue()


def updates_dir(layout) -> Path:
    return layout.state / "updates"


def _check_members(members: list[tarfile.TarInfo]) -> None:
    for m in members:
        n = m.name
        if n == MANIFEST:
            continue
        if n.startswith("/") or ".." in n.split("/") or not (n == "wjtest" or n.startswith("wjtest/")):
            raise UpdateError(f"not a wjtest update: {n}")
        if not (m.isfile() or m.isdir()):
            raise UpdateError(f"not a file or a folder: {n}")


def brew_refusal(pkg: Path | None = None) -> str | None:
    """Why this install isn't updated from another computer: it's Homebrew's, which `brew
    upgrade` and `brew reinstall` would put back, and whose record of the version would be
    wrong. None when it can be."""
    from ..host import hostos
    if hostos.brew_wjtest(pkg or package_dir()):
        return ("wjtest is installed with Homebrew here: update it on this computer with "
                "`brew upgrade wjtest`, then restart wjtestd on it (on a node: sudo launchctl kickstart -k "
                "gui/$(id -u wjtest)/com.wjtest.wjtestd; otherwise wjtest service install)")
    return None


def stage(layout, payload: Path, pkg: Path | None = None) -> dict:
    """The update in `payload` staged beside the package and checked: its record (pending)."""
    pkg = pkg or package_dir()
    why = brew_refusal(pkg)
    if why:
        raise UpdateError(why)
    parent = pkg.parent
    if not (os.access(parent, os.W_OK) and os.access(pkg, os.W_OK)):
        raise UpdateError(f"wjtest is installed where this node's user can't change it ({pkg}): install it "
                          "where that user owns it (docs/macos-node.md), or update it there by hand "
                          "(with Homebrew: brew upgrade wjtest)")
    uid = time.strftime("%Y%m%d-%H%M%S") + "-" + secrets.token_hex(3)
    staged = parent / f".wjtest-new-{uid}"
    work = updates_dir(layout) / uid
    work.mkdir(parents=True)
    try:
        with tarfile.open(payload, "r:gz") as t:
            members = t.getmembers()
            _check_members(members)
            try:
                manifest = json.loads(t.extractfile(MANIFEST).read())
            except (KeyError, AttributeError, ValueError):
                raise UpdateError("not a wjtest update: no manifest") from None
            staged.mkdir()
            for m in members:
                if m.name == MANIFEST:
                    continue
                rel = m.name[len("wjtest"):].lstrip("/")
                dest = staged / rel
                if m.isdir():
                    dest.mkdir(parents=True, exist_ok=True)
                    continue
                dest.parent.mkdir(parents=True, exist_ok=True)
                with t.extractfile(m) as src, open(dest, "wb") as out:
                    shutil.copyfileobj(src, out)
                os.chmod(dest, (m.mode & 0o755) | 0o644)
        # A checkout shared through its group (another user of it syncs into it, as a developer's
        # does): the new code its group's and writable by it, as what it replaces allowed.
        share = os.stat(parent)
        if share.st_mode & 0o020 and hasattr(os, "chown"):      # not Windows (ACLs; no groups' bits)
            for q in [staged, *staged.rglob("*")]:
                with contextlib.suppress(OSError):
                    os.chown(q, -1, share.st_gid)
                    os.chmod(q, (q.stat().st_mode | (0o070 if q.is_dir() else 0o060)) & 0o7777)
        # The staged code, imported as `wjtest` by a Python of its own.
        probe = work / "py"
        probe.mkdir()
        if sys.platform == "win32":
            shutil.copytree(staged, probe / "wjtest")          # symlinks need a privilege there
        else:
            (probe / "wjtest").symlink_to(staged, target_is_directory=True)
        r = subprocess.run([sys.executable, "-c", "import sys; sys.path.insert(0, sys.argv[1]); "
                            "import wjtest, wjtest.cli.dispatch, wjtest.daemon.server", str(probe)],
                           capture_output=True, text=True, timeout=120, cwd=str(work),
                           env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"})   # the staged tree as sent
        if r.returncode != 0:
            tail = (r.stderr or r.stdout).strip().splitlines()[-1:] or ["(no output)"]
            raise UpdateError(f"the new code doesn't start here: {tail[0][-300:]}")
    except tarfile.TarError as e:
        shutil.rmtree(staged, ignore_errors=True)
        shutil.rmtree(work, ignore_errors=True)
        raise UpdateError(f"not a wjtest update: {e}") from None
    except BaseException:
        shutil.rmtree(staged, ignore_errors=True)
        shutil.rmtree(work, ignore_errors=True)
        raise
    checkout = pkg.parent.parent / "PROJECT.txt"
    rec = {"id": uid, "pkg": str(pkg), "staged": str(staged), "old": str(parent / f".wjtest-old-{uid}"),
           "from": __version__, "to": str(manifest.get("version") or "?"), "code": str(manifest.get("code") or ""), "sender": str(manifest.get("from") or ""),
           "project": str(checkout) if checkout.is_file() else "", "staged_at": time.time()}
    (work / "update.json").write_text(json.dumps(rec, indent=2) + "\n")
    return rec


def discard(layout, rec: dict) -> None:
    """A staged update not used (another came, or it was cancelled)."""
    shutil.rmtree(rec["staged"], ignore_errors=True)
    shutil.rmtree(updates_dir(layout) / rec["id"], ignore_errors=True)


# The watchdog: a script of its own (no wjtest imports, which are what's being replaced).
WATCH = r'''import json, os, shutil, sys, time
d = sys.argv[1]
rec = json.load(open(os.path.join(d, "update.json")))
end = time.time() + float(sys.argv[2])
while time.time() < end:
    if os.path.exists(os.path.join(d, "up")):
        sys.exit(0)
    time.sleep(1)
# The new daemon didn't come up: the old code back (the service manager starts it again).
pkg, old = rec["pkg"], rec["old"]
if os.path.isdir(old):
    os.rename(pkg, os.path.join(os.path.dirname(pkg), ".wjtest-failed-" + rec["id"]))
    os.rename(old, pkg)
    saved = os.path.join(d, "PROJECT.txt.old")
    if rec.get("project") and os.path.exists(saved):
        shutil.copyfile(saved, rec["project"])
open(os.path.join(d, "rolledback"), "w").write(str(time.time()))
'''


def switch(layout, rec: dict, watch_s: float = WATCH_S) -> None:
    """The staged package in place of the running one (the daemon starts again right after),
    with the watchdog started first."""
    work = updates_dir(layout) / rec["id"]
    (work / "watch.py").write_text(WATCH)
    if rec.get("project"):
        shutil.copyfile(rec["project"], work / "PROJECT.txt.old")
    os.rename(rec["pkg"], rec["old"])
    os.rename(rec["staged"], rec["pkg"])
    if rec.get("project"):
        shutil.copyfile(Path(rec["pkg"]) / "PROJECT.txt", rec["project"])
    (work / "switched").write_text(str(time.time()))
    from ..host import hostos
    hostos.popen_detached([sys.executable, str(work / "watch.py"), str(work), str(watch_s)], daemon=True,
                          stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def started(layout) -> list[dict]:
    """At the daemon's start: an update switched to and not yet confirmed is confirmed (the
    watchdog stops), and its old package removed. The updates confirmed now."""
    out = []
    base = updates_dir(layout)
    if not base.is_dir():
        return out
    for work in sorted(base.iterdir()):
        f = work / "update.json"
        if not f.is_file():
            continue
        if (work / "switched").exists() and not (work / "up").exists() and not (work / "rolledback").exists():
            (work / "up").write_text(str(time.time()))
            try:
                rec = json.loads(f.read_text())
            except ValueError:
                continue
            shutil.rmtree(rec.get("old", ""), ignore_errors=True)
            if rec.get("old") and Path(rec["old"]).exists():
                rec["left"] = rec["old"]               # not this user's to remove: said in the log
            out.append(rec)
        elif time.time() - work.stat().st_mtime > 14 * 86400:
            shutil.rmtree(work, ignore_errors=True)        # an old record
    return out


def last(layout) -> dict | None:
    """The newest update record, with how it ended (up, rolled back, staged)."""
    base = updates_dir(layout)
    if not base.is_dir():
        return None
    for work in sorted(base.iterdir(), reverse=True):
        f = work / "update.json"
        if f.is_file():
            try:
                rec = json.loads(f.read_text())
            except ValueError:
                continue
            rec["state"] = ("rolled back" if (work / "rolledback").exists() else "up" if (work / "up").exists()
                            else "switching" if (work / "switched").exists() else "staged")
            return rec
    return None
