# Git for Windows, its portable release (with Git Bash): a program that unpacks itself.
. (Join-Path $PSScriptRoot 'lib.ps1')
Fetch 'git.exe'
$p = Start-Process -FilePath (Join-Path (Get-Location) 'git.exe') -ArgumentList '-y', "-o$env:PREFIX" -Wait -PassThru
if ($p.ExitCode -ne 0) { throw "wjtest: toolset ${env:ID}: unpacking failed ($($p.ExitCode))" }
