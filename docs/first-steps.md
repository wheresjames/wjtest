# First steps

This page walks through a first session: add a machine, look at it, lease a fresh copy, and
run a project's checks on it. It assumes wjtest is [installed](installing.md) and `wjtest
doctor` reports no problems with QEMU. Allow an hour, most of it waiting for the first build.

```
  1. add a machine ──► 2. start it, look ──► 3. lease a fresh one ──► 4. test a project
     (builds once,        (the default VM,      (clean every time,       (deploy, check,
      20-40 min)           kept, in a window)    gone on release)         a report)
```

## 1. Add a machine

There are no machines until one is added. See what can be added:

```sh
wjtest machine available
```

```
ENTRY            INSTALL      FAMILY  DESKTOPS               TRIED       DESCRIPTION
debian-13        cloud-image  apt     xfce,gnome,kde         2026-11-18  Debian 13
fedora-45        cloud-image  dnf     gnome,kde              2026-11-17  Fedora 45
ubuntu-24.04     cloud-image  apt     gnome,kde,xfce         2026-11-18  Ubuntu 24.04 LTS
windows-11       unattended   -       -                      2026-11-17  Windows 11 LTSC 2024 (eval)
...
```

Each entry is a [blueprint](blueprints.md). **TRIED** is when it was last built and checked
with wjtest. Add one with a desktop:

```sh
wjtest machine add debian-13 --desktop xfce
```

This writes the machine's definition (`~/.config/wjtest/machines/debian-13-xfce.toml`) and
starts building it as a daemon job. The name is the entry and the desktop joined with a dash,
unless `--name` is given. Building a Linux machine downloads the distribution's cloud image,
installs the desktop and wjtest's setup unattended, and takes 20 to 40 minutes. Windows takes
longer (it installs from Microsoft's evaluation ISO).

Follow the build:

```sh
wjtest jobs                     # what wjtestd is doing
wjtest job <id>                 # follow one job's output
```

Or open the console with `wjtest ui`. The machine shows on the **Machines** page (QEMU) with a progress
bar while it builds. **Add machine** there does the same as `machine add`, with every
setting shown.

`--memory 6G`, `--disk 40G` and `--name` change the defaults. `--no-build` only writes the
definition.

## 2. Start it and look at it

```sh
wjtest vm up debian-13-xfce
```

This starts the machine's **default VM** in a window, with sound. The bare machine name
always means this VM. It's persistent and kept until discarded, and the first `up` makes it.

Things to do with a running VM:

```sh
wjtest ssh debian-13-xfce                   # a shell, as the user wjtest tests as (tester)
wjtest ssh debian-13-xfce -- uname -a       # one command
wjtest cp ./notes.txt debian-13-xfce:/tmp/  # copy files in or out
wjtest shot debian-13-xfce                  # a screenshot, taken from outside the VM
wjtest vm down debian-13-xfce               # a clean shutdown
wjtest vm reset debian-13-xfce              # throw away its changes: back to the image
```

In the UI, click the VM to see its screen live, its serial console, and a terminal.
Its [Ports tab](vms.md#the-ports-tab) opens a program's port in the VM on this computer.

## 3. Lease a fresh one

Tests usually need a clean machine each time. A **lease** provides one:

```sh
wjtest lease debian-13-xfce
```

```
debian-13-xfce/l-1a2b3c
```

That is a new instance, an empty overlay on the machine's image, made in a moment. It runs
headless (watch it in the UI) and is deleted when released. A lease also ends by itself
after 30 minutes without use, or after 8 hours at most:

```
  lease ──► running ──┬── wjtest release ─────────────► deleted
                      ├── 30 min with nothing using it ► deleted
                      └── 8 h in all (extend: +8 h once) ► deleted
```

```sh
wjtest leases                   # who holds what, what waits, time left
wjtest extend l-1a2b3c          # once: 8 more hours
wjtest release l-1a2b3c         # stop and delete it
```

## 4. Test a project

A project is a directory with a `wjtest.toml`. A small one for an application built with
CMake:

```toml
[project]
name = "myapp"

[checks]
dir = "tests/desktop"          # the run.py and anything it needs

[prepare.linux.packages]       # build dependencies, installed once into a layer
apt = ["cmake", "g++", "qt6-base-dev"]
dnf = ["cmake", "gcc-c++", "qt6-qtbase-devel"]

[deploy.linux]
command = "cd myapp-src && cmake -B build && cmake --build build && sudo cmake --install build"

[targets]
vms = ["debian-13-xfce"]
```

From the project's directory:

```sh
wjtest lease debian-13-xfce              # on the project's layer, built first if missing
wjtest deploy debian-13-xfce/l-1a2b3c    # copy the source in, build, install
wjtest check debian-13-xfce/l-1a2b3c     # run the checks in its desktop session
```

The first `lease` from the project builds a **project layer**: a copy-on-write layer with
the `[prepare]` packages installed. The next leases start on it in seconds. It's built
again only when `[prepare]` or the machine's image changes.

`check` ends by naming [the report](reports.md):

```
report: .wjtest/runs/20261126-101500/wjtest-report.pdf
```

It has the checks' results, their screenshots, the network, the environment and the end of
the output, in one file to read or pass on (`wjtest-report.html` beside it is the same, for a
browser). `wjtest report` opens the latest. The files it's made from are in the run's folder
per machine: `results.json`, the screenshots the checks took, `shots/screen.png` (the whole
screen at the end) and `log.txt`.

Once `[targets]` lists all the machines of interest, one command does all of it on
each, one after another:

```sh
wjtest test --all               # lease, deploy, check, release, for every target; one report
                                # (wjtest test alone: pick which from a list)
```

```
  for each machine in [targets]:
     lease ──► deploy ──► check ──► release
                                       │
  all done ────────────────────────────┴──► one report for the whole run
```

[Projects and wjtest.toml](projects.md) explains every section, and [Writing
checks](checks.md) what goes in `run.py`.

## 5. Or try containers

Containers start in seconds and need no machine to be added. With `[deploy.container]` and
`[check.container]` in `wjtest.toml`, and the containers in `[targets] containers`:

```sh
wjtest test --containers        # every container target, in parallel
wjtest test debian-13-kde-wayland --watch  # one, with a VNC viewer on it
```

With `--all`, containers go first (side by side), then the machines (one after another).

See [Containers](containers.md).

## 6. Or run a single command

No `wjtest.toml` needed to build and test something on another system:

```sh
wjtest run --on debian-13-xfce --packages cmake,g++ -- 'cmake -B build && cmake --build build && ctest --test-dir build'
```

See [Runs](runs.md).
