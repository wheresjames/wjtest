"""Versions of tools and packages: written, checked, picked, refused where a
source can't, and part of a layer's name."""

import json
import subprocess

import pytest

from wjtest.containers import envs
from wjtest import toolsets
from wjtest.catalog import toolversions
from wjtest import versions
from wjtest.catalog import vmenvs


def test_how_a_version_is_written():
    assert versions.split("cmake") == ("cmake", "") and versions.split("angle=chromium_7258#2") == ("angle", "chromium_7258#2")
    for ok in ("cmake=4.4.2", "cmake=4.4.*", "jq=1.7.1-6+deb13u4", "angle=chromium_7258#2", "x=1:2.3-1.fc45"):
        versions.check(ok)
    for bad, why in [("cmake=", "after '='"), ("cmake=4.*.2", r"\* only at its end"), ("cmake=*", "any version"),
                     ("cmake=4 4", "letters, digits")]:
        with pytest.raises(ValueError, match=why):
            versions.check(bad)


def test_which_version_fits():
    have = ["4.3.9", "4.4.2", "4.4.10", "4.5.0", "1:4.4.11-1.fc45"]
    assert versions.pick("4.4.*", have) == "1:4.4.11-1.fc45"            # the epoch may be left out
    assert versions.pick("4.4.2", have) == "4.4.2" and versions.pick("4.6.*", have) is None
    assert versions.pick("1.*", ["1.9", "1.10", "10.1"]) == "1.10"      # a prefix: 10.x isn't 1.*


def test_a_request_keeps_its_versions():
    r = envs.normalize_request({"toolsets": ["qt6=6.12.*", "cmake"], "packages": ["jq=1.*"]})
    assert r["toolsets"] == ["cmake", "qt6=6.12.*"]                    # the catalog's order, versions kept
    with pytest.raises(ValueError, match="two versions"):
        envs.normalize_request({"toolsets": ["cmake=1.*", "cmake=2.*"]})
    with pytest.raises(ValueError, match="unknown toolsets nope"):
        envs.normalize_request({"toolsets": ["nope=1"]})
    # A version is another layer.
    a = envs.spec({"toolsets": ["cmake"]}, "apt", "debian-13", "amd64")
    b = envs.spec({"toolsets": ["cmake=3.31.*"]}, "apt", "debian-13", "amd64")
    assert a != b and b["packages"][0] == "cmake=3.31.*" and b["pins"] == {"cmake": "3.31.*"}
    assert "pins.sh" in toolsets.script_files(toolsets.plan(["cmake=3.31.*"], "apt"))
    assert "pins.sh" not in toolsets.script_files(toolsets.plan(["cmake"], "apt"))   # Linux layers' names stay


def test_where_no_version_can_be_had():
    with pytest.raises(ValueError, match="Arch's pacman"):
        envs.spec({"packages": ["jq=1.*"]}, "pacman")
    for fam, pk in (("windows", {"windows": ["mingw-w64-ucrt-x86_64-zlib=1.*"]}), ("macos", {"macos": ["jq=1.*"]})):
        with pytest.raises(ValueError, match="only today's"):
            envs.other_packages(pk, fam)
    with pytest.raises(ValueError, match="2 packages"):
        toolsets.plan(["java=21.*"], "apt")                             # a JDK and Maven: pin each instead


def test_another_version_of_an_installed_tool(monkeypatch, tmp_path):
    monkeypatch.setattr(toolversions, "_cache_file", lambda: tmp_path / "v.json")
    calls = []

    def find(tid, family, arch, spec, t):
        calls.append(spec)
        return {"version": "4.4.5", "url": "https://x/cmake-4.4.5.zip", "sha256": "ab" * 32}
    monkeypatch.setattr(toolversions, "_find", find)
    p = toolsets.plan(["cmake=4.4.*"], "windows", "", "amd64")
    st = p.steps[0]
    assert (st.env["VERSION"], st.env["SHA256"]) == ("4.4.5", "ab" * 32) and st.env["URL"].endswith("4.4.5.zip")
    toolsets.plan(["cmake=4.4.*"], "windows", "", "amd64")
    assert calls == ["4.4.*"]                                           # looked up once, then kept
    toolversions.forget(["cmake"])
    toolsets.plan(["cmake=4.4.*"], "windows", "", "amd64")
    assert calls == ["4.4.*", "4.4.*"]
    # Qt's folder moves with its version.
    monkeypatch.setattr(toolversions, "_find", lambda *a: {"version": "6.10.3"})
    q = toolsets.plan(["qt6=6.10.3", "msvc2022"], "windows", "", "amd64")
    assert q.env["Qt6_DIR"].startswith("C:\\tools\\qt6\\6.10.3\\") and "6.10.3" in q.path[0]
    monkeypatch.setattr(toolversions, "_find", lambda *a: (_ for _ in ()).throw(ValueError("no such")))
    with pytest.raises(ValueError, match="go=0.1: no such"):
        toolsets.plan(["go=0.1"], "windows", "", "amd64")


def test_vcpkg_in_an_environment(tmp_path):
    (tmp_path / "vcpkg.json").write_text(json.dumps({"$comment": "x", "name": "p", "dependencies": ["gtest"],
                                                     "builtin-baseline": "a" * 40}))
    req = envs.request_of({"toolsets": ["msvc2022", "vcpkg"], "vcpkg": {"manifest": "vcpkg.json"}}, tmp_path)
    assert req["vcpkg"] == {"manifest": {"dependencies": ["gtest"], "builtin-baseline": "a" * 40}}   # what says the libraries
    with pytest.raises(ValueError, match="builtin-baseline"):
        envs._vcpkg({"manifest": {"dependencies": ["x"]}})
    with pytest.raises(ValueError, match="40 hex"):
        envs._vcpkg({"baseline": "main", "packages": ["x"]})
    with pytest.raises(ValueError, match="Windows VMs"):
        envs.spec({"toolsets": ["cmake"], "vcpkg": {"baseline": "a" * 40, "packages": ["fmt"]}}, "apt")
    m = vmenvs.vcpkg_manifest({"baseline": "b" * 40, "packages": ["fmt"]})
    assert m == {"dependencies": ["fmt"], "builtin-baseline": "b" * 40}
    tp = toolsets.plan(["msvc2022", "vcpkg"], "windows", "", "amd64")
    text = vmenvs.script_windows(tp, req["vcpkg"])
    assert "vcpkg.exe' install --triplet x64-windows" in text and "2022\\BuildTools" in text and text.isascii()
    with pytest.raises(ValueError, match="msvc2022 or msvc2026"):
        vmenvs.script_windows(toolsets.plan(["vcpkg"], "windows", "", "amd64"), req["vcpkg"])
    # On a base that has the compiler (qt6-msvc): its MSVC counts, and isn't installed again.
    tp = toolsets.plan(["python", "vcpkg"], "windows", "", "amd64", have=["msvc2022", "qt6", "cmake", "ninja", "git"])
    assert "msvc2022" not in tp.ids and tp.has("msvc2022") and tp.has("vcpkg")
    text = vmenvs.script_windows(tp, req["vcpkg"])
    assert "vcpkg.exe' install --triplet x64-windows" in text and "2022\\BuildTools" in text
    # vcpkg itself from below works the same.
    tp = toolsets.plan(["python"], "windows", "", "amd64", have=["msvc2022", "vcpkg"])
    assert "2022\\BuildTools" in vmenvs.script_windows(tp, req["vcpkg"])
    # Neither here nor below: still refused.
    with pytest.raises(ValueError, match="msvc2022 or msvc2026"):
        vmenvs.script_windows(toolsets.plan(["vcpkg"], "windows", "", "amd64", have=["qt6"]), req["vcpkg"])


def test_pins_sh_picks_and_refuses(tmp_path):
    """pins.sh's picking, with a stand-in for apt-cache."""
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    (bin_ / "apt-cache").write_text("#!/bin/sh\nprintf ' %s | 3.31.6-2 | x\\n %s | 3.30.1-1 | x\\n' \"$2\" \"$2\"\n")
    (bin_ / "apt-cache").chmod(0o755)
    run = lambda *a: subprocess.run(["sh", str(toolsets.SCRIPTS / "pins.sh"), "apt", *a], capture_output=True, text=True,   # noqa: E731
                                    env={"PATH": f"{bin_}:/usr/bin:/bin"})
    assert run("cmake=3.31.*").stdout.split() == ["cmake=3.31.6-2"]
    assert run("cmake=3.30.1-1").stdout.split() == ["cmake=3.30.1-1"]
    r = run("cmake=4.*")
    assert r.returncode == 1 and "no version 4.* of cmake here (there: 3.30.1-1 3.31.6-2)" in r.stderr
