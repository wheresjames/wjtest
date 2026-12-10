# xfwm4 with compositing (sourced by session.sh).
start_wm() {
  xfsettingsd --daemon --no-desktop 2>/dev/null || true
  xfwm4 --compositor=on --replace &
}
