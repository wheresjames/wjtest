"""A run's environment: packages and a setup script, built once into a
cached layer, and build caches.

- Container targets and images: an image FROM the target's (or any) image, with the packages,
  the setup script and the `runner` user (the host's uid, so files in /src are the user's):
  `wjtest-<target>:run-<name>-<hash>`, or `wjtest-run:<name>-<hash>` on any image. Docker
  caches it; the same inputs give the same image.
- Machines: a layer `run-<name>-<hash>` built by the project-layer machinery (prepare.py) from a [prepare] made of the run's packages and setup.
"""

from __future__ import annotations

import contextlib
import datetime
import hashlib
import json
import re
import shlex
import subprocess
import tempfile
import time
from pathlib import Path

from .. import ui, util

FAMILIES = ("apt", "dnf", "apk", "zypper", "pacman")

# Names that differ between families, by the name people type (the apt one, mostly).
ALIASES = {
    "g++": {"dnf": "gcc-c++", "zypper": "gcc-c++", "pacman": "gcc"},
    "c++": {"apt": "g++", "dnf": "gcc-c++", "zypper": "gcc-c++", "pacman": "gcc", "apk": "g++"},
    "docker": {"apt": "docker.io", "dnf": "moby-engine", "zypper": "docker", "pacman": "docker", "apk": "docker"},
    "python3-venv": {"dnf": "python3", "zypper": "python3", "pacman": "python", "apk": "python3"},
    "python3-pip": {"pacman": "python-pip", "apk": "py3-pip"},
    "build-essential": {"dnf": "gcc gcc-c++ make", "zypper": "gcc gcc-c++ make", "pacman": "base-devel",
                        "apk": "build-base"},
    "golang": {"apt": "golang-go", "pacman": "go", "apk": "go"},
    "pkg-config": {"dnf": "pkgconf-pkg-config", "pacman": "pkgconf", "apk": "pkgconf"},
    "libssl-dev": {"dnf": "openssl-devel", "zypper": "libopenssl-devel", "pacman": "openssl", "apk": "openssl-dev"},
    "ninja": {"apt": "ninja-build", "dnf": "ninja-build", "apk": "samurai"},
    "ninja-build": {"pacman": "ninja", "apk": "samurai", "zypper": "ninja"},
    "libboost-dev": {"dnf": "boost-devel", "zypper": "boost-devel", "pacman": "boost", "apk": "boost-dev"},
    "libboost-all-dev": {"dnf": "boost-devel", "zypper": "boost-devel", "pacman": "boost", "apk": "boost-dev"},
    "libpoco-dev": {"dnf": "poco-devel", "zypper": "poco-devel", "pacman": "poco", "apk": "poco-dev"},
    # --no-install-recommends leaves out the CA certificates git and curl need for https.
    "git": {"apt": "git ca-certificates"},
    "curl": {"apt": "curl ca-certificates"},
    "wget": {"apt": "wget ca-certificates"},
    "npm": {"pacman": "npm"},
    "xz": {"apt": "xz-utils"},
}

CACHE_VARS = {"CCACHE_DIR": "ccache", "npm_config_cache": "npm", "CARGO_HOME": "cargo", "PIP_CACHE_DIR": "pip",
              "GOCACHE": "go-build", "GOMODCACHE": "go-mod", "GRADLE_USER_HOME": "gradle", "YARN_CACHE_FOLDER": "yarn"}


def slug(name: str) -> str:
    return re.sub(r"[^a-z0-9-]+", "-", name.lower()).strip("-")[:40] or "run"


def packages_for(spec, family: str) -> list[str]:
    """The packages for a family: a {family: [...]} table's list, else the plain list with
    ALIASES applied. ui.die() for a string where a list goes (its letters aren't packages)."""
    if isinstance(spec, dict):
        plain = spec[family] if family in spec else spec.get("all") or spec.get("*") or []
    else:
        plain = spec or []
    if not isinstance(plain, (list, tuple)) or not all(isinstance(p, str) for p in plain):
        ui.die(f"packages: a list of names (packages = [\"jq\"]), not {plain!r}")
    if isinstance(spec, dict) and family in spec:
        return list(plain)
    plain = list(plain)
    out: list[str] = []
    for p in plain:
        out += ALIASES.get(p, {}).get(family, p).split()
    return out


def cache_env(root: str) -> dict[str, str]:
    return {k: f"{root}/{v}" for k, v in CACHE_VARS.items()}


# ---- containers ---------------------------------------------------------------------------------

INSTALL = {
    "apt": "export DEBIAN_FRONTEND=noninteractive && apt-get update -qq && "
           "apt-get install -y -qq --no-install-recommends -o Acquire::Retries=5 {p} && rm -rf /var/lib/apt/lists/*",
    "dnf": "(command -v dnf >/dev/null && dnf -y install --setopt=retries=5 {p} || microdnf -y install {p}) && "
           "(dnf clean all || microdnf clean all || true)",
    "apk": "apk add --no-cache {p}",
    "zypper": "zypper -n install --no-recommends {p} && zypper clean -a",
    "pacman": "pacman -Sy --noconfirm --needed {p} && pacman -Scc --noconfirm",
}
DETECT = {"apt": "command -v apt-get", "dnf": "command -v dnf || command -v microdnf", "apk": "command -v apk",
          "zypper": "command -v zypper", "pacman": "command -v pacman"}


def sudo_setup(uid: int) -> str:
    """Passwordless sudo for the user with this uid, as a desktop user has: sudo installed when
    the image lacks it, the account usable (a shadow entry of '*': no password to log in with,
    but not locked, which sudo's PAM account check refuses) and a NOPASSWD rule."""
    install = " el".join(f"if {DETECT[f]} >/dev/null 2>&1; then {INSTALL[f].format(p='sudo')};" for f in FAMILIES)
    return (f"(command -v sudo >/dev/null 2>&1 || {{ {install} else echo 'wjtest: no package manager for sudo' >&2; exit 1; fi; }}) && "
            f"u=$(awk -F: '$3 == {uid} {{ print $1; exit }}' /etc/passwd) && "
            "if grep -q \"^$u:\" /etc/shadow; then sed -i \"s/^$u:[^:]*:/$u:*:/\" /etc/shadow; "
            "else echo \"$u:*:19000:0:99999:7:::\" >> /etc/shadow; fi && "
            "mkdir -p /etc/sudoers.d && echo \"$u ALL=(ALL) NOPASSWD: ALL\" > /etc/sudoers.d/wjtest-runner && "
            "chmod 0440 /etc/sudoers.d/wjtest-runner")


def dockerfile(base: str, spec, setup: str | None, uid: int, gid: int, files: bool = False, sudo: bool = False) -> str:
    """FROM base: the packages with whichever package manager it has, the setup script, and
    a home for the runner user (the host's uid; an existing user with that uid keeps its name);
    with sudo, passwordless sudo for that user (sudo_setup)."""
    lines = [f"FROM {base}", "USER root"]
    want = {f: packages_for(spec, f) for f in FAMILIES}
    if any(want.values()):
        branches = []
        for f in FAMILIES:
            if want[f]:
                q = " ".join(shlex.quote(p) for p in sorted(set(want[f])))
                branches.append(f"if {DETECT[f]} >/dev/null 2>&1; then {INSTALL[f].format(p=q)};")
        sh = " el".join(branches) + " else echo 'wjtest: no package manager this image has (apt, dnf, apk, " \
            "zypper, pacman) for these packages' >&2; exit 1; fi"
        lines.append(f"RUN {sh}")
    lines.append(f"RUN mkdir -p /home/runner /src /out /cache && chown {uid}:{gid} /home/runner /src /out /cache && "
                 f"(grep -q '^[^:]*:[^:]*:{uid}:' /etc/passwd || echo 'runner:x:{uid}:{gid}:wjtest:/home/runner:/bin/sh' "
                 f">> /etc/passwd) && (grep -q '^[^:]*:[^:]*:{gid}:' /etc/group || echo 'runner:x:{gid}:' >> /etc/group)")
    if sudo:
        lines.append(f"RUN {sudo_setup(uid)}")
    if setup and files:
        # Cached steps: their scripts and files beside the setup, run from there (spec.setup_files).
        lines += ["COPY stage/ /tmp/wjtest-stage/", "RUN sh /tmp/wjtest-stage/setup.sh && rm -rf /tmp/wjtest-stage"]
    elif setup:
        lines += ["COPY setup.sh /tmp/wjtest-setup.sh", "RUN sh /tmp/wjtest-setup.sh && rm -f /tmp/wjtest-setup.sh"]
    return "\n".join(lines) + "\n"


def image_tag(e: str, base: str, base_tag: str, name: str, spec, setup: str | None, uid: int, gid: int,
              files_key: str = "", sudo: bool = False) -> str:
    from ..providers.container import image_id
    k = {"base": image_id(e, base) or base, "packages": spec, "setup": setup, "uid": uid, "gid": gid}
    if files_key:
        k["files"] = files_key            # only when there are any: older images keep their tags
    if sudo:
        k["sudo"] = True                  # the same: only when asked for
    h = hashlib.sha256(json.dumps(k, sort_keys=True).encode()).hexdigest()[:12]
    return f"{base_tag}:run-{slug(name)}-{h}"


def ensure_image(e: str, base: str, base_tag: str, name: str, spec, setup: str | None, uid: int, gid: int,
                 log: Path, target_label: str, files: dict[str, bytes] | None = None, sudo: bool = False,
                 use: str = "") -> str:
    """The run image on base, built when missing (older ones of the same name on the same
    base are removed, as project images are). use: what for ("run primes", "group db"), which is recorded."""
    from ..providers.container import image_id
    if not image_id(e, base):
        ui.log(f"pulling {base}")
        with open(log, "ab") as f:
            if subprocess.run([e, "pull", base], stdout=f, stderr=subprocess.STDOUT).returncode != 0:
                ui.die(f"could not pull {base} (see {log})")
    from .spec import files_hash
    tag = image_tag(e, base, base_tag, name, spec, setup, uid, gid, files_hash(files) if files else "", sudo)
    if image_id(e, tag):
        used(tag, use)
        return tag
    pk = sorted({p for f in FAMILIES for p in packages_for(spec, f)}) if spec else []
    ui.log(f"building {tag}" + (f" ({len(packages_for(spec, 'apt'))} packages)" if pk else ""))
    with tempfile.TemporaryDirectory() as tmp:
        ctx = Path(tmp)
        util.write_lf(ctx / "Dockerfile", dockerfile(base, spec, setup, uid, gid, bool(files), sudo))
        if setup and files:
            st = ctx / "stage"
            for rel, b in files.items():
                (st / rel).parent.mkdir(parents=True, exist_ok=True)
                (st / rel).write_bytes(b)
            util.write_lf(st / "setup.sh", setup)
        elif setup:
            util.write_lf(ctx / "setup.sh", setup)
        labels = {"wjtest.project": f"run:{name}", "wjtest.key": tag.split(":", 1)[1], "wjtest.target": target_label,
                  "wjtest.packages": " ".join(packages_for(spec, "apt")), "wjtest.base": image_id(e, base),
                  # Its own: a tools layer's under it is inherited, and would skip that layer.
                  "wjtest.parent": image_id(e, base),
                  # Its own kind: labels are inherited, and one on a tools layer would read as one.
                  "wjtest.layer": "run"}
        cmd = [e, "build", "-t", tag, *[a for k, v in labels.items() for a in ("--label", f"{k}={v}")], str(ctx)]
        with open(log, "ab") as f:
            if subprocess.run(cmd, stdout=f, stderr=subprocess.STDOUT).returncode != 0:
                tail = "\n".join(log.read_text(errors="replace").splitlines()[-15:])
                ui.die(f"building {tag} failed:\n{tail}\n(all of it: {log})")
    prefix = tag.rsplit("-", 1)[0]
    out = subprocess.run([e, "images", "--format", "{{.Repository}}:{{.Tag}}", base_tag], capture_output=True,
                         text=True).stdout.split()
    for old in out:
        if old != tag and old.rsplit("-", 1)[0] == prefix:
            subprocess.run([e, "rmi", old], capture_output=True)   # in use: refused, tried next time
    used(tag, use)
    return tag


# Clean up offers a run image that nothing has started from for this long.
RUN_IMAGE_DAYS = 14
RUN_TAG = re.compile(r":run-(.+)-[0-9a-f]{12}$")


def used(tag: str, use: str) -> None:
    """Records when a run image was last started from, and what for."""
    from ..containers.envs import layers_db
    if use:
        with contextlib.suppress(OSError):
            with layers_db(write=True) as d:
                d.setdefault("run_images", {})[tag] = {"last": time.time(), "use": use}


def run_images(e: str) -> list[dict]:
    """The run images (<repository>:run-<name>-<hash>): [{tag: its whole name, name, id, on: what it was made on, packages,
    size: its own part, when what it was made on is still there, created, last, use}]."""
    from ..containers.envs import layers_db
    from ..providers.container import engine_inspect
    names = subprocess.run([e, "images", "--format", "{{.Repository}}:{{.Tag}}"], capture_output=True, text=True)
    tags = [t for x in names.stdout.split() if (t := x.removeprefix("localhost/")).startswith("wjtest-") and RUN_TAG.search(t)]
    if names.returncode:
        return []
    with layers_db() as d:
        known = d.get("run_images", {})
    if gone := set(known) - set(tags):
        with layers_db(write=True) as d:
            for t in gone:
                d.get("run_images", {}).pop(t, None)
    out, images = [], {t: x for x in engine_inspect(e, tags) for t in x.get("RepoTags") or []}
    labels = {t: (x.get("Config") or {}).get("Labels") or {} for t, x in images.items()}
    under = sorted({x["wjtest.base"] for x in labels.values() if x.get("wjtest.base")})
    bases = {x["Id"]: x.get("Size", 0) for x in engine_inspect(e, under)}
    for t in tags:
        x = images.get(t) or images.get(f"localhost/{t}")
        if not x:
            continue
        lab, rec, size = (x.get("Config") or {}).get("Labels") or {}, known.get(t, {}), x.get("Size", 0)
        try:
            made = datetime.datetime.fromisoformat(x.get("Created", "")).timestamp()
        except ValueError:
            made = 0.0
        out.append({"tag": t, "name": RUN_TAG.search(t)[1], "id": x["Id"], "on": lab.get("wjtest.target", "").removeprefix("image:"),
                    "packages": lab.get("wjtest.packages", "").split(), "size": max(0, size - bases.get(lab.get("wjtest.base", ""), 0)),
                    "created": made, "last": rec.get("last", 0), "use": rec.get("use", "")})
    return out


def unused_run_images(e: str) -> list[dict]:
    """Those nothing has started from for RUN_IMAGE_DAYS and no container was made from: Clean up's to offer."""
    from ..containers.envs import containers_on
    old = time.time() - RUN_IMAGE_DAYS * 86400
    return [x for x in run_images(e) if max(x["last"], x["created"]) < old and not containers_on(e, {x["id"]})]


# ---- machines -----------------------------------------------------------------------------------

def layer_project(name: str, spec, setup: str | None, setup_windows: str | None, stage: Path,
                  setup_macos: str | None = None, files: dict[str, bytes] | None = None):
    """A Project for prepare.ensure(): [prepare.linux] of the run's packages (per family) and
    setup, [prepare.windows] of its PowerShell setup, [prepare.macos] of its shell setup; files:
    what the setup needs beside it (cached steps' scripts, a pack's or the source's files), by
    path. Its layer key is run-<name>-<hash>."""
    from ..project import Project
    data: dict = {"project": {"name": f"run-{slug(name)}"}, "prepare": {}}
    rels = []
    for rel, b in (files or {}).items():
        f = stage / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(b)
        rels.append(rel)
    if spec or setup:
        lx: dict = {}
        if spec:
            lx["packages"] = {f: packages_for(spec, f) for f in FAMILIES}
        if setup:
            util.write_lf(stage / "setup.sh", setup)
            lx["script"] = "setup.sh"
            if rels:
                lx["files"] = rels
        data["prepare"]["linux"] = lx
    if setup_windows:
        (stage / "setup.ps1").write_text(setup_windows)
        data["prepare"]["windows"] = {"script": "setup.ps1", **({"files": rels} if rels else {})}
    if setup_macos:
        util.write_lf(stage / "setup.sh", setup_macos)
        data["prepare"]["macos"] = {"script": "setup.sh", **({"files": rels} if rels else {})}
    return Project(stage, data)


def read_setup(value: str | None) -> str | None:
    """--setup FILE|CMD: a file's text, else the command itself."""
    if not value:
        return None
    # A command can be longer than a file name may be (an MSYS2 pacman line), or hold a newline.
    if "\n" not in value and len(value) < 1024:
        try:
            p = Path(value).expanduser()
            if p.is_file():
                return p.read_text()
        except OSError:
            pass
    return value + "\n"


