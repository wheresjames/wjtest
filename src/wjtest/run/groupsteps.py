"""The steps of a group test, and of `wjtest group do`: "sleep 3s; netdown 2; sleep 3s; netup 2".

Steps are separated by `;` or new lines, outside quotes; `#` starts a comment. Nodes are 2, 2,3,
1-3 or all; on a network of several groups (`wjtest network do`), db, app1,app2, app1-3, app (all of
that group's) or all. Each step is a `wjtest group` command without the group's name:

    stop|kill|start|pause|resume|netdown|netup|ready <nodes>
    split <nodes> <nodes>...   heal
    net <nodes> delay=200ms jitter=50ms loss=5% corrupt=1% duplicate=1% rate=1mbit   |   net <nodes> ok
    sleep <time>
    exec <nodes> <command>     until <time> exec <nodes> <command>
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

ACTS = ("stop", "kill", "start", "pause", "resume")
NETS = ("netdown", "netup")
FAULTS = (*NETS, "split", "heal", "net")
VERBS = (*ACTS, *FAULTS, "sleep", "ready", "exec", "until")
# net's settings, in tc netem's order.
NET_KEYS = {"delay": "time", "jitter": "time", "loss": "percent", "corrupt": "percent", "duplicate": "percent", "rate": "rate"}


class StepError(ValueError):
    """A step that can't be read: its text says which and why."""


@dataclass
class Step:
    verb: str
    text: str                                          # as written
    nodes: list = field(default_factory=list)
    sides: list[list] = field(default_factory=list)      # split's
    net: dict[str, str] = field(default_factory=dict)         # net's ({}: ok)
    seconds: float = 0                                 # sleep's, until's
    command: str = ""                                  # exec's, until's


def seconds(text: str) -> float:
    """3s, 200ms, 2m, 1.5 (seconds)."""
    m = re.fullmatch(r"(\d+(?:\.\d+)?)(ms|s|m|h)?", text)
    if not m:
        raise StepError(f"{text}: a time is written 3s, 200ms or 2m")
    return float(m.group(1)) * {"ms": 0.001, "s": 1, None: 1, "m": 60, "h": 3600}[m.group(2)]


def nodes(text: str, among: int | dict[str, list[str]]) -> list:
    """The nodes 2 | 2,3 | 1-3 | all names, in a group of `among`; or db | app1,app2 | app1-3 | app, by
    what a network's members may be called: {word: [their names]} (run/networks.py's words())."""
    if isinstance(among, dict):
        return _named(text, among)
    count = among
    if text == "all":
        return list(range(1, count + 1))
    out: list[int] = []
    for part in text.split(","):
        m = re.fullmatch(r"(?:node)?(\d+)(?:-(?:node)?(\d+))?", part)
        if not m:
            raise StepError(f"{text}: nodes are written 2, 2,3, 1-3 or all")
        a, b = int(m.group(1)), int(m.group(2) or m.group(1))
        if not 1 <= a <= b <= count:
            raise StepError(f"{part}: the group's nodes are 1 to {count}")
        out += [n for n in range(a, b + 1) if n not in out]
    return out


def _named(text: str, among: dict[str, list[str]]) -> list[str]:
    out: list[str] = []
    for part in text.split(","):
        got = among.get(part)
        if got is None and (m := re.fullmatch(r"(.*?)(\d+)-(?:\1)?(\d+)", part)):
            words = [f"{m[1]}{i}" for i in range(int(m[2]), min(int(m[3]), int(m[2]) + 9999) + 1)]
            got = [n for w in words for n in among[w]] if words and all(w in among for w in words) else None
        if got is None:
            raise StepError(f"{part}: no such name on the network (it has {', '.join(k for k in among if k != 'all')})")
        out += [n for n in got if n not in out]
    return out


def split(text: str) -> list[str]:
    """The steps' texts: cut at ; and new lines outside quotes, comments left out."""
    out, cur, quote = [], "", ""
    i = 0
    while i < len(text):
        ch = text[i]
        if ch == "\\" and quote != "'" and i + 1 < len(text):
            cur += text[i:i + 2] if text[i + 1] != "\n" else " "
            i += 2
            continue
        if quote:
            quote = "" if ch == quote else quote
            cur += ch
        elif ch in "'\"":
            quote = ch
            cur += ch
        elif ch == "#" and (not cur or cur[-1].isspace()):
            while i < len(text) and text[i] != "\n":
                i += 1
            continue
        elif ch in ";\n":
            out.append(cur)
            cur = ""
        else:
            cur += ch
        i += 1
    if quote:
        raise StepError(f"a quote isn't closed: {cur.strip()}")
    return [s for x in [*out, cur] if (s := x.strip())]


def net_settings(words: list[str]) -> dict[str, str]:
    """delay=200ms loss=5% ... checked; [] and ["ok"]: none ({})."""
    if words == ["ok"]:
        return {}
    out: dict[str, str] = {}
    for w in words:
        k, eq, v = w.partition("=")
        kind = NET_KEYS.get(k)
        if not eq or not kind:
            raise StepError(f"{w}: net takes {', '.join(f'{x}=' for x in NET_KEYS)} or ok")
        ok = {"time": r"\d+(\.\d+)?(ms|s)", "percent": r"\d+(\.\d+)?%", "rate": r"\d+(\.\d+)?[kmg]bit"}[kind]
        if not re.fullmatch(ok, v) or kind == "percent" and float(v[:-1]) > 100:
            raise StepError(f"{w}: written like {dict(time='200ms', percent='5%', rate='1mbit')[kind]}")
        out[k] = v
    if not out:
        raise StepError("net: which settings? (delay=200ms, loss=5%, or ok to end them)")
    if "jitter" in out and "delay" not in out:
        raise StepError("net: jitter= varies a delay: give delay= too")
    return out


def one(text: str, count: int | dict) -> Step:
    words = text.split()
    verb, rest = words[0], words[1:]
    s = Step(verb, text)
    if verb in (*ACTS, *NETS, "ready"):
        if len(rest) != 1:
            raise StepError(f"{text}: written {verb} 2")
        s.nodes = nodes(rest[0], count)
    elif verb == "split":
        s.sides = [nodes(x, count) for x in rest]
        flat = [n for side in s.sides for n in side]
        if len(s.sides) < 2:
            raise StepError(f"{text}: written split 1 2,3 (the sides, two or more)")
        if len(flat) != len(set(flat)):
            raise StepError(f"{text}: a node is on two sides")
    elif verb == "heal":
        if rest:
            raise StepError(f"{text}: heal takes nothing (it ends the split)")
    elif verb == "net":
        if len(rest) < 2:
            raise StepError(f"{text}: written net 2 delay=200ms loss=5%, or net 2 ok")
        s.nodes, s.net = nodes(rest[0], count), net_settings(rest[1:])
    elif verb == "sleep":
        if len(rest) != 1:
            raise StepError(f"{text}: written sleep 3s")
        s.seconds = seconds(rest[0])
    elif verb == "exec":
        parts = text.split(None, 2)
        if len(parts) < 3:
            raise StepError(f"{text}: written exec 2 <command>")
        s.nodes, s.command = nodes(parts[1], count), parts[2]
    elif verb == "until":
        parts = text.split(None, 4)
        if len(parts) < 5 or parts[2] != "exec":
            raise StepError(f"{text}: written until 10s exec 2 <command>")
        s.seconds, s.nodes, s.command = seconds(parts[1]), nodes(parts[3], count), parts[4]
    else:
        raise StepError(f"{verb}: no such step ({', '.join(VERBS)})")
    return s


def parse(text: str, count: int | dict) -> list[Step]:
    """The steps of a text, for a group of `count` nodes, or a network's (nodes()). StepError says what's
    wrong."""
    return [one(t, count) for t in split(text)]
