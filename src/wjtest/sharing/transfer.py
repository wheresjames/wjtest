"""wjtest copy: a machine's image, a layer, a kept VM or a Docker unit from one
computer to another: this computer, or a node (through wjtestd's mutual-TLS link to it).

    wjtest copy image <machine>[@<version>] --to lab1        this computer's, onto lab1
    wjtest copy layer <machine>/<key> --from lab1            lab1's, here
    wjtest copy vm <machine>/<vm> --from lab1 --to lab2      node to node, through here
    wjtest copy docker <key or saved id> --to lab1
    wjtest image pull lab1 <machine>                         copy image --from lab1

What a unit stands on (a layer's or VM's layers, down to its image) goes first where the other
side lacks it. Pieces of 32 MB, compressed unless that's no smaller, holes skipped; the side it
lands on keeps what arrived, so the same command carries on after a break; every file's SHA-256
is checked there before the unit goes in. A unit the other side has under the same name counts
only with the same disks (copyunits.ident).
"""

from __future__ import annotations

import argparse
import contextlib
import os
import secrets
import time
import zlib
from urllib.parse import quote

from .. import config
from . import copyunits, nodes
from .. import ui
from ..client import Client, DaemonError
from . import imagepush
from .imagepush import human

CHUNK = 32 * 1024 * 1024
RETRIES = 5
TRANSIENT = {502, 503, 504}
HERE = ("here", "local", "this", "")


class Cancelled(Exception):
    """Cancelled from the web UI (POST /copies/<id>/cancel): stop, and with discard throw away
    what the other side has of the unit under way."""

    def __init__(self, discard: bool):
        super().__init__("cancelled")
        self.discard = discard


class Report:
    """How far the copy is, told to wjtestd here (POST /copies) for the web UI's bars: at most
    once a second, and its start, phases and end at once. Quiet when wjtestd can't take it.
    wjtestd's answer says when it's been cancelled: the copy stops there (Cancelled)."""

    def __init__(self, client, kind: str, ref: str, src: str, dst: str):
        self.c, self.ok, self.last, self.cancelled = client, True, 0.0, False
        self.body = {"id": "c-" + secrets.token_hex(4), "kind": kind, "ref": ref, "from": src, "to": dst,
                     "job": os.environ.get("WJTEST_JOB", ""), "state": "sending", "done": 0, "total": 0, "rate": 0}

    def __call__(self, now: bool = False, **kw) -> None:
        self.body.update(kw)
        t = time.monotonic()
        if not self.ok or (not now and t - self.last < 1):
            return
        self.last = t
        try:
            out = self.c.request("POST", "/copies", self.body, timeout=5)
        except (DaemonError, OSError, TimeoutError):
            self.ok = False
            return
        ending = self.body.get("state") in ("done", "failed", "cancelled")
        if isinstance(out, dict) and out.get("cancel") and not self.cancelled and not ending:
            self.cancelled = True
            raise Cancelled(out["cancel"] == "discard")


REPORT: Report | None = None


def report(now: bool = False, **kw) -> None:
    if REPORT:
        REPORT(now, **kw)


class Meter(imagepush.Meter):
    """The terminal's line, and the report."""

    def add(self, raw: int, wire: int, skipped: int = 0) -> None:
        super().add(raw, wire, skipped)
        report(done=self.done, total=self.total, rate=int(self.sent_here / max(time.monotonic() - self.t0, 1e-3)))


class Side:
    """This computer or a node: where a unit comes from, or goes to. A node's are reached
    through wjtestd here; this computer's files are read directly, and written through wjtestd
    (which keeps what arrives, as a node does)."""

    def __init__(self, layout: config.Layout, client, node: str | None):
        self.layout, self.c, self.node = layout, client, node
        self.prefix = f"/nodes/{node}" if node else ""

    @property
    def name(self) -> str:
        return self.node or "this computer"

    def call(self, method: str, path: str, body=None, timeout: float = 120):
        """A request through wjtestd here; the link failing is tried again a few times (a piece
        sent again replaces itself), the other side refusing isn't."""
        for attempt in range(RETRIES + 1):
            try:
                return self.c.request(method, self.prefix + path, body, timeout=timeout)
            except DaemonError as e:
                if e.status not in TRANSIENT or attempt == RETRIES:
                    ui.die(f"{self.name}: {e.args[0]}")
                why = e.args[0]
            except (OSError, TimeoutError) as e:
                if attempt == RETRIES:
                    ui.die(f"the copy stopped: {e}. The same command carries on from where it stopped")
                why = str(e)
            wait = 2 ** attempt
            ui.warn(f"{why.splitlines()[0][:200] if why else 'no answer'}: trying again in {wait} s")
            time.sleep(wait)
        raise AssertionError("unreachable")

    def need_admin(self) -> dict:
        if not self.node:
            return {}
        info = self.call("GET", "/info")
        if not info.get("admin"):
            ui.die(f"this computer ({info.get('you', '?')} there) doesn't have control of {self.node}: only computers "
                   "with control copy to and from it (its Settings › Access)")
        return info

    # -- where it comes from --
    def manifest(self, kind: str, machine: str, name: str) -> dict:
        if kind == "docker":
            if not self.node:
                return _here(copyunits.docker_save, self.layout, name)
            return self.call("POST", f"/copy/docker/-/{quote(name, safe='')}/save", {}, timeout=3600)
        if not self.node:
            return _here(copyunits.manifest, self.layout, kind, machine, name)
        return self.call("GET", f"/copy/{kind}/{machine}/{quote(name or 'current', safe='')}/manifest", timeout=3600)

    def read(self, kind: str, machine: str, name: str, path: str, offset: int, length: int, compress: bool) -> tuple[bytes, bool]:
        """A piece, compressed when asked and smaller: (bytes, compressed)."""
        if not self.node:
            data = _here(copyunits.read, self.layout, kind, machine, name, path, offset, length)
            if len(data) != length:
                ui.die(f"{path} changed while it was copied (it was shorter than listed)")
            if compress:
                packed = zlib.compress(data, 1)
                if len(packed) < len(data):
                    return packed, True
            return data, False
        q = f"?path={quote(path)}&offset={offset}&length={length}" + ("&z=1" if compress else "")
        out = self.call("GET", f"/copy/{kind}/{machine}/{quote(name, safe='')}/piece{q}", timeout=600)
        if not isinstance(out, bytes) or out[:1] not in (b"R", b"Z"):
            ui.die(f"{self.name} sent a piece of {path} wjtest can't read")
        return out[1:], out[:1] == b"Z"

    def key(self, machine: str, version: str) -> dict:
        """The guest key the image trusts."""
        if not self.node:
            return _here(copyunits.guest_key, self.layout, machine, version)
        return self.call("GET", f"/copy/key?machine={quote(machine)}&version={quote(version)}")

    def drop_outgoing(self, name: str) -> None:
        if not self.node:
            copyunits.drop_outgoing(self.layout, name)
        else:
            try:
                self.c.request("DELETE", f"{self.prefix}/copy/outgoing/{quote(name, safe='')}")
            except (DaemonError, OSError):
                pass                                   # it goes there after two days anyway

    # -- where it goes --
    def unit(self, kind: str, machine: str, name: str) -> str:
        return f"/copy/{kind}/{machine}/{quote(name, safe='')}"

    def probe(self, kind: str, machine: str, name: str, ident: dict) -> dict:
        return self.call("POST", self.unit(kind, machine, name), {"probe": True, "ident": ident}, timeout=3600)


def _here(fn, *args, **kw):
    try:
        return fn(*args, **kw)
    except copyunits.CopyError as e:
        ui.die(str(e))


def side(layout: config.Layout, client, where: str | None) -> Side:
    if where is None or where in HERE:
        return Side(layout, client, None)
    nodes.need(where, layout)
    return Side(layout, client, where)


def copy_unit(src: Side, dst: Side, kind: str, machine: str, name: str, *, as_name: str = "", compress: bool = True,
              current=None, replace_key: bool = False, depth: int = 0) -> dict:
    """One unit, after what it stands on. The landing side's answer to finish (or {exists})."""
    man = src.manifest(kind, machine, name)
    machine, name = man["machine"], man["name"]
    to = as_name or name
    what = copyunits.label(kind, machine, to)
    for n in reversed(man.get("needs") or []):
        h = dst.probe(n["kind"], machine, n["name"], n.get("ident") or {})
        if not h.get("exists"):
            ui.log(f"{dst.name} hasn't {copyunits.label(n['kind'], machine, n['name'])}: it goes first")
            copy_unit(src, dst, n["kind"], machine, n["name"], compress=compress, replace_key=replace_key, depth=depth + 1)
        elif h.get("same") is False:
            ui.die(f"{dst.name} has another {copyunits.label(n['kind'], machine, n['name'])} (made there, under the "
                   f"same name): {what} can't stand on it there")
    files = man["files"]
    total = sum(f["size"] for f in files)
    sent = sum(e - s for f in files for s, e in f.get("extents") or [[0, f["size"]]])
    body = {k: man[k] for k in ("files", "dirs", "ident", "needs", "record", "system", "definition", "images",
                                "layers", "tweaks", "ref", "top") if k in man}
    body["from"] = src.node or "-"
    key = None
    if kind == "image":
        key = src.key(machine, name)
        body.update(key_pub=key["public"], replace_key=replace_key)
    ui.log(f"{dst.name}: copying {what} from {src.name} ({len(files)} file{'s' if len(files) != 1 else ''}, "
           f"{human(total)}{f'; {human(sent)} of it holds data' if sent < total else ''})")
    begun = dst.call("POST", dst.unit(kind, machine, to), body, timeout=3600)
    if begun.get("exists"):
        ui.log(f"{dst.name} has {what} already" + (" (its current version)" if begun.get("current") else ""))
        if kind == "image" and current and not begun.get("current"):
            dst.call("POST", f"/images/{machine}/make-current", {"version": to})
            ui.ok(f"{dst.name}: {machine} {to} is current")
        if kind == "docker":
            src.drop_outgoing(name)
        return begun
    have = begun.get("have") or {}
    done = sum(min(int(have.get(f["path"], 0)), f["size"]) for f in files)
    if done:
        ui.log(f"carrying on: {dst.name} has {human(done)} of it")
    report(True, unit=what, ukind=kind, uname=to, machine=machine, name=to if depth == 0 else (REPORT.body.get("name") if REPORT else ""),
           state="sending", done=done, total=total, rate=0,
           status=f"{what}{' (what it stands on, first)' if depth else ''}")
    meter = Meter(total, done)
    try:
        for f in files:
            _send(src, dst, kind, machine, name, to, f, int(have.get(f["path"], 0)), compress, meter)
    except KeyboardInterrupt:
        meter.end()
        ui.warn(f"stopped: {dst.name} keeps what it has; the same command carries on from there (--abort throws it away)")
        raise
    meter.end()
    ui.log(f"{dst.name}: checking what arrived")
    report(True, state="checking", done=total, total=total, status=f"{dst.name}: checking {what}")
    fin = {"from": src.node or "-"}
    if kind == "image":
        fin.update(definition=man["definition"], key=key, replace_key=replace_key, current=current)
    out = dst.call("POST", dst.unit(kind, machine, to) + "/finish", fin, timeout=3600)
    if kind == "docker":
        src.drop_outgoing(name)
    if kind == "image" and dst.node and out.get("key") not in ("same", "known"):
        from . import remotevm
        remotevm.forget_keys(dst.node, dst.layout)            # its keys kept here: out of date
    if kind == "image" and out.get("key") == "added":
        ui.log(f"{dst.name} keeps {src.name}'s guest key beside its own, for this image's VMs")
    elif kind == "image" and out.get("key") in ("free", "differs"):
        ui.warn(f"{dst.name}'s guest key is {src.name}'s now (its old one is kept beside it, …replaced-<time>)")
    if out.get("note"):
        ui.warn(out["note"])
    return out


def _send(src: Side, dst: Side, kind: str, machine: str, name: str, to: str, f: dict, have: int, compress: bool,
          meter: Meter) -> None:
    if have >= f["size"] and not f.get("basis"):
        return
    path = dst.unit(kind, machine, to) + "/file"
    sent = 0
    for s, e in f.get("extents") or [[0, f["size"]]]:
        off = max(s, have)
        while off < e:
            n = min(CHUNK, e - off)
            data, z = src.read(kind, machine, name, f["path"], off, n, compress)
            q = f"?path={quote(f['path'])}&offset={off}" + ("&z=1" if z else "")
            dst.call("PUT", path + q, data, timeout=600)
            off += n
            sent += n
            meter.add(n, len(data))
    # What wasn't sent (holes, blocks the same as the disk under it) counts as done.
    meter.add(0, 0, skipped=max(f["size"] - min(have, f["size"]) - meter.file_sent(reset=True), 0))


# ---- the command ------------------------------------------------------------------------------

USAGE = """wjtest copy image <machine>[@<version>] | layer <machine>/<layer> | vm <machine>[/<vm>] | docker <key or saved id>
       [--from <computer>] [--to <computer>] [--as <name>] [--current|--not-current] [--replace-key] [--no-compress] [--abort]
  <computer>: a node's name (wjtest node list), or here (the default for the one not given)"""


def parse(argv: list[str]) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="wjtest copy", usage=USAGE,
                                description="Copy a machine's image, a layer, a kept VM or a Docker tools layer or saved "
                                            "container between this computer and its nodes (resumable: run it again after "
                                            "a break and it carries on).")
    p.add_argument("kind", choices=copyunits.KINDS)
    p.add_argument("ref", help="image: <machine>[@<version>]; layer: <machine>/<layer>; vm: <machine>[/<vm>]; "
                               "docker: a tools layer's key or a saved container's id")
    p.add_argument("--from", dest="src", default="", help="where it is: a node, or here (the default)")
    p.add_argument("--to", dest="dst", default="", help="where it goes: a node, or here (the default)")
    p.add_argument("--as", dest="as_name", default="", help="a VM's name where it goes (default: its own)")
    cur = p.add_mutually_exclusive_group()
    cur.add_argument("--current", action="store_true", default=None,
                     help="an image: make it current there (default: when it's newer, or there's none)")
    cur.add_argument("--not-current", dest="current", action="store_false", help="an image: leave the current one there")
    p.add_argument("--replace-key", action="store_true",
                   help="make the image's guest SSH key the other side's own, not kept beside it (images there "
                        "that trust its old one stop letting wjtest in until rebuilt): rarely wanted")
    p.add_argument("--no-compress", action="store_true", help="send the bytes as they are (a fast link, a slow CPU)")
    p.add_argument("--abort", action="store_true", help="throw away what the other side has of an unfinished copy")
    return p.parse_args(argv)


def split_ref(kind: str, ref: str) -> tuple[str, str]:
    """(machine, name) as the command takes them."""
    if kind == "image":
        m, _, v = ref.partition("@")
        return m, v or "current"
    if kind == "layer":
        m, _, k = ref.partition("/")
        if not k:
            ui.die("a layer is <machine>/<layer> (wjtest layer list <machine>)")
        return m, k
    if kind == "vm":
        m, _, v = ref.partition("/")
        return m, v or "default"
    return "-", ref


def command(argv: list[str], layout: config.Layout, client=None) -> int:
    a = parse(argv)
    layout.init()
    src_at = None if a.src in HERE else a.src
    dst_at = None if a.dst in HERE else a.dst
    if src_at == dst_at:
        ui.die("--from and --to are the same computer" if src_at or a.src or a.dst
               else "where to? --to <node> (or --from <node>: it comes here)")
    if a.as_name and a.kind != "vm":
        ui.die("--as names a VM where it goes: the other units keep their names")
    c = client or Client(layout).ensure()
    src, dst = side(layout, c, src_at), side(layout, c, dst_at)
    src.need_admin()
    info = dst.need_admin()
    machine, name = split_ref(a.kind, a.ref)
    if a.abort:
        if a.kind == "docker":
            man = src.manifest("docker", machine, name)
            machine, name = man["machine"], man["name"]
        elif a.kind == "image" and name == "current":
            name = src.manifest("image", machine, name)["name"]
        dst.call("DELETE", dst.unit(a.kind, machine, a.as_name or name))
        ui.log(f"{dst.name}: the unfinished copy of {copyunits.label(a.kind, machine, a.as_name or name)} is thrown away")
        return 0
    if a.kind != "docker" and info.get("arches"):
        try:
            from ..catalog import guests
            arch = guests.load(machine, layout).arch if not src.node else ""
        except ui.Fatal:
            arch = ""
        if arch and arch not in info["arches"]:
            ui.warn(f"{dst.name} runs {arch} guests only emulated (it runs {', '.join(info['arches'])} at full speed)")
    global REPORT
    REPORT = Report(c, a.kind, a.ref, src_at or "", dst_at or "")
    report(True, machine=machine, name=a.as_name or name, unit=copyunits.label(a.kind, machine, a.as_name or name),
           status="starting")
    try:
        out = copy_unit(src, dst, a.kind, machine, name, as_name=a.as_name, compress=not a.no_compress,
                        current=a.current, replace_key=a.replace_key)
    except KeyboardInterrupt:
        report(True, state="failed", status="stopped: the same command carries on from where it was")
        return 130
    except Cancelled as e:
        b = REPORT.body if REPORT else {}
        ukind, uname = b.get("ukind") or a.kind, b.get("uname") or a.as_name or name
        if e.discard:
            with contextlib.suppress(ui.Fatal):
                dst.call("DELETE", dst.unit(ukind, b.get("machine") or machine, uname))
            if a.kind == "docker":
                src.drop_outgoing(b.get("name") or name)
        ui.warn("cancelled" + (f": what {dst.name} had of it is thrown away" if e.discard
                               else f"; {dst.name} keeps what it has: the same command carries on from there"))
        report(True, state="cancelled", status="cancelled" + (", what arrived thrown away" if e.discard else ""))
        return 130
    except BaseException as e:
        report(True, state="failed", status=str(e).splitlines()[0][:200] if str(e) else "failed")
        raise
    finally:
        r, REPORT = REPORT, None
    if r:
        r(True, state="done", status=f"{dst.name} has it" if out.get("exists") else "copied")
    if out.get("exists"):
        return 0
    if a.kind == "image":
        cur = (f"current there (was {out['was']})" if out.get("was") else "current there") if out.get("current") \
            else f"not current there ({out.get('was') or 'none'} is)"
        ui.ok(f"{dst.name}: {machine} {out.get('version')} is in place, {cur}")
    elif a.kind == "vm":
        ui.ok(f"{dst.name}: {machine}/{out.get('name')} is in place, kept, {out.get('owner')}'s")
    elif a.kind == "docker":
        ui.ok(f"{dst.name}: loaded {', '.join(out.get('layers') or []) or 'the saved container'} on {out.get('target')}")
    else:
        ui.ok(f"{dst.name}: {copyunits.label(a.kind, machine, out.get('name', name))} is in place")
    return 0


def pull(argv: list[str], layout: config.Layout, client=None) -> int:
    """wjtest image pull <node> <machine> [--version V] [...]: copy image --from <node>."""
    p = argparse.ArgumentParser(prog="wjtest image pull", description="Copy a node's built image here.")
    p.add_argument("node")
    p.add_argument("machine")
    p.add_argument("--version", default="")
    a, rest = p.parse_known_args(argv)
    ref = a.machine + (f"@{a.version}" if a.version else "")
    return command(["image", ref, "--from", a.node, *rest], layout, client)
