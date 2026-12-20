"""The remote nodes this daemon is a client of.

    nodes/<name>/node.json      address, the node's fingerprint, this computer's user there, when added,
                                its color in the UI (a PALETTE key)
    nodes/<name>/cert.pem       the node's certificate, pinned (its fingerprint is checked on use)
    nodes/<name>/guest_ed25519  the node's guest SSH key, fetched for the CLI's SSH through the relay

A ref on a node starts with the node's name: `lab1/ubuntu-gnome` (a target there),
`lab1/ubuntu-gnome/l-ab12` (a leased instance there). Node names can't be machine names.
"""

from __future__ import annotations

import json
import re
import shutil
import time
from dataclasses import asdict, dataclass
from pathlib import Path

from .. import config
from . import identity
from .. import ui

NAME_RE = re.compile(r"^[a-z][a-z0-9-]{0,31}$")
# The UI's color for each remote computer (the header bar, the picker's dot): keys the UI maps
# to a shade per theme. No red, yellow or green: those mean failed, outdated and fine there.
PALETTE = ("teal", "orange", "pink", "blue", "cyan", "purple", "brown", "indigo")


@dataclass
class Node:
    name: str
    address: str
    fingerprint: str
    user: str = ""
    added: float = 0.0
    color: str = ""

    def dir(self, layout: config.Layout) -> Path:
        return root(layout) / self.name

    def cert(self, layout: config.Layout) -> str:
        pem = (self.dir(layout) / "cert.pem").read_text()
        if identity.fingerprint_pem(pem) != self.fingerprint:
            ui.die(f"{self.name}: the stored certificate doesn't match the pinned fingerprint "
                   f"({self.dir(layout) / 'cert.pem'}); remove and add the node again")
        return pem

    def guest_key(self, layout: config.Layout) -> Path:
        return self.dir(layout) / "guest_ed25519"


def root(layout: config.Layout) -> Path:
    return layout.root / "nodes"


def check_name(name: str) -> str:
    from ..catalog import machines
    if not NAME_RE.match(name or ""):
        ui.die(f"bad node name '{name}' (lowercase letters, digits and -, starting with a letter)")
    if name in machines.names():
        ui.die(f"'{name}' is a machine here; name the node something else")
    if name in ("requests",):              # /api/v1/nodes/requests
        ui.die(f"'{name}' is reserved; name the node something else")
    return name


def all_nodes(layout: config.Layout) -> list[Node]:
    d = root(layout)
    if not d.is_dir():
        return []
    out = []
    for p in sorted(d.iterdir()):
        n = get(p.name, layout)
        if n:
            out.append(n)
    # Added before nodes had colors: one each now, in name order, kept from then on.
    for n in out:
        if n.color not in PALETTE:
            n.color = next_color([x.color for x in out if x is not n])
            _write(n, layout)
    return out


def next_color(taken: list[str]) -> str:
    """The first palette color no other node has; with every one taken, the least used."""
    return min(PALETTE, key=lambda c: (taken.count(c), PALETTE.index(c)))


def set_color(name: str, color: str, layout: config.Layout) -> Node:
    if color not in PALETTE:
        raise ValueError(f"color '{color}' ({', '.join(PALETTE)})")
    n = need(name, layout)
    n.color = color
    _write(n, layout)
    return n


def _write(node: Node, layout: config.Layout) -> None:
    (node.dir(layout) / "node.json").write_text(json.dumps(asdict(node), indent=2) + "\n")


def get(name: str, layout: config.Layout) -> Node | None:
    f = root(layout) / name / "node.json"
    try:
        data = json.loads(f.read_text())
    except (OSError, ValueError):
        return None
    return Node(**{k: data[k] for k in ("name", "address", "fingerprint", "user", "added", "color") if k in data})


def need(name: str, layout: config.Layout) -> Node:
    n = get(name, layout)
    if not n:
        have = " ".join(x.name for x in all_nodes(layout)) or "none"
        ui.die(f"no node {name} (nodes: {have}; wjtest node add)")
    return n


def save(node: Node, pem: str, layout: config.Layout) -> None:
    if identity.fingerprint_pem(pem) != node.fingerprint:
        raise ValueError("certificate does not match the fingerprint")
    d = node.dir(layout)
    d.mkdir(parents=True, exist_ok=True)
    from .. import util
    util.make_private(root(layout))                 # the nodes' certificates and keys inherit it on Windows
    node.added = node.added or time.time()
    if node.color not in PALETTE:
        node.color = next_color([x.color for x in all_nodes(layout) if x.name != node.name])
    (d / "cert.pem").write_text(pem)
    _write(node, layout)


def remove(name: str, layout: config.Layout) -> bool:
    d = root(layout) / name
    if not d.is_dir():
        return False
    shutil.rmtree(d)
    return True


def split(ref: str | None, layout: config.Layout) -> tuple[str | None, str | None]:
    """'lab1/ubuntu-gnome/l-ab12' -> ('lab1', 'ubuntu-gnome/l-ab12'); a local ref -> (None, ref)."""
    if not ref:
        return None, ref
    first, sep, rest = ref.partition("/")
    if sep and NAME_RE.match(first) and (root(layout) / first / "node.json").is_file():
        return first, rest
    return None, ref
