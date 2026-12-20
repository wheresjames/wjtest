"""An Android app in a project's wjtest.toml ([deploy.android], [check.android], device targets):
which targets are devices, which APK is the build's, what runs on a device and in what order,
and what comes back."""

import os
import stat
import sys
import time
import types

import pytest

from wjtest import config, project, ui
from wjtest.catalog import targets
from wjtest.mobile import projectapp
from wjtest.run import recipes

TOML = """
[project]
name = "notes"

[targets]
vms = ["debian-13-xfce", "android-35@host"]
android = ["android-34:tablet@host", "lab1/android-35@host", "android-35@vm:debian-13-xfce"]

[deploy.android]
command = "echo built > built.txt"
environment = "none"

[check.android]
app = "com.example.notes"
wait = "5s"
command = "./instrumented.sh"
reports = ["app/build/test-results/*.xml"]
"""


def _proj(tmp_path, toml=TOML):
    (tmp_path / "wjtest.toml").write_text(toml)
    return project.find(tmp_path)


def _node(name="lab1"):
    d = config.Layout().root / "nodes" / name
    d.mkdir(parents=True, exist_ok=True)
    (d / "node.json").write_text(f'{{"name": "{name}", "address": "192.0.2.10:8765", "fingerprint": "ab"}}')


def _apk(root, rel, age=0.0):
    f = root / rel
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_bytes(b"PK")
    t = time.time() - age
    os.utime(f, (t, t))
    return f


# ---- targets ---------------------------------------------------------------------------------------

def test_device_targets_are_found_under_any_key_and_are_not_machines(tmp_path, monkeypatch):
    monkeypatch.setattr(targets.nodes, "all_nodes", lambda layout: [])
    p = _proj(tmp_path)
    assert projectapp.project_devices(p) == ["android-35@host", "android-34:tablet@host", "lab1/android-35@host",
                                             "android-35@vm:debian-13-xfce"]
    assert targets.project_targets(p) == ["debian-13-xfce"]
    assert project.unknown_keys(p.data) == []


def test_misspelt_android_keys_are_named():
    got = project.unknown_keys({"deploy": {"android": {"comand": "x", "apk": "a"}},
                                "check": {"android": {"package": "x", "wait": 3}}})
    assert got == ["[deploy.android] comand (command?)", "[check.android] package"]


def test_a_project_run_as_a_recipe_leaves_devices_to_wjtest_test(tmp_path):
    _proj(tmp_path)
    r = recipes.load_all(tmp_path)["project"]
    assert r["on"] == ["debian-13-xfce"]
    assert "[deploy.android] and [check.android]" in r["_notes"][0]


def test_device_places(tmp_path):
    _node()
    lo = config.Layout()
    assert projectapp.place("android-34:tablet@host", lo) == projectapp.Place("android-34:tablet@host", "", "android-34:tablet", "host")
    assert projectapp.place("lab1/android-35@host", lo) == projectapp.Place("lab1/android-35@host", "lab1", "android-35", "host")
    vm = projectapp.place("android-35@vm:debian-13-xfce", lo)
    assert vm.vm and not vm.new and vm.on == "vm:debian-13-xfce"
    with pytest.raises(ui.Fatal, match="devices in a node's VMs"):
        projectapp.place("lab1/android-35@vm:debian-13-xfce", lo)
    assert projectapp.ref_place("lab1/host/emulator-5600", lo) == projectapp.Place("lab1/host/emulator-5600", "lab1", "",
                                                                                   "host/emulator-5600")
    with pytest.raises(ui.Fatal, match="which device"):
        projectapp.ref_place("lab1/host", lo)
    assert projectapp.ref_place("debian-13-xfce/l-ab12", lo) is None
    assert projectapp.ref_place("lab1/debian-13-xfce/l-ab12", lo) is None


# ---- the build and its APK ---------------------------------------------------------------------------

def test_the_newest_apk_the_pattern_matches_is_the_builds(tmp_path):
    p = _proj(tmp_path)
    _apk(tmp_path, "app/build/outputs/apk/debug/old.apk", age=60)
    new = _apk(tmp_path, "app/build/outputs/apk/debug/app-debug.apk")
    _apk(tmp_path, ".wjtest/runs/x/app/build/outputs/apk/debug/later.apk", age=-60)    # a run's copy
    assert projectapp.apk(p) == new


def test_no_apk_says_where_it_looked_and_what_builds_it(tmp_path):
    p = _proj(tmp_path)
    with pytest.raises(ui.Fatal, match=r"no APK at \*\*/build/outputs/apk/debug/\*\.apk.*wjtest deploy <device> builds it"):
        projectapp.apk(p)


def test_the_build_runs_in_the_projects_folder_and_a_failure_stops_it(tmp_path):
    p = _proj(tmp_path)
    new = _apk(tmp_path, "app/build/outputs/apk/debug/app-debug.apk")
    assert projectapp.build(p, config.Layout()) == new
    assert (tmp_path / "built.txt").read_text() == "built\n"
    p = _proj(tmp_path, TOML.replace('echo built > built.txt', 'exit 4'))
    with pytest.raises(ui.Fatal, match=r"command failed \(exit status 4\)"):
        projectapp.build(p, config.Layout())


# ---- what runs on a device ---------------------------------------------------------------------------

def test_a_device_started_for_the_check_is_stopped_after_and_the_command_gets_its_serial(tmp_path):
    p = _proj(tmp_path)
    s = projectapp._script(projectapp.Place("android-34:tablet@host", "", "android-34:tablet", "host"), "/x/app.apk", p,
                           check=True)
    assert "W android lease android-34:tablet@host" in s
    assert "--check --wait 5 --app com.example.notes" in s
    assert "W hostenv run android-emulator+android-emulator=34 -- sh -c \"export ANDROID_SERIAL=${serial:-${ref#host/}}; " in s
    assert s.rstrip().endswith('down\nexit "$rc"')
    kept = projectapp._script(projectapp.Place("android-35@host", "", "android-35", "host"), "a.apk", p, check=True,
                              keep="failed")
    assert 'if [ "$rc" = 0 ]; then down; else echo "left running: $ref" >&2; fi' in kept


def test_a_running_device_is_used_as_it_is_and_a_vms_device_runs_no_command(tmp_path):
    p = _proj(tmp_path)
    s = projectapp._script(projectapp.Place("host/emulator-5602", "", "", "host/emulator-5602"), "a.apk", p, check=False)
    assert "lease" not in s and "down" not in s and "--check" not in s
    assert "ref=host/emulator-5602" in s
    vm = projectapp._script(projectapp.Place("android-35@vm:m", "", "android-35", "vm:m"), "a.apk", p, check=True)
    assert "--on vm:m --device android-35 --check" in vm and "hostenv run" not in vm


def _fake_wjtest(tmp_path, android_open_rc=0):
    """A stand-in for `python -m wjtest`: its calls logged, lease printing a ref, open writing
    a results.json as android open --check does."""
    log = tmp_path / "calls.txt"
    f = tmp_path / "fake-python"
    f.write_text(f"""#!/bin/sh
shift 2                                   # -m wjtest
echo "$* | ANDROID_SERIAL=$ANDROID_SERIAL" >> {log}
case "$1 $2" in
  "android lease") echo host/emulator-5604 ;;
  "android open") mkdir -p "$WJTEST_OUT"; printf '{{\n "info": {{\n  "package": "com.example.notes"\n }}, "results": []}}\n' > "$WJTEST_OUT/results.json"; exit {android_open_rc} ;;
  "hostenv run") shift 4; exec "$@" ;;
esac
""")
    f.chmod(f.stat().st_mode | stat.S_IEXEC)
    return f, log


def test_a_check_here_tries_the_apk_runs_the_command_and_reads_its_reports(tmp_path, monkeypatch):
    p = _proj(tmp_path)
    fake, log = _fake_wjtest(tmp_path)
    monkeypatch.setattr(projectapp, "sys", types.SimpleNamespace(executable=str(fake)))
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    (bin_ / "adb").write_text(f"#!/bin/sh\necho \"adb $* | ANDROID_SERIAL=$ANDROID_SERIAL\" >> {log}\n")
    (bin_ / "adb").chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_}:{os.environ['PATH']}")
    (tmp_path / "instrumented.sh").write_text(
        "#!/bin/sh\nmkdir -p app/build/test-results\necho \"serial $ANDROID_SERIAL\" > serial.txt\n"
        "cat > app/build/test-results/TEST-a.xml <<'X'\n"
        '<testsuite name="a" tests="2" failures="1"><testcase name="t1"/>'
        '<testcase name="t2"><failure message="boom"/></testcase></testsuite>\nX\n')
    (tmp_path / "instrumented.sh").chmod(0o755)
    out = tmp_path / "out"
    rc = projectapp.on_device(projectapp.Place("android-35@host", "", "android-35", "host"), tmp_path / "a.apk", p,
                              config.Layout(), out, check=True)
    calls = log.read_text().splitlines()
    # The app the checks installed is removed before the command installs its own build.
    assert [c.split(" | ")[0].split()[:2] for c in calls] == [["android", "lease"], ["android", "open"],
                                                              ["hostenv", "run"], ["adb", "uninstall"], ["android", "down"]]
    assert calls[3] == "adb uninstall com.example.notes | ANDROID_SERIAL=emulator-5604"
    assert "--on host/emulator-5604" in calls[1]
    assert (tmp_path / "serial.txt").read_text() == "serial emulator-5604\n"
    assert rc == 1                                    # a test failed
    assert (out / "results.json").is_file() and (out / "reports" / "summary.json").is_file()


def test_a_failed_try_skips_the_command_and_still_stops_the_device(tmp_path, monkeypatch):
    p = _proj(tmp_path)
    fake, log = _fake_wjtest(tmp_path, android_open_rc=1)
    monkeypatch.setattr(projectapp, "sys", types.SimpleNamespace(executable=str(fake)))
    rc = projectapp.on_device(projectapp.Place("android-35@host", "", "android-35", "host"), tmp_path / "a.apk", p,
                              config.Layout(), tmp_path / "out", check=True)
    assert rc == 1
    assert [c.split()[:2] for c in log.read_text().splitlines()] == [["android", "lease"], ["android", "open"],
                                                                     ["android", "down"]]


def test_a_devices_summary_says_whether_its_command_or_its_tests_failed(tmp_path):
    import json
    (tmp_path / "results.json").write_text(json.dumps({"results": [{"id": "I1", "result": "PASS"}] * 5}))
    data = {"checks": {"not_passed": []}, "tests": None}
    assert projectapp._checks_line(tmp_path, data, "failed") == "5 pass; command failed"
    assert projectapp._checks_line(tmp_path, data, "passed") == "5 pass"
    data["tests"] = {"passed": 7, "failed": 1, "skipped": 0, "formats": ["junit"]}
    assert projectapp._checks_line(tmp_path, data, "failed").startswith("5 pass; tests: 7 passed, 1 failed")


def test_a_test_with_only_devices_builds_once_here_and_once_on_each_node(tmp_path, monkeypatch):
    p = _proj(tmp_path)
    _apk(tmp_path, "app/build/outputs/apk/debug/app-debug.apk")
    built, checked, nodes_ = [], [], []
    monkeypatch.setattr(projectapp, "build", lambda proj, layout: built.append(1) or projectapp.apk(proj))

    class FakeBuild:
        def __init__(self, node, proj, layout, label):
            self.node = node
            nodes_.append(("sent", node))

        def build(self):
            nodes_.append(("built", self.node))

        def remove(self):
            nodes_.append(("removed", self.node))
    monkeypatch.setattr(projectapp, "NodeBuild", FakeBuild)

    def check(pl, proj, layout, run=None, out=None, keep="", apk_file=None, work=None):
        checked.append((pl.spec, keep, apk_file.name if apk_file else work.node))
        return 0 if pl.node == "" else 1
    monkeypatch.setattr(projectapp, "check", check)
    _node()
    rows = projectapp.test_devices(p, config.Layout(), ["android-35@host", "lab1/android-35@host", "lab1/android-34@host",
                                                        "lab1/android-35@vm:x"],
                                   "r1", tmp_path / "out", keep_failed=True)
    assert built == [1]                                                  # here: once, for this computer's device
    assert nodes_ == [("sent", "lab1"), ("built", "lab1"), ("removed", "lab1")]     # lab1: once, for both of its
    assert checked == [("android-35@host", "failed", "app-debug.apk"), ("lab1/android-35@host", "failed", "lab1"),
                       ("lab1/android-34@host", "failed", "lab1")]
    assert [(r["name"], r["kind"], r["result"]) for r in rows] == [
        ("lab1/android-35@vm:x", "device", "skipped"), ("android-35@host", "device", "passed"),
        ("lab1/android-35@host", "device", "failed"), ("lab1/android-34@host", "device", "failed")]


def test_build_here_sends_the_apk_instead(tmp_path, monkeypatch):
    p = _proj(tmp_path, TOML.replace('environment = "none"', 'environment = "none"\nbuild = "here"'))
    _node()
    lo = config.Layout()
    assert not projectapp.builds_there(projectapp.place("lab1/android-35@host", lo), p)
    assert projectapp.target_row("lab1/android-35@host", lo, p)["detail"] == "built here, tested there"
    p = _proj(tmp_path)
    assert projectapp.builds_there(projectapp.place("lab1/android-35@host", lo), p)
    assert not projectapp.builds_there(projectapp.place("android-35@host", lo), p)
    assert projectapp.target_row("lab1/android-35@host", lo, p)["detail"] == "built and tested there"
    assert projectapp.where_line(p, "lab1") == "on lab1, with its own tools there"
    p = _proj(tmp_path, TOML.replace('environment = "none"', 'build = "elsewhere"'))
    with pytest.raises(ui.Fatal, match="build = 'elsewhere'"):
        projectapp.build_where(p)
    p = _proj(tmp_path, TOML.replace('environment = "none"\n', ""))
    assert projectapp.where_line(p) == "on this computer, in wjtest's android environment"


def test_a_nodes_build_leaves_its_apk_for_the_devices(tmp_path, monkeypatch):
    """The node's side, run here as the node runs it: the build in src/, its APK kept."""
    p = _proj(tmp_path, TOML.replace('command = "echo built > built.txt"',
                                     'command = "mkdir -p app/build/outputs/apk/debug && echo x > app/build/outputs/apk/debug/notes.apk"'))
    src = tmp_path / "src"
    src.mkdir()
    import subprocess
    r = subprocess.run(["sh", "-c", projectapp._build_script(p)], cwd=src, env={**os.environ, "WJTEST_PYTHON": sys.executable},
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    assert (src / ".wjtest-apk" / "notes.apk").is_file()
    # A build that makes no APK fails with what it looked for.
    p = _proj(tmp_path)
    (tmp_path / "empty").mkdir()
    r = subprocess.run(["sh", "-c", projectapp._build_script(p)], cwd=tmp_path / "empty", env={**os.environ,
                       "WJTEST_PYTHON": sys.executable}, capture_output=True, text=True)
    assert r.returncode != 0 and "no APK at" in r.stderr
    # A device of that build: the APK from .wjtest-apk/, its report in its own folder.
    s = projectapp._script(projectapp.Place("lab1/android-35@host", "lab1", "android-35", "host"), "", p, check=True,
                           sub="lab1@android-35@host")
    assert 'APK=$(ls .wjtest-apk/*.apk | head -n 1)' in s and 'W android open "$APK"' in s
    assert 'WJTEST_OUT="$WJTEST_OUT/lab1@android-35@host"' in s


def test_node_moves_the_devices_to_that_computer(tmp_path):
    _node()
    lo = config.Layout()
    assert projectapp.on_node("android-34:tablet@host", "lab1", lo) == "lab1/android-34:tablet@host"
    assert projectapp.on_node("lab1/android-35@host", "lab1", lo) == "lab1/android-35@host"
    with pytest.raises(ui.Fatal, match="--node local disagrees"):
        projectapp.on_node("lab1/android-35@host", "local", lo)         # --node local disagrees too
    assert projectapp.on_node("android-35@host", "local", lo) == "android-35@host"
    with pytest.raises(ui.Fatal, match="names its computer"):
        projectapp.on_node("lab1/android-35@host", "lab2", lo)          # it names another computer
    with pytest.raises(ui.Fatal, match="in a VM"):
        projectapp.on_node("android-35@vm:debian-13-xfce", "lab1", lo)  # a VM's device stays here
    with pytest.raises(ui.Fatal, match="no node nosuch"):
        projectapp.on_node("android-35@host", "nosuch", lo)             # no such node


def test_wjtest_test_node_runs_the_devices_there(tmp_path, monkeypatch):
    from wjtest import reporting
    from wjtest.cli import dispatch
    _proj(tmp_path, TOML.replace('vms = ["debian-13-xfce", "android-35@host"]\n', "")
          .replace(', "lab1/android-35@host", "android-35@vm:debian-13-xfce"', ', "android-36@host"'))
    monkeypatch.chdir(tmp_path)
    _node()
    got = []
    monkeypatch.setattr(projectapp, "test_devices", lambda proj, layout, specs, *a, **k: got.append(specs) or [])
    monkeypatch.setattr(reporting, "finish", lambda *a: None)
    assert dispatch.main(["test", "--all", "--node", "lab1"]) == 0
    assert got == [["lab1/android-34:tablet@host", "lab1/android-36@host"]]


def test_a_shortened_option_is_refused_not_guessed(capsys):
    from wjtest.cli import testcmd
    with pytest.raises(SystemExit):
        testcmd.parse(["--on", "lab1"])                 # not --only
    assert "unrecognized arguments: --on" in capsys.readouterr().err
    assert testcmd.parse(["--only", "C1"]).only == "C1"
    from wjtest import util
    p = util.Parser(prog="x")
    sub = p.add_subparsers(dest="do").add_parser("run")
    sub.add_argument("--verbose", action="store_true")
    with pytest.raises(SystemExit):
        p.parse_args(["run", "--verb"])                 # a subcommand's parser refuses them too


if sys.platform == "win32":                     # the device script is POSIX sh
    pytestmark = pytest.mark.skip("POSIX shell")
