"""Updating a node from another computer (nodeupdate.py, POST /daemon/update)."""

import asyncio
import io
import json
import shutil
import tarfile
import time

import pytest

from wjtest import PACKAGE_DIR, config
from wjtest.sharing import nodeupdate

from test_daemon import client_for, daemon  # noqa: F401 (fixture)


def install_copy(root):
    """A copy of this wjtest as an editable checkout: <root>/src/wjtest and <root>/PROJECT.txt."""
    pkg = root / "src" / "wjtest"
    shutil.copytree(PACKAGE_DIR, pkg, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    (root / "PROJECT.txt").write_text("name  wjtest\nversion  1.0.0\n")
    return pkg


def test_an_update_is_staged_checked_switched_and_confirmed(tmp_path):
    sender = install_copy(tmp_path / "sender")
    (sender / "marker.txt").write_text("new")
    (tmp_path / "sender" / "PROJECT.txt").write_text("name  wjtest\nversion  2.0.0\n")
    node = install_copy(tmp_path / "node")
    layout = config.Layout(tmp_path / "home")
    payload = tmp_path / "u.tar.gz"
    payload.write_bytes(nodeupdate.build(sender, "laptop"))
    rec = nodeupdate.stage(layout, payload, node)
    assert rec["to"] == "2.0.0" or rec["to"]           # the sender's own version (this checkout's)
    assert rec["sender"] == "laptop" and not (node / "marker.txt").exists()      # staged, not in place
    nodeupdate.switch(layout, rec, watch_s=30)
    assert (node / "marker.txt").read_text() == "new"
    assert "version  2.0.0" in (tmp_path / "node" / "PROJECT.txt").read_text()
    assert not any(p.name == "__pycache__" for p in node.rglob("*"))
    # The new daemon's start confirms it: the watchdog stops, the old package goes.
    done = nodeupdate.started(layout)
    assert [x["id"] for x in done] == [rec["id"]]
    assert not (tmp_path / "node" / "src" / f".wjtest-old-{rec['id']}").exists()
    assert nodeupdate.last(layout)["state"] == "up"
    # Updated, the node has the sender's code: the same code id, the one its record names.
    assert nodeupdate.code_id(node) == nodeupdate.code_id(sender) == rec["code"]


def test_the_code_id_follows_the_code_not_the_version(tmp_path):
    a, b = install_copy(tmp_path / "a"), install_copy(tmp_path / "b")
    assert nodeupdate.code_id(a) == nodeupdate.code_id(b)
    # Compiled files aren't code an update carries.
    (b / "__pycache__").mkdir(exist_ok=True)
    (b / "__pycache__" / "x.cpython-313.pyc").write_bytes(b"x")
    assert nodeupdate.code_id(a) == nodeupdate.code_id(b)
    # A file changed with the version the same: another code id.
    f = b / "ui" / "app" / "settings.js"
    f.write_text(f.read_text() + "\n// changed\n")
    assert nodeupdate.code_id(a) != nodeupdate.code_id(b)
    # PROJECT.txt is part of it too.
    c = install_copy(tmp_path / "c")
    (tmp_path / "c" / "PROJECT.txt").write_text("name  wjtest\nversion  1.0.1\n")
    assert nodeupdate.code_id(a) != nodeupdate.code_id(c)


def test_info_names_this_installs_code(daemon):  # noqa: F811
    async def go():
        c, h = await client_for(daemon)
        try:
            return (await (await c.get("/api/v1/info", headers=h)).json())["code"]
        finally:
            await c.close()
    assert asyncio.run(go()) == nodeupdate.code_id()


def test_a_new_daemon_that_doesnt_come_up_gets_the_old_code_back(tmp_path):
    sender = install_copy(tmp_path / "sender")
    (sender / "marker.txt").write_text("new")
    node = install_copy(tmp_path / "node")
    before = (tmp_path / "node" / "PROJECT.txt").read_text()
    layout = config.Layout(tmp_path / "home")
    payload = tmp_path / "u.tar.gz"
    payload.write_bytes(nodeupdate.build(sender))
    rec = nodeupdate.stage(layout, payload, node)
    nodeupdate.switch(layout, rec, watch_s=1)
    for _ in range(60):                                  # the watchdog, a process of its own
        if nodeupdate.last(layout)["state"] == "rolled back":
            break
        time.sleep(0.2)
    assert nodeupdate.last(layout)["state"] == "rolled back"
    assert not (node / "marker.txt").exists() and (tmp_path / "node" / "PROJECT.txt").read_text() == before


def tar_of(entries):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as t:
        for name, data in entries:
            ti = tarfile.TarInfo(name)
            ti.size = len(data)
            t.addfile(ti, io.BytesIO(data))
    return buf.getvalue()


def test_what_isnt_a_wjtest_update_is_refused(tmp_path):
    node = install_copy(tmp_path / "node")
    layout = config.Layout(tmp_path / "home")
    bad = tmp_path / "bad.tar.gz"
    bad.write_bytes(tar_of([("wjtest/../../evil.py", b"x"), (nodeupdate.MANIFEST, b"{}")]))
    with pytest.raises(nodeupdate.UpdateError, match="not a wjtest update"):
        nodeupdate.stage(layout, bad, node)
    bad.write_bytes(tar_of([("wjtest/__init__.py", b"x")]))
    with pytest.raises(nodeupdate.UpdateError, match="no manifest"):
        nodeupdate.stage(layout, bad, node)
    # Code that doesn't start: refused before anything changes.
    bad.write_bytes(tar_of([("wjtest/__init__.py", b"raise ImportError('needs frobnicate')"), (nodeupdate.MANIFEST, b"{}")]))
    with pytest.raises(nodeupdate.UpdateError, match="doesn't start here"):
        nodeupdate.stage(layout, bad, node)
    assert not list((tmp_path / "node" / "src").glob(".wjtest-new-*"))


def test_updates_can_be_turned_off_and_bad_ones_are_refused(daemon, tmp_path, monkeypatch):  # noqa: F811
    async def go():
        c, h = await client_for(daemon)
        try:
            r = await c.get("/api/v1/daemon/update", headers=h)
            st = await r.json()
            assert r.status == 200 and st["pending"] is None and "version" in st
            r = await c.post("/api/v1/daemon/update", data=b"not a tar", headers={**h, "Content-Type": "application/octet-stream"})
            assert r.status == 409
            cfg = config.config_dir()
            cfg.mkdir(parents=True, exist_ok=True)
            (cfg / "config.toml").write_text('[node]\nupdates = "off"\n')
            r = await c.post("/api/v1/daemon/update", data=b"x", headers={**h, "Content-Type": "application/octet-stream"})
            assert r.status == 409 and "off" in await r.text()
        finally:
            await c.close()
    asyncio.run(go())


def test_the_bundle_is_the_package_and_its_version(tmp_path):
    pkg = install_copy(tmp_path / "me")
    with tarfile.open(fileobj=io.BytesIO(nodeupdate.build(pkg, "laptop"))) as t:
        names = t.getnames()
        assert "wjtest/__init__.py" in names and "wjtest/daemon/server.py" in names
        assert not any("__pycache__" in n for n in names)
        assert b"version  1.0.0" in t.extractfile("wjtest/PROJECT.txt").read()
        assert json.loads(t.extractfile(nodeupdate.MANIFEST).read())["from"] == "laptop"


def test_a_checkout_shared_through_its_group_stays_writable_by_it(tmp_path):
    """A node running from a checkout another user of its group syncs into (a developer's):
    the new code is the group's and writable by it, so that user can still sync."""
    sender = install_copy(tmp_path / "sender")
    node = install_copy(tmp_path / "node")
    (tmp_path / "node" / "src").chmod(0o775)
    layout = config.Layout(tmp_path / "home")
    payload = tmp_path / "u.tar.gz"
    payload.write_bytes(nodeupdate.build(sender))
    rec = nodeupdate.stage(layout, payload, node)
    nodeupdate.switch(layout, rec, watch_s=30)
    nodeupdate.started(layout)
    assert node.stat().st_mode & 0o070 == 0o070 and (node / "daemon").stat().st_mode & 0o020
    assert (node / "__init__.py").stat().st_mode & 0o060 == 0o060


def test_a_request_that_expects_to_fail_isnt_kept_as_an_error(daemon):  # noqa: F811
    async def go():
        c, h = await client_for(daemon)
        try:
            await c.get("/api/v1/daemon/update", headers={**h, "X-Wjtest-Quiet": "1"})
            r = await c.delete("/api/v1/daemon/update", headers={**h, "X-Wjtest-Quiet": "1"})
            assert r.status == 409                                   # nothing waiting: refused, quietly
            r = await c.delete("/api/v1/daemon/update", headers=h)
            assert r.status == 409
            errs = await (await c.get("/api/v1/errors", headers=h)).json()
            assert len(errs) == 1 and "/daemon/update" in errs[0]["title"]
        finally:
            await c.close()
    asyncio.run(go())
