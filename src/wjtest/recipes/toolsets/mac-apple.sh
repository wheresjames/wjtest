# Apple's Command Line Tools (Clang, make, git, the macOS SDK), by macOS's own updater with nobody
# clicking. There's no exact download of them without an Apple account: it's the newest for this
# macOS, so what was installed is kept in /opt/wjtest-apple.txt for the layer's record.
. ./mac-lib.sh
# newest: of the updater's labels, the one with the highest version at its end (Apple writes both
# "Xcode-16.4" and "Xcode 26.5-26.5").
newest() { sed 's/.*[^0-9.]\([0-9][0-9.]*\)$/\1 &/' | sort -V | tail -n 1 | cut -d' ' -f2-; }

tools=/Library/Developer/CommandLineTools
if [ ! -x "$tools/usr/bin/clang" ]; then
  # The updater lists them only while this file is there.
  ask=/tmp/.com.apple.dt.CommandLineTools.installondemand.in-progress
  touch "$ask"
  trap 'rm -f "$ask"' EXIT
  label=""
  for try in 1 2 3; do
    label=$(softwareupdate --list 2>/dev/null | sed -n 's/^ *\* Label: *\(Command Line Tools.*\)$/\1/p' | newest)
    [ -z "$label" ] || break
    sleep 20
  done
  [ -n "$label" ] || { echo "wjtest: toolset $ID: macOS's updater doesn't offer the Command Line Tools" >&2; exit 1; }
  echo "wjtest: toolset $ID: installing $label (3 to 15 minutes, with little shown meanwhile)" >&2
  softwareupdate --install "$label" --agree-to-license >/tmp/wjtest-apple.log 2>&1 || { cat /tmp/wjtest-apple.log >&2; exit 1; }
  rm -f /tmp/wjtest-apple.log
  # It can end well without having installed anything.
  [ -x "$tools/usr/bin/clang" ] || { echo "wjtest: toolset $ID: $label didn't install" >&2; exit 1; }
fi
xcode-select --switch "$tools"
mkdir -p /opt
{
  pkgutil --pkg-info=com.apple.pkg.CLTools_Executables | sed -n 's/^version: /command-line-tools /p'
  "$tools/usr/bin/clang" --version | sed -n '1s/^Apple clang version \([0-9.]*\).*/apple-clang \1/p'
  echo "macos-sdk $(xcrun --sdk macosx --show-sdk-version)"
} > /opt/wjtest-apple.txt
