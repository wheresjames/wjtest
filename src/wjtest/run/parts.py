"""The computers a group or a network is on: this one, and those it has control of. The same
operations (run/grouppart.py, run/netpart.py) are asked of here or there."""

from __future__ import annotations

import json
from urllib.parse import quote

from .. import ui, util

LOCAL = "local"                 # this computer, among the parts


class Away(ui.Fatal):
    """A computer with a part of it doesn't answer."""


class Here:
    """A part on this computer. ops: {operation: function(engine, the part's id, ...)}."""

    def __init__(self, pid: str, ops: dict):
        self.at, self.pid, self.ops = LOCAL, pid, ops
        self.e = util.need_engine()

    def call(self, op: str, **kw) -> dict:
        return self.ops[op](self.e, self.pid, **kw)


class There:
    """A part on a computer this one has control of, through wjtestd here."""

    kind = "group"

    def __init__(self, at: str, name: str, client):
        self.at, self.name, self.c = at, name, client

    def path(self, op: str) -> str:
        return f"/nodes/{quote(self.at, safe='')}/{self.kind}s/{self.name}/{op}"

    def call(self, op: str, **kw) -> dict:
        from ..client import DaemonError
        try:
            # As bytes: a large group's nodes are more than wjtestd takes as JSON.
            return self.c.request("POST", self.path(op), json.dumps(kw).encode(), timeout=900)
        except DaemonError as e:
            raise self.error(e) from None

    def error(self, e) -> ui.Fatal:
        text = str(e.args[0])
        if e.status == 404 and self.kind not in text:
            text = f"its wjtest has no {self.kind}s: update it (wjtest node update)"
        if e.status == 403 and not e.code:
            text = f"{text} (a {self.kind}'s part on another computer needs control of it)"
        text = text.removeprefix(f"{self.at}: ")
        if e.status in (502, 504):
            return Away(f"{self.at}: {text}")
        return ui.Fatal(f"{self.at}: {text}", ui.REFUSED if e.code == "refused" else None)
