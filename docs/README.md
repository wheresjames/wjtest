# wjtest documentation

wjtest runs and checks desktop applications on other desktops: Linux desktops in containers;
Linux, Windows and macOS in virtual machines; and real computers. You work from your own
computer, in your project's directory, with one command line tool and a web console. When you
need more machines than your own computer can run, you add a shared test machine (a *node*)
and use its machines the same way.

```
                         ┌──────────────── you ────────────────┐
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

Then pick your path:

```
  "I want to test my app on many desktops"   ──► Projects ──► Writing checks ──► Containers
  "I just want to build/test on another OS"  ──► Runs
  "I want a clean Windows/macOS to poke at"  ──► Machines ──► Using VMs ──► The workbench
  "I have spare computers"                   ──► Physical machines, Sharing and nodes
  "My AI agent should do this"               ──► AI agents
```

## Testing a project

- [Projects and wjtest.toml](projects.md): how a project tells wjtest how to build, deploy
  and check it.
- [Writing checks](checks.md): the check runner, the guest agent, drivers, screenshots,
  progress and results.
- [Containers](containers.md): fast automated checks in desktop containers, and environments
  of build tools.
- [Runs](runs.md): `wjtest run`, any command on any target, recorded, with or without a
  `wjtest.toml`.
- [Suggest](suggest.md): what Start's **Plan** finds in a project, and how the steps you tick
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
  write, change and share your own.
- [Physical machines](physical-machines.md): tests on real computers (Linux, macOS, Windows,
  Raspberry Pi) instead of VMs.
- [macOS](macos.md): wjtest on a Mac, and macOS VMs.
- [Running a Mac as a test node](macos-node.md): setting a node Mac up, checking it after a
  restart, and what to do when its macOS VMs won't start or save.
- [wjtest on Windows](windows.md): wjtest with Windows' own Python, and what runs where.
- [Running a Windows computer as a test node](windows-node.md): a node inside WSL2 for VMs:
  WSL's settings, Windows' Hyper-V firewall, starting at boot, the Windows desktop as its
  Screen.

## AI agents

- [AI agents](agents.md): the guide for them, the MCP server, what they may do and how they
  ask you, `--json`, exit statuses, `--dry-run` and `--detach`.

## The service and its console

- [The daemon: wjtestd](daemon.md): leases, holds, jobs, the build queue, progress.
- [The web UI, the tray and the widget](web-ui.md): every page and what it does.
- [Sharing and nodes](sharing.md): sharing your machines, using someone else's, where tests
  run, the UI on your phone, the host's own screen.
- [Security](security.md): what wjtest protects, how, and what it doesn't.

## Reference

- [Configuration](configuration.md): `config.toml`, environment variables, and where wjtest
  keeps its files.
- [Command reference](commands.md): every command, grouped by what it's for.
- [Releasing wjtest](releasing.md): the release's files, checking them on fresh machines
  before pushing (`tools/release-check`), and publishing.
