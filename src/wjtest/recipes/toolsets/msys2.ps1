# MSYS2 in C:\msys64: its base (a pinned download, a program that unpacks itself), then GCC, make
# (mingw32-make, what CMake's "MinGW Makefiles" runs) and
# $PACKAGES with pacman: the newest ones, checked by their signatures. C:\wjtest-packages.txt
# lists what it got. $PREFIX has the msys2 command, which runs something in a UCRT64 shell.
. (Join-Path $PSScriptRoot 'lib.ps1')
$root = 'C:\msys64'
try { Add-MpPreference -ExclusionPath $root } catch { Write-Warning "Defender exclusion: $_" }
Fetch 'msys2.exe'
$p = Start-Process -FilePath (Join-Path (Get-Location) 'msys2.exe') -ArgumentList '-y', '-oC:\' -Wait -PassThru
if ($p.ExitCode -ne 0) { throw "wjtest: toolset ${env:ID}: unpacking failed ($($p.ExitCode))" }

# The programs of MSYS2's still running (gpg-agent): they'd keep this session open, and files in use.
function StopLeft {
  Get-Process | Where-Object { $_.Path -like "$root\*" } | Stop-Process -Force -ErrorAction SilentlyContinue
}
# A shell line, up to $tries times (mirrors can fail).
function Msys([string]$line, [string]$what, [int]$tries = 1) {
  for ($i = 1; ; $i++) {
    & "$root\usr\bin\bash.exe" -lc $line
    $rc = $LASTEXITCODE
    StopLeft
    if ($rc -eq 0) { return }
    if ($i -ge $tries) { throw "wjtest: toolset ${env:ID}: $what failed ($rc)" }
    Start-Sleep 10
  }
}
$env:MSYSTEM = 'UCRT64'
$env:CHERE_INVOKING = '1'
Msys 'true' 'the first start'
# The keys pacman checks signatures with: over SSH, the first start doesn't set them up.
Msys 'test -d /etc/pacman.d/gnupg || { pacman-key --init && pacman-key --populate msys2; }' 'setting up the keys'
# An update of MSYS2's own core ends every program of it, the updater too: so once for that, whatever
# it says, then for the rest.
try { Msys 'pacman -Syuu --noconfirm --noprogressbar' 'updating' } catch { Write-Host "$_; again" }
Msys 'pacman -Syuu --noconfirm --noprogressbar' 'updating' 3
Msys "pacman -S --needed --noconfirm --noprogressbar mingw-w64-ucrt-x86_64-gcc mingw-w64-ucrt-x86_64-make $env:PACKAGES" 'installing the packages' 3
Msys 'pacman -Q > /c/wjtest-packages.txt && pacman -Scc --noconfirm > /dev/null' 'listing the packages'

New-Item -ItemType Directory -Force $env:PREFIX | Out-Null
$cmd = @('@echo off', 'setlocal', 'set MSYSTEM=UCRT64', 'set CHERE_INVOKING=1', 'set MSYS2_PATH_TYPE=inherit',
  "$root\usr\bin\bash.exe -l `"%~dp0run.sh`" %*", 'exit /b %ERRORLEVEL%')
[IO.File]::WriteAllText("$env:PREFIX\msys2.cmd", ($cmd -join "`r`n") + "`r`n")
# No words: a shell. One: a line of shell. More: a command and its words.
$sh = @('case $# in', '0) exec bash -i ;;', '1) eval "$1" ;;', '*) exec "$@" ;;', 'esac')
[IO.File]::WriteAllText("$env:PREFIX\run.sh", ($sh -join "`n") + "`n")
