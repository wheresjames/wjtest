# Tests and checks

Every test and check available, in one place: what each is, when to run it, and how. There are two
kinds:

- **checks of a project's software**, which wjtest runs: the project's own checks, a run's
  tests, installers tried on fresh machines, what a package links;
- **tests of wjtest itself**, for working on wjtest: its test suite, its guest checks, and the
  scripts in `tools/` that check it end to end.

Each has its own page with the details; this page links to it.

## At a glance

| Test | What it checks | When | How |
|---|---|---|---|
| [A project's checks](#a-projects-checks) | the project's application, driven by its `run.py`, on containers and VMs | during development, and before a release | `wjtest test`, `wjtest check <ref>` |
| [A run's tests](#a-runs-tests) | the build's own test suite (JUnit, CTest, TAP, Go) | every run that runs them | `wjtest run` finds their reports |
| [The install check](#the-install-check-i1-to-i5) | an installer on a fresh machine: installed, added, launched (I1 to I5) | after a build, or on any installer | a recipe's `[try]`, Start's Install and run checks, `wjtest open --install --check` |
| [Android's install check](#androids-install-check) | an APK on a fresh Android device (I1 to I5) | after an Android build | `[stages] try = ["android-35@vm:…"]` |
| [What the package links](#what-the-package-links) | that a fresh machine has the libraries the artifacts load | after every run | automatic; `[package] check` |
| [A Homebrew formula](#a-homebrew-formula) | a formula as a tap's users meet it | before publishing a formula | `wjtest run --check-formula F.rb` on macOS |
| [This computer](#this-computer) | that wjtest can run here | after installing, when something won't start | `wjtest doctor` |
| [wjtest's test suite](#wjtests-test-suite) | wjtest's code: lint and about 1,200 tests | every change to wjtest | `pytest`, `tools/release/tests.sh` |
| [Guest checks G1 to G12](#guest-checks-g1-to-g12) | wjtest's guest agent and drivers, in real desktops | after changing the agent or a driver | `wjtest test` in wjtest's source |
| [Android end to end](#android-end-to-end) | wjtest's Android support on a real emulator | after changing Android code | `tools/android-check` |
| [The toolset catalog](#the-toolset-catalog) | that toolsets.toml's packages exist and install | after changing a toolset | `tools/check-toolsets` |
| [A release](#a-release) | a release's files, built once, on fresh machines | before every release | `tools/release-check` |

## Checking a project

### A project's checks

A project's checks are a `run.py` (or any other program) in the project, which wjtest copies
into each machine together with its guest agent and runs there. The agent opens and drives the
application's windows, takes screenshots and writes `results.json`, from which wjtest produces a
report. Each check has an id chosen by the project (`C1`, `C4`, ...).

- **When:** during development (`wjtest check` on one held VM), and on every target before a release
  (`wjtest test --all`).
- **How:** `wjtest test [target...] [--only C1,C4] [--repeat N]` leases fresh machines, deploys,
  checks and releases them; `wjtest check <ref>` checks one that is held. `--repeat 5` finds a flaky
  check. Each run also gives a network verdict: what the app reached.
- **More:** [Writing checks](checks.md), [Projects](projects.md), [Reports](reports.md).

### A run's tests

A `wjtest run` that runs the project's own test suite (`ctest`, `pytest --junitxml`, `go test -json`, ...)
has its results found, copied back and counted: "142 passed, 3 failed (ctest)", with the
failures by name, in the terminal, the UI and the report.

- **When:** every run whose command runs tests.
- **How:** automatic for JUnit XML, CTest and TAP in their default locations; `--reports` for others.
- **More:** [Runs: Test results](runs.md#test-results).

### The install check (I1 to I5)

An installer (or archive, or program) installed on a fresh VM with nobody at the screen, then
checked. It's a run's **try stage** (a recipe's `[try]` and `[stages] try`), Start's **Install
and run checks**, and `wjtest open <ref> --file … --install --check`. Each gives a report with a
screenshot.

| Check | | Passes when |
|---|---|---|
| I1 | copied in | the file reached the VM (a link: fetched there, or here and copied) |
| I2 | installed | the installer ran and said so (its exit status) |
| I3 | what it added | files (a `.deb`'s or `.rpm`'s list), apps (Flatpak, Snap) or programs (Windows' Add/Remove Programs) are new |
| I4 | launcher | it added an application menu entry (Linux's `.desktop`, a new Start menu shortcut on Windows) |
| I5 | starts | it starts in the desktop session and is still running after the wait (12 s; `[try] wait`), with `[try] window`'s window if given, and the screenshot isn't all one colour. One that ends first fails at once, saying how: aborted, crashed, its exit status, its last output, or Windows' or macOS's record of the crash |

- **When:** after a build that produces an installer (the try stage runs it automatically), or
  for any installer received from elsewhere.
- **More:** [Runs: Try it, and the install check](runs.md#try-it-and-the-install-check),
  [Web UI](web-ui.md).

### Android's install check

The same I1 to I5 for an APK on a fresh Android 15 device (an emulator in a VM): copied in,
`adb install`ed, the package it added, its launcher activity, and that it starts and is still
running after the wait without having crashed, with a screenshot. A crash fails it with
Android's reason and the app's own crash report.

- **When:** after a build that makes an APK.
- **How:** `[install] android` and `[stages] try = ["android-35@vm:debian-13-xfce"]` in a recipe.
- **More:** [Android: Building and trying an app](mobile.md#building-and-trying-an-app).

### What the package links

After every run, each program and library in the artifacts is checked against what it loads: a
library that's neither in the package nor on a fresh machine is listed.

- **When:** automatically, after every run.
- **How:** `[package] check = "fail"` makes a gap fail the run (`"warn"` by default); `ignore`
  lists what a fresh machine gets elsewhere.
- **More:** [Runs: What the package links](runs.md#what-the-package-links).

### A Homebrew formula

A formula from the project's source, checked the way a tap's users meet it: installed from source, its
`test`, `brew linkage --test`, `brew style`, `brew audit --strict`, and uninstalled.

- **When:** before publishing a formula, or after changing one.
- **How:** `wjtest run --on vm:macos-… --check-formula Formula/app.rb`.
- **More:** [Runs](runs.md) (`--check-formula`).

### This computer

`wjtest doctor` says what's installed, whether KVM can be used, disk space, and on a node, what
it exposes to the network. It names what to install for anything missing.

- **When:** after installing wjtest, and when a machine or container won't start.
- **More:** [Installing](installing.md), [Commands](commands.md).

## Testing wjtest itself

These are for working on wjtest, from its source.

### wjtest's test suite

`tests/`: about 1,200 tests (pytest) of wjtest's code, from parsing a recipe to the daemon's API
and its UI's endpoints, with `ruff` for lint. Each test has its own config and data folders
(`tests/conftest.py`), so the user's own configuration and data are never touched. A few are skipped where what they need is missing
(Docker, a built image, `sshd`, Linux's `/proc`).

- **When:** while changing wjtest, the test files that cover the change; the whole suite before
  committing a change to shared code, and before a release.
- **How:**

```sh
python -m pytest -q tests/test_android.py tests/test_toolsets.py   # the files for a change
tools/release/tests.sh                     # ruff and the whole suite, as the release workflow runs them
tools/mac-sync uv run pytest -q -x         # the suite on a Mac (WJTEST_MAC=user@host)
```

### Guest checks G1 to G12

`tests/guest/run.py`: wjtest's own checks of its guest agent and drivers, in real desktops. They
are a project's checks like any other (wjtest's `wjtest.toml` names them), and the example a
project's `run.py` can start from.

| Check | |
|---|---|
| G1 | images: PNG, crop, diff |
| G2 | windows open |
| G3 | screenshots |
| G4 | focus |
| G5 | move and resize |
| G6 | drag by the title bar |
| G7 | fullscreen |
| G8 | progress to wjtest's UI |
| G9 | a music player (`--player`) |
| G10 | maximize and restore |
| G11 | a click focuses a window |
| G12 | right and middle clicks |

- **When:** after changing the guest agent (`src/wjtest/agent/`) or a driver.
- **How:** from wjtest's source, `wjtest test windows11` (its `[targets]`), or `wjtest check <ref>`
  on a held VM, with `--only G4,G11` for a subset.
- **More:** [Writing checks: An example to start from](checks.md#an-example-to-start-from).

### Android end to end

`tools/android-check`: the calculator example built and tried, then on a fresh device 2 + 2 =
tapped and `4` read back, a crash's report and exit reason checked, and a frozen emulator stopped.
About 4 minutes once the layers are built.

- **When:** after changing wjtest's Android code (`mobile/`, `checks/androidtry.py`, the
  `android-*` toolsets).
- **How:** `tools/android-check`; `--only drive,crash,stop --apk FILE` skips the build.
- **More:** [Android: Checking wjtest's Android support](mobile.md#checking-wjtests-android-support).

### The toolset catalog

`tools/check-toolsets` checks `src/wjtest/recipes/toolsets.toml` against each Linux family's
repositories, in throwaway containers: that every package it names exists there, and with
`--build`, that each toolset installs successfully. Every toolset also has a `check` command
of its own, run whenever a layer with it is built.

- **When:** after adding or changing a toolset, and after `tools/update-toolsets` (which brings
  the installer toolsets' pinned versions and checksums up to date from their releases).
- **How:** `tools/check-toolsets`; `tools/check-toolsets --build rust go` installs the named toolsets.
  Needs Docker and the network.
- **conda-forge's names** (the `conda` lists, for environments on a host): `--conda` looks each
  one up for Linux, macOS and Windows; `--conda-build [ID...]` installs each toolset into a
  throwaway environment on this computer and runs its check with only that environment's
  programs on `PATH`. No Docker needed; the first lookup of a system fetches conda-forge's
  index (a few hundred MB).

### A release

`tools/release-check` builds a release's files once from a clean clone, the way CI will, and
tries those exact files on fresh machines: the test suite on a VM made like GitHub's runner, then
the Linux, Windows and macOS checks (`wjtest.toml`'s `release-check-<os>` runs) at the same time.

- **When:** before every release, before anything is tagged or pushed.
- **How:** `tools/release-check` (`--only build,linux` for selected stages, `--ref v1.2.0` for a tag).
- **More:** [Releasing](releasing.md).
