"""A node and a dev box end to end, with processes: a node daemon and a dev box daemon, driven by the
real CLI. The guest is faked: a stand-in for qemu-system-x86_64 runs an unprivileged sshd on
the forwarded port, and an ssh wrapper logs in as the user running the test instead of the
guests' `tester` (an unprivileged sshd can't log in as anyone else). Everything else is the
real code: pairing, mutual TLS, forwarding, the lease's start job on the node,
the guest key, `wjtest relay` as SSH's ProxyCommand, holds, rsync and scp through both
daemons, and revocation.

Skipped without sshd, rsync or qemu-img.
"""

import os
import re
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

SSHD = "/usr/sbin/sshd"
pytestmark = pytest.mark.skipif(not (os.path.exists(SSHD) and shutil.which("rsync") and shutil.which("qemu-img")
                                     and shutil.which("ssh") and shutil.which("scp")),
                                reason="needs sshd, ssh, scp, rsync and qemu-img")

FAKE_QEMU = r'''#!/usr/bin/env python3
import os, re, sys
args = sys.argv[1:]
if any(a == "help" for a in args) or "--version" in args:
    print("QEMU emulator version 9.0.0\nvirtio-vga-gl\npipewire"); sys.exit(0)
pid = args[args.index("-pidfile") + 1]
port = re.search(r"hostfwd=tcp:127.0.0.1:(\d+)-:22", " ".join(args)).group(1)
scratch = os.environ["SCRATCH"]
cfg = f"{scratch}/sshd-{port}.conf"
open(cfg, "w").write(f"""Port {port}
ListenAddress 127.0.0.1
HostKey {scratch}/hostkey
AuthorizedKeysFile {scratch}/node/identity/guest_ed25519.pub
StrictModes no
UsePAM no
PasswordAuthentication no
KbdInteractiveAuthentication no
PidFile none
Subsystem sftp internal-sftp
""")
open(pid, "w").write(str(os.getpid()))
# The pid file's path stays in the command line, as QEMU's -pidfile does (util.pid_alive checks it).
os.execv("SSHD", ["SSHD", "-D", "-e", "-f", cfg, "-o", f"SetEnv=WJTEST_PIDFILE={pid}"])
'''.replace("SSHD", SSHD)

FAKE_SSH = """#!/bin/sh
for a in "$@"; do
  case "$a" in
    tester) set -- "$@" "$USER" ;;
    tester@*) set -- "$@" "$USER@${a#tester@}" ;;
    *) set -- "$@" "$a" ;;
  esac
  shift
done
exec SSH "$@"
""".replace("SSH", shutil.which("ssh") or "/usr/bin/ssh")


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Box:
    def __init__(self, root: Path, name: str, extra: dict):
        self.home = root / name
        self.cfg = root / f"{name}-cfg"
        (self.cfg / "machines").mkdir(parents=True)
        shutil.copy(Path(__file__).parent / "fixtures" / "machines" / "ubuntu-gnome.toml", self.cfg / "machines")
        self.env = {**os.environ, "WJTEST_HOME": str(self.home), "WJTEST_CONFIG": str(self.cfg),
                    "PATH": f"{root / 'fake'}:{os.environ['PATH']}", "SCRATCH": str(root), "NO_COLOR": "1",
                    "USER": os.environ.get("USER") or __import__("getpass").getuser(), **extra}
        self.env.pop("WJTEST_LISTEN", None)

    def run(self, *args, cwd=None, check=True, timeout=120) -> subprocess.CompletedProcess:
        r = subprocess.run([sys.executable, "-m", "wjtest", *args], env=self.env, cwd=cwd, capture_output=True,
                           text=True, timeout=timeout)
        if check and r.returncode != 0:
            raise AssertionError(f"wjtest {' '.join(args)}: rc {r.returncode}\n{r.stdout}\n{r.stderr}")
        return r


@pytest.fixture
def boxes(tmp_path):
    fake = tmp_path / "fake"
    fake.mkdir()
    (fake / "qemu-system-x86_64").write_text(FAKE_QEMU)
    (fake / "ssh").write_text(FAKE_SSH)
    # scp runs its own ssh unless told (-S).
    (fake / "scp").write_text(f'#!/bin/sh\nexec {shutil.which("scp")} -S {fake / "ssh"} "$@"\n')
    for f in fake.iterdir():
        f.chmod(0o755)
    (fake / "qemu-img").symlink_to(shutil.which("qemu-img"))
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(tmp_path / "hostkey")], check=True)
    port, enrol = free_port(), free_port()
    node = Box(tmp_path, "node", {"WJTEST_UI_PORT": str(free_port())})
    dev = Box(tmp_path, "dev", {"WJTEST_UI_PORT": str(free_port())})
    (node.cfg / "config.toml").write_text(f'[node]\nname = "lab1"\nlisten = "127.0.0.1:{port}"\n'
                                          f'enrol_port = {enrol}\ncapacity_mb = 16000\n')
    node.listen_port, node.enrol_port = port, enrol
    (dev.cfg / "config.toml").write_text('[node]\nname = "dev"\n')        # its name on the node
    img = node.home / "images" / "ubuntu-gnome" / "wjtest-import"
    img.mkdir(parents=True)
    (node.home / "identity").mkdir()
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "wjtest-guest", "-f",
                    str(node.home / "identity" / "guest_ed25519")], check=True)
    subprocess.run(["qemu-img", "create", "-q", "-f", "qcow2", str(img / "base.qcow2"), "64M"], check=True)
    (img / "OVMF_VARS.base.fd").write_bytes(b"")
    (img / "image.json").write_text('{"created": "2026-11-19"}')
    (img.parent / "current").symlink_to("wjtest-import")
    node.run("daemon", "start")
    dev.run("daemon", "start")
    yield node, dev, tmp_path
    for b in (node, dev):
        b.run("daemon", "stop", check=False)
    for pid in (node.home / "instances").glob("*/*/pid"):
        try:
            os.kill(int(pid.read_text()), 9)
        except (OSError, ValueError):
            pass


def test_remote_node_end_to_end(boxes):
    node, dev, root = boxes
    # The node makes a pairing code; the dev computer pairs with it.
    r = node.run("paired", "code")
    code = re.search(r"(wjtest-pair:\S+)", r.stdout).group(1)
    dev.run("pair", code, "--name", "lab1")
    out = dev.run("node", "list").stdout
    assert "lab1" in out and " ok " in out and "test" in out, out
    assert "dev " in node.run("paired").stdout

    # A lease there: the node starts the instance (the fake: an sshd) as a job.
    r = dev.run("lease", "lab1/ubuntu-gnome", cwd=root, timeout=300)
    ref = r.stdout.strip().splitlines()[-1]
    assert re.match(r"^lab1/ubuntu-gnome/l-[0-9a-f]{6}$", ref), r.stdout + r.stderr
    assert ref in dev.run("leases").stdout

    # SSH through `wjtest relay` (ProxyCommand) -> dev daemon -> node daemon -> "guest".
    r = dev.run("ssh", ref, "--", "echo", "hello-from-the-guest")
    assert r.stdout.strip() == "hello-from-the-guest", r.stderr
    assert (dev.home / "nodes" / "lab1" / "guest_ed25519").exists()

    # scp through it.
    src = root / "file.txt"
    src.write_text("copied\n")
    dest = root / "landed.txt"
    dev.run("cp", str(src), f"{ref}:{dest}")
    assert dest.read_text() == "copied\n"

    # A project's deploy: a hold on the node, rsync and the install command through the relay.
    proj = root / "proj"
    (proj / "src").mkdir(parents=True)
    (proj / "src" / "main.c").write_text("int main(void) { return 0; }\n")
    target = root / "deployed"
    (proj / "wjtest.toml").write_text(f'[project]\nname = "demo"\n\n[deploy.linux]\ndest = "{target}"\n'
                                      f'command = "test -f {target}/src/main.c"\n')
    r = dev.run("deploy", ref, cwd=proj)
    assert (target / "src" / "main.c").exists(), r.stderr
    assert "deployed" in r.stderr

    # Unpaired: the node refuses the dev computer at once.
    node.run("paired", "unpair", "dev")
    r = dev.run("ssh", ref, "--", "true", check=False)
    assert r.returncode != 0
    r = dev.run("node", "list")
    assert "error" in r.stdout and "not be paired" in r.stdout, r.stdout

    # The node's admin ends it.
    lease_id = ref.rsplit("/", 1)[-1]
    node.run("vm", "kill", f"ubuntu-gnome/{lease_id}", "--force")
    node.run("release", lease_id, "--force")
    deadline = time.time() + 20
    while time.time() < deadline and (node.home / "instances" / "ubuntu-gnome" / lease_id).exists():
        time.sleep(0.5)
    assert not (node.home / "instances" / "ubuntu-gnome" / lease_id).exists()


def test_pairing_by_request(boxes):
    node, dev, _ = boxes
    # Not visible: refused, and saying how.
    r = dev.run("pair", f"127.0.0.1:{node.listen_port}", "--name", "lab1", "--pair-port", str(node.enrol_port),
                "--no-wait", check=False)
    assert r.returncode != 0 and "visible" in r.stderr + r.stdout
    out = node.run("share", "visible", "5m").stdout
    assert re.search(r"visible as \S+ for [45]:\d\d", out), out
    r = dev.run("pair", f"127.0.0.1:{node.listen_port}", "--name", "lab1", "--pair-port", str(node.enrol_port),
                "--no-wait")
    code = re.search(r"verification code:\s+(\d{3} \d{3})", r.stdout).group(1)
    out = node.run("paired").stdout
    m = re.search(r"request ([0-9a-f]{6})\s+code " + code + r"\s+dev", out)
    assert m, out
    node.run("paired", "allow", m.group(1), "--control")
    deadline = time.time() + 30
    while time.time() < deadline and "lab1" not in dev.run("node", "list").stdout:
        time.sleep(1)
    out = dev.run("node", "list").stdout
    assert "lab1" in out and "test, control" in out, out
    node.run("paired", "set", "dev", "--no-control")
    assert "dev                  test " in node.run("paired").stdout
