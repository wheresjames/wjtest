"""What another computer copies here: a machine's image version (its base and
setup layers and their records; `wjtest image push` began it), a
layer, a kept VM or a Docker unit arrives in pieces, is checked, and is put in place beside
this computer's own.

    incoming/<machine>/<version>/manifest.json   an image: what is coming (files, sizes, SHA-256s)
    incoming/<machine>/<version>/files/...        its files as they arrive
    incoming/.<kind>/<machine>/<name>/...         a layer's, a VM's, a Docker unit's

A unit that's here under the same name counts only when its disks' SHA-256s are the same
(copyunits.ident): two computers building the same day both have an image 20261126.
A raw disk (a macOS VM's) may come as what differs from the disk under it (its basis): it
starts as a clone of that one, and the pieces that differ are written into it.

A piece is sent at an offset into its file, so a push that stopped carries on where it
stopped. Pieces may skip ahead (a hole in a sparse file: the gap stays a hole). At the end
every file is checked against its SHA-256, then the version moves into images/<machine>/
in one rename. A push needs an admin of the node. Nothing here decides who may: server.py does.

The image's setup layer trusts the sender's guest SSH key, so the key comes too. The node
takes it as its own when it has no key, or when its own key is trusted by no image here yet;
when asked (replace_key), replacing its own (which locks the node out of its own images);
otherwise it's kept beside the node's own (util.guest_keys), and the image's record says which
it trusts (image.json guest_key), so its VMs are offered that one first.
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
import tomllib
import zlib
from pathlib import Path

from .. import config
from ..sharing import copyunits
from ..catalog import guests, layers, machines
from .. import ui, util

VERSION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
PART_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9._+-]{0,127}$")
MAX_PIECE = 96 * 1024 * 1024      # one piece's body as sent (compressed or not)
MAX_FILES = 2000
SPARE = 1 << 30                   # free space left over after a push


class PushError(Exception):
    """A push the node won't take (409 to the client)."""


def staging(layout: config.Layout, machine: str, version: str, kind: str = "image") -> Path:
    if kind == "image":
        return layout.root / "incoming" / machine / version
    return layout.root / "incoming" / f".{kind}" / machine / version


def check_names(machine: str, version: str, kind: str = "image") -> None:
    if kind not in copyunits.KINDS:
        raise PushError(f"what's copied: {', '.join(copyunits.KINDS)}")
    if kind == "docker":
        if not copyunits.NAME_RE.match(machine) or not copyunits.NAME_RE.match(version):
            raise PushError(f"bad Docker target or unit {machine!r} {version!r}")
        return
    if not machines.NAME_RE.match(machine):
        raise PushError(f"bad machine name {machine!r}")
    if not VERSION_RE.match(version) or version == "current":
        raise PushError(f"bad {'image version' if kind == 'image' else kind + ' name'} {version!r}")


def check_path(path: str) -> str:
    """A file's path inside the version: relative, plain names, no '..'."""
    parts = path.split("/")
    if not path or len(parts) > 4 or not all(PART_RE.match(p) and p not in (".", "..") for p in parts):
        raise PushError(f"bad file path {path!r}")
    return path


def _key_text(path: Path) -> str:
    try:
        return path.read_text().strip()
    except OSError:
        return ""


def key_state(layout: config.Layout, key_pub: str) -> tuple[str, list[str]]:
    """same | none (the node has no key) | free (its key, but no image here that would
    trust it) | known (one kept beside its own, from an image copied before) | differs; and for
    differs, the machines with images that trust the node's own."""
    have = _key_text(Path(str(layout.guest_key) + ".pub"))
    if not have or not layout.guest_key.exists():
        return "none", []
    if have.split()[:2] == key_pub.strip().split()[:2]:
        return "same", []
    if util.key_id(key_pub) in util.guest_keys(layout):
        return "known", []
    built = sorted(m.name for m in layout.images.iterdir()
                   if m.is_dir() and any(guests.has_base(v) for v in layers.versions(m))) if layout.images.is_dir() else []
    return ("differs", built) if built else ("free", [])


def _definition(machine: str, text: str) -> tuple[dict, dict[str, str]]:
    try:
        defn = tomllib.loads(text)
    except tomllib.TOMLDecodeError as e:
        raise PushError(f"{machine}'s definition as sent doesn't read: {e}") from None
    if defn.get("kind") == "ssh":
        raise PushError(f"{machine} is a physical machine: it has no images")
    try:
        return defn, machines.settings(machine, defn)
    except ui.Fatal as e:
        raise PushError(f"{machine} can't be defined here: {e} (its blueprint must be on this node too: "
                        "wjtest blueprint list)") from None


def _same_machine(machine: str, sent: tuple[dict, dict], here: tuple[dict, dict]) -> None:
    """The node's own definition of the machine must describe the same system as the sent one:
    the image is put in place under the node's definition."""
    (sd, ss), (hd, hs) = sent, here
    for what, a, b in (("blueprint", sd.get("from"), hd.get("from")),
                       ("system", ss.get("GUEST_OS"), hs.get("GUEST_OS")),
                       ("CPU", ss.get("GUEST_ARCH") or "x86_64", hs.get("GUEST_ARCH") or "x86_64")):
        if (a or "") != (b or ""):
            raise PushError(f"{machine} here is another machine (its {what}: {b or 'none'} here, {a or 'none'} sent): "
                            "push it under another name, or remove this one first")


def have_unit(layout: config.Layout, kind: str, machine: str, name: str, ident: dict | None) -> dict:
    """Whether a unit is here: {exists, same} (same: None when there's nothing to compare with)."""
    if kind == "docker":
        from .. import util
        from ..providers import container as cp
        e = util.engine()
        top = str((ident or {}).get("top") or "")
        return {"exists": bool(e and top and cp.image_id(e, top)), "same": True}
    d = copyunits.unit_dir(layout, kind, machine, name)
    there = d.exists() if kind != "image" else guests.has_base(d)
    if not there:
        return {"exists": False, "same": None}
    if not ident:
        return {"exists": True, "same": None}
    try:
        mine = copyunits.ident(layout, kind, machine, name)
    except (ui.Fatal, OSError, copyunits.CopyError):
        return {"exists": True, "same": False}
    return {"exists": True, "same": all(mine.get(p) == s for p, s in ident.items())}


def _other(kind: str, machine: str, name: str) -> str:
    return (f"{copyunits.label(kind, machine, name)} here isn't the one sent (its disks differ: made on "
            "each computer, under the same name)")


def probe(layout: config.Layout, kind: str, machine: str, name: str, body: dict) -> dict:
    check_names(machine, name, kind)
    return have_unit(layout, kind, machine, name, body.get("ident"))


def begin(layout: config.Layout, machine: str, version: str, body: dict, kind: str = "image") -> dict:
    """{definition (the machine's TOML), files: [{path, size, sha256, extents?, basis?}], dirs,
    ident, needs, key_pub, replace_key}: what this computer already has of it, for the sender to
    carry on from: {exists, current} when the unit is here already, else {have: {path: bytes}}."""
    check_names(machine, version, kind)
    if body.get("probe"):
        return probe(layout, kind, machine, version, body)
    files = body.get("files") or []
    if not isinstance(files, list) or not files or len(files) > MAX_FILES:
        raise PushError("no files")
    want = []
    for f in files:
        try:
            want.append({"path": check_path(str(f["path"])), "size": int(f["size"]), "sha256": str(f["sha256"])})
            if f.get("basis"):
                want[-1]["basis"] = _check_basis(str(f["basis"]))
        except (KeyError, TypeError, ValueError):
            raise PushError("files: [{path, size, sha256}]") from None
        if want[-1]["size"] < 0 or not re.fullmatch(r"[0-9a-f]{64}", want[-1]["sha256"]):
            raise PushError(f"{want[-1]['path']}: bad size or SHA-256")
    dirs = [check_path(str(x)) for x in body.get("dirs") or []]
    paths = [f["path"] for f in want]
    if len(set(paths)) != len(paths):
        raise PushError("a file is listed twice")
    if kind == "image" and (not any(p in ("base.qcow2", "base.vz/disk.raw") for p in paths) or "image.json" not in paths):
        raise PushError("an image version has a base disk and an image.json")
    if kind == "docker" and paths != ["image.tar"]:
        raise PushError("a Docker unit is one archive, image.tar")

    if kind == "docker":
        _docker_target(machine)
    else:
        sent = _definition(machine, str(body.get("definition") or ""))
        defs = machines.definitions()
        if machine in defs:
            _same_machine(machine, sent, (defs[machine][0], machines.settings(machine, defs[machine][0])))
        elif kind != "image":
            raise PushError(f"{machine} isn't a machine here: copy its image first")
        _system_fits(sent[1], body.get("system") or {})

    ident = body.get("ident") if isinstance(body.get("ident"), dict) else None
    there = have_unit(layout, kind, machine, version, ident)
    if there["exists"]:
        if kind == "vm":
            raise PushError(f"{machine} has a VM {version} here already: copy it under another name (--as)")
        if there["same"] is False:
            raise PushError(_other(kind, machine, version))
        if kind == "image":
            images = layout.images / machine
            cur = images / "current"
            return {"exists": True, "current": cur.exists() and cur.resolve() == (images / version).resolve()}
        return {"exists": True}
    for n in body.get("needs") or []:
        h = have_unit(layout, str(n.get("kind")), machine, str(n.get("name")), n.get("ident"))
        if not h["exists"]:
            raise PushError(f"{copyunits.label(str(n.get('kind')), machine, str(n.get('name')))} isn't here: it goes first")
        if h["same"] is False:
            raise PushError(_other(str(n.get("kind")), machine, str(n.get("name"))))

    if kind != "image":
        return _staged(layout, kind, machine, version, want, dirs, body)

    if not str(body.get("key_pub") or "").startswith("ssh-"):
        raise PushError("key_pub: the image's guest key (public part)")
    # Another key than the node's own, which its images trust: kept beside it at the end.
    state, _ = key_state(layout, str(body["key_pub"]))
    return {**_staged(layout, "image", machine, version, want, dirs, body), "key": state}


def _staged(layout: config.Layout, kind: str, machine: str, name: str, want: list[dict], dirs: list[str], body: dict) -> dict:
    """The unit's staging folder (kept when it's for the same files: a copy carrying on), and
    how much of each file is here."""
    st = staging(layout, machine, name, kind)
    extra = {k: body[k] for k in ("ident", "needs", "record", "images", "layers", "tweaks", "ref", "top", "system", "from")
             if k in body}
    manifest = {"files": want, "dirs": dirs, "started": dt.datetime.now().isoformat(timespec="seconds"), "upto": {}, **extra}
    old = _manifest(st)
    if old is None or old.get("files") != want:
        if st.exists():
            shutil.rmtree(st)
        (st / "files").mkdir(parents=True)
        _write_manifest(st, manifest)
        old = manifest
    have = {f["path"]: (int(old.get("upto", {}).get(f["path"], 0)) if f.get("basis") else _size(st / "files" / f["path"]))
            for f in want}
    need = sum(f["size"] - have[f["path"]] for f in want if not f.get("basis"))
    need += sum(f["size"] for f in want if f.get("basis") and not (st / "files" / f["path"]).exists()) // 8
    free = shutil.disk_usage(st).free
    if need + SPARE > free:
        where = "the node" if kind == "image" else "this computer"
        raise PushError(f"not enough space on {where}: it needs {_gb(need)} more, {_gb(free)} is free")
    return {"exists": False, "have": have}


def _check_basis(b: str) -> str:
    """A raw disk's basis: self:<path in the unit>, or a disk under images/ or layers/ here."""
    if b.startswith("self:"):
        check_path(b[5:])
        return b
    parts = b.split("/")
    if parts[0] not in ("images", "layers") or not all(PART_RE.match(x) and x not in (".", "..") for x in parts) \
            or not b.endswith("disk.raw") or len(parts) > 6:
        raise PushError(f"bad basis {b!r}")
    return b


def _basis_path(layout: config.Layout, st: Path, b: str) -> Path:
    p = st / "files" / b[5:] if b.startswith("self:") else layout.root / b
    if not p.is_file():
        raise PushError(f"{b} isn't here: the disk it's the difference from goes first")
    return p


def _system_fits(sent: dict, system: dict) -> None:
    """A macOS VM lands on a Mac with Apple silicon only."""
    from ..host import hostos
    if (system.get("macos") or sent.get("GUEST_OS") == "macos") and not (hostos.MACOS and hostos.host_arch() in ("arm64", "aarch64")):
        raise PushError("macOS VMs run on Macs with Apple silicon only")


def _docker_target(target: str) -> str:
    from .. import util
    from ..providers import container as cp
    if target not in cp.TARGETS:
        raise PushError(f"no Docker target {target} here (its blueprint isn't here)")
    e = util.engine()
    if not e:
        raise PushError("Docker isn't set up here")
    return e


def _gb(n: int) -> str:
    return f"{n / (1 << 30):.1f} GiB"


def _size(p: Path) -> int:
    try:
        return p.stat().st_size
    except OSError:
        return 0


def _manifest(st: Path) -> dict | None:
    try:
        return json.loads((st / "manifest.json").read_text())
    except (OSError, ValueError):
        return None


def _write_manifest(st: Path, m: dict) -> None:
    tmp = st / "manifest.json.tmp"
    tmp.write_text(json.dumps(m, indent=1) + "\n")
    tmp.replace(st / "manifest.json")


def _entry(layout: config.Layout, machine: str, version: str, path: str, kind: str = "image") -> tuple[Path, dict]:
    check_names(machine, version, kind)
    check_path(path)
    st = staging(layout, machine, version, kind)
    m = _manifest(st)
    if m is None:
        raise PushError(f"no copy of {copyunits.label(kind, machine, version)} under way here (it starts again from the beginning)")
    f = next((x for x in m["files"] if x["path"] == path), None)
    if f is None:
        raise PushError(f"{path} isn't part of the copy of {copyunits.label(kind, machine, version)}")
    return st / "files" / path, f


def write_piece(layout: config.Layout, machine: str, version: str, path: str, offset: int,
                body: bytes, compressed: bool, kind: str = "image") -> int:
    """One piece of a file, at `offset`: what's after it in the file goes (a piece sent again
    replaces itself), a gap before it stays a hole. A file with a basis starts as a clone of it,
    and keeps what's after the piece. Returns how far the file is now."""
    target, f = _entry(layout, machine, version, path, kind)
    if not 0 <= offset <= f["size"]:
        raise PushError(f"{path}: offset {offset} is past its size ({f['size']})")
    data = body
    if compressed:
        d = zlib.decompressobj()
        try:
            data = d.decompress(body, f["size"] - offset + 1)
        except zlib.error as e:
            raise PushError(f"{path} at {offset}: the piece doesn't decompress ({e})") from None
        if d.unconsumed_tail or not d.eof:
            raise PushError(f"{path} at {offset}: the piece is longer than the file or cut short")
    if offset + len(data) > f["size"]:
        raise PushError(f"{path}: {offset}+{len(data)} goes past its size ({f['size']})")
    target.parent.mkdir(parents=True, exist_ok=True)
    based = bool(f.get("basis"))
    st = staging(layout, machine, version, kind)
    if based and not target.exists():
        _clone(_basis_path(layout, st, f["basis"]), target)
    fd = os.open(target, os.O_WRONLY | os.O_CREAT, 0o644)
    try:
        if not based:
            os.ftruncate(fd, offset)      # beyond the old end: a hole; before it: what follows goes
        os.lseek(fd, offset, os.SEEK_SET)
        view = memoryview(data)
        while view:
            n = os.write(fd, view)
            view = view[n:]
    finally:
        os.close(fd)
    if based:
        m = _manifest(st) or {}
        m.setdefault("upto", {})[path] = offset + len(data)
        _write_manifest(st, m)
    return offset + len(data)


def _clone(src: Path, dst: Path) -> None:
    from ..host import hostos
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(dst.name + ".clone")
    tmp.unlink(missing_ok=True)
    try:
        hostos.clone_file(src, tmp)
    except (OSError, subprocess.CalledProcessError) as e:
        raise PushError(f"couldn't copy {src.name} to start {dst.name} from: {e}") from None
    tmp.replace(dst)


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(4 << 20):
            h.update(chunk)
    return h.hexdigest()


def finish(layout: config.Layout, machine: str, version: str, body: dict, *, busy: bool, pushed_by: str,
           kind: str = "image") -> dict:
    """{definition, key: {private, public}, replace_key, current: true|false|null}: the files
    checked, the key and the machine's definition put in place if the node needs them, and the
    version moved in; made current when asked, or (null) when it's newer than the node's
    current one or there is none. Not while the machine is being built here (busy): then it
    stays as it is, said in the answer."""
    check_names(machine, version, kind)
    st = staging(layout, machine, version, kind)
    m = _manifest(st)
    if m is None:
        raise PushError(f"no copy of {copyunits.label(kind, machine, version)} under way here")
    dest = copyunits.outgoing(layout) / ".landing" if kind == "docker" else copyunits.unit_dir(layout, kind, machine, version)
    if kind != "docker" and dest.exists():
        raise PushError(f"{copyunits.label(kind, machine, version)} is here already")
    for f in m["files"]:
        p = st / "files" / f["path"]
        if f.get("basis") and not p.exists():         # the same as the disk under it
            _clone(_basis_path(layout, st, f["basis"]), p)
        size = _size(p) if p.exists() else -1
        if size < 0 and f["size"] > 0:
            raise PushError(f"{f['path']} hasn't arrived")
        if size > f["size"] and f.get("basis"):      # longer than its basis was: cut to its size
            os.truncate(p, f["size"])
            size = f["size"]
        if size > f["size"]:
            raise PushError(f"{f['path']} is longer than it should be")
        if size < f["size"]:                       # a hole at its end: never sent
            p.parent.mkdir(parents=True, exist_ok=True)
            with open(p, "ab") as fh:
                fh.truncate(f["size"])
        if sha256(p) != f["sha256"]:
            p.unlink()
            raise PushError(f"{f['path']} arrived damaged (its SHA-256 differs): copy again to send it again")
    for d in m.get("dirs", []):
        (st / "files" / d).mkdir(parents=True, exist_ok=True)
    if kind == "docker":
        return _land_docker(layout, st, m, machine, pushed_by)
    if kind != "image":
        return _land(layout, st, m, kind, machine, version, body, pushed_by)

    # The machine: the node's own definition when it has one (begin checked it's the same
    # system), else the sender's.
    sent = _definition(machine, str(body.get("definition") or ""))
    defs = machines.definitions()
    added = machine not in defs
    if not added:
        _same_machine(machine, sent, (defs[machine][0], machines.settings(machine, defs[machine][0])))

    key = body.get("key") or {}
    pub, priv = str(key.get("public") or "").strip(), str(key.get("private") or "")
    if not pub or "PRIVATE KEY" not in priv:
        raise PushError("the image's guest key didn't come with it")
    state, _ = key_state(layout, pub)
    replace = state in ("none", "free") or state in ("differs", "known") and bool(body.get("replace_key"))

    if added:
        path = machines.user_dir() / f"{machine}.toml"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"# Pushed here by {pushed_by} with its image (wjtest image push).\n"
                        + str(body["definition"]).rstrip("\n") + "\n")
    if replace:
        _install_key(layout, priv, pub, keep_old=state != "none")
    elif state == "differs":
        util.add_guest_key(layout, priv, pub)
        state = "added"                           # beside the node's own

    dest.parent.mkdir(parents=True, exist_ok=True)
    (st / "files").rename(dest)
    with contextlib.suppress(OSError):
        meta = json.loads((dest / "image.json").read_text())
        meta["pushed"] = {"by": pushed_by, "at": dt.datetime.now().isoformat(timespec="seconds")}
        if replace or state == "same" or state == "none":
            meta.pop("guest_key", None)          # the node's own
        else:
            meta["guest_key"] = util.key_id(pub)
        (dest / "image.json").write_text(json.dumps(meta, indent=2) + "\n")
    copyunits.remember_sums(layout, "image", machine, version, m["files"])
    shutil.rmtree(st, ignore_errors=True)
    with contextlib.suppress(OSError):
        st.parent.rmdir()

    cur_link = layout.images / machine / "current"
    was = cur_link.resolve().name if cur_link.exists() else ""
    want = body.get("current")
    if want is None:
        want = not was or layers.version_key(version) > layers.version_key(was)
    made = False
    note = ""
    if want and busy:
        note = f"{machine} is being built here: make {version} current once that's done"
    elif want:
        tmp = cur_link.with_name(".current.tmp")
        tmp.unlink(missing_ok=True)
        tmp.symlink_to(version)
        tmp.replace(cur_link)
        made = True
    return {"machine": machine, "version": version, "current": made, "was": was, "key": state,
            "machine_added": added, "note": note}


def _install_key(layout: config.Layout, priv: str, pub: str, *, keep_old: bool) -> None:
    k = layout.guest_key
    k.parent.mkdir(parents=True, exist_ok=True)
    if keep_old and k.exists():
        stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
        for p in (k, Path(str(k) + ".pub")):
            if p.exists():
                p.replace(p.with_name(f"{p.name}.replaced-{stamp}"))
    tmp = k.with_name(k.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(priv if priv.endswith("\n") else priv + "\n")
    tmp.replace(k)
    Path(str(k) + ".pub").write_text(pub + "\n")


def _land(layout: config.Layout, st: Path, m: dict, kind: str, machine: str, name: str, body: dict, by: str) -> dict:
    """A layer or VM checked: what it stands on is still here (and the same), then it's moved in.
    A VM is kept, its owner who copied it, its record saying where it came from."""
    for n in m.get("needs") or []:
        h = have_unit(layout, str(n.get("kind")), machine, str(n.get("name")), n.get("ident"))
        if not h["exists"] or h["same"] is False:
            raise PushError(f"{copyunits.label(str(n.get('kind')), machine, str(n.get('name')))} isn't here any more, "
                            "or isn't the same: copy again")
    files = st / "files"
    now = dt.datetime.now().isoformat(timespec="seconds")
    if kind == "vm":
        f = files / "instance.json"
        try:
            meta = json.loads(f.read_text())
        except (OSError, ValueError):
            meta = {"guest": machine}
        meta.update(life="kept", owner=by, copied={"from": str(body.get("from") or m.get("from") or ""), "by": by, "at": now})
        meta.pop("lab", None)                     # this computer's lab network isn't the other's
        meta.pop("forwards", None)                # nor its ports
        f.write_text(json.dumps(meta, indent=2) + "\n")
        (files / "ports.json").unlink(missing_ok=True)
    else:
        f = files / "layer.json"
        with contextlib.suppress(OSError, ValueError):
            meta = json.loads(f.read_text())
            meta["copied"] = {"from": str(body.get("from") or m.get("from") or ""), "by": by, "at": now}
            f.write_text(json.dumps(meta, indent=2) + "\n")
    dest = copyunits.unit_dir(layout, kind, machine, name)
    dest.parent.mkdir(parents=True, exist_ok=True)
    files.rename(dest)
    copyunits.remember_sums(layout, kind, machine, name, [x for x in m["files"] if x["path"] not in ("instance.json", "layer.json", "ports.json")])
    shutil.rmtree(st, ignore_errors=True)
    with contextlib.suppress(OSError):
        st.parent.rmdir()
    return {"kind": kind, "machine": machine, "name": name, "owner": by if kind == "vm" else ""}


def _land_docker(layout: config.Layout, st: Path, m: dict, target: str, by: str) -> dict:
    """A Docker unit's archive loaded, and its records (tools layers, saved containers) kept
    beside this computer's own; its runs stay where they ran."""
    from ..containers import envs
    e = _docker_target(target)
    tar = st / "files" / "image.tar"
    r = subprocess.run([e, "load", "-i", str(tar)], capture_output=True, text=True)
    if r.returncode != 0:
        raise PushError(f"docker load failed: {r.stderr.strip()[-500:]}")
    now = dt.datetime.now().isoformat(timespec="seconds")
    copied = {"from": str(m.get("from") or ""), "by": by, "at": now}
    # Loaded by id (the setup it was built on): untagged; the tools layers and saved
    # containers with their tags.
    with envs.layers_db(write=True) as d:
        for k, rec in (m.get("layers") or {}).items():
            if k not in d["layers"]:
                d["layers"][k] = {**rec, "refs": {}, "copied": copied}
        for iid, tw in (m.get("tweaks") or {}).items():
            if iid not in d["tweaks"]:
                d["tweaks"][iid] = {**tw, "copied": copied}
    note = ""
    arch = str((m.get("system") or {}).get("arch") or "")
    have = subprocess.run([e, "version", "-f", "{{.Server.Arch}}"], capture_output=True, text=True).stdout.strip()
    if arch and have and arch != have:
        note = f"its images are for {arch}, this computer's Docker runs {have}: they run emulated, if at all"
    shutil.rmtree(st, ignore_errors=True)
    with contextlib.suppress(OSError):
        st.parent.rmdir()
    return {"kind": "docker", "target": target, "top": m.get("top", ""), "layers": sorted(m.get("layers") or {}),
            "tweaks": sorted(m.get("tweaks") or {}), "note": note}


def abort(layout: config.Layout, machine: str, version: str, kind: str = "image") -> bool:
    check_names(machine, version, kind)
    st = staging(layout, machine, version, kind)
    if not st.exists():
        return False
    shutil.rmtree(st)
    with contextlib.suppress(OSError):
        st.parent.rmdir()
    return True
