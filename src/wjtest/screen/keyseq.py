"""Typing recipes over VNC: macOS's Setup Assistant can't be answered by a file, so wjtest types
it. A recipe is TOML, a list of steps:

    [[step]]
    name = "Hello"
    keys = "<settle 180><space>"

    [[step]]
    name = "Create a Computer Account"
    keys = "<change>{user}<tab><tab>{password}<tab>{password}<tab><tab><tab><space>"

`keys` is text typed as is (on a US keyboard) with tokens in angle brackets:

    <tab> <enter> <space> <esc> <backspace> <up> <down> <left> <right> <f1>..<f12>
    <s-tab> <cmd-space> <cmd-q> <ctrl-alt-x>    keys with modifiers (s shift, cmd, ctrl, alt)
    <click x y>                                 a left click at x,y (on the guest's screen)
    <wait 10>                                   10 seconds
    <change [timeout]>                          until the screen changes, then settles
    <settle [timeout]>                          until the screen stops changing
    <screen [timeout]>                          until the screen shows something (not blank)
    <lt>                                        a literal "<"

and {name} is replaced by the recipe's values (user, password, full_name). Every step's screen
is saved (<n>-<name>.png) when a directory is given, so a failed run shows where it went wrong.
"""

from __future__ import annotations

import re
import time
import tomllib
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from ..agent.image import Image, changed_fraction

TOKEN = re.compile(r"<([^<>]+)>")
MODS = {"s": "shift", "shift": "shift", "cmd": "cmd", "ctrl": "ctrl", "alt": "alt", "opt": "alt", "option": "alt"}


class RecipeError(Exception):
    pass


@dataclass
class Step:
    name: str
    keys: str


def load(path: Path) -> list[Step]:
    data = tomllib.loads(path.read_text())
    steps = [Step(s.get("name") or f"step {i + 1}", s.get("keys", "")) for i, s in enumerate(data.get("step", []))]
    for s in steps:
        parse(s.keys)            # a malformed recipe fails before anything is typed
    return steps


def parse(keys: str) -> list[tuple]:
    """("text", s) | ("key", [mods..., key]) | ("click", (x, y)) | ("wait" | "change" | "settle" |
    "screen", seconds)."""
    out: list[tuple] = []
    pos = 0
    for m in TOKEN.finditer(keys):
        if m.start() > pos:
            out.append(("text", keys[pos:m.start()]))
        pos = m.end()
        tok = m.group(1).strip()
        word, _, arg = tok.partition(" ")
        if word in ("wait", "change", "settle", "screen"):
            try:
                n = float(arg) if arg else {"wait": 1, "change": 90, "settle": 60, "screen": 300}[word]
            except ValueError:
                raise RecipeError(f"<{tok}>: a number of seconds") from None
            out.append((word, n))
            continue
        if word == "click":
            try:
                x, y = (int(n) for n in arg.split())
            except ValueError:
                raise RecipeError(f"<{tok}>: <click x y>") from None
            out.append(("click", (x, y)))
            continue
        if word == "lt":
            out.append(("text", "<"))
            continue
        parts = tok.split("-")
        mods, key = parts[:-1], parts[-1]
        if any(p not in MODS for p in mods) or not key:
            raise RecipeError(f"<{tok}>: unknown modifier (s, cmd, ctrl, alt)")
        from .rfbclient import KEYSYMS
        if len(key) != 1 and key.lower() not in KEYSYMS:
            raise RecipeError(f"<{tok}>: unknown key (tab, enter, space, esc, up, f1…, or one character)")
        out.append(("key", [MODS[p] for p in mods] + [key]))
    if pos < len(keys):
        out.append(("text", keys[pos:]))
    return out


def fill(keys: str, values: dict[str, str]) -> str:
    for k, v in values.items():
        keys = keys.replace("{" + k + "}", v)
    return keys


def small(img: Image) -> Image:
    """A quarter-size copy: change detection needs no more, and costs a sixteenth."""
    w, h = img.width // 4, img.height // 4
    src = img.data
    out = bytearray(w * h * 3)
    for y in range(h):
        row = (y * 4) * img.width * 3
        for x in range(w):
            o = row + x * 12
            out[(y * w + x) * 3:(y * w + x) * 3 + 3] = src[o:o + 3]
    return Image(w, h, bytes(out))


class Runner:
    """Plays recipes into a screen (an rfbclient.RFB, or anything with screenshot/key/type)."""

    def __init__(self, screen, *, shots: Path | None = None, log: Callable[[str], None] = print,
                 still: float = 0.002, quiet_s: float = 3.0):
        self.v = screen
        self.shots = shots
        self.log = log
        self.still = still            # the fraction of pixels that may change on a settled screen
        self.quiet_s = quiet_s        # for this long
        self.last: Image | None = None
        if shots:
            shots.mkdir(parents=True, exist_ok=True)

    def grab(self) -> Image:
        return small(self.v.screenshot())

    def settle(self, timeout: float) -> bool:
        """Until the screen stops changing (still for quiet_s), at most `timeout` seconds."""
        t0 = time.time()
        prev = self.grab()
        since = time.time()
        while time.time() - t0 < timeout:
            time.sleep(0.7)
            cur = self.grab()
            if changed_fraction(prev, cur) > self.still:
                since = time.time()
            prev = cur
            if time.time() - since >= self.quiet_s:
                self.last = cur
                return True
        self.last = prev
        return False

    def screen(self, timeout: float) -> bool:
        """Until the screen shows something: not one flat colour (black while booting)."""
        t0 = time.time()
        while time.time() - t0 < timeout:
            if self.grab().stddev() > 8:
                return True
            time.sleep(2)
        return False

    def change(self, timeout: float) -> bool:
        """Until the screen differs from what it was after the last step, then settles."""
        t0 = time.time()
        base = self.last or self.grab()
        while time.time() - t0 < timeout:
            cur = self.grab()
            # 0.4% of the pixels: a page turning inside Setup Assistant's dialog changes little
            # more than its text.
            if changed_fraction(base, cur) > 0.004:
                return self.settle(max(10.0, timeout - (time.time() - t0)))
            time.sleep(1)
        return False

    def play(self, keys: str, values: dict[str, str] | None = None) -> None:
        # Values go into the text after parsing: a value is typed as it is, never read as tokens.
        for kind, arg in parse(keys):
            if kind == "text":
                arg = fill(arg, values or {})
            if kind in ("text", "key", "click"):
                # The screen before an input: what the next <change> waits to see change.
                self.last = self.grab()
            if kind == "text":
                self.v.type(arg)
            elif kind == "key":
                self.v.key(*arg)
            elif kind == "click":
                self.v.click(*arg)
            elif kind == "wait":
                time.sleep(arg)
            elif kind == "settle":
                if not self.settle(arg):
                    self.log(f"  the screen did not settle in {arg:.0f} s; going on")
            elif kind == "screen":
                if not self.screen(arg):
                    raise RecipeError(f"the screen stayed blank for {arg:.0f} s")
            elif kind == "change":
                if not self.change(arg):
                    raise RecipeError(f"the screen did not change in {arg:.0f} s")
            time.sleep(0.15)

    def run(self, steps: list[Step], values: dict[str, str], *, start: int = 0) -> None:
        for n, s in enumerate(steps[start:], start + 1):
            self.log(f"  {n:2}. {s.name}")
            keys = s.keys
            if n == start + 1 and start > 0:
                # Started at this step: its screen is already showing, nothing will change first.
                keys = re.sub(r"^<change[^>]*>", "", keys)
            try:
                self.play(keys, values)
            finally:
                if self.shots:
                    safe = re.sub(r"[^A-Za-z0-9]+", "-", s.name).strip("-").lower()
                    self.v.screenshot().save_png(str(self.shots / f"{n:02}-{safe}.png"))


def main(argv: list[str] | None = None) -> int:
    """python -m wjtest.screen.keyseq <vnc.sock> <recipe.toml> [--from N] [--shots DIR] [--keys K]
    [--set name=value]...: for writing recipes against a guest at the screen in question."""
    import argparse

    from .rfbclient import RFB
    ap = argparse.ArgumentParser(prog="python -m wjtest.screen.keyseq")
    ap.add_argument("sock")
    ap.add_argument("recipe", nargs="?")
    ap.add_argument("--from", dest="start", type=int, default=1)
    ap.add_argument("--to", type=int, default=0)
    ap.add_argument("--shots", type=Path)
    ap.add_argument("--keys", help="play these keys instead of a recipe")
    ap.add_argument("--shot", type=Path, help="save the screen and stop")
    ap.add_argument("--set", action="append", default=[])
    a = ap.parse_args(argv)
    values = {"user": "tester", "password": "tester", "full_name": "tester"}
    values.update(kv.split("=", 1) for kv in a.set)
    with RFB.connect_unix(a.sock) as v:
        r = Runner(v, shots=a.shots)
        if a.shot:
            v.screenshot().save_png(str(a.shot))
        elif a.keys:
            r.play(a.keys, values)
        else:
            steps = load(Path(a.recipe))
            r.run(steps[:a.to or len(steps)], values, start=a.start - 1)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
