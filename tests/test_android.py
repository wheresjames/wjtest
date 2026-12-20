"""Android devices: the SDK and emulator toolsets and the licence they need, the device's
target (android-35@vm:<machine>), what wjtest sends adb, the UI tree's elements, and an APK's
try stage."""

import re
import signal
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from wjtest import agents, config, licenses, toolsets, ui
from wjtest.checks import androidtry, products
from wjtest.checks.installcheck import Try
from wjtest.cli import licensecmds
from wjtest.mobile import android
from wjtest.run import core
from wjtest.run import targets as T

PNG = b"\x89PNG\r\n\x1a\n" + b"\0" * 32

UI = """<?xml version='1.0' encoding='UTF-8' standalone='yes' ?><hierarchy rotation="0">
<node index="0" text="" resource-id="" class="android.widget.FrameLayout" package="org.fossify.math" clickable="false" enabled="true" bounds="[0,0][1080,2400]">
<node index="1" text="0" resource-id="org.fossify.math:id/result" class="android.widget.TextView" package="org.fossify.math" clickable="false" enabled="true" bounds="[42,700][1038,900]" />
<node index="2" text="2" resource-id="org.fossify.math:id/btn_2" class="android.widget.TextView" package="org.fossify.math" clickable="true" enabled="true" bounds="[291,1801][519,2038]" />
<node index="3" text="" content-desc="Plus" resource-id="org.fossify.math:id/btn_plus" class="android.widget.ImageView" package="org.fossify.math" clickable="true" enabled="true" bounds="[831,1801][1059,2038]" />
<node index="4" text="22" resource-id="" class="android.widget.TextView" package="org.fossify.math" clickable="false" enabled="false" bounds="[0,0][0,0]" />
</node></hierarchy>"""


def accept(lic="android-sdk"):
    config.set_setting("licenses", lic, "2026-12-16")


@pytest.fixture
def nobody_to_ask(monkeypatch):
    monkeypatch.setattr(licenses, "can_ask", lambda: False)


# ---- the toolsets, and the licence they need ------------------------------------------------------

def test_the_sdk_is_not_installed_until_its_licence_is_accepted(nobody_to_ask):
    assert toolsets.needs_licences(["android-emulator"], "apt") == ["android-sdk"]
    assert toolsets.needs_licences(["git", "qt6=6.12.*"], "apt") == []
    with pytest.raises(licenses.Needed, match="wjtest licenses accept android-sdk") as e:
        toolsets.need_licences(["android-emulator"], "apt")
    assert e.value.ids == ["android-sdk"] and isinstance(e.value, ValueError)
    # The sentence the UI finds in a failed log to offer Review licence… (ui/app/licences.js).
    assert ("isn't accepted on this computer: read it (https://developer.android.com/studio/terms), then accept it "
            "with wjtest licenses accept android-sdk") in str(e.value)
    before = toolsets.plan(["android-emulator"], "apt", "debian-13", "amd64")
    accept()
    toolsets.need_licences(["android-emulator"], "apt")
    p = toolsets.plan(["android-emulator"], "apt", "debian-13", "amd64")
    # The same plan either way: a layer's key doesn't change with it, nor stops after a withdraw.
    assert [s.env for s in before.steps] == [s.env for s in p.steps]
    assert not any("LICENSE_ACCEPTED" in s.env for s in p.steps)
    assert p.ids[-2:] == ["android-sdk", "android-emulator"] and "java" in p.ids      # what it needs comes first
    assert "unzip" in p.packages and p.env["ANDROID_HOME"] == "/opt/android-sdk"
    assert "/opt/android-sdk/emulator" in p.path and ("android-emulator", "emulator -version") in p.checks


def test_every_licence_a_toolset_names_is_defined():
    named = {str(t.get(k) or "") for t in toolsets.catalog().values() for k in ("accept",)} - {""}
    named |= {str((t.get(f) or {}).get("accept") or "") for t in toolsets.catalog().values() for f in toolsets.SYSTEMS} - {""}
    assert named and named <= set(licenses.catalog())
    for x in licenses.catalog().values():
        assert x["label"] and x["url"].startswith("https://") and x["summary"] and x["version"]


def test_a_changed_licence_warns_and_never_stops_a_build(nobody_to_ask, monkeypatch):
    accept()                                         # a plain date: version "1"
    assert licenses.state("android-sdk") == "accepted"
    monkeypatch.setitem(licenses.catalog()["android-sdk"], "version", "2")
    assert licenses.state("android-sdk") == "outdated"
    said = []
    monkeypatch.setattr(ui, "warn", said.append)
    monkeypatch.setattr(licenses, "_warned", set())
    licenses.need(["android-sdk"])
    licenses.need(["android-sdk"])                  # said once a command
    assert len(said) == 1 and "has changed" in said[0] and "wjtest licenses accept android-sdk" in said[0]
    assert licenses.accept("android-sdk")["version"] == "2"
    assert licenses.state("android-sdk") == "accepted"
    assert config.settings("licenses")["android-sdk"]["version"] == "2"


def test_a_person_at_the_terminal_is_asked_and_their_answer_kept(monkeypatch, capsys):
    monkeypatch.setattr(licenses, "can_ask", lambda: True)
    answers = iter(["n", "y"])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(answers))
    with pytest.raises(licenses.Needed):
        licenses.need(["android-sdk"])               # No: nothing accepted, the build stops
    assert licenses.state("android-sdk") == ""
    licenses.need(["android-sdk"])                   # Yes: accepted, and kept
    assert licenses.state("android-sdk") == "accepted"
    assert "developer.android.com/studio/terms" in capsys.readouterr().err


def test_nobody_is_asked_without_a_terminal_or_for_an_agent(monkeypatch):
    monkeypatch.setattr(agents, "current", lambda env=None: "")
    monkeypatch.setattr("sys.stdin", SimpleNamespace(isatty=lambda: True))
    monkeypatch.setattr("sys.stderr", SimpleNamespace(isatty=lambda: True))
    assert licenses.can_ask()
    monkeypatch.setattr(agents, "current", lambda env=None: "claude-code:abc")
    assert not licenses.can_ask()
    monkeypatch.setattr(agents, "current", lambda env=None: "")
    monkeypatch.setattr(ui, "JSON", True)
    assert not licenses.can_ask()
    monkeypatch.setattr(ui, "JSON", False)
    monkeypatch.setattr("sys.stdin", SimpleNamespace(isatty=lambda: False))
    assert not licenses.can_ask()


def test_a_run_asks_before_its_targets_start(monkeypatch):
    asked = []
    monkeypatch.setattr(licenses, "ask_ahead", asked.append)
    t = _target("android-35@vm:debian-13-xfce", "android")
    t.named = SimpleNamespace(request={"toolsets": ["android-sdk", "android-emulator"]}, below=[])
    o = core.Opts(on=["x"], name="calc")
    core.licences_first(o, [SimpleNamespace(ctx=SimpleNamespace(target=t))], None, None)
    assert asked == [["android-sdk"]]


def test_the_android_toolsets_are_for_x86_64_glibc_linux():
    assert toolsets.why_not("android-sdk", "apk") and toolsets.why_not("android-sdk", "apt", arch="arm64")
    assert not toolsets.method("android-sdk", "windows") and not toolsets.method("android-emulator", "macos")


def test_a_vm_layer_isnt_built_until_its_licence_is_accepted(monkeypatch, nobody_to_ask):
    from wjtest.catalog import guests, prepare, vmenvs
    from wjtest.containers import envs
    monkeypatch.setattr(envs, "_builtin", None)
    built = []
    monkeypatch.setattr(prepare, "ensure", lambda *a, **k: built.append(1) or "k1")
    monkeypatch.setattr(prepare, "key_for", lambda *a, **k: "0123456789ab")       # not built yet
    layout = config.Layout()
    n = vmenvs.parse("android-emulator@vm:debian-xfce", layout)
    with pytest.raises(ui.Fatal, match="wjtest licenses accept android-sdk"):
        vmenvs._level(n, guests.load("debian-xfce", layout), layout, None, None)
    assert not built
    accept()
    monkeypatch.setattr(vmenvs, "built_for", lambda *a, **k: None)
    assert vmenvs._level(n, guests.load("debian-xfce", layout), layout, None, None)[0] == "k1" and built


def test_built_in_environments_for_building_and_for_devices():
    import tomllib
    envs = tomllib.loads((toolsets.SCRIPTS.parent / "envs.toml").read_text())
    assert envs["android"]["toolsets"] == ["git", "java", "android-sdk"]
    assert envs[android.ENV]["toolsets"] == ["android-sdk", "android-emulator"]


def test_a_licence_is_accepted_by_a_person_never_by_an_agent(monkeypatch, capsys):
    monkeypatch.setattr(agents, "current", lambda env=None: "claude-code:abc")
    with pytest.raises(agents.NotAllowed, match="the user's to do"):
        licensecmds.command(["accept", "android-sdk"])
    assert not licenses.state("android-sdk")
    monkeypatch.setattr(agents, "current", lambda env=None: "")
    assert licensecmds.command(["accept", "android-sdk"]) == 0 and licenses.state("android-sdk") == "accepted"
    row = next(r for r in licenses.rows() if r["id"] == "android-sdk")
    assert row["accepted"] and row["accepted_version"] == "1"
    licensecmds.command(["withdraw", "android-sdk"])
    assert not licenses.state("android-sdk")
    with pytest.raises(ui.Fatal):
        licensecmds.command(["accept", "nope"])


# ---- the device's target ------------------------------------------------------------------------------

def test_an_android_target_names_its_device_and_its_machine():
    assert android.parse("android-35@vm:debian-13-xfce") == ("android-35", "vm:debian-13-xfce")
    assert android.parse("android-35@debian-13-xfce") == ("android-35", "vm:debian-13-xfce")
    assert android.parse("android-35") is None and android.parse("rust@vm:debian-13") is None
    assert android.api_of("android-35") == 35 and android.api_of("android-34:tablet") == 34
    assert android.parse("android-34:tablet@host") == ("android-34:tablet", "host")
    assert android.parse("android-35:foldable@debian-13-xfce") == ("android-35:foldable", "vm:debian-13-xfce")
    with pytest.raises(ui.Fatal, match="android-35"):
        android.api_of("android-21")


def test_an_android_target_is_a_vm_on_the_emulators_environment(monkeypatch):
    from wjtest.containers import envs
    monkeypatch.setattr(envs, "_builtin", None)                  # wjtest's own environments
    t = T._resolve("android-35@vm:debian-xfce", config.Layout())
    assert isinstance(t, T.AndroidDevice) and isinstance(t, T.VM)
    assert (t.name, t.os, t.machine, t.device, t.api) == ("android-35@vm:debian-xfce", "android", "debian-xfce", "android-35", 35)
    assert t.named.env == android.ENV and t.memory_mb == android.MEMORY_MB
    with pytest.raises(ui.Fatal, match="Linux machine"):
        T._resolve("android-35@vm:windows11", config.Layout())


# ---- what wjtest sends adb ------------------------------------------------------------------------

class FakeHost(android.VMHost):
    """A VM's host whose commands are recorded, answered from `answers` (by what they contain)."""

    def __init__(self, answers=None):
        super().__init__(SimpleNamespace(g=SimpleNamespace(ref="debian-13-xfce/l-1")))
        self.commands, self.answers, self.put_files = [], answers or {}, []

    def run(self, command, *, data=None, timeout=120):
        self.commands.append(command)
        for k, v in self.answers.items():
            if k in command:
                out = v.pop(0) if isinstance(v, list) else v
                return subprocess.CompletedProcess(command, 0, out, b"")
        return subprocess.CompletedProcess(command, 0, b"", b"")

    def put(self, local, remote):
        self.put_files.append((Path(local).name, remote))
        return True


def last(h):
    return h.commands[-1].split("; ", 1)[1]


def test_taps_text_and_keys_through_adb_input():
    h = FakeHost()
    d = android.Device(h)
    d.tap(405, 1919)
    assert last(h) == "adb -s emulator-5554 shell 'input tap 405 1919'"
    d.text("2 + 2\nx")
    assert [c.split("; ", 1)[1] for c in h.commands[-3:]] == ["adb -s emulator-5554 shell 'input text 2%s+%s2'",
                                                              "adb -s emulator-5554 shell 'input keyevent 66'",
                                                              "adb -s emulator-5554 shell 'input text x'"]
    d.text("it's")                                  # quoted for the VM's shell, then the device's
    import shlex
    argv = shlex.split(last(h))
    assert argv[:4] == ["adb", "-s", "emulator-5554", "shell"] and shlex.split(argv[4]) == ["input", "text", "it's"]
    d.key("app_switch")
    assert last(h).endswith("'input keyevent 187'")
    with pytest.raises(ui.Fatal, match="back"):
        d.key("nonsense")


class UnbootedHost(FakeHost):
    """A VM's host whose emulator starts but never finishes booting."""

    def run(self, command, *, data=None, timeout=120):
        r = super().run(command, data=data, timeout=timeout)
        return subprocess.CompletedProcess(command, 1, b"", b"") if "wait-for-device" in command else r


def test_a_device_that_doesnt_boot_is_stopped_when_asked_else_left_to_look_at():
    h = UnbootedHost()
    with pytest.raises(ui.Fatal, match="didn't finish booting"):
        android.Device(h).start(window=False, timeout=1, end_failed=True)
    assert any("emu kill" in c for c in h.commands) and "kill-server" in h.commands[-1]
    h = UnbootedHost()
    with pytest.raises(ui.Fatal, match="didn't finish booting"):
        android.Device(h).start(window=False, timeout=1)
    assert not any("emu kill" in c for c in h.commands)


def test_keys_on_a_device_are_what_key_command_takes():
    """wjtest android key takes what wjtest key does: letters, F1-F12, combinations."""
    h = FakeHost()
    d = android.Device(h)
    for k, sent in (("a", "input keyevent KEYCODE_A"), ("F5", "input keyevent KEYCODE_F5"),
                    ("ctrl+a", "input keycombination KEYCODE_CTRL_LEFT KEYCODE_A"), ("66", "input keyevent 66")):
        d.key(k)
        assert last(h) == f"adb -s emulator-5554 shell '{sent}'"


def test_install_start_and_what_runs():
    h = FakeHost({"pm list packages": [b"package:a\r\npackage:b\r\n"],
                  "resolve-activity": b"priority=0 preferredOrder=0\norg.fossify.math/.activities.SplashActivity\n",
                  "pidof": b"3075\n"})
    d = android.Device(h)
    assert d.packages() == {"a", "b"}
    d.install("~/Downloads/my \"app\" $(x).apk")          # quoted: nothing in its name is run
    assert last(h) == 'adb -s emulator-5554 install -r -g "$HOME"/\'Downloads/my "app" $(x).apk\''
    d.install(".cache/wjtest/apk/0123456789abcdef.apk")
    assert last(h).endswith('-g "$HOME"/.cache/wjtest/apk/0123456789abcdef.apk')
    assert d.launcher("org.fossify.math") == "org.fossify.math/.activities.SplashActivity"
    assert d.pid("org.fossify.math") == "3075"
    d.start_app("org.fossify.math/.activities.SplashActivity")
    assert last(h) == "adb -s emulator-5554 shell 'am start -W -n org.fossify.math/.activities.SplashActivity'"


def test_an_apk_goes_in_under_a_name_wjtest_gives_it(tmp_path):
    apk = tmp_path / 'my "app".apk'
    apk.write_bytes(b"PK")
    h = FakeHost()
    dest = android.Device(h).push(apk)
    assert re.fullmatch(r"\.cache/wjtest/apk/[0-9a-f]{16}\.apk", dest) and h.put_files == [('my "app".apk', dest)]


def test_the_package_list_fails_rather_than_coming_back_empty():
    with pytest.raises(ui.Fatal, match="pm list packages"):
        android.Device(FakeHost({"pm list packages": b"error: device offline"})).packages()


def test_the_emulator_is_stopped_by_its_process_group():
    h = FakeHost()
    android.Device(h).stop()
    assert h.commands[0].endswith("adb -s emulator-5554 emu kill")
    stop = h.commands[1]
    assert 'pg=$(cat "$HOME/.cache/wjtest/emulator.pid"' in stop and 'pkill -KILL -g "$pg"' in stop
    assert 'pkill -KILL -f "/emulator/qem[u]/"' in stop and "pidof" not in stop    # headless qemu too
    # Its fallback pattern never matches the command line that carries it (its own shell).
    pat = re.search(r'pgrep -f "([^"]+)"', stop).group(1)
    assert re.search(pat, "/opt/android-sdk/emulator/qemu/linux-x86_64/qemu-system-x86_64-headless") and not re.search(pat, stop)


CRASHES = """--------- beginning of crash
12-17 10:00:01.100  2001  2001 E AndroidRuntime: FATAL EXCEPTION: main
12-17 10:00:01.100  2001  2001 E AndroidRuntime: Process: com.other, PID: 2001
12-17 10:00:01.100  2001  2001 E AndroidRuntime: java.lang.RuntimeException: theirs
12-17 10:00:02.200  3075  3075 E AndroidRuntime: FATAL EXCEPTION: main
12-17 10:00:02.200  3075  3075 E AndroidRuntime: Process: org.x, PID: 3075
12-17 10:00:02.200  3075  3075 E AndroidRuntime: java.lang.IllegalStateException: boom
12-17 10:00:02.200  3075  3075 E AndroidRuntime: 	at a.b.C.d(C.kt:12)
12-17 10:00:03.300  4100  4100 F DEBUG   : pid: 4090, tid: 4090, name: org.y  >>> org.y <<<
12-17 10:00:03.300  4100  4100 F DEBUG   : signal 11 (SIGSEGV)"""


def test_an_apps_crash_is_its_own_whole_report():
    got = android.crashes(CRASHES, "org.x")
    assert [x.split(": ", 1)[1] for x in got] == ["FATAL EXCEPTION: main", "Process: org.x, PID: 3075",
                                                  "java.lang.IllegalStateException: boom", "\tat a.b.C.d(C.kt:12)"]
    assert android.crashes(CRASHES, "com.mine") == []                   # never another app's
    assert any("SIGSEGV" in x for x in android.crashes(CRASHES, "org.y"))  # a native one, crash_dump's lines


def test_why_an_app_ended():
    dump = """ApplicationExitInfo #0:
    timestamp=2026-12-17 10:00:02.200 pid=3075 realUid=10190 packageUid=10190 definingUid=10190 user=0
    process=org.x reason=4 (APP CRASH(EXCEPTION)) subreason=0 (UNKNOWN) status=0
    importance=100 pss=0.00 rss=0.00 description=crash state=empty trace=null
  ApplicationExitInfo #1:
    process=org.x reason=10 (USER REQUESTED) subreason=0 (UNKNOWN) status=0
    importance=100 pss=0.00 rss=0.00 description=stop org.x"""
    assert android.exit_reason(dump) == "APP CRASH(EXCEPTION): crash"
    assert android.exit_reason("No records") == ""
    assert android.exit_reason("process=o reason=10 (USER REQUESTED) subreason=0 (UNKNOWN) status=0\n"
                               "    importance=100 description=stop org.x") == "USER REQUESTED: stop org.x"


def test_the_emulator_starts_read_only_from_its_snapshot():
    h = FakeHost({"getprop sys.boot_completed": b"0\n", "setsid": b"started\n"})
    android.Device(h).start(window=True, timeout=30)
    start = next(c for c in h.commands if "setsid" in c)
    assert "-avd wjtest-35 -read-only" in start and "-port 5554" in start and "DISPLAY=:0" in start and "-no-window" in start
    boot = next(c for c in h.commands if c.startswith("timeout 30 "))
    assert "wait-for-device" in boot and "sys.boot_completed" in boot and "[ -d /sdcard/ ]" in boot     # storage mounted too
    h = FakeHost({"getprop sys.boot_completed": b"0\n", "setsid": b"started\n"})
    android.Device(h).start(window=False, timeout=30)
    start = next(c for c in h.commands if "setsid" in c)
    assert 'set -- "$@" -no-window; setsid' in start and 'echo $! >"$HOME/.cache/wjtest/emulator.pid"' in start


def test_a_screenshot_is_a_png_or_nothing(tmp_path):
    d = android.Device(FakeHost({"screencap": PNG}))
    assert d.screencap(tmp_path / "s.png") and (tmp_path / "s.png").read_bytes() == PNG
    assert not android.Device(FakeHost({"screencap": b"error: no devices"})).screencap(tmp_path / "t.png")


def test_the_ui_trees_elements_and_finding_one():
    found = android.elements(UI)
    assert [e["id"] or e["name"] for e in found] == ["result", "btn_2", "btn_plus"]
    two = android.find(found, "2")
    assert two["center"] == [405, 1919] and two["rect"] == [291, 1801, 228, 237] and "clickable" in two["states"]
    assert android.find(found, "plus")["id"] == "btn_plus"          # its description
    assert android.find(found, "result")["name"] == "0"             # its id
    assert android.find(found, "minus") is None
    everything = android.elements(UI, everything=True)
    assert len(everything) == 5 and "disabled" in everything[-1]["states"]
    with pytest.raises(ui.Fatal):
        android.elements("not xml")


# ---- an APK, built and tried --------------------------------------------------------------------------

def test_an_apk_is_androids_installer():
    files = ["app/build/outputs/apk/foss/debug/calculator-10-foss-debug.apk", "app/build/outputs/mapping.txt"]
    assert products.kind_of(files[0]) == ("android", "apk")
    assert products.pick(files, "android") == files[0] and products.pick(files, "linux") is None


def _target(name, os_):
    t = object.__new__(T.AndroidDevice if os_ == "android" else T.VM)
    t.name, t.spec, t.os, t.arch, t.machine, t.node = name, name, os_, "x86_64", name, ""
    t.physical, t.instance, t.kind = False, None, "android" if os_ == "android" else "vm"
    return t


def test_a_device_tries_the_apk_a_linux_build_made(monkeypatch, tmp_path):
    o = core.Opts(on=["build"], name="calc", install={"android": "*-debug.apk"}, try_={"wait": "5s"})
    built = [SimpleNamespace(state="done", ctx=SimpleNamespace(target=_target("build", "linux"), out=tmp_path),
                             artifacts=[{"path": "app/build/outputs/apk/foss/debug/calc-foss-debug.apk"}])]
    monkeypatch.setattr(T, "resolve", lambda spec, layout, project=None: _target(spec, "android"))
    o.try_on = ["android-35@vm:debian-13-xfce"]
    (t, f, tr, on), = core.plan_tries(o, built, None, None)
    assert (t.name, f.name, on, tr.wait_s) == ("android-35@vm:debian-13-xfce", "calc-foss-debug.apk", "build", 5.0)


class FakeDevice:
    def __init__(self, running=True, launcher="org.x/.Main", crashed=None, earlier=()):
        self.host = FakeHost()
        self.have = {"com.android.settings"}
        self.running, self._launcher, self.started = running, launcher, []
        self.crashed = (not running) if crashed is None else crashed
        self.earlier = list(earlier)                # the crash log's lines from before the try

    def packages(self):
        return set(self.have)

    def install(self, path):
        self.have.add("org.x")
        return 0, "Performing Streamed Install\nSuccess"

    def launcher(self, package):
        return self._launcher

    def start_app(self, comp):
        self.started.append(comp)
        return 0, "Status: ok"

    def pid(self, package):
        return "3075" if self.running else ""

    def crash_log(self, package):
        now = ["FATAL EXCEPTION: main", "java.lang.IllegalStateException: boom"] if self.crashed and self.started else []
        return [*self.earlier, *now]

    def exit_reason(self, package):
        return "APP CRASH(EXCEPTION): crash"

    def push(self, apk):
        dest = ".cache/wjtest/apk/0123456789abcdef.apk"
        return dest if self.host.put(apk, dest) else ""

    def screencap(self, dest):
        from wjtest.agent.image import Image
        img = Image(2, 1, bytes([0, 0, 0, 255, 255, 255]))
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(img.png())
        return True


def test_the_try_installs_starts_and_shows_the_app(tmp_path):
    apk = tmp_path / "calc.apk"
    apk.write_bytes(b"PK")
    d = FakeDevice()
    rc = androidtry.check(d, str(apk), apk.name, tmp_path / "out", "android-35", Try(wait_s=0), log=lambda s: None)
    import json
    res = json.loads((tmp_path / "out" / "results.json").read_text())
    assert rc == 0 and [r["result"] for r in res["results"]] == ["PASS"] * 5
    assert res["info"]["package"] == "org.x" and d.started == ["org.x/.Main"]
    assert res["results"][-1]["evidence"] == [["screen", "shots/screen.png"]]
    assert d.host.put_files == [("calc.apk", ".cache/wjtest/apk/0123456789abcdef.apk")]
    # [try] app names the activity itself.
    d = FakeDevice(launcher="")
    androidtry.check(d, str(apk), apk.name, tmp_path / "o2", "android-35", Try(wait_s=0, app="org.x/.Other"),
                     log=lambda s: None)
    assert d.started == ["org.x/.Other"]


def test_an_app_that_ends_fails_with_its_crash(tmp_path):
    apk = tmp_path / "calc.apk"
    apk.write_bytes(b"PK")
    rc = androidtry.check(FakeDevice(running=False), str(apk), apk.name, tmp_path / "out", "android-35",
                          Try(wait_s=0), log=lambda s: None)
    import json
    last_ = json.loads((tmp_path / "out" / "results.json").read_text())["results"][-1]
    assert rc == 1 and last_["result"] == "FAIL" and "boom" in " ".join(last_["details"])
    assert "(APP CRASH(EXCEPTION): crash)" in last_["details"][0]
    rc = androidtry.check(FakeDevice(launcher=""), str(apk), apk.name, tmp_path / "o3", "android-35",
                          Try(wait_s=0), log=lambda s: None)
    assert rc == 1


def test_an_app_that_crashed_and_was_restarted_fails(tmp_path):
    apk = tmp_path / "calc.apk"
    apk.write_bytes(b"PK")
    rc = androidtry.check(FakeDevice(running=True, crashed=True), str(apk), apk.name, tmp_path / "out",
                          "android-35", Try(wait_s=0), log=lambda s: None)
    import json
    last_ = json.loads((tmp_path / "out" / "results.json").read_text())["results"][-1]
    assert rc == 1 and last_["result"] == "FAIL" and "crashed and Android started it again" in last_["details"][0]
    assert "boom" in " ".join(last_["details"])


def test_a_try_counts_only_the_crashes_after_its_app_started(tmp_path):
    """A running device's crash log may hold the app's earlier crashes: they fail nothing, and
    a crash of this try's is said without them."""
    import json
    apk = tmp_path / "calc.apk"
    apk.write_bytes(b"PK")
    old = ["12-17 09:00:00.000  2001  2001 E AndroidRuntime: java.lang.RuntimeException: yesterday"]
    assert androidtry.check(FakeDevice(earlier=old), str(apk), apk.name, tmp_path / "out", "android-35",
                            Try(wait_s=0), log=lambda s: None) == 0
    assert androidtry.check(FakeDevice(running=True, crashed=True, earlier=old), str(apk), apk.name, tmp_path / "o2",
                            "android-35", Try(wait_s=0), log=lambda s: None) == 1
    details = " ".join(json.loads((tmp_path / "o2" / "results.json").read_text())["results"][-1]["details"])
    assert "boom" in details and "yesterday" not in details
    assert androidtry.check(FakeDevice(running=False, earlier=old), str(apk), apk.name, tmp_path / "o3", "android-35",
                            Try(wait_s=0), log=lambda s: None) == 1
    details = " ".join(json.loads((tmp_path / "o3" / "results.json").read_text())["results"][-1]["details"])
    assert "boom" in details and "yesterday" not in details


def test_only_an_apk_goes_on_a_device(tmp_path):
    f = tmp_path / "app.deb"
    f.write_bytes(b"x")
    assert androidtry.check(FakeDevice(), str(f), f.name, tmp_path / "out", "android-35", Try(wait_s=0),
                            log=lambda s: None) == 1


COMPOSE = """<?xml version='1.0' encoding='UTF-8' standalone='yes' ?><hierarchy rotation="0">
<node text="" class="android.widget.FrameLayout" clickable="false" bounds="[0,0][1080,2400]">
<node text="" class="android.widget.EditText" clickable="true" focused="true" bounds="[42,338][1038,506]">
<node text="Title" class="android.widget.TextView" clickable="false" bounds="[84,380][206,464]" /></node>
<node text="" class="android.view.View" clickable="true" bounds="[913,2170][1039,2296]">
<node text="" content-desc="Save task" class="android.view.View" clickable="false" bounds="[944,2201][1007,2264]" /></node>
</node></hierarchy>"""


def test_a_compose_button_is_named_by_its_label_and_said_once():
    found = android.elements(COMPOSE)
    assert [(e["class"], e["name"]) for e in found] == [("EditText", "Title"), ("View", "Save task")]
    assert len(android.elements(COMPOSE, everything=True)) == 5


def test_what_the_keyboard_covers_is_said_and_found_last():
    h = FakeHost({"dumpsys": b"1\n    touchable region=SkRegion((0,1517,1080,2400))\n"})
    kb = android.Device(h).keyboard()
    assert kb == [0, 1517, 1080, 2400]
    assert android.Device(FakeHost({"dumpsys": b"0\n    touchable region=SkRegion((0,1517,1080,2400))\n"})).keyboard() is None
    save = android.find(android.elements(COMPOSE, keyboard=kb), "save task")
    assert "covered" in save["states"] and save["center"] == [976, 2233]
    assert "covered" not in android.find(android.elements(COMPOSE), "save task")["states"]


def test_the_devices_vm_starts_and_finishes_as_the_linux_machine_it_is(monkeypatch):
    seen = []
    monkeypatch.setattr(T.VM, "start", lambda self, ctx: seen.append(self.os))
    monkeypatch.setattr(T.VM, "finish", lambda self, ctx, keep: seen.append(self.os) or {"ref": "m/l-1"})
    monkeypatch.setattr(android.Device, "start", lambda self, window=True, timeout=0: 4.2)
    t = _target("android-35@vm:debian-13-xfce", "android")
    t.device, t.api, t.window, t.dev, t.vm, t.ref = "android-35", 35, True, None, None, "m/l-1"
    t.status = lambda *a: None
    ctx = SimpleNamespace(sink=SimpleNamespace(note=lambda s: None))
    t.start(ctx)
    assert t.finish(ctx, keep=True) == {"ref": "m/l-1", "device": "android-35"}
    assert seen == ["linux", "linux"] and t.os == "android"


def test_a_device_is_tried_never_built_on(monkeypatch, tmp_path):
    t = _target("android-35@vm:debian-13-xfce", "android")
    monkeypatch.setattr(T, "resolve", lambda *a, **k: t)
    monkeypatch.chdir(tmp_path)
    with pytest.raises(ui.Fatal, match="--try-on android-35@vm:debian-13-xfce") as e:
        core.run_set(core.parse(["--on", "android-35@vm:debian-13-xfce", "--", "echo hi"]), config.Layout())
    assert e.value.code == ui.USAGE


def test_a_lease_whose_device_doesnt_boot_is_released(monkeypatch):
    from wjtest.cli import androidcmds, clientcmds
    from wjtest.client import Client
    from wjtest.providers import qemu
    from wjtest.catalog import guests
    gone = []
    monkeypatch.setattr(clientcmds, "lease_vm", lambda *a, **k: (0, "debian-13-xfce/l-1", {"id": "L1"}, ""))
    monkeypatch.setattr(Client, "request", lambda self, method, path, *a, **k: gone.append((method, path)) or {})
    monkeypatch.setattr(guests, "load", lambda ref, layout: SimpleNamespace(ref=ref))
    monkeypatch.setattr(qemu, "VM", lambda g, layout: SimpleNamespace(g=g, wait_ssh=lambda s: True))

    def no_boot(self, window=True, timeout=0):
        raise ui.Fatal("the device didn't finish booting")
    monkeypatch.setattr(android.Device, "start", no_boot)
    with pytest.raises(ui.Fatal, match="debian-13-xfce/l-1 released"):
        androidcmds.lease(["android-35@vm:debian-13-xfce"], config.Layout())
    assert gone == [("DELETE", "/leases/L1")]
    gone.clear()
    with pytest.raises(ui.Fatal, match="stays leased"):
        androidcmds.lease(["android-35@vm:debian-13-xfce", "--keep"], config.Layout())
    assert gone == []


# ---- a device on this computer (android-35@host) ------------------------------------------------------

def test_a_device_on_this_computer_is_its_own_spelling():
    assert android.parse("android-35@host") == ("android-35", android.HOST)
    assert android.parse("android-35@vm:debian-13-xfce") == ("android-35", "vm:debian-13-xfce")
    assert android.parse("c-cmake@host") is None


def test_a_device_on_this_computer_is_a_target_of_its_own(monkeypatch):
    from wjtest.catalog import engines
    from wjtest.containers import envs
    monkeypatch.setattr(envs, "_builtin", None)             # the built-in environments (conftest: none)
    seen = []
    monkeypatch.setattr(engines, "refuse_off", lambda eid: seen.append(eid))
    t = T.resolve("android-35@host", config.Layout())
    assert isinstance(t, T.AndroidHost) and (t.kind, t.os, t.device, t.api) == ("android", "android", "android-35", 35)
    assert seen == ["devices"]                                   # the Devices setting decides
    assert t.describe()["on"] == "host" and t.licences() == ["android-sdk"]
    assert isinstance(T.resolve("android@host", config.Layout()), T.Host)      # an environment's, not a device


class FakeEnv:
    name = "android-sdk-android-emulator-0123456789ab"

    def __init__(self, path):
        self.path = path
        self.prefix = path / "env"
        (path / "basics").mkdir(parents=True, exist_ok=True)


def test_this_computers_device_is_apart_from_the_users_own_android(monkeypatch, tmp_path):
    """Its port above what adb looks at by itself, wjtest's adb server, HOME a folder of
    wjtest's, its process group recorded and ended."""
    import json
    from wjtest import hostenvs
    layout = config.Layout(tmp_path / "home")
    he = FakeEnv(tmp_path / "env")
    monkeypatch.setattr(hostenvs, "environ", lambda he, layout=None: {"PATH": "/usr/bin", "ANDROID_ADB_SERVER_PORT": "20501"})
    monkeypatch.setattr(android, "available_mb", lambda: 16000)
    monkeypatch.setattr(android, "desktop_session", lambda: None)         # no desktop to show it on
    monkeypatch.setattr(hostenvs.HostEnv, "complete", property(lambda self: True))   # the store's, as found again
    busy = {5600}
    monkeypatch.setattr(android, "_port_free", lambda p: p not in busy)
    started, ran = [], []

    class P:
        pid = 4242
    monkeypatch.setattr(android.subprocess, "Popen", lambda argv, **k: started.append((argv, k)) or P())
    monkeypatch.setattr(android.subprocess, "run", lambda argv, **k: ran.append((argv, k)) or subprocess.CompletedProcess(argv, 0, b"", b""))
    alive = {4242}
    monkeypatch.setattr(android, "_group_alive", lambda pg: pg in alive)
    h = android.LocalHost(he, layout)
    assert h.serial == ""                                       # not started: never another device's
    h.launch(["-avd", "wjtest-35", "-read-only"], window=True, holder="alice")
    argv, kw = started[0]
    assert argv[-7:] == ["emulator", "-avd", "wjtest-35", "-read-only", "-port", "5602", "-no-window"]   # headless
    assert kw["start_new_session"] and kw["env"]["HOME"] == str(layout.root / "android" / "home")
    assert h.serial == "emulator-5602" and "adb start-server" in ran[0][0][-1]
    rec = json.loads((layout.state / "android" / "devices" / "emulator-5602.json").read_text())
    assert rec == {**rec, "port": 5602, "pgid": 4242, "env": he.name, "holder": "alice", "device": "android-35"}
    assert android.LocalHost.current(layout).serial == "emulator-5602"     # a later command finds it
    killed = []
    monkeypatch.setattr(android.os, "killpg", lambda pg, sig: killed.append(sig) or alive.discard(pg))
    monkeypatch.setattr(android.time, "sleep", lambda s: None)
    h.end()
    assert killed == [signal.SIGTERM] and android.host_devices(layout) == []
    assert "adb kill-server" in ran[-1][0][-1]                  # the last one: wjtest's adb server too


def test_several_devices_run_on_this_computer_as_memory_allows(monkeypatch, tmp_path):
    """Each an instance of the environment, on a port of its own; another refused without the
    memory for it; the adb server kept while one still runs; host alone names the only one."""
    from wjtest import hostenvs
    layout = config.Layout(tmp_path / "home")
    he = FakeEnv(tmp_path / "env")
    monkeypatch.setattr(hostenvs, "environ", lambda he, layout=None: {"PATH": "/x"})
    monkeypatch.setattr(android, "_port_free", lambda p: True)
    ran = []
    monkeypatch.setattr(hostenvs.HostEnv, "complete", property(lambda self: True))   # the store's, as found again
    monkeypatch.setattr(android.subprocess, "run", lambda argv, **k: ran.append(argv[-1]) or subprocess.CompletedProcess(argv, 0, b"", b""))
    pids = iter([101, 102, 103])

    class P:
        def __init__(self):
            self.pid = next(pids)
    monkeypatch.setattr(android.subprocess, "Popen", lambda argv, **k: P())
    alive = {101, 102, 103}
    monkeypatch.setattr(android, "_group_alive", lambda pg: pg in alive)
    monkeypatch.setattr(android, "available_mb", lambda: 9000)
    a, b = android.LocalHost(he, layout), android.LocalHost(he, layout)
    a.launch(["-avd", "wjtest-35"], window=False, holder="alice")
    b.launch(["-avd", "wjtest-35"], window=False, holder="bob")
    assert (a.serial, b.serial) == ("emulator-5600", "emulator-5602")
    assert [(d["serial"], d["holder"]) for d in android.host_devices(layout)] == [("emulator-5600", "alice"), ("emulator-5602", "bob")]
    with pytest.raises(ui.Fatal, match="several Android devices.*host/emulator-5600, host/emulator-5602"):
        android.LocalHost.current(layout)
    assert android.LocalHost.current(layout, "emulator-5602").holder == "bob"
    monkeypatch.setattr(android, "available_mb", lambda: 2000)
    with pytest.raises(ui.Fatal, match="not enough memory for another Android device.*2 running"):
        android.LocalHost(he, layout).launch(["-avd", "wjtest-35"], window=False)
    monkeypatch.setattr(android.os, "killpg", lambda pg, sig: alive.discard(pg))
    monkeypatch.setattr(android.time, "sleep", lambda s: None)
    ran.clear()
    a.end()
    assert not any("kill-server" in c for c in ran)               # bob's still uses it
    assert android.LocalHost.current(layout).serial == "emulator-5602"


def test_this_computers_device_commands_run_in_its_environment(monkeypatch, tmp_path):
    from wjtest import hostenvs
    layout = config.Layout(tmp_path / "home")
    he = FakeEnv(tmp_path / "env")
    monkeypatch.setattr(hostenvs, "environ", lambda he, layout=None: {"PATH": "/x"})
    ran = []
    monkeypatch.setattr(android.subprocess, "run", lambda argv, **k: ran.append((argv, k)) or subprocess.CompletedProcess(argv, 0, b"1\n", b""))
    d = android.Device(android.LocalHost(he, layout, "emulator-5600"), 35)
    d.tap(10, 20)
    argv, kw = ran[-1]
    assert argv[:2] == [str(he.path / "basics" / "sh"), "-c"] and argv[-1] == "adb -s emulator-5600 shell 'input tap 10 20'"
    assert d.push(Path(__file__)).startswith(str(layout.state / "android" / "apk") + "/")
    assert d.host.path("/a b/x.apk") == "'/a b/x.apk'" and d.host.where == "this computer"
    with pytest.raises(ui.Fatal, match="no Android device on this computer"):
        android.LocalHost.current(config.Layout(tmp_path / "other"))


def test_a_device_on_this_computer_takes_a_try(monkeypatch, tmp_path):
    from wjtest.catalog import engines
    from wjtest.containers import envs
    monkeypatch.setattr(envs, "_builtin", None)
    monkeypatch.setattr(engines, "refuse_off", lambda eid: None)
    o = core.Opts(on=["host"], name="calc", install={"android": "*-debug.apk"}, try_={"wait": "5s"})
    o.try_on = ["android-35@host"]
    built = [SimpleNamespace(state="done", ctx=SimpleNamespace(target=_target("host", "macos"), out=tmp_path),
                             artifacts=[{"path": "out/calc-debug.apk"}])]
    (t, f, tr, on), = core.plan_tries(o, built, config.Layout(tmp_path / "home"), None)
    assert isinstance(t, T.AndroidHost) and f.name == "calc-debug.apk" and on == "host"


def test_an_emulator_this_process_started_is_gone_once_it_ends():
    """Its zombie (not yet reaped) is no running process: a stop doesn't wait out its timeouts."""
    import sys
    p = subprocess.Popen([sys.executable, "-c", "pass"], start_new_session=True)
    import time
    for _ in range(100):
        if not android._group_alive(p.pid):
            break
        time.sleep(0.05)
    assert not android._group_alive(p.pid)


def test_a_window_goes_on_this_accounts_desktop_session(tmp_path, monkeypatch):
    """The session's variables from one of the account's processes in it, not an SSH one's;
    the one with the most of them. None without a desktop."""
    monkeypatch.setattr(android.sys, "platform", "linux")

    def proc(pid, **env):
        d = tmp_path / str(pid)
        d.mkdir()
        (d / "environ").write_bytes(b"\0".join(f"{k}={v}".encode() for k, v in env.items()) + b"\0")
    (tmp_path / "self").mkdir()
    proc(10, HOME="/h", XDG_SESSION_TYPE="tty")                                       # no display
    proc(11, DISPLAY=":0", XDG_SESSION_TYPE="x11", SSH_CONNECTION="1 2 3 4")          # an SSH login
    assert android.desktop_session(tmp_path) is None
    proc(12, DISPLAY=":0", XDG_SESSION_TYPE="x11")
    proc(13, DISPLAY=":0", XDG_SESSION_TYPE="x11", XAUTHORITY="/run/user/1000/gdm/Xauthority",
         XDG_RUNTIME_DIR="/run/user/1000", PATH="/usr/bin")
    assert android.desktop_session(tmp_path) == {"DISPLAY": ":0", "XDG_SESSION_TYPE": "x11",
                                                 "XAUTHORITY": "/run/user/1000/gdm/Xauthority",
                                                 "XDG_RUNTIME_DIR": "/run/user/1000"}


def test_a_window_on_this_computer_only_when_asked_and_there_is_a_desktop(monkeypatch, tmp_path):
    from wjtest import hostenvs
    layout = config.Layout(tmp_path / "home")
    monkeypatch.setattr(hostenvs, "environ", lambda he, layout=None: {"PATH": "/x"})
    monkeypatch.setattr(android, "_port_free", lambda p: True)
    monkeypatch.setattr(android.subprocess, "run", lambda argv, **k: subprocess.CompletedProcess(argv, 0, b"", b""))
    started = []

    class P:
        pid = 4242
    monkeypatch.setattr(android.subprocess, "Popen", lambda argv, **k: started.append((argv, k["env"])) or P())
    monkeypatch.setattr(android, "desktop_session", lambda: {"DISPLAY": ":0"})
    monkeypatch.setattr(android, "available_mb", lambda: None)
    monkeypatch.setattr(android, "host_devices", lambda layout=None: [])
    h = android.LocalHost(FakeEnv(tmp_path / "env"), layout)
    h.launch(["-avd", "wjtest-35"], window=True)
    assert "-no-window" not in started[-1][0] and started[-1][1]["DISPLAY"] == ":0" and h.window
    assert android.LocalHost(h.he, layout, h.serial).window          # said by its record
    h.launch(["-avd", "wjtest-35"], window=False)
    assert "-no-window" in started[-1][0] and "DISPLAY" not in started[-1][1] and not h.window
    monkeypatch.setattr(android, "desktop_session", lambda: None)
    h.launch(["-avd", "wjtest-35"], window=True)
    assert "-no-window" in started[-1][0] and not h.window


def test_the_devices_running_on_this_computer_are_listed_by_their_record(monkeypatch, tmp_path):
    import json
    layout = config.Layout(tmp_path / "home")
    assert android.host_devices(layout) == []
    d = layout.state / "android" / "devices"
    d.mkdir(parents=True)
    (d / "emulator-5602.json").write_text(json.dumps(
        {"port": 5602, "pgid": 4242, "env": "e-1", "started": 1.0, "window": True, "device": "android-35", "holder": "bob"}))
    monkeypatch.setattr(android, "_group_alive", lambda pg: pg == 4242)
    assert android.host_devices(layout) == [{"serial": "emulator-5602", "device": "android-35", "env": "e-1",
                                             "started": 1.0, "window": True, "holder": "bob", "kept": "", "profile": "",
                                             "pgid": 4242}]
    with pytest.raises(ValueError, match="no device emulator-5600"):
        android.stop_host_device("emulator-5600", layout)
    tmp = android.device_tmp("emulator-5602", layout)
    tmp.mkdir(parents=True)
    monkeypatch.setattr(android, "_group_alive", lambda pg: False)
    assert android.host_devices(layout) == [] and not (d / "emulator-5602.json").exists()   # gone: its record too
    assert not tmp.exists()                                                                  # and its temporary files


def test_a_nodes_service_outlives_a_restart_of_wjtestd_alone():
    """The node's systemd unit stops wjtestd only: its VMs and devices keep running."""
    from pathlib import Path

    from wjtest.cli import nodecmds
    assert "\nKillMode=process\n" in nodecmds.unit_text("/usr/bin/python3", Path("/var/lib/wjtest"), "wjtest")


def test_a_kept_device_is_a_copy_of_its_own_started_writable(monkeypatch, tmp_path):
    """Made from the environment's AVD (its path rewritten), started without -read-only on its
    own AVD home, once at a time; removed only when stopped."""
    from wjtest import hostenvs
    layout = config.Layout(tmp_path / "home")
    he = FakeEnv(tmp_path / "env")
    src = tmp_path / "env-avd"
    (src / "wjtest-35.avd" / "snapshots").mkdir(parents=True)
    (src / "wjtest-35.avd" / "config.ini").write_text("hw.ramSize=2048\n")
    (src / "wjtest-35.ini").write_text(f"avd.ini.encoding=UTF-8\npath={src}/wjtest-35.avd\ntarget=android-35\n")
    monkeypatch.setattr(hostenvs, "environ", lambda he, layout=None, **k: {"PATH": "/x", "ANDROID_AVD_HOME": str(src)})
    monkeypatch.setattr(hostenvs.HostEnv, "complete", property(lambda self: True))
    with pytest.raises(ValueError, match="lower-case"):
        android.keep_device(he, 35, "My Phone", "alice", layout)
    d = android.keep_device(he, 35, "k1", "alice", layout)
    assert (d / "avd" / "wjtest-35.avd" / "config.ini").read_text() == "hw.ramSize=2048\n"
    assert f"path={d}/avd/wjtest-35.avd" in (d / "avd" / "wjtest-35.ini").read_text()
    assert [(k["name"], k["owner"], k["device"]) for k in android.kept_devices(layout)] == [("k1", "alice", "android-35")]
    with pytest.raises(ValueError, match="exists already"):
        android.keep_device(he, 35, "k1", "alice", layout)
    monkeypatch.setattr(android, "_port_free", lambda p: True)
    monkeypatch.setattr(android, "available_mb", lambda: None)
    monkeypatch.setattr(android.subprocess, "run", lambda argv, **k: subprocess.CompletedProcess(argv, 0, b"1\n", b""))
    started = []

    class P:
        pid = 777
    monkeypatch.setattr(android.subprocess, "Popen", lambda argv, **k: started.append((argv, k["env"])) or P())
    monkeypatch.setattr(android, "_group_alive", lambda pg: pg == 777)
    dev = android.Device(android.LocalHost(he, layout, kept="k1"), 35)
    dev.start(window=False, holder="alice")
    argv, env = started[-1]
    assert "-read-only" not in argv and env["ANDROID_AVD_HOME"] == str(d / "avd")
    assert android.host_devices(layout)[0]["kept"] == "k1"
    assert android.LocalHost.current(layout, dev.serial).kept == "k1"            # its record says so
    with pytest.raises(ui.Fatal, match="runs already"):
        android.LocalHost(he, layout, kept="k1").launch(["-avd", "wjtest-35"], window=False)
    with pytest.raises(ValueError, match="stop it first"):
        android.forget_kept("k1", layout)
    monkeypatch.setattr(android, "_group_alive", lambda pg: False)
    android.forget_kept("k1", layout)
    assert android.kept_devices(layout) == [] and not d.exists()


def test_a_try_attaches_to_a_running_device_of_its_users_and_leaves_it_running(monkeypatch, tmp_path):
    from wjtest import agents
    from wjtest.run import targets as T
    layout = config.Layout(tmp_path / "home")
    monkeypatch.setattr(config, "engine_mode", lambda eid: "on")
    assert android.parse("android-35@host/emulator-5602") == ("android-35", "host/emulator-5602")
    assert android.parse("android-35@host/galaxy") == ("android-35", "host/galaxy")     # a phone joined here
    assert android.parse("android@host/galaxy") == ("android", "host/galaxy")           # whichever version it runs
    assert android.parse("android@host") is None and android.parse("android@vm:debian-13") is None
    t = T.AndroidHost("android-35@host/emulator-5602", layout)
    assert t.attach == "emulator-5602" and t.licences() == []
    rec = {"serial": "emulator-5602", "device": "android-35", "env": "e", "started": 1.0, "window": False, "holder": "bob", "kept": "", "profile": ""}
    monkeypatch.setattr(android, "host_devices", lambda layout=None: [rec])
    monkeypatch.setattr(android.LocalHost, "current", classmethod(lambda cls, layout=None, serial="": SimpleNamespace(serial=serial, kept="")))
    monkeypatch.setattr(agents, "current", lambda env=None: "")
    monkeypatch.setattr("getpass.getuser", lambda: "alice")
    ctx = SimpleNamespace(layout=layout, sink=SimpleNamespace(note=lambda m: None), rid="r1")
    with pytest.raises(ui.Fatal, match="bob's device"):
        t.start(ctx)
    rec["holder"] = "alice"
    monkeypatch.setattr(android.Device, "booted", lambda self: True)
    t.start(ctx)
    stopped = []
    monkeypatch.setattr(android.Device, "stop", lambda self: stopped.append(1))
    assert t.finish(ctx, keep=False) == {"device": "android-35", "ref": "host/emulator-5602"} and stopped == []   # left running, the run's


def test_an_apk_is_opened_on_a_device_by_its_package_even_when_installed_before(monkeypatch, tmp_path):
    apk = tmp_path / "app-debug.apk"
    apk.write_bytes(b"apk")
    dev = android.Device(SimpleNamespace(serial="emulator-5600", where="this computer"), 35)
    monkeypatch.setattr(dev, "packages", lambda: {"com.example.app"})               # there already: no new one
    monkeypatch.setattr(dev, "push", lambda p: "/x/1.apk")
    monkeypatch.setattr(dev, "install", lambda r: (0, "Success"))
    monkeypatch.setattr(dev, "apk_package", lambda r: "com.example.app")
    monkeypatch.setattr(dev, "launcher", lambda pkg: f"{pkg}/.Main")
    started = []
    monkeypatch.setattr(dev, "start_app", lambda comp: started.append(comp) or (0, "Status: ok"))
    assert dev.open_apk(apk) == {"package": "com.example.app", "component": "com.example.app/.Main"} and started
    monkeypatch.setattr(dev, "launcher", lambda pkg: "")
    with pytest.raises(ui.Fatal, match="no launcher activity"):
        dev.open_apk(apk)
    monkeypatch.setattr(dev, "install", lambda r: (1, "INSTALL_FAILED_NO_MATCHING_ABIS"))
    with pytest.raises(ui.Fatal, match="NO_MATCHING_ABIS"):
        dev.open_apk(apk)


def test_android_open_starts_a_device_here_opens_the_apk_and_says_so(monkeypatch, tmp_path, capsys):
    from wjtest.cli import androidcmds
    layout = config.Layout(tmp_path / "home")
    apk = tmp_path / "app.apk"
    apk.write_bytes(b"apk")
    events = []

    class Dev:
        serial = "emulator-5602"

        def start(self, window, holder, end_failed=False):
            events.append(("start", window, end_failed))
            return 3.0

        def open_apk(self, f):
            events.append(("open", f.name))
            return {"package": "com.example", "component": "com.example/.Main"}

        def stop(self):
            events.append(("stop",))
    monkeypatch.setattr(android, "on_host", lambda api, layout=None, **k: Dev())
    assert androidcmds.open_apk([str(apk), "--on", "host"], layout) == 0
    assert events == [("start", False, True), ("open", "app.apk")]   # left running; ended if it didn't boot
    line = [x for x in capsys.readouterr().out.splitlines() if x.startswith(androidcmds.RESULT)][-1]
    assert '"ref": "host/emulator-5602"' in line and '"package": "com.example"' in line
    with pytest.raises(ui.Fatal, match="an .apk file"):
        androidcmds.open_apk([str(tmp_path / "nope.txt"), "--on", "host"], layout)


def test_android_open_checks_into_a_folder_for_another_computer_and_keeps_its_device(monkeypatch, tmp_path):
    """--check --out DIR --app --wait: the try a run on <node>/android-35@host asks of the node;
    its holder that computer's user (WJTEST_HOSTWORK_USER); --keep: the device left running,
    its ref in DIR/device.json; without it, stopped."""
    import json

    from wjtest.checks import androidtry
    from wjtest.cli import androidcmds
    layout = config.Layout(tmp_path / "home")
    apk = tmp_path / "app.apk"
    apk.write_bytes(b"apk")
    events, tried = [], []

    class Dev:
        serial = "emulator-5602"

        def start(self, window, holder, end_failed=False):
            events.append(("start", holder))
            return 3.0

        def stop(self):
            events.append(("stop",))
    monkeypatch.setattr(android, "on_host", lambda api, layout=None, **k: Dev())
    monkeypatch.setattr(androidtry, "check", lambda d, f, name, out, device, t=None, log=None: tried.append((out, t)) or 1)
    from wjtest import licenses
    monkeypatch.setenv("WJTEST_HOSTWORK_USER", "alice")
    monkeypatch.setattr(licenses, "GRANTED", {})              # what open_apk's brought licences set
    out = tmp_path / "out"
    rc = androidcmds.open_apk([str(apk), "--on", "host", "--check", "--out", str(out), "--app", "a.b", "--wait", "5",
                               "--keep-failed"], layout)
    assert rc == 1 and events == [("start", "alice")] and tried[0][0] == out and (tried[0][1].app, tried[0][1].wait_s) == ("a.b", 5)
    assert json.loads((out / "device.json").read_text()) == {"ref": "host/emulator-5602", "device": "android-35"}
    events.clear()
    (out / "device.json").unlink()
    androidcmds.open_apk([str(apk), "--on", "host", "--check", "--out", str(out)], layout)
    assert events == [("start", "alice"), ("stop",)] and not (out / "device.json").exists()
    # on the user's running device: left running, and the run's (Rebuild & reinstall's)
    monkeypatch.setattr(androidcmds, "_device", lambda on, layout: (SimpleNamespace(host=SimpleNamespace(holder="alice")),
                                                                     ("host/emulator-5604", None)))
    androidcmds.open_apk([str(apk), "--on", "host/emulator-5604", "--check", "--out", str(out)], layout)
    assert json.loads((out / "device.json").read_text())["ref"] == "host/emulator-5604"


def test_android_open_downloads_a_link_each_time(monkeypatch, tmp_path):
    from wjtest import util
    from wjtest.cli import androidcmds
    layout = config.Layout(tmp_path / "home")
    got = []

    def curl(url, out, *extra):
        got.append(url)
        out.write_bytes(b"apk")
        return True
    monkeypatch.setattr(util, "curl", curl)
    f = androidcmds._apk_of("https://example.com/dl/app-release.apk?x=1", layout)
    assert f.name == "app-release.apk" and f.read_bytes() == b"apk" and not f.with_name("app-release.apk.part").exists()
    assert androidcmds._apk_of("https://example.com/dl/app-release.apk?x=1", layout) == f and len(got) == 2
    assert androidcmds._apk_of(str(tmp_path / "x.apk"), layout) == (tmp_path / "x.apk").resolve()


def test_a_check_on_a_device_that_had_the_app_finds_it_by_the_apks_package(tmp_path):
    """A running device's check: the app there already is replaced, not added (I3 asks aapt2)."""
    import json
    apk = tmp_path / "calc.apk"
    apk.write_bytes(b"PK")
    d = FakeDevice()
    d.have.add("org.x")
    d.apk_package = lambda remote: "org.x"
    assert androidtry.check(d, str(apk), apk.name, tmp_path / "out", "android-35", Try(wait_s=0), log=lambda s: None) == 0
    i3 = json.loads((tmp_path / "out" / "results.json").read_text())["results"][2]
    assert i3["result"] == "PASS" and "replaced" in i3["details"][0]
    d.apk_package = lambda remote: ""                                   # nothing to read it with
    assert androidtry.check(d, str(apk), apk.name, tmp_path / "o2", "android-35", Try(wait_s=0), log=lambda s: None) == 1


def _bare_device(monkeypatch, answers):
    """An android.Device whose shell answers from answers (command -> (rc, text)), recording what it ran."""
    import subprocess
    d = android.Device.__new__(android.Device)
    d.ran = []

    def shell(self, command, timeout=120):
        self.ran.append(command)
        rc, text = next(((rc, t) for k, (rc, t) in answers.items() if k in command), (0, ""))
        return subprocess.CompletedProcess(command, rc, text.encode(), b"")
    monkeypatch.setattr(android.Device, "shell", shell)
    monkeypatch.setattr(android.Device, "serial", property(lambda self: "emulator-5600"), raising=False)
    return d


def test_a_devices_apps_actions_and_rotation(monkeypatch):
    d = _bare_device(monkeypatch, {
        "pm list packages -3": (0, "com.b.app|10191|2.0|\ncom.a.app|10190|1.0.3|4321\nnot a line\n"),
        "pm clear": (0, "Success"), "pm uninstall": (0, "Failure [DELETE_FAILED_INTERNAL_ERROR]"),
        "cmd window user-rotation lock": (0, ""), "cmd window user-rotation": (0, "lock 3"),
        "dumpsys window displays": (0, "  mCurrentRotation=ROTATION_0"), "resolve-activity": (0, "priority=0\ncom.a.app/.Main"),
        "am start": (0, "Status: ok")})
    assert d.apps() == [{"package": "com.a.app", "uid": "10190", "version": "1.0.3", "running": True},
                        {"package": "com.b.app", "uid": "10191", "version": "2.0", "running": False}]
    assert d.app_action("com.a.app", "clear") == "Success"
    with pytest.raises(ui.Fatal, match="DELETE_FAILED"):
        d.app_action("com.a.app", "uninstall")
    assert d.app_action("com.a.app", "launch") == "com.a.app/.Main"
    with pytest.raises(ui.Fatal):
        d.app_action("com.a.app", "format")
    monkeypatch.setattr(android.time, "sleep", lambda s: None)
    assert d.rotate() == {"rotation": 0, "shown": 0}                     # 3, a quarter on: 0
    assert "cmd window user-rotation lock 0" in d.ran[-2]


def test_an_apps_runtime_permissions_are_read_from_dumpsys():
    dump = """Packages:
  Package [com.a.app] (1234):
    requested permissions:
      android.permission.INTERNET
      android.permission.CAMERA
    install permissions:
      android.permission.INTERNET: granted=true
    User 0: ceDataInode=1 installed=true
      runtime permissions:
        android.permission.CAMERA: granted=false, flags=[ USER_SENSITIVE_WHEN_GRANTED ]
        android.permission.POST_NOTIFICATIONS: granted=true, flags=[ ]
      enabledComponents:
"""
    assert android.permissions(dump) == [{"name": "android.permission.CAMERA", "granted": False},
                                         {"name": "android.permission.POST_NOTIFICATIONS", "granted": True}]


def test_crash_reports_are_each_crashing_process_newest_first():
    log = """12-17 20:50:27.600  4100  4100 E AndroidRuntime: FATAL EXCEPTION: main
12-17 20:50:27.601  4100  4100 E AndroidRuntime: Process: com.a.app, PID: 4100
12-17 20:50:27.602  4100  4100 E AndroidRuntime: java.lang.IllegalStateException: no view
12-17 20:50:27.603  4100  4100 E AndroidRuntime: \tat com.a.app.Main.onCreate(Main.java:12)
12-17 20:51:02.100  5200  5200 F DEBUG   : *** *** *** *** *** *** *** *** *** *** *** *** *** *** *** ***
12-17 20:51:02.101  5200  5200 F DEBUG   : pid: 5150, tid: 5150, name: b.native  >>> com.b.native <<<
12-17 20:51:02.102  5200  5200 F DEBUG   : signal 11 (SIGSEGV), code 1 (SEGV_MAPERR), fault addr 0x0
12-17 20:51:03.000  6000  6000 I something: unrelated
"""
    got = android.crash_reports(log)
    assert [(c["package"], c["native"], c["title"]) for c in got] == [
        ("com.b.native", True, "signal 11 (SIGSEGV), code 1 (SEGV_MAPERR), fault addr 0x0"),
        ("com.a.app", False, "java.lang.IllegalStateException: no view")]
    assert got[1]["pid"] == "4100" and len(got[1]["lines"]) == 4


def test_the_emulator_tabs_values_are_checked_before_they_run():
    ec = android.emulator_command
    assert ec("location", "48.8584, 2.2945") == ("emu", "geo", "fix", "2.2945", "48.8584")
    assert ec("airplane", "on") == ("shell", "cmd connectivity airplane-mode enable")
    assert ec("app_locale", "com.a.app|pt-BR") == ("shell", "cmd locale set-app-locales com.a.app --locales pt-BR")
    assert ec("app_locale", "com.a.app|") == ("shell", "cmd locale set-app-locales com.a.app --locales ''")
    assert ec("link", "myapp://x?a=1&b=2") == ("shell", "am start -W -a android.intent.action.VIEW -d 'myapp://x?a=1&b=2'")
    assert ec("sms", "+15551234|hi; there") == ("emu", "sms", "send", "+15551234", "hi; there")
    assert ec("snapshot_save", "before-login") == ("emu", "avd", "snapshot", "save", "before-login")
    for action, value in [("location", "91,0"), ("battery", "101"), ("night", "maybe"), ("speed", "5g"), ("font_scale", "9"),
                          ("density", "10"), ("app_locale", "com.a.app|x;rm"), ("link", "no scheme"), ("call", "12;34"),
                          ("sms", "5551234|two\nlines"), ("finger", "11"), ("snapshot_load", "../x"), ("reboot", "")]:
        with pytest.raises(ui.Fatal):
            ec(action, value)


# ---- wjtest's screen commands on a device (devicecmds.py) -----------------------------------------

def test_a_devices_ref_names_its_serial():
    assert android.device_serial("host/emulator-5600") == "emulator-5600"
    assert android.device_serial("android-35@host/emulator-5602") == "emulator-5602"
    for ref in ("host/-x", "debian-13/l-1", "container:host/emulator-5600", "host/emulator-5600/x"):
        assert android.device_serial(ref) is None


def test_keys_and_key_combinations_are_androids_key_events():
    assert android.key_command("back") == "input keyevent 4"
    assert android.key_command("a") == "input keyevent KEYCODE_A"
    assert android.key_command("ctrl+a") == "input keycombination KEYCODE_CTRL_LEFT KEYCODE_A"
    assert android.key_command("F5") == "input keyevent KEYCODE_F5"
    with pytest.raises(ui.Fatal):
        android.keycode("nonsense")


def test_the_steps_a_device_takes_are_checked_first():
    steps = android.parse_steps([{"click": [10, 20]}, {"key": "home"}])
    assert steps[0]["do"] == "click" and steps[1] == {"do": "key", "command": "input keyevent 3"}
    for bad in ([{"key": "nonsense"}], [{"fly": 1}], "x", [{"wait": 1}] * 51):
        with pytest.raises(ui.Fatal):
            android.parse_steps(bad)


def test_clicks_are_taps_and_drags_and_scrolls_are_swipes():
    h = FakeHost({"wm size": b"Physical size: 1080x2400\n"})
    d = android.Device(h)
    steps = android.parse_steps([{"click": [5, 6]}, {"click": [5, 6], "button": "right"},
                                 {"click": [5, 6], "double": True}, {"drag": [1, 2, 3, 4]},
                                 {"scroll": [500, 1200, "down", 2]}, {"key": "back"}])
    assert d.play(steps) == {"width": 1080, "height": 2400}
    sent = [c.split("; ", 1)[1] for c in h.commands if "wm size" not in c]
    assert [c.split(" shell ", 1)[1] for c in sent] == [
        "'input tap 5 6'", "'input swipe 5 6 5 6 700'", "'input tap 5 6; input tap 5 6'",
        "'input swipe 1 2 3 4 500'", "'input swipe 500 1200 500 600 320'", "'input keyevent 4'"]
    for refused in ({"move": [1, 1]}, {"click": [1, 1], "button": "middle"}):
        with pytest.raises(ui.Fatal, match="touch screen"):
            d.play(android.parse_steps([refused]))


def test_a_devices_windows_are_its_activities_the_one_in_front_first():
    out = b"""  Task id #12
  * Hist  #0: ActivityRecord{a1 u0 com.android.chrome/org.chromium.chrome.browser.ChromeTabbedActivity t12}
  Task id #1
  * Hist  #0: ActivityRecord{b2 u0 com.google.android.apps.nexuslauncher/.NexusLauncherActivity t1}
  topResumedActivity=ActivityRecord{b2 u0 com.google.android.apps.nexuslauncher/.NexusLauncherActivity t1}
"""
    d = android.Device(FakeHost({"dumpsys activity": out}))
    assert d.activities() == [
        {"title": "com.google.android.apps.nexuslauncher.NexusLauncherActivity", "app": "com.google.android.apps.nexuslauncher", "active": True},
        {"title": "org.chromium.chrome.browser.ChromeTabbedActivity", "app": "com.android.chrome", "active": False}]


def test_a_devices_ref_is_a_path_to_its_routes_here_or_on_a_node(tmp_path):
    from wjtest.cli import devicecmds, screencmds
    layout = config.Layout(tmp_path / "home")
    (layout.root / "nodes" / "lin1").mkdir(parents=True)
    (layout.root / "nodes" / "lin1" / "node.json").write_text("{}")
    assert devicecmds.at("host/emulator-5600", layout) == "/host-devices/emulator-5600"
    assert devicecmds.at("lin1/host/emulator-5600", layout) == "/nodes/lin1/host-devices/emulator-5600"
    assert devicecmds.at("debian-13/l-1", layout) is None and devicecmds.at("container:x", layout) is None
    assert screencmds.where("lin1/host/emulator-5600", layout) == "/nodes/lin1/host-devices/emulator-5600"


def test_a_devices_elements_are_in_the_shape_of_a_desktops(monkeypatch, tmp_path):
    from wjtest.cli import devicecmds, elements
    layout = config.Layout(tmp_path / "home")
    tree = android.elements(UI)
    monkeypatch.setattr(devicecmds, "_request", lambda method, path, layout, body=None, timeout=0:
                        {"size": [1080, 2400], "elements": tree})
    got = elements.elements("host/emulator-5600", layout)
    plus = next(e for e in got["elements"] if e["name"] == "Plus")
    assert (plus["role"], plus["cx"], plus["cy"], plus["width"], plus["app"]) == ("ImageView", 945, 1919, 228, "org.fossify.math")
    assert elements.matches(got["elements"], "plus") and got["desktop"] == "android"


def test_a_png_is_compared_by_its_rows():
    import struct
    import zlib

    from wjtest.cli import screencmds
    from wjtest.daemon.api.devices import png_rows

    def png(pixel):
        rows = b"".join(b"\0" + pixel * 64 for _ in range(48))

        def chunk(kind, body):
            return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))
        return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 64, 48, 8, 6, 0, 0, 0))
                + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))
    a, b = png_rows(png(b"\1\2\3\4")), png_rows(png(rb"\9\9\9\9"))
    assert (a.width, a.height, a.bpp) == (64, 48, 4)
    assert screencmds.moved(a, png_rows(png(b"\1\2\3\4"))) == 0 and screencmds.moved(a, b) == 1.0


def test_an_apk_with_no_device_named_is_tried_on_the_build_computers_own(monkeypatch, tmp_path):
    """[install] android and no try machines: a device of the computer each build ran on (a
    node's: that node's), not the machines; another system's installer still goes on those."""
    seen = []
    monkeypatch.setattr(T, "resolve", lambda spec, layout, project=None: seen.append(spec) or _target(spec, "android"))
    on_node = _target("lin1/host", "linux")
    on_node.node = "lin1"
    for target, want in ((on_node, "lin1/android-35@host"), (_target("docker:debian-13", "linux"), "android-35@host")):
        seen.clear()
        o = core.Opts(on=[target.name], name="todo", install={"android": "*.apk"}, try_={"wait": "15s"})
        built = [SimpleNamespace(state="done", ctx=SimpleNamespace(target=target, out=tmp_path),
                                 artifacts=[{"path": "app/build/outputs/apk/debug/app-debug.apk"}])]
        (t, f, tr, on), = core.plan_tries(o, built, None, None)
        assert seen == [want] and f.name == "app-debug.apk"


def test_an_android_gradle_project_is_suggested_its_apk_and_unit_tests(tmp_path):
    """Suggest: the Android plugin in the top build file makes it an Android project (the
    debug APK, tried on a device; its unit tests); another Gradle project gets gradle build."""
    from wjtest.run import peek, recipes
    assert {"build.gradle.kts", "settings.gradle.kts"} <= set(peek.READ)
    (tmp_path / "app").mkdir()
    (tmp_path / "gradlew").touch()
    (tmp_path / "settings.gradle.kts").write_text('include(":app")\n')
    (tmp_path / "build.gradle.kts").write_text("plugins {\n    alias(libs.plugins.android.application) apply false\n}\n")
    cs = {c["id"]: c for c in recipes.candidates(tmp_path) if c["kind"] == "file"}
    assert cs["gradle:assembleDebug"]["systems"] == ["linux"]
    apk = cs["gradle:assembleDebug"]["recipe"]
    assert apk["command"] == "chmod +x gradlew && ./gradlew --no-daemon assembleDebug"
    assert apk["toolsets"] == ["android-sdk", "git"] and apk["install"] == {"android": "*.apk"} and apk["try"]
    assert apk["artifacts"] == ["*/build/outputs/apk/**/debug/*.apk"]
    from wjtest.run import reports
    assert reports.select(["app/build/outputs/apk/debug/app-debug.apk", "app/build/outputs/apk/demo/debug/app-demo-debug.apk",
                           "app/build/outputs/apk/demo/release/app-demo-release.apk"], apk["artifacts"]) == [
        "app/build/outputs/apk/debug/app-debug.apk", "app/build/outputs/apk/demo/debug/app-demo-debug.apk"]
    wf = tmp_path / ".github" / "workflows"
    wf.mkdir(parents=True)
    wf.joinpath("ci.yml").write_text("jobs:\n  build:\n    runs-on: ubuntu-latest\n    steps:\n"
                                     "      - uses: actions/setup-java@v4\n        with: {java-version: '17'}\n"
                                     "      - run: ./gradlew assembleDebug\n")
    ci, = [c for c in recipes.candidates(tmp_path) if c["kind"] == "ci"]
    assert ci["recipe"]["toolsets"] == ["java=17.*", "android-sdk"]         # the runner's SDK, here a toolset
    assert cs["gradle:testDebugUnitTest"]["recipe"]["reports"] == ["**/build/test-results/**/TEST-*.xml"]
    assert recipes.detect(tmp_path)["why"] == "an Android Gradle project"
    (tmp_path / "build.gradle.kts").write_text('plugins { kotlin("jvm") version "2.1.0" }\n')
    (tmp_path / "gradlew").unlink()
    cs = {c["id"]: c for c in recipes.candidates(tmp_path) if c["kind"] == "file"}
    assert list(cs) == ["gradle:build"] and cs["gradle:build"]["recipe"]["command"] == "gradle --no-daemon build"
    assert cs["gradle:build"]["recipe"]["toolsets"] == ["java", "git"]


def test_a_foldable_is_pictured_by_the_display_thats_on():
    text = ('  DisplayDeviceInfo{"Built-in Screen": uniqueId="local:4619827259835644672", 2076 x 2152, type INTERNAL, state OFF, x}\n'
            '  DisplayDeviceInfo{"Built-in Screen": uniqueId="local:4619827551948147201", 1080 x 2424, type INTERNAL, state ON, x}\n')
    assert android.shown_display(text) == "4619827551948147201"
    assert android.shown_display("") == ""
