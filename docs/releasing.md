# Releasing wjtest

A release is a tag, `v<version>`, and the files built from it:

| File | Made by | For |
|---|---|---|
| `wjtest-<version>.tar.gz` | `tools/pypi-build` | The source package: PyPI, and the Homebrew formula's `url` |
| `wjtest-<version>-py3-none-any.whl` | `tools/pypi-build` | The wheel: PyPI |
| `wjtest-<version>-windows-x64-setup.exe` (+ `.sha256`) | `tools/windows/build.py --wheel <the wheel>` | The Windows setup program |

The published files are built from the tag by CI ([the release workflow](#the-release-workflow-ci)).
Before anything is pushed, `tools/release-check` builds the same files with the same scripts on
this computer and tries them on fresh machines with wjtest itself.

## Checking a release before pushing

```sh
tools/release-check                         # HEAD: tests, build, then every check
tools/release-check --ref v1.0.0            # a tag (or a branch, a commit)
tools/release-check --only build,windows    # some stages: tests, build, linux, windows, macos
tools/release-check --uncommitted           # the working tree as it is (trying the tooling itself)
tools/release-check --tests-here            # the tests on this computer, not the runner-like VM
```

Once, for the tests stage: `wjtest machine add ubuntu-26.04 --desktop console`.

```
 clean clone ─► tests ─► build ─────────► release/ ──┬─► linux    install.sh, the wheel, the daemon
 of REF         ruff,    pypi-build,      sdist,      │            (Debian and Fedora containers)
                pytest   build.py --wheel wheel, .exe,├─► windows  setup /S, the command, doctor,
                                          formula,    │            wjtestd, uninstall /S, install.ps1
                                          SHA256SUMS  └─► macos    install.sh, then Homebrew: the
                                                                   formula's install, test, audit,
                                                                   agents, tray's Qt, uninstall
```

1. **A clean clone** of REF in `build/release/<stamp>/src`. Changes that aren't committed
   aren't in it; it says so. `--uncommitted` copies the working tree instead.
2. **tests**: `ruff` and the test suite (`tools/release/tests.sh`, the script the workflow's
   `tests` job runs), on a VM made like GitHub's `ubuntu-latest` runner, while the build runs:
   `wjtest.toml`'s `release-tests`, on `ubuntu-26.04-console`.
   - The same release as the runner (Ubuntu 26.04, from Ubuntu's server cloud image, no
     desktop), with the runner image's apt packages (GitHub's published list), Docker and uv,
     run as a normal user with sudo. The packages are a cached layer: only the first run
     installs them.
   - Not the same: the runner's SDKs and language toolchains, which the tests don't use, and
     `/dev/kvm` (the tests that would need it stand it in). GitHub's manual workflow run remains
     the exact check.
   - `--tests-here` runs them on this computer instead: quicker, less like CI.
3. **build**, into the clone's `release/` folder:
   - `tools/pypi-build`: the source package and the wheel, checked (they hold exactly the
     tracked files, `twine check`, the wheel installs and runs).
   - `tools/windows/build.py --wheel <that wheel>`: the setup program, with that same wheel in it.
     Its Python download is checked against a pinned sha256.
   - The Homebrew tap's formula (`--tap`, `WJTEST_TAP`, default `../homebrew-tap`) as
     `wjtest.rb`, for the Mac's check.
   - `SHA256SUMS` of them all. Each check starts by comparing what it received against it.
4. **linux, windows, macos**: the `release-check-<os>` runs in `wjtest.toml`, at the same time,
   each with the clone as its source. Each runs `tools/release/check-<os>.*` on a fresh machine:

   | Check | Machine (the recipe's) | What it does |
   |---|---|---|
   | `linux` | `docker:debian-13-xfce`, `docker:fedora-45-console` | `install.sh --source file://…sdist`, `--version`, `help`, `doctor`, the daemon starts and stops; the wheel in a fresh venv |
   | `windows` | `vm:windows-11` | The setup program with `/S`: `--version`, `help`, `doctor`, wjtestd answers; `uninstall.exe /S` removes it; `install.ps1` from the source package |
   | `macos` | `vm:macos-15` | `install.sh` from the source package; Homebrew (installed first if missing); the formula pointed at the source package: `brew install --build-from-source`, `brew test`, `brew style`, `brew audit --strict --new`; `doctor` sees the Homebrew install; `service install` writes the `opt` path; `tray install --qt`; uninstalling |

   Another machine: `--linux`, `--windows`, `--mac` (or `WJTEST_RELEASE_LINUX`,
   `WJTEST_RELEASE_WINDOWS`, `WJTEST_RELEASE_MAC`), e.g. `--mac vm:<node>/macos-15` for a Mac
   node's VM. `--keep-failed` keeps a failed check's machine for two hours.

Each check is an ordinary run: `wjtest runs`, the UI's Activity page, and its report. One
check alone, on files built before:

```sh
wjtest run release-check-windows --src build/release/<stamp>/src --yes
```

The files and logs stay in `build/release/<stamp>/` (`summary.txt`, `logs/`); delete old ones
when no longer needed.

It never pushes, tags or uploads anything.

## The release workflow (CI)

`.github/workflows/release.yml` builds and checks the same files on GitHub's runners:

| Job | Runner | What it does |
|---|---|---|
| `tests` | Ubuntu | `ruff`, the test suite |
| `build` | Ubuntu | A tag must be `v<PROJECT.txt's version>`. `tools/pypi-build`, then `tools/windows/build.py --wheel` (NSIS and mingw-w64 from apt), `SHA256SUMS`; the files as the `release-files` artifact |
| `check-linux` | Ubuntu | `tools/release/check-linux.sh` |
| `check-windows` | Windows | `tools/release/check-windows.ps1` |
| `check-macos` | macOS 15 | `tools/release/check-macos.sh`, with the tap's formula (`<owner>/homebrew-tap`) when the tap exists |
| `release` | Ubuntu | Tags only, after `tests`, `build`, `check-linux` and `check-windows` pass: build provenance attestations for the files, then a **draft** GitHub Release with them and `SHA256SUMS` |

- **A pushed tag `v*`** runs all of it. The Release stays a draft until it is published on
  GitHub.
- **Run workflow** (Actions, by hand) builds and checks without a Release; the files are
  the run's `release-files` artifact.
- Anyone can check a file came from this workflow:
  `gh attestation verify wjtest-1.0.0-windows-x64-setup.exe --repo wheresjames/wjtest`.
- Actions are pinned to commits; the jobs get only the permissions they need (`contents:
  write` and the attestation ones for the `release` job alone).

## Publishing

1. `tools/release-check` passes (on the commit to be tagged).
2. Bump `PROJECT.txt` if needed, commit, tag `v<version>`, push the commit and then the tag.
3. The release workflow builds, checks and makes the draft Release. Look at it, and at
   `check-macos` (passed, or `tools/release-check` passed on a Mac), then publish it.
4. The Homebrew tap's formula: the Release's source package as `url`
   (`https://github.com/wheresjames/wjtest/releases/download/v<version>/wjtest-<version>.tar.gz`)
   and its `sha256` (in `SHA256SUMS`).
5. PyPI: `tools/pypi-upload` (`--dry-run` first) downloads the Release's source package and
   wheel, checks them against `SHA256SUMS` and their attestations, then uploads them with twine.
