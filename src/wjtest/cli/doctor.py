"""wjtest doctor / storage / clean."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

from .. import config
from ..host import hostos
from .. import ui, util
from ..providers.container import TARGETS

# On macOS, what to `brew install` for each missing piece (doctor prints one line at the end).
BREW = {"docker": "colima docker", "qemu": "qemu", "swtpm": "swtpm", "xorriso": "xorriso", "rsync": "rsync",
        "vnc": "--cask tigervnc-viewer"}
# What Homebrew's wjtest formula depends on: there already, unless this shell's PATH lacks Homebrew's.
FORMULA_DEPS = {"qemu", "swtpm", "xorriso", "rsync"}


def install_kind(pkg: Path | None = None) -> tuple[str, str]:
    """How this wjtest was installed, and how to upgrade it: (what, command)."""
    from .. import PACKAGE_DIR
    pkg = pkg or PACKAGE_DIR
    if hostos.brew_wjtest(pkg):
        return "with Homebrew", "brew upgrade wjtest"
    repo = pkg.parent.parent
    if (repo / "pyproject.toml").is_file() and (repo / "PROJECT.txt").is_file():
        return f"from the checkout in {repo}", "git pull, then wjtest dev reload"
    parts = [p.lower() for p in pkg.parts]
    if any(parts[i:i + 2] == ["uv", "tools"] for i in range(len(parts))):
        return "as a uv tool (the install script)", "run the install script again"
    return f"with pip ({pkg})", "pip install --upgrade wjtest, in the environment it's in"


def commands_on_path(name: str = "wjtest") -> list[str]:
    """Every `wjtest` command on PATH, in PATH's order, one per file they lead to."""
    seen, out = set(), []
    exts = [""] + (os.environ.get("PATHEXT", ".EXE;.BAT;.CMD").lower().split(";") if hostos.WINDOWS else [])
    for d in os.environ.get("PATH", "").split(os.pathsep):
        for ext in exts:
            f = os.path.join(d, name + ext)
            if d and os.path.isfile(f) and os.access(f, os.X_OK):
                real = os.path.realpath(f)
                if real not in seen:
                    seen.add(real)
                    out.append(f)
                break
    return out


def this_install() -> None:
    from .. import __version__
    what, upgrade = install_kind()
    ui.ok(f"wjtest {__version__}, installed {what}: upgrade with {upgrade}")
    cmds = commands_on_path()
    if len(cmds) > 1:
        ui.meh(f"{len(cmds)} wjtest commands on PATH; the first is the one that runs: {', '.join(cmds)}. "
               "Remove the ones not used (Homebrew's: brew uninstall wjtest; the install script's: "
               "uv tool uninstall wjtest)")


def doctor(layout: config.Layout) -> int:
    fail = False
    brew: list[str] = []                     # macOS: Homebrew packages to suggest
    feats = config.features()
    ui.heading("This computer")
    this_install()
    if feats != set(config.FEATURES):
        ui.ok(f"used for: {', '.join(f for f in config.FEATURES if f in feats)} ([host] features in "
              f"{config.config_dir() / 'config.toml'}); the rest isn't checked")
    if hostos.wsl():
        fail = wsl_checks(layout) or fail
    if hostos.WINDOWS:
        windows_host()
    ui.heading("Containers")
    e = util.engine()
    if "containers" not in feats:
        ui.log("not used here")
    elif e:
        ui.ok(f"{e}: {subprocess.run([e, '--version'], capture_output=True, text=True).stdout.splitlines()[0]}")
        if hostos.MACOS:
            engine_vm(e)
    else:
        if util.have("docker") or util.have("podman"):
            ui.bad("docker/podman installed but not usable by this user" +
                   (" (is its VM running? colima start)" if hostos.MACOS else " (docker group? podman setup?)"))
        elif hostos.MACOS and not hostos.hvf_available():
            # Containers on a Mac run in a Linux VM (Colima), which needs the Hypervisor framework.
            ui.bad("no docker or podman, and none can run here: containers on a Mac run in a Linux VM (Colima), "
                   "and this Mac can't run VMs (see Virtual machines)")
        else:
            ui.bad("neither docker nor podman found" + (" (Colima: brew install colima docker; colima start)"
                                                       if hostos.MACOS else ""))
            brew.append(BREW["docker"])
        fail = True

    ui.heading("Virtual machines")
    kvm = Path("/dev/kvm")
    if "vms" not in feats:
        ui.log("not used here")
        fail = tools_and_storage(layout, feats, brew, fail)
        return finish(fail, brew)
    if hostos.MACOS:
        if hostos.hvf_available():
            ui.ok("HVF: Apple's Hypervisor framework is available")
        else:
            no_hvf()                           # QEMU still runs them, emulated: checked on below
        if hostos.hvf_available() and hostos.host_arch() == "aarch64":
            ui.ok("Apple Silicon: arm64 guests run natively; x86_64 machines only emulated (lease … --emulated)")
    elif hostos.WINDOWS:
        fail = windows_accel() or fail
    elif kvm.exists() and os.access(kvm, os.R_OK | os.W_OK):
        ui.ok("KVM: /dev/kvm is usable")
    elif kvm.exists():
        ui.bad("KVM: /dev/kvm exists but this user cannot use it (add to group kvm)")
        fail = True
    elif hostos.wsl():
        ui.bad("KVM: no /dev/kvm in WSL (nestedVirtualization=true under [wsl2] in "
               "%UserProfile%\\.wslconfig, then wsl --shutdown; needs Windows 11)")
        fail = True
    else:
        ui.bad("KVM: no /dev/kvm (virtualisation disabled in firmware, or kvm module not loaded)")
        fail = True
    if util.have("qemu-system-x86_64"):
        ver = subprocess.run(["qemu-system-x86_64", "--version"], capture_output=True, text=True).stdout
        ui.ok(f"QEMU: {ver.splitlines()[0]}")
        devs = subprocess.run(["qemu-system-x86_64", "-device", "help"], capture_output=True, text=True).stdout
        if "virtio-vga-gl" in devs:
            ui.ok("QEMU: virtio-vga-gl (guest OpenGL through virgl)")
        elif hostos.MACOS or hostos.WINDOWS:
            ui.meh(f"QEMU: no virgl on {'macOS' if hostos.MACOS else 'Windows'}; guests use software OpenGL")
        else:
            ui.meh("QEMU: no virtio-vga-gl; guests fall back to software OpenGL (install the QEMU OpenGL modules)")
        ad = " ".join(subprocess.run(["qemu-system-x86_64", "-audiodev", "help"], capture_output=True,
                                     text=True).stdout.split())
        if hostos.MACOS:
            if "coreaudio" in ad:
                ui.ok("QEMU: CoreAudio")
            else:
                ui.meh("QEMU: no CoreAudio backend; guests will be silent")
        elif hostos.WINDOWS:
            if "dsound" in ad:
                ui.ok("QEMU: DirectSound audio")
            else:
                ui.meh("QEMU: no DirectSound backend; guests will be silent")
        elif "pipewire" in ad:
            ui.ok("QEMU: PipeWire audio")
        elif " pa " in f" {ad} ":
            ui.meh("QEMU: no PipeWire audio; PulseAudio will be used")
        else:
            ui.meh("QEMU: no PipeWire/PulseAudio audio backend; guests will be silent")
    else:
        ui.bad("QEMU: qemu-system-x86_64 not found")
        brew.append(BREW["qemu"])
        fail = True
    qi = util.qemu_img()
    if qi:
        v = subprocess.run([qi, "--version"], capture_output=True, text=True).stdout.split()
        ui.ok(f"qemu-img: {qi} ({v[2] if len(v) > 2 else '?'})")
    else:
        ui.bad("qemu-img not found")
        fail = True
    if hostos.host_arch() == "aarch64":
        # arm64 guests: their own QEMU and UEFI firmware.
        if util.have("qemu-system-aarch64"):
            ui.ok("QEMU: qemu-system-aarch64 (arm64 guests)")
        else:
            ui.bad("QEMU: qemu-system-aarch64 not found (arm64 guests)")
            fail = True
        aav = util.first_file(util.AAVMF_CODE)
        if aav and util.first_file(util.AAVMF_VARS):
            ui.ok(f"arm64 UEFI firmware: {aav}")
        else:
            ui.bad("arm64 UEFI firmware not found (AAVMF / qemu-efi-aarch64; Homebrew's qemu has it)")
            fail = True
    ovmf = util.first_file(util.OVMF_ANY)
    if ovmf:
        ui.ok(f"UEFI firmware: {ovmf}")
    else:
        ui.bad("UEFI firmware (OVMF) not found" + (" (it comes with Homebrew's qemu)" if hostos.MACOS else ""))
        fail = True
    iso = util.iso_tool()
    if iso:
        ui.ok(f"cloud-init seed: {iso}")
    else:
        ui.bad("no ISO tool for cloud-init seeds (genisoimage, xorriso or cloud-localds)")
        brew.append(BREW["xorriso"])
        fail = True
    v = util.vnc_viewer()
    if v == "open":
        ui.ok("VNC viewer: macOS's Screen Sharing (open vnc://; TigerVNC.app is used when installed)")
    elif v:
        ui.ok(f"VNC viewer: {v} (for wjtest test --watch)")
    else:
        ui.meh("no VNC viewer (" + ("TigerVNC, TightVNC, RealVNC or UltraVNC's" if hostos.WINDOWS else
                                       "vncviewer, remmina, ...") + "): wjtest test --watch cannot open one")

    ui.heading("Windows guest")
    if hostos.WINDOWS:
        # swtpm doesn't run on Windows, and QEMU's tpm-emulator needs it.
        ui.meh("no TPM for guests on a Windows host (no swtpm here): Windows 11 guests run on Linux nodes "
               "or a node inside WSL2 (docs/windows-node.md)")
    elif util.have("swtpm"):
        ver = subprocess.run(["swtpm", "--version"], capture_output=True, text=True).stdout.splitlines()
        ui.ok(f"swtpm: {ver[0].split(',')[0] if ver else ''}")
    else:
        ui.meh("no swtpm: the Windows guest needs a TPM (" +
               ("brew install swtpm)" if hostos.MACOS else "apt install swtpm swtpm-tools)"))
        brew.append(BREW["swtpm"])
    sc, sv = util.first_file(util.OVMF_SECURE_CODE), util.first_file(util.OVMF_SECURE_VARS)
    if sc and sv:
        ui.ok(f"Secure Boot firmware: {sc}, {sv}")
    else:
        ui.meh("no Secure Boot OVMF firmware (OVMF_CODE*.secboot.fd, OVMF_VARS*.ms.fd) for the Windows guest")
    free = util.free_gb(layout.root)
    if free < 40:
        ui.meh(f"{free} GiB free: the Windows guest needs about 40 GiB (WJTEST_HOME moves wjtest's storage)")

    fail = tools_and_storage(layout, feats, brew, fail)
    return finish(fail, brew)


def tools_and_storage(layout: config.Layout, feats: set[str], brew: list[str], fail: bool) -> bool:
    """The tools every use needs, and room for WJTEST_HOME (much less without VMs)."""
    ui.heading("Tools")
    for t in ("ssh", "ssh-keygen", "scp", "rsync", "curl", "python3"):
        if t == "python3" and hostos.WINDOWS:
            ui.ok(f"python: {sys.executable}")         # python.exe there, no python3 command
            continue
        if t == "rsync" and hostos.WINDOWS and not util.have(t):
            ui.meh("no rsync (Windows has none): deploying to VMs and copying runs' results need it "
                   "; containers and remote computers' VMs don't")
            continue
        if t == "rsync" and hostos.MACOS and util.have(t) and not hostos.real_rsync():
            ui.bad("rsync is macOS's openrsync, which lacks options wjtest's deploy uses (brew install rsync)")
            brew.append(BREW["rsync"])
            fail = True
        elif util.have(t):
            ui.ok(t)
        else:
            ui.bad(f"{t} not found")
            fail = True
    # Optional: the reports' PDF (docs/reports.md); without one, reports are HTML.
    from ..reporting import pdf
    eng = pdf.engines()
    if eng:
        ui.ok(f"PDF reports: {eng[0][0]}" + (f" ({Path(eng[0][1]).name})" if eng[0][1] != "module" else ""))
    else:
        how = ("brew install weasyprint, or Chromium" if hostos.brew_wjtest() else
               "pip install 'wjtest[pdf]', the weasyprint package, or Chromium")
        ui.meh(f"no PDF engine: reports are HTML only ({how})")
    if hostos.MACOS:
        if util.have("swiftc"):
            ui.ok("swiftc (the Command Line Tools; for macOS guests)")
        else:
            ui.meh("no swiftc: macOS guests will need the Command Line Tools (xcode-select --install)")
        # macOS guests run in this user's desktop session; a locked one locks its keybag, and
        # leases can't be saved or restored (they boot).
        locked = hostos.session_locked()
        if locked:
            ui.meh("this user's desktop session is locked: macOS leases boot instead of restoring a saved state. "
                   "Unlock it, and in it set System Settings › Lock Screen › \"Require password after screen saver "
                   "begins or display is turned off\" to Never")
        elif locked is False:
            ui.ok("desktop session unlocked (macOS leases can be saved and restored)")

    if "physical" in feats:
        from ..catalog import machines
        ui.heading("Physical machines")
        names = [n for n in machines.names() if machines.is_physical(n)]
        if names:
            ui.ok(f"{', '.join(names)} (wjtest physical test <name>: whether wjtest gets in, what checks lack)")
        else:
            ui.log("none yet (wjtest physical enable: this computer)")

    ui.heading("Storage")
    free = util.free_gb(layout.root)
    where = str(layout.root) if layout.root.is_dir() else f"{layout.root} (not created yet)"
    win = hostos.wsl_windows_free_gb() if hostos.wsl() else None
    if win and win[1] < free:
        # WSL's virtual disk says it has room; the Windows drive under it is the real limit.
        ui.log(f"WSL's disk shows {free} GiB free, but it grows into the Windows drive ({win[0]}), "
               f"which has {win[1]} GiB: counted below")
        free = win[1]
    if "vms" not in feats:
        # Runs' logs and records only: no images or disks here.
        if free >= 2:
            ui.ok(f"{free} GiB free for {where}")
        else:
            ui.bad(f"{free} GiB free for {where}: runs' logs and records need a little room")
            fail = True
    elif free >= 40:
        ui.ok(f"{free} GiB free for {where}")
    elif free >= 20:
        ui.meh(f"{free} GiB free for {where}: enough for containers and one or two guests")
    else:
        ui.bad(f"{free} GiB free for {where}: guests need about 20-40 GiB (WJTEST_HOME moves it)")
        fail = True
    if layout.root.is_dir():
        ui.ok(f"in use: {util.du(layout.root)}")

    network(layout)
    return fail


WSLCONFIG = "%UserProfile%\\.wslconfig"


def wsl_checks(layout: config.Layout) -> bool:
    """Inside WSL: what a wjtest node there needs. True when something
    required is missing."""
    ui.heading("WSL")
    if hostos.wsl() == 1:
        ui.bad("WSL 1: no KVM and no systemd; wjtest needs WSL2 (wsl --set-version <distro> 2)")
        return True
    fail = False
    ui.ok("WSL2: wjtest runs here as on Linux; its VMs live inside WSL's own VM")
    mode = hostos.wsl_networking()
    if mode == "mirrored":
        ui.ok("networking: mirrored (other computers reach wjtest on the Windows computer's addresses)")
    elif mode:
        ui.meh(f"networking: {mode}: other computers can't reach a node here "
               f"(networkingMode=mirrored under [wsl2] in {WSLCONFIG}, then wsl --shutdown)")
    else:
        ui.meh(f"networking: unknown (no wslinfo); mirrored is needed for a node ({WSLCONFIG})")
    init = hostos.init_name()
    if init == "systemd":
        ui.ok("systemd: running (wjtestd can run as a service)")
    else:
        ui.meh("systemd: not running, so no wjtestd service or node "
               "([boot] systemd=true in /etc/wsl.conf, then wsl --shutdown)")
    gb = hostos.mem_total_mb() / 1024
    ui.ok(f"memory: {gb:.0f} GiB in WSL's VM, which all of wjtest's VMs share "
          f"(memory= under [wsl2] in {WSLCONFIG}; by default half the computer's)")
    from ..daemon.server import ENROL_PORT, node_config
    from ..sharing import identity
    listen = str(node_config().get("listen") or "")
    if listen:
        ports = [identity.split_address(listen, 7311)[1], int(node_config().get("enrol_port") or ENROL_PORT)]
        rules = hostos.hyperv_rules()
        shut = [p for p in ports if rules is not None and not hostos.hyperv_allows(rules, p)]
        if rules is None:
            ui.meh("Hyper-V firewall: couldn't ask Windows (interop off?); other computers need an inbound rule "
                   "for WSL (docs/windows-node.md)")
        elif shut:
            ui.meh(f"Hyper-V firewall: nothing lets other computers in on {', '.join(map(str, shut))}; once, in an "
                   "elevated PowerShell on Windows: New-NetFirewallHyperVRule -Name wjtest -DisplayName wjtest "
                   f"-Direction Inbound -VMCreatorId '{hostos.WSL_VM_CREATOR}' -Protocol TCP "
                   f"-LocalPorts {','.join(map(str, ports))}")
        else:
            names = sorted({hostos.hyperv_allows(rules, p) for p in ports})
            ui.ok(f"Hyper-V firewall: {', '.join(map(str, ports))} let in (rule {', '.join(names)})")
    if hostos.on_windows_drive(layout.root):
        ui.bad(f"storage: {layout.root} is on a Windows drive (9P: very slow for VM disks); "
               f"keep WJTEST_HOME on the Linux side (~/.local/share/wjtest)")
        fail = True
    return fail


def windows_accel() -> bool:
    """Windows: WHPX, QEMU's accelerator there. True when it's missing."""
    if not hostos.whpx_available():
        ui.bad("WHPX: the Windows Hypervisor Platform is off. As an admin: Enable-WindowsOptionalFeature "
               "-Online -FeatureName HypervisorPlatform, then restart (virtualization must be on in the firmware)")
        return True
    why = hostos.probe_accel("whpx") if util.have("qemu-system-x86_64") else None
    if why:
        ui.bad(f"WHPX: the Hypervisor Platform is on, but QEMU won't start with it: {why}")
        return True
    ui.ok("WHPX: the Windows Hypervisor Platform is on" + (" and QEMU starts with it" if why == "" else ""))
    return False


def windows_host() -> None:
    """Windows' own settings that matter to wjtest."""
    ui.heading("Windows")
    lp = hostos.long_paths_enabled()
    if lp:
        ui.ok("long paths on (past 260 characters)")
    else:
        ui.meh("long paths off: deep paths fail in some tools. As an admin: New-ItemProperty "
               "HKLM:\\SYSTEM\\CurrentControlSet\\Control\\FileSystem -Name LongPathsEnabled -Value 1 "
               "-PropertyType DWORD -Force")
    ui.meh(f"Microsoft Defender scans VM disks on every write, which is slow: consider an exclusion for "
           f"{config.home()} (Windows Security › Virus & threat protection › Exclusions; wjtest won't change it)")


def no_hvf() -> None:
    """macOS without Apple's Hypervisor framework (a macOS VM, above all): QEMU's VMs run
    emulated (TCG), correct but many times slower; no Apple Virt, nor Colima's containers."""
    why = ("this Mac is a virtual machine itself, so Apple's Hypervisor framework isn't there"
           if hostos.mac_is_vm() else "Apple's Hypervisor framework isn't available")
    ui.meh(f"HVF: {why} (kern.hv_support is 0). QEMU runs VMs emulated here: correct, but many times "
           "slower. macOS VMs (Apple Virt) and Colima's containers can't run.")
    print("    Not testing in VMs here? wjtest settings engines.qemu off; wjtest settings engines.applevirt off; "
          "wjtest settings engines.docker off")


def finish(fail: bool, brew: list[str]) -> int:
    if brew and hostos.MACOS and hostos.brew_wjtest():
        # Homebrew's wjtest brought these: missing means this shell doesn't have Homebrew's PATH.
        came = [x for x in dict.fromkeys(brew) if x in FORMULA_DEPS]
        if came:
            print()
            ui.log(f"{' '.join(came)} came with wjtest's formula: this shell's PATH lacks Homebrew's "
                   "(eval \"$(brew shellenv)\"), or reinstall them: brew reinstall " + " ".join(came))
            brew = [x for x in brew if x not in FORMULA_DEPS]
    if brew and hostos.MACOS:
        print()
        formulae = " ".join(dict.fromkeys(x for x in brew if not x.startswith("--")))
        casks = " ".join(dict.fromkeys(x.split()[1] for x in brew if x.startswith("--cask")))
        # Homebrew's own places too: an SSH shell often hasn't its PATH (brew shellenv).
        if not (util.have("brew") or any(Path(p).exists() for p in ("/opt/homebrew/bin/brew", "/usr/local/bin/brew"))):
            ui.log("to install what's missing: Homebrew first (it isn't installed: https://brew.sh), then")
            ui.log(f"  brew install {formulae}" if formulae else f"  brew install --cask {casks}")
            if formulae and casks:
                ui.log(f"  brew install --cask {casks}")
        else:
            if formulae:
                ui.log(f"to install what's missing: brew install {formulae}")
            if casks:
                ui.log(f"and: brew install --cask {casks}")
    if fail:
        print()
        ui.die("some requirements are missing (✗ above)")
    print()
    ui.log("ready")
    return 0


def engine_vm(e: str) -> None:
    """macOS: containers run in a Linux VM (Colima, Docker Desktop, Podman machine): its size,
    and whether this directory (a project's) is shared into it."""
    info = subprocess.run([e, "info", "--format", "{{.Name}}|{{.NCPU}}|{{.MemTotal}}|{{.Architecture}}"],
                          capture_output=True, text=True).stdout.strip().split("|")
    if len(info) == 4 and info[1].isdigit() and info[2].isdigit():
        name, cpus, mem_gib, arch = info[0], int(info[1]), int(info[2]) / 1024 ** 3, info[3]
        text = f"its VM ({name}): {cpus} CPUs, {mem_gib:.1f} GiB, {arch}"
        if cpus < 4 or mem_gib < 5.5:
            ui.meh(text + ": the desktop targets want 4 CPUs and 6 GiB (colima start --cpu 4 --memory 8)")
        else:
            ui.ok(text)
    mounts = hostos.colima_mounts()
    if mounts is not None:
        here = os.path.realpath(os.getcwd())
        if not any(here == m or here.startswith(m.rstrip("/") + "/") for m in mounts):
            ui.meh(f"{here} isn't shared into Colima's VM ({', '.join(mounts) or 'nothing'}): containers won't "
                   f"see a project here (colima start --mount {here}:w)")


def storage(layout: config.Layout) -> None:
    if not layout.root.is_dir():
        print(f"{layout.root}: not created yet")
        return
    print(f"{layout.root} ({util.free_gb(layout.root)} GiB free on its disk)")
    for d in ("downloads", "images", "instances", "layers", "caches", "state", "identity"):
        p = layout.root / d
        if p.is_dir():
            print(f"  {d:<10} {util.du(p)}")
            if d in ("images", "instances"):
                for g in sorted(p.iterdir()):
                    if g.is_dir():
                        print(f"    {g.name:<20} {util.du(g)}")
    e = util.engine()
    if e:
        out = subprocess.run([e, "images", "--format", "{{.Repository}}:{{.Tag}} {{.Size}}"], capture_output=True,
                             text=True).stdout
        imgs = [ln for ln in out.splitlines() if ln.startswith("wjtest-")]
        if imgs:
            print(f"  container images ({e}):")
            for ln in imgs:
                print(f"    {ln}")


def clean(layout: config.Layout, everything: bool) -> None:
    """Removes downloads (and with --all the container images). Projects' results and builds
    are theirs (<project>/.wjtest/), not wjtest's to clean."""
    if not layout.root.is_dir():
        print("nothing to clean")
        return
    ui.log("removing downloads (provisioned guests keep working)")
    shutil.rmtree(layout.downloads, ignore_errors=True)
    if everything:
        ui.log("removing the container images")
        e = util.engine()
        if e:
            for t in TARGETS:
                subprocess.run([e, "rmi", f"wjtest-{t}"], capture_output=True)
    layout.init()
    storage(layout)


# ---- network exposure -------------------------------------------------

def listening() -> list[tuple[str, str, int]] | None:
    """[(tcp|udp, address, port)] of every listening socket (ss, netstat on macOS); None
    without the tool."""
    from ..host import hostos
    return hostos.listening()


# macOS's own services, named instead of "not wjtest's".
MACOS_SERVICES = {("udp", 5353): "Bonjour (mDNS)", ("tcp", 88): "Kerberos (Screen Sharing, file sharing)",
                  ("udp", 88): "Kerberos (Screen Sharing, file sharing)", ("tcp", 3283): "Apple Remote Desktop",
                  ("udp", 3283): "Apple Remote Desktop", ("udp", 137): "NetBIOS (file sharing)",
                  ("udp", 138): "NetBIOS (file sharing)", ("tcp", 445): "file sharing (SMB)",
                  ("tcp", 548): "file sharing (AFP)", ("tcp", 7000): "AirPlay Receiver",
                  ("tcp", 5000): "AirPlay Receiver"}


# Windows' own services, named instead of "not wjtest's" (as macOS's are).
WINDOWS_SERVICES = {("tcp", 135): "RPC endpoint mapper", ("tcp", 139): "NetBIOS (file sharing)",
                    ("tcp", 445): "file sharing (SMB)", ("tcp", 5040): "Connected Devices Platform",
                    ("tcp", 5357): "Web Services for Devices (network discovery)",
                    ("tcp", 7680): "Delivery Optimization (Windows Update from peers)",
                    ("udp", 137): "NetBIOS (file sharing)", ("udp", 138): "NetBIOS (file sharing)",
                    ("udp", 1900): "SSDP (network discovery)", ("udp", 3702): "WS-Discovery (network discovery)",
                    ("udp", 5050): "Connected Devices Platform", ("udp", 5353): "mDNS", ("udp", 5355): "LLMNR",
                    ("udp", 546): "DHCPv6 client"}


def screen_relayed() -> bool:
    """macOS: node install --screen's pf rule is in place (Screen Sharing reachable only locally)."""
    from ..sharing.nodemac import PF_DAEMON, PF_RULES
    return PF_DAEMON.exists() and PF_RULES.exists()


def is_loopback(addr: str) -> bool:
    a = addr.strip("[]").split("%")[0]
    return a.startswith("127.") or a in ("::1", "localhost") or a.startswith("::ffff:127.")


# WSL's DNS proxy (DNS tunneling, on by default): an address on WSL's lo, not on the network.
WSL_DNS = "10.255.255.254"


def exposure(sockets: list[tuple[str, str, int]], wjtest_ports: dict[int, str]) -> list[tuple[str, str]]:
    """Each socket reachable from the network, judged: [(ok|bad|meh, text)]. Loopback is fine;
    wjtest's own ports are fine; VNC must never be reachable; anything else is a warning."""
    out = []
    seen = set()
    for proto, addr, port in sockets:
        if is_loopback(addr) or (proto, port) in seen:
            continue
        if addr == WSL_DNS and port == 53 and hostos.wsl():
            continue                           # WSL's own DNS proxy, on lo
        seen.add((proto, port))
        where = f"{proto} {addr}:{port}"
        mac = MACOS_SERVICES.get((proto, port)) if hostos.MACOS else None
        win = WINDOWS_SERVICES.get((proto, port)) if hostos.WINDOWS else None
        if (hostos.MACOS or hostos.WINDOWS) and proto == "udp" and port >= 49152:
            continue                           # a client's socket on an ephemeral port, not a service
        if hostos.WINDOWS and proto == "tcp" and 49664 <= port <= 49699:
            win = "RPC (Windows' own services, dynamic ports)"
        if proto == "tcp" and port in wjtest_ports:
            out.append(("ok", f"{where}: {wjtest_ports[port]}"))
        elif hostos.MACOS and proto == "tcp" and port in (5900, 3283) and screen_relayed():
            out.append(("ok", f"{where}: macOS's {'Screen Sharing' if port == 5900 else 'Apple Remote Desktop'}, "
                              "kept off the network by wjtest's pf rule (the UI's Screen page relays it)"))
        elif proto == "tcp" and 5900 <= port <= 5999:
            out.append(("bad", f"{where}: looks like VNC, reachable from the network. Host VNC must listen on "
                               "127.0.0.1 only (wjtest relays it)" +
                        ("; on macOS port 5900 is Screen Sharing (System Settings > General > Sharing)"
                         if hostos.MACOS and port == 5900 else "")))
        elif mac:
            out.append(("meh", f"{where}: macOS's {mac}; turn it off on a node if it isn't needed"))
        elif win:
            out.append(("meh", f"{where}: Windows' {win}; firewall it on a node if it isn't needed"))
        elif proto == "tcp" and port == 5800:
            out.append(("bad", f"{where}: looks like a VNC server's web viewer (TightVNC's), reachable from the "
                               "network. Turn it off (TightVNC: AcceptHttpConnections = 0)"))
        elif proto == "tcp" and port == 22:
            out.append(("meh", f"{where}: SSH. Fine for admins if key-only and firewalled to admin machines "
                               "or a VPN"))
        else:
            out.append(("meh", f"{where}: not wjtest's; close it or firewall it (default-deny inbound)"))
    return out


def network(layout: config.Layout) -> None:
    from ..daemon.server import ENROL_PORT, LISTEN_PORT, node_config
    from ..sharing import identity
    ui.heading("Network exposure")
    cfg = node_config()
    listen = os.environ.get("WJTEST_LISTEN") or str(cfg.get("listen") or "")
    ports: dict[int, str] = {}
    if listen:
        ports[identity.split_address(listen, LISTEN_PORT)[1]] = "wjtest's network port (mutual TLS)"
        ports[int(cfg.get("enrol_port") or ENROL_PORT)] = "wjtest's enrolment port (only while an invite is pending)"
        ui.ok(f"this is a node: wjtestd listens on {listen}")
    socks = listening()
    if socks is None:
        ui.meh("no `netstat`: can't list listening sockets" if sys.platform == "darwin"
               else "no `ss`: can't list listening sockets")
        return
    found = exposure(socks, ports)
    if not found:
        ui.ok("nothing listens beyond this machine (loopback only)")
    for kind, text in found:
        {"ok": ui.ok, "bad": ui.bad, "meh": ui.meh}[kind](text)
