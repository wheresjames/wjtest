"""Toolsets: common build tools, languages, packaging and environments, as groups of packages
under each package family's names, or an installer of wjtest's (recipes/toolsets.toml,
recipes/toolsets/*.sh). A container blueprint names the ones it wants ([system]
toolsets = ["c", "cmake"]); they're resolved for its family, distribution and architecture when
its base's Dockerfile is made, so the blueprint says what it has, not how each distribution
spells it.

An entry is installed by packages where its family has them (`packages`, or the family's own
list), else by its `script` (a pinned download, checked against its sha256). Neither: not
available there.

On a host (this computer, a node), toolsets come from conda-forge instead, into a folder of
wjtest's (an environment on the host): the conda families, one per host system, take an entry's
`conda` names (`conda_<system>` where that system's differ; [] where it hasn't one), never the
distributions' `packages`. `requires` brings other toolsets with it; `libc`, `arch` and `distros` narrow
where it's offered; `path`, `env` and `profile` are what it adds to the image; `check` is run
after the build."""

from __future__ import annotations

import functools
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from . import RECIPES

FAMILIES = ("apt", "dnf", "zypper", "pacman", "apk")
# VMs' other systems: no packages, and only what an entry's own table for them says (entry()).
SYSTEMS = {"windows": "Windows", "macos": "macOS"}
ALL_FAMILIES = (*FAMILIES, *SYSTEMS)
# Hosts' environments: conda-forge's packages, per host system (conda_<system> overrides conda).
CONDA = {"conda-linux": "linux", "conda-macos": "macos", "conda-windows": "windows"}
PREFIXES = {"windows": "C:\\tools\\{id}"}          # where an installer puts its tool; else /opt/<id>
ARCHES = ("amd64", "arm64")
SCRIPTS = RECIPES / "toolsets"
ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")
# A package name as the user gives one (Other packages): a distribution's name, maybe with a
# version (apt's name=1.2, apk's name=1.2-r0, dnf's name-1.2); never a shell word of its own.
PACKAGE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.+_:@=<>~#-]{0,127}\*?$")
# What a script toolset's download needs on each family, installed with the packages.
FETCH = {"apt": ["curl", "ca-certificates", "tar", "gzip"], "dnf": ["tar", "gzip"], "zypper": ["curl", "tar", "gzip"],
         "pacman": ["curl", "tar", "gzip"], "apk": ["curl", "tar"]}


@functools.cache
def builtin_catalog() -> dict[str, dict]:
    """wjtest's own toolsets: {id: entry}, in the file's order (docs: the file's header)."""
    return tomllib.loads((RECIPES / "toolsets.toml").read_text())


def catalog() -> dict[str, dict]:
    """Every toolset: the built-in ones, then the user's (usertoolsets.py: this computer's own,
    and those a request from another computer brought)."""
    from . import usertoolsets
    custom = usertoolsets.entries()
    return {**builtin_catalog(), **custom} if custom else builtin_catalog()


def script_path(tid: str, name: str) -> Path:
    """A toolset's script: recipes/toolsets/'s, or a user toolset's own folder's."""
    from . import usertoolsets
    return usertoolsets.script_path(tid, name) or SCRIPTS / name


def entry(tid: str, family: str = "") -> dict | None:
    """A toolset as it is on a family: the catalog's entry on Linux; on Windows and macOS its label
    and group with its own table for that system, and nothing of Linux's. On a host (a conda
    family) the entry with its conda names, or its own table there ([<id>.conda-macos]: a
    download installed into the environment, host_table) when it has one."""
    t = catalog().get(tid)
    if t is None or (family not in SYSTEMS and not host_table(tid, family)):
        return t
    return {"label": t["label"], "group": t["group"], **(t.get(family) or {})}


def host_table(tid: str, family: str) -> bool:
    """The toolset has its own table for this host family: a download its script installs into
    the environment's folder, as the user (paths and variables relative to the environment)."""
    return family in CONDA and isinstance((catalog().get(tid) or {}).get(family), dict)


def _listed(table: dict, family: str) -> list[str] | None:
    """A {packages, <family>} table's packages on a family: the family's own list (empty: not
    there), else `packages`; None when neither says. A conda family: conda_<system>, else
    `conda`, never `packages` (conda-forge's names are its own)."""
    if family in CONDA:
        own = table.get(f"conda_{CONDA[family]}", table.get("conda"))
        return None if own is None else list(own)
    if family in table:
        return list(table[family])
    return list(table["packages"]) if table.get("packages") else None


def method(tid: str, family: str) -> str | None:
    """How a toolset is installed on a family: "packages", "script", or None (not there)."""
    t = entry(tid, family)
    if t is None:
        return None
    if family in SYSTEMS:
        return "script" if t.get("script") else None
    if host_table(tid, family):
        return "script" if t.get("script") else None
    pk = _listed(t, family)
    if family in CONDA:
        return "packages" if pk else None
    if pk:
        return "packages"
    if pk is None and t.get("script"):
        return "script"
    return None


def packages(tid: str, family: str, packaged_only: bool = False) -> list[str] | None:
    """A toolset's packages on a family: its own, or for an installer what it needs first (its
    `deps`, and what the download needs); None when it isn't available there (packaged_only:
    or isn't installed by packages there)."""
    m = method(tid, family)
    if m == "script" and family in CONDA:            # what its script needs from conda-forge first
        return None if packaged_only else list((entry(tid, family) or {}).get("conda") or [])
    if m == "packages":
        return _listed(catalog()[tid], family)
    if m == "script" and family in SYSTEMS:
        return None if packaged_only else []
    if m == "script" and not packaged_only:
        return [*(_listed(catalog()[tid].get("deps") or {}, family) or []), *FETCH[family]]
    return None


def note(tid: str, family: str) -> str:
    t = entry(tid, family) or {}
    return str(t.get(f"note_{family}") or t.get("note") or "")


def why_not(tid: str, family: str, distro: str = "", arch: str = "") -> str:
    """Why a toolset can't be had here ("" when it can): its family, its C library, the
    architecture, the distribution."""
    t = entry(tid, family)
    if t is None:
        return f"unknown toolset {tid}"
    if method(tid, family) is None:
        return f"not on {SYSTEMS.get(family, family)}"
    if t.get("libc") == "glibc" and family == "apk":
        return "glibc only: not on Alpine (musl)"
    # An installer's download exists for its arches (amd64 and arm64 unless it says); packages
    # for whatever the distribution builds.
    arches = t.get("arch") or (ARCHES if method(tid, family) == "script" else None)
    if arch and arches and arch not in arches:
        return f"{', '.join(arches)} only"
    if distro and t.get("distros") and distro not in t["distros"]:
        return f"{', '.join(t['distros'])} only"
    return ""


def why_not_together(ids: list[str], family: str, distro: str = "", arch: str = "") -> str:
    """Why these toolsets (with those they require) can't be had together on a family ("": they
    can): one not available there, two that can't be together, one that needs another not among them."""
    ids = with_required([i.split("=")[0] for i in ids], family)
    unknown = [t for t in ids if t not in catalog()]
    if unknown:
        return f"unknown toolset{'s' if len(unknown) > 1 else ''} {', '.join(unknown)}"
    if why := clash(ids):
        return why
    bad = [f"{catalog()[t]['label']} ({w})" for t in ids if (w := why_not(t, family, distro, arch))]
    if bad:
        return f"not available here: {', '.join(bad)}"
    for t in ids:
        one = (entry(t, family) or {}).get("needs_one_of") or []
        if one and not set(one) & set(ids):
            return (f"{catalog()[t]['label']} needs {' or '.join(one)} in the environment too "
                    f"({entry(t, family).get('note') or 'it needs what they bring'})")
    return ""


def with_required(ids: list[str], family: str = "") -> list[str]:
    """These toolsets and those they require, each after what it requires, each once."""
    out: list[str] = []

    def add(tid: str, seen: tuple[str, ...]) -> None:
        if tid in out or tid in seen:
            return
        for r in (entry(tid, family) or {}).get("requires", []):
            add(r, (*seen, tid))
        out.append(tid)
    for t in ids:
        add(t, ())
    return out


def clash(ids: list[str]) -> str:
    """Why these toolsets can't be in one environment ("": they can)."""
    for a in ids:
        for e in [entry(a, f) or {} for f in SYSTEMS]:
            for b in e.get("conflicts", []):
                if b in ids:
                    return f"{catalog()[a]['label']} and {catalog()[b]['label']} can't be in one environment: choose one"
    return ""


def licenses(ids: list[str], family: str = "") -> list[dict]:
    """The licenses to check before having these toolsets (and those they bring) on a family, or
    on any system ("": not known yet): [{id, label, note, url}], each once."""
    out: list[dict] = []
    for fam in [family] if family else ["", *SYSTEMS]:
        for tid in with_required([t for t in ids if t in catalog()], fam):
            e = entry(tid, fam) or {}
            if e.get("license") and not any(x["id"] == tid and x["url"] == e["license"] for x in out):
                out.append({"id": tid, "label": e["label"], "note": str(e.get("license_note") or ""), "url": e["license"]})
    return out


def license_text(x: dict) -> str:
    return f"{x['label']}: check that its license permits this use. {x['note'] + ' ' if x['note'] else ''}{x['url']}"


def needs_licences(ids: list[str], family: str = "") -> list[str]:
    """The licences (licenses.py) these toolsets, and those they bring, can't be installed
    without: each one's `accept`."""
    out: list[str] = []
    bare = [t.split("=")[0] for t in ids]           # qt6=6.12.*: a version asked for
    for tid in with_required([t for t in bare if t in catalog()], family):
        lic = str((entry(tid, family) or {}).get("accept") or "")
        if lic and lic not in out:
            out.append(lic)
    return out


def need_licences(ids: list[str], family: str = "") -> None:
    """Before a layer with these toolsets is built (one there already is used as it is): their
    licences accepted, or asked for (licenses.need); licenses.Needed, a ValueError, if not."""
    from . import licenses
    licenses.need(needs_licences(ids, family))


@dataclass
class Step:
    """A script toolset's step in the base build."""
    id: str
    script: str                               # its file under recipes/toolsets/
    env: dict[str, str]                       # what the script is given
    restart: bool = False                     # it may ask for a restart (Windows)


@dataclass
class Plan:
    """What the toolsets put in an image."""
    ids: list[str] = field(default_factory=list)       # with what they require, in order (no versions)
    pins: dict[str, str] = field(default_factory=dict)  # id -> the version asked for
    packages: list[str] = field(default_factory=list)
    steps: list[Step] = field(default_factory=list)
    path: list[str] = field(default_factory=list)
    env: dict[str, str] = field(default_factory=dict)
    profile: dict[str, str] = field(default_factory=dict)   # id -> its /etc/profile.d line
    checks: list[tuple[str, str]] = field(default_factory=list)   # (id, command)
    # The layers below's toolsets (a stack), with what they require: not installed again, but
    # there for what needs them (vcpkg's libraries need an MSVC, from this layer or one below).
    below: list[str] = field(default_factory=list)
    # A Mac's or Windows machine's environment's own packages (Homebrew's, MSYS2's): installed by
    # that tool's step, or with the tool a layer below has when this one has no step for it.
    own_packages: list[str] = field(default_factory=list)

    def has(self, tid: str) -> bool:
        """The toolset is in the image: installed by this layer or by one below it."""
        return tid in self.ids or tid in self.below


def plan(ids: list[str], family: str, distro: str = "", arch: str = "", have: list[str] | tuple = ()) -> Plan:
    """What these toolsets (and those they require) put in an image of this family, distribution
    and architecture. ValueError naming the ones unknown or not available there, and why. An id
    may ask for a version (qt6=6.12.*): a packaged tool's one package at that
    version, or another download of an installed one. have: the toolsets the layers below already
    have (a stack): they and what they require aren't installed again,
    and count for what these need."""
    from . import versions
    pins = {}
    for x in ids:
        name, v = versions.check(x)
        if v:
            pins[name] = v
    ids = [versions.split(x)[0] for x in ids]
    unknown = [t for t in ids if t not in catalog()]
    if unknown:
        raise ValueError(f"unknown toolset{'s' if len(unknown) > 1 else ''} {', '.join(unknown)} "
                         f"({', '.join(catalog())})")
    below = with_required([versions.split(x)[0] for x in have if versions.split(x)[0] in catalog()], family)
    if why := clash([*ids, *below]):
        raise ValueError(why)
    p = Plan(ids=[t for t in with_required(ids, family) if t not in below], pins={k: v for k, v in pins.items() if k not in below},
             below=below)
    if why := why_not_together([*below, *p.ids], family, distro, arch):
        raise ValueError(why)
    for tid in p.ids:
        t = entry(tid, family)
        own = packages(tid, family) or []
        if tid in pins and method(tid, family) == "packages":
            if len(own) != 1 or pins[tid] == "":
                raise ValueError(f"{tid}={pins[tid]}: {t['label']} is {len(own)} packages on {family} "
                                 f"({' '.join(own)}): give each its version among the packages instead")
            if family in ("pacman",):
                raise ValueError(f"{tid}={pins[tid]}: Arch's pacman has only today's packages")
            own = [f"{own[0]}={pins[tid]}"]
        elif tid in pins and pins[tid] != str(t.get("version", "")):
            from .catalog import toolversions
            t = toolversions.resolve(tid, family, arch or "amd64", pins[tid], t)
        p.packages += [x for x in own if x not in p.packages]
        if method(tid, family) == "script":
            sha = t.get("sha256", "")
            sha = sha.get(arch or "amd64", "") if isinstance(sha, dict) else sha
            names = t.get("arch_names", {})
            url = mirrored(str(t.get("url", "")).format(version=t.get("version", ""), arch=names.get(arch or "amd64", arch or "amd64")))
            prefix = f"opt/{tid}" if family in CONDA else PREFIXES.get(family, "/opt/{id}").format(id=tid)  # CONDA: in the environment
            given = {"ID": tid, "VERSION": str(t.get("version", "")), "URL": url, "SHA256": sha,
                     "PREFIX": prefix, "FAMILY": family, "ARCH": arch or "amd64"}
            if family in SYSTEMS:
                given["STRIP"] = str(t.get("strip", 0))
                given.update({k: str(v) for k, v in (t.get("extra") or {}).items()})
            given.update(_device_vars(tid))
            p.steps.append(Step(tid, t["script"], given, bool(t.get("restart"))))
        if family in CONDA:                      # its own folder's bin: no /opt paths, no profile.d
            own = t.get("path", []) if host_table(tid, family) else t.get("conda_path", [])
            p.path += [x for x in own if x not in p.path]                # relative to the environment
            if host_table(tid, family):
                p.env.update(t.get("env", {}))                           # {prefix}: the environment's
            check = t.get("check_conda", t.get("check"))
            if check:
                p.checks.append((tid, check))
            continue
        p.path += [x for x in t.get("path", []) if x not in p.path]
        p.env.update(t.get("env", {}))
        if t.get("profile"):
            p.profile[tid] = t["profile"]
        if t.get("check"):
            p.checks.append((tid, t["check"]))
    return p


def mirrored(url: str) -> str:
    """An installer's download through this computer's mirror, if it has one for it ([toolsets.mirrors]
    in config.toml: "https://github.com/" = "https://mirror.lab/github/"; the longest prefix wins).
    The pinned sha256 is checked all the same, so a mirror can't change what's installed."""
    from . import config
    mirrors = (config.settings("toolsets") or {}).get("mirrors") or {}
    hit = max((p for p in mirrors if isinstance(p, str) and url.startswith(p)), key=len, default="")
    return str(mirrors[hit]) + url[len(hit):] if hit else url


def resolve(ids: list[str], family: str, distro: str = "", arch: str = "") -> list[str]:
    """The packages of these toolsets on a family (plan()'s), in order, each once."""
    return plan(ids, family, distro, arch).packages


def _lib(script: str) -> str:
    """The helpers an installer sources. macOS has its own: lib.sh is part of Linux layers' keys."""
    if script.endswith(".ps1"):
        return "lib.ps1"
    return "mac-lib.sh" if script.startswith("mac-") else "host-lib.sh" if script.startswith("host-") else "lib.sh"


def script_files(p: Plan, pins: bool = False) -> dict[str, Path]:
    """The files a plan's steps copy into the build: each script and the helpers they share, a
    device toolset's make script (MAKE); and pins.sh when packages are asked for at a version
    (only then: it's part of a layer's name)."""
    out = {lib: SCRIPTS / lib for lib in sorted({_lib(s.script) for s in p.steps})}
    if pins or any("=" in x for x in p.packages):
        out["pins.sh"] = SCRIPTS / "pins.sh"
    for s in p.steps:
        out[s.script] = script_path(s.id, s.script)
        if s.env.get("MAKE"):
            out[s.env["MAKE"]] = script_path(s.id, s.env["MAKE"])
    return out


def _device_vars(tid: str) -> dict[str, str]:
    """A device toolset's step's: its make script and the default preset (mobile/drivers.py)."""
    from .mobile import drivers
    try:
        d = drivers.definition(tid)
    except drivers.DefinitionError:
        return {}
    return drivers.default_vars(d) if d else {}


def listing(family: str | None = None, distro: str = "", arch: str = "") -> list[dict]:
    """The catalog for the UI: [{id, label, group, by_family: {family: packages | [] (installed by
    its installer) | None}, notes, why_not: {family: why}, method: {family}, requires, version,
    size, offered: [{version, name}], default_version}], and with `family` its packages, note and
    why_not there. The families are the containers' and VMs' (ALL_FAMILIES) and the computers'
    own (CONDA: an environment on this computer or a node, on its system and architecture)."""
    out = []
    fams = (*ALL_FAMILIES, *CONDA)

    def arch_of(f: str) -> str:
        if f == "macos" or f == "conda-macos":
            return "arm64"                  # macOS: Apple silicon only
        return arch
    for tid, t in catalog().items():
        meth = {f: method(tid, f) for f in fams}
        row = {"id": tid, "label": t["label"], "group": t["group"], "custom": t.get("_origin", ""),
               "devices": bool(isinstance(t.get("device"), dict)),
               "by_family": {f: (packages(tid, f, packaged_only=True) or [] if meth[f] else None) for f in fams},
               "method": meth,
               "notes": {f: note(tid, f) for f in fams if note(tid, f)},
               "why_not": {f: w for f in fams if (w := why_not(tid, f, "", arch_of(f)))},
               "distros": t.get("distros", []), "requires": t.get("requires", []),
               "version": str(t.get("version", "")) if t.get("script") else "", "size": t.get("size", "")}
        row["licenses"] = {f: {"note": str(e.get("license_note") or ""), "url": e["license"]}
                           for f in fams if meth[f] and (e := entry(tid, f) or {}).get("license")}
        row["conflicts"] = sorted({c for f in SYSTEMS for c in (t.get(f) or {}).get("conflicts", [])})
        row["versions"] = {f: str(t[f].get("version", "")) for f in (*SYSTEMS, *CONDA) if isinstance(t.get(f), dict)}
        row["offered"], row["default_version"] = offered(tid), default_version(tid) if t.get("versions") else ""
        row["sizes"] = {f: str(t[f].get("size", "")) for f in SYSTEMS if t.get(f)}
        if family:
            row["packages"] = row["by_family"][family]
            row["note"] = note(tid, family)
            row["why"] = why_not(tid, family, distro, arch)
        out.append(row)
    return out


def offered(tid: str) -> list[dict]:
    """The versions a toolset declares it can have ([{version, name}], newest first; `versions`
    and `version_names` in its entry), [] when it takes any version its source has."""
    t = catalog().get(tid) or {}
    names = t.get("version_names") or {}
    return [{"version": str(v), "name": str(names.get(str(v)) or v)} for v in t.get("versions") or []]


def default_version(tid: str) -> str:
    """The version a toolset has when none is asked for: its entry's `version`."""
    return str((catalog().get(tid) or {}).get("version") or "")


def host_family() -> str:
    """This computer's conda family (its environments on the host)."""
    from .host import hostos
    return "conda-windows" if hostos.WINDOWS else "conda-macos" if hostos.MACOS else "conda-linux"


def build_arch() -> str:
    """The architecture container images are built for here: WJTEST_CONTAINER_PLATFORM's, else
    this machine's (amd64 | arm64)."""
    from .host import hostos
    from .providers.container import platform
    p = platform()
    m = p.rsplit("/", 1)[-1] if p else hostos.host_arch()
    return {"x86_64": "amd64", "aarch64": "arm64"}.get(m, m)
