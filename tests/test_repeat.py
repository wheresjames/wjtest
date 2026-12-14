"""run/repeat.py: N runs of the checks read as one result per check."""

import json

from wjtest.run import repeat


def write(out, i, results, info=None):
    d = repeat.folder(out, i)
    (d / "shots").mkdir(parents=True)
    (d / "shots" / "screen.png").write_bytes(b"png%d" % i)
    (d / "results.json").write_text(json.dumps({"format": "wjtest-results/1", "info": info or {"target": "t"},
                                                "results": results}))


def r(cid, result, details=(), evidence=()):
    return {"id": cid, "name": f"check {cid}", "result": result, "seconds": 1.5,
            "details": list(details), "evidence": [list(e) for e in evidence]}


def test_flaky_steady_and_skipped(tmp_path):
    write(tmp_path, 1, [r("C1", "PASS"), r("C12", "PASS"), r("C3", "SKIP", ["off"])])
    write(tmp_path, 2, [r("C1", "PASS"), r("C12", "FAIL", ["✗ the widget has the focus"], [("shot", "shots/C12.png")]),
                        r("C3", "SKIP", ["off"])])
    write(tmp_path, 3, [r("C1", "PASS"), r("C12", "PASS"), r("C3", "SKIP", ["off"])])
    assert repeat.merge(tmp_path, 3) == 1
    res = json.loads((tmp_path / "results.json").read_text())
    by = {x["id"]: x for x in res["results"]}
    assert [x["id"] for x in res["results"]] == ["C1", "C12", "C3"]
    assert by["C1"]["result"] == "PASS" and by["C1"]["details"] == ["passed in all 3 runs"]
    assert by["C1"]["seconds"] == 4.5
    assert by["C12"]["result"] == "FAIL"
    assert by["C12"]["details"] == ["flaky: passed 2 of 3 runs; failed in run 2", "run 2 (FAIL):",
                                    "  ✗ the widget has the focus"]
    assert by["C12"]["evidence"] == [["run 2: shot", "repeat-2/shots/C12.png"]]
    assert by["C3"]["result"] == "SKIP"
    assert res["info"] == {"target": "t", "repeat": "3"}
    assert (tmp_path / "shots" / "screen.png").read_bytes() == b"png3"


def test_all_passing_is_a_pass_with_the_first_runs_evidence(tmp_path):
    for i in (1, 2):
        write(tmp_path, i, [r("C1", "PASS", evidence=[("shot", "shots/C1.png")])])
    assert repeat.merge(tmp_path, 2) == 0
    (c1,) = json.loads((tmp_path / "results.json").read_text())["results"]
    assert c1["evidence"] == [["shot", "repeat-1/shots/C1.png"]]


def test_a_run_without_results_and_a_check_it_never_reached(tmp_path):
    write(tmp_path, 1, [r("C1", "PASS"), r("C2", "PASS")])
    repeat.folder(tmp_path, 2).mkdir()                       # crashed: no results.json
    write(tmp_path, 3, [r("C1", "PASS"), r("C2", "ERROR", ["Traceback ..."])])
    assert repeat.merge(tmp_path, 3) == 1
    by = {x["id"]: x for x in json.loads((tmp_path / "results.json").read_text())["results"]}
    assert by["C1"]["result"] == "FAIL" and "failed in run 2" in by["C1"]["details"][0]
    assert "run 2: it didn't run (the run ended before it)" in by["C1"]["details"]
    assert by["C2"]["details"][0] == "flaky: passed 1 of 3 runs; failed in runs 2, 3"
    assert by["run.py"]["result"] == "ERROR"


def test_failed_once_and_skipped_after_says_so(tmp_path):
    write(tmp_path, 1, [r("G6", "FAIL", ["✗ moved 52,35"])])
    write(tmp_path, 2, [r("G6", "SKIP", ["none of the windows is open"])])
    write(tmp_path, 3, [r("G6", "SKIP", ["none of the windows is open"])])
    assert repeat.merge(tmp_path, 3) == 1
    g6 = json.loads((tmp_path / "results.json").read_text())["results"][0]
    assert g6["result"] == "FAIL" and g6["details"][0] == "failed in run 1; skipped in runs 2, 3"
