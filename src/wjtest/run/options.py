"""`wjtest run`'s options, in one table.

Each option is listed once here, and everything else reads this table:
- the command line's parser (core.parser);
- a recipe's keys (core.from_recipe, recipes.KEYS);
- the command line over the recipe (core.parse);
- what a run records for `runs again` (Opts.recorded) and the argv made from that (core.to_argv);
- the UI's run form (server.form_options), and the recipe Save makes from it;
- the UI itself (GET /api/v1/run-options: the command line Start shows).

Options with a shape of their own (where it runs, the source, packages, env, the command, and
Windows' command and setup) stay in core.py. So do the recipe's tables (TABLES below), which
--recipe-json carries.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass

# The kinds of option: how each is parsed, merged, recorded and given back as argv.
#   flag      --x; true or false; the command line can only turn it on
#   text      --x VALUE; the command line's replaces the recipe's
#   int       --x N
#   list      --x A --x B (repeated); the command line's are added to the recipe's
#   duration  --x 30m; kept in seconds
#   keep      --x [24h]: on with a time, 24 hours by default; kept in seconds
KINDS = ("flag", "text", "int", "list", "duration", "keep")


@dataclass(frozen=True)
class Option:
    name: str                    # Opts' attribute, the recorded key, the form's field
    kind: str
    flag: str                    # the command line's
    recipe: str | None = None    # a recipe's key (None: not in recipes)
    recorded: bool = True        # kept with the run, for `runs again`
    form: bool = False           # the UI's run form sends it
    unique: bool = False         # list: each value once
    short: str | None = None     # a one-letter flag too
    help: str = ""


OPTIONS: tuple[Option, ...] = (
    Option("parallel", "int", "--parallel", recipe="parallel", recorded=False, help="how many targets at once"),
    Option("no_src", "flag", "--no-src", recipe="no_src", help="no source: the command alone"),
    Option("mount", "flag", "--mount", recipe="mount", help="the source mounted, not copied (containers)"),
    Option("root", "flag", "--root", recipe="root", help="the command as root"),
    Option("offline", "flag", "--offline", recipe="offline", help="no network for the command"),
    Option("network", "text", "--network", help="containers, Linux VMs: on this network (wjtest network)"),
    Option("as_name", "text", "--as", help="its name on the network"),
    Option("sudo", "flag", "--sudo", recipe="sudo", help="passwordless sudo for the run's user (containers)"),
    Option("check_formula", "text", "--check-formula", recipe="check_formula",
           help="macOS: check this Homebrew formula on the run's source (install, test, style, audit)"),
    Option("formula_source", "text", "--formula-source", recipe="formula_source",
           help="the archive --check-formula uses (a file or pattern), instead of one of the run's folder"),
    Option("no_cache", "flag", "--no-cache", help="no build cache"),
    Option("shell_on_fail", "flag", "--shell-on-fail", recorded=False, help="a shell where it failed"),
    Option("setup", "text", "--setup", recipe="setup", form=True, help="commands before the command, as root"),
    Option("cache", "text", "--cache", recipe="cache", help="the build cache's folders"),
    Option("shell", "text", "--shell", recipe="shell", help="sh or bash"),
    Option("after", "text", "--after", recipe="after", form=True, help="a command after it, whatever happened"),
    Option("save", "text", "--save", recorded=False, form=True, help="save the run as a recipe of this name"),
    Option("output", "text", "--output", short="-o", recorded=False, help="where the results go"),
    Option("exclude", "list", "--exclude", recipe="exclude", help="left out of the source copied in"),
    Option("artifacts", "list", "--artifacts", recipe="artifacts", form=True, help="files to bring back"),
    Option("reports", "list", "--reports", recipe="reports", help="test reports to read"),
    Option("secrets", "list", "--secret", recipe="secrets", unique=True, help="environment variables passed, never shown"),
    Option("timeout", "duration", "--timeout", recipe="timeout", form=True, help="stop the run after this long"),
    Option("keep", "keep", "--keep", recipe="keep", form=True, help="leave the container, VM or Android device afterwards"),
    Option("keep_failed", "keep", "--keep-failed", recipe="keep_failed", form=True, help="leave it when the run fails"),
    Option("no_try", "flag", "--no-try", form=True, help="build only: no install check ([try]) after it"),
)

# A recipe's tables and the keys only a recipe (or --recipe-json) gives.
# TABLES are checked to be tables and passed on as they are.
TABLES = ("needs", "install", "try", "stages", "checks", "package")
EXTRAS = ("toolsets", "params", "steps", "on_os", "dir", *TABLES, "pack", "envs", "submodules", "lfs")
# What the UI's run form may send of them, and so what Save keeps in a recipe.
FORM_EXTRAS = tuple(k for k in EXTRAS if k not in ("pack", "envs"))
FORM_TABLES = ("on_os", *TABLES)
RECIPE_KEYS = {o.recipe for o in OPTIONS if o.recipe} | set(EXTRAS)


def add_arguments(p) -> None:
    """The table's options on an argparse parser."""
    for o in OPTIONS:
        flags = [o.short, o.flag] if o.short else [o.flag]
        if o.kind == "flag":
            p.add_argument(*flags, dest=o.name, action="store_true", default=None)
        elif o.kind == "int":
            p.add_argument(*flags, dest=o.name, type=int)
        elif o.kind == "list":
            p.add_argument(*flags, dest=o.name, action="append", default=[])
        elif o.kind == "keep":
            p.add_argument(*flags, dest=o.name, nargs="?", const="24h")
        else:
            p.add_argument(*flags, dest=o.name)


def default(o: Option):
    return [] if o.kind == "list" else False if o.kind == "flag" else None


def from_recipe(opts, r: dict, duration) -> None:
    """The table's options a recipe gives, onto opts (an Opts)."""
    for o in OPTIONS:
        if not o.recipe:
            continue
        v = r.get(o.recipe)
        if o.kind == "flag":
            setattr(opts, o.name, bool(v))
        elif o.kind == "list":
            setattr(opts, o.name, [str(x) for x in ([v] if isinstance(v, str) else v or [])])
        elif o.kind in ("duration", "keep"):
            setattr(opts, o.name, duration(v) if v else None)
        else:
            setattr(opts, o.name, v)


def from_args(opts, a, duration) -> None:
    """The command line's (argparse's namespace a) over what opts has."""
    for o in OPTIONS:
        v = getattr(a, o.name)
        if o.kind == "flag":
            if v:
                setattr(opts, o.name, True)
        elif o.kind == "list":
            have = getattr(opts, o.name)
            setattr(opts, o.name, have + [x for x in v if not (o.unique and x in have)])
        elif o.kind in ("duration", "keep"):
            if v:
                setattr(opts, o.name, duration(v))
        elif v is not None:
            setattr(opts, o.name, v)


def recorded(opts) -> dict:
    """The table's options a run keeps (empty ones left out)."""
    return {o.name: getattr(opts, o.name) for o in OPTIONS if o.recorded}


def to_argv(opts: dict) -> list[str]:
    """The table's options in a recorded (or the UI's) set, as `wjtest run` arguments."""
    a: list[str] = []
    for o in OPTIONS:
        v = opts.get(o.name)
        if v in (None, False, "", []):
            continue
        if o.kind == "flag":
            a.append(o.flag)
        elif o.kind == "list":
            for x in [v] if isinstance(v, str) else v:
                a += [o.flag, str(x)]
        elif o.kind == "duration":
            a += [o.flag, f"{int(float(v))}s"]
        elif o.kind == "keep":
            a.append(o.flag + ("" if v is True else f"={int(float(v))}s"))
        else:
            a += [o.flag, str(v)]
    return a


def _items(text) -> list[str]:
    """A form's list: a list, or text (commas, new lines)."""
    if isinstance(text, list):
        return [str(x).strip() for x in text if str(x).strip()]
    return [x.strip() for x in re.split(r"[\n,]+", text or "") if x.strip()]


def from_form(b: dict, duration) -> dict:
    """The table's options the UI's run form sends, as `wjtest run` options."""
    out: dict = {}
    for o in OPTIONS:
        if not o.form:
            continue
        v = b.get(o.name)
        if o.kind == "list":
            out[o.name] = _items(v)
        elif o.kind == "flag" or o.kind == "keep":
            out[o.name] = bool(v)
        elif o.kind == "duration":
            out[o.name] = duration(str(v)) if v else None
        elif o.kind == "int":
            out[o.name] = int(v) if v not in (None, "") else None
        else:
            out[o.name] = str(v or "").strip() or None
    return out


def recipe_from_form(b: dict) -> dict:
    """The table's options of the UI's run form as a recipe keeps them (Save)."""
    out: dict = {}
    for o in OPTIONS:
        if not (o.form and o.recipe):
            continue
        v = b.get(o.name)
        if o.kind == "list":
            out[o.recipe] = _items(v)
        elif o.kind == "keep":
            out[o.recipe] = "24h" if v else None
        elif o.kind == "flag":
            out[o.recipe] = True if v else None
        else:
            out[o.recipe] = str(v).strip() if v not in (None, "") else None
    return out


def describe() -> list[dict]:
    """The table, for the UI (GET /api/v1/run-options)."""
    return [asdict(o) for o in OPTIONS]
