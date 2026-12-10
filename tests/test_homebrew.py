"""wjtest installed with Homebrew: paths that outlive `brew upgrade`, updates refused, doctor's
view of the install, the tray's Qt."""

import json
import os

import pytest

from wjtest import ui
from wjtest.cli import clientcmds, doctor
from wjtest.host import hostos
from wjtest.sharing import nodeupdate


def cellar(tmp_path, version="1.0.0"):
    """A Homebrew prefix with wjtest's version folder and the opt link to it."""
    prefix = tmp_path / "homebrew"
    keg = prefix / "Cellar" / "wjtest" / version
    py = keg / "libexec" / "bin" / "python"
    py.parent.mkdir(parents=True)
    py.write_text("")
    (prefix / "opt").mkdir()
    (prefix / "opt" / "wjtest").symlink_to(keg)
    pkg = keg / "libexec" / "lib" / "python3.13" / "site-packages" / "wjtest"
    pkg.mkdir(parents=True)
    return prefix, py, pkg


def test_an_agent_gets_the_opt_path_that_survives_an_upgrade(tmp_path):
    prefix, py, _ = cellar(tmp_path)
    assert hostos.stable_python(str(py)) == str(prefix / "opt" / "wjtest" / "libexec" / "bin" / "python")


def test_other_installs_keep_their_interpreter(tmp_path):
    assert hostos.stable_python("/home/u/.local/share/uv/tools/wjtest/bin/python") == \
        "/home/u/.local/share/uv/tools/wjtest/bin/python"
    # A Cellar path without the opt link (unlinked keg): left as it is.
    keg = tmp_path / "hb" / "Cellar" / "wjtest" / "1.0.0" / "libexec" / "bin" / "python"
    assert hostos.stable_python(str(keg)) == str(keg)
    # Another formula's Python isn't wjtest's.
    assert hostos.stable_python("/opt/homebrew/Cellar/python@3.13/3.13.1/bin/python3.13") == \
        "/opt/homebrew/Cellar/python@3.13/3.13.1/bin/python3.13"


def test_a_homebrew_install_is_recognised_by_its_package(tmp_path):
    prefix, _, pkg = cellar(tmp_path)
    assert hostos.brew_wjtest(pkg) == str(prefix)
    assert hostos.brew_wjtest(tmp_path / "src" / "wjtest") is None


def test_a_homebrew_install_is_not_updated_from_another_computer(tmp_path):
    _, _, pkg = cellar(tmp_path)
    assert "brew upgrade wjtest" in nodeupdate.brew_refusal(pkg)
    with pytest.raises(nodeupdate.UpdateError, match="brew upgrade wjtest"):
        nodeupdate.stage(None, tmp_path / "payload.tar.gz", pkg)
    assert nodeupdate.brew_refusal(tmp_path / "src" / "wjtest") is None


def test_the_daemon_says_when_the_firewall_allows_an_old_python(tmp_path):
    pytest.importorskip("pwd")
    from wjtest.sharing import nodemac
    rec = tmp_path / "node-install.json"
    py = tmp_path / "python3.13"
    py.write_text("")
    rec.write_text(json.dumps({"firewall": str(py)}))
    assert nodemac.firewall_note(rec, str(py)) is None
    new = tmp_path / "python3.14"
    new.write_text("")
    note = nodemac.firewall_note(rec, str(new))
    assert "sudo wjtest node install" in note and str(py) in note
    rec.write_text(json.dumps({"firewall": None}))
    assert nodemac.firewall_note(rec, str(new)) is None


def test_doctor_names_how_wjtest_was_installed(tmp_path):
    _, _, pkg = cellar(tmp_path)
    assert doctor.install_kind(pkg) == ("with Homebrew", "brew upgrade wjtest")
    repo = tmp_path / "checkout"
    (repo / "src" / "wjtest").mkdir(parents=True)
    (repo / "pyproject.toml").write_text("")
    (repo / "PROJECT.txt").write_text("")
    assert doctor.install_kind(repo / "src" / "wjtest")[0].startswith("from the checkout")
    uvpkg = tmp_path / ".local" / "share" / "uv" / "tools" / "wjtest" / "lib" / "python3.12" / "site-packages" / "wjtest"
    assert "uv tool" in doctor.install_kind(uvpkg)[0]
    assert doctor.install_kind(tmp_path / "venv" / "lib" / "wjtest")[0].startswith("with pip")


def test_doctor_counts_each_wjtest_command_once(tmp_path, monkeypatch):
    a, b, c = (tmp_path / x for x in "abc")
    for d in (a, b, c):
        d.mkdir()
    real = a / "wjtest"
    real.write_text("#!/bin/sh\n")
    real.chmod(0o755)
    (b / "wjtest").symlink_to(real)            # the same command twice
    other = c / "wjtest"
    other.write_text("#!/bin/sh\n")
    other.chmod(0o755)
    monkeypatch.setenv("PATH", os.pathsep.join(map(str, (a, b, c))))
    assert doctor.commands_on_path() == [str(real), str(other)]


def test_doctor_on_homebrews_wjtest_doesnt_ask_to_install_what_the_formula_brought(monkeypatch, capsys):
    monkeypatch.setattr(hostos, "MACOS", True)
    monkeypatch.setattr(hostos, "brew_wjtest", lambda *a: "/opt/homebrew")
    monkeypatch.setattr(doctor.util, "have", lambda t: True)
    doctor.finish(False, ["qemu", "colima docker"])
    out = capsys.readouterr()
    text = out.out + out.err
    assert "came with wjtest's formula" in text and "brew shellenv" in text
    assert "brew install colima docker" in text
    assert "brew install qemu" not in text


def test_tray_install_takes_only_qt():
    assert clientcmds.qt_option(["install", "--qt"], "tray") is True
    assert clientcmds.qt_option(["install"], "tray") is False
    assert clientcmds.qt_option(["uninstall"], "tray") is False
    with pytest.raises(ui.Fatal):
        clientcmds.qt_option(["install", "--pip"], "tray")
    with pytest.raises(ui.Fatal):
        clientcmds.qt_option(["uninstall", "--qt"], "widget")


def test_qt_put_in_homebrews_wjtest_is_remembered_for_the_formula(tmp_path, monkeypatch):
    prefix, _, _ = cellar(tmp_path)
    monkeypatch.setattr(hostos, "brew_wjtest", lambda *a: str(prefix))
    monkeypatch.setattr(clientcmds, "in_venv", lambda: True)
    monkeypatch.setattr(clientcmds.shutil, "which", lambda n: "/usr/bin/uv" if n == "uv" else None)
    ran = []
    monkeypatch.setattr(clientcmds.subprocess, "run",
                        lambda cmd, **kw: ran.append(cmd) or type("R", (), {"returncode": 0})())
    clientcmds.install_qt()
    assert ran[0][:4] == ["uv", "pip", "install", "--quiet"] and ran[0][-1] == "PySide6-Essentials"
    assert (prefix / "var" / "wjtest" / "tray-qt").read_text().strip() == "PySide6-Essentials"
