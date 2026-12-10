"""The CLI for what the UI does on machine and Docker trees: deleting a version or a layer with
what's on it, Make current, a folder out of a disk, a target's images. These talk to wjtestd;
a stand-in client records what they ask."""

import io
import zipfile

import pytest

from wjtest import config
from wjtest.cli import containercmds
from wjtest import ui
from wjtest.cli import workbench
from wjtest.client import DaemonError


class FakeClient:
    def __init__(self, answers=None, streams=None):
        self.calls = []
        self.answers = answers or {}
        self.streams = streams or {}

    def ensure(self):
        return self

    def request(self, method, path, body=None, timeout=60):
        self.calls.append((method, path, body))
        for (m, prefix), ans in self.answers.items():
            if m == method and path.startswith(prefix):
                if isinstance(ans, Exception):
                    raise ans
                return ans(path) if callable(ans) else ans
        return {}

    def stream(self, path):
        self.calls.append(("STREAM", path, None))
        yield from self.streams[next(p for p in self.streams if path.startswith(p))]


def use(monkeypatch, fake):
    monkeypatch.setattr(workbench, "Client", lambda layout: fake)
    monkeypatch.setattr(containercmds, "Client", lambda layout: fake)


def test_image_rm_and_layer_rm_with_what_is_on_them(monkeypatch, tmp_path):
    fake = FakeClient()
    use(monkeypatch, fake)
    layout = config.Layout(tmp_path)
    assert workbench.image_rm(["debian-xfce", "20261118", "--with"], layout) == 0
    assert workbench.image_rm(["debian-xfce", "20261123"], layout) == 0
    assert workbench.layer(["rm", "debian-xfce", "myapp-0123456789ab", "--with"], layout) == 0
    assert [c[:2] for c in fake.calls] == [
        ("DELETE", "/images/debian-xfce/versions/20261118?with=1"), ("DELETE", "/images/debian-xfce/versions/20261123"),
        ("DELETE", "/layers/debian-xfce/myapp-0123456789ab?with=1")]
    fake.answers[("DELETE", "/images/")] = DaemonError(409, "20261118 is in use: instance default")
    with pytest.raises(ui.Fatal, match="in use"):
        workbench.image_rm(["debian-xfce", "20261118"], layout)


def test_make_current_defaults_to_the_version_before(monkeypatch, tmp_path):
    vms = {"vms": [{"guest": "debian-xfce", "image": "20261124", "usable_versions": ["20261118", "20261123", "20261124"]}]}
    fake = FakeClient({("GET", "/targets"): vms,
                       ("POST", "/images/"): lambda p: {"current": "20261123", "was": "20261124"}})
    use(monkeypatch, fake)
    layout = config.Layout(tmp_path)
    assert workbench.make_current(["debian-xfce"], layout) == 0
    assert fake.calls[-1] == ("POST", "/images/debian-xfce/make-current", {"version": "20261123"})
    assert workbench.make_current(["debian-xfce", "20261118"], layout) == 0
    assert fake.calls[-1][2] == {"version": "20261118"}
    vms["vms"][0]["usable_versions"] = ["20261124"]
    with pytest.raises(ui.Fatal, match="no older finished version"):
        workbench.make_current(["debian-xfce"], layout)
    # A build under way: wjtestd refuses, and says so.
    vms["vms"][0]["usable_versions"] = ["20261118", "20261124"]
    fake.answers[("POST", "/images/")] = DaemonError(409, "debian-xfce is being built (j-1)")
    with pytest.raises(ui.Fatal, match="being built"):
        workbench.make_current(["debian-xfce"], layout)


def test_disk_get_a_folder_as_a_zip_and_a_file_as_it_is(monkeypatch, tmp_path):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("apt/sources.list", "deb x\n")
    entries = {"entries": [{"name": "apt", "kind": "d", "size": 0}, {"name": "hostname", "kind": "f", "size": 7},
                           {"name": "huge", "kind": "f", "size": 100 * 1024 ** 2}]}

    def ls(path):
        if path.endswith("path=%2Fetc"):
            return entries
        raise DaemonError(409, "guestfish ('ls',) failed")     # what a file gives, said or not
    fake = FakeClient({("GET", "/disks/debian-xfce/ls"): ls, ("GET", "/disks/debian-xfce/cat"): b"debian\n"},
                      {"/disks/debian-xfce/zip": [buf.getvalue()[:10], buf.getvalue()[10:]]})
    use(monkeypatch, fake)
    monkeypatch.chdir(tmp_path)
    layout = config.Layout(tmp_path / "home")
    assert workbench.disk(["get", "debian-xfce", "base", "/etc/apt"], layout, False) == 0
    assert zipfile.ZipFile(tmp_path / "apt.zip").read("apt/sources.list") == b"deb x\n"
    assert workbench.disk(["get", "debian-xfce", "base", "/etc/hostname", "-o", str(tmp_path / "h")], layout, False) == 0
    assert (tmp_path / "h").read_bytes() == b"debian\n"
    with pytest.raises(ui.Fatal, match="up to 64 MB"):
        workbench.disk(["get", "debian-xfce", "base", "/etc/huge"], layout, False)
    with pytest.raises(ui.Fatal, match="no /etc/nope"):
        workbench.disk(["get", "debian-xfce", "base", "/etc/nope"], layout, False)
    # A zip the daemon couldn't finish: not left behind as if it were whole.
    fake.streams["/disks/debian-xfce/zip"] = [b"PK\x03\x04 cut short"]
    with pytest.raises(ui.Fatal, match="stopped part way"):
        workbench.disk(["get", "debian-xfce", "base", "/etc/apt", "-o", str(tmp_path / "x.zip")], layout, False)
    assert not (tmp_path / "x.zip").exists() and not (tmp_path / "x.zip.part").exists()


def test_container_tree_make_current_and_rm_image(monkeypatch, capsys):
    tree = {"bases": [{"id": "b" * 12, "current": True, "setups": [{"id": "5" * 12, "current": True, "projects": []}]},
                      {"id": "a" * 12, "current": False, "setups": [{"id": "4" * 12, "current": False, "projects": ["myapp-x"]}]}],
            "unplaced": []}
    fake = FakeClient({("GET", "/containers"): {"targets": [{"target": "i3", "tree": tree}]},
                       ("POST", "/containers/i3/make-current"): {"setup": "4" * 12, "base": "a" * 12, "was": {"setup": "5" * 12}},
                       ("DELETE", "/containers/"): {"removed": ["x"]}})
    use(monkeypatch, fake)
    assert containercmds.run(["tree"], local=False) == 0
    out = capsys.readouterr().out
    assert f"base {'b' * 12}  current" in out and f"setup {'4' * 12}" in out and "project myapp-x" in out
    assert containercmds.run(["make-current", "i3", "4" * 12], local=False) == 0
    assert fake.calls[-1] == ("POST", "/containers/i3/make-current", {"setup": "4" * 12})
    assert containercmds.run(["rm-image", "i3", "a" * 12], local=False) == 0
    assert fake.calls[-1][:2] == ("DELETE", f"/containers/i3/bases/{'a' * 12}")
    assert containercmds.run(["rm-image", "i3", "4" * 12], local=False) == 0
    assert fake.calls[-1][:2] == ("DELETE", f"/containers/i3/setups/{'4' * 12}")
    with pytest.raises(ui.Fatal, match="no image"):
        containercmds.run(["rm-image", "i3", "9" * 12], local=False)
    with pytest.raises(ui.Fatal, match="not built"):
        containercmds.run(["tree", "xfce"], local=False)


def test_a_reader_that_leaves_ends_the_command_quietly(monkeypatch):
    # `wjtest doctor | head`: head exits, the next write fails; no traceback, exit status 1.
    import wjtest.cli as cli
    from wjtest.cli import dispatch

    def broken(argv):
        raise BrokenPipeError
    monkeypatch.setattr(dispatch, "main", broken)
    monkeypatch.setattr("os.dup2", lambda *a: None)          # pytest's own stdout stays
    assert cli.main(["doctor"]) == 1
