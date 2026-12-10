# Qt $VERSION for MSVC (64-bit), by aqtinstall's own program (pinned, checked): it fetches Qt's
# open-source packages from Qt's servers and checks each against Qt's list of their checksums.
. (Join-Path $PSScriptRoot 'lib.ps1')
Fetch 'aqt.exe'
New-Item -ItemType Directory -Force $env:PREFIX | Out-Null
& .\aqt.exe install-qt windows desktop $env:VERSION win64_msvc2022_64 -O $env:PREFIX
if ($LASTEXITCODE -ne 0) { throw "wjtest: toolset ${env:ID}: aqtinstall failed ($LASTEXITCODE)" }
if (-not (Test-Path "$env:PREFIX\$env:VERSION\msvc2022_64\bin\qtpaths.exe")) { throw "wjtest: toolset ${env:ID}: Qt isn't where it should be" }
