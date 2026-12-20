"""An Android device's details and files (mobile/devicefiles.py), and the device page's routes for them."""

import asyncio
import io
import shlex
import subprocess
import time
import types
import zipfile

import pytest

from wjtest.mobile import devicefiles as df

SERIAL = "R1ABC234XYZ"

DETAILS_OUT = """ro.product.manufacturer=samsung
ro.product.model=SM-T220
ro.product.device=gta7litewifi
ro.product.name=gta7litewifixx
ro.serialno=R1ABC234XYZ
ro.build.version.release=14
ro.build.version.sdk=34
ro.build.display.id=UP1A.231005.007
ro.build.version.security_patch=2025-05-01
ro.build.type=user
ro.build.fingerprint=samsung/gta7litewifi:14/user/release-keys
ro.product.cpu.abilist=arm64-v8a,armeabi-v7a,armeabi
ro.hardware=mt8768
ro.kernel.qemu=
persist.sys.locale=en-US
persist.sys.timezone=Europe/Berlin
@@wm
Physical size: 800x1340
Physical density: 213
@@mem
MemTotal:        2925836 kB
MemFree:          169052 kB
MemAvailable:     964620 kB
@@df
Filesystem       1K-blocks     Used Available Use% Mounted on
/dev/block/dm-51  23146480 16960260   6055148  74% /data/user/0
@@bat
Current Battery Service state:
  AC powered: false
  USB powered: true
  Wireless powered: false
  status: 2
  health: 2
  level: 92
  temperature: 280
@@ip
1: lo    inet 127.0.0.1/8 scope host lo\\       valid_lft forever
9: wlan0    inet 192.0.2.15/24 brd 192.0.2.255 scope global dynamic wlan0\\       valid_lft 83259sec
@@up
2915000.25 11000000.00
@@cpu
8
@@kernel
4.19.191-28847731
"""


def test_details_are_labelled_sections():
    got = {s["title"]: dict(s["rows"]) for s in df.parse_details(DETAILS_OUT, SERIAL)}
    assert got["Device"] == {"Make": "samsung", "Model": "SM-T220", "Device": "gta7litewifi", "Serial": SERIAL, "Connection": "USB"}
    assert got["Android"]["Version"] == "Android 14" and got["Android"]["API level"] == "34"
    assert got["Android"]["Kernel"] == "4.19.191-28847731" and got["Android"]["Security patch"] == "2025-05-01"
    assert got["Hardware"] == {"CPU": "arm64-v8a, armeabi-v7a, armeabi", "Cores": "8",
                               "Memory": "2.8 GB, 942 MB available", "Storage": "22.1 GB, 5.8 GB free"}
    assert got["Display"] == {"Size": "800x1340", "Density": "213 dpi"}
    assert got["Battery"] == {"Level": "92 %", "State": "charging", "Power": "USB", "Temperature": "28.0 °C", "Health": "good"}
    assert got["Network and uptime"] == {"IP addresses": "192.0.2.15 (wlan0)", "Up for": "33 d 17 h"}


def test_details_say_an_override_and_leave_out_what_is_missing():
    text = "ro.kernel.qemu=1\nro.product.model=sdk_gphone64\n@@wm\nPhysical size: 1080x2400\nOverride size: 720x1600\n" \
           "Physical density: 420\nOverride density: 320\n"
    got = {s["title"]: dict(s["rows"]) for s in df.parse_details(text, "emulator-5554")}
    assert got["Device"] == {"Model": "sdk_gphone64", "Serial": "emulator-5554", "Connection": "emulator"}
    assert got["Display"] == {"Size": "720x1600 (set; the screen is 1080x2400)", "Density": "320 dpi (set; the screen's is 420)"}
    assert "Battery" not in got and "Hardware" not in got


@pytest.mark.parametrize("serial,how", [("R1ABC234XYZ", "USB"), ("192.0.2.15:5555", "Wi-Fi (adb over the network)"),
                                        ("adb-R1ABC-x._adb-tls-connect._tcp", "Wi-Fi (adb over the network)"),
                                        ("emulator-5554", "emulator")])
def test_the_connection_by_serial(serial, how):
    assert df.connection(serial) == how


def test_a_listing_with_links_and_odd_names():
    """A link says where it leads, and whether that's a folder (the browser's tree shows it)."""
    text = ("41f8|3452|1651485171|./Alarms\r\n81b0|12582912|938443574|./a|b c.z64\n"
            "a1a4|11|1230735600|./bin\n2190|0|1|./null\na1a4|9|1|./hosts\n"
            "@L|d|./bin|/system/bin\n@L||./hosts|/etc/hosts\nfind: ./x: Permission denied\n")
    assert df.parse_ls(text) == [
        {"name": "Alarms", "kind": "d", "size": 3452, "mtime": 1651485171, "mode": 0o770, "link": "", "dir": False},
        {"name": "a|b c.z64", "kind": "f", "size": 12582912, "mtime": 938443574, "mode": 0o660, "link": "", "dir": False},
        {"name": "bin", "kind": "l", "size": 11, "mtime": 1230735600, "mode": 0o644, "link": "/system/bin", "dir": True},
        {"name": "hosts", "kind": "l", "size": 9, "mtime": 1, "mode": 0o644, "link": "/etc/hosts", "dir": False},
        {"name": "null", "kind": "o", "size": 0, "mtime": 1, "mode": 0o620, "link": "", "dir": False}]


@pytest.mark.parametrize("path,want", [("", "/"), ("/", "/"), ("sdcard", "/sdcard"), ("/a/../../b/./c/", "/b/c"), ("//x", "/x")])
def test_paths_stay_under_the_top(path, want):
    assert df.norm(path) == want


class Dev:
    """A device whose adb answers as told: {script part: CompletedProcess}; asked: what it ran."""

    def __init__(self, answers, phone=SERIAL):
        self.serial, self.env = phone or "emulator-5554", ""
        self.host = types.SimpleNamespace(phone=phone)
        self.answers, self.asked = answers, []

    def adb(self, *args, timeout=None):
        self.asked.append(args)
        r = next((r for k, r in self.answers.items() if k in args[-1]), subprocess.CompletedProcess(args, 0, b"", b""))
        if args[-1].endswith(f"; echo {df.RC}$?"):      # as adb exec-out: no exit status but the one the script says
            return subprocess.CompletedProcess(args, 0, (r.stdout or b"") + (r.stderr or b"") + f"\n{df.RC}{r.returncode}\n".encode(), b"")
        return r

    def shell(self, command, timeout=None):
        return self.adb("shell", command, timeout=timeout)


def ok(out=b"", rc=0, err=b""):
    return subprocess.CompletedProcess([], rc, out, err)


def script(asked) -> str:
    """A change's own script, without what reads its exit status."""
    s = asked[-1]
    assert s.startswith("{ ") and s.endswith(f"; }} 2>&1; echo {df.RC}$?")
    return s[2:-len(f"; }} 2>&1; echo {df.RC}$?")]


def test_who_reads_a_phone_an_emulator_and_an_app():
    phone, emu = Dev({}), Dev({}, phone="")
    df.ls(phone, "/sdcard")
    df.ls(emu, "/data")
    df.ls(phone, "/databases", app="com.example.notes")
    (_, a), (_, b), (_, c) = phone.asked[0], emu.asked[0], phone.asked[1]
    assert a.startswith("sh -c ") and "cd -- /sdcard " in shlex.split(a)[2]
    assert b.startswith("if su 0 true 2>/dev/null; then su 0 sh -c ") and "else sh -c " in b
    assert c.startswith("run-as com.example.notes sh -c ") and "cd -- ./databases " in shlex.split(c)[4]
    with pytest.raises(ValueError):
        df.ls(phone, "/", app="com.x; reboot")


@pytest.mark.parametrize("err,app,want", [
    (b"find: .: Permission denied\n", "", "/data: Android doesn't let the shell user read it (permission denied)"),
    (b"sh: cd: /data: No such file or directory\n", "", "/data: no such file or folder"),
    (b"run-as: package not debuggable: com.example.notes\n", "com.example.notes",
     "com.example.notes isn't debuggable: Android opens an app's own folder only for a debug build"),
    (b"run-as: unknown package: com.example.notes\n", "com.example.notes", "com.example.notes isn't installed")])
def test_a_folder_that_cant_be_read_says_why(err, app, want):
    with pytest.raises(df.ReadError, match=want.replace("(", r"\(").replace(")", r"\)")):
        df.ls(Dev({"find": ok(rc=1, err=err)}), "/data", app=app)


def test_a_file_is_read_with_its_size():
    dev = Dev({"head -c": ok(b"56\n127.0.0.1 localhost\x00\n")})
    assert df.cat(dev, "/etc/hosts", 10) == (b"127.0.0.1 ", 56)
    assert "head -c 10 " in shlex.split(dev.asked[0][1])[2]
    with pytest.raises(df.ReadError, match="is a directory"):
        df.cat(Dev({"head -c": ok(rc=4, err=b"is a directory\n")}), "/sdcard", 10)
    with pytest.raises(df.ReadError, match="no such file"):
        df.cat(Dev({"head -c": ok(rc=4, err=b"No such file\n")}), "/nope", 10)


def test_a_folder_download_is_its_contents():
    dev = Dev({}, phone="")
    dev.host.popen = lambda cmd: cmd
    cmd = df.tar_out(dev, "/sdcard/DCIM", app="")
    assert cmd.startswith("adb -s emulator-5554 exec-out ")
    assert "cd -- /sdcard/DCIM && tar -cf - ." in shlex.split(cmd)[4]


def _tar(files: dict[str, bytes]) -> bytes:
    import tarfile
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as t:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            t.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def test_the_routes(monkeypatch, tmp_path):
    from test_daemon import client_for, fake_command

    from wjtest import config
    from wjtest.daemon import server
    from wjtest.daemon.api import devices as dv
    layout = config.Layout(tmp_path)
    acted = []
    dev = Dev({"head -c": ok(b"5\nhello"), "find": ok(b"81a4|5|1|./a.txt\n")})

    def fake_device(self, request, act):
        acted.append(act)
        if act and request.headers.get("X-Holder") != "1":
            raise server.web.HTTPForbidden(text=f"{SERIAL} is bob's")
        return server.Caller("alice", admin=False), {"serial": SERIAL, "name": "tab"}, dev
    monkeypatch.setattr(dv.Routes, "_device", fake_device)
    monkeypatch.setattr(df, "details", lambda d: {"sections": [{"title": "Device", "rows": [["Model", "SM-T220"]]}], "emulator": False})

    class Proc:
        stdout = io.BytesIO(_tar({"./": b"", "./x/y.txt": b"yes"}))
        stderr = io.BytesIO(b"")

        def wait(self, timeout=None):
            return 0

        def poll(self):
            return 0
    asked_names = []
    monkeypatch.setattr(df, "tar_out", lambda d, p, a, names=(): asked_names.append(list(names)) or Proc())
    d = server.Daemon(layout, capacity_mb=1000, command=fake_command, ui_port=0)
    base = f"/api/v1/host-devices/{SERIAL}"

    async def go():
        c, h = await client_for(d)
        mine = {**h, "X-Holder": "1"}
        try:
            got = await (await c.get(f"{base}/details", headers=h)).json()
            assert got["sections"][0]["rows"] == [["Model", "SM-T220"]] and acted == [False]
            assert (await c.get(f"{base}/files/ls?path=/sdcard", headers=h)).status == 403     # not its holder
            got = await (await c.get(f"{base}/files/ls?path=/sdcard/../sdcard/", headers=mine)).json()
            assert got["path"] == "/sdcard" and got["entries"][0]["name"] == "a.txt"
            r = await c.get(f"{base}/files/cat?path=/a.txt&download=1", headers=mine)
            assert await r.read() == b"hello" and r.headers["X-File-Size"] == "5" and "a.txt" in r.headers["Content-Disposition"]
            assert (await c.get(f"{base}/files/ls?app=com.x;reboot", headers=mine)).status == 400
            dev.answers["find"] = ok(rc=1, err=b"find: .: Permission denied\n")
            r = await c.get(f"{base}/files/ls?path=/data", headers=mine)
            assert r.status == 404 and "permission denied" in await r.text()
            dev.answers["find"] = ok(b"41f8|0|1|./x\n")
            r = await c.get(f"{base}/files/zip?path=/sdcard", headers=mine)
            assert r.status == 200
            assert zipfile.ZipFile(io.BytesIO(await r.read())).read("sdcard/x/y.txt") == b"yes"
            # Some of its items only: each one there, by name.
            assert (await c.get(f"{base}/files/zip?path=/sdcard&name=x", headers=mine)).status == 200
            assert asked_names[-1] == ["x"]
            assert (await c.get(f"{base}/files/zip?path=/sdcard&name=nope", headers=mine)).status == 404
            assert (await c.get(f"{base}/files/zip?path=/sdcard&name=../etc", headers=mine)).status == 400
        finally:
            await c.close()
    asyncio.run(go())


# ---- changes ----------------------------------------------------------------------------------------

def test_a_file_is_sent_through_a_temporary_file_as_the_reading_user(tmp_path):
    f = tmp_path / "notes.txt"
    f.write_text("hi")
    app = Dev({})
    assert df.put(app, "/files", f, "notes.txt", app="com.example.notes") == "/files/notes.txt"
    push, sent = app.asked[0], script(app.asked[1])
    assert push[0] == "push" and push[1] == str(f) and push[2].startswith("/data/local/tmp/wjtest-up-")
    assert sent.startswith(f"cat -- {push[2]} | {{ run-as com.example.notes sh -c ")
    assert "cat > ./files/notes.txt" in sent and "@exists" in sent and sent.endswith(f"rm -f -- {push[2]}; (exit $rc)")
    phone = Dev({})
    df.put(phone, "/sdcard/Download", f, "notes.txt", replace=True)
    assert "@exists" not in script(phone.asked[1]) and "cat > /sdcard/Download/notes.txt" in script(phone.asked[1])


def test_a_file_there_already_is_not_replaced_unasked(tmp_path):
    f = tmp_path / "a.txt"
    f.write_text("x")
    dev = Dev({"cat --": ok(rc=5, err=b"@exists\n")})
    with pytest.raises(df.ChangeError, match="/sdcard/a.txt is there already"):
        df.put(dev, "/sdcard", f, "a.txt")
    assert dev.asked[-1][1].startswith("rm -f -- /data/local/tmp/wjtest-up-")     # the temporary file goes


def test_folders_are_made_renamed_and_removed():
    dev = Dev({}, phone="")
    assert df.mkdir(dev, "/sdcard/Download/new") == "/sdcard/Download/new"
    assert df.rename(dev, "/sdcard/Download/new", "old") == "/sdcard/Download/old"
    assert df.remove(dev, "/sdcard/Download/old") == "/sdcard/Download/old"
    inner = [shlex.split(script(a).split("then su 0 sh -c ", 1)[1].split("; else", 1)[0])[0] for a in dev.asked]
    assert inner[0].endswith("mkdir -- /sdcard/Download/new")
    assert inner[1].endswith("mv -- /sdcard/Download/new /sdcard/Download/old")
    assert inner[2].endswith("rm -rf -- /sdcard/Download/old")


@pytest.mark.parametrize("fn,args", [(df.remove, ("/sdcard",)), (df.remove, ("/",)), (df.remove, ("/", "com.example.notes")),
                                     (df.rename, ("/sdcard/a", "b/c")), (df.rename, ("/sdcard/a", "..")), (df.mkdir, ("/",)), (df.remove, ("/storage/emulated/0",)), (df.remove, ("/data/data",)),
                                     (df.mkdir, ("/sdcard/a\nb",)), (df.rename, ("/sdcard/a", "b\tc"))])
def test_what_isnt_changed(fn, args):
    dev = Dev({})
    with pytest.raises(ValueError):
        fn(dev, *args)
    assert dev.asked == []


def test_a_change_android_refuses_says_why():
    with pytest.raises(df.ChangeError, match="doesn't let the shell user change it"):
        df.mkdir(Dev({"mkdir": ok(rc=1, err=b"mkdir: '/data/x': Permission denied\n")}), "/data/x")
    with pytest.raises(df.ChangeError, match="read-only part of Android"):
        df.remove(Dev({"rm -rf": ok(rc=1, err=b"rm: /system/x: Read-only file system\n")}, phone=""), "/system/x")


def test_the_change_routes(monkeypatch, tmp_path):
    from test_daemon import client_for, fake_command

    from wjtest import config
    from wjtest.daemon import server
    from wjtest.daemon.api import devices as dv
    layout = config.Layout(tmp_path)
    dev = Dev({})

    def fake_device(self, request, act):
        assert act
        if request.headers.get("X-Holder") != "1":
            raise server.web.HTTPForbidden(text=f"{SERIAL} is bob's")
        return server.Caller(d.user, admin=False), {"serial": SERIAL, "name": "tab"}, dev
    monkeypatch.setattr(dv.Routes, "_device", fake_device)
    d = server.Daemon(layout, capacity_mb=1000, command=fake_command, ui_port=0)
    base = f"/api/v1/host-devices/{SERIAL}/files"

    async def go():
        c, h = await client_for(d)
        mine = {**h, "X-Holder": "1"}
        try:
            assert (await c.post(f"{base}/mkdir", json={"path": "/sdcard/x"}, headers=h)).status == 403
            got = await (await c.post(f"{base}/mkdir", json={"path": "/sdcard/x"}, headers=mine)).json()
            assert got == {"path": "/sdcard/x"}
            got = await (await c.post(f"{base}/rename", json={"path": "/sdcard/x", "to": "y"}, headers=mine)).json()
            assert got == {"path": "/sdcard/y"}
            r = await c.post(f"{base}/delete", json={"path": "/sdcard"}, headers=mine)
            assert r.status == 400 and "at the top" in await r.text()
            dev.answers["rm -rf"] = ok(rc=1, err=b"Permission denied")
            r = await c.post(f"{base}/delete", json={"path": "/sdcard/y"}, headers=mine)
            assert r.status == 409 and "permission denied" in await r.text()
            r = await c.post(f"{base}/upload", json={"path": "/sdcard", "upload": "u-nope"}, headers=mine)
            assert r.status in (404, 409) and "no upload" in await r.text()
            r = await c.post("/api/v1/uploads?name=a.txt", data=b"hello", headers={**mine, "Content-Type": "application/octet-stream"})
            uid = (await r.json())["id"]
            got = await (await c.post(f"{base}/upload", json={"path": "/sdcard/Download", "upload": uid, "app": ""}, headers=mine)).json()
            assert got == {"path": "/sdcard/Download/a.txt"} and dev.asked[-2][0] == "push"
            assert not (d.uploads_dir() / uid).exists()                       # on the device now: the spool is gone
            assert (await c.post(f"{base}/mkdir", json={"path": "/x", "app": "a;b"}, headers=mine)).status == 400
        finally:
            await c.close()
    asyncio.run(go())


def test_a_folder_that_cant_be_read_says_why_whatever_adb_returns():
    with pytest.raises(df.ReadError, match="doesn't let the shell user read it"):
        df.ls(Dev({"find": ok(err=b"find: '/data': Permission denied\n")}), "/data")
    assert df.ls(Dev({"find": ok()}), "/sdcard/empty") == []


def test_a_file_or_folder_is_moved_into_another_folder():
    dev = Dev({}, phone="")
    assert df.move(dev, "/sdcard/Download/a.txt", "/sdcard/Documents") == "/sdcard/Documents/a.txt"
    inner = shlex.split(script(dev.asked[-1]).split("then su 0 sh -c ", 1)[1].split("; else", 1)[0])[0]
    assert "[ -d /sdcard/Documents ]" in inner and "@exists" in inner and inner.endswith("mv -- /sdcard/Download/a.txt /sdcard/Documents/a.txt")
    assert df.move(dev, "/sdcard/a.txt", "/sdcard") == "/sdcard/a.txt" and len(dev.asked) == 1     # where it is: nothing done
    for bad in (("/sdcard/x", "/sdcard/x/y"), ("/sdcard/x", "/sdcard/x"), ("/storage/emulated/0", "/sdcard/x"), ("/sdcard", "/data")):
        with pytest.raises(ValueError):
            df.move(dev, *bad)
    with pytest.raises(df.ChangeError, match="is there already"):
        df.move(Dev({"mv --": ok(rc=5, err=b"@exists\n")}), "/sdcard/a", "/sdcard/b")
    app = Dev({})
    assert df.move(app, "/files/a", "/cache", app="com.example.notes") == "/cache/a"
    assert "mv -- ./files/a ./cache/a" in script(app.asked[-1])


def test_some_items_of_a_folder_are_tarred_by_name():
    dev = Dev({}, phone="")
    dev.host.popen = lambda cmd: cmd
    cmd = df.tar_out(dev, "/sdcard/DCIM", app="", names=["a b.jpg", "Camera"])
    inner = shlex.split(shlex.split(cmd)[4].split("; then ", 1)[1].split("; else", 1)[0])[4]
    assert inner == "cd -- /sdcard/DCIM && tar -cf - './a b.jpg' ./Camera"
    with pytest.raises(ValueError):
        df.tar_out(dev, "/sdcard", names=["../x"])


def test_a_big_upload_says_how_much_the_device_has(tmp_path, monkeypatch):
    dev = Dev({}, phone="")
    monkeypatch.setattr(df, "PROGRESS_FROM", 1)
    f = tmp_path / "big.bin"
    f.write_bytes(b"x" * 10)
    seen = []

    def adb(*a, timeout=0):
        if a[0] == "push":
            time.sleep(1.5)            # long enough to be asked once
            return ok(b"")
        if "stat -c %s" in a[1]:
            return ok(b"6\n")
        return ok(f"{df.RC}0\n".encode())
    dev.adb = adb
    assert df.put(dev, "/sdcard/Download", f, "big.bin", progress=seen.append) == "/sdcard/Download/big.bin"
    assert seen and seen[0] == 6
