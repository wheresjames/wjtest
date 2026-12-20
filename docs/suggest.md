# Suggest: what Start's Plan finds in a project

Start's **Build and test** has four steps: **1 Source**, **2 Plan**, **3 Machines**, **4 Review**.
The Plan is what runs. On arriving at it, wjtest looks through the project (a repository, or a
folder on this computer) and lists everything it could run there: the project's own
`wjtest.toml` builds, each CI job, and each build file's command. Nothing is ticked. The rows
ticked become the run's steps, in the list's order; they can be reordered, opened to change
its commands, and custom steps can be added.

```
  1 Source ──► 2 Plan ─────────────────────────► 3 Machines ──► 4 Review ──► Run
  a repo or    rows found, none ticked:            suggested       in sentences,
  a folder     ☐ wjtest.toml: test                 from the plan   each with change
               ☐ CI: build (ubuntu, windows)
               ☐ CMakeLists.txt: cmake build
               + a custom step
```

It only reads. It never clones the whole repository, never runs anything from it, and never
saves anything. This page explains exactly what it reads, what it finds, the order it lists
them in, and how the ticked rows become one run.

## What it reads

**A git repository** (an `https://` URL, or a path to a repository on this computer):

- If wjtest already has its own copy of the repository (a run cloned it before) and that copy
  has the branch, tag or commit, it reads that copy without using the network. The message
  says "wjtest's copy from an earlier run".
- If not, it fetches only the tip of that one branch, tag or commit (the default branch when
  none is given): `git fetch --depth 1 --filter=blob:none`. That gives the file names but no
  history and no file contents. A server that can't leave contents out sends that one snapshot
  whole, and the message says so.
- From that tip it takes:
  - **the names** in the top folder, files and folders alike, to see what's there;
  - **the contents** of only these files, when they're at the top: `CMakeLists.txt`,
    `package.json`, `Makefile` (or `makefile`), `wjtest.toml`, and Gradle's `settings.gradle`,
    `build.gradle` (each also as `.kts`);
  - **the CI workflows** in `.github/workflows/` (`*.yml` and `*.yaml`): up to 8 of them,
    each under 300 KB.
- Each git command gives up after 60 seconds. It never prompts for a password: if the server
  asks for one, it stops and says so. It never reads submodules.

**A folder on this computer** is read where it is. Nothing is copied. The folder must be on
the computer whose wjtestd is in use, and that computer must allow the path. The same files
are read as for a repository, but every workflow in `.github/workflows/` is read, with no count
or size limit.

Zips and uploaded files can't be used: Build and test needs a repository or a folder.

Only the top folder counts. A `CMakeLists.txt` that's only in `src/`, or a `wjtest.toml` in a
subfolder, isn't seen.

## What it finds, in order

Everything it finds is listed in this order: the project's `wjtest.toml` first, then CI, then
the build files.

### 1. The project's `wjtest.toml`

This applies when there's a non-empty `wjtest.toml` at the top.

**The project's own test** comes first, when a run can do something of it: a build or test
command, or Try it. A `wjtest.toml` whose test is its checks (`[checks] dir`, run by `wjtest
test`) and a prepare script isn't offered: a run would only prepare the machine. Its sections
are turned into a recipe, the same way as for the `project` recipe of `wjtest run` (see
[Projects](projects.md)):

| In `wjtest.toml` | Becomes |
|---|---|
| `[project] name`, `exclude` | the item's name; files left out of the copy |
| `[targets]`: `vms`, `containers`, `[[targets.vm]]` | the machines (`on`) |
| `[envs.*]` | environments, as they are |
| `[vars]`, `[vars.<os>]` | parameters, shared and per system |
| `[prepare.<os>] toolsets` | each system's toolsets |
| `[prepare.linux] packages` | packages |
| `[prepare.<os>] script` | a step that's cached as a layer |
| `[deploy.<os>] command` (or `commands`) | a build step for that system; run with `vsdev` on Windows when it uses MSVC |
| `[check.<os>] command`, `reports` | a test step, and its reports |
| `[check.<os>] app` | Try it's app; `[checks] dir` comes with it |

It's listed only if the file gives it some steps or machines. Things that only `wjtest test`
does are left out, and the item says how many ("2 left out"; hover to see them): session
hooks, deploying into a kept machine, `[deploy] files` and `scripts`, `[tasks]`, `[network]`,
`[report]`, `[targets] physical` and the `[*.container]` sections. Deploy commands run in the
source folder, not in `~/<project>-src`.

**Its named runs** follow, in the file's order: each `[runs.<name>]` (an installer, a package,
screenshots; see [Projects › runs](projects.md#runsname)). A named run takes the file's shared
settings (`exclude`, and `[targets]` as its machines when it names none), but not the project's
test: none of its steps, `[check.*]`, `try` or `[checks]`. A named run that is a
[sequence](runs.md#sequences) isn't a row: its runs need machines of their own (Start's Recipes
runs it).

### 2. One of wjtest's examples

This applies only to a repository URL, not a folder. If one of wjtest's own
[examples](runs.md#examples) builds the same repository, a notice says so (Start › Examples
has it). It isn't a row: an example is a whole recipe of its own, often with files of its own. The URLs are compared ignoring case, `http(s)://`, a
trailing `.git` and trailing slashes.

### 3. The CI jobs (GitHub Actions)

Every job in every workflow that has at least one `run` step is listed, named
"<workflow> › <job>", with its step count and systems. They're sorted by these tests, in order,
across all the workflows:

1. It isn't a release, deploy, publish, docs, lint or pages job (judged by its id and name).
   Those come last.
2. Its id or name contains build, test, ci or check.
3. It runs on the most systems.
4. It has the most `run` steps.

**The job's systems** come from `runs-on` (windows, macos/mac, or anything else as Linux). If
`runs-on` is a matrix expression, they come from the matrix key it names (usually `os`),
including `include:` entries. If no system can be found, it assumes Linux.

**Each step** of the job is handled like this:

- An `if:` about `runner.os` or `matrix.os` (`==`, `!=`, `startsWith`, `contains`) limits the
  step to those systems. Other `if:` conditions are ignored.
- `actions/checkout` is dropped. Its `submodules` and `lfs` settings are kept.
- Setup actions become toolsets, with the version from `with` when one is given (for example
  `node=20.*`):

  | Action | Toolset |
  |---|---|
  | `actions/setup-node`, `pnpm/action-setup` | `node` |
  | `actions/setup-python` | `python` |
  | `actions/setup-go` | `go` |
  | `actions/setup-java` | `java` |
  | `dtolnay/rust-toolchain`, `actions-rs/toolchain` | `rust` |
  | `jurplel/install-qt-action` | `qt6` |
  | `lukka/get-cmake` | `cmake` |
  | `seanmiddleditch/gha-setup-ninja` | `ninja` |
  | `ilammy/msvc-dev-cmd`, `microsoft/setup-msbuild` | `msvc2022` (Windows only) |
  | `msys2/setup-msys2` | `msys2` (Windows only), and its `install`/`pacboy` names as MSYS2 packages |

  `mlugg/setup-zig` and `subosito/flutter-action` have no toolset, and the message says so.
- Cache, upload and download artifact, release and coverage actions are left out, each with a
  reason. Any other action is left out as a JavaScript action that has nothing to run here.
- Each `run:` becomes a step with the same name (up to 40 characters), the same text, systems
  and `working-directory`, plus `continue-on-error`, and its `env` without `${{ }}` values. Its
  shell is mapped:

  | `shell:` | Step's shell |
  |---|---|
  | `msys2 {0}` | `msys2`, Windows only |
  | `pwsh`, `powershell` | `pwsh` |
  | `cmd` | `cmd`, Windows only |
  | `bash` | `bash`; on a Windows-only job, `msys2` (Actions' bash on Windows is Git's) |
  | none | the recipe's default: sh, and PowerShell on Windows |

  These are run as they are but flagged in the message: a step that uses `${{ }}`
  expressions, and a step with no shell that runs on Windows and other systems and uses
  shell-only syntax (`&&`, `$VAR`, `export`, line continuations, and so on).
- The job's own `env` is kept, without `${{ }}` values.

If every system needs the same toolsets, they're set once. If not, they're set per system.
If the job set up no toolsets, they come from the build files (the toolsets table in step 4,
for every build file present). In an Android project (step 4), a job that did set some up
gets `android-sdk` added: a CI runner has the SDK already, and `setup-java` brings only its JDK.
A `.gitmodules` file at the top turns submodules on.

Nothing from the workflow is run while suggesting.

### 4. The build files

Every build file at the top is listed, newest build system first: when a project has several,
the newer one is usually its real build, and the older one a wrapper.

| File | Items, and their commands |
|---|---|
| `Cargo.toml` | **cargo test**: `cargo build && cargo test` |
| `go.mod` | **go test**: `go build ./... && go test -json ./... > go-test.json; go test ./...` (and `go-test.json` as its report) |
| `pyproject.toml` | **pytest**: a venv, `pip install -e '.[test]' pytest`, then `pytest --junitxml=junit.xml` |
| `settings.gradle`, `build.gradle` (or `.kts`), an Android project | **gradle assembleDebug**: the debug APK (`*/build/outputs/apk/**/debug/*.apk`, a flavoured app's too), with an install check that tries it on an Android device; **gradle testDebugUnitTest**: its unit tests on the JVM, and their JUnit XML |
| the same, another Gradle project | **gradle build**: compiles, tests and assembles every module, and the JUnit XML |
| `meson.build` | **meson test**: `meson setup build && meson test -C build` |
| `CMakeLists.txt` | **cmake build**: `cmake -B build && cmake --build build`, plus `&& ctest --test-dir build --output-junit junit.xml` if it mentions `enable_testing` or `add_test` (then it's **cmake build and ctest**) |
| `package.json` | **npm test**, if it has a real test script, then **npm run \<script\>** for each other script: `npm ci` (with a `package-lock.json`) or `npm install`, then the script. With no scripts: the install only. |
| `setup.py` (when there's no `pyproject.toml`) | **pytest**: a venv, `pip install -e . pytest`, then `pytest --junitxml=junit.xml` |
| `Makefile` or `makefile` | **make**, then **make check** and **make test** for the targets it has: `make && make check` |
| `docker-compose.yml`, `compose.yaml`, etc. | **docker compose**, with no command: it must be written (it starts containers, so it needs a VM with Docker) |

Each item uses wjtest's toolsets when its file has some, and packages otherwise:

| File | Toolsets | Packages, otherwise |
|---|---|---|
| `Cargo.toml` | rust, c | cargo |
| `go.mod` | go | golang |
| `pyproject.toml`, `setup.py` | python | python3, python3-venv, python3-pip |
| `meson.build` | meson, ninja, c | meson, ninja-build, g++ |
| `CMakeLists.txt` | cmake, ninja, c | cmake, g++, make |
| Gradle, an Android project | android-sdk (it brings its JDK) | gradle, default-jdk-headless |
| Gradle, another project | java | gradle, default-jdk-headless |
| `package.json` | node | nodejs, npm |
| `Makefile` | (none) | make, gcc |

`git` is added to any toolsets.

**Gradle.** A project is an Android one when its top `settings.gradle` or `build.gradle` (or
`.kts`) names the Android Gradle plugin: `com.android.application` or `com.android.library`, the
version catalog's `libs.plugins.android.application` or `.library`, or an old `buildscript`'s
`com.android.tools.build:gradle`. Gradle runs through the project's wrapper when it has
`gradlew` (`chmod +x gradlew && ./gradlew --no-daemon`), and otherwise as `gradle --no-daemon`.
Its rows run on Linux and macOS; an Android project's on Linux: the `android-sdk` toolset is in
Linux machines and on a Mac's own host, but not in a macOS VM. For a Mac's host, add macOS to
the step's systems in the Plan, or run `wjtest run --on <mac>/host` from a terminal. The reports are every module's
`**/build/test-results/**/TEST-*.xml`.

The APK row's install check starts unticked, as every row's does (Review › Install check). Ticked,
with no machines named for it, the APK goes onto an Android device of the computer that
built it: a node's build onto that node's `android-35@host`, this computer's onto its own (see
[Mobile](mobile.md)). The run's page has **Try it on a device…** for it either way.

If it finds nothing at all, it says "nothing recognised at its top: give the command".

## From rows to a run

**Ticking** a row adds its steps to the run; the list's order is the run's. Drag a row by ⠿ to
move it. Each row says where it came from and which systems it runs on.

**Opening** a row (its name, or "N steps") shows its steps: each one's name, its command, the
systems it runs on (Linux, macOS, Windows) and its shell. Something different on Windows is a
step of its own, ticked for Windows only. A command is the same on every machine it runs on.

**+ Add a custom step** adds a row with an empty command, ticked. When nothing is found,
the quick-start templates fill one in: cmake, make, npm, pytest, cargo.

The ticked rows merge into one run:

| Part | How |
|---|---|
| Steps | each row's, in order; a name used twice gets its row's name in front |
| A row that names machines | its steps that say no system run only on those machines' systems |
| Toolsets | each system gets those of the rows that run on it |
| Packages, artifacts, variables | combined; a variable two rows set differently is left out, and said |
| Time limit | the rows' added up |
| Install check | the first row's; another's is left out, and said |
| Submodules, LFS | on when any row wants them |

The run's other fields (tools, artifacts, time limit...) take the merged values unless they've been
changed in Review since.

**Machines** then suggests where, from the plan: for each system its steps run on, this
computer's machines of that system (the machines a row names first; then, for Linux, its Docker
targets; then VMs), the first ticked as Machines opens (not before). When some steps run on any system, Linux is ticked for
them, and the other systems are offered unticked. **Other machines…** has the full list, machines by name, and
Make one. Once a machine is ticked or unticked by hand, a change to the plan doesn't change them.

**Review** says the run in sentences (the source, the machines, the steps, what's kept, the
tools, the install check, the time limit), each with **change**, and warns when the plan has steps for a
system no machine is picked for. It's the first section in Review's list; the others beside it
are Tools and packages, Artifacts, Install check, Variables, Run, As a file, and As a command.

A recipe, an example, or a run to edit opens at Review, as one ticked row.

wjtest's example of the same repository isn't a row: a notice says it exists, under Start's
Examples.

## Limits

- It reads only the top folder (and `.github/workflows/`). It doesn't see build files in
  subfolders. A Gradle project is judged Android from its top build files only: one whose
  Android plugin is applied only in a module's `build.gradle` (and not named at the top) gets
  **gradle build**.
- It reads GitHub Actions only, not GitLab CI or other CI systems.
- Start makes one run. Runs that need separate machines of the same system, one after another,
  are a [sequence recipe](runs.md#sequences).
- A folder on this computer is run for this computer's own user only. On a node others use,
  Review's **As a command** gives the line to run in a terminal instead.
- Suggest runs in wjtestd, so it needs a running wjtestd.
