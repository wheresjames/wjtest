# The setup layer of a Windows machine: wjtest's own part, on top of a
# base that is a clean Windows plus what lets wjtest in (the tester user, OpenSSH with wjtest's
# key: install/provision.ps1). Run once over SSH, as tester (an administrator; SSH sessions are
# elevated), from the directory wjtest copied these files to; it can be built again on the
# same base (vm setup) in minutes.
#
# Automatic login of tester, no lock screen, screen saver, sleep, first-run prompts, updates or
# toasts over the test windows, the power button shutting down (vm down), elevation without a prompt, Defender
# leaving wjtest's files alone, and the session script that runs the projects' session hooks
# (C:\wjtest\session.d) at every login. No project's tools: those are its [prepare.windows] layer.
$ErrorActionPreference = 'Stop'
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$wjtest = 'C:\wjtest'
New-Item -ItemType Directory -Force $wjtest, "$wjtest\session.d" | Out-Null
# A registry key, made when it isn't there (a fresh profile may not have it yet). Not New-Item
# -Force on its own: on a key that's there, that replaces it, values and all.
function Use-Key([string]$key) {
  if (-not (Test-Path $key)) { New-Item -Path $key -Force | Out-Null }
  $key
}

Write-Host '==> automatic login, power, lock screen, first-run prompts'
$winlogon = 'HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\Winlogon'
Set-ItemProperty $winlogon AutoAdminLogon '1'
Set-ItemProperty $winlogon DefaultUserName 'tester'
Set-ItemProperty $winlogon DefaultPassword 'tester'
Remove-ItemProperty $winlogon AutoLogonCount -ErrorAction SilentlyContinue
Set-LocalUser -Name tester -PasswordNeverExpires $true

powercfg /hibernate off                             # also turns fast startup off
foreach ($s in 'monitor-timeout-ac', 'standby-timeout-ac', 'disk-timeout-ac') { powercfg /change $s 0 }
powercfg /setacvalueindex SCHEME_CURRENT SUB_BUTTONS PBUTTONACTION 3   # power button: shut down (vm down)
powercfg /setactive SCHEME_CURRENT

$personalization = Use-Key 'HKLM:\SOFTWARE\Policies\Microsoft\Windows\Personalization'
Set-ItemProperty $personalization NoLockScreen 1 -Type DWord
# tester's own settings: an SSH session as tester has its profile loaded (HKCU is tester's).
Set-ItemProperty (Use-Key 'HKCU:\Control Panel\Desktop') ScreenSaveActive '0'
# No "let's finish setting up your device" and no tips over the test windows.
$engagement = Use-Key 'HKCU:\Software\Microsoft\Windows\CurrentVersion\UserProfileEngagement'
Set-ItemProperty $engagement ScoobeSystemSettingEnabled 0 -Type DWord
$cdm = Use-Key 'HKCU:\Software\Microsoft\Windows\CurrentVersion\ContentDeliveryManager'
foreach ($v in 'SubscribedContent-310093Enabled', 'SubscribedContent-338389Enabled', 'SoftLandingEnabled', 'SystemPaneSuggestionsEnabled') {
  Set-ItemProperty $cdm $v 0 -Type DWord
}
# No Windows Update mid-run: no downloads, "restart required" prompts or restarts with tester
# logged in (a test machine is a fixed image), and no toast banners over the test windows (as
# GNOME's show-banners=false on Linux).
$au = Use-Key 'HKLM:\SOFTWARE\Policies\Microsoft\Windows\WindowsUpdate\AU'
Set-ItemProperty $au NoAutoUpdate 1 -Type DWord
Set-ItemProperty $au NoAutoRebootWithLoggedOnUsers 1 -Type DWord
Set-ItemProperty (Use-Key 'HKCU:\Software\Microsoft\Windows\CurrentVersion\PushNotifications') ToastEnabled 0 -Type DWord
# Elevation without a prompt, for the administrator's own scripts (SSH sessions are elevated anyway).
Set-ItemProperty (Use-Key 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Policies\System') ConsentPromptBehaviorAdmin 0 -Type DWord
try { Get-NetConnectionProfile | Set-NetConnectionProfile -NetworkCategory Private } catch { Write-Warning "network profile: $_" }
try { Add-MpPreference -ExclusionPath $wjtest, "$env:USERPROFILE" } catch { Write-Warning "Defender exclusions: $_" }

Write-Host "==> the session script at login (the projects' session hooks)"
foreach ($f in 'wjtest-session.ps1', 'wjtest-desktop.ps1', 'wjtest-hidden.vbs') { Copy-Item (Join-Path $here $f) (Join-Path $wjtest $f) -Force }
Set-ItemProperty (Use-Key 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Run') 'wjtest-session' `
  "powershell.exe -NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File $wjtest\wjtest-session.ps1"
Write-Host '==> wjtest setup done'
