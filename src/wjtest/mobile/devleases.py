"""A device's lease from this computer's daemon (daemon/devicelease.py), for what starts or
holds a device in its own process: `wjtest android lease android-35@host`, a run's device, a
phone's hold. Asked for first, waited for in the queue, then named the device it started
(bind), and ended when done. Without a daemon running here: no lease (the device is started
as it is, its memory counted beside the leases).
"""

from __future__ import annotations

import contextlib
import time

from .. import config, ui

POLL_S = 2.0


def _client(layout: config.Layout):
    from ..client import Client
    c = Client(layout)
    return c if c.alive() else None


def ask(layout: config.Layout, target: str, *, kept: str = "", pid: int | None = None, label: str = "",
        say=None, wait_s: float = 6 * 3600) -> str | None:
    """A lease of target (device:android-35[:profile], device:phone/<serial>), waited for while
    it's queued (say(text): why, once each time that changes): its id; None without a daemon.
    ui.Fatal when it's refused, or ends before it's granted."""
    from ..client import DaemonError
    c = _client(layout)
    if c is None:
        return None
    body = {"target": target, "kept": kept, "label": label, **({"pid": pid} if pid else {})}
    try:
        r = c.request("POST", "/leases", body, timeout=60)
        told, until = "", time.time() + wait_s
        while r["state"] == "queued":
            line = f"waiting for {target.removeprefix('device:')}: {r.get('waiting') or 'its turn'}"
            if say and line != told:
                say(line)
                told = line
            if time.time() >= until:
                with contextlib.suppress(DaemonError, OSError):
                    c.request("DELETE", f"/leases/{r['id']}", timeout=30)
                raise ui.Fatal(f"{line} (gave up after {int(wait_s / 60)} minutes)")
            time.sleep(POLL_S)
            r = c.request("GET", f"/leases/{r['id']}", timeout=30)
    except DaemonError as e:
        raise ui.Fatal(e.args[0] if e.args else str(e)) from None
    if r["state"] != "active":
        raise ui.Fatal(f"{target.removeprefix('device:')}: its lease ended ({r.get('reason') or r['state']})")
    return r["id"]


def bind(layout: config.Layout, lease_id: str | None, serial: str) -> None:
    """The device the lease is for, once it runs."""
    if not lease_id:
        return
    from ..client import DaemonError
    c = _client(layout)
    if c is not None:
        with contextlib.suppress(DaemonError, OSError):
            c.request("POST", f"/leases/{lease_id}/bind", {"serial": serial}, timeout=30)


def end(layout: config.Layout, lease_id: str | None, reason: str = "released") -> None:
    """The lease given back (what it held is stopped or let go by then)."""
    if not lease_id:
        return
    from urllib.parse import quote

    from ..client import DaemonError
    c = _client(layout)
    if c is not None:
        with contextlib.suppress(DaemonError, OSError):
            c.request("DELETE", f"/leases/{lease_id}?reason={quote(reason)}", timeout=60)


def _of(c, serial: str) -> str | None:
    for x in c.request("GET", "/leases", timeout=10):
        if x.get("target", "").startswith("device:") and (x.get("info") or {}).get("serial") == serial:
            return x["id"]
    return None


def touch(layout: config.Layout, serial: str) -> None:
    """Something done with the device: its lease's idle time starts again (best effort)."""
    from ..client import DaemonError
    c = _client(layout)
    if c is None:
        return
    with contextlib.suppress(DaemonError, OSError, KeyError, TypeError):
        if lid := _of(c, serial):
            c.request("POST", f"/leases/{lid}/touch", timeout=10)


def end_of(layout: config.Layout, serial: str) -> None:
    """The lease of the device of that serial ended (the device stopped by then)."""
    from ..client import DaemonError
    c = _client(layout)
    if c is None:
        return
    with contextlib.suppress(DaemonError, OSError, KeyError, TypeError):
        if lid := _of(c, serial):
            end(layout, lid)
