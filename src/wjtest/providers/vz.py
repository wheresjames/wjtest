"""macOS machines through Apple's Virtualization.framework.

A macOS machine runs in wjtest-vz (vz/wjtest-vz.swift: one VM per process, as QEMU), which wjtest
builds with swiftc on first use. Apart from that it is a VM like the others: VM's SSH, copies,
waits and records work unchanged, because wjtest-vz gives the guest the same shape a QEMU guest
has: 127.0.0.1:<port> is its SSH (over the VM's virtio socket, recipes/macos/vsock-relay.pl) and
<instance>/vnc.sock its screen without a password (VZ's own VNC server behind it).

    images/<machine>/<version>/base.vz/    the base layer: the installed machine (disk.raw,
                                           aux.img, hardware-model, machine-id); image.json beside it
    images/<machine>/<version>/setup/vm/   the setup layer: an APFS clone of base.vz, set up
    instances/<machine>/<name>/vm/         an APFS clone of a layer's (no space, milliseconds)

Images are layered, as a Linux machine's. The base (create): the restore image (IPSW) installed
by wjtest-vz create, Setup Assistant answered by typing over VNC (keyseq.py with the blueprint's
install/setup.toml; or by a person), whose last step runs recipes/macos/bootstrap.sh to let
wjtest in; then System Integrity Protection off in recoveryOS (typed too: install/recovery.toml,
the macOS family blueprint's). The typed files are the blueprint's. Everything typed or slow is there. The setup layer (setup_layer, `vm setup`): over
SSH only, recipes/setup/macos.sh and the agent's privacy permissions (macos-tcc.sh), so a
change to wjtest's setup is minutes, on the same base. macOS guests only run in a desktop (Aqua) session:
from wjtestd, which runs in the node user's (or developer's) session, not from SSH.
"""

from __future__ import annotations

import base64
import contextlib
import datetime as dt
import gzip
import hashlib
import json
import os
import platform
import shlex
import shutil
import socket
import subprocess
import tempfile
import time
from pathlib import Path

from .. import config
from ..catalog import disktree
from ..host import hostos
from .. import ui, util
from ..catalog.guests import Guest
from . import checkrun, qemu

HERE = Path(__file__).resolve().parent.parent
HELPER_SRC = HERE / "vz" / "wjtest-vz.swift"
ENTITLEMENTS = HERE / "vz" / "entitlements.plist"
RECIPES = HERE / "recipes"
USER = PASSWORD = "tester"           # tester's password: a throwaway VM's, as on every wjtest machine


def helper(layout: config.Layout) -> Path:
    """wjtest-vz, built from its source the first time it's needed (and when the source changes):
    swiftc, then an ad-hoc signature with com.apple.security.virtualization (no Apple account)."""
    if not hostos.MACOS or hostos.host_arch() != "aarch64":
        ui.die("macOS machines run on a Mac with Apple silicon (Virtualization.framework)")
    stamp = hashlib.sha256(HELPER_SRC.read_bytes() + ENTITLEMENTS.read_bytes()).hexdigest()[:16]
    out = layout.root / "bin" / "wjtest-vz"
    mark = out.with_name("wjtest-vz.source")
    if out.is_file() and mark.is_file() and mark.read_text().strip() == stamp:
        return out
    swiftc = shutil.which("swiftc")
    if not swiftc:
        ui.die("swiftc not found: the Command Line Tools build wjtest-vz (xcode-select --install)")
    out.parent.mkdir(parents=True, exist_ok=True)
    # One build at a time (two jobs starting together built into the same file); the one that
    # waited finds it built.
    import fcntl
    with open(out.with_name("wjtest-vz.lock"), "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if out.is_file() and mark.is_file() and mark.read_text().strip() == stamp:
            return out
        return _build_helper(swiftc, out, mark, stamp)


def _build_helper(swiftc: str, out: Path, mark: Path, stamp: str) -> Path:
    ui.log("building wjtest-vz (Virtualization.framework's helper; once)")
    tmp = out.with_name(f"wjtest-vz.new.{os.getpid()}")
    r = subprocess.run([swiftc, "-O", "-o", str(tmp), str(HELPER_SRC)], capture_output=True, text=True)
    if r.returncode != 0:
        ui.die(f"could not build wjtest-vz:\n{r.stderr.strip()[-2000:]}")
    r = subprocess.run(["codesign", "-s", "-", "-f", "--entitlements", str(ENTITLEMENTS), str(tmp)],
                       capture_output=True, text=True)
    if r.returncode != 0:
        ui.die(f"could not sign wjtest-vz: {r.stderr.strip()}")
    tmp.replace(out)
    mark.write_text(stamp + "\n")
    return out


def control(sock: Path, cmd: str, timeout: float = 60, **args) -> dict:
    """A command to a running wjtest-vz (its control socket): state, ip, stop, kill, save."""
    s = socket.socket(socket.AF_UNIX)
    s.settimeout(timeout)
    try:
        s.connect(util.short_sock(sock))
        s.sendall((json.dumps({"cmd": cmd, **args}) + "\n").encode())
        line = s.makefile().readline()
    finally:
        s.close()
    try:
        return json.loads(line) if line else {"error": "no answer"}
    except ValueError:
        return {"error": f"not JSON: {line[:200]}"}


def mac_address(seed: str) -> str:
    """A locally administered MAC address of its own per instance (bootpd's leases go by it)."""
    h = hashlib.sha256(seed.encode()).digest()
    return "02:77:6a:" + ":".join(f"{b:02x}" for b in h[:3])


# ---- saved state: leases that restore instead of booting ---------
#
# A layer's "warm" snapshots: its VM booted, tester's desktop up, saved (wjtest-vz's "save":
# the machine's memory and devices) together with the VM directory as it was at that moment
# (APFS clones). A saved state is only good with exactly that disk and the same configuration
# (CPUs, memory, MAC address, network), so each snapshot records them, and a lease uses one
# only when all match; otherwise it boots as before.
#
# The MAC: every lease restored from one snapshot has its MAC, and two VMs with one MAC on
# Apple's NAT get one address. A Mac runs at most two macOS VMs, so there are two MACs and a
# snapshot for each, made the first time a lease boots with that MAC: it saves, keeps a copy,
# and restores itself from it. WJTEST_VZ_WARM=0 turns it off (every lease boots).
WARM = (0, 1)
# The vsock port a macOS guest reaches wjtest on (wjtest-vz --guest-endpoint), and where the
# relay in the guest listens for it (recipes/macos/vsock-back.pl): http://127.0.0.1:7301/.
GUEST_ENDPOINT = 7301
STATE_FILE = "state.vzvmsave"


def warm_mac(i: int) -> str:
    return mac_address(f"wjtest-warm-{i}")


def helper_stamp() -> str:
    """Which wjtest-vz this is (its source's hash): a layer that couldn't be saved with one
    is tried again with another."""
    return hashlib.sha256(HELPER_SRC.read_bytes()).hexdigest()[:16]


def warm_on() -> bool:
    return (config.env("VZ_WARM") or "1") not in ("0", "no", "off", "false")


# Restoring and saving need this user's keybag, which is locked while its desktop session's
# screen is (no grace period): Virtualization's save then fails making its Secure Enclave key
# and stops the VM ("internal error"). Neither is tried then: leases boot.
LOCKED = ("its desktop session's screen is locked, and saved states need it unlocked "
          "(System Settings › Lock Screen › \"Require password…\": Never, in that session)")

def busy_macs(layout: config.Layout, me: Path) -> set[str]:
    """The MACs of the other macOS instances that run, or were made in the last ten minutes
    and may be starting (hostos: one Mac's VMs share Apple's NAT)."""
    out = set()
    for meta_file in layout.instances.glob("*/*/instance.json"):
        inst = meta_file.parent
        if inst == me:
            continue
        try:
            meta = json.loads(meta_file.read_text())
        except (OSError, ValueError):
            continue
        if not meta.get("mac"):
            continue
        recent = time.time() - meta_file.stat().st_mtime < 600 and not (inst / "pid").exists()
        if recent or util.pid_alive(inst / "pid"):
            out.add(meta["mac"])
    return out


def memory_mib(text: str) -> int:
    """'8G', '8192M', '8192' (MiB) -> MiB."""
    t = text.strip().upper()
    if t.endswith("G"):
        return int(float(t[:-1]) * 1024)
    if t.endswith("M"):
        return int(t[:-1])
    return int(t or 8192)


def bootstrap_value(ssh_key: str) -> str:
    """recipes/macos/bootstrap.sh with its values, gzipped and in base64: what Setup Assistant's
    last step types (nothing in it that a keyboard or a recipe's syntax could get wrong)."""
    relay = base64.b64encode((RECIPES / "macos" / "vsock-relay.pl").read_bytes()).decode()
    text = util.expand((RECIPES / "macos" / "bootstrap.sh").read_text(),
                       {"user": USER, "relay_b64": relay, "ssh_key": ssh_key})
    return base64.b64encode(gzip.compress(text.encode(), mtime=0)).decode()


def netwatch_bridge() -> str:
    """The address of the bridge Apple's NAT runs on (the VMs' gateway), "" while none runs."""
    from ..network import netwatch
    return netwatch.nat_bridge()[1]


def clone_vm(src: Path, dst: Path) -> None:
    """A VM directory copied file by file as APFS clones (no space, milliseconds), all or nothing."""
    tmp = dst.with_name(dst.name + ".new")
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True)
    for f in src.iterdir():
        if f.is_file():
            hostos.clone_file(f, tmp / f.name)
    tmp.rename(dst)


def build_port(name: str) -> int:
    """A build VM's SSH port, from a start of the machine's own (its name's), so two builds at
    once don't take the same one while one of them restarts (it was free for a moment)."""
    import zlib
    return util.free_port(int(config.env("SSH_PORT") or 3100 + zlib.crc32(name.encode()) % 600))


def build_layer(g: Guest, layout: config.Layout, parent, out: Path, *, kind: str, key: str, hashed: str,
                work, extra_meta: dict | None = None):
    """layers.build for a macOS machine: the parent's VM cloned, booted, work(vm) run in it over
    SSH, shut down, and renamed into place as <out>/vm. All or nothing."""
    from ..catalog import layers
    from .. import progress
    what = layers.progress_name(kind, extra_meta)
    tmp = out.with_name(out.name + ".build")
    failed = out.with_name(out.name + ".failed")
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True)
    bg = Guest(g.name, g.conf, layout, instance_name="build", instance_dir=tmp)
    vm = MacVM(bg, layout)
    clone_vm(parent.disk.parent, vm.vm_dir)
    t0 = time.time()
    try:
        port = build_port(g.name)
        bg.port_file.write_text(f"{port}\n")
        ui.log(f"booting {g.name} on its {parent.kind} layer")
        progress.report(2, f"{what}: booting", force=True)
        vm.start(port, cpus=g["GUEST_CPUS"] or "4", memory_mib=memory_mib(g["GUEST_MEMORY"] or "8G"), log=bg.qemu_log)
        if not vm.wait_ssh(300, f"{what}: booting"):
            raise layers.BuildError("no SSH after boot")
        ui.log(f"{g.name} is up after {time.time() - t0:.0f} s")
        progress.report(10, f"{what}: building in the VM", force=True)
        work(vm)
        progress.report(90, f"{what}: shutting down", force=True)
        if not vm.down(timeout=120, hard=False):
            raise layers.BuildError("the machine did not shut down cleanly")
    except (layers.BuildError, ui.Fatal, subprocess.CalledProcessError, KeyboardInterrupt) as e:
        if vm.running():
            vm.kill(quiet=True)
        shutil.rmtree(failed, ignore_errors=True)
        tmp.rename(failed)
        if isinstance(e, KeyboardInterrupt):
            raise
        ui.die(f"building the {kind} layer failed: {e}\n  kept for inspection: {failed}")
    for f in ("pid", "port", "control.sock", "vnc.sock"):
        (tmp / f).unlink(missing_ok=True)
    meta = {"kind": kind, "key": key, "machine": g.name, "hash": hashed, "image": parent.image,
            "parent": {"kind": parent.kind, "key": parent.key, "ident": parent.ident},
            "built": dt.datetime.now().isoformat(timespec="seconds"),
            "minutes": round((time.time() - t0) / 60, 1), **(extra_meta or {})}
    (tmp / "layer.json").write_text(json.dumps(meta, indent=2) + "\n")
    shutil.rmtree(out, ignore_errors=True)
    tmp.rename(out)
    shutil.rmtree(failed, ignore_errors=True)
    ui.log(f"{kind} layer built in {meta['minutes']} min: {out}")
    return layers.layer_at(layout, g.name, key)


class MacVM(qemu.VM):
    """A macOS machine (qemu.VM's interface; VM(...) of a macOS guest makes one)."""

    def running(self) -> bool:
        """wjtest-vz is alive. A helper this process started (an image build's) is reaped
        first: once it exits it stays a zombie, which kill(pid, 0) still finds."""
        try:
            pid = int(self.g.pid_file.read_text().strip())
        except (OSError, ValueError):
            return False
        with contextlib.suppress(ChildProcessError, OSError):
            if os.waitpid(pid, os.WNOHANG)[0] == pid:
                return False
        return util.pid_alive(self.g.pid_file)

    # ---- files -----------------------------------------------------------------------------
    @property
    def vm_dir(self) -> Path:
        return self.g.instance / "vm"

    @property
    def control_sock(self) -> Path:
        return self.g.instance / "control.sock"

    def ctl(self, cmd: str, **args) -> dict:
        try:
            return control(self.control_sock, cmd, **args)
        except OSError as e:
            return {"error": str(e)}

    # ---- creating the image --------------------------------------------------------------------
    def create(self, update: bool = False) -> None:
        g, layout = self.g, self.layout
        from ..catalog import engines
        engines.refuse_off(engines.of_guest(self.g))
        if self.running() and not update:
            ui.die(f"{g.name} is running; wjtest vm down {g.name} first")
        if g.image() and not update:
            ui.die(f"{g.name} exists ({g.image()}); wjtest vm update {g.name} provisions a new version")
        if update and not g.image():
            ui.die(f"{g.name} has no image to update: wjtest vm create {g.name}")
        vz = helper(layout)
        need = int(g["GUEST_MIN_FREE_GB"] or 80)
        if util.free_gb(layout.root) < need:
            ui.die(f"only {util.free_gb(layout.root)} GiB free; {g.name} needs about {need} GiB with its restore image")
        ipsw = self.restore_image(vz)
        self.prune_failed()
        image = self.new_image_dir()
        state = layout.state / f"provision-{g.name}"
        shutil.rmtree(state, ignore_errors=True)
        state.mkdir(parents=True)
        with qemu.cancellable(image, state):
            try:
                self._install(vz, image, state, ipsw)
            finally:
                # A build that stopped half-way leaves no VM running (a finished one shut down).
                b = Guest(g.name, g.conf, layout, "build", instance_dir=state)
                if util.pid_alive(b.pid_file):
                    with contextlib.suppress(OSError):
                        control(state / "control.sock", "kill", timeout=10)
                    time.sleep(1)
                    with contextlib.suppress(OSError, ValueError):
                        os.kill(int(b.pid_file.read_text().strip()), 9)
                # Its working VM (a full disk) goes either way: a failure's screens and logs are
                # in the image directory.
                shutil.rmtree(state, ignore_errors=True)

    def prune_failed(self, keep: int = 1) -> None:
        """Older failed builds of this machine (versions with no image.json: stopped half-way,
        each a full disk) go as a new one starts; the newest stays, its screens for a look."""
        from ..catalog import layers
        g = self.g
        current = g.image()
        failed = [v for v in layers.versions(g.images_dir)
                  if not (v / "image.json").is_file() and (current is None or v.resolve() != current)]
        for v in failed[:-keep] if keep else failed:
            ui.log(f"removing an earlier failed build of {g.name}: {v.name}")
            shutil.rmtree(v, ignore_errors=True)

    def restore_image(self, vz: Path) -> Path:
        """The IPSW: WJTEST_IPSW's file, else the blueprint's URL ("latest": the newest restore
        image this Mac runs) downloaded into downloads/ (resumed when cut off)."""
        g, layout = self.g, self.layout
        given = config.env("IPSW")
        self.ipsw_url = ""                    # where it came from, for the image's record
        if given:
            f = Path(given).expanduser().resolve()
            if not f.is_file():
                ui.die(f"WJTEST_IPSW: {given} not found")
            return f
        url = g["GUEST_IMAGE_URL"] or "latest"
        if url == "latest":
            r = subprocess.run([str(vz), "latest"], capture_output=True, text=True, timeout=120)
            if r.returncode != 0 or not r.stdout.strip():
                ui.die(f"no restore image from Apple: {r.stderr.strip() or 'none this Mac runs'}")
            url, version, build = r.stdout.split()[:3]
            ui.log(f"the newest macOS this Mac runs: {version} ({build})")
        self.ipsw_url = url
        layout.downloads.mkdir(parents=True, exist_ok=True)
        f = layout.downloads / os.path.basename(url.split("?", 1)[0])
        if not f.exists():
            ui.log(f"downloading {f.name} (macOS's restore image, about 17 GB)")
            part = f.with_name(f.name + ".part")
            if not util.curl(url, part, "-C", "-"):
                ui.die(f"download of {url} failed (run it again to resume)")
            part.rename(f)
        return f

    def _install(self, vz: Path, image: Path, state: Path, ipsw: Path) -> None:
        from ..screen import keyseq
        from .. import progress
        from ..screen.rfbclient import RFB
        g, layout = self.g, self.layout
        t0 = time.time()
        disk_gib = int(str(g["GUEST_DISK"] or "64G").rstrip("Gg"))
        cpus = g["GUEST_CPUS"] or "4"
        mem = memory_mib(g["GUEST_MEMORY"] or "8G")
        base = image / "base.vz"
        log = image / "provision-vz.log"
        ui.log(f"installing macOS from {ipsw.name} ({disk_gib} GiB disk); about 10 minutes")
        with open(log, "w") as lf:
            p = subprocess.Popen([str(vz), "create", "--ipsw", str(ipsw), "--dir", str(base), "--disk-gib", str(disk_gib),
                                  "--cpus", cpus, "--memory-mib", str(mem)], stdout=subprocess.PIPE,
                                 stderr=subprocess.STDOUT, text=True)
            last = -10
            for line in p.stdout:
                lf.write(line)
                lf.flush()
                if line.startswith("progress "):
                    pct = int(float(line.split()[1]) * 100)
                    progress.report(None, f"installing macOS: {pct}%")
                    if pct >= last + 10:
                        last = pct
                        ui.log(f"  {pct}%")
                elif line.strip():
                    ui.log(f"  {line.strip()}")
            if p.wait() != 0:
                ui.die(f"installing macOS failed (wjtest-vz create; {log})")

        # Setup Assistant, typed; then wjtest's setup over SSH. The build's VM lives in `state`.
        b = Guest(g.name, g.conf, layout, "build", instance_dir=state)
        bvm = MacVM(b, layout)
        # The build VM's SSH port, kept across its restarts (recoveryOS): from a start of the
        # machine's own (its name's), so two builds at once don't take the same one while one
        # of them restarts (it was free for a moment: the other took it).
        port = build_port(g.name)
        b.port_file.write_text(f"{port}\n")
        shutil.copytree(base, bvm.vm_dir, symlinks=True)       # the build's own; base.vz stays as installed
        # macOS 27 and newer on a macOS 27 Mac (the blueprint's provision): the user made by
        # Virtualization.framework at first boot; the recipe then only lets wjtest in.
        # Set up by hand: Setup Assistant is the person's, so not provisioned (no user made for them).
        provision = (g["GUEST_PROVISION"] in ("1", "true", "yes") and hostos.macos_major() >= 27
                     and g["GUEST_INSTALL"] != "bootstrap")
        bvm.start(port, cpus=cpus, memory_mib=mem, log=image / "setup-vz.log", provision=provision)
        if g["GUEST_INSTALL"] == "bootstrap" and not provision:
            # Set up by hand: Setup Assistant on the install screen, then one line in Terminal.
            self._setup_by_hand(bvm, image, ipsw)
            self._after_setup_assistant(bvm, image, port, cpus, mem, base, ipsw, t0)
            return
        recipe = self.install_recipe("install/provisioned.toml" if provision else "install/setup.toml")
        steps = keyseq.load(recipe)
        pub = Path(str(util.guest_key(layout)) + ".pub").read_text().strip()
        values = {"user": USER, "full_name": USER, "password": PASSWORD, "bootstrap": bootstrap_value(pub)}
        shots = image / "setup-shots"
        ui.log(f"Setup Assistant: {len(steps)} steps, typed over VNC (each step's screen: {shots})")
        with RFB.connect_unix(util.short_sock(b.vnc), timeout=60) as v:
            runner = keyseq.Runner(v, shots=shots, log=ui.log)
            try:
                runner.run(steps, values)
            except (keyseq.RecipeError, OSError) as e:
                ui.die(f"Setup Assistant went another way than {recipe.name} expects: {e}\n"
                       f"  the screens up to there: {shots}")
        if not bvm.wait_ssh(300, "setting up"):
            ui.die(f"no SSH into the new macOS after Setup Assistant (its screens: {shots})")
        self._after_setup_assistant(bvm, image, port, cpus, mem, base, ipsw, t0)

    def _setup_by_hand(self, bvm: MacVM, image: Path, ipsw: Path) -> None:
        """Setup Assistant by a person, on the install screen (the Machines page's, as an ISO
        installed by hand: state/install-<machine>), then one line in Terminal that fetches
        recipes/macos/bootstrap.sh from this process over Apple's NAT (the host's address on its
        bridge) and runs it: wjtest is let in, and the build carries on as the typed one does."""
        import http.server
        import threading
        g, layout = self.g, self.layout
        stage = layout.state / f"install-{g.name}"
        shutil.rmtree(stage, ignore_errors=True)
        stage.mkdir(parents=True)
        pub = Path(str(util.guest_key(layout)) + ".pub").read_text().strip()
        relay = base64.b64encode((RECIPES / "macos" / "vsock-relay.pl").read_bytes()).decode()
        script = util.expand((RECIPES / "macos" / "bootstrap.sh").read_text(),
                             {"user": USER, "relay_b64": relay, "ssh_key": pub}).encode()
        fetched = threading.Event()

        class Serve(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path.split("?")[0] != "/bootstrap":
                    self.send_error(404)
                    return
                self.send_response(200)
                self.send_header("Content-Type", "text/x-shellscript")
                self.send_header("Content-Length", str(len(script)))
                self.end_headers()
                self.wfile.write(script)
                fetched.set()

            def log_message(self, *a):
                pass
        # Its bridge's address (the guest's gateway) once the VM is on Apple's NAT.
        host = ""
        for _ in range(60):
            host = netwatch_bridge()
            if host:
                break
            time.sleep(1)
        host = host or "192.168.64.1"
        srv = http.server.ThreadingHTTPServer(("0.0.0.0", 0), Serve)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        line = f"curl -fsSL http://{host}:{srv.server_address[1]}/bootstrap | sudo sh"
        b = bvm.g
        for name, src in (("vnc.sock", b.vnc), ("pid", b.pid_file), ("control.sock", bvm.control_sock)):
            with contextlib.suppress(OSError):
                (stage / name).symlink_to(src)
        (stage / "install.json").write_text(json.dumps({"image": str(image), "started": time.time(), "source": ipsw.name,
                                                        "kind": "ipsw", "line": line, "user": USER, "password": PASSWORD}) + "\n")
        ui.log(f"{g.name}: set it up by hand: its screen is on the Machines page (Install screen)")
        ui.log(f"  Setup Assistant: an account named {USER}, password {PASSWORD}; then in Terminal:  {line}")
        t0 = time.time()
        try:
            while True:
                if not bvm.running():
                    ui.die("the Mac stopped before wjtest was let in: nothing kept (Add and build starts it again)")
                if time.time() - t0 > 24 * 3600:
                    ui.die("the setup has waited 24 hours: stopped")
                if fetched.is_set() and bvm.ssh_ok("true"):
                    break
                time.sleep(3)
            (stage / "report.json").write_text(json.dumps({"name": "macOS", "family": "macos"}) + "\n")
            ui.log("wjtest is let in: carrying on over SSH")
        finally:
            srv.shutdown()
            shutil.rmtree(stage, ignore_errors=True)

    def _after_setup_assistant(self, bvm: MacVM, image: Path, port: int, cpus: str, mem: int, base: Path,
                               ipsw: Path, t0: float) -> None:
        """The base layer finished (SIP off in recoveryOS), then the setup layer on it (wjtest's
        setup and the agent's permissions, over SSH)."""
        g = self.g
        v = bvm.ssh_out("sw_vers -productVersion; sw_vers -buildVersion").split()
        version = f"{v[0]} ({v[1]})" if len(v) == 2 else ""
        ui.log("shutting the new macOS down")
        if not bvm.down(timeout=120):
            ui.warn("it did not shut down by itself; stopped")
        self._sip_off(bvm, port, cpus, mem, image)
        # The installed disk becomes the image's base.
        shutil.rmtree(base)
        bvm.vm_dir.rename(base)
        for f in ("pid", "port", "control.sock", "vnc.sock"):
            (base / f).unlink(missing_ok=True)
        # What it was made from, as a Linux image records its download (the disk tree's first row).
        bp = self.blueprint()
        meta = {"created": dt.date.today().isoformat(), "os": "macos", "source": "wjtest vm create",
                "sources": [disktree.record_source(ipsw, getattr(self, "ipsw_url", ""), "restore image")],
                "minutes": round((time.time() - t0) / 60, 1), "layout": "layered", "base_hash": self.base_hash(),
                **({"blueprint": bp.name, "blueprint_version": bp.version, "blueprint_hash": bp.content_hash()} if bp else {}),
                **({"installed": "by hand"} if g["GUEST_INSTALL"] == "bootstrap" else {})}
        if version:
            meta["macos"] = version
        # The base is done; image.json marks it so `vm setup` can carry on from here if the
        # setup layer fails. `current` moves only once both layers are there.
        (image / "image.json").write_text(json.dumps(meta, indent=2) + "\n")
        ui.log(f"base layer done in {meta['minutes']:.0f} min")
        self.setup_layer(image)
        self.finish_image(image, meta)
        ui.log(f"{g.name} created in {(time.time() - t0) / 60:.0f} min: {image}")

    def install_recipe(self, rel: str) -> Path:
        """A file typed while the base is made (install/setup.toml, provisioned.toml,
        recovery.toml): the machine's blueprint's, its own or what it extends' (the macOS
        family's)."""
        bp = self.blueprint()
        if bp and rel in bp.files:
            return bp.files[rel]
        ui.die(f"{self.g.name}: its blueprint {bp.name if bp else '(none)'} has no {rel} "
               "(a macOS blueprint has it, or extends one that does: macos)")

    def _sip_off(self, bvm: MacVM, port: int, cpus: str, mem: int, image: Path) -> None:
        """System Integrity Protection off in recoveryOS (typed: the blueprint's install/recovery.toml):
        the base's last step, as the setup layer's privacy permissions need it off."""
        from ..screen import keyseq
        from ..screen.rfbclient import RFB
        ui.log("recoveryOS: System Integrity Protection off (the agent's permissions need it)")
        bvm.start(port, cpus=cpus, memory_mib=mem, log=image / "recovery-vz.log", recovery=True)
        shots = image / "recovery-shots"
        with RFB.connect_unix(util.short_sock(bvm.g.vnc), timeout=60) as v:
            try:
                keyseq.Runner(v, shots=shots, log=ui.log).run(keyseq.load(self.install_recipe("install/recovery.toml")),
                                                              {"user": USER, "password": PASSWORD})
            except (keyseq.RecipeError, OSError) as e:
                ui.die(f"recoveryOS went another way than recovery.toml expects: {e} (its screens: {shots})")
        for _ in range(90):                          # halt: the VM stops, wjtest-vz with it
            if not bvm.running():
                break
            time.sleep(2)
        else:
            bvm.kill(quiet=True)

    # ---- the setup layer ----------------------------------------------------------------------
    def setup_files(self) -> dict[str, Path]:
        return {n: RECIPES / "setup" / n for n in ("macos.sh", "macos-tcc.sh")}

    def setup_hash(self) -> str:
        """The setup layer's recipe: wjtest's setup scripts and the blueprint's after-setup hook."""
        bp = self.blueprint()
        hook = [bp.files["hooks/after-setup.sh"]] if bp and "hooks/after-setup.sh" in bp.files else []
        from ..catalog import passwords
        return util.hash_files([*self.setup_files().values(), *hook], extra=f"GUEST={self.g.name}\nOS=macos\n" + passwords.stamp(self.g.name))

    def base_hash(self) -> str:
        """The base layer's recipe: the restore image, Setup Assistant's recipe (or set up by
        hand), the way in (bootstrap.sh), recoveryOS's recipe, and the blueprint."""
        g = self.g
        h = hashlib.sha256(b"macos\0")
        h.update(f"{g['GUEST_IMAGE_URL'] or 'latest'}\0{g['GUEST_INSTALL']}\0{g['GUEST_PROVISION']}\0".encode())
        files = [RECIPES / "macos" / "bootstrap.sh", RECIPES / "macos" / "vsock-relay.pl"]
        rels = ["install/recovery.toml"]
        if g["GUEST_INSTALL"] != "bootstrap":
            rels += ["install/setup.toml", *(["install/provisioned.toml"] if g["GUEST_PROVISION"] else [])]
        for rel in rels:
            with contextlib.suppress(ui.Fatal):
                files.append(self.install_recipe(rel))
        for f in files:
            with contextlib.suppress(OSError):
                h.update(f.name.encode() + b"\0" + f.read_bytes())
        bp = self.blueprint()
        if bp:
            h.update(b"\0" + bp.content_hash().encode())
        return h.hexdigest()

    def setup_layer(self, image: Path) -> None:
        """The setup layer on the image's base: recipes/setup/macos.sh, then the agent's privacy
        permissions (macos-tcc.sh, SIP being off in the base), then the blueprint's hook."""
        from ..catalog import blueprints, layers
        bp = self.blueprint()
        hook = bp.files.get("hooks/after-setup.sh") if bp else None
        needs = blueprints.secrets(bp) if bp and hook else {}

        def work(vm: MacVM) -> None:
            ui.log("wjtest's setup (recipes/setup/macos.sh)")
            vm.setup()
            ui.log("the agent's privacy permissions (recipes/setup/macos-tcc.sh)")
            if not vm.scp(str(RECIPES / "setup" / "macos-tcc.sh"), "tester@127.0.0.1:/tmp/wjtest-tcc.sh") or \
                    vm.ssh("sudo sh /tmp/wjtest-tcc.sh").returncode != 0:
                raise layers.BuildError("recipes/setup/macos-tcc.sh failed (its output is above)")
            if hook:
                ui.log(f"blueprint {bp.file_owner['hooks/after-setup.sh']}: hooks/after-setup.sh")
                env = "".join(f"export {k}='{str(v)}'\n" for k, v in needs.items())
                with tempfile.TemporaryDirectory() as tmp:
                    t = Path(tmp)
                    shutil.copy(hook, t / "after-setup.sh")
                    (t / "needs.env").write_text(env)
                    if not vm.scp(str(t / "after-setup.sh"), str(t / "needs.env"), "tester@127.0.0.1:/tmp/wjtest-setup/"):
                        raise layers.BuildError("could not copy the blueprint's hook in")
                rc = vm.ssh("cd /tmp/wjtest-setup && sudo sh -c '. ./needs.env; rm -f needs.env; sh ./after-setup.sh'").returncode
                vm.ssh("sudo rm -f /tmp/wjtest-setup/needs.env", quiet=True)
                if rc != 0:
                    raise layers.BuildError("the blueprint's hooks/after-setup.sh failed (its output is above)")
            vm.ssh("sudo rm -rf /tmp/wjtest-setup /tmp/wjtest-tcc.sh", quiet=True)

        layers.build(self.g, self.layout, layers.base_of(image), image / "setup", kind="setup", key="setup",
                     hashed=self.setup_hash(), work=work)
        from ..catalog import passwords
        passwords.record(image, passwords.password(self.g.name))

    def setup_again(self) -> None:
        """`vm setup <machine>`: the setup layer built again, on the base the machine has. As
        QEMU's: a new version sharing the current base (its files hard-linked: no copy, no
        install), or, where the newest version's setup failed or never ran, built in place."""
        from ..catalog import layers
        g = self.g
        cands = [v for v in layers.versions(g.images_dir)
                 if (v / "base.vz" / "disk.raw").exists() and (v / "image.json").exists()]
        if not cands:
            ui.die(f"{g.name} has no image with a finished base (wjtest vm create {g.name})")
        newest = cands[-1]
        if layers.setup_of(newest) is None and g.image_meta(newest).get("layout") == "layered":
            with qemu.cancellable(newest):
                self.setup_layer(newest)
            self.finish_image(newest, json.loads((newest / "image.json").read_text()))
            ui.log(f"{g.name}: {newest.name} is current")
            return
        current = g.image() or newest
        if layers.setup_of(current) is None:
            ui.die(f"{g.name}'s image {current.name} has no setup layer: wjtest vm update {g.name} builds one")
        image = self.new_image_dir()
        (image / "base.vz").mkdir()
        for f in (current / "base.vz").iterdir():
            if f.is_file():
                try:
                    os.link(f, image / "base.vz" / f.name)
                except OSError:
                    hostos.clone_file(f, image / "base.vz" / f.name)
        meta = json.loads((current / "image.json").read_text())
        meta.update(layout="layered", base_from=meta.get("base_from") or current.name)
        (image / "image.json").write_text(json.dumps(meta, indent=2) + "\n")
        ui.log(f"{g.name}: a new version {image.name} on {current.name}'s base")
        with qemu.cancellable(image):
            self.setup_layer(image)
            self.finish_image(image, meta)
        ui.log(f"{g.name}: {image.name} is current; instances on {current.name} stay there until reset")

    def setup(self) -> str:
        """recipes/setup/macos.sh, as root over SSH (with the values it needs in guest.env).
        First tester's password, when this computer or the machine chose another than the
        base's: the account's and its login keychain's, as tester."""
        from ..catalog import passwords
        pw = passwords.password(self.g.name)
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            shutil.copy(RECIPES / "setup" / "macos.sh", t / "macos.sh")
            kc = base64.b64encode(hostos.kcpassword(pw)).decode()
            q = "'" + pw.replace("'", "'\\''") + "'"
            util.write_private(t / "guest.env", f"WJTEST_KCPASSWORD='{kc}'\nWJTEST_PASSWORD={q}\n")
            self.ssh("rm -rf /tmp/wjtest-setup && mkdir -p /tmp/wjtest-setup", quiet=True)
            if not self.scp(str(t / "macos.sh"), str(t / "guest.env"), "tester@127.0.0.1:/tmp/wjtest-setup/"):
                ui.die("could not copy recipes/setup/macos.sh into the guest")
        if pw != PASSWORD:
            ui.log("tester's password (this computer's or the machine's choice)")
            r = self.ssh("set -e; . /tmp/wjtest-setup/guest.env; dscl . -passwd /Users/tester tester \"$WJTEST_PASSWORD\"; "
                         "security set-keychain-password -o tester -p \"$WJTEST_PASSWORD\" "
                         "\"$HOME/Library/Keychains/login.keychain-db\" 2>/dev/null || true")
            if r.returncode != 0:
                ui.die("could not set tester's password (dscl, output above)")
        if self.ssh("sudo sh /tmp/wjtest-setup/macos.sh").returncode != 0:
            ui.die("recipes/setup/macos.sh failed (its output is above)")
        v = self.ssh_out("sw_vers -productVersion; sw_vers -buildVersion").split()
        return f"{v[0]} ({v[1]})" if len(v) == 2 else ""

    # ---- instances ----------------------------------------------------------------------------
    def layer_for(self, layer: str | None):
        """The layer this instance is (or would be) made from."""
        from ..catalog import layers
        g = self.g
        meta = g.instance_meta()
        if not layer and not self.vm_dir.is_dir() and meta.get("on"):
            layer = meta["on"]
        if layer:
            lay = layers.resolve(self.layout, g, layer)
            if not lay:
                ui.die(f"{g.name} has no layer {layer} (a project's: wjtest prepare {g.name}, in the project)")
            return lay
        if not g.image():
            ui.die(f"{g.name} not created yet: wjtest vm create {g.name}")
        return layers.top_of(g.image())

    def ensure_instance(self, layer: str | None = None, *, life: str | None = None, owner: str | None = None,
                        display: str | None = None, forwards: list | None = None, lab: str | None = None,
                        iso: str | None = None, warm: Path | None = None, mac: str | None = None) -> None:
        """The instance's VM: an APFS clone of its layer's (the image's, or a project's); or of
        one of the layer's saved snapshots (warm), with its saved state beside it to restore."""
        g = self.g
        if iso:
            ui.die("macOS machines take no ISO")
        meta = g.instance_meta()
        lay = self.layer_for(layer)
        lay.touch()
        if not self.vm_dir.is_dir():
            g.instance.mkdir(parents=True, exist_ok=True)
            clone_vm((warm / "vm") if warm else lay.disk.parent, self.vm_dir)
            if warm:
                hostos.clone_file(warm / STATE_FILE, g.instance / STATE_FILE)
            info = {"guest": g.name, "image": lay.image, "layer": lay.key, "on": lay.spec,
                    "created": dt.datetime.now().isoformat(timespec="seconds"),
                    "life": life or meta.get("life") or ("kept" if g.is_default else "temporary"),
                    "mac": mac or mac_address(f"{g.ref} {time.time()}")}
            for k, v in (("owner", owner or meta.get("owner")), ("display", display or meta.get("display")),
                         ("forwards", forwards or meta.get("forwards")), ("lab", lab or meta.get("lab"))):
                if v:
                    info[k] = v
            (g.instance / "instance.json").write_text(json.dumps(info, indent=2) + "\n")
            ui.log(f"{g.ref}: a new instance (a clone of the {lay.key} layer of {lay.image}"
                   + (", booted and saved" if warm else "") + ")")

    def start(self, port: int, *, cpus: str, memory_mib: int, log: Path, forwards: list | None = None,
              recovery: bool = False, blocked: bool = False, restore: Path | None = None,
              suspendable: bool = False, provision: bool = False, sound: bool = False) -> None:
        """wjtest-vz run for this instance: SSH on 127.0.0.1:port, the screen on vnc.sock.
        blocked: the machine's network is off (a card nothing answers), its attempts watched
        from boot (net/boot.pcap, as qemu.boot_capture)."""
        g = self.g
        vz = helper(self.layout)
        mac = g.instance_meta().get("mac") or mac_address(g.ref)
        cmd = [str(vz), "run", "--dir", str(self.vm_dir), "--control", util.short_sock(self.control_sock),
               "--vnc-socket", util.short_sock(g.vnc), "--forward", f"{port}:22", "--mac", mac,
               "--cpus", str(cpus), "--memory-mib", str(memory_mib), "--pid", str(g.pid_file),
               # The guest's way back (progress, the network watch), as QEMU's 10.0.2.100.
               "--guest-endpoint", f"{GUEST_ENDPOINT}={qemu.progress_command(g, self.layout)}"]
        for f in forwards or []:
            cmd += ["--forward", f"{f[0]}:{f[1]}"]
        if recovery:
            cmd.append("--recovery")
        if provision:
            # macOS 27+: Virtualization.framework makes tester (no Setup Assistant to type).
            cmd += ["--provision-user", USER, "--provision-password", PASSWORD, "--provision-name", USER]
        if restore:
            cmd += ["--restore", str(restore)]
        elif suspendable:
            cmd.append("--suspendable")           # no USB devices: its state can be saved
        if sound:
            cmd.append("--sound")                 # a machine's sound = true: a sound card
        if blocked:
            cmd += ["--network", "off"]
            boot = qemu.boot_capture(g)
            if boot:
                cmd += ["--capture", str(boot)]
        g.vnc.unlink(missing_ok=True)
        qemu.spawn(cmd, log)
        for _ in range(240 if restore else 40):        # a restore reads the memory back first
            time.sleep(0.5)
            if self.running() and g.vnc.exists():
                return
            if not self.running() and g.pid_file.exists():
                break
        text = log.read_text(errors="replace") if log.exists() else ""
        hint = ""
        if "Internal Virtualization error" in text or "VZErrorDomain" in text:
            hint = ("\n  macOS machines run in a desktop session: from wjtestd (its jobs, the UI), not from SSH"
                    if "Internal" in text else "\n  a Mac runs at most two macOS VMs at once")
        ui.die(f"wjtest-vz did not start {g.ref}:\n{text.strip()[-1500:]}{hint}")

    def up(self, layer: str | None = None, *, life: str | None = None, owner: str | None = None,
           display: str | None = None, forwards: list | None = None, lab: str | None = None,
           iso: str | None = None, netwatch: str | None = None) -> None:
        g = self.g
        from ..catalog import engines
        engines.refuse_off(engines.of_guest(self.g))
        if not g.image() and not self.vm_dir.is_dir():
            ui.die(f"{g.name} not created yet: wjtest vm create {g.name}")
        if self.running():
            ui.log(f"{g.ref} already running (ssh port {g.port()})")
            return
        run = {"cpus": config.env("VM_CPUS") or g["GUEST_CPUS"] or "4",
               "memory": config.env("VM_MEMORY") or g["GUEST_MEMORY"] or "8G", "provider": "vz",
               "sound": bool(g["GUEST_SOUND"])}
        net = "nat" if qemu.network_of(g) else "off"
        # A new instance: from a saved snapshot of its layer when there's one that fits, else
        # booted with a snapshot's MAC so that it can become one (warm: where it would go).
        warm, mac = None, None
        if not self.vm_dir.is_dir() and warm_on():
            if hostos.session_locked():
                ui.log(f"{g.ref}: booting, not from a saved state: {LOCKED}")
            else:
                warm, mac = self._pick_warm(self.layer_for(layer), run, net)
        restore = warm if warm and (warm / STATE_FILE).is_file() else None
        self.ensure_instance(layer, life=life, owner=owner, display=display, forwards=forwards, lab=lab, iso=iso,
                             warm=restore, mac=mac)
        meta = g.instance_meta()
        port = int(config.env("SSH_PORT") or 0) or util.free_port(2222)
        g.port_file.write_text(f"{port}\n")
        (g.instance / "run.json").write_text(json.dumps(run, indent=2) + "\n")
        opts = {"cpus": run["cpus"], "memory_mib": memory_mib(run["memory"]), "log": g.qemu_log,
                "forwards": [tuple(f) for f in meta.get("forwards") or []], "blocked": net == "off",
                # A lease's machine as its saved states have it (no USB devices), whether this
                # one is restored, saved or neither: every lease's configuration is the same.
                "suspendable": warm is not None, "sound": run["sound"]}
        t0 = time.time()
        if restore and not self._restore(port, restore, opts):
            restore = None                           # it didn't fit after all: booted instead
        if not restore:
            ui.log(f"starting {g.ref} ({g.desc})")
            self.start(port, **opts)
        if not self.wait_ssh(300):
            ui.warn(f"{g.ref} started but SSH does not answer yet (its screen: wjtest shot {g.ref})")
            return
        if restore:
            self._set_clock()
            ui.log(f"{g.ref} restored in {time.time() - t0:.0f} s (saved state)")
        elif warm and not (warm / STATE_FILE).exists():
            self._make_warm(warm, port, run, net, opts)
        ui.log(f"{g.ref} is up: wjtest ssh {g.ref}, wjtest deploy {g.ref} (ssh port {port})")
        from ..catalog import appearance                 # the machine's theme and background
        appearance.apply(self)

    def _pick_warm(self, lay, run: dict, net: str) -> tuple[Path | None, str | None]:
        """The snapshot of `lay` this instance can use: one whose MAC no other macOS VM here
        has. (snapshot dir, its MAC), the dir there yet or not; (None, None) when both MACs
        are in use."""
        unsavable = lay.dir / "warm" / "unsavable.json"
        if unsavable.is_file():
            try:
                why = json.loads(unsavable.read_text())
                if why.get("helper") == helper_stamp() and not why.get("locked"):
                    return None, None                # it failed with this wjtest-vz: boots, as before
            except ValueError:
                pass
        busy = busy_macs(self.layout, self.g.instance)
        for i in WARM:
            mac = warm_mac(i)
            if mac in busy:
                continue
            d = lay.dir / "warm" / f"{net}-{i}"
            meta = d / "warm.json"
            if meta.is_file():
                try:
                    want = json.loads(meta.read_text())
                except ValueError:
                    want = {}
                if bool(want.get("sound")) != bool(run.get("sound")):
                    ui.log(f"{self.g.ref}: its layer's saved state is {'with' if want.get('sound') else 'without'} "
                           "a sound card, and the machine now isn't: booting")
                    return None, None
                if (want.get("cpus"), want.get("memory")) != (run["cpus"], run["memory"]):
                    ui.log(f"{self.g.ref}: its layer's saved state is for {want.get('cpus')} CPUs and "
                           f"{want.get('memory')}, not {run['cpus']} and {run['memory']}: booting")
                    return None, None
            return d, mac
        return None, None

    def _restore(self, port: int, warm: Path, opts: dict) -> bool:
        """Starts the instance from its snapshot's saved state. False when the state doesn't fit
        (the snapshot is thrown away, the instance made again from its layer, to be booted)."""
        g = self.g
        state = g.instance / STATE_FILE
        ui.log(f"restoring {g.ref} ({g.desc}) from its saved state")
        try:
            self.start(port, restore=state, **opts)
            return True
        except ui.Fatal as e:
            ui.warn(f"{g.ref}: its saved state didn't restore ({str(e).splitlines()[-1][:200]}); "
                    "booting it, and making the snapshot again")
            if self.running():
                self.kill(quiet=True)
            shutil.rmtree(warm, ignore_errors=True)
            shutil.rmtree(self.vm_dir, ignore_errors=True)
            clone_vm(self.layer_for(None).disk.parent, self.vm_dir)
            return False
        finally:
            state.unlink(missing_ok=True)            # good only with the disk as it was: used up

    def _desktop_up(self, seconds: int = 180) -> bool:
        """tester's desktop is there (Dock and Finder run): what a saved state should hold."""
        end = time.time() + seconds
        while time.time() < end:
            if self.ssh_ok("pgrep -u tester -x Dock >/dev/null && pgrep -u tester -x Finder >/dev/null"):
                time.sleep(5)                        # and settled: its login items started
                return True
            time.sleep(3)
        return False

    def _set_clock(self) -> None:
        """A restored machine's clock is where it was when saved: set it from this Mac's."""
        now = dt.datetime.now(dt.UTC).strftime("%m%d%H%M%Y.%S")
        if not self.ssh_ok(f"sudo -n date -u {now} >/dev/null"):
            ui.warn(f"{self.g.ref}: could not set its clock after restoring (it may run behind)")

    def _make_warm(self, warm: Path, port: int, run: dict, net: str, opts: dict) -> None:
        """This freshly booted instance becomes its layer's snapshot: saved once its desktop is
        up, copied (APFS clones) to `warm`, then restored from its own state to carry on."""
        g = self.g
        if not self._desktop_up():
            ui.log(f"{g.ref}: its desktop didn't come up: no saved state made")
            return
        if hostos.session_locked():
            # Locked while it booted: not saved (it would stop the machine); the next lease tries.
            ui.log(f"{g.ref}: no saved state made: {LOCKED}")
            return
        state = g.instance / STATE_FILE
        ui.log(f"{g.ref}: saving its state, so the next lease restores instead of booting")
        t0 = time.time()
        r = control(self.control_sock, "save", timeout=600, path=str(state))
        if r.get("error"):
            state.unlink(missing_ok=True)
            # Not tried again on this layer until wjtest-vz changes (unless the screen was locked:
            # then the next lease with it unlocked tries): leases boot as before.
            with contextlib.suppress(OSError):
                warm.parent.mkdir(parents=True, exist_ok=True)
                (warm.parent / "unsavable.json").write_text(json.dumps(
                    {"helper": helper_stamp(), "error": r["error"],
                     "locked": bool(hostos.session_locked()),
                     "when": dt.datetime.now().isoformat(timespec="seconds"), "from": g.ref}, indent=2) + "\n")
            for _ in range(16):                       # wjtest-vz ends within seconds when the VM stopped
                if not self.running():
                    break
                time.sleep(0.5)
            if self.running():
                ui.warn(f"{g.ref}: saving its state failed ({r['error']}); it carries on as it is")
                return
            # The save took the machine down with it: up again, booted.
            tail = g.qemu_log.read_text(errors="replace").strip().splitlines()[-8:] if g.qemu_log.exists() else []
            ui.warn(f"{g.ref}: saving its state failed and stopped it ({r['error']}); booting it again"
                    + "".join(f"\n  | {x}" for x in tail))
            g.pid_file.unlink(missing_ok=True)
            self.start(port, **opts)
            if not self.wait_ssh(300):
                ui.warn(f"{g.ref} started but SSH does not answer yet")
            return
        for _ in range(120):                          # wjtest-vz ends once it has saved
            if not self.running():
                break
            time.sleep(0.5)
        g.pid_file.unlink(missing_ok=True)
        tmp = warm.with_name(warm.name + ".new")
        shutil.rmtree(tmp, ignore_errors=True)
        try:
            tmp.mkdir(parents=True)
            clone_vm(self.vm_dir, tmp / "vm")
            hostos.clone_file(state, tmp / STATE_FILE)
            (tmp / "warm.json").write_text(json.dumps(
                {"cpus": run["cpus"], "memory": run["memory"], "sound": run.get("sound", False), "network": net,
                 "mac": g.instance_meta().get("mac"),
                 "saved": dt.datetime.now().isoformat(timespec="seconds"), "from": g.ref,
                 "macos_host": platform.mac_ver()[0]},
                indent=2) + "\n")
            if not warm.exists():
                tmp.rename(warm)
        except (OSError, subprocess.CalledProcessError) as e:
            ui.warn(f"{g.ref}: could not keep its saved state as the layer's ({e})")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        ui.log(f"{g.ref}: saved in {time.time() - t0:.0f} s ({util.du(state)}); restoring it")
        try:
            self.start(port, restore=state, **opts)
        finally:
            state.unlink(missing_ok=True)
        if not self.wait_ssh(120):
            ui.warn(f"{g.ref} restored but SSH does not answer yet")

    # ---- stopping ------------------------------------------------------------------------------
    def poweroff_inside(self) -> bool:
        g = self.g
        try:
            g.port()
        except ui.Fatal:
            return False
        if not self.ssh_ok("exit"):
            return False
        with contextlib.suppress(subprocess.TimeoutExpired):
            subprocess.run(["ssh", *self.ssh_opts(), "tester@127.0.0.1", "sudo shutdown -h now"], env=qemu.ssh_env(),
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=20)
        return True

    def down(self, timeout: int = 90, hard: bool = True) -> bool:
        """macOS's own shutdown over SSH, else the VM's power button; wjtest-vz ends with the VM.
        After `timeout` seconds it is stopped (unless hard=False). True if it shut down by itself."""
        from .. import progress
        g = self.g
        if not self.running():
            ui.log(f"{g.ref} is not running")
            return True
        ui.log(f"shutting {g.ref} down")
        if not self.poweroff_inside():
            self.ctl("stop")
        t = 0
        while self.running() and t < timeout:
            time.sleep(2)
            t += 2
            progress.report(None, f"shutting down ({t} s)")
        clean = not self.running()
        if not clean and hard:
            ui.warn(f"no clean shutdown after {timeout} s; stopping the VM")
            self.kill(quiet=True)
        if clean or hard:
            g.pid_file.unlink(missing_ok=True)
        return clean

    def kill(self, quiet: bool = False) -> None:
        g = self.g
        if not self.running():
            if not quiet:
                ui.log(f"{g.ref} is not running")
            return
        if not quiet:
            ui.log(f"killing {g.ref}")
        self.ctl("kill")
        for _ in range(20):
            if not self.running():
                break
            time.sleep(0.25)
        if self.running():
            with contextlib.suppress(OSError, ValueError):
                os.kill(int(g.pid_file.read_text().strip()), 9)
        g.pid_file.unlink(missing_ok=True)

    def settle(self) -> None:
        pass                                  # no checkpoint overlays (qemu.VM's)

    def reset(self) -> None:
        g = self.g
        if self.running():
            ui.die(f"{g.ref} is running; wjtest vm down {g.ref} first")
        shutil.rmtree(self.vm_dir, ignore_errors=True)
        if g.is_default:
            (g.instance / "instance.json").unlink(missing_ok=True)
        ui.log(f"{g.ref} reset: the next 'up' starts from the current image")

    # ---- layers ----------------------------------------------------------------------------------
    def save_layer(self, key: str, meta: dict) -> None:
        """This instance becomes the layer `key` (its VM directory moved, no copying): how a
        remote CLI builds a project layer (kind "project") or the workbench saves one ("saved")."""
        from ..catalog import layers
        g = self.g
        kind = meta.get("kind", "project")
        out = layers.project_dir(self.layout, g.name, key)
        if (out / "layer.json").exists():
            ui.die(f"{g.name} has a layer {key} already")
        if not self.vm_dir.is_dir():
            ui.die(f"{g.ref} has no disk yet (it was never started, or was reset)")
        parent = layers.resolve(self.layout, g, self.made_on() or "")
        if parent is None:
            ui.die(f"{g.ref}: the layer it was made on ({self.made_on()}) is gone")
        if kind == "saved" and g.instance_meta().get("life") == "readonly":
            ui.die(f"{g.ref} is read-only: it keeps nothing to save")
        if self.running() and not self.down(timeout=120, hard=False):
            ui.die(f"{g.ref} did not shut down cleanly; nothing was saved")
        tmp = out.with_name(out.name + ".build")
        shutil.rmtree(tmp, ignore_errors=True)
        tmp.mkdir(parents=True)
        self.vm_dir.rename(tmp / "vm")
        info = {"kind": kind, "key": key, "machine": g.name, "hash": str(meta.get("hash", "")),
                "image": parent.image, "parent": {"kind": parent.kind, "key": parent.key, "ident": parent.ident},
                "built": dt.datetime.now().isoformat(timespec="seconds"), "minutes": meta.get("minutes"),
                "saved_from": g.ref, **{k: meta[k] for k in ("project", "packages", "script", "tools", "below") if k in meta}}
        if kind == "saved":
            info.update(self._saved_meta(parent, meta, "clean shutdown"))
        (tmp / "layer.json").write_text(json.dumps(info, indent=2) + "\n")
        tmp.rename(out)
        shutil.rmtree(g.instance, ignore_errors=True)
        ui.log(f"{g.ref} is now the layer {key}")

    # ---- what macOS machines don't do (yet) ---------------------------------------------------
    def suspend_refusal(self) -> str:
        return "macOS machines can't be suspended (their leases restore a layer's saved state instead)"

    def suspend(self) -> None:
        ui.die(self.suspend_refusal())

    def saved_state(self) -> dict | None:
        return None

    # ---- the screen ------------------------------------------------------------------------------
    def screenshot(self, out: Path, fmt: str = "png") -> bool:
        from ..screen.rfbclient import RFB, RFBError
        out.parent.mkdir(parents=True, exist_ok=True)
        try:
            with RFB.connect_unix(util.short_sock(self.g.vnc), timeout=20) as v:
                v.screenshot().save_png(str(out))
            return True
        except (OSError, RFBError):
            return False


# Runs a command in tester's desktop session (as wjtestd's jobs run in the node user's): from
# SSH, launchctl asuser puts it in that session's bootstrap namespace, where the window server,
# TCC's grants and the open windows are.
IN_SESSION = 'sudo launchctl asuser "$(id -u tester)" sudo -u tester -H '


def session_python(vm) -> tuple[str, str]:
    """How a command gets into a Mac's desktop session (its prefix), and the Python the agent
    runs with there. A physical Mac: its own account's session (providers/physical.py) and its
    own Python. A VM: tester's, and the blueprint's Python."""
    if vm.g.physical:
        from .physical import mac_session, python
        return mac_session(vm), python(vm)
    return IN_SESSION, "/usr/local/bin/python3.12"


def start_way_back(vm: MacVM) -> str:
    """The relay in a macOS guest to wjtest-vz's guest endpoint (vsock-back.pl), started as
    tester and left running (a second start leaves at once): the URL the agent posts to, or ""
    when it doesn't come up (then G8 and the network marks skip, as before)."""
    script = base64.b64encode((HERE / "recipes" / "macos" / "vsock-back.pl").read_bytes()).decode()
    ok = vm.ssh_ok(f"echo {script} | base64 -D > /tmp/wjtest-vsock-back.pl && "
                   f"(nohup /usr/bin/perl /tmp/wjtest-vsock-back.pl {GUEST_ENDPOINT} >/dev/null 2>&1 &) && "
                   f"for i in 1 2 3 4 5 6 7 8 9 10; do nc -z 127.0.0.1 {GUEST_ENDPOINT} && exit 0; sleep 0.3; done; exit 1")
    if not ok:
        ui.warn(f"{vm.g.ref}: the way back to wjtest didn't start: progress and network marks are off")
        return ""
    return f"http://127.0.0.1:{GUEST_ENDPOINT}/"


def check(vm: MacVM, project, out: Path, only: str | None, checks: Path) -> int:
    """`wjtest check` in a macOS guest: tests/guest/run.py with the macos driver, in the session."""
    from .. import progress
    g = vm.g
    sec = project.section("check", "macos")
    values = project.values("macos", sec, guest=g.name)
    if sec.get("require") and not vm.ssh_ok(util.expand(sec["require"], values)):
        ui.die(util.expand(sec.get("require_message", "{guest} is not ready (wjtest deploy {guest})"), values))
    out.mkdir(parents=True, exist_ok=True)
    progress.report(3, "check: copying the checks in", force=True)
    if not vm.rsync("-a", "--delete", f"{checks}/", "tester@127.0.0.1:.cache/wjtest/checks/"):
        ui.die("rsync failed")
    ui.log(f"checks in {g.name} (macOS session, macos driver)")
    args = " ".join(util.expand(sec.get("args", ""), values).split())
    # A physical Mac has no way back to wjtestd (G8 skips). A VM: back over vsock, through the
    # relay started here.
    in_session, py = session_python(vm)
    url = "" if g.physical else start_way_back(vm)
    from ..cli.guestcmds import app_command, deploy_command, mac_app
    app = app_command(project, "macos", values)
    if app:
        mac_app(vm, project, values, "ensure")
    redeploy = deploy_command(project, "macos", values)
    app_env = " ".join(x for x in (f"WJTEST_APP={shlex.quote(app)}" if app else "",
                                   'WJTEST_APP_LOG="$HOME/.cache/wjtest/app.log"' if app else "",
                                   f"WJTEST_DEPLOY={shlex.quote(redeploy)}" if redeploy else "") if x)
    cmd = ("rm -rf ~/.cache/wjtest/out; cd ~/.cache/wjtest && " + in_session + f"env WJTEST_PROGRESS_URL={url} {app_env} {sec.get('env', '')} "
           f"{py} checks/run.py --driver macos --target {g.name} --out out {args}"
           + (f" --only {only}" if only else "") + " 2>&1")
    progress.report(5, "check: running the checks", force=True)
    rc = checkrun.run(vm, cmd, out)
    progress.report(95, "check: copying the results", force=True)
    if not vm.rsync("-a", "tester@127.0.0.1:.cache/wjtest/out/", f"{out}/"):
        ui.warn("could not copy the results back")
    rc = checkrun.finish(out, rc)
    if app:
        (out / "logs").mkdir(parents=True, exist_ok=True)
        if not vm.rsync("-a", "tester@127.0.0.1:.cache/wjtest/app.log", f"{out}/logs/app.log"):
            ui.warn("could not copy the app's log back")
    shot = out / "shots" / "screen.png"
    if not vm.screenshot(shot):
        shot.unlink(missing_ok=True)
    progress.report(100, "checks passed" if rc == 0 else "checks failed", force=True)
    return rc

