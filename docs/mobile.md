# Android

wjtest runs Android devices on the Android emulator, inside a fresh VM of a Linux machine. The
emulator uses the VM's KVM, which works because the VM runs with the host's own CPU (nested
virtualisation), so the device runs at close to its normal speed. An app built in a run is
installed on a device, started and photographed. A device can also be driven from a terminal or
by an AI agent: its screen, taps, typing, keys, and the elements on its screen.

[Android workflows](android.md) walks through the common ways of using them, one situation at a
time; this page is the reference.

```sh
wjtest run example:fossify-calculator                   # build the APK in Debian, try it on Android 15
wjtest android lease android-35@vm:debian-13-xfce       # a device to use: prints the VM's ref
```

## Google's licence

The Android SDK, its emulator and its system images are under Google's
[Android SDK licence](https://developer.android.com/studio/terms). wjtest installs them only after
a person has accepted it on this computer, once:

- In a terminal, the first run, lease or environment that needs it shows the licence's link and
  asks `Accept it on this computer? [y/N]`. A run asks before any of its targets start.
- In the UI, Settings › Licences accepts it; a run or start that stopped for it shows **Review
  licence…** with its error.
- Ahead of time, for a test machine being set up (no one there to answer later):

```sh
wjtest licenses                       # the licences, and whether each is accepted here
wjtest licenses accept android-sdk    # a person's to do: an AI agent is refused
wjtest licenses withdraw android-sdk  # nothing new is built with it; what's built stays
```

Copying the `[licenses]` table of `config.toml` to another computer does the same
([configuration](configuration.md#licenses)).

Where nobody can answer (no terminal, `--json`, an AI agent, the daemon's own jobs), a build
that needs it stops and says how to accept it. A layer built already keeps working after a
withdraw.

The computer that asks for a build is the one whose acceptance counts: a node building an
environment for another computer doesn't ask its own user. That includes a run on a node's own
computer (`--on <node>/android@host`): the computer that starts it checks its own acceptance
(and asks, in a terminal) before the run starts, and sends it with the run. The node uses it
for that run only, without writing it to its own settings, and records it with the environment
it builds ("accepted on <computer>, <date>"). A node whose own user should be the only one to
accept turns `[node] licences_from_others` off (Lab › Policies); its runs for
other computers then need its own acceptance. A run from another computer never asks on the
node.

When Google's terms change, wjtest's next version raises the licence's version. Whoever accepted
an earlier one gets a warning, with the link, until they accept it again; nothing they build
stops.

## What's installed

| Toolset | What | Size |
|---|---|---|
| `android-sdk` | command-line tools 24.0 (sdkmanager, avdmanager), platform-tools (adb), Android 16's platform (API 36) and build-tools, in `/opt/android-sdk`; with the `java` toolset | about 1 GB |
| `android-emulator` | the emulator, an x86_64 Google APIs image of an Android version (API 35 by default, `android-emulator=34` for another), a Pixel 6 device `wjtest-<API>` and its snapshot | about 9 GB |

Two built-in environments use them:

- `android` (git, java, android-sdk) builds apps, in a container or a VM. Gradle downloads the
  platform a project compiles against when the SDK doesn't have it yet.
- `android-emulator` (android-sdk, android-emulator) runs devices. It is built only on a Linux VM
  with KVM, not in a container, because the emulator needs `/dev/kvm`. Building it boots the device
  once and saves a snapshot after the first boot: animations off, the screen kept on.

## Devices as targets

`android-35@vm:<machine>` is an Android 15 device on a fresh VM of a Linux machine, for example
`android-35@vm:debian-13-xfce`. The VM runs on the machine's layer of the version's environment
(`android-emulator`, or `android-emulator+android-emulator=34` for `android-34`; built first if
it's missing) and gets at least 8 GB of memory, because the emulator alone uses about
3.5 GB. The device boots read-only from its snapshot in a few seconds. When the VM has a desktop,
the emulator's window is on it (watch it on Running); otherwise it runs headless. Everything a
device does is lost when its VM is discarded.

`android-35@host` is a device on this computer itself, headless (see below).

A device is for trying apps: `--on android-35@...` is refused, as nothing builds on it.

## Android versions and device profiles

A device's name says its Android version and, after a colon, its profile: the hardware it
emulates. `android-35` is Android 15 on the default profile, a phone; `android-34:tablet@host` is
Android 14 on a tablet.

| Version | API level | |
|---|---|---|
| Android 16 | `android-36` | |
| Android 15 | `android-35` | the default |
| Android 14 | `android-34` | |
| Android 13 | `android-33` | |

The versions are the `android-emulator` toolset's own (`versions` in
[`recipes/toolsets.toml`](../src/wjtest/recipes/toolsets.toml), its `version` the default), and
so are the profiles below: its device definition's presets, with their limits
(`[android-emulator.device]`, see [Devices](containers.md#devices)). Each
is an environment of its own, about 9 GB: the `android-emulator` environment, with the
emulator's version for another than the default (`android-emulator+android-emulator=34`). On a
computer the Add an environment page (below) installs one, or `wjtest hostenv build
android-emulator+android-emulator=34`. In a VM, `android-34@vm:debian-13-xfce` builds the
machine's layer of that environment first, as `android-35@vm:...` does its own.

| Profile | Device definition | Memory | CPUs | Storage | Screen |
|---|---|---|---|---|---|
| `phone` | Pixel 6 (`pixel_6`) | 2.5 GB | 4 | 10 GB | 1080 × 2400 |
| `small-phone` | `small_phone` | 2.5 GB | 2 | 6 GB | 720 × 1280 |
| `tablet` | Pixel Tablet (`pixel_tablet`) | 4 GB | 4 | 10 GB | 2560 × 1600 |
| `foldable` | Pixel 9 Pro Fold (`pixel_9_pro_fold`) | 4 GB | 4 | 10 GB | 2076 × 2152 |

`phone` is the environment's own device, made when it's built. Another profile's device is made
the first time it starts on a version, by the same make script: its AVD from the emulator's
device definition with the profile's hardware, a first boot, its snapshot (about a minute; under the environment, removed
with it). From then on it boots from its snapshot in seconds, as the phone does. A profile whose
hardware changes is made again at its next start, once no device runs from it as it was.

A device on a computer needs its profile's memory and about 512 MB for the emulator free (3 GB
for a phone, 4.5 GB for a tablet). The emulator gives a device at least what its screen needs:
2.5 GB for a phone's, 4 GB for a tablet's or a foldable's, whatever its profile says.

Profiles come at three levels, and the nearest of a name is used:

- **This computer's** ([`[android-devices]`](configuration.md#android-devices)): what depends on
  its hardware, such as a large tablet only a big machine runs. Used only here.
- **The lab's** ([`[android-lab-devices]`](configuration.md#android-lab-devices)): defined once,
  on the computer that asks, and sent with each request to another computer of the lab
  (`android-35:big-tablet@lab1/host`, a run there, Add an environment there). The other
  computer checks it against the toolset's limits and keeps the last it was sent.
- **Built in:** the toolset's presets, above.

A lab or computer profile of a built-in profile's name is used in its place; `phone`, the
environment's own device, is the built-in one only. The `android-emulator` toolset's page
(Library › Toolsets) lists them with their levels, and someone with control adds, changes and
removes them there.

```sh
wjtest android profiles                                  # every profile, at its nearest level
wjtest android profiles set big-phone --device pixel_9_pro_xl --memory 6144 --cpus 6 --storage 16
wjtest android profiles set big-phone --screen 1440x3120 --density 480   # changed: made again at its next start
wjtest android profiles set big-tablet --device pixel_tablet --memory 6144 --cpus 6 --storage 16 --lab
wjtest android profiles rm big-phone
wjtest android lease android-34:big-phone@host
```

`--device` is one of the emulator's device definitions (`avdmanager list device`: `pixel_9`,
`medium_tablet`, `desktop_medium`, ...). Without `--screen` and `--density`, a device has its
definition's screen.

## The Add an environment page

Physical › **Add environment** (at the top of the page) opens it. It goes in steps, as the
Start page does: their tabs, with **Install** beside them; under them a chip for each choice so
far (a click goes back to its step), what the install will do, and **← Back** / **Next →**. The
first step is what the environment is for, and it decides the steps after it:

- **A named environment** (Environment, then More toolsets), the default: one of wjtest's
  environments, picked from a list with their tools (Custom, Built in); those that can't be
  built on the computer are apart, each saying why. More
  toolsets can be added to it, and a version given to one it has replaces its own (as
  `c-cmake+cmake=3.31.*`).
- **Toolsets** (Toolsets): an environment of toolsets chosen one by one, with a version for any
  of them.
- **Android devices** (Versions, then Device): the Android versions to install, each an
  environment (one installed is marked so, with **Remove**, held, beside it), and the device to
  start once they are: its profile, as tiles with their memory, CPUs, storage and screen.
  **Custom…** makes a profile of the computer's own (by someone with control of it). **Install
  and start** installs the versions in the background (Activity has their jobs) and starts the
  device when its version is in, while the browser tab stays open.

The toolsets are picked with the same picker as Environments › New, on the computer's own system
(conda-forge's packages, or wjtest's installers there). A toolset that declares its versions
(the Android emulator) has a menu of them; another takes any version typed.

On an Android environment of Physical's tree, **Start** asks which version and profile, and
whether to keep the device (under a name); its Keep, Don't keep and Remove are in its ⋯ menu. A
device being started shows under its environment at once, **starting**, until it has booted (a
few seconds from its snapshot; about a minute for a profile's first start on a version). A kept
device that's stopped has **Start**, for its owner and for anyone with control of the computer.

## A device on this computer

`android-35@host` runs the emulator on this computer, from the `android-emulator` environment
built here (see [On this computer](containers.md#on-this-computer-wjtest-hostenv)): macOS on Apple
silicon (an arm64 image, Hypervisor.framework) and Linux on x86-64 with KVM. Building it takes
about 5 minutes and 9 GB: the SDK, the emulator and the system image, the device `wjtest-35`, and
its snapshot after a first boot. Then a device boots from the snapshot in about 3 seconds.

```sh
wjtest android lease android-35@host        # prints host/emulator-5600: the ref for the commands below
wjtest android shot host/emulator-5600 -o screen.png
wjtest android list                         # the devices on this computer, with their holders
wjtest android down host/emulator-5600      # the emulator ended
```

Each device is an instance of the environment, as a VM is of its machine: several run at once,
each read-only from the same snapshot on a port of its own. `host` alone names the only one
running. A device's holder is whoever started it: its input is theirs, and they (or someone with
control of the computer) stop it. Physical's tree shows the devices under their environment
(**Start a device**, **View**, **Stop**), and Running lists every computer's.

A device is held through a lease, as a VM is: it takes its profile's memory from wjtest's (3 GB
for a phone, a profile's memory and 512 MB for another), and one that doesn't fit waits its turn
(Physical's tree and Activity say what it waits for; **Cancel** gives up). It stops when left
idle for the computer's idle time (30 minutes; anything done with it counts) or at its maximum
time (8 hours), and Physical says when. A run's device is the run's: it stops with the run.
Without wjtestd running, `wjtest android lease` starts a device without a lease.

A device runs on when wjtestd restarts (an update, `systemctl restart`), still held by its
holder; it ends when it's stopped, its lease ends, or the computer restarts.

The **Devices** setting decides who may use the computer's Android devices, its emulators and
its phones: on (this computer's user and the computers paired with it), this computer only, or
off. It's the Android devices switch on Physical, and `wjtest settings engines.devices`. It's on
by default where an emulator runs at the hardware's speed (Linux with KVM, Apple silicon), and
off elsewhere. Tests on the computer itself (`--on host`) are Physical's setting.

As a try target (`--try-on android-35@host`, or `[stages] try`), an APK built anywhere is tried on
a new device, headless, stopped after. `android-35@host/<serial>` tries it on a device running
already (the user's own only) and leaves it running. Both are refused while Devices are off.

With no try target named, an APK (`[install] android`) is tried on a device of the computer
that built it: `android-35@host` for a build on this computer, `<node>/android-35@host` for one
on a node (so `--on lin1/host` alone builds and tries it on lin1). Start's Plan suggests such a
recipe for an Android Gradle project (see [Suggest](suggest.md)).

On another computer (a node): `--try-on lin1/android-35@host` tries the APK on a device of
lin1's, started for the try and stopped after (`--keep`: left running, the run's kept device,
`wjtest runs discard` stops it); `lin1/android-35@host/<serial>` uses a running one of the
user's. The APK goes to that computer and its own wjtest tries it (`wjtest android open
--check`); the report comes back with the run. Built there too, nothing but the APK and the
report crosses the network:

```sh
wjtest run example:android-todo --on lin1/host --try-on lin1/android-35@host --keep
```

### Keep it open, Rebuild & reinstall

Start's **Keep it open afterwards** (Run options; `--keep`) leaves the device the app was tried
on running, as the try's kept device: the run's pages (the build's and the try's) say so, with a link to its screen,
**Rebuild & reinstall** and **Stop the device** (`wjtest runs discard`). Rebuild & reinstall
runs the set again from the source as it is now (a git source at its ref's newest commit; a
folder, for this computer's own user), built where it was (the build caches make it quick: under
a minute for the example on a node), then tries it on the same device: installed over the app
there (`adb install -r`, its data kept) and started. The device is then the new run's, and its
Rebuild & reinstall the next. From a terminal, the same is
`wjtest run ... --try-on lin1/android-35@host/<serial>`: a try on a running device of the
user's always leaves it as the run's.

### Kept devices

```sh
wjtest android lease android-35@host --kept my-phone   # made the first time, then started as it was left
wjtest android lease android-34:tablet@host --kept my-tablet   # a version and a profile of its own
wjtest android kept                                     # the kept devices, running or not
wjtest android kept forget my-phone                     # removed, with what was done on it
```

A kept device has its own copy of the clean device (a copy-on-write clone where the file system
has them; about 3.5 GB otherwise) and runs writable: apps installed, settings and files stay, saved
when it stops. One copy runs at a time. It keeps the version and profile it was made with. In
the UI: **Start** on the environment, with **Keep it**.

## Real phones and tablets

A phone or tablet plugged into a computer (USB debugging on), or on its network (Wireless
debugging on), is joined to it once, by a name, and
is then a device there like an emulator running: `host/<name>` for `wjtest android`, deploy and
check, `android@host/<name>` in a project's `[targets]` (`<node>/android@host/<name>` on another
computer). `android-34@host/<name>` says which version it has to be.

```sh
wjtest android seen                         # what wjtest's adb sees plugged in here
wjtest android add galaxy R5CT12ABCDE       # joined as host/galaxy (the phone asks to allow wjtest once)
wjtest android pair 192.168.1.20:37099 123456   # a phone's Wireless debugging › Pair device with pairing code, once
wjtest android add pixel 192.168.1.20:41529  # then joined by the address Wireless debugging shows
wjtest android list                         # emulators running, and each phone: ready, unplugged, locked ...
wjtest android set galaxy --tidy off        # keep the apps runs install
wjtest android remove galaxy                # forgotten here; the phone left as it is
```

In the UI: Physical › **Add device**, in steps (Connect, Allow, Name; Connect's **On the network**
takes a phone's address, and its pairing address and code the first time), and a card for each phone
on Physical, with its state, battery and screen, **Open** (its screen, live, on the device page)
and its settings. Its name opens its details: **Overview** (its name, serial, state, who has it,
its settings, who added it) and **Device** (what the phone says of itself while it answers, as the
device page's Details tab: Android, hardware, display, battery, network). Joining, changing and removing phones is for the computer's own user and
computers with control of it; using one is for whoever may test there.

- **wjtest's own adb.** The phone talks to the adb of an Android environment installed on that
  computer (any Android version, from Physical › Add environment), on wjtest's adb server and
  with wjtest's key: the one the phone's *Allow USB debugging?* prompt allows (tick *Always
  allow*). The computer's own adb and its key aren't used. One adb server holds a USB phone at
  a time: another adb server running on the computer can take it over (its card then says *held by
  another adb*, with that server's process; `adb kill-server` there frees it).
- **On the network.** A phone joined by its address (HOST:PORT) is connected by wjtest's adb when
  it's added and whenever it isn't connected (it slept, its network came back); one that can't
  be reached is *unplugged*, with adb's reason. Wireless debugging's port changes when it's
  turned off and on again: the phone is then removed and added by its new address. Removing it
  disconnects it.
- **One run at a time.** A run or check holds the phone through a lease; another waits for it
  (`waiting for ...` in its log, and in Activity). The phone's card says which run has it, and
  the lease ends with that run's process.
- **Left as it was.** A phone isn't started, stopped or reset. While a run holds it its screen is
  kept on, and a lock screen without a PIN is dismissed (`--no-awake`, or the card's menu: not).
  After it, the apps the run installed are uninstalled and the home screen shown (`--no-tidy`:
  kept). Nothing else on the phone is touched. A run can't unlock a PIN or a pattern: a test
  phone is best without one.
- **USB access on Linux.** The account wjtest runs as opens the USB device: a udev rule for
  Android devices (the `android-udev-rules` package, or the `plugdev` group). Without it the
  phone shows as *no USB access*.

### Its screen in the browser

A device's tab on Running (**View** for its holder, **Watch** for others) shows its screen live,
with touch, keys, typing and Back, Home and Recents for the holder. The scrcpy project's server
(version 5.1, pinned by its sha256, downloaded once into wjtest's downloads) runs on the device for
each viewer and streams H.264; wjtestd relays it over a WebSocket and the browser decodes it with
WebCodecs (any recent Chrome, Edge, Firefox or Safari). Nothing runs on the computer's desktop: it
works for headless devices and through a node. Only keys, touches and text go to the device, and
only from its holder.

The toolbar above the screen has these controls:

- **Rotate** locks the screen a quarter further, clockwise. An app that keeps its own orientation,
  such as a phone's home screen, stays as it is; the next app that allows turning follows the lock.
- **Vol −**, **Vol +** and **Power**: the device's buttons. Power turns the screen off, or on again.
- **Sound** plays the device's sound in this browser, for any viewer, until it is turned off. The
  scrcpy server captures what the device plays (Android 11 or later; an emulator started with
  `-no-audio` has it too) and streams Opus, which wjtestd relays (GET
  /host-devices/<serial>/audio, a WebSocket) and the browser decodes (WebCodecs AudioDecoder).
  Each viewer that turns it on has a capture of its own. On a phone, its speaker is silent while
  the sound is captured.
- **Screenshot** downloads a PNG of the screen.
- **Stop** ends the device. It is held down to act: for 2 seconds, or 1 second for a kept device,
  which keeps what it saved.

The tabs beside the screen:

- **Logcat** shows the device's log, live: the last 500 lines, then each line as it comes. One app's
  lines can be picked; the filter is by the app's uid, so a restarted app stays in view. Lines are
  filtered by level and text, and crashes (`AndroidRuntime`, `FATAL EXCEPTION`, native crashes) are
  marked. **Pause** holds new lines back (the bar counts them) until **Resume**. **Emulator**, beside
  **Android**, shows the emulator program's own output on the computer instead (its start, snapshot
  loads, warnings), followed the same way. The bar says whether the log is live; a connection that
  drops is made again, up to five times in a row.
- **Apps** lists the apps installed on the device (not the system's), with each app's version and
  whether it runs. Each app's **⋯** menu has **Launch**, **Stop** (force-stop), **Files**, **Clear
  data** and **Uninstall**; Clear data and Uninstall are held down for 2 seconds to act. **Files**
  opens the app's own folder (`/data/data/<package>`) in the file browser, read as the app itself
  (`run-as`), which Android allows for a debuggable app (a debug build) only. An `.apk` dropped on the tab, or picked with **Browse…**, is installed, replacing
  the same app, with its permissions granted. **Permissions** under an app lists the runtime
  permissions it asks for (the ones a person grants), each switched on or off (`pm grant` /
  `pm revoke`).
- **Elements** lists what is on the screen, as `wjtest android elements` reads it (**All nodes**:
  the whole UI tree). An element pointed at, or clicked, is outlined on the screen; **Tap** taps
  its centre and reads the screen again.
- **Crashes** lists the apps' crashes in the device's crash log, newest first: the app, the
  exception (or the native signal), why Android says the app's process ended, and the stack.
- **Details** shows what the device is and how it is now: make, model and serial, how adb reaches
  it (USB, Wi-Fi, emulator); Android's version, API level, build, security patch, kernel, language
  and time zone; CPU, cores, memory and storage; the screen's size and density (an override beside
  the physical value); the battery's level, state, power source, temperature and health; IP
  addresses and uptime. For its holder, **Browse files** opens the device's files in the file
  browser (as for a disk), at `/sdcard`. A folder downloads as a `.zip`, a file on its own. Its
  holder changes the files there too: **Upload…** (or files dropped on the list) sends files into
  the folder shown, a file of the same name replaced only once confirmed, with how far it is (on
  its way, then onto the device) and **Cancel**; **New folder…**; **Rename…** (F2) for the selected item; **Move…** (or the selected
  items dragged onto a folder of the list or the tree) and **Delete** (held down for 2 seconds; a
  folder with everything in it) for every selected item: Ctrl (⌘) or Shift adds to the selection,
  Ctrl+A selects all; **Download N** gets the selected items as one `.zip`. A folder at the top (`/sdcard`, `/data`) and the device's own (its shared storage under each of its names, `/data/data`, `/data/app` ...) aren't deleted or moved. An emulator's files are
  read and changed as root, so every folder; a phone's as Android's shell user: shared storage
  (`/sdcard/Download`, `/sdcard/Pictures`, ...) and what any app may read, not `/data` or another
  app's folder (it says so when a folder is closed). An app's **Files** are changed as the app
  itself, in its own folder.
- **Emulator** (its holder's) has the emulator's own controls and the settings a test changes
  live, a card each:

  | Control | What it does |
  |---|---|
  | Location | the GPS position apps are given (latitude, longitude) |
  | Battery | its level, and whether it charges |
  | Network | airplane mode, Wi-Fi, mobile data; the mobile network's speed and latency |
  | Display | dark theme, font size, density |
  | An app's language | one app's language (`cmd locale set-app-locales`), live; empty: the system's |
  | Link | a URI opened by the app that handles it (a VIEW intent) |
  | Phone | a call from a number (and hanging it up), a text message |
  | Fingerprint | a finger on the sensor (one enrolled in Settings first) |
  | Recording | the screen recorded for 5 to 60 seconds, downloaded as an MP4 |
  | Snapshots | loaded on any device; saved and deleted on a kept device only (others run read-only) |

  The system language is not offered: Android applies it only after its framework restarts.
- **Terminal** (its holder's) is a shell on the device: `adb shell`, as Android's `shell` user.
  Each one opened is logged by wjtestd. After `exit`, opening the tab again starts another.

Everyone who can see the device reads its log and its apps. Only its holder, or a user with
control of the computer, can use the controls (Screenshot excepted), act on its apps (their
permissions included), tap an element, use the Emulator tab or open a shell on it.

On **Start**, an `.apk` (a path, a link to one, or a dropped file) is an **Android app**; an APK
among a run's artifacts has **Try it on a device…** on the run's page, which opens Start with it.
Start offers:

- **Install and open**: installed and started, the device's screen opened on Running; the
  device stays the user's.
- **Install and check**: I1 to I5 on a device started for it, stopped (or its VM released)
  after; the job's log has the results.

and where, as devices by their target names (several at once, a job each). Those ready now are
chips: `android-35@host` on a computer whose environment is installed (`lin1/android-35@host` on
a node), a running device of the user's (`…@host/emulator-5600`), and `android-35@vm:<machine>`
once that machine's `android-emulator` layer is built. **+ Add a device** picks another: on every
computer of the lab, a new device of any version installed there, in any profile (its `android-emulator` environment
installed first when the computer hasn't it, with the licences accepted on the computer that
asks), one of the user's running devices, or a device in a fresh VM of a Linux machine. A place
that can't take it says why (Devices off or not shared, too little memory). It runs as a job on
that computer, in Activity; for a node a file is sent there first, and a link is downloaded by
the job.

```sh
wjtest android open app-debug.apk --on android-35@host     # a new device here, the app started
wjtest android open app-debug.apk --on host/emulator-5600  # a running one
wjtest android open app-debug.apk --on vm:debian-13-xfce --check
wjtest android open https://example.com/app-release.apk --on host
```

`lease android-35@host --window` (or `up host --window`) puts the emulator's window on the
desktop of the account wjtestd runs as, to watch and use it on the computer's **Screen** page
([The host's own screen](sharing.md#the-hosts-own-screen)), from this computer or one with control
of the node. On Linux that is the account's desktop session (found from its processes: X11, or
Wayland through XWayland); on macOS, the login session the daemon runs in. Without a desktop
session it runs headless and says so. The Screen page needs a VNC server on that desktop
(`x11vnc` on X11, Screen Sharing on macOS), and the screen not blanked or locked.

It is kept apart from Android tools the user already has:

| | |
|---|---|
| the SDK, emulator, image and AVD | in the environment (`ANDROID_HOME`, `ANDROID_AVD_HOME`) |
| adb's server | on a port of wjtest's own (`ANDROID_ADB_SERVER_PORT`, 20000 + the user's id), not 5037 |
| the emulator's ports | from 5600 up, above those adb looks at by itself (5554 to 5585) |
| `~/.android` and the console's token | under wjtest's data folder (`android/`): adb and the emulator get a `HOME` of their own |

A command run in the environment by hand (`wjtest hostenv run android-emulator -- adb devices`)
uses wjtest's adb server, but adb's own `HOME` there is the user's: `~/.android/adbkey` is made if
it is missing.

## Building and trying an app

A project's `wjtest.toml` says it with `[deploy.android]` and `[check.android]`, its devices in
`[targets]`: `wjtest test` builds the APK on this computer once and checks it on each, the
project's instrumented tests included ([Projects](projects.md#android-deployandroid)). A recipe,
for a run (`wjtest run`), builds the APK on Linux, then names it for Android and a device to try
it on:

```toml
git = "https://github.com/FossifyOrg/Calculator"
ref = "1.4.0"
on = ["docker:debian-13-xfce"]
toolsets = ["git", "android-sdk"]

[[steps]]
name = "build"
os = "linux"
artifacts = ["app/build/outputs/apk/foss/debug/*.apk"]
run = "./gradlew --no-daemon assembleFossDebug"

[install]
android = "*-debug.apk"           # which of the artifacts is the app

[try]
wait = "15s"                      # how long it must keep running
# app = "org.fossify.math.debug/.activities.SplashActivity"   # when it has no launcher activity

[stages]
try = ["android-35@vm:debian-13-xfce"]
```

The try stage runs these checks, in the run's report like any other try:

| | |
|---|---|
| I1 | the APK copied into the VM |
| I2 | `adb install`: Success |
| I3 | the packages it added |
| I4 | the activity to start: `[try] app`, or the package's launcher activity |
| I5 | started, still running after the wait without having crashed (Android restarts an app that crashed in front), and a screenshot that isn't all one colour; if the app ended or crashed, why Android says it did (crash, ANR, low memory, ...) and its own crash from the crash log |

A debug build is signed with the SDK's debug key, so it installs as it is. A release build has to
be signed before it can be installed.

Start › Examples has three Android apps: **Fossify Calculator**, Google's **to-do app**
(architecture samples), and JetBrains' **Kotlin Multiplatform template** (its Android app).

## Driving a device

An AI agent drives a device the same way, over its terminal or MCP (`wjtest_app` for apps): its own
emulators freely, a phone only when the user allows it ([AI agents](agents.md#android-devices)).

`wjtest android` works on a VM leased with a device, by the VM's ref (or `host`, for the device
on this computer):

```sh
ref=$(wjtest android lease android-35@vm:debian-13-xfce)   # --headless: no window on the VM's desktop;
                                                          # a device that doesn't boot: its VM released (--keep: kept)
wjtest android install $ref app-debug.apk
wjtest android start $ref org.fossify.math.debug           # its launcher activity, or name one
wjtest android shot $ref -o screen.png                     # the device's screen, at its own size
wjtest android find $ref 2 --tap                           # an element by its text, description or id
wjtest android tap $ref 405 1919                           # in the device's pixels (shot's picture)
wjtest android text $ref 'hello world'
wjtest android key $ref back                               # home, app_switch, enter, delete, ...
wjtest android elements $ref                               # what's on the screen, and where
wjtest android log $ref org.fossify.math.debug
wjtest android adb $ref -- shell dumpsys battery
wjtest release $ref
```

`up` and `down` start the device again or stop it in that VM. With `--json`, `elements` and
`find` give each element's name, id, class, states, and its `rect` and `center` in device pixels.
A button with no text of its own (Jetpack Compose's) is named by its label. The on-screen
keyboard isn't part of what `elements` reads, so what it covers is marked `covered`; `find
--tap` hides the keyboard (Back) before it taps one of those, as a tap there would type.
Reading the screen's elements takes about 3 seconds; a tap takes about a tenth of a second.

An AI agent uses the same commands, within its limits on VMs ([AI agents](agents.md)). Accepting
Google's licence is always left to the user.

### wjtest's screen commands on a device on a computer

A device started on a computer (its Physical tree, [A device on this computer](#a-device-on-this-computer))
also takes wjtest's own screen commands, as a VM's screen does, by its ref: `host/<serial>`, with
the computer's name in front for another computer's (`lin1/host/emulator-5600`):

```sh
ref=$(wjtest lease android-35@host)          # or lin1/android-35@host; wjtest release $ref stops it
wjtest shot $ref -o s.png --max-size 1024
wjtest click $ref --on Chrome                # find and elements read the UI tree (uiautomator)
wjtest click $ref 540 1800 --drag 540 600    # a swipe
wjtest type $ref 'hello' --enter
wjtest key $ref back                         # home, app_switch, menu, power, volume_up, ctrl+a ...
wjtest wait $ref --still 1                   # until its screen stops moving
wjtest windows $ref                          # its activities, the one in front first
wjtest ssh $ref -- getprop ro.build.version.sdk   # adb shell, as Android's shell user
```

On a touch screen a click is a tap, `--double` two taps, `--right` a long press (0.7 s), a drag
a swipe and a scroll a swipe of an eighth of the screen per step. There's no pointer: `--move`
and the middle button are refused. Input and `ssh` are the device's holder's (or someone with
control of that computer), each logged; its picture, `windows`, `elements` and `wait` are for
everyone Devices are shared with. The MCP tools are the same commands (`wjtest_lease
android-35@host`, `wjtest_shot`, `wjtest_key`, ...). An agent's requests to devices are under
its `change` permission on this computer, `admin` on another ([AI agents](agents.md)).

## Speed

Measured on a VM of 4 CPUs and 6 GB of memory:

| | |
|---|---|
| installing the SDK (the `android-sdk` toolset) | about 3.5 minutes |
| booting from the snapshot | 3.5 to 4.5 s |
| booting from cold (when the environment is built) | 22 to 39 s |
| installing a small APK | 2.3 s |
| starting an app (`am start -W`) | about 4 s |
| a screenshot | about 1 s |

## Checking wjtest's Android support

`tools/android-check`, in wjtest's source, checks all of this end to end on one computer, with
wjtest itself. Run it after changing wjtest's Android code: every stage on this computer, then the
files stage on each node's device (`--host-device <node>/android-35@host`), and the VM stages
on a node's machine where it has one (`--machine <node>/<machine>`; not on Apple silicon, which
runs no VM inside a VM), since a device on another computer is reached through that computer's
own wjtestd (its macOS or Linux, its adb):

```sh
tools/android-check                               # every stage, about 5 minutes once the layers are built
tools/android-check --only drive,crash,stop --apk calculator-10-foss-debug.apk   # no build: about 1.5 minutes
tools/android-check --keep                        # the device's VM left leased, for a look
tools/android-check --only files --host-device lin1/android-35@host --apk calculator-10-foss-debug.apk
                                                  # the files stage on a node's device: under a minute
tools/android-check --only files,phone --host-device mac1/android-33@host   # another Android version: each installed one
tools/android-check --only shapes --host-device lin1/android-35@host --apk calculator-10-foss-debug.apk   # tablet, foldable
tools/android-check --only drive,crash,stop,files --machine lin1/debian-13-xfce --host-device lin1/android-35@host \
    --apk calculator-10-foss-debug.apk            # a node's VM and device: about 3 minutes
```

| Stage | What it checks |
|---|---|
| build | `wjtest run example:fossify-calculator`: the APK built in a container and tried on a fresh device; I1 to I5 pass, with a screenshot |
| drive | a headless device leased, the APK installed and started, 2 + 2 = tapped with `wjtest android find --tap`, and `4` read back from the screen's elements |
| crash | the app crashed (`am crash`): its own crash report and Android's exit reason, nothing of another app's |
| stop | the emulator frozen, so it can't answer: `wjtest android down` still ends all of it, and the device boots again |
| files | a device on a computer (`android-35@host`, or `--host-device`) leased; through wjtestd's API, as the device page asks: its **Details**; `/` listed with `/sdcard` a link to a folder, `/sdcard/Download` and `/data` (as root); a folder made in Download, a file sent into it and read back, refused over itself unless replaced, renamed, moved, downloaded as a `.zip`, a top folder refused, and the folder removed; with an APK, a file put into the debug app's own folder, read back and removed |
| phone | that device joined as a phone on the network (`127.0.0.1:<its adb port>`), as Add device does: ready, its details read as a phone's, its files read and changed as Android's shell user (`/data` closed, Download written), asleep it says *locked*, removed it's gone |
| shapes | the APK on a tablet and a foldable of that computer (`android-35:tablet@host`, `android-35:foldable@host`): 2 + 2 = 4 on each, its picture the device's size; the tablet's screen then turned a quarter: the app still running, its screenshot turned with it, its buttons there |

The files, phone and shapes stages need the device's Android version installed on that computer (**Physical ›
Add environment**). The others need the machine (`debian-13-xfce`, or `--machine`), nested KVM, about 10 GB for the
`android-emulator` layer and Google's licence accepted. The VM is released at the end, regardless
of the outcome. Its pictures go in `build/android-check/`; the exit status is 0 when every stage passed.
