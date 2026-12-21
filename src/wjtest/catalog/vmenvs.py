"""Environments and named layers on VMs: the tools layer of a request on a
Linux, Windows or macOS machine (the last two as VM layers), and the names that mean one.

    qt-dev@vm:debian-13       [envs.qt-dev] (the project's, else this computer's) on a machine
    qt-dev@vm:lab1/debian-13  or on a machine of another computer
    qt-dev@debian-13          taken too, where no Docker target has the machine's name
    mybuild                   an alias: env:<env>@vm:<machine>, or layer:<machine>/<layer>
    <any of them>/<instance>  a VM of that name on it (wjtest vm up)

A tools layer is a project layer (prepare.py) of a project made up for it: its packages, and a
script that runs the toolsets' installers and checks. Its key is `tools-<request>-<hash>`: the
hash is of all of that and the layer below, so the same request on the same image is one layer,
and building, locking, other computers and clean-up are the project layers' own."""

from __future__ import annotations

import contextlib
import hashlib
import json
import re
import shlex
import shutil
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from . import aliases
from .. import config
from ..containers import envs
from . import guests, layers, machines
from ..sharing import nodes
from .. import toolsets, ui, util
from ..project import Project

KEY_RE = re.compile(r"^tools-[0-9a-f]{8}-[0-9a-f]{12}$")
FAMILIES = ("apt", "dnf", "zypper", "pacman")
ARCHES = {"x86_64": "amd64", "aarch64": "arm64"}
UNUSED_DAYS = 30           # a tools layer no name means, unused this long: gc's ([host] unused_tools_days)


def unused_days() -> float:
    """[host] unused_tools_days; 0: never."""
    try:
        return float(config.settings("host").get("unused_tools_days", UNUSED_DAYS))
    except (TypeError, ValueError):
        return UNUSED_DAYS


@dataclass
class Named:
    """A name that means a layer of a machine."""
    named: str
    machine: str
    node: str = ""
    instance: str = ""                  # vm up's <name>/<instance>
    env: str = ""
    request: dict | None = None         # a tools layer's, built when missing
    layer: str = ""                     # a layer there is, by its key
    project: str = ""                   # the project whose wjtest.toml defines env ("": config.toml)
    levels: list[dict] = field(default_factory=list)   # a combined one's (envs.levels_of), bottom first

    @property
    def below(self) -> list[dict]:
        """The requests of the levels under its own (a stack)."""
        return [lv["request"] for lv in self.levels[:-1]]

    @property
    def ref(self) -> str:
        return (f"{self.node}/" if self.node else "") + self.machine

    @property
    def label(self) -> str:
        return f"{self.env}@{self.ref}" if self.env else f"{self.ref} on {self.layer}"


def is_docker(name: str) -> bool:
    from ..providers.container import TARGETS
    return aliases.resolve(name, "docker") in TARGETS


def is_machine(name: str) -> bool:
    return name not in aliases.layer_aliases() and aliases.resolve(name, "vm") in machines.names()


def on_vm(target: str, layout: config.Layout, *, vm: bool = False) -> bool:
    """Whether the target an environment is put on is a machine: vm:, a machine of another
    computer, or a machine's name. vm: the command only takes machines, so one that's both is."""
    if target.startswith("vm:") or nodes.split(target, layout)[0]:
        return True
    target = target.partition("/")[0]
    return is_machine(target) and (vm or not is_docker(target))


def alias_on_vm(value: str, layout: config.Layout) -> bool:
    """Whether an alias's value names a VM's layer."""
    if value.startswith("env:"):
        return on_vm(value.removeprefix("env:").rpartition("@")[2], layout)
    return value.startswith("layer:") and "/" in value


def parse(spec: str, layout: config.Layout, project=None, *, vm: bool = True) -> Named | None:
    """What a name means on a VM; None when it's an ordinary machine or instance (or Docker's).
    vm: from a command that only takes machines."""
    spec = spec.removeprefix("vm:")
    first, sep, rest = spec.partition("/")
    value = aliases.layer_aliases().get(first) if "@" not in first else None
    if value:
        if not alias_on_vm(value, layout):
            return None
        if value.startswith("layer:"):
            machine, _, key = value.removeprefix("layer:").partition("/")
            return Named(spec, machine, instance=rest if sep else "", layer=key)
        out = parse(value.removeprefix("env:"), layout, project)
        if out:
            out.named, out.instance = spec, rest if sep else ""
        return out
    env, at, target = spec.rpartition("@")          # the last @ starts the place: env may be a stack
    if not at or "/" in env or not on_vm(target, layout, vm=vm):
        return None
    node, local = nodes.split(target.removeprefix("vm:"), layout)
    machine, inst = guests.split_ref(local)
    if not node:
        machine = aliases.resolve(machine, "vm")
    over = aliases.layer_aliases().get(env, "")
    if over.startswith("layer:") and "/" in over and not node:
        m, _, key = over.removeprefix("layer:").partition("/")
        if m == machine:                  # an alias of the environment's name stands in for it here
            return Named(spec, machine, instance=inst if "/" in local else "", layer=key)
    try:
        levels = envs.levels_of(env, None, project)
    except ValueError as ex:
        ui.die(f"{spec}: {ex}")
    mine = bool(project) and env in envs.project_envs(project)
    return Named(spec, machine, node or "", inst if "/" in local else "", env, levels[-1]["request"],
                 project=project.name if mine else "", levels=levels)


# ---- its layer -------------------------------------------------------------------------------

def family_of(g: guests.Guest) -> str:
    """Which of a toolset's ways goes on a machine: its package family, or windows, macos."""
    return "windows" if g.windows else "macos" if g.macos else g["GUEST_FAMILY"]


def family_at(target: str) -> str:
    """family_of() the place an environment is put on; "" when it isn't known here."""
    if not target.startswith("vm:") or "/" in target:
        if target.startswith("vm:"):
            return ""
        from ..providers import container as cp
        return str((cp.blueprint(target).manifest.get("system") or {}).get("family", ""))
    with contextlib.suppress(ui.Fatal):
        return family_of(guests.load(target.removeprefix("vm:"), config.Layout()))
    return ""


def msys2_packages(g: guests.Guest, req: dict) -> list[str]:
    """An environment's own packages on Windows: MSYS2's, by a {msys2: [...]} list. A list for named
    Linux families doesn't concern Windows; one for every system does, unless it has MSYS2's beside it."""
    given = req.get("packages") or []
    table = given if isinstance(given, dict) else {"all": given}
    mine = list(table.get("msys2") or [])
    if table.get("windows") or (not mine and (table.get("all") or table.get("*"))):
        ui.die(f"{g.name}: Windows has no package manager of its own. List packages by where they're from: "
               "{ msys2 = [...] } for Windows (with the msys2 tool), or a Linux family's name (apt, dnf)")
    if mine and "msys2" not in (req.get("toolsets") or []):
        ui.die(f"{g.name}: MSYS2 packages need the msys2 tool in the environment (in a stack: in the same level, "
               "which installs them)")
    return mine


def mac_packages(g: guests.Guest, req: dict) -> dict:
    """An environment's own packages on macOS: Homebrew's, by a {macos: [...]} list, with the
    homebrew tool. Lists for named Linux families and for MSYS2 don't concern it; one for every
    system does, unless it has macOS's beside it."""
    given = req.get("packages") or []
    table = given if isinstance(given, dict) else {"all": given}
    mine = list(table.get("macos") or [])
    if not mine and (table.get("all") or table.get("*")):
        ui.die(f"{g.name}: list packages by where they're from: {{ macos = [...] }} for Homebrew on macOS, "
               "or a Linux family's name (apt, dnf)")
    if mine and "homebrew" not in (req.get("toolsets") or []):
        ui.die(f"{g.name}: macOS packages need the homebrew tool in the environment (in a stack: in the same level, "
               "which installs them)")
    return {"macos": mine}


def plan_for(g: guests.Guest, req: dict, have: list[str] | tuple = ()) -> tuple[dict, toolsets.Plan]:
    """(the spec, the toolsets' plan) of a request on a machine; ui.die() says why it can't be.
    have: the toolsets of the layers below it (a stack): planned as there."""
    family = family_of(g)
    if g.physical:
        ui.die(f"{g.name}: environments go on VMs, not physical machines")
    if g.macos:
        req = {**req, "packages": mac_packages(g, req)}
    elif g.windows:
        req = {**req, "packages": {"windows": msys2_packages(g, req)}}
    elif family not in FAMILIES:
        ui.die(f"{g.name}: no tool list for its package family ({family or 'unknown'}); there is for {', '.join(FAMILIES)}")
    arch = ARCHES.get(g.arch, g.arch)
    try:
        sp = envs.spec(req, family, g["GUEST_CATALOG"], arch, have)
        tp = toolsets.plan(envs.with_pins(sp), family, g["GUEST_CATALOG"], arch, have=sp.get("have", ()))
        if (g.windows or g.macos) and sp["other"]:
            tool = "msys2" if g.windows else "homebrew"
            tp.own_packages = list(sp["other"])
            for st in tp.steps:
                if st.id == tool:
                    st.env["PACKAGES"] = " ".join(sp["other"])
            if g.windows and not any(st.id == tool for st in tp.steps):
                # Its packages go in with MSYS2's own step (msys2.ps1): not in a level above it.
                raise ValueError("MSYS2 packages go in the level that installs MSYS2 (here a level below has it): "
                                 "list them there")
        return sp, tp
    except ValueError as e:
        ui.die(f"{g.name}: {e}")


def script(tp: toolsets.Plan) -> str:
    """What's run as root in the machine after the packages: each installer, then what the tools
    add (PATH, variables, profile lines) for every way in (SSH commands and desktop sessions
    read /etc/environment; login shells /etc/profile.d), then each tool's check, as the user."""
    q = shlex.quote
    out = ["set -eu", "umask 022"]
    for st in tp.steps:
        given = " ".join(f"{k}={q(v)}" for k, v in st.env.items())
        files = " ".join(f"toolsets/{x}" for x in ("lib.sh", st.script, st.env.get("MAKE", "")) if x)
        out += ["d=$(mktemp -d)", f"cp {files} \"$d\"",
                f"(cd \"$d\" && env {given} sh ./{st.script})", "rm -rf \"$d\""]
    path = ":".join(tp.path)
    if path:
        out += ["touch /etc/environment",
                "have=$(sed -n 's/^PATH=//p' /etc/environment | tail -n 1 | tr -d '\"')",
                "have=${have:-/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin:/usr/local/games:/usr/games}",
                "sed -i '/^PATH=/d' /etc/environment",
                f"printf 'PATH=\"%s:%s\"\\n' {q(path)} \"$have\" >> /etc/environment"]
    for k, v in tp.env.items():
        out += ["touch /etc/environment", f"printf '%s=\"%s\"\\n' {q(k)} {q(v)} >> /etc/environment"]
    lines = ([f'export PATH="{path}:$PATH"'] if path else []) + [f"export {k}={q(v)}" for k, v in tp.env.items()] \
        + list(tp.profile.values())
    if lines:
        # Added to what the layers below wrote there, not in its place: theirs still count.
        out += ["touch /etc/profile.d/wjtest-tools.sh", "chmod 644 /etc/profile.d/wjtest-tools.sh"]
        out += [_add_line("/etc/profile.d/wjtest-tools.sh", x) for x in lines]
    for tid, cmd in tp.checks:
        sh = "[ ! -r /etc/profile.d/wjtest-tools.sh ] || . /etc/profile.d/wjtest-tools.sh; " + cmd
        out.append(f"su \"$WJTEST_USER\" -s /bin/sh -c {q(sh)} >/dev/null 2>&1 || "
                   f"{{ echo {q(f'wjtest: toolset {tid}: its check failed: {cmd}')} >&2; exit 1; }}")
    out += _device_probes(tp)
    return "\n".join(out) + "\n"


def _device_probes(tp: toolsets.Plan) -> list[str]:
    """Each device toolset's driver's check, as the user, kept in the layer (drivers.PROBED/<id>:
    ok, or why its devices can't run). One that fails doesn't fail the build: its devices are
    refused, saying why."""
    from ..mobile import drivers
    q = shlex.quote
    out = []
    for tid in tp.ids:
        try:
            d = drivers.definition(tid)
        except drivers.DefinitionError:
            continue
        if not d:
            continue
        sh = "[ ! -r /etc/profile.d/wjtest-tools.sh ] || . /etc/profile.d/wjtest-tools.sh; " + drivers.probe_script(d)
        f = f"{drivers.PROBED}/{tid}"
        out += [f"mkdir -p {drivers.PROBED}",
                f"su \"$WJTEST_USER\" -s /bin/sh -c {q(sh)} >{q(f)} 2>&1 || "
                f"echo {q(f'wjtest: toolset {tid}: its devices can not run here: ')}\"$(cat {q(f)})\" >&2",
                f"chmod 644 {q(f)}"]
    return out


def _add_line(f: str, line: str) -> str:
    """A shell command adding a line to a file unless it has it already."""
    q = shlex.quote
    return f"grep -qxF -- {q(line)} {f} || printf '%s\\n' {q(line)} >> {f}"


_ps = util.ps_quote          # a PowerShell string in single quotes


def vcpkg_manifest(v: dict) -> dict:
    """An environment's vcpkg libraries as a vcpkg.json: the project's own manifest, or one made of
    a baseline and packages (each at a version: an override)."""
    from . import toolversions
    from .. import versions
    if "manifest" in v:
        return dict(v["manifest"])
    deps, over = [], []
    for x in v["packages"]:
        name, spec = versions.split(x)
        deps.append(name)
        if spec:
            got = toolversions.vcpkg_version(name, spec)
            base, _, rev = got.partition("#")
            over.append({"name": name, "version": base, **({"port-version": int(rev)} if rev and rev != "0" else {})})
    return {"dependencies": deps, "builtin-baseline": v["baseline"], **({"overrides": over} if over else {})}


def script_windows(tp: toolsets.Plan, vcpkg: dict | None = None) -> str:
    """script() for Windows: run by PowerShell 5.1 as tester, elevated, in the directory that has
    toolsets/. The machine's PATH and variables are in the registry, so every later session has
    them; each check runs with what the registry says, not with what this session had.

    An installer that may ask for a restart: the script then ends with RESTART_RC, and is run again
    after it, going on after the installers it's done with (prepare._windows)."""
    from .prepare import RESTART_RC
    again = any(st.restart for st in tp.steps)
    out = ["$ErrorActionPreference = 'Stop'", "$ProgressPreference = 'SilentlyContinue'",
           "$here = Split-Path -Parent $MyInvocation.MyCommand.Path",
           "New-Item -ItemType Directory -Force 'C:\\tools' | Out-Null",
           "try { Add-MpPreference -ExclusionPath 'C:\\tools' } catch { Write-Warning \"Defender exclusion: $_\" }"]
    for st in tp.steps:
        if again:
            out += [f"if (-not (Test-Path (Join-Path $here 'done-{st.id}'))) {{"]
        out += [f"$env:{k} = {_ps(v)}" for k, v in st.env.items()]
        out += ["$d = Join-Path $here ('work-' + $env:ID)", "New-Item -ItemType Directory -Force $d | Out-Null",
                "Set-Location $d", f"& (Join-Path $here 'toolsets\\{st.script}')",
                "Set-Location $here",
                # Its installer can stay locked for a while after it ran (Defender scanning it):
                # tried again, and left with a warning, a work folder being no harm.
                "for ($i = 0; (Test-Path $d) -and $i -lt 15; $i++) { Remove-Item -Recurse -Force $d -ErrorAction SilentlyContinue; if (Test-Path $d) { Start-Sleep 2 } }",
                "if (Test-Path $d) { Write-Warning \"wjtest: left $d (a file in it is in use)\" }"]
        # An empty one was never there: PowerShell takes setting it to nothing as removing it.
        out += [f"Remove-Item Env:{k}" for k, v in st.env.items() if v]
        if again:
            out += [f"New-Item -ItemType File -Force (Join-Path $here 'done-{st.id}') | Out-Null"]
        if st.restart:
            out += ["$r = Join-Path $here 'toolsets\\restart'", f"if (Test-Path $r) {{ Remove-Item $r; exit {RESTART_RC} }}"]
        if again:
            out += ["}"]
    if tp.path:
        # Read and written as the registry has it: its %SystemRoot% stays a variable.
        out += ["$k = [Microsoft.Win32.Registry]::LocalMachine.OpenSubKey('SYSTEM\\CurrentControlSet\\Control\\Session Manager\\Environment', $true)",
                "$have = @(([string]$k.GetValue('Path', '', 'DoNotExpandEnvironmentNames')).Split(';') | Where-Object { $_ })",
                f"$add = @({', '.join(_ps(x) for x in tp.path)})",
                "$k.SetValue('Path', ((@($add) + @($have | Where-Object { $add -notcontains $_ })) -join ';'), 'ExpandString')",
                "$k.Close()"]
    out += [f"[Environment]::SetEnvironmentVariable({_ps(k)}, {_ps(v)}, 'Machine')" for k, v in tp.env.items()]
    if tp.path or tp.env:
        out += ["foreach ($e in [Environment]::GetEnvironmentVariables('Machine').GetEnumerator()) {",
                "  if ($e.Key -notin 'Path', 'USERNAME', 'TEMP', 'TMP', 'PSModulePath') { Set-Item ('Env:' + $e.Key) $e.Value } }",
                "$env:Path = [Environment]::GetEnvironmentVariable('Path', 'Machine') + ';' + [Environment]::GetEnvironmentVariable('Path', 'User')"]
    for tid, cmd in tp.checks:
        out += [f"cmd.exe /d /c {_ps(cmd)}",
                f"if ($LASTEXITCODE -ne 0) {{ Write-Host {_ps(f'wjtest: toolset {tid}: its check failed: {cmd}')}; exit 1 }}"]
    if vcpkg:
        # The environment's vcpkg libraries, built into vcpkg's cache in the
        # layer: a project's build with the same manifest takes them from there. vcpkg finds the
        # compiler itself, as it will in that build; over SSH, where it can't look, it's told where.
        # This layer's toolsets or a layer's below it (an environment on qt6-msvc, say).
        msvc = next((t for t in ("msvc2022", "msvc2026") if tp.has(t)), None)
        if not msvc or not tp.has("vcpkg"):
            raise ValueError("vcpkg libraries need the vcpkg tool and msvc2022 or msvc2026 in the environment "
                             "(its own toolsets or its base's)")
        folder = {"msvc2022": "2022", "msvc2026": "18"}[msvc]
        man = vcpkg_manifest(vcpkg)
        manifest = json.dumps(man, indent=1, sort_keys=True)
        base = man["builtin-baseline"]
        # vcpkg reads a library's versions from its own copy: the copy goes to the manifest's baseline
        # (fetched if it's newer), with the vcpkg program that copy asks for. The project's builds use
        # it too, so they and this build ask for the same.
        out += [f"Write-Host 'wjtest: vcpkg: its copy at the baseline {base[:10]}'",
                "$g = if (Test-Path 'C:\\tools\\git\\cmd\\git.exe') { 'C:\\tools\\git\\cmd\\git.exe' } else { 'git' }",
                f"& $g -C 'C:\\tools\\vcpkg' cat-file -e '{base}^{{commit}}' 2>$null",
                f"if ($LASTEXITCODE -ne 0) {{ & $g -C 'C:\\tools\\vcpkg' fetch -q origin '{base}' }}",
                f"& $g -C 'C:\\tools\\vcpkg' -c advice.detachedHead=false checkout -q '{base}'",
                f"if ($LASTEXITCODE -ne 0 -or (& $g -C 'C:\\tools\\vcpkg' rev-parse HEAD) -ne '{base}') "
                "{ Write-Host 'wjtest: vcpkg: its baseline could not be checked out'; exit 1 }",
                "& 'C:\\tools\\vcpkg\\bootstrap-vcpkg.bat' -disableMetrics | Out-Null",
                "if ($LASTEXITCODE -ne 0) { Write-Host 'wjtest: vcpkg: bootstrap-vcpkg failed'; exit 1 }"]
        out += ["Write-Host 'wjtest: vcpkg: building the environment''s libraries (ANGLE takes about 10 minutes)'",
                "$m = Join-Path $here 'vcpkg-libs'", "New-Item -ItemType Directory -Force $m | Out-Null",
                f"Set-Content -Encoding ASCII (Join-Path $m 'vcpkg.json') {_ps(manifest)}",
                f"$env:VCPKG_VISUAL_STUDIO_PATH = \"${{env:ProgramFiles(x86)}}\\Microsoft Visual Studio\\{folder}\\BuildTools\"",
                "& 'C:\\tools\\vcpkg\\vcpkg.exe' install --triplet x64-windows \"--x-manifest-root=$m\" \"--x-install-root=$m\\installed\"",
                "if ($LASTEXITCODE -ne 0) { Write-Host 'wjtest: vcpkg: building the libraries failed'; exit 1 }",
                # Every library it installed (what was asked for and what they needed), "name version"
                # each, for the layer's record (prepare._installed): vcpkg names each one's file list
                # <name>_<version>_<triplet>.list, and a name has no _.
                "Get-ChildItem (Join-Path $m 'installed\\vcpkg\\info') -Filter *.list | ForEach-Object { "
                "$b = $_.BaseName; $i = $b.IndexOf('_'); $j = $b.LastIndexOf('_'); "
                "if ($i -gt 0 -and $j -gt $i) { $b.Substring(0, $i) + ' ' + $b.Substring($i + 1, $j - $i - 1) } } | "
                "Sort-Object -Unique | Set-Content -Encoding ASCII 'C:\\wjtest-vcpkg.txt'",
                "Remove-Item -Recurse -Force $m",
                "Remove-Item Env:VCPKG_VISUAL_STUDIO_PATH",
                # What it built, for the layer's record: vcpkg's own list of the cache's packages.
                "Get-ChildItem 'C:\\tools\\vcpkg-cache' -Recurse -Filter *.zip | Measure-Object | "
                "ForEach-Object { Write-Host \"wjtest: vcpkg: $($_.Count) libraries in the cache\" }"]
    return "\n".join(out) + "\nexit 0\n"


def _mac_login_task(tp: toolsets.Plan) -> str:
    """The login task that gives the desktop's programs the PATH and variables: they read no
    shell's files."""
    import plistlib
    # Every layer's, from the files each adds to (script_macos): the task is the same for all.
    cmd = ('export PATH=/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin; . /etc/wjtest-tools.sh; '
           '/bin/launchctl setenv PATH "$PATH"; '
           'while read -r k; do [ -n "$k" ] && eval "/bin/launchctl setenv $k \\"\\${$k}\\""; done < /etc/wjtest-tools-vars')
    return plistlib.dumps({"Label": "dev.wjtest.tools", "RunAtLoad": True,
                           "ProgramArguments": ["/bin/sh", "-c", cmd]}).decode()


def script_macos(tp: toolsets.Plan) -> str:
    """script() for macOS, run as root: each installer; then PATH and variables for SSH commands
    and terminals (/etc/zshenv), login shells, which put macOS's own folders first otherwise
    (/etc/zprofile, and /etc/profile for bash), and the desktop's programs (a login task); then
    each check in fresh sessions of the user's, not a login's and a login's."""
    q = shlex.quote
    out = ["set -eu", "umask 022", "export PATH=/usr/bin:/bin:/usr/sbin:/sbin"]
    if tp.own_packages and tp.has("homebrew") and not any(st.id == "homebrew" for st in tp.steps):
        # Homebrew from a layer below: the environment's packages with it, before the installers.
        brew = 'sudo -H -u "$WJTEST_USER" env HOMEBREW_NO_ANALYTICS=1 HOMEBREW_NO_ENV_HINTS=1 /opt/homebrew/bin/brew'
        out += [f"{brew} install --quiet {' '.join(q(p) for p in tp.own_packages)}"]
    for st in tp.steps:
        given = " ".join(f"{k}={q(v)}" for k, v in st.env.items())
        out += ["d=$(mktemp -d)", f"cp toolsets/mac-lib.sh toolsets/{st.script} \"$d\"",
                f"(cd \"$d\" && env {given} sh ./{st.script})", "rm -rf \"$d\""]
        if st.id == "homebrew":
            # As the user Homebrew belongs to; what it got is kept for the layer's record.
            brew = 'sudo -H -u "$WJTEST_USER" env HOMEBREW_NO_ANALYTICS=1 HOMEBREW_NO_ENV_HINTS=1 /opt/homebrew/bin/brew'
            out += [] if not st.env.get("PACKAGES") else [f"{brew} install --quiet {' '.join(q(p) for p in st.env['PACKAGES'].split())}"]
    if tp.has("homebrew"):
        # After every installer: vcpkg's adds one of Homebrew's too. Homebrew from a layer below
        # included: this layer's list is what the image has now.
        brew = 'sudo -H -u "$WJTEST_USER" env HOMEBREW_NO_ANALYTICS=1 /opt/homebrew/bin/brew'
        out += [f"{brew} list --versions | sed 's/^/brew /' > /opt/wjtest-brew.txt"]
    path = ":".join(tp.path)
    var = [f"export {k}={q(v)}" for k, v in tp.env.items()]
    if path or var:
        # Not again in a shell inside one that has it: a virtual environment's PATH goes first there.
        each = ([f'case ":$PATH:" in *":{path}:"*) ;; *) export PATH="{path}:$PATH" ;; esac'] if path else []) + var
        login = ([f'case "$PATH" in "{path}:"*) ;; *) export PATH="{path}:$PATH" ;; esac'] if path else []) + var
        # Each file gets this layer's lines added to the layers' below (a layer on another one,
        # Homebrew's on c-cmake's: CMake stays on PATH), and the variables' names a list the
        # login task reads.
        for name, lines, files in (("wjtest-tools.sh", each, ["/etc/zshenv"]),
                                   ("wjtest-tools-login.sh", login, ["/etc/zprofile", "/etc/profile"]),
                                   ("wjtest-tools-vars", list(tp.env), [])):
            out.append(f"touch /etc/{name}")
            out += [_add_line(f"/etc/{name}", x) for x in lines]
            for f in files:
                out += [f"touch {f}", f"grep -q /etc/{name} {f} || printf '%s\\n' '. /etc/{name}' >> {f}"]
        task = "/Library/LaunchAgents/dev.wjtest.tools.plist"
        out += ["mkdir -p /Library/LaunchAgents", f"printf '%s' {q(_mac_login_task(tp))} > {task}", f"chmod 644 {task}"]
    for tid, cmd in tp.checks:
        for opt in ("-c", "-lc"):
            out.append(f'sudo -H -u "$WJTEST_USER" env -i HOME="$WJTEST_HOME_DIR" USER="$WJTEST_USER" PATH=/usr/bin:/bin:/usr/sbin:/sbin '
                       f"/bin/zsh {opt} {q(cmd)} >/dev/null 2>&1 || "
                       f"{{ echo {q(f'wjtest: toolset {tid}: its check failed: {cmd}')} >&2; exit 1; }}")
    return "\n".join(out) + "\n"


def made_up_project(g: guests.Guest, req: dict, stage: Path, below: list[dict] | tuple = ()) -> Project:
    """The project prepare.ensure() builds the tools layer for. below: the requests of a stack's
    levels under it, bottom first."""
    below = [envs.normalize_request(b) for b in below]
    sp, tp = plan_for(g, req, [t for b in below for t in b["toolsets"]])
    (stage / "toolsets").mkdir(parents=True, exist_ok=True)
    files = []
    for rel, p in toolsets.script_files(tp, bool(envs.versions_pinned([*sp["packages"], *sp["other"]]))).items():
        shutil.copy(p, stage / "toolsets" / rel)
        files.append(f"toolsets/{rel}")
    sec: dict = {} if g.windows or g.macos else {"packages": {g["GUEST_FAMILY"]: list(dict.fromkeys([*sp["packages"], *sp["other"]]))}}
    if sp.get("vcpkg") and not g.windows:
        ui.die(f"{g.name}: vcpkg libraries in an environment: on Windows VMs, for now")
    try:
        text = script_windows(tp, sp.get("vcpkg")) if g.windows else script_macos(tp) if g.macos else script(tp)
    except ValueError as e:
        ui.die(f"{g.name}: {e}")
    if g.macos:
        if not tp.ids and not tp.own_packages:
            ui.die(f"{g.name}: the environment has no tools for macOS")
        util.write_lf(stage / "tools.sh", text)
        sec = {"script": "tools.sh", "files": files}
    elif g.windows:
        if not tp.ids:
            ui.die(f"{g.name}: the environment has no tools for Windows")
        util.write_lf(stage / "tools.ps1", text)
        sec = {"script": "tools.ps1", "files": files}
        if n := sum(st.restart for st in tp.steps):
            sec["restarts"] = n
    elif text.count("\n") > 2:
        util.write_lf(stage / "tools.sh", text)
        sec |= {"script": "tools.sh", "files": files}
    norm = envs.normalize_request(req)
    h = hashlib.sha256(json.dumps(norm, sort_keys=True).encode()).hexdigest()[:8]
    proj = Project(stage, {"project": {"name": f"tools-{h}"}, "prepare": {g.os: sec}})
    proj.tools = norm
    proj.below = below
    # The version each toolset installs (its pin resolved), for the layer's record.
    proj.versions = {st.id: st.env["VERSION"] for st in tp.steps if st.env.get("VERSION")}
    return proj


def need_licences(what: str, ids: list[str], g: guests.Guest) -> None:
    """Before a layer with these toolsets is built on g: the licences they need accepted (asked
    for in a terminal), else it stops and says how (toolsets.need_licences)."""
    try:
        toolsets.need_licences(ids, family_of(g))
    except ValueError as e:
        ui.die(f"{what}: {e}")


def key_for(g: guests.Guest, req: dict, on: str = "", below: list[dict] | tuple = ()) -> str | None:
    """The key of a request's layer on a machine's current image (None: not built yet); on: on
    that layer, a stack's level below (below: the requests of the levels under it)."""
    from . import prepare
    with tempfile.TemporaryDirectory() as tmp:
        return prepare.key_for(made_up_project(g, req, Path(tmp), below), g, on, getattr(g, "layout", None))


def chain_key(g: guests.Guest, reqs: list[dict]) -> str:
    """The key of a stack's top layer on a machine's current image: each level's layer on the one
    below it (reqs: bottom first). "" when it can't be told."""
    on = ""
    for i, req in enumerate(reqs):
        on = key_for(g, req, on, reqs[:i]) or ""
        if not on:
            return ""
    return on


def load(n: Named, layout: config.Layout, c=None) -> guests.Guest:
    from ..sharing import remotevm
    if n.node:
        g = remotevm.load(n.ref, layout, c, instance=False)
        n.machine = g.name           # an alias of the node's: its layer and lease by the machine's name
        return g
    if n.machine not in machines.names():
        if not n.env:
            envs.need_full_name(n.machine, "a machine", kind="vm")
        ui.die(f"{n.named}: no machine {n.machine} here")
    return guests.load(n.machine, layout)


def ensure(n: Named, layout: config.Layout, c=None, *, project: Project | None = None, force: bool = False,
           reuse_more: bool = False) -> str:
    """The key of the layer a name means, built when missing; with a project that has a
    [prepare] for the machine, its own layer on that one. reuse_more: a layer with these tools and
    more, when there's one and not this one. A stack (n.levels) builds its
    levels below first, each on the one before."""
    from . import prepare
    g = load(n, layout, c)
    hold = c.hold if c else None
    if not n.node and not g.image():
        ui.die(f"{n.machine} isn't built (wjtest vm create {n.machine})")
    if n.layer:
        key = n.layer
        if not layers.layer_at(layout, n.machine, key):
            ui.die(f"{n.named} names layer {key} of {n.machine}, which isn't there any more")
    else:
        if envs.empty(n.request) and not (n.request or {}).get("vcpkg"):
            ui.die(f"{n.named}: the environment has no tools and no packages")
        if n.node and c is None:
            from ..client import Client
            c = Client(layout).ensure()
        # A stack's levels under its own first, each on the one before.
        on = ""
        for i, lv in enumerate(n.levels[:-1]):
            sub = Named(n.named, n.machine, n.node, env=lv.get("name", ""), request=lv["request"],
                        project=lv.get("project", ""), levels=n.levels[:i + 1])
            on, _ = _level(sub, g, layout, c, hold, on=on)
        key, reused = _level(n, g, layout, c, hold, on=on, force=force, reuse_more=reuse_more and not on)
        if reused:
            if project and prepare.section(project, g):
                key = prepare.ensure(project, g, layout, hold=hold, on=key) or key
            return key
    if project and prepare.section(project, g):
        # On another computer's machine too: built there, in a lease on the environment's layer
        # (prepare.ensure_remote), as a stack's levels are.
        key = prepare.ensure(project, g, layout, hold=hold, on=key) or key
    return key


def _level(n: Named, g, layout: config.Layout, c, hold, *, on: str = "", force: bool = False,
           reuse_more: bool = False) -> tuple[str, bool]:
    """One level's tools layer (an environment's, or a level of a stack on the layer `on`), built
    when missing: (its key, whether it's another layer with these tools and more: reuse_more)."""
    from . import prepare
    from ..client import DaemonError
    with tempfile.TemporaryDirectory() as tmp:
        proj = made_up_project(g, n.request, Path(tmp), n.below)
        if n.env:
            proj.label = f"{n.env} tools"          # what the UI calls its build
        want = None if n.node else prepare.key_for(proj, g, on, layout) or ""
        exact = None if n.node else layers.layer_at(layout, n.machine, want)
        more = None if exact or force or not reuse_more else bigger(n, g, layout, c)
        if not exact and not more and not n.node and n.env:
            warn_replaced(n, g, layout, want)
            if note := merged_note(n, layout):
                ui.warn(note)
        if more:
            key, extra = more
            ui.log(f"{n.named}: on layer {key}, which has more: {', '.join(extra)} (reuse = \"more\")")
            return key, True
        if force or n.node or not exact:
            need_licences(n.named, n.request.get("toolsets") or [], g)
            for x in toolsets.licenses(n.request.get("toolsets") or [], family_of(g)):
                ui.warn(toolsets.license_text(x))
        try:
            key = prepare.ensure(proj, g, layout, force=force, hold=hold, on=on)
        except DaemonError as e:
            ui.die(str(e))
    if not key:
        ui.die(f"{n.ref} isn't built")
    if n.env and not n.node:
        built_for(n, key, layout)
    return key, False


def merged_note(n: Named, layout: config.Layout) -> str:
    """Before a merged level (a+b) is built: when one of its environments has a layer of its own
    on the machine, what this costs (all of their tools built again, in a layer of its own) and
    the stack that builds only the others' on that layer (b@a). "" otherwise."""
    level = (n.levels[-1].get("names") if n.levels else None) or n.env.split("+")
    if len(level) < 2:
        return ""
    built: dict[str, float] = {}
    for lay in layers.project_layers(layout, n.machine):
        for e in lay.meta.get("envs") or []:
            if e in level:
                built[e] = max(built.get(e, 0.0), float(lay.meta.get("minutes") or 0))
    if not built:
        return ""
    others = [e for e in level if e not in built]
    took = max(built.values())
    stacked = n.named.replace("+".join(level), "+".join(others) + "@" + "+".join(built), 1) if others else ""
    return (f"{'+'.join(level)}: a new layer with all of their tools, each built again"
            + (f" (about {took:g} min or more: {max(built, key=built.get)}'s own layer took {took:g})" if took else "")
            + (f". To build only {' and '.join(others)}'s on {' and '.join(built)}'s layer, stack them: {stacked}"
               if stacked and stacked != n.named else ""))


def bigger(n: Named, g, layout: config.Layout, c=None) -> tuple[str, list[str]] | None:
    """A built layer of the machine, on its current image, with every tool and package the request
    has and more: (its key, what more), the one with the least more. None: there's none."""
    req = envs.normalize_request(n.request)
    fam = family_of(g)

    def more_of(tools: dict | None) -> list[str] | None:
        if not tools:
            return None
        have = envs.normalize_request(tools)
        try:
            want_pk = set(envs.other_packages(req["packages"], fam))
            have_pk = set(envs.other_packages(have["packages"], fam))
        except ValueError:
            return None
        if not set(req["toolsets"]) <= set(have["toolsets"]) or not want_pk <= have_pk or have == req:
            return None
        return sorted(set(have["toolsets"]) - set(req["toolsets"])) + sorted(have_pk - want_pk)
    found = []
    if n.node:
        v = NodeView(layout, c).vm(n.node, n.machine) or {}
        for x in v.get("layers") or []:
            m = None if x.get("stale") or x.get("building") else more_of(x.get("tools"))
            if m is not None:
                found.append((len(m), x["key"], m))
    else:
        image = g.image()
        for lay in layers.project_layers(layout, n.machine):
            m = more_of(lay.meta.get("tools")) if image and lay.image == image.name else None
            if m is not None:
                found.append((len(m), lay.key, m))
    if not found:
        return None
    _, key, m = min(found)
    return key, m


# ---- what names a layer ----------------------------------------------------------------------

def aliases_of(machine: str, key: str) -> list[str]:
    """The aliases that name a layer outright (layer:<machine>/<key>)."""
    return sorted(a for a, v in aliases.layer_aliases().items() if v == f"layer:{machine}/{key}")


def named_requests(machine: str) -> list[dict]:
    """The requests of the environments put on a machine here."""
    out = []
    for env, target in envs.placed():
        if target == f"vm:{machine}":
            with contextlib.suppress(ValueError, ui.Fatal):
                out += [lv["request"] for lv in envs.levels_of(env)]     # each level of a stack
    return out


def is_tools_key(key: str) -> bool:
    """A layer's key is an environment's (made_up_project's name, then the hash)."""
    return bool(re.fullmatch(r"tools-[0-9a-f]{8}-[0-9a-f]{12}", key))


def env_rows(machine: str, layout: config.Layout) -> list[dict]:
    """Each environment put on a machine (envs.env_rows()' fields; id: its layer's key)."""
    out = []
    for env, target in envs.placed():
        if target != f"vm:{machine}":
            continue
        conf = envs.user_envs()[env]
        row = {"env": env, "target": target, "alias": envs.alias_at(env, target), "toolsets": conf.get("toolsets") or [],
               "packages": conf.get("packages") or [], "base": str(conf.get("base") or ""), "on": "",
               "state": "none", "why": "", "id": "", "key": "", "shared": [], "problem": "", "want": ""}
        want, req = "", None
        try:
            reqs = [lv["request"] for lv in envs.levels_of(env)]    # a stack: each level on the one below
            req = reqs[-1]
            g = guests.load(machine, layout)
            want = chain_key(g, reqs) or ""
            row["on"] = chain_key(g, reqs[:-1]) if len(reqs) > 1 else ""      # the layer it goes on
        except (ui.Fatal, ValueError) as ex:
            row["problem"] = str(ex)
        row["want"] = want             # the layer it has, or its next build makes
        if want and layers.layer_at(layout, machine, want):
            row.update(state="built", key=want, id=want)
        else:
            old = sorted((x for x in layers.project_layers(layout, machine) if env in x.meta.get("envs", [])), key=lambda x: x.last_used)
            if old:
                m = old[-1].meta
                image = guests.load(machine, layout).image()
                why = ("its tools changed" if req and m.get("tools") != req else "the setup under it was rebuilt"
                       if image and m.get("image") != image.name else "wjtest installs its tools another way now, or the setup changed")
                row.update(state="old", key=old[-1].key, id=old[-1].key, why=why)
        out.append(row)
    for r in out:
        r["shared"] = sorted(x["env"] for x in out if x is not r and r["id"] and x["id"] == r["id"])
    return out


def delete_layer(machine: str, env: str, layout: config.Layout, *, busy=lambda key: False) -> str:
    """The layer of an environment put on a machine, deleted; it stays there, not built. Refused
    while another environment there has the same one, a VM or a layer stands on it, or it's being
    built (busy). Its key."""
    row = next((r for r in env_rows(machine, layout) if r["env"] == env), None)
    if not row:
        ui.die(f"{env} isn't on {machine}")
    if not row["id"]:
        ui.die(f"{env} isn't built on {machine}")
    lay = layers.layer_at(layout, machine, row["id"])
    if busy(lay.key):
        ui.die("It's being built")
    stop = [f"environment {x}" for x in row["shared"]] + sorted(
        {w for f, ws in layers.users(layout, machine).items() if f == lay.disk.resolve() for w in ws})
    if stop:
        ui.die("It's also used by " + ", ".join(stop))
    shutil.rmtree(lay.dir)
    return lay.key


def built_for(n: Named, key: str, layout: config.Layout) -> None:
    """Records which environment a layer here was built for, and removes the ones that had there
    before and nothing needs."""
    lay = layers.layer_at(layout, n.machine, key)
    if not lay:
        return
    rec: dict = {}
    if n.env not in lay.meta.get("envs", []):
        rec["envs"] = sorted({*lay.meta.get("envs", []), n.env})
    # Where the environment is defined: a project's (its name), else config.toml's.
    projs = dict(lay.meta.get("env_projects") or {})
    if projs.get(n.env, "") != n.project:
        if n.project:
            projs[n.env] = n.project
        else:
            projs.pop(n.env, None)
        rec["env_projects"] = projs
    if rec:
        layers.write_record(lay.dir / "layer.json", rec)
    rows = env_rows(n.machine, layout)
    keep = {r["key"] for r in rows} | {r["want"] for r in rows if r["want"]} | {key}
    for x in layers.project_layers(layout, n.machine):
        if x.key == key or n.env not in x.meta.get("envs", []):
            continue
        move_aliases(n.machine, x.key, key)          # an alias of its layer follows the environment
        if x.key in keep:
            continue
        # The old layer goes, and what was built on it for its tools (a run's or a project's
        # build dependencies): built on these tools, they're never used again, and are built
        # again on the new ones when next needed. Unless something there must stay.
        on = layers_on(layout, n.machine, x.key)
        why = what_keeps(layout, n.machine, x.key, on, keep)
        if why:
            ui.log(f"{n.env}: kept its old layer {x.key} on {n.machine}: {why}")
            continue
        for y in on:
            shutil.rmtree(y.dir, ignore_errors=True)
            ui.log(f"{n.env}: removed layer {y.key} on {n.machine} (built on its old tools)")
        shutil.rmtree(x.dir, ignore_errors=True)


def layers_on(layout: config.Layout, machine: str, key: str) -> list:
    """The layers built on layer <key>, and on those, deepest first: by their record's parent
    (a macOS layer, an APFS clone, names no backing file) and by their disks' backing chain."""
    alls = layers.all_layers(layout, machine)
    kids: dict[str, list] = {}
    for x in alls:
        p = (x.meta.get("parent") or {}).get("key")
        if p:
            kids.setdefault(p, []).append(x)
    lay = layers.layer_at(layout, machine, key)
    if lay:
        by_key = {x.key: x for x in alls}
        for f, ws in layers.users(layout, machine).items():
            if f == lay.disk.resolve():
                for w in ws:
                    y = by_key.get(w.removeprefix("layer ")) if w.startswith("layer ") else None
                    if y and y not in kids.setdefault(key, []):
                        kids[key].append(y)
    out: list = []
    seen: set[str] = set()

    def walk(k: str) -> None:
        for y in kids.get(k, []):
            if y.key not in seen:
                seen.add(y.key)
                walk(y.key)
                out.append(y)
    walk(key)
    return out


def what_keeps(layout: config.Layout, machine: str, key: str, on: list, keep: set[str] = frozenset()) -> str:
    """Why layer <key> and the layers on it (layers_on) can't all go without asking: "" when
    they can. A saved layer (it can't be made again), an alias naming one, a VM on one, a build
    on the machine now (it may stand on them); with keep (an environment's rebuild cleaning up):
    one an environment uses, or any environment's layer (a level of a stack)."""
    saved = [y.key for y in on if y.kind == "saved"]
    if saved:
        return f"saved layers are on it ({', '.join(saved)})"
    used = sorted(y.key for y in on if y.key in keep or (keep and y.meta.get("tools")))
    if used:
        return f"an environment's layer is on it ({', '.join(used)})"
    named = [a for y in on for a in aliases_of(machine, y.key)]
    if named:
        return f"named by {', '.join(named)}"
    keys = {key} | {y.key for y in on}
    disks = {d.disk.resolve() for d in (layers.layer_at(layout, machine, k) for k in keys) if d}
    vms = {w for f, ws in layers.users(layout, machine).items() if f in disks for w in ws if w.startswith("instance ")}
    inst = layout.instances / machine
    for d in sorted(inst.iterdir()) if inst.is_dir() else []:   # a macOS VM: its layer in instance.json
        with contextlib.suppress(OSError, ValueError):
            if json.loads((d / "instance.json").read_text()).get("on") in keys:
                vms.add(f"instance {d.name}")
    if vms:
        return f"VMs are on it ({', '.join(sorted(v.removeprefix('instance ') for v in vms))})"
    root = layout.layers / machine
    if root.is_dir() and any(p.name.endswith(".build") for p in root.iterdir()):
        return "a layer is being built on this machine"
    return ""


def move_aliases(machine: str, old: str, new: str) -> list[str]:
    """The aliases naming layer <old> of a machine (layer:<machine>/<old>) made to name <new>, the
    layer built in its place. Those moved."""
    was, now = f"layer:{machine}/{old}", f"layer:{machine}/{new}"
    moved = [a for a, v in aliases.layer_aliases().items() if v == was]
    for a in moved:
        aliases.set_layer_alias(a, now)
        ui.log(f"alias {a}: now on {new} (was on {old})")
    return moved


def request_changes(old: dict, new: dict) -> list[str]:
    """What a request asks for that another didn't, and the other way: "adds doxygen", "vcpkg:
    removes zlib", "packages: adds jq"."""
    try:
        a, b = envs.normalize_request(old), envs.normalize_request(new)
    except ValueError:
        a, b = old, new

    def flat(x) -> list[str]:
        if isinstance(x, dict):
            return [f"{k}:{v}" for k, vs in x.items() for v in (vs or [])]
        return [str(v) for v in x or []]

    def names(req: dict) -> list[str]:
        v = req.get("vcpkg") or {}
        deps = (v.get("manifest") or {}).get("dependencies") or v.get("packages") or []
        return [d if isinstance(d, str) else json.dumps(d, sort_keys=True) for d in deps]
    out = []
    for label, get in (("", lambda r: [str(t) for t in r.get("toolsets") or []]), ("packages: ", lambda r: flat(r.get("packages"))),
                       ("vcpkg: ", names)):
        was, now = get(a), get(b)
        add, gone = [x for x in now if x not in was], [x for x in was if x not in now]
        if add:
            out.append(f"{label}adds {', '.join(add)}")
        if gone:
            out.append(f"{label}removes {', '.join(gone)}")
    if not out and (a.get("vcpkg") or {}) != (b.get("vcpkg") or {}):
        out.append("vcpkg: its manifest changed")
    return out or ["its definition changed"]


def warn_replaced(n: Named, g, layout: config.Layout, want: str) -> None:
    """Before an environment's layer is built: why, when it had one here (the newest it was built
    for) that this build replaces. Said, then the build goes on."""
    was = sorted((x for x in layers.project_layers(layout, n.machine)
                  if n.env in x.meta.get("envs", []) and x.key != want and x.meta.get("tools")),
                 key=lambda x: x.meta.get("built", ""))
    if not was:
        return
    old = was[-1]
    where = f"{n.project}'s wjtest.toml" if n.project else "config.toml"
    try:
        same = envs.normalize_request(old.meta["tools"]) == envs.normalize_request(n.request or {})
    except ValueError:
        same = False
    if not same:
        why = f"{where} changed it ({'; '.join(request_changes(old.meta['tools'], n.request or {}))})"
    else:
        image = g.image()
        why = ("the setup under it was rebuilt" if image and old.image != image.name
               else "wjtest installs its tools another way now")
    ui.warn(f"{n.env}'s layer on {n.machine} ({old.key}) is out of date: {why}. Building a new one in its place")


# A tools layer's state (tools_state): (machine, image, its request) -> the key it has now, while
# wjtest's recipes stay as they are.
_now_keys: dict = {}


def _recipes_stamp() -> float:
    from .. import RECIPES as d
    return max((p.stat().st_mtime for p in [d / "toolsets.toml", *(d / "toolsets").iterdir()]), default=0.0)


def tools_state(layout: config.Layout, g: guests.Guest, lay: layers.Layer) -> dict:
    """Whether a tools layer is out of date, by its own record (whoever asked for it: config.toml,
    a project, nobody by name): the layer its request makes now, on the machine's current image,
    is another. {} when it isn't a tools layer, or isn't out of date. {outdated, why, now (that
    layer's key), replaced (it's built already)}."""
    req = lay.meta.get("tools")
    below = lay.meta.get("below") or []          # a stack's levels under it
    image = g.image()
    if not req or not image:
        return {}
    k = (g.name, image.name, json.dumps([below, req], sort_keys=True), _recipes_stamp())
    if k not in _now_keys:
        try:
            _now_keys[k] = chain_key(g, [*below, req]) or ""
        except (ui.Fatal, ValueError, OSError):
            _now_keys[k] = ""
    now = _now_keys[k]
    if not now or now == lay.key:
        return {}
    why = "the setup under it was rebuilt" if lay.image != image.name else "wjtest installs its tools another way now"
    return {"outdated": True, "why": why, "now": now, "replaced": bool(layers.layer_at(layout, g.name, now))}


def rebuild(layout: config.Layout, machine: str, key: str, c=None) -> str:
    """A tools layer built again from its own record (its request, the names it was built for)
    on the machine's current image: the layer in its place, its aliases moved there. The new key."""
    lay = layers.layer_at(layout, machine, key) or ui.die(f"{machine} has no layer {key}")
    req = lay.meta.get("tools") or ui.die(f"{key} isn't an environment's layer (a list of tools)")
    names = lay.meta.get("envs") or []
    projs = lay.meta.get("env_projects") or {}
    first = names[0] if names else ""
    # A stack's level: the levels under it again first, from its record.
    levels = [{"name": "", "request": r} for r in lay.meta.get("below") or []] + [{"name": first, "request": req}]
    new = ensure(Named(f"layer:{machine}/{key}", machine, env=first, request=req, project=projs.get(first, ""), levels=levels),
                 layout, c)
    for e in names[1:]:
        built_for(Named(f"layer:{machine}/{key}", machine, env=e, request=req, project=projs.get(e, "")), new, layout)
    if new != key:
        move_aliases(machine, key, new)
    return new


def unused(layout: config.Layout, machine: str, lay: layers.Layer, now: float) -> bool:
    """A tools layer no name means, not used for unused_days()."""
    import datetime as dt
    days = unused_days()
    req = lay.meta.get("tools")
    if not days or not req or aliases_of(machine, lay.key) or req in named_requests(machine):
        return False
    try:
        return now - dt.datetime.fromisoformat(lay.last_used).timestamp() > days * 86400
    except ValueError:
        return False


def places(layout: config.Layout) -> list[dict]:
    """What an environment can be put on here: {value, name, kind, family, distro}: the Docker
    targets, the Linux VMs of a family with a tool list, and Windows VMs wjtest sets up; each only where this computer can
    use them (engines.py)."""
    from . import engines
    from ..providers import container as cp
    can = {r["id"] for r in (engines.docker(), engines.qemu(), engines.applevirt()) if r["enabled"] and r["state"] == "ok"}
    out = []
    for t in cp.TARGETS if "docker" in can else []:
        sysm = cp.blueprint(t).manifest.get("system") or {}
        out.append({"value": t, "name": t, "kind": "docker", "family": sysm.get("family", ""), "distro": sysm.get("distro", "")})
    for m in machines.names() if can & {"qemu", "applevirt"} else []:
        try:
            g = guests.load(m, layout)
        except ui.Fatal:
            continue
        fits = g["GUEST_INSTALL"] == "unattended" if g.windows else ("applevirt" in can) if g.macos \
            else "qemu" in can and g["GUEST_FAMILY"] in FAMILIES
        if fits and not g.physical:
            out.append({"value": f"vm:{m}", "name": m, "kind": "vm", "family": family_of(g), "distro": g["GUEST_CATALOG"],
                        "built": g.usable()})
    return out


# ---- on another computer's machines (vm:<node>/<machine>) ------------------------------------
# Built there, in a leased VM (prepare.ensure_remote); this computer keeps the environment, the
# node the layer. What's there is read from the node each time: nothing of it is kept here.

NODE_TIMEOUT = 8


class NodeView:
    """What this computer's nodes say about their machines, each asked once."""

    def __init__(self, layout: config.Layout, c=None):
        self.layout, self.c = layout, c
        self.targets: dict[str, dict | str] = {}           # node: its /targets, or why it didn't answer
        self.guests: dict[str, object] = {}

    def client(self):
        if self.c is None:
            from ..client import Client
            self.c = Client(self.layout).ensure()
        return self.c

    def of(self, node: str) -> dict | str:
        if node not in self.targets:
            from ..client import DaemonError
            try:
                self.targets[node] = self.client().request("GET", f"/nodes/{node}/targets", timeout=NODE_TIMEOUT)
            except (OSError, DaemonError, ui.Fatal) as e:
                self.targets[node] = f"{node} doesn't answer ({str(e)[:80]})"
        return self.targets[node]

    def vm(self, node: str, machine: str) -> dict | None:
        t = self.of(node)
        return None if isinstance(t, str) else next((v for v in t.get("vms") or [] if v["guest"] == machine), None)

    def guest(self, node: str, machine: str):
        k = f"{node}/{machine}"
        if k not in self.guests:
            from ..sharing import remotevm
            self.guests[k] = remotevm.load(k, self.layout, self.client(), instance=False)
        return self.guests[k]


def node_places(layout: config.Layout, view: NodeView | None = None) -> list[dict]:
    """places() on the nodes this computer uses: their built Linux, Windows and macOS VMs."""
    view = view or NodeView(layout)
    out = []
    for n in nodes.all_nodes(layout):
        t = view.of(n.name)
        if isinstance(t, str):
            continue
        for v in t.get("vms") or []:
            if v.get("physical") or not v.get("image") or v.get("plain"):
                continue
            os_ = v.get("os") or "linux"
            fam = os_ if os_ in ("windows", "macos") else ""
            if os_ == "windows" and v.get("install") != "unattended":
                continue
            if os_ == "linux":
                with contextlib.suppress(Exception):
                    fam = view.guest(n.name, v["guest"])["GUEST_FAMILY"]
                if fam not in FAMILIES:
                    continue
            out.append({"value": f"vm:{n.name}/{v['guest']}", "name": f"{n.name}/{v['guest']}", "kind": "vm",
                        "family": fam, "distro": v.get("catalog") or "", "built": True, "node": n.name})
    return out


def node_row(env: str, target: str, layout: config.Layout, view: NodeView) -> dict:
    """An environment put on a node's machine: env_rows()' state, why, key, want and on, from the node."""
    node, _, machine = target.removeprefix("vm:").partition("/")
    row = {"state": "none", "why": "", "problem": "", "key": "", "id": "", "want": "", "on": "", "on_name": ""}
    t = view.of(node)
    if isinstance(t, str):
        return {**row, "state": "", "problem": t}
    v = view.vm(node, machine)
    if not v:
        return {**row, "state": "", "problem": f"{node} has no machine {machine}"}
    try:
        levels = envs.levels_of(env)                             # a stack: each level on the one below
        reqs = [lv["request"] for lv in levels]
        req = reqs[-1]
        g = view.guest(node, machine)
        want = chain_key(g, reqs) or ""
        row.update(want=want, on=chain_key(g, reqs[:-1]) if len(reqs) > 1 else "",
                   on_name=levels[-2]["name"] if len(levels) > 1 else "")
    except (ui.Fatal, ValueError) as ex:
        return {**row, "problem": str(ex)}
    keys = {x["key"]: x for x in v.get("layers") or []}
    if want in keys:
        return {**row, "state": "built", "key": want, "id": want}
    old = [x["key"] for x in v.get("layers") or [] if x.get("tools") == req]
    if old:
        return {**row, "state": "old", "key": old[-1], "id": old[-1], "why": "the setup under it was rebuilt, or wjtest installs its tools another way now"}
    return row


def node_env_rows(node: str, layout: config.Layout, view: NodeView | None = None) -> dict[str, list[dict]]:
    """{machine: [row]}: this computer's environments put on a node's machines, as env_rows() has
    them for one here. The node isn't asked when there are none."""
    view = view or NodeView(layout)
    out: dict[str, list[dict]] = {}
    for env, target in envs.placed():
        name, sep, machine = target.removeprefix("vm:").partition("/")
        if not target.startswith("vm:") or not sep or name != node:
            continue
        conf = envs.user_envs()[env]
        out.setdefault(machine, []).append({
            "env": env, "target": target, "alias": envs.alias_at(env, target), "toolsets": conf.get("toolsets") or [],
            "packages": conf.get("packages") or [], "base": str(conf.get("base") or ""), "shared": [],
            **node_row(env, target, layout, view)})
    return out


def delete_node_layer(env: str, target: str, layout: config.Layout, view: NodeView | None = None) -> list[str]:
    """The layer of an environment on a node's machine, deleted there (the node refuses while a VM
    stands on it); kept while another environment of this computer there has the same one."""
    from ..client import DaemonError
    view = view or NodeView(layout)
    row = node_row(env, target, layout, view)
    if row["problem"] and not row["key"]:
        ui.die(row["problem"])
    if not row["key"]:
        return []
    shared = [e for e, t in envs.placed() if t == target and e != env and node_row(e, t, layout, view)["key"] == row["key"]]
    if shared:
        ui.die("It's also used by " + ", ".join(f"environment {x}" for x in shared))
    node, _, machine = target.removeprefix("vm:").partition("/")
    try:
        view.client().request("DELETE", f"/nodes/{node}/layers/{machine}/{row['key']}", timeout=60)
    except DaemonError as e:
        ui.die(f"{node}: {e.args[0]}")
    return [row["key"]]
