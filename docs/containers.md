# Containers

Containers are wjtest's fastest targets. Each one is a Linux desktop in a container image: a
virtual display, a window manager, a sound sink and wjtest's tools. `wjtest test` builds
the project in each, starts it in the desktop session, runs its checks, and collects a
report, for several desktops in parallel and in a minute or two.

Use them for fast, repeatable checks across desktops. Use [VMs](vms.md) when the test needs a
real installed system, a real login session, GPU acceleration or Windows and macOS.

```
              containers                               VMs
  start       seconds                                  a moment (from a layer), minutes (cold)
  desktops    Linux, X11 and nested Wayland            Linux, Windows, macOS; real sessions
  many        side by side                             as memory allows
  good for    fast checks on every push                full desktop sessions, a visible screen
```

## Requirements

Docker or Podman, usable by the current user. wjtest uses Docker when both are there;
`WJTEST_ENGINE=podman` picks Podman. On macOS, Docker runs in Colima (see
[macOS](macos.md#containers-on-colima)).

## Container targets

The built-in targets:

| Target | Desktop | Display | Driver |
|---|---|---|---|
| `debian-13-xfce` | Xfce's window manager (xfwm4): the simplest X11 desktop | X11 | `x11` |
| `debian-13-i3` | i3: a tiling window manager | X11 | `x11` |
| `ubuntu-24.04-cinnamon` | Muffin: Cinnamon's window manager, as on Linux Mint 22 | X11 | `x11` |
| `debian-13-gnome-wayland` | GNOME Shell (Mutter) as a Wayland compositor | Wayland | `gnome` |
| `debian-13-kde-wayland` | KWin as a Wayland compositor | Wayland | `kwin` |
| `debian-13-sway` | sway: wlroots, the compositor labwc, Wayfire and others build on | Wayland | `labwc` |
| `fedora-45-xfce` | xfwm4 | X11 | `x11` |
| `arch-xfce` | xfwm4 | X11 | `x11` |
| `opensuse-leap-16.0-xfce` | xfwm4 | X11 | `x11` |
| `alpine-3.23-xfce` | xfwm4 | X11 | `x11` |

Each target is named `<distribution>-<desktop>`, as a machine is. A target can have a short name (an
alias) that works wherever it's named, on the Docker page (the box on its SETUP row) or here:

```sh
wjtest container aliases                       # each target and its aliases
wjtest container alias debian-13-xfce deb      # another one
wjtest container unalias deb                   # taken away
```

They're kept in `config.toml`'s `[aliases]`, shared with the machines' aliases
([machines.md](machines.md#aliases)): a nickname means one thing. A target's or machine's own
name wins over an alias. Where a name is both a target and a machine (Add machine's default
for Debian 13 with Xfce is `debian-13-xfce` too), `wjtest run --on` asks which:
`docker:<name>` or `vm:<name>`.

The first six cover the window systems apps meet: plain X11, a tiling one, Cinnamon, and
each of the three Wayland codebases (Mutter, KWin, wlroots). The `xfce-*` targets are the
same desktop on the other package families, for projects that package for them. On `debian-13-sway`,
the checks see windows through wlroots' protocols, which don't tell where a window is or
let it be moved: checks that need a window's position are skipped there.

A target can also have **no desktop**: an image to run things in and get a shell in, with
only Python, rsync and procps added by wjtest. **Add image** offers it first. `wjtest run`
and `wjtest term` work on it, as does a shell from the Docker page; `wjtest test` needs
a desktop, and leaves it out when no target is named.

Each target is a [container blueprint](blueprints.md#container-blueprints), so custom ones
can be added: a copy of a built-in with other packages, another distribution, another window
manager. **Custom image** (on Add image), or **New…** on the Blueprints page, takes any image of the
[families wjtest knows](blueprints.md#package-families) (Debian, Ubuntu, Fedora and EL,
openSUSE, Arch, Alpine), with a built-in's desktop or none. The Xfce desktop is known to work on
all of them. The built-ins with no desktop (`debian-13-console`, `ros-jazzy`…) are for `wjtest run`
and `term` ([ROS](blueprints.md#ros)).

**Add image** then puts it together: a blueprint, an [environment](#this-computers-environments)
(none, an existing custom one, or a new one from the [tools](#toolsets)), and an optional alias.
Custom targets appear beside the built-ins everywhere: in `wjtest test`, in the Machines page's Docker section, and in
`wjtest container list`.

Wayland targets run their compositor nested inside the container's X display, so their
screen can be watched over VNC like the X11 ones.

Each target can have a theme and a background colour for its containers: the Docker page,
an image's **Details…** › **Settings**, or in `config.toml`:

```toml
[containers.theme]
xfce = "dark"
[containers.background]
xfce = "#1e1e2e"
```

They apply from the next container started. The images have a window manager only, so the
background is the screen behind the windows (except `debian-13-kde-wayland`: KWin on its own draws
none), and dark is GTK's and libadwaita's, for the apps the session starts.

## A terminal in a container

```
  ~/myproject  ◄═══ mounted at the same path ═══►  container (the user, not root)
                                                    ├─ a shell
                                                    └─ a desktop too, with --desktop
```

```sh
cd ~/myproject
wjtest term --on debian-13-xfce                 # a shell in the xfce image, this folder mapped in
wjtest term --on fedora:45            # any image (image:fedora:45 too)
wjtest term --on ubuntu-24.04-cinnamon --desktop   # its desktop too: apps started there open on it
wjtest term --on debian-13-xfce -- make test    # a command instead of a shell
```

The current folder is mounted at the same path inside, and the shell runs as the current user, so the
files made there are owned by that user. The shell is bash where the image has it, else sh. A target's
image is built first if it's missing.

The container is named after the target and the folder. Running `wjtest term` again in the same
folder comes back to it: a second terminal joins the first, and the container goes when the
last one leaves.

| Option | What it does |
|---|---|
| `--keep` | The container stays after exit; the next `wjtest term` here goes back into it. |
| `--desktop` | A target's desktop runs in it too, as the Docker page's **Start** does. Its screen is on the Docker page, and the shell's display (or Wayland socket) and bus are that desktop's. |
| `--copy` | Work on a copy of the folder at `/work/<name>`: nothing done there reaches the original. |
| `--no-map` | No folder: the shell starts in its home (`/tmp/home`). A container of its own, never the one with the folder. |
| `--map` | The folder mapped in: the default, said outright. An AI agent's terminal brings the folder only with `--map` or `--copy`, so a command of its can't reach the user's files by accident. |
| `--root` | As root, not as the current user. |
| `--shell PATH` | Another shell. |

The target's network and appearance settings apply, as for its other containers.

## A container's terminals

**+ Terminal** on a running container's page opens a shell in it (`docker exec`). It comes back after
a reload and can be pinned, as [a VM's](vms.md#a-vms-page-in-the-ui) can. Closing it hangs up
on what still runs in it, except what was started with `nohup`.

## A container's ports

A running container's page has a **Ports** tab, as [a VM's](vms.md#the-ports-tab) has: ports of
programs in it opened on this computer, turned on and off while it runs, and shared on the network
only when that is switched on. It works for any container of this computer's engine, wjtest's or not.

- Docker publishes ports only as a container starts, so each connection goes through a `docker exec`
  of its own to the container's `127.0.0.1`. The container's network may be blocked.
- The container needs one of `python3`, `socat`, `bash` or `nc`.
- Ports it was started with (`docker run -p`) are listed too, and can't be changed.
- The list belongs to that container: another one of the same name starts without.
- Containers on another computer have no Ports tab.

```sh
wjtest container port <container>              # its ports, and what listens in it
wjtest container port <container> add 8000     # on, off, rm, network on|off
```

## Checks in containers: wjtest test

```sh
wjtest test --containers        # [targets] containers, in parallel
wjtest test debian-13-kde-wayland debian-13-xfce   # these two (each built first if missing)
wjtest test debian-13-kde-wayland --watch  # with a VNC viewer on it; keeps running after the checks
wjtest test --containers --only C1,C4      # some checks only
wjtest test --containers --rebuild         # rebuild the images without the cache first
```

`wjtest test` runs a project's checks on its targets, the ones picked from its list (`--all`:
every one): the containers first, side by side, then the machines ([Projects](projects.md#targets)).
`--containers` takes all the containers, without asking.
Without names it uses `[targets] containers`; a project with no `[targets]` at all gets the
targets built here (from the Machines page's Docker section or `wjtest container build`). A
named target is built when it's missing. `--watch` is for containers alone: they keep running
until Ctrl+C, so machines after them would never start.

### What happens

```
  target image ─► project image ─► container ─► files, build ─► session ─► hooks ─► app ─► checks
   (cached)        ([prepare])      (/src ro,     ([deploy.      (Xvfb,                     (run.py,
                                     /build,       container])    WM, sound)                  /out)
                                     /out)
         network capture runs beside it the whole time ─────────────────────────────────────►
```

For each target:

1. **Images.** The target's image is built if it's missing, then the project's image on
   it, if the project has `[prepare]` packages (see [Project images](#project-images)).
   Images build one after another, since they share layers.
2. **A container** starts from it, as the current user's id (so the files it writes in `/build`
   and `/out` are owned by that user). It has these mounts:

   | Path | What |
   |---|---|
   | `/src` | The project, read-only. |
   | `/build` | A build tree kept between runs: `.wjtest/build/<target>/`. |
   | `/out` | This target's results: `.wjtest/runs/<run>/<target>/`. |
   | `/checks` | The check bundle (the project's checks and wjtest's agent), read-only. |
   | `/fixtures` | `[checks] fixtures`, read-only, when one is set. |

3. **Files, then build.** `[deploy] files` and `[deploy.container] files` are copied in (`~/` is
   the session's home). `[deploy.container] command` runs in `/src`, with `CCACHE_DIR=/build/ccache`. Install under
   `$HOME/.local`. Its output is `logs/build.log`; a failure ends the target as "build
   failed".
4. **The session.** A D-Bus session, the display (Xvfb at `:99`), the sound sink, the
   window manager or compositor, a system tray.
5. **Session hooks.** Every `/etc/wjtest/session.d/*.sh` in the image runs, in order, with
   `WJTEST_CONTAINER=1`. The project image adds `[prepare] session_hooks`.
6. **The application.** `[check.container] app` starts in the session, its output in `logs/app.log`.
   The agent's `app` module can stop and start it from the checks.
7. **Checks.** `python3 /checks/run.py --target <target> --out /out <[check.container] args>`, with
   `--only` when given.
8. With `--watch`, a VNC server and a viewer open on it, and the container keeps running
   after the checks until Ctrl+C.

Unless the target is offline, wjtest watches each container's network the whole time (see
[Network](#network)).

At the end, `wjtest test` prints each target's result and check counts, writes
`.wjtest/runs/<run>/summary.md` with a row per target (containers and machines), and makes one
[report](reports.md) for all of them: `wjtest-report.pdf` and `.html`.

While it runs, `wjtest test` takes a container lease per target from wjtestd, so the UI's Docker
page shows what's running and memory is accounted for. Each target's progress shows there
too.

### Per-target logs

`.wjtest/runs/<run>/<target>/logs/`:

| File | What |
|---|---|
| `image.log` | Building the target's image (when it was built in this run). |
| `project-image.log` | Building the project's image on it. |
| `build.log` | `[deploy.container] command`. |
| `session.log` | Everything else: the session starting, the checks' output. |
| `app.log` | The application's output. |

`network.json`, beside the results, is everything the container did on the network.

## The target's images

A target is two images, plus tools layers and one per project:

```
wjtest-<target>:base               a clean desktop from the target's blueprint: the
                                   distribution's image, its packages, its fixes
  └─ wjtest-<target>               wjtest's setup on it: the session script, VNC, a sound
                                   sink, the checks' tools, the agent's driver
       └─ wjtest-tools:<key>       toolsets and packages (see Layers and environments)
            └─ a saved layer       a container saved as it was (a tweak)
       └─ wjtest-<target>:<project>-<hash>   a project's packages (from [prepare])
```

Each image carries labels saying what built it (the blueprint, its version and hash, and a
hash of wjtest's recipe), so the Machines page can say when a base or setup is outdated.

```sh
wjtest container list                       # the targets, built or not
wjtest container build [target...]          # build what's missing (fast when cached)
wjtest container setup <target>             # wjtest's setup again, on the base there is
wjtest container update <target>            # both again, with the distribution's image pulled afresh
wjtest container rm <target>                # remove the target's images, with its project images
wjtest container tree [target...]           # each target's bases, setups and project images (ids)
wjtest container make-current <target> <setup-id>   # an older setup and its base become current again
wjtest container rm-image <target> <id>     # remove an older base or setup, with what's on it
```

A custom target is pinned to its image's digest when it's added (`FROM <image>@sha256:…`),
so a tag that moves in its registry doesn't change the target by itself. `update` resolves
the tag again; when it has moved, it says old → new, writes the new digest into the
target's blueprint, and rebuilds.

`build`, `setup` and `update` are jobs in wjtestd: they show on the Activity page, take their
turn in the [build queue](daemon.md#the-build-queue), and can be cancelled. An older base or
setup stays (untagged) after an update until removed (with everything built on it: the
Docker page's Remove), and `make-current` can go back to it.

## Project images

If a project needs packages to build or run, it gets its own image on each target:

```toml
[prepare.container]
packages = { apt = ["cmake", "g++", "qt6-base-dev"] }
script = "wjtest/prepare-container.sh"     # optional, run as root
files = ["wjtest/test-config.toml"]        # optional, copied in for the script
session_hooks = ["wjtest/session/player.sh"]   # optional, run in each session before the checks
```

- **Packages** are `[prepare.container] packages` when given, else `[prepare.linux]`'s. A
  plain list is used as it is. A table is looked up by the target's distribution
  (`"debian-13"`), then by its package family (`apt`).
- **The script** runs only from `[prepare.container]`, as root, with `WJTEST_FAMILY` and
  `WJTEST_CONTAINER=1`. `[prepare.linux] script` doesn't run in containers: it is written for
  a VM's user and session.
- The image's tag is `<project>-<12 hex digits>`, a hash of the section, its files and the
  target image's id. `wjtest test` builds it when it's missing and removes the project's older
  images on that target.
- **Session hooks** are `[prepare.container] session_hooks` when given, else
  `[prepare.linux]`'s: installed as `/etc/wjtest/session.d/<project>-<file name>`.
- A project without packages, a script or session hooks runs on the target's image directly.
- **`toolsets`** in `[prepare.container]` (or `[prepare.linux]`) go in a shared tools layer on
  what the project runs on, not in the project's own image: `toolsets = ["c", "cmake", "qt6"]`
  instead of package names per family.
- A project image goes on the layer the name resolves to (a tools layer, a saved layer), and its
  key is its contents and that image: a name that moves gets a fresh project image.

## Layers and environments

Build tools don't go in a target's base: they're a **tools layer** on its setup image,
`wjtest-tools:<key>`, made from a list of [toolsets](#toolsets) and packages. The
key is a hash of the image it's on and of what's asked for (resolved for its distribution:
the packages, each installer's version and checksum), never of who asked. Two projects, an
alias and Add image asking for "C/C++, CMake, Qt 6" on the same setup get one layer.

```sh
wjtest container tools debian-13-xfce c cmake qt6 --env qt           # an environment qt, and its layer
wjtest container tools debian-13-xfce c cmake --env cdev             # kept as [envs.cdev], named cdev
wjtest container tools --list                                        # the layers here: key, tools, users, state
wjtest container save <container> --alias mybuild                    # a container saved as a layer
```

A new tools layer is checked once built: each tool's own check (`cmake --version`), and
wjtest's session check (its desktop starts; without a desktop, its Python runs). A layer that
breaks wjtest's session isn't kept. wjtest's session and checks run their own Python
(`/wjtest/python`), never one a layer put first on PATH.

What a layer contains (its packages and versions) is recorded beside its key, as a
contents fingerprint, and reports show it: the same key built a month later can have newer
packages, and two runs on it can be told apart.

### Names

A **name** is what test, run and term are given. Each resolves to an image:

| Name | Runs on |
|---|---|
| `debian-13-xfce`, `xfce` | the target's setup image (no tools) |
| `qt-dev@debian-13-xfce` | the tools layer of environment `qt-dev` on the target: a project's `[envs.qt-dev]` (wjtest.toml), else this computer's (`config.toml`) |
| an alias: `mybuild` | what it names (below) |

A name (an alias) means an image, and optionally an environment for tools:

```toml
[aliases]                                  # config.toml
xfce = "debian-13-xfce"                    # an image
mybuild = "env:qt-dev@debian-13-xfce"      # an environment on it: runs its tools as they are now
tweaked = "image:sha256:9b1c..."           # a container saved by hand: never moves
```

An environment has one alias on each image, and needs none (`qt-dev@debian-13-xfce` runs it). An
alias typed somewhere else moves there. It never points at a tools layer itself.
Moving an alias moves what everything using it runs on, from its next run; every change is
kept (`wjtest alias log`). An alias is this computer's: a project that names one works here,
and elsewhere says it's an alias of another computer. A project stays portable with `[envs]`
([Projects](projects.md#envs-environments)); an alias of the same name stands in for it here.

### This computer's environments

The **Environments** page (**Library** › **Environments**) has two tabs. **Built in** lists wjtest's own
environments (`recipes/envs.toml`): `toolbox` (common build tools and package
managers, for experiments on Linux), `git-python`, `node`, `go`, `rust`, `java`, `c-cmake`,
`c-clang`, `c-autotools`, `c-debug`, `msvc-cmake`, `msys2-cmake`, `qt6`, `qt6-msvc`, `poco`, `poco-msvc`, `gtk`,
`packaging-linux` and `installer-windows`. Each is one list of tools for every system, and the
page says which systems it goes on: it can't be put on an image or VM where one of its tools
can't go (`c-cmake` on Windows, say). Their tools aren't edited; **Copy…** makes a custom
one from one. Where a built-in one is put is this computer's (`[envs.<name>] on = [...]` in
`config.toml`).

**Custom** lists the custom ones, the `[envs]` of this computer's `config.toml`: make one, change its
tools and packages (for every Linux, or a list for one kind), put it on an image or VM, remove
it. Their names can't be a built-in one's. An environment isn't for one image: where it goes
is chosen after making it. Or from a terminal:

```sh
wjtest env list
wjtest env set qt-dev cmake ninja --packages "jq" --on debian-13-xfce
wjtest env on qt-dev fedora-45-xfce                 # on another image
wjtest alias set qt env:qt-dev@debian-13-xfce       # a short name
wjtest env rename qt-dev gui
wjtest env rm gui
```

One can go on a Linux or Windows VM too (`--on vm:debian-13`): [Environments on VMs](machines.md#environments-on-vms).
On the Docker page each has a row under the image's setup: **+ Add environment** adds one, built or
not: an existing environment, several in layers, tools or packages in a layer on top, a copy of one
with its tools changed, or a new one. **Add environment here…** in an environment's menu adds one in a
layer on that environment. The page shows the whole as one full name
(`tool:conda@toolbox`), to copy or to type. Layers of one's own are kept as an environment built on
the others. **Build** makes its image; **Delete image** removes only that. After a change to its tools, or
a rebuilt setup, the row says *out of date* until it's rebuilt, or next run (which builds it first).
Building it replaces the image it had. Two with the same tools share one. **Take off this
image** (or **machine**) removes its row, its alias there and its image, and the environment stays in
**Environments**; **Delete environment** removes that as well, where it's on nothing else and nothing
is built on it. Adding one with the same layers, tools and packages as an environment there is uses
that one, unless another name is typed. An environment removed under **Environments** leaves its
images until **Clean up** offers them.

### Combining environments

Two ways to have several environments' tools together, without writing one that repeats them.
They work the same on Docker images and on VMs.

| Name | Means |
|---|---|
| `msvc-cmake+installer-windows@vm:windows-11` | **merged**: both environments' tools in one layer |
| `installer-windows@msvc-cmake@vm:windows-11` | **stacked**: `installer-windows` in a layer of its own, on `msvc-cmake`'s |
| `a+b@c@vm:m` | `a` and `b` merged, on `c` (`+` goes first) |
| `c-cmake+cmake=3.31.*@vm:m` | `c-cmake` with CMake 3.31 in place of its own |
| `conda+clang@toolbox@vm:m` | the tools `conda` and `clang` in one layer on `toolbox`'s |
| `tool:rust@c-cmake@vm:m` | the tool `rust` alone, not the environment `rust` |

- **Merged** (`a+b`): the order doesn't matter, and it's the same layer as one environment with
  those tools. For tools that belong together and are quick to build. On a VM, when one of them
  has a layer of its own there already, building the merge says so first, with how long that
  one took (its tools are built again) and the stack that would use its layer instead.
- **Stacked** (`a@b`, read "a on b"): `b`'s layer is the one `b` alone has, and `a`'s goes on it,
  so only `a`'s tools are built. For a base that's slow to build and shared by several, such as
  MSVC's Build Tools. The order counts: `a@b` and `b@a` are two layers.
- **A tool's version** (`a+cmake=3.31.*`): a toolset with its version beside an environment
  replaces that toolset's version in it, wherever the stack has it (the level that has it takes
  it), or adds the toolset when the environment hasn't it. `android-emulator+android-emulator=34` is the Android emulator's environment with
  Android 14.
- **A tool** (`conda@toolbox`): a toolset by its short name (its heading in `recipes/toolsets.toml`;
  the Toolsets page and the tool picker show it) goes wherever an environment's name does. An
  environment of the same name comes first (`rust` is Git and Rust); `tool:rust` is always the
  tool. A new environment can't take a tool's name. A distribution's packages don't go in a name:
  list them in an environment.
- **Built on** (`base`): an environment can name what it's built on, so one short name is the
  stack. `wjtest env set msvc-installers inno nsis --base msvc-cmake`, or **Built on** when
  editing one on the Environments page. It can be an environment, a merge or a stack.

  ```toml
  [envs.msvc-installers]
  base = "msvc-cmake"
  toolsets = ["inno", "nsis"]
  ```
- **Checked as one:** what can't be together is refused before anything is built, wherever it
  is in the stack (`msvc2022` with `msvc2026`, two versions of one tool, vcpkg libraries in two
  levels). A tool that needs another (Qt for MSVC needs MSVC) finds it below; a tool asked for
  again higher up isn't installed again.
- **Packages** of merged environments go together. MSYS2's and Homebrew's go in the level that
  has `msys2` or `homebrew`.
- **Changes** below build everything above again at its next use: each layer is keyed by the one
  under it. An environment built on another can't be removed until that's changed; renaming it
  renames it where it's used.
- **Aliases** may name a combination: `wjtest alias set winpkg env:installer-windows@msvc-cmake@vm:windows-11`.

A layer's **Remove** is refused only for what can't be had again: an alias naming its image, a
container saved on it (or a layer on it kept that way), or a container made from it (remove that
first). Everything else is said in its question and goes along or is built again: the
environments it's the image of (built again when next run), the project images and tools layers
on it, and the runs that used it (they keep their results).

### Keeping layers current

- **Update** (its menu, or `wjtest container tools --update KEY`): built again with fresh
  package indexes, under the same key.
- **Outdated:** older than `[containers] tools_max_age` days (30; `"none"`: never).
- **On an old setup:** its target's setup was rebuilt since. Nothing moves by
  itself: what names it keeps running on it. **Rebuild on the current setup** builds its tools
  on the new setup (a new key), and can move the aliases that named the old one.
- **Superseded:** the same tools resolve differently today (the catalog points at a newer installer).
- A setup image records its protocol (`wjtest.setup_protocol`); wjtest refuses a layer whose
  setup is older than it can drive, saying to rebuild it.

Installer downloads can go through a mirror (an air-gapped lab), their checksums still checked:

```toml
[toolsets.mirrors]                          # config.toml
"https://github.com/" = "https://mirror.lab/github/"
```

### Toolsets

`toolsets` names groups of packages by what they're for, and wjtest installs each under the
image's family's own names (`c` is `build-essential` on apt, `base-devel` on pacman,
`build-base` on apk). They go in a tools layer on wjtest's setup, never in the base. A tool a family doesn't package (uv on Debian, conda anywhere) is installed by wjtest's own installer
instead: a pinned release, its sha256 checked before it's used, under `/opt/<tool>` with its
`bin` on PATH. One that can't be had on the image is refused, saying why (an Arch makepkg setup
on Debian; conda on Alpine, which isn't glibc). A tool that needs others brings them (Spack:
C/C++, Fortran, Python, Git). Each tool's check (`cmake --version`, say) runs at the end of the
layer's build, and a failing one fails the build, naming the tool. The list is [`recipes/toolsets.toml`](../src/wjtest/recipes/toolsets.toml):

| Group | Toolsets |
|---|---|
| Build tools | `c` (C/C++ compiler and make), `clang` (Clang, LLD), `clang-tools` (clang-format, clang-tidy), `mold`, `cmake`, `ninja`, `meson`, `autotools`, `pkg-config`, `ccache`, `git`, `mingw` (MinGW-w64: Windows binaries) |
| Languages | `python` (pip, venv), `node` (Node.js, npm), `go`, `rust` (cargo), `java` (JDK, Maven), `fortran` (gfortran), `pipx` |
| Environments | `uv`, `micromamba` (glibc only), `pixi`, `conda` (Miniforge, conda-forge's channel; glibc only), `spack` (glibc only) |
| Debugging | `debug` (gdb, strace), `valgrind`, `cppcheck`, `coverage` (lcov, gcovr) |
| Libraries | `qt6`, `gtk` (GTK 3 and 4), `sdl` (SDL2), `boost` (all of Boost), `poco` (the POCO C++ Libraries): development headers and libraries; `mpi` (Open MPI) |
| Packaging and docs | `doxygen` (with Graphviz), `deb` (dpkg-dev, debhelper; dpkg-deb only off apt), `rpm` (rpm-build; rpmbuild only off dnf and zypper), `flatpak` (flatpak-builder: building needs a privileged container), `arch` (makepkg: pacman only), `apk` (abuild: Alpine only) |

The environments' own files stay the user's: micromamba's and pixi's environments are under
the home directory, conda's in `~/.conda`, as `/opt` isn't theirs to write. Spack installs into
its own tree, which is writable by every user in the image.

`wjtest toolset list` lists them all, `wjtest toolset show <id>` one's definition.

#### A computer's own toolsets

A toolset wjtest doesn't have is defined in config.toml, `[toolsets.<id>]`, with the keys of
`recipes/toolsets.toml` (its header says each), its scripts in the config folder's `toolsets/`.
It joins wjtest's own under its id (a built-in id can't be defined again) and is used by name,
as they are, in an environment, a run's `--toolsets` and a project's `[tools]`.

```toml
[toolsets.mytool]
label = "My tool"

[toolsets.mytool.conda-linux]              # on a Linux computer: an installer of its own
script = "host-mytool.sh"                   # <config folder>/toolsets/host-mytool.sh
version = "1.2"
url = "https://example.com/mytool-{version}.tar.gz"
sha256 = "..."
path = ["opt/mytool/bin"]
check = "mytool --version"
```

```sh
wjtest toolset add mytool --from mytool.toml --script host-mytool.sh
wjtest toolset review mytool       # its definition and script shown, and accepted
```

The [Toolsets page](web-ui.md#library) does the same: its **Files** tab edits the definition and
its scripts (from **New…**, or **Copy…** on any toolset); **Review…** shows them and accepts them.

- **Reviewed first.** Its script runs on the computer itself, as the user, when an environment
  there uses it (in a container or a VM it runs there instead). It's built on this computer only
  after `wjtest toolset review` has shown it and it was accepted, and again after it changes.
  Adding, reviewing and removing are the user's: an AI agent is refused.
- **On another computer.** A run there (`--on lab1/host --toolsets mytool`) or Add an
  environment on a node's page brings the definitions it needs with the request, as it brings
  licences. The node takes them only from a computer with control of it, while its
  [`toolsets_from_others`](configuration.md#node) is on, keeps them with the environments built
  from them, and doesn't add them to its own list.
- **Changed: built again.** An environment's key has each such definition's digest, so a changed
  definition builds another environment beside the old one.

#### Devices

A toolset that runs devices has a device definition, `[<id>.device]`: the driver that controls
them (`driver = "android@1"`, built into wjtest, with the version of its contract), its make
script, its start command, the emulator's own memory, and its presets with their limits.
`android-emulator`'s presets are the Android profiles ([Android versions and device
profiles](mobile.md#android-versions-and-device-profiles)). A definition written for another
version of a driver's contract is refused, saying so.

- **One make script.** It makes every preset's device: the default one when the environment is
  built (the toolset's install script runs it, `$MAKE`, with the default preset's hardware), and
  another the first time it starts.
- **Checked when built.** The driver checks the environment (`android`: `adb` and `emulator`
  there, `adb version`), on a computer and in a VM (kept in the VM's layer). One that fails is
  built but can't run devices, and a device's start says why.

### Versions

A tool or package can ask for a version, with `=` (`qt6=6.12.*`). Without
one it's the version its source has when the layer is built, and the layer keeps that.

```toml
[envs.old-qt]
toolsets = ["c", "cmake=3.31.*", "qt6=6.10.3"]
packages = { apt = ["libsdl2-dev=2.30.*"], dnf = ["SDL2-devel=2.30.*"] }
```

| Written | Means |
|---|---|
| `cmake` | any version: the source's when the layer is built |
| `cmake=4.4.2` | exactly that one |
| `cmake=4.4.*` | the newest 4.4 there is when the layer is built; it's installed as that exact version |

- **A packaged tool or package** is installed at that version by the distribution's package
  manager (apt, dnf, zypper, apk), if the distribution has it. When it doesn't, the build
  fails and lists the versions there are. A tool of several packages (`java`) takes the version on
  each package instead. Arch, MSYS2 and Homebrew have only today's packages, so they take none.
- **A tool wjtest installs itself** (`uv`, and on Windows and macOS most of them) is fetched at that
  version, its checksum taken from its publisher's own list; one without a checksum is refused.
  Qt and Rust take any version (their installers check what they fetch).
- **A tool that declares its versions** (`versions` in its catalog entry: `android-emulator`'s
  Android API levels) takes only those, and the UI offers them as a menu: `android-emulator=34`
  is Android 14; another is refused with the ones there are.
- **A wildcard is looked up once**, and the layer keeps what it found. `--force` or **Get newer
  packages** looks again.
- **In a terminal, quote a `*`:** `--packages 'jq=1.*'`.
- **On Windows, vcpkg's libraries** can be built with the environment, so a project's builds take
  them from vcpkg's cache: `vcpkg = { manifest = "vcpkg.json" }` (the project's own file, with its
  baseline) or `vcpkg = { baseline = "<vcpkg commit>", packages = ["angle", "gtest=1.17.*"] }`.
  The project's build reuses them only when it asks for the same versions with the same compiler,
  so the manifest form is the one to use for a project's own libraries.

### On this computer: wjtest hostenv

An environment's toolsets can also be installed on this computer itself, for wjtest only: from
conda-forge (by a pinned micromamba, its sha256 checked), into a folder of wjtest's, apart from
the tools the computer already has and from other environments.

```sh
wjtest hostenv build c-cmake                          # a named environment
wjtest hostenv build --toolsets "cmake=3.31.*" ninja  # or toolsets by name, with versions
wjtest hostenv build c-cmake "cmake=3.31.*"           # a named environment with another version of its tool
wjtest hostenv build c-cmake --keep                   # and kept (never removed by Clean up)
wjtest hostenv run c-cmake -- cmake -S . -B build     # a command in it
wjtest run --on c-cmake@host -- 'cmake -S . -B b && cmake --build b'   # a run in it
wjtest term --on c-cmake@host                         # a shell in it, in this folder
wjtest hostenv list                                   # each one: size, last use, toolsets
wjtest hostenv rm <name> | rm --all                   # removed; built again when next asked for
wjtest hostenv clean                                  # micromamba's package cache, what no environment uses
wjtest hostenv keep <name> [--off]                    # kept for good (never cleaned up), or a cache again
wjtest hostenv gc [--dry-run]                         # unused ones and unfinished builds removed
```

- **One folder per request**, `host-envs/<toolsets>-<key>/` under wjtest's home, keyed like a
  layer (the toolsets' packages and versions, the system, the architecture). The same request is
  built once and reused; another version (`cmake=3.31.*` beside `cmake`) is another folder, so
  projects asking for different versions never meet. A build runs under a lock, and its record
  (`env.json`) is written last: a folder without one is an unfinished build, removed and built
  again.
- **What a command in it gets:** on `PATH`, the environment's programs, then a few basic
  utilities (`sh`, `basename`, `uname`, ...); none of the computer's own tools. The user's
  variables that would point a build elsewhere (`JAVA_HOME`, `PKG_CONFIG_PATH`,
  `CMAKE_PREFIX_PATH`, `LD_LIBRARY_PATH`, `CC`, conda's own, ...) are left out. On macOS,
  `SDKROOT` is Apple's SDK (the Command Line Tools' or Xcode's): every program links the system's
  libraries from it, and conda-forge's compilers use it rather than bringing one. Each package's
  activation script runs first (openjdk's sets `JAVA_HOME` to its own JDK).
- **micromamba's own files** (its package cache, its record of the environments it made) stay
  under wjtest's data folder too: nothing is written to `~/.conda`, `~/.mamba` or `~/.cache`.
- **The tools' caches** (pip, npm, Cargo, Go, Gradle, Maven, uv, ccache, and `XDG_CACHE_HOME`)
  go in the project's build cache, `cache/host/<key>/` under wjtest's data folder (the key is
  the source's name unless `--cache` says otherwise), not the home folder; a terminal or
  `hostenv run` in the same folder shares it. With `--no-cache`, they're the run's own and
  removed at its end. Go's module cache is kept writable (`GOFLAGS=-modcacherw`), so the folder
  can be removed like any other. User settings kept in those folders (`~/.gradle/gradle.properties`,
  `~/.m2/settings.xml`, `~/.cargo/config.toml`) aren't read there.
- **Each toolset's check** runs when the environment is built, with only that environment on
  `PATH`, and `HOME` and the tools' caches in a folder of its own, removed after; a failing one
  fails the build and leaves nothing behind.
- **Cleaning up:** an environment not used for `[host] unused_tools_days` (30 by default; 0:
  never) and not kept (`hostenv keep`, or Keep on the Physical page), and a build left unfinished, are removed with unused layers (`wjtest image gc`, Clean up
  on the Disk page, `wjtest hostenv gc`), then micromamba's packages no other environment links.
  One being built or that an Android device runs from stays. Each environment's page
  (Environments) lists its builds on this computer, and removes one.
- **Downloads go in the environment too.** A toolset conda-forge doesn't have, but which has
  its own table for this system in the catalog (`[android-sdk.conda-macos]`), is installed by its
  script, as the user, into the environment's folder: Google's pinned command-line tools (sha256
  checked), then sdkmanager's platform-tools, platform and build-tools, with the environment's
  own JDK. Its variables (`ANDROID_HOME`, `ANDROID_USER_HOME` under wjtest's data folder,
  `ANDROID_ADB_SERVER_PORT` wjtest's own) point there, never at an SDK the computer already has
  or at the user's adb server. A host table's variables can name the environment (`{prefix}`),
  wjtest's data folder (`{data}`) and that adb port (`{adb_port}`). The Android SDK is there
  for macOS on Apple silicon and for Linux on x86-64.
- **What a host can't have is refused**, naming a container or VM instead: toolsets conda-forge
  doesn't package or that install system-wide (`deb`, `flatpak`, `sshfs`, `msvc`, ...), a
  distribution's `packages` (conda-forge's can be given: `packages = { conda = ["zlib"] }`) and
  vcpkg libraries. On Windows nothing is available yet (micromamba isn't pinned there).
- **A terminal in it** (`wjtest term --on c-cmake@host`) is bash without its startup files
  (`~/.bashrc` and the profile would put the computer's tools back on `PATH`), its prompt naming
  the environment, its history kept in the environment's folder. `--shell zsh` runs that shell as
  it is, startup files included. `-- command` runs one command and exits with its code.
  `--keep`, `--copy`, `--root` and `--desktop` are for containers and VMs.
- **Not a sandbox:** a command in an environment runs as the user, with the user's files. What it
  isolates is the tools.
- **Builds use conda-forge's libraries.** A program built there links conda-forge's (its C++
  library, for one) from the environment, and conda-forge builds for an older system baseline;
  a container or VM target gives what a distribution would build.

Licences are asked for when an environment is built, as with layers; one already built is used
as it is. Each toolset's conda-forge names are in the catalog
(`conda = [...]`; see [Tests and checks](tests.md#the-toolset-catalog) for how they're checked).

## Network access

A target's containers can be started with no network at all (`--network none`): **Network
access…** in the target's menu on the Machines page (Docker), stored in `config.toml`:

```toml
[containers]
offline = ["alpine-3.23-xfce"]   # these targets' containers get no network
```

That covers every container started from the target's images: `wjtest test`, `wjtest run`
(as `--offline` does for one run) and the Machines page's Start. The images themselves are
built with the network. Running containers keep what they started with.

## Network

`wjtest test` watches each container's network from outside, as wjtestd watches a VM's:

- **Its packets.** A second container shares its network (`--network container:<name>`, as
  root with `NET_RAW`, from the same image) and captures what goes in and out. The session
  waits for it before the build, so nothing is missed.
- **Which process.** The agent's `netprocs.py` samples the session's processes' sockets, so each
  destination lists who connected. A connection that opens and closes within a tenth of a
  second, or a name lookup, is seen on the wire without its process.
- **For the checks.** The agent's `net` module reaches the watch on a socket mounted at
  `/run/wjtest-net`, so `Results` records each check's own network use and `net.watch()`
  works as in a VM.

After the session, `network.json` is the whole run's activity and the `[network]` verdict
([projects](projects.md#network)): a run whose processes broke it fails, and the summary's
Network column says why. An offline target isn't watched (it has no network), nor is any with
`WJTEST_CONTAINER_NETWATCH=0`.

## Building for another CPU

On an Apple silicon Mac (or any arm64 computer), images are built for arm64.
`WJTEST_CONTAINER_PLATFORM=linux/amd64` builds them for amd64 instead (through emulation),
named `wjtest-<target>-amd64` beside the native ones.

## Registries

Images come from any registry: Docker Hub, ghcr.io, Amazon ECR, Google's and Azure's, a
company's own. wjtest pulls with the container engine's own logins and never stores a registry's
credentials. Public images need none; for a private one, log in in a terminal:

```sh
docker login ghcr.io                     # a GitHub token with read:packages as the password
aws ecr get-login-password --region eu-west-1 | docker login --username AWS --password-stdin <id>.dkr.ecr.eu-west-1.amazonaws.com
gcloud auth configure-docker europe-docker.pkg.dev
```

When a pull fails, wjtest says why in those terms: the login line for that registry, "no such
image or tag", or Docker Hub's pull limit. References are stored in full
(`docker.io/library/ubuntu:24.04` for `ubuntu:24.04`), so Docker and Podman read them alike.

The Machines page's **Docker › Registries** lists the registries the container engine is logged in to,
and how: a login, or a credential helper. It reads only which registries those are, never a
secret. In **Add image**, once a repository is entered, its tags are offered to pick
from: Docker Hub's, or any registry's when `skopeo` is installed. Nothing is sent while
a name is still being typed.

## In the UI

The Machines page's **Docker** section shows each target as a tree: its base, the setup on it, and the project
images on that, with sizes, ages and "outdated" marks. From there: build, rebuild the
setup or the base, make an older setup current, remove images, browse an image's files, and
see the containers running now with their leases. **Add container** creates a container
blueprint from a form.
