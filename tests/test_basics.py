"""Guest definitions, project files, the check bundle, the Windows source filter, the CLI."""

import tarfile
from pathlib import Path

from wjtest import AGENT, RECIPES
from wjtest.checks import bundle
from wjtest.cli import dispatch as cli
from wjtest import config
from wjtest.catalog import guests
from wjtest import project, util
from wjtest.providers import windows


def test_guest_confs_read_like_sh():
    g = guests.load("windows11", config.Layout(Path("/nonexistent")))
    assert g.windows and g["GUEST_MEMORY"] == "8G" and g["GUEST_EVAL_DAYS"] == "90"
    assert g["GUEST_ISO_URL"].startswith("https://go.microsoft.com/fwlink/?linkid=")
    f = guests.load("fedora-gnome", config.Layout(Path("/nonexistent")))
    assert f.os == "linux" and f["GUEST_IMAGE_PATTERN"].startswith("Fedora-Cloud-Base-Generic-45-")


def test_recipes_are_complete():
    for rel in ("docker/common/session.sh", "blueprints/debian-13-xfce/blueprint.toml", "blueprints/debian-13-xfce/desktops/xfce/wm.sh", "cloud-init/base.sh", "setup/linux.sh", "setup/wjtest-session", "blueprints/debian-13/blueprint.toml",
                "blueprints/windows/install/autounattend.xml", "blueprints/windows/install/provision.ps1",
                "blueprints/macos/install/recovery.toml", "blueprints/macos-15/install/setup.toml", "windows/wjtest-desktop.ps1", "windows/wjtest-session.ps1",
                "gnome/wjtest-shell@wheresjames.com/extension.js"):
        assert (RECIPES / rel).is_file(), rel
    assert (AGENT / "image.py").is_file() and (AGENT / "drivers" / "x11.py").is_file()


def test_project_and_bundle(tmp_path):
    root = tmp_path / "proj"
    (root / "t/checks").mkdir(parents=True)
    (root / "t/checks/run.py").write_text("print('hi')\n")
    (root / "t/checks/image.py").write_bytes((AGENT / "image.py").read_bytes())  # same file: allowed
    (root / "wjtest.toml").write_text('[project]\nname = "demo"\n[checks]\ndir = "t/checks"\n'
                                      '[check.linux]\nhost_env = { C9_SECONDS = "60" }\n')
    p = project.find(root / "t")
    assert p.name == "demo" and p.host_env(p.section("check", "linux")) == {"C9_SECONDS": "60"}
    out = bundle.build(p, config.Layout(tmp_path / "home"))
    assert (out / "run.py").exists() and (out / "drivers" / "kwin.py").exists()
    assert out.name == "checks"


def test_expand_leaves_other_braces():
    assert util.expand("if ($x) { exit 1 } {guest}", {"guest": "w11"}) == "if ($x) { exit 1 } w11"


def test_windows_tar_filter(tmp_path):
    src = tmp_path / "src"
    for rel in ("a.txt", "build/x.o", "build-rel/y.o", ".git/HEAD", "sub/__pycache__/m.pyc", "sub/keep.py",
                "tmp/t", "docs/tmp/keep.md"):
        (src / rel).parent.mkdir(parents=True, exist_ok=True)
        (src / rel).write_text("x")
    tgz = tmp_path / "s.tgz"
    with tarfile.open(tgz, "w:gz") as t:
        t.add(src, arcname=".", filter=windows.tar_filter(["/build*/", "/.cache/", "/.git/", "/tmp/",
                                                            "__pycache__/"]))
    with tarfile.open(tgz) as t:
        names = {n.removeprefix("./") for n in t.getnames() if t.getmember(n).isfile()}
    assert names == {"a.txt", "sub/keep.py", "docs/tmp/keep.md"}


def test_cli_help_and_vm_list(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("WJTEST_HOME", str(tmp_path / "home"))
    assert cli.main(["--help"]) == 0
    assert cli.main(["--local", "vm", "list"]) == 0
    out = capsys.readouterr().out
    assert "windows11" in out and "ubuntu-gnome" in out
    assert cli.main(["--local", "vm", "up", "nope"]) == 70


def test_project_output_is_excluded(tmp_path):
    root = tmp_path / "proj"
    root.mkdir()
    (root / "wjtest.toml").write_text('[project]\nname = "demo"\nexclude = ["/build*/"]\n')
    p = project.find(root)
    assert p.output == root / ".wjtest" and "/.wjtest/" in p.exclude


def test_check_takes_one_running_instance(tmp_path, monkeypatch):
    """`wjtest check <ref>`: the checks on one held instance; every target is wjtest test's."""
    from wjtest.cli import dispatch as cli
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "wjtest.toml").write_text('[project]\nname = "demo"\n[targets]\nvms = ["ubuntu-gnome"]\n')
    monkeypatch.chdir(proj)
    import pytest
    for argv in (["check", "a", "b"], ["check", "--all"], ["check"]):
        with pytest.raises(SystemExit):
            cli.main(argv)


def test_a_daemon_that_went_away_is_a_plain_error(tmp_path):
    """A daemon restarted under a running command (wjtest dev reload): a message, not a
    traceback; and `alive()` still just says it isn't running."""
    import pytest
    from wjtest import config, ui
    from wjtest.client import Client, DaemonGone
    c = Client(config.Layout(tmp_path / "h"))
    assert c.alive() is False
    with pytest.raises(ui.Fatal, match="stopped or restarted"):
        c.request("GET", "/jobs/j-1")
    with pytest.raises(DaemonGone):
        list(c.stream("/jobs/j-1/log"))


def test_a_machine_setting_is_set_in_its_file():
    from wjtest.catalog import machines
    d = machines.user_dir()
    d.mkdir(parents=True, exist_ok=True)
    (d / "m.toml").write_text('# mine\nfrom = "debian-13"\ndesktop = "lab"\nmemory = "4G"\n\n[desktops.lab]\ndm = "lightdm"\n')
    machines.set_value("m", "hardware", "compatible")
    text = (d / "m.toml").read_text()
    assert text == '# mine\nfrom = "debian-13"\ndesktop = "lab"\nmemory = "4G"\nhardware = "compatible"\n\n[desktops.lab]\ndm = "lightdm"\n'
    machines.set_value("m", "hardware", "modern")                   # replaced, not added again
    assert (d / "m.toml").read_text().count("hardware") == 1 and 'hardware = "modern"' in (d / "m.toml").read_text()


def test_remote_newer_compares_the_servers_file_with_the_download(tmp_path, monkeypatch):
    """An update downloads its source again only when the server's is newer or another size;
    None when the server can't be asked (the one in downloads is used)."""
    import os
    import urllib.request

    from wjtest import util
    f = tmp_path / "img"
    f.write_bytes(b"x" * 10)
    os.utime(f, (1_790_000_000, 1_790_000_000))   # 2026-09

    class R:
        def __init__(self, headers):
            self.headers = headers

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False
    def serve(headers):
        monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=0: R(headers))
    serve({"Content-Length": "10", "Last-Modified": "Mon, 01 Jan 2024 00:00:00 GMT"})
    assert util.remote_newer("https://e.com/img", f) == ""
    serve({"Content-Length": "10", "Last-Modified": "Fri, 01 Jan 2027 00:00:00 GMT"})
    assert util.remote_newer("https://e.com/img", f).startswith("published 202")
    serve({"Content-Length": "11"})
    assert util.remote_newer("https://e.com/img", f) == "another size"
    serve({})
    assert util.remote_newer("https://e.com/img", f) is None

    def down(req, timeout=0):
        raise OSError("offline")
    monkeypatch.setattr(urllib.request, "urlopen", down)
    assert util.remote_newer("https://e.com/img", f) is None


def test_a_socket_path_too_long_goes_by_a_short_link(tmp_path, monkeypatch):
    """A Unix socket's path is limited (107 bytes): a longer one is reached through a short
    symlink to its directory, the same one each time; a short one is left as it is."""
    import socket

    import shutil
    import tempfile

    from wjtest import util
    run = tempfile.mkdtemp(prefix="r", dir="/tmp")            # a runtime directory as short as a real one
    monkeypatch.setenv("XDG_RUNTIME_DIR", run)
    assert util.short_sock(Path(run) / "a.sock") == str(Path(run) / "a.sock")   # short enough: itself
    deep = tmp_path / ("d" * 60) / ("e" * 60)
    deep.mkdir(parents=True)
    p = util.short_sock(deep / "qmp.sock")
    assert len(p) < 100 and p == util.short_sock(deep / "qmp.sock") and p.endswith("/qmp.sock")
    with socket.socket(socket.AF_UNIX) as srv:                 # made there, found at its real path
        srv.bind(p)
        srv.listen()
        assert (deep / "qmp.sock").exists()
        with socket.socket(socket.AF_UNIX) as c:
            c.connect(util.short_sock(deep / "qmp.sock"))
    assert p.startswith(run)
    # A runtime directory itself too deep: a private one in /tmp instead, still short.
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / ("r" * 90)))
    q = util.short_sock(deep / "vnc.sock")
    assert len(q) < 100 and q.startswith("/tmp/wjtest-")
    shutil.rmtree(run)


def test_a_downloads_format_comes_from_its_first_bytes(tmp_path):
    """The machine tree's tag for a download: QCOW2 for a .img that holds one, ISO for an
    installer, a compressed one by its compression; the extension when the bytes don't say."""
    from wjtest.catalog.disktree import file_format
    (tmp_path / "cloud.img").write_bytes(b"QFI\xfb" + b"\0" * 100)
    iso = bytearray(0x8010)
    iso[0x8001:0x8006] = b"CD001"
    (tmp_path / "x.iso").write_bytes(bytes(iso))
    (tmp_path / "a.qcow2.xz").write_bytes(b"\xfd7zXZ\x00rest")
    (tmp_path / "disk.raw").write_bytes(b"\0" * 10)
    (tmp_path / "mystery").write_bytes(b"hello")
    assert [file_format(tmp_path / n) for n in ("cloud.img", "x.iso", "a.qcow2.xz", "disk.raw", "mystery", "gone.vmdk")] == \
        ["qcow2", "iso", "xz", "raw", "", "vmdk"]


def test_project_txt_is_the_one_version():
    """PROJECT.txt keeps the version: wjtest.__version__ (reports, wjtest --version, the API)
    reads it, and pyproject.toml takes it from there instead of keeping its own."""
    import re
    import tomllib
    from pathlib import Path

    import wjtest

    root = Path(wjtest.__file__).resolve().parents[2]
    want = re.search(r"(?m)^version\s+(\S+)", (root / "PROJECT.txt").read_text()).group(1)
    assert wjtest.__version__ == want
    project = tomllib.loads((root / "pyproject.toml").read_text())["project"]
    assert "version" not in project and "version" in project["dynamic"]


def test_clean_help_shows_help_and_deletes_nothing(tmp_path, monkeypatch):
    """`wjtest clean --help` (or anything unknown) shows help and deletes nothing: an option it
    doesn't know never falls through to deleting the downloads."""
    import pytest
    from wjtest.cli import dispatch as cli, doctor
    called = []
    monkeypatch.setattr(doctor, "clean", lambda layout, everything: called.append(everything))
    for args in (["--help"], ["--bogus"]):
        with pytest.raises(SystemExit):
            cli.main(["clean", *args])
    monkeypatch.setenv("WJTEST_HOME", str(tmp_path))
    assert cli.main(["clean", "--dry-run"]) == 0 and called == []
    cli.main(["clean", "--all"])                                # what it's for still runs
    assert called == [True]


def test_settings_are_read_and_written_as_utf8(tmp_path, monkeypatch):
    """TOML is UTF-8 and wjtest writes it so, whatever the system's code page."""
    from wjtest import config
    monkeypatch.setenv("WJTEST_CONFIG", str(tmp_path))
    (tmp_path / "config.toml").write_bytes("# docs §6\n[node]\nname = \"n\"\n".encode())
    monkeypatch.setattr("locale.getpreferredencoding", lambda do_setlocale=True: "cp1252")
    assert config.settings("node") == {"name": "n"}
    config.set_setting("node", "listen", "0.0.0.0:7311")
    text = (tmp_path / "config.toml").read_bytes().decode("utf-8")      # written back as UTF-8
    assert "§6" in text and 'listen = "0.0.0.0:7311"' in text


def test_pypi_gets_the_readme_with_absolute_links(monkeypatch):
    """hatch_build.py: README.md's links into the repository become GitHub's, at the version's
    tag (images as raw files); links elsewhere, anchors and site paths stay as they are."""
    import re
    from pathlib import Path
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    import hatch_build
    text = ("![shot](docs/images/a.png) [docs](docs/README.md) [here](./docs/runs.md#outputs) [lic](LICENSE)\n"
            "[brew](https://brew.sh) [top](#install) [site](/abs)")
    out = hatch_build.absolute(text, "v1.2.1")
    assert "](https://raw.githubusercontent.com/wheresjames/wjtest/v1.2.1/docs/images/a.png)" in out
    assert "](https://github.com/wheresjames/wjtest/blob/v1.2.1/docs/README.md)" in out
    assert "](https://github.com/wheresjames/wjtest/blob/v1.2.1/docs/runs.md#outputs)" in out
    assert "](https://github.com/wheresjames/wjtest/blob/v1.2.1/LICENSE)" in out
    assert "](https://brew.sh)" in out and "](#install)" in out and "](/abs)" in out
    readme = (Path(__file__).resolve().parents[1] / "README.md").read_text()
    left = re.findall(r"\]\((?![a-zA-Z][a-zA-Z0-9+.-]*:|#)[^)]+\)", hatch_build.absolute(readme, "v1"))
    assert left == []
