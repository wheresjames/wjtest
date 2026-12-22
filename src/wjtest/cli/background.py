"""Commands in the background: wjtest <command> --detach, wjtest wait <id> (docs/agents.md).

--detach starts the command as a process of its own and says its id (b-...) at once. What it
prints and its result (as --json gives it) are kept in state/background/<id>/ for a week:

    meta.json   {"id", "argv", "cwd", "pid", "agent", "started"}
    result.json what --json would have printed, once it has ended
    log         its messages (stderr)
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import time
from pathlib import Path

from .. import agents, config
from ..host import hostos
from .. import ui

KEEP_DAYS = 7
ID = re.compile(r"b-[0-9a-f]{8}")
# What can be started this way: the commands that take a while and need nobody at the keyboard.
CAN = {"run": None, "test": None, "check": None, "deploy": None, "task": None, "prepare": None, "lease": None,
       "vm": {"create", "update", "setup", "up", "tools", "reset"}, "machine": {"add"}, "image": {"gc", "push"},
       "container": {"build", "setup", "update", "tools"}, "blueprint": {"verify"}, "runs": {"again"}, "group": {"up", "test"},
       "network": {"up", "test"}}


def root(layout: config.Layout) -> Path:
    return layout.state / "background"


def folder(layout: config.Layout, bid: str) -> Path:
    d = root(layout) / bid
    if not ID.fullmatch(bid) or not (d / "meta.json").is_file():
        ui.die(f"no background command {bid} (wjtest jobs lists them)")
    return d


def can(argv: list[str]) -> bool:
    if not argv or argv[0] not in CAN:
        return False
    subs = CAN[argv[0]]
    return subs is None or next((a for a in argv[1:] if not a.startswith("-")), "") in subs


def start(argv: list[str], layout: config.Layout) -> int:
    if not can(argv):
        ui.die(f"wjtest {' '.join(argv[:2])} doesn't take --detach (it's for: {', '.join(sorted(CAN))})", code=ui.USAGE)
    layout.init()
    clean(layout)
    bid = "b-" + secrets.token_hex(4)
    d = root(layout) / bid
    d.mkdir(parents=True, mode=0o700)
    agent = agents.current()
    meta = {"id": bid, "argv": argv, "cwd": os.getcwd(), "agent": agent, "started": time.time()}
    (d / "meta.json").write_text(json.dumps(meta))
    # Detached, it has no agent program above it (agents.current's session): it's told whose it is.
    env = {**os.environ, "WJTEST_AGENT": agent} if agent else None
    with open(d / "log", "ab") as log:
        p = hostos.popen_detached([sys.executable, "-m", "wjtest", "background-run", bid], stdout=log, stderr=subprocess.STDOUT,
                                  stdin=subprocess.DEVNULL, env=env)
    _write(d / "meta.json", {**meta, "pid": p.pid})
    agents.made(layout, agent, f"bg:{bid}")
    ui.emit({"id": bid, "state": "running"})
    ui.log(f"{bid} runs in the background: wjtest wait {bid}; stop it: wjtest cancel {bid}")
    print(bid)
    return 0


def _write(p: Path, data: dict) -> None:
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(data))
    os.replace(tmp, p)


def run(bid: str, layout: config.Layout) -> int:
    """The process --detach starts (its own session's leader): the command, and its result kept."""
    import signal
    d = folder(layout, bid)
    meta = json.loads((d / "meta.json").read_text())
    # Stopping it is Ctrl+C for the whole session: the command ends as it does in a terminal, and
    # this one waits for it. Set after the start: the command's own isn't to be ignored.
    with open(d / "out", "wb") as out:
        p = subprocess.Popen([sys.executable, "-m", "wjtest", "--json", *meta["argv"]], stdout=out, cwd=meta["cwd"],
                             stdin=subprocess.DEVNULL)
    with contextlib.suppress(ValueError):
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
    rc = p.wait()
    try:
        res = json.loads((d / "out").read_text())
    except (OSError, ValueError):
        rc = rc or ui.ERROR
        res = {"ok": False, "status": "cancelled" if rc in (130, -2, -15) else "error", "exit": 130 if rc < 0 else rc, "command": meta["argv"],
               "data": None, "output": "", "error": "it was stopped" if rc in (130, -2, -15) else "it ended without a result"}
    _write(d / "result.json", {**res, "ended": time.time()})
    return 0


def status(layout: config.Layout, bid: str) -> dict:
    """{id, argv, agent, started, state: running | done | failed | cancelled | lost, result?}"""
    d = folder(layout, bid)
    meta = json.loads((d / "meta.json").read_text())
    for _ in range(2):
        if (d / "result.json").is_file():
            res = json.loads((d / "result.json").read_text())
            state = "done" if res["ok"] else "cancelled" if res["status"] == "cancelled" else "failed"
            return {**meta, "state": state, "result": res}
        if not meta.get("pid") or bid in (hostos.proc_cmdline(meta["pid"]) or []):
            return {**meta, "state": "running"}
        time.sleep(0.2)                 # it may have ended just now
    return {**meta, "state": "lost"}


def listing(layout: config.Layout) -> list[dict]:
    out = []
    for d in sorted(root(layout).iterdir()) if root(layout).is_dir() else []:
        with contextlib.suppress(ui.Fatal, OSError, ValueError):
            s = status(layout, d.name)
            out.append({"id": s["id"], "title": " ".join(s["argv"])[:100], "state": s["state"], "agent": s.get("agent") or "",
                        "rc": (s.get("result") or {}).get("exit"), "created": s["started"],
                        "ended": (s.get("result") or {}).get("ended")})
    return sorted(out, key=lambda x: x["created"], reverse=True)


def tail(layout: config.Layout, bid: str, n: int = 15) -> list[str]:
    with contextlib.suppress(OSError):
        return (folder(layout, bid) / "log").read_text(errors="replace").splitlines()[-n:]
    return []


def cancel(layout: config.Layout, bid: str) -> None:
    """Ctrl+C for it, then (30 s later) its end."""
    s = status(layout, bid)
    if s["state"] != "running":
        ui.die(f"{bid} has ended ({s['state']})")
    for how, secs in (("int", 30), ("term", 5), ("kill", 2)):
        hostos.signal_group(s["pid"], how)
        end = time.time() + secs
        while time.time() < end:
            if status(layout, bid)["state"] != "running":
                return
            time.sleep(0.2)


def clean(layout: config.Layout) -> None:
    for d in root(layout).iterdir() if root(layout).is_dir() else []:
        with contextlib.suppress(OSError, ValueError, ui.Fatal):
            if time.time() - (d / "meta.json").stat().st_mtime > KEEP_DAYS * 86400 and status(layout, d.name)["state"] != "running":
                shutil.rmtree(d)
