"""A target's container images from the CLI, as the Docker page shows them: the tree of base,
setup and project images, making an older setup current, removing an older base or setup.

    wjtest container tree [target...]
    wjtest container make-current <target> <setup-id>
    wjtest container rm-image <target> <base-or-setup-id>

Through wjtestd when it runs (its checks: a build under way), else (--local) on the engine
directly. Ids are the short ones `container tree` prints.
"""

from __future__ import annotations

from .. import config, ui
from ..client import Client, DaemonError

USAGE = ("wjtest container tree [target...] | make-current <target> <setup-id> | "
         "rm-image <target> <base-or-setup-id>")


def _client(local: bool) -> Client | None:
    if local:
        return None
    c = Client(config.Layout())
    return c.ensure()


def _trees(c: Client | None, targets: list[str]) -> dict[str, dict]:
    from ..providers import container as cp
    if c is not None:
        rows = c.request("GET", "/containers", timeout=120)["targets"]
        out = {t["target"]: t.get("tree") for t in rows if t.get("tree")}
    else:
        e = cp.util.need_engine()
        out = {t: cp.layer_tree(e, t, cp.project_images(e, t)) for t in cp.built_targets()}
    if targets:
        missing = [t for t in targets if t not in out]
        if missing:
            ui.die(f"not built: {', '.join(missing)} (wjtest container list)")
        out = {t: out[t] for t in targets}
    return out


def tree(c: Client | None, targets: list[str]) -> int:
    trees = _trees(c, targets)
    if not trees:
        print("no container images built (wjtest container build <target>)")
        return 0
    for t, tr in trees.items():
        print(t)
        for b in tr["bases"]:
            label = f"base {b['id']}" if b["id"] else "(no separate base)"
            print(f"  {label}{'  current' if b['current'] else ''}")
            for s in b["setups"]:
                print(f"    setup {s['id']}{'  current' if s['current'] else ''}")
                for p in s["projects"]:
                    print(f"      project {p}")
        for p in tr.get("unplaced", []):
            print(f"  project {p}  (its setup is gone)")
    return 0


def make_current(c: Client | None, target: str, setup: str) -> int:
    from ..providers import container as cp
    if c is not None:
        out = c.request("POST", f"/containers/{target}/make-current", {"setup": setup})
    else:
        try:
            out = cp.make_current(cp.util.need_engine(), target, setup)
        except (ValueError, RuntimeError) as e:
            ui.die(str(e))
    ui.log(f"{target}: setup {out['setup']} on base {out['base']} is current"
           + (f" (was {out['was']['setup']})" if out.get("was", {}).get("setup") else ""))
    return 0


def rm_image(c: Client | None, target: str, image: str) -> int:
    """An older base (with everything on it) or an older setup (with its project images)."""
    from ..providers import container as cp
    tr = _trees(c, [target])[target]
    kind = ("base" if any(b["id"] == image[:12] and b["id"] for b in tr["bases"]) else
            "setup" if any(s["id"] == image[:12] for b in tr["bases"] for s in b["setups"]) else "")
    if not kind:
        ui.die(f"no image {image} of {target} (wjtest container tree {target})")
    if c is not None:
        out = c.request("DELETE", f"/containers/{target}/{kind}s/{image[:12]}", timeout=600)
    else:
        e = cp.util.need_engine()
        try:
            out = (cp.remove_old_base if kind == "base" else cp.remove_old_setup)(e, target, image[:12])
        except (ValueError, RuntimeError) as ex:
            ui.die(str(ex))
    for x in out["removed"]:
        ui.log(f"removed {x}")
    return 0


def run(argv: list[str], local: bool) -> int:
    sub, rest = argv[0], argv[1:]
    try:
        c = _client(local)
        if sub == "tree":
            return tree(c, rest)
        if sub == "make-current" and len(rest) == 2:
            return make_current(c, *rest)
        if sub == "rm-image" and len(rest) == 2:
            return rm_image(c, *rest)
    except DaemonError as e:
        ui.die(str(e))
    ui.die(USAGE)


def stop(argv: list[str], layout) -> int:
    """wjtest container stop <container>...: stopped and removed, what it wrote with it."""
    from urllib.parse import quote

    from ..client import Client, DaemonError
    if not argv or any(a.startswith("-") for a in argv):
        ui.die("wjtest container stop <container>...", code=ui.USAGE)
    c = Client(layout).ensure()
    for name in argv:
        try:
            c.request("DELETE", f"/docker/containers/{quote(name.removeprefix('container:'))}", timeout=150)
        except DaemonError as e:
            ui.die(e.args[0])
        ui.log(f"{name} is gone")
    return 0


def ps_rows(layout, everything: bool = False) -> list[dict]:
    """wjtest's containers (its images', wjtest term's, the Docker page's Start's, agents')."""
    import json
    import subprocess

    from .. import agents, util
    e = util.need_engine()
    r = subprocess.run([e, "ps", "--no-trunc", *(["-a"] if everything else []), "--format", "{{json .}}"], capture_output=True, text=True)
    if r.returncode != 0:
        ui.die(r.stderr.strip() or "the container engine didn't answer")
    made = {x["id"]: x for x in agents.list_made(layout) if x["what"].startswith("container:") and x.get("id")}
    out = []
    for ln in r.stdout.splitlines():
        try:
            x = json.loads(ln)
        except ValueError:
            continue
        labels = dict(kv.split("=", 1) for kv in str(x.get("Labels") or "").split(",") if "=" in kv)
        name, cid = str(x.get("Names", "")), str(x.get("ID", ""))
        if not (name.startswith("wjtest-") or labels.get("wjtest.started") or cid in made):
            continue
        a = made.get(cid, {})
        out.append({"name": name, "image": x.get("Image"), "target": labels.get("wjtest.target", ""), "state": x.get("State"),
                    "status": x.get("Status"), "run": labels.get("wjtest.run", ""), "agent": a.get("agent", ""), "until": a.get("until"),
                    "screen": "->5900" in str(x.get("Ports") or "") and not _headless(labels.get("wjtest.target", ""))})
    return out


def _headless(target: str) -> bool:
    """A desktop with no screen to show (GNOME on Wayland)."""
    from ..providers import container as cp
    try:
        return bool(target) and cp.driver(target) == "gnome"
    except Exception:  # noqa: BLE001 - a target whose blueprint is gone
        return False


def ps(argv: list[str], layout) -> int:
    import time
    if set(argv) - {"--all"}:
        ui.die("wjtest container ps [--all]", code=ui.USAGE)
    rows = ps_rows(layout, "--all" in argv)
    ui.emit(rows)
    for x in rows:
        left = f"  {x['agent']}, {max(0, int((x['until'] or 0) - time.time()) // 60)} min left" if x["agent"] else ""
        print(f"{x['name']:<52} {x['status']:<18} {x['target'] or x['image']}{left}")
    if not rows:
        print("none of wjtest's containers " + ("exist" if "--all" in argv else "are running (--all: stopped ones too)"))
    return 0
