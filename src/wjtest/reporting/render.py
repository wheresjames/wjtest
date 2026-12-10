"""A report (model.py's) as one HTML file: its styles in it, its images embedded (up to a
budget; past it, linked beside the file), no script. Printed, it pages (style.css), which is
how the PDF is made from it (pdf.py)."""

from __future__ import annotations

import base64
import html
import re
import time
from pathlib import Path

from . import markdown

STYLE = Path(__file__).with_name("style.css")
EMBED_BUDGET = 40 * 1024 * 1024        # bytes of images embedded in one report; the rest are linked
MIME = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".svg": "image/svg+xml", ".gif": "image/gif",
        ".webp": "image/webp"}
RESULT_CLASS = {"PASS": "pass", "FAIL": "fail", "SKIP": "skip", "ERROR": "error"}
KIND_TITLE = {"check": "Checks", "test": "Tests",
              "run": "Run", "task": "Task"}


def e(x) -> str:
    return html.escape("" if x is None else str(x))


def badge(text: str, cls: str = "") -> str:
    return f'<span class="b {e(cls)}">{e(text)}</span>'


def secs(s) -> str:
    if s is None:
        return ""
    s = float(s)
    return f"{s:.1f} s" if s < 60 else f"{int(s // 60)} min {int(s % 60):02d} s" if s < 3600 else \
        f"{int(s // 3600)} h {int(s % 3600 // 60):02d} min"


def size(n: int) -> str:
    for unit in ("B", "KiB", "MiB", "GiB"):
        if n < 1024 or unit == "GiB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return ""


class Images:
    """Images as data: URLs while the budget lasts, else as paths relative to the report."""

    def __init__(self, run_dir: Path, budget: int = EMBED_BUDGET):
        self.run_dir, self.left = run_dir, budget

    def inside(self, path: Path) -> bool:
        """Only the run's own files: results.json and notes come from the guest, and a path out
        of the run (../../..) would put a file of this computer's into a report that is shared."""
        try:
            return Path(path).resolve().is_relative_to(self.run_dir.resolve())
        except OSError:
            return False

    def src(self, path: Path, trusted: bool = False) -> str:
        """trusted: a file named by the project's wjtest.toml (its logo), not by the guest."""
        path = Path(path)
        if not trusted and not self.inside(path):
            return ""
        try:
            data = path.read_bytes()
        except OSError:
            return ""
        mime = MIME.get(path.suffix.lower())
        if mime and len(data) <= self.left:
            self.left -= len(data)
            return f"data:{mime};base64,{base64.b64encode(data).decode()}"
        try:
            return str(path.resolve().relative_to(self.run_dir.resolve()))
        except ValueError:
            return ""


def default_logo(accent: str) -> str:
    """wjtest's mark: a rounded square in the accent colour with a check."""
    svg = (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 48 48"><rect width="48" height="48" rx="11" fill="{accent}"/>'
           '<path d="M13 25.5l7 7L35 17" fill="none" stroke="#fff" stroke-width="5" stroke-linecap="round" '
           'stroke-linejoin="round"/></svg>')
    return "data:image/svg+xml;base64," + base64.b64encode(svg.encode()).decode()


def css_str(s: str) -> str:
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ").replace("<", "\\3c ") + '"'


def margins(title: str, run: str, footer: str, dark: bool = False) -> str:
    """The page margins' words (a literal per report: Chromium has no string-set), and a dark
    report's paper."""
    colour = "#9aa3b2" if dark else "#6a7282"
    box = f"font: 9px sans-serif; color: {colour};"
    return (f"@page {{ {'background: #14171f; ' if dark else ''}"
            f"@top-left {{ content: {css_str(title)}; {box} }} @top-right {{ content: {css_str(run)}; {box} }}"
            f" @bottom-left {{ content: {css_str(footer)}; {box} }} @bottom-right {{ color: {colour}; }} }}\n"
            "@page :first { @top-left { content: none; } @top-right { content: none; } }")


def when(t) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(t)) if t else ""


# ---- sections ---------------------------------------------------------------------------------

def checks_html(s: dict, d: Path, img: Images) -> str:
    c = s["counts"]
    head = f'<h3>Checks <span class="count">{" · ".join(f"{v} {k.lower()}" for k, v in c.items() if v)}</span></h3>'
    # What the runner says about what it checked (the run, the date and the target are the frame's).
    info = "".join(f"<tr><th>{e(k)}</th><td>{e(v)}</td></tr>" for k, v in s["info"].items()
                   if k not in ("target", "run", "date"))
    rows = []
    groups = any(x["group"] for x in s["results"])
    last_group = None
    for x in s["results"]:
        if groups and x["group"] != last_group:
            rows.append(f'<tr><td colspan="5"><strong>{e(x["group"] or "Other")}</strong></td></tr>')
            last_group = x["group"]
        # A failure's first ✗, a skip's reason; a pass needs none.
        summary = next((t for t in x["details"] if t.startswith("✗")), x["details"][0] if x["details"] else "") \
            if x["result"] != "PASS" else ""
        change = badge(x["change"], "new" if x["change"] == "new failure" else "fixed") if x.get("change") else ""
        rows.append(f'<tr><td class="mono">{e(x["id"])}</td><td>{e(x["name"])}</td>'
                    f'<td>{badge(x["result"].lower(), RESULT_CLASS[x["result"]])} {change}</td>'
                    f'<td class="num">{secs(x["seconds"])}</td><td class="small">{e(summary[:160])}</td></tr>')
    table = ('<table><thead><tr><th>#</th><th>Check</th><th>Result</th><th class="num">Time</th><th>Summary</th></tr></thead>'
             f'<tbody>{"".join(rows)}</tbody></table>')
    # Each check in full: the failures first.
    order = sorted(s["results"], key=lambda x: x["result"] not in ("FAIL", "ERROR"))
    blocks = []
    for x in order:
        items = []
        for t in x["details"]:
            if "\n" in t:
                items.append(f"<li><pre>{e(t.rstrip())}</pre></li>")
            else:
                cls = "ok" if t.startswith("✓") else "no" if t.startswith("✗") else ""
                items.append(f'<li class="{cls}">{e(t[2:] if cls else t)}</li>')
        ev = []
        for label, rel in x["evidence"]:
            p = d / rel
            if p.suffix.lower() in MIME:
                src = img.src(p)
                ev.append(f'<figure><img src="{e(src)}" alt="{e(label)}"><figcaption>{e(label)}</figcaption></figure>' if src
                          else f'<span class="muted">{e(label)} (missing)</span>')
            elif img.inside(p) and not re.match(r"^[a-z][a-z0-9+.-]*:", rel, re.I):
                # A file of the run's, linked by its path (never a javascript: or other URL).
                ev.append(f'<a href="{e(str(p.resolve().relative_to(img.run_dir.resolve())))}">{e(label)}</a>')
            else:
                ev.append(f'<span class="muted">{e(label)}</span>')
        net = check_network_html(x.get("network"))
        failed = x["result"] in ("FAIL", "ERROR")
        was = f' <span class="muted small">last run: {e(x["was"].lower())}</span>' if x.get("was") else ""
        blocks.append(f'<div class="check{" failed" if failed else ""}"><h4><span class="mono">{e(x["id"])}</span> {e(x["name"])} '
                      f'{badge(x["result"].lower(), RESULT_CLASS[x["result"]])}{was}<span class="muted small">{secs(x["seconds"])}</span></h4>'
                      f'<ul>{"".join(items)}</ul>{net}{f"<div class=evidence>{chr(10).join(ev)}</div>" if ev else ""}</div>')
    return (f'<section class="checks">{head}' + (f'<table class="kv">{info}</table>' if info else "") + table
            + "".join(blocks) + "</section>")


def check_network_html(n: dict | None) -> str:
    """A check's own network use, one line: where it went (and who), the system's own counted."""
    if not n:
        return ""
    dests = []
    for f in n["flows"]:
        who = f" ({', '.join(f['processes'][:2])})" if f.get("processes") else ""
        dests.append(f'{e(f.get("name") or f["addr"])}{e(who)}'
                     + (f' {badge(f["state"], "bad")}' if f["state"] in ("no answer", "not sent", "refused") else ""))
    looks = sorted({x["name"] for x in n["lookups"]} - {f.get("name") for f in n["flows"]})
    parts = (["network: " + ", ".join(dests[:6]) + (f" and {len(dests) - 6} more" if len(dests) > 6 else "")] if dests else [])
    if looks:
        parts.append("looked up " + e(", ".join(looks[:6])) + (f" and {len(looks) - 6} more" if len(looks) > 6 else ""))
    sysn = f"the system's own: {n['system']}" if n["system"] else ""
    if not parts:
        return f'<div class="muted small netline">network: nothing{f" ({sysn})" if sysn else ""}</div>'
    return f'<div class="small netline">{"; ".join(parts)}{f" <span class=muted>({sysn})</span>" if sysn else ""}</div>'


def tests_html(s: dict) -> str:
    c = s["counts"]
    fails = "".join(f"<li class=mono>{e(f)}</li>" for f in s["failures"][:200])
    return (f'<section><h3>Tests <span class="count">{c["passed"]} passed · {c["failed"]} failed · {c["skipped"]} skipped'
            f' ({e(", ".join(s["formats"]))})</span></h3>'
            + (f'<div class="callout bad"><strong>Failed</strong><ul>{fails}</ul></div>' if fails else
               '<div class="callout ok">Every test passed.</div>') + "</section>")


def notes_html(s: dict, d: Path, img: Images) -> str:
    base = d / s.get("base", ".")
    body = markdown.to_html(s["markdown"], image=lambda src: img.src(base / src)
                            if not src.startswith(("http:", "https:", "data:")) else "", shift=2)
    return f'<section><h3>{e(s["title"])}</h3><div class="notes">{body}</div></section>'


def by_check_html(checks: dict | None) -> str:
    """Which check reached what (the checks' own network use): a row per check that used any."""
    rows = []
    for x in (checks or {}).get("results", []):
        n = x.get("network")
        if not n or not (n["flows"] or n["lookups"]):
            continue
        names = sorted({f.get("name") or f["addr"] for f in n["flows"]} | {lk["name"] for lk in n["lookups"]})
        procs = sorted({p for f in n["flows"] for p in f.get("processes") or []} | {p for lk in n["lookups"] for p in lk.get("processes") or []})
        rows.append(f'<tr><td class="mono">{e(x["id"])}</td><td>{e(x["name"])}</td><td>{e(", ".join(names[:8]))}'
                    f'{f" and {len(names) - 8} more" if len(names) > 8 else ""}</td><td class="muted">{e(", ".join(procs[:4]))}</td></tr>')
    if not rows:
        return ""
    return ('<h4 style="margin:12px 0 4px">By check</h4><table><thead><tr><th>#</th><th>Check</th><th>Reached or looked up</th>'
            f'<th>Process</th></tr></thead><tbody>{"".join(rows)}</tbody></table>')


def network_html(s: dict, checks: dict | None = None) -> str:
    v = s.get("verdict")
    sys_f, sys_l = s.get("system_flows", []), s.get("system_lookups", [])
    parts = [f'<h3>Network <span class="count">{"allowed" if s["allowed"] else "blocked"} · {len(s["flows"])} destinations · '
             f'{len(s["lookups"])} lookups'
             + (f' · and the system\'s own: {len(sys_f)} destinations, {len(sys_l)} lookups' if sys_f or sys_l else "")
             + f' · {s["packets"]} packets</span></h3>']
    if v:
        names = ", ".join(v["processes"])
        if v["state"] == "failed":
            parts.append(f'<div class="callout bad"><strong>{e(names)} reached what it shouldn\'t:</strong><ul>'
                         + "".join(f'<li>{e(b["what"])} {e(b["host"])} ({e(b["proto"])}/{e(b["port"])}, {e(b["state"])})</li>'
                                   for b in v["breaches"][:30]) + "</ul></div>")
        elif v["state"] == "ok":
            parts.append(f'<div class="callout ok"><strong>{e(names)}</strong>: '
                         + ("no network use." if not v["used"] else "only what's allowed.") + "</div>")
        elif v["state"] == "unknown":
            parts.append(f'<div class="callout info">{e(names)}: not traced here ({e(v.get("why", ""))}).</div>')
    by = s["traced"]
    if not by and s.get("procs_note"):
        parts.append(f'<p class="muted small">Processes not traced: {e(s["procs_note"])}</p>')

    def procs(ps):
        names = []
        for p in ps or []:
            if p["comm"] not in names:
                names.append(p["comm"])
        return e(", ".join(names[:3]) + (f" +{len(names) - 3}" if len(names) > 3 else ""))
    if s["flows"]:
        parts.append('<table><thead><tr><th>Destination</th><th>Port</th><th>What</th>' + ("<th>Process</th>" if by else "")
                     + '<th class="num">Packets out / in</th><th class="num">Data out / in</th><th></th></tr></thead><tbody>'
                     + "".join(f'<tr><td>{e(f.get("name") or "")} <span class="mono muted">{e(f["addr"])}</span></td>'
                               f'<td class="mono">{e(f["proto"])}{"/" + e(f["port"]) if f.get("port") is not None else ""}</td>'
                               f'<td class="muted">{e(f["kind"])}</td>' + (f'<td>{procs(f.get("processes"))}</td>' if by else "")
                               + f'<td class="num">{f["out_packets"]} / {f["in_packets"]}</td>'
                               f'<td class="num">{size(f["out_bytes"])} / {size(f["in_bytes"])}</td>'
                               f'<td>{badge(f["state"], "answered" if f["state"] == "answered" else "bad" if f["state"] in ("no answer", "not sent") else "")}</td></tr>'
                               for f in s["flows"][:300]) + "</tbody></table>")
    if s["lookups"]:
        parts.append('<table><thead><tr><th>DNS lookup</th><th>Type</th>' + ("<th>Process</th>" if by else "")
                     + '<th>Addresses</th><th></th></tr></thead><tbody>'
                     + "".join(f'<tr><td class="mono">{e(x["name"])}</td><td class="muted">{e(x["type"])}{" · mDNS" if x.get("mdns") else ""}</td>'
                               + (f'<td>{procs(x.get("processes"))}</td>' if by else "")
                               + f'<td class="mono small muted">{e(", ".join(x.get("addrs") or []))}</td>'
                               f'<td>{badge(x["state"], "answered" if x["state"] == "answered" else "bad" if x["state"] == "not sent" else "")}</td></tr>'
                               for x in s["lookups"][:300]) + "</tbody></table>")
    if not s["flows"] and not s["lookups"]:
        parts.append(f'<p class="muted">{"Nothing beyond the system" + chr(39) + "s own." if sys_f or sys_l else "No network use seen."}</p>')
    parts.append(by_check_html(checks))
    if sys_f or sys_l:
        # The system's own (time, updates, certificate checks, telemetry): apart, smaller.
        rows = "".join(f'<tr><td>{e(f.get("name") or "")} <span class="mono muted">{e(f["addr"])}</span></td>'
                       f'<td class="mono">{e(f["proto"])}{"/" + e(f["port"]) if f.get("port") is not None else ""}</td>'
                       f'<td>{procs(f.get("processes"))}</td><td class="num">{f["out_packets"]} / {f["in_packets"]}</td>'
                       f'<td>{badge(f["state"], "answered" if f["state"] == "answered" else "")}</td></tr>' for f in sys_f[:200])
        names = ", ".join(sorted({x["name"] for x in sys_l}))
        parts.append('<h4 class="muted" style="margin:12px 0 4px">The system\'s own <span class="small">(time, updates, '
                     'certificate checks, telemetry)</span></h4>'
                     + (f'<table class="small"><tbody>{rows}</tbody></table>' if rows else "")
                     + (f'<p class="muted small">Lookups: {e(names)}</p>' if names else ""))
    return f'<section>{"".join(parts)}</section>'


def environment_html(s: dict) -> str:
    return ('<section><h3>Environment</h3><table class="kv">'
            + "".join(f"<tr><th>{e(k)}</th><td>{e(v)}</td></tr>" for k, v in s["items"]) + "</table></section>")


def screenshots_html(s: dict, d: Path, img: Images) -> str:
    figs = []
    for x in s["images"]:
        src = img.src(d / x["path"])
        if src:
            figs.append(f'<figure><img src="{e(src)}" alt="{e(x["label"])}"><figcaption>{e(x["label"])}</figcaption></figure>')
    return f'<section><h3>Screenshots</h3><div class="shots">{"".join(figs)}</div></section>' if figs else ""


def output_html(s: dict, dir_rel: str) -> str:
    marked = ""
    if s["marked"]:
        marked = ('<div class="callout bad"><strong>Lines that look like failures</strong><pre>'
                  + "\n".join(f"{i + 1:>5}  {e(t)}" for i, t in s["marked"]) + "</pre></div>")
    hits = {i for i, _ in s["marked"]}
    body = "".join(f'<span class="{"hit" if s["first"] + k in hits else ""}"><span class="ln">{s["first"] + k + 1}</span>{e(t)}</span>\n'
                   for k, t in enumerate(s["lines"]))
    more = (f'<p class="muted small">The last {len(s["lines"])} of {s["total"]} lines; all of them: '
            f'<a href="{e(dir_rel)}/{e(s["file"])}">{e(dir_rel)}/{e(s["file"])}</a></p>' if s["total"] > len(s["lines"]) else "")
    return f'<section><h3>Output <span class="count">{s["total"]} lines</span></h3>{marked}<pre class="out">{body}</pre>{more}</section>'


def artifacts_html(s: dict, dir_rel: str) -> str:
    rows = "".join(f'<tr><td class="mono"><a href="{e(dir_rel)}/{e(f["path"])}">{e(f["path"])}</a></td><td class="num">{size(f["size"])}</td></tr>'
                   for f in s["files"])
    more = f'<p class="muted small">and {s["more"]} more</p>' if s["more"] else ""
    return f'<section><h3>Artifacts <span class="count">{len(s["files"]) + s["more"]}</span></h3><table>{rows}</table>{more}</section>'


# ---- the page ---------------------------------------------------------------------------------

def target_html(t: dict, run_dir: Path, img: Images, alone: bool) -> str:
    d = run_dir / t["dir"]
    out = []
    for s in t["sections"]:
        k = s["kind"]
        out.append(checks_html(s, d, img) if k == "checks" else tests_html(s) if k == "tests"
                   else notes_html(s, d, img) if k == "notes" else network_html(s, next((c for c in t["sections"] if c["kind"] == "checks"), None)) if k == "network"
                   else environment_html(s) if k == "environment" else screenshots_html(s, d, img) if k == "screenshots"
                   else output_html(s, t["dir"]) if k == "output" else artifacts_html(s, t["dir"]) if k == "artifacts" else "")
    v = t["verdict"]
    phases = " · ".join(f'{e(p["name"])} {secs(p["seconds"])}' for p in t["phases"])
    head = (f'<h2>{e(t["name"])} {badge(v["state"], v["state"])}</h2><div class="vline">{e(v["line"])}</div>'
            + (f'<div class="phases">{e(t["layers"])}</div>' if t.get("layers") else "")
            + (f'<div class="callout">{badge("other layers", "new")} not what it ran on last time ({e(t["layers_changed"])})</div>'
               if t.get("layers_changed") else "")
            + (f'<div class="phases">{phases}</div>' if phases else ""))
    return f'<div class="target{" alone" if alone else ""}">{head}{"".join(out)}</div>'


def summary_html(rep: dict) -> str:
    rows = []
    for t in rep["targets"]:
        c = next((s for s in t["sections"] if s["kind"] == "checks"), None)
        ts = next((s for s in t["sections"] if s["kind"] == "tests"), None)
        n = next((s for s in t["sections"] if s["kind"] == "network"), None)
        checks = " · ".join(f"{v} {k.lower()}" for k, v in c["counts"].items() if v) if c else ""
        tests = f'{ts["counts"]["passed"]} passed, {ts["counts"]["failed"]} failed' if ts else ""
        net = ""
        if n:
            v = n.get("verdict")
            net = (badge("unexpected", "failed") if v and v["state"] == "failed" else badge("ok", "ok") if v and v["state"] == "ok"
                   else f'{len(n["flows"])} destinations')
        rows.append(f'<tr><td><a href="#t-{e(t["dir"])}">{e(t["name"])}</a></td><td>{badge(t["verdict"]["state"], t["verdict"]["state"])}</td>'
                    f'<td>{e(checks)}</td><td>{e(tests)}</td><td>{net}</td><td class="num">{secs(t["seconds"])}</td></tr>')
    return ('<table><thead><tr><th>Target</th><th>Result</th><th>Checks</th><th>Tests</th><th>Network</th>'
            f'<th class="num">Time</th></tr></thead><tbody>{"".join(rows)}</tbody></table>')


def to_html(rep: dict, run_dir: Path) -> str:
    run_dir = Path(run_dir)
    img = Images(run_dir)
    b, r, v = rep["brand"], rep["run"], rep["verdict"]
    project = r["project"] or "wjtest"
    title = b["title"] or project
    kind = KIND_TITLE.get(r["kind"], r["kind"].title())
    logo = img.src(Path(b["logo"]), trusted=True) if b.get("logo") else default_logo(b["accent"])
    footer = b["footer"] or f"Report by wjtest {r['wjtest']}"
    dur = (r["ended"] - r["started"]) if r.get("ended") and r.get("started") else None
    src = r.get("source") or {}
    facts = [("Run", r["id"]), ("Started", when(r["started"])), ("Took", secs(dur) if dur else ""), ("On", r["host"]),
             ("Source", f'{src.get("commit", "")}{" (with changes)" if src.get("dirty") else ""}' if src.get("commit") else ""),
             ("Command", r.get("command") or "")]
    prev = rep.get("previous")
    if prev:
        facts.append(("Previous run", f'{prev["id"]}: {prev["verdict"]["state"]}'))
    facts_html = "".join(f"<span>{e(k)} <b>{e(x)}</b></span>" for k, x in facts if x)
    many = len(rep["targets"]) > 1
    body = "".join(f'<a id="t-{e(t["dir"])}"></a>' + target_html(t, run_dir, img, not many) for t in rep["targets"])
    return f"""<!doctype html>
<html lang="en" class="theme-{e(b.get("theme", "light"))}"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{e(title)} · {e(kind)} · {e(r["id"])}</title>
<meta name="generator" content="wjtest {e(r["wjtest"])}">
<style>{STYLE.read_text()}
:root {{ --accent: {e(b["accent"])}; }}
{margins(f"{title} · {kind}", r["id"], footer, b.get("theme") == "dark")}</style></head>
<body><main>
<header class="mast"><img class="logo" src="{e(logo)}" alt="">
  <div class="titles"><h1>{e(title)}</h1><div class="sub">{e(kind)}{f" · {e(project)}" if b["title"] and project != title else ""}</div></div></header>
<div class="facts">{facts_html}</div>
<div class="verdict v-{e(v["state"])}"><strong>{e(v["state"])}</strong><span>{e(v["line"])}</span></div>
{summary_html(rep) if many else ""}
{body}
<footer class="foot"><span>{e(footer)}</span><span>{e(r["id"])}</span></footer>
</main></body></html>
"""
