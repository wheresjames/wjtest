# Node.js. Its npm.ps1 and npx.ps1 go: PowerShell would pick them over npm.cmd, and Windows
# doesn't let scripts run by default.
. (Join-Path $PSScriptRoot 'lib.ps1')
Fetch 'node.zip'
Unpack 'node.zip'
Remove-Item "$env:PREFIX\*.ps1"
