"""Download folder: a tar stream (guestfish's ./ names, docker cp's own-name names) becomes a
zip as it is read; the daemon streams it."""

import asyncio
import io
import os
import stat
import subprocess
import tarfile
import zipfile

from wjtest.files import archive


def folder(tmp_path):
    d = tmp_path / "apt"
    (d / "conf.d").mkdir(parents=True)
    (d / "conf.d" / "01-vendor").write_text("vendor\n")
    (d / "sources.list").write_text("deb x\n")
    os.chmod(d / "sources.list", 0o640)
    (d / "latest").symlink_to("sources.list")
    os.link(d / "sources.list", d / "conf.d" / "twin")
    os.mkfifo(d / "pipe")
    return d


def real_one(z):
    """Of the hard-linked pair, the one stored as the file (not as a link to the other)."""
    return next(n for n in ("apt/sources.list", "apt/conf.d/twin") if stat.S_ISREG(z.getinfo(n).external_attr >> 16))


def zipped(tar_bytes, **kw):
    out = io.BytesIO()
    counts = archive.tar_to_zip(io.BytesIO(tar_bytes), out, **kw)
    return zipfile.ZipFile(io.BytesIO(out.getvalue())), counts


def test_guestfish_and_docker_names_give_the_same_zip(tmp_path):
    d = folder(tmp_path)
    dot = subprocess.run(["tar", "-C", str(d), "-c", "."], capture_output=True, check=True).stdout      # guestfish
    own = subprocess.run(["tar", "-C", str(d.parent), "-c", "apt"], capture_output=True, check=True).stdout  # docker cp
    a, ca = zipped(dot, top="apt")
    b, cb = zipped(own, top="apt", strip_first=True)
    assert sorted(a.namelist()) == sorted(b.namelist()) and ca == cb
    names = set(a.namelist())
    assert {"apt/", "apt/conf.d/", "apt/conf.d/01-vendor", "apt/sources.list", "apt/latest"} <= names
    assert "apt/pipe" not in names and ca["skipped"] == 1
    assert a.read("apt/conf.d/01-vendor") == b"vendor\n"
    # sources.list and conf.d/twin are one file: tar writes whichever it meets first, in the
    # folder's own order, and the other as a link to it.
    info = a.getinfo(real_one(a))
    assert stat.S_IMODE(info.external_attr >> 16) == 0o640 and stat.S_ISREG(info.external_attr >> 16)
    link = a.getinfo("apt/latest")
    assert stat.S_ISLNK(link.external_attr >> 16) and a.read("apt/latest") == b"sources.list"
    # The hard link: whichever of the two tar wrote second points at the first, from where it is.
    twin = next(n for n in ("apt/conf.d/twin", "apt/sources.list") if stat.S_ISLNK(a.getinfo(n).external_attr >> 16))
    target = a.read(twin).decode()
    assert os.path.normpath(os.path.join(os.path.dirname(twin), target)) in names


def test_a_folder_at_the_root_and_old_dates(tmp_path):
    t = io.BytesIO()
    with tarfile.open(fileobj=t, mode="w") as tf:
        m = tarfile.TarInfo("./etc/old")
        m.size, m.mtime = 3, 0                       # 1970: zip dates start in 1980
        tf.addfile(m, io.BytesIO(b"abc"))
    z, counts = zipped(t.getvalue(), top="/")
    assert z.namelist() == ["root/", "root/etc/old"] and z.read("root/etc/old") == b"abc"
    assert z.getinfo("root/etc/old").date_time[0] == 1980 and counts["files"] == 1


def test_the_daemon_streams_it_and_says_when_the_reader_fails(tmp_path):
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer

    from wjtest.daemon import server
    d = folder(tmp_path)
    errors = []

    class Errors:
        def add(self, kind, title, message, **kw):
            errors.append((title, message))

    class Reader:
        used = 0.0

    reader = Reader()

    async def ok(request):
        return await server.zip_response(request, lambda: subprocess.Popen(["tar", "-C", str(d), "-c", "."], stdout=subprocess.PIPE,
                                                                           stderr=subprocess.PIPE), "apt", False, Errors(), reader)

    async def bad(request):
        return await server.zip_response(request, lambda: subprocess.Popen(["sh", "-c", "echo 'tar-out: No such file' >&2; exit 1"],
                                                                           stdout=subprocess.PIPE, stderr=subprocess.PIPE),
                                         "gone", False, Errors())

    async def go():
        app = web.Application()
        app.router.add_get("/ok", ok)
        app.router.add_get("/bad", bad)
        c = TestClient(TestServer(app))
        await c.start_server()
        r = await c.get("/ok")
        assert r.status == 200 and r.headers["Content-Disposition"] == 'attachment; filename="apt.zip"'
        z = zipfile.ZipFile(io.BytesIO(await r.read()))
        assert z.read(real_one(z)) == b"deb x\n" and reader.used > 0
        r = await c.get("/bad")
        body = await r.read()
        assert r.status == 200
        try:
            zipfile.ZipFile(io.BytesIO(body))
            opened = True
        except zipfile.BadZipFile:
            opened = False
        assert not opened                            # unfinished: it won't open
        await c.close()
    asyncio.run(go())
    assert errors and "gone.zip" in errors[0][0] and "No such file" in errors[0][1]
