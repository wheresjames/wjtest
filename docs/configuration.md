# Configuration

wjtest keeps its configuration and its data in two places, both of which can be moved:

| | Default | Set with |
|---|---|---|
| Configuration | `~/.config/wjtest` (`$XDG_CONFIG_HOME/wjtest`) | `WJTEST_CONFIG` |
| Data | `~/.local/share/wjtest` (`$XDG_DATA_HOME/wjtest`) | `WJTEST_HOME` |

Projects' results and builds are in neither: they stay in each project's `.wjtest/`.

## The configuration directory

```
~/.config/wjtest/
├── config.toml                  settings (below)
├── machines/<name>.toml         the machines added
├── blueprints/<name>/           custom blueprints
├── blueprint-secrets.toml       values for blueprints' [needs] (chmod 600)
├── guest-passwords.toml         tester's passwords on VMs (0600; Sign-in…, docs/machines.md)
└── runs.d/<name>.toml           run recipes
```

Everything here is plain text that can be edited. wjtest changes `config.toml` only through its
own commands (sharing on and off, the placement order, `physical enable` setting `[host]
features`), and when it does it keeps comments, order and other tables. The LAN UI's
on/off switch and paired browsers are kept in the data directory's `state/` instead.

## config.toml

### [node]

The daemon's settings.

```toml
[node]
name = "lab1"                 # this computer's name when pairing, and in the UI (default: its host name)
listen = "0.0.0.0:7311"       # sharing on: the network address (set by Sharing / wjtest share)
address = "lab1.example.org:7311"   # the address others use to reach it, when it differs
enrol_port = 7312             # the pairing port (TCP, while needed) and scans' (UDP, while visible)
ui_port = 7310                # the web UI on 127.0.0.1

capacity_mb = 24000           # memory for VMs, containers and Android devices (default: 75% of RAM)
per_user = 3                  # leased VMs at once per paired computer (0: no limit; this
                              # computer's own user has none)
idle_s = 1800                 # a lease ends after this long without activity
max_s = 28800                 # and after this long at most
grace_s = 600                 # another computer's lease, after it stops answering
macos_slots = 2               # macOS VMs at once (Apple's licence allows two per Mac)

kept_per_user = 3             # kept VMs per paired computer without control (0: no limit)
kept_gb = 50                  # GiB of kept VMs, saved layers and disk exports per such computer
                              # (0: no limit)
exports_s = 86400             # disk exports are deleted this long after they're made (0: never)
keep_runs = 1000              # run history: the newest runs kept
keep_runs_days = 90           # and those younger than this

vm_display = "egl-headless"   # how headless VMs render: egl-headless (GL), or none without a GPU
daemon_runs = true            # runs started by wjtestd itself (default: on, unless shared)

host_screen = "admins"        # the Screen tab (Running): admins (control) | users (all paired) | off
host_terminal = "admins"      # the Terminal tab (Running): a shell here, for its own UI and computers with control | off
start_upload_mb = 2048        # the UI's Start: the largest file a browser may upload
start_uploads_total_mb = 10240  # and all the uploads waiting here together
updates = "admins"            # wjtest node update from a computer with control: admins | off
host_screen_vnc = "127.0.0.1:5900"   # where this computer's VNC server listens

status_users = true           # other computers' widgets see who tests here (false: only that
                              # something does)
licences_from_others = true   # a run here for a computer with control of this one (--on <node>/host)
                              # may use the licences accepted there (false: only those accepted here)
toolsets_from_others = true   # a computer with control of this one may bring its own toolsets to
                              # build an environment here (false: only this computer's toolsets)
```

**Settings › System › Limits** and **Lab › Policies** in the UI change the
limits and policies, as does `wjtest settings` (below); they apply at once. The name, ports and
addresses are read when wjtestd starts: restart it after changing them (`wjtest service
install` restarts the service). A paired computer can also have limits of its own, which
replace `per_user`, `kept_per_user` and `kept_gb` for it (the Lab, **Limits…** on
its row; `wjtest paired set <name> --vms N --kept N --kept-gb N`).

```sh
wjtest settings                       # every limit and policy, and whether it's the default
wjtest settings idle_s 45             # in the unit shown (minutes here)
wjtest settings per_user --reset      # back to the default
wjtest settings --node lab1           # a node this computer has control of
```

### [widget]

The desktop widget's settings (`wjtest widget`, and on physical machines `wjtest physical
widget`). Its right-click menu changes them, and they take effect at once.

```toml
[widget]
stacking = "top"              # top (always on top) | normal | below (under other windows)
corner = "top-right"          # top-right | top-left | bottom-right | bottom-left
pos = [1500, 40]              # where it was dragged to (instead of the corner)
screen = 0                    # which monitor
opacity = 0.9                 # of its background, 0.3 to 1
theme = "auto"                # auto (light or dark, as the desktop is) | light | dark
mode = "auto"                 # auto (one line when idle) | full | compact
lab = true                    # the other computers of the lab, under this one's
during_tests = "auto"         # while a test uses this desktop: hide | dot | show
                              # (auto: a dot kept out of screenshots on macOS and Windows,
                              # hidden on Linux, where nothing keeps a window out of them)
```

### [host]

What this computer is used for.

```toml
[host]
features = ["vms", "containers", "physical"]   # default: VMs and containers (physical: [engines])
builds = 2                    # image builds at once; the rest queue (default 2)
unused_tools_days = 30        # a tool layer no name refers to, unused this long, goes with
                              # `image gc` (0: never)
tray = "off"                  # don't start the tray by default (wjtest tray uninstall sets it;
                              # WJTEST_TRAY=off does the same for one wjtestd)
```

With `features = ["physical"]`, `doctor` doesn't ask for QEMU or Docker, and the UI's Machines
page shows its QEMU and Docker sections marked *off*. `[engines]` (below) says the same per
engine, and wins where both say something.

### [guests]

```toml
[guests]
password = "random"   # tester's password on this computer's VMs: "default" (tester), "own", "random"
```

Lab › Policies › **tester's password**; this computer's user only. "own" uses the
password in `guest-passwords.toml` (set it there, in Settings, or with `wjtest machine password
--computer own`). It applies from each machine's next setup; a machine's **Sign-in…** can choose
its own. See [Sign-in](machines.md#sign-in-testers-password).

### [engines]

Each engine on, for this computer only, or off: the **Enabled** and **Remote access** switches
beside the title of its page on Machines (QEMU, Apple Virt, Docker, Physical), and Settings ›
Access › Policies. Only the computer itself changes them: a computer with control of it sees
them, read-only.

```toml
[engines]
qemu = "on"         # this computer's user and the computers paired with it (the default)
docker = "local"    # this computer's user only: paired computers neither see nor start anything on it
physical = "off"    # nothing starts on it, from here or elsewhere (`--on host` included); the default
applevirt = "on"    # a Mac only
devices = "on"      # Android emulators on this computer and the phones joined to it
```

Devices (the Android devices switch on Physical) are on by default where an emulator runs at the
hardware's speed (Linux with KVM, Apple silicon) and off elsewhere. A device inside a VM is its
VM's engine's.

Physical starts off: a test on a real computer runs as its account, not in a sandbox. `wjtest
physical enable` and `wjtest physical add` turn it on for this computer's own user; its Remote
access switch shares it. `[host] features` naming `"physical"` turns it on too.

Off stops a machine starting, building or being leased on that engine, the CLI's `--local`
included; what's there can still be stopped and removed. `wjtest settings engines.docker local`
sets one from the CLI.

On a computer with a desktop, wjtestd sets the tray to start at login when it starts, and
starts it if someone is at the desktop, unless `tray = "off"`.

### [containers]

```toml
[containers]
offline = ["alpine-3.23-xfce"]   # targets whose containers start with no network
```

See [Network access](containers.md#network-access). A VM machine's is `network = "off"` in
its definition ([Network access](machines.md#network-access)).

### [report]

```toml
[report]
theme = "dark"                # this computer's reports: light (default), dark, auto
```

Settings › System in the UI sets it (**Reports**). A project's own `[report] theme` wins over it.

### [ui]

```toml
[ui]
session_days = 30             # a browser signed in with a code, unused this long, signs in again
```

### [agents]

What an AI agent working through wjtest may start on its own (Settings › System › Limits).

```toml
[agents]
max_vms = 3                   # leased VMs at once (0: none)
max_hours = 2                 # how long each may run
max_containers = 3            # containers at once (0: none)
allow = ["screen"]            # allowed always, for every agent (wjtest agent allow screen)
lab = "controller"            # agents of a computer with control of this one go by its allowances;
                              # "own": by this computer's
```

`allow` and `lab`: see [AI agents](agents.md#allowing-ahead-of-time) and [A whole lab](agents.md#a-whole-lab).

### [licenses]

Licences a toolset can't be installed without (defined in `recipes/licenses.toml`), accepted
here by a person: when something first needs one (a terminal asks), in the UI's Settings ›
Licences, or with `wjtest licenses accept <id>`; never by an AI agent. Until one is, the layers
of a toolset that needs it aren't built: the Android SDK's toolsets (android-sdk,
android-emulator) need Google's.

```toml
[licenses]
android-sdk = { version = "1", accepted = "2026-12-16" }   # wjtest licenses withdraw android-sdk removes it
```

`version` is the version of the licence's terms that was accepted. When a later wjtest raises it
(the terms changed), a warning says so until it's accepted again; builds go on. A plain date
(`android-sdk = "2026-12-16"`) is version "1". The table can be copied to another computer, to
accept the same licences there.

### [android-devices]

This computer's own Android device profiles, beside the `android-emulator` toolset's presets
(phone, small-phone, tablet and foldable: [Android versions and device profiles](mobile.md#android-versions-and-device-profiles)).
`wjtest android profiles set` and the Add an environment page write them.

```toml
[android-devices]
big-phone = { device = "pixel_9_pro_xl", memory = 6144, cpus = 6, storage = 16, width = 1440, height = 3120, density = 480 }
```

`device` is one of the emulator's device definitions; `memory` is in MB (2560 to 16384), `storage`
in GB (2 to 128), `cpus` 1 to 16 (the toolset's limits). `width`, `height` and `density` are the screen's pixels and
dpi, 0 or left out for the definition's own. `label` and `note` say what it is in the UI. A
profile of a built-in profile's name (but `phone`) is used in its place on this computer.

### [android-lab-devices]

The lab's Android device profiles, as this computer defines them: the same keys as
[`[android-devices]`](#android-devices). Used here when this computer has none of its own of the
name, and sent with each request for a device of one to another computer, which uses it there
unless it has one of its own (`wjtest android profiles set NAME ... --lab`).

```toml
[android-lab-devices]
big-tablet = { device = "pixel_tablet", memory = 6144, cpus = 6, storage = 16, width = 2560, height = 1600 }
```

### [placement]

Where plain machine names run (see [Where tests run](sharing.md#where-tests-run)).

```toml
[placement]
auto = true                   # place plain names automatically, as --auto does
order = ["mac1", "local"]     # the preferred order; `local` is this computer
```

## Environment variables

### Where things are

| Variable | Default | Meaning |
|---|---|---|
| `WJTEST_HOME` | `~/.local/share/wjtest` (Windows: `%LOCALAPPDATA%\wjtest`) | wjtest's data. |
| `WJTEST_CONFIG` | `~/.config/wjtest` (Windows: `%APPDATA%\wjtest`) | wjtest's configuration. |
| `WJTEST_UI_PORT` | `7310` | The UI's port. |
| `WJTEST_LISTEN` | | The network address, overriding `[node] listen`. |
| `WJTEST_TRANSPORT` | `unix` (Windows: `tcp`) | How this computer's CLI, tray and widget reach wjtestd, and wjtest reaches QEMU's control and screen: `unix`, sockets in `WJTEST_HOME`; `tcp`, 127.0.0.1 with the session token in `state/ui.json` (and VNC with a password). |

### Engines and tools

| Variable | Meaning |
|---|---|
| `WJTEST_ENGINE` | `docker` or `podman` (default: Docker when both are there). |
| `WJTEST_CONTAINER_PLATFORM` | Build container images for another platform, such as `linux/amd64`. |
| `WJTEST_VNC_VIEWER` | The VNC viewer `wjtest test --watch` opens. |
| `WJTEST_REPORT_THEME` | The reports' theme: `light`, `dark` or `auto`, over the project's and this computer's (see [Reports](reports.md#themes)). |
| `WJTEST_PDF` | The reports' PDF engine: `weasyprint`, `chromium` or a browser's path; `none` for no PDF (see [Reports](reports.md#the-pdf)). |

### VMs

| Variable | Meaning |
|---|---|
| `WJTEST_VM_DISPLAY` | `gtk`, `sdl`, `egl-headless`, `none`. |
| `WJTEST_VM_AUDIO` | `pipewire`, `pa`, `none`. |
| `WJTEST_VM_MEMORY`, `WJTEST_VM_CPUS` | Override the machine's sizes. |
| `WJTEST_VM_CPU` | QEMU's `-cpu` for a VM started now, in place of wjtest's (kept for its suspend and resume). Builds keep their own. |
| `WJTEST_SSH_PORT` | The host port a VM's SSH is forwarded to (for VMs started without the daemon). |
| `WJTEST_PROVISION_DISPLAY` | Show a build's VM in a window (`gtk`), to watch an install. |
| `WJTEST_PROVISION_MINUTES` | How long a build may take before it counts as failed. |
| `WJTEST_WIN_ISO` | Install Windows from this ISO instead of downloading it. |
| `WJTEST_IPSW` | Install macOS from this restore image instead of downloading it. |
| `WJTEST_ACCEL` | QEMU's accelerator, as given: `kvm`, `hvf`, `whpx` or `tcg` (emulation). Default: the one this computer has. |
| `WJTEST_VIRTIOFSD` | Where `virtiofsd` is, when it isn't on `PATH` or in `/usr/libexec`. |
| `WJTEST_VZ_WARM` | `0`: macOS leases always boot, without saved states ([Running a Mac as a test node](macos-node.md#saved-states)). |

### Tests

| Variable | Meaning |
|---|---|
| `WJTEST_ONLY` | Like `--only` on `test` and `check`. |
| `WJTEST_JOBS` | Parallel build jobs in containers (default: the CPU count). |
| `WJTEST_CONTAINER_NETWATCH` | `0`: `wjtest test` doesn't watch containers' networks. |
| `WJTEST_<NAME>` | A project's `host_env` value named `<NAME>`. |
| `WJTEST_PROGRESS_URL` | Inside a guest: where the agent's `report()` posts (empty: off). |

### AI agents

| Variable | Meaning |
|---|---|
| `WJTEST_AGENT` | Names the AI agent running wjtest (`WJTEST_AGENT=my-bot`), when its program doesn't say. `off`: a command of the user's own in an agent's terminal. See [AI agents](agents.md#what-this-doesnt-protect-against). |

### What wjtest sets for the project's code

| Where | Variables |
|---|---|
| A run's command | `WJTEST_RUN`, `WJTEST_TARGET`, `WJTEST_OUT`, `WJTEST_CACHE`, `CI=true` |
| A `[prepare]` script | `WJTEST_FAMILY`, `WJTEST_USER`, `WJTEST_HOME_DIR`; in containers `WJTEST_CONTAINER=1` |
| A `host` task | `WJTEST_GUEST`, `WJTEST_GUEST_OS`, `WJTEST_SRC`, `WJTEST_OUT`, `WJTEST` |
| Session hooks in containers | `WJTEST_CONTAINER=1` |
| Blueprint hooks | `BLUEPRINT_NAME`, `BLUEPRINT_VERSION`, `BLUEPRINT_HASH`, `GUEST_DESKTOP_NAME`, `GUEST_*` |
| Jobs the daemon runs | `WJTEST_JOB` (the job's id) |

## The data directory

```
~/.local/share/wjtest/
├── downloads/                     cloud images and ISOs machines were built from
├── images/<machine>/<version>/    base.qcow2, setup/, image.json; current -> the newest
├── layers/<machine>/<key>/        project, run and saved layers: disk.qcow2, layer.json
├── instances/<machine>/<name>/    VMs: their overlays, sockets, console logs
├── identity/                      this daemon's key and certificate, the guests' SSH key
├── physical/                      physical machines' key and pinned host keys
├── nodes/<name>/                  the nodes this computer uses: address, pinned certificate
├── cache/<machine>/<key>/         run build caches for VMs
├── src/                           git mirrors for --git runs
├── runs/<source>/                 results of runs that had no project or repository
├── registry/                      the Docker Hub mirror's data
└── state/                         the daemon: database, socket, logs, job and run logs
```

`layers/` and `instances/` must be on the same file system (checkpoints hard-link between
them). `wjtest storage` shows how much each part takes; Settings › System shows the same by
machine.

Container images live in Docker or Podman, named `wjtest-<target>` (with `:base` and
`:<project>-<hash>` tags).

## A project's directory

```
<project>/
├── wjtest.toml
└── .wjtest/                       ([project] output)
    ├── runs/<run>/<target>/       reports, screenshots, logs, records
    ├── build/<target>/            container build trees and compiler caches
    └── bundle/checks/             the last check bundle
```

See [Projects and wjtest.toml](projects.md).
