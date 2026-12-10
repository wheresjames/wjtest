# Install wjtest from source on Windows, for this user only (section 7). Running it
# again upgrades. Nothing here needs an administrator.
#
#   irm https://raw.githubusercontent.com/wheresjames/wjtest/master/tools/install.ps1 | iex
#   powershell -ExecutionPolicy Bypass -File tools\install.ps1      # from this checkout
#
# `irm | iex` takes no arguments, so the options are environment variables, set first
# ($env:WJTEST_REF = "v1.0.0"):
#   WJTEST_REF       what to install from GitHub: a tag or a branch (default master)
#   WJTEST_SOURCE    a checkout's folder, or a source archive's URL; run from a checkout, the
#                    checkout is the default
#   WJTEST_EDITABLE  1: install the checkout in place, so edits take effect
#   WJTEST_QT        pyside6 (default) or none: the tray's Qt
#   WJTEST_STOP      1: wjtestd or the tray is running: stop them for the upgrade, then start
#                    them again. Its tests and leases stop with it
#   WJTEST_NO_DOCTOR 1: don't run `wjtest doctor` at the end
#   WJTEST_SERVICE   1 or 0: start wjtest at login (`wjtest service install`: wjtestd, and with it
#                    the tray), or not, without asking. Asked otherwise, in an interactive window;
#                    without one: not
#
# What it does:
#   1. checks the system: Windows 10 or 11 (11 is the one tested), x64 or ARM64;
#   2. gets uv (https://docs.astral.sh/uv) when it's missing; uv brings Python 3.11+ too;
#   3. `uv tool install`s wjtest, with PySide6 for the tray; the command in %USERPROFILE%\.local\bin;
#   4. runs `wjtest doctor`.
#
# `uv tool uninstall wjtest` removes it; wjtest's data (%LOCALAPPDATA%\wjtest) and settings
# (%APPDATA%\wjtest) stay. VMs on Windows itself don't work yet: docs/windows-node.md has a node
# inside WSL2 for that.

$WjtestScript = $PSCommandPath    # empty under `irm | iex`

# All of it in a script block: under `iex`, `exit` would close the user's window, so a failure
# throws and is caught at the end.
& {
    # Not 'Stop': Windows PowerShell 5.1 turns a program's stderr into a terminating error
    # when the output is redirected (a broken install's `wjtest version` writes a traceback;
    # uv writes its progress there). Exit codes and Fail are checked instead.
    $ErrorActionPreference = 'Continue'
    $Repo = if ($env:WJTEST_REPO) { $env:WJTEST_REPO } else { 'wheresjames/wjtest' }
    $Ref = $env:WJTEST_REF
    $Source = $env:WJTEST_SOURCE
    $Editable = $env:WJTEST_EDITABLE -eq '1'
    $Qt = if ($env:WJTEST_QT) { $env:WJTEST_QT.ToLower() } else { 'pyside6' }
    $Stop = $env:WJTEST_STOP -eq '1'
    $Doctor = $env:WJTEST_NO_DOCTOR -ne '1'
    $AtLogin = $env:WJTEST_SERVICE

    function Step($m) { Write-Host "`n==> $m" -ForegroundColor White }
    function Say($m) { Write-Host $m }
    function Fail($m) { throw [System.InvalidOperationException]::new($m) }

    try {
        # ---- 1. The system --------------------------------------------------------------------
        Step 'Checking this computer'
        if ($PSVersionTable.PSEdition -eq 'Core' -and -not $IsWindows) {
            Fail 'this script is for Windows; on Linux and macOS use tools/install.sh'
        }
        $build = [Environment]::OSVersion.Version.Build
        if ($build -lt 17763) { Fail "wjtest needs Windows 10 (1809) or newer; this is build $build" }
        $arch = if ($env:PROCESSOR_ARCHITEW6432) { $env:PROCESSOR_ARCHITEW6432 } else { $env:PROCESSOR_ARCHITECTURE }
        switch ($arch) {
            'AMD64' { $arch = 'x64' }
            'ARM64' { $arch = 'ARM64' }
            default { Fail "wjtest needs 64-bit Windows (x64 or ARM64); this is $arch" }
        }
        $win = if ($build -ge 22000) { 'Windows 11' } else { 'Windows 10' }
        Say "$win (build $build), $arch"
        if ($build -lt 22000) { Say 'wjtest is tested on Windows 11; Windows 10 should work, but nobody has tried it' }
        if ($arch -eq 'ARM64') { Say "Windows on ARM hasn't been tried yet" }
        if ($Qt -notin 'pyside6', 'none') { Fail "WJTEST_QT is pyside6 or none, not $Qt" }

        # Run from a checkout (not through iex): install that checkout, unless WJTEST_SOURCE or
        # WJTEST_REF says otherwise.
        if (-not $Source -and -not $Ref -and $WjtestScript) {
            $here = Split-Path (Split-Path $WjtestScript -Parent) -Parent
            $pp = Join-Path $here 'pyproject.toml'
            if ((Test-Path $pp) -and (Select-String -Path $pp -Pattern '^name = "wjtest"' -Quiet)) { $Source = $here }
        }
        if (-not $Source) { $Source = "https://github.com/$Repo/archive/$(if ($Ref) { $Ref } else { 'master' }).zip" }
        $isDir = Test-Path $Source -PathType Container
        if ($isDir) {
            $Source = (Resolve-Path $Source).Path
            $pp = Join-Path $Source 'pyproject.toml'
            if (-not ((Test-Path $pp) -and (Select-String -Path $pp -Pattern '^name = "wjtest"' -Quiet))) {
                Fail "$Source isn't a wjtest checkout"
            }
        } elseif ($Editable) {
            Fail 'WJTEST_EDITABLE needs a checkout''s folder (WJTEST_SOURCE, or run this script from the checkout)'
        }

        # ---- 2. uv ----------------------------------------------------------------------------------
        Step 'Getting uv'
        $places = @($env:XDG_BIN_HOME, (Join-Path $HOME '.local\bin'), $(if ($env:CARGO_HOME) { Join-Path $env:CARGO_HOME 'bin' })) |
            Where-Object { $_ } | ForEach-Object { Join-Path $_ 'uv.exe' }
        $uv = (Get-Command uv -ErrorAction SilentlyContinue).Source
        if (-not $uv) { $uv = $places | Where-Object { Test-Path $_ } | Select-Object -First 1 }
        if (-not $uv) {
            # In its own PowerShell: its installer may `exit`.
            powershell -NoProfile -ExecutionPolicy Bypass -Command 'irm https://astral.sh/uv/install.ps1 | iex'
            $uv = $places | Where-Object { Test-Path $_ } | Select-Object -First 1
            if (-not $uv) { Fail "uv's installer ran, but uv isn't where it puts it" }
        }
        Say (& $uv --version)
        $bindir = (& $uv tool dir --bin).Trim()
        $tooldir = (& $uv tool dir).Trim()
        $wj = Join-Path $bindir 'wjtest.exe'

        # ---- 3. wjtest ------------------------------------------------------------------------------
        Step 'Installing wjtest'
        # A developer's editable install is replaced only by another checkout.
        $du = Get-ChildItem (Join-Path $tooldir 'wjtest\Lib\site-packages') -Filter 'wjtest-*.dist-info' -Directory -ErrorAction SilentlyContinue |
            ForEach-Object { Join-Path $_.FullName 'direct_url.json' } | Where-Object { Test-Path $_ } | Select-Object -First 1
        if (-not $Editable -and -not $isDir -and $du -and (Select-String -Path $du -Pattern '"editable":\s*true' -Quiet)) {
            Fail "wjtest is installed from a checkout, in place. Installing from $Source would replace it:`nuninstall it first (uv tool uninstall wjtest), or install a checkout (WJTEST_SOURCE and WJTEST_EDITABLE=1)"
        }

        # Windows keeps running programs' files locked: everything running from this install
        # (wjtestd, the tray, the widget, a command in another window) has to stop before its
        # files can be replaced. uv's wjtest.exe and the environment's python.exe start the real
        # Python as a child, so children count too.
        # wjtestd's Startup folder entry, and whether it runs this install's Python: the entry runs a
        # .cmd in wjtest's state folder, which names it (this install's, or another's).
        function Ours {
            $vbs = Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs\Startup\wjtest-daemon.vbs'
            if (-not (Test-Path $vbs)) { return $false }
            $text = Get-Content $vbs -Raw
            foreach ($m in [regex]::Matches($text, '[A-Za-z]:\\[^"\r\n]+?\.cmd')) {
                if (Test-Path $m.Value) { $text += Get-Content $m.Value -Raw }
            }
            return $text.ToLower().Contains("$tooldir\wjtest\".ToLower())
        }
        function Users {
            $all = @(Get-CimInstance Win32_Process)
            $mine = "$tooldir\wjtest\".ToLower()
            $roots = @($all | Where-Object {
                $_.ProcessId -ne $PID -and (
                    ($_.ExecutablePath -and ($_.ExecutablePath.ToLower().StartsWith($mine) -or $_.ExecutablePath -eq $wj)) -or
                    ($_.CommandLine -and ($_.CommandLine.ToLower().Contains($mine) -or $_.CommandLine.ToLower().Contains($wj.ToLower())))) })
            $ids = @{}
            $roots | ForEach-Object { $ids[$_.ProcessId] = $true }
            do {
                $more = @($all | Where-Object { $ids.ContainsKey($_.ParentProcessId) -and -not $ids.ContainsKey($_.ProcessId) })
                $more | ForEach-Object { $ids[$_.ProcessId] = $true }
            } while ($more.Count)
            @($all | Where-Object { $ids.ContainsKey($_.ProcessId) })
        }
        $running = $false
        $service = $false
        $others = @()
        if (Test-Path $wj) {
            $was = (& $wj version 2>$null | Select-Object -First 1)
            if ($was) { Say "installed now: $was" }
            & $wj daemon status 2>$null | Out-Null
            $daemon = $LASTEXITCODE -eq 0
            $users = @(Users)
            $others = @($users | Where-Object { $_.CommandLine -notmatch 'daemon\s+run' })
            if ($daemon -or $users.Count) {
                $what = @($(if ($daemon) { 'wjtestd' }), $(if ($others.Count) { 'another wjtest program (the tray, the widget, a command)' })) | Where-Object { $_ }
                if (-not $what) { $what = @('a wjtest program') }
                $is, $their, $them = if (@($what).Count -gt 1) { 'are', 'their', 'them' } else { 'is', 'its', 'it' }
                if (-not $Stop) {
                    Fail "$($what -join ' and ') $is running, and Windows won't let $their files be replaced.`nStop $them (wjtest daemon stop: its tests and leases stop too; quit the tray) and run this again, or set `$env:WJTEST_STOP = '1' first"
                }
                $running = $daemon
                # Run by this install's Startup folder entry? Then `service install` starts it
                # again; else it was started by hand, and is again. The entry runs a .cmd in
                # wjtest's state folder, which names the Python: this install's, or another's.
                $service = $daemon -and (Ours)
                if ($daemon) {
                    & $wj daemon stop
                    if ($LASTEXITCODE -ne 0) { Fail "wjtestd didn't stop (above); nothing was changed" }
                }
                # Whatever is left (the daemon's helpers too, if it was slow to go).
                Users | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
                for ($i = 0; $i -lt 20 -and @(Users).Count; $i++) { Start-Sleep -Milliseconds 500 }
                if (@(Users).Count) { Fail "some wjtest programs didn't stop: close them, and run this again" }
            }
        }

        $uvargs = @('tool', 'install', '--reinstall')
        if ($Qt -eq 'pyside6') { $uvargs += @('--with', 'PySide6-Essentials') }
        if ($isDir) {
            Say "from $Source$(if ($Editable) { ' (in place)' })"
            if ($Editable) { $uvargs += @('-e', $Source) } else { $uvargs += $Source }
        } else {
            Say "from $Source"
            $uvargs += "wjtest @ $Source"
        }
        & $uv @uvargs
        if ($LASTEXITCODE -ne 0) {
            if ($Source -like 'https://github.com/*') {
                Fail "couldn't install from $Source. If the repository isn't public (yet), clone it and run`ntools\install.ps1 in the checkout"
            }
            Fail "uv couldn't install wjtest. It may have removed part of the old install: run this again`n(after closing what the error names, if it's a file in use)"
        }
        if (-not ($env:Path -split ';' | Where-Object { $_ -eq $bindir })) { $env:Path = "$bindir;$env:Path" }
        Say "installed: $(& $wj version 2>$null | Select-Object -First 1)"

        if ($running) {
            Step 'Starting wjtestd again'
            # The daemon starts the tray again by itself, where someone is at the desktop.
            if ($service) { & $wj service install } else { & $wj daemon start }
            if ($LASTEXITCODE -ne 0) { Say "it didn't start: wjtest daemon start, and wjtest daemon run to see why" }
        } elseif ($others.Count) {
            Say "wjtest programs were stopped for the upgrade: start the tray again with 'wjtest tray'"
        }

        # ---- 4. What's still missing ------------------------------------------------------------------
        $checked = ''
        if ($Doctor) {
            Step 'Checking what wjtest needs (wjtest doctor)'
            & $wj doctor
            $checked = if ($LASTEXITCODE -eq 0) { 'ok' } else { 'missing' }
        }

        # ---- 5. Starting at login (wjtest service install): asked, unless said or set up already ---------
        $started = ''
        if (Ours) {
            $started = 'had'                 # set up before (and restarted above, if it was running)
        } elseif (-not $AtLogin -and [Environment]::UserInteractive -and -not [Console]::IsInputRedirected) {
            Write-Host ''
            $answer = Read-Host 'Start wjtest at login, with its tray icon? [Y/n]'
            $AtLogin = if ($answer -match '^[nN]') { '0' } else { '1' }
        }
        if ($AtLogin -eq '1' -and -not $started) {
            Step 'Starting wjtest at login (wjtest service install)'
            & $wj service install
            $started = if ($LASTEXITCODE -eq 0) { 'now' } else { 'failed' }
        }

        # ---- 6. The end: that it's installed, then what to know, then what to do ----------------------
        $version = & $wj version 2>$null | Select-Object -First 1
        Write-Host ''
        Write-Host "$([char]0x2713) $(if ($version) { $version } else { 'wjtest' }) is installed" -ForegroundColor Green -NoNewline
        Write-Host " ($wj)"

        Write-Host "`nGood to know" -ForegroundColor White
        $userPath = [Environment]::GetEnvironmentVariable('Path', 'User')
        if (-not ($userPath -split ';' | Where-Object { $_ -eq $bindir })) {
            Say "- The wjtest command isn't on your PATH for new windows: run '$uv tool update-shell', then open"
            Say '  a new window (this one has it already).'
        } else {
            Say '- Open a new window for the wjtest command (this one has it already).'
        }
        switch ($checked) {
            'ok' { Say '- wjtest doctor found everything wjtest uses here.' }
            'missing' {
                Say "- Some of what wjtest uses isn't here (the $([char]0x2717) lines above). wjtest runs without it; what"
                Say "  needs it doesn't, until it's there: each line says how. Then run 'wjtest doctor' again."
            }
            default { Say "- Doctor wasn't run (WJTEST_NO_DOCTOR): 'wjtest doctor' says what else wjtest needs here." }
        }
        Say '- VMs on Windows itself need a node inside WSL2 for now: docs/windows-node.md.'
        if ($Qt -eq 'none') { Say '- The tray needs Qt: run this again without WJTEST_QT=none.' }
        switch ($started) {
            'had' { Say "- wjtest starts at login already (wjtest service uninstall: not any more)." }
            'now' {
                if ((Get-Process -Id $PID).SessionId -eq 0) {
                    # Over SSH: wjtestd runs outside the desktop (session 0), where no tray can show.
                    Say '- wjtest starts at login, and runs now, outside the desktop (this is an SSH session):'
                    Say '  its tray icon appears after the computer restarts, in the taskbar corner.'
                } else {
                    Say '- wjtest starts at login, and runs now. Its tray icon is in the taskbar corner (^ shows'
                    Say '  the hidden ones).'
                }
                Say "  'wjtest service uninstall' and 'wjtest tray uninstall' undo it."
            }
            'failed' { Say "- Starting wjtest at login didn't work (above): 'wjtest service install' tries again." }
        }
        Say "- 'uv tool uninstall wjtest' removes it; wjtest's settings and data stay."

        Write-Host "`nNext" -ForegroundColor White
        if ($started -in 'now', 'had') { Say "- 'wjtest ui' opens the web page (or the tray's menu)." }
        else { Say "- 'wjtest service install' starts wjtest at login; 'wjtest ui' opens the web page." }
    } catch [System.InvalidOperationException] {
        Write-Host "error: $($_.Exception.Message)" -ForegroundColor Red
    }
}
