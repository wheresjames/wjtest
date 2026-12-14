"""macOS guests: the typing recipes, the RFB client, the VZ provider's own parts.
None of it needs a Mac: the screen is a fake, the VNC server a script."""

from __future__ import annotations

import base64
import gzip
import json
import socket
import struct
import threading
from pathlib import Path

import pytest

from test_daemon import client_for, daemon  # noqa: F401 (fixture)

from wjtest.catalog import blueprints
from wjtest import config
from wjtest.catalog import guests, machines
from wjtest.screen import keyseq
from wjtest import ui
from wjtest.agent.image import Image
from wjtest.daemon.rfb import vnc_response
from wjtest.providers import qemu, vz
from wjtest.screen.rfbclient import RFB, RFBError

RECIPES = Path(vz.__file__).resolve().parent.parent / "recipes"


# ---- keyseq: recipes -----------------------------------------------------------------------------
def test_parse_tokens():
    assert keyseq.parse("ab<tab><s-tab><cmd-space>c") == [
        ("text", "ab"), ("key", ["tab"]), ("key", ["shift", "tab"]), ("key", ["cmd", "space"]), ("text", "c")]
    assert keyseq.parse("<wait 2.5><change><settle 30><screen 9>") == [
        ("wait", 2.5), ("change", 90), ("settle", 30), ("screen", 9)]
    assert keyseq.parse("<click 10 20>x<lt>y") == [("click", (10, 20)), ("text", "x"), ("text", "<"), ("text", "y")]


@pytest.mark.parametrize("bad", ["<hyper-x>", "<wait x>", "<click 1>"])
def test_parse_refuses(bad):
    with pytest.raises(keyseq.RecipeError):
        keyseq.parse(bad)


def test_the_macos_15_recipe_loads():
    steps = keyseq.load(RECIPES / "blueprints" / "macos-15" / "install" / "setup.toml")
    names = [s.name for s in steps]
    assert names[0] == "Hello" and "Create a Mac Account" in names
    assert names[-1].startswith("Terminal")
    assert "{bootstrap}" in steps[-1].keys and "{password}" in steps[-1].keys


class FakeScreen:
    """A screen whose picture changes when told to: a page turns on the N-th input."""

    def __init__(self, turn_on: int = 1):
        self.inputs: list = []
        self.turn_on = turn_on
        self.page = 0

    def screenshot(self) -> Image:
        v = 40 + 100 * self.page
        return Image(64, 40, bytes([v, v, v]) * (64 * 40))

    def _input(self, what) -> None:
        self.inputs.append(what)
        if len(self.inputs) == self.turn_on:
            self.page += 1

    def key(self, *keys):
        self._input(("key", keys))

    def type(self, text):
        self._input(("type", text))

    def click(self, x, y):
        self._input(("click", x, y))


def test_values_are_typed_never_parsed():
    s = FakeScreen(turn_on=99)
    r = keyseq.Runner(s, log=lambda m: None, quiet_s=0)
    r.play("{user}<tab>{password}", {"user": "tester", "password": "<a> {x}"})
    assert s.inputs == [("type", "tester"), ("key", ("tab",)), ("type", "<a> {x}")]


def test_change_waits_for_the_screen_before_the_last_input():
    s = FakeScreen(turn_on=1)
    r = keyseq.Runner(s, log=lambda m: None, quiet_s=0.1)
    r.play("<space>")                       # the page turns as it's pressed
    r.play("<change 5><tab>")               # sees that turn, though it was over before it looked
    assert s.inputs[-1] == ("key", ("tab",))


def test_change_times_out_when_nothing_changes():
    s = FakeScreen(turn_on=99)
    r = keyseq.Runner(s, log=lambda m: None, quiet_s=0.1)
    r.play("<space>")
    with pytest.raises(keyseq.RecipeError, match="did not change"):
        r.play("<change 1>")


def test_run_from_a_step_skips_its_wait(tmp_path):
    steps = [keyseq.Step("one", "<change 1>a"), keyseq.Step("two", "<change 1>b")]
    s = FakeScreen(turn_on=99)
    keyseq.Runner(s, shots=tmp_path, log=lambda m: None, quiet_s=0).run(steps, {}, start=1)
    assert s.inputs == [("type", "b")]
    assert (tmp_path / "02-two.png").is_file()


# ---- the RFB client, against a scripted server ----------------------------------------------------
def fake_vnc(password: str | None, frames: list[bytes], w: int = 4, h: int = 2, ignore_first: bool = False):
    """A VNC server for one client: the handshake (no auth or VNC auth), then one Raw update per
    frame, answering the first request in full and later ones only while frames remain (as VZ's
    server: an unchanged screen gets no reply). Returns (client socket, the client's events)."""
    a, b = socket.socketpair()
    events: list[bytes] = []

    def serve():
        b.sendall(b"RFB 003.008\n")
        b.recv(12)
        if password:
            b.sendall(b"\x01\x02")
            assert b.recv(1) == b"\x02"
            ch = bytes(range(16))
            b.sendall(ch)
            ok = b.recv(16) == vnc_response(password, ch)
            b.sendall(struct.pack(">I", 0 if ok else 1))
            if not ok:
                return
        else:
            b.sendall(b"\x01\x01")
            b.recv(1)
            b.sendall(struct.pack(">I", 0))
        b.recv(1)
        name = b"fake"
        b.sendall(struct.pack(">HH", w, h) + bytes(16) + struct.pack(">I", len(name)) + name)
        left = list(frames)
        ignore = [ignore_first]
        buf = b""
        while True:
            try:
                chunk = b.recv(4096)
            except OSError:
                return
            if not chunk:
                return
            buf += chunk
            while buf:
                t = buf[0]
                size = {0: 20, 2: 4 + 4 * struct.unpack(">H", buf[2:4])[0] if len(buf) >= 4 else 999, 3: 10, 4: 8, 5: 6}.get(t, 1)
                if len(buf) < size:
                    break
                msg, buf = buf[:size], buf[size:]
                if t == 3 and ignore[0]:
                    ignore[0] = False                         # as TightVNC: the first request unanswered
                elif t == 3 and left:
                    px = left.pop(0)
                    b.sendall(struct.pack(">BxH", 0, 1) + struct.pack(">HHHHi", 0, 0, w, h, 0) + px)
                elif t in (4, 5):
                    events.append(msg)

    threading.Thread(target=serve, daemon=True).start()
    return a, events


def bgrx(rgb: tuple[int, int, int], n: int) -> bytes:
    r, g, bl = rgb
    return bytes([bl, g, r, 0]) * n


def test_rfb_keeps_the_screen_and_applies_updates():
    sock, _ = fake_vnc(None, [bgrx((255, 0, 0), 8), bgrx((0, 0, 255), 8)])
    v = RFB(sock)
    v._handshake(None)
    assert (v.width, v.height, v.name) == (4, 2, "fake")
    assert v.screenshot().data[:3] == bytes([255, 0, 0])
    assert v.screenshot().data[:3] == bytes([0, 0, 255])       # the change
    assert v.screenshot(quiet=0.2).data[:3] == bytes([0, 0, 255])   # no reply: still the last screen
    v.close()


def test_rfb_asks_again_when_the_first_full_request_is_ignored():
    sock, _ = fake_vnc(None, [bgrx((9, 8, 7), 8)], ignore_first=True)
    v = RFB(sock)
    v._handshake(None)
    assert v.screenshot(timeout=5, ask_again=0.2).data[:3] == bytes([9, 8, 7])
    v.close()


def test_rfb_password():
    sock, _ = fake_vnc("secret", [bgrx((1, 2, 3), 8)])
    v = RFB(sock)
    v._handshake("secret")
    assert v.screenshot().data[:3] == bytes([1, 2, 3])
    sock2, _ = fake_vnc("secret", [])
    with pytest.raises(RFBError, match="refused the password"):
        RFB(sock2)._handshake("wrong")


def test_rfb_typing_sends_shift_for_capitals_and_cmd_is_alt():
    sock, events = fake_vnc(None, [bgrx((0, 0, 0), 8)])
    v = RFB(sock)
    v._handshake(None)
    v.type("aB")
    v.key("cmd", "space")
    v.screenshot()                     # a round trip: the events are in by then
    keys = [(struct.unpack(">BBxxI", e)[1], struct.unpack(">BBxxI", e)[2]) for e in events if e[0] == 4]
    assert keys == [(1, ord("a")), (0, ord("a")), (1, 0xFFE1), (1, ord("B")), (0, ord("B")), (0, 0xFFE1),
                    (1, 0xFFE9), (1, 0x20), (0, 0x20), (0, 0xFFE9)]


# ---- the provider's own parts ------------------------------------------------------------------------
def test_mac_addresses_are_local_and_stable():
    a = vz.mac_address("macos-15/l-1")
    assert a == vz.mac_address("macos-15/l-1") != vz.mac_address("macos-15/l-2")
    assert a.startswith("02:") and len(a.split(":")) == 6


@pytest.mark.parametrize("text,mib", [("8G", 8192), ("6144M", 6144), ("4096", 4096), ("1.5G", 1536)])
def test_memory_sizes(text, mib):
    assert vz.memory_mib(text) == mib


def test_the_bootstrap_value_is_the_script_with_its_values():
    value = vz.bootstrap_value("ssh-ed25519 AAAAkey wjtest-guest")
    assert set(value) <= set("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/=")
    script = gzip.decompress(base64.b64decode(value)).decode()
    assert "ssh-ed25519 AAAAkey wjtest-guest" in script and "{" + "ssh_key}" not in script
    assert "tester ALL=(ALL) NOPASSWD: ALL" in script
    relay = base64.b64decode(script.split("echo '")[2].split("'")[0])
    assert relay == (RECIPES / "macos" / "vsock-relay.pl").read_bytes()


def test_macos_blueprint_validates_and_names_its_cpu():
    bp = blueprints.load("macos-15")
    assert blueprints.validate(bp.manifest, files=bp.files) == []
    e = blueprints.entry(bp)
    assert e["os"] == "macos" and e["source_kind"] == "ipsw" and e["arches"] == ["aarch64"]


def test_macos_versions_extend_the_family_and_its_files_are_a_contract(tmp_path):
    # OS families: the typed files are the blueprints', the family's shared.
    fam = blueprints.load("macos")
    assert fam.abstract and "install/recovery.toml" in fam.files and "install/setup.toml" not in fam.files
    for v in ("macos-15", "macos-26", "macos-27"):
        bp = blueprints.load(v)
        assert not bp.abstract and bp.chain == [v, "macos"] and bp.file_owner["install/recovery.toml"] == "macos"
        assert bp.manifest["source"]["kind"] == "ipsw" and bp.manifest["system"]["memory"] == "8G"
        assert not any(k.endswith("_recipe") for k in bp.manifest.get("settings", {}))
    assert "install/provisioned.toml" in blueprints.load("macos-27").files
    assert "macos" not in machines.catalog() and "macos-15" in machines.catalog()
    # What a VM types comes from its blueprint; one without it says so.
    lay = config.Layout(tmp_path)
    vm = qemu.VM(guests.Guest("m", {**guests.DEFAULTS, "GUEST_OS": "macos", "GUEST_CATALOG": "macos-26"}, lay), lay)
    assert vm.install_recipe("install/setup.toml") == blueprints.load("macos-26").files["install/setup.toml"]
    with pytest.raises(ui.Fatal, match="no install/provisioned.toml"):
        vm.install_recipe("install/provisioned.toml")
    # The contract: missing, malformed, unknown values, no way in.
    m = blueprints.load("macos-15").manifest
    good = dict(blueprints.load("macos-15").files)
    assert blueprints.install_problems(m, good) == []
    assert any("install/setup.toml missing" in e for e in blueprints.install_problems(m, {k: v for k, v in good.items() if k != "install/setup.toml"}))
    assert blueprints.install_problems(m, {"install/recovery.toml": good["install/recovery.toml"]}, family=True) == []
    bad = {**good, "install/setup.toml": '[[step]]\nkeys = "<frob>{bootstrap}"\n'}
    assert any(e.startswith("install/setup.toml: <frob>") for e in blueprints.install_problems(m, bad))
    bad = {**good, "install/setup.toml": '[[step]]\nkeys = "{username}{bootstrap}"\n'}
    assert any("{username} isn't a value" in e for e in blueprints.install_problems(m, bad))
    bad = {**good, "install/setup.toml": '[[step]]\nkeys = "{user}<enter>"\n'}
    assert any("no step types {bootstrap}" in e for e in blueprints.install_problems(m, bad))


def test_ipsw_sources_are_macos_only():
    m = {"blueprint": {"name": "x"}, "source": {"kind": "ipsw", "url": "latest"}, "access": {"kind": "unattended"},
         "system": {"os": "linux", "family": "apt"}}
    assert any("ipsw" in e for e in blueprints.validate(m))


def test_a_macos_guest_gets_the_vz_provider(tmp_path):
    lay = config.Layout(tmp_path)
    g = guests.Guest("m", {**guests.DEFAULTS, "GUEST_OS": "macos"}, lay)
    assert type(qemu.VM(g, lay)) is vz.MacVM
    assert g.disk == g.instance / "vm" / "disk.raw"
    assert type(qemu.VM(guests.Guest("d", dict(guests.DEFAULTS), lay), lay)) is qemu.VM


def test_a_macos_instance_is_a_clone_of_the_image(tmp_path):
    lay = config.Layout(tmp_path)
    g = guests.Guest("m", {**guests.DEFAULTS, "GUEST_OS": "macos"}, lay)
    base = g.images_dir / "20261125" / "base.vz"
    base.mkdir(parents=True)
    for f in ("disk.raw", "aux.img", "hardware-model", "machine-id"):
        (base / f).write_bytes(f.encode())
    (base.parent / "image.json").write_text("{}")
    g.current_link.symlink_to("20261125")
    assert g.image() == base.parent
    vm = qemu.VM(g, lay)
    vm.ensure_instance()
    assert (vm.vm_dir / "disk.raw").read_bytes() == b"disk.raw"
    meta = g.instance_meta()
    assert meta["on"] == "base@20261125" and meta["mac"].startswith("02:77:6a:")
    with pytest.raises(Exception, match="has no layer some-project-layer"):
        qemu.VM(guests.Guest("m", g.conf, lay, "l-2"), lay).ensure_instance("some-project-layer")


def test_a_macos_project_layer_is_a_vm_directory(tmp_path):
    from wjtest.catalog import layers
    lay = config.Layout(tmp_path)
    d = lay.layers / "m" / "proj-abc"
    (d / "vm").mkdir(parents=True)
    (d / "vm" / "disk.raw").write_bytes(b"layer")
    (d / "layer.json").write_text('{"kind": "project"}')
    x = layers.layer_at(lay, "m", "proj-abc")
    assert x.kind == "project" and x.disk == d / "vm" / "disk.raw"
    g = guests.Guest("m", {**guests.DEFAULTS, "GUEST_OS": "macos"}, lay, "l-1")
    vm = qemu.VM(g, lay)
    vm.ensure_instance("proj-abc")
    assert (vm.vm_dir / "disk.raw").read_bytes() == b"layer" and g.instance_meta()["layer"] == "proj-abc"


def test_a_macos_image_shows_its_disks_in_the_tree(tmp_path):
    from wjtest.catalog import disktree
    lay = config.Layout(tmp_path)
    g = guests.Guest("m", {**guests.DEFAULTS, "GUEST_OS": "macos"}, lay)
    base = g.images_dir / "20261125" / "base.vz"
    base.mkdir(parents=True)
    (base / "disk.raw").write_bytes(b"d" * 8192)
    (base / "aux.img").write_bytes(b"a" * 8192)
    (base.parent / "image.json").write_text('{"os": "macos", "flat": true}')
    g.current_link.symlink_to("20261125")
    d = lay.layers / "m" / "proj-abc"
    (d / "vm").mkdir(parents=True)
    (d / "vm" / "disk.raw").write_bytes(b"layer")
    (d / "layer.json").write_text('{"kind": "project", "image": "20261125", "parent": {"kind": "base", "key": "base"}}')
    qemu.VM(guests.Guest("m", g.conf, lay, "l-1"), lay).ensure_instance("proj-abc")
    qemu.VM(guests.Guest("m", g.conf, lay, "l-2"), lay).ensure_instance()

    nodes = disktree.tree(g, lay)
    by = {(n["kind"], n.get("version") or n.get("key") or n.get("instance")): n for n in nodes}
    b = by["base", "20261125"]
    assert not b["missing"] and b["spec"] == "base@20261125"
    assert b["bytes"] == disktree.allocated(base / "disk.raw") + disktree.allocated(base / "aux.img") > 0
    assert by["project", "proj-abc"]["parent"] == b["id"]                 # an APFS clone: by its layer.json
    assert by["instance", "l-1"]["parent"] == by["project", "proj-abc"]["id"]
    assert by["instance", "l-2"]["parent"] == b["id"] and not by["instance", "l-2"]["empty"]


def test_a_macos_layer_on_the_setup_goes_under_it_not_under_other_disks(tmp_path):
    """An environment's layer (or a project's) built on a macOS image's setup: its layer.json's
    parent is the setup ({kind: setup, key: setup}), and it's shown under it."""
    from wjtest.catalog import disktree
    lay = config.Layout(tmp_path)
    g = guests.Guest("m", {**guests.DEFAULTS, "GUEST_OS": "macos"}, lay)
    img = g.images_dir / "20261201"
    (img / "base.vz").mkdir(parents=True)
    (img / "base.vz" / "disk.raw").write_bytes(b"d" * 8192)
    (img / "image.json").write_text('{"os": "macos"}')
    (img / "setup" / "vm").mkdir(parents=True)
    (img / "setup" / "vm" / "disk.raw").write_bytes(b"s" * 8192)
    (img / "setup" / "layer.json").write_text('{"kind": "setup"}')
    g.current_link.symlink_to("20261201")
    d = lay.layers / "m" / "tools-abc-123"
    (d / "vm").mkdir(parents=True)
    (d / "vm" / "disk.raw").write_bytes(b"layer")
    (d / "layer.json").write_text('{"kind": "project", "image": "20261201", "tools": {"toolsets": ["cmake"]},'
                                  ' "parent": {"kind": "setup", "key": "setup"}}')
    nodes = disktree.tree(g, lay)
    by = {(n["kind"], n.get("version") or n.get("key")): n for n in nodes}
    setup = next(n for n in nodes if n["kind"] == "setup")
    assert by["project", "tools-abc-123"]["parent"] == setup["id"]


def test_a_macos_vm_with_its_network_blocked_starts_without_one_watched_from_boot(tmp_path, monkeypatch):
    """network = "off": wjtest-vz's card that nothing answers (--network off), what the guest
    sends captured from boot for the Network tab (as QEMU's blocked machines)."""
    lay = config.Layout(tmp_path)
    started = []
    monkeypatch.setattr(vz, "helper", lambda layout: Path("/bin/wjtest-vz"))
    monkeypatch.setattr(qemu, "spawn", lambda cmd, log: started.append(cmd))
    monkeypatch.setattr(vz.time, "sleep", lambda s: None)    # its wait for the VM: none here
    for net, conf in (("on", {}), ("off", {"GUEST_NETWORK": "off"})):
        g = guests.Guest("m", {**guests.DEFAULTS, "GUEST_OS": "macos", **conf}, lay, f"i-{net}")
        g.instance.mkdir(parents=True)
        (g.instance / "instance.json").write_text('{"mac": "02:77:6a:00:00:01"}')
        vm = qemu.VM(g, lay)
        monkeypatch.setattr(vm, "running", lambda: False)
        with pytest.raises(ui.Fatal):                       # it never comes up here
            vm.start(2222, cpus="4", memory_mib=8192, log=tmp_path / "log", blocked=net == "off")
    on, off = started
    assert "--network" not in on and "--capture" not in on
    # The guest's way back to wjtest: vsock 7301 runs this VM's guest-progress, as QEMU's 10.0.2.100.
    ep = on[on.index("--guest-endpoint") + 1]
    assert ep.startswith("7301=") and ep.endswith("guest-progress m/i-on")
    assert off[off.index("--network") + 1] == "off"
    assert off[off.index("--capture") + 1] == str(lay.instances / "m" / "i-off" / "net" / "boot.pcap")


# ---- saved state: leases restore instead of booting ---------------------------------------
def mac_image(lay):
    """A macOS machine with a built image (its base layer: a VM directory)."""
    g = guests.Guest("m", {**guests.DEFAULTS, "GUEST_OS": "macos"}, lay)
    base = g.images_dir / "20261125" / "base.vz"
    base.mkdir(parents=True)
    for f in ("disk.raw", "aux.img", "hardware-model", "machine-id"):
        (base / f).write_bytes(f.encode())
    (base.parent / "image.json").write_text("{}")
    g.current_link.symlink_to("20261125")
    return g


class FakeHelper:
    """wjtest-vz as MacVM sees it: start (booted or restored), save (state written, VM gone)."""

    def __init__(self, monkeypatch, *, restore_fails=0):
        self.starts, self.saves, self.restore_fails = [], [], restore_fails
        self.up = set()
        monkeypatch.setattr(vz.MacVM, "start", lambda vm, port, **k: self.start(vm, port, **k))
        monkeypatch.setattr(vz.MacVM, "running", lambda vm: vm.g.instance in self.up)
        monkeypatch.setattr(vz.MacVM, "wait_ssh", lambda vm, *a, **k: True)
        monkeypatch.setattr(vz.MacVM, "ssh_ok", lambda vm, cmd: True)
        monkeypatch.setattr(vz.MacVM, "kill", lambda vm, quiet=False: self.up.discard(vm.g.instance))
        monkeypatch.setattr(vz, "control", self.control)
        monkeypatch.setattr(vz.time, "sleep", lambda s: None)
        monkeypatch.setattr(vz.util, "du", lambda p: "8.0G")

    def start(self, vm, port, *, restore=None, **opts):
        state = restore.read_bytes() if restore else None
        self.starts.append((vm.g.instance_name, vm.g.instance_meta()["mac"], state))
        if restore and self.restore_fails:
            self.restore_fails -= 1
            raise ui.Fatal("wjtest-vz did not start m:\nrestore: incompatible")
        self.up.add(vm.g.instance)

    def control(self, sock, cmd, timeout=60, **args):
        inst = Path(args["path"]).parent
        Path(args["path"]).write_bytes(b"memory of " + inst.name.encode())
        self.saves.append(inst.name)
        self.up.discard(inst)
        return {"ok": True}


def test_the_first_lease_boots_and_saves_the_next_restores(tmp_path, monkeypatch):
    lay = config.Layout(tmp_path)
    g = mac_image(lay)
    h = FakeHelper(monkeypatch)
    a = qemu.VM(guests.Guest("m", g.conf, lay, "l-1"), lay)
    a.up()
    # Booted with the first snapshot MAC, saved, kept as the layer's, restored from its own state.
    from wjtest.catalog import layers
    warm = layers.top_of(g.image()).dir / "warm" / "nat-0"
    assert h.saves == ["l-1"] and [s[2] for s in h.starts] == [None, b"memory of l-1"]
    assert h.starts[0][1] == vz.warm_mac(0)
    assert (warm / "vm" / "disk.raw").read_bytes() == b"disk.raw" and (warm / vz.STATE_FILE).is_file()
    assert json_of(warm / "warm.json")["memory"] == "8G" and not (a.g.instance / vz.STATE_FILE).exists()

    # The next lease, while the first runs: the other MAC, no snapshot for it yet: boots and saves.
    b = qemu.VM(guests.Guest("m", g.conf, lay, "l-2"), lay)
    b.up()
    assert h.starts[2][1] == vz.warm_mac(1) and h.starts[2][2] is None and (warm.parent / "nat-1").is_dir()

    # Once the first is gone: a third lease restores the first snapshot without booting.
    h.up.discard(a.g.instance)
    (a.g.instance / "pid").unlink(missing_ok=True)
    import os
    os.utime(a.g.instance / "instance.json", (0, 0))          # not a recent one, starting
    c = qemu.VM(guests.Guest("m", g.conf, lay, "l-3"), lay)
    c.up()
    assert h.starts[-1] == ("l-3", vz.warm_mac(0), b"memory of l-1") and h.saves == ["l-1", "l-2"]
    assert not (c.g.instance / vz.STATE_FILE).exists()          # used up: good only with that disk


def test_a_saved_state_that_doesnt_fit_is_thrown_away(tmp_path, monkeypatch):
    lay = config.Layout(tmp_path)
    g = mac_image(lay)
    FakeHelper(monkeypatch)
    qemu.VM(guests.Guest("m", g.conf, lay, "l-1"), lay).up()            # makes nat-0
    from wjtest.catalog import layers
    warm = layers.top_of(g.image()).dir / "warm" / "nat-0"
    h = FakeHelper(monkeypatch, restore_fails=1)        # the old snapshot's; a fresh one's fits
    (lay.instances / "m").joinpath("l-1", "instance.json").unlink()   # gone: its MAC free again
    c = qemu.VM(guests.Guest("m", g.conf, lay, "l-2"), lay)
    c.up()
    # Tried, then booted, saved again as the layer's snapshot, and restored from that.
    assert [s[2] for s in h.starts] == [b"memory of l-1", None, b"memory of l-2"]
    assert (c.vm_dir / "disk.raw").read_bytes() == b"disk.raw"
    assert json_of(warm / "warm.json")["from"] == "m/l-2"


def test_other_sizes_or_both_macs_in_use_boot(tmp_path, monkeypatch):
    lay = config.Layout(tmp_path)
    g = mac_image(lay)
    vm = qemu.VM(guests.Guest("m", g.conf, lay, "l-9"), lay)
    from wjtest.catalog import layers
    top = layers.top_of(g.image())
    d, mac = vm._pick_warm(top, {"cpus": "4", "memory": "8G"}, "nat")
    assert d == top.dir / "warm" / "nat-0" and mac == vz.warm_mac(0)
    d.mkdir(parents=True)
    (d / "warm.json").write_text('{"cpus": "4", "memory": "8G"}')
    assert vm._pick_warm(top, {"cpus": "6", "memory": "8G"}, "nat") == (None, None)
    assert vm._pick_warm(top, {"cpus": "4", "memory": "8G", "sound": True}, "nat") == (None, None)  # a sound card now
    for i in (0, 1):                                                  # two others starting
        o = lay.instances / "m" / f"o-{i}"
        o.mkdir(parents=True)
        (o / "instance.json").write_text(f'{{"mac": "{vz.warm_mac(i)}"}}')
    assert vm._pick_warm(top, {"cpus": "4", "memory": "8G"}, "nat") == (None, None)
    monkeypatch.setenv("WJTEST_VZ_WARM", "0")
    assert not vz.warm_on()


def test_a_layer_that_cant_be_saved_boots_from_then_on(tmp_path, monkeypatch):
    """A save that fails (and takes the machine with it) leaves the lease booted again and the
    layer marked: its next leases boot as before, with no save tried, until wjtest-vz changes."""
    lay = config.Layout(tmp_path)
    g = mac_image(lay)
    h = FakeHelper(monkeypatch)

    def failing(sock, cmd, timeout=60, **args):
        h.up.discard(Path(args["path"]).parent)              # the machine stops with it
        return {"error": "save: The virtual machine stopped unexpectedly."}
    monkeypatch.setattr(vz, "control", failing)
    a = qemu.VM(guests.Guest("m", g.conf, lay, "l-1"), lay)
    a.up()
    assert a.running() and [s[2] for s in h.starts] == [None, None]     # booted, and booted again
    from wjtest.catalog import layers
    marker = layers.top_of(g.image()).dir / "warm" / "unsavable.json"
    assert json_of(marker)["helper"] == vz.helper_stamp() and "stopped" in json_of(marker)["error"]
    assert a._pick_warm(layers.top_of(g.image()), {"cpus": "4", "memory": "8G"}, "nat") == (None, None)
    marker.write_text('{"helper": "an-older-one"}')
    assert a._pick_warm(layers.top_of(g.image()), {"cpus": "4", "memory": "8G"}, "nat")[0] is not None


def test_a_locked_session_neither_restores_nor_saves(tmp_path, monkeypatch):
    """While the node user's screen is locked its keybag is, and a save would stop the machine:
    leases boot, nothing is saved, and the layer isn't marked (unlocked, the next one saves)."""
    lay = config.Layout(tmp_path)
    g = mac_image(lay)
    h = FakeHelper(monkeypatch)
    monkeypatch.setattr(vz.hostos, "session_locked", lambda uid=None: True)
    a = qemu.VM(guests.Guest("m", g.conf, lay, "l-1"), lay)
    a.up()
    from wjtest.catalog import layers
    warm = layers.top_of(g.image()).dir / "warm"
    assert h.saves == [] and [s[2] for s in h.starts] == [None] and not warm.exists()
    monkeypatch.setattr(vz.hostos, "session_locked", lambda uid=None: False)
    b = qemu.VM(guests.Guest("m", g.conf, lay, "l-2"), lay)
    b.up()
    assert h.saves == ["l-2"] and (warm / "nat-0" / vz.STATE_FILE).is_file()


def test_a_screen_locked_during_the_boot_skips_the_save(tmp_path, monkeypatch):
    lay = config.Layout(tmp_path)
    g = mac_image(lay)
    h = FakeHelper(monkeypatch)
    calls = iter([False, True])                       # unlocked when picked, locked by the save
    monkeypatch.setattr(vz.hostos, "session_locked", lambda uid=None: next(calls))
    a = qemu.VM(guests.Guest("m", g.conf, lay, "l-1"), lay)
    a.up()
    from wjtest.catalog import layers
    assert h.saves == [] and a.running()
    assert not (layers.top_of(g.image()).dir / "warm" / "unsavable.json").exists()


def test_markers_made_while_locked_are_tried_again(tmp_path, monkeypatch):
    lay = config.Layout(tmp_path)
    g = mac_image(lay)
    vm = qemu.VM(guests.Guest("m", g.conf, lay, "l-9"), lay)
    from wjtest.catalog import layers
    top = layers.top_of(g.image())
    marker = top.dir / "warm" / "unsavable.json"
    marker.parent.mkdir(parents=True)
    run = {"cpus": "4", "memory": "8G"}
    import json
    marker.write_text(json.dumps({"helper": vz.helper_stamp(), "locked": True}))
    assert vm._pick_warm(top, run, "nat")[0] is not None
    marker.write_text(json.dumps({"helper": vz.helper_stamp(), "locked": False}))
    assert vm._pick_warm(top, run, "nat") == (None, None)


def json_of(p: Path) -> dict:
    import json
    return json.loads(p.read_text())


def test_a_macos_images_restore_image_is_its_download_not_an_import(tmp_path):
    import json
    from wjtest.catalog import disktree

    class G:
        windows = False

        def __getitem__(self, k):
            return ""
    (tmp_path / "UniversalMac_27.2.1_26B131_Restore.ipsw").write_bytes(b"PK")
    rec = disktree.record_source(tmp_path / "UniversalMac_27.2.1_26B131_Restore.ipsw", "", "restore image")
    out = disktree.source_files(G(), tmp_path, json.loads(json.dumps({"os": "macos", "source": "wjtest vm create",
                                                                     "sources": [rec]})), tmp_path)
    assert out["imported"] == "" and out["files"][0]["format"] == "ipsw" and out["files"][0]["present"]
    # A version whose build stopped before it wrote its record says so.
    assert disktree.source_files(G(), tmp_path, {}, tmp_path).get("unfinished") is True
    # Downloaded again since (the same name, another size): not the file it was made from.
    (tmp_path / "UniversalMac_27.2.1_26B131_Restore.ipsw").write_bytes(b"PK again")
    f = disktree.source_files(G(), tmp_path, {"sources": [rec]}, tmp_path)["files"][0]
    assert f["replaced"] and not f["present"] and f["bytes"] == rec["bytes"]


def test_a_mac_can_be_set_up_by_hand():
    from wjtest.catalog import blueprints, machines
    from wjtest import ui as _ui
    name, path = machines.add("macos-26", name="mac-hand", by_hand=True)
    assert 'install = "bootstrap"' in path.read_text()
    assert machines.load_settings(name)["GUEST_INSTALL"] == "bootstrap"
    with pytest.raises(_ui.Fatal, match="macOS machines"):
        machines.add("debian-13", desktop="xfce", name="lin-hand", by_hand=True)
    # A blueprint may say so itself: a restore image reached by bootstrap.
    m = {"blueprint": {"name": "x"}, "source": {"kind": "ipsw", "url": "latest"}, "access": {"kind": "bootstrap"},
         "system": {"os": "macos"}}
    assert blueprints.validate(m) == []


def test_the_install_screen_of_a_mac_set_up_by_hand(daemon, monkeypatch):  # noqa: F811
    import asyncio
    import json

    from wjtest.catalog import machines
    from wjtest.providers import vz
    machines.add("macos-26", name="mac-hand", by_hand=True)
    stage = daemon.layout.state / "install-mac-hand"
    stage.mkdir(parents=True)
    (stage / "install.json").write_text(json.dumps({"image": "/x", "started": 1.0, "source": "U.ipsw", "kind": "ipsw",
                                                    "line": "curl -fsSL http://192.168.64.1:4242/bootstrap | sudo sh",
                                                    "user": "tester", "password": "tester"}))
    (stage / "control.sock").write_text("")
    killed = []
    monkeypatch.setattr(vz, "control", lambda sock, cmd, **k: killed.append(cmd) or {})

    async def go():
        c, h = await client_for(daemon)
        try:
            x = await (await c.get("/api/v1/images/mac-hand/install", headers=h)).json()
            assert x["kind"] == "ipsw" and x["macos"] and x["account"] == ["tester", "tester"]
            assert x["lines"] == {"macos": "curl -fsSL http://192.168.64.1:4242/bootstrap | sudo sh"}
            assert (await c.post("/api/v1/images/mac-hand/install/finish", headers=h)).status == 409
            assert (await c.post("/api/v1/images/mac-hand/install/stop", headers=h)).status == 200 and killed == ["kill"]
        finally:
            await c.close()
    asyncio.run(go())


def test_a_new_build_removes_older_failed_ones_keeping_the_last(tmp_path):
    from wjtest import config
    from wjtest.catalog import guests, machines
    from wjtest.providers import vz
    machines.add("macos-26", name="mac-prune")
    layout = config.Layout(tmp_path / "home")
    g = guests.load("mac-prune", layout)
    for v in ("20261201", "20261201.2", "20261201.3", "20261201.4"):
        (g.images_dir / v / "base.vz").mkdir(parents=True)
    (g.images_dir / "20261201.4" / "image.json").write_text("{}")       # finished: stays
    vz.MacVM(g, layout).prune_failed()
    assert sorted(p.name for p in g.images_dir.iterdir()) == ["20261201.3", "20261201.4"]


def _layered_mac(lay, version="20261125"):
    """A macOS image with a base (base.vz) and a setup layer (setup/vm, a clone of it)."""
    g = guests.Guest("m", {**guests.DEFAULTS, "GUEST_OS": "macos"}, lay)
    v = g.images_dir / version
    (v / "base.vz").mkdir(parents=True)
    for f in ("disk.raw", "aux.img"):
        (v / "base.vz" / f).write_bytes(b"base-" + f.encode())
    (v / "setup" / "vm").mkdir(parents=True)
    (v / "setup" / "vm" / "disk.raw").write_bytes(b"setup")
    (v / "setup" / "layer.json").write_text(json.dumps({"kind": "setup", "key": "setup", "image": version, "hash": "h",
                                                        "parent": {"kind": "base", "key": "base"}}))
    (v / "image.json").write_text('{"os": "macos", "layout": "layered", "base_hash": "b"}')
    g.current_link.symlink_to(version)
    return g, v


def test_a_macos_image_has_a_base_and_a_setup_layer(tmp_path):
    from wjtest.catalog import disktree, layers
    lay = config.Layout(tmp_path)
    g, v = _layered_mac(lay)
    s = layers.setup_of(v)
    assert s.kind == "setup" and s.disk == v / "setup" / "vm" / "disk.raw" and not layers.is_flat(v)
    vm = qemu.VM(guests.Guest("m", g.conf, lay, "l-1"), lay)
    vm.ensure_instance()                                     # instances start on the setup layer
    assert (vm.vm_dir / "disk.raw").read_bytes() == b"setup" and vm.g.instance_meta()["on"] == "setup@20261125"
    by = {(n["kind"], n.get("version") or n.get("instance")): n for n in disktree.tree(g, lay)}
    assert by["setup", "20261125"]["parent"] == by["base", "20261125"]["id"]      # a clone of base.vz
    assert by["instance", "l-1"]["parent"] == by["setup", "20261125"]["id"]
    assert by["base", "20261125"]["layout"] == "layered"


def test_setup_again_shares_the_mac_base(tmp_path, monkeypatch):
    from wjtest.catalog import layers
    lay = config.Layout(tmp_path)
    g, v = _layered_mac(lay, "20261120")
    vm = qemu.VM(g, lay)
    built = []

    def fake_setup_layer(image):
        (image / "setup" / "vm").mkdir(parents=True)
        (image / "setup" / "vm" / "disk.raw").write_bytes(b"new setup")
        (image / "setup" / "layer.json").write_text('{"kind": "setup"}')
        built.append(image.name)
    monkeypatch.setattr(vm, "setup_layer", fake_setup_layer)
    vm.setup_again()
    new = g.image()
    assert new != v and built == [new.name]
    assert (new / "base.vz" / "disk.raw").stat().st_ino == (v / "base.vz" / "disk.raw").stat().st_ino   # hard-linked
    assert json.loads((new / "image.json").read_text())["base_from"] == "20261120"
    assert layers.setup_of(new).disk.read_bytes() == b"new setup"
    # The tree: one base, under both versions by name (not its folder, base.vz), current.
    from wjtest.catalog import disktree
    bases = [n for n in disktree.tree(g, lay) if n["kind"] == "base"]
    assert len(bases) == 1 and sorted(bases[0]["versions"]) == sorted([v.name, new.name]) and bases[0]["current"]


def test_a_flat_mac_image_needs_an_update_for_layers(tmp_path):
    lay = config.Layout(tmp_path)
    g = guests.Guest("m", {**guests.DEFAULTS, "GUEST_OS": "macos"}, lay)
    v = g.images_dir / "20261125"
    (v / "base.vz").mkdir(parents=True)
    (v / "base.vz" / "disk.raw").write_bytes(b"d")
    (v / "image.json").write_text('{"os": "macos", "flat": true}')
    g.current_link.symlink_to("20261125")
    with pytest.raises(Exception, match="vm update m"):
        qemu.VM(g, lay).setup_again()


def test_mac_layer_hashes_follow_their_recipes(tmp_path, monkeypatch):
    lay = config.Layout(tmp_path)
    g = guests.Guest("m", {**guests.DEFAULTS, "GUEST_OS": "macos", "GUEST_CATALOG": "macos-26"}, lay)
    vm = qemu.VM(g, lay)
    base, setup = vm.base_hash(), vm.setup_hash()
    g2 = guests.Guest("m", {**g.conf, "GUEST_CATALOG": "macos-15"}, lay)
    vm2 = qemu.VM(g2, lay)
    assert vm2.base_hash() != base and vm2.setup_hash() == setup        # Setup Assistant's recipe: the base's
    hand = qemu.VM(guests.Guest("m", {**g.conf, "GUEST_INSTALL": "bootstrap"}, lay), lay)
    assert hand.base_hash() != base


def test_what_stands_on_a_mac_disk_follows_layer_json(tmp_path):
    # APFS clones have no backing file: a version's Delete must still find its layers and VMs.
    from wjtest.catalog import layers
    lay = config.Layout(tmp_path)
    g, v = _layered_mac(lay)

    def layer(key, parent):
        d = lay.layers / "m" / key
        (d / "vm").mkdir(parents=True)
        (d / "vm" / "disk.raw").write_bytes(key.encode())
        (d / "layer.json").write_text(json.dumps({"kind": "project", "key": key, "image": v.name, "parent": parent}))
    layer("aaaa1111", {"kind": "setup", "key": "setup"})
    layer("bbbb2222", {"kind": "project", "key": "aaaa1111"})          # an environment on an environment
    i = lay.instances / "m" / "l-1"
    (i / "vm").mkdir(parents=True)
    (i / "vm" / "disk.raw").write_bytes(b"i")
    (i / "instance.json").write_text(json.dumps({"on": "bbbb2222"}))
    u = layers.users(lay, "m")
    every = {"layer aaaa1111", "layer bbbb2222", "instance l-1"}
    assert set(u[layers.setup_of(v).disk.resolve()]) == every and set(u[layers.base_of(v).disk.resolve()]) == every
    assert set(u[(lay.layers / "m" / "aaaa1111" / "vm" / "disk.raw").resolve()]) == {"layer bbbb2222", "instance l-1"}
    # What a version's Delete clears: everything on it (daemon/api/images.py, on_it).
    on_it = {w for f, ws in u.items() for w in ws if v.resolve() in f.parents}
    assert on_it == every
