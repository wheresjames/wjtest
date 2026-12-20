"""Devices as leases: an Android device on this computer is held through a lease of its own
kind, so it has what a VM's lease has: a holder, a queue with the reason it waits (memory, or
another holder), idle and maximum times, an AI agent's time limit, and the Activity and Running
listings.

    device:android-35[:<profile>]      an emulator; its profile's memory is the lease's. A new
                                       one's instance is the lease's id; a kept device's is
                                       kept-<name> (one lease of it at a time)
    device:phone/<serial>              a phone joined here (mobile/phones.py): one at a time

A lease comes first, then the device: whoever asked for it starts it (the daemon itself for
POST /host-devices, autostart; the CLI for `wjtest android lease`, a run for its device) and
names it to the lease (bound: its serial). When the lease ends (released, idle, its time up)
the daemon stops its emulator (a job: wjtest android down host/<serial> --lease-ended). A
phone's holder process holds the phone itself (phones.hold) and lets it go when done.

info: device (android-35[:profile], or phone), kept (a kept device's name), serial and ref
(host/<serial>) once it runs, pid (a process on this computer whose end ends the lease: a
run's, a script's), label (what holds it, in words), window (the daemon's start: on this
computer's desktop).
"""

from __future__ import annotations

import asyncio
import os
import threading
import time

from .. import agents
from .leases import ACTIVE, CLIENT, Event, Lease

PREFIX = "device:"
PHONE = "phone/"


def is_device(lease_or_target) -> bool:
    t = lease_or_target.target if isinstance(lease_or_target, Lease) else str(lease_or_target)
    return t.startswith(PREFIX)


def phone_serial(lease: Lease) -> str:
    rest = lease.target[len(PREFIX):]
    return rest[len(PHONE):] if rest.startswith(PHONE) else ""


def find(d, serial: str) -> Lease | None:
    """The current lease of a device by its serial (or host/<serial>)."""
    serial = serial.removeprefix("host/")
    return next((x for x in d.leases.current() if is_device(x)
                 and (x.info.get("serial") == serial or phone_serial(x) == serial)), None)


def bind(d, lease: Lease, serial: str) -> None:
    """The device a lease's holder started: its serial (from now its memory is the lease's)."""
    lease.info.update(serial=serial, ref=f"host/{serial}", started=time.time())
    d.leases.touch(lease)                       # its idle time counts from when it's up
    d.store.save_lease(lease)
    d._emit("lease", {"event": "started", "lease": lease.to_dict(time.time())})
    d.devices_changed()


def _loop(d):
    """The daemon's event loop (leases are the loop's): the one running now, else its own."""
    try:
        return asyncio.get_running_loop()
    except RuntimeError:
        return d.loop


def start(d, lease: Lease) -> None:
    """A granted lease the daemon starts the device of (POST /host-devices): off the event
    loop, as the emulator takes a while to boot. Its end: bound, or released with the reason."""
    from .. import ui
    from ..mobile import android
    loop = _loop(d)

    def on_loop(fn):
        if loop is not None and not loop.is_closed():
            loop.call_soon_threadsafe(fn)

    def go():
        try:
            api, profile = android.api_of(lease.info["device"]), android.profile_of(lease.info["device"])
            dev = android.installed_on_host(api, d.layout, kept=lease.info.get("kept") or "", owner=lease.user,
                                            profile=profile)
            secs = dev.start(window=bool(lease.info.get("window")), holder=lease.user, end_failed=True)
            serial = dev.serial
        except (ui.Fatal, OSError, ValueError) as e:
            why = str(e)
            lease.info["failed"] = why
            on_loop(lambda: d._lease_events(d.leases.release(lease, f"the device didn't start: {why}")))
            return

        def up():
            lease.info["boot_s"] = round(secs, 1)
            if lease.state != ACTIVE:               # given up while it started: stopped now
                lease.info["serial"] = serial
                stop(d, lease)
                return
            bind(d, lease, serial)
            d._emit("container", {"event": "hostenv", "device": serial})
        on_loop(up)
    threading.Thread(target=go, daemon=True, name=f"device-{lease.id}").start()


def stop(d, lease: Lease) -> None:
    """A lease that ended: its emulator stopped (a phone's holder lets the phone go itself)."""
    serial = lease.info.get("serial")
    if not serial or phone_serial(lease) or lease.info.get("stopped"):
        return
    lease.info["stopped"] = True
    job = d.jobs.submit(["android", "down", f"host/{serial}", "--lease-ended"], cwd=str(d.layout.root), env=d._env(),
                        title=f"stop {serial}", user=lease.user, refs=[lease.ref], client=lease.info.get("client"),
                        after=lambda j: d.devices_changed())
    lease.info["stop_job"] = job["id"]
    d.store.save_lease(lease)


def gone(d) -> list[Event]:
    """Device leases whose holder's process ended, or whose emulator stopped by itself: released."""
    from ..mobile import android
    out: list[Event] = []
    running = None
    for lease in [x for x in d.leases.current() if is_device(x)]:
        pid = lease.info.get("pid")
        if pid and not alive(pid):
            out += d.leases.release(lease, "its holder's process ended")
            continue
        if lease.state == ACTIVE and lease.info.get("serial") and not phone_serial(lease):
            if running is None:
                running = {x["serial"] for x in android.host_devices(d.layout)}
            if lease.info["serial"] not in running:
                lease.info["stopped"] = True                 # nothing left to stop
                out += d.leases.release(lease, "the device stopped")
    return out


def alive(pid) -> bool:
    try:
        os.kill(int(pid), 0)
        return True
    except PermissionError:
        return True
    except (OSError, ValueError, TypeError):
        return False


def leased_serials(d) -> set[str]:
    """The emulators running under an active lease (their memory is the lease's)."""
    return {x.info["serial"] for x in d.leases.active() if is_device(x) and x.info.get("serial")}


def view(lease: Lease | None) -> dict | None:
    """What a device's row shows of its lease: {id, user, state, waiting, ends, label, kept}."""
    if lease is None:
        return None
    return {"id": lease.id, "user": lease.user, "state": lease.state, "waiting": lease.waiting,
            "ends": {k: int(v) for k, v in lease.ends().items()}, "label": lease.info.get("label", ""),
            "kept": lease.info.get("kept", "")}


def ask(d, c, body: dict) -> tuple[Lease, list[Event]]:
    """A device lease for caller c (POST /leases, POST /host-devices): body {target:
    device:android-35[:profile] | device:phone/<name or serial>, kept?: a kept device's name,
    pid?, label?, window?, autostart?, presets?: the lab's presets another computer sends with it
    (profiles.receive)}. Raises ValueError (a request that's wrong), PermissionError
    (another's kept device) or LookupError (no such phone)."""
    from ..mobile import android, phones, profiles
    t = str(body.get("target") or "")[len(PREFIX):]
    pid = body.get("pid") if not c.remote and str(body.get("pid") or "").isdigit() else None
    info = {"label": str(body.get("label") or "")[:120], **({"pid": int(pid)} if pid else {})}
    if c.remote:
        info["remote"] = True
    if t.startswith(PHONE):
        rec = phones.find(t[len(PHONE):], d.layout)
        if not rec:
            raise LookupError(f"no phone {t[len(PHONE):]} joined to {d.node_name}")
        info["device"] = "phone"
        # The phone is the holder process's while it lives: no idle time; at most a lease's time.
        return d.leases.request(PREFIX + PHONE + rec["serial"], c.user, instance="phone", idle_s=None,
                                max_s=d.leases_max_s, info=info)
    if body.get("presets"):
        if not c.remote:
            raise ValueError("presets: another computer's; this computer's own are its config's")
        profiles.receive(body["presets"], c.user)               # ValueError: one that's wrong
    api, profile = android.api_of(t), android.profile_of(t)      # ValueError: not a device
    need = profiles.need_mb(profiles.get(profile))
    if need > d.leases.capacity_mb:
        raise ValueError(f"wjtest's memory on {d.node_name} is {d.leases.capacity_mb} MB, and a {profile or 'phone'} device "
                         f"takes {need} MB: give wjtest more (Settings › System, Memory for machines)")
    kept = str(body.get("kept") or "")
    if kept:
        have = next((k for k in android.kept_devices(d.layout) if k["name"] == kept), None)
        if have and have.get("owner") and have["owner"] != c.user and not c.admin and (c.remote or c.device):
            raise PermissionError(f"the kept device {kept} is {have['owner']}'s")
        if agent := CLIENT.get().get("agent"):
            # Its state kept, with no end: the user's to allow (agents.py, keep); one it made, it starts again.
            if not agents.allowed(d.layout, "keep") and not (have and agents.owns(d.layout, agent, f"kept:{kept}")):
                raise agents.refuse(agent, "keep", f"a kept device ({kept}): its state kept, with no end", d.layout)
            if not have:
                agents.made(d.layout, agent, f"kept:{kept}")
        info["kept"] = kept
    info.update(device=android.device_spec(api, profile), autostart=bool(body.get("autostart")),
                window=bool(body.get("window")) and not c.remote)
    return d.leases.request(PREFIX + info["device"], c.user, instance=f"kept-{kept}" if kept else None, mem_mb=need,
                            idle_s=d.leases_idle_s, max_s=d.leases_max_s, info=info)
