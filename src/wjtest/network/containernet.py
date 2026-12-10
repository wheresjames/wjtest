"""A test container's network, watched from here while `wjtest test` runs it, as a VM's is
by wjtestd (netwatch.py): what it sent and got back, and which of its processes did.

- Its packets: a second container sharing its network (`--network container:<it>`, root with
  NET_RAW) runs the agent's netcap.py, writing pcap to a file here (netwatch.ContainerCapture),
  which a netwatch.Watcher reads.
- Which process: the agent's netprocs.py in the container, as the session's user, samples its
  processes' sockets (netwatch.ProcLog, container=True).
- The checks reach the watch as a VM's reach wjtestd's: the agent's net.py asks
  /net/mark, /net?since= and /net/ranges, here on a Unix socket in a folder mounted at
  /run/wjtest-net (WJTEST_NET_SOCKET), so each check's own network use is in results.json and
  a check can look at what happened since a mark.

The session waits for /run/wjtest-net/ready (WJTEST_NET_WAIT) before it builds anything, so
the capture sees everything from the start. After the session, network.json gets the whole
run's activity and the [network] verdict, as a VM's check does.
"""

from __future__ import annotations

import contextlib
import http.server
import json
import shutil
import socketserver
import subprocess
import tempfile
import threading
import time
import urllib.parse
from pathlib import Path

from . import netwatch

MOUNT = "/run/wjtest-net"


class _Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True


class Watch:
    def __init__(self, engine: str, container: str, image: str, bundle: Path, allowed: bool):
        self.engine, self.container, self.image, self.bundle, self.allowed = engine, container, image, bundle, allowed
        self.folder = Path(tempfile.mkdtemp(prefix="wjtest-net-"))
        self.folder.chmod(0o755)
        self.watcher: netwatch.Watcher | None = None
        self.capture: netwatch.ContainerCapture | None = None
        self.error = ""
        self._server: _Server | None = None

    # ---- the container's side -----------------------------------------------------------------

    def run_args(self) -> list[str]:
        """What the watched container starts with: the folder, and where to find it."""
        return ["-v", f"{self.folder}:{MOUNT}", "-e", f"WJTEST_NET_WAIT={MOUNT}/ready",
                "-e", f"WJTEST_NET_SOCKET={MOUNT}/net.sock"]

    def serve(self) -> None:
        """The /net endpoint, on the socket: before the container starts."""
        watch = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *_a):
                pass

            def address_string(self):
                return "container"

            def _send(self, code: int, obj) -> None:
                body = json.dumps(obj).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self):
                n = int(self.headers.get("Content-Length") or 0)
                if n:
                    self.rfile.read(n)
                w = watch.watcher
                if urllib.parse.urlparse(self.path).path != "/net/mark" or w is None:
                    return self._send(404, {"error": "not watched"})
                self._send(200, {"mark": w.mark(), "network": watch.allowed})

            def do_GET(self):
                u = urllib.parse.urlparse(self.path)
                q = urllib.parse.parse_qs(u.query)
                w = watch.watcher
                if w is None:
                    return self._send(404, {"error": "not watched"})
                try:
                    if u.path == "/net":
                        return self._send(200, {**w.summary(q.get("since", [None])[0]), "network": watch.allowed})
                    if u.path == "/net/ranges":
                        pairs = [tuple(p.split(":", 1)) for p in (q.get("marks", [""])[0]).split(",") if ":" in p][:200]
                        return self._send(200, w.ranges(pairs))
                except KeyError:
                    return self._send(404, {"error": "no such mark"})
                self._send(404, {"error": "no such path"})

        self._server = _Server(str(self.folder / "net.sock"), Handler)
        (self.folder / "net.sock").chmod(0o777)
        threading.Thread(target=self._server.serve_forever, daemon=True, name="containernet").start()

    def start(self, timeout: float = 30) -> bool:
        """Once the container runs: the capture, the process sampling, then `ready`. False (and
        `error`) when it can't watch; the session goes on unwatched."""
        try:
            end = time.time() + timeout
            while time.time() < end:
                r = subprocess.run([self.engine, "inspect", "-f", "{{.State.Running}}", self.container],
                                   capture_output=True, text=True)
                if r.stdout.strip() == "true":
                    break
                time.sleep(0.2)
            else:
                raise RuntimeError("the container didn't start")
            net = netwatch.container_net(self.engine, self.container)
            self.capture = netwatch.ContainerCapture(self.engine, self.container, self.image, self.bundle)
            proclog = netwatch.ProcLog(lambda cmd: [self.engine, "exec", "-i", self.container, "sh", "-c", cmd],
                                       container=True)
            self.watcher = netwatch.Watcher(self.capture, self.folder / "pcap", None, (), idle=None,
                                            proclog=proclog, net=net)
            self.watcher.start()
            return True
        except Exception as e:  # noqa: BLE001 - said, and the session runs unwatched
            self.error = str(e)
            return False
        finally:
            (self.folder / "ready").touch()

    def finish(self) -> dict | None:
        """After the session: everything it did on the network (None when it wasn't watched)."""
        w = self.watcher
        if w is None:
            return None
        with contextlib.suppress(Exception):
            w.flush()
        pl = w.proclog
        if pl:
            pl.stop()
            if pl.ran:                       # it sampled the whole session: it ended with it
                pl.state, pl.error = "running", ""
        try:
            act = w.summary()
        except Exception as e:  # noqa: BLE001
            self.error = str(e)
            return None
        act["network"] = self.allowed
        return act

    def stop(self) -> None:
        if self.watcher:
            self.watcher.stop(wait=20)           # a rotation under way: its new capture, there to remove
        if self.capture:
            self.capture.remove_all()
        if self._server:
            self._server.shutdown()
            self._server.server_close()
        shutil.rmtree(self.folder, ignore_errors=True)
