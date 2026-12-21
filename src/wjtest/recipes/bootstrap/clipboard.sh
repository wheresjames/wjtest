# What the screen's clipboard menu needs in a Linux desktop (screen/clipboard.py): xclip on X11,
# wl-clipboard on Wayland. Part of bootstrap.sh and setup/linux.sh, and run on its own by a tools
# update. Wanted, not needed: a machine without a network, or without the packages, goes on.
wjtest_clipboard_tools() {
  want=
  for f in /usr/share/xsessions/*.desktop; do
    [ ! -e "$f" ] || command -v xclip >/dev/null 2>&1 || want=xclip; done
  for f in /usr/share/wayland-sessions/*.desktop; do
    [ ! -e "$f" ] || command -v wl-copy >/dev/null 2>&1 || { want="$want wl-clipboard"; break; }; done
  [ -n "$want" ] || return 0
  if command -v apt-get >/dev/null 2>&1; then apt-get update || true; fi
  if command -v apk >/dev/null 2>&1; then apk update || true; fi
  # One by one: a name a distribution doesn't have leaves only that one out.
  for p in $want; do
    if command -v apt-get >/dev/null 2>&1; then DEBIAN_FRONTEND=noninteractive apt-get install -y "$p"
    elif command -v dnf >/dev/null 2>&1; then dnf -y install "$p"
    elif command -v zypper >/dev/null 2>&1; then zypper --non-interactive install --no-recommends "$p"
    elif command -v pacman >/dev/null 2>&1; then pacman -S --noconfirm --needed "$p"
    elif command -v apk >/dev/null 2>&1; then apk add "$p"
    elif command -v emerge >/dev/null 2>&1; then emerge --noreplace "$p"
    elif command -v xbps-install >/dev/null 2>&1; then xbps-install -Sy "$p"
    else false
    fi </dev/null || echo "wjtest: no $p here: the screen's clipboard menu can't copy to or from this desktop" >&2
  done
}
