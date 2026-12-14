"""Machines and the catalog.

- The catalog lists what wjtest knows how to make: distribution and version, install method,
  download, package family, desktops. It is made from the blueprints (recipes/blueprints/,
  <config>/blueprints/), each turned into its entry.
- A machine is a catalog entry with a desktop and sizes chosen, defined in the node's
  configuration (<config>/machines/<name>.toml) by `wjtest machine add` (or the UI's Add
  machine). There are none until one is added (decided 2026-11-19).

The providers read a machine as GUEST_* settings (the original .conf variables), so
`settings()` turns a definition into those.
"""

from __future__ import annotations

import contextlib
import re
import tomllib
from pathlib import Path

from .. import config, ui

NAME_RE = re.compile(r"^[a-z0-9][a-z0-9.-]{0,47}$")
# Entry keys that aren't provider settings.
META_KEYS = {"desktops", "verified", "notes", "from", "desktop", "made_by"}
MADE_BY = ("start",)     # made_by: what added a machine on the user's behalf (Start: a pick it had to make)
# No desktop: a console machine (SSH, the text console), offered by every Linux entry. Its
# GUEST_DESKTOP is empty: the base installs no desktop, the setup no session (base.sh, linux.sh).
CONSOLE = "console"
CONSOLE_DEF = {"desc": "", "packages": [], "dm": "", "x11": "", "wayland": "", "default": ""}

DESKTOP_KEYS = {"packages": "GUEST_DESKTOP", "packages_aarch64": "GUEST_DESKTOP_AARCH64", "dm": "GUEST_DM",
                "x11": "GUEST_SESSION_X11",
                "wayland": "GUEST_SESSION_WAYLAND", "default": "GUEST_SESSION_DEFAULT"}


def _read(path: Path) -> dict:
    try:
        return tomllib.loads(path.read_text())
    except tomllib.TOMLDecodeError as e:
        ui.die(f"{path}: {e}")


def user_dir() -> Path:
    return config.config_dir() / "machines"


_catalog_cache: tuple = (None, None)


def catalog() -> dict[str, dict]:
    """The catalog entries (from the blueprints): read again only when one of
    their files changed (a machine's settings are resolved against it on every load)."""
    global _catalog_cache
    from . import blueprints
    sig = []
    for d, _ in blueprints._dirs():
        if d.is_dir():
            for p in d.glob("*/*"):
                with contextlib.suppress(OSError):
                    sig.append((str(p), p.stat().st_mtime_ns))
            sig.extend((str(p), p.stat().st_mtime_ns) for p in d.glob("*/*/*") if p.is_file())
    sig = tuple(sorted(sig))
    if _catalog_cache[0] == sig:
        return {k: dict(v) for k, v in _catalog_cache[1].items()}
    cat = _catalog_uncached()
    _catalog_cache = (sig, cat)
    return {k: dict(v) for k, v in cat.items()}


def _catalog_uncached() -> dict[str, dict]:
    from . import blueprints
    cat = {}
    for name in blueprints.names():
        try:
            bp = blueprints.load(name)
        except ui.Fatal:               # a broken user blueprint: shown on the Blueprints page, not here
            continue
        if bp.kind == "vm" and not bp.abstract:    # container blueprints are container targets; a
            cat[name] = blueprints.entry(bp)       # family (macos, windows) is its versions' only
    return cat


def definitions() -> dict[str, tuple[dict, Path]]:
    """{name: (definition, file)}: the machines added on this node."""
    d = user_dir()
    return {f.stem: (_read(f), f) for f in sorted(d.glob("*.toml"))} if d.is_dir() else {}


def names() -> list[str]:
    return sorted(definitions())


def resolve(defn: dict, cat: dict | None = None, name: str = "") -> dict:
    """The definition merged over its catalog entry: one flat entry with one desktop."""
    entry: dict = {}
    if defn.get("from"):
        cat = catalog() if cat is None else cat
        if defn["from"] not in cat:
            ui.die(f"machine {name}: no catalog entry '{defn['from']}' (wjtest machine available)")
        entry = dict(cat[defn["from"]])
    desktops = {**entry.get("desktops", {}), **defn.get("desktops", {})}
    entry.update({k: v for k, v in defn.items() if k != "desktops"})
    entry["desktops"] = desktops
    want = defn.get("desktop")
    if want == CONSOLE and CONSOLE not in desktops and entry.get("os", "linux") != "windows":
        entry["desktop_def"] = dict(CONSOLE_DEF)
    elif want:
        if want not in desktops:
            ui.die(f"machine {name}: {defn.get('from') or 'it'} has no desktop '{want}' "
                   f"({', '.join(desktops) or 'none'})")
        entry["desktop_def"] = desktops[want]
    elif entry.get("os", "linux") != "windows" and desktops:
        ui.die(f"machine {name}: which desktop? ({', '.join(desktops)})")
    return entry


def _value(v) -> str:
    if isinstance(v, bool):
        return "1" if v else ""
    if isinstance(v, list):
        return " ".join(str(x) for x in v)
    return str(v)


def settings(name: str, defn: dict, cat: dict | None = None) -> dict[str, str]:
    """GUEST_* settings for the providers."""
    if defn.get("kind") == "ssh":
        return physical_settings(name, defn)
    e = resolve(defn, cat, name)
    out: dict[str, str] = {}
    for k, v in e.items():
        if k in META_KEYS or k == "desktop_def" or isinstance(v, dict):
            continue
        if k == "network":                   # network = false (or "off"): its VMs run without one
            out["GUEST_NETWORK"] = "off" if v is False or str(v).lower() in ("off", "false", "no") else ""
            continue
        if k == "repos":
            out["GUEST_REPOS"] = "\n".join(v) if isinstance(v, list) else str(v)
            continue
        out[f"GUEST_{k.upper()}"] = _value(v)
    d = e.get("desktop_def") or {}
    for k, var in DESKTOP_KEYS.items():
        if k in d:
            out[var] = _value(d[k])
    if not defn.get("desc"):
        if d.get("desc"):
            out["GUEST_DESC"] = d["desc"]
        elif defn.get("desktop") == CONSOLE and e.get("desc"):
            out["GUEST_DESC"] = f"{e['desc']}, console only"
        elif defn.get("desktop") and e.get("desc"):
            out["GUEST_DESC"] = f"{e['desc']}, {defn['desktop']}"
    if "GUEST_IMAGE_URL" not in out and e.get("url"):
        out["GUEST_IMAGE_URL"] = str(e["url"])
    apply_arch(name, out)
    out.setdefault("GUEST_OS", "linux")
    out["GUEST_CATALOG"] = str(defn.get("from") or "")
    out["GUEST_DESKTOP_NAME"] = str(defn.get("desktop") or "")
    return out


ARCH_KEYS = ("IMAGE_URL", "ISO_URL", "IMAGE_INDEX", "IMAGE_PATTERN", "IMAGE_FILE", "IMAGE_SHA256",
             "IMAGE_SHA256_URL", "VIRTIO_URL")


def arches(entry: dict) -> list[str]:
    """The CPUs a catalog entry has images for (x86_64 unless it says otherwise)."""
    return list(entry.get("arches") or ["x86_64"])


def apply_arch(name: str, out: dict[str, str]) -> None:
    """A machine of another arch than x86_64 (arch = "aarch64"): its image URLs from the
    blueprint's [source.aarch64] replace the x86_64 ones."""
    arch = out.get("GUEST_ARCH") or "x86_64"
    blueprint_arches = (out.get("GUEST_ARCHES") or "x86_64").split()
    if not out.get("GUEST_ARCH") and "x86_64" not in blueprint_arches:
        arch = blueprint_arches[0]      # a blueprint for one other CPU only (macOS: aarch64)
        out["GUEST_ARCH"] = arch
    if arch not in ("x86_64", "aarch64"):
        ui.die(f"machine {name}: arch '{arch}' (x86_64 or aarch64)")
    own = {k: out.pop(f"GUEST_{k}_{a.upper()}") for a in ("aarch64",) for k in ARCH_KEYS
           if f"GUEST_{k}_{a.upper()}" in out and a == arch}
    have = (out.pop("GUEST_ARCHES", "") or "x86_64").split()
    # A desktop's packages for this CPU, when they differ (EL9 on arm64 has no Workstation group).
    arm_desktop = out.pop("GUEST_DESKTOP_AARCH64", None)
    if arch == "aarch64" and arm_desktop:
        out["GUEST_DESKTOP"] = arm_desktop
    for a in ("aarch64",):                          # the other arches' keys, unused
        for k in ARCH_KEYS:
            out.pop(f"GUEST_{k}_{a.upper()}", None)
    if arch == "x86_64":
        if "x86_64" not in have:
            ui.die(f"machine {name}: its blueprint has no x86_64 image ({', '.join(have)}): arch = \"{have[0]}\"")
        return
    if arch not in have:
        ui.die(f"machine {name}: its blueprint has no {arch} image ([source.{arch}]; it has {', '.join(have)})")
    if "x86_64" not in have and not own:
        return                          # the top-level source is this arch's own (macOS's IPSW)
    # The image's own keys go as a set (no x86_64 checksum for an arm64 image); the drivers' CD
    # (virtio-win carries both arches) stays unless the arch names its own.
    for k in ARCH_KEYS:
        if k != "VIRTIO_URL" or k in own:
            out.pop(f"GUEST_{k}", None)
    out.update({f"GUEST_{k}": v for k, v in own.items()})


# ---- physical machines (kind = "ssh") ----------------------------------------

PHYSICAL_OS = ("linux", "windows", "macos")
PHYSICAL_KEYS = {"kind", "os", "address", "user", "port", "key", "arch", "desc", "python", "notes", "transport",
                 "share"}
USER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._@-]{0,63}$")


def physical_settings(name: str, defn: dict) -> dict[str, str]:
    """A real computer over SSH: no blueprint, no desktop to choose, nothing to build."""
    unknown = set(defn) - PHYSICAL_KEYS
    if unknown:
        ui.die(f"machine {name}: a physical machine (kind = \"ssh\") has no {', '.join(sorted(unknown))}")
    os_ = str(defn.get("os") or "linux")
    if os_ not in PHYSICAL_OS:
        ui.die(f"machine {name}: os = \"{os_}\" ({', '.join(PHYSICAL_OS)})")
    if not defn.get("address"):
        ui.die(f"machine {name}: a physical machine needs its address (address = \"host or IP\")")
    if not defn.get("user"):
        ui.die(f"machine {name}: a physical machine needs the account tests run as (user = \"...\")")
    transport = str(defn.get("transport") or "ssh")
    if transport not in ("ssh", "local"):
        ui.die(f"machine {name}: transport = \"{transport}\" (ssh, or local: this computer without SSH)")
    if transport == "local" and os_ not in ("linux", "macos", "windows"):
        ui.die(f"machine {name}: transport = \"local\" is for this computer (Linux, macOS or Windows)")
    arch = str(defn.get("arch") or "x86_64")
    if arch not in ("x86_64", "aarch64"):
        ui.die(f"machine {name}: arch '{arch}' (x86_64 or aarch64)")
    out = {"GUEST_KIND": "ssh", "GUEST_OS": os_, "GUEST_ARCH": arch, "GUEST_CATALOG": "", "GUEST_DESKTOP_NAME": "",
           "GUEST_DESC": str(defn.get("desc") or f"physical {os_} computer at {defn['address']}")}
    for k in ("address", "user", "port", "key", "python", "transport"):
        if k in defn:
            out[f"GUEST_{k.upper()}"] = _value(defn[k])
    # The computers paired with the node it's shared with (wjtest physical share): they may lease it
    # from their own computers. Nobody's by default.
    share = defn.get("share") or []
    if not isinstance(share, list) or not all(isinstance(u, str) and USER_RE.match(u) for u in share):
        ui.die(f"machine {name}: share = [\"name\", ...] (computers paired with the node)")
    if share and os_ == "windows":
        ui.die(f"machine {name}: sharing a physical Windows machine isn't supported (Linux and macOS)")
    if share:
        out["GUEST_SHARE"] = ",".join(share)
    return out


def add_physical(name: str, *, address: str, user: str, os: str, arch: str = "x86_64", port: int = 22,
                 key: str = "", desc: str = "", transport: str = "ssh", overwrite: bool = False) -> Path:
    """Writes <config>/machines/<name>.toml for a real computer that runs tests itself, not a VM."""
    if not NAME_RE.match(name):
        ui.die(f"bad machine name '{name}' (lowercase letters, digits, '.' and '-'; up to 48 characters)")
    path = user_dir() / f"{name}.toml"
    if path.exists() and not overwrite:
        ui.die(f"machine {name} exists ({path}); remove it first or pick --name")
    lines = ["# Written by `wjtest physical`: a real computer tests run on, over SSH.",
             "# Not a sandbox: tests run as this account, with all it may do. This node's own users only.",
             'kind = "ssh"', f"os = {_toml(os)}", f"arch = {_toml(arch)}", f"address = {_toml(address)}",
             f"user = {_toml(user)}"]
    if port != 22:
        lines.append(f"port = {int(port)}")
    if key:
        lines.append(f"key = {_toml(key)}")
    if transport != "ssh":
        lines.append(f"transport = {_toml(transport)}   # commands run here directly, no SSH")
    if desc:
        lines.append(f"desc = {_toml(desc)}")
    text = "\n".join(lines) + "\n"
    settings(name, tomllib.loads(text))       # fails here, before writing, if it doesn't resolve
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def is_physical(name: str) -> bool:
    d = definitions().get(name)
    return bool(d and d[0].get("kind") == "ssh")


def load_settings(name: str) -> dict[str, str] | None:
    defs = definitions()
    if name not in defs:
        return None
    return settings(name, defs[name][0])


def set_values(name: str, values: dict[str, str | None]) -> Path:
    """Sets top-level settings (hardware = "compatible") in the user's definition of a machine,
    or removes them (None: the blueprint's again), keeping the rest of the file as
    written (comments, order, its desktops' tables). Checked before writing: the machine must
    still resolve."""
    import re
    path = user_dir() / f"{name}.toml"
    if not path.exists():
        ui.die(f"machine {name} has no definition of its own to change ({path})")
    lines = path.read_text().splitlines()
    for key, value in values.items():
        first_table = next((k for k, x in enumerate(lines) if x.lstrip().startswith("[")), len(lines))
        at = next((k for k in range(first_table) if re.match(rf"\s*{re.escape(key)}\s*=", lines[k])), None)
        if value is None:
            if at is not None:
                del lines[at]
            continue
        line = f"{key} = {_toml(value)}"
        if at is not None:
            lines[at] = line
        else:
            # Before the first table (the desktops'), after the last setting above it.
            k = first_table
            while k > 0 and not lines[k - 1].strip():
                k -= 1
            lines.insert(k, line)
    text = "\n".join(lines) + "\n"
    settings(name, tomllib.loads(text))      # fails here, before writing, if it doesn't resolve
    path.write_text(text)
    return path


def set_value(name: str, key: str, value: str | None) -> Path:
    return set_values(name, {key: value})


def own_settings(name: str) -> dict:
    """What the user's definition of a machine sets itself (not its blueprint's)."""
    path = user_dir() / f"{name}.toml"
    return _read(path) if path.exists() else {}


# ---- adding and removing ------------------------------------------------------------------

def default_name(entry: str, desktop: str | None) -> str:
    """alma-10 + gnome -> alma-10-gnome; ubuntu-24.04 + kde -> ubuntu-24.04-kde."""
    return f"{entry}-{desktop}" if desktop else entry


def add(entry: str, *, desktop: str | None = None, name: str | None = None, memory: str | None = None,
        disk: str | None = None, cpus: str | None = None, hardware: str | None = None,
        firmware: str | None = None, disk_bus: str | None = None, nic: str | None = None,
        video: str | None = None, custom: dict | None = None, arch: str | None = None,
        theme: str | None = None, background: str | None = None, by_hand: bool = False,
        overwrite: bool = False, made_by: str = "") -> tuple[str, Path]:
    """Writes <config>/machines/<name>.toml; returns (name, file). theme (light | dark) and
    background (#rrggbb): its desktop's look (appearance.py), applied as each VM starts.
    made_by: what added it on the user's behalf ("start": Start made it for a pick), kept in its file."""
    if made_by and made_by not in MADE_BY:
        ui.die(f"made_by: {' or '.join(MADE_BY)}")
    from . import appearance
    appearance.check(theme, background)
    cat = catalog()
    lines = ["# Written by `wjtest machine add`; edit freely."]
    if custom is None:
        if entry not in cat:
            ui.die(f"no catalog entry '{entry}' (wjtest machine available)")
        desktops = cat[entry].get("desktops", {})
        if desktop == "none":
            desktop = CONSOLE
        # Windows and macOS have their desktop built in: never a console machine.
        builtin_desktop = cat[entry].get("os", "linux") in ("windows", "macos")
        if not desktops and not desktop and not builtin_desktop:
            desktop = CONSOLE           # a blueprint without desktops (yet): a console machine
        if desktop == CONSOLE and not builtin_desktop:
            desktops = {**desktops, CONSOLE: CONSOLE_DEF}
        if desktops and not desktop:
            if len(desktops) == 1:
                desktop = next(iter(desktops))
            else:
                ui.die(f"{entry}: which desktop? --desktop {'|'.join(desktops)}")
        if desktop and desktop not in desktops:
            ui.die(f"{entry} has no desktop '{desktop}' ({', '.join(desktops) or 'none'})")
        name = name or default_name(entry, desktop)
        lines.append(f'from = "{entry}"')
        # The CPU: asked for, else this machine's own when the blueprint has an image for it
        # (an Apple Silicon Mac gets arm64 guests), else x86_64.
        from ..host import hostos
        have = arches(cat[entry])
        arch = arch or (hostos.host_arch() if hostos.host_arch() in have else have[0])
        if arch not in have:
            ui.die(f"{entry} has no {arch} image (it has {', '.join(have)})")
        if arch != "x86_64":
            lines.append(f'arch = "{arch}"')
        if desktop:
            lines.append(f'desktop = "{desktop}"')
    else:
        name = name or ui.die("a custom machine needs --name")
        desktop = desktop or "default"
        for k, v in custom.items():
            if k != "desktop":
                lines.append(f"{k} = {_toml(v)}")
        lines.append(f'desktop = "{desktop}"')
    if not NAME_RE.match(name):
        ui.die(f"bad machine name '{name}' (lowercase letters, digits, '.' and '-'; up to 48 characters, it has {len(name)})")
    for k, v in (("memory", memory), ("disk", disk), ("cpus", cpus), ("hardware", hardware),
                 ("firmware", firmware), ("disk_bus", disk_bus), ("nic", nic), ("video", video),
                 ("theme", theme), ("background", (background or "").lower())):
        if v:
            lines.append(f'{k} = "{v}"')
    if by_hand:
        # Set up by a person on its install screen (a Mac: Setup Assistant), not typed by wjtest.
        if custom is not None or cat.get(entry, {}).get("os") != "macos":
            ui.die("--by-hand: macOS machines (an ISO installed by hand is its blueprint's)")
        lines.append('install = "bootstrap"')
    if made_by:
        lines.append(f'made_by = "{made_by}"')
    if custom is not None:
        lines.append("")
        lines.append(f"[desktops.{desktop}]")
        for k, v in custom.get("desktop", {}).items():
            lines.append(f"{k} = {_toml(v)}")
    path = user_dir() / f"{name}.toml"
    if path.exists() and not overwrite:
        ui.die(f"machine {name} exists ({path}); remove it first or pick --name")
    text = "\n".join(lines) + "\n"
    defn = tomllib.loads(text)
    settings(name, defn, cat)  # fails here, before writing, if it doesn't resolve
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    from .. import agents
    agents.made(config.Layout(), agents.current(), f"machine:{name}")
    return name, path


def _toml(v) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, list):
        return "[" + ", ".join(_toml(x) for x in v) + "]"
    s = str(v).replace("\\", "\\\\").replace('"', '\\"')
    return f'"{s}"'


def remove(name: str) -> Path | None:
    """Removes the node's definition of a machine (its disks: wjtest vm rm first)."""
    path = user_dir() / f"{name}.toml"
    if path.exists():
        path.unlink()
        from . import aliases
        from ..containers import envs
        envs.forget_machine(name)
        aliases.forget(name)
        from . import passwords
        passwords.forget(name)
        from .. import agents
        agents.gone(config.Layout(), f"machine:{name}")
        return path
    return None


# ---- left over: disks of no machine (docs: the Machines pages' "Left over" group) -------------

_DISK_DIRS = ("images", "layers", "instances")


def _vm_using(dirs: list[Path]) -> int | None:
    """A QEMU, swtpm or wjtest-vz process using a file under these folders (by its pid files,
    checked against the process's command line: a stale pid file's number may be reused)."""
    from ..host import hostos
    for d in dirs:
        for pid_file in (*d.rglob("pid"), *d.rglob("swtpm.pid")):
            with contextlib.suppress(OSError, ValueError):
                pid = int(pid_file.read_text().strip())
                cmd = hostos.proc_cmdline(pid) or []
                exe = Path(cmd[0]).name if cmd else ""
                if (exe.startswith("qemu-system") or exe in ("swtpm", "wjtest-vz")) and any(str(d) in a for a in cmd):
                    return pid
    return None


def leftover_disks(layout: config.Layout) -> list[dict]:
    """Disk folders (images/, layers/, instances/ <name>) of no machine defined here: its
    definition deleted or renamed by hand. [{name, dirs: [{kind, path, size}], catalog,
    engine (qemu | applevirt, from its image's record), running}]."""
    import json

    from .. import util
    have = set(names())
    found: dict[str, list[tuple[str, Path]]] = {}
    for kind in _DISK_DIRS:
        root = getattr(layout, kind)
        if root.is_dir():
            for d in sorted(root.iterdir()):
                if d.is_dir() and not d.is_symlink() and d.name not in have:
                    found.setdefault(d.name, []).append((kind, d))
    out = []
    for name, dirs in sorted(found.items()):
        catalog = ""
        for rec in sorted((layout.images / name).glob("*/image.json")):
            with contextlib.suppress(OSError, ValueError):
                catalog = json.loads(rec.read_text()).get("catalog") or catalog
        out.append({"name": name, "catalog": catalog,
                    "engine": "applevirt" if catalog.startswith("macos") else "qemu",
                    "dirs": [{"kind": k, "path": str(d), "size": util.du(d)} for k, d in dirs],
                    "running": _vm_using([d for _, d in dirs]) is not None})
    return out


def remove_leftover(layout: config.Layout, name: str) -> list[str]:
    """Deletes a left-over machine's disk folders (leftover_disks()). Refuses a machine that's
    defined (its own Remove takes its disks) and disks a VM is still running from."""
    import shutil
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", name):
        raise ValueError(f"no left-over disks of {name}")
    if name in names():
        raise ValueError(f"{name} is a machine here: remove it from its own card")
    dirs = [getattr(layout, k) / name for k in _DISK_DIRS]
    dirs = [d for d in dirs if d.is_dir() and not d.is_symlink()]
    if not dirs:
        raise ValueError(f"no left-over disks of {name}")
    if (pid := _vm_using(dirs)) is not None:
        raise RuntimeError(f"a VM is running from {name}'s disks (process {pid}): stop it first")
    for d in dirs:
        shutil.rmtree(d)
    return [str(d) for d in dirs]
