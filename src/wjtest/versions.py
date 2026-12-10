"""Versions of tools and packages: `name=version`, exact or with a trailing `*`.

    cmake              any version: what the source has when the layer is built
    cmake=4.4.2        exactly that one
    cmake=4.4.*        the newest that starts 4.4.
    angle=chromium_7258#2   in the package manager's own spelling (vcpkg's revision after #)

A wildcard is resolved once, when the layer is built, to an exact version that's installed and
recorded. Package managers that only have today's version (pacman, MSYS2, Homebrew) take none."""

from __future__ import annotations

import re

VERSION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.+~:_#-]{0,79}\*?$|^\*$")
# Package lists that can't have a version: their package managers have only today's.
NO_PINS = {"pacman": "Arch's pacman has only today's packages", "windows": "MSYS2 has only today's packages",
           "msys2": "MSYS2 has only today's packages", "macos": "Homebrew has only today's packages"}


def split(item: str) -> tuple[str, str]:
    """(name, version): version "" when none is asked for."""
    name, eq, version = item.partition("=")
    return name, version if eq else ""


def check(item: str, where: str = "") -> tuple[str, str]:
    """split(), with the version checked: ValueError for one that isn't one."""
    name, v = split(item)
    if "=" in item and not v:
        raise ValueError(f"{where}{item}: a version after '=' (cmake=4.4.2, or cmake=4.4.*)")
    if v and (not VERSION_RE.match(v) or "*" in v[:-1]):
        raise ValueError(f"{where}{item}: a version is letters, digits and . + ~ : _ # -, with * only at its end")
    if v == "*":
        raise ValueError(f"{where}{item}: '*' alone is any version: leave the version out")
    return name, v


def is_wild(v: str) -> bool:
    return v.endswith("*")


def matches(spec: str, version: str) -> bool:
    """Whether a version is what a spec asks for: the same, or starting with a wildcard's prefix.
    A distribution's epoch (1:2.3-1) may be left out of the spec."""
    bare = version.split(":", 1)[1] if re.match(r"^\d+:", version) else version
    if is_wild(spec):
        return any(x.startswith(spec[:-1]) for x in (version, bare))
    return spec in (version, bare)


def _key(v: str) -> list:
    """For sorting: a distribution's epoch (1:) first, none being 0; then each part, numbers as numbers."""
    m = re.match(r"^(\d+):(.*)$", v)
    epoch, rest = (int(m[1]), m[2]) if m else (0, v)
    return [(0, epoch)] + [(0, int(p)) if p.isdigit() else (1, p) for p in re.split(r"[.\-+~_#]", rest)]


def pick(spec: str, versions: list[str]) -> str | None:
    """The newest of these that a spec asks for."""
    ok = [v for v in versions if matches(spec, v)]
    return max(ok, key=_key) if ok else None


def pinned(items: list[str]) -> list[str]:
    """The ones of these that ask for a version."""
    return [x for x in items if "=" in x]
