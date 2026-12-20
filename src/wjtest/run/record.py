"""A run's output: through a pty (tools keep their colours), masked, to the terminal, the
log file and the daemon.

The daemon gets the output in chunks (POST /runs/<id>/log, every half second, or a heartbeat
every 15 s when quiet) and the record's changes (PATCH /runs/<id>); each answer says whether
someone pressed Stop. If the daemon is gone, the run carries on and says so once.
"""

from __future__ import annotations

import contextlib
import errno
import os
import re
import select
import shutil
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path

from ..host import hostos
from .. import ui

ANSI = re.compile(rb"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b[@-_]")


def strip(data: bytes) -> bytes:
    """Text for the log: no colours or cursor moves; a line redrawn with \\r keeps its last state."""
    data = ANSI.sub(b"", data).replace(b"\r\n", b"\n")
    return re.sub(rb"[^\n]*\r(?!\n)", b"", data)


class Masker:
    """Replaces secrets' values with ***, also across chunk boundaries."""

    def __init__(self, secrets: list[str]):
        self.values = sorted({s.encode() for s in secrets if len(s) >= 3}, key=len, reverse=True)
        self.keep = max((len(v) for v in self.values), default=1) - 1
        self.carry = b""

    def __call__(self, data: bytes, final: bool = False) -> bytes:
        if not self.values:
            return data
        data = self.carry + data
        for v in self.values:
            data = data.replace(v, b"***")
        if final or self.keep <= 0:
            self.carry = b""
            return data
        self.carry = data[-self.keep:]
        return data[:-self.keep]

    def text(self, s: str) -> str:
        for v in self.values:
            s = s.replace(v.decode(), "***")
        return s


class Reporter:
    """The record in the daemon. None client: no daemon (--local); every call is a no-op."""

    def __init__(self, client, rid: str):
        self.c = client
        self.id = rid
        self.buf = bytearray()
        self.lock = threading.Lock()
        self.stop_asked = threading.Event()
        self.failed_since: float | None = None
        self.warned = False
        self.closed = threading.Event()
        self._th = threading.Thread(target=self._loop, daemon=True)

    def create(self, record: dict) -> None:
        if not self.c:
            return
        try:
            self.c.request("POST", "/runs", {**record, "id": self.id}, timeout=10)
        except Exception as e:  # noqa: BLE001 - the run goes on without the daemon's record
            ui.warn(f"wjtestd didn't take the run's record ({e}); it runs without it")
            self.c = None
            return
        self._th.start()

    def _answer(self, r) -> None:
        if isinstance(r, dict) and r.get("stop"):
            self.stop_asked.set()

    def _call(self, method: str, path: str, body) -> None:
        try:
            self._answer(self.c.request(method, path, body, timeout=10))
            self.failed_since = None
        except Exception as e:  # noqa: BLE001
            now = time.time()
            self.failed_since = self.failed_since or now
            if now - self.failed_since > 30 and not self.warned:
                self.warned = True
                ui.warn(f"wjtestd isn't answering ({e}); the run goes on, its record there may end as lost")
            raise

    def update(self, **fields) -> None:
        if not self.c:
            return
        with contextlib.suppress(Exception):
            self._call("PATCH", f"/runs/{self.id}", fields)

    def output(self, data: bytes) -> None:
        if self.c and data:
            with self.lock:
                self.buf += data

    def _flush(self) -> bool:
        with self.lock:
            data = bytes(self.buf[:1024 ** 2])
        try:
            self._call("POST", f"/runs/{self.id}/log", data)
        except Exception:  # noqa: BLE001 - kept for the next try
            return False
        with self.lock:
            del self.buf[:len(data)]
        return True

    def _loop(self) -> None:
        last = time.time()
        while not self.closed.wait(0.5):
            with self.lock:
                pending = bool(self.buf)
            if pending or time.time() - last > 15:
                if self._flush():
                    last = time.time()

    def close(self, **result) -> None:
        if not self.c:
            return
        self.closed.set()
        if self._th.is_alive():
            self._th.join(5)
        for _ in range(20):
            with self.lock:
                if not self.buf:
                    break
            if not self._flush():
                break
        self.update(**result)


class Terminal:
    """This terminal, shared by a run set's targets: one target's output as it comes; with
    several, line by line with the target's name in front."""

    def __init__(self, prefixed: bool, quiet: bool = False):
        self.prefixed = prefixed
        self.quiet = quiet
        self.lock = threading.Lock()
        self.partial: dict[str, bytes] = {}
        self.out = sys.stdout.buffer

    def write(self, who: str, data: bytes, final: bool = False) -> None:
        if self.quiet:
            return
        with self.lock:
            if not self.prefixed:
                self.out.write(data if self.out.isatty() else ANSI.sub(b"", data))
                self.out.flush()
                return
            data = self.partial.pop(who, b"") + data.replace(b"\r\n", b"\n")
            lines = data.split(b"\n")
            rest = lines.pop()
            if final and rest:
                lines.append(rest)
                rest = b""
            if rest:
                self.partial[who] = rest
            tag = f"\x1b[2m[{who}]\x1b[0m ".encode() if self.out.isatty() else f"[{who}] ".encode()
            for ln in lines:
                self.out.write(tag + ln.split(b"\r")[-1] + b"\x1b[0m\n" if self.out.isatty() else
                               tag + ANSI.sub(b"", ln.split(b"\r")[-1]) + b"\n")
            self.out.flush()


class Sink:
    """Where one target's output goes: masked, then the terminal, its log.txt and the daemon."""

    def __init__(self, who: str, terminal: Terminal, log: Path, reporter: Reporter, masker: Masker):
        self.who = who
        self.terminal = terminal
        self.log = open(log, "ab")
        self.reporter = reporter
        self.mask = masker
        self.bytes = 0

    def write(self, data: bytes, final: bool = False) -> None:
        data = self.mask(data, final)
        if not data:
            return
        self.bytes += len(data)
        self.terminal.write(self.who, data, final)
        self.log.write(strip(data))
        self.log.flush()
        self.reporter.output(data)

    def note(self, text: str) -> None:
        """wjtest's own line in the output (a phase, an error)."""
        self.write(f"\x1b[2m-- {text}\x1b[0m\r\n".encode())

    def log_only(self, text: str) -> None:
        """Into log.txt only (a traceback: too much for the terminal)."""
        self.log.write(self.mask.text(text).encode(errors="replace"))
        self.log.flush()

    def close(self) -> None:
        self.write(b"", final=True)
        self.log.close()


def winsize(fd: int) -> None:
    """The pty as wide as this terminal (else 80 columns)."""
    import fcntl
    import termios
    cols, rows = shutil.get_terminal_size((120, 40))
    with contextlib.suppress(OSError):
        fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))


class ConPTYText:
    """Windows' pseudo console (ConPTY, behind its SSH server's -tt) as a stream of lines.
    ConPTY draws a screen: it paints the empty screen and goes back to its top, and a blank line,
    or the start of the next line, is often a move of the cursor (ESC[<row>;<col>H) rather than a
    line break. Here line breaks are held until text follows them, a move up takes back those it
    goes over (a repaint), a move down is that many line breaks and a move along the row
    (ESC[<n>C, or a column in ESC[...H) spaces; the screen's clearing and the window's title are
    left out. So this terminal, the log and the UI get the lines as they were written."""

    SEQ = re.compile(rb"\x1b\[([0-9;?]*)([A-Za-z@])|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")
    BREAKS = re.compile(rb"[\r\n]*\n[\r\n]*")

    def __init__(self, rows: int = 0):
        self.rows = rows or shutil.get_terminal_size((120, 40)).lines   # its screen: this process's pty
        self.row = 1
        self.held = 0                      # line breaks not passed on yet
        self.rest = b""

    def feed(self, data: bytes) -> bytes:
        data = self.rest + data
        cut = data.rfind(b"\x1b")
        if cut >= 0 and not self.SEQ.match(data, cut) and len(data) - cut < 64:
            data, self.rest = data[:cut], data[cut:]           # a sequence cut between reads: with the next
        elif data.endswith(b"\r"):
            data, self.rest = data[:-1], b"\r"                 # a \r\n cut between reads: with the next
        else:
            self.rest = b""
        out, at = [], 0
        for m in self.SEQ.finditer(data):
            out.append(self._text(data[at:m.start()]))
            out.append(self._seq(m))
            at = m.end()
        out.append(self._text(data[at:]))
        return b"".join(out)

    def flush(self) -> bytes:
        """The line breaks still held."""
        out, self.held = b"\r\n" * self.held, 0
        return out

    def last(self) -> bytes:
        """All that's still held, the output having ended (a \r of a line break that never came:
        nothing)."""
        rest, self.rest = (b"" if self.rest == b"\r" else self.rest), b""
        return self.flush() + rest

    def _down(self, n: int) -> None:
        self.held += n
        self.row = min(self.rows, self.row + n)

    def _shown(self, text: bytes) -> bytes:
        return self.flush() + text if text else b""

    def _text(self, text: bytes) -> bytes:
        out, at = [], 0
        for m in self.BREAKS.finditer(text):
            out.append(self._shown(text[at:m.start()]))
            self._down(m.group(0).count(b"\n"))
            at = m.end()
        out.append(self._shown(text[at:]))
        return b"".join(out)

    def _seq(self, m: re.Match) -> bytes:
        if m.group(2) is None:                                     # OSC: the window's title
            return b""
        params, cmd = m.group(1).decode(), m.group(2).decode()
        nums = [int(x) if x.isdigit() else 0 for x in params.split(";")] if params and "?" not in params else []
        if cmd in "Hf" and "?" not in params:
            row = nums[0] if nums and nums[0] else 1
            col = nums[1] if len(nums) > 1 and nums[1] else 1
            if row > self.row:
                self._down(row - self.row)
            elif row < self.row:
                self.held = max(0, self.held - (self.row - row))  # a repaint of the rows it goes over
                self.row = row
            elif col == 1 and not self.held:
                return b"\r"
            return self._shown(b" " * (col - 1))
        if cmd in "BE":                                            # down n rows (E: to their start)
            self._down(nums[0] if nums and nums[0] else 1)
            return b""
        if cmd == "C":                                             # forward n columns: spaces
            return self._shown(b" " * (nums[0] if nums and nums[0] else 1))
        if cmd == "J":                                             # clearing the screen: not this terminal's
            return b""
        return m.group(0)


class ConPTYSink:
    """A sink whose writes go through ConPTYText first (WindowsProc)."""

    def __init__(self, sink, rows: int = 0):
        self.sink, self.text = sink, ConPTYText(rows)

    def write(self, data: bytes, final: bool = False) -> None:
        data = self.text.feed(data)
        if final:
            data = data + self.text.last()
        if data or final:
            self.sink.write(data, final) if final else self.sink.write(data)

    def end(self) -> None:
        """What's still held (the output's last line breaks), passed on: the command has ended."""
        data = self.text.last()
        if data:
            self.sink.write(data)

    def __getattr__(self, name):
        return getattr(self.sink, name)


# A prompt nobody can answer: a run's commands have no input. sudo and ssh ask on the terminal
# itself (/dev/tty), which a stdin of /dev/null doesn't stop.
PROMPT = re.compile(r"(?i)(password|passphrase|\bpin\b)[^\n]*:\s*$|\(yes/no[^)]*\)\??\s*$")
PROMPT_QUIET_S = 15.0      # output that has stopped at one this long: waiting for an answer
PROMPT_KILL_S = 10.0       # after Ctrl+C, then it's ended


def waiting_prompt(tail: bytes) -> str:
    """The prompt the output ends at ("" when it doesn't end at one)."""
    lines = strip(tail).decode(errors="replace").rstrip("\n").split("\n")
    last = lines[-1] if lines else ""
    return last.strip() if PROMPT.search(last) else ""


class Proc:
    """A command with a pty for its output (and stdin, when it forwards Ctrl+C, as ssh -tt
    and docker exec -it do: interrupt() types ^C into it). One whose output stops at a password
    prompt is stopped: nobody can type the answer (`waiting` says what it asked)."""

    def __init__(self, argv: list[str], *, cwd: str | None = None, env: dict | None = None,
                 tty_stdin: bool = False):
        self.tty_stdin = tty_stdin
        self.waiting = ""
        if hostos.WINDOWS:
            # A pseudo console (ConPTY), as a pty elsewhere: the command sees a terminal (its
            # colours), Ctrl+C is typed into it. self.p is the console's process (Popen-like).
            from ..host.conpty import ConPTY
            cols, rows = shutil.get_terminal_size((120, 40))
            self.master = None
            self.p = ConPTY(argv, cwd=cwd, env=env, cols=cols, rows=rows)
            return
        import pty
        master, slave = pty.openpty()
        winsize(slave)
        self.master = master
        self.tty_stdin = tty_stdin
        self.p = subprocess.Popen(argv, cwd=cwd, env=env, stdout=slave, stderr=slave,
                                  stdin=slave if tty_stdin else subprocess.DEVNULL, **hostos.detached())
        os.close(slave)

    def pump(self, sink: Sink) -> int:
        """Output until the command ends (and its pty has nothing left; a background process
        it left holding the pty doesn't keep this waiting)."""
        if self.master is None:                     # Windows: the console, until it's closed
            def close_after_exit():
                self.p.wait()
                time.sleep(0.3)                     # its last output into the pipe first
                self.p.close()
            threading.Thread(target=close_after_exit, daemon=True).start()
            while data := self.p.read():
                sink.write(data)
            return self.p.wait()
        os.set_blocking(self.master, False)
        tail, last, stopped_at = b"", time.monotonic(), 0.0
        while True:
            try:
                r, _, _ = select.select([self.master], [], [], 0.5)
            except InterruptedError:
                continue
            if not r:
                if self.p.poll() is not None:
                    break
                quiet = time.monotonic() - last
                if not self.waiting and quiet >= PROMPT_QUIET_S and (asked := waiting_prompt(tail)):
                    self.waiting = asked
                    if not tail.endswith(b"\n"):
                        sink.write(b"\r\n")          # under the prompt, not after it
                    sink.note(f"waiting for input nobody can type ({asked}): stopping it")
                    self.interrupt()
                    stopped_at = time.monotonic()
                elif stopped_at and time.monotonic() - stopped_at >= PROMPT_KILL_S:
                    stopped_at = 0.0
                    self.kill()
                continue
            try:
                data = os.read(self.master, 65536)
            except BlockingIOError:
                continue
            except OSError as e:
                if e.errno == errno.EIO:     # every writer closed the pty
                    break
                raise
            if not data:
                break
            tail, last = (tail + data)[-512:], time.monotonic()
            sink.write(data)
        with contextlib.suppress(OSError):
            os.close(self.master)
        return self.p.wait()

    def interrupt(self) -> None:
        """Ctrl+C: typed into the pty for a forwarding client; else SIGINT to its process group."""
        if self.p.poll() is not None:
            return
        if hostos.WINDOWS:
            with contextlib.suppress(OSError):
                self.p.write(b"\x03")            # the console makes it Ctrl+C for its processes
        elif self.tty_stdin:
            with contextlib.suppress(OSError):
                os.write(self.master, b"\x03")
        else:
            hostos.signal_group(self.p.pid, "int")

    def kill(self) -> None:
        if self.p.poll() is not None:
            return
        hostos.signal_group(self.p.pid, "term")
        with contextlib.suppress(subprocess.TimeoutExpired):
            self.p.wait(5)
            return
        hostos.signal_group(self.p.pid, "kill")
