# Python (python-build-standalone): python3 too, as scripts for other systems call it.
. (Join-Path $PSScriptRoot 'lib.ps1')
Fetch 'python.tar.gz'
Unpack 'python.tar.gz'
Copy-Item "$env:PREFIX\python.exe" "$env:PREFIX\python3.exe"
