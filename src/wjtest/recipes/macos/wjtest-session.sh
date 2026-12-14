#!/bin/sh
# wjtest's part of a macOS guest's desktop session (the LaunchAgent com.wjtest.session, in
# /Library/LaunchAgents: at every login of the test user, in that session): runs the projects'
# session hooks, /Library/Application Support/wjtest/session.d/*.sh (from their layers'
# [prepare.macos]), in order, each to its end: a hook starts what has to keep running in the
# background. The macOS counterpart of recipes/windows/wjtest-session.ps1.
hooks="/Library/Application Support/wjtest/session.d"
log="$HOME/Library/Logs/wjtest"
mkdir -p "$log"
sleep 3   # let the desktop settle
for hook in "$hooks"/*.sh; do
  [ -r "$hook" ] || continue
  echo "session hook: $(basename "$hook") ($(date))" >>"$log/session-hooks.log"
  sh "$hook" >>"$log/session-hooks.log" 2>&1 || echo "session hook $(basename "$hook") failed" >>"$log/session-hooks.log"
done
