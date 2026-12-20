# Reports

Every run ends with a report in one standard shape. That covers `test`, `check`,
`run` and `task`, regardless of what the project contributes to it. wjtest owns the frame: what ran, where and
when, the verdict, the environment, the network, the screenshots and the output. The project
fills sections in: its checks' results, its test results and notes of its own. A project that
knows nothing about wjtest still gets a complete report, from its exit status, its output and
the test reports it already writes.

```
report: .wjtest/runs/20261127-102527/wjtest-report.pdf
```

`wjtest report` opens the latest one. On the UI's Activity page, a run has **Report** and **PDF**.

## What a run leaves

At the top of the run's folder (`.wjtest/runs/<run>/`, or wherever `wjtest run` put it):

| File | What it is |
|---|---|
| `wjtest-report.pdf` | The report to hand on: a summary page, then a part per target, with page numbers. Made when this computer has a PDF engine (see [The PDF](#the-pdf)). |
| `wjtest-report.html` | The same report as one file. Its styles and screenshots are inside it, and it has no script, so it opens in any browser and can be attached to an email. |
| `wjtest-report.json` | The report as data, for other tools such as CI or a dashboard (format `wjtest-report/1`). |
| `wjtest-junit.xml` | The checks as JUnit XML, so CI systems show them: a test case per check, and one for the [network verdict](projects.md#network). |

The files they're made from stay where they were, in each target's folder: `results.json`,
`shots/`, `log.txt`, `network.json`, `reports/` and `artifacts/`. A run on several targets
(`test`, `run --on a,b`) makes one report for all of them.

## The report's sections

```
  ┌──────────────────────────────────────────────┐
  │ myapp · wjtest test · 2026-11-27 10:25       │  summary page
  │ ✗ FAILED  2 of 3 targets passed              │
  │   debian-13-xfce   ✓ 9/9                     │
  │   fedora-45-kde    ✓ 9/9                     │
  │   windows-11       ✗ 8/9  C4 new failure     │
  ├──────────────────────────────────────────────┤
  │ windows-11                                   │  a part per target
  │   Checks       table, then each check:       │
  │                ✓/✗ lines, notes, evidence    │
  │   Tests        JUnit / CTest / TAP / Go      │
  │   Notes        report.d/*.md                 │
  │   Network      by process; verdict           │
  │   Screenshots  the checks', the screen at end  │
  │   Environment  machine, CPU, session, commit │
  │   Output       last 200 lines, failures first│
  └──────────────────────────────────────────────┘
```

Each target's part has the sections that have something to say, in this order:

| Section | From | Who provides it |
|---|---|---|
| **Checks** | `results.json`, in [the results format](#the-results-format) | The project's check runner |
| **Tests** | JUnit, CTest, TAP or Go test reports, found or named | Existing test tools; nothing about wjtest needed |
| **Notes** | `report.d/*.md` in the output folder; or a `report.md`, when there's no `results.json` | The project, in Markdown |
| **Network** | What the VM's network did, by process, with the system's own traffic (time, updates, certificate checks, telemetry) listed apart and last; and the `[network]` verdict | wjtest ([VMs](vms.md#the-network-tab)) |
| **Screenshots** | `shots/`: those that aren't a check's evidence, and wjtest's own of the screen at the end | Both |
| **Environment** | The machine, its CPU, the session, the source's commit | wjtest |
| **Output** | The last 200 lines of the log; for a failed run, the lines that look like failures first | wjtest |
| **Artifacts** | `artifacts/`, listed with sizes (`wjtest run`) | wjtest |

The verdict at the top sums it up: passed, failed (which checks, how many tests, what the
network reached that it shouldn't, the exit status), partial (some targets failed), or
cancelled.

Each check is compared with the run before it of the same kind, on the same machine. A check
that failed after passing last time is marked **new failure**, and one that passes again is
marked **fixed**. `test` and `check` count as the same kind here.

## How much a project has to do

- **Nothing.** A command and its exit status: `wjtest run`, or a [`[check]` with a plain
  command](projects.md#checkos). The report has the verdict, the output with failures picked
  out, a Tests section if test reports turn up, and wjtest's own sections.
- **Write `results.json`** in any language, in [the results format](#the-results-format). The
  checks become the Checks section: a table, then each check's details and evidence, failures
  first.
- **Use the agent's helper** from a Python runner (`from report import Results`, see
  [Writing checks](checks.md#results)): no custom writer needed.
- **Add sections:** Markdown files in the output's `report.d/`, ordered by name. Each one's
  first `# heading` is the section's title, and images in it are shown. It's Markdown only:
  HTML in it is shown as text, and a report never runs anything.

## The results format

`results.json` in `--out`, format `wjtest-results/1`:

```json
{
  "format": "wjtest-results/1",
  "info": {"app": "MyApp 1.2", "platform": "X11, xfwm4"},
  "results": [
    {"id": "C1", "name": "Starts", "result": "PASS", "seconds": 1.2,
     "details": ["✓ main window open", "took 40 ms"],
     "evidence": [["Main window", "shots/c1.png"]],
     "group": "Startup"}
  ]
}
```

- `result` is `PASS`, `FAIL`, `SKIP` or `ERROR`.
- `details` lines starting with ✓ or ✗ are shown as such; a line with newlines is shown as a
  block, such as a traceback.
- `evidence` paths are relative to `--out`. Images are shown with the check, and other files
  are linked.
- `info` is shown above the checks. `run`, `date` and `target` are left out because the frame
  has them.
- `group` is optional and groups the table's rows.
- `network` is optional: what the VM's network did while the check ran (the agent fills it
  in, see [Writing checks](checks.md#results)). The report shows it under the check, and in
  the Network section's **By check** table.
- A file without `format`, written before it existed, is read as version 1.

## Branding

By default a report carries wjtest's small mark, its blue, and "Report by wjtest" in the
footer. `[report]` in `wjtest.toml` replaces them with custom ones:

```toml
[report]
title = "MyApp"                  # the cover title (default: the project's name)
logo = "resources/myapp.svg"     # SVG, PNG or JPEG, relative to the project
accent = "#7a2bb8"               # a CSS colour: the rule under the title, links, the mark
footer = "MyApp QA, internal"    # the page footer
theme = "dark"                   # light, dark, or auto (see Themes)
pdf = "auto"                     # auto (when there's an engine), always (no engine is an error), never
junit = true                     # write wjtest-junit.xml
```

## Themes

A report is **light**, **dark**, or **auto**: the HTML follows the viewer's system setting,
and the PDF, being printed, is light. A dark PDF has dark pages, margins included.

Which one, first match wins:

1. `WJTEST_REPORT_THEME`, or `wjtest report --theme dark` for one run's report (made again);
2. the project's `[report] theme`;
3. this computer's default: **Reports** in the UI's Settings › System, kept as `[report] theme` in
   `config.toml`;
4. light.

A changed default applies to the next runs. `wjtest report --rebuild` makes an older run's
report again in it.

## The PDF

The PDF is printed from the HTML by the first of these that this computer has:

1. **WeasyPrint**, as a Python module (`pip install 'wjtest[pdf]'`) or as the `weasyprint`
   command (the distribution's package). It's the best at pages: page numbers, running titles
   and page breaks.
2. **A Chromium-family browser** (Chromium, Chrome, Edge, Brave), headless.

With neither, the run says so once and leaves the HTML, and `wjtest doctor` lists it as
optional. `WJTEST_PDF` picks an engine (`weasyprint`, `chromium`, or a browser's path), or
`none` to skip the PDF.

The PDF is made on the computer that ran the command, and nothing is fetched to make it: no
fonts, no styles.

## `wjtest report`

```sh
wjtest report                   # open the latest run's report (the PDF when there is one)
wjtest report 20261127-102527   # a run by its id in .wjtest/runs/, or a run's folder
wjtest report --rebuild         # make it again from the run's files (after a change of theme or branding, say)
wjtest report --pdf             # the PDF; an error without an engine
wjtest report --theme dark      # made again, dark (light, dark, auto)
wjtest report --print           # print the path instead of opening it
```

A run made before reports existed gets one the first time it's asked for.

## Sharing a report

A report is meant to be passed on. Its links are relative to the run's folder, and the run's
secrets are masked as they are in its log. It holds only the last 200 lines of each target's
output; the whole log is linked from the HTML. Output can still mention local paths and
names, so read it before it goes outside the team. Screenshots are embedded up to 40 MB in
all; beyond that they're linked.
