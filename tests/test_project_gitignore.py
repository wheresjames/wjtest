"""[project] gitignore = true: what git ignores is left out when the source is copied into a VM
(deploy, check: rsync; Windows: a tar), as git reads it."""

import shutil
import subprocess
import tarfile

import pytest

from wjtest.cli import guestcmds
from wjtest import ui
from wjtest.project import Project
from wjtest.providers import windows

pytestmark = pytest.mark.skipif(not shutil.which("git"), reason="no git")


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "proj"
    (root / "src").mkdir(parents=True)
    (root / "build" / "deep").mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    (root / ".gitignore").write_text("build/\n*.log\n!keep.log\nsecret*.txt\n")
    (root / "src" / ".gitignore").write_text("gen.c\n")
    for f, text in {"src/a.c": "a", "src/gen.c": "generated", "build/deep/o.o": "obj", "run.log": "log",
                    "keep.log": "kept", "secret[1].txt": "s", "tracked.log": "tracked", "notes.txt": "n"}.items():
        (root / f).write_text(text)
    # Tracked before the pattern matched it: git keeps it, and so does the copy.
    subprocess.run(["git", "-C", str(root), "add", "-f", "tracked.log", "src/a.c"], check=True)
    return root


def project(root, on=True, **more):
    return Project(root, {"project": {"gitignore": on, **more}})


def test_off_by_default_and_on_it_lists_what_git_ignores(repo):
    assert Project(repo, {"project": {}}).git_ignored() == []
    assert project(repo, on=False).git_ignored() == []
    assert sorted(project(repo).git_ignored()) == [".git/", "build/", "run.log", "secret[1].txt", "src/gen.c"]


def test_outside_a_repository_it_says_so_and_leaves_out_nothing(tmp_path, monkeypatch):
    said = []
    monkeypatch.setattr(ui, "warn", said.append)
    assert project(tmp_path).git_ignored() == []
    assert said and "isn't in a git repository" in said[0]


@pytest.mark.skipif(not shutil.which("rsync"), reason="no rsync")
def test_rsync_leaves_out_what_git_ignores_and_keeps_it_in_the_copy(repo, tmp_path):
    dest = tmp_path / "copy"
    (dest / "build").mkdir(parents=True)
    (dest / "build" / "theirs.o").write_text("built in the guest")     # an ignored path there stays
    (dest / "gone.txt").write_text("removed here")                       # --delete still deletes
    p = project(repo, exclude=["/notes.txt"])
    args = guestcmds.rsync_excludes(p)
    subprocess.run(["rsync", "-a", "--delete", *args, f"{repo}/", f"{dest}/"], check=True)
    got = sorted(str(x.relative_to(dest)) for x in dest.rglob("*") if x.is_file())
    assert got == [".gitignore", "build/theirs.o", "keep.log", "src/.gitignore", "src/a.c", "tracked.log"]


def test_a_path_with_wildcard_characters_matches_only_itself():
    assert guestcmds.rsync_literal("a/b.txt") == "a/b.txt"
    assert guestcmds.rsync_literal("secret[1].txt") == "secret\\[1].txt"
    assert guestcmds.rsync_literal("x*\\y") == "x\\*\\\\y"


def test_windows_tar_leaves_it_out_too(repo, tmp_path):
    p = project(repo)
    tgz = tmp_path / "src.tgz"
    with tarfile.open(tgz, "w:gz") as t:
        t.add(repo, arcname=".", filter=windows.tar_filter(p.exclude, p.git_ignored()))
    with tarfile.open(tgz) as t:
        names = sorted(n.removeprefix("./") for n in t.getnames() if t.getmember(n).isfile())
    assert names == [".gitignore", "keep.log", "notes.txt", "src/.gitignore", "src/a.c", "tracked.log"]
