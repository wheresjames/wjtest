"""deploy / check / shot / ssh / cp / task / vm list on QEMU guests."""

from __future__ import annotations

import contextlib
import json
import os
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path

from .. import AGENT
from ..checks import bundle
from .. import config
from ..catalog import guests, layers, prepare
from .. import progress, ui, util
from ..project import Project
from ..providers import checkrun, qemu, windows


def running_vm(name: str | None, layout: config.Layout) -> qemu.VM:
    if name == "mac":
        ui.die("no machine named mac: macOS machines go by their version (macos-15, macos-26; wjtest machine list)")
    from ..sharing import remotevm
    if remotevm.is_remote(name, layout):
        vm = remotevm.vm(name, layout)    # on a node: SSH through the relay
    else:
        vm = qemu.VM(guests.load(name, layout), layout)
    vm.need_running()
    return vm


def rsync_excludes(project: Project) -> list[str]:
    """rsync's options leaving out the project's exclude patterns, and with gitignore on, what
    git ignores (each path anchored at the root, in a file of their own: there may be many)."""
    args = [a for pat in project.exclude for a in ("--exclude", pat)]
    ignored = project.git_ignored()
    if ignored:
        import atexit
        import tempfile
        fd, path = tempfile.mkstemp(prefix="wjtest-gitignored-", suffix=".txt")
        with os.fdopen(fd, "w", encoding="utf-8", errors="surrogateescape") as f:
            f.writelines(f"/{rsync_literal(n)}\n" for n in ignored)
        atexit.register(lambda: os.path.exists(path) and os.unlink(path))
        args.append(f"--exclude-from={path}")
    return args


def rsync_literal(path: str) -> str:
    """A path as an rsync pattern that matches only it: rsync reads \\ as an escape only in a
    pattern with a wildcard in it, so then each of them (and \\) is escaped."""
    if not any(c in path for c in "*?["):
        return path
    return "".join("\\" + c if c in "*?[\\" else c for c in path)


def run_target(vm: qemu.VM) -> dict:
    """What a deploy's or check's run record says it ran on (the UI's Hardware page lists a
    physical machine's)."""
    g = vm.g
    return {"kind": "physical" if g.physical else "vm", "name": g.ref, "ref": g.ref, "os": g.os}


def deploy(name: str | None, project: Project, layout: config.Layout, run: str | None = None) -> None:
    """A run of its own: its log and result on the UI's Activity page."""
    from ..run.core import recorded
    vm = running_vm(name, layout)
    out = project.run_dir(run or util.run_id()) / vm.g.slug / "deploy"
    with recorded(layout, "deploy", run_target(vm), out, label=f"{project.name} deploy", project=project.name,
                  command=f"wjtest deploy {vm.g.ref}"):
        _deploy(vm, project)


def _deploy(vm: qemu.VM, project: Project) -> None:
    g = vm.g
    if g.windows:
        prepare.check_instance(project, g)
        windows.deploy(vm, project)
        return
    if g.macos:
        prepare.check_instance(project, g)
        deploy_macos(vm, project)
        return
    sec = project.section("deploy", "linux")
    prepare.check_instance(project, g)
    values = project.values("linux", guest=g.name)
    dest = util.expand(sec.get("dest") or f"{project.name}-src", values)
    command = util.expand(sec.get("command") or "", values)
    if not command:
        ui.die(f"{project.root / 'wjtest.toml'}: [deploy.linux] command is missing")
    progress.report(5, "deploy: copying the source", force=True)
    ui.log(f"copying the source to {g.name}")
    vm.track(dest)
    if not vm.rsync("-a", "--delete", *rsync_excludes(project), f"{project.root}/", f"tester@127.0.0.1:{dest}/"):
        ui.die("rsync failed")
    watch = sec.get("relogin_on_change")
    probe = f"cat {watch}/*.js {watch}/*.json 2>/dev/null | md5sum" if watch else None
    before = vm.ssh_out(probe) if probe else ""
    copy_files(vm, project, "linux")
    progress.report(30, "deploy: building and installing", force=True)
    ui.log(f"building and installing in {g.name}")
    if vm.ssh(command).returncode != 0:
        ui.die(f"install failed in {g.name}")
    # GNOME Shell loads extensions at login: a new or changed extension needs a new session
    # (as it would for a user, once). The guest logs in again by itself.
    if probe:
        after = vm.ssh_out(probe)
        session = vm.ssh_out('. ~/.cache/wjtest/session.env 2>/dev/null; echo "$XDG_SESSION_TYPE $XDG_CURRENT_DESKTOP"')
        if session.startswith("wayland") and "GNOME" in session and before != after and g.physical:
            ui.warn("the GNOME Shell extension changed: log out and in again on "
                    f"{g.name} for it to load (wjtest never logs a physical machine's session out)")
        elif session.startswith("wayland") and "GNOME" in session and before != after:
            ui.log("the GNOME Shell extension changed: logging the session out and in again")
            progress.report(90, "deploy: logging the session in again", force=True)
            vm.ssh("rm -f ~/.cache/wjtest/session.env; sudo systemctl restart display-manager")
            t = 0
            while not vm.ssh_ok("test -f ~/.cache/wjtest/session.env") and t < 90:
                time.sleep(3)
                t += 3
    if app_command(project, "linux", values):
        progress.report(95, "deploy: starting the app", force=True)
        linux_app(vm, project, values, "restart --fresh")
    progress.report(100, "deployed", force=True)
    ui.log(f"deployed to {g.name}'s session")


def deploy_macos(vm: qemu.VM, project: Project) -> None:
    """[deploy.macos]: the source in (dest), its files, then its command if it has one (a
    project may have nothing to build: its checks run from the source)."""
    g = vm.g
    sec = project.section("deploy", "macos")
    values = project.values("macos", guest=g.name)
    dest = util.expand(sec.get("dest") or f"{project.name}-src", values)
    progress.report(5, "deploy: copying the source", force=True)
    ui.log(f"copying the source to {g.name}")
    vm.track(dest)
    if not vm.rsync("-a", "--delete", *rsync_excludes(project), f"{project.root}/", f"tester@127.0.0.1:{dest}/"):
        ui.die("rsync failed")
    copy_files(vm, project, "macos")
    if sec.get("command"):
        progress.report(30, "deploy: building and installing", force=True)
        ui.log(f"building and installing in {g.name}")
        if vm.ssh(util.expand(sec["command"], values)).returncode != 0:
            ui.die(f"install failed in {g.name}")
    if app_command(project, "macos", values):
        progress.report(95, "deploy: starting the app", force=True)
        mac_app(vm, project, values, "restart --fresh")
    progress.report(100, "deployed", force=True)
    ui.log(f"deployed to {g.name}")


def copy_files(vm: qemu.VM, project: Project, os_: str) -> None:
    """[deploy] files and [deploy.<os>] files, {from, to}: project files the guest needs, copied
    in when the destination is missing or empty. Images carry no project files; flat images that already have them keep theirs."""
    for f in project.deploy_files(os_):
        src = project.root / f["from"]
        if not src.is_file():
            ui.die(f"{project.root / 'wjtest.toml'}: deploy file {f['from']} not found")
        to = f["to"]
        if vm.g.windows:
            check = f'if ((Test-Path "{to}") -and (Get-Item "{to}").Length -gt 0) {{ exit 0 }} else {{ exit 1 }}'
            if vm.ssh_ok(check):
                continue
            if "\\" in to:
                parent = to.rsplit("\\", 1)[0]
                vm.ssh(f'New-Item -ItemType Directory -Force "{parent}" | Out-Null')
            if not vm.scp(str(src), f"tester@127.0.0.1:{to.replace(chr(92), '/')}"):
                ui.die(f"could not copy {f['from']} to {vm.g.ref}")
        else:
            if vm.ssh_ok(f"test -s {to}"):
                continue
            with open(src, "rb") as fh:
                r = subprocess.run(vm.argv(f'mkdir -p "$(dirname {to})" && cat > {to}'), stdin=fh,
                                   env=qemu.ssh_env())
            if r.returncode != 0:
                ui.die(f"could not copy {f['from']} to {vm.g.ref}")
        ui.log(f"copied {f['from']} to {to}")


def app_command(project: Project, os_: str, values: dict) -> str:
    """[check.<os>] app, its {names} replaced: the application wjtest runs in the session."""
    return util.expand(str(project.section("check", os_).get("app") or ""), values).strip()


def deploy_command(project: Project, os_: str, values: dict) -> str:
    """WJTEST_DEPLOY for the checks: how to build and install again, as deploy does."""
    if os_ == "windows":
        return f"{windows.WIN_PS} C:\\wjtest\\run\\deploy.ps1" if project.section("deploy", "windows").get("commands") else ""
    cmd = util.expand(str(project.section("deploy", os_).get("command") or ""), values)
    return f"cd && {cmd}" if cmd else ""


def linux_app(vm: qemu.VM, project: Project, values: dict, action: str) -> None:
    """The project's app in a Linux machine's desktop session (agent/app.py, copied in with
    its command): `restart --fresh` after a deploy, `ensure` before the checks."""
    cmd = app_command(project, "linux", values)
    if not cmd:
        return
    if not vm.ssh_ok("test -f ~/.cache/wjtest/session.env"):
        ui.warn(f"no desktop session in {vm.g.name} yet: the app starts with the checks")
        return
    vm.ssh("mkdir -p ~/.cache/wjtest/app", quiet=True)
    if not vm.scp(str(AGENT / "app.py"), str(AGENT / "proc.py"), "tester@127.0.0.1:.cache/wjtest/app/"):
        ui.die(f"could not copy wjtest's app helper to {vm.g.name}")
    py = vm.g["GUEST_PYTHON"] or "python3"
    r = vm.ssh(f"printf '%s\\n' {shlex.quote(cmd)} > ~/.cache/wjtest/app.cmd && . ~/.cache/wjtest/session.env && "
               f"{py} ~/.cache/wjtest/app/app.py {action}")
    if r.returncode != 0:
        ui.die(f"could not start the app in {vm.g.name}: {cmd}")


def mac_app(vm: qemu.VM, project: Project, values: dict, action: str) -> None:
    """The project's app in a Mac's desktop session, as linux_app does it (agent/app.py and its
    command, app.cmd): started through launchctl asuser, so it has the window server and the
    session's permissions, and outlives the SSH command."""
    from ..providers import vz
    cmd = app_command(project, "macos", values)
    if not cmd:
        return
    vm.ssh("mkdir -p ~/.cache/wjtest/app", quiet=True)
    if not vm.scp(str(AGENT / "app.py"), str(AGENT / "proc.py"), "tester@127.0.0.1:.cache/wjtest/app/"):
        ui.die(f"could not copy wjtest's app helper to {vm.g.name}")
    in_session, py = vz.session_python(vm)
    r = vm.ssh(f"printf '%s\\n' {shlex.quote(cmd)} > ~/.cache/wjtest/app.cmd && "
               f"{in_session}{py} ~/.cache/wjtest/app/app.py {action}")
    if r.returncode != 0:
        ui.die(f"could not start the app in {vm.g.name}: {cmd}")


def linux_driver(vm: qemu.VM) -> tuple[str, str]:
    from ..catalog.machines import CONSOLE
    if vm.g["GUEST_DESKTOP_NAME"] == CONSOLE:
        ui.die(f"{vm.g.name} has no desktop (console only): checks and session hooks need one "
               "(wjtest run works on it, over SSH)")
    if not vm.ssh_ok("test -f ~/.cache/wjtest/session.env"):
        if vm.g.physical:
            ui.die(f"no desktop session recorded on {vm.g.name} yet: {vm.g.ssh_user} logs in to its desktop "
                   f"(wjtest physical setup {vm.g.name} records it at each login; wjtest physical test "
                   f"{vm.g.name} checks)")
        ui.die(f"no desktop session in {vm.g.name} yet (logged in? wjtest-session started?)")
    kind = vm.ssh_out('. ~/.cache/wjtest/session.env; echo "${XDG_SESSION_TYPE:-x11}"') or "x11"
    if kind != "wayland":
        return kind, "x11"
    desktop = vm.ssh_out('. ~/.cache/wjtest/session.env; echo "$XDG_CURRENT_DESKTOP"')
    if "KDE" in desktop:
        return kind, "kwin"
    if "GNOME" in desktop:
        return kind, "gnome"
    if "labwc" in desktop.lower() or "wlroots" in desktop.lower():
        # Raspberry Pi OS's desktop (agent/drivers/labwc.py): its window list and pointer from
        # wlroots' protocols, screenshots from grim. No window geometry: checks needing it skip.
        if not vm.ssh_ok("command -v grim >/dev/null"):
            ui.die(f"{vm.g.name} runs labwc (Wayland), whose checks take screenshots with grim: "
                   "sudo apt install grim (or switch to X11: sudo raspi-config › Advanced Options › Wayland › X11)")
        return kind, "labwc"
    ui.die(f"{vm.g.name} runs a {desktop or 'Wayland'} session wjtest has no check driver for (X11, KDE, GNOME "
           "and labwc have one)" + ("; on Raspberry Pi OS, sudo raspi-config › Advanced Options › Wayland › X11"
                                    if vm.g.physical else ""))


def check(name: str | None, project: Project, layout: config.Layout, only: str | None,
          run: str | None = None, repeat: int = 1) -> int:
    """A run of its own, like deploy; its report and shots beside its log. With repeat, the
    checks run that many times (run/repeat.py), as one result."""
    from ..run.core import recorded
    vm = running_vm(name, layout)
    only = only or config.env("ONLY")
    out = project.run_dir(run or util.run_id()) / vm.g.slug
    with recorded(layout, "check", run_target(vm), out, label=f"{project.name} check", project=project.name,
                  command=f"wjtest check {vm.g.ref}" + (f" --only {only}" if only else "")
                  + (f" --repeat {repeat}" if repeat > 1 else "")) as rec:
        net = _net(vm, layout)
        mark = net("POST", "/mark") if net else None
        if repeat > 1:
            from ..run import repeat as repeats
            for i in range(1, repeat + 1):
                ui.log(f"checks, run {i} of {repeat}")
                _check(vm, project, layout, only, repeats.folder(out, i))
            rec.rc = repeats.merge(out, repeat)
        else:
            rec.rc = _check(vm, project, layout, only, out)
        if mark:
            # What the VM's network did while the checks ran (the VM page's Network tab, from a
            # mark): network.json beside the report, whatever the checks write themselves.
            act = net("GET", f"?since={mark['mark']}")
            if act:
                act["network"] = mark.get("network", True)
                rec.rc = net_verdict(project, act, rec.rc)
                out.mkdir(parents=True, exist_ok=True)
                (out / "network.json").write_text(json.dumps(act, indent=1) + "\n")
    ui.emit({"ref": vm.g.ref, **check_data(out, rec.rc)})
    if run is None:                              # on its own (wjtest test reports the whole run)
        from .. import reporting
        reporting.finish(out.parent, "check", project)
    return rec.rc


def check_data(out: Path, rc: int) -> dict:
    """A check's result as --json gives it: its checks (or its command's test reports), and where
    everything is."""
    from ..providers.container import results_data
    tests = None
    with contextlib.suppress(OSError, ValueError):
        tests = json.loads((out / "reports" / "summary.json").read_text())
    shot = out / "shots" / "screen.png"
    return {"result": "passed" if rc == 0 else "failed", "rc": rc, "checks": results_data(out / "results.json"), "tests": tests,
            "dir": str(out), "screen": str(shot) if shot.is_file() else None}


def net_verdict(project: Project, act: dict, rc: int) -> int:
    """[network] in wjtest.toml: the project's processes (their children too) and what they may
    reach (expect = "none", or host patterns). Their network use goes into network.json as its
    verdict; with expect, reaching anything else fails the check."""
    from ..network import netwatch
    sec = project.section("network")
    procs = sec.get("processes")
    if not procs:
        return rc
    procs = [procs] if isinstance(procs, str) else [str(x) for x in procs]
    v = netwatch.judge(act, procs, sec.get("expect"))
    act["verdict"] = v
    line = f"network: {netwatch.judge_line(v)}"
    if v["state"] == "failed":
        ui.bad(line)
        for b in v["breaches"][:10]:
            ui.bad(f"  {', '.join(b['processes'])} → {b['host']} ({b['proto']}/{b['port']}, {b['state']})")
        return rc or 1
    (ui.ok if v["state"] == "ok" else ui.log)(line + (f" ({v['why']})" if v["state"] == "unknown" else ""))
    return rc


def _net(vm: qemu.VM, layout: config.Layout):
    """A request to the VM's network watcher (netwatch.py, through its daemon), or None for a
    VM without one (a physical or macOS machine). Each answers None when it can't (a daemon
    without the watcher, one not running)."""
    from ..sharing import remotevm
    from ..client import Client, DaemonError
    g = vm.g
    if g.physical or g.macos:
        return None
    remote = isinstance(vm, remotevm.RemoteVM)
    base = vm._path("/net") if remote else f"/instances/{g.name}/{g.instance_name}/net"

    def req(method: str, tail: str):
        try:
            c = vm.c if remote else Client(layout)
            return c.request(method, base + tail, {} if method == "POST" else None, timeout=20)
        except (DaemonError, OSError, ui.Fatal):
            return None
    return req


def _check(vm: qemu.VM, project: Project, layout: config.Layout, only: str | None, out: Path) -> int:
    g = vm.g
    plain = project.section("check", "windows" if g.windows else "macos" if g.macos else "linux")
    if plain.get("command"):
        return _check_command(vm, project, plain, out)
    checks = bundle.build(project, layout)
    if g.windows:
        return windows.check(vm, project, out, only, checks)
    if g.macos:
        from ..providers import vz
        return vz.check(vm, project, out, only, checks)
    sec = project.section("check", "linux")
    kind, driver = linux_driver(vm)
    values = project.values("linux", sec, guest=g.name)
    if sec.get("require") and not vm.ssh_ok(util.expand(sec["require"], values)):
        ui.die(util.expand(sec.get("require_message", "{guest} is not ready (wjtest deploy {guest})"), values))
    out.mkdir(parents=True, exist_ok=True)
    progress.report(3, "check: copying the checks in", force=True)
    if not vm.rsync("-a", "--delete", f"{checks}/", "tester@127.0.0.1:.cache/wjtest/checks/"):
        ui.die("rsync failed")
    app = app_command(project, "linux", values)
    if app:
        linux_app(vm, project, values, "ensure")
    ui.log(f"checks in {g.name} ({kind} session, {driver} driver)")
    env = util.expand(sec.get("env", ""), values)
    deploy_cmd = deploy_command(project, "linux", values)
    env = " ".join(x for x in (env, f"WJTEST_APP={shlex.quote(app)}" if app else "",
                               'WJTEST_APP_LOG="$HOME/.cache/wjtest/app.log"' if app else "",
                               f"WJTEST_DEPLOY={shlex.quote(deploy_cmd)}" if deploy_cmd else "") if x)
    if g.physical:
        # A real computer has no way back to wjtestd (QEMU's guests have 10.0.2.100, which on a
        # real network may be someone else's): progress and network reports off, as on macOS VMs.
        env = f"WJTEST_PROGRESS_URL= {env}"
    args = " ".join(util.expand(sec.get("args", ""), values).split())
    py = g["GUEST_PYTHON"] or "python3"
    cmd = (f". ~/.cache/wjtest/session.env; rm -rf ~/.cache/wjtest/out; {env} {py} ~/.cache/wjtest/checks/run.py "
           f"--driver {driver} --target {g.name} --out ~/.cache/wjtest/out {args}"
           + (f" --only {only}" if only else "") + " 2>&1")
    # The checks themselves may report each one from the guest (agent/progress.py).
    progress.report(5, "check: running the checks", force=True)
    rc = checkrun.run(vm, cmd, out)
    progress.report(95, "check: copying the results", force=True)
    if not vm.rsync("-a", "tester@127.0.0.1:.cache/wjtest/out/", f"{out}/"):
        ui.warn("could not copy the results back")
    rc = checkrun.finish(out, rc)
    if app:
        (out / "logs").mkdir(parents=True, exist_ok=True)
        if not vm.rsync("-a", "tester@127.0.0.1:.cache/wjtest/app.log", f"{out}/logs/app.log"):
            ui.warn("could not copy the app's log back")
    shot = out / "shots" / "screen.png"
    if not vm.screenshot(shot):
        shot.unlink(missing_ok=True)
    progress.report(100, "checks passed" if rc == 0 else "checks failed", force=True)
    return rc


def _check_command(vm: qemu.VM, project: Project, sec: dict, out: Path) -> int:
    """[check.<os>] command: the project's own test command in the guest, instead of a wjtest
    runner. Its output is the check's log; `reports` (paths or patterns in the guest: JUnit,
    CTest, TAP) are copied back to reports/ and read for the report's Tests section. It fails
    when the command does, or when a test does."""
    from ..run import reports as testreports
    g = vm.g
    values = project.values("windows" if g.windows else "macos" if g.macos else "linux", sec, guest=g.name)
    if sec.get("require") and not vm.ssh_ok(util.expand(sec["require"], values)):
        ui.die(util.expand(sec.get("require_message", "{guest} is not ready (wjtest deploy {guest})"), values))
    out.mkdir(parents=True, exist_ok=True)
    cmd = util.expand(str(sec["command"]), values)
    env = sec.get("env", "")
    ui.log(f"check in {g.name}: {cmd}")
    progress.report(5, "check: running the command", force=True)
    rc = vm.ssh(f"{env} {cmd}" if env and not g.windows else cmd).returncode
    progress.report(90, "check: copying the test reports", force=True)
    pats = sec.get("reports") or []
    pats = [pats] if isinstance(pats, str) else [str(x) for x in pats]
    found: list[Path] = []
    for i, pat in enumerate(pats):
        dest = out / "reports" / str(i)
        dest.mkdir(parents=True, exist_ok=True)
        if vm.scp("-r", f"tester@127.0.0.1:{util.expand(pat, values)}", f"{dest}/"):
            found += [f for f in sorted(dest.rglob("*")) if f.is_file()]
        else:
            ui.warn(f"no test report at {pat} in {g.name}")
    tests = testreports.summarize(found) if found else None
    if tests:
        (out / "reports" / "summary.json").write_text(json.dumps(tests, indent=2) + "\n")
        (ui.ok if not tests["failed"] else ui.bad)(testreports.describe(tests))
        for f in tests["failures"][:10]:
            print(f"    {f}", flush=True)
    progress.report(100, "check passed" if rc == 0 and not (tests or {}).get("failed") else "check failed", force=True)
    return rc or (1 if tests and tests["failed"] else 0)


def shot(name: str | None, layout: config.Layout, dest: str | None = None) -> None:
    """A screenshot into the current directory (or dest): not a project's test result."""
    vm = running_vm(name, layout)
    f = Path(dest).expanduser().resolve() if dest else Path.cwd() / f"{vm.g.slug}-{util.run_id()}.png"
    if not vm.screenshot(f):
        f.unlink(missing_ok=True)
        ui.die("no screenshot (QMP and in-guest capture both failed)")
    print(f)


def remote_line(line: str, macos: bool) -> str:
    """The command line as the guest's shell gets it. macOS's login shell is zsh, which doesn't
    split an unquoted $VAR into words (P="perl x.pl"; $P fails): there it runs in /bin/sh, as
    on Linux, so one command works on both. Not a login shell: the environment is the same."""
    return f"/bin/sh -c {shlex.quote(line)}" if macos else line


def ssh(name: str | None, args: list[str], layout: config.Layout) -> int:
    vm = running_vm(name, layout)
    if args and args[0] == "--":
        args = args[1:]
    tty = ["-t"] if sys.stdin.isatty() and sys.stdout.isatty() else []
    # ssh joins a command's words with spaces (no quoting): the same here.
    cmd = vm.argv(remote_line(" ".join(args), vm.g.macos) if args else None, tty[0] if tty else "")
    if ui.JSON:                                    # its output is kept for the one object
        return subprocess.run(cmd).returncode
    # A child, not exec'd: this process stays, keeping the lease touched while it runs
    # (clientcmds.touching). Ctrl+C is ssh's to act on (the terminal sends it to both): here
    # it only waits on.
    p = subprocess.Popen(cmd)
    while True:
        try:
            rc = p.wait()
            return 128 - rc if rc < 0 else rc          # ended by a signal: as a shell says it
        except KeyboardInterrupt:
            continue


def cp(src: str, dest: str, layout: config.Layout, recursive: bool) -> int:
    """scp between here and a guest: <guest>:<path> on either side."""
    remote = [s for s in (src, dest) if ":" in s and not os.path.exists(s)]
    if len(remote) != 1:
        ui.die("wjtest cp: exactly one side is <guest>:<path>")
    name = remote[0].split(":", 1)[0]
    vm = running_vm(name, layout)

    def conv(s: str) -> str:
        return f"tester@127.0.0.1:{s.split(':', 1)[1]}" if s is remote[0] else s
    return 0 if vm.scp(*(["-r"] if recursive else []), conv(src), conv(dest)) else 1


def open_in(name: str, layout: config.Layout, *, git: str = "", ref: str = "", dest: str = "", url: str = "",
            file: str = "", fname: str = "", install: bool = False, show: bool = False, check: bool = False,
            mount: bool = False, read_only: bool = False, source: str = "", wait_s: int = 240,
            unpack: bool = False, hand_over: bool = False, try_from: str = "") -> int:
    """Brings something into a running VM or a container: `git` cloned into
    `dest`, `url` opened in its browser, `file` (a path here, or a link) copied in (and with
    `install` installed, `show` opened on its desktop, `check` installed and checked as a run),
    or with `mount` the folder it was started with mounted at `dest`. `unpack`: an archive copied
    in is unpacked beside it (and with `show` that folder opened). What the UI's Start does
    once the VM runs; also `wjtest open` in a terminal."""
    from ..checks import launch
    try:
        if git:
            git, ref = launch.check_git(git), launch.check_ref(ref)
        if url:
            url = launch.check_url(url)
        if file and launch.URL_RE.match(file):
            file = launch.check_url(file)
    except launch.LaunchError as e:
        ui.die(str(e))
    if sum(map(bool, (git, url, file, mount))) != 1:
        ui.die("wjtest open <ref> --git URL [--ref R] [--dir D] | --url URL | --file PATH|URL [--install|--show|--check] "
               "| --mount --dir D [--read-only]")
    if name.startswith("container:"):
        return _open_container(name.split(":", 1)[1], git=git, ref=ref, dest=dest, file=file, fname=fname,
                               mount=mount, source=source, unpack=unpack)
    vm = running_vm(name, layout)
    if not vm.wait_ssh(wait_s, "starting"):
        ui.die(f"{vm.g.ref} doesn't answer on SSH")
    if git:
        if vm.g.windows:
            ui.die(f"{vm.g.ref} is Windows: opening a repository in a terminal works on Linux and macOS machines for now")
        dest = dest or launch.repo_dir(git)
        if subprocess.run(vm.argv("sh -s"), input=launch.INSTALL_GIT, text=True, env=qemu.ssh_env()).returncode != 0:
            ui.die(f"no git in {vm.g.ref}, and it couldn't be installed")
        ui.log(f"cloning {git}{f' ({ref})' if ref else ''} into {dest}")
        if subprocess.run(vm.argv("sh -s"), input=launch.clone_script(git, dest, ref), text=True,
                          env=qemu.ssh_env()).returncode != 0:
            blocked = vm.g.conf.get("GUEST_NETWORK") == "off"
            ui.die(f"the clone failed (above){f': {vm.g.name} has its network blocked (Hardware…)' if blocked else ''}")
        ui.ok(f"{git} is in {vm.g.ref}:{dest}")
        return 0
    if url:
        desktop_open(vm, url, wait_s)
        ui.ok(f"{url} opened in {vm.g.ref}'s browser")
        return 0
    if mount:
        if vm.g.windows or vm.g.macos:
            ui.die(f"{vm.g.ref}: mapping a folder works on Linux machines")
        if not dest:
            ui.die("--mount needs --dir (where it goes in the guest)")
        if subprocess.run(vm.argv("sh -s"), input=launch.mount_script(dest, not read_only), text=True,
                          env=qemu.ssh_env()).returncode != 0:
            ui.die(f"couldn't mount the shared folder in {vm.g.ref} (was it started with one? its kernel needs virtiofs)")
        ui.ok(f"mapped into {vm.g.ref}:{dest}")
        return 0
    # A file or folder: from here, or a link.
    link = bool(launch.URL_RE.match(file))
    local = None if link else Path(file).expanduser()
    if local is not None and not local.exists():
        ui.die(f"{file}: no such file or folder here")
    fname = launch.safe_name(fname or (launch.url_name(file) if link else local.name))
    is_dir = bool(local and local.is_dir())
    dest = dest or (f"~/{fname}" if is_dir else f"~/Downloads/{fname}")
    if check:
        from ..checks import installcheck
        t = installcheck.try_from_run(try_from, vm) if try_from else None
        rc = installcheck.run(vm, layout, file, fname, dest, t, hand_over=hand_over)
        if hand_over:
            ui.ok(f"{fname} is on {vm.g.ref}: its screen is ready for interactive use" + ("" if rc == 0 else " (the check found a problem: its report says what)"))
            return 0
        return rc
    bring_in(vm, file, local, dest, layout)
    target = launch.windows_path(dest) if vm.g.windows else dest
    if unpack and not is_dir:
        target = _unpack(vm, dest, fname)
        if not show:
            ui.ok(f"{fname} is unpacked in {vm.g.ref}:{launch.unpack_dir(dest)}")
            return 0
        desktop_open(vm, target, wait_s, what=launch.unpack_dir(dest))
        ui.ok(f"{fname} unpacked, its folder open on {vm.g.ref}'s desktop")
        return 0
    if install:
        _install(vm, target, fname, wait_s)
    elif show:
        desktop_open(vm, target, wait_s, what=fname)
        ui.ok(f"{fname} opened on {vm.g.ref}'s desktop")
    else:
        ui.ok(f"{fname} is in {vm.g.ref}:{dest}")
    return 0


def _unpack(vm: qemu.VM, dest: str, fname: str) -> str:
    """The archive at `dest` in the guest unpacked beside it: that folder (Windows' own path there)."""
    from ..checks import launch
    if not launch.archive_ext(fname):
        ui.die(f"{fname} isn't an archive wjtest unpacks ({' '.join(launch.ARCHIVE_EXTS)})")
    out = launch.unpack_dir(dest)
    ui.log(f"unpacking {fname} into {out}")
    if vm.g.windows:
        if launch.archive_ext(fname) in launch.ONE_FILE_EXTS:
            ui.die(f"unpacking a lone {launch.archive_ext(fname)} file on Windows: zip and tar archives work")
        win = launch.windows_path(out)
        rc, text = windows_ps(vm, launch.unpack_ps(launch.windows_path(dest), win))
        print(text.strip(), flush=True)
        if rc != 0:
            ui.die(f"couldn't unpack {fname} (above)")
        return win
    if subprocess.run(vm.argv("sh -s"), input=launch.unpack_script(dest, out), text=True,
                      env=qemu.ssh_env()).returncode != 0:
        ui.die(f"couldn't unpack {fname} (above)")
    return out


def bring_in(vm: qemu.VM, file: str, local: Path | None, dest: str, layout: config.Layout) -> None:
    """`file` into the guest at `dest`: a link fetched there (here when its network is blocked,
    or the guest can't), a path here copied over SSH."""
    import tempfile
    from ..checks import launch
    rel = dest[2:] if dest.startswith("~/") else dest
    if local is None:
        blocked = vm.g.conf.get("GUEST_NETWORK") == "off"
        if not blocked:
            if vm.g.windows:
                win = launch.windows_path(dest)
                rc, out = windows_ps(vm, f"$ErrorActionPreference = 'Stop'\n$ProgressPreference = 'SilentlyContinue'\n"
                                         f"$w = {util.ps_quote(win)}\n"
                                         f"New-Item -ItemType Directory -Force (Split-Path $w) | Out-Null\n"
                                         f"Invoke-WebRequest -UseBasicParsing -Uri {util.ps_quote(file)} -OutFile $w\n"
                                         f"if (-not (Test-Path -LiteralPath $w)) {{ exit 1 }}\n"
                                         f"'downloaded: ' + $w + ' (' + (Get-Item -LiteralPath $w).Length + ' bytes)'")
                print(out.strip(), flush=True)
                ok = rc == 0
            else:
                ok = subprocess.run(vm.argv("sh -s"), input=launch.fetch_script(file, dest), text=True,
                                    env=qemu.ssh_env()).returncode == 0
            if ok:
                ui.log(f"downloaded {file} in {vm.g.ref}")
                return
            ui.warn(f"{vm.g.ref} couldn't download it itself: downloading it here")
        else:
            ui.log(f"{vm.g.name} has its network blocked: downloading {file} here")
        tmp = Path(tempfile.mkdtemp(prefix="wjtest-get-", dir=str(layout.state)))
        local = tmp / launch.safe_name(Path(dest).name)
        try:
            if not util.curl(file, local):
                ui.die(f"couldn't download {file}")
            _put(vm, local, rel)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        return
    _put(vm, local, rel)


def _put(vm: qemu.VM, local: Path, rel: str) -> None:
    """A file or folder here into the guest, at `rel` (from its user's home)."""
    parent = rel.rsplit("/", 1)[0] if "/" in rel else ""
    if parent:
        if vm.g.windows:
            windows_ps(vm, f"New-Item -ItemType Directory -Force (Join-Path $HOME '{parent}') | Out-Null")
        else:
            vm.ssh(f"mkdir -p {shlex.quote(parent)}", quiet=True)
    size = sum(f.stat().st_size for f in local.rglob("*") if f.is_file()) if local.is_dir() else local.stat().st_size
    ui.log(f"copying {local} into {vm.g.ref} ({size / 1e6:.1f} MB)")
    if not vm.scp(*(["-r"] if local.is_dir() else []), str(local), f"tester@127.0.0.1:{rel}"):
        ui.die(f"could not copy {local} to {vm.g.ref}")


def windows_ps(vm: qemu.VM, script: str) -> tuple[int, str]:
    """A PowerShell script in a Windows guest, from a file: its SSH shell may itself be
    PowerShell, which would expand a one-line command's $ before the inner one sees it. Its
    exit status and output."""
    import tempfile
    from ..providers.windows import WIN_PS
    with tempfile.NamedTemporaryFile("w", suffix=".ps1", delete=False, newline="\r\n") as f:
        f.write(script + "\n")
    try:
        vm.ssh('powershell -NoProfile -Command "New-Item -ItemType Directory -Force C:\\wjtest\\run | Out-Null"', quiet=True)
        if not vm.scp(f.name, "tester@127.0.0.1:C:/wjtest/run/wjtest-open.ps1"):
            return 1, "could not copy the script in"
    finally:
        Path(f.name).unlink(missing_ok=True)
    r = vm.ssh(f"{WIN_PS} C:\\wjtest\\run\\wjtest-open.ps1", capture=True)
    return r.returncode, (r.stdout or "") + (r.stderr or "")


def _install(vm: qemu.VM, target: str, fname: str, wait_s: int) -> None:
    """Installs (Linux) or starts the installer on the desktop (Windows, macOS), per type."""
    from ..checks import launch
    ext = launch.installer_ext(fname)
    want = launch.INSTALLERS.get(ext)
    if not want:
        ui.die(f"{fname} isn't an installer wjtest knows")
    if want != vm.g.os:
        ui.die(f"{fname} is for {want}, and {vm.g.ref} is {vm.g.os}")
    if vm.g.os == "linux":
        if subprocess.run(vm.argv("sh -s"), input=launch.install_script_linux(target, fname), text=True,
                          env=qemu.ssh_env()).returncode != 0:
            ui.die(f"installing {fname} failed (above)")
        if ext == ".appimage":
            desktop_open(vm, target, wait_s, what=fname)
            ui.ok(f"{fname} started on {vm.g.ref}'s desktop")
        else:
            ui.ok(f"{fname} installed in {vm.g.ref}: try it on its screen")
        return
    desktop_open(vm, target, wait_s, what=fname, install=True)
    ui.ok(f"{fname}'s installer is open on {vm.g.ref}'s screen")


def desktop_open(vm: qemu.VM, target: str, wait_s: int, what: str = "", install: bool = False) -> None:
    """A URL or a file opened on the VM's desktop, by its own handler: once someone (tester)
    is logged in there."""
    import tempfile
    from ..checks import launch
    deadline = time.time() + wait_s
    said = False

    def waiting(why: str) -> bool:
        nonlocal said
        if time.time() > deadline:
            return False
        if not said:
            ui.log(f"waiting for {vm.g.ref}'s {why}")
            said = True
        time.sleep(3)
        return True
    if vm.g.windows:
        from ..providers.windows import WIN_PS
        with tempfile.NamedTemporaryFile("w", suffix=".cmd", delete=False, newline="") as f:
            f.write(launch.open_windows_cmd(target, install=install))
        try:
            vm.ssh('powershell -NoProfile -Command "New-Item -ItemType Directory -Force C:\\\\wjtest\\\\run | Out-Null"', quiet=True)
            if not vm.scp(f.name, "tester@127.0.0.1:C:/wjtest/run/open-it.cmd"):
                ui.die(f"could not copy to {vm.g.ref}")
        finally:
            Path(f.name).unlink(missing_ok=True)
        # Edge's first run would show its welcome pages instead of the page: off, by its policy
        # (best effort: SSH sessions of the VM's admin account are elevated).
        vm.ssh('reg add "HKLM\\\\SOFTWARE\\\\Policies\\\\Microsoft\\\\Edge" /v HideFirstRunExperience /t REG_DWORD /d 1 /f',
               quiet=True)
        while vm.ssh(f"{WIN_PS} C:\\\\wjtest\\\\wjtest-desktop.ps1 run C:\\\\wjtest\\\\run\\\\open-it.cmd 60", quiet=True).returncode != 0:
            if not waiting("desktop (logged in?)"):
                ui.die(f"couldn't open it on {vm.g.ref}'s desktop (is someone logged in there?)")
    elif vm.g.macos:
        q = shlex.quote(target) if launch.URL_RE.match(target) else launch.home_path(target)
        while not vm.ssh_ok(f"open {q}"):
            if not waiting("desktop (logged in?)"):
                ui.die(f"couldn't open it on {vm.g.ref}'s desktop (is someone logged in there?)")
    else:
        from ..catalog.machines import CONSOLE
        if vm.g["GUEST_DESKTOP_NAME"] == CONSOLE:
            ui.die(f"{vm.g.name} has no desktop (console only): nothing to open it on")
        while not vm.ssh_ok(launch.SESSION_FRESH):
            if not waiting("desktop session (the login)"):
                ui.die(f"no desktop session in {vm.g.ref} yet (logged in? wjtest-session started?)")
        if subprocess.run(vm.argv("sh -s"), input=launch.open_linux(target, what), text=True,
                          env=qemu.ssh_env()).returncode != 0:
            ui.die(f"couldn't open {what or target} in {vm.g.ref}")


def _open_container(cname: str, *, git: str, ref: str, dest: str, file: str, fname: str, mount: bool,
                    source: str, unpack: bool = False) -> int:
    """The same in a container (Start's shell containers): under /work."""
    from ..checks import launch
    e = util.engine()
    if not e:
        ui.die("no container engine answers")
    r = subprocess.run([e, "inspect", "-f", "{{.State.Running}}", cname], capture_output=True, text=True)
    if r.stdout.strip() != "true":
        ui.die(f"container {cname} isn't running")

    def sh(script: str, root: bool = False) -> int:
        return subprocess.run([e, "exec", "-i", *(["-u", "0"] if root else []), cname, "sh", "-s"], input=script,
                              text=True).returncode
    sh(f"mkdir -p {launch.CONTAINER_WORK}", root=True)
    if git:
        dest = dest or f"{launch.CONTAINER_WORK}/{launch.repo_dir(git)[2:]}"
        if sh(launch.INSTALL_GIT.replace("sudo -n ", ""), root=True) != 0:
            ui.die(f"no git in {cname}, and it couldn't be installed")
        ui.log(f"cloning {git}{f' ({ref})' if ref else ''} into {dest}")
        if sh(launch.clone_script(git, dest, ref)) != 0:
            ui.die("the clone failed (above)")
        ui.ok(f"{git} is in {cname}:{dest}")
        return 0
    if mount:
        ui.ok(f"{source or 'the folder'} is mapped at {dest} in {cname}")
        subprocess.run([e, "exec", cname, "ls", "-la", dest])
        return 0
    import tempfile
    tmp = None
    try:
        if launch.URL_RE.match(file):
            tmp = Path(tempfile.mkdtemp(prefix="wjtest-get-"))
            local = tmp / launch.safe_name(fname or launch.url_name(file))
            ui.log(f"downloading {file}")
            if not util.curl(file, local):
                ui.die(f"couldn't download {file}")
        else:
            local = Path(file).expanduser()
            if not local.exists():
                ui.die(f"{file}: no such file or folder here")
        dest = dest or f"{launch.CONTAINER_WORK}/{launch.safe_name(fname or local.name)}"
        ui.log(f"copying {local} into {cname}:{dest}")
        if subprocess.run([e, "cp", str(local), f"{cname}:{dest}"]).returncode != 0:
            ui.die(f"could not copy it into {cname}")
    finally:
        if tmp:
            shutil.rmtree(tmp, ignore_errors=True)
    if unpack and launch.archive_ext(dest):
        out = launch.unpack_dir(dest)
        ui.log(f"unpacking it into {out}")
        if sh(launch.unpack_script(dest, out)) != 0:
            ui.die("couldn't unpack it (above)")
        ui.ok(f"{local.name} is unpacked in {cname}:{out}")
        return 0
    ui.ok(f"{local.name} is in {cname}:{dest}")
    return 0


def task_on_lease(task_name: str, name: str, project: Project, layout: config.Layout, args: list[str],
                  hold_instance) -> int:
    """`wjtest task --lease` (or the task's lease = true): on a fresh lease of the machine (this
    computer's, or node/machine), on the project's layer as `wjtest test` takes it: deployed,
    then the task, then released. wjtestd ends the lease soon after its hold should this end
    without releasing it (killed)."""
    from ..client import Client, DaemonError
    from ..sharing import nodes, remotevm
    from .clientcmds import project_layer, wait_lease
    from .testcmd import _release
    if task_name not in project.tasks():
        ui.die(f"no task '{task_name}' in {project.root / 'wjtest.toml'} (tasks: {' '.join(project.tasks()) or 'none'})")
    from ..catalog import placement, vmenvs
    from ..catalog import targets as tg
    c = Client(layout).ensure()
    # As `wjtest test` takes its targets: a [targets] name of the project's (windows11), a
    # description, env@machine, or a machine; then where it runs, and the environment's layer.
    spec = name
    w = tg.by_name(project, name) or (tg.parse(name, layout) if tg.is_description(name) else tg._bare_blueprint(name, layout))
    if w is not None:
        found = tg.fits(w, layout, project)
        if not found:
            ui.die(f"{name}: no machine fits it here: {tg.build_hint(w)}")
        spec = f"{w.env}@vm:{found[0].ref}" if w.env else found[0].ref
        ui.log(f"{w.label}: on {found[0].ref}")
    x = vmenvs.parse(spec, layout, project)
    ref = placement.place(c, layout, x.ref if x else spec)
    node, local = nodes.split(ref, layout)
    machine, inst = guests.split_ref(local)
    if inst != "default":
        ui.die(f"--lease takes a machine, not an instance ({name}): wjtest task {task_name} {name} without --lease "
               "uses that one")
    if x:
        x.node, x.machine = node or "", machine
    at = remotevm.prefix(node)
    layer = vmenvs.ensure(x, layout, c, project=project) if x else project_layer(c, ref, layout)
    try:
        lease = c.request("POST", f"{at}/leases", {"target": f"qemu:{machine}", "env": dict(os.environ),
                                                   "layer": layer or "", "ends_with_hold": True})
    except DaemonError as e:
        ui.die(e.args[0])
    ref = f"{node}/{lease['ref']}" if node else lease["ref"]
    ui.log(f"lease {lease['id']}: {ref}, for task {task_name}")
    try:
        if wait_lease(c, lease, at):
            ui.die(f"{ref} did not start")
        with hold_instance(ref, f"{project.name} task {task_name}"):
            vm = remotevm.vm(ref, layout, c) if node else qemu.VM(guests.load(ref, layout), layout)
            if not vm.ssh_ok("exit") and not vm.wait_ssh(600):
                ui.die(f"{ref} does not answer SSH")
            os_ = "windows" if vm.g.windows else "macos" if vm.g.macos else "linux"
            if project.tasks()[task_name].get("deploy", True) and project.section("deploy", os_):
                deploy(ref, project, layout)
            return task(task_name, ref, project, layout, args)
    finally:
        _release(c, lease, keep=False, at=at)


def task(task_name: str, name: str | None, project: Project, layout: config.Layout, args: list[str]) -> int:
    tasks = project.tasks()
    if task_name not in tasks:
        ui.die(f"no task '{task_name}' in {project.root / 'wjtest.toml'} (tasks: {' '.join(tasks) or 'none'})")
    t = tasks[task_name]
    vm = running_vm(name, layout)
    want = t.get("guest_os")
    if want and vm.g.os != want:
        ui.die(f"task {task_name} is for {want} guests; {vm.g.name} is {vm.g.os}")
    if t.get("push_source"):
        if vm.g.windows:
            windows.push_source(vm, project)
        else:
            dest = project.section("deploy", "linux").get("dest") or f"{project.name}-src"
            vm.track(dest)
            if not vm.rsync("-a", "--delete", *rsync_excludes(project), f"{project.root}/",
                            f"tester@127.0.0.1:{dest}/"):
                ui.die("rsync failed")
    # A task is a run: recorded, on the UI's Activity page.
    from ..run.core import track
    from .. import reporting
    out = project.run_dir(util.run_id()) / task_name
    target = {"kind": "vm", "name": vm.g.ref, "ref": vm.g.ref, "os": vm.g.os}
    if t.get("command"):
        os_ = "windows" if vm.g.windows else "macos" if vm.g.macos else "linux"
        t = {**t, "command": util.expand(str(t["command"]), project.values(os_, guest=vm.g.name))}
        ui.log(f"{task_name} in {vm.g.name}")
        from ..providers.qemu import ssh_env
        from ..run.targets import windows_proc
        rc = track(layout, f"task {task_name}", target, vm.argv(t["command"], "-tt"), out, env=ssh_env(),
                   tty_stdin=True, command=t["command"],
                   start=(lambda rid: windows_proc(vm, t["command"], rid)) if vm.g.windows else None)
        reporting.finish(out.parent, "task", project)
        return rc
    if t.get("host"):
        out.mkdir(parents=True, exist_ok=True)
        env = {**os.environ, "WJTEST_GUEST": vm.g.name, "WJTEST_OUT": str(out), "WJTEST_SRC": str(project.root),
               "WJTEST_GUEST_OS": vm.g.os, "WJTEST": shlex.join([sys.executable, "-m", "wjtest"])}
        script = project.root / t["host"]
        ui.log(f"{task_name}: {t['host']} ({vm.g.name})")
        rc = track(layout, f"task {task_name}", {**target, "kind": "host", "name": "host"}, [str(script), *args],
                   out, cwd=str(project.root), env=env, command=shlex.join([t["host"], *args]))
        reporting.finish(out.parent, "task", project)
        return rc
    ui.die(f"task {task_name}: needs 'command' (in the guest) or 'host' (a script here)")


def vm_list(layout: config.Layout) -> None:
    print(f"{'MACHINE':<24} {'DESKTOP':<32} {'STATE':<14} {'IMAGE':<10} {'DISK':<6}")
    for n in guests.names():
        g = guests.load(n, layout)
        if g.physical:
            held = qemu.VM(g, layout).running()
            print(f"{n:<24} {g.desc:<32} {'held' if held else 'free':<14} {'physical':<10} {'-':<6} "
                  f"{g.ssh_user}@{g.ssh_host}")
            continue
        image = g.image()
        state = "created" if image else "-"
        if qemu.VM(g, layout).running():
            state = f"running:{g.port()}"
        disk = "-"
        dirs = [d for d in (g.images_dir, layout.layers / n, layout.instances / n) if d.exists()]
        if dirs:
            out = subprocess.run(["du", "-shc", *map(str, dirs)], capture_output=True, text=True).stdout
            disk = out.strip().splitlines()[-1].split()[0] if out.strip() else "-"
        exp = g.expires()
        note = f"evaluation until {exp}" if exp else ""
        if image and layers.is_flat(image) and not g.windows:
            note = (note + "; " if note else "") + "flat image"
        print(f"{n:<24} {g.desc:<32} {state:<14} {image.name if image else '-':<10} {disk:<6} {note}".rstrip())
        for inst in guests.instances(n, layout):
            if inst == "default":
                continue
            gi = guests.load(f"{n}/{inst}", layout)
            up = qemu.VM(gi, layout).running()
            st = f"running:{gi.port()}" if up else "stopped"
            on = gi.instance_meta().get("layer", "")
            if not up and (why := guests.stop_note(gi.instance_meta())):
                on = f"{on} · {why}" if on else why
            print(f"  {gi.ref:<22} {'':<32} {st:<14} {'':<10} {util.du(gi.instance):<6} {on}".rstrip())
