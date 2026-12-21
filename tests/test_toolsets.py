"""Toolsets: build tools, languages and packaging an environment can have
(recipes/toolsets.toml)."""

import subprocess

import pytest

from wjtest.catalog import blueprints
from wjtest import toolsets, ui
from wjtest.providers import container as cp


def test_catalog_is_well_formed():
    keys = {"label", "group", "packages", "note", "check", "requires", "script", "version", "url", "arch_names", "sha256", "arch",
            "libc", "distros", "path", "env", "profile", "size", "deps", "github", "tag_prefix", "license", "license_note",
            "accept", "fetched_by", "versions", "version_names", "conda", "check_conda", "conda_path", "device",
            *(f"conda_{s}" for s in toolsets.CONDA.values()),
            *toolsets.ALL_FAMILIES, *toolsets.CONDA, *(f"note_{f}" for f in toolsets.FAMILIES)}
    for tid, t in toolsets.catalog().items():
        assert toolsets.ID_RE.match(tid), tid
        assert t.get("label") and t.get("group"), tid
        assert set(t) <= keys, (tid, set(t) - keys)
        # Versions it declares: its default among them, each named at most once.
        if t.get("versions"):
            assert str(t["version"]) in t["versions"] and set(t.get("version_names") or {}) <= set(t["versions"]), tid
        # Available somewhere, and every name a package name.
        assert any(toolsets.method(tid, f) for f in toolsets.ALL_FAMILIES), tid
        for f in toolsets.FAMILIES:
            assert all(toolsets.PACKAGE_RE.match(p) for p in toolsets.packages(tid, f) or []), (tid, f)


def test_resolve_per_family_in_order_each_once():
    assert toolsets.resolve(["c", "git"], "apt") == ["build-essential", "git", "ca-certificates"]
    assert toolsets.resolve(["c"], "pacman") == ["base-devel"]
    assert toolsets.resolve(["c", "arch"], "pacman") == ["base-devel"]          # the same package once
    assert toolsets.resolve(["ninja"], "apk") == ["samurai"]
    assert toolsets.resolve([], "dnf") == []


def test_resolve_refuses_unknown_and_unavailable():
    with pytest.raises(ValueError, match="unknown toolset nope"):
        toolsets.resolve(["nope"], "apt")
    with pytest.raises(ValueError, match=r"Arch packages \(makepkg\) \(not on apt\)"):
        toolsets.resolve(["arch"], "apt")


def test_listing_says_where_each_is():
    rows = {r["id"]: r for r in toolsets.listing("apk")}
    assert rows["arch"]["packages"] is None and rows["apk"]["packages"] == ["alpine-sdk"]
    assert rows["deb"]["note"] and rows["deb"]["notes"]["apk"]
    assert rows["flatpak"]["notes"]["apt"]                                       # a note on every family


def _layer(**system):
    return {"blueprint": {"extends": "debian-13-xfce", "version": "1"}, "system": system}


def test_a_blueprints_own_packages_go_in_the_base():
    df = cp.base_dockerfile("mine", blueprints.unsaved("mine", _layer(packages=["libsdl2-dev"])))
    assert "FROM debian:13" in df
    assert "--no-install-recommends -o Acquire::Retries=5 libsdl2-dev xfwm4" in df


def test_a_layer_that_changes_nothing_is_as_its_preset():
    # The first line names the target given; the rest is the preset's own.
    assert cp.base_dockerfile("x", blueprints.unsaved("x", _layer())).split("\n", 1)[1] == \
        cp.base_dockerfile("debian-13-xfce").split("\n", 1)[1]


def test_a_blueprint_cant_list_tools():
    for own in (_layer(toolsets=["git"]), _layer(toolsets=[]),
                {"blueprint": {"extends": "debian-13", "version": "1"}, "system": {"toolsets": ["c"]}}):
        with pytest.raises(ui.Fatal, match="Put them in an environment"):
            blueprints.unsaved("x", own)
    with pytest.raises(ui.Fatal, match="aren't package names"):
        blueprints.unsaved("x", _layer(packages=["ok", "bad; rm -rf /"]))


# ---- T2/T3: installers, requires, availability ----------------------------

def test_installers_and_packages_per_family():
    assert toolsets.method("uv", "pacman") == "packages" and toolsets.method("uv", "apt") == "script"
    assert toolsets.method("micromamba", "apk") == "script"
    assert toolsets.method("conda", "apk") == "script" and toolsets.why_not("conda", "apk") == "glibc only: not on Alpine (musl)"
    # An installer's packages are what its download needs first.
    assert "curl" in toolsets.packages("uv", "apt") and toolsets.packages("uv", "apt", packaged_only=True) is None


def test_every_installer_is_pinned():
    for tid, t in toolsets.catalog().items():
        if not t.get("script"):
            continue
        assert (toolsets.SCRIPTS / t["script"]).is_file(), tid
        assert t.get("version") and t.get("check"), tid
        if t.get("fetched_by"):              # downloaded and checked by another tool (sdkmanager)
            assert not t.get("url"), tid
            continue
        assert t.get("url"), tid
        sha = t["sha256"]
        for v in (sha.values() if isinstance(sha, dict) else [sha]):
            assert len(v) == 64 and int(v, 16) >= 0, (tid, v)


def test_requires_come_first_each_once():
    assert toolsets.with_required(["spack", "python"]) == ["c", "fortran", "python", "git", "spack"]
    p = toolsets.plan(["spack"], "apt", "debian-13", "amd64")
    assert p.ids == ["c", "fortran", "python", "git", "spack"]
    assert [s.id for s in p.steps] == ["spack"] and "xz-utils" in p.packages and "build-essential" in p.packages


def test_homebrew_brings_the_command_line_tools_on_macos():
    """Homebrew without Apple's Command Line Tools can't build from source, test, audit or style."""
    assert toolsets.with_required(["homebrew"], "macos") == ["c", "homebrew"]
    assert toolsets.with_required(["vcpkg"], "macos") == ["c", "git", "homebrew", "vcpkg"]


def test_plan_steps_env_profile_checks():
    p = toolsets.plan(["uv", "conda"], "apt", "", "arm64")
    uv = next(s for s in p.steps if s.id == "uv")
    assert "aarch64-unknown-linux-musl" in uv.env["URL"] and uv.env["SHA256"] == toolsets.catalog()["uv"]["sha256"]["arm64"]
    assert uv.env["PREFIX"] == "/opt/uv" and uv.env["VERSION"] == toolsets.catalog()["uv"]["version"]
    assert p.path == ["/opt/uv/bin", "/opt/conda/condabin"] and "conda" in p.profile
    assert ("uv", "uv --version") in p.checks
    # Packaged where the family has it: no step.
    assert not toolsets.plan(["uv"], "pacman").steps


def test_availability_refused_with_why():
    with pytest.raises(ValueError, match="glibc only"):
        toolsets.plan(["spack"], "apk")
    assert toolsets.why_not("c", "apt", arch="riscv64") == ""          # packages: any architecture
    assert toolsets.why_not("uv", "apt", arch="riscv64") == "amd64, arm64 only"     # an installer: its downloads


def test_installer_steps_in_the_dockerfile(tmp_path):
    from wjtest.containers import envs
    sp = envs.spec({"toolsets": ["uv", "conda"]}, "apt", "", "amd64")
    df = envs.dockerfile("wjtest-t", sp, toolsets.plan(sp["toolsets"], "apt", "", "amd64"))
    assert df.splitlines()[1] == "FROM wjtest-t"
    assert "COPY toolsets/lib.sh toolsets/uv.sh /tmp/wjtest-toolsets/" in df
    assert "sh ./uv.sh && rm -rf /tmp/wjtest-toolsets" in df
    assert "ENV PATH=/opt/uv/bin:/opt/conda/condabin:$PATH" in df
    assert "/etc/profile.d/wjtest-conda.sh" in df and "its check failed: uv --version" in df
    # On PATH in a login shell too, which sets its own (Debian's), once each and in their order.
    line = next(x for x in df.splitlines() if "wjtest-path.sh" in x).removeprefix("RUN ")
    script = line.replace("/etc/profile.d/wjtest-path.sh", "path.sh")
    subprocess.run(["sh", "-c", script], cwd=tmp_path, check=True)
    for path in ("/usr/bin:/bin", "/opt/uv/bin:/opt/conda/condabin:/usr/bin:/bin"):
        r = subprocess.run(["sh", "-c", '. ./path.sh; echo "$PATH"'], cwd=tmp_path, env={"PATH": path}, capture_output=True, text=True)
        assert r.stdout.strip() == "/opt/uv/bin:/opt/conda/condabin:/usr/bin:/bin"
    # The package step first, with what the downloads need.
    assert df.index("apt-get install") < df.index("COPY toolsets/") and " curl ca-certificates " in df


def test_installers_go_in_the_build_context(tmp_path):
    ctx = cp.copy_toolsets(tmp_path, toolsets.plan(["uv"], "apt", "", "amd64"))
    assert sorted(p.name for p in (ctx / "toolsets").iterdir()) == ["lib.sh", "uv.sh"]


# ---- T4: [system] profile and the ROS images ------------------------------------------------

def test_ros_images_are_targets_with_their_profile():
    for name, img, d in [("ros-jazzy", "ros:jazzy", "jazzy"), ("ros-humble-desktop", "osrf/ros:humble-desktop", "humble"),
                         ("ros-noetic", "ros:noetic", "noetic")]:
        assert name in cp.TARGETS
        bp = blueprints.load(name)
        assert bp.manifest["source"]["image"] == img and not bp.desktop
        assert f"'. /opt/ros/{d}/setup.sh' > /etc/profile.d/wjtest-blueprint.sh" in cp.base_dockerfile(name)
    assert "End of life" in blueprints.load("ros-noetic").manifest["blueprint"]["description"]


def test_every_images_linux_has_a_blueprint_with_no_desktop():
    plain, desk = {}, {}
    for t in cp.TARGETS:
        m = blueprints.load(t).manifest
        (desk if m.get("desktops") else plain)[t] = m["source"]["image"]
    assert set(desk.values()) <= set(plain.values())
    for t in [x for x in plain if x.endswith("-console")]:
        m = blueprints.load(t).manifest
        twin = next(blueprints.load(d).manifest for d, i in desk.items() if i == plain[t])
        assert (m["system"]["family"], m["system"]["distro"]) == (twin["system"]["family"], twin["system"]["distro"])
        assert f"FROM {plain[t]}" in cp.base_dockerfile(t) and not cp.has_desktop(t)


def test_profile_lines_are_validated():
    with pytest.raises(ui.Fatal, match="one line each"):
        blueprints.unsaved("x", _layer(profile=["a\nb"]))


def test_a_preview_with_its_own_files(tmp_path, monkeypatch):
    # An existing blueprint's text as edited, with its own files (the Blueprints page's Preview).
    blueprints.save("mine", {"blueprint": {"extends": "debian-13-xfce", "version": "1"}},
                    {"hooks/after-base.sh": "echo hi\n"})
    bp = blueprints.unsaved("mine", {"blueprint": {"extends": "debian-13-xfce", "version": "1"},
                                     "system": {"packages": ["jq"]}}, own_files=True)
    df = cp.base_dockerfile("mine", bp)
    assert "git ca-certificates" not in df and "hooks/after-base.sh" in df     # its toolsets: a tools layer


# ---- Windows -----------------------------------------------------------

def test_windows_and_macos_entries_are_pinned_and_complete():
    for tid, t in toolsets.catalog().items():
        for system in toolsets.SYSTEMS:
            e = t.get(system)
            if e is None:
                assert toolsets.method(tid, system) is None
                continue
            assert set(e) <= {"script", "version", "url", "arch_names", "sha256", "path", "env", "check", "requires", "note", "size",
                              "strip", "arch", "license", "license_note", "restart", "conflicts", "extra", "needs_one_of"}, tid
            assert e["version"] and e["check"] and (toolsets.SCRIPTS / e["script"]).is_file(), tid
            if not e.get("url"):
                assert e["script"] in ("mac-apple.sh", "mac-qt.sh", "vcpkg.ps1", "mac-vcpkg.sh") and "sha256" not in e    # fetched its own way
                continue
            assert set(e["sha256"]) == set(e.get("arch", toolsets.ARCHES)), tid
            assert all(len(v) == 64 and int(v, 16) >= 0 for v in e["sha256"].values()), tid
    for f in toolsets.SCRIPTS.glob("*.ps1"):
        assert f.read_bytes().isascii() and b"\r" not in f.read_bytes(), f       # PowerShell 5.1 reads ANSI


def test_windows_plan_has_nothing_of_linuxs():
    p = toolsets.plan(["cmake", "node", "uv"], "windows", "windows-11", "arm64")
    assert p.packages == [] and [s.id for s in p.steps] == ["cmake", "node", "uv"]
    st = p.steps[0]
    assert st.env["PREFIX"] == r"C:\tools\cmake" and st.env["STRIP"] == "1" and "windows-arm64.zip" in st.env["URL"]
    assert st.env["SHA256"] == toolsets.catalog()["cmake"]["windows"]["sha256"]["arm64"]
    assert all("/opt" not in x for x in p.path) and "lib.ps1" in toolsets.script_files(p) and "lib.sh" not in toolsets.script_files(p)
    with pytest.raises(ValueError, match="not on Windows"):
        toolsets.plan(["gtk"], "windows")
    with pytest.raises(ValueError, match="not on macOS"):
        toolsets.plan(["gtk"], "macos")
    assert toolsets.method("powershell", "apt") is None


def test_windows_tables_leave_linux_layers_as_they_were(monkeypatch):
    from wjtest.containers import envs

    def specs():
        out = {}
        for f in toolsets.FAMILIES:
            for tid in toolsets.catalog():
                if toolsets.method(tid, f) and not toolsets.why_not(tid, f, "", "amd64"):
                    try:
                        out[f, tid] = envs.spec({"toolsets": [tid]}, f, "", "amd64")
                    except ValueError as e:
                        out[f, tid] = str(e)
        return out
    now = specs()
    linux = {tid: {k: v for k, v in t.items() if k not in toolsets.SYSTEMS} for tid, t in toolsets.catalog().items()}
    monkeypatch.setattr(toolsets, "catalog", lambda: linux)
    assert now and specs() == now


def test_a_tool_with_a_license_to_check(monkeypatch):
    cat = {t: dict(e) for t, e in toolsets.catalog().items()}
    cat["cmake"]["windows"] = {**cat["cmake"]["windows"], "license": "https://example.com/l", "license_note": "Be careful."}
    cat["ninja"]["windows"] = {**cat["ninja"]["windows"], "requires": ["cmake"]}
    monkeypatch.setattr(toolsets, "catalog", lambda: cat)
    for ids in (["cmake"], ["ninja"]):                       # also when another tool brings it
        x, = toolsets.licenses(ids, "windows")
        assert (x["id"], x["url"]) == ("cmake", "https://example.com/l")
    assert toolsets.licenses(["cmake"], "apt") == [] and len(toolsets.licenses(["cmake"])) == 1
    assert "check that its license permits this use. Be careful. https://example.com/l" in toolsets.license_text(x)
    rows = {r["id"]: r for r in toolsets.listing()}
    assert rows["cmake"]["licenses"] == {"windows": {"note": "Be careful.", "url": "https://example.com/l"}}
    assert rows["git"]["licenses"] == {}


def test_env_set_warns_of_a_license(monkeypatch, capsys):
    from wjtest.cli import layercmds
    monkeypatch.setattr(toolsets, "licenses", lambda ids, family="": [{"id": "x", "label": "X", "note": "", "url": "https://e.com"}])
    layercmds.env(["set", "lic-test", "cmake"])
    assert "X: check that its license permits this use. https://e.com" in "".join(capsys.readouterr())


@pytest.mark.parametrize("tid", ["msvc2022", "msvc2026"])
def test_msvc_is_windows_only_with_its_license_and_restart(tid):
    x, = toolsets.licenses([tid], "windows")
    assert tid.removeprefix("msvc") in x["url"] and toolsets.licenses([tid], "apt") == []
    plan = toolsets.plan(["cmake", tid], "windows", "", "amd64")
    assert [s.restart for s in plan.steps] == [False, True] and plan.steps[1].env["VERSION"] == tid.removeprefix("msvc")
    assert f"C:\\tools\\{tid}" in plan.path
    assert toolsets.why_not(tid, "apt") and "amd64" in toolsets.why_not(tid, "windows", "", "arm64")


def test_one_msvc_at_a_time():
    from wjtest.containers import envs
    with pytest.raises(ValueError, match="can't be in one environment"):
        toolsets.plan(["msvc2022", "msvc2026"], "windows", "", "amd64")
    with pytest.raises(ValueError, match="2022 and .* 2026 can't be"):
        envs.normalize_request({"toolsets": ["msvc2026", "msvc2022"]})
    rows = {r["id"]: r["conflicts"] for r in toolsets.listing()}
    assert rows["msvc2022"] == ["msvc2026"] and rows["msvc2026"] == ["msvc2022"] and rows["cmake"] == []
    for tid, cs in rows.items():
        assert all(tid in rows[c] for c in cs)            # each says it of the other


def test_macos_plan():
    p = toolsets.plan(["git", "cmake", "node"], "macos", "macos-26", "arm64")
    assert p.ids == ["c", "git", "cmake", "node"]                # git is Apple's
    assert p.packages == [] and p.path == ["/opt/cmake/CMake.app/Contents/bin", "/opt/node/bin"]
    assert set(toolsets.script_files(p)) == {"mac-lib.sh", "mac-apple.sh", "mac-unpack.sh"}     # not Linux's lib.sh
    assert toolsets.licenses(["git"], "macos") == [] and toolsets.licenses(["c"]) == []      # Apple's are free to use on a Mac
    assert "arm64" in toolsets.why_not("cmake", "macos", "", "amd64")
    assert all(toolsets.entry(t, "macos").get("arch") == ["arm64"] for t in toolsets.catalog() if toolsets.method(t, "macos"))
    for f in toolsets.SCRIPTS.glob("mac-*.sh"):
        assert subprocess.run(["sh", "-n", str(f)]).returncode == 0, f


def test_macos_tools_are_listed_on_an_intel_computer():
    rows = {r["id"]: r for r in toolsets.listing(arch="amd64")}
    assert "macos" not in rows["cmake"]["why_not"] and rows["cmake"]["method"]["macos"] == "script"
    assert "macos" in rows["gtk"]["why_not"]


def test_the_newest_of_apples_tools():
    line = next(x for x in (toolsets.SCRIPTS / "mac-apple.sh").read_text().splitlines() if x.startswith("newest()"))
    labels = ["Command Line Tools for Xcode 26.5-26.5", "Command Line Tools for Xcode-16.4", "Command Line Tools for Xcode 26.10-26.10"]
    for order in (labels, labels[::-1]):
        got = subprocess.run(["sh", "-c", line + "\nnewest"], input="\n".join(order) + "\n", capture_output=True, text=True).stdout
        assert got == "Command Line Tools for Xcode 26.10-26.10\n"
    got = subprocess.run(["sh", "-c", line + "\nnewest"], input="", capture_output=True, text=True).stdout
    assert got == ""


def test_a_second_download_is_part_of_the_layers_key():
    from wjtest.containers import envs
    p = toolsets.plan(["java"], "windows", "", "amd64")
    st = p.steps[0]
    assert st.env["MAVEN_URL"].endswith("-bin.zip") and len(st.env["MAVEN_SHA256"]) == 64
    sp = envs.spec({"toolsets": ["java"]}, "windows", "", "amd64")
    assert sp["installers"]["java"]["extra"]["MAVEN_VERSION"] == st.env["MAVEN_VERSION"]
    assert "extra" not in envs.spec({"toolsets": ["cmake"]}, "windows", "", "amd64")["installers"]["cmake"]


def test_e6_tools_on_windows_and_macos():
    with pytest.raises(ValueError, match="needs msvc2022 or msvc2026"):
        toolsets.plan(["qt6"], "windows", "", "amd64")
    w = toolsets.plan(["rust", "go", "java", "qt6", "vcpkg", "msvc2022"], "windows", "", "amd64")
    assert w.ids == ["rust", "go", "java", "qt6", "git", "vcpkg", "msvc2022"] and w.env["Qt6_DIR"].startswith("C:\\tools\\qt6\\")
    assert {"JAVA_HOME", "RUSTUP_HOME", "CARGO_HOME", "VCPKG_ROOT", "Qt6_DIR"} <= set(w.env)
    m = toolsets.plan(["rust", "qt6", "homebrew"], "macos", "", "arm64")
    assert m.ids == ["c", "rust", "python", "qt6", "homebrew"]          # what each needs comes first
    assert toolsets.why_not("qt6", "windows", "", "arm64") == "amd64 only" and toolsets.why_not("homebrew", "windows")



def test_poco_is_built_after_the_compiler_on_windows_and_macos():
    from wjtest.containers import envs
    with pytest.raises(ValueError, match="needs msvc2022 or msvc2026"):
        toolsets.plan(["poco"], "windows", "", "amd64")
    # Its installer builds it with MSVC, so the catalog's order (the order installers run in) has it after them.
    order = envs.normalize_request({"toolsets": ["poco", "msvc2026"]})["toolsets"]
    assert order.index("msvc2026") < order.index("poco")
    w = toolsets.plan(order, "windows", "", "amd64")
    assert [s.id for s in w.steps] == ["msvc2026", "cmake", "ninja", "poco"] and w.env["Poco_DIR"] == "C:\\tools\\poco\\lib\\cmake\\Poco"
    m = toolsets.plan(["poco"], "macos", "", "arm64")
    assert m.ids == ["c", "cmake", "ninja", "poco"] and m.steps[-1].script == "mac-poco.sh"
    assert m.steps[-1].env["URL"].endswith("/poco-1.15.4-release/poco-1.15.4-all.tar.gz")
    assert toolsets.packages("poco", "apt") == ["libpoco-dev"] and toolsets.packages("poco", "apk") == ["poco-dev"]


def _updater():
    import importlib.machinery
    import importlib.util
    from pathlib import Path
    f = Path(__file__).resolve().parents[1] / "tools" / "update-toolsets"
    spec = importlib.util.spec_from_loader("update_toolsets", importlib.machinery.SourceFileLoader("update_toolsets", str(f)))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_the_updater_changes_only_that_tables_lines():
    u = _updater()
    text = (toolsets.RECIPES / "toolsets.toml").read_text()
    new = u.write_table(text, "go.macos", {"version": "9.9.9", "sha256": {"arm64": "ab" * 32}})
    a, b = toolsets.tomllib.loads(text), toolsets.tomllib.loads(new)
    assert b["go"]["macos"]["version"] == "9.9.9" and b["go"]["macos"]["sha256"] == {"arm64": "ab" * 32}
    assert b["go"]["windows"] == a["go"]["windows"] and b["go"]["macos"]["url"] == a["go"]["macos"]["url"]
    assert len(new.splitlines()) == len(text.splitlines())
    rel = {"html_url": "x", "assets": [{"name": "go1.0.zip", "digest": "sha256:" + "cd" * 32}]}
    got = u.from_release({"url": "https://x/go{version}.zip", "arch": ["amd64"]}, rel, "1.0")
    assert got["sha256"] == {"amd64": "cd" * 32}
    # Every Windows and macOS download is looked up, or says why not.
    for tid, t in toolsets.catalog().items():
        for system in toolsets.SYSTEMS:
            if t.get(system):
                assert u.FIND.get((tid, system)) or u.FIND.get((tid, "*")) or u.NOT_CHECKED.get(f"{tid}.{system}") \
                    or u.NOT_CHECKED.get(tid), (tid, system)


def test_hosts_take_conda_forges_names_never_the_distributions():
    for fam in toolsets.CONDA:
        assert toolsets.packages("cmake", fam) == ["cmake"] and toolsets.method("cmake", fam) == "packages"
        assert toolsets.packages("java", fam) == ["openjdk=21", "maven"]       # an LTS: Gradle lags the newest
        # Packaged for distributions only (no conda names): not on a host.
        assert toolsets.method("deb", fam) is None and toolsets.method("flatpak", fam) is None
        assert all(toolsets.PACKAGE_RE.match(p) for t in toolsets.catalog() for p in toolsets.packages(t, fam) or [])


def test_a_systems_own_conda_names_override_and_can_leave_it_out():
    assert toolsets.packages("debug", "conda-linux") == ["gdb", "strace"]
    assert toolsets.method("debug", "conda-macos") is None and toolsets.method("c", "conda-windows") is None
    assert "not on conda-windows" in toolsets.why_not("c", "conda-windows")


def test_a_host_plan_has_conda_checks_and_no_opt_paths():
    p = toolsets.plan(["c", "uv", "boost"], "conda-linux")
    assert p.packages == ["c-compiler", "cxx-compiler", "make", "uv", "libboost-devel"] and not p.steps
    assert not p.path and not p.profile and not p.env
    assert toolsets.plan(["java"], "conda-macos").path == ["lib/jvm/bin"]     # inside the environment
    checks = dict(p.checks)
    assert checks["c"] == "cc --version" and "$CONDA_PREFIX/include/boost" in checks["boost"]
    assert checks["uv"] == "uv --version"
    # A version asked for: conda's match spec.
    assert toolsets.plan(["cmake=3.30.*"], "conda-linux").packages == ["cmake=3.30.*"]


def test_conda_names_leave_linux_layers_as_they_were(monkeypatch):
    from wjtest.containers import envs
    conda = {k for t in toolsets.catalog().values() for k in t if k.startswith(("conda", "check_conda"))}
    assert {"conda", "conda_macos", "conda_windows", "check_conda", "conda_path"} <= conda

    def specs():
        return {(f, tid): envs.spec({"toolsets": [tid]}, f, "", "amd64") for f in toolsets.FAMILIES for tid in toolsets.catalog()
                if toolsets.method(tid, f) and not toolsets.why_not(tid, f, "", "amd64")}
    now = specs()
    without = {tid: {k: v for k, v in t.items() if k not in conda} for tid, t in toolsets.catalog().items()}
    monkeypatch.setattr(toolsets, "catalog", lambda: without)
    assert now and specs() == now


def test_the_host_family_is_this_computers_system(monkeypatch):
    from wjtest.host import hostos
    monkeypatch.setattr(hostos, "WINDOWS", False)
    monkeypatch.setattr(hostos, "MACOS", True)
    assert toolsets.host_family() == "conda-macos"
    monkeypatch.setattr(hostos, "MACOS", False)
    assert toolsets.host_family() == "conda-linux"


def test_host_tables_are_pinned_complete_and_in_the_environment():
    """[<id>.conda-<system>]: a download installed into an environment on a host, by the user."""
    seen = 0
    for tid, t in toolsets.catalog().items():
        for family in toolsets.CONDA:
            e = t.get(family)
            if e is None:
                continue
            seen += 1
            assert set(e) <= {"script", "version", "url", "arch_names", "sha256", "arch", "requires", "conda", "path", "env",
                              "check", "note", "accept", "license", "license_note", "fetched_by"}, (tid, family)
            assert e["script"].startswith("host-") and (toolsets.SCRIPTS / e["script"]).is_file(), tid
            # A download is pinned; what a tool of the environment fetches (sdkmanager) isn't one.
            assert e["version"] and e["check"] and (e.get("fetched_by") or set(e["sha256"]) == set(e["arch"])), tid
            assert all(not p.startswith("/") for p in e.get("path", [])), tid               # inside the environment
            assert all(str(v).startswith(("{prefix}", "{data}", "{adb_port}")) for v in (e.get("env") or {}).values()), tid
            p = toolsets.plan([tid], family, "", e["arch"][0])
            st = next(s for s in p.steps if s.id == tid)
            assert st.env["PREFIX"] == f"opt/{tid}" and (e.get("fetched_by") or st.env["SHA256"])
            assert toolsets.script_files(p)["host-lib.sh"]
    assert seen
    assert toolsets.plan(["android-sdk"], "apt", "", "amd64").steps[0].env["PREFIX"] == "/opt/android-sdk"
    assert toolsets.needs_licences(["android-sdk"], "conda-macos") == ["android-sdk"]
