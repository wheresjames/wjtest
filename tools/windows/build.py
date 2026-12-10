#!/usr/bin/env python3
r"""Builds wjtest's Windows setup program, on Linux or on Windows:

    python3 tools/windows/build.py           ->  dist/wjtest-<version>-windows-x64-setup.exe (+ .sha256)
    python3 tools/windows/build.py --icons   the same, wjtest.ico and side.bmp made again first
    python3 tools/windows/build.py --wheel dist/wjtest-<version>-py3-none-any.whl --out DIR
                                             from that wheel (a release's, from tools/pypi-build)
                                             instead of one built here, into DIR

Needs uv, makensis (NSIS 3) and a C compiler for the launcher: mingw-w64 on Linux
(x86_64-w64-mingw32-gcc, windres); on Windows MSVC (wjtest's msvc2022 toolset: through vsdev)
or mingw-w64's gcc. --icons needs rsvg-convert and ImageMagick.
Stages, in build/windows/stage:

  python\            python-build-standalone's CPython for Windows x64 (no Tcl/Tk, tests or
                     headers), with wjtest's wheel and its libraries, at uv.lock's versions,
                     and PySide6-Essentials trimmed to what the tray and widget use
                     (QtCore, QtGui, QtWidgets and the DLLs and plugins those need)
  bin\wjtest.exe     the command (launcher.c)
  setup\helper.py    the installer's helper
  wjtest.ico, LICENSE.txt, THIRD-PARTY.txt (every licence shipped)

then runs makensis on wjtest.nsi. Downloads are kept in build/windows/cache (or
$WJTEST_WINDOWS_CACHE), each checked against its pinned sha256.
"""
from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
import sys
import tarfile
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent
WORK = ROOT / "build" / "windows"
STAGE = WORK / "stage"
CACHE = Path(os.environ["WJTEST_WINDOWS_CACHE"]) if os.environ.get("WJTEST_WINDOWS_CACHE") else WORK / "cache"
DIST = ROOT / "dist"

PY_VERSION = "3.12"
PY_URL = ("https://github.com/astral-sh/python-build-standalone/releases/download/20260203/"
          "cpython-3.12.12%2B20260203-x86_64-pc-windows-msvc-install_only_stripped.tar.gz")
# Its release's SHA256SUMS line: what goes in the setup program is checked against it.
PY_SHA256 = "8fe9f8c25a2a43875d454b3547e2206f4338c85252a6209e3807836c2d2b1c2e"
QT = "PySide6-Essentials"
# The UI's mark (index.html's favicon), as the tray draws it.
ICON_SVG = """<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 64 64' width='256' height='256'>
<rect x='4' y='4' width='56' height='56' rx='14' fill='#3a7bd5'/>
<g fill='none' stroke='white' stroke-width='4' stroke-linecap='round' stroke-linejoin='round'>
<rect x='13' y='16' width='38' height='32' rx='5'/><path d='M13 25h38'/>
<path d='M23 36.5l6 5.5 12-12' stroke-width='5'/></g></svg>"""

# What the tray and widget use of Qt; DLLs are added by following these modules' imports.
QT_MODULES = ("QtCore.pyd", "QtGui.pyd", "QtWidgets.pyd")
QT_PLUGINS = ("platforms", "styles", "imageformats", "iconengines")
QT_DROP_DIRS = ("qml", "translations", "metatypes", "resources", "include", "typesystems", "glue", "doc",
                "scripts", "examples", "lupdate", "Qt")
# The Python's parts nothing in wjtest uses.
PY_DROP = ("tcl", "include", "libs", "Lib/tkinter", "Lib/idlelib", "Lib/turtledemo", "Lib/test", "Lib/ensurepip",
           "DLLs/_tkinter.pyd", "DLLs/tcl86t.dll", "DLLs/tk86t.dll", "Lib/site-packages/bin")


def run(*argv, **kw) -> subprocess.CompletedProcess:
    print("+", " ".join(str(a) for a in argv), flush=True)
    return subprocess.run([str(a) for a in argv], check=True, **kw)


def need(*tools: str) -> None:
    missing = [t for t in tools if not shutil.which(t)]
    if missing:
        sys.exit(f"build.py needs {', '.join(missing)} (Linux: apt install nsis imagemagick librsvg2-bin; Windows: "
                 "wjtest's nsis toolset; uv: docs.astral.sh/uv)")


def version() -> str:
    m = re.search(r"^version\s+(\S+)", (ROOT / "PROJECT.txt").read_text(encoding="utf-8"), re.M)
    if not m:
        sys.exit("no version in PROJECT.txt")
    return m.group(1)


def sha256(f: Path) -> str:
    h = hashlib.sha256()
    with open(f, "rb") as fh:
        for piece in iter(lambda: fh.read(1 << 20), b""):
            h.update(piece)
    return h.hexdigest()


def fetch(url: str, digest: str) -> Path:
    """url's file, downloaded once into the cache and checked against its sha256 (a cached
    copy too: one that doesn't match is fetched again)."""
    CACHE.mkdir(parents=True, exist_ok=True)
    f = CACHE / url.rsplit("/", 1)[1].replace("%2B", "+")
    if f.exists() and sha256(f) != digest:
        print(f"+ {f.name} in the cache isn't the expected file: fetching it again", flush=True)
        f.unlink()
    if not f.exists():
        print(f"+ download {url}", flush=True)
        tmp = f.with_suffix(".part")
        with urllib.request.urlopen(url, timeout=120) as r, open(tmp, "wb") as out:
            shutil.copyfileobj(r, out)
        got = sha256(tmp)
        if got != digest:
            tmp.unlink()
            sys.exit(f"{url}: sha256 {got}, expected {digest}")
        tmp.rename(f)
    return f


def python(stage: Path) -> Path:
    with tarfile.open(fetch(PY_URL, PY_SHA256)) as t:
        t.extractall(stage, filter="data")         # -> stage/python
    py = stage / "python"
    for rel in PY_DROP:
        p = py / rel
        shutil.rmtree(p) if p.is_dir() else p.unlink(missing_ok=True)
    return py


def packages(py: Path, wheel: Path | None = None) -> None:
    """The wheel (the one given, else one built here) and its libraries at uv.lock's versions,
    and Qt, as Windows wheels."""
    if wheel is None:
        wheels = WORK / "wheel"
        shutil.rmtree(wheels, ignore_errors=True)
        run("uv", "build", "--wheel", "-q", "-o", wheels, cwd=ROOT)
        wheel = next(wheels.glob("wjtest-*.whl"))
    req = WORK / "requirements.txt"
    req.write_text(encoding="utf-8", data=run("uv", "export", "--no-dev", "--no-hashes", "--no-emit-project", "--format", "requirements-txt",
                       "-q", cwd=ROOT, capture_output=True, text=True, encoding="utf-8").stdout)
    run("uv", "pip", "install", "-q", "--target", py / "Lib" / "site-packages", "--python-platform",
        "x86_64-pc-windows-msvc", "--python-version", PY_VERSION, "--only-binary", ":all:", "-r", req, QT, wheel)
    shutil.rmtree(py / "Lib" / "site-packages" / "bin", ignore_errors=True)    # Linux-style scripts


def imports(f: Path) -> list[str]:
    """The DLLs a Windows DLL or .pyd loads: its import table's and its delay-load table's names.
    Read here, so it works anywhere (no objdump, no dumpbin)."""
    import struct
    b = f.read_bytes()
    try:
        pe = struct.unpack_from("<I", b, 0x3C)[0]
        if b[pe:pe + 4] != b"PE\0\0":
            return []
        nsect, optsize = struct.unpack_from("<H", b, pe + 6)[0], struct.unpack_from("<H", b, pe + 20)[0]
        opt = pe + 24
        dirs = opt + (112 if struct.unpack_from("<H", b, opt)[0] == 0x20B else 96)     # PE32+ or PE32
        sects = [struct.unpack_from("<IIII", b, opt + optsize + 40 * i + 8) for i in range(nsect)]

        def off(rva: int) -> int:
            for vsize, va, rawsize, raw in sects:
                if va <= rva < va + max(vsize, rawsize):
                    return rva - va + raw
            raise ValueError(rva)

        def name(rva: int) -> str:
            o = off(rva)
            return b[o:b.index(b"\0", o)].decode("ascii", "replace")
        out = []
        for index, size, at in ((1, 20, 12), (13, 32, 4)):          # imports; delay-load imports
            rva = struct.unpack_from("<I", b, dirs + 8 * index)[0]
            if not rva:
                continue
            o = off(rva)
            while b[o:o + size].strip(b"\0"):
                out.append(name(struct.unpack_from("<I", b, o + at)[0]))
                o += size
        return out
    except (struct.error, ValueError):
        return []


def trim_qt(py: Path) -> None:
    """PySide6: the three modules, their plugins, and the DLLs they load (followed through their
    imports; names compared without case, as Windows does). The rest goes: about 85% of it."""
    qt = py / "Lib" / "site-packages" / "PySide6"
    here = {f.name.lower(): f for f in qt.iterdir() if f.is_file()}
    roots = [qt / m for m in QT_MODULES] + [f for d in QT_PLUGINS for f in (qt / "plugins" / d).glob("*.dll")]
    keep, todo = set(), list(roots)
    while todo:
        for dep in imports(todo.pop()):
            f = here.get(dep.lower())
            if f and f not in keep:
                keep.add(f)
                todo.append(f)
    for f in here.values():
        if f.suffix.lower() in (".dll", ".pyd", ".exe", ".lib") and f not in keep and f not in roots:
            f.unlink()
        elif f.suffix.lower() == ".pyi":
            f.unlink()
    for d in QT_DROP_DIRS:
        shutil.rmtree(qt / d, ignore_errors=True)
    for d in (qt / "plugins").iterdir():
        if d.name not in QT_PLUGINS:
            shutil.rmtree(d)
    for d in (qt / "plugins").iterdir():           # a plugin whose Qt DLL is gone can't load
        for f in d.glob("*.dll"):
            if any(dep.lower().startswith("qt6") and dep.lower() not in {k.name.lower() for k in keep}
                   for dep in imports(f)):
                f.unlink()
    sb = py / "Lib" / "site-packages" / "shiboken6"
    for f in list(sb.glob("*.lib")) + list(sb.glob("*.pyi")):
        f.unlink()
    shutil.rmtree(sb / "include", ignore_errors=True)


def make_icons() -> None:
    """wjtest.ico and side.bmp, kept beside this script, made again from the mark (--icons;
    only when the mark changes)."""
    need("rsvg-convert", "convert")
    WORK.mkdir(parents=True, exist_ok=True)
    svg = WORK / "wjtest.svg"
    svg.write_text(ICON_SVG, encoding="utf-8")
    png = WORK / "wjtest.png"
    run("rsvg-convert", "-w", "256", "-h", "256", "-o", png, svg)
    run("convert", "-background", "none", png, "-define", "icon:auto-resize=256,64,48,32,24,16", HERE / "wjtest.ico")
    # The welcome and finish pages' picture (164x314, a plain BMP as NSIS wants): the mark on
    # the UI's dark blue-grey.
    run("convert", "-size", "164x314", "xc:#2b3440", "(", png, "-resize", "88x88", ")", "-gravity", "north",
        "-geometry", "+0+56", "-composite", "-type", "TrueColor", f"BMP3:{HERE / 'side.bmp'}")


def icon(stage: Path) -> Path:
    shutil.copy2(HERE / "side.bmp", stage / "side.bmp")
    return Path(shutil.copy2(HERE / "wjtest.ico", stage / "wjtest.ico"))


def compiler() -> str:
    """What compiles the launcher here: mingw (a cross-compiler on Linux; gcc on Windows) or
    MSVC through vsdev (wjtest's msvc2022 toolset). "" when there's none."""
    if shutil.which("x86_64-w64-mingw32-gcc") and shutil.which("x86_64-w64-mingw32-windres"):
        return "mingw-cross"
    if sys.platform == "win32":
        if shutil.which("vsdev"):
            return "msvc"
        if shutil.which("gcc") and shutil.which("windres"):
            return "mingw"
    return ""


def launcher(stage: Path, ico: Path, ver: str) -> None:
    b = stage / "bin"
    b.mkdir(parents=True)
    nums = ",".join((ver.split(".") + ["0"] * 4)[:4])
    rc = WORK / "launcher.rc"
    rc.write_text(f'1 ICON "{ico.as_posix()}"\n'
                  "1 VERSIONINFO\n"
                  f"FILEVERSION {nums}\nPRODUCTVERSION {nums}\n"
                  'BEGIN\n BLOCK "StringFileInfo"\n BEGIN\n  BLOCK "040904b0"\n  BEGIN\n'
                  '   VALUE "CompanyName", "wheresjames"\n   VALUE "FileDescription", "wjtest"\n'
                  f'   VALUE "FileVersion", "{ver}"\n   VALUE "ProductName", "wjtest"\n'
                  f'   VALUE "ProductVersion", "{ver}"\n   VALUE "OriginalFilename", "wjtest.exe"\n'
                  '  END\n END\n BLOCK "VarFileInfo"\n BEGIN\n  VALUE "Translation", 0x409, 1200\n END\nEND\n')
    how, exe, src = compiler(), b / "wjtest.exe", HERE / "launcher.c"
    if how == "msvc":
        # The C runtime linked in (/MT): wjtest.exe needs no DLL beside it.
        vs, res = shutil.which("vsdev"), WORK / "launcher.res"          # a .cmd: started by its path
        run(vs, "rc", "/nologo", f"/fo{res}", rc)
        run(vs, "cl", "/nologo", "/O2", "/MT", "/utf-8", f"/Fo{WORK / 'launcher.obj'}", f"/Fe{exe}", src, res, "/link",
            "/SUBSYSTEM:CONSOLE")
    else:
        pre = "x86_64-w64-mingw32-" if how == "mingw-cross" else ""
        res = WORK / "launcher.res.o"
        run(f"{pre}windres", rc, "-O", "coff", "-o", res)
        run(f"{pre}gcc", "-municode", "-O2", "-s", "-o", exe, src, res)


def licences(stage: Path, py: Path) -> None:
    (stage / "LICENSE.txt").write_text((ROOT / "LICENSE").read_text(encoding="utf-8").replace("\r\n", "\n").replace("\n", "\r\n"),
                                       newline="", encoding="utf-8")
    parts = ["Licences of what wjtest's Windows setup program ships besides wjtest itself.\n"
             "PySide6 and Qt are under the LGPL v3: their DLLs are in python\\Lib\\site-packages\\PySide6\n"
             "and can be replaced with other builds of the same version.\n",
             "=" * 78 + "\nPython (python-build-standalone build of CPython)\n" + "=" * 78 + "\n"
             + (py / "LICENSE.txt").read_text(encoding="utf-8", errors="replace")]
    for info in sorted((py / "Lib" / "site-packages").glob("*.dist-info")):
        if info.name.startswith("wjtest-"):
            continue
        files = sorted(p for p in info.rglob("*") if p.is_file() and re.match(r"(LICEN[CS]E|COPYING|NOTICE|AUTHORS)", p.name, re.I))
        if not files:
            meta = (info / "METADATA").read_text(encoding="utf-8", errors="replace")
            lic = re.search(r"^License(?:-Expression)?: (.+)$", meta, re.M)
            files_txt = f"(licence: {lic.group(1) if lic else 'see the package'})\n"
        else:
            files_txt = "\n".join(f.read_text(encoding="utf-8", errors="replace") for f in files)
        parts.append("=" * 78 + f"\n{info.name.removesuffix('.dist-info')}\n" + "=" * 78 + "\n" + files_txt)
    text = "\n\n".join(parts)
    (stage / "THIRD-PARTY.txt").write_text(text.replace("\r\n", "\n").replace("\n", "\r\n"), newline="", encoding="utf-8")


def main() -> int:
    import argparse
    p = argparse.ArgumentParser(description="Builds wjtest's Windows setup program.")
    p.add_argument("--icons", action="store_true", help="make wjtest.ico and side.bmp again first")
    p.add_argument("--wheel", type=Path, help="install this wjtest wheel (a release's) instead of building one")
    p.add_argument("--out", type=Path, default=DIST, help=f"where the setup program goes (default {DIST})")
    a = p.parse_args()
    if a.icons:
        make_icons()
    need("uv", "makensis")
    if not compiler():
        sys.exit("build.py needs a C compiler for the launcher: mingw-w64 (Linux: apt install mingw-w64), or on "
                 "Windows MSVC (wjtest's msvc2022 toolset) or mingw-w64's gcc")
    ver = version()
    wheel = a.wheel.resolve() if a.wheel else None
    if wheel and not wheel.name.startswith(f"wjtest-{ver}-"):
        sys.exit(f"{wheel.name} isn't wjtest {ver} (PROJECT.txt's version)")
    shutil.rmtree(STAGE, ignore_errors=True)
    STAGE.mkdir(parents=True)
    py = python(STAGE)
    packages(py, wheel)
    trim_qt(py)
    ico = icon(STAGE)
    launcher(STAGE, ico, ver)
    (STAGE / "setup").mkdir()
    shutil.copy2(HERE / "helper.py", STAGE / "setup" / "helper.py")
    licences(STAGE, py)
    a.out.mkdir(parents=True, exist_ok=True)
    out = a.out.resolve() / f"wjtest-{ver}-windows-x64-setup.exe"
    o = "/" if sys.platform == "win32" else "-"                       # makensis' options there
    run("makensis", f"{o}V2", f"{o}DVERSION={ver}", f"{o}DSTAGE={STAGE}", f"{o}DOUT={out}", HERE / "wjtest.nsi")
    digest = hashlib.sha256(out.read_bytes()).hexdigest()
    (out.parent / (out.name + ".sha256")).write_text(f"{digest}  {out.name}\n")
    size = sum(f.stat().st_size for f in STAGE.rglob("*") if f.is_file())
    print(f"\n{out} ({out.stat().st_size / 1024 ** 2:.0f} MB; {size / 1024 ** 2:.0f} MB installed)\nsha256 {digest}")
    return 0


if __name__ == "__main__":
    os.umask(0o022)
    sys.exit(main())
