# Runs

`wjtest run` runs one command on one or more targets: this computer, a container, a VM or a
real computer. It copies the source in, sets up what the command needs, runs it, brings back
its results, and records all of it so the UI can show it while it runs and after. It works
on any project, with or without a `wjtest.toml`.

```sh
wjtest run --on debian-13-xfce -- 'make && make check'
wjtest run --on debian-13-xfce,fedora-45-kde,windows-11 --packages cmake,g++ -- 'cmake -B build && cmake --build build'
wjtest run --on host -- 'npm test'                  # here, in place: tracked, not isolated
wjtest run --git https://github.com/org/lib#v2 --on debian-13-xfce -- 'make test'
```

## The parts of a run

| | What | Default |
|---|---|---|
| **Source** | the current directory, a git URL and ref, another directory, or nothing | the current directory |
| **Target** | where it runs | asked, if not given |
| **Environment** | packages and a setup script (cached), caches, variables, secrets | the target as it is |
| **Command** | a shell command, run in the source directory | a recipe's, else detected and confirmed |
| **Outputs** | the log, the exit status, artifacts, test reports, and what's kept | log and status |

A run's life, start to end:

```
  source ──► target ──► environment ──► command ──► outputs
  (here,     (host,      (packages,      (the        (log, exit status,
   git URL,   container,  setup script:   shell       artifacts, test
   a folder)  VM, a real  cached as a     command,    reports; kept on
              computer)   layer)          steps)      failure if asked)
                                                          │
                     recorded the whole time ─────────────┴──► the UI's Activity page
```

## Targets: --on

```sh
--on debian-13-xfce                       # a container target
--on image:debian:13            # any container image, as it is
--on fedora-45-kde              # a machine: a fresh lease, released at the end
--on fedora-45-kde/l-3f2a       # a running instance: held while the run uses it
--on host                       # this computer, in place (Physical on: off by default)
--on c-cmake@host               # this computer, with an environment's tools (wjtest's, not the computer's)
--on lab1/host                  # a node's own computer (lab1/c-cmake@host: with an environment there)
--on debian-13-xfce,fedora-45-kde         # several: a run set
--parallel 2                    # at most 2 targets at once (default: all)
```

- **A container target** runs as a container from the target's image (no desktop session is
  started), as a `runner` user with the current user's id.
- **Any container image** (`image:<ref>`) runs as it is, with nothing of wjtest's added.
  `--packages` works when the image has `apt`, `dnf`, `apk`, `zypper` or `pacman`.
- **A machine** gets a fresh lease on its setup layer (or a run layer, see below), released
  when the run ends. The run holds the instance while it works, so the Machines page shows it.
- **A running instance** is held as `check` holds one. The source goes into a fresh
  directory, so a deployed project isn't disturbed.
- **`host`** runs the command here, in the source directory itself, exactly as typing it
  would, with the record, log, reports and `--after` added. It isolates nothing.
- **`<env>@host`** (`c-cmake@host`), and a recipe's `toolsets` on `host`, run the command here
  in the source directory too, but with the environment's tools: installed from conda-forge into
  wjtest's store once and reused, with only those tools on `PATH` and the user's variables that
  would point a build elsewhere (`JAVA_HOME`, `PKG_CONFIG_PATH`, ...) left out. Different
  versions (`cmake=3.31.*`) are different environments, side by side. The command still runs as
  the user, with the user's files: the tools are isolated, not the command. See
  [On this computer](containers.md#on-this-computer-wjtest-hostenv).
- **`<node>/host` and `<node>/<env>@host`** (`lab1/c-cmake@host`) run on a node's own computer,
  as `host` and `<env>@host` run here: the source is sent there and unpacked in a work folder
  of the node's wjtest, and each command runs there as the node's user, with the node's
  environments and build caches. A licence a toolset needs counts as accepted when the
  computer that starts the run has accepted it (it asks there, before the run starts), or when
  the node's own user has; a node with `[node] licences_from_others` off takes only its own
  ([Google's licence](mobile.md#googles-licence)).
  The run is recorded on both computers. The one that started it keeps the run itself, with
  its results and report. The node keeps a record of its own for the work done there: on its
  dashboards and Activity page, for the computer that started it, with the commands' output
  (secrets masked) and the result. The node's own user can stop it there: the command running
  is ended, and the run fails on the other computer with "stopped on <node> by its user". The output, exit code, artifacts and
  reports come back; the work folder is removed at the end (kept with `--keep`). The node
  allows it to computers with control of it, while its Physical engine is shared (`on`, not
  `local` or `off`). Not a sandbox there either: the node's user, its files.
- **Machines on other computers** (`lab1/fedora-45-kde`) work through the relay. Containers
  are always local.

Several targets make a **run set**: one record per target under one set id, shown together.
The set failed if any target failed, and `wjtest run` exits with the first failing target's
status.

## Source

| Option | Meaning |
|---|---|
| (none) | The current directory. In a git repository, its tracked and untracked files that aren't ignored, uncommitted changes included. Outside git, everything except `.git`, `node_modules`, `build*/`, `target/`, `__pycache__` and `.wjtest/`. |
| `--git URL[#REF]` | A checkout of URL at REF (branch, tag or commit), cloned on this computer as the current user, so private repositories work with that user's credentials. A mirror per URL is kept in `~/.local/share/wjtest/src/` to make later runs fast. |
| `--src PATH` | Another directory. |
| `--no-src` | Nothing copied in. |
| `--mount` | Containers: mount the source instead of copying it (the build writes into the source tree). |
| `--exclude PATTERN` | More to leave out (repeatable). |
| `--yes` | Copy a source over 500 MB, or run a detected command, without asking. |

The record notes the commit, the branch and whether the tree had uncommitted changes, so a
run says whether it can be reproduced.

The source lands in `/src/<name>` in containers, `~/src/<name>` in Linux VMs and
`C:\src\<name>` on Windows, and the command starts there.

## Environment

| Option | Meaning |
|---|---|
| `--packages P,...` | Installed with the target's package manager. Cached (below). |
| `--setup FILE\|CMD` | Run as root after the packages. Cached with them. |
| `--windows-setup CMD` | Windows targets, which have no packages: PowerShell as the administrator, cached the same way. |
| `--windows-command CMD` | Windows targets: this PowerShell instead of the command after `--`. |
| `--env NAME=VALUE` | Set in the run, and recorded. `--env NAME` passes this terminal's value and records only the name. |
| `--secret NAME` | Like `--env NAME`, but masked in everything the run prints (before it reaches the terminal, the log or the daemon), and never recorded. |
| `--cache KEY`, `--no-cache` | Build caches. Default key: the source's name. |
| `--root` | Run the command as root. |
| `--shell sh\|bash` | The shell for the command (`sh -lc` by default; PowerShell on Windows). |
| `--no-ci` | Don't set `CI=true`. |
| `--timeout 30m` | Stop the run after this long, counted from its first step (making its environment isn't counted), across all its steps. A run stopped by it fails (exit 124 if the command exited 0 on the way out). A step's own `timeout` limits that step. |
| `--offline` | No network for the command (containers). |
| `--network N`, `--as NAME` | On a [network](networks.md) that is up, with the groups on it, under that name there (containers, Linux VMs). |
| `--check-formula F.rb` | macOS targets: after the run's steps, a Homebrew formula from the source checked as a tap's users meet it: a tap of its own holding the formula, its `url` and `sha256` pointed at a source archive of the run's folder (shaped like GitHub's: one top folder), then `brew install --build-from-source`, `test`, `linkage --test`, `style`, `audit --strict` and `uninstall`. `--formula-source FILE` (a pattern too) uses an archive the run built instead. Homebrew is added to the run's tools. Other targets leave it out, with a warning. |
| `--sudo` | Containers: passwordless `sudo` for the run's user, as a desktop user has, to test an install script as people run it (`sudo` is installed where the image lacks it). Machines' users have it already. |

**Packages and setup become a cached layer.** The first run with a given list builds it:
`wjtest-<target>:run-<name>-<hash>` for a container target (or `wjtest-run:...` on another
image), and a layer `run-<name>-<hash>` on a machine, built like a project layer. Later runs
with the same packages, setup and base start on it in seconds. Run layers show on the VMs
and Docker sections of the Machines page and are removed like project layers; an image that nothing has
started from for 14 days is offered in Docker's **Clean up**.

**Build caches** keep incremental builds incremental across runs:

- Containers get a volume `wjtest-cache-<key>-<target>` mounted at `/cache`.
- Linux VMs get `~/.cache/wjtest`, copied in before the run and back after it (kept in
  `~/.local/share/wjtest/cache/<machine>/<key>/`).
- `host` has `~/.local/share/wjtest/cache/host/<key>/` (`WJTEST_CACHE`); with an environment
  (`<env>@host`, or a recipe's toolsets) the tools' caches go there too, and `XDG_CACHE_HOME`,
  `UV_CACHE_DIR`, `GOPATH` and Maven's repository with them.
- `CCACHE_DIR`, `npm_config_cache`, `CARGO_HOME`, `PIP_CACHE_DIR`, `GOCACHE` and
  `GRADLE_USER_HOME` point into it.

**Docker inside a run.** `--packages docker` on a Linux machine installs Docker in the run
layer, so a project whose tests start containers (with Docker Compose, say) runs them inside
the VM, isolated from the host's Docker. Image pulls go through a pull-through mirror of Docker Hub
on this computer, which the VMs reach at `10.0.2.2:5000`:

```sh
wjtest registry status | start | stop | clean
```

wjtest never mounts the host's Docker socket into a container.

## The command

Everything after `--` is the command, as one string. Without one, wjtest uses the recipe's
command; without a recipe, it looks at the source and proposes one, shown for confirmation
(`--yes` accepts it):

| Found | Proposed |
|---|---|
| `CMakeLists.txt` | `cmake -B build && cmake --build build` (and `ctest` when it has tests) |
| `meson.build` | `meson setup build && meson test -C build` |
| `Cargo.toml` | `cargo test` |
| `package.json` | `npm ci && npm test` (or a choice of its scripts) |
| `pyproject.toml`, `setup.py` | a venv, `pip install -e '.[test]'`, `pytest` |
| `go.mod` | `go test ./...` |
| `Makefile` | `make && make check` (or `test`) |

The packages it would need are proposed with it.

The command can use:

| Variable | Value |
|---|---|
| `WJTEST_RUN` | The run's id. |
| `WJTEST_TARGET` | The target's name. |
| `WJTEST_OUT` | A directory whose contents come back as artifacts. |
| `WJTEST_CACHE` | The build cache's directory, when there is one. |
| `CI` | `true`, unless `--no-ci`. |

And defaults for the build tools, which the recipe's `env` (or `--env`) overrides; set one to
empty to turn it off:

| Variable | Value |
|---|---|
| `CMAKE_POLICY_VERSION_MINIMUM` | `3.5`: CMake 4 builds projects (and their sub-builds) that ask for an older CMake. |
| `CMAKE_BUILD_PARALLEL_LEVEL` | The target's CPUs: `cmake --build` without `--parallel` uses them all, and no more. |
| `RUSTUP_TOOLCHAIN` | Windows and macOS with wjtest's Rust: its version, over a repository's `rust-toolchain.toml` (the shared install can't add another toolchain). |

Output is the command's stdout and stderr together, through a terminal so tools keep their
colours. **No input**: the command's stdin is `/dev/null` (PowerShell runs `-NonInteractive`),
so a prompt fails at once rather than waiting for an answer nobody types. A program that asks on
the terminal itself (`sudo`'s password, ssh's passphrase or host key) is stopped once its output
has sat at that prompt for 15 seconds, with a line saying what it asked. **Stopping**: Ctrl+C (or Stop in the UI, or `--timeout`) interrupts the command as
Ctrl+C would; a second Ctrl+C, or 10 seconds later, ends it hard. SIGTERM (`kill`, a service
manager, an agent's tool being cancelled) stops a run as Ctrl+C does. `--after CMD` runs
afterwards in any case, after a failure or a stop too: use it for clean-up. A run that is
killed outright still leaves no VM leased: wjtestd ends a run's lease about 30 seconds after
the run lets go of the VM without releasing it (unless the run asked to keep it, `--keep`).

## Outputs

| Option | Meaning |
|---|---|
| `--artifacts GLOB` | Copy matching files back (repeatable, relative to the source directory). |
| `--reports GLOB` | Test reports to read, instead of the default places. |
| `-o, --output DIR` | Where the results go. |
| `--keep [24h]`, `--keep-failed [24h]` | Leave the container or VM afterwards, for a look (always, or only when it failed). |
| `--shell-on-fail` | When the command fails, open a shell where it ran before cleaning up. |
| `--save NAME` | Save these options as a recipe. |

A run's directory:

```
<runs>/<run id>/<target>/
├── run.json        the record, plus local paths
├── log.txt         the whole output, colours stripped
├── artifacts/      --artifacts matches and $WJTEST_OUT, with their paths kept
└── reports/        the test reports found, and summary.json
```

`<runs>` is the first of:

1. `-o DIR`;
2. a project with a `wjtest.toml`: its output directory (`.wjtest/runs/`);
3. a git repository: `<repo>/.wjtest/runs/`. `.wjtest/` is added to the repository's
   `.git/info/exclude` (local, never committed), so it doesn't show in `git status`;
4. otherwise (and for `--git` runs): `~/.local/share/wjtest/runs/<source name>/`. Runs there
   older than 30 days, or past 5 GB in all, are removed, oldest first.

### What the package links

After every run, wjtest looks at the artifacts (inside `.tar.gz`, `.zip` and `.whl` files too)
for programs and libraries, Linux's, macOS's and Windows', and at what each one loads. A
library that is neither in the package where the loader looks for it, nor on a fresh machine,
is listed in the log and in `run.json` (`package_check`):

```
-- package: 1 program, 7 libraries; 1 library a fresh machine wouldn't find (Linux: a fresh debian-13-xfce):
--   game-linux.tar.gz!/game/lib/libSDL2_mixer-2.0.so.0 needs libFLAC.so.14: not in the package, nor on a fresh machine
```

"A fresh machine" is, on a container target, its own image without the run's packages; on a
Linux VM, the libraries every desktop has (said as an assumption); on macOS, `/usr/lib` and
`/System`; on Windows, the DLLs every Windows has (not the MSVC runtime). A `.dmg` or `.7z` is
opened when this computer has 7-Zip (`7z` or `7zz`), an `.msi` when it has msitools
(`msiextract`); without them, and for Inno Setup and NSIS `.exe` installers, `.pkg`, `.deb` and
`.rpm`, the report names them as not looked into (saying which program would open them). A macOS file with the same
LC_RPATH twice is listed too: macOS 15 and later refuse to load it. A recipe decides what a gap does:

```toml
[package]
check = "fail"          # "warn" (the default): said; "fail": the run fails; false: not looked at
ignore = ["libQt5*"]    # names a fresh machine is meant to get elsewhere (its distribution's Qt)
```

`[on_os.<os>] package` adds to it per system.

**`wjtest-bundle`** makes the package whole. A command that names it has it:

```sh
wjtest-bundle app/game app/game-setup     # Linux: what a fresh machine lacks into app/lib, RPATH $ORIGIN/lib
                                          # macOS: dylibbundler into app/libs, each rpath once, signed again (ad hoc)
wjtest-bundle app                         # Windows (PowerShell, MSYS2 builds): MSYS2's DLLs beside the programs
```

On Linux it never copies what must come from the user's own system, even when the build image
lacks it: the C library, OpenGL, EGL and Vulkan, the GPU's libraries, ALSA, PulseAudio and
PipeWire, X11 and Wayland's client libraries, fontconfig and freetype (AppImage's excludelist
leaves out the same ones). The package check counts them as present.

`-s DIR` looks for libraries in a build directory too. It needs `patchelf` on Linux and
`dylibbundler` on macOS (in `packages`); on both, an sdl2-compat SDL2 gets the SDL3 it opens.
On Windows it's a PowerShell function, there for the recipe's PowerShell (not a `shell = "msys2"`
step); MSVC builds link the runtime in instead (`/MT`, or `+crt-static` for Rust).

**Recipe warnings.** When a recipe is read, wjtest says what is often wrong in its commands:
`cmake --build --parallel` (or `make -j`) with no number, which starts a job for every file; a
PowerShell `-DNAME=1.2`, which PowerShell splits at the dot; a `"` inside `msys2 '…'`.

### Test results

After the command, wjtest looks for test reports in the source tree, copies them back and
counts them:

| Format | Found at |
|---|---|
| JUnit XML | `**/junit*.xml`, `**/TEST-*.xml`, `**/test-results/**/*.xml` |
| CTest | `build*/Testing/*/Test.xml` |
| TAP | `**/*.tap` |
| Go test JSON | `--reports` only |

`reports/summary.json` has the passed, failed, skipped and error counts and the failures'
names. The terminal and the UI show "142 passed, 3 failed (ctest)" and the failures by name.

### Looking inside afterwards

With `--keep` (or `--keep-failed`), the container stays (stopped) or the VM's lease is kept,
for 24 hours by default (`--keep 3d`). Then:

```sh
wjtest shell <run>          # a shell in it (a container: started again; a VM: SSH)
wjtest runs commit <run>    # a kept container as an image, to start more from
wjtest runs discard <run>   # end what it kept
```

A kept VM can also be saved as a layer from the UI, like any [workbench](workbench.md) VM.
A kept container shows in the Machines page's **Docker** section under the image it was made from, marked
*kept*. Runs on `image:<ref>` show under **Runs and groups on other images**. **Browse files** shows its
files as the run left them, read from a copy so the container isn't started, and
**Discard** ends it.

## Managing runs

```sh
wjtest runs [--all]             # recent runs
wjtest runs show <run>          # its record
wjtest runs log <run> [-f]      # its log (-f: follow it)
wjtest runs stop <run>          # as Ctrl+C
wjtest runs again <run>         # the same options again
wjtest runs discard <run>       # end what it kept
wjtest runs rm <run>            # delete its record and log (its directory stays)
wjtest runs recipes             # the saved recipes
```

States: `queued` (waiting for a lease or a layer build), `running`, `done`, `failed`,
`cancelled`, and `lost` (it stopped reporting for 90 seconds without a result: the terminal
was closed, the computer slept). A lost run that reports again comes back.

The daemon keeps the newest 1000 runs, or those of the last 90 days, whichever keeps more.
It caps each log at 20 MB, keeping the start and the latest part; the run's `log.txt` is
always complete. Runs are recorded by the daemon of the computer whose CLI ran them, even
when the target is on another computer.

`deploy`, `check` and `task` are runs too: they show on the Activity page the same way.

## Recipes

A recipe is a run's options saved under a name. It lives outside the project, in
`~/.config/wjtest/runs.d/<name>.toml` (written by `--save NAME`, or by hand), or in a
project's `wjtest.toml` as `[runs.<name>]`:

```toml
# ~/.config/wjtest/runs.d/lib-build.toml
description = "lib: build and unit tests"
source = "~/code/lib"                  # or: git = "https://github.com/org/lib", ref = "main"
on = ["xfce", "fedora-45-kde"]
command = "cmake -B build -G Ninja && cmake --build build && ctest --test-dir build --output-junit junit.xml"
artifacts = ["build/*.so*", "build/junit.xml"]
cache = "lib"
after = "rm -rf /tmp/lib-test-*"       # always runs, after a failure or a stop too
secrets = ["API_TOKEN"]                # names only, never values

[packages]                             # per package family, where names differ
apt = ["cmake", "ninja-build", "g++"]
dnf = ["cmake", "ninja-build", "gcc-c++"]

[on_os.windows]                        # per OS, when a run set mixes them
setup = "choco install -y ninja"       # --windows-setup
command = "cmake -B build; cmake --build build --config Release"   # --windows-command
```

```sh
wjtest run lib-build                   # run it
wjtest run lib-build --on windows-11   # options on the command line override the recipe's
```

Recipe keys: `description`, `source`, `git`, `ref`, `on`, `command`, `after`, `artifacts`,
`reports`, `cache`, `packages`, `setup`, `env`, `secrets`, `exclude`, `timeout`, `keep`,
`keep_failed`, `root`, `shell`, `offline`, `sudo`, `check_formula`, `formula_source`, `mount`, `on_os`, `no_src`, `parallel`; and (below)
`schema`, `steps`, `toolsets`, `params`, `dir`, `needs`, `install`, `try`, `stages`, `checks`,
`envs`, `extends`, `submodules`, `lfs`. Unknown keys are left out, with a warning.

A recipe saved from Start for another kind of start (open in a terminal, a web page, an
installer, a file or a folder) has `action` (`terminal`, `browser`, `install`, `check`, `copy`,
`openfile`, `map`) and what it brings in (`git` and `ref`, `url`, or `path`; `writable` for a
map), `on` and `show` (`terminal` or `screen`). Start runs those (Recipes, **Run**);
`wjtest run` says so and leaves them be.

### Steps, systems, toolsets and parameters

A recipe can say more than one command (`schema = 2` is written when it does):

```toml
schema = 2
git = "https://github.com/org/app"
ref = "v{version}"                     # {name}: a parameter, or {os} {arch} {goarch} {target} {name}
toolsets = ["meson", "ninja"]          # wjtest's toolsets: an environment made for them, no name needed
artifacts = ["dist/*"]
dir = "packages/app"                   # where the steps start (a monorepo's package)
submodules = true                      # the default; lfs = true fetches large files too

[params]                               # --param version=2.2.0 overrides
version = "2.1.8"

[on_os.windows]
toolsets = ["msys2"]                   # instead of the top level's on Windows
[on_os.macos]
toolsets_add = ["homebrew"]            # added to them; any key_add appends to the list it names

[[steps]]
name = "deps"
run = "pacman -S --noconfirm mingw-w64-ucrt-x86_64-SDL2"
shell = "msys2"                        # sh, bash, pwsh, msys2, vsdev (PowerShell + MSVC), cmd
os = "windows"                         # or a list; left out: every system
cache = "layer"                        # built into the machine's image, not run each time

[[steps]]
name = "build"
run = "meson setup build && meson compile -C build"

[[steps]]
name = "package"
script = "package.sh"                  # a file of the pack (below)
continue = true                        # the steps after it still run; the run fails at the end
```

- Each step stops at its first failing command: `sh -e` on Linux and macOS; on Windows each
  PowerShell statement's exit code is checked. `always = true` runs a step after a failure;
  `root = true` runs it as root (`sudo` in a VM). Steps also take `env`, `timeout`, `files`,
  `reports`, `artifacts` and `dir`.
- In Start's Plan a recipe's steps are ticked by name: every step called `build` is one tick,
  regardless of its systems, and so is `package`. `optional = true` leaves a step unticked at
  first (a command-line run still runs it). A `cache = "layer"` step isn't a tick of its own:
  it runs with the other ticked steps on its system. A step's own `artifacts` come back only
  when it runs, so give a packaging step its own, and the install check waits until one of them
  is ticked.
- `command`, `setup` and `after` work too, as steps of their own. The top level's `setup` is
  Linux's; `[on_os.macos] setup` and `[on_os.windows] setup` are the others'.
- `[packages]` takes `msys2 = [...]` (Windows) and `brew = [...]` (macOS) beside the Linux
  families; they bring the msys2 or homebrew toolset with them.
- `--toolsets go,node=22.*` on the command line does what `toolsets` does. A machine that
  can't be given a layer (this computer, a physical machine) is told so.
- `[needs] memory = "8G"`, `cpus = 4`, `disk`, `arch`, `desktop`: a machine with less is
  refused, before anything starts, with why.

### Try it, and the install check

A finished run's page has **Try it** at its top when the run made something for its system:
**Run it on <machine>** installs (or unpacks) that file on a fresh VM of the machine the run
was on (a container's run: the VM of the same name), starts the program `[try]` names, with its
arguments, and opens the VM's screen with it running. It's checked on the way, as below, a run
with its report in Activity; the VM stays until released, or until it's idle. **another
machine…** opens Start with the file, at Machines.

The **install check** is the same with nobody at the screen, as a stage of the run: after the
build, a fresh machine installs what it made, starts the app and waits for its window, a
screenshot goes in the run's report, and the machine is released. Start's Plan leaves it
unticked (its **Install check** tick); a recipe run from a terminal runs it:

```toml
[install]                              # which artifact, per system; left out: the first installer
windows = "App-*-setup.exe"            # or { file = "App.exe", args = "/quiet" }
[try]
app = { windows = "{programs}/App/app.exe", macos = "/Applications/App.app" }
window = "App"                         # waited for; left out: still running is enough
wait = "30s"
env = { macos = { NO_OPENGL = "1" } }  # set for the app (one table for all, or one per system)
software_gl = { windows = true }       # Windows: Mesa's software OpenGL beside the app
[stages]
try = ["windows-11", "ubuntu-24-gnome"]   # left out: the build's own VMs, plain
```

It knows `.deb .rpm .AppImage` and archives on Linux; `.msi`, Inno Setup and NSIS `.exe`
installers (their silent switches) and `.zip` on Windows; `.dmg .pkg`, a zipped `.app` and archives on
macOS. An archive is unpacked into `~/Applications/<name>` (Windows: `%LOCALAPPDATA%\Programs\<name>`);
a bare program (any other `.exe`, or a Linux or macOS executable) is copied into a folder of its own
there. The app starts in its own folder, as a file manager would start it, so `args` can name files
beside it. `--no-try` skips the stage; `--try-on M1,M2` picks the machines (one that nothing in the
run was built for is named, with why).

The app is followed by its process, not its name: Linux and plain macOS programs through a
wrapper that records how they end, a macOS `.app` through `open -W`, a Windows program through
`Start-Process` (its process id and exit code). A launcher that starts the real app and leaves
counts as running while a child of it, or a program of its name, still runs.

An app that ends before the wait is over (or right after its window shows) fails the stage at
once, saying how (on Windows: its exit status, or the exception code it crashed with): `aborted (SIGABRT)`, `crashed (SIGSEGV)` or its exit status, with the last lines
it printed. On Windows and for a macOS `.app`, the system's record of the crash goes in
instead: from Windows' Application Error event the module, the exception code (named:
`0xc0000005 (access violation)`) and the offset; from a macOS crash report the signal and what
the app said as it aborted, with what it printed.

A test VM isn't every machine: one with no GPU driver has little OpenGL (Windows has OpenGL 1.1,
a Mac VM none; a Linux VM's virgl has some), and a Mac VM has no sound device. An app that needs
more crashes there, but runs on a real one. On Windows, `software_gl = true` puts Mesa's
`opengl32.dll` (llvmpipe: OpenGL 4.5, drawn by the CPU; fetched once from mesa-dist-win, checked
by its sha256, unpacked with 7-Zip) beside the app for the try, which Windows loads before its
own; `GALLIUM_DRIVER=llvmpipe` is set unless `env` sets it. Some apps on macOS have a switch of
their own (`env`). The examples leave the systems they can't be tried on out of
`[stages] try` and say why.

What each of its checks (I1 to I5) means: [Tests and checks](tests.md#the-install-check-i1-to-i5).
A screenshot that's all one colour fails I5: nothing was drawn on the screen. On macOS it's said
instead, as a Mac VM's screenshots are black while its session is locked.

### Packs, templates and project files

- **Packs.** A recipe that needs files of its own is a folder:
  `runs.d/<name>/recipe.toml` beside its scripts. `script = "x.ps1"` and `files = ["x"]` name
  them; `src:path` names the repository's. `[runs.<sub>]` in a pack adds recipes named
  `<name>.<sub>`.
- **Pack repositories**, added only by the user: `wjtest recipes add <git URL> [--name N]` clones
  one and shows each recipe's steps; they run as `N:<recipe>`, in machines and containers,
  never on this computer. `wjtest recipes update`, `remove N`, `show <recipe>`;
  `wjtest recipes` lists custom recipes, the repositories and the templates.
- **Templates**: `extends = "template:cmake"` (go-cli, rust-cli, python, node, electron,
  tauri, cmake, meson, qt6) or another recipe's name. Tables merge key by key; a step of the
  same name and systems replaces the template's, a new one goes where `before`/`after` says.
- **wjtest.toml**: a project's own file loads as the recipe `project` (its targets, vars,
  prepare, deploy and checks become recipe keys; what has no counterpart is said, and left out).

Start's **Plan** step lists everything it could run there, nothing ticked: the project's
`wjtest.toml` (its test and its named runs), every GitHub Actions job (each system's steps and
toolsets, read as a proposal; nothing of the workflow runs), then each build file's command,
newest build system first. The ones ticked become one run's steps, in order. A row with
several named steps, or with an install check, shows a tick for each under its title: leave out
the packaging, or the install check (unticked at first), and the rest still runs.
[Suggest](suggest.md) has the details.

## Sequences

A sequence is several runs, one after another: the tests, then the installer, say. Each is a
run of its own (its own machines, command, artifacts, time limit and report). Each starts only
when the one before passes; the first that fails or is stopped leaves the rest not started.

A sequence is a recipe with `[[sequence]]` tables, one per run, in order. Each is either another
recipe by name (`run`, with any keys to change over it), or a run in full, which takes the
sequence's source:

```toml
# ~/.config/wjtest/runs.d/release.toml, or [runs.release] in a wjtest.toml
description = "Tests, a check, then the Windows installer"
git = "https://github.com/org/app"

[[sequence]]
run = "tests"                    # a recipe by name: its changes are picked up
timeout = "20m"                  # ...with this over it

[[sequence]]
name = "cmake version"           # a run in full: its own machines and command
on = ["docker:debian-13-xfce"]
command = "cmake --version"

[[sequence]]
run = "windows-installer"
```

```sh
wjtest run release               # all of them, in order, stopping at a failure
wjtest run release --part 3      # only the third
```

The command line's other options (`--yes`, `--no-try`, `--git`, `--src`) go to each run; where
and what each one runs are its own, so `--on`, `--save` and a command after `--` are refused.
`wjtest runs recipes` shows a sequence as its runs' names.

Start's **Recipes** runs a saved sequence: wjtestd queues all its runs at once, one job each,
each waiting for the one before; in Activity they're one group, with how far it's got. Start
itself makes one run (its Plan's steps); a sequence is written as a recipe.

## Examples

wjtest ships a few recipes of its own: open-source projects it knows how to build on Linux,
Windows and macOS, and make installers of, with the tools and built-in environments it has.
Each is a file in `src/wjtest/recipes/examples/`: an ordinary recipe, and an `[example]`
table saying what it is, what it makes, and where it runs (`[[example.targets]]`: a label, the
OS, the `--on` spelling, and when it was last built and its app opened, if it has been).

```sh
wjtest runs recipes                                        # custom recipes, then the examples
wjtest run example:lite-xl                                 # on its default target
wjtest run example:lite-xl --on msys2-cmake+installer-windows@vm:windows-11
```

`example:<name>` always means the example; a bare name finds a custom recipe of that name first,
then the example. In the UI, an example opens in Start's form, filled in: run it as it is, or
change it and save it under a new recipe name. The first one is **Lite XL**, a small code editor: a portable folder on Linux,
an Inno Setup installer and a `.zip` on Windows, a `.dmg` on macOS.

## In the UI

Runs start from the **Start** page, and show in **Activity**:

- **Start** (`#/start`): paste a git repository, pick **Build and test**, then four steps:
  **1 Source** (what, and what to do with it), **2 Plan** (what runs: the steps), **3 Machines**
  (where: suggested from the plan) and **4 Review** (the run in sentences, each with *change*,
  beside the other sections). **Start with…** in a machine's or container image's menu (the
  Machines page) opens it with that target ticked; **Edit and run again** on a run's page opens
  it filled in from that run, at Review, to fix what failed and run again. **Run** opens the
  new run's page. A folder on this computer runs the same way: wjtestd copies it in (its
  files git doesn't ignore) as the run starts, for this computer's own user only, and not on a
  node others use (there, Review's **As a command** gives the line for a terminal).
  **Plan** looks at the project on arrival: its `wjtest.toml`, its CI jobs, its build files
  (`CMakeLists.txt`, `meson.build`, `package.json`…), each a row to tick, nothing ticked
  ([Suggest](suggest.md)). It reads only the top folder of that
  branch, without its history or its files' contents, then the one or two files it needs (from
  wjtest's own copy, with no network, when a run cloned it before). It says each step as it
  goes, and gives up after 60 s, or when the repository asks for a password. The whole
  repository is cloned only when a run starts, and its log says how far that clone is.
- **Start's sidebar**, laid out as the Blueprints page is: **+ New** (an empty form), then
  tabs of **Recipes** (custom and the project's), **Examples** and **Recent** (what was started
  here lately, to start again), each a list. One opens in the form beside the list; on a
  narrow window the list is the page, and the form slides in over it (← goes back).
  `#/start/recipes`, `#/start/examples` and `#/start/recent` open a tab; `#/start/new` the
  empty form. An open custom recipe has **Delete recipe** in its menu.
- **Examples** are wjtest's own: each says what it makes and on which systems. One opens in
  Start's form (`#/start/example/<name>`), filled in, with the targets it has been tried on
  that this computer has picked: **Run** builds it as it is; or change it, give it a **Recipe
  name** and **Save recipe** to keep it as a custom recipe (a pack's files are copied with it).
- **Review** (Build and test) is in sections, listed beside the one shown, each saying what's
  set in it: **Review** itself first (the run in sentences, each line's *change* going to where
  it's set), then **Tools and packages** (toolsets and setup per system),
  **Artifacts** (and which one each system installs), **Install check**, **Variables** (and
  parameters), **Run** (what runs afterwards, time limit, folder, submodules, lfs, needs),
  **Files** (a pack's: shown, changed, saved with it), **As a file** (the TOML Save recipe
  writes, under the name typed beside it, with its path: nothing is written until it's saved)
  and **As a command**, where the keys
  `wjtest run` has no flag for go in one `--recipe-json`. The steps themselves are the Plan's.
- **Activity**: **Live** (what runs now, with **Stop**; what failed in the last hour; what
  just finished) and the history: runs and jobs together, grouped by where they came from.
  A `wjtest run` on several targets is one row in its group, with a coloured dot per target.
- **A run's page**: its source (commit, uncommitted changes), target, who, when, how long
  each phase took, the exit status, test counts and failures, the live log with search, its
  artifacts, and for a kept environment **Shell**, **Save as layer** or **Commit image**, and
  **Discard**.
- **The tray** notifies when a run longer than a minute ends, and how.

Runs the daemon starts itself (from Start) take a git source only, never run on
`host`, never take `--src`, `--mount`, `-o` or secrets. On a computer shared with others
they're off unless `[node] daemon_runs = true`.
