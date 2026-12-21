"""Nicknames for Docker targets and machines: custom short names for their
standard ones (<distribution>-<desktop>: debian-13-xfce), accepted wherever one is named
(wjtest test, run, term, container, lease, vm, check, ssh, the API) and changed any time. One
table for both, so a nickname means one thing.

    [aliases]                   in config.toml
    xfce = "debian-13-xfce"     a Docker target's
    work = "fedora-45-kde"      a machine's

An alias can also mean an environment on an image or a VM (env:<env>@<target>, the env in a
project's or this computer's [envs]): it has one name there, and runs whatever its tools are now.
Or something saved by hand: a saved container (image:<id>) or a VM's saved layer
(layer:<machine>/<layer>). Never a tools layer itself. Every change is kept in state/aliases.log.

    mybuild = "env:qt-dev@debian-13-xfce"
    qtvm = "env:qt-dev@vm:debian-13"           (an environment on a VM: vmenvs.py)
    vmwork = "layer:debian-13/my-saved-layer"  (a VM's layer by its name)
    tweaked = "image:sha256:9b1c..."
"""

from __future__ import annotations

import re

from .. import config, ui

# A bare TOML key (config.set_setting writes it as is): no dots.
ALIAS_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,47}$")
LAYER_PREFIXES = ("env:", "layer:", "image:")
# env:<env>@<place>: the environment may be combined (a+b merged in one layer, a@b layered).
LAYER_RE = re.compile(r"^(env:(?:tool:)?[a-z0-9][a-z0-9_-]{0,47}(?:=[^\s+@/=]+)?(?:[+@](?:tool:)?[a-z0-9][a-z0-9_-]{0,47}(?:=[^\s+@/=]+)?){0,15}@(vm:)?([A-Za-z0-9][A-Za-z0-9._-]{0,47}/)?[a-z0-9][a-z0-9._-]{0,47}|layer:[a-z0-9][a-z0-9._-]{0,47}/[a-z0-9][a-z0-9_.-]{0,80}|image:(sha256:)?[0-9a-f]{12,64})$")


def _targets() -> list[str]:
    from ..providers.container import TARGETS
    return list(TARGETS)


def _machines() -> list[str]:
    from . import machines
    try:
        return machines.names()
    except Exception:                       # no machines folder yet
        return []


def table(kind: str | None = None) -> dict[str, str]:
    """{alias: name}: the user's; only those whose
    target or machine is there, and none that is itself a target's or machine's name. kind:
    "docker" or "vm", only those of that kind."""
    own = {str(k): str(v) for k, v in (config.settings("aliases") or {}).items()}
    targets, machs = set(_targets()), set(_machines())
    named = targets | machs
    want = targets if kind == "docker" else machs if kind == "vm" else named
    return {a: t for a, t in own.items() if t and t in want and a not in named}


def resolve(name: str, kind: str | None = None) -> str:
    """A target's or machine's own name for an alias (else the name as it is). kind: "docker"
    or "vm", only an alias of that kind. An alias naming a container layer is Docker's: a VM
    command naming one is refused, saying so (envs.resolve() is what resolves it)."""
    if name in _targets() or name in _machines():
        return name
    if kind == "vm" and name in layer_aliases():
        v = layer_aliases()[name]
        from . import vmenvs
        if vmenvs.alias_on_vm(v, config.Layout()):
            ui.die(f"{name} is a layer of a machine ({v}): name the machine here (wjtest lease, vm up, run and test take {name})")
        ui.die(f"{name} is a Docker layer ({v}), not a machine")
    return table(kind).get(name, name)


def layer_aliases() -> dict[str, str]:
    """{alias: env:… | layer:… | image:…}: the user's aliases that name a container layer."""
    own = {str(k): str(v) for k, v in (config.settings("aliases") or {}).items()}
    named = set(_targets()) | set(_machines())
    return {a: v for a, v in own.items() if v.startswith(LAYER_PREFIXES) and a not in named}


def _log(alias: str, before: str | None, after: str | None) -> None:
    """state/aliases.log: one JSON line per change (when, alias, from, to)."""
    import json
    import time
    p = config.Layout().state / "aliases.log"
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "a") as f:
        f.write(json.dumps({"when": time.time(), "alias": alias, "from": before, "to": after}) + "\n")


def history(alias: str | None = None, limit: int = 200) -> list[dict]:
    """The changes (newest last), all or one alias's."""
    import json
    p = config.Layout().state / "aliases.log"
    out = []
    if p.exists():
        for line in p.read_text().splitlines():
            try:
                x = json.loads(line)
            except ValueError:
                continue
            if alias is None or x.get("alias") == alias:
                out.append(x)
    return out[-limit:]


def current(alias: str) -> str | None:
    own = config.settings("aliases") or {}
    return str(own[alias]) if alias in own else None


def check_name(alias: str) -> None:
    """Refuses a name an alias can't have: not well formed, or a target's or machine's already."""
    if not ALIAS_RE.match(alias):
        ui.die(f"alias {alias!r}: lowercase letters, digits, _ and - (no dots), up to 48")
    if alias in _targets():
        ui.die(f"The name {alias} is already taken by a Docker target. Choose another name.")
    if alias in _machines():
        ui.die(f"The name {alias} is already taken by a machine. Choose another name.")


def set_layer_alias(alias: str, value: str) -> None:
    """An alias meaning an environment somewhere (env:), or something saved by hand (image:,
    layer:); moved when it names another. An environment has one name in each place: the one it
    had there goes."""
    alias = alias.strip().lower()
    check_name(alias)
    if not LAYER_RE.match(value):
        ui.die(f"{value!r}: env:<env>@<target>, layer:<machine>/<saved layer> or image:<id>")
    if value.startswith("layer:"):
        from . import layers
        machine, _, key = value.removeprefix("layer:").partition("/")
        lay = layers.layer_at(config.Layout(), machine, key)
        # Saved by hand, or an environment's (its tools): built again in its place, it takes its
        # aliases along (vmenvs.move_aliases). A project's own layer is made again by the project.
        if lay and lay.kind != "saved" and not lay.meta.get("tools"):
            ui.die(f"{key} is a project's own layer: name a layer saved by hand, or an environment's")
    if value.startswith("env:"):
        from ..containers import envs
        env, _, target = value.removeprefix("env:").rpartition("@")
        if env in envs.user_envs():
            value = f"env:{env}@{envs.place(env, target)}"       # named there, so it's put there
        elif envs.is_combined(env) or envs.tool_of(env):
            try:
                envs.levels_of(env)                               # its environments and tools are here, and go together
            except ValueError as ex:
                ui.die(f"{alias}: {ex}")
            value = f"env:{env}@{envs.where(target)}"
    before = current(alias)
    if before != value:
        with config.locked():
            for a, v in layer_aliases().items():
                if a != alias and v == value and v.startswith("env:"):
                    config.set_setting("aliases", a, None)
                    _log(a, v, None)
            config.set_setting("aliases", alias, value)
        _log(alias, before, value)


def taken(alias: str) -> str:
    """What a name runs already, as it's said to someone ("": it's free)."""
    v = {**table(), **layer_aliases()}.get(alias, "")
    if v.startswith("env:"):
        env, _, target = v.removeprefix("env:").rpartition("@")
        return f"{env} on {target.removeprefix('vm:')}"
    return v.partition(":")[2] if v.startswith(LAYER_PREFIXES) else v


def name_env(alias: str, value: str) -> str:
    """The one alias of an environment somewhere (env:<env>@<place>): given, changed or ("") taken
    away. What the name ran before, when it was somewhere else ("": nothing)."""
    alias = alias.strip().lower()
    if not value.startswith("env:") or not LAYER_RE.match(value):
        ui.die(f"{value!r}: env:<env>@<place>")
    if alias:
        check_name(alias)
    with config.locked():
        if not alias:
            for a, v in layer_aliases().items():
                if v == value:
                    remove(a)
            return ""
        moved = taken(alias) if layer_aliases().get(alias) != value else ""
        set_layer_alias(alias, value)
        return moved


def of(name: str) -> list[str]:
    """A target's or machine's aliases, sorted."""
    return sorted(a for a, t in table().items() if t == name)


def set_alias(alias: str, name: str) -> None:
    alias = alias.strip().lower()
    check_name(alias)
    if name.startswith(LAYER_PREFIXES):
        set_layer_alias(alias, name)
        return
    name = resolve(name)
    if name not in _targets() and name not in _machines():
        ui.die(f"no Docker target or machine {name}")
    before = current(alias)
    config.set_setting("aliases", alias, name)
    if before != name:
        _log(alias, before, name)


def remove(alias: str) -> None:
    """Takes an alias away."""
    from .. import agents, config as _config
    agents.gone(_config.Layout(), f"alias:{alias}")
    if alias not in table() and alias not in layer_aliases():
        ui.die(f"no alias {alias}")
    before = current(alias)
    config.set_setting("aliases", alias, None)
    _log(alias, before, None)


def forget(name: str) -> None:
    """A removed machine's aliases go with it (else they'd come back with another of its name)."""
    own = config.settings("aliases") or {}
    for a, t in list(own.items()):
        of_it = t.startswith(f"layer:{name}/") or t.startswith("env:") and t.rpartition("@")[2] == f"vm:{name}"
        if (t == name or of_it):
            config.set_setting("aliases", a, None)


def set_layer_for(value: str, names: list[str]) -> list[str]:
    """The aliases naming a layer (env:…, layer:…, image:…) made exactly `names` (the Docker
    page's in-place edit): the others that named it go."""
    if not LAYER_RE.match(value):
        ui.die(f"{value!r}: env:<env>@<target>, layer:<machine>/<layer> or image:<id>")
    want = sorted({n.strip().lower() for n in names if n.strip()})
    for a in want:
        check_name(a)                        # all of them, before any is taken away
    with config.locked():
        for a in want:
            set_layer_alias(a, value)
        for a, v in layer_aliases().items():
            if v == value and a not in want:
                remove(a)
    return sorted(a for a, v in layer_aliases().items() if v == value)


def set_for(target: str, names: list[str]) -> list[str]:
    """A target's or machine's aliases made exactly `names` (the UI's field): the others it had go."""
    want = sorted({n.strip().lower() for n in names if n.strip()})
    for a in want:
        check_name(a)                        # all of them, before any is taken away
    with config.locked():
        for a in want:
            if table().get(a) != target:
                set_alias(a, target)
        for a in of(target):
            if a not in want:
                remove(a)
    return of(target)
