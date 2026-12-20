"""Recipes: a run's options saved under a name, outside the
project (~/.config/wjtest/runs.d/<name>.toml, or a pack: runs.d/<name>/recipe.toml with its
files) or in its wjtest.toml ([runs.<name>], or the whole of it read as one); wjtest's examples
and templates; pack repositories (org:<name>); and the command proposed for a source that has
none.
"""

from __future__ import annotations

import contextlib
import json
import re
import shutil
import subprocess
import tomllib
from pathlib import Path

from .. import config, ui
from . import options, spec

SCHEMA = 2                      # the newest recipe format this wjtest reads

# A recipe's keys, as `wjtest run` options: the options table's (options.py) and these.
KEYS = {"description", "source", "git", "ref", "on", "command", "packages", "env", "on_os",
        "schema", "extends",
        # A Start recipe: what Start brings in, and what it does with it.
        "action", "url", "path", "writable", "show",
        # A sequence: runs one after another, each a recipe's name or a run in full (sequence_items).
        "sequence"} | options.RECIPE_KEYS
# Keys of the format's second version: a recipe with any is written with schema = 2.
NEW_KEYS = {"toolsets", "params", "steps", "dir", "submodules", "lfs", "needs", "install", "try", "stages", "checks",
            "extends", "envs", "package"}
# wjtest.toml's own sections, read by from_project() (or left to wjtest test, deploy and check).
PROJECT_KEYS = {"project", "targets", "vars", "prepare", "deploy", "check", "tasks", "network", "report", "runs"}
PACK_FILE = "recipe.toml"
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
FAMILIES = ("apt", "dnf", "apk", "zypper", "pacman")
OSES = ("linux", "windows", "macos")


def recipes_dir() -> Path:
    return config.config_dir() / "runs.d"


def packs_dir() -> Path:
    """Pack repositories (wjtest recipes add): one clone each, by its name."""
    return config.config_dir() / "packs.d"


def _check(name: str, data: dict, where: str) -> dict | None:
    """A recipe's own keys; None (and why) when it's for a newer wjtest."""
    sv = data.get("schema", 1)
    if not isinstance(sv, int) or sv > SCHEMA:
        ui.warn(f"{where}: made for a newer wjtest (schema = {sv}; this one reads {SCHEMA}): skipped")
        return None
    unknown = set(data) - KEYS - PROJECT_KEYS - {"example"}
    if unknown:
        ui.warn(f"{where}: unknown keys {', '.join(sorted(unknown))} (left out)")
    # A recipe's own key written after its [packages] line belongs to that table in TOML (a
    # command there is no command at all): said, not taken for a package family.
    pk = data.get("packages")
    stray = sorted(set(pk) - set(spec.FAMILIES) - set(spec.NOT_LINUX)) if isinstance(pk, dict) else []
    if stray:
        ui.warn(f"{where}: [packages] has {', '.join(stray)}, which isn't a package family: a key after a "
                f"[table] line belongs to that table, so put it above [packages] (left out)")
        data = {**data, "packages": {k: v for k, v in pk.items() if k not in stray}}
    for w in lint(data):
        ui.warn(f"{where}: {w}")
    return {k: v for k, v in data.items() if k in KEYS}


# What a recipe's commands get wrong often.
UNLIMITED_JOBS = re.compile(r"(?:\bcmake\s+--build|\bmake)\b[^\n;&|]*?\s(--parallel|-j)(?=[ \t]*(?:$|[;&|)]|-|#))", re.M)
PS_DOTTED_D = re.compile(r"(?:^|[\s(])(-D[A-Za-z_][A-Za-z0-9_]*=[0-9]+\.[0-9][^\s'\"]*)", re.M)
MSYS2_QUOTED = re.compile(r"\bmsys2(?:\.cmd)?\s+'((?:[^']|'')*)'")
PS_SHELLS = (None, "", "pwsh", "powershell", "vsdev")


def _texts(data: dict) -> list[tuple[str, bool]]:
    """A recipe's commands: (text, PowerShell?)."""
    out: list[tuple[str, bool]] = []
    for k in ("command", "setup", "after"):
        if isinstance(data.get(k), str):
            out.append((data[k], False))
    for osn, t in (data.get("on_os") or {}).items():
        if isinstance(t, dict):
            for k in ("command", "setup", "after"):
                if isinstance(t.get(k), str):
                    out.append((t[k], osn == "windows"))
    for st in data.get("steps") or []:
        if not isinstance(st, dict) or not isinstance(st.get("run"), str):
            continue
        o = st.get("os")
        win_only = o == "windows" or o == ["windows"]
        out.append((st["run"], win_only and st.get("shell") in PS_SHELLS))
    return out


def lint(data: dict) -> list[str]:
    """What's likely wrong in a recipe's commands, said when it's read."""
    out = []
    for text, ps in _texts(data):
        # On Windows it's MSBuild's /m or Ninja's own default: a job per CPU.
        for m in [] if ps else UNLIMITED_JOBS.finditer(text):
            cm = m[0].lstrip().startswith("cmake")
            out.append(f"`{m[0].strip()}` with no number has make start a job for every file at once: "
                       + (f"leave {m[1]} out (CMAKE_BUILD_PARALLEL_LEVEL, the target's CPUs, decides) or give a number"
                          if cm else 'give a number, -j"$(getconf _NPROCESSORS_ONLN)"'))
        if ps:
            # Not inside '…': a string PowerShell passes whole (msys2 '…' too).
            code = re.sub(r"(?m)(^|\s)#.*$", r"\1", text)
            for m in PS_DOTTED_D.finditer(re.sub(r"'(?:[^']|'')*'", "''", code)):
                out.append(f"PowerShell splits {m[1]} at the dot (two arguments): quote it ('{m[1]}')")
            for m in MSYS2_QUOTED.finditer(text):
                if '"' in m[1]:
                    out.append("a \" inside msys2 '…' doesn't get through to bash: use a step with "
                               "shell = \"msys2\" (a bash script, no quoting)")
    return list(dict.fromkeys(out))


def _read(f: Path) -> dict | None:
    try:
        return tomllib.loads(f.read_text())
    except (tomllib.TOMLDecodeError, OSError) as e:
        ui.warn(f"{f}: {e} (skipped)")
        return None


DEEP = ("on_os", "install", "try", "stages", "checks", "needs", "package")


def merge(base: dict, over: dict) -> dict:
    """over's keys on base's: tables key by key (on_os, install, try... a level deeper); steps by
    name (merge_steps); anything else replaced."""
    out = dict(base)
    for k, v in over.items():
        if k == "steps" and isinstance(v, list) and isinstance(out.get(k), list):
            out[k] = merge_steps(out[k], v)
        elif isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = merge(out[k], v) if k in DEEP else {**out[k], **v}
        else:
            out[k] = v
    return out


def _oses(s: dict) -> set[str]:
    v = s.get("os") or list(OSES)
    return {v} if isinstance(v, str) else set(v)


def merge_steps(base: list, over: list) -> list:
    """An over step replaces base's of its name on the systems it's for (a template has one
    build for Linux and macOS, another for Windows: a build without os replaces both); a new one
    goes where its before or after says, else before base's package step, else last."""
    out = [dict(s) for s in base]
    for s in over:
        s = dict(s)
        before, after = s.pop("before", None), s.pop("after", None)
        n = s.get("name")
        hit = [i for i, x in enumerate(out) if n and x.get("name") == n and _oses(x) & _oses(s)]
        if hit:
            out[hit[0]] = s
            out = [x for i, x in enumerate(out) if i not in hit[1:]]
            continue
        names = [x.get("name") for x in out]
        at = len(out)
        if after in names:
            at = names.index(after) + 1
        elif before in names:
            at = names.index(before)
        elif "package" in names:
            at = names.index("package")
        out.insert(at, s)
    return out


def _subs(name: str, data: dict, where: str, f: Path) -> dict[str, dict]:
    """A file's recipe, and its [runs.<sub>] ones (named <name>.<sub>, or <sub> in a project),
    each with the top's keys under its own. A wjtest.toml's sections are read too (from_project)."""
    out: dict[str, dict] = {}
    runs = data.get("runs") if isinstance(data.get("runs"), dict) else {}
    own = _check(name, {k: v for k, v in data.items() if k != "runs"}, where)
    if own is None:
        return {}
    project = bool(PROJECT_KEYS & (set(data) - {"runs"}))
    top = merge(from_project(data, f.parent), own) if project else own
    if any(k in top for k in ("command", "steps", "on_os", "action", "try")) or not runs:
        out[name] = {**top, "_from": str(f)}
    # What a [runs.<sub>] takes from the top: its settings, not what it does. In a wjtest.toml the
    # top is the project's own test (its checks, its try), which a named build (an installer, a
    # package, screenshots) isn't.
    own_only = {"description", "command", "steps", "_notes"} | ({"checks", "try", "install", "stages", "on_os"} if project else set())
    for sub, r in runs.items():
        if isinstance(r, dict):
            c = _check(sub, r, f"{where} [runs.{sub}]")
            if c is not None:
                base = {k: v for k, v in top.items() if k not in own_only}
                out[f"{name}.{sub}" if name else sub] = {**merge(base, c), "_from": str(f)}
    return out


def _load_dir(d: Path, prefix: str = "") -> dict[str, dict]:
    """Recipes in a folder: <name>.toml files and <name>/recipe.toml packs."""
    out: dict[str, dict] = {}
    if not d.is_dir():
        return out
    for f in [*sorted(d.glob("*.toml")), *sorted(d.glob(f"*/{PACK_FILE}"))]:
        data = _read(f)
        if data is not None:
            name = f.parent.name if f.name == PACK_FILE else f.stem
            out.update({prefix + k: v for k, v in _subs(name, data, str(f), f).items()})
    return out


def load_all(project_root: Path | None = None) -> dict[str, dict]:
    """{name: recipe}: a project's wjtest.toml (as `project`) and its [runs.*], under the user's
    files and packs of the same name; and the pack repositories' (org:<name>)."""
    out: dict[str, dict] = {}
    if project_root and (project_root / "wjtest.toml").is_file():
        f = project_root / "wjtest.toml"
        for name, r in _subs("", _read(f) or {}, str(f), f).items():
            r.setdefault("source", str(project_root))
            out[name or "project"] = r
    out.update(_load_dir(recipes_dir()))
    for repo in sorted(packs_dir().iterdir()) if packs_dir().is_dir() else []:
        if repo.is_dir():
            out.update(_load_dir(repo / "recipes" if (repo / "recipes").is_dir() else repo, f"{repo.name}:"))
    return out


def pack_root(r: dict) -> Path | None:
    """A recipe's own folder, where its steps' scripts and files are: a pack's, or a project's
    root (its wjtest.toml's paths are the project's)."""
    f = Path(r.get("_from") or "")
    return f.parent if f.name in (PACK_FILE, "wjtest.toml") else None


def pack_files(r: dict) -> list[str]:
    """A pack's files, by their paths in it (not its recipe, nor version control's); a
    project's: its wjtest/ folder's."""
    root = pack_root(r)
    if not root:
        return []
    if Path(r["_from"]).name == "wjtest.toml":
        root = root / "wjtest"
    if not root.is_dir():
        return []
    out = [str(f.relative_to(root)) for f in root.rglob("*")
           if f.is_file() and f.name != PACK_FILE and not {".git", "__pycache__"} & set(f.relative_to(root).parts)]
    return sorted(out)[:500]


# ---- wjtest.toml as a recipe ------------------------------------------------

def from_project(data: dict, root: Path) -> dict:
    """A wjtest.toml's sections as a recipe's keys: [targets] as on, [vars] as params, [envs] as
    they are, [prepare.<os>] as toolsets, packages and a cached step, [deploy.<os>] as a build
    step, [check.<os>] as a test step (its command) or [try] (its app). Deploying into a kept
    machine, session hooks, checks' run.py, tasks: wjtest test's, and said so (_notes)."""
    r: dict = {}
    notes: list[str] = []
    proj = data.get("project") or {}
    if proj.get("name"):
        r["description"] = f"{proj['name']}'s wjtest.toml"
    if proj.get("exclude"):
        r["exclude"] = list(proj["exclude"])
    t = data.get("targets") or {}
    on = [*(t.get("vms") or []), *[f"docker:{c}" for c in t.get("containers") or []]]
    for v in t.get("vm") or []:
        if isinstance(v, str):
            on.append(v)
        elif isinstance(v, dict) and v.get("blueprint"):
            on.append(f"{v['env']}@{v['blueprint']}" if v.get("env") else v["blueprint"])
    if t.get("physical"):
        notes.append("[targets] physical")
    from ..mobile import projectapp
    on = [x for x in on if not projectapp.looks_like(x)]       # Android devices: wjtest test's
    if on:
        r["on"] = list(dict.fromkeys(on))
    if isinstance(data.get("envs"), dict):
        r["envs"] = data["envs"]
    vars_ = data.get("vars") or {}
    params = {k: str(v) for k, v in vars_.items() if not isinstance(v, dict)}
    if params:
        r["params"] = params
    oso: dict = {}
    for os_ in OSES:
        if isinstance(vars_.get(os_), dict):
            oso.setdefault(os_, {})["params"] = {k: str(v) for k, v in vars_[os_].items()}
    steps: list[dict] = []
    for os_ in OSES:
        pre = (data.get("prepare") or {}).get(os_) or {}
        if pre.get("toolsets"):
            oso.setdefault(os_, {})["toolsets"] = list(pre["toolsets"])
        if os_ == "linux" and pre.get("packages"):
            pk = pre["packages"]
            r["packages"] = pk if isinstance(pk, list) else {k: v for k, v in pk.items() if k in FAMILIES}
        if pre.get("script"):
            steps.append({"name": f"prepare-{os_}", "script": pre["script"], "files": list(pre.get("files") or []),
                          "os": os_, "cache": "layer", "shell": "pwsh" if os_ == "windows" else "sh"})
        if pre.get("session_hooks"):
            notes.append(f"[prepare.{os_}] session_hooks")
    dep = data.get("deploy") or {}
    msvc = any(str(x).startswith("msvc") for x in (oso.get("windows", {}).get("toolsets") or [])) or any(
        str(x).startswith("msvc") for e in (data.get("envs") or {}).values() if isinstance(e, dict)
        for x in e.get("toolsets") or [])
    for os_ in OSES:
        d = dep.get(os_) or {}
        cmd = d.get("command") or "\n".join(d.get("commands") or [])
        if cmd:
            steps.append({"name": "build" if os_ == "linux" else f"build-{os_}", "run": cmd, "os": os_,
                          **({"shell": "vsdev"} if os_ == "windows" and msvc else {})})
            notes.append(f"[deploy.{os_}] runs in the source directory, not ~/{d.get('dest') or '<project>-src'}")
        if d.get("scripts"):
            notes.append(f"[deploy.{os_}] scripts")
    if dep.get("files") or any((dep.get(o) or {}).get("files") for o in OSES):
        notes.append("[deploy] files")
    chk = data.get("check") or {}
    app: dict = {}
    for os_ in OSES:
        c = chk.get(os_) or {}
        if c.get("command"):
            steps.append({"name": "test" if os_ == "linux" else f"test-{os_}", "run": c["command"], "os": os_,
                          "reports": [re.sub(r"^~/[^/]+-src/", "", x) for x in c.get("reports") or []]})
        if c.get("app"):
            app[os_] = c["app"]
    if app:
        r["try"] = {"app": app}
        if (data.get("checks") or {}).get("dir"):
            r["checks"] = dict(data["checks"])
    elif (data.get("checks") or {}).get("dir"):
        notes.append(f"its checks ({data['checks']['dir']})")
    if steps:
        r["steps"] = steps
    if oso:
        r["on_os"] = oso
    for k in ("tasks", "network", "report"):
        if data.get(k):
            notes.append(f"[{k}]")
    if any(k == "container" for k in [*(data.get("prepare") or {}), *dep, *chk]):
        notes.append("the [*.container] sections")
    if "android" in dep or "android" in chk:
        notes.append("[deploy.android] and [check.android]")
    if notes:
        r["_notes"] = ["wjtest test's, not a run's: " + ", ".join(dict.fromkeys(notes))]
    return r


# ---- examples (Start › Examples) and templates: recipes shipped with wjtest -----------------------

EXAMPLE = "example:"
TEMPLATE = "template:"


def examples_dir() -> Path:
    return Path(__file__).resolve().parent.parent / "recipes" / "examples"


def templates_dir() -> Path:
    return Path(__file__).resolve().parent.parent / "recipes" / "templates"


def load_examples() -> dict[str, dict]:
    """{name: recipe}: wjtest's own examples (files or packs), each with its [example] table (what
    it is, what it makes, where it runs and has been tried) under "_example"."""
    out: dict[str, dict] = {}
    d = examples_dir()
    files = [*sorted(d.glob("*.toml")), *sorted(d.glob(f"*/{PACK_FILE}"))] if d.is_dir() else []
    for f in files:
        name = f.parent.name if f.name == PACK_FILE else f.stem
        data = _read(f)
        if data is None:
            continue
        ex = data.pop("example", None) or {}
        ex["targets"] = [t for t in ex.get("targets") or [] if isinstance(t, dict) and t.get("on")]
        c = _check(name, data, str(f))
        if c is not None:
            out[name] = {**c, "_from": str(f), "_example": ex}
    return out


def load_templates() -> dict[str, dict]:
    out: dict[str, dict] = {}
    d = templates_dir()
    for f in sorted(d.glob("*.toml")) if d.is_dir() else []:
        data = _read(f)
        if data is not None and (c := _check(f.stem, data, str(f))) is not None:
            out[f.stem] = {**c, "_from": str(f)}
    return out


def extend(r: dict) -> dict:
    """A recipe with what it extends under it (extends = "template:<name>", or another recipe's
    name): one level only."""
    ext = r.get("extends")
    if not ext:
        return r
    name = str(ext)
    if name.startswith(TEMPLATE):
        base = load_templates().get(name.removeprefix(TEMPLATE))
    else:
        base = load_all().get(name) or load_examples().get(name.removeprefix(EXAMPLE))
    if base is None:
        ui.die(f"extends = {name}: no such template ({', '.join(TEMPLATE + t for t in load_templates()) or 'none'}) "
               "or recipe")
    if base.get("extends"):
        ui.die(f"extends = {name}: it extends {base['extends']} itself (one level only)")
    under = {k: v for k, v in base.items() if not k.startswith("_") and k != "description"}
    out = merge(under, {k: v for k, v in r.items() if k != "extends"})
    out["_extends"] = name
    return out


def find(name: str, project_root: Path | None = None) -> dict | None:
    """A recipe by its name: a custom one, the project's, a pack repository's (org:<name>), then an
    example's (example:<name> says which), or a template; with what it extends under it."""
    if name.startswith(EXAMPLE):
        r = load_examples().get(name.removeprefix(EXAMPLE))
    elif name.startswith(TEMPLATE):
        r = load_templates().get(name.removeprefix(TEMPLATE))
    else:
        r = load_all(project_root).get(name) or load_examples().get(name)
    return extend(r) if r else None


# What a sequence's runs take from it: where the source is, and how it's copied.
SEQUENCE_SHARED = ("git", "ref", "source", "exclude", "submodules", "lfs", "_from")


def sequence_items(r: dict, project_root: Path | None = None) -> list[dict]:
    """A sequence recipe's runs, in order, each a recipe of its own with its "name": a
    `run = "<name>"` is that recipe (found as wjtest run finds it; a recipe in a wjtest.toml
    finds its project's), with the item's other keys over it; any other item is a run in full,
    with the sequence's source. ValueError says what's wrong."""
    seq = r.get("sequence")
    if not isinstance(seq, list) or not seq or not all(isinstance(x, dict) for x in seq):
        raise ValueError("sequence: a list of tables ([[sequence]]), one per run")
    f = Path(r.get("_from") or "")
    here = f.parent if f.name == "wjtest.toml" else project_root
    shared = {k: r[k] for k in SEQUENCE_SHARED if k in r}
    out = []
    for i, x in enumerate(seq, 1):
        own = {k: v for k, v in x.items() if k not in ("run", "name")}
        if x.get("run"):
            got = find(str(x["run"]), here)
            if not got:
                raise ValueError(f"sequence {i}: no recipe {x['run']}")
            if got.get("sequence"):
                raise ValueError(f"sequence {i}: {x['run']} is a sequence itself (put its runs in this one)")
            item = merge(got, own)
        else:
            c = _check(str(x.get("name") or i), own, f"{f.name or 'the recipe'} [[sequence]] {i}")
            item = merge(shared, c or {})
        if item.get("action"):
            raise ValueError(f"sequence {i}: a Start recipe ({item['action']}) can't be in a sequence")
        item["name"] = str(x.get("name") or x.get("run") or f"run {i}")
        out.append(item)
    return out


def for_dir(path: Path, project_root: Path | None = None) -> list[str]:
    """Recipes whose source is this directory."""
    path = path.resolve()
    hits = []
    for name, r in load_all(project_root).items():
        src = r.get("source")
        if src and Path(src).expanduser().resolve() == path:
            hits.append(name)
    return hits


# ---- writing --------------------------------------------------------------------------------------

BARE = re.compile(r"^[A-Za-z0-9_-]+$")


def _key(k: str) -> str:
    return k if BARE.match(k) else json.dumps(k)


def _toml_value(v) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return str(v)
    if isinstance(v, str):
        if "\n" in v and "'''" not in v:
            return "'''\n" + v + "'''"
        return json.dumps(v)
    if isinstance(v, list):
        return "[" + ", ".join(_toml_value(x) for x in v) + "]"
    if isinstance(v, dict):
        return "{ " + ", ".join(f"{_key(k)} = {_toml_value(x)}" for k, x in v.items()) + " }"
    raise TypeError(type(v))


def _empty(v) -> bool:
    return v is None or v is False or (isinstance(v, (str, list, dict)) and not v)


def _is_array_of_tables(v) -> bool:
    return isinstance(v, list) and bool(v) and all(isinstance(x, dict) for x in v)


def _table(path: list[str], t: dict, lines: list[str]) -> None:
    items = [(k, v) for k, v in t.items() if not str(k).startswith("_") and not _empty(v)]
    plain = [(k, v) for k, v in items if not isinstance(v, dict) and not _is_array_of_tables(v)]
    subs = [(k, v) for k, v in items if isinstance(v, dict)]
    arrays = [(k, v) for k, v in items if _is_array_of_tables(v)]
    if path and (plain or not (subs or arrays)):
        lines += ["", f"[{'.'.join(_key(p) for p in path)}]"]
    lines += [f"{_key(k)} = {_toml_value(v)}" for k, v in plain]
    for k, v in subs:
        _table([*path, k], v, lines)
    for k, v in arrays:
        for x in v:
            lines += ["", f"[[{'.'.join(_key(p) for p in [*path, k])}]]"]
            lines += [f"{_key(kk)} = {_toml_value(vv)}" for kk, vv in x.items() if not _empty(vv)]


def dumps(r: dict) -> str:
    """A recipe as TOML: plain keys first (schema at the top), then its tables, then [[steps]]
    in their order."""
    ordered = {k: r[k] for k in sorted(r)}
    if "schema" in ordered:
        ordered = {"schema": ordered.pop("schema"), **ordered}
    lines: list[str] = []
    _table([], ordered, lines)
    return "\n".join(lines).lstrip("\n") + "\n"


def planned(name: str, r: dict, files: dict[str, str | None] | None = None) -> tuple[Path, str, bool]:
    """What save() would write, with nothing written: the recipe's file, its text, and whether
    it's a pack (<name>/recipe.toml beside its files)."""
    if not NAME_RE.match(name):
        ui.die(f"a recipe's name: letters, digits, . _ - ({name})")
    d = recipes_dir()
    r = {k: v for k, v in r.items() if not k.startswith("_")}
    if NEW_KEYS & set(r) and "schema" not in r:
        r["schema"] = SCHEMA
    pack = d / name
    for rel in files or {}:
        f = (pack / rel).resolve()
        if not rel.strip() or not f.is_relative_to(pack.resolve()) or f == (pack / PACK_FILE).resolve():
            ui.die(f"{rel}: a path inside the pack (not its recipe.toml)")
    if files or (pack / PACK_FILE).is_file():
        return pack / PACK_FILE, dumps(r), True
    return d / f"{name}.toml", dumps(r), False


def save(name: str, r: dict, files: dict[str, str | None] | None = None) -> Path:
    """A recipe in runs.d: <name>.toml, or a pack (<name>/recipe.toml beside its files) when it
    has files or is one already. files: {path: text}; a path given None is deleted."""
    f, text, is_pack = planned(name, r, files)
    f.parent.mkdir(parents=True, exist_ok=True)
    if is_pack:
        pack = f.parent
        for rel, body in (files or {}).items():
            g = pack / rel
            if body is None:
                g.unlink(missing_ok=True)
            else:
                g.parent.mkdir(parents=True, exist_ok=True)
                g.write_text(body)
        (recipes_dir() / f"{name}.toml").unlink(missing_ok=True)
    f.write_text(text)
    return f


def delete(name: str) -> bool:
    """A custom recipe removed (a pack with its files); False when there's none of that name."""
    d = recipes_dir()
    if not NAME_RE.match(name):
        return False
    if (d / f"{name}.toml").is_file():
        (d / f"{name}.toml").unlink()
        return True
    if (d / name / PACK_FILE).is_file():
        shutil.rmtree(d / name)
        return True
    return False


def editable(r: dict) -> bool:
    return str(r.get("_from", "")).startswith(str(recipes_dir()) + "/")


# ---- pack repositories ------------------------------------------------------

def repo_name(url: str) -> str:
    n = re.sub(r"\.git$", "", url.rstrip("/").rpartition("/")[2]).removeprefix("wjtest-")
    return re.sub(r"[^A-Za-z0-9_-]+", "-", n).strip("-").lower() or "packs"


def add_repo(url: str, name: str | None = None) -> tuple[str, dict[str, dict]]:
    """A pack repository cloned (its recipes become <name>:<recipe>); its recipes, to show
    before any of them runs. Only the user adds one, and nothing of it runs on this computer:
    its steps run in machines and containers."""
    name = name or repo_name(url)
    if not NAME_RE.match(name) or ":" in name:
        ui.die(f"{name}: a pack repository's name: letters, digits, . _ -")
    dest = packs_dir() / name
    if dest.exists():
        ui.die(f"{name}: there's a pack repository of that name (wjtest recipes update {name}, or --name)")
    dest.parent.mkdir(parents=True, exist_ok=True)
    if subprocess.run(["git", "clone", "-q", "--depth", "1", "--", url, str(dest)]).returncode != 0:
        shutil.rmtree(dest, ignore_errors=True)
        ui.die(f"could not clone {url}")
    return name, {k: v for k, v in load_all().items() if k.startswith(name + ":")}


def update_repo(name: str) -> None:
    dest = packs_dir() / name
    if not NAME_RE.match(name) or not (dest / ".git").is_dir():
        ui.die(f"no pack repository {name} ({', '.join(repos()) or 'none added'})")
    if subprocess.run(["git", "-C", str(dest), "pull", "-q", "--ff-only"]).returncode != 0:
        ui.die(f"could not update {name}")


def remove_repo(name: str) -> None:
    dest = packs_dir() / name
    if not NAME_RE.match(name) or not dest.is_dir():
        ui.die(f"no pack repository {name} ({', '.join(repos()) or 'none added'})")
    shutil.rmtree(dest)


def repos() -> dict[str, str]:
    """{name: url} of the pack repositories added."""
    out = {}
    for d in sorted(packs_dir().iterdir()) if packs_dir().is_dir() else []:
        if (d / ".git").is_dir():
            out[d.name] = subprocess.run(["git", "-C", str(d), "remote", "get-url", "origin"], capture_output=True,
                                         text=True).stdout.strip()
    return out


# ---- Suggest: a recipe proposed from what's at the top of a repository ------

def suggest(root: Path | None, url: str = "") -> dict:
    """{recipe, why, skipped, example, workflow}: a known project (an example of the same
    repository) first; else the project's own wjtest.toml; else its CI workflow (the best build
    job), with the toolsets its build files ask for; else detect()'s command. Read only."""
    if not root:
        return {}
    return {**_suggest_one(root, url), "candidates": candidates(root, url)}


def _suggest_one(root: Path, url: str) -> dict:
    from . import workflows
    norm = lambda u: re.sub(r"(\.git)?/*$", "", str(u or "").lower().removeprefix("https://").removeprefix("http://"))  # noqa: E731
    if url:
        for name, r in load_examples().items():
            if r.get("git") and norm(r["git"]) == norm(url):
                return {"example": name, "why": f"wjtest's example {name} builds this repository"}
    if (root / "wjtest.toml").is_file() and (root / "wjtest.toml").stat().st_size:
        f = root / "wjtest.toml"
        data = _read(f) or {}
        r = from_project(data, root)
        # Its named builds ([runs.<name>]: an installer, a package...), offered beside it.
        choices = [{"name": n, "description": x.get("description") or "",
                    "recipe": {k: v for k, v in x.items() if not k.startswith("_") and k != "source"}}
                   for n, x in _subs("", data, str(f), f).items() if n]
        if r.get("steps") or r.get("on") or choices:
            return {"recipe": {k: v for k, v in r.items() if not k.startswith("_")} if r.get("steps") or r.get("on") else None,
                    "why": "its wjtest.toml", "skipped": r.get("_notes") or [], "choices": choices}
    names = {p.name for p in root.iterdir()}
    android = gradle_kind(root, names) == "android"
    toolsets = workflows.toolsets_for(names, android=android)
    best: dict = {}
    wf = root / ".github" / "workflows"
    for f in sorted(wf.glob("*.y*ml")) if wf.is_dir() else []:
        try:
            got = workflows.to_recipe(workflows.loads(f.read_text(errors="replace")), f.name)
        except Exception:  # noqa: BLE001 - a workflow it can't read: the next one
            continue
        if len(got.get("steps") or []) > len(best.get("steps") or []):
            best, best["_file"] = got, f.name
    if best.get("steps"):
        r = {k: v for k, v in best.items() if not k.startswith("_")}
        if not r.get("toolsets") and not r.get("on_os") and toolsets:
            r["toolsets"] = toolsets
        elif android:
            with_sdk(r)
        if ".gitmodules" in names:
            r["submodules"] = True
        return {"recipe": r, "why": f".github/workflows/{best['_file']}", "skipped": best.get("_skipped") or [],
                "workflow": best["_file"], "systems": best.get("_oses") or []}
    d = detect(root)
    if not d:
        return {"recipe": {"toolsets": toolsets}, "why": "its build files"} if toolsets else {}
    r = {"command": d.get("command") or "", **({"toolsets": toolsets} if toolsets else {"packages": d.get("packages")})}
    for k in ("reports", "artifacts"):
        if d.get(k):
            r[k] = d[k]
    return {"recipe": r, "why": d.get("why") or ""}


# ---- every candidate ---------------------------------------------------------

# Build files, newest build system first: when a project has several, the newer is usually its
# build and the older a wrapper. (file, title, command, packages)
BUILD_FILES = [
    ("Cargo.toml", "cargo test", "cargo build && cargo test", ["cargo"]),
    ("go.mod", "go test", "go build ./... && go test -json ./... > go-test.json; go test ./...", ["golang"]),
    ("pyproject.toml", "pytest", "python3 -m venv .v && .v/bin/pip install -q -e '.[test]' pytest && "
                                 ".v/bin/pytest --junitxml=junit.xml", ["python3", "python3-venv", "python3-pip"]),
    ("gradle", "gradle", "", ["gradle", "default-jdk-headless"]),        # settings.gradle(.kts) or build.gradle(.kts)
    ("meson.build", "meson test", "meson setup build && meson test -C build", ["meson", "ninja-build", "g++"]),
    ("CMakeLists.txt", "cmake", "", ["cmake", "g++", "make"]),
    ("package.json", "npm", "", ["nodejs", "npm"]),
    ("setup.py", "pytest", "python3 -m venv .v && .v/bin/pip install -q -e . pytest && .v/bin/pytest --junitxml=junit.xml",
     ["python3", "python3-venv", "python3-pip"]),
    ("Makefile", "make", "", ["make", "gcc"]),
]
COMPOSE_FILES = ("docker-compose.yml", "docker-compose.yaml", "compose.yaml", "compose.yml")
# The systems a build file's command runs on as it is (sh: make's on Windows is MSYS2's, not
# this); None: every system (PowerShell runs these lines too).
FILE_SYSTEMS = {"Makefile": ["linux", "macos"], "docker-compose": ["linux"], "gradle": ["linux", "macos"]}
GRADLE_FILES = ("settings.gradle.kts", "settings.gradle", "build.gradle.kts", "build.gradle")
# The Android Gradle plugin, as a project's top build file names it (plugins {} by id or by the
# version catalog's alias, or an old buildscript's classpath).
ANDROID_PLUGIN_RE = re.compile(r"com\.android\.(application|library|tools\.build:gradle)|plugins\.android\.(application|library)")
# Gradle's JUnit XML, every module's (test, and an Android app's testDebugUnitTest).
GRADLE_REPORTS = ["**/build/test-results/**/TEST-*.xml"]
APK_DEBUG = "*/build/outputs/apk/**/debug/*.apk"          # a flavoured app's too (apk/<flavour>/debug)


def gradle_kind(root: Path, names: set[str]) -> str | None:
    """"android" (an Android Gradle project: its top build file uses the Android plugin), "jvm"
    (another Gradle project), None (not one)."""
    present = [f for f in GRADLE_FILES if f in names]
    if not present:
        return None
    for f in present:
        with contextlib.suppress(OSError):
            if ANDROID_PLUGIN_RE.search((root / f).read_text(errors="replace")):
                return "android"
    return "jvm"


def with_sdk(r: dict) -> dict:
    """A CI job's recipe for an Android project, with the Android SDK (a CI runner has one
    already; setup-java gives only its JDK): added to its toolsets, or to each of Linux's and
    macOS's."""
    if r.get("toolsets"):
        r["toolsets"] = [*dict.fromkeys([*r["toolsets"], "android-sdk"])]
    for o, x in (r.get("on_os") or {}).items():
        if o in ("linux", "macos") and isinstance(x, dict) and x.get("toolsets"):
            x["toolsets"] = [*dict.fromkeys([*x["toolsets"], "android-sdk"])]
    return r


def _gradle(root: Path, names: set[str]) -> str:
    """How its build runs Gradle: its wrapper when it has one (the version it was written for)."""
    return "chmod +x gradlew && ./gradlew --no-daemon" if "gradlew" in names else "gradle --no-daemon"


def systems_of(r: dict) -> list[str] | None:
    """The systems a recipe's work is for, when it says: its steps' (a step without os: any),
    else its per-system commands' when it has no shared one. None: any system."""
    steps = r.get("steps") or []
    if steps:
        got: set[str] = set()
        for st in steps:
            o = st.get("os") if isinstance(st, dict) else None
            if not o:
                return None
            got |= {o} if isinstance(o, str) else set(o)
        return [x for x in OSES if x in got]
    if r.get("command"):
        return None
    per = [o for o in OSES if ((r.get("on_os") or {}).get(o) or {}).get("command")]
    return per or None


def _from_file(root: Path, names: set[str], file: str, title: str, command: str, packages: list[str]) -> list[dict]:
    """A build file's candidates: its command (npm: its test and each script; make: the build,
    then its check or test target)."""
    from . import workflows
    kind = gradle_kind(root, names) if file == "gradle" else None
    ts = workflows.toolsets_for(names & set(GRADLE_FILES), android=kind == "android") if kind else workflows.toolsets_for({file})
    base = {"toolsets": ts} if ts else {"packages": packages}
    src = next((f for f in GRADLE_FILES if f in names), file) if kind else file

    # An Android project's rows: Linux (the SDK's toolset is in Linux machines and on a Mac's own
    # host, not in a macOS VM: Start would pick one).
    systems = ["linux"] if kind == "android" else FILE_SYSTEMS.get(file)

    def one(cid: str, t: str, cmd: str, about: str, **more) -> dict:
        return {"id": cid, "kind": "file", "title": t, "about": about, "from": src,
                "recipe": {"command": cmd, **base, **more}, "left": [], "systems": systems}
    if kind == "android":
        # The debug APK, installed and started on a device by the install check (on the build's
        # computer unless the run names one: run/core.py plan_tries); the unit tests on the JVM.
        gw = _gradle(root, names)
        return [one("gradle:assembleDebug", "gradle assembleDebug", f"{gw} assembleDebug",
                    "builds the app's debug APK; the install check tries it on an Android device",
                    artifacts=[APK_DEBUG], install={"android": "*.apk"}, **{"try": {"wait": "15s"}}),
                one("gradle:testDebugUnitTest", "gradle testDebugUnitTest", f"{gw} testDebugUnitTest",
                    "its unit tests, on the JVM (no device)", reports=GRADLE_REPORTS)]
    if kind == "jvm":
        return [one("gradle:build", "gradle build", f"{_gradle(root, names)} build",
                    "compiles, tests and assembles every module", reports=GRADLE_REPORTS)]
    if file == "CMakeLists.txt":
        text = (root / file).read_text(errors="replace")
        tests = bool(re.search(r"enable_testing|add_test", text, re.I))
        return [one("file:CMakeLists.txt", "cmake build" + (" and ctest" if tests else ""),
                    "cmake -B build && cmake --build build" + (" && ctest --test-dir build --output-junit junit.xml" if tests else ""),
                    "configures and builds" + (", then runs its tests" if tests else ""))]
    if file == "package.json":
        try:
            scripts = json.loads((root / file).read_text()).get("scripts", {}) or {}
        except (ValueError, OSError, AttributeError):
            scripts = {}
        install = "npm ci" if "package-lock.json" in names else "npm install"
        out = []
        test = scripts.get("test")
        if test and "no test specified" not in str(test):
            out.append(one("npm:test", "npm test", f"{install} && npm test", str(test)[:120]))
        for k, v in scripts.items():
            if k != "test":
                out.append(one(f"npm:{k}", f"npm run {k}", f"{install} && npm run {k}", str(v)[:120]))
        return out or [one("npm:install", install, install, "installs its packages (it has no scripts)")]
    if file == "Makefile":
        f = root / ("Makefile" if "Makefile" in names else "makefile")
        text = f.read_text(errors="replace")
        out = [one("make:all", "make", "make", "its default target")]
        for t in ("check", "test"):
            if re.search(rf"^{t}\s*:", text, re.M):
                out.append(one(f"make:{t}", f"make {t}", f"make && make {t}", f"builds, then its {t} target"))
        return out
    if file == "go.mod":
        return [one("file:go.mod", title, command, "builds every package, then tests them", reports=["go-test.json"])]
    return [one(f"file:{file}", title, command, {"Cargo.toml": "builds, then runs its tests",
                                                 "pyproject.toml": "installs it in a venv, then runs pytest",
                                                 "setup.py": "installs it in a venv, then runs pytest",
                                                 "meson.build": "configures, builds and tests"}.get(file, ""))]


def candidates(root: Path | None, url: str = "") -> list[dict]:
    """Everything Start's Suggest can offer for the project at root (its top folder, as peek.py
    has it), in order: its wjtest.toml's own test and named runs, wjtest's example of it, every
    CI job that runs something (build and test jobs first), its build files (newest build system
    first). Each {id, kind, title, about, from, recipe, left}; a wjtest.toml sequence's runs
    under "items", an example's name under "example". Read only."""
    from . import workflows
    if not root:
        return []
    out: list[dict] = []
    clean = lambda r: {k: v for k, v in r.items() if not k.startswith("_") and k != "source"}  # noqa: E731
    f = root / "wjtest.toml"
    if f.is_file() and f.stat().st_size:
        data = _read(f) or {}
        p = from_project(data, root)
        # Offered when a run does something of it: a build, a test or Try it, not a prepare alone.
        if any(st.get("run") for st in p.get("steps") or []) or p.get("try"):
            name = (data.get("project") or {}).get("name") or "project"
            out.append({"id": "toml:project", "kind": "toml", "title": f"{name} test",
                        "about": "the project's own build and test", "from": "wjtest.toml",
                        "recipe": clean(p), "left": p.get("_notes") or [], "systems": systems_of(p)})
        for n, r in _subs("", data, str(f), f).items():
            if not n:
                continue
            c = {"id": f"toml:{n}", "kind": "toml", "title": n, "about": r.get("description") or "",
                 "from": "wjtest.toml", "recipe": clean(r), "left": [], "systems": systems_of(r)}
            if r.get("sequence"):
                try:
                    c["items"] = [{"title": x["name"], "recipe": clean(x)} for x in sequence_items({**r, "_from": str(f)}, root)]
                except ValueError as e:
                    c["left"] = [str(e)]
                c["about"] = c["about"] or "runs " + ", ".join(i["title"] for i in c.get("items", []))
            out.append(c)
    norm = lambda u: re.sub(r"(\.git)?/*$", "", str(u or "").lower().removeprefix("https://").removeprefix("http://"))  # noqa: E731
    if url:
        for n, r in load_examples().items():
            if r.get("git") and norm(r["git"]) == norm(url):
                out.append({"id": f"example:{n}", "kind": "example", "systems": None, "title": f"wjtest's example {n}",
                            "about": ((r.get("_example") or {}).get("title") or r.get("description") or ""),
                            "from": "wjtest's examples", "example": n, "recipe": {}, "left": []})
    names = {p.name for p in root.iterdir()}
    ci: list[tuple] = []
    android = gradle_kind(root, names) == "android"
    wf = root / ".github" / "workflows"
    for w in sorted(wf.glob("*.y*ml")) if wf.is_dir() else []:
        try:
            doc = workflows.loads(w.read_text(errors="replace"))
        except Exception:  # noqa: BLE001 - a workflow it can't read: the next one
            continue
        for jid, job, score in workflows.ranked_jobs(doc):
            r = workflows.to_recipe(doc, w.name, jid)
            if not r.get("steps"):
                continue
            rec = {k: v for k, v in r.items() if not k.startswith("_")}
            files_ts = workflows.toolsets_for(names, android=android)
            if not rec.get("toolsets") and not rec.get("on_os") and files_ts:
                rec["toolsets"] = files_ts
            elif android:
                with_sdk(rec)
            if ".gitmodules" in names:
                rec["submodules"] = True
            oses = r.get("_oses") or []
            ci.append((score, {"id": f"ci:{w.name}#{jid}", "kind": "ci", "title": f"{w.stem} › {job.get('name') or jid}",
                               "about": f"{len(rec['steps'])} step{'s' if len(rec['steps']) != 1 else ''} on {', '.join(oses)}",
                               "from": f".github/workflows/{w.name}", "recipe": rec, "left": r.get("_skipped") or [],
                               "systems": oses}))
    out += [c for _, c in sorted(ci, key=lambda x: x[0], reverse=True)]
    for file, title, command, packages in BUILD_FILES:
        if file in names or (file == "Makefile" and "makefile" in names) or (file == "gradle" and gradle_kind(root, names)):
            if file == "setup.py" and "pyproject.toml" in names:
                continue
            out += _from_file(root, names, file, title, command, packages)
    for file in COMPOSE_FILES:
        if file in names:
            out.append({"id": f"file:{file}", "kind": "file", "title": "docker compose", "from": file,
                        "about": "starts containers: give the command (it needs a VM with Docker)",
                        "recipe": {"command": "", "packages": ["docker"]}, "left": [], "systems": ["linux"]})
            break
    return out


# ---- detection --------------------------------------------------------------

def detect(root: Path | None) -> dict | None:
    """{command, packages, why} for the build system found at root; None when nothing is (or
    there's no such folder)."""
    if not root or not root.is_dir():
        return None
    has = lambda n: (root / n).exists()  # noqa: E731
    if has("CMakeLists.txt"):
        text = (root / "CMakeLists.txt").read_text(errors="replace")
        test = " && ctest --test-dir build --output-junit junit.xml" if re.search(r"enable_testing|add_test", text, re.I) \
            else ""
        return {"command": f"cmake -B build && cmake --build build{test}", "packages": ["cmake", "g++", "make"],
                "why": "CMakeLists.txt"}
    kind = gradle_kind(root, {p.name for p in root.iterdir()})
    if kind:
        names = {p.name for p in root.iterdir()}
        if kind == "android":
            return {"command": f"{_gradle(root, names)} assembleDebug", "packages": ["gradle", "default-jdk-headless"],
                    "why": "an Android Gradle project", "artifacts": [APK_DEBUG]}
        return {"command": f"{_gradle(root, names)} build", "packages": ["gradle", "default-jdk-headless"],
                "why": "build.gradle", "reports": GRADLE_REPORTS}
    if has("meson.build"):
        return {"command": "meson setup build && meson test -C build", "packages": ["meson", "ninja-build", "g++"],
                "why": "meson.build"}
    if has("Cargo.toml"):
        return {"command": "cargo test", "packages": ["cargo"], "why": "Cargo.toml"}
    if has("package.json"):
        try:
            scripts = json.loads((root / "package.json").read_text()).get("scripts", {}) or {}
        except (ValueError, OSError):
            scripts = {}
        install = "npm ci" if has("package-lock.json") else "npm install"
        if "test" in scripts and "no test specified" not in str(scripts["test"]):
            cmd = f"{install} && npm test"
        elif scripts:
            cmd = f"{install} && npm run {next(iter(scripts))}"
        else:
            cmd = install
        out = {"command": cmd, "packages": ["nodejs", "npm"], "why": "package.json"}
        if scripts:
            out["choices"] = [f"npm run {s}" for s in scripts]
        return out
    if has("pyproject.toml") or has("setup.py"):
        return {"command": "python3 -m venv .v && .v/bin/pip install -q -e '.[test]' pytest && "
                           ".v/bin/pytest --junitxml=junit.xml",
                "packages": ["python3", "python3-venv", "python3-pip"], "why": "pyproject.toml" if has("pyproject.toml")
                else "setup.py"}
    if has("go.mod"):
        return {"command": "go test -json ./... > go-test.json; go test ./...", "packages": ["golang"],
                "why": "go.mod", "reports": ["go-test.json"]}
    if has("Makefile") or has("makefile"):
        text = (root / ("Makefile" if has("Makefile") else "makefile")).read_text(errors="replace")
        tgt = "check" if re.search(r"^check\s*:", text, re.M) else "test" if re.search(r"^test\s*:", text, re.M) else ""
        return {"command": "make" + (f" && make {tgt}" if tgt else ""), "packages": ["make", "gcc"], "why": "Makefile"}
    for f in ("docker-compose.yml", "docker-compose.yaml", "compose.yaml", "compose.yml"):
        if has(f):
            return {"command": "", "packages": ["docker"], "why": f, "compose": True}
    return None
