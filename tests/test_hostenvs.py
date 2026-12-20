"""Environments on a host (hostenvs.py): conda-forge's packages in a folder of wjtest's, keyed,
built once, checked with only their own programs on PATH. micromamba is a fake here: it makes a
program for each package it's asked for."""

import json
import os
import stat
import sys
import textwrap
import types

import pytest

from wjtest import condaforge, config, hostenvs, toolsets, ui, util

FAKE = textwrap.dedent('''\
    #!{python}
    import json, os, sys
    a = sys.argv[1:]
    log = os.environ["FAKE_MM_LOG"]
    open(log, "a").write(" ".join(a) + "\\n")
    p = a[a.index("-p") + 1] if "-p" in a else ""
    if a[0] == "create":
        pkgs = [x for x in a[a.index("--override-channels") + 1:]]
        if "broken" in pkgs:
            print("nothing provides broken"); sys.exit(1)
        os.makedirs(p + "/bin")
        for n in pkgs:
            f = p + "/bin/" + n.split("=")[0]
            open(f, "w").write("#!/bin/sh\\necho " + n + " 1.0\\n")
            os.chmod(f, 0o755)
        json.dump(pkgs, open(p + "/pkgs.json", "w"))
        os.makedirs(p + "/etc/conda/activate.d")
        open(p + "/etc/conda/activate.d/x.sh", "w").write('export ACTIVATED_IN="$CONDA_PREFIX"\\n')
    elif a[0] == "run":
        cmd = a[a.index("-p") + 2:]
        os.environ["CONDA_PREFIX"] = p
        os.execvpe(cmd[0], cmd, os.environ)
    elif a[0] == "list":                      # micromamba 2.x: {{"packages": [...]}}
        print(json.dumps({{"packages": [{{"name": n.split("=")[0], "version": "1.0"}} for n in json.load(open(p + "/pkgs.json"))]}}))
    elif a[0] == "clean":
        print("cleaned: 0 packages")
''')


@pytest.fixture
def mm(tmp_path, monkeypatch):
    f = tmp_path / "micromamba"
    f.write_text(FAKE.format(python=sys.executable))
    f.chmod(f.stat().st_mode | stat.S_IXUSR)
    log = tmp_path / "mm.log"
    log.write_text("")
    monkeypatch.setenv("FAKE_MM_LOG", str(log))
    monkeypatch.setattr(condaforge, "micromamba", lambda layout=None, arch="": f)
    monkeypatch.setattr(toolsets, "host_family", lambda: "conda-linux")
    monkeypatch.setattr(hostenvs, "_arch", lambda: "amd64")
    return log


def calls(log, verb):
    return [ln for ln in log.read_text().splitlines() if ln.startswith(verb)]


def test_a_named_environment_or_toolsets_are_asked_for(monkeypatch):
    from wjtest.containers import envs
    monkeypatch.setattr(envs, "_builtin", None)                  # wjtest's own environments
    assert hostenvs.request("c-cmake")["toolsets"] == ["c", "cmake", "ninja", "git"]
    assert hostenvs.request(tools=["ninja", "cmake=3.30.*"])["toolsets"] == ["cmake=3.30.*", "ninja"]
    with pytest.raises(ValueError, match="nothing asked|no environment or toolsets"):
        hostenvs.request()


def test_what_a_host_cant_have_is_refused(monkeypatch):
    from wjtest.containers import envs
    monkeypatch.setattr(envs, "user_envs", lambda: {"apt-libs": {"toolsets": ["cmake"], "packages": ["libfoo-dev"]},
                                                    "conda-libs": {"toolsets": ["cmake"], "packages": {"conda": ["zlib"]}}})
    with pytest.raises(ValueError, match="distribution's packages can't be installed on a host"):
        hostenvs.request("apt-libs")
    assert hostenvs.request("conda-libs")["packages"] == {"conda": ["zlib"]}
    with pytest.raises(ValueError, match="not in an environment on this computer"):
        hostenvs.plan(hostenvs.request(tools=["flatpak"]), "conda-linux", "amd64")


def test_the_same_request_is_one_folder_another_version_another(mm):
    a = hostenvs.get(hostenvs.request(tools=["cmake", "ninja"]))
    assert a.name == hostenvs.get(hostenvs.request(tools=["ninja", "cmake"])).name
    assert a.name.startswith("cmake-ninja-")
    b = hostenvs.get(hostenvs.request(tools=["cmake=3.30.*", "ninja"]))
    assert b.name != a.name and b.name.startswith("cmake-ninja-")


def test_built_once_checked_and_recorded_last(mm, tmp_path):
    layout = config.Layout(tmp_path / "home")
    req = hostenvs.request(tools=["cmake", "ninja"])
    he = hostenvs.build(req, layout)
    assert he.complete and (he.prefix / "bin" / "cmake").exists()
    rec = he.record()
    assert rec["toolsets"] == ["cmake", "ninja"] and rec["packages"] == ["cmake", "ninja"]
    assert {x["name"] for x in rec["installed"]} == {"cmake", "ninja"} and rec["family"] == "conda-linux"
    assert len(calls(mm, "create")) == 1 and not calls(mm, "run")       # checks run without micromamba
    (he.path / "basics" / "sh").unlink()                                           # as if BASICS had gained it since
    again = hostenvs.build(req, layout)
    assert again.path == he.path and len(calls(mm, "create")) == 1                # reused, not built again
    assert (he.path / "basics" / "sh").is_symlink()                               # ... with today's basics


def test_a_check_runs_with_only_the_environments_programs(mm, tmp_path, monkeypatch):
    layout = config.Layout(tmp_path / "home")
    he = hostenvs.build(hostenvs.request(tools=["cmake"]), layout)
    r = hostenvs.run(he, "command -v cmake; echo $PATH; echo $ACTIVATED_IN", layout, capture_output=True, text=True)
    found, path, activated = r.stdout.split()
    assert activated == str(he.prefix)                                         # its packages' activation
    assert found == str(he.prefix / "bin" / "cmake")
    assert path.split(os.pathsep) == [str(he.prefix / "bin"), str(he.path / "basics")]
    assert not any((he.path / "basics" / n).exists() for n in ("cmake", "cc", "make", "python3"))


def test_the_users_settings_that_point_elsewhere_are_dropped(tmp_path):
    he = hostenvs.HostEnv("x", tmp_path / "x")
    e = hostenvs.environ(he, {"HOME": "/home/u", "JAVA_HOME": "/usr/lib/jvm", "_JAVA_OPTIONS": "-Dx",
                              "PKG_CONFIG_PATH": "/opt/lib/pkgconfig", "CONDA_PREFIX": "/home/u/miniconda3",
                              "PATH": "/home/u/.local/bin:/usr/bin"}, config.Layout(tmp_path), paths=["lib/jvm/bin"])
    assert e["HOME"] == "/home/u" and not {"JAVA_HOME", "_JAVA_OPTIONS", "PKG_CONFIG_PATH"} & set(e)
    assert e["CONDA_PREFIX"] == str(he.prefix)                                 # its own, not the user's conda
    assert e["PATH"].split(os.pathsep) == [str(he.prefix / "bin"), str(he.prefix / "lib/jvm/bin"), str(he.path / "basics")]


def test_a_failed_install_or_check_leaves_nothing(mm, tmp_path, monkeypatch):
    layout = config.Layout(tmp_path / "home")
    req = hostenvs.request(tools=["cmake"])
    req_broken = {**req, "packages": {"conda": ["broken"]}}
    with pytest.raises(ui.Fatal, match="couldn't install"):
        hostenvs.build(req_broken, layout)
    assert not hostenvs.get(req_broken, layout).path.exists()
    t = toolsets.catalog()["cmake"]
    monkeypatch.setitem(t, "check", "false")
    with pytest.raises(ui.Fatal, match="cmake's check failed"):
        hostenvs.build(req, layout)
    assert not hostenvs.get(req, layout).path.exists()


def test_an_unfinished_build_is_removed_and_built_again(mm, tmp_path):
    layout = config.Layout(tmp_path / "home")
    req = hostenvs.request(tools=["ninja"])
    he = hostenvs.get(req, layout)
    (he.prefix / "bin").mkdir(parents=True)
    (he.prefix / "bin" / "left-over").write_text("")
    assert not he.complete and hostenvs.listing(layout)[0]["complete"] is False
    hostenvs.build(req, layout)
    assert he.complete and not (he.prefix / "bin" / "left-over").exists()


def test_licences_are_asked_for_first(mm, tmp_path, monkeypatch):
    asked = []
    monkeypatch.setattr(toolsets, "need_licences", lambda ids, family="": asked.append((list(ids), family)))
    hostenvs.build(hostenvs.request(tools=["ninja"]), config.Layout(tmp_path / "home"))
    assert asked == [(["ninja"], "conda-linux")]


def test_a_built_environment_is_used_without_asking_for_licences_again(mm, tmp_path, monkeypatch):
    """As a layer: only a build needs them (one withdrawn since keeps working)."""
    layout = config.Layout(tmp_path / "home")
    hostenvs.build(hostenvs.request(tools=["ninja"]), layout)
    monkeypatch.setattr(toolsets, "need_licences", lambda ids, family="": pytest.fail("asked again"))
    hostenvs.build(hostenvs.request(tools=["ninja"]), layout)


def test_a_toolsets_variables_name_the_environment_wjtests_folder_and_adb_port(tmp_path):
    he = hostenvs.HostEnv("x", tmp_path / "x")
    layout = config.Layout(tmp_path / "home")
    assert hostenvs.fill("{prefix}/opt/a", he, layout) == f"{he.prefix}/opt/a"
    assert hostenvs.fill("{data}/android/user", he, layout) == f"{layout.root}/android/user"
    port = hostenvs.adb_port()
    assert hostenvs.fill("{adb_port}", he, layout) == str(port) and port != 5037 and 20000 <= port < 30000


def test_unused_and_unfinished_environments_are_cleaned_up(mm, tmp_path, monkeypatch):
    """[host] unused_tools_days, as unused tool layers; not one in use, not with 0 (never)."""
    import time as t
    layout = config.Layout(tmp_path / "home")
    he = hostenvs.build(hostenvs.request(tools=["ninja"]), layout)
    (hostenvs.root(layout) / "half-built-0123").mkdir()
    assert [why for _, why in hostenvs.gc(layout, dry_run=True)] == ["an unfinished build"]
    later = t.time() + 31 * 86400
    assert sorted(why for _, why in hostenvs.gc(layout, dry_run=True, now=later)) == ["an unfinished build", "not used for 30 days"]
    monkeypatch.setattr(hostenvs, "in_use", lambda layout=None: {he.name})
    assert [why for _, why in hostenvs.gc(layout, dry_run=True, now=later)] == ["an unfinished build"]
    monkeypatch.setattr(hostenvs, "in_use", lambda layout=None: set())
    config.set_setting("host", "unused_tools_days", 0)
    assert [why for _, why in hostenvs.gc(layout, dry_run=True, now=later)] == ["an unfinished build"]
    config.set_setting("host", "unused_tools_days", 30)
    gone = hostenvs.gc(layout, now=later)
    assert len(gone) == 2 and hostenvs.listing(layout) == []


def test_a_kept_environment_stays_through_cleanup(mm, tmp_path):
    import time as t
    layout = config.Layout(tmp_path / "home")
    he = hostenvs.build(hostenvs.request(tools=["ninja"]), layout)
    hostenvs.keep(he.name, True, layout)
    assert [r["kept"] for r in hostenvs.listing(layout)] == [True]
    assert hostenvs.gc(layout, now=t.time() + 400 * 86400) == []
    hostenvs.keep(he.name, False, layout)
    assert [why for _, why in hostenvs.gc(layout, dry_run=True, now=t.time() + 400 * 86400)] == ["not used for 30 days"]
    with pytest.raises(ValueError, match="no environment"):
        hostenvs.keep("../x", True, layout)


def test_the_checks_dont_write_to_the_home_folder(mm, tmp_path, monkeypatch):
    seen = []
    real = hostenvs.run
    monkeypatch.setattr(hostenvs, "run", lambda he, c, *a, **k: seen.append(k.get("extra") or {}) or real(he, c, *a, **k))
    he = hostenvs.build(hostenvs.request(tools=["ninja"]), config.Layout(tmp_path / "home"))
    assert seen and all(x["HOME"] == str(he.path / "checks") and x["XDG_CACHE_HOME"].startswith(x["HOME"]) for x in seen)
    assert not (he.path / "checks").exists()                     # removed after


def test_its_record_says_whose_acceptance_it_used(mm, tmp_path, monkeypatch):
    from wjtest import licenses
    monkeypatch.setattr(toolsets, "needs_licences", lambda ids, family="": ["android-sdk"])
    monkeypatch.setattr(toolsets, "need_licences", lambda ids, family="": None)
    monkeypatch.setattr(licenses, "GRANTED", {"android-sdk": {"version": "1", "accepted": "2026-12-17", "from": "alice"}})
    he = hostenvs.build(hostenvs.request(tools=["ninja"]), config.Layout(tmp_path / "home"))
    assert he.record()["licenses"] == {"android-sdk": "on alice, 2026-12-17"}


def test_listed_and_removed(mm, tmp_path):
    layout = config.Layout(tmp_path / "home")
    he = hostenvs.build(hostenvs.request(tools=["ninja"]), layout)
    rows = hostenvs.listing(layout)
    assert [r["name"] for r in rows] == [he.name] and rows[0]["bytes"] > 0 and rows[0]["toolsets"] == ["ninja"]
    lock = util.lock_file(hostenvs.root(layout) / f"{he.name}.lock")
    with pytest.raises(BlockingIOError):
        hostenvs.remove(he.name, layout)                 # being built (held): not removed
    lock.close()
    hostenvs.remove(he.name, layout)
    assert hostenvs.listing(layout) == []
    with pytest.raises(ValueError, match="no environment"):
        hostenvs.remove("../elsewhere", layout)


def test_the_package_cache_is_cleaned(mm, tmp_path):
    assert hostenvs.clean_cache(config.Layout(tmp_path)) == "cleaned: 0 packages"
    assert calls(mm, "clean") == ["clean -y --tarballs --packages"]


def test_the_cli_lists_builds_and_removes(mm, tmp_path, monkeypatch, capsys):
    from wjtest.cli import hostenvcmds
    monkeypatch.setenv("WJTEST_HOME", str(tmp_path / "home"))
    assert hostenvcmds.command(["build", "--toolsets", "ninja"]) == 0
    name = json.loads((next((tmp_path / "home" / "host-envs").glob("*/env.json"))).read_text())["name"]
    assert hostenvcmds.command(["list"]) == 0 and name in capsys.readouterr().out
    assert hostenvcmds.command(["run", "--toolsets", "ninja", "--", "ninja", "--version"]) == 0
    assert hostenvcmds.command(["rm", "--all"]) == 0 and hostenvs.listing() == []


def test_macos_points_the_compilers_at_apples_sdk(tmp_path, monkeypatch):
    he = hostenvs.HostEnv("x", tmp_path / "x")
    e = hostenvs.environ(he, {"PATH": "/usr/bin"}, config.Layout(tmp_path), paths=[], sdkroot="/Library/SDKs/MacOSX.sdk")
    assert e["SDKROOT"] == "/Library/SDKs/MacOSX.sdk"
    assert "SDKROOT" not in hostenvs.environ(he, {"PATH": "/usr/bin"}, config.Layout(tmp_path), paths=[], sdkroot="")
    # Read back from its record when not given.
    he.path.mkdir()
    he.record_file.write_text(json.dumps({"path": ["lib/jvm/bin"], "sdkroot": "/sdk"}))
    e = hostenvs.environ(he, {"PATH": "/usr/bin"}, config.Layout(tmp_path))
    assert e["SDKROOT"] == "/sdk" and str(he.prefix / "lib/jvm/bin") in e["PATH"]


def test_both_shapes_of_micromambas_list():
    assert hostenvs._installed('[{"name": "a", "version": "1"}]') == [{"name": "a", "version": "1"}]
    assert hostenvs._installed('{"packages": [{"name": "a", "version": "1", "build": "x"}]}') == [{"name": "a", "version": "1"}]
    assert hostenvs._installed("not json") == []


def _project(tmp_path, monkeypatch):
    import subprocess
    p = tmp_path / "p"
    p.mkdir()
    subprocess.run(["git", "init", "-q", str(p)], check=True)
    monkeypatch.chdir(p)
    from wjtest.containers import envs
    from wjtest.run import core
    monkeypatch.setattr(envs, "user_envs", lambda: {"mk": {"toolsets": ["cmake", "ninja"], "packages": []}})
    monkeypatch.setattr(core, "LOCAL", True)
    monkeypatch.setenv("JAVA_HOME", "/usr/lib/jvm/the-computers")
    return core


def test_a_run_on_env_at_host_runs_in_its_environment(mm, tmp_path, monkeypatch, capsys):
    core = _project(tmp_path, monkeypatch)
    layout = config.Layout(tmp_path / "home")
    rc = core.run_set(core.parse(["--on", "mk@host", "--", "command -v cmake; echo java=$JAVA_HOME; echo $PATH"]), layout)
    out = capsys.readouterr().out
    he = hostenvs.listing(layout)[0]
    assert rc == 0 and he["toolsets"] == ["cmake", "ninja"]
    prefix = hostenvs.root(layout) / he["name"] / "env"
    lines = [ln.split("| ")[-1].strip() for ln in out.splitlines()]
    assert f"{prefix}/bin/cmake" in lines
    assert "java=" in lines and "the-computers" not in out  # the user's JAVA_HOME left out
    assert f"{prefix}/bin:" in out
    core.run_set(core.parse(["--on", "mk@host", "--", "true"]), layout)
    assert len(calls(mm, "create")) == 1                    # built once, reused
    said = capsys.readouterr()
    assert "no report" not in said.out + said.err


def test_a_recipes_toolsets_on_host_get_an_environment(mm, tmp_path, monkeypatch, capsys):
    core = _project(tmp_path, monkeypatch)
    layout = config.Layout(tmp_path / "home")
    assert core.run_set(core.parse(["--on", "host", "--toolsets", "ninja", "--", "command -v ninja"]), layout) == 0
    assert [r["toolsets"] for r in hostenvs.listing(layout)] == [["ninja"]]
    assert "/env/bin/ninja" in capsys.readouterr().out
    # Without toolsets, host is the computer as it is: no environment.
    assert core.run_set(core.parse(["--on", "host", "--", "echo $JAVA_HOME"]), layout) == 0
    assert "the-computers" in capsys.readouterr().out and len(calls(mm, "create")) == 1


def test_what_a_host_cant_have_fails_the_run(mm, tmp_path, monkeypatch, capsys):
    core = _project(tmp_path, monkeypatch)
    layout = config.Layout(tmp_path / "home")
    rc = core.run_set(core.parse(["--on", "host", "--toolsets", "flatpak", "--", "true"]), layout)
    said = capsys.readouterr()
    assert rc != 0 and "not in an environment on this computer" in said.out + said.err
    assert not calls(mm, "create")


def test_a_terminal_on_env_at_host(mm, tmp_path, monkeypatch):
    _project(tmp_path, monkeypatch)
    monkeypatch.setenv("WJTEST_HOME", str(tmp_path / "home"))
    from wjtest.cli import termcmd
    ran = []
    monkeypatch.setattr(termcmd.os, "execve", lambda path, argv, env: ran.append((argv, env)))
    termcmd.run(["--on", "mk@host"])
    argv, env = ran[0]
    he = hostenvs.listing()[0]
    assert argv[-4:] == ["bash", "--norc", "--noprofile", "-i"] or argv[-2:] == ["sh", "-i"]
    assert env["PATH"].startswith(str(hostenvs.root() / he["name"] / "env" / "bin"))
    assert "JAVA_HOME" not in env and env["WJTEST_PS1"].startswith("(mk@host)")
    assert env["HISTFILE"] == str(hostenvs.root() / he["name"] / "history")
    termcmd.run(["--on", "mk@host", "--", "cmake", "--version"])
    assert ran[1][0][-2:] == ["cmake", "--version"]
    assert len(calls(mm, "create")) == 1


def test_a_terminal_on_env_at_host_refuses_what_isnt_for_it(mm, tmp_path, monkeypatch):
    _project(tmp_path, monkeypatch)
    from wjtest.cli import termcmd
    with pytest.raises(ui.Fatal, match="--copy isn't for an environment on this computer"):
        termcmd.run(["--on", "mk@host", "--copy"])
    assert not calls(mm, "create")


def test_the_terminals_prompt_reaches_the_shell(mm, tmp_path, monkeypatch):
    """PS1 survives the activation's non-interactive shell: set by the one that starts bash."""
    _project(tmp_path, monkeypatch)
    monkeypatch.setenv("WJTEST_HOME", str(tmp_path / "home"))
    from wjtest.cli import termcmd
    ran = []
    monkeypatch.setattr(termcmd.os, "execve", lambda path, argv, env: ran.append((argv, env)))
    termcmd.run(["--on", "mk@host"])
    argv, env = ran[0]
    shell = argv.index("sh", 4)                     # the wrapper after the activation's
    probe = [*argv[:shell], "sh", "-c", argv[shell + 2].replace('exec "$@"', 'echo "$PS1"')]
    import subprocess
    out = subprocess.run(probe, env=env, capture_output=True, text=True).stdout
    assert out.startswith("(mk@host)")


def test_the_tools_caches_go_in_the_projects_build_cache(mm, tmp_path, monkeypatch, capsys):
    core = _project(tmp_path, monkeypatch)
    layout = config.Layout(tmp_path / "home")
    monkeypatch.setenv("MAVEN_OPTS", "-Xmx1g")
    show = "echo pip=$PIP_CACHE_DIR; echo xdg=$XDG_CACHE_HOME; echo gradle=$GRADLE_USER_HOME; echo maven=$MAVEN_OPTS"
    assert core.run_set(core.parse(["--on", "mk@host", "--", show]), layout) == 0
    got = dict(ln.split("| ")[-1].strip().split("=", 1) for ln in capsys.readouterr().out.splitlines()
               if ln.split("| ")[-1].strip().split("=", 1)[0] in ("pip", "xdg", "gradle", "maven"))
    cache = layout.root / "cache" / "host" / "p"                  # the source's name: the default key
    assert got["pip"] == str(cache / "pip") and got["xdg"] == str(cache / "xdg") and got["gradle"] == str(cache / "gradle")
    assert got["maven"] == f"-Xmx1g -Dmaven.repo.local={cache / 'm2'}"


def test_without_a_cache_the_tools_caches_are_the_runs_only(mm, tmp_path, monkeypatch):
    core = _project(tmp_path, monkeypatch)
    layout = config.Layout(tmp_path / "home")
    assert core.run_set(core.parse(["--on", "mk@host", "--no-cache", "--", "mkdir -p $PIP_CACHE_DIR && touch $PIP_CACHE_DIR/x && case $PIP_CACHE_DIR in */run-r-*) ;; *) exit 9;; esac"]), layout) == 0
    assert not list((layout.root / "cache" / "host").glob("run-*"))      # removed at the end


def test_a_terminal_shares_the_folders_cache_with_its_runs(mm, tmp_path, monkeypatch):
    _project(tmp_path, monkeypatch)
    monkeypatch.setenv("WJTEST_HOME", str(tmp_path / "home"))
    from wjtest.cli import termcmd
    ran = []
    monkeypatch.setattr(termcmd.os, "execve", lambda path, argv, env: ran.append(env))
    termcmd.run(["--on", "mk@host"])
    assert ran[0]["CARGO_HOME"] == str(hostenvs.cache_dir("p") / "cargo") and ran[0]["WJTEST_CACHE"] == str(hostenvs.cache_dir("p"))


def test_read_only_caches_are_removed(tmp_path):
    d = tmp_path / "c" / "go-mod" / "x@v1"
    d.mkdir(parents=True)
    (d / "go.mod").write_text("module x\n")
    (d / "go.mod").chmod(0o444)
    d.chmod(0o555)                                   # as Go leaves its module cache
    hostenvs.remove_tree(tmp_path / "c")
    assert not (tmp_path / "c").exists()
    assert hostenvs.cache_vars(tmp_path, {"GOFLAGS": "-mod=mod"})["GOFLAGS"] == "-mod=mod -modcacherw"


def test_a_download_toolset_is_installed_into_the_environment(mm, tmp_path, monkeypatch):
    """A toolset's own table for the host: its script runs in the environment, as the user, with
    PREFIX its folder there; its path and variables are the environment's."""
    import shutil as sh
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    sh.copy(toolsets.SCRIPTS / "host-lib.sh", scripts / "host-lib.sh")
    (scripts / "host-fake.sh").write_text(textwrap.dedent('''\
        . ./host-lib.sh
        echo "wjtest: toolset $ID: installing" >&2
        mkdir -p "$PREFIX/bin"
        printf '#!/bin/sh\\necho fake from $FAKE_HOME\\n' > "$PREFIX/bin/fake"
        chmod 755 "$PREFIX/bin/fake"
        pwd > "$PREFIX/ran-in"
    '''))
    cat = dict(toolsets.catalog())                    # a copy: catalog() is cached
    cat["fake"] = {"label": "Fake", "group": "Languages", "conda-linux": {
        "script": "host-fake.sh", "version": "1", "url": "https://example.com/fake-{version}.zip", "arch": ["amd64"],
        "sha256": {"amd64": "0" * 64}, "requires": ["ninja"], "path": ["opt/fake/bin"],
        "env": {"FAKE_HOME": "{prefix}/opt/fake"}, "check": "fake"}}
    monkeypatch.setattr(toolsets, "catalog", lambda: cat)
    monkeypatch.setattr(toolsets, "SCRIPTS", scripts)
    layout = config.Layout(tmp_path / "home")
    he = hostenvs.build(hostenvs.request(tools=["fake"]), layout)
    assert (he.prefix / "opt" / "fake" / "bin" / "fake").exists()
    assert not (he.prefix / "opt" / "fake" / "ran-in").read_text().strip().startswith(str(tmp_path / "scripts"))
    assert not list(he.path.glob("install-*"))                                   # its folder removed
    r = hostenvs.run(he, "fake", layout, capture_output=True, text=True)
    assert r.stdout.strip() == f"fake from {he.prefix}/opt/fake"                  # path and variables from its record
    assert calls(mm, "create")[0].endswith("--override-channels ninja")          # what it requires: conda-forge's


def test_a_failing_installer_leaves_nothing(mm, tmp_path, monkeypatch):
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    (scripts / "host-lib.sh").write_text("set -eu\n")
    (scripts / "host-bad.sh").write_text(". ./host-lib.sh\necho 'no such download' >&2\nexit 3\n")
    cat = dict(toolsets.catalog())                    # a copy: catalog() is cached
    cat["bad"] = {"label": "Bad", "group": "Languages", "conda-linux": {
        "script": "host-bad.sh", "version": "1", "url": "https://example.com/x", "arch": ["amd64"],
        "sha256": {"amd64": "0" * 64}, "check": "true"}}
    monkeypatch.setattr(toolsets, "catalog", lambda: cat)
    monkeypatch.setattr(toolsets, "SCRIPTS", scripts)
    layout = config.Layout(tmp_path / "home")
    req = hostenvs.request(tools=["bad"])
    with pytest.raises(ui.Fatal, match="bad's installer failed:\n.*no such download"):
        hostenvs.build(req, layout)
    assert not hostenvs.get(req, layout).path.exists()


def test_the_ui_lists_and_removes_this_computers_environments(mm, tmp_path, monkeypatch):
    """GET /hostenvs: each with the named environments it is (an environment's page shows its
    own); DELETE /hostenvs/<name>, not while an Android device runs from it."""
    import asyncio

    from test_daemon import client_for, fake_command

    from wjtest.containers import envs
    from wjtest.daemon import server
    layout = config.Layout(tmp_path / "home")
    monkeypatch.setattr(config, "Layout", lambda root=None: layout)
    envs.set_user_env("mine", {"toolsets": ["ninja"], "packages": []})
    he = hostenvs.build(hostenvs.request(tools=["ninja"]), layout)
    d = server.Daemon(layout, capacity_mb=1000, command=fake_command, ui_port=0)

    async def go():
        c, h = await client_for(d)
        try:
            rows = await (await c.get("/api/v1/hostenvs", headers=h)).json()
            assert [(r["name"], r["envs"], r["in_use"], r["kept"], r["devices"]) for r in rows] == [(he.name, ["mine"], False, False, [])]
            assert (await c.post(f"/api/v1/hostenvs/{he.name}/keep?on=1", headers=h)).status == 200
            assert (await (await c.get("/api/v1/hostenvs", headers=h)).json())[0]["kept"] is True
            assert (await c.post("/api/v1/hostenvs/nope/keep", headers=h)).status == 404
            assert (await c.delete("/api/v1/host-devices/emulator-5600", headers=h)).status == 404     # none runs
            opts = await (await c.get("/api/v1/hostenvs/options", headers=h)).json()
            mine = next(x for x in opts["envs"] if x["name"] == "mine")
            assert opts["family"] == "conda-linux" and (mine["description"], mine["why"], mine["builtin"]) == ("", "", False)
            assert mine["toolsets"] and all(x["builtin"] for x in opts["envs"] if x["name"] != "mine")
            assert next(t for t in opts["toolsets"] if t["id"] == "ninja")["why"] == ""
            assert "flatpak" in next(t for t in opts["toolsets"] if t["id"] == "flatpak")["why"]
            r = await c.post("/api/v1/hostenvs", headers=h, json={"toolsets": ["flatpak"]})
            assert r.status == 409                                        # refused here, not in a job
            config.set_setting("engines", "physical", "off")
            r = await c.post("/api/v1/hostenvs", headers=h, json={"env": "mine", "keep": True})
            assert r.status == 409 and "Physical" in await r.text()
            config.set_setting("engines", "devices", "on")
            seen = []
            monkeypatch.setattr(d, "submit_command", lambda argv, cwd, env, **k: seen.append((argv, k)) or {"id": "j-1"})
            r = await c.post("/api/v1/hostenvs", headers=h, json={"env": "mine", "toolsets": ["cmake=3.31.*"], "keep": True})
            assert r.status == 200 and seen[-1][0] == ["hostenv", "build", "mine", "cmake=3.31.*", "--keep"]
            assert seen[-1][1]["job_env"] == {}                           # this computer's own user: its config's
            monkeypatch.setattr(hostenvs, "in_use", lambda layout=None: {he.name})
            r = await c.delete(f"/api/v1/hostenvs/{he.name}", headers=h)
            assert r.status == 409 and "Android device" in await r.text()
            monkeypatch.setattr(hostenvs, "in_use", lambda layout=None: set())
            assert (await c.delete(f"/api/v1/hostenvs/{he.name}", headers=h)).status == 200
            assert (await c.delete("/api/v1/hostenvs/nope", headers=h)).status == 404
            assert await (await c.get("/api/v1/hostenvs", headers=h)).json() == []
        finally:
            await c.close()
    asyncio.run(go())


def test_a_build_job_uses_the_licences_a_controller_brought_never_an_agents(monkeypatch):
    import json
    from wjtest import agents, licenses
    from wjtest.cli import hostenvcmds
    brought = {"android-sdk": {"version": "1", "accepted": "2026-12-17", "from": "dev1"}}
    monkeypatch.setattr(licenses, "GRANTED", {})
    monkeypatch.setenv(hostenvcmds.BROUGHT, json.dumps(brought))
    monkeypatch.delenv("WJTEST_JOB", raising=False)
    monkeypatch.delenv("WJTEST_HOSTWORK_USER", raising=False)        # nor a run's command for another computer
    monkeypatch.setattr(agents, "current", lambda env=None: "")
    hostenvcmds._brought_licences()
    assert licenses.GRANTED == {}                                       # not in a job of wjtestd's
    monkeypatch.setenv("WJTEST_JOB", "j-1")
    monkeypatch.setattr(agents, "current", lambda env=None: "claude")
    hostenvcmds._brought_licences()
    assert licenses.GRANTED == {}                                       # never for an AI agent
    monkeypatch.setattr(agents, "current", lambda env=None: "")
    hostenvcmds._brought_licences()
    assert licenses.GRANTED == brought


def test_devices_on_this_computer_are_listed_started_and_stopped_by_their_holders(tmp_path, monkeypatch):
    """GET /host-devices: everyone's, mine marked; POST: a new one held by the caller; DELETE:
    its holder or someone with control."""
    import asyncio

    from test_daemon import client_for, fake_command

    from wjtest.daemon import server
    from wjtest.daemon.api import container_layers as ct
    from wjtest.mobile import android
    layout = config.Layout(tmp_path / "home")
    monkeypatch.setattr(config, "Layout", lambda root=None: layout)
    config.set_setting("engines", "devices", "on")
    devs = [{"serial": "emulator-5600", "device": "android-35", "env": "e", "started": 1.0, "window": False, "holder": "alice", "kept": ""}]
    monkeypatch.setattr(android, "host_devices", lambda layout=None: [dict(x) for x in devs])
    monkeypatch.setattr(android, "available_mb", lambda: 9000)
    stopped = []
    monkeypatch.setattr(android, "stop_host_device", lambda serial, layout=None: stopped.append(serial))

    class Dev:
        serial = "emulator-5602"

        def start(self, window, holder, end_failed=False):
            assert end_failed                           # one that doesn't boot isn't left running
            devs.append({**devs[0], "serial": self.serial, "holder": holder})
            return 3.0
    monkeypatch.setattr(android, "installed_on_host", lambda api, layout=None, kept="", owner="", profile="": Dev())
    who = {"c": server.Caller("bob", admin=False, remote=True)}
    monkeypatch.setattr(ct, "caller", lambda _r: who["c"])
    d = server.Daemon(layout, capacity_mb=16000,    # room for devices (each takes its profile's memory of it)
                           command=fake_command, ui_port=0)

    async def go():
        c, h = await client_for(d)
        try:
            got = await (await c.get("/api/v1/host-devices", headers=h)).json()
            assert [(x["serial"], x["mine"]) for x in got["devices"]] == [("emulator-5600", False)] and got["free_mb"] == 9000
            r = await c.post("/api/v1/host-devices", headers=h, json={"device": "android-35"})
            assert r.status == 200 and (await r.json())["holder"] == "bob"
            got = await (await c.get("/api/v1/host-devices", headers=h)).json()
            assert [(x["serial"], x["mine"]) for x in got["devices"]] == [("emulator-5600", False), ("emulator-5602", True)]
            assert (await c.delete("/api/v1/host-devices/emulator-5600", headers=h)).status == 403    # alice's
            r = await c.delete("/api/v1/host-devices/emulator-5602", headers=h)                       # bob's own:
            lease = d.leases.all[(await r.json())["lease"]]                                          # its lease ends,
            assert lease.state == "released" and lease.info["stop_job"]                               # stopped by a job
            who["c"] = server.Caller("carol", admin=True, remote=True)
            assert (await c.delete("/api/v1/host-devices/emulator-5600", headers=h)).status == 200    # control of it
            assert stopped == ["emulator-5600"]                                                       # no lease: stopped here
            assert (await c.delete("/api/v1/host-devices/emulator-5699", headers=h)).status == 404
            config.set_setting("engines", "devices", "local")
            assert (await c.post("/api/v1/host-devices", headers=h, json={})).status == 409          # not shared
        finally:
            await c.close()
    asyncio.run(go())


def test_an_apk_is_opened_or_checked_as_a_job_on_the_place_picked(tmp_path, monkeypatch):
    """POST /android/open: a file here (this computer's own user) or an upload; host,
    host/<serial> or vm:<machine>; the brought licences with it. GET /android/targets."""
    import asyncio

    from test_daemon import client_for, fake_command

    from wjtest.daemon import server
    from wjtest.daemon.api import container_layers as ct
    from wjtest.mobile import android
    layout = config.Layout(tmp_path / "home")
    monkeypatch.setattr(config, "Layout", lambda root=None: layout)
    config.set_setting("engines", "devices", "on")
    apk = tmp_path / "app-debug.apk"
    apk.write_bytes(b"apk")
    monkeypatch.setattr(android, "host_devices", lambda layout=None: [
        {"serial": "emulator-5600", "device": "android-35", "env": "e", "started": 1.0, "window": False, "holder": "bob", "kept": ""}])
    monkeypatch.setattr(android, "available_mb", lambda: 9000)
    who = {"c": server.Caller("bob", admin=False, remote=True)}
    monkeypatch.setattr(ct, "caller", lambda _r: who["c"])
    d = server.Daemon(layout, capacity_mb=1000, command=fake_command, ui_port=0)
    seen = []
    monkeypatch.setattr(d, "submit_command", lambda argv, cwd, env, **k: seen.append((argv, k)) or {"id": "j-1"})
    monkeypatch.setattr(d, "upload_file", lambda uid, user: apk if (uid, user) == ("u-1", "bob") else (_ for _ in ()).throw(ValueError("no")))

    async def go():
        c, h = await client_for(d)
        try:
            t = await (await c.get("/api/v1/android/targets", headers=h)).json()
            assert "ok" in t["host"] and [x["serial"] for x in t["devices"]] == ["emulator-5600"]
            r = await c.post("/api/v1/android/open", headers=h, json={"path": str(apk)})
            assert r.status == 400                                     # a path: this computer's own user only
            r = await c.post("/api/v1/android/open", headers=h, json={"upload": "u-1", "on": "vm:debian-13-xfce", "check": True,
                                                                      "licenses": {"android-sdk": {"version": "1", "accepted": "2026-12-17"}}})
            assert r.status == 200 and seen[-1][0] == ["android", "open", str(apk), "--on", "vm:debian-13-xfce", "--holder", "bob", "--check"]
            assert "android-sdk" in seen[-1][1]["job_env"]["WJTEST_JOB_LICENCES"]
            assert (await c.post("/api/v1/android/open", headers=h, json={"upload": "u-1", "on": "host; rm -rf /"})).status == 400
            r = await c.post("/api/v1/android/open", headers=h, json={"url": "https://example.com/dl/app-release.apk?x=1"})
            assert r.status == 200 and seen[-1][0][2] == "https://example.com/dl/app-release.apk?x=1"
            assert (await c.post("/api/v1/android/open", headers=h, json={"url": "file:///etc/passwd.apk"})).status == 400
            assert (await c.post("/api/v1/android/open", headers=h, json={"url": "https://example.com/page"})).status == 400
            who["c"] = server.Caller("me", admin=True)
            r = await c.post("/api/v1/android/open", headers=h, json={"path": str(apk), "on": "host/emulator-5600"})
            assert r.status == 200 and seen[-1][0][3:5] == ["--on", "host/emulator-5600"] and seen[-1][1]["job_env"] == {}
        finally:
            await c.close()
    asyncio.run(go())


def test_an_android_device_on_a_node_is_not_taken_for_an_environment(tmp_path, monkeypatch):
    from wjtest.run import nodehost
    from wjtest.sharing import nodes
    monkeypatch.setattr(nodes, "split", lambda spec, layout: tuple(spec.split("/", 1)) if "/" in spec else ("", spec))
    assert nodehost.parse("mac1/c-cmake@host", None) == ("mac1", "c-cmake@host")
    assert nodehost.parse("mac1/android-35@host", None) is None


def test_a_devices_screenshot_is_one_picture_for_every_viewer_for_a_few_seconds(tmp_path, monkeypatch):
    """GET /host-devices/<serial>/screenshot: its screen as a PNG, for whoever Physical is shared
    with; asked of the device again only after a few seconds."""
    import asyncio
    import subprocess

    from test_daemon import client_for, fake_command

    from wjtest.daemon import server
    from wjtest.daemon.api import container_layers as ct
    from wjtest.mobile import android
    layout = config.Layout(tmp_path / "home")
    monkeypatch.setattr(config, "Layout", lambda root=None: layout)
    config.set_setting("engines", "physical", "on")
    monkeypatch.setattr(android, "host_devices", lambda layout=None: [{"serial": "emulator-5600", "holder": "alice"}])
    monkeypatch.setattr(android.LocalHost, "current", classmethod(lambda cls, layout, serial="": object()))
    asked = []

    def adb(self, *a, timeout=0):
        asked.append(a)
        return subprocess.CompletedProcess(a, 0, b"\x89PNG-shot", b"")
    monkeypatch.setattr(android.Device, "__init__", lambda self, host, api=35: None)
    monkeypatch.setattr(android.Device, "adb", adb)
    monkeypatch.setattr(ct, "caller", lambda _r: server.Caller("bob", admin=False, remote=True))
    ct.Routes._shots.clear()
    d = server.Daemon(layout, capacity_mb=1000, command=fake_command, ui_port=0)

    async def go():
        c, h = await client_for(d)
        try:
            for _ in range(2):
                r = await c.get("/api/v1/host-devices/emulator-5600/screenshot?preview=1", headers=h)
                assert r.status == 200 and r.content_type == "image/png" and await r.read() == b"\x89PNG-shot"
            assert asked == [("exec-out", "screencap", "-p")]                 # once for both
            assert (await c.get("/api/v1/host-devices/emulator-5602/screenshot", headers=h)).status == 404
        finally:
            await c.close()
    asyncio.run(go())


def test_the_device_pages_routes_let_its_holder_act_and_others_see(tmp_path, monkeypatch):
    """devices.py: everyone Physical is shared with sees a device's apps; its holder (or someone
    with control) rotates it and acts on its apps; a package name is checked."""
    import asyncio

    from test_daemon import client_for, fake_command

    from wjtest.daemon import server
    from wjtest.daemon.api import devices as dv
    from wjtest.mobile import android
    layout = config.Layout(tmp_path / "home")
    monkeypatch.setattr(config, "Layout", lambda root=None: layout)
    config.set_setting("engines", "physical", "on")
    monkeypatch.setattr(android, "host_devices", lambda layout=None: [{"serial": "emulator-5600", "holder": "alice"}])
    monkeypatch.setattr(android.LocalHost, "current", classmethod(lambda cls, layout, serial="": object()))
    done = []
    monkeypatch.setattr(android.Device, "__init__", lambda self, host, api=35: None)
    monkeypatch.setattr(android.Device, "apps", lambda self: [{"package": "com.a.app", "uid": "10190", "version": "1", "running": False}])
    monkeypatch.setattr(android.Device, "rotate", lambda self: done.append("rotate") or {"rotation": 1, "shown": 1})
    monkeypatch.setattr(android.Device, "app_action", lambda self, p, a: done.append((p, a)) or "Success")
    monkeypatch.setattr(android.Device, "emulator", lambda self, a, v: done.append(("emu", a, v)) or "OK")
    who = {"c": server.Caller("bob", admin=False, remote=True)}
    monkeypatch.setattr(dv, "caller", lambda _r: who["c"])
    d = server.Daemon(layout, capacity_mb=1000, command=fake_command, ui_port=0)

    async def go():
        c, h = await client_for(d)
        try:
            base = "/api/v1/host-devices/emulator-5600"
            assert (await (await c.get(f"{base}/apps", headers=h)).json())[0]["package"] == "com.a.app"
            assert (await c.post(f"{base}/rotate", headers=h)).status == 403               # alice's
            assert (await c.post(f"{base}/apps/com.a.app/stop", headers=h)).status == 403
            who["c"] = server.Caller("alice", admin=False, remote=True)
            assert (await (await c.post(f"{base}/rotate", headers=h)).json()) == {"rotation": 1, "shown": 1}
            assert (await c.post(f"{base}/apps/com.a.app/clear", headers=h)).status == 200
            assert (await c.post(f"{base}/apps/x;rm/clear", headers=h)).status == 400
            assert (await c.post(f"{base}/apps/com.a.app/format", headers=h)).status == 400
            assert (await c.get("/api/v1/host-devices/emulator-5602/apps", headers=h)).status == 404
            assert done == ["rotate", ("com.a.app", "clear")]
            emu = f"{base}/emulator"
            assert (await c.post(emu, json={"action": "reboot"}, headers=h)).status == 400
            r = await c.post(emu, json={"action": "snapshot_save", "value": "x"}, headers=h)
            assert r.status == 409 and "kept" in await r.text()                        # not a kept device
            assert (await (await c.post(emu, json={"action": "battery", "value": "15"}, headers=h)).json()) == {"out": "OK"}
            assert (await c.post(f"{base}/apps/com.a.app/permissions", json={"name": "x y", "granted": True}, headers=h)).status == 400
            assert (await c.post(f"{base}/record", json={"seconds": 600}, headers=h)).status == 400
            assert done[-1] == ("emu", "battery", "15")
        finally:
            await c.close()
    asyncio.run(go())


def test_the_emulators_log_is_followed_from_its_last_lines(tmp_path, monkeypatch):
    """devices.py's _follow: the file's last LOG_FIRST lines, then what's written after, then
    the end once the device has stopped (a part line last)."""
    import asyncio

    from wjtest.daemon.api import devices as dv
    monkeypatch.setattr(dv, "LOG_FIRST", 2)
    f = tmp_path / "emulator-5600.log"
    f.write_text("INFO | a\nINFO | b\nINFO | c\n")
    running = {"on": True}

    async def go():
        got = []
        it = dv._follow(f, lambda: running["on"], every=0.01)
        got.append(await it.__anext__())
        with f.open("a") as w:
            w.write("WARNING | d\nERROR | e")
        got.append(await it.__anext__())
        running["on"] = False
        got.extend([x async for x in it])
        return got
    got = asyncio.run(go())
    assert got[0] == ["INFO | b", "INFO | c"]
    assert got[1] == ["WARNING | d"]
    assert [x for x in got[2:] if x] == [["ERROR | e"]]


def test_a_devices_shell_is_its_holders(tmp_path, monkeypatch):
    import asyncio

    from test_daemon import client_for, fake_command

    from wjtest.daemon import server
    from wjtest.daemon.api import devices as dv
    from wjtest.mobile import android
    layout = config.Layout(tmp_path / "home")
    monkeypatch.setattr(config, "Layout", lambda root=None: layout)
    config.set_setting("engines", "physical", "on")
    monkeypatch.setattr(android, "host_devices", lambda layout=None: [{"serial": "emulator-5600", "holder": "alice"}])
    monkeypatch.setattr(android.LocalHost, "current", classmethod(lambda cls, layout, serial="": object()))
    monkeypatch.setattr(android.Device, "__init__", lambda self, host, api=35: None)
    monkeypatch.setattr(dv, "caller", lambda _r: server.Caller("bob", admin=False, remote=True))
    d = server.Daemon(layout, capacity_mb=1000, command=fake_command, ui_port=0)

    async def go():
        c, h = await client_for(d)
        try:
            assert (await c.get("/api/v1/host-devices/emulator-5600/terminal", headers=h)).status == 403
        finally:
            await c.close()
    asyncio.run(go())


def test_a_devices_screen_takes_its_holders_input_and_shell_commands(tmp_path, monkeypatch):
    """devices.py: input and shell are its holder's; its windows are everyone's to see; a step
    that isn't one is 400."""
    import asyncio
    import subprocess

    from test_daemon import client_for, fake_command

    from wjtest.daemon import server
    from wjtest.daemon.api import devices as dv
    from wjtest.mobile import android
    layout = config.Layout(tmp_path / "home")
    monkeypatch.setattr(config, "Layout", lambda root=None: layout)
    config.set_setting("engines", "physical", "on")
    monkeypatch.setattr(android, "host_devices", lambda layout=None: [{"serial": "emulator-5600", "holder": "alice"}])
    monkeypatch.setattr(android.LocalHost, "current", classmethod(lambda cls, layout, serial="": object()))
    played = []
    monkeypatch.setattr(android.Device, "__init__", lambda self, host, api=35: None)
    monkeypatch.setattr(android.Device, "play", lambda self, steps: played.append(steps) or {"width": 1080, "height": 2400})
    monkeypatch.setattr(android.Device, "activities", lambda self: [{"title": "a.Main", "app": "a", "active": True}])
    monkeypatch.setattr(android.Device, "shell", lambda self, cmd, timeout=0: subprocess.CompletedProcess(cmd, 3, b"out\n", b""))
    who = {"c": server.Caller("bob", admin=False, remote=True)}
    monkeypatch.setattr(dv, "caller", lambda _r: who["c"])
    d = server.Daemon(layout, capacity_mb=1000, command=fake_command, ui_port=0)

    async def go():
        c, h = await client_for(d)
        try:
            base = "/api/v1/host-devices/emulator-5600"
            tap = {"do": [{"click": [1, 2]}]}
            assert (await (await c.get(f"{base}/windows", headers=h)).json())[0]["title"] == "a.Main"
            assert (await c.post(f"{base}/input", json=tap, headers=h)).status == 403          # alice's
            assert (await c.post(f"{base}/shell", json={"command": "id"}, headers=h)).status == 403
            who["c"] = server.Caller("alice", admin=False, remote=True)
            assert (await (await c.post(f"{base}/input", json=tap, headers=h)).json()) == {"width": 1080, "height": 2400}
            assert (await c.post(f"{base}/input", json={"do": [{"key": "nonsense"}]}, headers=h)).status == 400
            assert (await (await c.post(f"{base}/shell", json={"command": "id"}, headers=h)).json()) == {"exit": 3, "output": "out\n"}
            assert (await c.post(f"{base}/shell", json={"command": " "}, headers=h)).status == 400
            assert played[0][0]["do"] == "click" and len(played) == 1
        finally:
            await c.close()
    asyncio.run(go())


def test_an_environments_files_are_read_only_inside_its_folder(tmp_path):
    import json
    import os
    layout = config.Layout(tmp_path / "home")
    p = hostenvs.root(layout) / "e-0123"
    (p / "bin").mkdir(parents=True)
    (p / "bin" / "tool").write_text("#!/bin/sh\n")
    (p / "env.json").write_text(json.dumps({"toolsets": ["cmake"], "installed": [{"name": "cmake", "version": "4.1.2"}],
                                            "env": {"ANDROID_HOME": "{prefix}/opt/sdk"}}))
    (tmp_path / "secret").write_text("no")
    os.symlink(tmp_path / "secret", p / "out")
    os.symlink(tmp_path, p / "outdir")
    pkg = p / "env" / "opt" / "sdk" / "platform-tools"      # {prefix}: the conda environment, env/
    pkg.mkdir(parents=True)
    (pkg / "package.xml").write_text('<x><localPackage path="platform-tools" obsolete="false">'
                                     "<revision><major>36</major><minor>0</minor><micro>2</micro></revision></localPackage></x>")
    names = {e["name"]: e["kind"] for e in hostenvs.ls("e-0123", "/", layout)}
    assert names["bin"] == "d" and names["out"] == "l" and names["env.json"] == "f"
    assert hostenvs.cat("e-0123", "/bin/tool", 3, layout) == (b"#!/", 10)
    for bad in ("/out", "/../e-0123/env.json"):
        with pytest.raises(ValueError):
            hostenvs.cat("e-0123", bad, 100, layout)
    with pytest.raises(ValueError):
        hostenvs.ls("e-0123", "/outdir", layout)
    with pytest.raises(ValueError):
        hostenvs.ls("../x", "/", layout)
    x = hostenvs.details("e-0123", layout)
    assert x["installed"] == [{"name": "cmake", "version": "4.1.2"}] and x["complete"]
    assert x["sdk"] == [{"path": "platform-tools", "version": "36.0.2"}]


def test_hostenv_run_uses_the_runs_cache_when_it_has_one(tmp_path, monkeypatch):
    """A command a run (or a node's work folder) runs gets the project's cache, not one named
    after the folder it runs in."""
    from wjtest.cli import hostenvcmds
    got = {}
    monkeypatch.setattr(hostenvs, "build", lambda req, *a, **k: "he")
    monkeypatch.setattr(hostenvs, "request", lambda *a, **k: {"toolsets": []})
    monkeypatch.setattr(hostenvs, "run", lambda he, cmd, extra=None, **k: got.update(extra) or types.SimpleNamespace(returncode=0))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("WJTEST_CACHE", str(tmp_path / "proj-cache"))
    assert hostenvcmds.command(["run", "android", "--", "true"]) == 0
    assert got["WJTEST_CACHE"] == str(tmp_path / "proj-cache")
    monkeypatch.delenv("WJTEST_CACHE")
    assert hostenvcmds.command(["run", "android", "--", "true"]) == 0
    assert got["WJTEST_CACHE"] == str(hostenvs.cache_dir(tmp_path.name))
