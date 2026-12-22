"""`wjtest run`: one command on one or more targets, recorded.

A run set is one `wjtest run`; each target is a run of its own (a record in the daemon, a
directory of results), all at once (--parallel N: at most N). Ctrl+C, the UI's Stop and
--timeout stop the command as Ctrl+C would; a second Ctrl+C (or 10 s later) ends it hard.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import secrets
import shlex
import shutil
import signal
import sys
import threading
import time
import traceback
from dataclasses import dataclass, field, replace
from pathlib import Path

from .. import config
from ..host import hostos
from .. import ui, util
from . import env as envmod
from . import options, recipes, reports, source
from . import spec as specmod
from .record import Masker, Reporter, Sink, Terminal

USAGE = """\
usage: wjtest run [<recipe>] [options] [-- <command>]

Where
  --on T[,T...]          targets: a container target (debian-13-xfce...), image:<ref>,
                         a machine (a fresh lease), an instance ref (held), or host
  --parallel N           several targets: at most N at once (default: all)
Source (default: the current directory; in git, its files that aren't ignored)
  --git URL[#REF]        a checkout of URL at REF (branch, tag, commit) instead
  --src PATH | --no-src  another directory | nothing copied in
  --mount                containers: mount the source instead of copying (the build writes into it)
  --exclude PATTERN      more to leave out (repeatable)
  --yes                  copy a big source, or run a detected command, without asking
Environment
  --packages P[,P...]    installed with the target's package manager, cached as a layer
  --setup FILE|CMD       run as root after the packages, cached with them
  --windows-setup CMD    Windows targets: PowerShell instead of --packages and --setup (cached too)
  --toolsets T[,T...]    wjtest's toolsets on each target (go, node=22.*, rust...): a tools layer, shared
  --param NAME=VALUE     a recipe's parameter ([params]) instead of its value
  --env NAME[=VALUE]     set in the run (NAME alone: this terminal's value)
  --secret NAME          like --env NAME, masked in the output and never recorded
  --cache KEY | --no-cache   build caches (default key: the source's name)
  --root                 run as root    --shell sh|bash    --no-ci (no CI=true)
  --timeout 30m          stop the run after it    --offline   no network (containers)
  --network N [--as NAME]  containers, Linux VMs: on a network that is up (wjtest network), under that name there
  --sudo                 containers: passwordless sudo for the run's user, as a desktop user has
  --check-formula F.rb   macOS: a Homebrew formula checked on the run's source (--formula-source ARCHIVE)
Outputs
  --artifacts GLOB       copy matches back (repeatable)    --reports GLOB   test reports to read
  -o, --output DIR       where the results go (default: .wjtest/runs in the repository)
  --keep [24h] | --keep-failed   leave the container or VM afterwards, for a look
  --shell-on-fail        on failure, open a shell where it ran
  --after CMD            run after the command, also when it failed or was stopped
  --windows-command CMD  Windows targets: this PowerShell instead of the command after --
  --save NAME            save these options as a recipe (~/.config/wjtest/runs.d/NAME.toml)
After the build (a recipe's [install] and [try])
  --no-try               build only    --try-on T[,T...]   try it on these machines instead
A sequence (a recipe with [[sequence]]: runs one after another, stopping at a failure)
  --part N               only its Nth run

wjtest runs [--all]                       recent runs
wjtest runs show|log [-f]|stop|again|discard|commit|rm <run>
wjtest runs recipes                       the saved recipes, and wjtest's examples
wjtest shell <run>                        a shell in a run's kept container or VM
"""

LOCAL = False
TIMED_OUT = 124            # a run stopped by its timeout that exited 0 anyway (as timeout(1) says)


def duration(text: str | None) -> float | None:
    """'90s', '30m', '2h', '1d', or seconds."""
    if text in (None, ""):
        return None
    m = re.match(r"^\s*(\d+(?:\.\d+)?)\s*([smhd]?)\s*$", str(text))
    if not m:
        ui.die(f"a duration: 90s, 30m, 2h, 1d ({text})")
    return float(m.group(1)) * {"": 1, "s": 1, "m": 60, "h": 3600, "d": 86400}[m.group(2)]


def formula_step(formula: str, source: str | None = None):
    """--check-formula's step, after the run's own: recipes/macos/check-formula.sh on the run's
    folder (a tap of its own, the formula pointed at a source archive; install, test, linkage,
    style, audit, uninstall)."""
    from .. import RECIPES
    env = {"FORMULA": formula, **({"FORMULA_SOURCE": source} if source else {})}
    text = (RECIPES / "macos" / "check-formula.sh").read_text()
    text = text.split("\n", 1)[1] if text.startswith("#!") else text     # what the log shows first: what it does
    return specmod.Step("check-formula", text, shell="sh", env=env)


def write_record(out: Path, data: dict) -> None:
    """A run's record (out/run.json). Its folder removed while it ran (.wjtest/ deleted): made
    again, with a warning, so the run still ends with its record."""
    if not out.is_dir():
        ui.warn(f"{out} was removed while the run went on: made again for its record (run.json)")
        out.mkdir(parents=True, exist_ok=True)
    (out / "run.json").write_text(json.dumps(data, indent=2, default=str) + "\n")


def _on_stop(handler) -> dict | None:
    """handler for Ctrl+C and for SIGTERM (a run stopped by kill, a service manager or an agent's
    tool ends as Ctrl+C ends it: its VMs' leases released, its containers stopped); the handlers
    it replaced, for _restore(). None off the main thread, where signals can't be handled."""
    if threading.current_thread() is not threading.main_thread():
        return None
    return {sig: signal.signal(sig, handler) for sig in (signal.SIGINT, signal.SIGTERM)}


def _restore(old: dict | None) -> None:
    for sig, h in (old or {}).items():
        signal.signal(sig, h)


def _fmt_s(s: float) -> str:
    s = int(s)
    return f"{s // 3600}h{s % 3600 // 60:02d}m" if s >= 3600 else f"{s // 60}m{s % 60:02d}s" if s >= 60 else f"{s}s"


# ---- options --------------------------------------------------------------------------------------

def parser() -> argparse.ArgumentParser:
    p = util.Parser(prog="wjtest run", add_help=False)
    p.add_argument("recipe", nargs="?")
    p.add_argument("-h", "--help", action="store_true")
    p.add_argument("--on", action="append", default=[])
    p.add_argument("--reuse", choices=["exact", "more"], default=None)
    p.add_argument("--git")
    p.add_argument("--src")
    p.add_argument("--yes", "-y", action="store_true")
    p.add_argument("--packages", action="append", default=[])
    p.add_argument("--windows-setup")
    p.add_argument("--windows-command")
    p.add_argument("--env", action="append", default=[])
    p.add_argument("--no-ci", action="store_true")
    p.add_argument("--toolsets", action="append", default=[])
    options.add_arguments(p)              # the table's (run/options.py)
    p.add_argument("--param", action="append", default=[])
    p.add_argument("--recipe-json")
    p.add_argument("--try-on", action="append", default=[])
    p.add_argument("--part", type=int)
    return p


def _attr(key: str) -> str:
    """Opts' attribute for a recipe's key (try is a Python word)."""
    return "try_" if key == "try" else key


def split_command(argv: list[str]) -> tuple[list[str], str | None]:
    """Options, and the command after `--`: one argument as it is (a shell line), several
    joined (each with spaces quoted; && and | stay operators)."""
    if "--" not in argv:
        return argv, None
    i = argv.index("--")
    words = argv[i + 1:]
    if not words:
        return argv[:i], None
    if len(words) == 1:
        return argv[:i], words[0]
    return argv[:i], " ".join(shlex.quote(w) if (" " in w or not w) else w for w in words)


@dataclass
class Opts:
    name: str = ""
    on: list[str] = field(default_factory=list)
    reuse: str | None = None            # more: an environment's layer with more will do
    parallel: int | None = None
    git: str | None = None
    src: str | None = None
    no_src: bool = False
    mount: bool = False
    exclude: list[str] = field(default_factory=list)
    yes: bool = False
    packages: object = None
    setup: str | None = None
    setup_windows: str | None = None
    env: dict[str, str] = field(default_factory=dict)
    secrets: list[str] = field(default_factory=list)
    cache: str | None = None
    no_cache: bool = False
    root: bool = False
    shell: str | None = None
    ci: bool = True
    timeout: float | None = None
    offline: bool = False
    network: str | None = None
    as_name: str | None = None
    sudo: bool = False
    check_formula: str | None = None
    formula_source: str | None = None
    artifacts: list[str] = field(default_factory=list)
    reports: list[str] = field(default_factory=list)
    output: str | None = None
    keep: float | None = None
    keep_failed: float | None = None
    shell_on_fail: bool = False
    command: str | None = None
    command_windows: str | None = None
    after: str | None = None
    save: str | None = None
    recipe: str | None = None
    # A recipe's keys: toolsets (an environment without a name), [params], [[steps]], [on_os]
    # beyond Windows' command and setup, a subdirectory, what the machine needs, and after the
    # build: [install], [try], [stages], [checks]; pack: the folder a pack's files are in.
    toolsets: list[str] = field(default_factory=list)
    params: dict[str, str] = field(default_factory=dict)
    steps: list | None = None
    on_os: dict = field(default_factory=dict)
    dir: str = ""
    needs: dict = field(default_factory=dict)
    install: dict = field(default_factory=dict)
    try_: dict = field(default_factory=dict)
    stages: dict = field(default_factory=dict)
    checks: dict = field(default_factory=dict)
    package: dict = field(default_factory=dict)   # [package]: the artifacts' check
    pack: str | None = None
    envs: dict = field(default_factory=dict)
    param_given: dict[str, str] = field(default_factory=dict)
    submodules: bool = True
    lfs: bool = False
    no_try: bool = False
    try_on: list[str] = field(default_factory=list)
    trying: dict | None = None          # a try stage's run: {file, try} (never recorded, never an option)

    def has_build(self) -> bool:
        """A command anywhere: the top level's, a system's, or steps."""
        return bool(self.command or self.command_windows or self.steps
                    or any(isinstance(v, dict) and (v.get("command") or v.get("steps")) for v in (self.on_os or {}).values()))

    def extras(self) -> dict:
        """The keys only a recipe (or --recipe-json) gives (options.EXTRAS)."""
        out = {}
        for k in options.EXTRAS:
            v = getattr(self, _attr(k))
            if k == "submodules":
                v = None if v else False
            elif k == "lfs":
                v = v or None
            if v not in (None, [], {}, ""):
                out[k] = v
        return out

    def doc(self) -> dict:
        """The run as one recipe table, for spec.for_os(): Windows' command and setup (the old
        options) inside on_os.windows."""
        oso = {k: dict(v) for k, v in (self.on_os or {}).items() if isinstance(v, dict)}
        if self.command_windows or self.setup_windows:
            win = oso.setdefault("windows", {})
            if self.command_windows:
                win["command"] = self.command_windows
            if self.setup_windows:
                win["setup"] = self.setup_windows
        return {"command": self.command, "setup": self.setup, "after": self.after, "packages": self.packages,
                "env": dict(self.env), "artifacts": list(self.artifacts), "reports": list(self.reports),
                "timeout": self.timeout, "shell": self.shell, "toolsets": list(self.toolsets), "steps": self.steps,
                "dir": self.dir, "on_os": oso, "params": dict(self.params), "package": dict(self.package)}

    def recorded(self) -> dict:
        """What `runs again` needs (no secret values; env names with their given values)."""
        return {k: v for k, v in {
            "on": self.on, "git": self.git, "src": self.src, "packages": self.packages, "env": self.env,
            "command": self.command, "command_windows": self.command_windows, "setup_windows": self.setup_windows,
            "recipe": self.recipe, "name": self.name, **options.recorded(self), **self.extras()}.items()
            if v not in (None, [], {}, False, "")}


# Every option of the table is an attribute of Opts.
assert all(o.name in Opts.__dataclass_fields__ for o in options.OPTIONS), "run/options.py names an option Opts lacks"


def to_argv(opts: dict) -> list[str]:
    """`wjtest run` options from a recorded (or the UI's) set: what `runs again` and the
    daemon's New run start."""
    a: list[str] = []
    on = opts.get("on") or []
    if on:
        a += ["--on", ",".join([on] if isinstance(on, str) else on)]
    if opts.get("git"):
        a += ["--git", opts["git"]]
    elif opts.get("src"):
        a += ["--src", opts["src"]]
    pk = opts.get("packages")
    if pk and not isinstance(pk, dict):                # per family (apt=..., brew=...): in --recipe-json
        a += ["--packages", ",".join([pk] if isinstance(pk, str) else pk)]
    for flag, key in (("--windows-setup", "setup_windows"), ("--windows-command", "command_windows")):
        if opts.get(key):
            a += [flag, str(opts[key])]
    for k, v in (opts.get("env") or {}).items():
        a += ["--env", f"{k}={v}"]
    a += options.to_argv(opts)
    ts = opts.get("toolsets") or []
    if ts:
        a += ["--toolsets", ",".join([ts] if isinstance(ts, str) else ts)]
    extra = {k: opts[k] for k in options.EXTRAS if k not in ("toolsets", "submodules") and opts.get(k)}
    if opts.get("submodules") is False:
        extra["submodules"] = False
    if isinstance(pk, dict) and pk:
        extra["packages"] = pk
    oso = extra.get("on_os")
    if oso:
        # Windows' command and setup have flags of their own (above): the rest of on_os here.
        rest = {k: {kk: vv for kk, vv in v.items() if not (k == "windows" and kk in ("command", "setup")
                                                             and opts.get(f"{kk}_windows") == vv)}
                for k, v in oso.items()}
        rest = {k: v for k, v in rest.items() if v}
        if rest:
            extra["on_os"] = rest
        else:
            extra.pop("on_os")
    if extra:
        a += ["--recipe-json", json.dumps(extra, sort_keys=True)]
    if opts.get("command"):
        a += ["--", opts["command"]]
    return a


def _packages(values: list[str]):
    out: list[str] = []
    for v in values:
        out += [x for x in re.split(r"[,\s]+", v) if x]
    return out or None


def _params(values: list[str]) -> dict[str, str]:
    out = {}
    for v in values:
        k, eq, val = v.partition("=")
        if not eq or not re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", k):
            ui.die(f"--param NAME=VALUE ({v})")
        out[k] = val
    return out


def _env(values: list[str]) -> dict[str, str]:
    out = {}
    for v in values:
        k, eq, val = v.partition("=")
        if not re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", k):
            ui.die(f"--env NAME[=VALUE] ({v})")
        out[k] = val if eq else os.environ.get(k, "")
    return out


def from_recipe(r: dict) -> Opts:
    o = Opts()
    src = r.get("source")
    if r.get("git"):
        o.git = r["git"] + (f"#{r['ref']}" if r.get("ref") else "")
    elif src:
        o.src = str(Path(src).expanduser())
    on = r.get("on") or []
    o.on = [on] if isinstance(on, str) else list(on)
    o.command = r.get("command")
    oso = r.get("on_os") or {}
    o.command_windows = (oso.get("windows") or {}).get("command")
    o.setup_windows = (oso.get("windows") or {}).get("setup")
    o.packages = r.get("packages")
    e = r.get("env") or {}
    o.env = {k: str(v) for k, v in e.items()} if isinstance(e, dict) else _env(list(e))
    options.from_recipe(o, r, duration)
    set_extras(o, r)
    if not o.pack and recipes.pack_root(r):
        o.pack = str(recipes.pack_root(r))
    for n in r.get("_notes") or []:
        ui.log(f"{r.get('_from')}: {n} (left out)")
    return o


def set_extras(o: Opts, r: dict) -> None:
    """A recipe's keys, from a recipe or --recipe-json."""
    if isinstance(r.get("packages"), dict):            # per family, as a recipe has them
        o.packages = {str(k): [str(x) for x in ([v] if isinstance(v, str) else v or [])] for k, v in r["packages"].items()}
    ts = r.get("toolsets")
    if ts:
        o.toolsets = [ts] if isinstance(ts, str) else [str(x) for x in ts]
    if r.get("params"):
        o.params = {k: str(v) for k, v in r["params"].items()}
    if r.get("steps"):
        o.steps = list(r["steps"])
    if r.get("on_os"):
        bad = specmod.check_on_os(r["on_os"], "on_os")
        if bad:
            ui.die("; ".join(bad))
        o.on_os = {k: dict(v) for k, v in r["on_os"].items()}
    for k in ("dir", "pack"):
        if r.get(k):
            setattr(o, k, str(r[k]))
    if isinstance(r.get("envs"), dict):
        o.envs = {k: v for k, v in r["envs"].items() if isinstance(v, dict)}
    if "submodules" in r:
        o.submodules = r["submodules"] is not False
    if r.get("lfs"):
        o.lfs = True
    for k in options.TABLES:
        if r.get(k):
            if not isinstance(r[k], dict):
                ui.die(f"[{k}]: a table")
            setattr(o, _attr(k), dict(r[k]))
    build = (o.stages or {}).get("build")
    if build:
        o.on = [build] if isinstance(build, str) else list(build)       # [stages] build: where it builds


def _sequence(name: str, r: dict, here: Path | None) -> list[dict]:
    try:
        return recipes.sequence_items(r, here or Path.cwd())
    except ValueError as e:
        ui.die(f"{name}: {e}")
        raise


def run_cli(argv: list[str], layout: config.Layout) -> int:
    """wjtest run: one run (run_set), or a sequence recipe's runs one after another, each its
    own run (--part N), stopping at the first that fails. The command line's other options go
    to each (--yes, --no-try, --git...); where and what to run are each run's own."""
    a = parser().parse_args(split_command(argv)[0]) if "-h" not in argv and "--help" not in argv else None
    r = None
    if a and a.recipe and a.part is None:
        here = source.repo_root(Path.cwd())
        r = recipes.find(a.recipe, here or Path.cwd())
    if not (r and r.get("sequence")):
        return run_set(parse(argv), layout)
    if split_command(argv)[1] or a.on or a.save or a.recipe_json:
        ui.die(f"{a.recipe} is a sequence: each run says where and what (leave out --on, --save, --recipe-json and the command)")
    items = _sequence(a.recipe, r, source.repo_root(Path.cwd()))
    for i, item in enumerate(items, 1):
        ui.heading(f"{a.recipe} {i} of {len(items)}: {item['name']}")
        try:
            rc = run_set(parse([*argv, "--part", str(i)]), layout)
        except ui.Fatal as e:
            if i == len(items):
                raise
            print(f"error: {e}", file=sys.stderr, flush=True)
            rc = e.code
        if rc:
            if i < len(items):
                ui.warn(f"{item['name']} failed: not started: {', '.join(x['name'] for x in items[i:])}")
            return rc
    ui.ok(f"{a.recipe}: all {len(items)} runs passed")
    return 0


def parse(argv: list[str]) -> Opts:
    argv, command = split_command(argv)
    a = parser().parse_args(argv)
    if a.help:
        print(USAGE, end="")
        raise SystemExit(0)
    o = Opts()
    if a.recipe:
        here = source.repo_root(Path.cwd())
        r = recipes.find(a.recipe, here or Path.cwd())
        if not r:
            names = ", ".join(recipes.load_all(here or Path.cwd())) or "none saved yet"
            examples = ", ".join(recipes.EXAMPLE + n for n in recipes.load_examples())
            ui.die(f"no recipe {a.recipe} ({names}{f'; examples: {examples}' if examples else ''}); "
                   "a command goes after --: wjtest run --on debian-13-xfce -- make")
        if r.get("action"):
            ui.die(f"{a.recipe} is a Start recipe ({r['action']}): the UI's Start runs it (Recipes), or wjtest open")
        part = ""
        if r.get("sequence"):
            # One run of a sequence (run_cli runs them all, each this way).
            items = _sequence(a.recipe, r, here)
            if a.part is None:
                ui.die(f"{a.recipe} is a sequence of {len(items)} runs: wjtest run {a.recipe} runs them all, --part N one")
            if not 1 <= a.part <= len(items):
                ui.die(f"--part 1 to {len(items)} ({a.recipe} has {len(items)} runs)")
            r, part = items[a.part - 1], items[a.part - 1]["name"]
        elif a.part is not None:
            ui.die(f"--part: {a.recipe} isn't a sequence")
        r = specmod.apply_params(r, _params(a.param))
        o = from_recipe(r)
        o.param_given = _params(a.param)
        o.recipe = a.recipe
        o.name = part or a.recipe.removeprefix(recipes.EXAMPLE)
    elif a.part is not None:
        ui.die("--part goes with a sequence recipe")
    # The command line over the recipe.
    if a.on:
        o.on = [t for v in a.on for t in v.split(",") if t]
    if a.reuse:
        o.reuse = a.reuse
    for k in ("git", "src"):
        if getattr(a, k) is not None:
            setattr(o, k, getattr(a, k))
    if a.git:
        o.src = None
    if a.src:
        o.git = None
    options.from_args(o, a, duration)
    o.yes = a.yes
    o.ci = not a.no_ci
    if a.packages:
        o.packages = _packages(a.packages)
    o.env.update(_env(a.env))
    if command:
        o.command = command
        o.command_windows = None
    if a.windows_command is not None:
        o.command_windows = a.windows_command or None
    if a.windows_setup is not None:
        o.setup_windows = a.windows_setup or None
    if a.recipe_json:
        try:
            extra = json.loads(a.recipe_json)
        except ValueError as e:
            ui.die(f"--recipe-json: {e}")
        if not isinstance(extra, dict):
            ui.die("--recipe-json: a table of a recipe's keys")
        if not a.recipe:
            extra = specmod.apply_params(extra, _params(a.param))
        set_extras(o, extra)
    elif a.param and not a.recipe:
        ui.die("--param goes with a recipe that has [params]")
    if command:
        # The command line's command is the build: a recipe's steps and per-system commands go.
        o.steps = None
        o.on_os = {k: {kk: vv for kk, vv in v.items() if kk not in ("command", "steps")} for k, v in o.on_os.items()}
    if a.toolsets:
        o.toolsets = [t for v in a.toolsets for t in re.split(r"[,\s]+", v) if t]
    o.try_on = [t for v in a.try_on for t in v.split(",") if t]
    if o.shell and o.shell not in ("sh", "bash"):
        ui.die("--shell sh|bash (Windows runs PowerShell)")
    for s in o.secrets:
        if s not in os.environ:
            ui.die(f"--secret {s}: not set in this terminal")
    return o


# ---- where results go ---------------------------------------------------------

def _exclude_in_git(repo: Path) -> None:
    """.wjtest/ in the repository's own .git/info/exclude (local, never committed)."""
    r = source.git(repo, "rev-parse", "--git-path", "info/exclude")
    if r.returncode != 0:
        return
    f = Path(r.stdout.strip())
    if not f.is_absolute():
        f = repo / f
    if source.git(repo, "check-ignore", "-q", ".wjtest/x").returncode == 0:
        return
    with contextlib.suppress(OSError):
        f.parent.mkdir(parents=True, exist_ok=True)
        old = f.read_text() if f.exists() else ""
        f.write_text(old + ("" if old.endswith("\n") or not old else "\n") + ".wjtest/\n")


def prune_home_runs(base: Path, days: int = 30, cap: int = 5 * 1024 ** 3) -> None:
    """$WJTEST_HOME/runs: older than `days`, or past `cap` bytes, oldest first."""
    if not base.is_dir():
        return
    sets = sorted((p for p in base.glob("*/*") if p.is_dir()), key=lambda p: p.stat().st_mtime)
    now = time.time()

    def size(p: Path) -> int:
        return sum(f.stat().st_size for f in p.rglob("*") if f.is_file())
    sizes = {p: size(p) for p in sets}
    total = sum(sizes.values())
    for p in sets:
        if now - p.stat().st_mtime > days * 86400 or total > cap:
            total -= sizes[p]
            shutil.rmtree(p, ignore_errors=True)


def results_root(o: Opts, src: source.Source, layout: config.Layout) -> Path:
    if o.output:
        return Path(o.output).expanduser().resolve()
    if src.kind == "dir" and src.root:
        from .. import project
        p = project.find(src.root)
        if p and src.root.resolve().is_relative_to(p.root.resolve()):
            return p.output / "runs"
        if src.git_root:
            _exclude_in_git(src.git_root)
            return src.git_root / ".wjtest" / "runs"
    base = layout.root / "runs"
    prune_home_runs(base)
    return base / envmod.slug(src.name)


# ---- one target -----------------------------------------------------------------------------------

class Ctx:
    """One target's run: its options, output, record and stop signals."""

    def __init__(self, o: Opts, layout, client, src, target, out: Path, rid: str, set_id: str, terminal, all_stop,
                 hard):
        self.o, self.layout, self.client, self.source, self.target = o, layout, client, src, target
        self.out, self.rid, self.set_id = out, rid, set_id
        self.name = o.name or src.name
        # This target's keys: on_os over the top level, its own names put in.
        doc = o.doc()
        eff = specmod.for_os(doc, target.os, getattr(target, "family", ""), getattr(target, "blueprint", ""))
        if target.os != "linux" and "setup" not in ((doc.get("on_os") or {}).get(target.os) or {}):
            eff.pop("setup", None)        # the top level's setup is Linux's, beside its packages
        names = specmod.builtins(target.os, getattr(target, "arch", ""), target.name, self.name)
        eff = specmod.expand(eff, specmod.target_values(eff, names, o.param_given))
        if eff.get("setup") and not eff.get("steps"):
            eff["setup"] = envmod.read_setup(eff["setup"])
        self.eff = eff
        self.steps = specmod.steps_of(eff, target.os, read=self.read_text, duration=duration)
        # The host has no layer: a step cached elsewhere runs first there (a recipe's setup, as
        # ever, doesn't: it's for a fresh machine's root).
        self.run_steps = [st for st in self.steps if not st.cache or (target.kind == "host" and not st.legacy)]
        if o.check_formula:
            if target.os == "macos":
                st = formula_step(o.check_formula, o.formula_source)
                self.steps, self.run_steps = [*self.steps, st], [*self.run_steps, st]
            else:
                ui.warn(f"{target.name}: --check-formula is for macOS targets (Homebrew's); not here")
        if target.kind == "host":
            self.steps = [st for st in self.steps if not st.cache or not st.legacy]
            for st in self.steps:
                st.cache, st.root = False, False
        setup, self.setup_files = specmod.setup_files(self.steps, target.os, self.read_bytes)
        self.packages = specmod.linux_packages(eff)
        self.setup = setup if target.os == "linux" else None
        self.setup_windows = setup if target.os == "windows" else None
        self.setup_macos = setup if target.os == "macos" else None
        self.tools = specmod.tools_request(eff, target.os)
        if o.check_formula and target.os == "macos" and "homebrew" not in {
                t.split("=")[0] for t in (self.tools or {}).get("toolsets", [])}:
            # --check-formula needs Homebrew (and so Apple's Command Line Tools): in the run's tools.
            self.tools = {"toolsets": [*(self.tools or {}).get("toolsets", []), "homebrew"],
                          "packages": (self.tools or {}).get("packages") or []}
        self.env = {k: str(v) for k, v in (eff.get("env") or {}).items()}
        t = eff.get("timeout")
        self.timeout = duration(t) if isinstance(t, str) else t
        self.mount, self.root, self.offline, self.sudo = o.mount, o.root, o.offline, o.sudo
        self.network, self.as_name = o.network, o.as_name
        self.cache_key = None if o.no_cache else (o.cache or src.name)
        self.artifacts = list(dict.fromkeys([*(eff.get("artifacts") or []), *[a for st in self.steps for a in st.artifacts]]))
        self.reports = list(dict.fromkeys([*(eff.get("reports") or []), *[r for st in self.steps for r in st.reports]])) \
            or list(reports.DEFAULT)
        self.secret_values = {s: os.environ[s] for s in o.secrets}
        self.step_shell: str | None = None
        self.step_root = False
        self.keep_s = o.keep or o.keep_failed or 24 * 3600
        self.stopping = threading.Event()
        self.all_stop, self.hard = all_stop, hard
        self.reporter = Reporter(client, rid)
        self.masker = Masker(list(self.secret_values.values()))
        out.mkdir(parents=True, exist_ok=True)
        self.sink = Sink(target.name, terminal, out / "log.txt", self.reporter, self.masker)
        self.timed_out = False
        self.t_steps: float | None = None      # when the steps began: --timeout counts from there

    def base_vars(self) -> dict[str, str]:
        v = {"WJTEST_RUN": self.rid, "WJTEST_TARGET": self.target.name, **self.defaults()}
        if self.o.ci:
            v["CI"] = "true"
        v.update(self.env)
        return v

    def env_toolsets(self) -> list[str]:
        """The toolsets of the environment the commands run in: the recipe's, and those of the
        environment its target names (each level of a combined one)."""
        out = [str(x) for x in (self.tools or {}).get("toolsets") or []]
        r = getattr(self.target, "resolved", None) or getattr(self.target, "named", None)
        for req in [*(lv.get("request") for lv in getattr(r, "levels", None) or []), getattr(r, "request", None)]:
            out += [str(x) for x in (req or {}).get("toolsets") or []]
        return list(dict.fromkeys(out))

    def defaults(self) -> dict[str, str]:
        """Variables every run has, under the recipe's env: CMake 4
        taking old projects, `cmake --build` using the target's CPUs and no more, and on Windows
        and macOS wjtest's Rust over a repository's toolchain file (the shared install can't add
        another)."""
        d = {"CMAKE_POLICY_VERSION_MINIMUM": "3.5"}
        n = self.target.cpus()
        if n:
            d["CMAKE_BUILD_PARALLEL_LEVEL"] = str(n)
        if self.target.os in ("windows", "macos") and self.target.kind != "host":
            rv = rust_toolchain(self.env_toolsets(), self.target.os)
            if rv:
                d["RUSTUP_TOOLCHAIN"] = rv
        return d

    def shell_path(self) -> str:
        return self.step_shell or self.o.shell or "sh"

    def command(self) -> str:
        """What the run is, in a line: its command, or its steps' names."""
        if self.o.trying:
            return f"try {Path(self.o.trying['file']).name}"
        steps = self.run_steps
        if len(steps) == 1 or (steps and steps[0].legacy):
            return steps[0].run
        return "steps: " + ", ".join(st.name for st in steps) if steps else ""

    def _pack_file(self, name: str) -> Path:
        """A pack's file (its folder), or src:<path> the source's; never outside them."""
        if name.startswith("src:"):
            root = self.source.root
            rel = name.removeprefix("src:")
            if not root:
                ui.die(f"{name}: the run has no source")
        else:
            root = Path(self.o.pack) if self.o.pack else None
            rel = name
            if not root:
                ui.die(f"{name}: a pack's file, and this recipe isn't in a folder (src:<path> for the source's)")
        f = (Path(root) / rel).resolve()
        if not f.is_relative_to(Path(root).resolve()):
            ui.die(f"{name}: outside {'the source' if name.startswith('src:') else 'the pack'}")
        if not f.is_file():
            ui.die(f"{name}: no such file in {'the source' if name.startswith('src:') else root}")
        return f

    def read_bytes(self, name: str) -> bytes:
        return self._pack_file(name).read_bytes()

    def read_text(self, name: str) -> str:
        return self._pack_file(name).read_text()


class TargetRun(threading.Thread):
    def __init__(self, ctx: Ctx, sem: threading.Semaphore, interactive: bool):
        super().__init__(daemon=True)
        self.ctx = ctx
        self.sem = sem
        self.interactive = interactive
        self.state = "queued"
        self.rc: int | None = None
        self.error = ""                          # why wjtest couldn't run it ("": it ran)
        self.tests: dict | None = None
        self.package_check: dict | None = None
        self.kept: dict | None = None
        self.secs = 0.0
        self.proc = None

    def record(self) -> dict:
        c, o = self.ctx, self.ctx.o
        r = {"set": c.set_id, "name": c.name, "label": f"run {c.name}", "source": c.source.record(),
             "target": c.target.describe(), "argv": [c.command()], "env": sorted(o.env),
             "secrets": sorted(o.secrets), "state": "queued", "dir": str(c.out), "options": o.recorded(),
             "job": os.environ.get("WJTEST_JOB") or None}
        if c.source.kind == "git":
            r["project"] = c.source.name + (f" ({c.source.ref})" if c.source.ref else "")
        return r

    def _watch(self, p, t_start: float, limit: float | None = None) -> None:
        """Stop, the UI's Stop, the timeouts: Ctrl+C first; hard after 10 s or a second Ctrl+C.
        --timeout (c.timeout) is the whole run's, counted from its first step (c.t_steps); limit
        is this step's own, from t_start. A step that always runs, after a timeout, has only its
        own (the run's time is up already: it would be stopped at once)."""
        c = self.ctx
        asked = None
        run_from = c.t_steps if c.t_steps is not None else t_start
        run_limit = c.timeout if not c.timed_out else None
        while p.p.poll() is None:
            now = time.time()
            if asked is None:
                if c.reporter.stop_asked.is_set() or c.all_stop.is_set():
                    c.stopping.set()
                why = (f"the step timed out after {_fmt_s(limit)}" if limit and now - t_start > limit else
                       f"timed out: the run took longer than {_fmt_s(run_limit)}" if run_limit and now - run_from > run_limit else "")
                if why and not c.stopping.is_set():
                    c.timed_out = True
                    c.stopping.set()
                    c.sink.note(why)
                if c.stopping.is_set():
                    asked = now
                    p.interrupt()
            elif now - asked > 10 or c.hard.is_set():
                p.kill()
                c.target.stop_hard(c)
                return
            time.sleep(0.3)

    def _command(self, command: str, limit: float | None = None) -> int:
        c = self.ctx
        p = c.target.proc(c, command)
        self.proc = p
        w = threading.Thread(target=self._watch, args=(p, time.time(), limit), daemon=True)
        w.start()
        rc = p.pump(c.sink)
        w.join(1)
        return rc

    def _steps(self, phases: dict[str, float]) -> int:
        """The steps in order, each its own process. The first failure stops the ones after it,
        except those that always run (after); a step with continue = true fails the run at the
        end instead. A recipe's command and after: as they always ran."""
        c = self.ctx
        if c.o.trying:
            return self._try()
        failed = soft = 0
        for st in c.run_steps:
            stopped = c.stopping.is_set()
            if (failed or stopped) and not st.always:
                if not st.legacy:
                    c.sink.note(f"{st.name}: not run ({'stopped' if stopped else 'a step before it failed'})")
                continue
            text, shell = specmod.command_for(st, c.target.os)
            if "wjtest-bundle" in st.run:
                text = self._bundle() + text
            if st.legacy:
                c.sink.note(f"after: $ {st.run}" if st.name == "after" else f"$ {st.run}")
            else:
                c.sink.note(f"step {st.name}" + (f" ({st.shell})" if st.shell else "") + f": $ {st.first_line()}")
            c.reporter.update(status="after" if st.name == "after" else "running" if st.legacy else st.name)
            if st.always and stopped:
                c.stopping.clear()
            c.step_shell, c.step_root = shell, st.root
            t = time.time()
            try:
                rc = self._command(text, st.timeout)
            finally:
                c.step_shell, c.step_root = None, False
                if st.always and stopped:
                    c.stopping.set()
            phases[st.name] = round(time.time() - t, 1)
            if st.legacy and st.name == "after":
                continue                                   # after's own status never decided a run
            if rc != 0:
                if st.cont:
                    soft = soft or rc
                    c.sink.note(f"{st.name} failed (exit {rc}); the next steps run (continue = true)")
                elif not failed:
                    failed = rc
                    if not st.legacy:
                        c.sink.note(f"{st.name} failed (exit {rc})")
        return failed or soft

    def _try(self) -> int:
        """The try stage's work: what the build made, installed on this
        plain machine and started, as installcheck's I1-I5."""
        from ..checks import installcheck
        c = self.ctx
        f = Path(c.o.trying["file"])
        c.reporter.update(status="trying")
        c.sink.note(f"try: {f.name} from {c.o.trying.get('built_on') or 'the build'}")
        from .targets import NodeAndroid
        if isinstance(c.target, NodeAndroid):
            return self._command(c.target.try_command(c))      # tried by the node's own wjtest
        if c.target.os == "android":
            from ..checks import androidtry
            return androidtry.check(c.target.dev, str(f), f.name, c.out, c.target.device,
                                    c.o.trying["try"], log=c.sink.note)
        return installcheck.check(c.target.vm, c.layout, str(f), f.name, f"~/Downloads/{f.name}", c.out,
                                  c.o.trying["try"], log=c.sink.note)

    def _bundle(self) -> str:
        """wjtest-bundle, for a command that names it: on Windows a
        PowerShell function before the command; elsewhere a file on its PATH (scripts it runs see
        it too), with what a fresh machine of the target has (Linux)."""
        from ..checks import pkgcheck
        here = Path(__file__).resolve().parent.parent / "recipes" / "bundle"
        c = self.ctx
        if c.target.os == "windows":
            return (here / "bundle.ps1").read_text() + "\n"
        # Its folder goes when the step's shell ends (a real computer keeps no litter).
        out = ('wjtest_b=$(mktemp -d) && trap \'rm -rf "$wjtest_b"\' EXIT && cat > "$wjtest_b/wjtest-bundle" <<\'WJTEST_BUNDLE_EOF\'\n#!/bin/sh\n'
               + (here / "bundle.sh").read_text() + "WJTEST_BUNDLE_EOF\n"
               'chmod +x "$wjtest_b/wjtest-bundle"; export PATH="$wjtest_b:$PATH"\n')
        if c.target.os == "linux":
            out += f"export WJTEST_BUNDLE_NEVER={shlex.quote(pkgcheck.NEVER_BUNDLE_LINUX.pattern)}\n"
            t = c.target
            libs = pkgcheck.image_libraries(t.e, t.base) if t.kind == "container" and getattr(t, "target", None) \
                and getattr(t, "e", None) else None
            if libs:
                out += ('cat > "$wjtest_b/have.txt" <<\'WJTEST_BUNDLE_EOF\'\n' + "\n".join(sorted(libs))
                        + '\nWJTEST_BUNDLE_EOF\nexport WJTEST_BUNDLE_HAVE="$wjtest_b/have.txt"\n')
            else:
                out += f"export WJTEST_BUNDLE_DESKTOP={shlex.quote(pkgcheck.DESKTOP_LINUX.pattern)}\n"
        return out

    def _package_check(self, artifacts: list[dict]) -> dict | None:
        """What the artifacts link that a fresh machine wouldn't have:
        said in the log; with [package] check = "fail", a gap fails the run."""
        c = self.ctx
        p = c.eff.get("package") or {}
        mode = p.get("check", "warn")
        if mode in (False, "off", "false", "no") or not artifacts or c.o.trying:
            return None
        root = c.out / "artifacts"
        if not root.is_dir():
            return None
        from ..checks import pkgcheck
        t = c.target
        libs, basis = None, ""
        if t.kind == "container" and getattr(t, "target", None) and getattr(t, "e", None):
            libs = pkgcheck.image_libraries(t.e, t.base)     # the target's own image: a fresh machine of it
            basis = f"a fresh {t.target}" if libs is not None else ""
        try:
            r = pkgcheck.check(root, linux_libs=libs, linux_basis=basis, ignore=[str(x) for x in p.get("ignore") or []],
                               work=c.out)
        except Exception as e:  # noqa: BLE001 - a check that breaks doesn't fail the run
            c.sink.note(f"package: not checked ({type(e).__name__}: {e})")
            c.sink.log_only(traceback.format_exc())
            return None
        for line in pkgcheck.describe(r):
            c.sink.note(line)
        r["mode"] = "fail" if mode == "fail" else "warn"
        if r["missing"] and mode == "fail":
            r["failed"] = True
            c.sink.note("package: the run fails ([package] check = \"fail\")")
        return r

    def run(self) -> None:
        c = self.ctx
        phases: dict[str, float] = {}
        artifacts: list[dict] = []
        t0 = time.time()
        c.reporter.create(self.record())
        with self.sem:
            try:
                if c.all_stop.is_set():
                    raise ui.Fatal("stopped before it started")
                c.reporter.update(status="environment")
                c.target.start(c)
                phases["environment"] = round(time.time() - t0, 1)
                if c.all_stop.is_set() or c.reporter.stop_asked.is_set():
                    raise ui.Fatal("stopped")
                c.reporter.update(state="running", status="running", target=c.target.describe(), started=time.time())
                c.target.status("running")
                c.target.mark(c)
                c.t_steps = time.time()
                self.rc = self._steps(phases)
                t2 = time.time()
                c.target.status("copying results")
                c.reporter.update(status="results")
                artifacts, reps = c.target.collect(c)
                self.artifacts = artifacts
                self.package_check = self._package_check(artifacts)
                if (self.package_check or {}).get("failed") and self.rc == 0:
                    self.rc = 1
                phases["results"] = round(time.time() - t2, 1)
                self.tests = reports.summarize(reps)
                if self.tests:
                    (c.out / "reports").mkdir(exist_ok=True)
                    (c.out / "reports" / "summary.json").write_text(json.dumps(self.tests, indent=2) + "\n")
                    c.sink.note(reports.describe(self.tests))
                if c.timed_out and self.rc == 0:
                    self.rc = TIMED_OUT          # interrupted, whatever it said on its way out
                self.state = ("failed" if c.timed_out else "cancelled" if c.stopping.is_set() else
                              "done" if self.rc == 0 else "failed")
                if self.state == "failed" and c.o.shell_on_fail and self.interactive and sys.stdin.isatty():
                    ui.log(f"{c.target.name}: failed; a shell where it ran (exit it to finish)")
                    c.target.shell(c)
            except ui.Fatal as e:
                c.sink.note(f"error: {e}")
                ui.bad(f"{c.target.name}: {e}")
                self.state = "cancelled" if c.stopping.is_set() or c.all_stop.is_set() else "failed"
                self.rc = self.rc if self.rc not in (None, 0) else e.code     # wjtest's own failure, or busy
                self.error = str(e)
            except Exception as e:  # noqa: BLE001 - one target's failure doesn't take the set down
                c.sink.note(f"error: {type(e).__name__}: {e}")
                c.sink.log_only(traceback.format_exc())
                ui.bad(f"{c.target.name}: {type(e).__name__}: {e}")
                self.state, self.rc, self.error = "failed", ui.ERROR, f"{type(e).__name__}: {e}"
            finally:
                keep = bool(c.o.keep) or (bool(c.o.keep_failed) and self.state != "done")
                try:
                    self.kept = c.target.finish(c, keep)
                except Exception as e:  # noqa: BLE001
                    ui.warn(f"{c.target.name}: cleaning up: {e}")
                if self.kept:
                    c.sink.note(f"kept for a look: {kept_line(c.rid, self.kept)}")
                self.secs = time.time() - t0
                c.target.status(f"{self.state}" + (f": {reports.describe(self.tests)}" if self.tests else ""), 100)
                c.sink.close()
                fields = {"state": self.state, "rc": self.rc, "tests": self.tests,
                          "failures": (self.tests or {}).get("failures", []), "artifacts": artifacts[:500],
                          "kept": self.kept, "phases": phases, "ended": time.time(), "status": self.state,
                          **({"package_check": self.package_check} if self.package_check else {}),
                          "target": c.target.describe()}
                write_record(c.out, {**self.record(), **fields, "id": c.rid})
                c.reporter.close(**fields)


def rust_toolchain(toolsets: list[str], os_: str) -> str | None:
    """The toolchain wjtest's rust toolset installs on Windows or macOS (its pinned version, or
    the catalog's); None without it, or pinned to a pattern."""
    from .. import toolsets as tsmod
    pins = [t.partition("=")[2] for t in toolsets if t.split("=")[0] == "rust"]
    if not pins:
        return None
    if pins[0]:
        return pins[0] if re.fullmatch(r"\d+\.\d+(\.\d+)?", pins[0]) else None
    v = str((tsmod.entry("rust", os_) or {}).get("version") or "")
    return v or None


def kept_line(rid: str, kept: dict) -> str:
    if kept.get("kind") == "container":
        return f"wjtest shell {rid}; wjtest runs discard {rid}"
    return f"wjtest ssh {kept.get('ref')}; wjtest runs discard {rid}"


# ---- a run set ------------------------------------------------------------------------------------

def resolve_source(o: Opts, layout: config.Layout, work: Path) -> source.Source:
    if o.no_src:
        return source.none()
    if o.git:
        return source.from_git(layout, o.git, work, o.exclude, submodules=o.submodules, lfs=o.lfs)
    return source.from_dir(Path(o.src).expanduser() if o.src else Path.cwd(), o.exclude)


def ask_command(o: Opts, src: source.Source) -> None:
    """No command and no recipe: a recipe for this directory, else the detected command."""
    if o.has_build():
        return
    if src.kind == "dir" and src.root and not o.recipe:
        hits = recipes.for_dir(src.root, src.git_root)
        if hits:
            pick = hits[0]
            if len(hits) > 1 or not o.yes:
                if not sys.stdin.isatty():
                    ui.die(f"recipes for this directory: {', '.join(hits)} (wjtest run {hits[0]})")
                ans = input(f"Run the recipe {pick}? [Y/n/name] ").strip()
                if ans.lower() in ("n", "no"):
                    pick = None
                elif ans and ans in hits:
                    pick = ans
            if pick:
                r = from_recipe(recipes.find(pick, src.git_root))
                for k in ("on", "command", "command_windows", "after", "artifacts", "reports", "packages", "setup",
                          "cache", "env", "secrets", "setup_windows", "toolsets", "params", "steps", "on_os", "dir",
                          "needs", "install", "try_", "stages", "checks", "pack"):
                    if not getattr(o, k):
                        setattr(o, k, getattr(r, k))
                o.recipe = o.name = pick
                if o.has_build():
                    return
    d = recipes.detect(src.root)
    if not d:
        ui.die("which command? wjtest run --on <target> -- '<command>'")
    if d.get("compose"):
        ui.die(f"{d['why']}: a project whose tests start containers runs on the host (--on host) or in a VM with "
               f"--packages docker; give the command after --")
    msg = f"{d['why']}: {d['command']}" + (f"  (packages: {', '.join(d['packages'])})" if not o.packages else "")
    if not o.yes:
        if not sys.stdin.isatty():
            ui.die(f"detected {msg}; run it with --yes, or give the command after --")
        ans = input(f"Detected {msg}\nRun it? [Y/n] ").strip().lower()
        if ans in ("n", "no"):
            ui.die("give the command after --: wjtest run --on <target> -- '<command>'")
    o.command = d["command"]
    o.packages = o.packages or d["packages"]
    if d.get("reports"):
        o.reports = o.reports or d["reports"]


def run_set(o: Opts, layout: config.Layout) -> int:
    from .targets import check_needs, resolve, with_tools
    if not o.on:
        ui.die("where? --on <target>[,<target>...] (host, a container target, image:<ref>, a machine)")
    work = layout.root / "src-work" / ("w-" + secrets.token_hex(4))
    src = resolve_source(o, layout, work)
    try:
        ask_command(o, src)
        if not o.has_build():
            ui.die("which command? wjtest run --on <target> -- '<command>'")
        from .. import project as projmod
        proj = projmod.find()
        if o.envs:
            proj = specmod.WithEnvs(proj, o.envs)          # a recipe's own [envs] (a wjtest.toml read as one)
        if o.as_name and not o.network or o.network and o.offline:
            ui.die("--as: its name on a network (--network)" if not o.network else "--network and --offline: one of them", code=ui.USAGE)
        reuse = (o.reuse or (proj.section("targets").get("reuse") if proj else None) or "exact") == "more"
        targets = [resolve(t, layout, reuse=reuse, project=proj) for t in dict.fromkeys(o.on)]
        for t in targets:
            if t.kind == "android":
                ui.die(f"{t.spec}: an Android device runs an app a build made, it doesn't build one: build on a "
                       f"Linux target and try it there ([stages] try = [\"{t.spec}\"], or --try-on {t.spec})", code=ui.USAGE)
            if o.network and (t.kind not in ("container", "vm") or t.kind == "container" and getattr(t, "node", None)):
                ui.die(f"--network: for a container of this computer or a VM, and {t.spec} is neither", code=ui.USAGE)
            if t.kind in ("host", "container") and not getattr(t, "node", None):     # this computer's
                projmod.refuse_local(proj, f"--on {t.spec}" if getattr(t, "spec", None) else f"a {t.kind} target")
        # The source is copied (a node's computer too: sent there).
        if src.root and any(t.kind != "host" or getattr(t, "node", None) for t in targets) and not (o.mount and all(t.kind == "container"
                                                                                       for t in targets)):
            src.check_size(o.yes)
        if o.mount and src.kind == "dir":
            ui.warn("--mount: the build writes into the source tree")
        if o.save:
            r = {"source": str(src.root) if src.kind == "dir" else None, "git": src.url or None,
                 "ref": src.ref or None, **{k: v for k, v in o.recorded().items()
                                            if k not in ("src", "git", "name", "recipe", "command_windows",
                                                         "setup_windows", "pack")}}
            win = {k: v for k, v in (("setup", o.setup_windows), ("command", o.command_windows)) if v}
            if win:
                r["on_os"] = {**(r.get("on_os") or {}), "windows": {**(r.get("on_os") or {}).get("windows", {}), **win}}
            if "timeout" in r:
                r["timeout"] = f"{int(r['timeout'])}s"
            ui.log(f"saved as {recipes.save(o.save, r)} (wjtest run {o.save})")
            o.name = o.name or o.save

        client = None
        if not LOCAL:
            from ..client import Client
            client = Client(layout).ensure()
        set_id = time.strftime("%Y%m%d-%H%M%S") + "-" + secrets.token_hex(2)
        root = results_root(o, src, layout) / set_id
        terminal = Terminal(prefixed=len(targets) > 1)
        all_stop, hard = threading.Event(), threading.Event()
        sem = threading.Semaphore(max(1, o.parallel or len(targets)))
        runs = []
        for t in targets:
            rid = "r-" + secrets.token_hex(3)
            out = root / envmod.slug(t.name) if len(targets) > 1 else root
            bad = check_needs(t, o.needs)
            if bad:
                ui.die(f"{t.name} doesn't have what {o.name or 'the recipe'} needs: {'; '.join(bad)} "
                       "(wjtest vm set to give it more, or another machine)")
            ctx = Ctx(o, layout, client, src, t, out, rid, set_id, terminal, all_stop, hard)
            ctx.target = with_tools(t, ctx, layout, proj)
            runs.append(TargetRun(ctx, sem, interactive=len(targets) == 1))
        licences_first(o, runs, layout, proj)
        ui.log(f"run {set_id}: {src.name} on {', '.join(t.name for t in targets)}"
               + (f" ({src.info['commit']}{'+changes' if src.info.get('dirty') else ''})" if src.info.get("commit")
                  else ""))

        def on_int(*_):
            if all_stop.is_set():
                hard.set()
                ui.warn("stopping now")
                return
            all_stop.set()
            ui.warn("stopping (Ctrl+C again to end it at once)")
        old = _on_stop(on_int)
        def drive(rs: list) -> None:
            for r in rs:
                r.start()
            for r in rs:
                while r.is_alive():
                    r.join(0.3)
        try:
            drive(runs)
            if (o.try_ or o.install or o.try_on) and not o.no_try and not all_stop.is_set():
                tries = []
                for t, f, spec, built in plan_tries(o, runs, layout, proj):
                    rid = "r-" + secrets.token_hex(3)
                    to = replace(o, command=None, command_windows=None, steps=None, setup=None, setup_windows=None,
                                 after=None, packages=None, toolsets=[], on_os={}, artifacts=[], reports=[], no_src=True,
                                 name=f"{o.name or src.name} try", trying={"file": str(f), "try": spec, "built_on": built})
                    ctx = Ctx(to, layout, client, source.none(), t, root / f"try-{envmod.slug(t.name)}", rid, set_id,
                              terminal, all_stop, hard)
                    tries.append(TargetRun(ctx, sem, interactive=False))
                if tries:
                    ui.log(f"try: {', '.join(r.ctx.target.name for r in tries)}")
                    drive(tries)
                    runs += tries
        finally:
            _restore(old)
        print()
        first_bad = 0
        for r in runs:
            line = f"{r.ctx.target.name:<16} {r.state:<9} {_fmt_s(r.secs):>7}"
            if r.tests:
                line += "  " + reports.describe(r.tests)
            elif r.rc not in (None, 0):
                line += f"  exit {r.rc}"
            (ui.ok if r.state == "done" else ui.meh if r.state == "cancelled" else ui.bad)(line)
            if r.tests and r.tests.get("failures"):
                for f in r.tests["failures"][:10]:
                    print(f"    {f}", flush=True)
            if r.kept:
                print(f"    kept: {kept_line(r.ctx.rid, r.kept)}", flush=True)
            if r.state != "done" and not first_bad:
                first_bad = r.rc or 1
        ui.emit({"set": set_id, "dir": str(root), "source": src.name, "runs": [
            {"id": r.ctx.rid, "target": r.ctx.target.name, "state": r.state, "rc": r.rc, "error": r.error or None, "seconds": round(r.secs or 0, 1),
             "tests": r.tests, "kept": r.kept, "log": str(r.ctx.out / "log.txt"),
             **({"log_tail": log_tail(r.ctx.out / "log.txt")} if r.state not in ("done", "cancelled") else {})} for r in runs]})
        ui.log(f"results: {root}" + ("" if LOCAL else "  (wjtest runs; the UI's Activity page)"))
        from .. import project, reporting
        reporting.finish(root, "run", project.find(src.root) if src.kind == "dir" and src.root else None,
                         command=o.command or "")
        return 130 if all_stop.is_set() and first_bad else first_bad
    finally:
        shutil.rmtree(work, ignore_errors=True)


def log_tail(f: Path, lines: int = 40, chars: int = 4000) -> str:
    """The end of a run's log, as an agent reads why it failed (the whole log: wjtest runs log <id>)."""
    from .record import ANSI
    try:
        with open(f, "rb") as fh:
            fh.seek(0, 2)
            fh.seek(max(0, fh.tell() - chars * 4))
            text = ANSI.sub(b"", fh.read()).decode(errors="replace")
    except OSError:
        return ""
    return "\n".join(text.splitlines()[-lines:])[-chars:]


# ---- the try stage ----------------------------------------------------------------------------------

def _per_os(v, os_: str):
    """A [try] value for one system: as it is, or its table's entry for the system."""
    return v.get(os_) if isinstance(v, dict) else v


def try_spec(o: Opts, os_: str, values: dict[str, str]):
    """installcheck.Try for one system, from [try] and [install] ({name}s put in)."""
    from ..checks import installcheck, products
    t = o.try_ or {}
    args = _per_os(t.get("args"), os_) or []
    wait = _per_os(t.get("wait"), os_)
    env = _per_os(t.get("env"), os_) or {}
    if not isinstance(env, dict) or not all(re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", str(k)) for k in env):
        ui.die("[try] env: a table of NAME = \"value\" (or one per system: env = { macos = { ... } })")
    return installcheck.Try(
        env={str(k): specmod.expand(str(v), values) for k, v in env.items()},
        app=specmod.expand(str(_per_os(t.get("app"), os_) or ""), values),
        args=[specmod.expand(str(a), values) for a in ([args] if isinstance(args, str) else args)],
        window=specmod.expand(str(_per_os(t.get("window"), os_) or ""), values),
        wait_s=(duration(wait) if isinstance(wait, str) else float(wait)) if wait else installcheck.WAIT_S,
        screenshot=t.get("screenshot", True) is not False,
        software_gl=bool(_per_os(t.get("software_gl"), os_)),
        install_args=products.install_spec(o.install, os_).get("args", ""))


def licences_first(o: Opts, runs: list, layout, project) -> None:
    """The licences the run's targets and its try machines need (their environments' toolsets),
    asked for at the terminal before anything starts (licenses.ask_ahead), not by one target
    halfway while the others go on."""
    from .. import licenses, toolsets
    from .targets import VM, AndroidHost, Container, Host, NodeHost, resolve
    want: list[str] = []

    def add(t) -> None:
        reqs = []
        if isinstance(t, (NodeHost, AndroidHost)):
            want.extend(t.licences())           # (a node uses this computer's acceptances)
            return
        if isinstance(t, Host):
            try:
                req = t.request()
            except ui.Fatal:
                req = None                        # its start says why
            if req:
                from .. import hostenvs
                want.extend(hostenvs.licences_needed(req, layout))
            return
        if isinstance(t, VM) and t.named:
            reqs = [t.named.request or {}, *t.named.below]
        elif isinstance(t, Container) and getattr(t, "resolved", None):
            reqs = [t.resolved.request or {}, *[lv.get("request") or {} for lv in t.resolved.levels or []]]
        ids = [x for r in reqs for x in (r.get("toolsets") or [])]
        want.extend(toolsets.needs_licences(ids, t.os if t.os in toolsets.SYSTEMS else ""))
    for r in runs:
        add(r.ctx.target)
    if (o.try_ or o.install or o.try_on) and not o.no_try:
        for spec in dict.fromkeys(list(o.try_on) or list((o.stages or {}).get("try") or [])):
            try:
                add(resolve(spec, layout, project=project))
            except ui.Fatal:
                pass                      # plan_tries says why, when it comes to it
    if want:
        licenses.ask_ahead(want)


def plan_tries(o: Opts, runs: list, layout, project) -> list[tuple]:
    """(target, file, Try, built on) for each try machine: --try-on, else [stages] try, else
    the plain machines the build ran on (fresh, without its toolsets: proving the installer
    brings what the app needs is the point). Each gets what a build on its system made
    ([stages] from = { windows = "linux" }: a cross-build's), picked by [install]. An Android
    device (android-35@vm:<machine>, android-35@host) takes an APK any of the builds made
    ([install] android)."""
    from ..checks import products
    from .targets import VM, AndroidHost, NodeAndroid, resolve
    specs = list(o.try_on) or list((o.stages or {}).get("try") or [])
    if not specs:
        apk = bool((o.install or {}).get("android"))
        for r in runs:
            t = r.ctx.target
            if apk:
                # An APK ([install] android): on a device of the computer it was built on, the
                # build and the device together (a node's build: that node's device).
                from ..mobile import android
                device = f"android-{android.DEFAULT_API}@host"
                specs.append(f"{t.node}/{device}" if getattr(t, "node", None) else device)
            if apk and not set(o.install) - {"android"}:
                continue                                  # nothing else to install anywhere
            if isinstance(t, VM) and not t.physical and not t.instance:
                specs.append(f"vm:{t.node + '/' if t.node else ''}{t.machine}")
            else:
                ui.log(f"try: not on {t.name} (a {t.kind}: tries go on machines, fresh)")
    frm = (o.stages or {}).get("from") or {}
    built_for = {r.ctx.target.os for r in runs}
    typed = bool(o.try_on)              # machines the user named: each skipped one is said
    out = []

    def not_built(spec: str, os_: str) -> None:
        # A machine of a system nothing here was built for: a recipe's [stages] try names one of
        # each, and this run built for some, so the others are quietly not its to try.
        if typed:
            ui.warn(f"try on {spec}: nothing in this run was built for {frm.get(os_, os_)}"
                    + (f" (its {os_} builds come from {frm[os_]})" if os_ in frm else ""))
    for spec in dict.fromkeys(specs):
        guess = "windows" if "windows" in spec else "macos" if "macos" in spec else ""
        if guess and frm.get(guess, guess) not in built_for:
            not_built(spec, guess)
            continue
        try:
            t = resolve(spec, layout, project=project)
        except ui.Fatal as e:
            ui.warn(f"try on {spec}: {e}")
            continue
        if not isinstance(t, (AndroidHost, NodeAndroid)) and (not isinstance(t, VM) or t.physical):
            ui.warn(f"try on {spec}: tries go on machines wjtest leases fresh (not {t.kind}s)")
            continue
        # An APK is the same whatever built it: an Android device takes any system's build.
        oses = [frm.get(t.os, t.os)] if t.os != "android" or "android" in frm else sorted(built_for)
        if not set(oses) & built_for:
            not_built(spec, t.os)
            continue
        values = specmod.target_values(specmod.for_os(o.doc(), t.os), specmod.builtins(t.os, t.arch, t.name, o.name or ""),
                                       o.param_given)
        pattern = specmod.expand(products.install_spec(o.install, t.os).get("file", ""), values)
        got = None
        for r in runs:
            if r.state != "done" or r.ctx.target.os not in oses:
                continue
            rel = products.pick([a["path"] for a in getattr(r, "artifacts", []) or []], t.os, pattern)
            if rel:
                got = (r.ctx.out / "artifacts" / rel, r.ctx.target.name)
                break
        if not got:
            ui.warn(f"try on {t.name}: nothing a {'/'.join(oses)} build made fits"
                    + (f" [install] {t.os} = {pattern!r}" if pattern else f" ({', '.join(products.PREFERRED[t.os])})"))
            continue
        out.append((t, got[0], try_spec(o, t.os, values), got[1]))
    return out


# ---- wjtest runs ----------------------------------------------------------------------------------

def _client(layout):
    from ..client import Client
    return Client(layout).ensure()


def _get(c, rid: str) -> dict:
    from ..client import DaemonError
    try:
        return c.request("GET", f"/runs/{rid}")
    except DaemonError as e:
        ui.die(e.args[0])


def show_recipe(name: str, r: dict) -> None:
    """What a recipe does, step by step, on each system: shown before a pack repository's
    recipes first run (wjtest recipes add) and by wjtest recipes show."""
    print(f"{name}: {r.get('description') or ''}  ({r.get('_from')})")
    src = r.get("git") or r.get("source")
    if src:
        print(f"  source  {src}" + (f" @ {r['ref']}" if r.get("ref") else ""))
    if r.get("on"):
        print(f"  on      {', '.join([r['on']] if isinstance(r['on'], str) else r['on'])}")
    if r.get("_extends"):
        print(f"  extends {r['_extends']}")
    for os_ in specmod.OSES:
        eff = specmod.for_os(r, os_)
        if os_ != "linux" and "setup" not in ((r.get("on_os") or {}).get(os_) or {}):
            eff.pop("setup", None)
        try:
            steps = specmod.steps_of(eff, os_, read=lambda p: f"(the pack's {p})")
        except ui.Fatal as e:
            print(f"  {os_:<7} {e}")
            continue
        ts = eff.get("toolsets")
        if not steps and not ts:
            continue
        print(f"  {os_}" + (f": toolsets {', '.join(ts)}" if ts else ""))
        for st in steps:
            print(f"    {st.name:<12} {'(layer) ' if st.cache else ''}{st.shell:<6} {st.first_line()}")
    files = recipes.pack_files(r)
    if files:
        print(f"  files   {', '.join(files[:12])}{' ...' if len(files) > 12 else ''}")
    for n in r.get("_notes") or []:
        print(f"  note    {n}")


def recipes_command(argv: list[str]) -> int:
    """wjtest recipes: the recipes, and pack repositories."""
    sub = argv[0] if argv else "list"
    rest = argv[1:]
    if sub == "add":
        if not rest:
            ui.die("wjtest recipes add <git URL> [--name NAME]")
        name = rest[rest.index("--name") + 1] if "--name" in rest and rest.index("--name") + 1 < len(rest) else None
        name, got = recipes.add_repo(rest[0], name)
        ui.ok(f"added {name}: {len(got)} recipes, run as {name}:<recipe>. What each does (nothing of it runs on "
              "this computer; its steps run in machines and containers):")
        for k, r in got.items():
            show_recipe(k, recipes.extend(r))
        return 0
    if sub == "update":
        for n in rest or list(recipes.repos()):
            recipes.update_repo(n)
            ui.ok(f"{n} updated")
        return 0
    if sub in ("remove", "rm"):
        for n in rest:
            recipes.remove_repo(n)
            ui.ok(f"{n} removed")
        return 0
    if sub == "show":
        if not rest:
            ui.die("wjtest recipes show <name>")
        r = recipes.find(rest[0], source.repo_root(Path.cwd()))
        if not r:
            ui.die(f"no recipe {rest[0]} (wjtest recipes)")
        show_recipe(rest[0], r)
        return 0
    if sub != "list":
        ui.die("wjtest recipes [list] | add URL [--name N] | update [NAME] | remove NAME | show NAME")
    rc = runs_command(["recipes"], None)
    rp = recipes.repos()
    if rp:
        print("\npack repositories:")
        for n, url in rp.items():
            print(f"{n:<24} {url}")
    tp = recipes.load_templates()
    if tp:
        print("\ntemplates (extends = \"template:<name>\"):")
        for n, t in tp.items():
            print(f"{recipes.TEMPLATE + n:<24} {t.get('description', '')}")
    return rc


def runs_command(argv: list[str], layout: config.Layout) -> int:
    from ..client import DaemonError
    sub = argv[0] if argv and not argv[0].startswith("-") else "list"
    rest = argv[1:] if argv and not argv[0].startswith("-") else argv
    if sub == "recipes":
        rs = recipes.load_all(source.repo_root(Path.cwd()))
        if not rs:
            print(f"no recipes yet (wjtest run ... --save NAME; {recipes.recipes_dir()})")
        for name, r in rs.items():
            on = r.get("on") or []
            if r.get("sequence"):
                runs = " → ".join(str(x.get("name") or x.get("run") or "?") for x in r["sequence"] if isinstance(x, dict))
                print(f"{name:<24} {'sequence: ' + runs:<28} {r.get('description') or ''}")
            else:
                print(f"{name:<24} {', '.join([on] if isinstance(on, str) else on):<28} {r.get('description') or r.get('command', '')}")
            print(f"{'':<24} {r['_from']}")
        ex = recipes.load_examples()
        if ex:
            print("\nexamples (wjtest's own; the UI's Start › Examples):")
        for name, r in ex.items():
            targets = [t["on"] for t in r["_example"].get("targets", [])]
            print(f"{recipes.EXAMPLE + name:<24} {r.get('description', '')}")
            print(f"{'':<24} on: {', '.join(targets)}")
        return 0
    c = _client(layout)
    if sub == "list":
        limit = 200 if "--all" in rest else 25
        for r in reversed(c.request("GET", f"/runs?limit={limit}")):
            when = time.strftime("%m-%d %H:%M", time.localtime(r["created"]))
            secs = (r.get("ended") or time.time()) - (r.get("started") or r["created"])
            tests = reports.describe(r.get("tests")) if r.get("tests") else (
                f"exit {r['rc']}" if r.get("rc") not in (None, 0) else "")
            print(f"{r['id']:<10} {when}  {r['state']:<9} {(r.get('target') or {}).get('name', ''):<16} "
                  f"{r.get('name', ''):<20} {_fmt_s(secs):>7}  {tests}")
        return 0
    if not rest:
        ui.die(f"wjtest runs {sub} <run>")
    rid = rest[0]
    if sub == "show":
        ui.emit(rec := _get(c, rid))
        print(json.dumps(rec, indent=2))
        return 0
    if sub == "log":
        follow = "-f" in rest[1:] or "--follow" in rest[1:]
        out = sys.stdout.buffer
        for chunk in c.stream(f"/runs/{rid}/log" + ("?follow=1" if follow else "")):
            out.write(chunk)
            out.flush()
        return 0
    if sub in ("stop", "rm"):
        r = _get(c, rid)
        if sub == "stop" and r["state"] not in ("queued", "running"):
            ui.die(f"{rid} has ended ({r['state']})")
        if sub == "rm" and r["state"] in ("queued", "running"):
            ui.die(f"{rid} is running (wjtest runs stop {rid})")
        try:
            c.request("DELETE", f"/runs/{rid}")
        except DaemonError as e:
            ui.die(e.args[0])
        ui.log(f"{rid}: {'asked to stop' if sub == 'stop' else 'deleted (its directory stays)'}")
        return 0
    if sub == "discard":
        try:
            c.request("POST", f"/runs/{rid}/discard")
        except DaemonError as e:
            ui.die(e.args[0])
        ui.log(f"{rid}: what it kept is gone")
        return 0
    if sub == "commit":
        tag = commit_kept(_get(c, rid))
        ui.log(f"{tag}: the kept container as it is now (docker run -it {tag}; docker rmi {tag})")
        return 0
    if sub == "again":
        r = _get(c, rid)
        opts = r.get("options") or {}
        if not opts:
            ui.die(f"{rid} has no options recorded")
        o = Opts(**{k: v for k, v in opts.items() if k in Opts.__dataclass_fields__})
        if o.src and not Path(o.src).is_dir() and not o.git:
            ui.die(f"{rid}'s source {o.src} isn't here any more")
        if not o.src and not o.git and not o.no_src:
            o.src = (r.get("source") or {}).get("path")
        for s in o.secrets:
            if s not in os.environ:
                ui.die(f"{rid} used the secret {s}: set it in this terminal first")
        return run_set(o, layout)
    ui.die(USAGE)
    return 2


def commit_kept(r: dict) -> str:
    """A kept container's state as an image, to start more containers from: under its
    target on the Containers page (wjtest-<target>:kept-<run>), else wjtest-run:kept-<run>."""
    import subprocess

    from ..providers.container import TARGETS
    rid = r["id"]
    kept = r.get("kept") or {}
    if kept.get("kind") != "container":
        ui.die(f"{rid} kept no container (wjtest run --keep, or --keep-failed, in a container)")
    target = (r.get("target") or {}).get("name", "")
    repo = f"wjtest-{target}" if target in TARGETS else "wjtest-run"
    tag = f"{repo}:kept-{rid.removeprefix('r-')}"
    labels = {"wjtest.project": f"run:{r.get('name', '')} (kept {rid})", "wjtest.key": tag.split(":", 1)[1],
              "wjtest.target": target, "wjtest.run": rid}
    # Its entrypoint was `sleep infinity` (the run's keep-alive): a shell instead.
    changes = [f"LABEL {k}={json.dumps(v)}" for k, v in labels.items()] + ['ENTRYPOINT ["/usr/bin/env"]', 'CMD ["sh", "-l"]']
    p = subprocess.run([util.need_engine(), "commit", *[x for ch in changes for x in ("--change", ch)], kept["name"],
                        tag], capture_output=True, text=True)
    if p.returncode != 0:
        ui.die(f"docker commit: {p.stderr.strip()}")
    return tag


def shell_command(argv: list[str], layout: config.Layout) -> int:
    """wjtest shell <run>: into what a run kept."""
    import subprocess
    if not argv:
        ui.die("wjtest shell <run>")
    c = _client(layout)
    r = _get(c, argv[0])
    kept = r.get("kept") or {}
    if kept.get("kind") == "container":
        e = util.need_engine()
        subprocess.run([e, "start", kept["name"]], capture_output=True)
        work = f"/src/{(r.get('source') or {}).get('name') or ''}".rstrip("/")
        return subprocess.run([e, "exec", "-it", "-u", "{}:{}".format(*util.container_ids()), "-w", work or "/",
                               "-e", "HOME=/home/runner", kept["name"], "sh", "-l"]).returncode
    if kept.get("kind") == "vm":
        from ..cli.dispatch import main
        return main(["ssh", kept["ref"]])
    ui.die(f"{argv[0]} kept nothing (wjtest run --keep, or --keep-failed)")
    return 1


# ---- other commands, recorded as runs (wjtest task) -----------------------------------------------

def track(layout: config.Layout, name: str, target: dict, argv: list[str], out: Path, *, cwd: str | None = None,
          env: dict | None = None, tty_stdin: bool = False, command: str = "", start=None) -> int:
    """Runs argv as a run of its own: its output through a pty to this terminal, out/log.txt
    and wjtestd's record (`wjtest task` is a run). Ctrl+C stops it. start: makes
    the process from the run's id, instead of argv (a Windows guest's command: targets.windows_proc)."""
    from .record import Proc
    client = None
    if not LOCAL:
        with contextlib.suppress(Exception):
            from ..client import Client
            client = Client(layout).ensure()
    rid = "r-" + secrets.token_hex(3)
    out.mkdir(parents=True, exist_ok=True)
    reporter = Reporter(client, rid)
    rec = {"set": rid, "name": name, "label": name, "source": {"kind": "none", "name": name}, "target": target,
           "argv": [command or shlex.join(argv)], "state": "running", "dir": str(out)}
    reporter.create(rec)
    sink = Sink(target.get("name", "host"), Terminal(prefixed=False), out / "log.txt", reporter, Masker([]))
    t0 = time.time()
    try:
        p = start(rid) if start else Proc(argv, cwd=cwd, env=env, tty_stdin=tty_stdin)
    except BaseException:
        sink.close()
        reporter.close(state="failed", rc=1, ended=time.time(), status="failed")
        raise
    stop = {"n": 0}

    def on_int(*_):
        stop["n"] += 1
        (p.kill if stop["n"] > 1 else p.interrupt)()
    old = _on_stop(on_int)

    def watch():
        while p.p.poll() is None:
            if reporter.stop_asked.is_set() and not stop["n"]:
                stop["n"] = 1
                p.interrupt()
            time.sleep(0.5)
    threading.Thread(target=watch, daemon=True).start()
    try:
        rc = p.pump(sink)
    finally:
        _restore(old)
    sink.close()
    state = "cancelled" if stop["n"] else "done" if rc == 0 else "failed"
    fields = {"state": state, "rc": rc, "ended": time.time(), "status": state,
              "phases": {"command": round(time.time() - t0, 1)}}
    write_record(out, {**rec, **fields, "id": rid})
    reporter.close(**fields)
    return rc


# ---- a block of wjtest's own work as a run (deploy, check) -------------------------------------

class Recorded:
    """What a recorded block reports back: its exit code (0 unless it says otherwise)."""

    def __init__(self, rid: str, out: Path):
        self.id = rid
        self.out = out
        self.rc = 0
        self.fields: dict = {}        # more for its record at the end (tests, failures)


_recording = threading.local()


def current_run() -> str:
    """The id of the run the block being recorded is (a hold taken in it names it), else ""."""
    return getattr(_recording, "run", "") or ""


@contextlib.contextmanager
def recorded(layout: config.Layout, name: str, target: dict, out: Path, *, label: str = "",
             project: str = "", command: str = "", nest: bool = False):
    """Records what runs inside it (wjtest's own lines and every command it starts) as a run
    of its own, as `track` does for one command: on the UI's Activity and Hardware pages, with
    its log, state and Stop. The output still reaches this terminal as before.

    It catches the output where it's written, on file descriptors 1 and 2 (a pty when this is
    a terminal, so the commands keep their colours), so nothing in the block changes. Stop
    (from the UI) is Ctrl+C for the block. Blocks inside a recorded one aren't recorded again,
    unless it says nest (wjtest test: each machine's deploy and check are runs of their own too,
    their output in its log as well). Stop on one of those ends that block alone, as a failure
    (ui.Fatal: the machine's result is an error), not the whole run around it."""
    if getattr(_recording, "on", False):
        r = Recorded("", out)
        yield r
        return
    from .record import winsize
    client = None
    if not LOCAL:
        with contextlib.suppress(Exception):
            from ..client import Client
            client = Client(layout).ensure()
    rid = "r-" + secrets.token_hex(3)
    out.mkdir(parents=True, exist_ok=True)
    reporter = Reporter(client, rid)
    rec = {"set": rid, "name": name, "label": label or name, "target": target,
           "source": {"kind": "project" if project else "none", "name": project or name},
           "argv": [command or name], "state": "running", "dir": str(out), **({"project": project} if project else {})}
    reporter.create(rec)
    result = Recorded(rid, out)

    sys.stdout.flush()
    sys.stderr.flush()
    saved = (os.dup(1), os.dup(2))
    # Where each of 1 and 2 goes now: one pty for both when both are this terminal (their
    # order kept, colours on), else a pipe each, so what read stdout and stderr apart still can.
    # (Windows: pipes; a console can't be put under fds 1 and 2 as a pty can.)
    tty = os.isatty(saved[0]) and os.isatty(saved[1]) and not hostos.WINDOWS
    log = out / "log.txt"
    channels = []                      # (read end, the sink that passes it on)
    if tty:
        import pty
        master, slave = pty.openpty()
        winsize(slave)
        term = Terminal(prefixed=False)
        term.out = os.fdopen(os.dup(saved[0]), "wb", buffering=0)
        channels.append((master, Sink(target.get("name", "host"), term, log, reporter, Masker([])), term))
        os.dup2(slave, 1)
        os.dup2(slave, 2)
        os.close(slave)
    else:
        for fd in (1, 2):
            r_end, w_end = os.pipe()
            term = Terminal(prefixed=False)
            term.out = os.fdopen(os.dup(saved[fd - 1]), "wb", buffering=0)
            channels.append((r_end, Sink(target.get("name", "host"), term, log, reporter, Masker([])), term))
            os.dup2(w_end, fd)
            os.close(w_end)

    def pump(fd, sink):
        while True:
            try:
                data = os.read(fd, 65536)
            except OSError:            # EIO: every writer closed (a pty's end)
                break
            if not data:
                break
            sink.write(data)
    readers = [threading.Thread(target=pump, args=(fd, sink), daemon=True) for fd, sink, _ in channels]
    for t in readers:
        t.start()
    stopped = threading.Event()
    armed = threading.Event()          # the block has started: a Stop before then waits for it

    def watch():
        from ..client import interrupt_main
        armed.wait()
        while not reporter.closed.is_set() and not stopped.is_set():
            if reporter.stop_asked.wait(0.5):
                if stopped.is_set():
                    return
                stopped.set()
                interrupt_main()       # as Ctrl+C: the command the block waits for ends with it
                return
    threading.Thread(target=watch, daemon=True).start()
    t0 = time.time()
    state, err = "done", ""
    before = (getattr(_recording, "on", False), getattr(_recording, "nesting", False), current_run())
    inside = before[1]                 # in a nesting run's block (wjtest test's)
    _recording.on, _recording.nesting, _recording.run = not nest, nest or inside, rid
    try:
        armed.set()                    # inside the try: its Ctrl+C is the block's, cleaned up below
        yield result
        state = "done" if result.rc == 0 else "failed"
    except KeyboardInterrupt:
        state = "cancelled"
        if inside and stopped.is_set():
            # Its own Stop (the UI), inside wjtest test: this machine's part ends, the test goes on.
            result.rc = 130
            raise ui.Fatal(f"{name} stopped from wjtest's UI") from None
        raise
    except ui.Fatal as e:
        state, err = "failed", str(e)
        result.rc = result.rc or 1
        raise
    except BaseException as e:
        state, err = "failed", f"{type(e).__name__}: {e}"
        result.rc = result.rc or 1
        raise
    finally:
        _recording.on, _recording.nesting, _recording.run = before
        if err:
            # The error is printed after this by the CLI (to the terminal): the record has it too.
            reporter.output(f"\r\nerror: {err}\r\n".encode())
            with contextlib.suppress(OSError):
                channels[-1][1].log.write(f"\nerror: {err}\n".encode())
        sys.stdout.flush()
        sys.stderr.flush()
        os.dup2(saved[0], 1)
        os.dup2(saved[1], 2)
        for fd in saved:
            os.close(fd)
        for t in readers:
            t.join(5)                  # what the block's last commands wrote
        for fd, sink, term in channels:
            with contextlib.suppress(OSError):
                os.close(fd)
            sink.close()
            with contextlib.suppress(OSError):
                term.out.close()
        stopped.set()
        armed.set()                    # its watcher ends (never armed if the block didn't start)
        rc = 130 if state == "cancelled" else result.rc
        fields = {**result.fields, "state": state, "rc": rc, "ended": time.time(), "status": state,
                  "phases": {name: round(time.time() - t0, 1)}}
        write_record(out, {**rec, **fields, "id": rid})
        reporter.close(**fields)
