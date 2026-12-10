# Helpers for the Windows tool installers, dot-sourced by each. They run in
# PowerShell 5.1, elevated, in an empty folder, and are given ID, VERSION, URL, SHA256, PREFIX
# (C:\tools\<id>), FAMILY, ARCH and STRIP. Plain ASCII only: PowerShell 5.1 reads them as ANSI.
$ErrorActionPreference = 'Stop'

# Fetch <file>: $URL to <file>, refused unless its sha256 is $SHA256 (never run unchecked).
function Fetch([string]$file) {
  if (-not $env:SHA256) { throw "wjtest: toolset ${env:ID}: no checksum for $env:ARCH" }
  Write-Host "wjtest: toolset $env:ID ${env:VERSION}: $env:URL"
  curl.exe -fsSL --retry 5 -o $file $env:URL
  if ($LASTEXITCODE -ne 0) { throw "wjtest: toolset ${env:ID}: the download failed (curl $LASTEXITCODE)" }
  $got = (Get-FileHash -Algorithm SHA256 $file).Hash.ToLower()
  if ($got -ne $env:SHA256) { throw "wjtest: toolset ${env:ID}: $env:URL isn't what was pinned (sha256 $got, expected $env:SHA256)" }
}

# Unpack <file>: a .zip or .tar.gz into $PREFIX, without its $STRIP outer folders. Windows' own tar
# reads both. Its full path: a tar of Git's on PATH reads no .zip.
function Unpack([string]$file) {
  New-Item -ItemType Directory -Force $env:PREFIX | Out-Null
  & "$env:SystemRoot\System32\tar.exe" -xf $file "--strip-components=$env:STRIP" -C $env:PREFIX
  if ($LASTEXITCODE -ne 0) { throw "wjtest: toolset ${env:ID}: unpacking failed (tar $LASTEXITCODE)" }
}
