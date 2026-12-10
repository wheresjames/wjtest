# wjtest's part of the Windows guest's desktop session (HKCU Run, at every login): runs the
# projects' session hooks, C:\wjtest\session.d\*.ps1 (from their layers' [prepare.windows]),
# each hidden in a PowerShell of its own, which start whatever their tests need. The
# Windows counterpart of recipes/setup/wjtest-session.
$ErrorActionPreference = 'Stop'
$hooks = 'C:\wjtest\session.d'
$log = "$env:LOCALAPPDATA\wjtest"
New-Item -ItemType Directory -Force $log | Out-Null
Start-Transcript -Path "$log\session.log" | Out-Null
Start-Sleep 3   # let the desktop settle

foreach ($hook in Get-ChildItem "$hooks\*.ps1" -ErrorAction SilentlyContinue | Sort-Object Name) {
  Write-Host "session hook: $($hook.Name)"
  Start-Process powershell.exe -ArgumentList '-NoProfile', '-WindowStyle', 'Hidden', '-ExecutionPolicy', 'Bypass',
    '-File', "`"$($hook.FullName)`""
}
Stop-Transcript | Out-Null
