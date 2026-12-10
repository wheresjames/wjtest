"""Inside container images and containers: the file browser's ls
and cat, and what a project image adds to its desktop image.

An image is read through a container started from it that only waits (`sleep infinity`: no
session, no network, a read-only root, no mounts), each request a `docker exec` into it
(tens of milliseconds); it goes after 5 minutes unused, two at most, like diskinfo's
libguestfs sessions. A running container (a test run's) is read the same way, by exec into
it as root, without anything started. A stopped one (a run kept for a look) can't be
exec'd into: it is committed to a throwaway image (wjtest-browse:<id>, its files as they
are, the container itself untouched) and read through a container from that, as an image.
Python 3 is in every desktop image (the session's). An image without it (a run's on
image:debian:13) is listed with find and read with head (GNU find; not busybox's).

The answers are diskinfo's: Entry for ls, (data, size) for cat, and summarize()'s shape for
the diff, so the UI's browser and diff view take either.
"""

from __future__ import annotations

import json
import secrets
import subprocess
import threading
import time
from dataclasses import dataclass, field

from .. import util
from ..catalog.diskinfo import DiskError, Entry, norm, summarize

BROWSE_PREFIX = "wjtest-browse-"
BROWSE_IMAGE = "wjtest-browse"      # stopped containers' throwaway images: wjtest-browse:<id>

LS = r"""
import json, os, stat, sys
p = sys.argv[1]
try:
    names = os.listdir(p)
except NotADirectoryError:
    sys.exit("not a directory: " + p)
except FileNotFoundError:
    sys.exit("no such file or directory: " + p)
except PermissionError:
    sys.exit("permission denied: " + p)
out = []
for n in names:
    f = os.path.join(p, n)
    try:
        st = os.lstat(f)
    except OSError:
        continue
    m = st.st_mode
    k = "d" if stat.S_ISDIR(m) else "l" if stat.S_ISLNK(m) else "f" if stat.S_ISREG(m) else "o"
    link = ""
    if k == "l":
        try:
            link = os.readlink(f)
        except OSError:
            pass
    out.append([n, k, st.st_size, int(st.st_mtime), m & 0o7777, link])
print(json.dumps(out))
"""

CAT = r"""
import os, sys
p, limit = sys.argv[1], int(sys.argv[2])
if os.path.isdir(p):
    sys.exit("is a directory: " + p)
try:
    size = os.path.getsize(p)
    with open(p, "rb") as f:
        data = f.read(limit)
except FileNotFoundError:
    sys.exit("no such file or directory: " + p)
except OSError as e:
    sys.exit(str(e))
sys.stdout.buffer.write(str(size).encode() + b"\n" + data)
"""

# Every file but the kernel's and the container's own (/etc/hosts and friends are mounted
# per container): type, size, mtime, link target, path; NUL-separated (names may hold anything).
FIND = r"""
import os, stat, sys
skip = {"/proc", "/sys", "/dev", "/etc/hostname", "/etc/hosts", "/etc/resolv.conf", "/.dockerenv"}
w = sys.stdout.buffer
for root, dirs, files in os.walk("/"):
    dirs[:] = [d for d in dirs if os.path.join(root, d) not in skip and not os.path.ismount(os.path.join(root, d))]
    for n in dirs + files:
        f = os.path.join(root, n)
        if f in skip:
            continue
        try:
            st = os.lstat(f)
        except OSError:
            continue
        m = st.st_mode
        t = "d" if stat.S_ISDIR(m) else "l" if stat.S_ISLNK(m) else "-" if stat.S_ISREG(m) else "o"
        link = os.readlink(f) if t == "l" else ""
        w.write(f"{t}\t{st.st_size}\t{int(st.st_mtime)}\t{link}\t{f}".encode(errors="surrogateescape") + b"\0")
"""

# Without python3: the same answers from GNU find and coreutils. Records end in NUL, fields
# are NUL-separated: name, type (find's %y), size, mtime, mode (octal), link target.
LS_SH = r"""cd -- "$1" 2>/dev/null || { [ -e "$1" ] && echo "not a directory: $1" >&2 || echo "no such file or directory: $1" >&2; exit 1; }
exec find . -mindepth 1 -maxdepth 1 -printf '%f\0%y\0%s\0%T@\0%m\0%l\0'"""
CAT_SH = r"""[ -d "$1" ] && { echo "is a directory: $1" >&2; exit 1; }
[ -e "$1" ] || { echo "no such file or directory: $1" >&2; exit 1; }
stat -L -c %s -- "$1" && head -c "$2" -- "$1"
"""
FIND_KIND = {"d": "d", "l": "l", "f": "f"}

PKGS = "dpkg-query -W -f='${Package}\\t${Version}\\n' 2>/dev/null; true"


def _engine() -> str:
    e = util.engine()
    if not e:
        raise DiskError("no container engine (docker or podman)")
    return e


def _exec(container: str, argv: list[str], timeout: float = 60) -> bytes:
    r = subprocess.run([_engine(), "exec", "-u", "0", container, *argv], capture_output=True, timeout=timeout)
    if r.returncode != 0:
        err = r.stderr.decode(errors="replace").strip().splitlines()
        raise DiskError(err[-1] if err else f"exit {r.returncode}")
    return r.stdout


def find_entries(out: bytes) -> list[Entry]:
    """LS_SH's output as LS's entries."""
    raw = out.split(b"\0")
    entries = []
    for k in range(0, len(raw) - 5, 6):
        name, kind, size, mtime, mode, link = (x.decode(errors="replace") for x in raw[k:k + 6])
        entries.append(Entry(name, FIND_KIND.get(kind, "o"), int(size), int(float(mtime)), int(mode, 8),
                             link if kind == "l" else ""))
    return entries


def _no_python(e: DiskError) -> bool:
    """python3 isn't there: the engine says so, or (Docker, at times) only exits 127."""
    m = str(e).lower()
    return m == "exit 127" or ("python3" in m and ("not found" in m or "no such file" in m))


@dataclass
class Reader:
    """A container to read from: one started from an image (owned: removed on close), or a
    running one (exec into it, nothing to remove). temp_image: the throwaway image a stopped
    container was committed to, removed with the reader."""
    container: str
    owned: bool = False
    used: float = field(default_factory=time.time)
    temp_image: str = ""
    python: bool | None = None          # python3 in it (None: not tried yet)

    @staticmethod
    def start(image: str) -> Reader:
        name = BROWSE_PREFIX + secrets.token_hex(4)
        r = subprocess.run([_engine(), "run", "-d", "--rm", "--name", name, "--network", "none", "--read-only",
                            "--entrypoint", "sleep", image, "infinity"], capture_output=True, text=True, timeout=60)
        if r.returncode != 0:
            raise DiskError((r.stderr.strip().splitlines() or [f"could not start {image}"])[-1])
        return Reader(name, owned=True)

    def alive(self) -> bool:
        r = subprocess.run([_engine(), "inspect", "-f", "{{.State.Running}}", self.container],
                           capture_output=True, text=True)
        return r.stdout.strip() == "true"

    @staticmethod
    def stopped(container: str) -> Reader:
        """A stopped container's files, through a throwaway image of them."""
        image = f"{BROWSE_IMAGE}:{secrets.token_hex(6)}"
        r = subprocess.run([_engine(), "commit", container, image], capture_output=True, text=True, timeout=300)
        if r.returncode != 0:
            raise DiskError((r.stderr.strip().splitlines() or [f"could not read {container}"])[-1])
        try:
            reader = Reader.start(image)
        except DiskError:
            subprocess.run([_engine(), "rmi", "-f", image], capture_output=True)
            raise
        reader.temp_image = image
        return reader

    def close(self) -> None:
        if self.owned:
            subprocess.run([_engine(), "rm", "-f", self.container], capture_output=True)
        if self.temp_image:
            subprocess.run([_engine(), "rmi", "-f", self.temp_image], capture_output=True)

    def _py(self, script: str, args: list[str]) -> bytes | None:
        """python3 in the container running `script`, or None when it has no python3."""
        if self.python is False:
            return None
        try:
            out = _exec(self.container, ["python3", "-c", script, *args])
        except DiskError as e:
            if self.python is None and _no_python(e):
                self.python = False
                return None
            raise
        self.python = True
        return out

    def ls(self, path: str) -> list[Entry]:
        self.used = time.time()
        out = self._py(LS, [norm(path)])
        if out is not None:
            entries = [Entry(*r) for r in json.loads(out)]
        else:
            entries = find_entries(_exec(self.container, ["sh", "-c", LS_SH, "ls", norm(path)]))
        entries.sort(key=lambda e: (e.kind != "d", e.name.lower()))
        return entries

    def cat(self, path: str, limit: int) -> tuple[bytes, int]:
        self.used = time.time()
        out = self._py(CAT, [norm(path), str(limit)])
        if out is None:
            out = _exec(self.container, ["sh", "-c", CAT_SH, "cat", norm(path), str(limit)])
        head, _, data = out.partition(b"\n")
        return data, int(head)

    def tar_out(self, path: str) -> subprocess.Popen:
        """A folder as a tar stream on the process's stdout (names start with its own name)."""
        self.used = time.time()
        return subprocess.Popen([_engine(), "cp", f"{self.container}:{norm(path)}", "-"],
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE)

    def files(self) -> dict[str, dict]:
        self.used = time.time()
        out = {}
        for rec in _exec(self.container, ["python3", "-c", FIND], timeout=300).split(b"\0"):
            if not rec:
                continue
            t, size, mtime, link, path = rec.decode(errors="replace").split("\t", 4)
            out[path] = {"type": t, "size": int(size), "mtime": int(mtime), "path": path, **({"link": link} if link else {})}
        return out

    def packages(self) -> dict[str, str]:
        self.used = time.time()
        lines = _exec(self.container, ["sh", "-c", PKGS]).decode(errors="replace").splitlines()
        return dict(x.split("\t", 1) for x in lines if "\t" in x)

    def os_name(self) -> dict:
        try:
            text = _exec(self.container, ["cat", "/etc/os-release"]).decode(errors="replace")
        except DiskError:
            return {}
        kv = dict(x.split("=", 1) for x in text.splitlines() if "=" in x)
        unq = lambda v: v.strip().strip('"')  # noqa: E731
        return {"name": unq(kv.get("NAME", "")), "distro": unq(kv.get("ID", "")),
                "product_name": unq(kv.get("PRETTY_NAME", ""))}


def compare(a: dict[str, dict], b: dict[str, dict]) -> list[dict]:
    """What b has that a hasn't, in diskinfo.parse_virt_diff's shape: added, removed, and
    changed (by type, size, mtime or link target: contents aren't read)."""
    out = []
    for p in sorted(a.keys() | b.keys()):
        x, y = a.get(p), b.get(p)
        if x is None:
            out.append({**y, "op": "added"})
        elif y is None:
            out.append({**x, "op": "removed"})
        else:
            fields = [k for k in ("type", "size", "mtime", "link") if x.get(k) != y.get(k)]
            if y["type"] == "d" and fields == ["mtime"]:
                continue          # a directory whose entries changed: they show themselves
            if fields:
                out.append({**y, "op": "changed", "old_size": x["size"], "fields": fields})
    return out


@dataclass
class Readers:
    """The open readers by image (or running container): two at most, idle ones closed."""
    limit: int = 2
    idle_s: float = 300
    open: dict[str, Reader] = field(default_factory=dict)
    lock: threading.Lock = field(default_factory=threading.Lock)

    def image(self, image: str) -> Reader:
        with self.lock:
            r = self.open.get(image)
            if r and r.alive():
                r.used = time.time()
                return r
            self.open.pop(image, None)
            while len(self.open) >= self.limit:
                oldest = min(self.open, key=lambda k: self.open[k].used)
                self.open.pop(oldest).close()
            r = self.open[image] = Reader.start(image)
            return r

    @staticmethod
    def running(container: str) -> Reader:
        return Reader(container)

    def container(self, name: str) -> Reader:
        """A container of wjtest's, running (exec into it) or stopped (through an image of it,
        kept open like an image's reader: until it's started again, or unused for a while)."""
        r = subprocess.run([_engine(), "inspect", "-f", "{{.State.Running}} {{.State.FinishedAt}}", name],
                           capture_output=True, text=True)
        if r.returncode != 0:
            raise DiskError(f"no container {name}")
        up, _, finished = r.stdout.strip().partition(" ")
        if up == "true":
            return Reader(name)
        key = f"stopped:{name}:{finished}"
        with self.lock:
            x = self.open.get(key)
            if x and x.alive():
                x.used = time.time()
                return x
            if x:
                self.open.pop(key).close()
            for k in [k for k in self.open if k.startswith(f"stopped:{name}:")]:
                self.open.pop(k).close()      # an older look at it (started and stopped since)
            while len(self.open) >= self.limit:
                oldest = min(self.open, key=lambda k: self.open[k].used)
                self.open.pop(oldest).close()
            x = self.open[key] = Reader.stopped(name)
            return x

    def reap(self) -> None:
        with self.lock:
            for k, r in list(self.open.items()):
                if time.time() - r.used > self.idle_s or not r.alive():
                    self.open.pop(k).close()

    def close_all(self) -> None:
        with self.lock:
            for r in self.open.values():
                r.close()
            self.open.clear()


def leftovers() -> None:
    """Browse containers a stopped daemon left (they only sleep; --rm removes them once stopped)."""
    e = util.engine()
    if not e:
        return
    out = subprocess.run([e, "ps", "-q", "--filter", f"name=^{BROWSE_PREFIX}"], capture_output=True, text=True).stdout.split()
    if out:
        subprocess.run([e, "rm", "-f", *out], capture_output=True)
    imgs = subprocess.run([e, "images", "-q", BROWSE_IMAGE], capture_output=True, text=True).stdout.split()
    if imgs:
        subprocess.run([e, "rmi", "-f", *imgs], capture_output=True)


def diff(readers: Readers, base: str, image: str) -> dict:
    """What `image` adds to `base` (a project image to its desktop image): files and packages."""
    t0 = time.time()
    ra, rb = readers.image(base), readers.image(image)
    files = compare(ra.files(), rb.files())
    return {"a": base, "b": image, **summarize(files, ra.packages(), rb.packages()), "os": rb.os_name(),
            "seconds": round(time.time() - t0, 1)}
