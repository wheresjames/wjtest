"""What a run's artifacts link, and whether a fresh machine has it.

Every program and library in the artifacts (inside .tar.gz, .tgz, .tar.xz, .zip and .whl files
too) is read for what it loads: an ELF file's DT_NEEDED and RPATH/RUNPATH, a Mach-O file's load
commands (fat ones too), a PE file's import table. Each library it names must be in the package,
where the loader looks for it, or on a fresh machine:

- Linux: a list of the libraries a fresh machine of the target has (`ldconfig -p` in a container
  target's own image: exact), else the libraries every desktop has (an assumption, said as one);
- macOS: /usr/lib and /System;
- Windows: the DLLs every Windows has (WINDOWS_DLLS); a Python extension may also use Python's own.

Only the file formats are read here (no ldd, otool or objdump): it runs on any computer, on any
system's artifacts.
"""

from __future__ import annotations

import fnmatch
import os
import re
import shutil
import struct
import subprocess
import tarfile
import tempfile
import zipfile
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

ARCHIVES = (".tar.gz", ".tgz", ".tar.xz", ".tar.bz2", ".tar", ".zip", ".whl")
# Opened with a program, when this computer has it: 7-Zip (a .dmg's HFS+ or APFS volume, a .7z),
# msitools' msiextract (an .msi, with its files' real names, which 7-Zip hasn't).
TOOL_ARCHIVES = {".dmg": "7z", ".7z": "7z", ".msi": "msiextract"}
NOT_LOOKED_INTO = (".dmg", ".pkg", ".msi", ".deb", ".rpm", ".appimage", ".7z", ".jar", ".apk")
MAX_EXTRACT = 2 * 1024 ** 3          # in all: beyond it, archives are named as not checked
MAX_FILE = 1024 ** 3                 # a binary bigger than this isn't read

# What every Linux desktop has: the C library's, the compiler's runtime, the display's, sound's,
# fonts' and GLib's. Stands in for a target's own list where there isn't one (a VM).
DESKTOP_LINUX = re.compile(
    r"^(ld-linux.*|libc|libm|libmvec|libdl|libpthread|librt|libresolv|libutil|libanl|libnsl|libcrypt|libgcc_s|"
    r"libstdc\+\+|libatomic|libz|libGL|libGLX|libGLdispatch|libGLU|libEGL|libOpenGL|libGLESv2|libvulkan|"
    r"libX[A-Za-z0-9-]*|libxcb[a-z0-9-]*|libxkbcommon[a-z0-9-]*|libwayland-[a-z]+|libdecor-0|libdrm|libgbm|"
    r"libasound|libpulse[a-z-]*|libpipewire-[0-9.]+|libdbus-1|libsystemd|libudev|libfontconfig|libfreetype|"
    r"libexpat|libuuid|libbsd|libmd|libcap|libffi|libselinux|libpcre2-8|libglib-2\.0|libgobject-2\.0|"
    r"libgio-2\.0|libgmodule-2\.0|libgthread-2\.0|libssl|libcrypto)\.so(\.[0-9.]+)?$")

# What a package must never carry, as AppImage's excludelist says: the C library and the
# loader, and what has to match the user's own drivers and system (OpenGL, Vulkan, the GPU's,
# sound, the display's connection). wjtest-bundle leaves them out even when the machine it
# bundles on hasn't them (a build image with no desktop), and the check counts them as there.
NEVER_BUNDLE_LINUX = re.compile(
    r"^(ld-linux.*|libc|libm|libmvec|libdl|libpthread|librt|libresolv|libutil|libanl|libnsl|libcrypt|"
    r"libBrokenLocale|libthread_db|libgcc_s|libGL|libGLX|libGLX_[a-z]+|libGLdispatch|libOpenGL|libEGL|"
    r"libEGL_[a-z]+|libGLESv1_CM|libGLESv2|libvulkan|libdrm|libgbm|libnvidia-[a-z0-9-]+|libcuda|"
    r"libasound|libpulse|libpulse-simple|libpipewire-[0-9.]+|libjack|libX11|libX11-xcb|libxcb|"
    r"libxcb-(dri2|dri3|glx|present|sync)|libwayland-(client|server|egl|cursor)|libfontconfig|libfreetype|"
    r"libexpat|libdbus-1|libsystemd|libudev)\.so(\.[0-9.]+)?$")

# DLLs every Windows (10 and later) has. The MSVC runtime (vcruntime140, msvcp140) and old
# DirectX ones (d3dx9_*, xinput1_3) aren't among them.
WINDOWS_DLLS = re.compile(
    r"^(api-ms-win-.*|ext-ms-.*|kernel32|kernelbase|ntdll|user32|gdi32|gdi32full|advapi32|shell32|ole32|"
    r"oleaut32|comdlg32|comctl32|ws2_32|wsock32|winmm|imm32|version|setupapi|shlwapi|dwmapi|uxtheme|d3d9|"
    r"d3d10|d3d10_1|d3d11|d3d12|dxgi|dxcore|d3dcompiler_47|d2d1|dwrite|dcomp|opengl32|glu32|dinput8|"
    r"xinput1_4|xinput9_1_0|xaudio2_9|dsound|hid|cfgmgr32|bcrypt|bcryptprimitives|ncrypt|crypt32|"
    r"wintrust|secur32|sspicli|credui|userenv|winhttp|wininet|urlmon|iphlpapi|dnsapi|wldap32|netapi32|"
    r"mpr|normaliz|rpcrt4|combase|dbghelp|dbgcore|psapi|powrprof|propsys|shcore|msimg32|usp10|"
    r"windowscodecs|gdiplus|mscms|msi|cabinet|avrt|mmdevapi|ksuser|mfplat|mfreadwrite|mf|mfuuid|evr|"
    r"dxva2|wtsapi32|oleacc|uiautomationcore|coremessaging|synchronization|ucrtbase|msvcrt|msvcp_win|"
    r"winspool\.drv|winusb|ninput|esent|fwpuclnt|wevtapi|pdh|xmllite|msacm32|wer|tdh|wlanapi|"
    r"bthprops\.cpl|hhctrl\.ocx|comsvcs|clbcatq|imagehlp|faultrep|wsdapi|sensapi|activeds|"
    r"winscard|winsta|samcli|authz|resutils|vssapi|virtdisk|traffic|d3d8|ddraw|msvfw32|avifil32|"
    r"riched20|msftedit|odbc32|mswsock|nddeapi|security|mlang|wsnmp32|icmp|rasapi32|tapi32|"
    r"setupcl|newdev|devobj|mswebp|zipfldr|apphelp|cryptbase|cryptsp|profapi|kernel\.appcore|"
    r"windows\.storage|wintypes|twinapi\.appcore|textinputframework|ole32|oledlg|dpapi|"
    r"msctf|inputhost|dhcpcsvc|dhcpcsvc6|winnsi|nsi|srvcli|netutils|wkscli|logoncli)(\.dll)?$", re.I)

# What a Python extension module (.pyd) may import besides: Python's DLL and the MSVC runtime
# Python itself ships.
PYTHON_DLLS = re.compile(r"^(python3[0-9]*|vcruntime140(_1)?)\.dll$", re.I)


@dataclass
class Binary:
    path: str                         # within the package (posix)
    fmt: str                          # elf | macho | pe
    needs: list[str] = field(default_factory=list)
    rpaths: list[str] = field(default_factory=list)
    runpath: bool = False             # ELF: its search path is DT_RUNPATH (not inherited by its libraries)
    program: bool = False             # an executable, not a library


# ---- reading the formats ------------------------------------------------------------------------

def _cstr(data: bytes, off: int) -> str:
    end = data.find(b"\0", off)
    return data[off:end if end >= 0 else len(data)].decode("utf-8", "replace")


def read_elf(data: bytes) -> tuple[list[str], list[str], bool, bool] | None:
    """(needed, search path, runpath?, program?) of an ELF file; None: not a dynamic ELF program or library."""
    if data[:4] != b"\x7fELF" or len(data) < 64:
        return None
    is64, le = data[4] == 2, data[5] == 1
    e = "<" if le else ">"
    etype = struct.unpack_from(e + "H", data, 16)[0]
    if etype not in (2, 3):                         # executables and shared objects only
        return None
    if is64:
        phoff, = struct.unpack_from(e + "Q", data, 32)
        phentsize, phnum = struct.unpack_from(e + "HH", data, 54)
    else:
        phoff, = struct.unpack_from(e + "I", data, 28)
        phentsize, phnum = struct.unpack_from(e + "HH", data, 42)
    loads, dyn, interp = [], None, False
    for i in range(phnum):
        o = phoff + i * phentsize
        if o + phentsize > len(data):
            break
        if is64:
            ptype, _, poff, pvaddr, _, pfilesz = struct.unpack_from(e + "IIQQQQ", data, o)
        else:
            ptype, poff, pvaddr, _, pfilesz = struct.unpack_from(e + "IIIII", data, o)
        if ptype == 1:
            loads.append((pvaddr, poff, pfilesz))
        elif ptype == 2:
            dyn = (poff, pfilesz)
        elif ptype == 3:
            interp = True
    if not dyn:
        return [], [], False, interp                # static: it needs nothing
    size = 16 if is64 else 8
    fmt = e + ("qQ" if is64 else "iI")
    needed, strtab, rpath, runpath = [], None, None, None
    for o in range(dyn[0], min(dyn[0] + dyn[1], len(data) - size + 1), size):
        tag, val = struct.unpack_from(fmt, data, o)
        if tag == 0:
            break
        if tag == 1:
            needed.append(val)
        elif tag == 5:
            strtab = val
        elif tag == 15:
            rpath = val
        elif tag == 29:
            runpath = val
    if strtab is None:
        return None
    base = next((off + strtab - va for va, off, sz in loads if va <= strtab < va + sz), None)
    if base is None:
        return None
    names = [_cstr(data, base + n) for n in needed]
    path = runpath if runpath is not None else rpath
    rp = [x for x in _cstr(data, base + path).split(":") if x] if path is not None else []
    # A shared object with an interpreter is a program too (a PIE executable).
    return names, rp, runpath is not None, etype == 2 or interp


LC_LOAD = {0xc, 0x8000001f, 0x20, 0x80000023}       # load, reexport, lazy, upward (weak: may be missing)
LC_RPATH = 0x8000001c


def _macho_one(data: bytes, off: int) -> tuple[list[str], list[str], bool] | None:
    magic = data[off:off + 4]
    if magic in (b"\xce\xfa\xed\xfe", b"\xcf\xfa\xed\xfe"):
        e = "<"
    elif magic in (b"\xfe\xed\xfa\xce", b"\xfe\xed\xfa\xcf"):
        e = ">"
    else:
        return None
    is64 = magic in (b"\xcf\xfa\xed\xfe", b"\xfe\xed\xfa\xcf")
    _, _, _, ftype, ncmds, _ = struct.unpack_from(e + "IiiIII", data, off)
    if ftype not in (2, 6, 8):                        # executable, dylib, bundle
        return None
    o = off + (32 if is64 else 28)
    needs, rpaths = [], []
    for _ in range(ncmds):
        if o + 8 > len(data):
            break
        cmd, size = struct.unpack_from(e + "II", data, o)
        if cmd in LC_LOAD or cmd == LC_RPATH:
            name_off, = struct.unpack_from(e + "I", data, o + 8)
            (needs if cmd in LC_LOAD else rpaths).append(_cstr(data, o + name_off))
        if size < 8:
            break
        o += size
    return needs, rpaths, ftype == 2


def read_macho(data: bytes) -> tuple[list[str], list[str], bool] | None:
    """(libraries, LC_RPATHs, program?) of a Mach-O file (a fat one: every architecture's, together)."""
    if data[:4] in (b"\xca\xfe\xba\xbe", b"\xca\xfe\xba\xbf"):
        n, = struct.unpack_from(">I", data, 4)
        if not 0 < n < 20:                            # a Java class file starts the same way
            return None
        wide = data[3] == 0xbf
        needs, rpaths, prog, any_ = [], [], False, False
        for i in range(n):
            o = 8 + i * (32 if wide else 20)
            off = struct.unpack_from(">Q" if wide else ">I", data, o + 8)[0]
            r = _macho_one(data, off) if off < len(data) else None
            if r:
                any_ = True
                needs += [x for x in r[0] if x not in needs]
                rpaths += [x for x in r[1] if x not in rpaths]
                prog = prog or r[2]
        return (needs, rpaths, prog) if any_ else None
    return _macho_one(data, 0)


def read_pe(data: bytes) -> tuple[list[str], bool] | None:
    """(imported DLLs, program?) of a PE file (delay-loaded ones aren't counted: they're loaded when
    first called, and many are optional)."""
    if data[:2] != b"MZ" or len(data) < 64:
        return None
    pe, = struct.unpack_from("<I", data, 0x3c)
    if data[pe:pe + 4] != b"PE\0\0":
        return None
    nsec, = struct.unpack_from("<H", data, pe + 6)
    optsize, chars = struct.unpack_from("<HH", data, pe + 20)
    opt = pe + 24
    magic, = struct.unpack_from("<H", data, opt)
    dirs = opt + (112 if magic == 0x20b else 96)
    if optsize < (dirs - opt) + 16:
        return [], not chars & 0x2000
    imp_rva, imp_size = struct.unpack_from("<II", data, dirs + 8)
    secs = []
    so = opt + optsize
    for i in range(nsec):
        vsize, va, rawsize, rawptr = struct.unpack_from("<IIII", data, so + i * 40 + 8)
        secs.append((va, max(vsize, rawsize), rawptr))

    def off(rva: int) -> int | None:
        return next((rva - va + raw for va, sz, raw in secs if va <= rva < va + sz), None)

    out = []
    o = off(imp_rva) if imp_rva else None
    while o is not None and o + 20 <= len(data):
        oft, _, _, name, ft = struct.unpack_from("<IIIII", data, o)
        if not (oft or name or ft):
            break
        no = off(name)
        if no is not None:
            out.append(_cstr(data, no))
        o += 20
    return out, not chars & 0x2000                    # IMAGE_FILE_DLL


def read(path: Path, rel: str) -> Binary | None:
    """The file as a Binary, if it's a program or library of one of the formats."""
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_FILE:
            return None
        with open(path, "rb") as f:
            head = f.read(4)
            if head[:4] != b"\x7fELF" and head[:2] != b"MZ" and head not in (
                    b"\xce\xfa\xed\xfe", b"\xcf\xfa\xed\xfe", b"\xfe\xed\xfa\xce", b"\xfe\xed\xfa\xcf",
                    b"\xca\xfe\xba\xbe", b"\xca\xfe\xba\xbf"):
                return None
            data = head + f.read()
    except OSError:
        return None
    try:
        if data[:4] == b"\x7fELF":
            r = read_elf(data)
            return Binary(rel, "elf", r[0], r[1], r[2], r[3]) if r else None
        if data[:2] == b"MZ":
            r = read_pe(data)
            return Binary(rel, "pe", r[0], program=r[1]) if r else None
        r = read_macho(data)
        return Binary(rel, "macho", r[0], r[1], program=r[2]) if r else None
    except (struct.error, IndexError, ValueError):
        return None                                   # not what its first bytes said


# ---- a fresh machine's libraries ----------------------------------------------------------------

_images: dict[str, set[str] | None] = {}


def image_libraries(engine: str, image: str) -> set[str] | None:
    """The libraries a Linux image has (its `ldconfig -p`), by soname; None if it can't be asked."""
    if image in _images:
        return _images[image]
    out = None
    try:
        r = subprocess.run([engine, "run", "--rm", "--network", "none", "--entrypoint", "sh", image, "-c",
                            "ldconfig -p 2>/dev/null || /sbin/ldconfig -p"],
                           capture_output=True, text=True, timeout=120)
        if r.returncode == 0:
            out = {ln.split()[0] for ln in r.stdout.splitlines()[1:] if ln.strip() and "=>" in ln}
    except (OSError, subprocess.TimeoutExpired):
        pass
    _images[image] = out or None
    return _images[image]


# ---- the package ---------------------------------------------------------------------------------

def _tool(f: Path) -> str:
    """The program that opens f ("" for none, or Python's own), if this computer has it."""
    want = TOOL_ARCHIVES.get(f.suffix.lower(), "")
    if want == "7z":
        return shutil.which("7zz") or shutil.which("7z") or ""
    return shutil.which(want) if want else ""


def _archive(f: Path) -> bool:
    n = f.name.lower()
    return n.endswith(ARCHIVES) or bool(_tool(f))


def unpack(src: Path, dest: Path) -> tuple[list[tuple[Path, str]], list[str]]:
    """The artifacts' files, archives unpacked into dest: [(file on disk, its name in the package)],
    and what wasn't looked into."""
    files, unchecked, total = [], [], 0
    for f in sorted(src.rglob("*")):
        if not f.is_file() or f.is_symlink():
            continue
        rel = f.relative_to(src).as_posix()
        n = f.name.lower()
        if _archive(f):
            size = f.stat().st_size
            if total + size * 3 > MAX_EXTRACT:
                unchecked.append(f"{rel} (too big to unpack here)")
                continue
            d = dest / f"{len(files)}-{f.name}"
            try:
                total += _unpack_one(f, d)
            except (OSError, tarfile.TarError, zipfile.BadZipFile, ValueError, subprocess.SubprocessError) as e:
                unchecked.append(f"{rel} ({e})")
                continue
            files += [(p, f"{rel}!/{p.relative_to(d).as_posix()}") for p in sorted(d.rglob("*")) if p.is_file() or p.is_symlink()]
        else:
            if n.endswith(NOT_LOOKED_INTO) or (n.endswith(".exe") and _installer(f)):
                want = TOOL_ARCHIVES.get(f.suffix.lower())
                unchecked.append(f"{rel} (to look into it, install {'msitools' if want == 'msiextract' else '7-Zip'} here)"
                                 if want else rel)
            files.append((f, rel))
    return files, unchecked


def _installer(f: Path) -> bool:
    """An installer .exe (Inno Setup, NSIS): what's inside isn't looked into."""
    try:
        with open(f, "rb") as h:
            head = h.read(2 * 1024 * 1024)
    except OSError:
        return False
    return b"Inno Setup" in head or b"Nullsoft" in head


def _du(d: Path) -> int:
    return sum(p.stat().st_size for p in d.rglob("*") if p.is_file() and not p.is_symlink())


def _unpack_tool(f: Path, d: Path, tool: str) -> int:
    """f unpacked into d by 7-Zip or msiextract; its size. 7-Zip leaves out links with .. in
    them (a .app's Versions/Current, Qt's plugins): made here, those that stay inside d."""
    if Path(tool).name == "msiextract":
        r = subprocess.run([tool, "-C", str(d), str(f)], capture_output=True, text=True, timeout=600)
        if r.returncode:
            raise ValueError(f"msiextract: {(r.stderr or r.stdout).strip()[:200]}")
        return _du(d)
    r = subprocess.run([tool, "l", "-slt", str(f)], capture_output=True, text=True, timeout=120)
    size, links, path = 0, [], ""
    for ln in r.stdout.splitlines():
        k, _, v = ln.partition(" = ")
        if k == "Path":
            path = v
        elif k == "Size" and v.isdigit():
            size += int(v)
        elif k == "Symbolic Link" and v and path:
            links.append((path, v))
    if size > MAX_EXTRACT:
        raise ValueError("too big to unpack here")
    # 1: done, with warnings (the links it left out); 2: errors, which those are too: whether
    # anything came out says.
    r = subprocess.run([tool, "x", "-y", "-bd", f"-o{d}", str(f)], capture_output=True, text=True, timeout=600)
    if r.returncode > 2 or not any(d.iterdir()):
        said = (r.stderr or r.stdout).strip().splitlines()
        raise ValueError("7-Zip couldn't open it" + (f": {said[-1][:200]}" if said else ""))
    root = d.resolve()
    for path, to in links:
        at = d / path
        if at.exists() or at.is_symlink() or to.startswith("/"):
            continue
        if not (at.parent / to).resolve().is_relative_to(root) or not at.parent.resolve().is_relative_to(root):
            continue
        at.parent.mkdir(parents=True, exist_ok=True)
        at.symlink_to(to)
    return _du(d)


def _unpack_one(f: Path, d: Path) -> int:
    d.mkdir(parents=True)
    n = f.name.lower()
    total = 0
    tool = "" if n.endswith(ARCHIVES) else _tool(f)
    if tool:
        return _unpack_tool(f, d, tool)
    if n.endswith((".zip", ".whl")):
        with zipfile.ZipFile(f) as z:
            names = [i.filename.replace("\\", "/") for i in z.infolist()]
            # PowerShell's zips name folders as files (no trailing /) and use \ in names.
            dirs = {x.rsplit("/", k)[0] for x in names for k in range(1, x.count("/") + 1)}
            for i, name in zip(z.infolist(), names, strict=True):
                if i.is_dir() or name.rstrip("/") in dirs:
                    continue
                t = (d / name).resolve()
                if not t.is_relative_to(d.resolve()):
                    continue
                t.parent.mkdir(parents=True, exist_ok=True)
                total += i.file_size
                if total > MAX_EXTRACT:
                    raise ValueError("too big to unpack here")
                with z.open(i) as s, open(t, "wb") as o:
                    shutil.copyfileobj(s, o)
                mode = (i.external_attr >> 16) & 0o777
                if mode:
                    os.chmod(t, mode | 0o600)
    else:
        with tarfile.open(f) as t:
            members = [m for m in t.getmembers() if m.isfile() or m.isdir() or m.issym()]
            total = sum(m.size for m in members if m.isfile())
            if total > MAX_EXTRACT:
                raise ValueError("too big to unpack here")
            t.extractall(d, members=members, filter="data")
    return total


def _norm(p: str) -> str:
    """A path in the package, with .. and . taken out."""
    out: list[str] = []
    for part in p.split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            if out:
                out.pop()
        else:
            out.append(part)
    return "/".join(out)


def _dir(p: str) -> str:
    return str(PurePosixPath(p).parent) if "/" in p else ""


def _join(*parts: str) -> str:
    return _norm("/".join(x for x in parts if x))


def check(root: Path, *, linux_libs: set[str] | None = None, linux_basis: str = "", ignore: list[str] | None = None,
          work: Path | None = None) -> dict:
    """What the artifacts under root link that a fresh machine wouldn't have.

    linux_libs: a fresh machine's libraries (image_libraries), with linux_basis naming it; else
    DESKTOP_LINUX stands in. ignore: names (globs) not to report. Returns {programs, libraries,
    missing: [{file, needs, why}], unchecked: [...], basis}."""
    tmp = Path(tempfile.mkdtemp(prefix="wjtest-pkg-", dir=work))
    try:
        files, unchecked = unpack(root, tmp)
        bins = [b for f, rel in files if (b := read(f, rel))]
        # Every name in the package (a symlink's too), by directory: what the loaders look for.
        present: dict[str, set[str]] = {}
        anywhere: dict[str, set[str]] = {}
        for _, rel in files:
            name = rel.rsplit("/", 1)[-1]
            present.setdefault(_dir(rel), set()).add(name)
            anywhere.setdefault(name.lower(), set()).add(_dir(rel))
        missing = []
        ig = [x.lower() for x in ignore or []]

        def ignored(name: str) -> bool:
            n = name.lower().rsplit("/", 1)[-1]
            return any(fnmatch.fnmatch(n, g) or fnmatch.fnmatch(name.lower(), g) for g in ig)

        for fmt, fn in (("elf", _check_elf), ("macho", _check_macho), ("pe", _check_pe)):
            group = [b for b in bins if b.fmt == fmt]
            if group:
                missing += [m for m in fn(group, present, anywhere, linux_libs) if not ignored(m["needs"])]
        basis = ""
        if any(b.fmt == "elf" for b in bins):
            basis = linux_basis if linux_libs is not None else "the libraries every Linux desktop has (assumed)"
        return {"programs": sum(b.program for b in bins), "libraries": sum(not b.program for b in bins),
                "missing": missing, "unchecked": unchecked, "basis": basis}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _check_elf(bins: list[Binary], present, anywhere, libs) -> list[dict]:
    def dirs_of(b: Binary) -> list[str]:
        d = _dir(b.path)
        out = []
        for r in b.rpaths:
            r = r.replace("${ORIGIN}", "$ORIGIN")
            if r.startswith("$ORIGIN"):
                out.append(_join(d, r[len("$ORIGIN"):]))
        return out
    # A program's DT_RPATH (not RUNPATH) is searched for its libraries' needs too.
    inherited = [x for b in bins if b.program and not b.runpath for x in dirs_of(b)]
    out = []
    for b in bins:
        dirs = dirs_of(b) + ([] if b.program else inherited)
        for n in b.needs:
            if any(n in present.get(d, ()) for d in dirs):
                continue
            if NEVER_BUNDLE_LINUX.match(n) or libs is not None and n in libs or libs is None and DESKTOP_LINUX.match(n):
                continue
            if n.lower() in anywhere:
                why = "in the package, but not where it looks (its RPATH: " + (":".join(b.rpaths) or "none") + ")"
            else:
                why = "not in the package, nor on a fresh machine"
            out.append({"file": b.path, "needs": n, "why": why})
    return out


def _check_macho(bins: list[Binary], present, anywhere, libs) -> list[dict]:
    progs = [b for b in bins if b.program]

    def exists(p: str) -> bool:
        return p.rsplit("/", 1)[-1] in present.get(_dir(p), ())

    def subst(path: str, loader: Binary, exe: Binary | None) -> list[str]:
        if path.startswith("@loader_path/"):
            return [_join(_dir(loader.path), path[len("@loader_path/"):])]
        if path.startswith("@executable_path/"):
            rest = path[len("@executable_path/"):]
            exes = [exe] if exe else (progs or [loader])
            return [_join(_dir(e.path), rest) for e in exes]
        return []

    out = []
    for b in bins:
        # The same LC_RPATH twice: macOS 15's dyld refuses to load the file at all.
        for r in sorted({r for r in b.rpaths if b.rpaths.count(r) > 1}):
            out.append({"file": b.path, "needs": r, "why": "an LC_RPATH it has twice: macOS 15 and later won't load it"})
        for n in b.needs:
            if n.startswith(("/usr/lib/", "/System/")):
                continue
            cands: list[str] = []
            if n.startswith(("@loader_path/", "@executable_path/")):
                cands = subst(n, b, b if b.program else None)
            elif n.startswith("@rpath/"):
                rest = n[len("@rpath/"):]
                # Its own LC_RPATHs, and (for a library) those of the programs that load it.
                for owner in [b] + ([] if b.program else progs):
                    for r in owner.rpaths:
                        bases = subst(r.rstrip("/") + "/", owner, owner if owner.program else None) \
                            if r.startswith("@") else []
                        cands += [_join(x, rest) for x in bases]
            if any(exists(c) for c in cands):
                continue
            name = n.rsplit("/", 1)[-1]
            if n.startswith("/"):
                why = "outside the system's folders: not on a fresh Mac"
            elif name.lower() in anywhere:
                why = "in the package, but not where its path says"
            else:
                why = "not in the package"
            out.append({"file": b.path, "needs": n, "why": why})
    return out


def _check_pe(bins: list[Binary], present, anywhere, libs) -> list[dict]:
    # The loader looks beside the program first: a DLL anywhere in the package may be loaded by a
    # program in another folder, which is where its own imports are looked for.
    exe_dirs = {_dir(b.path) for b in bins if b.program}
    out = []
    for b in bins:
        # A Python extension, or a DLL in a wheel: Python and its runtime are there, and the
        # package adds its own folders to the DLL search (os.add_dll_directory).
        pyd = b.path.lower().endswith(".pyd") or ".whl!/" in b.path.lower()
        here = {x.lower() for x in present.get(_dir(b.path), ())}
        app = {x.lower() for d in exe_dirs for x in present.get(d, ())}
        for n in b.needs:
            low = n.lower()
            if WINDOWS_DLLS.match(n) or low in here or low in app:
                continue
            if pyd and (PYTHON_DLLS.match(n) or low in anywhere):
                continue
            why = ("Microsoft's C runtime: not on a fresh Windows (link it in: /MT, or +crt-static for Rust)"
                   if re.match(r"^(vcruntime|msvcp|concrt|vcomp)\d+", low) else
                   "in the package, but not beside it" if low in anywhere else
                   "not in the package, nor a DLL every Windows has")
            out.append({"file": b.path, "needs": n, "why": why})
    return out


def describe(r: dict) -> list[str]:
    """The check in lines, for the log."""
    if not r["programs"] and not r["libraries"]:
        return ["package: not looked into: " + ", ".join(r["unchecked"][:10])] if r["unchecked"] else []
    what = f"{r['programs']} program{'s' * (r['programs'] != 1)}, {r['libraries']} librar{'ies' if r['libraries'] != 1 else 'y'}"
    if not r["missing"]:
        lines = [f"package: {what}; every library they link is in the package or on a fresh machine"
                 + (f" ({r['basis']})" if r["basis"] else "")]
    else:
        lines = [f"package: {what}; {len(r['missing'])} librar{'ies' if len(r['missing']) != 1 else 'y'} "
                 "a fresh machine wouldn't find" + (f" (Linux: {r['basis']})" if r["basis"] else "") + ":"]
        for m in r["missing"][:30]:
            lines.append(f"  {m['file']} needs {m['needs']}: {m['why']}")
        if len(r["missing"]) > 30:
            lines.append(f"  and {len(r['missing']) - 30} more (run.json: package_check)")
    if r["unchecked"]:
        lines.append("package: not looked into: " + ", ".join(r["unchecked"][:10])
                     + (f" and {len(r['unchecked']) - 10} more" if len(r["unchecked"]) > 10 else ""))
    return lines
