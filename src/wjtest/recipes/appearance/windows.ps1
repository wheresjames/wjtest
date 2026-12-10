# The machine's appearance (its definition's theme and background) in a Windows guest: light
# or dark, and a solid background colour. wjtest copies this in over SSH and runs it in the
# desktop session (wjtest-desktop.ps1 run) each time a VM starts (appearance.py): the registry
# keeps it, and the session is told so it shows at once.
#
#   windows.ps1 -Theme light|dark|"" -Background "#rrggbb"|""
#
# Empty values put back what an earlier run changed (Windows' light theme, its wallpaper).
param([string]$Theme = '', [string]$Background = '')
$ErrorActionPreference = 'Stop'
$mark = "$env:USERPROFILE\.cache\wjtest\appearance.applied"
if (-not $Theme -and -not $Background -and -not (Test-Path $mark)) { 'appearance: the desktop''s own'; exit 0 }

Add-Type @'
using System;
using System.Runtime.InteropServices;
public static class TbAppearance {
  [DllImport("user32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
  public static extern bool SystemParametersInfo(int action, int param, string value, int flags);
  [DllImport("user32.dll")]
  public static extern bool SetSysColors(int count, int[] elements, int[] colors);
  [DllImport("user32.dll", CharSet = CharSet.Unicode)]
  public static extern IntPtr SendMessageTimeout(IntPtr hwnd, int msg, IntPtr wparam, string lparam, int flags, int timeout, out IntPtr result);
}
'@

# Light or dark: apps' and the system's (taskbar, Start), as Settings > Personalization sets them.
$personalize = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Themes\Personalize'
New-Item -Force -Path $personalize -ErrorAction SilentlyContinue | Out-Null
$light = if ($Theme -eq 'dark') { 0 } else { 1 }
foreach ($v in 'AppsUseLightTheme', 'SystemUsesLightTheme') {
  Set-ItemProperty -Path $personalize -Name $v -Value $light -Type DWord
}

# The background: no picture over a solid colour, or Windows' own picture again.
$SPI_SETDESKWALLPAPER = 20; $SPIF = 3   # update the user's profile, tell every window
if ($Background -match '^#([0-9a-fA-F]{2})([0-9a-fA-F]{2})([0-9a-fA-F]{2})$') {
  $r = [Convert]::ToInt32($Matches[1], 16); $g = [Convert]::ToInt32($Matches[2], 16); $b = [Convert]::ToInt32($Matches[3], 16)
  Set-ItemProperty -Path 'HKCU:\Control Panel\Colors' -Name Background -Value "$r $g $b"
  Set-ItemProperty -Path 'HKCU:\Control Panel\Desktop' -Name WallPaper -Value ''
  $wp = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Explorer\Wallpapers'
  New-Item -Force -Path $wp -ErrorAction SilentlyContinue | Out-Null
  Set-ItemProperty -Path $wp -Name BackgroundType -Value 1 -Type DWord    # Settings shows "Solid color"
  [TbAppearance]::SetSysColors(1, @(1), @($r + ($g -shl 8) + ($b -shl 16))) | Out-Null   # COLOR_DESKTOP, now
  [TbAppearance]::SystemParametersInfo($SPI_SETDESKWALLPAPER, 0, '', $SPIF) | Out-Null
} elseif (Test-Path $mark) {
  $img = "$env:WINDIR\Web\Wallpaper\Windows\img0.jpg"
  Set-ItemProperty -Path 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Explorer\Wallpapers' -Name BackgroundType -Value 0 -Type DWord -ErrorAction SilentlyContinue
  if (Test-Path $img) { [TbAppearance]::SystemParametersInfo($SPI_SETDESKWALLPAPER, 0, $img, $SPIF) | Out-Null }
}

# Every window hears of the theme change (Explorer redraws the taskbar, apps follow).
$out = [IntPtr]::Zero
[TbAppearance]::SendMessageTimeout([IntPtr]0xffff, 0x001A, [IntPtr]::Zero, 'ImmersiveColorSet', 2, 3000, [ref]$out) | Out-Null

New-Item -ItemType Directory -Force (Split-Path $mark) | Out-Null
if ($Theme -or $Background) { "$Theme $Background" | Set-Content $mark } else { Remove-Item $mark -ErrorAction SilentlyContinue }
"appearance: theme $(if ($Theme) { $Theme } else { 'its own' }), background $(if ($Background) { $Background } else { 'its own' })"
