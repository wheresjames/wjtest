"""wjtest network: containers, VMs and groups that find each other by name (run/networks.py; docs/networks.md)."""

from __future__ import annotations

import shlex
import sys
import time
from pathlib import Path

from .. import config, project, ui, util
from ..run import groupsteps, netpart, networks
from . import groupcmds

USAGE = """wjtest network up [name] [--internal]           a network; its members started, when wjtest.toml lists any
       wjtest network test [name] [--steps S] [--keep-failed] [--repeat N]
       wjtest network ps [name] | logs <network>[/names] [-f]
       wjtest network stop|kill|start|pause|resume <network>/<names>
       wjtest network netdown|netup <network>/<names> | split <network> <names> <names>... | heal <network>
       wjtest network net <network>/<names> delay=200ms loss=5% | ok
       wjtest network do <network> '<steps>'
       wjtest network down <network> | --all
       wjtest group up ... --network <network> | term, run --on <target>, lease <machine> --network <network> [--as <name>]"""


def command(argv: list[str], layout: config.Layout, local: bool = False) -> int:
    if not argv:
        ui.die(USAGE, ui.USAGE)
    sub, rest = argv[0], argv[1:]
    known = {"up": up, "test": test, "ps": ps, "list": ps, "logs": logs, "do": do, "down": down}
    if sub in known:
        return known[sub](rest, layout)
    if sub in groupcmds.groups.VERBS:
        return verb(sub, rest, layout)
    ui.die(f"wjtest network {sub}: no such command\n{USAGE}", ui.USAGE)
    return 2


def asked(sub: str, argv: list[str]):
    """(the options, the definition, whether wjtest.toml has it, the project or None, its folder)."""
    p = util.Parser(prog=f"wjtest network {sub}", description="[networks.<name>] in wjtest.toml says which groups are its members; "
                    "without one, the network is empty until something joins it.")
    p.add_argument("name", nargs="?", help="its name (may be left out when wjtest.toml has one)")
    p.add_argument("--internal", action="store_true", help="no way out: its members reach each other only")
    if sub == "test":
        p.add_argument("--steps", help="the test's steps, instead of wjtest.toml's test")
        p.add_argument("--timeout", metavar="TIME", help="how long the test may take (10m)")
        p.add_argument("--keep-failed", action="store_true", help="leave the network up when the test fails")
        p.add_argument("--repeat", type=int, default=1, metavar="N", help="the whole test N times, each on a fresh network")
    a = p.parse_args(argv)
    proj = project.find()
    root = proj.root if proj else Path.cwd()
    have = networks.defined(proj)
    name = a.name or (next(iter(have)) if len(have) == 1 else "")
    if not name:
        ui.die(f"which network? {' or '.join(have)}" if have else f"wjtest network {sub} <name>", ui.USAGE)
    if name not in have:
        return a, networks.Definition(networks.check_name(name), internal=a.internal), False, proj, root
    if sub == "test" and (a.steps is not None or a.timeout):
        t = {**have[name], "test": {**({"steps": a.steps} if a.steps is not None else have[name].get("test") or {}),
                                    **({"timeout": a.timeout} if a.timeout else {})}}
        proj.data["networks"][name] = t
    d = networks.definition(name, proj, testing=sub == "test")
    d.internal = d.internal or a.internal
    return a, d, True, proj, root


def up(argv: list[str], layout: config.Layout) -> int:
    _, d, _, proj, root = asked("up", argv)
    t0 = time.time()
    if d.members:
        net = networks.up(d, proj, root, layout)
        ui.log(f"network {d.name} is ready ({time.time() - t0:.0f} s): {', '.join(m.name for m in d.members)}")
    else:
        net = networks.make_here(layout, d.name, d.internal, str(root))
        ui.log(f"network {d.name} is up: --network {d.name} puts a group, a terminal or a run on it")
    show([row(net)])
    return 0


def test(argv: list[str], layout: config.Layout) -> int:
    a, d, has, proj, root = asked("test", argv)
    if not has:
        ui.die(f"no [networks.{d.name}] in " + (str(proj.root / project.FILE) if proj else f"a {project.FILE} here"), ui.USAGE)
    return groupcmds.tests(a, d, proj, root, layout, shlex.join(["wjtest", "network", "test", *argv]))


# ---- looking ------------------------------------------------------------------------------------------

def row(net: networks.Network, change: bool = True) -> dict:
    """A network as ps shows it and --json gives it. on: the container or the VM a member is, on its computer.
    change: members that are gone leave the record too, which waits for a command that is changing it."""
    if change:
        net.tidy()
    else:
        net.prune(net.rec)
    rec = net.rec                                      # its groups read the record again
    states, on, why = {}, {}, []
    for g in net.groups().values():
        r = groupcmds.row(g)
        states.update({g.rec["names"][x["node"].removeprefix("node")]: x["state"] for x in r["nodes"]})
        on.update({g.rec["names"][x["node"].removeprefix("node")]: x["container"] for x in r["nodes"]})
        why += [r["error"]] if r["error"] else []
    states.update(net.vm_states())
    names = [{"name": k, "kind": "node" if m["kind"] == "group" else m["kind"], "group": m.get("group", ""), "test": m.get("n") == "test",
              "state": states.get(k, "running" if m["kind"] != "group" or m["n"] == "test" else "gone"), "ip": m["ip"],
              "computer": m["at"], "faults": net.in_force(k), "on": m.get("vm") or m.get("container") or on.get(k, "")} for k, m in rec["members"].items()]
    return {"network": rec["name"], "own": rec["own"], "range": rec["range"], "internal": rec["internal"], "folder": rec["root"], "expires": rec["expires"],
            "error": "; ".join(dict.fromkeys(why)), "split": rec["faults"]["split"], "links": net.links(), "members": names}


def show(rows: list[dict]) -> None:
    ui.emit(rows)
    bold, dim, end = ui._c("1", sys.stdout), ui._c("2", sys.stdout), ui._c("0", sys.stdout)
    for r in rows:
        left = max(0, r["expires"] - time.time()) / 3600
        print(f"{bold}{r['network']}{end}  {dim}{r['range']}{' · no way out' if r['internal'] else ''} · {left:.1f} h left{end}")
        wide = max([len(x["name"]) for x in r["members"]] or [0]) + 2
        across = any(x["computer"] != "local" for x in r["members"])
        for x in r["members"]:
            what = x["kind"] if not x["group"] else f"group {x['group']}"
            on = f"{x['computer']:<14}" if across else ""
            print(f"  {x['name']:<{wide}}{x['state']:<14}{x['ip']:<16}{on}{what:<20}{x['faults']}".rstrip())
        if not r["members"]:
            print("  nothing is on it")
        for at, x in r["links"].items():
            if not x["up"]:
                print(f"  {at}: not connected to the network")
        if r["error"]:
            ui.warn(r["error"])


def ps(argv: list[str], layout: config.Layout) -> int:
    if len(argv) > 1 or argv and argv[0].startswith("-"):
        ui.die("wjtest network ps [name]", ui.USAGE)
    nets = [networks.find(layout, argv[0])] if argv else [networks.Network(layout, r) for r in networks.records(layout) if not r["own"]]
    if not nets:
        ui.emit([])
        ui.log("no network is up")
        return 0
    show([row(n) for n in nets])
    return 0


def target(text: str, layout: config.Layout) -> tuple[networks.Network, str]:
    """<network>[/names]"""
    name, _, which = text.partition("/")
    return networks.find(layout, name), which


def logs(argv: list[str], layout: config.Layout) -> int:
    p = util.Parser(prog="wjtest network logs", description="What its groups' nodes have written, in order of time.")
    p.add_argument("network", help="<network> or <network>/<names>")
    p.add_argument("-f", "--follow", action="store_true", help="go on as they write more")
    p.add_argument("--tail", type=int, default=0, metavar="N", help="only each node's last N lines")
    a = p.parse_args(argv)
    net, which = target(a.network, layout)
    try:
        nodes = groupsteps.nodes(which, net.words()) if which else net.nodes()
    except groupsteps.StepError as e:
        ui.die(str(e), ui.USAGE)
    if not nodes:
        ui.die(f"no group is on the network {net.name}")
    zero = min(g.rec["started"] for g in net.groups().values())
    return groupcmds.print_logs(net, zero, nodes, a, lambda: networks.read_record(layout, net.name))


# ---- changing it ----------------------------------------------------------------------------------------------

def verb(sub: str, argv: list[str], layout: config.Layout) -> int:
    """A step's command: the network from its first word, the rest as the step has it."""
    if not argv:
        ui.die(USAGE, ui.USAGE)
    net, which = target(argv[0], layout)
    if sub in ("split", "heal"):
        if which:
            ui.die(f"wjtest network {sub} {net.name}" + (" <names> <names>..." if sub == "split" else ""), ui.USAGE)
        words = [sub, *argv[1:]]
    elif not which:
        ui.die(f"which of its members? wjtest network {sub} {net.name}/<name> ({', '.join(net.words())})", ui.USAGE)
    else:
        words = [sub, which, *argv[1:]]
    return groupcmds.steps(net, " ".join(words), net.words())


def do(argv: list[str], layout: config.Layout) -> int:
    if len(argv) != 2:
        ui.die("wjtest network do <network> '<steps>', e.g. wjtest network do shop 'netdown db; sleep 3s; netup db'", ui.USAGE)
    net = networks.find(layout, argv[0])
    return groupcmds.steps(net, argv[1], net.words(), say=True)


def down(argv: list[str], layout: config.Layout) -> int:
    if argv == ["--all"]:
        names = [r["name"] for r in networks.records(layout) if not r["own"]]
        for n in names:
            networks.find(layout, n).down()
        ui.log(f"removed {', '.join(names)}" if names else "no network is up")
        return 0
    if len(argv) != 1 or argv[0].startswith("-"):
        ui.die("wjtest network down <network> | --all", ui.USAGE)
    name = networks.check_name(argv[0])
    rec = networks.read_record(layout, name)
    if rec and rec["own"]:
        ui.die(f"the network {name} is the group's of that name: wjtest group down {name}")
    others = remove(name, layout)
    ui.log(f"removed {name}" + (f"; disconnected {', '.join(others)}" if others else ""))
    return 0


def remove(name: str, layout: config.Layout) -> list[str]:
    """A network removed, with its groups (a group's own: that group): what else was on it."""
    rec = networks.read_record(layout, networks.check_name(name))
    if rec and rec["own"]:
        groupcmds.remove(name, layout)
    elif rec:
        networks.Network(layout, rec).down()
    else:
        e = util.engine()                          # what has no record: cut short
        if not e or name not in netpart.listing(e):
            networks.find(layout, name)            # says which are up
        netpart.down(e, name)
    return [k for k, m in rec["members"].items() if m["kind"] != "group"] if rec else []
