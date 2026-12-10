# Microsoft's C++ Build Tools in their usual folder: the workload for C++ programs, with the Windows
# SDK. The bootstrapper is a pinned download; what it then downloads is checked by Microsoft's own
# signatures. C:\wjtest-msvc.txt lists what was installed. $PREFIX has the vsdev command, which sets
# the compiler up and runs something.
. (Join-Path $PSScriptRoot 'lib.ps1')
# Microsoft's folder for each: the year until 2022, then its own version number.
$folder = @{ '2022' = '2022'; '2026' = '18' }[$env:VERSION]
if (-not $folder) { throw "wjtest: toolset ${env:ID}: no folder known for version $env:VERSION" }
$root = "${env:ProgramFiles(x86)}\Microsoft Visual Studio\$folder\BuildTools"
Fetch 'vs_BuildTools.exe'
$s = Get-AuthenticodeSignature 'vs_BuildTools.exe'
if ($s.Status -ne 'Valid' -or $s.SignerCertificate.Subject -notlike '*O=Microsoft Corporation*') { throw "wjtest: toolset ${env:ID}: the installer isn't signed by Microsoft ($($s.Status))" }
Write-Host "wjtest: toolset ${env:ID}: installing (5 to 30 minutes, with nothing shown meanwhile)"
$p = Start-Process -FilePath (Join-Path (Get-Location) 'vs_BuildTools.exe') -Wait -PassThru -ArgumentList '--quiet', '--wait', '--norestart', '--nocache',
  '--installPath', "`"$root`"", '--add', 'Microsoft.VisualStudio.Workload.VCTools', '--includeRecommended'
# 3010: done, but Windows must restart first. tools.ps1 sees the file, once this script is done.
if ($p.ExitCode -eq 3010) { New-Item -ItemType File -Force (Join-Path $PSScriptRoot 'restart') | Out-Null }
elseif ($p.ExitCode -ne 0) {
  # What went wrong is only in its logs.
  Get-ChildItem $env:TEMP -Filter 'dd_*_errors.log' | Where-Object { $_.Length } | ForEach-Object { Get-Content $_.FullName -Tail 20 } | Out-Host
  throw "wjtest: toolset ${env:ID}: installing failed ($($p.ExitCode))"
}
# Its update checker and such, still running: they'd keep this session open.
Get-Process | Where-Object { $_.Path -like '*\Microsoft Visual Studio\*' } | Stop-Process -Force -ErrorAction SilentlyContinue

# From the installer's own record: vswhere.exe doesn't always run over SSH.
$have = Get-ChildItem "$env:ProgramData\Microsoft\VisualStudio\Packages\_Instances\*\state.json" |
  ForEach-Object { Get-Content $_.FullName -Raw | ConvertFrom-Json } | Where-Object { $_.installationPath -eq $root } | Select-Object -First 1
if (-not $have.catalogInfo.productDisplayVersion) { throw "wjtest: toolset ${env:ID}: the Build Tools aren't there after installing" }
$list = @("msvc-build-tools $($have.catalogInfo.productDisplayVersion)")
Get-ChildItem "$root\VC\Tools\MSVC" -Directory | ForEach-Object { $list += "msvc-compiler $($_.Name)" }
Get-ChildItem "${env:ProgramFiles(x86)}\Windows Kits\10\Include" -Directory | ForEach-Object { $list += "windows-sdk $($_.Name)" }
[IO.File]::WriteAllText('C:\wjtest-msvc.txt', ($list -join "`r`n") + "`r`n")

New-Item -ItemType Directory -Force $env:PREFIX | Out-Null
# CC and CXX: CMake takes a GCC on PATH first otherwise. The folder: vcvarsall goes to another if it
# finds one of Visual Studio's. Whether it worked: the architecture it sets, as its exit code doesn't say.
# VCPKG_ROOT: vcvarsall points it at the Build Tools' own vcpkg; one set before (wjtest's vcpkg tool) is kept.
$cmd = @'
@echo off
setlocal
set "VSDEV_A=%VSDEV_ARCH%"
if not defined VSDEV_A set "VSDEV_A=x64"
if "%VSDEV_DONE%"=="%VSDEV_A%" goto run
set "VSCMD_START_DIR=%CD%"
set "VSCMD_SKIP_SENDTELEMETRY=1"
set "VSCMD_ARG_TGT_ARCH="
set "VSDEV_VCPKG=%VCPKG_ROOT%"
call "@ROOT@\VC\Auxiliary\Build\vcvarsall.bat" %VSDEV_A% >nul
if defined VSDEV_VCPKG set "VCPKG_ROOT=%VSDEV_VCPKG%"
set "VSDEV_VCPKG="
if not defined VSCMD_ARG_TGT_ARCH (
  echo vsdev: setting up the compiler for %VSDEV_A% failed. VSDEV_ARCH is x64, x86 or another of vcvarsall's. 1>&2
  exit /b 1
)
set "VSDEV_DONE=%VSDEV_A%"
if not defined CC set "CC=cl"
if not defined CXX set "CXX=cl"
:run
if "%~1"=="" (
  cmd.exe /d /k
  exit /b
)
if "%~2"=="" if not exist "%~1" goto line
%*
exit /b %ERRORLEVEL%
:line
cmd.exe /d /s /c "%~1"
exit /b %ERRORLEVEL%
'@
[IO.File]::WriteAllText("$env:PREFIX\vsdev.cmd", ($cmd.Replace('@ROOT@', $root) -replace "`r?`n", "`r`n") + "`r`n")
