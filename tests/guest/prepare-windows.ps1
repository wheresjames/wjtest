# wjtest's own layer on a Windows machine (wjtest.toml [prepare.windows]): Python, which
# the guest checks (tests/guest/run.py) and wjtest's agent need. Run elevated, once, when
# `wjtest prepare windows11` (or a lease) builds the layer.
#
# Images whose toolchain layer installed it already have it (C:\tools\python); a generic image
# gets it here, the same way: the python.org build from nuget.org.
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$series = '3.12'
$dir = 'C:\tools\python'

function Works([string]$exe) {
  # Not the Microsoft Store's python.exe stub, which only opens the Store.
  try { & $exe -c 'import sys; print(sys.version)' 2>$null; return $LASTEXITCODE -eq 0 } catch { return $false }
}

if ((Works 'python') -or (Works "$dir\python.exe")) {
  Write-Host "==> Python is there already"
} else {
  # Windows on ARM: the native ARM64 build (nuget's pythonarm64), not the x64 one under emulation.
  $pkg = if ($env:PROCESSOR_ARCHITECTURE -eq 'ARM64') { 'pythonarm64' } else { 'python' }
  Write-Host "==> installing Python $series (nuget.org, $pkg)"
  $versions = (Invoke-RestMethod -UseBasicParsing "https://api.nuget.org/v3-flatcontainer/$pkg/index.json").versions |
    Where-Object { $_ -match "^$([regex]::Escape($series))\.[0-9]+$" }
  $ver = $versions | Sort-Object { [version]$_ } | Select-Object -Last 1
  if (-not $ver) { throw "no Python $series.x on nuget.org" }
  $zip = Join-Path $env:TEMP "python.$ver.zip"
  for ($i = 1; ; $i++) {
    try { Invoke-WebRequest -UseBasicParsing "https://api.nuget.org/v3-flatcontainer/$pkg/$ver/$pkg.$ver.nupkg" -OutFile $zip; break }
    catch { if ($i -ge 3) { throw "download failed ($_)" }; Start-Sleep 10 }
  }
  $tmp = Join-Path $env:TEMP 'python-nupkg'
  Remove-Item -Recurse -Force $tmp, $dir -ErrorAction SilentlyContinue
  Expand-Archive $zip $tmp -Force
  New-Item -ItemType Directory -Force (Split-Path $dir) | Out-Null
  Move-Item "$tmp\tools" $dir
  Remove-Item -Recurse -Force $tmp, $zip -ErrorAction SilentlyContinue
  if (-not (Works "$dir\python.exe")) { throw "Python $ver doesn't run from $dir" }
}

# On the machine's PATH, ahead of the Store's stub: the desktop session's checks run `python`.
$path = [Environment]::GetEnvironmentVariable('Path', 'Machine')
if (Test-Path "$dir\python.exe") {
  $parts = @($dir, "$dir\Scripts") + (($path -split ';') | Where-Object { $_ -and $_ -ne $dir -and $_ -ne "$dir\Scripts" })
  [Environment]::SetEnvironmentVariable('Path', ($parts -join ';'), 'Machine')
}
Write-Host "==> wjtest's layer is ready"
