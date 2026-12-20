#!/bin/sh
# Lets wjtest run tests on this computer (Linux or macOS), as the account that runs this
# script: wjtest's SSH key goes into ~/.ssh/authorized_keys, marked so `disable` finds it.
# Nothing else changes: no users, services or system settings (an SSH server must already
# run: this says how to turn one on if it doesn't).
#
# The key may only log in from the addresses in FROM (wjtest's computer), and gets a shell
# and nothing else: `restrict,pty` (no port, agent or X11 forwarding, no ~/.ssh/rc).
#
# NOT A SANDBOX: wjtest's tests run as this account, with everything it may do (its files,
# its keys, its network, its desktop; root too where sudo asks no password). What they
# change outside the files wjtest copies here stays after them.
#
#   sh enable.sh [enable|disable]       (wjtest physical script prints it with the key in it)
#
# Whoever holds a lease of this computer in wjtest gets a shell as this account. A dedicated
# account that logs in to the desktop is the safer choice on a computer people use.
set -eu
KEY='@KEY@'
FROM='@FROM@'
MARK='wjtest-physical'
action=${1:-enable}

ak="$HOME/.ssh/authorized_keys"
mkdir -p "$HOME/.ssh"
chmod 700 "$HOME/.ssh"
touch "$ak"
chmod 600 "$ak"

# The line without any earlier one of ours (enable twice: one line; disable: none).
tmp="$ak.wjtest.$$"
grep -v " $MARK\$" "$ak" >"$tmp" || true
if [ "$action" = disable ]; then
  cat "$tmp" >"$ak"
  rm -f "$tmp"
  rm -f "$HOME/.config/autostart/wjtest-session.desktop"
  rm -rf "$HOME/.local/share/wjtest-session"
  echo "wjtest: key removed from $ak; this computer no longer takes wjtest's tests as $(id -un)"
  exit 0
fi
case "$KEY" in
  ssh-*|ecdsa-*) ;;
  *) rm -f "$tmp"; echo "wjtest: no key in this script (wjtest physical script prints it with one)" >&2; exit 1 ;;
esac
# The key alone, with wjtest's mark as its comment: a shell and nothing else, only from FROM.
set -- $KEY
opts="restrict,pty"
if [ -n "$FROM" ] && [ "$FROM" != '@'FROM'@' ]; then
  opts="from=\"$FROM\",$opts"
else
  echo "wjtest: warning: no FROM: the key logs in from any address (wjtest physical script --from ADDR limits it)" >&2
fi
printf '%s %s %s %s\n' "$opts" "$1" "$2" "$MARK" >>"$tmp"
cat "$tmp" >"$ak"
rm -f "$tmp"
echo "wjtest: key added to $ak for $(id -un)"

# An SSH server here? (wjtest only says how; turning one on needs an administrator.)
listening=no
if command -v nc >/dev/null 2>&1 && nc -z 127.0.0.1 22 >/dev/null 2>&1; then
  listening=yes
elif (exec 3<>/dev/tcp/127.0.0.1/22) 2>/dev/null; then
  listening=yes
fi
if [ "$listening" = no ]; then
  if [ "$(uname -s)" = Darwin ]; then
    echo "wjtest: no SSH server answers here: System Settings > General > Sharing > Remote Login (or: sudo systemsetup -setremotelogin on)"
  else
    echo "wjtest: no SSH server answers on port 22: install and start one (e.g. sudo apt install openssh-server; sudo systemctl enable --now ssh)"
  fi
fi
