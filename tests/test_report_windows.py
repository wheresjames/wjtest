"""agent/report.py with a driver: a failed check names the focused window and the windows that
appeared while it ran (Ubuntu's update notifier taking the focus mid-check)."""

import json
import sys

import pytest

from wjtest import AGENT


@pytest.fixture
def report(monkeypatch):
    monkeypatch.syspath_prepend(str(AGENT))
    sys.modules.pop("report", None)
    import report
    yield report
    sys.modules.pop("report", None)


class Driver:
    def __init__(self):
        self.wins = {1: ("MyApp", "myapp")}
        self.focus = 1

    def clients(self):
        return list(self.wins)

    def active_window(self):
        return self.focus

    def title(self, wid):
        return self.wins[wid][0]

    def app(self, wid):
        return self.wins[wid][1]


def test_a_failed_check_names_the_focus_and_new_windows(tmp_path, report):
    d = Driver()
    r = report.Results(str(tmp_path), network=False, driver=d)
    with r.check("C1", "passes") as c:
        d.wins[2] = ("Some window", "x")       # a pass says nothing about windows
        c.expect(True, "fine")
    with r.check("C12", "keeps the focus") as c:
        d.wins[3] = ("Ubuntu 26.04.1 LTS Upgrade Available", "update-notifier")
        d.focus = 3
        c.expect(False, "the widget has the focus")
    with r.check("C13", "errors") as c:
        d.wins.clear()                          # a driver that can't answer: the check's own error stays
        raise RuntimeError("boom")
    r.write()
    res = {x["id"]: x for x in json.loads((tmp_path / "results.json").read_text())["results"]}
    assert res["C1"]["details"] == ["✓ fine"]
    assert res["C12"]["result"] == "FAIL"
    assert "the focus, as it ended: 'Ubuntu 26.04.1 LTS Upgrade Available' (update-notifier)" in res["C12"]["details"]
    assert "windows that appeared during it: 'Ubuntu 26.04.1 LTS Upgrade Available' (update-notifier)" in res["C12"]["details"]
    assert res["C13"]["result"] == "ERROR" and "boom" in res["C13"]["details"][0]
    assert res["C13"]["details"][1].startswith("the focus, as it ended: unknown (KeyError")


def test_without_a_driver_nothing_changes(tmp_path, report):
    r = report.Results(str(tmp_path), network=False)
    with r.check("C1", "fails") as c:
        c.fail("no")
    assert r.checks[0].details == ["✗ no"]
