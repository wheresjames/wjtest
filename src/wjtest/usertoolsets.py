"""Toolsets of the user's own: config.toml's [toolsets.<id>], with the catalog's keys
(recipes/toolsets.toml's header says each), their scripts in the config folder's toolsets/.
They join the built-in ones (toolsets.catalog()) under their own ids: a built-in id can't be
redefined. [toolsets.mirrors] is the mirrors' table, not a toolset.

    [toolsets.mytool]
    label = "My tool"
    group = "Custom"                       # the default
    [toolsets.mytool.conda-linux]
    script = "host-mytool.sh"              # <config>/toolsets/host-mytool.sh
    version = "1.2"
    url = "https://example.com/mytool-{version}.tar.gz"
    sha256 = "..."
    path = ["opt/mytool/bin"]
    check = "mytool --version"

**Reviewed before it runs on the computer itself.** A toolset's script runs as the user when an
environment on this computer uses it (in a container or a VM it runs there, not here). One of the
user's own is built here only once its definition and scripts, as they are now, were shown and
accepted (`wjtest toolset review <id>`; the record is the digest of both, so an edit asks
again).

**On another computer.** A request that builds an environment on a node brings the definitions
it needs (bundle()), as it brings licences; the node takes them only from a caller with control
of it, unless its [node] toolsets_from_others is off (receive()). They're kept in its state
(toolsets/brought/<id>-<digest>/), with the environments built from them (env.json), and given
to the build that asked (WJTEST_JOB_TOOLSETS: those folders). An environment's key has each such
definition's digest: a changed one builds another environment beside the old.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import threading
from pathlib import Path

from . import config, ui

SECTION = "toolsets"
RESERVED = {"mirrors"}
ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")
SCRIPT_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}\.(sh|ps1)$")
TABLES = {"apt", "dnf", "zypper", "pacman", "apk", "windows", "macos", "conda-linux", "conda-macos", "conda-windows"}
KEYS = {"label", "group", "note", "script", "version", "versions", "version_names", "url", "sha256", "arch_names",
        "deps", "requires", "libc", "arch", "distros", "path", "env", "profile", "check", "check_conda", "conda",
        "conda_linux", "conda_macos", "conda_windows", "conda_path", "size", "license", "license_note", "accept",
        "fetched_by", "packages", "conflicts", "needs_one_of", "strip", "extra", "restart", "device", "github",
        "tag_prefix", *(f"note_{f}" for f in ("apt", "dnf", "zypper", "pacman", "apk")), *TABLES}
ENV = "WJTEST_JOB_TOOLSETS"           # a job's brought definitions: a JSON list of their folders
MAX_SCRIPT = 256 * 1024
BROUGHT: dict[str, dict] = {}         # id -> entry (with _dir), the definitions a request brought
_here = threading.local()             # a daemon thread's: the request it checks (using())


def scripts_dir() -> Path:
    return config.config_dir() / "toolsets"


def _scripts_of(t: dict) -> list[str]:
    """The script files a definition names (its own, its tables', its device's make)."""
    names = [t.get("script")] + [(t.get(k) or {}).get("script") for k in TABLES if isinstance(t.get(k), dict)]
    make = (t.get("device") or {}).get("make") if isinstance(t.get("device"), dict) else None
    return list(dict.fromkeys(str(n) for n in [*names, make] if n))


def check(tid: str, t: dict, folder: Path | None = None, together: set | frozenset = frozenset()) -> dict:
    """A definition checked (ValueError says what's wrong): its id, its keys, its scripts (in
    folder: the config's toolsets/ for the user's own), its device definition, its licence.
    together: the ids that come with it (a bundle's), which it may require."""
    from . import toolsets
    if not ID_RE.match(tid) or tid in RESERVED:
        raise ValueError(f"{tid!r}: a toolset's id is lower-case letters, digits and -")
    if tid in toolsets.builtin_catalog():
        raise ValueError(f"{tid} is a built-in toolset: give this one another id")
    if not isinstance(t, dict) or not str(t.get("label") or "").strip():
        raise ValueError(f"{tid}: no label (label = \"...\": how it's listed)")
    if bad := sorted(k for k in t if k not in KEYS and not k.startswith("_")):
        raise ValueError(f"{tid}: unknown key{'s' if len(bad) > 1 else ''} {', '.join(bad)} (recipes/toolsets.toml's header lists them)")
    folder = folder or scripts_dir()
    for name in _scripts_of(t):
        if not SCRIPT_RE.match(name):
            raise ValueError(f"{tid}: script {name!r}: a file name (.sh or .ps1) in {folder}")
        f = folder / name
        if not f.is_file():
            raise ValueError(f"{tid}: its script {name} isn't in {folder}")
        if f.stat().st_size > MAX_SCRIPT:
            raise ValueError(f"{tid}: its script {name} is over {MAX_SCRIPT // 1024} KB")
    if t.get("accept"):
        from . import licenses
        if t["accept"] not in licenses.catalog():
            raise ValueError(f"{tid}: accept = {t['accept']!r}: one of wjtest's licences ({', '.join(licenses.catalog())})")
    for r in t.get("requires") or []:
        if r not in toolsets.builtin_catalog() and r not in _raw() and r not in BROUGHT and r not in getattr(_here, "brought", {}) and r not in together:
            raise ValueError(f"{tid}: requires {r}, which isn't a toolset here")
    if isinstance(t.get("device"), dict):
        from .mobile import drivers
        drivers.check(tid, t["device"])
    return {**t, "group": str(t.get("group") or "Custom"), "_dir": str(folder)}


def _raw() -> dict:
    return {k: v for k, v in (config.settings(SECTION) or {}).items() if k not in RESERVED and isinstance(v, dict)}


_cache: tuple = (None, {}, {})


def own() -> tuple[dict[str, dict], dict[str, str]]:
    """This computer's own toolsets ({id: entry}) and those that are wrong ({id: why}): read when
    config.toml changed."""
    global _cache
    f = config.config_dir() / "config.toml"
    try:
        stamp = (str(f), f.stat().st_mtime_ns, f.stat().st_size)
    except OSError:
        stamp = None
    if _cache[0] != stamp or stamp is None:
        good, bad = {}, {}
        for tid, t in _raw().items():
            try:
                good[tid] = {**check(tid, t), "_origin": "this computer"}
            except ValueError as e:
                bad[tid] = str(e)
        _cache = (stamp, good, bad)
    return _cache[1], _cache[2]


def entries() -> dict[str, dict]:
    """Every toolset not built in: this computer's own, and those a request brought (which win
    for that request)."""
    return {**own()[0], **BROUGHT, **getattr(_here, "brought", {})}


def script_path(tid: str, name: str) -> Path | None:
    """A user toolset's script file; None for a built-in toolset's."""
    t = entries().get(tid)
    return Path(t["_dir"]) / name if t else None


def digest(tid: str) -> str:
    """What a definition is: its keys and its scripts' bytes."""
    t = entries()[tid]
    what = {"entry": {k: v for k, v in t.items() if not k.startswith("_")},
            "scripts": {n: hashlib.sha256((Path(t["_dir"]) / n).read_bytes()).hexdigest() for n in sorted(_scripts_of(t))}}
    return hashlib.sha256(json.dumps(what, sort_keys=True).encode()).hexdigest()[:16]


def in_plan(ids) -> list[str]:
    """The user toolsets among ids (as a plan has them)."""
    custom = entries()
    return [t for t in ids if t in custom]


# ---- review -------------------------------------------------------------------------------------

def _reviewed_file(layout: config.Layout | None = None) -> Path:
    return (layout or config.Layout()).state / "toolsets-reviewed.json"


def reviewed(layout: config.Layout | None = None) -> dict[str, str]:
    try:
        d = json.loads(_reviewed_file(layout).read_text())
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def text(tid: str) -> str:
    """A definition as it's shown for review: its table and each script."""
    t = entries()[tid]
    out = [f"[toolsets.{tid}]  ({t.get('_origin', '')})", json.dumps({k: v for k, v in t.items() if not k.startswith("_")}, indent=2)]
    for n in _scripts_of(t):
        out += ["", f"---- {n} ----", (Path(t["_dir"]) / n).read_text(errors="replace").rstrip()]
    return "\n".join(out) + "\n"


def mark_reviewed(tid: str, layout: config.Layout | None = None) -> str:
    d = reviewed(layout)
    d[tid] = digest(tid)
    f = _reviewed_file(layout)
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_suffix(".part")
    tmp.write_text(json.dumps(d, indent=1) + "\n")
    tmp.replace(f)
    return d[tid]


def need_reviewed(ids, layout: config.Layout | None = None) -> None:
    """ui.Fatal for this computer's own toolsets among ids not reviewed as they are now (a
    brought one was reviewed where it came from)."""
    seen = reviewed(layout)
    mine = own()[0]
    stale = [t for t in ids if t in mine and t not in BROUGHT and seen.get(t) != digest(t)]
    if stale:
        raise ui.Fatal(f"{', '.join(stale)}: a toolset of this computer's own runs its script here as this user: "
                       f"look at it first (wjtest toolset review {stale[0]})"
                       + (" (it changed since it was reviewed)" if any(t in seen for t in stale) else ""))


# ---- another computer's ----------------------------------------------------------------------

def bundle(ids, layout: config.Layout | None = None) -> dict:
    """The definitions a request to another computer brings: this computer's own toolsets among
    ids (with those they require), each {entry, scripts: {name: text}, digest}. ui.Fatal for one
    not reviewed here."""
    from . import toolsets
    from .versions import split
    names = toolsets.with_required([split(x)[0] for x in ids if split(x)[0] in toolsets.catalog()])
    mine = [t for t in names if t in own()[0]]
    need_reviewed(mine, layout)
    out = {}
    for tid in mine:
        t = own()[0][tid]
        out[tid] = {"entry": {k: v for k, v in t.items() if not k.startswith("_")},
                    "scripts": {n: (Path(t["_dir"]) / n).read_text() for n in _scripts_of(t)}, "digest": digest(tid)}
    return out


def receive(got: dict, by: str, layout: config.Layout | None = None) -> list[str]:
    """Definitions another computer's caller brought (bundle()'s), kept in this computer's state:
    their folders (for ENV). ValueError for one that's wrong."""
    if not isinstance(got, dict) or len(got) > 32:
        raise ValueError("toolsets: at most 32 definitions")
    root = (layout or config.Layout()).state / "toolsets" / "brought"
    dirs = []
    for tid, b in got.items():
        if not isinstance(b, dict) or not isinstance(b.get("entry"), dict) or not isinstance(b.get("scripts"), dict):
            raise ValueError(f"toolsets: {tid}: {{entry, scripts}}")
        scripts = {str(n): str(v) for n, v in b["scripts"].items()}
        for n, v in scripts.items():
            if not SCRIPT_RE.match(n) or len(v.encode()) > MAX_SCRIPT:
                raise ValueError(f"toolsets: {tid}: script {n!r}")
        h = hashlib.sha256(json.dumps({"entry": b["entry"], "scripts": scripts}, sort_keys=True).encode()).hexdigest()[:16]
        if not ID_RE.match(str(tid)):
            raise ValueError(f"toolsets: {tid!r}: an id")
        d = root / f"{tid}-{h}"
        if not (d / "toolset.json").is_file():
            d.mkdir(parents=True, exist_ok=True)
            for n, v in scripts.items():
                (d / n).write_text(v)
            check(str(tid), b["entry"], d, together=set(got))
            (d / "toolset.json").write_text(json.dumps({"id": tid, "entry": b["entry"], "from": by}, indent=1) + "\n")
        dirs.append(str(d))
    return dirs


def load(dirs: list[str]) -> None:
    """The brought definitions in these folders, for this process's catalog (a job's, a run's)."""
    ids = set()
    for d in dirs:
        with contextlib.suppress(OSError, ValueError, KeyError, TypeError):
            ids.add(json.loads((Path(d) / "toolset.json").read_text())["id"])
    for d in dirs:
        with contextlib.suppress(OSError, ValueError, KeyError, TypeError):
            rec = json.loads((Path(d) / "toolset.json").read_text())
            tid = rec["id"]
            BROUGHT[tid] = {**check(tid, rec["entry"], Path(d), together=ids), "_origin": f"from {rec.get('from') or 'another computer'}"}


@contextlib.contextmanager
def using(dirs: list[str]):
    """The brought definitions in these folders, for this thread only while it lasts (wjtestd
    checking a request before its job runs)."""
    got = {}
    ids = {json.loads((Path(d) / "toolset.json").read_text())["id"] for d in dirs}
    for d in dirs:
        rec = json.loads((Path(d) / "toolset.json").read_text())
        got[rec["id"]] = {**check(rec["id"], rec["entry"], Path(d), together=ids), "_origin": f"from {rec.get('from') or 'another computer'}"}
    _here.brought = got
    try:
        yield
    finally:
        _here.brought = {}


def load_from_env() -> None:
    raw = os.environ.get(ENV)
    if raw:
        with contextlib.suppress(OSError, ValueError, KeyError, TypeError):
            load([str(x) for x in json.loads(raw)])


# ---- adding and removing ---------------------------------------------------------------------

def add(tid: str, entry: dict, scripts: dict[str, Path]) -> dict:
    """A toolset of this computer's own: its scripts copied into the config's toolsets/, its
    table written to config.toml (checked first; ValueError says what's wrong). Not reviewed
    yet: the first build here asks for that."""
    import shutil
    folder = scripts_dir()
    folder.mkdir(parents=True, exist_ok=True)
    for name, src in scripts.items():
        if not SCRIPT_RE.match(name):
            raise ValueError(f"{name!r}: a script's file name (.sh or .ps1)")
        if Path(src).resolve() != (folder / name).resolve():
            shutil.copy2(src, folder / name)
    check(tid, entry)
    config.set_setting(SECTION, tid, {k: v for k, v in entry.items() if not k.startswith("_")})
    return own()[0][tid]


def remove(tid: str) -> None:
    """One of this computer's own toolsets taken out of config.toml (its scripts left in the
    config's toolsets/; environments built with it stay until removed)."""
    if tid not in _raw():
        raise ValueError(f"no toolset {tid} of this computer's own (wjtest toolset list)")
    config.set_setting(SECTION, tid, None)


# ---- the Toolsets page --------------------------------------------------------------------------

def toml_text(entry: dict) -> str:
    """A definition's keys as TOML, as `wjtest toolset add --from` and the page's editor take
    them: its own keys, then a [table] for each of its tables ([device.presets.phone] nested)."""
    import re as _re

    def key(k) -> str:
        return k if _re.fullmatch(r"[A-Za-z0-9_-]+", str(k)) else json.dumps(str(k))

    def table(d: dict, path: list[str]) -> list[str]:
        out = [f"{key(k)} = {config.toml_value(v)}" for k, v in d.items() if not isinstance(v, dict)]
        for k, v in d.items():
            if isinstance(v, dict):
                sub = table(v, [*path, key(k)])
                plain = any(not isinstance(x, dict) for x in v.values()) or not v
                out += ["", f"[{'.'.join([*path, key(k)])}]", *sub] if plain else sub
        return out
    lines = table({k: v for k, v in entry.items() if not str(k).startswith("_")}, [])
    while lines and not lines[0]:
        lines.pop(0)
    return "\n".join(lines) + "\n"


def review_state(tid: str, layout: config.Layout | None = None) -> str:
    """One of this computer's own: accepted (as it is now), changed (since it was) or new."""
    seen = reviewed(layout).get(tid)
    return "new" if not seen else "accepted" if seen == digest(tid) else "changed"


def save(tid: str, source: str, scripts: dict[str, str], new: bool) -> dict:
    """One of this computer's own toolsets written from the page's editor: source is its keys as
    TOML, scripts {file name: text} the ones given (those it names and not given are the config's
    toolsets/ ones already there). Checked before anything is written (ValueError says what's
    wrong). Not reviewed: it's reviewed before it's built here."""
    import shutil
    import tempfile
    import tomllib
    if new and tid in _raw():
        raise ValueError(f"there's already a toolset {tid}: give this one another id")
    if not new and tid not in _raw():
        raise ValueError(f"no toolset {tid} of this computer's own")
    try:
        entry = tomllib.loads(source)
    except tomllib.TOMLDecodeError as e:
        raise ValueError(f"its definition isn't TOML: {e}") from None
    if isinstance(entry.get("toolsets"), dict) and isinstance(entry["toolsets"].get(tid), dict):
        entry = entry["toolsets"][tid]                  # a whole [toolsets.<id>] file pasted
    named = set(_scripts_of(entry))
    for name, body in scripts.items():
        if not SCRIPT_RE.match(name):
            raise ValueError(f"{name!r}: a script's file name is lower-case letters, digits, . _ - and ends .sh or .ps1")
        if name not in named:
            raise ValueError(f"{name}: the definition doesn't name it (script = \"{name}\")")
        if len(body.encode()) > MAX_SCRIPT:
            raise ValueError(f"{name}: over {MAX_SCRIPT // 1024} KB")
    folder = scripts_dir()
    with tempfile.TemporaryDirectory() as tmp:
        for name in named:
            if name in scripts:
                (Path(tmp) / name).write_text(scripts[name])
            elif SCRIPT_RE.match(name) and (folder / name).is_file():
                shutil.copy2(folder / name, Path(tmp) / name)
        try:
            check(tid, entry, folder=Path(tmp))
        except ValueError as e:
            raise ValueError(str(e).replace(f" isn't in {tmp}", " isn't given").replace(f" in {tmp}", "")) from None
    folder.mkdir(parents=True, exist_ok=True)
    for name, body in scripts.items():
        part = folder / f".{name}.part"
        part.write_text(body)
        if name.endswith(".sh"):
            part.chmod(0o755)
        part.replace(folder / name)
    config.set_setting(SECTION, tid, {k: v for k, v in entry.items() if not str(k).startswith("_")})
    return own()[0].get(tid) or {}


def page(layout: config.Layout | None = None) -> list[dict]:
    """This computer's own toolsets as the page lists them: [{id, label, group, review} or {id,
    error}] (review: accepted, changed or new)."""
    good, bad = own()
    rows = [{"id": tid, "label": t["label"], "group": t.get("group", "Custom"), "review": review_state(tid, layout)}
            for tid, t in good.items()]
    return rows + [{"id": tid, "label": tid, "group": "Custom", "error": why} for tid, why in bad.items()]


def detail(tid: str, layout: config.Layout | None = None) -> dict | None:
    """A toolset as its page shows it: {id, label, group, custom, entry, toml, scripts: [{name,
    text}], device | device_error, review, digest} (custom: "" for wjtest's own). One of this
    computer's own that's wrong: {id, custom, error, toml, scripts} (to be put right). None when
    there's no such toolset."""
    from . import RECIPES, toolsets
    from .mobile import drivers
    cat = toolsets.catalog()
    raw = _raw()
    if tid not in cat:
        if tid not in raw:
            return None
        t = raw[tid]
        folder = scripts_dir()
        return {"id": tid, "label": str(t.get("label") or tid), "custom": "this computer", "error": own()[1].get(tid, ""),
                "toml": toml_text(t), "scripts": [{"name": n, "text": (folder / n).read_text(errors="replace")}
                                                  for n in _scripts_of(t) if SCRIPT_RE.match(n) and (folder / n).is_file()]}
    t = cat[tid]
    entry = {k: v for k, v in t.items() if not str(k).startswith("_")}
    out = {"id": tid, "label": t["label"], "group": t.get("group", ""), "custom": t.get("_origin", ""),
           "entry": entry, "toml": toml_text(raw[tid] if tid in raw and tid in own()[0] else entry)}
    files = []
    for n in _scripts_of(t):
        f = (Path(t["_dir"]) / n) if t.get("_dir") else (RECIPES / n if "/" in n else toolsets.script_path(tid, n))
        if f.is_file():
            files.append({"name": n, "text": f.read_text(errors="replace")})
    out["scripts"] = files
    try:
        defn = drivers.definition(tid)
    except drivers.DefinitionError as e:
        defn, out["device_error"] = None, str(e)
    if defn:
        out["device"] = {k: defn[k] for k in ("driver", "contract", "start", "overhead_mb", "default", "limits", "presets")}
    if tid in own()[0]:
        out["review"], out["digest"] = review_state(tid, layout), digest(tid)
    return out
