"""Desktop containers: the project built and checked in each, in parallel (wjtest test).

Three levels of image per target, like a machine's base, setup and project layers
:

    wjtest-<target>:base                      a clean install of the desktop, nothing of wjtest's
      └─ wjtest-<target>                      wjtest's setup: session, VNC, an audio sink, its tools
           └─ wjtest-<target>:<project>-<hash>   the project's packages and session hooks ([prepare])

The base is built from recipes/docker/<target>/Dockerfile, the setup from
docker/common/setup.Dockerfile on it, both with recipes/ as the context. Each carries its
recipe's hash (label wjtest.recipe), so the UI can tell one built from an older recipe;
`container setup` builds the setup again on the base it has (seconds), `container update`
both, with a fresh distribution image. Project images are built by `wjtest test` when
missing, from a generated Dockerfile.
"""

from __future__ import annotations

import collections
import collections.abc
import contextlib
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

from .. import RECIPES
from ..checks import bundle
from .. import config, progress, ui, util
from ..project import Project

STAGE = "/tmp/wjtest-prepare"


class _Targets(collections.abc.Sequence):
    """The container targets: the container blueprints (recipes/blueprints/, the user's),
    read again when they change on disk. A list for everything that iterates or tests it."""

    def __init__(self):
        self._sig = None
        self._names: list[str] = []

    def _now(self) -> list[str]:
        from ..catalog import blueprints
        sig = []
        for d, _ in blueprints._dirs():
            if d.is_dir():
                sig += [(str(p), p.stat().st_mtime_ns) for p in d.glob("*/blueprint.toml")]
        sig = tuple(sorted(sig))
        if sig != self._sig:
            self._names, self._sig = blueprints.of_kind("container"), sig
        return self._names

    def __getitem__(self, i):
        return self._now()[i]

    def __len__(self):
        return len(self._now())

    def __contains__(self, x):
        return x in self._now()

    def __iter__(self):
        return iter(list(self._now()))

    def __repr__(self):
        return repr(self._now())


TARGETS = _Targets()
# wjtest's setup image's protocol: what the session, agent and setup expect
# of each other, recorded on each setup image (wjtest.setup_protocol). Raised only when they
# change in a way an older setup can't follow; a layer whose setup is below MIN_SETUP_PROTOCOL
# is refused, saying to rebuild it. 2: wjtest's files under /wjtest.
SETUP_PROTOCOL = 2
MIN_SETUP_PROTOCOL = 2


def blueprint(target: str):
    from ..catalog import blueprints
    bp = blueprints.load(target)
    if bp.kind != "container":
        ui.die(f"{target} is not a container blueprint")
    return bp


def _desk(target: str) -> dict:
    bp = blueprint(target)
    return (bp.manifest.get("desktops") or {}).get(bp.desktop) or {}


def distro(target: str) -> str:
    """A target's distribution, for a project's per-distribution package lists ([prepare.linux]
    packages = { apt = [...], "ubuntu-24.04" = [...] })."""
    sysm = blueprint(target).manifest.get("system", {})
    return str(sysm.get("distro") or sysm.get("family") or "apt")


def has_desktop(target: str) -> bool:
    """Whether the target has a desktop (a session for wjtest test's checks and the Docker page's
    screen); one without is an image to run things in (wjtest run) and get a shell (wjtest term)."""
    return bool(blueprint(target).desktop)


def driver(target: str) -> str:
    """The checks' window-system driver (the agent's drivers/); none without a desktop."""
    if not has_desktop(target):
        return "none"
    return str(_desk(target).get("driver") or "x11")


def describe(target: str) -> str:
    """What a target is: its blueprint's description, its first sentence."""
    try:
        text = str(blueprint(target).manifest.get("blueprint", {}).get("description", ""))
    except ui.Fatal:
        return ""
    return re.split(r"(?<=\.)\s", text, maxsplit=1)[0]


def built_targets() -> list[str]:
    """The targets whose desktop image is built, in TARGETS' order."""
    e = util.engine()
    return [t for t in TARGETS if e and image_id(e, image_name(t))]


def platform() -> str:
    """WJTEST_CONTAINER_PLATFORM: build the desktop images for another platform than this
    machine's (linux/amd64 on Apple Silicon, through Rosetta); "" for the native one."""
    return config.env("CONTAINER_PLATFORM") or ""


def platform_args() -> list[str]:
    return ["--platform", platform()] if platform() else []


# Network access, per target ([containers] offline in config.toml: the targets whose
# containers get no network). Their images are still built with it (packages come from the
# network); a container started from them (a test run's, a `wjtest run`'s, the Docker page's
# Start) runs with --network none.
def network_allowed(target: str) -> bool:
    """Not in [containers] offline."""
    return target not in set(config.settings("containers").get("offline") or [])


def set_network_allowed(target: str, allowed: bool) -> None:
    with config.locked():
        off = [str(x) for x in config.settings("containers").get("offline") or [] if str(x) != target]
        if not allowed:
            off.append(target)
        config.set_setting("containers", "offline", sorted(off) or None)


def appearance_of(target: str) -> tuple[str, str]:
    """(theme, background) of a target's containers ("" each: their own), [containers.theme] and
    [containers.background] in config.toml."""
    from ..catalog import appearance
    s = config.settings("containers")
    theme = str((s.get("theme") or {}).get(target) or "")
    bg = str((s.get("background") or {}).get(target) or "").lower()
    return (theme if theme in appearance.THEMES else ""), (bg if appearance.COLOR_RE.match(bg) else "")


def set_appearance(target: str, theme: str | None = None, background: str | None = None) -> None:
    """Sets a target's theme and/or background ("" back to its own; None leaves it)."""
    from ..catalog import appearance
    appearance.check(theme, background)
    if theme is not None:
        config.set_setting("containers.theme", target, theme or None)
    if background is not None:
        config.set_setting("containers.background", target, background.lower() or None)


def appearance_args(target: str | None) -> list[str]:
    """What a container of the target's images starts with for its theme and background."""
    if not target:
        return []
    theme, bg = appearance_of(target)
    return [*(["-e", f"WJTEST_THEME={theme}"] if theme else []), *(["-e", f"WJTEST_BACKGROUND={bg}"] if bg else [])]


def network_args(target: str | None) -> list[str]:
    """What a container from the target's images starts with for its network setting."""
    return [] if not target or network_allowed(target) else ["--network", "none"]


def image_name(target: str) -> str:
    """wjtest-<target>, and -<arch> for images of another platform (WJTEST_CONTAINER_PLATFORM),
    so both can be there at once."""
    p = platform()
    return f"wjtest-{target}" + (f"-{p.rsplit('/', 1)[-1]}" if p else "")


def base_name(target: str) -> str:
    return f"{image_name(target)}:base"


def base_dockerfile(target: str, bp=None) -> str:
    """The base image's Dockerfile: the blueprint's own when it has one (shown before its first
    build; built without host mounts or host networking), else generated from its values:
    FROM the image, its repositories, the base's packages and the desktop's, the fixes, the
    environment, and its hooks (copied in with its files/, run inside the build).
    bp: a blueprint not saved yet (blueprints.unsaved(): the Add image page's preview)."""
    bp = bp or blueprint(target)
    if "Dockerfile" in bp.files:
        return bp.files["Dockerfile"].read_text()
    m = bp.manifest
    src, sysm = m.get("source", {}), m.get("system", {})
    dsk = (m.get("desktops") or {}).get(bp.desktop) or {}
    fam = sysm.get("family", "apt")
    img = src["image"] + (f"@{src['digest']}" if src.get("digest") and "@" not in src["image"] else "")
    # A desktop's packages under this family's names when it lists them (a preset's desktop on another
    # distribution's image: packages_zypper, packages_pacman, packages_apk ...).
    # No tools here: they're an environment's, a layer above wjtest's setup (envs.py).
    pk = " ".join(dict.fromkeys([*sysm.get("packages", []), *dsk.get(f"packages_{fam}", dsk.get("packages", []))]))
    has = {rel for rel in bp.files if rel.startswith(("hooks/", "files/"))}
    desc = re.split(r"(?<=\.)\s", str(m.get("blueprint", {}).get("description", "")), maxsplit=1)[0]
    lines = [f"# {target}: generated by wjtest from its blueprint.",
             f"# {desc}", f"FROM {img}"]
    needs = ""
    if bp.needs:
        # What it needs, as a build secret: in the build's RUN steps, never in a layer.
        needs = "--mount=type=secret,id=wjtest-needs,target=/run/wjtest-needs "
    copied = []

    def copy_in() -> None:
        # As late as it can be: the steps before it keep Docker's cache of builds without it.
        if has and not copied:
            lines.append("COPY blueprint/ /tmp/wjtest-blueprint/")
            copied.append(1)

    def hook(rel: str) -> str:
        copy_in()
        return (f"[ ! -r /run/wjtest-needs ] || {{ set -a; . /run/wjtest-needs; set +a; }}; cd /tmp/wjtest-blueprint && "
                f"sh ./{rel}") if needs else f"cd /tmp/wjtest-blueprint && sh ./{rel}"
    for cmd in sysm.get("repos", []):
        lines.append(f"RUN {needs}{cmd}")
    if "hooks/before-desktop.sh" in has:
        lines.append(f"RUN {needs}{hook('hooks/before-desktop.sh')}")
    if pk.strip():                             # else nothing of its own to install (no desktop, no packages)
        lines.append(install_line(fam, pk))
    if sysm.get("profile"):
        # Its own lines for login shells (wjtest run and term, the desktop's terminals): what an
        # image's entrypoint would set up (a ROS distribution's setup.sh), which wjtest's replaces.
        lines.append("RUN printf '%s\\n' " + " ".join(shlex.quote(x) for x in sysm["profile"]) + " > /etc/profile.d/wjtest-blueprint.sh")
    for fix in dsk.get("fixes", []):
        lines.append(f"RUN {fix}")
    if "hooks/after-base.sh" in has:
        lines.append(f"RUN {needs}{hook('hooks/after-base.sh')}")
    if copied:
        lines.append("RUN rm -rf /tmp/wjtest-blueprint")
    if dsk.get("env"):
        lines.append("ENV " + " ".join(f"{k}={shlex.quote(v)}" for k, v in dsk["env"].items()))
    return "\n".join(lines) + "\n"


def install_line(fam: str, pk: str, pins: list[str] | None = None) -> str:
    """A Dockerfile's RUN installing these packages (space separated) with the family's package
    manager, its indexes fetched first and its caches cleaned after (the base's, a tools layer's).
    pins: packages at a version (name=1.2.*), each resolved by /tmp/wjtest-pins.sh
    (COPY'd before) to the newest that fits, installed at that version, then checked."""
    if pins and fam == "pacman":
        raise ValueError(f"{', '.join(pins)}: Arch's pacman has only today's packages")
    q = " ".join(shlex.quote(p) for p in pins or [])
    pick = f'P=$(sh /tmp/wjtest-pins.sh {fam} {q}) && ' if pins else ""
    pk = f"{pk} $P" if pins else pk
    after = f" && sh /tmp/wjtest-pins.sh check {fam} {q} && rm -f /tmp/wjtest-pins.sh" if pins else ""
    if fam == "apt":
        return ("RUN export DEBIAN_FRONTEND=noninteractive && apt-get update -qq && \\\n"
                f"    {pick}apt-get install -y -qq --no-install-recommends -o Acquire::Retries=5 {pk}{after} && \\\n"
                "    apt-get clean && rm -rf /var/lib/apt/lists/*")
    if fam == "zypper":
        return ("RUN zypper --non-interactive --gpg-auto-import-keys refresh && \\\n"
                f"    {pick}zypper --non-interactive install --no-recommends {pk}{after} && zypper --non-interactive clean --all")
    if fam == "pacman":
        return f"RUN pacman -Syu --noconfirm --needed {pk} && pacman -Scc --noconfirm"
    if fam == "apk":
        return f"RUN apk update -q && {pick}apk add --no-cache {pk}{after}" if pins else f"RUN apk add --no-cache {pk}"
    return f"RUN {pick}dnf -y install --setopt=install_weak_deps=False --setopt=retries=5 {pk}{after} && dnf clean all"


def toolset_lines(tp) -> list[str]:
    """A tools layer's steps for its toolsets, after the packages: each installer in a step of its
    own (Docker caches each by itself), then what they add to the image (PATH, its variables,
    /etc/profile.d lines), then every check (a failing one fails the build, naming the tool)."""
    out = []
    for st in tp.steps:
        given = " ".join(f"{k}={shlex.quote(v)}" for k, v in st.env.items())
        out.append(f"COPY toolsets/lib.sh toolsets/{st.script} /tmp/wjtest-toolsets/")
        out.append(f"RUN cd /tmp/wjtest-toolsets && {given} sh ./{st.script} && rm -rf /tmp/wjtest-toolsets")
    env = dict(tp.env)
    if tp.path:
        env["PATH"] = ":".join(tp.path) + ":$PATH"
    if env:
        out.append("ENV " + " ".join(f"{k}={v if k == 'PATH' else shlex.quote(v)}" for k, v in env.items()))
    # A login shell (a terminal's, a run's) may set PATH itself (Debian's /etc/profile), without the
    # image's: put back there. Added to the file, which a layer below may have; the first path last.
    if tp.path:
        lines = [f'case ":$PATH:" in *:{p}:*) ;; *) export PATH={p}:"$PATH" ;; esac' for p in reversed(tp.path)]
        out.append("RUN printf '%s\\n' " + " ".join(shlex.quote(x) for x in lines) + " >> /etc/profile.d/wjtest-path.sh")
    for tid, line in tp.profile.items():
        out.append(f"RUN printf '%s\\n' {shlex.quote(line)} > /etc/profile.d/wjtest-{tid}.sh")
    if tp.checks:
        out.append("RUN set -e; \\\n" + " \\\n".join(
            f"    {{ {cmd} ; }} >/dev/null 2>&1 || {{ echo {shlex.quote(f'wjtest: toolset {tid}: its check failed: {cmd}')} >&2; exit 1; }};"
            for tid, cmd in tp.checks) + " \\\n    true")
    return out


def copy_toolsets(ctx: Path, tp, pins: bool = False) -> Path:
    """A build context's toolsets/: the scripts a plan's steps run, and their helpers (pins.sh too
    when packages are asked for at a version)."""
    from .. import toolsets
    (ctx / "toolsets").mkdir(parents=True, exist_ok=True)
    for rel, p in toolsets.script_files(tp, pins).items():
        (ctx / "toolsets" / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(p, ctx / "toolsets" / rel)
    return ctx


def check_dockerfile(text: str) -> list[str]:
    """What a blueprint's own Dockerfile may not do: reach the host."""
    bad = []
    for ln in text.splitlines():
        low = ln.strip().lower()
        if re.search(r"--mount=type=(bind|cache)[^ ]*", low) and "source=" in low or "type=bind" in low:
            bad.append(f"a host mount: {ln.strip()}")
        if "--network=host" in low or "--network host" in low:
            bad.append(f"host networking: {ln.strip()}")
        if "--mount=type=ssh" in low:
            bad.append(f"the host's SSH agent: {ln.strip()}")
    return bad


def _setup_files(target: str) -> list[tuple[str, Path]]:
    """(path in the setup build's context, the file): wjtest's setup (docker/common, its GNOME
    Shell extension), the blueprint's wm script and its after-setup hook."""
    bp = blueprint(target)
    out = [(p.relative_to(RECIPES).as_posix(), p) for d in (RECIPES / "docker" / "common", RECIPES / "gnome")
           for p in sorted(d.rglob("*")) if p.is_file() and "__pycache__" not in p.parts]
    wm = _desk(target).get("wm")
    if wm and wm in bp.files:
        out.append(("wm.sh", bp.files[wm]))
    if "hooks/after-setup.sh" in bp.files:
        out.append(("blueprint/after-setup.sh", bp.files["hooks/after-setup.sh"]))
    return out


def recipe_hash(layer: str, target: str) -> str:
    """What a target's base or setup image is built from (an image whose label differs was
    built from an older recipe): the base, its Dockerfile and the blueprint's files and
    values; the setup, wjtest's setup files, the blueprint's wm script and after-setup hook."""
    import hashlib
    bp = blueprint(target)
    h = hashlib.sha256(f"{layer}\0{target}\0".encode())
    if layer == "base":
        content = bp.content_hash()
        h.update(base_dockerfile(target).encode() + b"\0" + content.encode())
    else:
        h.update(driver(target).encode())
        for rel, p in _setup_files(target):
            h.update(b"\0" + rel.encode() + b"\0" + p.read_bytes())
    return h.hexdigest()[:16]


def labels(e: str, ref: str) -> dict:
    r = subprocess.run([e, "image", "inspect", "--format", "{{json .Config.Labels}}", ref], capture_output=True, text=True)
    try:
        return (json.loads(r.stdout) or {}) if r.returncode == 0 else {}
    except ValueError:
        return {}


def outdated(e: str, target: str) -> dict:
    """setup_outdated / base_outdated: the target's images built from older recipes."""
    setup, base = labels(e, image_name(target)), labels(e, base_name(target))
    return {"setup_outdated": setup.get("wjtest.recipe") != recipe_hash("setup", target),
            "base_outdated": bool(base) and base.get("wjtest.recipe") != recipe_hash("base", target),
            "built_version": base.get("wjtest.blueprint_version", "")}


def _context(target: str, layer: str) -> Path:
    """A build context of only what that build copies in (never the host's files beyond it)."""
    bp = blueprint(target)
    ctx = Path(tempfile.mkdtemp(prefix=f"wjtest-{target}-{layer}-"))
    if layer == "base":
        util.write_lf(ctx / "Dockerfile", base_dockerfile(target))
        for rel, p in bp.files.items():
            if rel.startswith(("hooks/", "files/")):
                (ctx / "blueprint" / rel).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy(p, ctx / "blueprint" / rel)
    else:
        shutil.copy(RECIPES / "docker" / "common" / "setup.Dockerfile", ctx / "Dockerfile")
        (ctx / "blueprint").mkdir()
        for rel, p in _setup_files(target):
            (ctx / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(p, ctx / rel)
        if not (ctx / "wm.sh").exists():
            util.write_lf(ctx / "wm.sh", "# the blueprint names no wm script: its Dockerfile's image starts the desktop\n"
                                       "start_wm() { :; }\n")
    return ctx


def packages_dir() -> Path:
    return config.Layout().state / "container-packages"


def record_packages(e: str, target: str) -> None:
    """The base image's package list, kept by its image id (the base's Details: what changed
    since the previous build)."""
    iid = image_id(e, base_name(target))
    if not iid:
        return
    r = subprocess.run([e, "run", "--rm", "--network", "none", "--entrypoint", "sh", base_name(target), "-c",
                        "dpkg-query -W -f '${Package} ${Version}\\n' 2>/dev/null || rpm -qa --qf '%{NAME} %{VERSION}-%{RELEASE}\\n'"],
                       capture_output=True, text=True, timeout=300)
    if r.returncode == 0 and r.stdout.strip():
        d = packages_dir()
        d.mkdir(parents=True, exist_ok=True)
        (d / f"{target}-{iid.removeprefix('sha256:')[:16]}.txt").write_text("".join(sorted(r.stdout.splitlines(True))))


def refresh_digest(e: str, target: str, say=ui.log) -> bool:
    """Update for a target pinned by digest: its tag resolved again, and
    the new digest written into its blueprint, saying old -> new. False when the pull failed
    (said why); True otherwise (moved or not, or nothing pinned)."""
    from ..catalog import blueprints
    from ..containers import imagerefs
    bp = blueprint(target)
    src = (bp.own.get("source") or {}) if not bp.builtin else {}
    image, old = src.get("image", ""), src.get("digest", "")
    if not image or not old or "@" in image:
        return True                                    # not pinned here (a built-in pulls its tag afresh)
    new, err = imagerefs.resolve(e, image)
    if err:
        say(f"{target}: {err}")
        return False
    if new == old:
        say(f"{target}: {imagerefs.full(image)} is still {old[:19]}…")
        return True
    say(f"{target}: {imagerefs.full(image)} moved: {old[:19]}… -> {new[:19]}…")
    manifest = blueprints.merge(bp.own, {"source": {"digest": new}})
    blueprints.save(bp.name, manifest)
    return True


def build_image(e: str, target: str, log: Path | None, rebuild: bool = False, mode: str = "build") -> bool:
    """A target's base, then its setup on it. mode: build (each with Docker's cache: quick
    when nothing changed), setup (the setup again, on the base there is; the base only when
    missing), update (both again, the distribution's image pulled afresh). rebuild: both
    without the cache."""
    from ..catalog import blueprints
    if mode == "update" and not refresh_digest(e, target):
        return False
    bp = blueprint(target)
    if "Dockerfile" in bp.files:
        bad = check_dockerfile(base_dockerfile(target))
        if bad:
            ui.die(f"{target}'s Dockerfile reaches the host: " + "; ".join(bad))
    needs = blueprints.secrets(bp)          # stops here, naming what's unset
    base_args = {"build": [], "setup": [], "update": ["--pull", "--no-cache"]}[mode] + (["--no-cache"] if rebuild else [])
    setup_args = [] if mode == "build" and not rebuild else ["--no-cache"]
    steps = []
    if not (mode == "setup" and image_id(e, base_name(target))):
        steps.append(("base", [*base_args, "-t", base_name(target), "--label", "wjtest.layer=base", "--label", f"wjtest.target={target}",
                               "--label", f"wjtest.recipe={recipe_hash('base', target)}",
                               "--label", f"wjtest.blueprint={bp.name}", "--label", f"wjtest.blueprint_version={bp.version}",
                               "--label", f"wjtest.blueprint_hash={bp.content_hash()[:16]}"],
                      f"{target}'s base ({'a clean desktop' if has_desktop(target) else 'its image, no desktop'}, from its blueprint)"))
    steps.append(("setup", [*setup_args, "-t", image_name(target), "--label", "wjtest.layer=setup", "--label", f"wjtest.target={target}",
                            "--label", "wjtest.base=@BASE", "--label", f"wjtest.setup_protocol={SETUP_PROTOCOL}",
                            "--label", f"wjtest.recipe={recipe_hash('setup', target)}",
                            "--build-arg", f"BASE={base_name(target)}", "--build-arg", f"TARGET={target}",
                            "--build-arg", f"DRIVER={driver(target)}"], f"wjtest's setup on {target}"))
    f = open(log, "ab") if log else None
    secret_file = None
    try:
        for layer, args, what in steps:
            if f:
                f.write(f"==> {what}\n".encode())
                f.flush()
            else:
                ui.log(what)
            ctx = _context(target, layer)
            try:
                # The setup image records the base it was built on (as a project image records its setup).
                args = [f"wjtest.base={image_id(e, base_name(target))}" if a == "wjtest.base=@BASE" else a for a in args]
                env = None
                if layer == "base" and needs:
                    secret_file = Path(tempfile.mkstemp(prefix="wjtest-needs-")[1])
                    os.chmod(secret_file, 0o600)
                    secret_file.write_text(blueprints.needs_env(needs))
                    args += ["--secret", f"id=wjtest-needs,src={secret_file}"]
                    env = {**os.environ, "DOCKER_BUILDKIT": "1"}
                if subprocess.run([e, "build", *platform_args(), *args, "-f", str(ctx / "Dockerfile"), str(ctx)], env=env,
                                  stdout=f, stderr=subprocess.STDOUT if f else None).returncode:
                    return False
            finally:
                shutil.rmtree(ctx, ignore_errors=True)
            if layer == "base":
                with contextlib.suppress(Exception):
                    record_packages(e, target)
    finally:
        if f:
            f.close()
        if secret_file:
            secret_file.unlink(missing_ok=True)
    return True


# A target's desktop starting on its own: the session's display, audio and window manager,
# without a project (blueprint verify).
DESKTOP_CHECK = r"""
set -u
export HOME=/tmp/home XDG_RUNTIME_DIR=/tmp/run XDG_CONFIG_HOME=/tmp/home/.config WJTEST_LOGS=/tmp/logs
mkdir -p "$HOME" "$XDG_CONFIG_HOME" "$XDG_RUNTIME_DIR" "$WJTEST_LOGS"; chmod 700 "$XDG_RUNTIME_DIR"
if ! getent passwd "$(id -u)" >/dev/null; then
  echo "tester:x:$(id -u):$(id -g):wjtest:$HOME:/bin/sh" >>/etc/passwd 2>/dev/null || true
fi
exec dbus-run-session -- sh -c '
  . /wjtest/audio.sh; . /wjtest/wm.sh
  export DISPLAY=:99 QT_QPA_PLATFORM=xcb LIBGL_ALWAYS_SOFTWARE=1 NO_AT_BRIDGE=1
  t0=$(date +%s)
  Xvfb :99 -screen 0 1920x1080x24 +extension GLX +extension RANDR -nolisten tcp >"$WJTEST_LOGS/xvfb.log" 2>&1 &
  for _ in $(seq 100); do xdpyinfo >/dev/null 2>&1 && break; sleep 0.1; done
  xdpyinfo >/dev/null 2>&1 || { echo "DESKTOP-FAIL: Xvfb did not start"; exit 1; }
  dbus-update-activation-environment DISPLAY XDG_CURRENT_DESKTOP XDG_SESSION_TYPE 2>/dev/null || true
  start_audio >"$WJTEST_LOGS/audio.log" 2>&1 || echo "note: no audio sink"
  start_wm >"$WJTEST_LOGS/wm.log" 2>&1 || { echo "DESKTOP-FAIL: start_wm failed:"; tail -15 "$WJTEST_LOGS/wm.log"; exit 1; }
  for _ in $(seq 150); do
    xprop -root _NET_SUPPORTING_WM_CHECK 2>/dev/null | grep -q "window id" && break
    [ -n "${WAYLAND_DISPLAY:-}" ] && break
    sleep 0.2
  done
  if xprop -root _NET_SUPPORTING_WM_CHECK 2>/dev/null | grep -q "window id" || [ -n "${WAYLAND_DISPLAY:-}" ]; then
    echo "DESKTOP-OK: its window manager answered in $(( $(date +%s) - t0 )) s${WAYLAND_DISPLAY:+ (Wayland: $WAYLAND_DISPLAY)}"
  else
    echo "DESKTOP-FAIL: no window manager answered (EWMH) in 30 s:"; tail -15 "$WJTEST_LOGS/wm.log"; exit 1
  fi
'
"""



# A container's VNC password: given in its environment (never on a command line: `-e NAME` takes
# the value from docker's own environment), read back by wjtestd from `inspect` (whoever can do
# that runs the engine, which is root's anyway).
VNC_PASSWORD = "WJTEST_VNC_PASSWORD"


def vnc_password() -> str:
    import secrets
    return secrets.token_urlsafe(6)          # 8 characters: all VNC authentication uses

# A container of a target's image with its desktop running, to look at and use (the Docker page's
# Start, its screen in the browser): the session's display, audio and window manager as above,
# then a VNC server on 5900 (published on 127.0.0.1 only, with the password in
# $WJTEST_VNC_PASSWORD so other users of this computer can't watch or drive it; wjtestd logs in
# and relays it to the browser). wjtest's images have a window manager only, so a terminal is opened on it to start
# things from. The container then carries on with nothing else (a terminal also comes in with
# exec); if the desktop doesn't come up, it says so in its log and still carries on.
DESKTOP_RUN = r"""
set -u
export HOME=/tmp/home XDG_RUNTIME_DIR=/tmp/run XDG_CONFIG_HOME=/tmp/home/.config WJTEST_LOGS=/tmp/logs
mkdir -p "$HOME" "$XDG_CONFIG_HOME" "$XDG_RUNTIME_DIR" "$WJTEST_LOGS"; chmod 700 "$XDG_RUNTIME_DIR"
if ! getent passwd "$(id -u)" >/dev/null; then
  echo "tester:x:$(id -u):$(id -g):wjtest:$HOME:/bin/sh" >>/etc/passwd 2>/dev/null || true
fi
exec dbus-run-session -- sh -c '
  . /wjtest/audio.sh; . /wjtest/wm.sh
  export DISPLAY=:99 QT_QPA_PLATFORM=xcb LIBGL_ALWAYS_SOFTWARE=1 NO_AT_BRIDGE=1
  echo "desktop: starting its display"
  Xvfb :99 -screen 0 1920x1080x24 +extension GLX +extension RANDR -nolisten tcp >"$WJTEST_LOGS/xvfb.log" 2>&1 &
  for _ in $(seq 100); do xdpyinfo >/dev/null 2>&1 && break; sleep 0.1; done
  if xdpyinfo >/dev/null 2>&1; then
    dbus-update-activation-environment DISPLAY XDG_CURRENT_DESKTOP XDG_SESSION_TYPE 2>/dev/null || true
    start_audio >"$WJTEST_LOGS/audio.log" 2>&1 || true
    echo "desktop: starting its window manager"
    start_wm >"$WJTEST_LOGS/wm.log" 2>&1 || { echo "desktop: its window manager failed:"; tail -15 "$WJTEST_LOGS/wm.log"; }
    # wjtest images have a window manager only (what the checks need): no desktop background,
    # panel or apps. A plain background and a terminal (opened again when closed) to start
    # things from, so the screen has something to look at and use.
    # The target'"'"'s theme and background (appearance.sh).
    . /wjtest/appearance.sh; wjtest_appearance "#2b3440"
    ( while :; do xterm -geometry 110x32+160+100 -title "$WJTEST_TARGET: a terminal (its desktop has a window manager only)" \
        -fa "DejaVu Sans Mono" -fs 11 -bg "#1e2430" -fg "#d8dee9" >>"$WJTEST_LOGS/xterm.log" 2>&1; sleep 1; done ) &
    vncauth=-nopw
    if [ -n "${WJTEST_VNC_PASSWORD:-}" ] && x11vnc -storepasswd "$WJTEST_VNC_PASSWORD" "$XDG_RUNTIME_DIR/vncpass" >/dev/null 2>&1; then
      vncauth="-rfbauth $XDG_RUNTIME_DIR/vncpass"
    fi
    x11vnc -display "${WJTEST_SCREEN_DISPLAY:-:99}" -forever -shared $vncauth -rfbport 5900 -quiet >"$WJTEST_LOGS/x11vnc.log" 2>&1 &
    # The session'"'"'s environment for shells that come in later (wjtest term, docker exec): its
    # display, Wayland socket, bus and look, so what they start opens on this desktop.
    export -p | grep -E "^(export|declare -x) (DISPLAY|WAYLAND_DISPLAY|XAUTHORITY|DBUS_SESSION_BUS_ADDRESS|XDG_RUNTIME_DIR|XDG_CURRENT_DESKTOP|XDG_SESSION_TYPE|QT_QPA_PLATFORM|GDK_BACKEND|SWAYSOCK|GTK_THEME|ADW_DEBUG_COLOR_SCHEME|LIBGL_ALWAYS_SOFTWARE)=" |
      sed "s/^declare -x /export /" >/tmp/session.env
    echo "desktop: ready (its screen: the Docker page, this container): a window manager and a terminal"
  else
    echo "desktop: Xvfb did not start (see /tmp/logs/xvfb.log in it)"
  fi
  exec sleep infinity
'
"""


def desktop_check(e: str, target: str, image: str | None = None) -> tuple[bool, str]:
    """Starts the target's desktop in a throwaway container of its image (or of `image`, a
    layer above it: a tools layer, a tweak), as a test run's session does (the host user, the
    same shared memory), and says whether its window manager came up. A target without a
    desktop: that a container of it starts and wjtest's Python runs (its own, /wjtest/python)."""
    user = util.container_user(e)
    image = image or image_name(target)
    if not has_desktop(target):
        r = subprocess.run([e, "run", "--rm", *user, "--network", "none", "--entrypoint", "sh", image, "-c",
                            "{ [ -x /wjtest/python ] && /wjtest/python -c 'import sys; print(sys.version.split()[0])'; } 2>/dev/null"
                            " || python3 -c 'import sys; print(sys.version.split()[0])' 2>/dev/null || python -V"],
                           capture_output=True, text=True, timeout=120)
        out = (r.stdout + r.stderr).strip()
        return r.returncode == 0, (f"no desktop: a container starts, Python {out.split()[-1] if out else '?'} runs"
                                   if r.returncode == 0 else out[-300:])
    try:
        r = subprocess.run([e, "run", "--rm", "--init", *user, "--shm-size=512m", "--network", "none",
                            "-e", f"WJTEST_TARGET={target}", "--entrypoint", "sh", image, "-c", DESKTOP_CHECK],
                           capture_output=True, text=True, timeout=240)
    except subprocess.TimeoutExpired:
        return False, "the desktop didn't come up in 4 minutes"
    out = (r.stdout + r.stderr).strip()
    line = next((ln for ln in out.splitlines() if ln.startswith(("DESKTOP-OK", "DESKTOP-FAIL"))), "")
    if r.returncode == 0 and line.startswith("DESKTOP-OK"):
        return True, line.removeprefix("DESKTOP-OK: ")
    return False, (out[-600:] or f"exit {r.returncode}")


# ---- project images ------------------------------------------------------------------------------

def prepare_section(project: Project) -> dict:
    """What a project's container image gets: [prepare.container]'s packages and session
    hooks, else [prepare.linux]'s; a script and files only from [prepare.container]
    ([prepare.linux]'s script is written for a VM: its user, its session)."""
    from ..catalog.prepare import hooks
    c, lx = project.section("prepare", "container"), project.section("prepare", "linux")
    # toolsets: a shared tools layer under the project's own, not in it.
    return {"packages": c.get("packages", lx.get("packages", {})), "script": c.get("script"),
            "files": list(c.get("files", [])), "toolsets": list(c.get("toolsets", lx.get("toolsets", []))),
            "session_hooks": hooks(c) if "session_hooks" in c else hooks(lx)}


def project_packages(project: Project, target: str) -> list[str]:
    pk = prepare_section(project)["packages"]
    if isinstance(pk, list):
        return list(pk)
    if not pk:
        return []
    fam = blueprint(target).manifest.get("system", {}).get("family", "apt")
    names = pk.get(distro(target), pk.get(fam))
    if names is None:
        ui.die(f"{project.name}'s [prepare] has no {fam} packages for the {target} container "
               f"({distro(target)}; it lists {', '.join(pk)})")
    return list(names)


def image_id(e: str, ref: str) -> str:
    r = subprocess.run([e, "image", "inspect", "--format", "{{.Id}}", ref], capture_output=True, text=True)
    return r.stdout.strip() if r.returncode == 0 else ""


def project_tag(e: str, project: Project, target: str, base: str | None = None) -> tuple[str, list[str], list[Path]] | None:
    """(the image tag, its packages, the files it copies in); None: the project needs none
    (the image below is enough). base: what it goes on (the project's environment: a tools
    layer, a tweak), else the target's setup image. Its key is its contents and the image below:
    not the target's name (the image below says it)."""
    from ..catalog.prepare import slug
    sec = prepare_section(project)
    names = project_packages(project, target)
    if not names and not sec["script"] and not sec["session_hooks"]:
        return None
    files = []
    for rel in ([sec["script"]] if sec["script"] else []) + sec["files"] + sec["session_hooks"]:
        f = project.root / rel
        if not f.is_file():
            ui.die(f"{project.root / 'wjtest.toml'}: [prepare.container] names {rel}, which isn't there")
        files.append(f)
    below = image_id(e, base or image_name(target))
    extra = json.dumps({"packages": names, "script": sec["script"], "files": sec["files"],
                        **({"session_hooks": sec["session_hooks"]} if sec["session_hooks"] else {})}, sort_keys=True)
    h = util.hash_files(files, extra=f"{extra}\0{below}", root=project.root)
    return f"{image_name(target)}:{slug(project.name)}-{h[:12]}", names, files


# A project's packages on a target, by the target's family: installed in one go, then
# checked as installed (a package manager reporting success isn't proof).
PROJECT_INSTALL = {
    "apt": ("export DEBIAN_FRONTEND=noninteractive && apt-get update -qq && "
            "apt-get install -y -qq --no-install-recommends -o Acquire::Retries=5 {q} && "
            "apt-get clean && rm -rf /var/lib/apt/lists/*",
            "dpkg-query -W -f='${{Status}} ${{Package}}\\n' {q} | grep -v '^install ok installed' | grep . && exit 1 || true"),
    "dnf": ("dnf -y install --setopt=install_weak_deps=False --setopt=retries=5 {q} && dnf clean all", "rpm -q {q}"),
    "zypper": ("zypper --non-interactive install --no-recommends {q} && zypper --non-interactive clean --all",
               "rpm -q --whatprovides {q}"),
    "pacman": ("pacman -Syu --noconfirm --needed {q} && pacman -Scc --noconfirm", "pacman -Q {q}"),
    "apk": ("apk add --no-cache {q}", "apk info -e {q}"),
}


def target_family(target: str) -> str:
    return blueprint(target).manifest.get("system", {}).get("family", "apt")


def dockerfile(target: str, names: list[str], script: str | None, base: str | None = None,
               hooks: list[str] = (), project: str = "") -> str:
    from ..catalog.prepare import hook_name
    fam = target_family(target)
    lines = [f"FROM {base or image_name(target)}", "USER root"]
    if names:
        q = " ".join(shlex.quote(n) for n in sorted(set(names)))
        install, check = PROJECT_INSTALL.get(fam, PROJECT_INSTALL["apt"])
        lines.append(f"RUN {install.format(q=q)}")
        lines.append(f"RUN {check.format(q=q)}")
    if script or hooks:
        steps = [f"WJTEST_FAMILY={fam} WJTEST_CONTAINER=1 sh {shlex.quote(script)}"] if script else []
        if hooks:
            # [prepare] session_hooks: run in each test session, as on a machine at each login.
            steps += ["install -d /etc/wjtest/session.d"] + [
                f"install -m 0644 {shlex.quote(h)} {shlex.quote('/etc/wjtest/session.d/' + hook_name(project, h, '.sh'))}"
                for h in hooks]
        lines += [f"COPY stage/ {STAGE}/", f"RUN cd {STAGE} && {' && '.join(steps)} && rm -rf {STAGE}"]
    return "\n".join(lines) + "\n"


def ensure_project_image(e: str, project: Project, target: str, log: Path, rebuild: bool = False,
                         base: str | None = None, env: str = "") -> str:
    """The image a project's containers run on this target: its project image on `base` (its
    environment's image; else the target's setup), built when missing (and its older ones for
    the same environment removed), else the image below itself. env: the name it was asked
    for (a target, an alias, <env>@<target>), kept in a label so another environment's project
    image on the same target isn't taken for an older one."""
    want = project_tag(e, project, target, base)
    if not want:
        return base or image_name(target)
    tag, names, files = want
    if image_id(e, tag) and not rebuild:
        return tag
    ui.log(f"{target}: building {project.name}'s image {tag.split(':')[1]} ({len(names)} packages)")
    sec = prepare_section(project)
    with tempfile.TemporaryDirectory() as tmp:
        ctx = Path(tmp)
        for f in files:
            dest = ctx / "stage" / f.relative_to(project.root)
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(f, dest)
        util.write_lf(ctx / "Dockerfile", dockerfile(target, names, sec["script"], base, sec["session_hooks"], project.name))
        key = tag.split(":", 1)[1]
        labels = {"wjtest.project": project.name, "wjtest.key": key, "wjtest.target": target,
                  "wjtest.packages": " ".join(names), "wjtest.base": image_id(e, base or image_name(target)),
                  # Its own: a tools layer's under it is inherited, and would skip that layer.
                  "wjtest.parent": image_id(e, base or image_name(target)),
                  "wjtest.env": env or target,
                  # Its own kind: labels are inherited, and one on a tools layer would read as one.
                  "wjtest.layer": "project"}
        cmd = [e, "build", *platform_args(), *(["--no-cache"] if rebuild else []), "-t", tag,
               *[a for k, v in labels.items() for a in ("--label", f"{k}={v}")], str(ctx)]
        with open(log, "ab") as f:
            if subprocess.run(cmd, stdout=f, stderr=subprocess.STDOUT).returncode != 0:
                print("\n".join(log.read_text(errors="replace").splitlines()[-20:]), file=sys.stderr)
                ui.die(f"building {project.name}'s {target} image failed ({log})")
    for old in project_images(e, target, project.name):
        if old["tag"] != key and (old.get("env") or target) == (env or target):
            # In use (a run still going): docker refuses, and the next build tries again.
            subprocess.run([e, "rmi", f"{image_name(target)}:{old['tag']}"], capture_output=True)
    return tag


def engine_inspect(e: str, refs: list[str]) -> list[dict]:
    if not refs:
        return []
    r = subprocess.run([e, "image", "inspect", *refs], capture_output=True, text=True)
    try:
        return json.loads(r.stdout or "[]")
    except ValueError:
        return []


def dangling_images(e: str) -> list[dict]:
    """The engine's untagged images, inspected: what layer_tree looks for older bases and setups
    in. Once for all the targets of a listing (layer_tree's `dangling`)."""
    ids = subprocess.run([e, "images", "-q", "--no-trunc", "--filter", "dangling=true"],
                         capture_output=True, text=True).stdout.split()
    return engine_inspect(e, ids)


def layer_tree(e: str, target: str, projects: list[dict], dangling: list[dict] | None = None) -> dict:
    """What a target's images stand on, as Docker has them: its bases (the tagged one, and
    older untagged ones something still stands on), the setup images on each (the tagged
    one, older untagged ones a project image is still built on), and the project images on
    each setup. Each image is placed by the wjtest.base label it records when that image is
    there, else by its layers (an image built on another starts with all of its layers).

        {"bases": [{id, current, created, size, setups: [{id, current, created, size,
                    projects: [tag]}]}],
         "unplaced": [tag]}       # on a setup image that's gone (or never recorded)

    A setup whose base is gone goes under a base with id "". dangling: dangling_images(), when
    the caller has it."""
    if dangling is None:
        dangling = dangling_images(e)
    lab = lambda x: (x.get("Config") or {}).get("Labels") or {}   # noqa: E731
    # Not a tools layer's or a saved layer's older image: they carry the target's labels and
    # environment from the setup they're on (envs.py lists them).
    old = [x for x in dangling if lab(x).get("wjtest.layer") not in ("tools", "tweak")
           and lab(x).get("wjtest.target") == target]
    cur_setup = (engine_inspect(e, [image_name(target)]) or [None])[0]
    cur_base = (engine_inspect(e, [base_name(target)]) or [None])[0]
    # Old setup images: untagged and the target's.
    setups = [x for x in [cur_setup] if x] + [x for x in old if lab(x).get("wjtest.layer") == "setup"]
    bases = [x for x in [cur_base] if x] + [x for x in old if lab(x).get("wjtest.layer") == "base"]

    def under(img: dict, cands: list[dict]) -> dict | None:
        want = lab(img).get("wjtest.base", "")
        hit = next((c for c in cands if want and c["Id"] == want), None)
        if hit:
            return hit
        mine = img.get("RootFS", {}).get("Layers", [])
        fits = [c for c in cands if c["Id"] != img["Id"]
                and mine[:len(c.get("RootFS", {}).get("Layers", []))] == c.get("RootFS", {}).get("Layers", [])]
        return max(fits, key=lambda c: len(c["RootFS"]["Layers"]), default=None)

    on: dict[str, list[str]] = {}
    unplaced = []
    imgs = engine_inspect(e, [f"{image_name(target)}:{p['tag']}" for p in projects])
    for p, img in zip(projects, imgs, strict=False):
        s = under(img, setups)
        if s:
            on.setdefault(s["Id"], []).append(p["tag"])
        else:
            unplaced.append(p["tag"])
    out: dict[str, dict] = {}
    for s in setups:
        # An older setup stays in the tree until it's removed (its row's Remove, or Clean up):
        # Make current can switch back to it, as to a machine's older version.
        b = under(s, bases)
        key = b["Id"] if b else ""
        if key not in out:
            out[key] = {"id": key[7:19], "current": b is not None and b is cur_base, "created": (b or {}).get("Created", ""),
                        "size": (b or {}).get("Size", 0), "setups": []}
        out[key]["setups"].append({"id": s["Id"][7:19], "current": s is cur_setup, "created": s.get("Created", ""),
                                   "size": s.get("Size", 0), "projects": on.get(s["Id"], [])})
    ordered = sorted(out.values(), key=lambda b: (not b["current"], b["id"] == "", b["created"]), reverse=False)
    return {"bases": ordered, "unplaced": unplaced}


def remove_old_setup(e: str, target: str, setup_id: str) -> dict:
    """Removes an older, untagged setup image of a target (the tree's) and everything built on it
    (remove_branch: its tools layers, project images and the containers made from them), then its
    base when that is an older one nothing else is built on. Not the current setup or base."""
    tree = layer_tree(e, target, project_images(e, target))
    hit = next(((b, s) for b in tree["bases"] for s in b["setups"] if s["id"] == setup_id[:12] and not s["current"]), None)
    if not hit:
        raise ValueError(f"no older setup image {setup_id} of {target}")
    base, setup = hit
    full = (engine_inspect(e, [setup["id"]]) or [{}])[0].get("Id")
    if not full:
        raise ValueError(f"no older setup image {setup_id} of {target}")
    removed = remove_branch(e, [full])["removed"]
    if base["id"] and not base["current"] and len(base["setups"]) == 1:
        if subprocess.run([e, "rmi", base["id"]], capture_output=True).returncode == 0:
            removed.append(base["id"])
    return {"removed": removed}


def _rootfs(img: dict) -> list[str]:
    return (img.get("RootFS") or {}).get("Layers") or []


def image_branch(e: str, roots: list[str]) -> list[dict]:
    """These images and every image built on any of them (an image's layers start with those of
    the one it's built on: BuildKit records no parent), inspected, the deepest first."""
    tops = engine_inspect(e, roots)
    if not tops:
        return []
    ids = subprocess.run([e, "images", "-a", "-q", "--no-trunc"], capture_output=True, text=True).stdout.split()
    every = engine_inspect(e, list(dict.fromkeys(ids)))
    found: dict[str, dict] = {}
    for top in tops:
        mine = _rootfs(top)
        found[top["Id"]] = top
        for x in every:
            theirs = _rootfs(x)
            if len(theirs) > len(mine) and theirs[:len(mine)] == mine:
                found[x["Id"]] = x
    return sorted(found.values(), key=lambda x: -len(_rootfs(x)))


def remove_branch(e: str, roots: list[str]) -> dict:
    """Removes these images and everything built on them: tools layers (their environments are
    built again when next used), project and run images (built again by their next run), and the
    containers made from any of them (stopped and deleted), deepest first; then their records.
    Refused, with nothing removed, when the branch holds what can't be had again (an alias naming
    one of its images, a layer saved from a container), a target's current setup or base, or an
    image that isn't wjtest's."""
    from ..containers import envs
    imgs = image_branch(e, roots)
    if not imgs:
        raise ValueError(f"no image {', '.join(r[:19] for r in roots)}")
    tags = [t for x in imgs for t in x.get("RepoTags") or []]
    foreign = [t for t in tags if not t.startswith("wjtest")]
    if foreign:
        raise RuntimeError(f"not wjtest's, built on it: {', '.join(foreign)} (remove {'them' if len(foreign) > 1 else 'it'} with docker rmi)")
    current = [t for t in tags if not t.startswith("wjtest-tools") and not t.startswith("wjtest-tweak")
               and t.rsplit(":", 1)[-1] in ("latest", "base")]
    if current:
        raise RuntimeError(f"the current {', '.join(current)} is built on it: not removed with it")
    stop: dict[tuple, dict] = {}
    for x in imgs:
        for u in envs.blocking(envs.refs(x["Id"])):
            stop[(u["kind"], u["name"])] = u
    if stop:
        raise RuntimeError(f"kept by {envs.said(list(stop.values()))}: remove {'those' if len(stop) > 1 else 'that'} first")
    branch = {x["Id"] for x in imgs}
    removed: list[str] = []
    # Containers first: Docker keeps an image a container (even a stopped one) was made from.
    cids = subprocess.run([e, "ps", "-a", "-q", "--no-trunc"], capture_output=True, text=True).stdout.split()
    made = subprocess.run([e, "inspect", "-f", "{{.Id}} {{.Image}} {{.Name}}", *cids], capture_output=True, text=True).stdout if cids else ""
    for line in made.splitlines():
        cid, img, name = (line.split(" ", 2) + ["", ""])[:3]
        if img in branch:
            r = subprocess.run([e, "rm", "-f", cid], capture_output=True, text=True)
            if r.returncode != 0:
                raise RuntimeError(f"container {name.lstrip('/') or cid[:12]}: {r.stderr.strip()}")
            removed.append(f"container {name.lstrip('/') or cid[:12]}")
    gone = set()
    try:
        for x in imgs:
            why = envs._remove_image(e, x["Id"])
            if why:
                raise RuntimeError(f"Docker kept {(x.get('RepoTags') or [x['Id'][7:19]])[0]}: {why}")
            gone.add(x["Id"])
            removed.append((x.get("RepoTags") or [x["Id"][7:19]])[0])
    finally:
        envs.forget_images(gone)
    return {"removed": removed}


def remove_old_base(e: str, target: str, base_id: str) -> dict:
    """Removes an older, untagged base image of a target (the tree's) and everything on it:
    the containers made from it or anything built on it, the project images on its setups,
    the setups, then the base. Not the current base. Untagged images on it the tree leaves
    out go too, deepest first."""
    tree = layer_tree(e, target, project_images(e, target))
    base = next((b for b in tree["bases"] if b["id"] and b["id"] == base_id[:12] and not b["current"]), None)
    if not base:
        raise ValueError(f"no older base image {base_id} of {target}")
    full = (engine_inspect(e, [base["id"]]) or [{}])[0]
    if not full.get("Id"):
        raise ValueError(f"no older base image {base_id} of {target}")
    removed = []

    def rmi(ref: str) -> None:
        r = subprocess.run([e, "rmi", ref], capture_output=True, text=True)
        if r.returncode != 0:
            raise RuntimeError(f"{ref}: {r.stderr.strip()}")
        removed.append(ref)

    # Every image of the branch: the base, its setups and their project images, and untagged
    # images built on the base the tree doesn't show (an image's layers start with its base's).
    tags = [f"{image_name(target)}:{tag}" for s in base["setups"] for tag in s["projects"]]
    mine = (full.get("RootFS") or {}).get("Layers") or []
    dangling = subprocess.run([e, "images", "-q", "--no-trunc", "--filter", "dangling=true"],
                              capture_output=True, text=True).stdout.split()
    kids = [x for x in engine_inspect(e, dangling) if x["Id"] != full["Id"]
            and len((x.get("RootFS") or {}).get("Layers") or []) > len(mine)
            and ((x.get("RootFS") or {}).get("Layers") or [])[:len(mine)] == mine]
    branch = {full["Id"], *(x["Id"] for x in kids), *(x["Id"] for x in engine_inspect(e, [s["id"] for s in base["setups"]] + tags))}
    # Containers first: Docker keeps an image a container (even a stopped one) was made from.
    # By the image each was made from (Docker's ancestor filter doesn't see through images
    # BuildKit built, which record no parent).
    ids = subprocess.run([e, "ps", "-a", "-q", "--no-trunc"], capture_output=True, text=True).stdout.split()
    made = subprocess.run([e, "inspect", "-f", "{{.Id}} {{.Image}}", *ids], capture_output=True, text=True).stdout if ids else ""
    for line in made.splitlines():
        cid, _, img = line.partition(" ")
        if img in branch:
            r = subprocess.run([e, "rm", "-f", cid], capture_output=True, text=True)
            if r.returncode != 0:
                raise RuntimeError(f"container {cid[:12]}: {r.stderr.strip()}")
            removed.append(f"container {cid[:12]}")
    for tag in tags:
        rmi(tag)
    for s in base["setups"]:
        rmi(s["id"])
    left = {x["Id"] for x in engine_inspect(e, [x["Id"] for x in kids])}      # what removing the setups didn't take
    for x in sorted((k for k in kids if k["Id"] in left), key=lambda x: -len(x["RootFS"]["Layers"])):
        rmi(x["Id"][7:19])
    rmi(base["id"])
    return {"removed": removed}


_ARCHES = {"amd64", "arm64", "arm", "386", "ppc64le", "s390x", "riscv64"}


def _wjtest_images(e: str) -> list[dict]:
    """Every tagged image of wjtest's: by its labels (a base, setup, project or kept run image
    records wjtest.target or wjtest.project) or the file browser's throwaway ones."""
    seen, out = set(), []
    for args in (["--filter", "label=wjtest.target"], ["--filter", "label=wjtest.project"], ["wjtest-browse"]):
        lines = subprocess.run([e, "images", *args, "--format", "{{json .}}"], capture_output=True, text=True).stdout
        for line in lines.splitlines():
            with contextlib.suppress(ValueError):
                x = json.loads(line)
                repo, tag = str(x.get("Repository", "")), x.get("Tag")
                if not repo.startswith("wjtest-") or tag in (None, "", "<none>") or (repo, tag) in seen:
                    continue
                seen.add((repo, tag))
                out.append({"repo": repo, "tag": tag, "id": x.get("ID"), "size": x.get("Size"),
                            "created": x.get("CreatedSince") or x.get("CreatedAt")})
    return out


def leftover_images(e: str, projects: dict[str, list[dict]] | None = None) -> dict[str, dict]:
    """wjtest's tagged images the Docker page shows nowhere else: {name: {why, images: [{repo,
    tag, id, size, created}]}}, name being the repository without "wjtest-". A target's card
    shows its setup, base and project images while its setup image is there; the runs group
    every wjtest-run image. Anything else lands here: a renamed or removed target's, a base
    whose setup image is gone, another platform's images, the file browser's leftovers.
    projects: {built target: its project_images()}, when the caller has them (every built
    target, and only those)."""
    shown = set()
    built = projects.keys() if projects is not None else [t for t in TARGETS if image_id(e, image_name(t))]
    for t in built:
        projs = projects[t] if projects is not None else project_images(e, t)
        shown |= {f"{image_name(t)}:latest", f"{base_name(t)}", *(f"{image_name(t)}:{x['tag']}" for x in projs)}
    left: dict[str, dict] = {}
    for x in _wjtest_images(e):
        # Run images, tools layers and saved layers are someone else's to show (envs.py: the
        # tree's tools rows, Clean up's unreferenced, envs.leftovers): they carry their target's
        # labels from the image they're built on.
        if x["repo"] in ("wjtest-run", "wjtest-tools", "wjtest-tweak", "wjtest-image", "wjtest-parent") or f"{x['repo']}:{x['tag']}" in shown:
            continue
        name = x["repo"].removeprefix("wjtest-")
        g = left.setdefault(name, {"why": _leftover_why(name), "images": []})
        g["images"].append(x)
    for g in left.values():
        # Project images, then the setup, then the base: the order they can be removed in.
        g["images"].sort(key=lambda i: {"latest": 1, "base": 2}.get(i["tag"], 0))
    return left


def _leftover_why(name: str) -> str:
    if name == "browse":
        return "the file browser's throwaway images of stopped containers"
    if name in TARGETS:
        return "its setup image is missing, so its card doesn't show them: Build makes it again"
    t, _, arch = name.rpartition("-")
    if arch in _ARCHES and t in TARGETS:
        return f"{t}'s images for {arch} (WJTEST_CONTAINER_PLATFORM), not this computer's platform"
    return "no blueprint has this name now (renamed or removed)"


def remove_leftover(e: str, name: str) -> dict:
    """Removes the images leftover_images() lists under a name (never one a card shows): the
    containers made from them first (Docker keeps an image a container was made from), then
    each image, projects first."""
    g = leftover_images(e).get(name)
    if not g:
        raise ValueError(f"no leftover images of {name}")
    refs = [f"{i['repo']}:{i['tag']}" for i in g["images"]]
    full = {x["Id"] for x in engine_inspect(e, refs) if x.get("Id")}
    removed, gone = [], []
    ids = subprocess.run([e, "ps", "-a", "-q", "--no-trunc"], capture_output=True, text=True).stdout.split()
    made = subprocess.run([e, "inspect", "-f", "{{.Id}} {{.Image}}", *ids], capture_output=True, text=True).stdout if ids else ""
    for line in made.splitlines():
        cid, _, img = line.partition(" ")
        if img in full:
            r = subprocess.run([e, "rm", "-f", cid], capture_output=True, text=True)
            if r.returncode != 0:
                raise RuntimeError(f"container {cid[:12]}: {r.stderr.strip()}")
            gone.append(cid[:12])
    for ref in refs:
        r = subprocess.run([e, "rmi", ref], capture_output=True, text=True)
        if r.returncode != 0:
            raise RuntimeError(f"{ref}: {r.stderr.strip()}")
        removed.append(ref)
    return {"removed": removed, "containers": gone}


def make_current(e: str, target: str, setup_id: str) -> dict:
    """Makes an older setup image of a target (the tree's) and its base the current ones: the
    target's tags (wjtest-<target>, wjtest-<target>:base) move onto them. The images they
    leave stay, untagged, until removed; project images on the setup are usable again (their
    tags carry the setup they were built on). Not a setup whose base is gone."""
    tree = layer_tree(e, target, project_images(e, target))
    hit = next(((b, s) for b in tree["bases"] for s in b["setups"] if s["id"] == setup_id[:12] and not s["current"]), None)
    if not hit:
        raise ValueError(f"no older setup image {setup_id} of {target}")
    base, setup = hit
    if not base["id"]:
        raise RuntimeError(f"{setup_id[:12]}'s base image is gone")
    was = {"setup": (engine_inspect(e, [image_name(target)]) or [{}])[0].get("Id", "")[7:19],
           "base": (engine_inspect(e, [base_name(target)]) or [{}])[0].get("Id", "")[7:19]}
    moved: list[tuple[str, str]] = []           # (tag, where it was): put back if the next fails
    for ref, tag, before in ((base["id"], base_name(target), was["base"]), (setup["id"], image_name(target), was["setup"])):
        r = subprocess.run([e, "tag", ref, tag], capture_output=True, text=True)
        if r.returncode != 0:
            for t, old in moved:
                if old:
                    subprocess.run([e, "tag", old, t], capture_output=True)
            raise RuntimeError(f"{tag}: {r.stderr.strip()}")
        moved.append((tag, before))
    return {"setup": setup["id"], "base": base["id"], "was": was}


def unused_images(e: str) -> list[dict]:
    """wjtest's untagged images that nothing uses: older base, setup and project images a
    rebuild left behind (labelled wjtest.*), no image built on them and no container made from them. Other untagged images
    on the engine aren't wjtest's to remove."""
    ids = subprocess.run([e, "images", "-q", "--no-trunc", "--filter", "dangling=true"], capture_output=True,
                         text=True).stdout.split()
    # Not a tools layer's or a saved layer's image: what refers to them is envs.py's (an alias by
    # image id keeps an older one), and Clean up offers them from there (envs.unreferenced).
    imgs = [x for x in engine_inspect(e, ids)
            if ((x.get("Config") or {}).get("Labels") or {}).get("wjtest.layer") not in ("tools", "tweak")
            and any(k.startswith("wjtest.") for k in ((x.get("Config") or {}).get("Labels") or {}))]
    if not imgs:
        return []
    used = set(subprocess.run([e, "ps", "-a", "--no-trunc", "--format", "{{.Image}}"], capture_output=True,
                              text=True).stdout.split())
    # Built on: an image whose layers start with this one's (any image, tagged or not).
    every = engine_inspect(e, subprocess.run([e, "images", "-aq", "--no-trunc"], capture_output=True, text=True).stdout.split())
    layers = {x["Id"]: (x.get("RootFS") or {}).get("Layers") or [] for x in every}
    out = []
    for x in imgs:
        mine = layers.get(x["Id"]) or []
        if x["Id"] in used or x["Id"][7:19] in used:
            continue
        if any(i != x["Id"] and len(ls) > len(mine) and ls[:len(mine)] == mine for i, ls in layers.items()):
            continue
        lab = (x.get("Config") or {}).get("Labels") or {}
        target = lab.get("wjtest.target", "")
        what = lab.get("wjtest.layer", "")
        out.append({"id": x["Id"][7:19], "full": x["Id"], "target": target, "what": what,
                    "project": lab.get("wjtest.project", ""), "created": x.get("Created", ""), "size": x.get("Size", 0)})
    return sorted(out, key=lambda x: x["created"])


def remove_unused(e: str, image_id: str) -> dict:
    """One of unused_images(), by its id (12 characters or the whole): never anything else."""
    x = next((x for x in unused_images(e) if image_id in (x["id"], x["full"])), None)
    if not x:
        raise ValueError(f"{image_id} isn't one of wjtest's unused images")
    r = subprocess.run([e, "rmi", x["full"]], capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(r.stderr.strip())
    return x


def _bytes(txt: str) -> int:
    """Docker's sizes ("10.63GB", "512kB", "0B") as bytes."""
    m = re.fullmatch(r"([\d.]+)\s*([kKMGT]?)i?B", str(txt).strip())
    return int(float(m[1]) * {"": 1, "k": 1e3, "K": 1e3, "M": 1e6, "G": 1e9, "T": 1e12}[m[2]]) if m else 0


def build_cache(e: str) -> dict | None:
    """Docker's build cache: {size, reclaimable, count} in bytes (reclaimable: what no image
    being built holds; Docker's figure). None for an engine without one (Podman's)."""
    if Path(e).name != "docker":
        return None
    out = subprocess.run([e, "system", "df", "--format", "{{json .}}"], capture_output=True, text=True).stdout
    for line in out.splitlines():
        with contextlib.suppress(ValueError):
            x = json.loads(line)
            if x.get("Type") == "Build Cache":
                return {"size": _bytes(x.get("Size", "")), "reclaimable": _bytes(x.get("Reclaimable", "")),
                        "count": int(x.get("TotalCount") or 0)}
    return {"size": 0, "reclaimable": 0, "count": 0}


def prune_build_cache(e: str, everything: bool) -> dict:
    """docker builder prune: what no image holds, or with everything the whole cache. It's the
    engine's, every project's on this computer: their next builds take longer."""
    if Path(e).name != "docker":
        raise RuntimeError("only Docker has a build cache to clear")
    before = build_cache(e) or {}
    r = subprocess.run([e, "builder", "prune", "-f", *(["-a"] if everything else [])], capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(r.stderr.strip() or "docker builder prune failed")
    after = build_cache(e) or {}
    return {"freed": max(0, before.get("size", 0) - after.get("size", 0)), **after}


def clean_unused(e: str) -> dict:
    """Removes unused_images(); one Docker still refuses (in use since) is skipped."""
    removed, skipped = [], []
    for x in unused_images(e):
        r = subprocess.run([e, "rmi", x["full"]], capture_output=True, text=True)
        (removed if r.returncode == 0 else skipped).append({**x, **({} if r.returncode == 0 else {"why": r.stderr.strip()})})
    return {"removed": removed, "skipped": skipped, "bytes": sum(x["size"] for x in removed)}


def chain(e: str, ref: str) -> list[dict]:
    """What a container image stands on, top first: [{kind, name, id, current}] for the image
    itself (a project or run image), the setup image and the base it was built on, from the
    wjtest.base labels each records."""
    out = []
    lab = labels(e, ref)
    target = lab.get("wjtest.target", "")
    if lab.get("wjtest.project"):
        out.append({"kind": "project", "name": ref.split(":", 1)[-1], "id": image_id(e, ref)[7:19]})
        ref = lab.get("wjtest.base", "")
        lab = labels(e, ref) if ref else {}
    if target in TARGETS:
        setup_id = ref or image_id(e, image_name(target))
        out.append({"kind": "setup", "name": image_name(target), "id": setup_id[7:19],
                    "current": setup_id == image_id(e, image_name(target))})
        base_id = lab.get("wjtest.base", "")
        if base_id:
            out.append({"kind": "base", "name": base_name(target), "id": base_id[7:19],
                        "current": base_id == image_id(e, base_name(target))})
    elif ref:
        out.append({"kind": "image", "name": ref, "id": ref[7:19] if ref.startswith("sha256:") else ""})
    return out


def base_of_project(ref: str) -> dict:
    """The desktop image a project image was built on: {ref, note}. Its id from the image's
    label while that image is still there; else today's desktop image, which may differ."""
    e = util.need_engine()
    target = ref.split(":", 1)[0]
    r = subprocess.run([e, "image", "inspect", "--format", '{{index .Config.Labels "wjtest.base"}}', ref],
                       capture_output=True, text=True)
    base = r.stdout.strip()
    if base and base != "<no value>" and image_id(e, base):
        note = "" if image_id(e, target) == base else f"the {target} image it was built on (older than today's)"
        return {"ref": base, "note": note}
    return {"ref": target, "note": f"today's {target} image: the one it was built on is gone or unrecorded"}


def project_images(e: str, target: str, project: str | None = None) -> list[dict]:
    """The project images on a target: {tag, project, packages, id, size, created}."""
    out = subprocess.run([e, "images", "--filter", "label=wjtest.project", "--format", "{{json .}}",
                          image_name(target)], capture_output=True, text=True).stdout
    found = []
    for line in out.splitlines():
        try:
            x = json.loads(line)
        except ValueError:
            continue
        if x.get("Tag") in (None, "", "<none>", "latest"):
            continue
        found.append({"tag": x["Tag"], "id": x.get("ID"), "size": x.get("Size"),
                      "created": x.get("CreatedSince") or x.get("CreatedAt")})
    if not found:
        return []
    ids = [f"{image_name(target)}:{x['tag']}" for x in found]
    r = subprocess.run([e, "image", "inspect", "--format", "{{json .Config.Labels}}", *ids], capture_output=True, text=True)
    for x, line in zip(found, r.stdout.splitlines(), strict=False):
        try:
            lab = json.loads(line) or {}
        except ValueError:
            lab = {}
        x["project"] = lab.get("wjtest.project", "")
        x["packages"] = lab.get("wjtest.packages", "").split()
        x["built_on"] = lab.get("wjtest.base", "")
        x["env"] = lab.get("wjtest.env", "")
    return [x for x in found if project is None or x.get("project") == project]


# ---- progress ----------------------------------------------------------------------------------

def hold_path(target: str) -> str:
    return f"/containers/{target}/hold"


SESSION_LINE = re.compile(rb"^session: [\w-]+: (.+)$", re.M)


# A step of an image build in its log: BuildKit's plain progress (#5 [2/7] RUN ...; #5 CACHED;
# #5 0.42 <output>; #5 DONE 3.1s) or Podman's (STEP 2/7: RUN ...; --> Using cache ...).
_BK_STEP = re.compile(r"^#(\d+) \[(?:[^\]]*? )?(\d+/\d+)\] (.+)$")
_BK_MORE = re.compile(r"^#(\d+) (CACHED|DONE\b|ERROR\b|\d+\.\d+ )")
_PM_STEP = re.compile(r"^STEP (\d+/\d+): (.+)$")


def step_text(cmd: str) -> str:
    """A build step, short: what an apt or dnf install installs, else its command's start."""
    cmd = " ".join(cmd.split())
    m = re.search(r"(?:apt-get|dnf|apk|zypper|pacman)\s+(?:install|add|-S)\s+(.*?)(?:\s*&&|$)", cmd)
    if m:
        pk = [w for w in m.group(1).split() if not w.startswith("-") and "=" not in w and "::" not in w]
        more = f" +{len(pk) - 6}" if len(pk) > 6 else ""
        return f"installing {' '.join(pk[:6])}{more}"
    if "wjtest: toolset" in cmd:
        return "checking its toolsets"
    if cmd.startswith("RUN dpkg-query -W") or cmd.startswith("RUN rpm -q"):
        return "checking its packages are there"
    if cmd.startswith("COPY stage/"):
        return "copying its [prepare] files"
    if m := re.match(r"RUN cd /tmp/wjtest-prepare && .*?\bsh (\S+)", cmd):
        return f"running {m.group(1)}"
    if "after-setup.sh" in cmd:
        return "its blueprint's after-setup"
    if "/wjtest/install.sh" in cmd:
        return "installing wjtest's session tools"
    cmd = re.sub(r"^(RUN|COPY|ADD)\s+", lambda x: x.group(1).lower() + " ", cmd)
    return cmd if len(cmd) <= 70 else cmd[:69] + "…"


class BuildSteps:
    """An image build's steps as they run (cached ones aren't said): in the terminal, a line
    each saying whose, and on its target's hold (the UI's progress). Follows the build logs,
    each from where it ends now (a build appends to one)."""

    def __init__(self, name: str, logs: list[Path], hold: str = ""):
        self.name, self.logs, self.hold = name, logs, hold
        self.at = {p: p.stat().st_size if p.exists() else 0 for p in logs}
        self.rest = {p: "" for p in logs}
        self.pending: dict[str, str] = {}
        self._stop = threading.Event()
        self._th = threading.Thread(target=self._run, daemon=True)

    def start(self) -> None:
        self._th.start()

    def stop(self) -> None:
        if self._th.is_alive():
            self._stop.set()
            self._th.join(2)
        self.read()

    def _run(self) -> None:
        while not self._stop.wait(0.5):
            with contextlib.suppress(Exception):
                self.read()

    def read(self) -> None:
        for p in self.logs:
            try:
                with open(p, "rb") as f:
                    f.seek(self.at[p])
                    data = f.read()
            except OSError:
                continue
            self.at[p] += len(data)
            text = self.rest[p] + data.decode(errors="replace")
            *lines, self.rest[p] = text.split("\n")
            for ln in lines:
                self.line(ln.rstrip("\r"))

    def line(self, ln: str) -> None:
        if m := _BK_STEP.match(ln):
            self.pending[m.group(1)] = f"{m.group(2)} {step_text(m.group(3))}"     # steps can run side by side
        elif m := _BK_MORE.match(ln):
            said = self.pending.pop(m.group(1), None)
            if said and m.group(2) != "CACHED":
                self.say(said)
        elif m := _PM_STEP.match(ln):
            self.pending = {"podman": f"{m.group(1)} {step_text(m.group(2))}"}
        elif self.pending.get("podman") and ln.strip():
            said = self.pending.pop("podman")
            if not ln.startswith("--> Using cache"):
                self.say(said)

    def say(self, step: str) -> None:
        if step.split(" ", 1)[1].startswith("FROM "):
            return
        print(f"  {ui._c('2')}{self.name}: {step}{ui._c('0')}", file=sys.stderr, flush=True)
        if self.hold:
            progress.report(None, f"image: {step}", force=True, to=self.hold)


class Watcher:
    """Each running target's progress, for its hold (the UI's Containers page): the session's
    own steps (its "session: <target>: ..." lines: building, starting) until the checks
    write /out/progress.json (the agent's helper), then theirs; the result at the end."""

    def __init__(self, outs: dict[str, Path], holds: dict[str, str] | None = None):
        self.outs = outs
        # Each one's hold is its target's (app-linux@debian-13-xfce: debian-13-xfce's).
        self.holds = {t: hold_path((holds or {}).get(t, t)) for t in outs}
        self.finished: set[str] = set()
        self.seen: dict[str, tuple] = {}
        self._stop = threading.Event()
        self._th = threading.Thread(target=self._run, daemon=True)

    def start(self) -> None:
        for t in self.outs:
            progress.report(None, "starting", force=True, to=self.holds[t])
        self._th.start()

    def stop(self) -> None:
        self._stop.set()
        self._th.join(2)

    def now(self, t: str) -> tuple[float | None, str]:
        out = self.outs[t]
        try:
            p = json.loads((out / "progress.json").read_text())
            if p.get("status") or p.get("progress") is not None:
                return p.get("progress"), p.get("status", "")
        except (OSError, ValueError):
            pass
        try:
            with open(out / "logs" / "session.log", "rb") as f:
                f.seek(max(0, f.seek(0, 2) - 16384))
                lines = SESSION_LINE.findall(f.read())
            if lines:
                return None, lines[-1].decode(errors="replace").strip()
        except OSError:
            pass
        return None, "starting"

    def tick(self) -> None:
        for t in self.outs:
            if t in self.finished:
                continue
            cur = self.now(t)
            if cur != self.seen.get(t):
                said = (self.seen.get(t) or (None, ""))[1]
                self.seen[t] = cur
                progress.report(cur[0], cur[1], force=True, to=self.holds[t])
                if cur[1] and cur[1] != said and cur[1] != "starting":
                    self.say(t, cur[1])

    def say(self, t: str, status: str) -> None:
        """A step of one's (a session's line, a check starting) in the terminal or log, as it
        comes: the containers run side by side, so each line says whose."""
        print(f"  {ui._c('2')}{t}: {status}{ui._c('0')}", file=sys.stderr, flush=True)

    def done(self, t: str, rc: int) -> None:
        self.finished.add(t)
        c = counts(self.outs[t] / "results.json")
        status = ("passed" if rc == 0 else "build failed" if rc == 3 else "failed") + (f": {c}" if c else "")
        progress.report(100, status, force=True, to=self.holds[t])

    def _run(self) -> None:
        while not self._stop.wait(0.5):
            with contextlib.suppress(Exception):
                self.tick()


def manage(action: str, targets: list[str]) -> int:
    """wjtest container build|setup|update|rm|list [target...]: the container images themselves
    (infrastructure, run by wjtestd). build: base and setup, with Docker's cache; setup: wjtest's
    setup again on the base there is; update: both again, the distribution's image pulled afresh."""
    e = util.need_engine()
    from ..catalog import aliases
    targets = [aliases.resolve(t, "docker") if ":" not in t else f"{aliases.resolve(t.split(':', 1)[0], 'docker')}:{t.split(':', 1)[1]}"
               for t in targets]
    # rm also takes one project image: <target>:<project>-<hash>; and a run's on another image
    # (wjtest run --on image:<ref>): run:<tag>, wjtest-run:<tag>.
    runs = [t.split(":", 1)[1] for t in targets if t.startswith("run:")]
    if runs:
        if action != "rm" or len(runs) != len(targets):
            ui.die("only rm takes a run's image (run:<tag>), and on its own")
        e = util.need_engine()
        rc = 0
        for tag in runs:
            if not image_id(e, f"wjtest-run:{tag}"):
                ui.die(f"no run image wjtest-run:{tag}")
            ui.log(f"removing wjtest-run:{tag}")
            rc = rc or subprocess.run([e, "rmi", f"wjtest-run:{tag}"]).returncode
        return rc
    tagged = [t for t in targets if ":" in t]
    if tagged:
        if action != "rm" or len(tagged) != len(targets):
            ui.die("only rm takes a project image (<target>:<project>-<hash>)")
        rc = 0
        for t in tagged:
            target, tag = t.split(":", 1)
            if target not in TARGETS or not any(x["tag"] == tag for x in project_images(e, target)):
                ui.die(f"no project image {t} (wjtest container list)")
            ui.log(f"removing {image_name(target)}:{tag}")
            rc = rc or subprocess.run([e, "rmi", f"{image_name(target)}:{tag}"]).returncode
        return rc
    for t in targets:
        if t not in TARGETS:
            ui.die(f"unknown target '{t}' (targets: {' '.join(TARGETS)})")
    if action == "list":
        out = subprocess.run([e, "images", "--format", "{{.Repository}} {{.Size}} {{.CreatedSince}}"],
                             capture_output=True, text=True).stdout
        for line in sorted(x for x in out.splitlines() if x.startswith("wjtest-")):
            print(line)
        for t in targets or TARGETS:
            for x in project_images(e, t):
                print(f"{image_name(t)}:{x['tag']} {x['size']} {x['created']}  {len(x.get('packages', []))} packages")
        return 0
    rc = 0
    for t in targets or TARGETS:
        if action == "rm":
            # The project images are built on it: they go first (or docker refuses).
            for x in project_images(e, t):
                ui.log(f"removing {image_name(t)}:{x['tag']}")
                subprocess.run([e, "rmi", f"{image_name(t)}:{x['tag']}"])
            from ..containers import envs
            rc = envs.clear_target(e, t) or rc
            if image_id(e, image_name(t)):
                ui.log(f"removing {image_name(t)} and its base")
                rc = subprocess.run([e, "rmi", image_name(t)]).returncode or rc
            if image_id(e, base_name(t)):
                subprocess.run([e, "rmi", base_name(t)])
        else:
            verb = {"update": "updating", "setup": "building wjtest's setup of"}.get(action, "building")
            ui.log(f"{verb} {image_name(t)} ({e})")
            ok = build_image(e, t, None, mode=action)
            rc = rc or (0 if ok else 1)
    return rc


def counts(results: Path) -> str:
    try:
        r = json.loads(results.read_text())["results"]
    except (OSError, ValueError, KeyError):
        return ""
    c = collections.Counter(x["result"] for x in r)
    return ", ".join(f"{v} {k.lower()}" for k, v in c.items())


def results_data(results: Path) -> dict | None:
    """A results.json as --json gives it: the counts, and each check that didn't pass."""
    try:
        rows = json.loads(results.read_text())["results"]
        c = collections.Counter(x["result"] for x in rows)
        return {"total": len(rows), "passed": c["PASS"], "failed": c["FAIL"], "errors": c["ERROR"], "skipped": c["SKIP"],
                "not_passed": [{"id": x.get("id"), "name": x.get("name"), "result": x["result"], "details": x.get("details") or []}
                               for x in rows if x["result"] not in ("PASS", "SKIP")]}
    except (OSError, ValueError, KeyError, TypeError):
        return None


def project_containers(project: Project) -> list[str]:
    """The container names a project's [targets] lists: under `containers` (a target, an alias,
    <env>@<target>), and `container:<name>` entries under any key (the older spelling)."""
    out = []
    for k, v in (project.section("targets") or {}).items():
        for n in v if isinstance(v, list) else []:
            n = str(n)
            if k == "containers":
                out.append(n.removeprefix("container:"))
            elif n.startswith("container:"):
                out.append(n.removeprefix("container:"))
    return list(dict.fromkeys(out))


def container_sections(project: Project) -> tuple[dict, dict]:
    """A project's [deploy.container] (command: the build, in /src) and [check.container] (app,
    args, env, host_env), env as a table: {NAME = "value"}, or as [check.linux]'s, one string of
    assignments."""
    dep, chk = project.section("deploy", "container"), dict(project.section("check", "container"))
    env = chk.get("env") or {}
    if isinstance(env, str):
        import shlex
        env = dict(kv.split("=", 1) for kv in shlex.split(env) if "=" in kv)
    chk["env"] = {str(k): str(v) for k, v in env.items()}
    return dep, chk


def check_containers(project: Project, layout: config.Layout, targets: list[str], watch: bool, only: str,
                     rebuild: bool, run: str, out: Path, repeat: int = 1) -> list[dict]:
    """wjtest test's containers: each name (a target, an alias, <env>@<target>: envs.resolve) on
    its image: its target's images, its tools layer (and one of [prepare]'s toolsets), the
    project's own layer on top, then a session per name, side by side. A name's results go in
    a folder of its name under `out`. Each one's result: {target, result, rc, checks, dir, log,
    why}; result is passed, failed, build failed or error (its image couldn't be made)."""
    from ..containers import envs
    resolved = {n: envs.resolve(n, project) for n in targets}
    for n, r in resolved.items():
        if not has_desktop(r.target):
            ui.die(f"{n} has no desktop ({r.target}): its checks need one "
                   f"(wjtest run --on {n} and wjtest term --on {n} work on it)")
    targets = list(resolved)
    e = util.need_engine()
    from ..network import netwatch
    for n in netwatch.remove_orphan_helpers(e):          # an earlier run's, left running
        ui.log(f"removed {n}: a capture left running by an earlier run")
    checks = bundle.build(project, layout)
    fixtures = project.fixtures_dir
    t0 = time.time()
    data: list[dict] = []

    # Images: one after another (they share layers and the apt cache), quick when cached;
    # each target's desktop image, then the project's image on it.
    images: dict[str, str] = {}
    prep_tools = prepare_section(project)["toolsets"]
    for n in targets:
        r = resolved[n]
        t = r.target
        (out / n / "logs").mkdir(parents=True, exist_ok=True)
        ui.log(f"image {n}" + (f" ({r.note})" if r.note else "") + f" ({e})")
        log = out / n / "logs" / "image.log"
        log.unlink(missing_ok=True)
        progress.report(None, f"building the {n} image", force=True, to=hold_path(t))
        steps = BuildSteps(n, [log, out / n / "logs" / "project-image.log"], hold_path(t))
        steps.start()
        try:
            if not build_image(e, t, log, rebuild):
                print("\n".join(log.read_text(errors="replace").splitlines()[-20:]), file=sys.stderr)
                ui.die(f"building the {t} image failed ({log})")
            envs.build(r, log=log, rebuild=rebuild, prepare_toolsets=prep_tools)
            for k in r.keys:                     # each tools layer it stands on is the project's
                envs.touch(k, "project", project.name)
            progress.report(None, f"{project.name}'s {n} image", force=True, to=hold_path(t))
            images[n] = ensure_project_image(e, project, t, out / n / "logs" / "project-image.log", rebuild,
                                             base=None if r.kind == "setup" else r.image, env=n)
        except ui.Fatal as ex:
            steps.stop()
            # Its image couldn't be made: that one fails, the others go on.
            ui.bad(f"{n}: {ex}")
            data.append({"target": n, "result": "error", "rc": None, "checks": None, "dir": str(out / n),
                         "log": str(log), "why": str(ex)})
            progress.report(force=True, to=hold_path(t))
            continue
        steps.stop()
        progress.report(None, "waiting for the other targets' images" if n != targets[-1] else "starting", force=True, to=hold_path(t))

    # User mapping: files in /build and /out belong to the host user.
    user = util.container_user(e)
    # [deploy.container] and [check.container]: what to build, start and pass to the checks (session.sh).
    dep, sec = container_sections(project)
    jobs = config.env("JOBS") or str(os.cpu_count() or 4)
    files = "\n".join(f"{f['from']}\t{f['to']}" for f in project.deploy_files("container"))
    for f in project.deploy_files("container"):
        if not (project.root / f["from"]).is_file():
            ui.die(f"{project.root / 'wjtest.toml'}: deploy file {f['from']} not found")
    # Each container's network, watched from here (containernet.py), unless it has none.
    from ..network import containernet
    watches: dict[str, containernet.Watch] = {}

    procs: list[tuple[subprocess.Popen, str]] = []
    port = 5990
    names = []
    for n in [n for n in targets if n in images]:
        t = resolved[n].target
        build = project.build_dir(n)
        build.mkdir(parents=True, exist_ok=True)
        ports = []
        # GNOME runs headless (its wm.sh): there's no screen to open a viewer on.
        screen = watch and driver(t) != "gnome"
        password = vnc_password() if screen else ""
        if screen:
            port = util.free_port(port + 1)
            ports = ["-p", f"127.0.0.1:{port}:5900", "-e", VNC_PASSWORD]
            (out / n / "vnc-port").write_text(f"{port}\n")
        ui.log(f"run {n}" + (f" (VNC on 127.0.0.1:{port})" if screen else " (GNOME runs without a screen: nothing to watch)" if watch else ""))
        name = f"wjtest-{t}-{run}" + (f"-{re.sub(r'[^a-z0-9-]+', '-', n.split('@')[0])[:20]}" if n != t else "")
        names.append(name)
        values = project.values("container", sec, target=t)
        args = " ".join(util.expand(sec.get("args", ""), values).split())
        build_cmd = util.expand(dep.get("command", ""), values)
        env = {**{k: util.expand(v, values) for k, v in sec["env"].items()},
               "WJTEST_TARGET": t, "WJTEST_PROJECT": project.name, "WJTEST_WATCH": "1" if watch else "0",
               "WJTEST_ONLY": only, "WJTEST_REPEAT": str(repeat), "WJTEST_JOBS": jobs, "WJTEST_BUILD": build_cmd, "WJTEST_FILES": files,
               "WJTEST_DEPLOY": f"cd /src && {build_cmd}" if build_cmd else "",
               "WJTEST_APP": util.expand(sec.get("app", ""), values), "WJTEST_CHECK_ARGS": args,
               # The checks' progress (the agent's helper) goes to a file in /out; Watcher
               # passes it on as this target's.
               "WJTEST_PROGRESS_URL": "", "WJTEST_PROGRESS_FILE": "/out/progress.json"}
        mounts = ["-v", f"{project.root}:/src:ro", "-v", f"{build}:/build", "-v", f"{out / n}:/out",
                  "-v", f"{checks}:/checks:ro"]
        if fixtures and fixtures.is_dir():
            mounts += ["-v", f"{fixtures}:/fixtures:ro"]
        if network_allowed(t) and config.env("CONTAINER_NETWATCH") != "0":
            watches[n] = containernet.Watch(e, name, images[n], checks, True)
            watches[n].serve()
            mounts += watches[n].run_args()
        cmd = [e, "run", "--rm", "--init", "--name", name, *user, *ports, *network_args(t), *appearance_args(t), "--shm-size=512m",
               *[a for k, v in env.items() for a in ("-e", f"{k}={v}")], *mounts, images[n]]
        log = open(out / n / "logs" / "session.log", "wb")
        procs.append((subprocess.Popen(cmd, stdout=log, stderr=subprocess.STDOUT,
                                       env={**os.environ, VNC_PASSWORD: password} if password else None), n))
        if n in watches and not watches[n].start():
            ui.warn(f"{n}: its network isn't watched: {watches[n].error}")
        if screen:
            threading.Timer(2, util.open_viewer, args=(port, password)).start()

    if watch:
        ui.log("watching; Ctrl+C stops the containers")

        def stop(*_):
            for n in names:
                subprocess.run([e, "rm", "-f", n], capture_output=True)
            for w in watches.values():
                w.stop()
            sys.exit(130)
        signal.signal(signal.SIGINT, stop)
        signal.signal(signal.SIGTERM, stop)

    watcher = Watcher({t: out / t for _, t in procs}, {n: resolved[n].target for _, n in procs})
    watcher.start()
    for proc, t in procs:
        rc = proc.wait()
        if repeat > 1 and rc != 3:               # 3: the build failed, nothing ran
            from ..run import repeat as repeats
            rc = repeats.merge(out / t, repeat)
        watcher.done(t, rc)
        c = counts(out / t / "results.json")
        net_failed = False
        if t in watches:
            # What it did on the network, and the project's verdict on it ([network]), as a VM's check.
            act = watches[t].finish()
            watches[t].stop()
            if act:
                from ..cli.guestcmds import net_verdict
                before = rc
                rc = net_verdict(project, act, rc) if rc != 3 else rc
                net_failed = rc != before
                (out / t / "network.json").write_text(json.dumps(act, indent=1) + "\n")
        if rc == 0:
            res = "passed"
            ui.ok(f"{t}: {c}")
        elif rc == 3:
            res = "build failed"
            ui.bad(f"{t}: build failed (logs/build.log)")
        else:
            res = "failed"
            ui.bad(f"{t}: {c or f'exit {rc}'}" + (" (its network use: network.json)" if net_failed else " (see logs/session.log)"))
        data.append({"target": t, "result": res, "rc": rc, "checks": results_data(out / t / "results.json"),
                     "dir": str(out / t), "log": str(out / t / "logs" / ("build.log" if rc == 3 else "session.log")),
                     "why": ""})
        # Its record, for the report: the container, what its name resolved to (the layer, the chain below it, a tools layer's spec and contents) and how its
        # session ended.
        r = resolved[t]
        (out / t / "run.json").write_text(json.dumps({"name": "test", "target": {"kind": "container", "name": t,
                                                                                 "ref": r.target, "os": "linux",
                                                                                 "env": r.describe(), "chain": r.chain},
                                                     "project": project.name, "rc": rc, "ended": time.time(),
                                                     "state": "done" if rc == 0 else "failed",
                                                     "phases": {"test": round(time.time() - t0, 1)}}) + "\n")
    watcher.stop()
    ui.log(f"containers: {int(time.time() - t0)} s")
    return data
