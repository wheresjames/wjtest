"""Groups (wjtest group): the step syntax, what a [groups.<name>] table may say, where nodes go,
what each node is told, what a test counts as a failure, agents' limits; and on other computers,
whose part is whose. Their networks: test_networks.py. The engine is a stand-in: examples/primes
is the check on a real one."""

import json
import time

import pytest

from test_remote import API, run as with_net
from wjtest import agents, config, project, ui
from wjtest.cli import dispatch as cli
from wjtest.cli import groupcmds, testcmd
from wjtest.network import faults
from wjtest.run import grouppart, groups, groupsteps, grouptest, networks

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
    ({"on": ""}, "on is missing"), ({"on": "debian-13-xfce", "command": " "}, "command is missing"), ({"count": 0}, "count"), ({"count": "3"}, "count"),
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
    assert [(p["at"], p["nodes"]) for p in groups.place(d)] == [("local", [1, 2, 3]), ("lab1", [4, 5, 6]), ("lab2", [7])]
    assert [p["nodes"] for p in groups.place(define(count=5, across=["a", "b"]))] == [[1, 2, 3], [4, 5]]
    assert groups.place(define())[0]["at"] == groups.LOCAL


def test_what_a_node_is_told():
    d = define(env={"NODE_NAME": "Node{n}", "ID": "{i}", "KEEP": "${n} {other}", "WJTEST_PEERS": "mine"}, port=7000)
    ips = {"1": "10.0.1.10", "2": "10.0.1.11", "3": "10.0.1.12"}
    v = groups.variables(d, ips, 2)
    assert (v["NODE_NAME"], v["ID"], v["KEEP"], v["WJTEST_PEERS"]) == ("Node2", "1", "${n} {other}", "mine")
    assert (v["WJTEST_NODE"], v["WJTEST_NODES"], v["WJTEST_NODE_NAME"], v["WJTEST_NODE_IP"]) == ("2", "3", "node2", "10.0.1.11")
    assert groups.variables(define(port=7000), ips, 2)["WJTEST_PEERS"] == "node1:7000,node3:7000"
    assert groups.variables(define(), ips, 1)["WJTEST_PEERS"] == "node2,node3"


def test_on_a_shared_network_a_node_goes_by_its_name_there():
    ips = {"1": "10.0.1.10", "2": "10.0.1.11", "3": "10.0.1.12"}
    own, shared = define(port=7000), define(port=7000, network="shop")
    v = groups.variables(shared, ips, 2)
    assert (v["WJTEST_NODE_NAME"], v["WJTEST_PEERS"], v["WJTEST_NETWORK"]) == ("cluster2", "cluster1:7000,cluster3:7000", "shop")
    assert groups.names(own) == groups.names(shared) == {1: "cluster1", 2: "cluster2", 3: "cluster3"}
    assert groups.names(define(count=1)) == {1: "cluster"}
    # Its own group's nodes are node1, node2, ... to it on any network.
    assert groups.hosts(own, ips) == {"node1": ips["1"], "node2": ips["2"], "node3": ips["3"]}
    assert groups.hosts(shared, ips)["node3"] == groups.hosts(shared, ips)["cluster3"] == ips["3"]


def test_without_a_command_an_image_runs_its_own_as_it_is():
    d = groups.definition("db", {"on": "image:postgres:17", "env": {"A": "1"}})
    assert d.stock and not d.source
    v = groups.variables(d, {"1": "10.0.1.10"}, 1)
    assert "HOME" not in v and "PYTHONUNBUFFERED" not in v and v["A"] == "1"
    for more, why in (({"on": "debian-13-xfce"}, "command is missing"), ({"packages": ["x"]}, "packages without command"),
                      ({"install": "make"}, "install without command"), ({"source": True}, "source without command")):
        with pytest.raises(ui.Fatal, match=why):
            groups.definition("db", {"on": "image:postgres:17", **more})


def test_a_node_with_the_images_own_command_is_started_as_the_image_says(monkeypatch):
    class Ran:
        returncode, stdout, stderr = 0, "id\n", ""
    ran = []
    monkeypatch.setattr(grouppart, "run", lambda argv, **kw: ran.append(argv) or Ran())
    at = {"network": "shop", "dns": "10.5.1.2", "domain": "shop.test"}
    grouppart.start("eng", "db", "img", [{"n": 1, "ip": "10.5.1.10", "host": "db", "env": {}, "argv": ["entry.sh", "serve it"]}], {"node1": "10.5.1.10"},
                    "", "", 1, **at)
    grouppart.start("eng", "app", "img", [{"n": 1, "ip": "10.5.1.11", "host": "app", "env": {}, "command": "x"}], {}, "1000:1000", "/src/p", 1, **at)
    own, given = ran
    assert not {"--init", "--user", "--workdir"} & set(own) and own[-3:] == ["sh", "entry.sh", "serve it"] and 'exec "$@"' in own[-4]
    assert {"--init", "--user", "--workdir"} <= set(given)
    for argv in ran:                              # both held back until the network is as it should be
        assert grouppart.GO in " ".join(argv)
        assert argv[argv.index("--network") + 1] == "wjtest-net-shop" and argv[argv.index("--dns") + 1] == "10.5.1.2"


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
        if op == "remove":
            return {"containers": 0}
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


def network(layout, name, ats=("local",), own=False, **more):
    """A network that is up (one that is, as it is), its parts stand-ins."""
    if not (rec := networks.read_record(layout, name)):
        rec = {"id": f"id-{name}", "name": name, "own": own, "internal": False, "root": "/p", "agent": "", "created": 1.0,
               "expires": time.time() + 100, "range": "10.5.0.0/20", "members": {}, "faults": {"down": [], "split": [], "net": {}},
               "parts": [{"at": at, "k": k} for k, at in enumerate(ats, 1)], **more}
        networks.write_record(layout, rec)
    net = networks.Network(layout, rec)
    net._parts = {p["at"]: Part() for p in rec["parts"]}
    return net


def group(layout, count=3, parts=None, name="cluster", network_name="", **more):
    parts = parts or [{"at": "local", "nodes": list(range(1, count + 1))}]
    names = {1: name} if count == 1 else {n: f"{name}{n}" for n in range(1, count + 1)}
    net = network(layout, network_name or name, [p["at"] for p in parts], own=not network_name)
    rows = net.join({names[n]: {"at": p["at"], "kind": "group", "group": name, "n": n} for p in parts for n in p["nodes"]})
    rec = {"id": f"id-{name}", "name": name, "root": "/p", "on": "image:x", "count": count, "parts": parts,
           "network": net.name, "names": {str(n): x for n, x in names.items()}, "ips": {str(m["n"]): m["ip"] for m in rows.values()}, "offsets": {}, "port": 0, "ready": "",
           "ready_timeout": 1, "created": 1.0, "started": 100.0, "expires": time.time() + 100, "agent": "",
           "off": {}, "exited": {}, "touched": {}, **more}
    groups.write_record(layout, rec)
    g = groups.Group(layout, rec)
    g._network = net
    for p in parts:
        g._parts[p["at"]] = Part()
    return g


def shaped(g, n):
    """A node's network as it should be."""
    return g.nets([n])[str(n)]


def do(g, text):
    for s in groupsteps.parse(text, g.count):
        g.step(s)


def test_a_nodes_network_follows_the_faults_in_force(layout):
    g = group(layout)
    do(g, "split 1 2,3; netdown 2; net 3 delay=200ms loss=5%")
    ips = g.rec["ips"]
    assert shaped(g, 1)["block"] == [ips["2"], ips["3"]] and shaped(g, 2)["block"] == shaped(g, 3)["block"] == [ips["1"]]
    assert shaped(g, 2)["down"] and shaped(g, 3)["qdisc"] == {"delay": "200ms", "loss": "5%"} and shaped(g, 1)["route"] is None
    assert g.faults_in_force() == {1: "split", 2: "netdown, split", 3: "split, delay=200ms, loss=5%"}
    # A node started again gets its own back, in the same words, and the switch is there before it.
    do(g, "kill 2; start 2")
    assert g._parts["local"].last("act")["verb"] == "start" and g._parts["local"].last("act")["net"]["2"] == shaped(g, 2)
    assert "wake" in [op for op, _ in g.network._parts["local"].calls]
    do(g, "heal; netup 2; net 3 ok")
    assert g.faults_in_force() == {} and all(faults.plain(shaped(g, n)) for n in (1, 2, 3))
    # Healing reaches every node the split had.
    assert {x["n"] for op, kw in g.network._parts["local"].calls if op == "shape" for x in kw["members"]} == {1, 2, 3}


def test_a_nodes_network_is_set_by_rules_that_can_be_set_twice():
    net = {"route": ["10.5.0.0/20", "10.5.1.2"], "down": False, "block": ["10.5.1.11"], "qdisc": {"delay": "200ms", "jitter": "20ms", "loss": "5%"}}
    s = faults.script(net)
    assert "ip route replace 10.5.0.0/20 via 10.5.1.2" in s and s.index("nft delete") < s.index("nft -f")
    assert "ip saddr { 10.5.1.11 } drop" in s and "netem delay 200ms 20ms loss 5%" in s
    assert "nft -f" not in faults.script({"down": False, "block": []})
    assert 'iif != "lo" drop' in faults.script({"down": True, "block": ["10.5.1.11"]})


def test_nodes_are_asked_where_they_are_and_answers_come_as_one(layout):
    g = group(layout, 4, [{"at": "local", "nodes": [1, 2]}, {"at": "lab1", "nodes": [3, 4]}], offsets={"lab1": 50.0})
    assert list(g.each("state", [1, 3, 4])) == ["1", "3", "4"]
    assert g._parts["local"].last("state") == {"nodes": [1]} and g._parts["lab1"].last("state") == {"nodes": [3, 4]}
    assert shaped(g, 3)["route"] == ["10.5.0.0/20", "10.5.2.2"]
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


def test_a_group_named_only_on_the_command_line(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    _, d, *_ = groupcmds.asked("up", ["db", "--network", "shop", "--on", "image:postgres:17"])
    assert (d.name, d.network, d.stock) == ("db", "shop", True)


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
    group(layout, 2, [{"at": "lab1", "nodes": [1, 2]}], name="far", agent="robot")
    with pytest.raises(ui.Busy, match="has 2 containers already"):           # those on other computers do
        agents.check_group(layout, "robot", "docker", "other", 2)


# ---- several computers --------------------------------------------------------------------------------------------

def test_a_large_groups_nodes_reach_another_computer_whole(tmp_path, monkeypatch):
    seen = []

    def start(e, gid, image, nodes, hosts, user, work, expires, network, dns, domain, memory="", hub="", net=None):
        seen.append(len(nodes))
        return {}
    monkeypatch.setitem(grouppart.OPS, "start", start)
    monkeypatch.setattr("wjtest.util.need_engine", lambda: "eng")

    async def body(net):
        await net.enrol_alice(admin=True)
        nodes = [{"n": n, "ip": "10.5.2.10", "env": {"PEERS": "x" * 2000}, "command": "c"} for n in range(1, 151)]
        data = json.dumps({"image": "i", "nodes": nodes, "hosts": {}, "user": "1", "work": "/", "expires": 1,
                           "network": "cluster", "dns": "10.5.2.2", "domain": "cluster.test"}).encode()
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
