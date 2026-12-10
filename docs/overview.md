# Overview

This page is the map: what wjtest is made of, how the pieces talk to each other, and the
words the rest of the documentation uses. Each part has a page of its own that goes deeper.

## What wjtest does

You have a desktop application. You want to know that it builds, installs, starts and
behaves on desktops other than yours: GNOME and KDE, X11 and Wayland, Ubuntu and Fedora,
Windows, macOS. wjtest gives you those desktops, and a way to run your tests on them.

It offers three kinds of machine:

```
   fast, many at once                real installed systems            real hardware
 ┌────────────────────┐          ┌────────────────────────┐        ┌────────────────────┐
 │  Containers        │          │  Virtual machines       │        │  Physical machines │
 │  Linux desktops    │          │  Linux, Windows, macOS  │        │  this computer, or │
 │  in Docker/Podman  │          │  QEMU/KVM, Apple Virt.  │        │  others over SSH   │
 │  start in seconds  │          │  sound, a real session  │        │  real GPUs, your   │
 │                    │          │  a screen you can watch │        │  existing setup    │
 └────────────────────┘          └────────────────────────┘        └────────────────────┘
          └──────────────── the same commands work on all three ─────────────────┘
```

Whichever you pick, the commands are the same:

| Command | What it does |
|---|---|
| `wjtest run` | Runs any command on any target, with your source copied in. |
| `wjtest deploy` | Copies your project in, builds it and installs it. |
| `wjtest check` | Runs your project's checks in the desktop session and brings back a report with screenshots. |
| `wjtest task` | Runs one of your project's own commands there. |
| `wjtest test` | All of it, end to end, on every target your project lists. |

## The parts

```
 your computer                                              another computer (a node)
┌─────────────────────────────────────────────────┐        ┌──────────────────────────┐
│                                                 │        │  wjtestd                 │
│  wjtest (CLI) ──┐                               │        │   ├─ leases and queue    │
│  tray ──────────┤                               │  TLS,  │   ├─ VMs, containers     │
│  widget ────────┼──►  wjtestd ─────────────────────────► │   └─ physical machines   │
│  browser (UI) ──┤      ├─ leases, holds, jobs   │  both  └──────────────────────────┘
│  AI agent (MCP)─┘      ├─ VMs and containers    │  ends
│                        ├─ records of runs       │  checked
│                        └─ relays to nodes       │
└─────────────────────────────────────────────────┘
```

| Part | What it is |
|---|---|
| **`wjtest`** | The command line tool. It runs your project's tests from your project's directory and asks the daemon for what it manages. |
| **`wjtestd`** | The daemon: one per computer. It owns the machines, images, containers and leases, runs long jobs (building images, starting VMs), keeps the records of runs, serves the web UI, and talks to other computers' daemons. Commands start it when they need it. |
| **The web UI** | The console, served by `wjtestd` at `http://127.0.0.1:7310`: machines, containers, real computers, runs, activity, live screens. `wjtest ui` opens it. |
| **The tray** | A small icon that starts and stops the daemon, opens the UI, lists your leases, and tells you when jobs and runs end. |
| **The widget** | A small panel on the desktop: who tests what on this computer, its load, and the other computers you use. |
| **The guest agent** | Python files wjtest copies in next to your checks. They let your checks find windows, focus, move and resize them, take screenshots and compare images, on X11, KDE and GNOME on Wayland, wlroots desktops (labwc), Windows and macOS. |
| **`wjtest mcp`** | The same commands as tools for an AI agent. See [AI agents](agents.md). |

### Who does what

The split is deliberate:

- **The CLI runs your tests.** `test`, `deploy`, `check`, `task` and `run` run in your
  terminal, in your project's directory. Their output is in your terminal, and their results
  go into your project (in `.wjtest/`). Ctrl+C stops them.
- **The daemon looks after the machines.** It never reads your `wjtest.toml` and never keeps
  your source or results. It builds images, starts and stops machines, hands out leases, and
  keeps a record of each run and its log so the UI can show it.
- **While a test uses a VM, the CLI holds it** through the daemon: nothing else can use it at
  the same time, and the UI shows who is testing what.

This is also why a shared node never needs your project: your CLI copies the source straight
into the VM you leased (through the daemon's relay), and copies the results straight back.

## How a machine's disk is built

A machine's disk is a stack of layers. Each layer keeps only what changed from the one below,
so many VMs and projects share the same bottom layers:

```
  ┌──────────────────────────────┐   per VM, thrown away on release (or kept)
  │  instance overlay            │◄─ what the VM writes
  ├──────────────────────────────┤
  │  project layer (optional)    │◄─ one project's build dependencies   ([prepare])
  ├──────────────────────────────┤
  │  setup layer                 │◄─ wjtest's part: the tester user, SSH, the agent's needs
  ├──────────────────────────────┤
  │  base layer                  │◄─ the OS and its desktop, installed unattended
  └──────────────────────────────┘
        a layer never changes once it's built; a new build is a new version
```

[Machines, images and layers](machines.md) explains versions, updates and clean-up.

## Words used throughout

| Word | Meaning |
|---|---|
| **Machine** | Something you can test on, added by you: `debian-13-xfce`, `windows-11`, `macos-15`, or a real computer such as `this-<hostname>`. |
| **Blueprint** | What a machine (or a container target) is made from: its download, how wjtest gets in, its packages, its desktops, optional scripts. wjtest comes with many; you can write your own. |
| **Image** | The built disks of a machine, versioned. Shared by every project that tests on the machine. |
| **Layer** | One level of an image, storing only its differences from the level below (see above). |
| **Instance**, **VM** | A running (or stopped) machine made from an image. It writes to its own thin overlay, so the image underneath stays clean. |
| **The default VM** | The VM you get when you use a machine's bare name (`wjtest vm up debian-13-xfce`): kept until you discard it, and opens in a window. |
| **Lease** | Exclusive use of an instance for a while. `wjtest lease <machine>` gives you a fresh instance, headless, deleted when you release it or stop using it. |
| **Hold** | A test's claim on an instance while it deploys, checks or runs a task. One at a time; it ends when the test does. |
| **Job** | Something the daemon does for you in the background: building an image, starting or stopping a VM, building a container image. |
| **Run** | One command on one target, recorded: its output, state and result, on the UI's Activity page. `deploy`, `check`, `task` and `wjtest run` all make runs. |
| **Container target** | A desktop in a container image, named `<distribution>-<desktop>` (`debian-13-xfce`), with short aliases (`xfce`) you can change. |
| **Physical machine** | A real computer used as a machine: tests run on it directly, over SSH (or locally, for this computer). |
| **Node** | Any computer running `wjtestd`. Yours is one. A shared node is one other people use too. |
| **Ref** | How you name an instance: `debian-13-xfce` (its default VM), `debian-13-xfce/l-1a2b3c` (a leased one), `lab1/debian-13-xfce/l-1a2b3c` (one on the node `lab1`). |

## How a check gets to a VM

Here is what happens during `wjtest check debian-13-xfce/l-1a2b3c`:

```
  your terminal                    wjtestd                        the VM
  ─────────────                    ───────                        ──────
  find wjtest.toml
  hold the VM, record a run ──────►  hold ✓  run r-… started
  build the check bundle
  (your checks + guest agent)
  copy it in over SSH ════════════►  relay ═══════════════════►  /checks
  run run.py in the session ══════►  relay ═══════════════════►  your checks drive the app,
                                                                  take screenshots
  copy results back ◄═════════════   relay ◄═══════════════════  results.json, *.png
  + a screenshot from outside ────►  screenshot
  end the hold and the run ───────►  hold ✗  run r-… done
  write the report
  (.wjtest/runs/…/wjtest-report.pdf)
```

In words:

1. The CLI finds your project's `wjtest.toml` (in the current directory or a parent).
2. It asks `wjtestd` to **hold** the instance, and records a **run** for the check.
3. It builds the *check bundle*: your checks directory plus wjtest's guest agent, in
   `.wjtest/bundle/checks/`.
4. It copies the bundle into the VM over SSH. SSH goes through the daemon's relay
   (`wjtest relay` as SSH's `ProxyCommand`), so the same works for a VM on another computer.
5. It runs your `run.py` in the VM's desktop session, with the driver for that desktop
   (`x11`, `kwin`, `gnome`, `labwc`, `win32` or `macos`).
6. It copies the results (`results.json`, screenshots) back into
   `.wjtest/runs/<run>/<machine>/`, adds a screenshot of the whole screen taken from outside
   the VM, ends the hold and the run, and writes [the report](reports.md):
   `wjtest-report.pdf` and `.html`.

Meanwhile the UI shows the check's progress on the VM's row and its live output on the
Activity page, and, if you open it, the VM's screen.

## Where things live

```
  your project/                     ~/.local/share/wjtest/  (WJTEST_HOME)
  ├─ wjtest.toml                    ├─ downloads, images, layers
  ├─ checks/                        ├─ instances (the VMs' overlays)
  └─ .wjtest/                       ├─ keys
     ├─ bundle/                     └─ state/  (the daemon's)
     └─ runs/  results, reports
                                    ~/.config/wjtest/  (WJTEST_CONFIG)
                                    ├─ config.toml
                                    ├─ machines/   the machines you added
                                    └─ blueprints/ your own blueprints
```

[Configuration](configuration.md) has the full layout.
