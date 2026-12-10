# wjtest's Python (install.sh's /wjtest/python), never one a layer above put first on PATH, nor
# its PYTHON* variables.
command -v wjtest_python >/dev/null 2>&1 || wjtest_python() {
  env -u PYTHONPATH -u PYTHONHOME -u PYTHONSTARTUP -u PYTHONUSERBASE /wjtest/python "$@"
}
# The container desktop's look (sourced by the session after its window manager is up):
# WJTEST_THEME light | dark and WJTEST_BACKGROUND #rrggbb, the target's settings (wjtest's Docker page,
# [containers.theme] and [containers.background] in config.toml). Its images have a window
# manager only: the background is the screen behind the windows; dark is GTK's and
# libadwaita's (exported for what the session starts after this).
#
#   wjtest_appearance [default background]
wjtest_appearance() {
  _bg=${WJTEST_BACKGROUND:-${1:-}}
  case ${WJTEST_THEME:-} in
    dark) export GTK_THEME=Adwaita:dark ADW_DEBUG_COLOR_SCHEME=prefer-dark
          gsettings set org.gnome.desktop.interface color-scheme prefer-dark 2>/dev/null || true ;;
    light) export GTK_THEME=Adwaita ADW_DEBUG_COLOR_SCHEME=prefer-light
           gsettings set org.gnome.desktop.interface color-scheme default 2>/dev/null || true ;;
  esac
  [ -n "$_bg" ] || return 0
  case ${WJTEST_DRIVER:-x11} in
    gnome)
      gsettings set org.gnome.desktop.background picture-options none 2>/dev/null
      gsettings set org.gnome.desktop.background color-shading-type solid 2>/dev/null
      gsettings set org.gnome.desktop.background primary-color "$_bg" 2>/dev/null ;;
    labwc)
      # sway (wlroots): its own background, behind the windows it shows on the screen.
      [ -n "${SWAYSOCK:-}" ] && swaymsg output '*' bg "$_bg" solid_color >/dev/null 2>&1 ;;
    kwin)
      # kwin_wayland on its own draws no wallpaper (black): nothing to colour.
      : ;;
    *)
      # A pixmap of the colour, which compositing window managers draw (rootbg.py); xsetroot's
      # plain colour where that can't run.
      wjtest_python /wjtest/rootbg.py "$_bg" "${WJTEST_SCREEN_DISPLAY:-:99}" 2>/dev/null ||
        xsetroot -display "${WJTEST_SCREEN_DISPLAY:-:99}" -solid "$_bg" 2>/dev/null || true ;;
  esac
}
