r"""An Android emulator on a Windows computer, run the way wjtest runs one on Linux and macOS
(android-35@host), with Python's standard library only: the ground a Windows host stands on.
Run on Windows (python android-host-spike.py; SPIKE_ROOT: where, default C:\wjtest-spike), with
Windows Hypervisor Platform on (Enable-WindowsOptionalFeature -Online -FeatureName
HypervisorPlatform, then a restart). Each step prints one JSON line: how long it took and what
it found.

1. fetch: the emulator, platform-tools and an API 35 image from Google's repository (curl.exe:
   Windows' own TLS; Python's ssl doesn't fetch a root certificate Windows hasn't yet).
2. the device's definition (AVD) written, and the emulator's home made (without it the emulator
   spins on its lock file, never failing).
3. first boot: started in a process group of its own and no console (setsid's part), on an adb
   server of its own port (ANDROID_ADB_SERVER_PORT for the emulator, -P for adb), until it has
   booted and /sdcard is there (an adb call can hang while it comes up: asked again).
4. work: adb exec-out's bytes as they are; shell, su 0, stat and tar as wjtest's file browser
   uses them; 20 adb calls timed.
5. stop: adb emu kill; then a second boot ended by killing its process tree (taskkill /T, as
   killpg); what's left running said.

By Google's terms: the emulator and system images are Google's Android SDK (licence accepted
before it's fetched).
"""
import json
import os
import subprocess
import time
import zipfile
from pathlib import Path

ROOT = Path(os.environ.get("SPIKE_ROOT", r"C:\wjtest-spike"))
SDK, AVD_HOME = ROOT / "sdk", ROOT / "avd"
BASE = "https://dl.google.com/android/repository/"
PARTS = [("emulator-windows_x64-16970787.zip", SDK), ("platform-tools-latest-windows.zip", SDK),
         ("sys-img/google_apis/x86_64-35_r09.zip", SDK / "system-images/android-35/google_apis")]
ENV = {**os.environ, "ANDROID_SDK_ROOT": str(SDK), "ANDROID_HOME": str(SDK), "ANDROID_AVD_HOME": str(AVD_HOME),
       "ANDROID_EMULATOR_HOME": str(ROOT / "home"), "ANDROID_USER_HOME": str(ROOT / "home"),
       "ANDROID_ADB_SERVER_PORT": "5137"}     # the emulator registers with this adb server, not one on 5037
ADB = [str(SDK / "platform-tools/adb.exe"), "-P", "5137"]        # an adb server of its own port, as wjtest's
EMU = str(SDK / "emulator/emulator.exe")


def step(name, t0, **kw):
    print(json.dumps({"step": name, "s": round(time.time() - t0, 1), **kw}), flush=True)


def adb(*a, timeout=60):
    return subprocess.run([*ADB, "-s", "emulator-5600", *a], env=ENV, capture_output=True, timeout=timeout)


def fetch():
    for url, into in PARTS:
        t = time.time()
        z = ROOT / "dl" / Path(url).name
        z.parent.mkdir(parents=True, exist_ok=True)
        if not z.exists():
            # Windows' own TLS (Schannel): Python's ssl doesn't fetch a root Windows hasn't yet.
            subprocess.run(["curl.exe", "-sSfL", "-o", str(z), BASE + url], check=True)
        into.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(z) as zz:
            zz.extractall(into)
        step("fetch " + Path(url).name, t, mb=round(z.stat().st_size / 1e6))


def avd():
    (ROOT / "home").mkdir(parents=True, exist_ok=True)     # the emulator spins, not fails, without it
    subprocess.run(["taskkill", "/F", "/IM", "qemu-system-x86_64-headless.exe"], capture_output=True)
    subprocess.run(["taskkill", "/F", "/IM", "emulator.exe"], capture_output=True)
    (AVD_HOME / "spike.avd").mkdir(parents=True, exist_ok=True)
    (AVD_HOME / "spike.ini").write_text(f"avd.ini.encoding=UTF-8\npath={AVD_HOME / 'spike.avd'}\ntarget=android-35\n")
    (AVD_HOME / "spike.avd/config.ini").write_text("\n".join([
        "AvdId=spike", "abi.type=x86_64", "hw.cpu.arch=x86_64", "hw.cpu.ncore=2", "hw.ramSize=2048",
        "hw.lcd.width=720", "hw.lcd.height=1280", "hw.lcd.density=320", "hw.gpu.enabled=yes", "hw.gpu.mode=swiftshader_indirect",
        "hw.keyboard=yes", r"image.sysdir.1=system-images\android-35\google_apis\x86_64" + "\\", "tag.id=google_apis",
        "disk.dataPartition.size=4G"]) + "\n")


def boot(name):
    t = time.time()
    log = open(ROOT / f"{name}.log", "wb")
    # Its own process group and no console: what setsid gives on Linux.
    flags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
    p = subprocess.Popen([EMU, "-avd", "spike", "-port", "5600", "-no-window", "-no-audio", "-no-boot-anim",
                          "-gpu", "swiftshader_indirect", "-read-only", "-no-snapshot-save"],
                         env=ENV, stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, creationflags=flags)
    subprocess.run([*ADB, "start-server"], env=ENV, capture_output=True)
    while time.time() - t < 900:
        if p.poll() is not None:
            step(name, t, ok=False, exit=p.returncode)
            return p
        try:
            r = adb("shell", 'echo "$(getprop sys.boot_completed)$([ -d /sdcard/ ] && echo s)"', timeout=15)
        except subprocess.TimeoutExpired:      # adb hangs on a device still coming up
            continue
        if r.stdout.decode(errors="replace").strip() == "1s":
            step(name, t, ok=True, pid=p.pid)
            return p
        time.sleep(2)
    step(name, t, ok=False, why="timeout")
    return p


def tree(pid):
    """The process and its children (wmic-free: PowerShell's CIM)."""
    r = subprocess.run(["powershell", "-NoProfile", "-Command",
                        f"Get-CimInstance Win32_Process | Where-Object {{ $_.ParentProcessId -eq {pid} -or $_.ProcessId -eq {pid} }} | ForEach-Object {{ $_.Name }}"],
                       capture_output=True, text=True)
    return [x for x in r.stdout.split() if x]


def work():
    t = time.time()
    out = adb("exec-out", "head -c 100000 /system/bin/toybox").stdout
    step("exec-out binary", t, bytes=len(out), elf=out[:4] == b"\x7fELF")
    t = time.time()
    r = adb("shell", "cd /sdcard && tar -cf - . | wc -c; su 0 id -u; stat -c '%f|%s|%n' /sdcard /data")
    step("shell", t, out=r.stdout.decode(errors="replace").replace("\r", "").split("\n")[:4])
    t = time.time()
    for _ in range(20):
        adb("shell", "true")
    step("20 adb shell calls", t)


def stop(p, how):
    t = time.time()
    kids = tree(p.pid)
    if how == "adb":
        adb("emu", "kill", timeout=20)
    else:    # frozen or gone deaf: the tree killed, as killpg would
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)], capture_output=True)
    try:
        p.wait(60)
    except subprocess.TimeoutExpired:
        pass
    time.sleep(3)
    left = subprocess.run(["powershell", "-NoProfile", "-Command", "Get-Process qemu-system*, emulator* -ErrorAction SilentlyContinue | ForEach-Object { $_.Name }"],
                          capture_output=True, text=True).stdout.split()
    step(f"stop ({how})", t, tree_before=kids, exited=p.poll(), left=left)


if __name__ == "__main__":
    t0 = time.time()
    fetch()
    avd()
    p = boot("first boot")
    if p.poll() is None:
        work()
        stop(p, "adb")
    p = boot("second boot")
    if p.poll() is None:
        stop(p, "kill tree")
    subprocess.run([*ADB, "kill-server"], env=ENV, capture_output=True)
    step("all", t0)
