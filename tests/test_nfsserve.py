"""nfsserve: a folder served over NFSv3 for a macOS VM (wjtest term --map nfs), and nothing
outside it."""

import os
import socket
import struct

import pytest

from wjtest.files import nfsserve, sshmap
from wjtest.files.nfsserve import Reader, Writer


class Client:
    def __init__(self, path):
        self.s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.s.connect(path)
        self.xid = 0

    def call(self, prog, proc, args=b"", vers=3):
        self.xid += 1
        w = Writer().u32(self.xid).u32(0).u32(2).u32(prog).u32(vers).u32(proc)
        cred = Writer().u32(0).opaque(b"vm").u32(501).u32(20).u32(0).bytes()
        w.u32(1).opaque(cred).u32(0).opaque(b"")
        msg = w.bytes() + args
        self.s.sendall(struct.pack(">I", 0x80000000 | len(msg)) + msg)
        n = struct.unpack(">I", self._get(4))[0] & 0x7FFFFFFF
        r = Reader(self._get(n))
        assert r.u32() == self.xid and r.u32() == 1 and r.u32() == 0
        r.u32(), r.opaque()
        return r.u32(), r             # accept_stat, the rest

    def _get(self, n):
        b = b""
        while len(b) < n:
            b += self.s.recv(n - len(b))
        return b

    def nfs(self, proc, args=b""):
        acc, r = self.call(nfsserve.NFS_PROG, proc, args)
        assert acc == 0
        return r.u32(), r


def attrs(r):
    kind, mode, _nlink, uid, gid, size = r.u32(), r.u32(), r.u32(), r.u32(), r.u32(), r.u64()
    r.u64(), r.u32(), r.u32(), r.u64(), r.u64()
    times = [(r.u32(), r.u32()) for _ in range(3)]
    return {"type": kind, "mode": mode, "uid": uid, "gid": gid, "size": size, "mtime": times[1]}


def post(r):
    return attrs(r) if r.u32() else None


@pytest.fixture
def nfs(tmp_path):
    root, out = tmp_path / "root", tmp_path / "outside"
    (root / "sub").mkdir(parents=True)
    out.mkdir()
    (root / "a.txt").write_text("hello")
    (out / "secret.txt").write_text("secret")
    os.symlink("../outside/secret.txt", root / "escape")
    os.symlink("a.txt", root / "inlink")
    srv = sshmap.Served(root, nfs=True)
    c = Client(srv.path)
    yield c, root
    c.s.close()
    srv.close()


def mount(c):
    acc, r = c.call(nfsserve.MOUNT_PROG, 1, Writer().opaque(b"/").bytes())
    assert acc == 0 and r.u32() == 0
    return r.opaque()


def lookup(c, d, name):
    st, r = c.nfs(3, Writer().opaque(d).opaque(name.encode()).bytes())
    return st, (r.opaque() if st == 0 else None), r


def test_it_mounts_reads_lists_and_keeps_to_the_folder(nfs):
    c, root = nfs
    rootfh = mount(c)
    st, r = c.nfs(1, Writer().opaque(rootfh).bytes())
    assert st == 0 and attrs(r)["type"] == 2
    st, fh, r = lookup(c, rootfh, "a.txt")
    a = post(r)
    assert st == 0 and a["size"] == 5 and a["uid"] == 501 and a["gid"] == 20      # the asker owns it
    st, r = c.nfs(6, Writer().opaque(fh).u64(1).u32(100).bytes())
    post(r)
    assert st == 0 and r.u32() == 4 and r.u32() == 1 and r.opaque() == b"ello"
    assert lookup(c, rootfh, "escape")[0] == nfsserve.ACCES                    # a link out of the folder
    st, lfh, r = lookup(c, rootfh, "inlink")
    assert st == 0 and post(r)["size"] == 5                                    # one inside: what it leads to
    assert lookup(c, rootfh, "..")[0] == nfsserve.NOENT
    # READDIRPLUS: no link out.
    st, r = c.nfs(17, Writer().opaque(rootfh).u64(0).raw(b"\0" * 8).u32(4096).u32(65536).bytes())
    assert st == 0
    post(r)
    r.take(8)
    names = []
    while r.u32():
        r.u64()
        names.append(r.name())
        r.u64()
        post(r)
        if r.u32():
            r.opaque()
    assert names == [".", "..", "a.txt", "inlink", "sub"] and r.u32() == 1
    # Another program, version or procedure.
    assert c.call(100021, 0)[0] == 1
    assert c.call(nfsserve.NFS_PROG, 0, vers=4)[0] == 2


def test_it_writes_renames_removes_and_keeps_macos_files_in_memory(nfs):
    c, root = nfs
    rootfh = mount(c)
    sattr = Writer().u32(1).u32(0o640).u32(0).u32(0).u32(0).u32(0).u32(0).bytes()
    st, r = c.nfs(8, Writer().opaque(rootfh).opaque(b"new.txt").u32(1).raw(sattr).bytes())
    assert st == 0 and r.u32() == 1
    fh = r.opaque()
    st, r = c.nfs(7, Writer().opaque(fh).u64(0).u32(3).u32(2).opaque(b"abc").bytes())
    assert st == 0 and (root / "new.txt").read_bytes() == b"abc" and (root / "new.txt").stat().st_mode & 0o777 == 0o640
    st, r = c.nfs(8, Writer().opaque(rootfh).opaque(b"new.txt").u32(1).raw(sattr).bytes())
    assert st == nfsserve.EXIST                                                # GUARDED
    # SETATTR size, then RENAME into sub: the handle follows.
    st, r = c.nfs(2, Writer().opaque(fh).raw(Writer().u32(0).u32(0).u32(0).u32(1).u64(1).u32(0).u32(0).bytes()).u32(0).bytes())
    assert st == 0 and (root / "new.txt").read_bytes() == b"a"
    _, subfh, _ = lookup(c, rootfh, "sub")
    st, _ = c.nfs(14, Writer().opaque(rootfh).opaque(b"new.txt").opaque(subfh).opaque(b"moved.txt").bytes())
    assert st == 0 and (root / "sub" / "moved.txt").exists()
    st, r = c.nfs(1, Writer().opaque(fh).bytes())
    assert st == 0 and attrs(r)["size"] == 1
    # macOS's own files: in memory, never in the folder.
    st, r = c.nfs(8, Writer().opaque(subfh).opaque(b"._moved.txt").u32(0).raw(sattr).bytes())
    assert st == 0 and r.u32() == 1
    dfh = r.opaque()
    assert c.nfs(7, Writer().opaque(dfh).u64(0).u32(2).u32(2).opaque(b"xa").bytes())[0] == 0
    assert not (root / "sub" / "._moved.txt").exists()
    st, r = c.nfs(6, Writer().opaque(dfh).u64(0).u32(10).bytes())
    post(r)
    assert st == 0 and r.u32() == 2
    # REMOVE takes its AppleDouble file along; MKDIR, RMDIR; nothing made outside.
    assert c.nfs(12, Writer().opaque(subfh).opaque(b"moved.txt").bytes())[0] == 0
    assert lookup(c, subfh, "._moved.txt")[0] == nfsserve.NOENT
    sattr_d = Writer().u32(0).u32(0).u32(0).u32(0).u32(0).u32(0).bytes()
    assert c.nfs(9, Writer().opaque(rootfh).opaque(b"d").raw(sattr_d).bytes())[0] == 0 and (root / "d").is_dir()
    assert c.nfs(13, Writer().opaque(rootfh).opaque(b"d").bytes())[0] == 0 and not (root / "d").exists()
    assert c.nfs(8, Writer().opaque(rootfh).opaque(b"../x").u32(0).raw(sattr).bytes())[0] == nfsserve.INVAL
    # A handle of another session is stale.
    assert c.nfs(1, Writer().opaque(b"\0" * 8 + b"x" * 8).bytes())[0] == nfsserve.STALE


def test_files_are_the_vm_users_whoever_asks(nfs):
    c, root = nfs
    rootfh = mount(c)
    lookup(c, rootfh, "a.txt")                  # tester (501, 20) asks first
    c.call = (lambda call: (lambda prog, proc, args=b"", vers=3: _as_root(c, call, prog, proc, args, vers)))(c.call)
    st, r = c.nfs(1, Writer().opaque(rootfh).bytes())
    assert st == 0 and attrs(r)["uid"] == 501      # root (Spotlight) asking doesn't make it root's


def _as_root(c, call, prog, proc, args, vers):
    c.xid += 1
    w = Writer().u32(c.xid).u32(0).u32(2).u32(prog).u32(vers).u32(proc)
    w.u32(1).opaque(Writer().u32(0).opaque(b"vm").u32(0).u32(0).u32(0).bytes()).u32(0).opaque(b"")
    msg = w.bytes() + args
    c.s.sendall(struct.pack(">I", 0x80000000 | len(msg)) + msg)
    n = struct.unpack(">I", c._get(4))[0] & 0x7FFFFFFF
    r = Reader(c._get(n))
    r.u32(), r.u32(), r.u32(), r.u32(), r.opaque()
    return r.u32(), r


def test_a_file_saved_over_here_is_another_file_and_its_old_handle_reads_the_old_one(nfs, monkeypatch):
    c, root = nfs
    rootfh = mount(c)
    _, fh, r = lookup(c, rootfh, "a.txt")
    told = post(r)
    # Written in place: the same file, the same handle.
    (root / "a.txt").write_text("hello")
    assert lookup(c, rootfh, "a.txt")[1] == fh
    told = attrs(c.nfs(1, Writer().opaque(fh).bytes())[1])
    # Saved the way editors do (beside it, renamed over it): another file, another handle (the
    # VM caches it afresh); the old handle still reads the old file, whole, and isn't STALE,
    # but isn't written through.
    (root / "a.tmp").write_text("new and longer")
    os.replace(root / "a.tmp", root / "a.txt")
    st, r = c.nfs(6, Writer().opaque(fh).u64(0).u32(100).bytes())
    assert st == 0 and post(r) == told and r.u32() == 5 and r.u32() == 1 and r.opaque() == b"hello"
    st, r = c.nfs(1, Writer().opaque(fh).bytes())
    assert st == 0 and attrs(r) == told
    assert c.nfs(7, Writer().opaque(fh).u64(0).u32(1).u32(2).opaque(b"x").bytes())[0] == nfsserve.STALE
    st, fh2, r = lookup(c, rootfh, "a.txt")
    assert st == 0 and fh2 != fh and post(r)["size"] == 14
    st, r = c.nfs(6, Writer().opaque(fh2).u64(0).u32(100).bytes())
    assert st == 0 and post(r)["size"] == 14 and r.u32() == 14 and r.u32() == 1 and r.opaque() == b"new and longer"
    # A file growing here: read as it was when the VM last asked its attributes (macOS's client
    # keeps a reply's data only up to the size it knew, and would read the rest as zeros), until
    # it asks again; and as of one moment, though it grows again between the fstat and the read.
    with open(root / "a.txt", "ab") as h:
        h.write(b"!")
    st, r = c.nfs(6, Writer().opaque(fh2).u64(0).u32(100).bytes())
    assert st == 0 and post(r)["size"] == 14 and r.u32() == 14 and r.u32() == 1 and r.opaque() == b"new and longer"
    assert attrs(c.nfs(1, Writer().opaque(fh2).bytes())[1])["size"] == 15
    real = os.pread

    def grows_first(fd, n, off):
        with open(root / "a.txt", "ab") as f:
            f.write(b"?")
        return real(fd, n, off)
    monkeypatch.setattr(nfsserve.os, "pread", grows_first)
    st, r = c.nfs(6, Writer().opaque(fh2).u64(0).u32(100).bytes())
    assert st == 0 and post(r)["size"] == 15 and r.u32() == 15 and r.u32() == 1 and r.opaque() == b"new and longer!"
    monkeypatch.undo()
    # Shrunk in place: read as it is.
    (root / "a.txt").write_bytes(b"ab")
    st, r = c.nfs(6, Writer().opaque(fh2).u64(0).u32(100).bytes())
    assert st == 0 and post(r)["size"] == 2 and r.u32() == 2 and r.u32() == 1 and r.opaque() == b"ab"


def test_a_file_grown_within_its_mtime_reads_as_changed(nfs):
    c, root = nfs
    rootfh = mount(c)
    f = root / "a.txt"
    t = f.stat().st_mtime_ns
    _, fh, r = lookup(c, rootfh, "a.txt")
    first = post(r)["mtime"]
    with open(f, "ab") as h:
        h.write(b" more")
    os.utime(f, ns=(t, t))                      # written again within the same tick of the clock
    st, r = c.nfs(1, Writer().opaque(fh).bytes())
    a = attrs(r)
    assert st == 0 and a["size"] == 10 and a["mtime"] != first
    assert attrs(c.nfs(1, Writer().opaque(fh).bytes())[1])["mtime"] == a["mtime"]     # and keeps it


def test_setting_one_time_leaves_the_other_to_the_nanosecond(nfs):
    c, root = nfs
    rootfh = mount(c)
    f = root / "a.txt"
    os.utime(f, ns=(1_700_000_000_123_456_789, 1_797_250_476_488_210_117))
    _, fh, _ = lookup(c, rootfh, "a.txt")
    # SETATTR: the atime only (the client's), then the mtime only.
    sa = Writer().u32(0).u32(0).u32(0).u32(0).u32(2).u32(1_800_000_000).u32(5).u32(0).bytes()
    assert c.nfs(2, Writer().opaque(fh).raw(sa).u32(0).bytes())[0] == 0
    assert f.stat().st_mtime_ns == 1_797_250_476_488_210_117 and f.stat().st_atime_ns == 1_800_000_000_000_000_005
    sm = Writer().u32(0).u32(0).u32(0).u32(0).u32(0).u32(2).u32(1_600_000_000).u32(7).bytes()
    assert c.nfs(2, Writer().opaque(fh).raw(sm).u32(0).bytes())[0] == 0
    assert f.stat().st_mtime_ns == 1_600_000_000_000_000_007 and f.stat().st_atime_ns == 1_800_000_000_000_000_005
