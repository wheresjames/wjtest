"""A shop that goes on taking orders while its database is away.

    python3 shop.py serve                          an instance: http on port 8000
    python3 shop.py order N                        N orders to the instance on this node
    python3 shop.py status [--db ok|down] [--orders N] [--waiting N]
                                                   what that instance sees; fails when it is not that

An order is stored as an entry in a set of the database (Valkey), under an id of its own, so storing
it twice makes no difference. One that cannot be stored waits in the instance and is stored once
the database answers again."""

import json
import os
import socket
import sys
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

DB = (os.environ.get("DB_HOST", "db"), 6379)
NODE = os.environ.get("WJTEST_NODE_NAME") or socket.gethostname()
PORT = 8000

lock = threading.Lock()
waiting = []
taken = 0
db_up = None


def db(*words):
    """One command to the database, over a connection of its own: a number, or an OSError."""
    with socket.create_connection(DB, timeout=1) as s:
        s.sendall(b"*%d\r\n" % len(words) + b"".join(b"$%d\r\n%s\r\n" % (len(w), w) for w in (str(w).encode() for w in words)))
        reply = s.makefile("rb").readline().decode().strip()
    if not reply.startswith(":"):
        raise OSError(f"the database says {reply or 'nothing'}")
    return int(reply[1:])


def store():
    """Stores what waits, in order. Whether the database answers."""
    global db_up
    with lock:
        now, why = True, ""
        try:
            db("SCARD", "orders")
            while waiting:
                db("SADD", "orders", waiting[0])
                waiting.pop(0)
        except OSError as e:
            now, why = False, f": {e}"
        if now != db_up:
            print(f"the database {'answers' if now else 'does not answer'}{why}", flush=True)
        db_up = now
        return now


def keep_storing():
    while True:
        store()
        time.sleep(0.5)


class Instance(BaseHTTPRequestHandler):
    def do_POST(self):
        global taken
        with lock:
            taken += 1
            waiting.append(f"{NODE}-{taken}")
        self.answer({"stored": store()})

    def do_GET(self):
        up = store()
        try:
            orders = db("SCARD", "orders") if up else None
        except OSError:
            up, orders = False, None
        self.answer({"db": "ok" if up else "down", "orders": orders, "waiting": len(waiting)})

    def answer(self, what):
        body = json.dumps(what).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_):
        pass


def ask(data=None):
    with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/", data, timeout=20) as r:
        return json.load(r)


def main(argv):
    if argv[:1] == ["serve"]:
        threading.Thread(target=keep_storing, daemon=True).start()
        print(f"{NODE} takes orders on port {PORT}", flush=True)
        ThreadingHTTPServer(("", PORT), Instance).serve_forever()
    if argv[:1] == ["order"] and len(argv) == 2:
        stored = [ask(b"")["stored"] for _ in range(int(argv[1]))]
        print(f"{len(stored)} orders taken, {stored.count(False)} of them waiting for the database")
        return 0
    if argv[:1] == ["status"] and len(argv) % 2:
        now = ask()
        print(json.dumps(now))
        want = dict(zip(argv[1::2], argv[2::2], strict=True))
        return int(any(str(now[k.removeprefix("--")]) != v for k, v in want.items()))
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
