#!/bin/sh
# One container of a test run (wjtest test): build the project from its read-only source, start a
# desktop session on Xvfb (display, audio sink, window manager, tray), run the project's
# session hooks (/etc/wjtest/session.d/*.sh, from its image: what its tests need running),
# start the app, run the checks, and leave the report in /out. What to build, start and pass
# to the checks comes from the project's [deploy.container] and [check.container].
#
# Mounts:  /src (repository, read-only)   /build (persistent build tree)
#          /out (results)   /checks (the project's checks, with wjtest's agent)
#          /fixtures (the project's fixtures, when it has them)
# Env:     WJTEST_TARGET, WJTEST_PROJECT, WJTEST_WATCH=1 (keep running for a VNC viewer), WJTEST_ONLY (check
#          ids), WJTEST_REPEAT (run the checks that many times), WJTEST_JOBS, WJTEST_FILES (the project's files to copy in: "<from>\t<to>" lines, from
#          /src; to "~/..." is the home), WJTEST_BUILD (build command, run in /src), WJTEST_APP (the
#          app, started in the session), WJTEST_CHECK_ARGS (the checks' arguments, shell-expanded),
#          WJTEST_NET_WAIT (a file to wait for: wjtest watching the network), plus [check.container] env
# wjtest's Python (install.sh's /wjtest/python), never one a layer above put first on PATH, nor
# its PYTHON* variables.
wjtest_python() {
  env -u PYTHONPATH -u PYTHONHOME -u PYTHONSTARTUP -u PYTHONUSERBASE /wjtest/python "$@"
}

set -eu

if [ "${WJTEST_DRIVER:-}" = none ]; then
  echo "session: $WJTEST_TARGET has no desktop: its checks need one (wjtest run and wjtest term work on it)" >&2
  exit 3
fi

if [ "${1:-}" != "--inner" ]; then
  # Runs as the host user (no passwd entry): make a home and a runtime dir.
  export HOME=/tmp/home XDG_RUNTIME_DIR=/tmp/run XDG_CONFIG_HOME=/tmp/home/.config
  mkdir -p "$HOME" "$XDG_CONFIG_HOME" "$XDG_RUNTIME_DIR"
  if ! getent passwd "$(id -u)" >/dev/null; then
    echo "tester:x:$(id -u):$(id -g):wjtest:$HOME:/bin/sh" >>/etc/passwd
    getent group "$(id -g)" >/dev/null || echo "tester:x:$(id -g):" >>/etc/group
  fi
  chmod 700 "$XDG_RUNTIME_DIR"
  export WJTEST_LOGS=/out/logs
  mkdir -p "$WJTEST_LOGS" "$HOME/.cache/wjtest"

  # wjtest watching the network from outside (its capture shares this network): from the start.
  if [ -n "${WJTEST_NET_WAIT:-}" ]; then
    for _ in $(seq 150); do [ -e "$WJTEST_NET_WAIT" ] && break; sleep 0.1; done
    [ -e "$WJTEST_NET_WAIT" ] || echo "session: $WJTEST_TARGET: the network isn't watched (no capture)" >&2
  fi

  # ---- 0. the project's files ([deploy] files, [deploy.container] files) --------------------
  if [ -n "${WJTEST_FILES:-}" ]; then
    printf '%s\n' "$WJTEST_FILES" | while IFS='	' read -r from to; do
      [ -n "$from" ] || continue
      case "$to" in '~/'*) to="$HOME/${to#??}" ;; esac
      if ! { mkdir -p "$(dirname "$to")" && cp "/src/$from" "$to"; }; then
        echo "session: $WJTEST_TARGET: could not copy $from to $to" >&2
        exit 3
      fi
    done || exit 3
  fi

  # ---- 1. build and install the project ([deploy.container] command) -------------------------------
  # In /src (read-only): the build tree goes in /build, installs under $HOME/.local.
  if [ -n "${WJTEST_BUILD:-}" ]; then
    echo "session: $WJTEST_TARGET: building ${WJTEST_PROJECT:-the project}" >&2
    export CCACHE_DIR=/build/ccache
    t0=$(date +%s)
    if ! (cd /src && sh -c "$WJTEST_BUILD") >"$WJTEST_LOGS/build.log" 2>&1; then
      tail -30 "$WJTEST_LOGS/build.log" >&2
      echo "session: $WJTEST_TARGET: build failed (logs/build.log)" >&2
      exit 3
    fi
    echo "session: $WJTEST_TARGET: built in $(( $(date +%s) - t0 )) s" >&2
  fi
  exec dbus-run-session -- sh "$0" --inner
fi

. /wjtest/audio.sh
. /wjtest/wm.sh   # the target's start_wm

export DISPLAY=:99 QT_QPA_PLATFORM=xcb LIBGL_ALWAYS_SOFTWARE=1 NO_AT_BRIDGE=1

# ---- 2. display, audio --------------------------------------------------------------
Xvfb :99 -screen 0 1920x1080x24 +extension GLX +extension RANDR -nolisten tcp >"$WJTEST_LOGS/xvfb.log" 2>&1 &
for _ in $(seq 100); do xdpyinfo >/dev/null 2>&1 && break; sleep 0.1; done
# D-Bus-activated services (kglobalaccel, the a11y bus) need the display too.
dbus-update-activation-environment DISPLAY XDG_CURRENT_DESKTOP XDG_SESSION_TYPE 2>/dev/null || true
start_audio

# ---- 3. window manager --------------------------------------------------------------
start_wm >"$WJTEST_LOGS/wm.log" 2>&1
for _ in $(seq 100); do xprop -root _NET_SUPPORTING_WM_CHECK 2>/dev/null | grep -q 'window id' && break; sleep 0.1; done
xprop -root _NET_SUPPORTING_WM_CHECK | grep -q 'window id' || echo "session: $WJTEST_TARGET: no EWMH window manager" >&2
# The target's theme and background (appearance.sh): before the hooks and the app start.
. /wjtest/appearance.sh && wjtest_appearance
# A tray, so apps that live in one find it (some open a window without one): XEmbed on
# X11, a StatusNotifierWatcher stand-in on Wayland.
if [ "${WJTEST_NO_TRAY:-0}" = 1 ]; then
  wjtest_python /wjtest/sni-watcher.py >"$WJTEST_LOGS/tray.log" 2>&1 &
else
  stalonetray --geometry 4x1-0+0 --icon-size 22 >"$WJTEST_LOGS/tray.log" 2>&1 &
fi

# ---- 4. the project's session hooks ------------------------------------------------
# In order, each to its end: a hook starts what has to keep running in the background
# (WJTEST_CONTAINER tells it it's in a container's session).
export WJTEST_CONTAINER=1
for hook in /etc/wjtest/session.d/*.sh; do
  [ -r "$hook" ] || continue
  sh "$hook" >>"$WJTEST_LOGS/session-hooks.log" 2>&1 || echo "session: $WJTEST_TARGET: $hook failed (logs/session-hooks.log)" >&2
done
[ "${WJTEST_NO_PLACE:-0}" = 1 ] && sleep 1   # the compositor places Wayland windows in its own time

# ---- 5. the app ([check.container] app) -------------------------------------------------------
# With the session's environment, in a process group of its own (as app.py starts it: stop()
# ends the group); its pid where the checks' agent (app.py) looks, so they can stop and start it.
export WJTEST_APP_LOG="$WJTEST_LOGS/app.log"
if [ -n "${WJTEST_APP:-}" ]; then
  if command -v setsid >/dev/null 2>&1; then
    setsid sh -c "$WJTEST_APP" >>"$WJTEST_APP_LOG" 2>&1 </dev/null &
  else
    sh -c "$WJTEST_APP" >>"$WJTEST_APP_LOG" 2>&1 </dev/null &
  fi
  echo $! >"$HOME/.cache/wjtest/app.pid"
fi

# ---- 6. VNC -------------------------------------------------------------------------
# With $WJTEST_VNC_PASSWORD (wjtest gives one): other users of the computer can't watch or drive it.
if [ "${WJTEST_WATCH:-0}" = 1 ]; then
  pw="${XDG_RUNTIME_DIR:-/tmp}/vncpass"
  if command -v x11vnc >/dev/null; then
    auth=-nopw
    if [ -n "${WJTEST_VNC_PASSWORD:-}" ] && x11vnc -storepasswd "$WJTEST_VNC_PASSWORD" "$pw" >/dev/null 2>&1; then
      auth="-rfbauth $pw"
    fi
    x11vnc -display "${WJTEST_SCREEN_DISPLAY:-:99}" -forever -shared $auth -rfbport 5900 -quiet >"$WJTEST_LOGS/x11vnc.log" 2>&1 &
  else      # TigerVNC's server for an existing display (openSUSE Leap 16 has no x11vnc)
    auth="-SecurityTypes None"
    if [ -n "${WJTEST_VNC_PASSWORD:-}" ] && command -v vncpasswd >/dev/null &&
        printf '%s\n' "$WJTEST_VNC_PASSWORD" | vncpasswd -f >"$pw" 2>/dev/null; then
      auth="-SecurityTypes VncAuth -PasswordFile $pw"
    fi
    x0vncserver -display "${WJTEST_SCREEN_DISPLAY:-:99}" -rfbport 5900 $auth -AlwaysShared=1 \
      >"$WJTEST_LOGS/x11vnc.log" 2>&1 &
  fi
  sleep "${WJTEST_WATCH_DELAY:-3}"  # time for the viewer to connect before the checks start
fi

# ---- 7. checks ----------------------------------------------------------------------
rc=0
# [check.container] args, expanded by the shell as a guest's [check.linux] args are over SSH.
eval "set -- ${WJTEST_CHECK_ARGS:-}"
repeat=${WJTEST_REPEAT:-1}
if [ "$repeat" -gt 1 ] 2>/dev/null; then
  # --repeat: each run into its own folder; wjtest makes one results.json of them (run/repeat.py).
  i=1
  while [ "$i" -le "$repeat" ]; do
    echo "session: $WJTEST_TARGET: checks, run $i of $repeat" >&2
    mkdir -p "/out/repeat-$i"
    # A run that ended with a check quitting the app: running again for the next, as for the first.
    if [ "$i" -gt 1 ] && [ -n "${WJTEST_APP:-}" ]; then
      wjtest_python /checks/app.py ensure >&2 || echo "session: $WJTEST_TARGET: the app did not start" >&2
    fi
    wjtest_python /checks/run.py --target "$WJTEST_TARGET" --out "/out/repeat-$i" "$@" \
      ${WJTEST_ONLY:+--only "$WJTEST_ONLY"} || rc=$?
    i=$((i + 1))
  done
else
  wjtest_python /checks/run.py --target "$WJTEST_TARGET" --out /out "$@" ${WJTEST_ONLY:+--only "$WJTEST_ONLY"} || rc=$?
fi
glxinfo -B >"$WJTEST_LOGS/glxinfo.txt" 2>&1 || true
[ -f "$XDG_RUNTIME_DIR/kwin.env" ] && cp "$XDG_RUNTIME_DIR/kwin.env" "$WJTEST_LOGS/kwin.env"

if [ "${WJTEST_WATCH:-0}" = 1 ]; then
  echo "session: $WJTEST_TARGET: checks done (exit $rc); still running for the viewer, Ctrl+C to stop" >&2
  while :; do sleep 3600; done
fi
exit $rc
