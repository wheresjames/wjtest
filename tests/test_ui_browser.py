"""The web UI's device pieces in a real browser (headless Chrome or Chromium, driven over the
DevTools protocol): the file browser of a device (a link to a folder in the tree, an image's
preview, and its holder's new folder, upload, replace, rename and delete) and a phone's details
dialog. The UI's own files are served as they are; the API is a stub that answers as wjtestd
does. Skipped without a browser."""

import asyncio
import base64
import contextlib
import functools
import json
import os
import shutil
import socket
import subprocess
import tempfile
import re
import time
import types
from pathlib import Path

import pytest

aiohttp = pytest.importorskip("aiohttp")
from aiohttp import web  # noqa: E402

from wjtest.daemon import ptys, terminals  # noqa: E402

UI = Path(__file__).resolve().parents[1] / "src" / "wjtest" / "ui"
BROWSER = next((shutil.which(b) for b in ("chromium", "chromium-browser", "google-chrome", "google-chrome-stable") if shutil.which(b)), None)
pytestmark = pytest.mark.skipif(not BROWSER, reason="no Chrome or Chromium")

SERIAL = "R1ABC234XYZ"
# A 2x2 PNG (red), for the image preview.
PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAIAAAACCAIAAAD91JpzAAAAEklEQVR4nGP4z8AARAwMIAoAN+wF+xDXQgMAAAAASUVORK5CYII=")

def _tool(id_, label, requires=(), why=""):
    return {"id": id_, "label": label, "group": "Tools", "requires": list(requires), "conflicts": [], "method": {"apt": "" if why else "packages"},
            "by_family": {"apt": [id_]}, "why_not": {"apt": why} if why else {}, "distros": [], "offered": [], "licenses": {}}


TOOLSETS = [_tool("git", "Git"), _tool("cmake", "CMake"), _tool("qt6", "Qt 6", ["cmake"]), _tool("msvc", "MSVC", why="Windows only")]

PAGE = """<!DOCTYPE html><html><head><link rel="stylesheet" href="/ui/app.css"></head><body><main id="main"></main>
<script type="module">
window.__errs = [];
addEventListener("error", (e) => window.__errs.push(String(e.message)));
const [tools, device, details, errors, lab] = await Promise.all([import("/ui/app/screentools.js"), import("/ui/app/device.js"),
  import("/ui/app/hostenvdetail.js"), import("/ui/app/errors.js"), import("/ui/app/lab.js")]);
tools.start();
window.ui = { device, details, errors, lab };
window.ready = true;
</script></body></html>"""


class Device:
    """The stub's device: its folders ({path: {name: entry}}) and what was asked of it."""

    def __init__(self):
        f = lambda n, size=10: {"name": n, "kind": "f", "size": size, "mtime": 1700000000, "mode": 0o660, "link": "", "dir": False}  # noqa: E731
        d = lambda n: {"name": n, "kind": "d", "size": 0, "mtime": 1700000000, "mode": 0o770, "link": "", "dir": False}  # noqa: E731
        self.tree = {
            "/": {"sdcard": {**f("sdcard", 21), "kind": "l", "link": "/storage/self/primary", "dir": True}, "data": d("data")},
            "/sdcard": {"Download": d("Download"), "photo.png": f("photo.png", len(PNG)), "notes.txt": f("notes.txt", 5)},
            "/sdcard/Download": {},
            "/data": {},
        }
        self.files = {"/sdcard/photo.png": PNG, "/sdcard/notes.txt": b"hello"}
        self.asked: list[tuple[str, dict]] = []
        self.installed, self.running = {"com.example.notes", "org.example.calc"}, set()
        self.node_down = True
        self.granted = {"android.permission.CAMERA": False, "android.permission.POST_NOTIFICATIONS": True}
        self.sound_error = ""            # what the device's sound socket says instead of streaming
        self.sound_open = 0              # its sockets open now
        # The lab around this computer: who uses it (one of them its node pi, paired both ways),
        # who asks to, and this computer's own request to another.
        self.paired = []
        self.asking = []
        self.my_requests = []
        self.many = 0                    # a lab of this many nodes (lab_nodes()) instead of pi alone
        self.waiting = {}                # requests to pair waiting on its nodes (GET /nodes/waiting)
        self.hits: list[str] = []        # every path asked, in order
        self.visible_until = 0.0         # this computer visible (POST /sharing/visible) until then
        self.scanned = []                # what GET /nodes/scan finds

    def app(self) -> web.Application:
        @web.middleware
        async def seen(r, handler):
            self.hits.append(r.path)
            return await handler(r)
        app = web.Application(client_max_size=64 * 1024 ** 2, middlewares=[seen])   # uploads as big as the daemon takes
        async def page(_r):
            return web.Response(text=PAGE, content_type="text/html")
        app.router.add_get("/t.html", page)
        base = f"/api/v1/host-devices/{SERIAL}"
        app.router.add_get(base + "/files/ls", self.ls)
        app.router.add_get(base + "/files/cat", self.cat)
        app.router.add_post(base + "/files/{change}", self.change)
        app.router.add_get(base + "/files/copying", self.copying)
        app.router.add_post("/api/v1/uploads", self.upload)
        app.router.add_get("/api/v1/phones", self.phones)
        app.router.add_get(base + "/details", self.details)
        app.router.add_get("/api/v1/host-devices", self.devices)
        app.router.add_get("/api/v1/nodes", self.nodes)
        app.router.add_get("/api/v1/nodes/requests", self.node_requests)
        app.router.add_get("/api/v1/nodes/waiting", self.answer_with(lambda: self.waiting))
        app.router.add_get("/api/v1/lan", self.answer_with(lambda: {"running": True, "urls": ["https://192.0.2.5:7312"],
                                                                   "devices": [{"id": "d1", "name": "phone", "paired": "2026-12-01T10:00", "ip": "192.0.2.40"}]}))
        app.router.add_get("/api/v1/paired", self.paired_list)
        app.router.add_patch("/api/v1/paired/{name}", self.paired_change)
        app.router.add_post("/api/v1/paired/requests/{id}/allow", self.paired_allow)
        app.router.add_get("/api/v1/sharing", self.answer_with(self.sharing))
        app.router.add_post("/api/v1/sharing/visible", self.set_visible)
        app.router.add_get("/api/v1/nodes/scan", self.answer_with(lambda: self.scanned))
        app.router.add_post("/api/v1/nodes/requests", self.ask_node)
        app.router.add_delete("/api/v1/paired/requests/{id}", self.paired_deny)
        app.router.add_get("/api/v1/events", self.events)
        for path, data in (("/api/v1/identity", {"fingerprint": "ab:cd", "token": "t"}), ("/api/v1/nodes/requests", []),
                           ("/api/v1/info", {"version": "1.3.0", "code": "c1"})):
            app.router.add_get(path, self.answer(data))
        app.router.add_get(base + "/apps", self.apps)
        app.router.add_get(base + "/apps/{pkg}/permissions", self.perms)
        app.router.add_post(base + "/apps/{pkg}/permissions", self.perms)
        app.router.add_post(base + "/apps/{pkg}/{act}", self.app_act)
        app.router.add_get(base + "/elements", self.elements)
        app.router.add_get(base + "/crashes", self.crashes)
        app.router.add_get(base + "/audio", self.audio)
        app.router.add_get("/api/v1/term", self.term)
        app.router.add_get("/api/v1/sh/terminal", self.kept_terminal)
        app.router.add_get("/api/v1/sh/terminals", self.answer_with(lambda: self.kept.pinned("vm:m/a", "")))
        app.router.add_post("/api/v1/ui/ticket", self.answer({"ticket": "t"}))
        app.router.add_get("/api/v1/instances/m/a/clipboard", self.answer_with(lambda: self.clip_state))
        app.router.add_post("/api/v1/instances/m/a/clipboard/{do}", self.clipboard)
        app.router.add_get("/api/v1/docker/containers/box", self.answer_with(lambda: self.box))
        app.router.add_get("/api/v1/docker/containers/box/logs", self.box_logs)
        app.router.add_get("/api/v1/docker/containers/box/ports", self.answer({"running": True, "network": False, "address": "", "fixed": [], "ports": []}))
        app.router.add_get("/api/v1/instances/m/a/ports", self.answer_with(lambda: self.port_state))
        app.router.add_get("/api/v1/instances/m/a/ports/listening", self.answer([
            {"port": 22, "program": "sshd", "system": True}, {"port": 9876, "program": "rerun", "system": False}, {"port": 3000, "program": "node", "system": False}]))
        app.router.add_route("*", "/api/v1/instances/m/a/ports{rest:.*}", self.port_change)
        app.router.add_get("/api/v1/networks", self.answer_with(lambda: self.networks))
        app.router.add_get("/api/v1/docker/networks", self.answer_with(lambda: self.engine_nets))
        app.router.add_get("/api/v1/networks/{name}", self.network_state)
        app.router.add_patch("/api/v1/networks/{name}", self.network_fault)
        app.router.add_delete("/api/v1/networks/{name}", self.network_down)
        app.router.add_post("/api/v1/instances/deb", self.start_vm)
        app.router.add_get("/api/v1/envs", self.answer_with(lambda: self.envs))
        app.router.add_get("/api/v1/toolsets", self.answer(TOOLSETS))
        app.router.add_get("/api/v1/toolsets/own", self.answer([]))
        app.router.add_get("/api/v1/toolsets/{id}", self.toolset)
        app.router.add_put("/api/v1/toolsets/{id}", self.env_asked)
        app.router.add_get("/api/v1/env-places", self.answer([{"value": "vm:deb", "name": "deb", "kind": "vm", "family": "apt", "distro": "debian"}]))
        app.router.add_get("/api/v1/aliases", self.answer({"aliases": {"taken": "deb"}, "layers": {}}))
        app.router.add_get("/api/v1/envs/check", self.env_check)
        app.router.add_post("/api/v1/envs/parse", self.answer({"toolsets": ["git", "cmake=3.31.*"], "packages": {"apt": ["jq"]}, "base": "",
                                                               "description": "C", "vcpkg": ["fmt"]}))
        app.router.add_put("/api/v1/envs/{name}", self.env_asked)
        app.router.add_post("/api/v1/envs/{name}/places", self.env_asked)
        app.router.add_delete("/api/v1/envs/{name}/places", self.env_asked)
        app.router.add_delete("/api/v1/envs/{name}", self.env_asked)
        app.router.add_post("/api/v1/names", self.env_asked)
        app.router.add_post("/api/v1/containers/tools", self.env_asked)
        app.router.add_static("/ui/", UI)
        return app

    networks = [{"name": "web", "hub": "", "own": True, "internal": False,
                 "members": [{"name": f"web{n}", "kind": "group", "at": "local", "group": "web", "on": ""} for n in (1, 2)]},
                {"name": "shop", "hub": "", "own": False, "internal": True, "members": []},
                {"name": "lan", "hub": "alice", "own": False, "internal": False,
                 "members": [{"name": "far", "kind": "vm", "at": "local", "group": "", "on": "deb/far"}]}]

    # The network shop's state, and the faults asked for: (network, step).
    shop = {"network": "shop", "own": False, "range": "10.5.0.0/20", "internal": True, "folder": "", "expires": time.time() + 7200, "error": "",
            "split": [], "links": {"local": {"up": True, "lost": 0, "why": ""}, "lab1": {"up": False, "lost": 1, "why": "no answer"}},
            "members": [{"name": n, "kind": k, "group": g, "test": n == "check", "state": s, "ip": ip, "computer": at, "faults": f, "on": on}
                        for n, k, g, s, ip, at, f, on in (
                            ("db", "node", "db", "running", "10.5.1.10", "local", "", "wjtest-group-db-node1"),
                            ("check", "node", "db", "running", "10.5.1.11", "local", "", ""),
                            ("client", "terminal", "", "running", "10.5.1.12", "local", "delay=200ms", "wjtest-term-1"),
                            ("desk", "vm", "", "running", "10.5.2.10", "lab1", "netdown", "deb/l-1"))]}
    faults_asked: list[tuple] = []

    engine_nets: list[dict] = []

    async def network_state(self, r):
        if r.match_info["name"] != "shop":
            raise web.HTTPConflict(text="network web is being changed by another command")
        return web.json_response(self.shop)

    networks_removed: list = []

    async def network_down(self, r):
        self.networks_removed = [*self.networks_removed, r.match_info["name"]]
        self.networks = [n for n in self.networks if n["name"] != r.match_info["name"]]
        return web.json_response({"disconnected": []})

    async def network_fault(self, r):
        step = (await r.json())["fault"]
        self.faults_asked = [*self.faults_asked, (r.match_info["name"], step)]
        if step.startswith("split"):
            self.shop = {**self.shop, "split": [x.split(",") for x in step.split()[1:]]}
        return web.json_response({})

    async def start_vm(self, r):
        self.started = await r.json()
        return web.json_response({"ref": "deb/look", "state": "active"})

    # This computer's environments, and what was asked of them: (method, path, body).
    envs = [{"name": n, "builtin": False, "description": "", "toml": "", "toolsets": t, "packages": [], "base": "", "on": on,
             "families": ["apt"], "problem": ""}
            for n, t, on in (("c-dev", ["git", "cmake"], []), ("here", ["git"], [{"target": "vm:deb"}]), ("win", ["msvc"], []))]
    env_calls: list[tuple] = []
    env_fail = ""                        # the path whose next request is refused

    async def env_check(self, r):
        """A name's levels, bottom first, as wjtestd answers: here's is built, the others not."""
        levels = [x.split("+") for x in reversed(r.query["name"].split("@"))]
        return web.json_response({"name": r.query["name"], "problem": self.env_problem, "state": "none", "levels": [] if self.env_problem else [
            {"name": "+".join(x), "names": x, "toolsets": [], "packages": [], "state": "built" if x == ["here"] else "none"} for x in levels]})
    env_problem = ""

    async def toolset(self, r):
        return web.json_response({"id": r.match_info["id"], "label": "Git", "custom": "", "entry": {}, "scripts": [],
                                  "toml": 'label = "Git"\napt = ["git"]\n\n[macos]\nscript = "x.sh"\n'})

    async def env_asked(self, r):
        path = r.path.removeprefix("/api/v1")
        if path == self.env_fail:
            self.env_fail = ""
            raise web.HTTPConflict(text="refused once")
        self.env_calls = [*self.env_calls, (r.method, path, dict(r.query) if r.method == "DELETE" else await r.json())]
        return web.json_response({"id": "j1"})

    # A terminal that keeps what's typed, and a VM's clipboard.
    typed = b""
    clip = "from the guest"
    clip_state = {"ok": True, "why": "", "missing": False}

    # Terminals the daemon keeps (its own code, a shell of this computer).
    @functools.cached_property
    def kept(self):
        return terminals.Terminals(types.SimpleNamespace(_emit=lambda *_: None))

    async def kept_terminal(self, r):
        return await self.kept.serve(r, "vm:m/a", None, "", lambda s, stop: ptys.run_pty(
            s, ["sh"], {**os.environ, "PS1": "$ ", "ENV": ""}, stop=stop, hang_up=True))

    async def term(self, r):
        ws = web.WebSocketResponse()
        await ws.prepare(r)
        await ws.send_bytes(b"\x1b[?2004hhello world")          # bracketed paste on, as a shell has it
        async for m in ws:
            if m.type == web.WSMsgType.BINARY:
                self.typed += m.data
        return ws

    async def clipboard(self, r):
        if r.match_info["do"] == "get":
            return web.json_response({"text": self.clip})
        self.clip = (await r.json())["text"]
        return web.json_response({"ok": True})

    # A container without a screen, and its output.
    box = {"name": "box", "id": "abc", "image": "alpine", "image_id": "def", "state": "running", "running": True, "exit_code": 0,
           "started": "", "finished": "", "created": "2026-12-01T10:00:00", "entrypoint": [], "cmd": ["sh"], "auto_remove": False,
           "ports": [], "wjtest": False, "started_here": False, "vnc_port": None, "vnc_password": None, "headless": False}

    async def box_logs(self, _r):
        return web.Response(text="hello from it\n")

    # A VM's ports, and what was asked of them.
    port_state = {"running": True, "network": False, "address": "", "fixed": [{"port": 80, "host": 8080}],
                  "ports": [{"port": 9876, "host": 9876, "on": True, "state": "open", "why": ""}]}
    port_calls: list[tuple] = []

    async def port_change(self, r):
        body = await r.json() if r.can_read_body else None
        self.port_calls = [*self.port_calls, (r.method, r.match_info["rest"], body)]
        s = self.port_state = json.loads(json.dumps(self.port_state))
        if r.match_info["rest"] == "/network":
            s.update(network=body["on"], address="192.0.2.5" if body["on"] else "", firewall="ufw")
        elif r.method == "POST":
            if body["port"] == "1":
                raise web.HTTPConflict(text="refused")
            s["ports"].append({"port": int(body["port"]), "host": int(body.get("host") or body["port"]), "on": True, "state": "open", "why": ""})
        elif r.method == "PATCH":
            s["ports"][0].update(on=body["on"], state="open" if body["on"] else "off")
        elif r.method == "DELETE":
            s["ports"] = [p for p in s["ports"] if f"/{p['port']}" != r.match_info["rest"]]
        return web.json_response(s)

    async def events(self, r):
        """The daemon's events: what the test puts in self.events_q, sent as it comes."""
        ws = web.WebSocketResponse()
        await ws.prepare(r)
        self.events_q = asyncio.Queue()

        async def pump():
            while True:
                await ws.send_json(await self.events_q.get())
        sending = asyncio.ensure_future(pump())
        async for _ in ws:                # until the page goes
            pass
        sending.cancel()
        return ws

    async def copying(self, r):
        got = getattr(self, "putting", None)
        if not got or r.query.get("upload") != "u-1":
            raise web.HTTPNotFound(text="not being put on a device")
        return web.json_response(got)

    async def ls(self, r):
        p = r.query["path"]
        if p not in self.tree:
            raise web.HTTPNotFound(text=f"{p}: no such file or folder")
        return web.json_response({"path": p, "entries": sorted(self.tree[p].values(), key=lambda e: e["name"])})

    async def cat(self, r):
        p = r.query["path"]
        if p in self.tree:
            raise web.HTTPNotFound(text=f"{p}: is a directory")
        data = self.files[p]
        return web.Response(body=data[: int(r.query.get("limit", 1 << 20))], headers={"X-File-Size": str(len(data))})

    async def upload(self, r):
        data = await r.read()
        if r.query["name"] == "slow.bin":
            await asyncio.sleep(5)           # long enough to be cancelled
        self.uploaded = (r.query["name"], data)
        self.sent = getattr(self, "sent", 0) + 1
        return web.json_response({"id": "u-1", "name": r.query["name"]})

    async def audio(self, r):
        """The device's sound: its session, or self.sound_error; open until the page closes it."""
        ws = web.WebSocketResponse()
        await ws.prepare(r)
        self.asked.append(("audio", {}))
        self.sound_open += 1
        try:
            if self.sound_error:
                await ws.send_json({"type": "error", "error": self.sound_error})
                await ws.close()
                return ws
            await ws.send_json({"type": "session", "codec": "opus", "name": "sdk_gphone64_x86_64"})
            async for _ in ws:
                pass
        finally:
            self.sound_open -= 1
        return ws

    async def change(self, r):
        body = await r.json()
        what = r.match_info["change"]
        self.asked.append((what, body))
        p = body["path"]
        folder, name = p.rsplit("/", 1)
        folder = folder or "/"
        if what == "mkdir":
            self.tree[folder][name] = {"name": name, "kind": "d", "size": 0, "mtime": 1, "mode": 0o770, "link": "", "dir": False}
            self.tree[p] = {}
        elif what == "upload":
            fname, data = self.uploaded
            if fname == "big.bin":            # half of it on the device, for a while
                self.putting = {"done": len(data) // 2, "size": len(data)}
                await asyncio.sleep(2.5)
                self.putting = None
            if fname in self.tree[p] and not body.get("replace"):
                raise web.HTTPConflict(text=f"{p}/{fname} is there already")
            self.tree[p][fname] = {"name": fname, "kind": "f", "size": len(data), "mtime": 1, "mode": 0o660, "link": "", "dir": False}
            self.files[f"{p}/{fname}"] = data
            return web.json_response({"path": f"{p}/{fname}"})
        elif what == "rename":
            e = self.tree[folder].pop(name)
            self.tree[folder][body["to"]] = {**e, "name": body["to"]}
            return web.json_response({"path": f"{folder}/{body['to']}".replace("//", "/")})
        elif what == "move":
            into = body["to"]
            self.tree[into][name] = self.tree[folder].pop(name)
            return web.json_response({"path": f"{into}/{name}"})
        elif what == "delete":
            self.tree[folder].pop(name)
        return web.json_response({"path": p})

    async def phones(self, r):
        return web.json_response({"manage": True, "seen": [], "phones": [{
            "name": "tab", "serial": SERIAL, "make": "samsung", "model": "SM-T220", "release": "14", "device": "android-34",
            "health": {"state": "locked", "why": "its screen is locked", "battery": 95, "charging": True, "screen_on": False},
            "held": "", "awake": True, "tidy": True, "added_by": "alice", "added": time.time() - 3600}]})

    @staticmethod
    def answer(data):
        async def handler(_r):
            return web.json_response(data)
        return handler

    async def node_requests(self, r):
        return web.json_response(self.my_requests)

    async def paired_list(self, r):
        return web.json_response({"computers": self.paired, "requests": self.asking, "codes": [], "defaults": {}})

    async def paired_change(self, r):
        body = await r.json()
        self.asked.append(("paired", {"name": r.match_info["name"], **body}))
        x = next(x for x in self.paired if x["name"] == r.match_info["name"])
        x.update(body)
        return web.json_response(x)

    async def paired_allow(self, r):
        body = await r.json()
        self.asked.append(("allow", {"id": r.match_info["id"], **body}))
        req = next(x for x in self.asking if x["id"] == r.match_info["id"])
        self.asking.remove(req)
        self.paired.append({"name": req["name"], "fingerprint": "fp-" + req["name"], "test": True, "control": body["control"], "added": 1700000000})
        return web.json_response(self.paired[-1])

    def sharing(self):
        return {"on": True, "address": "here.local:7311", "port": 7311, "enrol_port": 7312, "paired": 0, "name": "here",
                "visible_until": self.visible_until if self.visible_until > time.time() else 0}

    async def set_visible(self, r):
        body = await r.json()
        self.asked.append(("visible", body))
        self.visible_until = time.time() + body["seconds"] if body["seconds"] > 0 else 0
        return web.json_response(self.sharing())

    async def ask_node(self, r):
        body = await r.json()
        self.asked.append(("ask", body))
        q = {"id": "q9", "name": "lin2", "address": body["address"], "state": "pending", "code": "556 019"}
        self.my_requests.append(q)
        return web.json_response(q)

    async def paired_deny(self, r):
        self.asked.append(("deny", {"id": r.match_info["id"]}))
        self.asking = [x for x in self.asking if x["id"] != r.match_info["id"]]
        return web.json_response({})

    def answer_with(self, f):
        async def h(_r):
            return web.json_response(f())
        return h

    def lab_nodes(self) -> list[dict]:
        """self.many nodes: the first two can't be reached, the next three run other code, the
        next one has paused this computer's access; the rest are well."""
        out = []
        for i in range(self.many):
            row = {"name": f"n{i:02d}", "address": f"192.0.2.{i + 10}:7311", "color": "teal", "control": True, "test": True,
                   "fingerprint": f"fp-n{i:02d}", "ok": True, "version": "1.3.0", "code": "c1", "capacity_mb": 8000}
            if i < 2:
                row.update(ok=False, error=f"n{i:02d}: can't connect (no answer within 5 s)")
            elif i < 5:
                row.update(code="c0")
            elif i == 5:
                row.update(control=False, test=False)
            out.append(row)
        return out

    async def nodes(self, r):
        if self.many:
            return web.json_response(self.lab_nodes())
        row = {"name": "pi", "address": "192.0.2.61:7311", "color": "teal", "control": True, "test": True, "fingerprint": "fp-pi"}
        if self.node_down:
            return web.json_response([{**row, "ok": False, "error": "pi: can't connect (no answer within 5 s)"}])
        return web.json_response([{**row, "ok": True, "version": "1.3.0", "code": "c1", "capacity_mb": 8000}])

    async def devices(self, r):
        return web.json_response({"devices": [{"serial": SERIAL, "device": "android-35", "holder": "alice", "mine": True,
                                               "window": False}], "phones": [], "kept": []})

    async def apps(self, r):
        return web.json_response([{"package": p, "version": "1.2", "running": p in self.running, "uid": "10123"}
                                  for p in sorted(self.installed)])

    async def perms(self, r):
        pkg = r.match_info["pkg"]
        if r.method == "POST":
            body = await r.json()
            self.asked.append(("perm", {"pkg": pkg, **body}))
            self.granted[body["name"]] = body["granted"]
        return web.json_response([{"name": n, "granted": g} for n, g in self.granted.items()])

    async def app_act(self, r):
        pkg, act = r.match_info["pkg"], r.match_info["act"]
        self.asked.append((act, {"pkg": pkg}))
        if act == "launch":
            self.running.add(pkg)
        elif act == "stop":
            self.running.discard(pkg)
        elif act == "uninstall":
            self.installed.discard(pkg)
        return web.json_response({"ok": True})

    async def elements(self, r):
        return web.json_response({"size": [1080, 2400], "elements": [
            {"class": "Button", "name": "Save", "id": "save", "package": "a", "states": [], "rect": [10, 20, 100, 40], "center": [60, 40]},
            {"class": "TextView", "name": "", "id": "title", "package": "a", "states": ["covered"], "rect": [0, 0, 1080, 80], "center": [540, 40]}]})

    async def crashes(self, r):
        return web.json_response([{"time": "12-19 10:00:01.000", "package": "com.example.notes", "native": False,
                                   "title": "java.lang.IllegalStateException: boom", "exit_reason": "APP CRASH(EXCEPTION)",
                                   "lines": ["FATAL EXCEPTION: main", "java.lang.IllegalStateException: boom"]}])

    async def details(self, r):
        return web.json_response({"emulator": False, "sections": [
            {"title": "Device", "rows": [["Model", "SM-T220"], ["Connection", "USB"]]},
            {"title": "Battery", "rows": [["Level", "95 %"]]}]})


class Browser:
    """Headless Chrome on a page of the stub, and JavaScript evaluated in it."""

    def __init__(self, ws):
        self.ws, self.n = ws, 0

    async def send(self, method, **params):
        self.n += 1
        await self.ws.send_json({"id": self.n, "method": method, "params": params})
        async for m in self.ws:
            d = json.loads(m.data)
            if d.get("id") == self.n:
                if "error" in d:
                    raise AssertionError(d["error"])
                return d.get("result", {})

    async def js(self, expr):
        r = await self.send("Runtime.evaluate", expression=expr, returnByValue=True, awaitPromise=True)
        if r.get("exceptionDetails"):
            raise AssertionError(r["exceptionDetails"].get("exception", {}).get("description") or r["exceptionDetails"])
        return r.get("result", {}).get("value")

    async def until(self, expr, timeout=5.0):
        t = time.time()
        while time.time() - t < timeout:
            if v := await self.js(expr):
                return v
            await asyncio.sleep(0.05)
        raise AssertionError(f"not so after {timeout} s: {expr}\nthe page: {(await self.js('document.body.innerText'))[:1500]}")


def _port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


async def _devtools_tabs(s, proc: subprocess.Popen, active: Path, wait_s: float = 60) -> list[dict]:
    """The browser's tabs, once its DevTools port answers: up to wait_s (a cold start on a busy
    machine takes a while); a browser that quits or never answers is an error that says so."""
    end = time.monotonic() + wait_s
    while time.monotonic() < end:
        if proc.poll() is not None:
            raise RuntimeError(f"{BROWSER} quit at start (exit {proc.returncode})")
        with contextlib.suppress(OSError, ValueError, IndexError, aiohttp.ClientError):
            port = int(active.read_text().split()[0])
            return await (await s.get(f"http://127.0.0.1:{port}/json")).json()
        await asyncio.sleep(0.2)
    raise RuntimeError(f"{BROWSER}'s DevTools didn't answer within {wait_s:g} s")


def run_page(test):
    """test(browser, device) on a fresh page of a fresh stub."""
    async def main():
        dev = Device()
        runner = web.AppRunner(dev.app())
        await runner.setup()
        port = _port()
        await web.TCPSite(runner, "127.0.0.1", port).start()
        prof = tempfile.mkdtemp(prefix="wjtest-ui-")
        # Port 0: the browser picks a free one and writes it in DevToolsActivePort.
        proc = subprocess.Popen([BROWSER, "--headless=new", "--no-sandbox", "--disable-gpu", "--remote-debugging-port=0",
                                 f"--user-data-dir={prof}", "--window-size=1280,900", "about:blank"],
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            async with aiohttp.ClientSession() as s:
                tabs = await _devtools_tabs(s, proc, Path(prof) / "DevToolsActivePort")
                page = next(t for t in tabs if t["type"] == "page")
                async with s.ws_connect(page["webSocketDebuggerUrl"], max_msg_size=0) as ws:
                    b = Browser(ws)
                    await b.send("Page.navigate", url=f"http://127.0.0.1:{port}/t.html")
                    await b.until("window.ready === true")
                    await test(b, dev)
                    assert await b.js("window.__errs") == []
        finally:
            proc.terminate()
            proc.wait(10)
            shutil.rmtree(prof, ignore_errors=True)
            await runner.cleanup()
    asyncio.run(main())


OPEN = f"window.ui.device.deviceFiles({SERIAL!r}, 'tab', true)()"
ROW = "[...document.querySelectorAll('.fbdlg [data-rows] tr')].find((t) => t.dataset.path === {!r})"


def test_the_file_browser_opens_at_a_link_to_a_folder_shown_in_the_tree():
    async def t(b, dev):
        await b.js(f"void {OPEN}")
        await b.until(f"!!({ROW.format('/sdcard/Download')})")
        assert await b.until("document.querySelector('.fbdlg [data-tree] .cur')?.dataset.tpath") == "/sdcard"
        assert (await b.js("document.querySelector('.fbdlg .fb-note, .fbdlg p.muted')?.textContent")).startswith("Read as Android's shell user")
        # The link at / is a folder there: a folder's icon and a → to where it leads.
        assert await b.until("[...document.querySelectorAll('.fbdlg [data-tpath=\"/sdcard\"] .muted')].some((x) => x.title === '/storage/self/primary')")
    run_page(t)


def test_an_image_is_previewed():
    async def t(b, dev):
        await b.js(f"void {OPEN}")
        await b.until(f"!!({ROW.format('/sdcard/photo.png')})")
        await b.js(f"{ROW.format('/sdcard/photo.png')}.click()")
        assert await b.until("document.querySelector('.fbdlg .fb-media img')?.naturalWidth") == 2
    run_page(t)


def wav(seconds: float, rate: int = 8000) -> bytes:
    """A WAV file of silence: 16-bit mono."""
    import io
    import wave
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"\0\0" * int(seconds * rate))
    return out.getvalue()


def test_audio_plays_once_asked_and_a_video_that_cant_says_so():
    async def t(b, dev):
        sound = wav(20)                     # over the first read: the rest is read for it
        assert len(sound) > 256 * 1024
        for name, data in (("song.wav", sound), ("clip.mp4", b"not a video at all" * 100)):
            dev.tree["/sdcard"][name] = {"name": name, "kind": "f", "size": len(data), "mtime": 1700000000, "mode": 0o660, "link": "", "dir": False}
            dev.files[f"/sdcard/{name}"] = data
        await b.js(f"void {OPEN}")
        await b.until(f"!!({ROW.format('/sdcard/song.wav')})")
        await b.js(f"{ROW.format('/sdcard/song.wav')}.click()")
        await b.until("!!document.querySelector('.fbdlg [data-play]')")
        assert await b.js("document.querySelector('.fbdlg audio')") is None          # nothing read whole before Play
        await b.js("document.querySelector('.fbdlg [data-play]').click()")
        duration = await b.until("(() => { const a = document.querySelector('.fbdlg .fb-media audio'); return a && a.readyState >= 1 && a.duration; })()")
        assert abs(duration - 20) < 0.1
        await b.js(f"{ROW.format('/sdcard/clip.mp4')}.click()")
        await b.until("!!document.querySelector('.fbdlg [data-play]')")
        await b.js("document.querySelector('.fbdlg [data-play]').click()")
        await b.until("document.querySelector('.fbdlg .fb-vbody')?.textContent.includes(\"This browser can't play this video.\")")
    run_page(t)


def test_its_holder_makes_a_folder_sends_files_renames_and_deletes():
    async def t(b, dev):
        await b.js(f"void {OPEN}")
        await b.until(f"!!({ROW.format('/sdcard/Download')})")
        assert await b.js("document.querySelector('[data-wr=rename]').disabled") is True      # nothing selected

        # New folder…: a name asked, the folder made and selected.
        await b.js("document.querySelector('[data-wr=mkdir]').click()")
        await b.until("document.querySelectorAll('dialog[open]').length === 2")
        await b.js("{ const d = [...document.querySelectorAll('dialog[open]')].pop(); d.querySelector('input').value = 'shots'; d.querySelector('button[value=ok]').click() }")
        await b.until(f"{ROW.format('/sdcard/shots')}?.classList.contains('sel')")
        assert dev.asked[-1] == ("mkdir", {"path": "/sdcard/shots"})

        # A file dropped on the list is sent into the folder shown; one there already only once confirmed.
        drop = ("(() => { const dt = new DataTransfer(); dt.items.add(new File(['new text'], 'notes.txt', {type: 'text/plain'}));"
                " document.querySelector('.fbdlg [data-list]').dispatchEvent(new DragEvent('drop', {dataTransfer: dt, bubbles: true, cancelable: true})); })()")
        await b.js(drop)
        await b.until("[...document.querySelectorAll('dialog[open]')].some((d) => d.textContent.includes('Replace notes.txt?'))")
        await b.js("[...document.querySelectorAll('dialog[open]')].pop().querySelector('button[value=ok]').click()")
        await b.until(f"{ROW.format('/sdcard/notes.txt')}?.classList.contains('sel')")
        assert [a for a in dev.asked if a[0] == "upload"] == [("upload", {"path": "/sdcard", "upload": "u-1", "replace": False}),
                                                            ("upload", {"path": "/sdcard", "upload": "u-1", "replace": True})]
        assert dev.files["/sdcard/notes.txt"] == b"new text"
        assert dev.sent == 1                                     # the replace takes the file sent first

        # Rename… the selected one.
        await b.js("document.querySelector('[data-wr=rename]').click()")
        await b.until("document.querySelectorAll('dialog[open]').length === 2")
        assert await b.js("[...document.querySelectorAll('dialog[open]')].pop().querySelector('input').value") == "notes.txt"
        await b.js("{ const d = [...document.querySelectorAll('dialog[open]')].pop(); d.querySelector('input').value = 'old.txt'; d.querySelector('button[value=ok]').click() }")
        await b.until(f"{ROW.format('/sdcard/old.txt')}?.classList.contains('sel')")
        assert dev.asked[-1] == ("rename", {"path": "/sdcard/notes.txt", "to": "old.txt"})

        # Delete: a click only says to hold it; held, it removes the selected one.
        await b.js("document.querySelector('[data-wr=delete]').click()")
        await asyncio.sleep(0.2)
        assert dev.asked[-1][0] == "rename"
        await b.js("document.querySelector('[data-wr=delete]').dispatchEvent(new PointerEvent('pointerdown', {bubbles: true, button: 0}))")
        await b.until(f"!{ROW.format('/sdcard/old.txt')}", timeout=6)
        await b.js("document.dispatchEvent(new PointerEvent('pointerup', {bubbles: true}))")
        assert dev.asked[-1] == ("delete", {"path": "/sdcard/old.txt"})
    run_page(t)


def test_an_apps_own_folder_is_asked_with_its_package():
    async def t(b, dev):
        dev.tree["/"]["files"] = {"name": "files", "kind": "d", "size": 0, "mtime": 1, "mode": 0o700, "link": "", "dir": False}
        dev.tree["/files"] = {}
        await b.js(f"void window.ui.device.deviceFiles({SERIAL!r}, 'tab', true)('com.example.notes')")
        await b.until(f"!!({ROW.format('/files')})")
        assert await b.js("document.querySelector('.fbdlg h3').textContent") == "Files of com.example.notes on tab"
        await b.js("document.querySelector('[data-wr=mkdir]').click()")
        await b.until("document.querySelectorAll('dialog[open]').length === 2")
        await b.js("{ const d = [...document.querySelectorAll('dialog[open]')].pop(); d.querySelector('input').value = 'db'; d.querySelector('button[value=ok]').click() }")
        await b.until(f"!!({ROW.format('/db')})")
        assert dev.asked[-1] == ("mkdir", {"path": "/db", "app": "com.example.notes"})
    run_page(t)


def test_a_phones_details_dialog():
    async def t(b, dev):
        await b.js("void window.ui.details.phoneDetails('tab')")
        await b.until("!!document.querySelector('dialog[open] [data-dtab=device]')")
        overview = await b.js("document.querySelector('dialog[open] [data-dpane=overview]').innerText")
        assert "host/tab" in overview and SERIAL in overview and "its screen is locked" in overview and "95% · charging" in overview
        await b.js("document.querySelector('dialog[open] [data-dtab=device]').click()")
        device = await b.js("document.querySelector('dialog[open] [data-dpane=device]').innerText")
        assert "SM-T220" in device and "95 %" in device and "Battery" in device
    run_page(t)


if os.environ.get("WJTEST_UI_SHOW"):          # a look at the page: WJTEST_UI_SHOW=1 pytest -s ...
    print(f"browser: {BROWSER}")


def test_several_items_are_picked_moved_dragged_and_deleted_and_an_upload_cancelled():
    async def t(b, dev):
        dev.tree["/sdcard"]["b.txt"] = {**dev.tree["/sdcard"]["notes.txt"], "name": "b.txt"}
        await b.js(f"void {OPEN}")
        await b.until(f"!!({ROW.format('/sdcard/b.txt')})")
        click = "{}.dispatchEvent(new MouseEvent('click', {{bubbles: true, {}}}))"
        await b.js(click.format(ROW.format("/sdcard/b.txt"), ""))
        await b.js(click.format(ROW.format("/sdcard/notes.txt"), "ctrlKey: true"))
        assert await b.js("document.querySelectorAll('.fbdlg [data-rows] tr.sel').length") == 2
        assert await b.js("document.querySelector('[data-wr=rename]').disabled") is True           # one at a time
        assert await b.js("document.querySelector('[data-wr=delete]').textContent") == "Delete 2"
        # Both downloaded as one .zip.
        some = "document.querySelector('.fbdlg [data-zipsome]')"
        assert await b.js(f"{some}.hidden") is False and await b.js(f"{some}.textContent") == "Download 2"
        href = await b.js(f"{some}.getAttribute('href')")
        assert "/files/zip?path=%2Fsdcard&" in href and sorted(href.split("&")[1:]) == ["name=b.txt", "name=notes.txt"]

        # Move…: both into Download.
        await b.js("document.querySelector('[data-wr=move]').click()")
        await b.until("document.querySelectorAll('dialog[open]').length === 2")
        assert await b.js("[...document.querySelectorAll('dialog[open]')].pop().querySelector('input').value") == "/sdcard"
        await b.js("{ const d = [...document.querySelectorAll('dialog[open]')].pop(); d.querySelector('input').value = 'Download'; d.querySelector('button[value=ok]').click() }")
        await b.until(f"!{ROW.format('/sdcard/b.txt')} && !{ROW.format('/sdcard/notes.txt')}")
        assert sorted((a[1]["path"], a[1]["to"]) for a in dev.asked if a[0] == "move") == [
            ("/sdcard/b.txt", "/sdcard/Download"), ("/sdcard/notes.txt", "/sdcard/Download")]

        # Dragged onto a folder of the tree: photo.png into Download.
        drag = ("(() => {{ const dt = new DataTransfer(); const row = {row}; const to = document.querySelector('.fbdlg [data-tpath=\"/sdcard/Download\"]');"
                " row.dispatchEvent(new DragEvent('dragstart', {{dataTransfer: dt, bubbles: true}}));"
                " to.dispatchEvent(new DragEvent('dragover', {{dataTransfer: dt, bubbles: true, cancelable: true}}));"
                " to.dispatchEvent(new DragEvent('drop', {{dataTransfer: dt, bubbles: true, cancelable: true}})); }})()")
        await b.js(drag.format(row=ROW.format("/sdcard/photo.png")))
        await b.until(f"!{ROW.format('/sdcard/photo.png')}")
        assert dev.asked[-1] == ("move", {"path": "/sdcard/photo.png", "to": "/sdcard/Download"})

        # In Download: all three picked (Ctrl+A) and deleted, held.
        await b.js(f"{ROW.format('/sdcard/Download')}.dispatchEvent(new MouseEvent('dblclick', {{bubbles: true}}))")
        await b.until(f"!!({ROW.format('/sdcard/Download/photo.png')})")
        await b.js("document.querySelector('.fbdlg [data-list]').dispatchEvent(new KeyboardEvent('keydown', {key: 'a', ctrlKey: true, bubbles: true}))")
        assert await b.until("document.querySelector('[data-wr=delete]').textContent") == "Delete 3"
        await b.js("document.querySelector('[data-wr=delete]').dispatchEvent(new PointerEvent('pointerdown', {bubbles: true, button: 0}))")
        await b.until("document.querySelector('.fbdlg [data-msg]').textContent === 'This folder is empty.'", timeout=6)
        await b.js("document.dispatchEvent(new PointerEvent('pointerup', {bubbles: true}))")
        assert sorted(a[1]["path"] for a in dev.asked if a[0] == "delete") == [
            "/sdcard/Download/b.txt", "/sdcard/Download/notes.txt", "/sdcard/Download/photo.png"]

        # An upload cancelled: nothing put on the device.
        drop = ("(() => { const dt = new DataTransfer(); dt.items.add(new File(['x'.repeat(1000)], 'slow.bin'));"
                " document.querySelector('.fbdlg [data-list]').dispatchEvent(new DragEvent('drop', {dataTransfer: dt, bubbles: true, cancelable: true})); })()")
        await b.js(drop)
        await b.until("!document.querySelector('[data-wrstop]').hidden")
        await b.js("document.querySelector('[data-wrstop]').click()")
        await b.until("document.querySelector('[data-wrstop]').hidden")
        await asyncio.sleep(0.3)
        assert not any(a[0] == "upload" for a in dev.asked)

        # A big one: how much of it the device has, as it's put there.
        await b.js(drop.replace("slow.bin", "big.bin").replace("'x'.repeat(1000)", "'x'.repeat(5 * 1024 * 1024)"))
        assert await b.until("(document.querySelector('[data-wrsay]').textContent.match(/on the device: \\d+%/) || [''])[0]",
                             timeout=5) == "on the device: 50%"
        await b.until(f"!!({ROW.format('/sdcard/Download/big.bin')})", timeout=6)
    run_page(t)


def test_the_device_pages_apps_elements_and_crashes():
    async def t(b, dev):
        await b.js(f"void window.ui.device.viewDevice({SERIAL!r})")
        await b.until("!!document.querySelector('[data-dvtab=apps]')")
        assert await b.until("document.querySelector('[data-dvtab=crashes]').textContent.includes('1')")   # its count, at once
        await b.js("document.querySelector('[data-dvtab=apps]').click()")
        await b.until("document.querySelectorAll('[data-dvpane=apps] .devapp').length === 2")

        # Permissions: shown, one granted.
        await b.js("document.querySelector('[data-perms=\"com.example.notes\"]').click()")
        await b.until("!!document.querySelector('[data-perm=\"android.permission.CAMERA\"]')")
        assert "1 of 2 granted" in await b.js("document.querySelector('.devpermhead').textContent")
        await b.js("document.querySelector('[data-perm=\"android.permission.CAMERA\"]').click()")
        await b.until("document.querySelector('.devpermhead')?.textContent.includes('2 of 2 granted')")
        assert dev.asked[-1] == ("perm", {"pkg": "com.example.notes", "name": "android.permission.CAMERA", "granted": True})

        # ⋯ menu: Launch, then Uninstall held.
        menu = "document.querySelector('[data-dvpane=apps] .devapp:nth-child(1) .lact')"
        await b.js(f"{menu}.querySelector('[data-act=launch]').click()")
        await b.until("document.querySelector('[data-dvpane=apps] .devapp .badge.live')?.textContent === 'running'")
        assert dev.asked[-1] == ("launch", {"pkg": "com.example.notes"})
        await b.js(f"{menu}.querySelector('[data-act=uninstall]').dispatchEvent(new PointerEvent('pointerdown', {{bubbles: true, button: 0}}))")
        await b.until("document.querySelectorAll('[data-dvpane=apps] .devapp').length === 1", timeout=6)
        await b.js("document.dispatchEvent(new PointerEvent('pointerup', {bubbles: true}))")
        assert dev.asked[-1] == ("uninstall", {"pkg": "com.example.notes"})

        # Elements: listed and filtered.
        await b.js("document.querySelector('[data-dvtab=elements]').click()")
        await b.until("document.querySelectorAll('[data-dvpane=elements] .devel').length === 2")
        await b.js("{ const f = document.querySelector('[data-el=find]'); f.value = 'save'; f.dispatchEvent(new Event('input')) }")
        assert await b.js("document.querySelector('[data-el=count]').textContent") == "1 of 2"

        # Crashes: its exception and Android's reason.
        await b.js("document.querySelector('[data-dvtab=crashes]').click()")
        crash = await b.until("document.querySelector('[data-dvpane=crashes] .devcrash')?.textContent")
        assert "IllegalStateException: boom" in crash and "APP CRASH(EXCEPTION)" in crash
    run_page(t)


def test_the_device_sound_plays_while_turned_on_and_says_why_it_cant():
    async def t(b, dev):
        await b.js(f"void window.ui.device.viewDevice({SERIAL!r})")
        btn = "document.querySelector('[data-dvtool=sound]')"
        await b.until(f"!!{btn}")
        assert await b.js(f"{btn}.getAttribute('aria-pressed')") == "false"

        # On: its socket open until it's turned off.
        await b.js(f"{btn}.click()")
        await b.until(f"{btn}.getAttribute('aria-pressed') === 'true'")
        for _ in range(50):
            if dev.sound_open:
                break
            await asyncio.sleep(0.1)
        assert dev.sound_open == 1 and dev.asked[-1] == ("audio", {})
        await b.js(f"{btn}.click()")
        assert await b.js(f"{btn}.getAttribute('aria-pressed')") == "false"
        for _ in range(50):
            if not dev.sound_open:
                break
            await asyncio.sleep(0.1)
        assert dev.sound_open == 0

        # A device that can't give it: the reason, and the button off again.
        dev.sound_error = "the device's sound: its sound can't be captured (Android 11 or later can)"
        await b.js(f"{btn}.click()")
        said = await b.until("[...document.querySelectorAll('.toast')].map((x) => x.textContent).find((x) => x.includes('sound'))")
        assert "Android 11 or later" in said
        await b.until(f"{btn}.getAttribute('aria-pressed') === 'false'")
    run_page(t)


PI = "document.querySelector('[data-labsel=\"node:pi\"]')"

# The map's lines: every one straight (M then H or V), none through a card, one drop per card.
LINES_CLEAR = """(() => {
  const map = document.getElementById('labmap'), box = map.getBoundingClientRect();
  const cards = [...map.querySelectorAll('.labcard')].map((c) => c.getBoundingClientRect())
    .map((r) => [r.left - box.left + 1, r.top - box.top + 1, r.right - box.left - 1, r.bottom - box.top - 1]);
  const bad = [];
  for (const p of map.querySelectorAll('svg path')) {
    const m = /^M([-\\d.]+),([-\\d.]+) ([HV])([-\\d.]+)$/.exec(p.getAttribute('d'));
    if (!m) { bad.push('not straight: ' + p.getAttribute('d')); continue; }
    const [x, y, k, v] = [+m[1], +m[2], m[3], +m[4]];
    const [x1, y1, x2, y2] = k === 'H' ? [Math.min(x, v), y, Math.max(x, v), y] : [x, Math.min(y, v), x, Math.max(y, v)];
    for (const [l, t, r, b] of cards) if (x1 < r && x2 > l && y1 < b && y2 > t) bad.push('through a card: ' + p.getAttribute('d'));
  }
  const drops = map.querySelectorAll('svg path.drop').length, edges = map.querySelectorAll('[data-edge]').length;
  if (drops !== edges) bad.push(`${drops} drops for ${edges} cards`);
  return bad;
})()"""
# The app's shell, as index.html has it (its header, for the router and the buttons' handlers).
SHELL = ("fetch('/ui/index.html').then((r) => r.text()).then((t) => { const d = new DOMParser().parseFromString(t, 'text/html');"
         " d.querySelectorAll('script, main').forEach((x) => x.remove()); document.body.prepend(...d.body.children); })"
         ".then(() => import('/ui/app/core.js')).then((m) => { m.state.info = {user: 'alice', node: 'host-x', name: 'here', version: '1.3.0'}; })")


def test_a_remote_computer_down_says_why_and_up_again_says_so():
    async def t(b, dev):
        await b.js("void window.ui.lab.viewLab('node', 'pi')")
        card = await b.until(f"{PI}?.innerText")
        assert "unreachable" in card
        detail = await b.until("document.getElementById('labdetail')?.innerText")
        assert "can't connect (no answer within 5 s)" in detail and "Update wjtest" not in await b.js("document.getElementById('labdetail').innerHTML")
        dev.node_down = False
        await b.js("void window.ui.lab.viewLab('node', 'pi')")
        card = await b.until(f"(t => t && t.includes('online') && t)({PI}?.innerText)")
        assert "unreachable" not in card
        assert "wjtest 1.3.0" in await b.js("document.getElementById('labdetail').innerText")
    run_page(t)


def test_the_lab_shows_who_uses_this_computer_what_it_uses_and_the_requests_both_ways():
    async def t(b, dev):
        dev.node_down = False
        dev.paired = [{"name": "dev2", "fingerprint": "fp-dev2", "test": True, "control": False, "added": 1700000000, "device": "dev2-box"},
                      {"name": "pi-back", "fingerprint": "fp-pi", "test": True, "control": False, "added": 1700000000}]
        dev.asking = [{"id": "r1", "name": "dev3", "device": "dev3-box", "ip": "192.0.2.33", "code": "481 207"}]
        dev.my_requests = [{"id": "q1", "name": "mac2", "address": "192.0.2.80:7311", "state": "pending", "code": "112 908"}]
        await b.js(SHELL)
        await b.js("import('/ui/app/theme.js').then((m) => m.start())")              # the buttons' handlers
        await b.js("void window.ui.lab.viewLab()")
        up = await b.until("document.querySelector('[data-tier=up]')?.innerText")
        down = await b.js("document.querySelector('[data-tier=down]').innerText")
        # This computer by its name ([node] name), not its host name.
        mid = await b.js("document.querySelector('[data-tier=me]').innerText")
        assert "here" in mid and "host-x" not in mid
        # Above: dev2 and dev3 asking; pi, paired both ways, once, below with its mark.
        assert "dev2" in up and "dev3" in up and "asks to pair" in up and "pi-back" not in up
        assert "pi" in down and "mac2" in down and "waiting there" in down
        assert await b.js(f"!!{PI}.querySelector('.lcboth')")
        # A line to each computer above and below (dev2, dev3, pi, mac2), clear of the cards.
        assert await b.until("document.querySelectorAll('#labmap svg path.drop').length") == 4
        assert await b.js(LINES_CLEAR) == []
        attn = await b.js("document.getElementById('labattn').innerText")
        assert "481 207" in attn and "112 908" in attn
        # The header's Lab link: its count of requests to answer here. This computer's details: its
        # switch, and a pairing code to make.
        assert await b.js("document.getElementById('labcount')?.textContent") == "1"
        assert "Create code" in await b.js("document.getElementById('labdetail').innerText")

        # dev2 picked: its switches; control on.
        await b.js("document.querySelector('[data-labsel=\"paired:dev2\"]').click()")
        await b.until("!!document.querySelector('#labdetail input[data-pset=dev2][data-pk=control]')")
        assert await b.js("location.hash") == "#/lab/paired/dev2"
        await b.js("document.querySelector('#labdetail input[data-pset=dev2][data-pk=control]').click()")
        for _ in range(50):
            if dev.asked and dev.asked[-1][0] == "paired":
                break
            await asyncio.sleep(0.1)
        assert dev.asked[-1] == ("paired", {"name": "dev2", "control": True})

        # dev3 allowed (test only): it's paired, the request gone.
        await b.js("document.querySelector('[data-pallow=r1]:not([data-pctl])').click()")
        for _ in range(50):
            if dev.asked and dev.asked[-1][0] == "allow":
                break
            await asyncio.sleep(0.1)
        assert dev.asked[-1] == ("allow", {"id": "r1", "control": False})

        # #/lab/access opens the Overview. Its List: every paired computer with its switches; the
        # request answered gone, and the count with it.
        await b.until("!document.getElementById('labattn')?.innerText.includes('481 207')")
        await b.js("import('/ui/app/routing.js').then((m) => { location.hash = '#/lab/access'; return m.route(); })")
        assert await b.until("location.hash === '#/lab' && location.hash")
        await b.js("import('/ui/app/routing.js').then((m) => m.route())")
        await b.until("!!document.querySelector('[data-labview=list]')")
        await b.js("document.querySelector('[data-labview=list]').click()")
        rows = await b.until("(t => t && t.includes('dev3') && t)(document.querySelector('.labtable tbody')?.innerText)")
        assert "dev2" in rows and "pi-back" in rows
        assert await b.js("document.querySelectorAll('.labtable input[data-pset][data-pk=control]').length") == 3
        assert await b.js("document.getElementById('labcount').hidden")
        # A switch in the list: asked of this computer, and the row not picked by the click.
        dev.asked.clear()
        await b.js("document.querySelector('.labtable input[data-pset=dev3][data-pk=control]').click()")
        for _ in range(50):
            if dev.asked:
                break
            await asyncio.sleep(0.1)
        assert dev.asked[-1] == ("paired", {"name": "dev3", "control": True})
        await b.js("document.querySelector('[data-labview=map]').click()")          # as it was, for the next test
    run_page(t)


def test_visible_then_found_by_a_scan_then_paired_with_the_code_compared():
    async def t(b, dev):
        await b.js(SHELL)
        await b.js("import('/ui/app/theme.js').then((m) => m.start())")              # the buttons' handlers
        # Not visible: Make visible, and a countdown from 10:00.
        await b.js("import('/ui/app/routing.js').then((m) => { location.hash = '#/lab'; return m.route(); })")
        await b.until("!!document.querySelector('[data-labvisible=\"600\"]')")
        await b.js("document.querySelector('.labvis [data-labvisible]').click()")
        left = await b.until("document.getElementById('labvisleft')?.textContent", timeout=8)
        assert re.fullmatch(r"(10:00|9:5\d)", left), left
        assert ("visible", {"seconds": 600}) in dev.asked
        assert "visible" in await b.js("document.querySelector('[data-tier=me]').innerText")
        await asyncio.sleep(2.2)
        assert await b.js("document.getElementById('labvisleft').textContent") != left      # it counts down

        # Add a computer: what the scan finds, a node here already not to be picked.
        dev.scanned = [{"node": "lin2", "ip": "192.0.2.59", "port": 7311, "pair_port": 7312, "fingerprint": "fp-lin2", "os": "Linux",
                        "version": "1.3.0", "until": time.time() + 500, "node_here": "", "asked": ""},
                       {"node": "pi", "ip": "192.0.2.61", "port": 7311, "pair_port": 7312, "fingerprint": "fp-pi", "os": "Linux",
                        "version": "1.3.0", "until": time.time() + 300, "node_here": "pi", "asked": ""}]
        await b.js("void window.ui.lab.addNodeDialog()")
        rows = await b.until("(r => r.length === 2 && r)([...document.querySelectorAll('.labscanrow')].map((x) => [x.innerText, x.disabled]))", timeout=8)
        assert "lin2" in rows[0][0] and "192.0.2.59" in rows[0][0] and not rows[0][1]
        assert "a node here, as pi" in rows[1][0] and rows[1][1]
        # Picked: asked with its certificate pinned; the code to compare, until it's answered.
        await b.js("document.querySelector('.labscanrow:not(:disabled)').click()")
        code = await b.until("document.querySelector('dialog.labwait .labbigcode')?.textContent", timeout=8)
        assert code == "556 019"
        ask = next(x for k, x in dev.asked if k == "ask")
        assert ask["address"] == "192.0.2.59:7311" and ask["fingerprint"] == "fp-lin2" and ask["enrol_port"] == 7312
        dev.my_requests[-1]["state"] = "approved"
        assert await b.until("!document.querySelector('dialog.labwait')", timeout=8)

        # A request to this computer on another page: the prompt, with its code; allowed with control.
        dev.asking = [{"id": "r7", "name": "dev7", "device": "dev7-box", "ip": "192.0.2.77", "code": "903 114"}]
        await b.js("import('/ui/app/core.js').then((m) => { m.state.view = 'machines'; })")
        await b.js("void window.ui.lab.pairPrompt({id: 'r7'})")
        text = await b.until("document.querySelector('dialog.labwait')?.innerText", timeout=8)
        assert "dev7 asks to use this computer" in text and "903 114" in text and "192.0.2.77" in text
        await b.js("document.querySelector('dialog.labwait button[value=control]').click()")
        for _ in range(50):
            if dev.asked[-1][0] == "allow":
                break
            await asyncio.sleep(0.1)
        assert dev.asked[-1] == ("allow", {"id": "r7", "control": True})
    run_page(t)


def test_a_lab_of_forty_nodes_stays_clear_puts_problems_first_and_costs_the_same_to_load():
    async def t(b, dev):
        dev.node_down = False
        dev.paired = [{"name": f"u{i:02d}", "fingerprint": f"fp-u{i:02d}", "test": True, "control": i % 3 == 0, "added": 1700000000}
                      for i in range(12)]
        dev.paired[4].update(test=False, control=False)                     # paused
        dev.waiting = {"n07": [{"id": "w1", "name": "dev9", "device": "dev9-box", "ip": "192.0.2.99", "code": "334 455"}]}
        await b.js(SHELL)

        async def load(many):
            dev.many = many
            dev.hits.clear()
            await b.js("void window.ui.lab.viewLab()")
            await b.until(f"document.querySelectorAll('#labmap [data-tier=down] .labcard').length === {many}")
            await asyncio.sleep(0.3)
            return list(dev.hits)

        few = await load(10)
        many = await load(40)
        # One load asks the same few things, however many nodes: nothing of any node itself.
        assert len(many) == len(few), (few, many)
        assert not [h for h in many if h.startswith("/api/v1/nodes/n")]
        # The request waiting on a node: at the top, and counted on the header's Lab link.
        assert "334 455" in await b.js("document.getElementById('labattn').innerText")
        assert await b.js("document.getElementById('labcount')?.textContent") == "1"

        # Problems first, as cards (unreachable, other code, paused); the rest as chips.
        order = await b.js("[...document.querySelectorAll('#labmap [data-tier=down] .labcard')].map((c) => c.dataset.labsel.slice(5) + (c.classList.contains('compact') ? '.' : '!'))")
        assert order[:6] == ["n00!", "n01!", "n02!", "n03!", "n04!", "n05!"]
        assert all(x.endswith(".") for x in order[6:]) and len(order) == 40
        up = await b.js("[...document.querySelectorAll('#labmap [data-tier=up] .labcard')].map((c) => c.dataset.labsel.slice(7) + (c.classList.contains('compact') ? '.' : '!'))")
        assert up[0] == "u04!" and all(x.endswith(".") for x in up[1:]) and len(up) == 12

        # The lines: straight, clear of the cards, one drop each; the rows wrapped into several.
        assert await b.js(LINES_CLEAR) == []
        assert await b.js("document.querySelectorAll('#labmap svg path.drop').length") == 40 + 12
        rows = await b.js("new Set([...document.querySelectorAll('#labmap [data-tier=down] .labcard')].map((c) => Math.round(c.getBoundingClientRect().top))).size")
        assert rows >= 2

        # The filter, on the map and kept for the list.
        await b.js("{ const f = document.querySelector('#labbar input[type=search]'); f.value = 'unreachable'; f.dispatchEvent(new Event('input')) }")
        assert await b.until("document.querySelectorAll('#labmap .labcard[data-labsel^=\"node:\"]').length === 2")
        assert await b.js(LINES_CLEAR) == []
        await b.js("document.querySelector('[data-labview=list]').click()")
        names = await b.until("(r => r.length && r)([...document.querySelectorAll('.labtable tbody tr')].map((r) => r.querySelector('.lcname').textContent))")
        assert names == ["n00", "n01"]
        # Why one is unreachable: under its icon, and a click on that doesn't pick the row.
        why = "document.querySelector('.labtable tr[data-labsel=\"node:n00\"] .help.problem')"
        assert await b.js(f"{why}.querySelector('.helptip').textContent") and await b.js(f"getComputedStyle({why}.querySelector('.helptip')).visibility") == "hidden"
        await b.js(f"{why}.querySelector('.helpbtn').click()")
        assert await b.until(f"getComputedStyle({why}.querySelector('.helptip')).visibility === 'visible'")
        assert not await b.js("document.querySelector('.labtable tr.on')?.dataset.labsel === 'node:n00'")
        await b.js("document.body.click()")
        await b.js("{ const f = document.querySelector('#labbar input[type=search]'); f.value = ''; f.dispatchEvent(new Event('input')) }")
        n = await b.until("document.querySelectorAll('.labtable tbody tr').length")
        assert n == 40 + 12
        first = await b.js("[...document.querySelectorAll('.labtable tbody tr')].slice(0, 3).map((r) => r.querySelector('.lcname').textContent)")
        assert first == ["n00", "n01", "n02"]
        # A row picked: its details, and only now that node asked about itself.
        dev.hits.clear()
        await b.js("document.querySelector('.labtable tr[data-labsel=\"node:n09\"]').click()")
        await b.until("document.querySelector('#labdetail h2')?.textContent === 'n09'")
        await b.until("document.querySelector('.labtable tr.on')?.dataset.labsel === 'node:n09'")
        for _ in range(50):
            if any(h.startswith("/api/v1/nodes/n09/") for h in dev.hits):
                break
            await asyncio.sleep(0.1)
        assert {h for h in dev.hits if h.startswith("/api/v1/nodes/n")} <= {"/api/v1/nodes/n09/nodes", "/api/v1/nodes/n09/paired", "/api/v1/nodes/n09/info"}
        # Wide: the details beside the map, the lines still clear; narrow again: below it.
        await b.js("document.querySelector('[data-labview=map]').click()")
        side = "(() => { const v = document.getElementById('labview').getBoundingClientRect(), d = document.getElementById('labdetail').getBoundingClientRect(); return d.left >= v.right && d.top < v.bottom; })()"
        assert not await b.js(side)
        await b.send("Emulation.setDeviceMetricsOverride", width=1920, height=1000, deviceScaleFactor=1, mobile=False)
        assert await b.until(side)
        await asyncio.sleep(0.3)                                                      # the lines drawn again (ResizeObserver)
        assert await b.js(LINES_CLEAR) == []
        await b.send("Emulation.clearDeviceMetricsOverride")
        assert await b.until(f"!{side}")
    run_page(t)


def test_a_node_back_up_shows_on_the_lab_by_its_event_alone_and_old_addresses_lead_there():
    async def t(b, dev):
        await b.js(SHELL)
        await b.js("import('/ui/app/routing.js').then((m) => { location.hash = '#/settings/remote'; return m.route(); })")
        assert await b.until("location.hash === '#/lab' && location.hash")
        await b.js("import('/ui/app/routing.js').then((m) => m.route()).then(() => import('/ui/app/theme.js')).then((m) => m.connectEvents())")
        card = await b.until(f"{PI}?.innerText", timeout=8)
        assert "unreachable" in card
        for _ in range(50):                       # the page's socket open
            if getattr(dev, "events_q", None):
                break
            await asyncio.sleep(0.1)
        dev.node_down = False
        await dev.events_q.put({"kind": "node", "event": "up", "node": "lab1"})
        card = await b.until(f"(t => t && t.includes('online') && t)({PI}?.innerText)", timeout=8)
        assert "unreachable" not in card
        # A node's Access: its lab.
        await b.js("import('/ui/app/routing.js').then((m) => { location.hash = '#/@pi/settings/access'; return m.route(); })")
        assert await b.until("location.hash === '#/@pi/lab' && location.hash")
        # Paired browsers: the Lab's Browsers tab, from the old addresses too.
        for old in ("#/settings/devices", "#/lab/devices"):
            await b.js(f"import('/ui/app/routing.js').then((m) => {{ location.hash = '{old}'; return m.route(); }})")
            assert await b.until("location.hash === '#/lab/browsers' && location.hash")
        await b.js("import('/ui/app/routing.js').then((m) => m.route())")
        text = await b.until("(t => t && t.includes('phone') && t)(document.getElementById('labbrowsers')?.innerText)", timeout=8)
        assert "Pair a browser" in text and "Paired browsers" in text and "192.0.2.40" in text
        assert await b.js("document.querySelector('.ptabs a.on')?.textContent") == "Browsers"
    run_page(t)


async def _clipboard_allowed(b):
    origin = await b.js("location.origin")
    await b.send("Browser.grantPermissions", origin=origin, permissions=["clipboardReadWrite", "clipboardSanitizedWrite"])
    await b.send("Page.bringToFront")
    await b.js(SHELL)
    await b.js("import('/ui/app/theme.js').then((m) => m.start())")


async def _press(b, key, code, vk, ctrl=False, shift=False):
    for kind in ("rawKeyDown", "keyUp"):
        await b.send("Input.dispatchKeyEvent", type=kind, key=key, code=code, windowsVirtualKeyCode=vk,
                     modifiers=(2 if ctrl else 0) + (8 if shift else 0))


def test_a_terminal_copies_its_selection_and_pastes_and_ctrl_c_interrupts_without_one():
    async def t(b, dev):
        await _clipboard_allowed(b)
        await b.js("document.getElementById('main').innerHTML = '<div id=t style=\"width:800px;height:300px\"></div>'")
        # xterm.js's own Terminal, kept for the test to select in.
        await b.js("""(async () => {
          const act = await import('/ui/app/activity.js');
          await act.loadScript('/ui/vendor/xterm/xterm.js');
          const T = window.Terminal;
          window.Terminal = class extends T { constructor(o) { super(o); window.xt = this; } };
          window.term = await act.terminalAt('/term', document.getElementById('t'), (s) => { window.st = s; });
        })()""")
        await b.until("window.st === 'connected' && xt.buffer.active.getLine(0).translateToString().includes('hello')")
        await b.js("term.focus()")

        async def got(want):
            for _ in range(60):
                if dev.typed == want:
                    return
                await asyncio.sleep(0.05)
            raise AssertionError(dev.typed)
        await _press(b, "c", "KeyC", 67, ctrl=True)
        await got(b"\x03")
        await b.js("window.kept = []; document.addEventListener('keydown', (e) => kept.push(e.defaultPrevented))")
        # A selection: Ctrl+C copies it, sends nothing and lets it go; the next one interrupts.
        await b.js("xt.select(0, 0, 5)")
        await _press(b, "c", "KeyC", 67, ctrl=True)
        await b.until("navigator.clipboard.readText().then((x) => x === 'hello')")
        await b.until("!xt.hasSelection()")
        assert dev.typed == b"\x03"
        await b.js("xt.select(6, 0, 5)")
        await _press(b, "C", "KeyC", 67, ctrl=True, shift=True)
        await b.until("navigator.clipboard.readText().then((x) => x === 'world')")
        assert await b.js("kept") == [True, True]                # the browser's inspector stays shut
        # Pasted in brackets, so its lines don't run one by one.
        dev.typed = b""
        await b.js("navigator.clipboard.writeText('a\\nb')")
        await _press(b, "V", "KeyV", 86, ctrl=True, shift=True)
        await got(b"\x1b[200~a\rb\x1b[201~")
        dev.typed = b""
        await _press(b, "Insert", "Insert", 45, shift=True)
        await got(b"\x1b[200~a\rb\x1b[201~")
        dev.typed = b""
        await _press(b, "v", "KeyV", 86, ctrl=True)               # the program's
        await got(b"\x16")
    run_page(t)


FAKE_RFB = """window.rfb = Object.assign(new EventTarget(), {keys: [], focus() {}, sendKey(k, c, d) { this.keys.push([k, d ?? null]); }})"""


def test_a_screens_clipboard_menu_types_and_copies_both_ways():
    async def t(b, dev):
        await _clipboard_allowed(b)
        await b.js(FAKE_RFB)
        await b.js("document.getElementById('main').innerHTML = '<div id=bar></div>'")
        await b.js("import('/ui/app/clipboard.js').then((m) => { window.cb = m; m.clipMenu(document.getElementById('bar'), "
                   "{input: true, rfb: () => window.rfb, path: '/instances/m/a', what: 'VM'}); })")
        item = "document.querySelector('.clipmenu [data-clip={}]')".format

        async def pick(do):
            await b.until("!document.querySelector('.clipmenu [data-menu]').disabled")
            await b.js("document.querySelector('.clipmenu [data-menu]').click()")
            await b.until(f"{item(do)}.offsetWidth && !{item(do)}.disabled")
            await b.js(f"{item(do)}.click()")
        await b.js("navigator.clipboard.writeText('aB')")
        await pick("type")
        await b.until("rfb.keys.length === 4")
        assert await b.js("rfb.keys") == [[97, None], [0xffe1, True], [66, None], [0xffe1, False]]
        # Several lines are shown first; characters a US keyboard lacks can't be typed.
        await b.js("rfb.keys = []; navigator.clipboard.writeText('x\\ny')")
        await pick("type")
        await b.until("document.querySelector('dialog [data-about]')?.textContent === 'Presses Enter once'")
        assert await b.js("rfb.keys.length") == 0
        await b.js("(t => { t.value = 'é'; t.dispatchEvent(new Event('input')); })(document.querySelector('dialog textarea'))")
        assert await b.js("document.querySelector('dialog button[value=ok]').disabled")
        assert "é" in await b.js("document.querySelector('dialog [data-about]').textContent")
        await b.js("(t => { t.value = 'x\\ny'; t.dispatchEvent(new Event('input')); })(document.querySelector('dialog textarea'))")
        await b.js("document.querySelector('dialog button[value=ok]').click()")
        await b.until("rfb.keys.length === 3")
        assert await b.js("rfb.keys.map((k) => k[0])") == [120, 0xff0d, 121]
        # Both ways, any text.
        await b.js("navigator.clipboard.writeText('größe')")
        await pick("set")
        for _ in range(60):
            if dev.clip == "größe":
                break
            await asyncio.sleep(0.05)
        assert dev.clip == "größe"
        dev.clip = "zurück"
        await pick("get")
        await b.until("navigator.clipboard.readText().then((x) => x === 'zurück')")
        # A desktop that can't: said, its items off, typing still there.
        dev.clip_state = {"ok": False, "why": "xclip isn't installed there", "missing": True}
        await b.until("!document.querySelector('.clipmenu [data-menu]').disabled")
        await b.js("document.querySelector('.clipmenu [data-menu]').click()")
        await b.until("document.querySelector('.clipmenu .mnote').textContent.includes('xclip')")
        assert await b.js(f"[{item('set')}.disabled, {item('get')}.disabled, {item('type')}.disabled]") == [True, True, False]
    run_page(t)


def test_a_long_text_is_typed_no_faster_than_qemu_plays_it_and_can_be_stopped():
    async def t(b, dev):
        await b.js(FAKE_RFB)
        await b.js("import('/ui/app/clipboard.js').then((m) => { window.done = null; window.t0 = performance.now(); "
                   "m.typeInto(rfb, 'x'.repeat(2000)).then((r) => { window.done = r; }); })")
        await b.until("!!document.querySelector('.toast.typing')")
        await asyncio.sleep(1)
        sent, ms = await b.js("[rfb.keys.length, performance.now() - t0]")
        assert 5 < sent <= ms / 24 + 2                            # 12 ms for each of a key's two events
        await b.js("document.querySelector('.toast.typing button').click()")
        await b.until("done === false")
        assert await b.js("rfb.keys.length") < 2000 and not await b.js("!!document.querySelector('.toast.typing')")
    run_page(t)


ENVTO = """(async () => {
  const [core, page] = await Promise.all([import("/ui/app/core.js"), import("/ui/app/placeenv.js")]);
  core.state.hubLast = "#/machines/vms";
  await page.viewPlaceEnv("vm:deb");
  window.q = (s) => document.querySelector(s);
  window.type = (s, v) => { const i = q(s); i.focus(); i.value = v; i.dispatchEvent(new InputEvent("input", { bubbles: true })); };
})()"""
GO = "q('[data-peadd=\"1\"]')"


def test_a_tool_is_added_in_a_layer_on_an_environment_that_is_there_already():
    async def test(b, dev):
        await b.js(ENVTO)
        await b.js("q('[data-peenv=here]').click()")
        assert "on deb already" in await b.js("q('.st-msg').textContent") and await b.js(f"{GO}.disabled") is True
        await b.js("q('.peown').click()")
        # What it has is marked, and can't be asked for again; short names beside the labels.
        assert await b.js("[q('[data-tptool=git]').checked, q('[data-tptool=git]').disabled]") == [True, True]
        assert "in here already" in await b.js("q('[data-tptool=git]').closest('label').textContent")
        assert await b.js("q('[data-tptool=qt6]').closest('label').querySelector('.tid').textContent") == "qt6"
        await b.js("q('[data-tptool=cmake]').click()")
        await b.js("q('.stnav button:last-child').click()")
        assert await b.js("q('#pe-name').value") == "here-cmake"
        await b.until("/deb → here built → cmake to build/.test(q('.pechain').textContent.replace(/\\s+/g, ' '))")
        await b.js(f"{GO}.click()")
        await b.until("location.hash === '#/machines/vms'")
        (_, path, put), *rest = dev.env_calls
        assert path == "/envs/here-cmake" and put["toml"] == 'base = "here"\ntoolsets = ["cmake"]\n'
        assert rest == [("POST", "/envs/here-cmake/places", {"target": "vm:deb"}), ("POST", "/containers/tools", {"name": "here-cmake@vm:deb"})]
    run_page(test)


def test_environments_are_layered_moved_and_merged():
    async def test(b, dev):
        await b.js(ENVTO)
        layers = "[...document.querySelectorAll('.pelayer strong')].map((x) => x.textContent)"       # the top one first
        await b.js("q('[data-peenv=here]').click(); q('[data-peenv=c-dev]').click()")
        assert await b.js(layers) == ["c-dev", "here"] and "c-dev@here" in await b.js("q('.stchips').textContent")
        await b.js("q('[data-pelayer=up][data-i=\"0\"]').click()")
        assert await b.js(layers) == ["here", "c-dev"] and "here@c-dev" in await b.js("q('.stchips').textContent")
        await b.js("q('[data-pemerge]').click()")
        assert "c-dev+here" in await b.js("q('.stchips').textContent")
        await b.js("q('[data-peadd=\"0\"]').click()")
        await b.until("location.hash === '#/machines/vms'")
        assert dev.env_calls[0][1:] == ("/envs/c-dev-here", {"toml": 'base = "c-dev+here"\ntoolsets = []\n'})
    run_page(test)


def test_the_full_name_is_shown_and_can_be_typed():
    async def test(b, dev):
        await b.js(ENVTO)
        full, msg = "q('#pe-full').value", "q('.st-msg').textContent"
        layers = "[...document.querySelectorAll('.pelayers .pelayer strong')].map((x) => x.textContent)"
        await b.js("q('[data-peenv=here]').click(); q('[data-peenv=c-dev]').click()")
        assert await b.js(full) == "c-dev@here"
        # Typed: the same choices as made by hand, and the machine after it is taken as well.
        await b.js("type('#pe-full', 'qt6@here@vm:deb')")
        assert await b.js(layers) == ["qt6", "here"] and await b.js(full) == "qt6@here@vm:deb"
        await b.js("q('#pe-full').dispatchEvent(new Event('change', {bubbles: true})); q('#pe-full').blur()")
        assert await b.js(full) == "tool:qt6@here"
        # What isn't one, or can't go here, is said, and nothing is added meanwhile.
        for text, why in (("nope@here", "No environment or tool nope"), ("here@", "missing"), ("win", "win:"), ("msvc@here", "Windows only"),
                          ("here+here", "twice"), ("tool:@here", "No environment or tool"), ("cmake=@here", "isn't a version")):
            await b.js(f"type('#pe-full', '{text}')")
            assert why in await b.js(msg), text
            assert await b.js(f"{GO}.disabled") is True and await b.js(full) == text
        # A tool among the layers, a version, and one an environment below has already.
        for text, shown in (("here+cmake=3.31.*", ["tool:cmake=3.31.*", "here"]), ("git=2.*@here", ["tool:git=2.*", "here"]), ("c-dev@qt6", ["c-dev", "tool:qt6"])):
            await b.js(f"type('#pe-full', '{text}')")
            assert await b.js(layers) == shown
        # Tools ticked are in it.
        await b.js("type('#pe-full', 'here'); q('#pe-full').blur(); q('.peown').click(); q('[data-tptool=cmake]').click()")
        assert await b.js(full) == "tool:cmake@here"
        await b.js("type('#pe-full', 'c-dev@tool:qt6'); q('#pe-full').blur()")
        await b.js("q('[data-peadd=\"0\"]').click()")
        await b.until("location.hash === '#/machines/vms'")
        assert dev.env_calls[0][1:] == ("/envs/qt6-c-dev", {"toml": 'base = "c-dev@tool:qt6"\ntoolsets = []\n'})
    run_page(test)


def test_adding_the_same_environment_again_uses_the_one_there_is():
    async def test(b, dev):
        dev.envs = [*dev.envs, {**dev.envs[0], "name": "here-cmake", "toolsets": ["cmake"], "base": "here", "toml": 'base = "here"\n'}]
        await b.js(ENVTO)
        await b.js("type('#pe-full', 'cmake@here'); q('#pe-full').blur()")
        assert await b.js("q('.st-msg').textContent") == "Uses the existing environment here-cmake"
        await b.js("q('[data-pestep=review]').click()")
        assert await b.js("[q('#pe-name').value, q('#pe-desc').closest('.afld').hidden]") == ["here-cmake", True]
        # Another name: one of its own.
        await b.js("type('#pe-name', 'mine')")
        assert await b.js("[q('.st-msg').textContent, q('#pe-desc').closest('.afld').hidden]") == ["Adds mine to deb", False]
        await b.js("type('#pe-name', 'here-cmake')")
        await b.js("q('[data-peadd=\"0\"]').click()")
        await b.until("location.hash === '#/machines/vms'")
        assert dev.env_calls == [("POST", "/envs/here-cmake/places", {"target": "vm:deb"})]
    run_page(test)


# A machine's tree: its setup, and the environments put on it (env_rows), as /targets has them.
TREE = """(async (rows, builds, disks) => {
  const [hw, docker] = await Promise.all([import("/ui/app/hardware.js"), import("/ui/app/docker.js")]);
  window.q = (s) => document.querySelector(s);
  if (!window.treeOn) { window.treeOn = true; docker.start(); }
  const row = (r) => ({ target: "vm:deb", alias: "", toolsets: [], packages: [], base: "", on: "", want: "", id: "", key: "", state: "none", shared: [], ...r });
  q("#main").innerHTML = hw.diskRows({ guest: "deb", os: "linux", image: "1", instances: [], layers: [], building: [], busy: [], queued: [], versions: [], problems: [], env_rows: rows.map(row), layer_builds: builds,
    disks: [{ id: "b", kind: "base", version: "1", versions: ["1"], current: true, bytes: 9, parent: "" }, { id: "s", kind: "setup", version: "1", bytes: 9, parent: "b" }, ...disks] });
})"""


def test_an_environment_waiting_for_another_is_under_it():
    async def test(b, dev):
        box, pixi = {"env": "box", "want": "k1"}, {"env": "pixi", "base": "box", "on": "k1", "want": "k2"}
        build = {"key": "k1", "label": "box tools", "tools": True, "on": "", "user": "me", "since": 1}
        deep = """(name) => { const e = [...document.querySelectorAll('.lrow')].find((x) => x.querySelector('.lname').textContent.trim().endsWith(name));
            const at = [...document.querySelectorAll('.lrow')].indexOf(e); return [at, Math.round(e.querySelector('.lname').getBoundingClientRect().left), e.querySelector('.lmeta').textContent.includes('on box')]; }"""

        async def where(name):
            return await b.js(f"({deep})('{name}')")
        for rows, builds in (([pixi, box], []), ([pixi, box], [build]), ([pixi], [build])):       # its row, its row building, only a build
            await b.js(f"{TREE}({json.dumps(rows)}, {json.dumps(builds)}, [])")
            (i, x, _), (j, y, on) = await where("box"), await where("pixi")
            assert j == i + 1 and y > x and not on
        await b.js(f"{TREE}({json.dumps([pixi])}, [], [])")                                       # nowhere yet: said
        assert (await where("pixi"))[2] is True
    run_page(test)


def test_an_environment_is_deleted_from_a_machine_only_where_nothing_else_has_it():
    async def test(b, dev):
        one = [{"target": "vm:deb"}]
        dev.envs = [{**dev.envs[0], "name": n, "base": base, "on": on, "builtin": n == "own"} for n, base, on in (
            ("free", "", one), ("two", "", [*one, {"target": "vm:other"}]), ("under", "", one), ("top", "tool:git@under", []), ("own", "", one))]
        await b.js(f"{TREE}({json.dumps([{'env': n} for n in ('free', 'two', 'under', 'own')])}, [], [])")
        await b.js("q('.lrow [data-envtools=free]').closest('.menu').querySelector('[data-menu]').click()")
        item = "(n) => { const e = q(`[data-envtools=${n}]`).closest('.menu').querySelector('.envdel'); return e && [e.firstElementChild.disabled, e.firstElementChild.title]; }"
        await b.until(f"({item})('free')[0] === false")
        for n, why in (("two", "Also on other"), ("under", "top is built on it")):
            await b.js(f"q('[data-envtools={n}]').closest('.menu').querySelector('[data-menu]').click()")
            await b.until(f"({item})('{n}')[1].includes('{why}')")
            assert (await b.js(f"({item})('{n}')"))[0] is True
        await b.js("q('[data-envtools=own]').closest('.menu').querySelector('[data-menu]').click()")
        await b.until(f"({item})('own') === null")
        await b.js("q('[data-envdelete=free]').dispatchEvent(new PointerEvent('pointerdown', {bubbles: true, button: 0}))")
        for _ in range(40):
            if len(dev.env_calls) == 2:
                break
            await asyncio.sleep(0.1)
        assert dev.env_calls == [("DELETE", "/envs/free/places", {"target": "vm:deb"}), ("DELETE", "/envs/free", {})]
    run_page(test)


def test_an_environment_is_added_on_another_and_on_another_computers_machine():
    async def test(b, dev):
        links = "[...document.querySelectorAll('[data-href*=envto], a.addenv')].map((x) => decodeURIComponent(x.dataset.href || x.getAttribute('href')))"
        one = {"env": "here", "want": "k1"}
        await b.js(f"{TREE}({json.dumps([one])}, [], [])")
        assert await b.js(links) == ["#/envto/vm:deb", "#/envto/vm:deb/here", "#/envto/vm:deb"]
        # Another computer's page: its own environments as they are, this computer's changed from here.
        await b.js("import('/ui/app/core.js').then((c) => { c.state.where = 'lab1'; c.state.base = '/nodes/lab1'; })")
        rows = [{"env": "itsown", "want": "k1"}, {"env": "mine", "want": "k2", "target": "vm:lab1/deb", "mine": True, "building": "j7"}]
        await b.js(f"{TREE}({json.dumps(rows)}, {json.dumps([{'key': 'k2', 'label': 'mine tools', 'tools': True, 'on': '', 'user': 'me', 'since': 1}])}, [])")
        assert await b.js(links) == ["#/envto/vm:lab1/deb", "#/envto/vm:lab1/deb/mine", "#/envto/vm:lab1/deb"]
        assert await b.js("[...document.querySelectorAll('[data-envtools]')].map((x) => x.dataset.envtools)") == ["mine"]
        assert await b.js("q('a[href*=\"job/j7\"]').getAttribute('href')") == "#/job/j7"
        assert await b.js("[q('[data-act=\"DELETE /jobs/j7\"]').dataset.cwhere, q('[data-act*=places]').dataset.cwhere]") == ["", ""]
        assert await b.js("!!q('[data-prog=\"deb/k2\"]')") is True
        await b.js("import('/ui/app/core.js').then((c) => { c.state.where = ''; c.state.base = ''; })")
        # The page it opens: that environment chosen; one that can't be is said.
        page = "(async (on) => { await (await import('/ui/app/placeenv.js')).viewPlaceEnv('vm:deb', on); })"
        await b.js(f"{page}('here')")
        assert await b.js("[q('#pe-full').value, q('.pelayers .pelayer strong').textContent]") == ["here", "here"]
        await b.js(f"{page}('gone')")
        assert "No environment or tool gone" in await b.js("q('.st-msg').textContent")
    run_page(test)


TABS = """(async () => {
  document.getElementById('main').innerHTML = `<div id="tabs" data-memo="vm:m/a"><div class="tabbar" id="tabbar"><button class="tab on" data-tab="console">Console</button>
    <button class="tab add" id="addterm">+ Terminal</button><div class="spacer"></div></div>
    <div id="tabpanes"><div class="pane" data-pane="console"></div></div></div>`;
  const act = await import('/ui/app/activity.js'), tools = await import('/ui/app/screentools.js');
  await act.loadScript('/ui/vendor/xterm/xterm.js');
  if (!window.xts) {
    window.xts = [];
    const T = window.Terminal;
    window.Terminal = class extends T { constructor(o) { super(o); xts.push(this); } };
    window.text = (t = xts.at(-1)) => { let s = ''; for (let y = 0; y < t.buffer.active.length; y++) s += t.buffer.active.getLine(y).translateToString(true) + '\\n'; return s; };
    window.names = () => [...document.querySelectorAll('div.tab')].map((t) => t.textContent.replace(/\\s+/g, ' ').trim() + (t.classList.contains('on') ? ' on' : ''));
  }
  window.look = act.wireTabs((el, cb, cwd, keep) => act.terminalAt('/sh/terminal', el, cb, '', keep), '/sh/terminals');
  tools.restoreTab('vm:m/a');
})()"""


def test_terminals_come_back_after_a_reload_and_pinned_ones_show_in_every_view():
    async def test(b, dev):
        async def reload():
            await b.send("Page.reload")
            await asyncio.sleep(0.3)
            await b.until("window.ready === true && !window.xts")
            await b.js(TABS)

        async def typed(text):
            for ch in text:
                await b.send("Input.dispatchKeyEvent", type="char", text=ch)
        await b.js(TABS)
        await b.js("document.getElementById('addterm').click()")
        await b.until("names()[0] === 'Terminal 1 × on' && document.activeElement.closest('.term') && text().includes('$')")
        # A program's question is answered once, not again by the page that shows it later.
        await typed("printf '\\033[c'; X=kept; echo $X-1\r")
        await b.until("text().includes('kept-1')")
        await typed("\x15")                                       # what the answer typed at the prompt
        await reload()
        await b.until("names()[0] === 'Terminal 1 × on' && text().includes('kept-1')")
        await b.until("!!document.activeElement.closest('.term')")
        await typed("echo $X-2\r")
        await b.until("text().includes('kept-2')")
        [s] = dev.kept.sessions.values()
        assert s.out.data.count(b"[?1;2c") <= 1 and (await b.js("xts.at(-1).cols")) == s.size[0]
        # Pinned: another view (one that remembers nothing) has it as well.
        assert dev.kept.pinned("vm:m/a", "") == []
        await b.js("document.querySelector('[data-pin]').click()")
        await b.until("!!document.querySelector('[data-pin][aria-pressed=true]') && !!document.querySelector('div.tab button.hold')")
        await b.js("window.addEventListener('pagehide', () => setTimeout(() => sessionStorage.clear())); sessionStorage.clear()")
        await reload()
        await b.until("names()[0] === 'Terminal 1 ×' || names()[0] === 'Terminal 1 × on'")
        # A plain click on its x only says to hold it; held, it ends for all.
        await b.js("document.querySelector('div.tab button.hold').click()")
        assert dev.kept.sessions
        await b.js("(() => { const x = document.querySelector('div.tab button.hold'); x.dataset.held = '1'; x.click(); })()")
        await b.until("names().length === 0 && document.querySelector('#tabbar .on').dataset.tab === 'console'")
        for _ in range(60):
            if not dev.kept.sessions:
                break
            await asyncio.sleep(0.1)
        assert not dev.kept.sessions
    run_page(test)


def test_a_terminal_ended_before_it_is_connected_ends():
    async def test(b, dev):
        await b.js(TABS)
        await b.js("document.getElementById('addterm').click()")
        await b.until("names()[0] === 'Terminal 1 × on' && !!document.querySelector('[data-pin]')")
        await b.js("document.querySelector('[data-pin]').click()")
        await b.until("!!document.querySelector('[data-pin][aria-pressed=true]')")
        [s] = dev.kept.sessions.values()
        # Another view of it, whose connection is only being made.
        await b.js(f"""(async () => {{
          const el = document.createElement('div');
          document.body.append(el);
          const t = await (await import('/ui/app/activity.js')).terminalAt('/sh/terminal', el, () => {{}}, '', {{ id: '{s.id}', told() {{}} }});
          t.end();
          t.close();
        }})()""")
        await b.until("names().length === 0")
        assert not dev.kept.sessions
    run_page(test)


def test_a_terminals_rows_and_columns_all_fit_at_every_size():
    async def test(b, dev):
        cut = await b.js("""(async () => {
          document.getElementById('main').innerHTML = '<div class="pane"><div class="term"></div></div>';
          const el = document.querySelector('.term'), pane = el.parentElement;
          await (await import('/ui/app/activity.js')).terminalAt('/term', el, () => {});
          const cut = [], frame = () => new Promise((ok) => requestAnimationFrame(() => setTimeout(ok, 30)));
          for (let i = 0; i < 24; i++) {
            pane.style.height = `${200 + i}px`; pane.style.width = `${500 + i}px`;
            await frame(); await frame();
            const s = el.querySelector('.xterm-screen').getBoundingClientRect(), r = el.getBoundingClientRect();
            if (s.height < 100 || s.bottom > r.bottom || s.right > r.right) cut.push([200 + i, s.bottom - r.bottom, s.right - r.right]);
          }
          return cut;
        })()""")
        assert cut == []
    run_page(test)


def test_a_container_without_a_screen_shows_its_output_and_follows_its_state():
    async def test(b, dev):
        await b.js("import('/ui/app/containers.js').then((m) => m.viewContainer('box'))")
        await b.until("document.getElementById('console')?.textContent.includes('hello from it')")
        dev.box = {**dev.box, "state": "paused"}
        await b.js("import('/ui/app/core.js').then((c) => { c.state.refresh(); })")
        await b.until("document.getElementById('ihead')?.textContent.includes('paused')")
    run_page(test)


def test_a_vm_is_started_on_a_running_groups_network():
    async def test(b, dev):
        ask = """(async (joins) => { const c = await import('/ui/app/core.js');
          c.state.targets = { vms: [{ guest: 'deb', joins }], capacity_mb: 8192 };
          (await import('/ui/app/workbench.js')).startVm('deb', 'setup'); })(%s)"""
        q = "document.querySelector('dialog [name={}]')".format
        await b.js(ask % "true")
        await b.until(f"!!{q('network')}")
        assert await b.js(f"[...{q('network')}.options].map((o) => o.textContent)") == ["none", "web (group): web1, web2", "shop", "New network…"]
        assert await b.js(f"!{q('as')}.offsetParent")                     # asked once a network is picked
        await b.js(f"{{ {q('network')}.value = 'web'; {q('network')}.dispatchEvent(new Event('change')); {q('as')}.value = 'look'; }}")
        assert await b.js(f"!!{q('as')}.offsetParent")
        await b.js("document.querySelector('dialog button[value=ok]').click()")
        await b.until("!document.querySelector('dialog')")
        await b.until("location.hash.includes('deb/look')")
        assert (dev.started["network"], dev.started["as"]) == ("web", "look")
        # One that isn't up yet: its name is asked for, and needed.
        await b.js(ask % "true")
        await b.until(f"!!{q('network')}")
        await b.js(f"{{ {q('network')}.value = '+'; {q('network')}.dispatchEvent(new Event('change')); }}")
        assert await b.js(f"!!{q('newnet')}.offsetParent && !document.querySelector('dialog form').checkValidity()")
        await b.js(f"{q('newnet')}.value = 'lan'; document.querySelector('dialog button[value=ok]').click()")
        await b.until("!document.querySelector('dialog')")
        await b.until("document.querySelectorAll('.toast').length > 0")
        assert (dev.started["network"], dev.started["new_network"]) == ("lan", True)
        # A machine that can't join isn't asked.
        await b.js(ask % "false")
        await b.until("!!document.querySelector('dialog [name=memory]')")
        assert await b.js(f"!{q('network')}")
    run_page(test)


NET = "document.querySelector('[data-net={}]')".format


def test_the_networks_page_shows_who_is_on_each_and_what_is_wrong():
    async def test(b, dev):
        await b.js("""(async () => { const n = await import('/ui/app/networks.js'); n.start();
          await n.viewNetworks({ vms: [{ guest: 'deb', joins: true, image: '3', disks: [{ kind: 'setup', version: '3', spec: 'setup' }] }, { guest: 'win' }],
            capacity_mb: 8192 }); })()""")
        await b.until(f"!!{NET('shop')}?.querySelector('[data-member=desk]')")
        shop = await b.js(f"{NET('shop')}.innerText")
        assert "4 members" in shop and "no way out" in shop and "connection lost" in shop
        row = lambda m: f"{NET('shop')}.querySelector('[data-member={m}]')"  # noqa: E731
        links = [await b.js(f"{row(m)}.querySelector('a')?.getAttribute('href')") for m in ("db", "check", "client", "desk")]
        assert links == ["#/running/container/wjtest-group-db-node1", None, "#/running/container/wjtest-term-1", "#/@lab1/running/vm/deb/l-1"]
        assert [await b.js(f"[...{row(m)}.querySelectorAll('button')].map((x) => x.textContent)") for m in ("db", "check", "client", "desk")] == \
            [["Disconnect"], [], ["Disconnect", "Clear delay and loss"], ["Reconnect"]]
        # One whose state can't be had says why; one made on another computer isn't listed.
        assert "being changed by another command" in await b.js(f"{NET('web')}.innerText") and await b.js(f"!{NET('lan')}")
        for m, k in (("db", 0), ("client", 1), ("desk", 0)):
            n = len(dev.faults_asked)
            await b.js(f"{row(m)}.querySelectorAll('button')[{k}].click()")
            while len(dev.faults_asked) == n:
                await asyncio.sleep(0.02)
        assert dev.faults_asked == [("shop", "netdown db"), ("shop", "net client ok"), ("shop", "netup desk")]
    run_page(test)


def test_a_network_is_split_healed_and_joined_by_a_new_vm():
    async def test(b, dev):
        await b.js("""(async () => { const n = await import('/ui/app/networks.js'); n.start();
          await n.viewNetworks({ vms: [{ guest: 'deb', joins: true, image: '3', disks: [{ kind: 'setup', version: '3', spec: 'setup' }] }],
            capacity_mb: 8192 }); })()""")
        await b.until(f"!!{NET('shop')}?.querySelector('[data-netsplit]')")
        await b.js(f"{NET('shop')}.querySelector('[data-netsplit]').click()")
        ok = "document.querySelector('dialog button[value=ok]')"
        await b.until(f"!!{ok}")
        assert await b.js(f"{ok}.disabled")                               # each side needs a member
        pick = lambda m, v: f"document.querySelector('dialog input[name=\"side:{m}\"][value=\"{v}\"]').click()"  # noqa: E731
        await b.js(f"{pick('db', 1)}; {pick('client', 2)}; {pick('desk', 2)}")
        assert await b.js(f"!{ok}.disabled && !document.querySelector('dialog').innerText.includes('check')")
        await b.js(f"{ok}.click()")
        await b.until(f"!!{NET('shop')}?.querySelector('[data-netfault=heal]')")
        assert "client, desk" in await b.js(f"{NET('shop')}.querySelector('.netsides').innerText")
        await b.js(f"{NET('shop')}.querySelector('[data-netfault=heal]').click()")
        await b.js(f"{NET('shop')}.querySelector('[data-netvm]').click()")
        await b.until("!!document.querySelector('dialog [name=network]')")
        assert await b.js("document.querySelector('dialog [name=network]').value") == "shop"
        assert await b.js("!!document.querySelector('dialog [name=as]').offsetParent")
        await b.js(f"document.querySelector('dialog [name=as]').value = 'look'; {ok}.click()")
        await b.until("location.hash.includes('deb/look')")
        assert (dev.started["on"], dev.started["network"], dev.started["as"]) == ("setup", "shop", "look")
        assert dev.faults_asked == [("shop", "split db client,desk"), ("shop", "heal")]
    run_page(test)


def test_a_network_is_removed_from_its_menu():
    async def test(b, dev):
        await b.js("(async () => { const n = await import('/ui/app/networks.js'); n.start(); await n.viewNetworks({ vms: [], capacity_mb: 8192 }); })()")
        await b.until(f"!!{NET('shop')}?.querySelector('[data-member=desk]') && {NET('web')}.innerText.includes('no state')")
        button = lambda n: f"{NET(n)}.querySelector('[data-netdown]')"  # noqa: E731
        said = await b.js(f"{button('shop')}.title")
        assert "the group db" in said and "client, desk are disconnected" in said, said
        assert await b.js(f"{button('web')}.textContent") == "Remove group"                 # its own network: the group's
        await b.js(f"{button('shop')}.click()")                                             # only clicked: nothing goes
        await b.js(f"{button('shop')}.dispatchEvent(new PointerEvent('pointerdown', {{bubbles: true, button: 0}}))")
        await b.until(f"!{NET('shop')} && !!{NET('web')}")
        assert dev.networks_removed == ["shop"]
    run_page(test)


def test_dockers_networks_tab_has_every_network_and_a_wjtest_ones_vms():
    async def test(b, dev):
        dev.networks = [{"name": "shop", "hub": "", "own": False, "internal": False, "members": [
            {"name": "desk", "kind": "vm", "at": "local", "group": "", "ip": "10.5.1.12", "on": "deb/l-1"},
            {"name": "far", "kind": "vm", "at": "lab1", "group": "", "ip": "10.5.2.10", "on": "deb/l-2"}]}]
        net = {"driver": "bridge", "subnets": ["10.5.1.0/24"], "internal": False, "built_in": False, "wjtest": "", "hub": "", "project": "", "containers": []}
        dev.engine_nets = [{**net, "name": "wjtest-net-shop", "wjtest": "shop", "containers": [
            {"name": "wjtest-net-shop-switch", "state": "running", "ip": "10.5.1.2", "project": "", "shares": ""}]},
            {**net, "name": "blog_default", "project": "blog", "containers": [{"name": "blog-web", "state": "exited", "ip": "", "project": "blog", "shares": ""}]},
            {**net, "name": "empty<b>"}]
        rows = await b.js("""(async () => { const n = await import('/ui/app/networks.js'), m = document.getElementById('main');
          m.innerHTML = n.engineNetsHtml(await n.engineNets());
          return [...m.querySelectorAll('tbody tr')].map((r) => [...r.cells].map((c) => c.textContent.replace(/\\s+/g, ' ').trim()).join(' | ')); })()""")
        assert len(rows) == 6
        assert "wjtest-net-shop" in rows[0] and "bridge · 10.5.1.0/24" in rows[0]
        assert "wjtest-net-shop-switch" in rows[1] and "running" in rows[1] and "10.5.1.2" in rows[1]
        assert "deb/l-1" in rows[2] and "desk" in rows[2] and "10.5.1.12" in rows[2]
        assert "Compose project blog" in rows[3] and "exited" in rows[4]
        assert "empty<b>" in rows[5] and "not in use" in rows[5]
        assert await b.js("document.querySelector('[data-enginenet=\"wjtest-net-shop\"] a').getAttribute('href')") == "#/machines/networks"
    run_page(test)


def test_what_is_on_a_network_carries_its_name():
    async def test(b, dev):
        dev.networks = [*dev.networks, {"name": "sea", "hub": "", "own": False, "internal": False, "members": [
            {"name": "db", "kind": "group", "at": "local", "group": "db", "on": ""}, {"name": "t", "kind": "terminal", "at": "local", "group": "", "on": "term-1"},
            {"name": "v", "kind": "vm", "at": "lab1", "group": "", "on": "deb/l-1"}]}]
        got = await b.js("""(async () => { const n = await import('/ui/app/networks.js'); await n.netsLoad();
          const text = (h) => { const e = document.createElement('div'); e.innerHTML = h; return [e.textContent, !!e.querySelector('a')]; };
          return [n.netChip('', 'term-1'), n.netChip('lab1', 'deb/l-1'), n.netChip('', 'deb/l-1'), n.netChip('', 'deb/far'), n.netChip('', 'other'),
            n.groupChip('', { name: 'db', from: '' }), n.groupChip('', { name: 'db', from: 'alice' }), n.groupChip('', { name: 'web', from: '' })].map(text); })()""")
        assert got == [["sea", True], ["sea", True], ["", False], ["lan", False], ["", False], ["sea", True], ["", False], ["", False]]
    run_page(test)


def test_a_vms_ports_are_added_turned_off_and_shared():
    async def test(b, dev):
        await b.js("""(async () => {
          document.getElementById('main').innerHTML = '<div id="tabbar"><button data-tab="ports"><span class="tdot"></span></button></div><div class="pane"><div id="iports"></div></div>';
          (await import('/ui/app/ports.js')).portsPane('/instances/m/a', 'VM', document.getElementById('iports')); })()""")
        q = "document.querySelector('#iports {}')".format
        rows = "[...document.querySelectorAll('#iports tbody tr')].map((r) => [...r.cells].slice(1, 5).map((c) => c.innerText.trim()))"
        await b.until(f"!!{q('[data-portadd]')}")
        assert await b.js(rows) == [["9876", "rerun", "127.0.0.1:9876", "open"], ["80", "nothing listens", "127.0.0.1:8080", "set at its start"]]
        assert await b.js(f"{q('tbody a')}.href") == "http://127.0.0.1:9876/"
        assert await b.js("[...document.querySelectorAll('#iports [data-portadd]')].map((x) => x.textContent)") == ["3000 node"]
        # What listens, with one click; a refused one leaves what was typed.
        await b.js(f"{q('[data-portadd]')}.click()")
        await b.until(f"({rows}).length === 3 && !{q('[data-portadd]')}")
        await b.js(f"{{ const f = {q('form')}; f.port.value = '1'; f.requestSubmit(); }}")
        await b.until("!!document.querySelector('.toast')")
        assert await b.js(f"{q('form')}.port.value") == "1"
        await b.js(f"{{ const f = {q('form')}; f.port.value = '5000'; f.host.value = '5001'; f.requestSubmit(); }}")
        await b.until(f"({rows}).length === 4 && !{q('form')}.port.value")
        # Off, shared, removed.
        await b.js(f"{q('[data-porton]')}.click()")
        await b.until(f"({rows})[0][3] === 'off'")
        await b.js(f"{q('[data-portnet]')}.click()")
        await b.until(f"({rows})[1][2] === '192.0.2.5:3000'")
        assert await b.js("document.querySelector('#tabbar .tdot').className") == "tdot warn"
        assert await b.js(f"{q('[data-portwall]')}.textContent") == "ufw active"
        assert (await b.js(rows))[3][2] == "127.0.0.1:8080"
        await b.js(f"{q('[data-portrm]')}.click()")
        await b.until(f"({rows}).length === 3")
        assert dev.port_calls == [("POST", "", {"port": "3000"}), ("POST", "", {"port": "1", "host": None}),
                                  ("POST", "", {"port": "5000", "host": "5001"}), ("PATCH", "/9876", {"on": False}),
                                  ("PUT", "/network", {"on": True}), ("DELETE", "/9876", None)]
    run_page(test)


def test_a_toolsets_definition_has_its_headings_and_saves_without_them():
    async def test(b, dev):
        text = "q('#bpeditor .CodeMirror')?.CodeMirror.getValue() ?? q('#bpeditor textarea').value"
        view = """(async (id, sub) => { window.q = (s) => document.querySelector(s);
            await (await import("/ui/app/toolsets.js")).viewToolsets(id, sub); })"""
        await b.js(f"{view}('git', '')")
        await b.until("!!q('#bpeditor .CodeMirror, #bpeditor textarea')")
        assert await b.js("q('.bpitem.on .tid').textContent") == "git" and await b.js("q('h1 [data-tscopy]').textContent") == "git"
        assert await b.js(text) == '[git]\nlabel = "Git"\napt = ["git"]\n\n[git.macos]\nscript = "x.sh"\n'
        assert await b.js("q('.fvhead').hidden") is True
        # A copy: its own heading follows the name, and isn't in what's edited or saved.
        await b.js(f"{view}('git', 'copy')")
        await b.until("q('.fvhead')?.textContent === '[toolsets.git-custom]' && !!q('#bpeditor .CodeMirror, #bpeditor textarea')")
        await asyncio.sleep(0.2)
        for name in ("mine", "Not One"):
            await b.js(f"q('[name=tsid]').value = '{name}'; q('[name=tsid]').dispatchEvent(new Event('input', {{bubbles: true}}))")
            assert await b.js("q('.fvhead').textContent") == "[toolsets.mine]"
            assert await b.js(text) == 'label = "Git (custom)"\napt = ["git"]\n\n[toolsets.mine.macos]\nscript = "x.sh"\n'
        await b.js("q('[name=tsid]').value = 'mine'; q('[data-fvsave]').click()")
        await b.until("location.hash === '#/toolsets/mine'")
        (method, path, put), = dev.env_calls
        assert (method, path, put["new"]) == ("PUT", "/toolsets/mine", True)
        assert put["toml"] == 'label = "Git (custom)"\napt = ["git"]\n\n[macos]\nscript = "x.sh"\n'
    run_page(test)


def test_layers_that_cant_be_together_arent_added():
    async def test(b, dev):
        dev.env_problem = "two versions of cmake"
        await b.js(ENVTO)
        await b.js("q('[data-peenv=here]').click(); q('[data-peenv=c-dev]').click()")
        await b.until("/two versions of cmake/.test(q('.st-msg').textContent)")
        assert await b.js(f"{GO}.disabled") is True
        await b.js("q('[data-pelayer=out]').click(); q('[data-pelayer=out]').click()")
        assert await b.js("q('.st-msg').textContent") == "Choose an environment"
    run_page(test)


def test_an_existing_environment_is_added_to_a_vm_in_two_clicks():
    async def test(b, dev):
        await b.js(ENVTO)
        assert await b.js(f"{GO}.disabled") is True
        # Only what can go there is offered; the rest says why.
        assert await b.js("[...document.querySelectorAll('[data-peenv]')].map((x) => x.dataset.peenv)") == ["c-dev", "here"]
        off = await b.js("q('.envoff').textContent + q('.envoff').innerHTML")
        assert "MSVC" in off and "on it" in await b.js("q('[data-peenv=here]').textContent")
        await b.js("q('[data-peenv=c-dev]').click()")
        assert "Adds c-dev to deb" in await b.js("q('.st-msg').textContent")
        await b.js(f"{GO}.click()")
        await b.until("location.hash === '#/machines/vms'")
        assert dev.env_calls == [("POST", "/envs/c-dev/places", {"target": "vm:deb"}), ("POST", "/containers/tools", {"name": "c-dev@vm:deb"})]
    run_page(test)


def test_a_new_environment_is_built_from_its_tools_and_named_after_them():
    async def test(b, dev):
        await b.js(ENVTO)
        await b.js("q('[data-pekind=new]').click()")
        await b.js("q('[data-pestep=tools]').click()")
        assert await b.js(f"{GO}.disabled") is True
        await b.js("q('[data-tptool=qt6]').focus(); q('[data-tptool=qt6]').click()")                   # brings CMake
        assert await b.js("q('[data-tptool=cmake]').checked && document.activeElement === q('[data-tptool=qt6]')") is True
        await b.js("type('#pe-base', 'win')")                          # one that can't go there
        assert "Built on win" in await b.js("q('.st-msg').textContent") and await b.js(f"{GO}.disabled") is True
        await b.js("type('#pe-base', '')")
        await b.js("type('.tpextra', 'jq')")
        await b.js("q('.stnav button:last-child').click()")
        assert await b.js("q('#pe-name').value") == "cmake-qt6"
        assert "jq" in await b.js("q('.stpane').textContent")
        for name, no in (("c-dev", "already taken"), ("git", "a tool's name"), ("No Good", "lower-case")):
            await b.js(f"type('#pe-name', {name!r})")
            assert no in await b.js("q('.st-msg').textContent") and await b.js(f"{GO}.disabled") is True
        await b.js("type('#pe-name', 'gui')")
        await b.js("type('#pe-alias', 'taken')")
        assert "alias taken is already taken" in await b.js("q('.st-msg').textContent")
        await b.js("type('#pe-alias', 'g')")
        # Refused part way: its name is its own when it's tried again.
        dev.env_fail = "/envs/gui/places"
        await b.js("q('[data-peadd=\"0\"]').click()")
        await b.until(f"!{GO}.disabled")
        assert await b.js("!!q('.pepage')") is True
        dev.env_calls = []
        await b.js("q('[data-peadd=\"0\"]').click()")
        await b.until("location.hash === '#/machines/vms'")
        (_, path, put), *rest = dev.env_calls
        assert path == "/envs/gui" and 'toolsets = ["cmake", "qt6"]' in put["toml"] and 'packages = ["jq"]' in put["toml"]
        assert rest == [("POST", "/envs/gui/places", {"target": "vm:deb"}), ("POST", "/names", {"name": "g", "value": "env:gui@vm:deb"})]
    run_page(test)


def test_a_copy_of_an_environment_keeps_its_versions_packages_and_libraries():
    async def test(b, dev):
        await b.js(ENVTO)
        await b.js("q('[data-pekind=copy]').click()")
        await b.js("q('[data-peenv=c-dev]').click()")
        await b.until(f"!{GO}.disabled")
        await b.js("q('[data-pestep=tools]').click()")
        await b.js("q('[data-tptool=git]').click()")
        await b.js(f"{GO}.click()")
        await b.until("location.hash === '#/machines/vms'")
        _, path, put = dev.env_calls[0]
        assert path == "/envs/c-dev-custom"
        assert put["toml"] == 'description = "C (custom)"\ntoolsets = ["cmake=3.31.*"]\npackages = { apt = ["jq"] }\nvcpkg = ["fmt"]\n'
        assert dev.env_calls[-1] == ("POST", "/containers/tools", {"name": "c-dev-custom@vm:deb"})
    run_page(test)
