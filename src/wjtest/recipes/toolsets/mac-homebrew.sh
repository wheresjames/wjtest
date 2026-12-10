# Homebrew, from its signed installer (pinned, checked), for the user wjtest's VMs log in as:
# /opt/homebrew is theirs, as Homebrew wants.
. ./mac-lib.sh
fetch Homebrew.pkg
defaults write /var/tmp/.homebrew_pkg_user HOMEBREW_PKG_USER "$WJTEST_USER"
installer -pkg Homebrew.pkg -target / >/dev/null
rm -f /var/tmp/.homebrew_pkg_user.plist
[ -x /opt/homebrew/bin/brew ] || { echo "wjtest: toolset $ID: Homebrew didn't install" >&2; exit 1; }
