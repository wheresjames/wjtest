"""wjtest agent (what AI agents may do here) and wjtest agent-info (their guide)."""

from __future__ import annotations

import contextlib
import re
from pathlib import Path

from .. import agents, config, ui
from .. import util

GUIDE = """\
wjtest, for AI agents
=====================
wjtest runs commands and desktop apps on other systems: containers and VMs, each made fresh.

1. Run a command (the current folder is copied in; the exit status is the command's own):
     wjtest --json run --on <target> -- '<command>'
   <target>: a container, a machine, <env>@<target>, image:<ref> or host. --no-src: without the folder.
   Read it later: wjtest runs show <run>; wjtest runs log <run>
2. Use a desktop in a container (the container stays until removed):
     wjtest term --on <container> --desktop --keep -- '<start the app> >/tmp/app.log 2>&1 &'
     An agent's terminal brings no folder unless asked: --map maps this folder in (what the
     command changes there changes the user's files), --copy copies it (nothing comes back).
     Ask for it only when the app comes from the folder (./build/myapp); prefer --copy.
     The container's name: wjtest container ps. Use container:<name> below.
     Remove it when finished: wjtest container stop <name>
     (GNOME on Wayland has no screen in a container: use another desktop, or a VM.)
   Or in a VM:
     wjtest lease <machine>            prints its ref when it's ready (another computer's:
                                       <computer>/<machine>, as "elsewhere" below lists them); then
     wjtest ssh <ref> -- '<command>'   wjtest cp <file> <ref>:<path>   wjtest release <ref>
3. See and use a screen (<ref>, or container:<name>). Coordinates are pixels of the picture:
     wjtest shot <ref> -o s.png        wjtest click <ref> X Y --shot s.png
     wjtest type <ref> 'text' --enter  wjtest key <ref> ctrl+s
     wjtest windows <ref>              what's open, and where (no guessing needed)
     wjtest find <ref> Save            where a button or text is; wjtest click <ref> --on Save
     wjtest elements <ref>             every button, field and menu, and where (accessibility)
     wjtest shot <ref> --max-size 1024 smaller pictures (--region X,Y,W,H, --window TITLE); click
                                       the same flags and X Y are that picture's pixels
     wjtest wait <ref> --window Save   until a window is there (or --gone, --still, --change)
   Don't sleep: wait.
   An Android device on a computer ("android devices" below: the versions installed there):
     wjtest lease android-35@host      prints its ref, host/<serial> (<computer>/android-35@host:
                                       another computer's); shot, click, type, find, elements and
                                       wait work on it as above. A click is a tap, --right a long
                                       press, --drag a swipe; no pointer to move, no middle button.
     wjtest key <ref> back             back, home, app_switch, menu, power, volume_up, volume_down
     wjtest windows <ref>              its activities, the one in front first (no window places)
     wjtest android install <ref> app.apk   then: android start <ref> <package>, android stop
                                       <ref> <package>, android log <ref> [<package>] (logcat)
     wjtest ssh <ref> -- '<command>'   adb shell, as Android's shell user (no SSH, no wjtest cp)
     wjtest release <ref>              stops it
     A phone joined to a computer (host/<name>) is real hardware: using it is the user's to
     allow (screen). An agent's devices count with its VMs.
4. Long commands: add --detach. It prints an id at once, and the command goes on by itself:
     id=$(wjtest vm create debian-13 --detach)
     wjtest wait $id                   its result; exit status 75 means not yet: wait again
5. Read results
   --json on any command puts ONE object on stdout, always this shape (logs go to stderr):
     {"ok", "status", "exit", "command", "data", "output", "error"}
   status: done, failed, usage, error, busy, refused or cancelled
   Exit status: 0 worked; 1 what it ran failed (run, ssh, task: its own status); 2 wrong usage;
   70 wjtest couldn't do it; 75 busy: try later; 77 not allowed: ask the user, don't work around it
6. Rules
   - Stop and delete only what this session made. When finished: wjtest agent cleanup
   - Before anything that deletes, look first: add --dry-run.
   - An agent's VMs and containers are limited in number and time (below). More than that is the user's to allow.
   - What the user allowed for a while: --json results carry "allowed_for" ({permission: seconds left}).
     When it's down to minutes and more time is needed, tell the user; only the user can extend it.
More: wjtest help <command>. An MCP server of the same: wjtest mcp
"""


def info(layout: config.Layout) -> dict:
    from ..containers import envs
    from ..catalog import guests
    from . import jsonviews
    from .. import util
    agent = agents.current()
    n, hours = agents.limits()

    def attempt(fn, default):
        try:
            return fn()
        except Exception:  # noqa: BLE001 - one thing that can't be listed doesn't hide the rest
            return default
    engine = attempt(util.engine, None)
    return {"agent": agent, "limits": {"vms": n, "containers": agents.container_limit(), "hours": hours},
            "permissions": agents.permissions(layout),
            "machines": attempt(lambda: [m for m in jsonviews.machines_list(layout) if not m["physical"]], []) if guests.names() else [],
            "containers": attempt(lambda: jsonviews.containers_list(layout), []) if engine else [],
            "environments": [{"name": e["name"], "tools": e["toolsets"],
                              "on": [{"target": x["target"].removeprefix("vm:"), "alias": x["alias"], "state": x["state"]} for x in e["on"]]}
                             for e in attempt(envs.list_envs, [])],
            "elsewhere": attempt(lambda: elsewhere(layout), {}),
            "android": attempt(lambda: android_here(layout), {}),
            "made": [x["what"] for x in agents.list_made(layout, agent)] if agent else []}


def android_here(layout: config.Layout) -> dict:
    """Android for an agent: the versions this computer starts a device of (android-<API>@host)
    and each other computer's it uses (<computer>/android-<API>@host), the devices running here,
    the phones joined here (using one needs screen) and the kept devices."""
    from ..mobile import android, phones
    held = {p["serial"]: (phones.holder(p["serial"], layout) or {}).get("holder", "") for p in phones.joined(layout)}
    return {"versions": [f"android-{api}" for api in sorted(android.installed_apis(layout))],
            "elsewhere": android_elsewhere(layout),
            "running": [{"ref": f"{android.HOST}/{d['serial']}", "device": d["device"], "holder": d["holder"]}
                        for d in android.host_devices(layout)],
            "phones": [{"ref": f"{android.HOST}/{p['name']}", "model": " ".join(x for x in (p.get("make"), p.get("model")) if x),
                        "held_by": held.get(p["serial"], "")} for p in phones.joined(layout)],
            "kept": [{"name": k["name"], "device": k.get("device", ""), "owner": k.get("owner", "")}
                     for k in android.kept_devices(layout)]}


def android_elsewhere(layout: config.Layout) -> dict:
    """The Android versions each other computer this one uses starts a device of ({computer:
    ["android-35", ...]}), those that answer."""
    from ..catalog import placement
    from ..client import Client, DaemonError
    c = Client(layout).ensure()
    if not c.request("GET", "/nodes", timeout=10):
        return {}
    out = {}
    for x in placement.locations(c):
        if x.name == placement.LOCAL or not x.online:
            continue
        with contextlib.suppress(DaemonError, OSError, ValueError):
            apis = c.request("GET", f"/nodes/{x.name}/android/targets", timeout=15).get("apis") or []
            if apis:
                out[x.name] = [f"android-{a}" for a in sorted(apis)]
    return out


def elsewhere(layout: config.Layout) -> dict:
    """The built machines of the other computers this one uses ({computer: [machine, ...]}, or
    an "offline: ..." string), read-only: what `wjtest machine list --node NAME` shows, so an
    agent needn't lease one to find out what's there."""
    from ..catalog import placement
    from ..client import Client
    c = Client(layout).ensure()
    if not c.request("GET", "/nodes", timeout=10):
        return {}
    return {x.name: ([m["name"] for m in x.info.get("machines", []) if m.get("built")] if x.online
                     else f"offline: {x.error}")
            for x in placement.locations(c) if x.name != placement.LOCAL}


BEGIN, END = "<!-- wjtest: begin (wjtest agent-info --write) -->", "<!-- wjtest: end -->"
SKILL_HEAD = """---
name: wjtest
description: Run commands, tests and desktop apps on fresh containers and VMs with wjtest, and see and use their
  screens (screenshots, clicks, typing). Use it to build or test on another system, or to try a GUI.
---
"""


def written(guide: str, skill: bool) -> str:
    """The guide as it goes in a project's file: what to run first, and the guide itself."""
    body = (f"{BEGIN}\n## wjtest\n\nThis project's builds and tests run on fresh containers and VMs with wjtest. "
            "Before using it, run `wjtest agent-info`: what's on this computer, and what an agent may do there. "
            "An agent that speaks MCP can use `wjtest mcp` instead (its tools give screenshots back as images).\n\n"
            f"```text\n{guide}```\n{END}\n")
    return SKILL_HEAD + "\n" + body if skill else body


def write_guide(path: Path) -> str:
    """The guide into a file: its own part of an AGENTS.md or CLAUDE.md (replaced, the rest kept),
    or a whole SKILL.md. What it did, said."""
    skill = path.name == "SKILL.md"
    text = path.read_text() if path.is_file() else ""
    if skill and text and BEGIN not in text:
        ui.die(f"{path} is another skill's: wjtest writes a SKILL.md of its own (e.g. .claude/skills/wjtest/SKILL.md)")
    new = written(GUIDE, skill)
    if skill:
        out, did = new, "written" if not text else "brought up to date"
    elif BEGIN in text and END in text:
        start, end = text.index(BEGIN), text.index(END) + len(END)
        out, did = text[:start] + new.rstrip("\n") + text[end:], "brought up to date"
    else:
        out, did = (text.rstrip("\n") + "\n\n" if text.strip() else "") + new, "added" if text else "written"
    if out != text:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(out)
    return did if out != text else "already up to date"


def agent_info(argv: list[str], layout: config.Layout) -> int:
    p = util.Parser(prog="wjtest agent-info", description="A guide for AI agents, and what's on this computer.")
    p.add_argument("--write", metavar="FILE", help="put the guide in a project's AGENTS.md or CLAUDE.md (its own part, "
                   "replaced next time; the rest stays), or a skill's SKILL.md (.claude/skills/wjtest/SKILL.md)")
    o = p.parse_args(argv)
    if o.write:
        f = Path(o.write)
        did = write_guide(f)
        ui.emit({"file": str(f.resolve()), "done": did})
        ui.ok(f"{f}: wjtest's guide {did}")
        return 0
    d = info(layout)
    ui.emit({**d, "guide": GUIDE})
    print(GUIDE)
    print("On this computer")
    print("  containers built:", " ".join(x["name"] for x in d["containers"] if x["built"]) or "none (they build on first use)")
    print("  machines built:  ", " ".join(x["name"] for x in d["machines"] if x["built"]) or "none (wjtest machine available)")
    for node, ms in (d.get("elsewhere") or {}).items():
        print(f"  on {node}:" + (f" {ms}" if isinstance(ms, str) else " " + (" ".join(f"{node}/{m}" for m in ms) or "no machines built")))
    for e in d["environments"]:
        on = ", ".join(x["target"] + (f" as {x['alias']}" if x["alias"] else "") for x in e["on"]) or "nothing"
        print(f"  environment {e['name']}: {' '.join(e['tools'])} (on {on})")
    a = d.get("android") or {}
    if a.get("versions") or a.get("phones") or a.get("elsewhere"):
        print("  android devices: " + (" ".join(f"{v}@host" for v in a.get("versions", [])) or "none installed here"))
        for node, vs in (a.get("elsewhere") or {}).items():
            print(f"  android devices on {node}: " + " ".join(f"{node}/{v}@host" for v in vs))
        for ph in a.get("phones", []):
            print(f"  phone {ph['ref']}: {ph['model'] or 'a phone'}" + (f", held by {ph['held_by']}" if ph["held_by"] else ""))
        for k in a.get("kept", []):
            print(f"  kept device {k['name']}: {k['device']}" + (f" ({k['owner']}'s)" if k["owner"] else ""))
    print(f"  caller: {d['agent'] or 'a person, not an agent'}")
    if d["agent"]:
        print(f"  limits: {d['limits']['vms']} VMs or Android devices and {d['limits']['containers']} containers at once, "
              f"{d['limits']['hours']:g} hours each")
        yes = [k for k, v in d["permissions"].items() if v]
        print(f"  extra permissions: {', '.join(yes) or 'none'}")
        if d["made"]:
            print(f"  made: {', '.join(d['made'])}")
    return 0


def running(layout: config.Layout, agent: str = "") -> list[dict]:
    """What agents (or one) have running: {what, name, agent}."""
    from . import background
    from .. import util
    from ..client import Client
    from ..run import groups, networks
    c = Client(layout).ensure()

    def theirs(a: str) -> bool:
        return bool(a) and (not agent or a == agent)
    out = [{"what": "background command", "name": b["id"], "agent": b["agent"]} for b in background.listing(layout)
           if b["state"] == "running" and theirs(b["agent"])]
    for j in c.request("GET", "/jobs?limit=200"):
        # A job that shuts a VM down or deletes it is cleaning up already: stopped, it would leave it running.
        ending = (j.get("argv") or [])[:1] == ["vm"] and (j.get("argv") or ["", ""])[1:2] in (["down"], ["discard"], ["kill"], ["rm"])
        if j["state"] in ("queued", "running") and not ending and theirs(j.get("agent") or ""):
            out.append({"what": "job", "name": j["id"], "agent": j["agent"]})
    for r in c.request("GET", "/runs?limit=200"):
        if r.get("kept") and theirs(r.get("agent") or ""):
            out.append({"what": "kept run", "name": r["id"], "agent": r["agent"]})
    for x in c.request("GET", "/leases"):
        a = ((x.get("info") or {}).get("client") or {}).get("agent", "")
        if theirs(a):
            device = str(x.get("target") or "").startswith("device:")
            serial = (x.get("info") or {}).get("serial")
            out.append({"what": "Android device" if device else "VM", "agent": a, "lease": x["id"],
                        "name": f"host/{serial}" if device and serial else x["ref"]})
    out += [{"what": "group", "name": r["name"], "agent": r["agent"]} for r in groups.records(layout) if theirs(r.get("agent") or "")]
    out += [{"what": "network", "name": r["name"], "agent": r["agent"]} for r in networks.records(layout)
            if theirs(r.get("agent") or "") and not r["own"]]
    e = util.engine()
    out += [{"what": "container", "name": x["name"], "agent": x["agent"]} for x in (agents.live_containers(layout, e, agent) if e else [])
            if not x["name"].startswith("wjtest-group-")]
    return out


def cleanup(layout: config.Layout, agent: str, me: str) -> int:
    from urllib.parse import quote

    from . import background
    from ..client import Client, DaemonError
    from ..run import groups, networks
    if me and agent and agent != me:
        raise agents.refuse(me, "others", f"ending what {agent} has running")
    agent = me or agent
    c, done, bad = Client(layout).ensure(), [], []
    seen: set[tuple[str, str]] = set()
    for _ in range(2):                     # ending one thing can leave another: what a stopped run kept
        for x in running(layout, agent):
            if (x["what"], x["name"]) in seen:
                continue
            seen.add((x["what"], x["name"]))
            try:
                if x["what"] == "background command":
                    background.cancel(layout, x["name"])
                elif x["what"] == "job":
                    c.request("DELETE", f"/jobs/{x['name']}")
                elif x["what"] == "kept run":
                    c.request("POST", f"/runs/{x['name']}/discard", timeout=120)
                elif x["what"] == "group":
                    groups.find(layout, x["name"]).down()
                elif x["what"] == "network":
                    networks.find(layout, x["name"]).down()
                elif x["what"] in ("VM", "Android device"):
                    c.request("DELETE", f"/leases/{x['lease']}", timeout=120)
                else:
                    c.request("DELETE", f"/docker/containers/{quote(x['name'])}", timeout=150)
            except (DaemonError, ui.Fatal) as e:
                bad.append({**x, "error": str(e)})
                ui.warn(f"{x['what']} {x['name']}: {e}")
                continue
            done.append(x)
            ui.log(f"ended: {x['what']} {x['name']}")
    ui.emit({"ended": done, "failed": bad})
    print(f"{len(done)} ended" + (f", {len(bad)} not" if bad else "") if done or bad else "nothing of an agent's is running")
    return ui.ERROR if bad else 0


def wait_answer(layout: config.Layout, rid: str, timeout: float) -> int:
    """Until the user answers a request: 0 allowed, 77 refused, 75 not yet."""
    import time
    end = time.time() + max(1.0, timeout)
    while True:
        r = agents.request(layout, rid)
        if not r:
            ui.die(f"no request {rid}")
        if r["state"] != "pending" or time.time() >= end:
            break
        time.sleep(1)
    ui.emit(r)
    if r["state"] == "granted":
        until = r.get("until")
        print(f"allowed: {r['what']} " + ("(until the user takes it back)" if until is None
                                         else f"(for {max(0, int((until - time.time()) // 60))} min)"))
        return 0
    if r["state"] == "pending":
        raise ui.Busy(f"{rid}: no answer yet; wait again")
    raise agents.NotAllowed(f"{rid}: the user {'refused' if r['state'] == 'denied' else 'did not answer in time'}")


def _seconds(s: str) -> float:
    m = re.fullmatch(r"(\d+(?:\.\d+)?)\s*(m|h|d)?", s.strip())
    if not m or float(m.group(1)) <= 0:
        ui.die("--for: a time, e.g. 30m, 2h or 1d", code=ui.USAGE)
    return float(m.group(1)) * {"m": 60, "h": 3600, "d": 86400, None: 60}[m.group(2)]


def agent(argv: list[str], layout: config.Layout) -> int:
    p = util.Parser(prog="wjtest agent", description="What AI agents may do with wjtest on this computer. A person's "
                                "commands have no such limits.")
    sub = p.add_subparsers(dest="do")
    sub.add_parser("status", help="the limits, what's allowed, and what agents made")
    a = sub.add_parser("allow", help="let agents do more: " + "; ".join(f"{k}: {v}" for k, v in agents.PERMISSIONS.items()))
    a.add_argument("what", nargs="+", choices=list(agents.PERMISSIONS))
    a.add_argument("--for", dest="time", metavar="TIME", help="only for this long: 30m, 2h, 1d (default: until denied)")
    a = sub.add_parser("deny", help="revoke an allowance")
    a.add_argument("what", nargs="+", choices=list(agents.PERMISSIONS))
    a = sub.add_parser("limits", help="how many VMs at once, and hours for each")
    a.add_argument("--vms", type=int)
    a.add_argument("--containers", type=int)
    a.add_argument("--hours", type=float)
    a = sub.add_parser("cleanup", help="end what agents have running: VMs, containers, kept runs, background commands")
    a.add_argument("--agent", default="", help="only this one's (wjtest agent status)")
    sub.add_parser("requests", help="what agents have asked to be allowed, waiting for an answer")
    a = sub.add_parser("grant", help="allow what a request asks, for a while")
    a.add_argument("id", help="q-... (wjtest agent requests)")
    a.add_argument("--for", dest="time", default=f"{agents.GRANT_MIN}m", metavar="TIME",
                   help=f"how long (default {agents.GRANT_MIN}m)")
    a = sub.add_parser("refuse", help="say no to a request")
    a.add_argument("id")
    a = sub.add_parser("wait", help="an agent: wait for the user's answer to its request")
    a.add_argument("id", help="q-..., from the refusal")
    a.add_argument("--timeout", type=float, default=600, metavar="S", help="at most this long (default 600): exit status 75")
    o = p.parse_args(argv or ["status"])
    me = agents.current()
    if o.do == "wait":
        return wait_answer(layout, o.id, o.timeout)
    if o.do == "requests":
        rs = agents.requests(layout)
        ui.emit({"requests": rs})
        for r in rs:
            print(f"{r['id']}  {r['agent']:<28} {r['perm']:<7} {r['why']}")
        if not rs:
            print("no agent is waiting for an answer")
        return 0
    if o.do in ("grant", "refuse"):
        if me:
            raise agents.NotAllowed(f"answering a request is the user's, not an AI agent's ({me.split(':')[0]})")
        try:
            r = agents.answer(layout, o.id, o.do == "grant", _seconds(o.time) / 60 if o.do == "grant" else 0)
        except KeyError:
            ui.die(f"no request {o.id} (wjtest agent requests)")
        ui.emit(r)
        ui.log(f"{r['agent']} may {r['what']} for {o.time}" if o.do == "grant" else f"{r['agent']}: refused")
        return 0
    if o.do in ("allow", "deny", "limits") and me:
        raise agents.NotAllowed(f"wjtest agent {o.do} is the user's to run, in their own terminal, not an AI agent's ({me.split(':')[0]})")
    if o.do == "allow":
        for w in o.what:
            agents.allow(layout, w, _seconds(o.time) if o.time else None)
            ui.log(f"agents may now {agents.PERMISSIONS[w]}" + (f", for {o.time}" if o.time else " (until: wjtest agent deny " + w + ")"))
        return 0
    if o.do == "deny":
        for w in o.what:
            agents.deny(layout, w)
            ui.log(f"agents may not: {agents.PERMISSIONS[w]}")
        return 0
    if o.do == "cleanup":
        return cleanup(layout, o.agent, me)
    if o.do == "limits":
        if o.containers is not None:
            if o.containers < 0:
                ui.die("--containers: 0 or more", code=ui.USAGE)
            config.set_setting("agents", "max_containers", str(o.containers))
        if o.vms is not None:
            if o.vms < 0:
                ui.die("--vms: 0 or more", code=ui.USAGE)
            config.set_setting("agents", "max_vms", str(o.vms))
        if o.hours is not None:
            if o.hours <= 0:
                ui.die("--hours: more than 0", code=ui.USAGE)
            config.set_setting("agents", "max_hours", f"{o.hours:g}")
    n, hours = agents.limits()
    perms = agents.permissions(layout)
    made = agents.list_made(layout)
    ui.emit({"agent": me, "limits": {"vms": n, "containers": agents.container_limit(), "hours": hours}, "permissions": perms, "made": made})
    print(f"AI agents may have {n} VMs and {agents.container_limit()} containers at once, {hours:g} hours each")
    for k, v in perms.items():
        say = "allowed" if v is True else f"allowed for {v // 60 + 1} more min" if v else "not allowed"
        print(f"  {k:<8} {say:<24} {agents.PERMISSIONS[k]}")
    if made:
        print("made by agents:")
        for x in made:
            print(f"  {x['what']:<36} {x['agent']}")
    return 0
