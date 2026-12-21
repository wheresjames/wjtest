"""Container layers and their names from the CLI:

    wjtest container tools <name> <toolset>... [--packages "a b"] [--env ENV]
                                         a tools layer on a target (or on any name: an alias, an
                                         <env>@<target>); --env keeps the request as this
                                         computer's [envs.ENV] on the target
    wjtest container tools --list        the tools layers here: key, target, toolsets, users, state
    wjtest container tools --update KEY  built again with fresh indexes (same key)
    wjtest container tools --rebuild KEY
                                         its request on its target's current setup (a new key)
    wjtest container tools --rm KEY [--force]
    wjtest container save <container> [--alias NAME] [--name N]
                                         a container saved as a layer (a tweak)
    wjtest alias list | set <name> <value> | rm <name> | log [name]
    wjtest env list | set <name> [toolset...] [--packages "a b"] [--on TARGET] |
    wjtest env on|off <name> <target> | rename <name> <new name> | rm <name>
                                         this computer's environments ([envs] in config.toml);
                                         --on puts it on that target (vm:<machine>: a VM)
"""

from __future__ import annotations

import datetime


from .. import ui, util

TOOLS_USAGE = ("wjtest container tools <name> <toolset>... [--packages \"a b\"] [--env ENV] | --list | "
               "--update KEY | --rebuild KEY | --rm KEY [--force]")


def tools(argv: list[str]) -> int:
    from ..catalog import aliases
    from ..containers import envs
    from ..providers import container as cp
    p = util.Parser(prog="wjtest container tools", description=TOOLS_USAGE)
    p.add_argument("name", nargs="?", default="")
    p.add_argument("toolsets", nargs="*")
    p.add_argument("--packages", default="", help="other packages, by the image's family's names")
    p.add_argument("--env", default="", help="keep the request as this computer's [envs.ENV], named ENV")
    p.add_argument("--list", action="store_true")
    p.add_argument("--update", default="", metavar="KEY")
    p.add_argument("--rebuild", default="", metavar="KEY")
    p.add_argument("--rm", default="", metavar="KEY")
    p.add_argument("--force", action="store_true")
    a = p.parse_args(argv)
    e = util.need_engine()
    if a.list:
        rows = envs.listing(e)
        if not any(rows.values()):
            print("no tools layers here")
        for t, rs in sorted(rows.items()):
            for r in rs:
                state = [s for s, on in (("outdated", r.get("outdated")), ("on an old setup", r.get("on_old_setup")),
                                         (f"superseded by {r.get('superseded')}", r.get("superseded")),
                                         ("older image", not r["current"])) if on]
                users = ", ".join(f"{u['kind']} {u['name']}" for u in r["users"]) or "nothing"
                print(f"{r['key']}  {t:<26} {' '.join(r['toolsets']) or '-':<34} used by {users}"
                      + (f"  ({'; '.join(state)})" if state else ""))
                for tw in r["tweaks"]:
                    print(f"  └ {tw['image']}  {tw['name']}  used by {', '.join(u['name'] for u in tw['users']) or 'nothing'}")
        return 0
    if a.update or a.force:                      # Get newer packages: versions like 4.4.* looked up again
        from ..catalog import toolversions
        toolversions.forget()
    if a.update:
        rec = envs.record(a.update) or ui.die(f"no tools layer {a.update} recorded here")
        parent = rec["parent"] if cp.image_id(e, rec["parent"]) else ui.die(
            f"tools layer {a.update}'s parent is gone: --rebuild {a.update} builds it on the current setup")
        envs.ensure(e, parent, rec["target"], rec.get("request") or {}, update=True,
                    have=(rec.get("spec") or {}).get("have", ()), below=rec.get("below"))
        return 0
    if a.rebuild:
        new = envs.rebuild_on_current(e, a.rebuild)
        ui.log(f"{a.rebuild} -> {new['key']}")
        return 0
    if a.rm:
        for x in envs.remove(e, a.rm, force=a.force):
            ui.log(f"removed {x}")
        return 0
    if not a.name:
        ui.die(TOOLS_USAGE)
    req = {"toolsets": a.toolsets, "packages": a.packages.replace(",", " ").split()}
    if envs.empty(req):
        # A name that says its tools itself (an environment, its alias, <env>@<target>): built as it says.
        r = envs.resolve(a.name)
        if r.kind != "tools":
            ui.die("which toolsets (or --packages)? " + " ".join(envs.toolsets.catalog()))
        r = envs.build(r)
        print(r.image)
        return 0
    if a.env:
        aliases.check_name(a.env)             # before a long build, not after it
    r = envs.build(envs.resolve(a.name))
    rec = envs.ensure(e, r.image, r.target, req)
    print(envs.tag(rec["key"]))
    if a.env:
        if r.kind != "setup":
            ui.die(f"--env: an environment goes on a target's setup ({r.target}), not on {a.name}")
        envs.set_user_env(a.env, req)
        envs.place(a.env, r.target)
        envs.build(envs.resolve(f"{a.env}@{r.target}"))
        ui.log(f"{a.env} is on {r.target}: run it as {a.env}@{r.target}")
    return 0


def vm_tools(argv: list[str], local: bool = False) -> int:
    """A tools layer on a Linux or Windows VM (vmenvs.py), by a name that says its tools, or with the
    toolsets given."""
    from ..catalog import aliases
    from .. import config
    from ..containers import envs
    from ..catalog import guests
    from ..sharing import nodes
    from .. import project
    from ..catalog import vmenvs
    p = util.Parser(prog="wjtest vm tools")
    p.add_argument("name", nargs="?", default="", help="<env>@vm:<machine>, an alias of one, or a machine")
    p.add_argument("toolsets", nargs="*")
    p.add_argument("--packages", default="", help="other packages, by the machine's family's names")
    p.add_argument("--env", default="", help="keep the tools as this computer's [envs.ENV], named ENV")
    p.add_argument("--force", action="store_true", help="build it again even if it exists")
    p.add_argument("--rebuild", default="", metavar="MACHINE/KEY",
                   help="an environment's layer built again from what it recorded (its tools; the names it was "
                        "built for), on the machine's current setup and today's wjtest: the layer in its place")
    a = p.parse_args(argv)
    layout = config.Layout()
    if a.rebuild:
        machine, _, key = a.rebuild.partition("/")
        if not key or a.name or a.toolsets or a.packages or a.env:
            ui.die("wjtest vm tools --rebuild <machine>/<key>, alone")
        c = None
        if not local:
            from ..client import Client
            c = Client(layout).ensure()
        new = vmenvs.rebuild(layout, aliases.resolve(machine, "vm"), key, c)
        ui.log(f"{key}: up to date already" if new == key else f"{key} -> {new}")
        print(new)
        return 0
    if not a.name:
        ui.die("wjtest vm tools <env>@vm:<machine> | <machine> <toolset>... | --rebuild <machine>/<key>")
    if a.force:                                  # versions asked as 4.4.*: looked up again
        from ..catalog import toolversions
        toolversions.forget()
    req = {"toolsets": a.toolsets, "packages": packages_arg(a.packages)}
    n = vmenvs.parse(a.name, layout, project.find())
    if n and not envs.empty(req):
        ui.die(f"{a.name} says its tools itself: name a machine to choose others")
    if not n:
        if envs.empty(req):
            if not vmenvs.is_machine(a.name.removeprefix("vm:")):
                envs.need_full_name(a.name, "a machine", kind="vm")
            ui.die("which toolsets (or --packages)? " + " ".join(envs.toolsets.catalog()))
        node, local_ref = nodes.split(a.name.removeprefix("vm:"), layout)
        machine, inst = guests.split_ref(local_ref)
        if "/" in local_ref:
            ui.die(f"{a.name}: a machine, not one of its VMs ({inst})")
        n = vmenvs.Named(a.name, machine if node else aliases.resolve(machine, "vm"), node or "", request=req)
    if n.layer:
        ui.die(f"{a.name} names a layer there is ({n.layer}): nothing to build")
    if a.env:
        aliases.check_name(a.env)                 # before a long build, not after it
    if a.env and not a.toolsets and not a.packages:
        ui.die(f"--env: {a.name} is an environment already")
    c = None
    if not local:
        from ..client import Client
        c = Client(layout).ensure()
    key = vmenvs.ensure(n, layout, c, force=a.force)
    print(key)
    if a.env:
        try:
            envs.set_user_env(a.env, req)
        except ValueError as ex:
            ui.die(str(ex))
        envs.place(a.env, f"vm:{n.ref}")
        if not n.node:
            vmenvs.ensure(vmenvs.Named(a.name, n.machine, env=a.env, request=req), layout, c)
        ui.log(f"{a.env} is on {n.ref}: run it as {a.env}@vm:{n.ref}")
    return 0


def save(argv: list[str]) -> int:
    from ..containers import envs
    p = util.Parser(prog="wjtest container save", description="a container saved as a layer (a tweak)")
    p.add_argument("container")
    p.add_argument("--alias", default="")
    p.add_argument("--name", default="")
    a = p.parse_args(argv)
    rec = envs.save_tweak(util.need_engine(), a.container, a.name, a.alias)
    ui.log(f"{rec['image'][7:19]}: {a.container} saved on {rec['target']}"
           + ("" if rec["check"]["ok"] else f"; it breaks wjtest's session: {rec['check']['detail']}"))
    print(rec["image"])
    return 0 if rec["check"]["ok"] else 1


def alias(argv: list[str]) -> int:
    from ..catalog import aliases
    sub = argv[0] if argv else "list"
    if sub == "list":
        for a, t in sorted({**aliases.table(), **aliases.layer_aliases()}.items()):
            print(f"{a:<22} {t}")
        return 0
    if sub == "set" and len(argv) == 3:
        aliases.set_alias(argv[1], argv[2])
        return 0
    if sub in ("rm", "remove") and len(argv) == 2:
        aliases.remove(argv[1])
        return 0
    if sub == "log":
        for x in aliases.history(argv[1] if len(argv) > 1 else None):
            when = datetime.datetime.fromtimestamp(x.get("when", 0)).strftime("%Y-%m-%d %H:%M")
            print(f"{when}  {x.get('alias'):<20} {x.get('from') or '-'} -> {x.get('to') or '(removed)'}")
        return 0
    ui.die("wjtest alias list | set <name> <target|env:<env>@<target>|image:<id>|layer:<machine>/<saved layer>> | rm <name> | log [name]")


def packages_arg(text: str) -> list[str] | dict[str, list[str]]:
    """--packages: names, and those of a VM system's own as msys2=a,b (Windows) or macos=a,b
    (Homebrew)."""
    plain, own = [], {}
    for word in text.split():
        system, eq, names = word.partition("=")
        if eq and system in ("msys2", "macos"):
            own.setdefault(system, []).extend(x for x in names.split(",") if x)
        else:
            plain.extend(x for x in word.split(",") if x)
    return ({"all": plain} if plain else {}) | own if own else plain

ENV_USAGE = ("wjtest env list | set <name> [toolset...] [--packages \"a b\"] [--on TARGET] [--base ENV] | on|off <name> <target> "
             "| rename <name> <new name> | rm <name>\n"
             "  an environment's name may combine others: a+b (merged, one layer), a@b (a on b, a layer each),\n"
             "  and tools by their short names: conda@toolbox (tool:<name> where an environment has the name)")


def env(argv: list[str]) -> int:
    from ..catalog import aliases
    from ..containers import envs
    from ..catalog import vmenvs
    sub = argv[0] if argv else "list"
    if sub == "list":
        rows = envs.list_envs()
        for r in rows:
            say = {"built": "", "old": ", out of date", "none": ", not built", "": ""}
            on = ", ".join(x["target"].removeprefix("vm:") + (f" as {x['alias']}" if x["alias"] else "") + say[x["state"]] for x in r["on"])
            pk = r["packages"]
            print(f"{r['name']:<22} {' '.join(r['toolsets']) or '-'}" + (f"  + {pk if isinstance(pk, dict) else ' '.join(pk)}" if pk else "")
                  + (f"  built on {r['base']}" if r.get("base") else "") + f"  on {on or 'nothing'}" + ("  (built in)" if r["builtin"] else "") + (f"  (problem: {r['problem']})" if r["problem"] else ""))
        if not rows:
            print("no environments on this computer")
        return 0
    if sub == "set":
        p = util.Parser(prog="wjtest env set", usage=ENV_USAGE)
        p.add_argument("name")
        p.add_argument("toolsets", nargs="*")
        p.add_argument("--packages", default="")
        p.add_argument("--on", default="", metavar="TARGET", help="a Docker target, or vm:<machine>")
        p.add_argument("--base", default=None, metavar="ENV",
                       help='what it is built on: an environment, a+b or a@b ("" for nothing)')
        a = p.parse_args(argv[1:])
        req = {"toolsets": a.toolsets, "packages": packages_arg(a.packages)}
        if a.base is not None:
            req["base"] = a.base
        base = a.base if a.base is not None else (envs.user_envs().get(a.name) or {}).get("base")
        if envs.empty(req) and not base:
            ui.die("which toolsets (or --packages)? " + " ".join(envs.toolsets.catalog()))
        target = envs.where(a.on) if a.on else ""
        if a.name not in envs.user_envs():
            aliases.check_name(a.name)
        try:
            envs.set_user_env(a.name, req)
        except ValueError as ex:
            ui.die(str(ex))
        if target:
            envs.place(a.name, target)
        for x in envs.toolsets.licenses(a.toolsets, vmenvs.family_at(target) if target else ""):
            ui.warn(envs.toolsets.license_text(x))
        return 0
    if sub in ("on", "off") and len(argv) == 3:
        t = envs.where(argv[2]) if sub == "on" else next((t for n, t in envs.placed() if n == argv[1] and t.removeprefix("vm:") == argv[2].removeprefix("vm:")), argv[2])
        (envs.place if sub == "on" else envs.unplace)(argv[1], t)
        if sub == "on":
            for x in envs.toolsets.licenses(envs.user_envs()[argv[1]].get("toolsets") or [], vmenvs.family_at(t)):
                ui.warn(envs.toolsets.license_text(x))
        ui.log(f"{argv[1]} is {'on' if sub == 'on' else 'off'} {t.removeprefix('vm:')}")
        return 0
    if sub == "rename" and len(argv) == 3:
        envs.rename_env(argv[1], argv[2])
        ui.log(f"{argv[1]} is now {argv[2]}")
        return 0
    if sub in ("rm", "remove") and len(argv) == 2:
        gone = envs.remove_user_env(argv[1])
        ui.log(f"removed {argv[1]}" + (f" and its aliases {', '.join(gone)}" if gone else ""))
        return 0
    ui.die(ENV_USAGE)
