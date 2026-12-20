"""What a build makes, by kind: the system it's for, and how it's installed
with nobody at the screen. installcheck installs each kind; a recipe's [install] picks the file
per system and may give an installer's arguments.

    linux    .deb .rpm .AppImage .flatpak .snap, and archives (.tar.gz .tar.xz .zip) unpacked
             into ~/Applications/<name>
    windows  .msi (msiexec /qn), .exe (Inno Setup: /VERYSILENT; NSIS: /S; others: [install]
             args), .zip unpacked into %LOCALAPPDATA%\\Programs\\<name>
    macos    .pkg (installer), .dmg (its .app copied to /Applications), .zip with an .app
"""

from __future__ import annotations

import fnmatch
import re
from pathlib import Path

KINDS = {".deb": ("linux", "deb"), ".rpm": ("linux", "rpm"), ".appimage": ("linux", "appimage"),
         ".flatpak": ("linux", "flatpak"), ".flatpakref": ("linux", "flatpak"), ".snap": ("linux", "snap"),
         ".msi": ("windows", "msi"), ".exe": ("windows", "exe"),
         ".pkg": ("macos", "pkg"), ".dmg": ("macos", "dmg"), ".apk": ("android", "apk"),
         ".tar.gz": ("", "tar"), ".tgz": ("", "tar"), ".tar.xz": ("", "tar"), ".tar.bz2": ("", "tar"),
         ".tar.zst": ("", "tar"), ".zip": ("", "zip")}
SILENT = {"inno": "/VERYSILENT /SUPPRESSMSGBOXES /NORESTART /SP-", "nsis": "/S"}
# What each system's installers are, in the order a build's artifacts are picked when [install]
# doesn't say which.
PREFERRED = {"linux": ("appimage", "deb", "rpm", "flatpak", "snap", "tar", "zip"),
             "windows": ("exe", "msi", "zip"), "macos": ("dmg", "pkg", "zip"), "android": ("apk",)}


def ext_of(name: str) -> str:
    low = name.lower()
    return next((e for e in sorted(KINDS, key=len, reverse=True) if low.endswith(e)), "")


def kind_of(name: str) -> tuple[str, str]:
    """(the system it's for, "" when any; its kind), ("", "") when it isn't something installable."""
    return KINDS.get(ext_of(name), ("", ""))


def stem(name: str) -> str:
    """Its name without the extension: the folder an archive is unpacked into."""
    e = ext_of(name)
    return re.sub(r"[^A-Za-z0-9._-]+", "-", name[: -len(e)] if e else name).strip("-") or "app"


def exe_kind(data: bytes) -> str:
    """inno, nsis or "" from the start of a Windows installer (their loaders say who made them)."""
    if b"Inno Setup" in data:
        return "inno"
    if b"Nullsoft" in data or b"NSIS Error" in data:
        return "nsis"
    return ""


def exe_kind_of(path: Path) -> str:
    try:
        with open(path, "rb") as f:
            return exe_kind(f.read(4 << 20))
    except OSError:
        return ""


def install_spec(install: dict, os_: str) -> dict:
    """[install]'s entry for a system: "pattern" or {file, args}, as {file, args}."""
    v = (install or {}).get(os_)
    if isinstance(v, str):
        return {"file": v}
    if isinstance(v, dict):
        return {k: str(v[k]) for k in ("file", "args") if v.get(k)}
    return {}


def pick(files: list[str], os_: str, pattern: str = "") -> str | None:
    """The artifact to install on a system: [install]'s pattern (on the path or its file name),
    else the first of the system's preferred kinds."""
    if pattern:
        hits = [f for f in files if fnmatch.fnmatch(f, pattern) or fnmatch.fnmatch(Path(f).name, pattern)]
        return hits[0] if hits else None
    for k in PREFERRED.get(os_, ()):
        for f in files:
            o, kind = kind_of(f)
            if kind == k and o in ("", os_):
                return f
    return None
