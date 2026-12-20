"""An Android device's details and files, read over adb for the device page (Running › a
device: Details, and its file browser).

Details: one shell command (named system properties, the display, memory, storage, battery,
network, uptime) parsed into labelled sections.

Files: folders listed with toybox's stat, files read with head, folders downloaded as a tar
(toybox tar), each through `adb exec-out`, which passes bytes unchanged. Who reads them:
- an emulator: root (`su 0`, which its Google APIs images have), so every folder;
- a phone: Android's shell user, so shared storage (/sdcard) and what any app may read, not
  /data or another app's folders;
- one app (app=<package>): that app itself (`run-as`), its private folder as "/"; Android allows
  it only for a debuggable app (a debug build).
Reading changes nothing. Its holder also changes files (put, mkdir, rename, remove), as the
same user that reads them; a file sent goes to /data/local/tmp first (adb push, as the shell
user), then into place through that user, so the three ways work alike. Nothing is replaced
unless asked, and a folder at the top (/sdcard, /data; an app's own folder) isn't removed.
"""

from __future__ import annotations

import posixpath
import re
import secrets
import shlex
import subprocess
import threading
from pathlib import Path

from .. import ui

PACKAGE_RE = re.compile(r"[A-Za-z][\w]*(\.[A-Za-z_][\w]*)+")
CAT_LIMIT = 64 * 1024 ** 2

# ---- details --------------------------------------------------------------------------------------

PROPS = ("ro.product.manufacturer", "ro.product.model", "ro.product.device", "ro.product.name", "ro.serialno",
         "ro.build.version.release", "ro.build.version.sdk", "ro.build.display.id", "ro.build.version.security_patch",
         "ro.build.type", "ro.build.fingerprint", "ro.product.cpu.abilist", "ro.hardware", "ro.kernel.qemu",
         "persist.sys.locale", "persist.sys.timezone")

DETAILS = ("for k in " + " ".join(PROPS) + "; do echo \"$k=$(getprop $k)\"; done; "
           "echo @@wm; wm size; wm density; "
           "echo @@mem; head -n 3 /proc/meminfo; "
           "echo @@df; df -k /data 2>/dev/null; "
           "echo @@bat; dumpsys battery 2>/dev/null | head -n 20; "
           "echo @@ip; ip -o -4 addr show 2>/dev/null; "
           "echo @@up; cat /proc/uptime; "
           "echo @@cpu; nproc 2>/dev/null; echo @@kernel; uname -r")

BATTERY_STATUS = {"1": "unknown", "2": "charging", "3": "discharging", "4": "not charging", "5": "full"}
BATTERY_HEALTH = {"1": "unknown", "2": "good", "3": "overheated", "4": "dead", "5": "over voltage",
                  "6": "failed", "7": "cold"}


def _size(kib: int) -> str:
    gib = kib / 1024 ** 2
    return f"{gib:.1f} GB" if gib >= 1 else f"{kib / 1024:.0f} MB"


def _uptime(seconds: float) -> str:
    m = int(seconds) // 60
    d, h, m = m // 1440, m // 60 % 24, m % 60
    return f"{d} d {h} h" if d else f"{h} h {m} min" if h else f"{m} min"


def connection(serial: str) -> str:
    """How adb reaches it, by its serial: an emulator, over the network, or a cable."""
    if serial.startswith("emulator-"):
        return "emulator"
    if re.fullmatch(r"[\w.\-]+:\d+", serial) or "._adb-tls-connect." in serial:
        return "Wi-Fi (adb over the network)"
    return "USB"


def parse_details(text: str, serial: str = "") -> list[dict]:
    """DETAILS' output: [{title, rows: [[label, value]]}], rows with nothing to say left out."""
    parts = {"props": ""}
    key = "props"
    for line in text.replace("\r", "").splitlines():
        if line.startswith("@@"):
            key = line[2:].strip()
            parts[key] = ""
        else:
            parts[key] += line + "\n"
    p = dict(line.split("=", 1) for line in parts["props"].splitlines() if "=" in line)
    g = lambda k: p.get(k, "").strip()        # noqa: E731

    def first(pat: str, where: str) -> str:
        m = re.search(pat, parts.get(where, ""), re.M)
        return m.group(1).strip() if m else ""

    emulator = g("ro.kernel.qemu") == "1" or serial.startswith("emulator-")
    device = [["Make", g("ro.product.manufacturer")], ["Model", g("ro.product.model")],
              ["Device", g("ro.product.device")], ["Serial", g("ro.serialno") or serial],
              ["Connection", "emulator" if emulator else connection(serial)]]
    sdk = g("ro.build.version.sdk")
    android = [["Version", f"Android {g('ro.build.version.release')}" if g("ro.build.version.release") else ""],
               ["API level", sdk], ["Build", g("ro.build.display.id")], ["Build type", g("ro.build.type")],
               ["Security patch", g("ro.build.version.security_patch")], ["Kernel", parts.get("kernel", "").strip()],
               ["Language", g("persist.sys.locale")], ["Time zone", g("persist.sys.timezone")]]

    hw = [["CPU", ", ".join(x for x in g("ro.product.cpu.abilist").split(",") if x)],
          ["Cores", first(r"^(\d+)\s*$", "cpu")]]
    mem = {k: int(v) for k, v in re.findall(r"^(\w+):\s+(\d+) kB", parts.get("mem", ""), re.M)}
    if mem.get("MemTotal"):
        avail = mem.get("MemAvailable", mem.get("MemFree"))
        hw.append(["Memory", _size(mem["MemTotal"]) + (f", {_size(avail)} available" if avail is not None else "")])
    if m := re.search(r"^\S+\s+(\d+)\s+(\d+)\s+(\d+)\s+\d+%", parts.get("df", ""), re.M):
        total, _used, free = (int(x) for x in m.groups())
        hw.append(["Storage", f"{_size(total)}, {_size(free)} free"])

    size, over = first(r"Physical size:\s*(\S+)", "wm"), first(r"Override size:\s*(\S+)", "wm")
    dens, odens = first(r"Physical density:\s*(\d+)", "wm"), first(r"Override density:\s*(\d+)", "wm")
    display = [["Size", f"{over} (set; the screen is {size})" if over else size],
               ["Density", f"{odens} dpi (set; the screen's is {dens})" if odens else f"{dens} dpi" if dens else ""]]

    bat = parts.get("bat", "")
    bv = lambda k: first(rf"^\s+{k}:\s*(.*)$", "bat")      # noqa: E731
    power = [k for k in ("AC", "USB", "Wireless", "Dock") if re.search(rf"^\s+{k} powered:\s*true", bat, re.M)]
    battery = []
    if bv("level"):
        temp = bv("temperature")
        battery = [["Level", f"{bv('level')} %"], ["State", BATTERY_STATUS.get(bv("status"), bv("status"))],
                   ["Power", ", ".join(power) if power else "battery"],
                   ["Temperature", f"{int(temp) / 10:.1f} °C" if temp.lstrip("-").isdigit() else ""],
                   ["Health", BATTERY_HEALTH.get(bv("health"), bv("health"))]]

    addrs = [f"{ip} ({ifc})" for ifc, ip in re.findall(r"^\d+:\s+(\S+)\s+inet\s+([\d.]+)/", parts.get("ip", ""), re.M)
             if ifc != "lo"]
    up = first(r"^([\d.]+)", "up")
    system = [["IP addresses", ", ".join(addrs)], ["Up for", _uptime(float(up)) if up else ""]]

    out = []
    for title, rows in (("Device", device), ("Android", android), ("Hardware", hw), ("Display", display),
                        ("Battery", battery), ("Network and uptime", system)):
        rows = [[k, v] for k, v in rows if v]
        if rows:
            out.append({"title": title, "rows": rows})
    return out


def details(dev) -> dict:
    """The device's details (android.Device): {sections, emulator}."""
    r = dev.shell(DETAILS, timeout=30)
    text = (r.stdout or b"").decode(errors="replace")
    if r.returncode and "@@wm" not in text:
        raise ui.Fatal(f"{dev.serial}: {(r.stderr or b'').decode(errors='replace').strip()[-300:] or 'no answer'}")
    return {"sections": parse_details(text, dev.serial), "emulator": is_emulator(dev)}


# ---- files ----------------------------------------------------------------------------------------

def is_emulator(dev) -> bool:
    return not getattr(dev.host, "phone", "")


def norm(path: str) -> str:
    """A path as the browser names it: absolute, without . or .. (never above /)."""
    return posixpath.normpath("/" + (path or "/").lstrip("/")).replace("//", "/") or "/"


def _where(app: str, path: str) -> str:
    """The path on the device: one app's (run-as starts in its folder) relative to it."""
    p = norm(path)
    return "." + p if app else p


def _as(dev, app: str, script: str) -> str:
    """script (sh) run as whoever reads this device's files (see the module's docstring)."""
    if app:
        if not PACKAGE_RE.fullmatch(app):
            raise ValueError(f"{app}: a package name")
        return f"run-as {shlex.quote(app)} sh -c {shlex.quote(script)}"
    q = shlex.quote(script)
    if is_emulator(dev):
        return f"if su 0 true 2>/dev/null; then su 0 sh -c {q}; else sh -c {q}; fi"
    return f"sh -c {q}"


def _why(text: str, path: str, app: str, doing: str = "read") -> str:
    """What the device said, as the reason reading (or changing: doing="change") failed."""
    text = text.replace("\r", "").strip()
    if "@exists" in text:
        return f"{path} is there already"
    if "Read-only file system" in text:
        return f"{path}: a read-only part of Android (its system files)"
    if "not debuggable" in text:
        return f"{app} isn't debuggable: Android opens an app's own folder only for a debug build"
    if re.search(r"[Uu]nknown package|package not found", text):
        return f"{app} isn't installed"
    if "Permission denied" in text:
        return f"{path}: Android doesn't let {'this app' if app else 'the shell user'} {doing} it (permission denied)"
    if "No such file" in text:
        return f"{path}: no such file or folder"
    return f"{path}: {text.splitlines()[-1][:300] if text else 'the device gave no answer'}"


class ReadError(Exception):
    """A path that can't be read, and why (said to the browser as a 404)."""


LS = ("cd -- {p} || exit 3; "
      "find . -mindepth 1 -maxdepth 1 -exec stat -c '%f|%s|%Y|%n' -- {{}} +; "
      "find . -mindepth 1 -maxdepth 1 -type l -exec sh -c 'for f; do d=; [ -d \"$f\" ] && d=d; printf \"@L|%s|%s|%s\\n\" \"$d\" \"$f\" \"$(readlink -- \"$f\")\"; done' sh {{}} +")


def _kind(mode: int) -> str:
    t = mode & 0o170000
    return {0o040000: "d", 0o100000: "f", 0o120000: "l"}.get(t, "o")


def parse_ls(text: str) -> list[dict]:
    """LS's output: [{name, kind (d f l o), size, mtime, mode, link, dir}], by name; dir: a
    link that leads to a folder."""
    out: dict[str, dict] = {}
    links: dict[str, tuple[str, bool]] = {}
    for line in text.replace("\r", "").splitlines():
        if line.startswith("@L|"):
            _, d, name, target = (line.split("|", 3) + ["", ""])[:4]
            links[name.removeprefix("./")] = (target, d == "d")
            continue
        bits = line.split("|", 3)
        if len(bits) != 4 or not bits[3].startswith("./"):
            continue
        try:
            mode, size, mtime = int(bits[0], 16), int(bits[1]), int(bits[2])
        except ValueError:
            continue
        name = bits[3][2:]
        out[name] = {"name": name, "kind": _kind(mode), "size": size, "mtime": mtime, "mode": mode & 0o7777, "link": "", "dir": False}
    for name, (target, is_dir) in links.items():
        if name in out:
            out[name]["link"], out[name]["dir"] = target, is_dir
    return [out[k] for k in sorted(out)]


def ls(dev, path: str, app: str = "") -> list[dict]:
    """A folder's entries (parse_ls). ReadError: not one that can be read, and why."""
    p = _where(app, path)
    r = dev.adb("exec-out", _as(dev, app, LS.format(p=shlex.quote(p))), timeout=60)
    out, err = (r.stdout or b"").decode(errors="replace"), (r.stderr or b"").decode(errors="replace")
    entries = parse_ls(out)
    said = err or out
    if not entries and (r.returncode or re.search(r"denied|No such file|not a directory|unknown package|not debuggable", said, re.I)):
        raise ReadError(_why(said, norm(path), app))
    return entries


CAT = ("f={p}; if [ ! -f \"$f\" ]; then if [ -d \"$f\" ]; then echo \"is a directory\" >&2; "
       "elif [ -e \"$f\" ]; then echo \"not a regular file\" >&2; else echo \"No such file\" >&2; fi; exit 4; fi; "
       "stat -L -c %s -- \"$f\" && head -c {n} -- \"$f\"")


def cat(dev, path: str, limit: int, app: str = "") -> tuple[bytes, int]:
    """A file's first `limit` bytes and its size. ReadError: not a file that can be read
    ("is a directory" for a folder, so the browser opens a link to one)."""
    limit = max(1, min(int(limit), CAT_LIMIT))
    r = dev.adb("exec-out", _as(dev, app, CAT.format(p=shlex.quote(_where(app, path)), n=limit)), timeout=300)
    data = r.stdout or b""
    head, sep, body = data.partition(b"\n")
    if r.returncode or not sep or not head.strip().isdigit():
        err = (r.stderr or b"").decode(errors="replace") or data[:400].decode(errors="replace")
        if "is a directory" in err:
            raise ReadError(f"{norm(path)}: is a directory")
        raise ReadError(_why(err, norm(path), app))
    return body[:limit], int(head)


def tar_out(dev, path: str, app: str = "", names: list[str] | tuple = ()) -> subprocess.Popen:
    """A folder's contents as a tar on the process's stdout, its names under "./" (the zip
    puts them in a folder of its own); `names`: only those of its items. A link to a folder
    gives the folder's. Only a device on this computer (LocalHost)."""
    items = " ".join(shlex.quote(f"./{_name_ok(n)}") for n in names) or "."
    script = f"cd -- {shlex.quote(_where(app, path))} && tar -cf - {items}"
    cmd = dev.env + f"adb -s {dev.serial} exec-out " + shlex.quote(_as(dev, app, script))
    return dev.host.popen(cmd)


# ---- changes (the device's holder) ------------------------------------------------------------------

class ChangeError(ReadError):
    """A change that can't be made, and why (said to the browser as a 409)."""


def _name_ok(name: str) -> str:
    if not name or name in (".", "..") or "/" in name or len(name.encode()) > 255 or any(ord(ch) < 32 or ord(ch) == 127 for ch in name):
        raise ValueError(f"{name!r}: a file or folder name (no /)")
    return name


RC = "@rc="     # a change's last line: its exit status (adb exec-out gives none of its own)


def _status(dev, script: str, timeout: float) -> tuple[int, str]:
    """A device script run, with what it said and its exit status."""
    r = dev.adb("exec-out", f"{{ {script}; }} 2>&1; echo {RC}$?", timeout=timeout)
    out = (r.stdout or b"").decode(errors="replace") + (r.stderr or b"").decode(errors="replace")
    said, _, rc = out.rstrip().rpartition(RC)
    try:
        return (int(rc.strip()) or r.returncode), said
    except ValueError:                  # cut short: adb's own failure, or nothing at all
        return r.returncode or 1, out


def _change(dev, app: str, script: str, path: str, timeout: float = 120) -> str:
    rc, out = _status(dev, _as(dev, app, script), timeout)
    if rc:
        raise ChangeError(_why(out, path, app, "change"))
    return out


PROGRESS_FROM = 4 * 1024 ** 2      # a file this big says how much of it is on the device as it goes


def _pushed(dev, tmp: str, progress, done: threading.Event) -> None:
    """progress(bytes) every second with how much of `tmp` the device has, until `done`."""
    while not done.wait(1):
        out = (dev.adb("exec-out", f"stat -c %s {shlex.quote(tmp)} 2>/dev/null", timeout=10).stdout or b"").strip()
        if out.isdigit():
            progress(int(out))


def put(dev, folder: str, local: Path, name: str, app: str = "", replace: bool = False, progress=None) -> str:
    """A file of this computer copied into a folder of the device as `name`: its path there.
    ChangeError: the folder can't be written, or the file is there (and not replace).
    progress(bytes): how much of a big one (PROGRESS_FROM) the device has, every second."""
    folder, name = norm(folder), _name_ok(name)
    dest = norm(posixpath.join(folder, name))
    tmp = f"/data/local/tmp/wjtest-up-{secrets.token_hex(6)}"
    done = threading.Event()
    if progress and local.stat().st_size >= PROGRESS_FROM:
        threading.Thread(target=_pushed, args=(dev, tmp, progress, done), daemon=True).start()
    try:
        r = dev.adb("push", str(local), tmp, timeout=3600)
    finally:
        done.set()
    if r.returncode:
        raise ChangeError(f"{name}: adb push: {((r.stderr or b'') + (r.stdout or b'')).decode(errors='replace').strip()[-300:]}")
    d, t = shlex.quote(_where(app, dest)), shlex.quote(tmp)
    inner = (f"[ -d {shlex.quote(_where(app, folder))} ] || {{ echo 'No such file' >&2; exit 3; }}; "
             + ("" if replace else f"if [ -e {d} ] || [ -L {d} ]; then echo @exists >&2; exit 5; fi; ")
             + f"cat > {d}")
    script = f"cat -- {t} | {{ {_as(dev, app, inner)}; }}; rc=$?; rm -f -- {t}; (exit $rc)"
    rc, out = _status(dev, script, 3600)
    if rc:
        dev.adb("exec-out", f"rm -f -- {t}", timeout=30)
        raise ChangeError(_why(out, dest, app, "change"))
    return dest


def mkdir(dev, path: str, app: str = "") -> str:
    """A new folder (its parent there already): its path."""
    p = norm(path)
    _name_ok(posixpath.basename(p))
    q = shlex.quote(_where(app, p))
    _change(dev, app, f"if [ -e {q} ]; then echo @exists >&2; exit 5; fi; mkdir -- {q}", p)
    return p


def rename(dev, path: str, to: str, app: str = "") -> str:
    """A file or folder given another name in the same folder: its new path."""
    p = norm(path)
    if p == "/":
        raise ValueError("/: not one to rename")
    new = norm(posixpath.join(posixpath.dirname(p), _name_ok(to)))
    a, b = shlex.quote(_where(app, p)), shlex.quote(_where(app, new))
    _change(dev, app, f"if [ -e {b} ] || [ -L {b} ]; then echo @exists >&2; exit 5; fi; mv -- {a} {b}", new)
    return new


def move(dev, path: str, folder: str, app: str = "") -> str:
    """A file or folder moved into another folder (by the same name): its new path. ValueError:
    a folder into itself, or one at the top."""
    p, into = norm(path), norm(folder)
    if p == "/" or p.count("/") < (1 if app else 2) or (not app and p in KEPT):
        raise ValueError(f"{p}: a folder at the top isn't moved")
    if into == p or into.startswith(p + "/"):
        raise ValueError(f"{p}: not into itself")
    new = norm(posixpath.join(into, posixpath.basename(p)))
    if new == p:
        return p
    a, d, b = shlex.quote(_where(app, p)), shlex.quote(_where(app, into)), shlex.quote(_where(app, new))
    _change(dev, app, f"[ -d {d} ] || {{ echo 'No such file' >&2; exit 3; }}; "
                      f"if [ -e {b} ] || [ -L {b} ]; then echo @exists >&2; exit 5; fi; mv -- {a} {b}", new, timeout=600)
    return new


# Folders whose removal would wreck the device (as root on an emulator): its shared storage
# under each of its names, and Android's own. What's in them can be removed.
KEPT = {"/storage/emulated", "/storage/emulated/0", "/storage/self", "/storage/self/primary", "/data/media",
        "/data/media/0", "/data/data", "/data/app", "/data/user", "/data/user/0", "/data/user_de", "/data/system",
        "/data/local", "/data/local/tmp", "/data/misc", "/data/vendor", "/mnt/sdcard", "/mnt/user", "/apex"}


def remove(dev, path: str, app: str = "") -> str:
    """A file, a link or a folder and everything in it removed. ValueError: one at the top, or
    one of KEPT."""
    p = norm(path)
    if p.count("/") < (1 if app else 2) or p == "/" or (not app and p in KEPT):
        raise ValueError(f"{p}: a folder at the top isn't removed")
    q = shlex.quote(_where(app, p))
    _change(dev, app, f"if [ ! -e {q} ] && [ ! -L {q} ]; then echo 'No such file' >&2; exit 3; fi; rm -rf -- {q}", p, timeout=600)
    return p
