# NSIS, its release's installer, silent (/S), into $PREFIX (/D=: last, and never quoted).
. (Join-Path $PSScriptRoot 'lib.ps1')
Fetch 'nsis-setup.exe'
$p = Start-Process -FilePath (Join-Path (Get-Location) 'nsis-setup.exe') -ArgumentList '/S', "/D=$env:PREFIX" -Wait -PassThru
if ($p.ExitCode -ne 0) { throw "wjtest: toolset ${env:ID}: the installer failed ($($p.ExitCode))" }
if (-not (Test-Path (Join-Path $env:PREFIX 'makensis.exe'))) { throw "wjtest: toolset ${env:ID}: no makensis.exe in $env:PREFIX" }
