"""A node that can't be reached: its reason in words, and requests answered at once while it's down."""

import asyncio
import types

import aiohttp
import pytest
from aiohttp import web

from wjtest.daemon import remote


def test_a_connect_timeout_says_how_long_it_waited():
    e = aiohttp.ConnectionTimeoutError("")
    assert remote.explain("pi", e) == f"pi: can't connect (no answer within {remote.CONNECT_S} s)"


def test_a_timeout_says_it_timed_out():
    assert remote.explain("pi", TimeoutError()) == "pi: no answer (timeout)"


def test_an_os_error_without_text_names_its_kind():
    assert remote.explain("pi", ConnectionRefusedError()) == "pi: can't connect (ConnectionRefusedError)"


def _remotes(monkeypatch, ask):
    r = remote.Remotes(types.SimpleNamespace(layout=None, store={}))
    node = types.SimpleNamespace(name="pi", address="192.0.2.1:7311")
    monkeypatch.setattr(r, "node", lambda name: node)
    monkeypatch.setattr(r, "_ask_info", ask)
    return r, node


def test_requests_while_a_node_is_asked_share_one_question(monkeypatch):
    calls = []

    async def ask(n, timeout):
        calls.append(n.name)
        await asyncio.sleep(0.05)
        raise aiohttp.ConnectionTimeoutError("")

    async def main():
        r, n = _remotes(monkeypatch, ask)
        out = await asyncio.gather(*(r.info(n) for _ in range(5)), return_exceptions=True)
        assert calls == ["pi"]
        assert all(isinstance(e, aiohttp.ConnectionTimeoutError) for e in out)
        assert "no answer within" in r.down["pi"]

    asyncio.run(main())


def test_a_down_node_is_answered_at_once_until_a_probe_finds_it_back(monkeypatch):
    calls, up = [], {"v": False}

    async def ask(n, timeout):
        calls.append(n.name)
        if up["v"]:
            return {"api": remote.API_VERSION}
        raise aiohttp.ConnectionTimeoutError("")

    async def main():
        r, n = _remotes(monkeypatch, ask)
        for _ in range(3):
            with pytest.raises(web.HTTPBadGateway) as e:
                await r.forward(None, "pi", "engines")
            assert "no answer within" in e.value.text
        assert calls == ["pi"]                       # requests never ask again: the probe does
        await r.probe(n)
        assert calls == ["pi", "pi"] and "pi" in r.down
        up["v"] = True
        await r.probe(n)
        assert "pi" not in r.down

    asyncio.run(main())


def test_watching_asks_every_node_at_the_start_then_only_those_down(monkeypatch):
    asked = []

    async def ask(n, timeout):
        asked.append(n.name)
        if n.name == "pi":
            raise aiohttp.ConnectionTimeoutError("")
        return {"api": remote.API_VERSION}

    async def main():
        stopping = asyncio.Event()
        r = remote.Remotes(types.SimpleNamespace(layout=None, store={}, stopping=stopping))
        ns = [types.SimpleNamespace(name=x, address="192.0.2.1:7311") for x in ("lab1", "pi")]
        monkeypatch.setattr(remote.nodes, "all_nodes", lambda layout: ns)
        monkeypatch.setattr(remote, "RECHECK_S", 0.05)
        monkeypatch.setattr(r, "_ask_info", ask)
        w = asyncio.ensure_future(r.watching())
        await asyncio.sleep(0.13)
        stopping.set()
        await w
        assert sorted(asked[:2]) == ["lab1", "pi"] and set(asked[2:]) == {"pi"} and len(asked) >= 3
        assert list(r.down) == ["pi"]

    asyncio.run(main())


def test_the_lab_row_of_a_down_node_waits_for_nothing():
    from wjtest.daemon import status
    st = status.Status.__new__(status.Status)
    st.d = types.SimpleNamespace(remote=types.SimpleNamespace(down={"pi": "pi: can't connect (no answer within 5 s)"}))
    row = asyncio.run(st.node_row(types.SimpleNamespace(name="pi", address="192.0.2.1:7311", color="")))
    assert row["ok"] is False and "no answer within" in row["error"]


def test_a_node_that_answers_is_no_longer_down(monkeypatch):
    async def ask(n, timeout):
        return {"api": remote.API_VERSION}

    async def main():
        r, n = _remotes(monkeypatch, ask)
        r.down["pi"] = "pi: can't connect"
        assert await r.info(n) == {"api": remote.API_VERSION}
        assert "pi" not in r.down

    asyncio.run(main())


def test_a_request_that_goes_away_leaves_the_question_to_the_others(monkeypatch):
    async def ask(n, timeout):
        await asyncio.sleep(0.05)
        return {"api": remote.API_VERSION}

    async def main():
        r, n = _remotes(monkeypatch, ask)
        first = asyncio.ensure_future(r.info(n))
        second = asyncio.ensure_future(r.info(n))
        await asyncio.sleep(0.01)
        first.cancel()
        assert await second == {"api": remote.API_VERSION}

    asyncio.run(main())


def test_open_pages_hear_once_when_a_node_goes_down_and_comes_back(monkeypatch):
    said, up = [], {"v": False}

    async def ask(n, timeout):
        if up["v"]:
            return {"api": remote.API_VERSION}
        raise aiohttp.ConnectionTimeoutError("")

    async def main():
        r = remote.Remotes(types.SimpleNamespace(layout=None, store={}, _emit=lambda k, d: said.append((k, d["event"], d["name"]))))
        n = types.SimpleNamespace(name="pi", address="192.0.2.1:7311")
        monkeypatch.setattr(r, "_ask_info", ask)
        await r.probe(n)
        await r.probe(n)                              # still down: nothing new to say
        up["v"] = True
        await r.probe(n)
        await r.probe(n)
        assert said == [("node", "down", "pi"), ("node", "up", "pi")]

    asyncio.run(main())


def test_the_node_list_answers_at_once_for_a_node_that_is_down(monkeypatch):
    async def ask(n, timeout):
        raise AssertionError("a node that's down isn't asked by the list")

    async def main():
        r, n = _remotes(monkeypatch, ask)
        n.fingerprint, n.user, n.added, n.color = "fp", "bob", 0, ""
        r.down["pi"] = "pi: can't connect (no answer within 5 s)"
        row = await r.status(n)
        assert row["ok"] is False and "no answer within" in row["error"]

    asyncio.run(main())


def test_a_node_down_before_a_restart_is_down_after_it(monkeypatch):
    class Store(dict):
        def put(self, k, v):
            self[k] = v

    async def ask(n, timeout):
        raise aiohttp.ConnectionTimeoutError("")

    async def main():
        store = Store()
        r = remote.Remotes(types.SimpleNamespace(layout=None, store=store))
        monkeypatch.setattr(r, "_ask_info", ask)
        await r.probe(types.SimpleNamespace(name="pi", address="192.0.2.1:7311"))
        again = remote.Remotes(types.SimpleNamespace(layout=None, store=store))
        monkeypatch.setattr(again, "node", lambda name: types.SimpleNamespace(name=name, address="192.0.2.1:7311"))
        with pytest.raises(web.HTTPBadGateway) as e:
            await again.forward(None, "pi", "engines")
        assert "no answer within" in e.value.text
        await again.drop("pi")
        assert store["remote_down"] == {}

    asyncio.run(main())


def test_a_node_lost_after_it_answered_is_down_at_the_first_request_that_cant_reach_it(monkeypatch):
    said, asked = [], []

    async def ask(n, timeout):
        asked.append(n.name)
        return {"api": remote.API_VERSION}

    class Session:
        def __init__(self, error):
            self.error = error

        async def request(self, *a, **k):
            raise self.error

    async def main():
        r = remote.Remotes(types.SimpleNamespace(layout=None, store={}, _emit=lambda k, d: said.append((k, d["event"], d["name"]))))
        node = types.SimpleNamespace(name="pi", address="192.0.2.1:7311")
        monkeypatch.setattr(r, "node", lambda name: node)
        monkeypatch.setattr(r, "_ask_info", ask)
        req = types.SimpleNamespace(headers={}, method="GET", can_read_body=False, content_type="", query={}, rel_url=types.SimpleNamespace(query={}))
        await r.info(node)                                           # up: its answer kept for a while
        # A slow answer isn't the node gone.
        monkeypatch.setattr(r, "session", lambda n: Session(aiohttp.ServerTimeoutError("read")))
        with pytest.raises(web.HTTPBadGateway):
            await r.forward(req, "pi", "engines")
        assert "pi" not in r.down and said == []
        # No connection is.
        lost = aiohttp.ClientConnectorError(types.SimpleNamespace(ssl=None, host="192.0.2.1", port=7311), OSError(113, "No route to host"))
        monkeypatch.setattr(r, "session", lambda n: Session(lost))
        with pytest.raises(web.HTTPBadGateway):
            await r.forward(req, "pi", "engines")
        assert "pi" in r.down and said == [("node", "down", "pi")]
        before = len(asked)
        with pytest.raises(web.HTTPBadGateway) as e:                 # the next one at once, without asking
            await r.forward(req, "pi", "engines")
        assert e.value.text == r.down["pi"] and len(asked) == before

    asyncio.run(main())
