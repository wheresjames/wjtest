"""Blueprints: what a machine's base layer is made from, as files a person can read, change,
save and share.

A blueprint is a directory: `blueprint.toml` (the manifest) and the files it uses: hooks run in
the base build (`hooks/before-desktop.sh`, `hooks/after-base.sh`, a desktop's script), files
copied in for them (`files/`), and replacements for wjtest's own (`base.sh`, `user-data.yaml`).
wjtest's are in recipes/blueprints/ (built in, read-only); a user's in <config>/blueprints/.

A blueprint can extend another (`[blueprint] extends`): its tables merge over the other's (a
list or a value replaces the other's), and its files over the other's files of the same path.
That is a layer: it follows the blueprint it extends; a copy (no `extends`) doesn't.

The providers read machines as GUEST_* settings through the catalog: `entry()` turns a resolved
blueprint into the catalog entry it replaces (recipes/catalog.toml before blueprints), so
machines.settings() and everything after it work as before.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from .. import RECIPES, config, ui

BUILTIN = RECIPES / "blueprints"
FORMAT = 1
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9.-]{0,47}$")
DESKTOP_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")
FILE_RE = re.compile(r"^(base\.sh|user-data\.yaml|Dockerfile|README\.md|hooks/[a-z0-9-]+\.sh|desktops/[a-z0-9-]+/[a-z0-9._-]+"
                     r"|install/[A-Za-z0-9._-]+"
                     r"|files/[A-Za-z0-9._/-]+)$")
MAX_FILES_BYTES = 4 * 1024 * 1024        # they travel in the cloud-init seed
# How wjtest gets in (the catalog entry's `install`): cloud-init in a cloud image or disk; an
# answer file (Windows' unattended install); one line run in it once installed by hand
# (bootstrap); not at all (none: a plain machine, its screen only).
ACCESS = {"cloud-init": "cloud-image", "unattended": "unattended", "bootstrap": "bootstrap", "none": "plain"}
# Which access each source allows.
SOURCE_ACCESS = {"cloud-image": {"cloud-init"}, "disk": {"cloud-init", "bootstrap", "none"},
                 "iso": {"unattended", "bootstrap", "none"}, "container": {"cloud-init"},
                 # A macOS restore image, installed by Virtualization.framework and set up by
                 # typing Setup Assistant, or by a person on its install
                 # screen (bootstrap): url "latest" or an .ipsw's.
                 "ipsw": {"unattended", "bootstrap"}}
OSES = ("linux", "windows", "macos")
SOURCES = set(SOURCE_ACCESS)
FIRMWARE = {"uefi", "uefi-secure", "bios"}
HARDWARE = {"modern", "compatible"}
IMAGE_RE = re.compile(r"^[a-z0-9]+([._/:@-][A-Za-z0-9_.-]+)*$")      # a container image reference
DRIVERS = {"x11", "gnome", "kwin", "labwc"}   # labwc: any wlroots compositor (sway)
NEED_RE = re.compile(r"^[A-Z][A-Z0-9_]{0,63}$")
FAMILIES = {"apt", "dnf", "zypper", "pacman", "apk", "other"}
# Package families wjtest installs with itself: Debian/Ubuntu, Fedora/EL, openSUSE, Arch;
# Alpine (apk) for container targets only. "other": the blueprint's own commands.
KNOWN_FAMILIES = ("apt", "dnf", "zypper", "pacman", "apk")
VM_FAMILIES = ("apt", "dnf", "zypper", "pacman")
# How a blueprint installs packages when wjtest doesn't know its family (family = "other"), or
# to override apt's and dnf's: commands run as root in the guest. The
# packages are appended to `install`; `list` prints "name version" lines (the base's package
# list); `tools` and `desktop_tools` are wjtest's setup's packages under this distribution's
# names (a console machine: rsync and Python; a desktop: the agent's X11 tools too).
PKG_COMMANDS = ("install", "refresh", "clean", "list")
PKG_LISTS = ("tools", "desktop_tools")
# What an inspected image's package manager suggests for a new blueprint: only ever written
# into the user's blueprint (where they can change it), never used by wjtest on its own.
PRESETS = {
    "pacman": {"install": "pacman -S --noconfirm --needed", "refresh": "pacman -Sy --noconfirm",
               "clean": "pacman -Scc --noconfirm", "list": "pacman -Q", "tools": ["rsync", "python"],
               "desktop_tools": ["rsync", "python", "xterm", "xdotool", "wmctrl", "xorg-xprop", "xorg-xwininfo",
                                 "xorg-xdpyinfo", "imagemagick", "python-gobject"], "admin_group": "wheel"},
    "portage": {"install": "emerge --noreplace --quiet-build", "refresh": "emerge-webrsync --quiet",
                "clean": "", "list": "", "tools": ["net-misc/rsync", "dev-lang/python"],
                "desktop_tools": ["net-misc/rsync", "dev-lang/python", "x11-terms/xterm", "x11-misc/xdotool",
                                  "x11-misc/wmctrl", "x11-apps/xprop", "x11-apps/xwininfo", "x11-apps/xdpyinfo",
                                  "media-gfx/imagemagick", "dev-python/pygobject"], "admin_group": "wheel"},
    "apk": {"install": "apk add --no-cache", "refresh": "apk update", "clean": "", "list": "apk info -v",
            "tools": ["rsync", "python3", "sudo"],
            "desktop_tools": ["rsync", "python3", "sudo", "xterm", "xdotool", "wmctrl", "xprop", "xwininfo", "xdpyinfo",
                              "imagemagick", "py3-gobject3"], "admin_group": "wheel"},
    "zypper": {"install": "zypper --non-interactive install --no-recommends", "refresh": "zypper --non-interactive refresh",
               "clean": "zypper clean --all", "list": "rpm -qa --qf '%{NAME} %{VERSION}-%{RELEASE}\\n'",
               "tools": ["rsync", "python3"],
               "desktop_tools": ["rsync", "python3", "xterm", "xdotool", "wmctrl", "xprop", "xwininfo", "xdpyinfo",
                                 "ImageMagick", "python3-gobject"], "admin_group": "wheel"},
}
# Manifest keys that are about the blueprint, not what it builds: not in its content hash.
# extra: listed after the others ("More"), for less common needs; not what it builds.
COSMETIC = {("blueprint", "description"), ("blueprint", "author"), ("blueprint", "licence"), ("blueprint", "extra"),
            ("verified",), ("origin",)}
# Built-in container targets first, in this order (the Docker page's, the CLI's).
# The window systems first (X11, then each Wayland codebase), then xfce on other families. Named
# <distribution>-<desktop>; their former names are aliases (aliases.py).
TARGET_ORDER = ["debian-13-xfce", "debian-13-i3", "ubuntu-24.04-cinnamon", "debian-13-gnome-wayland",
                "debian-13-kde-wayland", "debian-13-sway", "fedora-45-xfce", "arch-xfce",
                "opensuse-leap-16.0-xfce", "alpine-3.23-xfce"]


def user_dir() -> Path:
    return config.config_dir() / "blueprints"


@dataclass
class Blueprint:
    name: str
    dir: Path
    builtin: bool
    own: dict                                  # its own manifest, as written
    manifest: dict = field(default_factory=dict)   # resolved (extends merged in)
    files: dict[str, Path] = field(default_factory=dict)   # resolved: path -> the file
    file_owner: dict[str, str] = field(default_factory=dict)   # path -> the blueprint it comes from
    chain: list[str] = field(default_factory=list)   # itself, then what it extends, ...
    _hash: str = field(default="", repr=False, compare=False)

    @property
    def version(self) -> str:
        return str(self.manifest.get("blueprint", {}).get("version", ""))

    @property
    def kind(self) -> str:
        """container | vm"""
        return "container" if self.manifest.get("source", {}).get("kind") == "container" else "vm"

    @property
    def desktop(self) -> str:
        """A container blueprint's one desktop."""
        return next(iter(self.manifest.get("desktops") or {}), "")

    @property
    def needs(self) -> dict[str, str]:
        return dict(self.manifest.get("needs") or {})

    @property
    def extends(self) -> str:
        return str(self.own.get("blueprint", {}).get("extends", "") or "")

    @property
    def abstract(self) -> bool:
        """A family blueprint (macos, windows): what an OS's versions extend, not a machine of
        its own. Its own say only: not inherited."""
        return bool(self.own.get("blueprint", {}).get("abstract"))

    def content_hash(self) -> str:
        """What the blueprint builds from: the resolved manifest (but its description, author,
        licence and verification) and every file it uses. A change marks the bases made
        from it outdated. Computed once per load (a loaded blueprint doesn't change)."""
        if self._hash:
            return self._hash
        m = {k: v for k, v in self.manifest.items() if (k,) not in COSMETIC}
        m["blueprint"] = {k: v for k, v in m.get("blueprint", {}).items()
                          if ("blueprint", k) not in COSMETIC and k not in ("name", "extends")}
        h = hashlib.sha256(json.dumps(m, sort_keys=True).encode())
        for rel in sorted(self.files):
            if rel == "README.md":
                continue
            h.update(b"\0" + rel.encode() + b"\0" + self.files[rel].read_bytes())
        self._hash = h.hexdigest()
        return self._hash


# ---- finding and loading ------------------------------------------------------------------

def _dirs() -> list[tuple[Path, bool]]:
    return [(user_dir(), False), (BUILTIN, True)]


def names() -> list[str]:
    seen: list[str] = []
    for d, _ in _dirs():
        if d.is_dir():
            for p in sorted(d.iterdir()):
                if (p / "blueprint.toml").is_file() and NAME_RE.match(p.name) and not p.name.endswith(".saving") \
                        and p.name not in seen:
                    seen.append(p.name)
    return sorted(seen)


def of_kind(kind: str) -> list[str]:
    """The blueprints that load and are of that kind (vm | container); container targets with
    the built-ins first, in TARGET_ORDER."""
    out = []
    for n in names():
        try:
            if load(n).kind == kind:
                out.append(n)
        except ui.Fatal:
            continue
    if kind == "container":
        out.sort(key=lambda n: (TARGET_ORDER.index(n) if n in TARGET_ORDER else len(TARGET_ORDER), n))
    return out


def find(name: str) -> tuple[Path, bool] | None:
    for d, builtin in _dirs():
        if (d / name / "blueprint.toml").is_file():
            return d / name, builtin
    return None


def _read(path: Path) -> dict:
    try:
        return tomllib.loads(path.read_text())
    except (OSError, tomllib.TOMLDecodeError) as e:
        ui.die(f"{path}: {e}")


def _own_files(d: Path) -> dict[str, Path]:
    out = {}
    for p in sorted(d.rglob("*")):
        rel = p.relative_to(d).as_posix()
        if p.is_file() and rel != "blueprint.toml" and not any(part.startswith(".") for part in p.relative_to(d).parts):
            out[rel] = p
    return out


def merge(base: dict, over: dict) -> dict:
    """Tables merge; anything else in `over` replaces."""
    out = dict(base)
    for k, v in over.items():
        out[k] = merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


def load(name: str, _seen: tuple[str, ...] = ()) -> Blueprint:
    """A blueprint, resolved: what it extends merged under it. ui.die() when it isn't there,
    doesn't validate, or extends in a circle."""
    if name in _seen:
        ui.die(f"blueprint {name} extends itself ({' -> '.join([*_seen, name])})")
    found = find(name)
    if not found:
        ui.die(f"no blueprint '{name}' ({', '.join(names()) or 'none'})")
    d, builtin = found
    own = _read(d / "blueprint.toml")
    errs = validate(own, layer=bool(own.get("blueprint", {}).get("extends")))
    if errs:
        ui.die(f"blueprint {name} ({d / 'blueprint.toml'}): " + "; ".join(errs))
    bp = Blueprint(name, d, builtin, own)
    parent_name = bp.extends
    if parent_name:
        parent = load(parent_name, (*_seen, name))
        bp.manifest = _extended(parent.manifest, own)
        bp.files = dict(parent.files)
        bp.file_owner = dict(parent.file_owner)
        bp.chain = [name, *parent.chain]
    else:
        bp.manifest = own
        bp.chain = [name]
    for rel, p in _own_files(d).items():
        bp.files[rel] = p
        bp.file_owner[rel] = name
    bp.manifest.setdefault("blueprint", {})["name"] = name
    errs = validate(bp.manifest, files=bp.files, layer=bp.abstract)
    if errs:
        ui.die(f"blueprint {name}: " + "; ".join(errs))
    return bp


# A source's image address: a layer naming its own replaces these whole (they don't mix), and
# keeps the rest of what it extends' says (its kind, a drivers CD).
ADDRESS_KEYS = ("url", "index", "pattern", "file", "image", "sha256", "sha256_url", "aarch64")


def _extended(parent: dict, own: dict) -> dict:
    """A manifest extending `parent`: tables merged; its own image address replacing the
    parent's; `abstract` (a family's) not inherited."""
    m = merge(parent, own)
    osrc = own.get("source") or {}
    if any(osrc.get(k) for k in ("url", "index", "file", "image", "aarch64")):
        m["source"] = {**{k: v for k, v in (parent.get("source") or {}).items() if k not in ADDRESS_KEYS}, **osrc}
    b = m.get("blueprint") or {}
    if b.get("abstract") and not (own.get("blueprint") or {}).get("abstract"):
        m["blueprint"] = {k: v for k, v in b.items() if k != "abstract"}
    return m


def unsaved(name: str, own: dict, own_files: bool = False) -> Blueprint:
    """A blueprint as it would be once saved under `name` (what it extends merged under it), for
    a preview before it is: no files of its own, or (own_files) those of the blueprint saved
    under that name now (its blueprint.toml as edited, the rest as it is). ui.die() as load()
    would."""
    errs = validate(own, layer=bool(own.get("blueprint", {}).get("extends")))
    if errs:
        ui.die(f"blueprint {name}: " + "; ".join(errs))
    bp = Blueprint(name, Path("/nonexistent"), False, own)
    if bp.extends:
        parent = load(bp.extends)
        bp.manifest = _extended(parent.manifest, own)
        bp.files, bp.file_owner, bp.chain = dict(parent.files), dict(parent.file_owner), [name, *parent.chain]
    else:
        bp.manifest, bp.chain = dict(own), [name]
    if own_files and (found := find(name)):
        bp.dir = found[0]
        for rel, p in _own_files(found[0]).items():
            bp.files[rel] = p
            bp.file_owner[rel] = name
    bp.manifest.setdefault("blueprint", {})["name"] = name
    errs = validate(bp.manifest, files=bp.files, layer=bp.abstract)
    if errs:
        ui.die(f"blueprint {name}: " + "; ".join(errs))
    return bp


# ---- validating ---------------------------------------------------------------------------

def _is_list_of_str(v) -> bool:
    return isinstance(v, list) and all(isinstance(x, str) for x in v)


def validate(m: dict, *, layer: bool = False, files: dict | None = None) -> list[str]:
    """What is wrong with a manifest (none: valid). `layer`: only its own part (what it extends
    fills the rest); `files`: also check the scripts it names are there."""
    errs = []
    fmt = m.get("format", m.get("blueprint", {}).get("format", FORMAT))
    if fmt != FORMAT:
        errs.append(f"format {fmt} (this wjtest reads format {FORMAT})")
    bp = m.get("blueprint", {})
    if bp.get("extends") and not NAME_RE.match(str(bp["extends"])):
        errs.append(f"bad extends '{bp['extends']}'")
    if "extra" in bp and not isinstance(bp["extra"], bool):
        errs.append("blueprint extra: true or false")
    src = m.get("source", {})
    if src:
        if src.get("kind", "cloud-image") not in SOURCES:
            errs.append(f"source kind '{src.get('kind')}' (one of {', '.join(sorted(SOURCES))})")
        given = [k for k in ("url", "index", "file") if src.get(k)]
        if len(given) > 1:
            errs.append(f"source: one of url, index (+ pattern), file, not {' and '.join(given)}")
        if src.get("kind") == "container":
            if src.get("image") and not IMAGE_RE.match(str(src["image"])):
                errs.append(f"source image '{src['image']}' is not an image reference")
            if not src.get("image") and not layer:
                errs.append("a container source names its image")
            if src.get("digest") and not re.fullmatch(r"sha256:[0-9a-f]{64}", str(src["digest"])):
                errs.append("source digest must be sha256:<64 hex digits>")
            if any(src.get(k) for k in ("url", "index", "file")):
                errs.append("a container source has an image, not a url, index or file")
        for arch in ARCH_TABLES:
            sub = src.get(arch)
            if sub is None:
                continue
            if not isinstance(sub, dict):
                errs.append(f"source.{arch}: a table (url, index + pattern, sha256, sha256_url)")
                continue
            u = sub.get("url") or sub.get("index") or ""
            if u and not re.match(r"^https://", u) and not sub.get("sha256"):
                errs.append(f"source.{arch} url must be https (or have a sha256): {u}")
            if sub.get("index") and not sub.get("pattern"):
                errs.append(f"source.{arch} index needs a pattern")
        url = src.get("url") or src.get("index") or ""
        if src.get("kind") == "ipsw" and url == "latest":
            url = ""                      # the newest restore image this Mac runs (wjtest-vz latest)
        if url and not re.match(r"^https?://", url):
            errs.append(f"source url must be http(s): {url}")
        if url.startswith("http://") and not src.get("sha256"):
            errs.append("an http:// source needs a sha256 (or use https)")
        if src.get("index") and not src.get("pattern"):
            errs.append("source index needs a pattern")
        if src.get("pattern"):
            try:
                re.compile(src["pattern"])
            except re.error as e:
                errs.append(f"source pattern: {e}")
            if len(src["pattern"]) > 200:
                errs.append("source pattern longer than 200 characters")
        if src.get("file") and not str(src["file"]).startswith("/"):
            errs.append(f"source file must be an absolute path on the node: {src['file']}")
        if src.get("sha256") and not re.fullmatch(r"[0-9a-f]{64}", str(src["sha256"])):
            errs.append("source sha256 must be 64 hex digits")
        if src.get("sha256_url") and not re.match(r"^https://", str(src["sha256_url"])):
            errs.append("source sha256_url must be https")
    elif not layer:
        errs.append("no [source]")
    acc = m.get("access", {})
    if acc and acc.get("kind", "cloud-init") not in ACCESS:
        errs.append(f"access kind '{acc.get('kind')}' (one of {', '.join(ACCESS)})")
    akind = acc.get("kind", "cloud-init")
    if not layer and src and akind not in SOURCE_ACCESS.get(src.get("kind", "cloud-image"), {akind}):
        errs.append(f"a {src.get('kind', 'cloud-image')} source is reached by "
                    f"{' or '.join(sorted(SOURCE_ACCESS[src.get('kind', 'cloud-image')]))}, not {akind}")
    if not layer and akind == "unattended" and m.get("system", {}).get("os", "linux") not in ("windows", "macos"):
        errs.append("unattended installs are Windows' and macOS's for now (Linux answer files: bootstrap by hand meanwhile)")
    if not layer and (src.get("kind") == "ipsw") != (m.get("system", {}).get("os") == "macos"):
        errs.append("macOS machines come from an ipsw source, and an ipsw source is macOS")
    if src.get("drivers") and not re.match(r"^https://", str(src["drivers"])):
        errs.append("source drivers must be an https URL (an ISO attached to the install)")
    if "firmware" in m.get("system", {}) and m["system"]["firmware"] not in FIRMWARE:
        errs.append(f"system firmware '{m['system']['firmware']}' ({', '.join(sorted(FIRMWARE))})")
    if "hardware" in m.get("system", {}) and m["system"]["hardware"] not in HARDWARE:
        errs.append(f"system hardware '{m['system']['hardware']}' ({', '.join(sorted(HARDWARE))})")
    sysm = m.get("system", {})
    os_ = sysm.get("os", "linux")
    if os_ not in OSES:
        errs.append(f"system os '{os_}' ({', '.join(OSES)})")
    if os_ == "linux" and (sysm or not layer):
        fam = sysm.get("family")
        if fam is None and not layer and akind not in ("bootstrap", "none"):
            errs.append("system family missing (apt, dnf, zypper or pacman)")      # bootstrap: it reports its own
        elif fam is not None and fam not in FAMILIES:
            errs.append(f"family '{fam}' isn't one wjtest knows ({', '.join(KNOWN_FAMILIES)}, or other with its own install commands)")
        elif fam == "apk" and src.get("kind") != "container" and not layer:
            errs.append("family apk (Alpine) is for container targets; an Alpine VM is family other, with its install commands")
    for k in ("repos", "packages", "profile", *PKG_LISTS):
        if k in sysm and not _is_list_of_str(sysm[k]):
            errs.append(f"system {k} must be a list of strings")
    if _is_list_of_str(sysm.get("profile", [])) and any("\n" in x for x in sysm.get("profile", [])):
        errs.append("system profile: one line each (shell lines for /etc/profile.d)")
    if sysm.get("profile") and src.get("kind") not in (None, "container") and not layer:
        errs.append("system profile is for container blueprints (Docker images)")
    if "toolsets" in sysm:
        errs.append("system toolsets: blueprints don't list tools. Put them in an environment instead "
                    "(the Environments page, or wjtest env set <name> <tools> --on <image>)")
    if src.get("kind") == "container" and not layer and _is_list_of_str(sysm.get("packages", [])):
        from ..toolsets import PACKAGE_RE
        bad = [p for p in sysm.get("packages", []) if not PACKAGE_RE.match(p)]
        if bad:
            errs.append(f"system packages: {', '.join(map(repr, bad))} aren't package names")
    for k in (*PKG_COMMANDS, "admin_group"):
        if k in sysm and (not isinstance(sysm[k], str) or "\n" in sysm[k] or len(sysm[k]) > 500):
            errs.append(f"system {k}: one line (a command run as root in the guest)")
    if sysm.get("admin_group") and not re.fullmatch(r"[a-z_][a-z0-9_-]{0,31}", sysm["admin_group"]):
        errs.append(f"system admin_group '{sysm['admin_group']}' is not a group name")
    if not layer and sysm.get("family") == "other" and not sysm.get("install"):
        if any((d or {}).get("packages") for d in (m.get("desktops") or {}).values()) or sysm.get("packages"):
            errs.append("family 'other' installs packages with [system] install (e.g. \"pacman -S --noconfirm --needed\")")
    for k in ("disk", "memory"):
        if k in sysm and not re.fullmatch(r"\d+[MG]", str(sysm[k])):
            errs.append(f"system {k} '{sysm[k]}' (like 32G)")
    for dname, dsk in (m.get("desktops") or {}).items():
        if not DESKTOP_RE.match(dname):
            errs.append(f"bad desktop name '{dname}'")
        if not isinstance(dsk, dict):
            errs.append(f"desktop {dname} must be a table")
            continue
        if "packages" in dsk and not _is_list_of_str(dsk["packages"]):
            errs.append(f"desktop {dname} packages must be a list of strings")
        for k in dsk:
            if k.startswith("packages_") and not _is_list_of_str(dsk[k]):
                errs.append(f"desktop {dname} {k} must be a list of strings")
            elif k.startswith("packages_") and k.removeprefix("packages_") not in (*KNOWN_FAMILIES, "aarch64"):
                errs.append(f"desktop {dname} {k}: packages_<family> ({', '.join(KNOWN_FAMILIES)}) or packages_aarch64")
        if dsk.get("default") not in (None, "x11", "wayland"):
            errs.append(f"desktop {dname} default '{dsk['default']}' (x11 or wayland)")
        for key in ("script", "wm"):
            if files is not None and dsk.get(key) and dsk[key] not in files:
                errs.append(f"desktop {dname} {key} {dsk[key]} isn't in the blueprint")
        if "fixes" in dsk and not _is_list_of_str(dsk["fixes"]):
            errs.append(f"desktop {dname} fixes must be a list of commands")
        if "env" in dsk and (not isinstance(dsk["env"], dict) or not all(
                re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", k) and isinstance(v, str) for k, v in dsk["env"].items())):
            errs.append(f"desktop {dname} env must be NAME = \"value\" pairs")
        if dsk.get("driver") not in (None, *DRIVERS):
            errs.append(f"desktop {dname} driver '{dsk['driver']}' ({', '.join(sorted(DRIVERS))})")
    if src.get("kind") == "container" and sysm.get("family") == "other":
        errs.append(f"container targets are one of {', '.join(KNOWN_FAMILIES)} (wjtest's setup image installs with them)")
    if src.get("kind") == "container" and not layer:
        # One desktop, or none: an image to run things in and get a shell (wjtest run, wjtest
        # term), with no session for test runs and checks.
        if len(m.get("desktops") or {}) > 1:
            errs.append("a container blueprint has one desktop, or none")
        elif not m.get("desktops"):
            pass
        elif files is not None and not next(iter(m["desktops"].values())).get("wm") and "Dockerfile" not in files:
            errs.append("a container blueprint's desktop names its wm script (how the session starts it)")
    if "distro" in sysm and not re.fullmatch(r"[a-z0-9][a-z0-9.-]{0,47}", str(sysm["distro"])):
        errs.append(f"system distro '{sysm['distro']}' (like debian-13)")
    for k, v in (m.get("needs") or {}).items():
        if not NEED_RE.match(k) or not isinstance(v, str):
            errs.append(f"needs {k}: an UPPER_CASE name and what it is")
    if files is not None:
        for rel in files:
            if not FILE_RE.match(rel):
                errs.append(f"file {rel}: not a place a blueprint has files (hooks/, desktops/<d>/, files/, base.sh, "
                            "user-data.yaml, Dockerfile, README.md)")
        if sum(p.stat().st_size for p in files.values()) > MAX_FILES_BYTES:
            errs.append(f"its files add up to more than {MAX_FILES_BYTES // 1024 // 1024} MiB")
    for k, v in (m.get("settings") or {}).items():
        if not re.fullmatch(r"[a-z][a-z0-9_]*", k) or isinstance(v, (dict, list)):
            errs.append(f"settings {k}: a lowercase name and a plain value")
    if files is not None:
        errs += install_problems(m, files, family=layer)
    return errs


# ---- the install files' contract ----------------------------------------
# What wjtest reads from a macOS or Windows blueprint's install/ (its own or what it extends'),
# and what it fills in. A family blueprint (abstract) needn't have them all; what it has must
# still be right.
MACOS_VALUES = ("user", "full_name", "password", "bootstrap")
WINDOWS_VALUES = ("GUEST", "IMAGE_INDEX")
def _text(f) -> str | None:
    try:
        return f.read_text() if isinstance(f, Path) else str(f)
    except (OSError, UnicodeDecodeError):
        return None


def install_problems(m: dict, files: dict, *, family: bool = False) -> list[str]:
    """What's wrong with a macOS or Windows blueprint's install/ files: missing (but in a family
    blueprint), not parsing, or using values wjtest doesn't fill in."""
    from ..screen import keyseq
    os_ = (m.get("system") or {}).get("os", "linux")
    settings = m.get("settings") or {}
    access = (m.get("access") or {}).get("kind", "cloud-init")
    errs = []
    if os_ == "macos":
        provision = str(settings.get("provision", "")).lower() in ("1", "true", "yes")
        need = {"install/recovery.toml": "recoveryOS's typed steps (System Integrity Protection off)"}
        if access == "unattended":
            need["install/setup.toml"] = "Setup Assistant's typed answers"
        if provision:
            need["install/provisioned.toml"] = "the steps on a provisioned first login"
        for rel, what in need.items():
            if rel not in files and not family:
                errs.append(f"{rel} missing: {what} (a macOS blueprint has it, or extends one that does: macos)")
        for rel in ("install/setup.toml", "install/provisioned.toml", "install/recovery.toml"):
            if rel not in files:
                continue
            text = _text(files[rel])
            try:
                import tomllib as _t
                steps = (_t.loads(text or "").get("step") or [])
                if not steps:
                    raise keyseq.RecipeError("no [[step]]")
                for s in steps:
                    keyseq.parse(str(s.get("keys", "")))
            except (keyseq.RecipeError, _t.TOMLDecodeError) as e:
                errs.append(f"{rel}: {e}")
                continue
            unknown = sorted(set(re.findall(r"\{([A-Za-z_]+)\}", text or "")) - set(MACOS_VALUES))
            if unknown:
                errs.append(f"{rel}: {{{unknown[0]}}} isn't a value wjtest fills in ({', '.join('{' + v + '}' for v in MACOS_VALUES)})")
            if rel != "install/recovery.toml" and "{bootstrap}" not in (text or ""):
                errs.append(f"{rel}: no step types {{bootstrap}}, the command that lets wjtest in")
    elif os_ == "windows" and access == "unattended":
        for rel, what in (("install/autounattend.xml", "Windows Setup's answer file"),
                          ("install/provision.ps1", "the first login's setup")):
            if rel not in files and not family:
                errs.append(f"{rel} missing: {what} (a Windows blueprint has it, or extends one that does: windows)")
        if "install/autounattend.xml" in files:
            import xml.etree.ElementTree as ET
            text = _text(files["install/autounattend.xml"]) or ""
            unknown = sorted(set(re.findall(r"@([A-Z_]+)@", text)) - set(WINDOWS_VALUES))
            if unknown:
                errs.append(f"install/autounattend.xml: @{unknown[0]}@ isn't a value wjtest fills in "
                            f"({', '.join('@' + v + '@' for v in WINDOWS_VALUES)})")
            try:
                ET.fromstring(text.replace("@GUEST@", "g").replace("@IMAGE_INDEX@", "1").encode())
            except ET.ParseError as e:
                errs.append(f"install/autounattend.xml: not well-formed XML ({e})")
    return errs


# ---- the catalog entry a blueprint stands for -----------------------------------------------

ARCH_TABLES = ("aarch64",)        # [source.<arch>]: an image for another CPU than x86_64

def entry(bp: Blueprint) -> dict:
    """The catalog entry (recipes/catalog.toml's shape) of a resolved blueprint."""
    m = bp.manifest
    b, src, acc, sysm = m.get("blueprint", {}), m.get("source", {}), m.get("access", {}), m.get("system", {})
    e: dict = {}
    if b.get("description"):
        e["desc"] = b["description"]
    if "os" in sysm:
        e["os"] = sysm["os"]
    e["install"] = ACCESS[acc.get("kind", "cloud-init")]
    url_key = "iso_url" if src.get("kind") == "iso" else "image_url"
    for k, ek in (("url", url_key), ("index", "image_index"), ("pattern", "image_pattern"), ("file", "image_file"),
                  ("sha256", "image_sha256"), ("sha256_url", "image_sha256_url")):
        if src.get(k):
            e[ek] = src[k]
        # Another CPU's image: [source.aarch64] with the same keys.
        for arch in ARCH_TABLES:
            if (src.get(arch) or {}).get(k):
                e[f"{ek}_{arch}"] = src[arch][k]
    if any(src.get(a) for a in ARCH_TABLES):
        e["arches"] = ["x86_64", *[a for a in ARCH_TABLES if src.get(a)]] if any(
            src.get(k) for k in ("url", "index", "file")) else [a for a in ARCH_TABLES if src.get(a)]
    for k in ("family", "repos", "disk", "memory", "admin_group", "desktop_tools", "firmware", "hardware", "cpus"):
        if k in sysm:
            e[k] = sysm[k]
    if src.get("kind") in ("disk", "iso", "ipsw"):
        e["source_kind"] = src["kind"]
    if src.get("kind") == "ipsw":
        e["arches"] = ["aarch64"]          # Apple silicon's Virtualization.framework only
    if src.get("drivers"):
        e["virtio_url"] = src["drivers"]
    for k in PKG_COMMANDS:          # "install" is taken (cloud-image | unattended)
        if sysm.get(k):
            e[f"pkg_{k}"] = sysm[k]
    if sysm.get("tools"):
        e["setup_tools"] = sysm["tools"]
    if sysm.get("packages"):
        e["base_packages"] = sysm["packages"]
    e.update(m.get("settings") or {})
    ver = m.get("verified") or {}
    if ver.get("date"):
        e["verified"] = ver["date"]
    if ver.get("notes"):
        e["notes"] = ver["notes"]
    desktops = {}
    for dname, dsk in (m.get("desktops") or {}).items():
        dd = {("desc" if k == "description" else k): v for k, v in dsk.items() if k != "script"}
        desktops[dname] = dd
    if desktops:
        e["desktops"] = desktops
    return e


# ---- writing ------------------------------------------------------------------------------

def _tv(v) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return str(v)
    if isinstance(v, list):
        return "[" + ", ".join(_tv(x) for x in v) + "]"
    if isinstance(v, dict):
        return "{ " + ", ".join(f"{_tk(k)} = {_tv(x)}" for k, x in v.items()) + " }" if v else "{}"
    return json.dumps(str(v), ensure_ascii=False)


def _tk(k: str) -> str:
    return k if re.fullmatch(r"[A-Za-z0-9_-]+", k) else json.dumps(k)


def dumps(m: dict, header: str = "") -> str:
    """A manifest as TOML: its plain values, then each table (desktops as [desktops.<d>])."""
    order = ["blueprint", "source", "access", "system", "needs", "settings", "desktops", "verified", "origin"]
    lines = [header.rstrip()] if header else []
    if "format" in m:
        lines.append(f"format = {_tv(m['format'])}")
    for t in sorted(m, key=lambda k: (order.index(k) if k in order else 99, k)):
        v = m[t]
        if not isinstance(v, dict) or not v:
            continue
        if t == "desktops":
            for dname, dsk in v.items():
                lines += ["", f"[desktops.{dname}]"] + [f"{_tk(k)} = {_tv(x)}" for k, x in dsk.items()]
            continue
        lines += ["", f"[{t}]"] + [f"{_tk(k)} = {_tv(x)}" for k, x in v.items()]
    return "\n".join(lines).lstrip("\n") + "\n"


def save(name: str, manifest: dict, files: dict[str, str | None] | None = None, *, replace: bool = True) -> Path:
    """Writes a user blueprint <config>/blueprints/<name>/: the manifest and its files (a path
    to None removes it). Refuses a built-in's name and anything that doesn't validate; keeps the
    previous save in .history/ (the last 10)."""
    if not NAME_RE.match(name):
        ui.die(f"bad blueprint name '{name}' (lowercase letters, digits, '.' and '-'; up to 48 characters, it has {len(name)})")
    if (BUILTIN / name / "blueprint.toml").is_file():
        ui.die(f"{name} is a built-in blueprint: save the custom one under another name (it can extend {name})")
    d = user_dir() / name
    if d.exists() and not replace:
        ui.die(f"blueprint {name} exists")
    manifest = merge(manifest, {"blueprint": {"name": name}})
    manifest.setdefault("format", FORMAT)
    errs = validate(manifest, layer=bool(manifest.get("blueprint", {}).get("extends")))
    for rel in (files or {}):
        if not FILE_RE.match(rel) or rel.startswith("/") or ".." in rel.split("/"):
            errs.append(f"file {rel}: not a place a blueprint has files")
    if errs:
        ui.die(f"blueprint {name}: " + "; ".join(errs))
    staging = d.with_name(d.name + ".saving")
    shutil.rmtree(staging, ignore_errors=True)
    if d.exists():
        shutil.copytree(d, staging, ignore=shutil.ignore_patterns(".history"))
    staging.mkdir(parents=True, exist_ok=True)
    (staging / "blueprint.toml").write_text(dumps(manifest, "# A blueprint: saved by wjtest; edit freely."))
    for rel, text in (files or {}).items():
        p = staging / rel
        if text is None:
            p.unlink(missing_ok=True)
        else:
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text)
    # Before it replaces the old one: it must load (what it extends exists, no circle, its scripts there).
    tmp_name = f".check-{name}"
    check = user_dir() / tmp_name
    shutil.rmtree(check, ignore_errors=True)
    shutil.copytree(staging, check)
    try:
        own = _read(check / "blueprint.toml")
        own["blueprint"]["name"] = tmp_name
        (check / "blueprint.toml").write_text(dumps(own))
        load(tmp_name)
    finally:
        shutil.rmtree(check, ignore_errors=True)
    if d.exists():
        hist = d / ".history"
        hist.mkdir(exist_ok=True)
        import datetime as dt
        snap = hist / dt.datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        shutil.copytree(d, snap, ignore=shutil.ignore_patterns(".history"))
        for old in sorted(p for p in hist.iterdir() if p.is_dir())[:-10]:
            shutil.rmtree(old, ignore_errors=True)
        shutil.copytree(hist, staging / ".history", dirs_exist_ok=True)
        shutil.rmtree(d)
    staging.rename(d)
    return d


def delete(name: str) -> Path:
    found = find(name)
    if not found:
        ui.die(f"no blueprint '{name}'")
    d, builtin = found
    if builtin:
        ui.die(f"{name} is built in")
    users = [n for n in names() if n != name and name in load(n).chain]
    if users:
        ui.die(f"blueprints {', '.join(users)} extend {name}")
    shutil.rmtree(d)
    return d


# ---- secrets ([needs]) ------------------------------------------------

def secrets_path() -> Path:
    return config.config_dir() / "blueprint-secrets.toml"


def secrets(bp: Blueprint) -> dict[str, str]:
    """The values of what the blueprint needs, from this node's blueprint-secrets.toml: a
    [<blueprint>] table, else the file's top level. ui.die() naming what's missing."""
    if not bp.needs:
        return {}
    f = secrets_path()
    try:
        data = tomllib.loads(f.read_text()) if f.exists() else {}
    except (OSError, tomllib.TOMLDecodeError) as e:
        ui.die(f"{f}: {e}")
    if f.exists() and f.stat().st_mode & 0o077:
        ui.die(f"{f} is readable by others: chmod 600 {f}")
    out = {}
    for chain_name in reversed(bp.chain):            # the blueprint's own table wins
        out.update({k: str(v) for k, v in (data.get(chain_name) or {}).items() if k in bp.needs})
    for k in bp.needs:
        if k not in out and isinstance(data.get(k), (str, int)):
            out[k] = str(data[k])
    missing = [k for k in bp.needs if k not in out]
    if missing:
        ui.die(f"blueprint {bp.name} needs {', '.join(missing)} ({'; '.join(f'{k}: {bp.needs[k]}' for k in missing)}): "
               f"set them in {f} (chmod 600), under [{bp.name}]")
    return out


def unmet(bp: Blueprint) -> list[str]:
    try:
        secrets(bp)
        return []
    except ui.Fatal as e:
        return [str(e)]


def needs_env(values: dict[str, str]) -> str:
    return "".join(f"{k}='" + v.replace("'", "'\\''") + "'\n" for k, v in values.items())


# ---- sharing ---------------------------------------------------------

def texts(bp: Blueprint) -> dict[str, str]:
    """Its own files as text, blueprint.toml first (what an export or a review holds)."""
    out = {"blueprint.toml": (bp.dir / "blueprint.toml").read_text()}
    for rel, p in _own_files(bp.dir).items():
        out[rel] = p.read_text(errors="replace")
    return out


def export(name: str, dest: Path) -> Path:
    """<dest>/<name>-<version>.wjbp.tar.gz: its own files (a layer names what it extends, by
    name and hash; it isn't copied in) and MANIFEST.sha256. Its origin and [verified] stay."""
    import io
    import tarfile
    import time
    bp = load(name)
    files = {rel: (bp.dir / rel).read_bytes() for rel in ["blueprint.toml", *_own_files(bp.dir)]}
    if bp.extends:
        own = _read(bp.dir / "blueprint.toml")
        own["blueprint"]["extends_hash"] = load(bp.extends).content_hash()
        files["blueprint.toml"] = dumps(own, f"# {name}, exported by wjtest {time.strftime('%Y-%m-%d')}.").encode()
    files["MANIFEST.sha256"] = "".join(f"{hashlib.sha256(data).hexdigest()}  {rel}\n"
                                       for rel, data in sorted(files.items())).encode()
    dest.mkdir(parents=True, exist_ok=True)
    out = dest / f"{name}-{bp.version or '0'}.wjbp.tar.gz"
    with tarfile.open(out, "w:gz") as tar:
        for rel, data in sorted(files.items()):
            info = tarfile.TarInfo(f"{name}/{rel}")
            info.size, info.mtime, info.mode = len(data), int(time.time()), 0o644
            tar.addfile(info, io.BytesIO(data))
    return out


MAX_IMPORT_BYTES = 8 * 1024 * 1024


def unpack(archive: Path, into: Path) -> list[Path]:
    """The blueprint directories in a .wjbp.tar.gz (or any tar.gz of them), unpacked into
    `into`: plain files only, no links, no paths outside, a size limit; MANIFEST.sha256 checked."""
    import tarfile
    total = 0
    with tarfile.open(archive, "r:*") as tar:
        for m in tar.getmembers():
            parts = Path(m.name).parts
            if m.isdir():
                continue
            if not m.isfile() or m.name.startswith("/") or ".." in parts or len(parts) < 2:
                ui.die(f"{archive.name}: {m.name} is not a plain file inside a blueprint directory")
            total += m.size
            if total > MAX_IMPORT_BYTES:
                ui.die(f"{archive.name}: more than {MAX_IMPORT_BYTES // 1024 // 1024} MiB")
            p = into.joinpath(*parts)
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(tar.extractfile(m).read())
    found = sorted({p.parent for p in into.rglob("blueprint.toml")})
    for d in found:
        man = d / "MANIFEST.sha256"
        if man.exists():
            for line in man.read_text().splitlines():
                if not line.strip():
                    continue
                want, rel = line.split(None, 1)
                f = d / rel.strip()
                if not f.is_file() or hashlib.sha256(f.read_bytes()).hexdigest() != want:
                    ui.die(f"{archive.name}: {d.name}/{rel.strip()} doesn't match its MANIFEST.sha256")
    return found


def fetch(src: str, into: Path) -> list[Path]:
    """Blueprint directories from a file, an http(s) URL of a .tar.gz, or a git repository
    (git-url[#path]: a directory of blueprints, or one), into `into`. Nothing is run."""
    import subprocess
    import urllib.request
    into.mkdir(parents=True, exist_ok=True)
    if re.match(r"^(git\+|git@|ssh://)", src) or re.search(r"\.git(#|$)", src) or src.startswith("git:"):
        url, _, sub = src.removeprefix("git+").partition("#")
        repo = into / ".repo"
        r = subprocess.run(["git", "clone", "--depth", "1", "--quiet", "-c", "core.hooksPath=/dev/null", "--", url, str(repo)],
                           capture_output=True, text=True, timeout=300,
                           env={"GIT_TERMINAL_PROMPT": "0", "PATH": "/usr/bin:/bin:/usr/local/bin"})
        if r.returncode:
            ui.die(f"git clone {url}: {r.stderr.strip()[-300:]}")
        root = (repo / sub).resolve() if sub else repo
        if repo.resolve() not in [root, *root.parents]:
            ui.die(f"{sub}: outside the repository")
        out = []
        for bt in sorted(root.rglob("blueprint.toml")):
            d = bt.parent
            if ".git" in d.relative_to(repo).parts or any(x.is_symlink() for x in d.rglob("*")):
                continue
            dst = into / d.name
            if dst.exists():
                continue
            shutil.copytree(d, dst, ignore=shutil.ignore_patterns(".*"))
            out.append(dst)
        shutil.rmtree(repo, ignore_errors=True)
        return out
    if re.match(r"^https?://", src):
        tmp = into / ".download.tar.gz"
        with urllib.request.urlopen(src, timeout=120) as r, open(tmp, "wb") as f:
            data = r.read(MAX_IMPORT_BYTES + 1)
            if len(data) > MAX_IMPORT_BYTES:
                ui.die(f"{src}: more than {MAX_IMPORT_BYTES // 1024 // 1024} MiB")
            f.write(data)
        try:
            return unpack(tmp, into)
        finally:
            tmp.unlink(missing_ok=True)
    p = Path(src).expanduser()
    if p.is_dir():
        dirs = [p] if (p / "blueprint.toml").is_file() else sorted(x.parent for x in p.rglob("blueprint.toml"))
        out = []
        for d in dirs:
            shutil.copytree(d, into / d.name, ignore=shutil.ignore_patterns(".*"))
            out.append(into / d.name)
        return out
    if p.is_file():
        return unpack(p, into)
    ui.die(f"no blueprint at {src} (a .wjbp.tar.gz, an http(s) URL of one, or a git repository)")


def review(d: Path) -> dict:
    """What a staged import brings, before anything is saved: its manifest, every file (with
    shellcheck's findings on scripts, when it's installed), its sources, and what's wrong."""
    import subprocess
    try:
        own = tomllib.loads((d / "blueprint.toml").read_text())
    except (OSError, tomllib.TOMLDecodeError) as e:
        return {"name": d.name, "errors": [f"blueprint.toml: {e}"], "files": {}}
    name = str(own.get("blueprint", {}).get("name") or d.name)
    files = {rel: p for rel, p in _own_files(d).items() if rel != "MANIFEST.sha256"}
    errs = validate(own, layer=bool(own.get("blueprint", {}).get("extends")))
    errs += [f"file {rel}: not a place a blueprint has files" for rel in files if not FILE_RE.match(rel)]
    ext = own.get("blueprint", {}).get("extends")
    if ext and not find(ext):
        errs.append(f"it extends {ext}, which isn't on this node")
    elif not any(e.startswith("file ") for e in errs):
        # The install files' contract, on what it brings over what it extends.
        try:
            base = load(ext) if ext else None
        except ui.Fatal:
            base = None
        m = _extended(base.manifest, own) if base else own
        errs += install_problems(m, {**(base.files if base else {}), **files},
                                 family=bool(own.get("blueprint", {}).get("abstract")))
    sc = shutil.which("shellcheck")
    out_files = {}
    for rel, p in files.items():
        text = p.read_text(errors="replace")
        item = {"text": text, "bytes": p.stat().st_size, "script": rel.endswith(".sh") or text.startswith("#!")}
        if sc and item["script"]:
            r = subprocess.run([sc, "-s", "sh", "-f", "gcc", str(p)], capture_output=True, text=True, timeout=60)
            item["shellcheck"] = [ln.split(":", 1)[1] if ":" in ln else ln for ln in r.stdout.splitlines()][:50]
        out_files[rel] = item
    src = own.get("source", {})
    return {"name": name, "dir": d.name, "manifest_text": (d / "blueprint.toml").read_text(), "manifest": own,
            "extends": ext or "", "version": str(own.get("blueprint", {}).get("version", "")),
            "source": src, "needs": own.get("needs", {}), "files": out_files, "errors": errs,
            "shellcheck": bool(sc), "exists": bool(find(name)),
            "builtin_name": (BUILTIN / name / "blueprint.toml").is_file(),
            "hash": hashlib.sha256(b"".join((d / r).read_bytes() for r in ["blueprint.toml", *sorted(files)])).hexdigest()}


def save_import(d: Path, name: str, origin: str) -> Path:
    """A reviewed import saved as the user's blueprint `name`, with its origin recorded."""
    import time
    rv = review(d)
    if rv["errors"]:
        ui.die(f"{d.name}: " + "; ".join(rv["errors"]))
    own = dict(rv["manifest"])
    own.pop("origin", None)
    own["origin"] = {"from": origin, "date": time.strftime("%Y-%m-%d %H:%M"), "hash": rv["hash"],
                     "version": rv["version"]}
    if own.get("blueprint", {}).get("extends_hash"):
        own["blueprint"] = {k: v for k, v in own["blueprint"].items() if k != "extends_hash"}
        own["origin"]["extends_hash"] = rv["manifest"]["blueprint"]["extends_hash"]
    own.pop("verified", None)               # "not verified here"
    files = {rel: item["text"] for rel, item in rv["files"].items()}
    old = user_dir() / name
    removed = {rel: None for rel in (_own_files(old) if old.exists() else {}) if rel not in files}
    return save(name, own, {**files, **removed})


def history(name: str) -> list[str]:
    d = user_dir() / name / ".history"
    return sorted((p.name for p in d.iterdir() if (p / "blueprint.toml").is_file()), reverse=True) if d.is_dir() else []


def history_texts(name: str, snap: str) -> dict[str, str]:
    if not re.fullmatch(r"[0-9-]+", snap):
        ui.die(f"bad snapshot {snap}")
    d = user_dir() / name / ".history" / snap
    if not (d / "blueprint.toml").is_file():
        ui.die(f"{name} has no save {snap}")
    return {"blueprint.toml": (d / "blueprint.toml").read_text(),
            **{rel: p.read_text(errors="replace") for rel, p in _own_files(d).items()}}


# ---- verification -------------------------------------------------

def verified_path() -> Path:
    return config.config_dir() / "blueprint-verified.json"


def _verified_all() -> dict:
    try:
        return json.loads(verified_path().read_text())
    except (OSError, ValueError):
        return {}


def record_verified(bp: Blueprint, desktop: str, result: str, detail: str = "") -> dict:
    """This node's verification of a blueprint (as it is now: its content hash), per desktop.
    A user's own blueprint gets it in its [verified] too."""
    import time

    from .. import __version__
    allv = _verified_all()
    rec = allv.get(bp.name) or {}
    if rec.get("hash") != bp.content_hash():
        rec = {"hash": bp.content_hash(), "desktops": {}}
    rec.update(date=time.strftime("%Y-%m-%d"), wjtest=__version__)
    rec["desktops"][desktop or "-"] = {"result": result, "detail": detail[-500:], "date": rec["date"]}
    allv[bp.name] = rec
    verified_path().parent.mkdir(parents=True, exist_ok=True)
    verified_path().write_text(json.dumps(allv, indent=1) + "\n")
    if not bp.builtin:
        own = _read(bp.dir / "blueprint.toml")
        own["verified"] = {"date": rec["date"], "wjtest": __version__,
                           "desktops": {d: v["result"] for d, v in rec["desktops"].items()}}
        (bp.dir / "blueprint.toml").write_text(dumps(own, "# A blueprint: saved by wjtest; edit freely."))
    return rec


def verification(bp: Blueprint) -> dict:
    """{state: here | older-wjtest | changed | not-here, ...}: this node's record, against the
    blueprint as it is now and this wjtest; `claimed` is what its author's [verified] says."""
    from .. import __version__
    rec = _verified_all().get(bp.name)
    claimed = bp.manifest.get("verified") or {}
    if not rec:
        return {"state": "not-here", "claimed": claimed}
    passed = [d for d, v in rec.get("desktops", {}).items() if v.get("result") == "pass"]
    state = ("changed" if rec.get("hash") != bp.content_hash() else
             "older-wjtest" if rec.get("wjtest") != __version__ else "here")
    return {"state": state, "date": rec.get("date"), "wjtest": rec.get("wjtest"), "desktops": rec.get("desktops", {}),
            "passed": passed, "claimed": claimed}


# ---- what a base build installed --------------------------------

def package_diff(now: str, before: str | None) -> dict:
    """Two package lists ("name version" lines): how many now, and what changed since before."""
    def parse(text: str) -> dict[str, str]:
        out = {}
        for ln in text.splitlines():
            name, _, ver = ln.strip().partition(" ")
            if name:
                out[name] = ver.strip()
        return out
    a, b = parse(now), parse(before or "")
    out = {"count": len(a), "list": now}
    if before is not None:
        out.update(added=sorted(f"{n} {a[n]}" for n in a.keys() - b.keys()),
                   removed=sorted(f"{n} {b[n]}" for n in b.keys() - a.keys()),
                   changed=sorted(f"{n} {b[n]} → {a[n]}" for n in a.keys() & b.keys() if a[n] != b[n]))
    return out


# ---- any distribution: a blueprint from an image -----------------------

def inspect_image(path: Path) -> dict:
    """What's inside a disk image, without booting it (virt-inspector, read-only): the
    distribution, its version and package manager; what wjtest would suggest for it."""
    import subprocess
    import xml.etree.ElementTree as ET
    vi = shutil.which("virt-inspector")
    if not vi:
        ui.die("looking inside an image needs virt-inspector (guestfs-tools / libguestfs-tools)")
    r = subprocess.run([vi, "--no-icon", "-a", str(path)], capture_output=True, text=True,
                       timeout=600, env={**__import__("os").environ, "LIBGUESTFS_BACKEND": "direct"})
    if r.returncode or "<operatingsystem>" not in r.stdout:
        ui.die(f"virt-inspector found no operating system in {path.name}: {(r.stderr or r.stdout).strip()[-300:]}")
    osx = ET.fromstring(r.stdout).find("operatingsystem")

    def t(tag: str) -> str:
        x = osx.find(tag)
        return (x.text or "").strip() if x is not None else ""
    apps = {(a.findtext("name") or "").strip() for a in osx.iter("application")}
    return suggest({"distro": t("distro"), "major": t("major_version"), "minor": t("minor_version"),
                    "product": t("product_name"), "package_format": t("package_format"),
                    "package_management": t("package_management"), "osinfo": t("osinfo"), "os": t("name"),
                    "cloud_init": "cloud-init" in apps or "cloudbase-init" in apps})


def suggest(found: dict) -> dict:
    """A new blueprint's values for what an image holds: apt, dnf, zypper and pacman as wjtest
    knows them, with the desktops of the closest built-in; any other package manager as family
    "other" with its commands pre-filled (console only until the user writes a desktop)."""
    pm, distro = found.get("package_management", ""), found.get("distro", "")
    major = int(found["major"]) if str(found.get("major", "")).isdigit() else 0
    fam = {"apt": "apt", "dnf": "dnf", "yum": "dnf", "zypper": "zypper", "pacman": "pacman"}.get(pm, "other")
    closest = ""
    if distro == "ubuntu" or distro in ("linuxmint", "pop", "elementary", "zorin"):
        closest = "ubuntu-26.04" if distro == "ubuntu" and major >= 26 else "ubuntu-24.04"
    elif distro == "debian":
        closest = "debian-13"
    elif distro == "fedora":
        closest = "fedora-45"
    elif distro == "centos":
        closest = "centos-stream-10"
    elif distro in ("almalinux", "rocky", "rhel", "oraclelinux", "redhat-based"):
        closest = "alma-10"
    elif distro in ("opensuse-tumbleweed",):
        closest = "opensuse-tumbleweed"
    elif distro in ("opensuse", "opensuse-leap", "sles", "suse-based") or fam == "zypper":
        closest = "opensuse-leap-16.0"
    elif distro in ("archlinux", "arch", "manjaro", "endeavouros") or fam == "pacman":
        closest = "arch"
    elif fam == "apt":
        closest = "debian-13"
    elif fam == "dnf":
        closest = "fedora-45"
    system: dict = {"family": fam}
    if fam == "other":
        preset = PRESETS.get(pm, {})
        system.update({k: v for k, v in preset.items() if v})
    mj, mn = str(found.get("major") or ""), str(found.get("minor") or "")
    if distro == "ubuntu" and mn.isdigit():
        mn = f"{int(mn):02d}"                                 # 22.04, as Ubuntu writes it
    ver = "" if mj in ("", "0") and mn in ("", "0") else mj + (f".{mn}" if mn not in ("", "0") else "")
    slug = re.sub(r"[^a-z0-9.-]+", "-", f"{distro or 'custom'}-{ver}".lower()).strip("-.")[:32].strip("-.") or "custom"
    return {**found, "family": fam, "closest": closest if find(closest) else "", "system": system,
            "known_manager": fam != "other" or pm in PRESETS, "name": slug,
            # virt-inspector's product name is "13.7" for Debian: then the distribution's name.
            "description": found.get("product") if re.search(r"[A-Za-z]", found.get("product") or "")
            else f"{distro.capitalize()} {ver}".strip()}


def custom_manifest(name: str, source: dict, values: dict) -> dict:
    """A blueprint (a copy, not a layer) for one's own image: its source, the family and
    commands chosen, and (apt, dnf) the closest built-in's desktops and repositories."""
    sysm = {"disk": "32G", "memory": "6G",
            **{k: v for k, v in (values.get("system") or {}).items() if v not in ("", [], None)}}
    m: dict = {"format": FORMAT, "blueprint": {"name": name, "version": "1",
                                               "description": str(values.get("description") or name)},
               "source": {"kind": values.get("source_kind") or "cloud-image", **source},
               "access": {"kind": values.get("access") or "cloud-init"}, "system": sysm}
    if m["access"]["kind"] in ("bootstrap", "none") and sysm.get("family") in (None, "", "other") \
            and not any(sysm.get(k) for k in PKG_COMMANDS):
        sysm.pop("family", None)        # it says what it is when bootstrapped; a plain machine: unknown
    closest = values.get("closest") or ""
    if closest and sysm.get("family") in VM_FAMILIES and find(closest):
        base = load(closest).manifest
        if base.get("system", {}).get("family") == sysm["family"]:
            m["desktops"] = base.get("desktops", {})
            if base.get("system", {}).get("repos") and "repos" not in sysm:
                sysm["repos"] = base["system"]["repos"]
            m["blueprint"]["description"] += f" (desktops as {closest}'s)" if m["desktops"] else ""
    return m
