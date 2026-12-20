"""Tests never read the developer's own machine definitions or settings. Their own
configuration has the five machines of fixtures/machines/ added, as most tests use them by
name."""

import shutil
from pathlib import Path

import pytest

MACHINES = Path(__file__).parent / "fixtures" / "machines"


@pytest.fixture(autouse=True)
def _isolated_config(tmp_path, monkeypatch):
    cfg = tmp_path / "wjtest-config"
    monkeypatch.setenv("WJTEST_CONFIG", str(cfg))
    # Physical is off by default (config.engine_default); the tests run --on host and lease
    # physical machines, so it's on for them (test_engine_modes checks the default).
    from wjtest import config
    monkeypatch.setattr(config, "PHYSICAL_DEFAULT", "on")
    # Nor its state: what wjtest records there (the alias log, the layers' record) stays the test's.
    monkeypatch.setenv("WJTEST_HOME", str(tmp_path / "wjtest-home"))
    # Run by an AI agent or not, the tests are a person's (test_agents.py says otherwise itself).
    from wjtest import agents
    for k in agents.AGENT_VARS:
        monkeypatch.delenv(k, raising=False)
    # wjtestd starts the tray where there's a desktop: never from the tests.
    monkeypatch.setenv("WJTEST_TRAY", "off")
    # Nor a wjtestd of its own: one started for a command (Client.ensure) outlived the test,
    # a pair per run. A test that wants one starts it itself (test_daemon_lifecycle.py).
    from wjtest import client

    def no_daemon(self, quiet=False):
        client.ui.die("wjtestd did not start (the tests don't start one)")
    monkeypatch.setattr(client.Client, "start_daemon", no_daemon)
    # Nor ends this computer's own emulators: a device started in a test looks for leftovers of
    # its AVD among the processes running (test_android_profiles.py checks that itself).
    from wjtest.mobile import android
    monkeypatch.setattr(android, "end_leftovers", lambda avd, layout, wait_s=0, within="": None)
    # A phone on the network that didn't answer in another test is asked again here.
    from wjtest.mobile import phones
    monkeypatch.setattr(phones, "_unreached", {})
    # Guests run as on a KVM host, whatever this one is (an Apple Silicon Mac would emulate the
    # x86 test machines, and refuse their leases without --emulated).
    monkeypatch.setenv("WJTEST_ACCEL", "kvm")
    # And as on an x86_64 host: machines added in a test get x86_64 images on an arm64 Mac too.
    from wjtest.host import hostos
    monkeypatch.setattr(hostos, "host_arch", lambda: "x86_64")
    # A pid file naming this test process stands for a running VM (QEMU would have the file's
    # folder in its command line, which pytest doesn't): test_util.py checks the real thing.
    from wjtest import util
    real_owns = util.pid_owns
    monkeypatch.setattr(util, "pid_owns", lambda pid, f: pid == __import__("os").getpid() or real_owns(pid, f))
    # No built-in environments (recipes/envs.toml) unless a test puts them there: lists stay its own.
    from wjtest.containers import envs
    monkeypatch.setattr(envs, "_builtin", {})
    # An environment's devices pass their driver's check (a test's environments are stand-ins;
    # test_usertoolsets.py checks the real one).
    from wjtest import hostenvs
    monkeypatch.setattr(hostenvs, "devices_usable", lambda he, tid, layout=None: (True, ""))
    (cfg / "machines").mkdir(parents=True)
    for f in MACHINES.glob("*.toml"):
        shutil.copy(f, cfg / "machines" / f.name)
