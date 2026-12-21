#!/bin/sh
# wjtest tools: wjtest's way into a system installed by hand, run
# once in it as root:   curl -fsSL http://10.0.2.100/bootstrap | sudo sh
# (or: wget -qO- http://10.0.2.100/bootstrap | su -c sh). It creates the `tester` user with
# wjtest's SSH key and password-less sudo, makes sure an SSH server runs at boot, and tells wjtest
# what the system is (distribution, package manager, display manager, sessions). In the install
# VM it then powers off (wjtest takes the disk as the machine's base); in a running VM (its Tools
# tab: STAY=1) it starts the SSH server and the VM carries on, wjtest able to reach it.
set -eu
KEY='@SSH_KEY@'
STAY='@STAY@'
VERSION='@VERSION@'     # the tools' version (of these scripts), for "needs update"
URL=${WJTEST_URL:-http://10.0.2.100}   # wjtest's side (inside the install VM: always this)
# A message that can't be written (a terminal hung up) never stops the bootstrap.
say() { echo "wjtest: $*" 2>/dev/null || true; echo "wjtest: $*" >/dev/ttyS0 2>/dev/null || true
        echo "wjtest: $*" >/dev/ttyAMA0 2>/dev/null || true; }
# Not on the installer's live system: what it did would stay in the CD's memory, the disk empty
# (and wjtest would take that empty disk as the machine). Only clear signs refuse; anything
# else (an unusual setup) goes ahead. WJTEST_FORCE=1 skips this.
PROC=${WJTEST_PROC:-/proc}
live_system() {
  cmdline=$(cat "$PROC/cmdline" 2>/dev/null || true)
  for w in $cmdline; do
    case $w in
      cdroot|cdroot=*|boot=casper|boot=live|rd.live.image|archisobasedir=*|root=live:*|alpine_dev=*|modloop=*)
        echo "its boot line says so ($w)"; return 0 ;;
    esac
  done
  # The root filesystem: the last mount on / wins (an overlay over the CD, a tmpfs).
  root=$(awk '$2 == "/" { src = $1; fs = $3 } END { print src " " fs }' "$PROC/mounts" 2>/dev/null || true)
  src=${root% *}; fs=${root#* }
  case $fs in
    squashfs|overlay|tmpfs|iso9660|rootfs|ramfs|aufs) echo "its root is $fs, not a filesystem on the disk"; return 0 ;;
  esac
  case $src in
    /dev/sr*|/dev/loop*|/dev/cdrom*) echo "its root is $src, not the disk"; return 0 ;;
  esac
  return 1
}
[ "$(id -u)" = 0 ] || [ -n "${WJTEST_CHECK_ONLY:-}" ] || { echo "wjtest: run this as root (| sudo sh, or su -c sh)" >&2; exit 1; }
if [ "${WJTEST_FORCE:-}" != 1 ] && why=$(live_system); then
  echo "wjtest: this is the installer's live system: $why." >&2
  echo "wjtest: install it onto the disk, reboot into the installed system, then run this line there." >&2
  echo "wjtest: nothing was changed (WJTEST_FORCE=1 runs it anyway)." >&2
  say "refused: the installer's live system ($why)"
  exit 1
fi
[ -z "${WJTEST_CHECK_ONLY:-}" ] || { echo "wjtest: not a live system"; exit 0; }     # tests: only the check
have() { command -v "$1" >/dev/null 2>&1; }
# Without getent (BusyBox: Alpine, ...): the files themselves.
has_group() { grep -q "^$1:" /etc/group; }
home_of() { awk -F: -v u="$1" '$1 == u { print $6 }' /etc/passwd; }

# The package manager, and a way to install with it.
pm=
for p in apt-get dnf zypper pacman apk emerge xbps-install; do have "$p" && { pm=$p; break; }; done
inst() {
  case $pm in
    apt-get) DEBIAN_FRONTEND=noninteractive apt-get install -y "$@" ;;
    dnf) dnf -y install "$@" ;;
    zypper) zypper --non-interactive install "$@" ;;
    pacman) pacman -S --noconfirm --needed "$@" ;;
    apk) apk add "$@" ;;
    emerge) emerge --noreplace "$@" ;;
    xbps-install) xbps-install -Sy "$@" ;;
    *) return 1 ;;
  esac
}
refresh() {
  case $pm in apt-get) apt-get update ;; pacman) pacman -Sy --noconfirm ;; apk) apk update ;; *) : ;; esac
}

say "bootstrap: the tester user, SSH, sudo"
if ! have sshd && [ ! -x /usr/sbin/sshd ]; then
  refresh || true
  # The server's package: its own on Debian, Fedora, openSUSE; with the client elsewhere.
  case $pm in
    apt-get|dnf|zypper) inst openssh-server ;;
    emerge) inst net-misc/openssh ;;
    *) inst openssh ;;
  esac
fi
have sudo || { refresh || true; inst sudo || inst app-admin/sudo || true; }

admin=
for grp in wheel sudo; do has_group "$grp" && { admin=$grp; break; }; done
if ! id tester >/dev/null 2>&1; then
  sh_=/bin/sh; [ -x /bin/bash ] && sh_=/bin/bash
  if have useradd; then useradd -m -s "$sh_" tester; else adduser -D -s "$sh_" tester; fi
fi
[ -z "$admin" ] || { have usermod && usermod -aG "$admin" tester || addgroup tester "$admin"; } || true
for grp in audio video; do has_group "$grp" && { usermod -aG "$grp" tester 2>/dev/null || addgroup tester "$grp" 2>/dev/null || true; }; done
echo tester:tester | chpasswd
if [ -d /etc/sudoers.d ] || have sudo; then
  mkdir -p /etc/sudoers.d
  echo 'tester ALL=(ALL) NOPASSWD:ALL' >/etc/sudoers.d/90-wjtest
  chmod 0440 /etc/sudoers.d/90-wjtest
fi
home=$(home_of tester)
[ -n "$home" ] || { say "no home directory for tester"; exit 1; }
mkdir -p "$home/.ssh"
echo "$KEY" >"$home/.ssh/authorized_keys"
chmod 700 "$home/.ssh"; chmod 600 "$home/.ssh/authorized_keys"
chown -R tester: "$home/.ssh" 2>/dev/null || chown -R tester "$home/.ssh"

# The SSH server, at every boot.
if have systemctl; then
  for s in ssh sshd; do systemctl enable "$s" 2>/dev/null && break; done || true
elif have rc-update; then
  rc-update add sshd default || true
elif [ -d /etc/runit ] || have sv; then
  ln -sf /etc/sv/sshd /var/service/ 2>/dev/null || true
fi

#@CLIPBOARD@
if command -v wjtest_clipboard_tools >/dev/null; then wjtest_clipboard_tools || true; fi

# Which tools these are, for wjtest to tell when they need updating.
mkdir -p /usr/local/share/wjtest
echo "$VERSION" >/usr/local/share/wjtest/tools-version

# What the system is, for wjtest (its blueprint, and whether wjtest's setup layer knows it).
. /etc/os-release 2>/dev/null || true
fam=other
case $pm in apt-get) fam=apt ;; dnf) fam=dnf ;; zypper) fam=zypper ;; pacman) fam=pacman ;; esac
dm=
if have systemctl; then
  # The display manager systemd starts (a link to its unit), when there is one.
  [ ! -e /etc/systemd/system/display-manager.service ] ||
    dm=$(basename "$(readlink -f /etc/systemd/system/display-manager.service)" .service)
fi
[ -n "$dm" ] || for x in gdm gdm3 plasmalogin sddm lightdm lxdm; do have "$x" && { dm=$x; break; }; done
sessions() { [ -d "$1" ] && for f in "$1"/*.desktop; do [ -e "$f" ] && basename "$f" .desktop; done | tr '\n' ' '; }
x11=$(sessions /usr/share/xsessions || true)
wl=$(sessions /usr/share/wayland-sessions || true)
esc() { printf '%s' "$1" | sed 's/\\/\\\\/g; s/"/\\"/g'; }
report=$(printf '{"os":"linux","id":"%s","id_like":"%s","version_id":"%s","name":"%s","package_manager":"%s","family":"%s","dm":"%s","x11_sessions":"%s","wayland_sessions":"%s","init":"%s","tools_version":"%s"}' \
  "$(esc "${ID:-}")" "$(esc "${ID_LIKE:-}")" "$(esc "${VERSION_ID:-}")" "$(esc "${PRETTY_NAME:-}")" "$pm" "$fam" \
  "$(esc "$dm")" "$(esc "$x11")" "$(esc "$wl")" "$(have systemctl && echo systemd || echo other)" "$VERSION")
# Something to report with (whatever fetched this is usually there; a minimal system may lack it).
have curl || have wget || have python3 || { refresh || true; inst curl || inst wget || true; }
# Reported when wjtest says so (a tool's exit status can be an error even then: the
# connection ends as soon as its answer is sent).
resp=
if have curl; then resp=$(curl -sS -X POST -H 'Content-Type: application/json' --data "$report" $URL/report 2>&1 || true)
elif have wget; then resp=$(wget -qO- --post-data="$report" --header='Content-Type: application/json' $URL/report 2>&1 || true)
elif have python3; then resp=$(python3 -c 'import sys, urllib.request; print(urllib.request.urlopen(urllib.request.Request(sys.argv[2] + "/report", data=sys.argv[1].encode(), headers={"Content-Type": "application/json"})).read().decode())' "$report" "$URL" 2>&1 || true)
fi
case $resp in
  *"wjtest: reported"*) ;;
  *) say "couldn't report to wjtest (${resp:-no curl, wget or python3})"; exit 1 ;;
esac
if [ "$STAY" = 1 ]; then
  # A running VM: the SSH server now, not only from the next boot (its host keys first).
  have ssh-keygen && ssh-keygen -A >/dev/null 2>&1 || true
  if have systemctl; then for s in ssh sshd; do systemctl start "$s" 2>/dev/null && break; done || true
  elif have rc-service; then rc-service sshd start || rc-service sshd restart || true
  elif have sv; then sv up sshd 2>/dev/null || true
  fi
  pgrep -x sshd >/dev/null 2>&1 || /usr/sbin/sshd 2>/dev/null || true
  say "wjtest tools installed (${PRETTY_NAME:-this system}): wjtest can reach it now"
  exit 0
fi
say "bootstrap done (${PRETTY_NAME:-this system}): powering off; wjtest takes it from here"
sync
sleep 2
poweroff || shutdown -h now || halt -p
