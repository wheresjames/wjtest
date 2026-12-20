"""An Android app in a project's wjtest.toml: [deploy.android] builds it and names the APK;
[check.android] says how it is tried, and what else runs against the device.

    [targets]
    android = ["android-35@host", "android-34:tablet@host", "lab1/android-35@host",
               "android-35@vm:debian-13-xfce"]

    [deploy.android]
    command = "./gradlew assembleDebug"            # in the project's folder, in `environment`
    apk = "app/build/outputs/apk/debug/*.apk"      # default: **/build/outputs/apk/debug/*.apk
    environment = "android"                        # a wjtest environment; "none": the computer's own tools
    build = "device"                               # where: the device's computer (default), or "here"

    [check.android]
    app = "com.example.notes"                      # package or package/.Activity: default, the APK's launcher
    wait = "15s"                                   # how long it must keep running
    command = "./gradlew connectedDebugAndroidTest"   # optional: after I1-I5, ANDROID_SERIAL set
    reports = ["app/build/outputs/androidTest-results/connected/**/*.xml"]

wjtest deploy <device>   built, installed on a running device and started (host/<serial>,
                         <node>/host/<serial>)
wjtest check <device>    I1-I5 (checks/androidtry.py) on it, then [check.android] command
wjtest test              each device target started for its check and stopped after

What happens on a device is a short script of wjtest's own commands (_script): run here, or on
a node's computer in a work folder there (run/nodehost.py, Work), where the node's wjtest
starts the device, tries the APK, and runs the command in the device's environment, for this
computer's user. The command and its reports need the project there, so the project is sent
along (as `wjtest run` sends it) when [check.android] has a command.

The build runs where the device is: for a node's device, the project is sent to a work folder
there once, built there in the node's own environment (_build_script), and each of the node's
devices is checked in that folder with that APK; nothing is built here. build = "here" builds
on this computer and sends the APK instead (a project built only where it's written).
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tarfile
import time
from dataclasses import dataclass
from pathlib import Path

from .. import config, ui, util

DEFAULT_APK = "**/build/outputs/apk/debug/*.apk"
DEFAULT_ENV = "android"
APK_DIR = ".wjtest-apk"                 # where the APK goes in a node's work folder
BUILD_WHERE = ("device", "here")        # [deploy.android] build
# The newest APK a pattern matches, in a node's work folder (the build's, not one sent along).
FIND_APK = ("import pathlib, sys; f = [p for p in pathlib.Path('.').glob(sys.argv[1]) if p.is_file() and "
            "p.suffix.lower() == '.apk' and '" + ".wjtest-apk" + "' not in p.parts]; "
            "print(max(f, key=lambda p: p.stat().st_mtime)) if f else sys.exit('no APK at ' + sys.argv[1])")
# A device target as [targets] lists it: android-<API>[:<profile>]@..., a node's in front;
# android@host/<phone> for a phone joined there, whichever version it runs.
SPEC_RE = re.compile(r"^(?:[\w.-]+/)?android(?:-\d+(?::[a-z0-9][a-z0-9-]*)?)?@\S+$")


@dataclass
class Place:
    """Where a device is: spec as written; node ("" this computer); device (android-35[:profile],
    "" for a running one not known here); on: host (one started for it), host/<serial> (a
    running one), vm:<machine> (one in a fresh VM)."""
    spec: str
    node: str
    device: str
    on: str

    @property
    def vm(self) -> bool:
        return self.on.startswith("vm:")

    @property
    def new(self) -> bool:
        return self.on == "host"


def holds(pl: Place) -> bool:
    """Whether the device is one a check holds (a phone: host/<name or serial>, not an emulator's
    host/emulator-<port>, nor one started for it)."""
    serial = pl.on.partition("/")[2] if pl.on.startswith("host/") else ""
    return bool(serial) and not re.fullmatch(r"emulator-\d+", serial)


def configured(proj) -> bool:
    return bool(proj.section("deploy", "android") or proj.section("check", "android"))


def looks_like(spec) -> bool:
    """Whether a [targets] entry or a name given to wjtest test is an Android device target."""
    return isinstance(spec, str) and bool(SPEC_RE.match(spec))


def project_devices(proj) -> list[str]:
    """The device targets [targets] lists, under any key, in order."""
    out = []
    for k, v in (proj.section("targets") or {}).items():
        if k in ("reuse", "local", "vm"):
            continue
        out += [str(x) for x in (v if isinstance(v, list) else [v]) if looks_like(str(x))]
    return list(dict.fromkeys(out))


def place(spec: str, layout: config.Layout) -> Place:
    """A device target's place. ui.Fatal for one wjtest can't use."""
    from ..run import nodehost
    from . import android
    on_node = nodehost.parse_device(spec, layout)
    if on_node:
        node, local = on_node
        device, on = android.parse(local) or ("", "")
        return Place(spec, node, device, on)
    p = android.parse(spec)
    if not p:
        if "/" in spec.split("@", 1)[0]:
            raise ui.Fatal(f"{spec}: a device on a node is <node>/android-<API>@host (devices in a node's VMs aren't targets)")
        raise ui.Fatal(f"{spec}: android-<API>[:<profile>]@host, <node>/android-<API>@host or android-<API>@vm:<machine>")
    return Place(spec, "", *p)


def on_node(spec: str, node: str, layout: config.Layout) -> str:
    """A device target as `wjtest test --node N` places it: <N>/android-<API>@host
    (`local`: this computer's). One naming another computer, or a VM's, is refused."""
    from ..catalog.placement import LOCAL
    from ..sharing import nodes
    pl = place(spec, layout)
    if pl.vm:
        ui.die(f"{spec}: a device in a VM of this computer; --node {node} can't move it")
    if pl.node and pl.node != node:
        ui.die(f"{spec} names its computer ({pl.node}); --node {node} disagrees")
    if node == LOCAL:
        return f"{pl.device}@{pl.on}"
    nodes.need(node, layout)
    return f"{node}/{pl.device}@{pl.on}"


def ref_place(ref: str | None, layout: config.Layout) -> Place | None:
    """A running device by its ref (host/<serial>, host for the only one here,
    <node>/host/<serial>); None for any other ref (a machine's)."""
    from ..sharing import nodes
    from . import android
    if not ref:
        return None
    if looks_like(ref):
        # The [targets] spelling of a running device or a phone (android@host/<name>): that device.
        pl = place(ref, layout)
        return pl if pl.on.startswith(android.HOST + "/") else None
    node, local = nodes.split(ref, layout)
    if not (local == android.HOST or (local or "").startswith(android.HOST + "/")):
        return None
    if node:
        if local == android.HOST:
            raise ui.Fatal(f"{ref}: which device? {node}/host/<serial> (wjtest android list, on {node})")
        return Place(ref, node, "", local)
    h = android.LocalHost.current(layout, local.partition("/")[2])      # host alone: the only one here
    device = (android.host_device(h.serial, layout) or {}).get("device", "")
    return Place(ref, "", device, f"{android.HOST}/{h.serial}")


# ---- the build ------------------------------------------------------------------------------------

def build(proj, layout: config.Layout) -> Path:
    """[deploy.android] command, in the project's folder on this computer, in its environment
    (wjtest's `android` by default: Git, a JDK and the SDK; "none": the computer's own tools),
    then the APK it made."""
    from .. import hostenvs
    sec = proj.section("deploy", "android")
    cmd = str(sec.get("command") or "")
    if cmd:
        cmd = util.expand(cmd, proj.values("android", sec))
        env = str(sec.get("environment", DEFAULT_ENV) or "none")
        ui.heading(f"build here: {cmd}")
        t0 = time.time()
        if env == "none":
            rc = subprocess.run(cmd, shell=True, cwd=proj.root).returncode
        else:
            words = env.split()
            try:
                req = hostenvs.request(words[0], tools=words[1:])
                hostenvs.plan(req)
            except ValueError as e:
                raise ui.Fatal(f"[deploy.android] environment {env}: {e}") from None
            he = hostenvs.build(req, layout)
            ui.log(f"environment {he.name} ({' '.join(req['toolsets'])})")
            cache = hostenvs.cache_dir(proj.name, layout)
            cache.mkdir(parents=True, exist_ok=True)
            rc = hostenvs.run(he, cmd, layout, extra={**hostenvs.cache_vars(cache), "WJTEST_CACHE": str(cache)},
                              cwd=proj.root).returncode
        if rc != 0:
            raise ui.Fatal(f"[deploy.android] command failed (exit status {rc})")
        ui.log(f"built in {time.time() - t0:.0f} s")
    return apk(proj)


def apk(proj) -> Path:
    """The APK [deploy.android] apk names (a pattern from the project's root): the newest
    match, the project's output folder left out."""
    sec = proj.section("deploy", "android")
    pattern = str(sec.get("apk") or DEFAULT_APK)
    out = proj.output.resolve()
    found = [p for p in proj.root.glob(pattern)
             if p.is_file() and p.suffix.lower() == ".apk" and out not in p.resolve().parents]
    if not found:
        hint = "wjtest deploy <device> builds it" if sec.get("command") else "build it first, or set [deploy.android] apk"
        raise ui.Fatal(f"no APK at {pattern} in {proj.root} ({hint})")
    return max(found, key=lambda p: p.stat().st_mtime)


def build_where(proj) -> str:
    """[deploy.android] build: "device" (the device's computer, the default) or "here"."""
    w = str(proj.section("deploy", "android").get("build") or "device")
    if w not in BUILD_WHERE:
        raise ui.Fatal(f"[deploy.android] build = {w!r}: \"device\" (where the device is) or \"here\"")
    return w


def builds_there(pl: Place, proj) -> bool:
    """Whether a node's device gets its APK from a build on that node (a project with a build
    command, not build = "here")."""
    return bool(pl.node) and bool(proj.section("deploy", "android").get("command")) and build_where(proj) == "device"


def _env_words(proj) -> list[str]:
    """[deploy.android] environment as words ([] for "none")."""
    env = str(proj.section("deploy", "android").get("environment", DEFAULT_ENV) or "none")
    return [] if env == "none" else env.split()


def _build_script(proj) -> str:
    """The build in a node's work folder (src/): [deploy.android] command in its environment
    there (the node's own tools for "none"), then the APK it made copied to .wjtest-apk/."""
    q = shlex.quote
    sec = proj.section("deploy", "android")
    cmd = util.expand(str(sec.get("command") or ""), proj.values("android", sec))
    words = _env_words(proj)
    run = f'W hostenv run {" ".join(map(q, words))} -- sh -c "$BUILD"' if words else 'sh -c "$BUILD"'
    return "\n".join([
        'W() { "$WJTEST_PYTHON" -m wjtest "$@"; }',
        f"BUILD={q(cmd)}",
        f"{run} || exit $?",
        f'APK=$("$WJTEST_PYTHON" -c {q(FIND_APK)} {q(str(sec.get("apk") or DEFAULT_APK))}) || exit 4',
        f'mkdir -p {APK_DIR} && cp "$APK" {APK_DIR}/ && echo "built: $APK" >&2',
    ]) + "\n"


def _build_licences(proj) -> dict:
    """This computer's acceptances the build's environment needs on a node."""
    from .. import hostenvs, licenses, toolsets
    words = _env_words(proj)
    if not words:
        return {}
    try:
        req = hostenvs.request(words[0], tools=words[1:])
    except ValueError as e:
        raise ui.Fatal(f"[deploy.android] environment {' '.join(words)}: {e}") from None
    ids = toolsets.needs_licences(req["toolsets"], "conda-linux")
    licenses.ask_ahead(ids)
    return licenses.to_send(ids)


def where_line(proj, node: str = "") -> str:
    """Where the build runs and in what, as one line: what the run's start and the target list say."""
    sec = proj.section("deploy", "android")
    if not sec.get("command"):
        return f"the APK at {sec.get('apk') or DEFAULT_APK}, as it is (no build command)"
    words = _env_words(proj)
    tools = f"in wjtest's {' '.join(words)} environment" if words else "with its own tools"
    return f"on {node}, {tools} there" if node else f"on this computer, {tools}"


class NodeBuild:
    """The project sent to a node's work folder and built there once; each of the node's
    devices then checked in that folder (on_device(..., work=)). remove() ends it."""

    def __init__(self, node: str, proj, layout: config.Layout, label: str):
        from ..run import nodehost, source
        self.node, self.proj = node, proj
        self.w = nodehost.Work(node, layout)
        self.w.send(source.from_dir(proj.root, proj.exclude).tar("src"), label)
        ui.log(f"on {node}: {self.w.path}")

    def build(self) -> None:
        sec = self.proj.section("deploy", "android")
        ui.heading(f"build on {self.node}: {util.expand(str(sec.get('command')), self.proj.values('android', sec))}")
        t0 = time.time()
        rc = self.w.run(_build_script(self.proj), licences=_build_licences(self.proj), cache_key=self.proj.name)
        if rc != 0:
            raise ui.Fatal(f"[deploy.android] command failed on {self.node} (exit status {rc})")
        ui.log(f"built on {self.node} in {time.time() - t0:.0f} s")

    def remove(self) -> None:
        self.w.remove()


@contextlib.contextmanager
def built_on(node: str, proj, layout: config.Layout, label: str):
    """A NodeBuild, built; removed after."""
    nb = NodeBuild(node, proj, layout, label)
    try:
        nb.build()
        yield nb
    finally:
        nb.remove()


# ---- on a device -----------------------------------------------------------------------------------

def _env_assignments(chk: dict) -> str:
    """[check.android] env, a table or one string of assignments, as a command's prefix."""
    env = chk.get("env") or ""
    if isinstance(env, dict):
        return " ".join(f"{k}={shlex.quote(str(v))}" for k, v in env.items())
    return str(env)


def _wait_s(chk: dict) -> float:
    from ..checks.installcheck import WAIT_S
    from ..run.core import duration
    w = chk.get("wait")
    if w is None or w == "":
        return WAIT_S
    try:
        return float(w) if not isinstance(w, str) else (duration(w) or WAIT_S)
    except (TypeError, ValueError):
        raise ui.Fatal(f"[check.android] wait = {w!r}: seconds, or a duration (\"15s\")") from None


def _script(pl: Place, apk_path: str, proj, *, check: bool, keep: str = "", sub: str = "") -> str:
    """What runs for a device, as a POSIX shell script of wjtest's own commands ($WJTEST_PYTHON:
    the wjtest of the computer it runs on; $WJTEST_OUT: where the try's report goes).
    check: I1-I5 (android open --check), then [check.android] command in the device's
    environment with ANDROID_SERIAL set; else the APK installed and started. keep (a device
    started for it): "always", "failed" (left running when it fails), "" (stopped). apk_path ""
    is the APK a node's build left in .wjtest-apk/. sub: the report's folder in $WJTEST_OUT (a
    work folder several devices share)."""
    from . import android
    q = shlex.quote
    chk = proj.section("check", "android")
    lines = ['W() { "$WJTEST_PYTHON" -m wjtest "$@"; }']
    if sub:
        lines.append(f'WJTEST_OUT="$WJTEST_OUT/{sub}"; export WJTEST_OUT; mkdir -p "$WJTEST_OUT"')
    if pl.new:
        lines += [f"ref=$(W android lease {q(pl.device + '@host')}) || exit 3",
                  'down() { W android down "$ref" >/dev/null 2>&1; }',
                  "trap 'down; exit 130' INT TERM"]
    elif not pl.vm:
        lines.append(f"ref={q(pl.on)}")
    phone = holds(pl) and check
    if phone:
        # A phone: held while this runs (others wait), its new apps removed after; its serial
        # for the command.
        lines += ['serial=$(W android hold "$ref" --pid $$ --label ' + q(f"{proj.name} check") + ") || exit 3",
                  'free() { W android release "$ref" --pid $$ >&2; }',
                  "trap 'free; exit 130' INT TERM"]
    on = q(pl.on) if pl.vm else '"$ref"'
    if not apk_path:
        lines.append(f'APK=$(ls {APK_DIR}/*.apk | head -n 1)')
    words = ["W", "android", "open", q(apk_path) if apk_path else '"$APK"', "--on", on, *(["--device", q(pl.device)] if pl.device else [])]
    if check:
        app = util.expand(str(chk.get("app") or ""), proj.values("android", chk))
        words += ["--check", "--wait", f"{_wait_s(chk):g}", *(["--app", q(app)] if app else []), "--out", '"$WJTEST_OUT"']
        if pl.vm and keep:
            words.append("--keep" if keep == "always" else "--keep-failed")
    lines += [" ".join(words), "rc=$?"]
    cmd = str(chk.get("command") or "") if check else ""
    if cmd and pl.vm:
        lines.append("echo '[check.android] command: not on a device in a VM (its adb is the VM'\"'\"'s)' >&2")
    elif cmd:
        cmd = util.expand(cmd, proj.values("android", chk))
        v = android.version_of(pl.device)
        env = android.env_name(v if v in android.API_LEVELS else android.DEFAULT_API)
        full = f"{_env_assignments(chk)} {cmd}".strip()
        # The app the checks installed goes first: the command (Gradle's connected tests)
        # installs its own build, which another computer's or environment's debug key signs, and
        # Android refuses an update signed by another key.
        lines += [f"CMD={q(full)}",
                  'if [ "$rc" = 0 ]; then',
                  '  PKG=$(grep -o \'"package": *"[^"]*"\' "$WJTEST_OUT/results.json" | head -n 1 | sed \'s/.*"\\([^"]*\\)"$/\\1/\')',
                  '  echo "-- ANDROID_SERIAL=${serial:-${ref#host/}}: $CMD" >&2',
                  f'  W hostenv run {q(env)} -- sh -c "export ANDROID_SERIAL=${{serial:-${{ref#host/}}}}; '
                  'if [ -n \'$PKG\' ]; then adb uninstall \'$PKG\' >/dev/null 2>&1; fi; $CMD"; rc=$?',
                  "fi"]
    if phone:
        lines.append("free")
    if pl.new:
        if keep == "always":
            lines.append('echo "left running: $ref" >&2')
        elif keep == "failed":
            lines.append('if [ "$rc" = 0 ]; then down; else echo "left running: $ref" >&2; fi')
        else:
            lines.append("down")
    lines.append('exit "$rc"')
    return "\n".join(lines) + "\n"


def _licences(pl: Place) -> dict:
    """This computer's acceptances a node's device environment needs (as a run sends them)."""
    from .. import licenses, toolsets
    ids = toolsets.needs_licences(["android-sdk", "android-emulator"], "conda-linux")
    licenses.ask_ahead(ids)
    return licenses.to_send(ids)


def _reports(proj) -> list[str]:
    pats = proj.section("check", "android").get("reports") or []
    return [pats] if isinstance(pats, str) else [str(x) for x in pats]


def on_device(pl: Place, apk_file: Path | None, proj, layout: config.Layout, out: Path, *, check: bool,
              keep: str = "", work: NodeBuild | None = None) -> int:
    """The script for one device, here or on its node; the try's report in out, the command's
    test reports in out/reports (summary.json: their counts). Its exit status. work: the node's
    build, whose folder and APK it uses (apk_file None)."""
    out.mkdir(parents=True, exist_ok=True)
    chk = proj.section("check", "android")
    pats = _reports(proj) if check and chk.get("command") and not pl.vm else []
    if not pl.node:
        t0 = time.time()
        from .. import hostenvs
        env = {**os.environ, "WJTEST_PYTHON": sys.executable, "WJTEST_OUT": str(out),
               "WJTEST_CACHE": str(hostenvs.cache_dir(proj.name, layout))}       # the build's, for the command's Gradle
        rc = subprocess.run(["sh", "-c", _script(pl, str(apk_file), proj, check=check, keep=keep)],
                            cwd=proj.root, env=env).returncode
        found = []
        for i, pat in enumerate(pats):
            for f in proj.root.glob(pat):
                if f.is_file() and f.stat().st_mtime >= t0 - 1:
                    d = out / "reports" / str(i) / f.relative_to(proj.root)
                    d.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(f, d)
                    found.append(d)
    else:
        rc, found = _on_node(pl, apk_file, proj, layout, out, check=check, keep=keep, pats=pats, work=work)
    (out / "device.json").unlink(missing_ok=True)
    if pats:
        rc = _summarize(found, out, pats) or rc
    return rc


def _on_node(pl: Place, apk_file: Path | None, proj, layout: config.Layout, out: Path, *, check: bool, keep: str,
             pats: list[str], work: NodeBuild | None = None) -> tuple[int, list[Path]]:
    from ..run import nodehost, source
    from ..run.reports import select
    licences = _licences(pl) if pl.new else {}
    if work is not None:
        return _in_build(pl, proj, out, check=check, keep=keep, pats=pats, work=work, licences=licences)
    w = nodehost.Work(pl.node, layout)
    data = source.from_dir(proj.root, proj.exclude).tar("src") if pats or (check and proj.section("check", "android").get("command")) \
        else _empty_src()
    buf = io.BytesIO(data)
    with tarfile.open(fileobj=buf, mode="a") as t:
        t.add(str(apk_file), arcname=f"src/{APK_DIR}/{apk_file.name}", recursive=False)
    try:
        w.send(buf.getvalue(), f"{proj.name} {'check' if check else 'deploy'}")
        ui.log(f"on {pl.node}: {w.path}")
        t0 = w.now() - 1
        rc = w.run(_script(pl, f"{APK_DIR}/{apk_file.name}", proj, check=check, keep=keep), licences=licences,
                   cache_key=proj.name)
        listed = w.files()
        w.fetch_into([f"out/{f}" for f, _ in listed["out"]], out)
        found = []
        if pats:
            new = [f for f, t in listed["src"] if t >= t0]
            for i, pat in enumerate(pats):
                got = w.fetch_into([f"src/{f}" for f in select(new, [pat])], out / "reports" / str(i))
                found += [out / "reports" / str(i) / g for g in got]
        return rc, found
    finally:
        w.remove()


def _in_build(pl: Place, proj, out: Path, *, check: bool, keep: str, pats: list[str], work: NodeBuild,
              licences: dict) -> tuple[int, list[Path]]:
    """One device of a node's build, in its work folder: its report in out/<out's name> there."""
    from ..run.reports import select
    w, sub = work.w, out.name
    t0 = w.now() - 1
    rc = w.run(_script(pl, "", proj, check=check, keep=keep, sub=sub), licences=licences, cache_key=proj.name)
    listed = w.files()
    w.fetch_into([f"out/{f}" for f, _ in listed["out"] if f.startswith(sub + "/")], out.parent)
    found = []
    if pats:
        new = [f for f, t in listed["src"] if t >= t0]
        for i, pat in enumerate(pats):
            got = w.fetch_into([f"src/{f}" for f in select(new, [pat])], out / "reports" / str(i))
            found += [out / "reports" / str(i) / g for g in got]
    return rc, found


def _empty_src() -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as t:
        d = tarfile.TarInfo("src")
        d.type, d.mode = tarfile.DIRTYPE, 0o755
        t.addfile(d)
    return buf.getvalue()


def _summarize(found: list[Path], out: Path, pats: list[str]) -> int:
    """The command's test reports read (JUnit, as Gradle writes them): summary.json, and 1
    when a test failed."""
    from ..run import reports as testreports
    if not found:
        ui.warn(f"no test report at {', '.join(pats)}")
        return 0
    tests = testreports.summarize(found)
    if not tests:
        return 0
    (out / "reports" / "summary.json").write_text(json.dumps(tests, indent=2) + "\n")
    (ui.ok if not tests["failed"] else ui.bad)(testreports.describe(tests))
    for f in tests["failures"][:10]:
        print(f"    {f}", flush=True)
    return 1 if tests["failed"] else 0


# ---- wjtest deploy, check and test -----------------------------------------------------------------

def _need(proj) -> None:
    if not configured(proj):
        raise ui.Fatal(f"no [deploy.android] or [check.android] in {proj.root / 'wjtest.toml'}")


def _target(pl: Place) -> dict:
    return {"kind": "android", "name": pl.spec, "ref": pl.spec, "os": "android", **({"node": pl.node} if pl.node else {})}


def deploy(pl: Place, proj, layout: config.Layout, run: str | None = None) -> int:
    """wjtest deploy <device>: built, installed on the running device and started."""
    from ..run.core import recorded
    _need(proj)
    out = proj.run_dir(run or util.run_id()) / _slug(pl.spec) / "deploy"
    with recorded(layout, "deploy", _target(pl), out, label=f"{proj.name} deploy", project=proj.name,
                  command=f"wjtest deploy {pl.spec}") as rec:
        if builds_there(pl, proj):
            with built_on(pl.node, proj, layout, f"{proj.name} deploy") as nb:
                rec.rc = on_device(pl, None, proj, layout, out, check=False, work=nb)
        else:
            f = build(proj, layout)
            ui.log(f"{f.relative_to(proj.root)} on {pl.spec}")
            rec.rc = on_device(pl, f, proj, layout, out, check=False)
    if rec.rc:
        raise ui.Fatal(f"{pl.spec}: installing the app failed")
    return 0


def check(pl: Place, proj, layout: config.Layout, run: str | None = None, out: Path | None = None,
          keep: str = "", apk_file: Path | None = None, work: NodeBuild | None = None) -> int:
    """wjtest check <device> (and each of wjtest test's devices): the APK the last deploy built
    (a node's device: built there, or work's build), I1-I5 on the device, then [check.android]
    command. A run of its own (Activity)."""
    from ..cli.guestcmds import check_data
    from ..run.core import recorded
    _need(proj)
    out = out or proj.run_dir(run or util.run_id()) / _slug(pl.spec)
    with recorded(layout, "check", _target(pl), out, label=f"{proj.name} check", project=proj.name,
                  command=f"wjtest check {pl.spec}") as rec:
        if work is not None:
            rec.rc = on_device(pl, None, proj, layout, out, check=True, keep=keep, work=work)
        elif apk_file is None and builds_there(pl, proj):
            with built_on(pl.node, proj, layout, f"{proj.name} check") as nb:
                rec.rc = on_device(pl, None, proj, layout, out, check=True, keep=keep, work=nb)
        else:
            f = apk_file or apk(proj)
            ui.log(f"{f.relative_to(proj.root)} on {pl.spec}")
            rec.rc = on_device(pl, f, proj, layout, out, check=True, keep=keep)
    ui.emit({"ref": pl.spec, **check_data(out, rec.rc)})
    if run is None:
        from .. import reporting
        reporting.finish(out.parent, "check", proj)
    return rec.rc


def test_devices(proj, layout: config.Layout, specs: list[str], run: str, out: Path, keep_failed: bool) -> list[dict]:
    """wjtest test's Android devices: the APK built once, then each device started for its
    check and stopped after (--keep-failed: one that failed left running). Each one's row, as
    testcmd.check_machines makes them."""
    rows: list[dict] = []
    places = []
    for s in specs:
        try:
            places.append(place(s, layout))
        except ui.Fatal as e:
            ui.meh(f"{s}: skipped ({e})")
            rows.append({"name": s, "kind": "device", "result": "skipped", "checks": "not a device here", "minutes": "",
                         "report": "", "data": {"why": str(e)}})
    if not places:
        return rows
    _need(proj)
    ui.heading("Android devices")
    here = [p for p in places if not builds_there(p, proj)]
    there: dict[str, list[Place]] = {}
    for p in places:
        if builds_there(p, proj):
            there.setdefault(p.node, []).append(p)
    for line in ([f"build: {where_line(proj)}"] if here else []) + [f"build: {where_line(proj, n)}" for n in there]:
        ui.log(line)

    def failed(group: list[Place], e: Exception) -> None:
        ui.bad(str(e))
        rows.extend({"name": p.spec, "kind": "device", "result": "error", "checks": "", "minutes": "", "report": "",
                     "data": {"why": str(e)}} for p in group)

    if here:
        try:
            f = build(proj, layout)
        except ui.Fatal as e:
            failed(here, e)
        else:
            _test_each(here, proj, layout, run, out, keep_failed, rows, apk_file=f)
    for node, group in there.items():
        nb = None
        try:
            nb = NodeBuild(node, proj, layout, f"{proj.name} test")
            nb.build()
        except ui.Fatal as e:
            failed(group, e)
        else:
            _test_each(group, proj, layout, run, out, keep_failed, rows, work=nb)
        finally:
            if nb is not None:
                nb.remove()
    return rows


def _test_each(places: list[Place], proj, layout: config.Layout, run: str, out: Path, keep_failed: bool,
               rows: list[dict], *, apk_file: Path | None = None, work: NodeBuild | None = None) -> None:
    from ..cli.guestcmds import check_data
    for pl in places:
        ui.heading(pl.spec)
        t0 = time.time()
        slug = _slug(pl.spec)
        result, why = "failed", ""
        try:
            rc = check(pl, proj, layout, run=run, out=out / slug, keep="failed" if keep_failed else "", apk_file=apk_file,
                       work=work)
            result = "passed" if rc == 0 else "failed"
        except ui.Fatal as e:
            ui.bad(f"{pl.spec}: {e}")
            result, why = "error", str(e)
        report = f"{slug}/report.md" if (out / slug / "report.md").exists() else ""
        data = check_data(out / slug, 0 if result == "passed" else 1)
        rows.append({"name": pl.spec, "kind": "device", "result": result, "checks": _checks_line(out / slug, data, result),
                     "minutes": f"{(time.time() - t0) / 60:.0f}", "report": report,
                     "data": {"ref": pl.spec, "why": why, **data}})


def _checks_line(out: Path, data: dict, result: str) -> str:
    """The summary's Checks for a device: I1-I5's counts, then the command's tests (or that the
    command failed, when the checks passed and the device still failed)."""
    from ..providers.container import counts
    from ..run import reports as testreports
    line = counts(out / "results.json")
    c = data.get("checks") or {}
    if data.get("tests"):
        line += f"; tests: {testreports.describe(data['tests'])}"
    elif result == "failed" and c and not c.get("not_passed"):
        line += "; command failed"
    return line


def _slug(spec: str) -> str:
    return re.sub(r"[^\w.@:-]", "@", spec).replace(":", "-")


# ---- wjtest targets ---------------------------------------------------------------------------------

def target_row(spec: str, layout: config.Layout, proj=None) -> dict:
    """A device target's row in `wjtest targets`: whether its Android version is installed here;
    for a node's, where its build runs."""
    from . import android
    try:
        pl = place(spec, layout)
    except ui.Fatal as e:
        return {"kind": "device", "name": spec, "state": "unusable", "on": "-", "detail": str(e).split(": ", 1)[-1]}
    if pl.node:
        detail = ("built and tested there" if builds_there(pl, proj) else "built here, tested there") \
            if proj is not None and configured(proj) else "on that computer"
        return {"kind": "device", "name": spec, "state": "ready", "on": pl.node, "detail": detail}
    if pl.vm:
        return {"kind": "device", "name": spec, "state": "ready", "on": pl.on.removeprefix("vm:"),
                "detail": "in a fresh VM of it"}
    if pl.on.startswith(android.HOST + "/"):
        d = android.host_device(pl.on.partition("/")[2], layout)
        if d is None:
            return {"kind": "device", "name": spec, "state": "unusable", "on": "this computer",
                    "detail": f"no device {pl.on.partition('/')[2]} here (wjtest android list)"}
        return {"kind": "device", "name": spec, "state": "ready", "on": "this computer",
                "detail": f"the phone {d['phone']}" if d.get("phone") else "running"}
    with contextlib.suppress(ValueError, ui.Fatal):
        if android.api_of(pl.device) in android.installed_apis(layout):
            return {"kind": "device", "name": spec, "state": "ready", "on": "this computer", "detail": ""}
    return {"kind": "device", "name": spec, "state": "to build", "on": "this computer",
            "detail": "its environment is installed at first use"}
