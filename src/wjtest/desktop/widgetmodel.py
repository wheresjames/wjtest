"""The widget without Qt: its settings, where it reads from, and what it
shows, as rows that widget.py paints. Standard library only, and only sysstat.py of wjtest's:
`wjtest physical widget` copies the three files onto machines that have no wjtest.

Sources, both read on each refresh:
    the daemon     this computer's wjtestd, over its Unix socket: GET /status (?lab=1)
    markers        ~/.local/share/wjtest/active/*.json: kept by the wjtestd of each computer
                   that tests this one over SSH (daemon/status.py); stale after 2 minutes
                   without being written (the file's time, by this machine's clock)
"""

from __future__ import annotations

import dataclasses
import http.client
import json
import os
import re
import socket
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

MARK_DIR = Path(".local/share/wjtest/active")
STALE_S = 120
WINDOWS = sys.platform == "win32"
MACOS = sys.platform == "darwin"
# Wayland: windows can't place themselves; a saved position means nothing there.
WAYLAND = sys.platform == "linux" and bool(os.environ.get("WAYLAND_DISPLAY")) and \
    os.environ.get("QT_QPA_PLATFORM", "").split(":")[0] not in ("xcb", "offscreen")

STACKINGS = ("top", "normal", "below")
CORNERS = ("top-right", "top-left", "bottom-right", "bottom-left")
MODES = ("auto", "full", "compact")
DURING = ("auto", "hide", "dot", "show")
THEMES = ("auto", "light", "dark")
DEFAULTS = {"stacking": "top", "corner": "top-right", "opacity": 0.9, "mode": "auto", "theme": "auto", "lab": True,
            "during_tests": "auto", "screen": 0, "pos": [], "drop_h": 0, "width": 0}


# ---- where things are (as config.py has them, without importing it) ----------------------------

def config_dir() -> Path:
    c = os.environ.get("WJTEST_CONFIG")
    if c:
        return Path(c).expanduser()
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "wjtest"


def home() -> Path:
    h = os.environ.get("WJTEST_HOME")
    if h:
        return Path(h).expanduser()
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share") / "wjtest"


# ---- settings: [widget] in config.toml -------------------------------------------------------------

def _read(p: Path) -> str:
    """As config.read_config_text (this module stays on its own): UTF-8."""
    return p.read_text(encoding="utf-8", errors="replace")


def load_settings(path: Path | None = None) -> dict:
    out = dict(DEFAULTS)
    p = path or config_dir() / "config.toml"
    try:
        text = _read(p)
    except OSError:
        text = ""
    try:
        import tomllib
        table = tomllib.loads(text).get("widget", {})
    except ImportError:                    # Python before 3.11 (macOS's own is 3.9)
        table = _widget_table(text)
    except ValueError:
        table = {}
    for k, v in table.items():
        if k in DEFAULTS:
            out[k] = v
    if out["stacking"] not in STACKINGS:
        out["stacking"] = DEFAULTS["stacking"]
    if out["corner"] not in CORNERS:
        out["corner"] = DEFAULTS["corner"]
    if out["mode"] not in MODES:
        out["mode"] = "auto"
    if out["theme"] not in THEMES:
        out["theme"] = "auto"
    if out["during_tests"] not in DURING:
        out["during_tests"] = "auto"
    try:
        out["opacity"] = max(0.3, min(1.0, float(out["opacity"])))
    except (TypeError, ValueError):
        out["opacity"] = DEFAULTS["opacity"]
    out["lab"] = bool(out["lab"])
    if not (isinstance(out["pos"], list) and len(out["pos"]) == 2 and all(isinstance(x, int) for x in out["pos"])):
        out["pos"] = []
    for k in ("drop_h", "width"):          # where it was dropped: its height then; its width (0: its own)
        out[k] = out[k] if isinstance(out[k], int) and 0 <= out[k] <= 20000 else 0
    return out


# ---- where it goes on its screen --------------------------------------------------------------
MARGIN = 12      # from the screen's usable edges (its docks and panels already left out)


def place_vertical(drop_top: int, drop_height: int, area_top: int, area_height: int, needed: int,
                   margin: int = MARGIN) -> tuple[int, int]:
    """(top, height) of the widget: where it was dropped (its top then, and its height then),
    on a screen whose usable area (without docks and panels) is area_top..area_top+area_height,
    for content `needed` pixels tall. It stays anchored where it was dropped: the edge facing
    the nearer end of the screen stays put and it grows toward the farther one (down from its top
    when there was more room below it, else up from its bottom), and only past that end's margin
    does it move the other way; never taller than the area less a margin each side (what's below
    is cut off). A corner is a drop of no height at that margin: the same rule."""
    lo, hi = area_top + margin, area_top + area_height - margin
    h = max(1, min(needed, hi - lo))
    drop_bottom = drop_top + max(drop_height, 0)
    if hi - drop_bottom >= drop_top - lo:      # more room below what was dropped: its top stays
        y = drop_top
    else:                                      # more room above: its bottom stays
        y = drop_bottom - h
    return max(lo, min(y, hi - h)), h


def place_horizontal(x: int, width: int, area_left: int, area_width: int, margin: int = 0) -> tuple[int, int]:
    """(left, width) of the widget kept on its screen: no wider than the area, and inside it."""
    w = max(1, min(width, area_width - 2 * margin))
    return max(area_left + margin, min(x, area_left + area_width - margin - w)), w


def _widget_table(text: str) -> dict:
    """[widget] of a TOML file, as save_setting writes it (key = JSON value), without tomllib."""
    out, inside = {}, False
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("["):
            inside = re.match(r"\[widget\]\s*(#.*)?$", s) is not None
            continue
        if inside and "=" in s and not s.startswith("#"):
            k, _, v = s.partition("=")
            try:
                out[k.strip()] = json.loads(v.split(" #")[0].strip().replace("'", '"'))
            except ValueError:
                pass
    return out


def save_setting(key: str, value, path: Path | None = None) -> None:
    """Sets `key` in config.toml's [widget] (None removes it), leaving the rest of the file as
    it was (as config.set_setting does)."""
    p = path or config_dir() / "config.toml"
    p.parent.mkdir(parents=True, exist_ok=True)
    with _locked(p):
        _save_setting(key, value, p)


class _locked:
    """config.toml's lock, the one config.locked() takes (this module stays on its own); after
    15 s without it, goes on as it did before there was one."""

    def __init__(self, p: Path):
        self.path, self.f = p.with_name(".config.lock"), None

    def __enter__(self):
        self.f = open(self.path, "a+")
        end = time.time() + 15
        while time.time() < end:
            try:
                if WINDOWS:
                    import msvcrt
                    self.f.seek(1 << 30)             # util.LOCK_AT
                    msvcrt.locking(self.f.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(self.f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return
            except OSError:
                time.sleep(0.1)

    def __exit__(self, *_):
        self.f.close()


def _save_setting(key: str, value, p: Path) -> None:
    lines = _read(p).splitlines() if p.exists() else []
    line = None if value is None else f"{key} = {json.dumps(value)}"
    start = next((i for i, x in enumerate(lines) if re.match(r"\s*\[widget\]\s*(#.*)?$", x)), None)
    if start is None:
        if line is None:
            return
        lines += ([""] if lines else []) + ["[widget]", line]
    else:
        end = next((i for i in range(start + 1, len(lines)) if re.match(r"\s*\[", lines[i])), len(lines))
        at = next((i for i in range(start + 1, end) if re.match(rf"\s*{re.escape(key)}\s*=", lines[i])), None)
        if at is not None:
            if line is None:
                del lines[at]
            else:
                lines[at] = line
        elif line is not None:
            while end > start + 1 and not lines[end - 1].strip():
                end -= 1
            lines.insert(end, line)
    tmp = p.with_name(".config.toml.tmp")
    tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
    tmp.replace(p)


def capture_exclusion() -> bool:
    """Whether a window can be kept out of screenshots here (macOS, Windows 10 2004+)."""
    return MACOS or WINDOWS


def during_tests(settings: dict) -> str:
    """What the widget does while a test has this computer's own desktop: hide, dot or show."""
    v = settings.get("during_tests") or "auto"
    if v == "auto":
        return "dot" if capture_exclusion() else "hide"
    return v


# ---- the markers -------------------------------------------------------------------------------

def read_markers(base: Path | None = None, now: float | None = None) -> list[dict]:
    """The markers the computers testing this one keep here, with "stale" when not written for
    STALE_S (their controller stopped, or lost the way here)."""
    d = (base or Path.home()) / MARK_DIR
    now = now if now is not None else time.time()
    out = []
    try:
        files = sorted(d.glob("*.json"))
    except OSError:
        return []
    for f in files:
        try:
            m = json.loads(f.read_text())
            age = now - f.stat().st_mtime
        except (OSError, ValueError):
            continue
        if not isinstance(m, dict):
            continue
        m["age"] = age
        m["stale"] = age > STALE_S
        out.append(m)
    return out


# ---- the daemon --------------------------------------------------------------------------------

class _Unix(http.client.HTTPConnection):
    def __init__(self, path: str, timeout: float):
        super().__init__("localhost", timeout=timeout)
        self.sock_path = path

    def connect(self):
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(self.timeout)
        s.connect(self.sock_path)
        self.sock = s


def sock_path(root: Path | None = None) -> str:
    """The daemon's socket, through the short link wjtest makes when the path is too long
    (util.short_sock)."""
    p = str((root or home()) / "state" / "wjtestd.sock")
    if len(p.encode()) <= 100:
        return p
    import hashlib
    d = str(Path(p).parent)
    name = hashlib.sha256(d.encode()).hexdigest()[:16]
    tail = f"wjtest-sock/{name}/wjtestd.sock"
    run = os.environ.get("XDG_RUNTIME_DIR", "")
    for base in ([run] if run else []) + [f"/tmp/wjtest-{os.getuid()}"]:
        c = os.path.join(base, tail)
        if os.path.exists(c):
            return c
    return p


class Daemon:
    """GET requests to this computer's wjtestd. None from get() when it doesn't answer."""

    def __init__(self, root: Path | None = None):
        self.root = root or home()
        self.error = ""

    def tcp(self) -> bool:
        """As config.local_transport: 127.0.0.1 and ui.json's token on Windows (no AF_UNIX), or
        with WJTEST_TRANSPORT=tcp; the socket elsewhere."""
        t = os.environ.get("WJTEST_TRANSPORT", "").lower()
        return t == "tcp" or (t != "unix" and (WINDOWS or not hasattr(socket, "AF_UNIX")))

    def available(self) -> bool:
        if self.tcp():
            return (self.root / "state" / "ui.json").exists()
        return os.path.exists(sock_path(self.root))

    def get(self, path: str, timeout: float = 5, method: str = "GET") -> dict | None:
        if not self.available():
            self.error = "wjtestd isn't running here"
            return None
        try:
            headers = {"X-Wjtest-Origin": "widget"}
            if self.tcp():
                info = json.loads((self.root / "state" / "ui.json").read_text())
                c = http.client.HTTPConnection("127.0.0.1", int(info["port"]), timeout=timeout)
                headers["Authorization"] = f"Bearer {info['token']}"
            else:
                c = _Unix(sock_path(self.root), timeout)
            c.request(method, "/api/v1" + path, headers=headers)
            r = c.getresponse()
            body = r.read()
            c.close()
            if r.status != 200:
                self.error = f"{path}: {r.status} {body[:100].decode(errors='replace')}"
                return None
            self.error = ""
            return json.loads(body)
        except (OSError, ValueError, KeyError, http.client.HTTPException) as e:
            self.error = f"wjtestd: {e}"
            return None

    def has_ui(self) -> bool:
        return (self.root / "state" / "ui.json").exists()

    def ui_url(self, page: str = "") -> str | None:
        """The UI's address with a one-time code (daemon/uisession.py): never the token itself."""
        try:
            info = json.loads((self.root / "state" / "ui.json").read_text())
        except (OSError, ValueError):
            return None
        got = self.get("/ui/code", method="POST")
        if not got:
            return None
        return f"http://127.0.0.1:{info['port']}/?code={got['code']}" + (f"#/{page}" if page else "")


# ---- what it shows -------------------------------------------------------------------------------

@dataclass
class Row:
    kind: str                  # test | line | resources | lab-head | node | agent
    text: str = ""
    right: str = ""            # right-aligned (who)
    progress: float | None = None
    busy: bool = False         # under way (no percentage): a moving bar
    status: str = ""
    dot: str = ""              # node: ok | testing | down | old
    page: str = ""             # the UI page a click opens ("" none)
    cpu: float | None = None
    history: list = field(default_factory=list)
    extra: dict = field(default_factory=dict)


@dataclass
class View:
    title: str
    state: str                 # testing | busy | idle | offline
    rows: list[Row]
    desktop_busy: bool = False
    desktop_by: str = ""
    summary: str = ""          # the one line of idle and compact modes
    where: str = ""            # how many of the computers shown its state is of ("2 of 5"; "" one shown)


def fmt_bytes(n: float | None) -> str:
    if n is None:
        return "?"
    g = n / (1 << 30)
    return f"{g:.1f} GB" if g < 100 else f"{g:.0f} GB"


def fmt_since(t: float | None, now: float) -> str:
    if not t:
        return ""
    s = max(0, int(now - t))
    if s < 60:
        return f"{s}s"
    if s < 3600:
        return f"{s // 60}m"
    return f"{s // 3600}h{(s % 3600) // 60:02d}"


def resources_row(res: dict) -> Row:
    parts = []
    if res.get("cpu") is not None:
        parts.append(f"CPU {res['cpu']:.0f}%")
    elif res.get("load") is not None:
        parts.append(f"load {res['load']:.2f}")
    if res.get("mem_total"):
        parts.append(f"MEM {fmt_bytes(res.get('mem_used'))}/{fmt_bytes(res['mem_total'])}")
    if res.get("disk_total"):
        parts.append(f"DISK {100 * (res.get('disk_free') or 0) / res['disk_total']:.0f}% free")
    return Row("resources", "  ".join(parts), cpu=res.get("cpu"), history=list(res.get("cpu_history") or []))


def _page(ref: str) -> str:
    if not ref or ":" in ref:
        return ""
    name, _, inst = ref.partition("/")
    return f"instance/{name}/{inst or 'default'}"


def _tag(kept: bool = False, kind: str = "") -> str:
    """What a running machine's line says beside its name: running, kept, physical."""
    return "running" + (" · physical" if kind == "physical" else " · kept" if kept else "")


def _test_row(t: dict, now: float, who_suffix: str = "") -> Row:
    """A machine being tested: its running line (as when nothing tests it: who has it, since
    when), and the test's own (label, progress, status) under it."""
    who = (t.get("lease_user") or t.get("user") or "") + who_suffix
    p = t.get("progress")
    return Row("test", t.get("ref") or t.get("machine") or "", who,
               progress=p, busy=p is None, status=t.get("status") or "", page=_page(t.get("ref") or ""),
               extra={"since": fmt_since(t.get("lease_since") or t.get("since"), now),
                      "label": t.get("label") or "a test", "took": fmt_since(t.get("since"), now),
                      "by": t.get("user") or "", "tag": _tag(t.get("kept", False), t.get("kind", ""))})


def agent_row(a: dict, now: float) -> Row:
    """An AI agent active here: its name, what it has (or what it asks the user), since when it
    last used a screen. Clicked: the UI's AI agents page."""
    name, _, session = str(a.get("agent") or "?").partition(":")
    has = [f"{n} {what}{'s' if n != 1 else ''}" for n, what in ((a.get("vms"), "VM"), (a.get("containers"), "container"),
                                                                 (a.get("jobs"), "job")) if n]
    asking = list(a.get("asking") or [])
    tag = ("asks: " + asking[0] + (f" (+{len(asking) - 1})" if len(asking) > 1 else "")) if asking else \
        " · ".join(has) or "active"
    return Row("agent", name, fmt_since(a.get("last"), now), status="asking" if asking else "", page="agents",
               extra={"session": session, "tag": tag, "asking": bool(asking)})


def _nth(n) -> str:
    return {1: "next", 2: "2nd", 3: "3rd"}.get(n, f"{n}th") if n else ""


def machine_items(st: dict, now: float, suffix: str = "", skip: set | None = None) -> list[Row]:
    """What's on one computer, a row each, for the tree under its entry: its tests (the machine
    and the test's line under it), the VMs running, those leased but not running yet (starting,
    or stopped: a dimmed light), the leases waiting their turn, and its image builds."""
    skip = skip or set()
    rows: list[Row] = []
    for t in st.get("tests") or []:
        if t.get("ref") not in skip:
            rows.append(_test_row(t, now, suffix))
    for x in st.get("running") or []:
        if x.get("group"):
            # A group's nodes on this computer: one row, however many there are.
            n = x.get("nodes") or 0
            rows.append(Row("instance", x["ref"], f"from {x['from']}" if x.get("from") else "", page="running",
                            extra={"since": fmt_since(x.get("since"), now), "live": True,
                                   "tag": f"group · {n} node{'s' if n != 1 else ''}" if n else "group · starting"}))
        elif x["ref"] not in skip:
            # A container (wjtest's: a term's, one started from the Docker page): its own page.
            ctr = x.get("container")
            rows.append(Row("instance", x["ref"], (x.get("user") or "") + (suffix if x.get("user") else ""),
                            page=f"running/container/{ctr}" if ctr else _page(x["ref"]),
                            extra={"since": fmt_since(x.get("since"), now), "live": True,
                                   "tag": "running · container" if ctr else _tag(x.get("kept", False), "physical" if x.get("physical") else "")}))
    seen = {r.text for r in rows} | skip
    for x in st.get("leases") or []:
        if x["ref"] not in seen and not x.get("screen"):
            seen.add(x["ref"])
            tag = "leased · " + ("starting" if now - (x.get("since") or 0) < 180 else "not running")
            rows.append(Row("instance", x["ref"], x.get("user") or "", page=_page(x["ref"]),
                            extra={"since": fmt_since(x.get("since"), now), "live": False, "tag": tag}))
    for q in st.get("queued") or []:
        if q["ref"] not in skip:
            rows.append(Row("instance", q["ref"], q.get("user") or "", page=_page(q["ref"]),
                            extra={"live": False, "tag": "queued" + (f" · {_nth(q.get('position'))}" if q.get("position") else "")}))
    # Its image builds, a row each as a test's (what, and how far: a bar and its latest step);
    # one waiting its turn says so.
    for a in (st.get("activity") or [])[:4]:          # a terminal's long commands
        rows.append(Row("test", a.get("label") or "a command", a.get("user") or "", busy=True, status="in a terminal",
                        extra={"since": fmt_since(a.get("since"), now), "label": "running",
                               "took": fmt_since(a.get("since"), now), "by": a.get("user") or "",
                               "tag": "in a terminal", "build": True, "activity": True, "live": True}))
    bl = st.get("builds") or []
    for b in bl[:6]:
        what = b.get("ref") or b["title"].removeprefix("building ")
        waiting = b.get("state") == "queued"
        p = b.get("progress")
        rows.append(Row("test", what, b.get("user") or "", progress=p, busy=p is None and not waiting,
                        status=b.get("status") or "", page=_page(what.split("/")[0] if b.get("layer") else what),
                        extra={"since": fmt_since(b.get("since"), now), "label": "waiting to build" if waiting else "building",
                               "took": fmt_since(b.get("since"), now), "by": b.get("user") or "",
                               "tag": "waiting" if waiting else "building", "build": True, "live": not waiting}))
    return rows


def _entry_status(items: list[Row]) -> tuple[str, str]:
    """(status text, dot) of an entry, from what's under it."""
    tests = [r for r in items if r.kind == "test" and not r.extra.get("build")]
    builds = [r for r in items if r.kind == "test" and r.extra.get("build") and not r.extra.get("activity")]
    running = [r for r in items if r.kind == "instance" and r.extra.get("live")]
    waiting = [r for r in items if r.kind == "instance" and not r.extra.get("live")]
    if tests:
        return (f"{len(tests)} testing" if len(tests) > 1 else "testing"), "testing"
    if running:
        return f"{len(running)} running", "live"
    if builds or waiting or any(r.kind == "line" for r in items):
        return ("starting" if waiting and not builds else f"{len(builds)} building" if len(builds) > 1 else "building"), "ok"
    if any(r.extra.get("activity") for r in items):
        return "working", "ok"
    return "idle", "ok"


def _load(n: dict) -> str:
    load = []
    if n.get("cpu") is not None:
        load.append(f"CPU {n['cpu']:.0f}%")
    if n.get("mem_total"):
        load.append(f"MEM {100 * (n.get('mem_used') or 0) / n['mem_total']:.0f}%")
    elif n.get("capacity_mb"):
        load.append(f"VMs {100 * (n.get('used_mb') or 0) / n['capacity_mb']:.0f}%")
    return "  ".join(load)


def build_view(status: dict | None, markers: list[dict], sample: dict | None, *, node: str = "",
               daemon_error: str = "", now: float | None = None) -> View:
    """status: the daemon's /status (None: none here, or it doesn't answer); markers:
    read_markers(); sample: the widget's own (used without a daemon).

    The rows: an entry for this computer, then one for each computer of the lab (nodes, physical
    machines it drives), each with what's on it under it (children: extra["depth"] = 1)."""
    now = now if now is not None else time.time()
    desktop_busy, desktop_by = False, ""
    title = node or socket.gethostname().split(".")[0]
    lab = (status or {}).get("lab")
    # Physical machines this computer drives over SSH have entries of their own in the lab:
    # their tests go there, not under this computer.
    elsewhere = {n["name"] for n in lab or [] if n.get("kind") == "physical"}
    mine: list[Row] = []
    if status:
        title = status.get("node") or title
        mine += machine_items(status, now, skip=elsewhere)
        desktop_busy = bool(status.get("desktop_busy"))
        desktop_by = status.get("desktop_by") or ""
        mine += [agent_row(a, now) for a in status.get("agents") or []]
    for m in markers:
        if m.get("stale"):
            continue
        ctl = m.get("controller") or "?"
        for t in m.get("tests") or []:
            mine.append(_test_row({**t, "ref": m.get("machine") or ""}, now, f"@{ctl}"))
            desktop_busy = True                    # a test over SSH runs on this desktop
            desktop_by = desktop_by or f"{t.get('user', '')}@{ctl} ({t.get('label', '')})"
        if not m.get("tests") and m.get("lease"):
            mine.append(Row("instance", m.get("machine") or "this computer", f"{m['lease'].get('user', '?')}@{ctl}",
                            extra={"since": fmt_since(m["lease"].get("since"), now), "live": True, "tag": "leased"}))
    res = (status or {}).get("resources") or sample
    text, dot = _entry_status(mine)
    rows = [Row("node", "this machine", _load(res or {}), status=text, dot=dot, page="",
                history=list((res or {}).get("cpu_history") or [])[-40:], extra={"this": True})]
    rows += [dataclasses.replace(r, extra={**r.extra, "depth": 1}) for r in mine]
    for n in lab or []:
        entry = node_row(n, now)
        kids: list[Row] = []
        if n.get("ok", True):
            if n.get("kind") == "physical":
                kids = [_test_row({**t, "ref": t.get("ref") or n["name"]}, now) for t in n.get("tests") or []]
                if not kids and n.get("leased_by"):
                    kids = [Row("instance", n["name"], n["leased_by"], page=_page(n["name"]),
                                extra={"live": True, "tag": "leased · physical"})]
            else:
                kids = machine_items({"tests": n.get("tests") or [], **(n.get("items") or {})}, now)
        rows.append(entry)
        rows += [dataclasses.replace(r, extra={**r.extra, "depth": 1}) for r in kids]
    # The state in its corner: of everything it shows, this computer and the lab's (a node
    # building or testing isn't idle), with who it is when it isn't this computer.
    owner, where = "this machine", {}
    for r in rows:
        if r.kind == "node":
            owner = r.text
        elif r.extra.get("depth"):
            where.setdefault(owner, []).append(r)
    def is_test(r):
        return r.kind == "test" and not r.extra.get("build")
    busy_kinds = lambda r: r.kind in ("instance", "line") or r.extra.get("build")  # noqa: E731
    testing_at = [o for o, rs in where.items() if any(is_test(r) for r in rs)]
    busy_at = [o for o, rs in where.items() if any(busy_kinds(r) for r in rs)]
    tests = sum(1 for r in mine if is_test(r))
    if testing_at:
        state = "testing"
    elif busy_at or (status and status.get("jobs_running")):
        state = "busy"
    elif status is None and not markers and daemon_error and not sample:
        state = "offline"
    else:
        state = "idle"
    res_text = resources_row(res).text if res else ""
    # How many of the computers it shows that is ("2 of 5"): short whatever their number and
    # names (the tree says which); none when it shows this computer alone.
    computers = sum(1 for r in rows if r.kind == "node")
    count = len(testing_at if state == "testing" else busy_at)
    where = f"{count} of {computers}" if computers > 1 and count else ""
    asking = [r for r in mine if r.kind == "agent" and r.extra.get("asking")]
    if asking:
        summary = f"AI agent asks · {asking[0].text}"
    elif tests:
        first = next(r for r in mine if is_test(r))
        summary = f"{tests} testing · {first.extra['label']} ({first.extra['by'] or first.right})"
    elif where and "this machine" not in (testing_at if state == "testing" else busy_at):
        summary = f"{'testing' if state == 'testing' else 'in use'} · {where}"
    else:
        summary = ("idle" if state == "idle" else "in use" if state == "busy" else state) + \
            (f" · {res_text.split('  ')[0]}" if res_text else "")
    return View(title, state, rows, desktop_busy, desktop_by, summary, where)


def node_row(n: dict, now: float) -> Row:
    """A computer of the lab's entry: its dot and a word for what's on it, its load."""
    name = n.get("name", "?")
    page = f"@{name}/" if n.get("kind") == "node" else _page(name)
    if not n.get("ok", True):
        return Row("node", name, "", status="unreachable", dot="down", page=page)
    tests = n.get("tests") or []
    if tests:
        status, dot = (f"{len(tests)} testing" if len(tests) > 1 else "testing"), "testing"
    elif n.get("leased_by"):
        status, dot = "leased", "live"
    else:
        extra = []
        if n.get("running"):
            extra.append(f"{n['running']} running")
        if n.get("builds"):
            extra.append(f"{n['builds']} building")
        if n.get("queued"):
            extra.append(f"{n['queued']} queued")
        status, dot = ", ".join(extra) or "idle", "live" if n.get("running") else "ok"
    return Row("node", name, _load(n), status=status, dot=dot, page=page, history=list(n.get("cpu_history") or []))
