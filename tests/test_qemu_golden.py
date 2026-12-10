"""The QEMU command lines must not change (same virtual hardware for the guests already
installed). tests/golden/ holds the captured command lines for every guest,
display, audio and mode, with file paths replaced by {TOKENS}."""

from pathlib import Path

import pytest

from wjtest import config
from wjtest.catalog import guests, machines
from wjtest.providers import qemu

GOLDEN = Path(__file__).parent / "golden"
CASES = sorted(p.name for p in GOLDEN.iterdir())


@pytest.fixture(autouse=True)
def recent_host_cpu(monkeypatch):
    """The goldens are a host whose CPUID goes past leaf 0x1E (Alder Lake's goes to 0x20)."""
    monkeypatch.setattr(qemu, "host_cpuid_level", lambda: 32)


def files() -> qemu.Files:
    return qemu.Files(disk=Path("{DISK}"), vars=Path("{VARS}"), qmp=Path("{QMP}"), pid=Path("{PID}"),
                      serial=Path("{SERIAL}"), tpm_sock=Path("{TPMSOCK}"), seed=Path("{SEED}"),
                      install_iso=Path("{INSTALL}"), virtio_iso=Path("{VIRTIO}"))


@pytest.mark.parametrize("case", CASES)
def test_command_matches_old_qemu_sh(case, tmp_path):
    want = (GOLDEN / case).read_text().splitlines()
    parts = case.split(".")
    g = guests.load(parts[0], config.Layout(tmp_path))
    ovmf = next(a.split("file=", 1)[1] for a in want if a.startswith("if=pflash,format=raw,readonly=on"))
    kw = dict(port=2222, ovmf_code=ovmf, name="{NAME}", accel="kvm")   # the goldens are KVM's, on any host
    if parts[1] == "run":
        got = qemu.build_command(g, "run", files(), display=parts[2], audio=parts[3], **kw)
    else:
        got = qemu.build_command(g, "provision", files(), provision_display=parts[2] if len(parts) > 2 else None,
                                 **kw)
    assert got[0] == "qemu-system-x86_64"
    assert got[1:] == want


def test_every_guest_has_goldens():
    covered = {c.split(".")[0] for c in CASES}
    assert covered == set(machines.names())


def test_vm_cpu_replaces_the_cpu_only(tmp_path):
    """WJTEST_VM_CPU (cpu_model): QEMU's -cpu as given, everything else as wjtest has it."""
    want = (GOLDEN / "windows11.run.none.none").read_text().splitlines()
    g = guests.load("windows11", config.Layout(tmp_path))
    ovmf = next(a.split("file=", 1)[1] for a in want if a.startswith("if=pflash,format=raw,readonly=on"))
    kw = dict(port=2222, ovmf_code=ovmf, name="{NAME}", accel="kvm", display="none", audio="none")
    plain = qemu.build_command(g, "run", files(), **kw)
    got = qemu.build_command(g, "run", files(), cpu_model="host,hv-passthrough", **kw)
    i = plain.index("-cpu")
    assert plain[i + 1].startswith("host,hv-relaxed")
    assert got[i + 1] == "host,hv-passthrough"
    assert got[:i + 1] == plain[:i + 1] and got[i + 2:] == plain[i + 2:]


def test_windows_cpuid_level_is_capped_never_raised(tmp_path, monkeypatch):
    """Windows on KVM: level=30 only on a host whose CPUID goes higher (Hyper-V's boot loader
    resets the VM otherwise); an older host's level is left alone."""
    g = guests.load("windows11", config.Layout(tmp_path))
    kw = dict(port=2222, ovmf_code="{OVMF}", name="{NAME}", accel="kvm", display="none", audio="none")
    def cpu():
        c = qemu.build_command(g, "run", files(), **kw)
        return c[c.index("-cpu") + 1]
    assert cpu().endswith(",hv-ipi,level=30")
    monkeypatch.setattr(qemu, "host_cpuid_level", lambda: 22)
    assert cpu().endswith(",hv-ipi")
    monkeypatch.setattr(qemu, "host_cpuid_level", lambda: 30)
    assert "level=" not in cpu()


def test_egl_headless_only_where_qemu_has_it(monkeypatch):
    """A QEMU without its OpenGL module (Debian's qemu-system-x86 alone, as in a WSL2 node)
    gets -display none instead of failing to start."""
    full = "Available display backend types:\nnone\ngtk\nsdl\negl-headless\ncurses\n\nSome display backends ...\n"
    bare = "Available display backend types:\nnone\ncurses\n\nSome display backends ...\n"
    assert qemu.parse_displays(full) == {"none", "gtk", "sdl", "egl-headless", "curses"}
    assert qemu.parse_displays("qemu: unknown option") is None
    monkeypatch.setattr(qemu.hostos, "MACOS", False)
    monkeypatch.setattr(qemu, "qemu_displays", lambda: qemu.parse_displays(bare))
    assert qemu.host_display("egl-headless") == "none" and qemu.host_display("gtk") == "gtk"
    monkeypatch.setattr(qemu, "qemu_displays", lambda: None)            # can't tell: as asked
    assert qemu.host_display("egl-headless") == "egl-headless"
    monkeypatch.setattr(qemu, "qemu_displays", lambda: qemu.parse_displays(full))
    assert qemu.host_display("egl-headless") == "egl-headless"


@pytest.mark.skipif(not __import__("shutil").which("qemu-system-x86_64"), reason="needs QEMU")
def test_qmp_and_vnc_over_tcp_with_a_real_qemu(tmp_path, monkeypatch):
    """WJTEST_TRANSPORT=tcp (Windows): QMP and VNC on 127.0.0.1, their
    addresses (and the VNC password, which QEMU reads from a private file) where the sockets
    would be; QMP and wjtest's RFB client reach them through those files."""
    import os
    import stat
    import subprocess
    import time
    from wjtest.screen import rfbclient
    from wjtest import util
    from wjtest.providers import qmp
    monkeypatch.setenv("WJTEST_TRANSPORT", "tcp")
    qsock, vsock = tmp_path / "qmp.sock", tmp_path / "vnc.sock"
    qargs, vargs = qemu.control_args(qsock, vsock)
    assert qargs[1].startswith("tcp:127.0.0.1:") and "password-secret=wjvnc" in vargs[-1]
    kind, (host, vport), pw = util.endpoint(vsock)
    assert kind == "tcp" and host == "127.0.0.1" and pw and len(pw) <= 8
    assert util.endpoint(qsock)[0] == "tcp" and util.endpoint(qsock)[2] is None
    for f in (qsock, vsock, tmp_path / "vnc.sock.secret"):
        assert stat.S_IMODE(os.stat(f).st_mode) == 0o600
    assert (tmp_path / "vnc.sock.secret").read_text() == pw
    p = subprocess.Popen(["qemu-system-x86_64", "-machine", "q35", "-accel", "tcg", "-nodefaults", "-vga", "std",
                          "-S", "-display", "none", *qargs, *vargs],
                         stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    try:
        for _ in range(50):
            try:
                status = qmp.command(str(qsock), "query-status", timeout=2)
                break
            except OSError:
                time.sleep(0.1)
        else:
            raise AssertionError(f"no QMP: {p.stderr.read1(2000) if p.poll() is not None else ''}")
        assert status["status"] == "prelaunch"
        with rfbclient.RFB.connect(host, vport, password=pw, timeout=10) as v:
            img = v.screenshot(timeout=10)
            assert img.width > 0 and img.height > 0
        with pytest.raises(rfbclient.RFBError):            # the password is needed
            rfbclient.RFB.connect(host, vport, password=None, timeout=5)
        qmp.command(str(qsock), "quit")
        p.wait(10)
    finally:
        if p.poll() is None:
            p.kill()
