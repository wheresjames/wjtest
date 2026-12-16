# CHANGES

- `+` Added
- `-` Removed
- `!` Fixed
- `*` Changed

## 1.1.0

- `+` wjtest check/test --repeat N: N runs merged into one result per check,
  flaky ones said (run/repeat.py)
- `+` set_maximized and click in every driver; guest checks G10, G11
- `!` $WJTEST_OUT is the guest's real home on macOS, so its files come back
- `+` [targets] local = false: a project's checks only in VMs
- `+` machine list --node N: a node's machines, read-only; other computers'
  machines in agent-info and the MCP guide
- `+` [prepare.macos] tcc (recipes/macos/tcc-grant.sh, macOS 27's container
  TCC.db, client = "ssh") and session_hooks (LaunchAgent com.wjtest.session)
- `+` sound = true for macOS machines (wjtest-vz --sound); not yet tried in a VM
- `*` wjtest ssh on macOS: the command runs in /bin/sh, not the login shell (zsh,
  which doesn't split an unquoted $VAR into words), so one command works on
  Linux and macOS alike
- `+` wjtest term: a folder still in use when the shell ends is unmounted by
  force as before, and the programs that held it are named (lsof on macOS,
  /proc on Linux)
- `+` A VM's last stop is kept with it (instance.json's last_stop: when, and why:
  wjtest vm down by whom, idle, the daemon restarting, the VM stopping by
  itself), and said by a command that finds it stopped, vm list, and term
  coming back to a named VM
- `!` wjtest term on a Linux VM: sshfs without its own cache (dir_cache=no) and
  the kernel's attributes asked each time (attr_timeout=0): a file changed
  here read as it was for up to 20 s, files gone here were still listed, and a
  read could be cut to the file's old size. The same for a Windows VM over SSH
  (SSHFS-Win: dir_cache=no, FileInfoTimeout=0), where a header changed here
  read cut or failed, and one new here wasn't found
- `!` wjtest term on macOS: what the WebDAV client writes back never overwrites a
  file changed here: an older version zero-padded (its memory-mapped pages) is
  dropped; a write onto a file changed since it was read: `<file>.wjtest-conflict`
- `+` wjtest term --map nfs|webdav|sync for macOS VMs, nfs the default: wjtest-remount in each;
  sync: `~/sync/<name>` and wjtest-sync; nfs: an NFSv3 server (files/nfsserve.py):
  a handle names a file (an old one reads the old file, kept open, never STALE),
  reads never past the size the VM was told, times kept to the nanosecond;
  files' attributes asked each open, folders' each second
- `*` A macOS machine's Hardware tab/dialog: network access and Sound, not
  QEMU's parts (`PATCH /machines/<name> {sound}`); "sound" on its card
- `!` macOS drag starts a pixel at a time (G6); repeats wait for TextEdit to quit
- `!` x11 driver: move()/resize() no longer use xdotool --sync, which waited
  out its timeout and raised TimeoutExpired for a window already in place
  (Mutter); they skip that case and otherwise wait up to 2 s, never raising.
- `*` Checks on Linux, Windows and macOS guests keep run.py's output as
  logs/checks.log (providers/checkrun.py); a run that writes no
  results.json gets an ERROR result with its traceback and never passes.
- `+` macOS: [check.macos] app is started in the session (deploy restarts it,
  checks ensure it), with WJTEST_APP, WJTEST_APP_LOG and logs/app.log as on
  Linux; agent/proc.py works there (ps, lsof, KERN_PROCARGS2).
- `+` report.Results(driver=...): a failed check notes the focused window and
  the windows that appeared while it ran.
- `+` click(x, y) in the x11, kwin, gnome, win32 and macos drivers.
- `+` Linux setup turns off update prompts (Ubuntu's update-notifier user
  units, release upgrades, apport, unattended upgrades, GNOME Software,
  Discover, snap refresh notices); Windows setup turns off Windows Update
  restarts and toast banners.
- `!` Mac nodes keep their display awake (pmset displaysleep 0 at install,
  caffeinate -d while wjtestd runs): a sleeping display locked the
  session, and a locked session stops macOS VMs saving and resuming.

## 1.1.1

- `*` Mac tests do not block releases (github keeps failing to run them due to
  runner scarcity).
- `+` Documentation.

## 1.1.2

- `!` An environment's vcpkg libraries on a base that has the compiler (e.g.
  `base = "qt6-msvc"`, `toolsets = ["python", "vcpkg"]`): msvc2022, msvc2026 and
  vcpkg from the layers below count, not only the environment's own toolsets
  (toolsets.Plan.below and has()).
- `!` The app wjtest starts (agent/app.py start(), a container's session) is
  detached and leads its own process group: once it quits it is gone, not a
  zombie that `kill -0` and /proc still see while the checks run
- `!` --repeat in containers: the app is started again before each run when a
  check of the run before quit it
- `!` A stopped or killed `wjtest run` leaves no VM leased: SIGTERM stops it as
  Ctrl+C does, and wjtestd ends a run's lease 30 s after its hold ends without
  a release (lease info ends_with_hold; `--keep` unbinds it first)
- `*` The homebrew toolset brings `c` on macOS (Apple's Command Line Tools,
  which Homebrew needs to build, test, audit and style)
- `!` An environment's Homebrew packages on a level whose Homebrew is a level
  below: installed with that Homebrew and recorded, no longer left out;
  MSYS2 packages there are refused (they go in the level that installs MSYS2)
- `!` `wjtest vm down|kill|suspend` of a VM that isn't running: an AI agent's
  is no longer a request to the user (it only says the VM isn't running)
- `!` A run whose folder (.wjtest/) is removed while it runs: its record is
  made again with a warning; a file missing there is a one-line error, not a
  traceback
- `!` A command whose output stops at a password prompt (sudo, ssh) is stopped
  after 15 s, saying what it asked, instead of waiting until sudo gives up

## 1.2.0

- `!` Windows run logs keep their line breaks: ConPTY's cursor moves (its blank
  lines, the start of the next line) are turned into line breaks
  (record.ConPTYText), and its screen clear and title no longer reach the
  terminal
- `+` click(x, y, button="right"|"middle") in every driver (GNOME: the
  extension's PressButton); toolkit test windows note the buttons pressed in
  them (testwindows.clicks); guest check G12
- `*` wjtest test: a target that never started (refused for an AI agent, its
  computer not reachable) is skipped with the reason; errors say why in the
  summary; exit 77 when nothing failed but a target needs the user's
  permission
- `+` wjtest run --sudo (recipe `sudo = true`): passwordless sudo for the run's
  user in containers
- `+` wjtest task --lease (or `lease = true` in [tasks.<name>]): on a fresh
  lease of the machine (also node/machine), on the project's layer, deployed
  first (`deploy = false` leaves that out), released after; an AI agent needs
  no permission for it
- `+` Layer builds: a step quiet for 3 minutes says every 2 what the machine is
  busy with (catalog/busy.py), in the log and the UI
- `+` Building a merged environment (a+b) on a VM where one of them has a layer
  of its own: a warning with how long that one took and the stack (b@a) that
  would build only the rest on it
- `*` wjtest leases --all says when and why each ended lease ended; a command
  on a lease's VM that's gone says when and why its lease ended, and to lease
  another
- `+` wjtest run --check-formula Formula/x.rb (recipe `check_formula`): on
  macOS targets, a Homebrew formula checked on the run's source in a tap of its
  own (install --build-from-source, test, linkage --test, style, audit
  --strict, uninstall); `--formula-source` for an archive the run built
- `+` docs: OpenGL in macOS VMs is Apple's software renderer
- `*` sound = true for macOS machines tried in a VM (mac1, macOS 27): the
  card is the default output, afplay plays and a Core Audio process tap
  records it; leases still resume from saved states

## 1.2.1

- `!` wjtest task --lease takes a target as wjtest test does: a [targets] name
  of the project's (windows11), env@machine, a machine or node/machine, leased
  on its environment's layer and the project's
- `+` Docker page: Remove on an older setup or a tools layer takes everything
  built on it (tools layers, project images, the containers made from them);
  "one that's gone" gets Remove for all that was on a removed setup
  (`DELETE /containers/<target>/gone`, `DELETE /docker/layers/<id>?with_above=1`,
  providers/container.remove_branch); refused while an alias or a saved layer
  keeps part of it
- `!` A page that draws itself again (on wjtestd's events: Machines, Docker…;
  on a timer: the lab dashboard, Activity, Running) waits while one of its
  menus is open, instead of closing it under the pointer
- `!` X11 driver: drag returns half a second after the button comes up, once the
  window manager has finished the move or resize; a pointer parked at once
  (park_pointer) took the window into GNOME Shell's hot corner on Ubuntu, which
  opened the Activities overview
- `!` PyPI's page: the README's links to the docs, the screenshots and LICENSE
  work there, made absolute at the release's tag on GitHub when the package is
  built (hatch_build.py); README.md keeps them relative for GitHub
- `+` AI agents page: Activity and Permissions in tabs of their own (what agents
  ask to be allowed above both); each agent says whether it's active now (or when it was
  last), its project and the command it's running; what it has running links
  to its pages; what it did lately, and its record (by day) with the wjtest
  commands it ran and what it was refused, beside its screens and input
  (daemon/agentlog.py: note(), refused())
- `+` AI agents page: where each agent runs (the folder its program was started
  in, its pid and since when, its terminal) and whether its session is still
  open or has ended; each command's folder in its record. The CLI sends the
  agent program's process and the command's folder (X-Wjtest-Agent-Process,
  X-Wjtest-Cwd); wjtestd reads the rest itself, for this computer's agents only;
  wjtest's own helpers a command starts (relay, guest-progress) aren't listed
  as an agent's commands, nor shown from records made before; the same command
  several times in a row shows once, with how many
- `+` AI agents page: sessions not at work fold into one line each under
  Earlier, grouped by day (older days folded, remembered); an agent's record
  loads 100 entries at a time (Show earlier; `GET /agents/log/<agent>?before=`)
- `*` Pages show sooner: wjtestd keeps the Docker listing (`/containers`, a
  second or more of `docker image inspect`s) until something changes (Docker's
  events about wjtest's images and containers, leases, holds, jobs, a request
  that changes something); older than 15 s it's still answered with at once
  and made again meanwhile (up to 5 minutes); Machines' dashboard and Running draw
  this computer's part first and add each paired computer's as it answers
  ("asking…" before its first answer; drawn again, its last one until the new
  one comes); Start asks every computer at once; a page taking more
  than 0.2 s shows a bar along the top, and "Loading…" while it's empty
