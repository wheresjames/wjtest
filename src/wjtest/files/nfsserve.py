"""A folder of this computer served over NFSv3 (RFC 1813) and its MOUNT protocol, for macOS's
own NFS client (mount_nfs) in a macOS VM: wjtest term --map nfs (sshmap.py). Reached like the
WebDAV server, on a socket of this computer forwarded into the VM, both programs on that one TCP
port (mount_nfs -o port=P,mountport=P: no portmapper, no lock manager: locallocks).

Why NFS as well as WebDAV: macOS's WebDAV client never asks the server again about a file that
was once memory-mapped (its kernel keeps the file "open"), so a file changed here reads in the
VM as its old contents, padded with zeros to the new size, until it's unmounted. Its NFS client
checks a file's attributes when it's opened and drops what it had cached when they changed.
Three things keep what it reads whole while files change here: a handle names a file, not a
path, and an old one reads the file it named, kept open, rather than going STALE (Handles); a
read gives no more than the size the VM was last told (its client fills the rest of a larger
one with zeros); a file whose size changed within one tick of this computer's clock is given a
later mtime.

The folder's rules are davserve.py's (its Folder): a path is put together again under the
folder, a symlink that stays inside is served as what it leads to, one that leads out is
refused or left out of listings; macOS's own files (._*, .DS_Store) are kept in memory for the
session, never written to the folder. Files are owned, as the VM sees them, by whoever asks (the
uid and gid of AUTH_SYS, never root's). Requests are answered one at a time across connections (one lock).
"""

from __future__ import annotations

import collections
import contextlib
import errno
import os
import posixpath
import secrets
import stat
import struct
import time

from .davserve import MAX_VIRTUAL, MAX_VIRTUAL_ALL, Folder, Outside, virtual

NFS_PROG, MOUNT_PROG = 100003, 100005
MAX_RECORD = 4 * 1024 * 1024 + 64 * 1024     # one request (a write of up to IO_MAX, and its header)
LOG = os.environ.get("WJTEST_NFS_LOG", "")
IO_MAX = 1024 * 1024                          # rtmax / wtmax
DIR_PREF = 64 * 1024
FDS_KEPT = 64                                 # files kept open: those the VM was last told of

# nfsstat3
OK, PERM, NOENT, IO, ACCES, EXIST, XDEV, NOTDIR, ISDIR, INVAL, FBIG, NOSPC, ROFS = 0, 1, 2, 5, 13, 17, 18, 20, 21, 22, 27, 28, 30
NAMETOOLONG, NOTEMPTY, STALE, BADHANDLE, NOTSUPP, SERVERFAULT = 63, 66, 70, 10001, 10004, 10006
ERRNO = {errno.EPERM: PERM, errno.ENOENT: NOENT, errno.EACCES: ACCES, errno.EEXIST: EXIST, errno.EXDEV: XDEV,
         errno.ENOTDIR: NOTDIR, errno.EISDIR: ISDIR, errno.EINVAL: INVAL, errno.EFBIG: FBIG, errno.ENOSPC: NOSPC,
         errno.EROFS: ROFS, errno.ENAMETOOLONG: NAMETOOLONG, errno.ENOTEMPTY: NOTEMPTY}
# ftype3
REG, DIR = 1, 2
# ACCESS3 bits
A_READ, A_LOOKUP, A_MODIFY, A_EXTEND, A_DELETE, A_EXECUTE = 1, 2, 4, 8, 16, 32


class Garbage(Exception):
    """A request that doesn't decode."""


class Fail(Exception):
    """An NFS error status for the reply."""

    def __init__(self, status: int):
        super().__init__(status)
        self.status = status


# ---- XDR ------------------------------------------------------------------------------------------

class Reader:
    def __init__(self, data: bytes, at: int = 0):
        self.b, self.i = data, at

    def take(self, n: int) -> bytes:
        if n < 0 or self.i + n > len(self.b):
            raise Garbage("short")
        v = self.b[self.i:self.i + n]
        self.i += n
        return v

    def u32(self) -> int:
        return struct.unpack(">I", self.take(4))[0]

    def u64(self) -> int:
        return struct.unpack(">Q", self.take(8))[0]

    def opaque(self, limit: int = MAX_RECORD) -> bytes:
        n = self.u32()
        if n > limit:
            raise Garbage("too long")
        v = self.take(n)
        self.take((-n) % 4)
        return v

    def name(self) -> str:
        return self.opaque(1024).decode("utf-8", "surrogateescape")


class Writer:
    def __init__(self):
        self.parts: list[bytes] = []

    def u32(self, v: int) -> Writer:
        self.parts.append(struct.pack(">I", v & 0xFFFFFFFF))
        return self

    def u64(self, v: int) -> Writer:
        self.parts.append(struct.pack(">Q", v & 0xFFFFFFFFFFFFFFFF))
        return self

    def raw(self, b: bytes) -> Writer:
        self.parts.append(b)
        return self

    def opaque(self, b: bytes) -> Writer:
        self.u32(len(b))
        self.parts.append(b + b"\0" * ((-len(b)) % 4))
        return self

    def bytes(self) -> bytes:
        return b"".join(self.parts)


# ---- file handles: a number for each path, and this session's secret ------------------------------

class Handles:
    """A handle names a file: a path, and for a regular file which one (device and inode) it was
    when the handle was given out. A file saved over here (written beside it, renamed over it)
    is another file with another handle, so the VM caches it afresh: with one handle for both,
    macOS's client keeps what it cached of the old one and reads only the new one's tail. The
    old handle still reads the old file (kept open, Server.fds) until the VM looks the name up
    again (its folder's attributes, each second); a handle never goes STALE under it, which its
    client would fail an open with ("Stale NFS file handle")."""

    def __init__(self, ident=lambda p: None):
        self.secret = secrets.token_bytes(8)
        self.ident = ident                  # path -> (dev, ino) of the regular file there, or None
        self.by_id: dict[int, tuple[str, object]] = {1: ("/", None)}
        self.by_pk: dict[tuple[str, object], int] = {("/", None): 1}
        self.next = 2
        self.key = None                     # the file of the handle last resolved (path())
        self.last = ""                      # the path the last call was about (WJTEST_NFS_LOG)
        self.note = ""                      # and what it said of it (WJTEST_NFS_LOG)

    def now(self, path: str):
        try:
            return self.ident(path)
        except (OSError, Outside):
            return None

    def number(self, path: str, key=None) -> int:
        n = self.by_pk.get((path, key))
        if n is None:
            n, self.next = self.next, self.next + 1
            self.by_id[n], self.by_pk[(path, key)] = (path, key), n
        return n

    def fh(self, path: str) -> bytes:
        """The handle of what's at path now."""
        return struct.pack(">Q", self.number(path, self.now(path))) + self.secret

    def path(self, fh: bytes) -> str:
        if len(fh) != 16:
            raise Fail(BADHANDLE)
        if fh[8:] != self.secret:
            raise Fail(STALE)             # an earlier session's
        p, self.key = self.by_id.get(struct.unpack(">Q", fh[:8])[0], (None, None))
        if p is None:
            raise Fail(STALE)
        self.last = p
        return p

    def moved(self, src: str, dst: str) -> None:
        """src and everything under it is at dst now: their handles follow."""
        for (p, k), n in list(self.by_pk.items()):
            if p == src or p.startswith(src + "/"):
                q = dst + p[len(src):]
                del self.by_pk[(p, k)]
                self.by_id[n], self.by_pk[(q, k)] = (q, k), n


# ---- the server -----------------------------------------------------------------------------------

class Server:
    def __init__(self, folder: Folder):
        self.f = folder
        self.h = Handles(self._ident)
        self.verf = secrets.token_bytes(8)          # the write verifier: new for each session
        self.started = time.time()
        self.mem_times: dict[str, float] = {}
        # (dev, ino) -> (its real mtime, the size it had, the nanoseconds added): mtime_ns.
        self.mtimes: dict[tuple[int, int], tuple[int, tuple, int]] = {}
        # (dev, ino) -> the size and attributes last told the VM of that file (p_read), and the
        # file kept open (the last FDS_KEPT told of): what an old handle reads.
        self.told: dict[tuple[int, int], tuple[int, bytes]] = {}
        self.fds: collections.OrderedDict[tuple[int, int], int] = collections.OrderedDict()
        # Who owns every file, as the VM sees it: the VM's user, as its calls say (AUTH_SYS);
        # never root's (Spotlight asks as root, and the client keeps what it was told). Until
        # one asks: macOS's first user (501, staff).
        self.uid, self.gid = 501, 20

    # ---- what a path is ----
    def _ident(self, p: str):
        if virtual(p):
            return None
        st = os.stat(self.f.followed(p))
        return (st.st_dev, st.st_ino) if stat.S_ISREG(st.st_mode) else None

    def handle(self, fh: bytes) -> tuple[str, os.stat_result | None, bool]:
        """A handle's path, its file's os.stat (None: in memory), and whether that file is no
        longer at the path (saved over here: then it's read from the copy kept open)."""
        p = self.h.path(fh)
        k = self.h.key
        if k is None:
            return p, self.stat(p), False
        try:
            st = os.stat(self.f.followed(p))
            if (st.st_dev, st.st_ino) == k:
                return p, st, False
        except (OSError, Outside):
            pass
        fd = self.fds.get(k)
        if fd is None:
            raise Fail(STALE)
        return p, os.fstat(fd), True

    def mine(self, fh: bytes) -> str:
        """The path of a handle to be written through: STALE when its file has been saved over
        here since (what the VM writes would go to a file no longer there)."""
        p, _, gone = self.handle(fh)
        if gone:
            raise Fail(STALE)
        return p

    def stat(self, p: str) -> os.stat_result | None:
        """os.stat of a path of the folder (through a link that stays inside), or None for an
        in-memory file; FileNotFoundError, Outside."""
        if virtual(p):
            if p in self.f.mem:
                return None
            raise FileNotFoundError(p)
        return os.stat(self.f.followed(p))

    def fattr(self, p: str, st: os.stat_result | None = None, *, have: bool = False) -> bytes:
        w = Writer()
        if not have:
            st = self.stat(p)
        if st is None:
            size = len(self.f.mem[p])
            t = self.mem_times.get(p, self.started)
            w.u32(REG).u32(0o644).u32(1).u32(self.uid).u32(self.gid).u64(size).u64(size).u32(0).u32(0)
            w.u64(1).u64(self.h.number(p))
            for _ in range(3):
                w.u32(int(t)).u32(int((t % 1) * 1e9))
            return w.bytes()
        kind = DIR if stat.S_ISDIR(st.st_mode) else REG
        mtime = self.mtime_ns(st)
        if LOG and p == self.h.last:
            self.h.note += f" size={st.st_size} mtime={mtime}"
        w.u32(kind).u32(st.st_mode & 0o7777).u32(max(st.st_nlink, 1) if kind == REG else 2).u32(self.uid).u32(self.gid)
        w.u64(0 if kind == DIR else st.st_size).u64(st.st_blocks * 512).u32(0).u32(0)
        w.u64(1).u64(self.h.number(p, (st.st_dev, st.st_ino) if stat.S_ISREG(st.st_mode) else None))   # its handle's
        for ns in (st.st_atime_ns, mtime, st.st_ctime_ns):
            w.u32(ns // 1_000_000_000).u32(ns % 1_000_000_000)
        if stat.S_ISREG(st.st_mode):
            self.tell(p, st, w.bytes())
        return w.bytes()

    def tell(self, p: str, st: os.stat_result, attrs: bytes) -> None:
        """The VM is told these attributes of p's file: what it reads of it (p_read) is no more
        than that size, until it's told others; the file is kept open (its handle reads it after
        it's saved over)."""
        k = (st.st_dev, st.st_ino)
        self.told[k] = (st.st_size, attrs)
        if k in self.fds:
            self.fds.move_to_end(k)
            return
        try:
            fd = os.open(self.f.followed(p), os.O_RDONLY | os.O_NONBLOCK)
        except (OSError, Outside):
            return
        st2 = os.fstat(fd)
        if (st2.st_dev, st2.st_ino) != k:
            os.close(fd)                    # another file's there already
            return
        self.fds[k] = fd
        while len(self.fds) > FDS_KEPT:
            os.close(self.fds.popitem(last=False)[1])

    def close(self) -> None:
        while self.fds:
            os.close(self.fds.popitem()[1])

    def mtime_ns(self, st: os.stat_result) -> int:
        """The mtime to give the VM: the file's, a nanosecond later for each time its size was
        seen to change while its mtime didn't. This computer's clock moves on a few times a
        millisecond, so a file written to again soon after can keep its mtime, and macOS's
        client trusts what it cached while the mtime stays."""
        k, now = (st.st_dev, st.st_ino), (st.st_size, st.st_nlink if stat.S_ISDIR(st.st_mode) else 1)
        real, was, bump = self.mtimes.get(k, (None, None, 0))
        if real != st.st_mtime_ns:
            real, was, bump = st.st_mtime_ns, now, 0
        elif was != now:
            was, bump = now, bump + 1
        self.mtimes[k] = (real, was, bump)
        return real + bump

    def post(self, p: str) -> bytes:
        """post_op_attr: the attributes, or none when they can't be had."""
        try:
            return b"\0\0\0\1" + self.fattr(p)
        except (OSError, Outside, KeyError):
            return b"\0\0\0\0"

    def wcc(self, p: str) -> bytes:
        return b"\0\0\0\0" + self.post(p)            # no pre-operation attributes

    def child(self, dirp: str, name: str) -> str:
        if not name or name in (".", "..") or "/" in name or "\0" in name:
            raise Fail(NOENT if name in (".", "..") else INVAL)
        if len(name.encode("utf-8", "surrogateescape")) > 255:
            raise Fail(NAMETOOLONG)
        return self.f.norm(posixpath.join(dirp, name))

    def is_dir(self, p: str) -> bool:
        st = self.stat(p)
        return st is not None and stat.S_ISDIR(st.st_mode)

    def mem_room(self, key: str, size: int) -> bool:
        used = sum(len(v) for k, v in self.f.mem.items() if k != key)
        return size <= MAX_VIRTUAL and used + size <= MAX_VIRTUAL_ALL

    # ---- one RPC call ----
    def call(self, rec: bytes) -> bytes | None:
        """The reply to one RPC message (None: not a call)."""
        r = Reader(rec)
        try:
            xid, mtype = r.u32(), r.u32()
        except Garbage:
            return None
        if mtype != 0:
            return None
        head = Writer().u32(xid).u32(1)
        try:
            rpcvers, prog, vers, proc = r.u32(), r.u32(), r.u32(), r.u32()
            flavor, cred = r.u32(), r.opaque(400)
            r.u32(), r.opaque(400)                          # the verifier
        except Garbage:
            return head.u32(0).u32(0).u32(0).u32(4).bytes()      # GARBAGE_ARGS
        if rpcvers != 2:
            return head.u32(1).u32(0).u32(2).u32(2).bytes()      # MSG_DENIED, RPC_MISMATCH 2..2
        self.h.last = self.h.note = ""
        if flavor == 1:                                      # AUTH_SYS: stamp, machine, uid, gid, gids
            with contextlib.suppress(Garbage):
                c = Reader(cred)
                c.u32(), c.opaque(255)
                uid, gid = c.u32(), c.u32()
                if uid != 0:
                    self.uid, self.gid = uid, gid
        ok = head.u32(0).u32(0).u32(0)                       # accepted, verifier AUTH_NONE (empty)
        if prog not in (NFS_PROG, MOUNT_PROG):
            return ok.u32(1).bytes()                         # PROG_UNAVAIL
        if vers != 3:
            return ok.u32(2).u32(3).u32(3).bytes()           # PROG_MISMATCH 3..3
        table = NFS if prog == NFS_PROG else MOUNT
        fn = table.get(proc)
        if fn is None:
            return ok.u32(3).bytes()                         # PROC_UNAVAIL
        try:
            body = fn(self, r)
        except Garbage:
            return ok.u32(4).bytes()
        if LOG:
            # WJTEST_NFS_LOG=<file>: each call, its status and the path it was about (debugging).
            with open(LOG, "a") as f:
                f.write(f"{'nfs' if prog == NFS_PROG else 'mount'} {proc} {self.h.last!r} -> "
                        f"{struct.unpack('>I', body[:4])[0] if len(body) >= 4 else '-'}{self.h.note}\n")
        return ok.u32(0).raw(body).bytes()

    def nfs(self, proc: int, r: Reader, run) -> bytes:
        """An NFS procedure's reply: its status and results, or its failure's (FAIL_BODY)."""
        try:
            return b"\0\0\0\0" + run()
        except Garbage:
            raise
        except Fail as e:
            status = e.status
        except Outside:
            status = ACCES
        except (KeyError, FileNotFoundError):
            status = NOENT
        except OSError as e:
            status = ERRNO.get(e.errno or 0, IO)
        except Exception:                                   # noqa: BLE001 (a fault here, not the VM's)
            status = SERVERFAULT
        return struct.pack(">I", status) + FAIL_BODY.get(proc, b"")


# Each procedure's results after a failure: its post_op_attr / wcc_data slots, all empty.
_N = b"\0\0\0\0"
FAIL_BODY = {2: _N * 2, 3: _N, 4: _N, 5: _N, 6: _N, 7: _N * 2, 8: _N * 2, 9: _N * 2, 10: _N * 2, 11: _N * 2,
             12: _N * 2, 13: _N * 2, 14: _N * 4, 15: _N * 3, 16: _N, 17: _N, 18: _N, 19: _N, 20: _N, 21: _N * 2}


def _sattr(r: Reader) -> dict:
    """sattr3: what's to be set ({mode, size, atime, mtime}; times: nanoseconds, or "now")."""
    out: dict = {}
    if r.u32():
        out["mode"] = r.u32() & 0o7777
    if r.u32():
        r.u32()                                             # uid: not ours to change
    if r.u32():
        r.u32()                                             # gid
    if r.u32():
        out["size"] = r.u64()
    for k in ("atime", "mtime"):
        how = r.u32()
        if how == 1:
            out[k] = "now"
        elif how == 2:
            s, ns = r.u32(), r.u32()
            out[k] = s * 1_000_000_000 + ns
    return out


def _apply(srv: Server, p: str, a: dict) -> None:
    if virtual(p):
        if "size" in a:
            data = srv.f.mem[p]
            if not srv.mem_room(p, a["size"]):
                raise Fail(NOSPC)
            srv.f.mem[p] = data[:a["size"]] + b"\0" * max(a["size"] - len(data), 0)
        if "mtime" in a:
            srv.mem_times[p] = time.time() if a["mtime"] == "now" else a["mtime"] / 1e9
        return
    h = srv.f.followed(p)
    if "mode" in a:
        os.chmod(h, a["mode"])
    if "size" in a:
        os.truncate(h, a["size"])
    if "atime" in a or "mtime" in a:
        # In nanoseconds: what isn't set stays exactly as it was (a float of seconds would move
        # an mtime by up to a few hundred nanoseconds, and builds here would see it changed).
        st = os.stat(h)
        now = time.time_ns()
        at = a.get("atime", st.st_atime_ns)
        mt = a.get("mtime", st.st_mtime_ns)
        os.utime(h, ns=(now if at == "now" else at, now if mt == "now" else mt))


# ---- NFSv3 procedures: each reads its arguments, returns its results after the status ----------

def p_null(srv, r):
    return b""


def p_getattr(srv, r):
    fh = r.opaque(64)

    def run():
        p, st, _ = srv.handle(fh)
        return srv.fattr(p, st, have=True)
    return srv.nfs(1, r, run)


def p_setattr(srv, r):
    fh = r.opaque(64)
    a = _sattr(r)
    if r.u32():
        r.u32(), r.u32()                                    # guard: ctime (not checked)

    def run():
        p = srv.mine(fh)
        _apply(srv, p, a)
        return srv.wcc(p)
    return srv.nfs(2, r, run)


def p_lookup(srv, r):
    fh, name = r.opaque(64), r.name()

    def run():
        d = srv.h.path(fh)
        if not srv.is_dir(d):
            raise Fail(NOTDIR)
        p = srv.child(d, name)
        attr = srv.fattr(p)
        return Writer().opaque(srv.h.fh(p)).raw(b"\0\0\0\1" + attr).raw(srv.post(d)).bytes()
    return srv.nfs(3, r, run)


def p_access(srv, r):
    fh, want = r.opaque(64), r.u32()

    def run():
        p, st, _ = srv.handle(fh)
        mode = 0o644 if st is None else st.st_mode
        dirp = st is not None and stat.S_ISDIR(mode)
        got = 0
        if mode & 0o400:
            got |= A_READ | (A_LOOKUP if dirp else 0)
        if mode & 0o200:
            got |= A_MODIFY | A_EXTEND | (A_DELETE if dirp else 0)
        if mode & 0o100:
            got |= A_LOOKUP if dirp else A_EXECUTE
        return b"\0\0\0\1" + srv.fattr(p, st, have=True) + struct.pack(">I", want & got)
    return srv.nfs(4, r, run)


def p_readlink(srv, r):
    r.opaque(64)
    return srv.nfs(5, r, lambda: (_ for _ in ()).throw(Fail(INVAL)))     # no links: they're served as what they lead to


def p_read(srv, r):
    fh, off, count = r.opaque(64), r.u64(), min(r.u32(), IO_MAX)

    def run():
        p, st, _ = srv.handle(fh)
        if st is None:
            data = srv.f.mem[p][off:off + count]
            eof = off + len(data) >= len(srv.f.mem[p])
            return Writer().raw(srv.post(p)).u32(len(data)).u32(1 if eof else 0).opaque(data).bytes()
        if stat.S_ISDIR(st.st_mode):
            raise Fail(ISDIR)
        # The handle's file (kept open, when it's been saved over here since), no more of it
        # than the size the VM was last told, and the attributes it was told: macOS's client
        # keeps a read's data only up to the size it knew when it asked, takes the reply's
        # (larger) size, and fills the rest with zeros. It's told the file as it is when it
        # next asks (each time it's opened). One that shrank in place reads as it is.
        k = (st.st_dev, st.st_ino)
        fd = srv.fds.get(k)
        mine = fd is None
        if mine:
            fd = os.open(srv.f.followed(p), os.O_RDONLY | os.O_NONBLOCK)
        try:
            now = os.fstat(fd)
            if (now.st_dev, now.st_ino) != k:
                raise Fail(STALE)                       # saved over in the moment since
            size, attrs = srv.told.get(k, (None, b""))
            if size is None or size > now.st_size:
                size, attrs = now.st_size, srv.fattr(p, now, have=True)
            want = max(min(count, size - off), 0)
            data = os.pread(fd, want, off)
        finally:
            if mine:
                os.close(fd)
        eof = off + len(data) >= size or len(data) < want
        if LOG:
            srv.h.note += f" read {off}+{count}: {len(data)}{' eof' if eof else ''} of {now.st_size}"
        return Writer().u32(1).raw(attrs).u32(len(data)).u32(1 if eof else 0).opaque(data).bytes()
    return srv.nfs(6, r, run)


def p_write(srv, r):
    fh, off, count, _stable = r.opaque(64), r.u64(), r.u32(), r.u32()
    data = r.opaque(IO_MAX + 4096)[:count]

    def run():
        p = srv.mine(fh)
        if virtual(p):
            cur = srv.f.mem[p]
            end = off + len(data)
            if not srv.mem_room(p, max(end, len(cur))):
                raise Fail(NOSPC)
            srv.f.mem[p] = cur[:off] + b"\0" * max(off - len(cur), 0) + data + cur[end:]
            srv.mem_times[p] = time.time()
        else:
            h = srv.f.followed(p)
            if os.path.isdir(h):
                raise Fail(ISDIR)
            fd = os.open(h, os.O_WRONLY)
            try:
                os.pwrite(fd, data, off)
            finally:
                os.close(fd)
        return Writer().raw(srv.wcc(p)).u32(len(data)).u32(2).raw(srv.verf).bytes()     # FILE_SYNC
    return srv.nfs(7, r, run)


def _made(srv, d: str, p: str) -> bytes:
    """post_op_fh3, post_op_attr and the folder's wcc_data, for something just made."""
    return Writer().u32(1).opaque(srv.h.fh(p)).raw(srv.post(p)).raw(srv.wcc(d)).bytes()


def p_create(srv, r):
    fh, name, how = r.opaque(64), r.name(), r.u32()
    if how in (0, 1):
        a = _sattr(r)
    else:
        r.take(8)                                           # EXCLUSIVE's verifier: O_EXCL instead
        a = {}

    def run():
        d = srv.h.path(fh)
        if not srv.is_dir(d):
            raise Fail(NOTDIR)
        p = srv.child(d, name)
        if virtual(p):
            if p in srv.f.mem and how != 0:
                raise Fail(EXIST)
            if p not in srv.f.mem or "size" in a:
                if not srv.mem_room(p, 0):
                    raise Fail(NOSPC)
                srv.f.mem[p] = b""
            srv.mem_times[p] = time.time()
            return _made(srv, d, p)
        h = srv.f.itself(p)
        flags = os.O_WRONLY | os.O_CREAT | (0 if how == 0 else os.O_EXCL)
        fd = os.open(h, flags, a.get("mode", 0o644))
        os.close(fd)
        rest = {k: v for k, v in a.items() if k != "mode"}
        if rest:
            _apply(srv, p, rest)
        return _made(srv, d, p)
    return srv.nfs(8, r, run)


def p_mkdir(srv, r):
    fh, name = r.opaque(64), r.name()
    a = _sattr(r)

    def run():
        d = srv.h.path(fh)
        p = srv.child(d, name)
        if virtual(p):
            raise Fail(ACCES)
        os.mkdir(srv.f.itself(p), a.get("mode", 0o755))
        return _made(srv, d, p)
    return srv.nfs(9, r, run)


def p_notsupp(proc):
    def fn(srv, r):
        r.i = len(r.b)                                      # its arguments: not needed
        return srv.nfs(proc, r, lambda: (_ for _ in ()).throw(Fail(NOTSUPP)))
    return fn


def p_remove(srv, r, rmdir: bool = False):
    fh, name = r.opaque(64), r.name()

    def run():
        d = srv.h.path(fh)
        p = srv.child(d, name)
        if virtual(p):
            if srv.f.mem.pop(p, None) is None:
                raise Fail(NOENT)
            srv.mem_times.pop(p, None)
            return srv.wcc(d)
        h = srv.f.itself(p)
        if rmdir:
            os.rmdir(h)
            for k in [k for k in srv.f.mem if k.startswith(p + "/")]:
                del srv.f.mem[k]
        else:
            if os.path.isdir(h) and not os.path.islink(h):
                raise Fail(ISDIR)
            os.unlink(h)
            srv.f.mem.pop(posixpath.join(d, "._" + name), None)
        return srv.wcc(d)
    return srv.nfs(13 if rmdir else 12, r, run)


def p_rename(srv, r):
    f_fh, f_name, t_fh, t_name = r.opaque(64), r.name(), r.opaque(64), r.name()

    def run():
        fd_, td = srv.h.path(f_fh), srv.h.path(t_fh)
        src, dst = srv.child(fd_, f_name), srv.child(td, t_name)
        if virtual(src) or virtual(dst):
            if src not in srv.f.mem:
                raise Fail(NOENT)
            if not virtual(dst):
                raise Fail(ACCES)                       # macOS's own files stay in memory
            srv.f.mem[dst] = srv.f.mem.pop(src)
            srv.mem_times[dst] = srv.mem_times.pop(src, time.time())
        else:
            os.rename(srv.f.itself(src), srv.f.itself(dst))
            for k in [k for k in srv.f.mem if k.startswith(src + "/")]:
                srv.f.mem[dst + k[len(src):]] = srv.f.mem.pop(k)
        srv.h.moved(src, dst)
        return srv.wcc(fd_) + srv.wcc(td)
    return srv.nfs(14, r, run)


def _entries(srv, d: str) -> list[tuple[str, str]]:
    """(name, path) of what a folder holds, as the VM sees it: links out of the folder and to
    nothing left out, macOS's own files from memory."""
    out = [(".", d), ("..", srv.f.norm(posixpath.dirname(d)) if d != "/" else "/")]
    for name in sorted(os.listdir(srv.f.followed(d))):
        p = srv.f.norm(posixpath.join(d, name))
        if virtual(p) or "\n" in name:
            continue
        try:
            srv.f.followed(p)
            os.stat(srv.f.host(p))
        except (Outside, OSError):
            continue
        out.append((name, p))
    out += [(posixpath.basename(k), k) for k in sorted(srv.f.mem) if posixpath.dirname(k) == d]
    return out


def _readdir(srv, r, plus: bool):
    fh, cookie, _verf = r.opaque(64), r.u64(), r.take(8)
    if plus:
        r.u32()                                             # dircount
    limit = min(r.u32(), DIR_PREF * 4)

    def run():
        d = srv.h.path(fh)
        if not srv.is_dir(d):
            raise Fail(NOTDIR)
        items = _entries(srv, d)
        w = Writer().raw(srv.post(d)).raw(b"\0" * 8)       # cookieverf: not used
        used, k = 120, cookie
        while k < len(items):
            name, p = items[k]
            e = Writer().u32(1)
            e.u64(srv.h.number(p, srv.h.now(p))).opaque(name.encode("utf-8", "surrogateescape")).u64(k + 1)
            if plus:
                e.raw(srv.post(p))
                if name in (".", ".."):
                    e.u32(0)
                else:
                    e.u32(1).opaque(srv.h.fh(p))
            b = e.bytes()
            if used + len(b) > limit:
                if k == cookie:
                    raise Fail(10005)                      # TOOSMALL
                break
            w.raw(b)
            used += len(b)
            k += 1
        return w.u32(0).u32(1 if k >= len(items) else 0).bytes()
    return srv.nfs(17 if plus else 16, r, run)


def p_fsstat(srv, r):
    fh = r.opaque(64)

    def run():
        p = srv.h.path(fh)
        v = os.statvfs(srv.f.root)
        return (Writer().raw(srv.post(p)).u64(v.f_blocks * v.f_frsize).u64(v.f_bfree * v.f_frsize)
                .u64(v.f_bavail * v.f_frsize).u64(v.f_files).u64(v.f_ffree).u64(v.f_favail).u32(0).bytes())
    return srv.nfs(18, r, run)


def p_fsinfo(srv, r):
    fh = r.opaque(64)

    def run():
        p = srv.h.path(fh)
        return (Writer().raw(srv.post(p)).u32(IO_MAX).u32(65536).u32(4096).u32(IO_MAX).u32(65536).u32(4096)
                .u32(DIR_PREF).u64((1 << 63) - 1).u32(0).u32(1).u32(0x0008 | 0x0010).bytes())   # HOMOGENEOUS, CANSETTIME
    return srv.nfs(19, r, run)


def p_pathconf(srv, r):
    fh = r.opaque(64)

    def run():
        p = srv.h.path(fh)
        return Writer().raw(srv.post(p)).u32(1).u32(255).u32(1).u32(1).u32(0).u32(1).bytes()
    return srv.nfs(20, r, run)


def p_commit(srv, r):
    fh = r.opaque(64)
    r.u64(), r.u32()

    def run():
        p = srv.mine(fh)
        return srv.wcc(p) + srv.verf
    return srv.nfs(21, r, run)


NFS = {0: p_null, 1: p_getattr, 2: p_setattr, 3: p_lookup, 4: p_access, 5: p_readlink, 6: p_read, 7: p_write,
       8: p_create, 9: p_mkdir, 10: p_notsupp(10), 11: p_notsupp(11), 12: p_remove,
       13: lambda s, r: p_remove(s, r, rmdir=True), 14: p_rename, 15: p_notsupp(15),
       16: lambda s, r: _readdir(s, r, False), 17: lambda s, r: _readdir(s, r, True),
       18: p_fsstat, 19: p_fsinfo, 20: p_pathconf, 21: p_commit}


# ---- MOUNT v3 ---------------------------------------------------------------------------------

def m_mnt(srv, r):
    path = r.opaque(1024).decode("utf-8", "surrogateescape")
    p = srv.f.norm(path)
    try:
        if not srv.is_dir(p):
            return struct.pack(">I", 20)                    # MNT3ERR_NOTDIR
    except (OSError, Outside):
        return struct.pack(">I", 2)                         # MNT3ERR_NOENT
    return Writer().u32(0).opaque(srv.h.fh(p)).u32(1).u32(1).bytes()     # AUTH_SYS


def m_void(srv, r):
    r.i = len(r.b)
    return b""


def m_dump(srv, r):
    return struct.pack(">I", 0)


def m_export(srv, r):
    return Writer().u32(1).opaque(b"/").u32(0).u32(0).bytes()


MOUNT = {0: m_void, 1: m_mnt, 2: m_dump, 3: m_void, 4: m_void, 5: m_export}


# ---- the connection ---------------------------------------------------------------------------

def _read_exact(conn, n: int) -> bytes | None:
    buf = bytearray()
    while len(buf) < n:
        b = conn.recv(n - len(buf))
        if not b:
            return None
        buf += b
    return bytes(buf)


def serve(srv: Server, conn) -> None:
    """One connection (RPC over TCP: record marking), answered until it closes."""
    try:
        while True:
            rec = bytearray()
            while True:
                head = _read_exact(conn, 4)
                if head is None:
                    return
                n = struct.unpack(">I", head)[0]
                last, n = n & 0x80000000, n & 0x7FFFFFFF
                if len(rec) + n > MAX_RECORD:
                    return
                frag = _read_exact(conn, n)
                if frag is None:
                    return
                rec += frag
                if last:
                    break
            with srv.f.lock:
                out = srv.call(bytes(rec))
            if out is not None:
                conn.sendall(struct.pack(">I", 0x80000000 | len(out)) + out)
    except OSError:
        pass
