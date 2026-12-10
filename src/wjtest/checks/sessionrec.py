"""The desktop session's environment, recorded for wjtest's checks on a physical machine
(docs/physical-machines.md, Checks): they come in over SSH and need the session's display and
bus. ~/.cache/wjtest/session.env holds them as `export NAME='value'` lines.

Where the machine is the computer wjtest itself runs on (`wjtest physical enable`, a Raspberry
Pi testing on itself), its login entry (~/.config/autostart/wjtest-session.desktop) runs this
module with wjtest's own Python, `python -m wjtest.checks.sessionrec`: an update of wjtest updates
the recorder with it. A machine reached over SSH, which may have no wjtest, gets the same
recorder as a shell script (RECORDER_SH), refreshed at each lease (providers/physical.py).

When no session is recorded yet (setup, or a lease, before the next login), FROM_RUNNING_SH
takes it from a process of the account's running desktop session instead.

Standard library only: it runs at login, before anything else of wjtest's.
"""

from __future__ import annotations

import os
import sys

VARS = ("DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY", "DBUS_SESSION_BUS_ADDRESS", "XDG_RUNTIME_DIR",
        "XDG_SESSION_TYPE", "XDG_CURRENT_DESKTOP", "XDG_CONFIG_HOME", "QT_QPA_PLATFORM")
_PATTERN = "|".join(VARS)

# The shell's way of writing the same lines (env's order, not VARS'): a machine without wjtest.
_FILTER_SH = (f"grep -E '^({_PATTERN})=' |\n"
              "  sed \"s/'/'\\\\\\\\''/g; s/^\\([A-Z_]*\\)=\\(.*\\)$/export \\1='\\2'/\"")

RECORDER_SH = f"""#!/bin/sh
# wjtest (a physical machine): this session's environment, for checks that come in over SSH.
# Written by wjtest (physical setup, and again at each lease): changes here don't last.
wjtest=$HOME/.cache/wjtest
mkdir -p "$wjtest"
env | {_FILTER_SH} >"$wjtest/session.env.$$" && mv "$wjtest/session.env.$$" "$wjtest/session.env"
"""

# No session recorded: the account's desktop session as one of its processes has it (one with
# a display and a session type, not one of SSH's or a lease's; of those, the one with most of
# VARS: a desktop's own processes have more than what started it), e.g. after setup or after
# the recorder changed, without waiting for the next login. Says so when it did.
FROM_RUNNING_SH = f"""wjtest=$HOME/.cache/wjtest
if [ ! -s "$wjtest/session.env" ] && [ -r /proc/self/environ ]; then
  mkdir -p "$wjtest"
  best=0
  for e in $(ls -d /proc/[0-9]*/environ 2>/dev/null | sort -t/ -k3 -n); do
    [ -O "$e" ] || continue
    vars=$(tr '\\0' '\\n' 2>/dev/null <"$e") || continue
    printf '%s\\n' "$vars" | grep -qE '^(SSH_CONNECTION|WJTEST_LEASED)=' && continue
    printf '%s\\n' "$vars" | grep -q '^XDG_SESSION_TYPE=' || continue
    printf '%s\\n' "$vars" | grep -qE '^(DISPLAY|WAYLAND_DISPLAY)=' || continue
    printf '%s\\n' "$vars" | {_FILTER_SH} >"$wjtest/session.env.$$" || continue
    n=$(wc -l <"$wjtest/session.env.$$")
    [ "$n" -gt "$best" ] && best=$n && mv "$wjtest/session.env.$$" "$wjtest/session.env.best.$$"
  done
  rm -f "$wjtest/session.env.$$"
  [ "$best" -gt 0 ] && mv "$wjtest/session.env.best.$$" "$wjtest/session.env" &&
    echo "session: taken from the running desktop session"
fi
"""


def _quote(v: str) -> str:
    return "'" + v.replace("'", "'\\''") + "'"


def text(env: dict[str, str]) -> str:
    """session.env's lines for an environment."""
    return "".join(f"export {k}={_quote(env[k])}\n" for k in VARS if k in env)


def path() -> str:
    return os.path.join(os.path.expanduser("~"), ".cache", "wjtest", "session.env")


def record(env: dict[str, str] | None = None) -> str:
    """Writes this session's environment (else `env`); returns where."""
    env = dict(os.environ) if env is None else env
    p = path()
    os.makedirs(os.path.dirname(p), exist_ok=True)
    tmp = f"{p}.{os.getpid()}"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text(env))
    os.replace(tmp, p)
    return p


def main() -> int:
    if not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        print("wjtest.checks.sessionrec: no desktop session here (no DISPLAY or WAYLAND_DISPLAY)", file=sys.stderr)
        return 1
    print(f"session: recorded ({record()})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
