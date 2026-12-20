# Blueprints

A blueprint is what a machine or a container target is made from: where its OS comes from,
how wjtest gets in, which packages and desktops it has, and any scripts to run while it's
built. Blueprints are plain files that can be read, copied, changed and shared. Every built-in
machine and container target is a blueprint too, so nothing about how wjtest builds a
machine is hidden.

```sh
wjtest blueprint list                     # built-in and custom, and which machines use each
wjtest blueprint show debian-13           # the resolved manifest and its files
wjtest blueprint preview debian-13 --desktop xfce   # the settings and cloud-init a build would use
```

## Where they are

| | Where | |
|---|---|---|
| Built in | inside wjtest (`recipes/blueprints/`) | read-only |
| Custom | `~/.config/wjtest/blueprints/<name>/` | made, copied or imported |

A blueprint is a directory:

```
my-debian/
├── blueprint.toml          the manifest
├── README.md               optional: what it is, what works
├── base.sh                 optional: replaces wjtest's base script
├── user-data.yaml          optional: replaces the generated cloud-init user-data
├── Dockerfile              optional (container blueprints): replaces the generated one
├── hooks/
│   ├── before-desktop.sh   optional: before the desktop's packages
│   ├── after-base.sh       optional: at the end of the base
│   └── after-setup.sh      optional: after wjtest's setup
├── desktops/<desktop>/     a desktop's script (VMs) or wm.sh (containers)
├── install/                an unattended install's files (macOS, Windows: below)
└── files/                  files copied into the guest for the scripts
```

Its files add up to 4 MiB at most (they travel in the build's cloud-init seed).

## The manifest

A VM blueprint:

```toml
format = 1

[blueprint]
name = "my-debian"
version = "1"                  # bump it on changes; part of what the base is built from
description = "Debian 13 with the organization's certificates"
author = "Platform team"
licence = "MIT"                # of the blueprint's own files, not of the OS
extends = "debian-13"          # optional: a layer over another blueprint (below)

[source]
kind = "cloud-image"           # cloud-image | iso | disk | container | ipsw
url = "https://cloud.debian.org/images/cloud/trixie/latest/debian-13-generic-amd64.qcow2"
# index = "https://example.org/images/"       # or: the newest link in a listing that
# pattern = 'Distro-Cloud-[0-9.]+\.qcow2'     #     matches this pattern
# file = "/srv/images/distro.qcow2"           # or: a file on this computer
sha256 = ""                    # pin it: the build refuses any other file
sha256_url = ""                # or: the distribution's checksum list to check against

[source.aarch64]               # the image for arm64 machines
url = "https://cloud.debian.org/images/cloud/trixie/latest/debian-13-generic-arm64.qcow2"

[access]
kind = "cloud-init"            # cloud-init | unattended | bootstrap | none

[system]
os = "linux"                   # linux | windows | macos
family = "apt"                 # apt | dnf | other
repos = []                     # commands run before any package (adding EPEL, say)
packages = []                  # installed in the base, for every desktop
firmware = "uefi"              # uefi | uefi-secure | bios
hardware = "modern"            # modern | compatible
disk = "32G"
memory = "4G"

[needs]                        # secrets the build needs (below)
PROXY_PASSWORD = "the build proxy's password"

[settings]                     # other machine settings, plain values
min_free_gb = "20"

[desktops.xfce]
description = "Debian 13, XFCE"
packages = ["task-xfce-desktop"]
dm = "lightdm"                 # the display manager
x11 = "xfce"                   # the X11 session's name
default = "x11"

[desktops.gnome]
description = "Debian 13, GNOME"
packages = ["task-gnome-desktop"]
dm = "gdm3"
x11 = "gnome-xorg"
wayland = "gnome"              # the Wayland session's name
default = "wayland"
script = "desktops/gnome/desktop.sh"   # optional: run after this desktop's packages
```

### Sources and how wjtest gets in

| `[source] kind` | What it is | `[access] kind` it allows |
|---|---|---|
| `cloud-image` | An installed disk, configured on first boot by cloud-init. Most Linux distributions publish one. | `cloud-init` |
| `iso` | An installer. | `unattended` (an answer file: Windows), `bootstrap` (install by hand, then run one line), `none` |
| `disk` | A disk image (qcow2, raw, vmdk, vdi, vhd, vhdx, ova). | `cloud-init`, `bootstrap`, `none` |
| `container` | A container image (`image = "debian:13"`, optionally `digest = "sha256:..."`). | `cloud-init` |
| `ipsw` | A macOS restore image (`url = "latest"`: the newest this Mac runs). | `unattended` |

`none` makes a **plain** machine: wjtest never gets in, and only its screen is used.
`bootstrap` machines are installed on their screen in the UI and then let wjtest in with one
command (see [Other sources](machines.md#other-sources)).

URLs must be `https`, or `http` with a pinned `sha256`. An `index` is searched for the newest
link matching `pattern` (with limits on size and time). `drivers` (Windows) is an ISO of
drivers attached during the install.

### Package families

wjtest installs with these itself:

| Family | Distributions | Machines (VMs) | Container targets | Built-in blueprints |
|---|---|---|---|---|
| `apt` | Debian, Ubuntu and their derivatives | yes | yes | `debian-13`, `ubuntu-24.04`, `ubuntu-26.04` |
| `dnf` | Fedora, AlmaLinux, Rocky, CentOS Stream, RHEL | yes | yes | `fedora-45`, `alma-10`, `centos-stream-10` |
| `zypper` | openSUSE (Leap, Tumbleweed), SLES | yes | yes | `opensuse-leap-16.0`, `opensuse-tumbleweed` (rolling) |
| `pacman` | Arch Linux and its derivatives | yes | yes | `arch` (rolling) |
| `apk` | Alpine | no (use `other`) | yes | `alpine-3.23-xfce` (a container target) |

openSUSE Leap 16 has no `x11vnc` and no PulseAudio daemon: its container targets share the
screen with TigerVNC's `x0vncserver` and play through PipeWire's PulseAudio server, which
wjtest's session starts itself. Alpine's `wmctrl` is in its testing repository only, so
Alpine targets go without it (the checks use `xdotool`).

### Other distributions

Any other distribution with a cloud image works through its blueprint, with the package
manager's commands spelled out:

```toml
[system]
family = "other"
install = "emerge --noreplace --quiet-build"   # the packages are appended
refresh = "emerge-webrsync --quiet"            # optional: before installing
clean = ""                                     # optional: after installing
list = ""                                      # optional: "name version" lines, for the package list
tools = ["net-misc/rsync", "dev-lang/python"]  # wjtest's setup's packages, by this distribution's names
desktop_tools = ["net-misc/rsync", "dev-lang/python", "x11-terms/xterm", "x11-misc/xdotool"]
admin_group = "wheel"                          # the group the test user goes in, for sudo
```

The same keys can override a known family's commands. The commands run as root in the guest,
never on the host. A console machine (no desktop) needs only Python and rsync.

**Add machine** › **Custom image** in the UI looks inside a disk image without booting it,
and suggests a blueprint from what it finds: the closest built-in's desktops for apt, dnf,
zypper and pacman systems, these commands filled in for portage and apk systems, or empty
fields to fill in.

## Scripts and hooks

Hooks run as root, inside the machine being built (or inside the image build, for
containers), in fixed places:

| Hook | When | In which layer |
|---|---|---|
| `hooks/before-desktop.sh` | After `repos`, before the desktop's packages | base |
| a desktop's `script` | After that desktop's packages | base |
| `hooks/after-base.sh` | At the end of the base, before the clean-up | base |
| `hooks/after-setup.sh` | After wjtest's setup | setup |

Hooks are given the blueprint's name, version and hash (`BLUEPRINT_NAME`,
`BLUEPRINT_VERSION`, `BLUEPRINT_HASH`), the desktop chosen (`GUEST_DESKTOP_NAME`), and the
machine's settings as `GUEST_*` variables, so one script can serve a whole family. The
files under `files/` are next to them.

`base.sh`, `user-data.yaml` and a container blueprint's `Dockerfile` **replace** wjtest's own
when present. They are the escape hatch, and the UI marks them "replaces wjtest's".

## Copy or layer

```
  a copy                                   a layer (extends = "debian-13")
  ┌──────────────────────┐                 ┌──────────────────────┐
  │ my-debian            │                 │ my-debian            │  only what is set:
  │ everything, its own  │                 │ certificates, proxy  │  merged over ▼
  └──────────────────────┘                 ├──────────────────────┤
   doesn't follow debian-13                │ debian-13 (built in) │  follows its changes
                                           └──────────────────────┘
```

- **A copy** (no `extends`): everything is its own. Full control, and it doesn't follow
  changes to the original.
- **A layer** (`extends = "debian-13"`): only what it sets overrides the original. Its
  tables merge over the original's (a value or a list replaces the original's), and its files
  over the original's files of the same path. It follows the original's changes. This is
  usually what is wanted: "Debian 13, plus the organization's certificates and a proxy".

```sh
wjtest blueprint copy debian-13 ./my-debian    # a copy, as files to edit
wjtest blueprint save ./my-debian              # save it as a custom blueprint (validated first)
wjtest blueprint save ./my-debian --name other
wjtest blueprint delete my-debian              # refused while a machine uses it
wjtest machine add my-debian --desktop xfce
```

To make a layer, write a `blueprint.toml` with `extends` and only what changes, then `save`
it. A layer naming its own image address (`[source] url`, `index`, `file`…) replaces the
original's address whole, and keeps the rest of its source (its kind, a drivers CD).

## Families: macOS and Windows

`macos` and `windows` are **family blueprints** (`[blueprint] abstract = true`): what an OS's
versions share, not machines of their own. They aren't offered by Add a machine, have no
Preview and aren't verified; the Blueprints page marks them **family**. Each version extends
its family and adds its own image and any differences.

Everything that changes from one OS version to the next is a blueprint file, so a new
version is a new blueprint (**Make a layer…** on the family or on the newest version), not a
new wjtest:

| File | In | What wjtest does with it |
|---|---|---|
| `install/setup.toml` | each macOS version | typed into Setup Assistant over VNC (the tester user, no Apple Account…); its last steps type `{bootstrap}` in Terminal |
| `install/provisioned.toml` | macOS 27 | typed instead when Virtualization.framework made the user (`[settings] provision = "1"`, on a macOS 27 Mac) |
| `install/recovery.toml` | `macos` | typed in recoveryOS to turn System Integrity Protection off |
| `install/autounattend.xml` | `windows`, and versions whose Setup differs | Windows Setup's answer file, on the seed CD; on ARM, `amd64` becomes `arm64` and each driver folder's `amd64` `ARM64` |
| `install/provision.ps1` | `windows` | run at the first login: OpenSSH with wjtest's key, the guest tools |

These files are a contract, checked when a blueprint loads, saves or imports:

- the ones a blueprint needs are there (its own or what it extends'): `recovery.toml`
  always for macOS, `setup.toml` when it's set up unattended, `provisioned.toml` with
  `provision`; `autounattend.xml` and `provision.ps1` for Windows;
- a typed file parses (`[[step]]`s whose `keys` use known tokens and key names), uses only the
  values wjtest fills in (`{user}`, `{full_name}`, `{password}`, `{bootstrap}`), and a setup
  file types `{bootstrap}`, the command that lets wjtest in;
- an answer file is well-formed XML, using only `@GUEST@` and `@IMAGE_INDEX@`.

The family blueprints' `README.md` walk through adding a version.

What stays wjtest's is how it gets in and drives a guest (`bootstrap.sh` and the vsock relay
on macOS, the setup layer's scripts, the session scripts). The Files tab lists them under
**wjtest's, this build uses**, read-only: changing them is a change to wjtest.

## What a change does

A machine's base is built from its blueprint's content: the resolved manifest (everything
except its description, author, licence and verification) and every file it uses. Editing a
blueprint marks the machines built from it **base outdated**, and **Rebuild base** (`wjtest
vm update`) applies the change. The UI says what changed ("my-debian changed: 2 packages
added").

A built machine records the blueprint, version and hash it was built from, and the machine
itself gets `/etc/wjtest-blueprint` with them, so a test result can say exactly what it ran
on.

## Secrets: [needs]

A blueprint that needs a secret at build time (a registration key, a proxy password) names
it in `[needs]`, with a description. The values live only on the computer that builds, in
`~/.config/wjtest/blueprint-secrets.toml`, which must be readable by the owner alone (`chmod
600`):

```toml
[my-debian]
PROXY_PASSWORD = "..."
```

A value at the top level of the file works for every blueprint that needs that name. The
build stops and says what's missing when a value isn't set. Hooks get the values as
environment variables, and they are removed from the machine before the base is finished.

## Container blueprints

A container target's blueprint has one desktop, and wjtest generates its Dockerfile:

```toml
format = 1

[blueprint]
version = "1"
description = "Debian 13 with xfwm4"

[source]
kind = "container"
image = "debian:13"
# digest = "sha256:..."        # pin the image

[system]
family = "apt"                 # apt, dnf, zypper, pacman or apk
distro = "debian-13"           # for a project's per-distribution package lists
packages = ["libsdl2-dev"]     # more packages, by this family's names

[desktops.xfce]
description = "Xfce's window manager (xfwm4), X11"
packages = ["xfwm4", "xfconf", "xfce4-settings"]
packages_pacman = ["xfwm4", "xfconf", "xfce4-settings"]   # on another family's image: its names
wm = "desktops/xfce/wm.sh"     # how wjtest's session starts the window manager
driver = "x11"                 # the checks' driver: x11, kwin or gnome
fixes = ["setcap -r /usr/bin/kwin_wayland"]   # commands run as root after the packages
env = { QT_QUICK_BACKEND = "software" }       # set in the image
```

`wm.sh` defines a shell function `start_wm` that wjtest's session calls to start the window
manager or compositor. A `Dockerfile` in the blueprint replaces the generated one entirely;
it may not reach the host (no host mounts, no host network, no secrets), and wjtest refuses
one that tries.

**Add image** in the UI's Machines page (Docker) makes one from a form, showing the generated
Dockerfile.

Blueprints don't list build tools: those are an [environment](containers.md#this-computers-environments)'s,
put on any image, or Linux or Windows VM.

`profile` lines go in `/etc/profile.d` in the image, for login shells: `wjtest run`, `wjtest
term` and the desktop's terminals. The ROS images use it for ROS's setup, which their own
entrypoint would have run:

```toml
[system]
profile = [". /opt/ros/jazzy/setup.sh"]
```

### ROS

ROS comes as images, not as a toolset: its packages exist only for given Ubuntu releases. The
official images are built-in blueprints with no desktop of their own, under **No desktop** in Add image:

| Target | Image | ROS | Ubuntu |
|---|---|---|---|
| `ros-jazzy`, `ros-jazzy-desktop` | `ros:jazzy`, `osrf/ros:jazzy-desktop` | ROS 2 Jazzy | 24.04 |
| `ros-humble`, `ros-humble-desktop` | `ros:humble`, `osrf/ros:humble-desktop` | ROS 2 Humble | 22.04 |
| `ros-noetic`, `ros-noetic-desktop` | `ros:noetic`, `osrf/ros:noetic-desktop` | ROS 1 Noetic (end of life since May 2025) | 20.04 |

The plain ones are ROS's `ros-base`; the `-desktop` ones have RViz and rqt. A desktop (Xfce,
say) and tools go on them as on any apt image.

## Sharing blueprints

```sh
wjtest blueprint export my-debian [--to DIR]          # my-debian-1.wjbp.tar.gz
wjtest blueprint import my-debian-1.wjbp.tar.gz [--name theirs] [--yes]
wjtest blueprint import https://example.org/bp.wjbp.tar.gz
wjtest blueprint import https://git.example.org/blueprints.git#path/to/one
wjtest blueprint updates theirs                       # is there a newer version where it came from?
```

- **Export** writes the blueprint's own files and a `MANIFEST.sha256`. A layer exports with
  what it extends named, not copied.
- **Import** takes a file, a URL, or a git repository (optionally a path in it). It prints
  everything the blueprint brings, its scripts included, before anything is saved, and asks
  (`--yes` saves after printing). The import records where it came from.
- **Updates** checks an imported blueprint's origin for a newer version. Nothing is ever
  updated without importing it again.

The UI's Blueprints page has **Import** with the same review.

### Trust

A blueprint never runs anything on the host. Its scripts run inside the VM being built,
or inside `docker build`. Everything the host does (downloading, checking hashes, converting
disks, generating cloud-init and Dockerfiles) is wjtest's own code, driven by the
blueprint's values, which are validated. Still, a blueprint's scripts run as root in the
machines built from it, so read an imported one before building from it.

## Verifying a blueprint

```sh
wjtest blueprint verify my-debian --desktop xfce      # one desktop
wjtest blueprint verify my-debian                     # each of its desktops
wjtest blueprint verify my-debian --keep              # keep the machine it built
```

Verify builds a throwaway machine from the blueprint (for a container blueprint, its
images), runs wjtest's own guest checks in it (windows, focus, moving, screenshots, progress),
records the result, and throws the machine away. The result is what `machine available`
shows as **TRIED**, and what the Blueprints page shows as verified. It runs as a job and
takes its turn in the [build queue](daemon.md#the-build-queue).

## The Blueprints page

**Blueprints**, in the header, lists every blueprint in a sidebar, with tabs for custom,
VM and Docker ones. Pick one to see, on the right:

- **Files:** its own files, those it inherits, and wjtest's own files a build from it uses
  (read-only), with syntax highlighting. Custom blueprints' files can be edited, added and
  saved here.
- **Changes:** what it changes against the blueprint it extends, or against its earlier
  saves.
- **Preview:** what a build would use. For a VM blueprint, per desktop: the `GUEST_*`
  settings, the files that go into the machine, the cloud-init user-data and the base script.
  For a container blueprint: the generated (or its own) Dockerfile and wjtest's setup on it,
  with unsaved edits when there are any.
- **Values:** its manifest with what it extends merged in.

Actions there: **Add a machine from it** (or **Build it**, for a container target),
**Make a layer…**, **Copy…**, **Export**, **Verify…**, **Check for updates** (imported ones)
and **Delete**, plus **Import** at the top. Drag the sidebar's edge to resize it; on a
narrow screen the details slide in over the list.
