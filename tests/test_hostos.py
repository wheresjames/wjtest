"""hostos: the Linux/macOS differences. The parsers run on any system with recorded output
(shapes as macOS 15 and Linux print them, addresses made up)."""

import os
import struct
import sys

import pytest

from wjtest.host import hostos

IFCONFIG = """\
lo0: flags=8049<UP,LOOPBACK,RUNNING,MULTICAST> mtu 16384
\toptions=1203<RXCSUM,TXCSUM,TXSTATUS,SW_TIMESTAMP>
\tinet 127.0.0.1 netmask 0xff000000
\tinet6 ::1 prefixlen 128
\tinet6 fe80::1%lo0 prefixlen 64 scopeid 0x1
gif0: flags=8010<POINTOPOINT,MULTICAST> mtu 1280
stf0: flags=0<> mtu 1280
en0: flags=8863<UP,BROADCAST,SMART,RUNNING,SIMPLEX,MULTICAST> mtu 1500
\tether 02:00:00:00:00:01
\tinet6 fe80::1c:2%en0 prefixlen 64 secured scopeid 0xe
\tinet6 fd00:1:2:3::4 prefixlen 64 autoconf secured
\tinet 192.0.2.10 netmask 0xffffff00 broadcast 192.0.2.255
\tstatus: active
en1: flags=8822<BROADCAST,SMART,SIMPLEX,MULTICAST> mtu 1500
\tinet 198.51.100.7 netmask 0xffffff00 broadcast 198.51.100.255
bridge100: flags=8863<UP,BROADCAST,SMART,RUNNING,SIMPLEX,MULTICAST> mtu 1500
\tinet 192.168.64.1 netmask 0xffffff00 broadcast 192.168.64.255
utun0: flags=8051<UP,POINTOPOINT,RUNNING,MULTICAST> mtu 1500
\tinet6 fe80::e8:5bb8%utun0 prefixlen 64 scopeid 0x12
en5: flags=8863<UP,BROADCAST,SMART,RUNNING,SIMPLEX,MULTICAST> mtu 1500
\tinet 169.254.3.4 netmask 0xffff0000 broadcast 169.254.255.255
"""

NETSTAT_TCP = """\
Active Internet connections (including servers)
Proto Recv-Q Send-Q  Local Address          Foreign Address        (state)
tcp4       0      0  192.0.2.10.22          192.0.2.8.42888        ESTABLISHED
tcp4       0      0  127.0.0.1.7310         *.*                    LISTEN
tcp46      0      0  *.53                   *.*                    LISTEN
tcp6       0      0  ::1.631                *.*                    LISTEN
tcp4       0      0  127.0.0.1.49168        127.0.0.1.49174        ESTABLISHED
"""

NETSTAT_UDP = """\
Active Internet connections (including servers)
Proto Recv-Q Send-Q  Local Address          Foreign Address        (state)
udp46      0      0  *.59708                *.*
udp4       0      0  *.*                    *.*
udp4       0      0  127.0.0.1.5353         *.*
"""

SS = """\
tcp   LISTEN 0      4096       127.0.0.1:7310       0.0.0.0:*
tcp   LISTEN 0      128          0.0.0.0:22         0.0.0.0:*
udp   UNCONN 0      0               [::]:5353          [::]:*
"""


def test_ifconfig_lists_global_addresses_of_interfaces_that_are_up():
    assert hostos.parse_ifconfig(IFCONFIG) == [
        ("en0", "fd00:1:2:3::4"), ("en0", "192.0.2.10"), ("bridge100", "192.168.64.1")]


def test_macos_bridges_and_tunnels_count_as_virtual():
    assert "bridge100".startswith(hostos.VIRTUAL) and "utun3".startswith(hostos.VIRTUAL)
    assert not "en0".startswith(hostos.VIRTUAL)


def test_netstat_lists_tcp_listeners_and_bound_udp():
    assert hostos.parse_netstat(NETSTAT_TCP, "tcp") == [
        ("tcp", "127.0.0.1", 7310), ("tcp", "*", 53), ("tcp", "::1", 631)]
    assert hostos.parse_netstat(NETSTAT_UDP, "udp") == [("udp", "*", 59708), ("udp", "127.0.0.1", 5353)]


def test_ss_lists_sockets():
    assert hostos.parse_ss(SS) == [("tcp", "127.0.0.1", 7310), ("tcp", "0.0.0.0", 22), ("udp", "[::]", 5353)]


def test_procargs2_gives_argv_without_the_executable_path():
    args = [b"/opt/homebrew/bin/qemu-system-aarch64", b"-name", b"a b"]
    buf = struct.pack("i", 3) + b"/opt/homebrew/bin/qemu-system-aarch64\0\0\0\0" + b"\0".join(args) + b"\0FOO=1\0"
    assert hostos.parse_procargs2(buf) == ["/opt/homebrew/bin/qemu-system-aarch64", "-name", "a b"]
    assert hostos.parse_procargs2(b"") is None


def test_this_process_is_found_with_its_argv():
    assert os.getpid() in hostos.user_pids()
    argv = hostos.proc_cmdline(os.getpid())
    assert argv and any("pytest" in a for a in argv)
    assert hostos.proc_cmdline(2 ** 22 + 12345) is None          # no such process


def test_memory_and_disk_usage_are_read(tmp_path):
    assert hostos.mem_total_mb() > 1024
    (tmp_path / "f").write_bytes(b"x" * 10000)
    sparse = tmp_path / "sparse"
    with open(sparse, "wb") as f:
        f.truncate(50 * 1024 * 1024)
    assert hostos.disk_usage(tmp_path, apparent=True) >= 50 * 1024 * 1024 + 10000
    assert 0 < hostos.disk_usage(tmp_path) < 50 * 1024 * 1024


def test_clone_file_copies(tmp_path):
    (tmp_path / "a").write_bytes(b"disk")
    hostos.clone_file(tmp_path / "a", tmp_path / "b")
    assert (tmp_path / "b").read_bytes() == b"disk"


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS only")
def test_on_macos_homebrew_and_its_firmware_are_found():
    assert hostos.brew_prefix()
    assert hostos.audio_backends() == ("coreaudio",)
    assert hostos.vnc_viewer_mac()


def test_host_name_is_never_a_reverse_lookup_name(monkeypatch):
    import socket
    monkeypatch.setattr(socket, "gethostname", lambda: "box")
    monkeypatch.setattr(socket, "getfqdn", lambda *a: "1.0.0.0.ip6.arpa")
    monkeypatch.setattr(hostos, "MACOS", False)
    assert hostos.host_name() == "box"
    monkeypatch.setattr(socket, "getfqdn", lambda *a: "box.example.com")
    assert hostos.host_name() == "box.example.com"
    monkeypatch.setattr(hostos, "MACOS", True)                 # no lookup at all on macOS
    monkeypatch.setattr(socket, "getfqdn", lambda *a: (_ for _ in ()).throw(AssertionError("looked up")))
    assert hostos.host_name() == "box.local"
    monkeypatch.setattr(socket, "gethostname", lambda: "Bobs-Mac.local")
    assert hostos.host_name() == "Bobs-Mac.local"


def _console_plist(users):
    import plistlib
    return plistlib.dumps({"IOConsoleUsers": users})


def test_console_users_from_ioregs_plist():
    data = _console_plist([{"kCGSSessionUserIDKey": 502, "CGSSessionScreenIsLocked": True, "kCGSSessionUserNameKey": "wjtest"}])
    assert hostos.parse_console_users(data)[0]["kCGSSessionUserNameKey"] == "wjtest"
    assert hostos.parse_console_users(b"not a plist") == []
    assert hostos.parse_console_users(_console_plist([])) == []


def test_session_locked_is_the_users_own_session(monkeypatch):
    import subprocess as sp
    users = [{"kCGSSessionUserIDKey": 502, "CGSSessionScreenIsLocked": True},
             {"kCGSSessionUserIDKey": 501}]                  # unlocked: the key is left out
    monkeypatch.setattr(hostos, "MACOS", True)
    monkeypatch.setattr(hostos.subprocess, "run", lambda *a, **k: sp.CompletedProcess(a, 0, _console_plist(users), b""))
    assert hostos.session_locked(502) is True
    assert hostos.session_locked(501) is False
    assert hostos.session_locked(503) is None                 # no desktop session of its own
    monkeypatch.setattr(hostos, "MACOS", False)
    assert hostos.session_locked(502) is None


# ---- WSL, shapes as WSL 3.0.5 on Windows 11 24H2 shows them --------------

WSL_MOUNTS = r"""none /mnt/wsl tmpfs rw,relatime 0 0
drivers /usr/lib/wsl/drivers 9p ro,nosuid,nodev,noatime,aname=drivers;fmask=222;dmask=222,cache=0x5,access=client,msize=65536,trans=fd,rfd=8,wfd=8 0 0
/dev/sdd / ext4 rw,relatime,discard,errors=remount-ro,data=ordered 0 0
C:\134 /mnt/c 9p rw,noatime,aname=drvfs;path=C:\;uid=0;gid=0;symlinkroot=/mnt/,cache=0x5,access=client,msize=65536,trans=fd,rfd=6,wfd=6 0 0
E:\134 /mnt/usb\040stick 9p rw,noatime,aname=drvfs;path=E:\;uid=0;gid=0 0 0
"""


def test_wsl_is_told_from_the_kernel_release():
    assert hostos.wsl_kind("6.18.58.1-microsoft-standard-WSL2\n") == 2
    assert hostos.wsl_kind("5.15.167.4-microsoft-standard-WSL2") == 2
    assert hostos.wsl_kind("4.4.0-22621-Microsoft") == 1             # WSL 1
    assert hostos.wsl_kind("6.12.0-1-amd64") == 0
    assert hostos.wsl_kind("6.6.0-custom", interop=True) == 2        # own WSL2 kernel, interop on


def test_this_host_is_not_wsl_unless_its_kernel_says_so():
    release = open("/proc/sys/kernel/osrelease").read() if hostos.LINUX else ""
    if "microsoft" not in release.lower():
        assert hostos.wsl() == 0


def test_windows_drives_are_found_in_proc_mounts():
    assert hostos.parse_windows_mounts(WSL_MOUNTS) == ["/mnt/c", "/mnt/usb stick"]
    assert hostos.parse_windows_mounts("/dev/sda1 / ext4 rw 0 0\n") == []


# ---- Windows: output as Windows 11 24H2's tools print it ----------

TASKLIST = '''"DefenderSessionHelper.exe","5924","Console","1","5,228 K"
"sihost.exe","5980","Console","1","32,340 K"
"svchost.exe","6116","Console","1","21,708 K"
'''

NETSTAT_WIN_TCP = '''
Active Connections

  Proto  Local Address          Foreign Address        State           PID
  TCP    0.0.0.0:22             0.0.0.0:0              LISTENING       3752
  TCP    0.0.0.0:135            0.0.0.0:0              LISTENING       1156
  TCP    127.0.0.1:7310         0.0.0.0:0              LISTENING       5040
  TCP    10.0.2.15:49680        52.110.15.13:443       ESTABLISHED     7020
'''

NETSTAT_WIN_TCP6 = '''
  Proto  Local Address          Foreign Address        State           PID
  TCP    [::]:22                [::]:0                 LISTENING       3752
  TCP    [::1]:7310             [::]:0                 LISTENING       5040
'''

NETSTAT_WIN_UDP = '''
  Proto  Local Address          Foreign Address        State           PID
  UDP    0.0.0.0:3702           *:*                                    3732
  UDP    [::]:5353              *:*                                    2640
'''

NETIP = ('[{"InterfaceAlias":"Ethernet","IPAddress":"fec0::ab66:eb7b:187b:faad%1","State":"Preferred"},'
         '{"InterfaceAlias":"Ethernet","IPAddress":"fe80::6b43:358d:14b7:3cc9%8","State":"Preferred"},'
         '{"InterfaceAlias":"Loopback Pseudo-Interface 1","IPAddress":"::1","State":"Preferred"},'
         '{"InterfaceAlias":"Ethernet","IPAddress":"10.0.2.15","State":"Preferred"},'
         '{"InterfaceAlias":"vEthernet (WSL)","IPAddress":"172.26.208.1","State":"Preferred"},'
         '{"InterfaceAlias":"Wi-Fi","IPAddress":"192.168.1.40","State":"Tentative"},'
         '{"InterfaceAlias":"Loopback Pseudo-Interface 1","IPAddress":"127.0.0.1","State":"Preferred"}]')


def test_windows_tasklist_gives_pids():
    assert hostos.parse_tasklist(TASKLIST) == [5924, 5980, 6116]
    assert hostos.parse_tasklist("INFO: No tasks are running which match the specified criteria.\n") == []


def test_windows_netstat_lists_listeners_and_udp():
    assert hostos.parse_netstat_windows(NETSTAT_WIN_TCP) == [
        ("tcp", "0.0.0.0", 22), ("tcp", "0.0.0.0", 135), ("tcp", "127.0.0.1", 7310)]
    assert hostos.parse_netstat_windows(NETSTAT_WIN_TCP6) == [("tcp", "::", 22), ("tcp", "::1", 7310)]
    assert hostos.parse_netstat_windows(NETSTAT_WIN_UDP) == [("udp", "0.0.0.0", 3702), ("udp", "::", 5353)]


def test_windows_addresses_leave_out_loopback_link_local_and_tentative():
    got = hostos.parse_netipaddress(NETIP)
    assert got == [("Ethernet", "fec0::ab66:eb7b:187b:faad"), ("Ethernet", "10.0.2.15"),
                   ("vEthernet (WSL)", "172.26.208.1")]
    assert "vEthernet (WSL)".startswith(hostos.VIRTUAL)          # Hyper-V's switch: listed last
    single = '{"InterfaceAlias":"Ethernet","IPAddress":"10.0.2.15","State":"Preferred"}'
    assert hostos.parse_netipaddress(single) == [("Ethernet", "10.0.2.15")]
    assert hostos.parse_netipaddress("") == [] and hostos.parse_netipaddress("oops") == []


def test_windows_command_lines_split_as_windows_does():
    split = hostos.split_windows_cmdline
    assert split(r'"C:\Program Files\qemu\qemu-system-x86_64.exe" -name "wjtest-a b" -m 4G') == [
        r"C:\Program Files\qemu\qemu-system-x86_64.exe", "-name", "wjtest-a b", "-m", "4G"]
    assert split(r'a\"b "c d\\" e') == ['a"b', "c d\\", "e"]
    assert split(r"C:\dir\ x") == ["C:\\dir\\", "x"]
    assert split("") == [] and split('""') == [""]


def test_pid_alive_without_killing():
    assert hostos.pid_alive(os.getpid())
    assert not hostos.pid_alive(2 ** 22 + 12345)


# ---- locks, shells and private files (util) --------------------------------------------

def test_a_lock_file_is_one_holders_across_processes(tmp_path):
    import subprocess
    from wjtest import util
    f = util.lock_file(tmp_path / "x.lock")
    f.write("123\n")
    f.flush()
    code = ("import sys; from pathlib import Path; from wjtest import util\n"
            "try:\n    util.lock_file(Path(sys.argv[1]))\nexcept BlockingIOError:\n    print('locked')\n"
            "print(Path(sys.argv[1]).read_text().strip())")
    r = subprocess.run([sys.executable, "-c", code, str(tmp_path / "x.lock")], capture_output=True, text=True)
    assert r.stdout.split() == ["locked", "123"]               # held, and its pid still readable
    f.close()
    r = subprocess.run([sys.executable, "-c", code, str(tmp_path / "x.lock")], capture_output=True, text=True)
    assert "locked" not in r.stdout


def test_host_shell_and_private_files(tmp_path):
    import stat
    import subprocess
    from wjtest import util
    assert subprocess.run(util.host_shell("echo $((6*7))"), capture_output=True, text=True).stdout.strip() == "42"
    assert util.login_shell()[-1] == "-l"
    d = tmp_path / "secret"
    d.mkdir()
    util.make_private(d)
    assert stat.S_IMODE(d.stat().st_mode) == 0o700
    util.write_private(d / "token", "abc")
    assert stat.S_IMODE((d / "token").stat().st_mode) == 0o600 and (d / "token").read_text() == "abc"
    util.write_private(d / "token", "def")                     # replaced, still private
    assert (d / "token").read_text() == "def"


# ---- processes of their own, and stopping them -----------------------------------------

def test_a_detached_group_is_stopped_with_its_children(tmp_path):
    import subprocess
    import time
    marker = tmp_path / "child.pid"
    p = hostos.popen_detached(["sh", "-c", f"sleep 60 & echo $! > {marker}; wait"], stdin=subprocess.DEVNULL)
    for _ in range(50):
        if marker.exists() and marker.read_text().strip():
            break
        time.sleep(0.05)
    child = int(marker.read_text())
    assert os.getpgid(p.pid) == p.pid != os.getpgid(0)          # a group of its own
    hostos.signal_group(p.pid, "term")
    p.wait(5)
    for _ in range(50):
        if not hostos.pid_alive(child):
            break
        time.sleep(0.05)
    assert not hostos.pid_alive(child)                          # the child went with it
    hostos.signal_group(p.pid, "kill")                           # gone: nothing happens


def test_terminate_one_process():
    import subprocess
    p = subprocess.Popen(["sleep", "60"])
    hostos.terminate(p.pid)
    assert p.wait(5) == -15
    p = subprocess.Popen(["sh", "-c", "trap '' TERM; sleep 60"])
    import time
    time.sleep(0.2)
    hostos.terminate(p.pid, force=True)
    assert p.wait(5) == -9
    assert hostos.detached() == {"start_new_session": True} if not hostos.WINDOWS else True


# ---- QEMU found on Windows, the accelerator probed ----------------------------------

def test_qemus_folder_goes_on_path_on_windows(tmp_path, monkeypatch):
    qdir = tmp_path / "qemu"
    qdir.mkdir()
    (qdir / "qemu-system-x86_64.exe").write_text("")
    monkeypatch.setattr(hostos, "WINDOWS", True)
    monkeypatch.setattr(hostos, "QEMU_WINDOWS_DIRS", (str(tmp_path / "nope"), str(qdir)))
    monkeypatch.setattr(hostos.shutil, "which", lambda name: None)
    monkeypatch.setenv("PATH", "/usr/bin")
    hostos.setup_path()
    assert os.environ["PATH"].split(os.pathsep)[0] == str(qdir)
    monkeypatch.setattr(hostos, "WINDOWS", False)                 # elsewhere: left alone
    monkeypatch.setenv("PATH", "/usr/bin")
    hostos.setup_path()
    assert os.environ["PATH"] == "/usr/bin"


@pytest.mark.skipif(not __import__("shutil").which("qemu-system-x86_64"), reason="needs QEMU")
def test_probe_accel_says_whether_qemu_starts():
    assert hostos.probe_accel("tcg") == ""
    assert hostos.probe_accel("nope") != ""                     # QEMU says why it won't


def test_doctor_on_windows_checks_whpx(monkeypatch, capsys):
    from wjtest.cli import doctor
    from wjtest import util
    monkeypatch.setattr(hostos, "whpx_available", lambda: False)
    assert doctor.windows_accel() is True
    assert "HypervisorPlatform" in capsys.readouterr().out
    monkeypatch.setattr(hostos, "whpx_available", lambda: True)
    monkeypatch.setattr(util, "have", lambda t: True)
    monkeypatch.setattr(hostos, "probe_accel", lambda a: "")
    assert doctor.windows_accel() is False
    assert "QEMU starts with it" in capsys.readouterr().out
    monkeypatch.setattr(hostos, "probe_accel", lambda a: "WHPX: No accelerator found, hr=c0350005")
    assert doctor.windows_accel() is True
    assert "won't start with it" in capsys.readouterr().out


# ---- administrators on Windows ------------------------------------------------

def test_whoami_groups_say_admin_and_elevated():
    elevated = ('"Everyone","Well-known group","S-1-1-0","Mandatory group, Enabled by default, Enabled group"\n'
                '"BUILTIN\\\\Administrators","Alias","S-1-5-32-544",'
                '"Mandatory group, Enabled by default, Enabled group, Group owner"\n')
    filtered = '"BUILTIN\\\\Administrators","Alias","S-1-5-32-544","Group used for deny only"\n'
    plain = '"BUILTIN\\\\Users","Alias","S-1-5-32-545","Mandatory group, Enabled by default, Enabled group"\n'
    assert hostos.parse_whoami_groups(elevated) == (True, True)
    assert hostos.parse_whoami_groups(filtered) == (True, False)     # an admin, not elevated: can elevate
    assert hostos.parse_whoami_groups(plain) == (False, False)


# ---- ConPTY's pieces that don't need Windows ----------------------------------------

def test_conpty_environment_block_and_command_line():
    from wjtest.host import conpty
    assert conpty.env_block({"b": "2", "A": "1", "Path": "C:\\x"}) == "A=1\0b=2\0Path=C:\\x\0\0"
    assert conpty.command_line(["C:\\Program Files\\x.exe", "a b", 'c"d']) == '"C:\\Program Files\\x.exe" "a b" c\\"d'
    if not hostos.WINDOWS:
        with pytest.raises(OSError, match="Windows"):
            conpty.ConPTY(["sh"])


# ---- what to type on Windows ---------------------------------------------------------

def test_engines_on_windows_give_winget_and_powershell(monkeypatch):
    from wjtest.catalog import engines
    from wjtest import util
    monkeypatch.setattr(hostos, "WINDOWS", True)
    monkeypatch.setattr(hostos, "MACOS", False)
    monkeypatch.setattr(hostos, "whpx_available", lambda: False)
    monkeypatch.setattr(util, "have", lambda t: False)
    monkeypatch.setattr(util, "engine", lambda **kw: None)
    q = engines.qemu()
    assert q["state"] == "unsupported" and "WSL2" in q["summary"]
    assert q["commands"][0].startswith("winget install") and "HypervisorPlatform" in q["commands"][1]
    # no winget (LTSC, Server): Docker's own installer, downloaded and run quietly
    d = engines.docker()
    assert d["state"] == "missing" and "Docker%20Desktop%20Installer.exe" in d["commands"][0]
    assert "--accept-license" in d["commands"][0] and any("winget isn't" in n for n in d["notes"])
    monkeypatch.setattr(util, "have", lambda t: t == "winget")
    assert engines.docker()["commands"] == ["winget install --id Docker.DockerDesktop -e"]
    monkeypatch.setattr(util, "have", lambda t: t == "docker")
    assert "Docker Desktop.exe" in engines.docker()["commands"][0]


def test_windows_finds_edge_for_pdfs_and_a_vnc_viewer(tmp_path, monkeypatch):
    from wjtest.reporting import pdf
    edge = tmp_path / "x86" / "Microsoft" / "Edge" / "Application" / "msedge.exe"
    edge.parent.mkdir(parents=True)
    edge.write_text("")
    monkeypatch.setenv("ProgramFiles(x86)", str(tmp_path / "x86"))
    monkeypatch.setenv("ProgramFiles", str(tmp_path / "pf"))
    monkeypatch.setattr(pdf.sys, "platform", "win32")
    monkeypatch.setattr(pdf.shutil, "which", lambda name: None)
    assert pdf._browser() == str(edge)
    tiger = tmp_path / "pf" / "TigerVNC" / "vncviewer.exe"
    tiger.parent.mkdir(parents=True)
    tiger.write_text("")
    assert hostos.vnc_viewer_windows() == str(tiger)


def test_os_release_parsed_and_system_said():
    rel = hostos.parse_os_release('PRETTY_NAME="Raspbian GNU/Linux 12"\nID=raspbian\nID_LIKE=debian\n# a comment\nbad line\n')
    assert rel == {"PRETTY_NAME": "Raspbian GNU/Linux 12", "ID": "raspbian", "ID_LIKE": "debian"}
    s = hostos.system()
    assert s["os"] in ("linux", "macos", "windows") and s["name"]
    assert set(s) == {"os", "id", "like", "name"}


def test_a_windows_process_with_no_console_starts_commands_without_windows(monkeypatch):
    # The tray (no console): tasklist and the like opened a console window on each call.
    import ctypes
    import subprocess
    import types
    for name, v in (("DETACHED_PROCESS", 8), ("CREATE_NEW_CONSOLE", 16), ("CREATE_NO_WINDOW", 0x08000000)):
        monkeypatch.setattr(subprocess, name, v, raising=False)
    seen = []
    monkeypatch.setattr(subprocess.Popen, "__init__", lambda self, *a, creationflags=0, **kw: seen.append(creationflags))
    monkeypatch.setattr(subprocess.Popen, "_wjtest_no_window", False, raising=False)
    monkeypatch.setattr(hostos, "WINDOWS", True)
    console = [1]
    monkeypatch.setattr(ctypes, "windll", types.SimpleNamespace(kernel32=types.SimpleNamespace(GetConsoleWindow=lambda: console[0])), raising=False)
    assert not hostos.hide_console_windows()                  # a console (a terminal's command): as it was
    console[0] = 0
    assert hostos.hide_console_windows() and not hostos.hide_console_windows()     # once
    subprocess.Popen(["tasklist"])
    subprocess.Popen(["x"], creationflags=subprocess.DETACHED_PROCESS | 0x200)    # its own choice kept
    assert seen == [0x08000000, 8 | 0x200]


def test_wjtest_runs_with_no_streams_as_under_pythonw(monkeypatch, capsys):
    # The Start menu's `pythonw -m wjtest ui`: no stdout or stderr, and the first message failed.
    import sys

    from wjtest import cli
    from wjtest import ui as wui
    for name in ("stdin", "stdout", "stderr"):
        monkeypatch.setattr(sys, name, None)
    cli.no_streams()
    wui.log("opening the UI in your browser")
    assert sys.stdout is not None and sys.stderr is not None and sys.stdin.read() == ""
