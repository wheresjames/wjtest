"""Suggest from the repository (run/peek.py): a repository's top folder, read without its
history or a checkout; and a run's first clone saying how far it is (source.git_loud)."""

import asyncio
import io
import subprocess

import pytest

from test_daemon import client_for, daemon  # noqa: F401 (fixture)

from wjtest import config, ui
from wjtest.run import peek, recipes, source


def _git(*a, cwd=None):
    subprocess.run(["git", *a], cwd=cwd, check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path):
    """A repository with history, a sub-folder, a big file and a branch: served as a server with
    partial clones on (uploadpack.allowFilter, as GitHub's), at a file:// URL."""
    r = tmp_path / "proj"
    r.mkdir()
    _git("init", "-q", "-b", "main", cwd=r)
    for k, v in (("user.email", "t@t"), ("user.name", "t"), ("uploadpack.allowFilter", "true"),
                 ("uploadpack.allowAnySHA1InWant", "true")):
        _git("config", k, v, cwd=r)
    (r / "CMakeLists.txt").write_text("project(x)\nenable_testing()\n")
    (r / "big.bin").write_bytes(b"x" * 3_000_000)
    (r / "src").mkdir()
    (r / "src" / "a.c").write_text("int main(){}\n")
    _git("add", ".", cwd=r)
    _git("commit", "-q", "-m", "one", cwd=r)
    (r / "big.bin").write_bytes(b"y" * 3_000_000)                # history the suggestion never fetches
    _git("commit", "-q", "-am", "two", cwd=r)
    _git("checkout", "-q", "-b", "meson", cwd=r)
    (r / "CMakeLists.txt").unlink()
    (r / "meson.build").write_text("project('x')\n")
    _git("add", "-A", cwd=r)
    _git("commit", "-q", "-m", "meson", cwd=r)
    _git("checkout", "-q", "main", cwd=r)
    return f"file://{r}"


def test_the_top_folder_without_history_or_contents(repo, tmp_path):
    said = []
    how = peek.top_folder(config.Layout(), repo, "", tmp_path / "top", say=said.append)
    top = tmp_path / "top"
    assert how == "partial"
    assert sorted(p.name for p in top.iterdir()) == ["CMakeLists.txt", "big.bin", "src"]
    assert (top / "src").is_dir() and not any((top / "src").iterdir())             # names only
    assert (top / "big.bin").stat().st_size == 0                                   # its contents never came
    assert "enable_testing" in (top / "CMakeLists.txt").read_text()                # the one detect reads
    assert "ctest" in recipes.detect(top)["command"]
    assert said[0].startswith("asking ") and "not its history" in said[0] and said[-1] == "reading CMakeLists.txt"
    # Another branch, by name.
    peek.top_folder(config.Layout(), repo, "meson", tmp_path / "m")
    assert recipes.detect(tmp_path / "m")["why"] == "meson.build"


def test_what_cant_be_had_is_said(repo, tmp_path, monkeypatch):
    with pytest.raises(peek.PeekError, match="has no nope there"):
        peek.top_folder(config.Layout(), repo, "nope", tmp_path / "x")
    with pytest.raises(peek.PeekError, match="no repository at|does not appear"):
        peek.top_folder(config.Layout(), f"file://{tmp_path}/none", "", tmp_path / "y")
    real = subprocess.run

    def slow(argv, **k):
        if "fetch" in argv:
            raise subprocess.TimeoutExpired(argv, k.get("timeout"))
        return real(argv, **k)
    monkeypatch.setattr(peek.subprocess, "run", slow)
    with pytest.raises(peek.PeekError, match="didn't answer in 60 s"):
        peek.top_folder(config.Layout(), repo, "", tmp_path / "z")


def test_wjtests_own_copy_is_read_without_the_network(repo, tmp_path, monkeypatch):
    lo = config.Layout()
    m = source.mirror_dir(lo, repo)
    m.parent.mkdir(parents=True, exist_ok=True)
    _git("clone", "-q", "--mirror", repo, str(m))
    real = subprocess.run
    monkeypatch.setattr(peek.subprocess, "run", lambda argv, **k: (_ for _ in ()).throw(AssertionError("fetched"))
                        if "fetch" in argv else real(argv, **k))
    assert peek.top_folder(lo, repo, "meson", tmp_path / "c") == "cache"
    assert recipes.detect(tmp_path / "c")["why"] == "meson.build"


def test_suggest_from_the_repository_says_how_it_goes(daemon, repo):  # noqa: F811
    async def go():
        c, h = await client_for(daemon)
        try:
            rec = await (await c.post("/api/v1/runs/detect", json={"git": repo.removeprefix("file://")}, headers=h)).json()
            assert rec["state"] == "working" and rec["id"].startswith("dt-")
            for _ in range(200):
                rec = await (await c.get(f"/api/v1/runs/detect/{rec['id']}", headers=h)).json()
                if rec["state"] != "working":
                    break
                await asyncio.sleep(0.05)
            assert rec["state"] == "done" and rec["result"]["why"] == "CMakeLists.txt", rec
            r = await c.post("/api/v1/runs/detect", json={"git": repo, "ref": "--upload-pack=x"}, headers=h)
            assert r.status == 409
            assert (await c.get("/api/v1/runs/detect/dt-none", headers=h)).status == 404
        finally:
            await c.close()
    asyncio.run(go())


def test_suggest_from_a_folder_reads_it_where_it_is(daemon, tmp_path):  # noqa: F811
    folder = tmp_path / "proj"
    folder.mkdir()
    (folder / "meson.build").write_text("project('x', 'c')\n")

    async def go():
        c, h = await client_for(daemon)
        try:
            rec = await (await c.post("/api/v1/runs/detect", json={"source": str(folder)}, headers=h)).json()
            for _ in range(200):
                rec = await (await c.get(f"/api/v1/runs/detect/{rec['id']}", headers=h)).json()
                if rec["state"] != "working":
                    break
                await asyncio.sleep(0.05)
            assert rec["state"] == "done" and rec["how"] == "folder" and rec["result"]["why"] == "meson.build", rec
            r = await c.post("/api/v1/runs/detect", json={"source": str(tmp_path / "none")}, headers=h)
            assert r.status == 409
        finally:
            await c.close()
    asyncio.run(go())


def test_a_first_clone_says_how_far_it_is(monkeypatch):
    err = (b"Cloning into bare repository 'x'...\n"
           + b"".join(b"Receiving objects:  %d%% (%d/100), %d.00 MiB | 5.00 MiB/s\r" % (i, i, i * 2) for i in range(0, 101, 3))
           + b"Receiving objects: 100% (100/100), 200.00 MiB | 5.00 MiB/s, done.\n"
           + b"Resolving deltas:  50% (5/10)\rResolving deltas: 100% (10/10), done.\n"
           + b"remote: Counting objects:  50% (1/2)\r")

    class P:
        stderr = io.BufferedReader(io.BytesIO(err))

        def wait(self):
            return 0
    monkeypatch.setattr(source.subprocess, "Popen", lambda argv, **k: P())
    said = []
    monkeypatch.setattr(ui, "log", said.append)
    assert source.git_loud(["clone", "--mirror", "--progress", "--", "u", "m"], "cloning gimp") == 0
    got = [x for x in said if "receiving" in x]
    assert got[0] == "cloning gimp: receiving objects 0% · 0.00 MiB" and got[-1] == "cloning gimp: receiving objects 100% · 200.00 MiB"
    assert len(got) == 10                                         # every 10% or so (0, 12, 24 ... 96, 100), not every update
    assert [x for x in said if "resolving" in x] == ["cloning gimp: resolving deltas 50%", "cloning gimp: resolving deltas 100%"]
