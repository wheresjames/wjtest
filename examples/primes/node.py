"""One node of a small cluster that counts prime numbers.

Every node runs this same program and any of them can be asked for a result. The node asked cuts
the range into pieces, hands them out to all the nodes, itself included, and adds up the answers.
A node that does not answer within a second is left out and its pieces go to the others, so the
result is the same with fewer nodes.

    GET /count?to=20000        {"primes": 2262, "nodes": {"node1": 3, "node2": 3, "node3": 2}}
    GET /work?from=2&to=2500   {"primes": 367}

wjtest gives each node WJTEST_NODE_NAME (node1) and WJTEST_PEERS (node2:7000,node3:7000)."""

import json
import os
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

PORT = int(os.environ.get("PORT", "7000"))
NAME = os.environ.get("WJTEST_NODE_NAME", "node1")
PEERS = [p for p in os.environ.get("WJTEST_PEERS", "").split(",") if p]
PIECES = 8
TIMEOUT_S = 1


def primes(first, end):
    """How many primes there are from `first` up to, not including, `end`."""
    return sum(1 for n in range(max(first, 2), end) if all(n % d for d in range(2, int(n**0.5) + 1)))


def ask(peer, piece):
    """A peer's count for a piece, or None when it does not answer."""
    try:
        with urllib.request.urlopen(f"http://{peer}/work?from={piece[0]}&to={piece[1]}", timeout=TIMEOUT_S) as r:
            return json.load(r)["primes"]
    except (OSError, ValueError, KeyError):
        return None


def count(end):
    """The primes below `end`, counted by every node that answers."""
    size = max(1, -(-end // PIECES))
    left = [(a, min(a + size, end)) for a in range(0, end, size)]
    nodes, total, done = [NAME, *PEERS], 0, {}
    with ThreadPoolExecutor(PIECES) as pool:
        while left:
            shares = [(nodes[i % len(nodes)], piece) for i, piece in enumerate(left)]
            answers = pool.map(lambda x: primes(*x[1]) if x[0] == NAME else ask(*x), shares)
            left = []
            for (node, piece), answer in zip(shares, answers, strict=True):
                if answer is None:
                    left.append(piece)
                    if node in nodes:
                        nodes.remove(node)
                        print(f"no answer from {node}: its work goes to the others")
                else:
                    total += answer
                    name = node.split(":")[0]
                    done[name] = done.get(name, 0) + 1
    print(f"{total} primes below {end}, counted by {', '.join(sorted(done))}")
    return {"primes": total, "nodes": done}


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        url = urlparse(self.path)
        q = {k: int(v[0]) for k, v in parse_qs(url.query).items()}
        if url.path == "/count":
            answer = count(q["to"])
        elif url.path == "/work":
            answer = {"primes": primes(q["from"], q["to"])}
        else:
            return self.send_error(404)
        body = json.dumps(answer).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    print(f"{NAME} listens on port {PORT}; peers: {', '.join(PEERS) or 'none'}")
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
