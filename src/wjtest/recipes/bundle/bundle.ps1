# wjtest-bundle FOLDER-OR-PROGRAM...: every DLL from MSYS2 (UCRT64) that a program or library in
# the folder imports goes beside it, and theirs in turn, read from their import tables (MSYS2's
# ldd misses some); an sdl2-compat SDL2.dll gets the SDL3.dll it opens by name.
# MSVC builds don't need it: link the runtime in (/MT, or +crt-static for Rust).
function wjtest-bundle {
  $bin = 'C:\msys64\ucrt64\bin'
  if (-not (Test-Path "$bin\objdump.exe")) { throw 'wjtest-bundle: needs MSYS2 with binutils ([packages] msys2 = ["mingw-w64-ucrt-x86_64-binutils"])' }
  if (-not $args) { throw 'wjtest-bundle: name the folders (or programs) to bundle' }
  foreach ($a in $args) {
    if (-not (Test-Path $a)) { throw "wjtest-bundle: ${a}: not there" }
    $dir = if (Test-Path $a -PathType Container) { (Resolve-Path $a).Path } else { Split-Path (Resolve-Path $a).Path }
    $n = 0
    do {
      $added = 0
      foreach ($f in Get-ChildItem $dir -Recurse -Include *.exe, *.dll, *.pyd) {
        foreach ($m in (& "$bin\objdump.exe" -p $f.FullName | Select-String 'DLL Name: (\S+)')) {
          $d = $m.Matches[0].Groups[1].Value
          if (-not (Test-Path (Join-Path $f.DirectoryName $d)) -and (Test-Path "$bin\$d")) {
            Copy-Item "$bin\$d" $f.DirectoryName; $added++
          }
        }
        if ($f.Name -eq 'SDL2.dll' -and -not (Test-Path (Join-Path $f.DirectoryName 'SDL3.dll')) -and (Test-Path "$bin\SDL3.dll") -and
            (Select-String -Path $f.FullName -Pattern 'SDL3' -SimpleMatch -Quiet)) {
          Copy-Item "$bin\SDL3.dll" $f.DirectoryName; $added++
        }
      }
      $n += $added
    } while ($added)
    Write-Host "wjtest-bundle: $n DLLs into $dir"
  }
  $global:LASTEXITCODE = 0
}
