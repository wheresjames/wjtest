"""The web UI's sessions on 127.0.0.1 (server.guard_caller).

No cookie: one for 127.0.0.1 would go to every port there, the ones forwarded from guests too,
so a web app under test would get the session. Instead:

- `wjtest ui` (or the tray) asks the daemon for a one-time code (a minute, used once) and opens
  `http://127.0.0.1:<port>/?code=<code>`. The code on a command line or in the history is
  worthless once the page has used it.
- The page trades the code for a session token of its own, keeps it in the browser's storage for
  that origin, and sends it as `Authorization: Bearer`.
- What can't send a header (a WebSocket, an image, a download) asks for a ticket first: good
  once, for a minute, for one path.
- A code an AI agent asked for (`wjtest ui --print` in its terminal) makes the agent's session:
  its requests are held to the agent's rules (agents.py), as its commands are. Its tickets too.

Sessions are kept across daemon restarts (state/ui-sessions.json, 0600, their hashes only) so a
page left open carries on, and end after 30 days unused. state/ui-token (ui.json's token) stays
the local programs' (the tray, the CLI on Windows); the browser never sees it.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import secrets
import threading
import time
from pathlib import Path

CODE_S = 60              # a one-time code from `wjtest ui`
TICKET_S = 60            # a ticket for one request without a header
IDLE_S = 30 * 86400      # a session not used for this long ends ([ui] session_days)


def idle_s() -> float:
    from .nodesettings import number
    return number("ui.session_days", IDLE_S / 86400) * 86400
SAVE_S = 3600            # last use written down at most this often (it only ages sessions)


def _h(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class UiSessions:
    def __init__(self, path: Path, clock=time.time):
        self.path = path
        self.clock = clock
        self.lock = threading.Lock()
        self.codes: dict[str, tuple[float, str]] = {}        # code -> (expiry, agent)
        self.tickets: dict[str, tuple[str, float, str]] = {}  # ticket -> (path, expiry, agent)
        self.sessions: dict[str, dict] = {}                  # hash -> {made, used, agent?}
        self.saved = 0.0
        with contextlib.suppress(OSError, ValueError, AttributeError):
            self.sessions = {k: v for k, v in json.loads(path.read_text()).items() if isinstance(v, dict)}

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as fh:
            json.dump(self.sessions, fh)
        os.replace(tmp, self.path)
        self.saved = self.clock()

    def _expire(self, now: float) -> bool:
        self.codes = {c: v for c, v in self.codes.items() if v[0] > now}
        self.tickets = {k: v for k, v in self.tickets.items() if v[1] > now}
        old = [k for k, v in self.sessions.items() if now - float(v.get("used", 0)) > idle_s()]
        for k in old:
            del self.sessions[k]
        return bool(old)

    def new_code(self, agent: str = "") -> str:
        """A one-time code; agent: the AI agent that asked, whose session it makes."""
        code = secrets.token_urlsafe(18)
        with self.lock:
            now = self.clock()
            self._expire(now)
            self.codes[code] = (now + CODE_S, agent)
        return code

    def redeem(self, code: str) -> str | None:
        """A new session for a code (once), or None."""
        with self.lock:
            now = self.clock()
            self._expire(now)
            got = self.codes.pop(code, None) if code else None
            if got is None:
                return None
            token = secrets.token_urlsafe(32)
            self.sessions[_h(token)] = {"made": now, "used": now, **({"agent": got[1]} if got[1] else {})}
            self._save()
            return token

    def check(self, token: str) -> bool:
        if not token:
            return False
        with self.lock:
            now = self.clock()
            s = self.sessions.get(_h(token))
            if s is None or now - float(s.get("used", 0)) > idle_s():
                return False
            s["used"] = now
            if now - self.saved > SAVE_S:
                with contextlib.suppress(OSError):
                    self._save()
            return True

    def agent_of(self, token: str) -> str:
        """The AI agent whose session this is ("" for a person's, or none)."""
        with self.lock:
            return str((self.sessions.get(_h(token)) or {}).get("agent") or "") if token else ""

    def new_ticket(self, path: str, agent: str = "") -> str:
        t = secrets.token_urlsafe(18)
        with self.lock:
            now = self.clock()
            self._expire(now)
            self.tickets[t] = (path, now + TICKET_S, agent)
        return t

    def take_ticket(self, ticket: str, path: str) -> str | None:
        """Whether a ticket is good for this path: None if not, else its agent ("" for a person)."""
        with self.lock:
            got = self.tickets.pop(ticket, None) if ticket else None
            return got[2] if got is not None and got[0] == path and got[1] > self.clock() else None

    def end_all(self) -> int:
        """Every browser's session ends (`wjtest ui --sign-out`): the number ended."""
        with self.lock:
            n = len(self.sessions)
            self.sessions.clear()
            self._save()
            return n
