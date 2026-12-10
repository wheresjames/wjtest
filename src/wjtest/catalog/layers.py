"""Image layers: base, setup and project layers as qcow2 overlays.

    images/<machine>/<version>/              the base layer: base.qcow2, OVMF_VARS.base.fd,
                                             tpm.base/ (Windows), image.json
    images/<machine>/<version>/setup/        the setup layer: disk.qcow2 (backed by ../base.qcow2),
                                             OVMF_VARS.fd, tpm/, layer.json
    layers/<machine>/<key>/                  a project layer, backed by its image's top layer
    layers/<machine>/<name>/                 a saved layer: an instance frozen by hand,
                                             backed by whatever that instance was made on

A layer never changes once built: it is built under <dir>.build, shut down cleanly, then
renamed into place, and an update makes a new one beside it. Images without a setup layer
are *flat*: the base holds everything (Windows, whose unattended install does wjtest's setup
too, and plain installs).
"""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import shutil
import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from .. import config, ui, util
from .guests import Guest, has_base

KEY_RE = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,80}$")
BUILD_PORT = 3100   # SSH ports for builds start here (wjtestd hands out 2222-2999 to instances)


@dataclass
class Layer:
    dir: Path
    disk: Path
    vars: Path
    tpm: Path
    kind: str      # base | setup | project | saved
    key: str       # base | setup | <project key> | <saved layer name>

    @property
    def meta(self) -> dict:
        f = self.dir / ("image.json" if self.kind == "base" else "layer.json")
        try:
            return json.loads(f.read_text())
        except (OSError, ValueError):
            return {}

    @property
    def spec(self) -> str:
        """How an instance names this layer to start on (`vm up --layer`): base@<version>,
        setup@<version>, or the key of a project or saved layer."""
        return f"{self.kind}@{self.image}" if self.kind in ("base", "setup") else self.key

    @property
    def image(self) -> str:
        """The image version this layer belongs to (a project layer: the one it was built on)."""
        return self.meta.get("image", "") if self.kind in ("project", "saved") else (
            self.dir.name if self.kind == "base" else self.dir.parent.name)

    def touch(self) -> None:
        """Marks the layer as used now (gc keeps each project's most recently used layer)."""
        try:
            (self.dir / "used").touch()
        except OSError:
            pass

    @property
    def last_used(self) -> str:
        """When the layer was last built or used, ISO time (for gc)."""
        built = self.meta.get("built", "")
        try:
            used = dt.datetime.fromtimestamp((self.dir / "used").stat().st_mtime).isoformat(timespec="seconds")
        except OSError:
            used = ""
        return max(built, used)

    @property
    def ident(self) -> str:
        """What a layer above depends on: the image version and this layer's own inputs."""
        return f"{self.image}:{self.kind}:{self.meta.get('hash', '')}"


def version_key(v) -> tuple:
    """Image versions in the order they were made: YYYYMMDD, then YYYYMMDD.2, .3 ... .10 (the
    same day's next ones), compared as numbers, not text; other names (an import) first."""
    name = getattr(v, "name", v)
    parts = name.split(".")
    if all(p.isdigit() for p in parts):
        return (1, *map(int, parts))
    return (0, name)


def versions(images_dir: Path) -> list[Path]:
    """A machine's image versions, oldest first."""
    if not images_dir.is_dir():
        return []
    return sorted((v for v in images_dir.iterdir() if v.is_dir() and not v.is_symlink()), key=version_key)


def base_of(image: Path) -> Layer:
    if (image / "base.vz").is_dir():           # a macOS image: its VM directory (providers/vz.py)
        vz = image / "base.vz"
        return Layer(image, vz / "disk.raw", vz / "aux.img", image / "tpm.base", "base", "base")
    return Layer(image, image / "base.qcow2", image / "OVMF_VARS.base.fd", image / "tpm.base", "base", "base")


def setup_of(image: Path) -> Layer | None:
    d = image / "setup"
    if not (d / "layer.json").is_file():
        return None
    if (d / "vm").is_dir():                    # a macOS image's: a VM directory cloned from base.vz
        return Layer(d, d / "vm" / "disk.raw", d / "vm" / "aux.img", d / "tpm", "setup", "setup")
    return Layer(d, d / "disk.qcow2", d / "OVMF_VARS.fd", d / "tpm", "setup", "setup")


def top_of(image: Path) -> Layer:
    """The layer instances outside a project start from."""
    return setup_of(image) or base_of(image)


def is_flat(image: Path) -> bool:
    return setup_of(image) is None


def project_dir(layout: config.Layout, machine: str, key: str) -> Path:
    if not KEY_RE.match(key):
        ui.die(f"bad layer key '{key}'")
    return layout.layers / machine / key


def layer_at(layout: config.Layout, machine: str, key: str) -> Layer | None:
    """The project or saved layer under layers/<machine>/<key>, if built."""
    d = project_dir(layout, machine, key)
    try:
        kind = json.loads((d / "layer.json").read_text()).get("kind")
    except (OSError, ValueError):
        return None
    kind = "saved" if kind == "saved" else "project"
    if (d / "vm").is_dir():                    # a macOS machine's: a VM directory, cloned from its parent's
        return Layer(d, d / "vm" / "disk.raw", d / "vm" / "aux.img", d / "tpm", kind, key)
    return Layer(d, d / "disk.qcow2", d / "OVMF_VARS.fd", d / "tpm", kind, key)


def project_layer(layout: config.Layout, machine: str, key: str) -> Layer | None:
    x = layer_at(layout, machine, key)
    return x if x and x.kind == "project" else None


def all_layers(layout: config.Layout, machine: str) -> list[Layer]:
    """The project and saved layers of a machine."""
    d = layout.layers / machine
    if not d.is_dir():
        return []
    return [x for x in (layer_at(layout, machine, p.name) for p in sorted(d.iterdir())
                        if p.is_dir() and KEY_RE.match(p.name)) if x]


def project_layers(layout: config.Layout, machine: str) -> list[Layer]:
    return [x for x in all_layers(layout, machine) if x.kind == "project"]


def saved_layers(layout: config.Layout, machine: str) -> list[Layer]:
    return [x for x in all_layers(layout, machine) if x.kind == "saved"]


SPEC_RE = re.compile(r"^(base|setup)(?:@([A-Za-z0-9][A-Za-z0-9_.-]{0,80}))?$")


def resolve(layout: config.Layout, g: Guest, spec: str) -> Layer | None:
    """The frozen disk an instance starts on (the workbench): `base` or
    `setup` (of the current image), `base@<version>` or `setup@<version>`, or the key of a
    project or saved layer. None if there is no such layer."""
    m = SPEC_RE.match(spec)
    if m:
        kind, version = m.groups()
        image = g.images_dir / version if version else g.image()
        if not image or not has_base(image) or image.is_symlink() and version:
            return None
        return base_of(image) if kind == "base" else setup_of(image)
    if not KEY_RE.match(spec):
        return None
    return layer_at(layout, g.name, spec)


def is_spec(spec: str) -> bool:
    return bool(SPEC_RE.match(spec) or KEY_RE.match(spec))


# ---- which files a disk needs ----------------------------------------------------------------

def chain(disk: Path) -> list[Path]:
    """The disk and every file below it (qemu-img's backing chain)."""
    if not disk.exists():
        return []
    qi = util.qemu_img()
    if not qi:
        return [disk]
    r = subprocess.run([qi, "info", "-U", "--output=json", "--backing-chain", str(disk)], capture_output=True,
                       text=True)
    try:
        return [Path(x["filename"]).resolve() for x in json.loads(r.stdout)]
    except (ValueError, KeyError):
        return [disk]


# A macOS machine's disks are APFS clones (providers/vz.py): no backing file says what one was
# made from, so its layer.json does (its image version, its parent), and a VM's instance.json
# the disk it started on.

def _mac_spec_below(layout: config.Layout, machine: str, spec: str, seen: set[str]) -> list[Path]:
    """A macOS disk's spec (base@v, setup@v, base, setup, a layer's key): that disk and those
    below it."""
    images = layout.images / machine
    m = SPEC_RE.match(spec or "")
    if m:
        kind, version = m.groups()
        image = (images / version) if version else (images / "current").resolve()
        s = setup_of(image) if kind == "setup" else None
        return ([s.disk] if s else []) + [base_of(image).disk]
    lay = layer_at(layout, machine, spec) if spec and KEY_RE.match(spec) and spec not in seen else None
    if not lay:
        return []
    seen.add(spec)
    return [lay.disk] + mac_below(layout, machine, lay.meta, seen)


def mac_below(layout: config.Layout, machine: str, meta: dict, seen: set[str] | None = None) -> list[Path]:
    """The disks under a macOS layer, by its layer.json: its parent layers', then its image
    version's setup and base."""
    par = meta.get("parent") or {}
    kind, image = par.get("kind"), meta.get("image")
    if kind in ("base", "setup"):
        return _mac_spec_below(layout, machine, f"{kind}@{image}", seen or set()) if image else []
    return _mac_spec_below(layout, machine, par.get("key") or "", seen or set())


def users(layout: config.Layout, machine: str) -> dict[Path, list[str]]:
    """{file: [who uses it]} for every disk of the machine's instances and project layers: the
    files below each (a qcow2's backing chain; a macOS clone's, mac_below)."""
    out: dict[Path, list[str]] = {}
    inst = layout.instances / machine

    def add(files: list[Path], who: str) -> None:
        for f in files:
            out.setdefault(f.resolve(), []).append(who)
    for p in sorted(inst.iterdir()) if inst.is_dir() else []:
        if not p.is_dir():
            continue
        if (p / "vm" / "disk.raw").exists():
            try:
                on = json.loads((p / "instance.json").read_text()).get("on") or "setup"
            except (OSError, ValueError):
                on = "setup"
            add(_mac_spec_below(layout, machine, on, set()), f"instance {p.name}")
        else:
            add(chain(p / "disk.qcow2")[1:], f"instance {p.name}")
    for x in all_layers(layout, machine):
        add(mac_below(layout, machine, x.meta) if x.disk.name == "disk.raw" else chain(x.disk)[1:], f"layer {x.key}")
    return out


# ---- building -------------------------------------------------------------------------------

def progress_name(kind: str, meta: dict | None) -> str:
    """What a build's progress calls it: an environment's tools are one kind of project layer."""
    return "environment" if (meta or {}).get("tools") else f"{kind} layer"


def build(g: Guest, layout: config.Layout, parent: Layer, out: Path, *, kind: str, key: str, hashed: str,
          work: Callable, extra_meta: dict | None = None) -> Layer:
    """Builds a layer on `parent` into `out`: boots an overlay headless, runs work(vm) in it,
    shuts it down cleanly and renames it into place. All or nothing. Each step goes to the UI
    (progress on the holds the CLI has open: the layer's own while a project builds it)."""
    from .. import progress
    from ..providers import qemu
    if g.macos:
        from ..providers import vz
        return vz.build_layer(g, layout, parent, out, kind=kind, key=key, hashed=hashed, work=work,
                              extra_meta=extra_meta)
    what = progress_name(kind, extra_meta)
    tmp = out.with_name(out.name + ".build")
    failed = out.with_name(out.name + ".failed")
    if tmp.exists():
        shutil.rmtree(tmp)
    tmp.mkdir(parents=True)
    # Relative to the layer's own directory; .build is its sibling, so the path holds after the rename.
    backing = os.path.relpath(parent.disk, out)
    subprocess.run([util.need_qemu_img(), "create", "-q", "-f", "qcow2", "-b", backing, "-F", "qcow2",
                    str(tmp / "disk.qcow2")], check=True)
    shutil.copy(parent.vars, tmp / "OVMF_VARS.fd")
    if g.windows:
        if parent.tpm.is_dir():
            shutil.copytree(parent.tpm, tmp / "tpm", symlinks=True)
        else:
            (tmp / "tpm").mkdir()

    bg = Guest(g.name, g.conf, layout, instance_name="build", instance_dir=tmp)
    vm = qemu.VM(bg, layout)
    t0 = time.time()
    try:
        port = util.free_port(BUILD_PORT)
        bg.port_file.write_text(f"{port}\n")
        files = vm.run_files()
        if g.windows:
            files.tpm_sock = qemu.start_swtpm(tmp, bg.tpm)
        cmd = qemu.build_command(bg, "run", files, port=port, ovmf_code=qemu.ovmf_code_for(bg, files.vars),
                                 name=f"wjtest-{g.name}-{kind}", display="none", audio="none",
                                 cpus=config.env("VM_CPUS"), memory=config.env("VM_MEMORY"))
        ui.log(f"booting {g.name} on its {parent.kind} layer (headless; console: {bg.console_log})")
        progress.report(2, f"{what}: booting", force=True)
        qemu.spawn(cmd, bg.qemu_log)
        time.sleep(2)
        if not vm.running():
            raise BuildError("QEMU did not start: " + bg.qemu_log.read_text(errors="replace")[-2000:])
        wait = 900 if g.windows else 300
        ui.log(f"waiting for it to boot and answer on SSH (up to {wait // 60} min)")
        if not vm.wait_ssh(wait, f"{what}: booting"):
            raise BuildError(f"no SSH after boot (console: {bg.console_log})")
        ui.log(f"{g.name} is up after {time.time() - t0:.0f} s")
        progress.report(10, f"{what}: building in the VM", force=True)
        work(vm)
        progress.report(90, f"{what}: shutting down", force=True)
        # down() shuts down from inside over SSH: a desktop may answer the ACPI power button
        # with a dialog (XFCE).
        if not vm.down(timeout=180, hard=False):
            raise BuildError("the machine did not shut down cleanly")
    except (BuildError, ui.Fatal, subprocess.CalledProcessError, KeyboardInterrupt) as e:
        if vm.running():
            vm.kill()
        if failed.exists():
            shutil.rmtree(failed)
        tmp.rename(failed)
        if isinstance(e, KeyboardInterrupt):
            raise
        ui.die(f"building the {kind} layer failed: {e}\n  kept for inspection: {failed}")
    for f in ("pid", "port", "qmp.sock", "vnc.sock", "tpm.sock", "swtpm.pid"):
        (tmp / f).unlink(missing_ok=True)
    meta = {"kind": kind, "key": key, "machine": g.name, "hash": hashed, "image": parent.image,
            "parent": {"kind": parent.kind, "key": parent.key, "ident": parent.ident, "disk": backing},
            "built": dt.datetime.now().isoformat(timespec="seconds"),
            "minutes": round((time.time() - t0) / 60, 1), **(extra_meta or {})}
    (tmp / "layer.json").write_text(json.dumps(meta, indent=2) + "\n")
    progress.report(98, f"{what}: saving", force=True)
    if out.exists():
        shutil.rmtree(out)
    tmp.rename(out)
    shutil.rmtree(failed, ignore_errors=True)
    ui.log(f"{kind} layer built in {meta['minutes']} min: {out} ({util.du(out / 'disk.qcow2')})")
    return Layer(out, out / "disk.qcow2", out / "OVMF_VARS.fd", out / "tpm", kind, key)


class BuildError(Exception):
    pass


def finish_linux(vm) -> None:
    """Before a Linux layer is saved: no package caches, no stale session state, trimmed."""
    vm.ssh("rm -f ~/.cache/wjtest/session.env; sudo sh -c 'apt-get clean 2>/dev/null; dnf clean all 2>/dev/null; zypper clean -a 2>/dev/null; pacman -Scc --noconfirm 2>/dev/null; "
           "rm -rf /tmp/wjtest-*; fstrim -a'", quiet=True)


# ---- garbage collection ----------------------------------------------------------------------

def gc(layout: config.Layout, machine: str, dry_run: bool = False) -> list[tuple[Path, str]]:
    """Removes what nothing needs: image versions other than the current one that no instance
    or layer uses; project layers no instance uses that are built on an older image version
    or superseded by a newer layer of the same project; saved layers past their expiry that
    nothing uses; failed builds. Kept instances and saved layers keep everything below them.
    Returns [(path, why)]."""
    images = layout.images / machine
    current = (images / "current").resolve() if (images / "current").exists() else None
    used = users(layout, machine)
    removed: list[tuple[Path, str]] = []

    def in_use(d: Path) -> list[str]:
        d = d.resolve()
        return sorted({w for f, ws in used.items() if f == d or d in f.parents for w in ws})

    def group(lay: Layer) -> tuple[str, str]:
        """Its project, and the layer it's on when that isn't the image's own (an environment's)."""
        par = lay.meta.get("parent") or {}
        return (lay.meta.get("project") or lay.key.rsplit("-", 1)[0],
                par.get("key", "") if par.get("kind") not in ("base", "setup") else "")

    from . import vmenvs
    # The most recently used (or built) layer of each project on the current image is its
    # cache; the others are superseded (another [prepare]) once no instance uses them.
    newest: dict[tuple, tuple[str, str]] = {}
    for lay in project_layers(layout, machine):
        p = group(lay)
        if current and lay.image == current.name and lay.last_used >= newest.get(p, ("", ""))[1]:
            newest[p] = (lay.key, lay.last_used)
    for lay in project_layers(layout, machine):
        p = group(lay)
        if in_use(lay.dir) or vmenvs.aliases_of(machine, lay.key):
            continue
        if not current or lay.image != current.name:
            removed.append((lay.dir, f"project layer on image {lay.image}, not the current one"))
        elif newest.get(p, ("",))[0] != lay.key:
            removed.append((lay.dir, f"superseded by {newest[p][0]}"))
        elif vmenvs.unused(layout, machine, lay, time.time()):
            removed.append((lay.dir, f"a tools layer no name means, unused for {vmenvs.unused_days():g} days"))
    # Saved layers (made by hand) stay until deleted, or until their expiry passes.
    today = dt.date.today().isoformat()
    for lay in saved_layers(layout, machine):
        exp = lay.meta.get("expires")
        if exp and exp < today and not in_use(lay.dir) and not vmenvs.aliases_of(machine, lay.key):
            removed.append((lay.dir, f"saved layer, expired {exp}"))
    lroot = layout.layers / machine
    if lroot.is_dir():
        removed += [(p, "failed build") for p in lroot.iterdir() if p.name.endswith(".failed")]
    if images.is_dir():
        for v in sorted(images.iterdir()):
            if v.is_symlink() or not v.is_dir():
                continue
            if v.name.endswith(".failed"):
                removed.append((v, "failed build"))
                continue
            if current and v == current:
                for f in v.iterdir():
                    if f.name.endswith(".failed"):
                        removed.append((f, "failed build"))
                continue
            # Layers about to be removed don't keep their image version.
            gone = {p for p, _ in removed}
            who = [w for w in in_use(v) if not any(w == f"layer {p.name}" for p in gone)]
            if not who:
                removed.append((v, "old image version, unused" if base_of(v).disk.exists() else "failed image"))
    if not dry_run:
        for p, _ in removed:
            if p.is_dir():
                shutil.rmtree(p)
            else:
                p.unlink(missing_ok=True)
        if lroot.is_dir() and not any(lroot.iterdir()):
            lroot.rmdir()
    return removed


# ---- a disk's own settings (the disk dialog's Settings tab) ------------------------------------
# A base, setup, project or saved layer may carry settings of its own in its record: a label
# (a name to show; its real name stays) and network (true/false: its VMs may reach the network,
# or run isolated). A VM takes each setting from the nearest disk under it that has one, else
# from its machine (machine → base → setup → layers above → the VM's own disk).
SETTINGS = ("label", "network")


def record_file(g: Guest, lay: Layer) -> Path:
    """A layer's record, where its settings are kept: image.json for a base, layer.json for the
    others. A base that a later image version shares (`vm setup` makes it a hard link) keeps
    them in the version it was installed for, as the disk tree shows it."""
    if lay.kind == "base":
        own = g.image_meta(lay.dir).get("base_from")
        d = g.images_dir / own if own and (g.images_dir / own / "image.json").is_file() else lay.dir
        return d / "image.json"
    return lay.dir / "layer.json"


def settings_of(g: Guest, lay: Layer) -> dict:
    """A layer's own settings ({} when it has none: all inherited)."""
    try:
        m = json.loads(record_file(g, lay).read_text())
    except (OSError, ValueError):
        return {}
    return {k: m[k] for k in SETTINGS if k in m}


def write_record(f: Path, changes: dict) -> dict:
    """Changes a record (image.json, layer.json) in place, at once: None removes a key."""
    try:
        m = json.loads(f.read_text())
    except (OSError, ValueError):
        ui.die(f"{f} is missing or unreadable")
    for k, v in changes.items():
        if v is None:
            m.pop(k, None)
        else:
            m[k] = v
    tmp = f.with_name(f".{f.name}.tmp")
    tmp.write_text(json.dumps(m, indent=2) + "\n")
    tmp.replace(f)
    return m


def parent_of(layout: config.Layout, g: Guest, lay: Layer) -> Layer | None:
    """The layer a layer was built or saved on (its record's parent), None for a base."""
    if lay.kind == "base":
        return None
    if lay.kind == "setup":
        return base_of(lay.dir.parent)
    m = lay.meta
    par = m.get("parent") or {}
    if par.get("kind") in ("base", "setup"):
        return resolve(layout, g, f"{par['kind']}@{m['image']}") if m.get("image") else None
    return layer_at(layout, g.name, par["key"]) if par.get("key") and KEY_RE.match(par["key"]) else None


def lineage(layout: config.Layout, g: Guest, lay: Layer | None) -> list[Layer]:
    """A layer and the ones under it, nearest first, down to its base."""
    out: list[Layer] = []
    while lay is not None and len(out) < 64 and all(x.dir != lay.dir for x in out):
        out.append(lay)
        lay = parent_of(layout, g, lay)
    return out


def start_layer(layout: config.Layout, g: Guest) -> Layer | None:
    """The layer an instance stands on: the one it was made on (instance.json), else the one a
    new instance would start on (the current image's top layer)."""
    im = g.instance_meta()
    spec = im.get("on") or (f"{im['layer']}@{im.get('image')}" if im.get("layer") in ("base", "setup") else im.get("layer"))
    if spec:
        return resolve(layout, g, spec)
    image = g.image()
    return top_of(image) if image else None


def inherited(layout: config.Layout, g: Guest, lay: Layer | None, key: str) -> tuple[object, Layer | None]:
    """(value, the layer it comes from) for a setting along a layer's lineage; (None, None)
    when none of them sets it (the machine's applies)."""
    for x in lineage(layout, g, lay):
        s = settings_of(g, x)
        if key in s:
            return s[key], x
    return None, None


def rename_saved(layout: config.Layout, g: Guest, old: str, new: str) -> Layer:
    """Renames a saved layer: its directory, then what names it. The disks made directly on it
    (instances, layers) get their backing path rewritten (qemu-img rebase -u: the header only);
    instance.json's `on`/`layer` and the layers' records (parent, on) follow. Nothing on it may
    be running (the caller checks). Undone as far as it got if a step fails."""
    lay = layer_at(layout, g.name, old)
    if not lay or lay.kind != "saved":
        ui.die(f"{g.name} has no saved layer {old}")
    if not KEY_RE.match(new):
        ui.die(f"bad layer name '{new}' (lowercase letters, digits, . _ -)")
    if new == old:
        return lay
    out = layout.layers / g.name / new
    if out.exists() or out.with_name(new + ".build").exists() or resolve(layout, g, new) is not None:
        ui.die(f"{g.name} has a layer {new} already")
    from . import disktree
    old_disk = os.path.realpath(lay.disk)
    # The disks right on it: each instance's (the file it writes to) and each layer's.
    kids: list[Path] = []
    inst = layout.instances / g.name
    for d in sorted(inst.iterdir()) if inst.is_dir() else []:
        kids += [f for f in d.glob("*.qcow2") if f.is_file()]
    kids += [x.disk for x in all_layers(layout, g.name) if x.dir != lay.dir and x.disk.suffix == ".qcow2"]
    kids = [f for f in kids if (b := disktree.backing(f)) and os.path.realpath(b) == old_disk]
    qi = util.need_qemu_img()
    lay.dir.rename(out)
    done: list[Path] = []
    try:
        new_disk = out / lay.disk.relative_to(lay.dir)
        for f in kids:
            subprocess.run([qi, "rebase", "-u", "-f", "qcow2", "-b", os.path.relpath(new_disk, f.parent), "-F", "qcow2",
                            str(f)], check=True, capture_output=True)
            done.append(f)
    except (subprocess.CalledProcessError, OSError) as e:
        for f in done:
            subprocess.run([qi, "rebase", "-u", "-f", "qcow2", "-b", os.path.relpath(old_disk, f.parent), "-F", "qcow2",
                            str(f)], capture_output=True)
        out.rename(lay.dir)
        err = e.stderr.decode(errors="replace").strip() if isinstance(e, subprocess.CalledProcessError) and e.stderr else str(e)
        ui.die(f"renaming {old} failed: {err}")
    from . import aliases
    for a, v in aliases.layer_aliases().items():
        if v == f"layer:{g.name}/{old}":
            aliases.set_layer_alias(a, f"layer:{g.name}/{new}")
    # The records: its own, the instances made on it, the layers saved or built on it.
    write_record(out / "layer.json", {"key": new})
    for d in sorted(inst.iterdir()) if inst.is_dir() else []:
        f = d / "instance.json"
        try:
            m = json.loads(f.read_text())
        except (OSError, ValueError):
            continue
        ch = {k: new for k in ("on", "layer") if m.get(k) == old}
        if ch:
            write_record(f, ch)
    for x in all_layers(layout, g.name):
        m = x.meta
        par = m.get("parent") or {}
        ch = {}
        if par.get("key") == old and par.get("kind") in ("saved", "project"):
            disk = par.get("disk")
            ch["parent"] = {**par, "key": new, **({"disk": os.path.relpath(out / lay.disk.relative_to(lay.dir), x.dir)} if disk else {})}
        if m.get("on") == old:
            ch["on"] = new
        if ch:
            write_record(x.dir / "layer.json", ch)
    return layer_at(layout, g.name, new)
