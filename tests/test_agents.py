"""AI agents: what wjtest knows them by, what they may do, and what the command line gives them
(docs/agents.md)."""

import asyncio
import json
import sys

import pytest

from test_daemon import client_for
from wjtest import agents
from wjtest.catalog import aliases
from wjtest.cli import dispatch as cli, clihelp
from wjtest import config
from wjtest.containers import envs
from wjtest.catalog import machines
from wjtest.cli import plans, screencmds
from wjtest import ui
from wjtest.daemon import server
from wjtest.daemon.leases import CLIENT

ME, OTHER = "claude-code:11111111", "codex:22222222"
M = "ubuntu-gnome"
ON, OFF = {"X-Wjtest-Agent": ME}, {}


@pytest.fixture
def layout():
    lay = config.Layout()
    lay.init()
    return lay



# ---- who, and the rules ------------------------------------------------------------------------

def test_agents_are_known_by_their_environment():
    assert agents.current({}) == ""
    assert agents.current({"CLAUDECODE": "1", "CLAUDE_CODE_SESSION_ID": "abcdef0123456"}) == "claude-code:abcdef01"
    assert agents.current({"WJTEST_AGENT": "my bot", "CLAUDECODE": "1"}) == "my-bot"
    assert agents.current({"WJTEST_AGENT": "off", "CLAUDECODE": "1"}) == ""
    assert agents.current({"AI_AGENT": "thing"}) == "thing"
    # AI_AGENT's name without its version (claude-code_2-1-341_agent); a falsy one says nothing
    assert agents.current({"AI_AGENT": "claude-code_2-1-341_agent"}) == "claude-code"
    assert agents.current({"AI_AGENT": "goose@1.2.3"}) == agents.current({"AI_AGENT": "goose@1.3.0"}) == "goose"
    assert agents.current({"AI_AGENT": "0"}) == ""
    assert agents.current({"COPILOT_AGENT_SESSION_ID": "s-0123456789"}) == "copilot:23456789"
    assert agents.current({"CODEX_CI": "1"}) == "codex"
    # AGENT (another proposal's): only an agent program's name, the word is too common for more
    assert agents.current({"AGENT": "amp"}) == "amp" and agents.current({"AGENT": "jenkins"}) == ""
    env = {"CLAUDECODE": "1", "PATH": "x", "WJTEST_AGENT": "a"}
    agents.forget_environment(env)
    assert env == {"PATH": "x"}
    assert "WJTEST_AGENT" not in server.session_env({"WJTEST_AGENT": "a", "WJTEST_VM_CPUS": "2"})


FREE = ["run --on host -- x", "jobs", "leases", "lease m", "vm list", "vm up m/x --on setup", "vm create m", "machine add debian-13",
        "machine list", "container build xfce", "container list", "container tools xfce cmake", "env set new cmake", "env list",
        "alias set new xfce", "image list", "image gc --dry-run", "runs", "runs show r", "check m", "test", "ssh m/x -- rm -rf /",
        "click m/x 1 2", "agent-info", "doctor", "storage", "locations", "where m", "daemon status", "blueprint list", "vm tools e@m"]
REFUSED = {
    "others": ["clean", "image gc", "image rm m 1", "container rm xfce", "container rm-image xfce 1", "container tools --rm k",
               "machine remove m", "vm rm m", "layer rm m l", "env rm mine", "env off mine t", "blueprint delete b",
               "container stop c", "release m/x --force"],
    "change": ["vm update m", "env set mine cmake", "alias set old xfce", "alias rm old", "container update xfce",
               "container make-current xfce 1", "locations order a", "layer note m l x", "blueprint import x"],
    "keep": ["vm up m/x --on setup --keep", "vm keep m/x on", "extend l-1"],
    "screen": ["ui", "tray", "lease realpc", "ssh realpc", "shot realpc", "run --on realpc -- x", "vm up realpc"],
    "admin": ["share on", "lan on", "paired allow x", "node rm x", "paired code", "daemon stop", "service install", "pair", "dev reload",
              "--local run --on host -- x", "physical enable", "screen password x", "doctor install qemu", "image push n m", "cert rotate"],
}


def test_what_an_agent_may_run(layout, monkeypatch):
    envs.set_user_env("mine", {"toolsets": ["git"], "packages": []})
    aliases.set_alias("old", "debian-13-xfce")
    monkeypatch.setattr(agents, "is_physical", lambda ref: ref.startswith("realpc"))
    for line in FREE:
        agents.check(line.split(), layout, ME)
    for perm, lines in REFUSED.items():
        for line in lines:
            with pytest.raises(agents.NotAllowed, match=f"agent allow {perm} ") as e:
                agents.check(line.split(), layout, ME)
            assert e.value.code == 77, line
            agents.check(line.split(), layout, "")                # a person: anything
        agents.allow(layout, perm, 60)
        for line in lines:
            if perm != "others" or "--force" not in line:
                agents.check(line.split(), layout, ME)
        agents.deny(layout, perm)


def test_recipes_an_agent_saves_or_removes(layout, monkeypatch):
    """A new recipe is an agent's own; saving over the user's, or removing their pack
    repository, is the user's to allow."""
    from wjtest.run import recipes
    recipes.save("users", {"git": "https://e.com/x.git", "command": "make"})
    agents.check(["run", "--save", "fresh", "--on", "host", "--", "make"], layout, ME)
    with pytest.raises(agents.NotAllowed, match="agent allow change "):
        agents.check(["run", "--save", "users", "--on", "host", "--", "make"], layout, ME)
    agents.record(["run", "--save", "fresh", "--on", "host", "--", "make"], layout, ME)
    recipes.save("fresh", {"git": "https://e.com/x.git", "command": "make"})
    agents.check(["run", "--save=fresh", "--", "make"], layout, ME)             # its own, again
    with pytest.raises(agents.NotAllowed, match="agent allow others "):
        agents.check(["recipes", "remove", "packs"], layout, ME)
    agents.record(["recipes", "add", "https://e.com/wjtest-packs.git"], layout, ME)
    agents.check(["recipes", "remove", "packs"], layout, ME)
    def own(key):
        return agents.owns(layout, ME, key)
    agents.check_request("POST", "/recipes/users/preview", layout, ME, own)
    agents.check_request("PUT", "/recipes/new-one", layout, ME, own)
    agents.check_request("PUT", "/recipes/fresh", layout, ME, own)
    for method in ("PUT", "DELETE"):
        with pytest.raises(agents.NotAllowed):
            agents.check_request(method, "/recipes/users", layout, ME, own)


def test_its_own_things(layout):
    agents.made(layout, ME, f"machine:{M}", "env:mine", "container:c1")
    agents.check(["machine", "remove", M], layout, ME)
    agents.check(["container", "stop", "c1"], layout, ME)
    with pytest.raises(agents.NotAllowed):
        agents.check(["machine", "remove", M], layout, OTHER)      # another agent's
    machines.remove(M)
    with pytest.raises(agents.NotAllowed):                         # the next one of that name isn't its
        agents.check(["machine", "remove", M], layout, ME)
    envs.set_user_env("mine", {"toolsets": ["git"], "packages": []})
    agents.check(["env", "rm", "mine"], layout, ME)


def test_permissions_end_and_agents_cant_give_them(layout, monkeypatch, capsys):
    agents.allow(layout, "others", 60)
    now = agents.time.time()
    monkeypatch.setattr(agents.time, "time", lambda: now + 61)
    assert not agents.allowed(layout, "others")
    assert cli.main(["agent", "allow", "change"]) == 0 and agents.allowed(layout, "change")
    assert cli.main(["agent", "limits", "--vms", "1", "--hours", "0.5"]) == 0 and agents.limits() == (1, 0.5)
    monkeypatch.setenv("WJTEST_AGENT", "bot")
    for args in (["allow", "admin"], ["deny", "change"], ["limits", "--vms", "9"]):
        assert cli.main(["agent", *args]) == 77
    assert agents.limits() == (1, 0.5) and not agents.allowed(layout, "admin")
    assert cli.main(["agent", "status"]) == 0


def test_a_name_used_again_is_whoevers_made_it(layout, monkeypatch):
    agents.made(layout, ME, "image:debian-13-xfce", "container:c1", "env:mine", "alias:w")
    agents.made(layout, "", "container:c1")                        # a person's now
    assert not agents.owns(layout, ME, "container:c1")
    monkeypatch.setattr(envs, "_all_layers", lambda *a: [], raising=False)
    monkeypatch.setattr(envs.subprocess, "run", lambda *a, **k: envs.subprocess.CompletedProcess(a, 0, "", ""))
    envs.clear_target("docker", "debian-13-xfce")
    assert not agents.owns(layout, ME, "image:debian-13-xfce")
    envs.set_user_env("mine", {"toolsets": ["git"], "packages": []})
    envs.remove_user_env("mine")
    aliases.set_alias("w", M)
    aliases.remove("w")
    assert agents.list_made(layout) == []


# ---- wjtestd ------------------------------------------------------------------------------------

def test_wjtestd_holds_agents_to_it(layout, monkeypatch):
    from test_daemon import fake_running
    fake_running(layout, M)                 # stopping it is stopping something (none running: nothing to ask)

    async def go():
        d = server.Daemon(layout, capacity_mb=64000, ui_port=0)
        sent = []
        monkeypatch.setattr(d, "submit_command", lambda argv, *a, **k: sent.append(argv) or {"id": "j"})
        c, h = await client_for(d)
        me = {**h, **ON}

        async def ask(method, path, headers, **kw):
            r = await c.request(method, "/api/v1" + path, headers=headers, **kw)
            return r.status, await r.text(), r.headers.get("X-Wjtest-Code")
        try:
            for method, path in (("DELETE", f"/machines/{M}"), ("DELETE", f"/images/{M}"), ("POST", "/daemon/stop"), ("POST", "/lan"),
                                 ("DELETE", "/containers/debian-13-xfce"), ("POST", "/storage/clean"), ("PUT", "/aliases/x"),
                                 ("POST", f"/instances/{M}/default/kill"), ("POST", f"/instances/{M}/default/input"), ("POST", "/paired"),
                                 ("DELETE", "/leases/l-1"), ("POST", "/some/new/thing"), ("POST", "/nodes/n1/paired"),
                                 ("POST", f"/instances/{M}/x/keep"), ("POST", "/host/screen/lease"),
                                 ("POST", f"/instances/{M}/x/ports"), ("PUT", f"/instances/{M}/x/ports/network"),
                                 ("POST", f"/nodes/n1/instances/{M}/x/ports"), ("DELETE", "/docker/containers/c/ports/80")):
                st, text, code = await ask(method, path, me, json={})
                assert (st, code) == (403, "refused") and "AI agent" in text, (path, st, text)
            for argv in (["vm", "rm", M], ["vm", "kill", M], ["container", "rm", "debian-13-xfce"], ["clean"]):
                assert (await ask("POST", "/jobs", me, json={"argv": argv}))[0] == 403
                assert (await ask("POST", "/jobs", h, json={"argv": argv}))[0] == 200    # the user's own
            assert (await ask("POST", "/jobs", me, json={"argv": ["vm", "create", M], "force": True}))[0] == 403
            assert (await ask("POST", "/jobs", me, json={"argv": ["vm", "create", M]}))[0] == 200
            # its own lease, and nobody else's
            token = CLIENT.set({"agent": ME})
            mine, _ = d.leases.request(f"qemu:{M}", d.user, max_s=8 * 3600)
            CLIENT.reset(token)
            theirs, _ = d.leases.request(f"qemu:{M}", d.user)
            assert d.agent_owns(ME, f"vm:{mine.ref}") and not d.agent_owns(ME, f"vm:{theirs.ref}")
            assert not d.agent_owns(OTHER, f"vm:{mine.ref}")
            assert (await ask("POST", f"/instances/{mine.ref}/kill", me))[0] == 200
            assert (await ask("POST", f"/instances/{theirs.ref}/kill", me))[0] == 403
            assert (await ask("DELETE", f"/leases/{theirs.id}", me))[0] == 403
            assert (await ask("POST", "/jobs", me, json={"argv": ["vm", "kill", theirs.ref]}))[0] == 403
            assert (await ask("DELETE", f"/leases/{mine.id}", me))[0] == 200
            # allowed by the user
            agents.allow(layout, "others", 60)
            assert (await ask("POST", f"/instances/{theirs.ref}/kill", me))[0] == 200
            # an alias that's the user's isn't moved by adding a machine
            aliases.set_alias("work", M)
            st, text, _ = await ask("POST", "/machines", me, json={"from": "debian-13", "desktop": "console", "name": "m9", "alias": "work"})
            assert st == 403 and machines.load_settings("m9") is None and aliases.table()["work"] == M
            st, text, _ = await ask("POST", "/machines", me, json={"from": "debian-13", "desktop": "console", "name": "m9", "build": False})
            assert st == 200 and d.agent_owns(ME, "machine:m9"), text
            assert (await ask("DELETE", "/machines/m9", me))[0] == 200 and not d.agent_owns(ME, "machine:m9")
        finally:
            await c.close()
    asyncio.run(go())


def test_an_agents_vms_are_few_and_for_a_while(layout):
    async def go():
        d = server.Daemon(layout, capacity_mb=64000, ui_port=0)
        d.leases.per_user = 0
        config.set_setting("agents", "max_vms", "2")
        config.set_setting("agents", "max_hours", "1")
        token = CLIENT.set({"agent": ME})
        a, _ = d.leases.request(f"qemu:{M}", "u", max_s=8 * 3600)
        d.leases.request(f"qemu:{M}", "u")
        assert a.max_s == 3600
        third, _ = d.leases.request(f"qemu:{M}", "u")                          # waits its turn
        fourth, _ = d.leases.request(f"qemu:{M}", "u")
        assert (third.state, fourth.state) == ("queued", "queued")
        with pytest.raises(agents.NotAllowed, match="no time limit"):
            d.leases.request(f"qemu:{M}", "u", instance="default", kept=True)
        with pytest.raises(agents.NotAllowed, match="own screen"):
            d.leases.request("host:screen", "u")
        CLIENT.reset(token)
        b, _ = d.leases.request(f"qemu:{M}", "u", max_s=8 * 3600)               # a person's: not behind them
        assert b.max_s == 8 * 3600 and b.state == "active"
        ev = d.leases.release(a, "released")                                    # room again: the first in line
        assert [(e.kind, e.lease.id) for e in ev if e.kind == "granted"] == [("granted", third.id)]
        assert fourth.state == "queued"
        token = CLIENT.set({"agent": "another-agent"})
        other, _ = d.leases.request(f"qemu:{M}", "u")                           # each agent its own limit
        assert other.state == "active"
        CLIENT.reset(token)
    asyncio.run(go())


# ---- Android devices and phones ------------------------------------------------------------------

def phone_here(monkeypatch, name="galaxy", serial="R5CT1"):
    from wjtest.mobile import phones
    monkeypatch.setattr(phones, "find", lambda which, layout=None: {"name": name, "serial": serial} if which in (name, serial) else None)


def test_an_agents_android_commands(layout, monkeypatch):
    from wjtest.mobile import android
    phone_here(monkeypatch)
    n = agents.needs
    for line in ("android add galaxy R5CT1", "android set galaxy --tidy off", "android remove galaxy",
                 "android pair 192.0.2.20:37099 123456"):
        assert [x[0] for x in n(line.split())] == ["admin"], line
    for line in ("android tap host/galaxy 10 20", "android shot host/galaxy", "android hold galaxy", "shot host/galaxy",
                 "click host/R5CT1 1 2", "run --on android@host/galaxy -- true"):
        assert [x[0] for x in n(line.split())] == ["screen"], line
    assert n("android down host/emulator-5600".split()) == [("others", "device:emulator-5600",
                                                              "stopping the device host/emulator-5600, which it didn't start")]
    assert [x[:2] for x in n("android install host/emulator-5600 app.apk".split())] == [("others", "device:emulator-5600")]
    for line in ("android shot host/emulator-5600", "android elements host/emulator-5600", "android find host/emulator-5600 OK",
                 "android log host/emulator-5600", "android lease android-35@host", "android up host", "android list",
                 "android kept", "lab1/host/emulator-5600", "android tap lab1/host/emulator-5600 1 2"):
        assert n(line.split()) == [], line
    assert [x[:2] for x in n("android find host/emulator-5600 OK --tap".split())] == [("others", "device:emulator-5600")]
    assert [x[0] for x in n("android lease android-35@host --kept notes".split())] == ["keep"]
    assert [x[:2] for x in n("android kept forget notes".split())] == [("others", "kept:notes")]
    # Its own device it uses and stops; another's, it asks.
    monkeypatch.setattr(agents, "_daemon_leases", lambda lay: [])
    held = {"emulator-5600": ME, "emulator-5602": OTHER}
    monkeypatch.setattr(android, "host_device", lambda which, layout=None: {"holder": held[which]} if which in held else None)
    agents.check("android down host/emulator-5600".split(), layout, ME)
    agents.check("android tap host/emulator-5600 1 2".split(), layout, ME)
    with pytest.raises(agents.NotAllowed, match="agent allow others "):
        agents.check("android down host/emulator-5602".split(), layout, ME)
    with pytest.raises(agents.NotAllowed, match="agent allow screen "):
        agents.check("android tap host/galaxy 1 2".split(), layout, ME)
    with pytest.raises(agents.NotAllowed, match="agent allow admin "):
        agents.check("android remove galaxy".split(), layout, ME)
    # A device a lease of its own started (wjtest lease android-35@host): its own.
    monkeypatch.setattr(agents, "_daemon_leases", lambda lay: [{"info": {"client": {"agent": ME}, "serial": "emulator-5604"}}])
    agents.check("android down host/emulator-5604".split(), layout, ME)
    agents.check("android remove galaxy".split(), layout, "")                  # a person: anything


def test_wjtestd_holds_agents_to_their_own_devices(layout, monkeypatch):
    phone_here(monkeypatch)

    async def go():
        d = server.Daemon(layout, capacity_mb=64000, ui_port=0)
        c, h = await client_for(d)
        me = {**h, **ON}

        async def code(method, path, **kw):
            r = await c.request(method, "/api/v1" + path, headers=me, **kw)
            return r.headers.get("X-Wjtest-Code") == "refused"
        try:
            token = CLIENT.set({"agent": ME})
            mine, _ = d.leases.request("device:android-35", d.user, info={"serial": "emulator-5600"})
            CLIENT.reset(token)
            d.leases.request("device:android-35", d.user, info={"serial": "emulator-5602"})
            assert d.agent_owns(ME, "device:emulator-5600") and not d.agent_owns(ME, "device:emulator-5602")
            # Its own: used and stopped without asking (what the device says then is another matter).
            for method, path in (("POST", "/host-devices/emulator-5600/input"), ("POST", "/host-devices/emulator-5600/shell"),
                                 ("DELETE", "/host-devices/emulator-5600"), ("GET", "/host-devices/emulator-5602/elements"),
                                 ("GET", "/phones"), ("POST", "/nodes/n1/host-devices")):
                assert not await code(method, path, json={}), path
            # Another's, a phone, the phones themselves and another's kept device: asked.
            for method, path in (("POST", "/host-devices/emulator-5602/input"), ("DELETE", "/host-devices/emulator-5602"),
                                 ("POST", "/host-devices/R5CT1/input"), ("GET", "/host-devices/R5CT1/screenshot"),
                                 ("POST", "/phones"), ("PATCH", "/phones/galaxy"), ("DELETE", "/phones/galaxy"),
                                 ("DELETE", "/host-devices/kept/notes")):
                assert await code(method, path, json={}), path
            token = CLIENT.set({"agent": ME})                # started by it, made by another: still another's
            d.leases.request("device:android-35", d.user, info={"serial": "emulator-5604", "kept": "notes"})
            CLIENT.reset(token)
            assert await code("DELETE", "/host-devices/kept/notes")
            agents.made(layout, ME, "kept:notes")
            assert not await code("DELETE", "/host-devices/kept/notes")
        finally:
            await c.close()
    asyncio.run(go())


def test_an_agents_devices_count_with_its_vms(layout):
    async def go():
        from wjtest.daemon import devicelease
        d = server.Daemon(layout, capacity_mb=64000, ui_port=0)
        d.leases.per_user = 0
        config.set_setting("agents", "max_vms", "1")
        token = CLIENT.set({"agent": ME})
        vm, _ = d.leases.request(f"qemu:{M}", "u")
        device, _ = d.leases.request("device:android-35", "u")
        assert (vm.state, device.state) == ("active", "queued")                # one at a time, a device too
        with pytest.raises(agents.NotAllowed, match="the phone R5CT1"):
            d.leases.request("device:phone/R5CT1", "u", instance="phone")
        # A kept device keeps its state with no end: the user's to allow.
        from wjtest.daemon.common import Caller
        who = Caller(user="u", admin=False)
        with pytest.raises(agents.NotAllowed, match="agent allow keep "):
            devicelease.ask(d, who, {"target": "device:android-35", "kept": "notes"})
        agents.allow(layout, "keep", 60)
        devicelease.ask(d, who, {"target": "device:android-35", "kept": "notes"})
        assert agents.owns(layout, ME, "kept:notes")
        CLIENT.reset(token)
    asyncio.run(go())


# ---- the command line -----------------------------------------------------------------------------

def last_json(capsys) -> dict:
    out = capsys.readouterr().out
    assert out.count("\n") == 1, out
    return json.loads(out)


KEYS = {"ok", "status", "exit", "command", "data", "output", "error"}


def test_json_is_one_object_whatever_happens(capsys, monkeypatch):
    for argv, status, rc in ((["alias", "list"], "done", 0), (["env", "list"], "done", 0), (["machine", "list"], "done", 0),
                             (["env", "rm", "nope"], "error", 70), (["nosuch"], "usage", 2), (["lease"], "usage", 2),
                             (["shot", "--help"], "done", 0), (["version"], "done", 0), (["storage"], "done", 0)):
        for form in (["--json", *argv], [*argv, "--json"]):
            assert cli.main(form) == rc, form
            r = last_json(capsys)
            assert set(r) == KEYS and (r["status"], r["exit"], r["ok"]) == (status, rc, rc == 0), (form, r)
            assert bool(r["error"]) == (status == "error" or argv == ["nosuch"])
    assert cli.main(["--json", "version"]) == 0 and "wjtest" in last_json(capsys)["output"]
    monkeypatch.setenv("WJTEST_AGENT", "bot")
    assert cli.main(["clean", "--json"]) == 77 and last_json(capsys)["status"] == "refused"

    def broken(argv):
        raise RuntimeError("boom")
    monkeypatch.setattr(cli, "_main", broken)
    assert cli.main(["--json", "doctor"]) == 70 and "boom" in last_json(capsys)["error"]


def test_wjtests_options_stop_where_anothers_begin():
    assert cli.take(["ssh", "m/x", "ls", "--json"], "--json")[1] is False
    assert cli.take(["ssh", "--json", "m/x", "ls"], "--json") == (["ssh", "m/x", "ls"], True)
    assert cli.take(["run", "--on", "host", "--", "x", "--json"], "--json")[1] is False
    assert cli.take(["run", "--on", "host", "--json", "--", "x"], "--json")[1] is True
    assert cli.take(["task", "t", "m/x", "--dry-run"], "--dry-run")[1] is False


def test_every_command_has_help(capsys):
    for name in sorted(clihelp.commands(cli.USAGE) - {"help", "version"}):
        try:
            rc = cli.main([name, "--help"])
        except SystemExit as e:
            rc = e.code
        out = capsys.readouterr().out
        assert not rc and len(out) > 20, name
        assert clihelp.help_for(cli.USAGE, [name]), name
    assert cli.main(["help"]) == 0 and len(capsys.readouterr().out.splitlines()) < 45
    assert cli.main(["help", "nosuch"]) == 2
    assert cli.main(["vm", "save-layer", "--help"]) == 0 and "save-layer <ref>" in capsys.readouterr().out


def test_dry_run_deletes_nothing(layout, capsys, monkeypatch):
    img = layout.images / M / "20260101"
    img.mkdir(parents=True)
    (img / "disk.qcow2").write_bytes(b"x" * 100000)
    envs.set_user_env("mine", {"toolsets": ["git"], "packages": []})
    envs.place("mine", f"vm:{M}")
    aliases.name_env("w", f"env:mine@vm:{M}")
    (layout.downloads / "a.iso").write_bytes(b"y" * 5000)
    monkeypatch.setattr(plans.util, "engine", lambda: None)
    before = (config.config_dir() / "config.toml").read_text()
    for argv, want in ((["vm", "rm", M], {f"{M}/20260101"}), (["machine", "remove", M, "--images"], {f"{M}/20260101", M, "mine", "w"}),
                       (["image", "rm", M, "20260101"], {f"{M}/20260101"}), (["clean"], {"a.iso"}),
                       (["env", "rm", "mine"], {"mine", M, "w"}), (["alias", "rm", "w"], {"w"})):
        assert cli.main(["--json", *argv, "--dry-run"]) == 0, argv
        r = last_json(capsys)
        assert want <= {x["name"] for x in r["data"]["would_delete"]} and "nothing was done" in r["output"], (argv, r)
    assert img.exists() and (layout.downloads / "a.iso").exists() and machines.load_settings(M)
    assert (config.config_dir() / "config.toml").read_text() == before
    # a command with none says so, and doesn't run; an agent may look at what it may not do
    assert cli.main(["vm", "suspend", M, "--dry-run"]) == 2
    monkeypatch.setenv("WJTEST_AGENT", "bot")
    assert cli.main(["vm", "rm", M, "--dry-run"]) == 0 and cli.main(["vm", "rm", M]) == 77


def test_dry_run_of_what_stops(layout, capsys, monkeypatch):
    """Commands that stop something say what they'd stop, and stop nothing."""
    from wjtest.run import recipes
    monkeypatch.setattr(plans, "_containers", lambda: {"c1": "Up 5 minutes"})
    assert cli.main(["--json", "container", "stop", "c1", "--dry-run"]) == 0
    r = last_json(capsys)
    assert r["data"]["would_delete"] == [{"what": "container", "name": "c1", "act": "stop", "note": "Up 5 minutes: stopped and removed"}]
    assert "It would stop:" in r["output"]
    assert cli.main(["container", "stop", "nosuch", "--dry-run"]) == 70
    monkeypatch.setattr(plans, "_daemon_get", lambda lay, path: {"state": "running", "argv": ["vm", "create", M]})
    for argv in (["runs", "stop", "r-1"], ["cancel", "j-1"]):
        assert cli.main(["--json", *argv, "--dry-run"]) == 0, argv
        assert [x["act"] for x in last_json(capsys)["data"]["would_delete"]] == ["stop"]
    monkeypatch.setattr(plans, "_daemon_get", lambda lay, path: {"state": "done"})
    assert cli.main(["--json", "cancel", "j-1", "--dry-run"]) == 0
    assert "nothing to stop" in last_json(capsys)["output"]
    monkeypatch.setattr(recipes, "repos", lambda: {"packs": "https://e.com/packs.git"})
    assert cli.main(["--json", "recipes", "remove", "packs", "--dry-run"]) == 0
    assert last_json(capsys)["data"]["would_delete"][0]["what"] == "pack repository"


def test_an_agent_has_a_ui_session_of_its_own(layout, monkeypatch):
    """`wjtest ui --print` in an agent's terminal: a link to a session held to the agent's rules
    (and said so in the page), even in this user's own browser; a person's session isn't."""
    from wjtest.daemon import localpeer
    from wjtest.daemon import server as srv
    assert agents.needs(["ui", "--print"]) == [] and agents.needs(["ui"])[0][0] == "screen"

    async def go():
        c, h = await client_for(server.Daemon(layout, capacity_mb=64000, ui_port=0))
        try:
            async def session(headers):
                code = (await (await c.post("/api/v1/ui/code", headers=headers)).json())["code"]
                return {"Authorization": "Bearer " + (await (await c.post("/api/v1/ui/session", json={"code": code})).json())["session"]}
            mine, its = await session(h), await session({**h, **ON})
            assert "agent" not in await (await c.get("/api/v1/info", headers=mine)).json()
            assert (await (await c.get("/api/v1/info", headers=its)).json())["agent"] == ME
            for local in (True, False):
                monkeypatch.setattr(localpeer, "same_user", lambda *a, local=local: local)
                srv._PEERS.clear()
                r = await c.delete("/api/v1/machines/nosuch", headers=its)
                assert r.status == 403 and r.headers.get("X-Wjtest-Code") == "refused", local
                assert (await c.delete("/api/v1/machines/nosuch", headers=mine)).headers.get("X-Wjtest-Code") != "refused"
            # its tickets are its too
            t = (await (await c.post("/api/v1/ui/ticket", json={"path": "/api/v1/host/terminal"}, headers=its)).json())["ticket"]
            r = await c.get("/api/v1/host/terminal?ticket=" + t)
            assert r.status == 403 and "agent allow screen" in await r.text()
        finally:
            await c.close()
    asyncio.run(go())


def test_stopping_a_vm_that_isnt_running_asks_nobody(layout, monkeypatch):
    """`wjtest vm down|kill|suspend` of a VM the agent didn't start: refused (a request to the
    user) only while it runs; one that isn't running just says so, no request raised."""
    from test_daemon import fake_command, fake_image, fake_running
    from wjtest.daemon import localpeer
    monkeypatch.setattr(localpeer, "same_user", lambda *a: True)
    fake_image(layout, M)

    async def go():
        c, h = await client_for(server.Daemon(layout, capacity_mb=64000, command=fake_command, ui_port=0))
        try:
            for sub in ("down", "kill", "suspend"):
                r = await c.post("/api/v1/jobs", json={"argv": ["vm", sub, M]}, headers={**h, **ON})
                assert r.status == 200, await r.text()
            r = await c.post(f"/api/v1/instances/{M}/default/stop", headers={**h, **ON})
            assert r.status == 200, await r.text()
            assert agents.requests(layout) == []
            fake_running(layout, M)
            r = await c.post("/api/v1/jobs", json={"argv": ["vm", "down", M]}, headers={**h, **ON})
            assert r.status == 403 and r.headers.get("X-Wjtest-Code") == "refused"
            r = await c.post(f"/api/v1/instances/{M}/default/stop", headers={**h, **ON})
            assert r.status == 403 and r.headers.get("X-Wjtest-Code") == "refused"
        finally:
            await c.close()
    asyncio.run(go())


def test_the_guide_goes_in_a_project(tmp_path, capsys):
    from wjtest.cli import agentcmds
    f = tmp_path / "AGENTS.md"
    f.write_text("# Ours\n\nKeep this.\n")
    assert cli.main(["agent-info", "--write", str(f)]) == 0
    text = f.read_text()
    assert text.startswith("# Ours\n\nKeep this.\n\n") and agentcmds.BEGIN in text and "wjtest agent-info" in text
    f.write_text(text.replace("wjtest, for AI agents", "an old guide") + "\nAfter.\n")
    assert cli.main(["agent-info", "--write", str(f)]) == 0                 # its own part replaced, the rest kept
    again = f.read_text()
    assert again.count(agentcmds.BEGIN) == 1 and "an old guide" not in again and again.endswith("After.\n")
    skill = tmp_path / "skills" / "wjtest" / "SKILL.md"
    assert cli.main(["agent-info", "--write", str(skill)]) == 0
    assert skill.read_text().startswith("---\nname: wjtest\n")
    other = tmp_path / "other" / "SKILL.md"
    other.parent.mkdir()
    other.write_text("---\nname: theirs\n---\n")
    assert cli.main(["agent-info", "--write", str(other)]) == 70 and other.read_text() == "---\nname: theirs\n---\n"


def test_a_session_from_the_agent_program_above(monkeypatch):
    """No session id from the program: the first process above that isn't a shell, a launcher
    or wjtest names it; a detached command is told whose it is."""
    procs = {10: (9, "s10", "bash", "bash"), 9: (8, "s9", "python3", "python3 -m wjtest mcp"),
             8: (1, "s8", "node", "node /usr/bin/gemini")}
    monkeypatch.setattr(agents, "_proc", lambda pid, platform: procs.get(pid))
    monkeypatch.setattr(agents.os, "getppid", lambda: 10)
    monkeypatch.setattr(agents.os, "environ", {"GEMINI_CLI": "1"})
    first = agents.current()
    assert first.startswith("gemini-cli:") and len(first) == len("gemini-cli:") + 8
    procs[8] = (1, "s8-later", "node", "node /usr/bin/gemini")                 # another session of it
    assert agents.current() != first
    monkeypatch.setattr(agents, "_proc", lambda pid, platform: None)
    assert agents.current() == "gemini-cli"                                    # can't tell: its name alone


def test_agent_info(capsys):
    assert cli.main(["--json", "agent-info"]) == 0
    d = last_json(capsys)["data"]
    assert {"agent", "limits", "permissions", "machines", "containers", "environments", "android", "guide"} <= set(d)
    assert any(m["name"] == M for m in d["machines"])


# ---- screens --------------------------------------------------------------------------------------

def test_what_a_screen_is_asked_to_do():
    assert screencmds.parse([{"click": [1, 2], "button": "right"}, {"key": "ctrl+shift+s"}, {"type": "hi"}, {"scroll": [1, 2, "down", 999]}]) == [
        {"do": "click", "x": 1, "y": 2, "button": 3, "double": False}, {"do": "key", "keys": ["ctrl", "shift", "s"]},
        {"do": "type", "text": "hi"}, {"do": "scroll", "x": 1, "y": 2, "down": True, "times": 100}]
    for bad in (None, [], [{}], [{"click": [1]}], [{"click": [-1, 2]}], [{"click": [1, 2], "button": "x"}], [{"key": "nokey"}],
                [{"type": ""}], [{"type": "x" * 9999}], [{"scroll": [1, 2, "left", 1]}], [{"wait": 1}] * 99):
        with pytest.raises(ui.Fatal):
            screencmds.parse(bad)


def test_play_on_a_screen(monkeypatch):
    class Screen:
        width, height = 100, 50

        def __init__(self):
            self.did, self.s = [], self

        def __enter__(self):
            return self

        def __exit__(self, *a):
            pass

        def sendall(self, b):
            self.did.append(("raw", b))

        def click(self, *a):
            self.did.append(("click", *a))

        def move(self, *a):
            self.did.append(("move", *a))

        def type(self, t):
            self.did.append(("type", t))

        def _key_event(self, sym, down):
            self.did.append((hex(sym), down))
    s = Screen()
    monkeypatch.setattr(screencmds, "_open", lambda *a: s)
    monkeypatch.setattr(screencmds.time, "sleep", lambda n: None)
    with pytest.raises(ui.Fatal, match="off the screen"):
        screencmds.play("tcp", None, None, screencmds.parse([{"click": [100, 2]}]), "linux")
    assert s.did == []
    screencmds.play("tcp", None, None, screencmds.parse([{"key": "alt+F4"}]), "linux")
    assert s.did == [("0xffe9", True), ("0xffc1", True), ("0xffc1", False), ("0xffe9", False)]
    s.did.clear()
    screencmds.play("tcp", None, None, screencmds.parse([{"key": "alt"}]), "macos")
    assert s.did[0] == ("0xffe7", True)                           # a Mac's own (rfbclient)
    s.did.clear()
    assert screencmds.play("tcp", None, None, screencmds.parse([{"drag": [1, 2, 11, 12]}, {"type": "a"}]), "linux")["done"] == 2
    assert s.did[0] == ("move", 1, 2) and ("move", 11, 12) in s.did and s.did[-1] == ("type", "a")


# ---- in the background, and waiting ---------------------------------------------------------------

def test_a_command_in_the_background(layout, capsys, monkeypatch):
    from wjtest.cli import background
    monkeypatch.setattr(background, "CAN", {**background.CAN, "alias": None, "storage": None})
    assert cli.main(["--json", "alias", "list", "--detach"]) == 0
    bid = last_json(capsys)["data"]["id"]
    assert cli.main(["--json", "wait", bid, "--timeout", "30"]) == 0
    d = last_json(capsys)["data"]
    assert d["state"] == "done" and d["result"]["command"] == ["alias", "list"] and d["result"]["data"] == {}
    # one that fails: its own exit status and error
    monkeypatch.setitem(background.CAN, "env", None)
    assert cli.main(["env", "rm", "nope", "--detach"]) == 0
    bid = capsys.readouterr().out.strip()
    assert cli.main(["wait", bid, "--timeout", "30"]) == 70 and "no environment nope" in capsys.readouterr().err
    assert {x["state"] for x in background.listing(layout)} == {"done", "failed"}
    # not everything; not what an agent may not do; not an id there isn't
    assert cli.main(["doctor", "--detach"]) == 2
    assert cli.main(["wait", "b-00000000"]) == 70
    assert cli.main(["wait", bid, "--still"]) == 2
    monkeypatch.setenv("WJTEST_AGENT", "bot")
    assert cli.main(["vm", "update", M, "--detach"]) == 77 and len(background.listing(layout)) == 2


def test_waiting_gives_up_and_stopping_it(layout, capsys, monkeypatch):
    from wjtest.cli import background
    monkeypatch.setenv("WJTEST_UI_PORT", "0")                 # a wjtestd of its own (its run is recorded)
    monkeypatch.setattr(background, "CAN", {"run": None})
    config.set_setting("engines", "physical", "on")             # for the run's own process too
    assert cli.main(["run", "--on", "host", "--no-src", "--detach", "--", "sleep 60"]) == 0
    bid = capsys.readouterr().out.strip()
    assert cli.main(["--json", "wait", bid, "--timeout", "1"]) == 75
    r = last_json(capsys)
    assert r["status"] == "busy" and r["data"]["state"] == "running"
    # another agent doesn't stop it; a person does
    monkeypatch.setenv("WJTEST_AGENT", "bot")
    assert cli.main(["cancel", bid]) == 77
    monkeypatch.delenv("WJTEST_AGENT")
    assert cli.main(["cancel", bid]) == 0
    s = background.status(layout, bid)
    assert s["state"] in ("cancelled", "failed") and cli.main(["cancel", bid]) == 70
    cli.main(["daemon", "stop"])


def test_wait_for_windows(monkeypatch, capsys):
    from wjtest.cli import screencmds, waitcmds, winlist
    from wjtest.client import Client
    monkeypatch.setattr(Client, "ensure", lambda self: self)
    win = {"title": "Save As - Editor", "app": "ed", "x": 1, "y": 2, "width": 3, "height": 4, "active": True, "minimized": False}
    seen = iter([[], [], [win], [win]])
    monkeypatch.setattr(winlist, "windows", lambda ref, layout: {"windows": next(seen, [])})
    monkeypatch.setattr(waitcmds.time, "sleep", lambda s: None)
    assert cli.main(["--json", "wait", f"{M}/x", "--window", "save as"]) == 0
    assert last_json(capsys)["data"]["windows"] == [win]
    assert cli.main(["wait", f"{M}/x", "--gone", "save"]) == 0
    assert cli.main(["wait", f"{M}/x", "--window", "zzz", "--timeout", "0.01"]) == 75
    capsys.readouterr()
    # a screen: asked again until it's as wanted
    asked, answers = [], iter([False, False, True])
    monkeypatch.setattr(Client, "request", lambda self, m, p, *a, **k: asked.append(p) or {"ok": next(answers, False)})
    assert cli.main(["wait", "container:c1", "--still", "3"]) == 0
    assert len(asked) == 3 and asked[0].startswith("/docker/containers/c1/screen-wait?still=3&for=")
    assert cli.main(["wait", "container:c1", "--change", "--timeout", "0.01"]) in (75,)
    assert screencmds.where(f"{M}/x", config.Layout()) == f"/instances/{M}/x"


def test_still_and_changed_screens(monkeypatch):
    from wjtest.agent.image import Image
    w, h = 320, 160

    def shot(*boxes):
        d = bytearray(w * h * 3)
        for x, y, bw, bh in boxes:
            for yy in range(y, y + bh):
                d[(yy * w + x) * 3:(yy * w + x + bw) * 3] = b"\xff" * (bw * 3)
        return Image(w, h, bytes(d))
    blank, big = shot(), shot((0, 0, 160, 80))
    assert screencmds.moved(blank, blank) == 0 and screencmds.moved(None, blank) == 1
    assert screencmds.moved(blank, Image(16, 16, bytes(16 * 16 * 3))) == 1
    assert 0.2 < screencmds.moved(blank, big) < 0.3
    clock = [0.0]
    monkeypatch.setattr(screencmds.time, "time", lambda: clock[0])
    monkeypatch.setattr(screencmds.time, "sleep", lambda s: clock.__setitem__(0, clock[0] + s))
    frames: list = []

    class V:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            pass

        def screenshot(self, **k):
            return frames.pop(0) if len(frames) > 1 else frames[0]
    monkeypatch.setattr(screencmds, "_open", lambda *a: V())
    frames[:] = [blank, big, blank, big, big]
    assert screencmds.wait_for("tcp", None, None, 2, 30) == {"ok": True} and clock[0] > 2
    frames[:] = [blank, big] * 200
    assert screencmds.wait_for("tcp", None, None, 2, 5) == {"ok": False}
    frames[:] = [blank]
    assert screencmds.wait_for("tcp", None, None, 0, 3) == {"ok": False}
    frames[:] = [blank, blank, big]
    assert screencmds.wait_for("tcp", None, None, 0, 3) == {"ok": True}


# ---- windows ----------------------------------------------------------------------------------------

def test_windows_are_read_from_the_guests_answer(capsys, monkeypatch):
    from wjtest.cli import winlist
    src = winlist.script("x11")
    compile(src, "guest", "exec")
    assert "drivers/x11.py" in src and "drivers/win32.py" in src
    text = 'noise\n' + winlist.MARK + json.dumps({"desktop": "x11", "windows": [
        {"title": "T", "app": "a", "x": 5, "y": 6, "width": 7, "height": 8, "active": True, "minimized": False}]}) + "\n"
    d = winlist.answer(text, "", "m/x")
    with pytest.raises(ui.Fatal, match="no display"):
        winlist.answer("", "warn\nno display\n", "m/x")
    monkeypatch.setattr(winlist, "windows", lambda ref, layout: d)
    assert cli.main(["windows", "m/x"]) == 0 and "5,6 7x8" in capsys.readouterr().out
    assert cli.main(["--json", "windows", "m/x"]) == 0 and last_json(capsys)["data"]["windows"][0]["width"] == 7
    assert "position unknown" in winlist.line({"title": "T", "app": "", "active": False, "minimized": True})


# ---- containers ---------------------------------------------------------------------------------------

def test_an_agents_containers_are_few_and_end(layout, monkeypatch, capsys):
    import subprocess
    there = {"id1": "c1", "id2": "c2"}
    removed = []

    def run(cmd, **k):
        if cmd[1] == "ps":
            return subprocess.CompletedProcess(cmd, 0, "".join(f"{i} {n}\n" for i, n in there.items()), "")
        removed.append(cmd[-1])
        there.pop(cmd[-1], None)
        return subprocess.CompletedProcess(cmd, 0, "", "")
    monkeypatch.setattr(subprocess, "run", run)
    from wjtest import util
    monkeypatch.setattr(util, "engine", lambda any_mode=False: "docker")
    agents.made_container(layout, ME, "c1", "id1")
    agents.made_container(layout, ME, "c2", "id2")
    agents.made_container(layout, ME, "gone-already", "id0")
    config.set_setting("agents", "max_containers", "3")
    agents.check_container(layout, ME, "docker")
    config.set_setting("agents", "max_containers", "2")
    with pytest.raises(ui.Busy, match="2 containers already"):
        agents.check_container(layout, ME, "docker")
    agents.check_container(layout, OTHER, "docker")
    assert agents.expire_containers(layout) == [] and not removed
    now = agents.time.time()
    monkeypatch.setattr(agents.time, "time", lambda: now + 3 * 3600)
    there["id9"] = "c1"                      # a person's new one with the name of one that's over
    del there["id1"]
    agents.allow(layout, "keep", 60)
    assert agents.expire_containers(layout) == []          # allowed to keep them
    agents.deny(layout, "keep")
    assert agents.expire_containers(layout) == ["c2"] and removed == ["id2"] and there == {"id9": "c1"}
    assert agents.list_made(layout) == []
    agents.made_container(layout, ME, "c3", "id9")
    agents.made_container(layout, "", "c3", "id9")                 # a person's: no time limit, no agent's
    assert agents.list_made(layout) == []


def test_cleanup_ends_only_what_is_its(layout, monkeypatch, capsys):
    from wjtest.cli import agentcmds
    from wjtest.client import Client
    monkeypatch.setattr(Client, "ensure", lambda self: self)
    monkeypatch.setattr(agentcmds.agents, "live_containers", lambda lay, e, agent="": [
        x for x in [{"name": "c1", "agent": ME}, {"name": "c2", "agent": OTHER}] if not agent or x["agent"] == agent])
    from wjtest import util
    monkeypatch.setattr(util, "engine", lambda any_mode=False: "docker")
    sent = []

    def request(self, method, path, *a, **k):
        if method == "GET":
            return {"/jobs?limit=200": [{"id": "j-1", "state": "running", "agent": ME}, {"id": "j-2", "state": "running"},
                                         {"id": "j-3", "state": "running", "agent": ME, "argv": ["vm", "down", "m/l-9"]}],
                    "/runs?limit=200": [{"id": "r-1", "kept": {"x": 1}, "agent": OTHER}, {"id": "r-2", "kept": {"x": 1}, "agent": ME}],
                    "/leases": [{"id": "l-1", "ref": "m/l-1", "info": {"client": {"agent": ME}}}, {"id": "l-2", "ref": "m/l-2", "info": {}},
                                {"id": "l-3", "ref": "device:android-35/l-3", "target": "device:android-35",
                                 "info": {"client": {"agent": ME}, "serial": "emulator-5600"}}]}[path]
        sent.append((method, path))
        return {}
    monkeypatch.setattr(Client, "request", request)
    monkeypatch.setenv("WJTEST_AGENT", ME)
    assert cli.main(["--json", "agent", "cleanup", "--dry-run"]) == 0 and not sent
    would = last_json(capsys)["data"]["would_delete"]
    assert {x["name"] for x in would} == {"j-1", "r-2", "m/l-1", "host/emulator-5600", "c1"}
    assert next(x for x in would if x["name"] == "host/emulator-5600")["what"] == "Android device"
    assert cli.main(["agent", "cleanup", "--agent", OTHER]) == 77 and not sent
    assert cli.main(["agent", "cleanup"]) == 0
    assert sorted(sent) == [("DELETE", "/docker/containers/c1"), ("DELETE", "/jobs/j-1"), ("DELETE", "/leases/l-1"),
                            ("DELETE", "/leases/l-3"), ("POST", "/runs/r-2/discard")]
    sent.clear()
    monkeypatch.delenv("WJTEST_AGENT")
    assert cli.main(["agent", "cleanup"]) == 0                     # a person: all agents', never a person's
    assert ("DELETE", "/docker/containers/c2") in sent and ("DELETE", "/leases/l-2") not in sent and ("DELETE", "/jobs/j-2") not in sent


def test_check_results_as_data(tmp_path):
    from wjtest.cli import guestcmds
    (tmp_path / "results.json").write_text(json.dumps({"results": [
        {"id": "C1", "name": "a", "result": "PASS"}, {"id": "C2", "name": "b", "result": "FAIL", "details": ["✗ no"]},
        {"id": "C3", "name": "c", "result": "SKIP"}]}))
    d = guestcmds.check_data(tmp_path, 1)
    assert d["result"] == "failed" and d["checks"] == {"total": 3, "passed": 1, "failed": 1, "errors": 0, "skipped": 1, "not_passed": [
        {"id": "C2", "name": "b", "result": "FAIL", "details": ["✗ no"]}]}
    assert guestcmds.check_data(tmp_path / "none", 0)["checks"] is None


def test_a_refusal_asks_the_user(layout, monkeypatch, capsys):
    """A refusal asks the user (the same request while it waits); only a person answers it, and
    the agent waiting for it goes on when it's allowed."""
    from wjtest.cli import agentcmds
    e = agents.refuse(ME, "others", "stopping x", layout)
    rid = e.request
    assert f"(request {rid})" in str(e) and agents.REQUEST.search(str(e)).group(1) == rid
    assert agents.refuse(ME, "others", "stopping y", layout).request == rid           # still waiting: the same one
    assert agents.refuse(OTHER, "others", "stopping y", layout).request != rid
    [r] = [x for x in agents.requests(layout) if x["agent"] == ME]
    assert r["why"] == "stopping y" and r["state"] == "pending"
    with pytest.raises(ui.Busy):
        agentcmds.wait_answer(layout, rid, 1)
    monkeypatch.setenv("WJTEST_AGENT", ME)
    with pytest.raises(agents.NotAllowed):
        agentcmds.agent(["grant", rid], layout)
    monkeypatch.setenv("WJTEST_AGENT", "off")
    assert agentcmds.agent(["grant", rid, "--for", "10m"], layout) == 0
    assert agents.allowed(layout, "others") and 0 < agents.permissions(layout)["others"] <= 600
    assert agentcmds.wait_answer(layout, rid, 1) == 0
    other = agents.request(layout, agents.refuse(OTHER, "keep", "k", layout).request)["id"]
    agents.answer(layout, other, False)
    with pytest.raises(agents.NotAllowed):
        agentcmds.wait_answer(layout, other, 1)


def test_the_agents_page(layout, monkeypatch):
    """wjtestd's /agents: requests answered by the user only, an agent's record of screens."""
    from wjtest.daemon import localpeer
    monkeypatch.setattr(localpeer, "same_user", lambda *a: True)
    rid = agents.refuse(ME, "keep", "keeping a VM", layout).request

    async def go():
        d = server.Daemon(layout, capacity_mb=64000, ui_port=0)
        c, h = await client_for(d)
        try:
            assert [r["id"] for r in await (await c.get("/api/v1/agents/requests", headers=h)).json()] == [rid]
            r = await c.post(f"/api/v1/agents/requests/{rid}", json={"grant": True}, headers={**h, **ON})
            assert r.status == 403 and r.headers.get("X-Wjtest-Code") == "refused"
            assert agents.requests(layout)[0]["state"] == "pending"                  # an agent can't answer, nor ask again
            r = await c.post(f"/api/v1/agents/requests/{rid}", json={"grant": True}, headers=h)
            assert (await r.json())["state"] == "granted" and agents.allowed(layout, "keep")
            assert (await c.post("/api/v1/agents/requests/q-00000000", json={}, headers=h)).status == 404
            # what it did on a screen
            token = CLIENT.set({"agent": ME})
            try:
                d.agent_frame("container:c1", b"\x89PNGpicture")
                d.agent_action("container:c1", [{"do": "click", "x": 5, "y": 6, "button": 3}, {"do": "type", "text": "hi"}])
            finally:
                CLIENT.reset(token)
            from urllib.parse import quote
            rows = await (await c.get(f"/api/v1/agents/log/{quote(ME)}", headers=h)).json()
            # its refused answer to its own request first, then the screen
            assert [x["kind"] for x in rows] == ["refused", "shot", "input"] and rows[2]["did"] == "right-click 5,6; type 'hi'"
            pic = await c.get(f"/api/v1/agents/log/{quote(ME)}/{rows[1]['frame']}.png", headers=h)
            assert await pic.read() == b"\x89PNGpicture"
            assert (await c.get(f"/api/v1/agents/log/{quote(ME)}/..%2Fx.png", headers=h)).status == 404
        finally:
            await c.close()
    asyncio.run(go())


def test_the_widget_sees_active_agents(layout):
    """/status's agents: one asking the user, one that used a screen lately; one long quiet isn't."""
    d = server.Daemon(layout, capacity_mb=64000, ui_port=0)
    agents.refuse(OTHER, "keep", "keeping a VM", layout)
    d.agent_log.add(ME, {"kind": "input", "ref": "c", "did": "click 1,2"})
    d.agent_log.clock = lambda: 0.0
    d.agent_log.add("gemini-cli:3", {"kind": "input", "ref": "c"})
    got = {a["agent"]: a for a in d.status.agents()}
    assert set(got) == {OTHER, ME} and got[OTHER]["asking"] == ["keeping a VM"] and got[ME]["last"]
    assert d.status.agents()[0]["agent"] == OTHER                 # the one asking first


def test_allowing_ahead_of_time(layout, monkeypatch):
    """One allowance for every agent, ahead of any request: for a while (more added on top), or
    always; warned about once WARN_S before it ends, forgotten when it has; and a command that
    relied on it says how long it has left."""
    import time
    now = [1_000_000.0]
    monkeypatch.setattr(time, "time", lambda: now[0])
    monkeypatch.setattr(agents, "RELIED", {})
    row = agents.set_allowance(layout, "change", 3600)
    assert row == {"perm": "change", "what": agents.PERMISSIONS["change"], "always": False, "until": now[0] + 3600}
    assert agents.allowed(layout, "change") and not agents.allowed(layout, "admin")
    assert agents.relied_on() == {"change": 3600}
    assert agents.set_allowance(layout, "change", 1800, add=True)["until"] == now[0] + 5400
    assert agents.expiring(layout) == ([], [])
    now[0] += 5400 - 200                                         # 200 s left: said once
    soon, ended = agents.expiring(layout)
    assert [x["perm"] for x in soon] == ["change"] and soon[0]["left"] == 200 and ended == []
    assert agents.expiring(layout) == ([], [])
    agents.set_allowance(layout, "change", 120, add=True)        # more time: said again near its new end
    now[0] += 250
    assert [x["perm"] for x in agents.expiring(layout)[0]] == ["change"]
    now[0] += 100
    assert agents.expiring(layout) == ([], ["change"]) and not agents.allowed(layout, "change")
    # always, until taken back; a time replaces it
    assert agents.set_allowance(layout, "keep", None)["always"]
    assert agents.set_allowance(layout, "keep", 60)["always"] is False and agents.allowed(layout, "keep")
    agents.deny(layout, "keep")
    assert not agents.allowed(layout, "keep")
    # a request answered with always
    rid = agents.refuse(ME, "screen", "the screen", layout).request
    assert agents.answer(layout, rid, True, None)["until"] is None
    assert next(a for a in agents.allowances(layout) if a["perm"] == "screen")["always"]
    with pytest.raises(KeyError):
        agents.set_allowance(layout, "nothing", 60)


def test_the_agents_page_allowances(layout, monkeypatch):
    """wjtestd's /agents/allowances: the user's to change, never an agent's."""
    from wjtest.daemon import localpeer
    monkeypatch.setattr(localpeer, "same_user", lambda *a: True)

    async def go():
        d = server.Daemon(layout, capacity_mb=64000, ui_port=0)
        c, h = await client_for(d)
        try:
            r = await c.post("/api/v1/agents/allowances/admin", json={"always": True}, headers={**h, **ON})
            assert r.status == 403 and not agents.allowed(layout, "admin")
            r = await c.post("/api/v1/agents/allowances/change", json={"minutes": 120}, headers=h)
            assert (await r.json())["until"] and agents.allowed(layout, "change")
            r = await c.post("/api/v1/agents/allowances/change", json={"add_minutes": 30}, headers=h)
            assert 9000 - 60 < (await r.json())["until"] - __import__("time").time() <= 9000
            assert (await c.post("/api/v1/agents/allowances/change", json={"minutes": 5000}, headers=h)).status == 400
            assert (await c.post("/api/v1/agents/allowances/nothing", json={"minutes": 5}, headers=h)).status == 404
            rows = await (await c.get("/api/v1/agents/allowances", headers=h)).json()
            assert [a["perm"] for a in rows if a["until"]] == ["change"]
            assert (await c.delete("/api/v1/agents/allowances/change", headers={**h, **ON})).status == 403
            assert (await c.delete("/api/v1/agents/allowances/change", headers=h)).status == 200
            assert not agents.allowed(layout, "change")
            rid = agents.refuse(ME, "keep", "keeping a VM", layout).request
            r = await c.post(f"/api/v1/agents/requests/{rid}", json={"grant": True, "always": True}, headers=h)
            assert (await r.json())["state"] == "granted" and agents.allowed(layout, "keep")
        finally:
            await c.close()
    asyncio.run(go())


def test_a_lab_follows_its_controller(layout, monkeypatch):
    """A node follows the allowances a computer with control of it sends with its agents'
    requests (and their jobs there), asks nothing itself, and says what it needs; a computer
    without control, or [agents] lab = "own", gets the node's own. The computer it came from
    asks its user."""
    import time
    import types
    from wjtest.daemon import remote
    monkeypatch.setattr(agents, "LAB", {})
    send = agents.given_header(layout)
    assert send == ""
    agents.set_allowance(layout, "change", 600)
    agents.set_allowance(layout, "screen", None)
    send = agents.given_header(layout)
    assert agents.parse_given(send)["screen"] is None and agents.parse_given(send)["change"] > time.time()
    agents.deny(layout, "change")
    agents.deny(layout, "screen")                                       # the node's own: nothing

    def req(admin, headers):
        r = types.SimpleNamespace(headers=headers)
        monkeypatch.setattr(server, "caller", lambda _r: server.Caller("alice", admin=admin, remote=True))
        return r
    them = "alice/" + ME
    hdr = {agents.ALLOWED_HEADER: send}
    assert server.lab_given(req(False, hdr), them) is None              # no control: its own
    given = server.lab_given(req(True, hdr), them)
    token = agents.GIVEN.set(given)
    try:
        assert agents.allowed(layout, "change") and agents.allowed(layout, "screen") and not agents.allowed(layout, "admin")
        e = agents.refuse(them, "admin", "POST /lan", layout)
        assert e.perm == "admin" and not e.request and agents.requests(layout) == []    # nothing asked here
        assert server.refused_headers(e)["X-Wjtest-Perm"] == "admin"
    finally:
        agents.GIVEN.reset(token)
    # its jobs here, asking this daemon as that agent
    monkeypatch.setattr(server, "caller", lambda _r: server.Caller("me", admin=True))
    assert set(server.lab_given(types.SimpleNamespace(headers={}), them)) == {"change", "screen"}
    assert server.lab_given(types.SimpleNamespace(headers={}), ME) is None       # this computer's own agents
    # the node's owner keeps it to its own
    config.set_setting("agents", "lab", "own")
    assert server.lab_given(req(True, hdr), them) is None
    config.set_setting("agents", "lab", None)
    # the computer it came from: asks its user, naming the node
    r = types.SimpleNamespace(headers={"X-Wjtest-Perm": "admin", "X-Wjtest-Why": "POST%20%2Flan"})
    resp = remote.Remotes._ask_here(types.SimpleNamespace(layout=layout), ME, "lab", r)
    assert resp.status == 403 and "request q-" in resp.text
    assert [(x["perm"], x["why"]) for x in agents.requests(layout)] == [("admin", "on lab: POST /lan")]


def test_what_an_agent_is_doing(layout, tmp_path):
    """agentlog: an agent's command is one entry however many requests it makes, again after a
    while or when it's another; active while seen within ACTIVE_S; refusals are entries too."""
    from wjtest.daemon import agentlog
    now = [1000.0]
    log = agentlog.AgentLog(tmp_path / "log", clock=lambda: now[0])
    for _ in range(5):
        log.note(ME, "wjtest test windows11", "captionfx")
    log.note(ME)                                               # a request without a command: seen, no entry
    assert [e["did"] for e in log.entries(ME)] == ["wjtest test windows11"]
    assert log.entries(ME)[0]["project"] == "captionfx"
    now[0] += 60
    log.note(ME, "wjtest shot windows11")
    log.refused(ME, "an AI agent may not delete machine m", "wjtest machine remove m")
    assert [e["kind"] for e in log.entries(ME)] == ["command", "command", "refused"]
    a = log.active(ME)
    assert a["active"] and a["command"] == "wjtest shot windows11" and a["project"] == "captionfx"
    now[0] += agentlog.ACTIVE_S + 1
    assert not log.active(ME)["active"] and log.active(ME)["seen"] == 1060.0
    log.note(ME, "wjtest shot windows11")                       # the same, a while later: an entry again
    now[0] += agentlog.SAME_S + 1
    log.note(ME, "wjtest shot windows11")
    assert len(log.entries(ME)) == 4
    # a restarted daemon: when it was last seen comes from its record
    assert agentlog.AgentLog(tmp_path / "log").active(ME, 1234.0)["seen"] == 1234.0


def test_the_agents_page_says_who_is_active_and_what_it_did(layout, monkeypatch):
    """An agent's requests (the CLI's, with its command): /agents has it active now, its
    command and project, and its latest entries, the refused one among them."""
    from urllib.parse import quote

    from wjtest.cli import agentcmds
    monkeypatch.setattr(agentcmds, "running", lambda layout, agent: [])      # what it has running: another test's

    async def go():
        d = server.Daemon(layout, capacity_mb=64000, ui_port=0)
        c, h = await client_for(d)
        cli = {**h, **ON, "X-Wjtest-Command": quote("wjtest --json jobs"), "X-Wjtest-Project": "myapp"}
        try:
            assert (await c.get("/api/v1/jobs", headers=cli)).status == 200
            refused = {**cli, "X-Wjtest-Command": quote("wjtest machine remove m")}
            assert (await c.delete("/api/v1/machines/m", headers=refused)).status == 403
            got = await (await c.get("/api/v1/agents", headers=h)).json()
            a = next(x for x in got["agents"] if x["agent"] == ME)
            assert a["active"] and a["command"] == "wjtest machine remove m" and a["project"] == "myapp"
            assert [e["kind"] for e in a["recent"]][:3] == ["refused", "command", "command"]
            assert a["recent"][2]["did"] == "wjtest --json jobs" and "agent" not in a["recent"][0]
            assert got["agents"][0]["agent"] == ME                   # active first
        finally:
            await c.close()
    asyncio.run(go())


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="/proc")
def test_where_an_agent_runs_and_whether_it_still_does(tmp_path, monkeypatch):
    """The CLI says which process is the agent program (pid and start time) and its command's
    folder; wjtestd reads where that program was started and its command line, keeps them, and
    tells whether it still runs (another process with the same pid isn't it)."""
    import subprocess
    from pathlib import Path

    from wjtest.daemon import agentlog
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    work = tmp_path / "code" / "app"
    work.mkdir(parents=True)
    p = subprocess.Popen(["sleep", "30"], cwd=work)
    try:
        start = agents._proc(p.pid, sys.platform)[1]
        now = [1000.0]
        log = agentlog.AgentLog(tmp_path / "log", clock=lambda: now[0])
        log.note(ME, "wjtest test", "app", cwd=str(work / "sub"), origin="cli:pts/7", process=f"{p.pid}:{start}")
        a = log.active(ME)
        assert a["process"]["cwd"] == "~/code/app" and a["process"]["pid"] == p.pid and "sleep 30" in a["process"]["cmdline"]
        assert a["cwd"] == "~/code/app/sub" and a["origin"] == "cli:pts/7" and a["alive"] is True
        assert a["process"]["started"] > 0
        assert agentlog.AgentLog(tmp_path / "log").process(ME)["pid"] == p.pid        # kept: a restart knows it
        log.note(ME, process=f"{p.pid}:not-its-start")                                  # not that process: ignored
        assert log.process(ME)["start"] == start
    finally:
        p.kill()
        p.wait()
    now[0] += 6                                                                          # asked again after 5 s
    assert log.active(ME)["alive"] is False
    assert agents.process_info(p.pid, start) is None


def test_the_cli_says_where_its_agent_runs(monkeypatch, tmp_path):
    from urllib.parse import unquote

    from wjtest import client, config
    monkeypatch.setattr(agents, "current", lambda env=None: ME)
    monkeypatch.setattr(client, "_agent_process", lambda: (4321, "99 12"))
    monkeypatch.chdir(tmp_path)
    h = client.Client(config.Layout(tmp_path), origin=None).client_headers()
    assert unquote(h["X-Wjtest-Agent-Process"]) == "4321:99 12" and unquote(h["X-Wjtest-Cwd"]) == str(tmp_path)
    monkeypatch.setattr(agents, "current", lambda env=None: "")
    h = client.Client(config.Layout(tmp_path)).client_headers()
    assert "X-Wjtest-Cwd" not in h and "X-Wjtest-Agent-Process" not in h          # a person's: nothing of it


def test_wjtests_own_helpers_are_not_an_agents_commands(tmp_path):
    from wjtest.daemon import agentlog
    log = agentlog.AgentLog(tmp_path / "log")
    log.note(ME, "wjtest test --all")
    log.note(ME, "wjtest relay mac1/macos-27/l-1")
    log.note(ME, "wjtest --json guest-progress x")
    log.note(ME, "wjtest test --all")
    assert [e["did"] for e in log.entries(ME)] == ["wjtest test --all"]
    assert log.active(ME)["command"] == "wjtest test --all"
    # its terminal: a real one only, kept when a request without one comes (the UI, no tty)
    log.note(ME, origin="cli:pts/7")
    log.note(ME, origin="ui:3fa2b1")
    log.note(ME, origin="cli:sid 2220158")
    assert log.active(ME)["origin"] == "cli:pts/7"


def test_an_agents_record_comes_a_page_at_a_time(tmp_path):
    """The page's Show earlier: the newest `limit` entries before a time; and how many commands
    each agent ran (its line on the page), wjtest's own helpers left out."""
    from wjtest.daemon import agentlog
    now = [1000.0]
    log = agentlog.AgentLog(tmp_path / "log", clock=lambda: now[0])
    for i in range(7):
        now[0] += 1
        log.add(ME, {"kind": "command", "ref": "", "did": f"wjtest c{i}"})
    log.add(ME, {"kind": "command", "ref": "", "did": "wjtest relay m/l-1"})
    first = log.entries(ME, limit=3)                     # the helper's (recorded before they were left out): not shown
    assert [e["did"] for e in first] == ["wjtest c4", "wjtest c5", "wjtest c6"]
    older = log.entries(ME, limit=3, before=first[0]["t"])
    assert [e["did"] for e in older] == ["wjtest c1", "wjtest c2", "wjtest c3"]
    assert log.entries(ME, limit=3, before=log.entries(ME, limit=100)[0]["t"]) == []
    assert log.agents()[0]["commands"] == 7
