"""What AI agents did on screens: each agent session's pictures and input, for the UI's Agents
page (agents.py, docs/agents.md). So the user sees what an agent clicked and typed without its
transcript.

state/agent-sessions/<agent>/ holds log.jsonl ({t, kind: shot | input, ref, did?, frame?}) and
the pictures (<frame>.png) as the agent got them. The last KEEP entries of each agent stay, and
an agent's record goes KEEP_DAYS after its last entry.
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
                        "shots": sum(1 for r in rows if r.get("frame"))})
        return sorted(out, key=lambda x: -x["last"])

    def entries(self, agent: str, since: float = 0, limit: int = 100) -> list[dict]:
        """An agent's entries after `since`, the newest `limit` of them, oldest first."""
        rows = [r for r in self._rows(self._dir(agent)) if r["t"] > since]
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
