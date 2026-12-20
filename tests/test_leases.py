"""The lease rules with a fake clock."""

import pytest

from wjtest.daemon.leases import ACTIVE, GRACE_S, IDLE_S, MAX_S, QUEUED, RELEASED, WARN_S, LeaseError, Leases


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def kinds(events):
    return [(e.kind, e.lease.id) for e in events]


@pytest.fixture
def clock():
    return Clock()


def test_grant_until_memory_runs_out_then_fifo(clock):
    ls = Leases(capacity_mb=16000, clock=clock, per_user=10)
    a, _ = ls.request("qemu:ubuntu-gnome", "alice", mem_mb=6000)
    b, _ = ls.request("qemu:fedora-kde", "bob", mem_mb=6000)
    c, ev = ls.request("qemu:windows11", "carol", mem_mb=8000)
    assert (a.state, b.state, c.state) == (ACTIVE, ACTIVE, QUEUED)
    assert ("queued", c.id) in kinds(ev) and ("granted", c.id) not in kinds(ev)
    d, _ = ls.request("qemu:windows11", "dave", mem_mb=2000)  # fits, but carol asked first
    assert d.state == QUEUED and ls.position(d) == 2
    e, _ = ls.request("qemu:debian-xfce", "erin", mem_mb=2000)  # another target, fits: granted
    assert e.state == ACTIVE
    ev = ls.release(a)
    assert ("granted", c.id) in kinds(ev) and d.state == QUEUED


def test_default_instance_is_exclusive_and_idempotent(clock):
    ls = Leases(capacity_mb=64000, clock=clock)
    a, _ = ls.request("qemu:ubuntu-gnome", "alice", instance="default", kept=True, mem_mb=6000)
    again, ev = ls.request("qemu:ubuntu-gnome", "alice", instance="default", kept=True, mem_mb=6000)
    assert again is a and ev == []
    b, _ = ls.request("qemu:ubuntu-gnome", "bob", instance="default", kept=True, mem_mb=6000)
    assert b.state == QUEUED
    # Fresh instances of the same guest are independent of the default one.
    c, _ = ls.request("qemu:ubuntu-gnome", "carol", mem_mb=6000)
    assert c.state == ACTIVE and c.instance == c.id and c.ref == f"ubuntu-gnome/{c.id}"
    ls.release(a)
    assert b.state == ACTIVE


def test_idle_and_max_with_warnings_and_touch(clock):
    ls = Leases(capacity_mb=64000, clock=clock)
    a, _ = ls.request("qemu:fedora-kde", "alice", mem_mb=6000)
    clock.t += IDLE_S - WARN_S + 1
    assert ("warning", a.id) in kinds(ls.tick())
    assert ls.tick() == []  # warned once
    ls.touch(a)
    clock.t += IDLE_S - 1
    assert a.state == ACTIVE and ("expired", a.id) not in kinds(ls.tick())
    # Keep it busy until the maximum.
    while clock.t < a.granted + MAX_S + 1:
        ls.touch(a)
        clock.t += 600
        ls.tick()
    assert a.state == RELEASED and a.reason == "maximum time reached"


def test_extend_once_and_not_when_someone_waits(clock):
    ls = Leases(capacity_mb=6000, clock=clock)
    a, _ = ls.request("qemu:fedora-kde", "alice", mem_mb=6000)
    ls.extend(a)
    assert a.max_s == 2 * MAX_S
    with pytest.raises(LeaseError, match="once"):
        ls.extend(a)

    ls2 = Leases(capacity_mb=6000, clock=clock)
    x, _ = ls2.request("qemu:fedora-kde", "alice", mem_mb=6000)
    y, _ = ls2.request("qemu:fedora-kde", "bob", mem_mb=6000)
    assert y.state == QUEUED
    with pytest.raises(LeaseError, match="waiting"):
        ls2.extend(x)


def test_heartbeat_grace(clock):
    ls = Leases(capacity_mb=64000, clock=clock)
    a, _ = ls.request("qemu:fedora-kde", "alice", mem_mb=6000, heartbeat=True)
    clock.t += GRACE_S - 10
    ls.heartbeat(a)
    ls.touch(a)
    clock.t += GRACE_S - 10
    ls.touch(a)
    assert a.state == ACTIVE
    clock.t += 20
    ls.tick()
    assert a.state == RELEASED and "heartbeat" in a.reason


def test_kept_has_no_timers_and_per_user_limit(clock):
    ls = Leases(capacity_mb=640000, clock=clock, per_user=2)
    k, _ = ls.request("qemu:windows11", "alice", instance="default", kept=True, mem_mb=8000)
    clock.t += 10 * MAX_S
    ls.tick()
    assert k.state == ACTIVE and k.ends() == {}
    ls.request("qemu:fedora-kde", "alice", mem_mb=6000)
    ls.request("qemu:fedora-kde", "alice", mem_mb=6000)
    with pytest.raises(LeaseError, match="limit"):
        ls.request("qemu:fedora-kde", "alice", mem_mb=6000)
    # Containers of a test run don't count.
    ls.request("container:xfce", "alice", mem_mb=1536)
    # A limit of its own (a paired computer's) instead of per_user; 0: none.
    ls.request("qemu:fedora-kde", "alice", mem_mb=6000, limit=3)
    for _ in range(3):
        ls.request("qemu:fedora-kde", "bob", mem_mb=6000, limit=0)
    ls.request("qemu:fedora-kde", "carol", mem_mb=6000, limit=1)
    with pytest.raises(LeaseError, match="1 leased VMs"):
        ls.request("qemu:fedora-kde", "carol", mem_mb=6000, limit=1)


def test_too_big_for_node(clock):
    ls = Leases(capacity_mb=4000, clock=clock)
    with pytest.raises(LeaseError, match="needs"):
        ls.request("qemu:windows11", "alice", mem_mb=8192)


def test_macos_slots_two_at_once_the_third_waits(clock):
    """Two macOS VMs per Mac: a third macOS lease queues, other VMs don't."""
    slot_of = lambda t: "macos" if t.startswith("qemu:macos") else ""   # noqa: E731
    ls = Leases(capacity_mb=64000, clock=clock, per_user=10, slots={"macos": 2}, slot_of=slot_of)
    a, _ = ls.request("qemu:macos-15", "alice", mem_mb=8000)
    b, _ = ls.request("qemu:macos-15", "bob", mem_mb=8000)
    c, _ = ls.request("qemu:macos-14", "carol", mem_mb=8000)
    d, _ = ls.request("qemu:ubuntu-gnome", "dave", mem_mb=6000)      # no slot: memory only
    assert (a.state, b.state, c.state, d.state) == (ACTIVE, ACTIVE, QUEUED, ACTIVE)
    assert c.slot == "macos" and d.slot == ""
    ev = ls.release(a)
    assert ("granted", c.id) in kinds(ev)


def test_a_macos_vm_shutting_down_keeps_its_slot(clock):
    """A released lease's VM still stopping holds its slot: a third VM started meanwhile is one
    more than a Mac runs (VZErrorDomain 6). It's granted once the VM has stopped."""
    slot_of = lambda t: "macos" if t.startswith("qemu:macos") else ""   # noqa: E731
    ls = Leases(capacity_mb=64000, clock=clock, per_user=10, slots={"macos": 2}, slot_of=slot_of)
    up = set()
    ls.still_up = lambda lease: lease.id in up
    a, _ = ls.request("qemu:macos-26", "alice", mem_mb=8000)
    b, _ = ls.request("qemu:macos-26", "bob", mem_mb=8000)
    c, _ = ls.request("qemu:macos-26", "carol", mem_mb=8000)
    up |= {a.id, b.id}
    assert ("granted", c.id) not in kinds(ls.release(a))       # a's VM is still shutting down
    assert c.state == QUEUED
    up.discard(a.id)
    assert ("granted", c.id) in kinds(ls.tick())
    up.add(c.id)
    d, _ = ls.request("qemu:macos-26", "dave", mem_mb=8000)
    ls.release(b)                                              # never stopped (a hung VM): not forever
    clock.t += 11 * 60
    assert ("granted", d.id) in kinds(ls.tick())


def test_stored_leases_get_their_slot_back(clock):
    ls = Leases(capacity_mb=64000, clock=clock, slots={"macos": 2}, slot_of=lambda t: "macos")
    a, _ = ls.request("qemu:macos-15", "alice")
    a.slot = ""                         # as stored before slots existed
    ls2 = Leases(capacity_mb=64000, clock=clock, slots={"macos": 2}, slot_of=lambda t: "macos")
    ls2.load(a)
    assert ls2.all[a.id].slot == "macos"


def test_a_lease_is_found_by_its_ref_with_a_slash():
    """`wjtest release <node>/<machine>/<lease>` (the ref `lease` prints): the /leases/{id}
    route takes no slash, so a ref is found among the current leases."""
    import pytest
    from wjtest.cli import clientcmds
    from wjtest.client import DaemonError

    class C:
        def __init__(self):
            self.paths = []

        def request(self, method, path, **kw):
            self.paths.append(path)
            if path.endswith("/leases"):
                return [{"id": "l-1", "ref": "debian-console/l-1"}, {"id": "l-2", "ref": "debian-xfce/l-2"}]
            return {"id": path.rsplit("/", 1)[1], "ref": "x"}

    c = C()
    assert clientcmds.get_lease(c, "/nodes/winwsl", "debian-xfce/l-2")["id"] == "l-2"
    assert c.paths == ["/nodes/winwsl/leases"]
    assert clientcmds.get_lease(c, "", "l-7")["id"] == "l-7"          # an id: asked directly
    with pytest.raises(DaemonError):
        clientcmds.get_lease(c, "", "debian-xfce/l-9")


def test_a_command_on_an_ended_lease_says_why_it_ended(tmp_path, monkeypatch):
    """A lease's VM goes with its lease: a command that finds it gone says when and why its lease
    ended (wjtestd's record) and to lease another, not to start this one again."""
    import pytest

    from wjtest import client, config, ui
    from wjtest.catalog import guests
    from wjtest.providers import qemu
    rows = [{"id": "l-1", "ref": "m/l-1", "state": "released", "released": 1700000000.0, "reason": "idle"},
            {"id": "l-2", "ref": "m/l-2", "state": "active"}]

    class C:
        def __init__(self, layout):
            pass

        def request(self, method, path, body=None, **kw):
            assert path == "/leases?all=1"
            return rows
    monkeypatch.setattr(client, "Client", C)
    lay = config.Layout(tmp_path)
    assert qemu.ended_lease(lay, "m/l-1")["reason"] == "idle" and qemu.ended_lease(lay, "m/l-2") is None
    g = type("G", (), {"ref": "m/l-1", "name": "m", "instance_meta": lambda self: {}})()
    vm = qemu.VM.__new__(qemu.VM)
    vm.g, vm.layout = g, lay
    monkeypatch.setattr(qemu.VM, "running", lambda self: False)
    with pytest.raises(ui.Fatal, match=r"m/l-1 is gone: its lease l-1 ended at .*: idle \(wjtest lease m for a new one\)"):
        vm.need_running()
    note = guests.stop_note({"last_stop": {"at": 1700000000.0, "reason": "idle"}}, verb="ended")
    assert note.startswith("ended at ") and note.endswith(": idle")


def test_android_devices_on_the_computer_count_in_wjtests_memory(clock):
    ls = Leases(capacity_mb=12000, clock=clock, per_user=10)
    devices = {"mb": 0}
    ls.outside_mb = lambda: devices["mb"]
    a, _ = ls.request("qemu:debian", "alice", mem_mb=6000)
    devices["mb"] = 4000                                   # a tablet started on the computer
    assert ls.used_mb() == 10000 and ls.leases_mb() == 6000
    b, _ = ls.request("qemu:fedora", "bob", mem_mb=6000)
    assert b.state == QUEUED and "wjtest's memory: 10000 of 12000 MB in use" in b.waiting
    # A machine that takes none of this computer's memory (a physical one) doesn't wait for it.
    c, _ = ls.request("qemu:physical-box", "carol", mem_mb=0)
    assert c.state == ACTIVE
    devices["mb"] = 0                                      # the device stopped
    assert ("granted", b.id) in kinds(ls.tick()) and b.waiting == ""


def test_a_lease_waits_for_the_computers_free_memory_too(clock):
    ls = Leases(capacity_mb=16000, clock=clock, per_user=10)
    free = {"mb": 7000}
    ls.free_mb = lambda: free["mb"]
    a, _ = ls.request("qemu:debian", "alice", mem_mb=6000)
    assert a.state == ACTIVE
    # Within the budget, but the free memory the first VM is about to take isn't free.
    b, _ = ls.request("qemu:fedora", "bob", mem_mb=6000)
    assert b.state == QUEUED and b.waiting.startswith("the computer's free memory")
    clock.t += 120                                         # the first VM has its memory: 1 GB left
    free["mb"] = 1000
    assert ("granted", b.id) not in kinds(ls.tick())
    free["mb"] = 9000                                      # something else ended
    assert ("granted", b.id) in kinds(ls.tick())


def test_a_long_ssh_command_keeps_its_lease_touched(monkeypatch, tmp_path):
    import time as _time

    from wjtest import config as _config
    from wjtest.cli import clientcmds
    touched = []
    monkeypatch.setattr(clientcmds, "touch", lambda ref, layout: touched.append(ref))
    with clientcmds.touching("ubuntu/l-ab12", _config.Layout(tmp_path), every_s=0.05):
        _time.sleep(0.3)
    n = len(touched)
    assert n >= 4 and set(touched) == {"ubuntu/l-ab12"}         # at the start, then all along
    _time.sleep(0.2)
    assert len(touched) == n                                     # and not after


def test_ssh_ended_by_a_signal_exits_as_a_shell_says_it(monkeypatch):
    from wjtest import ui
    from wjtest.cli import guestcmds

    class VM:
        g = type("G", (), {"macos": False})()

        def argv(self, line, tty):
            return ["sh", "-c", "kill -TERM $$"]
    monkeypatch.setattr(guestcmds, "running_vm", lambda name, layout: VM())
    monkeypatch.setattr(ui, "JSON", False)
    assert guestcmds.ssh("debian-13/l-1", ["true"], None) == 128 + 15
