"""The security pieces without a network: identities, fingerprints, pairing codes,
paired computers, the view-only VNC filter, the exposure check, node refs."""

import struct

import pytest

from wjtest import config
from wjtest.cli import doctor
from wjtest.sharing import identity, nodes
from wjtest import ui
from wjtest.daemon import rfb
from wjtest.daemon.remote import NodeError, check_version
from wjtest.daemon.paired import FAIL_LIMIT, PairError, Paired


@pytest.fixture
def me(tmp_path):
    layout = config.Layout(tmp_path / "home")
    layout.init()
    return identity.Identity(layout).ensure()


def test_identity_files_and_fingerprint(me):
    assert oct(me.key.stat().st_mode & 0o777) == "0o600"
    assert oct(me.dir.stat().st_mode & 0o777) == "0o700"
    fp = me.fingerprint
    assert len(fp) == 64
    assert identity.normalize_fp("SHA256:" + ":".join(fp[i:i + 2].upper() for i in range(0, 64, 2))) == fp
    assert identity.normalize_fp(identity.show_fp(fp)) == fp
    with pytest.raises(ui.Fatal):
        identity.normalize_fp("abc")
    cert = identity.load_cert(me.pem)
    assert cert.signature_hash_algorithm.name == "sha256"


def test_rotate_changes_the_fingerprint(me):
    old = me.fingerprint
    was, now = me.rotate()
    assert was == old and now == me.fingerprint != old
    assert me.key.with_suffix(".key.old").exists()


def test_cert_token_roundtrip(me, tmp_path):
    tok = identity.cert_token(me.pem)
    assert tok.startswith("wjtest-cert:") and "\n" not in tok
    assert identity.fingerprint_pem(identity.read_cert_arg(tok)) == me.fingerprint
    assert identity.fingerprint_pem(identity.read_cert_arg(str(me.cert))) == me.fingerprint
    with pytest.raises(ui.Fatal, match="fingerprint alone"):
        identity.read_cert_arg(me.fingerprint)
    with pytest.raises(ui.Fatal, match="damaged"):
        identity.read_cert_arg(tok[:-20])


def test_pairing_code_roundtrip(me):
    code = identity.make_invite(node="lab1", address="lab1.example:7311", enrol_port=7312,
                                fingerprint=me.fingerprint, secret="s3cret")
    assert code.startswith("wjtest-pair:") and identity.is_code(code)
    inv = identity.read_invite(code)
    assert (inv["n"], inv["a"], inv["e"], inv["f"], inv["s"]) == \
        ("lab1", "lab1.example:7311", 7312, me.fingerprint, "s3cret")
    # An invite code from before pairing reads the same.
    old = "wjtest-invite:" + code[len("wjtest-pair:"):]
    assert identity.is_code(old) and identity.read_invite(old)["s"] == "s3cret"
    with pytest.raises(ui.Fatal):
        identity.read_invite("hello")
    assert not identity.is_code("lab1.local")


def test_addresses():
    assert identity.split_address("lab1:7000") == ("lab1", 7000)
    assert identity.split_address("lab1") == ("lab1", 7311)
    assert identity.split_address("[::1]:7000") == ("::1", 7000)
    assert identity.join_address("::1", 7000) == "[::1]:7000"


def test_codes_pair_and_rate_limit(tmp_path, me):
    clock = [1000.0]
    p = Paired(tmp_path / "paired.json", clock=lambda: clock[0])
    code = p.new_code(control=True, by="root")
    for _ in range(FAIL_LIMIT):
        with pytest.raises(PairError):
            p.redeem("guess", me.pem)
    with pytest.raises(PairError, match="too many"):
        p.redeem(code.secret, me.pem)        # even the right one, until the window passes
    clock[0] += 61
    row = p.redeem(code.secret, me.pem, "Lab Box")
    assert row["name"] == "lab-box" and row["control"] and row["fingerprint"] == me.fingerprint
    assert p.trusted_pems() == [me.pem]
    # Paired again (another code): the same row, its access as the new code says.
    row = p.redeem(p.new_code(control=False, by="root").secret, me.pem, "other")
    assert row["name"] == "lab-box" and not row["control"] and len(p.computers) == 1
    with pytest.raises(PairError, match="not a certificate"):
        p.add("x", "nope")


def test_one_address_guessing_doesnt_lock_others_out(tmp_path, me):
    from wjtest.daemon.paired import FAIL_LIMIT_ALL
    clock = [1000.0]
    p = Paired(tmp_path / "paired.json", clock=lambda: clock[0])
    code = p.new_code(control=False, by="root")
    for _ in range(FAIL_LIMIT):
        with pytest.raises(PairError):
            p.redeem("guess", me.pem, ip="192.0.2.9")
    with pytest.raises(PairError, match="too many"):
        p.redeem(code.secret, me.pem, ip="192.0.2.9")     # the guesser is locked out
    assert p.redeem(code.secret, me.pem, "lab", ip="192.0.2.1")["name"] == "lab"   # others aren't
    # Many addresses at once: past the overall ceiling, everyone waits.
    p.fails = [(clock[0], f"198.51.100.{i % 250}") for i in range(FAIL_LIMIT_ALL)]
    with pytest.raises(PairError, match="too many"):
        p.redeem(p.new_code(control=False, by="root").secret, me.pem, ip="192.0.2.2")


# ---- view-only VNC ---------------------------------------------------------------------------

HANDSHAKE = b"RFB 003.008\n" + b"\x01" + b"\x01"        # version, security None, ClientInit (shared)
FB_REQUEST = b"\x03\x00" + struct.pack(">HHHH", 0, 0, 800, 600)
KEY = b"\x04\x01\x00\x00" + struct.pack(">I", 0x61)
POINTER = b"\x05\x01" + struct.pack(">HH", 10, 20)
CUT = b"\x06\x00\x00\x00" + struct.pack(">i", 3) + b"abc"
ENCODINGS = b"\x02\x00" + struct.pack(">H", 2) + struct.pack(">ii", 0, -223)
QEMU_KEY = b"\xff\x00" + b"\x00\x01" + struct.pack(">II", 0x61, 30)


def test_view_only_drops_input():
    f = rfb.ViewOnly()
    stream = HANDSHAKE + ENCODINGS + KEY + FB_REQUEST + POINTER + CUT + QEMU_KEY + FB_REQUEST
    assert f.feed(stream) == HANDSHAKE + ENCODINGS + FB_REQUEST + FB_REQUEST


def test_view_only_handles_split_messages():
    f = rfb.ViewOnly()
    stream = HANDSHAKE + KEY + FB_REQUEST + POINTER + ENCODINGS
    out = b"".join(f.feed(stream[i:i + 1]) for i in range(len(stream)))
    assert out == HANDSHAKE + FB_REQUEST + ENCODINGS


def test_view_only_fails_closed():
    f = rfb.ViewOnly()
    f.feed(HANDSHAKE)
    with pytest.raises(rfb.RfbError):
        f.feed(b"\x63whatever")
    with pytest.raises(rfb.RfbError):
        rfb.ViewOnly().feed(b"HTTP/1.1 200\r\n")


# ---- the rest ------------------------------------------------------------------------------

def test_exposure(monkeypatch):
    from wjtest.host import hostos
    monkeypatch.setattr(hostos, "MACOS", False)                # the generic judgement (macOS: below)
    socks = [("tcp", "127.0.0.1", 631), ("tcp", "[::1]", 631), ("tcp", "0.0.0.0", 7311), ("tcp", "0.0.0.0", 5900),
             ("tcp", "0.0.0.0", 22), ("udp", "0.0.0.0", 5353), ("tcp", "127.0.0.53%lo", 53)]
    got = doctor.exposure(socks, {7311: "wjtest"})
    assert [(k, t.split(":")[0] + ":" + t.split(":")[1]) for k, t in got] == [
        ("ok", "tcp 0.0.0.0:7311"), ("bad", "tcp 0.0.0.0:5900"), ("meh", "tcp 0.0.0.0:22"),
        ("meh", "udp 0.0.0.0:5353")]


def test_exposure_on_macos(monkeypatch):
    from wjtest.host import hostos
    monkeypatch.setattr(hostos, "MACOS", True)
    socks = [("tcp", "*", 5900), ("udp", "*", 5353), ("udp", "*", 50123)]
    monkeypatch.setattr(doctor, "screen_relayed", lambda: False)
    got = doctor.exposure(socks, {})
    assert got[0][0] == "bad" and "Screen Sharing" in got[0][1]
    assert got[1] == ("meh", "udp *:5353: macOS's Bonjour (mDNS); turn it off on a node if it isn't needed")
    assert len(got) == 2                                       # an ephemeral UDP port isn't a service
    monkeypatch.setattr(doctor, "screen_relayed", lambda: True)   # node install --screen's pf rule
    assert doctor.exposure(socks, {})[0][0] == "ok"


def test_version_check():
    check_version({"api": 1, "min_client": "0.1.0", "version": "0.1.0"})
    with pytest.raises(NodeError, match="no remote API"):
        check_version({"version": "0.0.9"})
    with pytest.raises(NodeError, match="update wjtest here"):
        check_version({"api": 2})
    with pytest.raises(NodeError, match="9.0 or later"):
        check_version({"api": 1, "min_client": "9.0"})


def test_node_refs(tmp_path, me):
    layout = config.Layout(tmp_path / "home")
    n = nodes.Node(name="lab1", address="127.0.0.1:7311", fingerprint=me.fingerprint)
    nodes.save(n, me.pem, layout)
    assert nodes.split("lab1/ubuntu-gnome/l-ab12", layout) == ("lab1", "ubuntu-gnome/l-ab12")
    assert nodes.split("ubuntu-gnome/l-ab12", layout) == (None, "ubuntu-gnome/l-ab12")
    assert nodes.split("lab2/ubuntu-gnome", layout) == (None, "lab2/ubuntu-gnome")
    assert nodes.get("lab1", layout).cert(layout) == me.pem
    with pytest.raises(ui.Fatal, match="is a machine"):
        nodes.check_name("ubuntu-gnome")
    with pytest.raises(ValueError):
        nodes.save(nodes.Node(name="lab2", address="x", fingerprint="0" * 64), me.pem, layout)


def test_each_node_gets_its_own_color(tmp_path, me):
    import json
    layout = config.Layout(tmp_path / "home")
    for name in ("lab1", "lab2"):
        nodes.save(nodes.Node(name=name, address="x", fingerprint=me.fingerprint), me.pem, layout)
    assert [n.color for n in nodes.all_nodes(layout)] == ["teal", "orange"]         # the first free ones
    nodes.set_color("lab1", "orange", layout)
    nodes.save(nodes.Node(name="lab3", address="x", fingerprint=me.fingerprint), me.pem, layout)
    assert nodes.get("lab3", layout).color == "teal"                             # free again
    with pytest.raises(ValueError, match="color 'red'"):
        nodes.set_color("lab1", "red", layout)
    # Added before nodes had colors: given one when listed, and kept.
    f = layout.root / "nodes" / "lab2" / "node.json"
    f.write_text(json.dumps({k: v for k, v in json.loads(f.read_text()).items() if k != "color"}))
    assert nodes.get("lab2", layout).color == ""
    assert {n.name: n.color for n in nodes.all_nodes(layout)}["lab2"] == "pink"
    assert json.loads(f.read_text())["color"] == "pink"
    # With every color taken, the least used.
    assert nodes.next_color(list(nodes.PALETTE) + ["teal"]) == "orange"


def test_windows_services_are_named_and_a_vnc_web_viewer_is_flagged(monkeypatch):
    from wjtest.host import hostos
    monkeypatch.setattr(hostos, "WINDOWS", True)
    monkeypatch.setattr(hostos, "MACOS", False)
    socks = [("tcp", "0.0.0.0", 445), ("tcp", "0.0.0.0", 49665), ("udp", "0.0.0.0", 63308),
             ("tcp", "0.0.0.0", 5800), ("tcp", "0.0.0.0", 8080)]
    got = doctor.exposure(socks, {})
    assert got[0] == ("meh", "tcp 0.0.0.0:445: Windows' file sharing (SMB); firewall it on a node if it isn't needed")
    assert "RPC" in got[1][1]
    assert got[2][0] == "bad" and "web viewer" in got[2][1]          # the ephemeral UDP one is left out
    assert "not wjtest's" in got[3][1] and len(got) == 4
