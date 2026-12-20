"""wjtest android: an Android device on an emulator, in a VM or on this computer
(mobile/android.py), and using it through adb: its screen, taps, typing, keys, what's on the
screen, apps and logs.

    wjtest android lease android-35@vm:debian-13-xfce [--headless] [--keep]
                                         a fresh VM on the android-emulator environment, more
                                         memory, its device started: prints the VM's ref (one
                                         whose device doesn't boot is released, unless --keep)
    wjtest android lease android-35@host [--window]
                                         a new device on this computer, an instance of the
                                         android-emulator environment here (built first when
                                         missing): prints its ref, host/<serial>; several run
                                         at once, each on a lease of wjtest's memory (waited
                                         for in turn; it stops when idle). Headless; --window: on this
                                         account's desktop (the Screen page).
                                         android-34:tablet@host: another Android version (API
                                         33-36, an environment each) and a device profile
                                         (wjtest android profiles), made at its first start
                                         --kept NAME: a kept device, its own copy made from the
                                         clean one the first time, what is done on it kept
                                         (saved when it stops; started again as it was left)
    wjtest android list [--node NODE]    the devices on this computer (or a node's): ref, device,
                                         holder; the phones joined to it, and how each is
                                         (seen, add, pair, set, remove and kept take --node too)
    wjtest android seen                  what wjtest's adb sees plugged in here (phones, tablets)
    wjtest android pair HOST:PORT CODE   wjtest's adb paired with a phone's Wireless debugging (Pair
                                         device with pairing code: its address and code), once,
                                         before it's added by its own HOST:PORT
    wjtest android add NAME SERIAL [--no-awake] [--no-tidy]
                                         a phone plugged in here joined as NAME (host/NAME): the
                                         phone asks to allow wjtest's adb once (tap Allow); one on
                                         the network by its HOST:PORT (Wireless debugging's). Its
                                         screen kept on while a run holds it (--no-awake: not),
                                         the apps a run installed removed after (--no-tidy: kept)
    wjtest android set NAME [--name NEW] [--awake on|off] [--tidy on|off]
    wjtest android remove NAME           a phone forgotten here (the phone left as it is)
    wjtest android profiles [set NAME --device DEF --memory MB --cpus N --storage GB
                            [--screen WxH] [--density DPI] [--lab] | rm NAME [--lab]]
                                         the device presets: built-in, the lab's (--lab: sent
                                         with each request to a node) and this computer's own
    wjtest android kept [forget NAME]    the kept devices here; forget: one removed, with its state
    wjtest android open APK|LINK --on android-35@host | android-35@host/<serial> |
                                  android-35@vm:<machine> [--check]
                                         an APK installed and started on a new device here, a
                                         running one of the user's, or one in a fresh VM (left
                                         running); --check: I1-I5 instead, on a device started
                                         for it and stopped (or released) after. --on host,
                                         host/<serial> and vm:<machine> are short for the same
    wjtest android up|down <ref>         the device started (again) or stopped in a VM leased so;
                                         up host [android-<API>[:<profile>]] [--window]: a new one here (as
                                         lease), down host/<serial>: that one ended
    wjtest android shot <ref> [-o FILE]  the device's screen as a PNG, at its own size
    wjtest android tap <ref> X Y         X and Y: the device's pixels (shot's picture)
    wjtest android swipe <ref> X Y X2 Y2 [--ms N]
    wjtest android text <ref> TEXT       typed into what has focus (a newline: Enter)
    wjtest android key <ref> KEY...      back, home, app_switch, enter, delete, power, a letter,
                                         F1-F12, ctrl+a, ...
    wjtest android elements <ref> [--all]
    wjtest android find <ref> TEXT [--tap]
    wjtest android install <ref> APK     an APK on this computer, installed on the device
    wjtest android start <ref> PACKAGE [ACTIVITY] | stop <ref> PACKAGE
    wjtest android log <ref> [PACKAGE] [--lines N]
    wjtest android adb <ref> -- ARGS...  adb itself, for the device in that VM

<ref> is the VM's (<machine>/<lease>, what `android lease` prints), or host/<serial> for a
device on this computer (host alone: the only one there), host/<name> for a phone joined here.
Another computer's: its node's name in front (lab1/host/pixel), and --node NAME for list, seen,
add, set, remove and kept (cli/androidnode.py says what differs there). --json on any of them: the result as data (elements and find: the elements, with
rect and center in device pixels).
"""

from __future__ import annotations

import contextlib
import re
import os
import sys
import time
from pathlib import Path

from .. import config, ui, util

USAGE = __doc__.split("\n\n", 1)[1].split("\n\n<ref>")[0]


def _device(ref: str, layout: config.Layout):
    """The device by its ref, and (where it is, a name for its files)."""
    from ..catalog import guests
    from ..client import Client
    from ..mobile import android
    from ..providers.qemu import VM
    from ..sharing import remotevm
    if ref == android.HOST or ref.startswith(android.HOST + "/"):
        h = android.LocalHost.current(layout, ref.partition("/")[2])
        return android.Device(h), (f"{android.HOST}/{h.serial}", f"host-{h.serial}")
    if remotevm.is_remote(ref, layout):
        vm = remotevm.vm(ref, layout, Client(layout).ensure())
    else:
        if "/" not in ref:
            ui.die(f"{ref}: a VM's ref (<machine>/<lease>), as wjtest android lease prints it", code=ui.USAGE)
        vm = VM(guests.load(ref, layout), layout)
    if not vm.running():
        ui.die(f"{ref} isn't running")
    return android.Device(android.VMHost(vm)), (vm.g.ref, vm.g.slug)


def _holder() -> str:
    """Whose a device started from here is: in a command a node's computer runs for another
    computer's user (run/nodehost.py), that user; else the agent this command runs for, else the
    user."""
    import getpass
    from .. import agents
    return os.environ.get("WJTEST_HOSTWORK_USER") or agents.current() or getpass.getuser()


def _start_on_host(device: str, api: int, window: bool, keep: bool, layout: config.Layout, kept: str = "") -> int:
    """A new device on this computer (an instance of its android-emulator environment), or a
    kept one (made the first time): prints its ref, host/<serial>."""
    from ..mobile import android, devleases
    d = android.on_host(api, layout, kept=kept, owner=_holder(), profile=android.profile_of(device))
    # Its lease first (the memory it takes, waited for in turn), then the device.
    lease = devleases.ask(layout, "device:" + android.device_spec(api, android.profile_of(device)), kept=kept,
                          label="wjtest android lease", say=ui.log)
    ui.log(f"{device}: starting the emulator on this computer" + ("" if window else " (headless)"))
    try:
        secs = d.start(window=window, holder=_holder(), end_failed=not keep)
    except BaseException:
        if not keep:
            devleases.end(layout, lease, "it didn't start")
        raise
    devleases.bind(layout, lease, d.serial)
    if window and not d.host.window:
        ui.warn("no desktop session of this account to show it on: it runs headless")
    ref = f"{android.HOST}/{d.serial}"
    ui.log(f"{device}: booted in {secs:.1f} s ({d.serial}"
           + (", in a window on this computer's desktop" if d.host.window else "")
           + f"): wjtest android shot {ref}; wjtest android down {ref}")
    ui.emit({"ref": ref, "device": device, "serial": d.serial, "boot_s": round(secs, 1), "window": d.host.window})
    print(ref)
    return 0


def _kept(args: list[str], layout: config.Layout) -> int:
    """wjtest android kept [forget NAME]."""
    from ..mobile import android
    if args[:1] == ["forget"]:
        _need(args, 2, "kept forget NAME")
        try:
            android.forget_kept(args[1], layout)
        except ValueError as e:
            ui.die(str(e))
        ui.log(f"the kept device {args[1]} removed")
        return 0
    if args:
        ui.die("wjtest android kept [forget NAME]", code=ui.USAGE)
    running = {d["kept"]: d["serial"] for d in android.host_devices(layout) if d["kept"]}
    rows = [{**k, "running": running.get(k["name"], "")} for k in android.kept_devices(layout)]
    ui.emit(rows)
    if not rows:
        print("no kept devices on this computer (wjtest android lease android-35@host --kept NAME)")
    for k in rows:
        print(f"{k['name']:<20} {k.get('device', ''):<12} {k.get('owner') or '-':<14} "
              + (f"running: {android.HOST}/{k['running']}" if k["running"] else "stopped"))
    return 0


def _profiles(args: list[str]) -> int:
    """wjtest android profiles [set NAME ... [--lab] | rm NAME [--lab]]: --lab, the lab's preset
    (sent with each request to another computer), else this computer's own."""
    from ..mobile import profiles
    lab = "--lab" in args
    args = [a for a in args if a != "--lab"]
    level = "lab" if lab else "computer"
    try:
        if args[:1] == ["rm"]:
            _need(args, 2, "profiles rm NAME [--lab]")
            profiles.remove(args[1], level)
            ui.log(f"the {'lab' if lab else 'computer'}'s preset {args[1]} removed")
            return 0
        if args[:1] == ["set"]:
            _need(args, 2, "profiles set NAME --device DEF --memory MB --cpus N --storage GB [--screen WxH] [--density DPI] [--lab]")
            name, rest = args[1], args[2:]
            fields = {}
            for opt, key in (("--device", "device"), ("--memory", "memory"), ("--cpus", "cpus"), ("--storage", "storage"),
                             ("--density", "density"), ("--label", "label")):
                rest, v = _opt(rest, opt, None)
                if v is not None:
                    fields[key] = v
            rest, screen = _opt(rest, "--screen", "")
            if screen:
                w, _, h = screen.lower().partition("x")
                fields.update(width=w, height=h)
            if rest:
                ui.die(f"wjtest android profiles set: unexpected {' '.join(rest)}", code=ui.USAGE)
            base = (profiles.section(level).get(name) or (profiles.get(name) if name in profiles.builtin() else {}))
            p = profiles.put(name, {**{k: base[k] for k in profiles.FIELDS if k in base}, **fields}, level)
            ui.emit(p)
            print(f"{p['id']}: {_profile_line(p)}")
            return 0
    except ValueError as e:
        ui.die(str(e), code=ui.USAGE)
    if args:
        ui.die("wjtest android profiles [set NAME ... [--lab] | rm NAME [--lab]]", code=ui.USAGE)
    rows = profiles.listing()
    ui.emit(rows)
    for p in rows:
        where = {"builtin": "", "computer": "  (this computer's)", "lab": "  (the lab's"
                 + (f", from {p['from']})" if p.get("from") else ")")}[p["level"]]
        print(f"{p['id']:<14} {_profile_line(p)}{where}" + (f"; in place of the {' and '.join(p['overrides'])} one" if p["overrides"] else ""))
    return 0


def _profile_line(p: dict) -> str:
    screen = f"{p['width']}x{p['height']}" if p["width"] else "its own screen"
    return (f"{p['device']}, {p['memory']} MB, {p['cpus']} CPUs, {p['storage']} GB, {screen}"
            + (f" at {p['density']} dpi" if p["density"] else ""))


RESULT = "wjtest-android-open: "     # open's last line: its result as JSON (the Start page reads it)


def _apk_of(src: str, layout: config.Layout) -> Path:
    """The APK: a file here, or a link's, downloaded each time (a link's file may change) into
    state/android/links/<hash of the link>/<its name>."""
    import hashlib
    import urllib.parse
    if not re.match(r"https?://", src, re.I):
        return Path(src).expanduser().resolve()
    name = Path(urllib.parse.urlsplit(src).path).name or "app.apk"
    f = layout.state / "android" / "links" / hashlib.sha256(src.encode()).hexdigest()[:16] / name
    f.parent.mkdir(parents=True, exist_ok=True)
    part = f.with_name(name + ".part")
    part.unlink(missing_ok=True)
    ui.log(f"downloading {src}")
    if not util.curl(src, part):
        ui.die(f"{src}: the download failed")
    part.replace(f)
    return f


def open_apk(args: list[str], layout: config.Layout) -> int:
    """wjtest android open <apk | https://…/x.apk> --on host | host/<serial> | vm:<machine> [--check] [--device
    android-<API>[:<profile>]]: an APK on a device, as a Start does for an installer. host: a new device on
    this computer (its environment built first when missing); host/<serial>: the user's running
    one; vm:<machine>: one in a fresh VM (leased, its emulator on its desktop). Without --check:
    installed and started, the device left running, the user's. --check:
    I1-I5 (checks/androidtry.py) on a device started for it (stopped or released after), or on
    the running one named; exit status 1 when a check failed."""
    import json as _json
    from ..checks import androidtry
    from ..mobile import android
    from . import hostenvcmds
    args, check = _flag(args, "--check")
    args, keep = _flag(args, "--keep")                  # --check: the device it started left running
    args, keep_failed = _flag(args, "--keep-failed")    # ...when a check failed
    args, on = _opt(args, "--on", android.HOST)
    args, device = _opt(args, "--device", f"android-{android.DEFAULT_API}")
    # The target's own spelling (android-35@host/emulator-5600, android-35@vm:debian-13-xfce):
    # its device, and where.
    if "@" in on.partition("vm:")[0]:
        p = android.parse(on)
        if not p:
            ui.die(f"--on {on}: android-<API>@host, android-<API>@host/<serial> or android-<API>@vm:<machine>", code=ui.USAGE)
        device, on = p
    args, holder = _opt(args, "--holder", "")
    args, out_dir = _opt(args, "--out", "")
    args, app = _opt(args, "--app", "")
    args, wait = _opt(args, "--wait", "")
    _need(args, 1, "open <apk> --on host | host/<serial> | vm:<machine> [--check]")
    # Whose the device is: in a job of wjtestd's, the user who asked (POST /android/open says),
    # who may be another computer's; in a run's command on this computer for another (a try
    # on <node>/android-35@host), that computer's user; else whoever runs this.
    holder = (holder if holder and os.environ.get("WJTEST_JOB")
              else _holder())
    apk = _apk_of(args[0], layout)
    if apk.suffix.lower() != ".apk" or not apk.is_file():
        ui.die(f"{args[0]}: an .apk file on this computer, or a link to one", code=ui.USAGE)
    hostenvcmds._brought_licences()             # in a job for another computer: the licences it brought
    # A running device (a phone): whichever version it is; one started for it: an Android version wjtest has.
    api = android.version_of(device) if on.startswith(android.HOST + "/") else android.api_of(device)
    lease = None                                 # a VM leased for a check: released after
    started = False
    if on == android.HOST:
        d = android.on_host(api, layout, profile=android.profile_of(device))
        ui.log(f"{device}: starting a device on this computer (headless)")
        secs = d.start(window=False, holder=holder, end_failed=True)
        started = True
        ui.log(f"{device}: booted in {secs:.1f} s ({d.serial})")
        ref = f"{android.HOST}/{d.serial}"
    elif on.startswith(android.HOST + "/"):
        d, (ref, _) = _device(on, layout)
        if not getattr(d.host, "phone", "") and d.host.holder not in ("", holder):
            ui.die(f"{on} is {d.host.holder}'s device")
    elif on.startswith("vm:"):
        d, ref, lease_id, secs, (c, at) = _vm_device(device, api, on, check, False, layout)
        lease = (c, at, lease_id)
        started = True
        ui.log(f"{device}: booted in {secs:.1f} s in {ref}")
    else:
        ui.die(f"--on {on}: host, host/<serial> or vm:<machine>", code=ui.USAGE)
    result = {"ref": ref, "on": on, "device": device, "started": started, "apk": apk.name}
    rc = ui.ERROR
    try:
        if check:
            from ..checks.installcheck import WAIT_S, Try
            out = Path(out_dir) if out_dir else layout.root / "android" / "checks" / time.strftime("%Y%m%d-%H%M%S")
            out.mkdir(parents=True, exist_ok=True)
            try:
                secs = float(wait) if wait else WAIT_S
            except ValueError:
                ui.die(f"--wait {wait}: seconds", code=ui.USAGE)
            rc = androidtry.check(d, str(apk), apk.name, out, device, Try(app=app, wait_s=secs))
            result.update(check="PASS" if rc == 0 else "FAIL", out=str(out))
        else:
            result.update(d.open_apk(apk))
            ui.log(f"{result['package']} started on {ref}")
            rc = 0
    finally:
        # The device left running (kept, or the user's running one it used) is the run's: its
        # ref beside the report, for a run on another computer (run/targets.py, NodeAndroid).
        kept_now = check and started and (keep or (keep_failed and rc != 0)) and not lease
        if out_dir and check and (kept_now or not started):
            (Path(out_dir) / "device.json").write_text(_json.dumps({"ref": ref, "device": device}))
        if kept_now:
            result["kept"] = True
            ui.log(f"{device} left running: {ref}")
        elif check and started:
            if lease:
                _release(*lease)
            else:
                with contextlib.suppress(Exception):
                    d.stop()
    print(RESULT + _json.dumps(result))
    ui.emit(result)
    return rc


def _list(layout: config.Layout) -> int:
    from ..mobile import android, phones
    devs = android.host_devices(layout)
    joined = phones.joined(layout)
    try:
        adb_seen = phones.seen(layout) if joined else []
    except ui.Fatal:
        adb_seen = None
    rows = []
    for p in joined:
        h = phones.health(p, layout, adb_seen) if adb_seen is not None else {"state": "no-tools", "why": "no adb here"}
        p = phones.refresh(p, h, layout)
        rows.append({**p, "ref": f"{android.HOST}/{p['name']}", "health": h,
                     "holder": (phones.holder(p["serial"], layout) or {}).get("holder", "")})
    ui.emit([{**d, "ref": f"{android.HOST}/{d['serial']}"} for d in devs] + rows)
    if not devs and not rows:
        print("no Android devices on this computer (wjtest android lease android-35@host; a phone: wjtest android add)")
    for d in devs:
        print(f"{android.HOST}/{d['serial']:<16} {d['device']:<12} {d['holder'] or '-':<14} "
              f"{'window' if d['window'] else 'headless'}")
    for r in rows:
        h = r["health"]
        what = " ".join(x for x in (r.get("make", ""), r.get("model", "")) if x) or r["serial"]
        state = h["state"] + (f" ({h['why']})" if h.get("why") else "")
        print(f"{android.HOST}/{r['name']:<16} {phones.device_spec(r):<12} {r['holder'] or '-':<14} phone: {what}, {state}")
    return 0


def _phones(sub: str, args: list[str], layout: config.Layout) -> int:
    """wjtest android seen | add | pair | set | remove | hold | release: the phones joined here."""
    from ..mobile import android, phones
    if sub == "pair":
        _need(args, 2, "pair HOST:PORT CODE")
        if why := phones.pair(args[0], args[1], layout):
            ui.die(f"{args[0]}: not paired ({why})")
        ui.emit({"paired": args[0]})
        print(f"paired with {args[0]}: wjtest android add NAME <its HOST:PORT, from Wireless debugging>")
        return 0
    if sub == "seen":
        got = phones.seen(layout)
        ui.emit(got)
        if not got:
            print("nothing plugged in that wjtest's adb sees (USB debugging on, in the phone's Developer options?)")
        for d in got:
            state = "ready to add" if d["adb"] == "device" else phones.ADB_STATES.get(d["adb"], (d["adb"], ""))[1] or d["adb"]
            print(f"{d['serial']:<20} {d['model'] or '-':<22} {('joined as ' + d['joined']) if d['joined'] else state}")
        return 0
    if sub == "add":
        args, no_awake = _flag(args, "--no-awake")
        args, no_tidy = _flag(args, "--no-tidy")
        _need(args, 2, "add NAME SERIAL [--no-awake] [--no-tidy]")
        name, serial = args[0], args[1]
        d = next((x for x in phones.seen(layout) if x["serial"] == serial), None)
        if d and d["adb"] == "unauthorized":
            ui.log(f"{serial}: tap Allow on the phone's \"Allow USB debugging?\" prompt (tick Always allow); "
                   "waiting up to 2 minutes")
        try:
            rec = phones.add(serial, name, _holder(), layout, awake=not no_awake, tidy=not no_tidy, wait_s=120)
        except ValueError as e:
            ui.die(str(e))
        h = phones.health(rec, layout)
        rec = phones.refresh(rec, h, layout)
        ui.emit({**rec, "ref": f"{android.HOST}/{name}", "health": h})
        what = " ".join(x for x in (rec.get("make", ""), rec.get("model", "")) if x) or serial
        print(f"{android.HOST}/{name}: {what}" + (f", Android {rec['release']}" if rec.get("release") else "")
              + f", {h['state']}" + (f" ({h['why']})" if h.get("why") else ""))
        return 0
    if sub == "set":
        args, new = _opt(args, "--name", None)
        args, awake = _opt(args, "--awake", None)
        args, tidy = _opt(args, "--tidy", None)
        _need(args, 1, "set NAME [--name NEW] [--awake on|off] [--tidy on|off]")
        settings: dict = {}
        for k, v in (("awake", awake), ("tidy", tidy)):
            if v is not None:
                if v not in ("on", "off"):
                    ui.die(f"--{k} {v}: on or off", code=ui.USAGE)
                settings[k] = v == "on"
        if new:
            settings["name"] = new
        try:
            rec = phones.update(args[0], layout, **settings)
        except ValueError as e:
            ui.die(str(e))
        ui.emit(rec)
        print(f"{android.HOST}/{rec['name']}: screen kept on {'yes' if rec.get('awake', True) else 'no'}, "
              f"apps removed after a run {'yes' if rec.get('tidy', True) else 'no'}")
        return 0
    if sub == "remove":
        _need(args, 1, "remove NAME")
        try:
            rec = phones.remove(args[0], layout)
        except ValueError as e:
            ui.die(str(e))
        ui.emit({"removed": rec["name"]})
        print(f"{rec['name']} removed (the phone itself is left as it is)")
        return 0
    # hold / release: a script's hold of a phone (mobile/projectapp.py), by its process id. A
    # ref that isn't a phone's: nothing to hold.
    args, pid = _opt(args, "--pid", "")
    args, label = _opt(args, "--label", "")
    _need(args, 1, f"{sub} <ref> --pid N")
    which = args[0].removeprefix(android.HOST + "/")
    rec = phones.find(which, layout)
    if rec is None:
        return 0
    pid_n = _int(pid or str(os.getppid()), "--pid")
    if sub == "hold":
        phones.hold(rec["serial"], _holder(), pid_n, layout, label=label, say=ui.log)
        print(rec["serial"])
        return 0
    gone = phones.release(rec["serial"], pid_n, layout)
    if gone:
        ui.log(f"removed from {rec['name']}: {', '.join(gone)}")
    return 0


def _need(args: list[str], n: int, what: str) -> list[str]:
    if len(args) < n:
        ui.die(f"wjtest android {what}", code=ui.USAGE)
    return args


def _int(v: str, what: str) -> int:
    try:
        return int(v)
    except ValueError:
        ui.die(f"{what}: a whole number of pixels, not {v!r}", code=ui.USAGE)


def _opt(args: list[str], name: str, default: str | None = None) -> tuple[list[str], str | None]:
    if name in args:
        i = args.index(name)
        if i + 1 >= len(args):
            ui.die(f"{name}: a value", code=ui.USAGE)
        return args[:i] + args[i + 2:], args[i + 1]
    return args, default


def _flag(args: list[str], name: str) -> tuple[list[str], bool]:
    return [a for a in args if a != name], name in args


def lease(args: list[str], layout: config.Layout) -> int:
    from ..mobile import android
    args, headless = _flag(args, "--headless")
    args, window = _flag(args, "--window")
    args, keep = _flag(args, "--keep")
    args, kept = _opt(args, "--kept", "")
    _need(args, 1, "lease android-35@vm:<machine> [--headless] [--keep]")
    parsed = android.parse(args[0])
    if not parsed:
        ui.die(f"{args[0]}: android-<API>@vm:<machine> (android-35@vm:debian-13-xfce)", code=ui.USAGE)
    device, on = parsed
    api = android.api_of(device)
    if on == android.HOST:
        from . import hostenvcmds
        hostenvcmds._brought_licences()         # a node's command for another computer: the licences it brought
        return _start_on_host(device, api, window, keep, layout, kept)
    if kept:
        ui.die("--kept: a device on this computer's (android-35@host)", code=ui.USAGE)
    d, ref, lease_id, secs, _ = _vm_device(device, api, on, headless, keep, layout)
    ui.log(f"{device}: booted in {secs:.1f} s: wjtest android shot {ref}; wjtest release {ref}")
    ui.emit({"id": lease_id, "ref": ref, "device": device, "serial": android.SERIAL, "boot_s": round(secs, 1)})
    print(ref)
    return 0


def _vm_device(device: str, api: int, on: str, headless: bool, keep: bool, layout: config.Layout):
    """A fresh VM of the machine `on` (vm:<machine>) leased on its android-emulator environment,
    its device started: (Device, ref, lease id, boot seconds). One whose device doesn't come up
    is released, unless keep. Exits on a lease that fails (lease_vm says why)."""
    from ..catalog import guests
    from ..client import Client
    from ..mobile import android
    from ..providers.qemu import VM
    from ..sharing import remotevm
    from .clientcmds import lease_vm
    c = Client(layout)
    rc, ref, lease_, at = lease_vm(c, layout, f"{android.env_name(api)}@{on}", no_prepare=True, memory_mb=android.MEMORY_MB)
    if rc != 0:
        raise SystemExit(rc)
    vm = remotevm.vm(ref, layout, c) if remotevm.is_remote(ref, layout) else VM(guests.load(ref, layout), layout)
    try:
        if not vm.wait_ssh(300):
            raise ui.Fatal(f"{ref} does not answer SSH")
        ui.log(f"{device}: starting the emulator in {ref}" + (" (headless)" if headless else ""))
        d = android.Device(android.VMHost(vm), api, android.profile_of(device))
        secs = d.start(window=not headless)
    except ui.Fatal as e:
        # A device that didn't come up: its VM (8 GB of memory) isn't left leased for nothing,
        # unless --keep asks to look at it.
        if keep:
            raise ui.Fatal(f"{e}\n{ref} stays leased (--keep): wjtest ssh {ref}; wjtest release {ref}", e.code) from None
        released = _release(c, at, lease_["id"])
        raise ui.Fatal(f"{e}\n{ref} " + ("released" if released else f"wasn't released: wjtest release {ref}"), e.code) from None
    return d, ref, lease_["id"], secs, (c, at)


def _release(c, at: str, lease_id: str) -> bool:
    from ..client import DaemonError
    try:
        c.request("DELETE", f"{at}/leases/{lease_id}")
        return True
    except (DaemonError, OSError):
        return False


def command(argv: list[str], layout: config.Layout) -> int:
    from ..mobile import android
    if not argv or argv[0] in ("-h", "--help", "help"):
        print("usage:\n" + USAGE)
        return 0
    sub, args = argv[0], argv[1:]
    from . import androidnode
    if (there := androidnode.wants_node(sub, args, layout)) is not None:
        node, local, rest = there
        if local:
            return androidnode.on_ref(sub, node, local, rest, layout)
        return androidnode.by_node(sub, node, rest, layout)
    if sub == "lease" and args and "/" in args[0].split("@", 1)[0]:
        from . import devicecmds
        rc = devicecmds.lease(args[0], layout)          # <node>/android-35@host: a device there
        if rc is not None:
            return rc
    if sub == "lease":
        return lease(args, layout)
    if sub == "list" and not args:
        return _list(layout)
    if sub == "kept":
        return _kept(args, layout)
    if sub == "profiles":
        return _profiles(args)
    if sub == "open":
        return open_apk(args, layout)
    if sub in ("seen", "add", "pair", "set", "remove", "hold", "release"):
        return _phones(sub, args, layout)
    if sub not in ("up", "down", "shot", "tap", "swipe", "text", "key", "elements", "find", "install", "start",
                   "stop", "log", "adb"):
        ui.die(f"wjtest android {sub}: no such command\nusage:\n{USAGE}", code=ui.USAGE)
    _need(args, 1, f"{sub} <ref> ...")
    if sub == "up" and args[0] == android.HOST:
        rest, window = _flag(args[1:], "--window")
        device = rest[0] if rest else f"android-{android.DEFAULT_API}"
        return _start_on_host(device, android.api_of(device), window, False, layout)
    if sub == "down" and "--lease-ended" in args:
        # The daemon's, when a device's lease ends: one that has stopped already is done.
        try:
            d, (ref, slug) = _device(args[0], layout)
        except (ui.Fatal, SystemExit):
            return 0
        d.stop()
        return 0
    d, (ref, slug) = _device(args[0], layout)
    args = args[1:]
    if ref.startswith(android.HOST + "/") and sub != "down":
        from ..mobile import devleases
        devleases.touch(layout, ref.partition("/")[2])          # its lease's idle time from now
    if sub == "up":
        args, headless = _flag(args, "--headless")
        secs = d.start(window=not headless)
        ui.emit({"ref": ref, "boot_s": round(secs, 1)})
        print(f"booted ({secs:.1f} s)" if secs else "already running")
    elif sub == "down":
        d.stop()
        if ref.startswith(android.HOST + "/"):
            from ..mobile import devleases
            devleases.end_of(layout, ref.partition("/")[2])     # its lease ends with it
        ui.emit({"ref": ref, "stopped": True})
    elif sub == "shot":
        args, dest = _opt(args, "-o", f"{slug}-android.png")
        if not d.screencap(Path(dest)):
            ui.die("no picture: is the device booted? (wjtest android up <ref>)")
        size = d.size()
        ui.emit({"file": str(Path(dest).resolve()), "width": size[0] if size else None, "height": size[1] if size else None})
        print(dest)
    elif sub == "tap":
        _need(args, 2, "tap <ref> X Y")
        d.tap(_int(args[0], "X"), _int(args[1], "Y"))
        ui.emit({"tapped": [int(args[0]), int(args[1])]})
    elif sub == "swipe":
        args, ms = _opt(args, "--ms", "300")
        _need(args, 4, "swipe <ref> X Y X2 Y2 [--ms N]")
        d.swipe(*[_int(a, "X, Y") for a in args[:4]], ms=_int(ms or "300", "--ms"))
        ui.emit({"swiped": [int(a) for a in args[:4]]})
    elif sub == "text":
        _need(args, 1, "text <ref> TEXT")
        d.text(" ".join(args))
        ui.emit({"typed": " ".join(args)})
    elif sub == "key":
        _need(args, 1, "key <ref> KEY...")
        for k in args:
            d.key(k)
        ui.emit({"keys": args})
    elif sub in ("elements", "find"):
        args, everything = _flag(args, "--all")
        args, tap = _flag(args, "--tap")
        found = android.elements(d.dump(), everything=everything, keyboard=d.keyboard())
        if sub == "elements":
            ui.emit(found)
            for e in found:
                x, y, w, h = e["rect"]
                print(f"{e['class']:<16} {e['name'][:40]!r:<42} {e['id'][:28]:<28} {x},{y} {w}x{h}"
                      + (f"  [{' '.join(e['states'])}]" if e["states"] else ""))
            return 0
        _need(args, 1, "find <ref> TEXT [--tap]")
        e = android.find(found, " ".join(args))
        if not e:
            ui.emit(None)
            ui.die(f"nothing named {' '.join(args)!r} on the screen (wjtest android elements {ref})", code=ui.FAILED)
        if tap and "covered" in e["states"]:
            # Under the on-screen keyboard: a tap there would type. Back hides it; found again,
            # where it is now.
            d.key("back")
            time.sleep(0.5)
            e = android.find(android.elements(d.dump(), everything=everything, keyboard=d.keyboard()), " ".join(args)) or e
            if "covered" in e["states"]:
                ui.die(f"{e['name'] or e['id']} is under the on-screen keyboard, which didn't go away", code=ui.FAILED)
        if tap:
            d.tap(*e["center"])
        ui.emit(e)
        print(f"{e['center'][0]} {e['center'][1]}  {e['name'] or e['id']} ({e['class']})" + ("  tapped" if tap else ""))
    elif sub == "install":
        _need(args, 1, "install <ref> APK")
        apk = Path(args[0]).expanduser()
        if not apk.is_file():
            ui.die(f"{apk}: no such file")
        dest = d.push(apk)
        if not dest:
            ui.die(f"copying {apk.name} to {ref} failed")
        before = d.packages()
        rc, text = d.install(dest)
        new = sorted(d.packages() - before)
        ui.emit({"rc": rc, "packages": new, "output": text})
        print(text)
        return 0 if rc == 0 and "Success" in text else ui.FAILED
    elif sub == "start":
        _need(args, 1, "start <ref> PACKAGE [ACTIVITY]")
        comp = f"{args[0]}/{args[1]}" if len(args) > 1 else d.launcher(args[0])
        if not comp:
            ui.die(f"{args[0]} has no launcher activity: give one (wjtest android start <ref> {args[0]} .MainActivity)")
        rc, text = d.start_app(comp)
        ui.emit({"component": comp, "rc": rc, "output": text})
        print(text)
        return 0 if rc == 0 else ui.FAILED
    elif sub == "stop":
        _need(args, 1, "stop <ref> PACKAGE")
        d.stop_app(args[0])
        ui.emit({"stopped": args[0]})
    elif sub == "log":
        args, lines = _opt(args, "--lines", "200")
        text = d.log(args[0] if args else "", _int(lines or "200", "--lines"))
        ui.emit({"log": text})
        print(text)
    elif sub == "adb":
        if args[:1] == ["--"]:
            args = args[1:]
        r = d.adb(*args, timeout=None)
        sys.stdout.buffer.write(r.stdout or b"")
        sys.stderr.buffer.write(r.stderr or b"")
        ui.emit({"rc": r.returncode, "output": (r.stdout or b"").decode(errors="replace")[-20000:]})
        return r.returncode
    return 0

