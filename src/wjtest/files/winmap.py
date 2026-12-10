"""A folder of this computer mapped into a Windows VM (wjtest term on a VM, without --copy).

The VM is started with the folder shared (virtiofs: virtiofsd here, a vhost-user-fs device in
the VM, as for Linux VMs). In Windows, virtio-win's driver (viofs) and its service
(VirtioFsSvc) come with the guest tools every Windows image has; the service needs WinFsp,
which wjtest installs when a folder is first mapped into a VM: the pinned release, downloaded
once here and checked; or the environment has it (its winfsp tool), and nothing is installed. The service mounts the folder as a drive (W:), for every session.

WinFsp is GPLv3 with an exception for free software (https://github.com/winfsp/winfsp,
License.txt): installed into the VM from its official release, never shipped with wjtest.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

from .. import config, toolsets, ui

# The pin of the winfsp tool (recipes/toolsets.toml): an environment with it has it in its layer.
_PIN = toolsets.entry("winfsp", "windows")
WINFSP_VERSION = _PIN["version"]
WINFSP_URL = _PIN["url"].format(version=WINFSP_VERSION)
WINFSP_SHA256 = _PIN["sha256"]["amd64"]
DRIVE = "W:"


def pinned(layout: config.Layout, name: str, url: str, sha256: str, what: str) -> Path:
    """A pinned installer, in downloads/ (fetched once), its SHA256 checked."""
    from .. import util
    f = layout.downloads / name
    if not f.exists():
        part = f.with_name(f.name + ".part")
        layout.downloads.mkdir(parents=True, exist_ok=True)
        if not util.curl(url, part):
            ui.die(f"downloading {what} failed ({url})")
        part.rename(f)
    h = hashlib.sha256(f.read_bytes()).hexdigest()
    if h != sha256:
        f.unlink()
        ui.die(f"{f.name}: its SHA256 is {h}, not the pinned {sha256}: removed, not installed")
    return f


def winfsp_msi(layout: config.Layout) -> Path:
    """The pinned WinFsp installer."""
    return pinned(layout, f"winfsp-{WINFSP_VERSION}.msi", WINFSP_URL, WINFSP_SHA256, f"WinFsp {WINFSP_VERSION}")


# Installs WinFsp when it isn't there, then has VirtioFsSvc mount the VM's virtiofs device as
# the drive, and waits for it. Over SSH as tester, an administrator (an elevated session).
MOUNT_PS = r"""
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$dll = Join-Path ${env:ProgramFiles(x86)} 'WinFsp\bin\winfsp-x64.dll'
if (-not (Test-Path $dll)) {
  if (-not (Test-Path 'wjtest-winfsp.msi')) { Write-Output 'wjtest: need-winfsp'; exit 3 }
  Write-Output 'wjtest: installing WinFsp'
  $p = Start-Process msiexec.exe -Wait -PassThru -ArgumentList '/i', (Resolve-Path 'wjtest-winfsp.msi').Path, '/qn', '/norestart'
  Remove-Item 'wjtest-winfsp.msi'
  if ($p.ExitCode -ne 0 -and $p.ExitCode -ne 3010) { Write-Output "wjtest: installing WinFsp failed: $($p.ExitCode)"; exit 1 }
}
if (-not (Get-Service VirtioFsSvc -ErrorAction SilentlyContinue)) {
  Write-Output 'wjtest: no VirtioFsSvc (virtio-win guest tools without virtio-fs)'; exit 1
}
New-Item -Force 'HKLM:\SOFTWARE\VirtIO-FS' | Out-Null
Set-ItemProperty 'HKLM:\SOFTWARE\VirtIO-FS' -Name MountPoint -Value '@DRIVE@'
Set-Service VirtioFsSvc -StartupType Manual
if ((Get-Service VirtioFsSvc).Status -ne 'Running') { Start-Service VirtioFsSvc }
for ($i = 0; $i -lt 60; $i++) {
  if (Test-Path '@DRIVE@\') { Write-Output 'wjtest: mounted'; exit 0 }
  Start-Sleep -Milliseconds 500
}
Write-Output "wjtest: @DRIVE@ didn't appear (VirtioFsSvc: $((Get-Service VirtioFsSvc).Status))"; exit 1
""".replace("@DRIVE@", DRIVE)


def mount(vm, layout: config.Layout) -> str:
    """The VM's mapped folder as a drive (WinFsp installed first when missing): the drive."""
    import base64
    # -EncodedCommand: the script whole, whatever the quoting of PowerShell's -Command does.
    enc = base64.b64encode(MOUNT_PS.encode("utf-16-le")).decode()
    run = f"powershell -NoProfile -NonInteractive -EncodedCommand {enc}"
    r = vm.ssh(run, capture=True)
    if "wjtest: need-winfsp" in r.stdout:
        ui.log(f"installing WinFsp {WINFSP_VERSION} in the VM (VirtioFsSvc needs it; the winfsp tool "
               "in the environment puts it in its layer, and saves this)")
        if not vm.scp(str(winfsp_msi(layout)), "tester@127.0.0.1:wjtest-winfsp.msi"):
            ui.die("copying WinFsp's installer in failed (scp)")
        r = vm.ssh(run, capture=True)
    if r.returncode != 0 or "wjtest: mounted" not in r.stdout:
        said = "\n".join(x for x in (r.stdout + r.stderr).splitlines() if x.strip())[-800:]
        ui.die(f"mapping the folder in failed:\n{said}")
    return DRIVE
