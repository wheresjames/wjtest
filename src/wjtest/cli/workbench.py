"""The workbench from the CLI: saving instances as layers,
checkpoints, kept instances, and the saved layers themselves. Everything goes through
wjtestd (a node's too, with <node>/ in front of the machine), which owns the instances.

    wjtest vm save-layer <ref> <name> [--note T] [--continue]
    wjtest vm checkpoint <ref> <name> [--note T]
    wjtest vm keep <ref> on|off
    wjtest vm port <ref> [list | add | on | off | rm | network]
    wjtest layer list [<machine>]
    wjtest layer note <machine> <name> <text>
    wjtest layer expires <machine> <name> <YYYY-MM-DD>|never
    wjtest layer rm <machine> <name> [--with]
    wjtest image rm <machine> <version> [--with]
    wjtest vm make-current <machine> [<version>]
"""

from __future__ import annotations

import datetime as dt
import sys

from .. import config
from ..catalog import guests
from ..sharing import nodes
from .. import ui
from ..client import Client, DaemonError
from .. import util


def _where(ref: str, layout: config.Layout) -> tuple[str, str, str]:
    """(API prefix, machine, instance) of a ref, local or <node>/<machine>[/<instance>]."""
    node, local = nodes.split(ref, layout)
    name, inst = guests.split_ref(local)
    return (f"/nodes/{node}" if node else ""), name, inst


def vm(argv: list[str], c: Client, layout: config.Layout) -> int:
    """wjtest vm save-layer | checkpoint | keep."""
    sub = argv[1]
    p = util.Parser(prog=f"wjtest vm {sub}")
    p.add_argument("ref")
    if sub == "keep":
        p.add_argument("on", choices=["on", "off"])
    else:
        p.add_argument("name")
        p.add_argument("--note", default="")
        if sub == "save-layer":
            p.add_argument("--continue", dest="cont", action="store_true",
                           help="start the instance again on the new layer")
    a = p.parse_args(argv[2:])
    at, name, inst = _where(a.ref, layout)
    base = f"{at}/instances/{name}/{inst}"
    try:
        if sub == "keep":
            out = c.request("POST", f"{base}/keep", {"kept": a.on == "on"})
            ui.log(f"{a.ref}: " + ("kept until discarded" if out.get("kept") else
                                   f"temporary (idle limit {out.get('idle_s', 0) // 60} min)"))
            return 0
        body = {"name": a.name, "note": a.note}
        if sub == "save-layer":
            body["continue"] = a.cont
        job = c.request("POST", f"{base}/{sub}", body)
    except DaemonError as e:
        ui.die(e.args[0])
    if job.get("layer") and job["layer"] != a.name:
        ui.log(f"the layer is named {job['layer']}")
    return c.follow(job, at)


PORT_USAGE = """\
usage: wjtest {0} port {1} [list]        its ports opened on this computer, and what listens in it
       wjtest {0} port {1} add <port> [<port here>]
       wjtest {0} port {1} on|off|rm <port>
       wjtest {0} port {1} network on|off     on this computer's network too, or on 127.0.0.1 alone
"""


def port(argv: list[str], c: Client, layout: config.Layout) -> int:
    """wjtest vm port, wjtest container port: ports opened on this computer (daemon/ports.py)."""
    from urllib.parse import quote
    box = argv[0] == "container"
    usage = PORT_USAGE.format(argv[0], "<container>" if box else "<ref>")
    a = argv[2:]
    if not a:
        print(usage, end="", file=sys.stderr)
        return 2
    if box:
        base = f"/docker/containers/{quote(a[0].removeprefix('container:'), safe='')}/ports"
    else:
        at, name, inst = _where(a[0], layout)
        base = f"{at}/instances/{name}/{inst}/ports"
    sub, rest = a[1] if len(a) > 1 else "list", a[2:]
    one = len(rest) == 1 and rest[0].isdigit()
    try:
        if sub == "list" and not rest:
            x = c.request("GET", base)
        elif sub == "add" and len(rest) in (1, 2):
            x = c.request("POST", base, {"port": rest[0], "host": rest[1] if len(rest) > 1 else None})
        elif sub in ("on", "off") and one:
            x = c.request("PATCH", f"{base}/{rest[0]}", {"on": sub == "on"})
        elif sub == "rm" and one:
            x = c.request("DELETE", f"{base}/{rest[0]}")
        elif sub == "network" and rest in (["on"], ["off"]):
            x = c.request("PUT", f"{base}/network", {"on": rest == ["on"]})
        else:
            print(usage, end="", file=sys.stderr)
            return 2
        here = (x["address"] or "*") if x["network"] else "127.0.0.1"
        for p in x["ports"]:
            print(f"{p['port']:<6} {here + ':' + str(p['host']):<22} {p['state']}" + (f": {p['why']}" if p["why"] else ""))
        for p in x["fixed"]:
            print(f"{p['port']:<6} {'127.0.0.1:' + str(p['host']):<22} set at its start")
        if x["network"] and x.get("firewall"):
            ui.log(f"{x['firewall']} is active: other computers reach only the ports it allows")
        if sub == "list" and x["running"]:
            have = {p["port"] for p in x["ports"]}
            for p in c.request("GET", f"{base}/listening"):
                if p["port"] not in have and not p["system"]:
                    print(f"{p['port']:<6} not opened: {p['program'] or 'a program'} listens on it")
    except DaemonError as e:
        ui.die(e.args[0])
    return 0


def layer(argv: list[str], layout: config.Layout) -> int:
    if not argv or argv[0] in ("-h", "--help", "help"):
        print(__doc__.split("\n\n", 1)[1].split('"""')[0].rstrip() + "\n")
        return 0
    sub, rest = argv[0], argv[1:]
    c = Client(layout).ensure()
    try:
        if sub == "list":
            rows = []
            for at, name in [_where(r, layout)[:2] for r in rest] or [("", "")]:
                for m, ls in c.request("GET", f"{at}/layers").items():
                    if name and m != name:
                        continue
                    rows += [(f"{at.removeprefix('/nodes/')}/{m}" if at else m, x) for x in ls]
            if not rows:
                print("no project or saved layers")
                return 0
            for m, x in rows:
                size = f"{x['bytes'] / 1024 ** 3:.1f} GiB"
                tools = x.get("tools") or {}
                kind = "tools" if tools else x.get("kind", "project")
                what = " ".join([*(tools.get("toolsets") or []), *(tools["packages"] if isinstance(tools.get("packages"), list) else [])]) \
                    if tools else x.get("note") or x.get("project") or ""
                what += f" (named {', '.join(x['aliases'])})" if x.get("aliases") else ""
                extra = f" (by {x['owner']})" if x.get("owner") else ""
                extra += f" until {x['expires']}" if x.get("expires") else ""
                print(f"{m:<22} {x['key']:<32} {kind:<8} {size:>8}  {what}{extra}")
            return 0
        if sub in ("note", "expires", "rm"):
            cascade = sub == "rm" and "--with" in rest
            rest = [a for a in rest if a != "--with"] if sub == "rm" else rest
            if len(rest) < (2 if sub == "rm" else 3):
                ui.die(f"wjtest layer {sub} <machine> <name>" + (" [--with]" if sub == "rm" else " <value>"))
            at, name, _ = _where(rest[0], layout)
            path = f"{at}/layers/{name}/{rest[1]}"
            if sub == "rm":
                # --with: the stopped VMs and project layers on it go first (a saved layer on it
                # refuses: it can't be made again).
                c.request("DELETE", path + ("?with=1" if cascade else ""), timeout=600)
                ui.log(f"deleted {rest[1]}" + (" and what was on it" if cascade else ""))
                return 0
            if sub == "note":
                body = {"note": " ".join(rest[2:])}
            else:
                v = rest[2]
                if v != "never":
                    try:
                        dt.date.fromisoformat(v)
                    except ValueError:
                        ui.die("expires: YYYY-MM-DD or never")
                body = {"expires": None if v == "never" else v}
            x = c.request("PATCH", path, body)
            ui.log(f"{x['key']}: " + (f"note \"{x.get('note', '')}\"" if sub == "note" else
                                      f"expires {x.get('expires') or 'never'}"))
            return 0
    except DaemonError as e:
        ui.die(e.args[0])
    ui.die("wjtest layer list|note|expires|rm (wjtest layer help)")
    return 2


# ---- inside disks (diskinfo): files, diffs, exports -------------------------------------------

DISK_USAGE = """\
usage: wjtest disk ls <machine> <disk> [path]       a directory of a disk (read-only)
       wjtest disk cat <machine> <disk> <path>      a file of it (up to 64 MB)
       wjtest disk diff <machine> <disk> [<other>] [--files [added|removed|changed]]
                                                   what <disk> changed against the disk it stands
                                                   on (or <other>): files and packages
       wjtest disk export <machine> <disk> [-o FILE] [--compress]
                                                   the disk and everything below it as one qcow2
       wjtest disk get <machine> <disk> <path> [-o FILE]
                                                   a folder as a .zip (default <folder>.zip here),
                                                   or a file (up to 64 MB), out of the disk

<disk> is a layer (base, setup, base@<version>, setup@<version>, a project or saved layer's
name) or vm:<name> (a stopped VM's disk). <machine> may start with a node: lab1/debian-xfce.
Files, diffs and packages need libguestfs (guestfs-tools, libguestfs-tools)."""


def disk(argv: list[str], layout: config.Layout, local: bool) -> int:
    import json
    import shutil
    from pathlib import Path

    from ..catalog import diskinfo
    if not argv or argv[0] in ("-h", "--help", "help"):
        print(DISK_USAGE)
        return 0
    sub, rest = argv[0], argv[1:]
    if local:
        # Run by wjtestd as jobs, with paths it checked.
        try:
            if sub == "diff" and len(rest) == 3:
                out = diskinfo.diff(Path(rest[0]), Path(rest[1]), log=ui.log)
                tmp = Path(rest[2] + ".part")
                tmp.write_text(json.dumps(out))
                tmp.rename(rest[2])
                return 0
            if sub == "export" and len(rest) >= 2:
                diskinfo.export(Path(rest[0]), Path(rest[1]), compress="--compress" in rest, log=ui.log)
                return 0
        except diskinfo.DiskError as e:
            ui.die(str(e))
        ui.die(f"wjtest disk {sub}: run by wjtestd")
    p = util.Parser(prog=f"wjtest disk {sub}", usage=DISK_USAGE)
    p.add_argument("machine")
    p.add_argument("disk")
    if sub == "ls":
        p.add_argument("path", nargs="?", default="/")
    elif sub == "cat":
        p.add_argument("path")
    elif sub == "diff":
        p.add_argument("other", nargs="?")
        p.add_argument("--files", nargs="?", const="all", choices=["all", "added", "removed", "changed"])
    elif sub == "export":
        p.add_argument("-o", "--output")
        p.add_argument("--compress", action="store_true")
    elif sub == "get":
        p.add_argument("path")
        p.add_argument("-o", "--output")
    else:
        print(DISK_USAGE)
        return 2
    a = p.parse_args(rest)
    at, name, _ = _where(a.machine, layout)
    c = Client(layout).ensure()
    base = f"{at}/disks/{name}"
    from urllib.parse import urlencode
    try:
        if sub == "ls":
            out = c.request("GET", f"{base}/ls?" + urlencode({"disk": a.disk, "path": a.path}), timeout=300)
            for e in out["entries"]:
                when = dt.datetime.fromtimestamp(e["mtime"]).strftime("%Y-%m-%d %H:%M") if e["mtime"] else ""
                tail = {"d": "/", "l": f" -> {e['link']}"}.get(e["kind"], "")
                print(f"{e['mode']:04o} {e['size']:>12} {when:16} {e['name']}{tail}")
            return 0
        if sub == "cat":
            import sys
            data = c.request("GET", f"{base}/cat?" + urlencode({"disk": a.disk, "path": a.path,
                                                               "limit": 64 * 1024 ** 2}), timeout=300)
            sys.stdout.buffer.write(data if isinstance(data, bytes) else json.dumps(data).encode())
            return 0
        if sub == "diff":
            body = {"disk": a.disk, **({"other": a.other} if a.other else {})}
            job = c.request("POST", f"{base}/diff", body)
            ui.log(f"{job['id']}: {job['a']} → {job['b']} (libguestfs looks at both disks, a minute at most)")
            rc = c.follow(job, at)
            if rc != 0:
                return rc
            res = c.request("GET", f"{at}/diffs/{job['diff']}", timeout=120)
            print_diff(res, a.files)
            return 0
        if sub == "get":
            return disk_get(c, base, a)
        if sub == "export":
            job = c.request("POST", f"{base}/export", {"disk": a.disk, "compress": a.compress})
            rc = c.follow(job, at)
            if rc != 0:
                return rc
            if not a.output:
                where = layout.state / "exports" / job["file"] if not at else f"{at}/exports/{job['file']}"
                ui.log(f"exported: {where}" + ("" if not at else " (on the node; -o FILE fetches it)"))
                return 0
            dest = Path(a.output).expanduser()
            if not at:
                shutil.move(str(layout.state / "exports" / job["file"]), dest)
                (layout.state / "exports" / job["file"]).with_suffix(".json").unlink(missing_ok=True)
            else:
                with open(dest, "wb") as f:
                    for chunk in c.stream(f"{at}/exports/{job['file']}"):
                        f.write(chunk)
                c.request("DELETE", f"{at}/exports/{job['file']}")
            ui.log(f"exported to {dest} ({dest.stat().st_size / 1024 ** 3:.1f} GiB, standalone qcow2)")
            return 0
    except DaemonError as e:
        ui.die(e.args[0])
    return 2


def image_rm(argv: list[str], layout: config.Layout) -> int:
    """wjtest image rm <machine> <version> [--with]: an image version that isn't current (its
    directory: base, setup, logs). --with: its stopped VMs and project layers go first."""
    cascade = "--with" in argv
    args = [a for a in argv if a != "--with"]
    if len(args) != 2:
        ui.die("wjtest image rm <machine> <version> [--with]")
    at, name, _ = _where(args[0], layout)
    try:
        Client(layout).ensure().request("DELETE", f"{at}/images/{name}/versions/{args[1]}" + ("?with=1" if cascade else ""),
                                        timeout=600)
    except DaemonError as e:
        ui.die(str(e))
    ui.log(f"{name}: version {args[1]} deleted" + (" with what was on it" if cascade else ""))
    return 0


def make_current(argv: list[str], layout: config.Layout) -> int:
    """wjtest vm make-current <machine> [<version>]: a finished version becomes current (new VMs
    and project layers start from it); by default the one before the current one. Through
    wjtestd, which refuses while the machine is being built."""
    from ..catalog import layers
    if not argv or len(argv) > 2:
        ui.die("wjtest vm make-current <machine> [<version>]")
    at, name, _ = _where(argv[0], layout)
    c = Client(layout).ensure()
    try:
        version = argv[1] if len(argv) > 1 else ""
        if not version:
            vm = next((v for v in c.request("GET", f"{at}/targets")["vms"] if v["guest"] == name), None)
            if vm is None:
                ui.die(f"no machine {name}")
            cur = vm.get("image") or ""
            older = [v for v in vm.get("usable_versions", []) if v != cur and layers.version_key(v) < layers.version_key(cur)]
            if not older:
                ui.die(f"{name} has no older finished version (wjtest vm make-current {name} <version>)")
            version = older[-1]
        r = c.request("POST", f"{at}/images/{name}/make-current", {"version": version})
    except DaemonError as e:
        ui.die(str(e))
    ui.log(f"{name}: {r['current']} is current" + (f"; VMs made from {r['was']} keep theirs until reset" if r.get("was") else ""))
    return 0


def disk_get(c: Client, base: str, a) -> int:
    """disk get: a folder as a .zip, streamed by wjtestd as it reads the disk; a file as it is
    (cat's 64 MB at most: a bigger one says so rather than coming out cut short)."""
    import posixpath
    from pathlib import Path
    from urllib.parse import urlencode
    path = posixpath.normpath("/" + a.path.lstrip("/"))      # one leading slash (normpath keeps "//")
    leaf = posixpath.basename(path) or "root"
    parent = posixpath.dirname(path) or "/"
    entry = None
    if path != "/":
        # What it is, from its folder's listing (a link to a folder counts as a folder).
        entry = next((e for e in c.request("GET", f"{base}/ls?" + urlencode({"disk": a.disk, "path": parent}),
                                           timeout=300)["entries"] if e["name"] == leaf), None)
        if entry is None:
            ui.die(f"no {path} on that disk")
    folder = entry is None or entry["kind"] == "d"
    if entry is not None and entry["kind"] == "l":
        try:
            c.request("GET", f"{base}/ls?" + urlencode({"disk": a.disk, "path": path}), timeout=300)
            folder = True
        except DaemonError:
            folder = False
    dest = Path(a.output or (f"{leaf}.zip" if folder else leaf)).expanduser()
    if folder:
        tmp = dest.with_name(dest.name + ".part")
        with open(tmp, "wb") as f:
            for chunk in c.stream(f"{base}/zip?" + urlencode({"disk": a.disk, "path": path})):
                f.write(chunk)
        import zipfile
        if not zipfile.is_zipfile(tmp):
            tmp.unlink(missing_ok=True)
            ui.die(f"reading {path} stopped part way (the Errors page in the UI says why)")
        tmp.replace(dest)
        ui.log(f"{path} → {dest} ({dest.stat().st_size / 1024 ** 2:.1f} MiB)")
        return 0
    limit = 64 * 1024 ** 2
    if entry and entry["size"] > limit:
        ui.die(f"{path} is {entry['size'] / 1024 ** 2:.0f} MiB: a file comes out up to 64 MB "
               f"(get its folder as a .zip, or wjtest disk export the disk)")
    data = c.request("GET", f"{base}/cat?" + urlencode({"disk": a.disk, "path": path, "limit": limit}), timeout=300)
    dest.write_bytes(data if isinstance(data, bytes) else str(data).encode())
    ui.log(f"{path} → {dest} ({len(data)} bytes)")
    return 0


def print_diff(res: dict, files: str | None) -> None:
    gb = lambda b: f"{b / 1024 ** 3:.2f} GiB" if b >= 1024 ** 3 else f"{b / 1024 ** 2:.1f} MiB"  # noqa: E731
    n = res["counts"]
    print(f"files: {n['added']} added ({gb(res['added_bytes'])}), {n['changed']} changed, {n['removed']} removed"
          f"   ({res['seconds']} s)")
    pk = res["packages"]
    print(f"packages: {len(pk['added'])} added, {len(pk['changed'])} changed, {len(pk['removed'])} removed")
    for name, ver in pk["added"]:
        print(f"  + {name} {ver}")
    for name, old, new in pk["changed"]:
        print(f"  ~ {name} {old} -> {new}")
    for name, ver in pk["removed"]:
        print(f"  - {name} {ver}")
    if res["where"]:
        print("where the added bytes are:")
        for path, size in res["where"][:12]:
            print(f"  {gb(size):>10}  {path}")
    if files:
        mark = {"added": "+", "removed": "-", "changed": "~"}
        for f in res["files"]:
            if f["type"] != "d" and (files == "all" or f["op"] == files):
                print(f"{mark[f['op']]} {f['size']:>12} {f['path']}" + (f" -> {f['link']}" if f.get("link") else ""))
    else:
        print("(--files lists them)")
