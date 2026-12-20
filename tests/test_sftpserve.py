"""sftpserve: a folder served over SFTP, and nothing outside it (wjtest term's mapping over SSH)."""

import io
import os
import shutil
import struct
import subprocess
import sys
from pathlib import Path

import pytest

from wjtest.files import sftpserve as f

SRC = str(Path(__file__).resolve().parents[1] / "src")


@pytest.fixture
def tree(tmp_path):
    root, out = tmp_path / "root", tmp_path / "outside"
    (root / "sub").mkdir(parents=True)
    out.mkdir()
    (root / "a.txt").write_text("hello")
    (out / "secret.txt").write_text("secret")
    os.symlink("../outside/secret.txt", root / "escape")
    os.symlink("a.txt", root / "inlink")
    os.symlink("../outside", root / "outdir")
    return root, out


def ask(srv, kind, *fields):
    """One request; (reply type, its body after the request id)."""
    body = b"".join(f.s(x) if isinstance(x, (str, bytes)) else struct.pack(">I", x) for x in fields)
    srv.w = io.BytesIO()
    srv.one(bytes([kind]) + struct.pack(">I", 7) + body)
    data = srv.w.getvalue()
    assert struct.unpack(">I", data[5:9])[0] == 7
    return data[4], data[9:]


def status(srv, kind, *fields):
    t, body = ask(srv, kind, *fields)
    assert t == f.STATUS
    return struct.unpack(">I", body[:4])[0]


def test_paths_stay_in_the_folder_and_links_out_are_not_followed(tree):
    root, out = tree
    srv = f.Server(str(root), io.BytesIO(), io.BytesIO())
    assert srv.host("/../../etc/passwd") == str(root / "etc" / "passwd")
    assert ask(srv, f.STAT, "/a.txt")[0] == f.ATTRS
    assert ask(srv, f.STAT, "/inlink")[0] == f.ATTRS
    assert status(srv, f.STAT, "/escape") == f.PERMISSION_DENIED
    assert status(srv, f.OPEN, "/escape", f.F_READ, 0) == f.PERMISSION_DENIED
    assert status(srv, f.OPENDIR, "/outdir") == f.PERMISSION_DENIED
    assert status(srv, f.OPEN, "/outdir/new.txt", f.F_WRITE | f.F_CREAT, 0) == f.PERMISSION_DENIED
    assert status(srv, f.MKDIR, "/outdir/new", 0) == f.PERMISSION_DENIED
    assert not (out / "new.txt").exists() and not (out / "new").exists()
    # The link itself is the folder's: what it says, and lstat, but not what it leads to.
    t, body = ask(srv, f.READLINK, "/escape")
    assert t == f.NAME and b"../outside/secret.txt" in body
    assert ask(srv, f.LSTAT, "/escape")[0] == f.ATTRS
    # A link made in the VM may say anything; following it is refused all the same.
    assert status(srv, f.SYMLINK, "/etc/passwd", "/sub/pw") == f.OK
    assert status(srv, f.STAT, "/sub/pw") == f.PERMISSION_DENIED
    # The folder itself isn't removed or renamed.
    assert status(srv, f.RMDIR, "/") == f.PERMISSION_DENIED
    assert status(srv, f.RENAME, "/", "/x") == f.PERMISSION_DENIED
    t, body = ask(srv, f.REALPATH, "/sub/../..")
    assert t == f.NAME and f.s("/") in body


@pytest.mark.skipif(not shutil.which("sftp"), reason="no OpenSSH sftp client")
def test_openssh_sftp_works_with_it(tree, tmp_path):
    root, _ = tree
    (tmp_path / "up.txt").write_text("from here")
    server = f"{sys.executable} -I -c 'import sys; sys.path.insert(0, \"{SRC}\"); from wjtest.files import sftpserve; sftpserve.serve(sys.argv[1], sys.stdin.buffer, sys.stdout.buffer)' {root}"
    batch = "\n".join(["get /a.txt got.txt", "-get /escape escaped.txt", "put up.txt /sub/up.txt",
                       "rename /sub/up.txt /sub/moved.txt", "mkdir /made", "ls -l /", "rm /a.txt"]) + "\n"
    r = subprocess.run(["sftp", "-b", "-", "-D", server], input=batch, capture_output=True, text=True, cwd=tmp_path, timeout=60)
    assert r.returncode == 0, r.stderr
    assert (tmp_path / "got.txt").read_text() == "hello"
    assert not (tmp_path / "escaped.txt").exists()
    assert (root / "sub" / "moved.txt").read_text() == "from here"
    assert (root / "made").is_dir() and not (root / "a.txt").exists()


def test_hidden_paths_are_not_there_at_all(tree):
    """[project] exclude (a signing key): not listed, not found, not made, not reached by a link."""
    root, _ = tree
    (root / "keys").mkdir()
    (root / "keys" / "release.keystore").write_text("key")
    (root / "notes.txt").write_text("notes")
    os.symlink("keys/release.keystore", root / "keylink")
    from wjtest.run.reports import matches
    srv = f.Server(str(root), io.BytesIO(), io.BytesIO(), hidden=lambda rel: matches(rel, ["/keys/", "notes.txt"]))
    assert status(srv, f.STAT, "/keys") == f.NO_SUCH_FILE
    assert status(srv, f.STAT, "/keys/release.keystore") == f.NO_SUCH_FILE
    assert status(srv, f.OPEN, "/keys/release.keystore", f.F_READ, 0) == f.NO_SUCH_FILE
    assert status(srv, f.OPEN, "/keylink", f.F_READ, 0) == f.NO_SUCH_FILE          # a link to it
    assert status(srv, f.OPEN, "/keys/new", f.F_WRITE | f.F_CREAT, 0) == f.NO_SUCH_FILE
    assert status(srv, f.STAT, "/notes.txt") == f.NO_SUCH_FILE
    assert status(srv, f.RENAME, "/a.txt", "/keys/a.txt") == f.NO_SUCH_FILE
    assert (root / "a.txt").exists() and not (root / "keys" / "new").exists()
    t, body = ask(srv, f.OPENDIR, "/")
    assert t == f.HANDLE
    listing = srv.handles[body[4:]][2]
    assert "keys" not in listing and "notes.txt" not in listing and "a.txt" in listing and "sub" in listing
    assert ask(srv, f.STAT, "/a.txt")[0] == f.ATTRS
