"""Help for one command: its part of the whole list (cli.USAGE)."""

from __future__ import annotations

import re

SHORT = """\
usage: wjtest <command> [args]

Run something:
  run --on T -- '<command>'   run a command on a container, a VM or this host, with this folder's source
  run <name>                  a saved run            runs             what ran, and how it went
  test, check, deploy, task   a project's own tests  term --on T      a shell in a container
Use a VM:
  lease <machine>             a fresh VM             release <ref>    give it back
  lease ubuntu-24.04+gnome    a machine by what it is: a matching one (also --on)
  ssh, cp, open               work in it             leases           who has what
  shot, click, type, key      see and use a screen (VMs and containers)
  windows, wait               what's open on it; wait for it
Set up:
  machine add|list|remove     available VMs          container build|list|rm    container images
  env set|on|list             lists of tools         alias set|list   custom short names
  blueprint list              what they're made from
wjtest itself:
  doctor    what's installed  ui        the web UI   jobs             what's running
  agent-info                  a guide for AI agents, and what's on this computer

  wjtest help <command>       one command in full, e.g. wjtest help run
  wjtest help --all           every command
  --json                      on any command: one JSON object on stdout, the same shape each time
  --detach                    on a long command: in the background (wjtest wait <id>)
  --dry-run                   on a command that deletes: only say what it would delete
Exit status: 0 worked, 1 what it ran failed (run, ssh, task: the command's own), 2 wrong usage,
             70 wjtest couldn't do it, 75 busy (try later), 77 not allowed
"""

EXAMPLES = {
    "test": ["wjtest test", "wjtest test --all", "wjtest test --containers --watch", "wjtest test debian-13-xfce vm:windows-11 --only C1,C4"],
    "check": ["wjtest deploy debian-13/l-ab12cd", "wjtest check debian-13/l-ab12cd --only C1"],
    "run": ["wjtest run --on debian-13-xfce -- 'make test'", "wjtest --json run --on host --no-src -- 'uname -a'"],
    "lease": ["ref=$(wjtest lease debian-13)", "wjtest ssh $ref -- uname -a", "wjtest release $ref"],
    "shot": ["wjtest shot debian-13/l-ab12cd -o screen.png", "wjtest shot container:wjtest-xfce-1"],
    "click": ["wjtest click debian-13/l-ab12cd 640 400 --shot after.png", "wjtest click container:c1 300 200 --scroll down"],
    "type": ["wjtest type debian-13/l-ab12cd 'hello' --enter"],
    "wait": ["id=$(wjtest vm create debian-13 --detach)", "wjtest wait $id", "wjtest wait debian-13/l-ab12cd --window Save --shot s.png"],
    "windows": ["wjtest windows debian-13/l-ab12cd", "wjtest --json windows container:c1"],
    "elements": ["wjtest elements container:c1 --window Settings"],
    "find": ["wjtest find container:c1 Save", "wjtest click container:c1 --on Save --role button"],
    "compare": ["wjtest compare before.png after.png --out diff.png"],
    "key": ["wjtest key debian-13/l-ab12cd ctrl+s", "wjtest key container:c1 alt+f4"],
    "term": ["wjtest term --on debian-13-xfce -- make test", "wjtest term --on debian-13-xfce --desktop --keep -- true",
             "wjtest term --on pi -- uptime", "wjtest term --on debian-13-xfce/work --no-map --x11"],
    "env": ["wjtest env set build-tools cmake ninja --on debian-13-xfce"],
    "machine": ["wjtest machine add debian-13 --desktop xfce", "wjtest machine remove old --images --dry-run"],
    "vm": ["wjtest vm list --json", "wjtest vm rm old --dry-run", "wjtest vm port debian-13-xfce/work add 8000"],
    "network": ["wjtest network up shop", "wjtest group up db --network shop --on image:postgres:17 --port 5432",
                "wjtest term --on debian:13 --network shop", "wjtest network netdown shop/db", "wjtest network test shop"],
    "group": ["wjtest group up cluster --count 5", "wjtest group kill cluster/2", "wjtest group test cluster",
              "wjtest group up --on image:python:3.13-alpine --count 3 --port 7000 -- 'python3 app.py'"],
    "agent": ["wjtest agent status", "wjtest agent allow others --for 30m", "wjtest agent limits --vms 2 --hours 1"],
}


def entries(usage: str) -> list[tuple[str, str, list[str]]]:
    """(section, the entry's first line, all its lines)."""
    out: list[tuple[str, str, list[str]]] = []
    section = ""
    for line in usage.splitlines()[1:]:
        if not line.strip():
            continue
        if line.startswith("Environment:"):
            break
        if not line.startswith(" "):
            section = line
        elif re.match(r"  \S", line):
            out.append((section, line, [line]))
        elif out:
            out[-1][2].append(line)
    return out


def names(line: str) -> list[str]:
    """The commands an entry's first line is about: "shot <ref> ...", "storage | clean [--all]"."""
    head = re.split(r"\s{2,}", line.strip())[0]
    first = []
    for part in re.split(r"\s\|\s", re.sub(r"[<\[(].*?[>\])]", " ", head)):
        w = part.split()
        if w and re.fullmatch(r"[a-z][a-z-]*", w[0]):
            first.append(w[0])
    # "ssh <ref> ...       cp [-r] ..." : two commands on one line
    for w in re.findall(r"\s{3,}([a-z]+) \[", line.rstrip()):
        first.append(w)
    return first


def commands(usage: str) -> set[str]:
    """Every command's name (the first word of each entry)."""
    return {n for _, line, _ in entries(usage) for n in names(line)[:1]} | {
        "clean", "job", "cancel", "cp", "runs", "click", "type", "key", "windows", "wait", "help", "version", "service", "extend"}


def help_for(usage: str, argv: list[str]) -> str:
    """One command's help ("" for no such command); narrowed by its second word when that says."""
    cmd = argv[0]
    cmd = {"aliases": "alias", "containers": "container", "vms": "vm", "machines": "machine", "envs": "env"}.get(cmd, cmd)
    hits = [(sec, line, lines) for sec, line, lines in entries(usage)
            if cmd in names(line) or re.search(rf"(^|[|\s]){re.escape(cmd)}( |$)", re.split(r"\s{{2,}}", line.strip())[0])
            and names(line)[:1] == [cmd]]
    if not hits and cmd in commands(usage):
        hits = [h for h in entries(usage) if re.search(rf"\b{re.escape(cmd)}\b", h[1])]
    # Its own entries, when it has them: not another command's subcommand of the same name
    # (`physical list | test <name>` isn't wjtest test).
    hits = [h for h in hits if names(h[1])[:1] == [cmd]] or hits
    if len(argv) > 1 and not argv[1].startswith("-"):
        narrowed = [h for h in hits if re.search(rf"[\s|]{re.escape(argv[1])}([\s|\[<]|$)", h[1])]
        hits = narrowed or hits
    if not hits:
        return ""
    out = [f"wjtest {cmd}:" if len(hits) > 1 else "usage: wjtest"]
    for _, _, lines in hits:
        out += lines
    if ex := EXAMPLES.get(cmd):
        out += ["", "examples:", *[f"  {x}" for x in ex]]
    out += ["", "--json: the result as one JSON object on stdout. Every command: wjtest help --all"]
    return "\n".join(out) + "\n"
