"""wjtest term: a shell in a container or a VM, with the current folder mapped into it (or
with --copy, copied in; with --no-map, neither: the shell in the home folder there).

    wjtest term --on <target|image:ref> [--keep] [--desktop] [--copy|--map|--no-map] [--root] [--shell S] [-- command...]
    wjtest term --on <target|image:ref|machine> --network <network> [--as <name>]   on a network (wjtest network)
    wjtest term --on <machine|env@vm:machine|alias> [--copy|--map|--no-map] [--keep] [--x11] [--shell S] [-- command...]

The folder goes along by default for a person; an AI agent's terminal brings it only when the
agent asks (--map or --copy), so a command of its in the guest can't reach the user's files by
accident (folder_mode).

A Docker target (xfce, cinnamon...: named after their desktop; its image, built first if
missing) or any image (image:fedora:45, or fedora:45 alone). The current folder is mounted at the same path (on Windows: /work/<name>),
and the shell runs as the current user (files it makes are owned by that user), with a login shell: bash where the
image has it, else sh. `-- command` runs that instead of a shell, and exits with its code.

The container is named after the target and the folder, so running it again in the same folder
comes back to the same one: a second terminal joins it, and it goes when the last one leaves,
unless --keep (then it stays, stopped or running, for next time). --desktop (a target) runs its
desktop too, as the Docker page's Start does: its screen on the Docker page, and the shell's
display, Wayland socket and bus are that desktop's, so apps started from it open there.
--copy works on a copy of the folder instead (nothing done in it reaches the original).

A VM (a machine, an environment on one, or an alias of either: win11-msys2): a fresh one is
leased there (the environment built first when missing), and the shell starts in the folder:
PowerShell on Windows. The folder is mapped in, and what changes there changes here: a Windows
VM on this computer has it as drive W: (virtiofs; WinFsp is installed in the VM the first time:
winmap.py); a Linux or macOS VM has it at work/<name> in its user's home, and a Windows VM on
another computer as W:, all over the shell's SSH connection (sshfs, installed in the VM the
first time; macOS: its own WebDAV client, nothing installed: sshmap.py). --copy (any VM) copies
the folder to work/<name> in its user's home instead (in a git repository: git's files, not the
ignored ones; never .git), and nothing comes back.
It's released when the shell ends, unless --keep (then it stays until released or idle, as a
lease does). --x11 (a Linux VM, named or not): programs started in the shell open on this
desktop (x11.py).

    wjtest term --on <machine|env@vm:machine|alias>/<name> [--copy] [--shell S] [-- command...]

A persistent VM by name, on this computer's machines: the first run makes it (on the
environment's layer, built first when missing), kept until `wjtest vm discard`; each next run
comes back to it, starting it when it's stopped and joining it when it's running. It's never
removed when the shell ends. A Windows VM gets the folder as W: when it's started; coming back
to it running from another folder maps that one over SSH, as X:. Made on an environment that has
changed since, it opens as it is, and says so.

    wjtest term --on <node>/<machine>/<name> | <env>@vm:<node>/<machine>/<name> [--copy] [-- command...]

The same on a node: made there (kept; its name starts with this computer's name on the node,
lowercase, as the node names a remote computer's VMs), started, or joined. The folder goes in over
SSH, as for a lease there; a Windows one that's running already gets it as X:.

    wjtest term --on <env>@host [--shell S] [-- command...]

This computer, with an environment's tools (c-cmake@host): the environment built in wjtest's
store when missing (hostenvs.py), then a shell here, in this folder, with only its tools on
PATH and the user's variables that would point a build elsewhere left out (as a run on
<env>@host has). bash without its startup files (they'd set PATH again), its prompt naming the
environment, its history in the environment's folder; --shell S runs S as it is, startup files
and all. Nothing is leased or copied: the
shell is the user's, in the user's folder.

    wjtest term --on <node> [--map|--copy] [--shell powershell] [-- command...]

Another computer itself (a node: wjtest node list): a shell there as its wjtestd's user, in
that user's home, through wjtestd (no SSH, no key: the terminal its UI opens, for its admins).
Nothing is leased and no folder goes along unless asked: --map maps this folder there, what
changes there changes here (sshfs on that computer, in passive mode, its SFTP carried by
wjtestd's connection and served here by sftpserve.py: no port opened on either computer);
--copy copies it instead (git's files, as a run sends them), removed when the shell ends.
Either way, paths [project] exclude names (a signing key) aren't there at all. `-- command` runs that there and exits with its code. Not this computer:
it's the local one. A node with the name of something here (a target, a machine, an alias)
is never guessed: wjtest stops and says which prefix picks each (node:pi, vm:pi, docker:pi).
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import os
import re
import shlex
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

from ..host import hostos
from .. import ui, util
from . import x11

HOME = "/tmp/home"           # HOME in the container (any image, any user id: writable)
LABEL = "wjtest.started=term"


def parse(argv: list[str]) -> tuple[argparse.Namespace, list[str]]:
    cmd: list[str] = []
    if "--" in argv:
        i = argv.index("--")
        argv, cmd = argv[:i], argv[i + 1:]
    p = util.Parser(prog="wjtest term", description="A shell in a container, this folder mapped into it.")
    p.add_argument("--on", required=True, metavar="TARGET|image:REF|VM|NODE",
                   help="a Docker target (debian-13-xfce, or an alias: xfce), any image (fedora:45), "
                        "a VM: a machine, an environment on one (env@vm:windows-11), an alias of either; "
                        "<any of those>/<name>: a persistent VM, made once and come back to; "
                        "or another computer itself: a node (pi, or node:pi)")
    p.add_argument("--keep", action="store_true", help="leave the container for next time (the same folder comes back to it); "
                                                       "a VM: leave it running")
    p.add_argument("--network", metavar="NAME", help="a container, or a Linux VM: on this network, with the groups on it (wjtest network)")
    p.add_argument("--as", dest="as_name", metavar="NAME", help="its name on the network (default: the image's or the machine's)")
    p.add_argument("--desktop", action="store_true", help="run the target's desktop too (its screen on the Docker page)")
    p.add_argument("--copy", action="store_true", help="work on a copy of this folder, not the folder itself")
    p.add_argument("--map", nargs="?", const="", metavar="HOW",
                   help="this folder mapped in (a node's shell: only with it; a container's or VM's: the default "
                        "for a person, an AI agent asks for it). A macOS VM's HOW: nfs (the default: its NFS "
                        "client), webdav (its WebDAV client), sync (WebDAV, and a copy of its files at "
                        "~/sync/<name> kept up to date by wjtest-sync); each has wjtest-remount")
    p.add_argument("--no-map", action="store_true", help="no folder: the shell in the home folder there")
    p.add_argument("--x11", action="store_true", help="a Linux VM: programs started in the shell open on this desktop "
                                                      "(those in the VM can see its screen and keys meanwhile)")
    p.add_argument("--root", action="store_true", help="as root, not as the current user")
    p.add_argument("--shell", metavar="PATH", help="the shell (default: bash if there, else sh)")
    a = p.parse_args(argv)
    if a.map not in (None, "", *MAC_MAPS):
        p.error(f"--map {a.map}: a macOS VM's way is nfs, webdav or sync (--map alone: the default way)")
    if a.as_name and not a.network:
        p.error("--as: its name on a network (--network)")
    if a.network and a.keep and not is_vm(a.on):
        p.error("--network: a terminal on a network ends with its last shell, so it can't be kept (--keep); a group stays: wjtest group up")
    return a, cmd


MAC_MAPS = ("nfs", "webdav", "sync")


def folder_mode(a, default: str) -> str:
    """Whether this folder goes along: "map", "copy" or "none". --map, --copy and --no-map say;
    without them, default (a node's shell: none; a container's or VM's: map), except for an AI
    agent, which gets the folder only when it asks: a command of its in the guest then can't
    reach the user's files by accident."""
    from .. import agents
    said = [o for o, v in (("--map", a.map is not None), ("--copy", a.copy), ("--no-map", a.no_map)) if v]
    if len(said) > 1:
        ui.die(f"{' and '.join(said)}: one of them", code=ui.USAGE)
    if said:
        return {"--map": "map", "--copy": "copy", "--no-map": "none"}[said[0]]
    if default == "map" and agents.current():
        ui.log("no folder: an AI agent's terminal brings this folder only when it asks (--map, or --copy)")
        return "none"
    return default


def resolve(e: str, on: str) -> tuple[str | None, str]:
    """(target or None, image) for --on: a target's image (built when missing), or image:<ref>."""
    from ..catalog import aliases
    from ..containers import envs
    from ..providers import container as cp
    name = on.removeprefix("docker:")
    if name in aliases.layer_aliases() or ("@" in name and not name.startswith("image:")):
        # A container layer: an alias naming one, or <env>@<target>.
        r = envs.build(envs.resolve(name))
        return r.target, r.image
    on = aliases.resolve(name, "docker")
    if on.startswith("image:"):
        ref = on.removeprefix("image:")
        if not ref or ref.startswith("-"):
            ui.die("--on image:<ref>, e.g. image:fedora:45")
        return None, ref
    if on not in cp.TARGETS and (":" in on or "/" in on):
        return None, on                       # an image named as Docker names it (debian:13, ghcr.io/x/y)
    if on not in cp.TARGETS:
        envs.need_full_name(on, "a machine or Docker image")
        from ..catalog import machines
        vms = [m for m in machines.names() if m not in cp.TARGETS]
        ui.die(f"no machine, environment or Docker target {on} here."
               + (f" Machines (VMs): {', '.join(vms)}." if vms else "")
               + f" Docker targets, named after their desktop: {', '.join(cp.TARGETS)}"
               + _image_hint(on) + "; any image: --on image:<ref> (or a short name: debian:13, fedora:45...)")
    image = cp.image_name(on)
    if subprocess.run([e, "image", "inspect", image], capture_output=True).returncode != 0:
        ui.log(f"building the {on} image (first use)")
        if not cp.build_image(e, on, None):
            ui.die(f"building the {on} image failed")
    return on, image


def _user_name() -> str:
    """The current user's name, as a container's passwd takes it (letters, digits, . _ -)."""
    import getpass
    try:
        n = getpass.getuser()
    except (OSError, KeyError):
        n = ""
    return re.sub(r"[^A-Za-z0-9._-]", "", n)[:32] or "user"


def host_name(target: str | None, image: str) -> str:
    """The container's host name, for its prompt: the target, or the image's name and tag
    (debian:13 -> debian-13), not its id."""
    base = target or image.split("/")[-1].split("@")[0]
    return re.sub(r"[^a-z0-9]+", "-", base.lower()).strip("-")[:63] or "term"


def _image_hint(on: str) -> str:
    """A distribution's image for a name like debian13, ubuntu-24.04, fedora: "; Debian 13 itself: --on debian:13"."""
    import re as _re
    m = _re.fullmatch(r"(debian|ubuntu|fedora|alpine|archlinux|arch|opensuse-leap|leap|opensuse-tumbleweed|tumbleweed|"
                      r"almalinux|alma|rockylinux|rocky|centos)[-_ ]?([0-9][0-9.]*)?", on.lower())
    if not m:
        return ""
    repo = {"arch": "archlinux", "leap": "opensuse/leap", "opensuse-leap": "opensuse/leap", "tumbleweed": "opensuse/tumbleweed",
            "opensuse-tumbleweed": "opensuse/tumbleweed", "alma": "almalinux", "rocky": "rockylinux"}.get(m.group(1), m.group(1))
    ref = f"{repo}:{m.group(2)}" if m.group(2) else f"{repo}:latest"
    return f"; {m.group(1).capitalize()}{' ' + m.group(2) if m.group(2) else ''} itself: --on {ref}"


def container_name(target: str | None, image: str, folder: Path, bare: bool = False) -> str:
    """The same folder and image: the same name (so a second run comes back to it). A target's
    is wjtest-<target>-term-…, shown under its image on the Docker page; one on another image of
    the target's (a tools layer: an environment, wjtest-tools:<key>; a saved layer) has that
    image in its hash too, so it's never the target's own one's. bare: one without the folder
    (--no-map), never one that has it."""
    from ..providers import container as cp
    own = not target or image in (cp.image_name(target), f"{cp.image_name(target)}:latest")
    key = f"{folder}\0no-folder" if bare else str(folder)
    h = hashlib.sha256((key if own else f"{key}\0{image}").encode()).hexdigest()[:8]
    slug = re.sub(r"[^a-z0-9]+", "-", folder.name.lower()).strip("-")[:20] or "root"
    slug = f"{slug[:13]}-nomap" if bare else slug
    if target:
        return f"wjtest-{target}-term-{slug}-{h}"
    stem = re.sub(r"[^a-z0-9]+", "-", image.split("/")[-1].lower()).strip("-")[:24]
    return f"term-{stem}-{slug}-{h}"


def state(e: str, name: str) -> str:
    """running | exited | created | ... | "" (no such container)."""
    r = subprocess.run([e, "inspect", "-f", "{{.State.Status}}", name], capture_output=True, text=True)
    return r.stdout.strip() if r.returncode == 0 else ""


def sessions(e: str, name: str) -> int:
    """Shells in it now (its running docker exec sessions)."""
    r = subprocess.run([e, "inspect", "-f", "{{len .ExecIDs}}", name], capture_output=True, text=True)
    try:
        return int(r.stdout.strip() or 0)
    except ValueError:
        return 0


def image_target(e: str, image: str) -> str | None:
    """The target an image of wjtest's is of (its wjtest.target label: a tools layer, a saved
    layer, a run's image), so a terminal on it is named and shown as that target's; else None."""
    from ..providers import container as cp
    r = subprocess.run([e, "image", "inspect", "--format", '{{index .Config.Labels "wjtest.target"}}', image],
                       capture_output=True, text=True)
    t = r.stdout.strip() if r.returncode == 0 else ""
    return t if t in cp.TARGETS else None


def run(argv: list[str]) -> int:
    a, cmd = parse(argv)
    if a.x11 and not is_vm(a.on):
        ui.die(f"--x11: for a Linux VM, and {a.on} isn't one here (a machine by that name: vm:{a.on})", code=ui.USAGE)
    if a.network and (a.on.endswith("@host") or host_node(a.on)):
        ui.die(f"--network: for a container or a VM, and {a.on} is neither (an image: --on image:<ref>)", code=ui.USAGE)
    if a.on.endswith("@host") and a.on != "@host":
        return run_hostenv(a, cmd)
    node = host_node(a.on)
    if node:
        return run_host(a, node, cmd)
    if is_vm(a.on):
        own = own_vm(a.on)
        if not own:
            return run_vm(a, cmd)
        from .. import config
        from ..sharing import nodes
        node = nodes.split(own[0], config.Layout())[0]
        if a.network and node:
            ui.die(f"--network: {own[0]} is kept on another computer, and a VM there joins a network when it is leased for it: "
                   f"wjtest term --on {node}/<machine> --network {a.network}", code=ui.USAGE)
        return run_own_remote(a, cmd, node, *own) if node else run_own(a, cmd, *own)
    e = util.need_engine()
    target, image = resolve(e, a.on)
    if not target:
        target = image_target(e, image)
    from ..providers import container as cp
    if a.desktop and (not target or not cp.has_desktop(target)):
        ui.die(f"--desktop: {a.on} has no desktop (a Docker target with one: xfce, cinnamon...)")
    if a.map:
        ui.die(f"--map {a.map}: for a macOS VM; a container has this folder at the same path (--map alone)")
    mode = folder_mode(a, "map")
    folder = Path.cwd().resolve()
    inside = HOME if mode == "none" else f"/work/{folder.name or 'root'}" if hostos.WINDOWS or mode == "copy" else str(folder)
    name = container_name(target, image, folder, bare=mode == "none")
    net = None
    if a.network:
        # One of the network's own: another network, or this one made again, has another.
        from .. import config
        from ..run import networks
        net = networks.to_join(config.Layout(), a.network)
        name += "-" + hashlib.sha256(f"{net.rec['id']}\0{a.as_name or ''}".encode()).hexdigest()[:6]
    st = state(e, name)
    made = False
    if st and st != "running":
        ui.log(f"{name}: starting it again")
        if subprocess.run([e, "start", name], capture_output=True).returncode != 0:
            ui.die(f"could not start {name} (docker rm {name} to begin afresh)")
    elif not st:
        from ..providers import container as cp
        user = ["--user", "0:0"] if a.root else util.container_user(e)
        mount = ["-v", f"{folder}:{inside}"] if mode == "map" else []
        if a.desktop:
            run_it = ["-p", "127.0.0.1::5900", "-e", f"WJTEST_TARGET={target}", "-e", cp.VNC_PASSWORD,
                      "--entrypoint", "sh", image, "-c", cp.DESKTOP_RUN]
        else:
            run_it = ["--entrypoint", "sleep", image, "infinity"]
        args = [e, "run", "-d", "--init", "--name", name, "--hostname", host_name(target, image),
                "--label", LABEL, "--label", f"wjtest.term.dir={folder}",
                "--shm-size=512m", *([] if a.keep else ["--rm"]), *user, *mount, "-e", f"HOME={HOME}",
                *cp.appearance_args(target), *run_it]
        from .. import agents, config
        if agents.current():
            agents.check_container(config.Layout(), agents.current(), e)
        seat = networks.Seat(config.Layout(), a.network, "terminal", name, a.as_name or "", host_name(target, image),
                             not target or cp.network_allowed(target)) if net else None
        args[2:2] = seat.args() if seat else cp.network_args(target)
        r = subprocess.run(args, capture_output=True, text=True, env={**os.environ, cp.VNC_PASSWORD: cp.vnc_password()})
        if r.returncode != 0:
            if seat:
                seat.leave()
            ui.die(f"could not start a container from {image}: {r.stderr.strip()[-500:]}")
        if seat:
            try:
                seat.arrived()
            except BaseException:
                subprocess.run([e, "rm", "-f", name], capture_output=True)
                seat.leave()
                raise
            ui.log(f"on the network {a.network} as {seat.name}")
        made = True
        agents.made_container(config.Layout(), agents.current(), name, r.stdout.strip())
        ex = ["exec", "-u", "0:0", name, "sh", "-c"]
        uid, gid = ("0", "0") if a.root else (util.container_ids() if not hostos.WINDOWS else ("0", "0"))
        subprocess.run([e, *ex, f"mkdir -p {HOME} {shlex.quote(inside)} && chown {uid}:{gid} {HOME}"], capture_output=True)
        if str(uid) != "0":
            # A name for the user's id there (else the prompt says "I have no name!"): the user's own.
            who = shlex.quote(_user_name())
            subprocess.run([e, *ex, f"getent passwd {uid} >/dev/null || echo {who}:x:{uid}:{gid}:{who}:{HOME}:/bin/sh >>/etc/passwd; "
                                    f"getent group {gid} >/dev/null || echo {who}:x:{gid}: >>/etc/group"], capture_output=True)
        if mode == "copy":
            if subprocess.run([e, "cp", f"{folder}/.", f"{name}:{inside}"], capture_output=True).returncode != 0:
                ui.die(f"copying {folder} in failed")
            subprocess.run([e, *ex, f"chown -R {uid}:{gid} {shlex.quote(inside)}"], capture_output=True)
        if a.desktop:
            _wait_desktop(e, name)
    else:
        ui.log(f"{name}: joining it (another terminal has it)" if sessions(e, name) else f"{name}: back in it")
    ui.log(f"{a.on}: " + (f"no folder, the shell in {HOME}" if mode == "none" else f"{folder} at {inside}")
           + (" (a copy)" if mode == "copy" else "")
           + (f" · its screen: the Docker page ({name})" if a.desktop else "")
           + ("" if a.keep or not made else " · removed on exit"))
    ui.emit({"container": name, "kept": bool(a.keep), "desktop": bool(a.desktop), "folder": inside})
    rc = _shell(e, name, inside, a, cmd)
    # It goes with the last terminal, unless kept (or it was kept before: --keep made it).
    if not a.keep and state(e, name) == "running" and _alone(e, name) and _was_made_unkept(e, name):
        subprocess.run([e, "rm", "-f", name], capture_output=True)
        if net:
            with contextlib.suppress(ui.Fatal):           # the network may have gone before it
                net.tidy()
    return rc


def _alone(e: str, name: str) -> bool:
    """No other terminal is in it. The engine lists a shell that has just ended for a moment more."""
    for _ in range(10):
        if not sessions(e, name):
            return True
        time.sleep(0.1)
    return False


def _was_made_unkept(e: str, name: str) -> bool:
    """Started without --keep (with --rm): it goes when its last terminal leaves."""
    r = subprocess.run([e, "inspect", "-f", "{{.HostConfig.AutoRemove}}", name], capture_output=True, text=True)
    return r.stdout.strip() == "true"


def _wait_desktop(e: str, name: str, seconds: int = 90) -> None:
    t0 = time.time()
    while time.time() - t0 < seconds:
        log = subprocess.run([e, "logs", name], capture_output=True, text=True).stdout
        if "desktop: ready" in log:
            return
        if "did not start" in log or state(e, name) not in ("running", "created"):
            ui.die(f"{name}'s desktop didn't start:\n{log[-1500:]}")
        time.sleep(1)
    ui.warn(f"{name}: its desktop hasn't said it's ready yet; carrying on")


def _shell(e: str, name: str, inside: str, a, cmd: list[str]) -> int:
    """The shell (or the command) in it, in the folder, with its desktop's environment."""
    user = ["-u", "0:0"] if a.root else (["-u", "{}:{}".format(*util.container_ids())] if not hostos.WINDOWS and e != "podman" else [])
    tty = ["-it"] if sys.stdin.isatty() and sys.stdout.isatty() else ["-i"]
    env = f"[ -f /tmp/session.env ] && . /tmp/session.env; export HOME={HOME}; "
    if cmd:
        line = cmd[0] if len(cmd) == 1 else shlex.join(cmd)
        what = f"{env}exec sh -lc {shlex.quote(line)}"
    elif a.shell:
        what = f"{env}exec {shlex.quote(a.shell)} -l"
    else:
        what = f"{env}if command -v bash >/dev/null 2>&1; then exec bash -l; else exec sh -l; fi"
    return subprocess.run([e, "exec", *tty, *user, "-w", inside, name, "sh", "-c", what]).returncode


# ---- a VM: a fresh one (a lease), this folder copied in --------------------------------------

VM_WORK = "work"             # under the VM user's home: work/<folder's name>


def is_vm(on: str) -> bool:
    """--on names a VM: a machine (vm:<machine>, <node>/<machine>, its alias), an environment on
    one (<env>@vm:<machine>), or an alias of either."""
    from ..catalog import aliases
    from .. import config
    from ..catalog import machines
    from ..sharing import nodes
    from ..catalog import vmenvs
    from ..providers import container as cp
    layout = config.Layout()
    if on.startswith("vm:"):
        return True
    if on.startswith(("docker:", "image:")):
        return False
    if vmenvs.parse(on, layout, _project()):
        return True
    if on in aliases.layer_aliases() or "@" in on:
        return False                        # a Docker layer's (envs.resolve says if it isn't)
    node, local = nodes.split(on, layout)
    if node:
        return True
    name = aliases.resolve(on.partition("/")[0], "vm")          # <machine>/<name>: a named VM on it
    return name in machines.names() and (name not in cp.TARGETS or "/" in on)


def _project():
    from .. import project
    return project.find()


def files_of(folder: Path) -> list[str]:
    """What a copy takes, relative to the folder: in a git repository, git's files (tracked
    and untracked, not ignored), else everything; never .git."""
    r = subprocess.run(["git", "-C", str(folder), "ls-files", "-z", "-co", "--exclude-standard"],
                       capture_output=True) if shutil.which("git") else None
    if r is not None and r.returncode == 0:
        names = [x for x in r.stdout.decode(errors="surrogateescape").split("\0") if x]
        return sorted(x for x in dict.fromkeys(names) if (folder / x).is_file() or (folder / x).is_symlink())
    out = []
    for p in sorted(folder.rglob("*")):
        rel = p.relative_to(folder)
        if ".git" in rel.parts:
            continue
        if p.is_file() or p.is_symlink():
            out.append(rel.as_posix())
    return out


def copy_in(vm, folder: Path, dest: str, windows: bool) -> None:
    """The folder's files into the VM at `dest` (relative to its user's home): one tar sent
    with scp, unpacked there by tar (Windows 10 and later have it)."""
    import tarfile
    import tempfile
    names = files_of(folder)
    size = sum((folder / n).lstat().st_size for n in names)
    ui.log(f"copying {len(names)} files ({size / 1024 ** 2:.1f} MiB) of {folder} in")
    with tempfile.TemporaryDirectory() as tmp:
        tar = Path(tmp) / "wjtest-term.tar"
        with tarfile.open(tar, "w") as t:
            for n in names:
                t.add(folder / n, arcname=n, recursive=False)
        if not vm.scp(str(tar), "tester@127.0.0.1:wjtest-term.tar"):
            ui.die("copying the folder in failed (scp)")
    if windows:
        d = util.ps_quote(dest.replace("/", "\\"))
        unpack = (f"New-Item -ItemType Directory -Force {d} | Out-Null; tar -x -f wjtest-term.tar -C {d}; "
                  "$rc = $LASTEXITCODE; Remove-Item wjtest-term.tar; exit $rc")
    else:
        q = shlex.quote(dest)
        unpack = f"mkdir -p {q} && tar -x -f wjtest-term.tar -C {q}; rc=$?; rm -f wjtest-term.tar; exit $rc"
    if vm.ssh(unpack).returncode != 0:
        ui.die(f"unpacking the folder in the VM failed (at ~/{dest})")


def prompt_env(label: str) -> str:
    """bash's prompt naming `label` (a node's VM: mac1/debian-13-xfce) where it has the host
    name (\\h, which can't hold a /): set before each prompt, after the VM's .bashrc made it."""
    pc = 'PS1="${PS1//\\\\h/' + label.replace("/", "\\/") + '}"'
    return f"export PROMPT_COMMAND={shlex.quote(pc)}; "


def vm_shell(vm, dest: str, windows: bool, shell: str | None, cmd: list[str], *, port: int = 0,
             extra: tuple[str, ...] = (), mac: bool = False, label: str = "", drive: str = "",
             mac_map: str = "nfs", x11_on: bool = False) -> int:
    """A shell (or the command) in the VM, in the copy or the mapped folder; its exit code. With
    a port, the folder is mounted over this connection first (sshmap.py): at dest (Linux, under
    the home folder) or as the drive (Windows), and on Linux unmounted when the shell ends. A
    label: the name bash's prompt shows for the VM."""
    from ..files import sshmap
    from ..providers.qemu import ssh_env
    tty = "-tt" if sys.stdin.isatty() and sys.stdout.isatty() else ""
    if windows:
        go = f"Set-Location -LiteralPath {util.ps_quote(dest.replace('/', chr(92)))}"
        if port:
            go = f"{sshmap.windows_mount(port, drive or sshmap.DRIVE)}; {go}"
        if cmd:
            line = cmd[0] if len(cmd) == 1 else " ".join(cmd)
            remote = f"{go}; {line}; exit $LASTEXITCODE"
        elif shell:
            # Another shell (pwsh, cmd): started there, as the default one is.
            remote = f"{go}; & '{shell}'"
        else:
            remote = (f"powershell -NoLogo -NoExit -Command \"{go}\"" if not port
                      else sshmap.ps(go, "-NoLogo -NoExit"))
    else:
        if cmd:
            line = cmd[0] if len(cmd) == 1 else shlex.join(cmd)
            run = f"sh -lc {shlex.quote(line)}"
        else:
            run = (prompt_env(label) if label else "") + (shlex.quote(shell) if shell else '"${SHELL:-/bin/sh}"') + " -l"
        if port:
            where = sshmap.mac_start(dest, mac_map) if mac else f'"$HOME"/{shlex.quote(dest)}'
            mount, unmount = ((sshmap.mac_mount(port, dest, mac_map), sshmap.mac_unmount(dest)) if mac
                              else (sshmap.linux_mount(port, dest), sshmap.linux_unmount(dest, port)))
            remote = f"{mount}; cd {where} && {run}; wjrc=$?; {unmount}; exit $wjrc"
        else:
            remote = f"cd {shlex.quote(dest)} && {{ {run}; }}" if label and not cmd else f"cd {shlex.quote(dest)} && exec {run}"
    if x11_on:
        remote, extra = x11.CHECK + remote, (*x11.OPTS, *extra)
    return subprocess.run(vm.argv(remote, tty, ("-o", "ServerAliveInterval=30", *extra)), env=ssh_env()).returncode


def vm_machine(on: str):
    """(node or None, the machine's Guest) that --on runs on, without leasing anything."""
    from ..catalog import aliases
    from .. import config
    from ..catalog import guests
    from ..sharing import nodes
    from ..catalog import vmenvs
    layout = config.Layout()
    named = vmenvs.parse(on, layout, _project())
    if named:
        if not named.node:
            return None, guests.load(named.machine, layout)
        try:
            return named.node, _remote(f"{named.node}/{named.machine}", layout)
        except ui.Fatal:
            return named.node, None
    node, local = nodes.split(on.removeprefix("vm:"), layout)
    if node:
        try:
            return node, _remote(on.removeprefix("vm:"), layout)
        except ui.Fatal:
            if not on.startswith("vm:"):
                docker_on_node(node, local)
            # A name the node resolves when leasing (an alias of its own), or a node that can't
            # say: the lease says what it is (or that there's none), and the VM what it runs.
            return node, None
    return None, guests.load(guests.split_ref(aliases.resolve(local, "vm"))[0], layout)


def _remote(ref: str, layout):
    """A machine on a node, as its node describes it (no instance of it); refused (ui.Fatal)
    when it can't."""
    from ..sharing import remotevm
    return remotevm.load(ref, layout, instance=False)


def docker_on_node(node: str, name: str) -> None:
    """A Docker target's name (or its image's: wjtest-<target>[:tag]) after a node's name, not
    one of its machines: said so, since term runs Docker targets on this computer only."""
    from ..client import Client, DaemonError
    from .. import config
    target = name.split(":", 1)[0].removeprefix("wjtest-")
    try:
        rows = Client(config.Layout()).request("GET", f"/nodes/{node}/containers", timeout=30).get("targets", [])
    except (DaemonError, OSError):
        return
    if any(r.get("target") == target for r in rows):
        ui.die(f"{target} is a Docker target on {node}, not a machine there: wjtest term runs Docker targets "
               f"on this computer only (--on {target}). On {node}, it takes a VM: {node}/<machine>")


def map_how(node: str | None, g) -> str:
    """How this folder goes into a VM on that machine: virtiofs (a Windows VM here: wjtestd
    shares it), ssh (over the shell's connection: sshfs in a Linux VM or a Windows VM on another
    computer, macOS's WebDAV client in a macOS one); or refused, with why, before anything is
    leased."""
    if g is not None and g.physical:
        ui.die(f"{g.name} is a computer, not a VM: this folder isn't mapped into it. --copy copies it in "
               "(what changes there stays there)"
               + (f"; a plain shell there, nothing leased: wjtest term --on {node}" if node else ""))
    return "virtiofs" if not node and g is not None and g.windows else "ssh"


def check_can_map(c) -> None:
    """Before anything is leased, built or booted: whether wjtestd can map a folder into a VM
    (virtiofsd here; a wjtestd that knows how)."""
    from ..client import DaemonError
    try:
        info = c.request("GET", "/info")
    except DaemonError as e:
        ui.die(e.args[0])
    if "virtiofsd" not in info:
        ui.die("wjtestd is older than this wjtest: it can't map a folder into a VM. Restart it "
               "(wjtest daemon stop, then any command starts it; or systemctl --user restart wjtestd)")
    if not info["virtiofsd"]:
        ui.die("mapping this folder into a VM needs virtiofsd on this computer: sudo apt install virtiofsd "
               "(dnf install virtiofsd, pacman -S virtiofsd). Or --copy copies it in (what changes there stays there)")


def run_vm(a, cmd: list[str]) -> int:
    """wjtest term on a VM: a fresh one leased on the machine or environment (built first when
    missing), a shell there, in this folder: mapped in (a Windows VM here: virtiofs, as drive
    W:; any other: over SSH, sshmap.py) or with --copy copied in (nothing comes back); released
    when the shell ends, unless --keep."""
    from . import clientcmds
    from .. import config
    from ..catalog import guests
    from ..sharing import remotevm
    from ..client import Client, DaemonError
    from ..providers.qemu import VM
    folder = Path.cwd().resolve()
    mode = folder_mode(a, "map")
    how = mode if mode != "map" else map_how(*vm_machine(a.on))
    if a.x11:
        x11.check_here(vm_machine(a.on)[1])
    if a.desktop:
        ui.die("--desktop: a VM's screen is in the UI (Running); leave it out")
    if a.root:
        ui.die("--root: in a VM the session runs as its user (tester), an administrator; leave it out")
    layout = config.Layout()
    c = Client(layout)
    c.ensure()
    if how == "virtiofs":
        check_can_map(c)
    # The machine or environment as it is: the folder's project layer isn't built (what its
    # prepare script needs may be another environment's); the shell is the place to run it.
    rc, ref, lease, at = clientcmds.lease_vm(c, layout, a.on.removeprefix("vm:"), no_prepare=True,
                                             **({"network": a.network, "as_name": a.as_name} if a.network else {}),
                                             **({"share": str(folder), "share_rw": True} if how == "virtiofs" else {}))

    def release() -> None:
        try:
            c.request("DELETE", f"{at}/leases/{lease['id']}")
            ui.log(f"{ref}: released")
        except DaemonError as e:
            ui.warn(f"{ref}: releasing it failed: {e.args[0]} (wjtest release {ref})")

    try:
        if rc != 0:
            ui.die(f"{ref} did not start")
        if how == "virtiofs" and not (lease.get("info") or {}).get("share"):
            ui.die("wjtestd didn't map the folder in: it's older than this wjtest. Restart it "
                   "(wjtest daemon stop, then any command starts it; or systemctl --user restart wjtestd)")
        vm = remotevm.vm(ref, layout, c) if at else VM(guests.load(ref, layout), layout)
        code = open_in(vm, a, cmd, how, folder, layout, ref, at,
                       said_after=" · kept on exit" if a.keep else " · released on exit",
                       emit={"lease": lease["id"], "kept": bool(a.keep)})
    except BaseException:
        if not a.keep:
            release()
        raise
    if a.keep:
        ui.log(f"{ref} stays ({clientcmds.fmt_left(lease)} left; activity keeps it): wjtest ssh {ref}, wjtest release {ref}")
    else:
        release()
    return code


def open_in(vm, a, cmd: list[str], how: str, folder: Path, layout, ref: str, at: str = "", *, said_after: str = "",
            emit: dict | None = None, drive: str = "") -> int:
    """The folder into a started VM (how: copy, virtiofs, ssh; none: no folder, the shell in its
    user's home) and the shell (or the command) there, in it; its exit code. drive: over SSH on
    Windows, the drive it's mapped as (sshmap.DRIVE)."""
    from ..files import sshmap
    if how == "ssh":
        map_how(at, vm.g)        # known only now (a name the node resolved): refused as before
    windows = vm.g.windows
    mac_map = getattr(a, "map", None) or ""
    if mac_map and not (how == "ssh" and vm.g.macos):
        ui.die(f"--map {mac_map}: for a macOS VM's mapped folder (--map alone maps it the default way)")
    mac_map = mac_map or "nfs"
    if not vm.wait_ssh(900 if windows else 300):
        ui.die(f"{ref}: no SSH after boot")
    if a.x11:
        x11.ready(vm)
    port, extra, served = 0, (), None
    try:
        if how == "none":
            dest, where = ".", "its user's home"
            said = "no folder, the shell in its user's home"
        elif how == "copy":
            dest = f"{VM_WORK}/{folder.name or 'root'}"
            copy_in(vm, folder, dest, windows)
            where = f"%USERPROFILE%\\{dest.replace('/', chr(92))}" if windows else f"~/{dest}"
            said = f"a copy of {folder} at {where} (nothing comes back)"
        elif how == "virtiofs":
            from ..files import winmap
            dest = where = winmap.mount(vm, layout) + "\\"
            said = f"{folder} mapped in at {where} (what changes there changes here)"
        else:
            mac = vm.g.macos
            if not mac:
                sshmap.ensure_sshfs(vm, layout, windows)
            served = sshmap.Served(folder, dav=mac and mac_map != "nfs", nfs=mac and mac_map == "nfs",
                                   listing=(lambda: files_of(folder)) if mac and mac_map == "sync" else None)
            port = sshmap.pick_port()
            extra = sshmap.forward(served, port)
            dest = (drive or sshmap.DRIVE) + "\\" if windows else sshmap.linux_dest(folder)
            where = dest if windows else f"~/{dest}"
            name = folder.name or "root"
            said = (f"{folder} mapped in at {where} over SSH (what changes there changes here; "
                    + (f"macOS runs nothing from it (it mounts {'NFS' if mac_map == 'nfs' else 'WebDAV'} noexec): "
                       f"build into a folder of the VM's own, e.g. cmake -B ~/build/{name}" if mac else
                       "every file goes over the network: build into a folder of the VM's own)"))
            if mac:
                said += {"webdav": "; wjtest-remount mounts it afresh, if a file there reads as it was before)",
                         "sync": f"; a copy at ~/{sshmap.sync_dest(dest)} to build from, the shell in it: "
                                 "wjtest-sync brings it up to date, one way; wjtest-remount mounts the folder afresh)",
                         "nfs": "; over NFS; wjtest-remount mounts it afresh)"}[mac_map]
        ui.log(f"{ref}: {said}{said_after}")
        if a.x11:
            ui.log("programs started here open on this desktop; those in the VM can see its screen and keys until the shell ends")
        ui.emit({"vm": ref, **(emit or {}), "folder": where})
        return vm_shell(vm, dest, windows, a.shell, cmd, port=port, extra=extra, mac=how == "ssh" and vm.g.macos,
                        label="/".join(ref.split("/")[:2]) if at else "", drive=drive, mac_map=mac_map, x11_on=a.x11)
    finally:
        if served:
            served.close()


def own_vm(on: str):
    """--on giving a named VM, <machine>/<name> or <env>@vm:<machine>/<name> (an alias of
    either): (its ref, the environment it's on: vmenvs.Named, or None). None: not one (a fresh
    VM is leased)."""
    from ..catalog import aliases
    from .. import config
    from ..sharing import nodes
    from ..catalog import vmenvs
    layout = config.Layout()
    named = vmenvs.parse(on, layout, _project())
    if named:
        if not named.instance:
            return None
        if named.node:
            return f"{named.node}/{named.machine}/{named.instance}", named
        return f"{named.machine}/{named.instance}", named
    node, local = nodes.split(on.removeprefix("vm:"), layout)
    if "/" not in local:
        return None
    if node:
        # On a node: its own machine names (aliases there are the node's), made or found there.
        machine, _, inst = local.partition("/")
        return f"{node}/{machine}/{inst}", None
    machine, _, inst = local.partition("/")
    machine = aliases.resolve(machine, "vm")
    from ..catalog import machines
    if machine not in machines.names():
        return None                        # not a machine here (another computer's: the lease says)
    return f"{machine}/{inst}", None


def run_own(a, cmd: list[str], ref: str, named) -> int:
    """wjtest term on a named VM (<machine>/<name>, <env>@vm:<machine>/<name>): made
    the first time, kept (its layer, the environment's, built first when missing), started when
    it's stopped, joined when it's running; never removed when the shell ends (wjtest vm discard
    does). The folder goes in as for a leased one; a Windows VM running with another folder as W:
    (virtiofs, given at its start) gets this one over SSH, as X:."""
    from .. import config
    from ..catalog import guests, vmenvs
    from ..client import Client
    from ..providers.qemu import VM
    folder = Path.cwd().resolve()
    if a.desktop:
        ui.die("--desktop: a VM's screen is in the UI (Running); leave it out")
    if a.root:
        ui.die("--root: in a VM the session runs as its user (tester), an administrator; leave it out")
    layout = config.Layout()
    g = guests.load(ref, layout)
    mode = folder_mode(a, "map")
    how = mode if mode != "map" else map_how(None, g)
    if a.x11:
        x11.check_here(g)
    c = Client(layout)
    c.ensure()
    if how == "virtiofs":
        check_can_map(c)
    made = g.disk.exists()
    key = ""
    if named and not made:
        key = vmenvs.ensure(named, layout, c)       # the environment as it is (term builds no project layer)
    elif named:
        # Made on the environment as it was: said, not replaced (it's the user's, with what was done in it).
        with contextlib.suppress(ui.Fatal, ValueError):
            now = vmenvs.chain_key(guests.load(named.machine, layout), [lv["request"] for lv in named.levels] or [named.request])
            have = g.instance_meta().get("layer") or ""
            if now and have and have != now:
                ui.warn(f"{ref} was made on {named.env}'s layer as it was ({have}); it's {now} now. It opens as it is: "
                        f"a VM on the new one: wjtest vm discard {ref}, then this again")
    vm = VM(g, layout)
    drive = ""
    from ..run import netvm
    if vm.running():
        if a.network and not netvm.joined(layout, ref, a.network):
            ui.die(f"{ref} is running: a VM joins a network when it starts (wjtest vm down {ref} first)")
        if how == "virtiofs" and (g.instance_meta().get("share") or "") != str(folder):
            # Its W: is the folder it started with (virtiofs, given at its start): this one over SSH.
            how, drive = "ssh", "X:"
            was = g.instance_meta().get("share")
            ui.log(f"{ref} is running{f' with {was} as W:' if was else ''}: this folder goes in over SSH, as X:")
    else:
        argv = ["vm", "up", ref, "--keep", *(["--layer", key] if key else []),
                *(["--share", str(folder), "--share-rw"] if how == "virtiofs" else []),
                *(["--network", a.network, *(["--as", a.as_name] if a.as_name else [])] if a.network else [])]
        why = guests.stop_note(g.instance_meta()) if made else ""
        ui.log(f"{ref}: {'starting it' if made else 'making it' + (f' on {named.env}' if named else '')} (persistent)"
               + (f"; it {why}" if why else ""))
        if c.run_job(argv) != 0:
            ui.die(f"{ref} did not start")
        g = guests.load(ref, layout)
        vm = VM(g, layout)
        if how == "virtiofs" and (g.instance_meta().get("share") or "") != str(folder):
            ui.die("wjtestd didn't map the folder in: it's older than this wjtest. Restart it "
                   "(wjtest daemon stop, then any command starts it; or systemctl --user restart wjtestd)")
    code = open_in(vm, a, cmd, how, folder, layout, ref, said_after=" · persistent: kept on exit", drive=drive)
    ui.log(f"{ref} stays: wjtest term --on {a.on} comes back to it; wjtest vm down {ref} stops it, "
           f"wjtest vm discard {ref} removes it")
    return code


def remote_name(you: str, name: str) -> str:
    """A named VM's name on a node: lowercase, and starting with this computer's name there
    (the node adds it: two computers' VMs never collide), so the same name finds it again."""
    name = name.strip().lower()
    mine = f"{you.replace('_', '-')}-"
    return name if name.startswith(mine) else mine + name


def run_own_remote(a, cmd: list[str], node: str, ref: str, named) -> int:
    """wjtest term on a named VM on a node (<node>/<machine>/<name>,
    <env>@vm:<node>/<machine>/<name>): made the first time (kept, on the environment's layer
    there, built first when missing), started when it's stopped, joined when it's running. Its
    name there starts with this computer's name on the node, as the node gives it. The folder
    goes in over SSH (or --copy), as for a lease there; it's never removed when the shell ends."""
    from . import clientcmds
    from .. import config
    from ..catalog import guests, vmenvs
    from ..client import Client, DaemonError
    from ..sharing import nodes, remotevm
    if a.desktop:
        ui.die("--desktop: a VM's screen is in the UI (Running); leave it out")
    if a.root:
        ui.die("--root: in a VM the session runs as its user (tester), an administrator; leave it out")
    if a.x11:
        x11.check_here()
    layout = config.Layout()
    nodes.need(node, layout)
    folder = Path.cwd().resolve()
    c = Client(layout)
    c.ensure()
    at = f"/nodes/{node}"

    def ask(method: str, path: str, body: dict | None = None):
        try:
            return c.request(method, at + path, body)
        except DaemonError as e:
            ui.die(f"{node}: {e.args[0]}")

    you = str(ask("GET", "/info").get("you") or "")
    if not you:
        ui.die(f"{node}: its wjtestd doesn't say who this computer is there: it's older than this wjtest "
               f"(wjtest node update {node})")
    machine, _, given = nodes.split(ref, layout)[1].partition("/")
    inst = remote_name(you, given)
    if not guests.INSTANCE_RE.match(inst):
        ui.die(f"{given}: on {node} it's named {inst}: lowercase letters, digits and -, at most 32 in all")
    if inst != given:
        ui.log(f"on {node} it's {machine}/{inst}: persistent VMs there start with this computer's name there ({you})")
    ref = f"{node}/{machine}/{inst}"
    info = ask("GET", f"/instances/{machine}/{inst}")
    made = bool(info.get("disk") or info.get("lease"))
    owner = info.get("owner") or ((info.get("lease") or {}).get("user") if made else "")
    if made and owner and owner != you:
        ui.die(f"{ref} is {owner}'s, not this computer's: pick another name")
    if made and info.get("life") not in (None, "kept"):
        ui.die(f"{ref} is a temporary VM there (a lease's or the workbench's), not a persistent one: "
               "pick another name")
    drive = ""
    if info.get("running"):
        ui.log(f"{ref} is running: joining it")
        if info.get("os") == "windows":
            drive = "X:"             # W: may be another terminal's, mapped over its own connection
    elif made:
        why = guests.stop_note(info)
        ui.log(f"{ref}: starting it (persistent)" + (f"; it {why}" if why else ""))
        if c.follow(ask("POST", f"/instances/{machine}/{inst}/start", {}), at) != 0:
            ui.die(f"{ref} did not start")
    else:
        key = "setup"
        if named:
            named.node, named.machine = node, machine
            key = vmenvs.ensure(named, layout, c)       # the environment as it is, built there when missing
        ui.log(f"{ref}: making it" + (f" on {named.env}" if named else "") + " (persistent, kept until wjtest vm discard)")
        lease = ask("POST", f"/instances/{machine}", {"name": inst, "on": key, "life": "kept", "display": "headless"})
        if clientcmds.wait_lease(c, lease, at) != 0:
            ui.die(f"{ref} did not start")
    vm = remotevm.vm(ref, layout, c)
    mode = folder_mode(a, "map")
    how = mode if mode != "map" else map_how(node, vm.g)
    code = open_in(vm, a, cmd, how, folder, layout, ref, at, said_after=" · persistent: kept on exit",
                   emit={"kept": True}, drive=drive)
    ui.log(f"{ref} stays: wjtest term --on {a.on} comes back to it; wjtest vm down {ref} stops it, "
           f"wjtest vm discard {ref} removes it")
    return code



def this_node() -> str:
    """This computer's name as a node ([node] name, else its host name), as wjtestd names it."""
    import socket
    import tomllib
    from .. import config
    try:
        cfg = tomllib.loads(config.read_config_text(config.config_dir() / "config.toml")).get("node", {})
    except (OSError, tomllib.TOMLDecodeError):
        cfg = {}
    return str(cfg.get("name") or socket.gethostname().split(".")[0])


def local_meanings(name: str) -> list[tuple[str, str]]:
    """What a bare name means here besides a node, each with the prefix that says it alone:
    [(what, prefixed)]. A machine, or an alias of one or of a VM's layer: vm:; a Docker target,
    or an alias of one or of a container layer: docker:."""
    from ..catalog import aliases
    from .. import config
    from ..catalog import machines, vmenvs
    from ..providers import container as cp
    out = []
    if name in cp.TARGETS:
        out.append(("a Docker target", f"docker:{name}"))
    with contextlib.suppress(Exception):
        if name in machines.names():
            out.append(("a machine", f"vm:{name}"))
    if not out:                                    # an alias never has a target's or machine's name
        if (v := aliases.layer_aliases().get(name)):
            vm = vmenvs.alias_on_vm(v, config.Layout())
            out.append((f"an alias of {aliases.taken(name)}" + (" (a VM's)" if vm else " (Docker's)"),
                        f"{'vm' if vm else 'docker'}:{name}"))
        elif (t := aliases.table().get(name)):
            vm = name in aliases.table("vm")
            out.append((f"an alias of {t}", f"{'vm' if vm else 'docker'}:{name}"))
    return out


def run_hostenv(a, cmd: list[str]) -> int:
    """--on <env>@host: a shell (or `cmd`) here, in this folder, in the environment."""
    from .. import hostenvs
    from .. import project as projmod
    from ..catalog import engines
    engines.refuse_off("physical")
    bad = [o for o, v in (("--keep", a.keep), ("--desktop", a.desktop), ("--copy", a.copy), ("--root", a.root),
                          ("--map", a.map is not None), ("--no-map", a.no_map)) if v]
    if bad:
        ui.die(f"{a.on}: {', '.join(bad)} {'is' if len(bad) == 1 else 'are'}n't for an environment on this computer (the shell runs here, "
               "in this folder, as the user)", code=ui.USAGE)
    try:
        req = hostenvs.request(a.on.removesuffix("@host"), project=projmod.find())
        hostenvs.plan(req)
    except ValueError as e:
        ui.die(f"{a.on}: {e}", code=ui.USAGE)
    he = hostenvs.build(req)
    env = hostenvs.environ(he)
    cache = hostenvs.cache_dir(Path.cwd().name or "root")     # a run's here, by default: the same project's
    cache.mkdir(parents=True, exist_ok=True)
    env.update(hostenvs.cache_vars(cache), WJTEST_CACHE=str(cache))
    if not cmd:
        if a.shell:
            cmd = [a.shell]
        else:
            bash = (he.path / "basics" / "bash").exists()
            # PS1 set by the shell that starts it: bash drops an inherited one when it isn't
            # interactive (the activation's).
            env["WJTEST_PS1"] = f"({a.on}) \\w \\$ " if bash else f"({a.on}) $ "
            cmd = ["sh", "-c", 'PS1=$WJTEST_PS1; export PS1; unset WJTEST_PS1; exec "$@"', "sh",
                   *(["bash", "--norc", "--noprofile", "-i"] if bash else ["sh", "-i"])]
            env["HISTFILE"] = str(he.path / "history")     # the environment's own, not ~/.bash_history
            env["BASH_SILENCE_DEPRECATION_WARNING"] = "1"  # macOS's bash 3.2: its note about zsh
        ui.log(f"{a.on}: environment {he.name}; exit to leave")
    argv = hostenvs.command(he, cmd)
    sys.stdout.flush()
    sys.stderr.flush()
    os.execve(argv[0], argv, env)                 # the shell's exit code is term's


def host_node(on: str) -> str | None:
    """The node --on names as a computer (pi, node:pi), else None. node:<name> says so outright;
    a bare name that's a node and also something here (a target, a machine, an alias) is
    refused, naming each with the prefix that picks it. This computer is refused: a shell here
    needs no wjtest."""
    from .. import config
    from ..sharing import nodes
    layout = config.Layout()
    named = on.startswith("node:")
    name = on.removeprefix("node:")
    here = name.lower() == this_node().lower()
    if named:
        if here:
            ui.die(f"{name} is this computer, the local one (wjtest term --on <node> is for another one)")
        nodes.need(name, layout)
        return name
    if "/" in name or ":" in name:
        return None
    others = local_meanings(name)
    if here and not others:
        ui.die(f"{name} is this computer, the local one (wjtest term --on <node> is for another one)")
    if not nodes.NAME_RE.match(name) or not nodes.get(name, layout):
        return None
    if others:
        said = [f"the node {name} (--on node:{name})"] + [f"{what} here (--on {pre})" for what, pre in others]
        ui.die(f"{name} means more than one thing: " + "; ".join(said) + ". Say which with its prefix")
    return name


def run_host(a, node: str, cmd: list[str]) -> int:
    """wjtest term on a node itself: its wjtestd's host terminal (GET /host/terminal, relayed
    by this one), as its user, in its home; with a command, that and its exit code."""
    from .. import config
    from ..client import Client, DaemonError
    for flag, why in (("desktop", "its screen is on the Screen page"), ("root", "it's wjtestd's user there: sudo"),
                      ("keep", "nothing is leased")):
        if getattr(a, flag):
            ui.die(f"--{flag}: a shell on {node} itself ({why}); leave it out")
    if hostos.WINDOWS:
        ui.die(f"a terminal on {node} from Windows isn't there yet: open it in the UI (Nodes › {node} › Terminal)")
    c = Client(config.Layout())
    c.ensure()
    try:
        info = c.request("GET", f"/nodes/{node}/host/terminal/info", timeout=30)
    except DaemonError as e:
        ui.die(f"{node}: {e.args[0]}")
    if not info.get("allowed"):
        ui.die(f"{node}: {info.get('why') or 'a terminal there is refused'}")
    query: dict[str, str] = {"exit": "1"}
    if a.shell and a.shell != "sh":
        if a.shell not in (info.get("shells") or []):
            ui.die(f"--shell: {node} offers {', '.join(info.get('shells') or ['sh'])} "
                   "(sh: its user's own shell)")
        query["shell"] = a.shell
    if cmd:
        if not info.get("cmd"):
            ui.die(f"{node}'s wjtestd is older than this wjtest: it opens a shell but can't run a command. "
                   f"Update it (wjtest node update {node}), or leave out -- {cmd[0]}")
        query["cmd"] = cmd[0] if len(cmd) == 1 else shlex.join(cmd)
    if a.map:
        ui.die(f"--map {a.map}: for a macOS VM; a shell on {node} maps this folder with --map alone")
    mode = folder_mode(a, "none")
    here = Path.cwd()
    if mode != "none" and here in (Path.home(), Path(here.anchor)):
        ui.die(f"{'--map' if mode == 'map' else '--copy'}: not the home folder (or /); cd into the folder to bring")
    if mode == "none":
        if not cmd:
            ui.log(f"{node}: a shell as {info.get('user') or 'its wjtestd user'} (wjtestd's user there), in its home")
        ui.emit({"node": node, "user": info.get("user")})
        return host_session(c, f"/nodes/{node}/host/terminal", query, node)
    if not info.get("folder"):
        ui.die(f"{node}'s wjtestd is older than this wjtest: it can't take this folder along. "
               f"Update it (wjtest node update {node}), or run wjtest term from the home folder")
    with NodeFolder(c, node, here, copy=mode == "copy") as path:
        query["cwd"] = path
        if not cmd:
            ui.log(f"{node}: a shell as {info.get('user') or 'its wjtestd user'}, in "
                   + (f"a copy of {here.name} ({path})" if mode == "copy" else f"{here} mapped there ({path})"))
        ui.emit({"node": node, "user": info.get("user"), "path": path, "copy": mode == "copy"})
        return host_session(c, f"/nodes/{node}/host/terminal", query, node)


class NodeFolder:
    """This folder on a node, for its terminal (GET /host/terminal/folder there), while the
    `with` lasts: mapped (served here: sftpserve, over that connection), or a copy (--copy).
    The path there, or ui.die with the node's reason."""

    def __init__(self, c, node: str, folder: Path, copy: bool = False):
        self.c, self.node, self.folder, self.copy = c, node, folder, copy
        self.hidden = _hidden_in(folder)
        self.result: dict = {}
        self.ready = threading.Event()
        self.loop = self.stop = self.thread = None

    def __enter__(self) -> str:
        query = {"name": self.folder.name}
        if self.copy:
            from .. import project
            from ..run import source
            proj = project.find(self.folder)
            src = source.from_dir(self.folder, proj.exclude if proj else [])
            src.check_size(yes=True)
            try:
                up = self.c.request("POST", f"/nodes/{self.node}/uploads?name=source.tar", src.tar("src"), timeout=600)
            except Exception as e:  # noqa: BLE001 - the node's own words
                ui.die(f"copying the folder to {self.node}: {e}")
            query["upload"] = up["id"]
        self.thread = threading.Thread(target=self._run, args=(query,), daemon=True, name="term-folder")
        self.thread.start()
        if not self.ready.wait(60):
            self.result = {"error": "no answer in 60 s"}
        if "path" not in self.result:
            self.__exit__()
            ui.die(f"{self.node}: {self.result.get('error') or 'the folder could not be brought there'}")
        return self.result["path"]

    def __exit__(self, *exc) -> None:
        # The connection may have ended already (the node said why, or went away): its loop is
        # closed then, and there's nothing to stop.
        if self.loop is not None and self.stop is not None:
            with contextlib.suppress(RuntimeError):
                self.loop.call_soon_threadsafe(self.stop.set)
        if self.thread is not None:
            self.thread.join(15)

    def _run(self, query: dict) -> None:
        import asyncio
        try:
            asyncio.run(self._main(query))
        except Exception as e:  # noqa: BLE001 - said to the user as the reason
            self.result.setdefault("error", str(e))
        finally:
            self.ready.set()

    async def _main(self, query: dict) -> None:
        import asyncio
        import json
        import socket
        from urllib.parse import urlencode

        import aiohttp

        from ..client import API
        from ..files import sftpserve
        self.loop, self.stop = asyncio.get_running_loop(), asyncio.Event()
        conn, base, auth = self.c.aio()
        async with aiohttp.ClientSession(connector=conn, headers={**self.c.client_headers(), **auth}) as session:
            try:
                ws = await session.ws_connect(f"{base}{API}/nodes/{self.node}/host/terminal/folder?{urlencode(query)}",
                                              max_msg_size=0, heartbeat=30)
            except aiohttp.WSServerHandshakeError as e:
                self.result["error"] = f"{e.status} {e.message}"
                return
            mine = there = None
            if "upload" not in query:
                mine, there = socket.socketpair()
                threading.Thread(target=sftpserve.serve, daemon=True, name="term-sftp",
                                 args=(str(self.folder), mine.makefile("rb"), mine.makefile("wb")),
                                 kwargs={"hidden": self.hidden}).start()
                there.setblocking(False)

            async def from_node() -> None:
                async for msg in ws:
                    if msg.type == aiohttp.WSMsgType.BINARY and there is not None:
                        await self.loop.sock_sendall(there, msg.data)
                    elif msg.type == aiohttp.WSMsgType.TEXT:
                        with contextlib.suppress(ValueError):
                            self.result.update(json.loads(msg.data))
                        self.ready.set()
                    else:
                        break

            async def to_node() -> None:
                while there is not None and (data := await self.loop.sock_recv(there, 262144)):
                    await ws.send_bytes(data)

            tasks = [asyncio.ensure_future(x) for x in (from_node(), to_node(), self.stop.wait())]
            try:
                await asyncio.wait([tasks[0], tasks[2]], return_when=asyncio.FIRST_COMPLETED)
            finally:
                for t in tasks:
                    t.cancel()
                await ws.close()
                for sk in (there, mine):
                    if sk is not None:
                        sk.close()


def _hidden_in(folder: Path):
    """What [project] exclude hides of a folder (paths relative to it), None without a project."""
    from .. import project
    from ..run.reports import matches
    proj = project.find(folder)
    if not proj or not proj.exclude:
        return None
    pre = os.path.relpath(folder.resolve(), proj.root.resolve()).replace(os.sep, "/")
    pre = "" if pre == "." else pre + "/"
    return lambda rel: matches(pre + rel, proj.exclude)


def host_session(c, path: str, query: dict[str, str], label: str, no_exit: int = 0) -> int:
    """This terminal to a pty WebSocket (run_pty): raw keys up, bytes down, its size as it
    changes; the command's exit code from its last frame (`no_exit` when none came: 0 for a
    wjtestd that sends none, a failure where one must)."""
    import asyncio
    import json
    import os
    import signal
    import threading
    from urllib.parse import urlencode

    import aiohttp

    from ..client import API
    stdin, stdout = sys.stdin.fileno(), sys.stdout.fileno()
    tty_in = os.isatty(stdin)

    def size() -> str | None:
        try:
            cols, rows = os.get_terminal_size(stdout if os.isatty(stdout) else stdin)
        except OSError:
            return None
        return json.dumps({"resize": [cols, rows]})

    async def main() -> int:
        loop = asyncio.get_running_loop()
        conn, base, auth = c.aio()
        code: int | None = None
        async with aiohttp.ClientSession(connector=conn, headers={**c.client_headers(), **auth}) as session:
            try:
                ws = await session.ws_connect(f"{base}{API}{path}?{urlencode(query)}", max_msg_size=0, heartbeat=30)
            except aiohttp.WSServerHandshakeError as e:
                ui.die(f"{label}: {e.status} {e.message}")
            if (s := size()):
                await ws.send_str(s)
            resized = asyncio.Event()
            with contextlib.suppress(ValueError, RuntimeError):
                loop.add_signal_handler(signal.SIGWINCH, resized.set)

            # Keys come from a thread: macOS's kqueue can't watch a terminal, and a read blocks.
            typed: asyncio.Queue[bytes] = asyncio.Queue()

            def read_keys() -> None:
                while True:
                    try:
                        data = os.read(stdin, 65536)
                    except OSError:
                        data = b""
                    loop.call_soon_threadsafe(typed.put_nowait, data)
                    if not data:
                        return
            threading.Thread(target=read_keys, daemon=True, name="term-keys").start()

            async def keys() -> None:
                while (data := await typed.get()):
                    await ws.send_bytes(data)
                if not tty_in:
                    await ws.send_bytes(b"\x04")         # piped input ended: end of input there too

            async def sizes() -> None:
                while True:
                    await resized.wait()
                    resized.clear()
                    if (s := size()):
                        await ws.send_str(s)

            async def output() -> None:
                nonlocal code
                async for msg in ws:
                    if msg.type == aiohttp.WSMsgType.BINARY:
                        os.write(stdout, msg.data)
                    elif msg.type == aiohttp.WSMsgType.TEXT:
                        with contextlib.suppress(ValueError, KeyError, TypeError):
                            code = int(json.loads(msg.data)["exit"])
                    else:
                        break
            up = [asyncio.ensure_future(keys()), asyncio.ensure_future(sizes())]
            try:
                await output()
            finally:
                for t in up:
                    t.cancel()
                with contextlib.suppress(ValueError, RuntimeError):
                    loop.remove_signal_handler(signal.SIGWINCH)
                await ws.close()
        return no_exit if code is None else code

    import termios
    import tty
    saved = termios.tcgetattr(stdin) if tty_in else None
    try:
        if tty_in:
            tty.setraw(stdin)
        return asyncio.run(main())
    finally:
        if saved is not None:
            termios.tcsetattr(stdin, termios.TCSADRAIN, saved)


def main(argv: list[str]) -> int:
    if argv[:1] in (["-h"], ["--help"]) or not argv:
        print(__doc__.strip())
        return 0
    return run(argv)

