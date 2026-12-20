"""A repository's top folder, read without cloning it: what Start's Suggest from the repository
needs (recipes.detect: which build files are at the top, and the few it reads).

From wjtest's copy of the repository when it has one (a run cloned it: source.mirror_dir), with
no network at all; else the tip of the one branch, tag or commit, without history and without
file contents (git fetch --depth 1 --filter=blob:none), then only the files detect() reads. A
server that can't leave contents out sends that one snapshot whole, and it's said. Each step is
said (say()), and each git command gives up after TIMEOUT_S. Never the history, never submodules.
"""

from __future__ import annotations

import os
import subprocess
import tempfile
from pathlib import Path
from urllib.parse import urlparse

from .. import config
from . import source

TIMEOUT_S = 60
READ = ("CMakeLists.txt", "package.json", "Makefile", "makefile", "wjtest.toml",       # what detect() and suggest() read
        "build.gradle", "build.gradle.kts", "settings.gradle", "settings.gradle.kts")
WORKFLOWS = ".github/workflows"         # read too: Suggest from CI
MAX_WORKFLOWS = 8


class PeekError(Exception):
    """Why the top folder couldn't be read: said as it is."""


def host_of(url: str) -> str:
    return urlparse(url).hostname or ("this computer" if url.startswith("/") else "the server")


def _git(args: list[str], *, timeout: float, what: str, url: str) -> subprocess.CompletedProcess:
    # Never a password prompt (it would wait for ever): asked for one, it fails, and that's said.
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_ASKPASS": "", "SSH_ASKPASS": "",
           "GIT_SSH_COMMAND": "ssh -o BatchMode=yes"}
    try:
        return subprocess.run(["git", *args], capture_output=True, text=True, timeout=timeout, env=env)
    except subprocess.TimeoutExpired:
        raise PeekError(f"{host_of(url)} didn't answer in {int(timeout)} s ({what}): enter the command manually") from None


def _why(r: subprocess.CompletedProcess, url: str, ref: str) -> str:
    err = (r.stderr or "").strip()
    low = err.lower()
    if "could not read username" in low or "authentication failed" in low or "terminal prompts disabled" in low:
        return f"{host_of(url)} asks for a password for it: enter the command manually"
    if "couldn't find remote ref" in low or "not our ref" in low or "unadvertised object" in low:
        return f"{host_of(url)} has no {ref or 'default branch'} there"
    if "not found" in low or "does not appear to be a git repository" in low:
        return f"no repository at {url}"
    return err.splitlines()[-1] if err else f"git failed ({r.returncode})"


def _commit(gitdir: str, ref: str) -> str:
    """ref (or HEAD) in a repository wjtest has: its commit, "" when it hasn't got it."""
    for c in ([ref, f"refs/heads/{ref}", f"refs/tags/{ref}"] if ref else ["HEAD"]):
        r = subprocess.run(["git", "--git-dir", gitdir, "rev-parse", "--verify", "--quiet", f"{c}^{{commit}}"],
                           capture_output=True, text=True)
        if r.returncode == 0 and r.stdout.strip():
            return r.stdout.strip()
    return ""


def _write(gitdir: str, rev: str, dest: Path, url: str, say, timeout: float) -> None:
    """The top folder of rev into dest: an empty file or folder for each name, the contents of
    the ones detect() reads (a partial clone fetches each then, and only it)."""
    r = _git(["--git-dir", gitdir, "ls-tree", rev], timeout=timeout, what="listing its files", url=url)
    if r.returncode != 0:
        raise PeekError(_why(r, url, ""))
    dest.mkdir(parents=True, exist_ok=True)
    blobs = []
    for line in r.stdout.splitlines():
        meta, _, name = line.partition("\t")
        kind = (meta.split() + ["", ""])[1]
        if not name or "/" in name or name in (".", ".."):
            continue
        if kind == "tree":
            (dest / name).mkdir(exist_ok=True)
        else:
            (dest / name).touch()
            blobs.append(name)
    for name in [x for x in READ if x in blobs]:
        say(f"reading {name}")
        r = _git(["--git-dir", gitdir, "cat-file", "blob", f"{rev}:{name}"], timeout=timeout, what=f"reading {name}", url=url)
        if r.returncode == 0:
            (dest / name).write_text(r.stdout)
    if (dest / ".github").is_dir():
        r = _git(["--git-dir", gitdir, "ls-tree", "--name-only", f"{rev}:{WORKFLOWS}"], timeout=timeout,
                 what="listing its workflows", url=url)
        names = [n for n in r.stdout.splitlines() if n.endswith((".yml", ".yaml"))][:MAX_WORKFLOWS] if r.returncode == 0 else []
        if names:
            say(f"reading its CI workflows ({len(names)})")
            (dest / WORKFLOWS).mkdir(parents=True, exist_ok=True)
        for n in names:
            r = _git(["--git-dir", gitdir, "cat-file", "blob", f"{rev}:{WORKFLOWS}/{n}"], timeout=timeout,
                     what=f"reading {n}", url=url)
            if r.returncode == 0 and len(r.stdout) < 300_000:
                (dest / WORKFLOWS / n).write_text(r.stdout)


def top_folder(layout: config.Layout, url: str, ref: str, dest: Path, say=lambda s: None,
               timeout: float = TIMEOUT_S) -> str:
    """The top folder of url at ref (its default branch when "") into dest, as _write() has it.
    How it was had: cache (wjtest's copy, no network), partial (the names, then the files read)
    or snapshot (a server that sends the whole tip). PeekError says why not."""
    mirror = source.mirror_dir(layout, url)
    if (mirror / "HEAD").exists():
        commit = _commit(str(mirror), ref)
        if commit:
            say("reading wjtest's copy of it (from an earlier run)")
            _write(str(mirror), commit, dest, url, say, timeout)
            return "cache"
    with tempfile.TemporaryDirectory(prefix="wjtest-peek-") as tmp:
        gitdir = str(Path(tmp) / "repo.git")
        subprocess.run(["git", "init", "-q", "--bare", gitdir], check=True, capture_output=True)
        subprocess.run(["git", "--git-dir", gitdir, "remote", "add", "origin", url], check=True, capture_output=True)
        say(f"asking {host_of(url)} for {ref or 'its default branch'}'s files (not its history)")
        r = _git(["--git-dir", gitdir, "fetch", "-q", "--depth", "1", "--filter=blob:none", "--no-tags", "origin", ref or "HEAD"],
                 timeout=timeout, what="the list of its files", url=url)
        if r.returncode != 0:
            raise PeekError(_why(r, url, ref))
        how = "snapshot" if "filtering not recognized" in (r.stderr or "").lower() else "partial"
        if how == "snapshot":
            say(f"{host_of(url)} sent the whole snapshot (it can't leave file contents out)")
        _write(gitdir, "FETCH_HEAD", dest, url, say, timeout)
        return how
