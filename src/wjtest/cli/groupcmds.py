"""wjtest group: N instances of an application on one network (run/groups.py; docs/groups.md)."""

from __future__ import annotations

import shlex
import subprocess
import sys
import time
from pathlib import Path

from .. import config, project, ui, util
from ..run import grouppart, groups, groupsteps, netpart, networks

USAGE = """wjtest group up [name] [options] [-- command]   install once, start the nodes, wait until ready
       wjtest group test [name] [--keep-failed] [--repeat N]
       wjtest group ps | logs <group>[/node] [-f] | exec <group>[/node] [-- command]
       wjtest group stop|kill|start|pause|resume <group>[/nodes]
       wjtest group netdown|netup <group>/<nodes> | split <group> <nodes> <nodes>... | heal <group>
       wjtest group net <group>/<nodes> delay=200ms loss=5% | ok
       wjtest group do <group> '<steps>'
       wjtest group down <group> | --all"""


def command(argv: list[str], layout: config.Layout, local: bool = False) -> int:
    if not argv:
        ui.die(USAGE, ui.USAGE)
    sub, rest = argv[0], argv[1:]
    if sub in ("up", "test"):
        return (up if sub == "up" else test)(rest, layout, local)
    if sub in ("ps", "list"):
        return ps(rest, layout)
    if sub == "logs":
        return logs(rest, layout)
    if sub == "exec":
        return execute(rest, layout)
    if sub == "do":
        return do(rest, layout)
    if sub == "down":
        return down(rest, layout)
    if sub in groups.VERBS:
        return verb(sub, rest, layout)
    ui.die(f"wjtest group {sub}: no such command\n{USAGE}", ui.USAGE)
    return 2


# ---- up and test -----------------------------------------------------------------------------------

def parser(sub: str) -> util.Parser:
    p = util.Parser(prog=f"wjtest group {sub}", description="Options replace what [groups.<name>] in wjtest.toml says; with --on "
                    "and a command, no wjtest.toml is needed.")
    p.add_argument("name", nargs="?", help="a group of wjtest.toml (may be left out when it has one)")
    p.add_argument("--name", dest="as_name", metavar="NAME", help="the group's name (default: the folder's)")
    p.add_argument("--network", metavar="NAME", help="join this network, with other groups (wjtest network); default: one of its own")
    p.add_argument("--on", help="a container target, <env>@<target> or image:<ref>")
    p.add_argument("--count", type=int, help="how many nodes")
    p.add_argument("--packages", help="system packages, separated by commas")
    p.add_argument("--install", help="a command run once, as root, before the nodes are made")
    p.add_argument("--env", action="append", default=[], metavar="NAME=VALUE", help="a variable for every node: {n} is its number, {i} from 0")
    p.add_argument("--port", type=int, help="the port the application listens on")
    p.add_argument("--ready", help="a command that succeeds in a node once it is ready")
    p.add_argument("--ready-timeout", metavar="TIME", help="how long a node may take to be ready (60s)")
    p.add_argument("--in-order", action="store_true", help="each node started when the one before is ready")
    p.add_argument("--root", action="store_true", help="the nodes' command as root")
    p.add_argument("--memory", help="the most memory a node may use: 512M, 2G")
    p.add_argument("--no-src", action="store_true", help="without this folder's source")
    p.add_argument("--per-computer", type=int, help="the most nodes on one computer")
    p.add_argument("--across", metavar="A,B", help="the computers the nodes go on, in blocks (local: this one)")
    if sub == "test":
        p.add_argument("--steps", help="the test's steps, instead of wjtest.toml's test")
        p.add_argument("--timeout", metavar="TIME", help="how long the test may take (10m)")
        p.add_argument("--keep-failed", action="store_true", help="leave the group up when the test fails")
        p.add_argument("--repeat", type=int, default=1, metavar="N", help="the whole test N times, each on a fresh group")
    return p


def asked(sub: str, argv: list[str]):
    """(the options, the definition, the project or None, its folder)."""
    cut = argv.index("--") if "--" in argv else len(argv)
    a = parser(sub).parse_args(argv[:cut])
    words = argv[cut + 1:]
    proj = project.find()
    root = proj.root if proj else Path.cwd()
    have = groups.defined(proj)
    if a.name and a.name not in have and a.on:
        a.as_name = a.as_name or a.name                 # not one of wjtest.toml's: made of the options
        a.name = None
    if a.name and a.name not in have:
        ui.die(f"no [groups.{a.name}] in " + (str(proj.root / project.FILE) if proj else f"a {project.FILE} here")
               + (f" (it has {', '.join(have)})" if have else "") + "; without one: --on and -- <command>", ui.USAGE)
    name = a.name or (next(iter(have)) if len(have) == 1 and not a.on else "")
    if not name and not a.on:
        ui.die(f"which group? {' or '.join(have)}" if have else f"no group is defined here: [groups.<name>] in {project.FILE}, "
               "or --on and -- <command>", ui.USAGE)
    t = dict(have.get(name) or {})
    from ..run.env import slug
    for key in ("on", "network", "count", "install", "port", "ready", "ready_timeout", "memory", "per_computer"):
        if (v := getattr(a, key)) is not None:
            t[key] = v
    if a.packages is not None:
        t["packages"] = [x for x in a.packages.split(",") if x]
    if a.across is not None:
        t["across"] = [x for x in a.across.split(",") if x]
    for key, on in (("root", a.root), ("start", a.in_order and "in-order")):
        if on:
            t[key] = on
    if a.no_src:
        t["source"] = False
    if words:
        t["command"] = words[0] if len(words) == 1 else shlex.join(words)
    env = dict(t.get("env") or {})
    for kv in a.env:
        k, eq, v = kv.partition("=")
        if not eq:
            ui.die(f"--env {kv}: written NAME=VALUE", ui.USAGE)
        env[k] = v
    if env:
        t["env"] = env
    if sub == "test":
        if a.steps is not None:
            t["test"] = {"steps": a.steps}
        if a.timeout:
            t["test"] = {**(t.get("test") or {}), "timeout": a.timeout}
    d = groups.definition(a.as_name or name or slug(root.name), t, f"[groups.{name}]" if name else "", testing=sub == "test")
    return a, d, proj, root


def up(argv: list[str], layout: config.Layout, local: bool = False) -> int:
    _, d, proj, root = asked("up", argv)
    if local and d.across:
        ui.die("a group on several computers goes through wjtestd: leave out --local")
    t0 = time.time()
    g = groups.up(d, proj, root, layout)
    ui.log(f"group {d.name} is ready ({time.time() - t0:.0f} s): {d.count} node{'s' if d.count != 1 else ''}")
    show([row(g)])
    return 0


def test(argv: list[str], layout: config.Layout, local: bool = False) -> int:
    a, d, proj, root = asked("test", argv)
    return tests(a, d, proj, root, layout, shlex.join(["wjtest", "group", "test", *argv]))


def tests(a, d, proj, root: Path, layout: config.Layout, line: str) -> int:
    """The test of a group or of a network, as often as asked."""
    if not 1 <= a.repeat <= 100:
        ui.die("--repeat: a number from 1 to 100", ui.USAGE)
    if not d.test:
        ui.die(f"{d.kind} {d.name} has no test: [{d.kind}s.{d.name}.test] with steps or host; or --steps", ui.USAGE)
    out = (proj.run_dir(util.run_id()) if proj else layout.state / f"{d.kind}-tests" / util.run_id())
    got = []
    for i in range(1, a.repeat + 1):
        if a.repeat > 1:
            ui.heading(f"{d.name}: {i} of {a.repeat}")
        got.append(recorded(d, proj, root, layout, out / (d.name if a.repeat == 1 else f"{d.name}-{i}"), a.keep_failed, line))
        if got[-1]["kept"]:
            break
    passed = sum(1 for r in got if r["result"] == "passed")
    if a.repeat > 1:
        ui.heading(f"passed {passed} of {len(got)}")
    ui.emit({d.kind: d.name, "dir": str(out), "result": "passed" if passed == len(got) else got[-1]["result"] if len(got) == 1 else "failed",
             "passed": passed, "runs": got})
    ui.log(f"logs: {out}")
    from .. import reporting
    reporting.finish(out, "test", proj)
    if passed == len(got):
        return 0
    return ui.ERROR if any(r["result"] == "error" for r in got) else 1


def recorded(d, proj, root: Path, layout: config.Layout, out: Path, keep_failed: bool, line: str) -> dict:
    """One test of a group or a network, as a run of its own (the UI's Activity page): grouptest.run_test's
    answer, its checks said."""
    from ..run import core, grouptest
    label = f"{d.kind} {d.name}"
    with core.recorded(layout, label, {"kind": d.kind, "name": d.name, **{k: v for k, v in d.info.items() if k != d.kind}}, out, label=label,
                       project=proj.name if proj else "", command=line) as rec:
        r = grouptest.run_test(d, proj, root, layout, out, keep_failed)
        print()
        for x in r["checks"]:
            (ui.ok if x["result"] == "PASS" else ui.meh if x["result"] == "SKIP" else ui.bad)(
                x["name"] + (" (not reached)" if x["result"] == "SKIP" else ""))
            for line_ in x["details"]:
                print(f"      {line_.removeprefix('✗ ')}")
        if r["tests"]:
            from ..run import reports
            print(f"  tests: {reports.describe(r['tests'])}")
        print(f"{label}: {r['result']}" + (f" ({r['why']})" if r["why"] else ""))
        rec.rc = 0 if r["result"] == "passed" else ui.ERROR if r["result"] == "error" else 1
        rec.fields.update(tests=r["tests"] or None, failures=[r["why"]] if r["why"] else [])
    return r


# ---- looking ------------------------------------------------------------------------------------------

def row(g: groups.Group) -> dict:
    """A group as ps shows it and --json gives it."""
    rec = g.rec

    def part(item) -> tuple[dict, dict]:
        at, ns = item
        try:
            return g.part(at).call("state", nodes=ns), {}
        except (ui.Fatal, OSError) as e:
            return {}, {at: str(e)}
    got = grouppart.together(part, g.by_part(g.nodes()).items())
    st, away = {k: v for s, _ in got for k, v in s.items()}, {k: v for _, w in got for k, v in w.items()}
    try:
        bad = g.faults_in_force()
    except ui.Fatal as e:                              # its network was taken from under it
        bad, away = {}, {**away, "network": str(e)}
    names = []
    for n in g.nodes():
        s = st.get(str(n))
        state = "unknown" if g.where(n) in away else "gone" if s is None else s["state"]
        if state == "exited":
            state = {"stop": "stopped", "kill": "killed"}.get(rec["off"].get(str(n), ""), f"exited ({s['exit']})")
        names.append({"node": f"node{n}", "state": state, "ip": rec["ips"].get(str(n), ""), "computer": g.where(n), "faults": bad.get(n, ""),
                      "container": (s or {}).get("container", "")})
    links, why = {}, "; ".join(away.values())
    if g.spans:
        try:
            links = g.links()
        except Exception as e:  # noqa: BLE001 - said in the row
            why = "; ".join(x for x in (why, f"the links between its computers: {e}") if x)
    return {"group": rec["name"], "network": "" if rec["network"] == rec["name"] else rec["network"], "on": rec["on"], "folder": rec["root"], "expires": rec["expires"], "error": why, "links": links, "nodes": names}


def show(rows: list[dict]) -> None:
    ui.emit(rows)
    bold, dim, end = ui._c("1", sys.stdout), ui._c("2", sys.stdout), ui._c("0", sys.stdout)
    for r in rows:
        left = max(0, r["expires"] - time.time()) / 3600
        on_net = f" · network {r['network']}" if r["network"] else ""
        print(f"{bold}{r['group']}{end}  {dim}{r['on']}{on_net} · {r['folder']} · {left:.1f} h left{end}")
        across = len({x["computer"] for x in r["nodes"]}) > 1 or any(x["computer"] != groups.LOCAL for x in r["nodes"])
        for x in r["nodes"]:
            on = f"{x['computer']:<14}" if across else ""
            print(f"  {x['node']:<9}{x['state']:<14}{x['ip']:<16}{on}{x['faults']}".rstrip())
        for at, x in r["links"].items():
            if not x["up"]:
                print(f"  {at}: not connected to the group's network")
        if r["error"]:
            ui.warn(r["error"])


def ps(argv: list[str], layout: config.Layout) -> int:
    if argv:
        ui.die("wjtest group ps", ui.USAGE)
    rows = [row(groups.Group(layout, r)) for r in groups.records(layout)]
    if not rows:
        ui.emit([])
        ui.log("no group is up")
        return 0
    show(rows)
    return 0


def target(text: str, layout: config.Layout, every: bool = True) -> tuple[groups.Group, list[int]]:
    """<group>[/nodes]: the group, and its nodes named (all of them when none is)."""
    name, slash, which = text.partition("/")
    g = groups.find(layout, name)
    if not slash:
        if not every:
            ui.die(f"which node of {name}? {name}/1 to {name}/{g.count}, or {name}/all", ui.USAGE)
        return g, g.nodes()
    try:
        return g, groupsteps.nodes(which, g.count)
    except groupsteps.StepError as e:
        ui.die(str(e), ui.USAGE)


def logs(argv: list[str], layout: config.Layout) -> int:
    p = util.Parser(prog="wjtest group logs", description="What the nodes have written, in order of time.")
    p.add_argument("group", help="<group> or <group>/<nodes>")
    p.add_argument("-f", "--follow", action="store_true", help="go on as they write more")
    p.add_argument("--tail", type=int, default=0, metavar="N", help="only each node's last N lines")
    a = p.parse_args(argv)
    g, nodes = target(a.group, layout)
    return print_logs(g, g.rec["started"], nodes, a, lambda: groups.read_record(layout, g.name))


def print_logs(g, zero: float, nodes: list, a, there) -> int:
    from ..run.grouptest import Log
    log = Log(g, zero, nodes)
    first = g.logs(nodes, log.since, tail=a.tail)
    for r in first:
        print(log.line(*r, color=True))
    sys.stdout.flush()
    ui.emit([{"time": t / 1e9, "node": who, "line": text} for t, who, text in first])
    while a.follow and there():
        time.sleep(0.5)
        log.pull()
    return 0


# ---- a command in a node ---------------------------------------------------------------------------------

def execute(argv: list[str], layout: config.Layout) -> int:
    cut = argv.index("--") if "--" in argv else len(argv)
    p = util.Parser(prog="wjtest group exec", description="A command in a node (in each, when the group or several are named); "
                                                          "without one, a shell in a node.")
    p.add_argument("group", help="<group>/<node>")
    p.add_argument("--root", action="store_true", help="as root")
    a = p.parse_args(argv[:cut])
    words = argv[cut + 1:]
    line = (words[0] if len(words) == 1 else shlex.join(words)) if words else ""
    g, nodes = target(a.group, layout, every=bool(line))
    user = "0:0" if a.root else ""
    if len(nodes) > 1:
        if not line:
            ui.die("a shell is for one node", ui.USAGE)
        got = g.each("execute_all", nodes, command=line, user=user)
        for n in nodes:
            for x in got[str(n)]["out"].splitlines():
                print(f"node{n}  {x}")
        ui.emit({f"node{n}": got[str(n)] for n in nodes})
        return next((got[str(n)]["rc"] for n in nodes if got[str(n)]["rc"]), 0)
    n, at = nodes[0], g.where(nodes[0])
    tty = sys.stdin.isatty() and sys.stdout.isatty() and not ui.JSON
    if at == groups.LOCAL:
        return subprocess.run(grouppart.exec_argv(util.need_engine(), g.name, n, line, tty, user)).returncode
    if tty:
        from .termcmd import host_session
        return host_session(g.client, g.part(at).path("exec"), {"node": str(n), "command": line, "root": "1" if a.root else ""},
                            f"node{n}", no_exit=1)
    r = g.part(at).call("execute", node=n, command=line or "sh", user=user)
    sys.stdout.write(r["out"])
    return r["rc"]


# ---- changing it ----------------------------------------------------------------------------------------------

def verb(sub: str, argv: list[str], layout: config.Layout) -> int:
    """A step's command: the group from its first word, the rest as the step has it."""
    if not argv:
        ui.die(USAGE, ui.USAGE)
    name, slash, which = argv[0].partition("/")
    g = groups.find(layout, name)
    if sub in ("split", "heal"):
        if slash:
            ui.die(f"wjtest group {sub} {name}" + (" <nodes> <nodes>..." if sub == "split" else ""), ui.USAGE)
        words = [sub, *argv[1:]]
    elif not slash and sub not in groupsteps.ACTS:
        ui.die(f"which node of {name}? wjtest group {sub} {name}/2", ui.USAGE)
    else:
        words = [sub, which or "all", *argv[1:]]
    return steps(g, " ".join(words), g.count)


def do(argv: list[str], layout: config.Layout) -> int:
    if len(argv) != 2:
        ui.die("wjtest group do <group> '<steps>', e.g. wjtest group do cluster 'netdown 2; sleep 3s; netup 2'", ui.USAGE)
    g = groups.find(layout, argv[0])
    return steps(g, argv[1], g.count, say=True)


def steps(g, text: str, among, say: bool = False) -> int:
    """Steps on a group, or on a network, whose nodes are `among` (groupsteps.nodes)."""
    try:
        todo = groupsteps.parse(text, among)
    except groupsteps.StepError as e:
        ui.die(str(e), ui.USAGE)
    for s in todo:
        if say:
            ui.log(s.text)
        try:
            g.step(s, lambda who, line: print(f"{who}  {line}", flush=True))
        except groups.StepFailed as e:
            print(f"{s.text}: {e}", file=sys.stderr)
            return 1
    return 0


def down(argv: list[str], layout: config.Layout) -> int:
    if argv == ["--all"]:
        names = [r["name"] for r in groups.records(layout)]
        for n in names:
            groups.Group(layout, groups.read_record(layout, n)).down()
        if e := util.engine():                      # what has no record: cut short, or another WJTEST_HOME's
            for gid, x in grouppart.listing(e).items():
                if not x["hub"] and gid not in names:
                    grouppart.remove(e, gid)
                    netpart.down(e, gid)
                    names.append(gid)
        ui.log(f"removed {', '.join(names)}" if names else "no group is up")
        return 0
    if len(argv) != 1 or argv[0].startswith("-"):
        ui.die("wjtest group down <group> | --all", ui.USAGE)
    name = groups.check_name(argv[0])
    remove(name, layout)
    ui.log(f"removed {name}")
    return 0


def remove(name: str, layout: config.Layout) -> None:
    """A group removed, also one that was cut short and has no record."""
    rec = groups.read_record(layout, name)
    if rec:
        groups.Group(layout, rec).down()
    elif not (e := util.engine()) or name not in grouppart.listing(e):
        groups.find(layout, name)                   # says which are up
    else:
        grouppart.remove(e, name)
        if name in netpart.listing(e) and not networks.read_record(layout, name):
            netpart.down(e, name)                   # its own network

