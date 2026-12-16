# macOS

wjtest runs on a Mac with Apple silicon in every role it has on Linux: as a development computer
(CLI, daemon, UI, tray), with Linux desktop containers, with Linux and Windows VMs, as a shared
node, and with macOS itself as a test machine, in VMs or on a real Mac.

## Installing

With Homebrew, as a user of wjtest ([Installing](installing.md#homebrew-macos) has the
details):

```sh
xcode-select --install                      # the Command Line Tools, for macOS VMs
brew install wheresjames/tap/wjtest
wjtest doctor install docker                # containers: Colima and Docker
wjtest tray install --qt                    # the tray, with PySide6
wjtest service install                      # wjtestd at login
```

From a checkout, to work on wjtest:

```sh
xcode-select --install                      # the Command Line Tools
brew install uv qemu swtpm xorriso rsync colima docker
colima start --cpu 4 --memory 8 --vm-type vz --mount-type virtiofs
uv tool install -e /path/to/wjtest --with PySide6-Essentials  # Qt for the tray
wjtest doctor                               # says what's missing, as one `brew install` line
```

- **Homebrew's `rsync` is needed.** macOS's own `rsync` is openrsync, which lacks options
  `deploy` uses.
- **The tray** is a menu-bar item without a Dock icon. It needs PySide6, installed
  with wjtest as above, or by `wjtest tray install --qt` (macOS has no distribution package
  to fall back to).
- `wjtest service install` and `wjtest tray install` write launchd agents
  (`~/Library/LaunchAgents/com.wjtest.*.plist`).

## Containers on Colima

The Linux desktop targets run in Colima's Docker.

- Colima shares the home directory. A project elsewhere needs `colima start --mount
  <dir>:w`.
- Images are built for arm64. `WJTEST_CONTAINER_PLATFORM=linux/amd64` builds them for amd64
  instead, through Rosetta (`softwareupdate --install-rosetta`, then `colima start
  --vz-rosetta`). They're named `wjtest-<target>-amd64`, beside the native ones.

## Linux and Windows VMs

QEMU runs them with Apple's Hypervisor framework. On Apple silicon, machines are arm64:
every Linux blueprint and Windows 11 (IoT Enterprise LTSC, the ARM64 evaluation) have arm64
images, and `machine add` picks them. `--arch x86_64` adds an emulated x86 machine instead,
leased with `--emulated`. It's many times slower.

On a Mac, guests use software OpenGL (QEMU has no virgl there) and CoreAudio for sound.

## macOS VMs

```sh
wjtest machine add macos-15          # or macos-26, macos-27
```

This builds a macOS 15 machine from Apple's restore image with nobody touching it, in about
15 minutes:

1. The restore image is installed by Apple's Virtualization framework, through a small
   helper, `wjtest-vz`, which wjtest builds with the Command Line Tools on first use.
2. Setup Assistant is answered by typing over VNC: the `tester` user, no Apple Account, no
   analytics or location.
3. A bootstrap script lets wjtest in (SSH over the VM's virtio socket).
4. System Integrity Protection is turned off in recoveryOS (typed too), so the agent can be
   given Screen Recording and Accessibility.
5. wjtest's setup, over SSH: automatic login, no sleep, screen lock or updates, a Python for
   the checks, and the agent's privacy permissions.

```
  restore image ─► install ─► Setup Assistant ─► bootstrap ─► SIP off │ wjtest's setup
  (Apple's IPSW)   (wjtest-vz)  (typed over VNC)  (SSH in)     (typed) │ (over SSH)
  └──────────────────────── base layer ───────────────────────────────┘ └ setup layer ┘
```

Steps 1-4 are the image's **base** layer, and step 5 is its **setup** layer, an APFS clone of
the base (no extra space). This is the same split Linux and Windows machines have. When only
wjtest's setup changes, **Rebuild setup** (`wjtest vm setup <machine>`) makes a new
version on the same base in a few minutes, without installing macOS or going through Setup
Assistant again. **Rebuild base** (`wjtest vm update`) starts again from the restore image.
`WJTEST_IPSW=<file>` uses an already downloaded restore image.

### Setting one up by hand

```sh
wjtest machine add macos-26 --by-hand
```

Or tick **Set it up by hand** in **Add machine**. macOS still installs by itself; then the
build waits on its install screen (the Machines page opens it), where Setup Assistant is done by hand:
language and region, an optional Apple Account, and so on. Two things it needs:

1. **The account `tester`, password `tester`.** wjtest's setup and its tests use it. (A
   password chosen in Sign-in… replaces `tester` in the setup layer: [Sign-in](machines.md#sign-in-testers-password).)
2. **One line in Terminal** (Finder › Applications › Utilities), shown on the install screen,
   something like `curl -fsSL http://192.168.64.1:51234/bootstrap | sudo sh`. **Type it in**
   types it into the Mac's screen. It lets wjtest in, and wjtest carries on by itself:
   its setup, System Integrity Protection off, its permissions, and the disk becomes the
   machine's base.

**Stop install** ends it, keeping nothing. A blueprint can ask for this itself with
`access.kind = "bootstrap"`. On a macOS 27 Mac, a machine set up by hand isn't provisioned
by Virtualization.framework: Setup Assistant shows as on a new Mac.

Using them:

- **A lease is an APFS clone** of the image, so it's ready in seconds.
- **Two at a time per Mac.** Apple's licence allows two macOS VMs per Mac; further leases
  wait in the queue (`[node] macos_slots`).
- **They need a desktop session.** macOS VMs start only from a process in a logged-in
  session, so they run from wjtestd (as a launchd agent, or on a node), not from an SSH
  login.
- Checks run with the `macos` driver in the VM's session. Progress from inside a macOS VM
  doesn't reach the UI; the check's own steps do.
- Projects use `[prepare.macos]`, `[deploy.macos]` and `[check.macos]` (see
  [Projects](projects.md)).
- **No sound card**, unless the machine asks for one: `sound = true` in its definition
  (`~/.config/wjtest/machines/<name>.toml`, or **Sound** on the VM page's Hardware tab and the
  machine's **Hardware…**) gives its leases a virtio sound card that plays
  through the Mac's own output, so an app can play sound and a check can capture it (a Core
  Audio tap). Output only: no microphone. Its leases may not resume from a saved state; when
  saving fails with it, wjtest notes that for the layer and its leases boot instead (a
  minute or two slower).
- **OpenGL is software.** The VM's display is Apple's paravirtualized graphics device, which
  serves Metal; OpenGL (CGL) finds only Apple's software renderer there. An app that draws with
  OpenGL works, but spends several times the CPU it does on a real Mac: give checks that measure
  its frame time or CPU a budget of their own on macOS VMs, or measure on a real Mac
  ([below](#a-real-mac-as-a-test-machine)).

## A real Mac as a test machine

Any Mac (any chip, any macOS) can be a [physical machine](physical-machines.md): this one
with `wjtest physical enable`, another with `wjtest physical script macos` and `physical
add`. Checks need Screen Recording and Accessibility permission for
`/usr/libexec/sshd-session`, granted by hand in System Settings; `wjtest physical test
<name>` says what's missing.

## A Mac as a shared node

```sh
sudo wjtest node install --print      # what it would do
sudo wjtest node install              # then restart the Mac
sudo wjtest node uninstall [--purge]
```

`node install` on a Mac:

- creates a `wjtest` user that logs in automatically at boot (FileVault must be off for
  that), with its own Colima;
- turns off sleep;
- opens the firewall for the daemon;
- prints how to pair the computer that will control it (see [Sharing
  and nodes](sharing.md#pairing)).

Options:

| Option | Effect |
|---|---|
| `--password <pw>` (or `--password -` to read stdin) | The `wjtest` user's password. Without it, a password automatic login already has is kept, else a random one is set and printed once. Changing it for an existing user asks for an admin password (macOS's secure token). |
| `--no-autologin` | Don't log the user in at boot. |
| `--no-containers` | No Colima for the node. |
| `--screen` | Put the node's own desktop on the UI's Screen tab (Running): Screen Sharing on with a VNC password wjtestd holds, and a `pf` rule so it's reachable only through wjtestd. |
| `--screen-open` | The same, but Screen Sharing stays reachable directly too. |

See [The host's own screen](sharing.md#the-hosts-own-screen) for who may watch and control
it.

**Keeping a node healthy:** see [Running a Mac as a test node](macos-node.md). It covers the
node user's session and keybag (macOS VMs need it unlocked), why the node user's password
must never be changed with `dscl`, turning the screen lock off, saved states, what to check
after a restart, and what the failures look like in the system log.
