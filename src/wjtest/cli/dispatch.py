"""wjtest: one command per task."""

from __future__ import annotations

import argparse
import contextlib
import sys

from .. import __version__, config
from ..catalog import guests
from ..host import hostos
from .. import project, ui
from .. import util

USAGE = """\
usage: wjtest <command> [args]

Any project, no wjtest.toml needed (wjtest run --help for all options):
  run --on T[,T...] [options] -- '<command>'
                                  run a command on this host, in a container (a target or
                                  image:<ref>) or a VM (a machine: fresh lease; or a ref),
                                  with the source copied in; recorded (the UI's Activity page)
                                  --packages P,..  --artifacts GLOB  --keep-failed  --git URL#REF
  run <recipe> [options]          a saved run (--save NAME saves one), or example:<name>
  runs [--all] | runs show|log|stop|again|discard|commit|rm <run> | runs recipes
  recipes [list] | recipes add URL [--name N] | recipes update|remove NAME | recipes show NAME
                                  recipes, and pack repositories (their recipes are N:<name>)
  shell <run>                     a shell in what a run kept (--keep, --keep-failed)
  term --on T [--keep] [--desktop] [--copy|--map|--no-map] [--root] [-- command]
  term --on NODE [--map|--copy] [--shell S] [-- command]
                                  a shell in a container (a target, or an image: debian:13) with this
                                  folder mapped in at the same path; removed on exit unless
                                  --keep (the same folder comes back to it); --desktop: its
                                  desktop too (the Docker page shows it, apps open there)
  term --on VM [--copy|--map [nfs|webdav|sync]|--no-map] [--keep] [--x11] [-- command]
                                  a shell in a fresh VM (a machine, env@vm:machine or an alias:
                                  win11-msys2) in this folder: mapped in (Windows: W:; Linux,
                                  macOS: ~/work/<name>; from another computer over SSH) or with
                                  --copy copied in (nothing comes back); released on
                                  exit unless --keep; VM/<name>: a persistent one by
                                  that name, kept, come back to (on a node too: mac1/macos-27/x);
                                  --map (macOS): NFS (default), WebDAV, or sync (WebDAV
                                  and a copy at ~/sync/<name>: wjtest-sync); wjtest-remount;
                                  --x11 (Linux): its programs open on this desktop
  alias list | set <name> <value> | rm <name> | log [name]
                                  custom short names: a target, a machine, or a container layer
                                  (env:<env>@<target>, image:<id>); every change logged
  registry status|start|stop|clean
                                  the Docker Hub mirror VMs pull through (runs with
                                  --packages docker; 10.0.2.2:5000 in a VM)
  licenses [list] | accept <id> | withdraw <id>
                                  licences a toolset needs accepted first (android-sdk: Google's
                                  Android SDK licence); the user's to accept, once per computer
  toolset [list [--custom]] | show <id> | add <id> --from FILE.toml [--script FILE]... | review <id> | remove <id>
                                  the toolsets environments are made of: wjtest's and this
                                  computer's own ([toolsets.<id>]; reviewed before one is built here)
  hostenv [list] | build <env> [toolset...] | run <env> -- <cmd> | rm <name>... | clean
                                  environments on this computer: toolsets from conda-forge in a
                                  folder of wjtest's, apart from the computer's own tools

Android (an emulator in a Linux VM: android-35@vm:<machine>; docs/mobile.md):
  android lease android-35@vm:<machine> [--headless] [--keep]
                                  a fresh VM with the android-emulator environment and its device
                                  started (in its desktop unless --headless); prints the VM's ref
  android shot <ref> [-o FILE]    the device's screen (adb), <ref> the VM's
  android tap <ref> X Y | android swipe <ref> X Y X2 Y2 | android text <ref> TEXT
  android key <ref> KEY...        back, home, app_switch, enter, delete, power, volume_up, ...
  android elements <ref> [--all] | android find <ref> TEXT [--tap]
                                  the device's UI tree (uiautomator): what's on screen, where
  android install <ref> APK | android start <ref> PACKAGE [ACTIVITY] | android stop <ref> PACKAGE
  android log <ref> [PACKAGE]     logcat (the package's, if given)
  android adb <ref> -- ARGS...    adb, for the device in that VM
  android seen | android add NAME SERIAL [--no-awake] [--no-tidy] | android set NAME | android remove NAME
                                  a phone plugged into this computer, joined as host/NAME
                                  another computer's: <node>/host/<serial or name> as <ref>,
                                  --node NODE for list, seen, add, set, remove and kept

A project's tests (run here, in the project's directory; results in <project>/.wjtest/):
  test [target...] [--containers|--vms] [--only C1,C4]
                                  the project's checks on its targets, end to end: [targets]'s
                                  containers (built and checked side by side) then its machines
                                  (one after another: a fresh lease, deploy, check, release) and
                                  Android devices (the APK built once; each device started,
                                  checked, stopped), or
                                  only the ones named (docker:<name>, vm:<name> to say which);
                                  one run, one report. Containers: --watch, --rebuild; machines:
                                  --keep-failed, --emulated, --node N, --auto
  deploy <ref>                    copy the project over, build, install; an Android device
                                  (host/<serial>, <node>/host/<serial>): [deploy.android]'s APK
                                  built here, installed and started
  check <ref> [--only C1,C4] [--repeat N]
                                  the project's checks on a running, held instance; on an
                                  Android device, [check.android]'s
  task [--lease] <name> <ref> [args...]   a project task from wjtest.toml ([tasks.<name>]); --lease: on a
                                  fresh lease of the machine, deployed first, released after
  prepare <machine> [--force]     build the project's layer ([prepare]) on the machine; lease
                                  and vm up do this when needed
  targets [--build]               [targets]: the machine that fits each, built or not; --build adds
                                  and builds what's missing

Groups (several instances of an application on one network, in containers):
  group up [name] [--count N] [--env NAME=VALUE]... [--on T] [-- command]
                                  install the project once and start N nodes from it, on a network
                                  of their own where they are node1, node2, ...; from
                                  [groups.<name>] in wjtest.toml, or from options (--packages
                                  --install --port --ready --in-order --memory --root --no-src);
                                  returns when every node is ready; a group that is up is replaced
                                  --across local,lab1 --per-computer N: over several computers;
                                  --network N: on a network with other groups; without a command,
                                  an image:<ref> runs its own
  group test [name] [--steps S] [--keep-failed] [--repeat N]
                                  a fresh group, its test ([groups.<name>.test]), its logs, removed
  group ps | group logs <group>[/node] [-f] | group exec <group>/<node> [-- command]
                                  the groups that are up; what their nodes write, merged; a
                                  command (or a shell) in a node
  group stop|kill|start|pause|resume <group>[/nodes]
                                  nodes: 2, 2,3, 1-3 or all
  group netdown|netup <group>/<nodes> | group split <group> 1 2,3 | group heal <group>
  group net <group>/<nodes> delay=200ms loss=5% | group net <group>/<nodes> ok
                                  the network: cut off, separated, bad (also jitter= corrupt=
                                  duplicate= rate=1mbit)
  group do <group> 'netdown 2; sleep 3s; netup 2'
                                  several of these in turn; also ready, exec 2 <cmd>, until 10s exec 2 <cmd>
  group down <group> | group down --all
                                  remove it; groups also end by themselves after 8 hours

Networks (groups, other containers and VMs that find each other by name):
  network up [name] [--internal]  a network; --network <name> puts a group, a term, a run or a VM on it,
                                  --as NAME names a term, run or VM there. [networks.<name>] in
                                  wjtest.toml lists groups: started in that order, each when the one
                                  before is ready. --internal: no way out
  network test [name] [--steps S] [--keep-failed] [--repeat N]
                                  fresh groups, the test across them ([networks.<name>.test]), its
                                  logs, removed
  network ps [name] | network logs <network>[/names] [-f]
  network stop|kill|start|pause|resume|netdown|netup <network>/<names>
  network split <network> db,app1 app2 | network heal <network>
  network net <network>/<names> delay=200ms loss=5% | ok
  network do <network> 'kill db; until 10s exec app1 <cmd>'
                                  as for a group; names: db, app1,app2, app (all of a group), all
  network down <network> | network down --all
                                  remove it and its groups; terminals, runs and VMs go on without it

Machines:
  machine available               the catalog: what can be added
  machine add <blueprint> [--desktop D|console] [--name N] [--memory 6G] [--disk 40G]
              [--theme light|dark] [--background '#rrggbb'] [--no-build]
  machine add custom --name N --image URL --family apt|dnf --desktop-packages "..." --dm gdm
                     [--x11 SESSION] [--wayland SESSION]
                                  define a machine (in ~/.config/wjtest/machines/) and build it
  machine list | show <name>      defined machines, built or not; one in detail
  machine password <name> [computer|default|random|own] | --computer [default|random|own]
                                  tester's password on a VM: what it has; a choice, from its
                                  next setup (wjtest vm setup <name>)
  blueprint list | show <name> | preview <name> [--desktop d] | copy <name> <dir> | save <dir> | delete <name>
            | export <name> | import <file|url|git[#path]> | updates <name> | verify <name> [--desktop d]
                                  what machines are made from: their source,
                                  packages, desktops, hooks; custom ones in ~/.config/wjtest/blueprints/
  machine remove <name> [--images]
  physical enable [--name N] | disable
                                  this computer as a test machine (off until enabled): leased,
                                  deployed to and checked like a VM, over SSH as the current account;
                                  NOT a sandbox (tests can do anything the account can)
  physical add <name> <user>@<host>[:port] | remove <name> | script linux|macos|windows
                                  another real computer (Linux, macOS, Windows) as one
  physical list | test <name> | setup <name> | key
  physical widget <name> [install [--pip] | uninstall | status]
                                  the desktop widget there: who tests it from here, its load
  physical share <name> <user>... | --off
                                  let these computers paired with this node lease it
  image list | gc [--dry-run]     image versions and layers; remove what nothing uses
  image rm <guest> <version> [--with]
                                  delete a version that isn't current (--with: its stopped VMs
                                  and project layers too)
  image push <node> <machine> [--version V] [--current|--not-current] [--replace-key]
                                  copy a built image to a node (an admin there): resumable,
                                  checked; the node leases it without building it
  image pull <node> <machine> [--version V]
                                  a node's built image, here
  copy image <machine>[@V] | layer <machine>/<layer> | vm <machine>[/<vm>] | docker <key|id>
       [--from <computer>] [--to <computer>] [--as <name>]
                                  between this computer and its nodes, or node to node: what it
                                  stands on goes first; resumable, checked

Instances, images and containers (run by wjtestd):
  vm create|update|rm <guest>     build (base and setup layers), rebuild as a new version, delete
  vm setup <guest>                wjtest's setup layer again, on the base the machine has: a new
                                  image version sharing it (instances stay on theirs until reset)
  vm up|down|kill|reset <ref>     start, shut down, stop at once, back to the image
  vm discard <ref>                delete a stopped VM (default too: the bare name makes a new one)
  vm session <guest> x11|wayland  session for the next auto-login (Linux guests)
  vm make-current <guest> [version]
                                  make a finished version current (default: the one before the
                                  current one); VMs on the other keep theirs until reset
  vm list                         guests, images, instances, evaluation expiry
                                  (--force: even while a test holds the instance)
  container build|setup|update|rm|list [target...]
  container tree [target...]      each target's base, setup and project images (ids, current)
  container make-current <target> <setup-id>
                                  an older setup and its base become the current ones
  container rm-image <target> <base-or-setup-id>
                                  remove an older base or setup, with what's on it
  container tools <name> <toolset>... [--packages "a b"] [--env ENV]
                                  a tools layer on a target's setup (or on any name), shared by
                                  whoever asks the same; --env keeps it as [envs.ENV] named ENV
  container tools --list | --update KEY | --rebuild KEY | --rm KEY
  env list | set <name> [toolset...] [--packages "a b"] [--on TARGET] |
  env on|off <name> <target> | rename <name> <new name> | rm <name>
                                  this computer's environments ([envs] in config.toml)
  container ps [--all]            wjtest's running containers (--all: stopped ones too)
  container stop <container>      stop and remove a running container (term --keep's, Start's)
  container port <container> [list | add <port> [<port here>] | on|off|rm <port> | network on|off]
                                  a running container's ports opened on this computer
  container save <container> [--alias NAME]
                                  a container saved as a layer (checked by wjtest's session)
                                  the container images: a clean desktop base, wjtest's setup on it
                                  (setup: the setup again on the base there is; update: both,
                                  with a fresh distribution image)
  lease <guest> [--display gtk]   a fresh instance, held until released or idle (headless;
                                  watch it in the UI); prints its ref <guest>/<lease>. In a
                                  project, on the project's layer (--no-prepare: without;
                                  --on LAYER: on that one, e.g. a saved layer).
                                  --network N [--as NAME]: a Linux VM on a network or a group's
  leases [--all]                  who holds what, what waits, time left
  release <lease|ref> [--force]   stop and discard a leased instance
  extend <lease|ref>              once: 8 more hours (if nobody waits for the guest)
  jobs [--all] | job <id> | cancel <id>
                                  what wjtestd runs; follow one; stop one

The workbench: VMs on any layer, and layers saved from them:
  vm up <guest>/<name> --on <layer> [--keep | --read-only]
                                  a persistent VM on any layer: a project or saved layer's
                                  key, base, setup (or base@<version>, setup@<version>);
                                  temporary like a lease unless --keep; --read-only keeps nothing;
                                  --network N [--as NAME]: a Linux VM on a network or a group's
  vm tools <env>@vm:<machine>     an environment's tools layer on a Linux or Windows VM, built when missing
  vm tools <machine> <toolset>... [--packages "a b"] [--env ENV]
                                  chosen tools; --env keeps them as [envs.ENV] named ENV
  vm tools --rebuild <machine>/<key>
                                  an environment's layer built again from what it recorded (out of
                                  date: today's wjtest or a new setup builds another); its aliases move
  vm save-layer <ref> <name> [--note T] [--continue]
                                  shut it down and make it a saved layer (--continue: start it
                                  again on that layer)
  vm checkpoint <ref> <name> [--note T]
                                  a running VM's writes so far as a saved layer; it carries on
  vm keep <ref> on|off            keep a VM until discarded, or make it temporary again
  vm port <ref> [list | add <port> [<port here>] | on|off|rm <port> | network on|off]
                                  a VM's ports opened on this computer (another computer's VM too)
  layer list [<machine>]          project and saved layers
  progress <ref> [PERCENT] [STATUS...] | --clear
  report [RUN] [--pdf] [--rebuild] [--print]   a run's report (wjtest-report.pdf/.html), the latest by default
                                  what runs against an instance, shown in the UI (in a guest:
                                  curl -d '40 building' http://10.0.2.100/)
  disk ls|cat <machine> <disk> [path]
                                  browse a disk's files read-only (a layer, or vm:<name> stopped)
  disk diff <machine> <disk> [<other>] [--files]
                                  files and packages a disk changed against its parent (or <other>)
  disk export <machine> <disk> [-o FILE] [--compress]
                                  the disk and all below it as one standalone qcow2
  disk get <machine> <disk> <path> [-o FILE]
                                  a folder as a .zip (or a file) out of a disk
  layer note|expires|rm <machine> <name> [...]
                                  describe, expire (YYYY-MM-DD or never) or delete a layer
                                  (rm --with: the stopped VMs and project layers on it too)

Using instances:
  shot <ref> [-o file.png]        a picture of a VM's screen, or container:<name>'s (default: into
                                  the current directory)
  click <ref> X Y [--double|--right|--middle|--move] [--drag X2 Y2] [--scroll up|down] [--shot F]
                                  click on its screen (pixels of that picture)
  windows <ref>                   the windows on its desktop: title, app, position and size
  elements <ref>                  its buttons, fields and menus (accessibility tree), each with where it is
  find <ref> TEXT                 where TEXT is on its screen (click <ref> --on TEXT clicks it)
  compare A.png B.png             how two pictures differ, and where (--out diff.png)
  wait <ref> --still [S] | --change | --window TITLE | --gone TITLE [--shot F] [--timeout S]
                                  until its screen is like that
  wait <id> [--timeout S]         until a background command (b-...), a job or a run has ended:
                                  its result and exit status (75: not yet)
  type <ref> TEXT [--enter] [--shot F]
                                  type text into it
  key <ref> KEY... [--shot F]     press keys in it: return, ctrl+s, alt+f4
  ssh <ref> [-- command...]       cp [-r] <src> <dest> (<ref>:<path> on one side)
  relay <ref>                     stdin/stdout to the instance's SSH (for ssh's ProxyCommand)
  open <ref> --git URL [--ref R] [--dir D] | --url URL | --file PATH|URL [--install|--show|--check]
                                  clone a repository into it (~/<name>), open a web page in its
                                  browser, or copy a file in (install it, open it, or install
                                  and check it as a run): what the UI's Start does

Remote nodes; refs there start with the node: lab1/ubuntu-gnome:
  scan                            the computers visible on this network (share visible there)
  pair <host> [--name N]          pair with a node made visible: it's allowed there after
                                  comparing the 6-digit code shown here
  pair <pairing code>             pair with a code made on the node (wjtest paired code): at once
  node list | rm <name>           the nodes this computer uses, and what each lets it do
  node update <name> [--now]      send this computer's wjtest to a node (control of it): it
                                  switches to it when nothing runs there, and starts again
  id                              this computer's certificate fingerprint
  cert rotate                     a new key and certificate (pair again everywhere)
  share [on|off|status]           remote access to this computer (ports 7311, 7312 for pairing);
                                  off keeps the paired computers
  share visible [<time>|off] [--node N]
                                  visible for 10 minutes (or the time given): found by scans,
                                  and requests to pair are taken; ends once one is paired
Where tests run (a plain machine name is placed; `<computer>/<machine>` or --node pins it):
  locations [MACHINE...]          this machine and the remote computers, in the preferred order,
                                  with free memory, slots and what's built (or the machines named)
  locations order NAME...         set the preferred order (`local` is this machine)
  where MACHINE... [--emulated]   where each would run now, and why the others were skipped
The web UI on the local network (a phone, another computer; paired browsers only):
  lan [on|off|status] [--port N]  turn it on or off (HTTPS, port 7314 by default)
  pair                            a one-time QR code (10 minutes) to pair a phone with
The machine's own screen in the UI's Screen page (wjtestd relays its VNC server):
  screen [status] | password [<pw>|-] [--clear] [--node N] | policy admins|users|off
                                  the host's VNC server (127.0.0.1:5900) and its password
On a node (--node N does it on node N, which this computer has control of):
  paired                          pairing requests waiting (with their codes), paired computers
  paired allow <id> [--control]   allow a request after comparing its code; deny <id>
  paired set <name> [--[no-]test] [--[no-]control]
                                  what a paired computer may do: test (use the machines),
                                  control (manage this node); neither: paused
  paired rename <name> <new> | unpair <name>
  paired code [--control]         a one-time pairing code (15 minutes) for wjtest pair
  paired set <name> [--vms N] [--kept N] [--kept-gb N]
                                  its own limits (0: none; default: the node's again)
  settings [<key> [<value> | --reset]]
                                  this computer's limits and policies (the UI's Limits tab)
  node install [--listen ADDR] [--print] [--screen] [--password PW|-]
                                  run this machine as a shared node: a system service as the
                                  wjtest user, WJTEST_HOME=/var/lib/wjtest (as root); on macOS
                                  a wjtest user that logs in automatically (--screen: its screen
                                  in the UI, Screen Sharing reachable only through wjtestd)

AI agents (docs/agents.md):
  agent-info                      a guide for an AI agent, and what's on this computer
  agent-info --write FILE         put the guide in a project's AGENTS.md (or CLAUDE.md, a
                                  skill's SKILL.md), where an agent reads it by itself
  mcp                             wjtest as an MCP server (stdin and stdout) for an agent:
                                  claude mcp add wjtest -- wjtest mcp
  agent status                    what agents may do here, their limits, what they made
  agent allow|deny <what>... [--for 30m]
                                  let agents do more (others, change, keep, screen, admin)
  agent limits [--vms N] [--containers N] [--hours H]
                                  how many an agent may have at once, and for how long
  agent cleanup [--agent NAME]    end what agents have running: VMs, containers, kept runs and
                                  background commands (an agent: only its own)

wjtest itself:
  doctor                          what is installed, KVM access, disk space
  doctor install qemu|docker      macOS: install QEMU, or Colima and Docker, with Homebrew
  ui [--print] [--sign-out]       the web UI: the node's management console (starts wjtestd)
  tray [install [--qt]|uninstall] the tray icon; install: start it at login (--qt: PySide6
                                  into wjtest's own environment first)
  widget [install [--qt]|uninstall]
                                  the desktop widget: who tests what here, the load, the lab;
                                  install: start it at login
  daemon run|start|stop|status    wjtestd itself (commands start it when needed)
  service install|uninstall       run wjtestd as a systemd user service (install again: restart it)
  dev lab up|check|update|status|down
                                  a lab of nodes in VMs of this machine, to rehearse shared nodes
                                  (the lab network)
  dev reload [--no-reinstall] [--no-tray]
                                  after changing wjtest: reinstall the command from this checkout,
                                  install or restart the service, restart the tray
  storage | clean [--all]         disk use of WJTEST_HOME; remove downloads (--all: images too)

Environment: WJTEST_HOME (default ~/.local/share/wjtest), WJTEST_CONFIG (default
~/.config/wjtest: machine definitions, blueprints/, config.toml), WJTEST_ENGINE (docker|podman),
WJTEST_VM_DISPLAY, WJTEST_VM_AUDIO, WJTEST_VM_CPUS, WJTEST_VM_MEMORY, WJTEST_VM_CPU (QEMU's -cpu),
WJTEST_SSH_PORT, WJTEST_PROVISION_DISPLAY, WJTEST_PROVISION_MINUTES, WJTEST_WIN_ISO,
WJTEST_VNC_VIEWER, WJTEST_UI_PORT (default 7310).

<ref> is <guest>/<name>, or <guest>: the VM named default, made kept (in a window) when first
used, which resets to the current image.
--local (first) runs a command without wjtestd: no holds, no jobs.
--json (first, or after the command): the result as one JSON object on stdout.
--detach: on a command that takes a while, starts it in the background and says its id (wait).
--dry-run: on a command that deletes, says what it would delete and does nothing.
"""


# Infrastructure operations: jobs in wjtestd. A project's tests
# (test, deploy, check, task) run here, holding what they use through wjtestd.
DAEMON_COMMANDS = {"vm", "container"}
CLIENT_COMMANDS = {"lease", "leases", "release", "extend", "jobs", "job", "cancel", "ui", "tray", "widget", "daemon",
                   "service", "relay", "relay-run", "dev"}
NODE_COMMANDS = {"node", "paired", "settings", "id", "cert", "lan", "share", "locations", "where", "pair", "scan", "screen"}
LOCAL = False   # --local: no wjtestd at all (no holds); also how wjtestd runs its jobs
REUSE = ""      # vm up --reuse exact|more


# What follows these is another program's, or text: options of wjtest's own come before it.
PASS_ON = {"ssh": 1, "task": 2, "type": 1, "shell": 1}
STATUS = {0: "done", ui.USAGE: "usage", ui.ERROR: "error", ui.BUSY: "busy", ui.REFUSED: "refused", 130: "cancelled"}


def own_options(argv: list[str]) -> int:
    """How many of the words are wjtest's own options' place: up to --, and for a command that
    passes the rest on, up to its first words."""
    end = argv.index("--") if "--" in argv else len(argv)
    if argv and argv[0] in PASS_ON:
        n = PASS_ON[argv[0]]
        for i, a in enumerate(argv[1:end], 1):
            if not a.startswith("-"):
                n -= 1
                if n == 0:
                    # `type` takes its own options after the text too.
                    return end if argv[0] == "type" else i
    return end


def take(argv: list[str], option: str) -> tuple[list[str], bool]:
    """(the command without `option`, whether it had it) among wjtest's own options."""
    end = own_options(argv)
    if option not in argv[:end]:
        return argv, False
    i = argv.index(option)
    return argv[:i] + argv[i + 1:], True


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    front = argv[:1] == ["--json"]
    argv, as_json = (argv[1:], True) if front else take(argv, "--json")
    if as_json:
        return json_main(argv)
    try:
        return guarded(argv)
    except ui.Fatal as e:
        print(f"{ui._c('31')}error:{ui._c('0')} {e}", file=sys.stderr)
        return e.code
    except BrokenPipeError:
        return 0
    except FileNotFoundError as e:
        gone = removed_under_wjtest(e)
        if not gone:
            raise
        print(f"{ui._c('31')}error:{ui._c('0')} {gone}", file=sys.stderr)
        return ui.ERROR


def removed_under_wjtest(e: OSError) -> str:
    """A missing file in a project's .wjtest/ folder (deleted while the command used it), said in
    a line; "" for any other."""
    from pathlib import Path
    path = Path(str(e.filename or ""))
    if ".wjtest" not in path.parts:
        return ""
    folder = Path(*path.parts[:path.parts.index(".wjtest") + 1])
    return f"{folder} was removed while wjtest used it ({path} is gone)"


def json_main(argv: list[str]) -> int:
    """The command, with one JSON object on stdout whatever happens: what it and the programs it
    runs print is kept (its last 64 KB) as "output"; the log lines stay on stderr."""
    import json
    import os
    import tempfile
    ui.DATA, ui.JSON = None, True
    real, error = sys.stdout, None
    real.flush()
    with tempfile.TemporaryFile() as f:
        try:
            saved = os.dup(1)
        except OSError:
            saved = None
        out = open(os.dup(f.fileno()), "w", encoding="utf-8", errors="replace", newline="")
        try:
            if saved is not None:
                os.dup2(f.fileno(), 1)
            sys.stdout = out
            try:
                rc = guarded(argv)
            except ui.Fatal as e:
                rc, error = e.code, str(e)
            except SystemExit as e:                 # argparse: wrong usage, or --help
                rc = e.code if isinstance(e.code, int) else 0 if e.code is None else 1
            except Exception as e:  # noqa: BLE001 - still one object
                gone = removed_under_wjtest(e) if isinstance(e, FileNotFoundError) else ""
                if not gone:
                    import traceback
                    traceback.print_exc()
                rc, error = ui.ERROR, gone or f"{type(e).__name__}: {e}"
        finally:
            with contextlib.suppress(OSError, ValueError):
                out.close()
            sys.stdout = real
            if saved is not None:
                os.dup2(saved, 1)
                os.close(saved)
            ui.JSON = False
        f.seek(0, 2)
        size = f.tell()
        f.seek(max(0, size - 65536))
        text = f.read().decode(errors="replace")
    from ..run.record import ANSI
    text = ANSI.sub(b"", text.encode()).decode()
    rc = int(rc or 0)
    res = {"ok": rc == 0, "status": STATUS.get(rc, "failed"), "exit": rc, "command": argv, "data": ui.DATA,
           "output": text, "error": error}
    if size > 65536:
        res["output_cut"] = True
    from .. import agents
    if left := agents.relied_on():
        res["allowed_for"] = left                       # seconds left of the allowances it needed
    print(json.dumps(res, default=str), flush=True)
    return rc


def guarded(argv: list[str]) -> int:
    """The command, after what's for every command: its help, --dry-run, what an agent may do."""
    import os
    from .. import agents
    from . import clihelp
    if not argv or argv[0] in ("-h", "--help") or argv == ["help"]:
        print(clihelp.SHORT, end="")
        return 0
    if argv[0] == "help":
        text = USAGE if argv[1] in ("--all", "-a") else clihelp.help_for(USAGE, argv[1:])
        if not text:
            ui.die(f"no command {argv[1]} (wjtest help --all lists them)", code=ui.USAGE)
        print(text, end="")
        return 0
    # A command that has no --help of its own (argparse's) shows its part of the list.
    if {"-h", "--help"} & set(argv[1:own_options(argv)]) and tuple(argv[:2]) not in OWN_HELP and (argv[0],) not in OWN_HELP:
        if text := clihelp.help_for(USAGE, argv):
            print(text, end="")
            return 0
    layout = config.Layout()
    agent = "" if os.environ.get("WJTEST_JOB") else agents.current()
    rest, dry = take(argv, "--dry-run")
    from . import plans
    if dry and rest[:2] and tuple(rest[:2]) not in plans.OWN_DRY_RUN and rest[0] not in ("run", "ssh", "task", "type", "shell", "node", "dev"):
        return plans.show(rest, layout)
    argv, detach = take(argv, "--detach")
    agents.RELIED.clear()
    agents.check(argv, layout, agent)
    if agent:
        for perm, left in agents.relied_on().items():
            if left <= agents.WARN_S:
                ui.warn(f"the user's allowance for agents to {perm} ends in {max(1, left // 60)} min: tell the user "
                        "before it does if more time is needed (the user extends it on the Agents page or the tray)")
    if detach:
        from . import background
        return background.start(argv, layout)
    if ui.JSON:
        from . import jsonviews
        if found := jsonviews.view(argv, layout):
            ui.emit(found[0])
            return 0
    from ..desktop import activity
    with activity.shown(argv, layout):
        rc = _main(argv)
    if rc == 0:
        agents.record(argv, layout, agent)
    return rc


# Commands with a --help of their own (argparse's).
OWN_HELP = {(x,) for x in ("run", "test", "check", "prepare", "lease", "clean", "open", "report", "term", "shot",
                           "click", "type", "key", "windows", "elements", "find", "compare", "wait", "agent", "agent-info", "mcp", "screen", "paired", "pair", "settings", "dev",
                           "copy")} | {
    ("container", "save"), ("container", "tools"), ("vm", "tools"), ("env", "set"), ("image", "push"), ("image", "pull"), ("machine", "add"),
    ("machine", "remove"), ("node", "add"), ("node", "install"), ("node", "uninstall"), ("node", "update"),
    ("group", "up"), ("group", "test"), ("group", "logs"), ("group", "exec"), ("network", "up"), ("network", "test"), ("network", "logs"),
    ("blueprint", "copy"), ("blueprint", "export"), ("blueprint", "import"), ("blueprint", "preview"),
    ("blueprint", "save"), ("blueprint", "verify")}


def _main(argv: list[str]) -> int:
    global LOCAL
    LOCAL = bool(argv) and argv[0] == "--local"
    hostos.setup_path()                            # Windows: QEMU's folder on PATH
    if hostos.WINDOWS:
        # Redirected output (a log, SSH) is in the ANSI code page there (cp1252): no ✓ ✗ › —
        # UTF-8 instead, never failing on a character.
        for stream in (sys.stdout, sys.stderr):
            with contextlib.suppress(AttributeError, ValueError):
                if (stream.encoding or "").lower().replace("-", "") != "utf8":
                    stream.reconfigure(encoding="utf-8", errors="replace")
    if LOCAL:
        argv = argv[1:]
    # Cancelled (a job's Cancel: Ctrl+C, then this 10 s later): as Ctrl+C, so a build stops its
    # VM and removes what it half built instead of leaving them behind.
    import signal as _signal

    def _term(*_):
        raise KeyboardInterrupt
    with contextlib.suppress(ValueError):          # not the main thread (tests): leave it be
        _signal.signal(_signal.SIGTERM, _term)
        # Ctrl+C as Ctrl+C, even when started with it ignored (a background job of a shell).
        _signal.signal(_signal.SIGINT, _signal.default_int_handler)
    try:
        if argv and argv[0] in NODE_COMMANDS:
            from . import nodecmds
            return nodecmds.run(argv, config.Layout())
        # Make current and deleting a version: wjtestd's own checks (a build under way, VMs
        # leased or running) apply, as in the UI.
        if not LOCAL and argv[:2] == ["vm", "make-current"] and not {"-h", "--help"} & set(argv):
            from . import workbench
            return workbench.make_current(argv[2:], config.Layout())
        # Container layers: saving a container as a layer, listing tools layers and
        # aliases are this computer's, here; building a tools layer is a job of wjtestd's.
        if argv[:2] == ["vm", "tools"]:
            from . import layercmds
            return layercmds.vm_tools(argv[2:], LOCAL)
        if argv[:1] == ["background-run"] and len(argv) == 2:
            from . import background
            return background.run(argv[1], config.Layout())
        if argv[:1] in (["wait"], ["windows"]):
            from . import waitcmds, winlist
            return (waitcmds if argv[0] == "wait" else winlist).command(argv[1:], config.Layout())
        if argv[:1] in (["elements"], ["find"]):
            from . import elements
            return (elements.command if argv[0] == "elements" else elements.find_command)(argv[1:], config.Layout())
        if argv[:1] == ["compare"]:
            from . import screencmds
            return screencmds.compare_command(argv[1:])
        if argv[:1] == ["licenses"]:
            from . import licensecmds
            return licensecmds.command(argv[1:])
        if argv[:1] == ["toolset"]:
            from . import toolsetcmds
            return toolsetcmds.command(argv[1:])
        if argv[:1] == ["hostenv"]:
            from . import hostenvcmds
            return hostenvcmds.command(argv[1:])
        if argv[:1] == ["_hostrun"] and len(argv) == 2:        # a node's wjtestd: a run's command here
            from ..run import nodehost
            return nodehost.hostrun(argv[1])
        if argv[:1] == ["group"]:
            from . import groupcmds
            return groupcmds.command(argv[1:], config.Layout(), LOCAL)
        if argv[:1] == ["network"]:
            from . import networkcmds
            return networkcmds.command(argv[1:], config.Layout(), LOCAL)
        if argv[:1] == ["android"]:
            from . import androidcmds
            return androidcmds.command(argv[1:], config.Layout())
        if argv[:2] == ["container", "port"]:
            from ..client import Client
            from . import workbench
            return workbench.port(argv, Client(config.Layout()).ensure(), config.Layout())
        if argv[:2] == ["container", "ps"]:
            from . import containercmds
            return containercmds.ps(argv[2:], config.Layout())
        if argv[:2] == ["container", "stop"]:
            from . import containercmds
            return containercmds.stop(argv[2:], config.Layout())
        if argv[:2] == ["container", "save"] or argv[:2] == ["container", "tools"] and (LOCAL or "--list" in argv) \
                or argv[:1] in (["alias"], ["env"]):
            from . import layercmds
            if argv[0] in ("alias", "env"):
                return getattr(layercmds, argv[0])(argv[1:])
            return (layercmds.save if argv[1] == "save" else layercmds.tools)(argv[2:])
        if argv[:2] in (["container", "tree"], ["container", "make-current"], ["container", "rm-image"]) \
                and not {"-h", "--help"} & set(argv):
            from . import containercmds
            return containercmds.run(argv[1:], LOCAL)
        if not LOCAL and argv[:2] == ["image", "rm"]:
            from . import workbench
            return workbench.image_rm(argv[2:], config.Layout())
        # Aliases are this computer's config.toml: set here, not a job of wjtestd's.
        if not LOCAL and argv and argv[0] in DAEMON_COMMANDS and not {"-h", "--help"} & set(argv) \
                and argv[1:2] not in (["alias"], ["unalias"], ["aliases"]):
            from ..client import Client
            force = "--force" in argv
            c = Client(config.Layout()).ensure()
            argv = [a for a in argv if a != "--force"]
            if argv[:2] == ["vm", "port"]:
                from . import workbench
                return workbench.port(argv, c, config.Layout())
            if argv[0] == "vm" and len(argv) > 2 and argv[1] in ("save-layer", "checkpoint", "keep"):
                from . import workbench
                return workbench.vm(argv, c, config.Layout())
            picked = None
            if argv[:2] == ["vm", "up"]:
                argv, picked = with_target(argv)
                argv = with_env(argv, c)
            if argv[0] == "vm" and len(argv) > 2 and remote_ref(argv[2]):
                return remote_vm(argv, c, force)
            if argv[:2] == ["vm", "up"]:
                argv = with_layer(argv, c)
            rc = c.run_job(argv, force=force)
            if rc == 0 and picked and picked.want and picked.want.session:
                from ..catalog import targets
                from ..providers.qemu import VM
                ref = next(a for a in argv[2:] if not a.startswith("-"))
                targets.apply_session(picked.want, VM(guests.load(ref, config.Layout()), config.Layout()))
            return rc
        if argv[:2] == ["image", "push"]:
            if LOCAL:
                ui.die("wjtest image push goes through wjtestd (its link to the node): leave out --local")
            from ..sharing import imagepush
            return imagepush.command(argv[2:], config.Layout())
        if argv[:2] == ["image", "pull"] or argv[:1] == ["copy"]:
            if LOCAL:
                ui.die(f"wjtest {' '.join(argv[:2] if argv[0] == 'image' else argv[:1])} goes through wjtestd "
                       "(its links to the nodes): leave out --local")
            from ..sharing import transfer
            return transfer.pull(argv[2:], config.Layout()) if argv[0] == "image" else transfer.command(argv[1:], config.Layout())
        if not LOCAL and argv[:2] == ["image", "gc"]:
            from ..client import Client
            return Client(config.Layout()).ensure().run_job(argv)
        if argv[:1] == ["disk"]:
            from . import workbench
            return workbench.disk(argv[1:], config.Layout(), LOCAL)
        if argv[:1] == ["guest-progress"] and len(argv) == 2:
            # Run by QEMU for each connection to http://10.0.2.100/ in a guest (progress.py).
            from .. import progress
            return progress.guest_endpoint(argv[1])
        if not LOCAL and argv[:1] == ["progress"]:
            from .. import progress
            return progress.command(argv[1:], config.Layout())
        if not LOCAL and argv[:1] == ["layer"]:
            from . import workbench
            return workbench.layer(argv[1:], config.Layout())
        if argv[:1] == ["mcp"]:
            from . import mcpserver
            return mcpserver.main(argv[1:])
        if argv[:1] == ["agent"] or argv[:1] == ["agent-info"]:
            from . import agentcmds
            return (agentcmds.agent if argv[0] == "agent" else agentcmds.agent_info)(argv[1:], config.Layout())
        if argv[:1] == ["ssh"] and len(argv) > 1 and "host/" in argv[1]:
            from . import devicecmds
            if devicecmds.at(argv[1], config.Layout()):
                return devicecmds.ssh(argv[1], argv[2:], config.Layout())
        if argv and (argv[0] in ("click", "type", "key") or argv[0] == "shot" and not LOCAL):
            from . import screencmds
            if LOCAL:
                ui.die(f"wjtest {argv[0]} goes through wjtestd (leave out --local)")
            return screencmds.command(argv, config.Layout())
        if argv and argv[0] == "term":
            from . import termcmd
            return termcmd.main(argv[1:])
        if argv and argv[0] == "registry":
            from ..containers import registry
            return registry.command(argv[1:], config.Layout())
        if argv and argv[0] == "recipes":
            from ..run import core
            return core.recipes_command(argv[1:])
        if argv and argv[0] in ("run", "runs", "shell"):
            from ..run import core
            core.LOCAL = LOCAL
            layout = config.Layout()
            layout.init()
            if argv[0] == "run":
                return core.run_cli(argv[1:], layout)
            if LOCAL:
                ui.die(f"wjtest {argv[0]} reads wjtestd's records (leave out --local)")
            return (core.runs_command if argv[0] == "runs" else core.shell_command)(argv[1:], layout)
        if argv and argv[0] in CLIENT_COMMANDS:
            from . import clientcmds
            return clientcmds.run(argv, config.Layout())
        return dispatch(argv)
    except KeyboardInterrupt:
        return 130
    except Exception as e:
        from ..client import DaemonError
        if isinstance(e, DaemonError):              # what wjtestd refused, its status kept
            ui.die(e.args[0])
        raise


def dispatch(argv: list[str]) -> int:
    if not argv or argv[0] in ("help", "-h", "--help"):
        print(USAGE, end="")
        return 0
    if argv[0] in ("--version", "version"):
        print(f"wjtest {__version__}")
        return 0
    cmd, rest = argv[0], argv[1:]
    layout = config.Layout()

    if cmd == "doctor":
        if rest[:1] == ["install"]:
            from ..catalog import engines
            return engines.install(rest[1] if len(rest) > 1 else "")
        from . import doctor
        return doctor.doctor(layout)
    if cmd == "report":
        from ..reporting import cli as reportcli
        return reportcli.command(rest)
    if cmd == "storage":
        from . import doctor
        doctor.storage(layout)
        return 0
    if cmd == "clean":
        # Deletes things: anything it doesn't know (--help among them) stops it.
        p = util.Parser(prog="wjtest clean", description="Remove wjtest's downloads (cloud images, "
                                    "installer ISOs; built machines keep working) and with --all its container "
                                    "target images.")
        p.add_argument("--all", action="store_true", help="also remove the container target images")
        a = p.parse_args(rest)
        from . import doctor
        doctor.clean(layout, a.all)
        return 0

    layout.init()
    if cmd == "blueprint":
        from . import blueprintcmds
        return blueprintcmds.blueprint(rest, layout)
    if cmd == "machine":
        from . import machinecmds
        return machinecmds.machine(rest, layout, local=LOCAL)
    if cmd == "physical":
        from . import physicalcmds
        return physicalcmds.run(rest, layout)
    if cmd == "image":
        from . import machinecmds
        return machinecmds.image(rest, layout)
    if cmd == "targets":
        from . import machinecmds
        if [a for a in rest if a != "--build"]:
            ui.die("wjtest targets [--build]")
        return machinecmds.targets(project.need(), layout, build="--build" in rest)
    if cmd == "prepare":
        from ..catalog import prepare
        p = util.Parser(prog="wjtest prepare")
        p.add_argument("machine")
        p.add_argument("--force", action="store_true", help="build it again even if it exists")
        a = p.parse_args(rest)
        proj = project.need()
        from ..sharing import remotevm
        if remotevm.is_remote(a.machine, layout):
            g = remotevm.load(a.machine, layout, instance=False)
        else:
            g = guests.load(a.machine, layout)
        key = prepare.ensure(proj, g, layout, force=a.force, hold=None if LOCAL else hold)
        if key:
            ui.log(f"{g.name}: {proj.name}'s layer is {key}")
        else:
            ui.log(f"{g.name}: {proj.name} needs no layer here (no [prepare.{g.os}], or the image has it)")
        return 0
    if cmd == "test":
        from . import testcmd
        from ..run import core as runcore
        runcore.LOCAL = LOCAL          # its machines' deploy and check are recorded runs
        return testcmd.run(rest, layout, hold, hold_instance, local=LOCAL)
    if cmd == "vm":
        return vm(rest, layout)
    if cmd == "container":
        from ..providers import container
        if rest[:1] in (["alias"], ["unalias"], ["aliases"]):
            # Nicknames of the targets (aliases.py): wjtest container alias <target> <name>...
            from ..catalog import aliases
            if rest[0] == "alias" and len(rest) >= 3:
                for n in rest[2:]:
                    aliases.set_alias(n, rest[1])
                ui.log(f"{aliases.resolve(rest[1])}: {', '.join(aliases.of(aliases.resolve(rest[1])))}")
            elif rest[0] == "unalias" and len(rest) >= 2:
                for n in rest[1:]:
                    aliases.remove(n)
            elif rest[0] == "aliases":
                for t in container.TARGETS:
                    print(f"{t:<28} {', '.join(aliases.of(t)) or '-'}")
            else:
                ui.die("wjtest container alias <target> <name>... | unalias <name>... | aliases")
            return 0
        if rest[:1] == ["tools"]:
            from . import layercmds
            return layercmds.tools(rest[1:])
        if rest[:1] == ["save"]:
            from . import layercmds
            return layercmds.save(rest[1:])
        if not rest or rest[0] not in ("build", "setup", "update", "rm", "list"):
            ui.die("wjtest container build|setup|update|rm|list [target...] | tree | make-current | rm-image | "
                   "tools <name> <toolset>... | save <container> | alias <target> <name>... | unalias <name>... | aliases")
        return container.manage(rest[0], rest[1:])
    if cmd == "open":
        p = util.Parser(prog="wjtest open", description="Bring something into a running VM (or "
                                    "container:<name>): a repository cloned in, a web page opened in its browser, a "
                                    "file or folder copied in (installed, opened, or installed and checked), or the "
                                    "folder it was started with mounted.")
        p.add_argument("guest", help="the running VM (<machine>/<name>), or container:<name>")
        p.add_argument("--git", default="", help="a repository to clone (https://, ssh:// or user@host:path)")
        p.add_argument("--ref", default="", help="its branch, tag or commit")
        p.add_argument("--dir", default="", help="where it goes (default: ~/<its name>, a file: ~/Downloads/<its name>)")
        p.add_argument("--url", default="", help="a web page to open in the VM's browser")
        p.add_argument("--file", default="", help="a file or folder here, or a link to a file, to copy in")
        p.add_argument("--name", default="", help="--file: its name in the guest")
        p.add_argument("--install", action="store_true", help="--file: install it (or start its installer on the desktop)")
        p.add_argument("--show", action="store_true", help="--file: open it with the desktop's own app")
        p.add_argument("--check", action="store_true", help="--file --install: and check it, as a run with a report")
        p.add_argument("--hand-over", action="store_true", help="--check: the machine is used afterwards (its "
                       "screen handed over, the program left running)")
        p.add_argument("--try-from", default="", help="--check: the run whose [try] says which program to start, "
                       "with what (its folder, with run.json)")
        p.add_argument("--unpack", action="store_true", help="--file: an archive (.zip, .tar.gz…): unpacked beside it "
                       "(with --show, its folder opened)")
        p.add_argument("--mount", action="store_true", help="mount the folder the VM was started with (vm up --share) at --dir")
        p.add_argument("--read-only", action="store_true", help="--mount: read-only")
        p.add_argument("--from", dest="source", default="", help=argparse.SUPPRESS)
        a = p.parse_args(rest)
        from . import guestcmds
        return guestcmds.open_in(a.guest, layout, git=a.git, ref=a.ref, dest=a.dir, url=a.url, file=a.file,
                                 fname=a.name, install=a.install, show=a.show, check=a.check, mount=a.mount,
                                 read_only=a.read_only, source=a.source, unpack=a.unpack, hand_over=a.hand_over,
                                 try_from=a.try_from)
    if cmd in ("deploy", "check", "shot", "ssh", "cp", "task"):
        from . import guestcmds
        from ..run import core as runcore
        runcore.LOCAL = LOCAL          # deploy and check are recorded runs: none without wjtestd
        if cmd == "deploy":
            proj = project.need()
            from ..mobile import projectapp
            if dev := projectapp.ref_place(rest[0] if rest else None, layout):
                return projectapp.deploy(dev, proj, layout)
            with hold_instance(rest[0] if rest else None, f"{proj.name} deploy"):
                guestcmds.deploy(rest[0] if rest else None, proj, layout)
            return 0
        if cmd == "check":
            p = util.Parser(prog="wjtest check", description="The project's checks on a running "
                                        "held instance (after wjtest deploy <ref>). On every target, each on a "
                                        "fresh lease: wjtest test.")
            p.add_argument("guest", help="the running instance (<machine>/<name>, <node>/<machine>/<name>), "
                           "or an Android device (host/<serial>, <node>/host/<serial>)")
            p.add_argument("--only", help="only these checks, e.g. C1,C4")
            from .testcmd import repeat_count
            p.add_argument("--repeat", type=repeat_count, default=1, metavar="N",
                           help="run them N times: a flaky check shows as passed k of N")
            a = p.parse_args(rest)
            proj = project.need()
            from ..mobile import projectapp
            if dev := projectapp.ref_place(a.guest, layout):
                if a.only or a.repeat > 1:
                    ui.die("--only and --repeat: a machine's checks; a device's are I1-I5 and [check.android] command",
                           ui.USAGE)
                return projectapp.check(dev, proj, layout)
            with hold_instance(a.guest, f"{proj.name} check"):
                return guestcmds.check(a.guest, proj, layout, a.only, repeat=a.repeat)
        if cmd == "shot":
            p = util.Parser(prog="wjtest shot")
            p.add_argument("guest")
            p.add_argument("-o", "--output", help="the PNG to write (default: ./<instance>-<time>.png)")
            a = p.parse_args(rest)
            guestcmds.shot(a.guest, layout, a.output)
            return 0
        if cmd == "ssh":
            from .clientcmds import touching
            with touching(rest[0] if rest else None, layout):
                return guestcmds.ssh(rest[0] if rest else None, rest[1:], layout)
        if cmd == "cp":
            rec = "-r" in rest
            args = [a for a in rest if a != "-r"]
            if len(args) != 2:
                ui.die("wjtest cp [-r] <src> <dest>")
            from .clientcmds import touching
            remote = next((x for x in args if ":" in x and "/" in x.split(":", 1)[0]), None)    # <ref>:<path>
            with touching(remote, layout):
                return guestcmds.cp(args[0], args[1], layout, rec)
        if cmd == "task":
            from ..run import core as runcore
            runcore.LOCAL = LOCAL
            # --lease among the task's name and machine (what follows the machine is the task's).
            fresh = "--lease" in rest[:3]
            if fresh:
                rest = [x for i, x in enumerate(rest) if not (i < 3 and x == "--lease")]
            if len(rest) < 2:
                ui.die("wjtest task [--lease] <name> <machine> [args...]")
            proj = project.need()
            if fresh or (proj.tasks().get(rest[0]) or {}).get("lease"):
                return guestcmds.task_on_lease(rest[0], rest[1], proj, layout, rest[2:], hold_instance)
            with hold_instance(rest[1], f"{proj.name} task {rest[0]}"):
                return guestcmds.task(rest[0], rest[1], proj, layout, rest[2:])
    if cmd == "view":
        ui.die("no command view: a VM's screen opens in its own window, or on the UI's Running page")
    import difflib
    from . import clihelp
    near = difflib.get_close_matches(cmd, clihelp.commands(USAGE), 1)
    ui.die(f"no command {cmd}" + (f": the closest is {near[0]}" if near else "") + " (wjtest help)", code=ui.USAGE)


def with_target(argv: list[str]):
    """`vm up <target>`: a target by what it needs as the machine that fits it; a
    machine of another computer is leased instead. (argv, what was picked or None)."""
    from ..catalog import targets
    i = next((i for i, a in enumerate(argv[2:], 2) if not a.startswith("-") and argv[i - 1] not in UP_VALUES), None)
    if i is None:
        return argv, None
    reuse = "--reuse" in argv
    if reuse:
        j = argv.index("--reuse")
        if argv[j + 1:j + 2] not in (["more"], ["exact"]):
            ui.die("--reuse exact|more")
        global REUSE
        REUSE = argv[j + 1]
        argv = argv[:j] + argv[j + 2:]
    name, slash, inst = argv[i].partition("/") if not targets.is_description(argv[i]) else (argv[i], "", "")
    p = targets.concrete(name, config.Layout(), project.find())
    if not p.want:
        return argv, None
    if p.fit.node:
        ui.die(f"vm up {argv[i]}: it's on {p.fit.node}; lease it there: wjtest lease {argv[i]}")
    return [*argv[:i], p.spec + (f"/{inst}" if slash else ""), *argv[i + 1:]], p


def with_env(argv: list[str], client=None) -> list[str]:
    """`vm up <name>`, the name meaning a layer of a machine (an <env>@vm:<machine>, an alias:
    vmenvs.py): the machine (or its instance), on that layer, built first when missing."""
    from ..catalog import vmenvs
    i = next((i for i, a in enumerate(argv[2:], 2) if not a.startswith("-") and argv[i - 1] not in UP_VALUES), None)
    layout = config.Layout()
    proj = project.find()
    n = vmenvs.parse(argv[i], layout, proj) if i else None
    if not n:
        return argv
    if n.node:
        ui.die(f"vm up {n.named}: on another computer, lease it: wjtest lease {n.named}")
    if "--layer" in argv or "--on" in argv:
        ui.die(f"{n.named} says its layer itself: leave out --on")
    ref = n.machine + (f"/{n.instance}" if n.instance else "")
    prep = "--no-prepare" not in argv
    argv = [a for a in argv if a != "--no-prepare"]
    i = argv.index(next(a for a in argv[2:] if a == n.named or a.removeprefix("vm:") == n.named))
    if guests.load(ref, layout).disk.exists():
        return [*argv[:i], ref, *argv[i + 1:]]       # it keeps the layer it was made on
    reuse = (REUSE or (proj.section("targets").get("reuse") if proj else "") or "exact") == "more"
    key = vmenvs.ensure(n, layout, client, project=proj if prep else None, reuse_more=reuse)
    return [*argv[:i], ref, *argv[i + 1:], "--layer", key]


def with_layer(argv: list[str], client=None) -> list[str]:
    """`vm up <ref>` from a project: on the project's layer (built first when missing), unless
    --layer or --no-prepare says otherwise, or the instance exists already (it keeps its layer)."""
    if "--layer" in argv or "--on" in argv:
        return argv
    if "--no-prepare" in argv:
        return [a for a in argv if a != "--no-prepare"]
    refs = [a for a in argv[2:] if not a.startswith("-")]
    if not refs:
        return argv
    layout = config.Layout()
    g = guests.load(refs[0], layout)
    if g.disk.exists() or not project.find():
        return argv
    from .clientcmds import project_layer
    key = project_layer(client, refs[0], layout)
    return [*argv, "--layer", key] if key else argv


UP_VALUES = {"--layer": "layer", "--on": "layer", "--life": "life", "--owner": "owner", "--display": "display",
             "--forwards": "forwards", "--lab": "lab", "--iso": "iso", "--share": "share",
             "--network": "network", "--as": "as_name"}
UP_FLAGS = {"--keep": ("life", "kept"), "--read-only": ("life", "readonly"), "--temporary": ("life", "temporary"),
            "--share-rw": ("share_rw", "1"), "--netwatch": ("netwatch", "1"),
            "--new-network": ("new_network", "1")}


def up_options(args: list[str]) -> tuple[list[str], dict[str, str]]:
    """`vm up`'s options: --on/--layer SPEC, --keep | --read-only | --temporary, and (from
    wjtestd) --life, --owner, --display. Returns the other arguments and the options."""
    out: dict[str, str] = {}
    rest: list[str] = []
    i = 0
    while i < len(args):
        a = args[i]
        if a in UP_VALUES:
            if i + 1 >= len(args):
                ui.die(f"{a} needs a value")
            out[UP_VALUES[a]] = args[i + 1]
            i += 2
            continue
        if a in UP_FLAGS:
            k, v = UP_FLAGS[a]
            out[k] = v
        else:
            rest.append(a)
        i += 1
    if out.get("as_name") and not out.get("network"):
        ui.die("--as: its name on a network (--network)", ui.USAGE)
    if out.get("life") not in (None, "kept", "temporary", "readonly"):
        ui.die("--life: kept, temporary or readonly")
    if out.get("display") not in (None, "window", "headless"):
        ui.die("--display: window or headless")
    if "forwards" in out:
        # --forwards HOST:GUEST[,HOST:GUEST...]: more TCP ports from 127.0.0.1 into the guest.
        try:
            out["forwards"] = [[int(x) for x in f.split(":")] for f in out["forwards"].split(",") if f]
            assert all(len(f) == 2 and 1024 <= f[0] < 65536 and 0 < f[1] < 65536 for f in out["forwards"])
        except (ValueError, AssertionError):
            ui.die("--forwards HOST:GUEST[,HOST:GUEST...] (host ports 1024-65535)")
    return rest, out


def hold(paths: list[str], label: str):
    """Holds through wjtestd while a test runs; nothing with --local."""
    import contextlib
    if LOCAL or not paths:
        return contextlib.nullcontext()
    from ..client import Client
    return Client(config.Layout()).ensure().hold(paths, label)


def hold_instance(ref: str | None, label: str):
    if not ref:
        ui.die("which instance? (<guest> or <guest>/<lease>)")
    from ..sharing import nodes
    node, local = nodes.split(ref, config.Layout())
    name, inst = guests.split_ref(local)
    if node:
        return hold([f"/nodes/{node}/instances/{name}/{inst}/hold"], label)
    guests.load(ref, config.Layout())  # an unknown guest is an error here, not in wjtestd
    return hold([f"/instances/{name}/{inst}/hold"], label)


def remote_ref(ref: str) -> bool:
    from ..sharing import nodes
    return nodes.split(ref, config.Layout())[0] is not None


def remote_vm(argv: list[str], c, force: bool) -> int:
    """wjtest vm <action> <node>/<ref>: the node runs it as a job (its permissions apply:
    instances are their lease holder's, images are its admins')."""
    from ..sharing import nodes
    from ..client import DaemonError
    sub, ref = argv[1], argv[2]
    node, local = nodes.split(ref, config.Layout())
    at = f"/nodes/{node}"
    name, inst = guests.split_ref(local)
    q = "?force=1" if force else ""
    actions = {"up": "start", "down": "stop", "kill": "kill", "reset": "reset", "discard": "discard",
               "suspend": "suspend", "forget-state": "forget-state"}
    try:
        if sub in actions:
            job = c.request("POST", f"{at}/instances/{name}/{inst}/{actions[sub]}{q}")
        elif sub in ("create", "update", "setup"):
            job = c.request("POST", f"{at}/images/{name}/{sub}")
        elif sub == "rm":
            job = c.request("DELETE", f"{at}/images/{name}")
        else:
            ui.die(f"wjtest vm {sub} runs on this machine only; on {node}: up, down, kill, reset, discard, "
                   "suspend, forget-state, create, update, setup, rm")
    except DaemonError as e:
        ui.die(e.args[0])
    return c.follow(job, at)


VM_USAGE = """\
usage: wjtest vm create|update|setup|up|down|suspend|kill|reset|rm|discard <ref>
       wjtest vm save-layer|checkpoint <ref> <name> [--note T]   wjtest vm keep <ref> on|off
       wjtest vm session <guest> x11|wayland   wjtest vm make-current <guest> [version]
       wjtest vm list

  create   download the cloud image and provision the guest's image, unattended (20-40 min;
           windows11: from Microsoft's evaluation ISO, 20-60 min)
  up       boot the guest's instance (an overlay on its image) in a window
           (WJTEST_VM_DISPLAY: gtk|sdl|egl-headless|none; WJTEST_VM_AUDIO: pipewire|pa|none);
           a new instance, from a project, starts on the project's layer
           (--no-prepare: on the setup layer; --layer KEY: on that layer)
           <guest>/<name> --on LAYER [--keep|--read-only]: a persistent VM on any layer
           (a project or saved layer's key, base, setup, base@<version>, setup@<version>);
           temporary unless --keep (kept until discarded); --read-only keeps nothing
  save-layer <ref> <name> [--note T] [--continue]
           shut the instance down and make it a saved layer; --continue starts it again on it
  checkpoint <ref> <name> [--note T]
           save what a running instance has written so far as a layer; it carries on on top
  keep     <ref> on|off: keep a named instance until discarded, or make it temporary again
  port     <ref> [list | add <port> [<port here>] | on|off|rm <port> | network on|off]:
           its ports opened on this computer, on 127.0.0.1 alone unless network is on
  setup    build the setup layer again on the newest base (after it failed)
  update   provision a new version of the image; instances keep theirs until reset
  down     shut the guest down (ACPI, then hard after 60 s)
  suspend  save a running kept VM's memory and stop it: its next 'up' resumes it where it was
           (not with GL graphics, i.e. Modern hardware with a display, nor Windows yet)
  forget-state  drop a suspended VM's saved memory: its next 'up' boots fresh
  tools-update  install the current wjtest tools again in a running VM (over SSH)
  kill     stop it at once
  discard  delete a stopped VM and what it wrote (<guest> too: its next use makes a new one)
  --force  down, kill, reset, discard, session or rm even while a test holds the instance
  reset    throw the instance away: the next 'up' starts from the provisioned image
  rm       delete the guest's images and instances
  session  log in to the X11 or Wayland session from the next boot (Linux guests)
  appearance  apply the machine's theme and background to a running VM's desktop now
           (they apply as each VM starts anyway; set them with wjtest machine add --theme,
           --background, or the machine's settings)
"""


def vm(rest: list[str], layout: config.Layout) -> int:
    from .guestcmds import vm_list
    from ..providers.qemu import VM
    sub = rest[0] if rest else ""
    args = rest[1:]
    if sub in ("", "-h", "--help", "help"):
        print(VM_USAGE + f"\nGuests: {' '.join(guests.names())}")
        return 0
    if sub == "list":
        vm_list(layout)
        return 0
    if sub not in ("create", "update", "setup", "bootstrap", "up", "down", "kill", "reset", "rm", "session", "discard",
                   "save-layer", "checkpoint", "suspend", "forget-state", "tools-update", "make-current", "appearance"):
        print(VM_USAGE, end="", file=sys.stderr)
        return 2
    if sub in ("save-layer", "checkpoint"):
        # Run by wjtestd as a job: <ref> <key> <meta json> (a project layer for a remote CLI's
        # build; a saved layer from the workbench).
        import json
        if len(args) != 3:
            ui.die(f"wjtest vm {sub} <ref> <name> <meta> (run by wjtestd)")
        v = VM(guests.load(args[0], layout), layout)
        (v.save_layer if sub == "save-layer" else v.checkpoint)(args[1], json.loads(args[2]))
        return 0
    layer = None
    opts: dict[str, str] = {}
    if sub == "up":
        args = with_layer(with_env(["vm", "up", *args]))[2:]
        args, opts = up_options(args)
        layer = opts.pop("layer", None)
    v = VM(guests.load(args[0] if args else None, layout), layout)
    if sub == "create":
        v.create()
    elif sub == "update":
        v.create(update=True)
    elif sub == "kill":
        v.kill()
    elif sub == "suspend":
        v.suspend()
    elif sub == "tools-update":
        v.tools_update()
    elif sub == "forget-state":
        v.forget_state()
    elif sub == "up":
        v.up(layer, **opts)
    elif sub == "setup":
        v.setup_again()
    elif sub == "bootstrap":
        v.bootstrap_again()
    elif sub == "down":
        v.down()
    elif sub == "reset":
        v.reset()
    elif sub == "rm":
        v.rm()
    elif sub == "discard":
        v.discard()
    elif sub == "session":
        v.session(args[1] if len(args) > 1 else None)
    elif sub == "appearance":
        from ..catalog import appearance
        if not v.running():
            ui.die(f"{v.g.ref} isn't running: its appearance applies when it starts")
        return 0 if appearance.apply(v, wait=True) else 1
    elif sub == "make-current":
        from ..catalog import layers
        g = v.g
        cur = g.image()
        older = [x for x in g.usable_versions() if cur is None or x.resolve() != cur]
        if len(args) > 1:
            version = args[1]
        elif cur is not None and (before := [x for x in older if layers.version_key(x) < layers.version_key(cur)]):
            version = before[-1].name
        else:
            ui.die(f"{g.name} has no older finished version (wjtest vm make-current {g.name} <version>)")
        g.make_current(version)
        ui.log(f"{g.name}: {version} is current; VMs made from {cur.name if cur else 'another'} keep theirs until reset")
    return 0


if __name__ == "__main__":
    sys.exit(main())
