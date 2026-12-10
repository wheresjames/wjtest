"""A terminal on the computer itself (GET /host/terminal): for its own UI and its admins."""

import asyncio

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
