# wjtest documentation

wjtest runs and checks desktop applications on other desktops: Linux desktops in containers;
Linux, Windows and macOS in virtual machines; and real computers. Work starts on the developer's
computer, in the project's directory, with one command line tool and a web console. When
more machines are needed than that computer can run, a shared test machine (a *node*) is added
and its machines are used the same way.

```
                         ┌─────────────── user ────────────────┐
                         │  wjtest (CLI)    web UI    tray/widget │
                         └──────────────────┬──────────────────┘
                                            │
                                      wjtestd (one per computer)
                 ┌──────────────┬───────────┼──────────────┬────────────────┐
             containers     Linux VMs    Windows VMs    macOS VMs     real computers
             (seconds)      (QEMU/KVM)   (QEMU/KVM)     (Apple Virt)  (over SSH)
                                            │
                                  other computers' wjtestd (nodes)
```

## Where to start

New to wjtest? Read these in order:

1. [Overview](overview.md): what the pieces are, how they fit together, and the words used
   throughout.
2. [Installing](installing.md): one script on Linux, macOS, Windows and a Raspberry Pi.
3. [First steps](first-steps.md): add a machine, start a VM, run a project's checks on it.

Then pick a path:

```
  Testing an application on many desktops    ──► Projects ──► Writing checks ──► Containers
  Building or testing on another OS          ──► Runs
  A clean Windows or macOS for exploration   ──► Machines ──► Using VMs ──► The workbench
  Spare computers as test machines           ──► Physical machines, Sharing and nodes
  An Android app on emulators and phones     ──► Android workflows ──► Android
  Work done by an AI agent                   ──► AI agents
```

## Testing a project

- [Tests and checks](tests.md): every test and check available, of a project's software and of
  wjtest itself, in one table: what each is, when to run it, and how.
- [Projects and wjtest.toml](projects.md): how a project tells wjtest how to build, deploy
  and check it.
- [Writing checks](checks.md): the check runner, the guest agent, drivers, screenshots,
  progress and results.
- [Containers](containers.md): fast automated checks in desktop containers, and environments
  of build tools.
- [Networks](networks.md): different groups, other containers and VMs that find each other by name, such as
  an application and its database, and tests across them
- [Groups](groups.md): several instances of an application on one network, for testing
  distributed applications: nodes stopped, cut off and separated, on one computer or several.
- [Runs](runs.md): `wjtest run`, any command on any target, recorded, with or without a
  `wjtest.toml`.
- [Suggest](suggest.md): what Start's **Plan** finds in a project, and how the ticked steps
  become the run.
- [Reports](reports.md): the report every run ends with, its PDF, its sections and branding,
  and the results format.

## Machines

- [Machines, images and layers](machines.md): adding machines, how their disks are built and
  versioned, updating and cleaning up.
- [Using VMs](vms.md): starting, stopping, leasing, SSH, screenshots, driving the screen from a
  terminal, displays, suspending.
- [The workbench](workbench.md): VMs on any layer, saved layers, checkpoints, and looking
  inside disks.
- [Blueprints](blueprints.md): what machines and container targets are made from, and how to
  write, change and share custom ones.
- [Physical machines](physical-machines.md): tests on real computers (Linux, macOS, Windows,
  Raspberry Pi) instead of VMs.
- [macOS](macos.md): wjtest on a Mac, and macOS VMs.
- [Running a Mac as a test node](macos-node.md): setting a node Mac up, checking it after a
  restart, and what to do when its macOS VMs won't start or save.
- [Android workflows](android.md): testing an Android app, situation by situation: an APK to
  look at, the everyday build-and-install loop, an existing build script, a node's device, the
  project's wjtest.toml, a repeatable check, several versions, a scripted test.
- [Android](mobile.md): Android devices on emulators in VMs, apps built and tried on them,
  and driving a device from a terminal or an agent.
- [wjtest on Windows](windows.md): wjtest with Windows' own Python, and what runs where.
- [Running a Windows computer as a test node](windows-node.md): a node inside WSL2 for VMs:
  WSL's settings, Windows' Hyper-V firewall, starting at boot, the Windows desktop as its
  Screen.

## AI agents

- [AI agents](agents.md): the guide for them, the MCP server, what they may do and how they
  ask the user, `--json`, exit statuses, `--dry-run` and `--detach`.

## The service and its console

- [The daemon: wjtestd](daemon.md): leases, holds, jobs, the build queue, progress.
- [The web UI, the tray and the widget](web-ui.md): every page and what it does.
- [Sharing and nodes](sharing.md): sharing machines, using someone else's, where tests
  run, the UI on a phone, the host's own screen.
- [Security](security.md): what wjtest protects, how, and what it doesn't.

## Reference

- [Configuration](configuration.md): `config.toml`, environment variables, and where wjtest
  keeps its files.
- [Command reference](commands.md): every command, grouped by what it's for.
- [Releasing wjtest](releasing.md): the release's files, checking them on fresh machines
  before pushing (`tools/release-check`), and publishing.
