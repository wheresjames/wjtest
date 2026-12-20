"""wjtest licenses: licences a toolset can't be installed without (licenses.py, defined in
recipes/licenses.toml), accepted once on this computer by its user ([licenses] in config.toml).
A run, lease or environment that first needs one asks for it in a terminal; this accepts one
ahead of time (a test machine being set up, say). Accepting is a person's: an AI agent is refused.

    wjtest licenses                   each one, and whether it's accepted here
    wjtest licenses accept <id>       accept it (after reading it: its link is shown)
    wjtest licenses withdraw <id>     no longer accepted: what's built stays, nothing new is
"""

from __future__ import annotations

from .. import agents, licenses, ui

USAGE = "wjtest licenses [list] | accept <id> | withdraw <id>"
STATES = {"accepted": "accepted", "outdated": "changed since", "": "not accepted"}


def command(argv: list[str]) -> int:
    sub = argv[0] if argv else "list"
    if sub == "list" and len(argv) <= 1:
        out = licenses.rows()
        ui.emit(out)
        for r in out:
            state = f"{STATES[r['state']]} {r['accepted']}".strip()
            print(f"{r['id']:<14} {state:<26} {r['label']}: {r['url']}")
        return 0
    if sub not in ("accept", "withdraw") or len(argv) != 2:
        ui.die(USAGE, code=ui.USAGE)
    lic = argv[1]
    if lic not in licenses.catalog():
        ui.die(f"no licence {lic} ({', '.join(licenses.catalog())})", code=ui.USAGE)
    x = licenses.get(lic)
    if sub == "accept":
        if who := agents.current():
            raise agents.NotAllowed(f"accepting {x['label']} is the user's to do, not an AI agent's "
                                    f"({who.split(':')[0]}): ask the user to run wjtest licenses accept {lic}")
        rec = licenses.accept(lic)
        ui.emit({"id": lic, **rec})
        print(f"{x['label']}: accepted on this computer ({x['url']})")
        return 0
    licenses.withdraw(lic)
    ui.emit({"id": lic, "accepted": ""})
    print(f"{x['label']}: no longer accepted here; environments built with it stay, no new ones are built")
    return 0
