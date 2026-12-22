# CHANGES

- `+` Added
- `-` Removed
- `!` Fixed
- `*` Changed

## 1.1.0

- `+` `wjtest check/test --repeat N`: N runs merged into one result, flaky checks named
- `+` `set_maximized` and `click(x, y)` in every driver; guest checks G10, G11
- `!` `$WJTEST_OUT` is the guest's real home on macOS, so its files come back
- `+` `[targets] local = false`: a project's checks only in VMs
- `+` `machine list --node N`; other computers' machines in agent-info and the MCP guide
- `+` macOS: `[prepare.macos] tcc` and `session_hooks`; `sound = true` machines
- `*` `wjtest ssh` on macOS runs the command in /bin/sh, as on Linux
- `+` `wjtest term` names the programs holding a folder it unmounts by force
- `+` A VM's last stop (when and why) is kept and shown
- `!` `wjtest term` on Linux and Windows VMs: files changed or removed here are seen at once
- `!` `wjtest term` on macOS: WebDAV write-backs never overwrite a file changed here
- `+` `wjtest term --map nfs|webdav|sync` for macOS VMs (nfs by default)
- `*` A macOS machine's Hardware tab: network access and sound
- `!` macOS: drags start a pixel at a time (G6)
- `!` X11 driver: move and resize no longer time out on a window already in place
- `*` Checks keep their output in logs/checks.log; a run without results.json is an ERROR
- `+` macOS: `[check.macos] app` is started in the session, with its log as on Linux
- `+` A failed check notes the focused window and the windows that appeared
- `+` Linux and Windows setup turn off update prompts and restart notices
- `!` Mac nodes keep their display awake, so macOS VMs save and resume

## 1.1.1

- `*` Mac tests do not block releases (GitHub's Mac runners are scarce)
- `+` Documentation

## 1.1.2

- `!` vcpkg libraries on a base that has the compiler (`base = "qt6-msvc"`)
- `!` The app wjtest starts is detached: once it quits it's gone, not a zombie
- `!` `--repeat` in containers starts the app again when a check quit it
- `!` A stopped or killed `wjtest run` leaves no VM leased
- `*` The homebrew toolset brings Apple's Command Line Tools on macOS
- `!` Homebrew packages on a level above Homebrew's own are installed; MSYS2's there are refused
- `!` `wjtest vm down` of a stopped VM no longer asks the user when an agent runs it
- `!` A run whose `.wjtest/` folder is removed while it runs goes on, with a warning
- `!` A command waiting at a password prompt is stopped after 15 s, saying what it asked

## 1.2.0

- `!` Windows run logs keep their line breaks
- `+` Right and middle clicks in every driver; guest check G12
- `*` `wjtest test` skips a target that never started, with the reason; exit 77 when one needs permission
- `+` `wjtest run --sudo` (`sudo = true`): passwordless sudo in containers
- `+` `wjtest task --lease`: a task on a fresh lease of a machine, deployed first
- `+` Layer builds say what a quiet machine is busy with
- `+` Merged environments: a warning when a stacked build would be quicker
- `*` `wjtest leases --all`, and commands on an ended lease, say when and why it ended
- `+` `wjtest run --check-formula`: a Homebrew formula checked on macOS targets
- `+` docs: OpenGL in macOS VMs is Apple's software renderer
- `*` Sound in macOS VMs: playback and recording work

## 1.2.1

- `!` `wjtest task --lease` takes a target as `wjtest test` does
- `+` Docker page: Remove on an older setup or a tools layer takes everything built on it
- `!` A page that redraws itself no longer closes an open menu
- `!` X11 driver: drags wait for the window manager; the pointer stays out of GNOME's hot corner
- `!` PyPI page: the links to the docs, screenshots and LICENSE work
- `+` AI agents page: Activity and Permissions tabs; each agent's state, project, folder, command and record by day
- `+` AI agents page: idle sessions folded under Earlier, by day; records load 100 at a time
- `*` Pages show sooner: the Docker listing is cached, nodes are added as they answer, a loading bar

## 1.3.0

- `+` Android emulator devices, Android 13 to 16: in a VM (`android-35@vm:<machine>`) or on a computer
  itself (`android-35@host`; Linux with KVM, Apple silicon); several at once, as memory allows
- `+` Device profiles (phone, small-phone, tablet, foldable): built in, the lab's or a computer's own
- `+` Real phones and tablets, over USB or the network: `wjtest android seen | add | set | remove | pair`
- `+` Kept devices (`--kept NAME`): a device whose state is saved between starts
- `+` `wjtest android`: lease, up, down, shot, tap, swipe, text, key, elements, find, install, start,
  stop, log, adb, list, kept; on a node's devices too
- `+` Devices are leases: they wait for memory, have one holder and stop when idle
- `+` The screen commands and MCP tools work on devices (`host/<serial>`, `<node>/host/<serial>`)
- `+` Android in projects: the try stage and install check (I1-I5), `[deploy.android]`,
  `[check.android]` (instrumented tests), devices as `[targets]`, `--try-on`, `wjtest test --node N`
- `+` Examples fossify-calculator, android-todo and kmp-app-template
- `+` Start: an APK (a path, a link or a dropped file) installed and opened, or checked, on a device of
  any computer; a run's kept device has Rebuild & reinstall
- `+` Start's Suggest reads Gradle projects
- `+` A device's page: its live screen with touch, keys and sound; Logcat, Apps, Elements, Crashes,
  Details, Terminal, Emulator controls and a file browser
- `+` Physical and Running show each computer's devices and phones
- `+` The Devices switch (`[engines] devices`): who may use a computer's emulators and phones
- `+` Licences a toolset needs (the Android SDK's): accepted once by a person, never by an agent
  (`wjtest licenses`)
- `+` AI agents and Android: an agent uses its own devices freely; phones need `screen`, joining them
  `admin`, kept devices `keep`; its devices count with its VMs
- `+` `agent-info` and `wjtest_guide` list Android here and on each node; the MCP tool `wjtest_app`
- `+` tools/android-check, docs/mobile.md and docs/android.md
- `+` Environments on a computer, from conda-forge: `wjtest hostenv list | build | run | rm | gc | keep`
- `+` `--on <env>@host` and `wjtest term --on <env>@host`: a run or shell with only an environment's tools
- `+` `--on <node>/host` and `<node>/<env>@host`: runs on a node's own computer, recorded on both
- `+` Physical: each computer's environments and devices as a tree; Add an environment; an
  environment's files, packages and log
- `+` A toolset's version beside an environment (`c-cmake+cmake=3.31.*`); toolsets list their versions
- `+` A computer's own toolsets: `wjtest toolset list | show | add | review | remove`
- `+` Library: Blueprints, Environments and Toolsets under one tab; the Toolsets page
- `+` Environments have the basic utilities (wc, tee, diff, ...)
- `*` The java toolset's JDK is 21
- `*` The Lab replaces Settings › Remote computers and Access: the computers that use this one, its
  nodes, requests to pair, Access, Policies, Screen and Browsers; it scales to dozens of computers
- `*` Pairing as Bluetooth: a computer is made visible for 10 minutes and found by a scan
  (`wjtest share visible`, `wjtest scan`)
- `+` Nodes running other code are marked; Update all
- `+` `wjtest term --on <node>`, with this folder mapped or copied; `wjtest term --no-map`
- `*` A node that can't be reached is reported at once until it answers again
- `*` The header: Machines, Library, Lab, Running, Activity, and a Start button
- `*` UI text trimmed: explanations in ⓘ popovers, no command lines on pages
- `*` Add a machine, Add an image and New Docker blueprint are in steps, as Start is
- `+` Memory bars on every machines page; a lease also waits for the computer's free memory
- `+` Copy command in a run's and a VM's ⋯ menu
- `+` A physical machine wjtest can't reach says why
- `*` An engine that's turned off keeps its page
- `+` File browser: images previewed, audio and video played
- `*` Options are written out in full: a shortened one is refused
- `*` An AI agent's `wjtest term` brings this folder only with `--map` or `--copy`
- `+` `POST /leases` takes `memory_mb`
- `+` UI tests in a headless browser (tests/test_ui_browser.py); docs/tests.md
- `!` The UI names this computer by its `[node] name`
- `!` Pairing codes made with `--address` and no port name the port
- `!` A node's wjtestd restarts alone, leaving its VMs running
- `!` A node's dashboard shows the runs it does for a paired computer
- `!` The lab's dashboard no longer says idle for every computer
- `!` Dashboards show runs on a computer itself (`--on host`)
- `!` A node that doesn't answer: "no answer within 15 s", not an empty reason
- `!` Logs show what a terminal would (lines redrawn by Gradle)
- `!` The Screen page shows a pointer for macOS, which sends none
- `!` Uploads from the UI send the sign-in token
- `!` Environments: one a run built shows where it is
- `!` Start: a Plan row's install check reaches the run
- `!` `wjtest ssh` and `wjtest cp` keep their lease alive while they run
- `!` `wjtest test` without a `[checks]` folder says so first
- `!` Detecting a build system in a missing folder finds nothing, not an error

## 1.3.1

- `+` Terminals in the UI copy and paste: Ctrl+Shift+C, Ctrl+Shift+V, Shift+Insert, Ctrl+C with a
  selection, and Copy and Paste buttons
- `+` A clipboard menu beside each screen: types the clipboard's text into it, and copies text to
  and from the clipboard of a VM's or container's desktop
- `*` Linux setups and container images have xclip and wl-clipboard: existing ones show as outdated
- `!` The Tools tab of a Windows VM no longer says "not answering" when SSH starts PowerShell there

## 1.3.2

- `*` **+ Add environment** on a Docker image or VM opens a page in steps: one or more existing
  environments in layers, with tools or packages added on top, a copy of one, or a new one; or the
  full name typed (`tool:conda@toolbox`)
- `*` Adding an environment that's the same as one there is uses that one
- `*` An environment's menu on an image or VM: **Take off this machine** (or image) and **Delete environment**
- `!` An environment waiting for the one it's built on is shown under it in a machine's tree
- `+` Tools in combined names by their short names: `conda@toolbox`, `toolbox+conda`; `tool:rust` where an
  environment has the same name. A new environment can't take a tool's name
- `*` The tool picker and the Toolsets page show each tool's short name in a tag; a click on it on the
  toolset's page copies it
- `*` A toolset's definition is shown with its headings as they are in `toolsets.toml` or `config.toml`
- `+` Built-in environment `toolbox`, for experiments on Linux: common build tools, Python, Node.js, Go
  and Rust with their package managers, gdb and strace
- `!` Debian and Ubuntu images: tools wjtest installs itself (uv, conda, the Android SDK) are on PATH in
  terminals and runs; an image built before needs a rebuild

## 1.3.3

- `!` Xfce on Debian: a VM gets its background colour, not the desktop's picture

## 1.3.4

- `+` **Add environment here…** in the menu of a setup and of each environment, VMs and Docker images: the
  page opens with that one chosen as the layer below
- `+` Environments are added to another computer's VMs from its Machines page, which shows this
  computer's environments there
- `!` An environment on another one is built on another computer's Linux and Windows VMs (that computer
  needs this version)
- `*` The Lab list has why a computer is unreachable under an icon

## 1.3.5

- `+` A VM's page and a container's have a **Ports** tab: its ports opened on this computer, each turned on
  and off while it runs, those of programs listening in it offered, and optionally shared on the network
  (`wjtest vm port`, `wjtest container port`). A VM on another computer too: its ports open on this one
- `*` A leased VM isn't stopped for being idle while one of its ports is open
- `!` The page of a container without a screen shows its output in Console, and follows its state
- `!` A terminal's last row and column aren't cut off at some sizes
- `+` The terminals of a VM's or container's page come back after a reload. **Pinned**, one stays without
  the page and shows in every view, until it's ended or the VM, container or wjtestd stops
- `!` Closing a container's terminal ends what still runs in it
- `!` A long paste into a terminal arrives whole
- `+` `wjtest term --on <Linux VM> --x11`: graphical programs started in the shell open on this desktop

## 1.3.6

- `+` **Groups** (`wjtest group`, `[groups.<name>]`): several instances of an application in containers on
  one network, for testing distributed applications. The project is installed once; nodes find each other by
  name, have variables with their number (`NODE_NAME = "Node{n}"`), and are ready when they listen
- `+` Faults while a group runs: nodes stopped, killed, frozen, cut off, separated from each other or given a
  bad connection, by command or as steps: `netdown 2; sleep 3s; netup 2`
- `+` `wjtest group test`: a group's test (`[groups.<name>.test]`: steps, a command or a script), with every
  node's log merged; `[targets] groups` has `wjtest test` run them too
- `+` A group over several computers (`--across local,lab1 --per-computer 3`), its network through the
  connection wjtestd already has. Each of them needs this version
- `+` `examples/`: a first example project, primes, a small cluster and its test
- `+` The web UI and the desktop widget show a group as one entry with its number of nodes, which unfolds in
  the web UI

## 1.3.7

- `+` **Networks** (`wjtest network`, `[networks.<name>]`): different groups, terminals and runs on one
  network, where they find each other by name, also those that join later: `wjtest group up db --network
  shop`, `wjtest term --on debian:13 --network shop --as client`
- `+` `wjtest network test`: a test across the groups of a network, its steps with names in place of numbers:
  `kill db; until 10s exec app1 ...`. `[targets] networks` has `wjtest test` run them too
- `+` Linux VMs on a network, or on a running group's own: `wjtest lease debian-13-xfce --network shop --as
  desktop`, also with `vm up`, `term` and `run`, and **Join a network** in the dialog that starts a VM, which
  can also make the network, for groups started later. They have names, faults and steps as the other members do
- `+` VMs of other computers on a network: `wjtest lease lab1/debian-13-xfce --network shop`, also with `term` and `run`
- `+` A group on `image:<ref>` without a command runs the image's own, such as a database
- `*` The nodes of a group are also `<group>1`, `<group>2`, ... on its network. A group's network is made of one
  more container, whose image is built the first time. A group over several computers needs this version on
  each of them
- `+` `examples/shop`: an application that loses its database and recovers
- `*` The dialogs of the web UI carry labels and current state only; costs and data loss are behind an ⓘ or ⚠
- `!` Stop on a deploy, check or test in the web UI ends the command that runs, not only what follows it
- `!` A group's part on another computer is no longer removed about 10 minutes after a lost connection came back
- `!` A group's or network's test whose steps ended on an unexpected error is an error, no longer a pass
- `!` `wjtest term`: the container of the last terminal in it no longer stays now and then when the shell ends
- `+` Machines › Networks in the web UI: the networks that are up, their members, faults and connections; members are
  disconnected, split and healed there, a VM is started on a network, and a network is removed. The dashboards and Running show the network
  of each VM, container and group
- `+` Machines › Docker › Networks: every network of the engine, also those of other programs, with their containers
- `*` Machines › Docker: "Runs and groups on other images" says of each image what it is on, its packages, its own size
  and what last used it. **Clean up** offers those that nothing has started from for 14 days
- `*` A group without packages no longer leaves an image behind
