"""The dev box's side of remote nodes: the local daemon is the
only thing that talks to a node. It forwards /api/v1/nodes/<node>/<path> to the node's
/api/v1/<path> over mutual TLS with its own certificate, WebSockets included (holds, the
SSH relay, VNC, events, job logs), and it renews the leases it took there (heartbeats) while the dev box is up.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import secrets
import socket
import ssl
import time

import aiohttp
from aiohttp import WSMsgType, web

from .. import __version__
from ..sharing import identity, nodes
from .. import agents, ui, util

API = "/api/v1"
API_VERSION = 1
HEARTBEAT_S = 30
INFO_TTL_S = 600
CONNECT_S = 5          # how long a connection to a node may take (TCP's; not its answers)
WAITING_TTL_S = 5      # how long the nodes' requests to pair are kept (waiting())
WAITING_ASK_S = 5      # how long each node may take to say them
RECHECK_S = 10         # how often a node that couldn't be reached is tried again, in the background
# Node responses whose headers are passed on as they are.
PASS_HEADERS = ("Content-Type", "Cache-Control", "Content-Disposition", "Content-Length", "X-File-Size", "X-Wjtest-Code")


def version_tuple(v: str) -> tuple[int, ...]:
    out = []
    for part in v.split("."):
        digits = "".join(ch for ch in part if ch.isdigit())
        out.append(int(digits or 0))
    return tuple(out)


def check_version(info: dict) -> None:
    """The node's API version must be ours; it says the oldest client it serves."""
    api = info.get("api")
    if api is None:
        raise NodeError(f"the node runs wjtest {info.get('version', '?')}, which has no remote API; "
                        "update wjtest on the node")
    if api != API_VERSION:
        raise NodeError(f"the node speaks API v{api}, this wjtest v{API_VERSION}: update wjtest "
                        + ("here" if api > API_VERSION else "on the node"))
    want = info.get("min_client") or "0"
    if version_tuple(__version__) < version_tuple(want):
        raise NodeError(f"the node needs wjtest {want} or later here (this is {__version__}): update wjtest")


class NodeError(Exception):
    """A node that can't be used (shown to the client as 502)."""


def explain(node: str, e: BaseException) -> str:
    """Connection errors in words: with TLS 1.3 a refused client certificate shows up as the
    connection closing right after the handshake."""
    if isinstance(e, NodeError):
        return f"{node}: {e}"
    # Before OSError: TimeoutError (aiohttp's timeouts included) is one, with no text of its own.
    if isinstance(e, aiohttp.ConnectionTimeoutError):
        return f"{node}: can't connect (no answer within {CONNECT_S} s)"
    if isinstance(e, TimeoutError):
        return f"{node}: no answer (timeout)"
    if isinstance(e, aiohttp.ClientConnectorCertificateError | ssl.SSLCertVerificationError):
        return (f"{node}: the node's certificate is not the pinned one. If it ran `wjtest cert rotate`, "
                f"remove and add the node again; otherwise something is in between")
    if isinstance(e, aiohttp.ServerDisconnectedError | aiohttp.ClientOSError | ConnectionResetError
                  | aiohttp.ClientPayloadError):
        return (f"{node}: the node closed the connection. This computer may not be paired there (any more): "
                f"pair again (wjtest pair <host>)")
    if isinstance(e, aiohttp.ClientConnectorError | OSError):
        return f"{node}: can't connect ({str(e) or type(e).__name__})"
    return f"{node}: {type(e).__name__}: {e}"



def _params(request) -> list[tuple[str, str]]:
    """A forwarded request's query, without the UI's ticket (this daemon's, used up here)."""
    return [(k, v) for k, v in request.query.items() if k != "ticket"]

class Remotes:
    def __init__(self, daemon):
        self.d = daemon
        self.layout = daemon.layout
        self.sessions: dict[str, aiohttp.ClientSession] = {}
        self.checked: dict[str, dict] = {}
        self.checked_at: dict[str, float] = {}     # when each was (asked again after INFO_TTL_S)
        # Nodes that couldn't be reached: {node: why}. Requests to one get the reason at once
        # until it answers again (watching() tries it every RECHECK_S); those that come while
        # its /info is being asked wait for that one question. Kept across restarts, so the
        # first pages after one don't wait on a node that was down (watching() asks it first).
        self.down: dict[str, str] = {k: str(v) for k, v in (daemon.store.get("remote_down", {}) or {}).items()}
        self.asking: dict[str, asyncio.Future] = {}
        # Requests to pair waiting on the nodes it has control of (waiting()): {node: [request]},
        # and when they were asked; one asking at a time.
        self._waiting: dict[str, list[dict]] = {}
        self._waiting_at = 0.0
        self._waiting_lock = asyncio.Lock()
        # Leases taken on nodes through this daemon: {node: [lease id]} (heartbeats).
        self.leases: dict[str, list[str]] = {k: list(v) for k, v in daemon.store.get("remote_leases", {}).items()}

    # ---- sessions ------------------------------------------------------------------------
    def node(self, name: str) -> nodes.Node:
        n = nodes.get(name, self.layout)
        if not n:
            raise web.HTTPNotFound(text=f"no node {name} (wjtest node list)")
        return n

    def session(self, n: nodes.Node) -> aiohttp.ClientSession:
        s = self.sessions.get(n.name)
        if s is None or s.closed:
            ctx = self.d.identity.client_context(n.cert(self.layout))
            s = aiohttp.ClientSession(connector=aiohttp.TCPConnector(ssl=ctx, limit=0),
                                      timeout=aiohttp.ClientTimeout(total=None, sock_connect=CONNECT_S))
            self.sessions[n.name] = s
            self.checked.pop(n.name, None)
        return s

    def url(self, n: nodes.Node, tail: str) -> str:
        return f"https://{n.address}{API}/{tail.lstrip('/')}"

    async def info(self, n: nodes.Node, *, timeout: float = 15) -> dict:
        """The node's /info, version-checked; cached per session for INFO_TTL_S (a node updated
        since is checked again: its version may no longer suit this one)."""
        if n.name in self.checked and time.time() - self.checked_at.get(n.name, 0) < INFO_TTL_S:
            return self.checked[n.name]
        # One question at a time per node, in a task of its own: a request that goes away
        # doesn't end it for the others waiting on it.
        task = self.asking.get(n.name)
        if task is None:
            task = self.asking[n.name] = asyncio.ensure_future(self._ask_info(n, timeout))
            task.add_done_callback(lambda t, name=n.name: self._asked(name, t))
        return await asyncio.shield(task)

    def _asked(self, name: str, task: asyncio.Future) -> None:
        """A node's answer (or none) noted: down, or up again; open pages hear of a change
        (a "node" event: up or down) and draw it."""
        self.asking.pop(name, None)
        e = None if task.cancelled() else task.exception()
        was = name in self.down
        if e is None:
            self.down.pop(name, None)
            if was:
                self._save_down()
                self._said(name, "up")
        elif isinstance(e, TimeoutError | aiohttp.ClientConnectionError | OSError):
            self.down[name] = explain(name, e)
            if not was:
                self._save_down()
                self._said(name, "down", self.down[name])

    def _lost(self, name: str, e: BaseException) -> None:
        """A request that couldn't reach the node (no connection, not a slow answer): it's down
        now, its /info asked again only by watching(), so the next requests don't wait on it."""
        if not isinstance(e, aiohttp.ClientConnectorError | aiohttp.ConnectionTimeoutError):
            return
        self.checked.pop(name, None)
        if name not in self.down:
            self.down[name] = explain(name, e)
            self._save_down()
            self._said(name, "down", self.down[name])

    def _save_down(self) -> None:
        put = getattr(getattr(self.d, "store", None), "put", None)
        if put:
            with contextlib.suppress(Exception):
                put("remote_down", dict(self.down))

    def _said(self, name: str, event: str, why: str = "") -> None:
        emit = getattr(self.d, "_emit", None)
        if emit:
            with contextlib.suppress(Exception):
                emit("node", {"event": event, "name": name, **({"why": why} if why else {})})

    async def _ask_info(self, n: nodes.Node, timeout: float) -> dict:
        s = self.session(n)
        async with s.get(self.url(n, "info"), timeout=aiohttp.ClientTimeout(total=timeout, sock_connect=CONNECT_S)) as r:
            if r.status != 200:
                raise NodeError(f"/info: {r.status} {(await r.text())[:200]}")
            info = await r.json()
        check_version(info)
        self.checked[n.name] = info
        self.checked_at[n.name] = time.time()
        return info

    async def drop(self, name: str) -> None:
        s = self.sessions.pop(name, None)
        self.checked.pop(name, None)
        if self.down.pop(name, None) is not None:
            self._save_down()
        if s:
            await s.close()

    async def close(self) -> None:
        for name in list(self.sessions):
            await self.drop(name)

    # ---- adding a node ---------------------------------------------------------------------
    async def enrol(self, name: str | None, code: str) -> dict:
        inv = identity.read_invite(code)
        name = nodes.check_name(name or inv["n"])
        if nodes.get(name, self.layout):
            raise ui.Fatal(f"node {name} exists already (wjtest node rm {name} first)")
        host, _ = identity.split_address(inv["a"])
        enrol_at = identity.join_address(host, int(inv["e"]))
        body = {"secret": inv["s"], "cert": self.d.identity.pem, "name": self.d.node_name, "device": socket.gethostname()}
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30)) as s, \
                    s.post(f"https://{enrol_at}{API}/enrol", json=body,
                           ssl=aiohttp.Fingerprint(bytes.fromhex(inv["f"]))) as r:
                text = await r.text()
                if r.status != 200:
                    raise ui.Fatal(f"{name}: pairing refused: {text.strip()[:300]}")
                data = json.loads(text)
        except aiohttp.ServerFingerprintMismatch:
            raise ui.Fatal(f"{name}: the pairing port presented another certificate than the code names; "
                           "nothing was sent") from None
        except (TimeoutError, aiohttp.ClientError, OSError) as e:
            raise ui.Fatal(f"{name}: can't reach the pairing port {enrol_at} ({e}). A pairing code is valid "
                           "15 minutes, and the node takes it while its remote access is on") from None
        pem = data.get("cert", "")
        if identity.fingerprint_pem(pem) != inv["f"]:
            raise ui.Fatal(f"{name}: the node sent a certificate that isn't the code's")
        # The code's address: the one chosen on the node for its controllers, and the one that just
        # worked. The node's own idea of its address doesn't hold behind a port forward or NAT
        # (found by the lab of nodes).
        # With its port: a code naming a bare host means the main port's default.
        address = identity.join_address(*identity.split_address(inv["a"] or data.get("address", ""), 7311))
        n = nodes.Node(name=name, address=address, fingerprint=inv["f"], user=data.get("user", ""))
        nodes.save(n, pem, self.layout)
        return await self._added(n)

    # ---- pairing requests ---------------------------------------------------
    # Asked of a node's pairing port while its remote access is on; it's allowed there after
    # comparing the 6-digit code both sides show. Kept in state/node-requests.json until
    # answered, polled from the daemon's tick; allowed, the node is added as a code adds it.
    REQUESTS_FILE = "node-requests.json"

    def _requests(self) -> dict:
        try:
            return json.loads((self.layout.state / self.REQUESTS_FILE).read_text())
        except (OSError, ValueError):
            return {}

    def _save_requests(self, reqs: dict) -> None:
        f = self.layout.state / self.REQUESTS_FILE
        f.parent.mkdir(parents=True, exist_ok=True)
        tmp = f.with_name(f.name + ".tmp")
        tmp.write_text(json.dumps(reqs, indent=2) + "\n")
        tmp.chmod(0o600)
        tmp.replace(f)

    def requests(self) -> list[dict]:
        return [{k: v for k, v in r.items() if k not in ("secret", "cert")} for r in self._requests().values()]

    async def request(self, name: str | None, address: str, enrol_port: int = 7312, fingerprint: str = "") -> dict:
        """Asks a node to pair: sends this computer's certificate and its name. fingerprint (from
        a scan): the pairing port must present that certificate. A node that has this computer
        paired already says so, and it's added again at once."""
        host, port = identity.split_address(address, 7311)
        if not host:
            raise ui.Fatal("the node's address: host or host:port")
        enrol_at = identity.join_address(host, enrol_port)
        # "user": what nodes before pairing read for the name.
        me = self.d.node_name
        body = {"name": me, "user": me, "cert": self.d.identity.pem, "device": socket.gethostname()}
        try:
            # Nothing known about the node yet: its certificate comes back, and the verification
            # code (from both fingerprints) is what's compared there before allowing it.
            pin = aiohttp.Fingerprint(bytes.fromhex(identity.normalize_fp(fingerprint))) if fingerprint else False
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30)) as s, \
                    s.post(f"https://{enrol_at}{API}/enrol/request", json=body, ssl=pin) as r:
                text = await r.text()
                if r.status != 200:
                    raise ui.Fatal(f"{host}: the request was refused: {text.strip()[:300]}")
                data = json.loads(text)
        except aiohttp.ServerFingerprintMismatch:
            raise ui.Fatal(f"{host}: its pairing port presented another certificate than the scan found; "
                           "nothing was sent") from None
        except (TimeoutError, aiohttp.ClientError, OSError) as e:
            raise ui.Fatal(f"can't reach {enrol_at} ({e}). A computer takes requests to pair while it's visible "
                           "(its Lab, or wjtest share visible there)") from None
        pem = data.get("cert", "")
        fp = identity.fingerprint_pem(pem)
        if fp != data.get("fingerprint"):
            raise ui.Fatal(f"{host}: the node's answer doesn't match its certificate")
        same = next((m for m in nodes.all_nodes(self.layout) if m.fingerprint == fp), None)
        if same:
            raise ui.Fatal(f"{host} is a node here already, as {same.name}")
        name = nodes.check_name(name or data.get("node") or host.split(".")[0].lower())
        if nodes.get(name, self.layout):
            raise ui.Fatal(f"node {name} exists already (wjtest node rm {name} first)")
        code = identity.verification_code(fp, self.d.identity.fingerprint)
        if code != data.get("code"):
            raise ui.Fatal(f"{host}: the node computed another verification code: something between this computer and it "
                           "changes the connection; nothing was added")
        if data.get("paired"):
            # Paired there already (removed here only): added again; its first connection, over
            # mutual TLS, shows whether that's so.
            n = nodes.Node(name=name, address=identity.join_address(host, port), fingerprint=fp, user=data.get("user", ""))
            nodes.save(n, pem, self.layout)
            out = await self._added(n)
            return {"id": "", "name": name, "address": n.address, "fingerprint": fp, "code": code, "user": out["user"],
                    "state": "approved", "again": True, **({"warning": out["warning"]} if out.get("warning") else {})}
        local_id = secrets.token_hex(3)
        reqs = self._requests()
        reqs[local_id] = {"id": local_id, "name": name, "address": identity.join_address(host, port),
                          "enrol_at": enrol_at, "secret": data["secret"], "cert": pem, "fingerprint": fp,
                          "code": code, "user": me, "state": "pending", "asked": time.time(),
                          "expires": data.get("expires")}
        self._save_requests(reqs)
        return {k: v for k, v in reqs[local_id].items() if k not in ("secret", "cert")}

    def cancel_request(self, local_id: str) -> bool:
        reqs = self._requests()
        if reqs.pop(local_id, None) is None:
            return False
        self._save_requests(reqs)
        return True

    async def poll_requests(self) -> list[dict]:
        """Asks each node with a request pending for the answer; allowed: the node is added."""
        reqs = self._requests()
        if not any(r["state"] == "pending" for r in reqs.values()):
            return []
        changed, done = False, []
        for r in list(reqs.values()):
            if r["state"] != "pending":
                continue
            if r.get("expires") and time.time() > r["expires"] + 60:
                r["state"], r["error"], changed = "expired", "no answer in time", True
                continue
            try:
                async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as s, \
                        s.get(f"https://{r['enrol_at']}{API}/enrol/request/{r['secret']}",
                              ssl=aiohttp.Fingerprint(bytes.fromhex(r["fingerprint"]))) as resp:
                    if resp.status == 404:
                        r["state"], r["error"], changed = "expired", (await resp.text()).strip()[:200], True
                        continue
                    if resp.status != 200:
                        continue
                    data = await resp.json()
            except (TimeoutError, aiohttp.ClientError, OSError, ValueError):
                continue                               # not reachable now: next tick
            if data.get("state") == "pending":
                continue
            changed = True
            if data.get("state") == "denied":
                r["state"] = "denied"
                continue
            n = nodes.Node(name=r["name"], address=r["address"], fingerprint=r["fingerprint"], user=data.get("user", ""))
            nodes.save(n, r["cert"], self.layout)
            out = await self._added(n)
            r["state"], r["user"] = "approved", data.get("user", r["user"])
            done.append(out)
        if changed:
            # Answered ones stay a day, for the UI to show what happened.
            for lid, r in list(reqs.items()):
                if r["state"] != "pending" and time.time() - r.get("asked", 0) > 86400:
                    del reqs[lid]
            self._save_requests(reqs)
        return done

    async def _added(self, n: nodes.Node) -> dict:
        out = {"name": n.name, "address": n.address, "fingerprint": n.fingerprint, "user": n.user}
        await self.drop(n.name)
        try:
            info = await self.info(n)
        except Exception as e:  # noqa: BLE001 - reported, the node stays added
            out["warning"] = explain(n.name, e)
            return out
        out["info"] = info
        if info.get("you") and info["you"] != n.user:
            n.user = info["you"]
            nodes.save(n, n.cert(self.layout), self.layout)
            out["user"] = n.user
        return out

    async def remove(self, name: str) -> bool:
        await self.drop(name)
        self.leases.pop(name, None)
        self._save_leases()
        return nodes.remove(name, self.layout)

    async def status(self, n: nodes.Node) -> dict:
        row = {"name": n.name, "address": n.address, "fingerprint": n.fingerprint, "user": n.user,
               "added": n.added, "color": n.color, "leases": len(self.leases.get(n.name, []))}
        # What it lets this computer do: test, control; neither is paused. A node that's down
        # says so at once: watching() asks it again, and an event says when it's back.
        if why := self.down.get(n.name):
            row.update(ok=False, error=why)
            return row
        try:
            self.checked.pop(n.name, None)
            info = await self.info(n, timeout=5)
            row.update(ok=True, version=info.get("version"), code=info.get("code") or "", node=info.get("node"),
                       capacity_mb=info.get("capacity_mb"), used_mb=info.get("used_mb"),
                       **{k: info.get(k) for k in ("leases_mb", "containers_mb", "devices_mb", "free_mb", "total_mb", "rss_mb")}, admin=info.get("admin"),
                       control=bool(info.get("control", info.get("admin"))), test=bool(info.get("test", True)),
                       wsl=info.get("wsl") or 0)
        except Exception as e:  # noqa: BLE001
            row.update(ok=False, error=explain(n.name, e))
        return row

    async def waiting(self) -> dict[str, list[dict]]:
        """Requests to pair waiting on the nodes this computer has control of, {node: [request]}
        (those with none left out): every node asked at once, WAITING_ASK_S at most each, the
        answer kept for WAITING_TTL_S, so the Lab costs one request here however many nodes
        there are. A node that's down, or answers nothing, has none."""
        async with self._waiting_lock:
            if time.time() - self._waiting_at < WAITING_TTL_S:
                return self._waiting

            async def one(n: nodes.Node) -> tuple[str, list[dict]]:
                if n.name in self.down:
                    return n.name, []
                try:
                    info = await self.info(n, timeout=WAITING_ASK_S)
                    if not info.get("control", info.get("admin")):
                        return n.name, []
                    async with self.session(n).get(self.url(n, "paired"), timeout=aiohttp.ClientTimeout(total=WAITING_ASK_S)) as r:
                        return n.name, ((await r.json()).get("requests") or []) if r.status == 200 else []
                except Exception:  # noqa: BLE001 - a node that can't say has none to show
                    return n.name, []
            out = await asyncio.gather(*(one(n) for n in nodes.all_nodes(self.layout)))
            self._waiting = {name: reqs for name, reqs in out if reqs}
            self._waiting_at = time.time()
            return self._waiting

    def waiting_changed(self) -> None:
        """A request answered from here: the next waiting() asks again."""
        self._waiting_at = 0.0

    # ---- forwarding ------------------------------------------------------------------------
    async def forward(self, request: web.Request, name: str, tail: str) -> web.StreamResponse:
        n = self.node(name)
        if why := self.down.get(name):
            raise web.HTTPBadGateway(text=why)
        try:
            await self.info(n)
        except Exception as e:  # noqa: BLE001
            raise web.HTTPBadGateway(text=explain(name, e)) from None
        if request.headers.get("Upgrade", "").lower() == "websocket":
            return await self._forward_ws(request, n, tail)
        return await self._forward_http(request, n, tail)

    async def _forward_http(self, request: web.Request, n: nodes.Node, tail: str) -> web.StreamResponse:
        # Bytes (an image pushed in pieces of tens of MB) go on as they come, never whole in
        # memory here, nor held to the app's 1 MB limit on bodies; JSON is read first.
        stream = request.can_read_body and request.content_type == "application/octet-stream"
        body = request.content if stream else await request.read() if request.can_read_body else None
        if request.method != "GET" and tail.startswith("paired"):
            self.waiting_changed()                  # a request allowed or denied there, a pairing changed
        new_lease = request.method == "POST" and tail.strip("/") == "leases"
        if new_lease:
            # The node gets no local environment, and this daemon renews the lease.
            data = json.loads(body or b"{}")
            data.pop("env", None)
            data["heartbeat"] = True
            body = json.dumps(data).encode()
        headers = {"Content-Type": request.headers.get("Content-Type", "application/json")} if stream or body else {}
        # Which terminal or tab here, project, command: the node groups this client's jobs.
        for k in ("X-Wjtest-Origin", "X-Wjtest-Project", "X-Wjtest-Command", "X-Wjtest-Quiet", "X-Wjtest-Agent"):
            if request.headers.get(k):
                headers[k] = request.headers[k]
        agent = request.headers.get("X-Wjtest-Agent", "")
        if agent:
            headers[agents.ALLOWED_HEADER] = agents.given_header(self.layout)   # what it may do there: what it may here
        s = self.session(n)
        try:
            r = await s.request(request.method, self.url(n, tail), params=_params(request), data=body, headers=headers)
        except (TimeoutError, aiohttp.ClientError, OSError) as e:
            self._lost(n.name, e)
            raise web.HTTPBadGateway(text=explain(n.name, e)) from None
        try:
            if agent and r.status == 403 and r.headers.get("X-Wjtest-Perm"):
                return self._ask_here(agent, n.name, r)
            if new_lease and r.status == 200:
                raw = await r.read()
                with contextlib.suppress(ValueError, KeyError):
                    self.track(n.name, json.loads(raw)["id"])
                return web.Response(status=r.status, body=raw, headers=self._headers(r))
            if request.method == "DELETE" and r.status == 200 and tail.startswith("leases/"):
                self.untrack(n.name, tail.split("/")[1])
            resp = web.StreamResponse(status=r.status, headers=self._headers(r))
            await resp.prepare(request)
            async for chunk in r.content.iter_any():
                await resp.write(chunk)
            await resp.write_eof()
            return resp
        finally:
            r.release()

    def _ask_here(self, agent: str, node: str, r: aiohttp.ClientResponse) -> web.Response:
        """A node with this computer as its controller refused one of its agents: asked here, as
        if this computer had refused it (the user answers here; that covers the node too)."""
        import urllib.parse
        perm, why = r.headers["X-Wjtest-Perm"], urllib.parse.unquote(r.headers.get("X-Wjtest-Why", ""))
        e = agents.refuse(agent, perm, f"on {node}: {why or perm}", self.layout)
        return web.Response(status=403, text=str(e), headers={"X-Wjtest-Code": "refused"})

    @staticmethod
    def _headers(r: aiohttp.ClientResponse) -> dict:
        return {k: r.headers[k] for k in PASS_HEADERS if k in r.headers}

    async def _forward_ws(self, request: web.Request, n: nodes.Node, tail: str) -> web.StreamResponse:
        protocols = [p.strip() for p in request.headers.get("Sec-WebSocket-Protocol", "").split(",") if p.strip()]
        s = self.session(n)
        try:
            remote = await s.ws_connect(self.url(n, tail), params=_params(request), protocols=protocols,
                                        max_msg_size=0, autoping=True, heartbeat=30,
                                        headers={**{k: request.headers[k] for k in ("X-Wjtest-Origin", "X-Wjtest-Agent")
                                                    if request.headers.get(k)},
                                                 **({agents.ALLOWED_HEADER: agents.given_header(self.layout)}
                                                    if request.headers.get("X-Wjtest-Agent") else {})})
        except aiohttp.WSServerHandshakeError as e:
            raise _status(e.status, e.message) from None
        except (TimeoutError, aiohttp.ClientError, OSError) as e:
            self._lost(n.name, e)
            raise web.HTTPBadGateway(text=explain(n.name, e)) from None
        ws = web.WebSocketResponse(protocols=protocols, max_msg_size=0, heartbeat=30)
        await ws.prepare(request)
        await splice(ws, remote)
        return ws

    # ---- heartbeats ------------------------------------------------------------------------
    def track(self, node: str, lid: str) -> None:
        lst = self.leases.setdefault(node, [])
        if lid not in lst:
            lst.append(lid)
            self._save_leases()

    def untrack(self, node: str, lid: str) -> None:
        lst = self.leases.get(node, [])
        if lid in lst:
            lst.remove(lid)
            self._save_leases()
        self.d.networks.left(node, lid)

    def _save_leases(self) -> None:
        self.d.store.put("remote_leases", {k: v for k, v in self.leases.items() if v})

    async def beat(self) -> None:
        """Renews each lease this daemon took on a node once; forgets the ended ones. A node
        that doesn't answer keeps them for its grace period (10 min)."""
        todo = []
        for name, lids in list(self.leases.items()):
            n = nodes.get(name, self.layout)
            if not n:
                self.leases.pop(name, None)
                self._save_leases()
                continue
            todo.append(self._beat_node(n, list(lids)))
        # Every node at once: one that doesn't answer never holds up another's heartbeats (its
        # leases there would end after their grace period while it timed out, lease by lease).
        await asyncio.gather(*todo, return_exceptions=True)

    async def _beat_node(self, n: nodes.Node, lids: list[str]) -> None:
        for lid in lids:
            try:
                s = self.session(n)
                async with s.post(self.url(n, f"leases/{lid}/heartbeat"),
                                  timeout=aiohttp.ClientTimeout(total=15)) as r:
                    if r.status in (403, 404):
                        self.untrack(n.name, lid)
                    elif r.status == 200 and (await r.json()).get("state") == "released":
                        self.untrack(n.name, lid)
            except (TimeoutError, aiohttp.ClientConnectionError, OSError):
                return             # unreachable: its other leases wait for the next round too
            except Exception:  # noqa: BLE001 - one lease's odd answer: the others still go
                continue

    async def probe(self, n: nodes.Node) -> None:
        """The node's /info asked afresh: down, or up again, as it answers (_asked)."""
        self.checked.pop(n.name, None)
        with contextlib.suppress(Exception):
            await self.info(n, timeout=CONNECT_S + 5)

    async def watching(self) -> None:
        """Every node asked once at the start, so a page's first requests already know which
        are down; then the ones down, every RECHECK_S, so no request waits on one."""
        with contextlib.suppress(Exception):
            await asyncio.gather(*(self.probe(n) for n in nodes.all_nodes(self.layout)))
        while not self.d.stopping.is_set():
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self.d.stopping.wait(), RECHECK_S)
            with contextlib.suppress(Exception):
                down = [n for n in nodes.all_nodes(self.layout) if n.name in self.down]
                await asyncio.gather(*(self.probe(n) for n in down))

    async def heartbeats(self) -> None:
        while not self.d.stopping.is_set():
            await self.beat()
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self.d.stopping.wait(), HEARTBEAT_S)


def _status(status: int, text: str) -> web.HTTPException:
    cls = {400: web.HTTPBadRequest, 403: web.HTTPForbidden, 404: web.HTTPNotFound,
           409: web.HTTPConflict}.get(status, web.HTTPBadGateway)
    return cls(text=text or f"the node answered {status}")


async def splice(a: web.WebSocketResponse, b: aiohttp.ClientWebSocketResponse) -> None:
    """Passes messages both ways until either side closes, then closes the other. aiohttp
    cancels the handler when its client goes away: the other side is closed regardless, so a
    hold on the node ends when the CLI's connection here does."""
    async def one(src, dst):
        with contextlib.suppress(Exception):
            async for msg in src:
                if msg.type == WSMsgType.TEXT:
                    await dst.send_str(msg.data)
                elif msg.type == WSMsgType.BINARY:
                    await dst.send_bytes(msg.data)
                else:
                    break

    async def close_both():
        with contextlib.suppress(Exception):
            await b.close()
        with contextlib.suppress(Exception):
            await a.close()

    tasks = [asyncio.ensure_future(one(a, b)), asyncio.ensure_future(one(b, a))]
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for t in tasks:
            t.cancel()
        await asyncio.shield(util.background(close_both()))
