"""Machines and layers for remote CLIs."""

from __future__ import annotations

import shlex

from aiohttp import web

from ...catalog import guests, machines
from ... import ui
from ..server import API, Daemon, Helpers, Refused, caller


class Routes:
    """This section's routes (handlers as methods), for daemon d; h: make_app's checks, and
    the helpers sections share."""

    def __init__(self, d: Daemon, h: Helpers) -> None:
        self.d, self.h = d, h
        self.need_admin, self.need_local, self.loop_run = self.h.need_admin, self.h.need_local, self.h.loop_run

    def register(self, r: web.RouteTableDef) -> None:
        """Its routes on r, in the order they match in."""
        r.get(API + "/machines/{name}")(self.machine_detail)
        r.patch(API + "/machines/{name}")(self.patch_machine)
        r.get(API + "/machines/{name}/password")(self.machine_password)
        r.put(API + "/machines/{name}/password")(self.set_machine_password)
        r.get(API + "/guest-password")(self.guest_password)
        r.put(API + "/guest-password")(self.set_guest_password)

    # -- tester's password (catalog/passwords.py) --
    def _password_machine(self, request) -> str:
        from ...catalog import aliases
        name = aliases.resolve(request.match_info["name"], "vm")
        if name not in machines.names():
            raise web.HTTPNotFound(text=f"no machine {name}")
        if machines.is_physical(name):
            raise Refused(f"{name} is a physical machine: its account and password are its own")
        return name

    def _password_info(self, name: str) -> dict:
        """What the machine has (its current image's setup layer recorded it) and what its next
        setup layer gets; `pending`: they differ (Update setup applies it)."""
        from ...catalog import passwords
        g = self.d._guest(name)
        has = passwords.recorded(g.image())
        will, source = passwords.resolve(name)
        return {"user": passwords.USER, "password": has, "next": will, "pending": has is not None and has != will,
                "mode": passwords.machine_mode(name), "source": source, "computer": passwords.node_mode()}

    async def machine_password(self, request):
        """{user, password: what its current image has (None: no image yet), next: what its next
        setup gets, pending, mode: its own choice (computer: this computer's), computer}."""
        self.need_admin(request)
        name = self._password_machine(request)
        return web.json_response(await self.loop_run().run_in_executor(None, self._password_info, name))

    async def set_machine_password(self, request):
        """{mode: computer | default | own | random, password (own)}: from its next setup layer
        (Update setup)."""
        from ...catalog import passwords
        self.need_admin(request)
        name = self._password_machine(request)
        body = await request.json()
        pw = body.get("password")
        if pw is not None and not isinstance(pw, str):
            raise Refused("password: text")
        try:
            await self.loop_run().run_in_executor(None, passwords.set_machine, name, str(body.get("mode", "")), pw)
        except ValueError as e:
            raise Refused(f"password: {e}") from None
        self.d._emit("machine", {"event": "changed", "name": name})
        return web.json_response(await self.loop_run().run_in_executor(None, self._password_info, name))

    async def guest_password(self, request):
        """This computer's choice for its machines: {mode, has_own}; its own password itself to
        this computer's user only."""
        from ...catalog import passwords
        c = self.need_admin(request)
        d = passwords.load()
        out = {"user": passwords.USER, "mode": passwords.node_mode(), "has_own": bool(d.get("own"))}
        if not c.remote and d.get("own"):
            out["own"] = d["own"]
        return web.json_response(out)

    async def set_guest_password(self, request):
        """{mode: default | own | random, password (own)}: this computer's user only (a policy)."""
        from ...catalog import passwords
        self.need_local(request)
        body = await request.json()
        pw = body.get("password")
        if pw is not None and not isinstance(pw, str):
            raise Refused("password: text")
        try:
            await self.loop_run().run_in_executor(None, passwords.set_node, str(body.get("mode", "")), pw)
        except ValueError as e:
            raise Refused(f"password: {e}") from None
        self.d._emit("machine", {"event": "changed", "name": ""})
        return await self.guest_password(request)


    # -- machines and layers for remote CLIs --
    async def machine_detail(self, request):
        from ...catalog import aliases
        name = aliases.resolve(request.match_info["name"], "vm")      # as a lease takes it
        if name not in machines.names():
            raise web.HTTPNotFound(text=f"no machine {name}")
        return web.json_response(self.d.machine_detail(name))

    async def patch_machine(self, request):
        """A machine's hardware, in its definition: {hardware: modern|compatible, disk_bus, nic,
        video, firmware, qemu_args, network: true|false}, any of them (a macOS machine: network
        and sound: true|false only, the sound card of its VMs; network false: its VMs
        run isolated, reaching neither this computer nor the network but over SSH). A part equal to its preset's (or firmware equal
        to the blueprint's) is removed from the definition, so it follows them again. From each
        VM's next start (a running one keeps its own until restarted; a suspended one resumes on
        the hardware it was saved with). Extra QEMU arguments only from this machine's own user."""
        from ...catalog import aliases
        from ...providers import qemu
        self.need_admin(request)
        name = aliases.resolve(request.match_info["name"], "vm")
        if name not in machines.names():
            raise web.HTTPNotFound(text=f"no machine {name}")
        body = await request.json()
        if "aliases" in body:
            # Its nicknames (aliases.py), exactly these.
            if not isinstance(body["aliases"], list) or not all(isinstance(n, str) for n in body["aliases"]):
                raise Refused("aliases: a list of names")
            try:
                await self.loop_run().run_in_executor(None, aliases.set_for, name, body["aliases"])
            except ui.Fatal as e:
                raise Refused(str(e)) from None
            if set(body) == {"aliases"}:
                self.d._emit("machine", {"event": "changed", "name": name})
                return web.json_response(self.d.machine_hw(self.d._guest(name)))
        g = self.d._guest(name)
        info = self.d.machine_hw(g)
        vz = bool(info.get("vz"))
        qemu_keys = ("hardware", "disk_bus", "nic", "video", "firmware", "qemu_args")
        if vz and any(k in body for k in qemu_keys):
            raise Refused(f"{name} is a macOS machine: {', '.join(k for k in qemu_keys if k in body)} are QEMU's")
        if "sound" in body and not info.get("sound_supported"):
            raise Refused(f"{name}: a sound card is set for macOS machines only")
        values: dict[str, str | bool | None] = {}
        if not vz:
            preset = str(body.get("hardware") or info["preset"])
            if preset not in qemu.HARDWARE:
                raise Refused("hardware: modern or compatible")
            values["hardware"] = preset
        defaults = {} if vz else qemu.preset_parts(preset, g.windows)
        for key, allowed in () if vz else (("disk_bus", qemu.DISK_BUSES), ("nic", tuple(qemu.NICS)), ("video", qemu.VIDEOS)):
            if key in body:
                v = str(body[key] or "")
                if v and v not in allowed:
                    raise Refused(f"{key}: {', '.join(allowed)}")
                values[key] = None if v in ("", defaults[key]) else v
            elif key in machines.own_settings(name) and machines.own_settings(name)[key] == defaults[key]:
                values[key] = None                   # the new preset has it anyway
        if "firmware" in body:
            v = str(body["firmware"] or "")
            if v and v not in ("uefi", "uefi-secure", "bios"):
                raise Refused("firmware: uefi, uefi-secure or bios")
            values["firmware"] = None if v in ("", info["firmware_default"]) else v
        if "network" in body:
            if not isinstance(body["network"], bool):
                raise Refused("network: true or false")
            values["network"] = None if body["network"] else "off"
        if "sound" in body:
            # A macOS machine's sound card (wjtest-vz --sound), from its VMs' next start.
            if not isinstance(body["sound"], bool):
                raise Refused("sound: true or false")
            values["sound"] = True if body["sound"] else None
        appearance_changed = "theme" in body or "background" in body
        if appearance_changed:
            from ...catalog import appearance
            theme = str(body.get("theme") or "") if "theme" in body else None
            bg = str(body.get("background") or "").lower() if "background" in body else None
            try:
                appearance.check(theme, bg)
            except ui.Fatal as e:
                raise Refused(str(e)) from None
            if theme is not None:
                values["theme"] = theme or None
            if bg is not None:
                values["background"] = bg or None
        if "qemu_args" in body:
            v = str(body["qemu_args"] or "").strip()
            if v != info["qemu_args"] and caller(request).remote:
                raise Refused("extra QEMU arguments are set by this machine's own user only")
            if len(v) > 2000 or "\n" in v:
                raise Refused("qemu_args: one line, up to 2000 characters")
            try:
                shlex.split(v)
            except ValueError as e:
                raise Refused(f"qemu_args: {e}") from None
            values["qemu_args"] = v or None
        try:
            await self.loop_run().run_in_executor(None, machines.set_values, name, values)
        except ui.Fatal as e:
            raise Refused(str(e)) from None
        self.d._emit("machine", {"event": "changed", "name": name})
        if appearance_changed:
            # Its running VMs take the new look at once (the others as they start).
            for inst in guests.instances(name, self.d.layout):
                vm = self.d._guest(f"{name}/{inst}")
                if self.d._running(vm):
                    self.d.submit_command(["vm", "appearance", vm.ref], None, {})
        return web.json_response(self.d.machine_hw(self.d._guest(name)))


def add(r: web.RouteTableDef, d: Daemon, h: Helpers) -> None:
    """Its routes on r, for daemon d (h: make_app's checks, and helpers sections share)."""
    Routes(d, h).register(r)
