# SSHFS-Win, its release's installer (on WinFsp: the winfsp tool, which it requires, comes first).
. (Join-Path $PSScriptRoot 'lib.ps1')
Fetch 'sshfs-win.msi'
$p = Start-Process msiexec.exe -Wait -PassThru -ArgumentList '/i', (Join-Path (Get-Location) 'sshfs-win.msi'), '/qn', '/norestart'
if ($p.ExitCode -ne 0 -and $p.ExitCode -ne 3010) { throw "wjtest: toolset ${env:ID}: msiexec failed ($($p.ExitCode))" }
