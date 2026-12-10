#!/bin/sh
# wjtest's setup of a macOS machine: runs once as root over SSH after
# Setup Assistant's recipe made `tester` and let wjtest in (recipes/macos/bootstrap.sh), from
# the directory wjtest copied these files to. macOS images are flat: this is part of the base.
#
# Automatic login of tester, no screen lock, sleep, screen saver, software updates or Spotlight
# indexing; UTC; uv's Python for wjtest's agent and checks (macOS has none of its own: its
# python3 is a stub that offers the developer tools).
set -eux
PATH=/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin
export PATH
here=$(cd "$(dirname "$0")" && pwd)
. "$here/guest.env"
user=tester
home=/Users/$user

# ---- automatic login ------------------------------------------------------------------------
# /etc/kcpassword is the password XOR'd with loginwindow's key (computed by wjtest:
# hostos.kcpassword); sysadminctl -autologin wants a desktop session, which SSH isn't.
echo "$WJTEST_KCPASSWORD" | base64 -D > /etc/kcpassword
chmod 600 /etc/kcpassword
defaults write /Library/Preferences/com.apple.loginwindow autoLoginUser "$user"

# ---- nothing that interrupts a test -------------------------------------------------------------
pmset -a sleep 0 displaysleep 0 disksleep 0 powernap 0 || true
sudo -u "$user" defaults -currentHost write com.apple.screensaver idleTime -int 0
sudo -u "$user" defaults write com.apple.screensaver askForPassword -int 0 || true
sysadminctl -screenLock off -password "$WJTEST_PASSWORD" 2>/dev/null || true
# Software updates: neither checked nor downloaded (an image stays the version it was built as).
softwareupdate --schedule off 2>/dev/null || true
for k in AutomaticCheckEnabled AutomaticDownload AutomaticallyInstallMacOSUpdates ConfigDataInstall CriticalUpdateInstall; do
  defaults write /Library/Preferences/com.apple.SoftwareUpdate "$k" -bool false
done
mdutil -a -i off 2>/dev/null || true
systemsetup -settimezone GMT >/dev/null 2>&1 || ln -sf /usr/share/zoneinfo/UTC /etc/localtime   # GMT: systemsetup has no "UTC"
# No "reopen windows" after a restart, no crash reporter dialogs.
sudo -u "$user" defaults write com.apple.loginwindow TALLogoutSavesState -bool false
defaults write com.apple.CrashReporter DialogType none

# ---- Python (uv's standalone build) ----------------------------------------------------------
if [ ! -x "$home/.local/bin/uv" ]; then
  sudo -u "$user" sh -c 'curl -LsSf https://astral.sh/uv/install.sh | env UV_NO_MODIFY_PATH=1 sh'
fi
sudo -u "$user" "$home/.local/bin/uv" python install 3.12
py=$(sudo -u "$user" "$home/.local/bin/uv" python find 3.12)
mkdir -p /usr/local/bin           # not there on a fresh macOS
ln -sf "$py" /usr/local/bin/python3.12
ln -sf "$home/.local/bin/uv" /usr/local/bin/uv
/usr/local/bin/python3.12 -c 'import sys; print("python", sys.version.split()[0])'

# Terminal ran Setup Assistant's last step: closed, and not reopened at the next login.
pkill -x Terminal 2>/dev/null || true
rm -rf "$home/Library/Saved Application State/com.apple.Terminal.savedState"
rm -f "$home"/Library/Preferences/ByHost/com.apple.loginwindow.*.plist    # the apps to reopen at login
sudo -u "$user" defaults write com.apple.Terminal NSQuitAlwaysKeepsWindows -bool false

# Setup Assistant's login part ("MiniBuddy": Update Mac Automatically, and the like). It
# started at the build's first login and nobody finished it; left so, every VM of the image gets
# it at login. loginwindow starts it while MiniBuddyLaunch is in tester's ByHost loginwindow
# prefs (there at all: false counts too), and Setup Assistant puts it back if it's stopped
# unfinished (on a TERM, at shutdown). So: stopped with KILL (it can't put it back), the key
# deleted through cfprefsd (a file removed behind it comes back from its cache) before the
# automatic login after the logout that kill causes, and checked once that session is up.
if pgrep -x "Setup Assistant" >/dev/null; then
  pkill -9 -x "Setup Assistant" || true
fi
i=0
while [ $i -lt 10 ]; do
  sudo -u "$user" defaults -currentHost delete com.apple.loginwindow MiniBuddyLaunch 2>/dev/null || true
  sudo -u "$user" defaults delete com.apple.loginwindow MiniBuddyLaunch 2>/dev/null || true
  sleep 2; i=$((i + 1))
done
sudo -u "$user" defaults delete com.apple.loginwindow MiniBuddyLaunchCount 2>/dev/null || true
i=0
until pgrep -x Dock >/dev/null || [ $i -ge 30 ]; do sleep 2; i=$((i + 1)); done     # logged in again
sleep 5
if pgrep -x "Setup Assistant" >/dev/null; then
  echo "wjtest: Setup Assistant came back at login (its MiniBuddyLaunch pref)" >&2
  exit 1
fi

# Windows reopened at login (the build's Finder window of Utilities, Terminal): their saved
# state, in Daemon Containers on macOS 26 (Library/Saved Application State before).
clear_saved() {
  find "$home/Library/Daemon Containers" "$home/Library/Saved Application State" -maxdepth 5 \
    -type d -name "*.savedState" -prune -exec rm -rf {} + 2>/dev/null || true
}
clear_saved
pkill -9 -x Finder 2>/dev/null || true      # it saves its windows again when it quits
clear_saved

echo "wjtest: macOS setup done"
