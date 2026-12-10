# Inno Setup, its release's installer, silent, into $PREFIX (ISCC.exe there), for every user.
. (Join-Path $PSScriptRoot 'lib.ps1')
Fetch 'innosetup.exe'
$a = '/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART', '/SP-', '/ALLUSERS', '/NOICONS', "/DIR=`"$env:PREFIX`"", '/LOG=innosetup.log'
$p = Start-Process -FilePath (Join-Path (Get-Location) 'innosetup.exe') -ArgumentList $a -Wait -PassThru
if ($p.ExitCode -ne 0) { Get-Content innosetup.log -Tail 20 -ErrorAction SilentlyContinue; throw "wjtest: toolset ${env:ID}: the installer failed ($($p.ExitCode))" }
if (-not (Test-Path (Join-Path $env:PREFIX 'ISCC.exe'))) { throw "wjtest: toolset ${env:ID}: no ISCC.exe in $env:PREFIX" }
