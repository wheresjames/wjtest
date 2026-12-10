# wjtest

**Run and check your desktop app on other desktops, from your own computer.**

Does it build on Fedora? Does it start on GNOME on Wayland? Does the installer work on
Windows 11? Does the window remember its size on macOS? wjtest gives you those desktops
(in containers, in virtual machines, or on real computers) and one simple way to build, run
and check your app on all of them, with a report at the end.

![A container's live desktop in wjtest's web UI](docs/images/live-desktop.png)

## What you get

- **Linux desktops in containers.** Xfce, KDE, GNOME, Cinnamon, i3, sway and more, on
  Debian, Ubuntu, Fedora, Arch, openSUSE and Alpine. They start in seconds and run side by side.
- **Real installed systems in VMs.** Linux, Windows 11 and macOS, built for you
  unattended. Each test gets a fresh copy in a moment, thanks to layered disks.
- **Real computers too.** This one, a lab PC or a Raspberry Pi, for real GPUs and real
  hardware.
- **Your checks, your way.** Run your existing test command and get a report from its
  results. Or write a small Python check runner that finds windows, clicks, takes screenshots
  and compares them, on X11, Wayland, Windows and macOS alike.
- **A report every time.** HTML and PDF, with every target's verdict, screenshots, test
  results, network activity and output, ready to pass on.
- **A web console.** Watch any screen live, take over the keyboard and mouse, open a
  terminal, follow runs as they happen, and manage machines, all in your browser.
- **Share machines.** Pair computers securely (no passwords, no accounts) and use each
  other's VMs as if they were yours.
- **Made for AI agents too.** `wjtest mcp` gives agents such as Claude Code the same
  tools, under rules you set, and they ask you before doing anything they aren't allowed to.

## Quickstart

### 1. Install

On Linux (Raspberry Pi and WSL included) or macOS:

```sh
curl -LsSf https://raw.githubusercontent.com/wheresjames/wjtest/master/tools/install.sh | sh
```

On macOS, with [Homebrew](https://brew.sh) (it brings QEMU, swtpm, xorriso and rsync too):

```sh
brew install wheresjames/tap/wjtest
```

On Windows, in PowerShell:

```powershell
irm https://raw.githubusercontent.com/wheresjames/wjtest/master/tools/install.ps1 | iex
```

It installs for your user only and needs no admin rights. Then ask wjtest what's missing:

```sh
wjtest doctor
```

It names the packages to install for containers (Docker or Podman) and VMs (QEMU). You only
need what you want to use. [Installing](docs/installing.md) has the details for each system.

### 2. Run something on another desktop

From any project folder, no setup needed:

```sh
cd ~/myproject
wjtest run --on debian-13-xfce -- 'make && make test'
```

wjtest builds the Debian 13 Xfce container image the first time (a few minutes), copies your
source in, runs the command, and records everything. Try several at once:

```sh
wjtest run --on debian-13-xfce,fedora-45-xfce,arch-xfce -- 'make test'
```

### 3. Open the console

```sh
wjtest ui
```

Your machines, what's running, the history of every run, live screens. A small tray icon
keeps you posted on what's happening.

![The Machines page](docs/images/machines.png)

### 4. Add a real VM

```sh
wjtest machine available                       # what can be added
wjtest machine add debian-13 --desktop xfce    # built unattended, 20-40 minutes
wjtest vm up debian-13-xfce                    # boots in a window, with sound
```

Then use it from your terminal:

```sh
wjtest ssh debian-13-xfce                      # a shell
wjtest shot debian-13-xfce                     # a screenshot
wjtest lease debian-13-xfce                    # a fresh, throwaway copy for a test
```

Windows 11 is `wjtest machine add windows-11`, and on an Apple silicon Mac,
`wjtest machine add macos-15`.

### 5. Test your project everywhere

Put a `wjtest.toml` in your project to say how to build and check it:

```toml
[project]
name = "myapp"

[targets]
vms = ["debian-13-xfce", "fedora-45-kde"]

[deploy.linux]
command = "cd myapp-src && cmake -B build && cmake --build build && sudo cmake --install build"

[check.linux]
command = "cd ~/myapp-src && ctest --test-dir build --output-junit junit.xml"
reports = ["~/myapp-src/build/junit.xml"]
```

Then one command tests it on every target, each on a fresh lease (deploy, check, release):

```sh
wjtest test --all
```

and ends with a report:

![A run's report](docs/images/report.png)

Containers can be targets too, side by side, and your checks can drive the app's windows
themselves: [Projects](docs/projects.md) and [Writing checks](docs/checks.md) show how.
[First steps](docs/first-steps.md) walks through all of this in more detail.

## A few more things it does

**Start from the browser.** Paste a repository's link into Start and wjtest reads the project:
its `wjtest.toml`, its GitHub Actions jobs, its build files. Tick the steps you want and pick
the machines. It comes with over 25 example projects to try.

![Start, with an example project](docs/images/start.png)

**Drive a desktop from the command line.** Find a button by its name, click it, type, and wait
for the screen to settle, with no viewer needed:

```sh
wjtest click debian-13-xfce --on "Save"
wjtest type debian-13-xfce "hello" --enter
wjtest wait debian-13-xfce --still 2 --shot after.png
```

**Experiment safely.** The [workbench](docs/workbench.md) starts a VM on any layer, lets you
change it by hand, and saves the result as a new layer to come back to. Nothing underneath
ever changes.

**Keep AI agents in check.** An agent gets its own limits (3 VMs, 2 hours each, by default),
can only stop what it made, and asks you before doing more. You answer in the UI, the tray or
a terminal, and can look back at every screen it saw and every click it made.

![The AI agents page](docs/images/agents.png)

## Learn more

The [documentation](docs/README.md) covers everything in depth. Good places to start:

| | |
|---|---|
| [Overview](docs/overview.md) | How the pieces fit together, and the words wjtest uses |
| [Projects and wjtest.toml](docs/projects.md) | How a project tells wjtest how to build and check it |
| [Writing checks](docs/checks.md) | Check runners, window drivers, screenshots, results |
| [Runs](docs/runs.md) | Any command on any target, recipes and examples |
| [Machines](docs/machines.md) and [VMs](docs/vms.md) | Adding machines, leases, screens, layers |
| [Sharing and nodes](docs/sharing.md) | Using other computers' machines |
| [AI agents](docs/agents.md) | The MCP server, rules and requests |
| [Command reference](docs/commands.md) | Every command |

## License

MIT. See [LICENSE](LICENSE).
