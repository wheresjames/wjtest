"""conda-forge through the pinned micromamba (condaforge.py): environments' packages on a host."""

import hashlib
import io
from pathlib import Path

import pytest

from wjtest import condaforge, config, toolsets
from wjtest.host import hostos


def test_each_host_family_has_its_platforms():
    assert condaforge.platform("conda-linux", "amd64") == "linux-64"
    assert condaforge.platform("conda-macos", "arm64") == "osx-arm64"
    assert set(condaforge.CHECKED) == set(toolsets.CONDA)
    with pytest.raises(ValueError, match="no platform"):
        condaforge.platform("conda-windows", "arm64")


def _linux(monkeypatch):
    monkeypatch.setattr(hostos, "WINDOWS", False)
    monkeypatch.setattr(hostos, "MACOS", False)


def test_micromamba_is_the_pinned_download_checked(tmp_path, monkeypatch):
    _linux(monkeypatch)
    t = toolsets.catalog()["micromamba"]
    blob = b"micromamba"
    monkeypatch.setitem(t["sha256"], "amd64", hashlib.sha256(blob).hexdigest())
    asked = []
    monkeypatch.setattr(condaforge.urllib.request, "urlopen", lambda url, timeout: asked.append(url) or io.BytesIO(blob))
    layout = config.Layout(tmp_path)
    f = condaforge.micromamba(layout, "amd64")
    assert f.read_bytes() == blob and f.stat().st_mode & 0o111 and f.name == "micromamba"
    assert f.parent.parent == layout.downloads
    assert asked == [t["url"].format(version=t["version"], arch="64")]
    assert condaforge.micromamba(layout, "amd64") == f and len(asked) == 1        # kept


def test_a_download_that_doesnt_match_its_sha256_is_refused(tmp_path, monkeypatch):
    _linux(monkeypatch)
    monkeypatch.setattr(condaforge.urllib.request, "urlopen", lambda url, timeout: io.BytesIO(b"something else"))
    layout = config.Layout(tmp_path)
    with pytest.raises(RuntimeError, match="sha256"):
        condaforge.micromamba(layout, "amd64")
    assert not list(layout.downloads.glob("micromamba*"))


def test_a_mac_takes_its_own_pinned_download(tmp_path, monkeypatch):
    monkeypatch.setattr(hostos, "WINDOWS", False)
    monkeypatch.setattr(hostos, "MACOS", True)
    t = toolsets.catalog()["micromamba"]["macos"]
    blob = b"micromamba for macOS"
    monkeypatch.setitem(t["sha256"], "arm64", hashlib.sha256(blob).hexdigest())
    asked = []
    monkeypatch.setattr(condaforge.urllib.request, "urlopen", lambda url, timeout: asked.append(url) or io.BytesIO(blob))
    f = condaforge.micromamba(config.Layout(tmp_path), "arm64")
    assert asked == [t["url"].format(version=t["version"], arch="arm64")] and "micromamba-osx-arm64" in asked[0]
    assert f.parent.name == f"micromamba-{t['version']}-macos-arm64" and f.name == "micromamba"


def test_windows_isnt_pinned_yet(tmp_path, monkeypatch):
    monkeypatch.setattr(hostos, "WINDOWS", True)
    with pytest.raises(RuntimeError, match="Windows"):
        condaforge.micromamba(config.Layout(tmp_path))


def test_the_users_conda_settings_are_left_out(tmp_path, monkeypatch):
    monkeypatch.setenv("CONDA_PREFIX", "/home/someone/miniconda3")
    monkeypatch.setenv("MAMBA_ROOT_PREFIX", "/home/someone/micromamba")
    e = condaforge.env(config.Layout(tmp_path))
    assert "CONDA_PREFIX" not in e and e["MAMBA_ROOT_PREFIX"] == str(tmp_path / "cache" / "conda-forge")
    assert e["CONDARC"] == condaforge.os.devnull
    # micromamba's own files (its record of environments, its caches) under its prefix, not the home folder.
    assert e["HOME"] == str(tmp_path / "cache" / "conda-forge" / "home")
    assert e["CONDA_PKGS_DIRS"] == str(tmp_path / "cache" / "conda-forge" / "pkgs")


def test_basics_are_links_to_this_computers_utilities_only(tmp_path):
    d = condaforge.basics(tmp_path / "b")
    names = {f.name for f in d.iterdir()}
    assert {"sh", "basename", "dirname"} <= names <= set(condaforge.BASICS)
    assert all((d / n).is_symlink() for n in names)
    assert condaforge.basics(tmp_path / "b") == d                 # again: nothing changes


def test_basics_makes_again_a_link_whose_utility_went(tmp_path):
    d = tmp_path / "b"
    d.mkdir()
    (d / "sh").symlink_to(tmp_path / "gone" / "sh")             # its utility moved since
    (d / "egrep").symlink_to(tmp_path / "gone" / "egrep")
    import shutil
    condaforge.basics(d)
    assert (d / "sh").resolve() == Path(shutil.which("sh")).resolve()
    assert (d / "egrep").exists() == bool(shutil.which("egrep"))   # made again, or gone with it
    assert all(p.exists() for p in d.iterdir())


def test_basics_has_the_everyday_utilities(tmp_path):
    assert {"wc", "tee", "diff", "sleep", "uniq", "nproc"} <= set(condaforge.BASICS)
    assert len(condaforge.BASICS) == len(set(condaforge.BASICS))
