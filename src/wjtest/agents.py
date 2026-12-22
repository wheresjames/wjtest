"""AI agents that use wjtest: who one is, what it may do, and what it made (docs/agents.md).

A command run by an agent is known by its environment (WJTEST_AGENT, or what the agent's own
program sets). It says so to wjtestd (X-Wjtest-Agent), and these rules apply, here and there:
an agent uses wjtest freely, but stops, changes and deletes only what it made itself, within
limits on VMs and time, unless the user allows more (`wjtest agent allow`).

This guards against mistakes. It isn't a sandbox: an agent runs as the user, and one that sets
out to get around it can.
"""

from __future__ import annotations

import contextlib
import contextvars
import json
import os
import re
import time
from collections.abc import Callable
from pathlib import Path

from . import config, ui

# What the user can allow (wjtest agent allow NAME), and what it lets an agent do.
PERMISSIONS = {
    "others": "stop and delete VMs, containers, images, runs, layers and pack repositories it didn't make",
    "change": "change machines, images, environments, aliases, recipes and settings it didn't make",
    "keep": "keep VMs with no time limit, extend their time, start kept VMs and kept Android devices",
    "screen": "use this computer's own screen, physical machines and phones",
    "admin": "sharing, nodes, pairing, services, physical machines' setup, joining phones, wjtest --local",
}
MAX_VMS, MAX_HOURS = 3, 2.0
MAX_CONTAINERS = 3
KEEP_DAYS = 60                     # how long what an agent made is remembered


class NotAllowed(ui.Fatal):
    code = ui.REFUSED


# ---- who -------------------------------------------------------------------------------------------

def current(env: dict | None = None) -> str:
    """The agent this command runs for ("" for a person): WJTEST_AGENT, else the agent programs
    known by what they set. WJTEST_AGENT=off: nobody's. With the session, so two sessions of one
    program don't take each other's VMs for their own: the program's own id for it where it sets
    one, else (this process's own environment) the agent program's process above this one."""
    e = os.environ if env is None else env
    if w := (e.get("WJTEST_AGENT") or "").strip():
        return "" if w.lower() in ("off", "0", "no", "none") else _clean(w)

    def named(name: str, session: str = "") -> str:
        if not session and env is None:
            session = program_session()
        return _clean(name + (f":{session[-8:]}" if session else ""))
    if e.get("CLAUDECODE"):
        return named("claude-code", (e.get("CLAUDE_CODE_SESSION_ID") or "")[:8])
    for var, name in MARKERS:
        if e.get(var):
            return named(name, e[var] if var in SESSION_VARS else "")
    # AI_AGENT, the shared convention (claude-code_2-1-341_agent, goose@1.2.3): its name, not its
    # version, so what it made stays its own across an update. A falsy one says nothing. AGENT
    # (another proposal's) only when it names an agent program: the word is too common for more.
    for var in ("AI_AGENT", "AGENT"):
        v = (e.get(var) or "").strip()
        if v and v.lower() not in ("0", "false", "no", "off", "none"):
            name = (re.sub(r"[-.]v?\d[\w.-]*$", "", re.split(r"[_@\s]", v)[0]) or v).lower()
            if var == "AI_AGENT" or name in KNOWN:
                return named(name)
    return ""


# Agent programs by what they set in their commands' environment, most telling first; those in
# SESSION_VARS name the session too (two sessions don't take each other's things for their own).
MARKERS = (("CODEX_THREAD_ID", "codex"), ("CODEX_SANDBOX", "codex"), ("CODEX_CI", "codex"),
           ("COPILOT_AGENT_SESSION_ID", "copilot"), ("COPILOT_AGENT", "copilot"), ("COPILOT_CLI", "copilot"),
           ("GEMINI_CLI", "gemini-cli"), ("CURSOR_AGENT", "cursor"), ("OPENCODE", "opencode"))
SESSION_VARS = ("CODEX_THREAD_ID", "COPILOT_AGENT_SESSION_ID")
AGENT_VARS = ("WJTEST_AGENT", "CLAUDECODE", "CLAUDE_CODE_SESSION_ID", *dict(MARKERS), "AI_AGENT")
# Names AGENT is taken as an agent's by (AI_AGENT: any name).
KNOWN = {"claude-code", "claude", "codex", "copilot", "gemini-cli", "gemini", "cursor", "opencode", "goose", "amp",
         "aider", "cline", "roo", "kilo", "windsurf", "kiro", "junie", "augment", "qwen-code", "crush", "devin", "jules",
         "warp", "zed"}
# What stands between an agent program and this command: shells and launchers, passed over.
_BETWEEN = {"sh", "bash", "zsh", "dash", "fish", "ksh", "mksh", "tcsh", "csh", "env", "timeout", "nohup", "stdbuf",
            "script", "nice", "ionice", "time", "xargs", "uv", "uvx", "pipx", "pwsh", "powershell", "cmd", "cmd.exe"}


def program_process() -> tuple[int, str] | None:
    """The process above this one that isn't a shell, a launcher or wjtest (the agent program, as
    it runs commands): (its pid, its start time as _proc gives it), None when it can't be told."""
    import sys
    try:
        pid = os.getppid()
        for _ in range(12):
            if pid <= 1:
                return None
            got = _proc(pid, sys.platform)
            if not got:
                return None
            ppid, start, comm, cmdline = got
            base = os.path.basename(comm).lower()
            if base not in _BETWEEN and "wjtest" not in cmdline:
                return pid, start
            pid = ppid
    except Exception:  # noqa: BLE001 - a program it can't tell
        return None
    return None


def program_session() -> str:
    """An id of the agent program's process (program_process: its pid and start time), "" when
    it can't be told."""
    import hashlib
    p = program_process()
    return hashlib.sha256(f"{p[0]}:{p[1]}".encode()).hexdigest()[:8] if p else ""


def process_info(pid: int, start: str) -> dict | None:
    """An agent program's process, read by wjtestd (this computer's, the same user's): {cwd: the
    folder it was started in (and works in), cmdline, started: when (epoch seconds, or 0)}; None
    when that process isn't there any more (gone, or its pid is another process's now)."""
    import sys
    try:
        got = _proc(pid, sys.platform)
    except (OSError, ValueError, IndexError):
        return None
    if not got or got[1] != start:
        return None
    out = {"cwd": "", "cmdline": got[3].strip()[:300], "started": 0.0}
    if sys.platform.startswith("linux"):
        with contextlib.suppress(OSError):
            out["cwd"] = os.readlink(f"/proc/{pid}/cwd")
        with contextlib.suppress(OSError, ValueError):
            btime = next(float(ln.split()[1]) for ln in Path("/proc/stat").read_text().splitlines() if ln.startswith("btime "))
            out["started"] = btime + int(start) / os.sysconf("SC_CLK_TCK")
    elif sys.platform == "darwin":
        import subprocess
        import time
        with contextlib.suppress(OSError, subprocess.SubprocessError):
            r = subprocess.run(["lsof", "-a", "-p", str(pid), "-d", "cwd", "-Fn"], capture_output=True, text=True, timeout=5)
            out["cwd"] = next((ln[1:] for ln in r.stdout.splitlines() if ln.startswith("n")), "")
        with contextlib.suppress(ValueError):
            out["started"] = time.mktime(time.strptime(start, "%a %b %d %H:%M:%S %Y"))
    return out


def _proc(pid: int, platform: str) -> tuple[int, str, str, str] | None:
    """(parent pid, start time, program, command line) of a process, or None."""
    if platform.startswith("linux"):
        stat = Path(f"/proc/{pid}/stat").read_text()
        comm = stat[stat.index("(") + 1:stat.rindex(")")]
        fields = stat[stat.rindex(")") + 2:].split()
        cmdline = Path(f"/proc/{pid}/cmdline").read_bytes().replace(b"\0", b" ").decode(errors="replace")
        return int(fields[1]), fields[19], comm, cmdline
    if platform == "darwin":
        import subprocess
        r = subprocess.run(["ps", "-o", "ppid=,lstart=,comm=", "-p", str(pid)], capture_output=True, text=True, timeout=5)
        a = subprocess.run(["ps", "-o", "args=", "-p", str(pid)], capture_output=True, text=True, timeout=5)
        parts = r.stdout.split()
        if r.returncode != 0 or len(parts) < 7:
            return None
        return int(parts[0]), " ".join(parts[1:6]), " ".join(parts[6:]), a.stdout.strip()
    return None


def _clean(s: str) -> str:
    return re.sub(r"[^A-Za-z0-9._:@/-]+", "-", s)[:60]


def forget_environment(env) -> None:
    """wjtestd isn't an agent's, whoever started it."""
    for k in AGENT_VARS:
        env.pop(k, None)


# ---- settings and what was made (config.toml's [agents]; state/agents.json) -----------------------

def _number(v, default: float, low: float) -> float:
    try:
        return max(low, float(v))
    except (TypeError, ValueError):
        return default


def limits() -> tuple[int, float]:
    """(VMs at once, hours each)."""
    c = config.settings("agents")
    return int(_number(c.get("max_vms"), MAX_VMS, 0)), _number(c.get("max_hours"), MAX_HOURS, 0.05)


def container_limit() -> int:
    return int(_number(config.settings("agents").get("max_containers"), MAX_CONTAINERS, 0))


def _file(layout: config.Layout) -> Path:
    return layout.state / "agents.json"


def load(layout: config.Layout) -> dict:
    with contextlib.suppress(OSError, ValueError):
        d = json.loads(_file(layout).read_text())
        if isinstance(d, dict):
            return d
    return {}


@contextlib.contextmanager
def _change(layout: config.Layout):
    with config.locked():
        d = load(layout)
        yield d
        layout.state.mkdir(parents=True, exist_ok=True)
        tmp = _file(layout).with_suffix(".tmp")
        tmp.write_text(json.dumps(d, indent=1))
        os.replace(tmp, _file(layout))


def made(layout: config.Layout, agent: str, *keys: str) -> None:
    """An agent made these: vm:<ref>, machine:<name>, container:<name>, run:<id>, env:<name>..."""
    if not keys:
        return
    if not agent:                          # made by a person: no agent's, whatever had the name before
        return gone(layout, *keys)
    with _change(layout) as d:
        old = time.time() - KEEP_DAYS * 86400
        rows = {k: v for k, v in d.get("made", {}).items() if v.get("at", 0) > old}
        rows.update({k: {"agent": agent, "at": time.time()} for k in keys})
        d["made"] = rows


def made_container(layout: config.Layout, agent: str, name: str, cid: str) -> None:
    """A container an agent started: it goes when its time is up (expire_containers)."""
    made(layout, agent, f"container:{name}")
    if agent:
        with _change(layout) as d:
            row = d.get("made", {}).get(f"container:{name}")
            if row:
                row.update(id=cid, until=time.time() + limits()[1] * 3600)


def _container_ids(e: str) -> dict[str, str] | None:
    """{id: name} of every container, or None when the engine doesn't answer."""
    import subprocess
    try:
        r = subprocess.run([e, "ps", "-a", "--no-trunc", "--format", "{{.ID}} {{.Names}}"], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    return dict(ln.split(" ", 1) for ln in r.stdout.splitlines() if " " in ln) if r.returncode == 0 else None


def live_containers(layout: config.Layout, e: str, agent: str = "") -> list[dict]:
    """The containers agents (or one) started that are still there: {name, id, agent, until}."""
    there = _container_ids(e) or {}
    return [{"name": x["what"].removeprefix("container:"), **{k: x.get(k) for k in ("id", "agent", "until")}}
            for x in list_made(layout, agent) if x["what"].startswith("container:") and x.get("id") in there]


def check_container(layout: config.Layout, agent: str, e: str) -> None:
    """One more container for an agent: refused past its limit."""
    n, most = len(live_containers(layout, e, agent)), container_limit()
    if n >= most:
        raise ui.Busy(f"this agent has {n} container{'s' if n != 1 else ''} already, and {most} at once is its limit: stop one "
                      "(wjtest container ps; wjtest container stop <name>). The user can raise it: wjtest agent limits --containers N")


def check_group(layout: config.Layout, agent: str, e: str, name: str, count: int) -> None:
    """A group of `count` nodes for an agent, before any is started: each is a container of its
    own (on other computers too). A group of that name it has already is replaced: not counted."""
    from .run import groups
    most = container_limit()
    raise_it = "The user can raise it: wjtest agent limits --containers N"
    if count > most:
        raise NotAllowed(f"a group of {count} nodes is {count} containers, and {most} at once is this agent's limit. {raise_it}")
    n = sum(1 for x in live_containers(layout, e, agent) if not x["name"].startswith(f"wjtest-group-{name}-"))
    n += sum(len(p["nodes"]) for r in groups.records(layout) if r.get("agent") == agent and r["name"] != name
             for p in r["parts"] if p["at"] != groups.LOCAL)
    if n + count > most:
        raise ui.Busy(f"this agent has {n} container{'s' if n != 1 else ''} already, the group {name} needs {count}, and {most} "
                      f"at once is its limit: stop some (wjtest group down <name>; wjtest container stop <name>). {raise_it}")


def expire_containers(layout: config.Layout) -> list[str]:
    """Agents' containers past their time go, by their ids: another with the name stays."""
    import subprocess
    now = time.time()
    rows = [x for x in list_made(layout) if x["what"].startswith("container:") and x.get("id") and x.get("until", now) < now]
    if not rows or allowed(layout, "keep"):
        return []
    from . import util
    e = util.engine()
    there = _container_ids(e) if e else None
    if there is None:
        return []
    out = []
    for x in rows:
        if x["id"] in there:
            if subprocess.run([e, "rm", "-f", x["id"]], capture_output=True, timeout=60).returncode != 0:
                continue
            out.append(there[x["id"]])
        gone(layout, x["what"])
    return out


def gone(layout: config.Layout, *keys: str) -> None:
    """Deleted: the next thing with that name isn't the agent's by it."""
    if not set(keys) & set(load(layout).get("made", {})):
        return
    with _change(layout) as d:
        for k in keys:
            d.get("made", {}).pop(k, None)


def owns(layout: config.Layout, agent: str, key: str) -> bool:
    return bool(agent) and load(layout).get("made", {}).get(key, {}).get("agent") == agent


def list_made(layout: config.Layout, agent: str = "") -> list[dict]:
    return [{"what": k, **v} for k, v in sorted(load(layout).get("made", {}).items())
            if not agent or v.get("agent") == agent]


# The time-limited allowances this process's checks relied on: {permission: when it ends}. A
# command's JSON result tells the agent (allowed_for), so it can warn the user before it ends.
RELIED: dict[str, float] = {}
WARN_S = 5 * 60                    # an allowance about to end: the user and the agent are told


# ---- the lab: a node follows the allowances of the computer with control of it ---------------------
# That computer's daemon sends what it allows with each request of an agent's it forwards
# (X-Wjtest-Allowed); the node uses that, not its own, for the agent's requests from it ([agents]
# lab = "own" on the node: its own, always). GIVEN: the allowances in force for the request under
# way ({permission: until, None for always}), None: this computer's own.
GIVEN: contextvars.ContextVar[dict | None] = contextvars.ContextVar("wjtest_agents_given", default=None)
# What each agent from a controlling computer was last sent with: its jobs here ask this daemon as
# that agent, and get the same. {agent: (allowances, when)}; 'always' holds LAB_ALWAYS_S from then.
LAB: dict[str, tuple[dict, float]] = {}
LAB_ALWAYS_S = 3600
ALLOWED_HEADER = "X-Wjtest-Allowed"


def lab_mode() -> str:
    """controller (a computer with control of this one decides for its agents) or own."""
    return "own" if str(config.settings("agents").get("lab", "controller")).strip().lower() == "own" else "controller"


def given_header(layout: config.Layout) -> str:
    """What this computer allows its agents now, for a node: 'change=1765400000,screen=always'."""
    return ",".join(f"{a['perm']}={'always' if a['always'] else int(a['until'])}"
                    for a in allowances(layout) if a["always"] or a["until"])


def parse_given(text: str) -> dict:
    out: dict = {}
    for part in (text or "").split(","):
        k, _, v = part.strip().partition("=")
        if k in PERMISSIONS:
            if v == "always":
                out[k] = None
            else:
                with contextlib.suppress(ValueError):
                    out[k] = float(v)
    return out


def lab_given(agent: str) -> dict | None:
    """The allowances last sent for an agent of a controlling computer (its jobs here), or None."""
    got = LAB.get(agent)
    if not got:
        return None
    given, seen = got
    now = time.time()
    return {k: v for k, v in given.items() if (v is None and now - seen < LAB_ALWAYS_S) or (v is not None and v > now)}


def allowed(layout: config.Layout, perm: str) -> bool:
    given = GIVEN.get()
    if given is not None:
        if perm not in given:
            return False
        until = given[perm]
        if until is None:
            return True
        if until > time.time():
            RELIED[perm] = until
            return True
        return False
    c = config.settings("agents").get("allow")
    if perm in (c if isinstance(c, list) else []):
        return True
    until = float(load(layout).get("grants", {}).get(perm, 0))
    if until > time.time():
        RELIED[perm] = until
        return True
    return False


def relied_on() -> dict[str, int]:
    """{permission: seconds left} of the time-limited allowances this command needed."""
    now = time.time()
    return {k: max(0, int(v - now)) for k, v in RELIED.items()}


def allowances(layout: config.Layout) -> list[dict]:
    """Every permission and what's allowed now: {perm, what, always, until (a time, or None)}."""
    c = config.settings("agents").get("allow")
    always = set(c if isinstance(c, list) else [])
    grants, now = load(layout).get("grants", {}), time.time()
    return [{"perm": p, "what": w, "always": p in always,
             "until": float(grants[p]) if p not in always and float(grants.get(p, 0)) > now else None}
            for p, w in PERMISSIONS.items()]


def set_allowance(layout: config.Layout, perm: str, seconds: float | None, *, add: bool = False) -> dict:
    """The user allows `perm` for every agent: for `seconds` from now (add: on top of what's left),
    or with None until they take it back. A time replaces 'always'. Returns its allowances() row."""
    if perm not in PERMISSIONS:
        raise KeyError(perm)
    if seconds is None:
        allow(layout, perm, None)
    else:
        have = config.settings("agents").get("allow")
        if isinstance(have, list) and perm in have:
            config.set_setting("agents", "allow", [x for x in have if x != perm] or None)
        with _change(layout) as d:
            g = d.setdefault("grants", {})
            now = time.time()
            g[perm] = (max(now, float(g.get(perm, 0))) if add else now) + seconds
            d.setdefault("warned", {}).pop(perm, None)
    return next(x for x in allowances(layout) if x["perm"] == perm)


def expiring(layout: config.Layout) -> tuple[list[dict], list[str]]:
    """For wjtestd's timer: the allowances ending within WARN_S not yet warned about (each once),
    and those that just ended (forgotten here). ([{perm, what, left}], [perm])."""
    d0, now = load(layout), time.time()
    grants, warned = d0.get("grants", {}), d0.get("warned", {})
    soon = [p for p, t in grants.items() if now < float(t) <= now + WARN_S and warned.get(p) != t]
    ended = [p for p, t in grants.items() if float(t) <= now]
    if not soon and not ended:
        return [], []
    with _change(layout) as d:
        g, w = d.setdefault("grants", {}), d.setdefault("warned", {})
        for p in soon:
            w[p] = g.get(p)
        for p in ended:
            if float(g.get(p, now + 1)) <= now:
                g.pop(p, None)
                w.pop(p, None)
    return [{"perm": p, "what": PERMISSIONS.get(p, p), "left": int(float(grants[p]) - now)} for p in soon], ended


def permissions(layout: config.Layout) -> dict:
    """{name: True (always), seconds left, or False}."""
    c = config.settings("agents").get("allow")
    always = c if isinstance(c, list) else []
    left = {k: float(v) - time.time() for k, v in load(layout).get("grants", {}).items()}
    return {p: True if p in always else int(left[p]) if left.get(p, 0) > 0 else False for p in PERMISSIONS}


def allow(layout: config.Layout, perm: str, seconds: float | None) -> None:
    if perm not in PERMISSIONS:
        ui.die(f"no permission {perm} (there are: {', '.join(PERMISSIONS)})")
    if seconds:
        with _change(layout) as d:
            d.setdefault("grants", {})[perm] = time.time() + seconds
        return
    have = config.settings("agents").get("allow")
    config.set_setting("agents", "allow", sorted({*(have if isinstance(have, list) else []), perm}))


def deny(layout: config.Layout, perm: str) -> None:
    if perm not in PERMISSIONS:
        ui.die(f"no permission {perm} (there are: {', '.join(PERMISSIONS)})")
    have = config.settings("agents").get("allow")
    if isinstance(have, list) and perm in have:
        config.set_setting("agents", "allow", [x for x in have if x != perm] or None)
    with _change(layout) as d:
        d.get("grants", {}).pop(perm, None)
        d.get("warned", {}).pop(perm, None)


def refuse(agent: str, perm: str, why: str, layout: config.Layout | None = None) -> NotAllowed:
    """The refusal, and a request for the user (the UI's Agents page and the tray show it; one
    click there allows it for GRANT_MIN minutes): wjtest agent wait <id> waits for their answer.
    For an agent of a computer with control of this one (GIVEN): no request here; that computer
    asks its user (the refusal says what, for it to)."""
    if GIVEN.get() is not None:
        e = NotAllowed(f"{why}: not allowed for an AI agent ({agent.split(':')[0]}). The user allows it on the computer "
                       f"the agent works from (its AI agents page, its tray, or there: wjtest agent allow {perm})")
        e.request, e.perm, e.why = "", perm, why
        return e
    rid = ""
    with contextlib.suppress(Exception):           # a refusal still, whatever happens to the request
        rid = ask(layout or config.Layout(), agent, perm, why)
    asked = (f" Asked the user (request {rid}); wait for their answer: wjtest agent wait {rid}. Or they allow it "
             f"in their own terminal: wjtest agent allow {perm} --for 30m") if rid else \
        f" Ask the user; they can allow it in their own terminal: wjtest agent allow {perm} --for 30m"
    e = NotAllowed(f"{why}: not allowed for an AI agent ({agent.split(':')[0]}).{asked}")
    e.request = rid
    return e


# ---- requests: an agent asks, the user answers (never another agent) ---------------------------------
GRANT_MIN = 30             # what one click allows
ASK_MIN = 30               # how long a request waits for an answer
REQUEST = re.compile(r"\(request (q-[0-9a-f]{8})\)")


def ask(layout: config.Layout, agent: str, perm: str, why: str) -> str:
    """A request for the user to allow `perm` (the one still waiting for this agent and
    permission, if there is one): its id."""
    now = time.time()
    with _change(layout) as d:
        reqs = d.setdefault("requests", {})
        for k in [k for k, r in reqs.items() if r["t"] < now - 86400]:
            del reqs[k]                             # answered or not, a day later they go
        for k, r in reqs.items():
            if r["agent"] == agent and r["perm"] == perm and r["state"] == "pending" and r["t"] > now - ASK_MIN * 60:
                r["why"] = why
                return k
        rid = "q-" + os.urandom(4).hex()
        reqs[rid] = {"agent": agent, "perm": perm, "why": why, "t": now, "state": "pending"}
    return rid


def requests(layout: config.Layout, pending: bool = True) -> list[dict]:
    """Requests (only those waiting), newest first: {id, agent, perm, what, why, t, state}."""
    now, out = time.time(), []
    for k, r in load(layout).get("requests", {}).items():
        state = "expired" if r["state"] == "pending" and r["t"] < now - ASK_MIN * 60 else r["state"]
        if pending and state != "pending":
            continue
        out.append({"id": k, **r, "state": state, "what": PERMISSIONS.get(r["perm"], r["perm"])})
    return sorted(out, key=lambda r: -r["t"])


def request(layout: config.Layout, rid: str) -> dict | None:
    return next((r for r in requests(layout, pending=False) if r["id"] == rid), None)


def answer(layout: config.Layout, rid: str, grant: bool, minutes: float | None = GRANT_MIN) -> dict:
    """The user's answer: allowed (for `minutes`, None: until they take it back) or not. Raises
    KeyError for no such request."""
    r = request(layout, rid)
    if not r:
        raise KeyError(rid)
    if grant:
        set_allowance(layout, r["perm"], None if minutes is None else minutes * 60)
    with _change(layout) as d:
        x = d.get("requests", {}).get(rid)
        if x:
            x.update(state="granted" if grant else "denied", answered=time.time(),
                     **({"until": None if minutes is None else time.time() + minutes * 60} if grant else {}))
    return request(layout, rid) or r


# ---- rules: commands -------------------------------------------------------------------------------
# A command's needs: a list of (permission, key, why). It needs the permission unless the agent made
# `key` ("" for something nobody makes). Empty: free.

Need = tuple[str, str, str]

READS = {
    "runs": {"list", "show", "log", "recipes", "again", "commit"}, "job": None, "jobs": None, "leases": None,
    "machine": {"available", "list", "show", "aliases"}, "blueprint": {"list", "show", "preview", "copy", "export",
                                                                       "updates", "verify"},
    "layer": {"list"}, "disk": None, "image": {"list"}, "targets": None, "where": None, "report": None,
    "storage": None, "hostenv": {"list", "build", "run"}, "node": {"list"}, "share": {"status"}, "lan": {"status"}, "screen": {"status"},
    "daemon": {"status", "run", "start"}, "service": {"status"}, "agent": None, "agent-info": None, "mcp": None, "id": None,
    "registry": {"status", "start"}, "physical": {"list"}, "progress": None, "relay": None, "guest-progress": None,
    "run": None, "test": None, "task": None, "deploy": None, "check": None, "prepare": None, "ssh": None, "cp": None,
    "open": None, "shell": None, "term": None, "lease": None, "shot": None, "click": None, "type": None, "key": None,
    "windows": None, "elements": None, "find": None, "compare": None, "wait": None, "background-run": None,
    "help": None, "version": None, "--version": None,
}
# Commands whose first word after it names a VM (or a machine) they use.
ON_A_REF = ("lease", "ssh", "deploy", "open", "shot", "click", "type", "key", "relay", "shell", "windows", "elements", "find", "wait")


def _words(argv: list[str]) -> list[str]:
    return [a for a in argv if not a.startswith("-")]


def _option(argv: list[str], name: str) -> str:
    """An option's value (--name V or --name=V), among wjtest's own words (before --)."""
    end = argv.index("--") if "--" in argv else len(argv)
    for i, a in enumerate(argv[:end]):
        if a == name and i + 1 < end:
            return argv[i + 1]
        if a.startswith(name + "="):
            return a[len(name) + 1:]
    return ""


def _machine(ref: str) -> str:
    """A ref's machine, aliases followed ("" for another computer's)."""
    from .catalog import aliases, guests
    with contextlib.suppress(Exception):
        return aliases.resolve(guests.split_ref(ref.removeprefix("vm:"))[0], "vm")
    return ref


def vm_key(ref: str) -> str:
    ref = ref.removeprefix("vm:").removesuffix("/default")
    name, _, rest = ref.partition("/")
    return f"vm:{_machine(name)}" + (f"/{rest}" if rest else "")


def is_physical(ref: str) -> bool:
    from .catalog import machines
    with contextlib.suppress(Exception):
        return machines.is_physical(_machine(ref))
    return False


# ---- Android devices and phones -------------------------------------------------------------------
# An emulator an agent started is its own: it uses it freely, and stops it. A phone is real
# hardware, as a physical machine is: using one needs screen; joining, changing and removing
# phones is the computer's setup (admin). A kept device keeps its state with no end (keep).

DEVICE_SUBS = ("up", "down", "shot", "tap", "swipe", "text", "key", "elements", "find", "install", "start", "stop",
               "log", "adb")
DEVICE_READS = ("shot", "elements", "log")          # and find, without --tap
PHONE_SETUP = ("add", "set", "remove", "pair")
LOCAL_DEVICE = re.compile(r"(?:android(?:-\d+)?(?::[a-z0-9-]+)?@)?host/([^/]+)")


def phone_of(ref: str) -> str:
    """The name of the phone joined to this computer that a ref or target names (host/<name or
    serial>, android[-NN]@host/<name>), or "": another computer's is that computer's to check."""
    m = LOCAL_DEVICE.fullmatch(ref)
    if not m:
        return ""
    from .mobile import phones
    with contextlib.suppress(Exception):
        if rec := phones.find(m.group(1)):
            return rec["name"]
    return ""


def hardware(ref: str) -> str:
    """What real hardware a ref names, in words ("the physical machine pc1", "the phone galaxy"),
    or ""."""
    if is_physical(ref):
        return f"the physical machine {ref}"
    if phone := phone_of(ref):
        return f"the phone {phone}"
    return ""


def android_needs(words: list[str], rest: list[str]) -> list[Need]:
    """What `wjtest android <words>` needs (rest: its options too)."""
    sub = words[0] if words else ""
    ref = words[1] if len(words) > 1 else ""
    if sub in PHONE_SETUP:
        return [("admin", "", f"android {sub}: joining, changing or removing a phone")]
    if sub in ("hold", "release"):
        return [("screen", "", f"holding the phone {ref}")]
    if sub == "kept" and ref == "forget" and len(words) > 2:
        return [("others", f"kept:{words[2]}", f"forgetting the kept device {words[2]}, which it didn't make")]
    if sub == "lease":
        kept = _option(rest, "--kept")
        return [("keep", "", f"a kept device ({kept}): its state kept, with no end")] if kept else []
    if sub not in DEVICE_SUBS or not ref or ref == "host":
        return []
    if phone := phone_of(ref):
        return [("screen", "", f"using the phone {phone}")]
    m = LOCAL_DEVICE.fullmatch(ref)
    if not m:
        return []                       # a VM's device, or another computer's: checked there
    key = f"device:{m.group(1)}"
    if sub == "down":
        return [("others", key, f"stopping the device {ref}, which it didn't start")]
    if sub in DEVICE_READS or sub == "find" and "--tap" not in rest:
        return []
    return [("others", key, f"using the device {ref}, which it didn't start")]


def owns_device(layout: config.Layout, agent: str, key: str, leases: list[dict]) -> bool:
    """Whether the agent started the device (device:<serial>) or made the kept device
    (kept:<name>) that key names. leases: the daemon's leases ({info}), whose client was the agent."""
    kind, _, name = key.partition(":")
    if not agent or kind not in ("device", "kept"):
        return False
    from .mobile import android
    mine = [x.get("info") or {} for x in leases if ((x.get("info") or {}).get("client") or {}).get("agent") == agent]
    if kind == "device":
        with contextlib.suppress(Exception):
            if (android.host_device(name, layout) or {}).get("holder") == agent:
                return True
        return any(x.get("serial") == name for x in mine)
    with contextlib.suppress(Exception):
        if any(k["name"] == name and k.get("owner") == agent for k in android.kept_devices(layout)):
            return True
    return owns(layout, agent, key)                 # one it made (devicelease.ask), not one it only started


def _daemon_leases(layout: config.Layout) -> list[dict]:
    """This computer's daemon's leases, for the command line's own check ([] without one)."""
    from .client import Client
    with contextlib.suppress(Exception):
        c = Client(layout)
        if c.alive():
            return c.request("GET", "/leases", timeout=10)
    return []


def needs(argv: list[str]) -> list[Need]:
    """What a command needs an agent to have been allowed."""
    if not argv or {"-h", "--help"} & set(argv[1:2]):
        return []
    if "--local" in argv[:1]:
        return [("admin", "", "running without wjtestd, its holds and its limits (--local)")]
    cmd, rest = argv[0], argv[1:]
    words = _words(rest)
    sub = words[0] if words else ""
    out: list[Need] = []
    if "--force" in rest and cmd not in ("prepare",) and cmd + sub != "vmtools":
        out.append(("others", "", "--force, over whoever holds it"))
    if cmd == "android":
        return [*out, *android_needs(words, rest)]
    if cmd == "alias":
        if sub in ("set", "rm", "remove") and len(words) > 1:
            from .catalog import aliases
            there = {**aliases.table(), **aliases.layer_aliases()}
            if sub != "set" or words[1] in there:
                out.append(("change", f"alias:{words[1]}", f"changing the alias {words[1]}"))
        return out
    if cmd == "env":
        from .containers import envs
        have = envs.user_envs()
        if sub in ("set", "on", "rename") and len(words) > 1 and words[1] in have:
            out.append(("change", f"env:{words[1]}", f"changing the environment {words[1]}"))
        elif sub in ("off", "rm", "remove") and len(words) > 1:
            out.append(("others", f"env:{words[1]}", f"removing the environment {words[1]}"))
        return out
    if cmd == "vm":
        ref = words[1] if len(words) > 1 else ""
        m = f"machine:{_machine(ref)}"
        if ref and is_physical(ref):
            out.append(("screen", "", f"using the physical machine {ref}"))
        if sub in ("down", "kill", "reset", "suspend", "discard", "forget-state", "save-layer", "checkpoint"):
            out.append(("others", vm_key(ref), f"vm {sub} of {ref}, which it didn't start"))
        elif sub == "keep":
            if words[2:3] != ["off"]:
                out.append(("keep", "", f"keeping {ref}"))
            else:
                out.append(("others", vm_key(ref), f"changing {ref}, which it didn't start"))
        elif sub == "up" and "--keep" in rest:
            out.append(("keep", "", f"keeping {ref}"))
        elif sub == "rm":
            out.append(("others", m, f"deleting {ref}, which it didn't make"))
        elif sub in ("update", "setup", "bootstrap", "session", "make-current", "appearance", "tools-update"):
            out.append(("change", m, f"changing {ref}, which it didn't make"))
        elif sub == "port" and words[2:3] and words[2] != "list":
            out.append(("admin" if words[2] == "network" else "change", "", f"opening {ref}'s ports on this computer"))
        elif sub == "tools" and "--rebuild" in rest:
            # An environment's layer replaced (and the old one removed when nothing uses it).
            at = rest[rest.index("--rebuild") + 1] if rest.index("--rebuild") + 1 < len(rest) else ""
            out.append(("change", f"machine:{_machine(at.partition('/')[0])}", f"rebuilding the layer {at}, which it didn't make"))
        return out
    if cmd == "machine" and sub in ("remove", "rm"):
        n = words[1] if len(words) > 1 else ""
        return [*out, ("others", f"machine:{_machine(n)}", f"removing the machine {n}, which it didn't make")]
    if cmd == "machine" and sub in ("add",):
        return out
    if cmd == "container":
        t = words[1] if len(words) > 1 else ""
        if sub == "stop":
            return [*out, *[("others", f"container:{w.removeprefix('container:')}", f"stopping the container {w}, which it didn't make") for w in words[1:]]]
        if sub in ("build", "list", "ps", "tree", "save", "aliases") or sub == "tools" and not {"--rm", "--rebuild", "--update"} & set(rest):
            return out
        if sub == "port":
            return [*out, *([("admin" if words[2] == "network" else "change", "", f"opening {t}'s ports on this computer")]
                            if words[2:3] and words[2] != "list" else [])]
        perm = "others" if sub in ("rm", "rm-image") or "--rm" in rest else "change"
        # Only the whole of a target it built; never one of its versions.
        return [*out, (perm, f"image:{t}" if sub in ("rm", "setup", "update") and t else "", f"container {sub} {t}".strip() + ", which it didn't make")]
    if cmd in ("group", "network"):
        name = words[1].partition("/")[0] if len(words) > 1 else ""
        if sub in ("", "ps", "logs", "up", "test"):
            return out                  # up and test: over one it didn't start, or onto another's network, run/ asks
        if sub == "down" and "--all" in rest:
            return [*out, ("others", "", f"removing every {cmd}")]
        return [*out, ("others", f"{cmd}:{name}", f"{cmd} {sub} of {name}, which it didn't start")]
    if cmd == "layer":
        key = f"layer:{_machine(words[1])}/{words[2]}" if len(words) > 2 else ""
        if sub == "list" or not sub:
            return out
        return [*out, ("others" if sub == "rm" else "change", key, f"layer {sub} {' '.join(words[1:3])}, which it didn't make")]
    if cmd == "image":
        if sub in ("list", "") or sub == "gc" and "--dry-run" in rest:
            return out
        return [*out, (("admin", "", "copying an image to a node") if sub == "push"
                       else ("admin", "", "copying an image from a node") if sub == "pull" else ("others", "", f"image {sub}"))]
    if cmd == "copy":
        return [*out, ("admin", "", "copying between computers")]
    if cmd == "runs" and sub in ("stop", "rm", "discard"):
        rid = words[1] if len(words) > 1 else ""
        return [*out, ("others", f"run:{rid}", f"runs {sub} {rid}, which it didn't start")]
    if cmd in ("release", "extend"):
        ref = words[0] if words else ""
        return [*out, ("keep", "", "extending a lease") if cmd == "extend" else ("others", f"lease:{ref}", f"releasing {ref}, which it didn't lease")]
    if cmd == "cancel":
        return [*out, ("others", f"{'bg' if sub.startswith('b-') else 'job'}:{sub}", f"cancelling {sub}, which it didn't start")]
    if cmd == "clean":
        return [*out, ("others", "", "deleting wjtest's downloads")]
    if cmd == "recipes" and sub in ("remove", "rm"):
        return [*out, *[("others", f"recipe-repo:{n}", f"removing the pack repository {n}, which it didn't add") for n in words[1:]]]
    if cmd == "run" and (name := _option(rest, "--save")):
        from .run import recipes
        if recipes.find(name):
            out.append(("change", f"recipe:{name}", f"saving over the recipe {name}, which it didn't make"))
    if cmd == "blueprint" and sub == "delete":
        return [*out, ("others", "", f"deleting the blueprint {' '.join(words[1:2])}")]
    if cmd == "blueprint" and sub in ("save", "import"):
        return [*out, ("change", "", f"blueprint {sub}")]
    if cmd == "locations":
        return [*out, ("change", "", "changing the preferred order")] if sub == "order" else out
    if cmd == "ui" and "--sign-out" in rest:
        return [*out, ("admin", "", "ending every browser's session")]
    if cmd == "ui" and "--print" in rest:
        return out                      # a link to its own session, held to its rules (uisession.py)
    if cmd in ("ui", "tray", "widget"):
        return [*out, ("screen", "", f"opening {'wjtest' if cmd == 'ui' else 'the ' + cmd} on this computer's screen")]
    if cmd == "physical" and sub in ("test",):
        return [*out, ("screen", "", "using a physical machine")]
    if cmd == "doctor":
        return [*out, ("admin", "", "installing an engine")] if sub == "install" else out
    if cmd == "agent":
        return out                      # agentcmds refuses by itself
    if cmd in READS:
        subs = READS[cmd]
        if subs is None or not sub or sub in subs or subs & set(rest):
            refs = words[:1] if cmd in ("ssh", "type") else words      # an option's value may stand before it
            if cmd in ON_A_REF and (real := [x for w in refs if (x := hardware(w))]):
                out.append(("screen", "", f"using {real[0]}"))
            if cmd in ("test", "check", "task", "cp", "prepare") and any(hardware(w.split(":", 1)[0]) for w in words if "." not in w):
                out.append(("screen", "", "using a physical machine or a phone"))
            if cmd == "run":
                on = [x for i, a in enumerate(rest) for x in ((rest[i + 1] if a == "--on" and i + 1 < len(rest) else
                                                              a[5:] if a.startswith("--on=") else "").split(","))]
                if any(x and x != "host" and hardware(x) for x in on):
                    out.append(("screen", "", "using a physical machine or a phone"))
            return out
        return [*out, ("admin" if cmd in ("node", "share", "lan", "daemon", "service", "physical", "registry", "screen") else "change",
                       "", f"{cmd} {sub}")]
    if cmd in ADMIN:
        return [*out, ("admin", "", f"wjtest {cmd}")]
    return out                          # no such command: its usage


ADMIN = {"paired", "settings", "cert", "pair", "dev", "node", "service"}
# Kept by wjtestd, which knows whose they are: the command line leaves these to it.
DAEMON_KEYS = ("vm:", "run:", "lease:", "job:")


def check(argv: list[str], layout: config.Layout, agent: str, own: Callable[[str], bool] | None = None) -> None:
    """Raises NotAllowed when an agent may not run this. own(key): whether it made that (in
    wjtestd); from the command line, what wjtestd keeps is left to its own check."""
    if not agent:
        return
    mine = own or (lambda key: key.startswith(DAEMON_KEYS) or owns(layout, agent, key)
                   or key.startswith(("device:", "kept:")) and owns_device(layout, agent, key, _daemon_leases(layout)))
    for perm, key, why in needs(argv):
        if not (key and mine(key)) and not allowed(layout, perm):
            raise refuse(agent, perm, why, layout)


def record(argv: list[str], layout: config.Layout, agent: str) -> None:
    """What a command that just worked made (or deleted)."""
    if not agent:
        return
    words = _words(argv[1:])
    cmd, sub, name = argv[0], words[0] if words else "", words[1] if len(words) > 1 else ""
    if cmd == "env" and sub == "set" or cmd == "alias" and sub == "set":
        made(layout, agent, f"{cmd}:{name}")
    elif cmd == "env" and sub == "rename" and len(words) > 2:
        made(layout, agent, f"env:{words[2]}")
        gone(layout, f"env:{name}")
    elif cmd in ("env", "alias") and sub in ("rm", "remove"):
        gone(layout, f"{cmd}:{name}")
    elif cmd == "recipes" and sub == "add" and argv[2:3]:
        from .run import recipes
        made(layout, agent, f"recipe-repo:{_option(argv, '--name') or recipes.repo_name(argv[2])}")
    elif cmd == "recipes" and sub in ("remove", "rm"):
        gone(layout, *[f"recipe-repo:{n}" for n in words[1:]])
    elif cmd == "run" and (saved := _option(argv[1:], "--save")):
        made(layout, agent, f"recipe:{saved}")


# ---- rules: wjtestd's requests ----------------------------------------------------------------------

FREE = [                                # (methods, path) an agent may always send; its own checks follow there
    ("POST", r"/leases"), ("POST", r"/leases/[^/]+/(heartbeat|touch|unbind)"), ("POST", r"/jobs"), ("POST", r"/runs"),
    ("POST", r"/runs/(start|detect)"), ("POST", r"/runs/[^/]+/again"), ("POST", r"/recipes/[^/]+/run"),
    ("POST", r"/blueprints/(preview|inspect|container-source|custom|source|import)"),
    ("POST", r"/blueprints/[^/]+/(copy|updates|verify)"), ("POST", r"/machines"), ("POST", r"/machines/from-iso"),
    ("POST", r"/images/[^/]+/create"), ("POST", r"/containers/[^/]+/build"), ("POST", r"/containers/tools(/preview)?"),
    ("POST", r"/docker/run"), ("POST", r"/docker/containers/[^/]+/save"), ("POST", r"/instances/[^/]+"),
    ("POST", r"/instances/[^/]+/[^/]+/(progress|track|net/.*)"), ("POST", r"/uploads(/forward)?"), ("POST", r"/start"),
    ("POST", r"/disks/[^/]+/(diff|export)"), ("POST", r"/errors"), ("POST", r"/downloads/[^/]+/sha256"),
    ("POST", r"/recipes/[^/]+/preview"), ("POST", r"/runs/sequence"), ("POST", r"/start/staged"),
    ("POST", r"/ui/(code|ticket)"), ("POST", r"/(?:groups|networks)/[^/]+/[^/]+"),
]
OWN = [                                 # ... and these, on what it made itself
    ("DELETE", r"/leases/([^/]+)", "lease"), ("POST", r"/leases/([^/]+)/pair", "lease"), ("DELETE", r"/jobs/([^/]+)", "job"),
    ("PATCH", r"/runs/([^/]+)", "run"), ("POST", r"/runs/([^/]+)/(?:log|discard)", "run"), ("DELETE", r"/runs/([^/]+)", "run"),
    ("POST", r"/instances/([^/]+/[^/]+)/(?:start|stop|kill|reset|discard|suspend|forget-state|save-layer|checkpoint|tools|"
             r"tools/update|input|clipboard/(?:get|set))", "vm"),
    ("DELETE", r"/machines/([^/]+)", "machine"), ("DELETE", r"/images/([^/]+)", "machine"),
    ("PATCH", r"/machines/([^/]+)", "machine"), ("POST", r"/images/([^/]+)/(?:update|setup|make-current)", "machine"),
    ("POST", r"/containers/([^/]+)/(?:update|setup)", "image"), ("DELETE", r"/containers/([^/]+)", "image"),
    ("DELETE", r"/layers/([^/]+/[^/]+)", "layer"), ("PATCH", r"/layers/([^/]+/[^/]+)", "layer"),
    ("POST", r"/docker/containers/([^/]+)/(?:start|stop|restart|pause|unpause|input|clipboard/(?:get|set))", "container"),
    ("DELETE", r"/docker/containers/([^/]+)", "container"),
    ("PUT", r"/envs/([^/]+)", "env"), ("DELETE", r"/envs/([^/]+)", "env"), ("POST", r"/envs/([^/]+)/(?:places|rename)", "env"),
    ("DELETE", r"/envs/([^/]+)/places", "env"), ("PUT", r"/aliases/([^/]+)", "alias"), ("DELETE", r"/aliases/([^/]+)", "alias"),
    ("DELETE", r"/recipes/([^/]+)", "recipe"), ("DELETE", r"/networks/links/([^/]+)", "network"),
    ("PATCH", r"/networks/([^/]+)", "network"), ("DELETE", r"/networks/([^/]+)", "network"),
]
# Here or on a node (/nodes/<node>/host/terminal: a shell on that computer).
SCREEN_READS = re.compile(r"(?:/nodes/[^/]+)?/host/.*(vnc|shell|terminal|ws).*")


def check_request(method: str, path: str, layout: config.Layout, agent: str, own: Callable[[str], bool],
                  *, force: bool = False) -> None:
    """Raises NotAllowed for a request (its path after /api/v1) an agent may not send."""
    def need(perm: str, why: str) -> None:
        if not allowed(layout, perm):
            raise refuse(agent, perm, why, layout)
    if (m := re.fullmatch(r"/instances/([^/]+)/[^/]+/.+", path)) and is_physical(m.group(1)):
        need("screen", f"using the physical machine {m.group(1)}")
    if path.startswith(("/host-devices", "/phones")):
        return device_request(method, path, need, own)
    if method in ("GET", "HEAD"):
        if SCREEN_READS.fullmatch(path):
            need("screen", "this computer's own screen and terminal")
        return
    if re.fullmatch(r"(/nodes/[^/]+)?/instances/[^/]+/[^/]+/ports(/.*)?|/docker/containers/[^/]+/ports(/.*)?", path):
        # A way into a VM or a container from this computer; on its network, for everyone there.
        return need("admin" if path.endswith("/network") else "change", "opening a VM's or container's ports on this computer")
    m = re.fullmatch(r"/nodes/([^/]+)/(.*)", path)
    if m and not m.group(2).startswith("update"):
        if not re.match(r"(leases|instances|jobs|images|machines|layers|uploads|host-devices|groups)(/|$)", m.group(2)):
            need("admin", "changing another computer")
        return                           # what's asked of a node, the node checks itself
    if re.match(r"/agents(/|$)", path):
        # Answering requests, stopping agents: the user's only, whatever an agent is allowed.
        raise NotAllowed(f"that's the user's to do, not an AI agent's ({agent.split(':')[0]})")
    if force:
        need("others", "force, over whoever holds it")
    if any(method == a and re.fullmatch(b, path) for a, b in FREE):
        return
    if method == "POST" and re.fullmatch(r"/instances/[^/]+/[^/]+/keep|/leases/[^/]+/extend", path):
        return need("keep", "keeping a VM longer")
    if method == "PUT" and (m := re.fullmatch(r"/recipes/([^/]+)", path)):
        # A new recipe is free (and its own); saving over one is changing it.
        from .run import recipes
        if recipes.find(m.group(1)) and not own(f"recipe:{m.group(1)}"):
            need("change", f"saving over the recipe {m.group(1)}, which it didn't make")
        return
    for a, b, kind in OWN:
        if method == a and (m := re.fullmatch(b, path)):
            key = vm_key(m.group(1)) if kind == "vm" else f"{kind}:{m.group(1)}"
            if not own(key):
                what = "using the screen of" if path.endswith("/input") else \
                    "stopping or deleting" if method == "DELETE" or kind in ("vm", "container") else "changing"
                need("others" if method == "DELETE" or kind in ("vm", "container", "run", "lease", "job") else "change",
                     f"{what} {key.replace(':', ' ', 1)}, which it didn't make")
            return
    if re.match(r"/host/|/physical/", path):
        return need("screen", "this computer's own screen, or a physical machine")
    if method == "DELETE" or re.match(r"/(storage|docker/unused|docker/buildcache|images/gc)", path):
        return need("others", f"{method} {path}")
    if re.match(r"/(daemon|paired|sharing|lan|devices|identity|nodes|engines|widget|ui)(/|$)", path):
        return need("admin", f"{method} {path}")
    need("change", f"{method} {path}")


def device_request(method: str, path: str, need: Callable[[str, str], None], own: Callable[[str], bool]) -> None:
    """An agent's request about an Android device here (/host-devices...) or the phones joined
    here (/phones...): its own device freely; another's to stop or use needs others; a phone, screen;
    joining, changing or removing a phone, admin. A new device: its lease checks it (check_lease)."""
    if path.startswith("/phones"):
        if method not in ("GET", "HEAD"):
            need("admin", "joining, changing or removing a phone")
        return
    m = re.fullmatch(r"/host-devices(?:/kept/([^/]+)|/([^/]+)(/.*)?)?", path)
    if not m or not (m.group(1) or m.group(2)):
        return
    if m.group(1):
        if method == "DELETE" and not own(f"kept:{m.group(1)}"):
            need("others", f"forgetting the kept device {m.group(1)}, which it didn't make")
        return
    serial = m.group(2)
    if phone := phone_of(f"host/{serial}"):
        need("screen", f"using the phone {phone}")
        return
    if method in ("GET", "HEAD") or own(f"device:{serial}"):
        return
    need("others", f"{'stopping' if method == 'DELETE' and not m.group(3) else 'using'} the device host/{serial}, "
                   "which it didn't start")


def check_lease(layout: config.Layout, agent: str, target: str, kept: bool) -> float:
    """A VM (or a screen) for an agent: refused, or the seconds it may have it. How many it
    has at once isn't refused here: one more waits its turn (vm_limit, the daemon's leases)."""
    n, hours = limits()
    name = target.partition(":")[2]
    if not target.startswith("qemu:"):
        if target.startswith("host:") and not allowed(layout, "screen"):
            raise refuse(agent, "screen", "this computer's own screen", layout)
        if target.startswith("device:phone/") and not allowed(layout, "screen"):
            serial = target.partition("/")[2]
            raise refuse(agent, "screen", f"using the phone {phone_of(f'host/{serial}') or serial}", layout)
        return hours * 3600
    if is_physical(name) and not allowed(layout, "screen"):
        raise refuse(agent, "screen", f"using the physical machine {name}", layout)
    if kept and not allowed(layout, "keep"):
        raise refuse(agent, "keep", f"a VM with no time limit (lease one instead: wjtest lease {name})", layout)
    return hours * 3600


def vm_limit() -> int:
    """How many VMs an agent has at once: one more is queued until one of them ends."""
    return limits()[0]
