"""The package check: what artifacts link that a fresh machine wouldn't have."""

import shutil
import struct
import subprocess
import tarfile
import zipfile
from pathlib import Path

import pytest

from wjtest.checks import pkgcheck

needs_mingw = pytest.mark.skipif(not shutil.which("x86_64-w64-mingw32-gcc"), reason="no MinGW")


def _cc(args: list[str], cwd: Path) -> None:
    subprocess.run(args, cwd=cwd, check=True, capture_output=True)


def _elf_package(tmp: Path, rpath: str | None) -> Path:
    """app/prog linking libfoo.so (in app/lib) and libm: with rpath, as a bundle would leave it."""
    (tmp / "foo.c").write_text("int foo(void){return 1;}\n")
    (tmp / "main.c").write_text("#include <math.h>\nint foo(void);\nint main(int c,char**v){return foo()+(int)sqrt(c);}\n")
    app = tmp / "art" / "app"
    (app / "lib").mkdir(parents=True)
    _cc(["gcc", "-shared", "-fPIC", "-o", str(app / "lib" / "libfoo.so"), "-Wl,-soname,libfoo.so", "foo.c"], tmp)
    link = ["gcc", "-o", str(app / "prog"), "main.c", f"-L{app / 'lib'}", "-lfoo", "-lm"]
    if rpath:
        link.append(f"-Wl,-rpath,{rpath}")
    _cc(link, tmp)
    return tmp / "art"


@pytest.mark.skipif(not shutil.which("gcc"), reason="no gcc")
def test_an_elf_program_with_its_library_on_its_rpath_is_whole(tmp_path):
    art = _elf_package(tmp_path, "$ORIGIN/lib")
    r = pkgcheck.check(art)
    assert r["programs"] == 1 and r["libraries"] == 1
    assert r["missing"] == []
    assert "assumed" in r["basis"]


@pytest.mark.skipif(not shutil.which("gcc"), reason="no gcc")
def test_an_elf_library_beside_but_off_the_rpath_is_said(tmp_path):
    art = _elf_package(tmp_path, None)
    r = pkgcheck.check(art)
    assert [(m["needs"], "not where it looks" in m["why"]) for m in r["missing"]] == [("libfoo.so", True)]


@pytest.mark.skipif(not shutil.which("gcc"), reason="no gcc")
def test_inside_a_tarball_and_against_a_machines_own_list(tmp_path):
    art = _elf_package(tmp_path, "$ORIGIN/lib")
    (art / "app" / "lib" / "libfoo.so").unlink()
    out = tmp_path / "out"
    out.mkdir()
    with tarfile.open(out / "app-linux.tar.gz", "w:gz") as t:
        t.add(art / "app", "app")
    r = pkgcheck.check(out, linux_libs={"libc.so.6", "libm.so.6"}, linux_basis="a fresh debian-13")
    assert [m["needs"] for m in r["missing"]] == ["libfoo.so"]
    assert r["missing"][0]["file"] == "app-linux.tar.gz!/app/prog"
    assert r["basis"] == "a fresh debian-13"
    # A machine that has it, or a name left out on purpose.
    assert pkgcheck.check(out, linux_libs={"libc.so.6", "libm.so.6", "libfoo.so"})["missing"] == []
    assert pkgcheck.check(out, ignore=["libfoo*"])["missing"] == []
    lines = pkgcheck.describe(r)
    assert "1 library a fresh machine wouldn't find" in lines[0] and "needs libfoo.so" in lines[1]


def _macho(needs: list[str], rpaths: list[str], ftype: int = 2) -> bytes:
    """A 64-bit Mach-O with just its load commands."""
    cmds = b""
    for cmd, name in [(0xc, n) for n in needs] + [(0x8000001c, r) for r in rpaths]:
        hdr = 24 if cmd == 0xc else 12
        body = name.encode() + b"\0"
        size = (hdr + len(body) + 7) // 8 * 8
        if cmd == 0xc:
            c = struct.pack("<IIIIII", cmd, size, 24, 0, 0, 0)
        else:
            c = struct.pack("<III", cmd, size, 12)
        cmds += (c + body).ljust(size, b"\0")
    n = len(needs) + len(rpaths)
    return struct.pack("<IiiIIII", 0xfeedfacf, 0x0100000c, 0, ftype, n, len(cmds), 0) + b"\0" * 4 + cmds


def test_macho_programs_and_their_dylibs(tmp_path):
    app = tmp_path / "game"
    (app / "libs").mkdir(parents=True)
    (app / "game").write_bytes(_macho(["/usr/lib/libSystem.B.dylib", "@executable_path/libs/libSDL2.dylib",
                                       "@rpath/libfoo.dylib", "/opt/homebrew/lib/libpng.dylib"],
                                      ["@executable_path/libs"]))
    (app / "libs" / "libSDL2.dylib").write_bytes(_macho(["@loader_path/libbar.dylib", "/System/Library/Frameworks/X"], [], 6))
    (app / "libs" / "libfoo.dylib").write_bytes(_macho([], [], 6))
    r = pkgcheck.check(tmp_path)
    assert (r["programs"], r["libraries"]) == (1, 2)
    assert sorted((Path(m["file"]).name, m["needs"]) for m in r["missing"]) == [
        ("game", "/opt/homebrew/lib/libpng.dylib"), ("libSDL2.dylib", "@loader_path/libbar.dylib")]
    assert any("not on a fresh Mac" in m["why"] for m in r["missing"])


def test_macho_with_an_rpath_twice(tmp_path):
    (tmp_path / "love").write_bytes(_macho(["/usr/lib/libSystem.B.dylib"], ["@executable_path/libs/"] * 2))
    r = pkgcheck.check(tmp_path)
    assert [(m["needs"], "twice" in m["why"]) for m in r["missing"]] == [("@executable_path/libs/", True)]


@needs_mingw
def test_pe_dlls_beside_windows_own_and_the_c_runtime(tmp_path):
    (tmp_path / "foo.c").write_text("__declspec(dllexport) int foo(void){return 1;}\n")
    (tmp_path / "main.c").write_text("#include <windows.h>\nint foo(void);\n"
                                     "int main(void){MessageBoxA(0,\"\",\"\",0);return foo();}\n")
    app = tmp_path / "art" / "app"
    app.mkdir(parents=True)
    _cc(["x86_64-w64-mingw32-gcc", "-shared", "-o", str(app / "foo.dll"), "foo.c"], tmp_path)
    _cc(["x86_64-w64-mingw32-gcc", "-o", str(app / "app.exe"), "main.c", str(app / "foo.dll"), "-luser32"], tmp_path)
    r = pkgcheck.check(tmp_path / "art")
    assert (r["programs"], r["libraries"]) == (1, 1)
    assert r["missing"] == []                         # foo.dll beside it; user32, kernel32, msvcrt: Windows'
    # Zipped by PowerShell: backslashes, folders as entries.
    with zipfile.ZipFile(tmp_path / "app-windows.zip", "w") as z:
        z.writestr("app\\", b"")
        z.write(app / "app.exe", "app\\app.exe")
    out = tmp_path / "zip"
    out.mkdir()
    (tmp_path / "app-windows.zip").rename(out / "app-windows.zip")
    r = pkgcheck.check(out)
    assert [(m["file"], m["needs"]) for m in r["missing"]] == [("app-windows.zip!/app/app.exe", "foo.dll")]


def test_not_a_binary_and_not_looked_into(tmp_path):
    (tmp_path / "readme.txt").write_text("hi")
    (tmp_path / "Game.pkg").write_bytes(b"koly")
    (tmp_path / "fake.exe").write_bytes(b"MZ" + b"\0" * 10)        # too short to be one
    r = pkgcheck.check(tmp_path)
    assert (r["programs"], r["libraries"], r["missing"]) == (0, 0, [])
    assert r["unchecked"] == ["Game.pkg"]
    assert pkgcheck.describe(r) == ["package: not looked into: Game.pkg"]


def test_a_python_wheels_dlls_may_use_pythons_runtime():
    b = pkgcheck.Binary("w/x.whl!/pkg/freetype.dll", "pe", ["VCRUNTIME140.dll", "KERNEL32.dll"])
    assert pkgcheck._check_pe([b], {"w/x.whl!/pkg": {"freetype.dll"}}, {}, None) == []
    b.path = "app/freetype.dll"
    m = pkgcheck._check_pe([b], {"app": {"freetype.dll"}}, {}, None)
    assert [x["needs"] for x in m] == ["VCRUNTIME140.dll"] and "C runtime" in m[0]["why"]
