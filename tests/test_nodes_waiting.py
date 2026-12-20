"""daemon/remote.py waiting(): the requests to pair waiting on this computer's nodes, for the Lab
in one question: asked of the nodes with control only, kept a few seconds, asked again once a
pairing changes through this computer."""

import asyncio
import types

from wjtest.daemon import remote
from wjtest.sharing import nodes


class _Answer:
    def __init__(self, status, body):
        self.status, self.body = status, body

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def json(self):
        return self.body


def _remotes(monkeypatch, infos, paired, down=()):
    """Remotes over nodes named by infos ({name: its /info, or an exception}); paired: {name:
    (status, its /paired)}. What was asked goes in the list returned."""
    r = remote.Remotes(types.SimpleNamespace(layout=None, store={}))
    r.down = {n: "can't connect" for n in down}
    ns = [types.SimpleNamespace(name=n, address=f"192.0.2.{i}:7311") for i, n in enumerate(infos)]
    asked = []
    monkeypatch.setattr(nodes, "all_nodes", lambda layout: ns)

    async def info(n, timeout=15):
        asked.append(("info", n.name))
        v = infos[n.name]
        if isinstance(v, Exception):
            raise v
        return v
    monkeypatch.setattr(r, "info", info)

    def session(n):
        def get(url, timeout=None):
            asked.append(("paired", n.name))
            return _Answer(*paired[n.name])
        return types.SimpleNamespace(get=get)
    monkeypatch.setattr(r, "session", session)
    return r, asked


def test_only_the_requests_on_nodes_with_control_and_that_answer_are_given(monkeypatch):
    req = {"id": "r1", "name": "dev3", "code": "481 207"}
    r, asked = _remotes(monkeypatch,
                        {"ctl": {"control": True}, "test": {"control": False}, "old": {"admin": True}, "off": OSError("gone"),
                         "none": {"control": True}, "down": {"control": True}},
                        {"ctl": (200, {"requests": [req]}), "old": (200, {"requests": [req]}), "none": (200, {"requests": []})},
                        down=["down"])
    out = asyncio.run(r.waiting())
    assert out == {"ctl": [req], "old": [req]}
    assert ("paired", "test") not in asked and ("info", "down") not in asked


def test_the_answer_is_kept_until_a_pairing_changes(monkeypatch):
    r, asked = _remotes(monkeypatch, {"ctl": {"control": True}}, {"ctl": (200, {"requests": [{"id": "r1"}]})})

    async def main():
        await r.waiting()
        await r.waiting()
        assert asked.count(("paired", "ctl")) == 1
        r.waiting_changed()
        await r.waiting()
        assert asked.count(("paired", "ctl")) == 2
        # Asked by several at once: one question.
        r.waiting_changed()
        await asyncio.gather(*(r.waiting() for _ in range(5)))
        assert asked.count(("paired", "ctl")) == 3
    asyncio.run(main())


def test_a_node_that_refuses_has_none(monkeypatch):
    r, _ = _remotes(monkeypatch, {"ctl": {"control": True}}, {"ctl": (403, {"requests": [{"id": "r1"}]})})
    assert asyncio.run(r.waiting()) == {}
