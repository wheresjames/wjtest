"""Recipe tools: a run's defaults, no input, wjtest-bundle, [package], recipe warnings."""

import shutil
import subprocess
from types import SimpleNamespace as NS

import pytest

from wjtest.run import core, recipes, record, spec as specmod, targets


def _ctx(os_="linux", kind="container", cpus=8, tools=None, env=None, target_extra=None):
    c = core.Ctx.__new__(core.Ctx)
    t = NS(os=os_, kind=kind, name="t", cpus=lambda: cpus, **(target_extra or {}))
    c.target, c.tools, c.env, c.rid = t, tools, env or {}, "r-1"
    c.o = NS(ci=True)
    return c


def test_every_run_has_cmakes_defaults_under_the_recipes_env():
    v = _ctx().base_vars()
    assert v["CMAKE_POLICY_VERSION_MINIMUM"] == "3.5" and v["CMAKE_BUILD_PARALLEL_LEVEL"] == "8"
    assert "CMAKE_BUILD_TYPE" not in v and "RUSTUP_TOOLCHAIN" not in v
    # The recipe's (or --env's) wins; empty turns it off.
    v = _ctx(env={"CMAKE_BUILD_PARALLEL_LEVEL": "2", "CMAKE_POLICY_VERSION_MINIMUM": ""}).base_vars()
    assert v["CMAKE_BUILD_PARALLEL_LEVEL"] == "2" and v["CMAKE_POLICY_VERSION_MINIMUM"] == ""
    assert "CMAKE_BUILD_PARALLEL_LEVEL" not in _ctx(cpus=None).base_vars()       # a physical machine


def test_wjtests_rust_over_a_repositorys_toolchain_file_on_windows_and_macos():
    from wjtest import toolsets
    v = toolsets.entry("rust", "windows")["version"]
    assert _ctx("windows", "vm", tools={"toolsets": ["msvc2022", "rust"]}).defaults()["RUSTUP_TOOLCHAIN"] == v
    # From the environment the target names, too (each level of a combined one).
    named = NS(levels=[{"request": {"toolsets": ["msvc2022"]}}, {"request": {"toolsets": ["rust=1.90.0"]}}], request=None)
    assert _ctx("macos", "vm", target_extra={"named": named}).defaults()["RUSTUP_TOOLCHAIN"] == "1.90.0"
    assert core.rust_toolchain(["rust=1.9*"], "windows") is None
    assert "RUSTUP_TOOLCHAIN" not in _ctx("linux", "vm", tools={"toolsets": ["rust"]}).defaults()   # the distribution's
    assert "RUSTUP_TOOLCHAIN" not in _ctx("windows", "host", tools={"toolsets": ["rust"]}).defaults()  # this computer's own


def test_a_command_has_no_input_but_keeps_its_arguments():
    r = subprocess.run(["sh", "-c", targets.NO_INPUT, "sh", 'echo "it\'s $0"; read x && echo "got $x" || echo no-input'],
                       input=b"typed\n", capture_output=True)
    assert r.stdout.decode().splitlines() == ["it's sh", "no-input"]


def test_windows_powershell_runs_non_interactive():
    remote = targets.windows_remote({"env": "e", "run": "r", "status": "s"})
    assert "powershell -NonInteractive -EncodedCommand " in remote


def test_a_container_command_goes_through_no_input(monkeypatch):
    c = targets.Container.__new__(targets.Container)
    c.e, c.cname, c.work, c.uid, c.gid = "docker", "box", "/src", 1000, 1000
    c.variables = lambda ctx: {"A": "1"}
    ctx = NS(root=False, step_root=False, secret_values={}, shell_path=lambda: "bash")
    monkeypatch.setattr(targets, "Proc", lambda argv, **k: argv)
    argv = c.proc(ctx, "make")
    assert argv[-5:] == ["sh", "-c", targets.NO_INPUT, "bash", "make"]


@pytest.mark.parametrize("cmd, warned", [
    ("cmake --build build --parallel", True),
    ("cmake --build build --parallel\nctest", True),
    ("make -j && make check", True),
    ("cmake --build build -j 8", False),
    ('cmake --build build --parallel "$(nproc)"', False),
    ("make -j$(nproc)", False),
    ("cmake --build build", False),
])
def test_unlimited_jobs_are_warned_about(cmd, warned):
    assert bool(recipes.lint({"command": cmd})) == warned


def test_windows_quoting_mistakes_are_warned_about():
    win = lambda cmd: recipes.lint({"on_os": {"windows": {"command": cmd}}})       # noqa: E731
    assert "splits -DCMAKE_POLICY_VERSION_MINIMUM=3.5" in win("cmake -B b -DCMAKE_POLICY_VERSION_MINIMUM=3.5")[0]
    assert win("cmake -B b '-DX=3.5'") == []
    assert win("# MSYS2's own\nmsys2 'cmake -B b -DX=3.5'") == []                  # bash's, inside '…'
    assert "msys2" in win("msys2 'echo \"hi\"'")[0]
    assert win("cmake --build b --parallel") == []                                # MSBuild's /m: a job per CPU
    # A PowerShell step on Windows; not a bash step there.
    assert recipes.lint({"steps": [{"run": "cmake -DX=1.2", "os": "windows"}]})
    assert not recipes.lint({"steps": [{"run": "cmake -DX=1.2", "os": "windows", "shell": "msys2"}]})


def test_package_is_a_recipe_key_per_system():
    o = core.from_recipe({"command": "make", "package": {"check": "fail"},
                          "on_os": {"windows": {"package": {"ignore": ["SDL3.dll"]}}}})
    assert o.package == {"check": "fail"} and o.extras()["package"] == {"check": "fail"}
    eff = specmod.for_os(o.doc(), "windows")
    assert eff["package"] == {"check": "fail", "ignore": ["SDL3.dll"]}
    assert specmod.for_os(o.doc(), "linux")["package"] == {"check": "fail"}
    assert "package" in recipes.KEYS


def _run(tmp_path, eff, art=True):
    c = _ctx("linux", "vm")
    c.eff, c.out = eff, tmp_path
    c.o.trying = None
    notes = []
    c.sink = NS(note=notes.append, log_only=notes.append)
    if art:
        (tmp_path / "artifacts").mkdir(parents=True)
        (tmp_path / "artifacts" / "Game.dmg").write_bytes(b"x")
    tr = core.TargetRun.__new__(core.TargetRun)
    tr.ctx = c
    return tr, notes


def test_a_runs_package_check_is_said_and_can_fail_it(tmp_path, monkeypatch):
    from wjtest.checks import pkgcheck
    gap = {"programs": 1, "libraries": 0, "missing": [{"file": "a", "needs": "libx.so", "why": "w"}],
           "unchecked": [], "basis": "b"}
    monkeypatch.setattr(pkgcheck, "check", lambda *a, **k: dict(gap))
    tr, notes = _run(tmp_path, {})
    r = tr._package_check([{"path": "a"}])
    assert r["mode"] == "warn" and not r.get("failed") and any("needs libx.so" in n for n in notes)
    tr, notes = _run(tmp_path / "2", {"package": {"check": "fail"}})
    assert tr._package_check([{"path": "a"}])["failed"] is True
    tr, _ = _run(tmp_path / "3", {"package": {"check": False}})
    assert tr._package_check([{"path": "a"}]) is None
    assert tr._package_check([]) is None


def test_a_package_check_that_breaks_doesnt_fail_the_run(tmp_path, monkeypatch):
    from wjtest.checks import pkgcheck
    monkeypatch.setattr(pkgcheck, "check", lambda *a, **k: 1 / 0)
    tr, notes = _run(tmp_path, {})
    assert tr._package_check([{"path": "a"}]) is None
    assert any("not checked (ZeroDivisionError" in n for n in notes) and any("Traceback" in n for n in notes)


def test_a_traceback_goes_to_the_log_only_masked(tmp_path):
    term = record.Terminal(False, quiet=True)
    s = record.Sink("t", term, tmp_path / "log.txt", NS(output=lambda d: None), record.Masker(["s3cret"]))
    s.log_only("Traceback: token s3cret\n")
    s.close()
    assert (tmp_path / "log.txt").read_text() == "Traceback: token ***\n"


def test_wjtest_bundle_is_on_the_path_of_a_command_that_names_it(tmp_path):
    tr, _ = _run(tmp_path, {}, art=False)
    pre = tr._bundle()
    assert "WJTEST_BUNDLE_DESKTOP=" in pre                 # a VM: the desktop list stands in
    r = subprocess.run(["sh", "-c", pre + 'command -v wjtest-bundle >/dev/null && wjtest-bundle; echo "rc=$?"'],
                       capture_output=True, text=True)
    assert "name the programs" in r.stderr and r.stdout.strip() == "rc=2"
    tr.ctx.target.os = "windows"
    assert tr._bundle().startswith("# wjtest-bundle") and "function wjtest-bundle" in tr._bundle()


@pytest.mark.skipif(not (shutil.which("gcc") and shutil.which("patchelf")), reason="no gcc or patchelf")
def test_wjtest_bundle_puts_a_programs_libraries_beside_it(tmp_path):
    from wjtest.checks import pkgcheck
    b = tmp_path / "build"
    b.mkdir()
    (b / "foo.c").write_text("int foo(void){return 1;}\n")
    (b / "main.c").write_text("int foo(void);\nint main(void){return foo() - 1;}\n")
    subprocess.run(["gcc", "-shared", "-fPIC", "-o", "libfoo.so", "-Wl,-soname,libfoo.so", "foo.c"], cwd=b, check=True)
    app = tmp_path / "art" / "app"
    app.mkdir(parents=True)
    subprocess.run(["gcc", "-o", str(app / "prog"), "main.c", "-L.", "-lfoo", f"-Wl,-rpath,{b}"], cwd=b, check=True)
    assert pkgcheck.check(tmp_path / "art")["missing"]                   # libfoo.so: in the build only
    tr, _ = _run(tmp_path / "run", {}, art=False)
    r = subprocess.run(["sh", "-c", tr._bundle() + "wjtest-bundle art/app/prog"], cwd=tmp_path, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    assert (app / "lib" / "libfoo.so").is_file() and not (app / "lib" / "libc.so.6").exists()
    shutil.rmtree(b)
    assert pkgcheck.check(tmp_path / "art")["missing"] == []
    assert subprocess.run([str(app / "prog")]).returncode == 0
