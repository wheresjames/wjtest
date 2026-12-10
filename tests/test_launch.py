"""Start: its checked input, the commands it runs in the guest, and
POST /start leasing a VM whose start brings the thing in (`wjtest open`)."""

import asyncio
import json
import os
import shutil
import subprocess
import time

import pytest

from wjtest.checks import launch
from wjtest.daemon import server

from test_daemon import client_for, daemon, wait_job  # noqa: F401 (fixture)
from test_layers import layered_image, need_qemu_img

M = "ubuntu-gnome"


def test_plans_are_checked():
    p = launch.plan({"action": "terminal", "git": "https://github.com/org/my-app.git", "ref": "v1.2"})
    assert p == {"action": "terminal", "git": "https://github.com/org/my-app.git", "ref": "v1.2", "dir": "~/my-app"}
    assert launch.plan({"action": "browser", "url": "https://example.com/a?b=1"})["url"] == "https://example.com/a?b=1"
    assert launch.repo_dir("git@github.com:org/thing.git") == "~/thing"
    assert launch.repo_dir("https://host/x/") == "~/x"
    assert launch.repo_dir("https://host/.hidden") == "~/hidden"
    for bad in ({"action": "nope"}, {"action": "terminal", "git": "/home/me/src"}, {"action": "terminal", "git": "-oProxy=x"},
                {"action": "terminal", "git": "https://h/r", "ref": "--upload-pack=x"},
                {"action": "terminal", "git": "https://h/r", "ref": "a..b"},
                {"action": "browser", "url": "file:///etc/passwd"}, {"action": "browser", "url": "https://x/\"; rm -rf ~"}):
        with pytest.raises(launch.LaunchError):
            launch.plan(bad)
    assert launch.open_argv("m/s", {"action": "terminal", "git": "https://h/r", "ref": "", "dir": "~/r"}) == \
        ["open", "m/s", "--git", "https://h/r", "--dir", "~/r"]
    assert launch.open_argv("m/s", {"action": "browser", "url": "https://x"}) == ["open", "m/s", "--url", "https://x"]


def test_paths_keep_the_home_folder_and_quote_the_rest():
    assert launch.home_path("~/my app") == "~/'my app'"
    assert launch.home_path("/tmp/x;y") == "'/tmp/x;y'"
    assert launch.terminal_command("~/app").startswith("cd ~/app 2>/dev/null ||")
    assert launch.open_url_windows_cmd("https://x/?a=50%") == '@echo off\r\nstart "" "https://x/?a=50%%"\r\n'


def _sh(script: str, home, env=None):
    return subprocess.run(["sh", "-s"], input=script, text=True, capture_output=True,
                          env={**os.environ, "HOME": str(home), **(env or {})})


@pytest.mark.skipif(not shutil.which("git"), reason="needs git")
def test_the_clone_script_clones_at_a_ref_and_keeps_what_is_there(tmp_path):
    src = tmp_path / "src"
    git = ["git", "-c", "user.email=t@t", "-c", "user.name=t"]
    subprocess.run(["git", "init", "-q", "-b", "main", str(src)], check=True)
    (src / "f").write_text("one\n")
    subprocess.run([*git, "-C", str(src), "commit", "-qam", "one", "--allow-empty"], check=True)
    subprocess.run([*git, "-C", str(src), "add", "f"], check=True)
    subprocess.run([*git, "-C", str(src), "commit", "-qm", "f"], check=True)
    subprocess.run([*git, "-C", str(src), "tag", "v1"], check=True)
    (src / "f").write_text("two\n")
    subprocess.run([*git, "-C", str(src), "commit", "-qam", "two"], check=True)
    home = tmp_path / "home"
    home.mkdir()
    r = _sh(launch.clone_script(str(src), "~/proj", "v1"), home)
    assert r.returncode == 0, r.stderr
    assert (home / "proj" / "f").read_text() == "one\n" and f"ready: {home}/proj" in r.stdout
    r = _sh(launch.clone_script(str(src), "~/proj"), home)
    assert r.returncode == 0 and "there already" in r.stdout


def test_a_url_opens_in_the_recorded_session_and_only_a_fresh_one_counts(tmp_path):
    home = tmp_path / "home"
    (home / ".cache/wjtest").mkdir(parents=True)
    env_file = home / ".cache/wjtest/session.env"
    env_file.write_text("export DISPLAY=':7'\n")
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    (bin_ / "xdg-open").write_text(f'#!/bin/sh\necho "$DISPLAY $1" > {tmp_path}/opened\n')
    (bin_ / "xdg-open").chmod(0o755)
    path = f"{bin_}:{os.environ['PATH']}"
    r = _sh(launch.open_url_linux("https://example.com/x?a=1&b=2"), home, {"PATH": path})
    assert r.returncode == 0, r.stderr
    for _ in range(50):
        if (tmp_path / "opened").exists():
            break
        time.sleep(0.05)
    assert (tmp_path / "opened").read_text() == ":7 https://example.com/x?a=1&b=2\n"
    if os.path.exists("/proc/uptime"):
        assert _sh(launch.SESSION_FRESH, home).returncode == 0
        old = time.time() - float(open("/proc/uptime").read().split()[0]) - 3600
        os.utime(env_file, (old, old))
        assert _sh(launch.SESSION_FRESH, home).returncode != 0


@need_qemu_img
def test_post_start_leases_a_vm_and_brings_it_in_once_it_runs(daemon):  # noqa: F811
    layered_image(daemon.layout, M, "v1")

    async def go():
        c, h = await client_for(daemon)
        try:
            for body, why in (({"action": "terminal", "git": "https://h/r"}, "on:"),
                              ({"action": "terminal", "git": "nope", "on": [M]}, "git repository"),
                              ({"action": "browser", "url": "https://x", "on": ["fedora-kde"]}, "isn't built"),
                              ({"action": "browser", "url": "https://x", "on": [f"{M}/default"]}, "machine's name")):
                r = await c.post("/api/v1/start", json=body, headers=h)
                assert r.status == 409 and why in await r.text(), (body, await r.text())
            r = await (await c.post("/api/v1/start", json={"action": "terminal", "git": "https://github.com/o/app",
                                                           "ref": "main", "on": [M]}, headers=h)).json()
            assert r["plan"]["dir"] == "~/app" and len(r["leases"]) == 1
            lease = r["leases"][0]
            assert lease["ref"].startswith(f"{M}/start-") and lease["info"]["start"]["git"] == "https://github.com/o/app"
            assert lease["info"]["vm_display"] == "headless" and lease["info"]["life"] == "temporary"
            j = await wait_job(c, h, lease["info"]["start_job"])
            assert j["argv"][:3] == ["vm", "up", lease["ref"]] and j["state"] == "done"
            for _ in range(100):
                lease = await (await c.get(f"/api/v1/leases/{lease['id']}", headers=h)).json()
                if lease["info"].get("setup_job"):
                    break
                await asyncio.sleep(0.05)
            j = await wait_job(c, h, lease["info"]["setup_job"])
            assert j["argv"] == ["open", lease["ref"], "--git", "https://github.com/o/app", "--dir", "~/app", "--ref", "main"]
            assert j["refs"] == [lease["ref"]] and j["title"].startswith("clone https://github.com/o/app (main)")
        finally:
            await c.close()
    asyncio.run(go())


# ---- files, installers, folders, checks, recipes -----------------------------------------

def test_file_plans_name_what_they_bring_and_who_can_take_it():
    p = launch.finish(launch.plan({"action": "install", "url": "https://x.org/dl/App_1.0_amd64.deb?x=1"}), "App_1.0_amd64.deb", False)
    assert p["dir"] == "~/Downloads/App_1.0_amd64.deb" and p["os"] == "linux" and p["src"] == "url"
    assert launch.fits(p, "windows", "desktop") == "App_1.0_amd64.deb is for linux"
    assert launch.fits(p, "linux", "desktop") == "" and launch.fits(p, "linux", "console") == "no desktop (console only)"
    assert launch.fits(p, "linux", "", container=True)          # no desktop in a container
    m = launch.finish(launch.plan({"action": "map", "path": "/home/me/src/proj", "writable": True}), "proj", True)
    assert m["dir"] == "~/proj" and launch.fits(m, "windows", "desktop") and not launch.fits(m, "linux", "", container=True)
    with pytest.raises(launch.LaunchError, match="need someone at the screen"):
        launch.finish(launch.plan({"action": "check", "path": "/x/app.flatpakref"}), "app.flatpakref", False)
    for name, os_ in (("setup.exe", "windows"), ("App.dmg", "macos")):       # Inno/NSIS .exe, .dmg: checked unattended
        assert launch.finish(launch.plan({"action": "check", "path": f"/x/{name}"}), name, False)["os"] == os_
    with pytest.raises(launch.LaunchError):
        launch.finish(launch.plan({"action": "install", "path": "/x/notes.txt"}), "notes.txt", False)
    with pytest.raises(launch.LaunchError):
        launch.plan({"action": "map", "url": "https://x/y"})
    with pytest.raises(launch.LaunchError):
        launch.plan({"action": "copy", "url": "https://x/y", "path": "/z"})
    assert launch.safe_name("../we ird;name.deb") == "we_ird_name.deb"
    c = launch.finish(launch.plan({"action": "check", "upload": "u-0123456789ab"}), "app.msi", False)
    assert launch.open_argv("w/s", c, "/spool/app.msi") == ["open", "w/s", "--file", "/spool/app.msi", "--name", "app.msi",
                                                            "--install", "--check"]
    assert launch.open_argv("container:x", m, dest="/work/proj") == ["open", "container:x", "--mount", "--dir", "/work/proj",
                                                                     "--from", "/home/me/src/proj"]


def test_install_and_start_takes_installers_and_archives_and_names_the_run_that_made_them(tmp_path):
    """run: installed (or unpacked) and started, checked as a run, then handed over; a run's
    artifact brings the run's [try] (its folder, by its run.json)."""
    run = tmp_path / "runs" / "app" / "20261210-1"
    (run / "artifacts" / "dist").mkdir(parents=True)
    (run / "run.json").write_text("{}")
    art = run / "artifacts" / "dist" / "app-linux.tar.gz"
    assert launch.run_dir_of(str(art)) == str(run) and launch.run_dir_of(str(tmp_path / "x.tar.gz")) == ""
    p = launch.finish(launch.plan({"action": "run", "path": str(art)}), art.name, False)
    p["run_dir"] = launch.run_dir_of(str(art))
    assert "os" not in p and launch.fits(p, "linux", "desktop") == "" and launch.fits(p, "linux", "console")
    assert launch.fits(p, "windows", "desktop") == "a tar archive on Windows: a .zip works"
    assert launch.fits(p, "linux", "", container=True)                         # a screen to hand over: VMs only
    assert launch.open_argv("m/s", p, str(art)) == ["open", "m/s", "--file", str(art), "--name", "app-linux.tar.gz",
                                                    "--install", "--check", "--hand-over", "--try-from", str(run)]
    assert launch.describe(p) == "install and start app-linux.tar.gz" and "run" in launch.MANUAL
    d = launch.finish(launch.plan({"action": "run", "path": "/x/App.dmg"}), "App.dmg", False)
    assert d["os"] == "macos" and launch.fits(d, "linux", "desktop") == "App.dmg is for macos"
    for name in ("notes.txt", "app.flatpakref"):
        with pytest.raises(launch.LaunchError):
            launch.finish(launch.plan({"action": "run", "path": f"/x/{name}"}), name, False)


def test_install_and_start_uses_the_runs_try_for_the_machines_system(tmp_path):
    from types import SimpleNamespace
    from wjtest.checks import installcheck
    (tmp_path / "run.json").write_text(json.dumps({"name": "app", "options": {
        "try": {"app": {"linux": "~/Applications/app-{os}/app", "windows": "~/app.exe"}, "args": ["-x"], "wait": "20s"},
        "install": {"windows": {"file": "*.exe", "args": "/S"}}}}))
    vm = lambda os_: SimpleNamespace(g=SimpleNamespace(os=os_, arch="x86_64", name="m"))  # noqa: E731
    t = installcheck.try_from_run(str(tmp_path), vm("linux"))
    assert (t.app, t.args, t.wait_s) == ("~/Applications/app-linux/app", ["-x"], 20)
    assert installcheck.try_from_run(str(tmp_path), vm("windows")).install_args == "/S"
    (tmp_path / "run.json").write_text(json.dumps({"options": {}}))
    assert installcheck.try_from_run(str(tmp_path), vm("linux")) is None


def test_the_guest_scripts_are_valid_shell():
    for script in (launch.fetch_script("https://x.org/a b.deb", "~/Downloads/a_b.deb"),
                   launch.install_script_linux("~/Downloads/a.deb", "a.deb"),
                   launch.install_script_linux("~/Downloads/a.rpm", "a.rpm"),
                   launch.install_script_linux("~/Downloads/A.AppImage", "A.AppImage"),
                   launch.install_script_linux("~/Downloads/a.flatpak", "a.flatpak"),
                   launch.install_script_linux("~/Downloads/a.snap", "a.snap"),
                   launch.open_linux("~/Downloads/x y.pdf"), launch.mount_script("~/proj", False), launch.SESSION_FRESH):
        r = subprocess.run(["sh", "-n"], input=script, text=True, capture_output=True)
        assert r.returncode == 0, (script, r.stderr)
    assert "mount -t virtiofs -o ro wjtest ~/proj" in launch.mount_script("~/proj", False)
    assert launch.open_windows_cmd(r"C:\Users\tester\Downloads\a.msi", install=True).startswith('@echo off\r\nstart "" msiexec /i')
    assert launch.windows_path("~/Downloads/a.msi") == r"C:\Users\tester\Downloads\a.msi"


def test_the_fetch_script_downloads_where_it_says(tmp_path):
    import http.server
    import threading
    (tmp_path / "srv").mkdir()
    (tmp_path / "srv" / "app.deb").write_bytes(b"x" * 1000)
    handler = lambda *a: http.server.SimpleHTTPRequestHandler(*a, directory=str(tmp_path / "srv"))  # noqa: E731
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        home = tmp_path / "home"
        home.mkdir()
        r = _sh(launch.fetch_script(f"http://127.0.0.1:{srv.server_port}/app.deb", "~/Downloads/app.deb"), home)
        assert r.returncode == 0, r.stderr
        assert (home / "Downloads" / "app.deb").stat().st_size == 1000 and "downloaded:" in r.stdout
    finally:
        srv.shutdown()


def test_virtiofs_args_and_a_mapped_vm_cant_be_suspended(tmp_path, monkeypatch):
    from wjtest.providers import qemu
    args = qemu.virtiofs_args("/run/x.sock", "6G")
    assert "memory-backend-memfd,id=wjmem,size=6G,share=on" in args and "vhost-user-fs-pci,chardev=wjfs,tag=wjtest" in args
    monkeypatch.setenv("WJTEST_VIRTIOFSD", "/nonexistent")
    monkeypatch.setattr(qemu.shutil, "which", lambda x: None)
    monkeypatch.setattr(qemu.os, "access", lambda p, m: False)
    assert qemu.virtiofsd() is None


def test_install_check_results_are_the_standard_shape(tmp_path):
    from wjtest.checks import installcheck
    c = installcheck._Checks(tmp_path)
    t0 = time.time()
    c.add("I1", "copied in", "PASS", t0, ["~/Downloads/a.deb"])
    c.add("I2", "installed", "FAIL", t0, ["exit status 100"])
    rc = installcheck._write(c, tmp_path, {"installer": "a.deb", "source": "/x/a.deb", "machine": "m/s", "os": "linux"})
    import json
    r = json.loads((tmp_path / "results.json").read_text())
    assert rc == 1 and [x["result"] for x in r["results"]] == ["PASS", "FAIL"] and "Failed" in (tmp_path / "report.md").read_text()
    from wjtest.reporting import model
    sec = model.checks_section(tmp_path)
    assert sec["status"] == "failed"


@need_qemu_img
def test_uploads_paths_and_maps_through_post_start(daemon, tmp_path, monkeypatch):  # noqa: F811
    from wjtest.providers import qemu
    layered_image(daemon.layout, M, "v1")
    (tmp_path / "proj").mkdir()
    (tmp_path / "proj" / "f.txt").write_text("hi")

    async def go():
        c, h = await client_for(daemon)
        try:
            r = await c.post("/api/v1/uploads?name=my app.deb", data=b"x" * 2048,
                             headers={**h, "Content-Type": "application/octet-stream"})
            up = await r.json()
            assert up["name"] == "my_app.deb" and up["bytes"] == 2048 and up["id"].startswith("u-")
            r = await (await c.post("/api/v1/start", json={"action": "install", "upload": up["id"], "on": [M]}, headers=h)).json()
            lease = r["leases"][0]
            assert r["plan"]["local"].endswith("/uploads/" + up["id"] + "/my_app.deb") and r["plan"]["os"] == "linux"
            r2 = await c.post("/api/v1/start", json={"action": "install", "upload": "u-000000000000", "on": [M]}, headers=h)
            assert r2.status == 409 and "no upload" in await r2.text()
            # A path of this computer; a map needs virtiofsd.
            r = await (await c.post("/api/v1/start", json={"action": "copy", "path": str(tmp_path / "proj"), "on": [M]},
                                    headers=h)).json()
            assert r["plan"]["is_dir"] and r["plan"]["dir"] == "~/proj"
            monkeypatch.setattr(qemu, "virtiofsd", lambda: None)
            r = await c.post("/api/v1/start", json={"action": "map", "path": str(tmp_path / "proj"), "on": [M]}, headers=h)
            assert r.status == 409 and "virtiofsd" in await r.text()
            monkeypatch.setattr(qemu, "virtiofsd", lambda: "/usr/libexec/virtiofsd")
            r = await (await c.post("/api/v1/start", json={"action": "map", "path": str(tmp_path / "proj"), "writable": True,
                                                           "on": [M]}, headers=h)).json()
            ml = r["leases"][0]
            assert ml["info"]["share"] == str(tmp_path / "proj") and ml["info"]["share_rw"] is True
            j = await wait_job(c, h, ml["info"]["start_job"])
            assert j["argv"][-3:] == ["--share", str(tmp_path / "proj"), "--share-rw"]
            # The install's setup job, then its upload goes once nothing waits for it.
            for _ in range(100):
                lease = await (await c.get(f"/api/v1/leases/{lease['id']}", headers=h)).json()
                if lease["info"].get("setup_job"):
                    break
                await asyncio.sleep(0.05)
            j = await wait_job(c, h, lease["info"]["setup_job"])
            assert j["argv"][:5] == ["open", lease["ref"], "--file", lease["info"]["start"]["local"], "--name"]
            for _ in range(50):
                if not (daemon.layout.state / "uploads" / up["id"]).exists():
                    break
                await asyncio.sleep(0.05)
            assert not (daemon.layout.state / "uploads" / up["id"]).exists()
        finally:
            await c.close()
    asyncio.run(go())


def test_start_recipes_are_saved_and_not_run_as_runs(daemon, monkeypatch, tmp_path):  # noqa: F811
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))

    async def go():
        c, h = await client_for(daemon)
        try:
            r = await c.put("/api/v1/recipes/try-app", json={"action": "install", "url": "https://x.org/app.deb",
                                                             "on": ["ubuntu-gnome"], "show": "screen"}, headers=h)
            assert r.status == 200, await r.text()
            got = {x["name"]: x for x in await (await c.get("/api/v1/recipes", headers=h)).json()}["try-app"]
            assert got["action"] == "install" and got["url"] == "https://x.org/app.deb" and got["on"] == ["ubuntu-gnome"]
            r = await c.post("/api/v1/recipes/try-app/run", headers=h)
            assert r.status == 409 and "Start recipe" in await r.text()
            r = await c.put("/api/v1/recipes/bad", json={"action": "install", "upload": "u-0123456789ab"}, headers=h)
            assert r.status == 409 and "isn't kept" in await r.text()
        finally:
            await c.close()
    asyncio.run(go())


def test_a_path_sent_on_to_a_node_is_a_file_of_this_computer(daemon, tmp_path):  # noqa: F811
    """POST /uploads/forward (Start on another computer, a path of this one): a folder isn't
    sent yet, a path that isn't a file here is refused, and so is a node that doesn't exist."""
    (tmp_path / "proj").mkdir()
    (tmp_path / "app.deb").write_bytes(b"x")

    async def go():
        c, h = await client_for(daemon)
        try:
            r = await c.post("/api/v1/uploads/forward", json={"path": str(tmp_path / "proj"), "node": "n1"}, headers=h)
            assert r.status == 409 and "folder" in await r.text()
            r = await c.post("/api/v1/uploads/forward", json={"path": str(tmp_path / "nope.deb"), "node": "n1"}, headers=h)
            assert r.status == 409 and "no such file" in await r.text()
            r = await c.post("/api/v1/uploads/forward", json={"path": str(tmp_path / "app.deb"), "node": "n1"}, headers=h)
            assert r.status == 404 and "no node n1" in await r.text()
        finally:
            await c.close()
    asyncio.run(go())


# ---- Start's Where: machines made by Start, environments' layers, staged starts ------------------

def test_a_machine_made_by_start_is_marked(tmp_path):
    from wjtest.catalog import machines
    from wjtest import ui
    name, path = machines.add("debian-13", desktop="xfce", name="st1", made_by="start")
    assert 'made_by = "start"' in path.read_text()
    assert machines.definitions()[name][0]["made_by"] == "start"
    with pytest.raises(ui.Fatal, match="made_by"):
        machines.add("debian-13", desktop="xfce", name="st2", made_by="someone")


@need_qemu_img
def test_post_start_takes_a_layer_or_an_image_and_refuses_bad_ones(daemon):  # noqa: F811
    layered_image(daemon.layout, M, "v1")

    async def go():
        c, h = await client_for(daemon)
        try:
            base = {"action": "terminal", "git": "https://github.com/o/app"}
            for on, why in (([{"machine": M, "layer": "tools-nothere"}], "layer"),
                            ([{"container": "debian-13-xfce", "image": "redis:7"}], "tools image"),
                            ([42], "a machine, container:")):
                r = await c.post("/api/v1/start", json={**base, "on": on}, headers=h)
                assert r.status == 409 and why in await r.text(), (on, await r.text())
            # vm:<machine> is the machine.
            r = await c.post("/api/v1/start", json={**base, "on": [f"vm:{M}"]}, headers=h)
            assert r.status == 200, await r.text()
            assert (await r.json())["leases"][0]["ref"].startswith(f"{M}/start-")
        finally:
            await c.close()
    asyncio.run(go())


@need_qemu_img
def test_a_staged_start_is_checked_then_starts_what_is_ready(daemon):  # noqa: F811
    layered_image(daemon.layout, M, "v1")

    async def go():
        c, h = await client_for(daemon)
        try:
            req = {"action": "terminal", "git": "https://github.com/o/app"}
            vm = {"where": "", "kind": "vm", "machine": M}
            for body, why in (({"mode": "x", "request": req, "picks": [vm]}, "mode"),
                              ({"request": req, "picks": []}, "picks"),
                              ({"request": req, "picks": [{**vm, "where": "n9"}]}, "no computer n9"),
                              ({"request": req, "picks": [{**vm, "kind": "lxc"}]}, "kind"),
                              ({"request": req, "picks": [{**vm, "env": "nope"}]}, "no environment nope"),
                              ({"request": req, "picks": [{"where": "", "kind": "docker", "make": {"blueprint": "debian-13", "arch": "x86_64"}}]}, "for a VM"),
                              ({"request": req, "picks": [{"where": "", "kind": "vm"}]}, "a machine, or make"),
                              ({"mode": "run", "request": {"git": "https://h/r"}, "picks": [vm]}, "which command"),
                              ({"request": {"action": "terminal", "git": "nope"}, "picks": [vm]}, "git repository")):
                r = await c.post("/api/v1/start/staged", json=body, headers=h)
                assert r.status == 409 and why in await r.text(), (body, await r.text())
            r = await c.post("/api/v1/start/staged", json={"request": req, "picks": [vm]}, headers=h)
            assert r.status == 200, await r.text()
            rec = await r.json()
            assert rec["id"].startswith("s-") and rec["picks"][0]["label"] == M
            for _ in range(200):
                rec = await (await c.get(f"/api/v1/start/staged/{rec['id']}", headers=h)).json()
                if rec["state"] in ("started", "failed"):
                    break
                await asyncio.sleep(0.05)
            assert rec["state"] == "started", rec
            [res] = rec["results"]
            assert res["w"] == "" and res["r"]["leases"][0]["ref"].startswith(f"{M}/start-")
            assert (await c.get("/api/v1/start/staged/s-00000000", headers=h)).status == 404
            # One that fails while being made ready (no such machine): listed, with why, and kept.
            r = await c.post("/api/v1/start/staged", json={"request": req, "picks": [{**vm, "machine": "gone"}]}, headers=h)
            bad = await r.json()
            for _ in range(200):
                bad = await (await c.get(f"/api/v1/start/staged/{bad['id']}", headers=h)).json()
                if bad["state"] in ("started", "failed"):
                    break
                await asyncio.sleep(0.05)
            assert bad["state"] == "failed" and "no machine gone" in bad["error"]
            listed = await (await c.get("/api/v1/start/staged", headers=h)).json()
            assert [x["id"] for x in listed] == [bad["id"], rec["id"]]
            assert all(not k.startswith("_") for x in listed for k in x)
        finally:
            await c.close()
        again = server.Daemon(daemon.layout, capacity_mb=1000, command=daemon.jobs.command, ui_port=0)
        assert again.staged[bad["id"]]["state"] == "failed" and again.staged[rec["id"]]["state"] == "started"
    asyncio.run(go())


def test_archives_are_unpacked_beside_them_one_folder_at_the_top_is_the_folder(tmp_path):
    """Start's copy and open of an archive: unpacked beside it, its terminal there; an archive
    of one folder (app-1.2/…) gives that folder, not app-1.2/app-1.2/."""
    import gzip
    import tarfile
    import zipfile
    home = tmp_path / "home"
    dl = home / "Downloads"
    dl.mkdir(parents=True)
    with tarfile.open(dl / "app-1.2.tar.gz", "w:gz") as t:          # one folder at its top
        (tmp_path / "app-1.2" / "bin").mkdir(parents=True)
        (tmp_path / "app-1.2" / "bin" / "app").write_text("x")
        t.add(tmp_path / "app-1.2", arcname="app-1.2")
    with zipfile.ZipFile(dl / "pics.zip", "w") as z:                # loose files
        z.writestr("a.png", "a")
        z.writestr("b.png", "b")
    (dl / "notes.txt.gz").write_bytes(gzip.compress(b"hello"))
    for name, check in (("app-1.2.tar.gz", lambda d: (d / "bin" / "app").is_file()),
                        ("pics.zip", lambda d: {p.name for p in d.iterdir()} == {"a.png", "b.png"}),
                        ("notes.txt.gz", lambda d: (d / "notes.txt").read_text() == "hello")):
        out = launch.unpack_dir(f"~/Downloads/{name}")
        r = _sh(launch.unpack_script(f"~/Downloads/{name}", out), home)
        assert r.returncode == 0, r.stderr
        d = home / out[2:]
        assert check(d) and "unpacked into" in r.stdout, (name, list(d.iterdir()))
        assert not list(dl.glob("*.wjtest-unpack"))
    assert _sh(launch.unpack_script("~/Downloads/pics.zip", "~/Downloads/pics"), home).returncode == 0   # again: fresh


def test_an_archive_start_unpacks_and_says_so():
    p = launch.finish(launch.plan({"action": "copy", "path": "/x/BrogueCE-macos.tar.gz"}), "BrogueCE-macos.tar.gz", False)
    assert p["unpack"] == p["cwd"] == "~/Downloads/BrogueCE-macos" and launch.describe(p) == "unpack BrogueCE-macos.tar.gz"
    assert launch.open_argv("m/l-1", p, "/x/BrogueCE-macos.tar.gz")[-1] == "--unpack"
    p = launch.finish(launch.plan({"action": "openfile", "path": "/x/a.gz"}), "a.gz", False)
    assert launch.fits(p, "windows", "") and not launch.fits(p, "linux", "xfce")
    assert not launch.fits(launch.finish(launch.plan({"action": "copy", "path": "/x/a.zip"}), "a.zip", False), "windows", "")
    plain = launch.finish(launch.plan({"action": "copy", "path": "/x/notes.txt"}), "notes.txt", False)
    assert "unpack" not in plain and plain["cwd"] == "~/Downloads"
    assert launch.archive_ext("x.TGZ") == ".tgz" and launch.archive_ext("x.tar.gz") == ".tar.gz" and not launch.archive_ext(".gz")
