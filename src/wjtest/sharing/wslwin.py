"""The Windows side of a node inside WSL2 (docs/windows-node.md): what
`wjtest node install` does there besides the Linux side, through WSL's interop.

    .wslconfig      networkingMode=mirrored, nestedVirtualization=true, both idle timeouts -1,
                    merged into what's there (memory and the rest kept); in force after
                    `wsl --shutdown`, which only Windows can run (it ends this distribution)
    an elevated part, as a PowerShell script in the Windows profile:
        the Hyper-V firewall rule for the node's ports (WSL's VMs block inbound by default)
        a startup task that starts the distribution at boot (S4U: no password kept)
                    run at once when WSL itself runs elevated, else the line to run it
"""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

from ..host import hostos
from .. import ui

WSLCONFIG_WANT = {"wsl2": {"networkingMode": "mirrored", "nestedVirtualization": "true", "vmIdleTimeout": "-1"},
                  "general": {"instanceIdleTimeout": "-1"}}
TASK = "wjtest WSL"
RULE = "wjtest"


def merge_wslconfig(text: str) -> tuple[str, list[str]]:
    """.wslconfig with WSLCONFIG_WANT's keys set (sections made when missing, every other line
    kept as it was); and what changed ("section.key = value")."""
    lines = text.replace("\r\n", "\n").split("\n") if text.strip() else []
    changed = []
    for section, keys in WSLCONFIG_WANT.items():
        start = next((i for i, x in enumerate(lines) if re.match(rf"\s*\[{section}\]\s*(#.*)?$", x, re.I)), None)
        if start is None:
            if lines and lines[-1].strip():
                lines.append("")
            lines.append(f"[{section}]")
            start = len(lines) - 1
        for key, value in keys.items():
            end = next((i for i in range(start + 1, len(lines)) if re.match(r"\s*\[", lines[i])), len(lines))
            at = next((i for i in range(start + 1, end) if re.match(rf"\s*{key}\s*=", lines[i], re.I)), None)
            if at is not None:
                old = lines[at].split("=", 1)[1].split("#", 1)[0].strip()
                if old.lower() == value.lower():
                    continue
                lines[at] = f"{key}={value}"
            else:
                last = max((i for i in range(start, end) if lines[i].strip()), default=start)
                lines.insert(last + 1, f"{key}={value}")
            changed.append(f"{section}.{key} = {value}")
    return "\r\n".join(lines).rstrip("\r\n") + "\r\n", changed


def elevated_script(distro: str, ports: list[int]) -> str:
    """What needs an administrator on Windows: the Hyper-V firewall rule and the startup task."""
    port_list = ",".join(str(p) for p in ports)
    return f"""# wjtest: the Windows side of the node in WSL2 '{distro}' (written by wjtest node install).
# Run in an elevated PowerShell, as the Windows user WSL is installed for.
$ErrorActionPreference = 'Stop'
Get-NetFirewallHyperVRule -Name '{RULE}' -ErrorAction SilentlyContinue | Remove-NetFirewallHyperVRule
New-NetFirewallHyperVRule -Name '{RULE}' -DisplayName 'wjtest' -Direction Inbound `
  -VMCreatorId '{hostos.WSL_VM_CREATOR}' -Protocol TCP -LocalPorts {port_list} | Out-Null
'Hyper-V firewall: TCP {port_list} in, to WSL'
$a = New-ScheduledTaskAction -Execute "$env:WINDIR\\System32\\wsl.exe" -Argument '-d {distro} --exec /bin/true'
$t = New-ScheduledTaskTrigger -AtStartup
$p = New-ScheduledTaskPrincipal -UserId (whoami) -LogonType S4U -RunLevel Limited
$s = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
  -ExecutionTimeLimit (New-TimeSpan -Minutes 5)
Register-ScheduledTask -TaskName '{TASK}' -Action $a -Trigger $t -Principal $p -Settings $s -Force | Out-Null
'startup task "{TASK}": starts {distro} at boot'
"""


def _ps(command: str, timeout: float = 60) -> subprocess.CompletedProcess:
    return subprocess.run([hostos.WINDOWS_POWERSHELL, "-NoProfile", "-NonInteractive", "-Command", command],
                          capture_output=True, text=True, timeout=timeout)


def windows_profile() -> tuple[str, Path] | None:
    """The Windows user's profile folder: (its Windows path, its path here)."""
    try:
        win = _ps("$env:USERPROFILE").stdout.strip()
        here = subprocess.run(["wslpath", "-u", win], capture_output=True, text=True).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None
    return (win, Path(here)) if win and here else None


def distro_name() -> str:
    """This distribution's name in WSL: WSL_DISTRO_NAME (sudo may drop it), else the one
    running, else ""."""
    if os.environ.get("WSL_DISTRO_NAME"):
        return os.environ["WSL_DISTRO_NAME"]
    try:
        raw = subprocess.run(["wsl.exe", "--list", "--running", "--quiet"], capture_output=True,
                             timeout=30).stdout
    except (OSError, subprocess.SubprocessError):
        return ""
    names = [n.strip() for n in raw.decode("utf-16-le", errors="replace").replace("\x00", "").splitlines() if n.strip()]
    return names[0] if len(names) == 1 else ""


def setup(ports: list[int], distro: str = "") -> bool:
    """Both parts, saying what was done and what's left; False when Windows couldn't be asked."""
    if not Path(hostos.WINDOWS_POWERSHELL).exists():
        ui.log("WSL: no interop to Windows here: set up its side by hand (docs/windows-node.md)")
        return False
    prof = windows_profile()
    if not prof:
        ui.log("WSL: couldn't find the Windows profile: set up its side by hand (docs/windows-node.md)")
        return False
    win_home, home = prof
    cfg = home / ".wslconfig"
    old = cfg.read_text(errors="replace") if cfg.exists() else ""
    new, changed = merge_wslconfig(old)
    if changed:
        cfg.write_text(new, newline="")
        ui.log(f"WSL: {win_home}\\.wslconfig: {', '.join(changed)}; in force after `wsl --shutdown`, "
               "run from Windows (it stops this distribution)")
    else:
        ui.log(f"WSL: {win_home}\\.wslconfig already right (mirrored networking, nested virtualization, idle "
               "timeouts off)")
    distro = distro or distro_name()
    if not distro:
        ui.log("WSL: couldn't tell this distribution's name (wsl.exe --list): run node install with "
               "WSL_DISTRO_NAME set, or set up the startup task by hand (docs/windows-node.md)")
        return True
    script = home / "wjtest-wsl-node.ps1"
    script.write_text(elevated_script(distro, ports).replace("\n", "\r\n"), newline="")
    win_script = f"{win_home}\\wjtest-wsl-node.ps1"
    admin = _ps("([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent())"
                ".IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)").stdout.strip()
    if admin == "True":
        # As a file, past the execution policy (Restricted by default: no scripts at all).
        r = subprocess.run([hostos.WINDOWS_POWERSHELL, "-NoProfile", "-NonInteractive", "-ExecutionPolicy",
                            "Bypass", "-File", win_script], capture_output=True, text=True, timeout=120)
        for line in r.stdout.splitlines():
            if line.strip():
                ui.log(f"WSL: {line.strip()}")
        if r.returncode == 0:
            return True
        ui.warn(f"WSL: the elevated part failed: {r.stderr.strip()[-300:]}")
    ui.log("WSL: once, in an elevated PowerShell on Windows (the Hyper-V firewall rule, the startup task):")
    print(f"  powershell -ExecutionPolicy Bypass -File \"{win_script}\"")
    return True
