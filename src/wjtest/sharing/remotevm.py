"""Instances on remote nodes, seen from the CLI.

A project's deploy, check and task run here as for a local instance: the same code, with
SSH, rsync and scp going through `wjtest relay <ref>` (SSH's ProxyCommand), which the local
daemon forwards to the node and the node to the guest. SSH's own encryption runs end to
end inside the mutual-TLS link. Nothing about the instance is read from local files: the
machine's settings and the instance's state come from the node.
"""

from __future__ import annotations

import os
import shlex
import sys
from pathlib import Path

from .. import config
from ..catalog import guests
from . import nodes
from .. import ui, util
from ..client import Client, DaemonError
from ..providers import qemu


def is_remote(ref: str | None, layout: config.Layout) -> bool:
    return nodes.split(ref, layout)[0] is not None


def prefix(node: str | None) -> str:
    return f"/nodes/{node}" if node else ""


def get(c: Client, path: str, timeout: float = 30):
    try:
        return c.request("GET", path, timeout=timeout)
    except DaemonError as e:
        ui.die(e.args[0])


class RemoteGuest(guests.Guest):
    """A machine (and one of its instances) on a node. `ref` keeps the node's name in front,
    so reports and messages say where it ran."""

    node: str = ""
    detail: dict
    info: dict

    @property
    def ref(self) -> str:
        local = self.name if self.instance_name == "default" else f"{self.name}/{self.instance_name}"
        return f"{self.node}/{local}"

    def image(self) -> Path | None:
        return None   # nothing of it is here; see base()

    def image_meta(self, image: Path | None = None) -> dict:
        return {}

    def base(self) -> dict | None:
        """The layer a project layer would build on: {image, ident, kind, flat, includes_prepare}."""
        return self.detail.get("base")

    def built(self) -> bool:
        return bool(self.detail.get("built"))

    def instance_meta(self) -> dict:
        return {"layer": self.info.get("layer"), "last_stop": self.info.get("last_stop")} if self.info else {}

    def expires(self) -> str | None:
        return None

    def port(self) -> int:
        ui.die(f"{self.ref} is on {self.node}: its SSH goes through `wjtest relay {self.ref}`")


def load(ref: str, layout: config.Layout, c: Client | None = None, *, instance: bool = True) -> RemoteGuest:
    node, local = nodes.split(ref, layout)
    if not node:
        ui.die(f"{ref} is not on a node")
    nodes.need(node, layout)
    c = c or Client(layout).ensure()
    name, inst = guests.split_ref(local)
    if not guests.INSTANCE_RE.match(inst):
        ui.die(f"bad instance name '{inst}'")
    detail = get(c, f"{prefix(node)}/machines/{name}")
    # An alias of the node's resolves there: the machine by its own name from here on.
    name = detail.get("name") or name
    g = RemoteGuest(name, {**guests.DEFAULTS, **detail.get("settings", {})}, layout, instance_name=inst)
    g.node = node
    g.detail = detail
    g.info = get(c, f"{prefix(node)}/instances/{name}/{inst}") if instance else {}
    return g


def _write_key(path: Path, text: str) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(text if text.endswith("\n") else text + "\n")


def cached_keys(node: str, layout: config.Layout) -> dict[str, Path]:
    """The node's guest keys kept here, by id (its own: under "", or its id once known)."""
    own = nodes.need(node, layout).guest_key(layout)
    out: dict[str, Path] = {}
    if own.exists():
        pub = own.with_name(own.name + ".pub")
        out[util.key_id(pub.read_text()) if pub.exists() else ""] = own
    for p in sorted(own.parent.glob(own.name + ".also-*")):
        out.setdefault(p.name.rsplit("-", 1)[-1], p)
    return out


def forget_keys(node: str, layout: config.Layout) -> None:
    """The node's keys kept here are out of date (an image copied there brought another)."""
    own = nodes.need(node, layout).guest_key(layout)
    for p in [own, own.with_name(own.name + ".pub"), *own.parent.glob(own.name + ".also-*")]:
        p.unlink(missing_ok=True)


def guest_keys(node: str, layout: config.Layout, c: Client, want: str = "") -> dict[str, Path]:
    """The node's guest keys, fetched once, and again when a VM's image trusts one not kept
    here yet (`want`: its id). The node hands them only to enrolled users."""
    have = cached_keys(node, layout)
    if have and (not want or want in have):
        return have
    forget_keys(node, layout)
    own = nodes.need(node, layout).guest_key(layout)
    try:
        keys = get(c, f"{prefix(node)}/guest-keys")
    except ui.Fatal:
        keys = None                               # a node before 2026-12: its own only
    if not isinstance(keys, list) or not keys:
        text = get(c, f"{prefix(node)}/guest-key")
        _write_key(own, text.decode() if isinstance(text, bytes) else text)
        return cached_keys(node, layout)
    for i, k in enumerate(keys):
        path = own if i == 0 else own.with_name(f"{own.name}.also-{k['id']}")
        _write_key(path, k["private"])
        if k.get("public"):
            path.with_name(path.name + ".pub").write_text(k["public"].strip() + "\n")
    return cached_keys(node, layout)


def guest_key(node: str, layout: config.Layout, c: Client) -> Path:
    """The node's own guest key."""
    return next(iter(guest_keys(node, layout, c).values()))


def share_key(node: str, name: str, inst: str, layout: config.Layout, c: Client) -> Path:
    """A shared physical machine's key, from its node for the lease's holder (wjtest physical
    share there). Fetched for each command: unsharing takes it back at once."""
    n = nodes.need(node, layout)
    text = get(c, f"{prefix(node)}/instances/{name}/{inst}/share-key")
    if isinstance(text, bytes):
        text = text.decode()
    k = n.dir(layout) / f"share_{name}"
    fd = os.open(k, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(text if text.endswith("\n") else text + "\n")
    return k


class RemoteVM(qemu.VM):
    """qemu.VM's SSH, rsync and scp through the relay; state and screenshots from the node."""

    def __init__(self, guest: RemoteGuest, layout: config.Layout, client: Client):
        super().__init__(guest, layout)
        self.c = client
        self.g: RemoteGuest = guest

    def _path(self, tail: str = "") -> str:
        return f"{prefix(self.g.node)}/instances/{self.g.name}/{self.g.instance_name}{tail}"

    def running(self) -> bool:
        try:
            self.g.info = self.c.request("GET", self._path(), timeout=30)
        except (OSError, DaemonError):
            return False
        return bool(self.g.info.get("running"))

    def _common(self) -> list[str]:
        relay = shlex.join([sys.executable, "-m", "wjtest", "relay", self.g.ref])
        if self.g.physical:
            # Shared with this user by its node (wjtest physical share): its own key, its account.
            if not getattr(self, "_share_key", None):
                self._share_key = share_key(self.g.node, self.g.name, self.g.instance_name, self.layout, self.c)
            key, user = self._share_key, ["-o", f"User={self.g.ssh_user}", "-o", "IdentitiesOnly=yes"]
        else:
            want = (getattr(self.g, "info", None) or {}).get("guest_key", "")
            key, user = None, util.key_opts(guest_keys(self.g.node, self.layout, self.c, want), want)
        return [*(["-i", str(key)] if key else []), *user, "-o", f"ProxyCommand={relay}", "-o", "StrictHostKeyChecking=no", "-o",
                "UserKnownHostsFile=/dev/null", "-o", "LogLevel=ERROR", "-o", "BatchMode=yes",
                "-o", "ServerAliveInterval=30"]

    def argv(self, command: str | None = None, tty: str = "", extra: tuple[str, ...] = ()) -> list[str]:
        if self.g.physical:
            # As on its node: the mark on everything, which the lease's end stops there.
            from ..providers.physical import marked
            if command is None and not self.g.windows:
                tty = tty or "-t"
            command = marked(self.g, command)
        return super().argv(command, tty, extra)

    def track(self, *paths: str) -> None:
        """A physical machine's: what this deploy copied there, recorded on its node so the
        lease's end removes it."""
        if self.g.physical and paths:
            try:
                self.c.request("POST", self._path("/track"), {"paths": list(paths)}, timeout=30)
            except (OSError, DaemonError) as e:
                ui.warn(f"{self.g.ref}: {', '.join(paths)} not recorded for cleanup ({e})")

    def ssh_opts(self) -> list[str]:
        return [*self._common(), "-o", "ConnectTimeout=30"]

    def scp_opts(self) -> list[str]:
        return self._common()

    def screenshot(self, out: Path) -> bool:
        out.parent.mkdir(parents=True, exist_ok=True)
        try:
            data = self.c.request("GET", self._path("/screenshot"), timeout=120)
        except (OSError, DaemonError):
            return False
        if not isinstance(data, bytes) or not data:
            return False
        out.write_bytes(data)
        return True

    # Infrastructure operations go to the node, as jobs there (wjtest vm ... <node>/<ref>).
    def up(self, layer: str | None = None) -> None:
        ui.die(f"{self.g.ref}: leased instances on nodes start with their lease (wjtest lease)")


def vm(ref: str, layout: config.Layout, c: Client | None = None) -> RemoteVM:
    c = c or Client(layout).ensure()
    return RemoteVM(load(ref, layout, c), layout, c)
