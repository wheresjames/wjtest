# Running a Windows computer as a test node

A Windows 11 computer can be a wjtest node through WSL2: wjtest runs inside a Linux
distribution there, as it does on Ubuntu, and uses WSL's KVM for its VMs. Other computers
enrol with it and lease its machines like any node's. Its Screen page shows the Windows
desktop, and its Terminal offers Windows PowerShell beside the Linux shell.

This is how a Windows computer runs VMs for wjtest. It sits happily beside
[wjtest on Windows itself](windows.md), which runs the CLI, UI and tray on the Windows desktop.

```
  ┌──────────────────────────── Windows 11 ───────────────────────────────┐
  │                                                                       │
  │   Windows desktop ◄── TightVNC (127.0.0.1:5900) ──┐                   │
  │                                                   │ the node's Screen │
  │   ┌──────────────────── WSL2's VM ────────────────┼─────────────────┐ │
  │   │  Debian / Ubuntu, systemd                     │                 │ │
  │   │    wjtestd (user wjtest, /var/lib/wjtest) ────┘                 │ │
  │   │      └─ QEMU + /dev/kvm ──► Linux VMs, Windows VMs              │ │
  │   └─────────────────────────────────▲───────────────────────────────┘ │
  │      mirrored networking ── Hyper-V firewall rule (7311, 7312)        │
  └─────────────────────────────────────┼─────────────────────────────────┘
                                        │
                     other computers pair and lease its machines
```

## What the node needs

- **Windows 11** (22H2 or later), with virtualization on in the firmware. WSL2 on Windows 11
  has nested virtualization, which is what gives the distribution `/dev/kvm`.
- **Memory.** wjtest's VMs live inside WSL's own VM, so they share the memory WSL is given
  (`memory=` in `.wslconfig`, below; by default half the computer's).
- **Disk space on the Windows drive.** WSL's virtual disk reports about 1 TB free, but it grows
  into the Windows drive it's on (normally C:). That drive's free space is the real limit;
  `wjtest doctor` counts it. A desktop machine takes about 10 GB, a project layer a few more.

## 1. WSL and a distribution

On most Windows 11 editions, in an elevated PowerShell:

```powershell
wsl --install --no-distribution
```

then restart, and install a distribution (Debian 13 and Ubuntu 24.04 both work):

```powershell
wsl --install -d Debian --web-download --no-launch
```

**Windows 11 LTSC** has no Microsoft Store, and `wsl --install` there does nothing. Install
WSL's feature and Microsoft's WSL package instead, then restart:

```powershell
Enable-WindowsOptionalFeature -Online -NoRestart -All -FeatureName Microsoft-Windows-Subsystem-Linux
# the .x64.msi from https://github.com/microsoft/WSL/releases/latest
msiexec /i wsl.<version>.x64.msi /qn /norestart
```

New distributions run systemd (`[boot] systemd=true` in `/etc/wsl.conf`); wjtestd needs it.

## 2. `.wslconfig`

`%UserProfile%\.wslconfig`:

```ini
[wsl2]
networkingMode=mirrored      # its ports on the Windows computer's own addresses
nestedVirtualization=true    # /dev/kvm (the default on Windows 11)
memory=24GB                  # what wjtest's VMs share; by default half the computer's
vmIdleTimeout=-1             # keep WSL's VM running with no WSL window open

[general]
instanceIdleTimeout=-1       # and the distribution in it
```

Then `wsl --shutdown`. Inside the distribution, `wslinfo --networking-mode` should say
`mirrored`.

Without mirrored networking other computers can't reach the node (WSL's NAT hides it). Without
both idle timeouts at -1 WSL stops the distribution, and wjtestd with it, a while after the last
`wsl.exe` ends.

## 3. wjtest in the distribution

As root in the distribution (`wsl -d Debian -u root`). The packages are Debian's; Ubuntu's are
the same:

```sh
apt install python3-venv qemu-system-x86 qemu-utils ovmf swtpm swtpm-tools xorriso \
    openssh-client rsync curl
git clone <wjtest's repository> /opt/wjtest-src     # or copy a checkout in
python3 -m venv /opt/wjtest
/opt/wjtest/bin/pip install /opt/wjtest-src
ln -s /opt/wjtest/bin/wjtest /usr/local/bin/wjtest
wjtest node install --name <name>
chown -R wjtest:wjtest /opt/wjtest
```

- `node install` makes the `wjtest` user, `/var/lib/wjtest` and the systemd unit, and prints
  how to pair the first computer with control of it (see [Sharing and nodes](sharing.md#setting-up-a-dedicated-node)).
- **It also does the Windows side**, through WSL's interop: it sets `.wslconfig`'s keys (2;
  the rest of the file is kept, `wsl --shutdown` from Windows puts them in force), and writes
  `wjtest-wsl-node.ps1` in the Windows user's profile with the Hyper-V firewall rule (4) and the
  startup task (5). When WSL runs elevated (started from an elevated terminal) it runs that
  script at once; otherwise it prints the one line to run it as an administrator. Sections
  2, 4 and 5 below are what it does, for doing it by hand.
- The `chown` is for [updates from another computer](sharing.md#updating-a-node): the node's
  user must be able to change its wjtest. `node install` says so if it can't.
- wjtest wants its home on the Linux side (`/var/lib/wjtest`). `doctor` fails a home on a
  Windows drive (`/mnt/c/...`): VM disks there are very slow.
- Pairing codes carry the node's address, by default its host name, which inside WSL is the Windows
  computer's name. If others reach it by another name or address, set it:
  `--set 'address = "winbox.example.com:7311"'`.

## 4. Windows' Hyper-V firewall

WSL's VM has a firewall of its own in Windows, separate from Windows Defender Firewall, and
it blocks everything coming in by default. Let wjtest's ports in once, in an elevated
PowerShell on Windows:

```powershell
New-NetFirewallHyperVRule -Name wjtest -DisplayName wjtest -Direction Inbound `
    -VMCreatorId '{40E0AC32-46A5-438A-A0B2-2B479E8F2E90}' -Protocol TCP -LocalPorts 7311,7312
```

7311 is the node's network port, 7312 the pairing port (open while it's visible or a pairing code waits). Use the configured ones if they were changed. `node install` prints this command, and
`wjtest doctor` on the node checks that a rule covers both.

## 5. Starting at boot

WSL doesn't start by itself when Windows does. A Scheduled Task that starts the distribution
at boot is enough: systemd then starts wjtestd, and the idle timeouts keep it running. In an
elevated PowerShell, as the Windows user WSL is installed for:

```powershell
$a = New-ScheduledTaskAction -Execute "$env:WINDIR\System32\wsl.exe" -Argument "-d Debian --exec /bin/true"
$t = New-ScheduledTaskTrigger -AtStartup
$p = New-ScheduledTaskPrincipal -UserId (whoami) -LogonType S4U -RunLevel Limited
$s = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 5)
Register-ScheduledTask -TaskName "wjtest WSL" -Action $a -Trigger $t -Principal $p -Settings $s
```

`S4U` runs it at boot as that user without storing a password. Give the account as `whoami`
prints it: `$env:USERDOMAIN\$env:USERNAME` can name a workgroup instead, and the task is
refused ("No mapping between account names and security IDs").

After a restart, the task's last result (`Get-ScheduledTaskInfo -TaskName "wjtest WSL"`) is 0,
and the node answers within about a minute.

## 6. Pairing

Make the node visible in the distribution (`share visible`, with the prefix `node install`
printed). On the controlling computer, `wjtest pair <the Windows computer's name>` (or Lab ›
Add a computer), as for any node: a scan may not reach a node inside WSL, its address does. Then
allow it in the distribution, once the codes match:

```sh
sudo -u wjtest env WJTEST_HOME=/var/lib/wjtest XDG_CONFIG_HOME=/var/lib/wjtest/.config \
    /opt/wjtest/bin/python3 -m wjtest paired allow <id> --control
```

Machines are added on the node by its admin (the same prefix, then `machine add debian-13
--desktop xfce` and so on). From another computer, `wjtest lease <node>/<machine>`, `deploy`,
`check` and `run --on <node>/<machine>` work as with any node. `wjtest node list` and
`wjtest locations` mark its memory `WSL`: it's what WSL's VM has, not the whole computer's.

## 7. Its Screen: the Windows desktop

The node's Screen page relays a VNC server on `127.0.0.1:5900` (see
[the host's own screen](sharing.md#the-hosts-own-screen)). On Windows, TightVNC's server works.
Mirrored networking lets WSL reach Windows' loopback, so it can listen there only. In an
elevated PowerShell, with the MSI from tightvnc.com and an 8-character password:

```powershell
msiexec /i tightvnc-<version>-gpl-setup-64bit.msi /quiet /norestart ADDLOCAL=Server `
    SET_USEVNCAUTHENTICATION=1 VALUE_OF_USEVNCAUTHENTICATION=1 SET_PASSWORD=1 VALUE_OF_PASSWORD=<pw> `
    SET_USECONTROLAUTHENTICATION=1 VALUE_OF_USECONTROLAUTHENTICATION=1 SET_CONTROLPASSWORD=1 VALUE_OF_CONTROLPASSWORD=<pw> `
    SET_ALLOWLOOPBACK=1 VALUE_OF_ALLOWLOOPBACK=1 SET_LOOPBACKONLY=1 VALUE_OF_LOOPBACKONLY=1 `
    SET_ACCEPTHTTPCONNECTIONS=1 VALUE_OF_ACCEPTHTTPCONNECTIONS=0
```

The last line matters: TightVNC's web viewer (port 5800) otherwise listens on every address,
loopback-only or not. `wjtest doctor` flags it. On an existing install:
`Set-ItemProperty HKLM:\SOFTWARE\TightVNC\Server -Name AcceptHttpConnections -Value 0 -Type DWord`,
then `Restart-Service tvnserver`.

Then give wjtestd the password, from any computer that's an admin of the node:

```sh
wjtest screen password - --node <name>       # reads it from stdin
wjtest screen status --node <name>
```

TightVNC runs as a service and shows the logged-in user's desktop, with the wallpaper hidden
(its default). The first moment after connecting can be black, while it starts its helper in
that session.

## 8. Its Terminal: PowerShell too

The node's Terminal page offers **PowerShell (Windows)** beside the Linux shell. It's Windows
PowerShell, started through WSL's interop as the Windows user WSL runs for, so it can do
whatever that user can. The page is for the node's admins (see
[Sharing and nodes](sharing.md)).

## Checking it

`wjtest doctor`, as the node's admin in the distribution, has a **WSL** section:

```
WSL
  ✓ WSL2: wjtest runs here as on Linux; its VMs live inside WSL's own VM
  ✓ networking: mirrored (other computers reach wjtest on the Windows computer's addresses)
  ✓ systemd: running (wjtestd can run as a service)
  ✓ memory: 24 GiB in WSL's VM, which all of wjtest's VMs share (...)
  ✓ Hyper-V firewall: 7311, 7312 let in (rule wjtest)
```

and its Storage line counts the Windows drive's free space, not the virtual disk's.

## What to expect

- **No GPU in the VMs.** QEMU there runs its VMs without GL (Debian's `qemu-system-x86` has no
  OpenGL module, and wjtest then uses `-display none`). Desktops and apps render in software,
  so checks that measure drawing speed or CPU use can fail on time alone.
- **Speed.** The VMs run nested inside WSL's own VM, so they're a little slower than on a Linux
  computer with the same hardware. Building a machine, a project layer and a lease take about as
  long as anywhere else otherwise.

## Symptoms and causes

| Symptom | Cause |
|---|---|
| Others can't reach the node; `doctor` says networking: nat | `networkingMode=mirrored` missing in `.wslconfig`, or WSL not restarted (`wsl --shutdown`) |
| A fresh connection gets no answer, though wjtestd listens | No Hyper-V firewall rule for the port (`doctor` says which); an open connection can keep working without one |
| The node goes offline a while after WSL is closed | An idle timeout isn't -1 (`vmIdleTimeout`, `instanceIdleTimeout`) |
| The node is offline after Windows restarts | No startup task (5), or it failed: its last result in Task Scheduler |
| `Register-ScheduledTask`: No mapping between account names and security IDs | Give `-UserId (whoami)` |
| `doctor`: no /dev/kvm in WSL | `nestedVirtualization=true` missing, virtualization off in the firmware, or Windows 10 |
| `node update` refuses: "installed where this node's user can't change it" | `chown -R wjtest:wjtest /opt/wjtest` (3) |
| The Screen page stays black | TightVNC not running (`Get-Service tvnserver`), or wjtestd has another password (`wjtest screen password`) |
| VMs start but checks fail on timing | Software rendering (no GPU), see above |
