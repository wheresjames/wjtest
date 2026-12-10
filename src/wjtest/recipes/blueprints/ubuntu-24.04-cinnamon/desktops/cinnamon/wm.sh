# Muffin, Cinnamon's window manager, on its own (sourced by session.sh): the frames, focus
# and placement Cinnamon's windows get, without the panel and applets.
start_wm() {
  muffin --replace &
}
