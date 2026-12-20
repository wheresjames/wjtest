# Physical machines

A real computer can be a test machine too: Linux, macOS or Windows, this computer or another
one on the network. There's no VM and no container. Tests run on it directly, as one of
its accounts, over SSH (or locally, for this computer). Use a physical machine for what a VM
can't give: a real GPU, real hardware and drivers, a Raspberry Pi's own desktop, or a
machine already set up the way the application's users' are.

Physical machines are off until one is set up, on purpose, per computer. The Physical engine
itself starts off, `run --on host` included: `wjtest physical enable` or `add` turns it on for
this computer's own user, and the **Enabled** and **Remote access** switches beside the
Physical page's title (Machines) turn it on, off, or share it with paired computers.

```
  this computer                              another computer
  ┌───────────────────────────┐              ┌───────────────────────────┐
  │ wjtestd                   │     SSH      │ an account (tester)       │
  │  ├─ this-<hostname> ──────┼─ directly ─► │   the app, the checks,    │
  │  │  (as the user, no SSH) │              │   its real GPU, its real  │
  │  └─ lab-pc ───────────────┼────────────► │   desktop                 │
  └───────────────────────────┘ wjtest's key └───────────────────────────┘
       no VM, no container: tests run on the computer itself (not a sandbox)
```

## This computer

```sh
wjtest physical enable          # this computer as the machine this-<hostname>, as the current account
wjtest physical enable --name bench
wjtest physical enable --ssh    # through SSH to 127.0.0.1 instead of directly
wjtest physical disable         # undo it
```

`enable` adds a machine named `this-<hostname>` that runs tests here directly, as the current user
(`transport = "local"`): no SSH server and no key needed. With `--ssh` it goes through SSH to
`127.0.0.1` instead, the way other computers are reached, with wjtest's key added to the current user's
`authorized_keys`, limited to connections from this computer.

On a computer with neither QEMU nor Docker, `enable` also sets `[host] features =
["physical"]`, so `doctor` and the UI leave out VMs and containers.

## Another computer

```sh
wjtest physical script linux    # what to run once on the other computer (macos; windows: PowerShell)
wjtest physical add lab-pc tester@10.0.0.7      # then add it
wjtest physical add lab-pc tester@10.0.0.7:2222 --key ~/.ssh/lab_key --os linux --arch x86_64
wjtest physical test lab-pc     # does wjtest get in, and what would its checks lack?
wjtest physical setup lab-pc    # run the light setup again
wjtest physical key             # wjtest's public key for physical machines
wjtest physical list
wjtest physical remove lab-pc
```

`script` prints a script to run once on the other computer, as the account tests will run
as. It adds wjtest's key to that account, limited to this computer's addresses (`--from
ADDR,...` for others, `--from any` for no limit), and prepares the account (see [What setup
changes](#what-setup-changes)). Then `add` defines the machine. It asks the computer for its
OS and CPU unless `--os` and `--arch` are given.

A physical machine's definition is in `~/.config/wjtest/machines/<name>.toml`:

```toml
kind = "ssh"
os = "linux"                    # linux, macos, windows
address = "10.0.0.7"
user = "tester"
port = 22
key = "/home/me/.ssh/lab_key"   # optional: another key that account trusts
arch = "x86_64"
desc = "The lab PC with the NVIDIA card"
python = "/usr/bin/python3.12"  # optional: the Python the checks run with
transport = "ssh"               # or "local" (this computer, Linux or macOS)
```

## Using one

A physical machine is used like any other machine:

```sh
wjtest lease this-mybox
wjtest deploy this-mybox
wjtest check this-mybox
wjtest task unit this-mybox
wjtest run --on this-mybox -- 'make test'
```

It can be in a project's `[targets]`, so `wjtest test` includes it.

What a VM's life means for a real computer:

- **Up** means it answers SSH. Its one instance is held while it's leased.
- **Leases are exclusive:** one holder at a time; a second lease waits in the queue.
- **Down** only lets go of it. Nothing is ever powered off, logged out, rebuilt or installed.
- **The start of a lease** runs the projects' session hooks (`/etc/wjtest/session.d/*.sh`,
  from a `[prepare]` installed by hand) in the desktop session: what their tests need running,
  such as a test music player or test windows. A VM runs them at its login, but a real
  computer's login is its owner's, so here they run only while it's leased.
- **The end of a lease** stops every process the lease started there and deletes the files
  wjtest copied there (the deploy's `dest`, a run's source and output, the checks). Any other
  change the tests made remains.
  - **How it finds them:** everything wjtest runs there carries `WJTEST_LEASED=<machine>` in
    its environment, and so does everything those commands start, detached or not (a deploy's
    app, a hook's player).
  - **What it leaves alone:** the account's other processes. It stops what has the mark (TERM,
    then KILL), read from `/proc` on Linux and `ps -E` on macOS.
- **No images and no layers.** Install what `[prepare]` and `--packages` list on it by hand,
  once.

### Checks

Checks run in the account's desktop session:

- **Linux:** the setup adds an autostart entry (`~/.config/autostart/wjtest-session.desktop`)
  that records the session's environment at each login (`~/.cache/wjtest/session.env`). On
  the computer wjtest runs on (`physical enable`) the entry runs wjtest's own recorder
  (`python -m wjtest.checks.sessionrec`, with wjtest's Python), so updating wjtest updates it too. A
  machine reached over SSH gets a copy as a shell script, which every lease brings up to date.
  When no session is recorded yet, the setup and each lease take it from the account's running
  desktop session, so a login is needed only when the account isn't logged in. X11 sessions use the `x11` driver, labwc (Raspberry Pi OS's Wayland desktop) the
  `labwc` driver. Other Wayland compositors than KDE's, GNOME's and labwc have no driver.
- **macOS:** the checks need Screen Recording and Accessibility permission for
  `/usr/libexec/sshd-session`. Grant them by hand in System Settings; `physical test` says
  what's missing.
- **Windows:** the checks run through scheduled tasks in the logged-in session.

A deploy never logs the session out on a physical machine. Where a VM would log in again (a
changed GNOME Shell extension), wjtest says to do it by hand.

## It is not a sandbox

The tests run as that account, with everything the account may do: its files, SSH keys,
browser profiles, network and desktop; root wherever `sudo` asks no password; on Windows,
an elevated administrator if the account is one.

On a computer people use, give the tests an account of their own: a dedicated user without
sudo that logs in to the desktop, added with `physical add`, rather than `enable` as the current user.

## Who can get in

- **Only this computer's own users** lease its physical machines, one holder at a time,
  unless one is shared with some of the computers paired with it (below). No other paired
  computer can lease them, and they aren't reachable from other computers' CLIs.
- **Its own key:** `~/.local/share/wjtest/physical/id_ed25519`. It's never the VMs' guest key
  (which paired computers are given) and never served by wjtestd. `--key FILE` uses another key
  the account already trusts.
- **Only from this computer:** `enable --ssh` adds the key with `from="127.0.0.1,::1"`, and
  `script` limits it to this computer's addresses.
- **A shell and nothing else:** the key is added with `restrict,pty`: no port, agent or X11
  forwarding, no `~/.ssh/rc`.
- **Host keys are pinned** the first time wjtest connects
  (`~/.local/share/wjtest/physical/known_hosts`). A computer that answers with another key is
  refused.

### Sharing one through a node

A physical machine is its node's own users' only, unless the node shares it with some of the
computers paired with it, which can then lease it from there (by their names in `wjtest paired`):

```sh
wjtest physical share this-raspberrypi alice bob    # on the node
wjtest physical share this-raspberrypi --off        # its own users' only again
```

```sh
wjtest lease pi/this-raspberrypi                     # on alice's computer (the node she calls pi)
wjtest deploy pi/this-raspberrypi
wjtest check pi/this-raspberrypi
```

- **How they get in:** `share` puts a key of the machine's own into its account's
  `authorized_keys`, as `from="<the node>",restrict,pty`: a shell, nothing forwarded, and only
  from the node. The node hands that key to whoever holds the lease, and their SSH reaches the
  machine through the node's relay, which only opens for the lease's holder. So the key alone
  gets nowhere. wjtest's own key for physical machines never leaves the node.
- **It's still not a sandbox:** whoever holds the lease has a shell as that account. Share it
  only with people trusted with that account.
- **An SSH server is needed:** the relay connects to the machine's SSH server. For the node's
  own computer (`physical enable`), that's 127.0.0.1:22, even though wjtest itself doesn't use
  SSH there; `share` says when none answers.
- **Cleanup:** a remote deploy records what it copied on the node, so the lease's end deletes
  it, as for the node's own users.
- **Limits:** Linux and macOS machines only, not Windows.

### What setup changes

Nothing system-wide, except on Windows:

- **Linux:** the session autostart entry above.
- **macOS:** nothing; it says which permissions to grant.
- **Windows:** the key goes into that account's own `authorized_keys`, with a `Match User`
  block in `sshd_config` (not `administrators_authorized_keys`, which every administrator
  shares). The script turns on the OpenSSH server and, if no shell was set, makes PowerShell
  its shell. It creates `C:\wjtest\`. `disable` puts the shell back.

## The widget there

The [widget](web-ui.md#the-widget) on a physical machine shows who tests it and its load:

```sh
wjtest physical widget lab-pc install         # put it there, start it now and at each login
wjtest physical widget lab-pc install --pip   # and PySide6 for the account first, when it has no Qt
wjtest physical widget lab-pc status          # installed? running?
wjtest physical widget lab-pc uninstall
```

The Machines page's Physical section has the same in each machine's menu: **Widget status** (asked over SSH),
**Install widget**, **Install widget and PySide6** and **Remove widget** (jobs, on the Activity
page).

The computer needs nothing of wjtest's: `install` copies the widget's three files to
`~/.local/share/wjtest/widget/` and starts it in the desktop session of the account wjtest
logs in as (an XDG autostart entry on Linux, a LaunchAgent on macOS, the Startup folder on
Windows). It needs Python there with PySide6, or the distribution's PyQt6 (the `python` of the machine's
definition, else `python3`, or `python` on Windows).

While a computer's wjtestd leases a physical machine reached over SSH, it keeps a small file
there, `~/.local/share/wjtest/active/<its name>.json`: who leased it, the test running and its
progress. The widget reads it, so it shows "leased by alice@xbox" and the test with its
progress bar, and steps aside during tests as on any desktop under test. The file is written
when the test changes and every 30 seconds, and removed when the lease ends; one not written
for two minutes (that computer stopped, or lost its way here) is ignored.

This computer as a physical machine (`physical enable`) needs none of this: `wjtest widget`
there asks wjtestd directly.

## The Physical section

The UI's Machines page, **Physical** section, shows each physical machine and this computer's `run --on host`
runs:

- who holds it, and what runs on it now with its last lines;
- what ran last, and how it ended;
- whether wjtest gets in, and what its checks would lack (the same as `physical test`).

Deploys, checks, tasks and runs on a physical machine are recorded there and on the
Activity page, with **Stop** doing what Ctrl+C does.

This computer's card is the root of a tree, as a machine's is on the VM and Docker pages:

```
This computer
├─ c-cmake                 an environment installed here (size, last use, kept)
├─ c-cmake (cmake=3.31.*)  another version, its own folder beside it
└─ android-emulator        kept: Start (Keep, Remove in its menu)
    ├─ android-34          a device starting: shown until it has booted
    ├─ android-35          a device running from it: View (or Watch), Stop
    ├─ my-phone            a kept device, running
    └─ old-phone           a kept device, stopped: Start, Remove
```

- **Environments** are those built here for `--on <env>@host` runs, terminals and devices
  ([On this computer](containers.md#on-this-computer-wjtest-hostenv)), or installed from the
  **Add environment** page, at the top of Physical
  ([The Add an environment page](mobile.md#the-add-an-environment-page)):
  Android versions and a device to start, a named environment, or toolsets with versions, kept by default and built as a
  job shown in the tree while it runs (on a node, with the licences accepted on the computer that
  asks, unless the node's `[node] licences_from_others` is off). Each stays installed and
  is reused. **Keep** (`wjtest hostenv keep <name>`) keeps one for good; one not kept is a cache,
  removed by Clean up when unused for `[host] unused_tools_days`. **Remove** deletes it (built
  again when next used). Its name opens its details, in tabs as a disk's: **Overview** (its
  folder, the named environments it is, its toolsets, Android version, when it was built and
  last used, size, kept, its devices), **Files** (its folder, read-only), **Packages** (what
  conda-forge installed, and the Android SDK's packages with their versions) and **Log** (its
  build job's, when it was built by one here). A kept device's name opens its overview: its
  Android version, profile, state, owner and environment.
- **Devices** are instances of an environment, as a VM is of its machine: an Android device
  started from an `android-emulator` environment ([A device on this computer](mobile.md#a-device-on-this-computer)),
  of a version and a profile (**Start a device…**), several at once as memory allows, each with its holder. **View** shows its screen live in the
  browser (input for its holder; **Watch** for others); **Stop** ends it, and what was done on it
  is lost, except on a kept device, which saves its state.

A node's tree is shown to the computers with control of it when the node is picked at the top.

## On a Raspberry Pi

wjtest runs on a Raspberry Pi 4 or 5 with 64-bit Raspberry Pi OS and tests GUI applications on
the Pi's own desktop:

```sh
sudo apt install python3 rsync xdotool wmctrl x11-utils imagemagick xterm
curl -LsSf https://astral.sh/uv/install.sh | sh          # or pipx
uv tool install -e /path/to/wjtest
wjtest physical enable          # this Pi as the machine this-<hostname>; sets [host] features = ["physical"]
wjtest service install          # wjtestd at boot, before anyone logs in
wjtest doctor                   # checks only what physical machines need
```

- **Checks on either desktop.** Raspberry Pi OS's default desktop is labwc on Wayland, which
  the `labwc` driver handles (`sudo apt install grim` for its screenshots). labwc tells no
  program where a window is or lets one be moved, so checks that need that are skipped. For
  those too, switch to X11: `sudo raspi-config` › Advanced Options › Wayland › X11, then log in
  again. Deploys, tasks and runs work in either.

  ```
                          window list  focus  fullscreen  screenshots  move/resize/where
     X11 (x11 driver)         ✓          ✓        ✓           ✓              ✓
     labwc (labwc driver)     ✓          ✓        ✓        ✓ (grim)       skipped
  ```
- **The desktop logs in by itself** (Raspberry Pi OS's default), so checks have a session to
  run in, and the autostart entry records it at each login.
- **The UI's Machines page shows QEMU and Docker as *off*** (with a **Turn on** button).
- **The tray** needs Qt for Python (`sudo apt install python3-pyqt6`). Without it, the UI is at
  `wjtest ui`.
