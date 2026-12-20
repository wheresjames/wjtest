"""What this computer can run tests on, per engine, for the Machines page's sections (the web UI):
Apple Virt, QEMU, Docker and physical machines. Each says whether it's usable here and, when it
isn't, why and what to do: the commands for this system (copied from the page; nothing here
runs sudo), or on a Mac an install with Homebrew that wjtestd runs as a job (`wjtest doctor
install qemu|docker`). The same checks as `wjtest doctor`.

    report() -> [{"id", "label", "feature", "enabled", "state", "summary", "commands", "link",
                  "install", "notes", "steps", ...}]

steps, where an engine needs things in an order (a Mac: Hypervisor framework, Homebrew, then the
engine): a checklist, [{"label", "ok", "detail", "commands", "install", "link"}], each with how to
get it. The page shows what's done, and how to do the first thing that isn't.

state: ok | missing (not installed) | no-access (installed, this account can't use it) |
not-running (its service or VM is stopped) | unsupported (can't run on this computer).
enabled: whether [host] features has it (off: its page says how to turn it on).
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

from .. import config
from ..host import hostos
from .. import util

DOCKER_LINK = "https://docs.docker.com/engine/install/"
COLIMA_LINK = "https://github.com/abiosoft/colima"
QEMU_LINK = "https://www.qemu.org/download/"
APPLE_LINK = "https://developer.apple.com/documentation/virtualization"


def os_family() -> str:
    """apt | dnf | zypper | pacman | "" (this Linux's package manager), from /etc/os-release."""
    try:
        text = Path("/etc/os-release").read_text()
    except OSError:
        return ""
    ids = set()
    for line in text.splitlines():
        k, _, v = line.partition("=")
        if k in ("ID", "ID_LIKE"):
            ids |= set(v.strip().strip('"').split())
    if ids & {"debian", "ubuntu", "raspbian"}:
        return "apt"
    if ids & {"fedora", "rhel", "centos"}:
        return "dnf"
    if ids & {"opensuse", "suse", "opensuse-leap", "opensuse-tumbleweed"}:
        return "zypper"
    if ids & {"arch"}:
        return "pacman"
    return ""


def of_guest(g) -> str:
    """The engine a machine runs on: physical, applevirt (macOS) or qemu."""
    return "physical" if g.physical else "applevirt" if g.macos else "qemu"


def off_text(eid: str) -> str:
    label = config.ENGINE_LABELS.get(eid, eid)
    if eid == "devices":
        return "Devices are turned off on this computer (Machines › Physical, Devices; or wjtest settings engines.devices on)"
    return f"{label} is turned off on this computer (the switch beside Machines › {label}'s title, " \
           f"or wjtest settings engines.{eid} on)"


def refuse_off(eid: str) -> None:
    """Stops here when the engine is turned off ([engines]): from the CLI, a job or the daemon."""
    if config.engine_mode(eid) == "off":
        from .. import ui
        ui.die(off_text(eid))


def _row(id_: str, label: str, feature: str | None, **kw) -> dict:
    mode = config.engine_mode(id_)
    out = {"id": id_, "label": label, "feature": feature, "enabled": mode != "off", "mode": mode,
           "state": "ok", "summary": "", "commands": [], "link": "", "install": None, "notes": [], "steps": []}
    out.update(kw)
    return out


def _step(label: str, ok: bool, detail: str = "", commands: list[str] | None = None,
          install: dict | None = None, link: str = "", warn: bool = False) -> dict:
    """warn: not ok, but nothing waits on it (it runs, less well): marked, and passed over."""
    return {"label": label, "ok": ok, "detail": detail, "commands": commands or [], "install": install,
            "link": link, "warn": warn}


def _checklist(r: dict, steps: list[dict], state: str, summary: str) -> dict:
    """An engine row from its steps: ok when all are; else state and summary, the commands of
    the first undone step (the one to do now) and its install button."""
    r["steps"] = steps
    if state == "unsupported":
        r["notes"] = []                          # how it would run here: moot
    todo = next((x for x in steps if not x["ok"] and not x["warn"]), None)
    if todo:
        r.update(state=state, summary=summary, commands=todo["commands"], install=todo["install"])
    return r


# ---- a Mac: the Hypervisor framework, and Homebrew ------------------------------------------------

BREW_LINK = "https://brew.sh"
BREW_INSTALL = '/bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"'


def no_hvf() -> str:
    """Why this Mac can't run VMs; "" when it can (Apple's Hypervisor framework is there)."""
    if hostos.hvf_available():
        return ""
    return ("this Mac is a virtual machine itself, and macOS doesn't offer VMs inside one"
            if hostos.mac_is_vm() else "Apple's Hypervisor framework isn't available (kern.hv_support is 0)")


def hvf_step(for_what: str) -> dict:
    """Whether this Mac can run VMs at all (Apple's Hypervisor framework): for_what needs it."""
    why = no_hvf()
    if not why:
        return _step("Apple's Hypervisor framework", True, "this Mac can run VMs")
    return _step("Apple's Hypervisor framework", False, f"{for_what} needs it, and nothing to install fixes "
                 "that. This Mac can still use other computers' machines (pair with them), and test on its "
                 "own desktop (Physical)")


def brew_step() -> dict:
    """Homebrew: installed, or how (its installer asks for this account's password; on Apple
    silicon it goes in /opt/homebrew, which a shell finds after `brew shellenv`)."""
    bp = hostos.brew_prefix()
    if bp:
        return _step("Homebrew", True, f"in {bp}")
    cmds = [BREW_INSTALL]
    if hostos.host_arch() == "aarch64":
        cmds.append("echo 'eval \"$(/opt/homebrew/bin/brew shellenv)\"' >> ~/.zprofile; "
                    "eval \"$(/opt/homebrew/bin/brew shellenv)\"")
    return _step("Homebrew", False, "the Mac's package manager: it installs the rest. Its installer asks for "
                 "this account's password (an admin's)", cmds, link=BREW_LINK)


# ---- QEMU ---------------------------------------------------------------------------------------

QEMU_PACKAGES = {
    "apt": {"x86_64": "qemu-system-x86 qemu-utils ovmf xorriso", "aarch64": "qemu-system-arm qemu-utils qemu-efi-aarch64 xorriso"},
    "dnf": {"x86_64": "qemu-kvm qemu-img edk2-ovmf xorriso", "aarch64": "qemu-kvm qemu-img edk2-aarch64 xorriso"},
    "zypper": {"x86_64": "qemu-x86 qemu-tools qemu-ovmf-x86_64 xorriso", "aarch64": "qemu-arm qemu-tools qemu-uefi-aarch64 xorriso"},
    "pacman": {"x86_64": "qemu-full edk2-ovmf libisoburn", "aarch64": "qemu-full edk2-aarch64 libisoburn"},
}
PM_INSTALL = {"apt": "sudo apt install", "dnf": "sudo dnf install", "zypper": "sudo zypper install",
              "pacman": "sudo pacman -S"}


def qemu() -> dict:
    arch = hostos.host_arch()
    native = "qemu-system-aarch64" if arch == "aarch64" else "qemu-system-x86_64"
    notes = []
    if arch == "aarch64":
        notes.append("arm64 machines run at full speed here; x86_64 ones only emulated (correct, but many times slower)")
    mem_gib = hostos.mem_total_mb() / 1024
    if mem_gib < 7:
        notes.append(f"{mem_gib:.0f} GiB of memory: room for one small VM at a time")
    r = _row("qemu", "QEMU", "vms", notes=notes, link=QEMU_LINK)
    if hostos.MACOS:
        return mac_qemu(r, native)
    if hostos.WINDOWS:
        return windows_qemu(r, native)
    if not Path("/proc").is_dir():
        return {**r, "state": "unsupported", "summary": "VMs run on Linux and macOS computers"}
    pm = os_family()
    kvm = Path("/dev/kvm")
    pkgs = QEMU_PACKAGES.get(pm, {}).get(arch)
    have = util.have(native)
    usable = kvm.exists() and os.access(kvm, os.R_OK | os.W_OK)
    steps = [
        _step("Hardware virtualization (KVM)", kvm.exists(), "/dev/kvm is there" if kvm.exists() else
              "no /dev/kvm: virtualization is off in the firmware (BIOS/UEFI), or the kvm module isn't loaded. "
              "VMs would only run emulated, far too slowly to test with"),
        _step("QEMU", have, "runs the VMs" if have else
              "QEMU, qemu-img and the UEFI firmware" + ("" if pkgs else " (OVMF), from this system's packages"),
              [f"{PM_INSTALL[pm]} {pkgs}"] if pkgs else [], link=QEMU_LINK),
        _step("This account may use /dev/kvm", usable, "in the kvm group" if usable else
              "join the kvm group, then log out and in again",
              ["sudo usermod -aG kvm $USER     # then log out and in again"]),
    ]
    if not kvm.exists():
        return _checklist(r, steps, "unsupported", "No /dev/kvm: virtualization is off in the firmware "
                          "(BIOS/UEFI), or the kvm module isn't loaded")
    if not have:
        return _checklist(r, steps, "missing", "QEMU isn't installed")
    return _checklist(r, steps, "no-access", "/dev/kvm is there, but this account may not use it")


def mac_qemu(r: dict, native: str) -> dict:
    hvf = hvf_step("QEMU")
    if not hvf["ok"]:
        # QEMU emulates the processor instead (TCG): correct, many times slower. Not a stop.
        hvf.update(warn=True, detail=f"{no_hvf()[0].upper()}{no_hvf()[1:]}: QEMU emulates the processor "
                   "instead. VMs run correctly, but many times slower")
        r["notes"] = ["VMs here run emulated (no Hypervisor framework): give them time, and keep them small"]
    brew = brew_step()
    have = util.have(native) or bool(hostos.brew_prefix() and
                                     os.path.isfile(os.path.join(hostos.brew_prefix(), "bin", native)))
    steps = [hvf, brew, _step("QEMU", have, "runs the VMs" if have else "with its UEFI firmware",
                              ["brew install qemu"],
                              {"what": "qemu", "label": "Install with Homebrew"} if brew["ok"] else None, QEMU_LINK)]
    return _checklist(r, steps, "missing", "QEMU isn't installed" if brew["ok"] else
                      "QEMU isn't installed, nor Homebrew, which installs it")


WINGET_QEMU = "winget install --id SoftwareFreedomConservancy.QEMU -e"
HYPERVISOR_PLATFORM = ("Enable-WindowsOptionalFeature -Online -FeatureName HypervisorPlatform   "
                       "# in an elevated PowerShell, then restart")


def windows_qemu(r: dict, native: str) -> dict:
    """Windows: wjtest doesn't run its machines here yet: said so, with how
    to get ready (QEMU, the Hypervisor Platform) and where VMs run meanwhile (a node in WSL2)."""
    commands = ([] if util.have(native) else [WINGET_QEMU]) + ([] if hostos.whpx_available() else [HYPERVISOR_PLATFORM])
    return {**r, "state": "unsupported", "commands": commands, "link": "",
            "summary": "VMs on Windows itself come later; run them on a node inside WSL2 (docs/windows-node.md)",
            "notes": r["notes"] + (["to be ready for them: " + "; ".join(c.split("   #")[0] for c in commands)]
                                   if commands else ["QEMU and the Windows Hypervisor Platform are ready"])}


# ---- Apple Virt (macOS guests, Virtualization.framework) -------------------------------------------

def applevirt(slots: int = 2) -> dict:
    r = _row("applevirt", "Apple Virt", "vms", link=APPLE_LINK, slots=slots,
             notes=[f"macOS allows {slots} macOS VMs at once on a Mac (Apple's licence): more wait their turn"])
    if not hostos.MACOS:
        return {**r, "state": "unsupported", "summary": "macOS VMs run on a Mac with Apple Silicon only", "notes": []}
    if hostos.host_arch() != "aarch64":
        return {**r, "state": "unsupported", "summary": "macOS VMs need a Mac with Apple Silicon (this one is Intel)",
                "notes": []}
    hvf = hvf_step("Apple Virt")
    if not hvf["ok"]:
        return _checklist(r, [hvf], "unsupported", f"This Mac can't run VMs: {no_hvf()}")
    clt = shutil.which("swiftc") is not None
    return _checklist(r, [hvf, _step("Apple's Command Line Tools", clt, "in place" if clt else
                                     "wjtest builds its small Virtualization.framework helper with them, once",
                                     ["xcode-select --install"])],
                      "missing", "The Command Line Tools aren't installed")


# ---- Docker / Podman -------------------------------------------------------------------------------

WINGET_DOCKER = "winget install --id Docker.DockerDesktop -e"


def docker_installer() -> str:
    """Docker Desktop's own installer, downloaded and run quietly (it asks to run as the
    administrator): one PowerShell line, for a Windows without winget."""
    arch = "arm64" if hostos.host_arch() == "aarch64" else "amd64"
    return ("$ProgressPreference = 'SilentlyContinue'; $f = \"$env:TEMP\\DockerDesktopInstaller.exe\"; "
            f"Invoke-WebRequest 'https://desktop.docker.com/win/main/{arch}/Docker%20Desktop%20Installer.exe' -OutFile $f; "
            "Start-Process $f -Wait -ArgumentList 'install','--quiet','--accept-license'")


DOCKER_PACKAGES = {
    "apt": ["sudo apt install docker.io", "sudo usermod -aG docker $USER     # then log out and in again"],
    "dnf": ["sudo dnf install podman"],
    "zypper": ["sudo zypper install docker", "sudo systemctl enable --now docker",
               "sudo usermod -aG docker $USER     # then log out and in again"],
    "pacman": ["sudo pacman -S docker", "sudo systemctl enable --now docker",
               "sudo usermod -aG docker $USER     # then log out and in again"],
}


def docker() -> dict:
    r = _row("docker", "Docker", "containers", link=DOCKER_LINK)
    e = util.engine(any_mode=True)
    if e:
        return {**r, "label": "Podman" if e == "podman" else "Docker", "engine": e}
    has_docker, has_podman = util.have("docker"), util.have("podman")
    if hostos.MACOS:
        return mac_docker(r)
    if hostos.WINDOWS and has_docker:
        return {**r, "state": "not-running", "summary": "docker is installed, but no engine answers "
                "(Docker Desktop not running?)",
                "commands": ["Start-Process \"$env:ProgramFiles\\Docker\\Docker\\Docker Desktop.exe\""]}
    if has_docker or has_podman:
        if has_docker and not has_podman:
            active = subprocess.run(["systemctl", "is-active", "--quiet", "docker"], capture_output=True).returncode == 0 \
                if shutil.which("systemctl") else True
            if not active:
                return {**r, "state": "not-running", "summary": "Docker is installed but its service isn't running",
                        "commands": ["sudo systemctl enable --now docker"]}
            return {**r, "state": "no-access", "summary": "Docker runs, but this account may not use it",
                    "commands": ["sudo usermod -aG docker $USER     # then log out and in again"]}
        if has_docker:
            # Both (or Podman's docker shim): either could be the one meant, so neither is blamed.
            return {**r, "state": "no-access", "summary": "Docker and Podman are both installed, but neither "
                    "works for this account",
                    "commands": ["podman info     # says what's wrong with Podman",
                                 "docker info     # says what's wrong with Docker"]}
        return {**r, "state": "no-access", "summary": "Podman is installed but doesn't work for this account",
                "commands": ["podman info     # says what's wrong"]}
    pm = os_family()
    if hostos.WINDOWS:
        # winget comes with the Store's App Installer: not on LTSC or Server, and on a fresh
        # Windows only after the Store has updated it. Without it, Docker's own installer.
        winget = util.have("winget")
        return {**r, "state": "missing", "summary": "No container engine: Docker Desktop runs Linux containers "
                "(with WSL2)", "commands": [WINGET_DOCKER if winget else docker_installer()],
                "notes": ["Docker Desktop needs a paid licence in larger companies",
                          *([] if winget else ["winget isn't on this computer (Windows LTSC and Server have no "
                                               "Store): this downloads Docker's own installer and runs it"])]}
    return {**r, "state": "missing", "summary": "Neither Docker nor Podman is installed",
            "commands": DOCKER_PACKAGES.get(pm, []),
            "notes": [] if pm in DOCKER_PACKAGES else ["install Docker Engine or Podman from this system's packages"]}


def mac_docker(r: dict) -> dict:
    """A Mac: containers run in a Linux VM. Colima (free) is the one wjtest installs; Docker
    Desktop, when it's there instead, is only started."""
    hvf = hvf_step("Docker (its Linux VM)")
    if not hvf["ok"]:
        return _checklist(r, [hvf], "unsupported", "This Mac can't run containers: they run in a Linux "
                          f"VM, and {no_hvf()}")
    bp = hostos.brew_prefix()
    has = lambda c: util.have(c) or bool(bp and os.path.isfile(os.path.join(bp, "bin", c)))  # noqa: E731
    if has("docker") and not has("colima"):
        return {**r, "state": "not-running", "summary": "docker is installed, but no engine answers "
                "(Docker Desktop not running?)", "commands": ["open -a Docker"]}
    brew = brew_step()
    tools = has("colima") and has("docker")
    steps = [hvf, brew,
             _step("Colima and docker", tools, "Colima runs Docker in a small Linux VM" if tools else
                   "Colima (free) runs Docker in a small Linux VM; docker is its command",
                   ["brew install colima docker"],
                   {"what": "docker", "label": "Install with Homebrew"} if brew["ok"] else None, COLIMA_LINK),
             _step("Colima running", False, "its VM starts once; wjtest starts it again when it needs it",
                   ["colima start --cpu 4 --memory 8"],
                   {"what": "docker", "label": "Start Colima"} if tools else None)]
    r["notes"] = ["Docker Desktop works too; it needs a paid licence in larger companies"]
    if tools:
        return _checklist(r, steps, "not-running", "Colima is installed but its VM isn't running")
    return _checklist(r, steps, "missing", "No container engine: Colima (free) runs Docker in a small Linux VM")


# ---- physical machines -------------------------------------------------------------------------------

def physical() -> dict:
    return _row("physical", "Physical", "physical",
                notes=["real computers, tested as one of their accounts: this one (wjtest physical enable) or "
                       "others over SSH (wjtest physical add)"])


def report(slots: int = 2) -> list[dict]:
    return [applevirt(slots), qemu(), docker(), physical()]


# ---- installing on a Mac (wjtest doctor install, run by wjtestd as a job) -------------------------------

INSTALLS = {"qemu": [["brew", "install", "qemu"]],
            "docker": [["brew", "install", "colima", "docker"], ["colima", "start", "--cpu", "4", "--memory", "8"]]}


def brew_binary(formula: str) -> str:
    """The command a Homebrew formula installs, to see whether it's there already (qemu has no
    `qemu`: its native system emulator)."""
    if formula == "qemu":
        return "qemu-system-aarch64" if hostos.host_arch() == "aarch64" else "qemu-system-x86_64"
    return formula


def install(what: str) -> int:
    """macOS: installs (or starts) an engine with Homebrew, no sudo. Prints what it runs."""
    from .. import ui
    if not hostos.MACOS:
        ui.die("wjtest doctor install is for macOS (Homebrew); elsewhere the Machines page shows the commands")
    steps = INSTALLS.get(what)
    if not steps:
        ui.die(f"wjtest doctor install {'|'.join(INSTALLS)}")
    bp = hostos.brew_prefix()
    if not bp:
        ui.die("Homebrew isn't installed: https://brew.sh (the Machines page says how)")
    # wjtestd's PATH (launchd's) may not have Homebrew's: brew, and what it installs, are found there.
    os.environ["PATH"] = os.pathsep.join([os.path.join(bp, "bin"), os.path.join(bp, "sbin"),
                                          os.environ.get("PATH", "")])
    for argv in steps:
        if argv[0] == "brew" and all(util.have(brew_binary(x)) for x in argv[2:]):
            ui.log(f"{' '.join(argv[2:])}: already installed")
            continue
        if argv[0] == "colima" and util.engine():
            ui.log("a container engine answers already")
            continue
        ui.log("$ " + " ".join(argv))
        rc = subprocess.run(argv).returncode
        if rc != 0:
            ui.die(f"{' '.join(argv)}: exit {rc}")
    ui.ok(f"{what} ready")
    return 0
