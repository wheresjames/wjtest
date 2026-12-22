"""wjtestd's HTTP API, by section: each module's add(r, d, h) puts its routes on r (make_app in
daemon/server.py calls them in the order of SECTIONS, which is the order they match in)."""

from . import (
    agents,
    blueprints,
    container_layers,
    containers,
    devices,
    disks,
    errors,
    general,
    groups,
    hostwork,
    images,
    instances,
    lan,
    leases,
    named_containers,
    network,
    networks,
    node,
    nodes,
    paired,
    ports,
    remote_cli,
    runs,
    settings,
    start,
    terminal,
    workbench,
)

SECTIONS = (general, agents, leases, runs, hostwork, groups, networks, instances, ports, images, blueprints, containers, errors, named_containers, container_layers, devices, terminal, node, remote_cli, lan, workbench, start, disks, network, paired, settings, nodes,)
