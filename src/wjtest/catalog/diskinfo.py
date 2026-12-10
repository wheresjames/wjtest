"""Looking inside disks without booting them (the workbench): browsing
a disk's files, what a layer changed against its parent or against another disk (files and
packages), and exporting a disk with everything below it as one standalone qcow2.

Reading goes through libguestfs (`guestfish`, `virt-diff`, `virt-inspector`: the
guestfs-tools and libguestfs-tools packages), which starts a small appliance VM of its own
and opens the disks read-only; nothing here writes to a disk. Exports use qemu-img.
"""

from __future__ import annotations

import csv
import io
import os
import re
import shutil
import subprocess
import threading
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path

from .. import util

TOOLS = ("guestfish", "virt-diff", "virt-inspector")
INSTALL_HINT = ("needs libguestfs: sudo apt install guestfs-tools libguestfs-tools "
                "(dnf install guestfs-tools on Fedora)")
# The direct backend (no libvirt), and a smaller appliance than the default 1280 MB.
ENV = {"LIBGUESTFS_BACKEND": "direct", "LIBGUESTFS_MEMSIZE": "768"}


class DiskError(Exception):
    pass


def available() -> bool:
    return all(shutil.which(t) for t in TOOLS)


def need() -> None:
    if not available():
        raise DiskError(INSTALL_HINT)


def _env() -> dict[str, str]:
    return {**os.environ, **ENV}


def _fail(what: str, r: subprocess.CompletedProcess) -> DiskError:
    err = (r.stderr or "").strip().splitlines()
    # libguestfs's own lines say the most at the end; QEMU's lock message is the common one.
    msg = next((x for x in err if "lock" in x.lower() or "no operating system" in x.lower()),
               err[-1] if err else f"exit {r.returncode}")
    if "lock" in msg.lower():
        msg = "the disk is in use by a running VM (stop it, or checkpoint it and look at the checkpoint)"
    return DiskError(f"{what}: {msg}")


# ---- browsing: a guestfish kept running per disk -----------------------------------------------

@dataclass
class Entry:
    name: str
    kind: str        # d (directory), f (file), l (link), o (other)
    size: int
    mtime: int
    mode: int
    link: str = ""


STAT_RE = re.compile(r"^\s*(st_\w+): (-?\d+)$")


def _kind(mode: int) -> str:
    t = mode & 0o170000
    return {0o040000: "d", 0o100000: "f", 0o120000: "l"}.get(t, "o")


def _quote(s: str) -> str:
    """A guestfish argument: double quotes, with backslash escapes."""
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


class Session:
    """A guestfish running in the background on one disk (`--listen`), so each directory or
    file after the first costs milliseconds, not the appliance's start (seconds)."""

    def __init__(self, disk: Path):
        need()
        self.disk = disk
        self.used = time.time()
        try:
            self.pid = self._start(["-i"])           # the OS's file systems, mounted as it would
        except DiskError as e:
            if "operating system" not in str(e):
                raise
            # No OS on it (a failed build, a data disk): its first file system.
            r = subprocess.run(["virt-filesystems", "--format=qcow2", "-a", str(disk)], capture_output=True,
                               text=True, env=_env(), timeout=180)
            fs = r.stdout.split()
            if not fs:
                raise DiskError("no operating system and no file system on this disk") from None
            self.pid = self._start(["-m", fs[0]])

    def _start(self, mount: list[str]) -> int:
        # The guestfish left running keeps whatever output it was given open: read its first
        # line (the pid) and send its messages to a file, not a pipe that would never end.
        import tempfile
        with tempfile.TemporaryFile() as err:
            p = subprocess.Popen(["guestfish", "--ro", "--listen", "--format=qcow2", "-a", str(self.disk), *mount],
                                 stdout=subprocess.PIPE, stderr=err, stdin=subprocess.DEVNULL, text=True, env=_env())
            line = p.stdout.readline()
            p.stdout.close()
            rc = p.wait(timeout=180)
            m = re.search(r"GUESTFISH_PID=(\d+)", line)
            if rc != 0 or not m:
                err.seek(0)
                raise _fail("can't open the disk", subprocess.CompletedProcess(p.args, rc, line,
                                                                               err.read().decode(errors="replace")))
        return int(m.group(1))

    def run(self, *args: str, binary: bool = False, timeout: float = 60, script: str | None = None):
        """One guestfish command, or with `script` many (one per line, on stdin)."""
        self.used = time.time()
        r = subprocess.run(["guestfish", f"--remote={self.pid}", *(["--", *args] if args else [])],
                           input=script if not binary else None, capture_output=True,
                           text=not binary, env=_env(), timeout=timeout)
        if r.returncode != 0:
            err = r.stderr if not binary else r.stderr.decode(errors="replace")
            raise DiskError(err.strip().splitlines()[-1] if err.strip() else f"guestfish {args[:1]} failed")
        return r.stdout

    def alive(self) -> bool:
        from ..host import hostos
        return hostos.pid_alive(self.pid)

    def ls(self, path: str) -> list[Entry]:
        path = norm(path)
        names = [n for n in self.run("ls", path).splitlines() if n]
        base = path.rstrip("/") + "/"
        # One lstatns per name, all in one call (guestfish's list arguments can't carry
        # every name: quotes inside them are taken literally).
        out = self.run(script="".join(f"lstatns {_quote(base + n)}\n" for n in names)) if names else ""
        stats: list[dict] = []
        for line in out.splitlines():
            m = STAT_RE.match(line)
            if not m:
                continue
            if m.group(1) == "st_dev":
                stats.append({})
            if stats:
                stats[-1][m.group(1)] = int(m.group(2))
        if len(stats) != len(names):
            raise DiskError(f"couldn't read {path}")
        links = [n for n, st in zip(names, stats, strict=True) if _kind(st.get("st_mode", 0)) == "l"]
        targets: dict[str, str] = {}
        if links:
            # A link that can't be read gives an empty line, so the answers stay in step.
            out = self.run(script="".join(f"-readlink {_quote(base + n)}\n" for n in links))
            targets = dict(zip(links, out.splitlines(), strict=False))
        entries = [Entry(n, _kind(st.get("st_mode", 0)), st.get("st_size", 0), st.get("st_mtime_sec", 0),
                         st.get("st_mode", 0) & 0o7777, targets.get(n, "")) for n, st in zip(names, stats, strict=True)]
        entries.sort(key=lambda e: (e.kind != "d", e.name.lower()))
        return entries

    def cat(self, path: str, limit: int) -> tuple[bytes, int]:
        """The first `limit` bytes of a file, and its whole size."""
        path = norm(path)
        size = int(self.run("filesize", path).strip())
        data = self.run("pread", path, str(min(size, limit)), "0", binary=True) if size else b""
        return data, size

    def tar_out(self, path: str) -> subprocess.Popen:
        """A folder as a tar stream on the process's stdout (names start with "./")."""
        self.used = time.time()
        return subprocess.Popen(["guestfish", f"--remote={self.pid}", "--", "tar-out", norm(path), "-"],
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=_env())

    def close(self) -> None:
        try:
            subprocess.run(["guestfish", f"--remote={self.pid}", "--", "exit"], capture_output=True, env=_env(),
                           timeout=15)
        except (OSError, subprocess.TimeoutExpired):
            pass
        if self.alive():
            try:
                os.kill(self.pid, 9)
            except OSError:
                pass


def norm(path: str) -> str:
    parts = [x for x in (path or "/").split("/") if x and x != "."]
    if ".." in parts:
        raise DiskError("no .. in paths")
    return "/" + "/".join(parts)


@dataclass
class Sessions:
    """The open sessions, at most `limit` (each is a small VM), closed after `idle_s`."""
    limit: int = 2
    idle_s: float = 300
    open: dict[str, Session] = field(default_factory=dict)
    # The daemon calls these from its executor's threads: two requests for one disk at once
    # must not start two appliances, nor change the table under each other.
    lock: threading.Lock = field(default_factory=threading.Lock)

    def get(self, disk: Path) -> Session:
        key = str(disk)
        with self.lock:
            s = self.open.get(key)
            if s and s.alive():
                s.used = time.time()
                return s
            self.open.pop(key, None)
            while len(self.open) >= self.limit:
                oldest = min(self.open, key=lambda k: self.open[k].used)
                self.open.pop(oldest).close()
            s = self.open[key] = Session(disk)
            return s

    def close_under(self, d: Path) -> None:
        """Closes the sessions on disks in a directory (a VM's, before it starts or is saved:
        a session holds its disk open, and QEMU wants it alone)."""
        with self.lock:
            for k in [k for k in self.open if Path(k).is_relative_to(d)]:
                self.open.pop(k).close()

    def reap(self) -> None:
        with self.lock:
            for k, s in list(self.open.items()):
                if time.time() - s.used > self.idle_s or not s.alive():
                    self.open.pop(k).close()

    def close_all(self) -> None:
        with self.lock:
            for s in self.open.values():
                s.close()
            self.open.clear()


# ---- diff ----------------------------------------------------------------------------------

def parse_virt_diff(text: str) -> list[dict]:
    """virt-diff --csv --time-t: a '-' line then a '+' line for the same path (then a '#'
    line naming the fields) is a change; '=' is a file whose content changed; a lone '+' or
    '-' is added or removed. Columns: op, type, mode, size, mtime, ctime, path[, target]."""
    rows = list(csv.reader(io.StringIO(text)))
    out: list[dict] = []
    i = 0

    def item(r: list[str]) -> dict:
        x = {"type": r[1], "mode": r[2], "size": int(r[3]) if r[3].strip().isdigit() else 0,
             "mtime": int(r[4]) if r[4].strip().isdigit() else 0, "path": r[6]}
        if len(r) > 7:
            x["link"] = r[7]
        return x
    while i < len(rows):
        r = rows[i]
        if not r or len(r) < 7:
            i += 1
            continue
        op = r[0]
        if op == "-" and i + 1 < len(rows) and len(rows[i + 1]) >= 7 and rows[i + 1][0] == "+" \
                and rows[i + 1][6] == r[6]:
            new, old = item(rows[i + 1]), item(r)
            fields = rows[i + 2][2:] if i + 2 < len(rows) and rows[i + 2][:1] == ["#"] else []
            out.append({**new, "op": "changed", "old_size": old["size"], "fields": fields})
            i += 3 if fields else 2
            continue
        if op in ("+", "-", "="):
            out.append({**item(r), "op": {"+": "added", "-": "removed", "=": "changed"}[op]})
        i += 1
    return out


def packages(disk: Path) -> tuple[dict[str, str], dict]:
    """{name: version-release} of the OS's packages, and what the OS is."""
    r = subprocess.run(["virt-inspector", "--format=qcow2", "-a", str(disk)], capture_output=True, text=True,
                       env=_env(), timeout=600)
    if r.returncode != 0:
        raise _fail("virt-inspector", r)
    root = ET.fromstring(r.stdout)
    os_el = root.find("operatingsystem")
    if os_el is None:
        return {}, {}
    about = {k: (os_el.findtext(k) or "") for k in ("name", "distro", "product_name", "package_format")}
    apps = {}
    for a in os_el.iter("application"):
        name = a.findtext("name") or ""
        ver = a.findtext("version") or ""
        rel = a.findtext("release") or ""
        if a.findtext("epoch") not in (None, "", "0"):
            ver = f"{a.findtext('epoch')}:{ver}"
        apps[name] = f"{ver}-{rel}" if rel else ver
    return apps, about


def diff(a: Path, b: Path, log=print) -> dict:
    """What `b` has that `a` hasn't: files (virt-diff) and packages (virt-inspector)."""
    need()
    t0 = time.time()
    log(f"comparing the files of {a} and {b} (virt-diff)")
    r = subprocess.run(["virt-diff", "--format=qcow2", "-a", str(a), "-A", str(b), "--csv", "--time-t"],
                       capture_output=True, text=True, env=_env(), timeout=3600)
    if r.returncode not in (0, 1):     # 1: there are differences
        e = _fail("virt-diff", r)
        if "operating system" in str(e):
            raise DiskError("virt-diff compares disks with an operating system on them; one of these has none")
        raise e
    files = parse_virt_diff(r.stdout)
    log(f"{len(files)} differences in {time.time() - t0:.0f} s; the packages (virt-inspector)")
    pa, about_a = packages(a)
    pb, about_b = packages(b)
    log(f"done in {time.time() - t0:.0f} s")
    return {"a": str(a), "b": str(b), **summarize(files, pa, pb), "os": about_b or about_a,
            "seconds": round(time.time() - t0, 1)}


def summarize(files: list[dict], pa: dict[str, str], pb: dict[str, str]) -> dict:
    """A diff's files and packages as the UI and the CLI show them (disks and container
    images alike): packages added, removed and changed, counts, and where the bytes went."""
    pkgs = {"added": sorted((n, v) for n, v in pb.items() if n not in pa),
            "removed": sorted((n, v) for n, v in pa.items() if n not in pb),
            "changed": sorted((n, pa[n], pb[n]) for n in pa.keys() & pb.keys() if pa[n] != pb[n])}
    counts = {op: sum(1 for f in files if f["op"] == op and f["type"] != "d") for op in ("added", "removed", "changed")}
    added_bytes = sum(f["size"] for f in files if f["op"] == "added" and f["type"] == "-")
    # Where the added bytes went, by the first two levels of the path.
    where: dict[str, int] = {}
    for f in files:
        if f["op"] == "added" and f["type"] == "-":
            top = "/".join(f["path"].split("/")[:3]) or "/"
            where[top] = where.get(top, 0) + f["size"]
    return {"files": files, "packages": pkgs, "counts": counts, "added_bytes": added_bytes,
            "where": sorted(where.items(), key=lambda x: -x[1])[:25]}


# ---- export --------------------------------------------------------------------------------

def chain_bytes(disk: Path) -> int:
    from . import disktree
    total, d = 0, disk
    while d is not None and d.exists():
        total += disktree.allocated(d)
        d = disktree.backing(d)
    return total


def export(disk: Path, out: Path, compress: bool = False, log=print) -> Path:
    """The disk with everything below it as one standalone qcow2 (no backing file)."""
    need_gb = chain_bytes(disk) / 1024 ** 3
    free = util.free_gb(out.parent)
    if free < need_gb + 1:
        raise DiskError(f"only {free} GiB free in {out.parent}; the export needs up to {need_gb:.1f} GiB")
    tmp = out.with_name(out.name + ".part")
    cmd = [util.need_qemu_img(), "convert", "-p", "-O", "qcow2", *(["-c"] if compress else []), str(disk), str(tmp)]
    log(f"flattening {disk} into {out}{' (compressed: slower, smaller)' if compress else ''}")
    t0 = time.time()
    r = subprocess.run(cmd)
    if r.returncode != 0:
        tmp.unlink(missing_ok=True)
        raise DiskError("qemu-img convert failed")
    tmp.rename(out)
    log(f"{out}: {out.stat().st_size / 1024 ** 3:.1f} GiB in {time.time() - t0:.0f} s, standalone")
    return out
