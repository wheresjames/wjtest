"""sharing/discover.py: a visible computer answers a scan over UDP with where to ask it to pair;
anything else is ignored. Over 127.0.0.1 (a scan's own targets: no broadcast on the test's
network). And the daemon: visible starts answering, not visible stops it."""

import asyncio
import json
import socket

from test_remote import API, run
from wjtest.sharing import discover


def test_a_scan_hears_each_visible_computer_once():
    async def main():
        a = await discover.answer(lambda: {"node": "lab1", "fingerprint": "aa", "port": 7311}, port=0, host="127.0.0.1")
        port = a.get_extra_info("sockname")[1]
        try:
            found = await discover.scan(port=port, wait=0.4, targets=["127.0.0.1", "127.0.0.1"])
        finally:
            a.close()
        assert [(x["node"], x["ip"], x["fingerprint"]) for x in found] == [("lab1", "127.0.0.1", "aa")]
        assert "wjtest" not in found[0] and "v" not in found[0]
        # Nothing answers any more.
        assert await discover.scan(port=port, wait=0.3, targets=["127.0.0.1"]) == []
    asyncio.run(main())


def test_anything_but_a_scan_goes_unanswered():
    async def main():
        a = await discover.answer(lambda: {"node": "lab1", "fingerprint": "aa"}, port=0, host="127.0.0.1")
        port = a.get_extra_info("sockname")[1]
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.settimeout(0.4)
        try:
            for junk in (b"hello", b"[1,2]", json.dumps({"wjtest": "visible"}).encode(), b"\xff" * 3000):
                s.sendto(junk, ("127.0.0.1", port))
                try:
                    s.recvfrom(4096)
                    raise AssertionError(f"answered {junk[:20]!r}")
                except TimeoutError:
                    pass
        finally:
            s.close()
            a.close()
    asyncio.run(main())


def test_broadcast_addresses_start_with_everyone():
    assert discover.broadcast_addresses()[0] == "255.255.255.255"


def test_a_visible_daemon_answers_with_what_pairing_needs(tmp_path):
    async def body(net):
        assert net.node.beacon is None
        assert (await net.n.post(f"{API}/sharing/visible", json={"seconds": 120})).status == 200
        port = net.node.beacon.get_extra_info("sockname")[1]
        found = await discover.scan(port=port, wait=0.4, targets=["127.0.0.1"])
        assert len(found) == 1
        x = found[0]
        assert x["fingerprint"] == net.node.identity.fingerprint and x["node"] == net.node.node_name
        assert x["pair_port"] == net.node.enrol_bound and x["port"] == net.node.listen_port and x["until"] > 0
        st = await (await net.n.get(f"{API}/sharing")).json()
        assert st["visible_until"] > 0 and st["name"] == net.node.node_name
        assert (await net.n.post(f"{API}/sharing/visible", json={"seconds": 0})).status == 200
        assert net.node.beacon is None
        assert await discover.scan(port=port, wait=0.3, targets=["127.0.0.1"]) == []
        assert (await (await net.n.get(f"{API}/sharing")).json())["visible_until"] == 0
    run(tmp_path, body)


def test_a_scan_asks_each_address_of_its_networks_too(monkeypatch):
    """A stateful firewall here lets in only answers from addresses asked: each one, besides the
    broadcasts; a network bigger than a /22 by its broadcast only; bridges for VMs not at all."""
    monkeypatch.setattr(discover, "ipv4_networks", lambda: [("wlan0", "192.0.2.8", 24), ("eth1", "10.1.0.5", 16),
                                                             ("docker0", "172.17.0.1", 16), ("wg0", "198.51.100.1", 24)])
    t = discover.scan_targets()
    assert t[:4] == ["255.255.255.255", "192.0.2.255", "10.1.255.255", "192.0.2.1"]
    assert "192.0.2.8" not in t and "192.0.2.254" in t and "192.0.2.0" not in t
    assert not [x for x in t if x.startswith(("10.1.0.", "172.17.", "198.51.100."))]
    assert len(t) == 3 + 253
