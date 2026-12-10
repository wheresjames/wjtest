"""Where tests run (placement.py): the preferred order, and which computer a plain machine name
lands on, with the reasons the others were skipped. The decision is pure; the daemon's side is
GET /placement."""

from __future__ import annotations

import asyncio

from test_remote import API, Net
from wjtest import config
from wjtest.catalog import placement
from wjtest.catalog.placement import Location


def m(name, *, built=True, native=True, can_start=True, reason="", blueprint="debian-13", desktop="xfce", arch="x86_64"):
    return {"name": name, "defined": True, "built": built, "native": native, "can_start": can_start, "reason": reason,
            "blueprint": blueprint, "desktop": desktop, "arch": arch}


def loc(name, *machines, online=True):
    return Location(name, online=online, error="" if online else "timed out", info={"machines": list(machines)})


def states(verdicts):
    return [(v.location.name, v.state) for v in verdicts]


def test_the_first_in_order_that_can_start_now():
    locs = [loc("local", m("deb", can_start=False, reason="memory: 6144 MiB needed, 2000 MiB free")),
            loc("lab1", online=False), loc("mac1", m("deb", arch="aarch64", blueprint="debian-13")), loc("lab2", m("deb"))]
    chosen, v = placement.decide("deb", locs)
    # mac1 has the same name for an aarch64 machine: not the same machine as local's x86_64 one.
    assert chosen.name == "lab2" and chosen.ref("deb") == "lab2/deb"
    assert states(v) == [("local", "candidate"), ("lab1", "skipped"), ("mac1", "skipped"), ("lab2", "chosen")]
    assert "different machine" in v[2].reason and "busy: memory" in v[0].reason


def test_nothing_free_queues_on_the_first_that_runs_it():
    locs = [loc("local"), loc("mac1", m("mac", blueprint="macos-15", arch="aarch64", can_start=False, reason="no free macos slot (2 of 2 in use)")),
            loc("mac2", m("mac", blueprint="macos-15", arch="aarch64", can_start=False, reason="1 queued"))]
    chosen, v = placement.decide("mac", locs)
    assert chosen.name == "mac1" and v[1].state == "queue" and "macos slot" in v[1].reason
    assert v[0].reason == "not defined there"


def test_emulated_only_when_asked_and_nowhere_explains():
    locs = [loc("mac1", m("fed", native=False, arch="x86_64")), loc("local", m("fed", built=False))]
    chosen, v = placement.decide("fed", locs)
    assert chosen is None and "would be emulated" in v[0].reason and v[1].reason == "not built there"
    assert placement.decide("fed", locs, emulated=True)[0].name == "mac1"
    text = placement.explain("fed", v)
    assert "no computer can run it" in text and "mac1:" in text


def test_preferred_order_is_kept_in_config(tmp_path, monkeypatch):
    monkeypatch.setenv("WJTEST_CONFIG", str(tmp_path))
    assert placement.ordered(["mac1", "lab1"]) == ["local", "mac1", "lab1"]       # default: this machine first
    placement.set_order(["mac1", "local", "gone"])
    assert config.settings("placement")["order"] == ["mac1", "local", "gone"]
    assert placement.ordered(["mac1", "lab1"]) == ["mac1", "local", "lab1"]        # unknown names dropped, unlisted after
    placement.set_order([])
    assert "order" not in config.settings("placement")


def test_the_daemon_answers_where_a_lease_could_start(tmp_path):
    async def go():
        net = await Net().start(tmp_path)
        try:
            r = await net.n.get(f"{API}/placement?machine=ubuntu-gnome,nope")
            assert r.status == 200, await r.text()
            x = await r.json()
            by = {mm["name"]: mm for mm in x["machines"]}
            assert by["nope"] == {"name": "nope", "defined": False}
            u = by["ubuntu-gnome"]
            assert u["built"] and u["can_start"] and u["reason"] == "" and x["free_mb"] > 0
            # The lease limit is for paired computers: the node's own user has memory only.
            net.node.leases.per_user = 1
            await net.n.post(f"{API}/leases", json={"target": "qemu:ubuntu-gnome"})
            x = await (await net.n.get(f"{API}/placement?machine=ubuntu-gnome")).json()
            assert x["machines"][0]["can_start"] and x["per_user"] == 0
            p = net.node.placement(["ubuntu-gnome"], "lab-pc", remote=True)       # a paired computer's view
            assert p["per_user"] == 1 and p["machines"][0]["can_start"]
        finally:
            await net.close()
    asyncio.run(go())
