# The web UI and the tray

## The web UI

The UI is wjtest's management console. `wjtestd` serves it at `http://127.0.0.1:7310`, and
it opens like any page (a bookmark works): the user's own browser needs no sign-in, as the daemon
checks that the connection comes from the same user ([Security](security.md)). `wjtest ui` and the
tray open it directly; where the daemon can't tell whose a browser is, their link carries a
one-time code that signs that browser in (`wjtest ui --print` prints it; `wjtest ui --sign-out`
ends those sessions). It's plain HTML and JavaScript served from the package, so it works in any
browser, and it updates live from the daemon's event stream.

The UI manages infrastructure. It never starts a project's tests (those run from the CLI, in
the project) and shows no project reports. It does start runs from git sources (the Start
page), opens repositories and web pages in fresh VMs, and shows every run's record and log.

### The header

- **The tabs:** what tests run on (Machines, Library, Lab), then the runs (Running, Activity),
  and **Start** beside them as a button. When they don't fit, the labels go first (the icons stay),
  then the Lab, Library, Activity and Running move into **More**, in that order; Machines and Start
  stay. Library holds Blueprints, Environments and Toolsets, in a row of its own under the
  header; the tab opens the one shown last. Running shows a count when something runs anywhere in the lab: tests, VMs
  running and image builds, on this computer and its nodes. Its tooltip gives each
  computer's.
- **No computer picker.** Each page says which computer it's about. Machines has a group per
  computer in its sidebar (folded beyond three computers). Running, Start, Errors and
  Activity's "All" cover the whole lab. Activity's sidebar has a row of computers for one
  computer's whole history; Settings' sidebar has a group per computer; the Lab shows this
  computer or, from a node's card, that node. Blueprints has a
  computer selector in its header. What is done on a node's page goes there, through this computer's
  own daemon.
- **The gear** opens [Settings](#settings).
- **Sidebars:** Machines, Start, Activity, the Library's pages and Settings have a sidebar on the left. Drag its
  right edge to widen or narrow it (double-click: back as it was; or focus it and use the
  arrow keys). Each page keeps its own width, in this browser.
- **The error mark** appears when wjtest itself failed, with a count. It opens the Errors page.
- **The AI mark** opens the AI agents page. While an agent's request waits for an answer, it
  glows pink with their count, and a notice says what the agent asks, with a link to answer it.
  The notice stays until the request is answered or closed. See [AI agents](#ai-agents).
- **Activity's red count** is the jobs that failed on any computer of the lab (in the last
  three days) since Activity was last opened, in this browser. Opening Activity clears it.

### Hold-to-confirm buttons

No action asks for confirmation in a popup. A button with a significant effect has a line along its
bottom: hold it down until it fills. Space or Enter held down works too.

| Button | What it does |
|---|---|
| Hold half a second | Takes a while, or much disk or network |
| Hold a second | Interrupts work, or removes something wjtest can make again |
| Red, hold 2 seconds | Loses something for good |

A **!** beside a button explains a surprising effect: point at it, or tap it. A plain click on a button
that must be held only says what it does. When someone else is using a VM, a message beside the button says so,
with a red button that overrides the hold.

### Machines

Everywhere tests run, in one page: a sidebar of sections on the left, the section on the
right. Each machine, container target and real computer is a card: its name and **engine**
(`QEMU · x86_64`, `QEMU · x86_64 · emulated` when this computer can't run that CPU natively,
`Apple Virt`, `Docker` or `Podman`, `Physical · linux`), its state and actions, and its disks
or images as a compact tree under it. The sidebar shows how many run in each section.

Beside the title of each engine's section (QEMU, Apple Virt, Docker, Physical) are two switches:
**Enabled** (off: nothing starts on that engine here, from this computer or another) and
**Remote access** (off: the computers paired with this one neither see nor use its machines).
Only the computer itself turns them; on another computer's page they show its choice. A
computer that keeps an engine to itself is marked *private* in the sidebar. An engine turned
off has its switches outlined in yellow, and *off* in the sidebar; its page still lists its
machines and images as they are.

- **Dashboard** (where the page opens): only what's in use now, from every engine: VMs
  running, building or waiting for a lease, containers running or images building, real
  computers held or testing. Memory in use, and on a Mac how many of its two macOS VM slots
  are taken.
  - **With nodes, the Dashboard covers the whole lab.** It has a section per computer: its CPU,
    the memory its VMs use, its macOS slots, and a line for each thing in use. Click a line to
    open that machine's tab in Running, or its job. A computer that doesn't answer says so.
  - **A computer's own dashboard,** with its actions, is behind its name in the sidebar: each
    computer is a group there, with its own sections.
- **Networks:** the [networks](networks.md) made on this computer, those of groups included (see [below](#networks)).
- **Apple Virt:** macOS VMs (Virtualization.framework), on a Mac with Apple Silicon.
- **QEMU:** Linux and Windows VMs.
- **Docker:** the container targets (**Images**), **Other containers** (not wjtest's), the engine's
  **Networks** and **Registries**, and **Clean up** (left-over and unused images, the build cache).
- **Physical:** real computers (and this computer's `run --on host` runs).

**An engine this computer can't use** still has its section, marked in the sidebar (*not
installed*, *no access*, *stopped*, *off*, or *n/a* when it can't run here at all). The
section says why and what to do:

- the commands for this system, each with **Copy** (installing needs `sudo`, which wjtest
  never runs: run them in a terminal, then **check again**); on a Mac, **Install with
  Homebrew** (or **Start Colima**) does it without a password, as a job;
- **Turn on** when `[host] features` leaves it out on this computer (a Raspberry Pi set up
  for physical machines only, for instance);
- what to expect, such as "arm64 machines run at full speed here; x86_64 ones only emulated"
  or "4 GiB of memory: room for one small VM at a time".

The same checks as `wjtest doctor`, from `GET /engines`.

#### Networks

A block for each network that is up, its members under the computers they are on:

- **A member's line** has its state, its address and the faults in force. Its name opens its page: a container's
  output and a shell, a VM's screen.
- **Disconnect** and **Reconnect** are `netdown` and `netup` of that member. **Clear delay and loss** ends what
  `wjtest network net` set.
- **Split…** puts members on two sides that don't reach each other; one on neither reaches both. It replaces the
  split in force, whose sides are shown at the top of the block. **Heal** ends it.
- **Start a VM** lists the machines of this computer that [can join](networks.md#vms), and opens the start dialog
  with the network chosen.
- **Remove**, in the block's ⋯ menu, is `wjtest network down`: the network's groups go with it, anything else on it is
  disconnected. A group's own network has **Remove group** there.
- **A computer's line** says whether it is connected to the network, for one that spans several.

The page follows changes made on the command line within 5 seconds. A network belongs to the computer it was made
on: other computers, and browsers paired over the network, don't see it here.

On the dashboards, on Running and in the machines' trees, the network's name is beside each VM, container and group
that is on one. That includes this computer's members of a network made on another computer.

#### QEMU and Apple Virt

For each machine:

- its name, engine, blueprint, desktop and state, with badges for running VMs, builds under
  way, and "setup outdated" or "base outdated";
- **Build**, **Update** (when outdated), and a menu with **Rebuild base**, **Hardware…**,
  **Install wjtest tools** (plain machines) and **Remove**;
- its disks as a tree: each version's download, base and setup, project and saved layers,
  and the VMs on them, each with its size. Every disk has **Start VM…**, **Browse files**,
  **Make current** and **Delete**; click a disk's name for its details (see
  [the workbench](workbench.md));
- builds under way as rows in the tree, with progress, **Log** and **Cancel**.

**Add machine** picks a blueprint and desktop, shows every setting and where it comes from,
previews the files and cloud-init, and builds. **Custom image** starts from a disk image or
ISO supplied by the user.

Clicking a VM opens its page: the live screen (with input for its holder or owner), the
serial console, terminals (a pinned one stays without the page), its ports opened on this
computer, its lease and hold, and every action for it (see
[Using VMs](vms.md#a-vms-page-in-the-ui)).

#### Docker

The container targets, each as a tree of its base, setup and project images, with sizes,
ages and outdated marks. Build, update, rebuild the setup, make an older setup current,
remove images, browse an image's files, and see the running containers with their leases.
**Add image** makes a container blueprint from a form. See [Containers](containers.md).

**Remove** on an older base or setup, or on a tools layer, takes everything built on it with it:
the tools layers on it (their environments are built again when next used), the project images
(built again by their next run) and the containers made from any of them (stopped and deleted);
its button counts what goes. **One that's gone** (what's left of a setup that was removed) has
the same in its menu, for all of it at once. Nothing goes when the branch holds what can't be
built again (an alias naming one of its images, a saved layer), the current setup, or an image
that isn't wjtest's: it says which, to remove first.

Under each setup, its **tools layers** (TOOLS: their toolsets, key, size, and what uses them:
aliases, projects, recent runs; badges when outdated, on an old setup or superseded), the
**saved layers** on them, and the project images and containers on each. A tools layer's menu:
Start, What it has… (its record and package list), **Name it…** (an alias that follows its
Updates, or this exact image), Update, Rebuild on the current setup, Remove (only when nothing
uses it). A running container's menu has **Save as layer…**.

Below the targets, **Runs and groups on other images**: what `wjtest run` and `wjtest group` on `image:<ref>`
start from, each with the image it is on, its packages, its own size, and what last used it.

**Networks** lists every network of the engine, wjtest's and those of other programs, with its driver,
addresses and containers, stopped ones too. A container on several networks is under each; one that uses
another container's network says whose. A [network of wjtest's](networks.md) also has this computer's VMs on it,
and links to [its members and faults](#networks). The tab only shows: nothing is changed or removed from it.

**Clean up**, a tab of its own, has what can go, each with what it is before anything is
removed. Its tab shows a count while wjtest has images there.

- **Left over:** wjtest's images no card on Images shows (a renamed or removed target's, a
  base whose setup image is gone, another platform's; tools or saved layers no record
  explains), each saying why, with **Remove**.
- **Reclaimable:** wjtest's untagged images that nothing uses, the images of runs and groups that nothing has
  started from for 14 days, and tools and saved layers
  nothing refers to (no alias, no project, no run lately; a run doesn't count for a layer no
  run would use again: an older one, one on an old setup, or one no environment makes now), each with **Remove** (or
  **Remove all** for the untagged ones), and Docker's build cache with **Clear unused** (what no image holds) or
  **Clear all**. The cache is every project's on the computer, so clearing it makes their
  next builds slower.

#### Physical

Physical machines (and this computer's `run --on host` runs): who holds each one, what runs
on it now with its last lines, what ran last, and whether wjtest gets in and what its checks
would lack. See [Physical machines](physical-machines.md#the-physical-section).

### Start

Test something on the available machines. Paste it into **What to test** (a
link, or a path on this computer), or drop a file on it (**Browse…** picks one): Start says
what it is in the box beside it, which can be changed if it guessed wrong, and offers only what
fits. **Where** offers only the machines that can do it, and says why the others can't.

| Input | What to do | What happens |
|---|---|---|
| a git repository (`https://github.com/…`, `git@host:path`, a branch's page) | **Build and test** | Plan (what runs: found in the project, or custom), Machines (suggested from the plan), Review (the run in sentences, beside its other sections); **Run** opens the run's page in Activity. **Save recipe** keeps it; Review's **As a file** is the recipe file Save recipe would write (its path, and whether it replaces one), and **As a command** is the same run as a `wjtest run` line. See [Runs](runs.md#in-the-ui). |
| | **Open in a terminal** | a fresh VM (or a container) with the repository cloned in (git installed first if it isn't there), a terminal in its folder. Linux and macOS machines. |
| a web page | **Open in the browser** | a fresh VM, its browser on the page once its desktop has started. |
| an installer (`.deb`, `.rpm`, `.AppImage`, `.flatpak`, `.snap`; `.msi`, `.exe`; `.pkg`, `.dmg`) | **Install and start** | a fresh VM of the installer's system: installed with nobody at the screen, its program started (a run's artifact: the one its `[try]` names, with its arguments; else the launcher it installed), checked as it goes (a run with a report, in Activity), then its screen is handed over, the program running. A run's archive (`.tar.gz`, `.zip`) offers **Unpack and start**, the same. |
| | **Install and hand over** | a fresh VM of the installer's system: installed (Linux: by its package manager; an AppImage is started), or its installer started on the desktop (Windows, macOS); its screen is handed over for interactive use. |
| | **Install and run checks** | automatic, on each VM picked: installed with nobody at the screen, then checked: copied in, installed, what it added, its launcher, and that it starts (still running 12 s later, with a screenshot). A run of its own with a report (Activity); the VM is released after. `.deb`, `.rpm`, `.AppImage`, `.flatpak`, `.snap`, `.msi`, `.pkg`. |
| a file | **Copy in, open a terminal** | a fresh VM (or a container) with the file in its Downloads folder, a terminal there. |
| | **Open with its default app** | a fresh VM, the file opened by its desktop's own app. |
| a folder on this computer | **Build and test** | the same steps; **Run** has wjtestd copy the folder in (its files git doesn't ignore) and run it, for this computer's own user on a node nobody else uses. Review's **As a command** is the `wjtest run` line for a terminal. |
| | **Copy in, open a terminal** | a fresh VM (Linux, macOS) or a container with a copy, a terminal in it. |
| | **Map, open a terminal** | the folder itself in a fresh Linux VM (virtiofs: `virtiofsd` on this computer) or a container; read-only there unless **Writable** is ticked. |

A link to a file is fetched by the VM itself, or by this computer and copied in when the VM's
network is blocked. A path is a file or folder of the computer running wjtestd, for its own
user; from another computer (a remote node's pages), drop the file instead. A dropped file is
kept 24 hours at most, and at most `[node] start_upload_mb` (2048).

A fresh VM is a temporary one on the machine's current image, kept until released or
it's unused for a while (its page has **Keep**). A container is a shell container of the
target's image, under `/work`, removed when stopped. The first machine's page opens: what
Start did shows in its **Output** tab, then a terminal opens in its folder (or only its screen,
as chosen); the others are in Activity's Live. In Activity, each start is a row of its
group (**Start again** opens it in Start, filled in).

**Environments on a pick:** each machine's row has a chip for each environment put on it, and
for each combination built on it before. **+ environment** adds another, and its **Combine…**
puts several together ([Combining environments](containers.md#combining-environments)): pick
environments for each level, the bottom one first; several in a level are merged into one layer,
and **+ Level on top** adds one on it. As levels are picked, it says how it reads ("installer-windows on
msvc-cmake"), which levels are built on that machine already, or why it can't go there.
**Save as** gives it a name of its own: an environment built on it, which then goes on any
machine. Only the levels not built yet are built when it starts.

The sidebar: **New**, **Recipes** and **Recent** (the last runs and starts, to start again or
change first; a start that failed while its machine or environment was being made ready is
there too, in red, with why). **Save recipe** under any kind of start keeps it (a link or a path; not a
dropped file); in Recipes, **Run** starts one as saved, its name opens it in Start. **Start
with…** in a machine's or container target's menu (Machines) opens Start with it picked, and
**Try it on a machine…** beside an installer among a run's artifacts opens it with that file
(**Install and start**, at Machines). A finished run's page has **Try it** at its top: **Run it on
<machine>** does that in one click, on a fresh VM like the one it ran on.
The same from a terminal: `wjtest open` (see [the command reference](commands.md)).

### Activity

Everything wjtestd did and does, jobs and runs together, in a sidebar beside the page:

- **Live**, at the top of the sidebar: what runs or waits now (with **Stop**), the tests
  holding this computer's machines, what failed in the last hour and what finished in the
  last 10 minutes. Its dot pulses while something runs, and the sidebar counts what runs and
  what failed. It's what `#/jobs` opens.
- **The groups**, below it, newest first under day headings: what one terminal, UI tab, tray
  or other computer's user did in one sitting, for one project. Each shows its project (or
  where it came from), when, the command typed, and counts of its items by state: red for
  failed, blue for running, yellow for queued or cancelled, green for done, grey for lost.
  Hover for where it came from and the machines it used. **Load older** at the end goes
  further back. In a group, a `wjtest run` on several targets is one row, a dot per target.

Click a group for its jobs and runs, and a job or a run for its page: the live log (with
search, and the first error line marked), its state, how long it took, and **Stop** (or
**Cancel**) while it runs. A run's page also has its source, target, test results and
artifacts, and **Edit and run again** (back to Start, filled in). The sidebar stays, with the
group marked; the link above the title goes back to the group. On a narrow screen the list
is the page, and the picked item replaces it (**← Activity** goes back).

### Running

What runs now in the lab, and a tab for each machine opened. Running isn't limited to the
computer: it shows every computer.

- **Overview** has a section for each computer: this one, each node it uses, and the physical
  machines it drives.
  - **Section header:** the computer's CPU and memory, or **unreachable** with why. Idle
    computers fold down to that line.
  - **Under the header:** the tests running there (what holds a machine, with its progress),
    then a tile for each machine running.
  - **This computer's headless VMs** show their screens live (watch only).
  - **Another computer's VMs** show a screenshot every 12 seconds, and go live while the pointer is
    at the tile, which saves relaying every screen across the network.
  - **A VM with a window of its own** shows a screenshot. **A container** shows its image.
  - A switch filters VMs by owner: the signed-in user's (named there) or **All users** (other
    users' VMs are view only when opened).
  - Click a tile to open its tab. **its machines** opens that computer's Machines page.
- **A tab per machine opened, on any computer:** its page, as described in [Using
  VMs](vms.md#a-vms-page-in-the-ui) (the screen, console, output, terminals, actions) or a
  container's.
  - **Opening:** a machine opened from Machines, Start, the Overview or Activity's **Watch**
    gets a tab, and so does a computer's Screen or Terminal opened from its links. A tab on
    another computer shows that computer's name, and its actions go to that computer.
  - **Switching:** each page stays alive while another is shown. Its terminals, console and
    output go on; only the screen of the tab shown is connected. After a reload the terminals
    [come back](vms.md#a-vms-page-in-the-ui).
  - **Keeping and closing:** tabs stay, in this browser, until closed (×). A tab whose
    machine stopped shows it greyed; one whose machine is gone is crossed out; one whose
    computer doesn't answer is marked. Closing a tab leaves the machine running.
- **Screen:** a computer's own desktop, through its VNC server, relayed by wjtestd. Reach a
  node's from its section in the Overview (**screen**) or its group in the Machines sidebar.
  See [The host's own screen](sharing.md#the-hosts-own-screen).
- **Terminal:** a shell on a computer itself, as the user its wjtestd runs as, in that user's
  home. Open it from the computer's section in the Overview (**terminal**). It's for that
  computer's own UI and, from other computers, those with control of it; devices paired over the network
  and other users don't get one. `[node] host_terminal = "off"` turns it off.
- **Install commands:** an engine that isn't installed or usable (QEMU, Docker) shows the
  commands to run, under Machines.
  - **Run in a terminal:** opens that computer's Terminal tab with them typed in. Check them
    and press Enter manually, since they usually ask for a password. Offered when that
    computer's wjtestd user may use `sudo`.
  - **Type on its screen:** for another computer whose screen is reachable. Opens its Screen
    tab and types them into whatever has the focus there, so open a terminal on it first.
    Nothing is typed without control of the screen.

**Other computers' activity shows here too.**
- **The header:** Running's count is the whole lab's, and its tooltip breaks it down by
  computer.
- **The Machines sidebar:** the lab's Dashboard shows the same count; each computer's group
  shows its own, or that it doesn't answer; and each of its sections (QEMU, Apple Virt,
  Docker, Physical) what runs and is being built there, its Dashboard the sum.

All of these are one count, from each computer's status, so they always agree: each VM running
or held by a test (once), each of wjtest's containers running (wjtest's own Docker Hub mirror
too), each real computer being tested, each run on the computer itself, and each image or
layer build under way or waiting its turn.

The **Focus** layout hides the tabs along with the header.

### Lab

The computers of the lab and how they are paired, in four tabs. **Add a computer…** is in the
header of each; **Update all** on Overview updates every node this computer has control of that
runs another version or code.

**Overview** (`#/lab`): everything about pairing in one place: a map of three rows joined by
lines, and the details of the card picked below it (`#/lab/node/<name>`, `#/lab/paired/<name>`).
The header's **Lab** link counts the requests to pair waiting for an answer here, on every page;
a new one opens a prompt on any other page, with its 6-digit code and **Allow**, **Allow with
control** and **Deny** (**Later** leaves it in the Lab).
On a wide window (1500 pixels or more) the page widens and the details sit beside the map or
list, kept in view while it scrolls.

- **Using this computer** (the top row): the computers paired with it, each with what it may do
  here (**test**, **control**, or **paused**), and computers asking to pair (dashed).
- **This computer** (the middle): whether remote access is on, and the address other computers
  pair with.
- **This computer uses** (the bottom row): its nodes, each online or unreachable, with what it
  lets this computer do and whether it runs another version or code (**not 1.3.0**, **other
  code**). A request this computer sent and that's not answered yet is dashed. A computer
  paired both ways is shown once, among the nodes, marked ⇅.

In each row, what needs a look comes first: a node that can't be reached, then one on other
code, then one that paused this computer's access (above: a computer this one paused). With more
than 8 computers in a row, the others are chips: the computer's dot, its name and a mark for
what it may do (blue control, green test); the rest in its tooltip and its details.

The lines run as in an organisation chart: a trunk from this computer to a rail along each row,
the rows a row wraps into joined at their side, and a short drop to each card, so no line crosses
a card however many there are. A drop's color says what the line does: blue for control, green
for test, dashed amber for paused or waiting, dashed red for a node that can't be reached.

**Map** and **List** switch the view (kept in the browser). The list is every computer of the
map in one table, both ways round: its direction, what it may do, its state and its memory,
problems first, sortable by name, direction or state; a computer using this one has its **Test**
and **Control** switches in its row (one paired both ways too: what it may do here, beside what
it lets this computer do); a row picked shows its details as a card does. With more than 8 computers, a **filter** looks through names, addresses and states
(`unreachable`, `other code`, `paused`, `both ways`) on both. **Requests to pair** wait in a panel above
the map, each with its 6-digit code: requests to this computer, and to the nodes it has control
of (**Allow**, **Allow with control**, **Deny**), and this computer's own requests still waiting
elsewhere (**Cancel**).

The card picked shows:

- **This computer** (when nothing else is picked): the **Allow remote access** switch;
  **Make visible** (for 10 minutes: other computers on the network find it and may ask to
  pair), or while it's visible its name, a countdown and **Stop**; a one-time **pairing code**
  (with or without control) for scripts or an unattended computer; the certificate's
  fingerprint; and the other tabs with what's in them. On a node's lab, a computer with control
  of it makes it visible from here.
- **A computer using it:** its **Test** and **Control** switches, **Limits…** (its own VMs at
  once, kept VMs and storage, instead of the defaults), **Rename** and **Unpair**. Taking this
  computer's own control of a node away is asked first.
- **A node:** its state, version, memory, address and color (its dot); the nodes it uses;
  **Its machines**; **Its lab** (the same page as that node sees it, changed here with control
  of it; marked by a band of the node's color under the header and its name in the title, with
  ← back to this computer's lab, that node picked); **Update wjtest** and **Restart wjtest**
  (with control; see [Updating a node](sharing.md#updating-a-node)); **Remove**. With control
  of it, the computers using it, with their switches.

**Browsers** (`#/lab/browsers`): browsers on the local network (a phone, another computer)
that open the computer's UI: the **Web UI on the local network** switch, **Pair a browser…** (a
QR code for a phone's camera), and the browsers paired, each with **Remove**. They always have
control of the screen. A node's are shown read-only.

**Policies:** each engine on, for this computer only, or off; a terminal on this computer;
updates from other computers; whether other computers see who's testing here; how long browser
sessions last. Only the computer itself, or one with control of it, changes these.

**Screen:** who may see and control the computer's own desktop, who has control now, and its VNC
server (its status, and for computers with control its password).

**Add a computer…** asks which way round. **Use another computer**: the computers visible on
this network, scanned again every few seconds while the dialog is open (a node here already is
marked, not picked); a click asks it. Or its address (another network, a VPN), or a pairing
code made there. Asked, the dialog shows the 6-digit code to compare there, and closes once it's
allowed; the request stays on the map until it's answered. A computer that has this one paired
already is added again at once. **Let another computer use this one**: this computer is made
visible, and its request shows on the Overview.

### Library

Three pages, laid out alike: a sidebar list with tabs, the one picked on the right. On a narrow
screen the details slide in over the list.

- **Blueprints:** every blueprint, with tabs for custom, VM and Docker ones; the picked one's
  Files, Changes, Preview and Values, and its actions. See
  [Blueprints](blueprints.md#the-blueprints-page).
- **Environments:** this computer's environments, built in and custom, and three tabs for the
  picked one. **Files:** its file (`environment.toml`: description, what it's built on, toolsets,
  packages) beside an editor, read-only for a built-in one, and, read-only, the files of what
  it's built on and of each of its toolsets (and those they bring). **Tools:** the same file as
  fields and the tool picker; each choice rewrites the file, and an edit made in either tab is
  kept in the other until it's saved. **Overview:** its tools, and the images, VMs and
  computers it's on. **New…** and **Copy…** open the same tabs with a name to give it. See
  [Containers](containers.md#this-computers-environments).
- **Toolsets:** the tools environments are made of, built in and this computer's own, by group,
  with a filter, each with its short name (what an environment's file and a combined name call it;
  a click on the picked one's copies it). The picked one has a line of what it is (the systems it goes on, its version,
  the environments that have it) and two tabs. **Files:** its definition (its part of `toolsets.toml`, or of
  `config.toml` for one of this computer's own, under its `[short name]` heading) and
  its scripts in a list beside an editor, read-only for a built-in one; one of this computer's
  own is edited there (**Add a script…**, **Save**, **Discard edits**) and checked when saved.
  **Overview:** how it's installed on each system (packages, its installer, or why not), its
  versions, what it brings or can't be with, its licence, its check, and for one that runs
  devices its driver, presets, limits and start command. **Copy…** makes one of this computer's
  own from any toolset, **New…** from an empty one, in the same list and editor. **Review…**
  shows all of one of this computer's own and accepts it as it is, which a build on this
  computer needs. Only this computer's own user makes, changes, reviews or removes one: not
  another computer, and not an AI agent. See
  [Containers](containers.md#a-computers-own-toolsets).

### Settings

The gear in the header. A sidebar of sections, each a page.

**For this computer and this browser:**
- **Appearance:** the theme. Auto (light or dark, as the system is, and changing with it),
  Light or Dark. It's this browser's own choice, kept in it, and other tabs of the browser
  follow it.
- **Licences:** licences some tools can't be installed without (Google's, for the Android
  SDK), with whether each is accepted on this computer, **Accept…** and **Withdraw**. A run or
  start that stopped for one shows **Review licence…** with its error. Only this computer's own
  user accepts one here: another computer and an AI agent are refused. See
  [Google's licence](mobile.md#googles-licence).

**A group for each computer of the lab** (this one, then each node; folded beyond three):
- **System:** the computer's name and wjtest's version, memory for VMs (capacity and what's
  in use), disk use (by kind and by machine), where wjtest's files are, its network
  addresses, the desktop widget, and the theme of its runs'
  [reports](reports.md#themes) (light, dark or auto). Two clean-up buttons:
  - **Clean up downloads:** removes the downloads; built machines keep working.
  - **Remove unused images:** `wjtest image gc` (see [Cleaning up](machines.md#cleaning-up)).
- **System › Limits:** what the computer gives its machines, and to whom: memory for
  machines, macOS VMs and image builds at once, how long leases last, the defaults for paired
  computers (VMs at once, kept VMs and storage), AI agents' limits, and what's kept (run
  history, unused tool layers, uploads). Changes apply at once; an emptied field, or
  **Reset**, goes back to the default. A computer with control of a node changes its limits
  from here; any other paired computer sees them read-only.
- **Storage:** the cloud images and ISOs machines were built from (in
  `~/.local/share/wjtest/downloads/`), which images came from each, what deleting one means
  (the next build downloads it again), and **Delete**. Downloads in progress, and finished
  disk exports, are listed here too.

**Errors** is at the end: the same page as the header's error mark. See [Sharing and
nodes](sharing.md).

**Old addresses** lead to where those pages are: `#/downloads` and `#/node` to Settings; `#/nodes`,
`#/people`, `#/sharing/…` and `#/settings/access` to the Lab; `#/settings/screen` to its Screen tab;
`#/settings/devices` and `#/lab/devices` to its Browsers tab.

### Errors

What went wrong in wjtest itself: requests wjtestd refused or that failed, something it did
for a job that went wrong, and errors in the page itself, with their details to copy. A job
or run that fails isn't an error of wjtest's: it's in [Activity](#activity), whose tab counts
the failures not yet seen.

### AI agents

What AI agents (Claude Code, Codex, Copilot …) do with wjtest here, in two tabs: **Activity**
(each agent) and **Permissions** (what agents may do), each with a count beside it. What agents
ask to be allowed shows above both.

- **Asking to be allowed:** what an agent was refused, with **Allow for 30 min** (its **▾**:
  2 hours, the rest of the day, always) and **Refuse**. Only the user can answer.
- **Permissions, what agents may do:** each permission, whether it's allowed and for how long, with
  **Allow ▾**, **+30 min** and **Take back**. Allow something here before agents need it; one
  allowance covers every agent. Five minutes before one ends, a notice offers **Add 30 min**.
- **Activity, each agent**, the active ones first: **Active now** (a request within the last minute and
  a half) or when it was last active, and whether its session is still open or has ended (its
  program still runs, or not); the project it works in; where it runs: the folder its program was
  started in, its pid and since when, and the terminal its commands come from (its command line
  in the tooltip); and while it's active the wjtest command it's running (and its folder, when
  that's another). Each session is its own card: two at once are two agents. Sessions at work
  (active now, still open, with something running or a request waiting) have full cards; the
  others are one line each (project, folder, how many commands, **All it did**) under **Earlier**,
  by the day they were last active: today's open, older days folded, a line unfolding to its
  card (what's opened or closed is remembered). An agent's own page loads 100 entries at a time,
  **Show earlier** the next 100. Then what it has running (VMs, containers, jobs, kept runs; each a link)
  with **Stop all**, and what it did lately. **All it did** is its record, by day, newest first:
  the wjtest commands it ran, what it was refused and why, the pictures of screens it took, and
  the clicks, keys and text it sent. A record goes two weeks after its last entry.

See [AI agents](agents.md#asking-the-user) and [Allowing ahead of time](agents.md#allowing-ahead-of-time).

## The tray

```sh
wjtest tray             # now
wjtest tray install     # at login
```

The tray is a small icon (a menu-bar item on macOS):

```
  ┌──────────────────────────────────────────┐
  │ Open wjtest                              │
  │ ⚠ claude asks: lease others' VMs       ▸ │  Allow for 30 min, 2 hours, … · Refuse
  │ AI agents may…                         ▸ │  ● change: allowed, 25 min left ▸ …
  │ debian-13-xfce/l-1a2b3c  22 min        ▸ │  Release
  │ run: make test on fedora-45-kde        ▸ │  Open · Stop
  │ Desktop widget                         ▸ │  Show widget, Start at login, …
  │ Stop wjtestd                             │
  │ Errors…                                  │
  │ Quit tray                                │
  └──────────────────────────────────────────┘
```

It:

- shows the daemon's state by colour: grey (stopped), blue (idle), green (leases held),
  amber (a job is running), red (something failed);
- starts and stops the daemon;
- opens the UI;
- lists the current leases with their time left;
- shows or hides the [desktop widget](#the-widget), and starts it at login or not;
- notifies when a lease is granted from the queue or is about to end, when a job
  finishes or fails, and when a run that took longer than a minute ends (click the
  notification for the run's page);
- shows an AI agent's request (see [AI agents](#ai-agents)) as a notification, blinks a pink
  badge on its icon until the request is answered, and puts the request at the top of its menu
  with **Allow for 30 min** (or longer) and **Refuse**;
- under **AI agents may…**, allows a permission for every agent ahead of time (30 min,
  2 hours, the rest of the day, always), adds 30 minutes, or revokes it, and notifies five
  minutes before an allowance ends;
- keeps an error log: anything that goes wrong (the daemon not starting, a failed request, a
  failed job) shows as a notification and under **Errors…** in its menu, with the details to
  copy or save.

The daemon runs on its own, under the system's service manager when installed as a service,
so closing the tray doesn't stop it.

## The widget

```sh
wjtest widget             # now
wjtest widget install     # at login
```

Or without a terminal: the tray's **Desktop widget** menu (**Show widget**, **Start at login**,
and **Always on top** / **Among other windows** / **Below other windows**), or the **Desktop
widget** row of Settings › System (**Start** / **Stop**, **start at login**, **On top** / **Normal**
/ **Below**). A running widget follows a change within a second or two, as it does an edit of
`[widget]` in `config.toml`.
Settings › System starts it on this computer's desktop even when wjtestd runs as a service:
it takes the session's display from the logged-in desktop, so someone has to be logged in there.

The widget is a small panel on the desktop, intended for computers used for testing. At a glance
it says:

```
  ┌─────────────────────────────────────────────────┐
  │ ● testbox · 2 testing · AI agent asks · claude  │
  ├─────────────────────────────────────────────────┤
  │ myapp check   debian-13-xfce   alice   4m       │
  │   ██████████░░░░░░░░░░  48%  C5: playback       │
  │ run           windows-11   alice@laptop  12m    │
  │   ███████████████░░░░░  75%  building           │
  │ [AI] claude   asks: others · 1 VM               │
  ├─────────────────────────────────────────────────┤
  │ CPU 38% ▁▂▃▅▆▅▃  mem 61%  disk 412 GB           │
  │ lab1     idle            CPU 3%   mem 22%       │
  │ mac1     testing (dana)  CPU 71%  mem 80%       │
  └─────────────────────────────────────────────────┘
```

- **who tests what here:** each test (a check, a deploy, a run) with its machine, who started
  it (`alice`, or `alice@laptop` for a test from another computer), for how long, and its
  progress bar and status line;
- **groups:** a [group](groups.md) is one line on each computer it has nodes on, with how many;
- **what waits and what builds:** leases queued for a machine, image builds, machines leased
  but idle;
- **AI agents at work:** under this computer, an **AI** line for each agent with something
  running (its VMs, containers and jobs), a request waiting for an answer, or a screen used in
  the last 10 minutes. An agent that asks to be allowed comes first, its chip pulsing pink with
  what it asks, and the header says so too;
- **the load:** CPU (with the last two minutes as a line), memory, and the disk wjtest uses;
- **the lab:** a line for each node this computer uses and each physical machine it drives:
  idle, testing (and who), building, or unreachable, with its CPU and memory.

The dot in its header is green when the computer is idle, blue when it's in use (leased,
building, queued) and amber while something tests. When nothing happens it shrinks to one
line ("idle · CPU 3%"). Click a test or a node to open it in the UI; drag it to move it.

Its right-click menu sets where it stays: **always on top**, **normal** or **below** other
windows, a corner and a screen, its theme (light, dark, or automatic: as the desktop is, and
changing with it), its opacity, its size (automatic, full or compact), whether
the lab shows, and what it does while a test uses this desktop. They're kept in `[widget]` in
`config.toml` ([Configuration](configuration.md#widget)).

**While a test uses this desktop** (a check on this computer as a physical machine, or its
screen leased on its Screen tab in Running) the widget gets out of the way, so it's in no screenshot
and covers no window being checked: on macOS and Windows it becomes a small amber dot that
screenshots leave out; on Linux, where nothing keeps a window out of screenshots, it hides.
It never takes the keyboard focus. A VM's or container's tests use their own desktops, so on
a computer that runs them the widget stays.

On a physical machine without wjtest, `wjtest physical widget <name> install` puts the widget
there, as do **Install widget** in its menu in the Machines page's Physical section and **Widget status** /
**Remove widget** beside it ([Physical machines](physical-machines.md#the-widget-there)).

Where it works:

- **X11** (Linux, Raspberry Pi): everything. Without a compositor its corners are square.
- **Wayland:** applications can't place their own windows, so the corner and the stacking are
  up to the desktop (GNOME ignores both; KDE honours a window rule).
- **macOS:** a window without a Dock icon, on every Space. Installing it at login shows
  macOS's "Background Items Added" notice once.
- **Windows:** no taskbar button.

## The UI on other devices

The UI can also be opened from a phone or another computer on the local network, after
pairing the device once. See [The UI on the local network](sharing.md#the-ui-on-the-local-network).
