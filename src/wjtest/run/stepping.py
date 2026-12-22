"""How the steps of run/groupsteps.py are taken, on a group (run/groups.py) or a network of several
(run/networks.py). What they are taken on says what a node is: a number, or a member's name."""

from __future__ import annotations

import time
from collections.abc import Callable, Iterable

from .. import ui
from . import groupsteps
from .spec import expand


class StepFailed(Exception):
    """An assertion (exec, until, ready) that didn't hold. node: whose."""

    def __init__(self, text: str, node=None):
        super().__init__(text)
        self.node = node


def check_test(t: dict, at: str, among, command: bool = True) -> None:
    """A test's table (steps, command, host, timeout), its steps on the nodes `among` (groupsteps.nodes)."""
    if not command and t.get("command"):
        ui.die(f"{at}a network's test has no command, as it has no image to run it in: exec in a node, or host", ui.USAGE)
    if not any(t.get(k) for k in ("steps", "command", "host")):
        ui.die(f"{at}its test needs steps{', command' if command else ''} or host", ui.USAGE)
    if t.get("host") and (t.get("steps") or t.get("command")):
        ui.die(f"{at}its test has host and {'steps' if t.get('steps') else 'command'}: a host script runs alone "
               "(it can run the steps: wjtest group do, wjtest network do)", ui.USAGE)
    try:
        groupsteps.parse(str(t.get("steps") or ""), among)
        groupsteps.seconds(str(t.get("timeout", "10m")))
    except groupsteps.StepError as e:
        ui.die(f"{at}its test: {e}", ui.USAGE)


class Stepper:
    def label(self, n) -> str:
        raise NotImplementedError

    def placeholders(self, n) -> dict[str, int]:
        raise NotImplementedError

    def wait_ready(self, nodes: Iterable, timeout: float | None = None, tick: Callable[[], None] | None = None) -> None:
        raise NotImplementedError

    def act(self, verb: str, nodes: list) -> None:
        raise NotImplementedError

    def execute(self, n, command: str, timeout: float = 600) -> dict:
        raise NotImplementedError

    def fault(self, verb: str, nodes: list = (), sides: list[list] = (), net: dict | None = None) -> None:
        raise NotImplementedError

    def step(self, s: groupsteps.Step, show: Callable[[str, str], None] = lambda who, text: None,
             tick: Callable[[], None] | None = None) -> None:
        """One step. StepFailed: an assertion that didn't hold. show(node, line): what an exec wrote.
        tick: called while it waits (a test looks at its timeout there)."""
        def pause(secs: float) -> None:
            end = time.time() + secs
            while (left := end - time.time()) > 0:
                time.sleep(min(0.2, left) if tick else left)
                if tick:
                    tick()
        if s.verb == "sleep":
            pause(s.seconds)
        elif s.verb == "ready":
            self.wait_ready(s.nodes, tick=tick)
        elif s.verb in groupsteps.ACTS:
            self.act(s.verb, s.nodes)
            if s.verb == "start":
                self.wait_ready(s.nodes, tick=tick)
        elif s.verb in ("exec", "until"):
            end = time.time() + s.seconds
            for n in s.nodes:
                while True:
                    left = end - time.time()
                    r = self.execute(n, expand(s.command, self.placeholders(n)), max(1.0, left) if s.verb == "until" else 600)
                    late = s.verb == "exec" or time.time() >= end
                    if r["rc"] == 0 or late:
                        break
                    pause(min(0.3, max(0.0, end - time.time())))
                for line in r["out"].splitlines():
                    show(self.label(n), line)
                if r["rc"]:
                    raise StepFailed(f"on {self.label(n)}: " + ("no end" if r.get("timeout") else f"exit status {r['rc']}")
                                     + (f" after {s.seconds:g} s of tries" if s.verb == "until" else ""), n)
        else:
            self.fault(s.verb, s.nodes, s.sides, s.net)
