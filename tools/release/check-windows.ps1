# A release's files on a fresh Windows machine (wjtest.toml's release-check-windows;
# tools/release-check puts them in release\): the checksums, the setup program installed
# silently (the command, doctor, the daemon at login), uninstalled silently, then install.ps1
# from the source package.
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$rel = Join-Path $root 'release'
function Ok($m) { Write-Host "  + $m" }
function Step($m) { Write-Host "`n== $m" }
function Fail($m) { Write-Host "release-check-windows: $m"; exit 1 }
# Runs a program and waits for it alone: Start-Process -Wait would wait for what it starts too
# (setup starts wjtestd, which stays).
function RunWait($exe, $arguments, $minutes) {
    $p = [Diagnostics.Process]::Start($exe, $arguments)
    if (-not $p.WaitForExit($minutes * 60000)) { Fail "$exe $arguments didn't finish in $minutes minutes" }
    return $p.ExitCode
}

$setup = Get-ChildItem $rel -Filter 'wjtest-*-windows-x64-setup.exe' | Select-Object -First 1
$sdist = Get-ChildItem $rel -Filter 'wjtest-*.tar.gz' | Select-Object -First 1
if (-not $setup -or -not $sdist) { Fail "release\ has no setup program or source package" }
$v = $sdist.Name -replace '^wjtest-(.*)\.tar\.gz$', '$1'

Step 'checksums (SHA256SUMS)'
foreach ($line in Get-Content (Join-Path $rel 'SHA256SUMS')) {
    $sum, $name = $line -split '\s+', 2
    $f = Join-Path $rel $name
    if (-not (Test-Path $f)) { continue }
    if ((Get-FileHash $f -Algorithm SHA256).Hash.ToLower() -ne $sum) { Fail "$name isn't the file SHA256SUMS names" }
    Ok $name
}
Write-Host ''

Step "the setup program, silently ($($setup.Name) /S)"
$rc = RunWait $setup.FullName '/S /SERVICE=1' 10
if ($rc -ne 0) { Fail "setup exited $rc" }
$dir = Join-Path $env:LOCALAPPDATA 'Programs\wjtest'
$wj = Join-Path $dir 'bin\wjtest.exe'
if (-not (Test-Path $wj)) { Fail "no $wj after setup" }
$got = & $wj --version
if ($got -ne "wjtest $v") { Fail "installed wjtest says '$got', not 'wjtest $v'" }
Ok $got
& $wj help | Out-Null
if ($LASTEXITCODE -ne 0) { Fail 'wjtest help failed' }
Ok 'wjtest help'
& $wj doctor
Ok 'wjtest doctor ran'     # it names what this machine lacks: not a failure here
$up = $false
for ($i = 0; $i -lt 30; $i++) {
    & $wj daemon status *> $null
    if ($LASTEXITCODE -eq 0) { $up = $true; break }
    if ($i -eq 0) { & $wj daemon start *> $null }      # setup starts it at login; now, if it hasn't yet
    Start-Sleep -Seconds 2
}
if (-not $up) { Fail 'wjtestd did not answer after setup' }
& $wj daemon status
Ok 'wjtestd answers'

Step 'uninstalling, silently (uninstall.exe /S)'
& $wj daemon stop *> $null
$rc = RunWait (Join-Path $dir 'uninstall.exe') '/S' 10
if ($rc -ne 0) { Fail "uninstall exited $rc" }
for ($i = 0; $i -lt 60 -and (Test-Path $wj); $i++) { Start-Sleep -Seconds 1 }   # it finishes from a copy of itself
if (Test-Path $wj) { Fail "$wj is still there after uninstalling" }
Ok 'removed'

Step 'install.ps1 from the source package'
$env:WJTEST_SOURCE = 'file:///' + ($sdist.FullName -replace '\\', '/')
$env:WJTEST_SERVICE = '0'
$env:WJTEST_NO_DOCTOR = '1'
& powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $root 'tools\install.ps1')
if ($LASTEXITCODE -ne 0) { Fail "install.ps1 exited $LASTEXITCODE" }
$wj2 = Join-Path $env:USERPROFILE '.local\bin\wjtest.exe'
$got = & $wj2 --version
if ($got -ne "wjtest $v") { Fail "install.ps1's wjtest says '$got', not 'wjtest $v'" }
Ok $got

Write-Host "`nrelease-check-windows: wjtest $v passed"
exit 0
