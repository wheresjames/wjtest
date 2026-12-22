# Projects and wjtest.toml

A project is a directory with a `wjtest.toml` at its root. It tells wjtest how to build,
install and check the application on each kind of target. wjtest looks for the file in the
current directory, then in each parent, so commands can be run from anywhere inside the
project.

Only the CLI reads this file. The daemon never sees it, and a shared node never gets the
project except what is copied into a leased VM, or into a work folder there for
`[check.android] command` on one of its devices.

Here is how the sections map onto a test's life:

```
  [targets]  which machines and containers
      │
      ▼
  [prepare]  once per machine: build dependencies ──► a project layer (cached)
      │
      ▼
  [deploy]   each lease: copy the source in, build, install
      │
      ▼
  [check]    start [check] app, run the checks ([checks] dir) ───► results, the report
      │                                                 ▲
  [network]  judge what the app reached ────────────────┘
  [report]   how the report looks

  [vars]     names for values the sections share
  [envs]     build environments by what's in them
  [tasks]    custom commands, any time         [runs]  saved runs: installers, packages, ...
```

A key wjtest doesn't read (a misspelling, say) is named once when the file is read, with the
key it most likely meant:

```
wjtest: wjtest.toml: [deploy.linux] comand (command?) isn't something wjtest reads (ignored)
```

## A complete example

```toml
[project]
name = "myapp"
exclude = ["/build*/", "/.venv/", "node_modules/"]

[targets]
vms = ["debian-13-xfce", "fedora-45-kde", "windows-11", "lab1/ubuntu-24.04-gnome"]

[checks]
dir = "tests/desktop"
fixtures = "tests/fixtures"

[vars]
app = "$HOME/.local/bin/myapp"
[vars.windows]
app = '"%LOCALAPPDATA%\Programs\myapp\myapp.exe"'

[prepare.linux]
script = "wjtest/prepare-linux.sh"
files = ["wjtest/test-config.toml"]
session_hooks = ["wjtest/session/media-player.sh"]
[prepare.linux.packages]
apt = ["cmake", "g++", "qt6-base-dev"]
dnf = ["cmake", "gcc-c++", "qt6-qtbase-devel"]
"alma-10" = ["cmake", "gcc-c++", "qt6-qtbase-devel", "epel-release"]

[prepare.windows]
script = "wjtest/prepare-windows.ps1"

[deploy]
files = [{from = "wjtest/test-config.toml", to = "~/.config/myapp/config.toml"}]

[deploy.linux]
command = "cd myapp-src && cmake -B build && cmake --build build && cmake --install build --prefix ~/.local"

[deploy.windows]
commands = ['C:\wjtest\build-myapp.ps1']
scripts = ["wjtest/build-myapp.ps1"]

[check.linux]
app = "{app}"
args = "--seconds {SECONDS}"
host_env = { SECONDS = "30" }

[check.windows]
app = "{app}"
require = 'if (-not (Test-Path "$env:LOCALAPPDATA\Programs\myapp\myapp.exe")) { exit 1 }'
require_message = "myapp isn't installed on {guest} (wjtest deploy {guest})"

[deploy.container]
command = "cmake -S /src -B /build/app && cmake --build /build/app && cmake --install /build/app --prefix $HOME/.local"

[check.container]
app = "{app}"

[tasks.unit]
command = "cd myapp-src/build && ctest --output-on-failure"
push_source = true

[tasks.renders]
host = "wjtest/compare-renders.sh"
```

The rest of this page goes through each section.

## [project]

| Key | Default | Meaning |
|---|---|---|
| `name` | the directory's name | The project's name: in run records, layer keys, image tags and the UI. |
| `exclude` | none | Paths left out when the source is copied into a VM or container, as rsync patterns. A pattern starting with `/` is anchored at the project's root; one ending in `/` matches directories. |
| `gitignore` | `false` | `true` also leaves out what git ignores (the project's `.gitignore` files, `.git/info/exclude`, the global excludes), as git reads them, when the source is copied into a VM for deploy and check. Files git tracks go in even when a pattern matches them. `exclude` still applies on top. Outside a git repository it does nothing, and says so. `wjtest run` and `wjtest term --copy` copy git's files whatever this says. |
| `output` | `.wjtest` | Where results and build trees go, relative to the project's root. |

The output directory is always left out of copies, regardless of `exclude`. Its layout:

```
.wjtest/
├── runs/<run>/               wjtest-report.pdf, .html, .json, wjtest-junit.xml (the report),
│   │                         summary.md (wjtest test)
│   └── <target>/             results.json, shots/, logs/ (checks.log, app.log), log.txt,
│                             run.json, network.json
├── build/<target>/           container build trees and compiler caches (wjtest test)
└── bundle/checks/            the last check bundle (the checks plus wjtest's agent)
```

Add `.wjtest/` to the project's `.gitignore`. wjtest keeps nothing of the project's anywhere else:
deleting the project deletes everything it produced.

## [targets]

The machines this project tests on: **by what they need**, so the file works on any computer, or by
a machine's name on this one. Any key works; the values are lists.

```toml
[targets]
vms = ["ubuntu-24.04+gnome+x11", "app@windows-11", "macos-26", "pi/this-raspberrypi"]

[[targets.vm]]                          # a table, for a name or several keys
blueprint = "fedora-45"
desktop = "kde"
name = "fedora-kde"
memory = "8G"
```

**What a target says:** a blueprint (`wjtest blueprint list`), then each other part after a `+`:

| Part | Example | Meaning |
|---|---|---|
| a desktop | `+gnome`, `+kde`, `+xfce` | the desktop it was built with. Left out: any |
| a session | `+x11`, `+wayland` | switched to when its VM starts (Linux) |
| an architecture | `+amd64`, `+arm64` | left out: any |
| `memory=`, `disk=` | `+memory=8G` | at least this much |
| `<env>@` in front | `app@windows-11` | an environment of `[envs]` on it, as below |
| `<computer>/` in front | `mac1/macos-26` | only on that computer |

Every part can be written out: `blueprint=ubuntu-24.04+desktop=gnome`. In a table the keys are the
same, with `env` and `name` (what reports and commands call it).

**Which machine:** one of this computer's built from that blueprint, with that desktop, else one of
another computer's (`macos-26` on a Mac this computer uses). Of several, the one with the project's
layer built already, then the newest image, then a free one. Machines installed by hand, or with
wjtest's tools added by hand, never fit: name them instead. When nothing fits, `wjtest targets`
says so and `wjtest targets --build` adds and builds a machine for it (20 to 60 minutes each).

```
  "fedora-45+kde"
        │
        ├─ a machine of this computer, built from fedora-45 with KDE?
        │     several: project layer built ► newest image ► free
        ├─ else one of another computer's
        └─ else: wjtest targets says none fits; wjtest targets --build adds one
```

**Groups:** `groups = ["cluster"]` names groups of [`[groups]`](#groupsname) whose tests
`wjtest test` runs after the other targets, and `networks = ["shop"]` networks of
[`[networks]`](#networksname).

**A name** means that machine: `vms = ["windows-11"]` is the machine called `windows-11` here,
and a blueprint when no machine has that name.

- `wjtest targets` shows each one's state: which machine fits (or none), built or not, and whether
  the project's layer on it is current.
- `wjtest test` lists them, numbered, and asks which to test: one, several (`1,3`, `2-4`) or `a`
  for all. `--all` takes every one without asking; outside a terminal (a script, CI, an AI agent)
  it asks for names or `--all` instead. It checks each in turn on a fresh lease: lease (on the project's layer, built
  when needed), deploy, check, release, after the `containers` (below). It writes one
  `summary.md` and one report for all of them. `wjtest test debian-13-xfce windows-11` does only
  the ones named, and `wjtest test --vms` only the machines; `--keep-failed` keeps a failed
  machine's lease for a look instead of releasing it.
- A target that never started is **skipped**, with the reason in the summary, apart from those
  that ran and failed: not added or not built here, no machine fits it, its computer not
  reachable (a node, or a physical machine that doesn't answer), or it needs the user's
  permission (an AI agent's). Skipped targets don't fail the run; when one needed the user's
  permission and none failed, `wjtest test` exits 77 (refused), an agent's sign to ask. A
  target that failed says why in the summary too.
- A name with a computer in front (`lab1/...`) runs on that computer. A plain name runs on
  this one, unless automatic placement is requested (`--auto`, see [Sharing and
  nodes](sharing.md#where-tests-run)).
- A physical machine is listed by its name.
- **`reuse = "more"`:** `lease`, `vm up` and `run` may use an environment's layer that has more than
  it asks for, when there's one and not its own (the run says what more). `check` and `test`
  never do: a test shows that what the project lists is enough.
- **`local = false`:** nothing of the project runs on this computer itself: `wjtest test` refuses
  its containers (and doesn't offer them), and `wjtest run` refuses `--on host` and container
  targets. VMs, this computer's included, still run. For a project whose checks must never run
  outside a VM by accident (Docker's containers share this computer's kernel and files).
- Entries with another prefix (`container:debian-13-xfce`) are containers, as if under `containers`.
- **Android devices** (`android-35@host`, `android-34:tablet@host`, `lab1/android-35@host`,
  `android-35@vm:debian-13-xfce`), under any key, are tried with the app `[deploy.android]` builds
  ([Android: \[deploy.android\]](#android-deployandroid)). `wjtest test` takes them after the
  machines; `wjtest targets` lists them in a section of their own.
- **`containers`** lists the containers `wjtest test` runs on: a target (`debian-13-xfce`), an
  alias, or an environment on a target (`qt-dev@debian-13-xfce`, below). They go first, side by
  side; `wjtest test --containers` runs only them. `wjtest targets` shows what each resolves to
  here, built or not.
- With no `[targets]` at all, `wjtest test` runs on the container targets built on this
  computer.

```toml
[targets]
vms = ["debian-13-xfce"]
containers = ["qt-dev@debian-13-xfce", "qt-dev@fedora-45-xfce"]
```

## [envs]: environments

A build environment by what's in it, so any computer builds the same one: toolsets
([the list](containers.md#toolsets)) and other packages, as a tools layer on a target's setup
image ([Layers and environments](containers.md#layers-and-environments)).

```toml
[envs.qt-dev]
toolsets = ["c", "cmake", "ninja", "qt6"]
packages = { apt = ["libsdl2-dev"], dnf = ["SDL2-devel"] }   # where no toolset covers it
```

- **`base`** builds it on another environment, a built-in one or one of `[envs]`: `base = "qt6"`
  with `toolsets = ["ccache"]` is a layer with ccache on the `qt6` environment's layer, which every
  project asking for `qt6` there shares ([Combining environments](containers.md#combining-environments)).
- `qt-dev@debian-13-xfce` names it on a target, in `[targets] containers`, `wjtest test`,
  `wjtest run --on` and `wjtest term --on`. Two projects with the same environment on the same
  target share its layer.
- On a Linux or Windows VM: `qt-dev@vm:debian-13` in `[targets] vms`, `wjtest lease`, `vm up`, `run --on` and
  `test` ([Environments on VMs](machines.md#environments-on-vms)).
- **An alias of the same name stands in for it** on this computer (a layer tweaked by hand,
  say: `wjtest alias set qt-dev image:…`). `wjtest targets` and the report say so; elsewhere it's
  built from wjtest.toml.
- A project may name a bare alias that no `[envs]` defines; it works where that alias is, and
  elsewhere fails saying it's an alias of another computer.

## [checks]

| Key | Meaning |
|---|---|
| `dir` | The checks: a directory with a `run.py` at its top. Required for `test` and `check`. |
| `fixtures` | Optional. A directory mounted read-only at `/fixtures` in containers. |

wjtest copies `dir` into a bundle and adds its guest agent next to the project's files, so `run.py`
can `from image import ...`, `from drivers.x11 import ...` and `from progress import
report`. If the directory contains a file with the same name as one of the agent's, it must
be identical. [Writing checks](checks.md) describes what `run.py` is given and what it must
write.

## [vars]: names for values used in several places

```toml
[vars]
app = "$HOME/.local/bin/myapp"
conf = ".config/myapp"
run = "{app} --config ~/{conf}/config.toml"     # a var can use the ones before it

[vars.windows]                                    # per OS: linux, windows, macos, container
app = '"%LOCALAPPDATA%\Programs\myapp\myapp.exe"'
```

`{name}` is replaced in `[deploy.<os>]` (`dest`, `command`, `commands`, `files`),
`[check.<os>]` (`app`, `args`, `env`, `require`, `require_message`, `command`) and task
commands. The OS's own `[vars.<os>]` win over `[vars]`. Built-in names are there too:
`{project}`, `{guest}` (VMs) or `{target}` (containers), and each `host_env` name. A name
wjtest doesn't know is left as it is, so `${HOME}` and PowerShell's `{ ... }` are safe.

## [prepare.\<os\>]: the project layer

What the project needs installed before it can be built and tested: compilers, libraries,
toolkits. wjtest installs it once into a **project layer** on each machine, and every fresh
lease starts on that layer. A project layer is a copy-on-write disk on top of the machine's
image, so it costs only what it adds.

`<os>` is `linux`, `windows` or `macos`. For containers there is also `[prepare.container]`
(see [Containers](containers.md#project-images)).

### Linux

```toml
[prepare.linux]
script = "wjtest/prepare-linux.sh"     # optional; runs as root after the packages
files = ["wjtest/test-config.toml"]    # optional; copied in for the script
session_hooks = ["wjtest/session/player.sh"]   # optional; run at each login of the session

[prepare.linux.packages]
apt = ["cmake", "qt6-base-dev"]        # by package family
dnf = ["cmake", "qt6-qtbase-devel"]
"alma-10" = ["cmake", "qt6-qtbase-devel"]   # by blueprint, where one differs from its family
```

- **Packages** are chosen by the machine's blueprint name if it's listed, else by its
  package family (`apt` or `dnf`). A machine whose family isn't listed is an error that
  names the family. They're installed with `apt-get install` or `dnf install`, as root, and
  wjtest then verifies that they are installed.
- **`toolsets`** (`toolsets = ["c", "cmake", "qt6"]`) are wjtest's [toolsets](containers.md#toolsets)
  instead of package names per family: they go in a tools layer of their own under the project
  layer, shared with any project or environment asking the same, and checked as an environment's
  are. On an environment (`env@machine` in `[targets]`), what it has already is left out. With
  nothing else in the section, that layer is the project's.
- **The script** runs after the packages, as root (`sudo sh <script>`), in a directory
  holding copies of the script and `files` at their paths in the project. It gets
  `WJTEST_FAMILY` (`apt` or `dnf`), `WJTEST_USER` (`tester`) and `WJTEST_HOME_DIR`
  (`/home/tester`). While it (or the packages' install) prints nothing for three minutes, the
  build says every two what the machine is busy with (`still working (5 min without output):
  cc1plus 380%`), there and in the UI, so a long quiet compile isn't taken for a hang.
- **Session hooks** are shell scripts run, in order, each time the test user's desktop session
  starts, with its environment (`DISPLAY`, `WAYLAND_DISPLAY`, the D-Bus address). Use them to
  start what the tests need running beside the app (a test media player, a helper
  service). wjtest installs each as `/etc/wjtest/session.d/<project>-<file name>`. Containers
  get `[prepare.linux]`'s hooks too (unless `[prepare.container]` names its own, or `[]`):
  there they run before the checks, with `WJTEST_CONTAINER=1` set. The application itself
  isn't a hook: that's `[check.<os>] app`.

### Windows

```toml
[prepare.windows]
script = "wjtest/prepare-windows.ps1"  # PowerShell, run as the test user (an administrator)
files = ["wjtest/vs-config.vsconfig"]
```

There are no packages on Windows: the script installs what's needed. It runs in a directory
holding the script and `files`. `session_hooks` are PowerShell scripts, installed as
`C:\wjtest\session.d\<project>-<file name>.ps1`, each run hidden when the test user logs in.

### macOS

```toml
[prepare.macos]
script = "wjtest/prepare-macos.sh"     # run as root, with wjtest's Python and Homebrew on PATH
files = []
```

No packages either. The script gets `WJTEST_USER=tester` and `WJTEST_HOME_DIR=/Users/tester`.

`session_hooks` are shell scripts, installed as `/Library/Application Support/wjtest/session.d/<project>-<file name>.sh`
and run in order, each to its end, in the test user's desktop session at every login (by the
LaunchAgent `com.wjtest.session`; their output in `~/Library/Logs/wjtest/session-hooks.log`). A
hook starts what has to keep running in the background, as on Linux. A lease's VM boots the
layer or resumes a saved state of a boot of it: either way, after that login.

`tcc` grants the privacy permissions macOS would otherwise ask the person at the screen for, so
a check never stops at a dialog nobody answers. It works on wjtest's macOS machines, where
System Integrity Protection is off, and never on a real Mac, where they're given once in
System Settings:

```toml
[prepare.macos]
script = "wjtest/prepare-macos.sh"
tcc = [
  {service = "AudioCapture", client = "ssh"},                      # what wjtest starts (below)
  {service = "Microphone", client = "~/.local/bin/player"},        # a program: by its path
  {service = "ScreenCapture", client = "com.example.MyApp"},       # an app: by its bundle id
]
```

**Which client:** macOS asks about the program *responsible* for what runs, and that's not always
the program itself:

| Started by | Answers to | `client` |
|---|---|---|
| wjtest over SSH: `[deploy.macos]`, `[check.macos] app`, the checks | SSH's programs | `"ssh"` |
| a session hook, or anything launchd starts (`open`, a LaunchAgent) | the program itself | its path, or its app's bundle id |

`service` is TCC's name with or without its `kTCCService` prefix: `Microphone`, `Camera`,
`ScreenCapture`, `Accessibility`, `AudioCapture`, `AppleEvents`, `ListenEvent`, `PostEvent`,
... `~/` in `client` is the test user's home; a path is granted by its real path (a link's
target), after the script has run, so the script can install the program first. The grants go
in the system's privacy database and the test user's (on macOS 27, in a data container of the
user's), as macOS asks each service of one or the other. Changing
`tcc` builds a new layer, as any change to the section does.

### When it's built

- `wjtest lease <machine>` and `wjtest vm up <machine>` from the project's directory build
  the layer first when it's missing. `wjtest prepare <machine>` builds it on its own, and
  `--force` builds it again.
- Its name (its **key**) is `<project>-<12 hex digits>`, a hash of the section, the files it
  names, the machine's package family and the layer below. Change any of them and the next
  lease builds a new layer beside the old one. VMs on the old one keep working.
- Two people (or two terminals) needing the same layer don't both build it: the second waits
  for the first and uses its result.

```
  the machine's image ──► + [prepare] ──► myapp-3f9c1a2b7d4e   (key: hash of what went in)
                          change [prepare] ──► myapp-81be09c4a5f2  built beside it;
                                                VMs on the old one keep working
```
- A build is all or nothing: a failed build is kept as `<key>.failed` for a look, and never
  used.
- On a machine on another computer, the layer is built there: in a leased instance, through
  the relay, then saved by that computer as the layer.
- `wjtest deploy` warns when the instance was made before `[prepare]` last changed. Lease a
  new one (or reset the default VM) to get the current layer.
- `--no-prepare` (on `lease` and `vm up`) starts on the machine's setup layer instead, and
  `--on LAYER` on any named layer.
- Physical machines have no layers: install what `[prepare]` lists on them by hand, once.

Project layers that nothing uses are removed by `wjtest image gc` (or **Remove
unused images** in the UI). Project layers on a machine's current image stay: they are the
cache.

## [deploy.\<os\>]

How `wjtest deploy <ref>` puts the application on a running machine. Every deploy first
copies the source in. When `[check.<os>] app` is set, the deploy ends by restarting the
application with a new log, so the checks always meet the build just deployed.

### Every OS: [deploy] files

```toml
[deploy]
files = [{from = "wjtest/test-config.toml", to = "~/.config/myapp/config.toml"}]

[deploy.linux]
files = [{from = "wjtest/linux-only.conf", to = "~/.config/myapp/linux.conf"}]
```

Files the machine needs, from the project: `[deploy] files` go to every machine and
container, then the OS's own `[deploy.<os>] files`. A `to` starting `~/` is in the test
user's home: on Windows that's `%USERPROFILE%`, with `/` turned into `\`. A machine gets a
file only where it's missing or empty (a change made there is kept); a container gets them all
on each run, before the build.

### Linux: [deploy.linux]

| Key | Meaning |
|---|---|
| `dest` | Where the source goes, relative to the test user's home. Default `<project>-src`. |
| `command` | Required. Run over SSH, from the home directory, after the source is copied: build and install. A non-zero exit fails the deploy. |
| `files` | This OS's own files, after `[deploy] files` (above). |
| `relogin_on_change` | A directory holding a GNOME Shell extension (`*.js`, `*.json`). When its files changed during the deploy and the session is GNOME on Wayland, the session is logged out and in again so the extension loads. On a physical machine wjtest says so instead. |

The source is copied with `rsync -a --delete`, so only what changed since the last deploy to
that instance moves, and files' times are kept (an incremental build stays incremental).

### Windows: [deploy.windows]

| Key | Meaning |
|---|---|
| `dest` | Where the source goes, relative to the test user's home. Default `<project>-src`. |
| `scripts` | Project scripts copied into `C:\wjtest\` (next to wjtest's own session scripts) on each deploy and check. |
| `commands` | Run in order (PowerShell) after the source is unpacked, from the user's home. Any failure stops the deploy. |
| `files` | As on Linux: `~/...`, or a Windows path. |

The source travels as a tarball and is unpacked into `dest`, replacing what was there.

The commands run as one script, `C:\wjtest\run\deploy.ps1`. When the machine has the `msvc`
toolset, the script starts in its developer environment (`vsdev`: `cl`, `link`, the Windows
SDK, `VCPKG_ROOT` when vcpkg is there), so a build script needs no `vcvarsall` of its own.

### macOS: [deploy.macos]

| Key | Meaning |
|---|---|
| `dest` | As on Linux. |
| `command` | Optional: a project with nothing to build can leave it out. |
| `files` | As on Linux. |

### Containers: [deploy.container]

How `wjtest test` builds the application in each container, before its desktop session
starts. [Containers](containers.md) explains the whole flow.

| Key | Meaning |
|---|---|
| `command` | Run in `/src` (the project, read-only). Build into `/build` (kept between runs, per target) and install under `$HOME/.local`. A failure is reported as "build failed". |
| `files` | As on Linux (`~/` is the session's home), after `[deploy] files`: copied in before the build. |

### Android: [deploy.android]

How the Android app is built and which APK is installed. The build runs once on this computer,
whichever devices it is tried on, in the project's folder, as a build by hand would: Gradle's
incremental build and its caches carry over from one run to the next.

```toml
[targets]
android = ["android-35@host", "android-34:tablet@host", "lab1/android-35@host"]

[deploy.android]
command = "./gradlew assembleDebug"
apk = "app/build/outputs/apk/debug/app-debug.apk"
```

| Key | Meaning |
|---|---|
| `command` | The build, run in the project's root. Optional: without it, the APK `apk` names is installed as it is. A non-zero exit fails the deploy. |
| `apk` | The APK to install: a path or a pattern from the project's root; of several matches, the newest. Default `**/build/outputs/apk/debug/*.apk`. |
| `environment` | What `command` runs in: a wjtest environment on the computer that builds (`wjtest hostenv`), by default `android` (Git, a JDK and the Android SDK; Gradle comes from the project's wrapper), or `none` for that computer's own tools (an Android Studio SDK, `ANDROID_HOME`). Written as `wjtest hostenv build` takes it: a name, then more toolsets. |
| `build` | Where `command` runs: `device` (the default), on the computer the device is on: a node's device gets the project sent to a work folder there, built there in that node's environment, and checked in the same folder (several devices on one node share one build); nothing is built here. `here`: on this computer, the APK sent to the node. |

`wjtest deploy <device>` builds it and installs it on a running device, then starts it:
`host/<serial>` for one on this computer (`host` alone: the only one), `<node>/host/<serial>` for
one on a node. A device in a VM is tried by `wjtest test` only.

## [check.\<os\>]

How `wjtest check <ref>` runs the checks. wjtest copies the check bundle in, runs `run.py`
in the desktop session with `--driver`, `--target` and `--out`, then copies the results back
(see [Writing checks](checks.md)).

| Key | Meaning |
|---|---|
| `app` | The application. wjtest starts it in the desktop session after a deploy (and restarts it on each one), makes sure it runs before the checks, and copies its output back to the run's `logs/app.log`. The checks get it as `WJTEST_APP`, and the agent's `app` module stops and starts it (see [Writing checks](checks.md#the-application)). |
| `args` | More arguments for `run.py`. `{guest}` and each `host_env` name are replaced first. On Linux and macOS the line is passed through the shell. On Windows each line of a multi-line value becomes one line of the command. |
| `host_env` | `{NAME = "default"}`: values for `args`, taken from this terminal's `WJTEST_<NAME>` or `<NAME>` when set, else the default. |
| `env` | Linux and macOS: variable assignments put in front of the command, as one string: `env = "QT_DEBUG_PLUGINS=1 MYAPP_TRACE=1"`. |
| `require` | A command run first (shell on Linux and macOS, PowerShell on Windows). If it fails, the check stops with `require_message`. Use it to catch "not deployed yet". |
| `require_message` | What to say when `require` fails. `{guest}` is replaced. |

Which driver the checks get:

| Session | Driver |
|---|---|
| Linux, X11 (any desktop) | `x11` |
| Linux, KDE Plasma on Wayland | `kwin` |
| Linux, GNOME on Wayland | `gnome` |
| Linux, labwc or another wlroots compositor (Raspberry Pi OS) | `labwc` (needs `grim`) |
| Windows | `win32` |
| macOS | `macos` |

Other Wayland compositors have no driver; on those, `check` stops and says so (deploy, tasks
and runs work). A machine without a desktop (`--desktop console`) can't run checks
either; `wjtest run` works on it.

On Linux the checks run in the test user's desktop session: wjtest's session script records
the session's environment (`DISPLAY`, `WAYLAND_DISPLAY`, the D-Bus address) at each login,
and the checks start with it. On Windows they run through a scheduled task in the logged-in
desktop session, with up to an hour to finish. On macOS they run in the logged-in user's
session.

`--only C1,C4` (or `WJTEST_ONLY=C1,C4`) passes `--only` through to `run.py`.

`--repeat N` (`wjtest check` and `wjtest test`) runs the checks N times on each target, each run
into `repeat-<i>/` of the target's folder, and makes one `results.json` of them: a check passes
only if it passed every time, and a flaky one says so ("flaky: passed 4 of 5 runs; failed in
run 3", with that run's details and evidence). With `--only`, to tell a flaky failure from a
real one without the whole suite: `wjtest check <ref> --only C12 --repeat 5`.

The checks' environment has:

| Variable | What |
|---|---|
| `WJTEST_APP` | `[check.<os>] app`, as wjtest starts it. |
| `WJTEST_APP_LOG` | The app's log (copied back to `logs/app.log`). |
| `WJTEST_DEPLOY` | The deploy's command (on Windows, the script running `commands`): for a check that rebuilds or reinstalls on purpose. |

### Containers: [check.container]

How `wjtest test` starts the application and runs the checks in each container's session.

| Key | Meaning |
|---|---|
| `app` | The application, started in the desktop session before the checks (its output goes to `logs/app.log`; `WJTEST_APP_LOG`). The agent's `app` module can stop and start it, as on a VM. |
| `args` | Arguments for `run.py`. `{target}`, `{project}` and `host_env` names are replaced. |
| `host_env` | As above. |
| `env` | Set inside the containers: a table (`{NAME = "value"}`) or, as above, one string of assignments. |

### Android: [check.android]

How the app is checked on a device. `wjtest check <device>` checks the APK the last deploy
built on a running device; `wjtest test` starts each device target for its check and stops it
after (`--keep-failed`: one that failed stays running).

```toml
[check.android]
app = "com.example.notes"                  # or com.example.notes/.MainActivity
wait = "15s"
command = "./gradlew connectedDebugAndroidTest"
reports = ["app/build/outputs/androidTest-results/connected/**/*.xml"]
```

| Key | Meaning |
|---|---|
| `app` | The app to start: its package, or `package/.Activity`. Default: what the APK installs, by its launcher activity. |
| `wait` | How long the app must keep running after it starts: seconds, or a duration (`"15s"`). Default 12 s. |
| `command` | Run after the checks below pass: the project's own tests against the device (instrumented tests), in the device's environment, with `ANDROID_SERIAL` naming it. The app the checks installed is uninstalled first: Gradle's connected tests install their own build, signed by another debug key where that build runs elsewhere, and Android refuses an update signed by another key. On a node, the project is sent there and the command runs in a work folder of the node's, as `wjtest run --on <node>/...` runs one. The tools' caches (Gradle's) are the project's: the build's here, the project's own on the node, kept for the next check. Not run on a device in a VM. |
| `reports` | The command's test reports (JUnit, as Gradle writes them), patterns from the project's root; those written during the check are read into the report's Tests section. A failed test fails the check. |
| `env` | Variables for `command`: a table (`{NAME = "value"}`), or one string of assignments. |

The checks are those of an APK on Start ([Building and trying an app](mobile.md#building-and-trying-an-app)):

| Check | What it checks |
|---|---|
| I1 copied in | the APK reached the device's computer (or VM) |
| I2 installed | `adb install` succeeded |
| I3 what it added | the package the APK installed |
| I4 launcher | the app's launcher activity, or `app` |
| I5 starts | started, still running after `wait` without a crash, and a screenshot that isn't one colour |

The check's folder has the results (`results.json`, `report.md`, `shots/screen.png`) and the
command's reports, on this computer for a device on a node too. Each device is a run of its own
on the Activity page.

`wjtest test --node <node>` runs `[targets]`' devices on that computer instead: `android-35@host`
becomes `<node>/android-35@host` (the list to pick from shows them there), and `--node local`
keeps them here. A device naming another computer, or in a VM, is refused.

### An existing test command instead

A project without a wjtest runner can check with the test command it already has. With
`command`, `wjtest check` runs that in the guest over SSH instead of a `run.py`, and needs no
`[checks] dir`:

```toml
[check.linux]
command = "cd ~/myapp-src && ctest --test-dir build --output-junit junit.xml"
reports = ["~/myapp-src/build/junit.xml"]     # JUnit, CTest or TAP, copied back and read
env = "CI=1"
```

`reports` are paths in the guest (patterns work on Linux). They're copied back to the run's
`reports/` and become [the report's](reports.md) Tests section. The check fails when the
command does or when a test does. `require`, `require_message`, `host_env` and `env` work as
above. This works on Linux machines, and on Windows with exact paths in `reports`.

## [report]

The look of [the report](reports.md#branding) and what's made: `title`, `logo` (a file in the
project), `accent` (a CSS colour), `footer`, `theme` (`light`, `dark`, `auto`: see
[Themes](reports.md#themes)), `pdf` (`auto`, `always`, `never`) and `junit` (`true` or `false`).

## [network]

The application's own network use, judged on every `wjtest check`:

```toml
[network]
processes = ["myapp"]          # its process names; what they start counts as theirs
expect = "none"                # or hosts and addresses they may reach: ["api.example.com", "*.example.org"]
system = ["*.mycorp.net"]      # more of the system's own (hosts or process names), folded away in reports
```

wjtest traces which process makes each connection and name lookup inside the guest (Linux
guests with `bpftrace`, and Windows guests; see [the Network tab](vms.md#the-network-tab)). After the checks,
`network.json` gets a `verdict` listing what these processes reached. With `expect`, anything
else fails the check, even when the checks themselves passed. Without `expect` it's only
reported. On a machine that isn't traced (macOS, or Linux without `bpftrace`), the verdict is
"unknown" and nothing fails. `wjtest test`'s summary shows it in the Network column.

Process names are matched in any case. On Linux they're the kernel's: at most 15 characters,
the start of the executable's name. On Windows they're the program's name without `.exe`.

`system` adds to wjtest's list of the system's own traffic (time, updates, certificate checks,
telemetry), which reports and the Network tab show apart from the rest: glob patterns, matched
against names and process names alike.

## [tasks.\<name\>]

Custom commands, run against a running instance with `wjtest task <name> <ref> [args...]`.
Each task is recorded as a run, so its output shows on the UI's Activity page.

`wjtest task --lease <name> <target>` (or `lease = true` in the task) needs no running
instance. The target is what `wjtest test` takes: a `[targets]` name of the project's (such as
`windows11`), `env@machine`, a machine of this computer's, or `node/machine`. It leases a fresh
instance on the target's environment layer (if it has one) and the project's layer, deploys to
it when the project has a `[deploy.<os>]` for it, runs the task and releases the lease.
That is also what an AI agent can do without the user's permission (`wjtest vm up` asks).

```toml
[tasks.unit]                  # in the machine, over SSH
command = "cd myapp-src/build && ctest --output-on-failure"
push_source = true            # copy the source in first (as deploy does)
guest_os = "linux"            # refuse other machines

[tasks.renders]               # here, against the machine
host = "wjtest/compare-renders.sh"
```

| Key | Meaning |
|---|---|
| `command` | Run in the machine over SSH, with a terminal (so it can be interactive). |
| `host` | A script in the project, run on this computer from the project's root, with the task's extra arguments. It gets `WJTEST_GUEST` (the ref), `WJTEST_GUEST_OS`, `WJTEST_SRC` (the project's root), `WJTEST_OUT` (a directory for its results, under `.wjtest/runs/`) and `WJTEST` (a command line that runs wjtest, for calling `$WJTEST ssh "$WJTEST_GUEST" ...`). |
| `push_source` | Copy the source into the machine first. |
| `guest_os` | `linux`, `windows` or `macos`: refuse other machines. |
| `lease` | Always on a fresh lease, as `--lease`. |
| `deploy` | With a lease: `false` leaves out the deploy before the task (a task that builds for itself). |

A task has either `command` or `host`.

## [runs.\<name\>]

Saved [runs](runs.md#recipes) that belong to the project. They take the same keys as a recipe
file, and a recipe of the same name in `~/.config/wjtest/runs.d/` wins.

Use them for any other output of the project: an installer, a package, a disk image,
screenshots, a video. Each names where it runs, its command (one, or one per system), and the
files it keeps:

```toml
[runs.windows-installer]
description = "The Windows setup program"
on = ["installer-windows@msvc-cmake@vm:windows-11"]
artifacts = ["dist/*setup.exe*"]
timeout = "50m"

[runs.windows-installer.on_os.windows]
command = 'python tools\windows\build.py'

[runs.linux-deb]
on = ["deb@vm:debian-13-xfce"]
command = "dpkg-buildpackage -b -us -uc && mv ../*.deb dist/"
artifacts = ["dist/*.deb"]
```

`wjtest run windows-installer` runs one from the project's folder. On the Start page, the
**Plan** step lists them after the project's own test; one ticked adds its steps to the run,
its artifacts and time limit, and Machines suggests the machines it names (see
[Suggest](suggest.md)).

A named run can also be a [sequence](runs.md#sequences) of the others: `[[runs.release.sequence]]`
tables, each `run = "<name>"` or a run in full.

A named run takes the project's settings from the rest of the file (`[targets]` as its machines
when it names none, `[project] exclude`, packages and toolsets), but not the project's own test:
its steps, `[check.*]`, `try` and `[checks]` are left out.

## [groups.\<name\>]

Several instances of the application on one network, for testing a distributed application, and
the test they are for:

```toml
[groups.cluster]
on = "debian-13-xfce"
count = 3
command = "exec ./myapp --join $WJTEST_PEERS"
port = 7000

[groups.cluster.test]
steps = "exec 1 ./myapp status; kill 2; until 10s exec 1 ./myapp has-leader"
```

`wjtest group test cluster` runs it. Every key, the steps and groups over several computers are in
[Groups](groups.md).

## [networks.\<name\>]

Groups that share a network, and a test across them.

```toml
[networks.shop]
members = ["db", "app"]                # started in this order, each when the one before is ready

[networks.shop.test]
steps = "kill db; until 10s exec app1 myapp status --db down; start db"
```

`wjtest network test shop` runs it. See [Networks](networks.md). `[targets] networks = ["shop"]` has
`wjtest test` run it with the project's other targets.

## Environment overrides

| Variable | Effect |
|---|---|
| `WJTEST_ONLY` | Like `--only` on `test` and `check`. |
| `WJTEST_JOBS` | Parallel build jobs inside containers (passed into the session). Default: the number of CPUs. |
| `WJTEST_<NAME>` | Overrides a `host_env` value named `<NAME>`. |
