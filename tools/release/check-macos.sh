#!/bin/sh
# A release's files on a fresh Mac (wjtest.toml's release-check-macos; tools/release-check puts
# them in release/, with the tap's formula as release/wjtest.rb): the checksums, install.sh from
# the source package, then Homebrew: the formula installed from the source package, its test,
# audit and style, the agents it writes, the tray's Qt, and uninstalling.
# Homebrew is installed first when the machine hasn't got it (its official script; needs sudo):
# it brings the Command Line Tools, which install.sh needs too.
set -eu
root=$(cd "$(dirname "$0")/../.." && pwd)
rel="$root/release"
cd "$rel"
sdist=$(ls wjtest-*.tar.gz)
v=${sdist#wjtest-}; v=${v%.tar.gz}
ok() { printf '  ✓ %s\n' "$*"; }
step() { printf '\n== %s\n' "$*"; }
fail() { printf 'release-check-macos: %s\n' "$*" >&2; exit 1; }

step "checksums (SHA256SUMS)"
while read -r sum name; do
    [ -f "$name" ] || continue                      # the Windows setup program isn't copied here
    [ "$(shasum -a 256 "$name" | cut -d' ' -f1)" = "$sum" ] || fail "$name isn't the file SHA256SUMS names"
    ok "$name"
done < SHA256SUMS

step "Homebrew"
if [ ! -x /opt/homebrew/bin/brew ]; then
    sudo -n true 2>/dev/null || fail "installing Homebrew needs sudo without a password"
    curl -fsSL -o /tmp/brew-install.sh https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh
    NONINTERACTIVE=1 /bin/bash /tmp/brew-install.sh >/tmp/brew-install.log 2>&1 || { tail -20 /tmp/brew-install.log; fail "Homebrew didn't install"; }
fi
eval "$(/opt/homebrew/bin/brew shellenv)"
export HOMEBREW_NO_ANALYTICS=1 HOMEBREW_NO_AUTO_UPDATE=1 HOMEBREW_NO_ENV_HINTS=1
ok "$(brew --version | head -1)"

step "install.sh from the source package"
sh "$root/tools/install.sh" --source "file://$rel/$sdist" --no-service --no-doctor
got=$("$HOME/.local/bin/wjtest" --version)
[ "$got" = "wjtest $v" ] || fail "install.sh's wjtest says '$got', not 'wjtest $v'"
ok "$got"
"$HOME/.local/bin/uv" tool uninstall wjtest >/dev/null       # Homebrew's next (install.sh refuses beside it)
ok "uninstalled again (uv tool uninstall wjtest)"

[ -f wjtest.rb ] || { printf '\nno release/wjtest.rb (the tap\x27s formula): Homebrew not checked\n'; exit 0; }

step "the tap's formula"
brew tap-new --no-git wheresjames/tap >/dev/null 2>&1 || true
tap=$(brew --repo wheresjames/tap)
sum=$(shasum -a 256 "$sdist" | cut -d' ' -f1)
# The formula as the tap has it, pointed at this source package: its first url and sha256 lines
# (the formula's own, before the resources').
awk -v url="  url \"file://$rel/$sdist\"" -v sha="  sha256 \"$sum\"" '
    !u && /^  url "/ { print url; u = 1; next }
    !s && /^  sha256 "/ { print sha; s = 1; next }
    { print }' wjtest.rb > "$tap/Formula/wjtest.rb"
ok "the tap's formula, pointed at $sdist"

step "brew install --build-from-source"
brew install --build-from-source wheresjames/tap/wjtest
step "brew test, style, audit"
brew test wheresjames/tap/wjtest
brew style wheresjames/tap/wjtest
brew trust --formula wheresjames/tap/wjtest >/dev/null 2>&1 || true
brew audit --strict --new wheresjames/tap/wjtest
ok "test, style and audit pass"

step "the installed wjtest"
wj=/opt/homebrew/bin/wjtest
got=$("$wj" --version)
[ "$got" = "wjtest $v" ] || fail "Homebrew's wjtest says '$got', not 'wjtest $v'"
ok "$got"
"$wj" doctor > /tmp/doctor.txt 2>&1 || true      # it names what this Mac lacks: not a failure here
head -3 /tmp/doctor.txt
grep -q "installed with Homebrew" /tmp/doctor.txt || fail "doctor doesn't see the Homebrew install"
ok "doctor: installed with Homebrew"
"$wj" service install
plutil -extract ProgramArguments.0 raw "$HOME/Library/LaunchAgents/com.wjtest.wjtestd.plist" | grep -q '/opt/wjtest/' \
    || fail "the daemon's agent doesn't name the opt path"
"$wj" daemon status
ok "service install: the agent names /opt/homebrew/opt/wjtest, wjtestd answers"
"$wj" tray install --qt
/opt/homebrew/opt/wjtest/libexec/bin/python -c 'import PySide6.QtWidgets' || fail "no PySide6 after tray install --qt"
[ -f /opt/homebrew/var/wjtest/tray-qt ] || fail "no var/wjtest/tray-qt marker"
ok "tray install --qt: PySide6 in wjtest's environment, the marker written"

step "uninstalling"
"$wj" service uninstall
"$wj" tray uninstall
brew uninstall wheresjames/tap/wjtest
[ ! -e /opt/homebrew/bin/wjtest ] || fail "wjtest is still on PATH after brew uninstall"
ok "removed"

printf '\nrelease-check-macos: wjtest %s passed\n' "$v"
