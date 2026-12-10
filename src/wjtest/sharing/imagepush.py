"""wjtest image push <node> <machine>: one of this computer's built images onto a node,
so the node doesn't build its own (an hour and a 5 GB download for
Windows). The node then leases the machine like one it built.

What goes: the image version's files (the base layer, the setup layer, their records;
project layers are built on the node), the machine's definition when the node hasn't one,
and the guests' SSH key, which the setup layer trusts. Through wjtestd here and the node's
mutual-TLS link, in pieces (incoming.py on the node's side):

- each piece compressed (zlib, fast) unless that doesn't make it smaller;
- holes in sparse files skipped, and kept as holes on the node;
- resumable: the node says how much of each file it has, and a push carries on from there;
- checked: every file's SHA-256 on the node before the version is put in place.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import sys
import time
import zlib
from pathlib import Path
from urllib.parse import quote

from .. import config
from ..catalog import guests, machines
from . import nodes
from .. import ui, util
from ..client import Client, DaemonError

CHUNK = 32 * 1024 * 1024
# This computer's own marks on a layer, not part of the image: when it was last used here
# (Layer.touch; gc keeps the most recently used).
LOCAL_ONLY = {"used", "setup/used"}
RETRIES = 5
# Answers that mean the link failed, not the node refusing: tried again.
TRANSIENT = {502, 503, 504}


def parse(argv: list[str]) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="wjtest image push",
                                description="Copy a machine's built image to a node (resumable: run it again "
                                            "after a break and it carries on).")
    p.add_argument("node", help="the node (wjtest node list)")
    p.add_argument("machine", help="the machine whose image goes")
    p.add_argument("--version", help="the image version (default: the current one)")
    cur = p.add_mutually_exclusive_group()
    cur.add_argument("--current", action="store_true", default=None,
                     help="make it current on the node (default: when it's newer than the node's, or the node has none)")
    cur.add_argument("--not-current", dest="current", action="store_false",
                     help="leave the node's current version as it is")
    p.add_argument("--replace-key", action="store_true",
                   help="make the image's guest SSH key the other side's own, not kept beside it (images there "
                        "that trust its old one stop letting wjtest in until rebuilt): rarely wanted")
    p.add_argument("--no-compress", action="store_true", help="send the bytes as they are (a fast link, a slow CPU)")
    p.add_argument("--abort", action="store_true", help="throw away what the node has of an unfinished push")
    return p.parse_args(argv)


def command(argv: list[str], layout: config.Layout, client=None) -> int:
    a = parse(argv)
    layout.init()
    nodes.need(a.node, layout)
    g = guests.load(a.machine, layout)
    if g.physical:
        ui.die(f"{g.name} is a physical machine: it has no images")
    version = version_dir(g, a.version)
    c = client or Client(layout).ensure()
    at = f"/nodes/{a.node}"
    base = f"{at}/images/{g.name}/push/{quote(version.name)}"
    if a.abort:
        call(c, "DELETE", base)
        ui.log(f"{a.node}: the unfinished push of {g.name} {version.name} is thrown away")
        return 0

    info = call(c, "GET", f"{at}/info")
    if not info.get("admin"):
        ui.die(f"this computer ({info.get('you', '?')} there) doesn't have control of {a.node}: only computers with "
               "control add images (its Settings › Access)")
    arches = info.get("arches") or []
    if arches and g.arch not in arches:
        ui.warn(f"{a.node} runs {g.arch} guests only emulated (it runs {', '.join(arches)} at full speed)")

    # How far it is, for the web UI's bars, and its Cancel (transfer.Report).
    from . import transfer
    transfer.REPORT = transfer.Report(c, "image", f"{g.name}@{version.name}", "", a.node)
    try:
        rc = _push(a, layout, c, g, version, at, base, transfer)
        transfer.report(True, state="done" if rc == 0 else "failed",
                        status="copied" if rc == 0 else "stopped: the same command carries on from where it was")
        return rc
    except transfer.Cancelled as e:
        if e.discard:
            with contextlib.suppress(ui.Fatal):
                call(c, "DELETE", base)
        ui.warn("cancelled" + (f": what {a.node} had of it is thrown away" if e.discard
                               else f"; {a.node} keeps what it has: the same command carries on from there"))
        transfer.report(True, state="cancelled", status="cancelled" + (", what arrived thrown away" if e.discard else ""))
        return 130
    except BaseException as e:
        transfer.report(True, state="failed", status=(str(e).splitlines() or ["stopped"])[0][:200])
        raise
    finally:
        transfer.REPORT = None


def _push(a, layout, c, g, version, at, base, transfer) -> int:
    files, dirs = manifest(version, layout, g.name)
    total = sum(f["size"] for f in files)
    key = util.guest_key(layout)
    pub = Path(str(key) + ".pub").read_text().strip()
    definition = definition_text(g.name)
    ui.log(f"{a.node}: pushing {g.name} {version.name} ({len(files)} files, {human(total)})")
    # Its disks' sums: a version of the same name there (built there the same day) isn't this one.
    from . import copyunits
    sums = {f["path"]: f["sha256"] for f in files}
    ident = {p.relative_to(version).as_posix(): sums[p.relative_to(version).as_posix()]
             for p in copyunits.ident_files(layout, "image", g.name, version.name)
             if p.exists() and p.relative_to(version).as_posix() in sums}
    begun = call(c, "POST", base, {"definition": definition, "files": files, "dirs": dirs, "key_pub": pub,
                                   "replace_key": a.replace_key, "ident": ident})
    if begun.get("exists"):
        ui.log(f"{a.node} has {g.name} {version.name} already" + (" (its current version)" if begun.get("current") else ""))
        if a.current and not begun.get("current"):
            call(c, "POST", f"{at}/images/{g.name}/make-current", {"version": version.name})
            ui.ok(f"{a.node}: {g.name} {version.name} is current")
        return 0
    have = begun.get("have", {})
    done = sum(min(have.get(f["path"], 0), f["size"]) for f in files)
    if done:
        ui.log(f"carrying on: {a.node} has {human(done)} of it")
    what = f"{g.name}'s image {version.name}"
    transfer.report(True, unit=what, ukind="image", uname=version.name, machine=g.name, name=version.name,
                    state="sending", done=done, total=total, rate=0, status=what)
    meter = transfer.Meter(total, done)
    try:
        for f in files:
            send_file(c, base, version / f["path"], f, have.get(f["path"], 0), not a.no_compress, meter)
    except KeyboardInterrupt:
        meter.end()
        ui.warn(f"stopped: {a.node} keeps what it has; the same command carries on from there "
                f"(--abort throws it away)")
        return 130
    meter.end()
    ui.log(f"{a.node}: checking what arrived")
    transfer.report(True, state="checking", done=total, total=total, status=f"{a.node}: checking {what}")
    out = call(c, "POST", f"{base}/finish",
               {"definition": definition, "key": {"public": pub, "private": key.read_text()},
                "replace_key": a.replace_key, "current": a.current}, timeout=3600)
    if out.get("key") not in ("same", "known"):
        # This computer's copies of the node's keys (remotevm.guest_keys) are out of date.
        from . import remotevm
        remotevm.forget_keys(a.node, layout)
    if out.get("machine_added"):
        ui.log(f"{a.node}: added the machine {g.name} (its definition from here)")
    if out.get("key") == "none":
        ui.log(f"{a.node}: its guests trust this computer's guest key from now on")
    elif out.get("key") == "added":
        ui.log(f"{a.node}: keeps this computer's guest key beside its own, for this image's VMs")
    elif out.get("key") in ("free", "differs"):
        ui.warn(f"{a.node}: its guest key is this computer's now (the old one is kept beside it, "
                f"…replaced-<time>); other users' wjtest fetches it again")
    if out.get("note"):
        ui.warn(out["note"])
    cur = (f"current there (was {out['was']})" if out.get("was") else "current there") if out.get("current") \
        else f"not current there ({out.get('was') or 'none'} is)"
    ui.ok(f"{a.node}: {g.name} {version.name} is in place, {cur}: wjtest lease {a.node}/{g.name}")
    return 0


def version_dir(g: guests.Guest, version: str | None) -> Path:
    usable = g.usable_versions()
    if version:
        v = g.images_dir / version
        if v not in usable:
            ui.die(f"{g.name} has no finished version {version} here "
                   f"(finished: {', '.join(x.name for x in usable) or 'none'})")
        return v
    cur = g.image()
    if not cur:
        ui.die(f"{g.name} isn't built here: wjtest vm create {g.name}")
    if cur not in usable:
        ui.die(f"{g.name}'s current version {cur.name} isn't finished (a failed or stopped build)")
    return cur


def definition_text(machine: str) -> str:
    d = machines.definitions().get(machine)
    if not d:
        ui.die(f"unknown machine {machine}")
    return d[1].read_text()


def manifest(version: Path, layout: config.Layout, machine: str) -> tuple[list[dict], list[str]]:
    """The version's files (path, size, SHA-256) and its folders, in a stable order. The sums
    are kept (state/push-sums/): a built image never changes, and hashing 5 GB takes a while."""
    sums_file = layout.state / "push-sums" / f"{machine}-{version.name}.json"
    try:
        known = json.loads(sums_file.read_text())
    except (OSError, ValueError):
        known = {}
    files, dirs, changed = [], [], False
    for p in sorted(version.rglob("*")):
        rel = p.relative_to(version).as_posix()
        # Dot-files (swtpm's tpm/.lock: made again when it starts) stay: the node refuses them.
        if p.is_symlink() or rel in LOCAL_ONLY or any(x.startswith(".") for x in p.relative_to(version).parts):
            continue
        if p.is_dir():
            dirs.append(rel)
            continue
        st = p.stat()
        stamp = f"{st.st_size}:{st.st_mtime_ns}"
        if known.get(rel, {}).get("stamp") != stamp:
            ui.log(f"  summing {rel} ({human(st.st_size)})")
            known[rel] = {"stamp": stamp, "sha256": sha256(p)}
            changed = True
        files.append({"path": rel, "size": st.st_size, "sha256": known[rel]["sha256"]})
    if changed:
        with contextlib.suppress(OSError):
            sums_file.parent.mkdir(parents=True, exist_ok=True)
            sums_file.write_text(json.dumps(known, indent=1) + "\n")
    return files, dirs


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(4 << 20):
            h.update(chunk)
    return h.hexdigest()


def segments(fd: int, start: int, size: int):
    """(start, end) of the parts of a file from `start` that hold data: holes skipped where the
    file system says where they are, else the whole rest."""
    pos = start
    while pos < size:
        try:
            data = os.lseek(fd, pos, os.SEEK_DATA)
            hole = os.lseek(fd, data, os.SEEK_HOLE)
        except OSError as e:
            if e.errno == 6:              # ENXIO: only a hole from here on
                return
            yield pos, size               # no SEEK_DATA here: all of it
            return
        except AttributeError:
            yield pos, size
            return
        if data >= size:
            return
        yield data, min(hole, size)
        pos = hole


def send_file(c, base: str, path: Path, f: dict, have: int, compress: bool, meter: Meter) -> None:
    if have >= f["size"]:
        return
    fd = os.open(path, os.O_RDONLY)
    try:
        for start, end in list(segments(fd, have, f["size"])):
            off = start
            while off < end:
                n = min(CHUNK, end - off)
                data = os.pread(fd, n, off)
                if len(data) != n:
                    ui.die(f"{path} changed while it was sent (it was {f['size']} bytes)")
                body, z = data, False
                if compress:
                    packed = zlib.compress(data, 1)
                    if len(packed) < len(data):
                        body, z = packed, True
                q = f"?path={quote(f['path'])}&offset={off}" + ("&z=1" if z else "")
                call(c, "PUT", f"{base}/file{q}", body, timeout=600)
                off += n
                meter.add(n, len(body))
    finally:
        os.close(fd)
    meter.add(0, 0, skipped=f["size"] - have - meter.file_sent(reset=True))


def call(c, method: str, path: str, body=None, timeout: float = 120):
    """A request to the node through wjtestd here; the link failing is tried again a few times
    (a piece sent again replaces itself), the node refusing isn't."""
    for attempt in range(RETRIES + 1):
        try:
            return c.request(method, path, body, timeout=timeout)
        except DaemonError as e:
            if e.status not in TRANSIENT or attempt == RETRIES:
                ui.die(e.args[0])
            why = e.args[0]
        except (OSError, TimeoutError) as e:
            if attempt == RETRIES:
                ui.die(f"the push stopped: {e}. The same command carries on from where it stopped")
            why = str(e)
        wait = 2 ** attempt
        ui.warn(f"{why.splitlines()[0][:200] if why else 'no answer'}: trying again in {wait} s")
        time.sleep(wait)
    raise AssertionError("unreachable")


def human(n: float) -> str:
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if n < 1024 or unit == "TiB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return str(n)


class Meter:
    """How far the push is, on one line in a terminal (a line every so often otherwise)."""

    def __init__(self, total: int, done: int):
        self.total, self.done, self.wire, self.sent_here = total, done, 0, 0
        self.this_file = 0
        self.t0 = time.monotonic()
        self.last = 0.0
        self.tty = sys.stderr.isatty()

    def file_sent(self, reset: bool = False) -> int:
        n = self.this_file
        if reset:
            self.this_file = 0
        return n

    def add(self, raw: int, wire: int, skipped: int = 0) -> None:
        self.done += raw + skipped
        self.this_file += raw
        self.sent_here += raw
        self.wire += wire
        now = time.monotonic()
        if now - self.last < (0.5 if self.tty else 15) and self.done < self.total:
            return
        self.last = now
        rate = self.sent_here / max(now - self.t0, 1e-3)
        pct = 100 * self.done / self.total if self.total else 100
        ratio = f", {100 * self.wire / self.sent_here:.0f}% on the wire" if self.sent_here and self.wire else ""
        line = f"  {pct:5.1f}%  {human(self.done)} of {human(self.total)}  {human(rate)}/s{ratio}"
        if self.tty:
            print(f"\r{line}\033[K", end="", file=sys.stderr, flush=True)
        else:
            print(line, file=sys.stderr, flush=True)

    def end(self) -> None:
        if self.tty:
            print(file=sys.stderr, flush=True)
