"""Terminals that outlive the page showing them (daemon/terminals.py), with real shells."""

import asyncio
import json
import os

import pytest

from wjtest.daemon import ptys, terminals
from wjtest.daemon.api import network

from test_daemon import client_for, daemon, fake_running  # noqa: F401 (fixture)

M = "debian-xfce"
AT = f"/api/v1/instances/{M}/a/terminal"


@pytest.fixture(autouse=True)
def shells(monkeypatch):
    async def shell(ws, d, g, cwd="", stop=None):
        await ptys.run_pty(ws, ["sh"], {**os.environ, "PS1": "$ ", "ENV": "", "TERM": "xterm"}, stop=stop, hang_up=True)
    monkeypatch.setattr(network, "run_terminal", shell)


class Page:
    """What a page does with one."""

    def __init__(self, c, h):
        self.c, self.h = c, h
        self.out, self.said = b"", []

    async def open(self, sid="new", size=(100, 30), **headers):
        self.ws = await self.c.ws_connect(f"{AT}?session={sid}", headers={**self.h, **headers})
        self.task = asyncio.ensure_future(self._read())
        await self.until(lambda: self.has("live") or self.has("gone"))
        if size and self.has("live"):
            await self.say(resize=size)
        return self

    async def _read(self):
        async for m in self.ws:
            if isinstance(m.data, bytes):
                self.out += m.data
            else:
                self.said.append(json.loads(m.data))

    def has(self, key):
        return next((x for x in reversed(self.said) if key in x), None)

    @property
    def id(self):
        return self.has("session")["session"]["id"]

    async def say(self, **x):
        await self.ws.send_str(json.dumps(x))

    async def type(self, text):
        await self.ws.send_bytes(text.encode())

    async def until(self, f):
        await until(f, lambda: (self.out[-300:], self.said))


async def until(f, tell=lambda: ""):
    for _ in range(100):
        if f():
            return
        await asyncio.sleep(0.05)
    raise AssertionError(tell())


def run(daemon, test):  # noqa: F811
    fake_running(daemon.layout, M, "a")

    async def go():
        c, h = await client_for(daemon)
        try:
            async def pinned(**headers):
                return await (await c.get(AT + "s", headers={**h, **headers})).json()
            await test(lambda: Page(c, h), pinned)
        finally:
            await daemon.terminals.close()
            await c.close()
    asyncio.run(go())


def test_one_goes_on_without_a_page_and_ends_a_while_after_unless_pinned(daemon, monkeypatch):  # noqa: F811
    monkeypatch.setattr(terminals, "GRACE_S", 0.5)

    async def test(page, pinned):
        a = await page().open()
        await a.type("X=kept; echo $X-1\n")
        await a.until(lambda: b"kept-1" in a.out)
        await a.ws.close()
        b = await page().open(a.id)
        await b.until(lambda: b"kept-1" in b.out)
        await asyncio.sleep(0.7)                                  # a page is there: it stays
        await b.type("echo $X-2\n")
        await b.until(lambda: b"kept-2" in b.out)
        assert await pinned() == []                               # its page's only
        await b.say(pin=True)
        await b.until(lambda: b.has("pinned"))
        assert [(x["id"], x["n"], x["size"]) for x in await pinned()] == [(a.id, 1, [100, 30])]
        await b.ws.close()
        await asyncio.sleep(0.8)
        c = await page().open(a.id)
        assert c.has("live")
        await c.say(pin=False)
        await c.until(lambda: c.has("pinned") == {"pinned": False})
        await c.ws.close()
        await until(lambda: not daemon.terminals.sessions)
        assert (await page().open(a.id)).has("gone")
    run(daemon, test)


def test_two_views_share_it_in_the_active_ones_size(daemon):  # noqa: F811
    async def test(page, _pinned):
        a = await page().open(size=(100, 30))
        b = await page().open(a.id, size=(60, 20))
        await b.until(lambda: b.has("size") == {"size": [100, 30], "active": False})
        await b.type("echo dropped\n")                            # as its xterm.js answers a question
        await a.type("stty size\n")
        for p in (a, b):
            await p.until(lambda p=p: b"30 100" in p.out)
        await b.say(active=True)
        await a.until(lambda: a.has("size") == {"size": [60, 20], "active": False})
        await b.type("stty size\n")
        await a.until(lambda: b"20 60" in a.out)
        assert b"dropped" not in a.out
        await b.ws.close()                                        # the one left has it again
        await a.until(lambda: a.has("size") == {"size": [100, 30], "active": True})
        c = await page().open(a.id)
        await c.say(end=True)
        await a.until(lambda: a.has("ended") == {"ended": True, "by": "view"})
        d = await page().open()
        await d.type("exit\n")
        await d.until(lambda: d.has("ended") == {"ended": True, "by": ""})
        assert not daemon.terminals.sessions
    run(daemon, test)


def test_it_ends_when_its_vm_is_someone_elses_and_an_agent_sees_only_its_own(daemon):  # noqa: F811
    async def test(page, pinned):
        a = await page().open()
        await a.say(pin=True)
        await a.until(lambda: a.has("pinned"))
        its = {"X-Wjtest-Agent": "claude:1"}
        assert len(await pinned()) == 1 and await pinned(**its) == []
        assert (await page().open(a.id, **its)).has("gone")
        daemon.terminals.tick()
        await asyncio.sleep(0.2)
        assert daemon.terminals.sessions
        lease, _ = daemon.leases.request(f"qemu:{M}", "alice", instance="a")
        assert daemon.leases.by_ref(f"{M}/a") is lease
        daemon.terminals.tick()
        await a.until(lambda: a.has("ended"))
        assert not daemon.terminals.sessions
    run(daemon, test)


def test_a_long_paste_arrives_whole(daemon, tmp_path):  # noqa: F811
    async def test(page, _pinned):
        a = await page().open()
        text = "".join(f"line {n} of a long paste\n" for n in range(8000))
        await a.type(f"stty -echo; cat > {tmp_path}/pasted; echo do''ne\n")
        await asyncio.sleep(0.3)
        await a.type(text + "\x04")
        await a.until(lambda: b"done" in a.out)
        assert (tmp_path / "pasted").read_text() == text
    run(daemon, test)


def test_recent_output_keeps_what_the_dropped_part_turned_on():
    o = terminals.Output()
    o.add(b"\x1b[?1049h\x1b[?25;2004h")
    for n in range(60000):
        o.add(b"%06d a line of a full-screen program\n" % n)
    assert len(o.data) <= terminals.KEPT * 1.25 and o.replay().startswith(b"\x1b[?1049h\x1b[?25h\x1b[?2004h0")
    assert o.full_screen()
    o.add(b"\x1b[?1049l")
    assert not o.full_screen()


def test_this_computers_own_shell_isnt_kept(daemon, monkeypatch):  # noqa: F811
    """A physical machine with transport = "local": a plain terminal, whatever the page asks for."""
    whole = network.Routes._terminal_of

    def local(self, request):
        g, c = whole(self, request)
        g.conf["GUEST_TRANSPORT"] = "local"
        return g, c
    monkeypatch.setattr(network.Routes, "_terminal_of", local)

    async def test(page, _pinned):
        a = page()
        a.ws = await a.c.ws_connect(f"{AT}?session=new", headers=a.h)
        a.task = asyncio.ensure_future(a._read())
        await a.type("echo pl''ain\n")
        await a.until(lambda: b"plain" in a.out)
        assert not a.said and not daemon.terminals.sessions
        await a.ws.close()
    run(daemon, test)
