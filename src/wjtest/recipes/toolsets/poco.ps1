# The POCO C++ Libraries $VERSION from their source release (pinned, checked), built with the
# environment's MSVC by wjtest's CMake and Ninja (installed before it in this build: PATH has them
# only once the build is done), as DLLs, Debug and Release both (a program's Debug build needs the
# Debug ones: their C++ runtime differs), into $PREFIX. Crypto, NetSSL and JWT need OpenSSL, which
# isn't there: they're left out.
. (Join-Path $PSScriptRoot 'lib.ps1')
$vsdev = @('C:\tools\msvc2022\vsdev.cmd', 'C:\tools\msvc2026\vsdev.cmd') | Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $vsdev) { throw "wjtest: toolset ${env:ID}: it's built with msvc2022 or msvc2026, and neither is installed" }
Fetch 'poco.tar.gz'
New-Item -ItemType Directory -Force 'src' | Out-Null
& "$env:SystemRoot\System32\tar.exe" -xf 'poco.tar.gz' '--strip-components=1' -C 'src'
if ($LASTEXITCODE -ne 0) { throw "wjtest: toolset ${env:ID}: unpacking failed (tar $LASTEXITCODE)" }
Remove-Item 'poco.tar.gz'

# The compiler's environment (cl, the Windows SDK, CC, CXX), as vsdev gives it.
& cmd.exe /d /c "$vsdev set" | ForEach-Object {
  if ($_ -match '^([^=]+)=(.*)$') { [Environment]::SetEnvironmentVariable($Matches[1], $Matches[2], 'Process') }
}
if ($LASTEXITCODE -ne 0) { throw "wjtest: toolset ${env:ID}: setting up the compiler (vsdev) failed" }

# One configuration per build folder, both installed to the same place: the Debug libraries' names
# end in d (PocoFoundationd.dll), and CMake's package files have each configuration's. Its output
# goes to a log, shown in part when a step fails.
$cmake = 'C:\tools\cmake\bin\cmake.exe'
$opts = @('-G', 'Ninja', '-DCMAKE_MAKE_PROGRAM=C:\tools\ninja\ninja.exe', "-DCMAKE_INSTALL_PREFIX=$env:PREFIX",
  '-DENABLE_CRYPTO=OFF', '-DENABLE_NETSSL=OFF', '-DENABLE_JWT=OFF', '-DENABLE_DATA_MYSQL=OFF', '-DENABLE_DATA_POSTGRESQL=OFF',
  '-DENABLE_DATA_ODBC=ON', '-DENABLE_APACHECONNECTOR=OFF', '-DENABLE_TESTS=OFF', '-DENABLE_SAMPLES=OFF')
# Continue: PowerShell 5.1 stops at a native command's first line to a redirected stderr otherwise.
function Step([string]$log, [string[]]$what) {
  $ErrorActionPreference = 'Continue'
  & $cmake @what *>> $log
  if ($LASTEXITCODE -ne 0) {
    Get-Content $log -Tail 40 | Out-Host
    throw "wjtest: toolset ${env:ID}: cmake $($what[0]) failed ($LASTEXITCODE)"
  }
}
foreach ($c in 'Debug', 'Release') {
  Write-Host "wjtest: toolset ${env:ID}: building its $c libraries"
  Step "build-$c.log" (@('-S', 'src', '-B', "build-$c", "-DCMAKE_BUILD_TYPE=$c") + $opts)
  Step "build-$c.log" @('--build', "build-$c")
  Step "build-$c.log" @('--install', "build-$c")
}
if (-not (Test-Path "$env:PREFIX\bin\PocoFoundation.dll") -or -not (Test-Path "$env:PREFIX\bin\PocoFoundationd.dll")) {
  throw "wjtest: toolset ${env:ID}: its libraries aren't where they should be"
}
