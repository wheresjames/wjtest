"""node install on macOS: the plan it shows and the agents it writes (the real run needs root
on a Mac)."""

import plistlib
import subprocess
from pathlib import Path

import pytest

from wjtest.host import hostos
from wjtest.sharing import nodemac
from wjtest import ui
from wjtest.host.services import Launchd


def plan(tmp_path, **kw):
    base = dict(user="wjtest", home=tmp_path / "wjtest", python="/opt/py/bin/python3", listen="0.0.0.0:7311",
                name="mac1", enrol_port=7312, autologin=True, containers=True, colima="/opt/homebrew/bin/colima",
                rosetta=True, firewall_on=True, filevault_on=False, previous_autologin="bob")
    base.update(kw)
    return nodemac.Plan(**base)


def test_the_plan_names_each_change(tmp_path, monkeypatch):
    monkeypatch.setattr(nodemac, "_user", lambda name: False)    # a Mac without the node user yet
    steps = "\n".join(plan(tmp_path).steps())
    assert "WJTEST_HOME" in steps and str(tmp_path / "wjtest" / ".local/share/wjtest") in steps
    assert "colima start --foreground" in steps and "--vz-rosetta" in steps
    assert "automatic login as wjtest (instead of bob)" in steps and "allow /opt/py/bin/python3" in steps
    assert "random password, printed at the end" in steps
    assert "the password given (--password)" in "\n".join(plan(tmp_path, password_given=True).steps())
    monkeypatch.setattr(nodemac, "_user", lambda name: True)
    assert "exists; its password kept when automatic login knows it" in "\n".join(plan(tmp_path).steps())
    steps = "\n".join(plan(tmp_path, filevault_on=True, rosetta=False, firewall_on=False).steps())
    assert "NOT set, FileVault is on" in steps and "native arm64 images only" in steps
    assert "--vz-rosetta" not in steps and "firewall is off" in steps


def test_the_node_users_agents_run_in_its_desktop_session_only(tmp_path):
    p = plan(tmp_path)
    a = Launchd(home=p.home)
    f = a.write("daemon", [p.python, "-m", "wjtest", "daemon", "run"], p.env(), log=p.data / "state" / "wjtestd.log",
                gui_only=True)
    d = plistlib.loads(f.read_bytes())
    assert f == p.home / "Library/LaunchAgents/com.wjtest.wjtestd.plist"
    assert d["LimitLoadToSessionType"] == "Aqua" and d["KeepAlive"] == {"SuccessfulExit": False}
    assert d["EnvironmentVariables"]["WJTEST_HOME"] == str(p.data)
    assert not any(x.startswith(str(Path.home())) for x in d["EnvironmentVariables"]["PATH"].split(":")
                   if x != str(p.home / ".local/bin"))          # nothing from the installing user's home
    c = plistlib.loads(a.write_label("com.wjtest.colima", p.colima_argv(), {}, keep_alive=True, gui_only=True)
                       .read_bytes())
    assert c["KeepAlive"] is True and c["ProgramArguments"][:3] == ["/opt/homebrew/bin/colima", "start", "--foreground"]


def test_kcpassword_is_padded_and_xored():
    k = hostos.kcpassword("abc")
    assert len(k) == 12 and bytes(b ^ hostos.KCPASSWORD_KEY[i % 11] for i, b in enumerate(k))[:4] == b"abc\0"
    assert len(hostos.kcpassword("x" * 12)) == 24              # a full block gets a NUL block after it


def test_kcpassword_decodes_back():
    for pw in ("wjtest", "x" * 12, "cLwWQxq9-jD1d6nLWmnliND5"):
        assert hostos.kcpassword_decode(hostos.kcpassword(pw)) == pw


class FakeMac:
    """dscl, sysadminctl and security as macOS answers them: the password is the user's, a
    secure token makes root's reset refuse (exit 0, a message), an admin's reset works."""

    def __init__(self, password, token=True, admin_password="adminpw"):
        self.password, self.token, self.admin_password, self.calls = password, token, admin_password, []
        self.keychain = password

    def run(self, args, **kw):
        self.calls.append(list(args))
        out, rc = "", 0
        if args[:3] == ["dscl", "/Local/Default", "-authonly"]:
            rc = 0 if args[4] == self.password else 1
        elif "sysadminctl" in args and "-oldPassword" in args:
            # As the user itself: account, keybag and login keychain, from the old password.
            if args[args.index("-oldPassword") + 1] == self.password:
                self.password = args[args.index("-newPassword") + 1]
                self.keychain = self.password
            else:
                out = "Unable to change password: invalid credentials"
        elif "set-keychain-password" in args:
            rc = 0 if args[args.index("-o") + 1] == self.keychain else 1
            if rc == 0:
                self.keychain = args[args.index("-p") + 1]
        elif "unlock-keychain" in args:
            rc = 0 if args[args.index("-p") + 1] == self.keychain else 1
        elif args[0] == "sysadminctl" and "-resetPasswordFor" in args:
            if "-adminUser" in args and args[args.index("-adminPassword") + 1] == self.admin_password:
                self.password = args[args.index("-newPassword") + 1]
            elif self.token and "-adminUser" not in args:
                out = "Operation is not permitted without secure token unlock."
            elif not self.token:
                self.password = args[args.index("-newPassword") + 1]
        return subprocess.CompletedProcess(args, rc, out, "")


@pytest.fixture
def fake_user(tmp_path, monkeypatch):
    home = tmp_path / "wjtest"
    (home / "Library" / "Keychains").mkdir(parents=True)
    (home / "Library" / "Keychains" / "login.keychain-db").write_text("k")

    class Pw:
        pw_dir = str(home)
    monkeypatch.setattr(nodemac.pwd, "getpwnam", lambda u: Pw)
    return home


def test_a_known_old_password_is_changed_by_the_user_itself_keychain_too(fake_user, monkeypatch):
    mac = FakeMac("old")
    monkeypatch.setattr(nodemac.subprocess, "run", mac.run)
    nodemac.set_password("wjtest", "new", "old")
    assert mac.password == "new" and mac.keychain == "new"
    # Through sysadminctl as the user (its keybag too), never dscl -passwd (account only).
    assert any(c[:3] == ["sudo", "-u", "wjtest"] and "-oldPassword" in c for c in mac.calls)
    assert not any(c[:3] == ["dscl", ".", "-passwd"] for c in mac.calls)
    assert (fake_user / "Library" / "Keychains" / "login.keychain-db").exists()     # kept, not set aside


def test_a_secure_token_without_an_admin_stops_with_a_way_out(fake_user, monkeypatch):
    mac = FakeMac("unknown")
    monkeypatch.setattr(nodemac.subprocess, "run", mac.run)
    monkeypatch.delenv("SUDO_USER", raising=False)
    with pytest.raises(ui.Fatal, match="secure token"):
        nodemac.set_password("wjtest", "new", None)
    assert mac.password == "unknown"


def test_a_secure_token_reset_with_the_admins_password_sets_the_keychain_aside(fake_user, monkeypatch):
    mac = FakeMac("unknown")
    monkeypatch.setattr(nodemac.subprocess, "run", mac.run)
    monkeypatch.setenv("SUDO_USER", "bob")
    monkeypatch.setattr(nodemac.sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr("getpass.getpass", lambda prompt: "adminpw")
    nodemac.set_password("wjtest", "new", None)
    assert mac.password == "new"
    kc = fake_user / "Library" / "Keychains"
    assert not (kc / "login.keychain-db").exists() and any(kc.glob("login.keychain-db.before-*"))


def test_a_refused_change_is_noticed_though_sysadminctl_exits_0(fake_user, monkeypatch):
    mac = FakeMac("unknown")
    monkeypatch.setattr(nodemac.subprocess, "run", mac.run)
    monkeypatch.setenv("SUDO_USER", "bob")
    monkeypatch.setattr(nodemac.sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr("getpass.getpass", lambda prompt: "wrong")
    with pytest.raises(ui.Fatal, match="couldn't set"):
        nodemac.set_password("wjtest", "new", None)


def test_password_from_stdin(monkeypatch):
    import io
    monkeypatch.setattr(nodemac.sys, "stdin", io.StringIO("s3cret\n"))
    assert nodemac.read_password("-") == "s3cret"
    assert nodemac.read_password("plain") == "plain" and nodemac.read_password(None) is None


def test_the_plan_for_the_screen(tmp_path, monkeypatch):
    monkeypatch.setattr(nodemac, "_user", lambda name: True)
    steps = "\n".join(plan(tmp_path, screen=True).steps())
    assert "Screen Sharing on, with a VNC password wjtestd holds" in steps and nodemac.PF_ANCHOR in steps
    assert "5900, 3283 in only on loopback" in steps
    steps = "\n".join(plan(tmp_path, screen=True, screen_open=True).steps())
    assert "Screen Sharing on" in steps and nodemac.PF_ANCHOR not in steps
    assert "Screen Sharing" not in "\n".join(plan(tmp_path).steps())
