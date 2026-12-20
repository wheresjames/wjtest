"""Android device presets: an emulated device's hardware, at three levels, the nearest winning:

    computer  this computer's own ([android-devices.<name>] in config.toml): what depends on its
              hardware (a large tablet only a big machine runs)
    lab       the lab's ([android-lab-devices.<name>]): defined once on the computer that asks,
              and sent with each request to another computer of the lab (a node keeps the
              last it was sent beside its own: state/android/lab-presets.json)
    builtin   the android-emulator toolset's ([android-emulator.device.presets] in
              recipes/toolsets.toml, with their limits and the emulator's overhead:
              mobile/drivers.py)

A preset is data only, checked against the toolset's limits wherever it's used, so it travels
safely. A device spec names one after its API level: android-35:tablet; android-35 alone is the
default, `phone` (the environment's own device, made when the environment is built: no other
level has a preset of its name).

    get("tablet")        {id, label, note, device, memory, cpus, storage, width, height, density,
                          level, builtin, overrides: [the levels it hides]}
    listing()            every preset at its nearest level, built-in ones first
    put(id, fields, level)   a computer's or the lab's preset saved in config.toml
    remove(id, level)
    carried(id)          what a request to another computer sends with it: {id: fields}
    receive(presets)     a request's presets, kept for the devices it starts
"""

from __future__ import annotations

import functools
import hashlib
import json
import re

from .. import config

TOOLSET = "android-emulator"            # whose device definition these are
SECTION = "android-devices"             # this computer's own
LAB_SECTION = "android-lab-devices"     # the lab's, as this computer defines them
LEVELS = ("computer", "lab", "builtin")  # nearest first
SECTIONS = {"computer": SECTION, "lab": LAB_SECTION}
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")
DEVICE_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
FIELDS = ("device", "memory", "cpus", "storage", "width", "height", "density", "label", "note")


def _definition() -> dict:
    from . import drivers
    d = drivers.definition(TOOLSET)
    if d is None:
        raise RuntimeError(f"{TOOLSET} has no device definition")
    return d


DEFAULT = "phone"                       # the environment's own device: no AVD of its own to make (the definition's default)
LIMITS = dict(_definition()["limits"])
OVERHEAD_MB = _definition()["overhead_mb"]   # the emulator's own memory beside the device's


@functools.cache
def builtin() -> dict[str, dict]:
    return {k: _clean(k, v, "builtin") for k, v in _definition()["presets"].items()}


def _clean(pid: str, v: dict, level: str) -> dict:
    out = {"id": pid, "label": str(v.get("label") or pid), "note": str(v.get("note") or ""),
           "device": str(v.get("device") or "pixel_6"), "level": level, "builtin": level == "builtin"}
    for k in LIMITS:
        try:
            out[k] = int(v.get(k) or 0)
        except (TypeError, ValueError):
            out[k] = 0
    out["memory"] = out["memory"] or 2560
    out["cpus"] = out["cpus"] or 4
    out["storage"] = out["storage"] or 6
    return out


def section(level: str) -> dict[str, dict]:
    data = config.settings(SECTIONS[level])
    return {k: _clean(k, v, level) for k, v in (data or {}).items()
            if isinstance(v, dict) and NAME_RE.match(k) and k != DEFAULT}


def own() -> dict[str, dict]:
    """This computer's own presets (config.toml), each as get() gives it."""
    return section("computer")


def _received_file():
    return config.Layout().state / "android" / "lab-presets.json"


def received() -> dict[str, dict]:
    """The lab's presets other computers sent with their requests (the last of each name)."""
    try:
        data = json.loads(_received_file().read_text())
    except (OSError, ValueError):
        return {}
    out = {}
    for k, v in (data if isinstance(data, dict) else {}).items():
        if isinstance(v, dict) and NAME_RE.match(k) and k != DEFAULT:
            try:
                out[k] = _clean(k, {**check(v), **{f: v[f] for f in ("label", "note") if v.get(f)}}, "lab")
            except ValueError:
                continue
            out[k]["from"] = str(v.get("from") or "")
    return out


def lab() -> dict[str, dict]:
    """The lab's presets here: this computer's definitions, and those sent to it it has none of."""
    return {**received(), **section("lab")}


def levels() -> dict[str, dict[str, dict]]:
    return {"computer": own(), "lab": lab(), "builtin": builtin()}


def listing() -> list[dict]:
    """Every preset once, at its nearest level (overrides: the levels it hides), built-in ones first."""
    at = levels()
    names = [*builtin(), *sorted({k for lv in ("lab", "computer") for k in at[lv]} - set(builtin()))]
    out = []
    for k in names:
        has = [lv for lv in LEVELS if k in at[lv]]
        out.append({**at[has[0]][k], "overrides": has[1:]})
    return out


def get(pid: str) -> dict:
    """A preset by its id ("" is the default), at its nearest level; ValueError names those there are."""
    pid = pid or DEFAULT
    at = levels()
    has = [lv for lv in LEVELS if pid in at[lv]]
    if not has:
        raise ValueError(f"no Android device profile {pid!r}: {', '.join(x['id'] for x in listing())}")
    return {**at[has[0]][pid], "overrides": has[1:]}


def check(fields: dict) -> dict:
    """A profile's fields as given (a form's, a request's), checked: ValueError says which."""
    out = {}
    dev = str(fields.get("device") or "").strip()
    if not DEVICE_RE.match(dev):
        raise ValueError("device: one of the emulator's device definitions (pixel_9, pixel_tablet, small_phone, ...)")
    out["device"] = dev
    for k, (lo, hi) in LIMITS.items():
        raw = fields.get(k)
        if raw in (None, "") and k in ("width", "height", "density"):
            out[k] = 0
            continue
        try:
            n = int(raw)
        except (TypeError, ValueError):
            raise ValueError(f"{k}: a whole number, {lo} to {hi}") from None
        if not lo <= n <= hi:
            raise ValueError(f"{k}: {lo} to {hi}")
        out[k] = n
    if bool(out["width"]) != bool(out["height"]):
        raise ValueError("width and height: both, or neither (the definition's own screen)")
    for k in ("label", "note"):
        if fields.get(k):
            out[k] = str(fields[k]).strip()[:80]
    return out


def _name_ok(pid: str) -> None:
    if not NAME_RE.match(pid or ""):
        raise ValueError(f"{pid!r}: a profile's name is lower-case letters, digits and -")
    if pid == DEFAULT:
        raise ValueError(f"{DEFAULT} is the environment's own device, made when it's built: give this one another name")


def put(pid: str, fields: dict, level: str = "computer") -> dict:
    """A preset of this computer's own, or of the lab's, saved (a device of it is made again at
    its next start if it changed). A built-in preset's name gives this level's in its place.
    ValueError: a bad name or value."""
    if level not in SECTIONS:
        raise ValueError(f"level: {' or '.join(SECTIONS)}")
    _name_ok(pid)
    v = check(fields)
    config.set_setting(SECTIONS[level], pid, v)
    return get(pid)


def remove(pid: str, level: str = "computer") -> None:
    if level not in SECTIONS:
        raise ValueError(f"level: {' or '.join(SECTIONS)}")
    if pid not in section(level):
        if pid in builtin():
            raise ValueError(f"{pid} is a built-in profile: another of its name replaces it, it isn't removed")
        raise ValueError(f"no profile {pid} of the {'lab' if level == 'lab' else 'computer'}'s here")
    config.set_setting(SECTIONS[level], pid, None)


def carried(pid: str) -> dict[str, dict]:
    """What a request to another computer carries for a device of preset pid: the lab's definition
    of it here, {pid: fields}; {} for a built-in one or this computer's own (its hardware's, not the
    other's)."""
    p = section("lab").get(pid or "")
    if not p:
        return {}
    return {pid: {k: p[k] for k in FIELDS if k in p and p[k] not in ("", None)}}


def receive(presets: dict, sender: str = "") -> list[str]:
    """The lab's presets a request from another computer brought, checked (ValueError says which
    is wrong) and kept: the last of each name is used for that name, below this computer's own
    and its own lab's. Their names."""
    if not presets:
        return []
    if not isinstance(presets, dict) or len(presets) > 32:
        raise ValueError("presets: {name: {device, memory, cpus, storage, ...}}, at most 32")
    got = {}
    for k, v in presets.items():
        _name_ok(str(k))
        if not isinstance(v, dict):
            raise ValueError(f"preset {k}: its fields")
        try:
            got[k] = {**check(v), "from": sender[:80]}
        except ValueError as e:
            raise ValueError(f"preset {k}: {e}") from None
    f = _received_file()
    have = {}
    try:
        have = json.loads(f.read_text())
    except (OSError, ValueError):
        pass
    if not isinstance(have, dict):
        have = {}
    if all(have.get(k) == v for k, v in got.items()):
        return list(got)
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_suffix(".part")
    tmp.write_text(json.dumps({**have, **got}, indent=1, sort_keys=True))
    tmp.replace(f)
    return list(got)


def need_mb(p: dict) -> int:
    """The memory a device of this profile takes on its computer: its own and the emulator's."""
    return int(p["memory"]) + OVERHEAD_MB


def stamp(p: dict, api: int) -> str:
    """What a made device of the profile was made from: another means it's made again."""
    what = {k: p[k] for k in ("device", "memory", "cpus", "storage", "width", "height", "density")}
    return hashlib.sha256(json.dumps({**what, "api": api}, sort_keys=True).encode()).hexdigest()[:16]
