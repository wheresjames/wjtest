"""A recipe beyond one command: its keys per system (on_os), its parameters,
its steps and their shells, what's built into its layer, and the environment without a name
that its toolsets make.

A recipe is read in two passes. When it's loaded, its [params] are put into its strings
(`ref = "v{version}"`). On each target, `for_os()` gives the keys for that target's system
(on_os over the top level) with the target's own names put in ({os}, {arch}, {target}), and
`steps_of()` turns them into steps: the ones cached in the run layer (`cache = "layer"`, and a
recipe's `setup`) and the ones run in order after the source is in.
"""

from __future__ import annotations

import base64
import fnmatch
import hashlib
import json
import platform
import re
import shlex
from dataclasses import dataclass, field
from pathlib import Path

from .. import ui, util

OSES = ("linux", "windows", "macos")
SHELLS = ("sh", "bash", "pwsh", "msys2", "vsdev", "cmd")
WINDOWS_SHELLS = ("pwsh", "msys2", "vsdev", "cmd")
UNIX_SHELLS = ("sh", "bash", "pwsh")
STEP_KEYS = {"name", "run", "script", "shell", "os", "root", "cache", "files", "env", "timeout", "continue",
             "always", "reports", "artifacts", "dir", "fail_fast",
             "optional"}           # Start leaves it unticked in its Plan; a command-line run runs it
# Keys a per-system table merges into the top level's instead of replacing.
MERGED = ("env", "params", "package")
# Keys whose {name}s are put in when the recipe is read: what's needed before any target is.
SOURCE_KEYS = ("git", "ref", "source", "on", "description")
# Package lists by where they're from: Linux families, then the others.
FAMILIES = ("apt", "dnf", "apk", "zypper", "pacman")
NOT_LINUX = ("msys2", "brew", "macos")
MSYS2_CMD = r"C:\tools\msys2\msys2.cmd"

# {name}: a parameter or a target's own name. Not ${name} (a shell's) and not { name } (a
# PowerShell block's): only what's written as wjtest's.
NAME_RE = re.compile(r"(?<!\$)\{([A-Za-z_][A-Za-z0-9_]*)\}")


# ---- per system ---------------------------------------------------------------------------------

def for_os(doc: dict, os_: str, family: str = "", blueprint: str = "") -> dict:
    """The recipe's keys on one system: [on_os.<os>] over the top level, then on Linux the
    package family's ([on_os.apt]) and a blueprint pattern's ([on_os."fedora-*"]). A key ending
    in _add adds to the list it names (toolsets_add); env merges; anything else replaces."""
    out = {k: v for k, v in doc.items() if k != "on_os"}
    oso = doc.get("on_os") or {}
    tables = [oso.get(os_)]
    if os_ == "linux":
        if family:
            tables.append(oso.get(family))
        if blueprint:
            tables += [v for k, v in oso.items() if k not in OSES and k not in FAMILIES and fnmatch.fnmatch(blueprint, k)]
    for t in tables:
        if not isinstance(t, dict):
            continue
        for k, v in t.items():
            if k.endswith("_add"):
                base = k.removesuffix("_add")
                out[base] = [*(out.get(base) or []), *([v] if isinstance(v, str) else v)]
            elif k in MERGED and isinstance(v, dict):
                out[k] = {**(out.get(k) or {}), **v}
            else:
                out[k] = v
    return out


def check_on_os(oso, where: str) -> list[str]:
    """What's wrong with an [on_os] table: its keys are systems, Linux families or blueprint
    patterns, each a table."""
    bad = []
    for k, v in (oso or {}).items():
        if not isinstance(v, dict):
            bad.append(f"{where}: [on_os.{k}] is a table of keys")
    return bad


# ---- parameters ---------------------------------------------------------------------------------

def expand(v, values: dict):
    """{name} put in every string of v (lists and tables too, not their keys), for the names
    in values; any other {name} stays as it is."""
    if isinstance(v, str):
        return NAME_RE.sub(lambda m: str(values[m[1]]) if m[1] in values else m[0], v)
    if isinstance(v, list):
        return [expand(x, values) for x in v]
    if isinstance(v, dict):
        return {k: expand(x, values) for k, x in v.items()}
    return v


def params_of(doc: dict, given: dict[str, str] | None = None) -> dict[str, str]:
    """[params] in order, each able to use the ones before it, with given values (--param)
    taking the place of the recipe's. A given one the recipe doesn't have is an error."""
    table = doc.get("params") or {}
    if not isinstance(table, dict):
        ui.die("[params]: names and values (version = \"2.1.8\")")
    given = dict(given or {})
    unknown = [k for k in given if k not in table]
    if unknown:
        ui.die(f"--param {', '.join(unknown)}: the recipe has no such parameter"
               + (f" (it has {', '.join(table)})" if table else " (it has none)"))
    out: dict[str, str] = {}
    for k, v in table.items():
        out[k] = given[k] if k in given else expand(str(v), out)
    return out


def apply_params(doc: dict, given: dict[str, str] | None = None) -> dict:
    """The recipe with its parameters resolved ([params] as the values used, given ones in) and
    put into what's read before any target (git, ref, on...); the rest are put in on each
    target, with its own names and its system's [on_os.<os>.params] (target_values)."""
    p = params_of(doc, given)
    if not p:
        return doc
    out = dict(doc)
    for k in SOURCE_KEYS:
        if k in out:
            out[k] = expand(out[k], p)
    out["params"] = p
    return out


def target_values(eff: dict, names: dict[str, str], given: dict[str, str] | None = None) -> dict[str, str]:
    """A target's {name}s: its own (builtins), then the parameters for its system in order, each
    able to use those before it; given ones (--param) win over a system's."""
    vals = dict(names)
    for k, v in (eff.get("params") or {}).items():
        vals[k] = str(given[k]) if given and k in given else expand(str(v), vals)
    return vals


def arch_name(machine: str) -> str:
    m = (machine or platform.machine()).lower()
    return {"amd64": "x86_64", "x64": "x86_64", "aarch64": "arm64"}.get(m, m)


def builtins(os_: str, arch: str, target: str, name: str) -> dict[str, str]:
    """A target's own names, for {os}, {arch} (x86_64, arm64), {goarch} (amd64, arm64),
    {target} and {name} (the recipe's)."""
    a = arch_name(arch)
    return {"os": os_, "arch": a, "goarch": {"x86_64": "amd64"}.get(a, a), "target": target, "name": name}


# ---- steps ----------------------------------------------------------------------------------------

@dataclass
class Step:
    name: str
    run: str
    shell: str = ""
    root: bool = False
    cache: bool = False                 # built into the run layer, before the source is in
    files: list[str] = field(default_factory=list)
    env: dict[str, str] = field(default_factory=dict)
    timeout: float | None = None
    cont: bool = False                  # a failure doesn't stop the steps after it (the run still fails)
    always: bool = False                # runs even after a failure or a stop (after)
    reports: list[str] = field(default_factory=list)
    artifacts: list[str] = field(default_factory=list)
    dir: str = ""
    fail_fast: bool = True
    legacy: bool = False                # a recipe's command, setup or after: run exactly as before

    def first_line(self) -> str:
        lines = [x for x in self.run.splitlines() if x.strip()]
        return (lines[0] + (" …" if len(lines) > 1 else "")) if lines else ""


def default_shell(os_: str, eff: dict) -> str:
    return "pwsh" if os_ == "windows" else (eff.get("shell") or "sh")


def steps_of(eff: dict, os_: str, read=None, duration=None) -> list[Step]:
    """The steps on one system: [[steps]] (each with os = a system or a list, else every
    one), or a recipe's setup, command and after as three. read(path): a step's script's text
    (a pack's file, or src:<path> the source's)."""
    raw = eff.get("steps")
    if not raw:
        out = []
        sh = default_shell(os_, eff)
        if eff.get("setup"):
            out.append(Step("setup", eff["setup"], sh, root=True, cache=True, legacy=True))
        if eff.get("command"):
            out.append(Step("command", eff["command"], sh, dir=eff.get("dir") or "", legacy=True))
        if eff.get("after"):
            out.append(Step("after", eff["after"], sh, always=True, dir=eff.get("dir") or "", legacy=True))
        return out
    if not isinstance(raw, list):
        ui.die("steps: a list of tables ([[steps]])")
    out, seen = [], set()
    for i, s in enumerate(raw):
        if not isinstance(s, dict):
            ui.die(f"steps: a list of tables ([[steps]]), not {s!r}")
        unknown = set(s) - STEP_KEYS
        if unknown:
            ui.warn(f"step {s.get('name') or i + 1}: unknown keys {', '.join(sorted(unknown))} (left out)")
        oses = s.get("os") or list(OSES)
        oses = [oses] if isinstance(oses, str) else list(oses)
        bad = [x for x in oses if x not in OSES]
        if bad:
            ui.die(f"step {s.get('name') or i + 1}: os = {', '.join(bad)}? (linux, windows, macos)")
        if os_ not in oses:
            continue
        name = str(s.get("name") or f"step {i + 1}")
        while name in seen:
            name += "'"
        seen.add(name)
        if bool(s.get("run")) == bool(s.get("script")):
            ui.die(f"step {name}: run (a command) or script (a file), one of them")
        run = s.get("run") or ""
        if s.get("script"):
            if not read:
                ui.die(f"step {name}: script = {s['script']} needs a pack (a recipe in a folder) or src:<path>")
            run = read(str(s["script"]))
        shell = str(s.get("shell") or default_shell(os_, eff))
        if shell not in SHELLS:
            ui.die(f"step {name}: shell = {shell}? ({', '.join(SHELLS)})")
        if os_ == "windows" and shell not in WINDOWS_SHELLS:
            ui.die(f"step {name}: shell = {shell} on Windows? ({', '.join(WINDOWS_SHELLS)}; msys2 for a Unix shell there)")
        if os_ != "windows" and shell not in UNIX_SHELLS:
            ui.die(f"step {name}: shell = {shell} is Windows' ({', '.join(UNIX_SHELLS)} here); os = \"windows\" for it")
        cache = s.get("cache")
        if cache not in (None, False, "layer", True):
            ui.die(f"step {name}: cache = \"layer\" (built into the run's layer) or left out")
        env = s.get("env") or {}
        if not isinstance(env, dict):
            ui.die(f"step {name}: env = {{ NAME = \"value\" }}")
        out.append(Step(name, run, shell, root=bool(s.get("root")) or bool(cache), cache=bool(cache),
                        files=[str(x) for x in s.get("files") or []], env={k: str(v) for k, v in env.items()},
                        timeout=duration(s.get("timeout")) if duration and s.get("timeout") else None,
                        cont=bool(s.get("continue")), always=bool(s.get("always")),
                        reports=list(s.get("reports") or []), artifacts=list(s.get("artifacts") or []),
                        dir=str(s.get("dir") if s.get("dir") is not None else eff.get("dir") or ""),
                        fail_fast=s.get("fail_fast", True) is not False))
    late = [st.name for i, st in enumerate(out) if st.cache and any(not x.cache for x in out[:i])]
    if late:
        ui.warn(f"cached steps are built into the layer, before the others run: {', '.join(late)} "
                "(listed after steps that aren't)")
    return out


# ---- running a step ----------------------------------------------------------------------------

_ps = util.ps_quote          # a PowerShell string in single quotes


def _b64(text: str) -> str:
    return base64.b64encode(text.encode()).decode()


VSDEV = ("vsdev set | ForEach-Object { if ($_ -match '^([^=]+)=(.*)$') { "
         "[Environment]::SetEnvironmentVariable($Matches[1], $Matches[2], 'Process') } }\n"
         "if ($LASTEXITCODE) { Write-Host 'wjtest: vsdev (the msvc toolset) could not set up the compiler'; exit $LASTEXITCODE }\n")


def command_for(step: Step, os_: str) -> tuple[str, str]:
    """(the text a target runs, the Unix shell to run it with). On Windows the text is
    PowerShell whatever the step's shell: msys2 and cmd steps are written to a file and run by
    it. A step's own (not a recipe's command) stops at its first failure: sh -e, and on
    Windows each statement's exit status checked (ps_failfast)."""
    if os_ != "windows":
        pre = "".join(f"export {k}={shlex.quote(v)}\n" for k, v in step.env.items())
        if step.dir:
            pre += f"cd {shlex.quote(step.dir)} || exit 1\n"
        if step.shell == "pwsh":
            return pre + f"exec pwsh -NoLogo -NonInteractive -Command {shlex.quote(step.run)}", "sh"
        strict = "set -e\n" if step.fail_fast and not step.legacy else ""
        return pre + strict + step.run, step.shell or "sh"
    pre = "".join(f"$env:{k} = {_ps(v)}\n" for k, v in step.env.items())
    if step.dir:
        pre += f"Set-Location {_ps(step.dir)}\n"
    tag = re.sub(r"[^A-Za-z0-9_-]+", "-", step.name).strip("-") or "step"
    if step.shell == "msys2":
        f = f".wjtest-step-{tag}.sh"
        return pre + (f"[IO.File]::WriteAllText((Join-Path (Get-Location) {_ps(f)}), "
                      f"[Text.Encoding]::UTF8.GetString([Convert]::FromBase64String({_ps(_b64(step.run))})).Replace(\"`r\", \"\"))\n"
                      f"& {_ps(MSYS2_CMD)} {_ps(('bash -e ' if step.fail_fast else 'bash ') + './' + f)}\n"
                      f"$wjtestRc = $LASTEXITCODE; Remove-Item {_ps(f)} -ErrorAction SilentlyContinue; exit $wjtestRc\n"), "sh"
    if step.shell == "cmd":
        f = f".wjtest-step-{tag}.cmd"
        body = step.run.replace("\r\n", "\n").replace("\n", "\r\n")
        return pre + (f"[IO.File]::WriteAllText((Join-Path (Get-Location) {_ps(f)}), "
                      f"[Text.Encoding]::UTF8.GetString([Convert]::FromBase64String({_ps(_b64(body))})))\n"
                      f"cmd /c {_ps('.' + chr(92) + f)}\n"
                      f"$wjtestRc = $LASTEXITCODE; Remove-Item {_ps(f)} -ErrorAction SilentlyContinue; exit $wjtestRc\n"), "sh"
    body = ps_failfast(step.run) if step.fail_fast and not step.legacy else step.run
    if step.shell == "vsdev":
        body = VSDEV + body
    return pre + body, "sh"


# PowerShell: what keeps a statement going on the next line, and what can't follow a check.
_CONT_END = ("`", "|", ",", "=", "+", "(", "{", "[", "-and", "-or", "&&", "||")
_JOINED = re.compile(r"^\s*(else|elseif|catch|finally|until|while)\b|^\s*[|.]", re.I)


def _ps_scan(line: str, state: dict) -> None:
    """Brace depth, open strings and comments through one line of PowerShell (state carries
    over: here-strings and block comments span lines)."""
    i, n = 0, len(line)
    if state["here"]:
        if line.startswith(state["here"]):
            state["here"] = None
            i = 2
        else:
            return
    while i < n:
        c = line[i]
        if state["block"]:
            if line.startswith("#>", i):
                state["block"] = False
                i += 2
                continue
            i += 1
            continue
        if state["quote"]:
            q = state["quote"]
            if c == "`" and q == '"':
                i += 2
                continue
            if c == q:
                if i + 1 < n and line[i + 1] == q:       # '' or "" inside: a quote
                    i += 2
                    continue
                state["quote"] = None
            i += 1
            continue
        if line.startswith("<#", i):
            state["block"] = True
            i += 2
            continue
        if c == "#":
            return
        if c == "@" and i + 1 < n and line[i + 1] in "'\"" and line[i + 2:].strip() == "":
            state["here"] = line[i + 1] + "@"
            return
        if c in "'\"":
            state["quote"] = c
        elif c in "{([":
            state["depth"] += 1
        elif c in "})]":
            state["depth"] = max(0, state["depth"] - 1)
        elif c == "`":
            i += 1
        i += 1


def ps_failfast(script: str) -> str:
    """PowerShell that stops at its first failing program, as `sh -e` does: each top-level
    statement starts with $LASTEXITCODE at 0 and is followed by a check of it. Windows
    PowerShell 5.1 has no setting for this ($PSNativeCommandUseErrorActionPreference is 7.3's).
    Inside blocks ({ }) nothing is added: a block's statement is checked as a whole."""
    lines = script.replace("\r\n", "\n").split("\n")
    state = {"depth": 0, "quote": None, "here": None, "block": False}
    out: list[str] = []
    starting = True
    first = True
    for idx, line in enumerate(lines):
        busy = state["here"] or state["block"] or state["quote"] or state["depth"]
        text = line.strip()
        if starting and not busy and text and not text.startswith("#"):
            if not (first and re.match(r"^(param\s*\(|\[CmdletBinding)", text, re.I)):
                out.append("$global:LASTEXITCODE = 0")
            first = False
            starting = False
        out.append(line)
        _ps_scan(line, state)
        if not text or (text.startswith("#") and not busy):
            continue
        done = not (state["here"] or state["block"] or state["quote"] or state["depth"])
        if not done or text.endswith(_CONT_END) or text.lower().endswith(("-and", "-or")):
            continue
        nxt = next((x for x in lines[idx + 1:] if x.strip() and not x.strip().startswith("#")), "")
        if _JOINED.match(nxt):
            continue
        out.append("if ($LASTEXITCODE) { exit $LASTEXITCODE }")
        starting = True
    return "\n".join(out)


# ---- the layer: cached steps --------------------------------------------------------------------

def setup_files(steps: list[Step], os_: str, read_file) -> tuple[str | None, dict[str, bytes]]:
    """What builds the cached steps into the run layer: (its script's text, the files it
    needs by their paths: each step's own script under steps/, and the files it names).
    read_file(name): a pack's file, or src:<path> the source's, as bytes. A recipe's plain
    setup with nothing else: its text alone, as before (its layer's key unchanged)."""
    cached = [s for s in steps if s.cache]
    if not cached:
        return None, {}
    if len(cached) == 1 and cached[0].legacy and not cached[0].files:
        return cached[0].run, {}
    files: dict[str, bytes] = {}
    for s in cached:
        for f in s.files:
            rel = f.removeprefix("src:")
            if rel.startswith(("/", "..")) or "/../" in rel or "\\" in rel:
                ui.die(f"step {s.name}: files = {f}: a path inside the pack or the source")
            files[rel] = read_file(f)
    lines: list[str] = []
    if os_ == "windows":
        lines += ["$ErrorActionPreference = 'Continue'", "Set-Location $PSScriptRoot"]
    else:
        lines += ["set -e", 'cd "$(dirname "$0")"']
    for i, s in enumerate(cached, 1):
        tag = f"{i:02d}-" + (re.sub(r"[^A-Za-z0-9_-]+", "-", s.name).strip("-") or "step")
        if os_ == "windows":
            if s.shell == "msys2":
                rel = f"steps/{tag}.sh"
                files[rel] = s.run.replace("\r\n", "\n").encode()
                call = f"& {_ps(MSYS2_CMD)} {_ps('bash -e ' + rel)}"
            elif s.shell == "cmd":
                rel = f"steps/{tag}.cmd"
                files[rel] = s.run.replace("\r\n", "\n").replace("\n", "\r\n").encode()
                call = f"cmd /c {_ps(rel.replace('/', chr(92)))}"
            else:
                rel = f"steps/{tag}.ps1"
                body = "".join(f"$env:{k} = {_ps(v)}\n" for k, v in s.env.items())
                body += (VSDEV if s.shell == "vsdev" else "") + (ps_failfast(s.run) if s.fail_fast and not s.legacy else s.run)
                files[rel] = body.encode("utf-8-sig")
                call = f"powershell -NoProfile -ExecutionPolicy Bypass -File {_ps(rel.replace('/', chr(92)))}"
            lines += [f"Write-Host {_ps('==> ' + s.name)}", call,
                      f"if ($LASTEXITCODE) {{ Write-Host {_ps(s.name + ' failed')}; exit $LASTEXITCODE }}"]
        else:
            rel = f"steps/{tag}.sh"
            body = "".join(f"export {k}={shlex.quote(v)}\n" for k, v in s.env.items()) + s.run
            files[rel] = body.replace("\r\n", "\n").encode()
            run = {"bash": f"bash -e {rel}", "pwsh": f"pwsh -NoLogo -File {rel}"}.get(s.shell, f"sh -e {rel}")
            lines += [f"echo {shlex.quote('==> ' + s.name)}", run]
    return "\n".join(lines) + "\n", files


def files_hash(files: dict[str, bytes]) -> str:
    h = hashlib.sha256()
    for k in sorted(files):
        h.update(k.encode() + b"\0" + hashlib.sha256(files[k]).digest())
    return h.hexdigest()


# ---- the environment its toolsets make ----------------------------------------------------------

def tools_request(eff: dict, os_: str) -> dict | None:
    """The tools layer a recipe asks for on one system: its toolsets, and the packages only an
    environment can install (MSYS2's on Windows, Homebrew's on macOS: the msys2 and homebrew
    tools come with them). None without toolsets: the target as it is (and Linux packages, as
    ever, in the run layer)."""
    ts = [str(x) for x in eff.get("toolsets") or []]
    pk = eff.get("packages")
    table = pk if isinstance(pk, dict) else {}
    names = {t.split("=")[0] for t in ts}
    packages: dict | list = []
    if os_ == "windows" and table.get("msys2"):
        packages = {"msys2": list(table["msys2"])}
        if "msys2" not in names:
            ts.append("msys2")
    elif os_ == "macos" and (table.get("brew") or table.get("macos")):
        packages = {"macos": list(table.get("brew") or table.get("macos"))}
        if "homebrew" not in names:
            ts.append("homebrew")
    if not ts:
        return None
    return {"toolsets": ts, "packages": packages}


def linux_packages(eff: dict):
    """The packages for the run layer on Linux: a list (every family), or the family tables
    (without MSYS2's and Homebrew's)."""
    pk = eff.get("packages")
    if isinstance(pk, dict):
        out = {k: v for k, v in pk.items() if k not in NOT_LINUX}
        return out or None
    return pk or None


def env_name(req: dict) -> str:
    """The unnamed environment's name: what it asks for, hashed. Its layer's key is made from the
    request itself, so it's shared with any environment asking the same."""
    return "run-" + hashlib.sha256(json.dumps(req, sort_keys=True).encode()).hexdigest()[:10]


class WithEnvs:
    """A project (or none) with the recipe's environment added to its [envs], for the code that
    resolves <env>@<target> names."""

    def __init__(self, base, extra: dict[str, dict]):
        self._base = base
        self._extra = extra
        self.name = getattr(base, "name", None) or "run"
        self.root = getattr(base, "root", None) or Path.cwd()

    def section(self, *keys: str) -> dict:
        s = dict(self._base.section(*keys)) if self._base else {}
        if keys == ("envs",):
            s.update(self._extra)
        return s

    def __getattr__(self, a):
        if self._base is None:
            raise AttributeError(a)
        return getattr(self._base, a)
