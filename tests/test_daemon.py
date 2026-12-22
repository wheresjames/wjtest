"""wjtestd's API with a fake job command (no VMs or containers): infrastructure jobs, leases,
holds and the SSH relay."""

import asyncio
import json
import os
import sys
import threading
import time

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from wjtest import config, util
from wjtest.client import Client
from wjtest.daemon import server

FAKE = r"""
import sys, time
args = sys.argv[1:]
print("ran", " ".join(args), flush=True)
if "slow" in " ".join(args):
    time.sleep(1.0)
sys.exit(3 if "fail" in args else 0)
"""


def fake_command(argv):
    return [sys.executable, "-c", FAKE, *argv]


def fake_image(layout, guest):
    img = layout.images / guest / "wjtest-import"
    img.mkdir(parents=True)
    (img / "base.qcow2").write_bytes(b"")
    (layout.images / guest / "current").symlink_to("wjtest-import")


def fake_running(layout, guest, inst="default", port=2222):
    """An instance the daemon thinks is running: its pid file names a live process (us)."""
    d = layout.instances / guest / inst
    d.mkdir(parents=True, exist_ok=True)
    (d / "pid").write_text(str(os.getpid()))
    (d / "port").write_text(f"{port}\n")


@pytest.fixture
def daemon(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    layout = config.Layout(tmp_path / "home")
    return server.Daemon(layout, capacity_mb=20000, command=fake_command, ui_port=0)


async def client_for(d):
    srv = TestServer(server.make_app(d), host="127.0.0.1")
    await srv.start_server()
    d.ui_port = srv.port
    c = TestClient(srv)
    await c.start_server()
    return c, {"Authorization": f"Bearer {d.token}"}


async def wait_job(c, h, jid, timeout=10):
    t0 = time.time()
    while time.time() - t0 < timeout:
        j = await (await c.get(f"/api/v1/jobs/{jid}", headers=h)).json()
        if j["state"] not in ("queued", "running"):
            return j
        await asyncio.sleep(0.05)
    raise AssertionError(f"{jid} did not finish")


def test_ui_auth(daemon, monkeypatch):
    from wjtest.daemon import localpeer
    from wjtest.daemon import server as srv

    async def go():
        c, h = await client_for(daemon)
        try:
            # This user's browser: in without signing in; but not from another port's page.
            assert (await c.get("/api/v1/info")).status == 200
            assert (await c.get("/api/v1/info", headers={"Sec-Fetch-Site": "same-origin"})).status == 200
            assert (await c.get("/api/v1/info", headers={"Sec-Fetch-Site": "same-site"})).status == 403
            assert (await c.get("/", headers={"Sec-Fetch-Site": "cross-site"})).status == 200     # the page is anyone's
            # Another user's program (or a system where it can't tell): a session, from the code.
            monkeypatch.setattr(localpeer, "same_user", lambda *a: False)
            srv._PEERS.clear()
            assert (await c.get("/api/v1/info")).status == 401
            assert (await c.get("/api/v1/info", headers={"Host": "evil.example:80"})).status == 403
            # The page is anyone's; the API takes a session from a one-time code, never a cookie.
            r = await c.get("/?token=" + daemon.token)
            assert r.status == 200 and "Set-Cookie" not in r.headers
            code = (await (await c.post("/api/v1/ui/code", headers=h)).json())["code"]
            r = await c.post("/api/v1/ui/session", json={"code": code})
            sess = {"Authorization": "Bearer " + (await r.json())["session"]}
            assert (await c.post("/api/v1/ui/session", json={"code": code})).status == 403    # once
            assert (await c.get("/api/v1/info", headers=sess)).status == 200
            t = (await (await c.post("/api/v1/ui/ticket", json={"path": "/api/v1/info"}, headers=sess)).json())["ticket"]
            assert (await c.get("/api/v1/jobs?ticket=" + t)).status == 401                    # its path only
            t = (await (await c.post("/api/v1/ui/ticket", json={"path": "/api/v1/info"}, headers=sess)).json())["ticket"]
            assert (await c.get("/api/v1/info?ticket=" + t)).status == 200
            assert (await c.get("/api/v1/info?ticket=" + t)).status == 401                    # once
            assert (await c.get("/api/v1/info", headers=h)).status == 200
            r = await c.post("/api/v1/jobs", json={"argv": ["vm", "list"]},
                             headers={**h, "Origin": "http://evil.example"})
            assert r.status == 403
        finally:
            await c.close()
    asyncio.run(go())


def test_jobs_are_infrastructure_only(daemon):
    async def go():
        c, h = await client_for(daemon)
        try:
            for argv in (["check", "fedora-kde"], ["test"], ["deploy", "x"], ["task", "t", "x"]):
                r = await c.post("/api/v1/jobs", json={"argv": argv}, headers=h)
                assert r.status == 409 and "runs in a terminal" in await r.text()
            r = await c.post("/api/v1/jobs", json={"argv": ["container", "build", "debian-13-xfce"]}, headers=h)
            j = await wait_job(c, h, (await r.json())["id"])
            assert j["state"] == "done" and j["locks"] == ["container-image:debian-13-xfce"]
            info = await (await c.get("/api/v1/info", headers=h)).json()
            assert "projects" not in info
        finally:
            await c.close()
    asyncio.run(go())


def test_an_apk_on_a_vm_device_is_gated_by_the_vms_engine(daemon, monkeypatch):
    """android open --on vm:<machine> or android-35@vm:<machine>: the machine's engine decides;
    a device on this computer: Physical."""
    gated = []
    monkeypatch.setattr(daemon, "engine_gate", lambda eid, remote: eid and gated.append(eid))
    monkeypatch.setattr(daemon, "engine_of_name", lambda name: f"engine:{name}")
    monkeypatch.setattr(daemon.jobs, "submit", lambda argv, **k: {"id": "j-1"})
    for on in ("vm:debian-13-xfce", "android-35@vm:debian-13-xfce", "android-35@host/emulator-5600", "host"):
        daemon.submit_command(["android", "open", "/tmp/app.apk", "--on", on], None, {})
    assert gated == ["engine:debian-13-xfce", "engine:debian-13-xfce", "physical", "physical"]


def test_lease_starts_and_discards_an_instance(daemon):
    fake_image(daemon.layout, "ubuntu-gnome")

    async def go():
        c, h = await client_for(daemon)
        try:
            lease = await (await c.post("/api/v1/leases", json={"target": "qemu:ubuntu-gnome"}, headers=h)).json()
            assert lease["state"] == "active" and lease["ref"].startswith("ubuntu-gnome/l-")
            j = await wait_job(c, h, lease["info"]["start_job"])
            assert j["argv"] == ["vm", "up", lease["ref"]] and j["state"] == "done"
            r = await (await c.delete(f"/api/v1/leases/{lease['id']}", headers=h)).json()
            j = await wait_job(c, h, r["jobs"][0])
            assert j["argv"] == ["vm", "discard", lease["ref"]]
        finally:
            await c.close()
    asyncio.run(go())


def test_a_network_is_removed_and_a_groups_own_goes_with_its_group(daemon, monkeypatch):
    from test_groups import network

    from wjtest.cli import groupcmds
    from wjtest.run import networks
    down = []
    monkeypatch.setattr(networks.Network, "down", lambda self: down.append(self.name))
    monkeypatch.setattr(groupcmds, "remove", lambda name, layout: down.append(f"group {name}"))
    monkeypatch.setattr("wjtest.util.engine", lambda *a, **k: None)
    network(daemon.layout, "lan").join({"term1": {"at": "local", "kind": "terminal", "container": "c1"}})
    network(daemon.layout, "web", own=True)

    async def go():
        c, h = await client_for(daemon)
        try:
            r = await c.delete("/api/v1/networks/lan", headers=h)
            assert r.status == 200 and await r.json() == {"disconnected": ["term1"]}
            assert (await c.delete("/api/v1/networks/web", headers=h)).status == 200
            assert (await c.delete("/api/v1/networks/gone", headers=h)).status == 409
        finally:
            await c.close()
    asyncio.run(go())
    assert down == ["lan", "group web"]


def test_a_vm_is_started_on_a_network_that_is_up(daemon, monkeypatch):
    from wjtest.run import networks, netvm
    fake_image(daemon.layout, "ubuntu-gnome")
    monkeypatch.setattr(netvm, "refusal", lambda g: "")
    networks.write_record(daemon.layout, {"id": "1", "name": "shop", "own": False, "internal": False, "root": "", "agent": "", "created": 1.0,
                                          "expires": time.time() + 99, "range": "10.5.0.0/20", "parts": [], "members": {},
                                          "faults": {"down": [], "split": [], "net": {}}})

    async def go():
        c, h = await client_for(daemon)
        try:
            assert await (await c.get("/api/v1/networks", headers=h)).json() == \
                [{"name": "shop", "hub": "", "own": False, "internal": False, "members": []}]
            for path, body in (("/leases", {"target": "qemu:ubuntu-gnome"}), ("/instances/ubuntu-gnome", {"on": "base", "name": "look"})):
                r = await c.post(f"/api/v1{path}", json={**body, "network": "shop", "as": "client"}, headers=h)
                j = await wait_job(c, h, (await r.json())["info"]["start_job"])
                assert j["argv"][-4:] == ["--network", "shop", "--as", "client"]
                r = await c.post(f"/api/v1{path}", json={**body, "network": "shpo"}, headers=h)
                assert r.status == 409 and "no network shpo is up" in await r.text()
            new = {"on": "base", "name": "first", "new_network": True}
            r = await c.post("/api/v1/instances/ubuntu-gnome", json={**new, "network": "shop"}, headers=h)
            assert r.status == 409 and "up already" in await r.text()
            r = await c.post("/api/v1/instances/ubuntu-gnome", json={**new, "network": "lan"}, headers=h)
            j = await wait_job(c, h, (await r.json())["info"]["start_job"])
            assert j["argv"][-3:] == ["--network", "lan", "--new-network"]
        finally:
            await c.close()
    asyncio.run(go())
    with pytest.raises(server.Refused, match="joins the networks of this computer"):
        daemon.check_network(daemon._guest("ubuntu-gnome"), "shop", "", True)


def test_a_lease_can_ask_for_more_memory_never_less(daemon):
    fake_image(daemon.layout, "ubuntu-gnome")

    async def go():
        c, h = await client_for(daemon)
        try:
            for want, got in ((8192, 8192), (512, None)):
                lease = await (await c.post("/api/v1/leases", json={"target": "qemu:ubuntu-gnome", "memory_mb": want},
                                            headers=h)).json()
                assert lease["info"].get("memory_mb") == got
                await wait_job(c, h, lease["info"]["start_job"])
                r = await (await c.delete(f"/api/v1/leases/{lease['id']}", headers=h)).json()
                await wait_job(c, h, r["jobs"][0])
            r = await c.post("/api/v1/leases", json={"target": "qemu:ubuntu-gnome", "memory_mb": "lots"}, headers=h)
            assert r.status == 409
        finally:
            await c.close()
    asyncio.run(go())


def test_a_runs_lease_ends_with_its_hold_unless_kept(daemon, monkeypatch):
    """A run killed while it held its VM (no release of its own) leaves no lease behind: wjtestd
    ends a lease asked for with ends_with_hold shortly after its hold does. One the run keeps
    (unbind, wjtest run --keep) stays."""
    from wjtest.daemon import holds
    monkeypatch.setattr(holds, "UNHELD_S", 0.2)
    fake_image(daemon.layout, "ubuntu-gnome")

    async def lease_and_hold(c, h):
        lease = await (await c.post("/api/v1/leases", json={"target": "qemu:ubuntu-gnome", "ends_with_hold": True},
                                    headers=h)).json()
        await wait_job(c, h, lease["info"]["start_job"])
        guest, inst = lease["ref"].split("/")
        fake_running(daemon.layout, guest, inst)
        ws = await c.ws_connect(f"/api/v1/instances/{guest}/{inst}/hold?label=run", headers=h)
        assert (await ws.receive_json())["held"]
        return lease, ws

    async def go():
        c, h = await client_for(daemon)
        try:
            lease, ws = await lease_and_hold(c, h)
            await ws.close()                           # killed: its hold ends, no DELETE follows
            await asyncio.sleep(0.6)
            x = await (await c.get(f"/api/v1/leases/{lease['id']}", headers=h)).json()
            assert x["state"] == "released" and "without releasing" in x["reason"]

            lease, ws = await lease_and_hold(c, h)
            r = await c.post(f"/api/v1/leases/{lease['id']}/unbind", headers=h)
            assert r.status == 200
            await ws.close()
            await asyncio.sleep(0.6)
            x = await (await c.get(f"/api/v1/leases/{lease['id']}", headers=h)).json()
            assert x["state"] == "active"
            await c.delete(f"/api/v1/leases/{lease['id']}?force=1", headers=h)
        finally:
            await c.close()
    asyncio.run(go())


def test_a_release_hands_back_its_own_jobs_only(daemon):
    """Releasing a lease grants the next one in line, which starts its VM: that start isn't the
    released lease's, or the run releasing it waits on (and prints) another run's VM."""
    fake_image(daemon.layout, "ubuntu-gnome")

    async def go():
        c, h = await client_for(daemon)
        try:
            a = await (await c.post("/api/v1/leases", json={"target": "qemu:ubuntu-gnome"}, headers=h)).json()
            await wait_job(c, h, a["info"]["start_job"])
            daemon.leases.capacity_mb = daemon.leases.used_mb()       # room for one: the next waits
            b = await (await c.post("/api/v1/leases", json={"target": "qemu:ubuntu-gnome"}, headers=h)).json()
            assert b["state"] == "queued"
            r = await (await c.delete(f"/api/v1/leases/{a['id']}", headers=h)).json()
            assert r["jobs"]
            for jid in r["jobs"]:
                assert a["ref"] in (await wait_job(c, h, jid))["refs"]
            b = await (await c.get(f"/api/v1/leases/{b['id']}", headers=h)).json()
            assert b["state"] == "active" and b["info"]["start_job"] not in r["jobs"]
        finally:
            await c.close()
    asyncio.run(go())


def test_jobs_record_their_origin(daemon):
    """The client a job came from (X-Wjtest-Origin), for the UI's grouping; a lease's start
    and stop jobs keep the origin of whoever asked for the lease."""
    fake_image(daemon.layout, "ubuntu-gnome")

    async def go():
        c, h = await client_for(daemon)
        try:
            j = await (await c.post("/api/v1/jobs", json={"argv": ["vm", "list"]}, headers=h)).json()
            assert j["origin"] == "ui"
            j = await (await c.post("/api/v1/jobs", json={"argv": ["vm", "list"]},
                                    headers={**h, "X-Wjtest-Origin": "ui:" + "x" * 200})).json()
            assert j["origin"] == ("ui:" + "x" * 200)[:80]
            cli = {"X-Wjtest-Origin": "cli:pts/3", "X-Wjtest-Project": "caption%C3%A9 (main)",
                   "X-Wjtest-Command": "wjtest check ubuntu-gnome"}
            lease = await (await c.post("/api/v1/leases", json={"target": "qemu:ubuntu-gnome"},
                                        headers={**h, **cli})).json()
            j = await wait_job(c, h, lease["info"]["start_job"])
            assert (j["origin"], j["project"], j["command"]) == ("cli:pts/3", "captioné (main)",
                                                                 "wjtest check ubuntu-gnome")
            # Released from elsewhere: the stop is still the lease's.
            r = await (await c.delete(f"/api/v1/leases/{lease['id']}", headers={**h, "X-Wjtest-Origin": "tray"})).json()
            j = await wait_job(c, h, r["jobs"][0])
            assert (j["origin"], j["project"]) == ("cli:pts/3", "captioné (main)")
        finally:
            await c.close()
    asyncio.run(go())
    # Outside any request (the scheduler): the daemon's own.
    async def own():
        return daemon.jobs.submit(["vm", "list"], cwd=str(daemon.layout.root), env={}, title="t", user="u")
    assert asyncio.run(own())["origin"] == "daemon"


def test_cli_origin_is_the_terminal(monkeypatch):
    from wjtest import client
    monkeypatch.setenv("WJTEST_SESSION", "build-7")
    assert client.cli_origin() == "cli:build-7"
    monkeypatch.delenv("WJTEST_SESSION")
    assert client.cli_origin().startswith("cli")


def test_cli_context_names_the_project_and_command(tmp_path, monkeypatch):
    from wjtest import client
    (tmp_path / "wjtest.toml").write_text('[project]\nname = "myapp"\n')
    (tmp_path / "sub").mkdir()
    monkeypatch.chdir(tmp_path / "sub")
    monkeypatch.setattr(sys, "argv", ["wjtest", "check", "fedora-kde"])
    ctx = client.cli_context()
    assert ctx["project"] == "myapp" and ctx["command"] == "wjtest check fedora-kde"
    c = client.Client(config.Layout(tmp_path / "home"))
    h = c.client_headers()
    assert h["X-Wjtest-Project"] == "myapp" and h["X-Wjtest-Command"] == "wjtest check fedora-kde"
    assert set(client.Client(config.Layout(tmp_path / "home"), origin="tray").client_headers()) == {"X-Wjtest-Origin"}


def test_machines_say_when_they_were_last_used(daemon):
    """The UI orders and folds the machines by last_active: a running instance is now; else
    the latest job, lease or instance disk write."""
    fake_image(daemon.layout, "ubuntu-gnome")
    by = lambda: {v["guest"]: v for v in daemon.targets()["vms"]}  # noqa: E731
    assert by()["ubuntu-gnome"]["last_active"] is None
    daemon.store.save_job({"id": "j-1", "argv": ["vm", "up"], "title": "t", "state": "done", "refs": ["ubuntu-gnome/x"],
                           "created": 1000.0, "started": 1001.0, "ended": 1005.0})
    assert by()["ubuntu-gnome"]["last_active"] == 1005.0
    fake_running(daemon.layout, "ubuntu-gnome")
    assert by()["ubuntu-gnome"]["last_active"] > time.time() - 60


def test_containers_say_when_they_were_last_used(daemon, monkeypatch):
    """Like machines: a container target's latest lease (a test run) or job orders and folds it."""
    from wjtest import util
    monkeypatch.setattr(util, "engine", lambda any_mode=False: None)
    by = lambda: {t["target"]: t for t in daemon.containers()["targets"]}  # noqa: E731
    assert by()["debian-13-xfce"]["last_active"] is None
    lease, _ = daemon.leases.request("container:debian-13-xfce", "u", mem_mb=100, idle_s=None, max_s=None)
    daemon.leases.release(lease, "done")
    lease.released = 2000.0
    lease.last_active = 1500.0
    daemon.store.save_lease(lease)
    assert by()["debian-13-xfce"]["last_active"] == 2000.0
    daemon.store.save_job({"id": "j-2", "argv": ["container", "build", "debian-13-xfce"], "title": "t", "state": "done",
                           "refs": ["debian-13-xfce"], "created": 3000.0, "started": 3001.0, "ended": 3100.0})
    assert by()["debian-13-xfce"]["last_active"] == 3100.0


def test_dockers_images_are_listed_while_it_is_turned_off(daemon, monkeypatch):
    """Turned off, Docker's page still shows its images (nothing starts on them: engine_gate)."""
    from wjtest import config, util
    config.set_setting("engines", "docker", "off")
    asked = []
    monkeypatch.setattr(util, "engine", lambda any_mode=False: asked.append(any_mode))
    daemon.containers()
    assert asked == [True]


def test_a_failed_image_listing_keeps_the_last_good_one(daemon, monkeypatch):
    """While a build keeps the engine busy, one `docker images` that fails doesn't show a building
    target as not built yet (the Docker page's "being built" flickering)."""
    import json
    import subprocess
    from wjtest import util
    from wjtest.providers import container
    monkeypatch.setattr(util, "engine", lambda any_mode=False: "docker")
    for f in ("project_images", "dangling_images", "leftover_images"):
        monkeypatch.setattr(container, f, lambda *a, **k: [])
    monkeypatch.setattr(container, "layer_tree", lambda *a, **k: None)
    monkeypatch.setattr(container, "outdated", lambda *a, **k: {})
    from wjtest.containers import envs
    monkeypatch.setattr(envs, "listing", lambda e: {})
    monkeypatch.setattr(envs, "env_rows", lambda tools, e: {})
    ok = {"v": True}
    line = json.dumps({"Repository": "wjtest-debian-13-xfce", "Tag": "latest", "ID": "859a8be50a11", "Size": "1GB"})

    def run(argv, **k):
        if argv[1] == "images" and len(argv) == 4:
            return subprocess.CompletedProcess(argv, 0 if ok["v"] else 1, line if ok["v"] else "", "" if ok["v"] else "busy")
        return subprocess.CompletedProcess(argv, 0, "", "")
    monkeypatch.setattr(subprocess, "run", run)
    image = lambda: {t["target"]: t for t in daemon.containers()["targets"]}["debian-13-xfce"]["image"]  # noqa: E731
    assert image()["id"] == "859a8be50a11"
    ok["v"] = False
    assert image()["id"] == "859a8be50a11"


def test_failed_start_ends_the_lease(daemon):
    fake_image(daemon.layout, "fedora-kde")

    async def go():
        c, h = await client_for(daemon)
        try:
            job = await (await c.post("/api/v1/jobs", json={"argv": ["vm", "up", "fedora-kde", "--layer", "fail"]},
                                      headers=h)).json()
            await wait_job(c, h, job["id"])
            await asyncio.sleep(0.05)
            assert await (await c.get("/api/v1/leases", headers=h)).json() == []
            hist = await (await c.get("/api/v1/leases?all=1", headers=h)).json()
            assert hist[-1]["reason"].startswith("start failed")
        finally:
            await c.close()
    asyncio.run(go())


def test_holds_are_exclusive_and_block_stop_unless_forced(daemon):
    fake_running(daemon.layout, "fedora-kde")

    async def go():
        c, h = await client_for(daemon)
        try:
            a = await c.ws_connect("/api/v1/instances/fedora-kde/default/hold?label=myapp+check", headers=h)
            assert (await a.receive_json())["held"]
            info = await (await c.get("/api/v1/instances/fedora-kde/default", headers=h)).json()
            assert info["hold"]["label"] == "myapp check"
            b = await c.ws_connect("/api/v1/instances/fedora-kde/default/hold?label=other", headers=h)
            assert "busy: myapp check" in (await b.receive_json())["waiting"]
            r = await c.post("/api/v1/instances/fedora-kde/default/stop", headers=h)
            assert r.status == 409 and "held by" in await r.text()
            r = await c.post("/api/v1/instances/fedora-kde/default/kill?force=1", headers=h)
            assert r.status == 200 and (await r.json())["locks"] == []      # forced: doesn't wait
            await a.close()
            assert (await b.receive_json())["held"]                          # next in line
            await b.close()
            await asyncio.sleep(0.05)
            assert await (await c.get("/api/v1/holds", headers=h)).json() == []
        finally:
            await c.close()
    asyncio.run(go())


def test_container_hold_is_a_lease_for_the_connection(daemon):
    async def go():
        c, h = await client_for(daemon)
        try:
            ws = await c.ws_connect("/api/v1/containers/debian-13-xfce/hold?label=myapp+test", headers=h)
            assert (await ws.receive_json())["held"]
            leases = await (await c.get("/api/v1/leases", headers=h)).json()
            assert [x["target"] for x in leases] == ["container:debian-13-xfce"]
            await ws.close()
            await asyncio.sleep(0.05)
            assert await (await c.get("/api/v1/leases", headers=h)).json() == []
        finally:
            await c.close()
    asyncio.run(go())


def test_ssh_relay(daemon):
    async def go():
        async def echo(reader, writer):
            data = await reader.read(100)
            writer.write(b"SSH-2.0-fake " + data)
            await writer.drain()
            writer.close()
        srv = await asyncio.start_server(echo, "127.0.0.1", 0)
        port = srv.sockets[0].getsockname()[1]
        fake_running(daemon.layout, "windows11", port=port)
        c, h = await client_for(daemon)
        try:
            ws = await c.ws_connect("/api/v1/instances/windows11/default/ssh", headers=h)
            await ws.send_bytes(b"hello")
            msg = await ws.receive(timeout=5)
            assert msg.data == b"SSH-2.0-fake hello"
            await ws.close()
        finally:
            await c.close()
            srv.close()
    asyncio.run(go())


@pytest.mark.parametrize("transport", ["unix", "tcp"])
def test_cli_holds_over_the_local_transport(daemon, capsys, monkeypatch, transport):
    """The CLI's requests, job output and holds over the Unix socket, and over 127.0.0.1 with
    ui.json's token (WJTEST_TRANSPORT=tcp, as on Windows)."""
    monkeypatch.setenv("WJTEST_TRANSPORT", transport)
    fake_running(daemon.layout, "fedora-gnome")
    loop = asyncio.new_event_loop()
    ready = threading.Event()

    def serve():
        asyncio.set_event_loop(loop)
        runner = web.AppRunner(server.make_app(daemon))
        loop.run_until_complete(runner.setup())
        if transport == "unix":
            loop.run_until_complete(web.UnixSite(runner, util.short_sock(server.socket_path(daemon.layout))).start())
        else:
            site = web.TCPSite(runner, "127.0.0.1", 0)
            loop.run_until_complete(site.start())
            daemon.ui_port = site._server.sockets[0].getsockname()[1]
            server.ui_info_path(daemon.layout).write_text(json.dumps({"port": daemon.ui_port, "token": daemon.token}))
        ready.set()
        loop.run_forever()
        loop.run_until_complete(runner.cleanup())
    t = threading.Thread(target=serve, daemon=True)
    t.start()
    ready.wait(5)
    try:
        cl = Client(daemon.layout)
        with cl.hold(["/instances/fedora-gnome/default/hold"], "myapp check"):
            holds = cl.request("GET", "/holds")
            assert [(x["ref"], x["label"]) for x in holds] == [("fedora-gnome", "myapp check")]
        time.sleep(0.2)
        assert cl.request("GET", "/holds") == []
        assert cl.run_job(["vm", "list"]) == 0
        assert "ran vm list" in capsys.readouterr().out
    finally:
        loop.call_soon_threadsafe(loop.stop)
        t.join(5)


def test_the_ui_session_survives_a_restart(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    layout = config.Layout(tmp_path / "home")
    a = server.Daemon(layout, capacity_mb=1000, command=fake_command, ui_port=0)
    b = server.Daemon(layout, capacity_mb=1000, command=fake_command, ui_port=0)
    assert a.token == b.token and len(a.token) >= 32
    assert oct((layout.state / "ui-token").stat().st_mode & 0o777) == "0o600"


def test_a_vm_stopped_by_someone_keeps_who_and_when(daemon):
    """vm down (the UI's Stop) ends its lease with who ran it, kept with the VM (last_stop)."""
    fake_image(daemon.layout, "ubuntu-gnome")

    async def go():
        c, h = await client_for(daemon)
        try:
            lease = await (await c.post("/api/v1/leases", json={"target": "qemu:ubuntu-gnome"}, headers=h)).json()
            await wait_job(c, h, lease["info"]["start_job"])
            fake_running(daemon.layout, "ubuntu-gnome", lease["instance"])
            r = await c.post(f"/api/v1/instances/ubuntu-gnome/{lease['instance']}/stop", headers=h)
            assert r.status == 200
            x = daemon.leases.all[lease["id"]]
            assert x.state == "released" and x.reason == f"wjtest vm down by {x.user}"
            meta = json.loads((daemon.layout.instances / "ubuntu-gnome" / lease["instance"] / "instance.json").read_text())
            assert meta["last_stop"]["reason"] == x.reason
        finally:
            await c.close()
    asyncio.run(go())


def test_a_vm_that_stops_by_itself_ends_its_lease(daemon):
    """The scheduler's watch: a leased VM whose QEMU is gone (the guest shut down, QEMU
    crashed) ends its lease, and a temporary one is discarded; the UI hears of it."""
    fake_image(daemon.layout, "ubuntu-gnome")

    async def go():
        c, h = await client_for(daemon)
        try:
            lease = await (await c.post("/api/v1/leases", json={"target": "qemu:ubuntu-gnome"}, headers=h)).json()
            await wait_job(c, h, lease["info"]["start_job"])
            fake_running(daemon.layout, "ubuntu-gnome", lease["instance"])
            daemon.watch_instances(daemon.running_refs())             # running: nothing happens
            assert daemon.leases.all[lease["id"]].state == "active"
            (daemon.layout.instances / "ubuntu-gnome" / lease["instance"] / "pid").unlink()
            daemon.watch_instances(daemon.running_refs())             # gone
            x = daemon.leases.all[lease["id"]]
            assert x.state == "released" and x.reason == "the VM stopped by itself"
            # Kept with the VM, for whoever finds it stopped later (and from another computer).
            meta = json.loads((daemon.layout.instances / "ubuntu-gnome" / lease["instance"] / "instance.json").read_text())
            assert meta["last_stop"]["reason"] == "the VM stopped by itself" and meta["last_stop"]["at"] > 0
            info = await (await c.get(f"/api/v1/instances/ubuntu-gnome/{lease['instance']}", headers=h)).json()
            assert info["last_stop"] == meta["last_stop"]
            jobs = [j for j in daemon.store.jobs(10) if j["argv"][:2] == ["vm", "discard"]]
            assert jobs and jobs[0]["argv"][2] == lease["ref"]
            kinds = [e["kind"] + ":" + e.get("event", "") for e in daemon.store.events_since(0)]
            assert "instance:stopped" in kinds
        finally:
            await c.close()
    asyncio.run(go())


def test_bad_numbers_are_refused_not_errors(daemon):
    from wjtest.daemon.server import header_name
    assert header_name('a"b\r\nc.txt') == "a_b__c.txt" and header_name("") == "file"

    async def go():
        c, h = await client_for(daemon)
        try:
            r = await c.get("/api/v1/jobs?limit=lots", headers=h)
            assert r.status == 409 and "limit" in await r.text()
            r = await c.get("/api/v1/events/poll?since=x", headers=h)
            assert r.status == 409
        finally:
            await c.close()
    asyncio.run(go())


def test_jobs_a_stopped_daemon_left_running_are_closed(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    layout = config.Layout(tmp_path / "home")
    d = server.Daemon(layout, capacity_mb=1000, command=fake_command, ui_port=0)
    d.store.save_job({"id": "j-0000aaaa", "argv": ["vm", "create", "x"], "state": "running", "title": "vm create x",
                      "user": "me", "refs": [], "locks": [], "rc": None, "created": 1.0, "started": 1.0,
                      "ended": None, "note": ""})
    d2 = server.Daemon(layout, capacity_mb=1000, command=fake_command, ui_port=0)   # killed, started again
    j = d2.store.job("j-0000aaaa")
    assert j["state"] == "cancelled" and "stopped" in j["note"] and j["ended"]
    assert d2.building() == []                       # the cancelled job blocks no download deletes


def _image(ref):
    import subprocess as sp
    from wjtest import util
    e = util.engine()
    return bool(e) and sp.run([e, "image", "inspect", ref], capture_output=True).returncode == 0


def test_container_browsing_refuses_what_isnt_wjtests(daemon):
    async def go():
        c, h = await client_for(daemon)
        try:
            for q in ("/api/v1/containers/nope/ls?path=/", "/api/v1/containers/debian-13-xfce/ls?image=../x",
                      "/api/v1/containers/debian-13-xfce/ls?container=postgres", "/api/v1/containers/debian-13-xfce/ls?container=wjtest-browse-1"):
                assert (await c.get(q, headers=h)).status == 404, q
            r = await c.get("/api/v1/containers/debian-13-xfce/added", headers=h)       # the desktop image adds nothing
            assert r.status == 409
            # Runs' containers (wjtest-run-*): the target's when made from its image, "run"'s
            # when from wjtest-run:*; never another target's, nor a container that isn't there.
            fake = [{"name": "wjtest-run-1-xfce", "image": "wjtest-debian-13-xfce:run-x-0123456789ab", "up": False},
                    {"name": "wjtest-run-2-debian-13", "image": "wjtest-run:run-x-0123456789ab", "up": False}]
            daemon.containers = lambda: {"running": fake}
            seen = []

            class Fake:
                def ls(self, path):
                    return []
            daemon.cfs.container = lambda name: seen.append(name) or Fake()
            for q, ok in (("debian-13-xfce/ls?container=wjtest-run-1-xfce", True), ("run/ls?container=wjtest-run-2-debian-13", True),
                          ("debian-13-i3/ls?container=wjtest-run-1-xfce", False), ("run/ls?container=wjtest-run-1-xfce", False),
                          ("debian-13-xfce/ls?container=wjtest-run-2-debian-13", False), ("run/ls?container=wjtest-run-9", False),
                          ("run/ls?path=/", False)):
                assert (await c.get(f"/api/v1/containers/{q}", headers=h)).status == (200 if ok else 404), q
            assert seen == ["wjtest-run-1-xfce", "wjtest-run-2-debian-13"]
        finally:
            await c.close()
    asyncio.run(go())


@pytest.mark.skipif(not _image("wjtest-debian-13-xfce"), reason="needs the wjtest-debian-13-xfce container image")
@pytest.mark.skipif(not _image("wjtest-debian-13-xfce"), reason="needs the wjtest-debian-13-xfce container image")
def test_browsing_a_container_image_and_what_a_project_image_adds(daemon):
    """A project image of its own (whatever project images this computer has): built here, with
    no network, on today's debian-13-xfce image, labelled with it as a project image is; a
    package recorded as installed and three files, which is what it adds. Removed after."""
    import secrets
    import subprocess as sp
    base = sp.run(["docker", "image", "inspect", "--format", "{{.Id}}", "wjtest-debian-13-xfce:latest"],
                  capture_output=True, text=True, check=True).stdout.strip()
    proj = f"wjtest-selftest-{secrets.token_hex(6)}"                          # a project image's tag: <project>-<12 hex>
    ref = f"wjtest-debian-13-xfce:{proj}"
    stanza = ("\\nPackage: wjtest-selftest\\nStatus: install ok installed\\nPriority: optional\\nSection: misc\\n"
              "Maintainer: wjtest\\nArchitecture: all\\nVersion: 1.0\\nDescription: what the test adds\\n")
    dockerfile = ("FROM wjtest-debian-13-xfce:latest\nUSER root\n"            # BuildKit takes no image id in FROM
                  f"RUN printf '{stanza}' >> /var/lib/dpkg/status && mkdir -p /opt/wjtest-selftest && "
                  "for i in 1 2 3; do head -c 1048576 /dev/urandom > /opt/wjtest-selftest/f$i; done\n"
                  f"LABEL wjtest.base={base} wjtest.project=selftest\n")
    sp.run(["docker", "build", "-q", "-t", ref, "-"], input=dockerfile, capture_output=True, text=True, check=True)

    async def go():
        c, h = await client_for(daemon)
        try:
            r = await (await c.get("/api/v1/containers/debian-13-xfce/ls?path=/etc", headers=h)).json()
            assert r["path"] == "/etc" and any(e["name"] == "apt" and e["kind"] == "d" for e in r["entries"])
            r = await c.get("/api/v1/containers/debian-13-xfce/cat?path=/etc/debian_version&download=1", headers=h)
            assert r.status == 200 and r.headers["Content-Disposition"].endswith('"debian_version"')
            r = await (await c.get(f"/api/v1/containers/debian-13-xfce/added?image={proj}", headers=h)).json()
            assert ["wjtest-selftest", "1.0"] in r["packages"]["added"] and r["base_note"] == ""
            assert r["counts"]["added"] >= 3 and r["added_bytes"] >= 3 * 2 ** 20
            assert {f["path"] for f in r["files"] if f["op"] == "added"} >= {f"/opt/wjtest-selftest/f{i}" for i in (1, 2, 3)}
        finally:
            await c.close()
            daemon.cfs.close_all()
    try:
        asyncio.run(go())
    finally:
        sp.run(["docker", "rmi", "-f", ref], capture_output=True)


@pytest.mark.skipif(not _image("wjtest-debian-13-xfce"), reason="needs the wjtest-debian-13-xfce container image")
def test_stopping_a_test_runs_container(daemon):
    """Only a test run's container (wjtest-<target>-<run>, running) is stopped."""
    import subprocess as sp
    name = "wjtest-debian-13-xfce-20990101-000001"
    sp.run(["docker", "run", "-d", "--rm", "--name", name, "--entrypoint", "sleep", "wjtest-debian-13-xfce", "300"],
           capture_output=True, check=True)

    async def go():
        c, h = await client_for(daemon)
        try:
            assert (await c.post("/api/v1/containers/debian-13-xfce/stop", headers=h)).status == 409           # no container
            assert (await c.post("/api/v1/containers/debian-13-xfce/stop?container=postgres", headers=h)).status == 404
            assert (await c.post(f"/api/v1/containers/ubuntu-24.04-cinnamon/stop?container={name}", headers=h)).status == 404
            r = await (await c.get("/api/v1/containers", headers=h)).json()
            assert any(x["name"] == name and x["since"] for x in r["running"])
            assert (await c.post(f"/api/v1/containers/debian-13-xfce/stop?container={name}", headers=h)).status == 200
        finally:
            await c.close()
    try:
        asyncio.run(go())
        assert not sp.run(["docker", "ps", "-q", "--filter", f"name=^{name}$"], capture_output=True, text=True).stdout.strip()
    finally:
        sp.run(["docker", "rm", "-f", name], capture_output=True)


@pytest.mark.skipif(not _image("wjtest-debian-13-xfce"), reason="needs the wjtest-debian-13-xfce container image")
def test_other_containers_are_listed_logged_browsed_and_started_and_stopped(daemon):
    import subprocess as sp
    name = "wjt-other-test-1"
    sp.run(["docker", "rm", "-f", name], capture_output=True)
    sp.run(["docker", "run", "-d", "--name", name, "--entrypoint", "sh", "wjtest-debian-13-xfce", "-c",
            "echo hello from it; echo oops >&2; exec sleep 300"], capture_output=True, check=True)

    async def go():
        c, h = await client_for(daemon)
        try:
            r = await (await c.get("/api/v1/containers", headers=h)).json()
            me = next(x for x in r["others"] if x["name"] == name)
            assert me["state"] == "running" and me["python"] is True and me["image"] == "wjtest-debian-13-xfce"
            assert not any(x["name"].startswith("wjtest-") for x in r["others"])
            await asyncio.sleep(0.5)
            text = await (await c.get(f"/api/v1/containers/other/{name}/logs?tail=50", headers=h)).text()
            assert "hello from it" in text and "oops" in text                  # stdout and stderr
            r = await (await c.get(f"/api/v1/containers/other/ls?container={name}&path=/etc", headers=h)).json()
            assert any(e["name"] == "os-release" for e in r["entries"])
            for bad in ("wjtest-debian-13-xfce-1", "nope"):
                assert (await c.get(f"/api/v1/containers/other/{bad}/logs", headers=h)).status == 404
            assert (await c.post(f"/api/v1/containers/other/{name}/stop", headers=h)).status == 200
            r = await (await c.get("/api/v1/containers", headers=h)).json()
            me = next(x for x in r["others"] if x["name"] == name)
            assert me["state"] == "exited" and me["python"] is None
            assert (await c.get(f"/api/v1/containers/other/ls?container={name}&path=/", headers=h)).status == 409
            assert (await c.post(f"/api/v1/containers/other/{name}/start", headers=h)).status == 200
            assert (await c.post(f"/api/v1/containers/other/{name}/remove", headers=h)).status in (404, 405)   # never
        finally:
            await c.close()
    try:
        asyncio.run(go())
    finally:
        sp.run(["docker", "rm", "-f", name], capture_output=True)


def test_a_container_being_built_says_so(daemon, monkeypatch):
    monkeypatch.setattr(server.util, "engine", lambda any_mode=False: None)            # no engine needed for this
    daemon.store.save_job({"id": "j-0000bbbb", "argv": ["container", "build", "debian-13-i3"], "state": "running",
                           "title": "b", "user": "me", "refs": [], "locks": [], "rc": None, "created": 1.0,
                           "started": 1.0, "ended": None, "note": ""})
    t = {x["target"]: x for x in daemon.containers()["targets"]}
    assert t["debian-13-i3"]["building"] == "j-0000bbbb" and t["debian-13-xfce"]["building"] is None
    assert t["debian-13-xfce"]["desc"].startswith("Debian 13")


def test_a_machine_from_an_iso(daemon):
    from wjtest.catalog import blueprints, machines
    dl = daemon.layout.downloads
    dl.mkdir(parents=True, exist_ok=True)
    (dl / "odd-os-1.0.iso").write_bytes(b"\0" * 0x8001 + b"CD001")

    async def go():
        c, h = await client_for(daemon)
        try:
            body = {"name": "odd-os", "iso": "odd-os-1.0.iso", "disk": "20G", "memory": "3G", "cpus": "2",
                    "hardware": "compatible", "firmware": "auto"}
            r = await c.post("/api/v1/machines/from-iso", json=body, headers=h)
            assert r.status == 200, await r.text()
            out = await r.json()
            j = await wait_job(c, h, out["job"]["id"])
            assert j["state"] == "done" and "vm create odd-os" in " ".join(j["argv"])
            bp = blueprints.load("odd-os").manifest
            assert bp["source"] == {"kind": "iso", "file": str(dl / "odd-os-1.0.iso")}
            assert bp["access"]["kind"] == "none" and bp["system"]["hardware"] == "compatible"
            assert "firmware" not in bp["system"]           # auto: read from the ISO when built
            from wjtest.catalog import guests
            g = guests.load("odd-os", daemon.layout)
            assert (g["GUEST_HARDWARE"], g["GUEST_DISK"], g["GUEST_MEMORY"], g["GUEST_CPUS"]) == \
                ("compatible", "20G", "3G", "2") and g["GUEST_INSTALL"] == "plain"
            # Taken now: refused, and nothing half made by a refusal.
            r = await c.post("/api/v1/machines/from-iso", json=body, headers=h)
            assert r.status == 409 and "already" in await r.text()
            for bad in ({"hardware": "fast"}, {"firmware": "coreboot"}, {"memory": "lots"}, {"cpus": "0"}, {"iso": "../x.iso"}, {"iso": "missing.iso"},
                        {"name": "Bad Name"}):
                r = await c.post("/api/v1/machines/from-iso", json={**body, "name": "other", **bad}, headers=h)
                assert r.status == 409, bad
            assert not blueprints.find("other") and "other" not in machines.names()
            # More machines from the same ISO: its blueprint is used again (the machine's own
            # hardware); a blueprint of that name from another ISO is refused.
            r = await c.post("/api/v1/machines/from-iso", json={**body, "name": "odd-os-2", "blueprint": "odd-os",
                                                                  "hardware": "modern", "build": False}, headers=h)
            out = await r.json()
            assert r.status == 200 and out["reused"] and out["job"] is None
            assert guests.load("odd-os-2", daemon.layout)["GUEST_HARDWARE"] == "modern"
            (dl / "other.iso").write_bytes(b"\0" * 0x8001 + b"CD001")
            r = await c.post("/api/v1/machines/from-iso", json={**body, "name": "odd-os-3", "blueprint": "odd-os",
                                                                  "iso": "other.iso"}, headers=h)
            assert r.status == 409 and "from something else" in await r.text()
            assert "odd-os-3" not in machines.names()
        finally:
            await c.close()
    asyncio.run(go())


def test_a_kill_does_not_wait_for_a_stop_under_way(daemon):
    fake_image(daemon.layout, "ubuntu-gnome")
    fake_running(daemon.layout, "ubuntu-gnome")

    async def go():
        c, h = await client_for(daemon)
        try:
            r = await c.post("/api/v1/jobs", json={"argv": ["vm", "down", "ubuntu-gnome"]}, headers=h)
            stop = await r.json()
            r = await c.post("/api/v1/jobs", json={"argv": ["vm", "kill", "ubuntu-gnome"]}, headers=h)
            kill = await r.json()
            assert stop["locks"] and kill["locks"] == []
        finally:
            await c.close()
    asyncio.run(go())


def test_a_layer_built_under_a_hold_shows_with_its_progress(daemon):
    """A CLI's project layer build (wjtest prepare, wjtest test) holds the layer: the machine's
    data lists it, with the progress the CLI sends (the boot's wait for SSH, each step), and
    names it among what the machine is busy with; gone when the hold ends."""
    async def go():
        c, h = await client_for(daemon)
        key = "myapp-0123456789ab"
        vm = lambda t: next(v for v in t["vms"] if v["guest"] == "ubuntu-gnome")  # noqa: E731
        ws = await c.ws_connect(f"/api/v1/layers/ubuntu-gnome/{key}/hold?label=myapp+prepare", headers=h)
        assert (await ws.receive_json())["held"]
        await ws.send_json({"progress": 6, "status": "project layer: booting: waiting for SSH (40 s)"})
        for _ in range(50):
            g = vm(await (await c.get("/api/v1/targets", headers=h)).json())
            if g["layer_builds"] and g["layer_builds"][0]["progress"]:
                break
            await asyncio.sleep(0.05)
        [lb] = g["layer_builds"]
        assert lb["key"] == key and lb["label"] == "myapp prepare" and lb["progress"]["progress"] == 6
        assert "waiting for SSH" in lb["progress"]["status"] and f"building {key}" in g["busy"]
        await ws.close()
        for _ in range(50):
            g = vm(await (await c.get("/api/v1/targets", headers=h)).json())
            if not g["layer_builds"]:
                break
            await asyncio.sleep(0.05)
        assert g["layer_builds"] == [] and not any(key in b for b in g["busy"])
        await c.close()
    asyncio.run(go())


def test_a_macos_image_build_takes_one_of_the_macs_slots(daemon):
    """vm create|update|setup of a macOS machine runs a macOS VM: it waits for one of the Mac's
    two slots, like a lease, and gives it back when it ends."""
    from wjtest.catalog import machines
    machines.add("macos-15", name="mac15", arch="aarch64")

    async def go():
        c, h = await client_for(daemon)
        try:
            held = [daemon.leases.request(f"build:mac15/p{i}", "me", mem_mb=0, idle_s=None, max_s=None,
                                          count_limit=False)[0] for i in (1, 2)]
            assert all(x.slot == "macos" and x.state == "active" for x in held)
            job = daemon.submit_command(["vm", "create", "mac15"], None, {})
            await asyncio.sleep(0.3)
            j = await (await c.get(f"/api/v1/jobs/{job['id']}", headers=h)).json()
            assert j["state"] == "queued" and "lease" in j["note"]
            build = next(x for x in daemon.leases.current() if x.target == "build:mac15/image")
            assert build.state == "queued" and build.slot == "macos"
            daemon._lease_events(daemon.leases.release(held[0], "done"))
            j = await wait_job(c, h, job["id"])
            assert j["state"] == "done"
            assert not [x for x in daemon.leases.current() if x.target == "build:mac15/image"]   # given back
            # A Linux machine's build takes no slot.
            job = daemon.submit_command(["vm", "create", "debian-xfce"], None, {})
            assert not [x for x in daemon.leases.current() if x.target.startswith("build:debian-xfce")]
            await wait_job(c, h, job["id"])
        finally:
            await c.close()
    asyncio.run(go())


def test_restart_refuses_when_busy_unless_forced_and_restarts_the_apps(daemon, monkeypatch):
    from wjtest.desktop import widgetctl
    restarted = []
    monkeypatch.setattr(widgetctl, "restart_running", lambda layout: restarted.append(layout) or ["widget restarted"])

    async def go():
        c, h = await client_for(daemon)
        try:
            daemon.leases.request("qemu:fedora-kde", "alice", instance="l-1", mem_mb=1000)
            r = await c.post("/api/v1/daemon/restart", headers=h)
            assert r.status == 409 and "busy" in await r.text() and "fedora-kde/l-1 (alice)" in await r.text()
            assert not daemon.stopping.is_set()
            r = await (await c.post("/api/v1/daemon/restart?force=1", headers=h)).json()
            assert r["restarting"] and r["started"] == daemon.started
            await asyncio.wait_for(daemon.stopping.wait(), 5)
            assert daemon.restart_requested and restarted == [daemon.layout]
        finally:
            await c.close()
    asyncio.run(go())


def test_jobs_and_runs_page_back_with_before(daemon):
    """The Activity page's older history: ?before=<time> lists what came before it."""
    for i in range(3):
        daemon.store.save_run({"id": f"r-{i}", "created": 1000.0 + i, "name": f"run {i}"})

    async def go():
        c, h = await client_for(daemon)
        try:
            for _ in range(3):
                await c.post("/api/v1/jobs", json={"argv": ["vm", "list"]}, headers=h)
            newest = await (await c.get("/api/v1/jobs?limit=2", headers=h)).json()
            older = await (await c.get(f"/api/v1/jobs?limit=2&before={newest[-1]['created']}", headers=h)).json()
            assert len(newest) == 2 and len(older) == 1
            assert {j["id"] for j in newest}.isdisjoint(j["id"] for j in older)
            runs = await (await c.get("/api/v1/runs?limit=5&before=1002", headers=h)).json()
            assert [r["id"] for r in runs] == ["r-1", "r-0"]
            assert (await c.get("/api/v1/jobs?before=soon", headers=h)).status == 409
        finally:
            await c.close()
    asyncio.run(go())


def test_counts_say_what_each_page_lists(daemon, monkeypatch):
    import types

    from wjtest import util
    monkeypatch.setattr(util, "engine", lambda any_mode=False: "docker")
    out = {"ps": "wjtest-debian-13-xfce-a\n", "images": "wjtest-debian-13-xfce:latest\nwjtest-debian-13-i3:base\nnginx:latest\n"}
    monkeypatch.setattr(server.subprocess, "run", lambda cmd, **k: types.SimpleNamespace(stdout=out[cmd[1]], returncode=0))
    c = daemon.counts(False)
    assert c["containers"] == 1 and c["items"]["docker"] == 1          # built; not only a base, not another's
    from wjtest.catalog import guests
    assert sum(c["items"][k] for k in ("qemu", "applevirt", "physical")) == len(guests.names())


def test_a_hold_reads_while_it_waits():
    """Not reading, a hold never answers wjtestd's pings, and is dropped within 30 s."""
    import contextlib
    import threading
    import types

    from aiohttp import web

    from wjtest.client import Client
    ended, port, up, quit_ = [], [], threading.Event(), threading.Event()

    def serve():
        async def hold(request):
            ws = web.WebSocketResponse(heartbeat=0.4)
            await ws.prepare(request)
            await ws.send_json({"held": True})
            t = time.time()
            async for _ in ws:
                pass
            ended.append(time.time() - t)
            return ws

        async def main():
            app = web.Application()
            app.router.add_get("/api/v1/x/hold", hold)
            r = web.AppRunner(app)
            await r.setup()
            site = web.TCPSite(r, "127.0.0.1", 0)
            await site.start()
            port.append(site._server.sockets[0].getsockname()[1])
            up.set()
            while not quit_.is_set():
                await asyncio.sleep(0.05)
            await r.cleanup()
        asyncio.run(main())
    th = threading.Thread(target=serve, daemon=True)
    th.start()
    assert up.wait(5)
    import aiohttp
    fake = types.SimpleNamespace(aio=lambda: (aiohttp.TCPConnector(), f"http://127.0.0.1:{port[0]}", {}),
                                 client_headers=lambda: {})
    with contextlib.ExitStack() as st:
        st.callback(quit_.set)
        with Client.hold(fake, ["/x/hold"], "a test"):
            time.sleep(2.5)
            assert not ended                     # still held, pings later
    th.join(5)


def test_a_terminals_command_is_shown_while_it_runs(monkeypatch, tmp_path):
    from wjtest.desktop import activity
    assert activity.label(["image", "push", "secret-name"]) == "image push"
    assert activity.label(["node", "add", "x"]) == "" and activity.label(["vm", "tools"]) == "" and activity.label([]) == ""
    assert activity.label(["task", "build"]) == "task"
    told = []
    monkeypatch.setattr(activity, "_tell", lambda text, layout, done: told.append(text))
    monkeypatch.delenv("WJTEST_JOB", raising=False)
    with activity.shown(["image", "push", "x"], None):
        pass
    with activity.shown(["leases"], None):
        pass
    monkeypatch.setenv("WJTEST_JOB", "j-1")
    with activity.shown(["image", "push", "x"], None):
        pass
    assert told == ["image push"]


def test_status_lists_a_terminals_command(daemon):
    async def go():
        c, h = await client_for(daemon)
        try:
            ws = await c.ws_connect("/api/v1/activity/hold?label=image+push", headers=h)
            st = await (await c.get("/api/v1/status", headers=h)).json()
            assert [a["label"] for a in st["activity"]] == ["image push"]
            await ws.close()
            await asyncio.sleep(0.1)
            assert not daemon.activity
        finally:
            await c.close()
    asyncio.run(go())


def test_an_environments_build_is_named_once():
    busy = server.Daemon._layer_busy
    k = "tools-00000000-000000000009"
    row = {"env": "cpp", "want": k, "building": "j-1"}
    assert busy(k, [row]) == ""                                      # its job's title says it
    assert busy(k, [{**row, "building": ""}]) == "building cpp"      # from a terminal
    assert busy(k, []) == "building an unnamed environment"
    assert busy("myapp-0123456789ab", [row]) == "building myapp-0123456789ab"


def test_a_job_is_followed_from_any_thread():
    """A run builds its environment in a thread; only the main one may handle Ctrl+C."""
    import io
    import types
    from concurrent.futures import ThreadPoolExecutor
    job = {"id": "j-1", "state": "done", "rc": 0, "title": "x"}
    fake = types.SimpleNamespace(request=lambda *a: job, stream=lambda *a: [])
    real, sys.stdout = sys.stdout, io.TextIOWrapper(io.BytesIO())
    try:
        with ThreadPoolExecutor(1) as ex:
            assert ex.submit(Client.follow, fake, job).result() == 0
        assert Client.follow(fake, job) == 0
    finally:
        sys.stdout = real


def test_a_lease_given_up_while_it_starts_stops_its_vm(daemon):
    """Its VM runs by the time the stop gets its turn: stopped before it's discarded."""
    fake_image(daemon.layout, "ubuntu-gnome")

    async def go():
        c, h = await client_for(daemon)
        try:
            lease = await (await c.post("/api/v1/leases", json={"target": "qemu:ubuntu-gnome"}, headers=h)).json()
            r = await (await c.delete(f"/api/v1/leases/{lease['id']}", headers=h)).json()
            j = await wait_job(c, h, r["jobs"][0])
            assert j["argv"] == ["vm", "down", lease["ref"]]
            for _ in range(100):
                done = [x["argv"] for x in daemon.store.jobs(20) if x["state"] == "done"]
                if ["vm", "discard", lease["ref"]] in done:
                    break
                await asyncio.sleep(0.05)
            assert ["vm", "discard", lease["ref"]] in done
        finally:
            await c.close()
    asyncio.run(go())


def test_cancel_asks_the_cli_building_a_layer_to_stop(daemon):
    """A layer built under a CLI's hold (wjtest term, lease, check): the UI's Cancel sends its CLI
    {"cancel": who}; with nothing building it, there's nothing to cancel."""
    async def go():
        c, h = await client_for(daemon)
        key = "tools-01234567-0123456789ab"
        r = await c.delete(f"/api/v1/layers/ubuntu-gnome/{key}/hold", headers=h)
        assert r.status == 404
        ws = await c.ws_connect(f"/api/v1/layers/ubuntu-gnome/{key}/hold?label=app+tools", headers=h)
        assert (await ws.receive_json())["held"]
        r = await c.delete(f"/api/v1/layers/ubuntu-gnome/{key}/hold", headers=h)
        assert r.status == 200
        assert "cancel" in await ws.receive_json()
        await ws.close()
        await c.close()
    asyncio.run(go())


def test_the_cli_stops_as_with_ctrl_c_when_its_build_is_cancelled(daemon, monkeypatch):
    from wjtest import client as client_mod
    loop = asyncio.new_event_loop()
    ready = threading.Event()

    def serve():
        asyncio.set_event_loop(loop)
        runner = web.AppRunner(server.make_app(daemon))
        loop.run_until_complete(runner.setup())
        loop.run_until_complete(web.UnixSite(runner, util.short_sock(server.socket_path(daemon.layout))).start())
        ready.set()
        loop.run_forever()
        loop.run_until_complete(runner.cleanup())
    threading.Thread(target=serve, daemon=True).start()
    ready.wait(5)
    stopped = threading.Event()
    monkeypatch.setattr(client_mod, "interrupt_main", stopped.set)
    try:
        cl = Client(daemon.layout)
        key = "tools-01234567-0123456789ab"
        with cl.hold([f"/layers/ubuntu-gnome/{key}/hold"], "app tools"):
            cl.request("DELETE", f"/layers/ubuntu-gnome/{key}/hold")
            assert stopped.wait(5)
    finally:
        loop.call_soon_threadsafe(loop.stop)


def test_status_counts_what_activity_shows_under_way(daemon):
    """Activity's tab count: running jobs of every kind, and runs no job of this daemon's runs
    (a terminal's); a daemon's run is its job, counted once."""
    base = {"argv": ["x"], "cwd": "/", "title": "t", "user": "u", "origin": "", "project": "", "command": "",
            "refs": [], "locks": [], "pool": None, "rc": None, "created": time.time(), "started": None, "ended": None, "note": ""}
    daemon.store.save_job({**base, "id": "j-000001", "state": "running"})
    daemon.store.save_job({**base, "id": "j-000002", "state": "running", "pool": "build"})
    daemon.store.save_job({**base, "id": "j-000003", "state": "queued"})
    for rid, job in (("r-000001", None), ("r-000002", "j-000001")):
        daemon.runs.create({"id": rid, "state": "running", **({"job": job} if job else {})}, "u")
    daemon.runs.create({"id": "r-000003"}, "u")
    assert daemon.status.summary()["under_way"] == 3
    # a terminal's: a layer it builds, and a long command (Live's In a terminal)
    daemon.holds["h1"] = server.Hold("h1", "layer:tools-1", "windows-11/tools-1", "msys2-cmake tools", "u", time.time())
    daemon.activity["a1"] = {"id": "a1", "label": "image push", "user": "u", "since": time.time()}
    assert daemon.status.summary()["under_way"] == 5


def test_the_uis_files_are_asked_for_again_each_time(daemon):
    """A reload after an update runs the new modules: no cache's guesswork (no-cache: a 304
    when unchanged)."""
    async def go():
        c, h = await client_for(daemon)
        try:
            r = await c.get("/ui/app/labactivity.js", headers=h)
            assert r.status == 200 and r.headers["Cache-Control"] == "no-cache"
            r2 = await c.get("/ui/app/labactivity.js", headers={**h, "If-None-Match": r.headers["ETag"]})
            assert r2.status == 304
        finally:
            await c.close()
    asyncio.run(go())


def test_the_docker_listing_is_kept_until_something_changes(daemon, monkeypatch):
    """containers_now(): the last listing while nothing changed (no container, lease, hold or
    job event; no request that changes something) and it's under LISTING_S old; else made again."""
    made = []
    monkeypatch.setattr(daemon, "containers", lambda: made.append(1) or {"n": len(made)})

    async def go():
        assert (await daemon.containers_now())["n"] == 1
        assert (await daemon.containers_now())["n"] == 1                     # kept
        daemon._emit("progress", {"ref": "x"})
        assert (await daemon.containers_now())["n"] == 1                     # not a change of its
        daemon._emit("container", {"event": "removed"})
        assert (await daemon.containers_now())["n"] == 2
        assert (await daemon.containers_now(fresh=True))["n"] == 3           # asked for afresh
        c, h = await client_for(daemon)
        try:
            await c.post("/api/v1/ui/ticket", json={"path": "/api/v1/events"}, headers=h)
            assert (await daemon.containers_now())["n"] == 3                 # the page's own: not a change
            await c.post("/api/v1/nope", headers=h)                          # a change (even refused)
        finally:
            await c.close()
        assert (await daemon.containers_now())["n"] == 4
        monkeypatch.setattr(server, "LISTING_S", 0)
        assert (await daemon.containers_now())["n"] == 4                     # old: as it is, made again meanwhile
        await daemon._listing
        assert (await daemon.containers_now())["n"] == 5                     # what was made meanwhile
        monkeypatch.setattr(server, "LISTING_STALE_S", 0)
        assert (await daemon.containers_now())["n"] == 6                     # too old: made first
    asyncio.run(go())


def test_wjtests_vms_and_devices_are_measured_by_their_processes(daemon, monkeypatch):
    """What wjtest's QEMU processes (of its data folder) and Android devices (their emulators'
    process groups) hold, from one ps; another program's QEMU isn't wjtest's."""
    import subprocess
    from types import SimpleNamespace
    from wjtest.mobile import android
    root = str(daemon.layout.root)
    out = (f"  100  2097152 /usr/bin/qemu-system-x86_64 -name a -drive file={root}/vms/a/disk.qcow2\n"
           "  200  1048576 /usr/bin/qemu-system-x86_64 -drive file=/elsewhere/b.qcow2\n"
           "  300   524288 /opt/sdk/emulator/qemu/linux-x86_64/qemu-system-x86_64-headless -avd wjtest-35\n"
           "  300   102400 /opt/sdk/emulator/crashpad_handler\n")
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: SimpleNamespace(returncode=0, stdout=out))
    monkeypatch.setattr(android, "host_devices", lambda layout=None: [{"pgid": 300}])
    assert daemon.taken_mb() == {"vms": 2048, "devices": 612}
