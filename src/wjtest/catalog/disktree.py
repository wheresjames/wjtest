"""A machine's disks as a tree: what each image version was built from,
its base and setup layers, the project layers on them and the instances on those, with the
space each takes. The edges come from the qcow2 files themselves (each one's backing file),
so the tree shows what really depends on what, older image versions included.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import struct
from pathlib import Path

from .. import config
from . import layers
from .guests import Guest

QCOW2_MAGIC = b"QFI\xfb"


def backing(disk: Path) -> Path | None:
    """The backing file named in a qcow2 header (resolved), without running qemu-img."""
    try:
        with open(disk, "rb") as f:
            head = f.read(20)
            if len(head) < 20 or head[:4] != QCOW2_MAGIC:
                return None
            offset, size = struct.unpack(">QI", head[8:20])
            if not offset or not size or size > 4096:
                return None
            f.seek(offset)
            name = f.read(size).decode(errors="replace")
    except OSError:
        return None
    p = Path(name)
    return Path(os.path.normpath(p if p.is_absolute() else disk.parent / p))


def allocated(path: Path) -> int:
    """Bytes a file takes on disk (sparse and qcow2 files take less than their size)."""
    try:
        return path.stat().st_blocks * 512
    except OSError:
        return 0


# ---- an APFS clone's own bytes (a macOS VM's layers) ---------------------------------------------
# A clone shares its parent's blocks until either writes, yet its st_blocks counts them all: each
# layer would look as big as the whole disk. Its own bytes are those of its data the parent's
# doesn't cover: where each file's data lies on the device (fcntl F_LOG2PHYS_EXT, over the file's
# data ranges, SEEK_DATA/SEEK_HOLE), compared.

F_LOG2PHYS_EXT = 65                                  # <sys/fcntl.h>; struct log2phys, pack(4)
_L2P = struct.Struct("=Iqq")                         # l2p_flags, l2p_contigbytes, l2p_devoffset
_own_cache: dict[tuple, int | None] = {}


def extents(path: Path) -> list[tuple[int, int]]:
    """macOS: where a file's data lies on its device, as sorted, merged [start, end) runs."""
    import fcntl
    runs: list[tuple[int, int]] = []
    fd = os.open(path, os.O_RDONLY)
    try:
        size, off = os.fstat(fd).st_size, 0
        while off < size:
            try:
                data = os.lseek(fd, off, os.SEEK_DATA)
            except OSError:                          # ENXIO: no data past here
                break
            hole = os.lseek(fd, data, os.SEEK_HOLE)
            pos = data
            while pos < hole:
                _, n, phys = _L2P.unpack(fcntl.fcntl(fd, F_LOG2PHYS_EXT, _L2P.pack(0, hole - pos, pos)))
                if n <= 0:
                    break
                runs.append((phys, phys + n))
                pos += n
            off = max(hole, pos)
    finally:
        os.close(fd)
    return merge_runs(runs)


def runs_not_in(mine: list[tuple[int, int]], theirs: list[tuple[int, int]]) -> int:
    """Bytes of mine's runs that theirs' don't cover (both sorted and merged)."""
    total, j = 0, 0
    for a, b in mine:
        total += b - a
        while j < len(theirs) and theirs[j][1] <= a:
            j += 1
        k = j
        while k < len(theirs) and theirs[k][0] < b:
            total -= min(b, theirs[k][1]) - max(a, theirs[k][0])
            k += 1
    return total


def clone_own_bytes(disk: Path, parent: Path) -> int | None:
    """macOS: the bytes an APFS clone (disk) holds that the disk it was cloned from (parent)
    doesn't: what the layer adds. None elsewhere, or when it can't be read. Kept while
    neither file changes (frozen layers don't)."""
    import sys
    if sys.platform != "darwin":
        return None
    try:
        a, b = disk.stat(), parent.stat()
    except OSError:
        return None
    key = (str(disk), a.st_mtime_ns, a.st_size, str(parent), b.st_mtime_ns, b.st_size)
    if key not in _own_cache:
        try:
            _own_cache[key] = runs_not_in(extents(disk), extents(parent))
        except OSError:
            _own_cache[key] = None
    return _own_cache[key]


def merge_runs(runs: list[tuple[int, int]]) -> list[tuple[int, int]]:
    out: list[tuple[int, int]] = []
    for a, b in sorted(runs):
        if out and a <= out[-1][1]:
            out[-1] = (out[-1][0], max(out[-1][1], b))
        else:
            out.append((a, b))
    return out


_extent_cache: dict[tuple, list[tuple[int, int]]] = {}
BIG = 64 << 20                     # smaller files: their blocks as they are (no clones worth finding)


def apfs_usage(dirs: list[Path]) -> list[int]:
    """macOS: the bytes each folder takes on disk with each block counted once, in the first
    folder (in this order) that has it: an APFS clone's shared blocks aren't counted again in
    another layer, nor in the next folder (du counts them in every clone). A big file's blocks
    by where its data lies (extents); a small one's as stat says. Kept per file while it doesn't
    change."""
    covered: list[tuple[int, int]] = []
    out = []
    for d in dirs:
        runs: list[tuple[int, int]] = []
        small = 0
        for root, _dirs, files in os.walk(d):
            for name in files:
                f = Path(root, name)
                try:
                    st = f.lstat()
                except OSError:
                    continue
                if not f.is_file() or f.is_symlink():
                    continue
                if st.st_size < BIG:
                    small += st.st_blocks * 512
                    continue
                key = (str(f), st.st_mtime_ns, st.st_size, st.st_ino)
                if key not in _extent_cache:
                    try:
                        _extent_cache[key] = extents(f)
                    except OSError:
                        _extent_cache[key] = []
                        small += st.st_blocks * 512
                runs += _extent_cache[key]
        runs = merge_runs(runs)
        out.append(small + runs_not_in(runs, covered))
        covered = merge_runs(covered + runs)
    return out


def dir_bytes(d: Path) -> int:
    """Bytes a directory's files take on disk (a macOS VM's: disk.raw, aux.img, ...)."""
    return sum(allocated(f) for f in d.rglob("*") if f.is_file() and not f.is_symlink())


def _key(p: Path) -> str:
    return os.path.normpath(os.path.realpath(p))


# A file's format by its first bytes (an extension can mislead: Ubuntu's cloud image is a
# .img that holds a qcow2), then by its extension; "" when neither says.
_MAGIC = [(0, b"QFI\xfb", "qcow2"), (0, b"KDMV", "vmdk"), (0, b"vhdxfile", "vhdx"), (0, b"\xfd7zXZ\x00", "xz"),
          (0, b"\x1f\x8b", "gz"), (0, b"\x28\xb5\x2f\xfd", "zst"), (0, b"BZh", "bz2"), (0x8001, b"CD001", "iso")]
_EXT = {".qcow2": "qcow2", ".img": "img", ".ipsw": "ipsw", ".raw": "raw", ".vmdk": "vmdk", ".vhd": "vhd", ".vhdx": "vhdx",
        ".iso": "iso", ".xz": "xz", ".gz": "gz", ".zst": "zst", ".bz2": "bz2", ".tar": "tar"}


def file_format(f: Path) -> str:
    with contextlib.suppress(OSError), open(f, "rb") as fh:
        head = fh.read(0x8001 + 5)
        for off, magic, name in _MAGIC:
            if head[off:off + len(magic)] == magic:
                return name
    return _EXT.get(f.suffix.lower(), "")


def source_files(g: Guest, image: Path, meta: dict, downloads: Path) -> dict:
    """What an image version was built from: the files `vm create` recorded, else (a build that
    failed before recording anything) the download its definition names, else where it was
    imported from."""
    files = meta.get("sources")
    failed = not meta and (image / "base.failed.qcow2").exists()
    if files is None and failed and not g.windows:
        name = os.path.basename(g["GUEST_IMAGE_URL"].split("?", 1)[0]) if g["GUEST_IMAGE_URL"] else ""
        if not name and g["GUEST_IMAGE_PATTERN"] and downloads.is_dir():
            # The newest download matching the definition's pattern.
            found = sorted((f for f in downloads.iterdir() if re.fullmatch(g["GUEST_IMAGE_PATTERN"], f.name)),
                           key=lambda f: f.stat().st_mtime)
            name = found[-1].name if found else ""
        files = [{"file": name, "url": g["GUEST_IMAGE_URL"] or g["GUEST_IMAGE_INDEX"]}] if name else []
    out = []
    for s in files or []:
        f = downloads / s["file"] if not os.path.isabs(s["file"]) else Path(s["file"])
        # Downloaded again since (the same name, another size): the file there isn't this one.
        replaced = f.is_file() and bool(s.get("size")) and f.stat().st_size != s["size"]
        here = f.is_file() and not replaced
        out.append({"file": f.name, "url": s.get("url", ""), "kind": s.get("kind", ""),
                    "format": file_format(f) if here else _EXT.get(f.suffix.lower(), ""),
                    "present": here, "bytes": allocated(f) if here else s.get("bytes") or s.get("size", 0),
                    **({"replaced": True} if replaced else {}),
                    **{k: s[k] for k in ("size", "sha256", "downloaded") if k in s}})
    src = meta.get("source", "")
    # No record at all: a build that stopped before it wrote one.
    return {"files": out, "imported": src if src and src != "wjtest vm create" else "",
            **({"unfinished": True} if not meta and not out else {})}


def iso_of(g: Guest, version: str, downloads: Path) -> Path | None:
    """The installer ISO an image version was built from (its source row), if it's still there."""
    v = g.images_dir / version
    if not version or "/" in version or version.startswith(".") or not v.is_dir():
        return None
    meta = g.image_meta(v)
    for s in meta.get("sources") or []:
        f = downloads / s["file"] if not os.path.isabs(s["file"]) else Path(s["file"])
        if f.suffix.lower() == ".iso" and f.is_file():
            return f
    cd = meta.get("cdrom")
    return Path(cd) if cd and Path(cd).is_file() else None


def sha256_file(f: Path) -> str:
    import hashlib
    h = hashlib.sha256()
    with open(f, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def record_source(f: Path, url: str = "", kind: str = "") -> dict:
    """An entry of image.json's "sources", for `vm create`: the file, where it came from, and
    what it was (its size and SHA-256, so a copy can be told apart from it later)."""
    import datetime as dt
    entry = {"file": f.name if f.parent.name == "downloads" else str(f), "url": url, "kind": kind,
             "bytes": allocated(f)}
    try:
        st = f.stat()
        entry.update(size=st.st_size, downloaded=dt.datetime.fromtimestamp(st.st_mtime).isoformat(timespec="seconds"),
                     sha256=sha256_file(f))
    except OSError:
        pass
    return entry


def tree(g: Guest, layout: config.Layout) -> list[dict]:
    """The machine's disks as nodes {id, parent, kind, bytes, ...}, parents before children.
    Kinds: source (one per image version, no disk of its own), base, setup, project, saved,
    instance. Frozen disks carry the `spec` an instance names to start on them."""
    nodes: list[dict] = []
    by_disk: dict[str, dict] = {}
    current = g.image()

    def settings(meta: dict) -> dict:
        """A frozen disk's own settings (layers.SETTINGS): its label, its VMs' network."""
        return {k: meta[k] for k in layers.SETTINGS if k in meta}

    def is_current(v: Path) -> bool:
        return current is not None and v.resolve() == current

    def add(node: dict, disk: Path | None) -> dict:
        node.setdefault("bytes", allocated(disk) if disk else 0)
        if disk:
            node["id"] = _key(disk)
            node["path"] = str(disk)
            # A qcow2 names its backing file; an APFS clone (a macOS VM's) names nothing, and
            # its parent comes from what it was cloned from (clone_of).
            b = backing(disk) or node.pop("clone_of", None)
            node["backing"] = _key(b) if b else None
            by_disk[node["id"]] = node
        else:
            node.setdefault("id", f"{node['kind']}:{node.get('instance') or node.get('version')}")
        nodes.append(node)
        return node

    versions = sorted((v for v in g.images_dir.iterdir() if v.is_dir() and not v.is_symlink()),
                      key=lambda v: (is_current(v), layers.version_key(v)), reverse=True) \
        if g.images_dir.is_dir() else []
    # Versions made by `vm setup` share an earlier one's base disk (a hard link): the base is
    # one disk, shown once, under the version it was installed for (its owner), with each
    # sharing version's setup layer on it.
    def ino(v: Path):
        with contextlib.suppress(OSError):
            st = layers.base_of(v).disk.stat()
            return st.st_dev, st.st_ino
        return None
    owner: dict = {}
    for v in sorted(versions, key=lambda v: (bool(g.image_meta(v).get("base_from")), layers.version_key(v))):
        if ino(v):
            owner.setdefault(ino(v), v)
    bases: dict[str, dict] = {}
    aliases: list[tuple[Path, Path, Path]] = []       # (its base disk, the version, the base's owner)
    for v in versions:
        meta = g.image_meta(v)
        setup = layers.setup_of(v)
        own = owner.get(ino(v)) if ino(v) else None
        if own is not None and own != v:
            aliases.append((layers.base_of(v).disk, v, own))
            if setup:
                add({"kind": "setup", "version": v.name, "current": is_current(v), "built": setup.meta.get("built"),
                     # A macOS setup layer: an APFS clone of the version's base.vz (no backing file).
                     **({"clone_of": layers.base_of(v).disk} if setup.disk.name == "disk.raw" else {}),
                     "spec": setup.spec, **settings(setup.meta)}, setup.disk)
            continue
        src = {"id": f"source:{v.name}", "parent": None, "kind": "source", "version": v.name,
               **source_files(g, v, meta, layout.downloads)}
        src["bytes"] = sum(f["bytes"] for f in src["files"] if f["present"])
        nodes.append(src)
        # QEMU's base.qcow2, or a macOS image's VM directory (base.vz/disk.raw, layers.base_of).
        base = layers.base_of(v).disk
        failed = v / "base.failed.qcow2"
        disk = base if base.exists() else failed if failed.exists() else None
        vz = base.parent if base.parent != v else None
        bases[v.name] = add({"parent": src["id"], "kind": "base", "version": v.name, "current": is_current(v),
             "versions": [v.name],
             "created": meta.get("created"), "expires": meta.get("expires"),
             "layout": "layered" if setup else "flat", "failed": disk == failed or (v / "setup.failed").exists(),
             # A plain machine's (a disk as it is, nothing of wjtest's in it), booting its ISO when kept.
             "plain": bool(meta.get("plain")), "live": bool(meta.get("cdrom")),
             "by_hand": meta.get("installed") == "by hand",
             "incomplete": base.exists() and not (v / "image.json").exists(), "missing": disk is None,
             "id": f"base:{v.name}", **({"spec": f"base@{v.name}"} if disk == base else {}), **settings(meta),
             # A macOS VM is its directory (disk.raw, aux.img, ...): all of it counts.
             **({"bytes": dir_bytes(vz)} if vz and disk == base else {})}, disk)
        if setup:
            add({"kind": "setup", "version": v.name, "current": is_current(v), "built": setup.meta.get("built"),
                     # A macOS setup layer: an APFS clone of the version's base.vz (no backing file).
                     **({"clone_of": layers.base_of(v).disk} if setup.disk.name == "disk.raw" else {}),
                 "spec": setup.spec, **settings(setup.meta)}, setup.disk)
    for path, v, own in aliases:
        node = bases.get(own.name)
        if node:
            by_disk[_key(path)] = node              # the sharing versions' setups hang off it
            node["versions"].insert(0, v.name)        # not path.parent: a macOS base is <version>/base.vz/disk.raw
            node["current"] = node["current"] or is_current(v)
    def clone_parent(m: dict) -> Path | None:
        """The disk a macOS layer was cloned from, by its layer.json (image, parent)."""
        par = m.get("parent") or {}
        if par.get("kind") == "base" and m.get("image"):
            return layers.base_of(g.images_dir / m["image"]).disk
        if par.get("kind") == "setup" and m.get("image"):
            # The image's setup (its key is "setup", not a layer's): an environment's layer, a
            # project's, a saved one, on it.
            setup = layers.setup_of(g.images_dir / m["image"])
            return setup.disk if setup else None
        if par.get("key"):
            with contextlib.suppress(Exception):
                return layers.layer_at(layout, g.name, par["key"]).disk
        return None

    for x in layers.all_layers(layout, g.name):
        m = x.meta
        add({"kind": x.kind, **({"clone_of": clone_parent(m)} if x.disk.name == "disk.raw" else {}), "key": x.key, "spec": x.spec, "project": m.get("project"), "tools": m.get("tools"), "image": x.image,
             "built": m.get("built"),
             **{k: m[k] for k in ("owner", "note", "expires", "consistency", "saved_from") if m.get(k)}, **settings(m)}, x.disk)
    inst = layout.instances / g.name
    for d in sorted(inst.iterdir()) if inst.is_dir() else []:
        if d.is_dir():
            try:
                im = json.loads((d / "instance.json").read_text())
            except (OSError, ValueError):
                im = {}
            add({"kind": "instance", "instance": d.name,
                 "life": im.get("life") or ("kept" if d.name == "default" else "temporary"),
                 **({"owner": im["owner"]} if im.get("owner") else {})},
                # After a live checkpoint, until it stops, the instance writes to another file.
                # A macOS instance's disk is in its VM directory (an APFS clone: providers/vz.py).
                next((f for f in (d / im.get("active", "disk.qcow2"), d / "disk.qcow2", d / "vm" / "disk.raw")
                      if f.exists()), None))

    # Edges from the backing files; a disk whose backing file is gone hangs off the machine.
    # An instance without a disk yet gets one on the current image's top layer when it starts.
    top = _key(layers.top_of(current).disk) if current else None
    for n in nodes:
        if n["kind"] in ("source", "base"):
            continue
        b = n.get("backing")
        # No disk yet, or a macOS instance's clone (no backing file): on its layer.
        clone = n["kind"] == "instance" and n.get("path", "").endswith("/vm/disk.raw")
        if n["kind"] == "instance" and ("path" not in n or clone):
            n["empty"] = not clone
            b = top
            try:
                on = json.loads((layout.instances / g.name / n["instance"] / "instance.json").read_text()).get("on")
            except (OSError, ValueError):
                on = None
            lay = layers.resolve(layout, g, on) if on else None
            if lay:
                b = _key(lay.disk)
        n["parent"] = by_disk[b]["id"] if b in by_disk else None
        if b and b not in by_disk:
            n["broken"] = b
    # Parents first (instances on project layers come after those layers).
    ids = {n["id"] for n in nodes}
    order: list[dict] = []
    seen: set[str] = set()

    def visit(n: dict) -> None:
        if n["id"] in seen:
            return
        p = n.get("parent")
        if p in ids and p not in seen:
            visit(next(m for m in nodes if m["id"] == p))
        seen.add(n["id"])
        order.append(n)
    for n in nodes:
        visit(n)
    # A macOS layer or instance (an APFS clone of its parent's disk.raw): its own bytes, not the
    # whole disk's. The base keeps all of its own.
    paths = {n["id"]: n.get("path") for n in order}
    for n in order:
        par = paths.get(n.get("parent"))
        if n["kind"] != "base" and n.get("path", "").endswith("disk.raw") and par and par.endswith("disk.raw"):
            own = clone_own_bytes(Path(n["path"]), Path(par))
            if own is not None:
                n["bytes"] = own
    for n in order:
        n.pop("backing", None)
    return order


def chain_names(g: Guest, layout: config.Layout, disk: Path) -> list[dict]:
    """What a disk stands on, top first, by name: [{kind, name}] for the project or saved
    layer, the setup layer and the base under it (the base by the version it was installed
    for: a version built with `vm setup` shares an earlier one's). Not the disk itself."""
    out = []
    images, lays = (layout.images / g.name).resolve(), (layout.layers / g.name).resolve()
    for f in layers.chain(disk)[1:]:
        f = f.resolve()
        if f.parent.parent == lays:
            lay = layers.layer_at(layout, g.name, f.parent.name)
            out.append({"kind": lay.kind if lay else "layer", "name": f.parent.name})
        elif f.name == "disk.qcow2" and f.parent.name == "setup" and f.parent.parent.parent == images:
            out.append({"kind": "setup", "name": f.parent.parent.name})
        elif f.name == "base.qcow2" and f.parent.parent == images:
            meta = g.image_meta(f.parent)
            out.append({"kind": "base", "name": meta.get("base_from") or f.parent.name})
        else:
            out.append({"kind": "disk", "name": f.name})
    return out
