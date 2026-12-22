"""wjtest machine / image / targets."""

from __future__ import annotations

import sys


from .. import config
from ..catalog import guests, layers, machines
from .. import ui, util
from ..project import Project


def _builder(local: bool):
    """Runs `vm <argv>`: here with --local, else as a wjtestd job (followed)."""
    if local:
        from .dispatch import vm
        return lambda argv, layout: vm(argv[1:], layout)
    from ..client import Client

    def run(argv, layout):
        return Client(layout).ensure().run_job(argv)
    return run


def _read_password() -> str:
    """A password from the terminal (asked twice), or the first line of stdin when piped."""
    import getpass
    if not sys.stdin.isatty():
        return sys.stdin.readline().rstrip("\n")
    pw = getpass.getpass("tester's password: ")
    if getpass.getpass("again: ") != pw:
        ui.die("they differ")
    return pw


def password(args: list[str], layout: config.Layout) -> int:
    """wjtest machine password <machine> [computer | default | random | own]
       wjtest machine password --computer [default | random | own]

    tester's password (catalog/passwords.py): with no choice, what the machine
    has and what its next setup gets; a choice applies from its next setup (Update setup:
    wjtest vm setup <machine>). "own" asks for the password (or reads it from stdin)."""
    from ..catalog import aliases, passwords
    usage = "wjtest machine password <machine> [computer|default|random|own] | --computer [default|random|own]"
    if not args:
        ui.die(usage)
    try:
        if args[0] == "--computer":
            if len(args) == 1:
                print(f"this computer's machines: {passwords.node_mode()}")
                return 0
            mode = args[1]
            passwords.set_node(mode, _read_password() if mode == "own" else None)
            ui.log(f"this computer's machines: {mode}, from each one's next setup (wjtest vm setup <machine>)")
            return 0
        name = aliases.resolve(args[0], "vm")
        if name not in machines.names():
            ui.die(f"no machine {args[0]}")
        if machines.is_physical(name):
            ui.die(f"{name} is a physical machine: its account and password are its own")
        if len(args) > 1:
            mode = args[1]
            passwords.set_machine(name, mode, _read_password() if mode == "own" else None)
        g = guests.load(name, layout)
        has = passwords.recorded(g.image())
        will, source = passwords.resolve(name)
        print(f"user      {passwords.USER}")
        print(f"password  {has if has is not None else '(not built yet)'}")
        if has is None or has != will:
            print(f"next      {will}   (from {source}; {'its build' if has is None else f'wjtest vm setup {name}'} applies it)")
        return 0
    except ValueError as e:
        ui.die(f"password: {e}")


def machine(rest: list[str], layout: config.Layout, *, local: bool = False) -> int:
    sub = rest[0] if rest else "list"
    args = rest[1:]
    if sub == "available":
        return available()
    if sub in ("alias", "unalias", "aliases"):
        # Nicknames of the machines (aliases.py): wjtest machine alias <machine> <name>...
        from ..catalog import aliases
        if sub == "alias" and len(args) >= 2:
            name = aliases.resolve(args[0], "vm")
            if name not in machines.names():
                ui.die(f"no machine {args[0]}")
            for n in args[1:]:
                aliases.set_alias(n, name)
            ui.log(f"{name}: {', '.join(aliases.of(name))}")
        elif sub == "unalias" and args:
            for n in args:
                aliases.remove(n)
        elif sub == "aliases":
            if not machines.names():
                ui.log("no machines yet")
            for m in machines.names():
                print(f"{m:<28} {', '.join(aliases.of(m)) or '-'}")
        else:
            ui.die("wjtest machine alias <machine> <name>... | unalias <name>... | aliases")
        return 0
    if sub == "password":
        return password(args, layout)
    if sub == "list":
        p = util.Parser(prog="wjtest machine list")
        p.add_argument("--node", metavar="NAME", help="another computer's machines (a node's name, as wjtest node list shows)")
        a = p.parse_args(args)
        return list_node_machines(a.node, layout) if a.node and a.node != "local" else list_machines(layout)
    if sub == "show":
        if not args:
            ui.die("wjtest machine show <name>")
        return show(args[0], layout)
    if sub == "add":
        p = util.Parser(prog="wjtest machine add")
        p.add_argument("entry", nargs="?", help="a blueprint (wjtest blueprint list), or custom")
        p.add_argument("--blueprint", help="the blueprint to make it from (the same as naming it first)")
        p.add_argument("--desktop")
        p.add_argument("--name")
        p.add_argument("--memory", help="e.g. 6G")
        p.add_argument("--disk", help="e.g. 40G")
        p.add_argument("--cpus")
        p.add_argument("--theme", choices=["light", "dark"], help="its desktop's theme (default: the desktop's own)")
        p.add_argument("--background", metavar="#RRGGBB|picture", help="a solid background colour (default: #2b3440, which VNC sends far faster than a "
                            "picture), or picture: the desktop's own")
        p.add_argument("--by-hand", action="store_true",
                       help="macOS: set it up manually on its install screen (Setup Assistant), not typed by wjtest")
        p.add_argument("--alias", action="append", default=[], metavar="NAME",
                       help="a custom short name for it, accepted wherever it's named (again for more)")
        p.add_argument("--no-build", action="store_true", help="only write the definition")
        g = p.add_argument_group("custom")
        g.add_argument("--image", help="cloud image URL")
        g.add_argument("--family", choices=["apt", "dnf"])
        g.add_argument("--desktop-packages", help="packages that install the desktop, space-separated")
        g.add_argument("--dm", choices=["gdm", "gdm3", "sddm", "plasmalogin", "lightdm"])
        g.add_argument("--x11", help="X11 session name (/usr/share/xsessions/<name>.desktop)")
        g.add_argument("--wayland", help="Wayland session name")
        g.add_argument("--desc")
        p.add_argument("--arch", choices=["x86_64", "aarch64"],
                       help="the guest's CPU (default: this machine's when the blueprint has an image for it)")
        a = p.parse_args(args)
        a.entry = a.entry or a.blueprint or ui.die("wjtest machine add <blueprint> (wjtest blueprint list)")
        custom = None
        if a.entry == "custom":
            if not (a.image and a.family and a.desktop_packages and a.dm and (a.x11 or a.wayland)):
                ui.die("a custom machine needs --name, --image, --family, --desktop-packages, --dm and "
                       "--x11 and/or --wayland")
            desk = {"packages": a.desktop_packages.split(), "dm": a.dm,
                    "default": "x11" if a.x11 else "wayland"}
            if a.x11:
                desk["x11"] = a.x11
            if a.wayland:
                desk["wayland"] = a.wayland
            custom = {"desc": a.desc or a.name, "install": "cloud-image", "family": a.family,
                      "image_url": a.image, "disk": a.disk or "32G", "desktop": desk}
        name, path = machines.add(a.entry, desktop=a.desktop, name=a.name, memory=a.memory,
                                  disk=None if custom else a.disk, cpus=a.cpus, custom=custom, arch=a.arch,
                                  theme=a.theme, background=a.background, by_hand=a.by_hand)
        ui.log(f"machine {name}: {path}")
        from ..catalog import targets as tg
        if same := tg.same_as(name):
            ui.warn(f"{', '.join(same)} {'is' if len(same) == 1 else 'are'} built from that already. A second is only "
                    "useful with other hardware: one machine runs many VMs at once")
        if a.alias:
            from ..catalog import aliases
            for n in a.alias:
                aliases.set_alias(n, name)
        if a.no_build:
            ui.log(f"build it with: wjtest vm create {name}")
            return 0
        return _builder(local)(["vm", "create", name], layout)
    if sub == "remove":
        p = util.Parser(prog="wjtest machine remove")
        p.add_argument("name")
        p.add_argument("--images", action="store_true", help="also delete its images, layers and instances")
        a = p.parse_args(args)
        if a.name not in machines.names():
            ui.die(f"no machine {a.name}")
        g = guests.load(a.name, layout)
        has = [d for d in (g.images_dir, layout.instances / a.name, layout.layers / a.name) if d.exists()]
        if has and not a.images:
            ui.die(f"{a.name} has disks ({', '.join(map(str, has))}); --images deletes them too")
        if has:
            rc = _builder(local)(["vm", "rm", a.name], layout)
            if rc:
                return rc
        path = machines.remove(a.name)
        if path:
            ui.log(f"removed {path}")
        return 0
    ui.die("wjtest machine available|add|list|show|remove|alias|unalias|aliases")


def available() -> int:
    cat = machines.catalog()
    print(f"{'ENTRY':<16} {'INSTALL':<12} {'FAMILY':<7} {'DESKTOPS':<22} {'TRIED':<11} DESCRIPTION")
    for name, e in sorted(cat.items()):
        desks = ",".join(e.get("desktops", {})) or "-"
        print(f"{name:<16} {e.get('install', '-'):<12} {e.get('family', '-'):<7} {desks:<22} "
              f"{e.get('verified', '-'):<11} {e.get('desc', '')}")
        if e.get("notes"):
            print(f"{'':<16} note: {' '.join(e['notes'].split())}")
    print("\nwjtest machine add <entry> --desktop <desktop>   (TRIED: last built and checked with wjtest)")
    return 0


def _state(g: guests.Guest) -> tuple[str, str]:
    if g.physical:
        return "physical", "-"
    image = g.image()
    if not image:
        return "not built", "-"
    return image.name, "flat" if layers.is_flat(image) else "layered"


def list_node_machines(node: str, layout: config.Layout) -> int:
    """`machine list --node NAME`: that computer's machines, as it tells them (read-only: the
    same answer `wjtest locations` shows), each with whether a lease could start there now."""
    from ..catalog import placement
    from ..client import Client
    c = Client(layout).ensure()
    known = [n["name"] for n in c.request("GET", "/nodes", timeout=10)]
    if node not in known:
        ui.die(f"no node {node} (nodes: {', '.join(known) or 'none: wjtest pair <host>'})")
    loc = next(x for x in placement.locations(c) if x.name == node)
    if not loc.online:
        ui.die(f"{node} doesn't answer: {loc.error}")
    rows = [m for m in loc.info.get("machines", []) if m.get("defined")]
    ui.emit([{k: m.get(k) for k in ("name", "built", "os", "arch", "desc", "can_start", "reason", "physical")} for m in rows])
    if not rows:
        print(f"{node} has no machines")
        return 0
    print(f"{'MACHINE':<22} {'OS':<8} {'BUILT':<6} {'LEASE NOW':<34} DESCRIPTION")
    for m in rows:
        now = "yes" if m.get("can_start") else m.get("reason") or "no"
        print(f"{m['name']:<22} {m.get('os', ''):<8} {'yes' if m.get('built') else 'no':<6} {now[:34]:<34} {m.get('desc', '')}")
    print(f"\nlease one: wjtest lease {node}/<machine>")
    return 0


def list_machines(layout: config.Layout) -> int:
    defs = machines.definitions()
    if not defs:
        print("no machines yet: wjtest machine available lists what can be added (wjtest machine add <entry>)")
        return 0
    print(f"{'MACHINE':<22} {'FROM':<22} {'IMAGE':<12} {'LAYOUT':<8} {'LAYERS':<7} {'INST':<5} DESCRIPTION")
    for name in sorted(defs):
        g = guests.load(name, layout)
        frm = g["GUEST_CATALOG"] + (f"/{g['GUEST_DESKTOP_NAME']}" if g["GUEST_DESKTOP_NAME"] else "")
        image, lay = _state(g)
        n_layers = len(layers.project_layers(layout, name))
        n_inst = len(guests.instances(name, layout))
        print(f"{name:<22} {frm:<22} {image:<12} {lay:<8} {n_layers:<7} {n_inst:<5} {g.desc}")
    print("\nwjtest machine available lists what can be added.")
    return 0


def show(name: str, layout: config.Layout) -> int:
    defs = machines.definitions()
    if name not in defs:
        ui.die(f"no machine {name}")
    g = guests.load(name, layout)
    print(f"{name}: {g.desc}")
    print(f"  defined in {defs[name][1]}")
    for k, v in sorted(g.conf.items()):
        if v and k not in ("GUEST_DESC",):
            print(f"  {k.removeprefix('GUEST_').lower():<20} {v.replace(chr(10), '; ')}")
    if g.images_dir.is_dir():
        current = g.image()
        print("  images:")
        for v in layers.versions(g.images_dir):
            setup = layers.setup_of(v)
            state = "current" if current and v == current else ""
            if not (v / "base.qcow2").exists():
                state = "failed"
            lay = f"base {util.du(v / 'base.qcow2')}" if (v / "base.qcow2").exists() else "no base"
            if setup:
                lay += f" + setup {util.du(setup.disk)}"
            elif (v / "setup.failed").exists():
                lay += " (setup failed: wjtest vm setup)"
            print(f"    {v.name:<14} {state:<8} {lay}")
    pls = layers.project_layers(layout, name)
    if pls:
        print("  project layers:")
        for x in pls:
            stale = "" if g.image() and x.image == g.image().name else " (on an older image)"
            print(f"    {x.key:<30} {util.du(x.disk):<6} built {x.meta.get('built', '?')}{stale}")
    for inst in guests.instances(name, layout):
        gi = guests.load(f"{name}/{inst}", layout)
        m = gi.instance_meta()
        if not gi.disk.exists():
            print(f"  instance {inst}: not created (made on its next start)")
        elif m:
            print(f"  instance {inst}: on {m.get('layer', '?')} ({m.get('image', '?')})")
        else:
            print(f"  instance {inst}: not recorded (no instance.json)")
    return 0


def image(rest: list[str], layout: config.Layout) -> int:
    sub = rest[0] if rest else "list"
    if sub == "list":
        for name in machines.names():
            g = guests.load(name, layout)
            if g.images_dir.is_dir() or (layout.layers / name).is_dir():
                show(name, layout)
        return 0
    if sub == "gc":
        dry = "--dry-run" in rest
        total = 0
        for name in machines.names():
            for path, why in layers.gc(layout, name, dry_run=dry):
                total += 1
                ui.log(f"{'would remove' if dry else 'removed'} {path} ({why})")
        from .. import hostenvs                      # environments on this computer: the same rule
        for path, why in hostenvs.gc(layout, dry_run=dry):
            total += 1
            ui.log(f"{'would remove' if dry else 'removed'} {path} ({why})")
        if not total:
            ui.log("nothing to remove")
        return 0
    if sub == "rm":
        ui.die("wjtest image rm goes through wjtestd (its checks for leased and running VMs): leave out --local")
    ui.die("wjtest image list|gc [--dry-run] | rm <machine> <version> [--with] | push <node> <machine>")


# ---- a project's targets ---------------------------------------------------------------------

def target_machines(proj: Project) -> list[str]:
    t = proj.section("targets")
    out = []
    for k, v in t.items():
        if k in ("containers", "groups", "networks", "reuse", "local"):
            continue   # Docker's: wjtest test (container_rows below); settings, not targets
        for x in (v if isinstance(v, list) else [v]):
            x = str(x)
            if ":" in x and not x.startswith("qemu:"):
                continue   # container:, host:, tart:
            out.append(x.removeprefix("qemu:"))
    return out


# A target's state, in one word: ready (nothing to wait for), to build (built at its first use,
# on its own), missing (nothing here fits: --build adds it), or what's wrong (red).
_STATE_COLOR = {"ready": "32", "to build": "33"}


def targets(proj: Project, layout: config.Layout, build: bool = False) -> int:
    """`wjtest targets`: the project's containers and machines, a row each: its name (what `wjtest
    test` takes), its state, what it runs on here, and a detail."""
    items, missing = target_items(proj, layout)
    if not items:
        ui.die(f"no machines or containers in [targets] of {proj.root / 'wjtest.toml'}")
    rows = [r for r, _ in items]
    ui.emit({"targets": rows})
    print_targets(rows)
    print()
    sys.stdout.flush()
    if missing and build:
        for w in missing:
            build_target(w, layout)
    elif missing:
        what = ", ".join(f"{w.blueprint}{f' ({w.desktop})' if w.desktop else ''}" for w in missing)
        ui.log(f"nothing here fits {len(missing)} of them: wjtest targets --build adds {what} "
               f"and builds {'it' if len(missing) == 1 else 'them'} (each 20 to 60 min, 10 to 30 GB)")
    ui.log("wjtest test <name> tests one; wjtest test --all, every one; wjtest test, pick from this list")
    return 0


def target_items(proj: Project, layout: config.Layout) -> tuple[list[tuple[dict, object]], list]:
    """[targets], a (row, target) each in the order `wjtest targets` shows them: the containers,
    then the machines (by what they need, then by name). target: what `wjtest test` takes (a
    container's name, a machine's name or its targets.Want). And the Wants nothing here fits."""
    from ..catalog import targets as tg
    names, wants = [], []
    for it in tg.project_targets(proj):
        w = it if isinstance(it, tg.Want) else tg._bare_blueprint(it, layout)
        (wants if w else names).append(w or it)
    items: list[tuple[dict, object]] = [({"kind": "container", "name": r["name"], "state": "ready" if r["state"] == "built" else r["state"],
                                          "on": r["image"], "detail": r["note"]}, r["name"]) for r in container_rows(proj)]
    missing = []
    for w in wants:
        row, fits = want_row(w, proj, layout)
        items.append((row, w))
        if not fits:
            missing.append(w)
    items += [(machine_row(n, proj, layout), n) for n in names]
    from ..mobile import projectapp
    items += [(projectapp.target_row(d, layout, proj), d) for d in projectapp.project_devices(proj)]
    from ..run import groups, networks
    from .testcmd import project_groups
    for n in project_groups(proj):
        if n.kind == "network":
            t = networks.defined(proj)[n]
            items.append(({"kind": "network", "name": str(n), "state": "ready" if t.get("test") else "no test",
                           "on": ", ".join(t.get("members") or []) or "-", "detail": ""}, n))
            continue
        t = groups.defined(proj)[n]
        items.append(({"kind": "group", "name": str(n), "state": "ready" if t.get("test") else "no test", "on": str(t.get("on", "-")),
                       "detail": f"{t.get('count', 1)} nodes"}, n))
    return items, missing


def print_targets(rows: list[dict], numbered: bool = False) -> None:
    """The rows as one table, a section for the containers and one for the machines, its columns
    as wide as what's in them (the same for both sections). numbered: each row's number in front,
    from 1 (`wjtest test` asks which)."""
    out = sys.stdout
    bold, dim, end = ui._c("1", out), ui._c("2", out), ui._c("0", out)
    wn = max(len(r["name"]) for r in rows) + 3
    ws = max(len(r["state"]) for r in rows) + 3
    wo = max([len(r["on"]) for r in rows if r["detail"]] or [0]) + 3
    wi = len(str(len(rows))) + 2 if numbered else 0
    nums = {id(r): i for i, r in enumerate(rows, 1)}
    first = True
    for kind, title, on in (("container", "Containers", "IMAGE"), ("machine", "Machines", "ON"),
                            ("device", "Android devices", "ON"), ("group", "Groups", "ON"), ("network", "Networks", "GROUPS")):
        part = [r for r in rows if r["kind"] == kind]
        if not part:
            continue
        if not first:
            print()
        first = False
        print(f"{bold}{title:<{wn + 2 + wi}}{end}{dim}{'STATE':<{ws}}{on}{end}")
        for r in part:
            color = ui._c(_STATE_COLOR.get(r["state"], "31"), out)
            on_txt = f"{r['on']:<{wo}}" if r["detail"] else r["on"]
            num = f"{nums[id(r)]:>{wi - 2}}  " if numbered else ""
            print(f"  {num}{r['name']:<{wn}}{color}{r['state']:<{ws}}{end}{on_txt}{dim}{r['detail']}{end}".rstrip())


def want_row(w, proj: Project, layout: config.Layout) -> tuple[dict, bool]:
    """A target by what it needs: its row, and whether a machine here fits."""
    from ..catalog import targets as tg
    found = tg.fits(w, layout, proj)
    if not found:
        return {"kind": "machine", "name": w.label, "state": "missing", "on": "-", "detail": "no machine here fits"}, False
    f = found[0]
    detail = ["its layer is built" if f.layer_built else "its layer is built at first use"]
    if len(found) > 1:
        detail.append(f"{len(found) - 1} more fit")
    if f.busy:
        detail.append(f"{f.busy} running")
    if w.session:
        detail.append(f"{w.session} session at start")
    return {"kind": "machine", "name": w.label, "state": "ready" if f.layer_built else "to build",
            "on": f.ref, "detail": " · ".join(detail)}, True


def machine_row(name: str, proj: Project, layout: config.Layout) -> dict:
    """A target named as a machine, an environment on one, or a machine on a node."""
    from ..catalog import prepare, vmenvs
    from ..providers.qemu import VM
    row = {"kind": "machine", "name": name, "state": "ready", "on": name, "detail": ""}
    x = vmenvs.parse(name, layout, proj)
    if x:
        return {**row, **env_state(x, proj, layout)}
    remote = remote_target(proj, name, layout)
    if remote:
        return {**row, **remote}
    if name not in machines.names():
        return {**row, "state": "not added", "on": "-", "detail": "wjtest machine available, wjtest machine add"}
    g = guests.load(name, layout)
    if g.physical:
        return {**row, "detail": f"a real computer, no layers · {'held' if VM(g, layout).running() else 'free'}"}
    if not g.image():
        return {**row, "state": "not built", "detail": f"wjtest vm create {name}"}
    key = prepare.key_for(proj, g)
    built = key is None or bool(layers.project_layer(layout, name, key))
    detail = ["no layer needed" if key is None else "its layer is built" if built else "its layer is built at first use"]
    if VM(g, layout).running():
        detail.append("running")
    if g.disk.exists() and key and g.instance_meta().get("layer") != key:
        detail.append("its VM is on an older layer")
    return {**row, "state": "ready" if built else "to build", "detail": " · ".join(detail)}


def build_target(w, layout: config.Layout) -> str | None:
    """Adds a machine for a target nothing fits, and builds it as a job of wjtestd's."""
    import os

    from ..host import hostos
    from ..catalog import targets as tg
    from ..client import Client
    entry = machines.catalog()[w.blueprint]
    if entry.get("os") == "macos" and not hostos.MACOS:
        ui.warn(f"{w.label}: {tg.build_hint(w)}")
        return None
    if not w.desktop and len(entry.get("desktops") or {}) > 1:
        ui.warn(f"{w.label}: which desktop? Say it in the target ({w.blueprint}+{'|'.join(entry['desktops'])})")
        return None
    base = name = machines.default_name(w.blueprint, w.desktop or None)
    n = 1
    defs = machines.definitions()
    while name in defs and tg.why_not(w, name, layout) != "not built":
        n += 1
        name = f"{base}-{n}"
    if name not in defs:
        machines.add(w.blueprint, desktop=w.desktop or None, name=name, memory=w.memory or None,
                     disk=w.disk or None, arch=w.arch or None)
        ui.log(f"{w.label}: added machine {name}")
    job = Client(layout).ensure().request("POST", "/jobs", {"argv": ["vm", "create", name], "env": dict(os.environ)})
    ui.log(f"{w.label}: building {name} ({job['id']}: wjtest job {job['id']} shows it; 20 to 60 min)")
    return name


def env_state(n, proj: Project, layout: config.Layout) -> dict:
    """A [targets] row's state for a name that means a layer of a machine (vmenvs.py)."""
    from ..catalog import layers, prepare, vmenvs
    if n.node:
        return {"state": "ready", "on": f"{n.node}/{n.machine}", "detail": f"its layers are built on {n.node}"}
    if n.machine not in machines.names():
        return {"state": "not added", "on": "-", "detail": f"no machine {n.machine} here"}
    g = guests.load(n.machine, layout)
    if not g.image():
        return {"state": "not built", "on": n.machine, "detail": f"wjtest vm create {n.machine}"}
    key = n.layer or vmenvs.key_for(g, n.request)
    there = bool(key and layers.layer_at(layout, n.machine, key))
    if there and prepare.section(proj, g):
        key = prepare.key_for(proj, g, key, layout) or key
        there = bool(layers.layer_at(layout, n.machine, key))
    return {"state": "ready" if there else "to build", "on": n.machine,
            "detail": "its layers are built" if there else "its layers are built at first use"}


def container_rows(proj: Project) -> list[dict]:
    """The project's containers ([targets] containers, container:<name>): what each name resolves
    to here, built or not, and whether it's an alias of this computer's."""
    import contextlib

    from ..containers import envs
    from .. import toolsets, util
    from ..providers import container as cp
    out = []
    e = util.engine()
    for n in cp.project_containers(proj):
        try:
            r = envs.resolve(n, proj)
        except ui.Fatal as ex:
            out.append({"name": n, "state": "unknown", "image": "-", "note": str(ex)})
            continue
        if r.kind == "setup":
            img, built = cp.image_name(r.target), bool(e and cp.image_id(e, cp.image_name(r.target)))
        elif r.image:
            img, built = (envs.tag(r.key) if r.key else r.image[:19]), bool(e and cp.image_id(e, r.image))
        else:
            img, built = "a tools layer", False
            if e and cp.image_id(e, cp.image_name(r.target)):
                # Its key once its setup is there: built if that layer is.
                with contextlib.suppress(Exception):
                    sysm = cp.blueprint(r.target).manifest.get("system", {})
                    k = envs.key(cp.image_id(e, cp.image_name(r.target)),
                                 envs.spec(r.request or {}, sysm.get("family", "apt"), str(sysm.get("distro", "")), toolsets.build_arch()))
                    img, built = envs.tag(k), bool(cp.image_id(e, envs.tag(k)))
        out.append({"name": n, "state": "built" if built else "to build", "image": img,
                    "note": r.note or ("" if r.via in ("target", "env") else f"via {r.via}")})
    return out


def remote_target(proj: Project, name: str, layout: config.Layout) -> dict | None:
    """A [targets] row's state for a machine on a node (<node>/<machine>); None if it isn't one."""
    from ..sharing import nodes
    from ..catalog import prepare
    from ..sharing import remotevm
    from ..client import Client, DaemonError
    node, machine = nodes.split(name, layout)
    if not node:
        return None
    c = Client(layout).ensure()
    try:
        g = remotevm.load(name, layout, c, instance=False)
    except ui.Fatal as e:
        return {"state": "unavailable", "on": "-", "detail": str(e)}
    if not g.built():
        return {"state": "not built", "on": name, "detail": f"on {node}"}
    key = prepare.key_for(proj, g)
    built = key is None
    if key:
        try:
            c.request("GET", f"/nodes/{node}/layers/{machine}/{key}")
            built = True
        except DaemonError:
            pass
    lay = "no layer needed" if key is None else "its layer is built" if built else "its layer is built at first use"
    return {"state": "ready" if built else "to build", "on": name,
            "detail": f"a real computer, no layers (on {node})" if getattr(g, "physical", None) else f"{lay} (on {node})"}
