"""Targets by what they need: a blueprint and its desktop, session and the like,
and the machine here (or on another computer) that fits.

    ubuntu-24.04+gnome+x11            blueprint, desktop, session
    ubuntu-24.04+kde+arm64+memory=8G  bare words: desktops, sessions, arches; the rest key=value
    blueprint=ubuntu-24.04+desktop=gnome   every part written out
    app-win@windows-11                an environment on it
    mac1/macos-26+arm64               on that computer only

A project names them in [targets] vms (strings, or [[targets.vm]] tables); the commands that take
a machine (lease, vm up, run --on, test) take them too. concrete() turns one into what those
commands took before: a machine's name, or <env>@vm:<machine>, so the rest is as it was."""

from __future__ import annotations

import contextlib
import re
from dataclasses import dataclass, field

from .. import config
from . import guests, machines
from ..sharing import nodes
from .. import ui

SESSIONS = ("x11", "wayland")
ARCHES = {"amd64": "x86_64", "x86_64": "x86_64", "arm64": "aarch64", "aarch64": "aarch64"}
KEYS = ("blueprint", "desktop", "session", "arch", "memory", "disk", "env", "name")


@dataclass(unsafe_hash=True)
class Want:
    """What a target needs."""
    blueprint: str
    desktop: str = ""
    session: str = ""
    arch: str = ""            # x86_64 | aarch64 (as machines say it)
    memory: str = ""
    disk: str = ""
    env: str = ""
    node: str = ""            # only on that computer
    name: str = ""
    spec: str = ""            # as it was written

    @property
    def short(self) -> str:
        """The short form, without its environment."""
        parts = [self.blueprint] + [x for x in (self.desktop, self.session) if x]
        if self.arch:
            parts.append({"x86_64": "amd64", "aarch64": "arm64"}[self.arch])
        parts += [f"{k}={v}" for k, v in (("memory", self.memory), ("disk", self.disk)) if v]
        return (f"{self.node}/" if self.node else "") + "+".join(parts)

    @property
    def label(self) -> str:
        """Its name in reports and on the command line."""
        if self.name:
            return self.name
        return f"{self.env}@{self.short}" if self.env else self.short


@dataclass
class Fit:
    """A machine that fits, and how well (for ordering the candidates)."""
    ref: str                  # <machine> or <node>/<machine>
    node: str = ""
    layer_built: bool = False
    image: str = ""
    busy: int = 0
    notes: list[str] = field(default_factory=list)

    def order(self) -> tuple:
        return (bool(self.node), not self.layer_built, _neg(self.image), self.busy)


def _neg(version: str) -> tuple:
    """Newest first: the image version (a date) sorted backwards."""
    return tuple(-int(x) if x.isdigit() else 0 for x in re.split(r"[^0-9]+", version or "0") if x)


# ---- reading them --------------------------------------------------------------------------------

def is_description(spec: str) -> bool:
    """Whether a name is a description (has a '+', or is written out), not a name."""
    place = spec.rpartition("@")[2]
    return "+" in place or place.split("/")[-1].startswith("blueprint=")


def parse(spec: str, layout: config.Layout | None = None) -> Want:
    """A description, in the short form (or a bare blueprint). ui.die() for what doesn't read."""
    env, at, place = spec.rpartition("@")
    node = ""
    first, slash, rest = place.partition("/")
    if slash:
        if layout is None or first not in {n.name for n in nodes.all_nodes(layout)}:
            ui.die(f"{spec}: a description is <blueprint>+..., or <computer>/<blueprint>+... ('/' names a computer)")
        node, place = first, rest
    w = Want(blueprint="", env=env if at else "", node=node, spec=spec)
    for i, part in enumerate(x for x in place.split("+")):
        if not part:
            ui.die(f"{spec}: an empty part between '+'")
        k, eq, v = part.partition("=")
        if eq:
            if k not in KEYS or k in ("env", "name"):
                ui.die(f"{spec}: no key {k} (a description takes {', '.join(x for x in KEYS if x not in ('env', 'name'))})")
            _set(w, k, v, spec)
        elif i == 0:
            w.blueprint = part
        elif part in SESSIONS:
            _set(w, "session", part, spec)
        elif part in ARCHES:
            _set(w, "arch", part, spec)
        else:
            _set(w, "desktop", part, spec)
    if not w.blueprint:
        ui.die(f"{spec}: which blueprint? (<blueprint>+..., e.g. ubuntu-24.04+gnome)")
    return check(w)


def from_table(t: dict, where: str = "[[targets.vm]]") -> Want:
    bad = [k for k in t if k not in KEYS]
    if bad:
        ui.die(f"{where}: no key {', '.join(bad)} (it takes {', '.join(KEYS)})")
    if not t.get("blueprint"):
        ui.die(f"{where}: blueprint = \"...\" is needed")
    w = Want(blueprint="")
    for k, v in t.items():
        _set(w, k, str(v), where)
    w.spec = w.label
    return check(w)


def _set(w: Want, k: str, v: str, spec: str) -> None:
    if getattr(w, k):
        ui.die(f"{spec}: {k} given twice")
    if k == "arch":
        if v not in ARCHES:
            ui.die(f"{spec}: arch is amd64 or arm64, not {v}")
        v = ARCHES[v]
    if k == "session" and v not in SESSIONS:
        ui.die(f"{spec}: session is x11 or wayland, not {v}")
    setattr(w, k, v)


def check(w: Want) -> Want:
    """Its blueprint and desktop are real ones (the rest is checked against each machine)."""
    cat = machines.catalog()
    entry = cat.get(w.blueprint)
    if entry is None:
        ui.die(f"{w.spec or w.blueprint}: no blueprint {w.blueprint} (wjtest blueprint list)")
    desktops = entry.get("desktops") or {}
    if w.desktop and w.desktop not in desktops and w.desktop != machines.CONSOLE:
        ui.die(f"{w.spec}: {w.blueprint} has no desktop {w.desktop} ({', '.join(desktops) or 'none'})")
    os_ = entry.get("os", "linux")
    if w.session and os_ != "linux":
        ui.die(f"{w.spec}: a session (x11, wayland) is for Linux; {w.blueprint} has one of its own")
    if w.session and w.desktop and not (desktops.get(w.desktop) or {}).get(w.session):
        ui.die(f"{w.spec}: {w.blueprint}'s {w.desktop} has no {w.session} session")
    if w.arch and w.arch not in machines.arches(entry):
        ui.die(f"{w.spec}: {w.blueprint} has no {w.arch} image ({', '.join(machines.arches(entry))})")
    return w


def project_targets(project) -> list[str | Want]:
    """A project's [targets] VMs, in order: a Want for each description (or table), else the name
    as written (a machine, an alias, <env>@<place>: as before)."""
    if project is None:
        return []
    t = project.section("targets")
    out: list[str | Want] = []
    for k, v in t.items():
        if k in ("containers", "groups", "networks", "reuse", "local"):
            continue
        if k == "vm":
            for i, row in enumerate(v if isinstance(v, list) else [v]):
                if not isinstance(row, dict):
                    ui.die(f"[[targets.vm]] {i + 1}: a table (blueprint = \"...\")")
                out.append(from_table(row, f"[[targets.vm]] {i + 1}"))
            continue
        for x in (v if isinstance(v, list) else [v]):
            x = str(x)
            if ":" in x and not x.startswith(("qemu:", "vm:")) and "@" not in x:
                continue   # container:, host:, tart:
            x = x.removeprefix("qemu:")
            from ..mobile import projectapp
            if projectapp.looks_like(x):
                continue   # an Android device: projectapp.project_devices
            out.append(parse(x, config.Layout()) if is_description(x) else x)
    return out


def by_name(project, name: str) -> Want | None:
    """A target of the project by its name (its label)."""
    for t in project_targets(project):
        if isinstance(t, Want) and name in (t.label, t.name):
            return t
    return None


# ---- what fits ------------------------------------------------------------------------------------

def size_mb(s: str) -> int:
    m = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*([KMGT]?)i?B?\s*", str(s or ""), re.I)
    if not m:
        return 0
    return int(float(m[1]) * {"": 1, "K": 1 / 1024, "M": 1, "G": 1024, "T": 1024 * 1024}[m[2].upper()])


def why_not(w: Want, name: str, layout: config.Layout) -> str:
    """Why this computer's machine doesn't fit ("": it does)."""
    defs = machines.definitions()
    if name not in defs:
        return "no such machine"
    defn = defs[name][0]
    if defn.get("kind") == "ssh":
        return "a physical machine: named, never picked"
    if defn.get("from") != w.blueprint:
        return f"built from {defn.get('from') or 'its own definition'}"
    if w.desktop and (defn.get("desktop") or "") != w.desktop:
        return f"its desktop is {defn.get('desktop') or 'none'}"
    if defn.get("install") == "bootstrap":
        return "set up by hand"
    g = guests.load(name, layout)
    if w.arch and g.arch != w.arch:
        return f"{g.arch}"
    if w.session and not g[f"GUEST_SESSION_{w.session.upper()}"]:
        return f"its desktop has no {w.session} session"
    image = g.image()
    if not image:
        return "not built"
    if g.image_meta(image).get("plain"):
        return "its wjtest tools were added by hand"
    if w.memory and size_mb(g["GUEST_MEMORY"] or "4G") < size_mb(w.memory):
        return f"memory {g['GUEST_MEMORY'] or 'default'}"
    if w.disk and size_mb(g["GUEST_DISK"] or "0") < size_mb(w.disk):
        return f"disk {g['GUEST_DISK'] or 'default'}"
    return ""


def local_fits(w: Want, layout: config.Layout, project=None) -> list[Fit]:
    out = []
    for name in machines.names():
        if why_not(w, name, layout):
            continue
        g = guests.load(name, layout)
        f = Fit(name, image=g.image().name)
        with contextlib.suppress(Exception):
            f.layer_built = _layer_built(w, g, layout, project)
        with contextlib.suppress(Exception):
            from ..providers.qemu import VM
            f.busy = sum(1 for i in guests.instances(name, layout) if VM(guests.load(f"{name}/{i}", layout), layout).running())
        out.append(f)
    return sorted(out, key=Fit.order)


def _layer_built(w: Want, g, layout: config.Layout, project) -> bool:
    """Whether what goes on the machine for this target is built there already: its environment's
    layer, else the project's (or nothing to build)."""
    from ..containers import envs
    from . import layers, prepare, vmenvs
    if w.env:
        try:
            reqs = [lv["request"] for lv in envs.levels_of(w.env, None, project)]   # a stack: each level on the one below
        except ValueError:
            return False
        key = vmenvs.chain_key(g, reqs)
        return bool(key and layers.layer_at(layout, g.name, key))
    key = prepare.key_for(project, g) if project else None
    return key is None or bool(layers.project_layer(layout, g.name, key))


def node_fits(w: Want, layout: config.Layout, view=None) -> list[Fit]:
    """Machines that fit on the computers this one uses (each asked once)."""
    from . import vmenvs
    view = view or vmenvs.NodeView(layout)
    out = []
    for n in nodes.all_nodes(layout):
        if w.node and n.name != w.node:
            continue
        t = view.of(n.name)
        if isinstance(t, str):
            continue
        for v in t.get("vms") or []:
            if (v.get("catalog") != w.blueprint or v.get("physical") or not v.get("image") or v.get("plain")
                    or v.get("install") == "bootstrap"):
                continue
            if w.desktop and (v.get("desktop") or "") != w.desktop:
                continue
            if w.arch and (v.get("arch") or "x86_64") != w.arch:
                continue
            if w.memory and int(v.get("mem_mb") or 0) < size_mb(w.memory):
                continue
            f = Fit(f"{n.name}/{v['guest']}", node=n.name, image=str(v.get("image") or ""),
                    busy=sum(1 for i in v.get("instances") or [] if i.get("running")))
            if w.env:
                with contextlib.suppress(Exception):
                    from ..containers import envs
                    req = envs.top_request(w.env)
                    f.layer_built = any(x.get("tools") == req for x in v.get("layers") or [])
            out.append(f)
    return sorted(out, key=Fit.order)


def fits(w: Want, layout: config.Layout, project=None, view=None) -> list[Fit]:
    """The machines that fit, best first: this computer's, then (when none here fits, or the target
    names a computer) the others'."""
    here = [] if w.node else local_fits(w, layout, project)
    return here or node_fits(w, layout, view)


def build_hint(w: Want) -> str:
    """What `wjtest targets --build` would add for it."""
    entry = machines.catalog().get(w.blueprint) or {}
    if entry.get("os") == "macos":
        from ..host import hostos
        if not hostos.MACOS:
            return f"{w.blueprint} is built on a Mac: add it on a Mac node (wjtest node list)"
    desk = f" with {w.desktop}" if w.desktop else ""
    return f"wjtest targets --build adds {w.blueprint}{desk} and builds it (20 to 60 min, 10 to 30 GB)"


# ---- names as the commands take them -----------------------------------------------------------

@dataclass
class Picked:
    spec: str                 # what the command takes now
    want: Want | None = None  # None: it was a name, left as it was
    fit: Fit | None = None


def concrete(spec: str, layout: config.Layout, project=None, *, say=True) -> Picked:
    """A name as the commands took it before (--on): a target of the project
    by name, a description or a bare blueprint becomes the machine that fits it (<env>@vm:<machine>
    with an environment); anything else is left as it is. ui.die() when nothing fits."""
    w = by_name(project, spec) if project else None
    if w is None and is_description(spec):
        w = parse(spec, layout)
    if w is None:
        w = _bare_blueprint(spec, layout)
        if w is None:
            return Picked(spec)
    found = fits(w, layout, project)
    if not found:
        ui.die(f"{w.label}: no machine here fits ({w.short}). {build_hint(w)}")
    f = found[0]
    if say:
        more = f" (one of {len(found)})" if len(found) > 1 else ""
        ui.log(f"{w.label}: on {f.ref}{more}")
    out = f"{w.env}@vm:{f.ref}" if w.env else f.ref
    return Picked(out, w, f)


def _bare_blueprint(spec: str, layout: config.Layout) -> Want | None:
    """A name that's no machine, alias, Docker target or environment place here, but a blueprint
    of VMs: as <blueprint> would be. With an environment: <env>@<blueprint>."""
    from . import aliases
    from ..providers.container import TARGETS
    env, at, place = spec.rpartition("@")
    if place.startswith(("vm:", "docker:", "image:", "host")) or "/" in place:
        return None
    if place in machines.names() or place in TARGETS or place in aliases.layer_aliases():
        return None
    try:
        if aliases.resolve(place, "vm") in machines.names() or aliases.resolve(place, "docker") in TARGETS:
            return None
    except ui.Fatal:                       # an alias of another kind: as it was
        return None
    if place not in machines.catalog():
        return None
    return check(Want(blueprint=place, env=env if at else "", spec=spec))


def apply_session(want: Want | None, vm) -> None:
    """The target's session (x11, wayland) in a VM just started, when it says one."""
    if not want or not want.session or vm.g.windows or vm.g.macos:
        return
    if (vm.g["GUEST_SESSION_DEFAULT"] or "") == want.session:
        return
    ui.log(f"{vm.g.ref}: switching to its {want.session} session")
    vm.session(want.session)


# ---- two of the same ------------------------------------------------------------------------------

def same_as(name: str) -> list[str]:
    """Other machines here from the same blueprint, desktop and arch."""
    defs = machines.definitions()
    if name not in defs or not defs[name][0].get("from"):
        return []
    mine = defs[name][0]
    key = lambda d: (d.get("from"), d.get("desktop") or "", d.get("arch") or "x86_64")      # noqa: E731
    return sorted(n for n, (d, _) in defs.items() if n != name and d.get("kind") != "ssh" and d.get("from")
                  and key(d) == key(mine))
