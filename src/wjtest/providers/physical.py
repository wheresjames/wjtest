"""Physical machines: tests on real computers instead of VMs, over SSH.

A machine of `kind = "ssh"` (machines.py) has an address, the account tests run as, and a
key that account trusts (wjtest's guest key unless it names another). It works with
qemu.VM's interface, so deploy, check, task, ssh, cp and runs work as they do on a VM: only
SSH's options differ (`-o HostName/User` override the `tester@127.0.0.1` those commands
give).

What a VM's life means here:
- **up**: the machine answers SSH; its one instance (`default`) is held while `up` is there.
  Leases are exclusive: one holder at a time, the next one queued.
- **down**: no longer held. Nothing is powered off, logged out or rebuilt, ever.
- **discard** (the end of a lease): wjtest's files there are deleted: the ones it recorded
  copying (the deploy's destination, a run's source and output, the checks).
- No images, layers, snapshots, suspend or sessions to switch.

Nothing reaches a computer until someone sets it up for this on purpose: `wjtest physical
enable` (this computer) or `add` (another), which also run the light setup below once. That
setup changes nothing system-wide: it records the desktop session's environment for checks
(Linux), makes C:\\wjtest (Windows), and says what's missing.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import shlex
import subprocess
import time
from pathlib import Path

from .. import RECIPES, config
from ..host import hostos
from ..checks import sessionrec
from .. import ui
from ..catalog.guests import Guest
from . import qemu

# Home-relative paths wjtest may clean up; anything else recorded is refused.
_BAD_PARTS = ("", ".", "..")


def known_hosts(layout: config.Layout) -> Path:
    """Physical machines' host keys, pinned on first contact (unlike VMs', which change on
    every rebuild): a machine that answers with another key is refused."""
    p = layout.root / "physical" / "known_hosts"
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def physical_key(layout: config.Layout) -> Path:
    """The key physical machines trust: wjtest's own for them, not the VMs' guest key. The
    guest key is handed to every user enrolled on this node (for their SSH into leased VMs
    through the relay), and a VM's network reaches this computer's SSH; this one never
    leaves this computer, so only its own users can log in to a physical machine with it."""
    k = layout.root / "physical" / "id_ed25519"
    if not k.exists():
        k.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "wjtest-physical", "-f", str(k)],
                       check=True)
    return k


def share_key(layout: config.Layout, name: str) -> Path:
    """The key a shared machine's users get from this node (wjtest physical share): its own
    per machine, not wjtest's physical key (which never leaves this computer). It logs in only
    from this node (from=, restrict, pty: a shell, nothing forwarded), so it is of use only
    through the node's relay, which opens for the lease's holder alone; unsharing removes it."""
    k = layout.root / "physical" / f"share_{name}"
    if not k.exists():
        k.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", f"wjtest-share-{name}", "-f", str(k)],
                       check=True)
    return k


def share_from(vm) -> str:
    """Where the relay's connections come from, as the machine sees them: this computer itself
    (transport = "local", SSH to 127.0.0.1), else this computer's addresses."""
    if vm.local:
        return "127.0.0.1,::1"
    from ..cli.physicalcmds import this_computers_addresses
    return this_computers_addresses()


def _share_mark(name: str) -> str:
    return f"wjtest-share-{name}"


def authorize_share(vm) -> None:
    """The share key into the account's authorized_keys (again: a line replaced, never two)."""
    g = vm.g
    pub = " ".join(Path(str(share_key(vm.layout, g.name)) + ".pub").read_text().split()[:2])
    line = f'from="{share_from(vm)}",restrict,pty {pub} {_share_mark(g.name)}'
    _edit_keys(vm, line)


def unauthorize_share(vm) -> None:
    _edit_keys(vm, None)
    for p in (share_key(vm.layout, vm.g.name),):
        p.unlink(missing_ok=True)
        Path(str(p) + ".pub").unlink(missing_ok=True)


def _edit_keys(vm, line: str | None) -> None:
    mark = _share_mark(vm.g.name)
    add = f"printf '%s\\n' {shlex.quote(line)} >>\"$t\"; " if line else ""
    cmd = ('set -e; umask 077; mkdir -p ~/.ssh; ak=~/.ssh/authorized_keys; touch "$ak"; t=$(mktemp); '
           f'grep -v " {mark}$" "$ak" >"$t" || true; {add}cat "$t" >"$ak"; rm -f "$t"')
    if vm.ssh(cmd, quiet=True).returncode != 0:
        ui.die(f"{vm.g.name}: could not change {vm.g.ssh_user}'s authorized_keys")


def key_file(g: Guest, layout: config.Layout) -> Path:
    k = g.conf.get("GUEST_KEY") or ""
    return Path(k).expanduser() if k else physical_key(layout)


def opts(g: Guest, layout: config.Layout, *, scp: bool = False) -> list[str]:
    """ssh's (or scp's) options for a physical machine."""
    return ["-i", str(key_file(g, layout)), "-P" if scp else "-p", str(g.port()),
            "-o", f"HostName={g.ssh_host}", "-o", f"User={g.ssh_user}",
            "-o", f"HostKeyAlias=wjtest-{g.name}", "-o", f"UserKnownHostsFile={known_hosts(layout)}", "-o", "HashKnownHosts=no",
            "-o", "StrictHostKeyChecking=accept-new", "-o", "IdentitiesOnly=yes",
            "-o", "LogLevel=ERROR", "-o", "ConnectTimeout=10", "-o", "BatchMode=yes",
            "-o", "ServerAliveInterval=30"]


# Every command wjtest runs on a physical machine carries this in its environment, and so does
# everything those commands start (a deploy's app, a session hook's music player), detached
# or not: the lease's end stops what has it, and nothing else of the account's.
LEASE_VAR = "WJTEST_LEASED"


def local_copy(paths: list[str], recursive: bool) -> bool:
    """scp's copy, on this computer, in Python (Windows has no cp): sources (globs expanded)
    to the last path; into it when it's a folder, else as it. -r for folders."""
    import glob
    import shutil
    *sources, dest = paths
    found = [m for src in sources for m in (sorted(glob.glob(src)) if glob.has_magic(src) else [src])]
    os.makedirs(os.path.dirname(dest.rstrip("/\\")) or ".", exist_ok=True)
    try:
        for src in found:
            into = os.path.isdir(dest) or len(found) > 1
            target = os.path.join(dest, os.path.basename(src.rstrip("/\\"))) if into else dest
            if os.path.isdir(src):
                if not recursive:
                    return False
                shutil.copytree(src, target, dirs_exist_ok=True)
            else:
                if into:
                    os.makedirs(dest, exist_ok=True)
                shutil.copy2(src, target)
    except OSError:
        return False
    return bool(found)


def marked(g: Guest, command: str | None) -> str | None:
    """command, run with the machine's mark (an interactive shell: a login shell with it)."""
    if g.windows:
        return command
    mark = f"export {LEASE_VAR}={shlex.quote(g.name)}; "
    return mark + (command if command is not None else 'exec "${SHELL:-/bin/sh}" -l')


# The projects' session hooks (/etc/wjtest/session.d/*.sh, from their [prepare]) in the
# recorded desktop session, each in a session of its own so it outlives the command.
START_SESSION = r'''[ -s "$HOME/.cache/wjtest/session.env" ] || exit 0
. "$HOME/.cache/wjtest/session.env"
n=0
for h in /etc/wjtest/session.d/*.sh; do
  [ -r "$h" ] || continue
  setsid sh "$h" >>"$HOME/.cache/wjtest/session-hooks.log" 2>&1 </dev/null &
  n=$((n + 1))
done
echo "$n"
'''


def session_script() -> str:
    """At a lease's start: a shell copy of the recorder brought up to date (a machine reached
    over SSH), the running session
    recorded when none is yet, then START_SESSION."""
    refresh = (f'r="$HOME/.local/share/wjtest-session/session.sh"\n'
               f'if [ -f "$r" ] && [ "$(cat "$r")" != {shlex.quote(sessionrec.RECORDER_SH.rstrip(chr(10)))} ]; then\n'
               f'  cat > "$r" <<\'WJ\'\n{sessionrec.RECORDER_SH}WJ\n  chmod +x "$r"\nfi\n')
    return refresh + sessionrec.FROM_RUNNING_SH.replace('echo "session: taken', 'echo >&2 "session: taken') + START_SESSION


# What carries the mark ($1: the machine): TERM, then KILL what's left. Runs without the mark
# itself, and leaves out its parent (the shell that started it, which has it).
STOP_MARKED = r'''n=$1
marked() {
  if [ -r /proc/self/environ ]; then
    for e in /proc/[0-9]*/environ; do
      p=${e#/proc/}; p=${p%/environ}
      { [ "$p" = "$$" ] || [ "$p" = "$PPID" ]; } && continue
      tr '\0' '\n' <"$e" 2>/dev/null | grep -qxF "WJTEST_LEASED=$n" && echo "$p"
    done
  else
    ps -Ewwx -o pid= -o command= | grep -E " WJTEST_LEASED=$n( |\$)" | awk -v a=$$ -v b=$PPID '$1 != a && $1 != b {print $1}'
  fi
}
pids=$(marked | tr '\n' ' ')
[ -z "${pids% }" ] && { echo 0; exit 0; }
kill $pids 2>/dev/null
sleep 2
left=$(marked | tr '\n' ' ')
[ -n "${left% }" ] && kill -9 $left 2>/dev/null
echo "$pids" | wc -w
'''


def safe_rel(path: str) -> bool:
    """A path wjtest put there itself and may delete: relative to the account's home (or, on
    Windows, under C:\\src or C:\\out), with no way out of it."""
    p = path.replace("\\", "/")
    if p.lower().startswith(("c:/src/", "c:/out/")):
        p = p[7:]
    elif p.startswith("/") or ":" in p or p.startswith("~"):
        return False
    parts = p.split("/")
    return bool(parts) and not any(x in _BAD_PARTS for x in parts) and not p.startswith("-")


class PhysicalVM(qemu.VM):
    """A physical machine, over SSH; or this computer itself without SSH (transport = "local":
    its commands run here, as the account running wjtest, which must be the machine's)."""
    physical = True
    # Removed at every release besides what was recorded: the checks wjtest copied, their results.
    always_clean = (".cache/wjtest/checks", ".cache/wjtest/out")

    @property
    def local(self) -> bool:
        return self.g.conf.get("GUEST_TRANSPORT") == "local"

    def _need_me(self) -> None:
        import getpass
        if self.local and getpass.getuser() != self.g.ssh_user:
            ui.die(f"{self.g.name} runs here as {self.g.ssh_user} (transport = \"local\"): run wjtest as "
                   f"{self.g.ssh_user}, not {getpass.getuser()}")

    def argv(self, command: str | None = None, tty: str = "", extra: tuple[str, ...] = ()) -> list[str]:
        if not self.local:
            if command is None and not self.g.windows:
                tty = tty or "-t"            # a login shell, with the mark: a terminal for it
            return super().argv(marked(self.g, command), tty, extra)
        self._need_me()
        if hostos.WINDOWS:
            # This Windows computer itself: PowerShell, from the home folder, as sshd would.
            from .. import util
            if command is None:                    # an interactive one, with the machine's mark
                return [util.login_shell()[0], "-NoLogo", "-NoExit", "-Command",
                        f"Set-Location ~; $env:{LEASE_VAR} = '{self.g.name}'"]
            return util.host_shell(f"Set-Location ~; {command}")
        import pwd
        sh = pwd.getpwuid(os.getuid()).pw_shell or "/bin/sh"
        # As sshd would: the account's shell, from its home directory.
        if command is None:
            return [sh, "-c", f"cd && export {LEASE_VAR}={shlex.quote(self.g.name)} && exec {shlex.quote(sh)} -l"]
        return [sh, "-c", f"cd && {marked(self.g, command)}"]

    def _here(self, arg: str) -> str:
        """`tester@127.0.0.1:path` (the guest's side of an rsync or scp) as this computer's path."""
        if arg.startswith("tester@127.0.0.1:"):
            p = arg.split(":", 1)[1]
            return p if os.path.isabs(p) else os.path.join(os.path.expanduser("~"), p)   # C:/out/... too
        return arg

    def rsync(self, *args: str) -> bool:
        if not self.local:
            return super().rsync(*args)
        self._need_me()
        return subprocess.run(["rsync", *map(self._here, args)]).returncode == 0

    def scp(self, *args: str) -> bool:
        if not self.local:
            return super().scp(*args)
        self._need_me()
        return local_copy([self._here(a) for a in args if a != "-r"], "-r" in args)

    # -- SSH --
    def ssh_opts(self) -> list[str]:
        return opts(self.g, self.layout)

    def scp_opts(self) -> list[str]:
        return opts(self.g, self.layout, scp=True)

    def where(self) -> str:
        """How wjtest reaches it, for messages."""
        g = self.g
        return f"directly, as {g.ssh_user}" if self.local else f"SSH as {g.ssh_user}@{g.ssh_host}:{g.port()}"

    def reachable(self) -> bool:
        return self.ssh_ok("exit")

    def home(self) -> str:
        """The account's home directory there (runs give their output paths absolute)."""
        if not getattr(self, "_home", None):
            cmd = "$env:USERPROFILE" if self.g.windows else 'printf %s "$HOME"'
            self._home = self.ssh_out(cmd) or ("C:\\Users\\" + self.g.ssh_user if self.g.windows
                                               else f"/home/{self.g.ssh_user}")
        return self._home

    # -- state: held or not --
    def running(self) -> bool:
        return self.g.up_file.exists()

    def need_running(self) -> None:
        if not self.running():
            ui.die(f"{self.g.ref} is a physical machine nobody holds: wjtest lease {self.g.name} "
                   f"(or wjtest vm up {self.g.name})")

    def _meta(self) -> dict:
        return self.g.instance_meta()

    def _write_meta(self, meta: dict) -> None:
        self.g.instance.mkdir(parents=True, exist_ok=True)
        (self.g.instance / "instance.json").write_text(json.dumps(meta, indent=2) + "\n")

    def track(self, *paths: str) -> None:
        """Records files wjtest copies there, so the end of the lease removes them."""
        if not self.g.instance.is_dir():
            return
        meta = self._meta()
        have = list(meta.get("paths") or [])
        for p in paths:
            if p and safe_rel(p) and p not in have:
                have.append(p)
        if have != meta.get("paths"):
            meta["paths"] = have
            self._write_meta(meta)

    def up(self, layer: str | None = None, *, life: str | None = None, owner: str | None = None,
           display: str | None = None, forwards: list | None = None, lab: str | None = None,
           iso: str | None = None, netwatch: str | None = None) -> None:
        g = self.g
        from ..catalog import engines
        engines.refuse_off(engines.of_guest(self.g))
        if layer:
            ui.die(f"{g.name} is a physical machine: no layers ({layer}); a project's [prepare] is "
                   "installed there by hand, once")
        if iso or forwards or lab:
            ui.die(f"{g.name} is a physical machine: no ISO, port forwards or lab network")
        if g.instance_name != "default":
            ui.die(f"{g.name} is a physical machine: it has one instance, {g.name}")
        if self.running():
            ui.log(f"{g.ref} is already held")
            return
        ui.log(f"reaching {g.name} ({self.where()})")
        if not self.reachable():
            if self.local:
                ui.die(f"{g.name}: its commands don't run here (wjtest physical test {g.name} says more)")
            ui.die(f"{g.name} does not answer SSH as {g.ssh_user}@{g.ssh_host}:{g.port()} with "
                   f"{key_file(g, self.layout)} (is it on? wjtest physical test {g.name} says more)")
        meta = self._meta()
        meta.update({"guest": g.name, "physical": True, "life": life or meta.get("life") or "kept",
                     "created": meta.get("created") or dt.datetime.now().isoformat(timespec="seconds")})
        if owner:
            meta["owner"] = owner
        self._write_meta(meta)
        g.up_file.write_text(dt.datetime.now().isoformat(timespec="seconds") + "\n")
        self.start_session()
        ui.log(f"{g.ref} is held: wjtest deploy {g.ref}, wjtest check {g.ref}, wjtest ssh {g.ref}")

    def start_session(self) -> None:
        """The projects' session hooks, for this lease (a VM runs them at its login; a real
        computer's login is its owner's): stopped with the rest at the lease's end."""
        if self.g.os != "linux":
            return
        r = self.ssh(session_script(), capture=True)
        n = (r.stdout or "").strip()
        if r.returncode == 0 and n not in ("", "0"):
            ui.log(f"{self.g.ref}: started its session hooks ({n}, /etc/wjtest/session.d)")

    def stop_marked(self) -> int:
        """Stops what this lease started there (everything with the mark); returns how many."""
        if self.g.windows:
            return 0
        cmd = f"env -u {LEASE_VAR} sh -c {shlex.quote(STOP_MARKED)} sh {shlex.quote(self.g.name)}"
        r = self.ssh(cmd, capture=True)
        try:
            n = int((r.stdout or "0").strip().splitlines()[-1])
        except (ValueError, IndexError):
            n = 0
        if n:
            ui.log(f"{self.g.ref}: stopped {n} process{'es' if n != 1 else ''} the lease started there")
        return n

    def down(self, timeout: int = 60, hard: bool = True) -> bool:
        """No longer held: what the lease started there stopped; the computer itself is left as
        it is (never shut down)."""
        if self.running():
            if self.reachable():
                self.stop_marked()
            else:
                ui.warn(f"{self.g.ref} doesn't answer: what the lease started there may still run")
            self.g.up_file.unlink(missing_ok=True)
            ui.log(f"{self.g.ref} released (the computer stays on)")
        else:
            ui.log(f"{self.g.ref} is not held")
        return True

    def kill(self) -> None:
        self.down()

    def poweroff_inside(self) -> bool:
        return False                           # never: it's someone's computer

    def cleanup(self) -> None:
        """Deletes what wjtest recorded copying there (and its checks and their results)."""
        g = self.g
        paths = [p for p in self._meta().get("paths") or [] if safe_rel(p)]
        paths += [p for p in self.always_clean if p not in paths]
        if g.windows:
            def ps(p: str) -> str:
                q = "'" + p.replace("/", "\\").replace("'", "''") + "'"
                return q if ":" in p else f"(Join-Path $env:USERPROFILE {q})"
            cmd = (f"foreach ($p in @({', '.join(ps(p) for p in paths)})) {{ "
                   "Remove-Item -Recurse -Force -LiteralPath $p -ErrorAction SilentlyContinue }; exit 0")
        else:
            cmd = "cd && rm -rf -- " + " ".join(shlex.quote(p) for p in paths)
        if self.reachable():
            if self.ssh(cmd, quiet=True).returncode == 0:
                ui.log(f"{g.ref}: removed wjtest's files there ({len(paths)} paths)")
            else:
                ui.warn(f"{g.ref}: could not remove all of wjtest's files there: {', '.join(paths)}")
        elif paths:
            ui.warn(f"{g.ref} does not answer SSH: wjtest's files stay there ({', '.join(paths)})")

    def discard(self) -> None:
        """The end of a lease: wjtest's files there deleted, the record here too."""
        import shutil
        g = self.g
        if self.running():
            ui.die(f"{g.ref} is held; wjtest vm down {g.ref} first")
        self.cleanup()
        if g.instance.exists():
            shutil.rmtree(g.instance)
        parent = g.instance.parent
        if parent.is_dir() and not any(parent.iterdir()):
            parent.rmdir()
        ui.log(f"{g.ref}: done with it")

    def reset(self) -> None:
        if self.running():
            ui.die(f"{self.g.ref} is held; wjtest vm down {self.g.ref} first")
        self.cleanup()

    def settle(self) -> None:
        pass

    def ensure_instance(self, *args, **kwargs) -> None:
        self.up()

    def saved_state(self) -> dict | None:
        return None

    def suspend_refusal(self) -> str:
        return "a physical machine: nothing to suspend"

    def tools_status(self) -> dict:
        ok = self.reachable() if self.running() else False
        return {"record": None, "built_in": True, "running": self.running(), "version": None,
                "installed_version": None, "ssh": ok,
                "status": "stopped" if not self.running() else ("ok" if ok else "attention")}

    def _no(self, what: str):
        ui.die(f"{self.g.name} is a physical machine: {what}")

    def create(self, update: bool = False) -> None:
        self._no("nothing to build (wjtest physical setup runs its setup again)")

    def setup_again(self) -> None:
        setup(self)

    def bootstrap_again(self) -> None:
        self._no("nothing to bootstrap")

    def suspend(self) -> None:
        self._no("it can't be suspended")

    def forget_state(self, quiet: bool = False) -> None:
        if not quiet:
            ui.log(f"{self.g.ref} has no saved memory")

    def tools_update(self) -> None:
        setup(self)

    def save_layer(self, key: str, meta: dict) -> None:
        self._no("no layers")

    def checkpoint(self, key: str, meta: dict) -> None:
        self._no("no layers")

    def rm(self) -> None:
        self._no("no disks to delete (wjtest physical remove forgets it)")

    def session(self, kind: str | None) -> None:
        self._no("its sessions are its owner's to choose")

    def made_on(self) -> str | None:
        return None

    # -- screenshots: from inside its session --
    def screenshot(self, out: Path, fmt: str = "png") -> bool:
        g = self.g
        out.parent.mkdir(parents=True, exist_ok=True)
        if g.windows:
            return False                       # the checks take their own (in the session)
        if g.macos:
            script = (mac_session(self) + 'sh -c \'f=$(mktemp -t wjshot).png; screencapture -x -t png "$f" '
                      '&& cat "$f"; rm -f "$f"\'')
            with open(out, "wb") as f:
                rc = self.ssh(script, stdout=f).returncode
            return rc == 0 and out.stat().st_size > 0
        return super().screenshot(out)         # QMP fails (none): the in-session way


def mac_session(vm: PhysicalVM) -> str:
    """How a command gets into the logged-in user's session on a physical Mac: launchctl asuser
    needs root, so only where the account has sudo without a password; else as SSH runs it
    (Screen Recording and Accessibility granted to sshd-session by hand: wjtest physical test)."""
    if getattr(vm, "_mac_session", None) is None:
        vm._mac_session = ('sudo -n launchctl asuser "$(id -u)" ' if vm.ssh_ok("sudo -n true") else "")
    return vm._mac_session


def python(vm) -> str:
    """The Python the checks run with: the machine's `python` setting, else python3."""
    return vm.g.conf.get("GUEST_PYTHON") or ("python" if vm.g.windows else "python3")


# ---- the setup, once (and again with `wjtest physical setup`) ------------------------------------

# The recorder (sessionrec.py) and its login entry: @RECORDER@ is what the entry runs (its
# $HOME expanded as it's written), @WRITE@ what puts the recorder there first (nothing, when it's
# wjtest's own module), @FROM_RUNNING@ records the running session at once.
LINUX_SETUP = r'''set -e
mkdir -p "$HOME/.config/autostart" "$HOME/.cache/wjtest"
@WRITE@
cat > "$HOME/.config/autostart/wjtest-session.desktop" <<WJ
[Desktop Entry]
Type=Application
Name=wjtest session
Comment=Records this session's display for wjtest's checks (wjtest physical disable removes it)
Exec=@RECORDER@
X-GNOME-Autostart-enabled=true
NoDisplay=true
WJ
@FROM_RUNNING@
echo "session: recorded at each login (~/.config/autostart/wjtest-session.desktop)"
for t in python3 rsync xdotool wmctrl xprop xwininfo xdpyinfo import xterm; do
  command -v "$t" >/dev/null 2>&1 || echo "missing: $t"
done
if [ -f "$HOME/.cache/wjtest/session.env" ]; then echo "session: recorded"; else echo "session: not yet (log in to the desktop)"; fi
'''

RECORDER_DIR = "$HOME/.local/share/wjtest-session"


def runs_wjtest(vm: PhysicalVM) -> bool:
    """The machine is this computer as the account running wjtest (`wjtest physical enable`):
    its recorder can be wjtest's own module, which wjtest's updates carry."""
    import getpass
    if vm.local:
        return True
    return vm.g.ssh_host in ("127.0.0.1", "::1", "localhost") and vm.g.ssh_user == getpass.getuser()


def _desktop_exec(*argv: str) -> str:
    """A desktop entry's Exec= line for argv: a word with a space in quotes. (Written through
    the setup's unquoted here-document: no word may have $, ` or \\ in it.)"""
    for a in argv:
        if any(c in a for c in '$`\\"'):
            ui.die(f"can't start {a!r} from a desktop entry: move wjtest somewhere without $, `, \\ or \" in its path")
    return " ".join(f'"{a}"' if any(c.isspace() for c in a) else a for a in argv)


def linux_setup(vm: PhysicalVM) -> str:
    """LINUX_SETUP for this machine: the recorder wjtest's own module where wjtest runs there,
    else a copy of it as a shell script (refreshed at each lease: PhysicalVM.start_session)."""
    import sys
    if runs_wjtest(vm):
        write = ""
        recorder = _desktop_exec(sys.executable, "-m", "wjtest.checks.sessionrec")
    else:
        write = (f'd="{RECORDER_DIR}"\nmkdir -p "$d"\ncat > "$d/session.sh" <<\'WJ\'\n'
                 f'{sessionrec.RECORDER_SH}WJ\nchmod +x "$d/session.sh"')
        recorder = f"{RECORDER_DIR}/session.sh"        # $HOME: expanded as the entry is written
    return (LINUX_SETUP.replace("@WRITE@", write).replace("@RECORDER@", recorder)
            .replace("@FROM_RUNNING@", sessionrec.FROM_RUNNING_SH))


MAC_SETUP = r'''mkdir -p "$HOME/.cache/wjtest"
command -v python3 >/dev/null 2>&1 && python3 -c 'import sys; print("python:", sys.version.split()[0])' || echo "missing: python3"
command -v rsync >/dev/null 2>&1 || echo "missing: rsync"
if sudo -n true 2>/dev/null; then echo "session: through launchctl asuser (sudo without a password)"; else echo "session: as SSH runs it (grant sshd-session Screen Recording and Accessibility by hand)"; fi
f=$(mktemp -t wjshot); if screencapture -x -t png "$f" 2>/dev/null && [ -s "$f" ]; then echo "screen: capture works"; else echo "missing: Screen Recording for SSH (System Settings > Privacy & Security > Screen Recording: add /usr/libexec/sshd-session)"; fi; rm -f "$f"
'''

WINDOWS_SETUP = r'''New-Item -ItemType Directory -Force 'C:\wjtest', 'C:\wjtest\run', 'C:\wjtest\session.d', "$env:USERPROFILE\.cache\wjtest" | Out-Null
foreach ($t in 'python', 'tar') { if (-not (Get-Command $t -ErrorAction SilentlyContinue)) { Write-Output "missing: $t" } }
$admin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $admin) { Write-Output 'missing: administrator rights (checks run elevated in the desktop session)' }
Write-Output 'ready: C:\wjtest'
'''


# What the Hardware page shows of a machine, asked without changing anything there.
# The tools checks need follow the session: X11's, or grim on labwc (drivers/labwc.py).
LINUX_PROBE = r'''tools="xdotool wmctrl xprop xwininfo xdpyinfo import xterm"
if [ -s "$HOME/.cache/wjtest/session.env" ]; then
  . "$HOME/.cache/wjtest/session.env"; echo "session: ${XDG_SESSION_TYPE:-x11} ${XDG_CURRENT_DESKTOP:-}"
  case "${XDG_SESSION_TYPE:-x11} ${XDG_CURRENT_DESKTOP:-}" in wayland*labwc*|wayland*wlroots*) tools="grim";; esac
else
  echo "session: none"
fi
for t in python3 rsync $tools; do
  command -v "$t" >/dev/null 2>&1 || echo "missing: $t"
done
'''
MAC_PROBE = r'''command -v python3 >/dev/null 2>&1 || echo "missing: python3"
command -v rsync >/dev/null 2>&1 || echo "missing: rsync"
f=$(mktemp -t wjshot); if screencapture -x -t png "$f" 2>/dev/null && [ -s "$f" ]; then echo "session: macos"; else echo "missing: Screen Recording for SSH"; fi; rm -f "$f"
'''
WINDOWS_PROBE = r'''foreach ($t in 'python', 'tar') { if (-not (Get-Command $t -ErrorAction SilentlyContinue)) { Write-Output "missing: $t" } }
if (-not (Test-Path 'C:\wjtest')) { Write-Output 'missing: C:\wjtest (wjtest physical setup)' }
if (Get-Process explorer -ErrorAction SilentlyContinue) { Write-Output 'session: windows' } else { Write-Output 'session: none' }
'''


def probe(vm: PhysicalVM) -> dict:
    """{reachable, why, session, missing: [...], checked}: whether wjtest gets in (why: SSH's
    error when it doesn't), the desktop session checks would run in ("" when none is
    recorded), and the tools they'd lack. Read-only."""
    g = vm.g
    out = {"reachable": False, "why": "", "session": "", "missing": [], "checked": time.time()}
    script = WINDOWS_PROBE if g.windows else MAC_PROBE if g.macos else LINUX_PROBE
    shell = "powershell -NoProfile -Command -" if g.windows else "sh -s"
    try:
        r = subprocess.run(vm.argv(shell), input=script, capture_output=True,
                           text=True, timeout=30, env=qemu.ssh_env())
    except subprocess.TimeoutExpired:
        out["why"] = f"{vm.where()}: no answer in 30 s"
        return out
    if r.returncode == 255:
        err = [x.strip() for x in r.stderr.splitlines() if x.strip() and not x.startswith("Warning:")]
        out["why"] = f"{vm.where()}: {err[-1] if err else 'SSH failed'}"
        return out
    out["reachable"] = True
    for ln in (x.strip() for x in r.stdout.splitlines()):
        if ln.startswith("missing: "):
            out["missing"].append(ln.removeprefix("missing: "))
        elif ln.startswith("session: "):
            s = ln.removeprefix("session: ").strip()
            out["session"] = "" if s == "none" else s
    return out


def setup(vm: PhysicalVM) -> list[str]:
    """The light setup over SSH; returns what it found missing (also printed)."""
    g = vm.g
    if not vm.reachable():
        ui.die(f"{g.name} does not answer SSH as {g.ssh_user}@{g.ssh_host}:{g.port()}")
    script = WINDOWS_SETUP if g.windows else MAC_SETUP if g.macos else linux_setup(vm)
    if g.windows:
        r = subprocess.run(vm.argv("powershell -NoProfile -Command -"),
                           input=script, capture_output=True, text=True, env=qemu.ssh_env())
    else:
        r = subprocess.run(vm.argv("sh -s"), input=script,
                           capture_output=True, text=True, env=qemu.ssh_env())
    lines = [x.strip() for x in r.stdout.splitlines() if x.strip()]
    for x in lines:
        (ui.meh if x.startswith("missing:") or "not yet" in x else ui.log)(f"  {g.name}: {x}")
    if r.returncode != 0:
        ui.die(f"the setup on {g.name} failed: {r.stderr.strip() or r.returncode}")
    return [x.removeprefix("missing: ") for x in lines if x.startswith("missing:")]


def detect(g: Guest, layout: config.Layout) -> tuple[str, str] | None:
    """(os, arch) of the computer at g's address, asked over SSH; None when it doesn't answer."""
    base = ["ssh", *opts(g, layout), "tester@127.0.0.1"]
    try:
        r = subprocess.run([*base, "uname -sm"], capture_output=True, text=True, timeout=30, env=qemu.ssh_env())
    except subprocess.TimeoutExpired:
        return None
    if r.returncode == 255:
        return None
    parts = r.stdout.split()
    if r.returncode == 0 and len(parts) == 2 and parts[0] in ("Linux", "Darwin"):
        os_ = "macos" if parts[0] == "Darwin" else "linux"
        return os_, "aarch64" if parts[1] in ("arm64", "aarch64") else "x86_64"
    r = subprocess.run([*base, "echo $env:OS $env:PROCESSOR_ARCHITECTURE"], capture_output=True, text=True,
                       timeout=30, env=qemu.ssh_env())
    if "Windows_NT" in r.stdout:
        return "windows", "aarch64" if "ARM64" in r.stdout else "x86_64"
    return None


def enable_scripts() -> dict[str, str]:
    """What a computer runs once to let wjtest in (wjtest physical script <os>)."""
    return {"linux": (RECIPES / "physical" / "enable.sh").read_text(),
            "macos": (RECIPES / "physical" / "enable.sh").read_text(),
            "windows": (RECIPES / "physical" / "enable.ps1").read_text()}
