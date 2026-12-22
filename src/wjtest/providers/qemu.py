"""QEMU/KVM guests: Linux and Windows.

Plain QEMU, no libvirt: KVM, UEFI, a display, audio to the host, QMP and an SSH port
forward. Linux guests get virgl; Windows guests get Secure Boot, a software TPM (swtpm),
Hyper-V enlightenments and a plain virtio-vga.

The virtual hardware must not change: installed guests (Windows above all) would see new
devices. tests/test_qemu_golden.py compares build_command() with captured command lines.
"""

from __future__ import annotations

import base64
import contextlib
import datetime as dt
import functools
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

from .. import RECIPES, config
from ..catalog import disktree
from ..host import hostos
from ..network import netwatch
from .. import ui, util
from ..catalog.guests import Guest, stop_note
from . import qmp

PROVISION_OK = "WJTEST-PROVISION: OK"
LAB_MCAST = "230.77.0.1:7377"     # the lab network's multicast group
LAB_NET = "10.77.0"               # its addresses: 10.77.0.<n>/24, set in the guest over SSH


def progress_command(g: Guest, layout) -> str:
    """What QEMU runs for each connection to http://10.0.2.100/ in the guest: this wjtest,
    passing it to the daemon as this VM's progress (progress.py)."""
    return (f"env WJTEST_HOME={shlex.quote(str(layout.root))} {shlex.quote(hostos.stable_python())} "
            f"-m wjtest guest-progress {g.ref}")


def lab_mac(ref: str) -> str:
    """A stable MAC address for a VM's lab NIC, from its ref (52:54:00 is QEMU's prefix)."""
    import hashlib
    h = hashlib.sha256(ref.encode()).digest()
    return f"52:54:00:{h[0]:02x}:{h[1]:02x}:{h[2]:02x}"
PROVISION_FAILED = "WJTEST-PROVISION: FAILED"
PROVISION_PREFIX = "WJTEST-PROVISION: "


# ---- the command line -----------------------------------------------------------------

# The blueprint's package commands, as the guest's scripts get them (base.sh, setup/linux.sh).
PKG_ENV = ("GUEST_PKG_INSTALL", "GUEST_PKG_REFRESH", "GUEST_PKG_CLEAN", "GUEST_PKG_LIST", "GUEST_SETUP_TOOLS",
           "GUEST_DESKTOP_TOOLS")


def network_card(nic: str, card: tuple[str, str] | None) -> list[str]:
    """A VM's card on a wjtest network (run/netvm.py): (its address, the socket it connects to, again and
    again while nobody is there)."""
    if not card:
        return []
    again = "reconnect-ms=1000" if tuple(int(x) for x in re.findall(r"\d+", qemu_version() or "99")[:2]) >= (9, 2) else "reconnect=1"
    path = card[1].replace(",", ",,")
    return ["-netdev", f"stream,id=wjnet,server=off,{again},addr.type=unix,addr.path={path}", "-device", f"{nic},netdev=wjnet,mac={card[0]}"]


def fetch_text(url: str, limit: int = 4 * 1024 * 1024) -> str:
    import urllib.request
    with urllib.request.urlopen(url, timeout=60) as r:
        return r.read(limit).decode(errors="replace")


def sums_lookup(text: str, name: str) -> str:
    """A file's sha256 from a checksum list: `<hash>  <name>` (sha256sum) or
    `SHA256 (<name>) = <hash>` (BSD style, Fedora's CHECKSUM)."""
    import re
    for line in text.splitlines():
        m = re.match(r"^\s*([0-9a-fA-F]{64})\s+\*?(\S+)\s*$", line)
        if m and Path(m.group(2)).name == name:
            return m.group(1).lower()
        m = re.match(r"^\s*SHA256\s*\((.+)\)\s*=\s*([0-9a-fA-F]{64})\s*$", line)
        if m and Path(m.group(1)).name == name:
            return m.group(2).lower()
    return ""


@dataclass
class Files:
    """The files one QEMU run uses."""
    disk: Path
    vars: Path
    qmp: Path
    pid: Path
    serial: Path
    tpm_sock: Path | None = None
    seed: Path | None = None
    install_iso: Path | None = None
    virtio_iso: Path | None = None
    live_iso: Path | None = None      # a plain machine's ISO, kept attached to its VMs (a live machine)
    boot_iso: Path | None = None      # an ISO a VM was started with (the ISO row's Start): booted first


def display_args(windows: bool, kind: str) -> list[str]:
    if windows:
        table = {
            "gtk": "-device virtio-vga -display gtk,zoom-to-fit=off",
            "sdl": "-device virtio-vga -display sdl",
            "egl-headless": "-device virtio-vga -display none",
            "none": "-device virtio-vga -display none",
        }
    else:
        table = {
            "gtk": "-device virtio-vga-gl -display gtk,gl=on,zoom-to-fit=off",
            "sdl": "-device virtio-vga-gl -display sdl,gl=on",
            "egl-headless": "-device virtio-vga-gl -display egl-headless",
            "none": "-vga std -display none",
        }
    if kind not in table:
        ui.die("WJTEST_VM_DISPLAY: gtk, sdl, egl-headless or none")
    return table[kind].split()


# Hardware: a preset (the machine's `hardware`: modern or compatible) and its parts, each of
# which the machine may set on its own (disk_bus, nic, video; firmware; qemu_args, extra
# arguments as an escape hatch). modern: virtio disk, network and display (GL on Linux): fast,
# needs the guest's virtio drivers. compatible: a SATA disk, an e1000 network card, QEMU's
# standard VGA: what nearly every OS's installer finds without extra drivers. When a system
# doesn't get on with a part, another one is a setting away (the machine's Hardware…).
HARDWARE = ("modern", "compatible")
PRESETS = {"modern": {"disk_bus": "virtio", "nic": "virtio", "video": "virtio-gl"},
           "compatible": {"disk_bus": "sata", "nic": "e1000", "video": "std"}}
DISK_BUSES = ("virtio", "sata", "nvme")
NICS = {"virtio": "virtio-net-pci", "e1000": "e1000", "e1000e": "e1000e", "rtl8139": "rtl8139"}
VIDEOS = ("virtio-gl", "virtio", "std", "cirrus")
NON_GL_DISPLAY = {"gtk": "-display gtk,zoom-to-fit=off", "sdl": "-display sdl", "egl-headless": "-display none",
                  "none": "-display none", "cocoa": "-display cocoa"}
VIDEO_DEVICE = {"virtio": ["-device", "virtio-vga"], "std": ["-vga", "std"], "cirrus": ["-vga", "cirrus"]}


def hardware_of(guest: Guest) -> str:
    hw = guest["GUEST_HARDWARE"] or "modern"
    if hw not in HARDWARE:
        ui.die(f"{guest.name}: hardware '{hw}' (modern or compatible)")
    return hw


def preset_parts(preset: str, windows: bool = False) -> dict:
    """A preset's parts (Windows' modern display is virtio without GL)."""
    parts = dict(PRESETS[preset])
    if windows and parts["video"] == "virtio-gl":
        parts["video"] = "virtio"
    return parts


def machine_network(guest: Guest) -> bool:
    """Whether the machine's VMs may reach the network by default (its `network`, "off" to block it)."""
    return guest["GUEST_NETWORK"] != "off"


def network_of(guest: Guest) -> bool:
    """Whether this VM may reach the network: the nearest disk under it that says (a layer's
    own setting, layers.inherited), else its machine's. Only for VMs as they run: building
    images (installing, provisioning, layers) has the network."""
    from ..catalog import layers
    try:
        v, _ = layers.inherited(guest.layout, guest, layers.start_layer(guest.layout, guest), "network")
    except (OSError, ValueError, ui.Fatal):
        v = None
    return machine_network(guest) if v is None else bool(v)


def boot_capture(g: Guest, watch: bool = False) -> Path | None:
    """A VM whose network is blocked has its attempts watched from boot (cheap: nothing answers,
    so there's little), and one started with `watch` (Start's "Watch its network from boot") all
    it sends, for its Network tab: the file, fresh, else None."""
    if network_of(g) and not watch:
        return None
    folder = g.instance / "net"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "boot.pcap").unlink(missing_ok=True)
    return folder / "boot.pcap"


def hardware_parts(guest: Guest) -> dict:
    """The machine's hardware, part by part: its preset's, with what the machine sets itself."""
    preset = hardware_of(guest)
    parts = preset_parts(preset, guest.windows)
    for key, var, allowed in (("disk_bus", "GUEST_DISK_BUS", DISK_BUSES), ("nic", "GUEST_NIC", tuple(NICS)),
                              ("video", "GUEST_VIDEO", VIDEOS)):
        if guest[var]:
            if guest[var] not in allowed:
                ui.die(f"{guest.name}: {key} '{guest[var]}' ({', '.join(allowed)})")
            parts[key] = guest[var]
    return {"preset": preset, **parts, "firmware": firmware_of(guest), "qemu_args": guest["GUEST_QEMU_ARGS"]}


def video_args(video: str, display: str, win: bool) -> list[str]:
    """The display device and how QEMU shows it, for a run."""
    if display not in NON_GL_DISPLAY:
        ui.die("WJTEST_VM_DISPLAY: gtk, sdl, egl-headless or none")
    if video == "virtio-gl":
        # No GL without a display to render for: QEMU's standard VGA then (as wjtest always had).
        # macOS's QEMU has no GL at all: a plain virtio VGA in a Cocoa window.
        if display == "cocoa":
            return ["-device", "virtio-vga", "-display", "cocoa"]
        return ["-vga", "std", "-display", "none"] if display == "none" else display_args(False, display)
    if video == "virtio" and win:
        return display_args(True, display)
    return [*VIDEO_DEVICE[video], *NON_GL_DISPLAY[display].split()]


def audio_args(kind: str) -> list[str]:
    table = {"pipewire": "pipewire", "pa": "pa", "coreaudio": "coreaudio", "none": "none"}
    if kind not in table:
        ui.die("WJTEST_VM_AUDIO: pipewire, pa, coreaudio or none")
    return ["-audiodev", f"{table[kind]},id=snd0"]


def cdrom(ident: str, iso: Path, port: int, bootindex: int | None = None) -> list[str]:
    dev = f"ide-cd,drive={ident},bus=ide.{port}" + (f",bootindex={bootindex}" if bootindex is not None else "")
    return ["-drive", f"if=none,id={ident},media=cdrom,readonly=on,file={iso}", "-device", dev]


VIRTIOFS_TAG = "wjtest"


def virtiofsd() -> str | None:
    """virtiofsd (Debian and Ubuntu: /usr/libexec; Fedora: /usr/libexec; Arch: /usr/lib), or
    WJTEST_VIRTIOFSD."""
    for p in (os.environ.get("WJTEST_VIRTIOFSD"), shutil.which("virtiofsd"), "/usr/libexec/virtiofsd",
              "/usr/lib/qemu/virtiofsd", "/usr/lib/virtiofsd"):
        if p and os.access(p, os.X_OK):
            return p
    return None


def start_virtiofsd(instance: Path, share: str, writable: bool = False) -> str:
    """virtiofsd for a VM's mapped folder, on a socket in its instance folder; it ends when
    QEMU lets go of it. The socket's path, for QEMU."""
    exe = virtiofsd()
    if not exe:
        ui.die("mapping a folder needs virtiofsd: sudo apt install virtiofsd (dnf install virtiofsd, pacman -S virtiofsd)")
    if not Path(share).is_dir():
        ui.die(f"{share}: no such folder to map")
    sock = util.short_sock(instance / "virtiofs.sock")
    Path(sock).unlink(missing_ok=True)
    log = open(instance / "virtiofsd.log", "ab")
    subprocess.Popen([exe, f"--socket-path={sock}", f"--shared-dir={share}", "--sandbox=none", "--cache=auto",
                      *([] if writable else ["--readonly"])], stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                     start_new_session=True)
    for _ in range(50):
        if Path(sock).exists():
            return sock
        time.sleep(0.1)
    ui.die(f"virtiofsd didn't start (its log: {instance / 'virtiofsd.log'})")


def virtiofs_args(sock: str, memory: str) -> list[str]:
    """QEMU's side: a vhost-user-fs device on the socket; its memory shared with virtiofsd
    (memfd, one NUMA node the size of -m)."""
    return ["-object", f"memory-backend-memfd,id=wjmem,size={memory},share=on", "-numa", "node,memdev=wjmem",
            "-chardev", f"socket,id=wjfs,path={sock}", "-device", f"vhost-user-fs-pci,chardev=wjfs,tag={VIRTIOFS_TAG}"]


def host_cpuid_level() -> int:
    """The host CPU's highest basic CPUID leaf (Linux's /proc/cpuinfo); 0 where unknown."""
    with contextlib.suppress(OSError):
        m = re.search(r"^cpuid level\s*:\s*(\d+)", Path("/proc/cpuinfo").read_text(), re.M)
        if m:
            return int(m.group(1))
    return 0


def control_args(qmp_path: Path, vnc: Path | None) -> tuple[list[str], list[str]]:
    """QEMU's QMP and (headless) VNC arguments: Unix sockets at those paths, or where there are
    none (Windows; WJTEST_TRANSPORT=tcp) TCP on 127.0.0.1: free ports chosen and written to
    the same paths (util.write_endpoint), the VNC with a password QEMU reads from a private
    file (a secret object: never on a command line) and whoever connects finds beside the port.
    QMP over TCP has no authentication of its own: anyone on this computer could reach it
   ."""
    if config.local_transport() != "tcp":
        return (["-qmp", f"unix:{util.short_sock(qmp_path)},server=on,wait=off"],
                ["-vnc", f"unix:{util.short_sock(vnc)}"] if vnc else [])
    import secrets
    qport = util.free_port(4440)
    util.write_endpoint(qmp_path, qport)
    qmp_args = ["-qmp", f"tcp:127.0.0.1:{qport},server=on,wait=off"]
    vnc_args: list[str] = []
    if vnc:
        vport = util.free_port(5910)
        pw = secrets.token_urlsafe(6)[:8]                   # VNC passwords: 8 characters at most
        secret = Path(f"{vnc}.secret")
        util.write_private(secret, pw)
        util.write_endpoint(vnc, vport, pw)
        vnc_args = ["-object", f"secret,id=wjvnc,file={secret}",
                    "-vnc", f"127.0.0.1:{vport - 5900},password-secret=wjvnc"]
    return qmp_args, vnc_args


def build_command(guest: Guest, mode: str, files: Files, *, port: int, ovmf_code: str, name: str,
                  display: str = "gtk", audio: str = "pipewire", provision_display: str | None = None,
                  cpus: str | None = None, memory: str | None = None, vnc: Path | None = None,
                  snapshot: bool = False, forwards: list | tuple = (), lab_mac: str | None = None,
                  progress_cmd: str | None = None, accel: str | None = None, isolated: bool = False,
                  netcap: Path | None = None, cpu_model: str | None = None,
                  network: tuple[str, str] | None = None) -> list[str]:
    """QEMU's command line for a guest. accel: kvm, hvf or tcg (default: what this machine can
    do for the guest's arch, hostos.accel). isolated: the guest reaches neither the host nor
    the network (user networking's restrict=on); the port forwards (SSH) and the progress
    guestfwd still work, being explicit rules. netcap: its packets' headers from boot to this
    pcap file (netwatch.py: the VM page's Network tab). network: a second card, on a wjtest
    network (network_card)."""
    accel = accel or hostos.accel(guest.arch)
    if guest.arch == "aarch64":
        return build_command_aarch64(guest, mode, files, port=port, firmware_code=ovmf_code, name=name,
                                     display=display, audio=audio, provision_display=provision_display, cpus=cpus,
                                     memory=memory, vnc=vnc, snapshot=snapshot, forwards=forwards, lab_mac=lab_mac,
                                     progress_cmd=progress_cmd, accel=accel, isolated=isolated, netcap=netcap,
                                     cpu_model=cpu_model, network=network)
    win = guest.windows
    hw = hardware_parts(guest)
    default_video = hw["video"] == preset_parts("modern", win)["video"]
    # A read-only instance (the workbench): QEMU keeps its writes in a
    # temporary file it drops when it exits.
    snap = ",snapshot=on" if snapshot else ""
    # The disk boots first, unless the VM was started with an ISO to boot (then it comes second).
    dboot = 1 if mode == "run" and files.boot_iso else 0
    if mode == "provision":
        aud = ["-audiodev", "none,id=snd0"]
        if win:
            disp = display_args(True, provision_display or "none")
            extra = [*cdrom("inst", files.install_iso, 0, 1), *cdrom("virtio", files.virtio_iso, 1),
                     *cdrom("seed", files.seed, 2), "-serial", f"file:{files.serial}"]
        else:
            disp = display_args(False, provision_display) if provision_display else ["-display", "none", "-vga", "std"]
            extra = ["-drive", f"file={files.seed},media=cdrom,readonly=on", "-serial", f"file:{files.serial}",
                     "-no-reboot"]
    elif mode == "run":
        disp = video_args(hw["video"], display, win)
        aud = audio_args(audio)
        extra = ["-serial", f"file:{files.serial}"]
        if files.live_iso:             # a plain machine that boots its ISO (a live machine), after its disk
            extra = [*cdrom("inst", files.live_iso, 0, 2 if files.boot_iso else 1), *extra]
        if files.boot_iso:             # started with an ISO: it boots first, the disk after it
            extra = [*cdrom("boot", files.boot_iso, 2, 0), *extra]
    elif mode == "install":
        # Installed by hand: the ISO as a CD after the disk in the
        # boot order (an empty disk falls through to it; the installed one boots itself), the
        # screen over VNC only.
        disp = ["-display", "none", "-vga", "virtio" if not win else "std"] if not win else display_args(True, "none")
        if not default_video:
            disp = [*VIDEO_DEVICE.get(hw["video"], ["-vga", "virtio"]), "-display", "none"]
        aud = ["-audiodev", "none,id=snd0"]
        extra = [*(cdrom("inst", files.install_iso, 0, 1) if files.install_iso else []),
                 *(cdrom("virtio", files.virtio_iso, 1) if files.virtio_iso else []), "-serial", f"file:{files.serial}"]
    else:
        raise ValueError(mode)

    # The CPU: the host's with KVM (Windows with Hyper-V's enlightenments, which only KVM has),
    # the host's with HVF, QEMU's most capable model when emulated.
    cpu = "host" if accel in ("kvm", "hvf") else "max"
    if win:
        machine = ["-machine", f"q35,accel={accel},smm=on", "-global", "ICH9-LPC.disable_s3=1",
                   "-global", "driver=cfi.pflash01,property=secure,value=on"]
        if accel == "kvm":
            cpu = ("host,hv-relaxed,hv-vapic,hv-spinlocks=0x1fff,hv-time,hv-vpindex,hv-synic,hv-stimer,"
                   "hv-frequencies,hv-tlbflush,hv-ipi")
            # Windows' own hypervisor (Hyper-V, WSL2, VBS, memory integrity) resets the VM in its
            # boot loader when the CPU reports CPUID leaves above 0x1E, as recent Intel CPUs do
            # (0x1F, 0x20 on Alder Lake): cap the level there; never raise it.
            if host_cpuid_level() > 30:
                cpu += ",level=30"
        platform = ["-chardev", f"socket,id=chrtpm,path={util.short_sock(files.tpm_sock)}", "-tpmdev",
                    "emulator,id=tpm0,chardev=chrtpm", "-device", "tpm-crb,tpmdev=tpm0"]
        storage = ["-drive", f"file={files.disk},if=none,id=hd0,format=qcow2,discard=unmap" + snap,
                   "-device", f"virtio-blk-pci,drive=hd0,bootindex={dboot}"]
    else:
        # TCG's thread=multi is -accel's, not -machine's (QEMU refuses it there), and -accel
        # can't go with -machine accel=: emulated guests name theirs with -accel alone.
        machine = ["-machine", "q35", "-accel", "tcg,thread=multi"] if accel == "tcg" else \
            ["-machine", f"q35,accel={accel}"]
        platform = []
        storage = ["-drive", f"file={files.disk},if=virtio,format=qcow2,discard=unmap" + snap]
        if mode == "install" or (mode == "run" and (files.live_iso or files.boot_iso)):
            storage = ["-drive", f"file={files.disk},if=none,id=hd0,format=qcow2,discard=unmap" + snap,
                       "-device", f"virtio-blk-pci,drive=hd0,bootindex={dboot}"]
    if win and mode == "install":
        storage = ["-drive", f"file={files.disk},if=none,id=hd0,format=qcow2,discard=unmap",
                   "-device", "virtio-blk-pci,drive=hd0,bootindex=0"]
    if hw["disk_bus"] == "sata":
        # A SATA disk on the q35's AHCI controller (its ports 0-2 carry the CDs).
        storage = ["-drive", f"file={files.disk},if=none,id=hd0,format=qcow2,discard=unmap" + snap,
                   "-device", f"ide-hd,drive=hd0,bus=ide.4,bootindex={dboot}"]
    elif hw["disk_bus"] == "nvme":
        storage = ["-drive", f"file={files.disk},if=none,id=hd0,format=qcow2,discard=unmap" + snap,
                   "-device", f"nvme,drive=hd0,serial=wjtest-hd0,bootindex={dboot}"]
    nic = NICS[hw["nic"]]
    # WJTEST_VM_CPU: QEMU's -cpu as given, in place of the above (e.g. a Windows guest running
    # Hyper-V itself, which may need hv-evmcs, hv-passthrough or plain host).
    if cpu_model:
        cpu = cpu_model
    # Extra arguments (the machine's qemu_args): anything the settings don't cover.
    more = shlex.split(hw["qemu_args"]) if hw["qemu_args"] and mode in ("run", "install") else []
    # A machine whose disk boots the old way (an MBR disk image): SeaBIOS, no UEFI firmware.
    firmware = [] if firmware_of(guest) == "bios" else [
        "-drive", f"if=pflash,format={'qcow2' if ovmf_code.endswith('.qcow2') else 'raw'},readonly=on,file={ovmf_code}",
        "-drive", f"if=pflash,format=raw,file={files.vars}"]

    ctl = control_args(files.qmp, vnc)           # QMP and VNC: Unix sockets, or TCP (Windows)
    return [
        "qemu-system-x86_64",
        "-name", name,
        *machine, "-cpu", cpu, "-smp", cpus or guest["GUEST_CPUS"] or "4", "-m", memory or guest["GUEST_MEMORY"] or "6G",
        *firmware,
        *platform,
        *storage,
        *disp,
        *aud, "-device", "ich9-intel-hda", "-device", "hda-output,audiodev=snd0",
        "-nic", f"user,{'id=net0,' if netcap else ''}model={nic}{',restrict=on' if isolated else ''},hostfwd=tcp:127.0.0.1:{port}-:22"
                + "".join(f",hostfwd=tcp:127.0.0.1:{h}-:{gp}" for h, gp in forwards)
                # http://10.0.2.100/ in the guest: its progress for the UI (progress.py). QEMU's
                # option syntax doubles a comma inside a value.
                + (f",guestfwd=tcp:10.0.2.100:80-cmd:{progress_cmd.replace(',', ',,')}" if progress_cmd else ""),
        # The lab network (between nodes in wjtest's own VMs): a second NIC on a multicast socket
        # network shared by the VMs that ask for it, no root needed.
        *(netwatch.boot_args("net0", netcap) if netcap else []),
        *(["-netdev", f"socket,id=lab,mcast={LAB_MCAST},localaddr=127.0.0.1",
           "-device", f"{nic},netdev=lab,mac={lab_mac}"] if lab_mac else []),
        *network_card(nic, network),
        *(["-device", "virtio-rng-pci"] if hw["preset"] == "modern" else []), "-usb", "-device", "usb-tablet",
        *ctl[0],
        "-pidfile", str(files.pid),
        *extra,
        *more,
        # A VNC server on a Unix socket for headless instances (the daemon relays it to the
        # UI). Not guest-visible hardware, so it doesn't count against the golden files.
        *ctl[1],
    ]


def build_command_aarch64(guest: Guest, mode: str, files: Files, *, port: int, firmware_code: str, name: str,
                          display: str, audio: str, provision_display: str | None, cpus: str | None,
                          memory: str | None, vnc: Path | None, snapshot: bool, forwards, lab_mac: str | None,
                          progress_cmd: str | None, accel: str, isolated: bool = False,
                          netcap: Path | None = None, cpu_model: str | None = None,
                          network: tuple[str, str] | None = None) -> list[str]:
    """An arm64 guest: QEMU's virt machine, UEFI (AAVMF), virtio throughout.
    No IDE, VGA or PS/2 there: CDs on virtio-scsi, the cloud-init seed a virtio disk, a virtio
    GPU, USB keyboard and tablet."""
    hw = hardware_parts(guest)
    win = guest.windows
    if hw["disk_bus"] == "sata" or hw["video"] in ("std", "cirrus"):
        ui.die(f"{guest.name}: arm64 machines have no SATA or VGA (the compatible preset): virtio, or nvme for the disk")
    if win and not guest["GUEST_DISK_BUS"]:
        hw["disk_bus"] = "nvme"           # Windows on ARM has an NVMe driver of its own; viostor comes later
    snap = ",snapshot=on" if snapshot else ""
    dboot = 1 if mode == "run" and files.boot_iso else 0
    scsi = [] if win else ["-device", "virtio-scsi-pci,id=scsi0"]

    def cd(ident: str, iso: Path, bootindex: int | None = None) -> list[str]:
        # Windows Setup's WinPE has no virtio-scsi driver to read its own media from: USB storage.
        dev = f"usb-storage,drive={ident}" if win else f"scsi-cd,drive={ident},bus=scsi0.0"
        return ["-drive", f"if=none,id={ident},media=cdrom,readonly=on,file={iso}",
                "-device", dev + (f",bootindex={bootindex}" if bootindex is not None else "")]
    # Windows: the firmware's framebuffer (ramfb) until a virtio GPU driver is in; Linux: virtio-gpu.
    gpu = ["-device", "ramfb"] if win else ["-device", "virtio-gpu-pci"]
    show = {"cocoa": ["-display", "cocoa"], "gtk": ["-display", "gtk,zoom-to-fit=off"], "sdl": ["-display", "sdl"],
            "egl-headless": ["-display", "none"], "none": ["-display", "none"]}
    if mode == "provision" and win:
        # Windows Setup from its ISO, the virtio drivers and the answer file as more CDs (windows.py).
        disp = [*gpu, *show.get(provision_display or "none", show["none"])]
        aud = ["-audiodev", "none,id=snd0"]
        extra = ["-serial", f"file:{files.serial}"]
        cds = [*cd("inst", files.install_iso, 1), *cd("virtio", files.virtio_iso), *cd("seed", files.seed)]
    elif mode == "provision":
        disp = [*gpu, *show.get(provision_display or "none", show["none"])]
        aud = ["-audiodev", "none,id=snd0"]
        extra = ["-drive", f"if=virtio,format=raw,readonly=on,file={files.seed}", "-serial", f"file:{files.serial}",
                 "-no-reboot"]
        cds: list[str] = []
    elif mode in ("run", "install"):
        if display not in show:
            ui.die("WJTEST_VM_DISPLAY: cocoa, gtk, sdl, egl-headless or none")
        disp = [*gpu, *show[display if mode == "run" else "none"]]
        aud = audio_args(audio) if mode == "run" else ["-audiodev", "none,id=snd0"]
        extra = ["-serial", f"file:{files.serial}"]
        cds = []
        if mode == "install" and files.install_iso:
            cds += cd("inst", files.install_iso, 1)
        if mode == "install" and files.virtio_iso:
            cds += cd("virtio", files.virtio_iso)
        if mode == "run" and files.live_iso:
            cds += cd("inst", files.live_iso, 2 if files.boot_iso else 1)
        if mode == "run" and files.boot_iso:
            cds += cd("boot", files.boot_iso, 0)
    else:
        raise ValueError(mode)
    bus = "nvme" if hw["disk_bus"] == "nvme" else "virtio-blk-pci"
    storage = ["-drive", f"file={files.disk},if=none,id=hd0,format=qcow2,discard=unmap" + snap,
               "-device", f"{bus},drive=hd0,bootindex={dboot}" + (",serial=wjtest-hd0" if bus == "nvme" else "")]
    nic = NICS[hw["nic"]]
    more = shlex.split(hw["qemu_args"]) if hw["qemu_args"] and mode in ("run", "install") else []
    machine = "virt" if accel == "tcg" else f"virt,accel={accel}"   # tcg: -accel below (as x86's)
    # A TPM for Windows, except with Apple's Hypervisor framework: it refuses tpm-tis-device's
    # register window (HV_BAD_ARGUMENT: not a whole 16 KiB page). Setup's TPM check is skipped on
    # arm64 anyway (windows.arm64_answers).
    tpm = ["-chardev", f"socket,id=chrtpm,path={util.short_sock(files.tpm_sock)}", "-tpmdev",
           "emulator,id=tpm0,chardev=chrtpm", "-device", "tpm-tis-device,tpmdev=tpm0"] \
        if win and files.tpm_sock and accel != "hvf" else []
    ctl = control_args(files.qmp, vnc)           # QMP and VNC: Unix sockets, or TCP (Windows)
    return [
        "qemu-system-aarch64",
        "-name", name,
        "-machine", machine, *(["-accel", "tcg,thread=multi"] if accel == "tcg" else []),
        "-cpu", cpu_model or ("host" if accel in ("kvm", "hvf") else "max"),
        "-smp", cpus or guest["GUEST_CPUS"] or "4", "-m", memory or guest["GUEST_MEMORY"] or "6G",
        "-drive", f"if=pflash,format=raw,readonly=on,file={firmware_code}",
        "-drive", f"if=pflash,format=raw,file={files.vars}",
        *tpm,
        "-device", "qemu-xhci,id=usb",       # before the USB devices hung off it (Windows' CDs, input)
        *storage,
        *(scsi if cds else []), *cds,
        *disp,
        *aud, "-device", "ich9-intel-hda", "-device", "hda-output,audiodev=snd0",
        "-nic", f"user,{'id=net0,' if netcap else ''}model={nic}{',restrict=on' if isolated else ''},hostfwd=tcp:127.0.0.1:{port}-:22"
                + "".join(f",hostfwd=tcp:127.0.0.1:{h}-:{gp}" for h, gp in forwards)
                + (f",guestfwd=tcp:10.0.2.100:80-cmd:{progress_cmd.replace(',', ',,')}" if progress_cmd else ""),
        *(netwatch.boot_args("net0", netcap) if netcap else []),
        *(["-netdev", f"socket,id=lab,mcast={LAB_MCAST},localaddr=127.0.0.1",
           "-device", f"{nic},netdev=lab,mac={lab_mac}"] if lab_mac else []),
        *network_card(nic, network),
        "-device", "virtio-rng-pci", "-device", "usb-kbd", "-device", "usb-tablet",
        *ctl[0],
        "-pidfile", str(files.pid),
        *extra,
        *more,
        *ctl[1],
    ]


def host_display(kind: str) -> str:
    """The display kind this host's QEMU has: macOS has Cocoa (no GTK, SDL or EGL there).
    Elsewhere egl-headless only where QEMU has it (its OpenGL module: not on a minimal
    install such as a node in WSL2), else none: the screen still reaches VNC, without GL."""
    if hostos.MACOS:
        return {"gtk": "cocoa", "sdl": "cocoa", "egl-headless": "none"}.get(kind, kind)
    if kind == "egl-headless" and "egl-headless" not in (qemu_displays() or {"egl-headless"}):
        return "none"
    return kind


@functools.cache
def qemu_displays() -> frozenset[str] | None:
    """The display backends this host's QEMU has (-display help); None when it can't say."""
    try:
        out = subprocess.run(["qemu-system-x86_64", "-display", "help"], capture_output=True, text=True,
                             timeout=20).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    return parse_displays(out)


def parse_displays(text: str) -> frozenset[str] | None:
    lines = text.splitlines()
    if not lines or not lines[0].startswith("Available display backend types"):
        return None
    names = []
    for line in lines[1:]:
        if not line.strip():
            break
        names.append(line.strip())
    return frozenset(names)


def host_audio(kind: str) -> str:
    """The audio backend this host's QEMU has: CoreAudio on macOS."""
    if hostos.MACOS and kind in ("pipewire", "pa"):
        return "coreaudio"
    return kind


_QEMU_VERSION: str | None = None


def qemu_version() -> str:
    """The QEMU this machine runs ("11.1.0"), as recorded with a suspended VM's memory."""
    global _QEMU_VERSION
    if _QEMU_VERSION is None:
        try:
            out = subprocess.run(["qemu-system-x86_64", "--version"], capture_output=True, text=True, timeout=10).stdout
            m = re.search(r"version (\S+)", out)
            _QEMU_VERSION = m.group(1) if m else ""
        except (OSError, subprocess.SubprocessError):
            _QEMU_VERSION = ""
    return _QEMU_VERSION


def firmware_of(guest: Guest) -> str:
    """uefi (the default), uefi-secure or bios: the blueprint's, else what its image recorded
    (a disk image's, guessed from its partition table when it was taken)."""
    fw = guest["GUEST_FIRMWARE"]
    if fw:
        return fw
    try:
        return str(guest.image_meta().get("firmware") or "uefi")
    except (OSError, ValueError, AttributeError):
        return "uefi"


ESP_GUID = bytes.fromhex("28732ac11ff8d211ba4b00a0c93ec93b")    # C12A7328-F81F-11D2-BA4B-00A0C93EC93B


def guess_firmware(disk: Path) -> str:
    """How a disk image boots, from its partition table: GPT or an MBR with an EFI system
    partition, uefi; an MBR without one (or GPT with only a BIOS boot partition), bios."""
    with tempfile.TemporaryDirectory() as tmp:
        head = Path(tmp) / "head"
        r = subprocess.run([util.need_qemu_img(), "dd", "-O", "raw", "bs=512", "count=34", f"if={disk}", f"of={head}"],
                           capture_output=True, text=True)
        if r.returncode or not head.exists():
            return "uefi"
        data = head.read_bytes()
    if len(data) < 1024:
        return "uefi"
    mbr_types = [data[446 + 16 * i + 4] for i in range(4)] if data[510:512] == b"\x55\xaa" else []
    if 0xEF in mbr_types:
        return "uefi"
    if data[512:520] == b"EFI PART":
        return "uefi" if ESP_GUID in data[1024:] else "bios"
    return "bios" if mbr_types and any(mbr_types) else "uefi"


def prepare_disk_source(img: Path) -> Path:
    """A disk image ready for qemu-img: a compressed one (.xz, .gz, .zst, .bz2) expanded next to
    it, an .ova unpacked (its first disk). Returns the file to convert."""
    import tarfile
    if img.suffix in (".xz", ".gz", ".zst", ".bz2"):
        out = img.with_suffix("")
        if not out.exists():
            tool = {".xz": ["xz", "-dc"], ".gz": ["gzip", "-dc"], ".zst": ["zstd", "-dcq"], ".bz2": ["bzip2", "-dc"]}[img.suffix]
            if not util.have(tool[0]):
                ui.die(f"{img.name} is compressed with {tool[0]}, which isn't installed")
            ui.log(f"expanding {img.name}")
            part = out.with_name(out.name + ".part")
            with open(part, "wb") as f:
                if subprocess.run([*tool, str(img)], stdout=f).returncode:
                    part.unlink(missing_ok=True)
                    ui.die(f"couldn't expand {img.name}")
            part.rename(out)
        img = out
    if img.suffix == ".ova":
        dest = img.with_name(img.stem + "-ova")
        if not dest.is_dir():
            ui.log(f"unpacking {img.name}")
            dest.mkdir()
            with tarfile.open(img) as t:
                disks = [m for m in t.getmembers() if m.isfile() and m.name.lower().endswith((".vmdk", ".vhd", ".vdi", ".qcow2", ".img"))
                         and "/" not in m.name.strip("/") and ".." not in m.name]
                if not disks:
                    ui.die(f"{img.name} has no disk image in it")
                t.extract(disks[0], dest, filter="data")
        found = sorted(p for p in dest.iterdir() if p.is_file())
        if not found:
            ui.die(f"{img.name}: nothing unpacked")
        img = found[0]
    if img.suffix == ".iso" or _is_iso(img):
        ui.die(f"{img.name} is an installer ISO, not a disk image: a blueprint with [source] kind = \"iso\" "
               "installs it (by hand, then the bootstrap line)")
    return img


BLANK_BYTES = 64 * 1024 ** 2


def disk_is_blank(disk: Path) -> bool:
    """A disk nothing was installed on: less than 64 MiB written to it (a blank qcow2 is about
    200 KiB; the smallest installed systems are hundreds of MiB)."""
    r = subprocess.run([util.need_qemu_img(), "info", "-U", "--output=json", str(disk)], capture_output=True, text=True)
    try:
        return int(json.loads(r.stdout).get("actual-size", 0)) < BLANK_BYTES
    except (ValueError, TypeError):
        return False


def iso_firmware(f: Path) -> str:
    """The firmware an ISO boots with: uefi when its El Torito boot catalog has an EFI entry
    (platform 0xEF), else bios (only a BIOS entry, or no boot catalog found)."""
    try:
        with open(f, "rb") as fh:
            fh.seek(17 * 2048)                  # the boot record volume descriptor
            brvd = fh.read(2048)
            if brvd[0:6] != b"\0CD001" or not brvd[7:30].startswith(b"EL TORITO SPECIFICATION"):
                return "bios"
            fh.seek(int.from_bytes(brvd[0x47:0x4B], "little") * 2048)
            cat = fh.read(2048)
    except OSError:
        return "bios"
    if len(cat) < 64 or cat[0] != 1:            # not a validation entry
        return "bios"
    if cat[1] == 0xEF:                          # the validation entry names the first platform
        return "uefi"
    for off in range(64, len(cat), 32):         # after the default entry: section headers
        if cat[off] in (0x90, 0x91) and cat[off + 1] == 0xEF:
            return "uefi"
        if cat[off] == 0:
            break
    return "bios"


def _is_iso(f: Path) -> bool:
    try:
        with open(f, "rb") as fh:
            fh.seek(0x8001)
            return fh.read(5) == b"CD001"
    except OSError:
        return False


def vars_template(guest: Guest) -> str:
    """The firmware's blank variables for a new image: arm64's, Secure Boot's with Microsoft's
    keys for Windows, else OVMF's."""
    if guest.arch == "aarch64":
        f = util.first_file(util.AAVMF_VARS)
        if not f:
            ui.die("no arm64 UEFI variables template (AAVMF_VARS.fd; Homebrew's qemu has edk2-arm-vars.fd)")
        return f
    f = util.first_file(util.OVMF_SECURE_VARS if guest.windows else util.OVMF_VARS)
    if not f:
        ui.die("no OVMF variables file (the UEFI firmware's)")
    return f


def ovmf_code_for(guest: Guest, vars_file: Path | None = None) -> str:
    """The UEFI firmware. Its variables file (made with the image) fits only the build it was
    made by, 4 MB or 2 MB: with `vars_file`, a code file of that build, else the first found.
    An image made on Debian (4 MB) runs on Fedora, whose 2 MB build is OVMF_CODE.fd and whose
    4 MB one comes only as qcow2 (found by the lab of nodes)."""
    if guest.arch == "aarch64":
        f = util.first_file(util.AAVMF_CODE)
        if not f:
            ui.die("no arm64 UEFI firmware (AAVMF_CODE.fd, qemu-efi-aarch64; Homebrew's qemu has edk2-aarch64-code.fd)")
        return f
    secure = guest.windows
    cands = util.OVMF_SECURE_CODE if secure else util.OVMF_CODE
    if vars_file is not None and vars_file.exists() and vars_file.stat().st_size:   # empty: build unknown
        size = vars_file.stat().st_size
        four = size >= 256 * 1024            # 4 MB builds keep 528 KiB of variables, 2 MB ones 128 KiB
        cands = (util.OVMF_SECURE_CODE_4M if four else util.OVMF_SECURE_CODE_2M) if secure else \
            (util.OVMF_CODE_4M if four else util.OVMF_CODE_2M)
    f = util.first_file(cands)
    if not f:
        ui.die(("Secure Boot " if secure else "") + "OVMF firmware not found" +
               (f" for {vars_file.name} ({vars_file.stat().st_size // 1024} KiB of variables)" if vars_file
                and vars_file.exists() else ""))
    return f


# ---- starting QEMU --------------------------------------------------------------------

def start_swtpm(state_dir: Path, tpm_dir: Path) -> Path:
    """A software TPM 2.0 for a Windows guest; exits when QEMU disconnects. Returns its socket."""
    if not util.have("swtpm"):
        ui.die("swtpm not found (Windows 11 needs a TPM)")
    tpm_dir.mkdir(parents=True, exist_ok=True)
    sock = state_dir / "tpm.sock"
    pid = state_dir / "swtpm.pid"
    # One left over from a QEMU that never connected would hold the state's lock.
    if pid.exists():
        try:
            hostos.terminate(int(pid.read_text().strip()))
            time.sleep(0.5)
        except (OSError, ValueError):
            pass
    for f in (sock, pid):
        f.unlink(missing_ok=True)
    r = subprocess.run(["swtpm", "socket", "--tpm2", "--tpmstate", f"dir={tpm_dir}", "--ctrl",
                        f"type=unixio,path={util.short_sock(sock)}", "--log", f"file={state_dir / 'swtpm.log'}", "--pid",
                        f"file={pid}", "--terminate", "--daemon"])
    if r.returncode != 0:
        ui.die("swtpm did not start")
    for _ in range(50):
        if sock.exists():
            break
        time.sleep(0.1)
    return sock


def console_steps(serial: Path, t0: float, shown: int) -> int:
    """Copies the guest's progress lines ("WJTEST-PROVISION: <step>" on its serial console) into
    this command's output (a job's log in the UI), with the minutes since t0. Returns how
    many have been shown, to pass back in next time."""
    try:
        text = serial.read_text(errors="replace")
    except OSError:
        return shown
    steps = [ln.replace("\r", "").split(PROVISION_PREFIX, 1)[1].rstrip() for ln in text.splitlines()
             if PROVISION_PREFIX in ln]
    steps = [x for x in steps if x not in ("OK", "FAILED")]
    for x in steps[shown:]:
        ui.log(f"  [{int((time.time() - t0) / 60)} min] {x}")
    return max(shown, len(steps))


def ssh_env() -> dict[str, str]:
    """ssh's environment without the locale: ssh sends LANG/LC_* along, and a guest without
    the host's locale then warns about it in every command's output."""
    return {k: v for k, v in os.environ.items() if k != "LANG" and not k.startswith("LC_")}


@contextlib.contextmanager
def cancellable(image: Path, state: Path | None = None):
    """A build that may be cancelled (Ctrl+C; a job's Cancel): its VMs stopped (QEMU, a TPM: they
    run in their own session, a job's cancel doesn't reach them) and its unfinished image
    version removed, nothing left behind (setup_again's base is a hard link: removing it is
    harmless)."""
    try:
        yield
    except KeyboardInterrupt:
        stop_vms_of(image, state)
        if image.is_dir() and not (image.parent / "current").resolve() == image.resolve():
            shutil.rmtree(image, ignore_errors=True)
            with contextlib.suppress(OSError):
                image.parent.rmdir()                # the machine's first try: nothing left of it
        if state:
            shutil.rmtree(state, ignore_errors=True)
        ui.die(f"cancelled: the unfinished {image.name} is removed")


def stop_vms_of(image: Path, state: Path | None) -> None:
    """The QEMU and swtpm processes of a build (their pid files), stopped: only a process that
    is QEMU or swtpm using a file of that build (a stale pid file's number may be reused)."""
    for d in [x for x in (state, image) if x]:
        for pid_file in (*d.glob("pid"), *d.glob("swtpm.pid"), *d.glob("*/pid"), *d.glob("*/swtpm.pid")):
            with contextlib.suppress(OSError, ValueError):
                pid = int(pid_file.read_text().strip())
                cmd = hostos.proc_cmdline(pid)
                exe = Path(cmd[0]).name if cmd else ""
                if (exe.startswith("qemu-system") or exe in ("swtpm", "wjtest-vz")) and any(str(d) in a for a in cmd):
                    hostos.terminate(pid, force=True)


def spawn(cmd: list[str], log: Path) -> subprocess.Popen:
    """QEMU in the background, outliving wjtest."""
    with open(log, "wb") as f:
        return hostos.popen_detached(cmd, daemon=True, stdout=f, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)


# ---- the VM ---------------------------------------------------------------------------


def ended_lease(layout: config.Layout, ref: str) -> dict | None:
    """The lease of this ref that has ended, as wjtestd keeps it (when, and why: idle, its
    run ended, the VM stopped by itself); None when there's none, or wjtestd doesn't answer."""
    try:
        from ..client import Client
        rows = Client(layout).request("GET", "/leases?all=1", timeout=5)
    except Exception:  # noqa: BLE001 - only a better message: none without wjtestd
        return None
    ended = [x for x in rows if x.get("ref") == ref and x.get("state") == "released"]
    return max(ended, key=lambda x: x.get("released") or 0) if ended else None


class VM:
    def __new__(cls, guest: Guest | None = None, *args, **kwargs):
        # A macOS machine is Virtualization.framework's (providers/vz.py), with this interface.
        # A physical machine (kind = "ssh") is a real computer over SSH (providers/physical.py).
        if cls is VM and guest is not None and guest.physical:
            from .physical import PhysicalVM
            return super().__new__(PhysicalVM)
        if cls is VM and guest is not None and guest.os == "macos":
            from .vz import MacVM
            return super().__new__(MacVM)
        return super().__new__(cls)

    physical = False                 # providers/physical.py's are

    def __init__(self, guest: Guest, layout: config.Layout):
        self.g = guest
        self.layout = layout

    def track(self, *paths: str) -> None:
        """Files copied into the guest: a physical machine removes them when its lease ends."""

    # -- state --
    def running(self) -> bool:
        return util.pid_alive(self.g.pid_file)

    def need_running(self) -> None:
        if not self.running():
            why = stop_note(self.g.instance_meta())
            lease = None if why else ended_lease(self.layout, self.g.ref)
            if lease:
                # A lease's VM goes with its lease: a new lease, not this one started again.
                ui.die(f"{self.g.ref} is gone: its lease {lease['id']} "
                       f"{stop_note({'last_stop': {'at': lease.get('released'), 'reason': lease.get('reason')}}, verb='ended')} "
                       f"(wjtest lease {self.g.name} for a new one)")
            ui.die(f"{self.g.ref} is not running{f' ({why})' if why else ''} (wjtest vm up {self.g.ref})")

    # -- SSH --
    def key_opts(self) -> list[str]:
        """This computer's guest keys, the one its image trusts first (one copied here from
        another computer brings its own: util.guest_keys)."""
        return util.key_opts(util.guest_keys(self.layout), self.g.image_meta().get("guest_key", ""))

    def ssh_opts(self) -> list[str]:
        return [*self.key_opts(), "-p", str(self.g.port()), "-o", "StrictHostKeyChecking=no", "-o",
                "UserKnownHostsFile=/dev/null", "-o", "LogLevel=ERROR", "-o", "ConnectTimeout=5", "-o",
                "BatchMode=yes"]

    def argv(self, command: str | None = None, tty: str = "", extra: tuple[str, ...] = ()) -> list[str]:
        """The command line that runs `command` in the guest (none: its login shell); tty is
        ssh's -t or -tt. A local physical machine runs it here instead (providers/physical.py)."""
        return ["ssh", *self.ssh_opts(), *([tty] if tty else []), *extra, "tester@127.0.0.1",
                *([command] if command is not None else [])]

    def ssh(self, command: str, *, capture: bool = False, check: bool = False, quiet: bool = False,
            stdout=None) -> subprocess.CompletedProcess:
        """Runs a command in the guest as tester (sh on Linux, cmd/PowerShell on Windows)."""
        args = self.argv(command)
        kw: dict = {"env": ssh_env()}
        if capture:
            # A guest's text may be in another encoding (a Windows console's code page): odd
            # characters, not a failure.
            kw.update(capture_output=True, text=True, errors="replace")
        elif quiet:
            kw.update(stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        elif stdout is not None:
            kw.update(stdout=stdout)
        return subprocess.run(args, check=check, **kw)

    def ssh_ok(self, command: str) -> bool:
        return self.ssh(command, quiet=True).returncode == 0

    def ssh_out(self, command: str) -> str:
        return self.ssh(command, capture=True).stdout.strip()

    def rsync(self, *args: str) -> bool:
        e = "ssh " + shlex.join(self.ssh_opts())
        return subprocess.run(["rsync", "-e", e, *args], env=ssh_env()).returncode == 0

    def scp_opts(self) -> list[str]:
        return [*self.key_opts(), "-P", str(self.g.port()), "-o", "StrictHostKeyChecking=no", "-o",
                "UserKnownHostsFile=/dev/null", "-o", "LogLevel=ERROR", "-o", "BatchMode=yes"]

    def scp(self, *args: str) -> bool:
        return subprocess.run(["scp", "-q", *self.scp_opts(), *args], env=ssh_env()).returncode == 0

    def wait_ssh(self, seconds: int, what: str = "booting") -> bool:
        """Until the guest answers on SSH (it has booted), at most `seconds`. Never silent: the
        UI's progress line counts the wait, and every 15 s the terminal says it's still on it."""
        from .. import progress
        t0 = time.time()
        said = 0
        while (t := time.time() - t0) < seconds:
            if self.ssh_ok("exit"):  # 'exit' works in sh, cmd and PowerShell
                progress.report(None, f"{what}: up after {t:.0f} s", force=True)
                return True
            if not self.running():
                return False
            progress.report(None, f"{what}: waiting for SSH ({t:.0f} s)")
            if t - said >= 15:
                said = t
                ui.log(f"  {self.g.ref} is still booting: no SSH yet after {t:.0f} s "
                       f"(at most {seconds // 60} min; console: {self.g.console_log})")
            time.sleep(3)
        return False

    # -- create --
    def create(self, update: bool = False) -> None:
        """Provisions the guest's image. update: a new version next to the current one, which
        new instances use once it succeeds; existing instances keep theirs until reset
       . Images carry no project files."""
        from ..catalog import engines
        engines.refuse_off(engines.of_guest(self.g))
        g = self.g
        if self.running() and not update:
            ui.die(f"{g.name} is running; wjtest vm down {g.name} first")
        if g.image() and not update:
            ui.die(f"{g.name} exists ({g.image()}); wjtest vm update {g.name} provisions a new version")
        if update and not g.image():
            ui.die(f"{g.name} has no image to update: wjtest vm create {g.name}")
        # An update installs from the newest source there is: a download already here is
        # fetched again when the server has a newer one (source_file).
        self.refresh_source = update
        install = g["GUEST_INSTALL"] or "cloud-image"
        if install == "bootstrap":
            self._create_by_hand()
            return
        if install == "plain":
            self._create_plain()
            return
        if g.windows:
            from . import windows
            windows.create(self)
            return
        self._create_linux()

    # -- the machine's source: a cloud image, a disk image, an ISO --
    def source_file(self) -> tuple[Path, str]:
        """The source on this node, downloaded into downloads/ when it's a URL, checked against
        its pin: (the file, where it came from)."""
        g = self.g
        self.layout.downloads.mkdir(parents=True, exist_ok=True)
        if g["GUEST_IMAGE_FILE"]:
            # A file on the node (a blueprint's [source] file): used where it is, never changed.
            img = Path(g["GUEST_IMAGE_FILE"])
            url = f"file://{img}"
            if not img.is_file():
                ui.die(f"{g.name}: its source {img} isn't there")
        else:
            url = g["GUEST_ISO_URL"] if g["GUEST_SOURCE_KIND"] == "iso" else self.image_url()
            if not url:
                ui.die(f"{g.name}: its blueprint names no source")
            img = self.layout.downloads / Path(url.split("?", 1)[0]).name
            if img.exists() and url.startswith(("http://", "https://")):
                self._refresh_source(img, url)
        if not img.exists():
            ui.log(f"downloading {url}")
            part = img.with_name(img.name + ".part")
            if not util.curl(url, part):
                ui.die("download failed")
            part.rename(img)
        self.check_source(img, url)
        return img, url

    def _refresh_source(self, img: Path, url: str) -> None:
        """The download already in downloads/, fetched again when it's out of date: an update
        (refresh_source) whose server has a newer file, or any build whose distribution's
        checksum list no longer names it (it has published another). A blueprint that pins its
        checksum names one file: never fetched again. The new file is checked before it replaces
        the one there is, so a bad download leaves that one."""
        g = self.g
        if g["GUEST_IMAGE_SHA256"]:
            if getattr(self, "refresh_source", False):
                ui.log(f"{img.name}: the blueprint pins its checksum, so the one in downloads is the one")
            return
        sums_url = g["GUEST_IMAGE_SHA256_URL"]
        want = ""
        if sums_url:
            with contextlib.suppress(Exception):         # offline: check_source says so later
                want = sums_lookup(fetch_text(sums_url), img.name) or ""
        why = ""
        if want and disktree.sha256_file(img) != want:
            why = f"{sums_url} names another file now"
        elif getattr(self, "refresh_source", False):
            newer = util.remote_newer(url, img)
            if newer is None:
                ui.warn(f"{img.name}: couldn't ask the server for a newer one; using the one in downloads")
            elif not newer:
                ui.log(f"{img.name}: the one in downloads is the newest")
            else:
                why = f"the server has a newer one ({newer})"
        if not why:
            return
        ui.log(f"{img.name}: {why}, downloading it again")
        part = img.with_name(img.name + ".part")
        if not util.curl(url, part):
            ui.die("download failed")
        if want and disktree.sha256_file(part) != want:
            part.unlink(missing_ok=True)
            ui.warn(f"{img.name}: the new download doesn't match {sums_url}; keeping the one in downloads")
            return
        part.replace(img)

    def _disk_from(self, img: Path, image: Path) -> str:
        """image/base.qcow2 from a disk image (converted, grown to the machine's size, never
        shrunk); its firmware (the blueprint's, else guessed). Returns the firmware."""
        g = self.g
        src = prepare_disk_source(img)
        qi = util.need_qemu_img()
        ui.log(f"base disk from {src.name}")
        subprocess.run([qi, "convert", "-O", "qcow2", str(src), str(image / "base.qcow2")], check=True)
        want = g["GUEST_DISK"]
        if want:
            info = json.loads(subprocess.run([qi, "info", "--output=json", str(image / "base.qcow2")], capture_output=True,
                                             text=True, check=True).stdout)
            if util.size_bytes(want) > int(info.get("virtual-size", 0)):
                subprocess.run([qi, "resize", "-q", str(image / "base.qcow2"), want], check=True)
        return g["GUEST_FIRMWARE"] or guess_firmware(image / "base.qcow2")

    def _vars_for(self, image: Path) -> None:
        shutil.copy(vars_template(self.g), image / "OVMF_VARS.base.fd")

    def _create_plain(self) -> None:
        """A disk image as it is (access none): the base, nothing of wjtest's in it, its screen
        only (a plain machine: no SSH, no checks)."""
        g = self.g
        img, url = self.source_file()
        if g["GUEST_SOURCE_KIND"] == "iso":
            self._create_live(img, url)
            return
        image = self.new_image_dir()
        fw = self._disk_from(img, image)
        self._vars_for(image)
        meta = self.image_meta(layout="flat", plain=True, firmware=fw, base_hash=self.base_hash(),
                               sources=[disktree.record_source(img, url, "disk image")], **self._bp_record())
        self.finish_image(image, meta)
        ui.log(f"{g.name}: a plain machine from {img.name} ({fw}): its screen only, nothing of wjtest's in it")

    def _create_live(self, iso: Path, url: str) -> None:
        """An ISO as it is (access none): a blank disk with the ISO attached to its VMs (a live
        machine). The OS is installed, or not, in a VM of it, saved as layers along the way; its
        menu's Install wjtest tools adds SSH access and wjtest's setup whenever wanted."""
        g = self.g
        if not (iso.suffix.lower() == ".iso" or _is_iso(iso)):
            ui.die(f"{iso.name} is not an ISO")
        image = self.new_image_dir()
        fw = g["GUEST_FIRMWARE"] or iso_firmware(iso)
        subprocess.run([util.need_qemu_img(), "create", "-q", "-f", "qcow2", str(image / "base.qcow2"),
                        g["GUEST_DISK"] or "32G"], check=True)
        self._vars_for(image)
        meta = self.image_meta(layout="flat", plain=True, firmware=fw, installed="as it is", cdrom=str(iso.resolve()),
                               sources=[disktree.record_source(iso, url, "installer ISO")], **self._bp_record())
        self.finish_image(image, meta)
        ui.log(f"{g.name}: a blank {g['GUEST_DISK'] or '32G'} disk booting {iso.name} ({fw}, {'legacy' if hardware_of(g) == 'compatible' else hardware_of(g)} hardware): "
               "start a VM of it and install it in its screen")

    def _bp_record(self) -> dict:
        bp = self.blueprint()
        return {"blueprint": bp.name, "blueprint_version": bp.version, "blueprint_hash": bp.content_hash()} if bp else {}

    def install_state_dir(self) -> Path:
        return self.layout.state / f"install-{self.g.name}"

    def _create_by_hand(self) -> None:
        """Installed by hand: the ISO (or a disk image) boots with
        its screen in the browser; the person installs, then runs one line in it (the bootstrap:
        the tester user, wjtest's key, an SSH server; it reports what the system is and powers
        off). The disk becomes the base; wjtest's setup layer goes on it when wjtest knows the
        package family, else the machine stays plain."""
        img, url = self.source_file()
        image = self.new_image_dir()
        with cancellable(image, self.install_state_dir()):
            self._build_by_hand(image, img, url)

    def _build_by_hand(self, image: Path, img: Path, url: str) -> None:
        g = self.g
        if g["GUEST_SOURCE_KIND"] == "iso":
            if _is_iso(img) is False and img.suffix != ".iso":
                ui.die(f"{img.name} is not an ISO")
            iso, fw = img, g["GUEST_FIRMWARE"] or ("uefi-secure" if g.windows else "uefi")
            subprocess.run([util.need_qemu_img(), "create", "-q", "-f", "qcow2", str(image / "base.qcow2"),
                            g["GUEST_DISK"] or "32G"], check=True)
        else:
            iso, fw = None, self._disk_from(img, image)
        self._vars_for(image)
        self._run_install(image, iso, fw, img.name, [disktree.record_source(img, url, "installer ISO" if iso else "disk image")],
                          fresh=g["GUEST_SOURCE_KIND"] == "iso")

    def _run_install(self, image: Path, iso: Path | None, fw: str, source: str, sources: list, *, fresh: bool) -> None:
        """The install VM on image/base.qcow2 (the ISO as a CD when there's one), its screen in
        the browser, until it powers off: after the bootstrap (wjtest let in: finish_by_hand), or
        after "Finish as it is" (a plain machine, the ISO kept attached if asked), else nothing
        is kept. fresh: an install onto a blank disk (a disk still blank after the bootstrap is
        refused: the installer's live system)."""
        g = self.g
        (image / "image.json").write_text(json.dumps({"guest": g.name, "firmware": fw, "installing": True}) + "\n")
        stage = self.install_state_dir()
        shutil.rmtree(stage, ignore_errors=True)
        stage.mkdir(parents=True)
        from ..catalog import guesttools
        for f, win in (("bootstrap.sh", False), ("bootstrap.ps1", True)):
            util.write_lf(stage / f, guesttools.script(self.layout, win))
        extra_cd = None
        if g["GUEST_VIRTIO_URL"]:
            from . import windows
            extra_cd = windows.download(self.layout, g["GUEST_VIRTIO_URL"])
        if config.env("INSTALL_CD"):      # one more CD (drivers, an answer for the installer)
            extra_cd = Path(config.env("INSTALL_CD")).resolve()
        files = Files(disk=image / "base.qcow2", vars=image / "OVMF_VARS.base.fd", qmp=stage / "qmp.sock",
                      pid=stage / "pid", serial=image / "install-console.log", install_iso=iso, virtio_iso=extra_cd)
        if g.windows:
            files.tpm_sock = start_swtpm(stage, image / "tpm.base")
        vnc = stage / "vnc.sock"
        serve = f"{sys.executable} {RECIPES / 'bootstrap' / 'serve.py'} {stage}"
        g_fw = Guest(g.name, {**g.conf, "GUEST_FIRMWARE": fw}, self.layout) if fw != g["GUEST_FIRMWARE"] else g
        cmd = build_command(g_fw, "install", files, port=util.free_port(2300), ovmf_code=ovmf_code_for(g_fw, files.vars),
                            name=f"wjtest-{g.name}-install", vnc=vnc, cpus=config.env("VM_CPUS"),
                            memory=config.env("VM_MEMORY"), progress_cmd=serve)
        proc = spawn(cmd, image / "install-qemu.log")
        (stage / "install.json").write_text(json.dumps({"image": str(image), "started": time.time(), "pid": proc.pid,
                                                        "source": source, "kind": "iso" if iso else "disk",
                                                        "iso": str(iso) if iso else ""}) + "\n")
        ui.log(f"{g.name}: installing from {source}: its screen is on the VMs page (Install screen)")
        ui.log("  install it, then in it, as root:  curl -fsSL http://10.0.2.100/bootstrap | sudo sh")
        ui.log("  (Windows, elevated PowerShell:  irm http://10.0.2.100/bootstrap.ps1 | iex)")
        t0, said = time.time(), False
        while proc.poll() is None:
            if time.time() - t0 > 24 * 3600:
                proc.kill()
                ui.die("the install has waited 24 hours: stopped")
            if not said and (stage / "report.json").exists():
                said = True
                ui.log("the bootstrap reported: waiting for the machine to power off")
            time.sleep(2)
        report, finish = {}, None
        with contextlib.suppress(OSError, ValueError):
            report = json.loads((stage / "report.json").read_text())
        with contextlib.suppress(OSError, ValueError):
            finish = json.loads((stage / "finish.json").read_text())
        if not report and finish is not None:
            # "Finish as it is": the disk as the machine, nothing of wjtest's in it (a plain
            # machine: its screen only); the ISO attached to its VMs when asked (a live machine).
            keep = bool(finish.get("keep_iso")) and iso is not None
            blank = disk_is_blank(image / "base.qcow2")
            meta = self.image_meta(layout="flat", plain=True, firmware=fw, installed="as it is", sources=sources,
                                   **({"cdrom": str(iso)} if keep else {}), **self._bp_record())
            self.finish_image(image, meta)
            shutil.rmtree(stage, ignore_errors=True)
            ui.log(f"{g.name}: finished as it is: a plain machine"
                   + (", booting its ISO (a live machine)" if keep else "")
                   + (" (its disk is blank: without the ISO its VMs boot nothing)" if blank and not keep else ""))
            ui.log("  wjtest tools (SSH access, its setup) can be installed later: the machine's menu, Install wjtest tools")
            return
        if not report:
            # Stopped (Stop install, Cancel, the VM turned off) before wjtest was let in: nothing
            # of it is worth keeping; the next try starts afresh.
            shutil.rmtree(image, ignore_errors=True)
            shutil.rmtree(stage, ignore_errors=True)
            with contextlib.suppress(OSError):
                image.parent.rmdir()
            ui.die("the install stopped before the bootstrap ran: nothing kept (Add and build starts it again)")
        if fresh and disk_is_blank(image / "base.qcow2"):
            # The bootstrap ran, but nothing was installed on the disk: the installer's live
            # system (WJTEST_FORCE). Not a machine: nothing kept.
            shutil.rmtree(image, ignore_errors=True)
            shutil.rmtree(stage, ignore_errors=True)
            with contextlib.suppress(OSError):
                image.parent.rmdir()
            ui.die("the disk is empty: the bootstrap ran, but nothing was installed on the disk (was it run on the "
                   "installer's live system?). Nothing kept: Add and build again, install onto the disk, reboot into "
                   "it, then run the line there")
        ui.log(f"installed: {report.get('name') or report.get('id') or 'a system'} ({report.get('package_manager') or report.get('family')})")
        meta = self.image_meta(layout="flat", firmware=fw, installed="by hand", report=report, sources=sources,
                               **self._bp_record())
        shutil.rmtree(stage, ignore_errors=True)
        self.finish_by_hand(image, meta, report)

    def bootstrap_again(self) -> None:
        """`vm bootstrap <machine>` (Install wjtest tools): a plain machine's disk, copied into a new
        version, in the install VM again (its ISO too, when it boots one): run the bootstrap line
        in it, and it becomes a machine wjtest is in (SSH; its setup when it knows the package
        manager). The plain version stays until nothing uses it."""
        g = self.g
        cur = g.image()
        if not cur or not g.image_meta(cur).get("plain"):
            ui.die(f"{g.name} isn't a plain machine (wjtest is in it already, or it isn't built)")
        old = g.image_meta(cur)
        image = self.new_image_dir()
        with cancellable(image, self.install_state_dir()):
            ui.log(f"{g.name}: copying {cur.name}'s disk into {image.name}")
            hostos.clone_file(cur / "base.qcow2", image / "base.qcow2")
            shutil.copy(cur / "OVMF_VARS.base.fd", image / "OVMF_VARS.base.fd")
            if (cur / "tpm.base").is_dir():
                shutil.copytree(cur / "tpm.base", image / "tpm.base", symlinks=True)
            iso = Path(old["cdrom"]) if old.get("cdrom") and Path(old["cdrom"]).is_file() else None
            self._run_install(image, iso, old.get("firmware") or firmware_of(g), f"{cur.name}'s disk", old.get("sources", []),
                              fresh=False)

    def finish_by_hand(self, image: Path, meta: dict, report: dict) -> None:
        """After the bootstrap: what it reported goes into the machine's blueprint (its family,
        its desktop: display manager and sessions), then wjtest's setup layer when it knows the
        family (apt, dnf, or the blueprint's own commands); a plain machine otherwise."""
        from ..catalog import blueprints, guests, machines
        g = self.g
        bp = self.blueprint()
        fam = report.get("family") or ""
        desk = ""
        if bp and not bp.builtin and report.get("os") == "linux":
            own = blueprints._read(bp.dir / "blueprint.toml")
            sysm = own.setdefault("system", {})
            if fam in blueprints.VM_FAMILIES and not sysm.get("family"):
                sysm["family"] = fam
            elif not sysm.get("family"):
                sysm["family"] = "other"
            x11 = (report.get("x11_sessions") or "").split()
            wl = (report.get("wayland_sessions") or "").split()
            have = bp.manifest.get("desktops") or {}
            if report.get("dm") and (x11 or wl) and not have:
                desk = re.sub(r"[^a-z0-9-]", "-", (wl or x11)[0].lower()).strip("-")[:31] or "desktop"
                own["desktops"] = {desk: {"description": f"as installed ({report['dm']})", "packages": [],
                                          "dm": report["dm"], "x11": x11[0] if x11 else "", "wayland": wl[0] if wl else "",
                                          "default": "wayland" if wl else "x11"}}
            elif report.get("dm") and have and g["GUEST_DESKTOP_NAME"] in ("", "console"):
                # Another machine from it (an earlier install reported its desktop): the one with
                # this display manager, else the first.
                desk = next((n for n, x in have.items() if x.get("dm") == report["dm"]), next(iter(have)))
            blueprints.save(bp.name, own)
            if desk:
                defn = machines.user_dir() / f"{g.name}.toml"
                if defn.exists():
                    text = re.sub(r'(?m)^desktop = ".*"\n?', "", defn.read_text())
                    defn.write_text(text.rstrip("\n") + f'\ndesktop = "{desk}"\n')
        g2 = guests.load(g.name, self.layout)
        vm2 = VM(g2, self.layout)
        knows = report.get("os") == "linux" and (g2["GUEST_FAMILY"] in blueprints.VM_FAMILIES or bool(g2["GUEST_PKG_INSTALL"]))
        if not knows:
            meta.update(plain=True)
            self.finish_image(image, meta)
            why = "Windows by hand: no setup layer for it yet" if report.get("os") == "windows" else \
                f"wjtest doesn't know {report.get('package_manager') or 'its package manager'} (its blueprint's [system] install would)"
            ui.log(f"{g.name}: installed, a plain machine with SSH ({why})")
            return
        meta.update(layout="layered", base_hash=vm2.base_hash())
        (image / "image.json").write_text(json.dumps(meta, indent=2) + "\n")
        vm2.setup_layer(image)
        self.finish_image(image, meta)
        ui.log(f"{g.name}: installed by hand, wjtest's setup on it")

    def new_image_dir(self) -> Path:
        version = dt.date.today().strftime("%Y%m%d")
        d = self.g.images_dir / version
        n = 1
        while d.exists():
            n += 1
            d = self.g.images_dir / f"{version}.{n}"
        d.mkdir(parents=True)
        return d

    def finish_image(self, image: Path, meta: dict) -> None:
        (image / "image.json").write_text(json.dumps(meta, indent=2) + "\n")
        link = self.g.current_link
        if link.is_symlink() or link.exists():
            link.unlink()
        link.symlink_to(image.name)

    def provision_files(self, image: Path, seed: Path) -> tuple[Files, Path]:
        state = self.layout.state / f"provision-{self.g.name}"
        state.mkdir(parents=True, exist_ok=True)
        files = Files(disk=image / "base.qcow2", vars=image / "OVMF_VARS.base.fd", qmp=state / "qmp.sock",
                      pid=state / "pid", serial=image / "provision-console.log", seed=seed)
        return files, state

    def image_url(self) -> str:
        g = self.g
        if g["GUEST_IMAGE_URL"]:
            return g["GUEST_IMAGE_URL"]
        import re
        import urllib.request
        with urllib.request.urlopen(g["GUEST_IMAGE_INDEX"]) as r:
            listing = r.read().decode(errors="replace")
        found = sorted(set(re.findall(g["GUEST_IMAGE_PATTERN"], listing)),
                       key=lambda s: [int(x) if x.isdigit() else x for x in re.split(r"(\d+)", s)])
        if not found:
            ui.die(f"no image matching {g['GUEST_IMAGE_PATTERN']} at {g['GUEST_IMAGE_INDEX']}")
        return g["GUEST_IMAGE_INDEX"] + found[-1]

    def user_data(self, preview: bool = False) -> str:
        """cloud-init for the base layer: the tester user with wjtest's SSH key, and base.sh
        (repositories, the desktop). wjtest's setup comes over SSH afterwards (setup_layer).
        preview: what the blueprint needs shown by name, not by value."""
        g = self.g
        pub = Path(str(util.guest_key(self.layout)) + ".pub").read_text().strip()
        sudo_group = g["GUEST_ADMIN_GROUP"] or ("sudo" if g["GUEST_FAMILY"] == "apt" else "wheel")
        serial = "/dev/ttyAMA0" if g.arch == "aarch64" else "/dev/ttyS0"   # the serial console the host reads

        def b64(data: bytes) -> str:
            return base64.b64encode(data).decode()
        bp = self.blueprint()
        base_sh = self.base_script(bp)
        staged = self.blueprint_files(bp, preview=preview)
        if bp and "user-data.yaml" in bp.files:
            # The blueprint's own: wjtest's values substituted where it asks for them.
            text = bp.files["user-data.yaml"].read_text()
            for k, v in (("@HOSTNAME@", g.name), ("@SSH_KEY@", pub), ("@SUDO_GROUP@", sudo_group),
                         ("@GUEST_ENV_B64@", b64(self.guest_env().encode())), ("@BASE_SH_B64@", b64(base_sh))):
                text = text.replace(k, v)
            return text
        extra = "".join(f"  - {{path: {path}, permissions: '{mode}', encoding: b64, content: {b64(data)}}}\n"
                        for path, mode, data in staged)
        return f"""#cloud-config
hostname: {g.name}
users:
  - name: tester
    gecos: Tester
    groups: [{sudo_group}, audio, video]
    shell: /bin/bash
    sudo: "ALL=(ALL) NOPASSWD:ALL"
    lock_passwd: false
    plain_text_passwd: tester
    ssh_authorized_keys: ["{pub}"]
ssh_pwauth: false
write_files:
  - {{path: /usr/local/share/wjtest/guest.env, encoding: b64, content: {b64(self.guest_env().encode())}}}
  - {{path: /usr/local/sbin/wjtest-base, permissions: '0755', encoding: b64, content: {b64(base_sh)}}}
{extra}runcmd:
  - [sh, -c, "/usr/local/sbin/wjtest-base || {{ echo 'WJTEST-PROVISION: FAILED'; tail -40 /var/log/wjtest-base.log; }} >{serial} 2>&1"]
power_state:
  mode: poweroff
  timeout: 300
  condition: true
"""

    def blueprint_files(self, bp=None, preview: bool = False) -> list[tuple[str, str, bytes]]:
        """(path in the guest, mode, contents) of what the base build gets from the blueprint:
        its hooks, the chosen desktop's script, its files/, what it is told, what it needs
        (needs.env, 0600, removed by the base's clean-up), and the stamp."""
        from ..catalog import blueprints
        bp = bp if bp is not None else self.blueprint()
        root = "/usr/local/share/wjtest-blueprint"
        out = [(f"{root}/blueprint.env", "0644", self.blueprint_env(bp).encode())]
        if not bp:
            return out
        if bp.needs:
            vals = ({k: f"<{k}: from {blueprints.secrets_path().name}>" for k in bp.needs} if preview
                    else blueprints.secrets(bp))
            out.append((f"{root}/needs.env", "0600", blueprints.needs_env(vals).encode()))
        for rel in ("hooks/before-desktop.sh", "hooks/after-base.sh"):
            if rel in bp.files:
                out.append((f"{root}/{rel}", "0755", bp.files[rel].read_bytes()))
        dsk = (bp.manifest.get("desktops") or {}).get(self.g["GUEST_DESKTOP_NAME"]) or {}
        if dsk.get("script") in bp.files:
            out.append((f"{root}/desktop.sh", "0755", bp.files[dsk["script"]].read_bytes()))
        for rel, p in bp.files.items():
            if rel.startswith("files/"):
                out.append((f"{root}/{rel}", "0644", p.read_bytes()))
        stamp = json.dumps({"blueprint": bp.name, "version": bp.version, "hash": bp.content_hash(),
                            "chain": bp.chain, "desktop": self.g["GUEST_DESKTOP_NAME"]}, indent=1)
        out.append(("/etc/wjtest-blueprint", "0644", (stamp + "\n").encode()))
        return out

    def guest_env(self) -> str:
        """The machine's settings for the scripts inside it (/usr/local/share/wjtest/guest.env)."""
        g = self.g

        def q(v: str) -> str:
            return "'" + v.replace("'", "'\\''") + "'"
        keys = ("GUEST_FAMILY", "GUEST_DM", "GUEST_DESKTOP", "GUEST_SESSION_X11", "GUEST_SESSION_WAYLAND",
                "GUEST_SESSION_DEFAULT", "GUEST_REPOS")
        # A blueprint's own package commands: only when it has them, so
        # the machines of apt and dnf blueprints keep their setup's recipe.
        extra = [k for k in PKG_ENV if g[k]]
        return f"GUEST={g.name}\n" + "".join(f"{k}={q(g[k])}\n" for k in (*keys, *extra))

    # The base layer is a clean install (the distribution's image, its desktop, the user wjtest
    # comes in as); everything of wjtest's is in the setup layer above it, which can be built
    # again on the same base.
    def setup_files(self) -> dict[str, Path]:
        return {"linux.sh": RECIPES / "setup/linux.sh", "clipboard.sh": RECIPES / "bootstrap/clipboard.sh",
                "wjtest-session": RECIPES / "setup/wjtest-session",
                "wjtest-set-session": RECIPES / "setup/wjtest-set-session",
                "wjtest-gnome-extensions": RECIPES / "setup/wjtest-gnome-extensions",
                "wjtest-session.desktop": RECIPES / "setup/wjtest-session.desktop"}

    def setup_files_windows(self) -> dict[str, Path]:
        return {"windows.ps1": RECIPES / "setup/windows.ps1",
                **{n: RECIPES / "windows" / n for n in ("wjtest-session.ps1", "wjtest-desktop.ps1", "wjtest-hidden.vbs")}}

    def setup_hash(self) -> str:
        """The setup layer's recipe: its files, wjtest's GNOME extension, the machine's settings.
        A setup layer built from another is out of date."""
        from ..catalog import passwords
        if self.g.windows:
            return util.hash_files(list(self.setup_files_windows().values()), extra=f"GUEST={self.g.name}\n" + passwords.stamp(self.g.name))
        ext = RECIPES / "gnome"
        bp = self.blueprint()
        # The blueprint's after-setup hook: only when it has one, so a
        # setup without one keeps its hash.
        hook = [bp.files["hooks/after-setup.sh"]] if bp and "hooks/after-setup.sh" in bp.files else []
        return util.hash_files([*self.setup_files().values(), *sorted(p for p in ext.rglob("*") if p.is_file()), *hook],
                               extra=self.guest_env() + passwords.stamp(self.g.name))

    # -- the blueprint --
    def blueprint(self):
        """The blueprint the machine is made from (its definition's `from`), resolved; None for
        a machine defined in full by hand."""
        from ..catalog import blueprints
        name = self.g["GUEST_CATALOG"]
        return blueprints.load(name) if name and blueprints.find(name) else None

    def base_script(self, bp=None) -> bytes:
        """The base build's script: the blueprint's own base.sh, else wjtest's."""
        bp = bp if bp is not None else self.blueprint()
        if bp and "base.sh" in bp.files:
            return bp.files["base.sh"].read_bytes()
        return (RECIPES / "cloud-init/base.sh").read_bytes()

    def blueprint_env(self, bp=None) -> str:
        """What the base's hooks are told (/usr/local/share/wjtest-blueprint/blueprint.env): the
        blueprint, the desktop chosen, the base's own packages. Apart from guest.env, so it
        doesn't count in the setup layer's recipe."""
        bp = bp if bp is not None else self.blueprint()
        g = self.g

        def q(v: str) -> str:
            return "'" + str(v).replace("'", "'\\''") + "'"
        vals = {"GUEST_DESKTOP_NAME": g["GUEST_DESKTOP_NAME"], "GUEST_BASE_PACKAGES": g["GUEST_BASE_PACKAGES"],
                "BLUEPRINT_NAME": bp.name if bp else "", "BLUEPRINT_VERSION": bp.version if bp else "",
                "BLUEPRINT_HASH": bp.content_hash()[:16] if bp else ""}
        return "".join(f"{k}={q(v)}\n" for k, v in vals.items())

    def base_hash(self) -> str:
        """The base layer's recipe: its script, the machine's settings (desktop, repositories),
        and the blueprint it is made from (every value and file of it)."""
        bp = self.blueprint()
        import hashlib
        if self.g.windows:
            # Windows' base: its unattended install's files and the blueprint.
            from . import windows
            h = hashlib.sha256(b"windows\0")
            for n in ("autounattend.xml", "provision.ps1"):
                h.update(n.encode() + b"\0" + windows.install_file(self, n).read_bytes())
            if bp:
                h.update(b"\0" + bp.content_hash().encode())
            return h.hexdigest()
        h = hashlib.sha256(self.base_script(bp))
        h.update(self.guest_env().encode() + b"\0" + self.blueprint_env(bp).encode())
        if bp:
            h.update(b"\0" + bp.content_hash().encode())
        return h.hexdigest()

    def check_source(self, img: Path, url: str) -> str:
        """The source's sha256, checked against the blueprint's pin (image_sha256) or the
        distribution's checksum file (image_sha256_url); ui.die() when it differs."""
        g = self.g
        want = g["GUEST_IMAGE_SHA256"].lower()
        if not want and g["GUEST_IMAGE_SHA256_URL"]:
            want = sums_lookup(fetch_text(g["GUEST_IMAGE_SHA256_URL"]), img.name)
            if not want:
                ui.die(f"{g['GUEST_IMAGE_SHA256_URL']} lists no sha256 for {img.name}")
        if not want:
            return ""
        ui.log(f"checking {img.name} (sha256)")
        got = disktree.sha256_file(img)
        if got != want:
            ui.die(f"{img.name} is not the file the blueprint names: sha256 {got}, expected {want} "
                   f"(from {url}; delete it from downloads to fetch it again)")
        return got

    def setup_layer(self, image: Path) -> None:
        """Builds the setup layer (recipes/setup/linux.sh, windows.ps1) on the image's base."""
        from ..catalog import blueprints, layers, passwords
        if self.g.windows:
            self._setup_layer_windows(image)
            return
        pw = passwords.password(self.g.name)
        files = self.setup_files()
        ext = RECIPES / "gnome"
        bp = self.blueprint()
        hook = bp.files.get("hooks/after-setup.sh") if bp else None
        needs = blueprints.secrets(bp) if bp and hook else {}

        def work(vm: VM) -> None:
            # The base's packages, as built (its Details: what changed since the previous build).
            r = vm.ssh(self.g["GUEST_PKG_LIST"] or "dpkg-query -W -f '${Package} ${Version}\\n' 2>/dev/null || "
                       "rpm -qa --qf '%{NAME} %{VERSION}-%{RELEASE}\\n' 2>/dev/null || pacman -Q 2>/dev/null || apk info -v 2>/dev/null",
                       capture=True)
            if r.returncode == 0 and r.stdout.strip() and not (image / "base-packages.txt").exists():
                (image / "base-packages.txt").write_text("".join(sorted(r.stdout.splitlines(True))))
            with tempfile.TemporaryDirectory() as tmp:
                stage = Path(tmp) / "wjtest-setup"
                stage.mkdir()
                for name, src in files.items():
                    shutil.copy(src, stage / name)
                shutil.copytree(ext, stage / "gnome")
                (stage / "guest.env").write_text(self.guest_env())
                if pw != passwords.DEFAULT:
                    util.write_private(stage / "password", pw)
                if hook:
                    shutil.copy(hook, stage / "after-setup.sh")
                    if needs:
                        (stage / "needs.env").write_text(blueprints.needs_env(needs))
                        os.chmod(stage / "needs.env", 0o600)
                # scp, not rsync: the base is a clean install, and rsync comes with the setup.
                vm.ssh("rm -rf /tmp/wjtest-setup", quiet=True)
                if not vm.scp("-r", str(stage), "tester@127.0.0.1:/tmp/"):
                    raise layers.BuildError("could not copy the setup files in")
            ui.log("wjtest's setup (the agent's tools, automatic login, the session script)")
            if vm.ssh("sudo sh /tmp/wjtest-setup/linux.sh").returncode != 0:
                raise layers.BuildError("recipes/setup/linux.sh failed (its output is above)")
            if pw != passwords.DEFAULT:
                ui.log("tester's password (this computer's or the machine's choice)")
                rc = vm.ssh("sudo sh -c 'printf \"tester:%s\\n\" \"$(cat /tmp/wjtest-setup/password)\" | chpasswd; "
                            "r=$?; rm -f /tmp/wjtest-setup/password; exit $r'").returncode
                if rc != 0:
                    raise layers.BuildError("could not set tester's password (chpasswd, output above)")
            if hook:
                ui.log(f"blueprint {bp.file_owner['hooks/after-setup.sh']}: hooks/after-setup.sh")
                rc = vm.ssh("cd /tmp/wjtest-setup && sudo sh -c '[ ! -r needs.env ] || { set -a; . ./needs.env; set +a; }; "
                            "rm -f needs.env; sh ./after-setup.sh'").returncode
                vm.ssh("sudo rm -f /tmp/wjtest-setup/needs.env", quiet=True)
                if rc != 0:
                    raise layers.BuildError("the blueprint's hooks/after-setup.sh failed (its output is above)")
            layers.finish_linux(vm)

        layers.build(self.g, self.layout, layers.base_of(image), image / "setup", kind="setup", key="setup",
                     hashed=self.setup_hash(), work=work)
        passwords.record(image, pw)

    def _setup_layer_windows(self, image: Path) -> None:
        """wjtest's setup on a Windows base, over SSH (recipes/setup/windows.ps1)."""
        from ..catalog import layers, passwords
        files = self.setup_files_windows()
        pw = passwords.password(self.g.name)
        stage_dir = "C:/wjtest-setup"

        def work(vm: VM) -> None:
            vm.ssh(f'Remove-Item -Recurse -Force "{stage_dir}" -ErrorAction SilentlyContinue; '
                   f'New-Item -ItemType Directory -Force "{stage_dir}" | Out-Null', quiet=True)
            if not vm.scp(*[str(p) for p in files.values()], f"tester@127.0.0.1:{stage_dir}/"):
                raise layers.BuildError("could not copy the setup files in")
            ui.log("wjtest's setup (automatic login, no first-run prompts, the session script)")
            if vm.ssh(f'powershell -NoProfile -ExecutionPolicy Bypass -File "{stage_dir}/windows.ps1"; exit $LASTEXITCODE').returncode != 0:
                raise layers.BuildError("recipes/setup/windows.ps1 failed (its output is above)")
            if pw != passwords.DEFAULT:
                # In a file, not on a command line; automatic login's copy (windows.ps1's) too.
                ui.log("tester's password (this computer's or the machine's choice)")
                with tempfile.TemporaryDirectory() as tmp:
                    f = Path(tmp) / "password"
                    util.write_private(f, pw)
                    if not vm.scp(str(f), f"tester@127.0.0.1:{stage_dir}/password"):
                        raise layers.BuildError("could not copy the password in")
                if vm.ssh(f"$p = [IO.File]::ReadAllText('{stage_dir}/password'); Remove-Item '{stage_dir}/password'; "
                          "([adsi]'WinNT://./tester,user').SetPassword($p); "
                          "Set-ItemProperty 'HKLM:\\SOFTWARE\\Microsoft\\Windows NT\\CurrentVersion\\Winlogon' DefaultPassword $p").returncode != 0:
                    raise layers.BuildError("could not set tester's password (output above)")
            vm.ssh(f'Remove-Item -Recurse -Force "{stage_dir}" -ErrorAction SilentlyContinue', quiet=True)

        layers.build(self.g, self.layout, layers.base_of(image), image / "setup", kind="setup", key="setup",
                     hashed=self.setup_hash(), work=work)
        passwords.record(image, pw)

    def setup_again(self) -> None:
        """`vm setup <machine>`: wjtest's setup layer built again, on the base the machine has.

        Its current version has a setup layer: a new image version that shares the current
        one's base disk (a hard link: no copy, no download) gets a new setup layer and becomes
        current. The version before stays as it is for the instances and layers on it, until
        they're reset (Remove unused images deletes it after). Otherwise (the newest version's
        setup failed or was never built): its setup layer is built, in place."""
        from ..catalog import layers
        g = self.g
        cands = [v for v in layers.versions(g.images_dir)
                 if (v / "base.qcow2").exists() and (v / "image.json").exists()]
        if not cands:
            ui.die(f"{g.name} has no image with a finished base (wjtest vm create {g.name})")
        newest = cands[-1]
        if layers.setup_of(newest) is None:
            self.setup_layer(newest)
            meta = json.loads((newest / "image.json").read_text())
            meta["layout"] = "layered"
            self.finish_image(newest, meta)
            ui.log(f"{g.name}: {newest.name} is current")
            return
        current = g.image() or newest
        if layers.setup_of(current) is None:
            ui.die(f"{g.name}'s image {current.name} is flat (its base has wjtest's setup in it): "
                   f"wjtest vm update {g.name} builds a layered one")
        image = self.new_image_dir()
        try:
            os.link(current / "base.qcow2", image / "base.qcow2")
        except OSError:   # another file system: a copy (a reflink where it can)
            hostos.clone_file(current / "base.qcow2", image / "base.qcow2")
        shutil.copy(current / "OVMF_VARS.base.fd", image / "OVMF_VARS.base.fd")
        if (current / "tpm.base").is_dir():      # Windows: its TPM's state goes with its base
            shutil.copytree(current / "tpm.base", image / "tpm.base", symlinks=True)
        if (current / "base-packages.txt").exists():      # the same base: the same packages
            shutil.copy(current / "base-packages.txt", image / "base-packages.txt")
        meta = json.loads((current / "image.json").read_text())
        meta.update(layout="layered", base_from=meta.get("base_from") or current.name)
        (image / "image.json").write_text(json.dumps(meta, indent=2) + "\n")
        ui.log(f"{g.name}: a new version {image.name} on {current.name}'s base")
        with cancellable(image):
            self.setup_layer(image)
            self.finish_image(image, meta)
        ui.log(f"{g.name}: {image.name} is current; instances on {current.name} stay there until reset")

    def _create_linux(self) -> None:
        g = self.g
        from ..catalog import blueprints
        bp0 = self.blueprint()
        if bp0:
            blueprints.secrets(bp0)          # a need unmet stops the build before it starts, naming it
        free = util.free_gb(self.layout.root)
        if free < 15:
            ui.die(f"only {free} GiB free; a guest needs 8-12 GiB (WJTEST_HOME moves wjtest's storage)")
        img, url = self.source_file()
        image = self.new_image_dir()
        with cancellable(image, self.layout.state / f"provision-{g.name}"):
            self._build_linux(image, img, url)

    def _build_linux(self, image: Path, img: Path, url: str) -> None:
        g = self.g
        if g["GUEST_SOURCE_KIND"] == "disk":
            # A disk image with cloud-init in it: any format qemu-img reads, its firmware recorded.
            fw = self._disk_from(img, image)
            if fw != "uefi":
                (image / "image.json").write_text(json.dumps({"guest": g.name, "firmware": fw}) + "\n")
        else:
            qi = util.need_qemu_img()
            size = g["GUEST_DISK"] or "32G"      # a blueprint that names no size: the built-ins' usual
            ui.log(f"base disk ({size})")
            subprocess.run([qi, "convert", "-O", "qcow2", str(prepare_disk_source(img)), str(image / "base.qcow2")], check=True)
            subprocess.run([qi, "resize", "-q", str(image / "base.qcow2"), size], check=True)
        shutil.copy(vars_template(g), image / "OVMF_VARS.base.fd")

        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            util.write_lf(t / "user-data", self.user_data())
            util.write_lf(t / "meta-data", f"instance-id: wjtest-{g.name}-{int(time.time())}\nlocal-hostname: {g.name}\n")
            seed = image / "seed.iso"
            if util.have("cloud-localds"):
                subprocess.run(["cloud-localds", str(seed), str(t / "user-data"), str(t / "meta-data")], check=True)
            else:
                util.make_iso(seed, "cidata", [t / "user-data", t / "meta-data"])

        files, state = self.provision_files(image, seed)
        ui.log(f"base layer of {g.name} ({g.desc}), headless: " + ("installs the desktop and takes a while" if g["GUEST_DESKTOP"] else "no desktop, a few minutes"))
        ui.log(f"  console: {files.serial}")
        t0 = time.time()
        port = util.free_port(int(config.env("SSH_PORT") or 2222))
        pd = config.env("PROVISION_DISPLAY")
        cmd = build_command(g, "provision", files, port=port, ovmf_code=ovmf_code_for(g), name=f"wjtest-{g.name}",
                            provision_display=host_display(pd) if pd else None, cpus=config.env("VM_CPUS"),
                            memory=config.env("VM_MEMORY"))
        proc = spawn(cmd, image / "provision-qemu.log")
        limit = int(config.env("PROVISION_MINUTES") or 90) * 60
        shown = 0
        while proc.poll() is None:
            if time.time() - t0 > limit:
                proc.kill()
                ui.die(f"provisioning took longer than {limit // 60} minutes; see {files.serial}")
            shown = console_steps(files.serial, t0, shown)
            time.sleep(5)
        console_steps(files.serial, t0, shown)
        seed.unlink(missing_ok=True)
        shutil.rmtree(state, ignore_errors=True)
        console = files.serial.read_text(errors="replace") if files.serial.exists() else ""
        if PROVISION_OK in console:
            # The base is done; image.json marks it so `vm setup` can carry on from here if the
            # setup layer fails. `current` moves only once both layers are there.
            bp = self.blueprint()
            meta = self.image_meta(layout="layered", sources=[disktree.record_source(img, url, "cloud image")],
                                   base_hash=self.base_hash(),
                                   **({"blueprint": bp.name, "blueprint_version": bp.version,
                                       "blueprint_hash": bp.content_hash()} if bp else {}))
            (image / "image.json").write_text(json.dumps(meta, indent=2) + "\n")
            ui.log(f"base layer done in {int((time.time() - t0) / 60)} min: {util.du(image / 'base.qcow2')}")
            self.setup_layer(image)
            self.finish_image(image, meta)
            ui.log(f"{g.name} created in {int((time.time() - t0) / 60)} min")
            ui.log(f"next: wjtest vm up {g.name}, or from a project: wjtest lease {g.name}")
        else:
            lines = console.splitlines()
            idx = next((i for i, line in enumerate(lines) if PROVISION_FAILED in line), None)
            print("\n".join(lines[idx:idx + 41] if idx is not None else lines[-30:]), file=sys.stderr)
            (image / "base.qcow2").rename(image / "base.failed.qcow2")
            ui.die(f"provisioning failed (kept as {image / 'base.failed.qcow2'} for inspection)")

    def image_meta(self, **extra) -> dict:
        g = self.g
        meta = {
            "guest": g.name,
            "version": None,
            "created": dt.date.today().isoformat(),
            "source": "wjtest vm create",
            "includes_prepare": [],
            "catalog": g["GUEST_CATALOG"],
        }
        if g["GUEST_EVAL_DAYS"]:
            meta["expires"] = (dt.date.today() + dt.timedelta(days=int(g["GUEST_EVAL_DAYS"]))).isoformat()
        meta.update(extra)
        return meta

    # -- run --
    def run_files(self) -> Files:
        g = self.g
        return Files(disk=g.disk, vars=g.vars, qmp=g.qmp, pid=g.pid_file, serial=g.console_log,
                     tpm_sock=(g.instance / "tpm.sock") if g.windows else None)

    def made_on(self) -> str | None:
        """The layer spec this instance was made on (layers.resolve), from instance.json."""
        im = self.g.instance_meta()
        if im.get("on"):
            return im["on"]
        if im.get("layer") in ("base", "setup"):
            return f"{im['layer']}@{im.get('image')}"
        return im.get("layer")

    def ensure_instance(self, layer: str | None = None, *, life: str | None = None, owner: str | None = None,
                        display: str | None = None, forwards: list | None = None, lab: str | None = None,
                        iso: str | None = None, share: str | None = None,
                        share_rw: str | None = None, network: str | None = None, as_name: str | None = None) -> None:
        """The instance's overlay, on `layer` (a project or saved layer's key, or
        base/setup[@<version>]: layers.resolve) or else the image's top layer. An existing
        instance keeps the layer it was made from until reset; a named instance that was reset
        is made again on its own layer, with its lifetime and owner (the workbench)."""
        from ..catalog import layers
        g = self.g
        image = g.image()
        meta = g.instance_meta()
        if not layer and not g.disk.exists() and meta.get("on"):
            layer = meta["on"]
        if layer:
            lay = layers.resolve(self.layout, g, layer)
            if not lay:
                ui.die(f"{g.name} has no layer {layer} (a project's: wjtest prepare {g.name}, in the project)")
            lay.touch()
        else:
            if not image:
                ui.die(f"{g.name} not created yet: wjtest vm create {g.name}")
            lay = layers.top_of(image)
        g.instance.mkdir(parents=True, exist_ok=True)
        if not g.disk.exists():
            backing = os.path.relpath(lay.disk, g.instance)
            subprocess.run([util.need_qemu_img(), "create", "-q", "-f", "qcow2", "-b", backing, "-F", "qcow2",
                            str(g.disk)], check=True)
            # A VM made by its bare machine name (`default`) is kept, in a window, with sound,
            # unless told otherwise; others are temporary and headless.
            info = {"guest": g.name, "image": lay.image, "layer": lay.key, "on": lay.spec,
                    "created": dt.datetime.now().isoformat(timespec="seconds"),
                    "life": life or meta.get("life") or ("kept" if g.is_default else "temporary")}
            shown = display or meta.get("display") or ("window" if g.is_default else "")
            for k, v in (("owner", owner or meta.get("owner")), ("display", shown),
                         ("forwards", forwards or meta.get("forwards")), ("lab", lab or meta.get("lab")),
                         ("iso", iso or meta.get("iso")), ("share", share or meta.get("share")),
                         ("share_rw", share_rw or meta.get("share_rw")), ("network", network or meta.get("network")),
                         ("as", as_name if network else meta.get("as"))):
                if v:
                    info[k] = v
            (g.instance / "instance.json").write_text(json.dumps(info, indent=2) + "\n")
            if lay.kind != "base":
                ui.log(f"{g.ref}: a new instance on the {lay.key} layer")
            for f in (g.vars, g.tpm):
                if f.is_dir():
                    shutil.rmtree(f)
                else:
                    f.unlink(missing_ok=True)
        else:
            if forwards and [list(f) for f in forwards] != [list(f) for f in meta.get("forwards") or []]:
                # New port forwards for an existing VM (vm up --forwards): from this start on.
                meta["forwards"] = [list(f) for f in forwards]
                (g.instance / "instance.json").write_text(json.dumps(meta, indent=2) + "\n")
                ui.log(f"{g.ref}: port forwards now " + ", ".join(f"127.0.0.1:{h} -> {gp}" for h, gp in forwards))
            if network and (network, as_name or "") != (meta.get("network"), meta.get("as", "")):
                # From this start on.
                meta.update({"network": network, "as": as_name or ""})
                (g.instance / "instance.json").write_text(json.dumps(meta, indent=2) + "\n")
            have = meta.get("layer")
            if layer and layer not in (have, meta.get("on")):
                ui.warn(f"{g.ref} was made from the {have or 'image'} layer, not {layer}; "
                        f"wjtest vm reset {g.ref} starts it on {layer}")
        if not g.vars.exists():
            shutil.copy(lay.vars, g.vars)
        if g.windows and not g.tpm.is_dir():
            if lay.tpm.is_dir():
                shutil.copytree(lay.tpm, g.tpm, symlinks=True)
            else:
                g.tpm.mkdir()

    def up(self, layer: str | None = None, *, life: str | None = None, owner: str | None = None,
           display: str | None = None, forwards: list | None = None, lab: str | None = None,
           iso: str | None = None, share: str | None = None, share_rw: str | None = None,
           netwatch: str | None = None, network: str | None = None, as_name: str | None = None,
           new_network: str | None = None) -> None:
        g = self.g
        from ..catalog import engines
        from ..run import netvm
        engines.refuse_off(engines.of_guest(self.g))
        if iso and not Path(iso).is_file():
            ui.die(f"--iso {iso}: no such file")
        if share and not Path(share).expanduser().is_dir():
            ui.die(f"--share {share}: no such folder")
        if not g.image() and not (layer or g.disk.exists() or g.instance_meta().get("on")):
            ui.die(f"{g.name} not created yet: wjtest vm create {g.name}")
        if self.running():
            if network and not netvm.joined(self.layout, g.ref, network):
                ui.die(f"{g.ref} is running: a VM joins a network when it starts (wjtest vm down {g.ref} first)")
            ui.log(f"{g.ref} already running (ssh port {g.port()})")
            return
        self.settle()
        make = False
        if network:
            from ..run import networks
            make = bool(new_network) and not networks.read_record(self.layout, network)
            (netvm.check_new if make else netvm.check)(self.layout, g, network, as_name or "")
            if self.saved_state():
                ui.die(f"{g.ref} is suspended, and goes on with the cards it had: wjtest vm forget-state {g.ref} boots it anew")
        self.ensure_instance(layer, life=life, owner=owner, display=display, forwards=forwards, lab=lab, iso=iso,
                             share=str(Path(share).expanduser().resolve()) if share else None, share_rw=share_rw,
                             network=network, as_name=as_name)
        meta = g.instance_meta()
        files = self.run_files()
        cd = g.image_meta().get("cdrom")
        if cd and Path(cd).is_file():
            files.live_iso = Path(cd)          # a live machine: its ISO, after its disk
        if meta.get("iso"):
            if not Path(meta["iso"]).is_file():
                ui.die(f"{g.ref} was started with {meta['iso']}, which is gone (wjtest vm discard {g.ref})")
            files.boot_iso = Path(meta["iso"])  # started with an ISO: booted first, kept attached
            if files.live_iso and files.live_iso.resolve() == files.boot_iso.resolve():
                files.live_iso = None
        port = int(config.env("SSH_PORT") or 0) or util.free_port(2222)
        g.port_file.write_text(f"{port}\n")
        if g.windows:
            files.tpm_sock = start_swtpm(g.instance, g.tpm)
        # The default instance opens a window with sound; named
        # instances (leases, several at once) run headless and quiet, watched through VNC.
        windowed = meta.get("display") == "window"
        run = {"display": host_display(config.env("VM_DISPLAY") or ("gtk" if windowed else config.env("VM_HEADLESS") or "egl-headless")),
               "audio": host_audio(config.env("VM_AUDIO") or ("pipewire" if windowed else "none")),
               "memory": config.env("VM_MEMORY") or g["GUEST_MEMORY"] or "6G",
               "cpus": config.env("VM_CPUS") or g["GUEST_CPUS"] or "4",
               "cpu": config.env("VM_CPU") or "",          # QEMU's -cpu as given; "" for wjtest's own
               **{k: v for k, v in hardware_parts(g).items() if k != "preset"}, "hardware": hardware_of(g),
               "live_iso": str(files.live_iso or ""), "boot_iso": str(files.boot_iso or "")}
        # Suspended (wjtest vm suspend): its memory is loaded back, on the very hardware it was
        # saved from (QEMU refuses anything else), and it carries on where it was.
        saved = self.saved_state()
        if saved:
            # Its hardware as saved.
            run = {k: saved.get(k, v) for k, v in run.items()}
            files.live_iso = Path(run["live_iso"]) if run["live_iso"] else None
            files.boot_iso = Path(run["boot_iso"]) if run["boot_iso"] else None
            for cd in (files.live_iso, files.boot_iso):
                if cd and not cd.is_file():
                    ui.die(f"{g.ref} was suspended with {cd} attached, which is gone "
                           f"(wjtest vm forget-state {g.ref} boots it without its saved memory)")
            hw = Guest(g.name, {**g.conf, "GUEST_HARDWARE": run["hardware"], "GUEST_FIRMWARE": run["firmware"],
                                "GUEST_DISK_BUS": run["disk_bus"], "GUEST_NIC": run["nic"], "GUEST_VIDEO": run["video"],
                                "GUEST_QEMU_ARGS": run["qemu_args"]}, g.layout, g.instance_name, g.instance_dir)
        else:
            hw = g
        # On a network while that is up. A suspended VM has the card it was saved with, or none.
        seat, card = None, None
        if meta.get("network") and (saved.get("network") if saved else True):
            made = networks.make_here(self.layout, network) if make else None
            if made:
                ui.log(f"network {network} is up")
            try:
                seat = netvm.join(self.layout, g, meta["network"], meta.get("as", ""))
            except BaseException:
                if made:
                    made.down()
                raise
            if seat or saved:
                card = netvm.card(g, meta["network"])
            if seat:
                ui.log(f"{g.ref}: on the network {meta['network']} as {seat[1]}")
            else:
                ui.warn(f"{g.ref} starts without its network: {meta['network']} isn't up")
        run["network"] = meta["network"] if card else ""
        run["gl"] = run["video"] == "virtio-gl" and run["display"] != "none"
        vnc = g.vnc if run["display"] in ("egl-headless", "none") else None
        g.vnc.unlink(missing_ok=True)
        cmd = build_command(hw, "run", files, port=port, ovmf_code=ovmf_code_for(hw, files.vars), name=f"wjtest-{g.ref}",
                            display=run["display"], audio=run["audio"], cpus=run["cpus"], memory=run["memory"],
                            cpu_model=run["cpu"] or None, vnc=vnc, snapshot=meta.get("life") == "readonly",
                            forwards=[tuple(f) for f in meta.get("forwards") or []],
                            lab_mac=lab_mac(g.ref) if meta.get("lab") else None,
                            progress_cmd=progress_command(g, self.layout), isolated=not network_of(g),
                            netcap=boot_capture(g, bool(netwatch)), network=card)
        if meta.get("share"):
            # A folder of this computer mapped in: virtiofsd serves it, the
            # guest mounts tag "wjtest" (wjtest open --mount). Guest memory must be shareable.
            sock = start_virtiofsd(g.instance, meta["share"], writable=bool(meta.get("share_rw")))
            cmd += virtiofs_args(sock, run["memory"])
            run["share"] = meta["share"]
        if saved:
            cmd += ["-incoming", "defer"]
        run["cmd"] = cmd                         # shown in the VM's details
        (g.instance / "run.json").write_text(json.dumps(run, indent=2) + "\n")
        ui.log(f"{'resuming' if saved else 'starting'} {g.ref} ({g.desc})"
               + (", read-only" if meta.get("life") == "readonly" else ""))
        spawn(cmd, g.qemu_log)
        time.sleep(2)
        if not self.running():
            print(g.qemu_log.read_text(errors="replace"), file=sys.stderr)
            ui.die("QEMU did not start")
        if saved:
            self._resume(saved)
        if g.image_meta().get("plain") and not g.image_meta().get("report") and not meta.get("tools"):
            ui.log(f"{g.ref} is up: no wjtest tools in it, its screen only")
            return
        if self.wait_ssh(180):
            if seat:
                netvm.arrived(*seat, self)
            elif meta.get("network"):
                netvm.untell(self.layout, g.ref)
            nxt = f"wjtest shot {g.ref}" if g.windows else f"wjtest deploy {g.ref}"
            ui.log(f"{g.ref} is up: wjtest ssh {g.ref}, {nxt} (ssh port {port})")
            # The machine's theme and background (appearance.py): in its desktop session.
            from ..catalog import appearance
            appearance.apply(self)
        else:
            ui.warn(f"{g.ref} started but SSH does not answer yet (console: {g.console_log})")

    # -- suspend and resume: the VM's memory saved to a file, loaded back by the next start --
    @property
    def state_file(self) -> Path:
        return self.g.instance / "memory.state"

    def saved_state(self) -> dict | None:
        """What a suspended VM was saved with (state.json), when its memory file is there."""
        f = self.g.instance / "state.json"
        if not self.state_file.exists() or not f.exists():
            return None
        try:
            return json.loads(f.read_text())
        except ValueError:
            return None

    def suspend_refusal(self) -> str:
        """Why this running VM can't be suspended ("" when it can)."""
        g = self.g
        if g.windows:
            return "Windows VMs can't be suspended yet (their TPM's state isn't saved)"
        if g.life == "readonly":
            return "it's read-only: what it wrote isn't kept, so it can't be resumed"
        if g.life != "kept":
            return "a temporary VM is deleted when its lease ends: Keep it first"
        try:
            run = json.loads((g.instance / "run.json").read_text())
        except (OSError, ValueError):
            return "wjtest has no record of how it was started: stop it and start it again"
        if run.get("share"):
            return "it has a folder of this computer mapped in (virtiofs), whose state can't be saved"
        if run.get("gl"):
            return ("its display is virtio with GL, which QEMU can't save: another display (its machine's "
                    "Hardware…) can be suspended")
        return ""

    def suspend(self) -> None:
        """Saves the running VM's memory and devices to a file and stops it: its next start
        carries on exactly where it was (a live system's session too). The disk is left as it
        was at that moment; the state is good for that disk only, so anything that changes the
        disk (reset, save as layer) drops it."""
        g = self.g
        if not self.running():
            ui.die(f"{g.ref} is not running")
        why = self.suspend_refusal()
        if why:
            ui.die(f"{g.ref} can't be suspended: {why}")
        run = json.loads((g.instance / "run.json").read_text())
        sock = str(g.qmp)
        part = self.state_file.with_name("memory.state.part")
        part.unlink(missing_ok=True)
        ui.log(f"suspending {g.ref}: saving its memory")
        qmp.command(sock, "stop")
        try:
            # Paused anyway: no reason for migration's default bandwidth cap (128 MiB/s).
            qmp.command(sock, "migrate-set-parameters", {"max-bandwidth": 64 * 1024 ** 3})
            qmp.command(sock, "migrate", {"uri": f"file:{part}"})
            t0 = time.time()
            while True:
                m = qmp.command(sock, "query-migrate")
                if m.get("status") == "completed":
                    break
                if m.get("status") in ("failed", "cancelled") or time.time() - t0 > 1800:
                    raise RuntimeError(m.get("error-desc") or f"migration {m.get('status', 'timed out')}")
                time.sleep(0.3)
        except (OSError, RuntimeError) as e:
            part.unlink(missing_ok=True)
            with contextlib.suppress(OSError, RuntimeError):
                qmp.command(sock, "cont")
            ui.die(f"couldn't save {g.ref}'s memory ({e}); it carries on running")
        info = {**run, "saved": dt.datetime.now().isoformat(timespec="seconds"), "qemu": qemu_version(),
                "bytes": part.stat().st_size}
        (g.instance / "state.json").write_text(json.dumps(info, indent=2) + "\n")
        part.rename(self.state_file)
        with contextlib.suppress(OSError, RuntimeError):
            qmp.command(sock, "quit", timeout=10)
        for _ in range(50):
            if not self.running():
                break
            time.sleep(0.2)
        g.pid_file.unlink(missing_ok=True)
        self.settle()
        ui.log(f"{g.ref} suspended ({util.du(self.state_file)} of memory saved): starting it resumes it where it was")

    def _resume(self, saved: dict) -> None:
        """QEMU is up waiting for its state (-incoming defer): loads the saved memory, then lets
        it run. The state is used once (the disk moves on from here). If QEMU can't load it, it
        is set aside (memory.state.failed) and the VM is left stopped: the next start boots
        fresh from its disk."""
        g = self.g
        sock = str(g.qmp)
        if saved.get("qemu") and saved["qemu"] != qemu_version():
            ui.warn(f"{g.ref} was suspended under QEMU {saved['qemu']}, this is {qemu_version()}: trying anyway")
        try:
            qmp.command(sock, "migrate-incoming", {"uri": f"file:{self.state_file}"})
            t0 = time.time()
            while self.running():
                status = qmp.command(sock, "query-status").get("status")
                if status != "inmigrate":
                    break
                if time.time() - t0 > 1800:
                    raise RuntimeError("loading its memory took over 30 minutes")
                time.sleep(0.3)
            if not self.running():
                raise RuntimeError("QEMU stopped while loading it")
            if status != "running":
                qmp.command(sock, "cont")
        except (OSError, RuntimeError) as e:
            with contextlib.suppress(OSError, RuntimeError):
                qmp.command(sock, "quit", timeout=5)
            time.sleep(1)
            g.pid_file.unlink(missing_ok=True)
            log = g.qemu_log.read_text(errors="replace").strip().splitlines()[-3:] if g.qemu_log.exists() else []
            self.state_file.rename(self.state_file.with_name("memory.state.failed"))
            (g.instance / "state.json").unlink(missing_ok=True)
            ui.die(f"couldn't resume {g.ref} ({e}{'; ' + ' '.join(log) if log else ''}). Its saved memory is set "
                   f"aside as memory.state.failed; starting it again boots it fresh from its disk")
        self.forget_state(quiet=True)
        ui.log(f"{g.ref} resumed where it was (suspended {saved.get('saved', '')})")

    def forget_state(self, quiet: bool = False) -> None:
        """Drops a suspended VM's saved memory: its next start boots fresh from its disk."""
        g = self.g
        had = self.state_file.exists()
        for f in (self.state_file, g.instance / "state.json", self.state_file.with_name("memory.state.part")):
            f.unlink(missing_ok=True)
        if not quiet:
            ui.log(f"{g.ref}: its saved memory is gone; it boots fresh next time" if had else f"{g.ref} isn't suspended")

    # -- wjtest tools in this VM (guesttools; the VM page's Tools tab) --
    def tools_status(self) -> dict:
        """Whether wjtest can reach this VM, checked for real when it runs (SSH as tester, and
        the version the tools left in it). status: ok, outdated, attention (they should be
        there, but SSH doesn't answer), missing, stopped."""
        from ..catalog import guesttools
        from ..screen import clipboard
        g = self.g
        rec = g.instance_meta().get("tools")
        built_in = not g.image_meta().get("plain") or bool(g.image_meta().get("report"))
        out = {"record": rec, "built_in": built_in, "running": self.running(), "version": guesttools.version(),
               "installed_version": None, "ssh": False}
        if not out["running"]:
            return {**out, "status": "stopped"}
        f = guesttools.VERSION_FILE["windows" if g.windows else "linux"]
        # Windows: through cmd, whichever shell its SSH server starts.
        cmd = f'cmd /c "type {f} 2>nul & exit 0"' if g.windows else f"cat {f} 2>/dev/null; true"
        try:
            r = subprocess.run(["ssh", *self.ssh_opts(), "tester@127.0.0.1", cmd], capture_output=True, text=True,
                               timeout=20, env=ssh_env())
            out["ssh"] = r.returncode == 0
            out["installed_version"] = r.stdout.strip() or None if out["ssh"] else None
        except (OSError, subprocess.TimeoutExpired):
            pass
        if out["ssh"]:
            # Tools built into the machine (a cloud image's) have no version file until they're
            # updated: they need it while the clipboard menu's packages or scripts are missing.
            # With this version's file, a package its distribution doesn't have stays missing.
            stale = bool(out["installed_version"]) and out["installed_version"] != out["version"]
            if not stale and not g.macos and (g.windows or not out["installed_version"]):
                stale = clipboard.state(clipboard.machine(self))["missing"]
            out["status"] = "outdated" if stale else "ok"
        else:
            out["status"] = "attention" if rec or built_in else "missing"
        return out

    def tools_update(self) -> None:
        """Installs the current wjtest tools again over SSH (they must be reachable), as root,
        the VM carrying on: the same script as the Tools tab's command; in a Linux machine
        wjtest built, only what goes on top of its setup (its account, password and keys are
        the setup's). Then wjtest's own files for the desktop session."""
        from ..catalog import guesttools
        g = self.g
        self.need_running()
        if g.macos:
            ui.die(f"{g.ref}: a macOS machine's tools are its setup's (wjtest vm setup {g.name})")
        by_hand = g.windows or self.ssh_ok(f"test -s {guesttools.VERSION_FILE['linux']} && "
                                           f"! grep -q built-in {guesttools.BUILT_IN}")
        text = guesttools.script(self.layout, g.windows, stay=True) if by_hand else guesttools.built_in_script()
        cmd = "powershell -NoProfile -Command -" if g.windows else "sudo sh -s"
        ui.log(f"updating the wjtest tools in {g.ref}")
        r = subprocess.run(["ssh", *self.ssh_opts(), "tester@127.0.0.1", cmd], input=text, text=True, env=ssh_env())
        if r.returncode != 0:
            ui.die(f"updating the tools in {g.ref} failed (exit {r.returncode})")
        self._session_files()
        ui.log(f"{g.ref}: wjtest tools updated ({guesttools.version()})")

    def _session_files(self) -> None:
        """wjtest's files for the desktop session, current: Windows' session scripts, and
        GNOME's Shell extension where the setup put it (loaded at the next login)."""
        g = self.g
        if g.windows:
            from .windows import sync_scripts
            self.ssh('powershell -NoProfile -Command "New-Item -ItemType Directory -Force C:\\wjtest\\run | Out-Null"', quiet=True)
            sync_scripts(self, None)
            return
        name = "wjtest-shell@wheresjames.com"
        at = f"/usr/local/share/wjtest/gnome/{name}"
        if not self.ssh_ok(f"test -d {at}"):
            return
        new = (RECIPES / "gnome" / name / "extension.js").read_text()
        r = subprocess.run(self.argv(
            f"cat >/tmp/wjtest-extension.js; if cmp -s /tmp/wjtest-extension.js {at}/extension.js; then echo same; else "
            f"sudo install -m 0644 /tmp/wjtest-extension.js {at}/extension.js && "
            f"install -m 0644 /tmp/wjtest-extension.js ~/.local/share/gnome-shell/extensions/{name}/extension.js; fi; "
            "rm -f /tmp/wjtest-extension.js"), input=new, text=True, capture_output=True, env=ssh_env())
        if r.returncode != 0:
            ui.warn(f"{g.ref}: wjtest's GNOME Shell extension wasn't updated: {r.stderr.strip()[-200:]}")
        elif "same" not in r.stdout and self.ssh_ok("pgrep -x gnome-shell"):
            ui.log(f"{g.ref}: wjtest's GNOME Shell extension is updated: used from the next login")

    def poweroff_inside(self) -> bool:
        """Asks the guest to shut down from inside, over SSH: no desktop gets to answer the
        ACPI power button with a dialog (XFCE does, and the VM never stops). True if the
        request got in; the session itself may be cut off as the guest goes down."""
        g = self.g
        try:
            g.port()
        except ui.Fatal:
            return False
        if not self.ssh_ok("exit"):
            return False
        cmd = "shutdown /s /t 0" if g.windows else "sudo systemctl poweroff"
        try:
            subprocess.run(["ssh", *self.ssh_opts(), "tester@127.0.0.1", cmd], env=ssh_env(),
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=20)
        except subprocess.TimeoutExpired:
            pass
        return True

    def down(self, timeout: int = 60, hard: bool = True) -> bool:
        """A clean shutdown: from inside over SSH when the guest answers, else (or if that
        hasn't worked after half the time) ACPI's power button; after `timeout` seconds QEMU
        is stopped (unless hard=False). True if the guest shut down by itself."""
        g = self.g
        if not self.running():
            ui.log(f"{g.ref} is not running")
            return True
        ui.log(f"shutting {g.ref} down")
        inside = self.poweroff_inside()

        def acpi() -> None:
            try:
                qmp.command(str(g.qmp), "system_powerdown")
            except (OSError, RuntimeError):
                pass
        if not inside:
            acpi()
        from .. import progress
        t = 0
        while self.running() and t < timeout:
            time.sleep(2)
            t += 2
            if inside and t == (timeout // 4) * 2:
                acpi()
            progress.report(None, f"shutting down ({t} s)")
            if t % 30 == 0:
                ui.log(f"  {g.ref} is still shutting down after {t} s (at most {timeout} s)")
        clean = not self.running()
        if not clean and hard:
            ui.warn(f"no clean shutdown after {timeout} s; stopping QEMU")
            try:
                qmp.command(str(g.qmp), "quit")
            except (OSError, RuntimeError):
                try:
                    hostos.terminate(int(g.pid_file.read_text().strip()))
                except (OSError, ValueError):
                    pass
        if clean or hard:
            g.pid_file.unlink(missing_ok=True)
            if not self.running():
                self.settle()
        return clean

    def kill(self) -> None:
        """Stops the guest at once: QMP quit, else SIGKILL. Its disk may want a check at the
        next boot."""
        g = self.g
        if not self.running():
            ui.log(f"{g.ref} is not running")
            return
        ui.log(f"killing {g.ref}")
        try:
            qmp.command(str(g.qmp), "quit", timeout=5)
        except (OSError, RuntimeError):
            pass
        for _ in range(20):
            if not self.running():
                break
            time.sleep(0.25)
        if self.running():
            try:
                hostos.terminate(int(g.pid_file.read_text().strip()), force=True)
            except (OSError, ValueError):
                pass
        g.pid_file.unlink(missing_ok=True)
        time.sleep(0.3)
        self.settle()

    def reset(self) -> None:
        g = self.g
        if self.running():
            ui.die(f"{g.ref} is running; wjtest vm down {g.ref} first")
        self.settle()
        # The default instance starts again from the current image; a named one keeps its
        # layer, lifetime and owner (instance.json) and starts again on that layer.
        for f in (g.disk, g.vars, *([g.instance / "instance.json"] if g.is_default else [])):
            f.unlink(missing_ok=True)
        shutil.rmtree(g.tpm, ignore_errors=True)
        self.forget_state(quiet=True)              # its memory was of the disk just thrown away
        ui.log(f"{g.ref} reset: the next 'up' starts from " +
               ("the current image" if g.is_default else f"its layer ({self.made_on()})"))

    def discard(self) -> None:
        """Deletes a stopped VM: its overlay, firmware variables, TPM, logs and record. The
        `default` VM too: its machine's bare name makes a new one when next used."""
        g = self.g
        if self.running():
            ui.die(f"{g.ref} is running; wjtest vm down {g.ref} first")
        network = g.instance_meta().get("network")
        if g.instance.exists():
            shutil.rmtree(g.instance)
        if network:
            from ..run import netvm
            netvm.gone(self.layout, network)
        parent = g.instance.parent
        if parent.is_dir() and not any(parent.iterdir()):
            parent.rmdir()
        ui.log(f"{g.ref} discarded")

    def save_layer(self, key: str, meta: dict) -> None:
        """Makes this instance a layer, all or nothing; the instance is gone afterwards.
        - kind "project" (the default): a project layer `key`, how a
          CLI builds one on a remote node. Only a leased instance on its image's top layer, or on
          a project layer (a stack's level below, an environment under a project's).
        - kind "saved": a saved layer `key` (the workbench): any instance but a
          read-only one, on whatever it was made on. meta carries owner, note and expires.
        A running instance is shut down cleanly first; if it doesn't, nothing is saved."""
        from ..catalog import layers
        g = self.g
        if self.saved_state():
            ui.die(f"{g.ref} is suspended: resume it and stop it (or drop its saved memory: "
                   f"wjtest vm forget-state {g.ref}) before saving it as a layer")
        kind = meta.get("kind", "project")
        im = g.instance_meta()
        out = layers.project_dir(self.layout, g.name, key)
        if (out / "layer.json").exists():
            ui.die(f"{g.name} has a layer {key} already")
        if not g.disk.exists():
            ui.die(f"{g.ref} has no disk yet (it was never started, or was reset)")
        if kind == "project":
            image = g.images_dir / str(im.get("image", ""))
            if not im.get("image") or not (image / "base.qcow2").exists():
                ui.die(f"{g.ref}: its image {im.get('image')} is gone")
            parent = {"setup": layers.setup_of(image), "base": layers.base_of(image)}.get(im.get("layer", ""))
            if parent is None:
                parent = layers.project_layer(self.layout, g.name, str(im.get("layer") or ""))
                if parent is None:
                    ui.die(f"{g.ref} runs on {im.get('layer')}, which isn't a project layer here: "
                           "a project layer goes on one, or on the image's top layer")
            elif layers.top_of(image).key != parent.key:
                ui.die(f"{g.ref} runs on the {parent.key} layer, not its image's top layer")
        else:
            if im.get("life") == "readonly":
                ui.die(f"{g.ref} is read-only: it keeps nothing to save")
            parent = layers.resolve(self.layout, g, self.made_on() or "")
            if parent is None:
                ui.die(f"{g.ref}: the layer it was made on ({self.made_on()}) is gone")
        if self.running():
            if not self.down(timeout=180, hard=False):
                ui.die(f"{g.ref} did not shut down cleanly; nothing was saved")
        self.settle()
        tmp = out.with_name(out.name + ".build")
        if tmp.exists():
            shutil.rmtree(tmp)
        tmp.mkdir(parents=True)
        for name in ("disk.qcow2", "OVMF_VARS.fd", "tpm", "console.log"):
            src = g.instance / name
            if src.exists():
                shutil.move(str(src), str(tmp / name))
        if g.windows and not (tmp / "tpm").exists():
            (tmp / "tpm").mkdir()
        # The backing path is relative to the disk's directory: write it for the new one.
        backing = os.path.relpath(parent.disk, out)
        subprocess.run([util.need_qemu_img(), "rebase", "-u", "-f", "qcow2", "-b", backing, "-F", "qcow2",
                        str(tmp / "disk.qcow2")], check=True)
        info = {"kind": kind, "key": key, "machine": g.name, "hash": str(meta.get("hash", "")),
                "image": parent.image,
                "parent": {"kind": parent.kind, "key": parent.key, "ident": parent.ident, "disk": backing},
                "built": dt.datetime.now().isoformat(timespec="seconds"), "minutes": meta.get("minutes"),
                "saved_from": g.ref,
                **{k: meta[k] for k in ("project", "packages", "script", "tools", "below") if k in meta}}
        if kind == "saved":
            info.update(self._saved_meta(parent, meta, "clean shutdown"))
        (tmp / "layer.json").write_text(json.dumps(info, indent=2) + "\n")
        tmp.rename(out)
        shutil.rmtree(g.instance, ignore_errors=True)
        ui.log(f"{g.ref} is now the layer {key} ({util.du(out / 'disk.qcow2')})")

    def _saved_meta(self, parent, meta: dict, consistency: str) -> dict:
        """What a saved layer records beyond a built one: who, why, until when, and whether
        its file systems were clean. A Windows layer expires with its image's evaluation."""
        image_meta = self.g.image_meta(self.g.images_dir / parent.image) if parent.image else {}
        expires = meta.get("expires") or image_meta.get("expires")
        out = {"owner": meta.get("owner", ""), "note": meta.get("note", ""), "consistency": consistency,
               "on": parent.spec}
        if expires:
            out["expires"] = expires
        return out

    def _freeze(self) -> subprocess.Popen | None:
        """Freezes the guest's root file system for a moment, through SSH (no guest agent
        needed): the shell waits for a line on stdin, or 20 s at most, then thaws. Returns
        the session to thaw with, or None if the guest couldn't (Windows; no SSH)."""
        import select
        if self.g.windows:
            return None
        p = subprocess.Popen(["ssh", *self.ssh_opts(), "tester@127.0.0.1",
                              "sudo sh -c 'sync; fsfreeze -f / && echo frozen; read -t 20 x; fsfreeze -u /'"],
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                             env=ssh_env(), text=True)
        ready, _, _ = select.select([p.stdout], [], [], 15)
        if ready and p.stdout.readline().strip() == "frozen":
            return p
        p.kill()
        return None

    @staticmethod
    def _thaw(p: subprocess.Popen | None) -> None:
        if p is None:
            return
        try:
            p.stdin.write("\n")
            p.stdin.close()
            p.wait(timeout=25)
        except (OSError, subprocess.TimeoutExpired):
            p.kill()

    def checkpoint(self, key: str, meta: dict) -> None:
        """Freezes what this running instance has written so far into the saved layer `key`,
        while it keeps running on a new empty overlay on top (the workbench). No file QEMU has open is renamed, and QEMU reopens nothing by name (it would
        find the wrong file): the overlay QEMU writes to gets a second name in the layer (a
        hard link), the new overlay is made beforehand with its backing path already pointing
        there, and QEMU's blockdev-snapshot-sync (mode "existing") switches to it. The names
        in the instance's directory are tidied once it has stopped (settle). The root file
        system is frozen around the switch when the guest can (else the layer is as after a
        power cut)."""
        from ..catalog import layers
        g = self.g
        if not self.running():
            ui.die(f"{g.ref} is not running; wjtest vm save-layer saves a stopped instance")
        im = g.instance_meta()
        if im.get("life") == "readonly":
            ui.die(f"{g.ref} is read-only: it keeps nothing to save")
        parent = layers.resolve(self.layout, g, self.made_on() or "")
        if parent is None:
            ui.die(f"{g.ref}: the layer it was made on ({self.made_on()}) is gone")
        out = layers.project_dir(self.layout, g.name, key)
        if out.exists():
            ui.die(f"{g.name} has a layer {key} already")
        active = g.instance / im.get("active", "disk.qcow2")
        # The frozen file keeps the backing path it has (relative to the instance's directory);
        # a layer's directory is as deep (layers/<machine>/<name>/ and instances/<machine>/<name>/),
        # so the same path finds the same file from there.
        here = disktree.backing(active)
        there = Path(os.path.normpath(out / os.path.relpath(here, g.instance))) if here else None
        if not here or os.path.realpath(there) != os.path.realpath(here):
            ui.die(f"{g.ref}: its disk's backing path wouldn't hold from {out}")
        sock = str(g.qmp)
        # The disk's drive: hd0 when it's attached with its own device (Windows, a VM that boots
        # an ISO, compatible hardware), else virtio0 (QEMU's name for a plain if=virtio drive).
        blocks = {b.get("device"): b for b in qmp.command(sock, "query-block")}
        device = next((d for d in ("hd0", "virtio0") if "inserted" in blocks.get(d, {})), None)
        if not device:
            ui.die(f"{g.ref}: no disk (hd0 or virtio0) in QEMU")
        blk = blocks[device]
        size = int(blk["inserted"]["image"]["virtual-size"])
        build = out.with_name(out.name + ".build")
        if build.exists():
            shutil.rmtree(build)
        build.mkdir(parents=True)
        try:
            os.link(active, build / "disk.qcow2")
        except OSError as e:
            shutil.rmtree(build, ignore_errors=True)
            ui.die(f"can't link {active} into {build} ({e}): layers/ and instances/ must be on one file system")
        shutil.copy(g.vars, build / "OVMF_VARS.fd")
        if g.windows and g.tpm.is_dir():
            shutil.copytree(g.tpm, build / "tpm", symlinks=True, ignore=shutil.ignore_patterns("*.lock"))
        new = g.instance / f"disk.{time.time_ns()}.qcow2"
        subprocess.run([util.need_qemu_img(), "create", "-q", "-f", "qcow2", "-u", "-b",
                        os.path.relpath(out / "disk.qcow2", g.instance), "-F", "qcow2", str(new), str(size)],
                       check=True)
        info = {"kind": "saved", "key": key, "machine": g.name, "image": parent.image,
                "parent": {"kind": parent.kind, "key": parent.key, "ident": parent.ident,
                           "disk": os.path.relpath(parent.disk, out)},
                "built": dt.datetime.now().isoformat(timespec="seconds"), "saved_from": g.ref}
        (build / "layer.json").write_text(json.dumps(info, indent=2) + "\n")
        build.rename(out)
        frozen = self._freeze()
        try:
            qmp.command(sock, "blockdev-snapshot-sync", {"device": device, "snapshot-file": str(new),
                                                         "format": "qcow2", "mode": "existing"})
        except (OSError, RuntimeError) as e:
            shutil.rmtree(out, ignore_errors=True)
            new.unlink(missing_ok=True)
            ui.die(f"QEMU could not take the snapshot: {e}")
        finally:
            self._thaw(frozen)
        info.update(self._saved_meta(parent, meta, "file systems frozen" if frozen else "as after a power cut"))
        (out / "layer.json").write_text(json.dumps(info, indent=2) + "\n")
        im.update(layer=key, on=key, image=parent.image, active=new.name)
        (g.instance / "instance.json").write_text(json.dumps(im, indent=2) + "\n")
        ui.log(f"{g.ref}: checkpoint {key} saved ({util.du(out / 'disk.qcow2')}, "
               f"{info['consistency']}); it carries on on top of it")

    def settle(self) -> None:
        """After checkpoints, once the instance has stopped: the overlay it last wrote to
        becomes disk.qcow2 again, and the names of the files that became layers go (the
        layers keep their own names for them). Nothing that isn't also a layer is deleted."""
        g = self.g
        im = g.instance_meta()
        name = im.get("active")
        if not name or self.running():
            return
        active = g.instance / name
        if not active.exists():
            ui.warn(f"{g.ref}: its disk {name} is missing")
            return
        for f in g.instance.glob("disk*.qcow2"):
            if f != active and f.stat().st_nlink > 1:
                f.unlink()
        if g.disk.exists():
            ui.warn(f"{g.ref}: {g.disk} is not a layer's; keeping it as {g.disk.name}.old")
            g.disk.rename(g.disk.with_name(g.disk.name + ".old"))
        active.rename(g.disk)
        im.pop("active", None)
        (g.instance / "instance.json").write_text(json.dumps(im, indent=2) + "\n")

    def rm(self) -> None:
        g = self.g
        from ..catalog.guests import instances, load
        for inst in instances(g.name, self.layout):
            other = VM(load(f"{g.name}/{inst}", self.layout), self.layout)
            if other.running():
                ui.die(f"{other.g.ref} is running; wjtest vm down {other.g.ref} first")
        dirs = [d for d in (g.images_dir, self.layout.layers / g.name, self.layout.instances / g.name) if d.exists()]
        if not dirs:
            ui.log(f"{g.name} has no disks")
            return
        for d in dirs:
            ui.log(f"deleting {d} ({util.du(d)})")
            shutil.rmtree(d)

    def session(self, kind: str | None) -> None:
        g = self.g
        if g.windows:
            ui.die(f"wjtest vm session is for Linux guests; {g.ref} has one session")
        if kind not in ("x11", "wayland"):
            ui.die(f"wjtest vm session {g.ref} x11|wayland")
        self.need_running()
        if self.ssh(f"sudo /usr/local/bin/wjtest-set-session {kind}").returncode != 0:
            ui.die(f"could not switch {g.ref} to {kind}")
        ui.log("restarting the display manager to log in again")
        # GDM asks accounts-daemon for the user's session, which caches it: without a restart
        # the next login is still the old session.
        self.ssh("sudo systemctl try-restart accounts-daemon; sudo systemctl restart display-manager")

    # -- screenshots --
    def screenshot(self, out: Path, fmt: str = "png") -> bool:
        """From outside (QMP) when QEMU can, else from inside the guest's session (QEMU can't
        dump a virgl GL scanout on some displays: "no surface"). fmt: QEMU's png or ppm (the
        guest's own is a PNG whichever)."""
        out.parent.mkdir(parents=True, exist_ok=True)
        try:
            qmp.command(str(self.g.qmp), "screendump", {"filename": str(out), "format": fmt})
            if out.exists() and out.stat().st_size > 0:
                return True
        except (OSError, RuntimeError):
            pass
        if self.g.windows:
            return False
        script = r'''. ~/.cache/wjtest/session.env 2>/dev/null; f=${XDG_RUNTIME_DIR:-/tmp}/wjtest-shot.png
    case "$XDG_SESSION_TYPE:$XDG_CURRENT_DESKTOP" in
      wayland:*GNOME*) gdbus call --session --dest org.wjtest.Shell --object-path /org/wjtest/Shell \
                         --method org.wjtest.Shell.Screenshot 0 0 0 0 "$f" >/dev/null ;;
      wayland:*) spectacle --background --nonotify --fullscreen --output "$f" >/dev/null 2>&1 ;;
      *) import -silent -window root "$f" ;;
    esac && cat "$f" && rm -f "$f"'''
        with open(out, "wb") as f:
            rc = self.ssh(script, stdout=f).returncode
        return rc == 0 and out.stat().st_size > 0
