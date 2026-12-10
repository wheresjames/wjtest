"""Retention in wjtestd: old jobs and released leases go, from the store and from memory."""

from wjtest.daemon.leases import Leases
from wjtest.daemon.store import Store


def test_old_ended_jobs_go_running_ones_stay(tmp_path):
    s = Store(tmp_path / "s.sqlite")
    for i in range(6):
        s.save_job({"id": f"j-{i}", "created": float(i), "state": "running" if i == 0 else "done"})
    # The newest 2 are kept whatever their age; of the rest, the ones older than 4, if ended.
    assert sorted(s.old_jobs(2, 4.0)) == ["j-1", "j-2", "j-3"]
    s.delete_jobs(["j-1", "j-2"])
    assert sorted(j["id"] for j in s.jobs(10)) == ["j-0", "j-3", "j-4", "j-5"]


def test_released_leases_leave_the_store_and_memory(tmp_path):
    s = Store(tmp_path / "s.sqlite")
    now = [1000.0]
    ls = Leases(10_000, clock=lambda: now[0], per_user=0, on_change=s.save_lease)
    made = [ls.request("container:x", "u")[0] for _ in range(4)]
    for i, x in enumerate(made[:3]):
        now[0] = 1000.0 + i
        ls.release(x)
    # Released at 1000, 1001, 1002; the newest released one is kept whatever its age.
    assert s.prune_leases(1, 1002.0) == 2
    assert {x.id for x in s.leases(include_released=True)} == {made[2].id, made[3].id}
    assert ls.forget(1001.5) == 2
    assert set(ls.all) == {made[2].id, made[3].id}
    assert ls.forget(5000) == 1 and set(ls.all) == {made[3].id}       # never one still active


def test_failed_pairing_addresses_dont_pile_up(tmp_path, monkeypatch):
    from wjtest import config
    from wjtest.daemon import lan
    d = lan.Devices(config.Layout())
    t = [0.0]
    monkeypatch.setattr(lan.time, "time", lambda: t[0])
    for i in range(50):
        d.claim("wrong", "x", f"10.0.0.{i}")
    t[0] = 1000.0
    assert not d.limited("10.0.0.1") and d.fails == {}


def test_a_long_job_stays_active_however_many_come_after_it(tmp_path):
    s = Store(tmp_path / "s.sqlite")
    s.save_job({"id": "j-build", "created": 0.0, "state": "running"})
    for i in range(1, 600):
        s.save_job({"id": f"j-{i}", "created": float(i), "state": "done"})
    assert "j-build" not in {j["id"] for j in s.jobs(500)}
    assert [j["id"] for j in s.active_jobs()] == ["j-build"]
    s.save_job({"id": "j-build", "created": 0.0, "state": "done"})
    assert s.active_jobs() == []


def test_a_store_from_before_the_state_column_gets_it(tmp_path):
    import json
    import sqlite3
    db = sqlite3.connect(str(tmp_path / "s.sqlite"))
    db.execute("create table jobs (id text primary key, created real, data text)")
    db.execute("insert into jobs values (?, ?, ?)", ("j-1", 1.0, json.dumps({"id": "j-1", "created": 1.0, "state": "queued"})))
    db.execute("insert into jobs values (?, ?, ?)", ("j-2", 2.0, json.dumps({"id": "j-2", "created": 2.0, "state": "done"})))
    db.commit()
    db.close()
    assert [j["id"] for j in Store(tmp_path / "s.sqlite").active_jobs()] == ["j-1"]
