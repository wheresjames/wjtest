# kwin_wayland nested in the Xvfb display (its X11 backend), with Xwayland (sourced by
# session.sh). Clients then talk Wayland to KWin; the checks take screenshots and send
# input through Xvfb, which shows KWin's output 1:1.
start_wm() {
  export WJTEST_SCREEN_DISPLAY=$DISPLAY WJTEST_NO_PLACE=1 WJTEST_NO_TRAY=1
  _child=$XDG_RUNTIME_DIR/kwin-child.sh
  # KWin starts this once Wayland and Xwayland are up, with their environment.
  printf '#!/bin/sh\nenv >"%s/kwin.env.tmp" && mv "%s/kwin.env.tmp" "%s/kwin.env"\nexec sleep infinity\n' \
    "$XDG_RUNTIME_DIR" "$XDG_RUNTIME_DIR" "$XDG_RUNTIME_DIR" >"$_child"
  chmod +x "$_child"
  kwin_wayland --x11-display "$DISPLAY" --width 1920 --height 1080 --xwayland --no-lockscreen \
    --socket wayland-wjtest "$_child" &
  for _ in $(seq 150); do [ -f "$XDG_RUNTIME_DIR/kwin.env" ] && break; sleep 0.1; done
  [ -f "$XDG_RUNTIME_DIR/kwin.env" ] || { echo "session: kwin_wayland did not start" >&2; return 1; }
  WAYLAND_DISPLAY=$(sed -n 's/^WAYLAND_DISPLAY=//p' "$XDG_RUNTIME_DIR/kwin.env")
  DISPLAY=$(sed -n 's/^DISPLAY=//p' "$XDG_RUNTIME_DIR/kwin.env")
  export WAYLAND_DISPLAY DISPLAY QT_QPA_PLATFORM=wayland GDK_BACKEND=wayland XDG_SESSION_TYPE=wayland
  dbus-update-activation-environment WAYLAND_DISPLAY DISPLAY QT_QPA_PLATFORM XDG_SESSION_TYPE 2>/dev/null || true
  echo "session: kwin_wayland on $WAYLAND_DISPLAY, Xwayland on $DISPLAY, shown on $WJTEST_SCREEN_DISPLAY" >&2
}
