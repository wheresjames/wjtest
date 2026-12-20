"""Settings from the environment, and where wjtest keeps its files.

User-facing variables are WJTEST_<NAME>.
"""

from __future__ import annotations

import contextlib
import os
import sys
import threading
from pathlib import Path

from . import ui

def env(name: str, default: str | None = None) -> str | None:
    """WJTEST_<name>, else default. Empty counts as unset."""
    return os.environ.get(f"WJTEST_{name}") or default


def home() -> Path:
    """WJTEST_HOME, default $XDG_DATA_HOME/wjtest (~/.local/share/wjtest); on Windows
    %LOCALAPPDATA%\\wjtest (short, for MAX_PATH)."""
    h = os.environ.get("WJTEST_HOME")
    if h:
        return Path(h).expanduser().resolve()
    if sys.platform == "win32" and os.environ.get("LOCALAPPDATA"):
        return Path(os.environ["LOCALAPPDATA"]) / "wjtest"
    xdg = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(xdg) / "wjtest"


def config_dir() -> Path:
    """WJTEST_CONFIG, default $XDG_CONFIG_HOME/wjtest (~/.config/wjtest): the node's machine
    definitions (machines/), blueprints (blueprints/) and settings (config.toml)."""
    c = os.environ.get("WJTEST_CONFIG")
    if c:
        return Path(c).expanduser().resolve()
    if sys.platform == "win32" and os.environ.get("APPDATA"):
        return Path(os.environ["APPDATA"]) / "wjtest"      # roams with the profile
    xdg = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(xdg) / "wjtest"


def local_transport() -> str:
    """How this computer's own clients (CLI, tray, widget) reach its wjtestd: "unix" (a socket
    in state/, 0600 in a 0700 folder) on Linux and macOS, "tcp" (127.0.0.1 with the session
    token of state/ui.json) on Windows, whose Python has no AF_UNIX.
    WJTEST_TRANSPORT=tcp|unix overrides it (tcp is tested on Linux that way)."""
    t = os.environ.get("WJTEST_TRANSPORT", "").lower()
    if t in ("unix", "tcp"):
        return t
    import socket
    return "tcp" if sys.platform == "win32" or not hasattr(socket, "AF_UNIX") else "unix"


class Layout:
    """The WJTEST_HOME layout."""

    def __init__(self, root: Path | None = None):
        self.root = root or home()
        self.identity = self.root / "identity"
        self.downloads = self.root / "downloads"
        self.images = self.root / "images"
        self.instances = self.root / "instances"
        self.layers = self.root / "layers"
        self.state = self.root / "state"

    def init(self) -> None:
        for d in (self.identity, self.downloads, self.images, self.instances, self.layers, self.state):
            d.mkdir(parents=True, exist_ok=True)
        # Keys, tokens and the daemon's socket or port file live here: this user's alone.
        from . import util
        for d in (self.identity, self.state):
            util.make_private(d)

    @property
    def guest_key(self) -> Path:
        return self.identity / "guest_ed25519"


def read_config_text(p: Path) -> str:
    """A settings file's text: UTF-8 (TOML's encoding, and what wjtest writes)."""
    return Path(p).read_text(encoding="utf-8", errors="replace")


def settings(table: str) -> dict:
    """A table of config.toml ({} when missing or unreadable)."""
    import tomllib
    try:
        return tomllib.loads(read_config_text(config_dir() / "config.toml")).get(table, {})
    except (OSError, tomllib.TOMLDecodeError):
        return {}


FEATURES = ("vms", "containers", "physical")


def _features_listed() -> set[str]:
    want = settings("host").get("features")
    if not isinstance(want, list):
        return set(FEATURES)
    return {str(x) for x in want if str(x) in FEATURES} or set(FEATURES)


# Each engine (the Machines page's sections) and the feature it serves.
ENGINES = {"qemu": "vms", "applevirt": "vms", "docker": "containers", "physical": "physical"}
ENGINE_LABELS = {"qemu": "QEMU", "applevirt": "Apple Virt", "docker": "Docker", "physical": "Physical", "devices": "Devices"}
ENGINE_MODES = ("on", "local", "off")


def engine_mode(eid: str) -> str:
    """Whether this computer uses an engine ([engines] in config.toml): on (for
    its own user and the computers paired with it), local (its own user only) or off (not at all:
    nothing starts on it, from here or elsewhere). Unset: on, unless [host] features leaves its
    feature out."""
    v = settings("engines").get(eid)
    return v if v in ENGINE_MODES else engine_default(eid)


PHYSICAL_DEFAULT = "off"           # while neither [engines] nor [host] features names it


def engine_default(eid: str) -> str:
    """An engine's mode while [engines] doesn't say: on, unless [host] features leaves it out.
    Physical is off unless [host] features names it: tests on a real computer run as its account,
    not in a sandbox, so it's turned on on purpose (wjtest physical enable/add does)."""
    if eid == "physical":
        listed = settings("host").get("features")
        return "on" if isinstance(listed, list) and "physical" in listed else PHYSICAL_DEFAULT
    if eid == "devices":
        return devices_default()
    return "on" if ENGINES.get(eid) in _features_listed() else "off"


def devices_default() -> str:
    """Devices ([engines] devices: Android emulators on this computer, and the phones joined to
    it) while unset: on where the hardware runs an emulator at its own speed (KVM on Linux, Apple
    silicon), off elsewhere. A setting of its own: starting an emulator, which has no access to
    the computer's files, needs no grant of Physical's."""
    import platform
    if sys.platform == "darwin":
        return "on" if platform.machine() == "arm64" else "off"
    if sys.platform.startswith("linux"):
        return "on" if os.path.exists("/dev/kvm") else "off"
    return "off"


def features() -> set[str]:
    """What this computer is used for: VMs, containers and physical machines, each while one of
    its engines is on ([engines]; [host] features as their default). A computer with neither
    QEMU nor Docker (a Raspberry Pi testing on itself) has ["physical"]: doctor doesn't ask for
    them, and the UI leaves out what needs them."""
    return {f for f in FEATURES if any(engine_mode(e) != "off" for e, ef in ENGINES.items() if ef == f)}


def build_limit() -> int:
    """How many image builds (a VM's or container's base or setup, a blueprint's verify) this
    computer runs at once ([host] builds in config.toml, default 2): each takes CPU, disk and
    often a VM's memory, so the rest wait their turn."""
    try:
        return max(1, int(settings("host").get("builds", 2)))
    except (TypeError, ValueError):
        return 2


def set_node_setting(key: str, value: str | None) -> Path:
    """Sets (or with None removes) `key` in config.toml's [node] table: the UI's Sharing switch
    writes `listen` this way."""
    return set_setting("node", key, value)


def toml_value(value) -> str:
    """A value as TOML writes it: a string or list as JSON does; a table inline ({ a = [...] })."""
    import json
    import re
    if isinstance(value, dict):
        return "{ " + ", ".join(f"{k if re.fullmatch(r'[A-Za-z0-9_-]+', str(k)) else json.dumps(str(k))} = {toml_value(v)}"
                               for k, v in value.items()) + " }"
    if isinstance(value, list):
        return "[" + ", ".join(toml_value(v) for v in value) + "]"
    return json.dumps(value)


_lock = threading.RLock()
_held: list = [0, None]                  # how deep locked() is nested, the lock file


@contextlib.contextmanager
def locked():
    """config.toml held while it's read, changed and written back: one thread of one process at
    a time (it nests). Whatever makes a new value out of the old one does both in here."""
    from . import util
    with _lock:
        if not _held[0]:
            config_dir().mkdir(parents=True, exist_ok=True)
            try:
                _held[1] = util.lock_file(config_dir() / ".config.lock", wait_s=15)
            except BlockingIOError:
                ui.die("config.toml is being changed by another wjtest: try again")
        _held[0] += 1
        try:
            yield
        finally:
            _held[0] -= 1
            if not _held[0]:
                _held[1].close()
                _held[1] = None


def _write(p: Path, lines: list[str]) -> Path:
    import tomllib
    text = "\n".join(lines) + "\n"
    tomllib.loads(text)                      # never write a file wjtest can't read back
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(".config.toml.tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(p)
    return p


def remove_table(table: str) -> bool:
    """Takes [table] and the tables under it out of config.toml, the rest left as written; False
    when it has no such table of its own."""
    import re
    head = re.compile(rf"\s*\[{re.escape(table)}(\.[^\]]*)?\]\s*(#.*)?$")
    with locked():
        p = config_dir() / "config.toml"
        lines = read_config_text(p).splitlines() if p.exists() else []
        out, skipping, found = [], False, False
        for x in lines:
            if re.match(r"\s*\[", x):
                skipping = bool(head.match(x))
                found |= skipping
                if skipping:
                    while out and not out[-1].strip():
                        out.pop()                  # the blank lines before it
            # What's blank or a comment under it stays: it may be about the next table.
            if not skipping or not x.strip() or x.lstrip().startswith("#"):
                out.append(x)
        if found:
            _write(p, out)
        return found


def set_setting(table: str, key: str, value: str | list[str] | dict | None) -> Path:
    """Sets (or with None removes) `key` in config.toml's [table], leaving the rest of the file
    as written (comments, order, other tables). Returns the file."""
    with locked():
        return _set_setting(table, key, value)


def _set_setting(table: str, key: str, value) -> Path:
    import re
    import json
    p = config_dir() / "config.toml"
    lines = read_config_text(p).splitlines() if p.exists() else []
    # A key TOML can't take bare (a URL, say) is written quoted, and found either way.
    written = key if re.fullmatch(r"[A-Za-z0-9_-]+", key) else json.dumps(key)
    line = None if value is None else f"{written} = {toml_value(value)}"
    start = next((i for i, x in enumerate(lines) if re.match(rf"\s*\[{re.escape(table)}\]\s*(#.*)?$", x)), None)
    if start is None:
        if line is not None:
            lines += ([""] if lines else []) + [f"[{table}]", line]
    else:
        end = next((i for i in range(start + 1, len(lines)) if re.match(r"\s*\[", lines[i])), len(lines))
        at = next((i for i in range(start + 1, end) if re.match(rf"\s*{re.escape(written)}\s*=", lines[i])), None)
        if at is not None:
            if line is None:
                del lines[at]
            else:
                lines[at] = line
        elif line is not None:
            lines.insert(start + 1, line)
    return _write(p, lines)
