"""Docker targets' aliases (aliases.py): standard names (<distribution>-<desktop>) with short
nicknames of the user's own, accepted wherever a target is named."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
from test_daemon import daemon  # noqa: F401,E402 (fixture)

from wjtest.catalog import aliases
from wjtest import config
from wjtest.catalog import machines
from wjtest import ui
from wjtest.providers import container as cp


def test_there_are_none_until_the_user_makes_some():
    assert aliases.table() == {}
    for old in ("xfce", "i3", "cinnamon", "sway", "gnome-wayland", "kde-wayland", "xfce-fedora", "xfce-arch", "xfce-leap", "xfce-alpine"):
        assert aliases.resolve(old) == old
    assert aliases.resolve("debian-13-xfce") == "debian-13-xfce" and aliases.resolve("nope") == "nope"


def test_the_users_own_change_and_go():
    aliases.set_alias("deb", "debian-13-xfce")
    assert aliases.resolve("deb") == "debian-13-xfce" and aliases.of("debian-13-xfce") == ["deb"]
    aliases.set_alias("deb", "debian-13-i3")                     # moved
    assert aliases.resolve("deb") == "debian-13-i3" and aliases.of("debian-13-xfce") == []
    aliases.remove("deb")
    assert "deb" not in aliases.table()
    with pytest.raises(ui.Fatal, match="no dots"):
        aliases.set_alias("a.b", "debian-13-xfce")
    with pytest.raises(ui.Fatal, match="already taken"):
        aliases.set_alias("debian-13-i3", "debian-13-xfce")
    with pytest.raises(ui.Fatal, match="no Docker target"):
        aliases.set_alias("x", "nothing")
    assert aliases.set_for("debian-13-kde-wayland", ["kde", "plasma"]) == ["kde", "plasma"]   # exactly these


def test_a_name_that_is_both_says_which(tmp_path):
    from wjtest.run import targets
    # Add machine's default name for Debian 13 with Xfce is the Docker target's own.
    machines.add("debian-13", desktop="xfce", name="debian-13-xfce")
    with pytest.raises(ui.Fatal, match="docker:debian-13-xfce or --on vm:debian-13-xfce"):
        targets.resolve("debian-13-xfce", config.Layout())
    assert targets.resolve("docker:debian-13-xfce", config.Layout()).target == "debian-13-xfce"
    assert targets.resolve("vm:debian-13-xfce", config.Layout()).kind == "vm"
    assert targets.resolve("debian-13-i3", config.Layout()).target == "debian-13-i3"
    # A machine named like an alias: its own name wins over the nickname.
    machines.add("debian-13", desktop="xfce", name="xfce")
    assert aliases.resolve("xfce") == "xfce" and targets.resolve("xfce", config.Layout()).kind == "vm"
    assert cp.TARGETS[0] == "debian-13-xfce"


def test_a_machines_aliases_work_where_its_named(tmp_path):
    from wjtest.catalog import guests
    from wjtest.run import targets
    name, _ = machines.add("debian-13", desktop="xfce", name="debian-13-xfce-vm")
    aliases.set_alias("work", name)
    assert aliases.resolve("work") == name and aliases.of(name) == ["work"]
    assert aliases.resolve("work", "docker") == "work"              # not a Docker target's
    g = guests.load("work/t1", config.Layout())
    assert g.name == name and g.instance_name == "t1"
    assert targets.resolve("work", config.Layout()).kind == "vm"
    with pytest.raises(ui.Fatal, match="already taken by a machine"):
        aliases.set_alias(name, "debian-13-xfce")
    with pytest.raises(ui.Fatal, match="isn.t a container target here"):
        targets.resolve("docker:work", config.Layout())               # a machine's, not a target's
    # One table: a nickname moved from a machine to a Docker target leaves the machine.
    aliases.set_alias("work", "debian-13-i3")
    assert aliases.of(name) == [] and aliases.resolve("work", "vm") == "work"
    aliases.set_alias("box", name)
    machines.remove(name)                                           # its aliases go with it
    assert "box" not in (config.settings("aliases") or {})


def test_the_api_sets_a_machines_aliases(daemon):  # noqa: F811
    import asyncio
    from test_daemon import client_for
    name, _ = machines.add("debian-13", desktop="xfce", name="m-al")

    async def go():
        c, h = await client_for(daemon)
        try:
            r = await c.patch(f"/api/v1/machines/{name}", json={"aliases": ["dev", "box"]}, headers=h)
            assert r.status == 200 and (await r.json())["aliases"] == ["box", "dev"]
            r = await c.patch("/api/v1/machines/dev", json={"aliases": ["dev"]}, headers=h)     # by its alias
            assert (await r.json())["aliases"] == ["dev"]
            r = await c.patch(f"/api/v1/machines/{name}", json={"aliases": ["xfce"]}, headers=h)  # a target's
            assert r.status == 200 and aliases.resolve("xfce") == name
        finally:
            await c.close()
    asyncio.run(go())
