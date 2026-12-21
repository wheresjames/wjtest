# Machines, images and layers

A **machine** is something to test on: `debian-13-xfce`, `fedora-45-kde`, `windows-11`,
`macos-15`. The user adds machines, and wjtest builds their disks. This page explains
how machines are defined, how their disks are built as layers, and how to update and clean
them up. [Using VMs](vms.md) is about running them.

## Adding a machine

```sh
wjtest machine available                          # what can be added
wjtest machine add debian-13 --desktop xfce       # define debian-13-xfce and build it
wjtest machine add ubuntu-24.04 --desktop kde --name kde-test --memory 6G --disk 40G
wjtest machine add windows-11
wjtest machine add debian-13 --desktop console    # no desktop: SSH and the text console only
```

The first argument is a [blueprint](blueprints.md): wjtest's built-in ones, or custom ones. A Linux
blueprint offers one or more desktops; pick one with `--desktop` (a blueprint with only one
picks it by itself). Windows and macOS have their desktop built in.

The built-in blueprints:

| Blueprint | Desktops | Notes |
|---|---|---|
| `ubuntu-26.04` | GNOME, KDE, Xfce | The current Ubuntu LTS. GNOME is Wayland only. |
| `ubuntu-24.04` | GNOME, KDE, Xfce, Cinnamon | Cinnamon as Linux Mint 22 has it (Mint is built on 24.04). |
| `debian-13` | Xfce, GNOME, KDE, Cinnamon | |
| `fedora-45` | GNOME, KDE | |
| `alma-10` | GNOME | Compatible with RHEL 10, which has no X11 session. |
| `centos-stream-10` | GNOME | The upstream of RHEL 10, a step ahead of it. |
| `opensuse-leap-16.0` | KDE, GNOME | |
| `opensuse-tumbleweed` | KDE, GNOME | Rolling. |
| `arch` | KDE, GNOME | Rolling: upstream's newest, Wayland only. x86_64 only. |
| `windows-11` | | Windows 11 LTSC evaluation; also ARM64. See [Windows](#windows). |
| `windows-server-2025` | | Server 2025 evaluation, with the Desktop Experience. |
| `windows-10` | | From a user-supplied ISO: Microsoft doesn't offer one. |
| `macos-27` | | On a Mac with Apple silicon running macOS 27. See [macOS](#macos). |
| `macos-26` | | macOS 26 Tahoe, on a Mac running 26 or newer. |
| `macos-15` | | macOS 15 Sequoia, on a Mac running 15 or newer. |

| Option | Meaning |
|---|---|
| `--desktop D` | One of the blueprint's desktops, or `console` for none. |
| `--name N` | The machine's name. Default: `<blueprint>-<desktop>`. Lowercase letters, digits, `.` and `-`, up to 48 characters. |
| `--memory 6G`, `--disk 40G`, `--cpus 4` | Sizes, instead of the blueprint's. |
| `--arch x86_64\|aarch64` | The CPU. Default: this computer's, when the blueprint has an image for it. |
| `--theme light\|dark` | Its desktop's theme. Default: the desktop's own. See [Appearance](#appearance). |
| `--background '#rrggbb'` | Its solid background colour (default `#2b3440`); `picture` keeps the desktop's own. |
| `--no-build` | Only write the definition. Build later with `wjtest vm create <name>`. |

Adding writes `~/.config/wjtest/machines/<name>.toml` and starts the build as a job. The
definition is short and can be edited:

```toml
# ~/.config/wjtest/machines/debian-13-xfce.toml
from = "debian-13"
desktop = "xfce"
memory = "4G"           # any of the blueprint's settings can be changed here
disk = "40G"
```

**Add machine** on the UI's Machines page (QEMU) does the same, showing every setting, where each comes
from, the files the build uses, and a preview of what it generates. From there it can also
start from a disk image or a user-supplied ISO (see [Other sources](#other-sources)).

```sh
wjtest machine list                 # defined machines, built or not, current version, layers
wjtest machine show debian-13-xfce  # its settings, image versions, layers and VMs
wjtest machine remove debian-13-xfce            # the definition only
wjtest machine remove debian-13-xfce --images   # its images, layers and VMs too (refused while one runs)
```

### A custom machine without a blueprint

For a cloud image that no blueprint covers, without writing a blueprint:

```sh
wjtest machine add custom --name my-distro --image https://example.org/cloud.qcow2 \
    --family apt --desktop-packages "xfce4 lightdm" --dm lightdm --x11 xfce
```

`--family` is `apt` or `dnf`, `--dm` the display manager (`gdm`, `gdm3`, `sddm`, `plasmalogin`,
`lightdm`), and `--x11` and `--wayland` the session names (as in
`/usr/share/xsessions/<name>.desktop`). For anything more, write a blueprint.

## How a machine's disks are built

A machine's image is a stack of layers. Each layer is a qcow2 file that stores only the
blocks written at its level; reads fall through to the level below.

```
 download          base                setup                project layer         VM
 ────────          ────                ─────                ─────────────         ──
 cloud image  ─►   the installed  ─►   wjtest's part:  ─►   one project's    ─►   what one VM
 or ISO            OS + desktop        test user, auto-     build dependencies     writes
                                       login, SSH, tools
 read once         a full disk         differences only     differences only      differences only
                   (3-10 GB;           (0.2-1 GB)           (0.5-3 GB)            starts at 0
                   Windows ~20)
```

- **The download** is the distribution's cloud image (an installed disk) or an installer
  ISO. It's needed only to build the base. Settings › Storage lists them.
- **The base** is a clean install: the OS, its desktop and display manager, and the user
  wjtest comes in as (`tester`). It's the slow part to build and changes least.
- **The setup** is wjtest's part, the same on every machine of a family: automatic login of
  `tester`, SSH with wjtest's key, screen lock, power saving and update prompts off (on
  Windows, Windows Update's restarts and notification banners too), the session script that
  records the session for checks and runs session hooks, and the agent's tools (Python with
  GObject, `xdotool`, `xterm` and so on; wjtest's GNOME Shell extension on GNOME). Nothing of
  any project's.
- **Project layers** hold one project's `[prepare]` (see
  [Projects](projects.md#prepareos-the-project-layer)). Several projects on one machine
  share its base and setup.
- **A VM** is an empty overlay on the top layer, made in an instant. A clean machine is a
  new overlay; nothing is copied.

Windows images, and machines installed by hand, are *flat*: their install does wjtest's setup
too, so there is no separate setup layer. macOS images have both layers
([macOS](macos.md#macos-vms)).

### The rules

- **A layer never changes once built.** Its differences only make sense on top of the exact
  layer below. So base and setup are versioned together, and an update builds a new version
  beside the old one.
- **Building is all or nothing.** A build boots an overlay on the parent, does its work over
  SSH, cleans package caches, trims, shuts down cleanly, records what it did, and only then
  is renamed into place. A failed build is kept as `*.failed` for a look and is never used.
- **Each layer records what built it** (`layer.json`, `image.json`): its parent, and a hash
  of its inputs (the blueprint, wjtest's setup script). When an input changes, the UI marks
  the layer **base outdated** or **setup outdated**, and says why.
- **One build of a layer at a time.** A second build of the same layer waits for the first
  and uses its result.

## Versions

```
~/.local/share/wjtest/images/debian-13-xfce/
├── 20261124/            a version: base.qcow2, setup/, image.json, firmware variables
├── 20261126/
├── 20261126.2/
└── current -> 20261126.2
```

New VMs start on the current version. A VM stays on the version it was made on until it's
reset, so updating a machine never breaks a VM that's using it.

```
  20261124     base A ── setup 1                       ◄─ an old VM still runs here
                 │
  20261126     base B ── setup 2      (vm update: a new base, and a setup on it)
                 │ hard link, no copy
  20261126.2   base B ── setup 3      (vm setup: the same base, a fresh setup)  ◄─ current
                                                                                   new VMs
```

| | Command | What it does | Takes |
|---|---|---|---|
| **Build** | `wjtest vm create <machine>` | The first version: base and setup. | 20-40 min (Windows 20-60) |
| **Update setup** | `wjtest vm setup <machine>` | A new version that shares the current base (a hard link: no copy, no download) with a fresh setup layer. | minutes |
| **Rebuild base** | `wjtest vm update <machine>` | A new version, base and setup. Downloads the image again first when the server has a newer one. | as a build |
| **Make current** | `wjtest vm make-current <machine> [version]` | Another finished version becomes current: the one before, or the one named. | instant |
| **Delete** | `wjtest image rm <machine> <version> [--with]` | A version that isn't current. `--with` also deletes the stopped VMs and project layers on it. | |

When the newest version's setup failed, `vm setup` finishes that version in place instead of
making another.

In the UI each machine has **Update** when something is outdated: it rebuilds what changed (the
setup alone when only wjtest's setup changed, otherwise asks).

### Downloads and checksums

An update downloads the machine's image again when the server has a newer one, and any build
does when the distribution's checksum list names another file. A blueprint that pins its
image's `sha256` keeps the file it names and refuses any other. Each version records which
file it was built from.

## By what it is, not its name

Where a command takes a machine (`lease`, `vm up`, `run --on`, `test`), it also takes what the
machine should be, and uses an existing one that fits:

```sh
wjtest lease ubuntu-24.04+gnome          # a machine built from ubuntu-24.04 with GNOME
wjtest run --on windows-11 -- 'ver'      # no machine called windows-11? any built from that blueprint
wjtest run --on app@ubuntu-24.04+kde+x11 -- 'make'
wjtest lease macos-26                    # on another computer when this one can't run it
```

The parts and the order of choice are in [Projects](projects.md#targets): a project's `[targets]` says
its machines the same way. `wjtest machine add` warns when a machine of the same blueprint and desktop
is there already: one machine runs many VMs at once, so a second is only useful with other hardware.

## A terminal in a VM

```sh
cd ~/myproject
wjtest term --on vm:debian-13                                    # a fresh VM, this folder mapped in; released on exit
wjtest term --on installer-windows@msvc-cmake@vm:windows-11 --keep   # kept after exit
wjtest term --on installer-windows@msvc-cmake@vm:windows-11/work     # a named VM, work
wjtest term --on mac1/macos-27/installtest                           # a named VM on the node mac1
```

- **A fresh VM** is leased each time, and released when the shell ends (`--keep`: it stays until
  released or idle, as a lease does).
- **A named VM** (`.../<name>`): the first run makes `windows-11/work` on that layer (built
  first when missing) and keeps it. Each next run comes back to it: it's started when it's stopped,
  and joined when it's running. Leaving never removes it: `wjtest vm down windows-11/work` stops it,
  `wjtest vm discard windows-11/work` removes it. Made before its environment changed, it opens as
  it is and says so (discard it for one on the new layer).
- **A named VM on a node** (`<node>/<machine>/<name>`, or `<env>@vm:<node>/<machine>/<name>`)
  works the same way, on that computer. There its name starts with this computer's name on the
  node, so two computers' VMs never collide: `mac1/macos-27/installtest` is
  `mac1/macos-27/devbox-installtest` there, and `term` says so. Names are lowercase. It counts
  against the node's limits for this computer (kept VMs, and their disk: `paired set` there),
  and a VM by that name that's another computer's is refused. `wjtest vm down` and
  `wjtest vm discard` take its full name (`mac1/macos-27/devbox-installtest`).
- **The folder** is mapped in: a Windows VM on this computer has it as `W:`; Linux, macOS and other
  computers' VMs over the shell's SSH connection. Over SSH (sshfs; SSHFS-Win on Windows) a file
  changed here reads as it is now, and a file new or gone here shows within a second. A named Windows VM gets `W:` when it starts;
  coming back to it while it runs from another folder maps that one as `X:`. `--copy` copies it in
  instead; `--no-map` brings no folder (the shell starts in the VM user's home). An AI agent's
  terminal brings the folder only with `--map` or `--copy`. When the shell ends, a folder still in use is unmounted by force, and `term` names the
  programs that held it (they're left in a folder that's gone): start programs that should
  outlast the shell from another folder (`cd ~ && ...`).
- **`--x11`** (a Linux VM, here or on a node): graphical programs started in the shell open on this
  desktop, over the shell's SSH connection (X11 forwarding). For example:
  `wjtest term --on debian-13-xfce/work --no-map --x11`.
  - It needs an X11 display where `term` runs: an X11 desktop, a Wayland one with XWayland, or
    XQuartz on a Mac; and `xauth`. In the VM, `xauth` is installed and sshd's forwarding turned on
    when missing.
  - While the shell is open, programs in the VM can see this desktop's screen and keys. It's only
    on when asked for, and refused to AI agents.
  - The programs still run in the VM, without this computer's GPU, and each picture goes over the
    connection: it suits ordinary windows, not 3D or video. For a program that serves a port, the
    [Ports tab](vms.md#the-ports-tab) lets its viewer run on this computer instead.
- **A macOS VM** has the folder at `~/work/<name>`, mapped the way `--map` says:
  - `nfs` (the default): macOS's own NFS client (`mount_nfs`; no portmapper or lock manager,
    locks kept in the VM). It asks about a file each time it's opened, so a file changed here
    reads as it is now, memory-mapped or not. A file saved by renaming another over it (as most
    editors save), or new here, shows within a second (folders are asked about once a second);
    until then the one before reads whole. A file read while it's being written here reads as
    it was or as it is, never a mix. It only ever writes what a program in the VM wrote. Files are the VM
    user's; macOS's own files (`._*`, `.DS_Store`) stay in memory, never written to the folder.
  - `webdav`: macOS's own WebDAV client. It can keep serving a file's old contents in the VM:
    a file a program once memory-mapped (a compiler, moc) reads, after it changed here, as its
    old contents padded with zeros to the new size, until the folder is mounted again.
    `wjtest-remount` (in the session's PATH, with each `--map`) does that; a shell that was in
    the folder then needs `cd ~/work/<name>` again. What the client writes back of such a file
    never overwrites the file here: an older version is dropped, and a write onto a file that
    changed here since the VM read it is kept as `<file>.wjtest-conflict` beside it (and said).
  - `sync`: the WebDAV mount, and a copy of the folder's files at `~/sync/<name>` (git's files
    in a repository, as `--copy` takes them), the VM's own, where the shell starts: build there.
    `wjtest-sync` brings it up to date (what changed or is new, straight from this computer,
    and what's gone removed; `--all`: every file again). One way: what changes in the copy
    stays in the VM.

## Environments on VMs

An [environment](containers.md#this-computers-environments) (a named list of tools) goes on a
Linux, Windows or macOS VM as it does on a Docker image (the **Environments** page, or a terminal): wjtest installs the tools in the VM, checks each, and
keeps the result as a layer on the machine's setup. VMs of apt, dnf, zypper and pacman
distributions.

```sh
wjtest env set qt-dev cmake ninja qt6 --on vm:debian-13   # an environment, put on a VM
wjtest vm tools qt-dev@vm:debian-13                       # build it now (else: when it's first used)
wjtest run --on qt-dev@vm:debian-13 -- 'cmake --version'
wjtest lease qt-dev@vm:debian-13
wjtest vm up qt-dev@vm:debian-13/work                     # a named VM, debian-13/work, on it
wjtest vm tools debian-13 cmake uv --env mytools          # chosen tools, kept as an environment
```

- **Use the full name:** `qt-dev@vm:debian-13`, or `qt-dev@vm:lab1/debian-13` on another computer.
  `qt-dev` alone isn't enough: an environment can be in several places.
- **Combine them:** `a+b@vm:windows-11` merges two into one layer; `installer-windows@msvc-cmake@vm:windows-11`
  puts one on another, so MSVC is built once and shared
  ([Combining environments](containers.md#combining-environments)). On another computer's machine,
  each level is built there on the one below.
- **For a short name, make an alias:** `wjtest alias set qt env:qt-dev@vm:debian-13`, then `wjtest lease qt`.
  It works on this computer only, so use full names in shared files.
- **A layer saved by hand** can have names too: `wjtest alias set saved layer:debian-13/<layer>`,
  or **Names…** in its menu. It isn't removed until its names are.
- **In a project,** `[targets] vms = ["qt-dev@vm:debian-13"]` works with `[envs]`
  ([Projects](projects.md#envs-environments)). The project's `[prepare]` goes on top of the tools,
  on another computer's machine too (built there, as the environment's layer is).
- **Changes** to the environment, or a rebuilt setup, build a new layer at the next use. *Remove
  unused images* removes one no name means after 30 days without use.
- Tools are on PATH for every SSH command, login shell and desktop session, but not under `sudo`.
- **Another computer's VMs** (`vm:mac1/macos-26`) are on the **Environments** page with this computer's own.
  The layer is built there, in one of its VMs, and kept there; this computer keeps the environment.
  On that computer's page under **Machines**, **+ Add environment** adds one, and those of this
  computer are in the machine's tree with their menus.
  Taking the environment off removes that layer, unless one of its VMs stands on it.

### On Windows VMs

On the **Environments** page, or in a terminal:

```sh
wjtest env set build-win git cmake ninja node python --on vm:windows-11
wjtest run --on build-win@vm:windows-11 -- 'cmake --version'
```

| | |
|---|---|
| Tools | `cmake`, `git` (with Git Bash), `go`, `java` (Temurin 21 and Maven), `msvc2022` or `msvc2026` (Microsoft's C++), `msys2` (GCC), `ninja`, `node`, `poco` (POCO C++ Libraries), `powershell` (PowerShell 7), `python`, `qt6`, `rust`, `uv`, `vcpkg` |
| Where they go | `C:\tools\<tool>`, on the PATH of every SSH command, terminal and desktop program |
| Versions | one exact version of each; its download is checked before it's used. The `msvc` tools and `msys2` install the newest |

- **Rust** links with Microsoft's tools: add `msvc2022` or `msvc2026`, and build through `vsdev`.
- **Qt** (6.8.3) is Qt's build for Microsoft's compiler, with `Qt6_DIR` set. With MSYS2, use
  MSYS2's own Qt package instead.
- **POCO** (1.15.4) is built from its source with `msvc2022` or `msvc2026`, which the environment needs too,
  as Debug and Release DLLs (the Debug ones end in `d`), with `Poco_DIR` set for CMake's `find_package(Poco)`.
  Building it adds 20 to 40 minutes. Crypto, NetSSL and JWT are left out: they need OpenSSL.
- **vcpkg** is set up in `C:\tools\vcpkg`, with `VCPKG_ROOT` set. Libraries are built when a project asks for them.
- **Other packages** come from MSYS2, with the `msys2` tool (below). An environment shared with
  Linux must list Linux's by family: `packages = { apt = ["jq"], msys2 = ["mingw-w64-ucrt-x86_64-zlib"] }`.
- **Git Bash** isn't on PATH. Run it as `C:\tools\git\bin\bash.exe`.
- **Some tools have a license to check first.** wjtest warns when one is picked, with a link.
- `C:\tools` is left out of Windows' virus scans, to make installing faster.

### MSYS2: GCC on Windows

```sh
wjtest env set build-gcc msys2 cmake ninja --packages msys2=mingw-w64-ucrt-x86_64-SDL2 --on vm:windows-11
wjtest run --on build-gcc@vm:windows-11 -- 'msys2 "cmake -G Ninja -B build && cmake --build build"'
```

- **Provides** MSYS2 in `C:\msys64`, with its UCRT64 GCC on PATH. Intel and AMD only.
- **`msys2 <command>`** runs something in MSYS2's UCRT64 shell: `msys2 ./configure`, or a line of shell
  in quotes: `msys2 'make -j4 && make check'`. `msys2` by itself opens a shell. MSYS2's Unix commands
  aren't on PATH, as some hide Windows' own (`find`, `sort`).
- **Packages** are MSYS2's full names. Find them at packages.msys2.org.
- **Versions:** the packages are the newest when the layer is built. A built layer doesn't change. Built
  again, it may get newer ones: the layer's *Packages* tab lists them and what changed.
- **CMake** needs `-G Ninja`. It finds GCC anywhere, but MSYS2's libraries only when run through `msys2`,
  or with `-DCMAKE_PREFIX_PATH=C:/msys64/ucrt64`.

### MSVC: Microsoft's C++ compiler

```sh
wjtest env set build-msvc msvc2022 cmake ninja --on vm:windows-11
wjtest run --on build-msvc@vm:windows-11 -- 'vsdev "cmake -G Ninja -B build && cmake --build build"'
```

- **Two versions:** `msvc2022` and `msvc2026`. An environment can have one of them, not both.
- **Provides** Microsoft's Build Tools of that year for C++, with the Windows SDK. About 6 GB. Intel and AMD only.
- **Check the license first:** Microsoft's Build Tools aren't free for every use. wjtest shows the link.
- **`vsdev <command>`** sets the compiler up, then runs something: `vsdev cl hello.cpp`, or a line in
  quotes. `vsdev` by itself opens a command prompt. Without it, `cl` isn't on PATH.
- **32-bit programs:** set `VSDEV_ARCH=x86` first (it's `x64` otherwise).
- **With MSYS2 too:** `vsdev` sets `CC` and `CXX` to `cl`, so CMake takes Microsoft's compiler. Outside it,
  `cmake -G Ninja` takes GCC, and `cmake` without `-G` takes Microsoft's. Use a build folder for each: CMake
  keeps the compiler it first found.
- **Versions:** Microsoft's installer gets the newest release of that year. The layer's *Packages* tab lists it.

### On macOS VMs

On the **Environments** page, or in a terminal. `mac1` is the Mac that runs the VM:

```sh
wjtest env set build-mac c cmake ninja --on mac1/macos-26
wjtest run --on build-mac@mac1/macos-26 -- 'cmake -G Ninja -B build && cmake --build build'
```

| | |
|---|---|
| Tools | `c` (Apple's Clang, make and macOS SDK), `cmake`, `git`, `go`, `homebrew` (brings `c`: Homebrew needs Apple's Command Line Tools), `java` (Temurin 21 and Maven), `ninja`, `node`, `poco` (POCO C++ Libraries), `python`, `qt6`, `rust`, `uv`, `vcpkg` |
| Where they go | `/opt/<tool>`, on the PATH of every SSH command, terminal and desktop program. Apple's go in their usual folder |
| Versions | one exact version of each; its download is checked before it's used. Apple's tools are the newest |
| Not on | Intel Macs |

- **`git` brings `c`:** Git on macOS is part of Apple's tools.
- **`python`** is 3.14. `python3.12` is also there: wjtest's own.
- **POCO** (1.15.4) is built from its source with Apple's Clang, in `/opt/poco` with `Poco_DIR` set.
  Crypto, NetSSL and JWT are left out: they need OpenSSL.
- **Other packages** come from Homebrew, with the `homebrew` tool: `packages = { macos = ["jq"] }`, or
  `--packages macos=jq` in a terminal. They're the newest when the layer is built; its *Packages* tab lists them.
  An environment shared with Linux lists Linux's by family: `packages = { apt = ["jq"], macos = ["jq"] }`.

## Cleaning up

```sh
wjtest image list                   # versions and layers, with sizes
wjtest image gc --dry-run           # what would go
wjtest image gc                     # remove what nothing uses
wjtest clean                        # remove downloads (built machines keep working)
wjtest clean --all                  # downloads and the container images
wjtest storage                      # disk use of WJTEST_HOME, by kind and machine
```

`image gc` (**Remove unused images** in Settings › System) removes:

- image versions other than the current one that no VM or layer uses (found from the qcow2
  backing chains);
- project layers built on an image version that isn't current and that no VM uses;
- failed builds;
- saved layers whose expiry date has passed, when nothing stands on them.

It keeps project layers on the current version (they're the cache), kept VMs, saved layers
without an expiry, and everything they stand on.

## The UI's Machines page

Each machine shows its disks as a tree: the download each version came from, its base and
setup, the project and saved layers on them, and the VMs on those, each with the space it
adds. Every disk has a menu: **Start VM…** on it, **Browse files**, **Make current**,
**Delete** (its label says what goes with it), and on a layer with others on it **Delete
what's on it**, which deletes those (its project layers and stopped VMs) and keeps the layer:
a run's build dependencies on an environment, say, without the environment. A saved layer on
it, or an alias naming one, stops both. Click a disk's name for its details: its kind,
file, sizes, what it stands on and what stands on it, its record, and the end of its build
log.

When an environment's layer is built again (its tools changed, or Rebuild), its old layer
goes, and with it the layers built on it for those tools (a run's or a project's build
dependencies): they're built again on the new one when next needed. The old layer stays, and
the build's log says why, while a saved layer, an alias, a VM or another environment's layer
stands on it, or another build runs on the machine.

While a build runs, it shows as a row in the tree with its progress, a **Log** button and
**Cancel**. Builds take turns: see [the build queue](daemon.md#the-build-queue).

## Hardware

A machine's virtual hardware has two presets:

| Preset | Disk | Network | Display |
|---|---|---|---|
| `modern` (default) | virtio | virtio | virtio with OpenGL (`virtio-gl`; plain `virtio` on Windows) |
| `compatible` | SATA | e1000 | QEMU's standard VGA |

`modern` is fast and needs the guest's virtio drivers. `compatible` is what nearly every
installer finds without extra drivers. Each part can also be set on its own in the
machine's definition:

```toml
hardware = "compatible"
disk_bus = "nvme"            # virtio, sata, nvme
nic = "e1000e"               # virtio, e1000, e1000e, rtl8139
video = "std"                # virtio-gl, virtio, std, cirrus
firmware = "bios"            # uefi, uefi-secure, bios
```

**Hardware…** in a machine's menu in the UI changes these and restarts the VM on the new
hardware.

### Network access

```toml
network = "off"              # its VMs reach neither the network nor this computer
```

A machine with its network blocked runs its VMs with QEMU's user networking restricted
(`restrict=on`). The guest can't reach the internet, the local network or this computer.
QEMU's DHCP then gives the guest no default route and no DNS server, so to the guest it looks
like having no network at all, rather than a network that doesn't answer.
wjtest still gets in over SSH, and the port forwards still work, because QEMU's forwarding
rules aren't affected. Building the machine's images (installing, provisioning, layers)
still has the network, because packages come from it. Hardware… sets it as **Network
access**, from each VM's next start.

A macOS machine (Virtualization.framework) with its network blocked runs its VMs with a network
card that nothing answers (no address, no route, no DNS), instead of Apple's NAT. wjtest still
gets in, because SSH goes over the VM's virtio socket.

## CPU architecture

On an Apple silicon Mac (or another arm64 computer), `machine add` builds arm64 machines:
every Linux blueprint and Windows 11 (IoT Enterprise LTSC, the ARM64 evaluation) have arm64
images. `--arch x86_64` adds an emulated x86 machine instead. Emulated machines are many
times slower, and must be requested when leasing (`--emulated`).

## Other sources

Besides a distribution's cloud image, a machine can come from:

- **An installer ISO**, installed unattended when the blueprint has an answer file (Windows),
  or by hand: wjtest boots it with its screen open in the UI (**Install screen**); the user
  installs the OS, then runs one line in the new system that lets wjtest in. That line is
  shown on the install screen:

  ```sh
  curl -fsSL http://10.0.2.100/bootstrap | sudo sh       # Linux
  irm http://10.0.2.100/bootstrap.ps1 | iex              # Windows, in PowerShell as administrator
  ```

  wjtest then installs its setup over SSH. **Install wjtest tools** in a machine's menu does
  the same for a machine installed without them.
- **A disk image** (qcow2, raw, vmdk, vdi, vhd, vhdx, ova): looked into without
  booting it, and a blueprint suggested from what's inside.
- **A plain machine**: no wjtest access at all, its screen only. Useful for trying an
  installer or an OS that can't run wjtest's tools.

**Add machine** › **Custom image** in the UI starts all of these.

## Appearance

A machine's desktop can be light or dark, and has a solid background colour unless asked
for its picture: a VNC viewer gets a solid colour far faster, and in far fewer bytes, than a
picture. `--theme` and `--background` when adding it, **Add machine** › Machine, or later
**Appearance…** in its menu. In its definition:

```toml
theme = "dark"            # or "light"; without it, the desktop's own
background = "#1e1e2e"    # without it, #2b3440; "picture": the desktop's own picture
```

wjtest sets them in the desktop's own settings each time a VM starts, from a script it copies
in over SSH. Nothing in the machine's images changes, so a change needs no rebuild, and VMs on
older images get it too. Changing them applies to the machine's running VMs at once
(`wjtest vm appearance <vm>` does it by hand). Removing the theme, or setting the background to
`picture`, puts back what wjtest changed.

| Desktop | Theme | Background |
|---|---|---|
| GNOME (and Ubuntu's) | colour scheme and GTK theme (Adwaita, Yaru) | no picture, a solid colour |
| Cinnamon | GTK theme (Mint-Y, Adwaita) and the colour scheme | no picture, a solid colour |
| Xfce | GTK theme (Greybird, Adwaita) | each monitor's and workspace's backdrop |
| KDE Plasma | Breeze or Breeze Dark (the look and feel) | Plasma's plain colour wallpaper |
| Other Linux desktops | GTK apps' dark preference | left as it is |
| Windows | apps' and the system's light or dark mode | no picture, a solid colour |
| macOS | dark mode | a one-colour picture |

Apps that don't follow the system's setting (some older GTK and Qt apps) stay as they are.
Checks that compare screenshots see the machine as it looks, so light and dark machines need
their own references.

## Aliases

A machine's name is fixed once it's added, but it can be given short names (aliases), which can be
changed any time. An alias works wherever the machine is named: `wjtest lease`, `vm`,
`run --on`, `check`, `ssh`, `deploy`, the API.

```sh
wjtest machine add fedora-45 --desktop kde --alias work   # one as it's added
wjtest machine alias fedora-45-kde kde                    # another
wjtest lease work                                         # fedora-45-kde
wjtest machine unalias kde
wjtest machine aliases                                    # each machine and its aliases
```

In the UI: the Alias field on Add machine, and **Aliases…** in a machine's menu. They're kept
in `config.toml`'s `[aliases]`, the same table as the Docker targets' (a nickname means one
thing; giving it to a machine takes it from a target that had it). A machine's own name wins
over an alias, and its aliases go when it's removed. On another node, a plain alias is
resolved here; `node/<alias>` is resolved by that node, with its own aliases.

## Sign-in: tester's password

wjtest's VMs sign in as `tester`, and its password is `tester` unless another is chosen.
It keeps out people at a machine's screen or on its network (a bridged VM, a shared computer);
anyone who can run wjtest can still log in, with wjtest's SSH key. Containers have no password;
physical machines keep their own account.

The password that applies to a machine is, in order:

1. **its own choice**: **Sign-in…** in its menu: tester, random (made for it and kept), or its
   own password;
2. **this computer's**: Lab › Policies › **tester's password**: tester, custom,
   or random per machine (`[guests] password`);
3. **tester**.

Every image's base is still built with `tester` (macOS types it into Setup Assistant); the
**setup layer** sets the chosen password. So a change marks machines **setup outdated**, and
**Update setup** (`wjtest vm setup <machine>`) applies it in minutes, keeping the base. Each
image records what its setup set, and **Sign-in…** shows it (with Show and Copy) and whether
the next setup changes it.

```sh
wjtest machine password deb                     # user, password, and the next one if it differs
wjtest machine password deb random              # its own choice (computer, default, random, own)
wjtest machine password deb own                 # asks for it (or reads stdin)
wjtest machine password --computer own          # this computer's machines
wjtest vm setup deb                             # apply it
```

The passwords are in `guest-passwords.toml` in the configuration directory (0600), never in
`config.toml` or a machine's definition. Any OS takes one of up to 64 characters without line
breaks; random ones have upper- and lower-case letters, digits and dashes, as Windows Server
asks. On macOS the login keychain's password changes with it, and automatic login keeps
working on every OS.

## Windows

`wjtest machine add windows-11` installs Windows 11 LTSC from Microsoft's evaluation ISO,
unattended, with Secure Boot and a TPM. `WJTEST_WIN_ISO=<file>` installs from a separately
downloaded ISO instead. The evaluation runs for 90 days; `wjtest vm list` shows when it ends.

The other Windows blueprints install the same way:

- `windows-server-2025`: Windows Server 2025 Standard with the Desktop Experience, from its
  evaluation ISO (180 days). Server Manager is kept from opening at each login.
- `windows-10`: Microsoft doesn't offer a Windows 10 download, so it installs only from an
  user-supplied ISO: `WJTEST_WIN_ISO=<file> wjtest vm create <machine>`. Use an edition that
  installs without a product key, such as Enterprise LTSC 2021 evaluation or volume media.

Windows VMs get OpenSSH (with PowerShell as its shell), automatic login of `tester`, and
wjtest's session scripts in `C:\wjtest\`. Checks and other desktop work run in the logged-in
session through scheduled tasks, since SSH sessions on Windows have no desktop.

## macOS

`wjtest machine add macos-15` (or `macos-26`, `macos-27`) on an Apple silicon Mac builds a macOS
VM from Apple's restore image with nobody touching it. Each blueprint is pinned to one restore
image, and a Mac runs only macOS versions up to its own. See [macOS](macos.md#macos-vms).
