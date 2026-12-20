"""wjtest mcp: wjtest as an MCP server on stdin and stdout, for AI agents that speak MCP
(docs/agents.md).

Each tool runs a wjtest command with --json, as the agent would in its terminal: the same rules
(agents.py: it's known as the agent its program says it is), the same limits, and the same one
JSON object, given back as the tool's text. A picture of a screen (shot, and click, type, key and
wait with shot) comes back as an image too, so the agent sees it without reading a file.

Pictures are made smaller (MAX_SIZE, or the call's max_size, region or window) and the server
keeps what each screen's last picture showed: X and Y of a click are that picture's pixels, made
the screen's here. A call the agent may not make asks the user (agents.ask) and waits a while for
their answer, then makes it. A long call (a client that gives a progressToken) says how it goes
in notifications/progress: wjtest's log lines. Runs are resources: wjtest://run/<id>, its /log,
its /report and its /artifacts/<path>.

MCP's stdio transport: JSON-RPC 2.0, one message a line. Calls run each in a thread of its own,
so a long one doesn't hold up the rest, and a client's notifications/cancelled stops its command.
"""

from __future__ import annotations

import base64
import json
import os
import subprocess
import sys
import tempfile
import re
import threading
from pathlib import Path

from .. import __version__
from .. import util

MAX_SIZE = 1280            # a picture's longest side, unless a call asks otherwise (0: as the screen is)
ASK_WAIT = 120             # seconds a call waits for the user to answer its request

# The protocol versions this server speaks, newest last: a client's own when it's one of them.
VERSIONS = ("2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25")

INSTRUCTIONS = """\
wjtest runs commands and desktop apps on fresh containers and VMs. Start with wjtest_guide: what's
on this computer and what agents are allowed to do. Each tool gives back wjtest's one JSON object ({ok, status,
exit, data, output, error}); status refused (exit 77) means ask the user, don't work around it;
busy (75) means try later; a refusal asks the user and waits a while for their answer. Pictures
come back smaller: X and Y are always pixels of the last picture of that screen. Find a button
with wjtest_find (or click it with on: "Save") before guessing from a picture. Long commands:
detach: true, then wjtest_wait with the id. An Android device: wjtest_lease android-35@host, the screen
tools on its ref, wjtest_app for its apps. Stop and delete only what the session made; when finished,
run wjtest_cleanup."""

_REF = {"type": "string", "description": "a VM's ref (<machine>/<lease>, from wjtest_lease), container:<name>, an "
        "Android device's (host/<serial>, from wjtest_lease android-35@host), or a phone's joined to a computer "
        "(host/<name>: real hardware, the user's to allow)"}
_SHOT = {"type": "boolean", "description": "a picture of the screen after it, given back as an image"}
_DETACH = {"type": "boolean", "description": "start it in the background and give back its id at once (then wjtest_wait)"}
_VIEW = {"region": {"type": "array", "items": {"type": "integer"}, "minItems": 4, "maxItems": 4,
                    "description": "only this part of the screen: [x, y, width, height] in the screen's pixels"},
         "window": {"type": "string", "description": "only the window with this in its title"},
         "max_size": {"type": "integer", "description": f"the picture's longest side at most (default {MAX_SIZE}; 0: full size)"}}


def _tool(name: str, about: str, props: dict, required: list[str], read_only: bool = False) -> dict:
    t = {"name": name, "description": about,
         "inputSchema": {"type": "object", "properties": props, "required": required, "additionalProperties": False}}
    if read_only:
        t["annotations"] = {"readOnlyHint": True}
    return t


TOOLS = [
    _tool("wjtest_guide", "The guide for agents, what's on this computer (machines, containers, environments), "
          "and this agent's limits and permissions. Call it first.", {}, [], read_only=True),
    _tool("wjtest_run", "Run a command on a target (a container, a machine, <env>@<target>, image:<ref> or host), "
          "with the current folder copied in unless no_src. Its exit status is the command's own.",
          {"target": {"type": "string"}, "command": {"type": "string", "description": "a shell command"},
           "no_src": {"type": "boolean"}, "timeout": {"type": "string", "description": "a time limit: 10m, 1h"},
           "detach": _DETACH}, ["target", "command"]),
    _tool("wjtest_lease", "A fresh VM of a machine, held until released (or its time is up); android-35@host (or "
          "<computer>/android-35@host): an Android device on that computer. Gives back its ref.",
          {"machine": {"type": "string"}, "detach": _DETACH}, ["machine"]),
    _tool("wjtest_release", "Release a VM or Android device leased before (it ends).", {"ref": _REF}, ["ref"]),
    _tool("wjtest_ssh", "Run a command in a VM (an Android device: adb shell, as its shell user).", {"ref": _REF, "command": {"type": "string"}}, ["ref", "command"]),
    _tool("wjtest_cp", "Copy a file (or with recursive, a folder) in or out: <ref>:<path> on one side.",
          {"source": {"type": "string"}, "dest": {"type": "string"}, "recursive": {"type": "boolean"}}, ["source", "dest"]),
    _tool("wjtest_desktop", "A container's desktop with an app running on it: gives back its ref (container:<name>) "
          "for wjtest_shot, wjtest_click and the rest. Stop it with wjtest_command [\"container\", \"stop\", <name>].",
          {"target": {"type": "string", "description": "a container with a desktop (wjtest_guide: containers)"},
           "command": {"type": "string", "description": "the app to start, e.g. xterm, or ./build/myapp (with folder)"},
           "folder": {"type": "string", "enum": ["none", "copy", "map"],
                      "description": "the current folder in the container: none (the default), copy (a copy: "
                                     "nothing comes back), map (the folder itself: what the app changes, changes "
                                     "the user's files). Only when the app comes from it; prefer copy"}},
          ["target", "command"]),
    _tool("wjtest_shot", "A picture of a screen, given back as an image (made smaller: X and Y elsewhere are its pixels).",
          {"ref": _REF, **_VIEW}, ["ref"], read_only=True),
    _tool("wjtest_click", "Click on a screen at X, Y (pixels of the last picture of it), or on the element or text "
          "named by on.",
          {"ref": _REF, "x": {"type": "integer"}, "y": {"type": "integer"},
           "on": {"type": "string", "description": "instead of x and y: a button, field or text with this in its name (wjtest_find)"},
           "role": {"type": "string", "description": "with on: only an element of this role (push button, menu item ...)"},
           "button": {"type": "string", "enum": ["left", "right", "middle"]}, "double": {"type": "boolean"},
           "move": {"type": "boolean", "description": "only move the pointer there"},
           "drag_to": {"type": "array", "items": {"type": "integer"}, "minItems": 2, "maxItems": 2},
           "scroll": {"type": "string", "enum": ["up", "down"]}, "shot": _SHOT}, ["ref"]),
    _tool("wjtest_type", "Type text on a screen (as on a US keyboard; in_session: by the desktop itself, any layout "
          "and any character, on a container or a Linux VM).",
          {"ref": _REF, "text": {"type": "string"}, "enter": {"type": "boolean"}, "in_session": {"type": "boolean"},
           "shot": _SHOT}, ["ref", "text"]),
    _tool("wjtest_key", "Press keys on a screen: return, ctrl+s, alt+f4; an Android device's: back, home, "
          "app_switch, menu, power, volume_up, volume_down.",
          {"ref": _REF, "keys": {"type": "array", "items": {"type": "string"}, "minItems": 1}, "shot": _SHOT}, ["ref", "keys"]),
    _tool("wjtest_windows", "The open windows on a screen: title, app, position and size (an Android device: its "
          "activities, the one in front first).", {"ref": _REF}, ["ref"],
          read_only=True),
    _tool("wjtest_find", "Where some text is on a screen: a button, field or label with it in its name (the "
          "accessibility tree), else read off the picture. Cheaper than a picture. Gives back x, y as the last picture's pixels.",
          {"ref": _REF, "text": {"type": "string"}, "role": {"type": "string"}, "window": {"type": "string"}},
          ["ref", "text"], read_only=True),
    _tool("wjtest_elements", "Every button, field, menu and label on a screen (its accessibility tree), each with its "
          "place (cx, cy: as the last picture's pixels).",
          {"ref": _REF, "window": {"type": "string", "description": "only the window with this in its title"},
           "max": {"type": "integer", "description": "elements at most (default 400)"}}, ["ref"], read_only=True),
    _tool("wjtest_compare", "What changed on a screen since its last picture here: the share changed, where, and the "
          "new picture with the changes outlined.", {"ref": _REF}, ["ref"], read_only=True),
    _tool("wjtest_wait", "Wait: for a screen (still, change, a window, a window gone), or for a background command, "
          "job or run (id) to end. Exit status 75: not yet, wait again. Don't sleep: wait.",
          {"ref": _REF, "id": {"type": "string", "description": "b-..., j-... or r-..."},
           "still": {"type": "number", "description": "seconds with nothing moving"}, "change": {"type": "boolean"},
           "window": {"type": "string"}, "gone": {"type": "string"}, "timeout": {"type": "number"}, "shot": _SHOT}, []),
    _tool("wjtest_app", "An app on an Android device: install an APK (a file on this computer: gives back the "
          "packages it added), start or stop a package, or read the device's log (logcat; with package, the app's own).",
          {"ref": _REF, "action": {"type": "string", "enum": ["install", "start", "stop", "log"]},
           "apk": {"type": "string", "description": "install: the APK's path"},
           "package": {"type": "string", "description": "start and stop (and log): the app's package, e.g. com.example.app"},
           "activity": {"type": "string", "description": "start: this activity (.MainActivity) instead of its launcher's"},
           "lines": {"type": "integer", "description": "log: its last lines at most (default 200)"}}, ["ref", "action"]),
    _tool("wjtest_jobs", "What runs in the background: background commands and wjtestd's jobs.", {}, [], read_only=True),
    _tool("wjtest_cancel", "Stop a background command or a job (one it started).", {"id": {"type": "string"}}, ["id"]),
    _tool("wjtest_cleanup", "End what this agent has running: VMs, containers, kept runs, background commands. "
          "dry_run: what it would end.", {"dry_run": {"type": "boolean"}}, []),
    _tool("wjtest_command", "Any other wjtest command, as its words (without wjtest and --json): e.g. "
          "[\"container\", \"ps\"], [\"runs\", \"show\", \"r-1\"], [\"machine\", \"available\"]. wjtest help --all lists them.",
          {"args": {"type": "array", "items": {"type": "string"}, "minItems": 1}}, ["args"]),
]


def view_words(a: dict, last: dict | None = None) -> list[str]:
    """A picture's --region, --window and --max-size: the call's, else as the screen's last picture
    (so a picture after a click is like the one clicked on), else MAX_SIZE."""
    if a.get("region"):
        words = ["--region", ",".join(str(int(x)) for x in a["region"])]
    elif a.get("window"):
        words = ["--window", str(a["window"])]
    elif last and last.get("region") and last.get("screen") and last["region"] != [0, 0, *last["screen"]]:
        words = ["--region", ",".join(map(str, last["region"]))]
    else:
        words = []
    size = a.get("max_size")
    if size is None:
        size = MAX_SIZE
    return words + (["--max-size", str(int(size))] if size else [])


def argv_for(name: str, a: dict, shot: str, last: dict | None = None) -> list[str]:
    """A tool's call as wjtest's words; shot: the file a picture goes to, when it wants one; last:
    what the screen's last picture showed (its X and Y are made the screen's)."""
    def flag(key: str, *words: str) -> list[str]:
        return list(words) if a.get(key) else []
    detach = flag("detach", "--detach")
    if name == "wjtest_guide":
        return ["agent-info"]
    if name == "wjtest_desktop":
        app = f"{a['command']} >/tmp/wjtest-app.log 2>&1 &"
        folder = {"copy": ["--copy"], "map": ["--map"]}.get(str(a.get("folder") or "none"), ["--no-map"])
        return ["term", "--on", a["target"], "--desktop", "--keep", *folder, "--", app]
    if name == "wjtest_run":
        return ["run", "--on", a["target"], *flag("no_src", "--no-src"),
                *(["--timeout", str(a["timeout"])] if a.get("timeout") else []), *detach, "--", a["command"]]
    if name == "wjtest_lease":
        return ["lease", a["machine"], *detach]
    if name == "wjtest_release":
        return ["release", a["ref"]]
    if name == "wjtest_ssh":
        return ["ssh", a["ref"], "--", a["command"]]
    if name == "wjtest_cp":
        return ["cp", *flag("recursive", "-r"), a["source"], a["dest"]]
    if name in ("wjtest_shot", "wjtest_compare"):
        return ["shot", a["ref"], "-o", shot, *view_words(a, last if name == "wjtest_compare" else None)]
    after = ["--shot", shot, *view_words({}, last)] if shot else []
    if name == "wjtest_click":
        how = {"right": ["--right"], "middle": ["--middle"]}.get(a.get("button") or "", [])
        if a.get("on"):
            where = ["--on", str(a["on"]), *(["--role", str(a["role"])] if a.get("role") else [])]
        elif a.get("x") is None or a.get("y") is None:
            raise ValueError("x and y, or on")
        else:
            where = [str(v) for v in screen_xy(a["x"], a["y"], last)]
        drag = ["--drag", *map(str, screen_xy(*a["drag_to"], last))] if a.get("drag_to") else []
        # X and Y are made the screen's here: the view words are only for the picture after.
        return ["click", a["ref"], *where, *how, *flag("double", "--double"), *flag("move", "--move"),
                *drag, *(["--scroll", a["scroll"]] if a.get("scroll") else []),
                *(["--screen-xy"] if after and not a.get("on") else []), *after]
    if name == "wjtest_type":
        return ["type", a["ref"], a["text"], *flag("enter", "--enter"), *flag("in_session", "--in-session"),
                *([] if a.get("in_session") else after)]
    if name == "wjtest_key":
        return ["key", a["ref"], *a["keys"], *after]
    if name == "wjtest_windows":
        return ["windows", a["ref"]]
    if name == "wjtest_find":
        return ["find", a["ref"], a["text"], *(["--role", a["role"]] if a.get("role") else []),
                *(["--window", a["window"]] if a.get("window") else [])]
    if name == "wjtest_elements":
        return ["elements", a["ref"], *(["--window", a["window"]] if a.get("window") else []),
                *(["--max", str(int(a["max"]))] if a.get("max") else [])]
    if name == "wjtest_wait":
        if not (a.get("ref") or a.get("id")):
            raise ValueError("a ref (a screen) or an id (a background command, job or run)")
        if a.get("id"):
            return ["wait", a["id"], *(["--timeout", f"{a['timeout']:g}"] if a.get("timeout") else [])]
        what = (["--still", f"{a['still']:g}"] if a.get("still") else ["--change"] if a.get("change") else
                ["--window", a["window"]] if a.get("window") else ["--gone", a["gone"]] if a.get("gone") else ["--still"])
        return ["wait", a["ref"], *what, *(["--timeout", f"{a['timeout']:g}"] if a.get("timeout") else []), *after]
    if name == "wjtest_app":
        return app_words(a)
    if name == "wjtest_jobs":
        return ["jobs"]
    if name == "wjtest_cancel":
        return ["cancel", a["id"]]
    if name == "wjtest_cleanup":
        return ["agent", "cleanup", *flag("dry_run", "--dry-run")]
    if name == "wjtest_command":
        words = [str(x) for x in a["args"]]
        if words[:1] in (["mcp"], ["--json"]):
            raise ValueError("a command's words, without --json (and not mcp)")
        return words
    raise ValueError(f"no tool {name}")


def app_words(a: dict) -> list[str]:
    """wjtest_app's call as `wjtest android` words."""
    act, ref = str(a.get("action") or ""), a["ref"]
    if act == "install":
        if not a.get("apk"):
            raise ValueError("install: apk, the APK's path")
        return ["android", "install", ref, str(Path(str(a["apk"])).expanduser())]
    if act == "log":
        return ["android", "log", ref, *([str(a["package"])] if a.get("package") else []),
                *(["--lines", str(int(a["lines"]))] if a.get("lines") else [])]
    if act not in ("start", "stop"):
        raise ValueError("action: install, start, stop or log")
    if not a.get("package"):
        raise ValueError(f"{act}: package, the app's (com.example.app)")
    return ["android", act, ref, str(a["package"]), *([str(a["activity"])] if act == "start" and a.get("activity") else [])]


def screen_xy(x, y, last: dict | None) -> tuple[int, int]:
    """A point of the screen's last picture, as the screen's pixels."""
    if not last:
        return int(x), int(y)
    s = float(last.get("scale") or 1.0)
    rx, ry = (last.get("region") or [0, 0])[:2]
    return int(round(rx + float(x) / s)), int(round(ry + float(y) / s))


def picture_xy(x, y, last: dict | None) -> tuple[int, int]:
    """A point of the screen, as its last picture's pixels."""
    if not last:
        return int(x), int(y)
    s = float(last.get("scale") or 1.0)
    rx, ry = (last.get("region") or [0, 0])[:2]
    return int(round((float(x) - rx) * s)), int(round((float(y) - ry) * s))


def as_picture(items: list, last: dict | None) -> list:
    """Elements' (or found text's) places as the last picture's pixels."""
    if not last:
        return items
    out = []
    for e in items:
        if isinstance(e, dict) and "cx" in e:
            e = dict(e)
            e["x"], e["y"] = picture_xy(e["x"], e["y"], last)
            e["cx"], e["cy"] = picture_xy(e["cx"], e["cy"], last)
            s = float(last.get("scale") or 1.0)
            e["width"], e["height"] = max(1, round(e["width"] * s)), max(1, round(e["height"] * s))
        out.append(e)
    return out


class Server:
    def __init__(self, out=None, wjtest: list[str] | None = None, ask_wait: float = ASK_WAIT):
        self.out = out or sys.stdout
        self.wjtest = wjtest or [sys.executable, "-m", "wjtest"]
        self.lock = threading.Lock()
        self.running: dict[object, subprocess.Popen] = {}      # request id -> its command
        self.cancelled: set[object] = set()
        self.views: dict[str, dict | None] = {}                 # ref -> what its last picture showed
        self.pictures: dict[str, bytes] = {}                    # ref -> its last picture
        self.ask_wait = ask_wait
        self.steps: dict[object, int] = {}                      # progress token -> its last step

    def send(self, msg: dict) -> None:
        with self.lock:
            self.out.write(json.dumps({"jsonrpc": "2.0", **msg}) + "\n")
            self.out.flush()

    def serve(self, lines) -> None:
        for line in lines:
            line = line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except ValueError:
                self.send({"id": None, "error": {"code": -32700, "message": "not JSON"}})
                continue
            for m in msg if isinstance(msg, list) else [msg]:
                self.handle(m)

    def handle(self, m: dict) -> None:
        if not isinstance(m, dict):
            return
        method, mid, params = m.get("method"), m.get("id"), m.get("params") or {}
        if method is None:
            return                                              # a response to us: none asked for
        if method == "notifications/cancelled":
            self.cancel(params.get("requestId"))
            return
        if mid is None:
            return                                              # other notifications: nothing to do
        if method == "initialize":
            asked = params.get("protocolVersion")
            self.send({"id": mid, "result": {
                "protocolVersion": asked if asked in VERSIONS else VERSIONS[-1],
                "capabilities": {"tools": {"listChanged": False}, "resources": {"listChanged": False}},
                "serverInfo": {"name": "wjtest", "version": __version__}, "instructions": INSTRUCTIONS}})
        elif method == "ping":
            self.send({"id": mid, "result": {}})
        elif method == "tools/list":
            self.send({"id": mid, "result": {"tools": TOOLS}})
        elif method == "tools/call":
            threading.Thread(target=self.call, args=(mid, params), daemon=True).start()
        elif method in ("resources/list", "resources/templates/list", "resources/read"):
            threading.Thread(target=self.resource, args=(mid, method, params), daemon=True).start()
        else:
            self.send({"id": mid, "error": {"code": -32601, "message": f"no method {method}"}})

    def cancel(self, mid) -> None:
        with self.lock:
            self.cancelled.add(mid)
            p = self.running.get(mid)
        if p and p.poll() is None:
            p.terminate()

    def call(self, mid, params: dict) -> None:
        name, args = params.get("name", ""), params.get("arguments") or {}
        if name not in {t["name"] for t in TOOLS}:
            self.send({"id": mid, "error": {"code": -32602, "message": f"no tool {name}"}})
            return
        token = (params.get("_meta") or {}).get("progressToken")
        ref = str(args.get("ref") or "")
        last = self.views.get(ref)
        with tempfile.TemporaryDirectory(prefix="wjtest-mcp-") as tmp:
            wants = name in ("wjtest_shot", "wjtest_compare") or (args.get("shot") and not args.get("in_session"))
            shot = str(Path(tmp) / "screen.png") if wants else ""
            try:
                argv = argv_for(name, args, shot, last)
            except (KeyError, ValueError, TypeError) as e:
                self.send({"id": mid, "result": {"content": [{"type": "text", "text": f"{name}: {e}"}], "isError": True}})
                return
            res = self.run(mid, argv, token)
            if res.get("status") == "refused" and mid not in self.cancelled:
                res = self.asked(mid, argv, res, token)
            if mid in self.cancelled:
                return                                          # cancelled: no answer is sent
            picture = Path(shot).read_bytes() if shot and Path(shot).is_file() else None
            before = self.pictures.get(ref)
            if picture is not None and ref:
                data = res.get("data") if isinstance(res.get("data"), dict) else {}
                self.views[ref] = data.get("view")              # None: the screen's pixels, as they are
                self.pictures[ref] = picture
            res = trimmed(res, picture is not None)
            res = self.shaped(name, args, res, last)
            if soon := {k: v for k, v in (res.get("allowed_for") or {}).items() if v <= 300}:
                res["allowance_note"] = ("; ".join(f"{k} ends in {max(1, v // 60)} min" for k, v in soon.items())
                                         + ": the user allowed this for a while. If more time is needed, tell the user "
                                         "now; only the user can extend it (the Agents page or the tray).")
            if name == "wjtest_compare" and picture is not None:
                res, picture = compared(res, before, picture, last == self.views.get(ref))
            content = [{"type": "text", "text": json.dumps(res, separators=(",", ":"), default=str)}]
            if picture is not None:
                content.append({"type": "image", "mimeType": "image/png", "data": base64.b64encode(picture).decode()})
            self.send({"id": mid, "result": {"content": content, "structuredContent": res, "isError": not res.get("ok")}})

    def shaped(self, name: str, args: dict, res: dict, last: dict | None) -> dict:
        """A tool's result as the agent uses it: places as the last picture's pixels, a desktop's
        ref, a run's log as a resource."""
        data = res.get("data")
        if name == "wjtest_guide" and isinstance(data, dict):
            res["data"] = guide_data(data)
        elif name == "wjtest_desktop" and isinstance(data, dict) and data.get("container"):
            res["data"] = {"ref": f"container:{data['container']}", **data}
        elif name == "wjtest_find" and isinstance(data, dict):
            res["data"] = {**data, "found": as_picture(data.get("found") or [], last)}
        elif name == "wjtest_elements" and isinstance(data, dict):
            res["data"] = {**data, "elements": as_picture(data.get("elements") or [], last)}
        elif name == "wjtest_run" and isinstance(data, dict):
            for r in data.get("runs") or []:
                if r.get("id"):
                    r["log_uri"] = f"wjtest://run/{r['id']}/log"
        return res

    def asked(self, mid, argv: list[str], res: dict, token) -> dict:
        """Refused, and the user asked (agents.refuse): their answer waited for a while, and the
        call made again when they allow it."""
        m = re.search(r"\(request (q-[0-9a-f]{8})\)", res.get("error") or "")
        if not m or self.ask_wait <= 0:
            return res
        rid = m.group(1)
        self.progress(token, f"not allowed yet: asked the user ({rid}); waiting for their answer")
        got = self.run(mid, ["agent", "wait", rid, "--timeout", f"{self.ask_wait:g}"], None)
        if got.get("ok"):
            self.progress(token, "the user allowed it: doing it now")
            return self.run(mid, argv, token)
        if got.get("status") == "busy":
            res["error"] = (res.get("error") or "") + f" Still no answer after {self.ask_wait:g} s: wait again with " \
                f"wjtest_command [\"agent\", \"wait\", \"{rid}\"], then call this again."
        else:
            res["error"] = (res.get("error") or "") + " The user refused (or didn't answer in time): don't work around it."
        return res

    def progress(self, token, message: str) -> None:
        """notifications/progress for a call that asked for it (its progress only ever goes up)."""
        if token is None:
            return
        with self.lock:
            self.steps[token] = n = self.steps.get(token, 0) + 1
        self.send({"method": "notifications/progress", "params": {"progressToken": token, "progress": n, "message": message[:300]}})

    # ---- resources: runs' records, logs, reports and artifacts ----------------------------------
    def resource(self, mid, method: str, params: dict) -> None:
        try:
            if method == "resources/templates/list":
                result = {"resourceTemplates": [
                    {"uriTemplate": "wjtest://run/{id}", "name": "a run", "mimeType": "application/json"},
                    {"uriTemplate": "wjtest://run/{id}/log", "name": "a run's log", "mimeType": "text/plain"},
                    {"uriTemplate": "wjtest://run/{id}/report", "name": "a run's report", "mimeType": "text/markdown"},
                    {"uriTemplate": "wjtest://run/{id}/artifacts/{path}", "name": "one of a run's artifacts"}]}
            elif method == "resources/list":
                result = {"resources": resources_list()}
            else:
                result = {"contents": [read_resource(str(params.get("uri") or ""))]}
        except LookupError as e:
            self.send({"id": mid, "error": {"code": -32002, "message": str(e)}})
            return
        except Exception as e:  # noqa: BLE001 - an answer whatever happens
            self.send({"id": mid, "error": {"code": -32603, "message": f"{type(e).__name__}: {e}"}})
            return
        self.send({"id": mid, "result": result})

    def run(self, mid, argv: list[str], token=None) -> dict:
        """wjtest --json <argv>: its one object (or one made for it when it said none). Its log
        lines (stderr) are the call's progress, when the client asked for it."""
        p = subprocess.Popen([*self.wjtest, "--json", *argv], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, text=True, env={**os.environ, "WJTEST_MCP": "1"})
        with self.lock:
            self.running[mid] = p
        lines: list[str] = []

        def read_err():
            for ln in p.stderr:
                lines.append(ln)
                if token is not None and (said := ANSI.sub("", ln).strip()):
                    self.progress(token, said)
        t = threading.Thread(target=read_err, daemon=True)
        t.start()
        try:
            out = p.stdout.read()
            p.wait()
            t.join(5)
        finally:
            with self.lock:
                self.running.pop(mid, None)
        err = "".join(lines)
        try:
            res = json.loads(out.strip().splitlines()[-1])
            if isinstance(res, dict):
                # What it said on stderr (argparse's usage, a log's last lines): the why of a failure
                # that has none of its own.
                if not res.get("ok") and not res.get("error") and not (res.get("output") or "").strip() and err.strip():
                    res["error"] = err.strip()[-2000:]
                return res
        except (ValueError, IndexError):
            pass
        return {"ok": False, "status": "error", "exit": p.returncode, "command": argv, "data": None,
                "output": (out + err)[-4000:], "error": "wjtest gave back no result"}


ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]|\r")


def compared(res: dict, before: bytes | None, after: bytes, same_view: bool) -> tuple[dict, bytes]:
    """wjtest_compare's answer: the new picture against the last, and what changed outlined."""
    from . import screencmds
    if before is None:
        res["data"] = {"note": "no picture of this screen before this one: this is it (compare again later)"}
        return res, after
    if not same_view:
        res["data"] = {"note": "the last picture showed another part or size of the screen: this one is the start"}
        return res, after
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "diff.png"
        try:
            d = screencmds.compare(before, after, out)
        except ValueError as e:
            res["data"] = {"note": f"could not compare: {e}"}
            return res, after
        pic = out.read_bytes() if out.is_file() else after
    d.pop("diff", None)
    res["data"] = d
    return res, pic


def _client():
    from .. import config
    from ..client import Client
    return Client(config.Layout()).ensure()


def resources_list() -> list[dict]:
    """The last runs, each as its record and its log."""
    out = []
    for r in reversed(_client().request("GET", "/runs?limit=15")):
        what = f"{r.get('name') or r['id']} on {(r.get('target') or {}).get('name', '')}: {r['state']}"
        out.append({"uri": f"wjtest://run/{r['id']}", "name": r["id"], "description": what, "mimeType": "application/json"})
        out.append({"uri": f"wjtest://run/{r['id']}/log", "name": f"{r['id']} log", "description": what, "mimeType": "text/plain"})
    return out


def read_resource(uri: str) -> dict:
    """wjtest://run/<id>[/log | /report | /artifacts/<path>] as MCP contents."""
    from urllib.parse import quote

    from ..client import DaemonError
    m = re.fullmatch(r"wjtest://run/(r-[\w-]+)(?:/(log|report|artifacts/(.+)))?", uri)
    if not m:
        raise LookupError(f"no resource {uri} (wjtest://run/<id>, /log, /report, /artifacts/<path>)")
    rid, part, path = m.groups()
    c = _client()
    try:
        if not part:
            return {"uri": uri, "mimeType": "application/json", "text": json.dumps(c.request("GET", f"/runs/{rid}"), default=str)}
        if part == "log":
            raw = c.request("GET", f"/runs/{rid}/log", timeout=120)
            return {"uri": uri, "mimeType": "text/plain", "text": ANSI.sub("", raw.decode(errors="replace") if isinstance(raw, bytes) else str(raw))}
        if part == "report":
            for name, kind in (("wjtest-report.md", "text/markdown"), ("wjtest-report.html", "text/html")):
                try:
                    raw = c.request("GET", f"/runs/{rid}/files/{name}", timeout=60)
                except DaemonError:
                    continue
                return {"uri": uri, "mimeType": kind, "text": raw.decode(errors="replace") if isinstance(raw, bytes) else str(raw)}
            raise LookupError(f"{rid} has no report")
        raw = c.request("GET", f"/runs/{rid}/artifacts/{quote(path)}", timeout=120)
    except DaemonError as e:
        raise LookupError(str(e)) from None
    raw = raw if isinstance(raw, bytes) else json.dumps(raw).encode()
    try:
        return {"uri": uri, "mimeType": "text/plain", "text": raw.decode()}
    except UnicodeDecodeError:
        return {"uri": uri, "mimeType": "application/octet-stream", "blob": base64.b64encode(raw).decode()}


def trimmed(res: dict, picture: bool) -> dict:
    """The command's object as a tool gives it back, without what costs an agent's context for
    nothing: the words it was called with, the text printed when the data says it all, and where
    the picture was put (the picture is in the answer, and the file is gone)."""
    out = {k: v for k, v in res.items() if k != "command" or not res.get("ok")}
    data = out.get("data")
    if picture and isinstance(data, dict):
        out["data"] = data = {k: v for k, v in data.items() if k != "file"}
    if out.get("ok") and data not in (None, "", [], {}):
        out.pop("output", None)
    elif picture and out.get("output"):
        out["output"] = "\n".join(ln for ln in out["output"].splitlines() if not ln.endswith(".png"))
    if isinstance(data, dict) and any(isinstance(r, dict) and r.get("log_tail") for r in data.get("runs") or []):
        out.pop("output", None)                    # the runs' log_tail says it (and log_uri has it all)
    if out.get("output") == "":
        out.pop("output")
    if out.get("error") is None:
        out.pop("error", None)
    return out


def guide_data(d: dict) -> dict:
    """agent-info's lists, shorter: containers by name, built or not (and those whose desktop has
    no screen), environments as their tools, machines and Android without what's empty."""
    out = dict(d)
    cs = d.get("containers") or []
    out["containers"] = {"built": [c["name"] for c in cs if c.get("built")],
                         "not built (built on first use)": [c["name"] for c in cs if not c.get("built")],
                         "desktop, no screen (use a VM)": [c["name"] for c in cs if c.get("desktop") and not c.get("screen")]}
    out["environments"] = {e["name"]: " ".join(e.get("tools") or []) + (f" (on {', '.join(x['target'] for x in e['on'])})" if e.get("on") else "")
                           for e in d.get("environments") or []}
    out["machines"] = [{k: v for k, v in m.items() if v not in ([], None, "") and k != "physical"} for m in d.get("machines") or []]
    out["android"] = {k: v for k, v in (d.get("android") or {}).items() if v}
    for k in ("made", "elsewhere", "android"):
        if not out.get(k):
            out.pop(k, None)
    return out


def main(argv: list[str]) -> int:
    util.Parser(prog="wjtest mcp", description="wjtest as an MCP server on stdin and stdout, for AI agents "
                            "(docs/agents.md). Add it to the agent: claude mcp add wjtest -- wjtest mcp").parse_args(argv)
    Server().serve(sys.stdin)
    return 0
