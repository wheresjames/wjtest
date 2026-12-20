"""Android devices: an emulator with the android-emulator environment's device (wjtest-<api>,
with a clean snapshot), and what wjtest does with it through adb.

    android-35@vm:debian-13-xfce     an Android 15 device on a fresh debian-13-xfce VM
    android-35@host                  one on this computer, headless
    android-34:tablet@host           Android 14, the tablet profile (mobile/profiles.py)

A device is an API level (its environment: one Android version's system image) and a profile
(its hardware: memory, CPUs, storage, screen). The default profile, phone, is the environment's
own device, made when the environment is built; another is made the first time it is started
where it isn't yet; both by the toolset's make script (recipes/toolsets/android-device.sh: the
AVD and its snapshot), and started from that snapshot.

The device's host runs the commands:
- VMHost: the VM's SSH (adb and the emulator run in the VM, so nothing is installed on this
  computer; recipes/toolsets/android-emulator.sh). With a window, the emulator is in the VM's
  desktop (seen in the UI as the VM's screen).
- LocalHost: this computer, in its android-emulator environment (hostenvs.py;
  recipes/toolsets/host-android-emulator.sh), headless, at the hardware's speed (Apple's
  Hypervisor.framework, KVM). Kept apart from the user's own Android tools: wjtest's adb server
  on a port of its own (ANDROID_ADB_SERVER_PORT, never the user's 5037), the device on a
  console port above the ones the user's adb looks at (5554-5585), its settings and AVD in
  wjtest's folders (ANDROID_USER_HOME, ANDROID_AVD_HOME), and HOME, for adb and the emulator
  wjtest runs, a folder of wjtest's (they keep their key, token and state in ~ regardless).
The emulator starts from the device's snapshot with -read-only: a clean device in seconds each
time, and nothing it does is kept.

    d = Device(VMHost(vm), 35)
    d.start(window=True)                 # booted, seconds taken
    d.install(d.push(Path("app.apk")))   # (rc, output)
    d.screencap(Path("s.png"))
    d.tap(540, 1200); d.text("hello"); d.key("back")
    elements(d.dump())                   # what's on the screen, where (uiautomator)
    d.stop()
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import shlex
import shutil
import socket
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from pathlib import Path

from .. import config, toolsets, ui, util
from . import procgroup

SPEC_RE = re.compile(r"^android-(\d+)(?::([a-z0-9][a-z0-9-]{0,31}))?$")
ENV = "android-emulator"            # the environment of a device's Android version (env_name)
ENV_TOOLSET = "android-emulator"    # the toolset whose device definition Android's devices are
# The Android versions (API levels) are the android-emulator toolset's (recipes/toolsets.toml:
# versions, version_names; its version the default).
DEFAULT_API = int(toolsets.default_version("android-emulator"))
API_LEVELS = (DEFAULT_API, *(int(v["version"]) for v in toolsets.offered("android-emulator")
                             if int(v["version"]) != DEFAULT_API))       # the default first
VERSION_NAMES = {int(v["version"]): v["name"] for v in toolsets.offered("android-emulator")}
MEMORY_MB = 8192                    # its VM's memory: the emulator takes about 3.5 GB of it
SDK = "/opt/android-sdk"
PORT = 5554
SERIAL = f"emulator-{PORT}"
LOG = "$HOME/.cache/wjtest/emulator.log"
PIDFILE = "$HOME/.cache/wjtest/emulator.pid"     # the emulator's process group (setsid): what stop() ends
APKS = ".cache/wjtest/apk"                        # APKs copied in, under names wjtest gives them
BOOT_S = 240
# "1s" once the device has booted and its shared storage is there.
BOOTED = 'echo "$(getprop sys.boot_completed)$([ -d /sdcard/ ] && echo s)"'
# A device on this computer: its console port (even; adb's is the next one), above the ones an
# adb server looks at by itself (5554-5585), so the user's own adb doesn't take it up.
HOST_PORTS = range(5600, 5682, 2)
HOST = "host"                       # a device on this computer, as `wjtest android` names it

# `adb shell input keyevent` codes, by the names wjtest takes.
KEYCODES = {"home": 3, "back": 4, "call": 5, "endcall": 6, "up": 19, "down": 20, "left": 21, "right": 22,
            "center": 23, "volume_up": 24, "volume_down": 25, "power": 26, "camera": 27, "clear": 28,
            "tab": 61, "space": 62, "enter": 66, "return": 66, "delete": 67, "backspace": 67, "menu": 82,
            "search": 84, "escape": 111, "forward_delete": 112, "page_up": 92, "page_down": 93,
            "move_home": 122, "move_end": 123, "app_switch": 187, "recents": 187, "wakeup": 224,
            "sleep": 223, "notifications": 83}


# A device on a computer as wjtest's other commands name it (shot, click, find, ssh ...):
# host/<serial> or android-35@host/<serial>, a node's name in front for one on another computer;
# a phone joined there (mobile/phones.py) by its name or serial, android@host/<name> too.
DEVICE_REF_RE = re.compile(r"^(?:android(?:-\d+(?::[a-z0-9-]+)?)?@)?host/([A-Za-z0-9][A-Za-z0-9._:-]{0,63})$")
ATTACH_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,63}$")     # host/<this>: a running device or a phone
MODIFIERS = {"ctrl": "KEYCODE_CTRL_LEFT", "control": "KEYCODE_CTRL_LEFT", "shift": "KEYCODE_SHIFT_LEFT",
             "alt": "KEYCODE_ALT_LEFT", "option": "KEYCODE_ALT_LEFT", "meta": "KEYCODE_META_LEFT",
             "super": "KEYCODE_META_LEFT", "win": "KEYCODE_META_LEFT", "cmd": "KEYCODE_META_LEFT",
             "command": "KEYCODE_META_LEFT"}


def device_serial(ref: str | None) -> str | None:
    """The serial a device ref names (its node's name taken off first), None for any other ref."""
    m = DEVICE_REF_RE.match(ref or "")
    return m.group(1) if m else None


def keycode(name: str) -> str:
    """One key, as `input keyevent` takes it: a name of KEYCODES, a letter or digit, F1-F12, a
    KEYCODE_ name or a number. ui.Fatal for another."""
    k = name.strip()
    if k.lower() in KEYCODES:
        return str(KEYCODES[k.lower()])
    if k.lower() == "plus":
        return "KEYCODE_PLUS"
    if len(k) == 1 and k.isascii() and k.isalnum():
        return f"KEYCODE_{k.upper()}"
    if re.fullmatch(r"[Ff](1[0-2]|[1-9])", k):
        return f"KEYCODE_{k.upper()}"
    if k.isdigit() or re.fullmatch(r"KEYCODE_[A-Z0-9_]+", k.upper()):
        return k.upper()
    raise ui.Fatal(f"no key {name!r} on a phone: {', '.join(sorted(KEYCODES))}, a letter or digit, F1-F12, "
                   "a KEYCODE_ name, or ctrl/shift/alt/meta+ one of them")


def key_command(combo: str) -> str:
    """A key, or a combination (ctrl+a), as the device's shell command: input keyevent, or
    input keycombination (Android 13 and later) with the modifiers held."""
    parts = [p for p in combo.split("+") if p.strip()] if combo != "+" else ["plus"]
    if not parts:
        raise ui.Fatal("key: a key's name")
    if len(parts) == 1:
        return f"input keyevent {keycode(parts[0])}"
    mods = [MODIFIERS.get(p.strip().lower()) for p in parts[:-1]]
    if None in mods:
        raise ui.Fatal(f"{combo}: the keys before the last are ctrl, shift, alt or meta")
    return "input keycombination " + " ".join([*mods, keycode(parts[-1])])


def parse_steps(do) -> list[dict]:
    """The steps of POST <device>/input (as a VM's screen takes them: screencmds.parse), keys
    checked as a phone's: {do: key, command}."""
    from ..cli import screencmds
    if not isinstance(do, list) or not do or len(do) > screencmds.MAX_STEPS:
        raise ui.Fatal(f"do: a list of 1 to {screencmds.MAX_STEPS} steps")
    out = []
    for s in do:
        if isinstance(s, dict) and "key" in s:
            out.append({"do": "key", "command": key_command(str(s["key"]))})
        else:
            out.append(screencmds.parse([s])[0])
    return out


def parse(spec: str) -> tuple[str, str] | None:
    """(device, where) of an Android target: android-35@vm:<machine> (or @<machine>),
    android-35@host ("host"), or android-35@host/<serial> (a device running here, attached
    to; a phone joined here by its name or serial, android@host/<name> too); None for anything
    else."""
    dev, at, on = spec.partition("@")
    if not at or not on or not (SPEC_RE.match(dev) or (dev == "android" and on.startswith(HOST + "/"))):
        return None
    if on == HOST or (on.startswith(HOST + "/") and ATTACH_RE.match(on.partition("/")[2])):
        return dev, on                  # host/<serial>: a device running here already
    return dev, on if on.startswith("vm:") else f"vm:{on}"


def api_of(device: str) -> int:
    m = SPEC_RE.match(device)
    if not m:
        raise ui.Fatal(f"{device}: an Android device is android-<API level>[:<profile>] (android-35, android-34:tablet)")
    api = int(m.group(1))
    if api not in API_LEVELS:
        raise ui.Fatal(f"{device}: Android API levels {', '.join(map(str, sorted(API_LEVELS)))} "
                       f"(android-{DEFAULT_API} is the default)")
    return api


def version_of(device: str) -> int:
    """A running device's or a phone's Android API level as its spec says it (android-30: 30,
    any level), 0 for android (whichever it is)."""
    m = SPEC_RE.match(device or "")
    return int(m.group(1)) if m else 0


def profile_of(device: str) -> str:
    """The device's profile ("" for the default, the environment's own device); ui.Fatal for one
    there's none of."""
    from . import profiles
    m = SPEC_RE.match(device or "")
    pid = (m.group(2) if m else "") or ""
    if pid == profiles.DEFAULT:
        return ""
    if pid:
        try:
            profiles.get(pid)
        except ValueError as e:
            raise ui.Fatal(str(e)) from None
    return pid


def device_spec(api: int, profile: str = "") -> str:
    """A device as wjtest names it: android-35, android-34:tablet."""
    return f"android-{api}" + (f":{profile}" if profile and profile != "phone" else "")


def avd(api: int, profile: str = "") -> str:
    return f"wjtest-{api}" + (f"-{profile}" if profile else "")


def env_name(api: int) -> str:
    """The environment of an Android version: android-emulator, with the emulator's version
    for another than the default (android-emulator+android-emulator=34), one environment each,
    on a computer or a VM."""
    return ENV if api == DEFAULT_API else f"{ENV}+android-emulator={api}"


def env_request(api: int) -> dict:
    """env_name()'s request on this computer. ValueError: not on this computer."""
    from .. import hostenvs
    return hostenvs.request(env_name(api))


def definition() -> dict:
    """The android-emulator toolset's device definition (mobile/drivers.py): its make script,
    start command, presets and limits."""
    from . import drivers
    return drivers.definition(ENV_TOOLSET)


def make_script() -> bytes:
    """The definition's make script (the environment's build runs it for the default preset)."""
    from . import drivers
    return drivers.make_script(definition()).read_bytes()


def _make_vars(api: int, p: dict, name: str, port: int, avd_home: str) -> str:
    """The make script's variables, for the host's shell (avd_home as its shell reads it)."""
    vals = {"AVD": name, "API": str(api), "DEVICE": p["device"], "MEMORY": str(p["memory"]), "CPUS": str(p["cpus"]),
            "STORAGE": str(p["storage"]), "WIDTH": str(p["width"]), "HEIGHT": str(p["height"]),
            "DENSITY": str(p["density"]), "PORT": str(port)}
    return " ".join(f"{k}={shlex.quote(v)}" for k, v in vals.items()) + f" AVD_HOME={avd_home}"


def _timed_out(e: subprocess.TimeoutExpired) -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess(e.cmd, 124, e.stdout or b"", (e.stderr or b"") + b"\n(timed out)")


class VMHost:
    """A device's host that is a VM: commands through its SSH, files with scp. Its device is on
    PORT, with a window in the VM's desktop or headless."""

    port = PORT
    serial = SERIAL
    apks = APKS                         # where APKs go there, under its home
    env = f"export ANDROID_HOME={SDK} ANDROID_SDK_ROOT={SDK} PATH={SDK}/platform-tools:{SDK}/emulator:$PATH; "

    def __init__(self, vm):
        self.vm = vm

    @property
    def where(self) -> str:
        return self.vm.g.ref

    def run(self, command: str, *, data: bytes | None = None, timeout: float | None = 120) -> subprocess.CompletedProcess:
        """A shell command there, its output as bytes."""
        from ..providers.qemu import ssh_env
        try:
            return subprocess.run(self.vm.argv(command), input=data, capture_output=True, env=ssh_env(), timeout=timeout)
        except subprocess.TimeoutExpired as e:
            return _timed_out(e)

    def put(self, local: Path, remote: str) -> bool:
        """A file copied there (remote: under its home)."""
        self.run(f'mkdir -p "$HOME"/{shlex.quote(str(Path(remote).parent))}', timeout=30)
        return self.vm.scp(str(local), f"tester@127.0.0.1:{remote}")

    def path(self, remote: str) -> str:
        """A file there, for its shell."""
        rel = remote.removeprefix("~/")
        return rel if rel.startswith("/") else '"$HOME"/' + shlex.quote(rel)

    def limited(self, seconds: float, script: str) -> str:
        """A script there that ends after `seconds` whatever it waits for (its own timeout: the
        SSH session's end wouldn't stop it)."""
        return f"timeout {int(seconds)} sh -c {shlex.quote(script)}"

    def usable(self) -> tuple[bool, str]:
        """The driver's check of the VM's environment, kept in its layer when it was built
        (drivers.PROBED); a layer built before that is checked now."""
        from . import drivers
        r = self.run(f"cat {drivers.PROBED}/{ENV_TOOLSET} 2>/dev/null", timeout=30)
        said = _text(r).strip()
        if r.returncode == 0 and said:
            return said == "ok", "" if said == "ok" else said
        return drivers.probe(definition(), lambda cmd: self.run(self.env + cmd, timeout=60))

    def launch(self, args: list[str], window: bool, holder: str = "", program: str = "emulator") -> None:
        """The emulator (program, with args) started, detached: in the VM's desktop (X11
        display :0) when there's one and window, else headless; refused when the driver's
        check of its environment failed."""
        ok, why = self.usable()
        if not ok:
            raise ui.Fatal(f"{self.where}: its environment can't run devices: {why}")
        display = ('if [ -S /tmp/.X11-unix/X0 ]; then export DISPLAY=:0 XAUTHORITY="$HOME/.Xauthority"; '
                   'else set -- "$@" -no-window; fi; ') if window else 'set -- "$@" -no-window; '
        # setsid: the emulator, its qemu and their helpers in a process group of their own, kept
        # in PIDFILE for end().
        script = (self.env + "mkdir -p \"$HOME/.cache/wjtest\"; adb start-server >/dev/null 2>&1; "
                  f"set -- {' '.join([*args, '-port', str(self.port)])}; {display}"
                  f"setsid nohup {shlex.quote(program)} \"$@\" </dev/null >\"{LOG}\" 2>&1 & echo $! >\"{PIDFILE}\"; echo started")
        r = self.run(script, timeout=60)
        if r.returncode != 0:
            raise ui.Fatal(f"the emulator didn't start: {_text(r)[-400:]}")

    def log_tail(self) -> str:
        return _text(self.run(f"tail -15 {LOG}", timeout=20))

    def make_profile(self, api: int, profile: str) -> None:
        """The profile's AVD and snapshot in the VM, unless there already (a VM is fresh each
        lease: made at its first start)."""
        if not profile:
            return
        from . import profiles
        name = avd(api, profile)
        if self.run(f'test -d "$HOME/.android/avd/{name}.avd/snapshots/default_boot"', timeout=20).returncode == 0:
            return
        ui.log(f"{device_spec(api, profile)}: making the device (its first boot, about a minute)")
        r = self.run(self.env + _make_vars(api, profiles.get(profile), name, self.port + 2, '"$HOME/.android/avd"')
                     + " sh -s", data=make_script(), timeout=900)
        if r.returncode != 0:
            raise ui.Fatal(f"{device_spec(api, profile)}: the device couldn't be made: {_text(r)[-600:]}")

    def end(self) -> None:
        """The emulator's processes gone, killed if they won't go: its process group (PIDFILE),
        else any of the SDK's emulator processes (its qemu, with a window or headless, runs
        from the SDK's emulator/qemu/); adb's server stopped."""
        # qem[u]: the pattern doesn't match this script's own command line, which has it.
        self.run(f'pg=$(cat "{PIDFILE}" 2>/dev/null); '
                 'alive() { if [ -n "$pg" ]; then pgrep -g "$pg" >/dev/null; else pgrep -f "/emulator/qem[u]/" >/dev/null; fi; }; '
                 'n=0; while alive && [ $n -lt 40 ]; do n=$((n + 1)); sleep 0.5; done; '
                 'if alive; then if [ -n "$pg" ]; then pkill -KILL -g "$pg"; else pkill -KILL -f "/emulator/qem[u]/"; fi; fi; '
                 f'rm -f "{PIDFILE}"; ' + self.env + "adb kill-server >/dev/null 2>&1; true", timeout=60)


def _port_free(port: int) -> bool:
    """Nothing listens on it, nor on the next one (an emulator's adb port), on this computer."""
    for p in (port, port + 1):
        with contextlib.suppress(OSError), socket.create_connection(("127.0.0.1", p), timeout=0.3):
            return False
    return True


QEMU_RE = re.compile(r"^\s*(\d+)\s+(.*?-avd (\S+) -port (\d+)\b.*)$")


def leftovers(avd: str, layout: config.Layout, within: str = "") -> list[int]:
    """Emulators of this AVD running on this computer that no device of wjtest's is (a port no
    record has): the qemu of a device-making step that outlived it. within: only those whose
    program is in that folder (its environment's: another environment has AVDs of the same
    names). [] on Windows (no ps)."""
    if procgroup.WINDOWS:
        return []
    try:
        out = subprocess.run(["ps", "-axo", "pid=,args="], capture_output=True, text=True, timeout=20).stdout
    except (OSError, subprocess.TimeoutExpired):
        return []
    ports = {_port_of(d["serial"]) for d in host_devices(layout)}
    found = []
    for line in out.splitlines():
        m = QEMU_RE.match(line)
        if (m and m.group(3) == avd and int(m.group(4)) not in ports and int(m.group(1)) != os.getpid()
                and (not within or within in m.group(2))):
            found.append(int(m.group(1)))
    return found


def end_leftovers(avd: str, layout: config.Layout, wait_s: float = 0, within: str = "") -> None:
    """leftovers(avd, within) given wait_s to end by themselves, then killed (those this account may)."""
    deadline = time.time() + wait_s
    while (left := leftovers(avd, layout, within)) and time.time() < deadline:
        time.sleep(1)
    for pid in left:
        ui.log(f"ending a leftover emulator of {avd} (process {pid})")
        with contextlib.suppress(OSError):
            os.kill(pid, 9)


def shown_display(dumpsys: str) -> str:
    """The physical id of the display that's on, from dumpsys display ("" without one)."""
    for m in re.finditer(r'uniqueId="local:(\d+)"[^\n]*?, state (\w+)', dumpsys):
        if m.group(2) == "ON":
            return m.group(1)
    return ""


class LocalHost:
    """A device's host that is this computer: the commands run in its android-emulator
    environment (hostenvs.py), the emulator started by wjtest as the user. Each device is an
    instance of the environment, as a VM is of its machine: several run at once (read-only from
    one snapshot), each on its own port, recorded in state/android/devices/<serial>.json (port,
    process group, environment, holder), so a later `wjtest android <cmd> host/<serial>` finds it."""

    env = ""                            # the environment's variables: environ()
    where = "this computer"

    def __init__(self, he, layout: config.Layout | None = None, serial: str = "", kept: str = "", profile: str = ""):
        self.he = he
        self.layout = layout or config.Layout()
        self.dir = self.layout.state / "android"
        self.apks = str(self.dir / "apk")
        self.port = _port_of(serial)            # 0: a device not started yet (launch picks one)
        self.phone = "" if self.port else serial   # a phone's serial (mobile/phones.py): never started or stopped
        rec = (self.saved() or {}) if serial else {}
        self.window = bool(rec.get("window"))      # on the desktop (launch)
        self.holder = str(rec.get("holder") or "")
        if self.phone:
            from . import phones
            self.holder = (phones.holder(self.phone, self.layout) or {}).get("holder", "")
        self.kept = str(rec.get("kept") or kept)    # a kept device's name: its own AVD (kept_dir)
        self.profile = str(rec.get("profile") or profile)   # its profile's own AVD (profiles_dir), "" the default

    @property
    def serial(self) -> str:
        return self.phone or (f"emulator-{self.port}" if self.port else "")

    @classmethod
    def current(cls, layout: config.Layout | None = None, serial: str = "") -> LocalHost:
        """A device running on this computer: that serial's (a phone joined here: its name or
        serial), else the only emulator; ui.Fatal without one, or naming them when several run."""
        from .. import hostenvs
        from . import phones
        layout = layout or config.Layout()
        if serial and (ph := phones.find(serial, layout)):
            return phones.host(layout, ph["serial"], ph.get("env", ""))
        devs = host_devices(layout)
        if serial:
            devs = [d for d in devs if d["serial"] == serial]
            if not devs:
                raise ui.Fatal(f"no Android device {serial} on this computer (wjtest android list)")
        if not devs:
            raise ui.Fatal("no Android device on this computer: wjtest android lease android-35@host")
        if len(devs) > 1:
            raise ui.Fatal("several Android devices run on this computer: name one, "
                           + ", ".join(f"{HOST}/{d['serial']}" for d in devs))
        d = devs[0]
        he = hostenvs.HostEnv(d["env"], hostenvs.root(layout) / d["env"])
        if not he.complete:
            raise ui.Fatal(f"the device's environment {d['env']} isn't there any more: wjtest android down {HOST}/{d['serial']}")
        return cls(he, layout, d["serial"])

    @property
    def record_file(self) -> Path:
        if self.phone:
            from . import phones
            return phones._file(self.phone, self.layout)
        return self.dir / "devices" / f"{self.serial}.json"

    def saved(self) -> dict | None:
        try:
            return json.loads(self.record_file.read_text())
        except (OSError, ValueError):
            return None

    def environ(self) -> dict[str, str]:
        """The environment's variables, HOME a folder of wjtest's: adb and the emulator keep
        files in ~/.android and ~ whatever ANDROID_USER_HOME says (adb's key, the emulator's
        console token and its state)."""
        from .. import hostenvs
        home = self.layout.root / "android" / "home"
        home.mkdir(parents=True, exist_ok=True)
        avds = (kept_dir(self.kept, self.layout) / "avd" if self.kept
                else profiles_dir(self.he) if self.profile else None)
        return {**hostenvs.environ(self.he, layout=self.layout), "HOME": str(home),
                **({"ANDROID_AVD_HOME": str(avds)} if avds else {})}

    def make_profile(self, api: int, profile: str) -> None:
        """The profile's AVD and snapshot in the environment's profiles/, made the first time (and
        again when the profile changed since, while no device runs from it); under a lock, so a
        second start of it waits for the first. Not for a kept device (its own copy)."""
        from . import profiles
        if not profile or self.kept:
            return
        p = profiles.get(profile)
        d = profiles_dir(self.he)
        d.mkdir(parents=True, exist_ok=True)
        name = avd(api, profile)
        stamp_file = d / f"{name}.made"
        want = profiles.stamp(p, api)
        try:
            lock = util.lock_file(d / f"{name}.lock", wait_s=900)
        except BlockingIOError:
            raise ui.Fatal(f"{device_spec(api, profile)} is being made by another start: try again") from None
        with lock:
            have = stamp_file.read_text().strip() if stamp_file.is_file() else ""
            if have == want and (d / f"{name}.avd" / "snapshots" / "default_boot").is_dir():
                return
            if have and any(x["env"] == self.he.name and x.get("profile") == profile for x in host_devices(self.layout)):
                raise ui.Fatal(f"the {profile} profile changed, and a device runs from it as it was: stop it first")
            stamp_file.unlink(missing_ok=True)
            taken = {_port_of(x["serial"]) for x in host_devices(self.layout)}
            port = next((q for q in reversed(HOST_PORTS) if q not in taken and _port_free(q)), 0)
            if not port:
                raise ui.Fatal(f"no free port for the emulator among {HOST_PORTS.start}-{HOST_PORTS.stop - 1}")
            ui.log(f"{device_spec(api, profile)}: making the device (its first boot, about a minute)")
            r = self.run(_make_vars(api, p, name, port, shlex.quote(str(d))) + " sh -s",
                         data=make_script(), timeout=900)
            # Its qemu, a process of its own on macOS, can outlive the script (still saving its
            # snapshot when the script stopped waiting): it ends first, or is ended.
            end_leftovers(name, self.layout, wait_s=300, within=str(self.he.path))
            if r.returncode != 0:
                raise ui.Fatal(f"{device_spec(api, profile)}: the device couldn't be made: {_text(r)[-600:]}")
            stamp_file.write_text(want + "\n")

    def run(self, command: str, *, data: bytes | None = None, timeout: float | None = 120) -> subprocess.CompletedProcess:
        """A shell command in the environment, its output as bytes."""
        from .. import hostenvs
        try:
            return subprocess.run(hostenvs.command(self.he, ["sh", "-c", command]), input=data, capture_output=True,
                                  env=self.environ(), timeout=timeout)
        except subprocess.TimeoutExpired as e:
            return _timed_out(e)

    def popen(self, command: str) -> subprocess.Popen:
        """A shell command in the environment, its output read as it comes (stdout, stderr: pipes)."""
        from .. import hostenvs
        return subprocess.Popen(hostenvs.command(self.he, ["sh", "-c", command]), stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=self.environ())

    def put(self, local: Path, remote: str) -> bool:
        try:
            Path(remote).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(local, remote)
            return True
        except OSError:
            return False

    def path(self, remote: str) -> str:
        return shlex.quote(remote)

    def limited(self, seconds: float, script: str) -> str:
        return f"sh -c {shlex.quote(script)}"          # run()'s timeout ends it (a process here)

    def launch(self, args: list[str], window: bool, holder: str = "", program: str = "emulator") -> None:
        """A new device: the emulator started detached in a process group of its own, on the
        first port of HOST_PORTS no device of wjtest's has and nothing listens on, its adb server
        (the environment's port, shared by the devices) first. Refused when the computer hasn't
        the memory for one more (DEVICE_MB available). With `window`, on this account's desktop
        when it has one (desktop_session; seen on the Screen page), else headless. holder: who
        has it (whoever started it): its input is theirs. Two at once on this computer take
        turns from picking a port to recording it."""
        if self.phone:
            from . import phones
            rec = phones.find(self.phone, self.layout) or {"serial": self.phone, "name": self.phone}
            h = phones.health(rec, self.layout)
            raise ui.Fatal(f"{rec['name']} isn't answering: {h.get('why') or h['state']}")
        (self.dir / "devices").mkdir(parents=True, exist_ok=True)
        try:
            lock = util.lock_file(self.dir / "devices" / ".lock", wait_s=60)
        except BlockingIOError:
            raise ui.Fatal("another Android device is being started on this computer: try again") from None
        from .. import hostenvs
        ok, why = hostenvs.devices_usable(self.he, ENV_TOOLSET, layout=self.layout)    # its driver's check
        if not ok:
            raise ui.Fatal(f"environment {self.he.name} can't run devices: {why}")
        with lock:
            self._launch(args, window, holder, program)

    def _launch(self, args: list[str], window: bool, holder: str, program: str = "emulator") -> None:
        from .. import hostenvs
        from . import profiles
        running = host_devices(self.layout)
        need = profiles.need_mb(profiles.get(self.profile))
        if (free := available_mb()) is not None and free < need:
            raise ui.Fatal(f"not enough memory for another Android device here ({free} MB available, about {need} MB "
                           f"needed; {len(running)} running)")
        if self.kept and any(d["kept"] == self.kept for d in running):
            raise ui.Fatal(f"the kept device {self.kept} runs already: {HOST}/"
                           + next(d["serial"] for d in running if d["kept"] == self.kept))
        taken = {_port_of(d["serial"]) for d in running}
        self.port = next((p for p in HOST_PORTS if p not in taken and _port_free(p)), 0)
        if not self.port:
            raise ui.Fatal(f"no free port for the emulator among {HOST_PORTS.start}-{HOST_PORTS.stop - 1}")
        self.record_file.parent.mkdir(parents=True, exist_ok=True)
        self.run("adb start-server >/dev/null 2>&1", timeout=60)
        log = open(self.dir / f"{self.serial}.log", "wb")    # noqa: SIM115 - the emulator's, after this process
        session = desktop_session() if window else None
        self.window = session is not None
        # Its temporary files (disk overlays) in wjtest's state, not /tmp: a service's private
        # /tmp goes when wjtestd restarts, and the device outlives that.
        tmp = device_tmp(self.serial, self.layout)
        shutil.rmtree(tmp, ignore_errors=True)
        tmp.mkdir(parents=True)
        env = {**self.environ(), **(session or {}), "ANDROID_TMP": str(tmp), "TMPDIR": str(tmp)}
        if "-avd" in args[:-1]:
            end_leftovers(args[args.index("-avd") + 1], self.layout, within=str(self.he.path))
        try:
            p = subprocess.Popen(hostenvs.command(self.he, [program, *args, "-port", str(self.port),
                                                            *([] if self.window else ["-no-window"])]),
                                 env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                                 cwd=self.dir, **procgroup.detached())
        except OSError as e:
            raise ui.Fatal(f"the emulator didn't start: {e}") from None
        finally:
            log.close()
        avd_name = args[args.index("-avd") + 1] if "-avd" in args[:-1] else ""
        m = re.fullmatch(r"wjtest-(\d+)(?:-.+)?", avd_name)
        self.holder = holder
        self.record_file.write_text(json.dumps({"port": self.port, "pgid": p.pid, "env": self.he.name, "kept": self.kept,
                                                "started": time.time(), "window": self.window, "holder": holder,
                                                "profile": self.profile,
                                                "device": device_spec(int(m.group(1)), self.profile) if m else ""}))

    def log_tail(self) -> str:
        with contextlib.suppress(OSError):
            return "\n".join((self.dir / f"{self.serial}.log").read_text(errors="replace").splitlines()[-15:])
        return ""

    def end(self) -> None:
        """The emulator's process group gone (asked to end after it had time to end by itself,
        then killed: procgroup.end), its record removed; wjtest's adb server stopped with the last device (but for
        phones joined here: it's theirs too). A phone: nothing (never turned off)."""
        if self.phone:
            return
        rec = self.saved() or {}
        pg = rec.get("pgid")
        for _ in range(240 if self.kept else 40):            # a kept device saves its state first
            if not _group_alive(pg):
                break
            time.sleep(0.5)
        for force in (False, True):
            if not _group_alive(pg):
                break
            procgroup.end(pg, force)
            for _ in range(20):
                if not _group_alive(pg):
                    break
                time.sleep(0.5)
        self.record_file.unlink(missing_ok=True)
        (self.dir / f"{self.serial}.log").unlink(missing_ok=True)
        shutil.rmtree(device_tmp(self.serial, self.layout), ignore_errors=True)
        from . import phones
        if not host_devices(self.layout) and not phones.joined(self.layout):
            self.run("adb kill-server >/dev/null 2>&1; true", timeout=30)


def on_host(api: int, layout: config.Layout | None = None, kept: str = "", owner: str = "", profile: str = "") -> Device:
    """A device on this computer (not started), in the android-emulator environment of its
    Android version, built first when missing (its licence as for any build). profile: its
    hardware (profiles.py; "" the environment's own device), made at its first start. kept: a
    kept device's name, made from the profile's device the first time (owner: whose).
    Physical's setting decides whether this computer may be used ([engines] physical)."""
    from .. import hostenvs
    from ..catalog import engines
    engines.refuse_off("devices")
    layout = layout or config.Layout()
    try:
        req = env_request(api)
        hostenvs.plan(req)
    except ValueError as e:
        raise ui.Fatal(f"{device_spec(api, profile)}@host: {e}") from None
    he = hostenvs.build(req, layout)
    return _host_device(he, api, layout, kept, owner, profile)


def _host_device(he, api: int, layout: config.Layout, kept: str, owner: str, profile: str) -> Device:
    host = LocalHost(he, layout, profile=profile)
    if kept:
        host.make_profile(api, profile)             # a kept device is a copy of the profile's
        host.kept = _kept_ready(he, api, kept, owner, layout, profile)
    return Device(host, api, profile)


def _kept_ready(he, api: int, kept: str, owner: str, layout: config.Layout, profile: str = "") -> str:
    """A kept device's name, made first when there's none so named (ui.Fatal: it can't be, or
    the one so named is another device's)."""
    if not kept:
        return ""
    have = next((k for k in kept_devices(layout) if k["name"] == kept), None)
    if have is None:
        try:
            keep_device(he, api, kept, owner, layout, profile)
        except ValueError as e:
            raise ui.Fatal(str(e)) from None
    elif have.get("device") != device_spec(api, profile):
        raise ui.Fatal(f"the kept device {kept} is an {have.get('device')}, not {device_spec(api, profile)}")
    return kept


def profiles_dir(he) -> Path:
    """The environment's devices of other profiles than its own (removed with it)."""
    return he.path / "profiles"


DEVICE_MB = 3072                    # what a device on a host takes (the emulator, its guest's memory)


# ---- kept devices: an AVD of their own, its state kept between starts --------------------------

KEPT_NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")


def kept_dir(name: str, layout: config.Layout | None = None) -> Path:
    return (layout or config.Layout()).root / "android" / "kept" / name


def kept_devices(layout: config.Layout | None = None) -> list[dict]:
    """The kept devices on this computer: [{name, device, env, made, owner, bytes}]."""
    root = (layout or config.Layout()).root / "android" / "kept"
    out = []
    for f in sorted(root.glob("*/kept.json")) if root.is_dir() else []:
        with contextlib.suppress(OSError, ValueError):
            out.append({**json.loads(f.read_text()), "name": f.parent.name})
    return out


def keep_device(he, api: int, name: str, owner: str, layout: config.Layout | None = None, profile: str = "") -> Path:
    """A kept device made: the AVD of the environment's device, or of the profile's (made
    already: LocalHost.make_profile), with its clean, booted snapshot, copied into a folder of its
    own (a copy-on-write clone where the file system has them), so what is done on it lasts.
    ValueError: a bad name, or one taken."""
    from .. import hostenvs
    layout = layout or config.Layout()
    if not KEPT_NAME.match(name):
        raise ValueError(f"{name!r}: a kept device's name is lower-case letters, digits and -")
    d = kept_dir(name, layout)
    if (d / "kept.json").exists():
        raise ValueError(f"a kept device {name} exists already")
    src_home = (profiles_dir(he) if profile else Path(hostenvs.environ(he, layout=layout).get("ANDROID_AVD_HOME", "")))
    a = avd(api, profile)
    if not (src_home / f"{a}.avd").is_dir():
        raise ValueError(f"the environment {he.name} has no device {a} to copy")
    tmp = d.with_name(f".{name}.part")
    hostenvs.remove_tree(tmp)
    (tmp / "avd").mkdir(parents=True)
    clone = ["cp", "-cR"] if sys.platform == "darwin" else ["cp", "-a", "--reflink=auto"]
    r = subprocess.run([*clone, str(src_home / f"{a}.avd"), str(tmp / "avd" / f"{a}.avd")], capture_output=True, text=True)
    if r.returncode != 0:
        hostenvs.remove_tree(tmp)
        raise ValueError(f"the device couldn't be copied: {r.stderr.strip()[-300:]}")
    ini = (src_home / f"{a}.ini").read_text()
    ini = re.sub(r"(?m)^path=.*$", f"path={d / 'avd' / f'{a}.avd'}", ini)
    (tmp / "avd" / f"{a}.ini").write_text(ini)
    (tmp / "kept.json").write_text(json.dumps({"device": device_spec(api, profile), "env": he.name, "made": time.time(),
                                               "owner": owner}))
    tmp.rename(d)
    return d


def forget_kept(name: str, layout: config.Layout | None = None) -> None:
    """A kept device removed, with all that was done on it. ValueError: none so named, or it runs."""
    from .. import hostenvs
    layout = layout or config.Layout()
    if not (kept_dir(name, layout) / "kept.json").exists():
        raise ValueError(f"no kept device {name}")
    if any(d["kept"] == name for d in host_devices(layout)):
        raise ValueError(f"the kept device {name} runs: stop it first")
    hostenvs.remove_tree(kept_dir(name, layout))


def installed_on_host(api: int, layout: config.Layout | None = None, kept: str = "", owner: str = "",
                      profile: str = "") -> Device:
    """A device on this computer (not started) from the android-emulator environment of its
    Android version as installed already (never built here: a build is a job, POST /hostenvs);
    ui.Fatal without it. kept, owner, profile: as on_host's."""
    from .. import hostenvs
    from ..catalog import engines
    engines.refuse_off("devices")
    layout = layout or config.Layout()
    try:
        he = hostenvs.get(env_request(api), layout)
    except ValueError as e:
        raise ui.Fatal(f"{device_spec(api, profile)}@host: {e}") from None
    if not he.complete:
        raise ui.Fatal(f"{VERSION_NAMES.get(api, api)} (API {api}) isn't installed on this computer: "
                       "install it first (Physical › Add environment…)")
    return _host_device(he, api, layout, kept, owner, profile)


def installed_apis(layout: config.Layout | None = None) -> dict[int, str]:
    """The Android versions with their environment installed here: {api: its environment's name}."""
    from .. import hostenvs
    out = {}
    for api in API_LEVELS:
        with contextlib.suppress(ValueError, OSError):
            he = hostenvs.get(env_request(api), layout)
            if he.complete:
                out[api] = he.name
    return out


def _port_of(serial: str) -> int:
    m = re.fullmatch(r"emulator-(\d+)", serial or "")
    return int(m.group(1)) if m else 0


def available_mb() -> int | None:
    """The memory this computer has free for more (MB), as the desktop widget reads it; None
    when it can't say."""
    from ..desktop import sysstat
    mem = sysstat.Sampler()._mem()
    return (mem[1] - mem[0]) // 2**20 if mem else None


# A desktop session's variables, for a window on it (as checks/sessionrec.py records them).
SESSION_VARS = ("DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY", "DBUS_SESSION_BUS_ADDRESS", "XDG_RUNTIME_DIR",
                "XDG_SESSION_TYPE", "XDG_CURRENT_DESKTOP")


def desktop_session(proc: Path = Path("/proc")) -> dict[str, str] | None:
    """This account's desktop session, for a window on it; None without one. macOS: the GUI
    session this process runs in (launchctl's manager is Aqua: a node's daemon in its user's
    login session), no variables needed. Linux: the variables of one of the account's
    processes in a desktop session (not one of SSH's), the one with the most of them (a
    desktop's own processes have more than what started it)."""
    if sys.platform == "darwin":
        r = subprocess.run(["launchctl", "managername"], capture_output=True, text=True)
        return {} if r.stdout.strip() == "Aqua" else None
    if not sys.platform.startswith("linux"):
        return None
    best: dict[str, str] | None = None
    uid = os.getuid()
    for d in proc.iterdir() if proc.is_dir() else []:
        if not d.name.isdigit():
            continue
        try:
            if d.stat().st_uid != uid:
                continue
            raw = (d / "environ").read_bytes()
        except OSError:
            continue
        env = dict(x.split("=", 1) for x in raw.decode(errors="replace").split("\0") if "=" in x)
        if "SSH_CONNECTION" in env or "XDG_SESSION_TYPE" not in env or not (env.get("DISPLAY") or env.get("WAYLAND_DISPLAY")):
            continue
        got = {k: env[k] for k in SESSION_VARS if env.get(k)}
        if best is None or len(got) > len(best):
            best = got
    return best


def host_devices(layout: config.Layout | None = None) -> list[dict]:
    """The devices running on this computer, by port: [{serial, device, env, started, window,
    holder, kept, profile, pgid (the emulator's process group)}]. A record whose emulator is gone (the computer restarted, it was killed) is removed."""
    d = (layout or config.Layout()).state / "android" / "devices"
    out = []
    for f in sorted(d.glob("emulator-*.json")) if d.is_dir() else []:
        try:
            rec = json.loads(f.read_text())
        except (OSError, ValueError):
            continue
        if not rec.get("port") or not _group_alive(rec.get("pgid")):
            with contextlib.suppress(OSError):
                f.unlink()
            shutil.rmtree(d.parent / "tmp" / f.stem, ignore_errors=True)
            continue
        out.append({"serial": f"emulator-{rec['port']}", "device": rec.get("device") or "", "env": rec.get("env") or "",
                    "started": rec.get("started"), "window": bool(rec.get("window")), "holder": rec.get("holder") or "",
                    "kept": rec.get("kept") or "", "profile": rec.get("profile") or "", "pgid": rec.get("pgid")})
    return sorted(out, key=lambda x: _port_of(x["serial"]))


def host_device(which: str, layout: config.Layout | None = None) -> dict | None:
    """A device here by its serial: an emulator running (host_devices' record), or a phone
    joined here by its name or serial ({serial, device, env, holder, phone: its name, ...},
    plugged in or not); None for neither."""
    from . import phones
    layout = layout or config.Layout()
    if rec := next((d for d in host_devices(layout) if d["serial"] == which), None):
        return rec
    ph = phones.find(which, layout)
    if ph is None:
        return None
    h = phones.holder(ph["serial"], layout) or {}
    return {"serial": ph["serial"], "device": phones.device_spec(ph), "env": ph.get("env", ""), "started": ph.get("added"),
            "window": False, "holder": h.get("holder", ""), "kept": "", "profile": "", "pgid": None, "phone": ph["name"],
            "model": " ".join(x for x in (ph.get("make", ""), ph.get("model", "")) if x)}


def device_tmp(serial: str, layout: config.Layout | None = None) -> Path:
    """The emulator's own temporary folder (ANDROID_TMP), one for each running device."""
    return (layout or config.Layout()).state / "android" / "tmp" / serial


def stop_host_device(serial: str, layout: config.Layout | None = None) -> None:
    """The device of that serial on this computer stopped (wjtest android down host/<serial>).
    ValueError: none runs so."""
    layout = layout or config.Layout()
    if serial not in {d["serial"] for d in host_devices(layout)}:
        raise ValueError(f"no device {serial} runs on this computer")
    Device(LocalHost.current(layout, serial)).stop()


def _group_alive(pgid) -> bool:
    """Whether a process of the emulator's group runs (procgroup.alive)."""
    return procgroup.alive(pgid)


def _text(r: subprocess.CompletedProcess) -> str:
    return ((r.stdout or b"") + (r.stderr or b"")).decode(errors="replace").strip()


class Device:
    """The emulator's device on a host, by its adb serial."""

    def __init__(self, host, api: int = DEFAULT_API, profile: str = ""):
        self.host, self.api, self.profile = host, api, profile

    @property
    def serial(self) -> str:
        return self.host.serial

    @property
    def env(self) -> str:
        return self.host.env

    def adb(self, *args: str, data: bytes | None = None, timeout: float | None = 120) -> subprocess.CompletedProcess:
        """adb for this device, each argument as it is."""
        return self.host.run(self.env + f"adb -s {self.serial} " + " ".join(shlex.quote(a) for a in args),
                             data=data, timeout=timeout)

    def shell(self, command: str, timeout: float | None = 120) -> subprocess.CompletedProcess:
        """A command in the device's own shell (one string, as its sh reads it)."""
        return self.adb("shell", command, timeout=timeout)

    def shell_out(self, command: str, timeout: float | None = 120) -> str:
        return (self.shell(command, timeout).stdout or b"").decode(errors="replace").replace("\r", "").strip()

    # ---- its life ---------------------------------------------------------------------------------

    def booted(self) -> bool:
        return self.shell_out("getprop sys.boot_completed", timeout=15) == "1"

    def start(self, window: bool = True, timeout: float = BOOT_S, holder: str = "", end_failed: bool = False) -> float:
        """The emulator started from the device's snapshot and booted: the seconds it took.
        Read-only (nothing it does kept), but for a kept device on this computer, which saves
        its state when stopped. window: in the host's desktop where it has one (a VM's), else headless. holder:
        whose it is (a device on this computer). end_failed: an emulator this call started that
        doesn't finish booting is stopped before ui.Fatal says so (else it is left to look at)."""
        t0 = time.time()
        if self.host.serial and self.booted():
            return 0.0
        self.host.make_profile(self.api, self.profile)
        # The toolset's start command (its device definition); the host adds the port and the window.
        from . import drivers
        argv = drivers.start_args(definition(), avd(self.api, self.profile), read_only=not getattr(self.host, "kept", ""))
        self.host.launch(argv[1:], window, holder, program=argv[0])
        # Booted, and its shared storage (/sdcard) mounted, which comes a moment after.
        wait = (self.env + f"adb -s {self.serial} wait-for-device; n=0; "
                f"until [ \"$(adb -s {self.serial} shell {shlex.quote(BOOTED)} 2>/dev/null | tr -d '\\r')\" = 1s ]; do "
                f"n=$((n + 1)); [ $n -lt {int(timeout * 2)} ] || exit 1; sleep 0.5; done")
        r = self.host.run(self.host.limited(timeout, wait), timeout=timeout + 30)
        if r.returncode != 0:
            why = f"the device didn't finish booting in {int(timeout)} s; the emulator's log ends:\n{self.host.log_tail()}"
            if end_failed:
                with contextlib.suppress(Exception):
                    self.stop()
            raise ui.Fatal(why)
        return time.time() - t0

    def stop(self) -> None:
        """The emulator stopped, killed if it won't go: read-only, nothing to save; a kept
        device saves its state (its snapshot) as it ends. A phone: left as it is."""
        if getattr(self.host, "phone", ""):
            return
        self.adb("emu", "kill", timeout=20)
        self.host.end()

    # ---- apps -------------------------------------------------------------------------------------

    def packages(self) -> set[str]:
        """The packages on the device; ui.Fatal when it can't say (a device that isn't
        answering): never an empty list that would make every package look new."""
        r = self.shell("pm list packages")
        out = (r.stdout or b"").decode(errors="replace").replace("\r", "")
        got = {x.removeprefix("package:").strip() for x in out.splitlines() if x.startswith("package:")}
        if r.returncode != 0 or not got:
            raise ui.Fatal(f"the device's packages: pm list packages failed: {_text(r)[-300:] or 'no answer'}")
        return got

    def push(self, apk: Path) -> str:
        """An APK copied into the host, under a name wjtest gives it (its content's hash: no
        quoting to get wrong): its path there, relative to the home. "" if the copy failed."""
        h = hashlib.sha256()
        with open(apk, "rb") as f:
            for block in iter(lambda: f.read(1 << 20), b""):
                h.update(block)
        dest = f"{self.host.apks}/{h.hexdigest()[:16]}.apk"
        return dest if self.host.put(apk, dest) else ""

    def install(self, remote_apk: str) -> tuple[int, str]:
        """An APK in the host's file system installed (replacing one there, its runtime
        permissions granted). remote_apk: a path there (in a VM: relative to its home, or ~/...)."""
        r = self.host.run(self.env + f"adb -s {self.serial} install -r -g {self.host.path(remote_apk)}", timeout=300)
        return r.returncode, _text(r)

    def launcher(self, package: str) -> str:
        """The package's launcher activity (package/.Activity), "" if it has none."""
        out = self.shell_out("cmd package resolve-activity --brief -a android.intent.action.MAIN "
                             f"-c android.intent.category.LAUNCHER {shlex.quote(package)}")
        last = out.splitlines()[-1].strip() if out else ""
        return last if "/" in last else ""

    def start_app(self, component: str) -> tuple[int, str]:
        r = self.shell(f"am start -W -n {shlex.quote(component)}", timeout=60)
        out = _text(r)
        return (1 if "Error" in out or r.returncode else 0), out

    def apk_package(self, remote_apk: str) -> str:
        """The package an APK in the host's file system holds, read by the SDK's aapt2 (its
        build-tools); "" when there's none to ask."""
        q = self.host.path(remote_apk)
        r = self.host.run(self.env + f'for a in "$ANDROID_HOME"/build-tools/*/aapt2; do [ -x "$a" ] && "$a" dump packagename {q} '
                          "&& exit 0; done; exit 1", timeout=60)
        out = _text(r).strip().splitlines()
        return out[-1].strip() if r.returncode == 0 and out and re.fullmatch(r"[\w.]+", out[-1].strip()) else ""

    def open_apk(self, apk: Path) -> dict:
        """An APK on this computer installed on the device (replacing the one there) and its
        launcher activity started, as a person opens it: {package, component}. ui.Fatal says
        what failed."""
        before = self.packages()
        remote = self.push(apk)
        if not remote:
            raise ui.Fatal(f"{apk.name} couldn't be copied to {self.host.where}")
        rc, out = self.install(remote)
        if rc != 0:
            raise ui.Fatal(f"adb install {apk.name}: {out.strip()[-300:]}")
        new = sorted(self.packages() - before)
        package = self.apk_package(remote) or (new[0] if len(new) == 1 else "")
        if not package:
            raise ui.Fatal(f"{apk.name} is installed, but its package couldn't be told (start it on the device)")
        component = self.launcher(package)
        if not component:
            raise ui.Fatal(f"{package} is installed; it has no launcher activity to start")
        rc, out = self.start_app(component)
        if rc != 0:
            raise ui.Fatal(f"{component} didn't start: {out.strip()[-300:]}")
        return {"package": package, "component": component}

    def stop_app(self, package: str) -> None:
        self.shell(f"am force-stop {shlex.quote(package)}")

    # ---- the device page's (Running › a device) ------------------------------------------------

    def apps(self) -> list[dict]:
        """The apps installed on it (not the system's): {package, uid, version, running}."""
        out = self.shell_out("pm list packages -3 -U | while read l; do p=${l#package:}; p=${p%% *}; u=${l##*uid:}; "
                             "v=$(dumpsys package $p | grep -m1 versionName= | sed 's/.*versionName=//'); "
                             'echo "$p|$u|$v|$(pidof $p)"; done', timeout=60)
        rows = []
        for line in out.splitlines():
            parts = line.split("|")
            if len(parts) == 4 and re.fullmatch(r"[\w.]+", parts[0]):
                rows.append({"package": parts[0], "uid": parts[1] if parts[1].isdigit() else "", "version": parts[2].strip(),
                             "running": bool(parts[3].strip())})
        return sorted(rows, key=lambda r: r["package"])

    def app_action(self, package: str, action: str) -> str:
        """launch | stop | clear | uninstall an app: what the device said; ui.Fatal when it failed."""
        q = shlex.quote(package)
        if action == "launch":
            comp = self.launcher(package)
            if not comp:
                raise ui.Fatal(f"{package} has no launcher activity")
            rc, out = self.start_app(comp)
            if rc:
                raise ui.Fatal(f"{package}: {out.strip()[-300:]}")
            return comp
        cmd = {"stop": f"am force-stop {q}", "clear": f"pm clear {q}", "uninstall": f"pm uninstall {q}"}.get(action)
        if not cmd:
            raise ui.Fatal(f"{action}: launch, stop, clear or uninstall")
        r = self.shell(cmd, timeout=120)
        out = _text(r).strip()
        if r.returncode or (action != "stop" and "Success" not in out):
            raise ui.Fatal(f"{package}: {out[-300:] or f'exit status {r.returncode}'}")
        return out

    def permissions(self, package: str) -> list[dict]:
        """The runtime permissions an app asks for (the ones a person grants), as Android has
        them now: [{name, granted}]."""
        return permissions(self.shell_out(f"dumpsys package {shlex.quote(package)}", timeout=30))

    def set_permission(self, package: str, name: str, granted: bool) -> None:
        """A runtime permission granted or revoked (pm grant / revoke); ui.Fatal if Android
        refused (one the app doesn't ask for, or not a runtime one)."""
        r = self.shell(f"pm {'grant' if granted else 'revoke'} {shlex.quote(package)} {shlex.quote(name)}", timeout=30)
        if r.returncode:
            out = _text(r)
            m = re.search(r"\b[\w.]*Exception: (.+)", out)
            raise ui.Fatal(f"{name}: {(m.group(1) if m else out.strip() or f'exit status {r.returncode}')[:300]}")

    def crash_reports(self, lines: int = 2000) -> list[dict]:
        """Every app crash in the crash log, newest first (crash_reports()), each with why its
        app's last process ended as Android recorded it (exit-info), when it has that."""
        found = crash_reports(self.shell_out(f"logcat -d -b crash -v threadtime -t {lines}", timeout=30))
        why: dict[str, str] = {}
        for c in found:
            if c["package"] and c["package"] not in why:
                why[c["package"]] = self.exit_reason(c["package"])
            c["exit_reason"] = why.get(c["package"], "")
        return found

    def emulator_state(self) -> dict:
        """What the Emulator tab shows: the battery, the network switches, the display's
        settings and the snapshots (the console's list)."""
        out = self.shell_out("dumpsys battery | grep -E '^  (AC powered|level):'; echo airplane=$(cmd connectivity airplane-mode); "
                             "echo wifi=$(settings get global wifi_on); echo data=$(settings get global mobile_data); "
                             "echo night=$(cmd uimode night); echo font=$(settings get system font_scale); wm density", timeout=30)

        def val(k: str) -> str:
            m = re.search(rf"^\s*{k}[:=]\s*(.*)$", out, re.M)
            return m.group(1).strip() if m else ""
        dens = re.search(r"Physical density: (\d+)", out)
        over = re.search(r"Override density: (\d+)", out)
        snaps = self.adb("emu", "avd", "snapshot", "list", timeout=30)
        names = [m.group(1) for m in re.finditer(r"^--\s+(\S+)\s", _text(snaps), re.M)] if snaps.returncode == 0 else []
        return {"battery": {"level": int(val("level")) if val("level").isdigit() else None, "ac": val("AC powered") == "true"},
                "airplane": val("airplane") == "enabled", "wifi": val("wifi") not in ("0", ""), "data": val("data") not in ("0", ""),
                "night": val("night").endswith("yes"), "font_scale": val("font") if val("font") not in ("", "null") else "1.0",
                "density": {"physical": int(dens.group(1)) if dens else None, "override": int(over.group(1)) if over else None},
                "snapshots": names}

    def emulator(self, action: str, value: str = "") -> str:
        """One of the Emulator tab's controls (EMULATOR_ACTIONS), its value checked first: what
        the device or the emulator's console said. ui.Fatal for a value it doesn't take, or
        when the device refused."""
        cmd = emulator_command(action, value)
        if cmd[0] == "emu":
            r = self.adb(*cmd, timeout=60)
            out = _text(r).strip()
            if r.returncode or re.search(r"^KO\b", out, re.M):
                raise ui.Fatal(f"{action}: {out[-300:] or f'exit status {r.returncode}'}")
            return out
        r = self.shell(cmd[1], timeout=60)
        out = _text(r).strip()
        bad = re.search(r"^(?:Error|Exception|Failure)\b.*$", out, re.M)
        if r.returncode or (bad and not re.search(r"^Status: ok$", out, re.M)):
            raise ui.Fatal(f"{action}: {(bad.group(0) if bad else out[-300:]) or f'exit status {r.returncode}'}")
        return out

    def record(self, seconds: int) -> bytes:
        """The screen recorded for that many seconds (screenrecord, at most RECORD_MAX): the MP4."""
        seconds = max(1, min(int(seconds), RECORD_MAX))
        r = self.shell(f"screenrecord --time-limit {seconds} /sdcard/wjtest-rec.mp4", timeout=seconds + 30)
        if r.returncode:
            raise ui.Fatal(f"screenrecord: {_text(r).strip()[-300:]}")
        got = self.adb("exec-out", "cat /sdcard/wjtest-rec.mp4; rm -f /sdcard/wjtest-rec.mp4", timeout=60)
        if got.returncode or len(got.stdout or b"") < 100:
            raise ui.Fatal("screenrecord left no recording")
        return got.stdout

    def play(self, steps: list[dict]) -> dict:
        """parse_steps' steps on the touch screen, as a VM's screen takes a mouse's: a click is
        a tap (double: two; right: a long press), a drag a swipe, a scroll a swipe of an eighth
        of the screen per step, up or down; type and key as on a keyboard. {width, height}: the
        screen's pixels, the picture `shot` takes."""
        size = self.size() or (0, 0)
        for st in steps:
            kind = st["do"]
            if kind == "click":
                x, y = st["x"], st["y"]
                if st["button"] == 2:
                    raise ui.Fatal("a touch screen has no middle button: a click is a tap, a right click a long press")
                cmd = (f"input swipe {x} {y} {x} {y} 700" if st["button"] == 3
                       else f"input tap {x} {y}; input tap {x} {y}" if st["double"] else f"input tap {x} {y}")
            elif kind == "move":
                raise ui.Fatal("a touch screen has no pointer to move: click (a tap) or drag (a swipe)")
            elif kind == "drag":
                cmd = f"input swipe {st['x']} {st['y']} {st['x2']} {st['y2']} 500"
            elif kind == "scroll":
                # Further down (down): the finger moves up, the page with it.
                h = size[1] or 2000
                dy = min(h // 8 * st["times"], h - 1)
                y2 = max(0, st["y"] - dy) if st["down"] else min(h - 1, st["y"] + dy)
                cmd = f"input swipe {st['x']} {st['y']} {st['x']} {y2} {200 + 60 * min(st['times'], 10)}"
            elif kind == "type":
                self.text(st["text"])
                continue
            elif kind == "key":
                cmd = st["command"]
            elif kind == "wait":
                time.sleep(st["s"])
                continue
            else:
                raise ui.Fatal(f"{kind}: not a step a phone takes")
            r = self.shell(cmd, timeout=60)
            if r.returncode:
                raise ui.Fatal(f"{kind}: {_text(r).strip()[-300:] or f'exit status {r.returncode}'}")
        return {"width": size[0], "height": size[1]}

    def activities(self) -> list[dict]:
        """What `wjtest windows` lists for a phone: its tasks' activities, the one in front
        first (active): {title: the activity, app: its package, active}."""
        out = self.shell_out("dumpsys activity activities", timeout=30)
        top = re.search(r"(?:topResumedActivity|mResumedActivity|ResumedActivity)[:=].*? ([\w.]+)/([\w.$]+)", out)
        found, seen = [], set()
        for m in re.finditer(r"\* Hist[^:]*:\s*ActivityRecord\{\S+ \S+ ([\w.]+)/([\w.$]+)", out):
            pkg, act = m.group(1), m.group(2)
            full = act if not act.startswith(".") else pkg + act
            if (pkg, full) not in seen:
                seen.add((pkg, full))
                found.append({"title": full, "app": pkg, "active": False})
        if top:
            pkg, act = top.group(1), top.group(2)
            full = act if not act.startswith(".") else pkg + act
            for f in found:
                f["active"] = (f["app"], f["title"]) == (pkg, full)
            if not any(f["active"] for f in found):
                found.insert(0, {"title": full, "app": pkg, "active": True})
        return sorted(found, key=lambda f: not f["active"])

    def rotate(self) -> dict:
        """The screen's rotation locked a quarter further, clockwise (the window manager's
        user rotation): {rotation: what it's locked to, shown: the display's now}, each 0-3. An
        app in front that keeps its own orientation (a phone's home screen) leaves shown as it
        was; the lock applies to the next that doesn't."""
        m = re.search(r"lock (\d)", self.shell_out("cmd window user-rotation", timeout=20))
        nxt = (int(m.group(1)) + 1) % 4 if m else 1
        r = self.shell(f"cmd window user-rotation lock {nxt}", timeout=20)
        if r.returncode:
            raise ui.Fatal(f"rotating {self.serial}: {_text(r).strip()[-200:]}")
        time.sleep(0.8)
        shown = re.search(r"mCurrentRotation=ROTATION_(\d+)", self.shell_out("dumpsys window displays", timeout=20))
        return {"rotation": nxt, "shown": int(shown.group(1)) // 90 if shown else nxt}

    def pid(self, package: str) -> str:
        return self.shell_out(f"pidof {shlex.quote(package)}", timeout=20)

    def crash_log(self, package: str, lines: int = 500) -> list[str]:
        """The package's crashes in the crash log: every line of the processes that reported
        one of its crashes (a Java one: "Process: <package>, PID: <n>"; a native one: crash_dump's
        ">>> <package> <<<"), so the exception and its stack, not only the lines naming it. []
        when there's none."""
        return crashes(self.shell_out(f"logcat -d -b crash -v threadtime -t {lines}", timeout=30), package)

    def exit_reason(self, package: str) -> str:
        """Why the package's last process ended, as Android recorded it (dumpsys activity
        exit-info: APP CRASH(EXCEPTION), ANR, LOW MEMORY, EXIT SELF, ...), "" if it didn't."""
        return exit_reason(self.shell_out(f"dumpsys activity exit-info {shlex.quote(package)}", timeout=30))

    def log(self, package: str = "", lines: int = 200) -> str:
        """The device's log, the package's own while it runs (one that doesn't: the whole log,
        and a warning that says so)."""
        if package:
            pid = self.pid(package)
            if pid:
                return self.shell_out(f"logcat -d -t {lines} --pid {pid.split()[0]}", timeout=30)
            ui.warn(f"{package} isn't running: the whole log")
        return self.shell_out(f"logcat -d -t {lines}", timeout=30)

    # ---- its screen -------------------------------------------------------------------------------

    def screen_png(self, timeout: float = 60) -> bytes:
        """The screen as a PNG, at the device's own size (b"" when it gives none). A device of
        several displays (a foldable's inner and outer): the one that's on."""
        r = self.adb("exec-out", "screencap", "-p", timeout=timeout)
        if not (r.stdout or b"").startswith(b"\x89PNG"):
            on = shown_display(self.shell_out("dumpsys display", timeout=20))
            if on:
                r = self.adb("exec-out", "screencap", "-p", "-d", on, timeout=timeout)
        return r.stdout if r.returncode == 0 and (r.stdout or b"").startswith(b"\x89PNG") else b""

    def screencap(self, dest: Path) -> bool:
        """The screen as a PNG file (screen_png)."""
        png = self.screen_png()
        if not png:
            return False
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(png)
        return True

    def size(self) -> tuple[int, int] | None:
        """The screen's size in pixels: its override (wm size) if it has one, else its own."""
        sizes = re.findall(r"(\d+)x(\d+)", self.shell_out("wm size", timeout=20))
        return (int(sizes[-1][0]), int(sizes[-1][1])) if sizes else None

    def tap(self, x: int, y: int) -> None:
        self.shell(f"input tap {int(x)} {int(y)}")

    def swipe(self, x: int, y: int, x2: int, y2: int, ms: int = 300) -> None:
        self.shell(f"input swipe {int(x)} {int(y)} {int(x2)} {int(y2)} {int(ms)}")

    def text(self, s: str) -> None:
        """Typed into what has focus: `input text` (%s is its space), a newline as Enter."""
        for part in re.split(r"(\n)", s):
            if part == "\n":
                self.key("enter")
            elif part:
                self.shell("input text " + shlex.quote(part.replace(" ", "%s")))

    def key(self, name: str) -> None:
        """A key, or a combination (ctrl+a), as key_command takes it; ui.Fatal for another."""
        self.shell(key_command(name))

    def keyboard(self) -> list[int] | None:
        """Where the on-screen keyboard is while it's shown: [x1, y1, x2, y2]. It's a window of
        its own, not in the UI tree (dump), and covers what's below it there."""
        out = self.shell_out("dumpsys input_method | grep -c 'mInputShown=true'; "
                             "dumpsys window InputMethod | grep 'touchable region='", timeout=20)
        m = re.search(r"touchable region=SkRegion\(\((\d+),(\d+),(\d+),(\d+)\)", out)
        return [int(v) for v in m.groups()] if m and out.strip().startswith(("1", "2", "3")) else None

    def dump(self) -> str:
        """The UI tree (uiautomator's XML) of what's on the screen now."""
        r = self.shell("uiautomator dump /sdcard/wjtest-ui.xml >/dev/null && cat /sdcard/wjtest-ui.xml", timeout=60)
        out = (r.stdout or b"").decode(errors="replace")
        start = out.find("<?xml")
        if start < 0:
            raise ui.Fatal(f"uiautomator gave no tree: {_text(r)[-300:]}")
        return out[start:out.rfind(">") + 1]


# ---- why an app ended --------------------------------------------------------------------------------

THREADTIME_RE = re.compile(r"^\S+\s+\S+\s+(\d+)\s+\d+\s")      # logcat -v threadtime: date time pid tid ...


def crashes(log: str, package: str) -> list[str]:
    """The lines of a crash log (logcat -v threadtime) from the processes that reported the
    package's crashes: its own (Java's AndroidRuntime, "Process: <package>, PID: <n>") and
    crash_dump's for its native ones (">>> <package> <<<")."""
    rows = [x for x in log.splitlines() if x.strip()]
    pids = set(re.findall(rf"Process: {re.escape(package)}, PID: (\d+)", log))
    for x in rows:
        if f">>> {package} <<<" in x and (m := THREADTIME_RE.match(x)):
            pids.add(m.group(1))
    return [x for x in rows if (m := THREADTIME_RE.match(x)) and m.group(1) in pids]


def exit_reason(dump: str) -> str:
    """The most recent exit's reason in `dumpsys activity exit-info <package>`, with its
    description: "APP CRASH(EXCEPTION): crash"; "" when there's none."""
    m = re.search(r"reason=\d+ \((.*?)\) subreason", dump)
    if not m:
        return ""
    # Its description runs to the fields after it on the line (state=, trace=), or the line's end.
    d = re.search(r"description=(.*?)(?:\s+(?:state|trace)=|$)", dump[m.end():], re.M)
    desc = d.group(1).strip() if d else ""
    return m.group(1) + (f": {desc}" if desc and desc != "null" else "")


def permissions(dump: str) -> list[dict]:
    """The runtime permissions in `dumpsys package <package>` (its "runtime permissions:" lists,
    the user's), each once: [{name, granted}]."""
    out: dict[str, bool] = {}
    for block in re.finditer(r"^(\s*)runtime permissions:\n((?:\1\s+\S.*\n?)*)", dump, re.M):
        for m in re.finditer(r"^\s+([\w.]+): granted=(true|false)", block.group(2), re.M):
            out.setdefault(m.group(1), m.group(2) == "true")
    return [{"name": k, "granted": v} for k, v in out.items()]


def crash_reports(log: str) -> list[dict]:
    """The crash log's crashes (logcat -b crash -v threadtime), newest first: {package, pid,
    time, title (the exception, or the native signal), native, lines}. A Java crash is its
    process's lines (AndroidRuntime's "Process: <package>, PID: <n>"); a native one, crash_dump's
    (">>> <package> <<<")."""
    by: dict[str, list[str]] = {}
    for x in log.splitlines():
        if (m := THREADTIME_RE.match(x)):
            by.setdefault(m.group(1), []).append(x)
    def msg(x: str) -> str:                     # a line without its date, time, ids, level and tag
        return re.sub(r"^\S+\s+\S+\s+\d+\s+\d+\s+\w\s+[^:]*:\s?", "", x)
    out = []
    for pid, rows in by.items():
        text = "\n".join(rows)
        java = re.search(r"Process: ([\w.:]+), PID: (\d+)", text)
        native = re.search(r">>> ([\w.:/-]+) <<<", text)
        if not (java or native):
            continue
        if java:
            title = next((msg(x) for x in rows if re.search(r"\b[\w$.]+(Exception|Error|Throwable)\b", msg(x))
                          and not msg(x).startswith(("Process:", "FATAL"))), "")
        else:
            title = next((msg(x) for x in rows if "signal " in x), "")
        out.append({"package": (java or native).group(1).split(":")[0], "pid": (java.group(2) if java else pid),
                    "time": " ".join(rows[0].split()[:2]), "title": title.strip(), "native": not java, "lines": rows})
    return sorted(out, key=lambda c: c["time"], reverse=True)


# The Emulator tab's controls: the value each takes, and what it runs (emulator_command).
EMULATOR_ACTIONS = ("location", "battery", "charging", "airplane", "wifi", "data", "speed", "latency", "night",
                    "font_scale", "density", "app_locale", "link", "call", "hangup", "sms", "finger",
                    "snapshot_save", "snapshot_load", "snapshot_delete")
SPEEDS = ("gsm", "hscsd", "gprs", "edge", "umts", "hsdpa", "lte", "evdo", "full")
LATENCIES = ("none", "gprs", "edge", "umts")
RECORD_MAX = 60


def emulator_command(action: str, value: str) -> tuple[str, ...]:
    """What one of the Emulator tab's controls runs, its value checked: ("emu", args...) for
    the emulator's console (adb emu), ("shell", command) for the device. ui.Fatal otherwise."""
    v = (value or "").strip()
    on = v in ("on", "true", "1", "yes")

    def bad(what: str) -> ui.Fatal:
        return ui.Fatal(f"{action}: {what}")
    if action == "location":
        m = re.fullmatch(r"(-?\d{1,2}(?:\.\d+)?)\s*,\s*(-?\d{1,3}(?:\.\d+)?)", v)
        if not m or abs(float(m.group(1))) > 90 or abs(float(m.group(2))) > 180:
            raise bad("latitude, longitude (degrees)")
        return ("emu", "geo", "fix", m.group(2), m.group(1))           # the console takes longitude first
    if action == "battery":
        if not v.isdigit() or int(v) > 100:
            raise bad("a level, 0 to 100")
        return ("emu", "power", "capacity", v)
    if action in ("charging", "airplane", "wifi", "data", "night"):
        if v not in ("on", "off", "true", "false", "1", "0", "yes", "no"):
            raise bad("on or off")
        return {"charging": ("emu", "power", "ac", "on" if on else "off"),
                "airplane": ("shell", f"cmd connectivity airplane-mode {'enable' if on else 'disable'}"),
                "wifi": ("shell", f"svc wifi {'enable' if on else 'disable'}"),
                "data": ("shell", f"svc data {'enable' if on else 'disable'}"),
                "night": ("shell", f"cmd uimode night {'yes' if on else 'no'}")}[action]
    if action == "speed":
        if v not in SPEEDS:
            raise bad(", ".join(SPEEDS))
        return ("emu", "network", "speed", v)
    if action == "latency":
        if v not in LATENCIES:
            raise bad(", ".join(LATENCIES))
        return ("emu", "network", "delay", v)
    if action == "font_scale":
        if not re.fullmatch(r"\d(\.\d{1,2})?", v) or not 0.5 <= float(v) <= 3:
            raise bad("a scale, 0.5 to 3")
        return ("shell", f"settings put system font_scale {v}")
    if action == "density":
        if v != "reset" and not (v.isdigit() and 72 <= int(v) <= 800):
            raise bad("dpi, 72 to 800, or reset")
        return ("shell", f"wm density {v}")
    if action == "app_locale":
        m = re.fullmatch(r"([A-Za-z][\w]*(?:\.[A-Za-z_][\w]*)+)\s*\|\s*([A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8})*)?", v)
        if not m:
            raise bad("package|language tag (fr, pt-BR; none: the system's)")
        return ("shell", f"cmd locale set-app-locales {m.group(1)} --locales {shlex.quote(m.group(2) or '')}")
    if action == "link":
        if not re.fullmatch(r"[A-Za-z][\w+.-]*:[^\s\x00-\x1f]+", v) or len(v) > 2000:
            raise bad("a URI (https://..., myapp://...)")
        return ("shell", f"am start -W -a android.intent.action.VIEW -d {shlex.quote(v)}")
    if action in ("call", "hangup", "sms"):
        num, _, text = v.partition("|")
        if not re.fullmatch(r"\+?\d{2,15}", num.strip()):
            raise bad("a phone number (digits, + first)")
        if action == "sms":
            if not text.strip() or len(text) > 160 or re.search(r"[\x00-\x1f]", text):
                raise bad("number|text (one line, at most 160 characters)")
            return ("emu", "sms", "send", num.strip(), text)
        return ("emu", "gsm", "call" if action == "call" else "cancel", num.strip())
    if action == "finger":
        if not v.isdigit() or not 1 <= int(v) <= 10:
            raise bad("a finger id, 1 to 10")
        return ("emu", "finger", "touch", v)
    if action.startswith("snapshot_"):
        if not re.fullmatch(r"[\w.-]{1,64}", v):
            raise bad("a name: letters, digits, . _ -")
        return ("emu", "avd", "snapshot", action.split("_", 1)[1], v)
    raise ui.Fatal(f"{action}: one of {', '.join(EMULATOR_ACTIONS)}")


# ---- what's on the screen ---------------------------------------------------------------------------

BOUNDS_RE = re.compile(r"\[(-?\d+),(-?\d+)\]\[(-?\d+),(-?\d+)\]")


def elements(xml: str, everything: bool = False, keyboard: list[int] | None = None) -> list[dict]:
    """The UI tree's nodes as wjtest's elements: name (its text, else its description; a
    usable one without, its first named descendant's, as Compose's buttons have it), its
    resource id, class, role (clickable, ...), and where: [x, y, width, height] and its centre.
    Only what's on the screen and has a name or an id, or can be used, and isn't only the label
    of the button it's in, unless everything. keyboard: where the on-screen keyboard is (Device.keyboard): what it covers is "covered"."""
    out = []
    try:
        root = ET.fromstring(xml)
    except ET.ParseError as e:
        raise ui.Fatal(f"the UI tree isn't XML: {e}") from None
    parent = {c: p for p in root.iter() for c in p}
    named: dict = {}                            # a usable node's name, as its descendants see it
    for n in root.iter("node"):
        a = n.attrib
        m = BOUNDS_RE.match(a.get("bounds", ""))
        if not m:
            continue
        x1, y1, x2, y2 = map(int, m.groups())
        name = a.get("text") or a.get("content-desc") or ""
        rid = a.get("resource-id", "")
        flags = [k for k in ("clickable", "checkable", "checked", "focused", "selected", "scrollable", "password")
                 if a.get(k) == "true"]
        if a.get("enabled") == "false":
            flags.append("disabled")
        if not name and "clickable" in flags:
            name = next((d.get("text") or d.get("content-desc") for d in n.iter("node")
                         if d is not n and (d.get("text") or d.get("content-desc"))), "")
        if "clickable" in flags:
            named[n] = name
        p = parent.get(n)
        while p is not None and p not in named:
            p = parent.get(p)
        if not everything and p is not None and name and named[p] == name and "clickable" not in flags:
            continue                            # its button's own label, said by the button
        cx, cy = (x1 + x2) // 2, (y1 + y2) // 2
        if keyboard and keyboard[0] <= cx < keyboard[2] and keyboard[1] <= cy < keyboard[3]:
            flags.append("covered")
        if not everything and (not (name or rid or "clickable" in flags) or x2 <= x1 or y2 <= y1):
            continue
        out.append({"name": name, "id": rid.split(":id/")[-1] if rid else "", "resource_id": rid,
                    "class": a.get("class", "").rsplit(".", 1)[-1], "package": a.get("package", ""),
                    "states": flags, "rect": [x1, y1, x2 - x1, y2 - y1],
                    "center": [cx, cy]})
    return out


def find(found: list[dict], text: str) -> dict | None:
    """The element named by text: its name or id exactly (case ignored), else the first that
    has it in its name, else in its id; a usable one first, then one the keyboard doesn't cover."""
    t = text.lower()
    tests = (lambda e: e["name"].lower() == t or e["id"].lower() == t,
             lambda e: t in e["name"].lower(),
             lambda e: t in e["id"].lower())
    for test in tests:
        hits = [e for e in found if test(e) and e["rect"][2] > 0 and e["rect"][3] > 0]
        if hits:
            hits.sort(key=lambda e: ("clickable" not in e["states"], "covered" in e["states"]))
            return hits[0]
    return None
