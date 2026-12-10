"""The web UI on the local network (opt-in): a phone or another computer on the same network
opens it in a browser, nothing installed there.

- Off until turned on (Sharing › Paired devices, or `wjtest lan on`); then HTTPS on every address of this
  machine, port 7314 by default (7311 is sharing's: other wjtests connect there). Its certificate is the daemon's own, issued for this purpose
  (identity.Identity.lan_context): a browser asks once per device whether to trust it.
- Devices pair with a one-time code: the UI on this machine (or `wjtest pair`) shows a QR code
  of https://<address>:<port>/#pair=<code>. The code is in the URL's fragment, which a browser
  never sends; the page posts it to /api/v1/devices/claim, which answers with the device's own
  token in a cookie (Secure, HttpOnly, SameSite=Strict). Codes last 10 minutes and work once.
- Each paired device is listed (its name, when it paired, when it was last seen, from where) and
  can be revoked; the daemon keeps only a hash of its token (state/ui-devices.json, 0600).
- Nothing else answers there: a request without a paired device's cookie gets the page itself
  (which says how to pair) and nothing of the API but the claim.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import hashlib
import hmac
import json
import os
import secrets
import socket
import time

from .. import config
from ..host import hostos

LAN_PORT = 7314
OLD_LAN_PORT = 7311    # the default until sharing became a switch in the UI: it needs 7311
PAIR_SECONDS = 600
COOKIE = "wjtest_device"
COOKIE_DAYS = 400
# Interfaces a phone can't reach (bridges for containers and VMs, tunnels): their addresses go last.
VIRTUAL = hostos.VIRTUAL


def _now() -> str:
    return dt.datetime.now().isoformat(timespec="seconds")


def addresses() -> list[dict]:
    """This machine's addresses on its networks, best first: the one its default route leaves
    from, then the others, virtual bridges' last. [{ip, iface, reachable}]."""
    found: list[tuple[str, str]] = hostos.interface_addresses()
    primary = ""
    with contextlib.suppress(OSError), socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.connect(("192.0.2.1", 9))           # UDP: no packet is sent, only the route chosen
        primary = s.getsockname()[0]
    if primary and primary not in (ip for _, ip in found):
        found.insert(0, ("", primary))

    def rank(item):
        name, ip = item
        return (ip != primary, name.startswith(VIRTUAL), ":" in ip)
    out, seen = [], set()
    for name, ip in sorted(found, key=rank):
        if ip not in seen:
            seen.add(ip)
            out.append({"ip": ip, "iface": name, "reachable": not name.startswith(VIRTUAL)})
    return out


def url(ip: str, port: int, fragment: str = "") -> str:
    host = f"[{ip}]" if ":" in ip else ip
    return f"https://{host}:{port}/" + (f"#{fragment}" if fragment else "")


class Settings:
    """Whether the LAN UI is on, and its port (state/lan-ui.json)."""

    def __init__(self, layout: config.Layout):
        self.file = layout.state / "lan-ui.json"
        self.enabled, self.port = False, LAN_PORT
        with contextlib.suppress(OSError, ValueError):
            x = json.loads(self.file.read_text())
            self.enabled, self.port = bool(x.get("enabled")), int(x.get("port") or LAN_PORT)
            if self.port == OLD_LAN_PORT:
                # The old default, which clashed with sharing (Sharing › Access to this machine listens on 7311): moved.
                # A device paired at the old address pairs again (a browser keeps its pairing per address).
                self.port = LAN_PORT
                self.save()

    def save(self) -> None:
        self.file.parent.mkdir(parents=True, exist_ok=True)
        self.file.write_text(json.dumps({"enabled": self.enabled, "port": self.port}) + "\n")


class Devices:
    """Paired devices (their tokens' hashes) and the pairing codes waiting to be used."""

    def __init__(self, layout: config.Layout):
        self.file = layout.state / "ui-devices.json"
        self.codes: dict[str, float] = {}        # code -> when it expires (in memory: a restart voids them)
        self.fails: dict[str, list[float]] = {}  # address -> recent failed claims
        self.devices: list[dict] = []
        with contextlib.suppress(OSError, ValueError):
            self.devices = [d for d in json.loads(self.file.read_text()) if isinstance(d, dict) and d.get("sha256")]

    def _save(self) -> None:
        self.file.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(self.file, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(json.dumps([{k: v for k, v in d.items() if k != "_seen"} for d in self.devices], indent=2) + "\n")

    @staticmethod
    def _hash(token: str) -> str:
        return hashlib.sha256(token.encode()).hexdigest()

    def new_code(self) -> tuple[str, float]:
        now = time.time()
        self.codes = {c: t for c, t in self.codes.items() if t > now}
        code = secrets.token_urlsafe(18)
        self.codes[code] = now + PAIR_SECONDS
        return code, self.codes[code]

    def limited(self, ip: str) -> bool:
        """Too many wrong codes from there lately (10 in 5 minutes)."""
        now = time.time()
        for k in list(self.fails):           # addresses with nothing recent go (no list for ever)
            self.fails[k] = [t for t in self.fails[k] if t > now - 300]
            if not self.fails[k]:
                del self.fails[k]
        return len(self.fails.get(ip, [])) >= 10

    def claim(self, code: str, name: str, ip: str) -> tuple[str, dict] | None:
        """A pairing code used (once): a new device and its token, or None."""
        expires = self.codes.pop(code, None) if code else None
        if not expires or expires < time.time():
            self.fails.setdefault(ip, []).append(time.time())
            return None
        token = secrets.token_urlsafe(32)
        dev = {"id": secrets.token_hex(4), "name": (name or "a device").strip()[:80], "sha256": self._hash(token),
               "paired": _now(), "last_seen": _now(), "ip": ip}
        self.devices.append(dev)
        self._save()
        return token, dev

    def check(self, token: str, ip: str = "") -> dict | None:
        """The paired device a token belongs to (its last sight noted, at most once a minute)."""
        if not token:
            return None
        h = self._hash(token)
        for dev in self.devices:
            if hmac.compare_digest(dev["sha256"], h):
                if time.time() - dev.get("_seen", 0) > 60:
                    dev["_seen"] = time.time()
                    dev.update(last_seen=_now(), **({"ip": ip} if ip else {}))
                    self._save()
                return dev
        return None

    def revoke(self, dev_id: str) -> bool:
        before = len(self.devices)
        self.devices = [d for d in self.devices if d.get("id") != dev_id]
        if len(self.devices) != before:
            self._save()
            return True
        return False

    def public(self) -> list[dict]:
        return [{k: v for k, v in d.items() if k not in ("sha256", "_seen")} for d in self.devices]
