# Does things in the Windows guest's desktop session from SSH. sshd's sessions have no
# desktop: windows, the overlay, focus and screenshots only exist in the logged-in user's
# interactive session, so these go through scheduled tasks that run there (hidden, through
# wjtest-hidden.vbs).
#
#   wjtest-desktop.ps1 start <file.cmd>          start a batch file there (an app under test)
#                                            unless it runs; it also starts at every login
#                                            from then on (task wjtest-<file name>)
#   wjtest-desktop.ps1 session                   restart the session script and the projects'
#                                            session hooks it runs (C:\wjtest\session.d)
#   wjtest-desktop.ps1 run <file.cmd> [seconds]  run a batch file there, wait for it (default
#                                            1 hour), print its output, exit with its code
param(
  [Parameter(Mandatory = $true)][ValidateSet('start', 'session', 'run')][string]$Action,
  [string]$File,
  [int]$Seconds = 3600
)
$ErrorActionPreference = 'Stop'
$wjtest = 'C:\wjtest'
$cache = "$env:USERPROFILE\.cache\wjtest"
New-Item -ItemType Directory -Force $cache, "$wjtest\run" | Out-Null

function Register-DesktopTask([string]$name, [string]$cmd, [switch]$AtLogon, [switch]$Highest, [switch]$Wait) {
  $w = if ($Wait) { ' wait' } else { '' }
  $action = New-ScheduledTaskAction -Execute 'wscript.exe' -Argument "`"$wjtest\wjtest-hidden.vbs`" `"$cmd`"$w"
  $level = if ($Highest) { 'Highest' } else { 'Limited' }
  $principal = New-ScheduledTaskPrincipal -UserId ([Security.Principal.WindowsIdentity]::GetCurrent().Name) -LogonType Interactive -RunLevel $level
  $settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew
  $triggers = @()
  if ($AtLogon) { $triggers += New-ScheduledTaskTrigger -AtLogOn -User ([Security.Principal.WindowsIdentity]::GetCurrent().Name) }
  $task = if ($triggers) { New-ScheduledTask -Action $action -Principal $principal -Settings $settings -Trigger $triggers }
          else { New-ScheduledTask -Action $action -Principal $principal -Settings $settings }
  Register-ScheduledTask -TaskName $name -InputObject $task -Force | Out-Null
}

switch ($Action) {
  'start' {
    # The project's app (its batch file starts it, with its own arguments and log), in the
    # desktop session now and at every login, as the Linux guests' session hooks start theirs.
    if (-not $File) { throw 'start needs a batch file' }
    $File = (Resolve-Path $File).Path
    $name = 'wjtest-' + [IO.Path]::GetFileNameWithoutExtension($File)
    Register-DesktopTask $name $File -AtLogon -Wait
    if ((Get-ScheduledTask -TaskName $name).State -ne 'Running') {
      Start-ScheduledTask -TaskName $name
      Write-Host "==> started $File in the desktop session"
    }
  }
  'session' {
    # The session script and its hooks (each a PowerShell of its own); a hook closes what
    # its previous run left open itself.
    Get-CimInstance Win32_Process -Filter "Name = 'powershell.exe'" |
      Where-Object { $_.CommandLine -match 'wjtest-session\.ps1|\\wjtest\\session\.d\\' } |
      ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
    Set-Content -Encoding ASCII "$wjtest\run\session.cmd" "@powershell -NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$wjtest\wjtest-session.ps1`""
    Register-DesktopTask 'wjtest-session' "$wjtest\run\session.cmd"
    Start-ScheduledTask -TaskName 'wjtest-session'
    Write-Host '==> restarted the session (and its hooks)'
  }
  'run' {
    if (-not $File -or -not (Test-Path $File)) { throw "no batch file '$File'" }
    $id = [guid]::NewGuid().ToString('N').Substring(0, 8)
    $out = "$wjtest\run\$id.out"
    $rc = "$wjtest\run\$id.rc"
    # Its output into a file, its exit code into another once it ends.
    Set-Content -Encoding ASCII "$wjtest\run\$id.cmd" "@call `"$File`" > `"$out`" 2>&1`r`n@echo %ERRORLEVEL% > `"$rc`""
    $name = "wjtest-run-$id"
    Register-DesktopTask $name "$wjtest\run\$id.cmd" -Highest
    try {
      Start-ScheduledTask -TaskName $name
      $deadline = (Get-Date).AddSeconds($Seconds)
      $shown = 0
      while (-not (Test-Path $rc) -and (Get-Date) -lt $deadline) {
        Start-Sleep -Milliseconds 500
        if (Test-Path $out) {  # pass the output on as it comes
          $lines = @(Get-Content $out -ErrorAction SilentlyContinue)
          if ($lines.Count -gt $shown) { $lines[$shown..($lines.Count - 1)] | Write-Host; $shown = $lines.Count }
        }
      }
      if (-not (Test-Path $rc)) { Write-Host "wjtest-desktop: $File did not finish within $Seconds s"; exit 124 }
      Start-Sleep -Milliseconds 200
      $lines = @(Get-Content $out -ErrorAction SilentlyContinue)
      if ($lines.Count -gt $shown) { $lines[$shown..($lines.Count - 1)] | Write-Host }
      exit [int](Get-Content $rc | Select-Object -First 1).Trim()
    } finally {
      Unregister-ScheduledTask -TaskName $name -Confirm:$false -ErrorAction SilentlyContinue
      Remove-Item "$wjtest\run\$id.*" -Force -ErrorAction SilentlyContinue
    }
  }
}
