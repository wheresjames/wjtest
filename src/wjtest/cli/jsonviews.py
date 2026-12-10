"""--json: what the listing commands give as data (the rest say what they printed)."""

from __future__ import annotations

from .. import config


def _c(layout):
    from ..client import Client
    return Client(layout).ensure()


def _get(path: str):
    return lambda layout, rest: _c(layout).request("GET", path)


def _jobs(layout, rest):
    keys = ("id", "title", "state", "rc", "user", "agent", "refs", "created", "started", "ended", "note")
    from . import background
    return [*background.listing(layout),
            *[{k: j.get(k) for k in keys} for j in _c(layout).request("GET", f"/jobs?limit={200 if '--all' in rest else 20}")]]


def _runs(layout, rest):
    keys = ("id", "name", "state", "rc", "target", "project", "command", "tests", "kept", "dir", "agent", "created", "started", "ended")
    return [{k: r.get(k) for k in keys} for r in _c(layout).request("GET", f"/runs?limit={200 if '--all' in rest else 25}")]


def lease_row(x: dict, pre: str = "") -> dict:
    left = x.get("left_s") or {}
    return {"id": x["id"], "ref": pre + x["ref"], "state": x["state"], "user": x["user"], "kept": x.get("kept", False),
            "agent": ((x.get("info") or {}).get("client") or {}).get("agent", ""),
            "left_s": min(left.values()) if left else None, "position": x.get("position") or None}


def _leases(layout, rest):
    from ..sharing import nodes
    from ..client import DaemonError
    c, out = _c(layout), []
    for at, pre in [("", ""), *[(f"/nodes/{n.name}", n.name + "/") for n in nodes.all_nodes(layout)]]:
        try:
            out += [lease_row(x, pre) for x in c.request("GET", f"{at}/leases" + ("?all=1" if "--all" in rest else ""), timeout=15)]
        except (OSError, DaemonError) as e:
            out.append({"computer": pre.rstrip("/"), "error": str(e)})
    return out


def _envs(layout, rest):
    from ..containers import envs
    return envs.list_envs()


def _aliases(layout, rest):
    from ..catalog import aliases
    return {**aliases.table(), **aliases.layer_aliases()}


def machines_list(layout, rest=()):
    from ..catalog import guests
    out = []
    for name in guests.names():
        g = guests.load(name, layout)
        v = None if g.physical else g.image()
        insts = layout.instances / name
        out.append({"name": name, "os": g.os, "description": g.desc, "physical": bool(g.physical), "built": bool(v),
                    "image": v.name if v else None, "arch": g.arch,
                    "vms": sorted(x.name for x in insts.iterdir() if x.is_dir()) if insts.is_dir() else []})
    return out


def containers_list(layout, rest=()):
    from ..providers import container as cp
    built = set(cp.built_targets())
    return [{"name": t, "built": t in built, "desktop": bool(cp.has_desktop(t)),
             "screen": cp.driver(t) not in ("none", "gnome")} for t in cp.TARGETS]


def _layers(layout, rest):
    return _c(layout).request("GET", "/layers")


def _storage(layout, rest):
    from . import plans
    from .. import util
    return {"home": str(layout.root), "free_gb": util.free_gb(layout.root),
            "bytes": {d.name: plans._bytes(d) for d in (layout.downloads, layout.images, layout.layers, layout.instances) if d.exists()}}


VIEWS = {
    ("jobs",): _jobs, ("leases",): _leases, ("runs",): _runs, ("runs", "list"): _runs, ("env",): _envs, ("env", "list"): _envs,
    ("alias",): _aliases, ("alias", "list"): _aliases, ("machine",): machines_list, ("machine", "list"): machines_list,
    ("vm", "list"): machines_list, ("container", "list"): containers_list,
    ("blueprint", "list"): lambda layout, rest: [{"name": b["name"], "kind": b.get("kind"), "description": b.get("description") or b.get("desc") or ""}
                                                 for b in _c(layout).request("GET", "/blueprints")],
    ("layer", "list"): _layers, ("storage",): _storage, ("node", "list"): _get("/nodes"), ("daemon", "status"): _get("/info"),
}


def view(argv: list[str], layout: config.Layout):
    """The command's data, as a 1-tuple, when it's one of the listings (else None)."""
    words = [a for a in argv if a != "--all"]
    fn = VIEWS.get(tuple(words))
    return (fn(layout, argv[1:]),) if fn else None
