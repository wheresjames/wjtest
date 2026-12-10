# i3 with a minimal config (sourced by session.sh): its defaults, no bar (wjtest's tray is
# its own), and no first-run wizard (that comes only without a config).
start_wm() {
  mkdir -p "$HOME/.config/i3"
  cat >"$HOME/.config/i3/config" <<'CONF'
# wjtest's i3: tiling as i3 does it, dialogs floating, no bar.
font pango:DejaVu Sans 10
floating_modifier Mod1
for_window [window_type="dialog"] floating enable
for_window [window_role="pop-up"] floating enable
focus_follows_mouse no
CONF
  i3 &
}
