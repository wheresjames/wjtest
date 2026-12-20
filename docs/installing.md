# Installing

wjtest is one Python package. It installs the `wjtest` command. The daemon (`wjtestd`), the
tray and the widget are part of it and start from it, so there's only one thing to install.

```
  install wjtest ──► wjtest doctor ──► install what it names ──► wjtest doctor  ✓
                     (what's missing?)  (QEMU, Docker, ...)       (all green)
```

## The install script

An install script gets everything for the current user only: no root, nothing system-wide. Running it
again upgrades.

```sh
# Linux (Raspberry Pi and WSL too) and macOS
curl -LsSf https://raw.githubusercontent.com/wheresjames/wjtest/master/tools/install.sh | sh
```

```powershell
# Windows
irm https://raw.githubusercontent.com/wheresjames/wjtest/master/tools/install.ps1 | iex
```

What the script does:

1. Checks the system: Linux, macOS (Apple silicon, with the Command Line Tools) or Windows, on
   64-bit x86 or ARM.
2. Gets [uv](https://docs.astral.sh/uv) when it's missing. uv brings Python 3.11 or newer if
   the computer has none.
3. Installs wjtest with `uv tool install`. The command lands in `~/.local/bin`
   (`%USERPROFILE%\.local\bin` on Windows).
4. Offers to start wjtest at login (`wjtest service install`).
5. Runs `wjtest doctor`, which names any system packages still missing. Installing those is
   left to the user, as they need an administrator.

Its options, each also an environment variable (on Windows, only the variables, set first):

| Option | Variable | What it does |
|---|---|---|
| `--ref REF` | `WJTEST_REF` | Install a tag or a branch (default `master`). |
| `--source SRC` | `WJTEST_SOURCE` | Install from a checkout's folder, or a source archive's URL. Run from a checkout, that checkout is the default. |
| `--editable` | `WJTEST_EDITABLE=1` | Install a checkout in place, so edits take effect. |
| `--qt pyside6\|none` | `WJTEST_QT` | Qt for the tray. Default: PySide6 on macOS and Windows; on Linux, the distribution's `python3-pyqt6`. |
| `--stop` | `WJTEST_STOP=1` | Stop a running wjtestd for the upgrade and start it again. Its tests and leases stop with it. |
| `--service` / `--no-service` | `WJTEST_SERVICE=1\|0` | Start wjtest at login, or not, without asking. |
| `--no-doctor` | `WJTEST_NO_DOCTOR=1` | Skip `wjtest doctor` at the end. |

`uv tool uninstall wjtest` removes it. wjtest's data and settings stay where they are.

## Homebrew (macOS)

```sh
brew install wheresjames/tap/wjtest
wjtest doctor
```

The formula installs wjtest in its own environment, with QEMU, swtpm, xorriso and Homebrew's
rsync. The rest is optional, and `wjtest doctor` names what's missing:

- **Containers:** `wjtest doctor install docker` installs Colima and Docker and starts Colima.
- **macOS VMs:** the Command Line Tools (`xcode-select --install`), which build the `wjtest-vz`
  helper on first use.
- **The tray and the widget:** `wjtest tray install --qt` puts PySide6 in wjtest's
  environment and starts the tray at login. After `brew upgrade wjtest` the formula puts it
  back.
- **At login:** `wjtest service install`. The launchd agents name
  `$(brew --prefix)/opt/wjtest`, so they keep working after `brew upgrade wjtest`.

Upgrade with `brew upgrade wjtest`, then `wjtest service install` to restart the daemon on the
new version. Use one way of installing: the install script stops when it finds Homebrew's
wjtest, and `wjtest doctor` warns about more than one `wjtest` on PATH. A node installed this
way is updated with `brew upgrade wjtest` on it, not from another computer
(`wjtest node update`): see [macOS nodes](macos-node.md).
`brew uninstall wjtest` removes it. First run `wjtest service uninstall` and
`wjtest tray uninstall`, and quit the tray (its menu, **Quit tray**); or remove
`~/Library/LaunchAgents/com.wjtest.*.plist` afterwards.

## Installing by hand

From a checkout, with uv or pipx:

```sh
uv tool install -e /path/to/wjtest        # or: pipx install -e /path/to/wjtest
wjtest doctor
```

## Requirements

wjtest itself needs **Python 3.11 or newer**. Its only Python dependencies are `aiohttp` and
`cryptography`, which the installer brings.

The rest depends on what will be tested. Not all of it is needed: `wjtest doctor` checks
what is there and says what's missing.

| For | Requirement |
|---|---|
| Everything | `ssh`, `scp`, `ssh-keygen`, `rsync`, `curl` |
| Containers | Docker or Podman, usable by the current user (not only as root) |
| Linux VMs | QEMU with KVM (`qemu-system-x86_64`, `qemu-img`, and access to `/dev/kvm`), UEFI firmware (OVMF), an ISO tool (`genisoimage`, `xorriso` or `cloud-localds`) |
| Windows VMs | All of the above, plus `swtpm` (a virtual TPM) and Secure Boot OVMF firmware |
| Watching | A VNC viewer, for `wjtest test --watch`. The web UI shows screens without one. |
| Sound in VMs | QEMU with PipeWire (or PulseAudio) audio. `sox` is optional. |
| Looking inside disks | libguestfs: the `guestfs-tools` and `libguestfs-tools` packages |
| The tray and the widget | PySide6, or the distribution's PyQt6 (`python3-pyqt6`) |

## On Linux

On Debian or Ubuntu, the system packages are roughly:

```sh
sudo apt install qemu-system-x86 qemu-utils ovmf swtpm swtpm-tools xorriso rsync curl \
                 docker.io guestfs-tools libguestfs-tools python3-pyqt6
sudo usermod -aG kvm,docker "$USER"       # then log out and in again
```

`wjtest doctor` reports, section by section:

```
  This computer        what it's used for (see "Only physical machines" below)
  Containers           Docker or Podman, and whether the current user can use it
  Virtual machines     KVM access, QEMU and its version, OpenGL in guests,
                       the audio backend, qemu-img, UEFI firmware, the seed tool
  Windows guest        swtpm and the Secure Boot firmware
  Tools                ssh, scp, rsync, curl and the rest
  Storage              free space where wjtest keeps its files
```

It exits with an error when something required is missing, and names the package to install.

## On macOS

wjtest runs on a Mac with Apple silicon, as a development computer and as a shared node:

| What | Runs on |
|---|---|
| Containers | Colima (Docker in a small Linux VM) |
| Linux and Windows VMs | QEMU with Apple's Hypervisor framework |
| macOS VMs | Apple's Virtualization framework |

```sh
xcode-select --install                      # the Command Line Tools
brew install uv qemu swtpm xorriso rsync colima docker
colima start --cpu 4 --memory 8 --vm-type vz --mount-type virtiofs
uv tool install -e /path/to/wjtest --with PySide6-Essentials    # Qt for the tray
wjtest doctor                               # says what's missing, as one `brew install` line
```

`wjtest doctor install qemu` and `wjtest doctor install docker` do the Homebrew part automatically.
[macOS](macos.md) has the details: Homebrew's `rsync`, Colima's shared folders, amd64 images,
and macOS VMs.

## On Windows

wjtest runs on Windows 11 with Windows' own Python: the CLI, the daemon, the web UI, the tray,
runs on this computer, this computer as a physical machine, and other computers' machines. VMs
run on a node inside WSL2.

```powershell
winget install astral-sh.uv                  # or Python 3.11+ from python.org
uv tool install -e C:\path\to\wjtest --with PySide6-Essentials
wjtest doctor
```

[wjtest on Windows](windows.md) says what runs where, and
[Running a Windows computer as a test node](windows-node.md) covers the node inside WSL2.

## On a Raspberry Pi

wjtest runs on a Raspberry Pi 4 or 5 with 64-bit Raspberry Pi OS and tests applications on the
Pi's own desktop. No VMs and no containers, so no QEMU or Docker:

```sh
sudo apt install python3 rsync xdotool wmctrl x11-utils imagemagick xterm
curl -LsSf https://astral.sh/uv/install.sh | sh          # or pipx
uv tool install -e /path/to/wjtest
wjtest physical enable          # this Pi as the machine this-<hostname>
wjtest service install          # wjtestd at boot, before anyone logs in
wjtest doctor                   # checks only what physical machines need
```

[Physical machines](physical-machines.md#on-a-raspberry-pi) explains the rest, including
which desktop session gives checks the most to work with.

## Only physical machines

A computer used only for real-computer tests (a Raspberry Pi, a lab PC) can say so in
`~/.config/wjtest/config.toml`:

```toml
[host]
features = ["physical"]
```

`doctor` then doesn't ask for QEMU or Docker, and the UI's Machines page marks QEMU and Docker
*off*, each with a **Turn on** button. `wjtest physical enable` sets this by itself when the
computer has neither QEMU nor Docker. The features are `vms`, `containers` and `physical`; all
three are on when the setting is missing.

## Running the daemon as a service

The daemon starts by itself when a command needs it, and stops at logout. To keep it
running and have it start at login (or at boot), install it as a service:

```sh
wjtest service install          # systemd user service on Linux, a launchd agent on macOS,
                                # the Startup folder on Windows
wjtest service uninstall
```

```
                          when does wjtestd start?
  ┌───────────────────────┬─────────────────────────────────────────────┐
  │ no service            │ with the first command that needs it        │
  │ service installed     │ at login                                    │
  │ physical-only + svc   │ at boot, before anyone logs in (lingering)  │
  └───────────────────────┴─────────────────────────────────────────────┘
```

On a computer used only for physical machines (`[host] features = ["physical"]`, such as a
Raspberry Pi testing on itself), it starts at boot: `service install` turns on systemd's
lingering for the current user, or prints the `sudo loginctl enable-linger` line when it can't.
Installing again restarts the service on the current code.

It can also be controlled directly:

```sh
wjtest daemon status            # running? where? which version?
wjtest daemon start | stop
wjtest daemon run               # in the foreground, to watch its log
```

## The tray

```sh
wjtest tray                     # the icon, now
wjtest tray install             # start it at login
wjtest tray uninstall           # remove only that login entry
```

On a computer with a desktop the tray is on by default: when wjtestd starts, it sets the tray
to start at login, and starts it if someone is at the desktop and none is running.
`wjtest tray uninstall` turns that off for good (it records `[host] tray = "off"`);
`wjtest tray install` turns it on again.

The tray needs Qt for Python: PySide6, which the install script and `wjtest[tray]` bring, or
the distribution's PyQt6 or PySide6. It uses whichever Python has one, so the distribution's
package works even when wjtest's own environment has no Qt. Without the tray, `wjtest ui`
opens the console in the default browser. [The web UI and the tray](web-ui.md#the-tray) shows what
the tray does.

## The widget

```sh
wjtest widget                   # the widget, now
wjtest widget install           # start it at login
wjtest widget uninstall         # remove only that login entry
```

A small panel on the desktop, intended for computers used for testing: who tests what on it, AI
agents at work, its load, and the other computers in use. It needs Qt for Python, as the tray
does. See [The widget](web-ui.md#the-widget).

## Working on wjtest itself

After a change to wjtest's own code, one command puts it into use:

```sh
wjtest dev reload               # reinstall from this checkout, install or restart the service,
                                # restart the tray and the widget
wjtest dev reload --no-reinstall --no-tray
```

It refuses while tests or leases are active, unless `--force` is added. Changes to the web UI's
files show on a page reload; changes to the daemon need the daemon restarted, which
`dev reload` does.

`wjtest dev lab up` builds a lab of nodes inside this computer's own VMs, to try shared nodes
without a second computer: a node VM with wjtest installed from this checkout, and optionally a
second developer's VM, on a private network. `wjtest dev lab check` runs the lab's checks
(pairing, leases on the node, queueing, unpairing, network exposure), `dev lab update`
installs the checkout again, and `dev lab down` removes it all.
