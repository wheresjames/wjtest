# Command reference

Every `wjtest` command, grouped by what it's for. `wjtest help --all` prints the same list,
`wjtest help <command>` one command.

**`--json`** on any command, **`--dry-run`** on one that deletes or stops, **`--detach`** on one
that takes a while, and the exit statuses are explained in [AI agents](agents.md#--json): they
serve scripts as well as agents.

**Options are written out in full**: `--keep-failed`, not `--keep`. A shortened option is an error.

**Refs.** `<ref>` names an instance: `<machine>` (its default VM), `<machine>/<name>` (a
leased or named VM), or `<node>/<machine>[/<name>]` on another computer. `<machine>` is a
machine's name.

**`--local`**, before any command, runs it without wjtestd: no holds, no jobs, no run
records.

## Any project, no wjtest.toml needed

| Command | Does |
|---|---|
| `run --on T[,T...] [options] -- '<command>'` | Run a command on this host, in a container (a target or `image:<ref>`), or on a machine (a fresh lease) or instance; recorded. See [Runs](runs.md). |
| `run <recipe> [options]` | Run a saved recipe. `--save NAME` saves one. |
| `runs [--all]` | Recent runs. |
| `runs show\|log [-f]\|stop\|again\|discard\|commit\|rm <run>` | One run. |
| `runs recipes` | The saved recipes. |
| `recipes [list]` / `recipes add URL [--name N]` / `recipes update\|remove N` / `recipes show R` | Recipes, pack repositories (run as `N:<recipe>`) and templates; see [Runs](runs.md#packs-templates-and-project-files). |
| `shell <run>` | A shell in what a run kept. |
| `term --on T [--keep] [--desktop] [--copy\|--map\|--no-map] [--root] [-- command]` | A shell in a container (a target, or an image such as `debian:13`) with this folder mapped in at the same path (`--copy`: a copy; `--no-map`: none; an AI agent: only with `--map` or `--copy`). `--desktop`: its desktop too. See [Containers](containers.md#a-terminal-in-a-container). |
| `term --on VM [--copy\|--map [nfs\|webdav\|sync]\|--no-map] [--keep] [--x11] [-- command]` | A shell in a fresh VM in this folder (`--no-map`: without it); `VM/<name>`: a named VM, kept and come back to; `--map`: how a macOS VM has the folder; `--x11`: a Linux VM's programs open on this desktop. See [Machines](machines.md#a-terminal-in-a-vm). |
| `term --on <node> [--map\|--copy] [--shell S] [-- command]` | A shell on a node's computer itself, in its user's home; `--map`: in this folder, mapped there (sshfs on the node); `--copy`: in a copy; `[project] exclude` left out. See [Sharing](sharing.md#a-shell-on-a-node). |
| `term --on <env>@host [--shell S] [-- command]` | A shell here, in this folder, with an environment's tools only (built in wjtest's store when missing). See [Containers](containers.md#on-this-computer-wjtest-hostenv). |
| `registry status\|start\|stop\|clean` | The Docker Hub mirror VMs pull through. |

## A project's tests

Run in the project's directory; results go into `<project>/.wjtest/`.

| Command | Does |
|---|---|
| `android seen` · `android add NAME SERIAL [--no-awake] [--no-tidy]` · `android set NAME` · `android remove NAME` | A phone or tablet plugged into this computer: what wjtest's adb sees, joined as `host/NAME` (`android@host/NAME` in `[targets]`), its settings, forgotten. A run holds it alone and removes the apps it installed. |
| `test [target... \| --all \| --containers \| --vms] [--only C1,C4] [--repeat N]` | The project's checks on its targets: the ones picked from `[targets]`'s list, every one (`--all`), only its containers or machines, or those named ( `docker:`, `vm:` say which): the containers side by side (built, then checked; `--watch`, `--rebuild`), then the machines one after another (lease, deploy, check, release; `--keep-failed`, `--auto`, `--node N`, `--emulated`), then the Android devices (`--node N` places them too). One run, one `summary.md`, one report. |
| `deploy <ref>` | Copy the project in, build, install. |
| `check <ref> [--only C1,C4] [--repeat N]` | The project's checks in a running instance that is held; `--repeat N` runs them N times, as one result. |
| `task [--lease] <name> <ref> [args...]` | A `[tasks.<name>]` from `wjtest.toml`, on a running instance; `--lease`: on a fresh lease of the machine, deployed first and released after. |
| `prepare <machine> [--force]` | Build the project's layer on a machine. |
| `targets` | `[targets]`: which machines are added, built and prepared. |

## Groups

Several instances of an application on one network, in containers. See [Groups](groups.md).

| Command | Does |
|---|---|
| `group up [name] [options] [-- command]` | Install the project once, start the nodes, wait until they are ready. Options replace what `[groups.<name>]` says: `--count`, `--env NAME=VALUE`, `--on`, `--packages`, `--install`, `--port`, `--ready`, `--ready-timeout`, `--in-order`, `--memory`, `--root`, `--no-src`, `--name`, `--network N`, `--across A,B`, `--per-computer N`. |
| `group test [name] [--steps S] [--timeout T] [--keep-failed] [--repeat N]` | A fresh group, its test, its logs; the group removed. |
| `group ps` | The groups that are up, their nodes and the faults in force. |
| `group logs <group>[/nodes] [-f] [--tail N]` | What the nodes write, merged in order of time. |
| `group exec <group>[/nodes] [--root] [-- command]` | A command in a node, or in several; without one, a shell in a node. |
| `group stop\|kill\|start\|pause\|resume <group>[/nodes]` | The nodes: `2`, `2,3`, `1-3` or `all`. |
| `group netdown\|netup <group>/<nodes>` | Cut nodes off the network, and end it. |
| `group split <group> 1 2,3` / `group heal <group>` | Separate nodes from each other, and end it. |
| `group net <group>/<nodes> delay=200ms loss=5%` / `... ok` | A bad connection (`delay`, `jitter`, `loss`, `corrupt`, `duplicate`, `rate`), and its end. |
| `group do <group> '<steps>'` | Several of these in turn, with `sleep`, `ready`, `exec` and `until`. |
| `group down <group>` / `group down --all` | Remove a group, or all of them. |

## Networks

Groups and other containers that find each other by name. See [Networks](networks.md).

| Command | Does |
|---|---|
| `network up [name] [--internal]` | Make a network; with `[networks.<name>]`, start its groups in order. `--internal`: no way out. |
| `group up ... --network N` | Start a group on it. |
| `term --on <target> --network N [--as NAME]` / `run --on <target> --network N [--as NAME]` | A shell or a run on it, in a container or a Linux VM. |
| `lease <machine> --network N [--as NAME]` | A Linux VM on it, of this computer or another (`lab1/<machine>`). |
| `network test [name] [--steps S] [--timeout T] [--keep-failed] [--repeat N]` | Fresh groups, the test across them, its logs; everything removed. |
| `network ps [name]` | The networks that are up, who is on them and the faults in force. |
| `network logs <network>[/names] [-f] [--tail N]` | What its groups' nodes write, merged in order of time. |
| `network stop\|kill\|start\|pause\|resume <network>/<names>` | Nodes of its groups: `db`, `app1,app2`, `app` (all of a group) or `all`. |
| `network netdown\|netup <network>/<names>` | Cut members off, and end it. |
| `network split <network> db,app1 app2` / `network heal <network>` | Separate members from each other, and end it. |
| `network net <network>/<names> delay=200ms loss=5%` / `... ok` | A bad connection, and its end. |
| `network do <network> '<steps>'` | Several of these in turn, with `sleep`, `ready`, `exec` and `until`. |
| `network down <network>` / `network down --all` | Remove a network and its groups; disconnect what else is on it. |

## Machines

| Command | Does |
|---|---|
| `machine available` | What can be added. |
| `machine add <blueprint> [--desktop D\|console] [--name N] [--memory 6G] [--disk 40G] [--cpus N] [--arch A] [--no-build]` | Define a machine and build it. |
| `machine add custom --name N --image URL --family apt\|dnf --desktop-packages "..." --dm DM [--x11 S] [--wayland S]` | A machine from a cloud image without a blueprint. |
| `machine list [--node N]` | Defined machines, built or not; with `--node`, another computer's (read-only), and whether a lease could start there now. |
| `machine show <name>` | One machine in detail. |
| `machine password <name> [computer\|default\|random\|own]` / `machine password --computer [default\|random\|own]` | tester's password on a machine, or a new choice for it or for this computer's machines, set by its next setup (`vm setup`). See [Machines](machines.md#sign-in-testers-password). |
| `machine alias <machine> <name>...` / `machine unalias <name>...` / `machine aliases` | Short names for a machine; take one away; each machine's. See [Machines](machines.md#aliases). |
| `machine remove <name> [--images]` | Remove its definition (and its images, layers and VMs). |
| `image list` | Image versions and layers. |
| `image gc [--dry-run]` | Remove what nothing uses. |
| `image rm <machine> <version> [--with]` | Delete a version that isn't current. |
| `image push <node> <machine> [--version V] [--current\|--not-current] [--replace-key] [--no-compress] [--abort]` | Copy a built image to a node this computer has control of (resumable, checked). See [Sharing](sharing.md#giving-a-node-images). |
| `image pull <node> <machine> [--version V]` | Copy a node's built image here: `copy image <machine> --from <node>`. |
| `copy image\|layer\|vm\|docker <ref> [--from C] [--to C] [--as NAME] [--current\|--not-current] [--replace-key] [--no-compress] [--abort]` | Copy an image (`<machine>[@V]`), a layer (`<machine>/<layer>`), a kept VM (`<machine>/<vm>`) or a Docker tools layer or saved container between this computer and its nodes, or node to node; what it stands on goes first. See [Sharing](sharing.md#copying-layers-vms-and-docker-images). |

## Blueprints

| Command | Does |
|---|---|
| `blueprint list` | Built-in and custom blueprints, and which machines use them. |
| `blueprint show <name>` | The resolved manifest and its files. |
| `blueprint preview <name> [--desktop D]` | The settings, staged files and cloud-init a build would use. |
| `blueprint copy <name> <dir>` | A copy as files to edit. |
| `blueprint save <dir> [--name N]` | Save a directory as a custom blueprint. |
| `blueprint delete <name>` | Delete a custom blueprint. |
| `blueprint export <name> [--to DIR]` | Write `<name>-<version>.wjbp.tar.gz`. |
| `blueprint import <file\|url\|git[#path]> [--name N] [--yes]` | Review and save one. |
| `blueprint updates <name>` | Check where an imported one came from for a newer version. |
| `blueprint verify <name> [--desktop D] [--keep]` | Build a throwaway machine from it and run wjtest's guest checks. |

## VMs and leases

| Command | Does |
|---|---|
| `vm create <machine>` | Build the machine's first image version. |
| `vm update <machine>` | A new version, base and setup. |
| `vm setup <machine>` | A new version with a fresh setup on the current base. |
| `vm make-current <machine> [version]` | Make another finished version current. |
| `vm rm <machine>` | Delete the machine's images and VMs. |
| `vm up <ref>` | Start it. `--no-prepare`, `--layer KEY`. |
| `vm up <machine>/<name> --on <layer> [--keep\|--read-only]` | A named VM on any layer. |
| `vm up <ref> --network N [--as NAME]` | Start a Linux VM on a [network](networks.md#vms). |
| `vm up <ref> --share DIR [--share-rw]` | Start it with a folder of this computer mapped in (virtiofs, needs `virtiofsd`; read-only unless `--share-rw`); `wjtest open <ref> --mount --dir D` mounts it there. Such a VM can't be suspended. |
| `vm down <ref>` | Clean shutdown. |
| `vm kill <ref>` | Stop at once. |
| `vm suspend <ref>` / `vm forget-state <ref>` | Save a kept VM's memory and stop it / drop the saved memory. |
| `vm reset <ref>` | Throw away what it wrote. |
| `vm discard <ref>` | Delete a stopped VM. |
| `vm session <machine> x11\|wayland` | The session for the next login. |
| `vm appearance <ref>` | Apply the machine's theme and background to a running VM now (also done at every start). |
| `vm tools-update <ref>` | Install the current wjtest tools again. |
| `vm list` | Machines, versions, VMs, evaluation expiry. |
| `lease <machine> [--display D] [--no-wait] [--idle MIN] [--no-prepare] [--on LAYER] [--node N] [--auto] [--emulated] [--network N [--as NAME]]` | A fresh instance, held until released or idle. `--network`: a Linux VM on a [network](networks.md#vms) or a group's. |
| `leases [--all]` | Who holds what, what waits, time left. |
| `release <lease\|ref> [--force]` | Stop and delete a leased instance. |
| `extend <lease\|ref>` | Once: 8 more hours. |
| `jobs [--all]`, `job <id>`, `cancel <id>` | What wjtestd runs; follow one; stop one. |

`--force` on `down`, `kill`, `reset`, `discard`, `session` and `rm` acts even while a test
holds the instance.

## The workbench and disks

| Command | Does |
|---|---|
| `vm save-layer <ref> <name> [--note T] [--continue]` | Shut it down and make it a saved layer. |
| `vm checkpoint <ref> <name> [--note T]` | A running VM's writes so far as a saved layer. |
| `vm keep <ref> on\|off` | Keep a VM until discarded, or make it temporary. |
| `vm port <ref> [list \| add <port> [<port here>] \| on\|off\|rm <port> \| network on\|off]` | A VM's ports opened on this computer ([the Ports tab](vms.md#the-ports-tab)). |
| `layer list [<machine>]` | Project and saved layers. |
| `layer note\|expires\|rm <machine> <name> [...]` | Describe, expire (`YYYY-MM-DD` or `never`) or delete a layer (`rm --with`). |
| `disk ls\|cat <machine> <disk> [path]` | Browse a disk's files, read-only. |
| `disk diff <machine> <disk> [<other>] [--files]` | What a disk changed. |
| `disk export <machine> <disk> [-o FILE] [--compress]` | The disk and all below it as one qcow2. |
| `disk get <machine> <disk> <path> [-o FILE]` | A folder as a `.zip` (or a file) out of a disk. |
| `progress <ref> [PERCENT] [STATUS...] \| --clear` | Progress shown in the UI. |
| `report [RUN] [--pdf] [--html] [--rebuild] [--theme T] [--print]` | Open a run's report (the latest by default), making it first for a run that has none. See [Reports](reports.md). |

## Using instances

| Command | Does |
|---|---|
| `ssh <ref> [-- command...]` | A shell, or one command (on macOS run by `/bin/sh`, as on Linux). |
| `cp [-r] <src> <dest>` | Copy files; one side is `<ref>:<path>`. |
| `shot <ref> [-o file.png]` | A screenshot. `--region`, `--window`, `--scale`, `--max-size`: part of it, or smaller. |
| `relay <ref>` | stdin/stdout to the instance's SSH, for `ssh -o ProxyCommand`. |
| `windows <ref>`, `elements <ref>`, `find <ref> TEXT` | The open windows; its buttons, fields and menus; where TEXT is. See [Using VMs](vms.md#driving-its-screen-from-the-command-line). |
| `click <ref> X Y \| --on TEXT`, `type <ref> TEXT`, `key <ref> KEY...` | Click, type and press keys on its screen. |
| `wait <ref> --still [S] \| --change \| --window T \| --gone T` | Wait until its screen is like that. |
| `compare A.png B.png [--out F]` | How two pictures differ, and where. |
| `wait <id> [--timeout S]` | Until a background command (`b-…`), a job or a run has ended: its result and exit status (75: not yet). |
| `open <ref> --git URL [--ref R] [--dir D]` | Clone a repository into a running VM (`~/<its name>` by default; git installed first if it isn't there). What the UI's Start does for **Open in a terminal**. |
| `open <ref> --url URL` | Open a web page in a running VM's browser, once its desktop has started. |
| `open <ref> --file PATH\|URL [--name N] [--dir D]` | Copy a file or folder in (a file: to `~/Downloads`; a link: fetched by the VM, or here when its network is blocked). |
| `open <ref> --file … --install` | And install it (Linux: its package manager; an AppImage started), or start its installer on the desktop (Windows, macOS). |
| `open <ref> --file … --show` | And open it with the desktop's own app. |
| `open <ref> --file … --install --check` | Install it with nobody at the screen and check it: a run with a report (copied in, installed, what it added, its launcher, it starts). |
| `open <ref> --mount --dir D [--read-only]` | Mount the folder the VM was started with (`vm up --share`) at `D`. |
| `open container:<name> …` | The same in a running container (under `/work`): `--git`, `--file`, `--mount`. |

## Containers

| Command | Does |
|---|---|
| `container list` | The targets, built or not. |
| `container build\|setup\|update\|rm [target...]` | Build, rebuild the setup, rebuild both, remove. |
| `container tree [target...]` | Each target's bases, setups and project images. |
| `container make-current <target> <setup-id>` | An older setup and its base become current. |
| `container rm-image <target> <id>` | Remove an older base or setup, with what's on it. |
| `container tools <name> <toolset>... [--packages "a b"] [--env ENV]` | A tools layer on a target's setup (or on any name); `--env` keeps it as this computer's `[envs.ENV]`, named ENV. |
| `container tools --list \| --update KEY \| --rebuild KEY \| --rm KEY` | The tools layers; one built again; one on the current setup; one removed. |
| `container port <container> [list \| add <port> [<port here>] \| on\|off\|rm <port> \| network on\|off]` | A container's ports opened on this computer ([its Ports tab](containers.md#a-containers-ports)). |
| `container save <container> [--alias NAME]` | A container saved as a layer, checked by wjtest's session check. |
| `container ps [--all]` | wjtest's running containers (`--all`: stopped ones too). |
| `container stop <container>` | Stop and remove a running container. |
| `container alias <target> <name>...` / `container unalias <name>...` / `container aliases` | Short names for a target; take one away; each target's. |
| `env list \| set <name> [toolset...] [--packages "a b"] [--on TARGET]` | This computer's environments (`[envs]` in `config.toml`). |
| `env on\|off <name> <target> \| rename <name> <new> \| rm <name>` | Put one on an image or VM, or take it off; rename; remove. |
| `hostenv [list] \| build <env> [toolset...] \| build --toolsets T... \| run <env> -- <cmd> \| keep <name> [--off] \| gc [--dry-run]` | Environments on this computer: an environment's toolsets from conda-forge in a folder of wjtest's, built once and reused; a command in one; the unused ones removed ([Containers](containers.md#on-this-computer-wjtest-hostenv)). |
| `hostenv rm <name>... \| rm --all \| clean` | Remove them (built again when next asked for); clean micromamba's package cache. |
| `toolset [list [--custom]] \| show <id> \| add <id> --from FILE.toml [--script FILE]... \| review <id> [--yes] \| remove <id>` | The toolsets environments are made of: wjtest's and this computer's own, reviewed before one is built here ([Containers](containers.md#a-computers-own-toolsets)). |
| `alias list \| set <name> <value> \| rm <name> \| log [name]` | Custom names: a target, a machine, or a layer (`env:<env>@<target>`, `layer:<key>`, `image:<id>`); every change logged. |

## Physical machines

| Command | Does |
|---|---|
| `physical enable [--name N] [--ssh]` | This computer as a test machine. |
| `physical disable [--name N] [--force]` | Undo it. |
| `physical script linux\|macos\|windows [--from ADDR,...\|any]` | What to run once on another computer. |
| `physical add <name> <user>@<host>[:port] [--key F] [--os O] [--arch A] [--desc T]` | Add another computer. |
| `physical remove <name> [--force]` | Remove one. |
| `physical list`, `physical test <name>`, `physical setup <name>`, `physical key` | List; check access and what checks lack; set up again; print the key. |
| `physical widget <name> [install [--pip]\|uninstall\|status]` | The desktop widget on that computer, which has no wjtest: who tests it from here, and its load. See [Physical machines](physical-machines.md#the-widget-there). |
| `physical share <name> <computer>...` / `physical share <name> --off` | Let these paired computers lease it from their computers, through the node; or nobody else again. See [Physical machines](physical-machines.md#sharing-one-through-a-node). |

## Sharing and nodes

| Command | Does |
|---|---|
| `share [on\|off\|status]` | Remote access to this computer (port 7311). |
| `share visible [<time>\|off] [--node N]` | Visible for 10 minutes (or `90s`, `30m`, `1h`): found by scans, and requests to pair are taken; ends once one is paired. See [Sharing](sharing.md#pairing). |
| `scan` | The computers visible on this network. |
| `pair <host> [--name N] [--no-wait]` | Pair with a visible node: it's allowed there after comparing the 6-digit code shown here. A node with this computer paired already is added again at once. |
| `pair <pairing code> [--name N]`, `node add [<name>] <pairing code>` | Pair with a code made on the node: at once. |
| `node list`, `node rm <name>` | The nodes this computer uses. |
| `node update <name> [--now] [--no-wait]` | Send this computer's wjtest to a node this computer has control of. It checks it, switches to it when nothing runs there (`--now`: at once), and starts again. See [Updating a node](sharing.md#updating-a-node). |
| `id [--cert]` | This computer's certificate fingerprint (or the certificate, in one line). |
| `cert rotate` | A new key and certificate. |
| `locations [MACHINE...]` | This computer and the remote ones, with free memory, slots and what's built. |
| `locations order NAME...` | Set the preferred order (`local` is this computer). |
| `where MACHINE... [--emulated]` | Where each would run now, and why. |
| `lan [on\|off\|status] [--port N]` | The UI on the local network. |
| `pair` | A one-time QR code to pair a device. |
| `screen [status]`, `screen password [<pw>\|-] [--clear] [--node N]`, `screen policy admins\|users\|off` | This computer's own screen in the UI. |

On a node (`--node N` does it on node N, which this computer has control of):

| Command | Does |
|---|---|
| `paired` | Requests to pair waiting (each with its 6-digit code), and the paired computers with what each may do. |
| `paired allow <id> [--control] [--name N]`, `paired deny <id>` | Allow a request after comparing its code (test; with control too), or refuse it. |
| `paired set <name> [--test\|--no-test] [--control\|--no-control]` | What a paired computer may do. Control includes test; neither pauses it. |
| `paired rename <name> <new>`, `paired unpair <name>` | Rename one; unpair one (cut off at once). |
| `paired code [--control] [--address A]` | A one-time pairing code, valid 15 minutes, for `wjtest pair <code>`. |
| `paired set <name> [--vms N] [--kept N] [--kept-gb N]` | Its own limits instead of the defaults (0: no limit; `default` clears one). |
| `settings [<key> [<value> \| --reset]]` | This computer's limits and policies, as Settings › System › Limits and Access › Policies show them. Values are in the unit shown. |
| `node install [--listen ADDR] [--name N] [--print] [--screen] [--password PW\|-]` | Run this computer as a dedicated node. |
| `node uninstall [--purge]` | Undo it (macOS). |

## AI agents

| Command | Does |
|---|---|
| `agent-info [--write FILE]` | A guide for an AI agent, and what's on this computer; `--write` puts it in AGENTS.md, CLAUDE.md or a skill. |
| `agent status` | What agents may do here, their limits, what they made. |
| `agent allow\|deny <what>... [--for 30m]` | Let agents do more (`others`, `change`, `keep`, `screen`, `admin`), or take it back. |
| `agent limits [--vms N] [--containers N] [--hours H]` | How many an agent may have at once, and for how long. |
| `agent requests` | Agents' requests waiting for an answer. |
| `agent grant <q-id> [--for 1h]`, `agent refuse <q-id>` | Answer one. |
| `agent wait <q-id>` | For an agent: wait for the answer (0 allowed, 77 refused, 75 not yet). |
| `agent cleanup [--agent NAME]` | End what agents have running. |

## wjtest itself

| Command | Does |
|---|---|
| `doctor` | What's installed, KVM access, disk space; on a node, network exposure. |
| `doctor install qemu\|docker` | macOS: install QEMU, or Colima and Docker, with Homebrew. |
| `ui [--print] [--sign-out]` | Open the web UI (starts wjtestd). `--print`: its link instead (in an AI agent's terminal, a session of the agent's own). `--sign-out` ends every browser's session. |
| `mcp` | wjtest as an MCP server on stdin and stdout, for an AI agent. See [AI agents](agents.md#mcp). |
| `tray [install\|uninstall]` | The tray icon; start it at login. |
| `widget [install\|uninstall]` | The desktop widget: who tests what here, the load, the lab; start it at login. See [The widget](web-ui.md#the-widget). |
| `daemon run\|start\|stop\|status` | wjtestd itself. |
| `service install\|uninstall` | wjtestd as a user service. |
| `storage` | Disk use of `WJTEST_HOME`. |
| `clean [--all]` | Remove downloads (`--all`: the container images too). |
| `dev reload [--no-reinstall] [--no-tray] [--force]` | After changing wjtest: reinstall, restart the service, the tray and the widget. Refused while tests or leases are active, unless `--force`. |
| `dev lab up\|check\|update\|status\|down` | A lab of nodes in this computer's VMs. |
