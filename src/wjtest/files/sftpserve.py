"""A folder of this computer served over SFTP (version 3) on a pair of streams, for sshfs in a
VM to mount in passive mode (wjtest term on another computer's VM: sshmap.py).

Only that folder: the VM sees it as "/", and nothing it asks for leads outside it. A path is
taken apart and put together again under the folder; one whose last part is followed (stat,
open, opendir) is refused when the real path it leads to, symbolic links followed, isn't in the
folder. Requests are answered one at a time, in order (and across connections, one lock for all
of them), so a link the VM swaps for another can't slip between the check and the use. OpenSSH's sftp-server serves everything its user can
read; this doesn't.

What sshfs asks for: the version 3 requests, and the extensions posix-rename, statvfs, fsync and
hardlink (each @openssh.com).

hidden (a project's [project] exclude: its signing keys) leaves paths out altogether: not
listed, not found, not made, a link leading to one refused as well.
"""

from __future__ import annotations

import errno
import os
import posixpath
import stat
import struct
import threading
from typing import BinaryIO
from collections.abc import Callable

# Packet types (draft-ietf-secsh-filexfer-02).
INIT, VERSION, OPEN, CLOSE, READ, WRITE, LSTAT, FSTAT, SETSTAT, FSETSTAT = 1, 2, 3, 4, 5, 6, 7, 8, 9, 10
OPENDIR, READDIR, REMOVE, MKDIR, RMDIR, REALPATH, STAT, RENAME, READLINK, SYMLINK = 11, 12, 13, 14, 15, 16, 17, 18, 19, 20
STATUS, HANDLE, DATA, NAME, ATTRS, EXTENDED, EXTENDED_REPLY = 101, 102, 103, 104, 105, 200, 201
OK, EOF, NO_SUCH_FILE, PERMISSION_DENIED, FAILURE, BAD_MESSAGE, OP_UNSUPPORTED = 0, 1, 2, 3, 4, 5, 8
A_SIZE, A_UIDGID, A_PERMISSIONS, A_ACMODTIME, A_EXTENDED = 0x1, 0x2, 0x4, 0x8, 0x80000000
F_READ, F_WRITE, F_APPEND, F_CREAT, F_TRUNC, F_EXCL = 0x1, 0x2, 0x4, 0x8, 0x10, 0x20
EXTENSIONS = {"posix-rename@openssh.com": "1", "statvfs@openssh.com": "2", "fsync@openssh.com": "1",
              "hardlink@openssh.com": "1"}
MAX_READ = 256 * 1024


class Outside(Exception):
    """A path that leads out of the folder."""


class Reader:
    def __init__(self, data: bytes):
        self.data, self.at = data, 0

    def u32(self) -> int:
        (v,) = struct.unpack_from(">I", self.data, self.at)
        self.at += 4
        return v

    def u64(self) -> int:
        (v,) = struct.unpack_from(">Q", self.data, self.at)
        self.at += 8
        return v

    def bytes_(self) -> bytes:
        n = self.u32()
        v = self.data[self.at:self.at + n]
        if len(v) != n:
            raise struct.error("short string")
        self.at += n
        return v

    def str_(self) -> str:
        return self.bytes_().decode("utf-8", "surrogateescape")

    def attrs(self) -> dict:
        flags = self.u32()
        a: dict = {}
        if flags & A_SIZE:
            a["size"] = self.u64()
        if flags & A_UIDGID:
            a["uid"], a["gid"] = self.u32(), self.u32()
        if flags & A_PERMISSIONS:
            a["mode"] = self.u32()
        if flags & A_ACMODTIME:
            a["atime"], a["mtime"] = self.u32(), self.u32()
        if flags & A_EXTENDED:
            for _ in range(self.u32()):
                self.bytes_()
                self.bytes_()
        return a


def s(v: str | bytes) -> bytes:
    b = v.encode("utf-8", "surrogateescape") if isinstance(v, str) else v
    return struct.pack(">I", len(b)) + b


def attrs(st: os.stat_result) -> bytes:
    return struct.pack(">IQIIIII", A_SIZE | A_UIDGID | A_PERMISSIONS | A_ACMODTIME, st.st_size,
                       getattr(st, "st_uid", 0) & 0xFFFFFFFF, getattr(st, "st_gid", 0) & 0xFFFFFFFF,
                       st.st_mode & 0xFFFFFFFF, int(st.st_atime) & 0xFFFFFFFF, int(st.st_mtime) & 0xFFFFFFFF)


def longname(name: str, st: os.stat_result) -> str:
    return f"{stat.filemode(st.st_mode)} 1 0 0 {st.st_size:>8} Jan  1 00:00 {name}"


def status_of(e: OSError) -> int:
    return {errno.ENOENT: NO_SUCH_FILE, errno.ENOTDIR: NO_SUCH_FILE, errno.EACCES: PERMISSION_DENIED,
            errno.EPERM: PERMISSION_DENIED}.get(e.errno, FAILURE)


class Server:
    def __init__(self, root: str, rfile: BinaryIO, wfile: BinaryIO, lock=None,
                 hidden: Callable[[str], bool] | None = None):
        self.root = os.path.realpath(root)
        self.hidden = hidden
        self.lock = lock or threading.Lock()
        self.r, self.w = rfile, wfile
        self.handles: dict[bytes, object] = {}
        self.next = 0

    # ---- paths -------------------------------------------------------------------------------
    def host(self, path: str) -> str:
        """The VM's path ("/" is the folder) as this computer's: put together under the folder."""
        p = posixpath.normpath("/" + path.replace("\\", "/"))
        parts = [x for x in p.split("/") if x not in ("", ".", "..")]
        self.refuse_hidden(parts)
        return os.path.join(self.root, *parts)

    def is_hidden(self, parts: list[str]) -> bool:
        """Whether a path (its parts under the folder) is one of hidden's, or in one of its folders."""
        if self.hidden is None:
            return False
        return any(self.hidden("/".join(parts[:i])) or self.hidden("/".join(parts[:i]) + "/")
                   for i in range(1, len(parts) + 1))

    def refuse_hidden(self, parts: list[str]) -> None:
        if self.is_hidden(parts):
            raise FileNotFoundError(errno.ENOENT, "no such file")

    def real_parts(self, real: str) -> list[str]:
        rel = os.path.relpath(real, self.root)
        return [] if rel == "." else rel.split(os.sep)

    def inside(self, real: str) -> bool:
        return real == self.root or real.startswith(self.root + os.sep)

    def followed(self, path: str) -> str:
        """The path for a request that follows it to the end (stat, open): refused out of the folder."""
        h = self.host(path)
        real = os.path.realpath(h)
        if not self.inside(real):
            raise Outside(path)
        self.refuse_hidden(self.real_parts(real))
        return h

    def itself(self, path: str) -> str:
        """The path for one that acts on the entry itself (lstat, remove, rename, readlink): its
        folder must be in the folder; the root itself isn't one to remove or rename."""
        h = self.host(path)
        real = os.path.realpath(os.path.dirname(h))
        if not self.inside(real):
            raise Outside(path)
        self.refuse_hidden(self.real_parts(real))
        return h

    def vm_path(self, h: str) -> str:
        rel = os.path.relpath(h, self.root)
        return "/" if rel == "." else "/" + rel.replace(os.sep, "/")

    # ---- packets -------------------------------------------------------------------------------
    def send(self, kind: int, rid: int | None, body: bytes = b"") -> None:
        head = struct.pack(">B", kind) + (struct.pack(">I", rid) if rid is not None else b"")
        self.w.write(struct.pack(">I", len(head) + len(body)) + head + body)
        self.w.flush()

    def status(self, rid: int, code: int, msg: str = "") -> None:
        self.send(STATUS, rid, struct.pack(">I", code) + s(msg) + s("en"))

    def handle(self, obj) -> bytes:
        self.next += 1
        h = str(self.next).encode()
        self.handles[h] = obj
        return h

    def read_packet(self) -> bytes | None:
        head = self.r.read(4)
        if len(head) < 4:
            return None
        (n,) = struct.unpack(">I", head)
        if n > 1024 * 1024 + 1024:
            raise ValueError(f"a packet of {n} bytes")
        body = self.r.read(n)
        return body if len(body) == n else None

    def serve(self) -> None:
        """Answers until the other end goes."""
        try:
            while True:
                pkt = self.read_packet()
                if pkt is None:
                    return
                with self.lock:
                    self.one(pkt)
        except (BrokenPipeError, ConnectionResetError, ValueError, OSError):
            return
        finally:
            for v in self.handles.values():
                if isinstance(v, int):
                    try:
                        os.close(v)
                    except OSError:
                        pass

    def one(self, pkt: bytes) -> None:
        kind, rd = pkt[0], Reader(pkt[1:])
        if kind == INIT:
            self.send(VERSION, None, struct.pack(">I", 3) + b"".join(s(k) + s(v) for k, v in EXTENSIONS.items()))
            return
        try:
            rid = rd.u32()
        except struct.error:
            return
        try:
            self.request(kind, rid, rd)
        except Outside:
            self.status(rid, PERMISSION_DENIED, "outside the mapped folder")
        except OSError as e:
            self.status(rid, status_of(e), e.strerror or str(e))
        except (struct.error, KeyError, UnicodeError):
            self.status(rid, BAD_MESSAGE, "bad request")

    def request(self, kind: int, rid: int, rd: Reader) -> None:  # noqa: C901 (one branch per request)
        if kind == REALPATH:
            p = rd.str_()
            h = self.host(p)
            real = os.path.realpath(h)
            out = self.vm_path(real) if self.inside(real) else self.vm_path(h)
            self.send(NAME, rid, struct.pack(">I", 1) + s(out) + s(out) + struct.pack(">I", 0))
        elif kind in (STAT, LSTAT):
            p = rd.str_()
            st = os.stat(self.followed(p)) if kind == STAT else os.lstat(self.itself(p) if p.strip("/") else self.root)
            self.send(ATTRS, rid, attrs(st))
        elif kind == FSTAT:
            self.send(ATTRS, rid, attrs(os.fstat(self.fd(rd.bytes_()))))
        elif kind == OPEN:
            p, pflags, a = rd.str_(), rd.u32(), rd.attrs()
            flags = {F_READ: os.O_RDONLY, F_WRITE: os.O_WRONLY, F_READ | F_WRITE: os.O_RDWR}.get(pflags & 3, os.O_RDONLY)
            flags |= (os.O_APPEND if pflags & F_APPEND else 0) | (os.O_CREAT if pflags & F_CREAT else 0)
            flags |= (os.O_TRUNC if pflags & F_TRUNC else 0) | (os.O_EXCL if pflags & F_EXCL else 0)
            flags |= getattr(os, "O_BINARY", 0)
            h = self.itself(p) if pflags & F_CREAT and not os.path.lexists(self.host(p)) else self.followed(p)
            fd = os.open(h, flags, a.get("mode", 0o666) & 0o7777)
            self.send(HANDLE, rid, s(self.handle(fd)))
        elif kind == READ:
            fd, off, n = self.fd(rd.bytes_()), rd.u64(), rd.u32()
            data = os.pread(fd, min(n, MAX_READ), off)
            if not data and n:
                self.status(rid, EOF, "end of file")
            else:
                self.send(DATA, rid, s(data))
        elif kind == WRITE:
            fd, off, data = self.fd(rd.bytes_()), rd.u64(), rd.bytes_()
            os.pwrite(fd, data, off)
            self.status(rid, OK)
        elif kind == CLOSE:
            v = self.handles.pop(rd.bytes_())
            if isinstance(v, int):
                os.close(v)
            self.status(rid, OK)
        elif kind == OPENDIR:
            h = self.followed(rd.str_())
            if not os.path.isdir(h):
                raise NotADirectoryError(errno.ENOTDIR, "not a folder")
            under = self.real_parts(os.path.realpath(h))
            names = [n for n in sorted(os.listdir(h)) if not self.is_hidden([*under, n])]
            self.send(HANDLE, rid, s(self.handle(["dir", h, [".", "..", *names]])))
        elif kind == READDIR:
            d = self.handles[rd.bytes_()]
            if not isinstance(d, list):
                raise KeyError("not a folder's handle")
            _, folder, names = d
            batch, out = names[:100], []
            del names[:100]
            for name in batch:
                try:
                    st = os.lstat(os.path.join(folder, name))
                except OSError:
                    continue
                out.append(s(name) + s(longname(name, st)) + attrs(st))
            if not batch:
                self.status(rid, EOF, "no more")
            else:
                self.send(NAME, rid, struct.pack(">I", len(out)) + b"".join(out))
        elif kind in (SETSTAT, FSETSTAT):
            target = self.followed(rd.str_()) if kind == SETSTAT else self.fd(rd.bytes_())
            a = rd.attrs()
            if "size" in a:
                os.truncate(target, a["size"])
            if "mode" in a:
                (os.chmod if isinstance(target, str) else os.fchmod)(target, a["mode"] & 0o7777)
            if "mtime" in a:
                os.utime(target, (a["atime"], a["mtime"]))
            self.status(rid, OK)
        elif kind == REMOVE:
            os.unlink(self.itself(self.not_root(rd.str_())))
            self.status(rid, OK)
        elif kind == MKDIR:
            p, a = rd.str_(), rd.attrs()
            os.mkdir(self.itself(p), a.get("mode", 0o777) & 0o7777)
            self.status(rid, OK)
        elif kind == RMDIR:
            os.rmdir(self.itself(self.not_root(rd.str_())))
            self.status(rid, OK)
        elif kind == RENAME:
            old, new = self.itself(self.not_root(rd.str_())), self.itself(self.not_root(rd.str_()))
            if os.path.lexists(new):
                raise FileExistsError(errno.EEXIST, "exists")
            os.rename(old, new)
            self.status(rid, OK)
        elif kind == READLINK:
            t = os.readlink(self.itself(rd.str_()))
            self.send(NAME, rid, struct.pack(">I", 1) + s(t) + s(t) + struct.pack(">I", 0))
        elif kind == SYMLINK:
            # OpenSSH's order (sshfs's too): the link's target, then the link.
            target, link = rd.str_(), rd.str_()
            os.symlink(target, self.itself(link))
            self.status(rid, OK)
        elif kind == EXTENDED:
            self.extended(rid, rd.str_(), rd)
        else:
            self.status(rid, OP_UNSUPPORTED, "not supported")

    def extended(self, rid: int, name: str, rd: Reader) -> None:
        if name == "posix-rename@openssh.com":
            os.replace(self.itself(self.not_root(rd.str_())), self.itself(self.not_root(rd.str_())))
            self.status(rid, OK)
        elif name == "hardlink@openssh.com":
            old, new = self.followed(rd.str_()), self.itself(rd.str_())
            os.link(old, new)
            self.status(rid, OK)
        elif name == "fsync@openssh.com":
            os.fsync(self.fd(rd.bytes_()))
            self.status(rid, OK)
        elif name == "statvfs@openssh.com":
            v = os.statvfs(self.followed(rd.str_()))
            self.send(EXTENDED_REPLY, rid, struct.pack(">11Q", v.f_bsize, v.f_frsize, v.f_blocks, v.f_bfree, v.f_bavail,
                                                       v.f_files, v.f_ffree, v.f_favail, 0, v.f_flag, v.f_namemax))
        else:
            self.status(rid, OP_UNSUPPORTED, f"no extension {name}")

    def fd(self, h: bytes) -> int:
        v = self.handles[h]
        if not isinstance(v, int):
            raise KeyError("not a file's handle")
        return v

    @staticmethod
    def not_root(p: str) -> str:
        if posixpath.normpath("/" + p) == "/":
            raise PermissionError(errno.EPERM, "the mapped folder itself")
        return p


def serve(root: str, rfile: BinaryIO, wfile: BinaryIO, lock=None, hidden: Callable[[str], bool] | None = None) -> None:
    Server(root, rfile, wfile, lock, hidden).serve()


if __name__ == "__main__":                 # python -m wjtest.files.sftpserve <folder>: on stdin and stdout
    import sys
    serve(sys.argv[1], sys.stdin.buffer, sys.stdout.buffer)
