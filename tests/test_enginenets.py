"""Every network of the container engine and what is on it (network/enginenets.py)."""

import json
import subprocess

from wjtest.network import enginenets


def container(id_, name, state="running", mode="", nets=None, project=""):
    return {"Id": id_, "Name": f"/{name}", "State": {"Status": state}, "HostConfig": {"NetworkMode": mode},
            "NetworkSettings": {"Networks": {k: {"IPAddress": ip} for k, ip in (nets or {}).items()}},
            "Config": {"Labels": {"com.docker.compose.project": project} if project else None}}


def engine(monkeypatch, nets, containers):
    """An engine that has these."""
    asked = []

    def run(argv, **_):
        asked.append(argv[1:3])
        out = {("network", "ls"): "n1\nn2\n" if nets else "", ("ps", "-aq"): "c1\n" if containers else "",
               ("network", "inspect"): json.dumps(nets), ("container", "inspect"): json.dumps(containers)}[tuple(argv[1:3])]
        return subprocess.CompletedProcess(argv, 1, out, "Error: no such container: c9")     # one is gone meanwhile
    monkeypatch.setattr(enginenets.subprocess, "run", run)
    return asked


def test_wjtests_networks_and_others_are_listed_with_their_containers(monkeypatch):
    engine(monkeypatch, [
        {"Name": "host", "Driver": "host", "IPAM": {"Config": None}, "Labels": {}},
        {"Name": "blog_default", "Driver": "bridge", "IPAM": {"Config": [{"Subnet": "172.18.0.0/16"}]}, "Labels": {"com.docker.compose.project": "blog"}},
        {"Name": "wjtest-net-shop.alice", "Driver": "bridge", "Internal": True, "IPAM": {"Config": [{"Subnet": "10.5.2.0/24"}]}, "Labels": {"wjtest.network": "shop.alice"}},
        {"Name": "empty", "Driver": "bridge", "Labels": None}, {"Name": "a_stopped", "Driver": "bridge"}],
        [container("c6", "old", "exited", "a_stopped", {"a_stopped": ""}), container("c1", "blog-web", "exited", "blog_default", {"blog_default": ""}, "blog"), container("c2", "blog-db", "running", "blog_default", {"blog_default": "172.18.0.2"}, "blog"),
         container("c3", "probe", mode="container:c2"), container("c4", "metrics", mode="host", nets={"host": ""}),
         container("c5", "wjtest-net-shop.alice-switch", mode="wjtest-net-shop.alice", nets={"wjtest-net-shop.alice": "10.5.2.2", "gone": ""})])
    got = {n["name"]: n for n in enginenets.listing("docker")}
    assert list(got) == ["wjtest-net-shop.alice", "blog_default", "host", "a_stopped", "empty"]      # what runs first
    shop, blog = got["wjtest-net-shop.alice"], got["blog_default"]
    assert (shop["wjtest"], shop["hub"], shop["internal"], shop["subnets"]) == ("shop", "alice", True, ["10.5.2.0/24"])
    assert (blog["wjtest"], blog["project"], blog["built_in"]) == ("", "blog", False)
    # Stopped ones too; one that uses another's network is where that one is.
    assert [(c["name"], c["state"], c["ip"], c["shares"]) for c in blog["containers"]] == [
        ("blog-db", "running", "172.18.0.2", ""), ("probe", "running", "172.18.0.2", "blog-db"), ("blog-web", "exited", "", "")]
    assert [c["name"] for c in got["host"]["containers"]] == ["metrics"] and got["host"]["built_in"] and got["empty"]["containers"] == []


def test_podmans_networks_are_read_too(monkeypatch):
    engine(monkeypatch, [{"name": "podman", "driver": "bridge", "internal": False, "subnets": [{"subnet": "10.88.0.0/16"}]}],
           [container("c1", "web", mode="bridge", nets={"podman": "10.88.0.2"})])
    net, = enginenets.listing("podman")
    assert (net["name"], net["driver"], net["subnets"], net["built_in"]) == ("podman", "bridge", ["10.88.0.0/16"], True)
    assert net["containers"][0]["ip"] == "10.88.0.2"


def test_an_engine_that_doesnt_answer_has_none(monkeypatch):
    def run(argv, **_):
        raise subprocess.TimeoutExpired(argv, 20)
    monkeypatch.setattr(enginenets.subprocess, "run", run)
    assert enginenets.listing("docker") == []
