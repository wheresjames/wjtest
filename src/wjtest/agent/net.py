"""The VM's network activity, from inside it: what it sent and got back while the checks ran,
as wjtest watches it from outside (the VM page's Network tab). In the check bundle next to the
project's runner, like progress:

    from net import watch, markdown
    w = watch()                    # None where wjtest can't watch (a real computer)
    ... the checks ...
    act = w.since() if w else None # what happened from watch() to now
    print(markdown(act))           # a report section

watch() starts wjtest watching the VM's network (if it isn't yet) and marks the moment;
since() is everything after the mark: each destination (address, the name the guest looked up
for it, port, protocol, packets and bytes each way, answered or not), and the DNS lookups. It's
the whole VM's network, not one program's: the system's own traffic is in it too.

It asks http://10.0.2.100/net, which wjtest's QEMU guests pass on to the daemon. Watching is
outside the guest: nothing in it needs installing, and a guest whose network is blocked still
shows what it tried. WJTEST_PROGRESS_URL overrides the address ("" turns it off), as for progress.
In a container of `wjtest test`, wjtest watches from outside too, and answers on a Unix socket
(WJTEST_NET_SOCKET) the same questions.
"""

import http.client
import json
import os
import socket
import urllib.parse
import urllib.request

SOCKET = os.environ.get("WJTEST_NET_SOCKET", "")
URL = "" if os.environ.get("WJTEST_PROGRESS_FILE") else os.environ.get("WJTEST_PROGRESS_URL", "http://10.0.2.100/")


class _UnixConnection(http.client.HTTPConnection):
    def __init__(self, path, timeout):
        super().__init__("localhost", timeout=timeout)
        self._path = path

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self._path)

# What's beyond the program under test: wjtest's own (SSH, progress, forwards) and the network's
# setting up (DHCP, multicast, IPv6 neighbour discovery). Left out unless asked for.
QUIET = ("wjtest", "setup")


def _request(method, path, timeout=20, body=None):
    data = json.dumps(body or {}).encode() if method == "POST" else None
    if SOCKET:
        c = _UnixConnection(SOCKET, timeout)
        try:
            c.request(method, path, body=data, headers={"Content-Type": "application/json"})
            r = c.getresponse()
            text = r.read().decode()
            if r.status >= 400:
                raise OSError(f"{path}: {r.status} {text[:200]}")
            return json.loads(text)
        finally:
            c.close()
    req = urllib.request.Request(URL.rstrip("/") + path, data=data, method=method,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode())


class Watch:
    def __init__(self, mark, network):
        self.start = mark                # the mark watch() made (since() counts from it)
        self.network = network          # False: the machine's network is blocked

    def since(self):
        """What came after watch(): {packets, flows: [...], lookups: [...], network, ...}, or
        None when wjtest can't say (the VM restarted, the daemon went)."""
        try:
            out = _request("GET", "/net?" + urllib.parse.urlencode({"since": self.start}))
        except (OSError, ValueError):
            return None
        out["network"] = self.network
        return out

    def mark(self):
        """Another mark, now (a check's start or end); None when it can't."""
        try:
            return _request("POST", "/net/mark", timeout=3)["mark"]
        except (OSError, ValueError, KeyError):
            return None

    def ranges(self, pairs):
        """What happened between each (start, end) pair of marks: [activity or None], in one
        request; None when wjtest can't say."""
        pairs = [(a, b) for a, b in pairs if a and b]
        if not pairs:
            return []
        try:
            got = _request("GET", "/net/ranges?" + urllib.parse.urlencode({"marks": ",".join(f"{a}:{b}" for a, b in pairs)}),
                           timeout=60)
        except (OSError, ValueError):
            return None
        for x in got or []:
            if x is not None:
                x["network"] = self.network
        return got


def watch():
    """Starts watching (if not yet) and marks now; None where that isn't possible."""
    if not URL and not SOCKET:
        return None
    try:
        # Quick: where there's no endpoint (a real computer), this is the only wait.
        r = _request("POST", "/net/mark", timeout=3)
        return Watch(r["mark"], r.get("network", True))
    except (OSError, ValueError, KeyError):
        return None


def destinations(activity, everything=False):
    """The destinations, without wjtest's own, the network's setting up and the system's own
    (time, updates, certificate checks, telemetry: "system" in each) unless everything."""
    return [f for f in (activity or {}).get("flows", [])
            if everything or (f.get("kind") not in QUIET and not f.get("system"))]


def lookups(activity, everything=False):
    """The DNS lookups, without the system's own unless everything."""
    return [x for x in (activity or {}).get("lookups", []) if everything or not x.get("system")]


def traced(activity):
    """Whether each destination and lookup says which processes it was (a Linux guest with
    bpftrace, traced by wjtest)."""
    return ((activity or {}).get("procs") or {}).get("state") == "running"


def involving(activity, names):
    """What the named processes (or ones they started, however far down) did: [{what: connection|lookup, host,
    addr, proto, port, state, processes}], wjtest's own left out. Empty when not traced()."""
    want = {x.lower() for n in names for x in (n, n[:15], n[:16])}   # Linux 15 characters, macOS 16; Windows all

    def who(ps):
        return sorted({p["comm"] for p in ps or []
                       if want & {str(x).lower() for x in [p.get("comm"), p.get("parent"), p.get("grandparent"),
                                                            *(p.get("ancestors") or [])] if x}})
    out = []
    for f in (activity or {}).get("flows", []):
        w = who(f.get("processes"))
        if w and f.get("kind") != "wjtest":
            out.append({"what": "connection", "host": f.get("name") or f["addr"], "addr": f["addr"], "proto": f["proto"],
                        "port": f.get("port"), "state": f["state"], "processes": w})
    for x in (activity or {}).get("lookups", []):
        w = who(x.get("processes"))
        if w:
            out.append({"what": "lookup", "host": x["name"], "addr": "", "proto": "dns", "port": 53, "state": x["state"],
                        "processes": w})
    return out


def compact(activity):
    """An activity as a check's results.json keeps it: destinations and lookups (wjtest's own
    and network setup left out), each with its name, state, processes and whether it's the
    system's own."""
    if activity is None:
        return None
    flows = [{"name": f.get("name") or "", "addr": f["addr"], "port": f.get("port"), "proto": f["proto"],
              "state": f["state"], "out": f["out_packets"], "in": f["in_packets"],
              "processes": sorted({p["comm"] for p in f.get("processes") or []}), "system": bool(f.get("system"))}
             for f in activity.get("flows", []) if f.get("kind") not in QUIET]
    looks = [{"name": x["name"], "state": x["state"], "processes": sorted({p["comm"] for p in x.get("processes") or []}),
              "system": bool(x.get("system")), **({"mdns": True} if x.get("mdns") else {})}
             for x in activity.get("lookups", [])]
    return {"flows": flows, "lookups": looks, "traced": traced(activity), "packets": activity.get("packets", 0)}


def _procs(ps):
    names = []
    for p in ps or []:
        if p["comm"] not in names:
            names.append(p["comm"])
    return ", ".join(names[:3]) + (f" +{len(names) - 3}" if len(names) > 3 else "")


def _size(n):
    for unit in ("B", "KiB", "MiB", "GiB"):
        if n < 1024 or unit == "GiB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024


def markdown(activity, title="Network", level=2):
    """A report section: a sentence, then tables of destinations and DNS lookups."""
    h = "#" * level
    if activity is None:
        return f"{h} {title}\n\nNot watched (not one of wjtest's QEMU VMs, or wjtest couldn't say).\n"
    flows, looks = destinations(activity), lookups(activity)
    sys_f = [f for f in activity.get("flows", []) if f.get("system")]
    sys_l = [x for x in activity.get("lookups", []) if x.get("system")]
    blocked = activity.get("network") is False
    lines = [f"{h} {title}", ""]
    unanswered = [f for f in flows if f["state"] != "answered"]
    what = (f"{len(flows)} destination{'s' if len(flows) != 1 else ''}"
            + (f" ({len(unanswered)} without an answer)" if unanswered else "")
            + f", {len(looks)} DNS lookup{'s' if len(looks) != 1 else ''}")
    lines.append(f"Network {'blocked' if blocked else 'allowed'} for this machine. "
                 f"{what}; {activity.get('packets', 0)} packets in all. "
                 "The whole VM's traffic: wjtest's own and network setup left out"
                 + (f"; the system's own ({len(sys_f)} destinations, {len(sys_l)} lookups: time, updates, "
                    "certificate checks, telemetry) listed last." if sys_f or sys_l else "."))
    lines.append("")
    by = traced(activity)
    if not by and activity.get("procs"):
        lines += [f"Processes not traced: {activity['procs'].get('error') or activity['procs'].get('state')}.", ""]
    if flows:
        lines += ["| Destination | Port | What |" + (" Process |" if by else "") + " Packets out / in | Data out / in | |",
                  "|---|---|---|" + ("---|" if by else "") + "---|---|---|"]
        for f in flows:
            dest = f"{f['name']} ({f['addr']})" if f.get("name") else f["addr"]
            port = f"{f['proto']}/{f['port']}" if f.get("port") is not None else f["proto"]
            lines.append(f"| {dest} | {port} | {f['kind']} |" + (f" {_procs(f.get('processes'))} |" if by else "")
                         + f" {f['out_packets']} / {f['in_packets']} | "
                         f"{_size(f['out_bytes'])} / {_size(f['in_bytes'])} | {f['state']} |")
        lines.append("")
    if looks:
        lines += ["| DNS lookup | Type |" + (" Process |" if by else "") + " Asked | Addresses | |",
                  "|---|---|" + ("---|" if by else "") + "---|---|---|"]
        for x in looks:
            lines.append(f"| {x['name']} | {x['type']} |" + (f" {_procs(x.get('processes'))} |" if by else "")
                         + f" {x['asked']} | {', '.join(x['addrs'])} | {x['state']} |")
        lines.append("")
    if sys_f or sys_l:
        names = sorted({f.get("name") or f["addr"] for f in sys_f} | {x["name"] for x in sys_l})
        lines += [f"The system's own: {', '.join(names[:30])}{' …' if len(names) > 30 else ''}", ""]
    return "\n".join(lines)
