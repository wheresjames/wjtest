"""Leases: asking for one, its state, extending and releasing it, pairing."""

from __future__ import annotations

import time
from pathlib import Path

from aiohttp import web

from ...catalog import guests
from ...host import hostos
from ...catalog import layers
from ... import agents, ui
from ...run import netvm
from .. import devicelease
from ..leases import ACTIVE, Lease, LeaseError
from ..server import API, Busy, Daemon, Helpers, Refused, caller, number, physical_lease, session_env


class Routes:
    """This section's routes (handlers as methods), for daemon d; h: make_app's checks, and
    the helpers sections share."""

    def __init__(self, d: Daemon, h: Helpers) -> None:
        self.d, self.h = d, h
        self.need_holder = self.h.need_holder

    def register(self, r: web.RouteTableDef) -> None:
        """Its routes on r, in the order they match in."""
        r.get(API + "/leases")(self.leases)
        r.post(API + "/leases")(self.new_lease)
        r.get(API + "/leases/{id}")(self.get_lease)
        r.post(API + "/leases/{id}/{action:heartbeat|extend|touch|unbind}")(self.lease_action)
        r.post(API + "/leases/{id}/pair")(self.pair)
        r.post(API + "/leases/{id}/bind")(self.bind)
        r.delete(API + "/leases/{id}")(self.release)


    # -- leases --
    async def leases(self, request):
        now = time.time()
        if request.query.get("all"):
            return web.json_response([x.to_dict(now) for x in self.d.store.leases(include_released=True, limit=100)])
        return web.json_response([dict(x.to_dict(now), position=self.d.leases.position(x)) for x in self.d.leases.current()])

    async def new_lease(self, request):
        body = await request.json()
        target = body.get("target", "")
        c = caller(request)
        if devicelease.is_device(target):
            lease = await device_lease(self.d, c, body)
            return web.json_response(dict(lease.to_dict(time.time()), position=self.d.leases.position(lease)))
        if not target.startswith("qemu:"):
            raise web.HTTPBadRequest(text="target: qemu:<guest> or device:<device> (containers are leased by their hold)")
        ref = target.split(":", 1)[1]
        g = self.d._guest(ref)
        target = f"qemu:{g.name}{ref[len(guests.split_ref(ref)[0]):]}"     # an alias: the machine's own name
        from ...catalog import engines
        self.d.engine_gate(engines.of_guest(g), c.remote)
        if g.physical:
            if body.get("network"):
                raise Refused(netvm.refusal(g))
            return web.json_response(physical_lease(self.d, c, g, body))
        if not g.image():
            raise Refused(f"{g.name} not created yet: wjtest vm create {g.name}")
        # Another CPU than this machine's runs emulated: correct, but many times slower. Only
        # when asked for.
        if hostos.accel(g.arch) == "tcg" and not body.get("emulated"):
            why = (f"{g.name} is {g.arch} and {self.d.node_name} is {hostos.host_arch()}" if g.arch != hostos.host_arch()
                   else f"{self.d.node_name} has no hardware virtualization for it")
            raise Refused(f"{why}: it would run emulated, many times slower. Lease it anyway with --emulated")
        if body.get("env") and not c.remote:
            env = session_env(body["env"])
            if env.get("DISPLAY") or env.get("WAYLAND_DISPLAY"):
                self.d.store.put("session_env", env)
        # A lease may ask for a shorter idle time than the node's, never a longer one.
        idle = self.d.leases_idle_s
        if body.get("idle_s"):
            idle = max(60, min(number(body["idle_s"], "idle_s"), idle))
        layer = body.get("layer") or ""
        if layer:
            # A project's layer by its key; or any other layer named by the CLI's --on.
            lay = layers.resolve(self.d.layout, g, layer)
            if not lay:
                raise Refused(f"{g.name} has no layer {layer}")
            layer = lay.spec
        info = {"autostart": True, "display": "" if c.remote else body.get("display") or "", "layer": layer}
        if body.get("ends_with_hold"):
            info["ends_with_hold"] = True     # a run's: released soon after its hold ends (holds.py)
        if c.remote:
            info["remote"] = True
        if body.get("share"):
            # A folder of this computer mapped in (virtiofs: wjtest term on a VM), as Start's map:
            # only for this computer's own user, a folder that's here.
            from ...providers import qemu as qp
            if c.remote:
                raise Refused("share: a folder of the computer running wjtestd, for its own user: copy it in instead")
            path = Path(str(body["share"])).expanduser()
            if not path.is_absolute() or not path.is_dir():
                raise Refused(f"share: {body['share']}: no such folder on {self.d.node_name}")
            if not qp.virtiofsd():
                raise Refused("mapping a folder into a VM needs virtiofsd on this computer: sudo apt install virtiofsd "
                              "(dnf install virtiofsd, pacman -S virtiofsd); or copy it instead")
            info["share"] = str(path.resolve())
            if body.get("share_rw"):
                info["share_rw"] = True
        if body.get("network"):
            info.update(self.d.check_part(g, str(body["network"]), c) if c.remote
                        else self.d.check_network(g, str(body["network"]), str(body.get("as") or ""), False))
        # At least this much memory (an Android emulator in it needs more than the machine's
        # own default): the VM starts with it, and the lease waits for it as for any other.
        mem = self.d._mem(g)
        if body.get("memory_mb"):
            want = int(number(body["memory_mb"], "memory_mb"))
            if want > mem:
                mem = want
                info["memory_mb"] = want
        lease, ev = self.d.leases.request(target, c.user, mem_mb=mem, heartbeat=bool(body.get("heartbeat")),
                                          idle_s=idle, max_s=self.d.leases_max_s, info=info, limit=self.d.vm_limit(c))
        self.d._lease_events(ev)
        return web.json_response(dict(lease.to_dict(time.time()), position=self.d.leases.position(lease)))

    def find(self, request) -> Lease:
        lid = request.match_info["id"]
        lease = self.d.leases.all.get(lid) or self.d.leases.by_ref(lid)
        if not lease:
            raise web.HTTPNotFound(text=f"no lease {lid}")
        return lease

    async def get_lease(self, request):
        lease = self.find(request)
        return web.json_response(dict(lease.to_dict(time.time()), position=self.d.leases.position(lease)))

    async def lease_action(self, request):
        lease = self.find(request)
        self.need_holder(request, lease, lease.ref)
        {"heartbeat": self.d.leases.heartbeat, "extend": self.d.leases.extend, "touch": self.d.leases.touch,
         "unbind": self.d.leases.unbind}[
            request.match_info["action"]](lease)
        self.d._emit("lease", {"event": request.match_info["action"], "lease": lease.to_dict(time.time())})
        return web.json_response(lease.to_dict(time.time()))

    async def bind(self, request):
        """{serial}: the device a device lease's holder started (devicelease.bind)."""
        lease = self.find(request)
        self.need_holder(request, lease, lease.ref)
        serial = str((await request.json()).get("serial") or "")
        if not devicelease.is_device(lease) or devicelease.phone_serial(lease) or not serial:
            raise web.HTTPBadRequest(text="bind: a device lease's emulator, {serial}")
        if lease.state != ACTIVE:
            raise Refused(f"{lease.id} is {lease.state}: {lease.reason or lease.waiting}")
        devicelease.bind(self.d, lease, serial)
        return web.json_response(lease.to_dict(time.time()))

    async def pair(self, request):
        """The holder hands input to another user (or takes it back: no user); the lease
        stays the holder's."""
        lease = self.find(request)
        self.need_holder(request, lease, lease.ref)
        body = await request.json() if request.can_read_body else {}
        lease.info["pair"] = str(body.get("user") or "")
        self.d.store.save_lease(lease)
        self.d._emit("lease", {"event": "pair", "lease": lease.to_dict(time.time())})
        return web.json_response(lease.to_dict(time.time()))

    async def release(self, request):
        lease = self.find(request)
        self.need_holder(request, lease, lease.ref, admin_ok=True)
        held = self.d.holds.get(f"qemu:{lease.ref}" if "/" in lease.ref else f"qemu:{lease.ref}/default")
        if held and not request.query.get("force"):
            raise Busy(f"{lease.ref} is held by {held.user} ({held.label}); force it to release anyway")
        before = set(self.d.jobs.tasks)
        if request.query.get("force") and not devicelease.is_device(lease):
            lease.info["no_stop"] = True
            self.d._stop_instance(lease, force=True)
        self.d._lease_events(self.d.leases.release(lease, request.query.get("reason", "released")))
        # The jobs on this lease's instance (its stop, its discard): not those the release set
        # off for others (a queued lease granted now starts its VM), or the caller waits on them.
        new = [j for j in self.d.jobs.tasks if j not in before
               and lease.ref in ((self.d.store.job(j) or {}).get("refs") or [])]
        return web.json_response({"lease": lease.to_dict(time.time()), "jobs": new})


async def device_lease(d: Daemon, c, body: dict) -> Lease:
    """A device lease (devicelease.ask), as POST /leases and POST /host-devices ask for one:
    turned on here (Devices), and refused with the reason."""
    d.engine_gate("devices", c.remote)
    try:
        lease, ev = devicelease.ask(d, c, body)
    except agents.NotAllowed:
        raise                                       # an agent's: refused as the guard says (403, refused)
    except PermissionError as e:
        raise web.HTTPForbidden(text=str(e)) from None
    except LookupError as e:
        raise web.HTTPNotFound(text=str(e)) from None
    except (ValueError, ui.Fatal) as e:
        raise web.HTTPBadRequest(text=str(e)) from None
    except LeaseError as e:
        raise Refused(str(e)) from None
    d._lease_events(ev)
    return lease


def add(r: web.RouteTableDef, d: Daemon, h: Helpers) -> None:
    """Its routes on r, for daemon d (h: make_app's checks, and helpers sections share)."""
    Routes(d, h).register(r)
