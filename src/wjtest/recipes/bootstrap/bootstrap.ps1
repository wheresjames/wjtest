# wjtest's way into a Windows installed by hand, run once in an
# elevated PowerShell:   irm http://10.0.2.100/bootstrap.ps1 | iex
# Creates the `tester` administrator with wjtest's SSH key, installs and starts Windows'
# OpenSSH server, logs tester in automatically, reports the system and shuts down.
$ErrorActionPreference = 'Stop'
$Key = '@SSH_KEY@'
$Stay = '@STAY@'        # 1: installed in a running VM (its Tools tab): no shutdown at the end
$Version = '@VERSION@'  # the tools' version, for "needs update"
if (-not ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
    [Security.Principal.WindowsBuiltInRole]::Administrator)) { throw 'wjtest: run this in an elevated PowerShell' }
Write-Host 'wjtest: bootstrap: the tester user, OpenSSH'
$pw = ConvertTo-SecureString 'tester' -AsPlainText -Force
if (-not (Get-LocalUser -Name tester -ErrorAction SilentlyContinue)) {
  New-LocalUser -Name tester -Password $pw -PasswordNeverExpires -AccountNeverExpires | Out-Null
}
Add-LocalGroupMember -SID 'S-1-5-32-544' -Member tester -ErrorAction SilentlyContinue
$cap = Get-WindowsCapability -Online -Name 'OpenSSH.Server*' | Select-Object -First 1
if ($cap.State -ne 'Installed') { Add-WindowsCapability -Online -Name $cap.Name | Out-Null }
Set-Service sshd -StartupType Automatic
Start-Service sshd
New-Item -ItemType Directory -Force "$env:ProgramData\ssh" | Out-Null
Set-Content -Encoding ascii "$env:ProgramData\ssh\administrators_authorized_keys" $Key
icacls "$env:ProgramData\ssh\administrators_authorized_keys" /inheritance:r /grant 'Administrators:F' /grant 'SYSTEM:F' | Out-Null
New-NetFirewallRule -Name wjtest-ssh -DisplayName 'wjtest SSH' -Protocol TCP -LocalPort 22 -Action Allow -ErrorAction SilentlyContinue | Out-Null
$wl = 'HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\Winlogon'
Set-ItemProperty $wl AutoAdminLogon '1'; Set-ItemProperty $wl DefaultUserName 'tester'; Set-ItemProperty $wl DefaultPassword 'tester'
New-Item -ItemType Directory -Force "$env:ProgramData\wjtest" | Out-Null
Set-Content -Encoding ascii "$env:ProgramData\wjtest\tools-version" $Version
$os = Get-CimInstance Win32_OperatingSystem
$report = @{ os = 'windows'; id = 'windows'; name = $os.Caption; version_id = $os.Version; family = 'windows'; tools_version = $Version } | ConvertTo-Json -Compress
Invoke-RestMethod -Method Post -Uri http://10.0.2.100/report -ContentType 'application/json' -Body $report | Out-Null
if ($Stay -eq '1') { Write-Host 'wjtest: wjtest tools installed: wjtest can reach it now'; return }
Write-Host 'wjtest: bootstrap done: shutting down; wjtest takes it from here'
Stop-Computer -Force
