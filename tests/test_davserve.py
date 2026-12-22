"""davserve: a folder served over WebDAV for a macOS VM (wjtest term), and nothing outside it."""

import http.client
import os
import shutil
import socket
import subprocess

import pytest

from wjtest.files import sshmap


class UnixHTTP(http.client.HTTPConnection):
    def __init__(self, path):
        super().__init__("x")
        self.path = path

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.connect(self.path)


@pytest.fixture
def dav(tmp_path):
    root, out = tmp_path / "root", tmp_path / "outside"
    (root / "sub").mkdir(parents=True)
    out.mkdir()
    (root / "a.txt").write_text("hello")
    (out / "secret.txt").write_text("secret")
    os.symlink("../outside/secret.txt", root / "escape")
    os.symlink("a.txt", root / "inlink")
    srv = sshmap.Served(root, dav=True)
    c = UnixHTTP(srv.path)

    def ask(method, path, body=None, **headers):
        c.request(method, path, body=body, headers=headers, encode_chunked="Transfer-Encoding" in headers)
        r = c.getresponse()
        return r.status, r.read()
    yield ask, root, out
    c.close()
    srv.close()


def test_it_reads_lists_and_keeps_to_the_folder(dav):
    ask, root, out = dav
    status, _ = ask("OPTIONS", "/")
    assert status == 200
    status, body = ask("PROPFIND", "/", Depth="1")
    assert status == 207
    assert b"<D:href>/a.txt</D:href>" in body and b"<D:href>/sub/</D:href>" in body and b"<D:href>/inlink</D:href>" in body
    assert b"escape" not in body                                     # a link out: left out
    assert ask("GET", "/inlink") == (200, b"hello")
    assert ask("GET", "/escape")[0] == 403
    assert ask("GET", "/a.txt", Range="bytes=1-3") == (206, b"ell")
    assert ask("DELETE", "/")[0] == 403


def test_it_writes_moves_and_keeps_macos_own_files_in_memory(dav):
    ask, root, out = dav
    assert ask("PUT", "/sub/new.txt", b"made in the vm")[0] == 201
    assert ask("MOVE", "/sub/new.txt", Destination="http://x/sub/moved.txt")[0] == 201
    assert (root / "sub" / "moved.txt").read_text() == "made in the vm"
    assert ask("MKCOL", "/made")[0] == 201 and (root / "made").is_dir()
    assert ask("MKCOL", "/no/such/made")[0] == 409
    assert ask("LOCK", "/sub/locked.txt", b"<D:lockinfo xmlns:D='DAV:'/>")[0] == 201
    assert ask("UNLOCK", "/sub/locked.txt", **{"Lock-Token": "<x>"})[0] == 204
    assert ask("PUT", "/sub/._moved.txt", b"xattrs")[0] == 201
    assert ask("GET", "/sub/._moved.txt") == (200, b"xattrs")
    assert not (root / "sub" / "._moved.txt").exists()
    assert b"._moved.txt" in ask("PROPFIND", "/sub/", Depth="1")[1]
    # A path that tries to climb out lands in the folder; a link out isn't written through.
    assert ask("PUT", "/../../escaped.txt", b"x")[0] == 201
    assert (root / "escaped.txt").exists() and not (out.parent / "escaped.txt").exists()
    assert ask("PUT", "/escape", b"overwritten")[0] == 403
    assert (out / "secret.txt").read_text() == "secret"
    assert ask("DELETE", "/made")[0] == 204 and not (root / "made").exists()


def test_a_chunked_put_is_read_whole(dav):
    ask, root, _ = dav
    status, _ = ask("PUT", "/ch.txt", iter([b"chun", b"ky"]), **{"Transfer-Encoding": "chunked"})
    assert status == 201 and (root / "ch.txt").read_text() == "chunky"


def test_mac_mount_and_unmount_scripts():
    assert "/sbin/mount_nfs -o vers=3" in sshmap.mac_mount(45678, "work/proj")     # NFS by default
    m = sshmap.mac_mount(45678, "work/proj", "webdav")
    assert "/sbin/mount_webdav -S -v proj http://127.0.0.1:45678/ \"$HOME\"/work/proj" in m and "exit 97" in m
    assert "diskutil unmount force" in sshmap.mac_unmount("work/proj")


def test_a_put_is_streamed_to_disk_and_keeps_links_and_modes(dav, monkeypatch):
    from wjtest.files import davserve
    ask, root, out = dav
    monkeypatch.setattr(davserve, "PIECE", 4)            # many pieces: never the body at once
    body = b"x" * 1000
    assert ask("PUT", "/sub/big.bin", body)[0] == 201
    assert (root / "sub" / "big.bin").read_bytes() == body
    assert ask("PUT", "/sub/chunked.bin", iter([b"ab", b"cd"]), **{"Transfer-Encoding": "chunked"})[0] == 201
    assert (root / "sub" / "chunked.bin").read_bytes() == b"abcd"
    os.chmod(root / "a.txt", 0o640)
    assert ask("PUT", "/inlink", b"through the link")[0] == 204
    assert os.path.islink(root / "inlink") and (root / "a.txt").read_text() == "through the link"
    assert os.stat(root / "a.txt").st_mode & 0o777 == 0o640
    assert not [p for p in root.rglob(".wjtest-put-*")]         # no temporary file left


def test_a_put_too_large_leaves_the_old_file(dav, monkeypatch):
    from wjtest.files import davserve
    ask, root, out = dav
    monkeypatch.setattr(davserve, "MAX_BODY", 10)
    assert ask("PUT", "/a.txt", b"y" * 11)[0] == 413
    assert (root / "a.txt").read_text() == "hello"
    assert not [p for p in root.rglob(".wjtest-put-*")]


def test_macos_own_files_in_memory_are_limited(dav, monkeypatch):
    from wjtest.files import davserve
    ask, root, out = dav
    monkeypatch.setattr(davserve, "MAX_VIRTUAL", 8)
    monkeypatch.setattr(davserve, "MAX_VIRTUAL_ALL", 12)
    assert ask("PUT", "/._a", b"12345678")[0] == 201
    assert ask("PUT", "/._b", b"123456789")[0] == 413              # one too large


def test_mac_maps_mount_their_way_and_write_their_commands():
    import base64
    import re
    import subprocess
    nfs = sshmap.mac_mount(45678, "work/proj", "nfs")
    assert "/sbin/mount_nfs -o vers=3,tcp,port=45678,mountport=45678,locallocks" in nfs and "sudo -n /sbin/mount_nfs" in nfs
    assert sshmap.mac_start("work/proj", "sync") == '"$HOME"/sync/proj'
    sync = sshmap.mac_mount(45678, "work/proj", "sync")
    assert "mount_webdav" in sync and sync.rstrip().endswith("first wjtest-sync failed' >&2")
    # The commands it writes: sh that parses.
    for m in (sync, nfs):
        for enc in re.findall(r"printf %s (\S+) \| base64 -D", m):
            text = base64.b64decode(enc).decode()
            assert subprocess.run(["sh", "-n"], input=text, text=True).returncode == 0, text
    assert "wjtest-sync" in sync and "wjtest-sync" not in sshmap.mac_mount(45678, "work/proj", "webdav")


def test_sync_lists_and_tars_the_folders_files(tmp_path):
    import io
    import tarfile
    root, out = tmp_path / "root", tmp_path / "outside"
    (root / "sub").mkdir(parents=True)
    out.mkdir()
    (root / "a.txt").write_text("hello")
    (root / "sub" / "b.txt").write_text("bee")
    (out / "secret.txt").write_text("secret")
    os.symlink("../outside/secret.txt", root / "escape")
    srv = sshmap.Served(root, dav=True, listing=lambda: ["a.txt", "sub/b.txt", "escape", "gone.txt"])
    c = UnixHTTP(srv.path)
    try:
        c.request("GET", "/?wjtest=manifest")
        r = c.getresponse()
        lines = r.read().decode().splitlines()
        assert r.status == 200 and [x.split("\t")[3] for x in lines] == ["a.txt", "sub/b.txt"]   # no link out, nothing gone
        assert lines[0].split("\t")[1] == "5"
        c.request("POST", "/?wjtest=tar", body=b"sub/b.txt\nescape\n../outside/secret.txt\n")
        r = c.getresponse()
        t = tarfile.open(fileobj=io.BytesIO(r.read()))
        assert t.getnames() == ["sub/b.txt"] and t.extractfile("sub/b.txt").read() == b"bee"
    finally:
        c.close()
        srv.close()
    # A folder served without a listing has none.
    srv = sshmap.Served(root, dav=True)
    c = UnixHTTP(srv.path)
    try:
        c.request("GET", "/?wjtest=manifest")
        assert c.getresponse().status == 404
    finally:
        c.close()
        srv.close()


def test_a_stale_copy_sent_back_never_overwrites_a_file_changed_here(dav, capsys):
    ask, root, _ = dav
    f = root / "a.txt"
    assert ask("GET", "/a.txt") == (200, b"hello")              # what the VM has
    f.write_text("hello, world")                                 # changed here since, longer
    os.utime(f, ns=(f.stat().st_atime_ns, f.stat().st_mtime_ns + 5_000_000_000))
    # macOS's stale pages written back: what it fetched, zero-padded to the size here now;
    # as it does it, right after fetching the new version.
    assert ask("PUT", "/a.txt", b"hello" + b"\0" * 7)[0] == 204
    assert f.read_text() == "hello, world"
    assert ask("GET", "/a.txt")[0] == 200
    assert ask("PUT", "/a.txt", b"hello" + b"\0" * 7)[0] == 204
    assert f.read_text() == "hello, world" and not (root / "a.txt.wjtest-conflict").exists()
    # Anything else onto a file changed here since the VM fetched it: kept aside, said.
    f.write_text("changed again")
    assert ask("PUT", "/a.txt", b"edited in the VM")[0] == 412
    assert f.read_text() == "changed again" and (root / "a.txt.wjtest-conflict").read_text() == "edited in the VM"
    assert "changed here after the VM last read it" in capsys.readouterr().err
    # Fetched again: written as usual; a file never fetched too.
    assert ask("GET", "/a.txt")[0] == 200
    assert ask("PUT", "/a.txt", b"new")[0] == 204 and f.read_text() == "new"
    (root / "b.txt").write_text("b")
    assert ask("PUT", "/b.txt", b"bb")[0] == 204 and (root / "b.txt").read_text() == "bb"


def test_windows_sshfs_keeps_no_cache_of_attributes_or_listings():
    m = sshmap.windows_mount(45678)
    assert "dir_cache=no,FileInfoTimeout=0" in m and "directport=45678" in m


def test_a_busy_mount_says_who_holds_it_before_forcing():
    for script in (sshmap.mac_unmount("work/proj"), sshmap.linux_unmount("work/proj", 45678)):
        assert "was still in use by" in script and "cd ~ &&" in script
    mac = sshmap.mac_unmount("work/proj")
    assert mac.index("lsof -w -Fpc") < mac.index("diskutil unmount force")


@pytest.mark.skipif(not os.path.isdir("/proc/self/fd"), reason="no /proc")
@pytest.mark.parametrize("shell", ["sh", "bash", "zsh"])
def test_on_linux_the_programs_in_the_folder_are_named(tmp_path, shell):
    if not shutil.which(shell):
        pytest.skip(f"no {shell}")
    folder = tmp_path / "work" / "proj"
    folder.mkdir(parents=True)
    script = tmp_path / "unmount.sh"
    script.write_text(sshmap.linux_unmount("work/proj", 45678) + "\n")   # not a mount here: "busy"
    holder = subprocess.Popen(["sleep", "300"], cwd=folder)
    try:
        r = subprocess.run([shell, str(script)], env={**os.environ, "HOME": str(tmp_path)},
                           capture_output=True, text=True, timeout=120)
    finally:
        holder.kill()
        holder.wait()
    assert f"~/work/proj was still in use by sleep (pid {holder.pid})" in r.stderr
