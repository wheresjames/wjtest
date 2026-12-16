"""What AI agents did: each agent session's wjtest commands, what it was refused, and on screens
its pictures and input, for the UI's Agents page (agents.py, docs/agents.md). So the user sees
what an agent did, and whether it's at it now, without its transcript.

state/agent-sessions/<agent>/ holds log.jsonl ({t, kind: command | refused | shot | input, ref,
did?, frame?, project?}) and the pictures (<frame>.png) as the agent got them. The last KEEP
entries of each agent stay, and an agent's record goes KEEP_DAYS after its last entry. When it
was last seen (any request of its) is kept in memory: a restarted daemon knows it from its
record's last entry. process.json beside them: the agent program's process on this computer (its
pid and start time, the folder it was started in, its command line), from which the page says
whether it still runs.
"""

from __future__ import annotations

import contextlib
import json
import re
import shutil
import threading
import time
from pathlib import Path

KEEP = 300               # entries (and their pictures) kept for each agent
KEEP_DAYS = 14
MAX_FRAME = 8 << 20      # a picture larger than this isn't kept (its entry is)
ACTIVE_S = 90            # seen this recently: active now
SAME_S = 300             # the same command again within this long: still the one entry
# wjtest's own helpers a command starts (SSH's relay, progress from a guest, a detached command's
# runner): the agent's activity, not commands of its own.
HELPERS = {"relay", "guest-progress", "progress", "background-run"}


def helper(command: str) -> bool:
    """A command line of one of wjtest's own helpers."""
    words = [w for w in command.split()[1:] if not w.startswith("-")]
    return bool(words) and words[0] in HELPERS


def tilde(path: str) -> str:
    """A folder of this user's as ~/…, as a person reads it."""
    home = str(Path.home())
    return "~" + path[len(home):] if path == home or path.startswith(home + "/") else path


def safe(agent: str) -> str:
    return re.sub(r"[^A-Za-z0-9._@-]+", "_", agent)[:80] or "_"


def describe(steps: list[dict]) -> str:
    """Input steps (screencmds.parse's) as a line a person reads."""
    out = []
    for s in steps:
        d = s.get("do")
        if d == "click":
            button = {2: "middle-", 3: "right-"}.get(s.get("button"), "")
            out.append(f"{'double-' if s.get('double') else ''}{button}click {s['x']},{s['y']}")
        elif d == "move":
            out.append(f"move to {s['x']},{s['y']}")
        elif d == "drag":
            out.append(f"drag {s['x']},{s['y']} to {s['x2']},{s['y2']}")
        elif d == "scroll":
            out.append(f"scroll {'down' if s.get('down') else 'up'} at {s['x']},{s['y']}")
        elif d == "type":
            t = s.get("text", "")
            out.append(f"type {t[:60]!r}" + ("…" if len(t) > 60 else ""))
        elif d == "key":
            out.append("key " + "+".join(s.get("keys") or []))
        elif d == "wait":
            out.append(f"wait {s.get('s', 0):g}s")
    return "; ".join(out)


class AgentLog:
    def __init__(self, root: Path, clock=time.time, on_change=None):
        self.root = root
        self.clock = clock
        self.on_change = on_change or (lambda agent, entry: None)
        self.lock = threading.Lock()
        self.seen: dict[str, dict] = {}         # agent -> {t, command, project, cwd, origin}: its latest request
        self.said: dict[str, dict] = {}         # agent -> {did, t}: its latest command entry
        self.procs: dict[str, dict] = {}        # agent -> its process (process.json's), read once
        self.alive: dict[str, tuple] = {}       # agent -> (when asked, whether it ran then)
        self.tried: set[str] = set()            # processes read (or tried) already

    def note(self, agent: str, command: str = "", project: str = "", *, cwd: str = "", origin: str = "",
             process: str = "") -> None:
        """A request of an agent's: seen now, and where (the command's folder, its terminal). Its
        command (each wjtest command makes several requests) is an entry when it's another than its
        last, or the same one again after a while. process ("<pid>:<start>", this computer's agent
        program): read once where it was started and what it is, kept in process.json."""
        now = self.clock()
        if command and helper(command):
            command = ""
        # Its terminal: a real one only (the CLI's tty); not the UI's tab, nor a session id that
        # changes with each command of an agent that runs them without a terminal.
        origin = origin if re.fullmatch(r"cli:(pts/\d+|tty\w*|ttys\d+)", origin or "") else ""
        if process:
            self._process(agent, process)
        with self.lock:
            prev = self.seen.get(agent) or {}
            self.seen[agent] = {"t": now, "command": command or prev.get("command", ""),
                                "project": project or prev.get("project", ""), "cwd": cwd or prev.get("cwd", ""),
                                "origin": origin or prev.get("origin", "")}
            last = self.said.get(agent)
            new = bool(command) and (not last or last["did"] != command or now - last["t"] > SAME_S)
            if new:
                self.said[agent] = {"did": command, "t": now}
            elif last and command:
                last["t"] = now
        if new:
            self.add(agent, {"kind": "command", "ref": "", "did": command, **({"project": project} if project else {}),
                             **({"cwd": cwd} if cwd else {})})

    def _process(self, agent: str, process: str) -> None:
        """An agent's program process, new to this daemon: what it is, kept."""
        pid, _, start = process.partition(":")
        if not pid.isdigit() or not start:
            return
        known = self.process(agent)
        if known and known.get("pid") == int(pid) and known.get("start") == start or process in self.tried:
            return
        self.tried.add(process)                  # once: a process that can't be read isn't asked again
        from .. import agents
        info = agents.process_info(int(pid), start)
        if info is None:
            return
        rec = {"pid": int(pid), "start": start, **info}
        with self.lock:
            self.procs[agent] = rec
            self.alive[agent] = (self.clock(), True)
            d = self._dir(agent)
            d.mkdir(parents=True, exist_ok=True)
            (d / "process.json").write_text(json.dumps(rec))

    def process(self, agent: str) -> dict | None:
        """The agent program's process as last seen: {pid, start, cwd, cmdline, started}."""
        if agent not in self.procs:
            try:
                self.procs[agent] = json.loads((self._dir(agent) / "process.json").read_text())
            except (OSError, ValueError):
                return None
        return self.procs[agent]

    def running(self, agent: str) -> bool | None:
        """Whether its program's process still runs (None: not known); asked at most every 5 s."""
        p = self.process(agent)
        if not p:
            return None
        t, was = self.alive.get(agent, (0, None))
        if self.clock() - t < 5 and was is not None:
            return was
        from .. import agents
        now = agents.process_info(p["pid"], p["start"]) is not None
        self.alive[agent] = (self.clock(), now)
        return now

    def refused(self, agent: str, why: str, command: str = "") -> None:
        """A request of an agent's that it isn't allowed: an entry (what it tried, and why not)."""
        self.add(agent, {"kind": "refused", "ref": "", "did": why[:300], **({"command": command} if command else {})})

    def active(self, agent: str, last: float = 0) -> dict:
        """{seen: when it was last seen (a request, else its record's last entry), active: within
        ACTIVE_S; command, project, cwd (the command's folder) and origin (its terminal): its
        latest; process: its program's (pid, cwd: where it was started, cmdline, started), alive:
        whether that still runs (None: not known)}."""
        s = self.seen.get(agent) or {}
        seen = max(s.get("t", 0), last)
        p = self.process(agent) or {}
        return {"seen": seen, "active": self.clock() - seen < ACTIVE_S, "command": s.get("command", ""),
                "project": s.get("project", ""), "cwd": tilde(s.get("cwd", "")), "origin": s.get("origin", ""),
                "process": {**{k: p.get(k) for k in ("pid", "cmdline", "started")}, "cwd": tilde(p.get("cwd", ""))} if p else None,
                "alive": self.running(agent)}

    def _dir(self, agent: str) -> Path:
        return self.root / safe(agent)

    def add(self, agent: str, entry: dict, png: bytes | None = None) -> dict:
        """One more entry of an agent's (a picture with it, kept beside)."""
        with self.lock:
            d = self._dir(agent)
            d.mkdir(parents=True, exist_ok=True)
            now = self.clock()
            e = {"t": round(now, 3), "agent": agent, **entry}
            if png and len(png) <= MAX_FRAME:
                name = f"{int(now * 1000)}"
                while (d / f"{name}.png").exists():
                    name += "x"
                (d / f"{name}.png").write_bytes(png)
                e["frame"] = name
            with open(d / "log.jsonl", "a") as f:
                f.write(json.dumps(e) + "\n")
            self._trim(d)
        with contextlib.suppress(Exception):
            self.on_change(agent, e)
        return e

    def _trim(self, d: Path) -> None:
        rows = self._rows(d)
        if len(rows) <= KEEP + KEEP // 5:            # trimmed now and then, not on every entry
            return
        keep = rows[-KEEP:]
        frames = {r.get("frame") for r in keep}
        for r in rows[:-KEEP]:
            if r.get("frame") and r["frame"] not in frames:
                (d / f"{r['frame']}.png").unlink(missing_ok=True)
        tmp = d / "log.tmp"
        tmp.write_text("".join(json.dumps(r) + "\n" for r in keep))
        tmp.replace(d / "log.jsonl")

    @staticmethod
    def _rows(d: Path) -> list[dict]:
        out = []
        with contextlib.suppress(OSError):
            for ln in (d / "log.jsonl").read_text().splitlines():
                with contextlib.suppress(ValueError):
                    out.append(json.loads(ln))
        return out

    def agents(self) -> list[dict]:
        """Every agent with a record: {agent, entries, last, first} (newest first). Old ones go."""
        out = []
        if not self.root.is_dir():
            return out
        old = self.clock() - KEEP_DAYS * 86400
        for d in self.root.iterdir():
            rows = self._rows(d) if d.is_dir() else []
            if not rows or rows[-1]["t"] < old:
                shutil.rmtree(d, ignore_errors=True)
                continue
            out.append({"agent": rows[-1].get("agent", d.name), "entries": len(rows), "first": rows[0]["t"], "last": rows[-1]["t"],
                        "shots": sum(1 for r in rows if r.get("frame")),
                        "commands": sum(1 for r in rows if r.get("kind") == "command" and not helper(r.get("did", "")))})
        return sorted(out, key=lambda x: -x["last"])

    def entries(self, agent: str, since: float = 0, limit: int = 100, before: float | None = None) -> list[dict]:
        """An agent's entries after `since` (and before `before`: the page's Show earlier), the
        newest `limit` of them, oldest first; never wjtest's own helpers' (a record may hold some
        from before they were left out)."""
        rows = [r for r in self._rows(self._dir(agent)) if r["t"] > since and (before is None or r["t"] < before)
                and not (r.get("kind") == "command" and helper(r.get("did", "")))]
        return rows[-limit:]

    def frame(self, agent: str, name: str) -> Path | None:
        if not re.fullmatch(r"\d+x*", name or ""):
            return None
        f = self._dir(agent) / f"{name}.png"
        return f if f.is_file() else None

    def forget(self, agent: str) -> bool:
        d = self._dir(agent)
        if not d.is_dir():
            return False
        shutil.rmtree(d, ignore_errors=True)
        return True
