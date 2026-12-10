"""The report's checks as JUnit XML (wjtest-junit.xml), for CI systems that show JUnit: a
test suite per target, a test case per check, and one for the [network] verdict. Tests that
came from the project's own JUnit (or CTest, TAP) reports aren't repeated: CI reads those."""

from __future__ import annotations

from xml.sax.saxutils import escape, quoteattr


def to_xml(rep: dict) -> str:
    suites = []
    total = {"tests": 0, "failures": 0, "errors": 0, "skipped": 0}
    for t in rep["targets"]:
        cases = []
        counts = {"tests": 0, "failures": 0, "errors": 0, "skipped": 0}
        cls = t["name"].replace("/", ".")
        for s in t["sections"]:
            if s["kind"] == "checks":
                for x in s["results"]:
                    counts["tests"] += 1
                    name = f"{x['id']} {x['name']}".strip()
                    body = "\n".join(x["details"])
                    inner = ""
                    if x["result"] == "FAIL":
                        counts["failures"] += 1
                        first = next((d for d in x["details"] if d.startswith("✗")), "failed")
                        inner = f"<failure message={quoteattr(first[:300])}>{escape(body)}</failure>"
                    elif x["result"] == "ERROR":
                        counts["errors"] += 1
                        inner = f"<error message={quoteattr((x['details'] or ['error'])[0][:300])}>{escape(body)}</error>"
                    elif x["result"] == "SKIP":
                        counts["skipped"] += 1
                        inner = f"<skipped message={quoteattr((x['details'] or ['skipped'])[0][:300])}/>"
                    else:
                        inner = f"<system-out>{escape(body)}</system-out>" if body else ""
                    cases.append(f'    <testcase classname={quoteattr(cls)} name={quoteattr(name)} '
                                 f'time="{float(x["seconds"] or 0):.3f}">{inner}</testcase>')
            elif s["kind"] == "network" and s.get("verdict") and s["verdict"]["state"] in ("ok", "failed"):
                v = s["verdict"]
                counts["tests"] += 1
                inner = ""
                if v["state"] == "failed":
                    counts["failures"] += 1
                    msg = "unexpected network use: " + ", ".join(sorted({b["host"] for b in v["breaches"]}))
                    inner = f"<failure message={quoteattr(msg[:300])}>{escape(chr(10).join(b['what'] + ' ' + b['host'] for b in v['breaches']))}</failure>"
                cases.append(f'    <testcase classname={quoteattr(cls)} name={quoteattr("network: " + ", ".join(v["processes"]))} '
                             f'time="0">{inner}</testcase>')
        if not cases:
            continue
        for k in total:
            total[k] += counts[k]
        suites.append(f'  <testsuite name={quoteattr(t["name"])} tests="{counts["tests"]}" failures="{counts["failures"]}" '
                      f'errors="{counts["errors"]}" skipped="{counts["skipped"]}" time="{float(t["seconds"] or 0):.1f}">\n'
                      + "\n".join(cases) + "\n  </testsuite>")
    name = f"{rep['run']['project'] or 'wjtest'} {rep['run']['kind']} {rep['run']['id']}"
    return (f'<?xml version="1.0" encoding="UTF-8"?>\n<testsuites name={quoteattr(name)} tests="{total["tests"]}" '
            f'failures="{total["failures"]}" errors="{total["errors"]}" skipped="{total["skipped"]}">\n'
            + "\n".join(suites) + "\n</testsuites>\n")


def has_cases(rep: dict) -> bool:
    return any(s["kind"] == "checks" or (s["kind"] == "network" and (s.get("verdict") or {}).get("state") in ("ok", "failed"))
               for t in rep["targets"] for s in t["sections"])
