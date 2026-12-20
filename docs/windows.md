# wjtest on Windows

wjtest runs on Windows 11 with Windows' own Python: the `wjtest` command, its daemon, the web UI
and the tray. There are two ways to use a Windows computer with wjtest, and they combine well:

```
  ┌──────────────────────── a Windows computer ───────────────────────────┐
  │                                                                       │
  │  wjtest on Windows itself            a node inside WSL2               │
  │  (this page)                         (windows-node.md)                │
  │  ┌───────────────────────────┐       ┌─────────────────────────────┐  │
  │  │ CLI, daemon, UI, tray     │       │ wjtest as on Linux          │  │
  │  │ runs here, in PowerShell  │ pair  │ KVM: Linux and Windows VMs  │  │
  │  │ this PC as a test machine │──────►│ containers                  │  │
  │  │ other computers' machines │       │                             │  │
  │  └───────────────────────────┘       └─────────────────────────────┘  │
  └───────────────────────────────────────────────────────────────────────┘
```

- **wjtest on Windows itself**: the CLI, UI and tray on the Windows desktop, runs on this
  computer, and the machines of the computers (nodes) this one is paired with.
- **A node inside WSL2** ([Running a Windows computer as a test node](windows-node.md)):
  wjtest as on Linux, in a WSL2 distribution, with KVM for its VMs. This is how a Windows
  computer runs VMs.

## Installing

The install script does it all (see [Installing](installing.md#the-install-script)):

```powershell
irm https://raw.githubusercontent.com/wheresjames/wjtest/master/tools/install.ps1 | iex
```

Or by hand, with uv:

```powershell
winget install astral-sh.uv
uv tool install -e C:\path\to\wjtest --with PySide6-Essentials     # PySide6 for the tray
wjtest doctor
```

or, without uv, into a venv: `py -m venv C:\wjtest\venv`, then
`C:\wjtest\venv\Scripts\python.exe -m pip install C:\path\to\wjtest PySide6-Essentials`.

wjtest keeps its data in `%LOCALAPPDATA%\wjtest` and its settings in `%APPDATA%\wjtest`
(`WJTEST_HOME` and `WJTEST_CONFIG` move them, as elsewhere).

## What runs where

| | On Windows itself |
|---|---|
| The CLI and the daemon | ✓ The daemon starts with the first command that needs it. |
| The web UI | ✓ `wjtest ui` |
| The tray | ✓ In the desktop session at the screen. |
| `wjtest run --on host` | ✓ The command runs in PowerShell (`command_windows` when a run has one), on a pseudo console with its colours, recorded as elsewhere. |
| The UI's Terminal page for this computer | ✓ PowerShell |
| `wjtest service install` | ✓ wjtestd starts at the user's login (the Startup folder). |
| This computer as a physical machine | ✓ `wjtest physical enable`: tests run here as the current user, in PowerShell. |
| Other computers' machines: leases, deploy, check, runs | ✓ They run there. |
| `wjtest doctor` | ✓ With Windows' own checks (below). |
| A Windows computer as a node of its own | ✓ For physical machines, with its Screen through a VNC server (below). |
| Containers | Docker Desktop (with WSL2). The Machines page offers to install it. |
| VMs | On a node inside WSL2. wjtest doesn't run VMs on Windows itself; the Machines page says so, and what to install (QEMU, the Hypervisor Platform). |

## How it differs from Linux and macOS

- **The daemon** is reached on 127.0.0.1 with the session token in `state\ui.json` (Python on
  Windows has no Unix sockets). The file is readable by the current user only. `WJTEST_TRANSPORT` (see
  [Configuration](configuration.md)) says which is used.
- **Private files** (keys, the token) are protected by an ACL, where Linux uses file modes. They
  are readable by the current user, Administrators and SYSTEM (as root reads them on Linux): that's how
  an administrator reaches the node account's daemon.
- **Commands run on this computer** (`run --on host`, the Terminal page, this computer as a
  physical machine) use PowerShell (`pwsh` when installed, for the Terminal), on Windows' pseudo
  console (ConPTY) where elsewhere they get a pty: colours, and Ctrl+C typed into it.
- **"Can use sudo"** (the Terminal page, install hints) means: an administrator, elevated now or
  able to elevate.
- **QEMU** is found in `C:\Program Files\qemu` when it isn't on `PATH`.

## wjtestd at login

```powershell
wjtest service install       # a launcher in the user's Startup folder; wjtestd starts now and at each login
wjtest service status
wjtest service uninstall
```

It starts with the user's sign-in, not at boot (a logon Scheduled Task would need an administrator to
create it). Its launcher keeps it running:

```
   wjtestd fails ──── 10 s ────► started again
   node update / Restart ──────► started again at once
   wjtest daemon stop ─────────► stays stopped
```

## A Windows computer as a node

In an elevated PowerShell (Run as administrator), with Python and wjtest installed where any
account can read them (not in a user profile: for example Python in `C:\Python313` and a venv in
`C:\wjtest`):

```powershell
wjtest node install --name winbox
```

It makes:

- a local account `wjtest`, with a random password kept by Task Scheduler only, hidden from the
  sign-in screen and allowed to log on as a batch job;
- `C:\ProgramData\wjtest` as its home, readable by it, Administrators and SYSTEM;
- a Scheduled Task that starts wjtestd as that account at boot, and again when it fails (after
  10 seconds) or is updated (at once), so `wjtest node update` works on it from another
  computer when the `wjtest` account may change wjtest's package folder;
- Windows Firewall rules for the node's ports (TCP 7311, and 7312 for pairing; UDP 7312 for
  scans while it's visible).

Other computers pair with it once it's visible (there: Lab › Add a computer, or `wjtest pair <this
computer>`). Make it visible and allow them here, still elevated:

```powershell
$env:WJTEST_HOME = "C:\ProgramData\wjtest"; $env:WJTEST_CONFIG = "C:\ProgramData\wjtest\config"
wjtest share visible                # found by scans, requests to pair taken, for 10 minutes
wjtest paired                       # requests waiting, with their codes
wjtest paired allow <id> --control
```

In Windows PowerShell 5, a `--set` value with quotes needs them escaped:
`--set 'address = \"winbox.example.com:7311\"'` (PowerShell drops bare inner quotes;
`node install` refuses settings that wouldn't parse).

Its Screen is a VNC server on `127.0.0.1:5900`, as for a node inside WSL2
([its section 7](windows-node.md#7-its-screen-the-windows-desktop): TightVNC, loopback only,
its web viewer off), with `wjtest screen password - --node winbox`.

## doctor on Windows

Besides what it checks everywhere, `wjtest doctor` on Windows says:

- whether the **Windows Hypervisor Platform** is on, and whether QEMU starts with it
  (`-accel whpx`);
- whether **long paths** are on (past 260 characters; deep paths fail in some tools otherwise);
- that **Microsoft Defender** slows VM disks down, and where to add an exclusion (wjtest doesn't
  change it);
- that there's **no TPM** for guests here (no `swtpm` for Windows), so Windows 11 guests run on
  Linux nodes or a node inside WSL2;
- that there's **no rsync**, which deploying to VMs and copying runs' results use;
- the **VNC viewer** for `wjtest test --watch`: TigerVNC's, TightVNC's, RealVNC's or UltraVNC's,
  found where they install;
- Windows' own listening services, by name, in the network exposure check.

## Reports

PDF reports come from Microsoft Edge (on every Windows 10 and 11) when weasyprint isn't
installed, as Chrome or Chromium make them elsewhere; Chrome is used when Edge isn't there.

## Good to know

- VMs run on a node inside WSL2, not on Windows itself.
- QEMU's control connection (QMP) on 127.0.0.1 has no password of its own: anyone signed in to
  the same computer could reach it. On a computer with a single user, that doesn't matter.
