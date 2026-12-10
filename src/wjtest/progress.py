"""Progress for the UI: a percentage and a status line for what runs against an instance
. Three ways in:

- the CLI's own commands send theirs on the hold they take (check, deploy, test),
  through `report()` here;
- `wjtest progress <ref> [PERCENT] [STATUS...]` (or --clear), for scripts on the host;
- from inside a VM: http://10.0.2.100/ (QEMU forwards that address to `wjtest guest-progress
  <ref>`, one per connection, which passes it to the daemon as that VM's):

      curl -s -d '40 building' http://10.0.2.100/        # percent, then status
      curl -s -d 'building' http://10.0.2.100/           # status only
      curl -s -d '' http://10.0.2.100/                   # clear
      curl -s http://10.0.2.100/                         # what is shown now (JSON)
      Invoke-RestMethod -Method Post -Uri http://10.0.2.100/ -Body '40 building'   # Windows

  JSON ({"progress": 40, "status": "...", "ttl": 600}) and form fields (progress=40&status=...)
  work too. Progress from the guest or `wjtest progress` ends 5 minutes (or ttl seconds)
  after its last update.
"""

from __future__ import annotations

import json
import sys
import threading
import time
from urllib.parse import parse_qs, quote, urlsplit

from . import config
from .catalog import guests
from .sharing import nodes
from . import ui

GUEST_ADDR = "10.0.2.100"

# ---- the CLI's own progress, on its holds ----------------------------------------------------

_holds: list = []            # (loop, [websockets], {path: websocket}) of the holds this process has open
_lock = threading.Lock()
_last: dict[str, float] = {}  # when each destination was last sent to (throttling)
_scope = ["", 0.0, 100.0]    # status prefix and the range a phase's 0-100 maps to (wjtest test)


def scope(prefix: str = "", lo: float = 0.0, hi: float = 100.0) -> None:
    """Within a larger run (wjtest test: one machine of several), a phase's 0-100 becomes
    lo-hi of the whole, and its status gets a prefix."""
    _scope[:] = [prefix, lo, hi]


def attach(loop, sockets: list, by_path: dict | None = None) -> None:
    with _lock:
        _holds.append((loop, sockets, by_path if by_path is not None else {}))


def detach(loop) -> None:
    with _lock:
        _holds[:] = [h for h in _holds if h[0] is not loop]
        _last.clear()


def report(progress: float | None = None, status: str = "", *, force: bool = False, to: str = "") -> None:
    """Sends progress on every hold this process has open (none: nothing happens), or with
    `to` only on the hold of that path (wjtest test's containers: /containers/<target>/hold, each target its
    own). At most four a second per destination unless forced (the first and last of a
    phase are)."""
    now = time.time()
    if not force and now - _last.get(to, 0.0) < 0.25:
        return
    _last[to] = now
    import asyncio
    prefix, lo, hi = _scope
    if progress is not None:
        progress = round(lo + (hi - lo) * max(0.0, min(100.0, progress)) / 100, 1)
    msg = {"progress": progress, "status": prefix + status}
    with _lock:
        for loop, sockets, by_path in _holds:
            for ws in ([by_path[to]] if to in by_path else [] if to else list(sockets)):
                if not ws.closed:
                    asyncio.run_coroutine_threadsafe(ws.send_json(msg), loop)


# ---- parsing what a guest or script sends -------------------------------------------------------

def parse(body: str, query: str = "") -> dict | None:
    """{progress, status, ttl} from a request body or query string; None: clear."""
    if query:
        q = {k: v[-1] for k, v in parse_qs(query).items()}
        if q:
            return {"progress": q.get("progress"), "status": q.get("status", ""), "ttl": q.get("ttl")}
    body = body.strip()
    if not body or body == "-":
        return None
    if body.startswith("{"):
        try:
            d = json.loads(body)
            if d.get("progress") is None and not d.get("status"):
                return None                      # {} clears
            return {"progress": d.get("progress"), "status": d.get("status", ""), "ttl": d.get("ttl")}
        except (ValueError, AttributeError):
            pass
    if "=" in body and "&" in body or body.startswith(("progress=", "status=")):
        q = {k: v[-1] for k, v in parse_qs(body).items()}
        return {"progress": q.get("progress"), "status": q.get("status", ""), "ttl": q.get("ttl")}
    first, _, rest = body.partition(" ")
    try:
        p = float(first.rstrip("%"))
        return {"progress": p, "status": rest.strip(), "ttl": None}
    except ValueError:
        return {"progress": None, "status": body, "ttl": None}


# ---- the guest's endpoint: one HTTP request on stdin/stdout ---------------------------------------

# A guest's connection: the request read within READ_S, all of it done within TOTAL_S (the
# longest daemon call, /net/ranges, takes up to 60 s). QEMU starts a process per connection: one
# that a guest leaves open, sending nothing, ends anyway.
READ_S, TOTAL_S = 15.0, 90.0
MAX_HEADERS = 64


def _deadline(seconds: float) -> threading.Timer:
    """This process ends after `seconds` unless the timer is cancelled first."""
    import os
    t = threading.Timer(seconds, os._exit, (0,))
    t.daemon = True
    t.start()
    return t


def guest_endpoint(ref: str) -> int:
    """Run by QEMU for each connection to http://10.0.2.100/ in the guest `ref`."""
    total = _deadline(TOTAL_S)
    try:
        # QEMU starts one of these per connection: a guest flooding the address gets turned away
        # beyond two at once, quickly (before reading anything), instead of each one queueing on
        # the daemon or waiting for a request that never comes.
        slot = _slot(ref)
        if slot is None:
            return _reply(sys.stdout.buffer, 429, "Too Many Requests", {"error": "two at once per VM; slow down"})
        try:
            return _guest_request(ref)
        finally:
            if hasattr(slot, "close"):
                slot.close()
    finally:
        total.cancel()


def _reply(out, code: int, text: str, data) -> int:
    body = (json.dumps(data) + "\n").encode()
    out.write(f"HTTP/1.0 {code} {text}\r\nContent-Type: application/json\r\nContent-Length: {len(body)}\r\n"
              f"Connection: close\r\n\r\n".encode() + body)
    out.flush()
    return 0


def _guest_request(ref: str) -> int:
    from .client import Client, DaemonError
    inp, out = sys.stdin.buffer, sys.stdout.buffer

    def reply(code: int, text: str, data) -> int:
        return _reply(out, code, text, data)
    reading = _deadline(READ_S)
    try:
        line = inp.readline(8192).decode(errors="replace").split()
        if len(line) < 2:
            return reply(400, "Bad Request", {"error": "an HTTP request"})
        method, target = line[0].upper(), line[1]
        length = 0
        for n in range(MAX_HEADERS + 1):
            h = inp.readline(8192)
            if not h or h in (b"\r\n", b"\n"):
                break
            if n == MAX_HEADERS:
                return reply(431, "Request Header Fields Too Large", {"error": f"at most {MAX_HEADERS} headers"})
            k, _, v = h.decode(errors="replace").partition(":")
            if k.strip().lower() == "content-length":
                try:
                    length = max(0, min(int(v.strip()), 16384))
                except ValueError:
                    length = 0
        body = inp.read(length).decode(errors="replace") if length else ""
    finally:
        reading.cancel()
    path_only = urlsplit(target).path
    # wjtest tools (the VM page's Tools tab): the script to install them in this running VM, and
    # its report when it's done (the script looks for "wjtest: reported" in the answer).
    if method == "GET" and path_only in ("/bootstrap", "/bootstrap.sh", "/bootstrap.ps1"):
        from .catalog import guesttools
        text = guesttools.script(config.Layout(), windows=path_only.endswith(".ps1"), stay=True).encode()
        out.write(f"HTTP/1.0 200 OK\r\nContent-Type: text/plain; charset=utf-8\r\nContent-Length: {len(text)}\r\n"
                  f"Connection: close\r\n\r\n".encode() + text)
        out.flush()
        return 0
    if method == "POST" and path_only == "/report":
        from .client import Client, DaemonError
        name, inst = guests.split_ref(ref)
        try:
            report = json.loads(body or "{}")
            if not isinstance(report, dict):
                raise ValueError("not an object")
            Client(config.Layout()).request("POST", f"/instances/{name}/{inst}/tools", {"report": report}, timeout=10)
        except (ValueError, DaemonError, OSError) as e:
            msg = f"wjtest couldn't take the report: {e}\n".encode()
            out.write(f"HTTP/1.0 400 Bad Request\r\nContent-Length: {len(msg)}\r\nConnection: close\r\n\r\n".encode() + msg)
            out.flush()
            return 0
        msg = b"wjtest: reported\n"
        out.write(f"HTTP/1.0 200 OK\r\nContent-Type: text/plain\r\nContent-Length: {len(msg)}\r\nConnection: close\r\n\r\n".encode() + msg)
        out.flush()
        return 0
    name, inst = guests.split_ref(ref)
    path = f"/instances/{name}/{inst}/progress"
    c = Client(config.Layout())
    try:
        # The VM's own network activity (agent/net.py): POST /net/mark starts watching and
        # marks now; GET /net?since=<mark> is what came after.
        if path_only in ("/net", "/net/mark", "/net/ranges"):
            base = f"/instances/{name}/{inst}/net"
            q = parse_qs(urlsplit(target).query)
            if method == "POST" and path_only == "/net/mark":
                try:
                    b = json.loads(body or "{}")
                except ValueError:
                    b = {}
                return reply(200, "OK", c.request("POST", f"{base}/mark", b if isinstance(b, dict) else {}, timeout=15))
            if method == "GET" and path_only == "/net":
                since = q.get("since", [""])[0]
                return reply(200, "OK", c.request("GET", base + (f"?since={quote(since)}" if since else ""), timeout=15))
            if method == "GET" and path_only == "/net/ranges":
                return reply(200, "OK", c.request("GET", f"{base}/ranges?marks={quote(q.get('marks', [''])[0], safe=':,')}",
                                                  timeout=60))
            return reply(405, "Method Not Allowed", {"error": "POST /net/mark, GET /net?since=<mark>, GET /net/ranges?marks=a:b,..."})
        if method == "GET" and not urlsplit(target).query:
            return reply(200, "OK", c.request("GET", path, timeout=5))
        if method not in ("GET", "POST", "PUT"):
            return reply(405, "Method Not Allowed", {"error": "GET to read, POST to set"})
        p = parse(body, urlsplit(target).query)
        if p is None:
            return reply(200, "OK", c.request("POST", path, {"clear": True}, timeout=5))
        return reply(200, "OK", c.request("POST", path, {**p, "by": "the guest"}, timeout=5))
    except DaemonError as e:
        return reply(e.status, "Error", {"error": e.args[0]})
    except OSError:
        return reply(503, "Unavailable", {"error": "wjtestd isn't running"})


def _slot(ref: str):
    """One of two per-VM lock files (released when this process ends), or None."""
    from . import util
    d = config.Layout().state / "progress"
    try:
        d.mkdir(parents=True, exist_ok=True)
    except OSError:
        return object()             # no state directory to count in: let it through
    for i in range(2):
        try:
            return util.lock_file(d / f"{ref.replace('/', '@')}.{i}.lock")
        except OSError:
            continue
    return None


# ---- wjtest progress -----------------------------------------------------------------------------

def command(argv: list[str], layout: config.Layout) -> int:
    """wjtest progress <ref> [PERCENT] [STATUS...] | <ref> --clear | <ref> (shows it)"""
    from .client import Client, DaemonError
    if not argv or argv[0] in ("-h", "--help"):
        print("usage: wjtest progress <ref> [PERCENT|-] [STATUS...] [--ttl SECONDS]\n"
              "       wjtest progress <ref> --clear\n"
              "       wjtest progress <ref>             (what the UI shows now)")
        return 0
    ref, rest = argv[0], argv[1:]
    ttl = None
    if "--ttl" in rest:
        i = rest.index("--ttl")
        ttl = rest[i + 1] if i + 1 < len(rest) else ui.die("--ttl SECONDS")
        rest = rest[:i] + rest[i + 2:]
    node, local = nodes.split(ref, layout)
    name, inst = guests.split_ref(local)
    path = (f"/nodes/{node}" if node else "") + f"/instances/{name}/{inst}/progress"
    c = Client(layout).ensure()
    try:
        if not rest:
            print(json.dumps(c.request("GET", path), indent=2))
            return 0
        if rest == ["--clear"]:
            c.request("POST", path, {"clear": True})
            return 0
        p = parse(" ".join(rest)) or {"progress": None, "status": ""}
        c.request("POST", path, {**p, **({"ttl": ttl} if ttl else {})})
    except DaemonError as e:
        ui.die(e.args[0])
    return 0
