"""A node's Docker from another computer (decided 2026-12-04: nodes are test
servers): wjtest's images anyone's to look into (Details, Browse files), wjtest's containers its
admins' (Start, their page, screen, logs, terminal, actions); containers that aren't wjtest's, and
the node's own settings, its own user's only. Over real TLS on 127.0.0.1, Docker faked."""

import json
import subprocess as sp

import pytest

from test_remote import API, run
from wjtest import config, util
from wjtest.daemon import server

IMAGE = "wjtest-debian-13-xfce"
IMAGES = {IMAGE: {"Id": "sha256:" + "5" * 64, "Config": {"Labels": {"wjtest.layer": "setup", "wjtest.target": "debian-13-xfce"}}},
          "redis:7": {"Id": "sha256:" + "6" * 64, "Config": {"Labels": {}}}}
CONTAINERS = {"wjtest-debian-13-xfce-c-abc123": {"Name": "/wjtest-debian-13-xfce-c-abc123", "Config": {"Image": IMAGE},
                                                 "State": {"Status": "running", "Running": True}},
              "redis-7-x": {"Name": "/redis-7-x", "Config": {"Image": "redis:7"}, "State": {"Status": "running", "Running": True}}}


@pytest.fixture
def docker(monkeypatch):
    real = sp.run
    calls = []

    def fake(cmd, *a, **kw):
        if not cmd or cmd[0] != "docker":
            return real(cmd, *a, **kw)
        calls.append(cmd)
        if cmd[1:3] == ["image", "inspect"]:
            found = [IMAGES[r] for r in cmd[3:] if r in IMAGES]
            return sp.CompletedProcess(cmd, 0 if found else 1, json.dumps(found), "")
        if cmd[1:3] == ["container", "inspect"]:
            found = [CONTAINERS[r] for r in cmd[3:] if r in CONTAINERS]
            return sp.CompletedProcess(cmd, 0 if found else 1, json.dumps(found), "")
        if cmd[1] == "network":
            return sp.CompletedProcess(cmd, 0, "n1\n" if cmd[2] == "ls" else '[{"Name": "blog", "Driver": "bridge"}]', "")
        return sp.CompletedProcess(cmd, 0, "", "")
    monkeypatch.setattr(util, "engine", lambda any_mode=False: "docker")
    monkeypatch.setattr(server.subprocess, "run", fake)
    return calls


def test_a_nodes_docker_from_another_computer(tmp_path, docker):
    async def body(net):
        await net.enrol_alice(admin=True)
        await net.enrol_bob()
        at = f"{API}/nodes/lab1"
        # Details: wjtest's images, to anyone enrolled; not the node's other images.
        for who in (net.alice, net.bob):
            r = await who.get(f"{at}/docker/image?ref={IMAGE}")
            assert r.status == 200, await r.text()
            assert (await r.json())["labels"]["wjtest.target"] == "debian-13-xfce"
            assert (await who.get(f"{at}/docker/image?ref=redis:7")).status == 403
        # Start: its admins.
        r = await net.alice.post(f"{at}/docker/run", json={"image": IMAGE, "desktop": False})
        assert r.status == 200, await r.text()
        assert (await r.json())["name"].startswith("wjtest-debian-13-xfce-c-")
        assert any(c[1] == "run" for c in docker)
        assert (await net.bob.post(f"{at}/docker/run", json={"image": IMAGE})).status == 403
        # A wjtest container: its page and actions, its admins'.
        name = "wjtest-debian-13-xfce-c-abc123"
        r = await net.alice.get(f"{at}/docker/containers/{name}")
        assert r.status == 200 and (await r.json())["running"]
        assert (await net.alice.post(f"{at}/docker/containers/{name}/stop")).status == 200
        assert (await net.bob.get(f"{at}/docker/containers/{name}")).status == 403
        assert (await net.bob.post(f"{at}/docker/containers/{name}/stop")).status == 403
        # A container that isn't wjtest's: the node's own user's only, admin or not.
        assert (await net.alice.get(f"{at}/docker/containers/redis-7-x")).status == 403
        assert (await net.alice.post(f"{at}/docker/containers/redis-7-x/stop")).status == 403
        assert (await net.alice.get(f"{at}/containers/other/redis-7-x/logs")).status == 403
        assert (await net.alice.get(f"{at}/containers/other/ls?container=redis-7-x")).status == 403
        # The node's own settings stay its own.
        assert (await net.alice.get(f"{at}/docker/unused")).status == 403
        # The engine's networks: listed as its containers are, unless Docker is kept to the node's own user.
        assert [x["name"] for x in await (await net.alice.get(f"{at}/docker/networks")).json()] == ["blog"]
        config.set_setting("engines", "docker", "local")
        r = await net.alice.get(f"{at}/docker/networks")
        assert r.status == 403 or await r.json() == []
        assert (await net.alice.get(f"{at}/docker/registries")).status == 403
    run(tmp_path, body)
