"""Container environments: tools layers on a target's setup image (or on any
layer above it), identified by what's asked of them, never by who asks; the names that resolve
to one (a target, an alias, a project's or this computer's [envs]); what each layer got (its
contents fingerprint) and what uses it (its refs).

    wjtest-<target>:base          the distribution and its desktop (the blueprint's)
      wjtest-<target>             wjtest's setup
        wjtest-tools:<key>        toolsets and packages, from a request (this module)
          a tweak                 a container saved as a layer (save_tweak)
          wjtest-<target>:<project>-<hash>   a project's own layer (providers/container.py)

A tools layer's key is sha256(its parent image's id, its normalized spec)[:16] (spec()): the
toolsets with what they require in the catalog's order, each installer's version and checksum
for the build's architecture, the packages each resolves to, the other packages sorted, the
family. Its labels say only what it is; who uses it is kept here (state/layers.json).

A name resolves (resolve()) to a Resolved: the image to run, the target it's on (its desktop,
driver, network, appearance) and how it got there:

    debian-13-xfce                its setup image
    qt-dev@debian-13-xfce         [envs.qt-dev] (the project's, else this computer's) on its
                                  setup; an alias qt-dev that names a layer stands in for it
    mybuild                       an alias: env:<env>@<target>, image:<id>, or a
                                  target (aliases.py)
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import re
import secrets
import shutil
import subprocess
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

from .. import config, toolsets, ui, util

REPO = "wjtest-tools"
KEY_LEN = 16
# What a layer records of its contents: the family's installed packages and versions.
LIST_PACKAGES = ("dpkg-query -W -f '${Package} ${Version}\\n' 2>/dev/null || rpm -qa --qf '%{NAME} %{VERSION}-%{RELEASE}\\n' 2>/dev/null"
                 " || pacman -Q 2>/dev/null || apk info -v 2>/dev/null")
TOOLS_MAX_AGE_DAYS = 30


# ---- the record: what each layer is, got, and is used by -------------------------------------

def _state() -> Path:
    return config.Layout().state


def _db_path() -> Path:
    return _state() / "layers.json"


def _read_db(p: Path) -> dict:
    """The record. A damaged one is never written over: it's kept beside it, and the copy from
    before its last change is used (none: an empty one)."""
    def load(f: Path) -> dict:
        data = json.loads(f.read_text())
        if not isinstance(data, dict):
            raise ValueError("not a table")
        return data
    if not p.exists():
        return {}
    try:
        return load(p)
    except ValueError:
        kept = p.with_name(f"layers.damaged-{time.strftime('%Y%m%d-%H%M%S')}.json")
        shutil.copyfile(p, kept)
        bak = p.with_suffix(".bak")
        data = {}
        with contextlib.suppress(OSError, ValueError):
            data = load(bak)
        p.write_text(json.dumps(data, indent=1, sort_keys=True) + "\n")
        ui.warn(f"{p} was damaged: kept as {kept.name}, " + ("put back from the copy before its last change" if data
                else "and no copy to put it back from, so the layers show as left over"))
        return data


@contextlib.contextmanager
def layers_db(write: bool = False):
    """state/layers.json, locked while it's read and (write) written back:
    {"layers": {key: {...}}, "tweaks": {image id: {...}}}."""
    p = _db_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    lock = util.lock_file(p.with_suffix(".lock"), wait_s=30)
    try:
        data = _read_db(p)
        data.setdefault("layers", {})
        data.setdefault("tweaks", {})
        yield data
        if write:
            tmp = p.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, indent=1, sort_keys=True) + "\n")
            if p.exists():
                shutil.copyfile(p, p.with_suffix(".bak"))     # the one before: what a damaged file is put back from
            tmp.replace(p)
    finally:
        lock.close()


def layers() -> dict[str, dict]:
    with layers_db() as d:
        return d["layers"]


def tweaks() -> dict[str, dict]:
    with layers_db() as d:
        return d["tweaks"]


def record(key: str) -> dict | None:
    return layers().get(key)


def touch(image_or_key: str, kind: str, name: str) -> None:
    """Records that a project or a run used a layer (an alias's use is read from
    config.toml when asked: refs())."""
    with layers_db(write=True) as d:
        rec = d["layers"].get(image_or_key) or next((r for r in d["layers"].values() if r.get("image") == image_or_key), None) \
            or d["tweaks"].get(image_or_key)
        if rec is not None:
            rec.setdefault("refs", {})[f"{kind}:{name}"] = {"kind": kind, "name": name, "last": time.time()}


def names_now(e: str | None = None) -> list[dict]:
    """This computer's environments where they're put on Docker images, and what each comes to now:
    {kind: environment, name, target, request, key} (key "": can't be told)."""
    from ..providers import container as cp
    e = e or util.engine()
    out, setups = [], {}
    for env, target in placed():
        if target.startswith("vm:"):
            continue
        with contextlib.suppress(Exception, ui.Fatal):
            r = resolve(f"{env}@{target}")
            if r.kind != "tools" or r.request is None:
                continue
            if r.target not in setups:
                setups[r.target] = cp.image_id(e, r.parent) if e else ""
            sysm = cp.blueprint(r.target).manifest.get("system", {})
            # Each level of a stack (its own layer last), each on the one below: a key can be told
            # while the one under it is built.
            parent = setups[r.target]
            levels = r.levels or [{"request": r.request}]
            for i, lv in enumerate(levels):
                row = {"kind": "environment", "name": env, "target": r.target, "request": normalize_request(lv["request"]), "key": ""}
                if parent:
                    row["key"] = key(parent, spec(lv["request"], sysm.get("family", "apt"), str(sysm.get("distro", "")),
                                                  toolsets.build_arch(), have_below(levels, i)))
                    parent = cp.image_id(e, tag(row["key"])) if i < len(levels) - 1 else ""
                out.append(row)
    return out


def refs(key_or_image: str, *, recent_days: float = 14, names: list[dict] | None = None, _seen: frozenset = frozenset()) -> list[dict]:
    """What uses a layer now, by its key or its image's id: aliases naming it (by key, by image,
    by an environment that comes to it), projects and runs that used it lately, and the layers on it that are used. names: names_now(), when asking for many.

    Each says whether it keeps the layer (blocks: True) or is only said when it goes: what can't
    be had again does (an alias naming its image, a container saved on it, a layer on it that
    blocks); what's built again doesn't (an environment's next run builds it, a project's next run
    its image, and runs keep their results)."""
    from ..catalog import aliases
    names = names_now() if names is None else names
    out: list[dict] = []
    with layers_db() as d:
        recs, tws = d["layers"], d["tweaks"]
    k = key_or_image if key_or_image in recs else next((x for x, r in recs.items() if r.get("image") == key_or_image), "")
    rec = recs.get(k) or tws.get(key_or_image) or {}
    image = rec.get("image", key_or_image if key_or_image.startswith("sha256:") else "")
    for r in (rec.get("refs") or {}).values():
        if r["kind"] == "project" or time.time() - r.get("last", 0) < recent_days * 86400:
            out.append({**r, "blocks": False})
    bare = image.removeprefix("sha256:")
    for a, v in aliases.layer_aliases().items():
        named = v.removeprefix("image:").removeprefix("sha256:") if v.startswith("image:") else ""
        if bare and named and bare.startswith(named):
            out.append({"kind": "alias", "name": a, "blocks": True})
    for n in names if k else []:
        # The layer an environment comes to; until that one is built, the one it had.
        same = rec.get("target") == n["target"] and _same_request(rec.get("request"), n["request"])
        if n["key"] == k or (same and n["key"] not in recs):
            out.append({"kind": n["kind"], "name": n["name"], "blocks": False})
    # The layers on this one (a project's tools on an environment's, a saved container).
    on = {x for x in [image, *([] if not k else rec.get("images", []))] if x}
    above = [(x, "tools layer", x) for x, r in recs.items() if x != k and r.get("parent") in on]
    above += [(x, "tweak", tw.get("name") or x[7:19]) for x, tw in tws.items() if tw.get("parent") in on]
    for x, kind, label in above:
        if x in _seen:
            continue
        up = refs(x, recent_days=recent_days, names=names, _seen=_seen | {key_or_image, k})
        # A saved container is kept by hand: it keeps what it's on. A tools layer keeps it when
        # something keeps that one.
        if kind == "tweak" or up:
            out.append({"kind": kind, "name": label, "blocks": kind == "tweak" or any(u["blocks"] for u in up)})
    return list({(u["kind"], u["name"]): u for u in out}.values())


def blocking(users: list[dict]) -> list[dict]:
    """The refs() that keep a layer: what can't be had again."""
    return [u for u in users if u.get("blocks")]


def said(users: list[dict]) -> str:
    return ", ".join(f"{u['kind']} {u['name']}" for u in users)


def containers_on(e: str, images: set[str]) -> list[str]:
    """The containers (running or stopped) made from these images: Docker keeps an image one was
    made from. Their names."""
    ids = subprocess.run([e, "ps", "-a", "-q", "--no-trunc"], capture_output=True, text=True).stdout.split()
    if not ids or not images:
        return []
    made = subprocess.run([e, "inspect", "-f", "{{.Image}} {{.Name}}", *ids], capture_output=True, text=True).stdout
    return sorted(n.lstrip("/") for img, _, n in (line.partition(" ") for line in made.splitlines()) if img in images)


def _remove_projects_on(e: str, target: str, images: set[str]) -> list[str]:
    """The project images built on these: they go first (Docker keeps an image with images on it);
    their next run builds them again."""
    from ..providers import container as cp
    gone = []
    for x in cp.project_images(e, target) if target else []:
        if x.get("built_on") in images:
            ref = f"{cp.image_name(target)}:{x['tag']}"
            if subprocess.run([e, "rmi", ref], capture_output=True, text=True).returncode == 0:
                gone.append(ref)
    return gone


def _same_request(a: dict | None, b: dict) -> bool:
    try:
        return normalize_request(a or {}) == b
    except ValueError:
        return False


# ---- a request, normalized, and its key ------------------------------------------------------

def request_of(env: dict, base=None) -> dict:
    """An [envs.<name>] table as a request: its toolsets, packages and vcpkg libraries (a manifest
    named by its path is read here, relative to `base`: the project's root, else this computer's
    config folder)."""
    out = {"toolsets": env.get("toolsets") or [], "packages": env.get("packages") or []}
    if env.get("vcpkg"):
        out["vcpkg"] = _vcpkg(env["vcpkg"], base)
    return out


def _vcpkg(v, base=None) -> dict:
    """vcpkg = { manifest = "vcpkg.json" } or { baseline = "<commit>", packages = [...] },
    as what goes in the key: the manifest's content, not its path."""
    from pathlib import Path

    from .. import versions
    if not isinstance(v, dict) or not (("manifest" in v) ^ ("baseline" in v)):
        raise ValueError('vcpkg = { manifest = "vcpkg.json" }, or { baseline = "<vcpkg commit>", packages = [...] }')
    if "manifest" in v:
        m = v["manifest"]
        if isinstance(m, str):
            f = Path(base or config.config_dir()) / m
            try:
                m = json.loads(f.read_text())
            except (OSError, ValueError) as e:
                raise ValueError(f"vcpkg manifest {f}: {e}") from None
        if not isinstance(m, dict) or not m.get("dependencies"):
            raise ValueError("vcpkg manifest: no dependencies")
        if not m.get("builtin-baseline"):
            raise ValueError("vcpkg manifest: no builtin-baseline (it says which versions)")
        return {"manifest": {k: m[k] for k in ("dependencies", "builtin-baseline", "overrides") if k in m}}
    if not re.fullmatch(r"[0-9a-f]{40}", str(v["baseline"])):
        raise ValueError("vcpkg baseline: a vcpkg commit (40 hex digits)")
    pk = v.get("packages") or []
    if not isinstance(pk, list) or not pk or not all(isinstance(x, str) for x in pk):
        raise ValueError('vcpkg packages: a list of names (packages = ["angle", "gtest=1.17.*"])')
    for x in pk:
        versions.check(x, "vcpkg: ")
    return {"baseline": v["baseline"], "packages": list(pk)}


def normalize_request(req: dict) -> dict:
    """{toolsets: [...], packages: [...] | {family: [...]}, vcpkg?}: toolsets each once, in the
    catalog's order, each with its version if one is asked for (qt6=6.12.*); packages as given
    (resolved per family by spec())."""
    from .. import versions
    for what in ("toolsets", "packages"):
        v = req.get(what) or []
        for x in v.values() if isinstance(v, dict) and what == "packages" else [v]:
            if not isinstance(x, (list, tuple)) or not all(isinstance(y, str) for y in x):
                raise ValueError(f"{what}: a list of names ({what} = [\"git\"]), not {x!r}")
            for y in x:
                versions.check(y)
    asked = {}
    for x in req.get("toolsets") or []:
        name, ver = versions.split(x)
        if name in asked and asked[name] != ver:
            raise ValueError(f"{name}: two versions ({asked[name] or 'any'}, {ver or 'any'})")
        asked[name] = ver
    unknown = [t for t in asked if t not in toolsets.catalog()]
    if unknown:
        raise ValueError(f"unknown toolsets {', '.join(unknown)}")
    names = [t for t in toolsets.catalog() if t in asked]
    if why := toolsets.clash(names):
        raise ValueError(why)
    ts = [f"{t}={asked[t]}" if asked[t] else t for t in names]
    pk = req.get("packages") or []
    out = {"toolsets": ts, "packages": pk}
    if req.get("vcpkg"):
        v = req["vcpkg"]
        out["vcpkg"] = _vcpkg(v)           # a manifest's content: only what says the libraries
    return out


def with_pins(sp: dict) -> list[str]:
    """A spec's toolsets with the versions asked for (qt6=6.12.*): what toolsets.plan() takes."""
    return [f"{t}={sp['pins'][t]}" if t in sp.get("pins", {}) else t for t in sp["toolsets"]]


def versions_pinned(items: list[str]) -> list[str]:
    from .. import versions
    return versions.pinned(items)


def other_packages(pk, family: str) -> list[str]:
    from .. import versions
    from ..run.env import packages_for
    out = sorted(set(packages_for(pk, family)))
    bad = [p for p in out if not toolsets.PACKAGE_RE.match(p)]
    if bad:
        raise ValueError(f"not package names: {', '.join(bad)}")
    if family in versions.NO_PINS and (pinned := versions.pinned(out)):
        raise ValueError(f"{', '.join(pinned)}: {versions.NO_PINS[family]}, so no version can be asked for")
    return out


def spec(req: dict, family: str, distro: str = "", arch: str = "", have: list[str] | tuple = ()) -> dict:
    """The normalized spec a key is made from. ValueError for what can't be
    had there (a toolset not on this family, a package name that isn't one). have: the toolsets
    of the layers below it, in a stack (toolsets.plan)."""
    req = normalize_request(req)
    plan = toolsets.plan(req["toolsets"], family, distro, arch, have=have)
    inst = {}
    for st in plan.steps:
        inst[st.id] = {"version": st.env["VERSION"], "sha256": st.env["SHA256"]}
        if more := {k: v for k, v in st.env.items() if k not in ("ID", "VERSION", "URL", "SHA256", "PREFIX", "FAMILY", "ARCH", "STRIP")}:
            inst[st.id]["extra"] = more              # a second download's (Windows and macOS)
    out = {"family": family, "toolsets": plan.ids, "packages": plan.packages, "installers": inst,
           "other": other_packages(req["packages"], family)}
    if plan.pins:
        out["pins"] = plan.pins
    if have:                                     # what the layers below have (a stack): planned as there
        out["have"] = sorted({x.split("=")[0] for x in have})
    if req.get("vcpkg"):
        if family != "windows":
            raise ValueError("vcpkg libraries in an environment: on Windows VMs, for now")
        out["vcpkg"] = req["vcpkg"]
    # How they're installed and what they add: a change of these is another layer too.
    pins = bool(versions_pinned(out["other"]))
    how = {"scripts": {n: hashlib.sha256(f.read_bytes()).hexdigest() for n, f in toolsets.script_files(plan, pins).items()},
           "path": plan.path, "env": plan.env, "profile": plan.profile, "checks": plan.checks}
    how = {k: v for k, v in how.items() if v}
    if how:
        out["how"] = hashlib.sha256(json.dumps(how, sort_keys=True).encode()).hexdigest()[:16]
    return out


def key(parent_id: str, sp: dict) -> str:
    return hashlib.sha256(json.dumps([parent_id, sp], sort_keys=True).encode()).hexdigest()[:KEY_LEN]


def tag(k: str) -> str:
    return f"{REPO}:{k}"


def empty(req: dict | None) -> bool:
    return not req or (not req.get("toolsets") and not req.get("packages"))


# ---- combined environments: merged (a+b) and stacked (a@b, base = "b") -------------------------
# Combined environments. A name's levels, bottom first: each is one layer, the merged request of
# its environments and tools; `+` binds tighter than `@`, and an environment's `base` goes under it.
# A tool is a toolset by its short name (conda@toolbox), where no environment has that name;
# tool:<name> is the tool whichever there is (tool:rust, wjtest's own environment being rust).

ENV_NAME_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,47}")
# A toolset's version in a name, merged with the environments beside it: android-emulator=34.
PIN_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,31}=[^\s+@/=]+")


TOOL = "tool:"


def is_pin(item: str) -> bool:
    return bool(PIN_RE.fullmatch(item.removeprefix(TOOL)))


def tool_of(item: str, table: dict | None = None) -> str:
    """The toolset an item of a name is, with its version if it has one (conda, tool:rust,
    cmake=3.31.*); "" for an environment's name, or one that's neither. table: the environments."""
    if item.startswith(TOOL) or is_pin(item):
        return item.removeprefix(TOOL)
    table = user_envs() if table is None else table
    return item if item not in table and item in toolsets.catalog() else ""


def with_versions(req: dict, pins: list[str] | tuple) -> dict:
    """The request with these toolsets' versions (cmake=3.31.*) in place of its own: one it has
    takes the version (pinned or not before), one it hasn't is added. ValueError for one that
    isn't a toolset with a version."""
    from .. import versions
    if not pins:
        return req
    want = {}
    for x in pins:
        name, v = versions.check(x)
        if not v:
            raise ValueError(f"{x}: a toolset with its version (android-emulator=34)")
        if name not in toolsets.catalog():
            raise ValueError(f"{x}: no toolset {name}")
        want[name] = x
    ts = [want.get(versions.split(t)[0], t) for t in req.get("toolsets") or []]
    have = {versions.split(t)[0] for t in ts}
    return {**req, "toolsets": [*ts, *(x for n, x in want.items() if n not in have)]}
MAX_LEVELS = 8
OWN_PACKAGES = ("msys2", "macos", "windows")      # a system's own list: a plain list doesn't reach it


def is_combined(text: str) -> bool:
    return "+" in text or "@" in text


def parse_levels(text: str) -> list[list[str]]:
    """'a+b@c' -> [['c'], ['a', 'b']]: an environment's name as its levels, bottom first, each the
    environments and tools merged there (tool:<name>: a tool), and the toolset versions given there
    (a+cmake=3.31.*: a with that CMake). ValueError for one that isn't a name."""
    out = []
    for part in reversed(text.split("@")):
        names = list(dict.fromkeys(part.split("+")))
        bad = [n for n in names if not ENV_NAME_RE.fullmatch(n.removeprefix(TOOL)) and not is_pin(n)]
        if bad or not part:
            raise ValueError(f"{text}: not an environment's name ({', '.join(repr(b) for b in bad if b) or 'an empty one'}): "
                             "names of environments and tools joined by + (merged) or @ (each on the next), a tool's "
                             "version after it (android-emulator+android-emulator=34)")
        out.append(names)
    return out


def merge_packages(a, b):
    """Two environments' packages as one: plain lists together; a table by family keeps its families,
    each with the other's plain list (its aliases for that family) added. MSYS2's, macOS's and
    Windows' own lists take only what's given for them."""
    from ..run.env import packages_for
    if not a or not b:
        return a or b or []
    if isinstance(a, list) and isinstance(b, list):
        return list(dict.fromkeys([*a, *b]))
    da, db = (x if isinstance(x, dict) else {"*": list(x)} for x in (a, b))

    def plain(d: dict) -> list[str]:
        return list(d.get("*") or d.get("all") or [])

    def side(d: dict, fam: str) -> list[str]:
        if fam in d:
            return list(d[fam])
        return [] if fam in OWN_PACKAGES else packages_for(plain(d), fam)

    out: dict[str, list[str]] = {}
    for fam in dict.fromkeys(k for k in [*da, *db] if k not in ("*", "all")):
        out[fam] = list(dict.fromkeys([*side(da, fam), *side(db, fam)]))
    both = list(dict.fromkeys([*plain(da), *plain(db)]))
    if both:
        out["*"] = both
    return out


def merge_vcpkg(vs: list[dict]) -> dict | None:
    """Environments' vcpkg libraries as one list: the same one, or lists on the same baseline
    (their packages together). ValueError otherwise."""
    vs = list({json.dumps(v, sort_keys=True): v for v in vs if v}.values())
    if len(vs) <= 1:
        return vs[0] if vs else None
    if all("baseline" in v for v in vs) and len({v["baseline"] for v in vs}) == 1:
        return {"baseline": vs[0]["baseline"], "packages": list(dict.fromkeys(p for v in vs for p in v["packages"]))}
    raise ValueError("two vcpkg lists can't be merged (another baseline, or a manifest): put the libraries in one of them")


def merge_requests(reqs: list[dict]) -> dict:
    """Requests merged into one (a level of a combined environment): toolsets together, packages
    by merge_packages, vcpkg by merge_vcpkg."""
    out: dict = {"toolsets": [t for r in reqs for t in r.get("toolsets") or []], "packages": []}
    for r in reqs:
        out["packages"] = merge_packages(out["packages"], r.get("packages") or [])
    v = merge_vcpkg([r.get("vcpkg") for r in reqs])
    if v:
        out["vcpkg"] = v
    return out


def levels_of(text: str, table: dict | None = None, project=None, _depth: int = 0) -> list[dict]:
    """A name's levels, bottom first: [{name, names (its environments), request (normalized)}].
    text: an environment or a tool, a merge (a+b), a stack (a@b), or both; an environment's `base` adds the levels of what it names
    under its own. The whole stack is checked as one environment (two versions of a tool, tools that
    can't be together); a toolset a level has below it is left out of it, and a level left with
    nothing goes. ValueError says why it can't be."""
    table = table if table is not None else {**user_envs(), **project_envs(project)}
    if _depth > MAX_LEVELS:
        raise ValueError(f"{text}: environments are built on each other in a circle, or more than {MAX_LEVELS} deep")
    mine = project_envs(project)
    out: list[dict] = []
    for level in parse_levels(text):
        tools = {n: t for n in level if (t := tool_of(n, table))}
        names, pins = [n for n in level if n not in tools], [t for t in tools.values() if is_pin(t)]
        for t in tools.values():
            if t.split("=")[0] not in toolsets.catalog():
                raise ValueError(f"{text}: no toolset {t.split('=')[0]}")
        missing = [n for n in names if n not in table]
        if missing:
            where = "wjtest.toml's [envs] or config.toml's" if project else "config.toml's [envs]"
            raise ValueError(f"no environment {', '.join(missing)}, nor a tool of that name ({where} has {', '.join(table) or 'none'})")
        bases = {n: str(table[n]["base"]).strip() for n in names if table[n].get("base")}
        if len(set(bases.values())) > 1:
            raise ValueError(f"{' and '.join(f'{n} is built on {b}' for n, b in bases.items())}: environments merge "
                             "only on the same base; stack one on the other instead (a@b)")
        if bases:
            out += levels_of(next(iter(bases.values())), table, project, _depth + 1)
        reqs = [request_of(table[n], project.root if project and n in mine else None) for n in names]
        req = merge_requests(reqs)
        # A version given here is the toolset's wherever the stack has it, else this level's.
        def has(r: dict, pin: str) -> bool:
            return any(t.split("=")[0] == pin.split("=")[0] for t in r.get("toolsets") or [])
        for lv in out:
            lv["request"] = with_versions(lv["request"], [x for x in pins if has(lv["request"], x)])
        req = with_versions(req, [x for x in pins if has(req, x) or not any(has(lv["request"], x) for lv in out)])
        # A tool by its name alone: any version, so the one the stack has already does.
        req["toolsets"] = [*(req.get("toolsets") or []), *(t for t in tools.values() if not is_pin(t) and not has(req, t)
                                                           and not any(has(lv["request"], t) for lv in out))]
        out.append({"name": "+".join(level), "names": names, "request": req,
                    "project": project.name if project and names and all(n in mine for n in names) else ""})
    if sum(1 for lv in out if lv["request"].get("vcpkg")) > 1:
        raise ValueError(f"{text}: vcpkg libraries in two levels of it: put them in one")
    normalize_request(merge_requests([lv["request"] for lv in out]))      # the whole stack, as one
    settled, had = [], set()
    for lv in out:
        req = normalize_request(lv["request"])
        req["toolsets"] = [t for t in req["toolsets"] if t.split("=")[0] not in had]
        if empty(req) and not req.get("vcpkg"):
            continue
        had |= {t.split("=")[0] for t in req["toolsets"]}
        settled.append({**lv, "request": req})
    if not settled:
        settled = [{**out[-1], "request": normalize_request(out[-1]["request"])}]
    settled[-1]["name"] = text if len(settled) > 1 or is_combined(text) else settled[-1]["name"]
    return settled


def have_below(levels: list[dict], i: int) -> list[str]:
    """The toolsets of the levels under level i: what it's planned with as there."""
    return [t for lv in levels[:i] for t in lv["request"].get("toolsets") or []]


def label(text: str) -> str:
    """How a combined name reads: 'installer-windows on msvc-cmake', 'msvc-cmake and qt6'."""
    return " on ".join(" and ".join(n.removeprefix(TOOL) for n in part.split("+")) for part in text.split("@"))


def check(text: str, target: str = "") -> dict:
    """A name (an environment, a merge, a stack) as Start shows it, on a place when given (vm:<machine>,
    vm:<computer>/<machine>, a Docker target): {name, label, levels: [{name, names, toolsets,
    packages, state: built | none | ""}], state: built | none | "", problem}. "" states: not known."""
    out = {"name": text, "label": label(text), "levels": [], "state": "", "problem": ""}
    try:
        levels = levels_of(text)
    except (ValueError, ui.Fatal) as ex:
        out["problem"] = str(ex)
        return out
    out["levels"] = [{"name": lv["name"], "names": lv["names"], "toolsets": lv["request"]["toolsets"],
                      "packages": lv["request"]["packages"], "state": ""} for lv in levels]
    if not target:
        return out
    try:
        why = why_not_on({"toolsets": [t for lv in levels for t in lv["request"]["toolsets"]]}, target)
    except (ui.Fatal, Exception) as ex:  # noqa: BLE001 - a place that isn't there any more
        why = str(ex)
    if why:
        out["problem"] = f"it can't go on {target.removeprefix('vm:')}: {why}"
        return out
    states = _level_states(levels, target)
    for lv, st in zip(out["levels"], states, strict=True):
        lv["state"] = st
    out["state"] = "" if "" in states else "built" if all(x == "built" for x in states) else "none"
    return out


def _level_states(levels: list[dict], target: str) -> list[str]:
    """Whether each level's layer is built at the place: built | none ("": can't be told)."""
    from ..catalog import guests, vmenvs
    from ..catalog import layers as vmlayers
    n = len(levels)
    reqs = [lv["request"] for lv in levels]
    if target.startswith("vm:"):
        layout = config.Layout()
        m = target.removeprefix("vm:")
        try:
            if "/" in m:
                node, machine = m.split("/", 1)
                view = vmenvs.NodeView(layout)
                v = view.vm(node, machine)
                if not v:
                    return [""] * n
                have = {x["key"] for x in v.get("layers") or [] if not x.get("stale")}
                g = view.guest(node, machine)
            else:
                g = guests.load(m, layout)
                have = {x.key for x in vmlayers.project_layers(layout, m)}
        except ui.Fatal:
            return [""] * n
        out = []
        for i in range(n):
            try:
                k = vmenvs.chain_key(g, reqs[:i + 1])
            except (ui.Fatal, ValueError):
                k = ""
            out.append(("built" if k in have else "none") if k else "")
        return out
    from ..providers import container as cp
    e = util.engine()
    if not e:
        return [""] * n
    try:
        sysm = cp.blueprint(target).manifest.get("system", {})
    except Exception:  # noqa: BLE001
        return [""] * n
    parent, out = cp.image_id(e, cp.image_name(target)), []
    for i, lv in enumerate(levels):
        if not parent:
            out.append("none")
            continue
        try:
            k = key(parent, spec(lv["request"], sysm.get("family", "apt"), str(sysm.get("distro", "")),
                                 toolsets.build_arch(), have_below(levels, i)))
        except ValueError:
            out.append("")
            parent = ""
            continue
        parent = cp.image_id(e, tag(k))
        out.append("built" if parent else "none")
    return out


def combinations() -> list[dict]:
    """The combined names (a+b, a@b) this computer's layers were built for, and where: its VMs'
    layers and its Docker images. [{name, target, label, state, problem}], for Start's chips."""
    from ..catalog import machines
    from ..catalog import layers as vmlayers
    layout = config.Layout()
    found: dict[tuple[str, str], None] = {}
    for m in machines.names():
        for lay in vmlayers.project_layers(layout, m):
            for n in lay.meta.get("envs") or []:
                if is_combined(n):
                    found[(n, f"vm:{m}")] = None
    for rec in layers().values():
        for n in rec.get("envs") or []:
            if is_combined(n) and rec.get("target"):
                found[(n, rec["target"])] = None
    out = []
    for n, t in found:
        c = check(n, t)
        if not c["levels"]:
            continue                           # one of its environments is gone
        out.append({"name": n, "target": t, "label": c["label"], "state": c["state"], "problem": c["problem"]})
    return out


def top_request(text: str, table: dict | None = None, project=None) -> dict:
    """The request of a name's top level (its own layer), normalized."""
    return levels_of(text, table, project)[-1]["request"]


# ---- building one ----------------------------------------------------------------------------

def dockerfile(parent: str, sp: dict, tp) -> str:
    """FROM the parent: the spec's packages in one step, each installer in its own, what they
    add (PATH, variables, profile lines), every check (toolsets.plan's order)."""
    from ..providers import container as cp
    lines = [f"# a tools layer: {', '.join(sp['toolsets']) or 'packages only'}",
             f"FROM {parent}", "USER root"]
    allp = list(dict.fromkeys([*sp["packages"], *sp["other"]]))
    pins = versions_pinned(allp)
    if pins:
        lines.append("COPY toolsets/pins.sh /tmp/wjtest-pins.sh")
    if allp:
        lines.append(cp.install_line(sp["family"], " ".join(p for p in allp if p not in pins), pins))
    lines += cp.toolset_lines(tp)
    return "\n".join(lines) + "\n"


def _labels(k: str, parent_id: str, sp: dict) -> dict[str, str]:
    return {"wjtest.layer": "tools", "wjtest.key": k, "wjtest.parent": parent_id,
            "wjtest.toolsets": " ".join(sp["toolsets"]), "wjtest.packages": " ".join(sp["other"]),
            "wjtest.spec": json.dumps(sp, sort_keys=True)}


def target_of(e: str, ref: str) -> str:
    """The target an image stands on: its own wjtest.target, else what's below it (a tools
    layer's parent, a tweak's), up to its setup image."""
    from ..providers import container as cp
    seen = set()
    while ref and ref not in seen:
        seen.add(ref)
        lab = cp.labels(e, ref)
        if lab.get("wjtest.target"):
            return lab["wjtest.target"]
        nxt = lab.get("wjtest.parent") or lab.get("wjtest.base") or (tweaks().get(cp.image_id(e, ref)) or {}).get("parent", "")
        ref = nxt
    return ""


def ref_for(e: str, image_id: str) -> str:
    """A tag for an image id, for a build FROM it (BuildKit takes no id there): one it has
    (wjtest-tools:<key>, wjtest-tweak:<id>), else wjtest-image:<id>, made for it."""
    from ..providers import container as cp
    tags = [t for t in (cp.engine_inspect(e, [image_id]) or [{}])[0].get("RepoTags") or [] if t != "<none>:<none>"]
    if tags:
        return tags[0]
    t = f"wjtest-image:{image_id.removeprefix('sha256:')[:16]}"
    subprocess.run([e, "tag", image_id, t], capture_output=True)
    return t


def setup_protocol(e: str, ref: str) -> int:
    """The protocol of the setup image an image stands on; 0 when unrecorded."""
    from ..providers import container as cp
    seen = set()
    while ref and ref not in seen:
        seen.add(ref)
        lab = cp.labels(e, ref)
        if lab.get("wjtest.layer") == "setup":
            with contextlib.suppress(ValueError):
                return int(lab.get("wjtest.setup_protocol") or 0)
            return 0
        ref = lab.get("wjtest.parent") or lab.get("wjtest.base") or (tweaks().get(cp.image_id(e, ref)) or {}).get("parent", "")
    return 0


def check_protocol(e: str, ref: str, name: str) -> None:
    """Refuses an image whose setup is older than this wjtest can drive, saying what to do."""
    from ..providers import container as cp
    if setup_protocol(e, ref) < cp.MIN_SETUP_PROTOCOL:
        ui.die(f"{name}'s setup is too old for this wjtest: rebuild it (the Docker page's Rebuild on the "
               f"current setup, or wjtest container tools --rebuild)")


def contents(e: str, ref: str, sp: dict) -> dict:
    """What a layer contains: its installed packages and versions, and its installers'."""
    r = subprocess.run([e, "run", "--rm", "--network", "none", "--entrypoint", "sh", ref, "-c", LIST_PACKAGES],
                       capture_output=True, text=True, timeout=300)
    pk = "".join(sorted(r.stdout.splitlines(True)))
    inst = "".join(f"{t} {v['version']}\n" for t, v in sorted(sp.get("installers", {}).items()))
    text = pk + ("\n# installers\n" + inst if inst else "")
    return {"digest": hashlib.sha256(text.encode()).hexdigest()[:16], "packages": len(pk.splitlines()), "text": text}


def _contents_file(k: str, image: str) -> Path:
    return _state() / "tools-contents" / f"{k}-{image.removeprefix('sha256:')[:16]}.txt"


def drop_tag(e: str, name: str) -> None:
    """Takes a tag off an image without removing the image, even when it's its only one (`docker
    rmi` would remove it): the tag is moved to an empty image, and that one removed."""
    r = subprocess.run([e, "import", "-", name], input=b"\0" * 10240, capture_output=True)
    if r.returncode == 0:
        subprocess.run([e, "rmi", name], capture_output=True)


def ensure(e: str, parent: str, target: str, req: dict, *, log: Path | None = None, update: bool = False,
           say=ui.log, env: str = "", have: list[str] | tuple = (), below: list[dict] | None = None) -> dict:
    """The tools layer of this request on this parent image (a target's setup, or a layer above
    it): built when missing (or, update, again with fresh indexes), one build per key at a
    time, refused when it breaks wjtest's session (the session check). Its record. In a stack:
    have, the toolsets of the layers below (planned as there); below,
    their requests, bottom first (kept in the record, to build it again)."""
    from ..providers import container as cp
    parent_id = cp.image_id(e, parent)
    if not parent_id:
        ui.die(f"{parent}: no such image here")
    sysm = cp.blueprint(target).manifest.get("system", {})
    fam, distro = sysm.get("family", "apt"), str(sysm.get("distro", ""))
    arch = toolsets.build_arch()
    try:
        sp = spec(req, fam, distro, arch, have)
    except ValueError as ex:
        ui.die(f"{target}: {ex}")
    k = key(parent_id, sp)
    stack = {"below": [normalize_request(b) for b in below]} if below else {}
    t = tag(k)
    locks = _state() / "locks"
    locks.mkdir(parents=True, exist_ok=True)
    # One build per key: a second asker waits for the first and uses its layer.
    try:
        lk = util.lock_file(locks / f"tools-{k}.lock", wait_s=3 * 3600)
    except BlockingIOError:
        ui.die(f"tools layer {k} is being built by another process")
    try:
        have = cp.image_id(e, t)
        if have and not update:
            with layers_db(write=True) as d:
                rec = d["layers"].setdefault(k, {})
                if not rec.get("image"):          # an image from another record's time: adopt it
                    rec.update({"key": k, "target": target, "parent": parent_id, "spec": sp, "request": normalize_request(req),
                                "image": have, "built": time.time(), "images": [have], **stack})
                return dict(rec)
        tp = toolsets.plan(with_pins(sp), fam, distro, arch, have=sp.get("have", ()))
        try:
            toolsets.need_licences(tp.ids, fam)
        except ValueError as ex:
            ui.die(f"{target}: {ex}")
        shown = with_pins(sp)
        say(f"{target}: building tools layer {k} ({', '.join(shown) or 'packages'}{', ' if sp['toolsets'] and sp['other'] else ''}"
            f"{' '.join(sp['other']) if sp['other'] else ''})")
        # FROM the parent by a tag of its own for this build (BuildKit takes no image id there),
        # so a tag moving meanwhile can't change what it's built on.
        from_tag = f"wjtest-parent:{k}-{secrets.token_hex(4)}"
        r = subprocess.run([e, "tag", parent_id, from_tag], capture_output=True, text=True)
        if r.returncode != 0:
            ui.die(f"{target}: {r.stderr.strip()}")
        with tempfile.TemporaryDirectory() as tmp:
            ctx = cp.copy_toolsets(Path(tmp), tp, pins=bool(versions_pinned([*sp["packages"], *sp["other"]])))
            util.write_lf(ctx / "Dockerfile", dockerfile(from_tag, sp, tp))
            cmd = [e, "build", *cp.platform_args(), *(["--no-cache"] if update else []), "-t", t,
                   *[a for kk, v in _labels(k, parent_id, sp).items() for a in ("--label", f"{kk}={v}")], str(ctx)]
            f = open(log, "ab") if log else None
            try:
                r = subprocess.run(cmd, stdout=f or subprocess.PIPE, stderr=subprocess.STDOUT, text=f is None)
            finally:
                if f:
                    f.close()
                drop_tag(e, from_tag)
            if r.returncode != 0:
                tail = log.read_text(errors="replace").splitlines()[-20:] if log else (r.stdout or "").splitlines()[-20:]
                print("\n".join(tail))
                ui.die(f"{target}: building tools layer {k} failed" + (f" ({log})" if log else ""))
        image = cp.image_id(e, t)
        # wjtest's session must still work on it (an installer's python3 first on PATH, say).
        ok, detail = cp.desktop_check(e, target, image)
        if not ok:
            subprocess.run([e, "rmi", t], capture_output=True)
            if have:
                subprocess.run([e, "tag", have, t], capture_output=True)       # the old one stays the key's
            ui.die(f"{target}: tools layer {k} breaks wjtest's session, so it's not kept: {detail}")
        got = contents(e, t, sp)
        cf = _contents_file(k, image)
        cf.parent.mkdir(parents=True, exist_ok=True)
        cf.write_text(got["text"])
        with layers_db(write=True) as d:
            rec = d["layers"].setdefault(k, {})
            images = [x for x in rec.get("images", []) if x != image] + [image]
            rec.update({"key": k, "target": target, "parent": parent_id, "spec": sp, "request": normalize_request(req), **stack,
                        "image": image, "images": images, "built": time.time(),
                        "contents": {"digest": got["digest"], "packages": got["packages"], "file": str(cf)},
                        "check": {"ok": ok, "detail": detail}})
            if env:                              # which environment it was built for: an out of date one says so
                rec["envs"] = sorted({*rec.get("envs", []), env})
            out = dict(rec)
        say(f"{target}: tools layer {k}: {got['packages']} packages (contents {got['digest']}); {detail}")
        return out
    finally:
        lk.close()


# ---- names: what each resolves to ------------------------------------------------------------

@dataclass
class Resolved:
    named: str                       # as given
    target: str                      # the target it stands on
    image: str = ""                  # what runs: a tag or an image id ("" until built)
    kind: str = "setup"              # setup | tools | image
    key: str = ""                    # a tools layer's key
    via: str = "target"              # target | alias | env
    note: str = ""                   # said where it's shown (an alias standing in, a local-only name)
    request: dict | None = None      # a tools layer's request (on parent)
    parent: str = ""                 # what the tools layer goes on
    env: str = ""                    # its environment
    levels: list[dict] = field(default_factory=list)  # a combined one's levels (levels_of), bottom first
    chain: list[dict] = field(default_factory=list)
    keys: list[str] = field(default_factory=list)   # every tools layer it stands on, top first

    def describe(self) -> dict:
        return {"named": self.named, "target": self.target, "image": self.image, "kind": self.kind, "key": self.key,
                "via": self.via, "note": self.note, "request": self.request}


BUILTIN_ENVS = Path(__file__).parent.parent / "recipes" / "envs.toml"
_builtin: dict[str, dict] | None = None


def builtin_envs() -> dict[str, dict]:
    """wjtest's own environments (recipes/envs.toml): {name: {description, toolsets, packages}}."""
    import tomllib
    global _builtin
    if _builtin is None:
        _builtin = {k: {"description": str(v.get("description", "")), "toolsets": list(v.get("toolsets") or []),
                        "packages": v.get("packages") or []}
                    for k, v in tomllib.loads(BUILTIN_ENVS.read_text()).items() if isinstance(v, dict)}
    return _builtin


def user_envs() -> dict[str, dict]:
    """The environments here: wjtest's built-in ones (builtin: True; only where each is put is this
    computer's, [envs.<name>] on = [...]) and this computer's own [envs] (config.toml), named by
    aliases (env:<name>@<target>) and by Add image."""
    conf = {k: v for k, v in (config.settings("envs") or {}).items() if isinstance(v, dict)}
    out = {}
    for k, v in builtin_envs().items():
        on = (conf.get(k) or {}).get("on")
        out[k] = {**v, "builtin": True, **({"on": on} if isinstance(on, list) and on else {})}
    out.update({k: v for k, v in conf.items() if k not in out})
    return out


def is_builtin(name: str) -> bool:
    return name in builtin_envs()


def why_not_on(env: dict, target: str) -> str:
    """Why an environment's tools can't go on a place ("": they can, or its system isn't known
    here: another computer's VM)."""
    from ..catalog import vmenvs
    family = vmenvs.family_at(target)
    if not family:
        return ""
    distro = ""
    if not target.startswith("vm:"):
        from ..providers import container as cp
        with contextlib.suppress(Exception):
            distro = str((cp.blueprint(target).manifest.get("system") or {}).get("distro", ""))
    ids = list(env.get("toolsets") or [])
    if env.get("base"):                          # with what it's built on
        with contextlib.suppress(ValueError):
            ids = [t for lv in levels_of(str(env["base"])) for t in lv["request"]["toolsets"]] + ids
    return toolsets.why_not_together(ids, family, distro)


def project_envs(project) -> dict[str, dict]:
    return {k: v for k, v in (project.section("envs") if project else {}).items() if isinstance(v, dict)} if project else {}


def split(name: str) -> tuple[str, str]:
    """<env>@<target> -> (env, target); a plain name -> ("", name). The last @ starts the target:
    the environment may be a stack (a@b@<target>)."""
    if "@" in name:
        a, _, b = name.rpartition("@")
        return a, b
    return "", name


def need_full_name(name: str, what: str, *, kind: str = "", project=None) -> None:
    """ui.die() when a name that isn't an image or machine is an environment's: which full names it
    has. An environment can be in several places, so its name alone never means one of them.
    what: what the command wanted. kind: "docker" or "vm", when it takes only those."""
    from .. import project as projects
    if not project:
        with contextlib.suppress(ui.Fatal, OSError, ValueError):
            project = projects.find()
    if name not in {**user_envs(), **project_envs(project)}:
        return
    on = [t for n, t in placed() if n == name]
    # Where the project puts it ([[targets.vm]] env = ...): the machine its blueprint makes here.
    for t in (project.section("targets").get("vm") or []) if project else []:
        if isinstance(t, dict) and t.get("env") == name and t.get("blueprint") and f"vm:{t['blueprint']}" not in on:
            on.append(f"vm:{t['blueprint']}")
    on = [t for t in on if not kind or t.startswith("vm:") == (kind == "vm")]
    if on:
        ui.die("\n  ".join([f"{name} is an environment, not {what}. Use its full name:", *(f"{name}@{t}" for t in on),
                            f"Or make a short name for it: wjtest alias set <short name> env:{name}@{on[0]}"]))
    forms = [f for k, f in (("docker", f"{name}@<image>"), ("vm", f"{name}@vm:<machine>")) if kind in ("", k)]
    ui.die(f"{name} is an environment, not {what}. Say where: {' or '.join(forms)}")


def _target(name: str) -> str:
    from ..catalog import aliases
    from ..providers import container as cp
    t = aliases.resolve(name, "docker")
    if t not in cp.TARGETS:
        need_full_name(name, "a Docker image", kind="docker")
        ui.die(f"{name} isn't a container target here, nor an alias of this computer's: an alias is only where "
               f"it's defined (a project that names one works there; [envs] travels with the project). "
               f"Targets: {' '.join(cp.TARGETS)}")
    return t


def resolve(name: str, project=None, *, prepare_toolsets: list[str] | None = None, _depth: int = 0) -> Resolved:
    """What a name runs on, without building anything (build() makes it). project: its [envs]
    and an alias of the same name standing in."""
    from ..catalog import aliases
    from ..providers import container as cp
    if _depth > 5:
        ui.die(f"{name}: aliases name each other in a circle")
    env, tname = split(name)
    if env:
        # An alias of the env's name that names a layer stands in for it here.
        over = aliases.layer_aliases().get(env)
        if over and not over.startswith("env:"):
            r = resolve(env, project, _depth=_depth + 1)
            r.named, r.note = name, f"{env} is an alias on this computer ({over}); elsewhere it's built from wjtest.toml"
            return r
        from ..catalog import vmenvs
        if vmenvs.on_vm(tname, config.Layout()):
            ui.die(f"{name} is an environment on a VM, not on a Docker target")
        target = _target(tname)
        try:
            levels = levels_of(env, None, project)
        except ValueError as ex:
            ui.die(f"{name}: {ex}")
        theirs = project_envs(project)
        # This computer's own (config.toml), not the project's nor wjtest's built-in ones (the
        # same everywhere): what another computer wouldn't build the same.
        mine = list(dict.fromkeys(n for lv in levels for n in lv["names"] if n not in theirs and not is_builtin(n)))
        which = "" if mine == [env] else " (" + ", ".join(mine) + ")"
        return Resolved(name, target, kind="tools", via="env", request=levels[-1]["request"], parent=cp.image_name(target), env=env,
                        levels=levels, note=f"{env}: this computer's [envs]{which}" if mine else "")
    v = aliases.layer_aliases().get(name)
    if v:
        if v.startswith("env:"):
            r = resolve(v.removeprefix("env:"), project, _depth=_depth + 1)
            r.named, r.via = name, "alias"
            return r
        if v.startswith("layer:"):
            ui.die(f"{name} is a VM's layer ({v}), not a Docker one")
        e = util.need_engine()
        if v.startswith("image:"):
            ref = v.removeprefix("image:")
            img = cp.image_id(e, ref) or cp.image_id(e, f"sha256:{ref}")
            if not img:
                ui.die(f"{name} names image {ref}, which isn't here any more")
            t = target_of(e, img)
            if not t:
                ui.die(f"{name}: image {ref} doesn't stand on a wjtest target's setup")
            return Resolved(name, t, image=ref_for(e, img), kind="image", via="alias", note=f"an alias on this computer: {v}")
    target = _target(name)
    return Resolved(name, target, image=cp.image_name(target), kind="setup", via="target")


def build(r: Resolved, *, log: Path | None = None, rebuild: bool = False, say=ui.log, prepare_toolsets: list[str] | None = None) -> Resolved:
    """Makes what a Resolved names: its target's images when missing, its tools layer on them,
    and (prepare_toolsets: a project's [prepare] toolsets) a tools layer of those on top."""
    from ..providers import container as cp
    e = util.need_engine()
    if r.kind in ("setup", "tools") and (not cp.image_id(e, cp.image_name(r.target)) or rebuild):
        say(f"building the {r.target} image")
        if not cp.build_image(e, r.target, log, rebuild):
            ui.die(f"building the {r.target} image failed" + (f" ({log})" if log else ""))
    if r.kind == "tools" and r.request is not None:
        # A stack's levels below its own, each on the one before.
        parent, below = r.parent or cp.image_name(r.target), []
        for i, lv in enumerate(r.levels[:-1]):
            rec = ensure(e, parent, r.target, lv["request"], log=log, update=rebuild, say=say, env=lv["name"],
                         have=have_below(r.levels, i), below=below)
            parent, below = tag(rec["key"]), [*below, lv["request"]]
        rec = ensure(e, parent, r.target, r.request, log=log, update=rebuild, say=say, env=r.env,
                     have=have_below(r.levels, len(r.levels) - 1) if r.levels else (), below=below)
        r.key, r.image = rec["key"], tag(rec["key"])
        if r.env:
            with layers_db(write=True) as d:           # which environment it was built for: an out of date one says so
                if r.key in d["layers"]:
                    d["layers"][r.key]["envs"] = sorted({*d["layers"][r.key].get("envs", []), r.env})
            drop_older_images(e, r.key)
    elif r.kind == "setup":
        r.image = cp.image_name(r.target)
    if prepare_toolsets:
        rec = ensure(e, r.image, r.target, {"toolsets": prepare_toolsets, "packages": []}, log=log, update=rebuild, say=say)
        r.key, r.image, r.kind = rec["key"], tag(rec["key"]), "tools"
    check_protocol(e, r.image, r.named)
    r.chain = chain(e, r.image)
    r.keys = [c["key"] for c in r.chain if c.get("kind") == "tools" and c.get("key")]
    return r


def chain(e: str, ref: str) -> list[dict]:
    """What an image stands on, top first: [{kind, name, id, key?, toolsets?, contents?}] for
    its tools layers and tweaks, its setup, its base (providers/container.py chain() for those)."""
    from ..providers import container as cp
    out = []
    seen = set()
    while ref and ref not in seen:
        seen.add(ref)
        iid = cp.image_id(e, ref)
        lab = cp.labels(e, ref)
        if lab.get("wjtest.layer") == "tools":
            rec = record(lab.get("wjtest.key", "")) or {}
            out.append({"kind": "tools", "name": tag(lab.get("wjtest.key", "")), "id": iid[7:19], "key": lab.get("wjtest.key", ""),
                        "toolsets": lab.get("wjtest.toolsets", "").split(), "packages": lab.get("wjtest.packages", "").split(),
                        "contents": (rec.get("contents") or {}).get("digest", "")
                        if rec.get("image") == iid else ""})
            ref = lab.get("wjtest.parent", "")
        elif iid in tweaks():
            tw = tweaks()[iid]
            out.append({"kind": "tweak", "name": tw.get("name", ""), "id": iid[7:19]})
            ref = tw.get("parent", "")
        elif lab.get("wjtest.project") and lab.get("wjtest.base"):
            # A project's own layer or a run's: on whatever its environment was.
            out.append({"kind": "project", "name": ref.split(":", 1)[-1] if ":" in ref and not ref.startswith("sha256:") else iid[7:19],
                        "id": iid[7:19]})
            ref = lab["wjtest.base"]
        else:
            out += cp.chain(e, ref)
            break
    return out


# ---- tweaks: a container saved as a layer ----------------------------------------------------

def _container_config(e: str, container: str) -> dict:
    r = subprocess.run([e, "inspect", "-f", "{{json .Config}}", container], capture_output=True, text=True)
    try:
        return json.loads(r.stdout) or {}
    except ValueError:
        return {}


def restore(image: dict, container: dict) -> list[str]:
    """`docker commit` keeps how the container was started (a run's `sleep`, a terminal's script,
    its user and labels). These changes put back what its image has, so a container of the saved
    layer starts as one of the image does; what's on its disk is what's saved. A label or a look
    (WJTEST_THEME, WJTEST_BACKGROUND) only the container had is emptied: a commit can't take one out."""
    def q(v: str) -> str:
        return '"' + str(v).replace("\\", "\\\\").replace('"', '\\"').replace("$", "\\$") + '"'
    out = [f"ENTRYPOINT {json.dumps(image.get('Entrypoint') or [])}", f"CMD {json.dumps(image.get('Cmd') or [])}",
           f"USER {image.get('User') or 'root'}", f"WORKDIR {image.get('WorkingDir') or '/'}"]
    env = dict(x.split("=", 1) for x in image.get("Env") or [] if "=" in x)
    had = dict(x.split("=", 1) for x in container.get("Env") or [] if "=" in x)
    for k, v in had.items():
        want = env.get(k, "" if k in ("WJTEST_THEME", "WJTEST_BACKGROUND") else v)
        if want != v:
            out.append(f"ENV {k}={q(want)}")
    lab = image.get("Labels") or {}
    for k, v in (container.get("Labels") or {}).items():
        if lab.get(k, "") != v:
            out.append(f"LABEL {k}={q(lab.get(k, ''))}")
    return [*out, 'LABEL wjtest.layer="tweak"']


def save_tweak(e: str, container: str, name: str = "", alias: str = "") -> dict:
    """A container (a kept run's, one started from a layer) saved as a layer: an image whose
    parent is the one it was started from; checked by wjtest's session check (marked broken,
    with why, when it fails); named by an alias when given."""
    from ..catalog import aliases
    from ..providers import container as cp
    r = subprocess.run([e, "inspect", "-f", "{{.Image}}", container], capture_output=True, text=True)
    parent = r.stdout.strip()
    if r.returncode != 0 or not parent:
        ui.die(f"no container {container}")
    target = target_of(e, parent)
    if not target:
        ui.die(f"{container} isn't on a wjtest target's image: there's no session to check it with")
    changes = restore(cp.engine_inspect(e, [parent])[0].get("Config") or {}, _container_config(e, container))
    r = subprocess.run([e, "commit", *[x for c in changes for x in ("--change", c)], container], capture_output=True, text=True)
    if r.returncode != 0:
        ui.die(f"saving {container}: {r.stderr.strip()}")
    image = r.stdout.strip()
    # Tagged, so it isn't a dangling image anything prunes: wjtest-tweak:<its id>.
    subprocess.run([e, "tag", image, f"wjtest-tweak:{image.removeprefix('sha256:')[:12]}"], capture_output=True)
    ok, detail = cp.desktop_check(e, target, image)
    rec = {"image": image, "parent": parent, "target": target, "name": name or container, "saved": time.time(),
           "from": container, "check": {"ok": ok, "detail": detail}}
    with layers_db(write=True) as d:
        d["tweaks"][image] = rec
    if alias:
        aliases.set_layer_alias(alias, f"image:{image}")
    return rec


# ---- outdated, superseded, update, rebuild on the current setup -------------------

def max_age_days() -> float | None:
    v = (config.settings("containers") or {}).get("tools_max_age", TOOLS_MAX_AGE_DAYS)
    if v in (0, "none", "", None):
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return TOOLS_MAX_AGE_DAYS


def status(e: str, k: str, rec: dict | None = None) -> dict:
    """A tools layer's state: outdated (older than tools_max_age), superseded (the same request
    resolves to another key on the same parent: the catalog moved), on_old_setup (its target's
    setup is another image now)."""
    from ..providers import container as cp
    rec = rec or record(k) or {}
    out = {"outdated": False, "superseded": "", "on_old_setup": False}
    age = max_age_days()
    if age is not None and rec.get("built") and time.time() - rec["built"] > age * 86400:
        out["outdated"] = True
    t = rec.get("target", "")
    with contextlib.suppress(Exception):
        sysm = cp.blueprint(t).manifest.get("system", {})
        now = key(rec.get("parent", ""), spec(rec.get("request") or {}, sysm.get("family", "apt"), str(sysm.get("distro", "")),
                                             toolsets.build_arch(), (rec.get("spec") or {}).get("have", ())))
        if now != k:
            out["superseded"] = now
    setup = cp.image_id(e, cp.image_name(t)) if t else ""
    # On the target's setup (not on another layer of its), and that setup isn't current now.
    parent_is_setup = cp.labels(e, rec.get("parent", "")).get("wjtest.layer") == "setup" if rec.get("parent") else False
    out["on_old_setup"] = bool(parent_is_setup and setup and rec.get("parent") != setup)
    return out


def _asked(req: dict) -> list[str]:
    """A request's toolsets and packages (each family's, for packages per family), as given."""
    pk = req.get("packages") or []
    return [*req.get("toolsets", []), *([p for v in pk.values() for p in v] if isinstance(pk, dict) else pk)]


def current_for(rec: dict, have: dict[str, dict] | None = None) -> list[str]:
    """The environments (this computer's [envs]) a layer was built for that it still is: what they
    ask for now is what it has."""
    have = user_envs() if have is None else have
    try:
        was = normalize_request(rec.get("request") or {})
    except ValueError:
        return []
    out = []
    for name in rec.get("envs") or []:
        with contextlib.suppress(ValueError, OSError, ui.Fatal):
            if _known(name, have) and _level_now(name, rec, have) == was:
                out.append(name)
    return out


def _known(name: str, have: dict) -> bool:
    """A name recorded for a layer that's this computer's still: an environment, or a combined one
    of them and tools."""
    try:
        return all(n in have or tool_of(n, have) for lv in parse_levels(name) for n in lv)
    except ValueError:
        return False


def _level_now(name: str, rec: dict, have: dict) -> dict:
    """What a name a layer was built for asks for now at that layer's level: its own (top) level,
    or for a layer below a stack's top, the level as high as the layer (its record's below)."""
    levels = levels_of(name, have)
    i = min(len(rec.get("below") or []), len(levels) - 1)
    return levels[i]["request"]


def changed_since(rec: dict, have: dict[str, dict] | None = None, others: list[tuple[list, dict]] | None = None) -> list[dict]:
    """The environments (this computer's [envs]) a layer was built for that ask for something
    else now: [{name, added, removed, vcpkg, replaced}] (their toolsets and packages, as given).
    Their next use builds a new layer; this one, and what's built on it, are of the definition
    before. replaced: the definition now is built there already (others: the (envs, request) of
    the layers built at the same place: a target's, a machine's)."""
    have = user_envs() if have is None else have
    out = []
    try:
        was = normalize_request(rec.get("request") or {})
    except ValueError:
        return out
    for name in rec.get("envs") or []:
        if not _known(name, have):
            continue
        try:
            now = _level_now(name, rec, have)
        except (ValueError, OSError, ui.Fatal):
            continue
        if now == was:
            continue
        a, b = _asked(was), _asked(now)
        out.append({"name": name, "added": [x for x in b if x not in a], "removed": [x for x in a if x not in b],
                    "vcpkg": was.get("vcpkg") != now.get("vcpkg"),
                    "replaced": any(name in (en or []) and _same_request(req, now) for en, req in others or [])})
    return out


def rebuild_on_current(e: str, k: str, *, log: Path | None = None, say=ui.log) -> dict:
    """A tools layer's request built on its target's current setup (a new key)."""
    from ..providers import container as cp
    rec = record(k)
    if not rec:
        ui.die(f"no tools layer {k} recorded here")
    t = rec["target"]
    if not cp.image_id(e, cp.image_name(t)):
        if not cp.build_image(e, t, log, False):
            ui.die(f"building the {t} image failed")
    # A stack's levels below it first, each on the one before.
    parent, below = cp.image_name(t), rec.get("below") or []
    for i, b in enumerate(below):
        parent = tag(ensure(e, parent, t, b, log=log, say=say, have=[x for r in below[:i] for x in r.get("toolsets") or []],
                            below=below[:i])["key"])
    new = ensure(e, parent, t, rec.get("request") or {}, log=log, say=say,
                 have=[x for r in below for x in r.get("toolsets") or []], below=below)
    with layers_db(write=True) as d:
        if new["key"] in d["layers"] and rec.get("envs"):
            n = d["layers"][new["key"]]
            n["envs"] = sorted({*n.get("envs", []), *rec["envs"]})
    return new


def remove(e: str, k: str, *, force: bool = False) -> list[str]:
    """A tools layer's images (its current and older ones) and its record, with what's built on
    it that's built again (the tools layers on it that nothing keeps, the project images on it).
    Refused while something keeps it (blocking(): an alias naming its image, a container saved on
    it) or a container was made from it; force: an admin's choice, after it's said what."""
    rec = record(k)
    if not rec:
        ui.die(f"no tools layer {k} recorded here")
    mine = {*rec.get("images", []), *([rec["image"]] if rec.get("image") else [])}
    if not force:
        if stop := blocking(refs(k)):
            ui.die(f"tools layer {k} is kept by {said(stop)}")
        if cons := containers_on(e, mine):
            ui.die(f"tools layer {k}: container{'s' if len(cons) > 1 else ''} {', '.join(cons)} "
                   f"{'were' if len(cons) > 1 else 'was'} made from it: remove {'them' if len(cons) > 1 else 'it'} first")
    gone, left, why = [], [], ""
    for x, r in list(layers().items()):
        if x != k and r.get("parent") in mine and record(x):
            gone += remove(e, x, force=force)
    gone += _remove_projects_on(e, rec.get("target", ""), mine)
    for img in dict.fromkeys([*reversed(rec.get("images", [])), *([rec["image"]] if rec.get("image") else [])]):
        err = _remove_image(e, img)
        if err:
            left.append(img)
            why = err
        else:
            gone.append(img)
    with layers_db(write=True) as d:
        r = d["layers"].get(k)
        if r is not None and left:
            r["images"] = [i for i in r.get("images", []) if i in left]
        elif r is not None:
            d["layers"].pop(k)
    if left:
        ui.die(f"Docker kept {', '.join(i[7:19] for i in left)} of tools layer {k}: {why}")
    return gone


def _remove_image(e: str, full: str) -> str:
    """Removes an image by its id, with its tags ("": it's gone, else why Docker kept it; its
    tags are put back then, so what names it still finds it)."""
    def tags_of() -> str | None:
        r = subprocess.run([e, "image", "inspect", "-f", "{{join .RepoTags \" \"}}", full], capture_output=True, text=True)
        return r.stdout if r.returncode == 0 else None
    had = tags_of()
    if had is None:
        return ""
    why = ""
    for t in [*had.split(), full]:
        r = subprocess.run([e, "rmi", t], capture_output=True, text=True)
        if r.returncode != 0 and "no such image" not in r.stderr.lower():
            why = r.stderr.strip()
    if tags_of() is None:
        return ""
    for t in had.split():
        subprocess.run([e, "tag", full, t], capture_output=True)
    return why or "something is built on it"


# ---- what's there: for the Docker page, Clean up, Left over ----------------------------------

def tools_images(e: str) -> list[dict]:
    """Every wjtest-tools image and every image labelled a tools layer or a tweak, inspected."""
    ids = set()
    # -a: an older image of a key (an Update's) that a tweak or a run image is built on isn't
    # dangling, so a plain listing leaves it out.
    for args in (["--filter", "label=wjtest.layer=tools"], ["--filter", "label=wjtest.layer=tweak"]):
        ids |= set(subprocess.run([e, "images", "-a", "-q", "--no-trunc", *args], capture_output=True, text=True).stdout.split())
    from ..providers import container as cp
    return cp.engine_inspect(e, sorted(ids))


def listing(e: str) -> dict[str, list[dict]]:
    """{target: [tools layer]} for the Docker page: each tools layer on a target's setup (or
    on a layer above it), with its record, refs, state and the tweaks on it."""
    imgs = tools_images(e)
    by_id = {x["Id"]: x for x in imgs}
    recs = layers()
    tws = tweaks()
    names = names_now(e)
    have = user_envs()
    # Each target's layers that are there, for an older one's "built again beside it".
    there: dict[str, list[tuple[list, dict]]] = {}
    for x in imgs:
        lab = (x.get("Config") or {}).get("Labels") or {}
        r = recs.get(lab.get("wjtest.key", "")) or {}
        if lab.get("wjtest.layer") == "tools" and r.get("image") == x["Id"]:
            there.setdefault(r.get("target", ""), []).append((r.get("envs") or [], r.get("request") or {}))
    out: dict[str, list[dict]] = {}
    for x in imgs:
        lab = (x.get("Config") or {}).get("Labels") or {}
        if lab.get("wjtest.layer") != "tools":
            continue
        k = lab.get("wjtest.key", "")
        rec = recs.get(k) or {}
        t = rec.get("target") or target_of(e, x["Id"])
        current = rec.get("image") == x["Id"]
        st = status(e, k, rec) if rec else {"outdated": False, "superseded": "", "on_old_setup": False}
        row = {"key": k, "id": x["Id"][7:19], "full": x["Id"], "current": current, "parent": lab.get("wjtest.parent", "")[7:19],
               "toolsets": lab.get("wjtest.toolsets", "").split(), "packages": lab.get("wjtest.packages", "").split(),
               "size": x.get("Size", 0), "created": x.get("Created", ""), "built": rec.get("built"),
               "contents": rec.get("contents") if current else None, "check": rec.get("check") if current else None,
               "envs": rec.get("envs") or [], "target": t or "", "users": refs(k, names=names) if current else refs(x["Id"], names=names), "recorded": bool(rec), **(st if current else {}),
               "changed": changed_since(rec, have, there.get(rec.get("target") or t or "", [])) if rec else [],
               "current_for": current_for(rec, have) if rec else [],
               "tweaks": [_tweak_row(iid, tw, by_id, names) for iid, tw in tws.items()
                          if tw.get("parent") == x["Id"] and iid in by_id]}
        out.setdefault(t or "", []).append(row)
    for rows in out.values():
        rows.sort(key=lambda r: (not r["current"], r["key"]))
    return out


def _tweak_row(iid: str, tw: dict, by_id: dict, names: list[dict]) -> dict:
    return {"image": iid[7:19], "full": iid, "name": tw.get("name", ""), "saved": tw.get("saved"), "check": tw.get("check"),
            "size": (by_id.get(iid) or {}).get("Size", 0), "users": refs(iid, names=names)}


def loose_tweaks(e: str) -> dict[str, list[dict]]:
    """{target: [saved layer]}: the ones not on a tools layer, so in none of listing()'s rows: on
    a setup, a project's or run's image, or another saved layer."""
    by_id = {x["Id"]: x for x in tools_images(e)}
    tools = {i for i, x in by_id.items() if ((x.get("Config") or {}).get("Labels") or {}).get("wjtest.layer") == "tools"}
    names = names_now(e)
    out: dict[str, list[dict]] = {}
    for iid, tw in tweaks().items():
        if iid in by_id and tw.get("parent") not in tools:
            out.setdefault(tw.get("target", ""), []).append({**_tweak_row(iid, tw, by_id, names), "on": _called(e, tw.get("parent", ""))})
    return out


def _called(e: str, image: str) -> str:
    """What an image is called where it's shown: a saved layer's name, a tag, else its short id."""
    from ..providers import container as cp
    name = (tweaks().get(image) or {}).get("name")
    tags = [t for t in (cp.engine_inspect(e, [image]) or [{}])[0].get("RepoTags") or [] if t != "<none>:<none>"]
    return name or (tags[0] if tags else image.removeprefix("sha256:")[:12])


def unreferenced(e: str) -> list[dict]:
    """Tools layers and tweaks nothing refers to (no alias, no project or blueprint, no run in
    the last 14 days): Clean up's to offer."""
    out = []
    for t, rows in listing(e).items():
        for r in rows:
            # One no run would use again (an older one, on an old setup, or no environment's now):
            # the runs that used it don't keep it; they keep their results.
            stale = not r["current"] or r.get("on_old_setup") or (r["envs"] and not r["current_for"])
            if not [u for u in r["users"] if not (stale and u["kind"] == "run")]:
                out.append({"kind": "tools", "key": r["key"], "id": r["id"], "full": r["full"], "target": t,
                            "toolsets": r["toolsets"], "size": r["size"], "created": r["created"]})
            for tw in r["tweaks"]:
                if not tw["users"]:
                    out.append({"kind": "tweak", "key": "", "id": tw["image"][:12], "full": tw["full"], "target": t,
                                "toolsets": [], "size": tw["size"], "created": tw.get("saved") or ""})
    for t, tws in loose_tweaks(e).items():
        out += [{"kind": "tweak", "key": "", "id": tw["image"], "full": tw["full"], "target": t, "toolsets": [],
                 "size": tw["size"], "created": tw.get("saved") or ""} for tw in tws if not tw["users"]]
    return out


def leftovers(e: str) -> list[dict]:
    """wjtest-tools images and tweaks no record explains: its record gone, or its parent gone."""
    from ..providers import container as cp
    recs, tws = layers(), tweaks()
    out = []
    for x in tools_images(e):
        lab = (x.get("Config") or {}).get("Labels") or {}
        why = ""
        if lab.get("wjtest.layer") == "tools":
            if lab.get("wjtest.key", "") not in recs:
                why = "its record is gone (made on another wjtest, or its state was cleared)"
            elif not cp.image_id(e, lab.get("wjtest.parent", "")):
                why = "its parent image is gone"
        elif x["Id"] not in tws:
            why = "a saved layer with no record"
        if why:
            tags = [t for t in x.get("RepoTags") or [] if t != "<none>:<none>"]
            out.append({"id": x["Id"][7:19], "full": x["Id"], "tag": tags[0] if tags else "", "why": why,
                        "size": x.get("Size", 0), "created": x.get("Created", "")})
    return out


def remove_image(e: str, full: str) -> None:
    """A tools layer's or tweak's image Clean up or Left over offers (nothing refers to it)."""
    if stop := blocking(refs(full)):
        ui.die(f"{full[7:19]} is kept by {said(stop)}")
    if cons := containers_on(e, {full}):
        ui.die(f"{full[7:19]}: {', '.join(cons)} {'were' if len(cons) > 1 else 'was'} made from it: remove {'them' if len(cons) > 1 else 'it'} first")
    target = next((r.get("target", "") for r in layers().values() if full in r.get("images", [])), "")
    _remove_projects_on(e, target, {full})
    why = _remove_image(e, full)
    if why:
        ui.die(f"Docker kept {full[7:19]}: {why}")
    forget_images({full})


def forget_images(gone: set[str]) -> None:
    """Images removed: out of the layer records (a tools layer whose image went is built again
    when next asked for; a saved layer's record goes)."""
    with layers_db(write=True) as d:
        for full in gone:
            d["tweaks"].pop(full, None)
        for k, rec in list(d["layers"].items()):
            rec["images"] = [i for i in rec.get("images", []) if i not in gone]
            if rec.get("image") in gone:
                d["layers"].pop(k)


# ---- this computer's environments --------------------------------------------------------------

def check_env_name(name: str) -> None:
    from ..catalog import aliases
    if not aliases.ALIAS_RE.match(name):
        ui.die(f"environment {name!r}: lowercase letters, digits, _ and - (no dots), up to 48")
    if is_builtin(name):
        ui.die(f"{name} is one of wjtest's built-in environments: choose another name for a custom one")
    # A new one doesn't take a tool's name: conda@... would mean something else from then on.
    if name in toolsets.catalog() and name not in (config.settings("envs") or {}):
        ui.die(f"{name} is a tool's name: choose another name for an environment ({name}-env)")


def set_user_env(name: str, env: dict) -> None:
    """[envs.<name>] in config.toml: toolsets, packages, and where it's put (on; as it was, when
    not given). ValueError: not lists of names, or toolsets there aren't. A built-in one's tools
    aren't changed here (check_env_name refuses it): _set_on() puts it."""
    check_env_name(name)
    on = env["on"] if "on" in env else (user_envs().get(name) or {}).get("on") or []
    # Its vcpkg libraries: as they were, when not given (the page doesn't edit them).
    vc = env["vcpkg"] if "vcpkg" in env else (user_envs().get(name) or {}).get("vcpkg")
    # What it's built on: as it was, when not given; "" takes it away.
    base = str(env["base"] if "base" in env else (user_envs().get(name) or {}).get("base") or "").strip()
    desc = str(env["description"] if "description" in env else (user_envs().get(name) or {}).get("description") or "").strip()
    env = {"toolsets": env.get("toolsets") or [], "packages": env.get("packages") or []}
    normalize_request({**env, **({"vcpkg": vc} if vc else {})})
    if base:
        if name in [n for lv in parse_levels(base) for n in lv if not is_pin(n)]:
            raise ValueError(f"{name} can't be built on itself")
        levels_of(name, {**user_envs(), name: {**env, "base": base, **({"vcpkg": vc} if vc else {})}})
    pk = env["packages"]
    for p in [x for v in pk.values() for x in v] if isinstance(pk, dict) else pk:
        if not toolsets.PACKAGE_RE.match(p):
            raise ValueError(f"not a package name: {p}")
    f = config.config_dir() / "config.toml"
    with config.locked():
        before = f.read_bytes() if f.exists() else None
        try:
            # The whole entry again: one written by hand may be of any shape (several lines).
            if name in user_envs():
                remove_env_table(name)
            if on:
                config.set_setting(f"envs.{name}", "on", list(on))
            if desc:
                config.set_setting(f"envs.{name}", "description", desc)
            config.set_setting(f"envs.{name}", "packages", pk)
            config.set_setting(f"envs.{name}", "toolsets", list(env["toolsets"]))
            if base:
                config.set_setting(f"envs.{name}", "base", base)
            if vc:
                config.set_setting(f"envs.{name}", "vcpkg", vc)
        except BaseException:
            if before is not None:
                f.write_bytes(before)
            raise


# ---- as a file: the Environments page's view and editor ----------------------------------------

# The keys of an environment's file, in this order; where it's put (on) is the page's Overview's.
FILE_KEYS = ("description", "base", "toolsets", "packages", "vcpkg")


def env_toml(name: str) -> str:
    """An environment's keys as TOML (recipes/envs.toml's table for a built-in one, config.toml's
    [envs.<name>] for this computer's own), without where it's put."""
    from .. import usertoolsets
    env = user_envs().get(name)
    if env is None:
        raise ValueError(f"no environment {name}")
    return usertoolsets.toml_text({k: env[k] for k in FILE_KEYS if env.get(k) not in (None, "", [], {})})


def from_toml(text: str) -> dict:
    """An environment's file as set_user_env takes it (ValueError says what's wrong: not TOML, a
    key it doesn't have, a value of the wrong kind). What it's checked against (its toolsets,
    what it's built on) is set_user_env's."""
    import tomllib
    try:
        d = tomllib.loads(text)
    except tomllib.TOMLDecodeError as e:
        raise ValueError(f"not TOML: {e}") from None
    if "on" in d:
        raise ValueError("on: where it's put is set on its Overview (or wjtest env put), not in its file")
    if bad := sorted(set(d) - set(FILE_KEYS)):
        raise ValueError(f"unknown key{'s' if len(bad) > 1 else ''} {', '.join(bad)}: an environment has {', '.join(FILE_KEYS)}")
    for k in ("description", "base"):
        if k in d and not isinstance(d[k], str):
            raise ValueError(f"{k}: a string")
    if not isinstance(d.get("toolsets", []), list) or not all(isinstance(x, str) for x in d.get("toolsets", [])):
        raise ValueError('toolsets: a list of toolset ids, e.g. ["git", "cmake=3.31.*"]')
    pk = d.get("packages", [])
    if not (isinstance(pk, list) and all(isinstance(x, str) for x in pk)) and not (
            isinstance(pk, dict) and all(isinstance(v, list) and all(isinstance(x, str) for x in v) for v in pk.values())):
        raise ValueError("packages: a list of names, or a table of lists per package family (all = [...] for every one)")
    out = {"toolsets": d.get("toolsets", []), "packages": pk, "base": d.get("base", ""), "description": d.get("description", "")}
    out["vcpkg"] = d.get("vcpkg")             # left out: none (not "as it was")
    return out


def remove_env_table(name: str) -> None:
    if not config.remove_table(f"envs.{name}"):
        config.set_setting("envs", name, None)          # written as a line of [envs]


# ---- where each is put: an image or a VM (a row of its tree), built or not -----------------------

def placed() -> list[tuple[str, str]]:
    """[(environment, where)]: a Docker target, or vm:<machine> (vm:<computer>/<machine>)."""
    return [(n, str(t)) for n, env in user_envs().items() for t in env.get("on") or [] if isinstance(env.get("on"), list)]


def where(target: str) -> str:
    """A place as it's kept: a Docker target's own name, or vm:<machine>; ui.die() when there's none."""
    from ..catalog import aliases, vmenvs
    layout = config.Layout()
    if vmenvs.on_vm(target, layout):
        m = target.removeprefix("vm:")
        if "/" in m:
            return f"vm:{m}"
        if not vmenvs.is_machine(m):
            ui.die(f"no machine {m}")
        return f"vm:{aliases.resolve(m, 'vm')}"
    return _target(target)


def _set_on(name: str, on: list[str]) -> None:
    """Where an environment is put: a built-in one's [envs.<name>] has only that (none: no table)."""
    if not is_builtin(name):
        set_user_env(name, {**user_envs()[name], "on": on})
        return
    with config.locked():
        remove_env_table(name)
        if on:
            config.set_setting(f"envs.{name}", "on", list(on))


def place(name: str, target: str) -> str:
    """Puts an environment on an image or a VM: refused where its tools can't be had. The place."""
    t = where(target)
    with config.locked():
        if name not in user_envs():
            ui.die(f"no environment {name} on this computer")
        on = list(user_envs()[name].get("on") or [])
        if t not in on:
            if why := why_not_on(user_envs()[name], t):
                ui.die(f"{name} can't go on {t.removeprefix('vm:')}: {why}")
            _set_on(name, [*on, t])
    return t


def unplace(name: str, target: str) -> None:
    """Takes an environment off an image or a VM, with its alias there. The image: delete_image()."""
    from ..catalog import aliases
    with config.locked():
        if name not in user_envs():
            ui.die(f"no environment {name} on this computer")
        on = list(user_envs()[name].get("on") or [])
        if target not in on:
            ui.die(f"{name} isn't on {target.removeprefix('vm:')}")
        for a, v in aliases.layer_aliases().items():
            if v == f"env:{name}@{target}":
                aliases.remove(a)
        _set_on(name, [x for x in on if x != target])


def forget_machine(machine: str) -> None:
    """A removed machine's environments come off it, with their aliases there."""
    for env, target in placed():
        if target == f"vm:{machine}":
            unplace(env, target)


def alias_at(name: str, target: str) -> str:
    from ..catalog import aliases
    return next((a for a, v in sorted(aliases.layer_aliases().items()) if v == f"env:{name}@{target}"), "")


def env_rows(rows: dict[str, list[dict]], e: str) -> dict[str, list[dict]]:
    """{target: [row]}: each environment put on a Docker image (rows: listing()'s): {env, target,
    alias, toolsets, packages, state: built | old | none, why (old), id (its layer's image), key,
    shared: [other environments with the same layer], problem}."""
    from ..providers import container as cp
    now = {(n["name"], n["target"]): n for n in names_now(e)}
    have = {r["key"]: r for rs in rows.values() for r in rs if r["current"]}
    recs = layers()
    out: dict[str, list[dict]] = {}
    for env, target in placed():
        if target.startswith("vm:"):
            continue
        conf = user_envs()[env]
        row = {"env": env, "target": target, "alias": alias_at(env, target), "toolsets": conf.get("toolsets") or [],
               "packages": conf.get("packages") or [], "base": str(conf.get("base") or ""),
               "state": "none", "why": "", "id": "", "key": "", "shared": [], "problem": ""}
        n = now.get((env, target))
        if not n:
            try:
                levels_of(env)
                row["problem"] = f"{target} isn't here any more" if target not in cp.TARGETS else "its tools can't be had there"
            except ValueError as ex:
                row["problem"] = str(ex)
        elif n["key"] in have:
            row.update(state="built", key=n["key"], id=have[n["key"]]["full"],
                       shared=sorted(x["name"] for x in now.values() if x["key"] == n["key"] and x["name"] != env))
        if row["state"] == "none":
            # One it had before: out of date, saying why.
            old = sorted((r for r in have.values() if env in r["envs"] and r["target"] == target), key=lambda r: r["built"] or 0)
            if old:
                r, rec = old[-1], recs.get(old[-1]["key"]) or {}
                setup = cp.image_id(e, cp.image_name(target))
                why = ("its tools changed" if n and not _same_request(rec.get("request"), n["request"])
                       else "the image under it was removed" if not setup else "the setup under it was rebuilt" if rec.get("parent") != setup else "wjtest installs its tools another way now")
                row.update(state="old", key=r["key"], id=r["full"], why=why)
        out.setdefault(target, []).append(row)
    return out


def in_the_way(k: str, env: str = "", target: str = "") -> list[str]:
    """Why an environment's image can't be deleted with it (Delete image, or taking it off): what
    was saved on it or names it by hand, and the other environments it's the layer of (asked about
    one, not theirs). Runs and projects build theirs again."""
    return [f"{u['kind']} {u['name']}" for u in refs(k)
            if u.get("blocks") or (u["kind"] == "environment" and u["name"] != env)]


def delete_image(e: str, env: str, target: str) -> list[str]:
    """The image of an environment where it's put; it stays there, not built."""
    if (env, target) not in placed():
        ui.die(f"{env} isn't on {target}")
    row = next(r for r in env_rows(listing(e), e).get(target, []) if r["env"] == env)
    if not row["key"]:
        ui.die(f"{env} isn't built on {target}")
    stop = in_the_way(row["key"], env, target)
    if stop:
        ui.die("It's also used by " + ", ".join(stop))
    return remove(e, row["key"], force=True)


def drop_older_images(e: str, k: str) -> None:
    """After an environment is built: older images of this layer (Get newer packages) go, unless
    something still needs them. The layers it had there before (another definition of it) stay,
    "older" beside it (changed_since), until they're removed: what was built or run on them can be
    had again, and a build that fails leaves the one there was."""
    for img in (record(k) or {}).get("images", [])[:-1]:
        if img != (record(k) or {}).get("image") and not refs(img):
            _remove_image(e, img)
    with layers_db(write=True) as d:
        if k in d["layers"]:
            d["layers"][k]["images"] = [i for i in d["layers"][k].get("images", []) if i == d["layers"][k].get("image") or refs_left(e, i)]


def clear_target(e: str, target: str) -> int:
    """A Docker target removed: its environments come off it (with their aliases there; the
    environments themselves stay) and their images go. What's saved by hand on one keeps it: 1."""
    from .. import agents, config
    agents.gone(config.Layout(), f"image:{target}")
    rc = 0
    for env, t in placed():
        if t == target:
            unplace(env, target)
            ui.log(f"{env} is off {target}")
    # A layer on another one first.
    recs = {k: r for k, r in layers().items() if r.get("target") == target}
    for k in sorted(recs, key=lambda k: not any(r.get("image") == recs[k].get("parent") for r in recs.values())):
        stop = [f"{u['kind']} {u['name']}" for u in blocking(refs(k))]
        try:
            if stop:
                ui.die(", ".join(stop) + " is on it")
            remove(e, k, force=True)
            ui.log(f"removed the image of {', '.join(recs[k].get('envs') or []) or k}")
        except ui.Fatal as ex:
            ui.warn(f"kept the image of {', '.join(recs[k].get('envs') or []) or k}: {ex}")
            rc = 1
    return rc


def refs_left(e: str, image: str) -> bool:
    from ..providers import container as cp
    return bool(cp.image_id(e, image))


def list_envs(e: str | None = None) -> list[dict]:
    """This computer's environments: {name, toolsets, packages, on: [{target, vm, alias, state, why,
    problem}], built_at: [the same, where a run built it but it isn't put], problem}."""
    from ..catalog import vmenvs
    layout = config.Layout()
    e = e or util.engine()
    rows = listing(e) if e else {}
    docker = env_rows(rows, e) if any(not t.startswith("vm:") for _, t in placed()) else {}
    view = vmenvs.NodeView(layout)
    built = built_unplaced(rows, layout)
    out = []
    for name, env in sorted(user_envs().items()):
        problem, ids = "", []
        try:
            ids = [t for lv in levels_of(name) for t in lv["request"]["toolsets"]]
        except (ValueError, ui.Fatal) as ex:
            problem = str(ex)
        on = []
        for n, t in placed():
            if n != name:
                continue
            if t.startswith("vm:"):
                m = t.removeprefix("vm:")
                row = vmenvs.node_row(name, t, layout, view) if "/" in m else \
                    next((r for r in vmenvs.env_rows(m, layout) if r["env"] == name), {})
            else:
                row = next((r for r in docker.get(t, []) if r["env"] == name), {})
            on.append({"target": t, "vm": t.startswith("vm:"), "alias": alias_at(name, t), "state": row.get("state", "none"),
                       "why": row.get("why", ""), "problem": row.get("problem", "")})
        out.append({"name": name, "builtin": bool(env.get("builtin")), "description": env.get("description", ""), "toml": env_toml(name),
                    "toolsets": env.get("toolsets") or [], "packages": env.get("packages") or [], "base": str(env.get("base") or ""),
                    # The package families and systems its tools (with what it's built on) can go on.
                    "families": [] if problem else [f for f in (*toolsets.FAMILIES, *toolsets.SYSTEMS) if not toolsets.why_not_together(ids, f)],
                    "on": on, "problem": problem,
                    # Where a run built it, though it isn't put there (the Environments page's).
                    "built_at": [b for b in built.get(name, []) if b["target"] not in {p["target"] for p in on}]})
    return out


def built_unplaced(rows: dict[str, list[dict]], layout: config.Layout) -> dict[str, list[dict]]:
    """{environment: [place]}: the Docker images (rows: listing()'s) and this computer's VMs with a
    layer of it, in list_envs' places' shape: built, or old when its tools changed since."""
    from ..catalog import layers as vmlayers
    out: dict[str, list[dict]] = {}
    for t, rs in rows.items():
        for r in rs:
            if r.get("current"):
                for env in r.get("envs") or []:
                    out.setdefault(env, []).append({"target": t, "vm": False, "alias": "",
                                                    "state": "old" if r.get("outdated") else "built", "why": "", "problem": ""})
    images = layout.images
    for m in sorted(p.name for p in images.iterdir() if p.is_dir()) if images.is_dir() else []:
        newest: dict[str, object] = {}
        try:
            for x in vmlayers.project_layers(layout, m):
                for env in x.meta.get("envs") or []:
                    if env not in newest or x.last_used > newest[env].last_used:
                        newest[env] = x
        except (OSError, ValueError, ui.Fatal):
            continue
        for env, x in newest.items():
            try:
                now = levels_of(env)[-1]["request"]
            except (ValueError, ui.Fatal, KeyError):
                now = None
            changed = now is not None and x.meta.get("tools") != now
            out.setdefault(env, []).append({"target": f"vm:{m}", "vm": True, "alias": "",
                                            "state": "old" if changed else "built", "why": "its tools changed" if changed else "",
                                            "problem": ""})
    return out


def rename_env(old: str, new: str) -> None:
    """An environment under another name, everywhere it's put; its aliases stay as they are."""
    from ..catalog import aliases
    check_env_name(new)
    if old not in user_envs():
        ui.die(f"no environment {old} on this computer")
    if is_builtin(old):
        ui.die(f"{old} is built in: copy it to make a custom one")
    if new in user_envs():
        ui.die(f"There's already an environment {new}. Choose another name.")
    f = config.config_dir() / "config.toml"
    with config.locked():
        before = f.read_bytes()
        try:
            set_user_env(new, user_envs()[old])
            for a, v in aliases.layer_aliases().items():
                if v.startswith("env:") and "@" in v:
                    env, _, place = v.removeprefix("env:").rpartition("@")
                    if old in _names_in(env):
                        aliases.set_layer_alias(a, f"env:{_renamed(env, old, new)}@{place}")
            remove_env_table(old)
            # The environments built on it, by its new name.
            for n, conf in list(user_envs().items()):
                if not conf.get("builtin") and old in _names_in(str(conf.get("base") or "")):
                    set_user_env(n, {**conf, "base": _renamed(str(conf["base"]), old, new)})
        except BaseException:
            f.write_bytes(before)
            raise
    with layers_db(write=True) as d:
        for rec in d["layers"].values():
            if old in rec.get("envs", []):
                rec["envs"] = sorted({new, *rec["envs"]} - {old})


def _names_in(text: str) -> list[str]:
    """The environments a combined name (a+b@c, a+cmake=3.31.*) is made of."""
    try:
        return [n for lv in parse_levels(text) for n in lv if not is_pin(n)] if text else []
    except ValueError:
        return []


def _renamed(text: str, old: str, new: str) -> str:
    return "@".join("+".join(new if n == old else n for n in part.split("+")) for part in text.split("@"))


def built_on(name: str) -> list[str]:
    """The environments here built on this one (their base names it)."""
    return sorted(n for n, conf in user_envs().items() if name in _names_in(str(conf.get("base") or "")))


def remove_user_env(name: str) -> list[str]:
    """An environment taken out of config.toml with the aliases that mean it (returned). Its
    images stay until Clean up offers them."""
    from .. import agents, config as _config
    agents.gone(_config.Layout(), f"env:{name}")
    from ..catalog import aliases
    if name not in user_envs():
        ui.die(f"no environment {name} on this computer")
    if is_builtin(name):
        ui.die(f"{name} is built in: take it off where it's put instead")
    if on := built_on(name):
        ui.die(f"{', '.join(on)} {'is' if len(on) == 1 else 'are'} built on {name}: change {'its' if len(on) == 1 else 'their'} base first")
    with config.locked():
        gone = sorted(a for a, v in aliases.layer_aliases().items() if v.startswith(f"env:{name}@"))
        for a in gone:
            aliases.remove(a)
        remove_env_table(name)
    return gone
