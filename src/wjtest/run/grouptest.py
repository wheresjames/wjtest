"""A group's test ([groups.<name>.test]): the group started, its steps and its command run (or a
script here), the nodes' logs collected, the group removed.

It passes when every step held, the command and its test reports passed, and no node ended by
itself. What the application did is a failure; a link between computers lost is an error: the
nodes saw a partition the test didn't make.

    <out>/log.txt        what the terminal showed: the nodes' lines and the steps, as they came
    <out>/nodes.log      the same in order of time; nodes/<name>.log one node's
    <out>/results.json   the steps, the command and the nodes as checks (docs/reports.md)
    <out>/reports/       the command's test reports"""

from __future__ import annotations

import base64
import contextlib
import io
import json
import os
import queue
import shlex
import signal
import subprocess
import sys
import tarfile
import threading
import time
from pathlib import Path

from .. import config, ui, util
from ..host import hostos
from . import groups, groupsteps
from . import reports as reportfiles

COLORS = ("36", "33", "32", "35", "34", "96", "93", "92", "95", "94")
LOG_S = 0.4                     # how often the nodes' logs and states are read


class Ended(Exception):
    """The test is over: what still runs of it stops."""


class LinkLost(Exception):
    """A computer's part was cut off from the others, by no step."""


class Log:
    """The nodes' lines and the test's own, on the terminal as they come and kept in order."""

    def __init__(self, g: groups.Group, zero: float, nodes: list):
        self.g, self.zero, self.nodes = g, int(zero * 1e9), nodes
        self.since: dict = {}
        self.rows: list[tuple[int, str, str]] = []
        self.said: queue.SimpleQueue = queue.SimpleQueue()

    def say(self, who: str, text: str) -> None:
        self.said.put((time.time_ns(), who, text))

    def line(self, t: int, who: str, text: str, color: bool = False) -> str:
        at = f"{(t - self.zero) / 1e9:7.1f}s"
        if who == "--":
            return f"{at}  -- {text}"
        name = f"{who:<7}"
        if color:
            c = COLORS[int(who[4:]) % len(COLORS)] if who.startswith("node") else "1"
            name = f"{ui._c(c, sys.stdout)}{name}{ui._c('0', sys.stdout)}"
        return f"{at}  {name} {text}"

    def pull(self) -> None:
        got = self.g.logs(self.nodes, self.since)
        while True:
            try:
                got.append(self.said.get_nowait())
            except queue.Empty:
                break
        got.sort(key=lambda x: x[0])
        self.rows += got
        for r in got:
            print(self.line(*r, color=True), flush=True)

    def save(self, out: Path) -> None:
        rows = sorted(self.rows, key=lambda x: x[0])
        (out / "nodes").mkdir(parents=True, exist_ok=True)
        (out / "nodes.log").write_text("".join(self.line(*r) + "\n" for r in rows))
        by: dict[str, list[str]] = {}
        for t, who, text in rows:
            if who != "--":
                by.setdefault(who, []).append(f"{self.line(t, '--', '')[:8]}  {text}\n")
        for who, lines in by.items():
            (out / "nodes" / f"{who}.log").write_text("".join(lines))


class Watch:
    """What happens to the group that the test didn't ask for."""

    def __init__(self, g: groups.Group, allow_exit: bool):
        self.g, self.allow = g, allow_exit
        self.test = False                          # the test's container is there: its state too
        self.exited: dict[str, int] = {}
        self.lost = {k: v["lost"] for k, v in g.links().items()}

    def look(self) -> dict:
        """The states now. LinkLost, and self.exited, say what went wrong."""
        before = self.g.fresh()
        try:
            got = self.g.each("state", [*self.g.nodes(), "test"] if self.test else self.g.nodes())
        except groups.Away as e:
            raise LinkLost(f"a computer was lost during the test: {e}") from None
        after = self.g.fresh()
        self.exited.update(after["exited"])
        for n in map(str, self.g.nodes()):
            s = got.get(n)
            on_purpose = n in before["off"] or n in after["off"] or before["touched"].get(n) != after["touched"].get(n)
            if not on_purpose and (s is None or s["state"] in ("exited", "dead")):
                self.exited.setdefault(n, s["exit"] if s else -1)
        for at, x in self.g.links().items():
            if x["lost"] > self.lost.get(at, 0) or not x["up"]:
                raise LinkLost(f"the connection to {at} was lost during the test ({x['why'] or 'it closed'})")
        return got


def run_steps(g: groups.Group, steps: list[groupsteps.Step], log: Log, rows: list[dict], stop: threading.Event) -> None:
    """The steps in turn, a row of `rows` each; the first that doesn't hold ends them."""
    def tick() -> None:
        if stop.is_set():
            raise Ended
    for s, row in zip(steps, rows, strict=True):
        t0 = time.time()
        log.say("--", s.text)
        try:
            tick()
            g.step(s, lambda who, line: log.say(who, f"> {line}"), tick)
            row["result"] = "PASS"
        except Ended:
            return
        except (groups.StepFailed, ui.Fatal) as e:
            if stop.is_set():
                return
            row.update(result="FAIL" if isinstance(e, groups.StepFailed) else "ERROR", details=[f"✗ {e}"])
            log.say("--", f"failed: {e}")
            return
        finally:
            row["seconds"] = round(time.time() - t0, 1)


def run_host(d: groups.Definition, script: str, root: Path, out: Path, log: Log) -> tuple[subprocess.Popen, threading.Thread]:
    """A script of this computer's, its output in the log as "host"."""
    env = {**os.environ, "WJTEST_GROUP": d.name, "WJTEST": shlex.join([sys.executable, "-m", "wjtest"]),
           "WJTEST_OUT": str(out), "PYTHONUNBUFFERED": "1"}
    words = shlex.split(script)
    first = root / words[0]
    p = subprocess.Popen([str(first) if first.is_file() else words[0], *words[1:]], cwd=root, env=env, stdout=subprocess.PIPE,
                         stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, **({} if hostos.WINDOWS else {"start_new_session": True}))

    def read() -> None:
        for line in p.stdout:
            log.say("host", line.decode(errors="replace").rstrip())
    t = threading.Thread(target=read, daemon=True)
    t.start()
    return p, t


def end_host(p: subprocess.Popen) -> None:
    if p.poll() is None:
        with contextlib.suppress(OSError):
            if hostos.WINDOWS:
                p.kill()
            else:
                os.killpg(p.pid, signal.SIGKILL)
        p.wait()


def run_test(d: groups.Definition, proj, root: Path, layout: config.Layout, out: Path, keep_failed: bool = False) -> dict:
    """{result: passed | failed | error, why, checks, tests, seconds, kept}, and everything in `out`."""
    out.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    if not d.test:
        ui.die(f"group {d.name} has no test: [groups.{d.name}.test] with steps, command or host, or --steps", ui.USAGE)
    steps = groupsteps.parse(str(d.test.get("steps") or ""), d.count)
    rows = [{"id": f"S{i}", "name": s.text, "result": "SKIP", "group": "Steps", "details": []} for i, s in enumerate(steps, 1)]
    g = groups.up(d, proj, root, layout, out / "install.log")
    kept = False
    r: dict = {"result": "error", "why": "stopped before its end", "tests": None}
    log = Log(g, g.rec["started"], g.nodes())
    try:
        r = _run(d, g, steps, rows, root, out, log)
        kept = keep_failed and r["result"] != "passed"
    finally:
        with contextlib.suppress(ui.Fatal, OSError):
            log.pull()
        log.save(out)
        if kept:
            ui.log(f"the group {d.name} is left up for a look: wjtest group ps; wjtest group down {d.name}")
        else:
            g.down()
        (out / "results.json").write_text(json.dumps(
            {"format": "wjtest-results/1", "info": {"group": d.name, "nodes": d.count, "on": d.on}, "results": rows}, indent=1) + "\n")
    return {**r, "checks": rows, "seconds": round(time.time() - t0, 1), "kept": kept}


def _run(d: groups.Definition, g: groups.Group, steps: list, rows: list[dict], root: Path, out: Path, log: Log) -> dict:
    command, host = str(d.test.get("command") or ""), str(d.test.get("host") or "")
    limit = groupsteps.seconds(str(d.test.get("timeout", "10m")))
    end, stop = time.time() + limit, threading.Event()
    watch = Watch(g, d.test.get("allow_exit") is True)
    first = (command or host).strip().splitlines()[:1]
    own = {"id": "T1", "name": first[0][:100] if first else "", "result": "SKIP", "group": "Command" if command else "Script", "details": []}
    nodes_row = {"id": "N1", "name": "No node ended by itself", "result": "PASS", "group": "Nodes", "details": []}
    if command or host:
        rows.append(own)
    rows.append(nodes_row)
    running, script = None, None
    began, late, lost, rc = time.time(), False, "", None
    try:
        if command:
            groups.start_test(d, g, command)
            log.nodes = [*g.nodes(), "test"]
            watch.test = True
        if host:
            script = run_host(d, host, root, out, log)
        if steps:
            running = threading.Thread(target=run_steps, args=(g, steps, log, rows[:len(steps)], stop), daemon=True)
            running.start()
        while True:
            busy = bool(running and running.is_alive())      # before the look: what it did is seen by it
            st = watch.look()
            log.pull()
            if command and rc is None and (t := st.get("test")) and t["state"] in ("exited", "dead"):
                rc = t["exit"]
                own["seconds"] = round(time.time() - began, 1)
            if script and rc is None and script[0].poll() is not None:
                script[1].join(2)
                rc = script[0].returncode
                own["seconds"] = round(time.time() - began, 1)
            steps_bad = any(x["result"] in ("FAIL", "ERROR") for x in rows if x["group"] == "Steps")
            waiting = busy or bool(command or host) and rc is None
            if not waiting or rc or steps_bad or watch.exited and not watch.allow:
                break
            if time.time() > end:
                late = True
                break
            time.sleep(LOG_S)
    except (LinkLost, groups.Away) as e:
        lost = str(e)
    finally:
        stop.set()
        if script:
            end_host(script[0])
        if running:
            running.join(5)
    if rc is not None:
        own.update(result="FAIL" if rc else "PASS", details=[f"✗ exit status {rc}"] if rc else [])
    exited = {} if watch.allow else watch.exited
    if exited:
        nodes_row.update(result="FAIL", details=[f"✗ node{n} ended with status {x}" for n, x in sorted(exited.items(), key=lambda x: int(x[0]))])
    tests = reports(d, g, out) if command else None
    why = [f"{x['id']} {x['name']}: {x['details'][0].removeprefix('✗ ')}" for x in rows
           if x["result"] in ("FAIL", "ERROR") and x is not nodes_row and x["details"]]
    why += [x.removeprefix("✗ ") + " by itself" for x in nodes_row["details"]]
    if tests and tests["failed"]:
        why.append(f"{tests['failed']} test{'s' if tests['failed'] != 1 else ''} failed")
    if late:
        why.append(f"no end within {d.test.get('timeout', '10m')}")
        rows.append({"id": "L1", "name": "Ends in time", "result": "FAIL", "group": "Time", "details": [f"✗ {why[-1]}"]})
    if lost:
        rows.append({"id": "L2", "name": "The computers stay connected", "result": "ERROR", "group": "Computers", "details": [f"✗ {lost}"]})
        return {"result": "error", "why": lost, "tests": tests}
    return {"result": "failed" if why else "passed", "why": "; ".join(why), "tests": tests}


def reports(d: groups.Definition, g: groups.Group, out: Path) -> dict | None:
    """The command's test reports, copied to out/reports; their counts."""
    patterns = d.test.get("reports") or reportfiles.DEFAULT
    patterns = [patterns] if isinstance(patterns, str) else list(patterns)
    dest = out / "reports"
    with contextlib.suppress(ui.Fatal, OSError, tarfile.TarError):
        data = base64.b64decode(g.part(g.where("test")).call("fetch", node="test", patterns=patterns)["tar"])
        with tarfile.open(fileobj=io.BytesIO(data)) as t:
            names = t.getnames()
            if names:
                t.extractall(dest, filter="data")
        found = reportfiles.summarize([dest / n for n in names])
        if found:
            util.write_lf(dest / "summary.json", json.dumps(found, indent=1))
        return found
    return None
