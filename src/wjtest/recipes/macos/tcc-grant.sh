#!/bin/sh
# Privacy permissions (TCC) for a project's programs in a macOS test machine, from its
# [prepare.macos] tcc key: sh tcc-grant.sh SERVICE CLIENT [SERVICE CLIENT ...], as root, with
# System Integrity Protection off (the macos blueprint's base). SERVICE: kTCCService<Name>.
# CLIENT: a program's path (known to TCC by its real path) or an app's bundle id. Each grant
# goes in the system's TCC.db and the test user's: which one macOS asks depends on the service
# (Accessibility, ScreenCapture: the system's; Microphone, Camera, AudioCapture, AppleEvents:
# the user's), and a row where it isn't asked is never read. A test machine's settings; never
# a real Mac's. The SQL is recipes/setup/macos-tcc.sh's, for the agent's own permissions.
set -eu
PATH=/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin
user=${WJTEST_USER:-tester}
home=${WJTEST_HOME_DIR:-/Users/$user}
csrutil status | grep -q disabled || { echo "System Integrity Protection is on: no permissions granted" >&2; exit 1; }
system_db="/Library/Application Support/com.apple.TCC/TCC.db"
# The user's database: in their home before macOS 27; from 27 on, in a data container of the
# user's (/private/var/containers/Data/ProtectedSystem/<uuid>/Data/Library/...), as tccd's log
# says ("using database: ...").
user_dbs=$(find /private/var/containers/Data/ProtectedSystem -maxdepth 6 -path "*/Data/Library/Application Support/com.apple.TCC/TCC.db" \
             -user "$user" 2>/dev/null || true)
home_db="$home/Library/Application Support/com.apple.TCC/TCC.db"
# Before 27, tccd makes the one in the home the first time a program asks for one of its
# services, and on a fresh machine none has: made here, with the system database's schema.
if [ -z "$user_dbs" ] && [ ! -f "$home_db" ]; then
  sudo -u "$user" mkdir -p "$(dirname "$home_db")"
  chmod 700 "$(dirname "$home_db")"
  { sqlite3 "$system_db" .schema
    sqlite3 "$system_db" "SELECT 'INSERT INTO admin VALUES(' || quote(key) || ',' || quote(value) || ');' FROM admin;"
  } | sqlite3 "$home_db"
  chown "$user" "$home_db"
  chmod 644 "$home_db"
fi
[ -f "$home_db" ] && user_dbs="$user_dbs
$home_db"
now=$(date +%s)
while [ $# -ge 2 ]; do
  service=$1 client=$2
  shift 2
  case $client in
    /*) type=1; [ -e "$client" ] && client=$(realpath "$client") ||
          echo "wjtest: tcc: $client isn't there (yet): granted to that path" >&2 ;;
    *)  type=0 ;;
  esac
  q=$(printf %s "$client" | sed "s/'/''/g")
  printf '%s\n%s\n' "$system_db" "$user_dbs" | while IFS= read -r db; do
    [ -n "$db" ] && [ -f "$db" ] || continue
    sqlite3 "$db" "INSERT OR REPLACE INTO access (service, client, client_type, auth_value, auth_reason,
      auth_version, indirect_object_identifier, flags, last_modified)
      VALUES ('$service', '$q', $type, 2, 4, 1, 'UNUSED', 0, $now);"
  done
  echo "wjtest: tcc: $service granted to $client"
  # macOS 15 and later ask again, now and then, before a program captures the screen without
  # its window picker: an approval far ahead, in the user's replayd settings.
  if [ "$service" = kTCCServiceScreenCapture ] && [ $type = 1 ]; then
    approvals="$home/Library/Group Containers/group.com.apple.replayd/ScreenCaptureApprovals.plist"
    sudo -u "$user" mkdir -p "$(dirname "$approvals")"
    sudo -u "$user" defaults write "$approvals" "$client" -date "3024-01-01 00:00:00 +0000"
  fi
done
killall -9 tccd 2>/dev/null || true     # they read the databases again (launchd starts them on demand;
                                        # they don't stop for a plain TERM)
