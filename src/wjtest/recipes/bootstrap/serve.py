"""http://10.0.2.100/ inside a machine being installed by hand.

QEMU runs this once per connection the guest makes to 10.0.2.100:80 (guestfwd=...-cmd:),
with the connection as its stdin and stdout: one HTTP request, one answer. It opens no port on
the host and runs nothing it's sent. Serves, from DIR (made by the install job):

    GET  /bootstrap        bootstrap.sh   (curl -fsSL http://10.0.2.100/bootstrap | sudo sh)
    GET  /bootstrap.ps1    bootstrap.ps1  (irm http://10.0.2.100/bootstrap.ps1 | iex)
    POST /report           what the guest says it is: saved as DIR/report.json (64 KiB at most)

    python3 serve.py DIR
"""

import json
import sys
from pathlib import Path

MAX = 64 * 1024


def answer(out, code: int, body: bytes, ctype: str = "text/plain; charset=utf-8") -> None:
    reason = {200: "OK", 400: "Bad Request", 404: "Not Found", 413: "Too Large"}.get(code, "Error")
    out.write(f"HTTP/1.0 {code} {reason}\r\nContent-Type: {ctype}\r\nContent-Length: {len(body)}\r\n"
              "Connection: close\r\n\r\n".encode() + body)
    out.flush()
    # A moment for it to reach the guest before this process (its connection) ends.
    import time
    time.sleep(0.3)
    out.close()


def main() -> int:
    root = Path(sys.argv[1])
    inp, out = sys.stdin.buffer, sys.stdout.buffer
    line = inp.readline(4096).decode("latin-1").strip()
    parts = line.split()
    if len(parts) < 2:
        return 0
    method, path = parts[0], parts[1].split("?", 1)[0]
    length = 0
    while True:
        h = inp.readline(8192).decode("latin-1")
        if h in ("\r\n", "\n", ""):
            break
        k, _, v = h.partition(":")
        if k.strip().lower() == "content-length" and v.strip().isdigit():
            length = int(v.strip())
    if method == "GET" and path in ("/bootstrap", "/bootstrap.sh", "/bootstrap.ps1"):
        f = root / ("bootstrap.ps1" if path.endswith(".ps1") else "bootstrap.sh")
        answer(out, 200, f.read_bytes())
    elif method == "POST" and path == "/report":
        if length > MAX:
            answer(out, 413, b"too large\n")
            return 0
        body = inp.read(length) if length else b""
        try:
            data = json.loads(body.decode(errors="replace") or "{}")
            if not isinstance(data, dict):
                raise ValueError("not an object")
        except ValueError as e:
            answer(out, 400, f"not JSON: {e}\n".encode())
            return 0
        tmp = root / "report.json.tmp"
        tmp.write_text(json.dumps(data, indent=1) + "\n")
        tmp.replace(root / "report.json")
        answer(out, 200, b"wjtest: reported\n")
    elif method == "GET" and path == "/":
        answer(out, 200, b"wjtest: run  curl -fsSL http://10.0.2.100/bootstrap | sudo sh  (Windows: "
                         b"irm http://10.0.2.100/bootstrap.ps1 | iex, as Administrator)\n")
    else:
        answer(out, 404, b"not here\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
