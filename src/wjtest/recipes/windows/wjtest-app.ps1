# The project's application in the Windows guest's desktop session ([check.windows] app in
# wjtest.toml). wjtest deploy writes C:\wjtest\run\app.cmd (the app, its output appended to
# %USERPROFILE%\.cache\wjtest\app.log) and app.name (its program's name), then restarts it;
# wjtest check starts it when it isn't running; the checks' agent (app.py) calls it too.
#
#   wjtest-app.ps1 start [-Fresh]    start it in the desktop session now and at every login
#                                    (scheduled task wjtest-app), unless it runs; -Fresh: a new log
#   wjtest-app.ps1 stop              end it: the task, what it started, any process of its program
#   wjtest-app.ps1 restart [-Fresh]  stop, then start
#   wjtest-app.ps1 ensure            start unless it runs
#   wjtest-app.ps1 status            exit 0 if it runs, 3 if not
param(
  [Parameter(Mandatory = $true)][ValidateSet('start', 'stop', 'restart', 'ensure', 'status')][string]$Action,
  [switch]$Fresh
)
$ErrorActionPreference = 'Stop'
$wjtest = 'C:\wjtest'
$cmd = "$wjtest\run\app.cmd"
$log = "$env:USERPROFILE\.cache\wjtest\app.log"
$name = if (Test-Path "$wjtest\run\app.name") { (Get-Content "$wjtest\run\app.name" -Raw).Trim() } else { '' }
if (-not (Test-Path $cmd)) { Write-Host 'app: none ([check.windows] app)'; exit 0 }

function Get-App {
  if (-not $name) { return @() }
  @(Get-Process -Name $name -ErrorAction SilentlyContinue)
}

function Stop-App {
  Stop-ScheduledTask -TaskName 'wjtest-app' -ErrorAction SilentlyContinue
  # The task's script host and what it started (cmd, the app), as one tree.
  Get-CimInstance Win32_Process -Filter "Name = 'wscript.exe'" | Where-Object { $_.CommandLine -match 'app\.cmd' } |
    ForEach-Object { & taskkill.exe /T /F /PID $_.ProcessId *> $null }
  Get-App | Stop-Process -Force -ErrorAction SilentlyContinue
  $end = (Get-Date).AddSeconds(5)
  while ((Get-App).Count -and (Get-Date) -lt $end) { Start-Sleep -Milliseconds 100 }
}

function Start-App {
  New-Item -ItemType Directory -Force (Split-Path $log) | Out-Null
  if ($Fresh) { Set-Content -Path $log -Value $null -ErrorAction SilentlyContinue }
  & powershell -NoProfile -ExecutionPolicy Bypass -File "$wjtest\wjtest-desktop.ps1" start $cmd
  if ($LASTEXITCODE) { exit $LASTEXITCODE }
}

switch ($Action) {
  'start' { if ((Get-App).Count) { Write-Host "app: $name runs" } else { Start-App } }
  'stop' { Stop-App; Write-Host 'app: stopped' }
  'restart' { Stop-App; Start-App }
  'ensure' { if ((Get-App).Count) { Write-Host "app: $name runs" } else { Start-App } }
  'status' { if ((Get-App).Count) { Write-Host "app: $name runs"; exit 0 } else { Write-Host 'app: not running'; exit 3 } }
}
