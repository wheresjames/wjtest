"""Device drivers: the code that controls a toolset's devices. A toolset that runs devices names
its driver in [<id>.device] (recipes/toolsets.toml; a user's toolset the same way), with the
version of the driver's contract: `driver = "android@1"`. The driver is built into wjtest; the
toolset gives the data (its make script, its start command, its presets and their limits).

A driver's contract: what it expects of an environment (`needs`, checked by `probe` when the
environment is built: one that fails is unusable for devices, with the reason), and what it
adds to the toolset's start command.

    android@1   adb on PATH, honouring ANDROID_ADB_SERVER_PORT (wjtest's own adb server); the
                start command's device answers on the console port the driver gives it (-port
                N; its serial is emulator-N), headless with -no-window
"""

from __future__ import annotations

import functools
import re
import shlex
from pathlib import Path

DRIVERS = {
    "android": {"contract": 1, "needs": ["adb", "emulator"], "probe": "adb version",
                "fields": ("device", "memory", "cpus", "storage", "width", "height", "density"),
                "adds": "-port N (the console port; serial emulator-N), and -no-window when headless"},
}
DRIVER_RE = re.compile(r"^([a-z][a-z0-9-]*)@(\d+)$")
TOKEN_RE = re.compile(r"\{([a-z_]+)\}")
START_KEYS = {"avd", "read_only"}


class DefinitionError(ValueError):
    """A toolset's device definition that this wjtest can't use: it says why."""


def check(tid: str, d: dict) -> dict:
    """A toolset's [device] table checked: {driver, contract, make, start, overhead_mb, default,
    limits, presets}. DefinitionError says what's wrong (a driver this wjtest hasn't, or another
    version of its contract)."""
    m = DRIVER_RE.match(str(d.get("driver") or ""))
    if not m:
        known = ", ".join(f"{k}@{v['contract']}" for k, v in DRIVERS.items())
        raise DefinitionError(f"{tid}: [device] driver is <driver>@<contract> ({known})")
    name, contract = m.group(1), int(m.group(2))
    drv = DRIVERS.get(name)
    if drv is None:
        raise DefinitionError(f"{tid}: no device driver {name} in this wjtest ({', '.join(DRIVERS)})")
    if contract != drv["contract"]:
        raise DefinitionError(f"{tid}: written for {name}@{contract}; this wjtest's {name} driver is {name}@{drv['contract']}")
    start = d.get("start")
    if not isinstance(start, list) or not start or not all(isinstance(x, str) for x in start):
        raise DefinitionError(f"{tid}: [device] start is the command as a list of words")
    if bad := sorted({k for x in start for k in TOKEN_RE.findall(x)} - START_KEYS):
        raise DefinitionError(f"{tid}: [device] start: no {', '.join('{' + b + '}' for b in bad)} ({', '.join(sorted(START_KEYS))})")
    limits = {}
    for k, v in (d.get("limits") or {}).items():
        if k not in drv["fields"] or not (isinstance(v, list) and len(v) == 2 and all(isinstance(n, int) for n in v) and v[0] <= v[1]):
            raise DefinitionError(f"{tid}: [device.limits] {k}: one of {', '.join(drv['fields'])}, as [lowest, highest]")
        limits[k] = (v[0], v[1])
    presets = d.get("presets") or {}
    default = str(d.get("default") or "")
    if not presets or default not in presets:
        raise DefinitionError(f"{tid}: [device] default names one of its presets ({', '.join(presets) or 'none'})")
    return {"tid": tid, "driver": name, "contract": contract, "make": str(d.get("make") or ""), "start": list(start),
            "overhead_mb": int(d.get("overhead_mb") or 0), "default": default, "limits": limits,
            "presets": {k: dict(v) for k, v in presets.items() if isinstance(v, dict)}}


@functools.cache
def _builtin(tid: str) -> dict | None:
    from .. import toolsets
    d = (toolsets.builtin_catalog().get(tid) or {}).get("device")
    return check(tid, d) if isinstance(d, dict) else None


def definition(tid: str) -> dict | None:
    """A toolset's device definition (check()'s), or None: it runs no devices. A user's toolset's
    is read each time (it can change); DefinitionError for one that's wrong."""
    from .. import toolsets
    if tid in toolsets.builtin_catalog():
        return _builtin(tid)
    d = (toolsets.catalog().get(tid) or {}).get("device")
    return check(tid, d) if isinstance(d, dict) else None


def with_devices() -> list[str]:
    """The toolsets that run devices (their definitions usable here)."""
    from .. import toolsets
    out = []
    for tid, t in toolsets.catalog().items():
        if isinstance(t.get("device"), dict):
            try:
                definition(tid)
            except DefinitionError:
                continue
            out.append(tid)
    return out


def start_args(defn: dict, avd: str, read_only: bool) -> list[str]:
    """The toolset's start command for one device, without the driver's own additions (the
    port, the window): {avd} and {read_only} filled, empty words left out."""
    vals = {"avd": avd, "read_only": "-read-only" if read_only and defn["driver"] == "android" else ""}
    out = []
    for word in defn["start"]:
        w = TOKEN_RE.sub(lambda m: vals[m.group(1)], word)
        if w:
            out.append(w)
    return out


def make_script(defn: dict) -> Path:
    """The definition's make script: one of the toolset's scripts (recipes/toolsets/'s for a
    built-in toolset, its own folder's for a user's)."""
    from .. import toolsets
    if not defn["make"]:
        raise DefinitionError(f"{defn['tid']}: [device] has no make script")
    return toolsets.script_path(defn["tid"], defn["make"])


def default_vars(defn: dict) -> dict[str, str]:
    """What the toolset's install script is given to make the environment's own device with the
    make script: MAKE (its file, beside the script) and the default preset's hardware."""
    if not defn["make"]:
        return {}
    p = defn["presets"][defn["default"]]
    out = {"MAKE": defn["make"], "DEVICE": str(p.get("device") or "pixel_6")}
    for k in ("memory", "cpus", "storage", "width", "height", "density"):
        out[k.upper()] = str(int(p.get(k) or 0))
    return out


PROBED = "/var/lib/wjtest/devices"     # in a VM's layer: each device toolset's check at build (vmenvs.script)


def probe_script(defn: dict) -> str:
    """probe() as a shell script, for an environment built in a VM: prints ok, or why not (and
    fails). Run as the machine's user, its tools on PATH."""
    drv = DRIVERS[defn["driver"]]
    needs = " ".join(shlex.quote(n) for n in drv["needs"])
    why_missing = f" not in the environment (the {defn['driver']} driver needs {', '.join(drv['needs'])})"
    return (f'missing=""; for n in {needs}; do command -v "$n" >/dev/null 2>&1 || missing="$missing, $n"; done; '
            f'if [ -n "$missing" ]; then echo "${{missing#, }}"{shlex.quote(why_missing)}; exit 1; fi; '
            f'if out=$({drv["probe"]} 2>&1); then echo ok; else '
            f'echo {shlex.quote("`" + drv["probe"] + "` failed: ")}"$(printf "%s" "$out" | tail -n 3 | tr -s "[:space:]" " ")"; exit 1; fi')


def probe(defn: dict, run) -> tuple[bool, str]:
    """The driver's check of an environment: run(command) -> CompletedProcess (in the
    environment). (ok, why not)."""
    drv = DRIVERS[defn["driver"]]
    missing = [n for n in drv["needs"] if run(f"command -v {shlex.quote(n)} >/dev/null").returncode != 0]
    if missing:
        return False, f"{', '.join(missing)} not in the environment (the {defn['driver']} driver needs {', '.join(drv['needs'])})"
    r = run(drv["probe"])
    if r.returncode != 0:
        out = (r.stdout or b"") + (r.stderr or b"")
        text = out.decode(errors="replace") if isinstance(out, bytes) else str(out)
        return False, f"`{drv['probe']}` failed: {' '.join(text.strip().splitlines()[-3:])}"
    return True, ""
