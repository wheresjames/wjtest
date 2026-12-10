"""wjtest's standard report (reporting/): the model from a run's folder, its sections, the
HTML (one file, images in it, nothing of the project's run as script), the JUnit, the PDF's
engine choice, `wjtest report`, comparisons with the run before, and the plain-command check."""

import base64
import json
import time
from pathlib import Path
from xml.etree import ElementTree

import pytest

from wjtest import project as projmod
from wjtest import reporting
from wjtest.reporting import junit, markdown, model, pdf, render

PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")


def target_dir(d: Path, *, results=None, rc=0, state="done", log="all good\n", network=None, ref="debian-xfce/l-1"):
    d.mkdir(parents=True, exist_ok=True)
    (d / "run.json").write_text(json.dumps({"name": "check", "target": {"kind": "vm", "name": ref, "ref": ref, "os": "linux"},
                                            "project": "demo", "rc": rc, "state": state, "ended": time.time(),
                                            "phases": {"check": 12.5}, "argv": [f"wjtest check {ref}"]}))
    if results is not None:
        (d / "results.json").write_text(json.dumps(results))
    (d / "log.txt").write_text(log)
    (d / "shots").mkdir(exist_ok=True)
    (d / "shots" / "C1-bar.png").write_bytes(PNG)
    (d / "shots" / "screen.png").write_bytes(PNG)
    if network is not None:
        (d / "network.json").write_text(json.dumps(network))
    return d


RESULTS = {"format": "wjtest-results/1", "info": {"app": "Demo 1.0", "platform": "X11, xfwm4", "run": "tb"},
           "results": [{"id": "C1", "name": "Draws", "result": "PASS", "seconds": 1.2, "details": ["✓ drew"],
                        "evidence": [["Bar", "shots/C1-bar.png"]]},
                       {"id": "C2", "name": "Quits", "result": "FAIL", "seconds": 0.4,
                        "details": ["✓ asked", "✗ still running after 1 s"], "evidence": []},
                       {"id": "C3", "name": "Fancy", "result": "SKIP", "seconds": 0, "details": ["off by default"]}]}


def proj(tmp_path, extra=""):
    root = tmp_path / "proj"
    root.mkdir(exist_ok=True)
    (root / "wjtest.toml").write_text('[project]\nname = "demo"\n' + extra)
    return projmod.find(root)


def test_a_check_runs_report(tmp_path):
    run = tmp_path / "runs" / "20261127-100000"
    target_dir(run / "debian-xfce@l-1", results=RESULTS, rc=1,
               log="\n".join(f"line {i}" for i in range(300)) + "\nC2 FAIL still running\n",
               network={"network": True, "packets": 9, "flows": [{"kind": "internet", "addr": "1.2.3.4", "port": 443,
                        "proto": "tcp", "state": "answered", "out_packets": 1, "in_packets": 1, "out_bytes": 60,
                        "in_bytes": 60, "processes": [{"comm": "curl"}]}], "lookups": [], "procs": {"state": "running"}})
    rep = model.build(run, "check", proj(tmp_path))
    assert rep["format"] == "wjtest-report/1" and rep["run"]["project"] == "demo"
    assert rep["verdict"] == {"state": "failed", "line": "1 check failed (C2)"}
    t = rep["targets"][0]
    assert t["machine"] == "debian-xfce" and t["phases"] == [{"name": "check", "seconds": 12.5}]
    kinds = [s["kind"] for s in t["sections"]]
    assert kinds == ["checks", "network", "screenshots", "environment", "output"]
    checks = t["sections"][0]
    assert checks["counts"] == {"PASS": 1, "FAIL": 1, "SKIP": 1, "ERROR": 0}
    shots = t["sections"][2]
    assert [x["path"] for x in shots["images"]] == ["shots/screen.png"]      # C1-bar.png is C1's evidence
    out = t["sections"][-1]
    assert out["total"] == 301 and len(out["lines"]) == model.OUTPUT_LINES and out["marked"] == [[300, "C2 FAIL still running"]]


def test_the_html_is_one_safe_file(tmp_path):
    run = tmp_path / "runs" / "20261127-100000"
    d = target_dir(run, results=RESULTS, rc=1)
    (d / "report.d").mkdir()
    (d / "report.d" / "10-perf.md").write_text("# Performance\n\n<script>alert(1)</script> **fast** ![x](../shots/C1-bar.png)\n")
    rep = model.build(run, "check", proj(tmp_path, '[report]\ntitle = "Demo <App>"\naccent = "red;}body{x"\n'))
    html = render.to_html(rep, run)
    assert "<script" not in html.replace("&lt;script&gt;", "")                 # the project's notes are text
    assert "&lt;script&gt;alert(1)&lt;/script&gt; <strong>fast</strong>" in html
    assert html.count("data:image/png;base64,") >= 3 and "C1-bar.png" not in html.split("<body>")[1].split("Bar")[0][-200:]
    assert "Demo &lt;App&gt;" in html and "--accent: #2f6fdb" in html       # a bad accent: wjtest's
    assert "<h3>Performance</h3>" in html and "Report by wjtest" in html
    assert ">✗<" not in html and "still running after 1 s" in html


def test_branding_from_the_project(tmp_path):
    p = proj(tmp_path, '[report]\ntitle = "ACME"\nlogo = "logo.svg"\naccent = "#7a2bb8"\nfooter = "ACME internal"\n')
    (p.root / "logo.svg").write_text('<svg xmlns="http://www.w3.org/2000/svg"/>')
    b = model.brand(p)
    assert b == {"title": "ACME", "logo": str((p.root / "logo.svg").resolve()), "accent": "#7a2bb8",
                 "footer": "ACME internal", "custom": True, "theme": "light"}
    run = tmp_path / "r"
    target_dir(run, results=RESULTS)
    html = render.to_html(model.build(run, "check", p), run)
    assert "data:image/svg+xml;base64," in html and '"ACME internal"' in html and "--accent: #7a2bb8" in html
    assert model.brand(None)["title"] == "" and not model.brand(None)["custom"]


def test_a_run_on_several_targets_and_a_plain_command(tmp_path):
    run = tmp_path / "runs" / "20261127-110000"
    target_dir(run / "a", results=RESULTS, rc=1, ref="debian-xfce/l-1")
    b = target_dir(run / "b", rc=0, ref="fedora-kde/l-2")
    (b / "reports").mkdir()
    (b / "reports" / "summary.json").write_text(json.dumps({"passed": 41, "failed": 0, "skipped": 1, "formats": ["junit"],
                                                            "failures": [], "reports": 1}))
    rep = model.build(run, "test")
    assert [t["verdict"]["state"] for t in rep["targets"]] == ["failed", "passed"]
    assert rep["verdict"]["state"] == "partial" and "debian-xfce/l-1" in rep["verdict"]["line"]
    assert rep["targets"][1]["sections"][0]["kind"] == "tests"
    html = render.to_html(rep, run)
    assert "<th>Target</th>" in html and "41 passed, 0 failed" in html


def test_a_run_without_checks_is_judged_by_its_exit(tmp_path):
    run = tmp_path / "r"
    target_dir(run, rc=2, state="failed", log="make: *** [all] Error 2\n")
    rep = model.build(run, "run")
    assert rep["verdict"] == {"state": "failed", "line": "exit status 2"}
    assert rep["targets"][0]["sections"][-1]["marked"]                        # the failing line picked out


def test_compared_with_the_run_before(tmp_path):
    runs = tmp_path / "runs"
    first = runs / "20261127-090000"
    ok = {**RESULTS, "results": [{**RESULTS["results"][0]}, {**RESULTS["results"][1], "result": "PASS", "details": []}]}
    target_dir(first / "debian-xfce@l-1", results=ok)
    reporting.write(first, "test", make_pdf="never")
    second = runs / "20261127-100000"
    target_dir(second / "debian-xfce@l-9", results=RESULTS, rc=1, ref="debian-xfce/l-9")
    rep = model.build(second, "check")                                       # check and test compare
    assert rep["previous"] == {"id": "20261127-090000", "verdict": {"state": "passed", "line": "passed on debian-xfce/l-1"}}
    by = {x["id"]: x for x in rep["targets"][0]["sections"][0]["results"]}
    assert by["C2"]["change"] == "new failure" and by["C1"]["change"] == "" and by["C1"]["was"] == "PASS"
    assert "new failure" in render.to_html(rep, second)


def test_junit_for_ci(tmp_path):
    run = tmp_path / "r"
    target_dir(run, results=RESULTS, rc=1,
               network={"network": True, "flows": [], "lookups": [],
                        "verdict": {"state": "failed", "processes": ["demo"], "used": [], "breaches": [
                            {"what": "lookup", "host": "x.example", "proto": "dns", "port": 53, "state": "answered",
                             "processes": ["demo"]}]}})
    rep = model.build(run, "check")
    root = ElementTree.fromstring(junit.to_xml(rep))
    assert (root.get("tests"), root.get("failures"), root.get("skipped")) == ("4", "2", "1")
    cases = {c.get("name"): c for c in root.iter("testcase")}
    assert cases["C2 Quits"].find("failure").get("message") == "✗ still running after 1 s"
    assert cases["network: demo"].find("failure").get("message") == "unexpected network use: x.example"


def test_write_and_the_pdf_engines(tmp_path, monkeypatch):
    run = tmp_path / "r"
    target_dir(run, results=RESULTS)
    monkeypatch.setenv("WJTEST_PDF", "none")
    out = reporting.write(run, "check")
    assert out["html"].name == "wjtest-report.html" and out["json"].exists() and out["junit"].exists()
    assert out["pdf"] is None and "no PDF engine" in out["pdf_error"]
    with pytest.raises(RuntimeError):
        reporting.write(run, "check", make_pdf="always")
    p = proj(tmp_path, '[report]\npdf = "never"\njunit = false\n')
    out = reporting.write(run, "check", p)
    assert out["pdf_error"] == "" and out["junit"] is None
    monkeypatch.setenv("WJTEST_PDF", "")
    monkeypatch.setattr(pdf, "engines", lambda: [("weasyprint", "/usr/bin/weasyprint"), ("chromium", "/usr/bin/chromium")])
    assert pdf.choose() == ("weasyprint", "/usr/bin/weasyprint")
    monkeypatch.setenv("WJTEST_PDF", "chromium")
    assert pdf.choose() == ("chromium", "/usr/bin/chromium")


def test_finish_never_fails_a_run(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("WJTEST_PDF", "none")
    run = tmp_path / "r"
    target_dir(run, results=RESULTS)
    assert reporting.finish(run, "check") == run / "wjtest-report.html"
    monkeypatch.setattr(model, "build", lambda *a, **k: 1 / 0)
    assert reporting.finish(run, "check") is None
    assert "no report" in capsys.readouterr().err


def test_the_report_command(tmp_path, monkeypatch, capsys):
    from wjtest.reporting import cli
    monkeypatch.setenv("WJTEST_PDF", "none")
    p = proj(tmp_path)
    runs = p.output / "runs"
    target_dir(runs / "20261127-090000" / "a", results=RESULTS)
    newest = runs / "20261127-100000"
    target_dir(newest / "a", results=RESULTS)
    (newest / "summary.md").write_text("# wjtest test 20261127-100000\n")
    monkeypatch.chdir(p.root)
    assert cli.command(["--print"]) == 0
    assert capsys.readouterr().out.strip() == str(newest / "wjtest-report.html")
    assert json.loads((newest / "wjtest-report.json").read_text())["run"]["kind"] == "test"
    assert cli.command(["20261127-090000", "--print"]) == 0
    assert capsys.readouterr().out.strip().endswith("20261127-090000/wjtest-report.html")


def test_markdown_subset():
    html = markdown.to_html("## Heads\n\n- a\n  - b\n1. one\n\n| x | y |\n|---|--:|\n| 1 | 2 |\n\n"
                            "[ok](https://e.x) [no](javascript:alert(1)) `<b>`\n\n```\n<i>\n```", shift=1)
    assert "<h3>Heads</h3>" in html and "<ul><li>a<ul><li>b</li></ul></li></ul>\n<ol><li>one</li></ol>" in html
    assert "<th style=text-align:right>y</th>" in html and '<a href="https://e.x">ok</a>' in html
    assert "javascript" not in html and "<code>&lt;b&gt;</code>" in html and "<pre><code>&lt;i&gt;</code></pre>" in html


def test_the_agents_results_helper(tmp_path, monkeypatch):
    import sys
    monkeypatch.syspath_prepend(str(Path(reporting.__file__).parent.parent / "agent"))
    monkeypatch.setenv("WJTEST_PROGRESS_URL", "")             # not in a VM: no network marks
    for m in ("report", "net", "progress"):
        sys.modules.pop(m, None)
    import report
    r = report.Results(str(tmp_path), info={"app": "Demo"}, total=3)
    with r.check("C1", "Draws") as c:
        c.expect(True, "drew")
        c.shot("Bar", PNG)
    with r.check("C2", "Quits", group="Lifecycle") as c:
        raise RuntimeError("boom")
    with r.check("C3", "Fancy") as c:
        raise report.Skip("off by default")
    r.write()
    for m in ("report", "net", "progress"):
        sys.modules.pop(m, None)
    data = json.loads((tmp_path / "results.json").read_text())
    assert data["format"] == "wjtest-results/1" and data["info"] == {"app": "Demo"}
    got = {x["id"]: x for x in data["results"]}
    assert got["C1"]["evidence"] == [["Bar", "shots/C1-Bar.png"]] and (tmp_path / "shots" / "C1-Bar.png").exists()
    assert got["C2"]["result"] == "ERROR" and "boom" in got["C2"]["details"][-1] and got["C2"]["group"] == "Lifecycle"
    assert got["C3"]["result"] == "SKIP" and r.exit_code() == 1
    assert model.checks_section(tmp_path)["counts"] == {"PASS": 1, "FAIL": 0, "SKIP": 1, "ERROR": 1}


def test_per_check_network_marks_in_a_watched_vm(tmp_path, monkeypatch):
    """In a watched VM, each check is marked at its start and end, and write() fills in its network."""
    import sys
    monkeypatch.syspath_prepend(str(Path(reporting.__file__).parent.parent / "agent"))
    monkeypatch.setenv("WJTEST_PROGRESS_URL", "")
    for m in ("report", "net", "progress"):
        sys.modules.pop(m, None)
    import net
    import report
    marks = iter(range(1, 100))
    asked = []

    def fake(method, path, timeout=20, body=None):
        if path == "/net/mark":
            return {"mark": f"m{next(marks)}", "network": True}
        asked.append(path)
        return [{"packets": 3, "flows": [], "lookups": []}]
    monkeypatch.setattr(net, "_request", fake)
    monkeypatch.setattr(net, "URL", "http://10.0.2.100/")
    w = net.watch()
    assert w.start == "m1" and w.mark() == "m2"              # the method, not a shadowing attribute
    r = report.Results(str(tmp_path))
    with r.check("C1", "Quiet") as c:
        c.expect(True, "ok")
    r.write()
    for m in ("report", "net", "progress"):
        sys.modules.pop(m, None)
    data = json.loads((tmp_path / "results.json").read_text())
    assert asked and "/net/ranges" in asked[0] and data["results"][0]["network"]["packets"] == 3


def test_a_check_that_is_a_plain_command(tmp_path):
    """[check.linux] command: the project's own tests in the guest, their reports copied back."""
    from wjtest.cli import guestcmds

    class VM:
        class g:
            name, windows, macos = "debian-xfce", False, False

        def __init__(self):
            self.ran = []

        def ssh_ok(self, cmd):
            return True

        def ssh(self, cmd):
            self.ran.append(cmd)

            class R:
                returncode = 0
            return R()

        def scp(self, *args):
            dest = Path(args[-1])
            (dest / "junit.xml").write_text('<testsuite tests="2" failures="1"><testcase name="a"/>'
                                            '<testcase name="b"><failure message="x"/></testcase></testsuite>')
            return True
    p = proj(tmp_path, '[check.linux]\ncommand = "cd ~/src && ctest"\nreports = ["~/src/build/junit.xml"]\nenv = "CI=1"\n')
    vm = VM()
    out = tmp_path / "out"
    assert guestcmds._check_command(vm, p, p.section("check", "linux"), out) == 1     # a test failed
    assert vm.ran == ["CI=1 cd ~/src && ctest"]
    s = json.loads((out / "reports" / "summary.json").read_text())
    assert (s["passed"], s["failed"]) == (1, 1)
    assert model.tests_section(out)["status"] == "failed"


def test_the_ui_serves_a_runs_report_sandboxed(tmp_path, monkeypatch):
    """GET /runs/<id> says it has a report; /runs/<id>/files/… serves the report folder (a
    target's run: its run's folder) with a sandbox policy, and nothing outside it."""
    import asyncio

    from test_daemon import client_for

    from wjtest import config
    from wjtest.daemon import server
    monkeypatch.setenv("WJTEST_PDF", "none")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    d = server.Daemon(config.Layout(tmp_path / "home"), capacity_mb=20000, command=lambda *a, **k: None, ui_port=0)
    run = tmp_path / "runs" / "20261127-100000"
    t = target_dir(run / "debian-xfce@l-1", results=RESULTS)
    (tmp_path / "runs" / "secret.txt").write_text("not the run's")
    reporting.write(run, "test")
    d.runs.create({"id": "r-abc123", "name": "check", "state": "done", "dir": str(t)}, d.user)
    d.runs.create({"id": "r-def456", "name": "check", "state": "done", "dir": str(tmp_path / "nowhere")}, d.user)

    async def go():
        c, h = await client_for(d)
        x = await (await c.get("/api/v1/runs/r-abc123", headers=h)).json()
        assert x["report"] == {"pdf": False}
        assert (await (await c.get("/api/v1/runs/r-def456", headers=h)).json())["report"] is None
        r = await c.get("/api/v1/runs/r-abc123/files/wjtest-report.html", headers=h)
        assert r.status == 200 and "sandbox" in r.headers["Content-Security-Policy"]
        assert "Checks" in await r.text()
        r = await c.get("/api/v1/runs/r-abc123/files/debian-xfce@l-1/log.txt", headers=h)
        assert r.status == 200 and r.headers["Content-Type"].startswith("text/plain")
        for bad in ("..%2Fsecret.txt", "%2E%2E/secret.txt", "debian-xfce@l-1/../../secret.txt"):
            assert (await c.get(f"/api/v1/runs/r-abc123/files/{bad}", headers=h)).status == 404, bad
        assert (await c.get("/api/v1/runs/r-def456/files/wjtest-report.html", headers=h)).status == 404
        await c.close()
    asyncio.run(go())


def test_a_runs_artifacts_download_and_nothing_else(tmp_path, monkeypatch):
    """GET /runs/<id>/artifacts/<path>: a file of its artifacts folder, saved (attachment), never
    shown; nothing outside that folder."""
    import asyncio

    from test_daemon import client_for

    from wjtest import config
    from wjtest.daemon import server
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    d = server.Daemon(config.Layout(tmp_path / "home"), capacity_mb=20000, command=lambda *a, **k: None, ui_port=0)
    run = tmp_path / "runs" / "app" / "20261208-100000"
    (run / "artifacts" / "bin").mkdir(parents=True)
    (run / "artifacts" / "bin" / "page.html").write_text("<script>alert(1)</script>")
    (run / "artifacts" / "App 1.0.tar.gz").write_bytes(b"\x1f\x8b")
    (run / "log.txt").write_text("not an artifact")
    d.runs.create({"id": "r-abc123", "name": "app", "state": "done", "dir": str(run)}, d.user)

    async def go():
        c, h = await client_for(d)
        r = await c.get("/api/v1/runs/r-abc123/artifacts/bin/page.html", headers=h)
        assert r.status == 200 and r.headers["Content-Type"] == "application/octet-stream"
        assert r.headers["Content-Disposition"].startswith('attachment; filename="page.html"')
        assert "sandbox" in r.headers["Content-Security-Policy"]
        r = await c.get("/api/v1/runs/r-abc123/artifacts/App%201.0.tar.gz", headers=h)
        assert r.status == 200 and await r.read() == b"\x1f\x8b" and "App%201.0.tar.gz" in r.headers["Content-Disposition"]
        for bad in ("..%2Flog.txt", "%2E%2E/log.txt", "bin/../../log.txt", "bin", "nope"):
            assert (await c.get(f"/api/v1/runs/r-abc123/artifacts/{bad}", headers=h)).status == 404, bad
        await c.close()
    asyncio.run(go())


def test_the_theme_project_then_computer_then_light(tmp_path, monkeypatch):
    from wjtest import config
    monkeypatch.delenv("WJTEST_REPORT_THEME", raising=False)
    assert model.theme() == "light"
    config.set_setting("report", "theme", "auto")                      # this computer's (the System page)
    assert model.theme() == "auto"
    p = proj(tmp_path, '[report]\ntheme = "dark"\n')
    assert model.theme(p) == "dark"                                    # the project's wins
    monkeypatch.setenv("WJTEST_REPORT_THEME", "light")
    assert model.theme(p) == "light"                                   # and the environment over both
    monkeypatch.setenv("WJTEST_REPORT_THEME", "purple")
    assert model.theme(p) == "dark"                                    # unknown: ignored
    run = tmp_path / "r"
    target_dir(run, results=RESULTS)
    html = render.to_html(model.build(run, "check", p), run)
    assert '<html lang="en" class="theme-dark">' in html and "background: #14171f" in html
    monkeypatch.delenv("WJTEST_REPORT_THEME")
    config.set_setting("report", "theme", None)
    html = render.to_html(model.build(run, "check", proj(tmp_path)), run)
    assert 'class="theme-light"' in html and "background: #14171f" not in html


def test_the_ui_sets_the_computers_report_theme(tmp_path, monkeypatch):
    import asyncio

    from test_daemon import client_for

    from wjtest import config
    from wjtest.daemon import server
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    d = server.Daemon(config.Layout(tmp_path / "home"), capacity_mb=20000, command=lambda *a, **k: None, ui_port=0)

    async def go():
        c, h = await client_for(d)
        assert (await (await c.get("/api/v1/info", headers=h)).json())["report_theme"] == "light"
        r = await c.put("/api/v1/report/theme", json={"theme": "dark"}, headers=h)
        assert r.status == 200 and config.settings("report")["theme"] == "dark"
        assert (await (await c.get("/api/v1/info", headers=h)).json())["report_theme"] == "dark"
        assert (await c.put("/api/v1/report/theme", json={"theme": "neon"}, headers=h)).status == 409
        await c.put("/api/v1/report/theme", json={"theme": "light"}, headers=h)
        assert "theme" not in config.settings("report")                # light: the default again
        await c.close()
    asyncio.run(go())


def test_the_systems_network_traffic_comes_last(tmp_path):
    run = tmp_path / "r"
    net = {"network": True, "packets": 30, "procs": {"state": "running"},
           "flows": [{"kind": "internet", "addr": "1.2.3.4", "port": 123, "proto": "udp", "name": "2.debian.pool.ntp.org",
                      "state": "answered", "out_packets": 2, "in_packets": 2, "out_bytes": 90, "in_bytes": 90,
                      "processes": [{"comm": "systemd-timesyn"}]},
                     {"kind": "internet", "addr": "5.6.7.8", "port": 443, "proto": "tcp", "name": "api.demo.io",
                      "state": "answered", "out_packets": 9, "in_packets": 9, "out_bytes": 900, "in_bytes": 900,
                      "processes": [{"comm": "demo"}]}],
           "lookups": [{"name": "2.debian.pool.ntp.org", "type": "A", "state": "answered", "addrs": [], "processes": [{"comm": "sd-resolve"}]}]}
    target_dir(run, results=RESULTS, network=net)
    p = proj(tmp_path, '[network]\nprocesses = ["demo"]\nsystem = ["*.demo.io"]\n')
    s = next(x for x in model.build(run, "check")["targets"][0]["sections"] if x["kind"] == "network")
    # The project's pattern can't make its own process's traffic the system's.
    assert [f["addr"] for f in s["flows"]] == ["5.6.7.8"] and [f["addr"] for f in s["system_flows"]] == ["1.2.3.4"]
    assert s["lookups"] == [] and [x["name"] for x in s["system_lookups"]] == ["2.debian.pool.ntp.org"]
    html = render.to_html(model.build(run, "check", p), run)
    assert "The system's own" in html and html.index("api.demo.io") < html.index("2.debian.pool.ntp.org")


def test_each_checks_network_in_the_report(tmp_path):
    run = tmp_path / "r"
    res = {**RESULTS, "results": [
        {**RESULTS["results"][0], "network": {"traced": True, "packets": 8, "flows": [
            {"name": "api.demo.io", "addr": "5.6.7.8", "port": 443, "proto": "tcp", "state": "answered", "out": 4, "in": 4,
             "processes": ["demo"], "system": False},
            {"name": "2.pool.ntp.org", "addr": "1.2.3.4", "port": 123, "proto": "udp", "state": "answered", "out": 1, "in": 1,
             "processes": ["systemd-timesyn"], "system": True}],
            "lookups": [{"name": "api.demo.io", "state": "answered", "processes": ["demo"], "system": False}]}},
        {**RESULTS["results"][1], "network": {"traced": True, "packets": 0, "flows": [], "lookups": []}}]}
    target_dir(run, results=res, network={"network": True, "packets": 9, "flows": [], "lookups": []})
    rep = model.build(run, "check")
    c = rep["targets"][0]["sections"][0]["results"]
    assert [f["name"] for f in c[0]["network"]["flows"]] == ["api.demo.io"] and c[0]["network"]["system"] == 1
    assert c[1]["network"] == {"flows": [], "lookups": [], "system": 0, "traced": True}
    html = render.to_html(rep, run)
    assert "network: api.demo.io (demo)" in html and "network: nothing" in html
    assert "<h4 style=\"margin:12px 0 4px\">By check</h4>" in html and "<td>api.demo.io</td>" in html


def test_what_the_guest_writes_cant_reach_out_of_the_run(tmp_path):
    """results.json and notes come from the guest: an evidence or image path out of the run
    isn't read, and a link is never a URL (javascript:)."""
    secret = tmp_path / "secret.png"
    secret.write_bytes(PNG + b"SECRET")
    run = tmp_path / "runs" / "r"
    res = {"results": [{"id": "C1", "name": "x", "result": "PASS", "details": [],
                        "evidence": [["leak", "../../../secret.png"], ["js", "javascript:alert(1)"],
                                     ["log", "logs/a.txt"]]}]}
    d = target_dir(run / "t", results=res)
    (d / "logs").mkdir()
    (d / "logs" / "a.txt").write_text("hi")
    (d / "report.d").mkdir()
    (d / "report.d" / "n.md").write_text("# N\n![x](../../../../secret.png)\n")
    html = render.to_html(model.build(run, "check"), run)
    assert base64.b64encode(PNG + b"SECRET").decode() not in html
    assert "javascript:" not in html and 'href="t/logs/a.txt"' in html
