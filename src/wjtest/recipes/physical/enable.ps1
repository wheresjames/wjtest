# Lets wjtest run tests on this Windows computer, as the account that runs this script (an
# administrator: checks run elevated in its desktop session). Run it in an elevated
# PowerShell, as that account, once:
#
#   powershell -ExecutionPolicy Bypass -File enable.ps1 [enable|disable]
#
# What it changes, all undone by `disable`:
# - wjtest's key in THIS account's own %USERPROFILE%\.ssh\authorized_keys, only from FROM's
#   addresses, a shell and nothing else (restrict,pty). Not administrators_authorized_keys:
#   that file lets a key in as every administrator.
# - sshd_config: a marked `Match User <this account>` block, so sshd reads that file for this
#   administrator (Windows' default sends every administrator to the shared file).
# - Windows' OpenSSH server installed and running, and PowerShell as its shell when no shell
#   was set (wjtest's commands are PowerShell). That one is server-wide: the shell set before
#   is recorded and put back by `disable`.
#
# NOT A SANDBOX: wjtest's tests run as this account, elevated, with everything it may do on
# this computer. A dedicated account that logs in to the desktop is the safer choice.
param([ValidateSet('enable', 'disable')][string]$Action = 'enable')
$ErrorActionPreference = 'Stop'
$Key = '@KEY@'
$From = '@FROM@'
$Mark = 'wjtest-physical'
$sshDir = Join-Path $env:ProgramData 'ssh'
$config = Join-Path $sshDir 'sshd_config'
$state = Join-Path $sshDir 'wjtest-physical.json'
$userKeys = Join-Path $env:USERPROFILE '.ssh\authorized_keys'
$shellKey = 'HKLM:\SOFTWARE\OpenSSH'

$id = [Security.Principal.WindowsIdentity]::GetCurrent()
if (-not ([Security.Principal.WindowsPrincipal]$id).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
  throw 'run this in an elevated PowerShell (as an administrator)'
}
$account = $env:USERNAME

function Without-Ours([string]$file) {
  if (Test-Path $file) { @(Get-Content $file | Where-Object { $_ -notmatch " $Mark`$" }) } else { @() }
}
# sshd_config without wjtest's block (from its begin mark to its end mark).
function Config-Without-Ours {
  $out = @(); $skip = $false
  foreach ($l in (Get-Content $config)) {
    if ($l -match "^# $Mark begin") { $skip = $true; continue }
    if ($l -match "^# $Mark end") { $skip = $false; continue }
    if (-not $skip) { $out += $l }
  }
  $out
}

if ($Action -eq 'disable') {
  if (Test-Path $userKeys) { Set-Content -Encoding ascii $userKeys (Without-Ours $userKeys) }
  if (Test-Path $config) { Set-Content -Encoding ascii $config (Config-Without-Ours) }
  if (Test-Path $state) {
    $s = Get-Content $state | ConvertFrom-Json
    if ($s.shell_set_by_wjtest) {
      if ($s.previous_shell) { New-ItemProperty -Path $shellKey -Name DefaultShell -Value $s.previous_shell -PropertyType String -Force | Out-Null }
      else { Remove-ItemProperty -Path $shellKey -Name DefaultShell -ErrorAction SilentlyContinue }
    }
    Remove-Item $state
  }
  if (Get-Service sshd -ErrorAction SilentlyContinue) { Restart-Service sshd }
  Write-Output "wjtest: removed for $account (the SSH server stays installed)"
  exit 0
}
if ($Key -notmatch '^(ssh-|ecdsa-)') { throw 'no key in this script (wjtest physical script windows prints it with one)' }

$cap = Get-WindowsCapability -Online | Where-Object Name -like 'OpenSSH.Server*'
if ($cap -and $cap.State -ne 'Installed') {
  Write-Output 'wjtest: installing the OpenSSH server (a few minutes)'
  Add-WindowsCapability -Online -Name $cap.Name | Out-Null
}
Set-Service sshd -StartupType Automatic
Start-Service sshd            # writes the default sshd_config on its first start

# PowerShell as the server's shell, only when none is set; what was there is recorded.
if (-not (Test-Path $state)) {
  if (-not (Test-Path $shellKey)) { New-Item -Path $shellKey -Force | Out-Null }
  $prev = (Get-ItemProperty -Path $shellKey -Name DefaultShell -ErrorAction SilentlyContinue).DefaultShell
  $ps = "$env:SystemRoot\System32\WindowsPowerShell\v1.0\powershell.exe"
  $set = $false
  if (-not $prev) {
    New-ItemProperty -Path $shellKey -Name DefaultShell -Value $ps -PropertyType String -Force | Out-Null
    $set = $true
  } elseif ($prev -notmatch 'powershell|pwsh') {
    Write-Warning "the SSH server's shell is $prev, not PowerShell: wjtest's commands need PowerShell"
  }
  @{ previous_shell = $prev; shell_set_by_wjtest = $set } | ConvertTo-Json | Set-Content -Encoding ascii $state
}

# The key, in this account's own file: only from FROM, a shell and nothing else.
$parts = $Key.Split(' ')
$opts = 'restrict,pty'
if ($From -and $From -ne ('@' + 'FROM' + '@')) { $opts = "from=`"$From`",$opts" }
else { Write-Warning 'no FROM: the key logs in from any address (wjtest physical script --from ADDR limits it)' }
New-Item -ItemType Directory -Force (Split-Path $userKeys) | Out-Null
Set-Content -Encoding ascii $userKeys ((Without-Ours $userKeys) + "$opts $($parts[0]) $($parts[1]) $Mark")
# sshd reads a key file only when nobody else may write it: this account and SYSTEM.
icacls.exe $userKeys /inheritance:r /grant "${account}:F" /grant 'SYSTEM:F' | Out-Null

# This administrator reads its own file. wjtest's block goes before the first Match (the
# administrators' one): sshd takes the first value it finds for each setting.
$lines = @(Config-Without-Ours)
$block = @("# $Mark begin: wjtest physical enable, for $account (disable removes it)",
           "Match User $account",
           "    AuthorizedKeysFile .ssh/authorized_keys",
           "# $Mark end")
$new = @(); $placed = $false
foreach ($l in $lines) {
  if (-not $placed -and $l -match '^\s*Match\s') { $new += $block; $placed = $true }
  $new += $l
}
if (-not $placed) { $new += $block }
Set-Content -Encoding ascii $config $new
$check = & "$env:SystemRoot\System32\OpenSSH\sshd.exe" -t 2>&1
if ($LASTEXITCODE -ne 0) {
  Set-Content -Encoding ascii $config $lines
  throw "sshd_config would not load ($check): left as it was"
}
Restart-Service sshd

New-Item -ItemType Directory -Force 'C:\wjtest', 'C:\wjtest\run', 'C:\wjtest\session.d' | Out-Null
Write-Output "wjtest: ready for $account (SSH on port 22; on wjtest's computer: wjtest physical add <name> $account@<this computer's address>)"
