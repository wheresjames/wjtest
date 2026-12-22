"""The project under test: wjtest.toml at its root.

Its parts:

    [project]          name, exclude (rsync-style patterns left out when copying the source),
                       gitignore (true: what git ignores is left out too; default false),
                       output (results and build caches, default .wjtest)
    [checks]           dir (the project's checks; wjtest adds the agent), fixtures
    [vars]             {name} values for every command, path and argument below; [vars.<os>] per OS
    [deploy]           files: for every OS and containers ({from, to}; to "~/..." is the home)
    [deploy.container] command (the build, in /src, before the session starts), files
    [deploy.linux]     dest, command, relogin_on_change, files (copied in when missing or empty)
    [deploy.windows]   dest, scripts (copied to C:/wjtest/), commands, files
    [check.container]  app (started in the session), args (the checks'), host_env, env
    [deploy.android]   command (the build, in `environment`, where `build` says: the device's computer or here), apk, environment, build
    [check.android]    app, wait, command (against the device), reports, env (mobile/projectapp.py)
    [check.linux]      app, require, require_message, args, host_env, env
    [check.windows]    app, require, require_message, args, host_env
    [prepare.<os>]     packages, script, files, toolsets, session_hooks, restarts
    [tasks.<name>]     guest_os, push_source, command (in the guest) or host (a script here); lease
                       (on a fresh lease of the machine, deployed first unless deploy = false)

A key or section wjtest doesn't know is said once (ignored): a misspelt or renamed one would
otherwise do nothing, silently.
"""

from __future__ import annotations

import difflib
import os
import shutil
import subprocess
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from . import ui

FILE = "wjtest.toml"
OSES = ("linux", "windows", "macos", "container")

# What wjtest reads from wjtest.toml: each section's keys. "*": any key (its own names);
# a dict: subtables, by name or "*" for any name.
_CHECK = {"app", "require", "require_message", "args", "host_env", "env", "command", "reports"}
_PREPARE = {"packages", "script", "files", "toolsets", "session_hooks", "restarts"}
SCHEMA: dict = {
    "project": {"name", "exclude", "gitignore", "output"},
    "targets": "*",                # target lists by any name; and reuse, local (not lists)
    "envs": {"*": {"toolsets", "packages", "vcpkg", "base"}},
    "checks": {"dir", "fixtures"},
    "report": {"title", "logo", "accent", "footer", "theme", "pdf", "junit"},
    "network": {"processes", "expect", "system"},
    "vars": "*",
    "prepare": {"linux": _PREPARE, "windows": _PREPARE, "macos": _PREPARE | {"tcc"}, "container": _PREPARE},
    "deploy": {"files": None,
               "linux": {"dest", "command", "relogin_on_change", "files"},
               "windows": {"dest", "scripts", "commands", "files"},
               "macos": {"dest", "command", "files"},
               "container": {"command", "files"},
               "android": {"command", "apk", "environment", "build"}},
    "check": {"linux": _CHECK, "windows": _CHECK, "macos": _CHECK,
              "container": {"app", "args", "host_env", "env"},
              "android": {"app", "wait", "command", "reports", "env"}},
    "tasks": {"*": {"command", "host", "push_source", "guest_os", "lease", "deploy"}},
    "runs": "*",
    "groups": {"*": {**{k: None for k in ("on", "count", "packages", "install", "command", "env", "port", "ready", "ready_timeout",
                                          "start", "root", "memory", "per_computer", "across", "source")},
                     "test": {"steps", "command", "host", "timeout", "reports", "allow_exit"}}},
    "networks": {"*": {"members": None, "internal": None, "test": {"steps", "host", "timeout", "allow_exit"}}},
}
_said: set[str] = set()


def unknown_keys(data: dict) -> list[str]:
    """What in wjtest.toml wjtest doesn't read: "[smoke]", "[deploy.linux] buidl (build?)"."""
    out: list[str] = []

    def hint(k: str, known) -> str:
        close = difflib.get_close_matches(k, sorted(x for x in known if x != "*"), n=1)
        return f" ({close[0]}?)" if close else ""

    def walk(d: dict, schema, where: str) -> None:
        if schema == "*" or not isinstance(d, dict):
            return
        for k, v in d.items():
            if isinstance(schema, set):
                if k not in schema:
                    out.append(f"[{where}] {k}{hint(k, schema)}")
                continue
            sub = schema.get(k, schema.get("*", "missing"))
            if sub == "missing":
                out.append(f"[{where}.{k}]{hint(k, schema)}" if isinstance(v, dict) else f"[{where}] {k}{hint(k, schema)}")
            elif sub is not None:
                walk(v, sub, f"{where}.{k}")
    for k, v in data.items():
        if k not in SCHEMA:
            out.append(f"[{k}]{hint(k, SCHEMA)}")
        else:
            walk(v, SCHEMA[k], k)
    # [targets]: [[targets.vm]]'s tables, by what targets.py reads.
    from .catalog.targets import KEYS
    for t in (data.get("targets") or {}).get("vm") or []:
        for k in (t if isinstance(t, dict) else {}):
            if k not in KEYS:
                out.append(f"[[targets.vm]] {k}{hint(k, KEYS)}")
    return out


@dataclass
class Project:
    root: Path
    data: dict
    _ignored: list[str] | None = field(default=None, repr=False, compare=False)

    @property
    def name(self) -> str:
        return self.data.get("project", {}).get("name") or self.root.name

    @property
    def output(self) -> Path:
        """Where the project's results and build caches go."""
        rel = self.data.get("project", {}).get("output") or ".wjtest"
        return (self.root / rel).resolve()

    def run_dir(self, run: str) -> Path:
        return self.output / "runs" / run

    def build_dir(self, target: str) -> Path:
        return self.output / "build" / target

    @property
    def exclude(self) -> list[str]:
        """The project's excludes, plus its output directory (never copied into guests)."""
        out = list(self.data.get("project", {}).get("exclude", []))
        try:
            rel = self.output.relative_to(self.root.resolve())
            pat = f"/{rel.as_posix()}/"
            if pat not in out:
                out.append(pat)
        except ValueError:
            pass  # outside the tree: nothing to leave out
        return out

    @property
    def gitignore(self) -> bool:
        """[project] gitignore = true: what git ignores isn't copied into guests either."""
        return self.data.get("project", {}).get("gitignore") is True

    def git_ignored(self) -> list[str]:
        """With gitignore on, what git ignores here, relative to the root ('/'-separated; a
        folder ignored whole is one entry, ending in '/'): untracked files only, so a file git
        tracks goes in even when a pattern matches it, as git has it. Its .gitignore files,
        .git/info/exclude and the user's global excludes, as git reads them. Empty when it's
        off, or the root isn't in a git repository (said once)."""
        if self._ignored is not None:
            return self._ignored
        self._ignored = []
        if not self.gitignore:
            return self._ignored
        r = subprocess.run(["git", "-C", str(self.root), "ls-files", "-z", "-o", "-i", "--exclude-standard", "--directory"],
                           capture_output=True) if shutil.which("git") else None
        if r is None or r.returncode != 0:
            ui.warn(f"{FILE}: gitignore = true, but {self.root} isn't in a git repository"
                    f"{'' if r is not None else ' (no git here)'}: only exclude leaves things out")
            return self._ignored
        names = [n.decode(errors="surrogateescape") for n in r.stdout.split(b"\0") if n]
        # A name with a newline can't be one line of rsync's list; git ignores it, it stays out
        # of the list, and goes in (rare enough to say nothing).
        self._ignored = [n for n in names if "\n" not in n]
        # .git is never one of git's files: left out as well (the root's, when it has one here).
        if (self.root / ".git").exists():
            self._ignored.append(".git/" if (self.root / ".git").is_dir() else ".git")
        return self._ignored

    def section(self, *keys: str) -> dict:
        d = self.data
        for k in keys:
            d = d.get(k, {}) if isinstance(d, dict) else {}
        return d if isinstance(d, dict) else {}

    def path(self, rel: str | None) -> Path | None:
        return (self.root / rel) if rel else None

    @property
    def checks_dir(self) -> Path | None:
        return self.path(self.section("checks").get("dir"))

    @property
    def fixtures_dir(self) -> Path | None:
        return self.path(self.section("checks").get("fixtures"))

    def tasks(self) -> dict[str, dict]:
        return {k: v for k, v in self.data.get("tasks", {}).items() if isinstance(v, dict)}

    def host_env(self, section: dict) -> dict[str, str]:
        """{NAME: value} for a section's host_env: the host's environment, else the default."""
        out = {}
        for k, default in section.get("host_env", {}).items():
            out[k] = os.environ.get(f"WJTEST_{k}") or os.environ.get(k) or str(default)
        return out

    def vars(self, os_: str, builtins: dict[str, str] | None = None) -> dict[str, str]:
        """[vars] with [vars.<os>] over them, each value expanded with the ones before it and
        the built-in names ({guest}, {target}, {project}): what {name} means in this OS's
        commands, paths and arguments."""
        from . import util
        raw = self.data.get("vars") or {}
        own = {k: str(v) for k, v in raw.items() if not isinstance(v, dict)}
        own |= {k: str(v) for k, v in (raw.get(os_) or {}).items() if not isinstance(v, dict)}
        out: dict[str, str] = {"project": self.name, **(builtins or {})}
        for k, v in own.items():
            out[k] = util.expand(v, out)
        return out

    def values(self, os_: str, section: dict | None = None, **builtins: str) -> dict[str, str]:
        """Every {name} a command or argument of this OS may use: [vars], the built-in names,
        then the section's host_env (overridden from this terminal)."""
        return {**self.vars(os_, builtins), **builtins, **self.host_env(section or {})}

    def deploy_files(self, os_: str) -> list[dict]:
        """[deploy] files (every OS) and [deploy.<os>] files: {from, to}, `to` expanded
        ({name} values; "~/" is the home there, as the OS writes it: relative on Windows)."""
        from . import util
        vals = self.vars(os_)
        out = []
        for f in list(self.section("deploy").get("files") or []) + list(self.section("deploy", os_).get("files") or []):
            if not isinstance(f, dict) or not f.get("from") or not f.get("to"):
                ui.die(f"{self.root / FILE}: a deploy file is {{from = \"...\", to = \"...\"}}: {f}")
            to = util.expand(str(f["to"]), vals)
            if os_ == "windows":
                to = to.removeprefix("~/").removeprefix("~\\").replace("/", "\\")
            out.append({"from": util.expand(str(f["from"]), vals), "to": to})
        return out


def find(start: Path | None = None) -> Project | None:
    """The nearest wjtest.toml from start (default: the current directory) upwards."""
    d = (start or Path.cwd()).resolve()
    for p in (d, *d.parents):
        f = p / FILE
        if f.is_file():
            try:
                proj = Project(p, tomllib.loads(f.read_text()))
            except tomllib.TOMLDecodeError as e:
                ui.die(f"{f}: {e}")
            for what in unknown_keys(proj.data):
                if f"{f}{what}" not in _said:
                    _said.add(f"{f}{what}")
                    ui.warn(f"{f}: {what} isn't something wjtest reads (ignored)")
            return proj
    return None


def need(start: Path | None = None) -> Project:
    p = find(start)
    if not p:
        ui.die(f"no {FILE} here or in a parent directory (run wjtest from the project's folder)")
    return p


def local_allowed(project) -> bool:
    """[targets] local: false says nothing of the project runs on this computer itself (its
    containers, --on host): only in VMs, which may be this computer's. True without it."""
    if project is None:
        return True
    v = (project.section("targets") or {}).get("local", True)
    return v is not False and str(v).lower() not in ("false", "no", "0")


def refuse_local(project, what: str) -> None:
    """ui.die when the project says local = false and `what` would run on this computer."""
    if not local_allowed(project):
        from . import ui
        ui.die(f"{what} would run on this computer, and {project.root / 'wjtest.toml'} says [targets] "
               "local = false (VMs only): name a machine instead, or remove the key to allow it")
