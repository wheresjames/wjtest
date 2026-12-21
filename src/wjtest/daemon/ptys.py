"""Terminals over the WebSocket: SSH into a guest on a pseudo-terminal, this computer's own shell
(a pty, or ConPTY on Windows)."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import subprocess
import sys
from collections.abc import Callable
from typing import TYPE_CHECKING

from aiohttp import WSMsgType, web

from ..catalog import guests
from ..host import hostos

if TYPE_CHECKING:
    from .server import Daemon
    from .terminals import Session



async def run_terminal(ws: web.WebSocketResponse | Session, d: Daemon, g: guests.Guest, cwd: str = "",
                       stop: asyncio.Event | None = None) -> None:
    """SSH into the guest on a pseudo-terminal, its bytes to and from the WebSocket, until
    either side ends. `cwd`: a login shell that starts there (Start's terminal in a project's
    folder; not on Windows, whose shell is its own)."""
    from ..checks import launch
    from ..providers import qemu
    vm = qemu.VM(g, d.layout)
    command = launch.terminal_command(cwd) if cwd and not g.windows else None
    await run_pty(ws, vm.argv(command, "-tt", ("-o", "ServerAliveInterval=30")),
                  {**qemu.ssh_env(), "TERM": "xterm-256color"}, stop=stop, hang_up=True)


# The pty made the new session's controlling terminal (TIOCSCTTY), then the command run in its
# place. Without it, what opens /dev/tty finds none: sudo's password prompt ("a terminal is
# required"), ssh's questions, a shell's job control. A step of its own: preexec_fn isn't safe in
# a daemon with threads.
CTTY = ("import fcntl, os, sys, termios\n"
        "fcntl.ioctl(0, termios.TIOCSCTTY, 0)\n"
        "try:\n"
        "    os.execvp(sys.argv[1], sys.argv[1:])\n"
        "except OSError as e:\n"
        "    print(f'{sys.argv[1]}: {e.strerror}', file=sys.stderr)\n"
        "    sys.exit(127)\n")


def with_ctty(argv: list[str]) -> list[str]:
    """argv, run with the pty on its stdin as its controlling terminal (CTTY)."""
    return [sys.executable, "-I", "-c", CTTY, *argv]


async def _write(fd: int, data: bytes) -> None:
    """All of data into a pty, which takes a few KB at a time: a long paste waits for its reader."""
    left = memoryview(data)
    while left:
        try:
            left = left[os.write(fd, left):]
        except BlockingIOError:
            await asyncio.sleep(0.01)


async def run_pty(ws: web.WebSocketResponse | Session, argv: list[str], env: dict[str, str], cwd: str | None = None,
                  exit_frame: bool = False, on_output: Callable[[bytes], None] | None = None,
                  stop: asyncio.Event | None = None, hang_up: bool = False) -> int | None:
    """A command on a pseudo-terminal, its bytes to and from the WebSocket (binary frames; a
    text frame {"resize": [cols, rows]} resizes), until either side ends. exit_frame: when the
    command ends, a last text frame {"exit": its code} (for wjtest term, not xterm.js, which
    would show it). on_output: each chunk of its output, as it's sent. stop: when set, the
    command is ended (its process group); hang_up: as by a closed terminal, for a shell (an
    interactive one ignores SIGTERM). Its exit code, None when it didn't end by itself."""
    if hostos.WINDOWS:
        return await run_conpty(ws, argv, env, cwd, exit_frame, on_output, stop)
    import fcntl
    import pty
    import struct
    import termios
    master, slave = pty.openpty()
    try:
        proc = await asyncio.create_subprocess_exec(*with_ctty(argv), stdin=slave, stdout=slave, stderr=slave,
                                                    start_new_session=True, env=env, cwd=cwd)
    except OSError as e:
        os.close(master)
        os.close(slave)
        await ws.send_bytes(f"{argv[0]}: {e}\r\n".encode())
        await ws.close()
        return None
    os.close(slave)
    os.set_blocking(master, False)
    loop = asyncio.get_running_loop()
    out: asyncio.Queue[bytes | None] = asyncio.Queue()

    def readable() -> None:
        try:
            data = os.read(master, 65536)
        except OSError:
            data = b""
        if not data:
            loop.remove_reader(master)
        out.put_nowait(data or None)
    loop.add_reader(master, readable)

    async def to_browser() -> None:
        while (data := await out.get()) is not None:
            if on_output:
                on_output(data)
            await ws.send_bytes(data)

    async def stopper() -> None:
        import signal
        await stop.wait()
        with contextlib.suppress(ProcessLookupError, PermissionError):
            if hang_up:
                os.killpg(proc.pid, signal.SIGHUP)
            os.killpg(proc.pid, signal.SIGTERM)

    async def from_browser() -> None:
        async for msg in ws:
            if msg.type == WSMsgType.BINARY:
                await _write(master, msg.data)
            elif msg.type == WSMsgType.TEXT:
                with contextlib.suppress(ValueError, KeyError, TypeError, OSError):
                    cols, rows = json.loads(msg.data)["resize"]
                    fcntl.ioctl(master, termios.TIOCSWINSZ, struct.pack("HHHH", int(rows), int(cols), 0, 0))
            else:
                break
    tasks = [asyncio.ensure_future(to_browser()), asyncio.ensure_future(from_browser())]
    stopping = asyncio.ensure_future(stopper()) if stop else None
    code = None
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        if tasks[0].done():
            # Its output ended: the command did (or closed its terminal), so its code is near.
            with contextlib.suppress(asyncio.TimeoutError):
                rc = await asyncio.wait_for(proc.wait(), 5)
                code = rc if rc >= 0 else 128 - rc
                if exit_frame and not ws.closed:
                    await ws.send_str(json.dumps({"exit": code}))
    finally:
        for t in [*tasks, *([stopping] if stopping else [])]:
            t.cancel()
        loop.remove_reader(master)
        with contextlib.suppress(ProcessLookupError):
            proc.terminate()
        with contextlib.suppress(asyncio.TimeoutError, ProcessLookupError):
            await asyncio.wait_for(proc.wait(), 5)
        os.close(master)
        with contextlib.suppress(Exception):
            await asyncio.shield(ws.close())
    return code


async def run_conpty(ws: web.WebSocketResponse | Session, argv: list[str], env: dict[str, str], cwd: str | None,
                     exit_frame: bool = False, on_output: Callable[[bytes], None] | None = None,
                     stop: asyncio.Event | None = None) -> int | None:
    """run_pty on Windows: the command on a pseudo console (conpty.py), read by a thread (its
    reads block), the browser's keys and sizes into it."""
    import threading

    from ..host import conpty
    try:
        t = conpty.ConPTY(argv, cwd=cwd, env=env)
    except OSError as e:
        await ws.send_bytes(f"{argv[0]}: {e}\r\n".encode())
        await ws.close()
        return None
    loop = asyncio.get_running_loop()
    out: asyncio.Queue[bytes | None] = asyncio.Queue()

    def reader() -> None:
        while data := t.read():
            loop.call_soon_threadsafe(out.put_nowait, data)
        loop.call_soon_threadsafe(out.put_nowait, None)
    threading.Thread(target=reader, daemon=True, name="conpty-reader").start()

    def ended() -> None:                      # the console stays open after its process: end it
        t.wait()
        loop.call_soon_threadsafe(out.put_nowait, None)
    threading.Thread(target=ended, daemon=True, name="conpty-wait").start()

    async def to_browser() -> None:
        while (data := await out.get()) is not None:
            if on_output:
                on_output(data)
            await ws.send_bytes(data)

    async def stopper() -> None:
        await stop.wait()
        await loop.run_in_executor(None, t.close)

    async def from_browser() -> None:
        async for msg in ws:
            if msg.type == WSMsgType.BINARY:
                await loop.run_in_executor(None, t.write, msg.data)
            elif msg.type == WSMsgType.TEXT:
                with contextlib.suppress(ValueError, KeyError, TypeError, OSError):
                    cols, rows = json.loads(msg.data)["resize"]
                    t.resize(int(cols), int(rows))
            else:
                break
    tasks = [asyncio.ensure_future(to_browser()), asyncio.ensure_future(from_browser())]
    stopping = asyncio.ensure_future(stopper()) if stop else None
    code = None
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        if tasks[0].done():
            def code_of() -> int | None:
                with contextlib.suppress(subprocess.TimeoutExpired):
                    return t.wait(5)
                return None
            code = await loop.run_in_executor(None, code_of)
            if exit_frame and code is not None and not ws.closed:
                await ws.send_str(json.dumps({"exit": code}))
    finally:
        for task in [*tasks, *([stopping] if stopping else [])]:
            task.cancel()
        await loop.run_in_executor(None, t.close)
        with contextlib.suppress(Exception):
            await asyncio.shield(ws.close())
    return code
