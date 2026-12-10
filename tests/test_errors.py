"""The Errors page's record (daemon/errors.py): refused and failed requests, the UI's own
errors (not failed jobs: those are Activity's, listed in /status as failed lately); listed newest first, removed one by one or cleared, kept across a restart."""

import asyncio
import sys

from test_daemon import client_for, daemon  # noqa: F401 (fixture)

from wjtest.daemon import server
from wjtest.daemon.errors import Errors


def test_requests_that_go_wrong_are_kept_and_failed_jobs_are_not(daemon, monkeypatch):  # noqa: F811
    async def go():
        c, h = await client_for(daemon)
        # Refused (409): kept with what it said; a 404 and a missing session aren't.
        r = await c.post("/api/v1/containers/nowhere/build", headers=h)
        assert r.status == 404
        r = await c.post("/api/v1/images/nosuch/setup", headers=h)
        assert r.status in (400, 404, 409)
        from wjtest.daemon import localpeer
        from wjtest.daemon import server as srv
        with monkeypatch.context() as m:                               # another user's program
            m.setattr(localpeer, "same_user", lambda *a: False)
            srv._PEERS.clear()
            assert (await c.get("/api/v1/errors")).status == 401      # no session: not recorded either
        srv._PEERS.clear()
        errs = await (await c.get("/api/v1/errors", headers=h)).json()
        assert all(e["kind"] == "request" and e["status"] not in (401, 404) for e in errs)
        n = len(errs)
        # A failed job: not an error (Activity has it), but in /status's failed lately.
        daemon.command = lambda argv: [sys.executable, "-c", "import sys; print('step 1'); print('boom', file=sys.stderr); sys.exit(3)"]
        daemon.jobs.command = daemon.command
        job = daemon.jobs.submit(["vm", "update", "x"], cwd="/", env={}, title="update x", user="me")
        for _ in range(100):
            if (daemon.jobs.get(job["id"]) or {}).get("state") in ("failed", "done"):
                break
            await asyncio.sleep(0.05)
        errs = await (await c.get("/api/v1/errors", headers=h)).json()
        assert len(errs) == n and not [e for e in errs if e["kind"] == "job"]
        st = await (await c.get("/api/v1/status", headers=h)).json()
        assert [f["id"] for f in st["failed"]] == [job["id"]] and st["failed"][0]["title"] == "update x"
        # The UI's own.
        r = await c.post("/api/v1/errors", json={"title": "TypeError in viewRun", "message": "x is undefined"}, headers=h)
        assert r.status == 200
        errs = await (await c.get("/api/v1/errors", headers=h)).json()
        assert errs[0]["kind"] == "ui" and len(errs) == n + 1                  # newest first
        assert (await c.delete(f"/api/v1/errors/{errs[0]['id']}", headers=h)).status == 200
        assert (await c.delete("/api/v1/errors/e-nope", headers=h)).status == 404
        assert (await (await c.delete("/api/v1/errors", headers=h)).json())["cleared"] == n
        assert await (await c.get("/api/v1/errors", headers=h)).json() == []
        await c.close()
    asyncio.run(go())


def test_container_setup_is_an_action_the_daemon_runs(daemon):  # noqa: F811
    """Rebuild setup on the Docker page: `wjtest container setup <target>`, as a job."""
    assert "setup" in server.CONTAINER_ACTIONS

    async def go():
        job = daemon.submit_command(["container", "setup", "debian-13-xfce"], None, {})
        assert job["argv"][:3] == ["container", "setup", "debian-13-xfce"]
        daemon.jobs.cancel(job["id"])
    asyncio.run(go())


def test_the_record_outlives_a_restart(tmp_path):
    e = Errors(tmp_path / "errors.json")
    e.add("request", "POST /x → 409", "no")
    e.add("job", "x's images are removed, its blueprint stays", "busy", job="j-1")
    again = Errors(tmp_path / "errors.json")
    assert [x["kind"] for x in again.listing()] == ["job", "request"]


def test_errors_have_a_class_and_the_noise_ages_out(tmp_path):
    """Failed (counted), refused (someone was told no), unreachable (another computer didn't
    answer): the last two go after a week, failed ones stay."""
    now = [1_000_000.0]
    e = Errors(tmp_path / "errors.json", clock=lambda: now[0])
    e.add("request", "DELETE /leases/l-1 → 409", "held", status=409)
    e.add("request", "GET /nodes/n1/x → 502", "no answer", status=502)
    e.add("request", "GET /x → 500", "boom", status=500)
    e.add("job", "x's images are removed, its blueprint stays", "busy", job="j-1")
    e.add("ui", "unhandled: x", "stack")
    assert [x["class"] for x in e.listing()] == ["failed", "failed", "failed", "unreachable", "refused"]
    assert e.failed() == 3
    now[0] += 8 * 86400
    assert sorted(x["class"] for x in e.listing()) == ["failed", "failed", "failed"]
    assert e.remove_many({x["id"] for x in e.listing()[:2]}) == 2 and e.failed() == 1


def test_several_are_removed_at_once(daemon):  # noqa: F811
    async def go():
        c, h = await client_for(daemon)
        try:
            for i in range(3):
                daemon.errors.add("request", f"GET /x{i} → 409", "no", status=409)
            ids = [x["id"] for x in daemon.errors.listing()[:2]]
            r = await (await c.delete(f"/api/v1/errors?ids={','.join(ids)}", headers=h)).json()
            assert r == {"removed": 2} and len(daemon.errors.listing()) == 1
        finally:
            await c.close()
    asyncio.run(go())
