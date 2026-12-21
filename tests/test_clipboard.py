"""The screen's clipboard menu (screen/clipboard.py): what's asked of a desktop session, by a
stand-in for its tools, and who may ask."""

import asyncio
import os
import subprocess

import pytest

from wjtest import RECIPES, agents, config
from wjtest.catalog import guests, guesttools
from wjtest.providers import qemu
from wjtest.screen import clipboard

pytest.importorskip("aiohttp")
from test_daemon import client_for, daemon  # noqa: E402, F401

M = "ubuntu-gnome"

TEXT = "größe € 😀\n\ttabs '\"$`\\ end\n"


class Here:
    """This computer as a machine: the Linux script with stand-ins for xclip and wl-clipboard."""

    def __init__(self, tmp_path, session, tools):
        self.bin, self.env = tmp_path / "bin", tmp_path / "session.env"
        self.bin.mkdir()
        for t in ("sh", "grep", "mktemp", "rm", "base64", "timeout", "wc", "cat"):
            (self.bin / t).symlink_to(subprocess.run(["which", t], capture_output=True, text=True).stdout.strip())
        kept = tmp_path / "kept"
        for t in tools:
            reads = {"xclip": 'case " $* " in *" -out "*)', "wl-paste": "case x in x)", "wl-copy": "case x in y)"}[t]
            (self.bin / t).write_text(f'#!/bin/sh\n{reads} [ -s {kept} ] || exit 1; cat {kept};; *) cat >{kept};; esac\n')
            (self.bin / t).chmod(0o755)
        if session is not None:
            self.env.write_text("".join(f"export {k}='{v}'\n" for k, v in session.items()))

    def run(self, do, text=""):
        env = {"PATH": str(self.bin), "HOME": os.environ.get("HOME", "/")}
        return clipboard._run([str(self.bin / "sh"), "-s"], clipboard._fill(clipboard.LINUX, do, text, ENV=str(self.env)), env)


@pytest.mark.skipif(os.name == "nt" or os.uname().sysname != "Linux", reason="the Linux script")
@pytest.mark.parametrize("session, tools", [({"DISPLAY": ":0"}, ["xclip"]),
                                            ({"DISPLAY": ":0", "WAYLAND_DISPLAY": "wayland-0"}, ["wl-copy", "wl-paste"])])
def test_text_goes_and_comes_back_unchanged(tmp_path, session, tools):
    on = Here(tmp_path, session, tools)
    assert clipboard.state(on) == {"ok": True, "why": "", "missing": False}
    assert clipboard.get(on) == ""                         # empty: no text, not a failure
    clipboard.put(on, TEXT)
    assert clipboard.get(on) == TEXT
    (tmp_path / "kept").write_text("x" * (clipboard.LIMIT + 1))
    with pytest.raises(clipboard.ClipboardError, match="more than"):
        clipboard.get(on)


@pytest.mark.skipif(os.name == "nt" or os.uname().sysname != "Linux", reason="the Linux script")
@pytest.mark.parametrize("session, why, missing", [(None, "no desktop session", False), ({}, "no desktop session", False),
                                                   ({"DISPLAY": ":0"}, "xclip", True), ({"WAYLAND_DISPLAY": "w"}, "wl-clipboard", True)])
def test_a_desktop_that_cant_says_why(tmp_path, session, why, missing):
    s = clipboard.state(Here(tmp_path, session, []))
    assert not s["ok"] and why in s["why"] and s["missing"] is missing


def test_the_scripts_are_whole_and_the_text_is_in_no_command_line(monkeypatch, tmp_path):
    for script in (clipboard.LINUX, clipboard.MACOS):
        for do in ("state", "set", "get"):
            s = clipboard._fill(script, do, TEXT, ENV="/x", SESSION="")
            assert "@" not in s and subprocess.run(["sh", "-n"], input=s, text=True).returncode == 0
    asked = []
    monkeypatch.setattr(clipboard, "_run", lambda argv, script, env=None: asked.append((argv, script)) or "")
    clipboard.put(clipboard.container("docker", "c1"), "secret")
    vm = qemu.VM(guests.load("windows11", config.Layout(tmp_path / "h")), config.Layout(tmp_path / "h"))
    monkeypatch.setattr(vm, "argv", lambda cmd: ["ssh", cmd])
    clipboard.put(clipboard.machine(vm), "secret")
    for argv, script in asked:
        assert "secret" not in " ".join(argv) and "c2VjcmV0" not in " ".join(argv) and "c2VjcmV0" in script and "@DATA@" not in script


def test_the_tools_bring_what_it_needs_and_a_built_machine_keeps_its_account():
    assert "wjtest_clipboard_tools() {" in guesttools._source(False)
    own = guesttools.built_in_script()
    assert subprocess.run(["sh", "-n"], input=own, text=True).returncode == 0
    assert "chpasswd" not in own and "authorized_keys" not in own and guesttools.version() in own
    assert "clipboard.sh" in (RECIPES / "setup/linux.sh").read_text()


def test_the_api_is_for_whoever_may_type_there(daemon, monkeypatch):  # noqa: F811
    g = guests.load(f"{M}/dbg", daemon.layout)
    g.instance.mkdir(parents=True)
    (g.instance / "instance.json").write_text('{"life": "kept"}')
    kept = {}
    monkeypatch.setattr(clipboard, "state", lambda on: {"ok": True, "why": "", "missing": False})
    monkeypatch.setattr(clipboard, "put", lambda on, text: kept.update(text=text))
    monkeypatch.setattr(clipboard, "get", lambda on: kept["text"])
    at = f"/api/v1/instances/{M}/dbg/clipboard"

    async def go():
        c, h = await client_for(daemon)
        try:
            assert (await c.get(at, headers=h)).status == 409                 # not running
            monkeypatch.setattr(daemon, "_running", lambda g: True)
            assert (await (await c.get(at, headers=h)).json())["ok"]
            assert (await c.post(f"{at}/set", json={"text": TEXT}, headers=h)).status == 200
            r = await c.post(f"{at}/get", headers=h)
            assert (await r.json())["text"] == TEXT and r.headers["Cache-Control"] == "no-store"
            assert (await c.post(f"{at}/set", json={"text": ""}, headers=h)).status == 400
            assert (await c.post(f"{at}/set", json={"text": "x" * (clipboard.LIMIT + 1)}, headers=h)).status == 409

            def failing(on):
                raise clipboard.ClipboardError("no-session")
            monkeypatch.setattr(clipboard, "get", failing)
            r = await c.post(f"{at}/get", headers=h)
            assert r.status == 409 and "no desktop session" in await r.text()
            from wjtest.daemon.api import instances
            monkeypatch.setattr(instances, "may_input", lambda c, lease: False)
            for method, path in (("GET", at), ("POST", f"{at}/get"), ("POST", f"{at}/set")):
                assert (await c.request(method, path, json={"text": "x"}, headers=h)).status == 403
        finally:
            await c.close()
    asyncio.run(go())


def test_an_agent_uses_only_its_own_machines_clipboard(tmp_path):
    layout = config.Layout(tmp_path / "h")
    for do in ("get", "set"):
        for path in (f"/instances/{M}/dbg/clipboard/{do}", f"/docker/containers/c1/clipboard/{do}"):
            agents.check_request("POST", path, layout, "a/b", lambda key: True)
            with pytest.raises(agents.NotAllowed):
                agents.check_request("POST", path, layout, "a/b", lambda key: False)
