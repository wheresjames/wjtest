"""wjtest image push: a dev box's built image onto a node over the
real mutual-TLS link, through the dev box's wjtestd. Pieces bigger than the app's 1 MB body
limit go through its forwarder; a push that stops carries on; the node checks every file,
takes the machine's definition and the guests' key, and refuses what it must."""

import asyncio
import http.client
import json
import os
import shutil

import pytest

from wjtest.sharing import imagepush
from wjtest.catalog import machines
from wjtest import ui
from wjtest.client import API, DaemonError
from wjtest.daemon import incoming

from test_remote import Net

MB = 1024 * 1024


class TcpClient:
    """Client.request, against a daemon's UI listener (the tests' daemons have no socket)."""

    def __init__(self, port, token):
        self.port, self.token = port, token
        self.calls = []

    def request(self, method, path, body=None, timeout=60):
        self.calls.append((method, path.split("?")[0]))
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=timeout)
        raw = isinstance(body, bytes)
        data = body if raw else json.dumps(body).encode() if body is not None else None
        headers = {"Authorization": f"Bearer {self.token}", "Host": f"127.0.0.1:{self.port}"}
        if data is not None:
            headers["Content-Type"] = "application/octet-stream" if raw else "application/json"
        conn.request(method, API + path, body=data, headers=headers)
        resp = conn.getresponse()
        out = resp.read()
        conn.close()
        if resp.status >= 400:
            raise DaemonError(resp.status, out.decode(errors="replace").strip())
        return json.loads(out) if "json" in resp.getheader("Content-Type", "") else out


def built(layout, machine, version, big=3 * MB):
    """A finished image version: a base with data, a hole and data again, a setup layer."""
    v = layout.images / machine / version
    (v / "setup").mkdir(parents=True)
    with open(v / "base.qcow2", "wb") as f:
        f.write(os.urandom(big))
        f.seek(big + 8 * MB)          # a hole the file system may keep
        f.write(os.urandom(MB // 2) + b"\0" * 1000)
        f.truncate(big + 12 * MB)     # and one at the end
    (v / "OVMF_VARS.base.fd").write_bytes(b"\1" * 4096)
    (v / "image.json").write_text(json.dumps({"guest": machine, "created": "2026-11-27"}))
    (v / "setup" / "disk.qcow2").write_bytes(os.urandom(2 * MB))
    (v / "setup" / "layer.json").write_text(json.dumps({"kind": "setup", "image": version}))
    (v / "tpm.base").mkdir()          # an empty folder comes too
    (v / "setup" / "tpm").mkdir()
    (v / "setup" / "tpm" / "tpm2-00.permall").write_bytes(b"\5" * 5000)
    (v / "setup" / "tpm" / ".lock").touch()   # swtpm's while it runs: not sent (nor taken)
    (v / "setup" / "used").touch()    # used here: not sent
    cur = layout.images / machine / "current"
    cur.unlink(missing_ok=True)
    cur.symlink_to(version)
    return v


def files_of(v):
    """A unit's files, without dot-files (run-time state, which isn't sent)."""
    return {p.relative_to(v).as_posix(): p.read_bytes() for p in sorted(v.rglob("*"))
            if p.is_file() and not any(x.startswith(".") for x in p.relative_to(v).parts)}


def run(tmp_path, body):
    async def go():
        net = await Net().start(tmp_path)
        try:
            await body(net)
        finally:
            await net.close()
    asyncio.run(go())


def client_of(net):
    return TcpClient(net.alice_d.ui_port, net.alice_d.token)


async def push(net, *argv, client=None):
    return await asyncio.to_thread(imagepush.command, ["lab1", *argv], net.alice_d.layout, client or client_of(net))


def test_push_resumes_checks_and_lands(tmp_path, monkeypatch):
    monkeypatch.setattr(imagepush, "CHUNK", 2 * MB)      # over the 1 MB body limit, through the forwarder

    async def body(net):
        await net.enrol_alice(admin=True)
        src = built(net.alice_d.layout, "debian-xfce", "20261127")

        # Stopped after two pieces: the node keeps them, the same command carries on.
        c = client_of(net)
        real = c.request
        pieces = []

        def stop_after_two(method, path, body=None, timeout=60):
            if method == "PUT":
                pieces.append(path)
                if len(pieces) == 3:
                    raise KeyboardInterrupt
            return real(method, path, body, timeout)
        c.request = stop_after_two
        assert await push(net, "debian-xfce", client=c) == 130
        st = incoming.staging(net.node.layout, "debian-xfce", "20261127")
        assert (st / "files" / "base.qcow2").stat().st_size == 2 * MB
        assert not (net.node.layout.images / "debian-xfce" / "20261127").exists()

        c = client_of(net)
        assert await push(net, "debian-xfce", client=c) == 0
        puts = [p for m, p in c.calls if m == "PUT"]
        assert puts and len(puts) < len(pieces) + 6     # it didn't start again from nothing
        dest = net.node.layout.images / "debian-xfce" / "20261127"
        got, want = files_of(dest), files_of(src)
        meta = json.loads(got.pop("image.json"))
        assert meta["pushed"]["by"] == "alice" and meta["guest"] == "debian-xfce"
        want.pop("image.json")
        want.pop("setup/used")
        assert got == want and (dest / "tpm.base").is_dir()
        assert (dest / "setup" / "tpm" / "tpm2-00.permall").is_file() and not (dest / "setup" / "tpm" / ".lock").exists()
        assert (net.node.layout.images / "debian-xfce" / "current").resolve() == dest.resolve()
        assert not st.exists()
        # The node's guests trust alice's key now (it had none).
        assert net.node.layout.guest_key.read_text() == net.alice_d.layout.guest_key.read_text()
        assert oct(net.node.layout.guest_key.stat().st_mode & 0o777) == "0o600"

        # Again: it's there, nothing is sent.
        c = client_of(net)
        assert await push(net, "debian-xfce", client=c) == 0
        assert not [m for m, _ in c.calls if m == "PUT"]

        # An older version goes in beside it without becoming current, unless asked.
        built(net.alice_d.layout, "debian-xfce", "20261120")
        assert await push(net, "debian-xfce", "--version", "20261120") == 0
        assert (net.node.layout.images / "debian-xfce" / "current").resolve() == dest.resolve()
        assert (net.node.layout.images / "debian-xfce" / "20261120" / "base.qcow2").is_file()
    run(tmp_path, body)


def test_damaged_piece_is_caught(tmp_path, monkeypatch):
    async def body(net):
        await net.enrol_alice(admin=True)
        built(net.alice_d.layout, "debian-xfce", "20261127", big=MB)
        real = incoming.write_piece

        def flip(layout, machine, version, path, offset, data, z):
            if path == "setup/disk.qcow2" and offset == 0:
                import zlib
                raw = bytearray(zlib.decompress(data) if z else data)
                raw[100] ^= 0xFF
                data, z = bytes(raw), False
            return real(layout, machine, version, path, offset, data, z)
        monkeypatch.setattr(incoming, "write_piece", flip)
        with pytest.raises(ui.Fatal, match="arrived damaged"):
            await push(net, "debian-xfce")
        assert not (net.node.layout.images / "debian-xfce" / "20261127").exists()
        # The bad file goes; pushing again sends it again and lands.
        monkeypatch.setattr(incoming, "write_piece", real)
        assert await push(net, "debian-xfce") == 0
        assert (net.node.layout.images / "debian-xfce" / "20261127" / "setup" / "disk.qcow2").is_file()
    run(tmp_path, body)


def test_only_admins_and_the_nodes_own_key(tmp_path):
    async def body(net):
        await net.enrol_alice(admin=False)
        built(net.alice_d.layout, "debian-xfce", "20261127", big=MB)
        with pytest.raises(ui.Fatal, match="doesn't have control"):
            await push(net, "debian-xfce")
        # Straight at the node's API too (not only the CLI's check).
        r = await net.alice.post(f"{API}/nodes/lab1/images/debian-xfce/push/20261127", json={})
        assert r.status == 403

        # An admin now; the node has a key of its own and an image (ubuntu-gnome's) trusting it.
        r = await net.n.patch(f"{API}/paired/alice", json={"control": True})
        assert r.status == 200, await r.text()
        from wjtest import util
        own = util.guest_key(net.node.layout).read_text()
        alices = util.key_id(util.guest_key(net.alice_d.layout).with_name("guest_ed25519.pub").read_text())
        # Its own key stays; alice's comes beside it, and the image says it trusts that one.
        assert await push(net, "debian-xfce") == 0
        nl = net.node.layout
        assert nl.guest_key.read_text() == own
        keys = util.guest_keys(nl)
        assert list(keys)[1:] == [alices] and keys[alices].read_text() == net.alice_d.layout.guest_key.read_text()
        assert oct(keys[alices].stat().st_mode & 0o777) == "0o600"
        meta = json.loads((nl.images / "debian-xfce" / "20261127" / "image.json").read_text())
        assert meta["guest_key"] == alices
        # Its VMs are offered that key first, then the node's own.
        from wjtest.catalog import guests
        from wjtest.providers.qemu import VM
        opts = VM(guests.load("debian-xfce", nl), nl).key_opts()
        assert [opts[i + 1] for i, o in enumerate(opts) if o == "-i"] == [str(keys[alices]), str(nl.guest_key)]
        # The node hands all of them to its users' CLIs (remote SSH), and says which a VM wants.
        r = await net.alice.get(f"{API}/nodes/lab1/guest-keys")
        assert [k["id"] for k in await r.json()] == list(keys)
        # Sent on from there, the image goes with the key it trusts, not the node's own.
        from wjtest.sharing import copyunits
        assert copyunits.guest_key(nl, "debian-xfce", "20261127")["private"] == net.alice_d.layout.guest_key.read_text()
        assert copyunits.guest_key(nl)["private"] == own
        # Again, another version: the key is known there already.
        built(net.alice_d.layout, "debian-xfce", "20261128", big=MB)
        assert await push(net, "debian-xfce") == 0
        assert len(util.guest_keys(nl)) == 2

        # --replace-key: the node's own becomes alice's (the old one kept beside it, renamed).
        built(net.alice_d.layout, "debian-xfce", "20261129", big=MB)
        assert await push(net, "debian-xfce", "--replace-key") == 0
        assert nl.guest_key.read_text() != own
        assert any(p.name.startswith("guest_ed25519.replaced-") for p in nl.guest_key.parent.iterdir())
    run(tmp_path, body)


def test_machine_definition_comes_along(tmp_path, monkeypatch):
    async def body(net):
        await net.enrol_alice(admin=True)
        # A machine only alice has (the tests' daemons share one configuration: it goes from
        # it as the push begins, as if the node had never had it).
        cfg = machines.user_dir()
        shutil.copy(cfg / "debian-xfce.toml", cfg / "deb-pushed.toml")
        built(net.alice_d.layout, "deb-pushed", "20261127", big=MB)
        real = imagepush.definition_text

        def then_gone(name):
            text = real(name)
            (cfg / f"{name}.toml").unlink()
            return text
        monkeypatch.setattr(imagepush, "definition_text", then_gone)
        assert await push(net, "deb-pushed") == 0
        text = (cfg / "deb-pushed.toml").read_text()
        assert text.startswith("# Pushed here by alice") and 'from = "debian-13"' in text

        # A machine of that name that's another system here: refused.
        (cfg / "fedora-kde.toml").write_text((cfg / "fedora-kde.toml").read_text())
        with pytest.raises(incoming.PushError, match="another machine"):
            incoming._same_machine("x", incoming._definition("x", 'from = "debian-13"\ndesktop = "xfce"\n'),
                                   incoming._definition("x", (cfg / "fedora-kde.toml").read_text()))
    run(tmp_path, body)


def test_node_refuses_bad_paths(tmp_path):
    from wjtest import config
    layout = config.Layout(tmp_path / "n")
    layout.init()
    for bad in ("../x", "/etc/passwd", "a/../../b", "", "a//b", ".hidden"):
        with pytest.raises(incoming.PushError):
            incoming.check_path(bad)
    with pytest.raises(incoming.PushError):
        incoming.check_names("debian-xfce", "../20261127")
    with pytest.raises(incoming.PushError, match="base disk"):
        incoming.begin(layout, "debian-xfce", "1", {"files": [{"path": "x", "size": 1, "sha256": "0" * 64}]})
