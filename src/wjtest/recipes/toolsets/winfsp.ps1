# WinFsp, its release's installer (into Program Files, where VirtioFsSvc looks for it).
. (Join-Path $PSScriptRoot 'lib.ps1')
Fetch 'winfsp.msi'
$p = Start-Process msiexec.exe -Wait -PassThru -ArgumentList '/i', (Join-Path (Get-Location) 'winfsp.msi'), '/qn', '/norestart'
if ($p.ExitCode -ne 0 -and $p.ExitCode -ne 3010) { throw "wjtest: toolset ${env:ID}: msiexec failed ($($p.ExitCode))" }
