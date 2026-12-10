# A tool that's only a download to unpack: CMake, Ninja, uv, PowerShell.
. (Join-Path $PSScriptRoot 'lib.ps1')
Fetch 'download.bin'
Unpack 'download.bin'
