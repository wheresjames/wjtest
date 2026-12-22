"""wjtest test: the project's checks on its targets, end to end, as one run with one report.

    wjtest test [target... | --all | --containers | --vms] [--only C1,C4] [--repeat N] [--watch] [--rebuild]
                [--keep-failed] [--emulated] [--node N] [--auto]

Its targets are the ones named, all of [targets]'s (--all; --containers, --vms: all of those),
or, with none of these, the ones picked from [targets]'s list (in a terminal: pick()). Named: a container target, an
alias, <env>@<target>, docker:<name>; a machine, an environment on one, a target by what it
needs, vm:<name>. Containers go first, side by side (built, then checked in a session each:
providers/container.py); then the machines one after another, each on a fresh lease (lease,
deploy, check, release); then the Android devices (mobile/projectapp.py: the APK built once,
each device started for its check and stopped); then the groups and networks ([targets] groups, networks: each one's own
test, run/grouptest.py). Everything goes into one run folder: a
summary.md, and the report.

wjtest check <ref> is the checks alone, on a held instance (after wjtest deploy <ref>).
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import time
from pathlib import Path

from .. import config
from ..catalog import guests, machines
from ..sharing import nodes
from .. import progress
from ..sharing import remotevm
from .. import ui, util
from ..project import Project



def repeat_count(text: str) -> int:
    """--repeat's N: 1 to 100."""
    import argparse
    try:
        n = int(text)
    except ValueError:
        n = 0
    if not 1 <= n <= 100:
        raise argparse.ArgumentTypeError("a number from 1 to 100")
    return n

def parse(argv: list[str]) -> argparse.Namespace:
    p = util.Parser(prog="wjtest test", description="The project's checks on its targets: "
                                "[targets]'s containers and machines, or the ones named.")
    p.add_argument("targets", nargs="*", help="containers, machines, groups or networks (docker:<name>, vm:<name>, group:<name>, network:<name> to say which)")
    kind = p.add_mutually_exclusive_group()
    kind.add_argument("--all", action="store_true", help="every target of [targets] (without it: pick them from a list)")
    kind.add_argument("--containers", action="store_true", help="all the containers of [targets]")
    kind.add_argument("--vms", action="store_true", help="all the machines of [targets] (VMs, real computers, nodes') and its Android devices")
    p.add_argument("--only", default=config.env("ONLY") or "", help="only these checks, e.g. C1,C4")
    p.add_argument("--repeat", type=repeat_count, default=1, metavar="N",
                   help="run the checks N times on each target: a flaky check shows as passed k of N")
    p.add_argument("--watch", action="store_true", help="containers: a VNC viewer on each; keep them after the checks")
    p.add_argument("--rebuild", action="store_true", help="containers: rebuild their images without the cache")
    p.add_argument("--keep-failed", action="store_true", help="machines: keep the lease of one that failed")
    p.add_argument("--emulated", action="store_true",
                   help="machines: also those the host would emulate (another CPU: many times slower)")
    p.add_argument("--node", metavar="NAME",
                   help="machines and Android devices: run every one on this computer (`local`: this one)")
    p.add_argument("--auto", action="store_true", default=None,
                   help="machines: place each plain machine name on the first computer in the preferred order "
                        "that can run it (wjtest where shows the choice)")
    return p.parse_args(argv)


class GroupName(str):
    """A group of wjtest.toml's among the targets to test."""
    kind = "group"


class NetworkName(GroupName):
    """A network of wjtest.toml's ([networks]) among them."""
    kind = "network"


def of_project(proj: Project, kind: str) -> dict:
    from ..run import groups, networks
    return (networks if kind == "network" else groups).defined(proj)


def project_groups(proj: Project) -> list[GroupName]:
    """[targets] groups and networks, each one of [groups] or [networks]."""
    out: list[GroupName] = []
    for cls in (GroupName, NetworkName):
        v = proj.section("targets").get(f"{cls.kind}s") or []
        for n in dict.fromkeys(map(str, v if isinstance(v, list) else [v])):
            if n not in of_project(proj, cls.kind):
                ui.die(f"[targets] {cls.kind}s: there is no [{cls.kind}s.{n}] in {proj.root / 'wjtest.toml'}")
            out.append(cls(n))
    return out


def is_container(name: str, proj: Project | None, layout: config.Layout) -> bool:
    """Whether a name given to wjtest test is a container's (else a machine's). docker: and vm:
    say so; a name that's both a Docker target and a machine is refused, saying which to write."""
    from ..catalog import aliases, vmenvs
    from ..catalog import targets as tg
    if name.startswith("docker:"):
        return True
    if name.startswith("vm:") or (proj and tg.by_name(proj, name)):
        return False
    v = aliases.layer_aliases().get(name)
    if v:
        return not vmenvs.alias_on_vm(v, layout)
    env, at, place = name.rpartition("@")
    if place.startswith("vm:") or nodes.split(place, layout)[0] or "/" in place:
        return False
    docker, machine = vmenvs.is_docker(place), vmenvs.is_machine(place)
    if docker and machine:
        ui.die(f"{name} is both a Docker target and a machine: wjtest test docker:{name} or vm:{name}")
    return docker


def split_targets(names: list[str], proj: Project, layout: config.Layout) -> tuple[list[str], list]:
    """(containers, machines) to test: the ones named, else [targets]'s containers and machines;
    with no [targets] at all, the containers built here (added on the Docker page, or by
    wjtest container build)."""
    from ..catalog import targets as tg
    from ..providers import container
    if names:
        containers, vms = [], []
        listed = {str(x): x for x in reversed(project_groups(proj))}
        for n in dict.fromkeys(names):
            if n.startswith(("group:", "network:")):
                kind, _, n = n.partition(":")
                if n not in of_project(proj, kind):
                    ui.die(f"no [{kind}s.{n}] in {proj.root / 'wjtest.toml'}")
                vms.append((NetworkName if kind == "network" else GroupName)(n))
            elif n in listed:
                vms.append(listed[n])
            elif is_container(n, proj, layout):
                containers.append(n.removeprefix("docker:"))
            else:
                vms.append(n)
        return containers, vms
    from ..mobile import projectapp
    containers = container.project_containers(proj)
    vms = [*tg.project_targets(proj), *projectapp.project_devices(proj), *project_groups(proj)]
    if not containers and not vms:
        containers = [t for t in container.built_targets() if container.has_desktop(t)]
    return containers, vms


def interactive() -> bool:
    """Someone at a terminal to ask: not a script, CI, --json or an AI agent."""
    import sys

    from .. import agents
    return sys.stdin.isatty() and sys.stdout.isatty() and not ui.JSON and not agents.current()


def parse_pick(text: str, n: int) -> list[int] | None:
    """Which of n numbered targets an answer means, from 0: "a" or "all" every one; numbers,
    ranges and both (1,3 2-4); "" none (None). ValueError says what's wrong with it."""
    t = text.strip().lower()
    if not t:
        return None
    if t in ("a", "all", "*"):
        return list(range(n))
    out: list[int] = []
    for part in t.replace(",", " ").split():
        lo, dash, hi = part.partition("-")
        try:
            a, b = int(lo), int(hi) if dash else int(lo)
        except ValueError:
            raise ValueError(f"{part}: a number from 1 to {n}, a range (2-4), or a for all") from None
        if not (1 <= a <= b <= n):
            raise ValueError(f"{part}: the targets are 1 to {n}")
        out += [i for i in range(a - 1, b) if i not in out]
    return out


def project_local_allowed(proj: Project) -> bool:
    from ..project import local_allowed
    return local_allowed(proj)


def pick(proj: Project, layout: config.Layout, node: str | None = None) -> tuple[list[str], list] | None:
    """`wjtest test` with nothing named: [targets] as `wjtest targets` shows them, numbered, and
    the ones to test asked for ((containers, machines); None: none picked). Not at a terminal, it
    says what to give instead of guessing: testing them all can take hours."""
    from . import machinecmds
    if not proj.section("targets"):
        return split_targets([], proj, layout)          # no [targets]: the containers built here, as always
    items, _ = machinecmds.target_items(proj, layout)
    if node:                                    # the devices where --node puts them
        from ..mobile import projectapp
        items = [(projectapp.target_row(d := projectapp.on_node(t, node, layout), layout, proj), d) if r["kind"] == "device"
                 else (r, t) for r, t in items]
    if not project_local_allowed(proj):         # [targets] local = false: its containers aren't offered
        items = [(r, t) for r, t in items if r["kind"] not in ("container", "group", "network")]
    if not proj.checks_dir:                     # no checks: only its devices ([check.android]) and groups have a test of their own
        offered = items
        items = [(r, t) for r, t in items if r["kind"] in ("device", "group", "network")]
        if offered and not items:
            ui.die(f"no [checks] dir in {proj.root / 'wjtest.toml'}: wjtest test runs the project's checks (docs/checks.md)")
    if not items:
        return [], []
    if not interactive():
        names = " ".join(str(r["name"]) for r, _ in items)
        ui.die(f"which targets? Name them (wjtest test <name>...), or --all for every one: {names}", ui.USAGE)
    machinecmds.print_targets([r for r, _ in items], numbered=True)
    print()
    while True:
        try:
            ans = input(f"Test which? 1-{len(items)}, several (1,3 or 2-4), a for all, Enter for none: ")
        except (EOFError, KeyboardInterrupt):
            print()
            return None
        try:
            chosen = parse_pick(ans, len(items))
        except ValueError as e:
            ui.warn(str(e))
            continue
        if chosen is None:
            ui.log("nothing tested")
            return None
        got = [items[i] for i in chosen]
        ui.log(f"testing {', '.join(str(r['name']) for r, _ in got)} (next time: wjtest test "
               f"{'--all' if len(got) == len(items) else ' '.join(str(r['name']) for r, _ in got)})")
        return ([t for r, t in got if r["kind"] == "container"], [t for r, t in got if r["kind"] != "container"])


def run(argv: list[str], layout: config.Layout, hold, hold_instance, local: bool = False) -> int:
    from .. import project
    from ..providers import container
    a = parse(argv)
    proj = project.need()
    if a.targets and a.all:
        ui.die("name the targets, or --all for every one: not both", ui.USAGE)
    if not a.targets and not (a.all or a.containers or a.vms):
        picked = pick(proj, layout, a.node)
        if picked is None:
            return 0
        containers, vms = picked
    else:
        containers, vms = split_targets(a.targets, proj, layout)
    if a.vms:
        containers = []
    if a.containers:
        vms = []
    group_names = [] if a.vms or a.containers else [v for v in vms if isinstance(v, GroupName)]
    vms = [v for v in vms if not isinstance(v, GroupName)]
    from ..mobile import projectapp
    devices = [v for v in vms if projectapp.looks_like(v)]
    vms = [v for v in vms if not projectapp.looks_like(v)]
    if a.node:
        devices = [projectapp.on_node(d, a.node, layout) for d in devices]
    if (containers or vms) and not proj.checks_dir:
        ui.die(f"no [checks] dir in {proj.root / 'wjtest.toml'}: wjtest test runs the project's checks (docs/checks.md)")
    if containers:
        project.refuse_local(proj, f"testing in containers ({', '.join(map(str, containers))})")
    if not containers and not vms and not devices and not group_names:
        what = "containers" if a.containers else "machines" if a.vms else "targets"
        ui.die(f"no {what} to test: list them in [targets] of {proj.root / 'wjtest.toml'} "
               "(containers = [...], vms = [...]), or name them: wjtest test <target>... "
               f"(Docker targets: {' '.join(t for t in container.TARGETS if container.has_desktop(t))})")
    if a.watch and vms:
        ui.die("--watch keeps the containers running, so the machines would never start: "
               "wjtest test --containers --watch")
    if vms and local:
        ui.die("wjtest test leases its machines through wjtestd: leave out --local (or --containers)")
    from ..run import core as runcore
    run_id = util.run_id()
    out = proj.run_dir(run_id)
    out.mkdir(parents=True, exist_ok=True)
    # On the UI's Activity page as a run of its own: what this terminal shows, live, and the
    # report. Its log is in a hidden folder of the run's (a folder with a log.txt is a target's to
    # the report); each machine's deploy and check are runs of their own as well.
    names = [str(getattr(x, "label", x)) for x in [*containers, *vms, *devices, *group_names]]
    label = f"{proj.name} test"
    with runcore.recorded(layout, label, {"kind": "test", "name": names[0] if len(names) == 1 else f"{len(names)} targets",
                                          "targets": names}, out / ".console", label=label, project=proj.name,
                          command=" ".join(["wjtest test", *argv]) if argv else f"wjtest test {' '.join(names)}",
                          nest=True) as rec:
        rec.rc = _test(a, proj, layout, containers, vms, hold, hold_instance, run_id, out, rec.fields, devices, group_names)
    return rec.rc


def _test(a, proj: Project, layout: config.Layout, containers: list, vms: list, hold, hold_instance,
          run_id: str, out: Path, record: dict | None = None, devices: list | None = None,
          group_names: list | None = None) -> int:
    from ..containers import envs
    from ..providers import container
    t0 = time.time()
    done: list[dict] = []
    machine_rows: list[dict] = []
    if containers:
        holds = sorted({envs.resolve(t, proj).target for t in containers})
        if vms:
            ui.heading(f"containers: {', '.join(containers)}")
        with hold([container.hold_path(t) for t in holds], f"{proj.name} test"):
            done = container.check_containers(proj, layout, containers, a.watch, a.only, a.rebuild, run_id, out,
                                              repeat=a.repeat)
    if vms:
        if containers:
            ui.heading("machines")
        machine_rows = check_machines(proj, layout, list(dict.fromkeys(vms)), a.only, a.keep_failed, hold_instance,
                                      run_id, out, emulated=a.emulated, node=a.node, auto=a.auto, repeat=a.repeat)
    if devices:
        from ..mobile import projectapp
        machine_rows += projectapp.test_devices(proj, layout, list(dict.fromkeys(devices)), run_id, out, a.keep_failed)
    machine_rows += [test_group(n, proj, layout, out, a.keep_failed) for n in group_names or []]
    return finish(proj, run_id, out, done, machine_rows, t0, record)


def test_group(name: GroupName, proj: Project, layout: config.Layout, out: Path, keep_failed: bool) -> dict:
    """One of [targets] groups or networks: its own test, as a row of the summary."""
    from ..providers.container import counts
    from ..run import groups, networks
    from . import groupcmds
    kind = name.kind
    ui.heading(f"{kind} {name}")
    t0, folder = time.time(), f"{kind}-{name}"
    try:
        d = (networks.definition(str(name), proj, testing=True) if kind == "network"
             else groups.definition(str(name), groups.defined(proj)[name], f"[groups.{name}]", testing=True))
        r = groupcmds.recorded(d, proj, proj.root, layout, out / folder, keep_failed, f"wjtest {kind} test {name}")
    except ui.Fatal as e:
        ui.bad(f"{kind} {name}: {e}")
        r = {"result": "error", "why": str(e), "tests": None}
    return {"name": f"{kind} {name}", "kind": kind, "result": r["result"], "checks": counts(out / folder / "results.json"),
            "minutes": f"{(time.time() - t0) / 60:.0f}", "report": "",
            "data": {"why": r["why"], "tests": r["tests"], "dir": str(out / folder)}}


def finish(proj: Project, run_id: str, out: Path, containers: list[dict], machine_rows: list[dict], t0: float,
           record: dict | None = None) -> int:
    """The summary (summary.md, the terminal's), --json's object, the report; the exit status:
    0 when every target passed or was skipped; 77 (refused) when none failed but one was
    skipped for the user's permission."""
    from ..providers.container import counts
    lines = [f"# wjtest test {run_id}", "", f"{proj.name}'s checks on its targets.", "",
             "| Target | Kind | Result | Checks | Network | Minutes | Report |", "|---|---|---|---|---|---|---|"]
    print()
    ui.heading("summary")
    shown: list[tuple[str, str, str, str]] = []
    for c in containers:
        t = c["target"]
        report = f"{t}/report.md" if (out / t / "report.md").exists() else ""
        cnt = counts(out / t / "results.json")
        net = network_line(out / t / "network.json")
        lines.append(f"| {t} | container | {c['result']} | {cnt} | {net} |  | {f'[{report}]({report})' if report else ''} |")
        shown.append((t, c["result"], cnt or c.get("why", ""), ""))
    for r in machine_rows:
        net = network_line(out / r["report"].rsplit("/", 1)[0] / "network.json") if r["report"] else ""
        rep = f"[{r['report']}]({r['report']})" if r["report"] else ""
        lines.append(f"| {r['name']} | {r.get('kind', 'machine')} | {r['result']} | {r['checks']} | {net} | {r['minutes']} | {rep} |")
        why = (r["data"].get("why") or "").strip().splitlines()
        shown.append((r["name"], r["result"], r["checks"] or (why[0][:100] if why else ""), r["minutes"]))
    for name, result, cnt, mins in shown:
        msg = f"{name:<24} {result:<12} {cnt}" + (f"  ({mins} min)" if mins else "")
        (ui.ok if result == "passed" else ui.meh if result == "skipped" else ui.bad)(msg)
    (out / "summary.md").write_text("\n".join(lines) + "\n")
    ui.emit({"run": run_id, "dir": str(out), "containers": containers,
             "machines": [{"ref": None, "rc": None, "checks": None, "tests": None, "dir": None, "screen": None,
                           **r["data"], "machine": r["name"], "result": r["result"],
                           "why": r["checks"] if r["result"] == "skipped" else r["data"].get("why", "")}
                          for r in machine_rows if r.get("kind") not in ("group", "network")],
             "groups": [{"group": r["name"].removeprefix("group "), "result": r["result"], **r["data"]}
                        for r in machine_rows if r.get("kind") == "group"],
             "networks": [{"network": r["name"].removeprefix("network "), "result": r["result"], **r["data"]}
                          for r in machine_rows if r.get("kind") == "network"]})
    secs = time.time() - t0
    ui.log(f"{int(secs // 60)} min {int(secs % 60)} s; summary: {out / 'summary.md'}")
    from .. import reporting
    reporting.finish(out, "test", proj)
    results = [c["result"] for c in containers] + [r["result"] for r in machine_rows]
    if record is not None:
        # Its record's (Activity): how its targets did, and the ones that didn't pass.
        record.update(tests={"passed": results.count("passed"), "skipped": results.count("skipped"),
                             "failed": sum(1 for x in results if x not in ("passed", "skipped"))},
                      failures=[f"{n}: {res}" for n, res, _c, _m in shown if res not in ("passed", "skipped")])
    if not all(x in ("passed", "skipped") for x in results):
        return 1
    # Nothing failed, but a target needs the user's permission: the agent's sign to ask (77).
    return ui.REFUSED if any(r["data"].get("refused") for r in machine_rows) else 0


def check_machines(proj: Project, layout: config.Layout, items: list, only: str | None, keep_failed: bool,
                   hold_instance, run: str, out: Path, emulated: bool = False, node: str | None = None,
                   auto: bool | None = None, repeat: int = 1) -> list[dict]:
    """wjtest test's machines, one after another, each on a fresh lease: lease (on the project's
    layer, built when needed), deploy, check, release. items: machine names, environments on
    them, a target by what it needs (the machine that fits it, or skipped when
    none does). Each one's row: {name, result, checks, minutes, report, data}."""
    from . import guestcmds
    from ..client import Client, DaemonError
    from .clientcmds import fmt_left, project_layer, wait_lease
    from ..providers.container import counts

    from ..catalog import targets as tg
    names, wanted, unfit = [], {}, []
    for it in items:
        w = it if isinstance(it, tg.Want) else tg.by_name(proj, it) or (
            tg.parse(it, layout) if tg.is_description(it) else tg._bare_blueprint(it, layout))
        if w is None:
            names.append(it)
            continue
        found = tg.fits(w, layout, proj)
        if not found:
            unfit.append(w)
            continue
        spec = f"{w.env}@vm:{found[0].ref}" if w.env else found[0].ref
        ui.log(f"{w.label}: on {found[0].ref}" + (f" (one of {len(found)})" if len(found) > 1 else ""))
        wanted[spec] = w
        names.append(spec)
    c = Client(layout).ensure()
    # Where each runs: --node, a computer named in front, or placed (--auto, [placement] auto).
    from ..catalog import placement
    from ..catalog import vmenvs
    named: dict[str, vmenvs.Named] = {}
    want_of: dict[str, tg.Want] = {}
    placed = []
    for n in names:
        x = vmenvs.parse(n, layout, proj)
        ref = placement.place(c, layout, x.ref if x else n, node=node, auto=auto, emulated=emulated)
        if x:
            at_node, x.machine = nodes.split(ref, layout)
            x.node = at_node or ""
            named[x.label] = x
        placed.append(x.label if x else ref)
        if n in wanted:
            want_of[placed[-1]] = wanted[n]
    names = list(dict.fromkeys(placed))
    defined = set(machines.names())
    rows: list[dict] = []

    def row(name: str, result: str, checks: str, minutes: str = "", report: str = "", data: dict | None = None) -> None:
        rows.append({"name": name, "result": result, "checks": checks, "minutes": minutes, "report": report,
                     "data": data or {}})
    for w in unfit:
        ui.meh(f"{w.label}: skipped (no machine fits it here: {tg.build_hint(w)})")
        row(w.label, "skipped", "nothing fits")

    total = len(names)
    for idx, name in enumerate(names):
        t0 = time.time()
        x = named.get(name)
        ref = x.ref if x else name
        node, machine = nodes.split(ref, layout)
        at = remotevm.prefix(node)
        if node:
            # A machine on a node ([targets] names it <node>/<machine>).
            try:
                built = remotevm.load(ref, layout, c, instance=False).built()
            except ui.Fatal as e:
                ui.meh(f"{name}: skipped ({e})")
                row(name, "skipped", "unavailable")
                continue
            if not built:
                ui.meh(f"{name}: skipped (not built on {node})")
                row(name, "skipped", "not built")
                continue
        elif machine not in defined:
            ui.meh(f"{name}: skipped (not added: wjtest machine add)")
            row(name, "skipped", "not added")
            continue
        elif not guests.load(machine, layout).usable():
            ui.meh(f"{name}: skipped (not built: wjtest vm create {name})")
            row(name, "skipped", "not built")
            continue
        ui.heading(f"{want_of[name].label}: {name}" if name in want_of else name)
        lease = None
        result, ref, why = "failed", name, ""
        try:
            layer = vmenvs.ensure(x, layout, c, project=proj) if x else project_layer(c, name, layout)
            try:
                lease = c.request("POST", f"{at}/leases", {"target": f"qemu:{machine}", "env": dict(os.environ),
                                                           "layer": layer, "emulated": emulated})
            except DaemonError as e:
                if "--emulated" in e.args[0]:          # another CPU there: only with --emulated
                    ui.meh(f"{name}: skipped ({e.args[0].split(':')[0]}: emulated, many times slower; "
                           "wjtest test --emulated includes it)")
                    row(name, "skipped", "emulated here")
                    continue
                if not_started := never_started(e):
                    ui.meh(f"{name}: skipped ({not_started}: {e.args[0]})")
                    row(name, "skipped", not_started, data={"why": str(e.args[0]), "refused": e.code == ui.REFUSED})
                    continue
                ui.die(e.args[0])
            ref = f"{node}/{lease['ref']}" if node else lease["ref"]
            ui.log(f"lease {lease['id']}: {ref}")
            if wait_lease(c, lease, at):
                ui.die(f"{ref} did not start")
            from ..providers.qemu import VM
            vm = remotevm.vm(ref, layout, c) if node else VM(guests.load(ref, layout), layout)
            if not vm.ssh_ok("exit"):
                ui.log(f"waiting for {ref} to answer SSH (Windows takes a while on its first boot)")
                if not vm.wait_ssh(600):
                    if vm.g.physical:              # a computer that's off or away: it never started
                        ui.meh(f"{name}: skipped (not reachable: {ref} does not answer SSH)")
                        row(name, "skipped", "not reachable", data={"ref": ref, "why": f"{ref} does not answer SSH"})
                        _release(c, lease, keep=False, at=at)
                        continue
                    ui.die(f"{ref} does not answer SSH")
            tg.apply_session(want_of.get(name), vm)
            # Progress across the whole run: this machine's share, deploy then check.
            lo, hi = 100 * idx / total, 100 * (idx + 1) / total
            with hold_instance(ref, f"{proj.name} deploy"):
                progress.scope(f"{name} ({idx + 1}/{total}): ", lo, (lo + hi) / 2)
                guestcmds.deploy(ref, proj, layout, run=run)
            with hold_instance(ref, f"{proj.name} check"):
                progress.scope(f"{name} ({idx + 1}/{total}): ", (lo + hi) / 2, hi)
                rc = guestcmds.check(ref, proj, layout, only, run=run, repeat=repeat)
            progress.scope()
            result = "passed" if rc == 0 else "failed"
        except ui.Fatal as e:
            ui.bad(f"{name}: {e}")
            result, why = "error", str(e)
        except BaseException:
            # Ctrl+C, or anything unexpected: the run ends here, its lease doesn't outlive it
            # (it would hold the machine until it went idle).
            if lease:
                with contextlib.suppress(Exception):
                    _release(c, lease, keep=False, at=at)
            raise
        slug = ref.replace("/", "@")
        report = f"{slug}/report.md" if (out / slug / "report.md").exists() else ""
        mins = f"{(time.time() - t0) / 60:.0f}"
        shown = f"{want_of[name].label} ({name})" if name in want_of else name
        row(shown, result, counts(out / slug / "results.json"), mins, report,
            {"ref": ref, "why": why, **guestcmds.check_data(out / slug, 0 if result == "passed" else 1)})
        if lease:
            keep = keep_failed and result != "passed"
            _release(c, lease, keep=keep, at=at)
            if keep:
                x = c.request("GET", f"{at}/leases/{lease['id']}")
                rel = f"{node}/{lease['id']}" if node else lease["id"]
                ui.log(f"kept {ref} for a look ({fmt_left(x)} left): wjtest ssh {ref}; wjtest release {rel}")

    return rows


def never_started(e) -> str:
    """Why a target's lease was never had, in two or three words, when that's no failure of the
    project's: wjtestd refused it (an AI agent without the permission), or the computer it's on
    didn't answer. "" for any other error."""
    if getattr(e, "code", None) == ui.REFUSED:
        return "needs the user's permission"
    if getattr(e, "status", None) in (502, 504):
        return "not reachable"
    return ""


def _release(c, lease: dict, keep: bool, at: str = "") -> None:
    if keep:
        return
    from ..client import DaemonError
    # The check's own hold on the instance ends when its connection closes, which on a node can
    # be a moment after the check returns: a hold is waited out briefly, never forced.
    for attempt in range(10):
        try:
            r = c.request("DELETE", f"{at}/leases/{lease['id']}")
            break
        except DaemonError as e:
            if "is held by" in str(e.args[0]) and attempt < 9:
                time.sleep(1)
                continue
            ui.warn(f"could not release {lease['id']}: {e.args[0]}")
        return
    for jid in r.get("jobs", []):   # wait for the stop, so its memory is free for the next one
        c.follow({"id": jid}, at)


def network_line(f: Path) -> str:
    """network.json (what the VM's network did while its checks ran) in a few words."""
    try:
        act = json.loads(f.read_text())
    except (OSError, ValueError):
        return ""
    if act.get("verdict"):                      # [network] processes: what they did, first
        from ..network import netwatch
        v = act["verdict"]
        return ("✗ " if v["state"] == "failed" else "✓ " if v["state"] == "ok" else "") + netwatch.judge_line(v)
    flows = [x for x in act.get("flows", []) if x.get("kind") not in ("wjtest", "setup") and not x.get("system")]
    quiet = sum(1 for x in flows if x.get("state") != "answered")
    looks = len([x for x in act.get("lookups", []) if not x.get("system")])
    if not flows and not looks:
        return "none" + (" (blocked)" if act.get("network") is False else "")
    return (f"{len(flows)} destination{'s' if len(flows) != 1 else ''}" + (f", {quiet} unanswered" if quiet else "")
            + (f", {looks} lookup{'s' if looks != 1 else ''}" if looks else "")
            + (" (blocked)" if act.get("network") is False else ""))
