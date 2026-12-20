"""An APK tried on an Android device (a run's try stage on android-35@vm:<machine> or
android-35@host): installed on
the fresh device the run started, its app started, and checked, with the same report as an
installer on a machine (installcheck.py: results.json, report.md, shots/screen.png).

    I1  copied in       the APK reached the device's host (its VM)
    I2  installed       adb install said so
    I3  what it added   the packages that weren't on the device before; on a device that had
                        the app already (a running device's), the package the APK holds
                        (aapt2), replaced
    I4  launcher        the app's launcher activity ([try] app: package or package/.Activity)
    I5  starts          started (am start), still running after [try] wait (12 s) without having
                        crashed (Android restarts one that crashed in front), and a screenshot of
                        the device that isn't all one colour; one that ends or crashes first fails
                        it, with why Android says it ended and its own crash log
"""

from __future__ import annotations

import time
from pathlib import Path

from .. import ui
from .installcheck import Try, _Checks, _out, _write, one_colour, say


def check(dev, file: str, fname: str, out: Path, device: str, t: Try | None = None, log=None) -> int:
    """I1-I5 for an APK on a started device (mobile/android.Device). log: where the lines go (a
    run's log), instead of the terminal."""
    _out.say = log
    try:
        return _check(dev, file, fname, out, device, t or Try())
    finally:
        _out.say = None


def _check(dev, file: str, fname: str, out: Path, device: str, t: Try) -> int:
    where = dev.host.where
    c = _Checks(out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "shots").mkdir(exist_ok=True)
    info = {"installer": fname, "source": file, "machine": f"{device} ({where})", "os": "android", "kind": "apk",
            **({"app": t.app} if t.app else {})}
    t0 = time.time()
    if not fname.lower().endswith(".apk"):
        c.add("I1", "copied in", "ERROR", t0, [f"{fname} isn't an APK: an Android device installs .apk files"])
        return _write(c, out, info)
    dest = dev.push(Path(file))
    if not dest:
        c.add("I1", "copied in", "FAIL", t0, [f"copying it to {where} failed"])
        return _write(c, out, info)
    c.add("I1", "copied in", "PASS", t0, [f"{where}: {dest}"])

    t0 = time.time()
    try:
        before = dev.packages()
    except ui.Fatal as e:
        c.add("I2", "installed", "ERROR", t0, [str(e)])
        return _write(c, out, info)
    rc, text = dev.install(dest)
    lines = [x for x in text.splitlines() if x.strip()]
    if c.add("I2", "installed", "PASS" if rc == 0 and "Success" in text else "FAIL", t0,
             ["adb install: Success" if rc == 0 and "Success" in text else f"adb install: exit status {rc}", *lines[-3:]]) != "PASS":
        return _write(c, out, info)

    t0 = time.time()
    try:
        now = dev.packages()
    except ui.Fatal as e:
        c.add("I3", "what it added", "ERROR", t0, [str(e)])
        return _write(c, out, info)
    new = sorted(now - before)
    # Nothing new: the app was there already, replaced; the APK says which it is.
    same = "" if new or not hasattr(dev, "apk_package") else dev.apk_package(dest)
    same = same if same in now else ""
    package, activity = _wanted(t.app)
    package = package or (new[0] if new else same)
    info["package"] = package
    c.add("I3", "what it added", "PASS" if new or same else "FAIL", t0,
          [f"package {', '.join(new)}" if new else f"package {same} (on the device already: replaced)" if same
           else "no new package on the device, and the APK's package isn't on it"])
    if not package:
        return _write(c, out, info)

    t0 = time.time()
    component = f"{package}/{activity}" if activity else dev.launcher(package)
    if c.add("I4", "launcher", "PASS" if component else "FAIL", t0,
             [component or f"{package} has no launcher activity ([try] app = \"{package}/.SomeActivity\" says which)"]) != "PASS":
        return _write(c, out, info)
    info["activity"] = component

    t0 = time.time()
    # A running device's crash log may hold the app's earlier crashes: only the lines after
    # this start are the try's.
    earlier = set(dev.crash_log(package))
    rc, text = dev.start_app(component)
    if rc != 0:
        c.add("I5", "starts", "FAIL", t0, [f"am start: {text.splitlines()[-1] if text else 'failed'}", *text.splitlines()[:4]])
        _shot(dev, out, t)
        return _write(c, out, info)
    say(f"started {component}; waiting {t.wait_s:g} s")
    time.sleep(t.wait_s)
    pid = dev.pid(package)
    if not pid:
        why, crash = dev.exit_reason(package), [x for x in dev.crash_log(package) if x not in earlier]
        ev = _shot(dev, out, t)
        c.add("I5", "starts", "FAIL", t0, [f"{package} ended within {t.wait_s:g} s" + (f" ({why})" if why else ""),
                                            *(crash[:12] or [f"no crash of {package} in the device's crash log"])], ev)
        return _write(c, out, info)
    ev = _shot(dev, out, t)
    details = [f"{package} still running after {t.wait_s:g} s (pid {pid.split()[0]})"]
    res = "PASS"
    if crash := [x for x in dev.crash_log(package) if x not in earlier]:
        # Running again: Android restarts an app that crashed in front.
        why = dev.exit_reason(package)
        res, details = "FAIL", [f"{package} crashed and Android started it again (now pid {pid.split()[0]})"
                                + (f" ({why})" if why else ""), *crash[:12]]
    elif ev and one_colour(out / "shots" / "screen.png"):
        res, details = "FAIL", [f"{details[0]}, but the screen is all one colour: nothing drawn on it"]
    c.add("I5", "starts", res, t0, details, ev)
    return _write(c, out, info)


def _wanted(app: str) -> tuple[str, str]:
    """[try] app on Android: (package, activity) from package or package/.Activity."""
    pkg, _, act = (app or "").strip().partition("/")
    return pkg, act


def _shot(dev, out: Path, t: Try) -> list:
    return [["screen", "shots/screen.png"]] if t.screenshot and dev.screencap(out / "shots" / "screen.png") else []

