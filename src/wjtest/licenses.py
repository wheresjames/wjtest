"""Licences a toolset can't be installed without (its `accept` in toolsets.toml), defined in
recipes/licenses.toml: label, url, summary and the terms' version. A person accepts one once on
this computer, kept in config.toml's [licenses] as { version, accepted }; an AI agent never may.

    state(id)        "accepted", "outdated" (an earlier version of its terms was accepted), or ""
    need(ids, what)  before a layer with them is built: a person in a terminal is asked; anyone
                     else is refused (Needed) with how to accept it. An outdated one only warns:
                     changed terms never stop a build that worked before.

A record of a plain date ("2026-12-16") is version "1"'s.

A run this computer does for a computer with control of it (--on <node>/host there) may bring
that computer's acceptances (GRANTED, while it runs: never written to config.toml), unless this
computer's [node] licences_from_others is off. One accepted here comes first.
"""

from __future__ import annotations

import datetime
import functools
import sys
import threading
import tomllib
from pathlib import Path

from . import config, ui

FILE = Path(__file__).parent / "recipes" / "licenses.toml"
FIRST = "1"                     # the version of a record that names none
# False where no one at this computer can answer, whatever the terminal: a run this computer does
# for another one (run/nodehost.py), whose terminal is that computer's, maybe an AI agent's.
ASKING = True
# Acceptances of another computer's, for a run done here for it: {id: {version, accepted, from}}.
GRANTED: dict[str, dict] = {}
_warned: set[str] = set()        # outdated ones said already (once a command)


class Needed(ValueError):
    """Licences not accepted here, by their ids: what stops a build of what needs them."""

    def __init__(self, ids: list[str]):
        self.ids = list(ids)
        super().__init__("; ".join(refusal_text(x) for x in self.ids))


@functools.cache
def catalog() -> dict[str, dict]:
    """Every licence, by id: {label, url, summary, version}."""
    data = tomllib.loads(FILE.read_text())
    return {k: {"label": str(v.get("label") or k), "url": str(v.get("url") or ""),
                "summary": str(v.get("summary") or ""), "version": str(v.get("version") or FIRST)}
            for k, v in data.items() if isinstance(v, dict)}


def get(lic: str) -> dict:
    return catalog().get(lic) or {"label": lic, "url": "", "summary": "", "version": FIRST}


def own(lic: str) -> dict:
    """Its record in this computer's own config.toml: {version, accepted} ({} when there's none)."""
    v = config.settings("licenses").get(lic)
    if isinstance(v, dict) and v.get("accepted"):
        return {"version": str(v.get("version") or FIRST), "accepted": str(v["accepted"])}
    if isinstance(v, str) and v:
        return {"version": FIRST, "accepted": v}
    return {}


def record(lic: str) -> dict:
    """The acceptance that applies: this computer's own, else one a run brought (GRANTED, with
    "from": the computer it's from). {} when there's none."""
    if r := own(lic):
        return r
    g = GRANTED.get(lic)
    if isinstance(g, dict) and g.get("accepted"):
        return {"version": str(g.get("version") or FIRST), "accepted": str(g["accepted"]), "from": str(g.get("from") or "")}
    return {}


def accepted_how(lic: str) -> str:
    """Whose acceptance a build used: "here, <date>", or "on <computer>, <date>"."""
    r = record(lic)
    if not r:
        return ""
    return f"on {r['from']}, {r['accepted']}" if r.get("from") else f"here, {r['accepted']}"


def to_send(ids: list[str]) -> dict[str, dict]:
    """This computer's own acceptances of these, for a run on another computer: {id: {version, accepted}}."""
    return {lic: {"version": r["version"], "accepted": r["accepted"]} for lic in dict.fromkeys(ids) if (r := own(lic))}


def state(lic: str) -> str:
    r = record(lic)
    if not r:
        return ""
    return "accepted" if r["version"] == get(lic)["version"] else "outdated"


def rows() -> list[dict]:
    """Each licence with its state here: what `wjtest licenses` and the UI list."""
    return [{"id": k, **v, "state": state(k), "accepted": record(k).get("accepted", ""),
             "accepted_version": record(k).get("version", "")} for k, v in catalog().items()]


def accept(lic: str) -> dict:
    """Accepted here, at its current version: the record written. The caller has made sure a
    person asked for it (cli/licensecmds.py, the UI's endpoint)."""
    if lic not in catalog():
        raise KeyError(lic)
    rec = {"version": get(lic)["version"], "accepted": datetime.date.today().isoformat()}
    config.set_setting("licenses", lic, rec)
    return rec


def withdraw(lic: str) -> None:
    config.set_setting("licenses", lic, None)


# ---- before a build -------------------------------------------------------------------------------

def refusal_text(lic: str) -> str:
    """Why a build stopped for it. The UI finds this sentence in a failed job's or run's log
    (ui/app/licences.js licencesIn) to offer Review licence…: keep the two the same."""
    x = get(lic)
    return (f"{x['label']} isn't accepted on this computer: read it ({x['url']}), then accept it with "
            f"wjtest licenses accept {lic} (or in the UI: Settings › Licences)")


def outdated_text(lic: str) -> str:
    x = get(lic)
    return (f"{x['label']} has changed since it was accepted here: read it again ({x['url']}) and accept it "
            f"with wjtest licenses accept {lic}; until then wjtest goes on using it")


def can_ask() -> bool:
    """A person at this terminal, who can answer: stdin and stderr a terminal, no AI agent,
    no --json, and the main thread (a run's targets build in threads of their own); never in a
    run for another computer (ASKING)."""
    from . import agents
    if not ASKING:
        return False
    try:
        tty = sys.stdin.isatty() and sys.stderr.isatty()
    except (AttributeError, ValueError):
        return False
    return tty and not ui.JSON and not agents.current() and threading.current_thread() is threading.main_thread()


def ask(lic: str) -> bool:
    """The licence shown, and the person asked whether they accept it (No unless they say so)."""
    x = get(lic)
    print(f"\n{x['label']}\n  {x['summary']}\n  Read it: {x['url']}", file=sys.stderr)
    try:
        yes = input("Accept it on this computer? [y/N] ").strip().lower() in ("y", "yes")
    except EOFError:
        yes = False
    if yes:
        accept(lic)
        ui.log(f"{x['label']}: accepted on this computer")
    return yes


def ask_ahead(ids: list[str]) -> None:
    """Before a run starts: a person at the terminal asked for what it may need, so no target
    stops for it halfway. Never refuses: a layer built already is used without it, and what
    has to be built stops at need()."""
    if can_ask():
        for lic in dict.fromkeys(ids):
            if not state(lic):
                ask(lic)


def need(ids: list[str]) -> None:
    """Before what needs these licences is built: each accepted, or asked for, or Needed. An
    outdated one is warned about and goes on."""
    missing = []
    for lic in dict.fromkeys(ids):
        st = state(lic)
        if st == "outdated":
            if lic not in _warned:
                _warned.add(lic)
                ui.warn(outdated_text(lic))
        elif not st:
            missing.append(lic)
    if missing and can_ask():
        missing = [x for x in missing if not ask(x)]
    if missing:
        raise Needed(missing)
