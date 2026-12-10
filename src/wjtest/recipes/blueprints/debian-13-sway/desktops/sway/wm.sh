# sway nested in the Xvfb display (wlroots' X11 backend), with Xwayland (sourced by
# session.sh). Clients talk Wayland to sway; screenshots come from grim, input from wlroots'
# virtual pointer (agent/drivers/labwc.py). Windows float, as on most desktops: tiling would
# size every window itself.
start_wm() {
  export WJTEST_SCREEN_DISPLAY=$DISPLAY WJTEST_NO_PLACE=1 WJTEST_NO_TRAY=1
  mkdir -p "$HOME/.config/sway"
  cat >"$HOME/.config/sway/config" <<CONF
output * mode 1920x1080 bg #2e3440 solid_color
for_window [all] floating enable
focus_follows_mouse no
xwayland enable
exec sh -c 'env >"$XDG_RUNTIME_DIR/sway.env.tmp" && mv "$XDG_RUNTIME_DIR/sway.env.tmp" "$XDG_RUNTIME_DIR/sway.env"'
CONF
  rm -f "$XDG_RUNTIME_DIR/sway.env"
  WLR_BACKENDS=x11 WLR_X11_OUTPUTS=1 WLR_RENDERER=pixman WLR_LIBINPUT_NO_DEVICES=1 \
    sway --unsupported-gpu >"$WJTEST_LOGS/sway.log" 2>&1 &
  for _ in $(seq 150); do [ -f "$XDG_RUNTIME_DIR/sway.env" ] && break; sleep 0.1; done
  [ -f "$XDG_RUNTIME_DIR/sway.env" ] || { echo "session: sway did not start (its log: sway.log)" >&2; return 1; }
  WAYLAND_DISPLAY=$(sed -n 's/^WAYLAND_DISPLAY=//p' "$XDG_RUNTIME_DIR/sway.env")
  SWAYSOCK=$(sed -n 's/^SWAYSOCK=//p' "$XDG_RUNTIME_DIR/sway.env")
  export WAYLAND_DISPLAY SWAYSOCK QT_QPA_PLATFORM=wayland GDK_BACKEND=wayland XDG_SESSION_TYPE=wayland
  # Xwayland starts with the first X11 client; X11 apps find it on sway's own display.
  _xd=$(sed -n 's/^DISPLAY=//p' "$XDG_RUNTIME_DIR/sway.env")
  [ -n "$_xd" ] && export DISPLAY="$_xd"
  dbus-update-activation-environment WAYLAND_DISPLAY DISPLAY QT_QPA_PLATFORM XDG_SESSION_TYPE 2>/dev/null || true
  echo "session: sway on $WAYLAND_DISPLAY, Xwayland on ${DISPLAY:-?}, shown on $WJTEST_SCREEN_DISPLAY" >&2
}
