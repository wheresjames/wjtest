"""The device page's routes (Running › an Android device on this computer, ui/app/device.js):
its rotation; its apps (listed, installed from an upload, launched, stopped, cleared,
uninstalled; their permissions); what's on its screen (elements); its apps' crashes; the
emulator's controls (location, battery, network, display, an app's language, links, calls and
texts, fingerprint, snapshots); a recording of its screen; its logs (Android's, logcat, and the
emulator's own, live over WebSockets); a shell on it (adb shell, for the browser's
terminal); and its details and files (mobile/devicefiles.py), the files its holder's. Everyone Physical is shared with sees; the device's holder, or someone with control
of this computer, acts on it. Its list, start and stop, screen and picture are
container_layers.py's."""

from __future__ import annotations

import asyncio
import contextlib
import json
import re
import time

from aiohttp import web

from ... import ui
from .. import devicelease
from ..server import API, Daemon, Helpers, Refused, caller, header_name, number, zip_response
from .container_layers import Routes as Layers

PACKAGE_RE = re.compile(r"[A-Za-z][\w]*(\.[A-Za-z_][\w]*)+")
ACTIONS = ("launch", "stop", "clear", "uninstall")
LOG_FIRST = 500                           # logcat's lines already there when the tab opens


class Routes:
    """This section's routes (handlers as methods), for daemon d; h: make_app's checks."""

    def __init__(self, d: Daemon, h: Helpers) -> None:
        self.d, self.h = d, h
        self.loop_run = self.h.loop_run
        self.copying: dict[str, dict] = {}      # uploads being put on a device: {user, done, size} (files_copying)

    def register(self, r: web.RouteTableDef) -> None:
        r.get(API + "/phones")(self.phones)
        r.post(API + "/phones")(self.add_phone)
        r.post(API + "/phones/connect")(self.connect_phone)
        r.patch(API + "/phones/{name}")(self.set_phone)
        r.delete(API + "/phones/{name}")(self.remove_phone)
        r.post(API + "/host-devices/{serial}/rotate")(self.rotate)
        r.get(API + "/host-devices/{serial}/apps")(self.apps)
        r.post(API + "/host-devices/{serial}/apps")(self.install)
        r.get(API + "/host-devices/{serial}/apps/{package}/permissions")(self.get_permissions)
        r.post(API + "/host-devices/{serial}/apps/{package}/permissions")(self.set_permission)
        r.post(API + "/host-devices/{serial}/apps/{package}/{action}")(self.app_action)
        r.get(API + "/host-devices/{serial}/elements")(self.elements)
        r.post(API + "/host-devices/{serial}/input")(self.input)
        r.get(API + "/host-devices/{serial}/screen-wait")(self.screen_wait)
        r.get(API + "/host-devices/{serial}/windows")(self.windows)
        r.post(API + "/host-devices/{serial}/shell")(self.shell)
        r.get(API + "/host-devices/{serial}/crashes")(self.crashes)
        r.get(API + "/host-devices/{serial}/emulator")(self.emulator_state)
        r.post(API + "/host-devices/{serial}/emulator")(self.emulator)
        r.post(API + "/host-devices/{serial}/record")(self.record)
        r.get(API + "/host-devices/{serial}/logcat")(self.logcat)
        r.get(API + "/host-devices/{serial}/emulator-log")(self.emulator_log)
        r.get(API + "/host-devices/{serial}/terminal")(self.terminal)
        r.get(API + "/host-devices/{serial}/details")(self.details)
        r.get(API + "/host-devices/{serial}/files/ls")(self.files_ls)
        r.get(API + "/host-devices/{serial}/files/cat")(self.files_cat)
        r.get(API + "/host-devices/{serial}/files/zip")(self.files_zip)
        r.post(API + "/host-devices/{serial}/files/{change:upload|mkdir|rename|move|delete}")(self.files_change)
        r.get(API + "/host-devices/{serial}/files/copying")(self.files_copying)

    def _device(self, request, act: bool):
        """(caller, its record, android.Device) of the device the path names; act: refused
        (403) unless the caller holds it or has control here."""
        from ...mobile import android
        c = caller(request)
        self.d.engine_gate("devices", c.remote)
        serial = request.match_info["serial"]
        rec = android.host_device(serial, self.d.layout)
        if rec is None:
            raise web.HTTPNotFound(text=f"no device {serial} runs on this computer")
        if act and not Layers._holds(c, rec) and not c.admin:
            raise web.HTTPForbidden(text=f"{serial} is {rec['holder'] or 'another user'}'s: its holder, or someone with control "
                                         f"of {self.d.node_name}, acts on it")
        if act and (lease := devicelease.find(self.d, rec["serial"])) is not None:
            self.d.leases.touch(lease)              # in use: its idle time from now
        try:
            return c, rec, android.Device(android.LocalHost.current(self.d.layout, serial))
        except ui.Fatal as e:
            raise Refused(str(e)) from None

    # ---- phones joined to this computer (mobile/phones.py; Physical's cards, Add device) ----------

    @staticmethod
    def _manages(c) -> bool:
        """Who joins, changes and removes phones here: this computer's own user, and computers
        with control of it."""
        return c.admin or (not c.remote and not c.device)

    async def phones(self, request):
        """The phones joined here, each with how it is now ({..., ref, health, holder}), and what
        wjtest's adb sees plugged in that isn't joined (seen; Add device lists them); manage:
        whether the caller may add, change and remove them; tools: "" when this computer has
        adb, else why not."""
        from ...mobile import phones
        c = caller(request)
        self.d.engine_gate("devices", c.remote)

        def look():
            joined = phones.joined(self.d.layout)
            try:
                seen, tools = phones.seen(self.d.layout), ""
            except ui.Fatal as e:
                seen, tools = None, str(e)
            out = []
            for p in joined:
                h = phones.health(p, self.d.layout, seen) if seen is not None else {"state": "no-tools", "why": tools}
                p = phones.refresh(p, h, self.d.layout)
                hold = phones.holder(p["serial"], self.d.layout) or {}
                out.append({**p, "ref": f"host/{p['name']}", "device": phones.device_spec(p), "health": h,
                            "holder": hold.get("holder", ""), "held": hold.get("label") or hold.get("holder", ""),
                            "held_since": hold.get("since")})
            return {"phones": out, "seen": [x for x in (seen or []) if not x["joined"]], "tools": tools}
        got = await self.loop_run().run_in_executor(None, look)
        return web.json_response({**got, "manage": self._manages(c)})

    async def connect_phone(self, request):
        """{address: HOST:PORT, pair?: HOST:PORT, code?}: wjtest's adb here paired with a phone's
        wireless debugging first (pair and its six-digit code), then connected to it at address,
        so it's seen (GET /phones) and can be added (no address: paired only). 409 with adb's
        reason when it can't."""
        from ...mobile import phones
        c = caller(request)
        self.d.engine_gate("devices", c.remote)
        if not self._manages(c):
            raise web.HTTPForbidden(text=f"phones are joined to {self.d.node_name} by its own user, or someone with control of it")
        body = await request.json()
        address = str(body.get("address") or "").strip()
        pair_at, code = str(body.get("pair") or "").strip(), str(body.get("code") or "").strip()
        for a in [x for x in (address, pair_at) if x] or [address]:
            if not phones.on_network(a):
                raise web.HTTPBadRequest(text=f"{a or '(nothing)'}: an address is HOST:PORT (192.168.1.20:5555)")
        if pair_at and not re.fullmatch(r"\d{6}", code):
            raise web.HTTPBadRequest(text="the pairing code is six digits")
        try:
            if pair_at and (why := await self._run(phones.pair, pair_at, code, self.d.layout)):
                raise Refused(f"{pair_at}: not paired ({why})")
            if not address:
                return web.json_response({"paired": pair_at})
            why = await self._run(phones.connect, address, self.d.layout)
        except ui.Fatal as e:
            raise Refused(str(e)) from None
        if why:
            raise Refused(f"{address}: adb can't connect to it ({why})")
        return web.json_response({"address": address})

    async def add_phone(self, request):
        """A phone plugged in here joined: {serial, name, awake?, tidy?}; this computer's own user
        or someone with control of it. 409 with why when it can't be."""
        from ...mobile import phones
        c = caller(request)
        self.d.engine_gate("devices", c.remote)
        if not self._manages(c):
            raise web.HTTPForbidden(text=f"phones are joined to {self.d.node_name} by its own user, or someone with control of it")
        body = await request.json()
        try:
            rec = await self.loop_run().run_in_executor(None, lambda: phones.add(
                str(body.get("serial") or ""), str(body.get("name") or ""), c.user, self.d.layout,
                awake=bool(body.get("awake", True)), tidy=bool(body.get("tidy", True))))
        except ValueError as e:
            raise Refused(str(e)) from None
        except ui.Fatal as e:
            raise Refused(str(e)) from None
        self.d._emit("container", {"event": "hostenv", "device": rec["serial"]})
        return web.json_response(rec)

    async def set_phone(self, request):
        """A joined phone's settings: {name?, awake?, tidy?}."""
        from ...mobile import phones
        c = caller(request)
        self.d.engine_gate("devices", c.remote)
        if not self._manages(c):
            raise web.HTTPForbidden(text=f"phones on {self.d.node_name} are changed by its own user, or someone with control of it")
        body = await request.json()
        settings = {k: (str(v) if k == "name" else bool(v)) for k, v in (body or {}).items() if k in ("name", "awake", "tidy")}
        try:
            rec = await self.loop_run().run_in_executor(None, lambda: phones.update(request.match_info["name"], self.d.layout, **settings))
        except ValueError as e:
            raise Refused(str(e)) from None
        self.d._emit("container", {"event": "hostenv", "device": rec["serial"]})
        return web.json_response(rec)

    async def remove_phone(self, request):
        """A phone forgotten here (the phone itself left as it is); not while a run holds it."""
        from ...mobile import phones
        c = caller(request)
        self.d.engine_gate("devices", c.remote)
        if not self._manages(c):
            raise web.HTTPForbidden(text=f"phones on {self.d.node_name} are removed by its own user, or someone with control of it")
        try:
            rec = await self.loop_run().run_in_executor(None, phones.remove, request.match_info["name"], self.d.layout)
        except ValueError as e:
            raise Refused(str(e)) from None
        self.d._emit("container", {"event": "hostenv", "device": rec["serial"]})
        return web.json_response({"removed": rec["name"]})

    async def _run(self, fn, *args):
        try:
            return await self.loop_run().run_in_executor(None, fn, *args)
        except ui.Fatal as e:
            raise Refused(str(e)) from None

    async def rotate(self, request):
        """The screen turned a quarter, clockwise: {rotation, shown} (android.Device.rotate)."""
        _, _, dev = self._device(request, act=True)
        return web.json_response(await self._run(dev.rotate))

    async def apps(self, request):
        """The apps installed on it (not the system's): [{package, uid, version, running}]."""
        _, _, dev = self._device(request, act=False)
        return web.json_response(await self._run(dev.apps))

    async def install(self, request):
        """An APK installed on it, replacing the same app: {upload} (an id of POST /uploads, the
        caller's). {package, out}."""
        c, _, dev = self._device(request, act=True)
        body = await request.json()
        try:
            f = self.d.upload_file(str(body.get("upload") or ""), c.user)
        except (OSError, ValueError, KeyError) as e:
            raise web.HTTPNotFound(text=f"no such upload: {e}") from None
        if f.suffix.lower() != ".apk":
            raise web.HTTPBadRequest(text=f"{f.name}: an .apk file")

        def go():
            remote = dev.push(f)
            if not remote:
                raise ui.Fatal(f"{f.name} couldn't be copied for {dev.serial}")
            rc, out = dev.install(remote)
            if rc or "Success" not in out:
                raise ui.Fatal(f"{f.name}: {out.strip()[-300:] or f'adb install: exit status {rc}'}")
            return {"package": dev.apk_package(remote), "out": out.strip()[-300:]}
        return web.json_response(await self._run(go))

    async def app_action(self, request):
        """launch | stop | clear (its data) | uninstall an app: {package, action, out}."""
        _, _, dev = self._device(request, act=True)
        package, action = request.match_info["package"], request.match_info["action"]
        if not PACKAGE_RE.fullmatch(package) or action not in ACTIONS:
            raise web.HTTPBadRequest(text=f"{package} {action}: a package, and {', '.join(ACTIONS)}")
        out = await self._run(dev.app_action, package, action)
        return web.json_response({"package": package, "action": action, "out": out})

    def _package(self, request) -> str:
        package = request.match_info["package"]
        if not PACKAGE_RE.fullmatch(package):
            raise web.HTTPBadRequest(text=f"{package}: a package name")
        return package

    async def get_permissions(self, request):
        """An app's runtime permissions: [{name, granted}]."""
        _, _, dev = self._device(request, act=False)
        return web.json_response(await self._run(dev.permissions, self._package(request)))

    async def set_permission(self, request):
        """{name, granted}: one of an app's runtime permissions granted or revoked; the
        app's permissions after."""
        _, _, dev = self._device(request, act=True)
        package, body = self._package(request), await request.json()
        name = str(body.get("name") or "")
        if not re.fullmatch(r"[A-Za-z][\w]*(\.[\w]+)+", name):
            raise web.HTTPBadRequest(text=f"{name}: a permission (android.permission.CAMERA)")
        await self._run(dev.set_permission, package, name, bool(body.get("granted")))
        return web.json_response(await self._run(dev.permissions, package))

    async def elements(self, request):
        """What's on the screen now, as wjtest android elements gives it (?all=1: every node of
        the UI tree): {size: [width, height] of the tree's screen, elements}."""
        from ...mobile import android
        _, _, dev = self._device(request, act=False)
        everything = request.query.get("all") == "1"

        def go():
            xml = dev.dump()
            m = re.search(r"<node[^>]*?bounds=\"\[0,0\]\[(\d+),(\d+)\]\"", xml)
            size = [int(m.group(1)), int(m.group(2))] if m else list(dev.size() or (0, 0))
            return {"size": size, "elements": android.elements(xml, everything=everything, keyboard=dev.keyboard())}
        return web.json_response(await self._run(go))

    async def input(self, request):
        """Taps, swipes, text and keys, as a VM's screen takes clicks (wjtest click, type, key:
        {do: [...]}, screencmds.parse; android.Device.play says how each is done on a touch
        screen). {width, height}."""
        from ...mobile import android
        _, rec, dev = self._device(request, act=True)
        try:
            steps = android.parse_steps((await request.json()).get("do"))
        except ui.Fatal as e:
            raise web.HTTPBadRequest(text=str(e)) from None
        r = await self._run(dev.play, steps)
        self.d.agent_action(f"host/{rec['serial']}", steps)
        return web.json_response(r)

    async def screen_wait(self, request):
        """?still=2&for=30: until nothing has moved on its screen for 2 s (0: until something
        does), at most 30 s: {"ok"} (wjtest wait, as a VM's screen-wait)."""
        from ...cli import screencmds
        _, _, dev = self._device(request, act=False)
        try:
            still = min(max(0.0, float(request.query.get("still") or 0)), 10)
            secs = min(max(0.5, float(request.query.get("for") or 10)), 40)
        except ValueError:
            raise web.HTTPBadRequest(text="still and for: seconds") from None

        def grab():
            # Its PNG (a few hundred KB, where its raw pixels are 10 MB), compared by its rows as
            # zlib unpacks them, still filtered: the same pixels give the same rows.
            png = dev.screen_png(timeout=30)
            if not png:
                raise ui.Fatal(f"{dev.serial}: no picture of its screen")
            return png_rows(png)

        def watch():
            end = time.time() + secs
            last = grab()
            first, since = last, time.time()
            while time.time() < end:
                time.sleep(0.3)
                now = grab()
                if not still:
                    if screencmds.moved(first, now) > screencmds.STILL:
                        return {"ok": True}
                elif screencmds.moved(last, now) > screencmds.STILL:
                    last, since = now, time.time()
                elif time.time() - since >= still:
                    return {"ok": True}
            return {"ok": False}
        return web.json_response(await self._run(watch))

    async def windows(self, request):
        """Its activities, the one in front first (wjtest windows): [{title, app, active}]."""
        _, _, dev = self._device(request, act=False)
        return web.json_response(await self._run(dev.activities))

    async def shell(self, request):
        """{command}: one shell command on the device (adb shell, Android's shell user), for its
        holder (wjtest ssh <device> -- COMMAND): {exit, output}. Each one is logged."""
        c, rec, dev = self._device(request, act=True)
        command = str((await request.json()).get("command") or "")
        if not command.strip() or "\x00" in command or len(command) > 100_000:
            raise web.HTTPBadRequest(text="command: a shell command line")
        print(f"wjtestd: on {rec['serial']} for {c.user}{' from another computer' if c.remote else ''}: {command[:200]}", flush=True)

        def go():
            r = dev.shell(command, timeout=600)
            return {"exit": r.returncode, "output": (r.stdout or b"").decode(errors="replace")
                    + (r.stderr or b"").decode(errors="replace")}
        return web.json_response(await self._run(go))

    async def crashes(self, request):
        """The apps' crashes in the device's crash log, newest first (android.crash_reports),
        each with its app's exit reason."""
        _, _, dev = self._device(request, act=False)
        return web.json_response(await self._run(dev.crash_reports))

    async def details(self, request):
        """What it is and how it is (devicefiles.details): {sections: [{title, rows}], emulator}."""
        from ...mobile import devicefiles
        _, _, dev = self._device(request, act=False)
        return web.json_response(await self._run(devicefiles.details, dev))

    # Its files: its holder's, or someone's with control here (a phone's are a person's own).
    # ?path= the folder or file; ?app=<package>: that app's own folder as "/" (a debug build's).

    def _files(self, request):
        from ...mobile import devicefiles
        c, rec, dev = self._device(request, act=True)
        app = request.query.get("app", "")
        if app and not PACKAGE_RE.fullmatch(app):
            raise web.HTTPBadRequest(text=f"{app}: a package name")
        return c, rec, dev, app, devicefiles.norm(request.query.get("path", "/"))

    async def _read(self, fn, *args):
        from ...mobile import devicefiles
        try:
            return await self._run(fn, *args)
        except devicefiles.ReadError as e:
            raise web.HTTPNotFound(text=str(e)) from None

    async def files_ls(self, request):
        """A folder: {source, path, entries: [{name, kind, size, mtime, mode, link}]}."""
        from ...mobile import devicefiles
        _, rec, dev, app, path = self._files(request)
        entries = await self._read(devicefiles.ls, dev, path, app)
        return web.json_response({"source": app or rec["serial"], "path": path, "entries": entries})

    async def files_cat(self, request):
        """A file's first ?limit bytes (1 MiB; 64 MiB at most), X-File-Size its size;
        ?download=1 as an attachment."""
        from ...mobile import devicefiles
        _, _, dev, app, path = self._files(request)
        limit = max(1, min(number(request.query.get("limit") or 1024 ** 2, "limit"), devicefiles.CAT_LIMIT))
        data, size = await self._read(devicefiles.cat, dev, path, limit, app)
        headers = {"X-File-Size": str(size), "Cache-Control": "no-store"}
        if request.query.get("download"):
            headers["Content-Disposition"] = f'attachment; filename="{header_name(path.rsplit("/", 1)[-1] or "file")}"'
        return web.Response(body=data, content_type="application/octet-stream", headers=headers)

    async def files_zip(self, request):
        """A folder and everything in it that can be read, as a .zip, streamed; ?name= (again
        for each): only those of its items."""
        from ...mobile import devicefiles
        _, rec, dev, app, path = self._files(request)
        names = request.query.getall("name", [])
        try:
            [devicefiles._name_ok(n) for n in names]
        except ValueError as e:
            raise web.HTTPBadRequest(text=str(e)) from None
        have = await self._read(devicefiles.ls, dev, path, app)        # a folder that's there, before the download starts
        if missing := sorted(set(names) - {e["name"] for e in have}):
            raise web.HTTPNotFound(text=f"not in {path}: {', '.join(missing)}")
        top = path.rstrip("/").rsplit("/", 1)[-1] or (app or rec.get("name") or rec["serial"])
        return await zip_response(request, lambda: devicefiles.tar_out(dev, path, app, names), top, strip_first=False,
                                  errors=self.d.errors)

    async def files_copying(self, request):
        """How much of an upload (?upload=, the caller's) is on the device while files/upload
        puts it there: {done, size} in bytes; 404 when it isn't being put there."""
        c, _, _ = self._device(request, act=True)
        uid = request.query.get("upload") or ""
        got = self.copying.get(uid)
        if not got or got["user"] != c.user:
            raise web.HTTPNotFound(text=f"{uid}: not being put on a device")
        return web.json_response({"done": got["done"], "size": got["size"]})

    async def files_change(self, request):
        """Its holder's change to its files, as the user that reads them (devicefiles):
        upload {path: the folder, upload: an id of POST /uploads (the caller's), replace?},
        mkdir {path}, rename {path, to: the new name}, move {path, to: the folder it goes into},
        delete {path}; ?app= as for reading.
        {path}: where it is now. Each one is logged."""
        from ...mobile import devicefiles
        c, rec, dev = self._device(request, act=True)
        change = request.match_info["change"]
        body = await request.json()
        app = str(body.get("app") or request.query.get("app") or "")
        if app and not PACKAGE_RE.fullmatch(app):
            raise web.HTTPBadRequest(text=f"{app}: a package name")
        path = devicefiles.norm(str(body.get("path") or ""))
        if change == "upload":
            try:
                f = self.d.upload_file(str(body.get("upload") or ""), c.user)
            except (OSError, ValueError, KeyError) as e:
                raise web.HTTPNotFound(text=f"no such upload: {e}") from None
            uid = str(body.get("upload"))
            st = self.copying[uid] = {"user": c.user, "done": 0, "size": f.stat().st_size}
            fn, what = devicefiles.put, f"put {f.name} into {path}"
            args = (dev, path, f, f.name, app, bool(body.get("replace")), lambda n: st.update(done=n))
        elif change == "mkdir":
            fn, args, what = devicefiles.mkdir, (dev, path, app), f"mkdir {path}"
        elif change == "move":
            into = devicefiles.norm(str(body.get("to") or ""))
            fn, args, what = devicefiles.move, (dev, path, into, app), f"move {path} into {into}"
        elif change == "rename":
            to = str(body.get("to") or "")
            fn, args, what = devicefiles.rename, (dev, path, to, app), f"rename {path} to {to}"
        else:
            fn, args, what = devicefiles.remove, (dev, path, app), f"delete {path}"
        print(f"wjtestd: on {rec['serial']} for {c.user}{' from another computer' if c.remote else ''}: "
              f"files {what}{f' (as {app})' if app else ''}", flush=True)
        try:
            out = await self._run(fn, *args)
        except ValueError as e:
            raise web.HTTPBadRequest(text=str(e)) from None
        except devicefiles.ChangeError as e:
            raise Refused(str(e)) from None
        finally:
            if change == "upload":
                self.copying.pop(str(body.get("upload")), None)
        if change == "upload":
            await self._run(self.d.upload_done, str(body.get("upload")))     # on the device now: its spool goes
        return web.json_response({"path": out})

    async def emulator_state(self, request):
        """The Emulator tab's state (android.Device.emulator_state), and whether the device is
        a kept one (its snapshots can be saved)."""
        _, rec, dev = self._device(request, act=False)
        st = await self._run(dev.emulator_state)
        return web.json_response({**st, "kept": rec.get("kept") or ""})

    async def emulator(self, request):
        """{action, value}: one of the Emulator tab's controls (android.EMULATOR_ACTIONS).
        Snapshots are saved and deleted only on a kept device (another runs read-only). {out}."""
        from ...mobile import android
        _, rec, dev = self._device(request, act=True)
        body = await request.json()
        action, value = str(body.get("action") or ""), str(body.get("value") or "")
        if action not in android.EMULATOR_ACTIONS:
            raise web.HTTPBadRequest(text=f"{action}: one of {', '.join(android.EMULATOR_ACTIONS)}")
        if action in ("snapshot_save", "snapshot_delete") and not rec.get("kept"):
            raise Refused(f"{rec['serial']} isn't a kept device: it runs from its environment's snapshot, read-only, "
                          "so it saves none (Keep a device… on Physical makes one that does)")
        return web.json_response({"out": await self._run(dev.emulator, action, value)})

    async def record(self, request):
        """{seconds}: the screen recorded that long (at most android.RECORD_MAX), as an MP4."""
        from ...mobile import android
        _, _, dev = self._device(request, act=True)
        body = await request.json()
        try:
            seconds = int(body.get("seconds") or 10)
        except (TypeError, ValueError):
            raise web.HTTPBadRequest(text="seconds: a number") from None
        if not 1 <= seconds <= android.RECORD_MAX:
            raise web.HTTPBadRequest(text=f"seconds: 1 to {android.RECORD_MAX}")
        data = await self._run(dev.record, seconds)
        return web.Response(body=data, content_type="video/mp4",
                            headers={"Content-Disposition": f'attachment; filename="{dev.serial}.mp4"'})

    async def logcat(self, request):
        """Its log, live (WebSocket): the last lines, then each as it comes, in batches
        ({"lines": [...]}, logcat's threadtime format; {"ended": true} when it ends). ?uid=N:
        one app's only (its uid, which stays when it restarts)."""
        from ... import hostenvs
        _, _, dev = self._device(request, act=False)
        uid = request.query.get("uid", "")
        if uid and not uid.isdigit():
            raise web.HTTPBadRequest(text="uid: a number")
        argv = ["adb", "-s", dev.serial, "logcat", "-v", "threadtime", "-T", str(LOG_FIRST), *([f"--uid={uid}"] if uid else [])]
        ws = web.WebSocketResponse(heartbeat=30, max_msg_size=1 << 12)
        await ws.prepare(request)
        proc = await asyncio.create_subprocess_exec(*hostenvs.command(dev.host.he, argv), env=dev.host.environ(),
                                                    stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
                                                    stderr=asyncio.subprocess.STDOUT, start_new_session=True)

        async def lines():
            while True:
                try:
                    line = await asyncio.wait_for(proc.stdout.readline(), 0.25)
                except TimeoutError:
                    yield []
                    continue
                if not line:
                    return
                yield [line.decode(errors="replace").rstrip("\r\n")]
        try:
            await _stream(ws, lines())
        finally:
            with contextlib.suppress(ProcessLookupError):
                proc.terminate()
            with contextlib.suppress(Exception):
                await asyncio.wait_for(proc.wait(), 5)
        return ws

    async def emulator_log(self, request):
        """The emulator's own output (its program on this computer, not Android's log), live, as
        logcat gives Android's: the last lines, then each as it's written, until the device
        stops."""
        _, _, dev = self._device(request, act=False)
        path = dev.host.dir / f"{dev.serial}.log"
        ws = web.WebSocketResponse(heartbeat=30, max_msg_size=1 << 12)
        await ws.prepare(request)
        await _stream(ws, _follow(path, lambda: any(x["serial"] == dev.serial for x in _devices(self.d.layout))))
        return ws

    async def terminal(self, request):
        """A shell on the device (adb shell, as Android's shell user) for the browser (xterm.js,
        as a VM's terminal), for its holder or someone with control here. Each one is logged."""
        from ... import hostenvs
        from ..server import run_pty
        c, _, dev = self._device(request, act=True)
        print(f"wjtestd: a shell on {dev.serial} for {c.user}{' from another computer' if c.remote else ''}", flush=True)
        ws = web.WebSocketResponse(heartbeat=30)
        await ws.prepare(request)
        await run_pty(ws, hostenvs.command(dev.host.he, ["adb", "-s", dev.serial, "shell"]),
                      {**dev.host.environ(), "TERM": "xterm-256color"})
        return ws


def png_rows(png: bytes):
    """A PNG's rows as zlib unpacks them (each without its filter byte), for screencmds.moved:
    width, height, data, bpp. A row of the same pixels as before is the same bytes; one that
    changed differs where it changed (and, for the Up filter, in the row below)."""
    import struct
    import zlib
    from types import SimpleNamespace
    pos, idat, w = 8, [], 0
    h = depth = color = 0
    while pos + 8 <= len(png):
        n, kind = struct.unpack(">I4s", png[pos:pos + 8])
        body = png[pos + 8:pos + 8 + n]
        if kind == b"IHDR":
            w, h, depth, color = struct.unpack(">IIBB", body[:10])
        elif kind == b"IDAT":
            idat.append(body)
        elif kind == b"IEND":
            break
        pos += 12 + n
    bpp = {2: 3, 6: 4, 0: 1, 4: 2}.get(color, 4) * max(1, depth // 8)
    raw = zlib.decompress(b"".join(idat))
    stride = 1 + w * bpp
    if len(raw) < stride * h:
        raise ui.Fatal("the screen's picture is cut short")
    data = b"".join(raw[i * stride + 1:(i + 1) * stride] for i in range(h))
    return SimpleNamespace(width=w, height=h, data=data, bpp=bpp)


def _devices(layout):
    """The devices here: the emulators running, and the phones joined."""
    from ...mobile import android, phones
    return android.host_devices(layout) + [{"serial": p["serial"]} for p in phones.joined(layout)]


async def _follow(path, running, every: float = 0.5):
    """A file's lines, as a log is followed: its last LOG_FIRST, then those written after, in
    lists (an empty one each time nothing came), until running() says no more (checked when
    nothing comes) and what's left is read."""
    pos, rest = 0, b""
    first = True
    while True:
        try:
            with open(path, "rb") as f:
                f.seek(0, 2)
                if f.tell() < pos:               # started again: from its beginning
                    pos, rest = 0, b""
                f.seek(pos)
                data = f.read(4 << 20)
                pos = f.tell()
        except FileNotFoundError:
            data = b""
        got = (rest + data).split(b"\n")
        rest = got.pop()
        out = [x.decode(errors="replace").rstrip("\r") for x in got]
        if first:
            out, first = out[-LOG_FIRST:], False
        yield out
        if not data:
            if not running():
                if rest:
                    yield [rest.decode(errors="replace")]
                return
            await asyncio.sleep(every)


async def _stream(ws: web.WebSocketResponse, lines) -> None:
    """lines (an async iterator of lists of lines) to the WebSocket in batches, {"lines": [...]}
    (at most 200 a frame, every quarter second; an empty one first), then {"ended": true};
    until it ends or the viewer goes."""
    async def pump():
        batch: list[str] = []
        loop = asyncio.get_running_loop()
        last = loop.time()
        await ws.send_str(json.dumps({"lines": []}))     # it's open: nothing may come for a while
        async for got in lines:
            batch.extend(got)
            while len(batch) >= 200 or (batch and loop.time() - last >= 0.25):
                await ws.send_str(json.dumps({"lines": batch[:200]}))
                batch, last = batch[200:], loop.time()
        if batch:
            await ws.send_str(json.dumps({"lines": batch}))
        await ws.send_str(json.dumps({"ended": True}))

    async def guarded():
        with contextlib.suppress(ConnectionResetError, asyncio.CancelledError):
            await pump()               # the viewer gone while a batch went out: nothing to say

    task = asyncio.ensure_future(guarded())
    try:
        async for _ in ws:                    # nothing to read: it ends when the viewer goes
            pass
    finally:
        task.cancel()

def add(r: web.RouteTableDef, d: Daemon, h: Helpers) -> None:
    """Its routes on r, for daemon d (h: make_app's checks, and helpers sections share)."""
    Routes(d, h).register(r)
