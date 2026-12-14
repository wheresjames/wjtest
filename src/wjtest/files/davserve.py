"""A folder of this computer served over WebDAV (HTTP/1.1, class 1 and 2), for macOS's own
WebDAV client (mount_webdav) in a macOS VM: wjtest term maps a folder into one this way, with
nothing installed there (sshmap.py). Reached like the SFTP server, on a socket of this
computer forwarded into the VM.

Only that folder, with sftpserve.py's rules: a path is put together again under the folder, and
one that leads out of it (a symlink, followed) is refused or left out of listings. WebDAV has no
symlinks: one that stays inside is served as what it leads to. Requests are answered one at a
time across connections (one lock).

macOS's client stores extended attributes and Finder's state in "._<name>" and ".DS_Store"
files: those are kept in memory for the session, never written to the folder. Locks (LOCK,
which macOS needs to mount read-write) are granted and not enforced: the VM is the only client.

What the VM sends back never overwrites a file with an older version of it. macOS's client
does send such: a file it once memory-mapped keeps its old pages, and when the file changed here
it fetches the new one (LOCK, GET) and then writes its old pages back (PUT), padded with zeros
to the new size. So each GET of a whole file remembers what was sent (time, size, sha256; the
last few versions), and a PUT is put aside when it's an older version zero-padded to the size
the file has now (dropped: answered as written), or when the file changed here since the VM
last fetched it (kept as <name>.wjtest-conflict beside it, the file here as it is, and said on
the terminal).

For wjtest-sync (wjtest term --map sync: sshmap.py), two requests with a query, which macOS's
client never sends: GET /?wjtest=manifest lists the folder's files (the folder's listing: git's
files in a repository, as --copy takes them), one "mtime_ns<TAB>size<TAB>mode<TAB>path" line
each; POST /?wjtest=tar, a body of paths one to a line, answers a tar of those files (followed
through links that stay inside, the others left out). The VM fetches what changed straight from
here, past its WebDAV client and what that keeps.
"""

from __future__ import annotations

import contextlib
import email.utils
import errno
import hashlib
import io
import os
import posixpath
import shutil
import sys
import threading
import uuid
from http.server import BaseHTTPRequestHandler
from urllib.parse import quote, unquote, urlsplit
from xml.sax.saxutils import escape

MAX_BODY = 8 * 1024 * 1024 * 1024     # a file PUT, streamed to disk
MAX_XML = 16 * 1024 * 1024             # a body read into memory (PROPFIND, LOCK, ...)
MAX_VIRTUAL = 4 * 1024 * 1024          # one in-memory file (AppleDouble ._*, .DS_Store: small)
MAX_VIRTUAL_ALL = 64 * 1024 * 1024     # all of them, for the session
PIECE = 1024 * 1024
LOG = os.environ.get("WJTEST_DAV_LOG", "")
SEEN_VERSIONS = 8                      # the versions of a file remembered as fetched


class Outside(Exception):
    """A path that leads out of the folder."""


def virtual(path: str) -> bool:
    """macOS's own files (AppleDouble ._*, .DS_Store): kept in memory, not in the folder."""
    base = posixpath.basename(path.rstrip("/"))
    return base.startswith("._") or base == ".DS_Store"


class Folder:
    """The folder, its paths, and the session's in-memory files."""

    def __init__(self, root: str, listing=None):
        self.root = os.path.realpath(root)
        self.mem: dict[str, bytes] = {}
        self.lock = threading.Lock()
        # Its files for wjtest-sync, relative to the root ('/'-separated); None: none served.
        self.listing = listing
        # What the VM fetched of each file, whole: [(mtime_ns, size, sha256)], the latest last
        # (the notes).
        self.seen: dict[str, list[tuple[int, int, bytes]]] = {}

    def fetched(self, p: str, mtime_ns: int, size: int, digest: bytes) -> None:
        v = self.seen.setdefault(p, [])
        if not v or v[-1] != (mtime_ns, size, digest):
            v.append((mtime_ns, size, digest))
            del v[:-SEEN_VERSIONS]

    def norm(self, path: str) -> str:
        """The VM's path, normalised: '/'-rooted, no '.' or '..', no trailing '/'."""
        p = posixpath.normpath("/" + unquote(path).replace("\\", "/"))
        return "/" + "/".join(x for x in p.split("/") if x not in ("", ".", ".."))

    def host(self, path: str) -> str:
        parts = [x for x in self.norm(path).split("/") if x]
        return os.path.join(self.root, *parts)

    def inside(self, real: str) -> bool:
        return real == self.root or real.startswith(self.root + os.sep)

    def followed(self, path: str) -> str:
        h = self.host(path)
        if not self.inside(os.path.realpath(h)):
            raise Outside(path)
        return h

    def itself(self, path: str) -> str:
        h = self.host(path)
        if h == self.root:
            raise PermissionError(errno.EPERM, "the mapped folder itself")
        if not self.inside(os.path.realpath(os.path.dirname(h))):
            raise Outside(path)
        return h


def _sha256_of(f, n: int) -> bytes:
    """sha256 of the next n bytes of f."""
    h = hashlib.sha256()
    while n > 0:
        b = f.read(min(n, PIECE))
        if not b:
            break
        h.update(b)
        n -= len(b)
    return h.digest()


def _zeros(f, n: int) -> bool:
    """Whether the next n bytes of f are all zeros."""
    while n > 0:
        b = f.read(min(n, PIECE))
        if not b or b.strip(b"\0"):
            return False
        n -= len(b)
    return True


def _sha256(path: str) -> bytes:
    with open(path, "rb") as f:
        return _sha256_of(f, os.path.getsize(path))


def http_date(t: float) -> str:
    return email.utils.formatdate(t, usegmt=True)


def iso_date(t: float) -> str:
    import time
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "wjtest-dav"
    folder: Folder

    def log_message(self, *args) -> None:       # quiet: the shell is on the same terminal
        pass

    def log_request(self, code="-", size="-") -> None:
        # WJTEST_DAV_LOG=<file>: each request and its answer (debugging).
        if LOG:
            with open(LOG, "a") as f:
                f.write(f"{self.command} {self.path} Range={self.headers.get('Range', '')} "
                        f"len={self.headers.get('Content-Length', '')} -> {code}\n")

    # ---- plumbing -------------------------------------------------------------------------------
    def body_to(self, out, limit: int | None = None) -> int:
        """The request's body written to `out` (None: read and dropped) in pieces, never all of
        it in memory; its length. ValueError past `limit` (MAX_BODY), before reading what's too much."""
        limit = MAX_BODY if limit is None else limit
        def copy(n: int) -> None:
            while n > 0:
                piece = self.rfile.read(min(n, PIECE))
                if not piece:
                    raise ConnectionResetError("the body ended early")
                if out is not None:
                    out.write(piece)
                n -= len(piece)
        if self.headers.get("Transfer-Encoding", "").lower() == "chunked":
            total = 0
            while True:
                size = int(self.rfile.readline(1024).split(b";")[0].strip() or b"0", 16)
                if size == 0:
                    while self.rfile.readline(65537) not in (b"\r\n", b"\n", b""):
                        pass
                    return total
                if size < 0 or total + size > limit:
                    raise ValueError("too large")
                copy(size)
                total += size
                self.rfile.readline(1024)
        n = int(self.headers.get("Content-Length") or 0)
        if n < 0 or n > limit:
            raise ValueError("too large")
        copy(n)
        return n

    def body(self, limit: int | None = None) -> bytes:
        buf = io.BytesIO()
        limit = MAX_XML if limit is None else limit
        self.body_to(buf, limit)
        return buf.getvalue()

    def reply(self, code: int, data: bytes = b"", ctype: str = "", headers: dict | None = None) -> None:
        self.send_response(code)
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        if ctype:
            self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        if data and self.command != "HEAD":
            self.wfile.write(data)

    def xml(self, code: int, text: str, headers: dict | None = None) -> None:
        self.reply(code, ('<?xml version="1.0" encoding="utf-8"?>\n' + text).encode(), 'application/xml; charset="utf-8"', headers)

    def handle_one_request(self) -> None:
        # One request at a time across connections: a link swapped between the check and the use
        # can't slip through (sftpserve.py's rule).
        try:
            self.raw_requestline = self.rfile.readline(65537)
            if not self.raw_requestline:
                self.close_connection = True
                return
            if not self.parse_request():
                return
            self._read = False
            with self.folder.lock:
                self.dispatch()
            self.wfile.flush()
        except (ConnectionResetError, BrokenPipeError, TimeoutError):
            self.close_connection = True

    def dispatch(self) -> None:
        url = urlsplit(self.path)
        path = url.path
        try:
            if url.query.startswith("wjtest="):
                self.wjtest(url.query.removeprefix("wjtest="))
                return
            getattr(self, "do_" + self.command.replace("-", "_"), self.unsupported)(path)
        except Outside:
            self.body_drain()
            self.reply(403, b"outside the mapped folder")
        except FileNotFoundError:
            self.body_drain()
            self.reply(404)
        except (PermissionError, IsADirectoryError):
            self.body_drain()
            self.reply(403)
        except FileExistsError:
            self.reply(405)
        except OSError as e:
            self.reply(409 if e.errno in (errno.ENOTDIR, errno.ENOTEMPTY) else 500, (e.strerror or "").encode())
        except ValueError:
            self.reply(413)
            self.close_connection = True

    def body_drain(self) -> None:
        """What's left of a request's body, read before an error reply (keep-alive needs it)."""
        if not getattr(self, "_read", False) and self.command in ("PUT", "PROPPATCH", "LOCK", "PROPFIND", "POST"):
            try:
                self.body_to(None)
            except (ValueError, OSError):
                self.close_connection = True

    def unsupported(self, path: str) -> None:
        self.reply(405)

    # ---- wjtest-sync -------------------------------------------------------------------------------
    def wjtest(self, what: str) -> None:
        """GET ?wjtest=manifest, POST ?wjtest=tar (the module's notes)."""
        if self.folder.listing is None:
            self.body_drain()
            self.reply(404)
            return
        if what == "manifest" and self.command == "GET":
            lines = []
            for n in self.folder.listing():
                if "\n" in n or "\r" in n:
                    continue
                p = self.folder.norm(n)
                try:
                    st = os.stat(self.folder.followed(p))
                except (Outside, OSError):
                    continue
                if not os.path.isdir(self.folder.host(p)):
                    lines.append(f"{st.st_mtime_ns}\t{st.st_size}\t{st.st_mode & 0o7777:o}\t{p[1:]}\n")
            self.reply(200, "".join(lines).encode("utf-8", "surrogateescape"), "text/plain; charset=utf-8")
            return
        if what == "tar" and self.command == "POST":
            import tarfile
            import tempfile
            names = self.body(MAX_XML).decode("utf-8", "surrogateescape").splitlines()
            self._read = True
            with tempfile.TemporaryFile() as tmp:
                with tarfile.open(fileobj=tmp, mode="w", format=tarfile.PAX_FORMAT, dereference=True) as t:
                    for n in names:
                        p = self.folder.norm(n)
                        if p == "/" or virtual(p):
                            continue
                        try:
                            h = self.folder.followed(p)
                            if os.path.isdir(h):
                                continue
                            t.add(h, arcname=p[1:], recursive=False)
                        except (Outside, OSError):
                            continue        # gone since the listing, or leads out: left out
                size = tmp.tell()
                tmp.seek(0)
                self.send_response(200)
                self.send_header("Content-Type", "application/x-tar")
                self.send_header("Content-Length", str(size))
                self.end_headers()
                shutil.copyfileobj(tmp, self.wfile, PIECE)
            return
        self.body_drain()
        self.reply(400, b"wjtest=manifest (GET) or wjtest=tar (POST)")

    # ---- what a path is ---------------------------------------------------------------------------
    def entry(self, path: str) -> tuple[str, os.stat_result | None, bytes | None]:
        """(normalised path, its stat or None, its in-memory bytes or None); FileNotFoundError."""
        p = self.folder.norm(path)
        if virtual(p):
            if p in self.folder.mem:
                return p, None, self.folder.mem[p]
            raise FileNotFoundError(p)
        return p, os.stat(self.folder.followed(p)), None

    def props(self, href: str, st: os.stat_result | None, mem: bytes | None) -> str:
        coll = st is not None and os.path.isdir(self.folder.host(href)) and not virtual(href)
        size = len(mem) if mem is not None else (0 if coll else st.st_size)
        mtime = st.st_mtime if st is not None else 0.0
        etag = f'"{int(mtime * 1000):x}-{size:x}"'
        h = quote(href + ("/" if coll and href != "/" else ""))
        extra = ""
        if href == "/":
            v = os.statvfs(self.folder.root)
            extra = (f"<D:quota-available-bytes>{v.f_bavail * v.f_frsize}</D:quota-available-bytes>"
                     f"<D:quota-used-bytes>{(v.f_blocks - v.f_bfree) * v.f_frsize}</D:quota-used-bytes>")
        return (f"<D:response><D:href>{escape(h)}</D:href><D:propstat><D:prop>"
                f"<D:resourcetype>{'<D:collection/>' if coll else ''}</D:resourcetype>"
                f"{'' if coll else f'<D:getcontentlength>{size}</D:getcontentlength>'}"
                f"<D:getlastmodified>{http_date(mtime)}</D:getlastmodified>"
                f"<D:creationdate>{iso_date(mtime)}</D:creationdate>"
                f"<D:getetag>{etag}</D:getetag>"
                f"{'' if coll else '<D:getcontenttype>application/octet-stream</D:getcontenttype>'}"
                "<D:supportedlock><D:lockentry><D:lockscope><D:exclusive/></D:lockscope><D:locktype><D:write/></D:locktype></D:lockentry>"
                "<D:lockentry><D:lockscope><D:shared/></D:lockscope><D:locktype><D:write/></D:locktype></D:lockentry></D:supportedlock>"
                f"<D:lockdiscovery/>{extra}"
                "</D:prop><D:status>HTTP/1.1 200 OK</D:status></D:propstat></D:response>")

    # ---- methods ------------------------------------------------------------------------------------
    def do_OPTIONS(self, path: str) -> None:
        self.reply(200, headers={"DAV": "1, 2", "MS-Author-Via": "DAV",
                                 "Allow": "OPTIONS, GET, HEAD, PUT, DELETE, MKCOL, COPY, MOVE, PROPFIND, PROPPATCH, LOCK, UNLOCK"})

    def do_PROPFIND(self, path: str) -> None:
        self.body()
        self._read = True
        p, st, mem = self.entry(path)
        out = [self.props(p, st, mem)]
        if st is not None and self.headers.get("Depth", "infinity") != "0" and os.path.isdir(self.folder.host(p)):
            base = self.folder.host(p)
            for name in sorted(os.listdir(base)):
                child = posixpath.join(p, name)
                if virtual(child):
                    continue
                try:
                    out.append(self.props(child, os.stat(self.folder.followed(child)), None))
                except (Outside, OSError):
                    continue                  # a link out of the folder, or to nothing: left out
            for k, v in sorted(self.folder.mem.items()):
                if posixpath.dirname(k) == p:
                    out.append(self.props(k, None, v))
        self.xml(207, '<D:multistatus xmlns:D="DAV:">' + "".join(out) + "</D:multistatus>")

    def do_PROPPATCH(self, path: str) -> None:
        self.body()
        self._read = True
        p, _, _ = self.entry(path)
        self.xml(207, f'<D:multistatus xmlns:D="DAV:"><D:response><D:href>{escape(quote(p))}</D:href>'
                      "<D:propstat><D:prop/><D:status>HTTP/1.1 200 OK</D:status></D:propstat></D:response></D:multistatus>")

    def do_HEAD(self, path: str) -> None:
        self.do_GET(path)

    def do_GET(self, path: str) -> None:
        p, st, mem = self.entry(path)
        if mem is not None:
            self.reply(200, mem, "application/octet-stream")
            return
        h = self.folder.host(p)
        if os.path.isdir(h):
            self.reply(200, "\n".join(sorted(os.listdir(h))).encode(), "text/plain; charset=utf-8")
            return
        size = st.st_size
        start, end = 0, size - 1
        rng = self.headers.get("Range", "")
        code = 200
        if rng.startswith("bytes=") and "," not in rng and size:
            a, _, b = rng[6:].partition("-")
            if a:
                start, end = int(a), min(int(b), size - 1) if b else size - 1
            elif b:
                start = max(size - int(b), 0)
            if start > end or start >= size:
                self.reply(416, headers={"Content-Range": f"bytes */{size}"})
                return
            code = 206
        n = max(end - start + 1, 0)
        self.send_response(code)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(n))
        self.send_header("Last-Modified", http_date(st.st_mtime))
        self.send_header("ETag", f'"{int(st.st_mtime * 1000):x}-{size:x}"')
        self.send_header("Accept-Ranges", "bytes")
        if code == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.end_headers()
        if self.command == "HEAD":
            return
        whole = hashlib.sha256() if code == 200 else None
        with open(h, "rb") as f:
            f.seek(start)
            left = n
            while left > 0:
                chunk = f.read(min(left, 1024 * 1024))
                if not chunk:
                    break
                self.wfile.write(chunk)
                if whole is not None:
                    whole.update(chunk)
                left -= len(chunk)
        if whole is not None and left == 0:
            self.folder.fetched(p, st.st_mtime_ns, size, whole.digest())

    def mem_room(self, key: str, size: int) -> bool:
        """Whether an in-memory file of `size` bytes fits (replacing what `key` holds)."""
        used = sum(len(v) for k, v in self.folder.mem.items() if k != key)
        return size <= MAX_VIRTUAL and used + size <= MAX_VIRTUAL_ALL

    def do_PUT(self, path: str) -> None:
        p = self.folder.norm(path)
        if virtual(p):
            data = self.body(MAX_VIRTUAL)
            self._read = True
            if not self.mem_room(p, len(data)):
                self.reply(507)
                return
            new = p not in self.folder.mem
            self.folder.mem[p] = data
            self.reply(201 if new else 204)
            return
        new = not os.path.lexists(self.folder.host(p))
        h = self.folder.itself(p) if new else self.folder.followed(p)
        if os.path.isdir(h):
            raise IsADirectoryError(errno.EISDIR, "a folder")
        # Streamed to a new file beside it, then put in its place: a large file never in memory,
        # and one that doesn't arrive whole leaves the old one as it was. A link (inside the
        # folder: followed() checked) keeps leading to the file, as writing through it did.
        dest = h if new else os.path.realpath(h)
        new = new or not os.path.exists(dest)
        mode = None if new else os.stat(dest).st_mode & 0o7777
        tmp = os.path.join(os.path.dirname(dest), f".wjtest-put-{uuid.uuid4().hex}")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o666)
        try:
            with os.fdopen(fd, "wb") as f:
                self.body_to(f)
            self._read = True
            if not new and self.put_aside(p, dest, tmp):
                return
            if mode is not None:
                os.chmod(tmp, mode)
            os.replace(tmp, dest)
            st = os.stat(dest)
            self.folder.fetched(p, st.st_mtime_ns, st.st_size, _sha256(dest))
        except BaseException:
            self._read = True             # what arrived went to the file; the rest can't be told apart
            self.close_connection = True
            with contextlib.suppress(OSError):
                os.unlink(tmp)
            raise
        self.reply(201 if new else 204)

    def put_aside(self, p: str, dest: str, tmp: str) -> bool:
        """Whether a PUT (in tmp) is kept from the file (the module's notes); then it's answered
        here."""
        seen = self.folder.seen.get(p)
        if not seen:
            return False                          # never fetched: written whole, by the VM
        cur = os.stat(dest)
        n = os.path.getsize(tmp)
        with open(tmp, "rb") as f:
            whole = _sha256_of(f, n)
            if whole == _sha256(dest):
                os.unlink(tmp)                    # what's here already: nothing to write
                self.reply(204)
                return True
            for _, size, digest in seen[:-1] if (cur.st_mtime_ns, cur.st_size) == seen[-1][:2] else seen:
                if n == cur.st_size and n > size:
                    f.seek(0)
                    if _sha256_of(f, size) == digest and _zeros(f, n - size):
                        os.unlink(tmp)            # an older version, zero-padded: the client's stale pages
                        self.reply(204)           # taken, as far as the VM knows; nothing changes here
                        return True
        if (cur.st_mtime_ns, cur.st_size) == seen[-1][:2]:
            return False                          # written after fetching what's here: the VM's edit
        if whole == seen[-1][2]:
            os.unlink(tmp)                        # what it fetched, sent back unchanged
            self.reply(204)
            return True
        os.replace(tmp, dest + ".wjtest-conflict")
        print(f"\nwjtest: {p[1:]} changed here after the VM last read it, and the VM wrote it back: "
              f"kept as it is here, the VM's version at {p[1:]}.wjtest-conflict", file=sys.stderr, flush=True)
        self.reply(412)
        return True

    def do_MKCOL(self, path: str) -> None:
        if self.body():
            self.reply(415)
            return
        self._read = True
        h = self.folder.itself(path)
        if not os.path.isdir(os.path.dirname(h)):
            self.reply(409)
            return
        os.mkdir(h)
        self.reply(201)

    def do_DELETE(self, path: str) -> None:
        p = self.folder.norm(path)
        if virtual(p):
            if self.folder.mem.pop(p, None) is None:
                raise FileNotFoundError(p)
            self.reply(204)
            return
        h = self.folder.itself(p)
        if os.path.isdir(h) and not os.path.islink(h):
            shutil.rmtree(h)
            for k in [k for k in self.folder.mem if k.startswith(p + "/")]:
                del self.folder.mem[k]
        else:
            os.unlink(h)
        for k in [k for k in self.folder.seen if k == p or k.startswith(p + "/")]:
            del self.folder.seen[k]
        self.folder.mem.pop(posixpath.join(posixpath.dirname(p), "._" + posixpath.basename(p)), None)
        self.reply(204)

    def destination(self) -> str:
        d = self.headers.get("Destination", "")
        if not d:
            raise ValueError("no Destination")
        return self.folder.norm(urlsplit(d).path)

    def do_MOVE(self, path: str) -> None:
        self.copy_or_move(path, move=True)

    def do_COPY(self, path: str) -> None:
        self.copy_or_move(path, move=False)

    def copy_or_move(self, path: str, move: bool) -> None:
        src, dst = self.folder.norm(path), self.destination()
        overwrite = self.headers.get("Overwrite", "T").upper() != "F"
        if virtual(src) or virtual(dst):
            if src not in self.folder.mem:
                raise FileNotFoundError(src)
            existed = dst in self.folder.mem
            if existed and not overwrite:
                self.reply(412)
                return
            if not move and not self.mem_room(dst, len(self.folder.mem[src])):
                self.reply(507)
                return
            self.folder.mem[dst] = self.folder.mem.pop(src) if move else self.folder.mem[src]
            self.reply(204 if existed else 201)
            return
        s = self.folder.itself(src) if move else self.folder.followed(src)
        d = self.folder.itself(dst)
        existed = os.path.lexists(d)
        if existed and not overwrite:
            self.reply(412)
            return
        if not os.path.isdir(os.path.dirname(d)):
            self.reply(409)
            return
        if existed:
            if os.path.isdir(d) and not os.path.islink(d):
                shutil.rmtree(d)
            else:
                os.unlink(d)
        if move:
            os.rename(s, d)
            for k in [k for k in self.folder.mem if k == src or k.startswith(src + "/")]:
                self.folder.mem[dst + k[len(src):]] = self.folder.mem.pop(k)
            for k in [k for k in self.folder.seen if k == src or k.startswith(src + "/")]:
                self.folder.seen[dst + k[len(src):]] = self.folder.seen.pop(k)
        elif os.path.isdir(s):
            # Links in it are copied as links; none that leads out is followed.
            shutil.copytree(s, d, symlinks=True)
        else:
            shutil.copy2(s, d)
        self.reply(204 if existed else 201)

    def do_LOCK(self, path: str) -> None:
        self.body()
        self._read = True
        p = self.folder.norm(path)
        # A refresh names its lock (If: (<token>)) and has no body: the same token back.
        given = self.headers.get("If", "")
        token = given[given.find("<") + 1:given.find(">")] if "<" in given and ">" in given else f"opaquelocktoken:{uuid.uuid4()}"
        h = self.folder.host(p)
        code = 200
        if not virtual(p) and not os.path.lexists(h):
            # A lock on a name not yet there makes it (an empty file), as RFC 4918 says.
            open(self.folder.itself(p), "wb").close()
            code = 201
        self.xml(code, '<D:prop xmlns:D="DAV:"><D:lockdiscovery><D:activelock>'
                       "<D:locktype><D:write/></D:locktype><D:lockscope><D:exclusive/></D:lockscope>"
                       f"<D:depth>{escape(self.headers.get('Depth', 'infinity'))}</D:depth>"
                       "<D:timeout>Second-3600</D:timeout>"
                       f"<D:locktoken><D:href>{escape(token)}</D:href></D:locktoken>"
                       f"<D:lockroot><D:href>{escape(quote(p))}</D:href></D:lockroot>"
                       "</D:activelock></D:lockdiscovery></D:prop>", {"Lock-Token": f"<{token}>"})

    def do_UNLOCK(self, path: str) -> None:
        self.reply(204)


def serve(folder: Folder, conn) -> None:
    """One connection, answered until it closes."""
    handler = type("H", (Handler,), {"folder": folder})
    try:
        handler(conn, ("vm", 0), None)
    except OSError:
        pass
