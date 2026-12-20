"""`wjtest node install|uninstall` on macOS.

A Mac node runs in a desktop session of its own: a standard user `wjtest` that logs in
automatically, with wjtestd and Colima as that user's launchd agents. Virtualization (later
macOS guests), Colima and the window server all want a logged-in session, and a test node
needs an always-on desktop anyway. Besides the user:

    ~wjtest/.local/share/wjtest            WJTEST_HOME (0700)
    ~wjtest/.config/wjtest/config.toml     [node] listen, name, enrol port
    ~wjtest/Library/LaunchAgents/          com.wjtest.wjtestd, com.wjtest.colima (GUI session only)
    automatic login as wjtest              /etc/kcpassword and loginwindow's autoLoginUser
    no sleep                               pmset: sleep, display sleep, disk sleep, standby, Power Nap off
    the display awake                      wjtestd holds caffeinate -d while it runs (keep_awake)
    the application firewall               the daemon's Python allowed in, when the firewall is on

What it did is recorded in ~wjtest/.config/wjtest/node-install.json, so `node uninstall`
undoes exactly that (the user and its data stay unless --purge).
"""

from __future__ import annotations

import argparse
import json
import os
import pwd
import secrets
import shlex
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

from .. import config
from ..host import hostos
from . import identity
from .. import ui
from ..host.services import Launchd

NODE_USER = "wjtest"
KICKSTART = "/System/Library/CoreServices/RemoteManagement/ARDAgent.app/Contents/Resources/kickstart"
SCREEN_GROUP = "com.apple.access_screensharing"
PF_ANCHOR = "com.apple/250.wjtest"
PF_RULES = Path("/etc/wjtest/pf.rules")
PF_DAEMON = Path("/Library/LaunchDaemons/com.wjtest.pf.plist")
# Watching a macOS VM on Apple's NAT (netwatch.py HostCapture): a root-owned helper that captures
# one VM's packets on its bridge, run by the node's user through sudo (recipes/macos/wjtest-netcap).
NETCAP = Path("/usr/local/libexec/wjtest-netcap")
NETCAP_SUDOERS = Path("/etc/sudoers.d/wjtest-netcap")
SCREEN_PORTS = (5900, 3283)          # Screen Sharing (VNC), Apple Remote Desktop
FIREWALL = "/usr/libexec/ApplicationFirewall/socketfilterfw"
LOGINWINDOW = "/Library/Preferences/com.apple.loginwindow"
COLIMA_ARGS = ["--cpu", "4", "--memory", "8", "--disk", "100", "--vm-type", "vz", "--mount-type", "virtiofs"]


@dataclass
class Plan:
    """What node install does on this Mac: computed first (shown by --print), then done."""
    user: str
    home: Path
    python: str
    listen: str
    name: str
    enrol_port: int
    autologin: bool
    containers: bool
    colima: str | None
    rosetta: bool
    firewall_on: bool
    filevault_on: bool
    previous_autologin: str
    extra: list[str] = field(default_factory=list)
    password_given: bool = False             # --password
    screen: bool = False                     # --screen: the node's screen in the UI
    screen_open: bool = False                # --screen-open: no pf rule (Screen Sharing stays reachable)

    @property
    def data(self) -> Path:
        return self.home / ".local" / "share" / "wjtest"

    @property
    def config_dir(self) -> Path:
        return self.home / ".config" / "wjtest"

    @property
    def agents(self) -> Path:
        return self.home / "Library" / "LaunchAgents"

    def env(self) -> dict[str, str]:
        return {"WJTEST_HOME": str(self.data), "XDG_CONFIG_HOME": str(self.home / ".config"), "HOME": str(self.home)}

    def colima_argv(self) -> list[str]:
        return [self.colima or "colima", "start", "--foreground", *COLIMA_ARGS,
                *(["--vz-rosetta"] if self.rosetta else [])]

    def steps(self) -> list[str]:
        exists = _user(self.user)
        if self.password_given:
            pw = "the password given (--password)"
        elif exists:
            pw = "its password kept when automatic login knows it, else a new random one, printed at the end"
        else:
            pw = "a random password, printed at the end (--password sets one)"
        out = [f"user {self.user} (standard, home {self.home})" + (" — exists" if exists else "") + f"; {pw}",
               f"{self.data} (0700) as WJTEST_HOME",
               f"{self.config_dir / 'config.toml'} (listen = {self.listen}, unless it exists)",
               f"{self.agents / 'com.wjtest.wjtestd.plist'}: {self.python} -m wjtest daemon run, in {self.user}'s "
               "desktop session"]
        if self.containers:
            out.append(f"{self.agents / 'com.wjtest.colima.plist'}: {' '.join(self.colima_argv())}"
                       + ("" if self.rosetta else " (no Rosetta 2: native arm64 images only)"))
        if self.autologin and self.filevault_on:
            out.append("automatic login: NOT set, FileVault is on (it allows no automatic login); "
                       f"log in as {self.user} after each restart, or turn FileVault off")
        elif self.autologin:
            out.append(f"automatic login as {self.user}" +
                       (f" (instead of {self.previous_autologin})" if self.previous_autologin and
                        self.previous_autologin != self.user else ""))
        out.append(f"{self.user}'s session: no screen lock (its screen saver and display sleep ask no password)")
        out.append("pmset: no sleep, no display sleep, no disk sleep, no standby, no Power Nap; restart after a power failure "
                   "where the Mac supports it")
        out.append(f"{NETCAP} (root's) and {NETCAP_SUDOERS}: {self.user} may run it without a password, to "
                   "capture one macOS VM's packets on its NAT bridge into its own files (the Network tab)")
        out.append(f"the application firewall: allow {self.python}" if self.firewall_on
                   else "the application firewall is off: nothing to allow")
        if self.screen:
            out.append("the screen in the UI: Screen Sharing on, with a VNC password wjtestd holds; "
                       f"{self.user} may use it" + ("" if self.screen_open else
                       f"; a pf rule ({PF_ANCHOR}, loaded at boot by {PF_DAEMON}) lets "
                       f"{', '.join(map(str, SCREEN_PORTS))} in only on loopback: wjtestd's relay is the way in"))
        return out


def make_plan(a: argparse.Namespace) -> Plan:
    home = Path(f"/Users/{NODE_USER}")
    if _user(NODE_USER):
        home = Path(pwd.getpwnam(NODE_USER).pw_dir)
    colima = shutil.which("colima") or (os.path.join(hostos.brew_prefix() or "/opt/homebrew", "bin", "colima"))
    fw = subprocess.run([FIREWALL, "--getglobalstate"], capture_output=True, text=True).stdout if \
        os.path.exists(FIREWALL) else ""
    fv = subprocess.run(["fdesetup", "status"], capture_output=True, text=True).stdout if shutil.which("fdesetup") \
        else ""
    prev = subprocess.run(["defaults", "read", LOGINWINDOW, "autoLoginUser"], capture_output=True,
                          text=True).stdout.strip() if shutil.which("defaults") else ""
    return Plan(user=NODE_USER, home=home, python=hostos.stable_python(), listen=a.listen, name=a.name,
                enrol_port=a.enrol_port, autologin=not a.no_autologin, containers=not a.no_containers,
                colima=colima if os.path.exists(colima) else None, rosetta=rosetta_installed(),
                firewall_on="enabled" in fw, filevault_on="FileVault is On" in fv, previous_autologin=prev,
                extra=a.set, password_given=a.password is not None, screen=bool(getattr(a, "screen", False)),
                screen_open=bool(getattr(a, "screen_open", False)))


def install(a: argparse.Namespace) -> int:
    from ..cli.nodecmds import config_text
    plan = make_plan(a)
    if a.print:
        ui.log("wjtest node install would set up:")
        for s in plan.steps():
            print(f"  {s}")
        return 0
    if os.geteuid() != 0:
        ui.die("node install sets up a user and its services: run it as root (sudo wjtest node install), "
               "or --print to see what it does")
    if plan.containers and not plan.colima:
        ui.die("no colima: brew install colima docker (or --no-containers for a node without container targets)")
    given = read_password(a.password)
    old_rec = _read_record(plan.home / ".config" / "wjtest" / "node-install.json")
    record: dict = {"user": plan.user, "created_user": bool(old_rec.get("created_user")),
                    # Installed again: the auto-login user from before the first install, not wjtest itself.
                    "previous_autologin": old_rec.get("previous_autologin", plan.previous_autologin)
                    if plan.previous_autologin == plan.user else plan.previous_autologin,
                    "autologin": False, "agents": [], "firewall": None, "time": time.time()}
    if old_rec.get("screen") and not plan.screen:
        record["screen"] = old_rec["screen"]               # set up by an earlier --screen: still there
    generated = False
    if not _user(plan.user):
        password = given or secrets.token_urlsafe(18)
        generated = given is None
        subprocess.run(["sysadminctl", "-addUser", plan.user, "-fullName", "wjtest node", "-password", password,
                        "-home", str(plan.home), "-shell", "/bin/zsh"], check=True, capture_output=True)
        subprocess.run(["createhomedir", "-c", "-u", plan.user], capture_output=True)
        if not check_password(plan.user, password):
            ui.die(f"created {plan.user}, but its password doesn't work (sysadminctl: a password policy?)")
        record["created_user"] = True
        ui.log(f"created the user {plan.user}")
    else:
        known = autologin_password(plan.user)          # what automatic login has, when it still works
        if given is not None:
            if given != known and not check_password(plan.user, given):
                set_password(plan.user, given, known)
                ui.log(f"set {plan.user}'s password")
            password = given
        elif known is not None or not plan.autologin or plan.filevault_on:
            password = known                           # kept (or not needed: no automatic login)
        else:
            password = secrets.token_urlsafe(18)       # nobody knows it: a new one, printed at the end
            set_password(plan.user, password, None)
            generated = True
    pw = pwd.getpwnam(plan.user)

    def own(p: Path) -> None:
        os.chown(p, pw.pw_uid, pw.pw_gid)

    for d in (plan.data, plan.config_dir, plan.agents):
        d.mkdir(parents=True, exist_ok=True)
        for x in [d, *d.parents]:
            if x == plan.home or plan.home not in x.parents:
                break
            own(x)
    record["netcap"] = install_netcap(plan.user)
    os.chmod(plan.data, 0o700)
    cfg = plan.config_dir / "config.toml"
    if not cfg.exists():
        cfg.write_text(config_text(plan.listen, plan.name, plan.enrol_port, "".join(f"{kv}\n" for kv in plan.extra)))
        own(cfg)
        ui.log(f"wrote {cfg}")
    else:
        ui.log(f"kept {cfg} (check its listen setting)")

    # The node user must be able to run this wjtest (it may live in someone's home).
    probe = subprocess.run(["sudo", "-u", plan.user, "-H", plan.python, "-c", "import wjtest, aiohttp, cryptography"],
                           capture_output=True, text=True)
    if probe.returncode != 0:
        ui.die(f"the {plan.user} user can't run {plan.python} with wjtest ({probe.stderr.strip()[-200:]}). Install "
               "wjtest where every user can read it (e.g. /usr/local/wjtest: uv venv there, uv pip install wjtest), "
               "then run that one's `wjtest node install`")

    agents = Launchd(home=plan.home)
    env = plan.env()
    f = agents.write("daemon", [plan.python, "-m", "wjtest", "daemon", "run"], env, log=plan.data / "state" / "wjtestd.log",
                     gui_only=True)
    (plan.data / "state").mkdir(parents=True, exist_ok=True)
    own(plan.data / "state")
    own(f)
    record["agents"].append(str(f))
    if plan.containers:
        f = agents.write_label("com.wjtest.colima", plan.colima_argv(), {"HOME": str(plan.home)},
                               log=plan.data / "state" / "colima.log", keep_alive=True, gui_only=True)
        own(f)
        record["agents"].append(str(f))
    ui.log(f"wjtestd{' and Colima' if plan.containers else ''}: launchd agents of {plan.user}, started at its login")

    if plan.autologin and not plan.filevault_on and password is not None:
        kc = Path("/etc/kcpassword")
        # Root's alone from its first byte (it holds the password, barely obscured): a file
        # written first and chmod'ed after is readable by everyone in between.
        kc.unlink(missing_ok=True)
        fd = os.open(kc, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(hostos.kcpassword(password))
        os.chmod(kc, 0o600)
        os.chown(kc, 0, 0)
        subprocess.run(["defaults", "write", LOGINWINDOW, "autoLoginUser", plan.user], check=True)
        record["autologin"] = True
        ui.log(f"automatic login as {plan.user}")
    elif plan.autologin:
        ui.warn(f"FileVault is on: no automatic login. Log in as {plan.user} after each restart to start the node")

    # No screen lock in the node user's session: a locked desktop stops checks that look at it,
    # and the Screen page would show a password prompt. (Its own setting, given its password.)
    if password is not None:
        subprocess.run(["sudo", "-u", plan.user, "-H", "sysadminctl", "-screenLock", "off", "-password", password],
                           capture_output=True, text=True)
        st = subprocess.run(["sudo", "-u", plan.user, "-H", "sysadminctl", "-screenLock", "status"],
                            capture_output=True, text=True)
        if "off" in (st.stdout + st.stderr).lower():
            ui.log(f"{plan.user}'s session doesn't lock (screen saver or display sleep ask no password)")
        else:
            # macOS keeps it in the user's keybag, reachable only inside its unlocked session (not
            # from here): once, by hand.
            ui.warn(f"{plan.user}'s screen still locks (macOS allows changing that only inside its unlocked "
                    f"session): once, in that session (the UI's Screen page, or at the Mac), System Settings › "
                    "Lock Screen › \"Require password after screen saver begins or display is turned off\": Never")

    # displaysleep too: a sleeping display locks the session (unless the setting above took),
    # and a locked session stops macOS VMs saving and resuming their states.
    subprocess.run(["pmset", "-a", "sleep", "0", "displaysleep", "0", "disksleep", "0", "standby", "0", "powernap", "0"],
                   capture_output=True)
    if "autorestart" in subprocess.run(["pmset", "-g", "cap"], capture_output=True, text=True).stdout:
        subprocess.run(["pmset", "-a", "autorestart", "1"], capture_output=True)
    ui.log("pmset: the Mac doesn't sleep")

    if plan.screen:
        record["screen"] = setup_screen(plan, own, getattr(a, "screen_password", None))

    if plan.firewall_on:
        real = os.path.realpath(plan.python)
        old = old_rec.get("firewall")
        if old and old != real:             # the Python before (Homebrew upgraded it, say)
            subprocess.run([FIREWALL, "--remove", old], capture_output=True)
        subprocess.run([FIREWALL, "--add", real], capture_output=True)
        subprocess.run([FIREWALL, "--unblockapp", real], capture_output=True)
        record["firewall"] = real
        ui.log(f"the application firewall lets {real} accept connections")

    rec = plan.config_dir / "node-install.json"
    rec.write_text(json.dumps(record, indent=2) + "\n")
    own(rec)
    admin = (f"sudo -u {plan.user} -H env WJTEST_HOME={shlex.quote(str(plan.data))} "
             f"XDG_CONFIG_HOME={shlex.quote(str(plan.home / '.config'))} {shlex.quote(plan.python)} -m wjtest")
    # Nothing paired with control yet: the first computer to control it pairs from its own
    # machine, and is allowed here.
    first_admin = not has_admin(plan.data)
    port = identity.split_address(plan.listen)[1]
    if old_rec:                                       # installed again: the node runs already
        ui.log(f"already a node: its wjtestd takes new settings when restarted (sudo launchctl kickstart -k "
               f"gui/{pw.pw_uid}/com.wjtest.wjtestd); a restart of the Mac does it too")
    else:
        ui.log(f"restart the Mac to start the node (sudo shutdown -r now): it logs in as {plan.user}, and wjtestd "
               f"listens on {plan.listen} (port {port}, and {plan.enrol_port} for pairing)")
    host = hostos.host_name()
    if first_admin:
        ui.log("then pair the computer that will control it: make this Mac visible, then on that computer Lab › "
               f"Add a computer ({host}), or `wjtest pair {host}`; and here, after checking the 6-digit code matches:")
        print(f"  {admin} share visible                # found by scans, requests to pair taken, for 10 minutes")
        print(f"  {admin} paired                       # requests waiting, with their codes")
        print(f"  {admin} paired allow <id> --control")
    ui.log("on this machine (or from a computer with control, this node's card in its Lab):")
    print(f"  {admin} paired                       # paired computers, and requests to allow")
    print(f"  {admin} paired code                  # or a one-time pairing code")
    print(f"  {admin} doctor                       # includes the network exposure check")
    if generated:
        ui.log(f"{plan.user}'s password, for logging in at the screen or over Screen Sharing (shown only now; "
               f"--password sets a custom one): {password}")
    return 0


# ---- the node user's password ----------------------------------------------------------------

def has_admin(data: Path) -> bool:
    """A computer with control is paired already (paired.json)."""
    st = data / "state"
    try:
        return any(c.get("control") for c in json.loads((st / "paired.json").read_text()).get("computers", {}).values())
    except (OSError, ValueError):
        return False


def read_password(arg: str | None) -> str | None:
    """--password: the value, or with "-" one line from stdin (kept out of the process list)."""
    if arg != "-":
        if arg == "":
            ui.die("--password: empty")
        return arg
    line = sys.stdin.readline().rstrip("\n")
    if not line:
        ui.die("--password -: no password on stdin")
    return line


def check_password(user: str, password: str) -> bool:
    return subprocess.run(["dscl", "/Local/Default", "-authonly", user, password], capture_output=True).returncode == 0


def autologin_password(user: str) -> str | None:
    """The password automatic login has for the user (/etc/kcpassword), when it still works."""
    cur = subprocess.run(["defaults", "read", LOGINWINDOW, "autoLoginUser"], capture_output=True,
                         text=True).stdout.strip()
    if cur != user:
        return None
    try:
        p = hostos.kcpassword_decode(Path("/etc/kcpassword").read_bytes())
    except OSError:
        return None
    return p if p and check_password(user, p) else None


def set_password(user: str, new: str, old: str | None) -> None:
    """Changes the user's password, and its login keychain's with it.

    With the old one known, the user changes it itself, through sysadminctl: that's the way
    that changes its keybag's password too. `dscl -passwd` changes the account's and leaves the
    keybag on the old one; automatic login then never unlocks it, and what needs it fails
    (Virtualization can't use its keys: macOS VMs don't start after a restart, nor save their
    state). Without it, root resets it; macOS refuses that
    for a user with a secure token unless an admin authorises it, so then this asks for the
    invoking admin's password. sysadminctl exits 0 even when it refuses: the result is checked
    by logging in with the new password."""
    keychain = Path(pwd.getpwnam(user).pw_dir) / "Library" / "Keychains" / "login.keychain-db"
    if old is not None:
        subprocess.run(["sudo", "-u", user, "-H", "sysadminctl", "-oldPassword", old, "-newPassword", new],
                       capture_output=True, text=True)
    else:
        r = subprocess.run(["sysadminctl", "-resetPasswordFor", user, "-newPassword", new],
                           capture_output=True, text=True)
        if not check_password(user, new) and "secure token" in (r.stdout + r.stderr).lower():
            admin = os.environ.get("SUDO_USER") or ""
            if not admin or admin == "root" or not sys.stdin.isatty():
                ui.die(f"{user} holds a secure token: changing its password needs an admin's. Run node install "
                       "with sudo from an admin's terminal (it asks for that admin's password), or give "
                       f"{user}'s current password with --password")
            import getpass
            ap = getpass.getpass(f"{admin}'s password (to change {user}'s, which holds a secure token): ")
            subprocess.run(["sysadminctl", "-adminUser", admin, "-adminPassword", ap, "-resetPasswordFor", user,
                            "-newPassword", new], capture_output=True, text=True)
    if not check_password(user, new):
        ui.die(f"couldn't set {user}'s password (check with: dscl /Local/Default -authonly {user} <password>)")
    if not keychain.exists():
        return
    if old is not None:
        r = subprocess.run(["sudo", "-u", user, "-H", "security", "set-keychain-password", "-o", old, "-p", new,
                            str(keychain)], capture_output=True)
        if r.returncode == 0:
            return
        # sysadminctl changes the login keychain's itself: already the new one.
        r = subprocess.run(["sudo", "-u", user, "-H", "security", "unlock-keychain", "-p", new, str(keychain)],
                           capture_output=True)
        if r.returncode == 0:
            return
    # Its old password unknown (or not the keychain's): set the keychain aside; macOS makes a new one at
    # login instead of asking for the old password in a dialog nobody answers.
    aside = keychain.with_name(f"login.keychain-db.before-{time.strftime('%Y%m%d-%H%M%S')}")
    keychain.rename(aside)
    ui.log(f"{user}'s login keychain was set aside ({aside.name}): a new one is made at its next login")


def firewall_note(record: Path | None = None, python: str | None = None) -> str | None:
    """At a node daemon's start: when node install let this daemon's Python through the
    application firewall and that Python is another file now (Homebrew upgraded python@3.x or
    wjtest), why remote computers may not reach it and what fixes it. None when all is well."""
    if not hostos.MACOS and record is None:
        return None
    rec = _read_record(record or config.config_dir() / "node-install.json")
    allowed = rec.get("firewall")
    if not allowed:
        return None
    real = os.path.realpath(python or sys.executable)
    if real == allowed:
        return None
    return (f"the application firewall lets {allowed} accept connections, but this daemon runs {real} "
            "(an upgrade changed it): other computers may not reach it. Run `sudo wjtest node install` "
            "again (it keeps the settings) to allow the new one")


def keep_awake(record: Path | None = None) -> str | None:
    """At a node daemon's start: its display kept awake while the daemon runs (caffeinate -d,
    an assertion that ends with this process; no root needed). An idle display sleeps, and
    sleeping locks the session's screen unless that user's own "Require password" setting says
    Never, which macOS lets only that unlocked session change. While it's locked the user's
    keybag is too, and macOS VMs can't save or resume their states (providers/vz.py). Only
    for a node install's user, never on someone's own Mac. A note to print, or None."""
    if not hostos.MACOS and record is None:
        return None
    if not _read_record(record or config.config_dir() / "node-install.json"):
        return None
    try:
        subprocess.Popen(["caffeinate", "-d", "-w", str(os.getpid())], stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    except OSError as e:
        return f"could not keep the display awake (caffeinate: {e}): an idle display may lock the screen"
    if hostos.session_locked():
        return ("this session's screen is locked: macOS VMs boot rather than resume from saved states until "
                "it's unlocked (once, at the Mac or the UI's Screen page); from now on the display stays awake")
    return None


def _read_record(f: Path) -> dict:
    try:
        return json.loads(f.read_text())
    except (OSError, ValueError):
        return {}


def setup_screen(plan: Plan, own, password: str | None) -> dict:
    """--screen: Screen Sharing on with a VNC password (VNC uses 8 characters), wjtestd given it,
    the node user allowed in, and (unless --screen-open) a pf rule that keeps it local."""
    from ..daemon import hostscreen
    rec: dict = {"vnc_password": True, "group": False, "pf": False}
    subprocess.run(["launchctl", "enable", "system/com.apple.screensharing"], capture_output=True)
    subprocess.run(["launchctl", "bootstrap", "system", "/System/Library/LaunchDaemons/com.apple.screensharing.plist"],
                   capture_output=True)                  # already loaded: fine
    password = (password or secrets.token_urlsafe(6))[:8]
    r = subprocess.run([KICKSTART, "-configure", "-clientopts", "-setvnclegacy", "-vnclegacy", "yes",
                        "-setvncpw", "-vncpw", password], capture_output=True, text=True)
    if r.returncode != 0:
        ui.die(f"couldn't set Screen Sharing's VNC password ({(r.stderr or r.stdout).strip()[-200:]})")
    # wjtestd's copy, in the node user's WJTEST_HOME (its own, 0600).
    layout = config.Layout(plan.data)
    hostscreen.set_password(layout, password)
    own(hostscreen.password_file(layout))
    own(hostscreen.password_file(layout).parent)
    if subprocess.run(["dseditgroup", "-o", "checkmember", "-m", plan.user, SCREEN_GROUP],
                      capture_output=True).returncode != 0:
        subprocess.run(["dseditgroup", "-o", "edit", "-a", plan.user, "-t", "user", SCREEN_GROUP], capture_output=True)
        rec["group"] = True
    ui.log(f"Screen Sharing: on, with a VNC password wjtestd holds; {plan.user} may use it")
    if plan.screen_open:
        ui.warn("--screen-open: Screen Sharing stays reachable from the network (doctor flags port 5900)")
        return rec
    ports = " ".join(map(str, SCREEN_PORTS))
    PF_RULES.parent.mkdir(parents=True, exist_ok=True)
    PF_RULES.write_text(f"""# wjtest node (node install --screen): Screen Sharing and Apple Remote Desktop only from this
# Mac itself; wjtestd relays the screen to the UI's Screen page.
pass in quick on lo0 proto tcp to any port {{ {ports} }}
block drop in quick proto {{ tcp udp }} to any port {{ {ports} }}
""")
    import plistlib
    with open(PF_DAEMON, "wb") as f:
        plistlib.dump({"Label": "com.wjtest.pf", "RunAtLoad": True,
                       "ProgramArguments": ["/sbin/pfctl", "-E", "-a", PF_ANCHOR, "-f", str(PF_RULES)]}, f)
    os.chmod(PF_DAEMON, 0o644)
    subprocess.run(["launchctl", "bootout", "system/com.wjtest.pf"], capture_output=True)
    subprocess.run(["launchctl", "bootstrap", "system", str(PF_DAEMON)], capture_output=True)
    time.sleep(1)
    rules = subprocess.run(["pfctl", "-a", PF_ANCHOR, "-sr"], capture_output=True, text=True).stdout
    if "block drop in quick" not in rules:
        ui.warn(f"the pf rule didn't load (pfctl -a {PF_ANCHOR} -sr shows nothing): Screen Sharing is still "
                "reachable from the network")
    else:
        rec["pf"] = True
        ui.log(f"pf: ports {ports} only on loopback ({PF_ANCHOR}, at boot too): the Screen page is the way in")
    return rec


def install_netcap(user: str) -> bool:
    """The helper that captures a macOS VM's packets on Apple's NAT (wjtest-netcap): root's, in a
    directory only root writes, with a sudoers rule for exactly it (checked with visudo first)."""
    from .. import RECIPES
    NETCAP.parent.mkdir(parents=True, exist_ok=True)
    tmp = NETCAP.with_name(NETCAP.name + ".new")
    shutil.copy(RECIPES / "macos" / "wjtest-netcap", tmp)
    os.chown(tmp, 0, 0)
    os.chmod(tmp, 0o755)
    tmp.replace(NETCAP)
    rule = NETCAP_SUDOERS.with_name(".wjtest-netcap.new")
    rule.write_text(f"# wjtest node install: {user} captures its macOS VMs' packets (netwatch.py)\n"
                    f"{user} ALL=(root) NOPASSWD: {NETCAP}\n")
    os.chmod(rule, 0o440)
    if subprocess.run(["visudo", "-c", "-f", str(rule)], capture_output=True).returncode != 0:
        rule.unlink(missing_ok=True)
        ui.warn("the sudoers rule for wjtest-netcap didn't check out: macOS VMs on NAT won't be watched")
        return False
    rule.replace(NETCAP_SUDOERS)
    ui.log(f"{NETCAP}: {user} may capture its macOS VMs' packets on their NAT bridge (the Network tab)")
    return True


def remove_netcap() -> None:
    for p in (NETCAP_SUDOERS, NETCAP):
        p.unlink(missing_ok=True)


def remove_screen(rec: dict, user: str) -> None:
    if rec.get("pf") or PF_DAEMON.exists():
        subprocess.run(["launchctl", "bootout", "system/com.wjtest.pf"], capture_output=True)
        subprocess.run(["pfctl", "-a", PF_ANCHOR, "-F", "all"], capture_output=True)
        PF_DAEMON.unlink(missing_ok=True)
        PF_RULES.unlink(missing_ok=True)
        ui.log("removed the pf rule: Screen Sharing is reachable from the network again (if it's on)")
    if rec.get("group"):
        subprocess.run(["dseditgroup", "-o", "edit", "-d", user, "-t", "user", SCREEN_GROUP], capture_output=True)
    if rec.get("vnc_password"):
        subprocess.run([KICKSTART, "-configure", "-clientopts", "-setvnclegacy", "-vnclegacy", "no"], capture_output=True)
        ui.log("Screen Sharing's VNC password is off (Screen Sharing itself is left as it is)")


def uninstall(a: argparse.Namespace) -> int:
    if os.geteuid() != 0:
        ui.die("node uninstall: run it as root (sudo wjtest node uninstall)")
    if not _user(NODE_USER):
        ui.log(f"no user {NODE_USER}: nothing to undo")
        return 0
    home = Path(pwd.getpwnam(NODE_USER).pw_dir)
    rec_file = home / ".config" / "wjtest" / "node-install.json"
    try:
        rec = json.loads(rec_file.read_text())
    except (OSError, ValueError):
        rec = {"agents": [str(home / "Library" / "LaunchAgents" / f"{x}.plist")
                          for x in ("com.wjtest.wjtestd", "com.wjtest.colima")], "autologin": True}
    uid = pwd.getpwnam(NODE_USER).pw_uid
    for f in rec.get("agents", []):
        label = Path(f).stem
        for dom in (f"gui/{uid}", f"user/{uid}"):
            subprocess.run(["launchctl", "bootout", f"{dom}/{label}"], capture_output=True)
        Path(f).unlink(missing_ok=True)
    ui.log(f"removed {NODE_USER}'s wjtest agents (stopped)")
    if rec.get("autologin"):
        current = subprocess.run(["defaults", "read", LOGINWINDOW, "autoLoginUser"], capture_output=True,
                                 text=True).stdout.strip()
        if current == NODE_USER:
            subprocess.run(["defaults", "delete", LOGINWINDOW, "autoLoginUser"], capture_output=True)
            Path("/etc/kcpassword").unlink(missing_ok=True)
            prev = rec.get("previous_autologin")
            ui.log("automatic login is off" + (f" (it was {prev} before node install: set it again in System "
                                               "Settings > Users & Groups)" if prev and prev != NODE_USER else ""))
    if rec.get("firewall"):
        subprocess.run([FIREWALL, "--remove", rec["firewall"]], capture_output=True)
    if rec.get("screen"):
        remove_screen(rec["screen"], NODE_USER)
    if rec.get("netcap") or NETCAP_SUDOERS.exists():
        remove_netcap()
        ui.log(f"removed {NETCAP} and its sudoers rule")
    rec_file.unlink(missing_ok=True)
    if a.purge:
        subprocess.run(["sysadminctl", "-deleteUser", NODE_USER], capture_output=True)
        ui.log(f"deleted the user {NODE_USER} and its home (data included)")
    else:
        ui.log(f"kept the user {NODE_USER} and its data ({home}); --purge deletes both")
    ui.log("pmset settings stay as they are (pmset -g; System Settings > Battery or Energy)")
    return 0


def rosetta_installed() -> bool:
    return os.uname().machine != "arm64" or os.path.exists("/Library/Apple/usr/libexec/oah/libRosettaRuntime")


def _user(name: str) -> bool:
    try:
        pwd.getpwnam(name)
        return True
    except KeyError:
        return False
