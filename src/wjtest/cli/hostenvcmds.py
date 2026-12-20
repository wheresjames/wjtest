"""wjtest hostenv: environments on this computer (hostenvs.py): an environment's toolsets from
conda-forge in a folder of wjtest's, apart from the computer's own tools and from other
environments, built once and reused.

    wjtest hostenv [list]                       each one: its toolsets, size, last use
    wjtest hostenv build <env> [toolset...]     build one (a named environment, toolsets, or both)
    wjtest hostenv build --toolsets cmake ninja
    wjtest hostenv build ... --keep             and kept on this computer (never cleaned up)
    wjtest hostenv run <env> -- <command>       a command in it (its tools first on PATH)
    wjtest hostenv rm <name>... | --all         remove them (built again when next asked for)
    wjtest hostenv clean                        micromamba's package cache: what no environment uses
    wjtest hostenv keep <name> [--off]          kept on this computer: never cleaned up (--off:
                                                a cache again, removed when unused)
    wjtest hostenv gc [--dry-run]               the unused ones ([host] unused_tools_days) and
                                                unfinished builds (wjtest image gc does it too)
"""

from __future__ import annotations

from .. import hostenvs, ui

USAGE = ("wjtest hostenv [list] | build <env> [toolset...] | build --toolsets T... | run <env> -- <command> | "
         "rm <name>... | rm --all | clean | keep <name> [--off] | gc [--dry-run]")


def _request(words: list[str]) -> dict:
    if words[:1] == ["--toolsets"]:
        return hostenvs.request(tools=words[1:])
    if not words:
        ui.die(USAGE, code=ui.USAGE)
    return hostenvs.request(words[0], tools=words[1:])


# A build job wjtestd runs for a computer with control of it (POST /hostenvs): that computer's
# own acceptances, as a run on a node uses them (run/nodehost.py). Only in such a job (WJTEST_JOB,
# set by wjtestd) and never for an AI agent: an agent's command never brings a licence.
BROUGHT = "WJTEST_JOB_LICENCES"


def _brought_licences() -> None:
    import json
    import os
    from .. import agents, licenses
    raw = os.environ.get(BROUGHT)
    # A job of wjtestd's, or a run's command on a node's computer (run/nodehost.py, hostrun):
    # what the computer that asked accepted.
    if not raw or not (os.environ.get("WJTEST_JOB") or os.environ.get("WJTEST_HOSTWORK_USER")) or agents.current():
        return
    try:
        got = json.loads(raw)
    except ValueError:
        return
    if isinstance(got, dict):
        licenses.GRANTED = {str(k): v for k, v in got.items() if isinstance(v, dict) and v.get("accepted")}


def _brought_toolsets() -> None:
    """A job of wjtestd's for another computer: the toolsets of its own it brought (kept by
    wjtestd: usertoolsets.receive)."""
    import os
    from .. import usertoolsets
    if os.environ.get("WJTEST_JOB"):
        usertoolsets.load_from_env()


def command(argv: list[str]) -> int:
    sub = argv[0] if argv else "list"
    rest = argv[1:]
    try:
        if sub == "list" and not rest:
            rows = hostenvs.listing()
            ui.emit(rows)
            if not rows:
                print(f"no environments on this computer yet ({hostenvs.root()})")
            for r in rows:
                state = f"used {r.get('used', '')[:16].replace('T', ' ')}" if r["complete"] else "unfinished"
                print(f"{r['name']:<44} {hostenvs.human(r.get('bytes', 0)):>9}  {state}  {' '.join(r.get('toolsets') or [])}")
            return 0
        if sub == "build":
            keep = "--keep" in rest
            _brought_licences()
            _brought_toolsets()
            he = hostenvs.build(_request([a for a in rest if a != "--keep"]))
            if keep:
                hostenvs.keep(he.name, True)
            ui.emit({"name": he.name, "path": str(he.path), **(he.record() or {})})
            print(he.path)
            return 0
        if sub == "run":
            if "--" not in rest or rest.index("--") == 0 or rest.index("--") == len(rest) - 1:
                ui.die(USAGE, code=ui.USAGE)
            i = rest.index("--")
            _brought_licences()
            _brought_toolsets()
            he = hostenvs.build(_request(rest[:i]))
            import os
            import shlex
            from pathlib import Path
            # The tools' caches: a run's own when it runs this (WJTEST_CACHE: a project's, on a
            # node's work folder too), else one named after the folder.
            cache = Path(os.environ["WJTEST_CACHE"]) if os.environ.get("WJTEST_CACHE") \
                else hostenvs.cache_dir(Path.cwd().name or "root")
            cache.mkdir(parents=True, exist_ok=True)
            r = hostenvs.run(he, shlex.join(rest[i + 1:]), extra={**hostenvs.cache_vars(cache), "WJTEST_CACHE": str(cache)})
            return r.returncode
        if sub == "rm" and rest:
            names = [r["name"] for r in hostenvs.listing(sizes=False)] if rest == ["--all"] else rest
            for n in names:
                try:
                    hostenvs.remove(n)
                except BlockingIOError:
                    ui.die(f"{n} is being built: try again when it's done")
                print(f"removed {n}")
            ui.emit({"removed": names})
            return 0
        if sub == "keep" and len([a for a in rest if a != "--off"]) == 1:
            name, on = next(a for a in rest if a != "--off"), "--off" not in rest
            try:
                hostenvs.keep(name, on)
            except ValueError as e:
                ui.die(str(e))
            ui.emit({"name": name, "kept": on})
            ui.log(f"{name}: " + ("kept on this computer (never cleaned up)" if on else "a cache again (removed when unused)"))
            return 0
        if sub == "gc" and set(rest) <= {"--dry-run"}:
            dry = "--dry-run" in rest
            gone = hostenvs.gc(dry_run=dry)
            ui.emit([{"path": str(p), "why": why} for p, why in gone])
            for p, why in gone:
                ui.log(f"{'would remove' if dry else 'removed'} {p} ({why})")
            if not gone:
                ui.log("nothing to remove")
            return 0
        if sub == "clean" and not rest:
            said = hostenvs.clean_cache()
            ui.emit({"cache": said})
            print(said or "micromamba's package cache cleaned")
            return 0
    except ValueError as e:
        ui.die(str(e), code=ui.USAGE)
    ui.die(USAGE, code=ui.USAGE)
