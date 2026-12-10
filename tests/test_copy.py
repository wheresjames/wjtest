"""wjtest copy: images, layers, kept VMs and Docker units between this computer and
its nodes, and node to node, over the real mutual-TLS links. What a unit stands on goes first;
a same-named unit made elsewhere isn't taken for it; a raw disk standing on another goes as what
differs from it."""

import asyncio
import json
import os

import pytest

from wjtest.sharing import copyunits
from wjtest.containers import envs
from wjtest.sharing import transfer
from wjtest import ui
from wjtest.client import API
from wjtest.daemon import incoming

from test_image_push import MB, TcpClient, built, files_of
from test_remote import Net, daemon, local, start_network

M = "debian-xfce"
V = "20261127"


def saved_layer(layout, key="mine", on=f"setup@{V}", parent=None):
    """A saved layer on the image's setup layer (or on another layer: parent)."""
    d = layout.layers / M / key
    d.mkdir(parents=True)
    with open(d / "disk.qcow2", "wb") as f:
        f.write(os.urandom(MB))
        f.truncate(3 * MB)
    (d / "OVMF_VARS.fd").write_bytes(b"\2" * 4096)
    par = {"kind": "saved", "key": parent} if parent else {"kind": "setup", "key": "setup"}
    (d / "layer.json").write_text(json.dumps({"kind": "saved", "key": key, "machine": M, "image": V, "parent": par}))
    (d / "used").touch()                    # this computer's: not sent
    return d


def kept_vm(layout, name="work", on="mine"):
    d = layout.instances / M / name
    d.mkdir(parents=True)
    (d / "disk.qcow2").write_bytes(os.urandom(MB))
    (d / "OVMF_VARS.fd").write_bytes(b"\3" * 4096)
    (d / "instance.json").write_text(json.dumps({"guest": M, "image": V, "layer": on, "on": on, "life": "kept",
                                                 "owner": "someone", "forwards": [[8080, 80]]}))
    (d / "console.log").write_text("boot\n")   # its run files stay
    (d / "port").write_text("2222\n")
    return d


class Net2(Net):
    """Net, and a second node alice is an admin of (lab2)."""

    async def start(self, tmp_path):
        await super().start(tmp_path)
        self.node2 = daemon(tmp_path, "node2")
        self.node2.listen = "127.0.0.1:0"
        self.node2.enrol_port = 0
        self.n2, srv = await local(self.node2)
        await start_network(self.node2, srv.runner)
        await self.enrol_alice(admin=True)
        r = await self.n2.post(f"{API}/paired/code", json={"control": True})
        code = (await r.json())["code"]
        r = await self.alice.post(f"{API}/nodes", json={"name": "lab2", "code": code})
        assert r.status == 200, await r.text()
        return self

    async def close(self):
        await self.node2.remote.close()
        await self.node2.close_enrolment()
        await self.n2.close()
        await super().close()


def run(tmp_path, body, net_class=Net2):
    async def go():
        net = await net_class().start(tmp_path)
        try:
            await body(net)
        finally:
            await net.close()
    asyncio.run(go())


async def copy(net, *argv, client=None):
    c = client or TcpClient(net.alice_d.ui_port, net.alice_d.token)
    return await asyncio.to_thread(transfer.command, list(argv), net.alice_d.layout, c)


def test_a_layer_takes_its_image_along_and_lands(tmp_path):
    async def body(net):
        src = built(net.alice_d.layout, M, V)
        lay = saved_layer(net.alice_d.layout)
        assert await copy(net, "layer", f"{M}/mine", "--to", "lab1") == 0
        node = net.node.layout
        # The image went first, then the layer, each as it is here.
        assert files_of(node.images / M / V)["base.qcow2"] == files_of(src)["base.qcow2"]
        got = files_of(node.layers / M / "mine")
        meta = json.loads(got.pop("layer.json"))
        assert meta["copied"]["by"] == "alice" and meta["parent"]["kind"] == "setup"
        want = files_of(lay)
        want.pop("layer.json")
        want.pop("used")
        assert got == want
        # A sparse disk stays sparse-sized where it lands.
        assert (node.layers / M / "mine" / "disk.qcow2").stat().st_size == 3 * MB
        # It said how far it was, to wjtestd here (the web UI's bars): done, all of it.
        (rep,) = net.alice_d.copies.values()
        assert rep["state"] == "done" and rep["to"] == "lab1" and rep["from"] == "" and rep["machine"] == M
        assert rep["kind"] == "layer" and rep["name"] == "mine" and rep["total"] > 0 and rep["done"] == rep["total"]
        r = await net.alice.get(f"{API}/copies")
        assert [x["id"] for x in await r.json()] == [rep["id"]]
        # Again: there, the same; nothing is sent.
        c = TcpClient(net.alice_d.ui_port, net.alice_d.token)
        assert await copy(net, "layer", f"{M}/mine", "--to", "lab1", client=c) == 0
        assert not [m for m, _ in c.calls if m == "PUT"]
    run(tmp_path, body)


def test_a_same_named_image_made_elsewhere_isnt_taken_for_it(tmp_path):
    async def body(net):
        built(net.alice_d.layout, M, V)
        saved_layer(net.alice_d.layout)
        built(net.node.layout, M, V)        # lab1 built its own the same day: other disks
        with pytest.raises(ui.Fatal, match="has another"):
            await copy(net, "layer", f"{M}/mine", "--to", "lab1")
        assert not (net.node.layout.layers / M / "mine").exists()
        with pytest.raises(ui.Fatal, match="isn't the one sent"):
            await copy(net, "image", M, "--to", "lab1")
    run(tmp_path, body)


def test_a_kept_vm_goes_node_to_node_and_is_its_copiers(tmp_path):
    async def body(net):
        built(net.node.layout, M, V)
        saved_layer(net.node.layout)
        vm = kept_vm(net.node.layout)
        assert await copy(net, "vm", f"{M}/work", "--from", "lab1", "--to", "lab2", "--as", "mywork") == 0
        n2 = net.node2.layout
        got = n2.instances / M / "mywork"
        assert (got / "disk.qcow2").read_bytes() == (vm / "disk.qcow2").read_bytes()
        assert not (got / "console.log").exists() and not (got / "port").exists()
        meta = json.loads((got / "instance.json").read_text())
        assert meta["owner"] == "alice" and meta["life"] == "kept" and meta["copied"]["from"] == "lab1"
        assert "forwards" not in meta
        # What it stands on came first, the same bytes.
        assert (n2.layers / M / "mine" / "disk.qcow2").read_bytes() == (net.node.layout.layers / M / "mine" / "disk.qcow2").read_bytes()
        assert (n2.images / M / V / "base.qcow2").read_bytes() == (net.node.layout.images / M / V / "base.qcow2").read_bytes()
        # Nothing was kept on the computer in between.
        assert not (net.alice_d.layout.images / M).exists()
        # A VM of that name there already: refused.
        with pytest.raises(ui.Fatal, match="already"):
            await copy(net, "vm", f"{M}/work", "--from", "lab1", "--to", "lab2", "--as", "mywork")
    run(tmp_path, body)


def test_pull_here_and_carry_on_after_a_break(tmp_path, monkeypatch):
    monkeypatch.setattr(transfer, "CHUNK", 2 * MB)

    async def body(net):
        src = built(net.node.layout, M, V, big=5 * MB)
        c = TcpClient(net.alice_d.ui_port, net.alice_d.token)
        real = c.request
        puts = []

        def stop(method, path, body=None, timeout=60):
            if method == "PUT":
                puts.append(path)
                if len(puts) == 2:
                    raise KeyboardInterrupt
            return real(method, path, body, timeout)
        c.request = stop
        assert await asyncio.to_thread(transfer.pull, ["lab1", M, "--replace-key"], net.alice_d.layout, c) == 130
        st = incoming.staging(net.alice_d.layout, M, V)
        assert sum(p.stat().st_size for p in (st / "files").rglob("*") if p.is_file()) > 0
        assert not (net.alice_d.layout.images / M / V).exists()
        c = TcpClient(net.alice_d.ui_port, net.alice_d.token)
        assert await asyncio.to_thread(transfer.pull, ["lab1", M, "--replace-key"], net.alice_d.layout, c) == 0
        got = files_of(net.alice_d.layout.images / M / V)
        want = files_of(src)
        got.pop("image.json"), want.pop("image.json"), want.pop("setup/used")
        assert got == want
        assert (net.alice_d.layout.images / M / "current").resolve().name == V
        assert not (net.alice_d.layout.images / M / V / "setup" / "tpm" / ".lock").exists()
    run(tmp_path, body)


def test_only_admins_and_stopped_kept_vms(tmp_path):
    async def body(net):
        built(net.alice_d.layout, M, V)
        kept_vm(net.alice_d.layout, on=f"setup@{V}")
        (net.alice_d.layout.instances / M / "work" / "pid").write_text(str(os.getpid()))
        with pytest.raises(ui.Fatal, match="is running"):
            await copy(net, "vm", f"{M}/work", "--to", "lab1")
        (net.alice_d.layout.instances / M / "work" / "pid").unlink()
        meta = json.loads((net.alice_d.layout.instances / M / "work" / "instance.json").read_text())
        (net.alice_d.layout.instances / M / "work" / "instance.json").write_text(json.dumps({**meta, "life": "temporary"}))
        with pytest.raises(ui.Fatal, match="only kept VMs"):
            await copy(net, "vm", f"{M}/work", "--to", "lab1")
        r = await net.alice.patch(f"{API}/paired/alice", json={"control": False})   # not lab1's list
        r = await net.n.patch(f"{API}/paired/alice", json={"control": False})
        assert r.status == 200
        with pytest.raises(ui.Fatal, match="doesn't have control"):
            await copy(net, "image", M, "--to", "lab1")
        r = await net.alice.get(f"{API}/nodes/lab1/copy/image/{M}/current/manifest")
        assert r.status == 403
    run(tmp_path, body)


def test_a_raw_disk_goes_as_what_differs_from_the_one_under_it(tmp_path, monkeypatch):
    """A macOS image: setup/vm/disk.raw is a clone of base.vz/disk.raw with a few blocks changed."""
    monkeypatch.setattr(incoming, "_system_fits", lambda sent, system: None)   # the node isn't a Mac

    async def body(net):
        lay = net.alice_d.layout
        v = lay.images / M / V
        (v / "base.vz").mkdir(parents=True)
        base = os.urandom(8 * MB)
        (v / "base.vz" / "disk.raw").write_bytes(base)
        (v / "base.vz" / "aux.img").write_bytes(b"\4" * 4096)
        (v / "image.json").write_text(json.dumps({"guest": M}))
        (v / "setup" / "vm").mkdir(parents=True)
        setup = bytearray(base)
        setup[3 * MB + 5] ^= 0xFF
        setup += os.urandom(MB // 2)             # and longer
        (v / "setup" / "vm" / "disk.raw").write_bytes(bytes(setup))
        (v / "setup" / "layer.json").write_text(json.dumps({"kind": "setup", "image": V}))
        (lay.images / M / "current").symlink_to(V)
        man = copyunits.manifest(lay, "image", M, "current", say=lambda *_: None)
        f = next(x for x in man["files"] if x["path"] == "setup/vm/disk.raw")
        assert f["basis"] == "self:base.vz/disk.raw"
        assert f["extents"] == [[3 * MB, 4 * MB], [8 * MB, 8 * MB + MB // 2]]
        c = TcpClient(net.alice_d.ui_port, net.alice_d.token)
        assert await copy(net, "image", M, "--to", "lab1", client=c) == 0
        assert (net.node.layout.images / M / V / "setup" / "vm" / "disk.raw").read_bytes() == bytes(setup)
    run(tmp_path, body)


def test_docker_chain_and_landing(tmp_path, monkeypatch):
    """A saved container on a tools layer on a setup: all three in the archive (the setup by its
    id); where it lands, the records arrive without their runs."""
    from wjtest import config
    from wjtest.providers import container as cp
    layout = config.Layout(tmp_path / "home")
    layout.init()
    setup, tools, tweak = ("sha256:" + c * 64 for c in "abc")
    with envs.layers_db(write=True) as d:
        d["layers"]["k1"] = {"image": tools, "images": [tools], "parent": setup, "target": "debian-13-xfce",
                             "request": {"toolsets": ["git"]}, "refs": {"r": {"kind": "run", "name": "r-1", "last": 1}}}
        d["tweaks"][tweak] = {"parent": tools, "name": "by hand"}
    monkeypatch.setattr(cp, "image_id", lambda e, ref: ref if ref.startswith("sha256:") else "")
    ch = copyunits.docker_chain("docker", tweak[7:19])
    assert ch["images"] == [(f"wjtest-tweak:{tweak[7:19]}", tweak), ("wjtest-tools:k1", tools), (setup, setup)]
    assert ch["target"] == "debian-13-xfce" and list(ch["layers"]) == ["k1"] and list(ch["tweaks"]) == [tweak]
    with pytest.raises(copyunits.CopyError, match="no tools layer"):
        copyunits.docker_chain("docker", "nothing-like-it")

    # Landing: loaded, the records kept beside this computer's own (without their runs).
    with envs.layers_db(write=True) as d:
        d["layers"].clear()
        d["tweaks"].clear()
    st = tmp_path / "st"
    (st / "files").mkdir(parents=True)
    (st / "files" / "image.tar").write_bytes(b"tar")
    ran = []

    class Done:
        returncode, stdout, stderr = 0, "arm64", ""
    monkeypatch.setattr(incoming.subprocess, "run", lambda cmd, **kw: ran.append(cmd) or Done())
    monkeypatch.setattr(incoming, "_docker_target", lambda t: "docker")
    out = incoming._land_docker(layout, st, {"layers": ch["layers"], "tweaks": ch["tweaks"], "top": tweak,
                                             "system": {"arch": "amd64"}, "from": "lab1"}, "debian-13-xfce", "alice")
    assert ran[0][:2] == ["docker", "load"]
    assert envs.record("k1")["refs"] == {} and envs.record("k1")["copied"]["from"] == "lab1"
    assert envs.tweaks()[tweak]["name"] == "by hand"
    assert "emulated" in out["note"]


def test_cancelled_from_the_web_ui(tmp_path, monkeypatch):
    """POST /copies/<id>/cancel: the copy stops at its next report; with discard, what arrived
    goes; without, it stays and the same copy carries on."""
    monkeypatch.setattr(transfer, "CHUNK", 2 * MB)

    async def body(net):
        built(net.alice_d.layout, M, V, big=5 * MB)

        def cancelling(discard):
            c = TcpClient(net.alice_d.ui_port, net.alice_d.token)
            real = c.request

            def req(method, path, body=None, timeout=60):
                out = real(method, path, body, timeout)
                if method == "PUT" and "/file" in path and transfer.REPORT and not transfer.REPORT.cancelled:
                    (cid,) = [k for k, e in net.alice_d.copies.items() if e["state"] == "sending"]
                    r = real("POST", f"/copies/{cid}/cancel", {"discard": discard})
                    assert r["status"] == "cancelling"
                    transfer.REPORT.last = 0          # its next report: at once
                return out
            c.request = req
            return c

        st = incoming.staging(net.node.layout, M, V)
        assert await copy(net, "image", M, "--to", "lab1", client=cancelling(False)) == 130
        assert st.is_dir() and not (net.node.layout.images / M / V).exists()
        assert [e["state"] for e in net.alice_d.copies.values()] == ["cancelled"]
        net.alice_d.copies.clear()
        assert await copy(net, "image", M, "--to", "lab1", client=cancelling(True)) == 130
        assert not st.exists() and not (net.node.layout.images / M / V).exists()
        (e,) = net.alice_d.copies.values()
        assert e["state"] == "cancelled" and "thrown away" in e["status"]
        # A copy that isn't under way can't be cancelled.
        r = await net.alice.post(f"{API}/copies/{e['id']}/cancel", json={})
        assert r.status == 404
    run(tmp_path, body)
