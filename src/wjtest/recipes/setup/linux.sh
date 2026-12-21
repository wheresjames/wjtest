#!/bin/sh
# The setup layer of a Linux machine: wjtest's own part, the same on
# every machine of a package family. Runs once as root over SSH, from the directory wjtest
# copied these files to, on top of the base layer (OS and desktop).
#
# Automatic login of `tester` into the machine's default session, no screen lock or power
# saving, the session script that runs projects' session hooks, the tools wjtest's agent and
# drivers use, wjtest's GNOME Shell extension. A clean desktop, ready to test anything: no
# project's packages, windows or media (those are the project's [prepare], and its hooks in
# /etc/wjtest/session.d/).
set -eux
# sudo on Enterprise Linux leaves /usr/local/bin out of PATH (secure_path).
PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
export PATH
here=$(cd "$(dirname "$0")" && pwd)
. "$here/guest.env"
user=tester
home=/home/$user

# ---- a console machine (no desktop): no session, no agent tools ----------------------------
# What a project's commands and wjtest's copies need over SSH, nothing graphical; it boots to
# the text console.
# The blueprint's own way to install (any distribution): its refresh,
# then its install command with the packages.
pkg_install() {
  [ -n "$*" ] || return 0
  [ -z "${GUEST_PKG_REFRESH:-}" ] || sh -c "$GUEST_PKG_REFRESH"
  # shellcheck disable=SC2086
  sh -c "$GUEST_PKG_INSTALL $*"
  [ -z "${GUEST_PKG_CLEAN:-}" ] || sh -c "$GUEST_PKG_CLEAN" || true
}
# What wjtest needs in every machine; the setup stops naming what's missing.
need() {
  missing=
  for tool in "$@"; do command -v "$tool" >/dev/null || missing="$missing $tool"; done
  [ -z "$missing" ] && return 0
  echo "wjtest: the machine has no$missing: install them with the blueprint's [system] tools" \
    "(or a hooks/before-desktop.sh)" >&2
  exit 1
}

# bpftrace: which process made each connection (the Network tab, netwatch.py). Best effort.
net_trace_tools() {
  command -v bpftrace >/dev/null && return 0
  case ${GUEST_FAMILY:-} in
    apt) DEBIAN_FRONTEND=noninteractive apt-get install -y -o Acquire::Retries=5 bpftrace && apt-get clean ;;
    dnf) dnf -y install --setopt=retries=5 bpftrace && dnf clean all ;;
    zypper) zypper --non-interactive install --no-recommends bpftrace && zypper --non-interactive clean --all ;;
    pacman) pacman -S --noconfirm --needed bpftrace && pacman -Scc --noconfirm ;;
  esac >/dev/null 2>&1 || true
  command -v bpftrace >/dev/null || echo "wjtest: no bpftrace here: the Network tab won't name processes"
}

if [ -z "${GUEST_DESKTOP:-}" ]; then
  install -d /usr/local/share/wjtest /etc/wjtest/session.d
  install -m 0644 "$here/guest.env" /usr/local/share/wjtest/
  if [ -n "${GUEST_PKG_INSTALL:-}" ]; then
    pkg_install ${GUEST_SETUP_TOOLS:-}
  else
    case $GUEST_FAMILY in
      apt) export DEBIAN_FRONTEND=noninteractive
           apt-get update && apt-get install -y -o Acquire::Retries=5 ${GUEST_SETUP_TOOLS:-rsync python3} && apt-get clean ;;
      dnf) dnf -y install --setopt=retries=5 ${GUEST_SETUP_TOOLS:-rsync python3} && dnf clean all ;;
      zypper) zypper --non-interactive install --no-recommends ${GUEST_SETUP_TOOLS:-rsync python3} &&
              zypper --non-interactive clean --all ;;
      pacman) pacman -S --noconfirm --needed ${GUEST_SETUP_TOOLS:-rsync python} && pacman -Scc --noconfirm ;;
      *) : ;;   # nothing to install with: what's needed must be there already
    esac
  fi
  need python3 rsync
  net_trace_tools
  ! command -v systemctl >/dev/null || systemctl set-default multi-user.target
  echo "wjtest: console machine set up (no desktop)"
  exit 0
fi

# ---- wjtest's files ---------------------------------------------------------------------
install -d /usr/local/share/wjtest /etc/wjtest/session.d
install -m 0644 "$here/guest.env" /usr/local/share/wjtest/
install -m 0755 "$here/wjtest-session" "$here/wjtest-set-session" "$here/wjtest-gnome-extensions" /usr/local/bin/
install -m 0644 "$here/wjtest-session.desktop" /etc/xdg/autostart/wjtest-session.desktop
rm -rf /usr/local/share/wjtest/gnome
cp -r "$here/gnome" /usr/local/share/wjtest/gnome
touch /etc/wjtest/gnome-extensions

# ---- the agent's tools --------------------------------------------------------------------
if [ -n "${GUEST_PKG_INSTALL:-}" ]; then
  [ -n "${GUEST_DESKTOP_TOOLS:-}" ] || { echo "wjtest: a desktop on family '$GUEST_FAMILY' needs [system] desktop_tools" \
    "(rsync, python3, xterm, xdotool, wmctrl, xprop, xwininfo, xdpyinfo, ImageMagick under its names)" >&2; exit 1; }
  pkg_install $GUEST_DESKTOP_TOOLS
else
case $GUEST_FAMILY in
  apt)
    export DEBIAN_FRONTEND=noninteractive
    apt-get update
    apt-get install -y -o Acquire::Retries=5 \
      rsync xterm xdotool wmctrl x11-utils imagemagick python3 python3-gi
    # Screen lockers would cover the desktop during long checks.
    apt-get remove -y light-locker xfce4-screensaver 2>/dev/null || true
    apt-get clean
    ;;
  dnf)
    if dnf --version 2>/dev/null | grep -q dnf5; then skip=--skip-unavailable; else skip=--setopt=strict=0; fi
    kde=
    case $GUEST_DM in sddm|plasmalogin) kde=spectacle ;; esac   # KWin lets spectacle take screenshots on Wayland
    # shellcheck disable=SC2086
    dnf -y install $skip --setopt=retries=5 \
      rsync xterm xdotool wmctrl xprop xwininfo xdpyinfo ImageMagick \
      python3 python3-gobject ydotool $kde
    dnf clean all
    ;;
  zypper)
    kde=
    case $GUEST_DM in sddm|plasmalogin) kde=spectacle ;; esac
    # shellcheck disable=SC2086
    zypper --non-interactive install --no-recommends \
      rsync xterm xdotool wmctrl xprop xwininfo xdpyinfo ImageMagick python3 $kde
    # Python's bindings are named after its version (python313-gobject on Leap 16); ydotool
    # (KDE Wayland's input) isn't in Leap 16.
    pyv=$(python3 -c 'import sys; print("%d%d" % sys.version_info[:2])')
    zypper --non-interactive install --no-recommends "python$pyv-gobject"
    zypper --non-interactive install --no-recommends ydotool 2>/dev/null || true
    zypper --non-interactive remove light-locker xfce4-screensaver 2>/dev/null || true
    zypper --non-interactive clean --all
    ;;
  pacman)
    kde=
    case $GUEST_DM in sddm|plasmalogin) kde=spectacle ;; esac
    # shellcheck disable=SC2086
    pacman -S --noconfirm --needed \
      rsync xterm xdotool wmctrl xorg-xprop xorg-xwininfo xorg-xdpyinfo imagemagick \
      python python-gobject ydotool $kde
    pacman -Rns --noconfirm light-locker xfce4-screensaver 2>/dev/null || true
    pacman -Scc --noconfirm
    ;;
  *) echo "wjtest: a desktop on family '$GUEST_FAMILY' needs the blueprint's [system] install and desktop_tools" >&2; exit 1 ;;
esac
fi
# The Network tab's process names (netwatch.py traces connections with eBPF): wanted, not
# needed; a distribution without it still sets up.
net_trace_tools
# The screen's clipboard menu: wanted, not needed, as well.
. "$here/clipboard.sh"
wjtest_clipboard_tools || true
! command -v apt-get >/dev/null || apt-get clean
# The agent and the checks' drivers can't do without these.
for tool in python3 xdotool; do
  command -v $tool >/dev/null || { echo "wjtest: $tool did not install" >&2; exit 1; }
done

# Wayland sessions: the checks send input through ydotool (uinput), so its daemon runs for
# everyone.
if command -v ydotoold >/dev/null && command -v systemctl >/dev/null; then
  cat >/etc/systemd/system/wjtest-ydotoold.service <<'UNIT'
[Unit]
Description=ydotool daemon for wjtest's checks

[Service]
ExecStart=/usr/bin/ydotoold --socket-path=/run/wjtest-ydotool.sock --socket-perm=0666
Restart=always

[Install]
WantedBy=multi-user.target
UNIT
  systemctl enable wjtest-ydotoold.service
fi

# ---- a quick boot ------------------------------------------------------------------------
# A desktop's NetworkManager runs the network, but the cloud image's systemd-networkd and its
# wait-online stay enabled: it waits for links networkd doesn't manage until its 2-minute
# timeout, and until boot is done logins (SSH too) are refused. With NetworkManager in charge,
# networkd's wait has nothing to wait for (NetworkManager-wait-online is the one that counts).
if command -v systemctl >/dev/null && systemctl is-enabled NetworkManager.service >/dev/null 2>&1; then
  systemctl disable systemd-networkd-wait-online.service >/dev/null 2>&1 || true
  systemctl mask systemd-networkd-wait-online.service >/dev/null 2>&1 || true
fi

# ---- automatic login, no interruptions ----------------------------------------------------
touch /etc/plasma-setup-done   # past Plasma's first-boot wizard
systemctl disable plasma-setup.service 2>/dev/null || true
wjtest-set-session "$GUEST_SESSION_DEFAULT"

if command -v dconf >/dev/null; then
  mkdir -p /etc/dconf/profile /etc/dconf/db/local.d
  printf 'user-db:user\nsystem-db:local\n' >/etc/dconf/profile/user
  cat >/etc/dconf/db/local.d/00-wjtest <<'EOF'
[org/gnome/desktop/screensaver]
lock-enabled=false
idle-activation-enabled=false

[org/gnome/desktop/session]
idle-delay=uint32 0

[org/gnome/settings-daemon/plugins/power]
sleep-inactive-ac-type='nothing'
idle-dim=false

[org/gnome/shell]
welcome-dialog-last-shown-version='999'
disable-user-extensions=false

[org/gnome/desktop/notifications]
show-banners=false

[org/gnome/software]
download-updates=false
download-updates-notify=false
allow-updates=false
EOF
fi
wjtest-gnome-extensions   # enabled-extensions, with dconf update

# ---- no update prompts --------------------------------------------------------------------
# A test machine is a fixed image: nothing in it looks for updates or offers an upgrade. Their
# windows pop up mid-run and take the focus from the window under test (Ubuntu 24.04's "Ubuntu
# 26.04.1 LTS Upgrade Available" failed a focus check once in three runs), and a crash
# reporter's dialog does the same. Disabled, not removed: removing update-notifier would take
# Ubuntu's desktop metapackage with it.
for entry in update-notifier ubuntu-advantage-notification org.kde.discover.notifier org.gnome.Software \
             gnome-software-service apport-gtk; do
  f=/etc/xdg/autostart/$entry.desktop
  if [ -f "$f" ] && ! grep -q '^Hidden=true' "$f"; then
    sed -i '/^\[Desktop Entry\]/a Hidden=true' "$f"
  fi
done
if [ -f /etc/update-manager/release-upgrades ]; then
  sed -i 's/^Prompt=.*/Prompt=never/' /etc/update-manager/release-upgrades
fi
# Ubuntu's upgrade window comes from systemd user units, not autostart: a path unit watching
# this flag starts check-new-release-gtk in every session.
rm -f /var/lib/ubuntu-release-upgrader/release-upgrade-available
if [ -d /etc/apt/apt.conf.d ]; then
  cat >/etc/apt/apt.conf.d/99wjtest-no-updates <<'EOF'
APT::Periodic::Update-Package-Lists "0";
APT::Periodic::Download-Upgradeable-Packages "0";
APT::Periodic::Unattended-Upgrade "0";
EOF
fi
if [ -f /etc/default/apport ]; then
  sed -i 's/^enabled=.*/enabled=0/' /etc/default/apport
fi
if command -v systemctl >/dev/null; then
  for unit in unattended-upgrades.service apt-daily.timer apt-daily-upgrade.timer apport.service \
              dnf-makecache.timer packagekit-offline-update.service; do
    systemctl disable --now "$unit" >/dev/null 2>&1 || true
  done
  for unit in update-notifier-release update-notifier-crash update-notifier-livepatch; do
    if [ -f "/usr/lib/systemd/user/$unit.path" ]; then
      systemctl --global mask "$unit.path" "$unit.service" >/dev/null 2>&1 || true
    fi
  done
fi
# Snaps refresh themselves and say so ("Pending update of ..."): held for good (snapd 2.58+).
if command -v snap >/dev/null; then
  snap refresh --hold >/dev/null 2>&1 || true
fi

install -d -o $user -g $user "$home/.config" "$home/.cache" "$home/.cache/wjtest"
echo yes >"$home/.config/gnome-initial-setup-done"
# GNOME: wjtest's shell extension (screenshots, input and window queries on Wayland).
install -d -o $user -g $user "$home/.local" "$home/.local/share" "$home/.local/share/gnome-shell" \
  "$home/.local/share/gnome-shell/extensions"
cp -r /usr/local/share/wjtest/gnome/wjtest-shell@wheresjames.com "$home/.local/share/gnome-shell/extensions/"
printf '[Daemon]\nAutolock=false\nLockOnResume=false\n' >"$home/.config/kscreenlockerrc"
# XFCE: the power button (wjtest vm down) shuts down instead of asking, no screen blanking.
xfconf="$home/.config/xfce4/xfconf/xfce-perchannel-xml"
install -d -o $user -g $user "$home/.config/xfce4" "$home/.config/xfce4/xfconf" "$xfconf"
cat >"$xfconf/xfce4-power-manager.xml" <<'EOF'
<?xml version="1.0" encoding="UTF-8"?>
<channel name="xfce4-power-manager" version="1.0">
  <property name="xfce4-power-manager" type="empty">
    <property name="power-button-action" type="uint" value="4"/>
    <property name="dpms-enabled" type="bool" value="false"/>
    <property name="blank-on-ac" type="int" value="0"/>
  </property>
</channel>
EOF
printf '[General]\nLastSeenVersion=99.0.0\nShouldShow=false\n' >"$home/.config/plasma-welcomerc"  # Plasma's Welcome Center
chown -R $user:$user "$home/.config" "$home/.cache" "$home/.local"
