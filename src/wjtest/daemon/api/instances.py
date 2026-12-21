"""Instances (VMs): their state, actions, holds, screens and input; the node's own screen; installs by hand."""

from __future__ import annotations

import asyncio
import contextlib
import json
import tempfile
import time
from pathlib import Path

from aiohttp import web

from ... import config
from ...catalog import disktree, guests, guesttools
from ... import util
from .. import hostscreen, pools, server
from ..leases import ACTIVE, Lease
from ..server import API, Daemon, Helpers, Refused, caller, hold_run, may_input, pump, relay_vnc



def view_of(request) -> dict | None:
    """?region=X,Y,W,H&scale=F&max_size=N: part of the screen, or smaller (screencmds.parse_view)."""
    from ... import ui
    from ...cli import screencmds
    q = request.query
    try:
        return screencmds.parse_view(q.get("region", ""), q.get("scale", ""), q.get("max_size", ""))
    except ui.Fatal as e:
        raise Refused(str(e)) from None


def shaped(blob: bytes, view: dict) -> tuple[bytes, dict]:
    """A picture (PPM or PNG) as the view asks: PNG, and what it shows."""
    from ...agent.image import Image
    from ...cli import screencmds
    img = Image.from_ppm(blob) if blob[:2] == b"P6" else Image.from_png(blob)
    pic, info = screencmds.shape(img, view)
    return pic.png(), info


def view_headers(info: dict | None) -> dict:
    """What part of the screen a picture shows, and at what scale: X-Wjtest-View."""
    h = {"Cache-Control": "no-store"}
    if info:
        h["X-Wjtest-View"] = json.dumps(info, separators=(",", ":"))
    return h

class Routes:
    """This section's routes (handlers as methods), for daemon d; h: make_app's checks, and
    the helpers sections share."""

    def __init__(self, d: Daemon, h: Helpers) -> None:
        self.d, self.h = d, h
        self.need_admin, self.need_local, self.need_holder, self.need_owner, self.loop_run = self.h.need_admin, self.h.need_local, self.h.need_holder, self.h.need_owner, self.h.loop_run
        self.container_for = self.h.later('container_for')   # named_containers.py's
        self.containers_from = self.h.later('containers_from')   # named_containers.py's
        # Used by other sections too (h.later).
        self.h.instance = self.instance

    def register(self, r: web.RouteTableDef) -> None:
        """Its routes on r, in the order they match in."""
        r.get(API + "/instances/{guest}/{inst}")(self.get_instance)
        r.post(API + "/instances/{guest}/{inst}/{action:start|stop|kill|reset|discard|suspend|forget-state}")(self.instance_action)
        r.get(API + "/instances/{guest}/{inst}/hold")(self.hold)
        r.get(API + "/instances/{guest}/{inst}/ssh")(self.ssh_relay)
        r.get(API + "/instances/{guest}/{inst}/share-key")(self.share_key)
        r.post(API + "/instances/{guest}/{inst}/track")(self.track_paths)
        r.get(API + "/instances/{guest}/{inst}/screenshot")(self.screenshot)
        r.post(API + "/instances/{guest}/{inst}/input")(self.instance_input)
        r.get(API + "/instances/{guest}/{inst}/clipboard")(self.instance_clipboard)
        r.post(API + "/instances/{guest}/{inst}/clipboard/{do:get|set}")(self.instance_clipboard)
        r.get(API + "/docker/containers/{name}/clipboard")(self.container_clipboard)
        r.post(API + "/docker/containers/{name}/clipboard/{do:get|set}")(self.container_clipboard)
        r.get(API + "/instances/{guest}/{inst}/screen-wait")(self.instance_screen_wait)
        r.get(API + "/docker/containers/{name}/screen-wait")(self.container_screen_wait)
        r.post(API + "/docker/containers/{name}/input")(self.container_input)
        r.get(API + "/docker/containers/{name}/screenshot")(self.container_screenshot)
        r.get(API + "/instances/{guest}/{inst}/vnc")(self.vnc)
        r.get(API + "/host/screen")(self.host_screen_info)
        r.post(API + "/host/screen/lease")(self.host_screen_lease)
        r.put(API + "/host/screen/policy")(self.host_screen_policy)
        r.put(API + "/host/screen/password")(self.host_screen_password)
        r.get(API + "/host/screen/vnc")(self.host_screen_vnc)
        r.get(API + "/images/{guest}/install")(self.install_info)
        r.get(API + "/images/{guest}/install/vnc")(self.install_vnc)
        r.post(API + "/images/{guest}/install/finish")(self.install_finish)
        r.post(API + "/images/{guest}/install/stop")(self.install_stop)


    # -- instances --
    def instance(self, request) -> guests.Guest:
        return self.d._guest(f"{request.match_info['guest']}/{request.match_info['inst']}")

    async def get_instance(self, request):
        g = self.instance(request)
        c = caller(request)
        lease = self.d.leases.by_ref(g.ref)
        if lease and request.query.get("touch") and (not c.remote or lease.user == c.user):
            self.d.leases.touch(lease)
        out = self.d.instance_info(g)
        out["input"] = may_input(c, lease)
        # What it stands on (its project or saved layer, setup, base), for its page.
        out["chain"] = disktree.chain_names(self.d._guest(g.name), self.d.layout, g.disk) if g.disk.exists() else []
        return web.json_response(out)

    async def instance_action(self, request):
        g = self.instance(request)
        lease = self.d.leases.by_ref(g.ref)
        # A VM that doesn't exist yet (a machine's default, by its bare name) is whoever makes it.
        c = caller(request) if not lease and not g.instance.exists() else self.need_owner(request, g, lease)
        sub = {"start": "up", "stop": "down"}.get(request.match_info["action"], request.match_info["action"])
        body = await request.json() if request.can_read_body else {}
        job = self.d.submit_command(["vm", sub, g.ref], None, body.get("env", {}),
                               force=bool(request.query.get("force") or body.get("force")), user=c.user,
                               remote=c.remote)
        return web.json_response(job)

    async def hold(self, request):
        g = self.instance(request)
        c = self.need_holder(request, self.d.leases.by_ref(g.ref), g.ref)
        ws = web.WebSocketResponse(heartbeat=20)
        await ws.prepare(request)
        if not self.d._running(g):
            # A real computer is never "up" as a VM is: it's held, by a lease (or vm up).
            why = (f"{g.ref} is a physical machine nobody holds: wjtest lease {g.name}, or "
                   f"wjtest test {g.name} (a lease of its own)") if g.physical \
                else f"{g.ref} is not running (wjtest vm up {g.ref})"
            await ws.send_json({"error": why})
        else:
            await self.d.hold(ws, self.d._key(g), g.ref, request.query.get("label") or "a test", user=c.user, run=hold_run(request))
        await ws.close()
        return ws

    async def ssh_relay(self, request):
        """The instance's SSH as a WebSocket byte stream: `wjtest relay` (SSH's ProxyCommand)."""
        g = self.instance(request)
        self.need_holder(request, self.d.leases.by_ref(g.ref), g.ref)
        if not self.d._running(g):
            raise Refused(f"{g.ref} is not running")
        reader, writer = await asyncio.open_connection(g.ssh_host, g.port())
        ws = web.WebSocketResponse(max_msg_size=0)
        await ws.prepare(request)
        lease = self.d.leases.by_ref(g.ref)
        await pump(ws, reader, writer, lease, self.d)
        return ws

    async def share_key(self, request):
        """A shared physical machine's key (wjtest physical share), for its lease's holder: it
        logs in only from here, so only through the relay, which opens for the holder alone."""
        g = self.instance(request)
        c = self.need_holder(request, self.d.leases.by_ref(g.ref), g.ref)
        if not g.physical or (c.remote and c.user not in g.shared_with):
            raise web.HTTPForbidden(text=f"{g.ref} isn't shared with {c.user}")
        if not g.shared_with:
            raise Refused(f"{g.ref} isn't shared (wjtest physical share {g.name} <user>)")
        from ...providers.physical import share_key as key_path
        k = await self.loop_run().run_in_executor(None, key_path, self.d.layout, g.name)
        return web.Response(text=k.read_text(), content_type="text/plain", headers={"Cache-Control": "no-store"})

    async def track_paths(self, request):
        """{paths}: files a remote holder's deploy copied to a physical machine, deleted at the
        lease's end with the rest (PhysicalVM.track)."""
        g = self.instance(request)
        self.need_holder(request, self.d.leases.by_ref(g.ref), g.ref)
        if not g.physical:
            raise web.HTTPNotFound(text=f"{g.ref} isn't a physical machine")
        paths = [str(p) for p in (await request.json()).get("paths", [])][:50]
        from ...providers.physical import PhysicalVM
        await self.loop_run().run_in_executor(None, lambda: PhysicalVM(g, self.d.layout).track(*paths))
        return web.json_response({"tracked": paths})

    async def screenshot(self, request):
        g = self.instance(request)
        view = view_of(request)
        # Nothing to show is a 404 (asked every few seconds by the UI's previews), not a refusal.
        if not self.d._running(g):
            raise web.HTTPNotFound(text=f"{g.ref} is not running")
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "s.img"

            def grab():
                # From outside (QMP), else inside the guest's session: QEMU can't dump a
                # virgl scanout ("no surface"), as for wjtest shot. Part of it, or smaller:
                # QEMU's PPM, quick to read (the guest's own is a PNG).
                from ...providers.qemu import VM
                if not VM(g, self.d.layout).screenshot(out, "ppm" if view else "png"):
                    return None, None
                if not view:
                    return out.read_bytes(), None
                return shaped(out.read_bytes(), view)
            data, info = await self.loop_run().run_in_executor(None, grab)
            if not data:
                raise web.HTTPNotFound(text=f"no screenshot of {g.ref}")
        self.d.agent_frame(g.ref, data)
        return web.Response(body=data, content_type="image/png", headers=view_headers(info))

    async def instance_input(self, request):
        """Clicks, text and keys for a VM's screen: {do: [{click: [x, y], button?, double?} |
        {move: [x, y]} | {drag: [x, y, x2, y2]} | {scroll: [x, y, up or down, times]} |
        {type: text} | {key: "ctrl+c"} | {wait: seconds}]}."""
        from ...cli import screencmds
        g = self.instance(request)
        lease = self.d.leases.by_ref(g.ref)
        if not may_input(caller(request), lease):
            raise web.HTTPForbidden(text=f"{g.ref} is {lease.user if lease else 'another user'}'s: only they type into it")
        steps = screencmds.parse((await request.json()).get("do"))
        if not self.d._running(g):
            raise Refused(f"{g.ref} is not running")
        if not g.vnc.exists():
            raise Refused(f"{g.ref} has no screen to type into here (it runs in a window)")
        kind, where, password = util.endpoint(g.vnc)
        if lease:
            self.d.leases.touch(lease)
        r = await pools.long(screencmds.play, kind, where, password, steps, "macos" if g.macos else "windows" if g.windows else "linux")
        self.d.agent_action(g.ref, steps)
        return web.json_response(r)

    async def clipboard(self, request, on):
        """GET .../clipboard: {ok, why}, whether its desktop's clipboard can be used now. POST
        .../clipboard/get: {text}; .../clipboard/set {text}. Text only, and not logged."""
        from ...screen import clipboard
        do = request.match_info.get("do")
        if not do:
            return web.json_response(await pools.long(clipboard.state, on))
        try:
            if do == "get":
                return web.json_response({"text": await pools.long(clipboard.get, on)}, headers={"Cache-Control": "no-store"})
            text = (await request.json()).get("text")
            if not isinstance(text, str) or not text:
                raise web.HTTPBadRequest(text="text: what to put on the clipboard")
            size = len(text.encode("utf-8", "replace"))
            if size > clipboard.LIMIT:
                raise Refused(f"{size // 1024} KiB of text: at most {clipboard.LIMIT // 1024} KiB")
            await pools.long(clipboard.put, on, text)
        except clipboard.ClipboardError as e:
            raise Refused(str(e)) from None
        return web.json_response({"ok": True})

    async def instance_clipboard(self, request):
        """A VM's or physical machine's clipboard: for whoever may type into its screen."""
        from ...providers.physical import PhysicalVM
        from ...providers.qemu import VM
        from ...screen import clipboard
        g = self.instance(request)
        lease = self.d.leases.by_ref(g.ref)
        if not may_input(caller(request), lease):
            raise web.HTTPForbidden(text=f"{g.ref} is {lease.user if lease else 'another user'}'s: only they use its clipboard")
        if not self.d._running(g):
            raise Refused(f"{g.ref} is not running")
        if lease and request.method == "POST":
            self.d.leases.touch(lease)
        return await self.clipboard(request, clipboard.machine((PhysicalVM if g.physical else VM)(g, self.d.layout)))

    async def container_clipboard(self, request):
        """The same for a container's desktop."""
        from ...screen import clipboard
        self.need_admin(request)
        self.containers_from(request)
        x = await self.container_for(request, request.match_info["name"])
        if not x.get("running"):
            raise Refused(f"{x['name']} is not running")
        engine = await self.loop_run().run_in_executor(None, util.engine)
        return await self.clipboard(request, clipboard.container(engine, x["name"]))

    def wait_times(self, request) -> tuple[float, float]:
        try:
            still, secs = float(request.query.get("still") or 0), float(request.query.get("for") or 10)
        except ValueError:
            raise web.HTTPBadRequest(text="still and for: seconds") from None
        return min(max(0.0, still), 10), min(max(0.5, secs), 40)

    async def instance_screen_wait(self, request):
        """?still=2&for=30: until nothing has moved on its screen for 2 s (0: until something
        does), at most 30 s: {"ok"}."""
        from ...cli import screencmds
        g = self.instance(request)
        if not self.d._running(g) or not g.vnc.exists():
            raise Refused(f"{g.ref} has no screen to watch here (it isn't running, or runs in a window)")
        lease = self.d.leases.by_ref(g.ref)
        if lease and may_input(caller(request), lease):
            self.d.leases.touch(lease)
        return web.json_response(await pools.long(screencmds.wait_for, *util.endpoint(g.vnc), *self.wait_times(request)))

    async def container_screen_wait(self, request):
        from ...cli import screencmds
        _, port, pw = await self.container_screen(request)
        return web.json_response(await pools.long(screencmds.wait_for, "tcp", ("127.0.0.1", port), pw, *self.wait_times(request)))

    async def container_screen(self, request) -> tuple[str, int, str | None]:
        self.containers_from(request)
        x = await self.container_for(request, request.match_info["name"])
        if not x.get("vnc_port") or not x.get("running"):
            if x.get("headless"):
                raise Refused(f"{x.get('name')}'s desktop has no screen to show: GNOME on Wayland runs without one in a "
                              "container. Use another desktop's container, or a VM")
            raise Refused(f"{x.get('name')} has no screen (start it with its desktop: wjtest term --desktop, or the "
                          "Docker page's Start)")
        return x["name"], x["vnc_port"], x.get("vnc_password")

    async def container_input(self, request):
        """The same for a container's screen."""
        from ...cli import screencmds
        self.need_admin(request)
        steps = screencmds.parse((await request.json()).get("do"))
        _, port, pw = await self.container_screen(request)
        r = await pools.long(screencmds.play, "tcp", ("127.0.0.1", port), pw, steps, "linux")
        self.d.agent_action(f"container:{request.match_info['name']}", steps)
        return web.json_response(r)

    async def container_screenshot(self, request):
        from ...cli import screencmds
        view = view_of(request)
        _, port, pw = await self.container_screen(request)

        def grab():
            from ...screen.rfbclient import RFBError
            with screencmds._open("tcp", ("127.0.0.1", port), pw) as v:
                try:
                    img = v.screenshot(timeout=15)
                except (OSError, RFBError) as e:
                    raise Refused(f"its screen gave no picture: {e}") from None
            pic, info = screencmds.shape(img, view)
            return pic.png(), info
        data, info = await self.loop_run().run_in_executor(None, grab)
        self.d.agent_frame(f"container:{request.match_info['name']}", data)
        return web.Response(body=data, content_type="image/png", headers=view_headers(info))

    async def vnc(self, request):
        g = self.instance(request)
        if not g.vnc.exists():
            raise web.HTTPNotFound(text=f"{g.ref} has no VNC (it runs in a window here)")
        lease = self.d.leases.by_ref(g.ref)
        # Everyone may watch; input only from the holder or whoever they pair with.
        view_only = not may_input(caller(request), lease)
        ws = web.WebSocketResponse(protocols=("binary",), max_msg_size=0)
        await ws.prepare(request)
        await relay_vnc(request, ws, g.vnc, lease, self.d, view_only)
        return ws

    # -- the node's own screen (hostscreen.py) --
    def screen_lease(self) -> Lease | None:
        return next((x for x in self.d.leases.current() if x.target == hostscreen.TARGET and x.state == ACTIVE), None)

    async def host_screen_info(self, request):
        c = caller(request)
        host, port, policy = hostscreen.settings(server.node_config())
        lease = self.screen_lease()
        mine = next((x for x in self.d.leases.current() if x.target == hostscreen.TARGET and x.user == c.user), None)
        manage = not c.remote or c.admin
        out = {"policy": policy, "access": hostscreen.access(c, lease, policy),
               "may_lease": hostscreen.may_lease(c, policy) and c.remote, "manage": manage,
               "holder": lease.user if lease else None, "pair": lease.info.get("pair") if lease else None,
               "lease": mine.to_dict(time.time()) if mine else None,
               "position": self.d.leases.position(mine) if mine else None,
               "queued": sum(1 for x in self.d.leases.queued() if x.target == hostscreen.TARGET)}
        if manage:
            out.update(vnc=f"{host}:{port}", server=await hostscreen.probe(host, port),
                       password=hostscreen.get_password(self.d.layout) is not None)
            if out["server"]:
                # Whether a picture comes: the login wjtestd does, and the first answer after it.
                # At most once a minute (check_login): the page asks every 3 s.
                out["problem"] = await hostscreen.check_login(host, port, hostscreen.get_password(self.d.layout))
        return web.json_response(out)

    async def host_screen_lease(self, request):
        c = caller(request)
        policy = hostscreen.settings(server.node_config())[2]
        if not hostscreen.may_lease(c, policy):
            raise web.HTTPForbidden(text=f"{c.user} may not take control of {self.d.node_name}'s screen "
                                         f"(host_screen = \"{policy}\" in its [node] settings)")
        lease, ev = self.d.leases.request(hostscreen.TARGET, c.user, instance=hostscreen.INSTANCE, mem_mb=0,
                                     idle_s=self.d.leases_idle_s, max_s=self.d.leases_max_s, count_limit=False,
                                     info={"remote": c.remote})
        self.d._lease_events(ev)
        return web.json_response(dict(lease.to_dict(time.time()), position=self.d.leases.position(lease)))

    async def host_screen_policy(self, request):
        """Who on other computers may see and control this one's screen: [node] host_screen
        (admins | users | off). This machine's own user only: it's this machine's setting."""
        self.need_local(request)
        policy = str((await request.json()).get("policy", ""))
        if policy not in hostscreen.POLICIES:
            raise web.HTTPBadRequest(text=f"policy '{policy}' ({', '.join(hostscreen.POLICIES)})")
        config.set_node_setting("host_screen", policy)
        self.d.screens.close_all()                    # open views reconnect with their new rights
        return web.json_response({"policy": policy})

    async def host_screen_password(self, request):
        c = caller(request)
        if c.remote and not c.admin:
            raise web.HTTPForbidden(text="only a computer with control sets the screen's password")
        body = await request.json()
        hostscreen.set_password(self.d.layout, str(body.get("password") or "") or None)
        self.d.screens.close_all()
        return web.json_response({"password": hostscreen.get_password(self.d.layout) is not None})

    async def host_screen_vnc(self, request):
        c = caller(request)
        host, port, policy = hostscreen.settings(server.node_config())
        lease = self.screen_lease()
        acc = hostscreen.access(c, lease, policy)
        if acc is None:
            raise web.HTTPForbidden(text=f"{c.user} may not see {self.d.node_name}'s screen")
        ws = web.WebSocketResponse(protocols=("binary",), max_msg_size=0)
        await ws.prepare(request)
        self.d.screens.open.add(ws)
        try:
            await hostscreen.relay(request, ws, host, port, hostscreen.get_password(self.d.layout),
                                   view_only=acc != "input", lease=lease if acc == "input" else None, d=self.d, pump=pump)
        finally:
            self.d.screens.open.discard(ws)
        return ws

    # -- installs by hand --
    def install_state(self, g: guests.Guest) -> dict:
        """A machine being installed by hand: its install VM (running, its screen), the
        bootstrap lines, and what the bootstrap reported."""
        stage = self.d.layout.state / f"install-{g.name}"
        lines = dict(guesttools.LINES)
        # Its build, still getting ready (downloading the ISO, the disk) before the VM starts.
        job = next((j for j in self.d.store.active_jobs() if j["state"] in ("queued", "running") and g.name in j.get("refs", [])
                    and j.get("argv", [])[:2] in (["vm", "create"], ["vm", "update"], ["vm", "bootstrap"])), None)
        try:
            info = json.loads((stage / "install.json").read_text())
            if job and info.get("started", 0) < job.get("started", 0) - 5:
                raise ValueError("an earlier install's")
        except (OSError, ValueError):
            return {"installing": False, "preparing": bool(job), "job": job["id"] if job else None,
                    "windows": g.windows, "macos": g.macos, "lines": lines, "report": None}
        if info.get("kind") == "ipsw":
            # A Mac set up by hand (providers/vz.py): Setup Assistant on its screen, then its
            # line in Terminal; wjtest carries on by itself once that has let it in.
            lines = {"macos": info.get("line", "")}
        running = util.pid_alive(stage / "pid")
        report = None
        with contextlib.suppress(OSError, ValueError):
            report = json.loads((stage / "report.json").read_text())
        blank = False
        with contextlib.suppress(Exception):
            from ...providers import qemu
            blank = qemu.disk_is_blank(Path(info["image"]) / "base.qcow2")
        return {"installing": running, "job": job["id"] if job else None, "started": info.get("started"), "source": info.get("source"),
                "has_iso": bool(info.get("iso")), "blank": blank, "finishing": (stage / "finish.json").exists(),
                "kind": info.get("kind"), "vnc": running and (stage / "vnc.sock").exists(), "report": report,
                "windows": g.windows, "macos": g.macos, "account": [info.get("user"), info.get("password")]
                if info.get("kind") == "ipsw" else None, "lines": lines}

    async def install_info(self, request):
        g = self.d._guest(request.match_info["guest"])
        return web.json_response(await self.loop_run().run_in_executor(None, self.install_state, g))

    async def install_vnc(self, request):
        """The install VM's screen (the node's own users: it's an install, not a lease)."""
        g = self.d._guest(request.match_info["guest"])
        c = caller(request)
        sock = self.d.layout.state / f"install-{g.name}" / "vnc.sock"
        if not sock.exists():
            raise Refused(f"{g.name} isn't being installed")
        ws = web.WebSocketResponse(protocols=("binary",), max_msg_size=0)
        await ws.prepare(request)
        await relay_vnc(request, ws, sock, None, self.d, not c.admin)
        return ws

    async def install_finish(self, request):
        """"Finish as it is": {keep_iso}. The install VM is asked to power off (its power button);
        its build then takes the disk as a plain machine (the ISO attached when kept). One that
        doesn't power off: Stop install ends it the hard way, finishing the same."""
        self.need_admin(request)
        g = self.d._guest(request.match_info["guest"])
        stage = self.d.layout.state / f"install-{g.name}"
        if g.macos:
            raise Refused("a Mac set up by hand finishes by itself, once its line in Terminal has let wjtest in")
        sock = stage / "qmp.sock"
        if not sock.exists():
            raise Refused(f"{g.name} isn't being installed")
        body = await request.json() if request.can_read_body else {}
        (stage / "finish.json").write_text(json.dumps({"keep_iso": bool(body.get("keep_iso")), "at": time.time()}) + "\n")
        from ...providers import qemu, qmp
        # A blank disk (still the live CD): nothing on it to harm, and live CDs often ignore the
        # power button: stopped at once. An installed one: asked to shut down, as a person would.
        blank = False
        with contextlib.suppress(OSError, ValueError):
            blank = qemu.disk_is_blank(Path(json.loads((stage / "install.json").read_text())["image"]) / "base.qcow2")
        with contextlib.suppress(OSError, RuntimeError):
            await self.loop_run().run_in_executor(None, lambda: qmp.command(str(sock), "quit" if blank else "system_powerdown"))
        return web.json_response({"finishing": g.name, "stopped": blank})

    async def install_stop(self, request):
        """Stops the install VM: its build ends, failing, its disk set aside."""
        self.need_admin(request)
        g = self.d._guest(request.match_info["guest"])
        vz_sock = self.d.layout.state / f"install-{g.name}" / "control.sock"
        if vz_sock.exists():
            from ...providers import vz  # a Mac set up by hand: wjtest-vz's control
            with contextlib.suppress(OSError):
                await self.loop_run().run_in_executor(None, lambda: vz.control(vz_sock, "kill", timeout=10))
            return web.json_response({"stopped": g.name})
        sock = self.d.layout.state / f"install-{g.name}" / "qmp.sock"
        if not sock.exists():
            raise Refused(f"{g.name} isn't being installed")
        from ...providers import qmp
        await self.loop_run().run_in_executor(None, lambda: qmp.command(str(sock), "quit"))
        return web.json_response({"stopped": g.name})


def add(r: web.RouteTableDef, d: Daemon, h: Helpers) -> None:
    """Its routes on r, for daemon d (h: make_app's checks, and helpers sections share)."""
    Routes(d, h).register(r)
