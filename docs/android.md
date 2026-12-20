# Android workflows

How to test an Android app with wjtest's emulator devices, from the command line and the web
UI, in the situations that come up most: an APK to look at, an everyday build-and-install loop,
an existing build script, a device on another computer, the project's own checks, a
repeatable check, several Android versions, and a scripted test. [Android](mobile.md) is the reference for each command and
setting used here.

## Before the first device

**Google's licence.** The SDK, the emulator and its system images are under Google's Android
SDK licence. The first command that needs them asks to accept it on this computer; or, ahead of
time:

```sh
wjtest licenses accept android-sdk
```

A run or device started from this computer on a node uses this computer's acceptance
([Google's licence](mobile.md#googles-licence)).

**Where a device runs.** One of three places:

| | Its name | Suits | Needs |
|---|---|---|---|
| This computer | `android-35@host` | everyday work: a device boots from its snapshot in about 3 seconds, at the hardware's speed | Linux on x86-64 with KVM, or macOS on Apple silicon; Devices on (on by default there; Machines › Physical, the Android devices switch, or `wjtest settings engines.devices on`) |
| A node | `lab1/android-35@host` | a computer with more memory, or one that's always on, used from this one | the same, on that computer; its Devices shared with this one |
| A VM | `android-35@vm:debian-13-xfce` | a device in a fresh Linux of its own, discarded after | a Linux machine, nested KVM, 8 GB of memory for the VM |

**The environment.** A device on a computer runs from the `android-emulator` environment there:
the SDK, the emulator and an Android version's system image, about 9 GB, built in about
5 minutes. The first lease builds it, or install it ahead of time:

```sh
wjtest hostenv build android-emulator                          # Android 15, the default
wjtest hostenv build android-emulator+android-emulator=34      # Android 14 beside it
```

In the web UI: Machines › Physical › **Add environment** › Android devices.

**Memory.** A phone needs about 3 GB free of the memory wjtest may use; a tablet or a foldable
about 4.5 GB. A device that doesn't fit is refused, saying how much is in use. The memory bar at
the top of each Machines page shows what's taken.

## An APK to look at

A build from CI, or an APK someone sent, installed and started on a new device:

```sh
wjtest android open notes-1.4-debug.apk --on android-35@host
wjtest android open https://example.com/builds/notes-debug.apk --on android-35@host
```

The device stays running, held by the user: its screen is on Running (**View**), with touch,
keys, its log, its apps and the emulator's controls (location, network, battery, dark theme).
`wjtest android list` shows it; `wjtest android down host/emulator-5600` ends it.

In the web UI the same is Start › drop the `.apk` › **Install and open**.

To check it without looking, add `--check`. A device is started for it and stopped after,
and the APK goes through five checks: copied, installed, its package found, its activity
started, and still running after the wait, without a crash, with a screenshot that isn't one
colour. The exit status is 1 when one fails:

```sh
wjtest android open notes-1.4-debug.apk --on android-35@host --check
```

## Everyday: build with the project's tools, install on a device

The project builds the way it always has (Android Studio, `./gradlew`), and wjtest provides
the device. A device leased once is used for many builds:

```sh
wjtest android lease android-35@host                 # prints host/emulator-5600
./gradlew assembleDebug
wjtest android install host/emulator-5600 app/build/outputs/apk/debug/app-debug.apk
wjtest android start host/emulator-5600 com.example.notes
```

After the next change, `assembleDebug` and `install` again: the app is replaced, and its data
kept. Then the screen, from a terminal or the UI:

```sh
wjtest android shot host/emulator-5600 -o screen.png
wjtest android log host/emulator-5600 com.example.notes
```

A device leased this way is read-only from a clean snapshot: when it ends, everything done on it
is gone, and the next one starts clean. For one that keeps its apps and settings, see
[A device that keeps its state](#a-device-that-keeps-its-state).

## An existing build script

Many projects already have a script that builds and installs with `adb`:
`./scripts/build.sh install emulator-5554`, `./gradlew installDebug`, a Makefile target. wjtest's
devices don't show in the computer's own `adb devices`. wjtest runs its own adb server, on a
port of its own, and its devices on ports the usual adb doesn't scan, so they never meet an SDK
or an emulator already on the computer. Inside the `android-emulator` environment they do show:
there `ANDROID_HOME`, `ANDROID_SDK_ROOT`, the JDK, `adb` and `ANDROID_ADB_SERVER_PORT` are all
wjtest's. So the script runs unchanged, in the environment:

```sh
wjtest android lease android-35@host                       # host/emulator-5600
wjtest hostenv run android-emulator -- adb devices         # emulator-5600   device
wjtest hostenv run android-emulator -- ./scripts/build.sh install emulator-5600
```

The script runs in the current folder, as the user. Gradle builds with the environment's JDK and
SDK, and downloads what the project asks for (its Gradle version, its dependencies) the first
time. Things to know:

- **The serial** inside the environment is the device's own, `emulator-5600`, as the lease
  printed it after `host/`. adb takes it from `-s` or from `ANDROID_SERIAL`.
- **Only the environment's programs are on `PATH`**, with a few basic utilities (`sh`,
  `basename`, `uname`, ...). A script that calls `git`, `curl` or `wget` finds them missing. The
  user's variables that would point a build elsewhere (`JAVA_HOME`, `ANDROID_HOME`, ...) are left
  out too ([what a command in it gets](containers.md#on-this-computer-wjtest-hostenv)).
- **A variable the script needs** is passed as usual: `APP_ID=com.example.notes wjtest hostenv
  run android-emulator -- ./scripts/build.sh ...`.
- **A shell in the environment** (`wjtest term --on android-emulator@host`) is the same, for a
  few commands by hand.

## A device on another computer

A node with more memory, or a test computer that's always on, from this computer's terminal.
The lease, the build and the install all happen there; only the source goes over, and the
output comes back:

```sh
cd ~/code/notes
ref=$(wjtest lease lab1/android-35@host)         # prints lab1/host/emulator-5600

wjtest run --on lab1/android-emulator@host --exclude 'keys/' \
  --env APP_ID=com.example.notes \
  -- ./scripts/build.sh install emulator-5600

wjtest shot $ref -o screen.png                   # its screen, from here
wjtest release $ref                              # the device ended
```

- **`wjtest run --on lab1/android-emulator@host`** sends the project (git's files that aren't
  ignored, uncommitted changes included) to the node, unpacks it in a work folder there, runs the
  command in the node's `android-emulator` environment, and streams its output back. The run is
  recorded on both computers, and the work folder removed after. Build caches (Gradle's
  downloads) stay on the node for the next run.
- **`--exclude`** leaves out what shouldn't travel. Release signing keys kept in the repository
  are the usual case: a debug build doesn't need them.
- **The serial** inside the run is the node's own (`emulator-5600`): the run uses the node's adb
  server, where the device is.
- **The device from here** takes wjtest's screen commands by its ref: `wjtest shot`, `click`,
  `type`, `key`, `windows`, `wait`, and `wjtest ssh $ref -- <command>` for `adb shell`
  ([wjtest's screen commands on a device](mobile.md#wjtests-screen-commands-on-a-device-on-a-computer)).
  `wjtest android` takes them the same way: `wjtest android shot lab1/host/emulator-5600`,
  `install`, `start`, `stop`, `elements`, `find`, `log`, and `adb <ref> -- shell ...`; `wjtest
  android list --node lab1` lists the node's devices and phones (`seen`, `add`, `set`, `remove`
  and `kept` take `--node` too). In the web UI, Running lists the node's devices beside this
  computer's, with their screens.
- **Without a script,** an APK on the project's disk is installed by a run too:
  `wjtest run --on lab1/android-emulator@host -- adb -s emulator-5600 install -r app-debug.apk`.

## The project's own checks: wjtest.toml

A project that wjtest tests already (`wjtest test`) adds its Android app to the same file: the
build, the APK, how it's checked, and the devices it's checked on:

```toml
# ~/code/notes/wjtest.toml
[targets]
android = ["android-35@host", "android-34:tablet@host", "lab1/android-35@host"]

[deploy.android]
command = "./gradlew assembleDebug"
apk = "app/build/outputs/apk/debug/app-debug.apk"

[check.android]
wait = "15s"
command = "./gradlew connectedDebugAndroidTest"
reports = ["app/build/outputs/androidTest-results/connected/**/*.xml"]
```

```sh
wjtest targets                     # the devices, with whether their version is installed
wjtest test --all                  # built once; each device started, checked, stopped
wjtest test lab1/android-35@host   # one of them
```

The build runs where the device is, in wjtest's `android` environment there
(`environment = "none"`: that computer's own SDK). For this computer's devices that's here; for
a node's device the project goes to the node, is built there once for all of that node's
devices, and the tests run in the same folder; only the results come back, and nothing is built
or installed here (`build = "here"` builds here and sends the APK instead). Each device gets the
five checks of `android open --check`; when they pass, `command` runs against it with
`ANDROID_SERIAL` set: the project's instrumented tests, their JUnit reports read into the
report. One `summary.md` and one report cover
the devices, with any containers and machines the project also lists.

On a device that's already running, the same in two steps:

```sh
wjtest android lease android-35@host        # host/emulator-5600
wjtest deploy host/emulator-5600            # built, installed, started
wjtest check host/emulator-5600             # the checks, then the instrumented tests
```

[Projects: \[deploy.android\]](projects.md#android-deployandroid) lists every key.

To work on the project on the node itself, its folder can go along with a shell there; `wjtest
test` in it then runs on that computer, and its reports land in the folder here:

```sh
cd ~/code/notes
wjtest term --on lab1 --map                 # this folder, mapped on lab1 (sshfs there)
wjtest term --on lab1 --copy                # a copy instead, removed when the shell ends
```

## A repeatable build and check

For a check that runs the same way each time (before a release, on a schedule, from CI), a
recipe says how to build, which artifact is the app, and the device to try it on. The run builds
it, installs it on a fresh device, starts it, checks it and keeps a report:

```toml
# ~/.config/wjtest/runs.d/notes-android.toml
description = "notes: debug build, tried on Android 15"
source = "~/code/notes"
on = ["docker:debian-13-xfce"]
toolsets = ["git", "android-sdk"]
exclude = ["keys/"]

[[steps]]
name = "build"
os = "linux"
artifacts = ["app/build/outputs/apk/debug/*.apk"]
run = "./gradlew --no-daemon assembleDebug"

[install]
android = "*-debug.apk"

[try]
wait = "15s"                 # how long it must keep running

[stages]
try = ["android-35@host"]
```

```sh
wjtest run notes-android
wjtest run notes-android --try-on lab1/android-35@host       # tried on a node's device instead
wjtest run notes-android --keep                              # the device left running after, for a look
```

The build runs in a container with the Android SDK; the try is the same five checks as
`android open --check`, in the run's report with the screenshot. With `--keep`, the run's page
has **Rebuild & reinstall**: the source as it is now built again, the app installed over the one
on the same device, and started. On the Start page, a folder with a Gradle Android project gets
such a recipe suggested by its Plan, to save with **Save recipe**.

## Several Android versions and screen sizes

Each version is an environment of its own (about 9 GB). A profile is the hardware a device
emulates: `phone` (the default), `small-phone`, `tablet`, `foldable`, or one of the computer's
own.

```sh
wjtest android lease android-34:tablet@host                  # Android 14 on a tablet
wjtest android profiles set big-phone --device pixel_9_pro_xl --memory 6144 --cpus 6 --storage 16
```

A profile's device is made the first time it starts on a version (about a minute), then boots
from its snapshot in seconds. A quick pass over several, each on a device of its own, stopped
after:

```sh
for d in android-33 android-35 android-36 android-35:tablet android-35:foldable; do
  wjtest android open app-debug.apk --on "$d@host" --check || echo "failed on $d"
done
```

A recipe tries on several at once: `[stages] try = ["android-33@host", "android-35:tablet@host"]`.

## A device that keeps its state

A device for manual testing that should still have the app signed in, its test data and its
settings tomorrow:

```sh
wjtest android lease android-35@host --kept notes-qa         # made the first time; started as it was left
wjtest android down host/emulator-5600                       # stopped: what it did is saved
wjtest android kept                                          # the kept devices, running or not
wjtest android kept forget notes-qa                          # removed, with its state
```

It has its own copy of the clean device and runs writable. In the web UI: Physical › the
environment's **Start** › **Keep it**, and a stopped kept device has **Start** under its
environment.

## A real phone

A test phone plugged into the lab's Linux box, used by every check like the emulators:

1. On the phone: Developer options on (tap *Build number* seven times), *USB debugging* on, no
   PIN. Plug it into `lab1`.
2. On `lab1`'s Physical page (picked in the sidebar): **Add device** › pick it › tap *Allow* on
   the phone › name it `pixel`. Or there, on the command line: `wjtest android add pixel <serial>`
   (`wjtest android seen` lists the serials).
3. In `wjtest.toml`:

```toml
[targets]
devices = ["android-35@host", "lab1/android@host/pixel"]
```

`wjtest test` checks the app on both. On the phone, a check holds it (another run waits), keeps
its screen on, and afterwards uninstalls what it installed. `wjtest check lab1/host/pixel` checks
it alone; its card on Physical shows whether it's ready, unplugged or locked.

## A scripted UI test

wjtest reads what's on a device's screen (its UI tree, through uiautomator) and acts on it, so a
smoke test can be a shell script with no test framework in the app:

```sh
#!/bin/sh -e
ref=$(wjtest android lease android-35@host)
trap 'wjtest android down "$ref"' EXIT

wjtest android install "$ref" app/build/outputs/apk/debug/app-debug.apk
wjtest android start "$ref" com.example.notes
wjtest android find "$ref" "New note" --tap                  # by its text, description or id
wjtest android text "$ref" "Buy milk"
wjtest android key "$ref" back
wjtest android find "$ref" "Buy milk"                        # fails (exit 1) when it isn't there
wjtest android shot "$ref" -o after.png
```

`find` and `elements` read the screen in about 3 seconds; a tap takes about a tenth of a second.
With `--json`, `elements` gives each element's name, id, class, states and its rectangle in the
device's pixels.

An AI agent uses the same commands, or wjtest's MCP tools (`wjtest_lease android-35@host`,
`wjtest_shot`, `wjtest_click`, ...), within the limits set for it ([AI agents](agents.md)).

## In a VM

A device in a fresh VM is for testing inside a Linux of its own: nothing of it stays on the
computer, and it's released when done.

```sh
ref=$(wjtest android lease android-35@vm:debian-13-xfce)     # prints the VM's ref
wjtest android install $ref app-debug.apk
wjtest android shot $ref -o screen.png
wjtest release $ref
```

The VM gets at least 8 GB of memory, and the emulator inside it needs KVM inside the VM (nested
virtualisation). It boots in a few seconds from its snapshot, a little slower than on the
computer itself. With a desktop, the emulator's window is on the VM's screen.

## When something's in the way

| What it says | What to do |
|---|---|
| Devices are turned off on this computer | turn them on: Machines › Physical, the Android devices switch, or `wjtest settings engines.devices on` |
| the device isn't in `adb devices` | it is in wjtest's adb server, not the computer's: run the command in the environment (`wjtest hostenv run android-emulator -- adb devices`) |
| a device waits for memory | it starts when a device or a VM ends; stop one, or give wjtest more (Settings › System, Memory for machines) |
| Google's licence isn't accepted | `wjtest licenses accept android-sdk`, or Settings › Licences |
| a script's tool isn't found (`git`, `curl`, `wget`) | only the environment's programs are on `PATH` there; give the script what it needs, or run that part outside the environment |
| the first build takes minutes | Gradle downloads itself and the project's dependencies once; the next build reuses them |
| a release APK doesn't install | it has to be signed first; a debug build is signed with the SDK's debug key |

## See also

- [Android](mobile.md): the reference for devices, versions and profiles, the device page, and
  every `wjtest android` command.
- [Runs](runs.md): `wjtest run`, its targets on nodes, and recipes.
- [Containers › On this computer](containers.md#on-this-computer-wjtest-hostenv): the
  environments a computer has for wjtest, and what a command in one gets.
- [Sharing and nodes](sharing.md): using another computer's machines and devices.
