"""What can be copied between computers, seen from the computer that has it: a
unit is (kind, machine, name), one of

    image    images/<machine>/<version>/      a machine's image: its base and setup layers
    layer    layers/<machine>/<key>/          a saved, project or environment layer
    vm       instances/<machine>/<vm>/        a kept VM (stopped)
    docker   a Docker tools layer (its key) or saved container (its image id), with the images
             under it: one archive (outgoing/), made by docker_save()

Its manifest says what it is: its files (path, size, SHA-256, the parts holding data, and for a
raw disk standing on another, what it's sent as the difference from), its folders, the units it
stands on (needs: each by name and its disk's SHA-256) and its record. Both sides use this module:
the sending one to describe and read a unit, the landing one (daemon/incoming.py) to tell
whether it has a unit already, the same one.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import hashlib
import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path

from .. import config
from ..catalog import guests, layers
from .. import ui

KINDS = ("image", "layer", "vm", "docker")
FILE_KINDS = ("image", "layer", "vm")
BLOCK = 1 << 20                  # the blocks a raw disk is compared in, against the one under it
MAX_EXTENTS = 20000              # more ranges than this (a very fragmented sparse file): merged
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,80}$")

# This computer's own marks, not part of a unit: when a layer was last used here (gc), a macOS
# layer's warm states (made for this Mac's CPUs and memory), a VM's run files and logs.
LOCAL_ONLY = {"image": {"used", "setup/used"}, "layer": {"used"}, "vm": set()}
LOCAL_DIRS = {"warm", "net"}
VM_RUN_FILES = {"pid", "port", "swtpm.pid", "up", "run.json", "state.json", "memory.state", "memory.state.part"}


class CopyError(Exception):
    """A unit that can't be copied, or taken, as asked."""


def check_kind(kind: str) -> str:
    if kind not in KINDS:
        raise CopyError(f"what's copied: {', '.join(KINDS)} (not {kind!r})")
    return kind


def check_name(what: str, name: str) -> str:
    if not NAME_RE.match(name or "") or name in (".", "..", "current"):
        raise CopyError(f"bad {what} {name!r}")
    return name


def unit_dir(layout: config.Layout, kind: str, machine: str, name: str) -> Path:
    check_name("machine", machine)
    check_name("name", name)
    if kind == "image":
        return layout.images / machine / name
    if kind == "layer":
        return layout.layers / machine / name
    if kind == "vm":
        return layout.instances / machine / name
    raise CopyError(f"{kind}: not a unit of files")


def label(kind: str, machine: str, name: str) -> str:
    return {"image": f"{machine}'s image {name}", "layer": f"layer {machine}/{name}",
            "vm": f"VM {machine}/{name}", "docker": f"Docker {name} ({machine})"}.get(kind, f"{kind} {machine}/{name}")


# ---- which unit is meant ------------------------------------------------------------------------

def resolve(layout: config.Layout, kind: str, machine: str, name: str) -> str:
    """The unit's name as it is here: an image's version for "" or "current"; the others as
    given, checked to be there (and a VM stopped)."""
    check_kind(kind)
    if kind == "docker":
        return name
    try:
        g = guests.load(machine, layout)
    except ui.Fatal as e:
        raise CopyError(str(e)) from None
    if g.physical:
        raise CopyError(f"{machine} is a physical machine: it has no images or VMs")
    if kind == "image":
        usable = g.usable_versions()
        if name in ("", "current"):
            cur = g.image()
            if not cur:
                raise CopyError(f"{machine} isn't built here")
            if cur not in usable:
                raise CopyError(f"{machine}'s current version {cur.name} isn't finished (a failed or stopped build)")
            return cur.name
        if g.images_dir / name not in usable:
            raise CopyError(f"{machine} has no finished version {name} here "
                            f"(finished: {', '.join(x.name for x in usable) or 'none'})")
        return name
    if kind == "layer":
        if not layers.layer_at(layout, machine, check_name("layer", name)):
            raise CopyError(f"{machine} has no layer {name} here")
        return name
    d = unit_dir(layout, "vm", machine, name)
    vg = guests.Guest(machine, g.conf, layout, instance_name=name)
    if not vg.disk.exists():
        raise CopyError(f"{machine} has no VM {name} here")
    if vg.life != "kept":
        raise CopyError(f"{machine}/{name} is a {vg.life} VM: only kept VMs are copied")
    from .. import util
    if util.pid_alive(vg.pid_file):
        raise CopyError(f"{machine}/{name} is running: stop it first (wjtest vm down {machine}/{name})")
    if (d / "memory.state").exists():
        raise CopyError(f"{machine}/{name} is suspended: start it and shut it down first "
                        "(its memory isn't copied, and its disk is only consistent with it)")
    return name


# ---- a unit's files -----------------------------------------------------------------------------

def walk(kind: str, root: Path) -> tuple[list[Path], list[str]]:
    """The unit's files and folders, in a stable order, without this computer's own."""
    files, dirs = [], []
    skip = LOCAL_ONLY.get(kind, set())
    for p in sorted(root.rglob("*")):
        rel = p.relative_to(root)
        r = rel.as_posix()
        # Dot-files are run-time state (swtpm's tpm/.lock, made again when it starts), and
        # names the other side refuses (incoming.check_path): they stay.
        if rel.parts[0] in LOCAL_DIRS or r in skip or p.is_symlink() or any(x.startswith(".") for x in rel.parts):
            continue
        if kind == "vm" and len(rel.parts) == 1 and (r in VM_RUN_FILES or r.endswith((".log", ".sock"))):
            continue
        if p.is_dir():
            dirs.append(r)
        elif p.is_file():
            files.append(p)
    return files, dirs


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(4 << 20):
            h.update(chunk)
    return h.hexdigest()


def _sums_file(layout: config.Layout, kind: str, machine: str, name: str) -> Path:
    # An image's keep the name image push gave them.
    stem = f"{machine}-{name}" if kind == "image" else f"{kind}-{machine}-{name}"
    return layout.state / "push-sums" / f"{stem}.json"


def _stamp(p: Path) -> str:
    st = p.stat()
    return f"{st.st_size}:{st.st_mtime_ns}"


def sums(layout: config.Layout, kind: str, machine: str, name: str, paths: list[Path] | None = None,
         say=ui.log) -> dict[str, str]:
    """{path in the unit: SHA-256} of its files (or of `paths`), kept (state/push-sums/): a
    built layer never changes, and summing 50 GB takes a while."""
    root = unit_dir(layout, kind, machine, name)
    f = _sums_file(layout, kind, machine, name)
    try:
        known = json.loads(f.read_text())
    except (OSError, ValueError):
        known = {}
    if paths is None:
        paths, _ = walk(kind, root)
    out, changed = {}, False
    for p in paths:
        rel = p.relative_to(root).as_posix()
        stamp = _stamp(p)
        if known.get(rel, {}).get("stamp") != stamp:
            say(f"  summing {label(kind, machine, name)}: {rel} ({human(p.stat().st_size)})")
            known[rel] = {"stamp": stamp, "sha256": sha256(p)}
            changed = True
        out[rel] = known[rel]["sha256"]
    if changed:
        with contextlib.suppress(OSError):
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(json.dumps(known, indent=1) + "\n")
    return out


def remember_sums(layout: config.Layout, kind: str, machine: str, name: str, files: list[dict]) -> None:
    """The SHA-256s a unit arrived with, kept as its sums here (they were checked on arrival)."""
    root = unit_dir(layout, kind, machine, name)
    known = {}
    for x in files:
        p = root / x["path"]
        with contextlib.suppress(OSError):
            known[x["path"]] = {"stamp": _stamp(p), "sha256": x["sha256"]}
    with contextlib.suppress(OSError):
        f = _sums_file(layout, kind, machine, name)
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps(known, indent=1) + "\n")


def extents(path: Path, start: int = 0) -> list[list[int]]:
    """[[start, end]] of the parts of a file holding data (holes skipped where the file system
    says where they are, else all of it)."""
    size = path.stat().st_size
    out: list[list[int]] = []
    fd = os.open(path, os.O_RDONLY)
    try:
        pos = start
        while pos < size:
            try:
                data = os.lseek(fd, pos, os.SEEK_DATA)
                hole = os.lseek(fd, data, os.SEEK_HOLE)
            except OSError as e:
                if e.errno == 6:                 # ENXIO: only a hole from here on
                    break
                out.append([pos, size])
                break
            except AttributeError:               # no SEEK_DATA here (Windows)
                out.append([pos, size])
                break
            if data >= size:
                break
            out.append([data, min(hole, size)])
            pos = hole
    finally:
        os.close(fd)
    return merge(out)


def merge(ranges: list[list[int]], gap: int = 0) -> list[list[int]]:
    """Ranges joined where they touch (or are less than `gap` apart); never more than MAX_EXTENTS."""
    while True:
        out: list[list[int]] = []
        for s, e in ranges:
            if out and s - out[-1][1] <= gap:
                out[-1][1] = max(out[-1][1], e)
            else:
                out.append([s, e])
        if len(out) <= MAX_EXTENTS:
            return out
        ranges, gap = out, max(gap * 4, BLOCK)


def differing(path: Path, basis: Path) -> list[list[int]]:
    """[[start, end]] of the blocks where a file isn't the same as the one it's a clone of
    (or as long), compared BLOCK by BLOCK."""
    size, bsize = path.stat().st_size, basis.stat().st_size
    out: list[list[int]] = []
    with open(path, "rb") as a, open(basis, "rb") as b:
        off = 0
        while off < size:
            x = a.read(BLOCK)
            y = b.read(BLOCK) if off < bsize else b""
            if x != y[:len(x)] or len(y) < len(x):
                end = off + len(x)
                if out and out[-1][1] == off:
                    out[-1][1] = end
                else:
                    out.append([off, end])
            off += len(x)
            if not x:
                break
    return merge(out)


def _diff_cached(layout: config.Layout, path: Path, basis: Path, say=ui.log) -> list[list[int]]:
    f = layout.state / "push-sums" / "diffs.json"
    key = f"{path}|{basis}"
    stamp = f"{_stamp(path)}|{_stamp(basis)}"
    try:
        known = json.loads(f.read_text())
    except (OSError, ValueError):
        known = {}
    if known.get(key, {}).get("stamp") == stamp:
        return known[key]["extents"]
    say(f"  comparing {path.name} with the disk under it ({human(path.stat().st_size)})")
    ext = differing(path, basis)
    known[key] = {"stamp": stamp, "extents": ext}
    with contextlib.suppress(OSError):
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps(known) + "\n")
    return ext


# ---- what a unit stands on ----------------------------------------------------------------------

def _layer_unit(lay: layers.Layer) -> tuple[str, str]:
    """(kind, name) of the unit holding a layer."""
    if lay.kind == "base":
        return "image", lay.dir.name
    if lay.kind == "setup":
        return "image", lay.dir.parent.name
    return "layer", lay.key


def under(layout: config.Layout, kind: str, machine: str, name: str) -> layers.Layer | None:
    """The layer a layer or VM stands on (None for an image)."""
    g = guests.load(machine, layout)
    if kind == "layer":
        lay = layers.layer_at(layout, machine, name)
        return layers.parent_of(layout, g, lay) if lay else None
    if kind == "vm":
        vg = guests.Guest(machine, g.conf, layout, instance_name=name)
        return layers.start_layer(layout, vg)
    return None


def ident_files(layout: config.Layout, kind: str, machine: str, name: str) -> list[Path]:
    """The files a unit is told apart by: its disks."""
    root = unit_dir(layout, kind, machine, name)
    if kind == "image":
        base = layers.base_of(root)
        setup = layers.setup_of(root)
        return [base.disk, *([setup.disk] if setup else [])]
    if kind == "layer":
        lay = layers.layer_at(layout, machine, name)
        return [lay.disk] if lay else []
    vg = guests.Guest(machine, guests.load(machine, layout).conf, layout, instance_name=name)
    return [vg.disk]


def ident(layout: config.Layout, kind: str, machine: str, name: str, say=ui.log) -> dict[str, str]:
    """{path: SHA-256} of a unit's disks: the same name with other disks is another unit."""
    return sums(layout, kind, machine, name, [p for p in ident_files(layout, kind, machine, name) if p.exists()], say=say)


def needs(layout: config.Layout, kind: str, machine: str, name: str, say=ui.log) -> list[dict]:
    """The units a unit stands on, the nearest first: [{kind, machine, name, ident}]."""
    out: list[dict] = []
    if kind not in ("layer", "vm"):
        return out
    g = guests.load(machine, layout)
    lay = under(layout, kind, machine, name)
    seen = set()
    while lay is not None and len(out) < 64:
        k, n = _layer_unit(lay)
        if (k, n) not in seen:
            seen.add((k, n))
            out.append({"kind": k, "machine": machine, "name": n, "ident": ident(layout, k, machine, n, say)})
        if k == "image":
            break
        lay = layers.parent_of(layout, g, lay)
    if kind in ("layer", "vm") and (not out or out[-1]["kind"] != "image"):
        raise CopyError(f"{label(kind, machine, name)}: the layers under it aren't all here")
    return out


def basis_of(layout: config.Layout, kind: str, machine: str, name: str, rel: str) -> tuple[str, Path] | None:
    """For a raw disk (a macOS VM's: an APFS clone of the one under it), (how the landing side
    finds the one under it, its path here): "self:<path>" in the same unit, else a path under the
    wjtest home. None: sent whole (a qcow2 overlay holds only its own blocks)."""
    if not rel.endswith("disk.raw"):
        return None
    root = unit_dir(layout, kind, machine, name)
    if kind == "image":
        if rel == "setup/vm/disk.raw" and (root / "base.vz" / "disk.raw").is_file():
            return "self:base.vz/disk.raw", root / "base.vz" / "disk.raw"
        return None
    if rel != "vm/disk.raw":
        return None
    lay = under(layout, kind, machine, name)
    if lay is None or not lay.disk.is_file() or lay.disk.suffix != ".raw":
        return None
    return lay.disk.relative_to(layout.root).as_posix(), lay.disk


def definition_text(machine: str) -> str:
    from ..catalog import machines
    d = machines.definitions().get(machine)
    if not d:
        raise CopyError(f"unknown machine {machine}")
    return d[1].read_text()


def manifest(layout: config.Layout, kind: str, machine: str, name: str, say=ui.log) -> dict:
    """What a unit is, for the side it goes to."""
    check_kind(kind)
    if kind == "docker":
        raise CopyError("a Docker unit's manifest comes with its archive: docker_save()")
    name = resolve(layout, kind, machine, name)
    root = unit_dir(layout, kind, machine, name)
    paths, dirs = walk(kind, root)
    sha = sums(layout, kind, machine, name, paths, say=say)
    files = []
    for p in paths:
        rel = p.relative_to(root).as_posix()
        f = {"path": rel, "size": p.stat().st_size, "sha256": sha[rel]}
        b = basis_of(layout, kind, machine, name, rel)
        if b:
            f["basis"] = b[0]
            f["extents"] = _diff_cached(layout, p, b[1], say)
        else:
            f["extents"] = extents(p)
        files.append(f)
    g = guests.load(machine, layout)
    rec = root / ("image.json" if kind == "image" else "instance.json" if kind == "vm" else "layer.json")
    try:
        record = json.loads(rec.read_text())
    except (OSError, ValueError):
        record = {}
    return {"kind": kind, "machine": machine, "name": name, "files": files, "dirs": dirs,
            "needs": needs(layout, kind, machine, name, say), "ident": ident(layout, kind, machine, name, say),
            "definition": definition_text(machine), "record": record,
            "system": {"os": g.os, "arch": g.arch, "macos": g.macos}}


def read(layout: config.Layout, kind: str, machine: str, name: str, path: str, offset: int, length: int) -> bytes:
    """A piece of one of a unit's files (or of a Docker unit's archive)."""
    check_name("name", name)
    root = outgoing(layout) / name if kind == "docker" else unit_dir(layout, kind, machine, name)
    parts = path.split("/")
    if not path or ".." in parts or path.startswith("/"):
        raise CopyError(f"bad path {path!r}")
    p = root / path
    if kind == "docker" and path != "image.tar" or not p.is_file():
        raise CopyError(f"{label(kind, machine, name)} has no file {path}")
    with open(p, "rb") as f:
        f.seek(offset)
        return f.read(length)


def guest_key(layout: config.Layout, machine: str = "", version: str = "") -> dict:
    """The guest key an image trusts: this computer's own, or (an image copied here from
    another computer) the one it brought (image.json guest_key)."""
    from .. import util
    keys = util.guest_keys(layout)
    want = ""
    if machine and version:
        check_name("machine", machine), check_name("version", version)
        try:
            want = json.loads((layout.images / machine / version / "image.json").read_text()).get("guest_key", "")
        except (OSError, ValueError):
            pass
    key = keys.get(want) or util.guest_key(layout)
    return {"public": Path(str(key) + ".pub").read_text().strip(), "private": key.read_text()}


def human(n: float) -> str:
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if n < 1024 or unit == "TiB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return str(n)


# ---- Docker units --------------------------------------------------------------

def outgoing(layout: config.Layout) -> Path:
    return layout.root / "outgoing"


def docker_chain(e: str, ref: str) -> dict:
    """A tools layer (its key, or wjtest-tools:<key>) or a saved container (its image id, or
    wjtest-tweak:<id>) and what it stands on: {target, top, images: [(what to save it by, its
    id)], layers: {key: record}, tweaks: {id: record}}."""
    from ..containers import envs
    from ..providers import container as cp
    recs, tws = envs.layers(), envs.tweaks()
    ref = ref.removeprefix("wjtest-tools:")
    top = ""
    if ref in recs:
        top = recs[ref].get("image", "")
    else:
        bare = ref.removeprefix("wjtest-tweak:").removeprefix("sha256:")
        top = next((iid for iid in tws if len(bare) >= 12 and iid.removeprefix("sha256:").startswith(bare)), "")
        if not top:
            top = next((r.get("image", "") for r in recs.values()
                        if len(bare) >= 12 and (r.get("image") or "").removeprefix("sha256:").startswith(bare)), "")
    if not top or not cp.image_id(e, top):
        raise CopyError(f"no tools layer or saved container {ref} here")
    images: list[tuple[str, str]] = []
    keep_layers, keep_tweaks = {}, {}
    cur, target = top, ""
    for _ in range(32):
        k = next((x for x, r in recs.items() if r.get("image") == cur), "")
        if cur in tws:
            tw = tws[cur]
            keep_tweaks[cur] = tw
            images.append((f"wjtest-tweak:{cur.removeprefix('sha256:')[:12]}", cur))
            cur = tw.get("parent", "")
        elif k:
            r = recs[k]
            keep_layers[k] = r
            target = target or r.get("target", "")
            images.append((envs.tag(k), cur))
            cur = r.get("parent", "")
        else:
            break
    # What the chain was built on: the setup image of the time (by its id: it arrives untagged).
    if cur and cp.image_id(e, cur):
        images.append((cur, cur))
    target = target or envs.target_of(e, top)
    if not target:
        raise CopyError(f"{ref} doesn't stand on a wjtest Docker target's setup")
    return {"target": target, "top": top, "images": images, "layers": keep_layers, "tweaks": keep_tweaks}


def docker_save(layout: config.Layout, ref: str, say=ui.log) -> dict:
    """A Docker unit's archive (outgoing/<name>/image.tar) and its manifest. Made once: the same
    chain asked again has it already."""
    from .. import util
    e = util.need_engine()
    ch = docker_chain(e, ref)
    name = "d-" + hashlib.sha256(" ".join(i for _, i in ch["images"]).encode()).hexdigest()[:16]
    d = outgoing(layout) / name
    tar = d / "image.tar"
    clean_outgoing(layout)
    if not (d / "done").is_file():
        shutil.rmtree(d, ignore_errors=True)
        d.mkdir(parents=True)
        say(f"  saving {len(ch['images'])} Docker image(s) to send")
        podman = Path(e).name.startswith("podman")
        cmd = [e, "save", *(["-m"] if podman else []), "-o", str(tar), *[by for by, _ in ch["images"]]]
        r = subprocess.run(cmd, capture_output=True, text=True)
        if r.returncode != 0:
            shutil.rmtree(d, ignore_errors=True)
            raise CopyError(f"docker save failed: {r.stderr.strip()[-500:]}")
        (d / "done").write_text(dt.datetime.now().isoformat(timespec="seconds") + "\n")
    arch = subprocess.run([e, "image", "inspect", "-f", "{{.Architecture}}", ch["top"]],
                          capture_output=True, text=True).stdout.strip()
    sha = sums_of_file(d, tar, say)
    return {"kind": "docker", "machine": ch["target"], "name": name, "ref": ref, "top": ch["top"],
            "files": [{"path": "image.tar", "size": tar.stat().st_size, "sha256": sha, "extents": [[0, tar.stat().st_size]]}],
            "dirs": [], "needs": [], "ident": {"top": ch["top"]}, "images": ch["images"],
            "layers": ch["layers"], "tweaks": ch["tweaks"], "system": {"arch": arch}}


def sums_of_file(d: Path, p: Path, say=ui.log) -> str:
    f = d / "sha256"
    stamp = _stamp(p)
    with contextlib.suppress(OSError, ValueError):
        known = json.loads(f.read_text())
        if known.get("stamp") == stamp:
            return known["sha256"]
    say(f"  summing {p.name} ({human(p.stat().st_size)})")
    sha = sha256(p)
    with contextlib.suppress(OSError):
        f.write_text(json.dumps({"stamp": stamp, "sha256": sha}) + "\n")
    return sha


def drop_outgoing(layout: config.Layout, name: str) -> bool:
    d = outgoing(layout) / check_name("name", name)
    if not d.exists():
        return False
    shutil.rmtree(d, ignore_errors=True)
    return True


def clean_outgoing(layout: config.Layout, days: float = 2) -> None:
    """Archives made for copies that never came back for them."""
    root = outgoing(layout)
    if not root.is_dir():
        return
    for d in root.iterdir():
        with contextlib.suppress(OSError):
            if time.time() - d.stat().st_mtime > days * 86400:
                shutil.rmtree(d, ignore_errors=True)
