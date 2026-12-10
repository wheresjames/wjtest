#!/bin/sh
# Privacy permissions for wjtest's agent in a macOS machine: Screen
# Recording (screenshots), Accessibility (windows: move, resize, focus) and posting/listening to
# input events, for wjtest's Python. Runs as root over SSH once System Integrity Protection is
# off (the macos blueprint's install/recovery.toml): the system's TCC.db is SIP's. A test machine's settings;
# never a real Mac's. Programs outside an app bundle are known to TCC by their real path.
set -eu
PATH=/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin
csrutil status | grep -q disabled || { echo "System Integrity Protection is on: no permissions granted" >&2; exit 1; }
db="/Library/Application Support/com.apple.TCC/TCC.db"
# The agent's Python, screencapture, and SSH's: on macOS 15 a command run over SSH answers to
# sshd-session (before 15, sshd-keygen-wrapper).
clients="$(realpath /usr/local/bin/python3.12) /usr/sbin/screencapture /usr/libexec/sshd-session /usr/libexec/sshd-keygen-wrapper"
now=$(date +%s)
for client in $clients; do
  for service in kTCCServiceScreenCapture kTCCServiceAccessibility kTCCServicePostEvent kTCCServiceListenEvent; do
    sqlite3 "$db" "INSERT OR REPLACE INTO access (service, client, client_type, auth_value, auth_reason,
      auth_version, indirect_object_identifier, flags, last_modified)
      VALUES ('$service', '$client', 1, 2, 4, 1, 'UNUSED', 0, $now);"
  done
done
sqlite3 "$db" "SELECT service, client, auth_value FROM access WHERE client_type = 1 ORDER BY client, service;"
# macOS 15 asks again, now and then, before a program may capture the screen without its window
# picker ("... is requesting to bypass the system private window picker"): approvals with a date
# far ahead, per program, in tester's replayd settings.
approvals="/Users/tester/Library/Group Containers/group.com.apple.replayd/ScreenCaptureApprovals.plist"
sudo -u tester mkdir -p "$(dirname "$approvals")"
for client in $clients; do
  sudo -u tester defaults write "$approvals" "$client" -date "3024-01-01 00:00:00 +0000"
done
sudo -u tester defaults read "$approvals"
killall tccd 2>/dev/null || true        # it reads the database again
echo "wjtest: privacy permissions granted"
