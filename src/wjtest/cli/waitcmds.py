"""wjtest wait: until a command in the background has ended, or a screen is as wanted.

    wjtest wait <b-...|j-...|r-...> [--timeout S]    its result, and its exit status
    wjtest wait <ref> --still [S]                    nothing moves on the screen for S seconds (2)
    wjtest wait <ref> --change                       something does
    wjtest wait <ref> --window TITLE | --gone TITLE  a window with that in its title (or none)

After --timeout seconds (90) it gives up with exit status 75, and what it waited for goes on:
wait again.
"""

from __future__ import annotations

import argparse
import re
import time

from . import background
from .. import config, ui

IDS = re.compile(r"[bjr]-[0-9a-f]+")


def not_yet(what: str, seconds: float) -> ui.Busy:
    return ui.Busy(f"{what} (after {seconds:g} s): wait again")


def command(argv: list[str], layout: config.Layout) -> int:
    p = argparse.ArgumentParser(prog="wjtest wait", description="Wait for a background command, a job or a run to end, or "
                                "for a VM's or container's screen.")
    p.add_argument("what", help="b-..., j-... or r-... (wjtest jobs, wjtest runs), or a VM or container:<name>")
    p.add_argument("--timeout", type=float, default=90, metavar="S", help="give up after this many seconds (default 90): "
                   "exit status 75")
    g = p.add_mutually_exclusive_group()
    g.add_argument("--still", nargs="?", type=float, const=2.0, metavar="S", help="nothing moves on its screen for S seconds (2; at most 10)")
    g.add_argument("--change", action="store_true", help="something on its screen changes")
    g.add_argument("--window", metavar="TITLE", help="a window with this in its title opens")
    g.add_argument("--gone", metavar="TITLE", help="no window with this in its title is left")
    p.add_argument("--shot", metavar="FILE", help="then take a picture")
    from .screencmds import add_view
    add_view(p, False)
    a = p.parse_args(argv)
    if a.timeout <= 0:
        ui.die("--timeout: more than 0", code=ui.USAGE)
    if IDS.fullmatch(a.what):
        if a.still or a.change or a.window or a.gone or a.shot:
            ui.die(f"{a.what} has no screen: --still and the like are for a VM or a container", code=ui.USAGE)
        return {"b": wait_background, "j": wait_job, "r": wait_run}[a.what[0]](a.what, a.timeout, layout)
    return wait_screen(a, layout)


# ---- commands, jobs, runs --------------------------------------------------------------------------

def wait_background(bid: str, seconds: float, layout: config.Layout) -> int:
    end = time.time() + seconds
    while (s := background.status(layout, bid))["state"] == "running":
        if time.time() >= end:
            ui.emit({"id": bid, "state": "running", "log": background.tail(layout, bid)})
            raise not_yet(f"{bid} is still running", seconds)
        time.sleep(0.3)
    if s["state"] == "lost":
        ui.emit({"id": bid, "state": "lost", "log": background.tail(layout, bid)})
        ui.die(f"{bid} ended without a result (this computer restarted, or it was killed)")
    res = s["result"]
    ui.emit({"id": bid, "state": s["state"], "result": {k: v for k, v in res.items() if k != "ended"}})
    print(res.get("output") or "", end="")
    if res.get("error"):
        ui.warn(res["error"])
    (ui.ok if res["ok"] else ui.bad)(f"{bid}: {res['status']}" + ("" if res["ok"] else f", exit {res['exit']}"))
    return int(res["exit"])


def wait_job(jid: str, seconds: float, layout: config.Layout) -> int:
    from ..client import Client
    c, end = Client(layout).ensure(), time.time() + seconds
    while (j := c.request("GET", f"/jobs/{jid}"))["state"] in ("queued", "running"):
        if time.time() >= end:
            ui.emit({"id": jid, "state": j["state"], "line": c.request("GET", f"/jobs/{jid}/status").get("line")})
            raise not_yet(f"{jid} is {j['state']}", seconds)
        time.sleep(0.5)
    ui.emit({"id": jid, "state": j["state"], "rc": j["rc"], "title": j["title"]})
    (ui.ok if j["state"] == "done" else ui.bad)(f"{jid}: {j['state']}")
    return 0 if j["state"] == "done" else int(j["rc"] or 1)


def wait_run(rid: str, seconds: float, layout: config.Layout) -> int:
    from ..client import Client
    c, end = Client(layout).ensure(), time.time() + seconds
    while (r := c.request("GET", f"/runs/{rid}"))["state"] in ("queued", "running"):
        if time.time() >= end:
            ui.emit({"id": rid, "state": r["state"]})
            raise not_yet(f"{rid} is {r['state']}", seconds)
        time.sleep(0.5)
    ui.emit({k: r.get(k) for k in ("id", "state", "rc", "tests", "dir", "kept")})
    (ui.ok if r["state"] == "done" else ui.bad)(f"{rid}: {r['state']}")
    return 0 if r["state"] == "done" else int(r.get("rc") or 1)


# ---- screens ----------------------------------------------------------------------------------------

def matching(title: str, windows: list[dict]) -> list[dict]:
    return [w for w in windows if title.lower() in (w["title"] or "").lower()]


def wait_screen(a, layout: config.Layout) -> int:
    from . import screencmds, winlist
    from ..client import Client, DaemonError
    c, end = Client(layout).ensure(), time.time() + a.timeout
    out: dict = {"ref": a.what}
    title = a.window or a.gone
    if title:
        while True:
            ws = winlist.windows(a.what, layout)["windows"]
            hits = matching(title, ws)
            if bool(hits) == bool(a.window):
                break
            if time.time() >= end:
                ui.emit({**out, "windows": ws})
                raise not_yet(f"no window has {title!r} in its title" if a.window else f"{title!r} is still there", a.timeout)
            time.sleep(1)
        out["windows"] = hits if a.window else ws
        for w in hits:
            print(winlist.line(w))
    else:
        if a.change and a.timeout < 1:
            a.timeout = 1
        at = screencmds.where(a.what, layout)
        still = 0 if a.change else min(max(0.5, a.still or 2.0), 10)
        while True:
            left = end - time.time()
            if left <= 0:
                ui.emit(out)
                raise not_yet("its screen hasn't changed" if a.change else "its screen is still moving", a.timeout)
            try:
                # In pieces: a request of wjtestd's is short, a wait needn't be.
                r = c.request("GET", f"{at}/screen-wait?still={still:g}&for={max(still + 1, min(left, 30)):g}", timeout=90)
            except DaemonError as e:
                ui.die(e.args[0])
            if r["ok"]:
                break
        out["waited"] = "change" if a.change else "still"
    if a.shot:
        view = screencmds.view_args(a)
        f = screencmds.take(c, screencmds.where(a.what, layout), a.what, a.shot, view)
        out["file"] = str(f)
        if view and screencmds.take.info:
            out["view"] = screencmds.take.info
        print(f)
    ui.emit(out)
    return 0

