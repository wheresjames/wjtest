"""wjtest toolset: the toolsets environments are made of: wjtest's own (recipes/toolsets.toml)
and this computer's (config.toml's [toolsets.<id>], usertoolsets.py).

    wjtest toolset list [--custom]      each toolset: id, group, where it's from, devices
    wjtest toolset show <id>            its definition; its device definition (driver, presets);
                                        a user's: its scripts too
    wjtest toolset add <id> --from FILE.toml [--script FILE]...
                                        a toolset of this computer's own: FILE.toml holds its
                                        keys (as a [toolsets.<id>] table's), each --script is
                                        copied into the config's toolsets/
    wjtest toolset review <id> [--yes]  its definition and scripts shown, and accepted: built
                                        on this computer only after that (again after a change)
    wjtest toolset remove <id>          taken out of config.toml (environments built with it stay)

Adding, reviewing and removing are the user's: an AI agent is refused.
"""

from __future__ import annotations

import json
import sys
import tomllib
from pathlib import Path

from .. import agents, toolsets, ui, usertoolsets

USAGE = "wjtest toolset [list [--custom]] | show <id> | add <id> --from FILE.toml [--script FILE]... | review <id> [--yes] | remove <id>"


def _person(what: str) -> None:
    if who := agents.current():
        raise agents.NotAllowed(f"{what} is the user's to do, not an AI agent's ({who.split(':')[0]}): "
                                "a toolset's script runs on this computer as its user")


def command(argv: list[str]) -> int:
    sub = argv[0] if argv else "list"
    rest = argv[1:]
    if sub == "list":
        custom_only = "--custom" in rest
        cat = toolsets.catalog()
        mine, bad = usertoolsets.own()
        seen = usertoolsets.reviewed()
        rows = []
        for tid, t in cat.items():
            origin = t.get("_origin", "")
            if custom_only and not origin:
                continue
            rows.append({"id": tid, "label": t["label"], "group": t.get("group", ""), "custom": origin,
                         "devices": isinstance(t.get("device"), dict),
                         **({"reviewed": seen.get(tid) == usertoolsets.digest(tid)} if tid in mine else {})})
        rows += [{"id": tid, "label": "", "group": "", "custom": "this computer", "error": why} for tid, why in bad.items()]
        ui.emit(rows)
        for r in rows:
            tags = [x for x in ("devices" if r.get("devices") else "", r["custom"],
                                "not reviewed" if r.get("reviewed") is False else "") if x]
            print(f"{r['id']:<22} {r.get('error') or r['label']}" + (f"  ({', '.join(tags)})" if tags else ""))
        return 0
    if sub not in ("show", "add", "review", "remove") or not rest:
        ui.die(USAGE, code=ui.USAGE)
    tid = rest[0]
    if sub == "add":
        _person("adding a toolset")
        return _add(tid, rest[1:])
    if sub == "remove":
        _person("removing a toolset")
        try:
            usertoolsets.remove(tid)
        except ValueError as e:
            ui.die(str(e))
        ui.emit({"removed": tid})
        print(f"{tid} removed (its scripts stay in {usertoolsets.scripts_dir()})")
        return 0
    cat = toolsets.catalog()
    if tid not in cat:
        bad = usertoolsets.own()[1]
        ui.die(f"{tid}: {bad[tid]}" if tid in bad else f"no toolset {tid} (wjtest toolset list)")
    if sub == "show":
        return _show(tid, cat[tid])
    # review
    _person("reviewing a toolset")
    if tid not in usertoolsets.own()[0]:
        ui.die(f"{tid} isn't one of this computer's own toolsets: nothing to review")
    print(usertoolsets.text(tid), end="")
    if "--yes" not in rest:
        if not sys.stdin.isatty():
            ui.die("review: answer in a terminal, or --yes once it's been read", code=ui.USAGE)
        if input(f"\n{tid}'s script runs on this computer as this user when an environment here uses it. Accept it? [y/N] ").strip().lower() not in ("y", "yes"):
            print("not accepted")
            return 1
    d = usertoolsets.mark_reviewed(tid)
    ui.emit({"id": tid, "reviewed": d})
    print(f"{tid}: accepted as it is now ({d})")
    return 0


def _add(tid: str, args: list[str]) -> int:
    src, scripts = None, {}
    i = 0
    while i < len(args):
        if args[i] in ("--from", "--script") and i + 1 < len(args):
            f = Path(args[i + 1]).expanduser()
            if not f.is_file():
                ui.die(f"{f}: no such file")
            if args[i] == "--from":
                src = f
            else:
                scripts[f.name] = f
            i += 2
        else:
            ui.die(USAGE, code=ui.USAGE)
    if src is None:
        ui.die("add: --from FILE.toml (its keys, as a [toolsets.<id>] table's)", code=ui.USAGE)
    try:
        entry = tomllib.loads(src.read_text())
    except tomllib.TOMLDecodeError as e:
        ui.die(f"{src}: {e}")
    if isinstance(entry.get("toolsets"), dict) and tid in entry["toolsets"]:
        entry = entry["toolsets"][tid]                  # a whole [toolsets.<id>] file
    try:
        t = usertoolsets.add(tid, entry, scripts)
    except ValueError as e:
        ui.die(str(e))
    ui.emit({"id": tid, "added": True})
    print(f"{tid} ({t['label']}) added; before it's built here: wjtest toolset review {tid}")
    return 0


def _show(tid: str, t: dict) -> int:
    from ..mobile import drivers
    entry = {k: v for k, v in t.items() if not k.startswith("_")}
    out = {"id": tid, "custom": t.get("_origin", ""), "entry": entry}
    try:
        defn = drivers.definition(tid)
    except drivers.DefinitionError as e:
        defn, out["device_error"] = None, str(e)
    if defn:
        out["device"] = {k: defn[k] for k in ("driver", "contract", "make", "start", "overhead_mb", "default")}
        out["device"]["presets"] = sorted(defn["presets"])
    ui.emit(out)
    if ui.JSON:
        return 0
    print(f"{tid}: {t['label']} ({t.get('_origin') or 'built in'})")
    if defn:
        print(f"devices: driver {defn['driver']}@{defn['contract']}; presets {', '.join(defn['presets'])} "
              f"(default {defn['default']}); start: {' '.join(defn['start'])}")
    elif out.get("device_error"):
        print(f"devices: {out['device_error']}")
    if t.get("_origin"):
        print(usertoolsets.text(tid), end="")
    else:
        print(json.dumps({k: v for k, v in entry.items() if k != "device"}, indent=2))
    return 0
