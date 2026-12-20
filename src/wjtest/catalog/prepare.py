"""Project layers: a project's [prepare.<os>] baked into a layer on a machine's image
. Run by the CLI, in the project; wjtestd only stores, lists and
locks layers by key.

    [prepare.linux]
    packages = { apt = [...], dnf = [...] }   # by the machine's package family, or by catalog
                                              # entry ("alma-10" = [...]) where one differs
    script = "wjtest/prepare/linux.sh"        # optional; run as root after the packages
    files = ["wjtest/fixtures/config.toml"]   # optional; copied in for the script
    session_hooks = ["wjtest/session.sh"]     # optional; run at each login of the desktop session

    [prepare.windows]
    script = "wjtest/windows/prepare.ps1"     # run elevated (tester is an administrator)
    files = [...]

The key is <project>-<12 hex digits>: a hash of the section, the files it names and the
layer below (image version and setup). Anything changing makes a new key, and so a new
layer beside the old one; `wjtest image gc` removes old ones nothing uses.

On a remote node the node describes the layer below, the CLI leases
an instance on it, runs the same steps through the relay and asks the node to save the
instance as the layer (save-layer), holding the node's build lock meanwhile.
"""

from __future__ import annotations

import json
import re
import shlex
import shutil
import tempfile
from pathlib import Path

from .. import config
from . import busy, layers
from .. import progress, ui, util
from .guests import Guest
from ..project import Project

STAGE_LINUX = "/tmp/wjtest-prepare"
STAGE_WINDOWS = "C:/wjtest-prepare"
# tools.ps1 says so when Windows must restart before it goes on: not a code anything else there ends with.
RESTART_RC = 94


def section(project: Project, g: Guest) -> dict:
    return project.section("prepare", g.os)


def hooks(sec: dict) -> list[str]:
    """[prepare.<os>] session_hooks: the project's files run at each login of the desktop session."""
    h = sec.get("session_hooks") or []
    return [h] if isinstance(h, str) else [str(x) for x in h]


def tcc(sec: dict) -> list[tuple[str, str]]:
    """[prepare.macos] tcc: the privacy permissions to grant, as (service, client): a table
    {service = "Microphone" or "kTCCServiceMicrophone", client = a program's path ("~/" is the
    test user's home), an app's bundle id, or "ssh": what wjtest starts over SSH ([deploy],
    [check] app, the checks), which macOS holds SSH's programs responsible for}, or a list of
    them. Wrong ones end the run, said."""
    rows = sec.get("tcc") or []
    rows = [rows] if isinstance(rows, dict) else rows
    out = []
    for i, r in enumerate(rows if isinstance(rows, list) else [rows]):
        if not isinstance(r, dict) or not r.get("service") or not r.get("client"):
            ui.die(f"[prepare.macos] tcc {i + 1}: a table {{service = \"Microphone\", client = \"/path/to/program\" "
                   "or \"com.example.app\"}}")
        service = str(r["service"])
        service = service if service.startswith("kTCCService") else "kTCCService" + service
        if not re.fullmatch(r"kTCCService[A-Za-z]+", service):
            ui.die(f"[prepare.macos] tcc {i + 1}: {r['service']!r} isn't a TCC service (Microphone, Camera, "
                   "ScreenCapture, Accessibility, AudioCapture, AppleEvents, ...)")
        client = str(r["client"])
        for home in ("~/", "$HOME/", "${HOME}/"):
            if client.startswith(home):
                client = "/Users/tester/" + client[len(home):]
        # Over SSH a command answers to sshd-keygen-wrapper; macOS 15 and later's sshd-session
        # as well (recipes/setup/macos-tcc.sh grants the agent's the same way).
        out += [(service, c) for c in (SSH_CLIENTS if client == "ssh" else (client,))]
    return out


def hook_name(project_name: str, rel: str, ext: str) -> str:
    """A session hook's name where it's installed: <project>-<its file name>, ending in ext (the
    session runs *.sh, or *.ps1 on Windows): hooks run in order of these names."""
    name = f"{slug(project_name)}-{Path(rel).name}"
    return name if name.endswith(ext) else name + ext


def _files(project: Project, sec: dict) -> list[Path]:
    rels = ([sec["script"]] if sec.get("script") else []) + list(sec.get("files", [])) + hooks(sec)
    out = []
    for rel in rels:
        p = project.root / rel
        if not p.is_file():
            ui.die(f"{project.root / 'wjtest.toml'}: [prepare.*] names {rel}, which isn't there")
        out.append(p)
    return out


def slug(name: str) -> str:
    return re.sub(r"[^a-z0-9-]+", "-", name.lower()).strip("-") or "project"


def base_of(g: Guest) -> dict | None:
    """What a project layer on g builds on: {image, ident, kind, flat, includes_prepare}, from
    the local image, or from the node for a machine there (remotevm.RemoteGuest)."""
    if hasattr(g, "base"):
        return g.base()
    image = g.image()
    if not image:
        return None
    top = layers.top_of(image)
    return {"image": image.name, "ident": top.ident, "kind": top.kind, "flat": layers.is_flat(image),
            "includes_prepare": g.image_meta(image).get("includes_prepare", [])}


def prep_toolsets(project: Project, g: Guest) -> list[str]:
    """[prepare.<os>] toolsets: built-in toolsets the project layer needs, put in a tools layer of
    their own under it (shared with any project or environment asking the same, as containers
    do). Not an environment's own made-up project (its toolsets are its request)."""
    if getattr(project, "tools", None):
        return []
    t = section(project, g).get("toolsets") or []
    return [t] if isinstance(t, str) else [str(x) for x in t]


def _below(g: Guest, layout: config.Layout | None, on: str) -> list[dict]:
    """The requests of the tools layers under `on` (the environment a project layer goes on),
    bottom first: what [prepare] toolsets needn't install again."""
    if not on or hasattr(g, "node"):
        return []
    lay = layers.layer_at(layout or g.layout, g.name, on)
    m = lay.meta if lay else {}
    return [*(m.get("below") or []), m["tools"]] if m.get("tools") else []


def _only_tools(sec: dict) -> bool:
    """[prepare] with toolsets and nothing else: no project layer of its own above theirs."""
    return not any(sec.get(k) for k in ("packages", "script", "files", "session_hooks", "tcc"))


def _tools_req(project: Project, g: Guest) -> dict:
    return {"toolsets": prep_toolsets(project, g), "packages": []}


def key_for(project: Project, g: Guest, on: str = "", layout: config.Layout | None = None) -> str | None:
    """The project layer this project wants on g's current image; None when it needs none
    (no [prepare.<os>], or a flat image that already has the project's packages). on: the
    layer it goes on (an environment's: vmenvs.py) instead of the image's top one. With
    [prepare] toolsets: on their tools layer, itself on `on`."""
    if section(project, g) and prep_toolsets(project, g):
        from . import vmenvs
        on = vmenvs.key_for(g, _tools_req(project, g), on, _below(g, layout, on)) or ""
        if not on or _only_tools(section(project, g)):
            return on or None
    return _plain_key(project, g, on, layout)


def _plain_key(project: Project, g: Guest, on: str = "", layout: config.Layout | None = None) -> str | None:
    """key_for() on the layer `on` as it is (the [prepare] toolsets' layer already chosen)."""
    sec = section(project, g)
    base = base_of(g)
    if on:
        lay = None if hasattr(g, "node") else layers.layer_at(layout or g.layout, g.name, on)
        if lay:
            base = {"image": lay.image, "ident": f"{lay.ident}:{lay.key}", "kind": lay.kind, "flat": False}
        elif base and layers.KEY_RE.match(on):
            # Not built yet (a stack's level below), or on another
            # computer: what its ident will be on the current image. Its key says all that's
            # under it, so the key above it can be told now.
            base = {"image": base["image"], "ident": f"{base['image']}:project:{on.rsplit('-', 1)[-1]}:{on}",
                    "kind": "project", "flat": False}
        else:
            base = None
    if not sec or not base:
        return None
    if base["flat"] and project.name in base.get("includes_prepare", []):
        return None
    extra = json.dumps(sec, sort_keys=True) + "\0" + base["ident"] + "\0" + g["GUEST_FAMILY"]
    h = util.hash_files(_files(project, sec), extra=extra, root=project.root)
    return f"{slug(project.name)}-{h[:12]}"


def ensure(project: Project, g: Guest, layout: config.Layout, *, force: bool = False,
           hold=None, on: str = "") -> str | None:
    """The project layer's key, built first when missing (or with force). `hold(paths, label)`
    takes wjtestd's build lock (None: no daemon). on: the layer it goes on (key_for)."""
    if section(project, g) and prep_toolsets(project, g):
        on = _ensure_tools(project, g, layout, hold=hold, on=on)
        if _only_tools(section(project, g)):
            return on                            # nothing else to add: its layer is the tools'
        key = _plain_key(project, g, on, layout)
    else:
        key = key_for(project, g, on, layout)
    if not key:
        return None
    if hasattr(g, "node"):
        return ensure_remote(project, g, layout, key, force=force, on=on)
    lay = layers.project_layer(layout, g.name, key)
    if lay and not force:
        lay.touch()
        return key
    import contextlib
    # Its label in the UI: an environment's name (its tools layer), else the project's.
    label = getattr(project, "label", "") or f"{project.name} prepare"
    # on: the layer it goes on, so the UI shows it building there (a stack's level, an environment's).
    ctx = hold([f"/layers/{g.name}/{key}/hold" + (f"?on={on}" if on else "")], label) if hold else contextlib.nullcontext()
    with ctx:
        # Someone else may have built it while this waited for the lock.
        if layers.project_layer(layout, g.name, key) and not force:
            ui.log(f"{g.name}: {key} was built meanwhile")
            return key
        if force:
            lay = layers.project_layer(layout, g.name, key)
            if lay:
                users = sorted({w for f, ws in layers.users(layout, g.name).items()
                                if f == lay.disk.resolve() for w in ws})
                if users:
                    ui.die(f"{key} is in use ({', '.join(users)}); release or reset those first")
        build(project, g, layout, key, on)
    return key


def _ensure_tools(project: Project, g: Guest, layout: config.Layout, *, hold=None, on: str = "") -> str:
    """[prepare] toolsets' tools layer, on `on`, built when missing: its key."""
    from .. import toolsets
    from . import vmenvs
    req = _tools_req(project, g)
    with tempfile.TemporaryDirectory() as tmp:
        proj = vmenvs.made_up_project(g, req, Path(tmp), _below(g, layout, on))
        proj.label = f"{project.name}'s toolsets"
        if hasattr(g, "node") or not layers.layer_at(layout, g.name, key_for(proj, g, on, layout) or ""):
            vmenvs.need_licences(f"{g.name}: [prepare.{g.os}] toolsets", req["toolsets"], g)
            for x in toolsets.licenses(req["toolsets"], vmenvs.family_of(g)):
                ui.warn(toolsets.license_text(x))
        key = ensure(proj, g, layout, hold=hold, on=on)
    if not key:
        ui.die(f"{g.name}: [prepare.{g.os}] toolsets {', '.join(req['toolsets'])}: their layer wasn't built")
    return key


def _work(project: Project, g: Guest):
    """The steps of a layer build, run in a booted machine: (work(vm), package names)."""
    sec = section(project, g)
    files = _files(project, sec)
    pkgs = sec.get("packages", {})
    family = g["GUEST_FAMILY"]
    if (g.windows or g.macos) and pkgs:
        ui.die(f"[prepare.{g.os}] has no packages (no package manager); use its script")
    names = packages_for(sec, g)
    if not (g.windows or g.macos) and pkgs and names is None:
        ui.die(f"{project.name}'s [prepare.linux] has no {family} packages; {g.name} uses {family} "
               f"(it lists {', '.join(pkgs)})")

    tools = bool(getattr(project, "tools", None))        # an environment's

    def work(vm) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            stage = Path(tmp) / "stage"
            for f in files:
                dest = stage / f.relative_to(project.root)
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(f, dest)
            stage.mkdir(exist_ok=True)
            if g.windows:
                _windows(vm, stage, sec, tools, project.name)
            elif g.macos:
                _macos(vm, stage, sec, tools, project.name)
            else:
                _linux(vm, stage, sec, family, names or [], tools, project.name)
    return work, names


def build(project: Project, g: Guest, layout: config.Layout, key: str, on: str = "") -> layers.Layer:
    sec = section(project, g)
    image = g.image()
    parent = layers.layer_at(layout, g.name, on) if on else layers.top_of(image)
    work, names = _work(project, g)
    extra = {"project": project.name, "packages": names or [], "script": sec.get("script"), **_tools(project)}

    def work_and_list(vm) -> None:
        work(vm)
        extra.update(_installed(project, g, vm))
    ui.log(f"{g.name}: building {project.name}'s layer {key} on the {parent.key} layer of {parent.image}")
    h = key.rsplit("-", 1)[-1]
    return layers.build(g, layout, parent, layers.project_dir(layout, g.name, key), kind="project", key=key,
                        hashed=h, work=work_and_list, extra_meta=extra)


def _tools(project: Project) -> dict:
    """What a tools layer's record keeps: the request, and the version each toolset installed
    (vmenvs.py)."""
    if not getattr(project, "tools", None):
        return {}
    versions = getattr(project, "versions", None)
    below = getattr(project, "below", None)            # a stack's levels under it
    return {"tools": project.tools, **({"toolset_versions": versions} if versions else {}), **({"below": below} if below else {})}


def _installed(project: Project, g: Guest, vm) -> dict:
    """What MSYS2, Microsoft's installer and Apple's updater put in a tools layer ("name version" each), for
    the layer's record: it's the newest there was, so another build may get others."""
    tools = (getattr(project, "tools", None) or {}).get("toolsets", [])
    known = [("c", "/opt/wjtest-apple.txt"), ("git", "/opt/wjtest-apple.txt"), ("homebrew", "/opt/wjtest-brew.txt")] if g.macos else \
        ([("msvc2022", "C:/wjtest-msvc.txt"), ("msvc2026", "C:/wjtest-msvc.txt"), ("msys2", "C:/wjtest-packages.txt")] if g.windows else [])
    files = list(dict.fromkeys(f for t, f in known if t in tools))
    out: dict = {}
    if files:
        out["installed"] = [x.strip() for f in files for x in vm.ssh_out(f"{'cat' if g.macos else 'Get-Content'} {f}").splitlines() if x.strip()]
        if not hasattr(g, "node"):
            # What the one built before it for the same request got, to compare with.
            was = [x for x in layers.project_layers(g.layout, g.name) if x.meta.get("tools") == project.tools and x.meta.get("installed")]
            if was:
                last = max((x.meta for x in was), key=lambda m: m.get("built", ""))
                out["installed_before"] = {"built": last.get("built", ""), "list": last["installed"]}
    if g.windows and (getattr(project, "tools", None) or {}).get("vcpkg"):
        # The environment's vcpkg libraries and what they needed (vmenvs.script_windows).
        got = [x.strip() for x in vm.ssh_out("Get-Content C:/wjtest-vcpkg.txt").splitlines() if x.strip()]
        if got:
            out["vcpkg_installed"] = got
    return out


def ensure_remote(project: Project, g, layout: config.Layout, key: str, *, force: bool = False, on: str = "") -> str:
    """ensure() for a machine on a node: the build runs in a leased instance there, through
    the relay, and the node saves the instance as the layer. on: the layer there it goes on
    (a stack's level below)."""
    import time

    from ..client import Client, DaemonError
    from ..cli.clientcmds import wait_lease
    from ..sharing.remotevm import RemoteVM, load, prefix
    c = Client(layout).ensure()
    at = prefix(g.node)

    def exists() -> bool:
        try:
            c.request("GET", f"{at}/layers/{g.name}/{key}?touch=1")
            return True
        except DaemonError as e:
            if e.status == 404:
                return False
            ui.die(e.args[0])

    if exists() and not force:
        return key
    with c.hold([f"{at}/layers/{g.name}/{key}/hold?lease=0" + (f"&on={on}" if on else "")],
                getattr(project, "label", "") or f"{project.name} prepare"):
        if exists():
            if not force:
                ui.log(f"{g.node}/{g.name}: {key} was built meanwhile")
                return key
            try:
                c.request("DELETE", f"{at}/layers/{g.name}/{key}")
            except DaemonError as e:
                ui.die(f"{key} on {g.node}: {e.args[0]}")
        base = g.base() or {}
        work, names = _work(project, g)
        under = f"the {on} layer" if on else f"the {base.get('kind')} layer of {base.get('image')}"
        ui.log(f"{g.node}/{g.name}: building {project.name}'s layer {key} on {under} (in a leased instance there)")
        t0 = time.time()
        try:
            lease = c.request("POST", f"{at}/leases", {"target": f"qemu:{g.name}", "layer": on})
        except DaemonError as e:
            ui.die(e.args[0])
        ref = f"{g.node}/{lease['ref']}"
        saved = False
        try:
            if wait_lease(c, lease, at):
                ui.die(f"{ref} did not start")
            vm = RemoteVM(load(ref, layout, c), layout, c)
            if not vm.wait_ssh(900 if g.windows else 300):
                ui.die(f"{ref}: no SSH after boot")
            try:
                work(vm)
            except layers.BuildError as e:
                ui.die(f"building the project layer failed: {e}")
            meta = {"project": project.name, "packages": names or [], "script": section(project, g).get("script"),
                    "hash": key.rsplit("-", 1)[-1], "minutes": round((time.time() - t0) / 60, 1), **_tools(project)}
            meta |= _installed(project, g, vm)
            try:
                job = c.request("POST", f"{at}/instances/{g.name}/{lease['instance']}/save-layer",
                                {"key": key, "meta": meta})
            except DaemonError as e:
                ui.die(e.args[0])
            if c.follow(job, at) != 0:
                ui.die(f"{g.node} could not save {ref} as {key} (the job's output is above)")
            saved = True
        finally:
            if not saved:
                try:
                    c.request("DELETE", f"{at}/leases/{lease['id']}")
                except (OSError, DaemonError):
                    ui.warn(f"could not release {lease['id']} on {g.node}")
        ui.log(f"{g.node}/{g.name}: layer {key} built in {(time.time() - t0) / 60:.1f} min")
    return key


def packages_for(sec: dict, g: Guest) -> list[str] | None:
    """The packages for g: by its catalog entry if listed, else by its package family."""
    pkgs = sec.get("packages", {})
    for k in (g["GUEST_CATALOG"], g["GUEST_FAMILY"]):
        if k and k in pkgs:
            return list(pkgs[k])
    return None


def _linux(vm, stage: Path, sec: dict, family: str, pkgs: list[str], tools: bool = False, project_name: str = "") -> None:
    if not vm.rsync("-a", "--delete", f"{stage}/", f"tester@127.0.0.1:{STAGE_LINUX}/"):
        raise layers.BuildError("could not copy the prepare files in")
    pins = [p for p in pkgs if "=" in p]
    if pins:
        # Packages at a version: pins.sh picks each one's, then checks it.
        if family == "pacman":
            raise layers.BuildError(f"{', '.join(pins)}: Arch's pacman has only today's packages")
        from .. import toolsets
        if not vm.rsync(str(toolsets.SCRIPTS / "pins.sh"), f"tester@127.0.0.1:{STAGE_LINUX}/.pins.sh"):
            raise layers.BuildError("could not copy pins.sh in")
    if pkgs:
        ui.log(f"installing {len(pkgs)} packages ({family})")
        progress.report(15, f"{'environment' if tools else 'project layer'}: installing {len(pkgs)} packages", force=True)
        q = " ".join(shlex.quote(p) for p in pkgs if p not in pins)
        qp = " ".join(shlex.quote(p) for p in pins)
        pick, after = "", ""
        if pins:
            pick = f"P=$(sh {STAGE_LINUX}/.pins.sh {family} {qp}) && "
            q += " $P"
            after = f" && sh {STAGE_LINUX}/.pins.sh check {family} {qp}"
        cmd = {"apt": f"export DEBIAN_FRONTEND=noninteractive; apt-get update && "
                      f"{pick}apt-get install -y -o Acquire::Retries=5 {q}{after}",
               "dnf": f"{pick}dnf -y install --setopt=retries=5 {q}{after}",
               "zypper": f"zypper -n refresh && {pick}zypper -n install --no-recommends {q}{after}" if pins
                         else f"zypper -n install --no-recommends {q}",
               # -u: Arch has no partial upgrades.
               "pacman": f"pacman -Syu --noconfirm --needed {q}"}.get(family)
        if not cmd:
            raise layers.BuildError(f"no package installer for family {family}")
        if busy.ssh(vm, f"sudo sh -c {shlex.quote(cmd)}", "installing the packages") != 0:
            raise layers.BuildError("installing the packages failed (the output is above)")
        # Verified as installed: a successful dnf run doesn't guarantee that every package is present.
        # rpm -q --whatprovides takes package names and what packages provide alike.
        names = " ".join(shlex.quote(p.split("=")[0]) for p in pkgs)
        if family == "dnf" and vm.ssh(f"rpm -q --whatprovides {names} >/dev/null", quiet=True).returncode != 0:
            missing = vm.ssh_out(f'for p in {names}; do rpm -q --whatprovides "$p" >/dev/null 2>&1 || echo "$p"; done')
            raise layers.BuildError(f"dnf succeeded but these aren't installed: {missing.split() or '(some)'}")
    if sec.get("script"):
        ui.log(f"running {sec['script']} (as root)")
        progress.report(55, "installing tools" if tools else f"project layer: running {sec['script']}", force=True)
        script = f"{STAGE_LINUX}/{sec['script']}"
        # PATH: sudo on Enterprise Linux leaves /usr/local/bin (wjtest's helpers) out.
        env = (f"WJTEST_FAMILY={family} WJTEST_USER=tester WJTEST_HOME_DIR=/home/tester "
               "PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin")
        if busy.ssh(vm, f"cd {STAGE_LINUX} && sudo env {env} sh {shlex.quote(script)}", sec["script"]) != 0:
            raise layers.BuildError(f"{sec['script']} failed (its output is above)")
    if hooks(sec):
        ui.log(f"installing {len(hooks(sec))} session hook(s)")
        cmd = "sudo install -d /etc/wjtest/session.d" + "".join(
            f" && sudo install -m 0644 {shlex.quote(f'{STAGE_LINUX}/{h}')} "
            f"{shlex.quote('/etc/wjtest/session.d/' + hook_name(project_name, h, '.sh'))}" for h in hooks(sec))
        if vm.ssh(cmd).returncode != 0:
            raise layers.BuildError("installing the session hooks failed (the output is above)")
    layers.finish_linux(vm)


MAC_SESSION = "/Library/Application Support/wjtest"
SSH_CLIENTS = ("/usr/libexec/sshd-keygen-wrapper", "/usr/libexec/sshd-session")


def _macos(vm, stage: Path, sec: dict, tools: bool = False, project_name: str = "") -> None:
    """[prepare.macos]: its files in, its script run as root (with wjtest's Python on PATH),
    then its privacy permissions (tcc, recipes/macos/tcc-grant.sh) and its session hooks: in
    /Library/Application Support/wjtest/session.d, run at each login of the test user by the
    LaunchAgent com.wjtest.session (recipes/macos/wjtest-session.sh). A lease's VM boots this
    layer, or resumes a saved state of a boot of it: either way after that login."""
    from .. import RECIPES
    grants = tcc(sec)
    if grants or hooks(sec):
        for f in ("tcc-grant.sh", "wjtest-session.sh", "com.wjtest.session.plist"):
            shutil.copy2(RECIPES / "macos" / f, stage / f".wjtest-{f}")
    if not vm.rsync("-a", "--delete", f"{stage}/", f"tester@127.0.0.1:{STAGE_LINUX}/"):
        raise layers.BuildError("could not copy the prepare files in")
    if sec.get("script"):
        ui.log(f"running {sec['script']} (as root)")
        progress.report(30, "installing tools" if tools else f"project layer: running {sec['script']}", force=True)
        env = ("WJTEST_USER=tester WJTEST_HOME_DIR=/Users/tester "
               "PATH=/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin")
        if busy.ssh(vm, f"cd {STAGE_LINUX} && sudo env {env} sh {shlex.quote(sec['script'])}", sec["script"]) != 0:
            raise layers.BuildError(f"{sec['script']} failed (its output is above)")
    if grants:
        ui.log(f"granting {len(grants)} privacy permission(s) ([prepare.macos] tcc)")
        args = " ".join(shlex.quote(x) for g in grants for x in g)
        if vm.ssh(f"cd {STAGE_LINUX} && sudo sh .wjtest-tcc-grant.sh {args}").returncode != 0:
            raise layers.BuildError("granting the privacy permissions failed (the output is above)")
    if hooks(sec):
        ui.log(f"installing {len(hooks(sec))} session hook(s)")
        d = shlex.quote(MAC_SESSION)
        cmd = (f"cd {STAGE_LINUX} && sudo install -d {d}/session.d && "
               f"sudo install -m 0755 .wjtest-wjtest-session.sh {d}/session.sh && "
               "sudo install -m 0644 .wjtest-com.wjtest.session.plist /Library/LaunchAgents/com.wjtest.session.plist"
               + "".join(f" && sudo install -m 0755 {shlex.quote(h)} "
                         f"{shlex.quote(MAC_SESSION + '/session.d/' + hook_name(project_name, h, '.sh'))}"
                         for h in hooks(sec)))
        if vm.ssh(cmd).returncode != 0:
            raise layers.BuildError("installing the session hooks failed (the output is above)")


def _windows(vm, stage: Path, sec: dict, tools: bool = False, project_name: str = "") -> None:
    vm.ssh(f'Remove-Item -Recurse -Force "{STAGE_WINDOWS}" -ErrorAction SilentlyContinue; '
           f'New-Item -ItemType Directory -Force "{STAGE_WINDOWS}" | Out-Null')
    if any(stage.iterdir()) and not vm.scp("-r", *[str(p) for p in stage.iterdir()], f"tester@127.0.0.1:{STAGE_WINDOWS}/"):
        raise layers.BuildError("could not copy the prepare files in")
    if sec.get("script"):
        ui.log(f"running {sec['script']}")
        progress.report(30, "installing tools" if tools else f"project layer: running {sec['script']}", force=True)
        script = STAGE_WINDOWS + "/" + sec["script"]
        cmd = (f'Set-Location "{STAGE_WINDOWS}"; & powershell -NoProfile -ExecutionPolicy Bypass '
               f'-File "{script}"; exit $LASTEXITCODE')
        rc = busy.ssh(vm, cmd, sec["script"])
        for _ in range(sec.get("restarts", 0)):
            if rc != RESTART_RC:
                break
            _restart_windows(vm, tools=tools)
            rc = busy.ssh(vm, cmd, sec["script"])
        if rc != 0:
            raise layers.BuildError(f"{sec['script']} failed (its output is above)")
    if hooks(sec):
        ui.log(f"installing {len(hooks(sec))} session hook(s)")
        cmd = "New-Item -ItemType Directory -Force 'C:\\wjtest\\session.d' | Out-Null" + "".join(
            f"; Copy-Item -Force '{STAGE_WINDOWS}/{h}' 'C:\\wjtest\\session.d\\{hook_name(project_name, h, '.ps1')}'"
            for h in hooks(sec))
        if vm.ssh(cmd).returncode != 0:
            raise layers.BuildError("installing the session hooks failed (the output is above)")
    vm.ssh(f'Remove-Item -Recurse -Force "{STAGE_WINDOWS}" -ErrorAction SilentlyContinue', quiet=True)


def _restart_windows(vm, seconds: int = 900, tools: bool = False) -> None:
    """Restarts Windows and waits until it answers on SSH again: after the restart, not before it."""
    import time
    ask = "(Get-CimInstance Win32_OperatingSystem).LastBootUpTime.ToFileTimeUtc()"
    before = vm.ssh_out(ask)
    ui.log("an installer needs a restart: restarting the VM")
    progress.report(None, ("environment" if tools else "project layer") + ": restarting the VM", force=True)
    if not before or vm.ssh("shutdown.exe /r /f /t 0", quiet=True).returncode not in (0, 255):
        raise layers.BuildError("could not restart the VM")
    end = time.time() + seconds
    while (left := end - time.time()) > 0:
        time.sleep(5)
        # Still going down, it may answer: only a later start counts.
        if not vm.wait_ssh(int(left) + 1, "restarting"):
            break
        now = vm.ssh_out(ask)
        if now.isdigit() and now != before:
            return
    raise layers.BuildError("the VM did not come back after a restart")


def check_instance(project: Project, g: Guest) -> None:
    """Warns when an instance was made before the project's [prepare] changed (deploy)."""
    have = g.instance_meta().get("layer")
    # On an environment's layer, or the project's own on one: what it wants there.
    on = ""
    lay = None if hasattr(g, "node") or not have else layers.layer_at(g.layout, g.name, have)
    if lay and lay.kind == "project":
        par = lay.meta.get("parent") or {}
        on = lay.key if lay.meta.get("tools") else par.get("key", "") if par.get("kind") not in ("base", "setup") else ""
    want = key_for(project, g, on)
    if not want:
        return
    if have != want:
        what = f"the {have} layer" if have else "an unrecorded layer"
        ui.warn(f"{g.ref} was made from {what}, not {project.name}'s current {want} "
                f"([prepare] or the image changed). Lease a new instance (or wjtest vm reset {g.ref}) "
                "to start on it; this deploy goes on as it is.")
