"""A run's source: which files go in, what the record says about them,
and --git checkouts from a local mirror.

In a git repository the files are git's own list (tracked and untracked, not ignored), so
node_modules/, build/ and the like stay out and uncommitted changes go in. Elsewhere,
everything but a short default list. `.wjtest/` (results) never goes in.
"""

from __future__ import annotations

import hashlib
import io
import os
import re
import shutil
import subprocess
import sys
import tarfile
import time
from dataclasses import dataclass, field
from pathlib import Path

from .. import config, ui
from .reports import matches

DEFAULT_EXCLUDES = [".git/", "node_modules/", "build/", "build-*/", "target/", "__pycache__/", ".venv/",
                    "venv/", ".tox/", "dist/", ".cache/"]
ALWAYS = [".wjtest/"]
BIG = 500 * 1024 ** 2


def git(root: Path, *args: str, check: bool = False, binary: bool = False, timeout: float = 30):
    r = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=not binary, timeout=timeout)
    if check and r.returncode != 0:
        err = r.stderr if not binary else r.stderr.decode(errors="replace")
        ui.die(f"git {' '.join(args)}: {err.strip()}")
    return r


def repo_root(path: Path) -> Path | None:
    try:
        r = git(path, "rev-parse", "--show-toplevel", timeout=5)
    except (OSError, subprocess.SubprocessError):
        return None
    return Path(r.stdout.strip()) if r.returncode == 0 and r.stdout.strip() else None


@dataclass
class Source:
    kind: str                    # dir | git | none
    root: Path | None            # where its files are on this machine (a checkout for git)
    name: str
    url: str = ""
    ref: str = ""
    excludes: list[str] = field(default_factory=list)
    git_root: Path | None = None
    info: dict = field(default_factory=dict)
    _files: list[str] | None = None

    def record(self) -> dict:
        return {"kind": self.kind, "name": self.name, "path": str(self.root) if self.kind == "dir" else None,
                "url": self.url or None, **self.info}

    def files(self) -> list[str]:
        """The relative paths that go in (files and links, '/'-separated)."""
        if self._files is not None:
            return self._files
        if self.root is None:
            self._files = []
            return self._files
        exc = ALWAYS + self.excludes
        if self.git_root:
            r = git(self.root, "ls-files", "-co", "--exclude-standard", "-z", check=True, binary=True)
            names = [n.decode(errors="surrogateescape") for n in r.stdout.split(b"\0") if n]
            if self.root.resolve() != self.git_root.resolve():
                pass  # ls-files run in a subdirectory lists paths relative to it already
            out = [n for n in names if not matches(n, exc) and os.path.lexists(self.root / n)]
            # Submodules are listed as directories: their files, from their own repositories, and
            # theirs in turn (a submodule's own submodules: glslViewer's vera has GLFW).
            # One not checked out (TIC-80's quickjs skips its test262) lists itself, as "./":
            # nothing of it goes in.
            todo, seen = list(out), set()
            while todo:
                n = todo.pop()
                p = self.root / n
                if p.is_dir() and not p.is_symlink():
                    out.remove(n)
                    if p.resolve() in seen:
                        continue
                    seen.add(p.resolve())
                    sub = git(p, "ls-files", "-co", "--exclude-standard", "-z", binary=True)
                    found = [f"{n.rstrip('/')}/{x.decode(errors='surrogateescape')}" for x in sub.stdout.split(b"\0")
                             if x and x not in (b"./", b".")]
                    out += found
                    todo += found
        else:
            exc = exc + DEFAULT_EXCLUDES
            out = []
            for dirpath, dirs, fnames in os.walk(self.root):
                rel_dir = os.path.relpath(dirpath, self.root)
                rel_dir = "" if rel_dir == "." else rel_dir.replace(os.sep, "/") + "/"
                dirs[:] = [d for d in dirs if not matches(rel_dir + d + "/", exc)]
                for f in fnames:
                    rel = rel_dir + f
                    if not matches(rel, exc):
                        out.append(rel)
        self._files = sorted(set(out))
        return self._files

    def size(self) -> int:
        total = 0
        for rel in self.files():
            try:
                total += (self.root / rel).lstat().st_size
            except OSError:
                pass
        return total

    def biggest(self, n: int = 5) -> list[tuple[str, int]]:
        """The largest top-level directories (and files) of what goes in."""
        sizes: dict[str, int] = {}
        for rel in self.files():
            top = rel.split("/", 1)[0] + ("/" if "/" in rel else "")
            try:
                sizes[top] = sizes.get(top, 0) + (self.root / rel).lstat().st_size
            except OSError:
                pass
        return sorted(sizes.items(), key=lambda kv: -kv[1])[:n]

    def check_size(self, yes: bool) -> None:
        size = self.size()
        if size <= BIG:
            return
        what = ", ".join(f"{k} {v / 1024 ** 2:.0f} MB" for k, v in self.biggest())
        msg = f"{self.name}: {size / 1024 ** 2:.0f} MB of source to copy in (largest: {what})"
        if yes:
            ui.warn(msg)
            return
        if not sys.stdin.isatty():
            ui.die(msg + "; --exclude what isn't needed, or --yes to copy it anyway")
        if input(msg + ". Copy it anyway? [y/N] ").strip().lower() not in ("y", "yes"):
            ui.die("stopped: --exclude what isn't needed (wjtest run --exclude 'data/')")

    def tar(self, arcroot: str, uid: int | None = None, gid: int | None = None) -> bytes:
        """The files as an uncompressed tar, under arcroot/, times kept (make then rebuilds
        only what changed), owned by uid:gid when given."""
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w", format=tarfile.PAX_FORMAT) as t:
            dirs = {arcroot}
            d = tarfile.TarInfo(arcroot)
            d.type, d.mode, d.mtime = tarfile.DIRTYPE, 0o755, int(time.time())
            if uid is not None:
                d.uid, d.gid = uid, gid or 0
            t.addfile(d)
            for rel in self.files():
                p = self.root / rel
                parts = rel.split("/")[:-1]
                for i in range(len(parts)):
                    sub = arcroot + "/" + "/".join(parts[:i + 1])
                    if sub not in dirs:
                        dirs.add(sub)
                        x = tarfile.TarInfo(sub)
                        x.type, x.mode, x.mtime = tarfile.DIRTYPE, 0o755, int(time.time())
                        if uid is not None:
                            x.uid, x.gid = uid, gid or 0
                        t.addfile(x)
                try:
                    info = t.gettarinfo(str(p), arcname=f"{arcroot}/{rel}")
                except OSError:
                    continue
                if uid is not None:
                    info.uid, info.gid, info.uname, info.gname = uid, gid or 0, "", ""
                if info.isreg():
                    with open(p, "rb") as f:
                        t.addfile(info, f)
                elif info.issym() or info.isdir():
                    t.addfile(info)
        return buf.getvalue()


def describe_git(root: Path) -> dict:
    """The commit, the branch and whether the tree differs from it (a hash of the diff)."""
    info: dict = {}
    r = git(root, "rev-parse", "HEAD", timeout=10)
    if r.returncode != 0:
        return info
    info["commit"] = r.stdout.strip()[:12]
    b = git(root, "rev-parse", "--abbrev-ref", "HEAD", timeout=10).stdout.strip()
    if b and b != "HEAD":
        info["branch"] = b
    diff = git(root, "diff", "HEAD", binary=True, timeout=30).stdout
    untracked = git(root, "ls-files", "-o", "--exclude-standard", binary=True, timeout=30).stdout
    if diff or untracked:
        info["dirty"] = "sha256:" + hashlib.sha256(diff + b"\0" + untracked).hexdigest()[:16]
    return info


def from_dir(path: Path, excludes: list[str]) -> Source:
    path = path.resolve()
    if not path.is_dir():
        ui.die(f"{path}: not a directory")
    top = repo_root(path)
    src = Source("dir", path, path.name, excludes=list(excludes), git_root=top)
    if top:
        src.info = describe_git(path)
    return src


def none() -> Source:
    return Source("none", None, "command")


# ---- --git: a mirror per URL, a checkout per run -------------------------------------------

def repo_name(url: str) -> str:
    name = re.split(r"[/:]", url.rstrip("/"))[-1]
    return re.sub(r"\.git$", "", name) or "repo"


def mirror_dir(layout: config.Layout, url: str) -> Path:
    """$WJTEST_HOME/src/<host>/<path>.git"""
    m = re.match(r"^(?:\w+://)?(?:[^@/]+@)?([^/:]+)[:/](.+?)(?:\.git)?/?$", url)
    host, path = (m.group(1), m.group(2)) if m else ("local", repo_name(url))
    safe = re.sub(r"[^A-Za-z0-9._/-]+", "_", f"{host}/{path}").replace("..", "_")
    return layout.root / "src" / f"{safe}.git"


GIT_PHASES = re.compile(r"^(?:remote: )?(Receiving objects|Resolving deltas|Updating files):\s+(\d+)%(.*)$")


def git_loud(args: list[str], what: str) -> int:
    """git clone or fetch with its progress as lines of the log (each phase every 10%, with how
    much has come: "cloning gimp: receiving objects 43% · 210.00 MiB"), not as a terminal's
    redrawn line; the rest of what it says as it says it. Its exit code."""
    from .. import progress
    p = subprocess.Popen(["git", *args], stderr=subprocess.PIPE)
    last: dict[str, int] = {}
    buf = b""

    def line(text: str) -> None:
        m = GIT_PHASES.match(text)
        if not m:
            if text.strip() and not text.startswith("remote: ") and "%" not in text:
                print(text, file=sys.stderr, flush=True)
            return
        phase, pct = m.group(1).lower(), int(m.group(2))
        if pct < last.get(phase, -10) + 10 and pct != 100 or last.get(phase) == 100:
            return
        last[phase] = pct
        size = re.search(r",\s*([\d.]+ [KMG]iB)", m.group(3))
        ui.log(f"{what}: {phase} {pct}%" + (f" · {size.group(1)}" if size else ""))
        if phase == "receiving objects":
            progress.report(None, f"{what}: {pct}%")
    while True:
        chunk = p.stderr.read1(4096) if hasattr(p.stderr, "read1") else p.stderr.read(4096)
        if not chunk:
            break
        buf += chunk
        *done, buf = re.split(rb"[\r\n]", buf)
        for x in done:
            line(x.decode(errors="replace"))
    if buf:
        line(buf.decode(errors="replace"))
    return p.wait()


def from_git(layout: config.Layout, spec: str, work: Path, excludes: list[str], *, submodules: bool = True,
             lfs: bool = False) -> Source:
    """URL#REF cloned (through the mirror) into work/<name>; the checkout is the source."""
    url, _, ref = spec.partition("#")
    if url.startswith("-") or ref.startswith("-"):
        ui.die(f"{spec}: not a repository and a branch, tag or commit")      # git would take it as an option
    mirror = mirror_dir(layout, url)
    if (mirror / "HEAD").exists():
        ui.log(f"fetching {url}")
        if git_loud(["--git-dir", str(mirror), "fetch", "--progress", "--prune", "--tags", "origin"], f"fetching {repo_name(url)}") != 0:
            ui.warn(f"fetching {url} failed; using what the mirror has")
    else:
        ui.log(f"cloning {url}")
        mirror.parent.mkdir(parents=True, exist_ok=True)
        if git_loud(["clone", "--mirror", "--progress", "--", url, str(mirror)], f"cloning {repo_name(url)}") != 0:
            shutil.rmtree(mirror, ignore_errors=True)
            ui.die(f"could not clone {url}")
    name = repo_name(url)
    dest = work / name
    if dest.exists():
        shutil.rmtree(dest)
    work.mkdir(parents=True, exist_ok=True)
    if subprocess.run(["git", "clone", "-q", "--shared", "--no-checkout", str(mirror), str(dest)]).returncode != 0:
        ui.die(f"could not check out {url}")
    subprocess.run(["git", "-C", str(dest), "remote", "set-url", "origin", url], capture_output=True)
    target = ref or "HEAD"
    if subprocess.run(["git", "-C", str(dest), "checkout", "-q", "--detach", target]).returncode != 0:
        # A branch name: the mirror has it as refs/heads/<ref>, the clone as origin/<ref>.
        if subprocess.run(["git", "-C", str(dest), "checkout", "-q", "--detach", f"origin/{target}"]).returncode != 0:
            ui.die(f"{url} has no {target}")
    if submodules and (dest / ".gitmodules").exists():
        ui.log("submodules")
        subprocess.run(["git", "-C", str(dest), "submodule", "update", "--init", "--recursive", "-q"])
    if lfs:
        # Large files (lfs = true): from the repository itself, which the mirror doesn't keep.
        ui.log("large files (git lfs)")
        if subprocess.run(["git", "lfs", "version"], capture_output=True).returncode != 0:
            ui.die("lfs = true: git lfs isn't installed on this computer (apt install git-lfs, brew install git-lfs)")
        if subprocess.run(["git", "-C", str(dest), "lfs", "pull", url]).returncode != 0:
            ui.die(f"git lfs pull from {repo_name(url)} failed (above)")
    src = Source("git", dest, name, url=url, ref=ref, excludes=list(excludes), git_root=dest)
    info = describe_git(dest)
    info.pop("dirty", None)
    info.pop("branch", None)
    if ref:
        info["ref"] = ref
    src.info = info
    return src
