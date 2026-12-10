"""The computers paired with this node, and what each may do here.

    state/paired.json   {"computers": {fp: {name, pem, test, control, added, how, by, device, limits}}}

One row per computer (its certificate). test: it may lease and use this node's machines;
control: it may manage the node (control includes test). Both off: paired, but paused.

Pairing: a computer asks (a request: its certificate and its name) whenever remote access is on,
and this node's user, or a computer with control, allows or denies it after comparing the code
both sides show (identity.verification_code); the requester polls for the answer with a secret
only it has. Or a pairing code made here (a one-time secret, 15 minutes) pairs at once. Codes
and requests live in memory only: a restart cancels them.

0600 in the 0700 state directory.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import time
from dataclasses import dataclass, field
from pathlib import Path

from ..sharing import identity

NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,31}$")
CODE_S = 15 * 60
# A paired computer's own limits; unset: the node's defaults. 0: none.
LIMITS = {"vms": (0, 100, int), "kept": (0, 100, int), "kept_gb": (0, 100000, float)}
# Wrong secrets: at most FAIL_LIMIT per window from one address before the pairing port refuses
# it everything; past FAIL_LIMIT_ALL from all addresses together, everyone (a backstop: one
# address can't keep others from pairing, many at once still can't guess).
FAIL_LIMIT = 5
FAIL_LIMIT_ALL = 200
FAIL_WINDOW_S = 60
REQUEST_S = 30 * 60            # how long a request (or its answer) waits
REQUESTS_PER_IP, REQUESTS_MAX = 3, 20


class PairError(Exception):
    pass


def clean_name(name: str) -> str:
    """A computer's name as this node keeps it: its own name, lowercased, other characters as -."""
    n = re.sub(r"[^a-z0-9_.-]+", "-", (name or "").strip().lower()).strip("-.")[:32]
    return n or "computer"


def check_name(name: str) -> str:
    if not NAME_RE.match(name or ""):
        raise PairError(f"bad name '{name}' (lowercase letters, digits, _ . -; up to 32)")
    return name


@dataclass
class Code:
    secret: str
    test: bool
    control: bool
    created: float
    by: str
    expires: float = 0.0

    def to_dict(self) -> dict:
        return {"test": self.test, "control": self.control, "created": self.created, "expires": self.expires,
                "by": self.by}


@dataclass
class Request:
    id: str                    # short: allow <id>, deny <id>
    secret: str                # the requester's, to poll for the answer
    name: str                  # the name it asked under
    device: str
    pem: str
    fp: str
    ip: str
    created: float
    code: str
    state: str = "pending"     # pending | allowed | denied
    test: bool = False
    control: bool = False
    by: str = ""

    def to_dict(self) -> dict:
        return {"id": self.id, "name": self.name, "device": self.device, "ip": self.ip, "created": self.created,
                "code": self.code, "state": self.state, "fingerprint": self.fp, "test": self.test,
                "control": self.control, "by": self.by}


@dataclass
class Paired:
    path: Path
    clock: callable = time.time
    data: dict = field(default_factory=dict)
    codes: dict[str, Code] = field(default_factory=dict)
    fails: list[tuple[float, str]] = field(default_factory=list)     # (when, from which address)
    requests: dict[str, Request] = field(default_factory=dict)

    def __post_init__(self):
        try:
            self.data = json.loads(self.path.read_text())
        except (OSError, ValueError):
            self.data = {}
        self.data.setdefault("computers", {})

    # ---- storage ---------------------------------------------------------------------------
    def save(self) -> None:
        tmp = self.path.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump(self.data, f, indent=2)
        os.replace(tmp, self.path)

    # ---- queries ---------------------------------------------------------------------------
    @property
    def computers(self) -> dict[str, dict]:
        return self.data["computers"]

    def trusted_pems(self) -> list[str]:
        return [c["pem"] for c in self.computers.values()]

    def by_fp(self, fp: str) -> dict | None:
        return self.computers.get(fp)

    def by_name(self, name: str) -> tuple[str, dict]:
        for fp, c in self.computers.items():
            if c["name"] == name:
                return fp, c
        raise PairError(f"no paired computer {name}")

    def free_name(self, want: str, fp: str = "") -> str:
        """want, or want-2, want-3...: a name no other paired computer has."""
        base = clean_name(want)
        taken = {c["name"] for f, c in self.computers.items() if f != fp}
        name, n = base, 2
        while name in taken:
            name, n = f"{base[:29]}-{n}", n + 1
        return name

    def listing(self) -> list[dict]:
        return [{"name": c["name"], "fingerprint": fp, "test": bool(c.get("test")), "control": bool(c.get("control")),
                 "added": c.get("added"), "how": c.get("how", ""), "by": c.get("by", ""), "device": c.get("device", ""),
                 "limits": dict(c.get("limits") or {})}
                for fp, c in sorted(self.computers.items(), key=lambda kv: kv[1]["name"])]

    # ---- changes ---------------------------------------------------------------------------
    def add(self, name: str, pem: str, *, test: bool = True, control: bool = False, how: str = "", by: str = "",
            device: str = "") -> dict:
        """Pairs a computer (or changes an already paired one's access). Its row."""
        try:
            identity.load_cert(pem)
        except ValueError as e:
            raise PairError(f"not a certificate: {e}") from None
        fp = identity.fingerprint_pem(pem)
        old = self.computers.get(fp)
        row = {"name": old["name"] if old else self.free_name(name or device, fp), "pem": pem,
               "test": bool(test or control), "control": bool(control),
               "added": old.get("added") if old else self.clock(), "how": old.get("how", how) if old else how,
               "by": old.get("by", by) if old else by, "device": (device or (old or {}).get("device", ""))[:64]}
        self.computers[fp] = row
        self.save()
        return {"fingerprint": fp, **{k: v for k, v in row.items() if k != "pem"}}

    def set_limits(self, name: str, limits: dict) -> dict:
        """A paired computer's own limits: {vms, kept, kept_gb}, a number each, None for the
        node's default again. Keys left out stay as they are."""
        fp, c = self.by_name(name)
        mine = dict(c.get("limits") or {})
        for k, v in limits.items():
            if k not in LIMITS:
                raise PairError(f"no limit {k} (vms, kept, kept_gb)")
            if v is None or v == "":
                mine.pop(k, None)
                continue
            low, high, kind = LIMITS[k]
            try:
                x = kind(float(v))
            except (TypeError, ValueError):
                raise PairError(f"{k}: a number") from None
            if not low <= x <= high:
                raise PairError(f"{k}: from {low} to {high}")
            mine[k] = x
        if mine:
            c["limits"] = mine
        else:
            c.pop("limits", None)
        self.save()
        return {"fingerprint": fp, **{k: v for k, v in c.items() if k != "pem"}}

    def set_access(self, name: str, *, test: bool | None = None, control: bool | None = None,
                   rename: str | None = None) -> dict:
        """Test and control: control turned on turns test on; test turned off turns control off."""
        fp, c = self.by_name(name)
        if control is not None:
            c["control"] = bool(control)
            if control:
                c["test"] = True
        if test is not None:
            c["test"] = bool(test)
            if not test:
                c["control"] = False
        if rename and rename != c["name"]:
            check_name(rename)
            if any(o["name"] == rename for f, o in self.computers.items() if f != fp):
                raise PairError(f"another paired computer is called {rename}")
            c["name"] = rename
        self.save()
        return {"fingerprint": fp, **{k: v for k, v in c.items() if k != "pem"}}

    def remove(self, name: str) -> str:
        """Unpairs a computer; its fingerprint (whose connections are to close)."""
        fp, _ = self.by_name(name)
        del self.computers[fp]
        self.save()
        return fp

    # ---- pairing codes ---------------------------------------------------------------------
    def new_code(self, *, control: bool, by: str, valid_s: int = CODE_S) -> Code:
        now = self.clock()
        c = Code(secret=secrets.token_urlsafe(32), test=True, control=control, created=now, by=by, expires=now + valid_s)
        self.codes[c.secret] = c
        return c

    def pending_codes(self) -> list[Code]:
        now = self.clock()
        for s, c in list(self.codes.items()):
            if c.expires <= now:
                del self.codes[s]
        return list(self.codes.values())

    def redeem(self, secret: str, pem: str, name: str = "", device: str = "", ip: str = "") -> dict:
        """Spends a code's secret on a certificate: paired at once. Rate-limited: past FAIL_LIMIT
        wrong secrets a minute from `ip` (or FAIL_LIMIT_ALL from everyone), every attempt from it
        is refused until the window passes."""
        now = self.clock()
        self.fails = [(t, a) for t, a in self.fails if now - t < FAIL_WINDOW_S]
        if sum(1 for _, a in self.fails if a == ip) >= FAIL_LIMIT or len(self.fails) >= FAIL_LIMIT_ALL:
            raise PairError("too many attempts; try again in a minute")
        self.pending_codes()
        code = None
        for s, cand in self.codes.items():
            if secrets.compare_digest(s.encode(), (secret or "").encode()):
                code = cand
        if code is None:
            self.fails.append((now, ip))
            raise PairError("invalid or expired pairing code")
        del self.codes[code.secret]
        return self.add(name, pem, test=code.test, control=code.control, how="code", by=code.by, device=device)

    # ---- pairing requests ------------------------------------------------------------------
    def live_requests(self) -> list[Request]:
        """Requests still waiting (for an answer, or for their requester to collect it)."""
        now = self.clock()
        for k, r in list(self.requests.items()):
            if now - r.created > REQUEST_S:
                del self.requests[k]
        return list(self.requests.values())

    def request(self, name: str, pem: str, device: str, ip: str, node_fp: str) -> Request:
        try:
            identity.load_cert(pem)
        except ValueError as e:
            raise PairError(f"not a certificate: {e}") from None
        fp = identity.fingerprint_pem(pem)
        if fp in self.computers:
            raise PairError(f"this computer is paired already, as {self.computers[fp]['name']}")
        live = [r for r in self.live_requests() if r.state == "pending"]
        if any(r.fp == fp for r in live):
            raise PairError("this computer has asked already; waiting for an answer")
        if sum(1 for r in live if r.ip == ip) >= REQUESTS_PER_IP or len(live) >= REQUESTS_MAX:
            raise PairError("too many requests waiting; try again later")
        r = Request(id=secrets.token_hex(3), secret=secrets.token_urlsafe(24), name=clean_name(name or device),
                    device=device[:64], pem=pem, fp=fp, ip=ip, created=self.clock(),
                    code=identity.verification_code(node_fp, fp))
        self.requests[r.secret] = r
        return r

    def find_request(self, rid: str) -> Request:
        for r in self.live_requests():
            if r.id == rid:
                return r
        raise PairError(f"no request {rid} (requests wait {REQUEST_S // 60} minutes)")

    def allow(self, rid: str, *, control: bool, by: str, name: str | None = None) -> tuple[Request, dict]:
        r = self.find_request(rid)
        if r.state != "pending":
            raise PairError(f"request {rid} was {r.state} already")
        row = self.add(check_name(name) if name else r.name, r.pem, test=True, control=control, how="request",
                       by=by, device=r.device)
        r.state, r.name, r.test, r.control, r.by = "allowed", row["name"], row["test"], row["control"], by
        return r, row

    def deny(self, rid: str, by: str) -> Request:
        r = self.find_request(rid)
        if r.state == "pending":
            r.state, r.by = "denied", by
        return r

    def answer(self, secret: str) -> Request | None:
        """The requester's poll: its request, by the secret only it has."""
        self.live_requests()
        for s, r in self.requests.items():
            if secrets.compare_digest(s.encode(), (secret or "").encode()):
                return r
        return None
