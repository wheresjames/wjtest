#!/bin/sh
# The base layer of a Linux machine: runs once inside the new machine
# as root, from cloud-init. Adds the machine's extra repositories, installs its desktop and
# display manager, then powers off: a clean install. Nothing of wjtest's (its tools, its
# session) and nothing of any project's: those are the layers above (recipes/setup/, a
# project's [prepare]), which can be built again on this base.
#
# Progress goes to the serial console as "WJTEST-PROVISION: <step>" lines, which wjtest shows
# in its output (the job's log in the UI); the host waits for "WJTEST-PROVISION: OK". The full
# log is /var/log/wjtest-base.log in the machine.
exec >>/var/log/wjtest-base.log 2>&1
set -eux
. /usr/local/share/wjtest/guest.env
# The blueprint's part: what it is, the desktop chosen, the base's own
# packages, and its hooks, run below in their places.
BP=/usr/local/share/wjtest-blueprint
GUEST_BASE_PACKAGES=
[ ! -r "$BP/blueprint.env" ] || . "$BP/blueprint.env"

# The serial console the host reads: the PC's ttyS0, or the PL011 of an arm64 machine.
SERIAL=/dev/ttyS0
[ "$(uname -m)" != aarch64 ] || SERIAL=/dev/ttyAMA0
step() { echo "WJTEST-PROVISION: $*" >"$SERIAL"; }

# A blueprint's hook, when it has one: named on the console, so a failing one is pointed at.
hook() {
  [ -f "$BP/$1" ] || return 0
  step "blueprint ${BLUEPRINT_NAME:-}: $1"
  (cd "$BP" && { [ ! -r needs.env ] || { set -a; . ./needs.env; set +a; }; } && sh "./$1") ||
    { step "blueprint hook $1 failed"; exit 1; }
}

# Every 30 s while process $1 runs: what has been downloaded and installed so far.
ticker() {
  set +x
  last=
  while kill -0 "$1" 2>/dev/null; do
    sleep 30
    case $GUEST_FAMILY in
      apt) n=$(dpkg-query -W -f='.\n' 2>/dev/null | wc -l); cache=/var/cache/apt/archives ;;
      dnf) n=$(rpm -qa 2>/dev/null | wc -l); cache=/var/cache/dnf ;;
      zypper) n=$(rpm -qa 2>/dev/null | wc -l); cache=/var/cache/zypp/packages ;;
      pacman) n=$(pacman -Q 2>/dev/null | wc -l); cache=/var/cache/pacman/pkg ;;
      *) n="?"; cache=/var/cache ;;
    esac
    got=$(du -sh "$cache" 2>/dev/null | cut -f1)
    now="  $n packages installed, ${got:-0} downloaded"
    [ "$now" = "$last" ] || step "$now"
    last=$now
  done
}

install_desktop() {
  # A console machine with no packages of its own: nothing to install.
  [ -n "$GUEST_BASE_PACKAGES$GUEST_DESKTOP" ] || return 0
  # The blueprint's own way to install (any distribution).
  if [ -n "${GUEST_PKG_INSTALL:-}" ]; then
    [ -z "${GUEST_PKG_REFRESH:-}" ] || sh -c "$GUEST_PKG_REFRESH"
    # shellcheck disable=SC2086
    sh -c "$GUEST_PKG_INSTALL $GUEST_BASE_PACKAGES $GUEST_DESKTOP"
    return
  fi
  case $GUEST_FAMILY in
    apt)
      export DEBIAN_FRONTEND=noninteractive
      apt-get update
      # One transaction: apt downloads everything before configuring anything, so the
      # desktop taking over networking (NetworkManager) cannot break later downloads.
      # shellcheck disable=SC2086
      apt-get install -y -o Acquire::Retries=5 $GUEST_BASE_PACKAGES $GUEST_DESKTOP
      ;;
    dnf)
      # dnf5 (Fedora 41+) and dnf4 (Enterprise Linux 9) say "skip what isn't there" differently.
      if dnf --version 2>/dev/null | grep -q dnf5; then skip=--skip-unavailable; else skip=--setopt=strict=0; fi
      # shellcheck disable=SC2086
      dnf -y install $skip --setopt=retries=5 $GUEST_BASE_PACKAGES $GUEST_DESKTOP
      ;;
    zypper)
      # openSUSE: patterns (patterns-xfce-xfce ...) bring their recommends, as an install does.
      zypper --non-interactive --gpg-auto-import-keys refresh
      # shellcheck disable=SC2086
      zypper --non-interactive --gpg-auto-import-keys install --auto-agree-with-licenses $GUEST_BASE_PACKAGES $GUEST_DESKTOP
      ;;
    pacman)
      # Arch: its keyring first (the cloud image's pacman-init may not have run yet), and the
      # whole system with the install (Arch doesn't support partial upgrades).
      pacman-key --init >/dev/null 2>&1 || true
      pacman-key --populate archlinux >/dev/null 2>&1 || true
      # shellcheck disable=SC2086
      pacman -Syu --noconfirm --needed $GUEST_BASE_PACKAGES $GUEST_DESKTOP
      ;;
    *) echo "wjtest: family '$GUEST_FAMILY' installs with the blueprint's [system] install command, and it has none" >&2; exit 1 ;;
  esac
}

# Extra repositories (EPEL, RPM Fusion, ...), one command per line of GUEST_REPOS.
if [ -n "$GUEST_REPOS" ]; then
  step "adding repositories"
  printf '%s\n' "$GUEST_REPOS" | while IFS= read -r cmd; do
    [ -z "$cmd" ] || sh -c "$cmd"
  done
fi

hook hooks/before-desktop.sh

if [ -n "$GUEST_DESKTOP" ]; then step "installing the desktop ($GUEST_DESKTOP)"; else step "no desktop (console only)${GUEST_BASE_PACKAGES:+: $GUEST_BASE_PACKAGES}"; fi
install_desktop &
pid=$!
ticker $pid &
wait $pid   # its exit status: set -e stops here when the install failed
# dnf skips what a repository doesn't have (strict=0, --skip-unavailable): a desktop that isn't
# there for this CPU would leave a "done" machine without one. Its display manager must be in.
if [ -n "$GUEST_DESKTOP" ] && [ -n "${GUEST_DM:-}" ] && ! command -v "$GUEST_DM" >/dev/null 2>&1 &&
   ! systemctl cat "$GUEST_DM.service" >/dev/null 2>&1; then
  step "the desktop didn't install: no $GUEST_DM after installing $GUEST_DESKTOP ($(uname -m): packages not there for this CPU?)"
  exit 1
fi

# The display manager is the one that starts: Debian's and Fedora's packages see to that,
# openSUSE picks it in /etc/sysconfig/displaymanager, Arch enables nothing by itself.
if [ -n "$GUEST_DESKTOP" ] && [ -n "${GUEST_DM:-}" ] && command -v systemctl >/dev/null; then
  if [ -f /etc/sysconfig/displaymanager ]; then
    sed -i "s/^DISPLAYMANAGER=.*/DISPLAYMANAGER=\"$GUEST_DM\"/" /etc/sysconfig/displaymanager
    [ ! -e "/usr/lib/X11/displaymanagers/$GUEST_DM" ] ||
      update-alternatives --set default-displaymanager "/usr/lib/X11/displaymanagers/$GUEST_DM" || true
    systemctl enable display-manager.service 2>/dev/null || true
  elif ! systemctl cat display-manager.service >/dev/null 2>&1; then
    systemctl enable "$GUEST_DM.service"
  fi
fi

hook desktop.sh
hook hooks/after-base.sh

step "cleaning up"
rm -f "$BP/needs.env"
if [ -n "${GUEST_PKG_CLEAN:-}" ]; then
  sh -c "$GUEST_PKG_CLEAN" || true
else
  case $GUEST_FAMILY in
    apt) apt-get clean ;;
    dnf) dnf clean all ;;
    zypper) zypper --non-interactive clean --all ;;
    pacman) pacman -Scc --noconfirm ;;
  esac
fi
# systemd's default target; a distribution without systemd (OpenRC) boots as it does.
if command -v systemctl >/dev/null; then
  if [ -n "$GUEST_DESKTOP" ]; then systemctl set-default graphical.target; else systemctl set-default multi-user.target; fi
fi
cloud-init clean --logs 2>/dev/null || true
fstrim -av || true
step "base layer done: $(df -h --output=used / | tail -1 | tr -d ' ') used"
echo "WJTEST-PROVISION: OK" >"$SERIAL"
# Wait until the port has sent it: when cloud-init ends a getty starts on the serial console and
# discards what's still queued there. On a slow VM (a node inside WSL2 in a VM: four levels of
# virtualization) that was the end of the line before and this one, and the host never saw OK.
python3 -c 'import os, sys, termios; termios.tcdrain(os.open(sys.argv[1], os.O_WRONLY | os.O_NOCTTY))' "$SERIAL" \
  2>/dev/null || sleep 5
