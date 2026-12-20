"""An Android device's screen and sound, live, for the UI: scrcpy's server (pinned below) run
on the device through adb, its H.264 stream and its input channel, or its Opus stream, relayed
to a WebSocket.

The server is the scrcpy project's own (Apache-2.0), downloaded once into downloads/ and
checked against its sha256. One session per viewer: the server started with a scid of its own,
adb forwarding a local port to its socket (tunnel_forward), the first connection video, the
second control. What the browser gets (device.js):

    text   {"type": "session", "width", "height", "codec": "h264", "name", "input": bool}
    binary [flags u8: 1 config (SPS/PPS), 2 key frame][pts u64 big-endian][Annex B data]

What it sends: scrcpy's control messages as they are (touch 32 bytes, key 14, text), passed
on only when the viewer may give input (the device's holder); a viewer without it watches.

The sound is a session of its own (audio=True), started when a viewer turns it on: a server
with no video and no control, one socket, Opus at 48 kHz. Android 11 and later capture what
the device plays (its remote submix, so an emulator started with -no-audio has it too), for
several sessions at once; on a phone it is taken from the speaker while captured. Its viewer
gets

    text   {"type": "session", "codec": "opus", "name"}
    binary [flags u8: 1 config (OpusHead)][pts u64 big-endian][an Opus packet]
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import secrets
import struct
from pathlib import Path

from .. import config, util

VERSION = "5.1"
URL = f"https://github.com/Genymobile/scrcpy/releases/download/v{VERSION}/scrcpy-server-v{VERSION}"
SHA256 = "7adb82c9634e015df3b34d7eef44a2a0fde4cd2a5d302a886e438e47f15c1739"
ON_DEVICE = "/data/local/tmp/wjtest-scrcpy-server.jar"
MAX_SIZE = 1280                          # the stream's longer side, in pixels (the device's own when smaller)

# Packet header flags (the server's Streamer): a session's size, codec configuration, key frame.
SESSION = 1 << 63
CONFIG = 1 << 62
KEY_FRAME = 1 << 61
# The codec id the server sends in place of one when it can't stream: its sound not captured
# (Android 10 and earlier), or capturing it failed.
DISABLED, FAILED = b"\0\0\0\0", b"\0\0\0\1"
TOUCH, KEY, TEXT = 2, 0, 1               # control message types the viewer may send
INPUT_TYPES = {KEY: 14, TOUCH: 32}       # fixed sizes; TEXT: 1 + 4-byte length + UTF-8 (at most 300 bytes)


def server_jar(layout: config.Layout) -> Path:
    """The pinned scrcpy server, downloaded once; RuntimeError when it can't be had or its
    checksum differs."""
    f = layout.downloads / f"scrcpy-server-v{VERSION}"
    if f.exists() and _sha256(f) == SHA256:
        return f
    layout.downloads.mkdir(parents=True, exist_ok=True)
    part = f.with_name(f.name + ".part")
    part.unlink(missing_ok=True)
    if not util.curl(URL, part):
        raise RuntimeError(f"the scrcpy server couldn't be downloaded ({URL})")
    if _sha256(part) != SHA256:
        part.unlink(missing_ok=True)
        raise RuntimeError(f"the scrcpy server downloaded from {URL} isn't the one expected (its sha256 differs)")
    part.rename(f)
    return f


def _sha256(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def audio_codec(codec: bytes) -> None:
    """RuntimeError unless the codec id the audio socket sent is Opus's."""
    if codec == DISABLED:
        raise RuntimeError("its sound can't be captured (Android 11 or later can)")
    if codec == FAILED:
        raise RuntimeError("capturing its sound failed")
    if codec != b"opus":
        raise RuntimeError(f"the device's sound isn't Opus ({codec!r})")


def input_ok(msg: bytes) -> bool:
    """Whether a message from the viewer is one it may send: a key, a touch or text, whole."""
    if not msg:
        return False
    t = msg[0]
    if t in INPUT_TYPES:
        return len(msg) == INPUT_TYPES[t]
    if t == TEXT and len(msg) >= 5:
        n = struct.unpack(">I", msg[1:5])[0]
        return n <= 300 and len(msg) == 5 + n
    return False


def frame(header: bytes, data: bytes) -> tuple[str, bytes] | tuple[str, dict]:
    """A packet from the server's video or audio socket as what the viewer gets: ("session",
    {width, height}) or ("frame", flags + pts + data)."""
    pts_flags, = struct.unpack(">Q", header[:8])
    if pts_flags & SESSION:
        _, w, h = struct.unpack(">III", header)
        return "session", {"width": w, "height": h}
    flags = (1 if pts_flags & CONFIG else 0) | (2 if pts_flags & KEY_FRAME else 0)
    pts = 0 if pts_flags & CONFIG else pts_flags & (KEY_FRAME - 1)
    return "frame", struct.pack(">BQ", flags, pts) + data


class Session:
    """A scrcpy server on a device of this computer (mobile/android.py LocalHost), its sockets
    open: start(), then packets() for what it shows (or, audio, what it plays) and send() for
    input; close() ends it."""

    def __init__(self, host, max_size: int = MAX_SIZE, audio: bool = False):
        self.host = host                 # android.LocalHost: its environment runs adb
        self.serial = host.serial
        self.max_size = max_size
        self.audio = audio
        self.scid = f"{secrets.randbelow(0x7FFFFFFF):08x}"
        self.port = 0
        self.proc: asyncio.subprocess.Process | None = None
        self.stream_r = self.ctrl_w = None
        self._writers = []
        self.name = ""

    async def _adb(self, *args: str, timeout: float = 30) -> str:
        from .. import hostenvs
        p = await asyncio.create_subprocess_exec(*hostenvs.command(self.host.he, ["adb", "-s", self.serial, *args]),
                                                 env=self.host.environ(), stdout=asyncio.subprocess.PIPE,
                                                 stderr=asyncio.subprocess.STDOUT)
        out, _ = await asyncio.wait_for(p.communicate(), timeout)
        if p.returncode != 0:
            raise RuntimeError(f"adb {args[0]}: {out.decode(errors='replace').strip()[-300:]}")
        return out.decode(errors="replace")

    async def start(self, jar: Path) -> None:
        """The server pushed and started, adb forwarding a port to it, both sockets connected
        (it listens a moment after starting: tried for 10 s)."""
        from .. import hostenvs
        await self._adb("push", str(jar), ON_DEVICE, timeout=60)
        self.port = int((await self._adb("forward", "tcp:0", f"localabstract:scrcpy_{self.scid}")).strip().splitlines()[-1])
        what = (["video=false", "control=false", "audio=true", "audio_codec=opus"] if self.audio else
                ["audio=false", "control=true", "video_codec=h264", f"max_size={self.max_size}", "clipboard_autosync=false"])
        argv = ["adb", "-s", self.serial, "shell", f"CLASSPATH={ON_DEVICE}", "app_process", "/", "com.genymobile.scrcpy.Server",
                VERSION, f"scid={self.scid}", "log_level=warn", "tunnel_forward=true", *what, "cleanup=false"]
        log = open(self.host.dir / f"{self.serial}-{'audio' if self.audio else 'screen'}.log", "ab")    # noqa: SIM115 - the server's, while it runs
        try:
            self.proc = await asyncio.create_subprocess_exec(*hostenvs.command(self.host.he, argv), env=self.host.environ(),
                                                             stdin=asyncio.subprocess.DEVNULL, stdout=log, stderr=log,
                                                             start_new_session=True)
        finally:
            log.close()
        for _ in range(100):
            if self.proc.returncode is not None:
                raise RuntimeError("the scrcpy server ended as it started")
            with contextlib.suppress(OSError, asyncio.IncompleteReadError):
                r, w = await asyncio.open_connection("127.0.0.1", self.port)
                try:
                    await asyncio.wait_for(r.readexactly(1), 2)        # its dummy byte: the server is there
                except (TimeoutError, asyncio.IncompleteReadError):
                    w.close()                                           # adb took it, nothing listens yet
                    await asyncio.sleep(0.1)
                    continue
                self.stream_r = r
                self._writers.append(w)
                break
            await asyncio.sleep(0.1)
        if self.stream_r is None:
            raise RuntimeError("the scrcpy server didn't answer in 10 s")
        if not self.audio:
            _, self.ctrl_w = await asyncio.open_connection("127.0.0.1", self.port)
            self._writers.append(self.ctrl_w)
        self.name = (await self.stream_r.readexactly(64)).split(b"\0", 1)[0].decode(errors="replace")
        codec = await asyncio.wait_for(self.stream_r.readexactly(4), 15)
        if self.audio:
            audio_codec(codec)
        elif codec != b"h264":
            raise RuntimeError(f"the device's stream isn't H.264 ({codec!r})")

    async def packets(self):
        """Its packets, as frame() gives them, until the stream ends."""
        while True:
            try:
                head = await self.stream_r.readexactly(12)
                if struct.unpack(">Q", head[:8])[0] & SESSION:
                    yield frame(head, b"")
                    continue
                n, = struct.unpack(">I", head[8:])
                yield frame(head, await self.stream_r.readexactly(n))
            except (asyncio.IncompleteReadError, ConnectionError):
                return

    async def send(self, msg: bytes) -> None:
        self.ctrl_w.write(msg)
        await self.ctrl_w.drain()

    async def close(self) -> None:
        for w in self._writers:
            with contextlib.suppress(Exception):
                w.close()
        if self.proc and self.proc.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                self.proc.kill()
            with contextlib.suppress(Exception):
                await asyncio.wait_for(self.proc.wait(), 5)
        if self.port:
            with contextlib.suppress(Exception):
                await self._adb("forward", "--remove", f"tcp:{self.port}", timeout=10)


async def relay(ws, host, layout: config.Layout, may_input: bool, audio: bool = False) -> None:
    """A device's screen (or, audio, its sound) on WebSocket ws (aiohttp's, prepared) until
    either side ends."""
    from aiohttp import WSMsgType
    loop = asyncio.get_running_loop()
    try:
        jar = await loop.run_in_executor(None, server_jar, layout)
    except RuntimeError as e:
        await ws.send_str(json.dumps({"type": "error", "error": str(e)}))
        return
    s = Session(host, audio=audio)
    may_input = may_input and not audio
    try:
        try:
            await s.start(jar)
        except (TimeoutError, RuntimeError, OSError) as e:
            await ws.send_str(json.dumps({"type": "error", "error": f"the device's {'sound' if audio else 'screen'}: {e}"}))
            return
        if audio:
            await ws.send_str(json.dumps({"type": "session", "codec": "opus", "name": s.name}))

        async def pump():
            async for kind, v in s.packets():
                if kind == "session":
                    await ws.send_str(json.dumps({"type": "session", **v, "codec": "h264", "name": s.name, "input": may_input}))
                else:
                    await ws.send_bytes(v)
            with contextlib.suppress(Exception):
                await ws.close()
        task = asyncio.create_task(pump())
        try:
            async for m in ws:
                if m.type == WSMsgType.BINARY and may_input and input_ok(m.data):
                    await s.send(m.data)
                elif m.type in (WSMsgType.ERROR, WSMsgType.CLOSE):
                    break
        finally:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
    finally:
        await s.close()
