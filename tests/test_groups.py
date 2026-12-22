"""Groups (wjtest group): the step syntax, what a [groups.<name>] table may say, where nodes go,
what each node is told, its network under the faults in force, what a test counts as a failure,
agents' limits; and between computers, whose part is whose and which packet goes where. The
engine is a stand-in: examples/primes is the check on a real one."""

import asyncio
import json
import struct
import sys
import time

import pytest

from test_remote import API, run as with_net
from wjtest import agents, config, project, ui
from wjtest.cli import dispatch as cli
from wjtest.cli import groupcmds, testcmd
from wjtest.daemon import grouplinks
from wjtest.network import faults
from wjtest.run import grouppart, groups, groupsteps, grouptest

TABLE = {"on": "image:alpine", "count": 3, "command": "serve"}


def define(**kw):
    return groups.definition("cluster", {**TABLE, **kw})


# ---- steps -------------------------------------------------------------------------------------------

def test_steps_are_cut_at_semicolons_and_lines_outside_quotes():
    text = """
    netdown 2; sleep 200ms      # the leader
    exec 1 sh -c 'a; b # c'
    until 10s exec 2-3 echo "x;y"
    split 1 2,3; heal; net all delay=200ms loss=5%; net 2 ok; kill all
    """
    s = groupsteps.parse(text, 3)
    assert [x.verb for x in s] == ["netdown", "sleep", "exec", "until", "split", "heal", "net", "net", "kill"]
    assert s[0].nodes == [2] and s[1].seconds == 0.2 and s[2].command == "sh -c 'a; b # c'"
    assert (s[3].seconds, s[3].nodes, s[3].command) == (10, [2, 3], 'echo "x;y"')
    assert s[4].sides == [[1], [2, 3]] and s[6].net == {"delay": "200ms", "loss": "5%"} and s[7].net == {} and s[8].nodes == [1, 2, 3]
    assert groupsteps.parse("sleep 3", 1)[0].seconds == 3 and groupsteps.parse(" ; \n#x\n", 1) == []


@pytest.mark.parametrize("text,why", [
    ("netdown(2)", "no such step"), ("netdown", "written netdown 2"), ("netdown 4", "nodes are 1 to 3"), ("kill 3s", "nodes are written"),
    ("sleep 2,3", "a time is written"), ("split 1", "the sides"), ("split 1,2 2,3", "two sides"), ("net 2", "written net 2"),
    ("net 2 lag=3ms", "net takes"), ("net 2 loss=200%", "written like 5%"), ("net 2 jitter=5ms", "give delay="),
    ("net 2 delay=5ms;reboot 1", "no such step"), ("exec 1", "written exec 2"), ("until 5s kill 2", "written until"),
    ("exec 1 echo 'x", "quote isn't closed"), ("heal 2", "takes nothing"), ("net 2 delay=$(id)", "written like"),
])
def test_a_step_that_cant_be_read_says_why(text, why):
    with pytest.raises(groupsteps.StepError, match=why.replace("(", r"\(")):
        groupsteps.parse(text, 3)


# ---- the definition, and where nodes go ---------------------------------------------------------------

@pytest.mark.parametrize("bad,why", [
    ({"on": ""}, "on is missing"), ({"command": " "}, "command is missing"), ({"count": 0}, "count"), ({"count": "3"}, "count"),
    ({"env": ["A=1"]}, "env: a table"), ({"env": {"A-B": "1"}}, "not a variable's name"), ({"memory": "lots"}, "written 512M"),
    ({"start": "random"}, "in-order"), ({"across": ["local", "local"]}, "twice"), ({"ready_timeout": "soon"}, "ready_timeout"),
    ({"per_computer": 2}, "do not fit on 1 computer"), ({"count": 9, "per_computer": 3, "across": ["local", "lab1"]}, "do not fit on 2"),
])
def test_a_group_that_cant_be_is_refused_before_anything_starts(bad, why):
    with pytest.raises(ui.Fatal, match=why):
        define(**bad)


def test_a_test_is_checked_only_when_it_is_to_run():
    t = {"steps": "kill 3"}
    assert define(count=2, test=t).count == 2
    with pytest.raises(ui.Fatal, match="nodes are 1 to 2"):
        groups.definition("cluster", {**TABLE, "count": 2, "test": t}, testing=True)
    with pytest.raises(ui.Fatal, match="needs steps, command or host"):
        groups.definition("cluster", {**TABLE, "test": {"timeout": "5m"}}, testing=True)
    with pytest.raises(ui.Fatal, match="has host and steps"):
        groups.definition("cluster", {**TABLE, "test": {"steps": "kill 1", "host": "x.sh"}}, testing=True)


def test_nodes_go_in_blocks():
    d = define(count=7, per_computer=3, across=["local", "lab1", "lab2"])
    assert [(p["at"], p["k"], p["nodes"]) for p in groups.place(d)] == [("local", 1, [1, 2, 3]), ("lab1", 2, [4, 5, 6]), ("lab2", 3, [7])]
    assert [p["nodes"] for p in groups.place(define(count=5, across=["a", "b"]))] == [[1, 2, 3], [4, 5]]
    assert groups.place(define())[0]["at"] == groups.LOCAL


def test_a_groups_range_avoids_every_one_in_use():
    for _ in range(20):
        r = groups.free_range(["10.0.0.0/9", "10.200.0.0/14", "172.16.0.0/12"])
        assert r.startswith("10.") and int(r.split(".")[1]) >= 128 and int(r.split(".")[1]) not in range(200, 204) and r.endswith("/20")
    assert groups.free_range(["10.0.0.0/8", "172.16.0.0/12"]).startswith("192.168.")
    with pytest.raises(ui.Fatal, match="no private address range"):
        groups.free_range(["10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"])
    p = {"at": "lab1", "k": 2, "nodes": [4, 5]}
    assert groups.address("10.5.16.0/20", p, 5) == "10.5.18.11"


def test_what_a_node_is_told():
    d = define(env={"NODE_NAME": "Node{n}", "ID": "{i}", "KEEP": "${n} {other}", "WJTEST_PEERS": "mine"}, port=7000)
    ips = {"1": "10.0.1.10", "2": "10.0.1.11", "3": "10.0.1.12"}
    v = groups.variables(d, ips, 2)
    assert (v["NODE_NAME"], v["ID"], v["KEEP"], v["WJTEST_PEERS"]) == ("Node2", "1", "${n} {other}", "mine")
    assert (v["WJTEST_NODE"], v["WJTEST_NODES"], v["WJTEST_NODE_NAME"], v["WJTEST_NODE_IP"]) == ("2", "3", "node2", "10.0.1.11")
    assert groups.variables(define(port=7000), ips, 2)["WJTEST_PEERS"] == "node1:7000,node3:7000"
    assert groups.variables(define(), ips, 1)["WJTEST_PEERS"] == "node2,node3"


# ---- a group that is up ----------------------------------------------------------------------------------

class Part:
    """A computer's part, remembering what it was asked."""

    def __init__(self):
        self.calls, self.states = [], {}

    def call(self, op, **kw):
        self.calls.append((op, kw))
        if op == "state":
            return {str(n): self.states.get(str(n), {"state": "running", "exit": 0}) for n in kw["nodes"]}
        if op == "check":
            return {str(n): {"ready": True, "ended": False, "why": ""} for n in kw["nodes"]}
        if op == "execute":
            return {"rc": 0 if kw["command"] == "true" else 3, "out": "said\n"}
        if op == "logs":
            return {str(n): [[int((100 + n) * 1e9), f"line of {n}"]] for n in kw["nodes"]}
        return {}

    def last(self, op):
        return next(kw for o, kw in reversed(self.calls) if o == op)


@pytest.fixture
def layout():
    lay = config.Layout()
    lay.init()
    return lay


def group(layout, count=3, parts=None, name="cluster", **more):
    parts = parts or [{"at": "local", "k": 1, "nodes": list(range(1, count + 1))}]
    rec = {"id": f"id-{name}", "name": name, "root": "/p", "on": "image:x", "count": count, "parts": parts, "range": "10.5.0.0/20",
           "ips": {str(n): groups.address("10.5.0.0/20", p, n) for p in parts for n in p["nodes"]}, "offsets": {}, "port": 0, "ready": "",
           "ready_timeout": 1, "created": 1.0, "started": 100.0, "expires": time.time() + 100, "agent": "",
           "faults": {"down": [], "split": [], "net": {}}, "off": {}, "exited": {}, "touched": {}, **more}
    groups.write_record(layout, rec)
    g = groups.Group(layout, rec)
    for p in parts:
        g._parts[p["at"]] = Part()
    return g


def do(g, text):
    for s in groupsteps.parse(text, g.count):
        g.step(s)


def test_a_nodes_network_follows_the_faults_in_force(layout):
    g = group(layout)
    do(g, "split 1 2,3; netdown 2; net 3 delay=200ms loss=5%")
    ips = g.rec["ips"]
    assert g.net(1)["block"] == [ips["2"], ips["3"]] and g.net(2)["block"] == g.net(3)["block"] == [ips["1"]]
    assert g.net(2)["down"] and g.net(3)["qdisc"] == {"delay": "200ms", "loss": "5%"} and g.net(1)["route"] is None
    assert g.faults_in_force() == {1: "split", 2: "netdown, split", 3: "split, delay=200ms, loss=5%"}
    # A node started again gets its own back, in the same words.
    do(g, "kill 2; start 2")
    assert g._parts["local"].last("act")["verb"] == "start" and g._parts["local"].last("act")["net"]["2"] == g.net(2)
    do(g, "heal; netup 2; net 3 ok")
    assert g.faults_in_force() == {} and all(faults.plain(g.net(n)) for n in (1, 2, 3))
    # Healing reaches every node the split had.
    assert {n for op, kw in g._parts["local"].calls if op == "shape" for n in kw["net"]} == {"1", "2", "3"}


def test_a_nodes_network_is_set_by_rules_that_can_be_set_twice():
    net = {"route": ["10.5.0.0/20", "10.5.1.2"], "down": False, "block": ["10.5.1.11"], "qdisc": {"delay": "200ms", "jitter": "20ms", "loss": "5%"}}
    s = faults.script(net)
    assert "ip route replace 10.5.0.0/20 via 10.5.1.2" in s and s.index("nft delete") < s.index("nft -f")
    assert "ip saddr { 10.5.1.11 } drop" in s and "netem delay 200ms 20ms loss 5%" in s
    assert "nft -f" not in faults.script({"down": False, "block": []})
    assert 'iif != "lo" drop' in faults.script({"down": True, "block": ["10.5.1.11"]})


def test_nodes_are_asked_where_they_are_and_answers_come_as_one(layout):
    g = group(layout, 4, [{"at": "local", "k": 1, "nodes": [1, 2]}, {"at": "lab1", "k": 2, "nodes": [3, 4]}], offsets={"lab1": 50.0})
    assert list(g.each("state", [1, 3, 4])) == ["1", "3", "4"]
    assert g._parts["local"].last("state") == {"nodes": [1]} and g._parts["lab1"].last("state") == {"nodes": [3, 4]}
    assert g.net(3)["route"] == ["10.5.0.0/20", "10.5.2.2"]
    # Lines in order of this computer's clock: lab1's is 50 s ahead.
    assert [(who, t // 10**9) for t, who, _ in g.logs([1, 2, 3, 4])] == [("node3", 53), ("node4", 54), ("node1", 101), ("node2", 102)]


def test_exec_and_until_are_assertions(layout):
    g, said = group(layout), []
    g.step(groupsteps.one("exec 1 true", 3), lambda *x: said.append(x))
    assert said == [("node1", "said")]
    with pytest.raises(groups.StepFailed, match="on node2: exit status 3"):
        do(g, "exec 2 false")
    t0 = time.time()
    with pytest.raises(groups.StepFailed, match="after 0.5 s of tries"):
        do(g, "until 500ms exec 2 false")
    assert 0.4 < time.time() - t0 < 3 and sum(1 for op, _ in g._parts["local"].calls if op == "execute") > 2


def test_a_crash_is_told_from_a_kill(layout):
    g = group(layout)
    p = g._parts["local"]
    w = grouptest.Watch(g, False)
    do(g, "kill 2")
    p.states["2"] = {"state": "exited", "exit": 137}
    w.look()
    assert w.exited == {}
    p.states["3"] = {"state": "exited", "exit": 1}
    w.look()
    assert w.exited == {"3": 1}
    # One that is started again before anything looked is still known to have ended by itself.
    g2 = group(layout, name="other")
    g2._parts["local"].states["1"] = {"state": "exited", "exit": 9}
    do(g2, "start 1")
    w2 = grouptest.Watch(g2, False)
    g2._parts["local"].states.clear()
    w2.look()
    assert w2.exited == {"1": 9}


def test_a_port_open_on_the_loopback_only_is_said():
    head = "  sl  local_address rem_address   st\n"
    assert grouppart.listening(head + "   0: 00000000:1B58 00000000:0000 0A\n", 7000) == "yes"
    assert grouppart.listening(head + "   0: 0100007F:1B58 00000000:0000 0A\n", 7000) == "loopback"
    assert grouppart.listening(head + "   0: 0100007F:1B58 0100007F:9999 01\n", 7000) == ""
    six = "0: 00000000000000000000000000000000:1B58 00000000000000000000000000000000:0000 0A\n"
    assert grouppart.listening("0: 0100007F:1B58 00000000:0000 0A\n" + six, 7000) == "yes"
    assert grouppart.listening("0: 00000000:1B58 00000000:0000 07\n", 7000) == "yes"            # UDP


def test_engine_times_are_read_to_the_nanosecond():
    assert grouppart.when("2026-12-22T10:00:00.123456789Z") % 10**9 == 123456789
    assert grouppart.when("2026-12-22T11:00:00.5+01:00") == grouppart.when("2026-12-22T10:00:00.500000000Z")
    assert grouppart.when("0001-01-01T00:00:00Z") == 0 and grouppart.when("no time") == 0


# ---- the command line -----------------------------------------------------------------------------------------

def test_options_replace_what_wjtest_toml_says(tmp_path, monkeypatch):
    (tmp_path / "wjtest.toml").write_text('[groups.cluster]\non = "image:alpine"\ncount = 3\ncommand = "serve"\nenv = { A = "1", B = "2" }\n')
    monkeypatch.chdir(tmp_path)
    _, d, proj, root = groupcmds.asked("up", ["--count", "5", "--env", "B=x{n}", "--", "run", "a b"])
    assert (d.name, d.count, d.env, d.command) == ("cluster", 5, {"A": "1", "B": "x{n}"}, "run 'a b'") and root == tmp_path
    assert groupcmds.asked("up", ["--on", "image:x", "--", "y"])[1].name != "cluster"
    with pytest.raises(ui.Fatal, match="it has cluster"):
        groupcmds.asked("up", ["nope"])
    monkeypatch.chdir(tmp_path.parent)
    with pytest.raises(ui.Fatal, match="no group is defined"):
        groupcmds.asked("up", [])


def test_a_fault_needs_its_nodes_named(layout):
    group(layout)
    with pytest.raises(ui.Fatal, match="which node of cluster"):
        groupcmds.command(["netdown", "cluster"], layout)
    with pytest.raises(ui.Fatal, match="no group nope is up .up: cluster"):
        groupcmds.command(["kill", "nope/1"], layout)


def test_groups_among_a_projects_targets(tmp_path, layout):
    (tmp_path / "wjtest.toml").write_text('[targets]\ngroups = ["cluster"]\n[groups.cluster]\non = "image:alpine"\ncommand = "x"\n'
                                          '[groups.cluster.test]\nsteps = "sleep 1"\n')
    p = project.find(tmp_path)
    containers, vms = testcmd.split_targets([], p, layout)
    assert containers == [] and vms == ["cluster"] and isinstance(vms[0], testcmd.GroupName)
    assert isinstance(testcmd.split_targets(["group:cluster"], p, layout)[1][0], testcmd.GroupName)
    assert project.unknown_keys(p.data) == []
    assert project.unknown_keys({"groups": {"c": {"cuont": 3, "test": {"step": "x"}}}}) == ["[groups.c] cuont (count?)", "[groups.c.test] step (steps?)"]
    p.data["targets"]["groups"] = ["other"]
    with pytest.raises(ui.Fatal, match=r"no \[groups.other\]"):
        testcmd.split_targets([], p, layout)


def test_the_example_can_be_read(monkeypatch):
    from pathlib import Path
    root = Path(__file__).parent.parent / "examples" / "primes"
    p = project.find(root)
    assert p.root == root and project.unknown_keys(p.data) == []
    d = groups.definition("cluster", groups.defined(p)["cluster"], testing=True)
    assert len(groupsteps.parse(d.test["steps"], d.count)) > 10


# ---- agents ---------------------------------------------------------------------------------------------------

def test_an_agent_leaves_others_groups_alone(layout, monkeypatch, capsys):
    monkeypatch.setenv("WJTEST_AGENT", "robot")
    group(layout)
    for argv in (["group", "down", "cluster"], ["group", "kill", "cluster/1"], ["group", "exec", "cluster/1", "--", "ls"],
                 ["group", "do", "cluster", "kill 1"], ["group", "down", "--all"]):
        assert cli.main(argv) == ui.REFUSED, argv
    agents.check(["group", "ps"], layout, "robot")
    agents.check(["group", "logs", "cluster"], layout, "robot")
    agents.made(layout, "robot", "group:cluster")
    agents.check(["group", "kill", "cluster/1"], layout, "robot")
    agents.check_request("DELETE", "/groups/links/cluster", layout, "robot", lambda k: k == "group:cluster")
    with pytest.raises(agents.NotAllowed):
        agents.check_request("DELETE", "/groups/links/cluster", layout, "robot", lambda k: False)


def test_a_whole_group_counts_before_any_of_it_starts(layout, monkeypatch):
    have = []
    monkeypatch.setattr(agents, "live_containers", lambda lay, e, agent="": [{"name": n} for n in have])
    with pytest.raises(agents.NotAllowed, match="4 nodes is 4 containers, and 3 at once"):
        agents.check_group(layout, "robot", "docker", "cluster", 4)
    have[:] = ["wjtest-group-cluster-node1", "wjtest-group-cluster-node2"]
    agents.check_group(layout, "robot", "docker", "cluster", 3)               # replaced: its own don't count
    with pytest.raises(ui.Busy, match="has 2 containers already"):
        agents.check_group(layout, "robot", "docker", "other", 2)
    have.clear()
    group(layout, 2, [{"at": "lab1", "k": 1, "nodes": [1, 2]}], name="far", agent="robot")
    with pytest.raises(ui.Busy, match="has 2 containers already"):           # those on other computers do
        agents.check_group(layout, "robot", "docker", "other", 2)


# ---- several computers --------------------------------------------------------------------------------------------

def test_packets_come_out_whole_however_the_stream_is_cut():
    sent = [b"", b"a" * 1400, b"b", b"c" * 300]
    stream = b"".join(struct.pack("!H", len(p)) + p for p in sent)
    for size in (1, 2, 3, 700, len(stream)):
        p, got = grouplinks.Packets(), []
        for i in range(0, len(stream), size):
            got += p.feed(stream[i:i + size])
        assert got == sent and not p.buf


def test_a_part_here_is_for_computers_with_control_and_their_own(tmp_path, monkeypatch):
    seen = []

    def network(e, gid, subnet, expires, hub="", internal=False):
        seen.append((e, gid, subnet, hub))
        return {}
    monkeypatch.setitem(grouppart.OPS, "network", network)
    monkeypatch.setattr(grouppart, "network", network)
    monkeypatch.setattr("wjtest.util.need_engine", lambda: "eng")

    async def refused(net):
        await net.enrol_alice()
        r = await net.alice.post(f"{API}/nodes/lab1/groups/cluster/network", json={"subnet": "10.5.2.0/24", "expires": 1})
        assert r.status == 403 and "control" in await r.text()
        r = await net.n.post(f"{API}/groups/cluster/network", json={})
        assert r.status == 403

    async def body(net):
        await net.enrol_alice(admin=True)
        at = f"{API}/nodes/lab1/groups"
        r = await net.alice.post(f"{at}/cluster/network", json={"subnet": "10.5.2.0/24", "expires": 1, "hub": "bob"})
        assert r.status == 200, await r.text()
        assert seen == [("eng", "cluster.alice", "10.5.2.0/24", "alice")]                 # hers, whatever she says
        assert (await net.alice.post(f"{at}/cluster/network", json={"gid": "cluster.bob", "subnet": "x", "expires": 1})).status == 400
        assert (await net.alice.post(f"{at}/cluster/network", json={"colour": 1})).status == 400
        assert (await net.alice.post(f"{at}/cluster/listing", json={})).status == 404
        assert (await net.alice.post(f"{at}/Not%20one/network", json={"subnet": "x", "expires": 1})).status == 400
        assert (await net.alice.post(f"{at}/cluster/image?name=debian:13", data=b"x")).status == 400
        assert len(seen) == 1
        assert (await net.alice.get(f"{at}/links/cluster")).status == 403                   # its own groups' links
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


def test_packets_go_between_the_parts_and_a_lost_link_comes_back(tmp_path, monkeypatch):
    script = tmp_path / "gw.py"
    script.write_text(FAKE_GATEWAY)
    logs = {"10.5.1.10": tmp_path / "here.log", "10.5.2.10": tmp_path / "there.log"}

    def gateway(e, gid, range_, ip, expires, hub=""):
        assert (gid, hub) == (("cluster", "") if ip == "10.5.1.2" else ("cluster.alice", "alice")) and range_ == "10.5.0.0/20"
        me, to = ("10.5.1.10", "10.5.2.10") if ip == "10.5.1.2" else ("10.5.2.10", "10.5.1.10")
        return [sys.executable, "-u", str(script), me, to, str(logs[me])]
    monkeypatch.setattr(grouppart, "gateway", gateway)
    monkeypatch.setattr("wjtest.util.need_engine", lambda: "eng")
    monkeypatch.setattr(grouplinks, "RETRY_S", 0.05)

    async def until(what):
        for _ in range(200):
            if what():
                return
            await asyncio.sleep(0.05)
        raise AssertionError("not in time")

    async def body(net):
        await net.enrol_alice(admin=True)
        lay = net.alice_d.layout
        group(lay, 2, [{"at": "local", "k": 1, "nodes": [1]}, {"at": "lab1", "k": 2, "nodes": [2]}])
        assert (await net.alice.get(f"{API}/groups/links/cluster")).status == 409
        await net.alice_d.groups.tick()                          # as after a start of wjtestd: made from the record
        links = lambda: net.alice_d.groups.state("cluster")["parts"]  # noqa: E731
        await until(lambda: all(x["up"] for x in links().values()) and all(f.exists() for f in logs.values()))
        assert logs["10.5.1.10"].read_text().splitlines()[0] == "from 10.5.2.10 to 10.5.1.10"
        assert logs["10.5.2.10"].read_text().splitlines()[0] == "from 10.5.1.10 to 10.5.2.10"
        assert (await (await net.alice.get(f"{API}/groups/links/cluster")).json())["parts"]["lab1"]["up"]
        assert net.node.groups.parts == {"cluster.alice": 0}
        # The connection to lab1 goes: said, and made again.
        await net.alice_d.remote.session(groups_node(lay)).close()
        await until(lambda: links()["lab1"]["lost"] == 1)
        await until(lambda: links()["lab1"]["up"])
        # Taken down: the links end, and the part there knows its hub is away.
        groups.forget(lay, "cluster")
        await net.alice_d.groups.tick()
        assert net.alice_d.groups.hubs == {}
        await until(lambda: net.node.groups.parts["cluster.alice"] > 0)
    with_net(tmp_path, body)


def groups_node(layout):
    from wjtest.sharing import nodes
    return nodes.get("lab1", layout)


def test_a_part_whose_hub_is_gone_and_a_group_past_its_time_are_removed(layout, monkeypatch):
    now, gone = time.time(), []
    there = {"mine": {"expires": now + 99, "hub": ""}, "old": {"expires": now - 1, "hub": ""}, "a.alice": {"expires": now + 99, "hub": "alice"},
             "b.alice": {"expires": now + 99, "hub": "alice"}}
    monkeypatch.setattr("wjtest.util.engine", lambda: "eng")
    monkeypatch.setattr(grouppart, "listing", lambda e: {k: v for k, v in there.items() if k not in gone})
    monkeypatch.setattr(grouppart, "remove", lambda e, gid, image=True: gone.append(gid))
    group(layout, name="old", expires=now - 1)

    class D:
        pass
    d = D()
    d.layout = layout
    links = grouplinks.Links(d)
    links.parts = {"a.alice": now - grouplinks.HUB_GONE_S - 1, "b.alice": 0}
    assert sorted(set(links.sweep())) == ["a.alice", "old"]
    assert groups.read_record(layout, "old") is None and links.sweep() == []
    # After a restart of wjtestd the time counts from there.
    links.parts.clear()
    assert links.sweep() == [] and links.parts["b.alice"] >= now


def test_a_large_groups_nodes_reach_another_computer_whole(tmp_path, monkeypatch):
    seen = []

    def start(e, gid, image, nodes, hosts, user, work, expires, memory="", hub="", net=None):
        seen.append(len(nodes))
        return {}
    monkeypatch.setitem(grouppart.OPS, "start", start)
    monkeypatch.setattr("wjtest.util.need_engine", lambda: "eng")

    async def body(net):
        await net.enrol_alice(admin=True)
        nodes = [{"n": n, "ip": "10.5.2.10", "env": {"PEERS": "x" * 2000}, "command": "c"} for n in range(1, 151)]
        data = json.dumps({"image": "i", "nodes": nodes, "hosts": {}, "user": "1", "work": "/", "expires": 1}).encode()
        r = await net.alice.post(f"{API}/nodes/lab1/groups/cluster/start", data=data, headers={"Content-Type": "application/octet-stream"})
        assert r.status == 200, await r.text()
        assert len(data) > 200_000 and seen == [150]
    with_net(tmp_path, body)


def test_what_down_would_remove(layout, capsys):
    g = group(layout)
    assert cli.main(["group", "down", "cluster", "--dry-run"]) == 0 and "cluster" in capsys.readouterr().out
    assert groups.read_record(layout, g.name)


def test_without_port_or_ready_a_node_settles_from_when_its_command_began(monkeypatch):
    class Ran:
        def __init__(self, out):
            self.stdout, self.returncode = out, 0
    monkeypatch.setattr(grouppart, "state", lambda e, gid, nodes=None: {"1": {"state": "running", "exit": 0, "oom": False}})
    for age, ready in (("0", False), ("3", False), ("4", True), ("", False)):
        monkeypatch.setattr(grouppart, "run", lambda argv, age=age, **kw: Ran(age))
        assert grouppart.check("eng", "cluster", [1])["1"]["ready"] is ready


def test_the_links_of_a_group_being_removed_are_not_made_again(layout, monkeypatch):
    g = group(layout, 2, [{"at": "local", "k": 1, "nodes": [1]}, {"at": "lab1", "k": 2, "nodes": [2]}])
    asked = []

    class C:
        def request(self, method, path):
            asked.append((method, path, groups.read_record(layout, "cluster")["ending"]))       # said before they end
    monkeypatch.setattr(groups.Group, "client", C())
    g.unlink()
    assert asked == [("DELETE", "/groups/links/cluster", True)]
    monkeypatch.setattr(grouplinks, "Hub", lambda links, rec: pytest.fail("made again"))

    class D:
        pass
    d = D()
    d.layout = layout
    links = grouplinks.Links(d)
    links.swept = time.time()
    asyncio.run(links.tick())
    with pytest.raises(ui.Fatal):
        asyncio.run(links.open("cluster"))
