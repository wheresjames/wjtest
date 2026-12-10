"""`wjtest blueprint`: the blueprints machines are made from. They are files
(<config>/blueprints/, recipes/blueprints/), read and written here directly, as the daemon does."""

from __future__ import annotations

import argparse
import contextlib
import re
import shutil
import tomllib
from pathlib import Path

from ..catalog import blueprints
from .. import config
from ..catalog import guests, machines
from .. import ui, util


def blueprint(rest: list[str], layout: config.Layout) -> int:
    sub = rest[0] if rest else "list"
    args = rest[1:]
    if sub == "list":
        users: dict[str, list[str]] = {}
        for mname, (defn, _) in machines.definitions().items():
            if defn.get("from") and blueprints.find(defn["from"]):
                for b in blueprints.load(defn["from"]).chain:
                    users.setdefault(b, []).append(mname)
        for name in blueprints.names():
            bp = blueprints.load(name)
            kind = ("family (built in)" if bp.abstract else "built in") if bp.builtin else (f"extends {bp.extends}" if bp.extends else "custom")
            desc = bp.manifest.get("blueprint", {}).get("description", "")
            used = f"  used by {', '.join(users[name])}" if users.get(name) else ""
            print(f"{name:20} {kind:22} {desc}{used}")
        return 0
    if sub == "show":
        if not args:
            ui.die("wjtest blueprint show <name>")
        bp = blueprints.load(args[0])
        print(f"# {bp.name}: {' -> '.join(bp.chain)}  (hash {bp.content_hash()[:16]}, {bp.dir})")
        print(blueprints.dumps(bp.manifest), end="")
        for rel in sorted(bp.files):
            print(f"# file {rel}  (from {bp.file_owner[rel]})")
        return 0
    if sub == "preview":
        p = argparse.ArgumentParser(prog="wjtest blueprint preview")
        p.add_argument("name")
        p.add_argument("--desktop")
        a = p.parse_args(args)
        from ..providers import qemu
        bp = blueprints.load(a.name)
        defn = {"from": a.name, **({"desktop": a.desktop} if a.desktop else {})}
        conf = {**guests.DEFAULTS, **machines.settings(a.name, defn)}
        vm = qemu.VM(guests.Guest(a.name, conf, layout), layout)
        print("# settings")
        for k, v in sorted(conf.items()):
            if k.startswith("GUEST_") and v:
                print(f"{k}={v!r}")
        print("\n# staged into the guest")
        for path, mode, data in vm.blueprint_files(bp, preview=True):
            print(f"{mode} {len(data):>8}  {path}")
        if conf.get("GUEST_OS") != "windows":
            print("\n# user-data (cloud-init)")
            print(vm.user_data(preview=True))
        return 0
    if sub == "save":
        p = argparse.ArgumentParser(prog="wjtest blueprint save",
                                    description="save a blueprint directory (blueprint.toml + files) as a custom blueprint")
        p.add_argument("dir")
        p.add_argument("--name", help="default: the manifest's, else the directory's name")
        a = p.parse_args(args)
        src = Path(a.dir)
        try:
            m = tomllib.loads((src / "blueprint.toml").read_text())
        except (OSError, tomllib.TOMLDecodeError) as e:
            ui.die(f"{src / 'blueprint.toml'}: {e}")
        name = a.name or m.get("blueprint", {}).get("name") or src.resolve().name
        files = {f.relative_to(src).as_posix(): f.read_text() for f in sorted(src.rglob("*"))
                 if f.is_file() and f.name != "blueprint.toml" and not any(x.startswith(".") for x in f.relative_to(src).parts)}
        d = blueprints.save(name, m, files)
        ui.log(f"blueprint {name}: {d}")
        return 0
    if sub == "delete":
        if not args:
            ui.die("wjtest blueprint delete <name>")
        users = [m for m, (defn, _) in machines.definitions().items()
                 if defn.get("from") and blueprints.find(defn["from"]) and args[0] in blueprints.load(defn["from"]).chain]
        if users:
            ui.die(f"machines {', '.join(users)} are made from {args[0]}")
        d = blueprints.delete(args[0])
        ui.log(f"deleted {d}")
        return 0
    if sub == "copy":
        p = argparse.ArgumentParser(prog="wjtest blueprint copy")
        p.add_argument("name")
        p.add_argument("dest", help="a directory to write it to, to edit and `blueprint save`")
        a = p.parse_args(args)
        bp = blueprints.load(a.name)
        dest = Path(a.dest)
        if dest.exists():
            ui.die(f"{dest} exists")
        dest.mkdir(parents=True)
        man = blueprints.merge(bp.manifest, {"blueprint": {"name": dest.name}})
        man["blueprint"].pop("extends", None)
        (dest / "blueprint.toml").write_text(blueprints.dumps(man, f"# A copy of {a.name}."))
        for rel, f in bp.files.items():
            (dest / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(f, dest / rel)
        ui.log(f"{a.name} copied to {dest}: edit it, then `wjtest blueprint save {dest}`")
        return 0
    if sub == "export":
        p = argparse.ArgumentParser(prog="wjtest blueprint export")
        p.add_argument("name")
        p.add_argument("--to", default=".", help="the directory to write <name>-<version>.wjbp.tar.gz to")
        a = p.parse_args(args)
        out = blueprints.export(a.name, Path(a.to))
        ui.log(f"{a.name}: {out}")
        print(out)
        return 0
    if sub == "import":
        p = argparse.ArgumentParser(prog="wjtest blueprint import",
                                    description="a .wjbp.tar.gz, an http(s) URL of one, or a git repository (url[#path])")
        p.add_argument("source")
        p.add_argument("--name", help="save it under this name (one blueprint only)")
        p.add_argument("--yes", action="store_true", help="save without asking (after the review is printed)")
        a = p.parse_args(args)
        return _import(a.source, a.name, a.yes, layout)
    if sub == "updates":
        if not args:
            ui.die("wjtest blueprint updates <name> [--yes]")
        bp = blueprints.load(args[0])
        origin = bp.own.get("origin", {}).get("from")
        if not origin:
            ui.die(f"{bp.name} wasn't imported from anywhere (no [origin])")
        return _import(origin, bp.name, "--yes" in args, layout, current=bp)
    if sub == "verify":
        p = argparse.ArgumentParser(prog="wjtest blueprint verify")
        p.add_argument("name")
        p.add_argument("--desktop", help="a VM blueprint's desktop (default: each of them)")
        p.add_argument("--keep", action="store_true", help="keep the machine it built (default: thrown away)")
        a = p.parse_args(args)
        return verify(a.name, a.desktop, a.keep, layout)
    ui.die("wjtest blueprint list | show <name> | preview <name> [--desktop d] | save <dir> [--name n] | "
           "copy <name> <dir> | delete <name> | export <name> [--to dir] | import <file|url|git> [--name n] [--yes] | "
           "updates <name> | verify <name> [--desktop d]")
    return 2


def print_review(rv: dict, current=None) -> None:
    print(f"\n=== {rv['name']}  version {rv['version'] or '-'}" + (f"  (extends {rv['extends']})" if rv["extends"] else ""))
    src = rv["source"]
    print("source: " + ", ".join(f"{k}={v}" for k, v in src.items()))
    if rv["needs"]:
        print("needs (from this node's blueprint-secrets.toml): " + ", ".join(rv["needs"]))
    for e in rv["errors"]:
        print(f"ERROR: {e}")
    old = blueprints.texts(current) if current else {}
    for rel, text in [("blueprint.toml", rv["manifest_text"]), *((r, f["text"]) for r, f in rv["files"].items())]:
        if current and old.get(rel) == text:
            print(f"--- {rel}: unchanged")
            continue
        print(f"--- {rel}" + (" (changed)" if rel in old else " (new)" if current else ""))
        if current and rel in old:
            import difflib
            print("".join(difflib.unified_diff(old[rel].splitlines(True), text.splitlines(True), "before", "now")), end="")
        else:
            print(text, end="" if text.endswith("\n") else "\n")
        for f in rv["files"].get(rel, {}).get("shellcheck", []):
            print(f"    shellcheck: {f}")
    if not rv["shellcheck"]:
        print("(shellcheck isn't installed: scripts not checked)")


def _import(source: str, name: str | None, yes: bool, layout: config.Layout, current=None) -> int:
    import sys
    import tempfile
    with tempfile.TemporaryDirectory(prefix="wjtest-import-") as tmp:
        dirs = blueprints.fetch(source, Path(tmp))
        if not dirs:
            ui.die(f"no blueprint in {source}")
        if name and len(dirs) > 1:
            ui.die(f"{source} has {len(dirs)} blueprints: --name is for one")
        reviews = [blueprints.review(d) for d in dirs]
        if current:
            rv = next((r for r in reviews if r["name"] == current.name), reviews[0] if len(reviews) == 1 else None)
            if not rv:
                ui.die(f"{source} no longer has {current.name}")
            if rv["hash"] == current.own.get("origin", {}).get("hash"):
                ui.log(f"{current.name}: no change at {source} (version {rv['version'] or '-'})")
                return 0
            reviews = [rv]
        for rv in reviews:
            print_review(rv, current)
        ok = [r for r in reviews if not r["errors"]]
        if not ok:
            ui.die("nothing to save")
        if not yes:
            if not sys.stdin.isatty():
                ui.die("review the above, then again with --yes to save it")
            if input(f"\nSave {', '.join(name or r['name'] for r in ok)} as custom blueprint(s)? [y/N] ").strip().lower() != "y":
                return 1
        for rv in ok:
            to = name or rv["name"]
            if rv["builtin_name"] and not name:
                ui.die(f"{to} is a built-in's name: --name another")
            d = blueprints.save_import(Path(tmp) / rv["dir"], to, source)
            ui.log(f"blueprint {to}: {d} (not verified here yet: wjtest blueprint verify {to})")
    return 0


def _checkout() -> Path | None:
    """wjtest's own repository (its guest checks, tests/guest/run.py) when this is a checkout."""
    from .. import PACKAGE_DIR
    root = PACKAGE_DIR.parent.parent
    return root if (root / "wjtest.toml").is_file() and (root / "tests" / "guest" / "run.py").is_file() else None


def verify(name: str, desktop: str | None, keep: bool, layout: config.Layout) -> int:
    """Builds a throwaway machine (or the target's images) from the blueprint, runs wjtest's
    guest checks on it, records the result on this node (and in a user's blueprint's
    [verified]), and throws the machine away."""
    import subprocess
    import sys
    bp = blueprints.load(name)
    if bp.abstract:
        ui.die(f"{name} is a family blueprint: its versions are built and verified, not it")
    blueprints.secrets(bp)
    repo = _checkout()
    rc_all = 0

    def checks(argv: list[str]) -> tuple[str, str]:
        if not repo:
            return "built", "wjtest's guest checks come with its repository: built only"
        r = subprocess.run([sys.executable, "-m", "wjtest", *argv], cwd=repo)
        return ("pass" if r.returncode == 0 else "fail"), f"wjtest {' '.join(argv)}: exit {r.returncode}"

    if bp.kind == "container":
        from ..providers import container
        ui.log(f"verify {name}: building its images")
        rc = container.manage("build", [name])
        if rc:
            result, detail = "fail", "the build failed"
        else:
            # Its desktop starting by itself (wjtest test also builds a project in it).
            ui.log(f"verify {name}: starting its desktop")
            ok, detail = container.desktop_check(util.need_engine(), name)
            result = "pass" if ok else "fail"
        blueprints.record_verified(bp, bp.desktop, result, detail)
        ui.log(f"verify {name}: {result} ({detail})")
        return 0 if result in ("pass", "built") else 1
    from .dispatch import vm
    desks = [desktop] if desktop else list(bp.manifest.get("desktops") or {}) or [""]
    for d in desks:
        mname = re.sub(r"[^a-z0-9-]", "-", f"verify-{name}-{d}".rstrip("-"))[:40]
        machines.add(name, desktop=d or None, name=mname, overwrite=True)
        ui.log(f"verify {name} {d}: building {mname}")
        try:
            rc = vm(["create", mname], layout)
        except ui.Fatal as e:
            rc, err = 1, str(e)
        else:
            err = ""
        if rc:
            result, detail = "fail", f"the build failed {err}".strip()
        else:
            result, detail = checks(["test", f"vm:{mname}"])
        blueprints.record_verified(blueprints.load(name), d, result, detail)
        ui.log(f"verify {name} {d}: {result} ({detail})")
        rc_all = rc_all or (0 if result in ("pass", "built") else 1)
        if not keep:
            with contextlib.suppress(Exception):
                vm(["rm", mname], layout)
            machines.remove(mname)
    return rc_all
