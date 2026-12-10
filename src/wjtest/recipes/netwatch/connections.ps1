# Which process makes each connection and lookup in a Windows guest (wjtest's netwatch.py, the
# VM page's Network tab): the Windows Filtering Platform's audit events (5156 allowed, 5157
# blocked, with the program) and the DNS client's events (3006, from the program that asked).
# Run as tester (an administrator) over SSH for as long as the watch lasts; the same lines as
# connections.bt's, tab-separated, each after the event's time (@<Unix ms>):
#
#   @<ms> N <tcp|udp> <pid> <name> <4|6> <address> <port> <parent pid> <parent name> <ancestors…>
#   @<ms> D <function> <pid> <name> <name looked up> <parent pid> <parent name> <ancestors…>
#   . <ms>                                  each second: alive, and the guest's clock
#
# The events come as they're written (an event log subscription, not a query each second: the
# trace takes next to no CPU while nothing happens).
#
# It switches on the auditing it reads, noting first how it was; $Mode = 'restore' (wjtest's,
# when the watch ends) sets it back and ends the trace. Windows' sshd leaves a session's
# processes running when the connection goes, so it also looks after itself: one at a time (a
# new one ends the one before, by the process id it left in a file), and each for ten minutes
# at most (wjtest starts the next one as it ends).
#
# wjtest puts $Mode = 'trace' or 'restore' before this.
$ErrorActionPreference = 'Continue'
$out = [Console]::Out
function Say($line) { $out.WriteLine($line); $out.Flush() }
function Ms($t) { ([DateTimeOffset]$t).ToUnixTimeMilliseconds() }
$pidFile = Join-Path $env:TEMP 'wjtest-netwatch.pid'
$wasFile = Join-Path $env:TEMP 'wjtest-netwatch-was.txt'
# Filtering Platform Connection, by its GUID (the name is translated on other languages).
$guid = '{0CCE9226-69AE-11D9-BED3-505054503030}'
$dnsLog = 'Microsoft-Windows-DNS-Client/Operational'

function EndEarlier {
  if (-not (Test-Path $pidFile)) { return }
  $old = Get-Content $pidFile -ErrorAction SilentlyContinue
  # Only an earlier trace: after a reboot the id may be another program's (the app under test).
  if ($old -match '^\d+$' -and [int]$old -ne $PID) {
    $p = Get-CimInstance Win32_Process -Filter "ProcessId=$([int]$old)" -ErrorAction SilentlyContinue
    if ($p -and $p.Name -eq 'powershell.exe' -and $p.CommandLine -like '*-EncodedCommand*') {
      Stop-Process -Id ([int]$old) -Force -ErrorAction SilentlyContinue
    }
  }
}

if ($Mode -eq 'restore') {
  EndEarlier
  Remove-Item $pidFile -ErrorAction SilentlyContinue
  if (Test-Path $wasFile) {
    $was = @(Get-Content $wasFile)
    $v = 0
    if ($was.Count -gt 0 -and $was[0] -match '^\d+$') { $v = [int]$was[0] }
    $s = if ($v -band 1) { 'enable' } else { 'disable' }
    $f = if ($v -band 2) { 'enable' } else { 'disable' }
    auditpol /set /subcategory:"$guid" /success:$s /failure:$f 2>&1 | Out-Null
    if ($was.Count -gt 1 -and $was[1] -eq 'False') { wevtutil sl $dnsLog /e:false 2>&1 | Out-Null }
    Remove-Item $wasFile -ErrorAction SilentlyContinue
  }
  Say "WJTEST-RESTORED"
  exit 0
}

EndEarlier
Set-Content $pidFile $PID
$until = (Get-Date).AddMinutes(10)

# How the auditing was before wjtest's first trace (kept across the ten-minute restarts): the
# subcategory's value in a backup of the policy (0 none, 1 success, 2 failure, 3 both: the same
# in every language), and whether the DNS client's log was on.
if (-not (Test-Path $wasFile)) {
  $bak = Join-Path $env:TEMP "wjtest-audit-$PID.csv"
  $v = 0
  auditpol /backup /file:"$bak" 2>&1 | Out-Null
  if (Test-Path $bak) {
    $row = Import-Csv $bak | Where-Object { $_.'Subcategory GUID' -eq $guid } | Select-Object -First 1
    if ($row -and $row.'Setting Value' -match '^\d+$') { $v = [int]$row.'Setting Value' }
    Remove-Item $bak -ErrorAction SilentlyContinue
  }
  $dnsOn = (Get-WinEvent -ListLog $dnsLog -ErrorAction SilentlyContinue).IsEnabled
  Set-Content $wasFile @("$v", "$dnsOn")
}
auditpol /set /subcategory:"$guid" /success:enable /failure:enable 2>&1 | Out-Null
if ($LASTEXITCODE -ne 0) { Say "WJTEST-NO-ADMIN"; exit 3 }
wevtutil sl $dnsLog /e:true 2>&1 | Out-Null

$procs = @{}
function Refresh {
  $script:procs = @{}
  foreach ($p in Get-CimInstance Win32_Process -Property ProcessId, ParentProcessId, Name) {
    $script:procs[[int]$p.ProcessId] = @(($p.Name -replace '\.exe$', ''), [int]$p.ParentProcessId)
  }
}
# name, parent pid, parent name, then the names above it (five at most; a parent id that's
# been reused can loop, so each process once).
function Who([int]$id, [string]$app) {
  if (-not $procs.ContainsKey($id)) { Refresh }
  # The running process's own spelling (the audit event's path is lower case), else the path's.
  $name = if ($procs.ContainsKey($id)) { $procs[$id][0] } elseif ($app) { [IO.Path]::GetFileNameWithoutExtension($app) } else { "pid$id" }
  $ppid = if ($procs.ContainsKey($id)) { $procs[$id][1] } else { 0 }
  # (A process already gone, as a short one may be by its event: parent unknown, not pid 0's.)
  $pname = if ($ppid -and $procs.ContainsKey($ppid)) { $procs[$ppid][0] } else { "?" }
  $up = @(); $seen = @{}; $seen[$id] = 1; $seen[$ppid] = 1
  $cur = if ($ppid -and $procs.ContainsKey($ppid)) { $procs[$ppid][1] } else { 0 }
  while ($up.Count -lt 5 -and $cur -and $procs.ContainsKey($cur) -and -not $seen.ContainsKey($cur)) {
    $seen[$cur] = 1
    $up += $procs[$cur][0]
    $cur = $procs[$cur][1]
  }
  if (-not $up.Count) { $up = @("?") }
  return @($name, $ppid, $pname, ($up -join "`t"))
}
function Fields($e) {
  $d = @{}
  foreach ($n in ([xml]$e.ToXml()).Event.EventData.Data) { $d[$n.Name] = $n.'#text' }
  return $d
}

$sentUdp = @{}
function Connection($e) {
  $d = Fields $e
  $proto = switch ($d.Protocol) { '6' { 'tcp' } '17' { 'udp' } default { $null } }
  if (-not $proto) { return }
  $id = [int]$d.ProcessID
  $addr = $d.DestAddress; $port = $d.DestPort
  if ($proto -eq 'udp') {
    $k = "$id|$addr|$port"
    if ($sentUdp.ContainsKey($k)) { return }
    $sentUdp[$k] = 1
  }
  $w = Who $id $d.Application
  $fam = if ($addr -like '*:*') { '6' } else { '4' }
  Say ("@{0}`tN`t{1}`t{2}`t{3}`t{4}`t{5}`t{6}`t{7}`t{8}`t{9}" -f (Ms $e.TimeCreated), $proto, $id, $w[0], $fam, $addr, $port, $w[1], $w[2], $w[3])
}
function Lookup($e) {
  $d = Fields $e
  if (-not $d.QueryName) { return }
  $w = Who ([int]$e.ProcessId) $null
  Say ("@{0}`tD`tDnsQuery`t{1}`t{2}`t{3}`t{4}`t{5}`t{6}" -f (Ms $e.TimeCreated), $e.ProcessId, $w[0], $d.QueryName, $w[1], $w[2], $w[3])
}

# Subscriptions: each event as it's written, outbound connections only (%%14593).
function Subscribe($log, $xpath, $name) {
  $q = New-Object System.Diagnostics.Eventing.Reader.EventLogQuery($log, [System.Diagnostics.Eventing.Reader.PathType]::LogName, $xpath)
  $w = New-Object System.Diagnostics.Eventing.Reader.EventLogWatcher($q)
  Register-ObjectEvent -InputObject $w -EventName EventRecordWritten -SourceIdentifier $name | Out-Null
  $w.Enabled = $true
  return $w
}
$subs = @(
  (Subscribe 'Security' "*[System[(EventID=5156 or EventID=5157)]] and *[EventData[Data[@Name='Direction']='%%14593']]" 'wjtest-conn'),
  (Subscribe $dnsLog '*[System[EventID=3006]]' 'wjtest-dns')
)

Refresh
Say "Attaching: Windows Filtering Platform and DNS client events"
while ($true) {
  Wait-Event -Timeout 1 | Out-Null
  foreach ($ev in @(Get-Event)) {
    Remove-Event -EventIdentifier $ev.EventIdentifier -ErrorAction SilentlyContinue
    $rec = $ev.SourceEventArgs.EventRecord
    if (-not $rec) { continue }
    try {
      if ($ev.SourceIdentifier -eq 'wjtest-conn') { Connection $rec } else { Lookup $rec }
    } catch [System.IO.IOException] { exit 0 }                       # wjtest went (a write failed): end
    catch { }                                                        # one odd event: the next
  }
  if ($sentUdp.Count -gt 4000) { $sentUdp = @{} }
  try { Say (". " + (Ms (Get-Date))) } catch { exit 0 }              # wjtest went: end
  if ((Get-Date) -gt $until -or (Get-Content $pidFile -ErrorAction SilentlyContinue) -ne "$PID") {
    foreach ($s in $subs) { $s.Enabled = $false }
    exit 0
  }
}
