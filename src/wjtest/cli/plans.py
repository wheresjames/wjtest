"""--dry-run: what a command that deletes or stops would delete or stop, and nothing done (docs/agents.md)."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

from .. import config, ui, util


def _bytes(p: Path) -> int:
    """What a folder takes on disk (sparse disks as they are)."""
    n = 0
    for d, _, files in os.walk(p) if p.is_dir() else [(p.parent, [], [p.name])] if p.exists() else []:
        for f in files:
            try:
                st = os.lstat(os.path.join(d, f))
                n += getattr(st, "st_blocks", 0) * 512 or st.st_size
            except OSError:
                pass
    return n


def _row(kind: str, name: str, at: Path | None = None, size: int | None = None, note: str = "", act: str = "delete") -> dict:
    r = {"what": kind, "name": name, "act": act}
    if at is not None:
        r.update(path=str(at), bytes=_bytes(at))
    elif size is not None:
        r["bytes"] = size
    if note:
        r["note"] = note
    return r


def _machine(name: str) -> str:
    from ..catalog import aliases
    return aliases.resolve(name, "vm")


def _names_of(target: str) -> list[dict]:
    """The aliases and environments that go with a machine (vm:<name>) or a target."""
    from ..catalog import aliases
    from ..containers import envs
    plain = target.removeprefix("vm:")
    out = [_row("environment off it", n) for n, t in envs.placed() if t == target]
    out += [_row("alias", a) for a, t in aliases.table().items() if t == plain]
    out += [_row("alias", a) for a, v in aliases.layer_aliases().items() if v.endswith(f"@{target}")]
    return out


def _docker(prefix: str) -> list[dict]:
    e = util.engine()
    if not e:
        return []
    r = subprocess.run([e, "images", "--format", "{{.Repository}}:{{.Tag}}\t{{.ID}}\t{{.Size}}"], capture_output=True, text=True)
    return [_row("image", tag, note=f"{iid}, {size}") for tag, iid, size in
            (ln.split("\t") for ln in r.stdout.splitlines() if ln.count("\t") == 2)
            if tag.startswith((prefix + ":", prefix + "-base:", f"wjtest-base-{prefix.removeprefix('wjtest-')}:"))]


def _tools(target: str) -> list[dict]:
    from ..containers import envs
    with_ = []
    try:
        e = util.engine()
        for r in (envs.listing(e).get(target, []) if e else []):
            with_.append(_row("tools layer", r["key"], note=" ".join(r["toolsets"])))
    except Exception:  # noqa: BLE001 - the list is for saying, never in the way
        pass
    return with_


def machine(name: str, layout: config.Layout, *, disks: bool, card: bool) -> list[dict]:
    from ..catalog import machines
    m = _machine(name)
    if m not in machines.names():
        ui.die(f"no machine {name}")
    out = []
    if disks:
        for d, kind in ((layout.images / m, "image version"), (layout.layers / m, "layer"), (layout.instances / m, "VM")):
            out += [_row(kind, f"{m}/{x.name}", x) for x in sorted(d.iterdir()) if x.is_dir() and not x.is_symlink()] if d.is_dir() else []
    if card:
        out += [_row("machine", m), *_names_of(f"vm:{m}")]
    return out


def plan(argv: list[str], layout: config.Layout) -> list[dict] | None:
    """What it would delete; None for a command that has no dry run."""
    if argv[:2] == ["group", "down"]:
        from ..run import groups
        recs = groups.records(layout)
        return [_row("group", r["name"], note=f"{r['count']} nodes on " + ", ".join(p["at"] for p in r["parts"]))
                for r in recs if "--all" in argv or r["name"] in argv[2:]]
    if argv[:2] == ["network", "down"]:
        from ..run import networks
        return [_row("network", r["name"], note=", ".join(r["members"]) or "nothing on it")
                for r in networks.records(layout) if not r["own"] and ("--all" in argv or r["name"] in argv[2:])]
    from ..catalog import aliases
    from ..containers import envs
    from ..catalog import guests
    words = [a for a in argv if not a.startswith("-")]
    cmd, sub = words[0], words[1] if len(words) > 1 else ""
    args = words[2:]
    key = (cmd, sub)

    def want(n: int, usage: str) -> None:
        if len(args) < n:
            ui.die(f"wjtest {usage}")
    if key == ("vm", "rm"):
        want(1, "vm rm <machine>")
        return machine(args[0], layout, disks=True, card=False)
    if cmd == "machine" and sub in ("remove", "rm"):
        want(1, "machine remove <name> [--images]")
        return machine(args[0], layout, disks="--images" in argv, card=True)
    if cmd == "vm" and sub in ("discard", "reset") or cmd == "release":
        ref = (args if cmd == "vm" else words[1:])[:1]
        if not ref:
            ui.die(f"wjtest {cmd} <ref>")
        name, inst = guests.split_ref(ref[0])
        if cmd == "release" and "/" not in ref[0]:
            from ..client import Client
            lease = next((x for x in Client(layout).ensure().request("GET", "/leases") if x["id"] == ref[0]), None)
            if not lease:
                ui.die(f"no lease {ref[0]}")
            name, inst = guests.split_ref(lease["ref"])
        g = guests.load(f"{_machine(name)}/{inst}", layout)
        return [_row("VM's disk (what was written in it)" if sub == "reset" else "VM", g.ref, g.instance)] if g.instance.exists() else []
    if key == ("container", "rm"):
        want(1, "container rm <target>")
        out = []
        for t in args:
            if ":" in t:
                base, tag = t.split(":", 1)
                out.append(_row("project image", f"{aliases.resolve(base, 'docker')}:{tag}"))
                continue
            t = aliases.resolve(t, "docker")
            out += [*_docker(f"wjtest-{t}"), *_tools(t), *_names_of(t)]
        return out
    if key == ("container", "rm-image"):
        want(2, "container rm-image <target> <id>")
        return [_row("image", f"{args[0]} {args[1]}", note="and what's built on it")]
    if key == ("container", "tools") and "--rm" in argv:
        return [_row("tools layer", argv[argv.index("--rm") + 1])]
    if key == ("image", "rm"):
        want(2, "image rm <machine> <version>")
        m = _machine(args[0])
        at = layout.images / m / args[1]
        if not at.is_dir():
            ui.die(f"{m} has no version {args[1]}")
        out = [_row("image version", f"{m}/{args[1]}", at)]
        if "--with" in argv:
            from ..catalog import layers
            users = layers.users(guests.load(m, layout), layout)
            out += [_row("on it", n) for disk, ns in users.items() if Path(disk).is_relative_to(at.resolve()) for n in ns]
        return out
    if key == ("layer", "rm"):
        want(2, "layer rm <machine> <name>")
        m = _machine(args[0])
        at = layout.layers / m / args[1]
        if not at.is_dir():
            ui.die(f"{m} has no layer {args[1]}")
        return [_row("layer", f"{m}/{args[1]}", at)]
    if cmd == "clean":
        out = [_row("download", x.name, x) for x in sorted(layout.downloads.iterdir())] if layout.downloads.is_dir() else []
        if "--all" in argv:
            from ..providers.container import TARGETS
            for t in TARGETS:
                out += [x for x in _docker(f"wjtest-{t}") if x["name"].startswith(f"wjtest-{t}:")]
        return out
    if cmd == "env" and sub in ("rm", "remove", "off"):
        want(2 if sub == "off" else 1, f"env {sub} <name>" + (" <target>" if sub == "off" else ""))
        if args[0] not in envs.user_envs():
            ui.die(f"no environment {args[0]} on this computer")
        on = [t for n, t in envs.placed() if n == args[0] and (sub != "off" or t.removeprefix("vm:") == args[1].removeprefix("vm:"))]
        out = [] if sub == "off" else [_row("environment", args[0])]
        out += [_row("environment off it", t.removeprefix("vm:")) for t in on]
        out += [_row("alias", a) for a, v in aliases.layer_aliases().items() if any(v == f"env:{args[0]}@{t}" for t in on)]
        return out
    if cmd == "alias" and sub in ("rm", "remove"):
        want(1, "alias rm <name>")
        there = {**aliases.table(), **aliases.layer_aliases()}
        if args[0] not in there:
            ui.die(f"no alias {args[0]}")
        return [_row("alias", args[0], note=f"it names {there[args[0]]}")]
    if cmd == "runs" and sub in ("rm", "discard"):
        want(1, f"runs {sub} <run>")
        from ..client import Client, DaemonError
        try:
            r = Client(layout).ensure().request("GET", f"/runs/{args[0]}")
        except DaemonError as e:
            ui.die(e.args[0])
        out = [_row("run's record and log", args[0], note="its folder stays")] if sub == "rm" else []
        if k := r.get("kept"):
            out.append(_row("what it kept", str(k.get("ref") or k.get("container") or k)))
        return out
    if key == ("agent", "cleanup"):
        from . import agentcmds
        from .. import agents
        me = agents.current()
        only = argv[argv.index("--agent") + 1] if "--agent" in argv[:-1] else ""
        return [_row(x["what"], x["name"], note=x["agent"]) for x in agentcmds.running(layout, me or only)]
    if cmd == "blueprint" and sub == "delete":
        want(1, "blueprint delete <name>")
        return [_row("blueprint", args[0])]
    # Those that stop something: what they'd stop (act: stop), and what goes with it.
    if key == ("container", "stop"):
        want(1, "container stop <container>")
        there = _containers()
        out = []
        for n in (a.removeprefix("container:") for a in args):
            if n not in there:
                ui.die(f"no container {n} (wjtest container ps)")
            out.append(_row("container", n, note=f"{there[n]}: stopped and removed", act="stop"))
        return out
    if cmd == "vm" and sub in ("down", "kill"):
        want(1, f"vm {sub} <ref>")
        name, inst = guests.split_ref(args[0])
        g = guests.load(f"{_machine(name)}/{inst}", layout)
        how = "shut down" if sub == "down" else "turned off at once: what wasn't saved in it is lost"
        return [_row("VM", g.ref, note=how, act="stop")] if g.instance.exists() else []
    if cmd == "runs" and sub == "stop":
        want(1, "runs stop <run>")
        r = _daemon_get(layout, f"/runs/{args[0]}")
        return [_row("run", args[0], note=" ".join(r.get("argv") or [])[:80], act="stop")] if r.get("state") in ("queued", "running") else []
    if cmd == "cancel":
        if not words[1:]:
            ui.die("wjtest cancel <id>")
        i = words[1]
        if i.startswith("b-"):
            from . import background
            b = next((x for x in background.listing(layout) if x["id"] == i), None)
            if not b:
                ui.die(f"no background command {i} (wjtest jobs)")
            return [_row("background command", i, note=b["title"], act="stop")] if b["state"] == "running" else []
        j = _daemon_get(layout, f"/jobs/{i}")
        return [_row("job", i, note=" ".join(j.get("argv") or [])[:80], act="stop")] if j.get("state") in ("queued", "running") else []
    if cmd == "recipes" and sub in ("remove", "rm"):
        want(1, f"recipes {sub} <name>")
        from ..run import recipes
        have = recipes.repos()
        missing = [n for n in args if n not in have]
        if missing:
            ui.die(f"no pack repository {missing[0]} (wjtest recipes)")
        return [_row("pack repository", n, note=f"{have[n]}: its recipes ({n}:<name>) go with it") for n in args]
    return None


def _containers() -> dict[str, str]:
    """{name: its state} of every container."""
    e = util.engine()
    if not e:
        ui.die("no container engine here (wjtest doctor)")
    r = subprocess.run([e, "ps", "-a", "--format", "{{.Names}}\t{{.Status}}"], capture_output=True, text=True)
    return dict(ln.split("\t", 1) for ln in r.stdout.splitlines() if "\t" in ln)


def _daemon_get(layout: config.Layout, path: str) -> dict:
    from ..client import Client, DaemonError
    try:
        return Client(layout).ensure().request("GET", path)
    except DaemonError as e:
        ui.die(e.args[0])


OWN_DRY_RUN = (("image", "gc"), ("hostenv", "gc"))   # commands with a --dry-run of their own


def show(argv: list[str], layout: config.Layout) -> int:
    rows = plan([a for a in argv if a != "--dry-run"], layout)
    if rows is None:
        ui.die(f"wjtest {' '.join(argv[:2])} has no --dry-run: nothing was done", code=ui.USAGE)
    total = sum(r.get("bytes", 0) for r in rows)
    ui.emit({"dry_run": True, "would_delete": rows, "bytes": total})
    acts = {r.get("act", "delete") for r in rows}
    verb = "stop" if acts == {"stop"} else "delete" if acts == {"delete"} else "stop or delete"
    stops = argv[:1] in (["cancel"],) or tuple(argv[:2]) in (("container", "stop"), ("vm", "down"), ("vm", "kill"), ("runs", "stop"))
    print(f"nothing was done. It would {verb}:" if rows else f"nothing was done: there is nothing to {'stop' if stops else 'delete'}")
    for r in rows:
        size = f"  {r['bytes'] / 1024 ** 3:.1f} GiB" if r.get("bytes", 0) > 50 << 20 else f"  {r['bytes'] >> 20} MiB" if r.get("bytes") else ""
        print(f"  {r['what']:<20} {r['name']}{size}" + (f"  ({r['note']})" if r.get("note") else ""))
    return 0
