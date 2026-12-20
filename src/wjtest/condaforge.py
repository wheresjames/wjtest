"""conda-forge through micromamba: the package source of environments on a host (toolsets.py's
conda families). micromamba is the catalog's pinned download (its `micromamba` entry), checked
against its sha256 and kept in downloads/; its root prefix (conda-forge's index, the package
cache) is cache/conda-forge/ under wjtest's home, shared by every environment on this computer."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import urllib.request
from pathlib import Path

from . import config, toolsets

CHANNEL = "conda-forge"
# conda-forge's platform for a conda family on an architecture.
PLATFORMS = {("conda-linux", "amd64"): "linux-64", ("conda-linux", "arm64"): "linux-aarch64",
             ("conda-macos", "amd64"): "osx-64", ("conda-macos", "arm64"): "osx-arm64",
             ("conda-windows", "amd64"): "win-64"}
# The platforms tools/check-toolsets looks names up on: each host system's most common one.
CHECKED = {"conda-linux": "linux-64", "conda-macos": "osx-arm64", "conda-windows": "win-64"}


def platform(family: str, arch: str) -> str:
    """conda-forge's platform name; ValueError when there's none for that family and arch."""
    p = PLATFORMS.get((family, arch))
    if not p:
        raise ValueError(f"conda-forge has no platform for {family} on {arch}")
    return p


def root(layout: config.Layout | None = None) -> Path:
    """micromamba's root prefix: conda-forge's index and the package cache."""
    return (layout or config.Layout()).root / "cache" / "conda-forge"


def micromamba(layout: config.Layout | None = None, arch: str = "") -> Path:
    """The pinned micromamba for this computer (the catalog's micromamba entry on Linux, its
    [micromamba.macos] table on a Mac), downloaded and checked once. RuntimeError on Windows (not
    pinned yet), for an architecture without a pin, and on a mismatched checksum."""
    from .host import hostos
    if hostos.WINDOWS:
        raise RuntimeError("micromamba isn't pinned for Windows yet")
    system = "macos" if hostos.MACOS else "linux"
    t = toolsets.entry("micromamba", "macos" if hostos.MACOS else "")
    arch = arch or {"x86_64": "amd64", "aarch64": "arm64"}.get(hostos.host_arch(), hostos.host_arch())
    sha = (t.get("sha256") or {}).get(arch)
    if not sha:
        raise RuntimeError(f"micromamba isn't pinned for {system} on {arch}")
    layout = layout or config.Layout()
    # A folder per version: activation scripts call it by its name (MAMBA_EXE must be "micromamba").
    f = layout.downloads / f"micromamba-{t['version']}-{system}-{arch}" / "micromamba"
    if f.exists():
        return f
    url = toolsets.mirrored(t["url"].format(version=t["version"], arch=t["arch_names"][arch]))
    with urllib.request.urlopen(url, timeout=120) as r:
        blob = r.read()
    got = hashlib.sha256(blob).hexdigest()
    if got != sha:
        raise RuntimeError(f"micromamba from {url}: sha256 {got}, expected {sha}")
    f.parent.mkdir(parents=True, exist_ok=True)
    part = f.with_name(f.name + ".part")
    part.write_bytes(blob)
    part.chmod(0o755)
    part.rename(f)
    return f


# What conda-forge's activation scripts and wrappers (mvn, pwsh) call without having it themselves:
# a basic system's utilities, linked into a folder of their own so a check's PATH has these and
# nothing else of the computer's (its cmake can't pass for the environment's).
BASICS = ("sh", "bash", "env", "basename", "dirname", "uname", "expr", "ls", "cat", "cp", "mv", "rm", "mkdir",
          "rmdir", "ln", "chmod", "readlink", "realpath", "sed", "grep", "egrep", "fgrep", "awk", "tr", "head", "tail",
          "cut", "sort", "uniq", "wc", "tee", "diff", "cmp", "comm", "paste", "printf", "echo", "seq", "od", "base64",
          "find", "xargs", "touch", "date", "sleep", "id", "whoami", "hostname", "which", "mktemp", "test", "true",
          "false", "stat", "du", "df", "ps", "kill", "nproc", "getconf", "patch", "file",
          "md5", "md5sum", "sha1sum", "bzip2", "xz", "gunzip", "zip",
          "vm_stat", "sysctl", "sw_vers",         # macOS's: what CMake and activation ask the system
          "curl", "tar", "gzip", "unzip", "yes", "shasum", "sha256sum")   # a host installer's (host-lib.sh)


def basics(d: Path) -> Path:
    """A folder of links to this computer's basic utilities (BASICS that it has). A link to
    one the computer no longer has is removed, or made again where it is now."""
    import shutil
    d.mkdir(parents=True, exist_ok=True)
    for n in BASICS:
        p = d / n
        if p.is_symlink() and not p.exists():
            p.unlink()
        if (w := shutil.which(n)) and not p.exists():
            p.symlink_to(w)
    return d


def env(layout: config.Layout | None = None) -> dict[str, str]:
    """The environment micromamba runs with: its root prefix wjtest's, and none of the user's
    conda settings (a .condarc, CONDA_PREFIX) taken in. Its own files stay under that prefix
    too: the package cache (pkgs/), and HOME there (home/), where it records each environment
    it makes (~/.conda/environments.txt) and caches. A command in an environment gets the
    user's HOME (hostenvs.environ)."""
    out = {k: v for k, v in os.environ.items() if not k.startswith(("CONDA", "MAMBA"))}
    r = root(layout)
    out["MAMBA_ROOT_PREFIX"] = str(r)
    out["CONDA_PKGS_DIRS"] = str(r / "pkgs")
    out["HOME"] = str(r / "home")
    out["CONDARC"] = os.devnull
    return out


def search(names: list[str], plat: str, layout: config.Layout | None = None) -> dict[str, str]:
    """{name: newest version, or "" when conda-forge hasn't it on that platform}. The first
    lookup of a platform fetches its index (a few hundred MB, about a minute)."""
    mm, e = str(micromamba(layout)), env(layout)
    out = {}
    for n in names:
        r = subprocess.run([mm, "search", "-c", CHANNEL, "--override-channels", "--platform", plat, "--json", n],
                           capture_output=True, text=True, env=e)
        try:
            hits = [x for x in json.loads(r.stdout)["result"]["pkgs"] if x["name"] == n]
        except (ValueError, KeyError, TypeError):
            raise RuntimeError(f"micromamba search {n} on {plat}: {(r.stderr or r.stdout).strip()[-300:]}") from None
        out[n] = str(hits[0]["version"]) if hits else ""
    return out
