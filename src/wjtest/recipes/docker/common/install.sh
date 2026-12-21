#!/bin/sh
# Packages every container target needs: the session (Xvfb, D-Bus, audio, VNC) and the
# checks' tools. No project's packages (build dependencies, test apps, media players): those
# go in the project's image on top of this one.
#
# Any of the families wjtest knows: apt (Debian, Ubuntu), dnf (Fedora,
# EL), zypper (openSUSE), pacman (Arch), apk (Alpine). What the session can't do without is
# installed in one go; the extras (fonts, the tray, accessibility) one by one, so a name a
# distribution doesn't have leaves it out instead of failing the image.
# Usage: install.sh [extra packages...]   (the window manager comes from the target)
set -eu

if command -v apt-get >/dev/null; then fam=apt
elif command -v dnf >/dev/null; then fam=dnf
elif command -v zypper >/dev/null; then fam=zypper
elif command -v pacman >/dev/null; then fam=pacman
elif command -v apk >/dev/null; then fam=apk
else echo "wjtest: no package manager wjtest knows in this image (apt, dnf, zypper, pacman, apk)" >&2; exit 1
fi

case $fam in
  apt)
    need="libegl-mesa0 libgl1-mesa-dri libglx-mesa0 mesa-utils xvfb x11vnc x11-utils x11-xserver-utils
          xdotool wmctrl imagemagick dbus dbus-x11 pulseaudio pulseaudio-utils xterm python3 python3-gi
          procps psmisc rsync"
    extra="xclip wl-clipboard at-spi2-core stalonetray fonts-dejavu-core fonts-cantarell adwaita-icon-theme gsettings-desktop-schemas" ;;
  dnf)
    need="mesa-dri-drivers mesa-libEGL glx-utils xorg-x11-server-Xvfb x11vnc xprop xwininfo xdpyinfo xset xrandr
          xdotool wmctrl ImageMagick dbus dbus-x11 pulseaudio pulseaudio-utils xterm python3 python3-gobject
          procps-ng psmisc rsync"
    extra="xclip wl-clipboard xsetroot at-spi2-core stalonetray dejavu-sans-fonts abattis-cantarell-fonts adwaita-icon-theme gsettings-desktop-schemas" ;;
  zypper)
    # openSUSE Leap 16: no x11vnc (TigerVNC's x0vncserver shares the display instead), PipeWire
    # instead of a PulseAudio daemon (its PulseAudio server; pactl as before), and Python's
    # bindings named after its version (python313-gobject): added below, once python3 is in.
    need="Mesa-dri Mesa-libEGL1 xorg-x11-server-Xvfb tigervnc xprop xwininfo xdpyinfo xset xrandr
          xdotool wmctrl ImageMagick dbus-1 dbus-1-daemon dbus-1-x11 pipewire wireplumber pipewire-pulseaudio pulseaudio-utils
          xterm python3 procps psmisc rsync"
    extra="xclip wl-clipboard xsetroot at-spi2-core stalonetray dejavu-fonts cantarell-fonts adwaita-icon-theme gsettings-desktop-schemas" ;;
  pacman)
    need="mesa xorg-server-xvfb x11vnc xorg-xprop xorg-xwininfo xorg-xdpyinfo xorg-xset xorg-xrandr
          xdotool wmctrl imagemagick dbus pulseaudio xterm python python-gobject procps-ng psmisc rsync"
    extra="xclip wl-clipboard xorg-xsetroot at-spi2-core stalonetray mesa-utils ttf-dejavu cantarell-fonts adwaita-icon-theme gsettings-desktop-schemas" ;;
  apk)
    # wmctrl is in Alpine's testing repository only: the agent does without (xdotool instead).
    need="mesa-dri-gallium mesa-egl xvfb x11vnc xprop xwininfo xdpyinfo xset xrandr
          xdotool imagemagick dbus dbus-x11 pulseaudio pulseaudio-utils xterm python3 py3-gobject3
          procps psmisc rsync"
    extra="xclip wl-clipboard wmctrl xsetroot at-spi2-core stalonetray mesa-utils font-dejavu font-cantarell adwaita-icon-theme gsettings-desktop-schemas" ;;
esac
# No desktop (WJTEST_DRIVER=none: an image to run things in and get a shell in, wjtest run and
# wjtest term): what those need only, no display, audio or the checks' X tools.
if [ "${WJTEST_DRIVER:-}" = none ]; then
  case $fam in
    apt) need="python3 procps psmisc rsync ca-certificates" ;;
    dnf) need="python3 procps-ng psmisc rsync" ;;
    zypper) need="python3 procps psmisc rsync" ;;
    pacman) need="python procps-ng psmisc rsync" ;;
    apk) need="python3 procps psmisc rsync bash" ;;
  esac
  extra=""
fi

# $need and $extra are word lists on purpose.
# shellcheck disable=SC2086
case $fam in
  apt)
    export DEBIAN_FRONTEND=noninteractive
    apt-get update -qq
    apt-get install -y -qq --no-install-recommends $need "$@"
    for p in $extra; do apt-get install -y -qq --no-install-recommends "$p" || echo "wjtest: $p left out" >&2; done
    apt-get clean; rm -rf /var/lib/apt/lists/* ;;
  dnf)
    dnf -y install --setopt=install_weak_deps=False --setopt=retries=5 $need "$@"
    for p in $extra; do dnf -y install --setopt=install_weak_deps=False "$p" || echo "wjtest: $p left out" >&2; done
    dnf clean all ;;
  zypper)
    zypper --non-interactive --gpg-auto-import-keys refresh
    zypper --non-interactive install --no-recommends $need "$@"
    pyv=$(python3 -c 'import sys; print("%d%d" % sys.version_info[:2])')
    [ "${WJTEST_DRIVER:-}" = none ] || zypper --non-interactive install --no-recommends "python$pyv-gobject"
    for p in $extra; do zypper --non-interactive install --no-recommends "$p" || echo "wjtest: $p left out" >&2; done
    zypper --non-interactive clean --all ;;
  pacman)
    pacman -Syu --noconfirm --needed $need "$@"
    for p in $extra; do pacman -S --noconfirm --needed "$p" || echo "wjtest: $p left out" >&2; done
    pacman -Scc --noconfirm ;;
  apk)
    apk add --no-cache $need "$@"
    for p in $extra; do apk add --no-cache "$p" || echo "wjtest: $p left out" >&2; done ;;
esac

# The Python wjtest's session and agent run: the system's, with the bindings
# installed above, by its absolute path, so a tools layer or a tweak above this one that puts
# another python3 first on PATH (conda, pixi, uv) can't take its place.
ln -sf "$(readlink -f "$(command -v python3)")" /wjtest/python

# The session runs as the host user's uid; it adds itself here (D-Bus wants a passwd entry).
chmod 666 /etc/passwd /etc/group
