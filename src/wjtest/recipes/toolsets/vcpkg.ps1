# vcpkg: microsoft/vcpkg at the release $VERSION (commit $COMMIT, checked), with its history (a
# project's builtin-baseline needs it), and its own program from bootstrap-vcpkg (which checks it).
. (Join-Path $PSScriptRoot 'lib.ps1')
Write-Host "wjtest: toolset $env:ID ${env:VERSION}: https://github.com/microsoft/vcpkg"
# wjtest's Git, installed before it in this build (PATH has it only once the build is done).
$git = if (Test-Path 'C:\tools\git\cmd\git.exe') { 'C:\tools\git\cmd\git.exe' } else { 'git' }
& $git clone -q https://github.com/microsoft/vcpkg $env:PREFIX
if ($LASTEXITCODE -ne 0) { throw "wjtest: toolset ${env:ID}: cloning vcpkg failed" }
& $git -C $env:PREFIX -c advice.detachedHead=false checkout -q $env:COMMIT
if ($LASTEXITCODE -ne 0 -or (& $git -C $env:PREFIX rev-parse HEAD) -ne $env:COMMIT) { throw "wjtest: toolset ${env:ID}: $env:VERSION isn't commit $env:COMMIT" }
& "$env:PREFIX\bootstrap-vcpkg.bat" -disableMetrics
if ($LASTEXITCODE -ne 0) { throw "wjtest: toolset ${env:ID}: bootstrap-vcpkg failed" }
# Every user builds libraries in it (its buildtrees, packages, downloads), and keeps what it built
# in the cache beside it (VCPKG_DEFAULT_BINARY_CACHE): an environment's own libraries are built into
# it with the layer, so a project's build takes them from there.
New-Item -ItemType Directory -Force 'C:\tools\vcpkg-cache' | Out-Null
icacls $env:PREFIX /grant '*S-1-5-32-545:(OI)(CI)M' /T /Q | Out-Null
icacls 'C:\tools\vcpkg-cache' /grant '*S-1-5-32-545:(OI)(CI)M' /T /Q | Out-Null
