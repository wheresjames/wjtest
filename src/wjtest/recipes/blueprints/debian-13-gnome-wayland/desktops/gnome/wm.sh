# GNOME Shell, headless on a virtual 1920x1080 monitor (sourced by session.sh). The
# checks see and drive it through wjtest's shell extension; X11 apps run on Xwayland.
start_wm() {
  export WJTEST_NO_PLACE=1 WJTEST_NO_TRAY=1
  # On GNOME Wayland, Mutter draws title bars only for X11 apps (native ones draw their
  # own): for the projects' session hooks, the environment that makes GTK 3 and Qt use X11.
  export WJTEST_TEST_ENV="GDK_BACKEND=x11 QT_QPA_PLATFORM=xcb"
  _ext=$HOME/.local/share/gnome-shell/extensions
  mkdir -p "$_ext"
  cp -r /wjtest/gnome/wjtest-shell@wheresjames.com "$_ext/"
  # Enable every extension installed for this user: wjtest's, and any the project's build
  # step put there.
  _uuids=
  for _e in "$_ext"/*/metadata.json; do
    _u=$(basename "$(dirname "$_e")")
    _uuids="${_uuids:+$_uuids, }'$_u'"
  done
  gsettings set org.gnome.shell disable-user-extensions false
  gsettings set org.gnome.shell enabled-extensions "[$_uuids]"
  gsettings set org.gnome.shell welcome-dialog-last-shown-version '999'
  # An empty bus where the shell expects the system bus: its system services (accounts,
  # power, network) are then just absent, as they would be on a minimal machine.
  dbus-daemon --session --fork --nopidfile --address="unix:path=$XDG_RUNTIME_DIR/system_bus_socket" 2>/dev/null
  export DBUS_SYSTEM_BUS_ADDRESS="unix:path=$XDG_RUNTIME_DIR/system_bus_socket"
  # GTK 4 (Mutter's X11 title bars) draws blank with its GL renderer on software GL here.
  export GSK_RENDERER=cairo
  env -u DISPLAY gnome-shell --headless --virtual-monitor 1920x1080 --wayland &
  # Ready once wjtest's extension answers on the bus.
  for _ in $(seq 300); do
    _env=$(gdbus call --session --dest org.wjtest.Shell --object-path /org/wjtest/Shell \
             --method org.wjtest.Shell.Env 2>/dev/null) && break
    sleep 0.1
  done
  [ -n "${_env:-}" ] || { echo "session: gnome-shell did not start (or wjtest's extension did not load)" >&2; return 1; }
  export WAYLAND_DISPLAY=wayland-0 QT_QPA_PLATFORM=wayland XDG_SESSION_TYPE=wayland
  # Xwayland starts on demand; its display and auth file come from the shell.
  _d=$(echo "$_env" | sed -n 's/.*"DISPLAY":"\([^"]*\)".*/\1/p')
  _a=$(echo "$_env" | sed -n 's/.*"XAUTHORITY":"\([^"]*\)".*/\1/p')
  [ -n "$_d" ] && export DISPLAY="$_d"
  [ -n "$_a" ] && export XAUTHORITY="$_a"
  dbus-update-activation-environment WAYLAND_DISPLAY DISPLAY XAUTHORITY XDG_SESSION_TYPE 2>/dev/null || true
  # GNOME's settings for X11 apps (and Mutter's GTK 4 title bars), as in a real session.
  /usr/libexec/gsd-xsettings &
  echo "session: gnome-shell on $WAYLAND_DISPLAY, Xwayland on ${DISPLAY:-?}" >&2
}
