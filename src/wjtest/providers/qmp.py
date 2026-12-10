#!/usr/bin/env python3
"""Minimal QMP client for wjtest: screenshots, powering a VM down, the Windows install.

  qmp.py <socket> screendump <file.png>
  qmp.py <socket> powerdown
  qmp.py <socket> quit
  qmp.py <socket> status
  qmp.py <socket> sendkey <key>       a QEMU key name: ret, spc, esc, ...
"""

import json
import socket
import sys

try:                                  # within wjtest: a socket path too long goes by a short link
    from wjtest.util import short_sock
except ImportError:                   # run on its own
    short_sock = str


def connect(sock_path: str, timeout: float = 30) -> socket.socket:
    """QMP at `sock_path`: its Unix socket, or (TCP, as on Windows) the address the file there
    holds ({"tcp": "127.0.0.1:<port>"}, written by wjtest: util.write_endpoint)."""
    import os
    if os.path.isfile(sock_path):
        with open(sock_path) as f:
            host, _, port = json.load(f)["tcp"].rpartition(":")
        return socket.create_connection((host, int(port)), timeout)
    s = socket.socket(socket.AF_UNIX)
    s.settimeout(timeout)
    s.connect(short_sock(sock_path))
    return s


def command(sock_path: str, execute: str, arguments: dict | None = None, timeout: float = 30) -> dict:
    s = connect(sock_path, timeout)
    f = s.makefile("rw")

    def read() -> dict:
        while True:
            line = f.readline()
            if not line:
                raise ConnectionError("QMP connection closed")
            msg = json.loads(line)
            if "event" not in msg:
                return msg

    read()  # greeting
    f.write(json.dumps({"execute": "qmp_capabilities"}) + "\n")
    f.flush()
    read()
    msg = {"execute": execute}
    if arguments:
        msg["arguments"] = arguments
    f.write(json.dumps(msg) + "\n")
    f.flush()
    try:
        reply = read()
    except ConnectionError:
        reply = {"return": {}}  # quit closes the connection
    s.close()
    if "error" in reply:
        raise RuntimeError(reply["error"].get("desc", str(reply["error"])))
    return reply.get("return", {})


def main() -> int:
    if len(sys.argv) < 3:
        print(__doc__, file=sys.stderr)
        return 2
    sock, action = sys.argv[1], sys.argv[2]
    try:
        if action == "screendump":
            command(sock, "screendump", {"filename": sys.argv[3], "format": "png"})
        elif action == "powerdown":
            command(sock, "system_powerdown")
        elif action == "quit":
            command(sock, "quit")
        elif action == "sendkey":
            command(sock, "send-key", {"keys": [{"type": "qcode", "data": sys.argv[3]}]})
        elif action == "status":
            print(command(sock, "query-status").get("status", "unknown"))
        else:
            print(f"unknown action {action}", file=sys.stderr)
            return 2
    except (OSError, RuntimeError) as e:
        print(f"qmp: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
