"""Environments on a host: an environment's toolsets installed on this computer for wjtest, in a
folder of wjtest's, apart from what the computer already has and from other environments.

    host-envs/<toolsets>-<key>/
        env/          the conda environment (conda-forge's packages, by the pinned micromamba)
        basics/       links to a few of the system's utilities (condaforge.BASICS)
        env.json      what it is: written last, so a folder without it is an unfinished build

The key is made like a layer's: the host's conda family and architecture, the packages, the
checks, micromamba's version. Two projects asking for different versions get two folders; the
same request is built once and reused. Conda environments can't be moved once made, so each is
built where it stays, under a lock, and an unfinished one is removed and built again.

Not a sandbox: a command in an environment still runs as the user, with the user's files. What it
isolates is the tools: only the environment's programs (and basic utilities) are on PATH, and the
user's variables that would point a build elsewhere (JAVA_HOME, PKG_CONFIG_PATH, ...) are dropped."""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

from . import condaforge, config, toolsets, ui, util

FORMAT = 1                     # env.json's; part of the key, so a change builds environments again
# The user's settings that would send a build or a tool elsewhere than the environment: dropped
# from what a command in it gets (CONDA* and MAMBA* too: condaforge.env()).
DROP = {"JAVA_HOME", "_JAVA_OPTIONS", "JAVA_TOOL_OPTIONS", "JDK_JAVA_OPTIONS", "CLASSPATH", "MAVEN_HOME", "M2_HOME",
        "GRADLE_HOME", "PYTHONPATH", "PYTHONHOME", "PYTHONSTARTUP", "VIRTUAL_ENV", "PIPX_HOME", "UV_PYTHON",
        "LD_LIBRARY_PATH", "LD_PRELOAD", "DYLD_LIBRARY_PATH", "DYLD_FALLBACK_LIBRARY_PATH", "DYLD_INSERT_LIBRARIES",
        "DYLD_FRAMEWORK_PATH", "PKG_CONFIG_PATH", "PKG_CONFIG_LIBDIR", "PKG_CONFIG_SYSROOT_DIR", "CMAKE_PREFIX_PATH",
        "CMAKE_MODULE_PATH", "CMAKE_TOOLCHAIN_FILE", "CPATH", "C_INCLUDE_PATH", "CPLUS_INCLUDE_PATH", "LIBRARY_PATH",
        "CFLAGS", "CXXFLAGS", "CPPFLAGS", "LDFLAGS", "CC", "CXX", "FC", "AR", "LD", "GOROOT", "GOPATH", "GOBIN",
        "CARGO_HOME", "RUSTUP_HOME", "RUSTUP_TOOLCHAIN", "NODE_PATH", "npm_config_prefix", "NPM_CONFIG_PREFIX",
        "GEM_HOME", "GEM_PATH", "PERL5LIB", "ANDROID_HOME", "ANDROID_SDK_ROOT", "ANDROID_NDK_HOME", "ANDROID_USER_HOME",
        "QTDIR", "QT_PLUGIN_PATH"}


@dataclass
class HostEnv:
    name: str                  # the folder's name: <toolsets>-<key>
    path: Path

    @property
    def prefix(self) -> Path:
        return self.path / "env"

    @property
    def record_file(self) -> Path:
        return self.path / "env.json"

    def record(self) -> dict | None:
        try:
            return json.loads(self.record_file.read_text())
        except (OSError, ValueError):
            return None

    @property
    def complete(self) -> bool:
        return self.record() is not None


def root(layout: config.Layout | None = None) -> Path:
    return (layout or config.Layout()).root / "host-envs"


def _arch() -> str:
    from .host import hostos
    return {"x86_64": "amd64", "aarch64": "arm64"}.get(hostos.host_arch(), hostos.host_arch())


def request(text: str = "", tools: list[str] | tuple = (), project=None) -> dict:
    """What an environment on the host is asked for: a named environment (c-cmake, a+b, a@b,
    a+cmake=3.31.*; its levels merged into one, as one folder holds them all) and/or toolsets by
    name. A toolset given with its version beside an environment that has it takes that version
    (android-emulator with android-emulator=34). ValueError for what a host can't have: a
    distribution's packages (a plain packages list), vcpkg libraries."""
    from . import versions
    from .containers import envs
    reqs = [lv["request"] for lv in envs.levels_of(text, project=project)] if text else []
    if not reqs and not tools:
        raise ValueError("no environment or toolsets asked for")
    merged = envs.merge_requests(reqs) if reqs else {"toolsets": [], "packages": []}
    pins = versions.pinned(list(tools))
    merged = envs.with_versions(merged, pins)
    merged["toolsets"] = [*merged["toolsets"], *(t for t in tools if t not in pins)]
    req = envs.normalize_request(merged)
    pk = req.get("packages") or []
    if isinstance(pk, list) and pk:
        raise ValueError(f"packages {' '.join(pk)}: a distribution's packages can't be installed on a host; "
                         "name conda-forge's instead (packages = { conda = [...] }), or use a container or VM")
    if req.get("vcpkg"):
        raise ValueError("vcpkg libraries aren't available in an environment on a host yet")
    return req


def _conda_packages(req: dict) -> list[str]:
    pk = req.get("packages") or {}
    return list(pk.get("conda") or []) if isinstance(pk, dict) else []


def plan(req: dict, family: str = "", arch: str = "") -> toolsets.Plan:
    """The toolsets' plan on this host's conda family. ValueError names the ones a host can't have."""
    family, arch = family or toolsets.host_family(), arch or _arch()
    try:
        return toolsets.plan(req["toolsets"], family, "", arch)
    except ValueError as e:
        raise ValueError(f"{e}: not in an environment on this computer (conda-forge hasn't it, or it installs "
                         "system-wide); a container or VM target has it") from None


def key(req: dict, family: str = "", arch: str = "") -> str:
    family, arch = family or toolsets.host_family(), arch or _arch()
    p = plan(req, family, arch)
    mm = toolsets.entry("micromamba", "macos" if family == "conda-macos" else "") or {}
    scripts = {n: hashlib.sha256(f.read_bytes()).hexdigest() for n, f in toolsets.script_files(p).items()}
    what = {"format": FORMAT, "family": family, "arch": arch, "channel": condaforge.CHANNEL,
            "packages": [*p.packages, *_conda_packages(req)], "checks": p.checks, "micromamba": str(mm.get("version", "")),
            "steps": [[st.id, st.script, st.env] for st in p.steps], "scripts": scripts, "path": p.path, "env": p.env}
    from . import usertoolsets
    if custom := usertoolsets.in_plan([*p.ids, *p.below]):
        what["custom"] = {t: usertoolsets.digest(t) for t in custom}     # a changed definition: another environment
    return hashlib.sha256(json.dumps(what, sort_keys=True).encode()).hexdigest()[:12]


def name_of(req: dict, k: str) -> str:
    from .run.env import slug
    words = "-".join(t.split("=")[0] for t in req["toolsets"]) or "packages"
    return f"{slug(words)[:40].rstrip('-')}-{k}"


def get(req: dict, layout: config.Layout | None = None) -> HostEnv:
    """The environment's folder for a request (built or not)."""
    k = key(req)
    n = name_of(req, k)
    return HostEnv(n, root(layout) / n)


def environ(he: HostEnv, base: dict | None = None, layout: config.Layout | None = None,
            paths: list[str] | None = None, sdkroot: str | None = None, tool_env: dict | None = None) -> dict[str, str]:
    """What a command in the environment gets: the user's variables without DROP's (and without
    their conda settings), PATH = the environment's bin, its toolsets' own folders (conda_path,
    a download's path: `paths`, else its record's), then its basics only; its toolsets' own
    variables (ANDROID_HOME: `tool_env`, else its record's; fill() says what {prefix} and the
    other names in them are); on macOS SDKROOT, Apple's SDK (`sdkroot`, else its record's),
    which conda-forge's compilers link the system's libraries from."""
    base = dict(os.environ if base is None else base)
    rec = (he.record() or {}) if paths is None or sdkroot is None or tool_env is None else {}
    if paths is None:
        paths = rec.get("path") or []
    if sdkroot is None:
        sdkroot = rec.get("sdkroot") or ""
    if tool_env is None:
        tool_env = rec.get("env") or {}
    out = {k: v for k, v in base.items() if k not in DROP and not k.startswith(("CONDA", "MAMBA"))}
    out.update({"CONDA_PREFIX": str(he.prefix), "CONDA_DEFAULT_ENV": str(he.prefix), "CONDA_SHLVL": "1",
                "CONDARC": os.devnull})
    out["PATH"] = os.pathsep.join([str(he.prefix / "bin"), *(str(he.prefix / x) for x in paths), str(he.path / "basics")])
    if sdkroot:
        out["SDKROOT"] = sdkroot
    out.update({k: fill(str(v), he, layout) for k, v in tool_env.items()})
    if "ANDROID_ADB_SERVER_PORT" in out:
        # wjtest's adb server, whichever environment starts it, offers wjtest's key (the one
        # Android devices here run with, and the one a phone joined here allowed).
        key = adb_key(layout)
        if key.is_file():
            out["ADB_VENDOR_KEYS"] = str(key)
    return out


def adb_key(layout: config.Layout | None = None) -> Path:
    """wjtest's adb key on this computer (mobile/android.py: adb's HOME is wjtest's)."""
    return (layout or config.Layout()).root / "android" / "home" / ".android" / "adbkey"


ADB_PORTS = 20000           # wjtest's adb server on a host: this port plus the user's id (adb_port())


def adb_port() -> int:
    """The port of wjtest's adb server for this user: never adb's own (5037, the user's), and
    each user's own (a server answers whoever connects to its port)."""
    uid = os.getuid() if hasattr(os, "getuid") else 0
    return ADB_PORTS + uid % 10000


def fill(value: str, he: HostEnv, layout: config.Layout | None = None) -> str:
    """A toolset's variable with its names filled in: {prefix} the environment's folder, {data}
    wjtest's data folder (what outlives an environment: an Android debug key), {adb_port}
    adb_port()."""
    return (value.replace("{prefix}", str(he.prefix)).replace("{data}", str((layout or config.Layout()).root))
            .replace("{adb_port}", str(adb_port())))


# Where the tools keep what they download and build, beyond run/env.py's CACHE_VARS (which
# containers and VMs have too): on a host those would otherwise be the user's home folder
# (~/.cache, ~/Library/Caches, ~/.m2, ~/go).
HOST_CACHE_VARS = {"XDG_CACHE_HOME": "xdg", "UV_CACHE_DIR": "uv", "GOPATH": "go", "npm_config_devdir": "node-gyp"}


def cache_vars(d: Path, base: dict | None = None) -> dict[str, str]:
    """The tools' caches in folder `d` (a project's build cache): run/env.py's CACHE_VARS, the
    host's own, and Maven's repository (MAVEN_OPTS, after the user's own options)."""
    from .run import env as envmod
    out = {**envmod.cache_env(str(d)), **{k: str(d / v) for k, v in HOST_CACHE_VARS.items()}}
    base = os.environ if base is None else base
    out["MAVEN_OPTS"] = f"{base.get('MAVEN_OPTS', '')} -Dmaven.repo.local={d / 'm2'}".strip()
    # Go makes its module cache read-only unless asked not to: then the folder can be removed.
    out["GOFLAGS"] = f"{base.get('GOFLAGS', '')} -modcacherw".strip()
    return out


def remove_tree(path: Path) -> None:
    """A folder and all in it, read-only files and folders too (a Go module cache made before
    -modcacherw, a package's own). Gone, or OSError."""
    import stat

    def writable(func, p, _exc):
        for x in (os.path.dirname(p), p):
            with contextlib.suppress(OSError):
                os.chmod(x, os.lstat(x).st_mode | stat.S_IWUSR | stat.S_IXUSR | stat.S_IRUSR)
        func(p)
    if path.is_dir() and not path.is_symlink():
        if sys.version_info >= (3, 12):
            shutil.rmtree(path, onexc=writable)
        else:
            shutil.rmtree(path, onerror=writable)   # 3.11: onexc is 3.12's


def cache_dir(key: str, layout: config.Layout | None = None) -> Path:
    """A project's build cache on this computer (a run's WJTEST_CACHE on host): by its key, the
    source's name by default, so a run and a terminal in the same folder share it."""
    from .run.env import slug
    return (layout or config.Layout()).root / "cache" / "host" / slug(key)


def macos_sdk() -> str:
    """Apple's macOS SDK (the Command Line Tools' or Xcode's): every program links libSystem from
    it, and conda-forge's compilers are pointed at it rather than bringing one. "" without one."""
    try:
        r = subprocess.run(["xcrun", "--sdk", "macosx", "--show-sdk-path"], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return r.stdout.strip() if r.returncode == 0 else ""


def _installed(out: str) -> list[dict]:
    """micromamba list --json: a list, or (2.x) {"packages": [...]}, as [{name, version}]."""
    try:
        data = json.loads(out)
        rows = data.get("packages", []) if isinstance(data, dict) else data
        return [{"name": x["name"], "version": x["version"]} for x in rows]
    except (ValueError, KeyError, TypeError, AttributeError):
        return []


# Activation, as conda's does it once CONDA_PREFIX and PATH are set (environ()): each package's
# etc/conda/activate.d/*.sh sourced (openjdk's sets JAVA_HOME), then the command.
ACTIVATE = 'for f in "$CONDA_PREFIX"/etc/conda/activate.d/*.sh; do [ -f "$f" ] && . "$f"; done; exec "$@"'


def command(he: HostEnv, argv: list[str]) -> list[str]:
    """argv in the environment, activated; its variables are environ()'s."""
    return [str(he.path / "basics" / "sh"), "-c", ACTIVATE, "wjtest-env", *argv]


def run(he: HostEnv, command_: str, layout: config.Layout | None = None, paths: list[str] | None = None,
        sdkroot: str | None = None, extra: dict | None = None, tool_env: dict | None = None,
        **kw) -> subprocess.CompletedProcess:
    """A shell command in the environment (`extra`: variables added: the tools' caches)."""
    return subprocess.run(command(he, ["sh", "-c", command_]),
                          env={**environ(he, layout=layout, paths=paths, sdkroot=sdkroot, tool_env=tool_env),
                               **(extra or {})}, **kw)


def _install(he: HostEnv, st: toolsets.Step, p: toolsets.Plan, sdkroot: str, layout: config.Layout | None) -> None:
    """A download toolset's script, in the environment, as the user: its files in a folder of
    the environment's, PREFIX its folder there. ui.Fatal when it fails (its last lines)."""
    work = he.path / f"install-{st.id}"
    remove_tree(work)
    work.mkdir(parents=True)
    for name, f in toolsets.script_files(toolsets.Plan(steps=[st])).items():
        shutil.copy2(f, work / name)
    env = {**environ(he, layout=layout, paths=p.path, sdkroot=sdkroot, tool_env=p.env), **st.env,
           "PREFIX": str(he.prefix / st.env["PREFIX"])}
    proc = subprocess.Popen(command(he, ["sh", st.script]), cwd=work, env=env, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True)
    tail: list[str] = []
    for line in proc.stdout or []:
        line = line.rstrip("\n")
        tail = [*tail[-19:], line]
        if line.startswith("wjtest: toolset"):
            ui.log(line.removeprefix("wjtest: "))
    if proc.wait() != 0:
        raise ui.Fatal(f"environment {he.name}: {st.id}'s installer failed:\n" + "\n".join(tail))
    remove_tree(work)


def licences_needed(req: dict, layout: config.Layout | None = None, family: str = "") -> list[str]:
    """The licences a request's environment needs here: none once it is built (build)."""
    family = family or toolsets.host_family()
    try:
        if get(req, layout).complete:
            return []
    except ValueError:
        pass                                    # what it can't have: its build says so
    return toolsets.needs_licences(req["toolsets"], family)


def build(req: dict, layout: config.Layout | None = None) -> HostEnv:
    """The environment for a request, built once (under a lock) and then reused: licences first
    (for a build: one built already is used as it is, as a layer is), then conda-forge's packages
    into its folder, its toolsets' installers and checks, its record last. ui.Fatal says why it
    couldn't be."""
    layout = layout or config.Layout()
    family = toolsets.host_family()
    p = plan(req, family)
    he = get(req, layout)
    if not he.complete:
        toolsets.need_licences(req["toolsets"], family)
        from . import usertoolsets
        usertoolsets.need_reviewed(p.ids, layout)          # a user's script runs here as this user
    he.path.parent.mkdir(parents=True, exist_ok=True)
    lock = util.lock_file(he.path.parent / f"{he.name}.lock", wait_s=3600)
    try:
        if he.complete:
            condaforge.basics(he.path / "basics")      # what BASICS has gained since it was built
            touch(he)
            return he
        if he.path.exists():
            ui.log(f"{he.name}: an unfinished build, removed")
            remove_tree(he.path)
        packages = [*p.packages, *_conda_packages(req)]
        mm = condaforge.micromamba(layout)
        ui.log(f"environment {he.name}: {len(packages)} packages from {condaforge.CHANNEL} ({' '.join(packages)})")
        t0 = time.time()
        he.path.mkdir(parents=True)
        condaforge.basics(he.path / "basics")
        r = subprocess.run([str(mm), "create", "-y", "-p", str(he.prefix), "-c", condaforge.CHANNEL, "--override-channels",
                            *packages], env=condaforge.env(layout), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        if r.returncode != 0:
            remove_tree(he.path)
            raise ui.Fatal(f"environment {he.name}: micromamba couldn't install it:\n" + "\n".join(r.stdout.strip().splitlines()[-20:]))
        sdk = macos_sdk() if family == "conda-macos" else ""
        try:
            for st in p.steps:
                _install(he, st, p, sdk, layout)
        except ui.Fatal:
            remove_tree(he.path)
            raise
        # The checks with HOME and the tools' caches in a folder of their own, removed after: a
        # tool's first run writes its settings and caches (powershell's ~/.cache/powershell).
        scratch = he.path / "checks"
        for tid, check in p.checks:
            scratch.mkdir(exist_ok=True)
            c = run(he, check, layout, paths=p.path, sdkroot=sdk, tool_env=p.env, capture_output=True, text=True,
                    extra={**cache_vars(scratch / "cache"), "HOME": str(scratch)})
            if c.returncode != 0:
                remove_tree(he.path)
                raise ui.Fatal(f"environment {he.name}: {tid}'s check failed ({check}): "
                               + " ".join((c.stderr or c.stdout).strip().splitlines()[-6:]))
        remove_tree(scratch)
        devices = _probe_devices(he, req, p, sdk, layout)
        installed = subprocess.run([str(mm), "list", "-p", str(he.prefix), "--json"], env=condaforge.env(layout),
                                   capture_output=True, text=True)
        listed = _installed(installed.stdout)
        now = time.strftime("%Y-%m-%dT%H:%M:%S")
        from . import licenses
        lics = {lic: licenses.accepted_how(lic) for lic in toolsets.needs_licences(req["toolsets"], family)}
        rec = {"name": he.name, "format": FORMAT, "family": family, "arch": _arch(), "toolsets": req["toolsets"],
               **({"licenses": lics} if lics else {}), **({"devices": devices} if devices else {}),
               **({"custom_toolsets": custom} if (custom := _custom_record(p)) else {}),
               "packages": packages, "path": p.path, "env": p.env, "installed": listed, **({"sdkroot": sdk} if sdk else {}), "built": now, "used": now, "seconds": round(time.time() - t0)}
        tmp = he.record_file.with_suffix(".part")
        tmp.write_text(json.dumps(rec, indent=1) + "\n")
        tmp.rename(he.record_file)
        ui.log(f"environment {he.name}: built in {rec['seconds']} s, {len(listed)} packages")
        return he
    finally:
        lock.close()


def _probe_devices(he: HostEnv, req: dict, p: toolsets.Plan, sdk: str, layout: config.Layout | None) -> dict:
    """Each of its toolsets that runs devices, checked by its driver (mobile/drivers.py):
    {toolset: {ok, why}}. One that fails leaves the environment built, unusable for devices."""
    from .mobile import drivers
    out = {}
    for tid in [*p.ids, *p.below]:
        try:
            defn = drivers.definition(tid)
        except drivers.DefinitionError as e:
            out[tid] = {"ok": False, "why": str(e)}
            continue
        if defn is None:
            continue

        def go(cmd: str) -> subprocess.CompletedProcess:
            return run(he, cmd, layout, paths=p.path, sdkroot=sdk, tool_env=p.env, capture_output=True)
        ok, why = drivers.probe(defn, go)
        out[tid] = {"ok": ok, "why": why, "driver": f"{defn['driver']}@{defn['contract']}"}
        if not ok:
            ui.warn(f"environment {he.name}: {tid}'s devices can't run: {why}")
    return out


def devices_usable(he: HostEnv, tid: str, layout: config.Layout | None = None) -> tuple[bool, str]:
    """Whether the environment's devices of toolset tid can run: its driver's check at build
    (one built before the check was made is checked now, and the answer kept)."""
    rec = he.record()
    if rec is None:
        return False, "it isn't built"
    got = (rec.get("devices") or {}).get(tid)
    if got is None:
        from .mobile import drivers
        try:
            defn = drivers.definition(tid)
        except drivers.DefinitionError as e:
            return False, str(e)
        if defn is None:
            return False, f"{tid} runs no devices"
        paths = list(rec.get("path") or [])

        def go(cmd: str) -> subprocess.CompletedProcess:
            return run(he, cmd, layout, paths=paths, sdkroot=rec.get("sdkroot") or "", tool_env=rec.get("env") or {},
                       capture_output=True)
        ok, why = drivers.probe(defn, go)
        got = {"ok": ok, "why": why, "driver": f"{defn['driver']}@{defn['contract']}"}
        rec["devices"] = {**(rec.get("devices") or {}), tid: got}
        with contextlib.suppress(OSError):
            _write_record(he, rec)
    return bool(got["ok"]), str(got.get("why") or "")


def _custom_record(p: toolsets.Plan) -> dict:
    """The user toolsets an environment was built with: {id: {digest, from, entry}}, kept with it
    (its page says what it is and where it came from)."""
    from . import usertoolsets
    out = {}
    for tid in usertoolsets.in_plan(p.ids):
        t = usertoolsets.entries()[tid]
        out[tid] = {"digest": usertoolsets.digest(tid), "from": t.get("_origin", ""),
                    "entry": {k: v for k, v in t.items() if not k.startswith("_")}}
    return out


def _write_record(he: HostEnv, rec: dict) -> None:
    tmp = he.record_file.with_suffix(".part")
    tmp.write_text(json.dumps(rec, indent=1) + "\n")
    tmp.rename(he.record_file)


def touch(he: HostEnv) -> None:
    rec = he.record()
    if rec is not None:
        rec["used"] = time.strftime("%Y-%m-%dT%H:%M:%S")
        _write_record(he, rec)


def keep(name: str, on: bool = True, layout: config.Layout | None = None) -> None:
    """An environment kept on this computer (never removed by gc, as a named VM isn't), or a
    cache again (removed when unused for [host] unused_tools_days). ValueError: no such one."""
    he = HostEnv(name, root(layout) / name)
    rec = he.record() if "/" not in name and name not in ("", ".", "..") else None
    if rec is None:
        raise ValueError(f"no environment {name} on this computer (wjtest hostenv list)")
    rec["kept"] = bool(on)
    _write_record(he, rec)


def size(path: Path) -> int:
    """Bytes in a folder (each hard-linked file once: conda links files from its package cache)."""
    seen, total = set(), 0
    for dirpath, _, files in os.walk(path):
        for f in files:
            try:
                st = os.lstat(os.path.join(dirpath, f))
            except OSError:
                continue
            if (st.st_dev, st.st_ino) not in seen:
                seen.add((st.st_dev, st.st_ino))
                total += st.st_size
    return total


def listing(layout: config.Layout | None = None, sizes: bool = True) -> list[dict]:
    """[{name, toolsets, packages, built, used, kept, bytes, complete}], newest use first."""
    out = []
    d = root(layout)
    for p in sorted(d.iterdir()) if d.is_dir() else []:
        if not p.is_dir():
            continue
        rec = HostEnv(p.name, p).record()
        row = {"name": p.name, "complete": rec is not None,
               **({k: rec.get(k) for k in ("toolsets", "packages", "built", "used")} | {"kept": bool(rec.get("kept"))}
                  if rec else {})}
        if sizes:
            row["bytes"] = size(p)
        out.append(row)
    return sorted(out, key=lambda r: r.get("used") or "", reverse=True)


def folder_of(name: str, layout: config.Layout | None = None) -> Path:
    """An environment's folder by its name. ValueError: no such one."""
    p = root(layout) / name
    if not name or "/" in name or name.startswith(".") or not p.is_dir():
        raise ValueError(f"no environment {name} here")
    return p


def details(name: str, layout: config.Layout | None = None) -> dict:
    """One environment in detail: its record's facts (toolsets, the packages asked for and those
    installed, its family and architecture, built, used, how long it took, kept, licences), its
    size, and the Android SDK's packages when it has one ([{path, version}], from each package's
    package.xml). ValueError: no such environment."""
    p = folder_of(name, layout)
    he = HostEnv(name, p)
    rec = he.record() or {}
    out = {"name": name, "complete": bool(rec), "bytes": size(p),
           **{k: rec.get(k) for k in ("toolsets", "packages", "installed", "family", "arch", "built", "used", "seconds", "licenses")},
           "kept": bool(rec.get("kept"))}
    home = (rec.get("env") or {}).get("ANDROID_HOME")
    out["sdk"] = sdk_packages(Path(fill(home, he, layout))) if home else []
    return out


def sdk_packages(sdk: Path) -> list[dict]:
    """The Android SDK's installed packages in folder sdk: [{path, version}] (sdkmanager's names:
    platform-tools, system-images;android-35;google_apis;x86_64), from their package.xml."""
    import re
    out = []
    if not sdk.is_dir():
        return out
    for dirpath, dirs, files in os.walk(sdk):
        if "package.xml" in files:
            dirs[:] = []                          # a package's own folders: not packages
            with contextlib.suppress(OSError):
                text = Path(dirpath, "package.xml").read_text(errors="replace")
                path = re.search(r'<localPackage[^>]*\bpath="([^"]+)"', text)
                rev = re.search(r"<revision>(.*?)</revision>", text, re.S)
                ver = ".".join(re.findall(r"<(?:major|minor|micro)>(\d+)</", rev.group(1))) if rev else ""
                if path:
                    out.append({"path": path.group(1), "version": ver})
    return sorted(out, key=lambda x: x["path"])


def _inside(name: str, rel: str, layout: config.Layout | None) -> Path:
    """A path in an environment's folder ("/" its top), not outside it however its links go.
    ValueError: outside it, or no such environment."""
    top = folder_of(name, layout).resolve()
    parts = [x for x in (rel or "/").split("/") if x and x != "."]
    if ".." in parts:
        raise ValueError("no .. in paths")
    p = top.joinpath(*parts)
    if p.resolve() != top and top not in p.resolve().parents:
        raise ValueError(f"/{'/'.join(parts)} leads outside the environment")
    return p


def ls(name: str, rel: str, layout: config.Layout | None = None) -> list[dict]:
    """A folder of an environment: [{name, kind (d f l o), size, mtime, mode, link}], read-only.
    ValueError: not a folder of it."""
    import stat as st_
    d = _inside(name, rel, layout)
    if not d.is_dir():
        raise ValueError(f"{rel}: not a folder")
    out = []
    for e in sorted(os.scandir(d), key=lambda e: e.name):
        try:
            s = e.stat(follow_symlinks=False)
        except OSError:
            continue
        kind = "d" if st_.S_ISDIR(s.st_mode) else "f" if st_.S_ISREG(s.st_mode) else "l" if st_.S_ISLNK(s.st_mode) else "o"
        out.append({"name": e.name, "kind": kind, "size": s.st_size, "mtime": int(s.st_mtime), "mode": s.st_mode,
                    "link": os.readlink(e.path) if kind == "l" else ""})
    return out


def cat(name: str, rel: str, limit: int, layout: config.Layout | None = None) -> tuple[bytes, int]:
    """A file of an environment: its first `limit` bytes and its size. ValueError: not a file
    of it (a link is followed only while it stays inside)."""
    f = _inside(name, rel, layout)
    if not f.is_file():
        raise ValueError(f"{rel}: not a file")
    with open(f, "rb") as fh:
        return fh.read(limit), f.stat().st_size


def remove(name: str, layout: config.Layout | None = None) -> None:
    """One environment's folder, under its lock (not while it's being built). ValueError: no such one."""
    p = folder_of(name, layout)
    d = p.parent
    lock = util.lock_file(d / f"{name}.lock", wait_s=0)
    try:
        remove_tree(p)
    finally:
        lock.close()
    (d / f"{name}.lock").unlink(missing_ok=True)


def in_use(layout: config.Layout | None = None) -> set[str]:
    """Environments something runs from now: Android devices on this computer (their emulators)."""
    from .mobile import android
    return {d["env"] for d in android.host_devices(layout) if d["env"]}


def gc(layout: config.Layout | None = None, dry_run: bool = False, now: float | None = None) -> list[tuple[Path, str]]:
    """What the clean-up of unused layers removes here too: an environment not used for
    [host] unused_tools_days (0: never) unless kept, and an unfinished build no one is making; then, when
    one went, micromamba's packages none of the others link. Not one being built (its lock) or
    run from (in_use). [(folder, why)]."""
    from .catalog import vmenvs
    layout = layout or config.Layout()
    d, days = root(layout), vmenvs.unused_days()
    now = time.time() if now is None else now
    busy = in_use(layout)
    out: list[tuple[Path, str]] = []
    for p in sorted(d.iterdir()) if d.is_dir() else []:
        if not p.is_dir() or p.name in busy:
            continue
        rec = HostEnv(p.name, p).record()
        if rec is None:
            why = "an unfinished build"
        elif rec.get("kept"):
            continue                            # kept on this computer (keep)
        else:
            try:
                used = time.mktime(time.strptime(str(rec.get("used") or rec.get("built")), "%Y-%m-%dT%H:%M:%S"))
            except (TypeError, ValueError):
                continue
            if not days or now - used < days * 86400:
                continue
            why = f"not used for {days:g} days"
        if not dry_run:
            try:
                remove(p.name, layout)
            except (OSError, ValueError):
                continue                        # being built (its lock), or not all of it went
        out.append((p, why))
    if out and not dry_run and (layout.downloads).is_dir():
        with contextlib.suppress(OSError, RuntimeError, subprocess.SubprocessError):
            if any(layout.downloads.glob("micromamba-*/micromamba")):     # never downloaded for this
                clean_cache(layout)
    return out


def clean_cache(layout: config.Layout | None = None) -> str:
    """micromamba's package cache: downloads and packages no environment links (conda-forge's
    index stays). Returns micromamba's summary."""
    mm = condaforge.micromamba(layout)
    r = subprocess.run([str(mm), "clean", "-y", "--tarballs", "--packages"], env=condaforge.env(layout),
                       capture_output=True, text=True)
    return (r.stdout or r.stderr).strip().splitlines()[-1] if (r.stdout or r.stderr).strip() else ""


def human(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit in ("B", "KB") else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n} B"

