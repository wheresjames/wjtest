#!/bin/sh
# Install wjtest from source on Linux (a Raspberry Pi and WSL included) or macOS, for this user
# only. Running it again upgrades. Nothing here runs as root.
#
#   curl -LsSf https://raw.githubusercontent.com/wheresjames/wjtest/master/tools/install.sh | sh
#   curl -LsSf …/install.sh | sh -s -- --ref v1.0.0      # a tag or a branch
#   tools/install.sh                                      # from this checkout
#   tools/install.sh --editable                           # from this checkout, edits take effect
#
# Options (or the environment variable after each):
#   --ref REF        what to install from GitHub: a tag or a branch (WJTEST_REF, default master)
#   --source SRC     a checkout's folder, or a source archive's URL (WJTEST_SOURCE); run from a
#                    checkout, the checkout is the default
#   --editable       install the checkout in place (needs a folder: --source or this checkout)
#   --qt pyside6|none  the tray's Qt (WJTEST_QT). Default: PySide6 on macOS; none on Linux,
#                    where the tray uses the distribution's python3-pyqt6
#   --stop           wjtestd is running: stop it for the upgrade, then start it again
#                    (WJTEST_STOP=1). Its tests and leases stop with it
#   --no-doctor      don't run `wjtest doctor` at the end
#   --service / --no-service  start wjtest at login (`wjtest service install`: wjtestd, and with
#                    it the tray where there's a desktop), or not, without asking (WJTEST_SERVICE=1
#                    or 0). Asked otherwise, when there's a terminal to ask on; without one: not
#
# What it does:
#   1. checks the system: Linux or macOS, 64-bit (x86_64 or arm64), macOS on Apple silicon
#      with Apple's Command Line Tools (wjtest builds its macOS VM helper with them);
#   2. gets uv (https://docs.astral.sh/uv) when it's missing; uv brings Python 3.11+ when the
#      computer has none;
#   3. `uv tool install`s wjtest: ~/.local/share/uv/tools/wjtest, the command in ~/.local/bin;
#   4. runs `wjtest doctor`, which names the system packages still missing (QEMU, Docker, ...).
#      Installing those is left to the user: they need sudo.
#
# `uv tool uninstall wjtest` removes it; wjtest's data and settings stay.
set -eu

REPO="${WJTEST_REPO:-wheresjames/wjtest}"
ref="${WJTEST_REF:-}"
source="${WJTEST_SOURCE:-}"
qt="${WJTEST_QT:-}"
stop="${WJTEST_STOP:-}"
editable=""
doctor=1
atlogin="${WJTEST_SERVICE:-}"

say() { printf '%s\n' "$*"; }
if [ -t 1 ]; then bold='\033[1m' red='\033[31m' green='\033[32m' off='\033[0m'; else bold='' red='' green='' off=''; fi
step() { printf "\n${bold}==> %s${off}\n" "$*"; }
die() { printf "${red}error:${off} %s\n" "$*" >&2; exit 1; }
need_arg() { [ $# -ge 2 ] && [ -n "$2" ] || die "$1 needs a value"; }

# All of it in one function: piped into sh, the whole script is read before anything runs
# (a command reading stdin would otherwise swallow the rest of it).
main() {

while [ $# -gt 0 ]; do
    case "$1" in
        --ref) need_arg "$@"; ref="$2"; shift 2 ;;
        --source) need_arg "$@"; source="$2"; shift 2 ;;
        --qt) need_arg "$@"; qt="$2"; shift 2 ;;
        --editable|-e) editable=1; shift ;;
        --stop) stop=1; shift ;;
        --no-doctor) doctor=""; shift ;;
        --service) atlogin=1; shift ;;
        --no-service) atlogin=0; shift ;;
        -h|--help) sed -n '2,/^set -eu/p' "$0" 2>/dev/null | sed '$d; s/^# \{0,1\}//'; exit 0 ;;
        *) die "unknown option: $1 (--help)" ;;
    esac
done

# ---- 1. The system -------------------------------------------------------------------------
step "Checking this computer"
os="$(uname -s)"
arch="$(uname -m)"
case "$arch" in
    x86_64|amd64) arch=x86_64 ;;
    aarch64|arm64) arch=arm64 ;;
    *) die "wjtest needs a 64-bit computer (x86_64 or arm64); this one is $arch" ;;
esac
pi=""
wsl=""
case "$os" in
    Linux)
        if [ -r /proc/device-tree/model ] && tr -d '\0' </proc/device-tree/model | grep -q "Raspberry Pi"; then
            pi="$(tr -d '\0' </proc/device-tree/model)"
        fi
        grep -qi microsoft /proc/version 2>/dev/null && wsl=1
        [ -n "$qt" ] || qt=none
        say "Linux, $arch${pi:+ ($pi)}${wsl:+ (inside WSL)}"
        ;;
    Darwin)
        [ "$arch" = arm64 ] || die "wjtest on macOS needs a Mac with Apple silicon"
        if ! xcode-select -p >/dev/null 2>&1; then
            say "Apple's Command Line Tools are missing. wjtest builds its macOS VM helper with them."
            say "Their installer opens now; when it's done, run this again."
            xcode-select --install 2>/dev/null || true
            exit 1
        fi
        [ -n "$qt" ] || qt=pyside6
        say "macOS $(sw_vers -productVersion 2>/dev/null || echo ''), Apple silicon"
        # Homebrew's wjtest already: a second copy would compete for the command and the service.
        for p in "${HOMEBREW_PREFIX:-}" /opt/homebrew /usr/local; do
            if [ -n "$p" ] && [ -d "$p/opt/wjtest" ]; then
                die "wjtest is installed with Homebrew ($p/opt/wjtest): upgrade it with 'brew upgrade wjtest'. To use this script instead, 'brew uninstall wjtest' first."
            fi
        done
        ;;
    *) die "this script is for Linux and macOS; on Windows use tools/install.ps1" ;;
esac
case "$qt" in pyside6|none) ;; *) die "--qt is pyside6 or none, not $qt" ;; esac

# Run from a checkout (not piped into sh): install that checkout, unless --source or --ref says otherwise.
here=""
case "$0" in
    */install.sh) here="$(cd "$(dirname "$0")/.." 2>/dev/null && pwd)" || here="" ;;
esac
if [ -z "$source" ] && [ -z "$ref" ] && [ -n "$here" ] && grep -q '^name = "wjtest"' "$here/pyproject.toml" 2>/dev/null; then
    source="$here"
fi
[ -n "$source" ] || source="https://github.com/$REPO/archive/${ref:-master}.zip"
if [ -d "$source" ]; then
    source="$(cd "$source" && pwd)"
    grep -q '^name = "wjtest"' "$source/pyproject.toml" 2>/dev/null || die "$source isn't a wjtest checkout"
elif [ -n "$editable" ]; then
    die "--editable needs a checkout's folder (--source DIR, or run this script from the checkout)"
fi

# ---- 2. uv -----------------------------------------------------------------------------------
step "Getting uv"
uv="$(command -v uv 2>/dev/null || true)"
for p in "${XDG_BIN_HOME:-}" "$HOME/.local/bin" "$HOME/.cargo/bin"; do
    [ -n "$uv" ] && break
    [ -n "$p" ] && [ -x "$p/uv" ] && uv="$p/uv"
done
if [ -z "$uv" ]; then
    if command -v curl >/dev/null 2>&1; then
        curl -LsSf https://astral.sh/uv/install.sh | sh
    elif command -v wget >/dev/null 2>&1; then
        wget -qO- https://astral.sh/uv/install.sh | sh
    else
        die "neither curl nor wget is here to download uv"
    fi
    for p in "${XDG_BIN_HOME:-}" "$HOME/.local/bin" "$HOME/.cargo/bin"; do
        [ -n "$p" ] && [ -x "$p/uv" ] && { uv="$p/uv"; break; }
    done
    [ -n "$uv" ] || die "uv's installer ran, but uv isn't where it puts it"
fi
say "$("$uv" --version)"
bindir="$("$uv" tool dir --bin)"
tooldir="$("$uv" tool dir)"
# wjtestd's login service (systemd's unit, launchd's agent), and whether it runs this install's
# Python (another install's, or none: not ours).
if [ "$os" = Darwin ]; then unit="$HOME/Library/LaunchAgents/com.wjtest.wjtestd.plist"
else unit="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user/wjtestd.service"; fi
ours() { grep -qsF "$tooldir/wjtest/" "$unit"; }
wj="$bindir/wjtest"

# ---- 3. wjtest ----------------------------------------------------------------------------------
step "Installing wjtest"
# A developer's editable install is replaced only by another checkout.
if [ -z "$editable" ] && [ ! -d "$source" ] &&
        grep -qs '"editable": *true' "$tooldir"/wjtest/lib/python*/site-packages/wjtest-*.dist-info/direct_url.json; then
    die "wjtest is installed from a checkout, in place. Installing from $source would replace it:
uninstall it first (uv tool uninstall wjtest), or install a checkout (--source DIR --editable)"
fi

was=""
running=""
service=""
qtapps=""
if [ -x "$wj" ]; then
    was="$("$wj" version 2>/dev/null | head -n 1 || true)"
    if "$wj" daemon status >/dev/null 2>&1; then
        running=1
        [ -n "$stop" ] || die "wjtestd is running (wjtest daemon status). Upgrading under it would mix old and new code.
Stop it (wjtest daemon stop: its tests and leases stop too) and run this again, or run this with --stop"
        # Run by the login service of this install (its file names this install's Python)?
        # Then that service starts it again; else it was started by hand, and is again.
        ours && service=1
        pgrep -u "$(id -u)" -f 'wjtest[.](desktop[.])?(tray|widget)' >/dev/null 2>&1 && qtapps=1
        "$wj" daemon stop || die "wjtestd didn't stop (above); nothing was changed"
    fi
fi
[ -n "$was" ] && say "installed now: $was"

set -- tool install --reinstall
[ "$qt" = pyside6 ] && set -- "$@" --with PySide6-Essentials
if [ -d "$source" ]; then
    say "from $source${editable:+ (in place)}"
    if [ -n "$editable" ]; then set -- "$@" -e "$source"; else set -- "$@" "$source"; fi
else
    say "from $source"
    set -- "$@" "wjtest @ $source"
fi
if ! "$uv" "$@"; then
    case "$source" in
        https://github.com/*)
            die "couldn't install from $source. If the repository isn't public (yet), clone it and run
tools/install.sh in the checkout" ;;
    esac
    die "uv couldn't install wjtest"
fi
say "installed: $("$wj" version 2>/dev/null | head -n 1)"

if [ -n "$running" ]; then
    step "Starting wjtestd again"
    # The daemon starts the tray again by itself, where there's a desktop and none runs.
    if [ -n "$service" ]; then "$wj" service install; else "$wj" daemon start; fi ||
        say "it didn't start: wjtest daemon start, and wjtest daemon run to see why"
    if [ -n "$qtapps" ]; then
        say "the tray or the widget keeps the old version until it's started again (quit it, or log in again)"
    fi
fi

# ---- 4. What's still missing ----------------------------------------------------------------------
checked=""
if [ -n "$doctor" ]; then
    step "Checking what wjtest needs (wjtest doctor)"
    if "$wj" doctor; then checked=ok; else checked=missing; fi
fi

# ---- 5. Starting at login (wjtest service install): asked, unless said or set up already -------------
started=""
if ours; then
    started=had                        # set up before (and restarted above, if it was running)
elif [ -z "$atlogin" ] && [ -z "$pi" ] && (exec </dev/tty) 2>/dev/null; then
    # Piped into sh, stdin is the script: the terminal answers.
    printf "\n${bold}Start wjtest at login, with its tray icon?${off} [Y/n] " >/dev/tty
    read -r answer </dev/tty || answer=n
    case "$answer" in [nN]*) atlogin=0 ;; *) atlogin=1 ;; esac
fi
if [ "$atlogin" = 1 ] && [ -z "$started" ]; then
    step "Starting wjtest at login (wjtest service install)"
    if "$wj" service install; then started=now; else started=failed; fi
fi

# ---- 6. The end: that it's installed, then what to know, then what to do --------------------------
version="$("$wj" version 2>/dev/null | head -n 1)"
printf "\n${green}✓ %s is installed${off} (%s)\n" "${version:-wjtest}" "$wj"

printf "\n${bold}Good to know${off}\n"
case ":$PATH:" in
    *":$bindir:"*) ;;
    *) say "- The wjtest command isn't on the PATH yet: run '$uv tool update-shell' and open a new"
       say "  terminal (until then: $wj)." ;;
esac
case "$checked" in
    ok) say "- wjtest doctor found everything wjtest uses here." ;;
    missing)
        say "- Some of what wjtest uses isn't here (the ✗ lines above). wjtest runs without it; what needs"
        if [ "$os" = Darwin ]; then
            say "  it doesn't, until it's there. Each line says what to do; doctor's last lines give the"
            say "  Homebrew command, or say why something can't run here. Then run 'wjtest doctor' again."
        else
            say "  it doesn't, until it's there. Each line says what to do (installing packages needs sudo)."
            say "  Then run 'wjtest doctor' again."
        fi ;;
    *) say "- Doctor wasn't run (--no-doctor): 'wjtest doctor' says what else wjtest needs here." ;;
esac
# The tray finds the system's Qt itself (wjtest tray runs /usr/bin/python3 when that has it).
if [ "$os" = Linux ] && [ "$qt" = none ] && ! /usr/bin/python3 -c 'import PyQt6.QtWidgets' 2>/dev/null &&
        ! /usr/bin/python3 -c 'import PySide6.QtWidgets' 2>/dev/null; then
    say "- The tray needs Qt: the distribution's python3-pyqt6, or run this again with --qt pyside6."
fi
case "$started" in
    had) say "- wjtest starts at login already (wjtest service uninstall: not any more)." ;;
    now)
        if [ "$os" = Darwin ]; then
            say "- wjtest starts at login, and runs now. Its tray icon is at the right end of the menu bar"
            say "  (if nobody is logged in at the screen: from the next login)."
        else
            say "- wjtest starts at login, and runs now. Its tray icon is in the desktop's panel, where"
            say "  there's a desktop and Qt (if nobody is logged in at the desktop: from the next login)."
        fi
        say "  'wjtest service uninstall' and 'wjtest tray uninstall' undo it." ;;
    failed) say "- Starting wjtest at login didn't work (above): 'wjtest service install' tries again." ;;
esac
say "- 'uv tool uninstall wjtest' removes it; wjtest's settings and data stay."

printf "\n${bold}Next${off}\n"
if [ -n "$pi" ]; then
    say "- A Raspberry Pi tests on its own desktop: 'wjtest physical enable', then 'wjtest service install'"
    say "  to start wjtest at boot (docs/physical-machines.md)."
elif [ -n "$wsl" ]; then
    say "- Inside WSL this computer can be a node for its Windows side: docs/windows-node.md."
elif [ "$started" = now ] || [ "$started" = had ]; then
    say "- 'wjtest ui' opens the web page (or the tray's menu)."
else
    say "- 'wjtest service install' starts wjtest at login; 'wjtest ui' opens the web page."
fi
exit 0
}

main "$@"
