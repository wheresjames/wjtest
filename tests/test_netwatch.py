"""A VM's network activity (netwatch.py): pcap read in pieces, packets parsed, summed up per
destination and DNS lookup; what got no answer (a blocked VM's attempts) said so."""

import ipaddress
import struct
import time
from pathlib import Path

import pytest

from wjtest.cli import dispatch as cli
from wjtest import config
from wjtest.catalog import guests, machines
from wjtest.network import netwatch
from wjtest.providers import qemu

GUEST_MAC = bytes.fromhex("525400123456")
SLIRP_MAC = bytes.fromhex("52550a000202")


def ip4(src, dst, proto, payload):
    hdr = struct.pack("!BBHHHBBH4s4s", 0x45, 0, 20 + len(payload), 0, 0, 64, proto, 0,
                      ipaddress.IPv4Address(src).packed, ipaddress.IPv4Address(dst).packed)
    return hdr + payload


def eth(out, payload, etype=0x0800):
    a, b = (SLIRP_MAC, GUEST_MAC) if out else (GUEST_MAC, SLIRP_MAC)
    return a + b + struct.pack("!H", etype) + payload


def tcp(sport, dport, flags):
    return struct.pack("!HHIIBBHHH", sport, dport, 0, 0, 0x50, flags, 0, 0, 0)


def udp(sport, dport, data):
    return struct.pack("!HHHH", sport, dport, 8 + len(data), 0) + data


def qname(name):
    return b"".join(bytes([len(x)]) + x.encode() for x in name.split(".")) + b"\0"


def dns_query(ident, name, qtype=1):
    return struct.pack("!HHHHHH", ident, 0x0100, 1, 0, 0, 0) + qname(name) + struct.pack("!HH", qtype, 1)


def dns_answer(ident, name, addr):
    q = qname(name) + struct.pack("!HH", 1, 1)
    rr = b"\xc0\x0c" + struct.pack("!HHIH", 1, 1, 60, 4) + ipaddress.IPv4Address(addr).packed
    return struct.pack("!HHHHHH", ident, 0x8180, 1, 1, 0, 0) + q + rr


def pcap(frames):
    out = struct.pack("<IHHiIII", 0xA1B2C3D4, 2, 4, 0, 0, 65535, 1)
    for k, f in enumerate(frames):
        out += struct.pack("<IIII", 1000 + k, 0, len(f), len(f)) + f
    return out


G = "10.0.2.15"


def traffic():
    return [
        # A lookup answered, then a connection to what it gave: answered.
        eth(True, ip4(G, "10.0.2.3", 17, udp(40000, 53, dns_query(7, "example.com")))),
        eth(False, ip4("10.0.2.3", G, 17, udp(53, 40000, dns_answer(7, "example.com", "93.184.215.14")))),
        eth(True, ip4(G, "93.184.215.14", 6, tcp(50000, 443, 0x02))),
        eth(False, ip4("93.184.215.14", G, 6, tcp(443, 50000, 0x12))),
        # A lookup and a connection nothing answers (blocked): tried twice.
        eth(True, ip4(G, "10.0.2.3", 17, udp(40001, 53, dns_query(8, "telemetry.example.net")))),
        eth(True, ip4(G, "203.0.113.9", 6, tcp(50001, 80, 0x02))),
        eth(True, ip4(G, "203.0.113.9", 6, tcp(50001, 80, 0x02))),
        # wjtest's SSH in through the forward: its own, hidden by default.
        eth(False, ip4("10.0.2.2", G, 6, tcp(33333, 22, 0x02))),
        eth(True, ip4(G, "10.0.2.2", 6, tcp(22, 33333, 0x12))),
        eth(False, ip4("10.0.2.2", G, 6, tcp(33334, 22, 0x02))),
        # ARP: not IP, left out.
        SLIRP_MAC + GUEST_MAC + b"\x08\x06" + b"\0" * 28,
    ]


def test_pcap_read_in_pieces_sums_up_per_destination():
    data = pcap(traffic())
    p, a = netwatch.Pcap(), netwatch.Activity()
    for k in range(0, len(data), 7):                       # as a growing file is read
        for ts, length, frame in p.feed(data[k:k + 7]):
            a.add(ts, netwatch.packet(frame, length))
    s = a.summary()
    flows = {(f["addr"], f["port"]): f for f in s["flows"]}
    web = flows[("93.184.215.14", 443)]
    assert web["state"] == "answered" and web["name"] == "example.com" and web["kind"] == "internet"
    blocked = flows[("203.0.113.9", 80)]
    assert blocked["state"] == "no answer" and blocked["attempts"] == 2 and blocked["in_packets"] == 0
    ssh = flows[("10.0.2.2", 22)]                         # both connections in: one row
    assert ssh["kind"] == "wjtest" and ssh["inbound"] and ssh["in_packets"] == 2
    assert flows[("10.0.2.3", 53)]["kind"] == "dns"
    looks = {x["name"]: x for x in s["lookups"]}
    assert looks["example.com"]["state"] == "answered" and looks["example.com"]["addrs"] == ["93.184.215.14"]
    assert looks["telemetry.example.net"]["state"] == "no answer" and looks["telemetry.example.net"]["asked"] == 1
    assert s["packets"] == 10


def test_a_refused_connection_and_a_cut_dns_message():
    a = netwatch.Activity()
    a.add(1, netwatch.packet(eth(True, ip4(G, "10.0.2.2", 6, tcp(5000, 8080, 0x02))), 54))
    a.add(2, netwatch.packet(eth(False, ip4("10.0.2.2", G, 6, tcp(8080, 5000, 0x14))), 54))
    f = a.summary()["flows"][0]
    assert f["state"] == "refused" and f["kind"] == "host"
    cut = eth(True, ip4(G, "10.0.2.3", 17, udp(1, 53, dns_query(1, "a.very.long.name.example")[:20])))
    p = netwatch.packet(cut, 100)
    assert p["proto"] == "udp" and p["dns"] is None        # cut short: no lookup, no error


def test_the_user_netdev_from_info_network(monkeypatch):
    from wjtest.providers import qmp
    text = ("virtio-net-pci.0: index=0,type=nic,model=virtio-net-pci,macaddr=52:54:00:12:34:56\r\n"
            " \\ #net091: index=0,type=user,net=10.0.2.0,restrict=off\r\n"
            "lab: index=0,type=socket,mcast=230.77.0.1:7377\r\n")
    monkeypatch.setattr(qmp, "command", lambda *a, **k: text)
    assert netwatch.user_netdev("sock") == "#net091"


def test_a_blocked_machine_is_watched_from_boot(tmp_path):
    g = guests.Guest("t", {**guests.DEFAULTS, **machines.settings("t", {"from": "debian-13", "desktop": "xfce",
                                                                         "network": "off"})},
                     config.Layout(tmp_path), instance_name="a", instance_dir=tmp_path / "inst")
    cap = qemu.boot_capture(g)
    assert cap == tmp_path / "inst" / "net" / "boot.pcap" and cap.parent.is_dir()
    files = qemu.Files(disk=Path("d"), vars=Path("v"), qmp=Path("q"), pid=Path("p"), serial=Path("s"), seed=Path("e"))
    cmd = qemu.build_command(g, "run", files, port=2222, ovmf_code="c", name="n", display="none", audio="none",
                             accel="tcg", isolated=True, netcap=cap)
    assert cmd[cmd.index("-nic") + 1].startswith("user,id=net0,") and "restrict=on" in cmd[cmd.index("-nic") + 1]
    assert f"filter-dump,id=wjtest-netwatch,netdev=net0,file={cap},maxlen={netwatch.SNAP}" in cmd
    allowed = guests.Guest("t", {**g.conf, "GUEST_NETWORK": ""}, g.layout, instance_name="a", instance_dir=tmp_path / "inst")
    assert qemu.boot_capture(allowed) is None
    # Started with "Watch its network from boot": all it sends, from its first packet.
    assert qemu.boot_capture(allowed, watch=True) == cap
    assert cli.up_options(["t", "--netwatch"]) == (["t"], {"netwatch": "1"})


def test_the_network_tab_api(tmp_path, monkeypatch):
    """GET /instances/<vm>/net, POST …/net/watch|record|unrecord, a recording downloaded and
    deleted: QEMU's side (QMP) faked, the watch file written as QEMU would."""
    import asyncio
    import os

    from test_daemon import client_for

    from wjtest.daemon import server
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    d = server.Daemon(config.Layout(tmp_path / "home"), capacity_mb=20000, command=lambda *a, **k: None, ui_port=0)
    g = d._guest("debian-xfce/net")
    g.instance.mkdir(parents=True)
    g.pid_file.write_text(f"{os.getpid()}\n")                # running, as far as the daemon can tell
    objs: set[str] = set()
    dumps: dict[str, Path] = {}

    def add(sock, ident, netdev, file, maxlen):
        objs.add(ident)
        dumps[ident] = Path(file)
        Path(file).write_bytes(pcap(traffic()) if ident.startswith(netwatch.WATCH_ID) else pcap([]))
    monkeypatch.setattr(netwatch, "add_dump", add)
    monkeypatch.setattr(netwatch, "del_dump", lambda sock, ident: objs.discard(ident))
    monkeypatch.setattr(netwatch, "objects", lambda sock: set(objs))
    monkeypatch.setattr(netwatch, "user_netdev", lambda sock: "#net0")

    async def go():
        c, h = await client_for(d)
        base = "/api/v1/instances/debian-xfce/net/net"
        x = await (await c.get(base, headers=h)).json()
        assert x["running"] and not x["watching"] and x["network"] and x["recordings"] == []
        r = await c.post(f"{base}/watch", headers=h)
        assert r.status == 200, await r.text()
        for _ in range(40):
            x = await (await c.get(base, headers=h)).json()
            if x["packets"]:
                break
            await asyncio.sleep(0.1)
        assert x["watching"] and x["packets"] == 10
        assert {f["addr"] for f in x["flows"]} >= {"93.184.215.14", "203.0.113.9"}
        # A mark (what the agent and wjtest check use): nothing new after it, an unknown one refused.
        m = await (await c.post(f"{base}/mark", headers=h)).json()
        assert m["network"] is True and m["mark"]
        x = await (await c.get(f"{base}?since={m['mark']}", headers=h)).json()
        assert x["packets"] == 0 and x["flows"] == [] and x["mark"] == m["mark"]
        assert (await c.get(f"{base}?since=nope", headers=h)).status == 409
        x = await (await c.post(f"{base}/record", headers=h)).json()
        name = x["recording"]
        assert netwatch.RECORDING.match(name) and [r["name"] for r in x["recordings"]] == [name]
        assert (await c.delete(f"{base}/recordings/{name}", headers=h)).status == 409   # still recording
        x = await (await c.post(f"{base}/unrecord", headers=h)).json()
        assert x["recording"] is None
        r = await c.get(f"{base}/recordings/{name}", headers=h)
        assert r.status == 200 and (await r.read())[:4] == b"\xd4\xc3\xb2\xa1"
        assert (await c.get(f"{base}/recordings/..%2Fpid", headers=h)).status == 404
        assert (await c.delete(f"{base}/recordings/{name}", headers=h)).status == 200
        await c.post(f"{base}/unwatch", headers=h)
        for _ in range(40):
            if not (await (await c.get(base, headers=h)).json())["watching"]:
                break
            await asyncio.sleep(0.1)
        assert not list((g.instance / "net").glob("watch-*.pcap")) and not objs
        await c.close()
    asyncio.run(go())


def test_a_mark_sums_up_only_what_came_after():
    a = netwatch.Activity()
    frames = traffic()
    for k, f in enumerate(frames[:4]):                     # the lookup and the answered connection
        a.add(k, netwatch.packet(f, len(f)))
    base = a.snapshot()
    for k, f in enumerate(frames[4:7]):                    # then the unanswered ones
        a.add(10 + k, netwatch.packet(f, len(f)))
    s = a.summary(base)
    assert {f["addr"] for f in s["flows"]} == {"10.0.2.3", "203.0.113.9"} and s["packets"] == 3
    assert [x["name"] for x in s["lookups"]] == ["telemetry.example.net"]
    dns_flow = next(f for f in s["flows"] if f["addr"] == "10.0.2.3")
    assert dns_flow["out_packets"] == 1 and dns_flow["in_packets"] == 0 and dns_flow["state"] == "no answer"
    assert len(a.summary()["flows"]) == 3                  # everything still there without one


def test_the_agents_report_section_and_the_summary_column(tmp_path):
    import json
    import sys
    sys.path.insert(0, str(Path(netwatch.__file__).parent.parent / "agent"))
    try:
        import net
    finally:
        sys.path.pop(0)
    a = netwatch.Activity()
    for k, f in enumerate(traffic()):
        a.add(k, netwatch.packet(f, len(f)))
    act = {**a.summary(), "network": False}
    md = net.markdown(act)
    assert md.startswith("## Network") and "Network blocked" in md
    assert "| example.com (93.184.215.14) | tcp/443 | internet | 1 / 1 |" in md
    assert "telemetry.example.net" in md and "10.0.2.2" not in md          # wjtest's SSH left out
    assert "Not watched" in net.markdown(None)
    from wjtest.cli import testcmd
    f = tmp_path / "network.json"
    f.write_text(json.dumps(act))
    assert testcmd.network_line(f) == "3 destinations, 1 unanswered, 2 lookups (blocked)"
    assert testcmd.network_line(tmp_path / "nope.json") == ""


TRACE_LINES = [
    "Attaching 7 probes...",
    "D\tgetaddrinfo\t1726\tcurl\texample.com\t1713\tbash\tsshd-session",
    "D\tgetaddrinfo\t1700\tsshd-session\t10.0.2.2\t1\tsshd\tsystemd",          # an address: not a lookup
    "N\tudp\t425\tsystemd-resolve\t4\t10.0.2.3\t53\t1\tsystemd\tswapper/0",
    "N\ttcp\t1726\tcurl\t4\t93.184.215.14\t443\t1713\tbash\tsshd-session",
    "N\ttcp\t1800\tupdater\t4\t198.51.100.4\t443\t1790\tsampleapp\tsystemd",     # started by sampleapp
    "N\tudp\t1801\tsampleapp\t4\t127.0.0.53\t53\t1\tsystemd\tswapper/0",         # the local resolver
    "N\ttcp\t1802\tsampleapp\t4\t127.0.0.1\t631\t1\tsystemd\tswapper/0",         # loopback IPC: left out
    "D\tgetaddrinfo\t1801\tsampleapp\tupdates.example.org\t1\tsystemd\tswapper/0",
]


def traced_watcher(tmp_path):
    w = netwatch.Watcher("sock", tmp_path, None, proclog=netwatch.ProcLog(lambda cmd: ["true"]))
    for k, f in enumerate(traffic()):
        w.activity.add(k, netwatch.packet(f, len(f)))
    w.proclog.state = "running"
    for line in TRACE_LINES:
        w.proclog.feed(line, 100)
    return w


def test_processes_joined_to_what_went_on_the_wire(tmp_path):
    s = traced_watcher(tmp_path).summary()
    flows = {(f["addr"], f["port"]): f for f in s["flows"]}
    assert [p["comm"] for p in flows[("93.184.215.14", 443)]["processes"]] == ["curl"]
    assert [p["comm"] for p in flows[("10.0.2.3", 53)]["processes"]] == ["systemd-resolve"]
    assert flows[("203.0.113.9", 80)]["processes"] == []                       # on the wire, not traced
    up = flows[("198.51.100.4", 443)]                                          # traced, never on the wire
    assert up["state"] == "not sent" and up["processes"][0]["parent"] == "sampleapp"
    assert flows[("127.0.0.53", 53)]["state"] == "local resolver" and flows[("127.0.0.53", 53)]["kind"] == "dns"
    assert ("127.0.0.1", 631) not in flows
    looks = {x["name"]: x for x in s["lookups"]}
    assert {p["comm"] for p in looks["example.com"]["processes"]} == {"curl"}
    assert looks["updates.example.org"]["state"] == "not sent" and "10.0.2.2" not in looks
    assert s["procs"] == {"state": "running", "error": ""}


def test_the_verdict_on_a_projects_processes(tmp_path):
    s = traced_watcher(tmp_path).summary()
    v = netwatch.judge(s, ["sampleapp"], "none")
    assert v["state"] == "failed"
    assert {(b["what"], b["host"]) for b in v["breaches"]} == {
        ("connection", "198.51.100.4"), ("connection", "127.0.0.53"), ("lookup", "updates.example.org")}
    assert netwatch.judge_line(v).startswith("sampleapp: unexpected 127.0.0.53, 198.51.100.4, updates.example.org")
    ok = netwatch.judge(s, ["sampleapp"], ["*.example.org", "198.51.100.*", "127.0.0.53"])
    assert ok["state"] == "ok" and len(ok["used"]) == 3
    assert netwatch.judge(s, ["curl"])["state"] == "reported"
    assert netwatch.judge({**s, "procs": {"state": "unavailable", "error": "no bpftrace"}}, ["sampleapp"], "none")["state"] == "unknown"
    # The agent's view of the same: the checks' C11.
    import sys
    sys.path.insert(0, str(Path(netwatch.__file__).parent.parent / "agent"))
    try:
        import net
    finally:
        sys.path.pop(0)
    assert net.traced(s) and {u["host"] for u in net.involving(s, ["sampleapp"])} == {
        "198.51.100.4", "127.0.0.53", "updates.example.org"}
    md = net.markdown(s)
    assert "| Process |" in md and "| example.com (93.184.215.14) | tcp/443 | internet | curl |" in md


def test_a_check_fails_on_the_projects_unexpected_network_use(tmp_path):
    from wjtest.cli import guestcmds
    from wjtest import project as projmod
    root = tmp_path / "p"
    root.mkdir()
    (root / "wjtest.toml").write_text('[project]\nname = "demo"\n[network]\nprocesses = ["sampleapp"]\nexpect = "none"\n')
    proj = projmod.find(root)
    act = traced_watcher(tmp_path).summary()
    assert guestcmds.net_verdict(proj, act, 0) == 1 and act["verdict"]["state"] == "failed"
    (root / "wjtest.toml").write_text('[project]\nname = "demo"\n')
    act = traced_watcher(tmp_path).summary()
    assert guestcmds.net_verdict(projmod.find(root), act, 0) == 0 and "verdict" not in act


def test_the_trace_runs_over_ssh_and_says_when_bpftrace_is_missing(tmp_path):
    import time
    lines = "\\n".join(["Attaching 7 probes..."] + TRACE_LINES[1:3])
    p = netwatch.ProcLog(lambda cmd: ["sh", "-c", f"printf '{lines}\\n'; sleep 30"])
    assert "base64 -d" in p.command() and "sudo -n bpftrace" in p.command()
    p.start()
    for _ in range(50):
        if p.names:
            break
        time.sleep(0.05)
    assert p.state == "running" and "example.com" in p.names
    p.stop()
    q = netwatch.ProcLog(lambda cmd: ["sh", "-c", "echo WJTEST-NO-BPFTRACE; exit 3"])
    q.start()
    for _ in range(50):
        if q.state != "starting":
            break
        time.sleep(0.05)
    assert q.state == "unavailable" and "bpftrace" in q.error


def client_hello(name: str, before: int = 0) -> bytes:
    """A TLS ClientHello with `name` as its server name, after `before` bytes of another extension."""
    ext = b""
    if before:
        ext += struct.pack("!HH", 0xFE0D, before) + b"\0" * before
    n = name.encode()
    sni = struct.pack("!HBH", len(n) + 3, 0, len(n)) + n
    ext += struct.pack("!HH", 0, len(sni)) + sni
    body = b"\x03\x03" + b"\x11" * 32 + b"\x00" + struct.pack("!H", 4) + b"\x13\x01\x13\x02" + b"\x01\x00"
    body += struct.pack("!H", len(ext)) + ext
    hs = b"\x01" + len(body).to_bytes(3, "big") + body
    return b"\x16\x03\x01" + struct.pack("!H", len(hs)) + hs


def tcp_data(sport, dport, payload):
    return struct.pack("!HHIIBBHHH", sport, dport, 0, 0, 0x50, 0x18, 0, 0, 0) + payload


def test_names_from_tls_and_http():
    assert netwatch.tls_server_name(client_hello("API.Example.org")) == "api.example.org"
    assert netwatch.tls_server_name(client_hello("x.example", before=200)[:150]) is None     # past the bytes kept
    assert netwatch.tls_server_name(b"\x17\x03\x03\x00\x10" + b"\0" * 16) is None           # not a hello
    assert netwatch.http_host(b"GET / HTTP/1.1\r\nHost: Example.com:8080\r\nAccept: */*\r\n\r\n") == "example.com"
    assert netwatch.http_host(b"GET / HTTP/1.1\r\nHost: [fe80::1]:80\r\n") == "fe80::1"
    assert netwatch.http_host(b"SSH-2.0-OpenSSH\r\n") is None
    a = netwatch.Activity()
    hello = eth(True, ip4(G, "93.184.215.14", 6, tcp_data(50000, 443, client_hello("www.example.com"))))
    get = eth(True, ip4(G, "34.223.124.45", 6, tcp_data(50001, 80, b"GET / HTTP/1.1\r\nHost: neverssl.com\r\n\r\n")))
    for k, f in enumerate([*traffic()[:2], hello, get]):
        a.add(k, netwatch.packet(f, len(f)))
    flows = {f["addr"]: f for f in a.summary()["flows"]}
    # What the guest asked the server for wins over what a lookup gave the address.
    assert (flows["93.184.215.14"]["name"], flows["93.184.215.14"]["name_via"]) == ("www.example.com", "tls")
    assert (flows["34.223.124.45"]["name"], flows["34.223.124.45"]["name_via"]) == ("neverssl.com", "http")


def test_the_systems_own_traffic_apart():
    act = {"procs": {"state": "running"},
           "flows": [{"kind": "internet", "addr": "1.2.3.4", "name": "2.debian.pool.ntp.org", "processes": [{"comm": "systemd-timesyn"}]},
                     {"kind": "internet", "addr": "5.6.7.8", "name": "api.myapp.io", "processes": [{"comm": "myapp"}]},
                     {"kind": "internet", "addr": "9.9.9.9", "name": "x.microsoft.com", "processes": [{"comm": "myapp"}]},
                     {"kind": "internet", "addr": "8.8.8.8", "name": "", "processes": [{"comm": "updater", "parent": "myapp"}]},
                     {"kind": "dns", "addr": "10.0.2.3", "name": "", "processes": [{"comm": "systemd-resolve"}]},
                     {"kind": "internet", "addr": "4.4.4.4", "name": "telemetry.mycorp.net", "processes": [{"comm": "agentd"}]},
                     {"kind": "wjtest", "addr": "10.0.2.2", "name": "", "processes": []}],
           "lookups": [{"name": "2.debian.pool.ntp.org", "processes": [{"comm": "sd-resolve"}]},
                       {"name": "api.myapp.io", "processes": [{"comm": "myapp"}]},
                       {"name": "settings-win.data.microsoft.com", "processes": [{"comm": "svchost"}]}]}
    netwatch.classify(act, extra=["*.mycorp.net"], project=["myapp"])
    sys_flows = {f["addr"] for f in act["flows"] if f["system"]}
    # A system process's, the resolver's; a microsoft.com name reached by the project isn't;
    # a project pattern makes another host the system's; wjtest's own is neither.
    assert sys_flows == {"1.2.3.4", "10.0.2.3"}
    act["flows"][5]["processes"] = []                     # not traced: the name decides
    netwatch.classify(act, extra=["*.mycorp.net"])
    assert act["flows"][5]["system"]
    assert [x["name"] for x in act["lookups"] if x["system"]] == ["2.debian.pool.ntp.org", "settings-win.data.microsoft.com"]
    untraced = {"flows": [{"kind": "internet", "addr": "1.1.1.1", "name": "ocsp.digicert.com"},
                          {"kind": "internet", "addr": "2.2.2.2", "name": "api.myapp.io"}], "lookups": []}
    netwatch.classify(untraced)
    assert [f["system"] for f in untraced["flows"]] == [True, False]


def test_windows_processes_and_full_names():
    import base64
    p = netwatch.ProcLog(lambda cmd: [cmd], windows=True)
    cmd = p.command()
    assert cmd.startswith("powershell -NoProfile -NonInteractive -ExecutionPolicy Bypass -EncodedCommand ")
    script = base64.b64decode(cmd.split()[-1]).decode("utf-16-le")
    assert "EventID=5156 or EventID=5157" in script and "DNS-Client/Operational" in script and "wjtest-netwatch.pid" in script
    assert script.startswith("$Mode = 'trace'") and "EventLogWatcher" in script
    restore = base64.b64decode(p.command("restore").split()[-1]).decode("utf-16-le")
    assert restore.startswith("$Mode = 'restore'") and "auditpol /backup" in restore
    assert p.feed("N\ttcp\t2304\tpowershell\t4\t172.66.147.243\t443\t3676\tsshd\tsshd", 1)
    assert p.feed("D\tDnsQuery\t2304\tpowershell\texample.com\t3676\tsshd\tsshd", 1)
    assert p.feed("N\ttcp\t5280\tMicrosoftEdgeUpdate\t4\t74.144.88.1\t443\t912\tservices\twininit", 1)
    procs = [x for v in p.conns.values() for x in v["procs"].values()]
    # Windows names are whole and any case; Linux ones are cut at 15 characters.
    assert [x["comm"] for x in netwatch.involves(procs, ["microsoftedgeupdate"])] == ["MicrosoftEdgeUpdate"]
    assert netwatch.involves([{"comm": "MicrosoftEdgeUp"}], ["MicrosoftEdgeUpdate"])
    import time
    q = netwatch.ProcLog(lambda cmd: ["sh", "-c", "echo WJTEST-NO-ADMIN; exit 3"], windows=True)
    q.start()
    for _ in range(50):
        if q.state != "starting":
            break
        time.sleep(0.05)
    assert q.state == "unavailable" and "administrator" in q.error


def test_the_windows_traces_own_times_and_the_whole_lineage():
    """Windows lines carry the event's time by the guest's clock; keep-alives give the clock's
    difference. Both traces give the parent and five above it."""
    p = netwatch.ProcLog(lambda cmd: [cmd], windows=True)
    p.keepalive(". 1000000", 2000.5)                       # the guest's clock is 1000.5 s behind
    p.keepalive(". 1001000", 2001.7)                       # a slower one: the quickest counts
    assert p.when("1000200", 3000) == pytest.approx(2000.7) and p.when("x", 3000) == 3000
    assert p.feed("@1000200\tN\ttcp\t7\tsampleapp\t4\t1.2.3.4\t443\t6\tcmd\tpowershell\tsshd\tservices\twininit", 3000)
    x = p.conns[("tcp", "1.2.3.4", 443)]
    pr = next(iter(x["procs"].values()))
    assert x["first"] == pytest.approx(2000.7) and pr["ancestors"] == ["powershell", "sshd", "services", "wininit"]
    assert pr["grandparent"] == "powershell"
    # Matched however far down: a process started by the app's grandparent's grandparent.
    assert netwatch.involves([pr], ["services"]) and not netwatch.involves([pr], ["explorer"])
    # Linux: the kernel's swapper above init is dropped; older lines (one grandparent) still read.
    q = netwatch.ProcLog(lambda cmd: [cmd])
    assert q.feed("N\tudp\t9\tcurl\t4\t5.6.7.8\t53\t8\tbash\tsshd\tsystemd\tswapper/0\tswapper/0\tswapper/0", 5)
    assert q.feed("D\tgetaddrinfo\t9\tcurl\texample.com\t8\tbash\tsshd", 5)
    assert next(iter(q.conns[("udp", "5.6.7.8", 53)]["procs"].values()))["ancestors"] == ["sshd", "systemd"]
    assert next(iter(q.names["example.com"]["procs"].values()))["ancestors"] == ["sshd"]


def test_a_windows_watch_sets_its_auditing_back_when_it_stops(tmp_path):
    ran = []

    def argv(cmd):
        ran.append(cmd)
        return ["true"]
    p = netwatch.ProcLog(argv, windows=True)
    p.stop()
    assert p.restored.wait(5) and len(ran) == 1
    import base64
    assert base64.b64decode(ran[0].split()[-1]).decode("utf-16-le").startswith("$Mode = 'restore'")
    p.stop()                                               # once only
    assert len(ran) == 1


def test_a_mark_reads_the_file_up_to_now_and_an_idle_watch_stops(tmp_path, monkeypatch):
    """No waiting for the reader's next pass: what QEMU wrote before the mark counts before it.
    Nobody asking for `idle` seconds stops the watch (and says so)."""
    import struct
    import time as _t
    monkeypatch.setattr(netwatch, "add_dump", lambda *a: None)
    monkeypatch.setattr(netwatch, "del_dump", lambda *a: None)
    monkeypatch.setattr(netwatch, "user_netdev", lambda sock: "net0")
    monkeypatch.setattr(netwatch, "objects", lambda sock: set())
    sock = tmp_path / "qmp.sock"
    sock.write_text("")
    w = netwatch.Watcher(str(sock), tmp_path / "net", None, idle=1.2)
    w.start()
    f = tmp_path / "net" / "watch-1.pcap"
    frames = traffic()
    with open(f, "wb") as fh:                              # QEMU writes the file
        fh.write(struct.pack("<IHHiIII", 0xA1B2C3D4, 2, 4, 0, 0, 65535, 1))
        m0 = w.mark()
        for k, fr in enumerate(frames[:4]):
            fh.write(struct.pack("<IIII", 100 + k, 0, len(fr), len(fr)) + fr)
        fh.flush()
        m1 = w.mark()                                      # at once: the reader hasn't had its turn
    assert w.summary(m0, m1)["packets"] == 4
    for _ in range(60):
        if not w.running:
            break
        _t.sleep(0.1)
    assert not w.running and w.stopped_idle and w.summary()["idle"]


def test_each_checks_own_network_use(tmp_path):
    """Marks at each check's start and end: a summary between two of them (ranges)."""
    w = netwatch.Watcher("sock", tmp_path, None)
    frames = traffic()
    m0 = w.mark()
    for k, f in enumerate(frames[:4]):                     # check 1: the lookup and example.com
        w.activity.add(k, netwatch.packet(f, len(f)))
    m1 = w.mark()
    m2 = w.mark()
    for k, f in enumerate(frames[4:7]):                    # check 2: what got no answer
        w.activity.add(10 + k, netwatch.packet(f, len(f)))
    m3 = w.mark()
    first, second, bad = w.ranges([(m0, m1), (m2, m3), ("nope", m3)])
    assert {f["addr"] for f in first["flows"]} == {"10.0.2.3", "93.184.215.14"} and first["packets"] == 4
    assert {f["addr"] for f in second["flows"]} == {"10.0.2.3", "203.0.113.9"} and second["packets"] == 3
    assert [x["name"] for x in second["lookups"]] == ["telemetry.example.net"] and bad is None
    # The agent's compact form, as a check's results.json keeps it.
    import sys
    sys.path.insert(0, str(Path(netwatch.__file__).parent.parent / "agent"))
    try:
        import net
    finally:
        sys.path.pop(0)
    c = net.compact(second)
    assert {f["addr"] for f in c["flows"]} == {"10.0.2.3", "203.0.113.9"}
    assert [x["name"] for x in c["lookups"]] == ["telemetry.example.net"] and c["packets"] == 3


def test_between_two_marks_only_the_processes_seen_then(tmp_path):
    """A check's window: the processes the trace saw in it, not the ones before."""
    p = netwatch.ProcLog(lambda cmd: ["true"])
    p.state = "running"
    p.feed("N\ttcp\t10\tearly\t4\t203.0.113.9\t80\t1\tsh\tsh", 100)
    p.feed("N\ttcp\t11\tlate\t4\t203.0.113.9\t80\t1\tsh\tsh", 200)
    s = {"flows": [], "lookups": []}
    out = p.attach(s, 150, lambda a, b, c: "internet", until=250)
    assert [x["comm"] for x in out["flows"][0]["processes"]] == ["late"]


def test_what_the_guest_traces_is_bounded():
    p = netwatch.ProcLog(lambda cmd: ["true"])
    assert not p.feed("D\tgetaddrinfo\t1\tx\t" + "a" * 5000 + "\t1\tsh\tsh", 1)          # a line too long
    assert p.feed("D\tgetaddrinfo\t1\t" + "c" * 400 + "\texample.com\t1\tsh\tsh", 1)
    assert max(len(x["comm"]) for v in p.names.values() for x in v["procs"].values()) == 255
    assert "mktemp" in p.command() and "/tmp/wjtest-connections.bt" not in p.command()
    ps1 = netwatch.TRACE_WINDOWS.read_text()
    # A pid from before a reboot is only ended when it's still an earlier trace.
    assert "$p.Name -eq 'powershell.exe'" in ps1 and "-like '*-EncodedCommand*'" in ps1


def test_an_unreadable_packet_doesnt_end_the_watch(tmp_path, monkeypatch):
    w = netwatch.Watcher("sock", tmp_path, None)
    f = tmp_path / "w.pcap"
    f.write_bytes(pcap(traffic()[:3]))
    calls = []

    def flaky(frame, length, net=netwatch.SLIRP):
        calls.append(1)
        if len(calls) == 2:
            raise ValueError("odd")
        return real(frame, length, net)
    real = netwatch.packet
    monkeypatch.setattr(netwatch, "packet", flaky)
    with open(f, "rb") as fh:
        w._read(fh, netwatch.Pcap())
    assert w.activity.packets == 2 and w.activity.skipped == 1


# ---- macOS VMs (Virtualization.framework through wjtest-vz) ---------------------------------

MAC_LINES = """\
1795798179.105789 (en0, proc mDNSResponder:179, eproc curl:717, svc BE, out, so) IP 192.168.64.15.53704 > 192.168.64.1.53: 46028+ A? probe.example.org. (42)
1795798179.157559 (en0, proc mDNSResponder:179, eproc curl:717, svc BE, in, so) IP 192.168.64.1.53 > 192.168.64.15.53704: 46028 NXDomain 0/1/0 (103)
1795798162.907328 (en0, proc curl:700, svc CTL, out, so) IP 192.168.64.15.49160 > 34.223.124.45.80: Flags [SEW], seq 1, win 65535, length 0
1795798162.907351 (en0, proc curl:700, svc CTL, out, re, so) IP 192.168.64.15.49160 > 34.223.124.45.80: Flags [S], seq 1, win 65535, length 0
1795798135.939924 (en0, proc cloudd:447, svc BE, out, ch) IP6 fe80::1c2b:3d4e:5f60:7182.60343 > 2a01:b740::1.443: quic, protected
1795798184.0 (lo0, proc mDNSResponder:179, eproc :179, svc CTL, out, so) IP 127.0.0.1.5353 > 224.0.0.251.5353: 0*- [0q] 9/0/6 (486)
1795798185.5 (en0, proc ping:9, svc BE, out, so) IP 192.168.64.15 > 1.1.1.1: ICMP echo request, id 1, seq 0, length 64
1795800095.649327 (en0, proc :0, eproc :0, svc CTL, out) IP 0.0.0.0.68 > 255.255.255.255.67: BOOTP/DHCP, Request from 02:77:6a:e6:70:99, length 300
"""


def test_the_macos_trace_turns_tcpdump_into_the_usual_lines():
    """connections-macos.pl, as run in the guest (here on this computer's perl and ps): out
    only, once each, a lookup named after the program that asked, loopback and ICMP left out."""
    import shutil
    import subprocess
    if not shutil.which("perl"):
        pytest.skip("no perl")
    out = subprocess.run(["perl", str(netwatch.TRACE_MACOS)], input=MAC_LINES, capture_output=True, text=True,
                         timeout=30).stdout.splitlines()
    lines = [x for x in out if not x.startswith(". ")]
    assert lines[0] == "Attaching: pktap" and any(x.startswith(". ") for x in out)
    assert [x.split("\t")[1:8] for x in lines[1:]] == [
        ["D", "DnsQuery", "717", "curl", "probe.example.org", "0", "?"],
        ["N", "tcp", "700", "curl", "4", "34.223.124.45", "80"],
        ["N", "udp", "447", "cloudd", "6", "2a01:b740::1", "443"],
        ["N", "udp", "0", "kernel_task", "4", "255.255.255.255", "67"]]
    assert lines[1].startswith("@1795798179105\t")
    p = netwatch.ProcLog(lambda cmd: [cmd], macos=True)
    assert all(p.feed(x, 1795798200) for x in lines[1:])
    assert p.names["probe.example.org"]["procs"][("curl", 717)]["first"] == 1795798200   # no keep-alive yet: now
    assert ("tcp", "34.223.124.45", 80) in p.conns


def test_the_macos_trace_names_who_asked_for_an_mdns_lookup(tmp_path):
    """mDNS (.local) queries: pktap names mDNSResponder; its log names the program that asked
    (the host name masked), so each query is named after the lookup that started nearest it.
    A name keeps its first program when mDNSResponder asks again beside another's question."""
    import os
    import shutil
    import subprocess
    import time as _time
    if not shutil.which("perl"):
        pytest.skip("no perl")
    now = _time.time() - 20

    def local(t):
        return _time.strftime("%Y-%m-%d %H:%M:%S", _time.localtime(t)) + f".{int(t % 1 * 1000):03d}"
    log = tmp_path / "log.txt"
    log.write_text(
        f"{local(now)} Df mDNSResponder[183:4df] [com.apple.mDNSResponder:Default] [R101] DNSServiceGetAddrInfo "
        "START -- hostname: <mask.hash: 'x'>, protocols: 1, flags: 0x1000, interface index: 0, client pid: 495 (dns-sd), name hash: f\n"
        f"{local(now + 1)} Df mDNSResponder[183:4df] [com.apple.mDNSResponder:Default] [R102] DNSServiceGetAddrInfo "
        "START -- hostname: <mask.hash: 'y'>, protocols: 1, client pid: 496 (ping), name hash: e\n"
        f"{local(now + 1)} Df mDNSResponder[183:4df] [com.apple.mDNSResponder:Default] [R103] DNSServiceCreateConnection "
        "START PID[391](rapportd)\n")
    pkt = (f"{now + 0.2:.6f} (en0, proc mDNSResponder:183, eproc :183, svc CTL, out, so) IP 192.168.64.3.5353 > "
           "224.0.0.251.5353: 0 [2q] PTR (QU)? _rdlink._tcp.local. A (QU)? first.local. (55)\n"
           f"{now + 1.2:.6f} (en0, proc mDNSResponder:183, eproc :183, svc CTL, out, so) IP 192.168.64.3.5353 > "
           "224.0.0.251.5353: 0 [2q] A (QM)? first.local. A (QM)? second.local. (55)\n"
           f"{now - 15:.6f} (en0, proc mDNSResponder:183, eproc :183, svc CTL, out, so) IP 192.168.64.3.5353 > "
           "224.0.0.251.5353: 0 [1q] A (QM)? nobody.local. (30)\n")
    p = subprocess.Popen(["perl", str(netwatch.TRACE_MACOS)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
                         env={**os.environ, "WJTEST_MDNS_LOG": f"cat {log}; sleep 5"})
    _time.sleep(1)                                     # the log first, as it usually is by then
    p.stdin.write(pkt)
    p.stdin.flush()
    _time.sleep(2.5)                                   # held 1.5 s for the log, then named
    p.stdin.close()
    out = p.stdout.read().splitlines()
    p.wait(10)
    got = {x.split("\t")[5]: (x.split("\t")[3], x.split("\t")[4]) for x in out if "\tDnsQuery\t" in x}
    assert got == {"first.local": ("495", "dns-sd"), "second.local": ("496", "ping"),
                   "nobody.local": ("0", "mDNSResponder")}


def test_the_macos_trace_command():
    import base64
    p = netwatch.ProcLog(lambda cmd: [cmd], macos=True)
    cmd = p.command()
    assert "tcpdump -i pktap,all -k" in cmd and "--immediate-mode" in cmd and "WJTEST-NO-ADMIN" in cmd
    script = base64.b64decode(cmd.split("echo ")[2].split(" |")[0]).decode()
    assert "Attaching: pktap" in script
    # macOS cuts names at 16 characters: a project's longer name, and the system list's, still match.
    assert netwatch.involves([{"comm": "SampleAppHelperA"}], ["SampleAppHelperApp"])
    assert netwatch.classify({"flows": [{"kind": "internet", "addr": "1.2.3.4", "processes": [
        {"comm": "CloudTelemetrySe"}]}], "lookups": []})["flows"][0]["system"]


class FakeCapture:
    def __init__(self):
        self.live, self.calls = set(), []

    def ids(self):
        return set(self.live)

    def add(self, ident, file, snap):
        self.calls.append(("add", ident, snap))
        self.live.add(ident)
        file.write_bytes(b"")

    def remove(self, ident):
        self.calls.append(("remove", ident))
        self.live.discard(ident)

    def alive(self):
        return True


def test_a_macos_vm_is_watched_through_its_capture_with_its_own_addresses(tmp_path):
    """Another capture source (wjtest-vz's), and a frame's direction from the guest's MAC (no
    slirp there); a blocked guest's self-assigned addresses are network setup."""
    guest = netwatch.mac_bytes("02:77:6a:01:02:03")
    net = netwatch.Net(guest_mac=guest)
    frames = traffic()
    out = frames[0][:6] + guest + frames[0][12:]  # what the guest sent: its MAC as the source
    back = frames[0][:6] + b"\x02\x00\x00\x00\x00\x01" + frames[0][12:]
    assert netwatch.packet(out, len(out), net)["from_guest"] and not netwatch.packet(back, len(back), net)["from_guest"]
    assert netwatch.kind_of("169.254.3.4", 5353, "udp", set(), None, net) == "setup"
    assert netwatch.kind_of("10.0.2.2", 80, "tcp", set(), None, net) == "internet"     # no slirp host there
    cap = FakeCapture()
    w = netwatch.Watcher(cap, tmp_path, None, net=net, idle=None)
    w.start()
    w.stop()
    for _ in range(50):
        if not w.running:
            break
        time.sleep(0.05)
    assert cap.calls == [("add", "wjtest-netwatch-1", netwatch.SNAP), ("remove", "wjtest-netwatch-1")]
    assert netwatch.start_recording(cap, tmp_path).startswith("rec-") and netwatch.recording_now(cap)
    netwatch.stop_recording(cap)
    assert not netwatch.recording_now(cap)


def mdns_query(*questions):
    body = b"".join(qname(n) + struct.pack("!HH", t, 0x8001) for n, t in questions)   # QU bit set
    return struct.pack("!HHHHHH", 0, 0, len(questions), 0, 0, 0) + body


def mdns_answer(name, addr):
    rr = qname(name) + struct.pack("!HHIH", 1, 0x8001, 120, 4) + ipaddress.IPv4Address(addr).packed
    return struct.pack("!HHHHHH", 0, 0x8400, 0, 1, 0, 0) + rr


def test_mdns_queries_for_host_names_are_lookups():
    """A .local host name asked of the local network is a lookup (each question of the
    message); service browsing, others' announcements and others' questions aren't."""
    M = "224.0.0.251"
    frames = [
        eth(True, ip4(G, M, 17, udp(5353, 5353, mdns_query(("printer.local", 1), ("printer.local", 28),
                                                           ("_companion-link._tcp.local", 12))))),
        eth(True, ip4(G, M, 17, udp(5353, 5353, mdns_query(("printer.local", 1))))),          # asked again
        eth(False, ip4("10.0.2.99", M, 17, udp(5353, 5353, mdns_answer("printer.local", "10.0.2.99")))),
        eth(False, ip4("10.0.2.98", M, 17, udp(5353, 5353, mdns_answer("other.local", "10.0.2.98")))),
        eth(False, ip4("10.0.2.98", M, 17, udp(5353, 5353, mdns_query(("theirs.local", 1))))),
        eth(True, ip4(G, M, 17, udp(5353, 5353, mdns_answer("guest.local", G)))),          # its own announcement
    ]
    a = netwatch.Activity()
    for k, f in enumerate(frames):
        a.add(k, netwatch.packet(f, len(f)))
    got = {(x["name"], x["type"]): x for x in a.summary()["lookups"]}
    assert set(got) == {("printer.local", "A"), ("printer.local", "AAAA")}
    assert got[("printer.local", "A")]["asked"] == 2 and got[("printer.local", "A")]["state"] == "answered"
    assert got[("printer.local", "A")]["addrs"] == ["10.0.2.99"] and got[("printer.local", "A")]["mdns"]
    assert got[("printer.local", "AAAA")]["asked"] == 1
    # The flow itself is network setup (multicast), as before.
    assert next(f for f in a.summary()["flows"] if f["addr"] == M)["kind"] == "setup"
    # Unicast DNS is as it was: one question, no mdns mark.
    u = netwatch.dns(dns_query(1, "example.com"))
    assert u["questions"] == [("example.com", "A")] and "mdns" not in u


# ---- a macOS VM on Apple's NAT: its packets from the host's bridge (wjtest-netcap) ----------------
NETCAP_SRC = netwatch.Path(netwatch.__file__).parent.parent / "recipes" / "macos" / "wjtest-netcap"


@pytest.mark.parametrize("args,why", [
    (["bridge100", "02:77:6a:00:00:01", "1514"], "usage"),
    (["en0", "02:77:6a:00:00:01", "1514", "/x.pcap"], "not a VM bridge"),
    (["bridge100", "02:77:6A:00:00:01", "1514", "/x.pcap"], "not a MAC address"),
    (["bridge100", "02:77:6a:00:00:01 or host 1.1.1.1", "1514", "/x.pcap"], "not a MAC address"),
    (["bridge100", "02:77:6a:00:00:01", "-z", "/x.pcap"], "not a snapshot length"),
])
def test_the_capture_helper_takes_nothing_but_what_it_checks(args, why):
    """wjtest-netcap runs as root through sudo: anything but a VM bridge, one MAC address, a
    length and a .pcap file under the caller's own wjtest data is refused before tcpdump."""
    import subprocess
    r = subprocess.run(["sh", str(NETCAP_SRC), *args], capture_output=True, text=True,
                       env={"PATH": "/usr/bin:/bin", "SUDO_USER": "wjtest"})
    assert r.returncode == 2 and why in r.stderr
    r = subprocess.run(["sh", str(NETCAP_SRC), "bridge100", "02:77:6a:00:00:01", "1514", "/x.pcap"],
                       capture_output=True, text=True, env={"PATH": "/usr/bin:/bin"})
    assert r.returncode == 2 and "through sudo" in r.stderr                      # not run through sudo


IFCONFIG = """lo0: flags=8049<UP,LOOPBACK,RUNNING,MULTICAST> mtu 16384
\tinet 127.0.0.1 netmask 0xff000000
en0: flags=8863<UP,BROADCAST> mtu 1500
\tinet 192.168.1.50 netmask 0xffffff00 broadcast 192.168.1.255
bridge100: flags=8a63<UP,BROADCAST,SMART,RUNNING,ALLMULTI,SIMPLEX,MULTICAST> mtu 1500
\toptions=3<RXCSUM,TXCSUM>
\tinet 192.168.64.1 netmask 0xffffff00 broadcast 192.168.64.255
\tmember: vmenet0 flags=3<LEARNING,DISCOVER>
"""


def test_the_nat_bridge_and_its_gateway(monkeypatch):
    import subprocess
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 0, IFCONFIG, ""))
    assert netwatch.nat_bridge() == ("bridge100", "192.168.64.1")
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 0, IFCONFIG.split("bridge100")[0], ""))
    assert netwatch.nat_bridge() == ("", "")


def test_a_host_capture_starts_and_stops_one_tcpdump_per_id(tmp_path, monkeypatch):
    """HostCapture: the helper run with the bridge, the VM's MAC, the length and the file; ids
    while it runs; removed, it's gone. Without the helper: what to run (node install)."""
    cap = netwatch.HostCapture("02:77:6A:00:00:01", tmp_path / "control.sock")
    monkeypatch.setattr(netwatch, "NETCAP", tmp_path / "missing")
    with pytest.raises(RuntimeError, match="sudo wjtest node install"):
        cap.add("w", tmp_path / "w.pcap", 1514)
    fake = tmp_path / "tcpdump"           # named so the stop finds it as it finds tcpdump
    fake.write_text('#!/bin/sh\necho "$@" > "$4.args"\n: > "$4"\nexec sleep 30\n')
    fake.chmod(0o755)
    monkeypatch.setattr(netwatch, "NETCAP", fake)
    monkeypatch.setattr(netwatch, "NETCAP_VIA", [])
    monkeypatch.setattr(netwatch, "nat_bridge", lambda: ("bridge100", "192.168.64.1"))
    stopped = []
    real_run = __import__("subprocess").run
    cap.add("w", tmp_path / "w.pcap", 1514)            # waits until the file is there
    assert cap.ids() == {"w"}
    assert (tmp_path / "w.pcap.args").read_text().split() == ["bridge100", "02:77:6a:00:00:01", "1514", str(tmp_path / "w.pcap")]
    p = netwatch._host_caps[(cap.mac, "w")][0]
    import subprocess
    monkeypatch.setattr(subprocess, "run", lambda argv, **k: stopped.append(argv) or p.terminate() or real_run(["true"]))
    cap.remove("w")
    assert cap.ids() == set() and stopped and stopped[0][:4] == ["pkill", "-TERM", "-U", str(__import__("os").getuid())]


def test_a_containers_capture_helper_is_part_of_it():
    from wjtest.network import netwatch
    c = "wjtest-debian-13-xfce-20261207-150807-app-linux"
    assert netwatch.is_capture_helper(f"{c}-wjtest-netwatch-0") and netwatch.is_capture_helper(f"{c}-wjtest-netrecord")
    assert not netwatch.is_capture_helper(c) and not netwatch.is_capture_helper("wjtest-netwatch-thing")


def test_a_capture_left_by_a_run_is_removed(monkeypatch):
    """One whose container is gone (a rotation's, started as its watch ended) goes; one whose
    container is there stays."""
    import subprocess

    from wjtest.network import netwatch
    c1, c2 = "wjtest-debian-13-xfce-20261207-153036-app-linux", "wjtest-debian-13-xfce-20261207-160000"
    names = [f"{c1}-wjtest-netwatch-1", c2, f"{c2}-wjtest-netwatch-0", "postgres"]
    removed = []

    def run(cmd, **k):
        if cmd[1] == "rm":
            removed.append(cmd[-1])
        return subprocess.CompletedProcess(cmd, 0, "\n".join(names), "")
    monkeypatch.setattr(subprocess, "run", run)
    assert netwatch.remove_orphan_helpers("docker") == [f"{c1}-wjtest-netwatch-1"] == removed
    removed.clear()
    netwatch.ContainerCapture("docker", c2, "img", "/b").remove_all()
    assert removed == [f"{c2}-wjtest-netwatch-0"]


def test_stopping_waits_for_a_capture_being_started(tmp_path):
    import threading

    from wjtest.network import netwatch
    w = netwatch.Watcher("sock", tmp_path, None)
    started = threading.Event()

    def slow():
        started.set()
        time.sleep(0.3)                           # a rotation's new capture, starting
        w.done_late = True
    w._thread = threading.Thread(target=slow)
    w._thread.start()
    started.wait()
    w.stop(wait=5)
    assert getattr(w, "done_late", False)
