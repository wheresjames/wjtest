"""wjtest node install on Windows: this computer as a shared
node, without WSL. Run in an elevated PowerShell.

    a local account `wjtest` (random password, hidden from the sign-in screen)
    C:\\ProgramData\\wjtest its home (an ACL: that account, Administrators, SYSTEM)
    a Scheduled Task at startup running wjtestd as that account, restarted when it fails
    an inbound Windows Firewall rule for the node's ports

Python can't be a Windows service without pywin32's service protocol; a startup task as the
account does the same job. The account's password exists only for the task (Task
Scheduler stores it); it's set again on each install. The node's admin, on this computer,
reaches its daemon with the token in its home (127.0.0.1), as an administrator may read it.
"""

from __future__ import annotations

import os
import secrets
import subprocess
import sys
from pathlib import Path

from ..host import hostos
from . import identity
from .. import ui
from ..host.services import CMD_ENCODING, CMD_HEAD, LOOP_TAIL

NODE_USER = "wjtest"
TASK = "wjtest node"
RULE = "wjtest-node"


def node_home() -> Path:
    return Path(os.environ.get("ProgramData", r"C:\ProgramData")) / "wjtest"


def launcher_text(python: str, home: Path) -> str:
    """The task's command file: the node's home and settings, wjtestd's output to its log."""
    cfg = home / "config"
    return (CMD_HEAD
            + f'set "WJTEST_HOME={home}"\r\n'
            f'set "WJTEST_CONFIG={cfg}"\r\n'
            "set WJTEST_SUPERVISED=1\r\n"
            f'cd /d "{home}"\r\n'
            ":run\r\n"
            f'"{python}" -m wjtest daemon run >> "{home / "state" / "wjtestd.log"}" 2>&1\r\n'
            + LOOP_TAIL)                      # kept running: services.LOOP_TAIL


def setup_script(user: str, home: Path, launcher: Path, ports: list[int]) -> str:
    """The PowerShell that does what needs an administrator; the password comes in
    $env:WJTEST_NODE_PW (never on a command line)."""
    port_list = ",".join(str(p) for p in ports)
    return rf"""
$ErrorActionPreference = 'Stop'
$pw = ConvertTo-SecureString $env:WJTEST_NODE_PW -AsPlainText -Force
if (Get-LocalUser -Name '{user}' -ErrorAction SilentlyContinue) {{
  Set-LocalUser -Name '{user}' -Password $pw -PasswordNeverExpires $true
  'kept the account {user} (its password set again for the task)'
}} else {{
  New-LocalUser -Name '{user}' -Password $pw -PasswordNeverExpires -UserMayNotChangePassword `
    -Description 'wjtest node: runs wjtestd' | Out-Null
  'made the account {user}'
}}
$hide = 'HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\Winlogon\SpecialAccounts\UserList'
New-Item -Path $hide -Force | Out-Null
New-ItemProperty -Path $hide -Name '{user}' -Value 0 -PropertyType DWord -Force | Out-Null
# The folder's own ACL (inherited by what's in it), then everything inside reset to inherit it:
# the inheritance flags are for folders, and icacls /T with them fails on files.
icacls '{home}' /inheritance:r /grant:r '{user}:(OI)(CI)F' '*S-1-5-32-544:(OI)(CI)F' '*S-1-5-18:(OI)(CI)F' /Q | Out-Null
if ($LASTEXITCODE) {{ throw "icacls {home}: exit $LASTEXITCODE" }}
icacls '{home}\*' /reset /T /C /Q | Out-Null
if ($LASTEXITCODE) {{ throw "icacls {home}\*: exit $LASTEXITCODE" }}
'{home}: {user}, Administrators and SYSTEM only'
$a = New-ScheduledTaskAction -Execute "$env:SystemRoot\System32\cmd.exe" -Argument '/c "{launcher}"'
$t = New-ScheduledTaskTrigger -AtStartup
$s = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable `
  -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1)
Register-ScheduledTask -TaskName '{TASK}' -Action $a -Trigger $t -Settings $s -User '{user}' `
  -Password $env:WJTEST_NODE_PW -RunLevel Limited -Force | Out-Null
'scheduled task "{TASK}": wjtestd as {user} at startup'
Get-NetFirewallRule -Name '{RULE}' -ErrorAction SilentlyContinue | Remove-NetFirewallRule
New-NetFirewallRule -Name '{RULE}' -DisplayName 'wjtest node' -Direction Inbound -Protocol TCP `
  -LocalPort {port_list} -Action Allow | Out-Null
Get-NetFirewallRule -Name '{RULE}-scan' -ErrorAction SilentlyContinue | Remove-NetFirewallRule
New-NetFirewallRule -Name '{RULE}-scan' -DisplayName 'wjtest node: found by scans while visible' -Direction Inbound `
  -Protocol UDP -LocalPort {ports[-1]} -Action Allow | Out-Null
'Windows Firewall: TCP {port_list}, UDP {ports[-1]} in'
"""


def grant_batch_logon(user: str) -> None:
    """The account's "Log on as a batch job" right (SeBatchLogonRight), which a task that runs
    as it needs: Task Scheduler's logon fails without it (0x80070569), and registering the task
    doesn't grant it. Through the Local Security Authority (advapi32), as an administrator."""
    import ctypes
    from ctypes import wintypes
    adv = ctypes.WinDLL("advapi32", use_last_error=True)

    class LSA_UNICODE_STRING(ctypes.Structure):
        _fields_ = [("Length", wintypes.USHORT), ("MaximumLength", wintypes.USHORT), ("Buffer", wintypes.LPWSTR)]

    class LSA_OBJECT_ATTRIBUTES(ctypes.Structure):
        _fields_ = [("Length", wintypes.ULONG), ("RootDirectory", wintypes.HANDLE), ("ObjectName", ctypes.c_void_p),
                    ("Attributes", wintypes.ULONG), ("SecurityDescriptor", ctypes.c_void_p),
                    ("SecurityQualityOfService", ctypes.c_void_p)]
    sid = ctypes.create_string_buffer(256)
    sid_size, dom_size, use = wintypes.DWORD(256), wintypes.DWORD(256), wintypes.DWORD()
    dom = ctypes.create_unicode_buffer(256)
    if not adv.LookupAccountNameW(None, user, sid, ctypes.byref(sid_size), dom, ctypes.byref(dom_size),
                                  ctypes.byref(use)):
        raise ctypes.WinError(ctypes.get_last_error())
    attrs = LSA_OBJECT_ATTRIBUTES()
    attrs.Length = ctypes.sizeof(attrs)
    policy = wintypes.HANDLE()
    POLICY_CREATE_ACCOUNT, POLICY_LOOKUP_NAMES = 0x10, 0x800
    status = adv.LsaOpenPolicy(None, ctypes.byref(attrs), POLICY_CREATE_ACCOUNT | POLICY_LOOKUP_NAMES,
                               ctypes.byref(policy))
    if status:
        raise ctypes.WinError(adv.LsaNtStatusToWinError(status))
    try:
        name = "SeBatchLogonRight"
        right = LSA_UNICODE_STRING(len(name) * 2, len(name) * 2 + 2, name)
        status = adv.LsaAddAccountRights(policy, sid, ctypes.byref(right), 1)
        if status:
            raise ctypes.WinError(adv.LsaNtStatusToWinError(status))
    finally:
        adv.LsaClose(policy)


def check_config(text: str) -> None:
    """A config.toml wjtestd can read, or why not: a --set value whose quotes PowerShell 5 ate
    (it drops inner double quotes in arguments to native programs) leaves an unquoted string,
    and wjtestd would ignore the whole file, its listen setting with it."""
    import tomllib
    try:
        tomllib.loads(text)
    except tomllib.TOMLDecodeError as e:
        ui.die(f"the settings wouldn't be valid TOML ({e}): check --set's values; in PowerShell quote a "
               "string value with backslashes, as in --set 'address = \\\"host:7311\\\"'")


def install(a) -> int:
    """`wjtest node install` on Windows (nodecmds.install parsed the options)."""
    from ..cli.nodecmds import config_text
    home = node_home()
    python = sys.executable
    launcher = home / "wjtestd.cmd"
    cfg = home / "config" / "config.toml"
    port = identity.split_address(a.listen, 7311)[1]
    steps = [f"account {NODE_USER} (local, a random password for its task, hidden from sign-in)",
             f"{home} (an ACL: {NODE_USER}, Administrators, SYSTEM)",
             f"{cfg} (listen = {a.listen}, unless it exists)",
             f"{launcher} (runs {python} -m wjtest daemon run)",
             f"scheduled task \"{TASK}\" at startup as {NODE_USER}, restarted when it fails",
             f"Windows Firewall rules {RULE}: TCP {port}, {a.enrol_port} in; {RULE}-scan: UDP {a.enrol_port} in"]
    if a.print:
        ui.log("wjtest node install would set up:")
        for s in steps:
            print(f"  {s}")
        print("\n" + launcher_text(python, home))
        return 0
    if not hostos.windows_admin()[1]:
        ui.die("node install makes an account, a startup task and a firewall rule: run it in an elevated "
               "PowerShell (Run as administrator), or --print to see what it does")
    for d in (home, home / "state", cfg.parent):
        d.mkdir(parents=True, exist_ok=True)
    if not cfg.exists():
        text = config_text(a.listen, a.name, a.enrol_port, "".join(f"{kv}\n" for kv in a.set))
        check_config(text)
        cfg.write_text(text, encoding="utf-8")
        ui.log(f"wrote {cfg}")
    else:
        ui.log(f"kept {cfg} (check its listen setting)")
    launcher.write_text(launcher_text(python, home), newline="", encoding=CMD_ENCODING)
    pw = secrets.token_urlsafe(24) + "!a1"          # long, and the complexity policy's classes
    r = subprocess.run([hostos.windows_powershell(), "-NoProfile", "-NonInteractive", "-Command",
                        setup_script(NODE_USER, home, launcher, [port, a.enrol_port])],
                       capture_output=True, text=True, env={**os.environ, "WJTEST_NODE_PW": pw})
    for line in r.stdout.splitlines():
        if line.strip():
            ui.log(line.strip())
    if r.returncode != 0:
        ui.die(f"setting up the node failed: {r.stderr.strip()[-600:]}")
    grant_batch_logon(NODE_USER)
    ui.log(f"{NODE_USER} may log on as a batch job (what its task needs)")
    subprocess.run(["schtasks", "/end", "/tn", TASK], capture_output=True)
    r = subprocess.run(["schtasks", "/run", "/tn", TASK], capture_output=True, text=True)
    if r.returncode != 0:
        ui.die(f"the task \"{TASK}\" didn't start: {(r.stderr or r.stdout).strip()}")
    # wjtestd as the account: answering once its task has started (a few seconds).
    from .. import config
    from ..daemon import server
    layout = config.Layout(home)
    import time
    for _ in range(60):
        if server.answers(layout):
            break
        time.sleep(0.5)
    else:
        ui.die(f"wjtestd didn't come up as {NODE_USER}: see {home / 'state' / 'wjtestd.log'} and the task's "
               f"last result (Get-ScheduledTaskInfo -TaskName '{TASK}'). The {NODE_USER} account must be able to "
               f"read {python} and wjtest: install them outside the user profile (e.g. C:\\wjtest)")
    ui.log(f"wjtestd runs as {NODE_USER}, listening on {a.listen}")
    ui.log("on this computer, in an elevated PowerShell (to pair another computer with it: make it visible, then on that "
           "computer Lab › Add a computer, or wjtest pair <this computer>):")
    env = f'$env:WJTEST_HOME = "{home}"; $env:WJTEST_CONFIG = "{cfg.parent}";'
    print(f"  {env} wjtest share visible       # found by scans, requests to pair taken, for 10 minutes")
    print(f"  {env} wjtest paired              # requests to pair (allow <id> [--control]), paired computers")
    print(f"  {env} wjtest doctor              # includes the network exposure check")
    ui.log(f"for `wjtest node update` the {NODE_USER} account must be able to change wjtest's package "
           f"({Path(__file__).parent.parent}): give it that folder (icacls <folder> /grant {NODE_USER}:(OI)(CI)M), or "
           "update it here by hand")
    return 0
