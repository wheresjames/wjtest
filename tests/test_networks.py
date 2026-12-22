"""Networks (wjtest network): who is on one and by what name and address, the faults between its
members, the steps of a test across groups, what it is refused for, agents' own; and between
computers, whose part is whose, which packet goes where, and what is left alone or removed. The
engine is a stand-in: examples/shop is the check on a real one."""

import asyncio
import json
import struct
import subprocess
import sys
import time

import pytest

from test_groups import Part, group, network
from test_remote import API, run as with_net
from wjtest import agents, config, project, ui
from wjtest.cli import dispatch as cli
from wjtest.cli import networkcmds, termcmd, testcmd
from wjtest.client import DaemonError
from wjtest.daemon import netlinks, server
from wjtest.network import faults, switch
from wjtest.providers import qemu
from wjtest.run import grouppart, groups, groupsteps, grouptest, netpart, networks, netvm

TOML = """
[groups.db]
on = "image:postgres:17"
[groups.app]
on = "image:alpine"
count = 3
command = "serve"
[networks.shop]
members = ["db", "app"]
[networks.shop.test]
steps = "kill db; until 1s exec app1,app3 true; split db,app1-2 app3; heal"
[targets]
networks = ["shop"]
"""


@pytest.fixture
def layout():
    lay = config.Layout()
    lay.init()
    return lay


@pytest.fixture
def shop(layout):
    """A network with the groups db (one node) and app (three)."""
    db = group(layout, 1, name="db", network_name="shop")
    app = group(layout, 3, name="app", network_name="shop")
    net = network(layout, "shop")
    for g in (db, app):
        g._network = net
        net._groups[g.name] = g
    return net


def do(net, text):
    for s in groupsteps.parse(text, net.words()):
        net.step(s)


def called(part, op):
    return [kw for o, kw in part.calls if o == op]


# ---- names and addresses -----------------------------------------------------------------------------

def test_a_range_avoids_every_one_in_use():
    for _ in range(20):
        r = networks.free_range(["10.0.0.0/9", "10.200.0.0/14", "172.16.0.0/12"])
        assert r.startswith("10.") and int(r.split(".")[1]) >= 128 and int(r.split(".")[1]) not in range(200, 204) and r.endswith("/20")
    assert networks.free_range(["10.0.0.0/8", "172.16.0.0/12"]).startswith("192.168.")
    with pytest.raises(ui.Fatal, match="no private address range"):
        networks.free_range(["10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"])


def test_every_member_has_a_name_and_an_address_of_its_own(shop):
    m = shop.rec["members"]
    assert list(m) == ["db", "app1", "app2", "app3"] and [x["ip"] for x in m.values()] == [f"10.5.1.{i}" for i in (10, 11, 12, 13)]
    assert {"ip": "10.5.1.10", "names": ["db.shop.test", "db"]} in shop.names()
    # Who comes later is told to the switch; an address given back is the last to be given again.
    client = shop.join({"client": {"at": "local", "kind": "terminal", "container": "c1", "pid": 1}})["client"]
    assert client["ip"] == "10.5.1.14" and any("client" in x["names"] for x in shop._parts["local"].last("names")["names"])
    shop.leave(["app1"])
    assert not any("app1" in x["names"] for x in shop._parts["local"].last("names")["names"])
    assert shop.join({"other": {"at": "local", "kind": "run", "container": "c2", "pid": 1}})["other"]["ip"] == "10.5.1.15"
    shop.rec["last"]["local"] = networks.LAST_HOST
    networks.write_record(shop.layout, shop.rec)
    assert shop.join({"more": {"at": "local", "kind": "run", "container": "c3", "pid": 1}})["more"]["ip"] == "10.5.1.11"


def test_a_name_that_is_taken_is_refused_or_numbered(shop):
    row = {"at": "local", "kind": "terminal", "container": "c", "pid": 1}
    with pytest.raises(ui.Fatal, match="shop has db already .a node of the group db"):
        shop.join({"db": row})
    assert list(shop.join({"db": row}, number=True)) == ["db-2"]
    shop.taken(["db"], but_group="db")                       # its own group may come again


def test_in_a_groups_own_network_its_nodes_have_both_names(layout):
    names = [x["names"] for x in group(layout, 2).network.names()]
    assert names == [["cluster1.cluster.test", "cluster1", "node1"], ["cluster2.cluster.test", "cluster2", "node2"]]


def test_a_terminal_whose_container_is_gone_leaves_its_name(shop, monkeypatch):
    monkeypatch.setattr("wjtest.util.engine", lambda: "eng")
    monkeypatch.setattr(netpart, "there", lambda e: {"c-here"})
    monkeypatch.setattr("wjtest.host.hostos.pid_alive", lambda pid: pid == 7)
    shop.join({"here": {"at": "local", "kind": "terminal", "container": "c-here"}})
    shop.join({"starting": {"at": "local", "kind": "terminal", "container": "c-soon", "pid": 7}})
    shop.join({"gone": {"at": "local", "kind": "terminal", "container": "c-gone"}})
    shop.fault("split", sides=[["gone", "db"], ["app1"]])
    shop.tidy()
    assert set(shop.rec["members"]) == {"db", "app1", "app2", "app3", "here", "starting"} and shop.rec["faults"]["split"] == [["db"], ["app1"]]


def test_outside_names_go_on_unless_there_is_no_way_out():
    at = ("10.5.1.0/24", "10.5.0.0/20", "10.5.1.2")
    assert "--no-resolv" not in switch.serve("shop.test", False, *at)
    assert {"--no-resolv", "--address=/#/"} <= set(switch.serve("shop.test", True, *at))
    assert switch.text([{"ip": "10.5.1.10", "names": ["db.shop.test", "db"]}]) == "10.5.1.10 db.shop.test db\n"


# ---- steps by name ---------------------------------------------------------------------------------------

def test_steps_name_a_networks_nodes():
    among = networks.words({"db": ["db"], "app": ["app1", "app2", "app3"]}, ["client"])
    s = groupsteps.parse("kill db; netdown app; split db,app1-2 app3,client; exec all true", among)
    assert s[0].nodes == ["db"] and s[1].nodes == ["app1", "app2", "app3"] and s[2].sides == [["db", "app1", "app2"], ["app3", "client"]]
    assert s[3].nodes == ["db", "app1", "app2", "app3", "client"]
    for bad in ("kill 1", "kill app4", "kill app2-9", "split app app1"):
        with pytest.raises(groupsteps.StepError):
            groupsteps.parse(bad, among)


def test_a_step_reaches_the_groups_its_nodes_are_of(shop):
    db, app = shop.groups()["db"], shop.groups()["app"]
    do(shop, "kill db,app2")
    assert called(db._parts["local"], "act") == [{"nodes": [1], "verb": "kill"}] and called(app._parts["local"], "act") == [{"nodes": [2], "verb": "kill"}]
    assert shop.marks()["off"] == {"db": "kill", "app2": "kill"}
    with pytest.raises(groups.StepFailed, match="on app3: exit status 3"):
        do(shop, "exec app3 false")
    assert [(who, text) for _, who, text in shop.logs(["db", "app2"])] == [("db", "line of 1"), ("app2", "line of 2")]


def test_faults_are_between_members_of_any_kind(shop):
    shop.join({"client": {"at": "local", "kind": "terminal", "container": "c1", "pid": 1}})
    do(shop, "split db,app1 app2,client; net client delay=50ms")
    ip = {k: m["ip"] for k, m in shop.rec["members"].items()}
    assert shop.net("db")["block"] == [ip["app2"], ip["client"]] and shop.net("app3")["block"] == []
    last = shop._parts["local"].last("shape")["members"]
    assert last == [{"container": "c1", "net": shop.net("client")}] and shop.in_force("client") == "split, delay=50ms"
    assert shop.groups()["app"].faults_in_force() == {1: "split", 2: "split"}
    with pytest.raises(ui.Fatal, match="client is no group's node"):
        do(shop, "kill client")


def test_a_crash_in_any_group_is_seen(shop):
    w = grouptest.Watch(shop, False)
    db, app = (shop.groups()[g]._parts["local"] for g in ("db", "app"))
    do(shop, "kill db")
    db.states["1"], app.states["3"] = {"state": "exited", "exit": 137}, {"state": "exited", "exit": 1}
    w.look()
    assert w.exited == {"app3": 1}


# ---- VMs -----------------------------------------------------------------------------------------------------

class Guest:
    name, os, physical, ref = "debian-13-xfce", "linux", False, "debian-13-xfce/a"


@pytest.fixture
def vm(layout, monkeypatch):
    """A VM made for the network shop; what is asked over SSH is kept in told."""
    folder = layout.instances / Guest.ref
    folder.mkdir(parents=True)
    (folder / "instance.json").write_text(json.dumps({"network": "shop", "as": ""}))
    monkeypatch.setattr("wjtest.util.need_engine", lambda: "eng")
    monkeypatch.setattr("wjtest.util.engine", lambda: None)
    monkeypatch.setattr(switch, "plugged", lambda e, nid, mac: None)
    monkeypatch.setattr(netvm, "refusal", lambda g: "")
    monkeypatch.setattr(qemu, "network_of", lambda g: True)
    Guest.told = []
    monkeypatch.setattr(netvm, "tell", lambda net, ref: Guest.told.append([x["names"][1] for x in net.names()]))
    monkeypatch.setattr(netvm, "untell", lambda lay, ref: Guest.told.append(None))
    return Guest


def on_shop(monkeypatch, net):
    """The network as every command finds it, with the same stand-ins for its parts."""
    monkeypatch.setattr(networks.Network, "part", lambda self, at: net._parts[at])


def test_a_vm_joins_with_an_address_that_stays_its_own(shop, layout, vm, monkeypatch):
    on_shop(monkeypatch, shop)
    net, name = netvm.join(layout, vm, "shop")
    row = net.rec["members"][name]
    assert name == "debian-13-xfce" and row["ip"] == "10.5.1.14" and row["mac"] == netvm.mac_of(vm.ref)
    assert shop._parts["local"].last("names")["cards"] == [{"mac": row["mac"], "ip": "10.5.1.14"}]
    # Stopped, it keeps both; the next start finds them.
    net.tidy()
    assert netvm.join(layout, vm, "shop")[1] == name and netvm.place(layout, vm.ref)["ip"] == "10.5.1.14"
    # Discarded, they are free again.
    (layout.instances / vm.ref / "instance.json").unlink()
    netvm.gone(layout, "shop")
    assert name not in networks.read_record(layout, "shop")["members"]


def test_a_vm_that_cant_be_connected_is_not_left_on_the_network(shop, layout, vm, monkeypatch):
    on_shop(monkeypatch, shop)

    def no(e, nid, mac):
        raise ui.Fatal("Docker Desktop")
    monkeypatch.setattr(switch, "plugged", no)
    with pytest.raises(ui.Fatal, match="Docker Desktop"):
        netvm.join(layout, vm, "shop")
    assert set(networks.read_record(layout, "shop")["members"]) == {"db", "app1", "app2", "app3"}


def test_a_vm_starts_without_a_network_that_is_not_up(layout, vm):
    assert netvm.join(layout, vm, "shop") is None
    assert netvm.place(layout, vm.ref) == {"network": "shop", "up": False, "name": "", "ip": "", "faults": ""}


def test_a_switch_started_again_has_the_card_address_its_vms_know(layout, monkeypatch):
    calls = []
    monkeypatch.setattr(switch, "image", lambda e: "i")
    monkeypatch.setattr(switch.subprocess, "run", lambda argv, **k: calls.append(argv) or subprocess.CompletedProcess(argv, 0, "", ""))
    for ip in ("10.1.1.2", "10.1.2.2"):
        switch.start("docker", "s", "shop", "n", ip, "shop.test", False, [], [], "10.1.1.0/24", "10.1.0.0/20")
    macs = [c[c.index("--mac-address") + 1] for c in calls if "run" in c]
    assert macs == ["02:57:0a:01:01:02", "02:57:0a:01:02:02"]


def test_a_vms_faults_are_set_in_the_switch(shop, layout, vm, monkeypatch):
    on_shop(monkeypatch, shop)
    net, name = netvm.join(layout, vm, "shop", "client")
    net.fault("split", sides=[["client"], ["db"]])
    assert {"vm": "14", "net": net.net("client")} in shop._parts["local"].last("shape")["members"]
    done = []
    monkeypatch.setattr(switch, "faults", lambda e, nid, n, script: done.append((nid, n, script)))
    netpart.shape("eng", "shop", [{"vm": "14", "net": net.net("client")}])
    (nid, n, script), = done
    assert (nid, n) == ("shop", 14) and "ip daddr { 10.5.1.10 } drop" in script and "ip link set p14 up" in script
    assert "ip link set p14 down" in faults.vm_script({"down": True, "block": ["10.5.1.10"]}, 14)
    assert "netem delay 5ms 1ms loss 2%" in faults.vm_script({"qdisc": {"delay": "5ms", "jitter": "1ms", "loss": "2%"}}, 14)


def test_names_are_told_to_vms_that_have_started_and_taken_back_at_the_end(shop, layout, vm, monkeypatch):
    on_shop(monkeypatch, shop)
    net, name = netvm.join(layout, vm, "shop")
    net.join({"early": {"at": "local", "kind": "terminal", "container": "c", "pid": 1}})
    assert vm.told == []                                 # it doesn't answer yet: it is told once it does
    with net.changing() as rec:
        rec["members"][name]["ready"] = True
    net.join({"late": {"at": "local", "kind": "terminal", "container": "c", "pid": 1}})
    assert vm.told[-1][-2:] == ["early", "late"]
    net._groups = shop.groups()
    net.down()
    assert vm.told[-1] is None


def test_what_a_vm_is_told_replaces_what_it_was_told_before(shop, layout, vm, monkeypatch, tmp_path):
    on_shop(monkeypatch, shop)
    net, name = netvm.join(layout, vm, "shop", "client")
    text = netvm.knows(net, name)
    script = netvm.WRITE.replace("/etc/", f"{tmp_path}/")
    (tmp_path / "hosts").write_text("127.0.0.1 localhost\n")

    def write(given):
        subprocess.run(["sh", "-c", script], input=given, text=True, check=True)
        return (tmp_path / "hosts").read_text(), (tmp_path / "environment").read_text()
    write(text.replace("10.5.1.10", "10.9.9.9"))
    hosts, env = write(text)
    assert hosts.startswith("127.0.0.1 localhost\n") and "10.9.9.9" not in hosts and hosts.count("db.shop.test") == 1
    assert "10.5.1.14 client.shop.test client\n" in hosts and "WJTEST_NODE_IP=10.5.1.14\n" in env and "WJTEST_NODE_NAME=client\n" in env
    assert write(".\n") == ("127.0.0.1 localhost\n", "")


def test_the_card_connects_again_by_itself_with_every_qemu_that_can(monkeypatch):
    card = ("52:54:00:aa:bb:cc", "/a,b/net")
    for version, again in (("11.1.0", "reconnect-ms=1000"), ("9.2.0", "reconnect-ms=1000"), ("8.2.2", "reconnect=1")):
        monkeypatch.setattr(qemu, "qemu_version", lambda v=version: v)
        args = qemu.network_card("virtio-net-pci", card)
        assert f",{again}," in args[1] and args[1].endswith("addr.path=/a,,b/net") and args[3] == "virtio-net-pci,netdev=wjnet,mac=52:54:00:aa:bb:cc"
    assert qemu.network_card("e1000", None) == []


@pytest.mark.parametrize("fails", [False, True])
def test_a_network_made_with_a_vm_keeps_it_when_its_groups_are_started(shop, layout, vm, monkeypatch, tmp_path, fails):
    on_shop(monkeypatch, shop)
    netvm.join(layout, vm, "shop")
    with shop.changing() as rec:
        rec["root"] = ""
    monkeypatch.setattr(networks.Network, "groups", lambda self: shop._groups)
    started = []

    def up(d, *a):
        started.append(d.name)
        if fails:
            raise ui.Fatal("not ready")
    monkeypatch.setattr(groups, "up", up)
    d = networks.Definition("shop", [define_("db")])
    if fails:
        with pytest.raises(ui.Fatal, match="group db: not ready"):
            networks.up(d, None, tmp_path, layout)
        assert called(shop._groups["db"]._parts["local"], "remove") and not called(shop._groups["app"]._parts["local"], "remove")
    else:
        networks.up(d, None, tmp_path, layout)
    assert started == ["db"] and "debian-13-xfce" in networks.read_record(layout, "shop")["members"]
    assert not called(shop._parts["local"], "down")
    with pytest.raises(ui.Fatal, match="is up from"):          # a test is on a network of its own
        networks.up(d, None, tmp_path, layout, tmp_path / "log")


def define_(name):
    return groups.definition(name, {"on": "image:x", "command": "x", "network": "shop"})


def test_which_vms_can_join(monkeypatch):
    monkeypatch.setattr(netvm.hostos, "LINUX", True)
    monkeypatch.setattr(qemu, "qemu_version", lambda: "8.2.2")
    assert netvm.refusal(Guest) == ""
    assert "only Linux VMs" in netvm.refusal(type("W", (Guest,), {"os": "windows"}))
    monkeypatch.setattr(qemu, "qemu_version", lambda: "7.2.9")
    assert "8.0" in netvm.refusal(Guest)
    monkeypatch.setattr(netvm.hostos, "LINUX", False)
    assert "Linux computer" in netvm.refusal(Guest)


def test_a_vm_is_refused_before_it_starts(shop, layout, vm, monkeypatch):
    on_shop(monkeypatch, shop)
    with pytest.raises(ui.Fatal, match="has db already"):
        netvm.check(layout, vm, "shop", "db")
    monkeypatch.setattr(qemu, "network_of", lambda g: False)
    with pytest.raises(ui.Fatal, match="--internal"):
        netvm.check(layout, vm, "shop")
    with pytest.raises(agents.NotAllowed):
        netvm.check(layout, vm, "shop", agent="robot")


def test_a_running_vm_that_is_on_no_network_says_so(shop, layout, vm, monkeypatch):
    on_shop(monkeypatch, shop)
    assert not netvm.joined(layout, vm.ref, "shop")       # made for it, and never on it
    netvm.join(layout, vm, "shop")
    assert netvm.joined(layout, vm.ref, "shop") and not netvm.joined(layout, vm.ref, "web")


# ---- VMs on other computers --------------------------------------------------------------------------------

class Leases:
    """wjtestd's leases on another computer."""

    def __init__(self):
        self.asked, self.state, self.fails = [], "active", None

    def request(self, method, path, data=None, timeout=60):
        self.asked.append((method, path, data))
        if method == "GET":
            if isinstance(self.state, Exception):
                raise self.state
            return {"state": self.state}
        return {"id": "L1", "ref": "debian-13-xfce/a", "state": "queued"}


@pytest.fixture
def far(shop, layout, vm, monkeypatch):
    """The network shop with its part on lab1; every command finds it with these stand-ins."""
    with shop.changing() as rec:
        rec["parts"].append({"at": "lab1", "k": 2})
    shop._parts["lab1"] = Part()
    on_shop(monkeypatch, shop)
    c = Leases()
    monkeypatch.setattr(networks.Network, "client", property(lambda self: c))
    return c


def test_a_vm_leased_on_another_computer_is_a_member_there(shop, layout, far):
    body = {"target": "qemu:debian-13-xfce"}
    got = netvm.lease(far, layout, "lab1", body, "shop", "client")
    assert got["id"] == "L1" and far.asked[0] == ("POST", "/nodes/lab1/leases", {**body, "network": "shop"})
    row = networks.read_record(layout, "shop")["members"]["client"]
    assert (row["at"], row["ip"], row["lease"]) == ("lab1", "10.5.2.10", "L1")
    told = shop._parts["lab1"].last("names")
    assert told["cards"] == [{"mac": row["mac"], "ip": "10.5.2.10"}] and shop._parts["local"].last("names")["cards"] == []
    # A VM here with the same name is another one.
    assert netvm.join(layout, Guest, "shop")[1] == "debian-13-xfce"


def test_a_taken_name_is_refused_before_a_vm_is_leased(layout, far):
    with pytest.raises(ui.Fatal, match="has db already"):
        netvm.lease(far, layout, "lab1", {}, "shop", "db")
    assert far.asked == []


def test_a_lease_that_cant_be_put_on_the_network_is_given_back(shop, layout, far, monkeypatch):
    def no(self, members, number=False):
        raise ui.Fatal("no address")
    monkeypatch.setattr(networks.Network, "join", no)
    with pytest.raises(ui.Fatal, match="no address"):
        netvm.lease(far, layout, "lab1", {}, "shop")
    assert far.asked[-1][:2] == ("DELETE", "/nodes/lab1/leases/L1")


def test_a_vm_on_another_computer_stays_until_its_lease_ends(shop, layout, far):
    netvm.lease(far, layout, "lab1", {}, "shop", "client")
    net = networks.find(layout, "shop")
    for state in ("queued", "active", OSError("no way there"), DaemonError(502, "down")):
        far.state = state
        net.tidy()
        assert "client" in net.rec["members"], state
    far.state = DaemonError(404, "no lease")
    net.tidy()
    assert "client" not in net.rec["members"]
    netvm.lease(far, layout, "lab1", {}, "shop", "client")
    networks.left(layout, "lab1", "L2")
    assert "client" in networks.read_record(layout, "shop")["members"]
    networks.left(layout, "lab1", "L1")
    assert "client" not in networks.read_record(layout, "shop")["members"]


def test_a_member_is_free_of_the_faults_of_who_had_its_address(shop, layout, far, vm):
    netvm.lease(far, layout, "lab1", {}, "shop", "client")
    here, name = netvm.join(layout, vm, "shop")
    here.fault("split", sides=[[name, "client"], ["db"]])
    networks.left(layout, "lab1", "L1")
    networks.find(layout, "shop").leave([name])
    with shop.changing() as rec:
        rec["last"] = {}                                      # every other address has had its turn
    netvm.lease(far, layout, "lab1", {}, "shop", "other")
    netvm.join(layout, vm, "shop")
    for at in ("lab1", "local"):                              # the switch is told, though there is nothing to set
        x, = shop._parts[at].last("shape")["members"]
        assert x["vm"] in ("10", "14") and x["net"]["block"] == [] and not x["net"]["down"]
    assert {"group": "db", "n": 1, "net": {"route": ["10.5.0.0/20", "10.5.1.2"], "down": False, "block": [], "qdisc": {}}} in \
        [x for kw in called(shop._parts["local"], "shape") for x in kw["members"]]


def test_faults_reach_the_copy_and_its_vms_are_told_of_names_only(shop, layout, far, vm):
    netvm.lease(far, layout, "lab1", {}, "shop", "client")
    net = networks.find(layout, "shop")
    net.fault("netdown", ["client"])
    copy = shop._parts["lab1"].last("shape")["copy"]
    assert copy["faults"]["down"] == ["client"]
    networks.take_copy(layout, "shop.alice", "alice", {**copy, "faults": {"down": [], "split": [], "net": {}}})
    with networks.find(layout, "shop.alice").changing() as rec:
        rec["members"]["client"]["ready"] = True
    vm.told.clear()
    networks.take_copy(layout, "shop.alice", "alice", copy)
    assert networks.find(layout, "shop.alice").in_force("client") == "netdown" and vm.told == []


def test_a_computer_whose_part_is_broken_holds_up_only_its_own_members(shop, layout, far, monkeypatch, capsys):
    def broken(op, **kw):
        raise ui.Fatal("lab1: the switch of the network shop.alice is gone")
    monkeypatch.setattr(shop._parts["lab1"], "call", broken)
    net = networks.find(layout, "shop")
    net.join({"here": {"at": "local", "kind": "terminal", "container": "c", "pid": 1}})
    assert "The names there are as they were" in capsys.readouterr().err
    with pytest.raises(ui.Fatal, match="is gone"):
        netvm.lease(far, layout, "lab1", {}, "shop", "client")
    have = networks.read_record(layout, "shop")["members"]
    assert "here" in have and "client" not in have and far.asked[-1][0] == "DELETE"


def test_a_group_that_ran_out_of_time_leaves_its_names(shop, layout):
    groups.forget(layout, "app")
    shop.tidy()
    assert list(shop.rec["members"]) == ["db"]


def test_a_vm_on_a_network_past_its_time_is_told(shop, layout, vm, monkeypatch):
    on_shop(monkeypatch, shop)
    net, name = netvm.join(layout, vm, "shop")
    with net.changing() as rec:
        rec["members"][name]["ready"], rec["expires"] = True, 1
    monkeypatch.setattr(netpart, "expired", lambda e: [])
    assert networks.expire(layout, "eng") == ["shop"] and vm.told[-1] is None


def test_a_step_that_ends_on_an_unexpected_error_is_no_pass(shop, monkeypatch):
    import threading

    def lost(self, *a, **kw):
        raise ConnectionResetError("wjtestd")
    monkeypatch.setattr(networks.Network, "step", lost)
    rows = [{"result": "SKIP", "group": "Steps"}, {"result": "SKIP", "group": "Steps"}]

    class Log:
        def say(self, *a):
            pass
    grouptest.run_steps(shop, groupsteps.parse("heal; heal", shop.words()), Log(), rows, threading.Event())
    assert [x["result"] for x in rows] == ["ERROR", "SKIP"]


def test_a_command_and_the_state_of_a_vm_come_from_its_computer(shop, layout, far, monkeypatch):
    netvm.lease(far, layout, "lab1", {}, "shop", "client")
    net = networks.find(layout, "shop")
    assert net.execute("client", "true")["rc"] == 0
    assert shop._parts["lab1"].last("execute")["vm"] == "debian-13-xfce/a"
    monkeypatch.setattr(shop._parts["lab1"], "call", lambda op, **kw: {"debian-13-xfce/a": "running"})
    assert net.vm_states() == {"client": "running"}

    def away(op, **kw):
        raise networks.parts.Away("lab1: no answer")
    monkeypatch.setattr(shop._parts["lab1"], "call", away)
    assert net.vm_states() == {"client": "unknown"}


@pytest.fixture
def copy(shop, layout, far, monkeypatch):
    """What lab1 is sent, kept as lab1 keeps it: its part's id there."""
    netvm.lease(far, layout, "lab1", {}, "shop", "client")
    sent = networks.find(layout, "shop").copy("lab1")
    (layout.instances / Guest.ref / "instance.json").write_text(json.dumps({"network": "shop.alice"}))
    monkeypatch.setattr(networks.Network, "part", lambda self, at: Part())
    networks.take_copy(layout, "shop.alice", "alice", sent)
    return sent


def test_a_copy_has_only_its_own_computers_vms(copy, layout):
    assert "hub" not in copy and copy["members"]["client"]["at"] == "local" and copy["members"]["db"]["at"] == "hub"
    assert "lease" not in json.dumps(copy) and copy["parts"] == [{"at": "local", "k": 2}]
    assert [r["name"] for r in networks.records(layout)] == ["shop"]
    assert [r["name"] for r in networks.records(layout, copies=True)] == ["shop.alice"]


def test_a_vm_joins_by_the_copy_of_its_computer(copy, layout, vm):
    net, name = netvm.join(layout, vm, "shop.alice")
    assert name == "client" and net.switch_ip("local") == "10.5.2.2"
    text = netvm.knows(net, name)
    assert "10.5.2.10 client.shop.test client\n" in text and "db.shop.test" in text and "WJTEST_NETWORK=shop\n" in text
    net.tidy()                                              # who is on it isn't for this computer to say
    assert set(net.rec["members"]) == set(copy["members"])


def test_a_vm_that_has_started_is_told_what_changes(copy, layout, vm):
    networks.take_copy(layout, "shop.alice", "alice", copy)
    assert vm.told == []
    with networks.find(layout, "shop.alice").changing() as rec:
        rec["members"]["client"]["ready"] = True
    copy["members"]["late"] = {"at": "hub", "kind": "terminal", "ip": "10.5.1.99"}
    networks.take_copy(layout, "shop.alice", "alice", copy)
    assert vm.told[-1][-1] == "late"
    networks.drop_copy(layout, "shop.alice")
    assert vm.told[-1] is None and networks.records(layout, copies=True) == []


def test_a_vm_the_networks_computer_never_names_does_not_wait_for_ever(copy, layout, vm, monkeypatch):
    del copy["members"]["client"]
    networks.take_copy(layout, "shop.alice", "alice", copy)
    monkeypatch.setattr(netvm, "MEMBER_S", 0)
    with pytest.raises(ui.Fatal, match="alice has not put it on its network shop"):
        netvm.join(layout, vm, "shop.alice")


def test_only_vms_on_the_network_are_reached_through_its_part(copy, layout, vm, monkeypatch):
    monkeypatch.setattr(netvm, "execute", lambda lay, ref, command, timeout: {"rc": 0, "out": ref})
    assert netpart.execute("eng", "shop.alice", vm.ref, "true")["out"] == vm.ref
    assert netpart.vms("eng", "shop.alice") == {vm.ref: "stopped"}
    for ref in ("debian-13-xfce/other", "../x"):
        with pytest.raises(ui.Fatal, match="not on the network"):
            netpart.execute("eng", "shop.alice", ref, "true")


def test_a_lease_from_another_computer_joins_only_that_computers_network(copy, layout, vm):
    d = server.Daemon(layout)
    alice = server.Caller("alice", admin=True, remote=True)
    assert d.check_part(vm, "shop", alice) == {"network": "shop.alice"}
    for who, name, why in ((server.Caller("alice", admin=False, remote=True), "shop", "with control"),
                           (server.Caller("alice", admin=True, remote=True, device="phone"), "shop", "with control"),
                           (server.Caller("bob", admin=True, remote=True), "shop", "no part of bob's"),
                           (alice, "web", "no part of alice's"), (alice, "shop.alice", "no part of alice's")):
        with pytest.raises(server.Refused, match=why):
            d.check_part(vm, name, who)


def test_names_without_cards_leave_the_vms_connected(monkeypatch):
    ran = []
    monkeypatch.setattr(switch, "find", lambda e, nid: "s")
    monkeypatch.setattr(switch.subprocess, "run", lambda argv, **k: ran.append(argv) or subprocess.CompletedProcess(argv, 0, "", ""))
    switch.names("docker", "shop", [])
    assert not any(switch.CARDS in " ".join(a) for a in ran)
    switch.names("docker", "shop", [], [])
    assert any(switch.CARDS in " ".join(a) for a in ran)


# ---- the end ------------------------------------------------------------------------------------------------

def test_a_group_leaves_a_shared_network_and_ends_its_own(shop, layout):
    shop.groups()["app"].down()
    assert set(networks.read_record(layout, "shop")["members"]) == {"db"} and not called(shop._parts["local"], "down")
    g = group(layout, 2)
    part = g.network._parts["local"]
    real, networks.Network.part = networks.Network.part, lambda self, at: part
    try:
        g.down()
    finally:
        networks.Network.part = real
    assert called(part, "down") == [{}] and networks.read_record(layout, "cluster") is None and groups.read_record(layout, "cluster") is None


def test_a_network_that_ends_takes_its_groups_with_it(shop, layout):
    parts = [g._parts["local"] for g in shop.groups().values()]
    shop.down()
    assert all(called(p, "remove") for p in parts) and called(shop._parts["local"], "down") == [{}]
    assert groups.records(layout) == [] and networks.records(layout) == []


def test_other_containers_are_disconnected_not_removed(monkeypatch):
    class Ran:
        returncode, stderr = 0, ""

        def __init__(self, out=""):
            self.stdout = out
    ran = []

    def run(argv, **kw):
        ran.append(argv[1:])
        return Ran("wjtest-group-db-node1|db|\nterm-x||\nwjtest-net-shop-switch||shop\n" if argv[1:3] == ["ps", "-a"] else "")
    monkeypatch.setattr(netpart, "run", run)
    monkeypatch.setattr(grouppart, "remove", lambda e, gid: ran.append(["group", gid]))
    assert netpart.down("eng", "shop") == {"groups": 1, "disconnected": ["term-x"]}
    assert ["group", "db"] in ran and ["network", "disconnect", "-f", "wjtest-net-shop", "term-x"] in ran
    assert ["rm", "-f", "-v", "wjtest-net-shop-switch"] in ran and not any(a[0] == "rm" and "term-x" in a for a in ran)


# ---- wjtest.toml and the command line ----------------------------------------------------------------------------

def test_a_network_of_wjtest_toml(tmp_path, monkeypatch, layout):
    (tmp_path / "wjtest.toml").write_text(TOML)
    monkeypatch.chdir(tmp_path)
    p = project.find(tmp_path)
    assert project.unknown_keys(p.data) == []
    _, d, has, *_ = networkcmds.asked("test", [])
    assert has and d.name == "shop" and [(m.name, m.network, m.count) for m in d.members] == [("db", "shop", 1), ("app", "shop", 3)]
    picked = testcmd.split_targets([], p, layout)[1]
    assert picked == ["shop"] and picked[0].kind == "network" == testcmd.split_targets(["network:shop"], p, layout)[1][0].kind


@pytest.mark.parametrize("old,new,why", [
    ('members = ["db", "app"]', 'members = ["db", "web"]', r"no \[groups.web\]"),
    ('members = ["db", "app"]', 'members = ["db", "db"]', "named twice"),
    ('[groups.db]', '[groups.app1]', r"no \[groups.db\]"),
    ('steps = "kill db', 'steps = "kill 1', "no such name"),
    ('steps = "', 'command = "x"\nsteps = "', "has no command"),
])
def test_a_network_that_cant_be_is_refused_before_anything_starts(tmp_path, monkeypatch, old, new, why):
    assert old in TOML
    (tmp_path / "wjtest.toml").write_text(TOML.replace(old, new))
    monkeypatch.chdir(tmp_path)
    with pytest.raises(ui.Fatal, match=why):
        networkcmds.asked("test", [])


def test_two_nodes_with_one_name_are_refused(tmp_path, monkeypatch):
    (tmp_path / "wjtest.toml").write_text(TOML.replace("groups.db", "groups.app1").replace('"db", "app"', '"app1", "app"'))
    monkeypatch.chdir(tmp_path)
    with pytest.raises(ui.Fatal, match="two of its nodes would be called app1"):
        networkcmds.asked("up", [])


def test_the_example_can_be_read():
    from pathlib import Path
    p = project.find(Path(__file__).parent.parent / "examples" / "shop")
    assert project.unknown_keys(p.data) == []
    d = networks.definition("shop", p, testing=True)
    assert d.members[0].stock and len(groupsteps.parse(d.test["steps"], networks.of(d))) > 10


def test_a_terminal_on_a_network_is_a_containers_and_not_kept(capsys):
    for argv in (["--on", "alpine:3", "--as", "x"], ["--on", "alpine:3", "--network", "shop", "--keep"]):
        with pytest.raises(SystemExit):
            termcmd.parse(argv)
    assert "--as: its name on a network" in capsys.readouterr().err


def test_what_down_would_remove(shop, layout, capsys):
    assert cli.main(["network", "down", "shop", "--dry-run"]) == 0 and "db, app1" in capsys.readouterr().out
    assert networks.read_record(layout, "shop")


def test_a_target_without_network_access_joins_only_a_network_without_a_way_out(shop, layout):
    with pytest.raises(ui.Fatal, match="--internal"):
        networks.Seat(layout, "shop", "run", "c1", default="debian", allowed=False)
    assert "debian" not in networks.read_record(layout, "shop")["members"]


# ---- agents ---------------------------------------------------------------------------------------------------

def test_an_agent_uses_only_the_networks_it_made(shop, layout, monkeypatch):
    monkeypatch.setenv("WJTEST_AGENT", "robot")
    for argv in (["network", "down", "shop"], ["network", "netdown", "shop/db"], ["network", "do", "shop", "kill db"], ["network", "down", "--all"]):
        assert cli.main(argv) == ui.REFUSED, argv
    with pytest.raises(ui.Fatal, match="joining the network shop"):
        networks.to_join(layout, "shop")
    agents.check(["network", "ps"], layout, "robot")
    agents.made(layout, "robot", "network:shop")
    agents.check(["network", "netdown", "shop/db"], layout, "robot")
    assert networks.to_join(layout, "shop").name == "shop"
    for request in (("DELETE", "/networks/links/shop"), ("PATCH", "/networks/shop"), ("DELETE", "/networks/shop")):
        agents.check_request(*request, layout, "robot", lambda k: k == "network:shop")
        with pytest.raises(agents.NotAllowed):
            agents.check_request(*request, layout, "robot", lambda k: False)


# ---- several computers --------------------------------------------------------------------------------------------

def test_a_member_on_another_computer_is_reached_through_the_switch(layout):
    net = network(layout, "shop", ("local", "lab1"))
    net.join({"db": {"at": "lab1", "kind": "group", "group": "db", "n": 1}})
    assert net.rec["members"]["db"]["ip"] == "10.5.2.10" and net.net("db")["route"] == ["10.5.0.0/20", "10.5.2.2"]
    assert all(isinstance(p, Part) and p.last("names") for p in net._parts.values())          # both switches know it


def test_a_network_that_grows_gives_its_members_the_way_there(shop, monkeypatch):
    monkeypatch.setattr(networks.Network, "link_up", lambda self: None)
    shop._parts["lab1"] = Part()
    shop.extend(["local", "lab1"], {"lab1": ["192.168.0.0/24"]})
    up = shop._parts["lab1"].last("up")
    assert up["subnet"] == "10.5.2.0/24" and up["ip"] == "10.5.2.2" and any("db" in x["names"] for x in up["names"])
    told = shop._parts["local"].last("shape")["members"]
    assert len(told) == 4 and all(x["net"]["route"] == ["10.5.0.0/20", "10.5.1.2"] for x in told)
    with pytest.raises(ui.Fatal, match="in use on lab2"):
        shop.extend(["lab2"], {"lab2": ["10.5.8.0/24"]})
    assert [p["at"] for p in shop.rec["parts"]] == ["local", "lab1"]


def test_packets_come_out_whole_however_the_stream_is_cut():
    sent = [b"", b"a" * 1400, b"b", b"c" * 300]
    stream = b"".join(struct.pack("!H", len(p)) + p for p in sent)
    for size in (1, 2, 3, 700, len(stream)):
        p, got = netlinks.Packets(), []
        for i in range(0, len(stream), size):
            got += p.feed(stream[i:i + size])
        assert got == sent and not p.buf


def test_a_part_here_is_for_computers_with_control_and_their_own(tmp_path, monkeypatch):
    seen = []

    def up(e, nid, subnet, expires, hub=""):
        seen.append((e, nid, subnet, hub))
        return {}
    monkeypatch.setitem(netpart.OPS, "up", up)
    monkeypatch.setattr("wjtest.util.need_engine", lambda: "eng")

    async def refused(net):
        await net.enrol_alice()
        r = await net.alice.post(f"{API}/nodes/lab1/networks/shop/up", json={"subnet": "10.5.2.0/24", "expires": 1})
        assert r.status == 403 and "control" in await r.text()
        r = await net.n.post(f"{API}/networks/shop/up", json={})
        assert r.status == 403

    async def body(net):
        await net.enrol_alice(admin=True)
        at = f"{API}/nodes/lab1/networks"
        r = await net.alice.post(f"{at}/shop/up", json={"subnet": "10.5.2.0/24", "expires": 1, "hub": "bob"})
        assert r.status == 200, await r.text()
        assert seen == [("eng", "shop.alice", "10.5.2.0/24", "alice")]                 # hers, whatever she says
        assert (await net.alice.post(f"{at}/shop/up", json={"nid": "shop.bob", "subnet": "x", "expires": 1})).status == 400
        assert (await net.alice.post(f"{at}/shop/up", json={"colour": 1})).status == 400
        assert (await net.alice.post(f"{at}/shop/listing", json={})).status == 404
        assert (await net.alice.post(f"{at}/Not%20one/up", json={"subnet": "x", "expires": 1})).status == 400
        assert (await net.alice.post(f"{API}/nodes/lab1/groups/shop/image?name=debian:13", data=b"x")).status == 400
        assert len(seen) == 1
        assert (await net.alice.get(f"{at}/links/shop")).status == 403                   # its own networks' links
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    with_net(tmp_path / "a", refused)
    with_net(tmp_path / "b", body)


FAKE_GATEWAY = """
import struct, sys
me, to, log = sys.argv[1:4]
def packet(src, dst, text):
    ip = lambda a: bytes(map(int, a.split(".")))
    return bytes([0x45]) + bytes(11) + ip(src) + ip(dst) + text
out = sys.stdout.buffer
send = lambda p: (out.write(struct.pack("!H", len(p)) + p), out.flush())
send(b"")
src = sys.stdin.buffer
sent = 0
import threading, time
def talk():
    while True:
        send(packet(me, to, b"from " + me.encode())); time.sleep(0.05)
threading.Thread(target=talk, daemon=True).start()
while len(h := src.read(2)) == 2:
    p = src.read(struct.unpack("!H", h)[0])
    with open(log, "ab") as f:
        f.write(p[20:] + b" to " + ".".join(map(str, p[16:20])).encode() + b"\\n")
"""


def test_a_network_is_seen_and_disturbed_by_this_computers_user_only(tmp_path, monkeypatch):
    monkeypatch.setattr("wjtest.util.engine", lambda: "eng")
    monkeypatch.setattr(netpart, "there", lambda e: {"term-1"})
    parts = {}
    monkeypatch.setattr(networks.Network, "part", lambda self, at: parts.setdefault(at, Part()))
    monkeypatch.setattr(groups.Group, "part", lambda self, at: parts.setdefault(at, Part()))

    async def body(net):
        await net.enrol_alice(admin=True)
        lay = net.alice_d.layout
        group(lay, 2, name="app", network_name="shop")
        shop = network(lay, "shop")
        shop.join({"client": {"at": "local", "kind": "terminal", "container": "term-1"}, "old": {"at": "local", "kind": "terminal", "container": "term-0"}})
        networks.write_record(lay, {**shop.fresh(), "name": "lan.bob", "hub": "bob"})
        at = f"{API}/networks"
        listed = {x["name"]: x for x in await (await net.alice.get(at)).json()}
        assert (listed["shop"]["hub"], listed["lan"]["hub"]) == ("", "bob")
        assert {"name": "client", "kind": "terminal", "at": "local", "group": "", "ip": "10.5.1.12", "on": "term-1"} in listed["shop"]["members"]
        # Its state: what is gone isn't shown, and leaves the record to the next command.
        got = await (await net.alice.get(f"{at}/shop")).json()
        assert [(m["name"], m["state"]) for m in got["members"]] == [("app1", "running"), ("app2", "running"), ("client", "running")]
        assert "old" in networks.read_record(lay, "shop")["members"]
        for fault in ("netdown app1", "split app1 app2,client", "net client delay=200ms"):
            r = await net.alice.patch(f"{at}/shop", json={"fault": fault})
            assert r.status == 200, await r.text()
        got = await (await net.alice.get(f"{at}/shop")).json()
        assert got["split"] == [["app1"], ["app2", "client"]]
        assert [m["faults"] for m in got["members"]] == ["netdown, split", "split", "split, delay=200ms"]
        for bad in ("kill app1", "exec app1 id", "netdown app9", "heal; heal", "", None):
            assert (await net.alice.patch(f"{at}/shop", json={"fault": bad})).status == 409, bad
        assert (await net.alice.get(f"{at}/shpo")).status == 409
        # Another computer, with control of this one: none of it.
        for method, path in (("get", ""), ("get", "/shop"), ("patch", "/shop")):
            assert (await getattr(net.alice, method)(f"{API}/nodes/lab1/networks{path}", json={"fault": "heal"})).status == 403
    with_net(tmp_path, body)


def test_packets_go_between_the_parts_and_a_lost_link_comes_back(tmp_path, monkeypatch):
    script = tmp_path / "gw.py"
    script.write_text(FAKE_GATEWAY)
    logs = {"10.5.1.10": tmp_path / "here.log", "10.5.2.10": tmp_path / "there.log"}

    def gateway(e, nid, range_):
        assert nid in ("shop", "shop.alice") and range_ == "10.5.0.0/20"
        me, to = ("10.5.1.10", "10.5.2.10") if nid == "shop" else ("10.5.2.10", "10.5.1.10")
        return [sys.executable, "-u", str(script), me, to, str(logs[me])]
    monkeypatch.setattr(netpart, "gateway", gateway)
    monkeypatch.setattr("wjtest.util.need_engine", lambda: "eng")
    monkeypatch.setattr(netlinks, "RETRY_S", 0.05)

    async def until(what):
        for _ in range(200):
            if what():
                return
            await asyncio.sleep(0.05)
        raise AssertionError("not in time")

    async def body(net):
        await net.enrol_alice(admin=True)
        lay = net.alice_d.layout
        network(lay, "shop", ("local", "lab1"))
        assert (await net.alice.get(f"{API}/networks/links/shop")).status == 409
        await net.alice_d.networks.tick()                          # as after a start of wjtestd: made from the record
        links = lambda: net.alice_d.networks.state("shop")["parts"]  # noqa: E731
        await until(lambda: all(x["up"] for x in links().values()) and all(f.exists() for f in logs.values()))
        assert logs["10.5.1.10"].read_text().splitlines()[0] == "from 10.5.2.10 to 10.5.1.10"
        assert logs["10.5.2.10"].read_text().splitlines()[0] == "from 10.5.1.10 to 10.5.2.10"
        assert (await (await net.alice.get(f"{API}/networks/links/shop")).json())["parts"]["lab1"]["up"]
        assert net.node.networks.parts == {"shop.alice": 0}
        # The connection to lab1 goes: said, and made again.
        await net.alice_d.remote.session(lab1(lay)).close()
        await until(lambda: links()["lab1"]["lost"] == 1)
        await until(lambda: links()["lab1"]["up"])
        # Taken down: the links end, and the part there knows its hub is away.
        networks.forget(lay, "shop")
        await net.alice_d.networks.tick()
        assert net.alice_d.networks.hubs == {}
        await until(lambda: net.node.networks.parts["shop.alice"] > 0)
    with_net(tmp_path, body)


def lab1(layout):
    from wjtest.sharing import nodes
    return nodes.get("lab1", layout)


def test_a_part_whose_hub_is_gone_and_a_network_past_its_time_are_removed(layout, monkeypatch):
    now, gone = time.time(), []
    there = {"mine": {"expires": now + 99, "hub": ""}, "old": {"expires": now - 1, "hub": ""}, "a.alice": {"expires": now + 99, "hub": "alice"},
             "b.alice": {"expires": now + 99, "hub": "alice"}}
    monkeypatch.setattr("wjtest.util.engine", lambda: "eng")
    monkeypatch.setattr(netpart, "listing", lambda e: {k: v for k, v in there.items() if k not in gone})
    monkeypatch.setattr(netpart, "down", lambda e, nid: gone.append(nid))
    monkeypatch.setattr(grouppart, "listing", lambda e: {"late": {"expires": now - 1, "hub": ""}} if "late" not in gone else {})
    monkeypatch.setattr(grouppart, "remove", lambda e, gid, image=True: gone.append(gid))
    network(layout, "old", expires=now - 1)
    links = netlinks.Links(daemon(layout))
    links.parts = {"a.alice": now - netlinks.HUB_GONE_S - 1, "b.alice": 0}
    assert sorted(links.sweep()) == ["the group late", "the network a.alice", "the network old"]
    assert networks.read_record(layout, "old") is None and links.sweep() == []
    # After a restart of wjtestd the time counts from there.
    links.parts.clear()
    assert links.sweep() == [] and links.parts["b.alice"] >= now
    # A part that was removed says nothing of one made later by the same name.
    links.parts["b.alice"] = now - netlinks.HUB_GONE_S - 1
    kept = there.pop("b.alice")
    assert links.sweep() == []
    there["b.alice"] = kept
    assert links.sweep() == []


def daemon(layout):
    class D:
        pass
    d = D()
    d.layout = layout
    return d


def test_the_links_of_a_network_being_removed_are_not_made_again(layout, monkeypatch):
    net, asked = network(layout, "shop", ("local", "lab1")), []

    class C:
        def request(self, method, path):
            asked.append((method, path, networks.read_record(layout, "shop")["ending"]))       # said before they end
    monkeypatch.setattr(networks.Network, "client", C())
    net.unlink()
    assert asked == [("DELETE", "/networks/links/shop", True)]
    monkeypatch.setattr(netlinks, "Hub", lambda links, rec: pytest.fail("made again"))
    links = netlinks.Links(daemon(layout))
    links.swept = time.time()
    asyncio.run(links.tick())
    with pytest.raises(ui.Fatal):
        asyncio.run(links.open("shop"))


def test_a_part_with_a_new_link_is_not_taken_for_a_lost_one(layout):
    links = netlinks.Links(daemon(layout))
    old, new = links.link("shop.alice"), links.link("shop.alice")
    old.__enter__()
    new.__enter__()                                         # the hub is back before the old connection is seen to end
    old.__exit__(None, None, None)
    assert links.parts["shop.alice"] == 0
    new.__exit__(None, None, None)
    assert links.parts["shop.alice"] > 0 and links.linked == {}


def test_a_number_a_failed_computer_had_goes_to_the_next_one(layout, monkeypatch):
    async def keep(self, way):
        await asyncio.sleep(60)
    monkeypatch.setattr(netlinks.Hub, "keep", keep)

    async def body():
        net = network(layout, "shop", ("local", "lab1"))
        links = netlinks.Links(daemon(layout))
        await links.open("shop")
        with net.changing() as rec:
            rec["parts"][1]["at"] = "lab2"
        await links.open("shop")
        assert set(links.state("shop")["parts"]) == {"local", "lab2"}
        await links.close()
    asyncio.run(body())


def test_a_computer_a_network_gains_is_reached_over_a_link_of_its_own(layout, monkeypatch):
    kept = []

    async def keep(self, way):
        kept.append(way.at)
        await asyncio.sleep(60)
    monkeypatch.setattr(netlinks.Hub, "keep", keep)

    async def body():
        net = network(layout, "shop", ("local", "lab1"))
        links = netlinks.Links(daemon(layout))
        await links.open("shop")
        hub = links.hubs["shop"]
        with net.changing() as rec:
            rec["parts"].append({"at": "lab2", "k": 3})
        await links.open("shop")
        await asyncio.sleep(0)
        assert links.hubs["shop"] is hub and kept == ["local", "lab1", "lab2"] and set(links.state("shop")["parts"]) == {"local", "lab1", "lab2"}
        await links.close()
    asyncio.run(body())


def test_a_networks_switch_is_not_counted_or_listed_as_a_running_container(monkeypatch):
    from types import SimpleNamespace

    from wjtest import util
    from wjtest.daemon import status
    names = ["wjtest-net-shop-switch", "wjtest-net-shop.lab1-switch", "wjtest-net-switch", "wjtest-term-1"]
    assert [grouppart.is_switch(n) for n in names] == [True, True, False, False]
    monkeypatch.setattr(util, "engine", lambda *a, **k: "docker")
    monkeypatch.setattr(status.subprocess, "run", lambda *a, **k: SimpleNamespace(
        returncode=0, stdout="\n".join(json.dumps({"Names": n, "Labels": ""}) for n in names)))
    s = status.Status.__new__(status.Status)
    s._list_containers()
    assert [c["name"] for c in s._containers()] == names[2:]
