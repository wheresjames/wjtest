# Provisions wjtest's Windows guest at its first login.
# autounattend.xml copies the seed CD to C:\wjtest and runs this elevated, as "tester". It
# reports progress on COM1 (wjtest vm create shows it), ends with "WJTEST-PROVISION: OK" or
# "WJTEST-PROVISION: FAILED" and powers the guest off either way; wjtest vm create then keeps
# base.qcow2 or sets it aside.
#
# Seed CD contents (C:\wjtest): wjtest-guest.ps1 (the machine's settings), wjtest-key.pub (wjtest's SSH key).
#
# The base layer: a clean Windows and what lets wjtest in (the virtio drivers, the network,
# OpenSSH with wjtest's key). wjtest's own setup (automatic login, no first-run prompts, the
# session script) is its setup layer, recipes/setup/windows.ps1, built on this over SSH. A
# project's toolchain (compilers, Qt, ...) is its own [prepare.windows] layer.

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'   # Invoke-WebRequest is very slow with a progress bar
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

$wjtest = 'C:\wjtest'
$downloads = "$wjtest\downloads"
Start-Transcript -Path "$wjtest\provision.log" -Append | Out-Null
attrib -r "$wjtest\*" /s | Out-Null   # files copied from a CD are read-only
New-Item -ItemType Directory -Force $downloads | Out-Null
. "$wjtest\wjtest-guest.ps1"

function Serial([string]$text) {
  # COM1 on a PC; Windows on ARM may name QEMU's UART otherwise, or have none (the host then
  # checks by SSH instead: windows.py).
  $ports = @('COM1') + @([System.IO.Ports.SerialPort]::GetPortNames() | Where-Object { $_ -ne 'COM1' })
  foreach ($name in $ports) {
    try {
      $port = New-Object System.IO.Ports.SerialPort $name, 115200, 'None', 8, 'One'
      $port.Open(); $port.WriteLine($text); $port.Close(); return
    } catch { }
  }
}

function Step([string]$text) {
  Write-Host "==> $text"
  Serial "WJTEST-PROVISION: $text"
}

# Runs an installer and fails on any exit code but 0 and 3010 ("reboot required").
function Run([string]$exe, [string[]]$arguments) {
  $p = Start-Process -FilePath $exe -ArgumentList $arguments -Wait -PassThru -NoNewWindow
  if ($p.ExitCode -ne 0 -and $p.ExitCode -ne 3010) {
    throw "$(Split-Path -Leaf $exe) exited with $($p.ExitCode)"
  }
}

function Download([string]$url, [string]$name) {
  $file = Join-Path $downloads $name
  if (-not (Test-Path $file)) {
    for ($i = 1; ; $i++) {
      try { Invoke-WebRequest -UseBasicParsing -Uri $url -OutFile "$file.part"; break }
      catch { if ($i -ge 3) { throw "download failed: $url ($_)" }; Start-Sleep 10 }
    }
    Move-Item "$file.part" $file
  }
  return $file
}

# The newest release asset of a GitHub project whose name matches $pattern.
function GitHubAsset([string]$repo, [string]$pattern) {
  $release = Invoke-RestMethod -UseBasicParsing "https://api.github.com/repos/$repo/releases/latest"
  $asset = $release.assets | Where-Object { $_.name -match $pattern } | Select-Object -First 1
  if (-not $asset) { throw "no release asset of $repo matches $pattern" }
  return $asset
}

function AddToMachinePath([string[]]$dirs) {
  $path = [Environment]::GetEnvironmentVariable('Path', 'Machine')
  foreach ($d in $dirs) { if (($path -split ';') -notcontains $d) { $path = "$path;$d" } }
  [Environment]::SetEnvironmentVariable('Path', $path, 'Machine')
  $env:Path = "$path;" + [Environment]::GetEnvironmentVariable('Path', 'User')
}

try {
  Step "provisioning $Guest"

  # ---- virtio drivers and agent ----------------------------------------------------------
  Step 'virtio-win guest tools (display, balloon, guest agent)'
  $tools = Get-PSDrive -PSProvider FileSystem |
    ForEach-Object { Join-Path $_.Root 'virtio-win-guest-tools.exe' } |
    Where-Object { Test-Path $_ } | Select-Object -First 1
  if (-not $tools) { throw 'the virtio-win CD is not attached' }
  # Trust the signer of the drivers that are not Microsoft-signed, so nothing asks.
  Get-ChildItem (Split-Path $tools) -Recurse -Filter *.cat -ErrorAction SilentlyContinue |
    Select-Object -First 40 | ForEach-Object {
      $cert = (Get-AuthenticodeSignature $_.FullName).SignerCertificate
      if ($cert -and $cert.Subject -notmatch 'Microsoft') {
        $store = New-Object System.Security.Cryptography.X509Certificates.X509Store 'TrustedPublisher', 'LocalMachine'
        $store.Open('ReadWrite'); $store.Add($cert); $store.Close()
      }
    }
  if ($env:PROCESSOR_ARCHITECTURE -eq 'ARM64') {
    # Windows on ARM: the guest tools' installer is x64's; the CD's ARM64 drivers one by one.
    Get-ChildItem (Split-Path $tools) -Directory | ForEach-Object {
      $dir = Join-Path $_.FullName 'w11\ARM64'
      if (Test-Path $dir) { pnputil.exe /add-driver "$dir\*.inf" /install | Out-Null }
    }
  } else {
    Run $tools @('/install', '/quiet', '/norestart')
  }
  # The network driver may have arrived only now.
  for ($i = 0; ; $i++) {
    try { Invoke-WebRequest -UseBasicParsing 'http://www.msftconnecttest.com/connecttest.txt' | Out-Null; break }
    catch { if ($i -ge 24) { throw 'no network after 2 minutes' }; Start-Sleep 5 }
  }

  # Automatic login, power, lock screen, first-run prompts and the session script: wjtest's
  # setup layer (recipes/setup/windows.ps1), built over SSH on this base.
  Set-LocalUser -Name tester -PasswordNeverExpires $true

  # ---- OpenSSH server: wjtest ssh, deploy, check ---------------------------------------------
  Step 'OpenSSH server'
  $sshd = Get-Service sshd -ErrorAction SilentlyContinue
  if (-not $sshd) {
    try {
      Get-WindowsCapability -Online -Name 'OpenSSH.Server*' | Add-WindowsCapability -Online | Out-Null
    } catch { Write-Warning "OpenSSH capability: $_" }
    $sshd = Get-Service sshd -ErrorAction SilentlyContinue
  }
  if (-not $sshd) {
    Write-Host 'OpenSSH capability unavailable; installing Win32-OpenSSH from GitHub'
    $arch = if ($env:PROCESSOR_ARCHITECTURE -eq 'ARM64') { 'ARM64' } else { 'Win64' }   # Windows on ARM: its own build
    $asset = GitHubAsset 'PowerShell/Win32-OpenSSH' "OpenSSH-$arch-v[0-9.]+\.msi$"
    $msi = Download $asset.browser_download_url $asset.name
    Run 'msiexec.exe' @('/i', $msi, '/qn', '/norestart')
  }
  Set-Service sshd -StartupType Automatic
  Start-Service sshd   # creates C:\ProgramData\ssh
  # tester is an administrator: sshd reads administrators_authorized_keys, and only if
  # Administrators and SYSTEM alone may access it.
  $keys = "$env:ProgramData\ssh\administrators_authorized_keys"
  Copy-Item "$wjtest\wjtest-key.pub" $keys -Force
  icacls $keys /inheritance:r /grant 'Administrators:F' /grant 'SYSTEM:F' | Out-Null
  New-Item -Force 'HKLM:\SOFTWARE\OpenSSH' | Out-Null
  Set-ItemProperty 'HKLM:\SOFTWARE\OpenSSH' DefaultShell "$env:SystemRoot\System32\WindowsPowerShell\v1.0\powershell.exe"
  if (-not (Get-NetFirewallRule -Name wjtest-sshd -ErrorAction SilentlyContinue)) {
    New-NetFirewallRule -Name wjtest-sshd -DisplayName 'OpenSSH Server (wjtest)' -Direction Inbound `
      -Protocol TCP -LocalPort 22 -Action Allow -Profile Any | Out-Null
  }
  Restart-Service sshd

  Remove-Item -Recurse -Force $downloads -ErrorAction SilentlyContinue
  Step 'OK'
} catch {
  Write-Host "FAILED: $_"
  Write-Host $_.ScriptStackTrace
  Serial 'WJTEST-PROVISION: FAILED'
  Serial "$_"
  Serial $_.ScriptStackTrace
}
Stop-Transcript | Out-Null
Stop-Computer -Force
