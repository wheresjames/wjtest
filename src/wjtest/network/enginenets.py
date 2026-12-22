"""Every network of the container engine, wjtest's and others', with the containers on it (the web UI's
Machines › Docker › Networks). Read only."""

from __future__ import annotations

import json
import subprocess

TIMEOUT_S = 20
BUILT_IN = ("bridge", "host", "none", "podman")


def _json(argv: list[str]) -> list[dict]:
    """What an inspect prints: what is there, also when one of those asked for is gone meanwhile."""
    try:
        r = subprocess.run(argv, capture_output=True, text=True, errors="replace", timeout=TIMEOUT_S)
        return [x for x in json.loads(r.stdout or "[]") if isinstance(x, dict)]
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return []


def _ids(argv: list[str]) -> list[str]:
    try:
        return subprocess.run(argv, capture_output=True, text=True, timeout=TIMEOUT_S).stdout.split()
    except (OSError, subprocess.TimeoutExpired):
        return []


def _network(x: dict) -> dict:
    """A network's facts, from Docker's inspect or Podman's (whose keys are in small letters)."""
    labels = x.get("Labels") or x.get("labels") or {}
    subnets = [s.get("Subnet") for s in (x.get("IPAM") or {}).get("Config") or []] or [s.get("subnet") for s in x.get("subnets") or []]
    name = x.get("Name") or x.get("name") or ""
    wj, _, hub = labels.get("wjtest.network", "").partition(".")
    return {"name": name, "driver": x.get("Driver") or x.get("driver") or "", "subnets": [s for s in subnets if s],
            "internal": bool(x.get("Internal") or x.get("internal")), "built_in": name in BUILT_IN,
            "wjtest": wj, "hub": hub, "project": labels.get("com.docker.compose.project", ""), "containers": []}


def listing(e: str) -> list[dict]:
    """[{name, driver, subnets, internal, built_in, wjtest: its name as a network of wjtest's, hub: the computer that one
    was made on ("" for this one), project: Compose's, containers: [{name, state, ip, project, shares}]}], stopped
    containers too. shares: the container whose network it uses as its own."""
    ids = _ids([e, "network", "ls", "-q"])
    nets = [_network(x) for x in (_json([e, "network", "inspect", *ids]) if ids else [])]
    by_name = {n["name"]: n for n in nets}
    ids = _ids([e, "ps", "-aq", "--no-trunc"])
    all_ = {x.get("Id", ""): x for x in (_json([e, "container", "inspect", *ids]) if ids else [])}
    names = {str(x.get("Name") or "").lstrip("/"): x for x in all_.values()}
    for name, x in names.items():
        mode, own, shares = str((x.get("HostConfig") or {}).get("NetworkMode") or ""), x, ""
        if mode.startswith("container:"):
            of = mode.partition(":")[2]
            own = all_.get(of) or names.get(of) or {}
            shares = str(own.get("Name") or "").lstrip("/")
        on = (own.get("NetworkSettings") or {}).get("Networks") or {}
        if not on and mode in by_name:
            on = {mode: {}}                             # host and none, which Podman doesn't list
        for net, at in on.items():
            if net in by_name:
                by_name[net]["containers"].append({
                    "name": name, "state": str((x.get("State") or {}).get("Status") or ""), "ip": (at or {}).get("IPAddress") or "",
                    "project": ((x.get("Config") or {}).get("Labels") or {}).get("com.docker.compose.project", ""), "shares": shares})
    for n in nets:
        n["containers"].sort(key=lambda c: (c["state"] != "running", c["name"]))
    return sorted(nets, key=lambda n: (not n["wjtest"], not any(c["state"] == "running" for c in n["containers"]), not n["containers"], n["name"]))
