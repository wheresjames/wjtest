"""CLI commands that talk to wjtestd: lease, leases, release, extend, jobs, job, cancel, ui,
tray, daemon, service."""

from __future__ import annotations

import contextlib
import json
import os
import shlex
import shutil
import subprocess
import sys
import time
import webbrowser
from pathlib import Path

from .. import PACKAGE_DIR, config
from ..catalog import guests
from ..sharing import nodes
from .. import ui
from ..client import Client, DaemonError
from .. import util


def fmt_left(lease: dict) -> str:
    left = lease.get("left_s") or {}
    if lease.get("kept"):
        return "kept"
    if not left:
        return "-"
    k, v = min(left.items(), key=lambda kv: kv[1])
    h, m = divmod(v // 60, 60)
    return f"{k} {h}h{m:02d}" if h else f"{k} {m}m"


def touch(ref: str | None, layout: config.Layout) -> None:
    """Counts as activity on the ref's lease (ssh, cp), when wjtestd runs."""
    if not ref:
        return
    c = Client(layout)
    try:
        node, local = nodes.split(ref.split(":", 1)[0], layout)
        name, inst = guests.split_ref(local)
        at = f"/nodes/{node}" if node else ""
        c.request("GET", f"{at}/instances/{name}/{inst}?touch=1", timeout=10 if node else 3)
    except (OSError, DaemonError):
        pass


TOUCH_EVERY_S = 60


@contextlib.contextmanager
def touching(ref: str | None, layout: config.Layout, every_s: float = TOUCH_EVERY_S):
    """The ref's lease touched now and every every_s while the block runs (a long ssh command
    is activity all along, not only when it starts)."""
    import threading
    touch(ref, layout)
    done = threading.Event()

    def beat():
        while not done.wait(every_s):
            touch(ref, layout)
    t = threading.Thread(target=beat, name="lease-touch", daemon=True)
    t.start()
    try:
        yield
    finally:
        done.set()


def wait_lease(c: Client, lease: dict, at: str = "") -> int:
    """Waits for a lease's instance to start; at: /nodes/<node> for a lease there."""
    lid = lease["id"]
    shown = None
    while True:
        lease = c.request("GET", f"{at}/leases/{lid}")
        if lease["state"] == "queued":
            if lease.get("position") != shown:
                shown = lease.get("position")
                ui.log(f"{lid}: waiting for {lease['target']} (position {shown}); Ctrl+C leaves it queued")
            time.sleep(1)
            continue
        if lease["state"] == "released":
            ui.die(f"{lid} ended: {lease.get('reason')}")
        job = lease.get("info", {}).get("start_job")
        if job:
            return c.follow({"id": job}, at)
        time.sleep(0.5)


def lease_vm(c: Client, layout: config.Layout, guest: str, *, display: str | None = None, idle: int | None = None,
             no_prepare: bool = False, on: str | None = None, emulated: bool = False, node: str | None = None,
             auto: bool | None = None, reuse: str | None = None, wait: bool = True,
             share: str | None = None, share_rw: bool = False, memory_mb: int = 0,
             network: str | None = None, as_name: str | None = None) -> tuple[int, str, dict, str]:
    """A fresh instance of a machine, or of an environment on one (built first when missing):
    `wjtest lease`, and `wjtest term` on a VM. (rc, its ref, the lease, at: /nodes/<node> for
    one there). With wait, once it has started (rc: its start job's), its session applied.
    share: a folder of this computer mapped in (virtiofs; share_rw: writable). memory_mb: at
    least this much memory for it (an Android emulator's VM). network, as_name: on this network
    of this computer's, under that name, wherever the VM is (run/netvm.py)."""
    from ..catalog import placement
    from .. import project
    from ..catalog import targets, vmenvs
    proj = project.find()
    picked = targets.concrete(guest, layout, proj)
    guest = picked.spec
    if picked.fit and picked.fit.node:
        node = node or picked.fit.node
    more = (reuse or (proj.section("targets").get("reuse") if proj else None) or "exact") == "more"
    named = vmenvs.parse(guest, layout, proj)
    if named:
        if on:
            ui.die(f"{named.named} says its layer itself: leave out --on")
        if named.instance:
            ui.die(f"{named.named}: a lease names its own instance (wjtest vm up makes a persistent one)")
        guest = named.ref
    # On a network, it is on this computer unless another is named, wherever VMs are placed otherwise.
    guest = placement.place(c.ensure(), layout, guest, node=node, auto=False if network else auto, emulated=emulated)
    node, machine = nodes.split(guest, layout)
    at = f"/nodes/{node}" if node else ""
    if node:
        nodes.need(node, layout)
        if display:
            ui.warn(f"instances on {node} run headless; watch them in the UI")
    if named:
        # Where it was placed: the layer is built there.
        named.node, named.machine = node or "", machine
        layer = vmenvs.ensure(named, layout, c, project=None if no_prepare else project.find(), reuse_more=more)
    else:
        layer = on or (None if no_prepare else project_layer(c, guest, layout))
    if on:
        ui.warn(f"on {on}, not the project's own layer: what runs there can't be made again "
                "from the project's files")
    body = {"target": f"qemu:{machine}", "display": display or "", "env": dict(os.environ), "layer": layer,
            "idle_s": idle * 60 if idle else None, "emulated": emulated,
            **({"memory_mb": memory_mb} if memory_mb else {}),
            **({"share": share, "share_rw": share_rw} if share else {})}
    from ..run import netvm
    try:
        lease = netvm.lease(c, layout, node, body, network, as_name)
    except DaemonError as e:
        ui.die(e.args[0])
    ref = f"{node}/{lease['ref']}" if node else lease["ref"]
    ui.log(f"lease {lease['id']}: {ref} ({lease['state']})")
    ui.emit({"id": lease["id"], "ref": ref, "state": lease["state"]})
    if not wait:
        return 0, ref, lease, at
    rc = wait_lease(c, lease, at)
    if rc == 0 and picked.want and picked.want.session:
        from ..sharing import remotevm
        from ..providers.qemu import VM
        vm = remotevm.vm(ref, layout, c) if node else VM(guests.load(ref, layout), layout)
        if vm.wait_ssh(300):
            targets.apply_session(picked.want, vm)
    if rc == 0:
        lease = c.request("GET", f"{at}/leases/{lease['id']}")
    return rc, ref, lease, at


def project_layer(c: Client | None, ref: str, layout: config.Layout) -> str | None:
    """In a project with a [prepare] for the machine: its layer's key, built first when
    missing. Outside a project: None (the setup layer)."""
    from ..catalog import guests, prepare
    from .. import project
    from ..sharing import remotevm
    proj = project.find()
    if not proj:
        return None
    if remotevm.is_remote(ref, layout):
        g = remotevm.load(ref, layout, c, instance=False)
    else:
        g = guests.load(ref, layout)
    return prepare.ensure(proj, g, layout, hold=c.hold if c else None)


def get_lease(c: Client, at: str, key: str, **kw) -> dict:
    """A lease by id, or by ref ('ubuntu-gnome/l-ab12'), from the daemon at `at`. A ref holds
    a slash, which the /leases/{id} route can't take: found in the current leases instead."""
    if "/" not in key:
        return c.request("GET", f"{at}/leases/{key}", **kw)
    for x in c.request("GET", f"{at}/leases", **kw):
        if x.get("ref") == key:
            return x
    raise DaemonError(404, f"no current lease of {key}")


def find_lease(c: Client, arg: str, layout: config.Layout) -> tuple[str, dict]:
    """A lease by id or ref, here or on a node: (prefix, lease). '<node>/<ref>' and
    '<node>/<id>' name the node; a bare id is looked for here, then on each node."""
    node, local = nodes.split(arg, layout)
    if node:
        at = f"/nodes/{node}"
        try:
            return at, get_lease(c, at, local)
        except DaemonError as e:
            ui.die(f"{node}: {e.args[0]}")
    try:
        return "", get_lease(c, "", arg)
    except DaemonError as e:
        if e.status != 404:
            ui.die(e.args[0])
    for n in nodes.all_nodes(layout):
        try:
            return f"/nodes/{n.name}", get_lease(c, f"/nodes/{n.name}", arg, timeout=15)
        except (OSError, DaemonError):
            continue
    ui.die(f"no lease {arg} here or on a node")


def run(argv: list[str], layout: config.Layout) -> int:
    cmd, rest = argv[0], argv[1:]
    c = Client(layout)

    if cmd == "daemon":
        sub = rest[0] if rest else "status"
        if sub == "run":
            import asyncio

            from ..daemon import server
            try:
                asyncio.run(server.serve(layout, ui="--no-ui" not in rest))
            except SystemExit as e:
                ui.die(str(e))
            return 0
        if sub == "start":
            c.start_daemon()
            return run(["daemon", "status"], layout)
        if sub == "stop":
            if not c.alive():
                print("wjtestd is not running")
                return 0
            pid = c.request("GET", "/info").get("pid")
            c.request("POST", "/daemon/stop")
            # Until the process is gone, not just until it stops answering: it finishes
            # closing its connections first.
            for _ in range(200):
                time.sleep(0.1)
                if not c.alive() and not (pid and pid_running(int(pid))):
                    break
            print("wjtestd stopped")
            return 0
        if sub == "status":
            if not c.alive():
                print("wjtestd is not running")
                return 3
            i = c.request("GET", "/info")
            print(f"wjtestd {i['version']} (pid {i['pid']}) on {i['node']}: {i['home']}")
            print(f"  memory for instances: {i['used_mb']} of {i['capacity_mb']} MB in use")
            print(f"  UI: http://127.0.0.1:{i['ui_port']}/ (wjtest ui)")
            return 0
        ui.die("wjtest daemon run|start|stop|status")

    if cmd == "service":
        return service(rest[0] if rest else "status", layout)
    if cmd == "dev":
        return dev(rest, layout)
    if cmd == "tray":
        if rest and rest[0] in ("install", "uninstall"):
            return autostart(rest[0], layout, "tray", qt=qt_option(rest, "tray"))
        return tray(layout)
    if cmd == "widget":
        if rest and rest[0] in ("install", "uninstall"):
            return autostart(rest[0], layout, "widget", qt=qt_option(rest, "widget"))
        if rest:
            ui.die("wjtest widget [install [--qt] | uninstall]")
        return qt_app(layout, "wjtest.desktop.widget", "the widget")
    if cmd == "relay":
        if not rest:
            ui.die("wjtest relay <ref>")
        return c.ensure().relay(rest[0])
    if cmd == "relay-run":
        # A run's command on a node's computer (run/nodehost.py): its terminal, its exit code.
        if len(rest) != 3:
            ui.die("wjtest relay-run <node> <work> <token>")
        from .termcmd import host_session
        node, wid, token = rest
        return host_session(c.ensure(), f"/nodes/{node}/hostwork/{wid}/exec", {"token": token}, node, no_exit=ui.ERROR)

    # wjtestd for what needs it: lease starts it once its arguments parse (its --help, or a
    # usage error, started one for nothing). The rest take no options to ask help of.
    if cmd != "lease":
        c.ensure()
    if cmd == "lease":
        p = util.Parser(prog="wjtest lease")
        p.add_argument("guest")
        p.add_argument("--display", choices=["gtk", "sdl", "egl-headless", "none"],
                       help="default: headless, watched in the UI")
        p.add_argument("--no-wait", action="store_true", help="return at once, even when queued")
        p.add_argument("--idle", type=int, metavar="MIN", help="end after MIN minutes without activity "
                       "(shorter than the node's 30 only)")
        p.add_argument("--no-prepare", action="store_true",
                       help="start on the machine's setup layer, not this project's layer")
        p.add_argument("--on", metavar="LAYER", help="start on this layer instead (a saved layer by name, "
                       "base, setup, ...): not the project's, so not reproducible from it")
        p.add_argument("--emulated", action="store_true",
                       help="a machine of another CPU than the host's: run it emulated (many times slower)")
        p.add_argument("--node", metavar="NAME", help="the computer to run it on (`local`: this machine)")
        p.add_argument("--auto", action="store_true", default=None,
                       help="place a plain machine name on the first computer in the preferred order that can "
                            "run it (wjtest where shows the choice)")
        p.add_argument("--reuse", choices=["exact", "more"],
                       help="more: an environment's layer that has more than it asks for is fine")
        p.add_argument("--network", metavar="NAME", help="on this network, with the groups on it (wjtest network); a group's own has its name")
        p.add_argument("--as", dest="as_name", metavar="NAME", help="its name on the network (default: the machine's)")
        a = p.parse_args(rest)
        if a.as_name and not a.network:
            p.error("--as: its name on a network (--network)")
        if "@host" in a.guest:                    # an Android device on a computer (devicecmds.py)
            from . import devicecmds
            done = devicecmds.lease(a.guest if not a.node or a.node == "local" else f"{a.node}/{a.guest}", layout)
            if done is not None:
                return done
        c.ensure()
        rc, ref, lease, at = lease_vm(c, layout, a.guest, display=a.display, idle=a.idle, no_prepare=a.no_prepare,
                                      on=a.on, emulated=a.emulated, node=a.node, auto=a.auto, reuse=a.reuse, network=a.network, as_name=a.as_name,
                                      wait=not a.no_wait)
        if a.no_wait:
            print(ref)
            return 0
        if rc == 0:
            node = at.rsplit("/", 1)[-1] if at else ""
            rel = f"{node}/{lease['id']}" if node else lease["id"]
            ui.log(f"{ref} is leased ({fmt_left(lease)} left; activity keeps it): "
                   f"wjtest deploy {ref}, wjtest check {ref}, wjtest release {rel}")
            from .jsonviews import lease_row
            ui.emit({**lease_row(lease), "ref": ref})
            print(ref)
        return rc

    if cmd == "leases":
        q = "?all=1" if "--all" in rest else ""
        sources = [("", "")] + [(f"/nodes/{n.name}", n.name + "/") for n in nodes.all_nodes(layout)]
        lines = []
        for at, pre in sources:
            try:
                rows = c.request("GET", f"{at}/leases{q}", timeout=15)
                holds = {h["ref"]: h for h in c.request("GET", f"{at}/holds", timeout=15)}
            except (OSError, DaemonError) as e:
                ui.warn(f"{pre.rstrip('/')}: {e.args[0] if e.args else e}")
                continue
            for x in rows:
                state = x["state"] + (f" #{x['position']}" if x.get("position") else "")
                h = holds.get(x["ref"])
                held = f"{h['label']} ({h['user']})" if h else ""
                if x["state"] == "released":
                    # Why it ended, in that column (nobody holds an ended lease).
                    from ..catalog.guests import stop_note
                    held = stop_note({"last_stop": {"at": x.get("released"), "reason": x.get("reason")}}, verb="ended")
                port = "relay" if at else str(x.get("info", {}).get("port", "-"))
                lines.append(f"{x['id']:<10} {pre + x['ref']:<32} {state:<9} {x['user']:<10} {fmt_left(x):<12} "
                             f"{port:<5} {held}".rstrip())
        if not lines:
            print("no leases")
            return 0
        print(f"{'LEASE':<10} {'REF':<32} {'STATE':<9} {'USER':<10} {'LEFT':<12} {'PORT':<5} "
              + ("HELD BY / ENDED" if q else "HELD BY"))
        print("\n".join(lines))
        return 0

    if cmd in ("release", "extend"):
        if not rest:
            ui.die(f"wjtest {cmd} <lease|ref>")
        if cmd == "release":
            from . import devicecmds
            done = devicecmds.release(rest[0], layout)
            if done is not None:
                return done
        at, lease = find_lease(c, rest[0], layout)
        try:
            if cmd == "extend":
                x = c.request("POST", f"{at}/leases/{lease['id']}/extend")
                ui.log(f"{x['id']} extended: {fmt_left(x)} left")
                return 0
            r = c.request("DELETE", f"{at}/leases/{lease['id']}" + ("?force=1" if "--force" in rest else ""))
        except DaemonError as e:
            ui.die(e.args[0])
        where = f" on {at.rsplit('/', 1)[-1]}" if at else ""
        ui.log(f"{r['lease']['id']} released ({r['lease']['ref']}{where})")
        rc = 0
        for jid in r.get("jobs", []):
            rc = c.follow({"id": jid}, at) or rc
        ui.emit({"released": r["lease"]["id"], "ref": r["lease"]["ref"]})
        return rc

    if cmd == "jobs":
        from . import background
        for b in background.listing(layout):
            when = time.strftime("%H:%M:%S", time.localtime(b["created"]))
            print(f"{b['id']:<12} {when} {b['state']:<9} {'' if b['rc'] is None else 'rc=' + str(b['rc']):<6} {b['title']}  (in the background)")
        for j in c.request("GET", "/jobs?limit=" + ("200" if "--all" in rest else "20")):
            when = time.strftime("%H:%M:%S", time.localtime(j["created"]))
            rc = "" if j["rc"] is None else f"rc={j['rc']}"
            print(f"{j['id']:<12} {when} {j['state']:<9} {rc:<6} {j['title']}"
                  + (f"  ({j['note']})" if j.get("note") else ""))
        return 0
    if cmd == "job":
        if not rest:
            ui.die("wjtest job <id>")
        return c.follow({"id": rest[0]})
    if cmd == "cancel":
        if not rest:
            ui.die("wjtest cancel <id>")
        if rest[0].startswith("b-"):
            from . import background
            background.cancel(layout, rest[0])
            ui.emit({"cancelled": True})
            ui.log(f"{rest[0]} is stopped")
            return 0
        ui.emit(res := c.request("DELETE", f"/jobs/{rest[0]}"))
        print(json.dumps(res))
        return 0
    if cmd == "ui":
        if "--sign-out" in rest:
            n = c.request("DELETE", "/ui/sessions")["ended"]
            ui.log(f"{n} browser session{'s' if n != 1 else ''} ended: open the UI again with `wjtest ui`")
            return 0
        url = ui_url(layout, client=c)
        if "--print" in rest:
            print(url)
        else:
            ui.log("opening the UI in the default browser")
            webbrowser.open(url)
        return 0
    ui.die(f"unknown command {cmd}")


def ui_url(layout: config.Layout, page: str = "", client: Client | None = None) -> str:
    """The UI's address with a one-time code (a minute, used once: daemon/uisession.py), which
    the page trades for a session of its own. Never the token itself: a URL is on the browser's
    command line, where other users can read it, and in its history."""
    info = json.loads((layout.state / "ui.json").read_text())
    code = (client or Client(layout)).request("POST", "/ui/code", timeout=10)["code"]
    return f"http://127.0.0.1:{info['port']}/?code={code}" + (f"#/{page}" if page else "")


# ---- the daemon as a service of the session (systemd, launchd: services.py) ----------------

def service(sub: str, layout: config.Layout) -> int:
    from ..host import services
    m = services.manager()
    if not m:
        ui.die("no service manager here (systemd, launchd): run `wjtest daemon start` instead")
    unit = m.path(services.DAEMON)
    if sub == "install":
        # Safe to run again: a service already running is restarted (on the code installed
        # now); a daemon started by hand is stopped first, so the service takes over.
        c = Client(layout)
        active = m.active()
        if not active and c.alive():
            run(["daemon", "stop"], layout)
        layout.init()
        from ..host import hostos
        m.write(services.DAEMON, [hostos.stable_python(), "-m", "wjtest", "daemon", "run"],
                {"WJTEST_HOME": str(layout.root)},
                log=layout.state / "wjtestd.log")
        m.reload()
        m.enable()
        r = m.restart() if active else m.start()
        # It may wait for a stopping daemon's lock first (daemon/server.py, take_lock).
        for _ in range(300):
            if c.alive():
                break
            time.sleep(0.1)
        else:
            detail = (r.stderr or r.stdout or "").strip() if r.returncode else ""
            ui.die(f"the wjtestd service did not come up: {m.logs_hint()}" + (f"\n{detail}" if detail else ""))
        ui.log(f"{'restarted' if active else 'installed'} {unit} (pid {c.request('GET', '/info').get('pid')}); "
               "wjtestd starts with the login session")
        return 0
    if sub == "uninstall":
        m.remove(services.DAEMON)
        ui.log("removed the wjtestd service")
        return 0
    if sub == "status":
        return m.status()
    ui.die("wjtest service install|uninstall|status")


# ---- the tray --------------------------------------------------------------------------

QT_PROBE = "import importlib.util as u, sys; sys.exit(0 if u.find_spec('PySide6') or u.find_spec('PyQt6') else 1)"


def tool_qt() -> list[str]:
    """`--with <its distribution>` for the Qt binding installed in this environment (PySide6's
    -Essentials or whole, else PyQt6), for a reinstall to keep it; [] without one."""
    from importlib import metadata
    for dist in ("PySide6-Essentials", "PySide6", "PyQt6"):
        try:
            metadata.version(dist)
        except metadata.PackageNotFoundError:
            continue
        return ["--with", dist]
    return []


def in_venv() -> bool:
    """wjtest runs in an environment of its own (uv's, Homebrew's, a venv), not a system Python."""
    return sys.prefix != getattr(sys, "base_prefix", sys.prefix)


def qt_marker() -> Path | None:
    """Homebrew's wjtest: the file saying Qt was put in its environment, which `brew upgrade`
    replaces; the formula's post_install puts Qt back when it's there. None elsewhere."""
    from ..host import hostos
    prefix = hostos.brew_wjtest()
    return Path(prefix) / "var" / "wjtest" / "tray-qt" if prefix else None


def install_qt() -> None:
    """PySide6 (-Essentials) into wjtest's own environment, for the tray and the widget: with
    uv when it's here, else the environment's pip, else its base Python's pip aimed at it
    (Homebrew's and uv's environments have no pip of their own)."""
    from ..desktop import QT_NEEDED, QT_PIP
    if not in_venv():
        ui.die(f"wjtest runs on a system Python ({sys.executable}), whose packages are the system's: "
               f"install {QT_NEEDED}")
    import importlib.util
    if shutil.which("uv"):
        cmd = ["uv", "pip", "install", "--quiet", "--python", sys.executable, QT_PIP]
    elif importlib.util.find_spec("pip"):
        cmd = [sys.executable, "-m", "pip", "install", "--quiet", QT_PIP]
    else:
        base = getattr(sys, "_base_executable", "") or shutil.which("python3") or "python3"
        cmd = [base, "-m", "pip", "--python", sys.executable, "install", "--quiet", QT_PIP]
    ui.log(f"installing {QT_PIP} into wjtest's environment ({sys.prefix})")
    if subprocess.run(cmd).returncode != 0:
        ui.die(f"installing {QT_PIP} failed ({shlex.join(cmd)})")
    marker = qt_marker()
    if marker:
        with contextlib.suppress(OSError):
            marker.parent.mkdir(parents=True, exist_ok=True)
            marker.write_text(QT_PIP + "\n")


def qt_option(rest: list[str], job: str) -> bool:
    extra = rest[1:]
    if [x for x in extra if x != "--qt"] or (extra and rest[0] != "install"):
        ui.die(f"wjtest {job} install [--qt] | uninstall")
    return bool(extra)


def tray(layout: config.Layout) -> int:
    return qt_app(layout, "wjtest.desktop.tray", "the tray")


def qt_app(layout: config.Layout, module: str, what: str) -> int:
    """Runs the tray or the widget with an interpreter that has Qt (this one, else the
    system's): they need only the standard library and Qt, so they can use the distribution's
    PyQt6 or PySide6."""
    from ..desktop import QT_NEEDED, QT_PIP
    if sys.platform == "win32":
        # Windows: no symlinks for ordinary users, and execve only imitated: Qt in wjtest's own
        # environment (PySide6 there), the module run here.
        if subprocess.run([sys.executable, "-c", QT_PROBE]).returncode != 0:
            ui.die(f"{what} needs Qt for Python in wjtest's environment: {sys.executable} -m pip install {QT_PIP}")
        os.environ.update(WJTEST_HOME=str(layout.root), WJTEST_PYTHON=sys.executable)
        import runpy
        runpy.run_module(module, run_name="__main__", alter_sys=True)
        return 0
    cands = [sys.executable, shutil.which("python3"), "/usr/bin/python3"]
    py = next((p for p in cands if p and subprocess.run([p, "-c", QT_PROBE]).returncode == 0), None)
    if not py:
        ui.die(f"{what} needs {QT_NEEDED}" + ("; or into wjtest's own environment: wjtest tray install --qt"
                                              if in_venv() else ""))
    # Only wjtest itself on the path (not this environment's other packages, which may be
    # built for another Python).
    shim = layout.state / "tray-path"
    shim.mkdir(parents=True, exist_ok=True)
    link = shim / "wjtest"
    if link.is_symlink() and os.readlink(link) != str(PACKAGE_DIR):
        link.unlink()
    if not link.exists():
        link.symlink_to(PACKAGE_DIR)
    from ..host import hostos
    env = {**os.environ, "PYTHONPATH": str(shim), "WJTEST_HOME": str(layout.root),
           "WJTEST_PYTHON": hostos.stable_python()}
    os.execve(py, [py, "-m", module], env)


# ---- the tray at login ----------------------------------------------------------------

def autostart(sub: str, layout: config.Layout, job: str, qt: bool = False) -> int:
    """wjtest tray|widget install [--qt] | uninstall: it started at login (an XDG autostart
    entry, a launchd agent on macOS), nothing else (no data is touched). --qt: PySide6 into
    wjtest's own environment first."""
    from ..host import services
    m = services.manager() or services.Systemd()
    f = m.path(job)
    if job == "tray":
        # wjtestd sets the tray to start at login where there's a desktop, unless told not to.
        config.set_setting("host", "tray", "off" if sub == "uninstall" else None)
    if sub == "uninstall":
        if f.exists():
            m.remove(job)
            ui.log(f"removed {f}; the {job} no longer starts at login")
        else:
            ui.log(f"the {job} was not set to start at login")
        return 0
    if qt:
        install_qt()
    from ..desktop import widgetctl
    if not widgetctl.qt_python():
        ui.meh(f"no Qt for Python here yet, so the {job} can't start: "
               + (f"wjtest {job} install --qt puts PySide6 in wjtest's environment" if in_venv() else
                  "install the distribution's python3-pyqt6"))
    env = {"WJTEST_HOME": str(layout.root)} if os.environ.get("WJTEST_HOME") else {}
    from ..host import hostos
    m.write(job, [hostos.stable_python(), "-m", "wjtest", job], env,
            log=layout.state / f"{job}.log" if m.name == "launchd" else None)
    ui.log(f"wrote {f}; the {job} starts at the next login (start it now with: wjtest {job} &)")
    return 0


# ---- working on wjtest itself ----------------------------------------------------------

def tray_pids(module: str = "wjtest.desktop.tray") -> list[int]:
    """Running trays (or widgets) of this user (widgetctl.pids: on Windows `python -m wjtest tray` too)."""
    from ..desktop import widgetctl
    return widgetctl.pids(module.rsplit(".", 1)[-1])


def dev(rest: list[str], layout: config.Layout) -> int:
    """wjtest dev reload: after changing wjtest, run the new code everywhere: reinstall the
    `wjtest` command from this checkout (uv tool install --reinstall -e), install or restart
    the daemon's service, and set the tray to start at login and restart it."""
    if rest[:1] == ["lab"]:
        from ..sharing import lab
        return lab.run(rest[1:], layout)
    p = util.Parser(prog="wjtest dev", description=dev.__doc__)
    p.add_argument("what", choices=["reload"])
    p.add_argument("--no-reinstall", action="store_true", help="don't reinstall the wjtest command")
    p.add_argument("--no-tray", action="store_true", help="leave the tray alone")
    p.add_argument("--force", action="store_true", help="restart the daemon even while it runs jobs or leases")
    a = p.parse_args(rest)
    # Restarting the daemon stops what it runs: a check run's lease and its jobs with it.
    c = Client(layout)
    if not a.force and c.alive():
        busy = [f"job {j['id']}: {j['title']}" for j in c.request("GET", "/jobs?limit=50")
                if j["state"] in ("queued", "running")]
        busy += [f"lease {x['id']}: {x['ref']} ({x['user']})" for x in c.request("GET", "/leases")
                 if not x.get("kept")]
        if busy:
            ui.die("wjtestd is busy; restarting it now stops these:\n  " + "\n  ".join(busy) +
                   "\nwait for them, or wjtest dev reload --force")
    repo = PACKAGE_DIR.parent.parent
    if not a.no_reinstall:
        if not (repo / "pyproject.toml").exists():
            from ..host import hostos
            if hostos.brew_wjtest():
                ui.die("wjtest is installed with Homebrew: brew upgrade wjtest updates it (dev reload is for "
                       "a checkout); --no-reinstall restarts the daemon and the tray on what's installed")
            ui.die(f"wjtest isn't running from a checkout ({PACKAGE_DIR}); --no-reinstall to skip that step")
        if not shutil.which("uv"):
            ui.die("no uv: install it, or --no-reinstall")
        ui.log(f"reinstalling wjtest from {repo}")
        # Keep the tray's Qt when it came with the tool (macOS and Windows have no distribution
        # Qt to fall back to): the distribution it came as, PySide6 first.
        qt = tool_qt()
        if subprocess.run(["uv", "tool", "install", "--quiet", "--reinstall", *qt, "-e", str(repo)]).returncode != 0:
            ui.die("uv tool install failed")
    # The steps after run the command just installed (this process may be older code).
    exe = shutil.which("wjtest")
    wj = [exe] if exe else [sys.executable, "-m", "wjtest"]
    from ..host import services
    mgr = services.manager()
    if mgr:
        if subprocess.run([*wj, "service", "install"]).returncode != 0:
            return 1
    else:
        subprocess.run([*wj, "daemon", "stop"])
        if subprocess.run([*wj, "daemon", "start"]).returncode != 0:
            return 1
    if not a.no_tray:
        subprocess.run([*wj, "tray", "install"], stdout=subprocess.DEVNULL)
        old = tray_pids()
        for pid in old:
            from ..host import hostos
            hostos.terminate(pid)
        for _ in range(50):
            if not any(pid_running(x) for x in old):
                break
            time.sleep(0.1)
        if mgr and mgr.name == "launchd":
            # Started by launchd, in the session at the screen (a process started from an SSH
            # session can't reach the window server).
            if not mgr.active(services.TRAY) and mgr.domain().startswith("user/"):
                ui.warn("nobody is logged in at the screen: the tray starts at the next login")
            else:
                mgr.restart(services.TRAY)
                time.sleep(1.5)
                ui.log(f"tray {'restarted' if old else 'started'}" + ("" if tray_pids() else
                       " (but it isn't running: see WJTEST_HOME/state/tray.log)"))
        elif not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
            ui.warn("no desktop session here (DISPLAY, WAYLAND_DISPLAY): the tray starts at the next login")
        else:
            from ..host import hostos
            hostos.popen_detached([*wj, "tray"], daemon=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                  stderr=subprocess.DEVNULL)
            time.sleep(1.5)
            ui.log(f"tray {'restarted' if old else 'started'}" + ("" if tray_pids() else
                   " (but it isn't running: try `wjtest tray` to see why)"))
    restart_widget(wj, mgr)
    return subprocess.run([*wj, "daemon", "status"]).returncode


def restart_widget(wj: list[str], mgr) -> None:
    """A running widget gets the new code too (one that isn't running is left so), started
    again as the tray and the System page start it (widgetctl.py)."""
    from ..desktop import widgetctl
    if not widgetctl.pids():
        return
    widgetctl.stop()
    try:
        widgetctl.start(config.Layout())
    except widgetctl.WidgetError as e:
        ui.warn(f"the widget was stopped and didn't start again: {e}")
        return
    ui.log("widget restarted")


def pid_running(pid: int) -> bool:
    from ..host import hostos
    return hostos.pid_alive(pid)
