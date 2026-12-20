"""Real Android phones and tablets plugged into a computer, as wjtest's devices there.

A phone is joined once (wjtest android add NAME SERIAL, or Physical › Add device): its record in
state/android/phones/<serial>.json (name, what it is, who added it, its settings). wjtest's own adb
talks to it (an installed environment's, on wjtest's adb server's port, with wjtest's key: the
one the phone is asked to allow), never the computer's adb. Then it is a device like an
emulator running here: host/<name> (or host/<serial>) for wjtest android, deploy and check, and
android@host/<name> in [targets].

A phone on the network (wireless debugging, or adb tcpip) is joined by its address, HOST:PORT:
wjtest's adb connects to it (adb connect) when it's added and whenever it isn't connected. Wireless
debugging asks for this computer to be paired first, once (pair: its pairing code).

A phone isn't started or stopped, and isn't a fresh device each time: a run holds it
(hold/release, one at a time, the others waiting), keeps its screen on meanwhile (awake) and
after it removes the apps the run installed (tidy) and goes back to the home screen. Nothing
else on the phone is touched.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import time
from pathlib import Path

from .. import config, ui, util

NAME_RE = re.compile(r"^[a-z][a-z0-9-]{0,31}$")
SERIAL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,63}$")
NETWORK_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.-]*:\d{1,5}$")   # HOST:PORT: a phone adb reaches over the network
ADB = "opt/android-sdk/platform-tools/adb"      # in an environment's prefix
HOLD_WAIT_S = 6 * 3600                            # a run waits this long for a phone another holds

# adb's states, as health says them: (state, why).
ADB_STATES = {
    "unauthorized": ("unauthorized", "not allowed yet: unlock the phone and tap Allow on its \"Allow USB debugging?\" "
                                     "prompt (tick Always allow); unplug and plug it in again for a new prompt"),
    "offline": ("offline", "adb sees it but it isn't answering: unplug it and plug it in again"),
    "no permissions": ("no-permission", "this computer's account can't open the USB device: a udev rule for "
                                        "Android devices (the android-udev-rules package, or the plugdev group)"),
    "authorizing": ("unauthorized", "being allowed: tap Allow on the phone"),
    "connecting": ("offline", "connecting"),
}


def folder(layout: config.Layout | None = None) -> Path:
    return (layout or config.Layout()).state / "android" / "phones"


def _file(serial: str, layout: config.Layout | None) -> Path:
    if not SERIAL_RE.match(serial or ""):
        raise ValueError(f"{serial!r}: not a device serial")
    return folder(layout) / f"{serial.replace(':', '_')}.json"


def joined(layout: config.Layout | None = None) -> list[dict]:
    """The phones joined to this computer, by name: their records {serial, name, model, api,
    release, added, added_by, env, awake, tidy}."""
    d = folder(layout)
    out = []
    for f in sorted(d.glob("*.json")) if d.is_dir() else []:
        with contextlib.suppress(OSError, ValueError):
            rec = json.loads(f.read_text())
            if rec.get("serial") and rec.get("name"):
                out.append(rec)
    return sorted(out, key=lambda r: r["name"])


def find(which: str, layout: config.Layout | None = None) -> dict | None:
    """A joined phone by its name or its serial."""
    return next((r for r in joined(layout) if which in (r["name"], r["serial"])), None)


def _save(rec: dict, layout: config.Layout | None) -> None:
    f = _file(rec["serial"], layout)
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_suffix(".tmp")
    tmp.write_text(json.dumps(rec, indent=1))
    tmp.replace(f)


# ---- adb, wjtest's ---------------------------------------------------------------------------------

def adb_env(layout: config.Layout | None = None, prefer: str = ""):
    """An installed environment with Android's platform tools (adb), for wjtest's adb here:
    prefer's when it has them, else an Android version's (android-emulator), else any. ui.Fatal
    without one."""
    from .. import hostenvs
    from . import android
    layout = layout or config.Layout()
    root = hostenvs.root(layout)
    names = [prefer] if prefer else []
    names += list(android.installed_apis(layout).values())
    names += sorted(p.name for p in root.iterdir() if p.is_dir()) if root.is_dir() else []
    for name in dict.fromkeys(n for n in names if n):
        he = hostenvs.HostEnv(name, root / name)
        if he.complete and (he.prefix / ADB).is_file():
            return he
    raise ui.Fatal("Android's tools (adb) aren't installed on this computer: install an Android version first "
                   "(Physical › Add environment…, Android), then add the phone")


def host(layout: config.Layout | None = None, serial: str = "", env: str = ""):
    """android.LocalHost for wjtest's adb here (serial: a phone's, its commands for it)."""
    from . import android
    layout = layout or config.Layout()
    return android.LocalHost(adb_env(layout, env), layout, serial=serial)


def seen(layout: config.Layout | None = None) -> list[dict]:
    """What wjtest's adb sees plugged in here, emulators left out: [{serial, adb (its state:
    device, unauthorized, offline, no permissions), usb, model, product, joined (the name it
    has here, "" for none)}]. Starts wjtest's adb server when it isn't running."""
    h = host(layout)
    r = h.run("adb start-server >/dev/null 2>&1; adb devices -l", timeout=60)
    names = {p["serial"]: p["name"] for p in joined(layout)}
    return [{**d, "joined": names.get(d["serial"], "")} for d in parse_devices((r.stdout or b"").decode(errors="replace"))]


def on_network(serial: str) -> bool:
    return bool(NETWORK_RE.match(serial or ""))


RECONNECT_S = 60                  # a phone on the network that didn't answer is asked again after this
_unreached: dict[str, tuple[float, str]] = {}      # serial: (when it didn't, why)


def connect(serial: str, layout: config.Layout | None = None, timeout: float = 30) -> str:
    """wjtest's adb connected to a phone on the network (HOST:PORT): "" when it is, else why not."""
    if not on_network(serial):
        return f"{serial}: not HOST:PORT"
    r = host(layout).run(f"adb start-server >/dev/null 2>&1; adb connect {_q(serial)}", timeout=timeout)
    said = ((r.stdout or b"") + (r.stderr or b"")).decode(errors="replace").strip()
    if r.returncode == 0 and re.search(r"\b(connected to|already connected)\b", said):
        return ""
    return said.splitlines()[-1][:200] if said else "no answer"


def pair(address: str, code: str, layout: config.Layout | None = None) -> str:
    """wjtest's adb paired with a phone's wireless debugging (its "Pair device with pairing code":
    HOST:PORT and a six-digit code), so it may connect: "" when paired, else why not."""
    if not on_network(address):
        return f"{address}: not HOST:PORT"
    if not re.fullmatch(r"\d{6}", code or ""):
        return "the pairing code is six digits"
    r = host(layout).run(f"adb start-server >/dev/null 2>&1; adb pair {_q(address)} {_q(code)}", timeout=30)
    said = ((r.stdout or b"") + (r.stderr or b"")).decode(errors="replace").strip()
    if r.returncode == 0 and "Successfully paired" in said:
        return ""
    return said.splitlines()[-1][:200] if said else "no answer"


def disconnect(serial: str, layout: config.Layout | None = None) -> None:
    if on_network(serial):
        with contextlib.suppress(ui.Fatal, OSError):
            host(layout).run(f"adb disconnect {_q(serial)}", timeout=15)


def parse_devices(text: str) -> list[dict]:
    """`adb devices -l`'s devices, emulators left out."""
    out = []
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith(("List of devices", "*", "adb ")):
            continue
        m = re.match(r"^(\S+)\s+(no permissions|unauthorized|offline|device|authorizing|connecting|bootloader|recovery|sideload|host)\b(.*)$", line)
        if not m or m.group(1).startswith("emulator-"):
            continue
        extra = dict(re.findall(r"(\w+):(\S+)", m.group(3)))
        out.append({"serial": m.group(1), "adb": m.group(2), "usb": extra.get("usb", ""),
                    "model": extra.get("model", "").replace("_", " "), "product": extra.get("product", "")})
    return out


# ---- what it is and how it is ----------------------------------------------------------------------

PROBE = ("getprop ro.product.manufacturer; getprop ro.product.model; getprop ro.build.version.release; "
         "getprop ro.build.version.sdk; echo ==; dumpsys battery 2>/dev/null; echo ==; "
         "dumpsys power 2>/dev/null | grep -m1 -E 'mWakefulness='; echo ==; "
         "dumpsys window 2>/dev/null | grep -iE 'mDreamingLockscreen=|isKeyguardShowing=|mShowingLockscreen=|"
         "KeyguardShowing=|mKeyguardShowing=|keyguardShowing=' | head -n 8")


def parse_probe(text: str) -> dict:
    """PROBE's answer: {make, model, release, api, battery, charging, screen_on, locked}."""
    parts = (text.replace("\r", "") + "\n==\n==\n==").split("==")
    head = [x.strip() for x in parts[0].strip().splitlines()] + ["", "", "", ""]
    out: dict = {"make": head[0], "model": head[1], "release": head[2],
                 "api": int(head[3]) if head[3].isdigit() else 0}
    bat = parts[1]
    if m := re.search(r"^\s*level:\s*(\d+)", bat, re.M):
        out["battery"] = int(m.group(1))
    out["charging"] = bool(re.search(r"^\s*(AC|USB|Wireless|Dock) powered:\s*true", bat, re.M | re.I))
    if m := re.search(r"mWakefulness=(\w+)", parts[2]):
        out["screen_on"] = m.group(1).lower() == "awake"
    lock = parts[3]
    if re.search(r"(?i)(keyguardshowing|mshowinglockscreen|mdreaminglockscreen|iskeyguardshowing)=true", lock):
        out["locked"] = True
    elif re.search(r"(?i)=false", lock):
        out["locked"] = False
    return out


def health(rec: dict, layout: config.Layout | None = None, adb_seen: list[dict] | None = None) -> dict:
    """How a joined phone is now: {state, why, ...parse_probe's}. state: ready, unplugged,
    unauthorized, offline, no-permission, no-tools (no environment with adb here), locked
    (ready, but its screen is locked: a run can't use it until it's unlocked)."""
    layout = layout or config.Layout()
    try:
        adb_seen = seen(layout) if adb_seen is None else adb_seen
    except ui.Fatal as e:
        return {"state": "no-tools", "why": str(e)}
    d = next((x for x in adb_seen if x["serial"] == rec["serial"]), None)
    if (d is None or d["adb"] == "offline") and on_network(rec["serial"]):
        # Connected again, but not on every look while it doesn't answer (a phone that's off
        # would hold up each listing for adb's timeout): once a minute, its last reason meanwhile.
        at, why = _unreached.get(rec["serial"], (0.0, ""))
        if time.time() - at >= RECONNECT_S:
            why = connect(rec["serial"], layout, timeout=10)
            _unreached.pop(rec["serial"], None)
            if why:
                _unreached[rec["serial"]] = (time.time(), why)
        if why:
            return {"state": "unplugged", "why": f"not reachable at {rec['serial']} ({why}): on the same network, "
                                                 "with wireless debugging on (and this computer paired)?"}
        d = next((x for x in seen(layout) if x["serial"] == rec["serial"]), None)
    if d is None:
        if others := other_adb_servers():
            o = others[0]
            return {"state": "taken", "why": f"another adb server on this computer may hold it (process {o['pid']}, "
                                             f"{o['user']}'s: {o['args'][:80]}): stop it (adb kill-server, as that "
                                             "user), and wjtest's adb takes the phone"}
        return {"state": "unplugged", "why": "not plugged in (or USB debugging is off on it)"}
    if d["adb"] != "device":
        state, why = ADB_STATES.get(d["adb"], ("offline", f"adb says {d['adb']}"))
        return {"state": state, "why": why}
    r = host(layout, rec["serial"], rec.get("env", "")).run(f"adb -s {rec['serial']} shell {_q(PROBE)}", timeout=30)
    if r.returncode != 0:
        return {"state": "offline", "why": "it didn't answer: " + (r.stderr or b"").decode(errors="replace").strip()[-200:]}
    got = parse_probe((r.stdout or b"").decode(errors="replace"))
    if got.get("locked"):
        return {**got, "state": "locked", "why": "its screen is locked: a run wakes it and swipes a lock screen away, "
                                                 "but can't enter a PIN or a pattern (a test phone is best without one)"}
    return {**got, "state": "ready", "why": ""}


def other_adb_servers() -> list[dict]:
    """adb servers running on this computer other than wjtest's (its port: hostenvs.adb_port()),
    [{pid, user, args}]: one of them holds a USB phone wjtest's adb then doesn't see."""
    import subprocess
    from .. import hostenvs
    try:
        r = subprocess.run(["ps", "-A", "-o", "pid=,user=,args="], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return []
    return parse_ps(r.stdout, hostenvs.adb_port())


def parse_ps(text: str, ours: int) -> list[dict]:
    out = []
    for line in text.splitlines():
        parts = line.split(None, 2)
        if len(parts) < 3:
            continue
        pid, user, args = parts
        exe = Path(args.split(" ", 1)[0]).name
        if exe == "adb" and " server" in args and f"tcp:{ours}" not in args:
            out.append({"pid": int(pid) if pid.isdigit() else 0, "user": user, "args": args})
    return out


def _q(s: str) -> str:
    import shlex
    return shlex.quote(s)


def device_spec(rec: dict) -> str:
    """The phone as wjtest names a device: android-<its API level>, android when not known."""
    return f"android-{rec['api']}" if rec.get("api") else "android"


# ---- joining -----------------------------------------------------------------------------------------

def add(serial: str, name: str, by: str, layout: config.Layout | None = None, *, awake: bool = True,
        tidy: bool = True, wait_s: float = 0) -> dict:
    """The phone of that serial joined as name. Refused (ValueError) for a name or serial taken,
    a name that isn't one, or a phone wjtest's adb doesn't see; wait_s: how long to wait for it
    to be allowed (its prompt) before saying it isn't (0: not at all). Its record."""
    layout = layout or config.Layout()
    if not NAME_RE.match(name or "") or name.startswith("emulator-") or name == "host":
        raise ValueError(f"{name!r}: a name is lowercase letters, digits and dashes, a letter first (galaxy, pixel-7)")
    if not SERIAL_RE.match(serial or ""):
        raise ValueError(f"{serial!r}: not a device serial (wjtest android seen)")
    for p in joined(layout):
        if p["name"] == name:
            raise ValueError(f"the name {name} is the phone {p['serial']}'s")
        if p["serial"] == serial:
            raise ValueError(f"{serial} is joined already, as {p['name']}")
    if on_network(serial) and (why := connect(serial, layout)):
        raise ValueError(f"{serial}: adb can't connect to it ({why}): on the same network, with wireless debugging on?")
    until = time.time() + wait_s
    while True:
        d = next((x for x in seen(layout) if x["serial"] == serial), None)
        if d is None:
            raise ValueError(f"wjtest's adb doesn't see {serial} here: plugged in, with USB debugging on? (wjtest android seen)")
        if d["adb"] == "device" or time.time() >= until:
            break
        time.sleep(1)
    he = adb_env(layout)
    rec = {"serial": serial, "name": name, "model": d.get("model", ""), "added": time.time(), "added_by": by,
           "env": he.name, "awake": bool(awake), "tidy": bool(tidy)}
    if d["adb"] == "device":
        rec.update(_what(rec, layout))
    _save(rec, layout)
    return rec


def _what(rec: dict, layout: config.Layout) -> dict:
    """What the phone says it is (make, model, Android version), for its record."""
    with contextlib.suppress(ui.Fatal, OSError):
        r = host(layout, rec["serial"], rec.get("env", "")).run(f"adb -s {rec['serial']} shell {_q(PROBE)}", timeout=30)
        if r.returncode == 0:
            got = parse_probe((r.stdout or b"").decode(errors="replace"))
            return {k: got[k] for k in ("make", "model", "release", "api") if got.get(k)}
    return {}


def refresh(rec: dict, h: dict, layout: config.Layout | None = None) -> dict:
    """The record with what its health found (a phone allowed after it was added, or updated)."""
    new = {k: h[k] for k in ("make", "model", "release", "api") if h.get(k)}
    if any(rec.get(k) != v for k, v in new.items()):
        rec = {**rec, **new}
        _save(rec, layout)
    return rec


def update(which: str, layout: config.Layout | None = None, **settings) -> dict:
    """A joined phone's settings changed (name, awake, tidy). ValueError: none so, or a bad name."""
    rec = find(which, layout)
    if rec is None:
        raise ValueError(f"no phone {which} here (wjtest android list)")
    if "name" in settings and settings["name"] != rec["name"]:
        n = settings["name"]
        if not NAME_RE.match(n or "") or n.startswith("emulator-") or n == "host":
            raise ValueError(f"{n!r}: a name is lowercase letters, digits and dashes, a letter first")
        if find(n, layout):
            raise ValueError(f"the name {n} is taken")
    rec = {**rec, **{k: v for k, v in settings.items() if k in ("name", "awake", "tidy")}}
    _save(rec, layout)
    return rec


def remove(which: str, layout: config.Layout | None = None) -> dict:
    """A phone forgotten here (the phone itself left as it is; one on the network disconnected).
    ValueError: none so, or held."""
    rec = find(which, layout)
    if rec is None:
        raise ValueError(f"no phone {which} here (wjtest android list)")
    if (h := holder(rec["serial"], layout)):
        raise ValueError(f"{rec['name']} is in use ({h['holder']}): remove it when that's done")
    _file(rec["serial"], layout).unlink(missing_ok=True)
    _hold_file(rec["serial"], layout).unlink(missing_ok=True)
    disconnect(rec["serial"], layout)
    return rec


# ---- holding it for a run ------------------------------------------------------------------------------

def _hold_file(serial: str, layout: config.Layout | None) -> Path:
    return folder(layout) / f"{serial.replace(':', '_')}.hold"


def _alive(pid) -> bool:
    try:
        os.kill(int(pid), 0)
        return True
    except (OSError, ValueError, TypeError):
        return False


def holder(serial: str, layout: config.Layout | None = None) -> dict | None:
    """Who holds the phone now: {holder, pid, since, label}; None when it's free (a hold whose
    process ended is no one's)."""
    try:
        h = json.loads(_hold_file(serial, layout).read_text())
    except (OSError, ValueError):
        return None
    return h if _alive(h.get("pid")) else None


def hold(serial: str, who: str, pid: int, layout: config.Layout | None = None, *, label: str = "",
         wait_s: float = HOLD_WAIT_S, say=None) -> dict:
    """The phone held for process pid (one run at a time: another's hold waited for, up to wait_s;
    ui.Fatal after). Its screen woken and kept on while held (awake), the lock screen dismissed
    when it has no PIN; the apps on it noted, for release's tidy. say(text): a line while it
    waits. The hold. With the daemon running here, the hold is a lease's too (its queue, the
    Activity listing: mobile/devleases.py), ended when pid ends or the phone is let go."""
    from . import devleases
    layout = layout or config.Layout()
    rec = find(serial, layout)
    if rec is None:
        raise ui.Fatal(f"no phone {serial} here (wjtest android list)")
    serial = rec["serial"]
    f = _hold_file(serial, layout)
    f.parent.mkdir(parents=True, exist_ok=True)
    until, told = time.time() + wait_s, ""
    lease = devleases.ask(layout, f"device:phone/{serial}", pid=pid, label=label or who, say=say, wait_s=wait_s)
    while True:
        with util.lock_file(f.with_suffix(".lock"), wait_s=30):
            now = holder(serial, layout)
            if now is None or int(now.get("pid", 0)) == pid:
                h = {"holder": who, "pid": pid, "since": time.time(), "label": label, "lease": lease,
                     "packages": sorted(_packages(rec, layout)) if rec.get("tidy", True) else None}
                f.write_text(json.dumps(h))
                break
        if time.time() >= until:
            devleases.end(layout, lease)
            raise ui.Fatal(f"{rec['name']} stayed in use ({now.get('label') or now['holder']})")
        line = f"{rec['name']} is in use ({now.get('label') or now['holder']}): waiting for it"
        if say and line != told:
            say(line)
            told = line
        time.sleep(2)
    if rec.get("awake", True):
        _adb(rec, layout, "shell", "svc power stayon usb; " + UNLOCK)
    return h


# The screen woken and a lock screen without a PIN gone: Android's own dismiss, then (some
# makers' lock screens ignore it) a swipe up the middle of the screen while it still shows.
UNLOCK = ("input keyevent KEYCODE_WAKEUP; wm dismiss-keyguard; sleep 1; "
          "if dumpsys window | grep -q 'isKeyguardShowing=true'; then "
          "s=$(wm size | tail -n 1 | sed 's/.*: //'); w=${s%x*}; h=${s#*x}; "
          "input swipe $((w / 2)) $((h * 9 / 10)) $((w / 2)) $((h * 3 / 10)) 300; fi")


def release(serial: str, pid: int, layout: config.Layout | None = None) -> list[str]:
    """pid's hold of the phone ended: the apps installed while it was held removed (tidy), the
    home screen shown, its screen let go to sleep again. The packages removed."""
    layout = layout or config.Layout()
    rec = find(serial, layout)
    if rec is None:
        return []
    f = _hold_file(rec["serial"], layout)
    try:
        h = json.loads(f.read_text())
    except (OSError, ValueError):
        return []
    if int(h.get("pid", 0)) != pid and _alive(h.get("pid")):
        return []                               # another's hold
    gone: list[str] = []
    if rec.get("tidy", True) and h.get("packages") is not None:
        with contextlib.suppress(ui.Fatal):
            gone = sorted(_packages(rec, layout) - set(h["packages"]))
        for p in gone:
            _adb(rec, layout, "uninstall", p)
    _adb(rec, layout, "shell", "input keyevent KEYCODE_HOME" + ("; svc power stayon false" if rec.get("awake", True) else ""))
    f.unlink(missing_ok=True)
    from . import devleases
    devleases.end(layout, h.get("lease"))
    return gone


@contextlib.contextmanager
def held(serial: str, who: str, layout: config.Layout | None = None, *, label: str = "", say=None):
    """hold() for this process, release() after."""
    h = hold(serial, who, os.getpid(), layout, label=label, say=say)
    try:
        yield h
    finally:
        with contextlib.suppress(Exception):
            release(serial, os.getpid(), layout)


def _adb(rec: dict, layout: config.Layout, *args: str):
    import shlex
    with contextlib.suppress(ui.Fatal, OSError):
        return host(layout, rec["serial"], rec.get("env", "")).run(
            f"adb -s {rec['serial']} " + " ".join(shlex.quote(a) for a in args), timeout=120)
    return None


def _packages(rec: dict, layout: config.Layout) -> set[str]:
    """The apps installed on it by a user (pm list packages -3). ui.Fatal when it doesn't say."""
    r = _adb(rec, layout, "shell", "pm list packages -3")
    if r is None or r.returncode != 0:
        raise ui.Fatal(f"{rec['name']} didn't list its apps")
    return {x.split(":", 1)[1].strip() for x in (r.stdout or b"").decode(errors="replace").splitlines() if x.startswith("package:")}
