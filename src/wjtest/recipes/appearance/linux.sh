#!/bin/sh
# The machine's appearance (its definition's theme and background), in a Linux guest's desktop
# session: light or dark, and a solid background colour. wjtest copies this in over SSH and
# runs it each time a VM starts (appearance.py), so a change needs no image rebuild; the
# desktop keeps what is set here in the user's own settings.
#
#   linux.sh <theme> <background>     theme: light | dark | "" (the desktop's own)
#                                     background: #rrggbb | "" (the desktop's own picture)
#
# Empty values put back what an earlier run changed (and nothing else). Waits up to 3 minutes
# for this boot's session (wjtest-session writes ~/.cache/wjtest/session.env at each login).
theme=$1 bg=$2
wjtest=$HOME/.cache/wjtest
mark=$wjtest/appearance.applied
log() { echo "appearance: $*"; }

# This boot's session: its session.env written after the system came up.
boot=$(awk '/^btime/ {print $2}' /proc/stat 2>/dev/null)
i=0
while :; do
  if [ -f "$wjtest/session.env" ] && [ "$(stat -c %Y "$wjtest/session.env")" -ge "${boot:-0}" ]; then break; fi
  i=$((i + 1)); [ $i -ge 180 ] && { log "no desktop session in 3 minutes: nothing changed"; exit 1; }
  sleep 1
done
. "$wjtest/session.env"
sleep 2      # the desktop's own settings daemons, just started with it

# Nothing asked and nothing set before: leave the desktop alone.
if [ -z "$theme$bg" ] && [ ! -f "$mark" ]; then log "the desktop's own"; exit 0; fi

desk=$(echo "${XDG_CURRENT_DESKTOP:-}" | tr '[:upper:]' '[:lower:]')
r=$(printf '%d' "0x$(echo "$bg" | cut -c2-3)" 2>/dev/null) g=$(printf '%d' "0x$(echo "$bg" | cut -c4-5)" 2>/dev/null) \
  b=$(printf '%d' "0x$(echo "$bg" | cut -c6-7)" 2>/dev/null)
have() { command -v "$1" >/dev/null 2>&1; }
# The first GTK theme of these that is installed (a dark one, or its light one).
gtk_theme() {
  for t in "$@"; do
    for d in /usr/share/themes "$HOME/.themes" "$HOME/.local/share/themes"; do
      [ -d "$d/$t" ] && { echo "$t"; return; }
    done
  done
  echo "$1"
}

case $desk in
  *gnome*|*ubuntu*|*unity*|*budgie*)
    have gsettings || { log "no gsettings"; exit 1; }
    s=org.gnome.desktop.interface
    cur=$(gsettings get $s gtk-theme | tr -d "'")
    base=${cur%-dark}
    case $theme in
      dark) gsettings set $s color-scheme prefer-dark
            gsettings set $s gtk-theme "$(gtk_theme "$base-dark" Adwaita-dark)" ;;
      light) gsettings set $s color-scheme default
             gsettings set $s gtk-theme "$(gtk_theme "$base" Adwaita)" ;;
      *) gsettings reset $s color-scheme; gsettings reset $s gtk-theme ;;
    esac
    s=org.gnome.desktop.background
    if [ -n "$bg" ]; then
      gsettings set $s picture-options none
      gsettings set $s color-shading-type solid
      gsettings set $s primary-color "$bg"
    else
      for k in picture-options color-shading-type primary-color; do gsettings reset $s $k; done
    fi
    ;;
  *cinnamon*)
    have gsettings || { log "no gsettings"; exit 1; }
    s=org.cinnamon.desktop.interface
    cur=$(gsettings get $s gtk-theme | tr -d "'")
    base=${cur%-Dark}; base=${base%-dark}
    case $theme in
      dark) gsettings set $s gtk-theme "$(gtk_theme "$base-Dark" "$base-dark" Mint-Y-Dark Adwaita-dark)"
            gsettings set org.x.apps.portal color-scheme prefer-dark 2>/dev/null || true ;;
      light) gsettings set $s gtk-theme "$(gtk_theme "$base" Mint-Y Adwaita)"
             gsettings set org.x.apps.portal color-scheme prefer-light 2>/dev/null || true ;;
      *) gsettings reset $s gtk-theme; gsettings reset org.x.apps.portal color-scheme 2>/dev/null || true ;;
    esac
    s=org.cinnamon.desktop.background
    if [ -n "$bg" ]; then
      gsettings set $s picture-options none
      gsettings set $s color-shading-type solid
      gsettings set $s primary-color "$bg"
    else
      for k in picture-options color-shading-type primary-color; do gsettings reset $s $k; done
    fi
    ;;
  *xfce*)
    have xfconf-query || { log "no xfconf-query"; exit 1; }
    cur=$(xfconf-query -c xsettings -p /Net/ThemeName 2>/dev/null)
    base=${cur%-dark}; base=${base%-Dark}
    case $theme in
      dark) xfconf-query -c xsettings -p /Net/ThemeName -s "$(gtk_theme "$base-dark" "$base-Dark" Adwaita-dark)" ;;
      light) xfconf-query -c xsettings -p /Net/ThemeName -s "$(gtk_theme "$base" Adwaita)" ;;
      *) xfconf-query -c xsettings -p /Net/ThemeName -r 2>/dev/null || true ;;
    esac
    # The backdrop is set per monitor and workspace. xfdesktop lists one only once it's been
    # changed, and a distribution's defaults list others (Debian's monitor0), so they're named
    # here as xfdesktop names them: by each connected output. Those listed are set as well.
    n=$(xfconf-query -c xfwm4 -p /general/workspace_count 2>/dev/null)
    case $n in ''|*[!0-9]*) n=4 ;; esac
    outs=$(xrandr --query 2>/dev/null | awk '$2 == "connected" {print $1}')
    for _ in $(seq 20); do
      dirs=$({ for o in $outs; do for w in $(seq 0 $((n - 1))); do echo "/backdrop/screen0/monitor$o/workspace$w"; done; done
               xfconf-query -c xfce4-desktop -l 2>/dev/null | sed -n 's,/last-image$,,p'; } | sort -u)
      [ -n "$dirs" ] && break
      sleep 1
    done
    for d in $dirs; do
      if [ -n "$bg" ]; then
        xfconf-query -c xfce4-desktop -p "$d/image-style" -n -t int -s 0       # no picture
        xfconf-query -c xfce4-desktop -p "$d/color-style" -n -t int -s 0       # a solid colour
        xfconf-query -c xfce4-desktop -p "$d/rgba1" -n -t double -t double -t double -t double \
          -s "$(echo "$r" | awk '{printf "%.6f", $1/255}')" -s "$(echo "$g" | awk '{printf "%.6f", $1/255}')" \
          -s "$(echo "$b" | awk '{printf "%.6f", $1/255}')" -s 1
      else
        for k in image-style color-style rgba1; do xfconf-query -c xfce4-desktop -p "$d/$k" -r 2>/dev/null || true; done
      fi
    done
    [ -n "$dirs" ] || [ -z "$bg" ] || log "xfdesktop shows no backdrop here: background left as it is"
    ;;
  *kde*|*plasma*)
    case $theme in
      dark) if have lookandfeeltool; then lookandfeeltool -a org.kde.breezedark.desktop
            else plasma-apply-colorscheme BreezeDark; fi ;;
      light) if have lookandfeeltool; then lookandfeeltool -a org.kde.breeze.desktop
             else plasma-apply-colorscheme BreezeLight; fi ;;
      *) [ -f "$mark" ] && { if have lookandfeeltool; then lookandfeeltool -a org.kde.breeze.desktop
                             else plasma-apply-colorscheme BreezeLight; fi; } ;;
    esac
    # The wallpaper, through Plasma's scripting (after the look and feel, which may set one).
    qd=
    for q in qdbus6 qdbus-qt6 qdbus /usr/lib/qt6/bin/qdbus /usr/lib64/qt6/bin/qdbus; do have "$q" && { qd=$q; break; }; done
    if [ -n "$qd" ]; then
      if [ -n "$bg" ]; then
        js="desktops().forEach(function (d) { d.wallpaperPlugin = 'org.kde.color'; d.currentConfigGroup = ['Wallpaper', 'org.kde.color', 'General']; d.writeConfig('Color', '$bg'); });"
      else
        js="desktops().forEach(function (d) { d.wallpaperPlugin = 'org.kde.image'; });"
      fi
      [ -n "$bg" ] || [ -f "$mark" ] && "$qd" org.kde.plasmashell /PlasmaShell org.kde.PlasmaShell.evaluateScript "$js" >/dev/null
    else
      log "no qdbus: Plasma's wallpaper left as it is"
    fi
    ;;
  *)
    # Another desktop (labwc, LXQt...): GTK's own setting for its apps, no background.
    mkdir -p "$HOME/.config/gtk-3.0"
    f=$HOME/.config/gtk-3.0/settings.ini
    [ -f "$f" ] || printf '[Settings]\n' >"$f"
    sed -i '/^gtk-application-prefer-dark-theme/d' "$f"
    [ "$theme" = dark ] && sed -i '/^\[Settings\]/a gtk-application-prefer-dark-theme=1' "$f"
    log "${XDG_CURRENT_DESKTOP:-this desktop}: only GTK apps' dark preference set; background left as it is"
    ;;
esac
if [ -n "$theme$bg" ]; then echo "$theme $bg" >"$mark"; else rm -f "$mark"; fi
log "${XDG_CURRENT_DESKTOP:-desktop}: theme ${theme:-its own}, background ${bg:-its own}"
