"""Terminal output in one style: ==> log lines, ✓ / ✗ / ! items."""

from __future__ import annotations

import os
import sys
from typing import NoReturn


# Exit statuses (docs/agents.md): what was run failed (1, or its own status), the command line
# is wrong, wjtest couldn't do it, not now (held, leased, no room: try again), not allowed.
FAILED, USAGE, ERROR, BUSY, REFUSED = 1, 2, 70, 75, 77


class Message(str):
    """An error's text that remembers its exit status (a refusal of wjtestd's: client.py)."""
    code = ERROR


class Fatal(Exception):
    """An error for the user: printed as 'error: ...', with its exit status."""
    code = ERROR

    def __init__(self, msg: object = "", code: int | None = None):
        super().__init__(msg)
        self.code = code or (msg.code if isinstance(msg, Message) else type(self).code)


class Busy(Fatal):
    """Not now: something holds it. Trying again later can work."""
    code = BUSY


# With --json (cli.py): what a command's result is, for its one JSON object on stdout.
DATA: object = None
JSON = False


def emit(data: object) -> None:
    """The command's result, as data (--json shows it)."""
    global DATA
    DATA = data


def _color(stream=None) -> bool:
    return (stream or sys.stderr).isatty() and not os.environ.get("NO_COLOR")


def _c(code: str, stream=None) -> str:
    return f"\033[{code}m" if _color(stream) else ""


def log(msg: str) -> None:
    print(f"{_c('1')}==>{_c('0')} {msg}", file=sys.stderr, flush=True)


def warn(msg: str) -> None:
    print(f"{_c('33')}warning:{_c('0')} {msg}", file=sys.stderr, flush=True)


def die(msg: str, code: int | None = None) -> NoReturn:
    raise Fatal(msg, code)


def ok(msg: str) -> None:
    print(f"  {_c('32', sys.stdout)}✓{_c('0', sys.stdout)} {msg}", flush=True)


def bad(msg: str) -> None:
    print(f"  {_c('31', sys.stdout)}✗{_c('0', sys.stdout)} {msg}", flush=True)


def meh(msg: str) -> None:
    print(f"  {_c('33', sys.stdout)}!{_c('0', sys.stdout)} {msg}", flush=True)


def heading(msg: str) -> None:
    print(f"{_c('1', sys.stdout)}{msg}{_c('0', sys.stdout)}", flush=True)
