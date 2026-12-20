"""The password of `tester`, the account wjtest signs in as on its VMs.

The base of every image is built with "tester" (macOS types it into Setup Assistant; cloud-init,
bootstrap.sh and the Windows answer file set it). The setup layer then sets the password this
resolves to, so changing it means building the setup layer again (minutes), not the base:

1. the machine's own choice (Machine › Sign-in), else
2. this computer's (Settings › Policies › Machines' password: [guests] password), else
3. "tester".

Choices: "default" (tester), "own" (a password given here), "random" (one per machine, made
once and kept). The passwords themselves are in <config>/guest-passwords.toml (0600), never in
config.toml or a machine's definition. A machine's setup layer records the one it got
(<image>/password, 0600), so the machine page shows what the running machine has.

It keeps people at the screen or on the network out; anyone who can run wjtest can still log in,
with wjtest's SSH key. Containers have no password; physical machines are the user's own.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import tomllib
from pathlib import Path

from .. import config, ui, util

USER = "tester"
DEFAULT = "tester"
MODES = ("default", "own", "random")
MACHINE_MODES = ("computer", *MODES)          # "computer": as this computer's setting says


def path() -> Path:
    return config.config_dir() / "guest-passwords.toml"


def load() -> dict:
    f = path()
    if not f.exists():
        return {}
    try:
        return tomllib.loads(f.read_text())
    except (OSError, tomllib.TOMLDecodeError) as e:
        ui.die(f"{f}: {e}")


def _dumps(d: dict) -> str:
    """The file as TOML: salt and own, [machine.<name>] each, [random]."""
    import json
    q = json.dumps                                  # a TOML basic string is a JSON string

    def key(k: str) -> str:
        return k if re.fullmatch(r"[A-Za-z0-9_-]+", k) else q(k)
    out = ["# The password of tester on this computer's VMs (wjtest). 0600."]
    out += [f"{k} = {q(str(d[k]))}" for k in ("salt", "own") if d.get(k)]
    for name, m in sorted((d.get("machine") or {}).items()):
        out += ["", f"[machine.{key(name)}]"] + [f"{k} = {q(str(v))}" for k, v in m.items()]
    if d.get("random"):
        out += ["", "[random]"] + [f"{key(n)} = {q(str(v))}" for n, v in sorted(d["random"].items())]
    return "\n".join(out) + "\n"


def _save(d: dict) -> None:
    f = path()
    f.parent.mkdir(parents=True, exist_ok=True)
    util.write_private(f, _dumps(d))


def node_mode() -> str:
    m = config.settings("guests").get("password")
    return m if m in MODES else "default"


def machine_mode(name: str) -> str:
    m = (load().get("machine", {}).get(name) or {}).get("mode")
    return m if m in MODES else "computer"


def random_password() -> str:
    """Three groups of four, with an upper- and lower-case letter, a digit and a dash: Windows
    Server's complexity rules, and easy to type from the screen."""
    abc = "abcdefghijkmnpqrstuvwxyz"
    groups = ["".join(secrets.choice(abc + "23456789") for _ in range(4)) for _ in range(3)]
    groups[0] = secrets.choice(abc.upper().replace("O", "").replace("I", "")) + groups[0][1:]
    groups[1] = groups[1][:3] + secrets.choice("23456789")
    return "-".join(groups)


def check(pw: str) -> str:
    """A password every OS takes from wjtest: ValueError says why not."""
    if not pw:
        raise ValueError("a password can't be empty: automatic login needs one")
    if len(pw) > 64:
        raise ValueError("at most 64 characters")
    if re.search(r"[\x00-\x1f\x7f]", pw):
        raise ValueError("no control characters or line breaks")
    if pw != pw.strip():
        raise ValueError("no spaces at its start or end")
    return pw


def resolve(name: str) -> tuple[str, str]:
    """(password, where it comes from: "machine" | "computer" | "default") for a machine; a
    random one is made on first use and kept."""
    d = load()
    own = (d.get("machine", {}).get(name) or {})
    mode, source = (own.get("mode"), "machine") if own.get("mode") in MODES else (node_mode(), "computer")
    if mode == "own":
        pw = own.get("password") if source == "machine" else d.get("own")
        if pw:
            return str(pw), source
        mode = "default"                                   # chosen but never given: tester
    if mode == "random":
        pw = d.get("random", {}).get(name)
        if not pw:
            pw = random_password()
            d.setdefault("random", {})[name] = pw
            _save(d)
        return str(pw), source
    return DEFAULT, "default" if source == "computer" else "machine"


def password(name: str) -> str:
    return resolve(name)[0]


def stamp(name: str) -> str:
    """What the setup layer's hash gets for the password: nothing for tester (setup layers
    built before stay current), else a keyed hash (the password itself isn't recoverable from
    the hash wjtest shows and records)."""
    pw = password(name)
    if pw == DEFAULT:
        return ""
    d = load()
    if not d.get("salt"):
        d["salt"] = secrets.token_hex(16)
        _save(d)
    return "PASSWORD=" + hmac.new(d["salt"].encode(), pw.encode(), hashlib.sha256).hexdigest()[:16] + "\n"


def set_node(mode: str, pw: str | None = None) -> None:
    """This computer's choice ([guests] password), and its own password when "own"."""
    if mode not in MODES:
        raise ValueError("one of " + ", ".join(MODES))
    d = load()
    if mode == "own":
        if pw is not None:
            d["own"] = check(pw)
        elif not d.get("own"):
            raise ValueError("give the password")
        _save(d)
    config.set_setting("guests", "password", None if mode == "default" else mode)


def set_machine(name: str, mode: str, pw: str | None = None) -> None:
    """One machine's choice; "computer" removes it. "random" makes a new one each time it's chosen."""
    if mode not in MACHINE_MODES:
        raise ValueError("one of " + ", ".join(MACHINE_MODES))
    d = load()
    ms = d.setdefault("machine", {})
    if mode == "computer":
        ms.pop(name, None)
    elif mode == "own":
        old = ms.get(name) or {}
        pw = check(pw) if pw is not None else old.get("password")
        if not pw:
            raise ValueError("give the password")
        ms[name] = {"mode": "own", "password": pw}
    else:
        ms[name] = {"mode": mode}
        if mode == "random":
            d.setdefault("random", {})[name] = random_password()
    _save(d)


def forget(name: str) -> None:
    """A machine removed: its choice and random password go."""
    d = load()
    if name in d.get("machine", {}) or name in d.get("random", {}):
        d.get("machine", {}).pop(name, None)
        d.get("random", {}).pop(name, None)
        _save(d)


def record(image: Path, pw: str) -> None:
    """The password a setup layer set, kept with the image (what its machines have)."""
    util.write_private(image / "password", pw + "\n")


def recorded(image: Path | None) -> str | None:
    try:
        return (image / "password").read_text().rstrip("\n") if image else None
    except OSError:
        return DEFAULT if image and (image / "image.json").exists() else None
