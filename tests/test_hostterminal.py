"""A terminal on the computer itself (GET /host/terminal): for its own UI and its admins."""

import asyncio
import os

from wjtest import config

from test_daemon import client_for, daemon  # noqa: F401 (fixture)


def test_this_computers_own_user_gets_a_shell(daemon, monkeypatch):  # noqa: F811
    monkeypatch.setenv("SHELL", "/bin/sh")

    async def go():
        c, h = await client_for(daemon)
        try:
            info = await (await c.get("/api/v1/host/terminal/info", headers=h)).json()
            assert info["allowed"] and info["user"] == daemon.user and isinstance(info["sudo"], bool)
            ws = await c.ws_connect("/api/v1/host/terminal", headers=h)
            await ws.send_bytes(b"echo marker-$((6*7))\n")
            out = b""
            for _ in range(50):
                try:
                    msg = await asyncio.wait_for(ws.receive(), 2)
                except TimeoutError:
                    break
                if msg.data and isinstance(msg.data, bytes):
                    out += msg.data
                if b"marker-42" in out:
                    break
            assert b"marker-42" in out
            await ws.close()
        finally:
            await c.close()
    asyncio.run(go())


def test_it_can_be_turned_off(daemon):  # noqa: F811
    cfg = config.config_dir()
    cfg.mkdir(parents=True, exist_ok=True)
    (cfg / "config.toml").write_text('[node]\nhost_terminal = "off"\n')

    async def go():
        c, h = await client_for(daemon)
        try:
            info = await (await c.get("/api/v1/host/terminal/info", headers=h)).json()
            assert not info["allowed"] and "off" in info["why"]
            r = await c.get("/api/v1/host/terminal", headers=h)
            assert r.status == 403
        finally:
            await c.close()
    asyncio.run(go())


def test_who_may_open_one():
    from wjtest.daemon import server
    me = server.Caller("me", admin=True)
    phone = server.Caller("me", admin=True, device="phone")
    admin = server.Caller("ann", admin=True, remote=True)
    user = server.Caller("dev", admin=False, remote=True)
    assert server.shell_refusal(me, "admins", "n1") == ""                  # its own UI, here
    assert server.shell_refusal(admin, "admins", "n1") == ""               # its admins, from elsewhere
    assert "paired" in server.shell_refusal(phone, "admins", "n1")         # not a device on the network
    assert "with control" in server.shell_refusal(user, "admins", "n1")    # a computer with test only
    assert "off" in server.shell_refusal(me, "off", "n1")


def test_inside_wsl_it_offers_windows_powershell(daemon, monkeypatch, tmp_path):  # noqa: F811
    """A node inside WSL2 offers Windows' PowerShell beside the Linux shell
    (through interop); elsewhere it's refused. A script stands in for powershell.exe here."""
    from wjtest.host import hostos
    fake = tmp_path / "powershell.exe"
    fake.write_text("#!/bin/sh\necho \"fake-ps $*\"\nexec cat\n")
    fake.chmod(0o755)
    monkeypatch.setenv("SHELL", "/bin/sh")

    async def go():
        c, h = await client_for(daemon)
        try:
            info = await (await c.get("/api/v1/host/terminal/info", headers=h)).json()
            assert info["shells"] == ["sh"] or hostos.wsl() == 2
            if hostos.wsl() != 2:
                r = await c.get("/api/v1/host/terminal?shell=powershell", headers=h)
                assert r.status == 400 and "PowerShell" in await r.text()
            monkeypatch.setattr(hostos, "wsl", lambda: 2)
            monkeypatch.setattr(hostos, "WINDOWS_POWERSHELL", str(fake))
            info = await (await c.get("/api/v1/host/terminal/info", headers=h)).json()
            assert info["shells"] == ["sh", "powershell"]
            ws = await c.ws_connect("/api/v1/host/terminal?shell=powershell", headers=h)
            out = b""
            for _ in range(20):
                try:
                    msg = await asyncio.wait_for(ws.receive(), 2)
                except TimeoutError:
                    break
                if msg.data and isinstance(msg.data, bytes):
                    out += msg.data
                if b"fake-ps -NoLogo" in out:
                    break
            assert b"fake-ps -NoLogo" in out
            await ws.close()
        finally:
            await c.close()
    asyncio.run(go())


async def _frames(ws, until=None, tries=50):
    """(bytes the pty wrote, the text frames) until `until` is in the bytes, or it closes."""
    out, texts = b"", []
    for _ in range(tries):
        try:
            msg = await asyncio.wait_for(ws.receive(), 2)
        except TimeoutError:
            break
        if isinstance(msg.data, bytes):
            out += msg.data
        elif isinstance(msg.data, str):
            texts.append(msg.data)
        else:
            break
        if until and until in out:
            break
    return out, texts


def test_a_command_runs_instead_of_the_shell_and_says_its_exit_code(daemon, monkeypatch):  # noqa: F811
    """wjtest term --on <node> -- cmd: ?cmd= runs it (by the user's shell), ?exit=1 ends with
    {"exit": n}; without exit=1 (the UI's xterm.js, which would show it) no text frame comes."""
    import json
    from urllib.parse import quote
    monkeypatch.setenv("SHELL", "/bin/sh")

    async def go():
        c, h = await client_for(daemon)
        try:
            info = await (await c.get("/api/v1/host/terminal/info", headers=h)).json()
            assert info["cmd"] is True
            ws = await c.ws_connect(f"/api/v1/host/terminal?cmd={quote('echo out-$((6*7)); exit 3')}&exit=1", headers=h)
            out, texts = await _frames(ws)
            assert b"out-42" in out and texts == [json.dumps({"exit": 3})]
            await ws.close()
            ws = await c.ws_connect(f"/api/v1/host/terminal?cmd={quote('true')}", headers=h)
            out, texts = await _frames(ws)
            assert texts == []
            await ws.close()
            assert (await c.get("/api/v1/host/terminal?cmd=%20", headers=h)).status == 400
        finally:
            await c.close()
    asyncio.run(go())


def test_an_agent_needs_the_screen_permission_for_a_nodes_terminal_too(tmp_path, monkeypatch):
    import pytest
    from wjtest import agents
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    layout = config.Layout(tmp_path / "home")
    for path in ("/host/terminal", "/nodes/pi/host/terminal", "/nodes/pi/host/terminal/info"):
        with pytest.raises(agents.NotAllowed, match="screen"):
            agents.check_request("GET", path, layout, "claude:1", lambda k: True)
    agents.check_request("GET", "/nodes/pi/leases", layout, "claude:1", lambda k: True)


def _source_tar(files: dict[str, str]) -> bytes:
    import io
    import tarfile
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as t:
        for name, text in files.items():
            data = text.encode()
            info = tarfile.TarInfo(f"src/{name}")
            info.size = len(data)
            t.addfile(info, io.BytesIO(data))
    return buf.getvalue()


async def _read_until(ws, marker: bytes) -> bytes:
    out = b""
    for _ in range(50):
        try:
            msg = await asyncio.wait_for(ws.receive(), 2)
        except TimeoutError:
            break
        if msg.data and isinstance(msg.data, bytes):
            out += msg.data
        if marker in out:
            break
    return out


def test_a_copied_folder_is_the_terminals_while_it_lasts(daemon, monkeypatch):  # noqa: F811
    """wjtest term --on <node> --copy: the folder unpacked there, the shell started in it, and
    gone when the connection that brought it ends."""
    import json
    from pathlib import Path
    monkeypatch.setenv("SHELL", "/bin/sh")

    async def go():
        c, h = await client_for(daemon)
        try:
            info = await (await c.get("/api/v1/host/terminal/info", headers=h)).json()
            assert info["folder"]
            up = await (await c.post("/api/v1/uploads?name=source.tar", data=_source_tar({"hello.txt": "from-here"}),
                                     headers=h)).json()
            folder = await c.ws_connect(f"/api/v1/host/terminal/folder?name=notes&upload={up['id']}", headers=h)
            said = json.loads((await asyncio.wait_for(folder.receive(), 10)).data)
            path = Path(said["path"])
            assert (path / "hello.txt").read_text() == "from-here" and path.parent.name.startswith("notes-")
            ws = await c.ws_connect(f"/api/v1/host/terminal?cwd={path}", headers=h)
            await ws.send_bytes(b"cat hello.txt; echo; echo marker-$((6*7))\n")
            out = await _read_until(ws, b"marker-42")
            assert b"from-here" in out
            await ws.close()
            await folder.close()
            for _ in range(50):
                if not path.parent.exists():
                    break
                await asyncio.sleep(0.1)
            assert not path.parent.exists(), sorted(str(x.relative_to(path.parent)) for x in path.parent.rglob("*"))
            # A terminal only starts in a folder brought this way.
            assert (await c.get("/api/v1/host/terminal?cwd=/etc", headers=h)).status == 400
        finally:
            await c.close()
    asyncio.run(go())


def test_mapping_without_sshfs_says_what_to_do(daemon, monkeypatch):  # noqa: F811
    import json
    from wjtest.daemon.api import terminal
    monkeypatch.setattr(terminal.shutil, "which", lambda name: None)

    async def go():
        c, h = await client_for(daemon)
        try:
            folder = await c.ws_connect("/api/v1/host/terminal/folder?name=notes", headers=h)
            said = json.loads((await asyncio.wait_for(folder.receive(), 10)).data)
            assert "sshfs" in said["error"] and "--copy" in said["error"]
            await folder.close()
        finally:
            await c.close()
    asyncio.run(go())


def test_its_wjtest_is_the_daemons_own_ahead_of_an_older_one(daemon, monkeypatch, tmp_path):  # noqa: F811
    """The user's profile puts another wjtest first (an older one installed for them): in the
    terminal, `wjtest` is still this wjtestd's, run by its own interpreter."""
    import sys
    from pathlib import Path
    old = tmp_path / "old-bin"
    old.mkdir()
    (old / "wjtest").write_text("#!/bin/sh\necho old\n")
    (old / "wjtest").chmod(0o755)
    home = Path.home()
    profile = home / ".profile"
    had = profile.read_text() if profile.exists() else None
    profile.write_text(f'PATH="{old}:$PATH"\n')
    monkeypatch.setenv("SHELL", "/bin/sh")

    async def go():
        c, h = await client_for(daemon)
        try:
            for q in ("cmd=echo+at:$(command+-v+wjtest);+echo+marker-$((6*7))&exit=1", ""):
                ws = await c.ws_connect(f"/api/v1/host/terminal?{q}", headers=h)
                if not q:
                    await ws.send_bytes(b"echo at:$(command -v wjtest); echo marker-$((6*7))\n")
                out = (await _read_until(ws, b"marker-42")).decode()
                await ws.close()
                at = out.split("at:")[-1].split()[0]
                assert at == str(daemon.layout.state / "term-bin" / "wjtest"), out
                assert sys.executable in Path(at).read_text()
        finally:
            await c.close()
    try:
        asyncio.run(go())
    finally:
        if had is None:
            profile.unlink()
        else:
            profile.write_text(had)


def test_mapping_says_why_it_failed(daemon, monkeypatch, tmp_path):  # noqa: F811
    """sshfs that can't mount: its own words come back; a wjtestd without new privileges (its
    service's NoNewPrivileges) says so before trying, and points at --copy."""
    import json
    from wjtest.daemon.api import terminal
    fake = tmp_path / "bin"
    fake.mkdir()
    (fake / "sshfs").write_text("#!/bin/sh\necho 'fusermount3: mount failed: Operation not permitted' >&2\nexit 1\n")
    (fake / "sshfs").chmod(0o755)
    monkeypatch.setenv("PATH", f"{fake}:{os.environ['PATH']}")
    monkeypatch.setattr(terminal, "no_new_privileges", lambda: False)

    async def said():
        c, h = await client_for(daemon)
        try:
            folder = await c.ws_connect("/api/v1/host/terminal/folder?name=notes", headers=h)
            msg = await asyncio.wait_for(folder.receive(), 15)
            await folder.close()
            return json.loads(msg.data)
        finally:
            await c.close()
    got = asyncio.run(said())
    assert "Operation not permitted" in got["error"] and "sshfs didn't mount it" in got["error"]
    monkeypatch.setattr(terminal, "no_new_privileges", lambda: True)
    got = asyncio.run(said())
    assert "NoNewPrivileges" in got["error"] and "--copy" in got["error"]
