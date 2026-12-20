// wjtest's web UI: Errors: what went wrong in wjtest itself. (ui/app.js loads the modules.)
import { $main, API, link, state } from "./core.js";
import { api, esc, toast } from "./helpers.js";
import { badge, btn, gb, guardBtn, help, holdBtn, memBar, onNode, pageHead, whereLink } from "./screentools.js";
import { ago } from "./views.js";
import { hubComputers } from "./machines.js";
import { compName } from "./startwhere.js";
import { originLabel, runDur } from "./start.js";
import { nodeDot } from "./settings.js";
import { route } from "./routing.js";
import { dialog, field } from "./workbench.js";
import { fitNav, n0, sizeTxt, when2 } from "./disks.js";
import { onLan, refreshSoon } from "./theme.js";
import { settingsHtml, wireSettings } from "./limits.js";

// ---- errors: what went wrong in wjtest itself (refused requests, its own failures, the UI's),
// to read, copy, clear. Failed jobs and runs aren't errors: Activity has them (a red count on
// its tab for the ones not seen yet).
// Shown twice: as a red mark beside the setup menu (only while there are errors, a link to
// them), and on the menu's Errors entry.
function setErrorCount(n) {
  const text = n > 99 ? "99+" : String(n || "");
  for (const id of ["errcount", "errcount2"]) {
    const el = document.getElementById(id);
    if (el) { el.textContent = text; el.hidden = !n; }
  }
  const link = document.getElementById("errlink");
  if (link) {
    link.hidden = !n;
    link.title = `${n} failed: wjtest's own failures, on every computer (click to read them; refused requests are listed there too)`;
  }
  fitNav();
}
const errorText = (e) => `[${new Date(e.time * 1000).toLocaleString()}] ${e.kind}: ${e.title}` +
  `${e.user || e.origin ? ` (${[e.user, e.origin && originLabel(e.origin)].filter(Boolean).join(", ")})` : ""}${e.job ? ` job ${e.job}` : ""}\n${e.message || ""}`.trimEnd();
export async function copyText(text, what = "copied") {
  try { await navigator.clipboard.writeText(text); toast(what); } catch (_) { toast("couldn't copy: select the text and copy it", true); }
}

// Every computer's errors (this one's and its nodes'), each marked with its computer. Each has
// a class (daemon/errors.py): failed (what the header counts), refused (someone was told no,
// and saw why), unreachable (another computer didn't answer).
async function labErrors() {
  const lists = await Promise.all(hubComputers().map((w) => api("/errors", { where: w }).then((l) => l.map((e) => ({ ...e, where: w })), () => [])));
  return lists.flat().sort((a, b) => b.time - a.time);
}
const failedCount = (list) => list.filter((e) => e.class === "failed").length;
// Copies run from this computer (wjtest copy, Copy to…; each says how far it is: POST
// /copies): a chip in the header while one is under way, and a line with a bar on the
// machine's row, on the computer it comes from and the one it goes to. Asked every 1.5 s while
// one is under way, every 15 s otherwise (one started in a terminal).
const copies = { list: [], timer: null, live: new Set() };
const copyLive = (c) => c.state === "sending" || c.state === "checking";
const copyPct = (c) => (c.total ? Math.min(100, Math.floor((100 * c.done) / c.total)) : null);
function copyLineHtml(c, w) {
  const dir = c.from === w ? `to ${compName(c.to)}` : `from ${compName(c.from)}`;
  const what = c.unit || `${c.kind} ${c.ref}`;
  if (c.state === "done") return `<span class="prog">${badge("copied", "ok")}<span class="pstatus muted">${esc(what)} ${esc(dir)}</span></span>`;
  if (c.state === "cancelled") return `<span class="prog" title="${esc(c.status)}">${badge("cancelled", "")}<span class="pstatus muted">${esc(what)} ${esc(dir)}${c.status && c.status !== "cancelled" ? `: ${esc(c.status.replace(/^cancelled, /, ""))}` : ""}</span></span>`;
  if (c.state === "failed") return `<span class="prog" title="${esc(c.status)}">${badge("copy failed", "bad")}<span class="pstatus muted">${esc(what)} ${esc(dir)}: ${esc(c.status)}</span></span>`;
  const pct = c.state === "checking" ? null : copyPct(c);
  const bar = pct == null ? '<span class="pbar busy"><span></span></span>' : `<span class="pbar"><span style="width:${pct}%"></span></span><span class="pct">${pct}%</span>`;
  const stop = c.status === "cancelling" ? `<span class="muted">cancelling…</span>`
    : btn("Cancel", { copycancel: c.id, cwhat: `${what} ${dir}`, title: "Stop this copy" }, "small");
  if (c.state === "checking") return `<span class="prog" title="${esc(c.status || "")}">${bar}<span class="pstatus">copying ${esc(what)} ${esc(dir)} <span class="muted">· checking what arrived</span></span>${stop}</span>`;
  const how = `${c.total ? `${sizeTxt(c.done)} of ${sizeTxt(c.total)}` : ""}${c.rate ? ` · ${sizeTxt(c.rate)}/s` : ""}`;
  return `<span class="prog" title="${esc(c.status || "")}">${bar}<span class="pstatus">copying ${esc(c.status && !["starting", "cancelling"].includes(c.status) ? c.status : what)} ${esc(dir)}${how ? ` <span class="muted">· ${how}</span>` : ""}</span>${stop}</span>`;
}
// The copies on computer w (from or to it) of a machine's units.
const copiesOf = (w, machine) => copies.list.filter((c) => c.machine === machine && (c.from === (w || "") || c.to === (w || "")));
export const copySlot = (machine) => `<span class="copyslot" data-copym="${esc(machine)}">${copiesOf(state.where, machine).map((c) => copyLineHtml(c, state.where || "")).join("")}</span>`;
function paintCopies() {
  document.querySelectorAll("[data-copym]").forEach((el) => {
    const html = copiesOf(state.where, el.dataset.copym).map((c) => copyLineHtml(c, state.where || "")).join("");
    if (el.innerHTML !== html) el.innerHTML = html;
  });
  const chip = document.getElementById("copylink");
  if (!chip) return;
  const live = copies.list.filter(copyLive);
  chip.hidden = !live.length;
  if (!live.length) return;
  const c = live[0], pct = c.state === "checking" ? null : copyPct(c);
  chip.href = c.job ? `#/job/${encodeURIComponent(c.job)}` : "#/jobs";
  chip.title = live.map((x) => `${x.unit || x.ref}: ${compName(x.from)} → ${compName(x.to)}${x.state === "checking" ? " (checking)" : copyPct(x) != null ? ` ${copyPct(x)}%` : ""}`).join("\n");
  chip.innerHTML = `<span class="pbar${pct == null ? " busy" : ""}"><span${pct == null ? "" : ` style="width:${pct}%"`}></span></span>${live.length > 1 ? `${live.length} copies` : `copying${pct == null ? "" : ` ${pct}%`}`}`;
}
export async function copiesPoll() {
  clearTimeout(copies.timer);
  if (!document.hidden) {
    try { copies.list = await api("/copies", { local: true, quiet: true }); } catch (_) { /* an older wjtestd: none */ }
    // One that just ended: what it made shows on the page.
    const live = new Set(copies.list.filter(copyLive).map((c) => c.id));
    if ([...copies.live].some((id) => !live.has(id))) refreshSoon(0);
    copies.live = live;
    paintCopies();
  }
  copies.timer = setTimeout(copiesPoll, copies.live.size ? 1500 : 15000);
}

export async function errorsPoll() {
  if (document.hidden) return;
  try { setErrorCount(failedCount(await labErrors())); } catch (_) { /* next time */ }
}
// The same error again: on the same computer, of the same kind, the same request or job with
// its ids left out ("DELETE /leases/l-5cd0d9 → 409" and "…/l-526151 → 409" are one).
const errKeyTitle = (t) => t.replace(/\/instances\/([^/\s]+)\/[^/\s]+/g, "/instances/$1/…")
  .replace(/\b([jlrue])-[0-9a-f]{4,}\b/g, "$1-…").replace(/\bdbg-[0-9a-f]{3,}\b/g, "dbg-…").replace(/\b[0-9a-f]{8,}\b/g, "…");
function errGroups(list) {
  const m = new Map();
  for (const e of list) {
    const k = `${e.where}|${e.class}|${e.kind}|${errKeyTitle(e.title)}`;
    if (!m.has(k)) m.set(k, { key: k, where: e.where, class: e.class, kind: e.kind, title: errKeyTitle(e.title), items: [] });
    m.get(k).items.push(e);                   // newest first, as the list is
  }
  return [...m.values()];
}
const ERR_CLASSES = [
  ["failed", "Failed", "wjtest's own failures (the daemon's, errors in this page): what the header counts. Failed jobs and runs are in Activity."],
  ["refused", "Refused", "Requests someone was told no to, with why (they saw it already). Kept a week."],
  ["unreachable", "Unreachable", "Another computer didn't answer (restarting, offline). Kept a week."]];
export async function viewErrors() {
  const list = await labErrors();
  setErrorCount(failedCount(list));
  const lab = (state.nodes || []).length > 0;
  const groups = errGroups(list);
  const kind = { request: ["request", "warn"], job: ["job", "bad"], ui: ["UI", "run"] };
  const whereTag = (w) => (lab ? `<span class="errwhere">${nodeDot(w)}${esc(w || state.info?.name || "this computer")}</span>` : "");
  const card = (g) => {
    const e = g.items[0], n = g.items.length;
    const span = n > 1 ? `${ago(e.time)} · first ${ago(g.items[n - 1].time)}` : ago(e.time);
    const others = g.items.slice(1);
    return `<div class="panel errcard" data-egroup="${esc(g.key)}">
      <div class="row">${badge(...(kind[g.kind] || [g.kind, ""]))}${whereTag(g.where)}<strong class="errtitle">${esc(g.title)}</strong>
        ${n > 1 ? `<span class="badge errn" title="${n} times">×${n}</span>` : ""}
        <div class="spacer"></div><span class="muted" style="font-size:12.5px" title="${esc(new Date(e.time * 1000).toLocaleString())}">${span}</span>
        ${btn("Copy", { errcopy: g.key })}<button class="linkish errx" data-errdismiss="${esc(g.key)}" title="${n > 1 ? `dismiss all ${n}` : "dismiss"}">✕</button></div>
      <div class="muted" style="font-size:12.5px">${[e.user, e.origin && originLabel(e.origin)].filter(Boolean).map(esc).join(" · ")}${e.job ? ` · <a href="${whereLink(g.where, `job/${esc(e.job)}`)}">job ${esc(e.job)}</a>` : ""}${e.page ? ` · ${esc(e.page)}` : ""}</div>
      ${e.message ? `<pre class="log errmsg">${esc(e.message)}</pre>` : ""}
      ${others.length ? `<details class="errmore"><summary class="muted asmall">${others.length} more time${others.length === 1 ? "" : "s"}</summary>
        ${others.map((x) => `<div class="errocc"><span class="muted" title="${esc(new Date(x.time * 1000).toLocaleString())}">${ago(x.time)}</span>
          <span>${esc(x.title)}</span><span class="muted">${[x.user, x.origin && originLabel(x.origin)].filter(Boolean).map(esc).join(" · ")}</span>
          ${x.job ? `<a href="${whereLink(g.where, `job/${esc(x.job)}`)}">job ${esc(x.job)}</a>` : ""}
          ${x.message && x.message !== e.message ? `<pre class="log errmsg">${esc(x.message)}</pre>` : ""}</div>`).join("")}</details>` : ""}
    </div>`;
  };
  const section = ([cls, label, tip]) => {
    const gs = groups.filter((g) => g.class === cls);
    if (!gs.length) return cls === "failed" ? `<div class="panel empty">Nothing failed.</div>` : "";
    const n = gs.reduce((s, g) => s + g.items.length, 0);
    const head = `<h2 class="errsect" title="${esc(tip)}">${label} <span class="muted">${n}${gs.length !== n ? ` · ${gs.length} kinds` : ""}</span></h2>`;
    return cls === "failed" ? `${head}${gs.map(card).join("")}`
      : `<details class="errfold"><summary>${head}</summary><p class="muted asmall">${esc(tip)}</p>${gs.map(card).join("")}</details>`;
  };
  $main.innerHTML = `${pageHead("Errors", { small: list.length ? `${failedCount(list)} failed` : "",
      info: `What went wrong in wjtest itself${lab ? " on every computer of the lab" : ""}: its own failures (counted in the header), requests refused, and computers that didn't answer. Failed jobs and runs aren't here: they're in Activity, whose tab counts the unseen ones. The same error again is one row, with how many times.`,
      acts: list.length ? btn("Copy all", { errcopy: "*" }) + guardBtn("Clear", { errclear: "1", title: `Clears all ${list.length} errors${lab ? " on every computer" : ""}.` }) : "" })}
    ${list.length ? ERR_CLASSES.map(section).join("") : '<div class="panel empty">No errors.</div>'}`;
  $main.onclick = async (ev) => {
    const b = ev.target.closest("button");
    if (!b) return;
    if (b.dataset.errcopy) {
      const pick = b.dataset.errcopy === "*" ? list : groups.find((g) => g.key === b.dataset.errcopy)?.items || [];
      await copyText(pick.map(errorText).join("\n\n"), pick.length > 1 ? `${pick.length} errors copied` : "copied");
    } else if (b.dataset.errdismiss) {
      const g = groups.find((x) => x.key === b.dataset.errdismiss);
      if (!g) return;
      try { await api(`DELETE /errors?ids=${g.items.map((x) => encodeURIComponent(x.id)).join(",")}`, { where: g.where }); route(); }
      catch (e) { toast(e.message, true); }
    } else if (b.dataset.errclear) {
      try { await Promise.all([...new Set(list.map((e) => e.where))].map((w) => api("DELETE /errors", { where: w }))); route(); } catch (e) { toast(e.message, true); }
    }
  };
  state.cleanup.push(() => { $main.onclick = null; });
}

// The page's own errors (a bug in it), to the Errors page.
let reported = 0;
function reportUiError(title, message) {
  if (message === "unauthorized" || /unauthorized/.test(title) || reported++ > 20) return;   // signed out: nothing to report, nor anywhere to
  api("/errors", { method: "POST", body: { title, message, page: location.hash } }).catch(() => {});
}

// What deleting a download means: what downloads it again.
const dlAgain = (f) => (f.partial ? "an unfinished download (a build resumes or restarts it)"
  : f.manual ? "the next Windows build downloads it again; if Microsoft's link fails, it needs downloading by hand (WJTEST_WIN_ISO)"
    : (f.wanted || []).length ? `the next build of ${f.wanted.map(esc).join(", ")} downloads it again`
      : "no machine's next build uses it");

// One download in detail (the Downloads page's names, a version's source in the disk tree):
// where it is or was, where it came from, its size and SHA-256 against what was recorded when
// images were built from it, what uses it; its SHA-256 on demand, deleting the copy.
export async function downloadInfo(name) {
  let x;
  try { x = await api(`/downloads/${encodeURIComponent(name)}`); } catch (e) { toast(e.message, true); return; }
  const shaRow = () => {
    const mark = x.matches === true ? ` ${badge("matches the record", "ok")}` : x.matches === false ? ` ${badge("differs from the record", "bad")}` : "";
    const rec = x.recorded_sha256 && x.recorded_sha256 !== x.sha256
      ? `<div class="muted">recorded when built: <code class="mono">${esc(x.recorded_sha256)}</code></div>` : "";
    const now = x.sha256 ? `<code class="mono">${esc(x.sha256)}</code>${mark}`
      : x.recorded_sha256 && !x.present ? "" : '<span class="muted">not read yet</span>';
    const btnHtml = x.present && !x.partial ? ` <button type="button" data-dlsha>${x.sha256 ? "Read again" : "Compute"}</button>` : "";
    return `${now}${btnHtml}${rec}${!x.sha256 && !x.recorded_sha256 && !x.present ? '<span class="muted">not recorded</span>' : ""}`;
  };
  const built = (x.built || []).map((b) => `${esc(b.machine)} ${esc(b.version)}${b.current ? ` ${badge("current", "ok")}` : ""}`).join("<br>");
  const rec = x.recorded.find((r) => r.size) || {};
  const body = () => `<table class="kv"><tbody>
      <tr><th>File</th><td><code>${esc(x.name)}</code> ${x.present ? (x.partial ? badge("partial", "warn") : badge("in downloads", "ok")) : badge("deleted from downloads", "")}</td></tr>
      <tr><th>Where</th><td><code>${esc(x.path)}</code>${x.present ? "" : ' <span class="muted">(was)</span>'}</td></tr>
      <tr><th>From</th><td>${x.url ? (/^https?:/.test(x.url) ? `<a href="${esc(x.url)}" target="_blank" rel="noopener">${esc(x.url)}</a>` : `<code>${esc(x.url)}</code>`) : '<span class="muted">not recorded</span>'}${x.kind ? ` <span class="muted">· ${esc(x.kind)}</span>` : ""}</td></tr>
      <tr><th>Size</th><td>${x.present ? `${sizeTxt(x.size)} <span class="muted">(${n0(x.size)} bytes${x.bytes !== x.size ? `, ${sizeTxt(x.bytes)} on disk` : ""})</span>`
        : rec.size ? `${sizeTxt(rec.size)} <span class="muted">(recorded)</span>` : '<span class="muted">-</span>'}${x.present && rec.size && rec.size !== x.size ? ` ${badge(`recorded ${n0(rec.size)} bytes`, "warn")}` : ""}</td></tr>
      <tr><th>Downloaded</th><td>${x.modified ? esc(x.modified.replace("T", " ")) : rec.downloaded ? `${esc(rec.downloaded.replace("T", " "))} <span class="muted">(recorded)</span>` : '<span class="muted">-</span>'}</td></tr>
      <tr><th>SHA-256</th><td data-sharow>${shaRow()}</td></tr>
      <tr><th>Built from it</th><td>${built || '<span class="muted">nothing</span>'}</td></tr>
      <tr><th>If deleted</th><td>${x.present ? `Built images keep working (they never read it again); ${dlAgain(x)}.` : '<span class="muted">already gone: the next build that needs it downloads it again</span>'}</td></tr>
    </tbody></table>
    ${x.present ? `<div class="row">${(x.manual || x.present && !(x.wanted || []).length ? holdBtn : guardBtn)("Delete the copy", { dldel: x.name, confirm: `Delete ${x.name} (${gb(x.bytes)})? Built images keep working; ${dlAgain(x).replace(/<[^>]+>/g, "")}.` })}
      ${x.building.length ? `<span class="muted">waits until ${x.building.map(esc).join(", ")} is done</span>` : ""}</div>` : ""}`;
  dialog(x.name, body(), { submit: "", wide: true, onOpen: (dlg) => dlg.addEventListener("click", async (ev) => {
    if (ev.target.closest("[data-dlsha]")) {
      const b = ev.target.closest("[data-dlsha]");
      b.disabled = true;
      b.textContent = "reading…";
      try {
        x = await api(`/downloads/${encodeURIComponent(name)}/sha256`, { method: "POST" });
        dlg.querySelector("[data-sharow]").innerHTML = shaRow();
      } catch (e) { toast(e.message, true); b.disabled = false; b.textContent = "Compute"; }
      return;
    }
    const del = ev.target.closest("[data-dldel]");
    if (del && del.dataset.held) {
      try {
        const r = await api(`DELETE /downloads/${encodeURIComponent(name)}`);
        toast(`${name} deleted (${gb(r.bytes)} freed)`);
        dlg.close();
        route();
      } catch (e) { toast(e.message, true); }
    }
  }) });
}

// downloads/: the cloud images and ISOs images were built from. A built image no longer
// needs them; the next build of a new version fetches them again.
// A download under way: a bar with how far, how fast, and how long is left.
export function dlProgress(x, cancel = true) {
  const mb = (b) => `${(b / 1024 ** 2).toFixed(b >= 100 * 1024 ** 2 ? 0 : 1)} MB`;
  const left = x.total && x.speed > 0 ? Math.max(0, (x.total - x.bytes) / x.speed) : null;
  const pct = x.percent ?? (x.total ? Math.floor((100 * x.bytes) / x.total) : null);
  return `<span class="prog dlprog"><span class="pbar${pct == null ? " busy" : ""}"><span${pct == null ? "" : ` style="width:${pct}%"`}></span></span>
    <span class="pstatus">${pct == null ? mb(x.bytes) : `${pct}% · ${mb(x.bytes)} of ${mb(x.total)}`} · ${mb(x.speed || 0)}/s${left != null ? ` · ${runDur(left)} left` : ""}</span>
    ${cancel ? guardBtn("Cancel", { dlcancel: x.name, title: "Stops this download and deletes what came so far." }) : ""}</span>`;
}

export async function viewDownloads() {
  const [dl, exps] = await Promise.all([api("/downloads"), api("/exports").catch(() => [])]);
  const total = dl.files.reduce((a, f) => a + f.bytes, 0);
  const rows = dl.files.map((f) => {
    const built = f.built.map((b) => `${esc(b.machine)} ${esc(b.version)}${b.current ? "" : ' <span class="muted">(older)</span>'}`).join("<br>");
    const again = dlAgain(f);
    const confirmText = `Delete ${f.name} (${gb(f.bytes)})? Built images keep working; ${again.replace(/<[^>]+>/g, "")}.`;
    return `<tr><td><button class="linkish" data-dlinfo="${esc(f.name)}" title="details"><code>${esc(f.name)}</code></button>${f.partial ? " " + badge("partial", "warn") : ""}</td>
      <td class="num">${gb(f.bytes)}</td>
      <td class="muted" style="white-space:nowrap">${esc(f.modified.slice(0, 16).replace("T", " "))}</td>
      <td>${built || '<span class="muted">nothing built here</span>'}</td>
      <td class="acts">${(f.partial || (!f.manual && (f.wanted || []).length) ? guardBtn : holdBtn)("Delete", { act: `DELETE /downloads/${encodeURIComponent(f.name)}`, label: `delete ${f.name}`, confirm: confirmText, reload: "1" })}</td></tr>`;
  }).join("");
  $main.innerHTML = `${pageHead("Storage", { small: `${state.where ? `${onNode()} · ` : ""}downloads: ${dl.files.length} file${dl.files.length === 1 ? "" : "s"} · ${gb(total)}`,
      info: "Cloud images and installer ISOs that builds start from. Built machines don't need them." })}
    ${dl.building.length ? `<p>${badge("building", "run")} <span class="muted">deleting waits until ${dl.building.map(esc).join(", ")} is done</span></p>` : ""}
    <div id="dlactive">${dlActiveHtml(dl.active || [])}</div>
    <div class="panel scroll">${rows ? `<table><thead><tr><th>File</th><th class="num">Size</th><th>Downloaded</th><th>Built from it</th><th></th></tr></thead><tbody>${rows}</tbody></table>` : '<div class="empty">No downloads.</div>'}</div>
    <div class="foot">In <code>${esc(dl.dir)}</code></div>
    <h2>Exports</h2>
    <div class="panel scroll">${exps.length ? `<table><thead><tr><th>File</th><th class="num">Size</th><th>Made</th><th></th></tr></thead><tbody>${exps.map((x) =>
      `<tr><td><code>${esc(x.name)}</code>${x.partial ? " " + badge("being written", "run") : ""}</td><td class="num">${sizeTxt(x.bytes)}</td>
        <td class="muted">${when2(x.made)}</td><td class="acts"><div class="row">${x.partial ? "" : `<a href="${API}${state.base}/exports/${encodeURIComponent(x.name)}">Download</a>`}
        ${x.partial ? "" : holdBtn("Delete", { act: `DELETE /exports/${encodeURIComponent(x.name)}`, label: `delete ${x.name}`, confirm: `Delete the export ${x.name}?`, reload: "1" })}</div></td></tr>`).join("")}</tbody></table>`
      : '<div class="empty">None yet.</div>'}</div>`;
  // While something downloads: its bar, every second (the page itself when one ends).
  if ((dl.active || []).length) {
    const tick = async () => {
      try {
        const a = await api("/downloads/active");
        if (!a.length) { refreshSoon(0); return; }
        const el = document.getElementById("dlactive");
        if (el && !el.matches(":hover")) el.innerHTML = dlActiveHtml(a);   // not under the pointer: a Cancel being clicked
      } catch (_) { /* next time */ }
    };
    state.timers.push(setInterval(tick, 1000));
  }
}
function dlActiveHtml(list) {
  return list.length ? `<h2>Downloading now</h2><div class="panel">${list.map((x) => `<div class="dlrow"><div><code>${esc(x.name)}</code>
      <div class="muted asmall" title="${esc(x.url)}">${esc(x.url)}</div></div>${dlProgress(x)}</div>`).join("")}</div>` : "";
}

// System: this machine, or the node picked at the top: its memory, disk and where wjtest's files go.
const systemHead = (info) => pageHead("System", { small: `${esc(info.name || info.node)} · wjtestd ${esc(info.version)}` });

// What paired browsers are (Lab › Browsers): the browsers paired with this computer (or the node picked).
export function browsersInfo() {
  const where = state.where;
  const X = where ? esc(where) : "this computer";
  return `${where ? `<p>Browsers on ${X}'s local network that may open its UI.</p><p>A browser paired with this computer reaches ${X} through it.</p>`
      : `<p>Browsers on the local network (a phone, another computer) that may open this UI, after pairing once with a QR code. Nothing is installed there.</p>
         <p>HTTPS with this computer's own certificate: each browser asks once to trust it. A browser paired here also reaches the remote computers this computer uses.</p>`}
      <p>Browsers paired with ${X} act as ${where ? "its own user" : "this computer's user"}, and always have control of its screen, whoever else may.</p>`;
}

const sumOf = (o) => Object.values(o || {}).reduce((x, y) => x + y, 0);

// Reports' look on this computer ([report] theme in config.toml): the next runs' reports.
const REPORT_THEMES = [["light", "Light", "Light pages, on screen and in the PDF"],
  ["dark", "Dark", "Dark pages, on screen and in the PDF"],
  ["auto", "Auto", "The HTML follows the viewer's system setting; the PDF is light"]];
// System's tabs (settings/system/<tab>): what the computer is, where its disk goes, what's set on it.
const SYS_TABS = [["", "Overview"], ["disk", "Disk usage"], ["limits", "Limits"], ["prefs", "Preferences"]];
export const pageTabs = (tabs, cur, base) => `<nav class="ptabs" aria-label="Sections">${tabs.map(([k, l]) =>
  `<a href="${link(k ? `${base}/${k}` : base)}"${k === cur ? ' class="on" aria-current="page"' : ""}>${l}</a>`).join("")}</nav>`;
export async function viewNode(tab = "") {
  const [info, st] = await Promise.all([api("/info"), api("/storage")]);
  // Preferences: the desktop widget (this computer's own page) and reports' look; none, no tab.
  const tabs = SYS_TABS.filter(([k]) => k !== "prefs" || !state.where || info.report_theme);
  if (!tabs.some(([k]) => k === tab)) { location.replace(link("settings/system")); return; }
  const head = `${systemHead(info)}${pageTabs(tabs, tab, "settings/system")}`;
  if (tab === "disk") {
    $main.innerHTML = `${head}${storageHtml(st)}`;
    $main.querySelectorAll("tr.fold").forEach((tr) => tr.addEventListener("click", () => {
      tr.classList.toggle("open");
      $main.querySelectorAll(`tr.${tr.dataset.fold}`).forEach((x) => x.classList.toggle("folded"));
    }));
    return;
  }
  if (tab === "limits") {
    // Limits: what the computer gives its machines, and to whom. A computer
    // with control of it changes them from here; any other sees them.
    const data = await api("/settings");
    const ro = !data.can_change;
    const X = state.where ? esc(state.where) : "this computer";
    $main.innerHTML = `${head}
      <p class="slead">${ro ? `${roBadge(`only computers with control of ${state.where} change these`)} Only computers with control of ${X} change these.`
        : "Changes apply at once. Empty a field to go back to its default."}</p>
      <div id="limits">${settingsHtml(data, ["capacity", "leases", "paired", "agents", "cleanup"], ro)}</div>`;
    wireSettings(document.getElementById("limits"), data, ro);
    return;
  }
  if (tab === "prefs") {
    $main.innerHTML = `${head}<div class="panel setrows">
      ${state.where ? "" : `<div id="wwidget">${setRow("Desktop widget", "…", "")}</div>`}
      ${info.report_theme ? setRow("Report theme", `The look of every run's report here, unless a project's <code>[report] theme</code> says otherwise.`,
        `<div class="seg" id="rtheme">${REPORT_THEMES.map(([v, label, tip]) =>
          `<label title="${esc(tip)}"><input type="radio" name="rtheme" value="${v}"${info.report_theme === v ? " checked" : ""}>${label}</label>`).join("")}</div>`) : ""}
    </div>`;
    if (!state.where) widgetRow();
    document.getElementById("rtheme")?.addEventListener("change", async (ev) => {
      try {
        await api("/report/theme", { method: "PUT", body: { theme: ev.target.value } });
        toast(`reports: ${REPORT_THEMES.find(([v]) => v === ev.target.value)[1].toLowerCase()} from the next run (wjtest report --rebuild for one made already)`);
      } catch (e) { toast(e.message, true); route(); }
    });
    return;
  }
  const home = sumOf(st.parts);
  const usedPct = Math.round(100 * (1 - st.free / st.total));
  const meter = (pct, cls = "") => `<div class="bar sysbar${cls}"><div style="width:${Math.min(100, pct)}%"></div></div>`;
  // wjtest's share of the disk, by kind: the big ones, the rest together.
  const kinds = Object.entries(st.parts).sort((a, b) => b[1] - a[1]);
  const big = kinds.filter(([, v]) => home && v / home >= 0.03).slice(0, 4);
  const rest = home - big.reduce((x, [, v]) => x + v, 0);
  const segs = [...big, ...(rest > 0 ? [["other", rest]] : [])];
  const segCls = (k, i) => (k === "other" ? "seg4" : `seg${i}`);
  const stack = home ? `<div class="stack">${segs.map(([k, v], i) => `<span class="${segCls(k, i)}" style="width:${(100 * v) / home}%" title="${esc(k)}: ${sizeTxt(v)}"></span>`).join("")}</div>
    <div class="legend">${segs.map(([k, v], i) => `<span><i class="${segCls(k, i)}"></i>${esc(k)} <span class="muted">${sizeTxt(v)}</span></span>`).join("")}</div>` : "";
  const facts = [
    info.home ? `<dt>Home</dt><dd><code>${esc(info.home)}</code></dd>` : "",
    info.pid ? `<dt>Daemon</dt><dd>wjtestd <span class="muted">pid</span> ${info.pid}</dd>` : "",
    info.listen ? `<dt>Network</dt><dd>takes connections from other machines on <code>${esc(info.listen)}</code></dd>` : "",
    state.where ? `<dt>This computer</dt><dd>paired as ${esc(info.you)}: may ${info.control ?? info.admin ? "test and control" : info.test === false ? "nothing (paused)" : "test"}</dd>` : ""].join("");
  $main.innerHTML = `${head}
    <div class="panel systop">
      <div class="sysstat"><div class="k">Memory for machines</div>
        <div class="v">${Math.round(info.used_mb / 1024)} GiB <span class="muted">in use of ${Math.round(info.capacity_mb / 1024)} GiB${info.free_mb != null ? ` · ${Math.round(info.free_mb / 1024)} GiB free on the computer` : ""}</span></div>${memBar(info)}</div>
      <div class="sysstat"><div class="k">Disk</div>
        <div class="v">${gb(st.free)} <span class="muted">free of ${gb(st.total)}</span></div>${meter(usedPct, usedPct > 90 ? " warn" : "")}</div>
      <div class="sysstat"><div class="k">wjtest's files <a class="asmall" href="${link("settings/system/disk")}">details</a></div>
        <div class="v">${gb(home)}</div>${stack}</div>
    </div>
    ${facts ? `<div class="panel"><dl class="facts">${facts}</dl></div>` : ""}`;
}

// A setting on a panel: its name and what it does on the left, its control on the right.
const setRow = (name, desc, ctl, extra = "") =>
  `<div class="setrow"><div class="setinfo"><div class="setk">${name}${extra}</div>${desc ? `<div class="setd">${desc}</div>` : ""}</div>${ctl ? `<div class="setctl">${ctl}</div>` : ""}</div>`;

// System › Desktop widget (widgetctl.py): this computer's, started and stopped here, and
// whether it starts at login. On this computer's own page only (it's this desktop's).
async function widgetRow(body) {
  const el = document.getElementById("wwidget");
  if (!el) return;
  let w;
  try { w = await api("/widget", body ? { method: "POST", body } : {}); }
  catch (e) {
    if (body) { toast(e.message, true); return widgetRow(); }
    el.innerHTML = `<span class="muted">${esc(e.message)}</span>`;
    return;
  }
  if (!document.body.contains(el)) return;
  const why = !w.qt ? "It needs Qt for Python here: PySide6, or the distribution's PyQt6 (e.g. <code>apt install python3-pyqt6</code>)."
    : !w.running && !w.session ? "Nobody is logged in at this computer's desktop now." : "";
  const state1 = !w.qt ? badge("no Qt", "warn") : w.running ? badge("running", "ok") : badge("not running", "");
  el.innerHTML = setRow("Desktop widget", why || "Who tests what here, the load and the lab, on this computer's desktop. Also in the tray's menu.",
      w.running ? btn("Stop", { wrun: "0", title: "Close it on this computer's desktop" })
        : btn("Start", { wrun: "1", title: "Show it on this computer's desktop now" }, w.qt ? "primary" : ""), ` ${state1}`)
    + setRow("Start at login", "Opens the widget at login to this desktop.",
      `<label class="switch" title="${esc(w.where)}"><input type="checkbox" id="wlogin"${w.at_login ? " checked" : ""} aria-label="Start the desktop widget at login"><span class="track"></span></label>`)
    + setRow("Widget window", "Above every window, among them, or under them on the desktop.",
      `<div class="seg" id="wstack">${[["top", "On top"], ["normal", "Normal"], ["below", "Below"]].map(([v, label]) =>
        `<label><input type="radio" name="wstack" value="${v}"${w.stacking === v ? " checked" : ""}>${label}</label>`).join("")}</div>`);
  el.querySelector("[data-wrun]")?.addEventListener("click", (ev) => {
    ev.preventDefault();
    ev.stopPropagation();
    ev.target.disabled = true;
    widgetRow({ running: ev.target.dataset.wrun === "1" });
  });
  el.querySelector("#wlogin")?.addEventListener("change", (ev) => widgetRow({ at_login: ev.target.checked }));
  el.querySelector("#wstack")?.addEventListener("change", (ev) => widgetRow({ stacking: ev.target.value }));
}

// This machine's screen for others (daemon/hostscreen.py): its VNC server (run outside wjtest:
// x11vnc, wayvnc, macOS Screen Sharing), the password wjtestd logs in with, and which paired
// computers may see and control it ([node] host_screen: admins = control, users = all). A device
// paired over the LAN is this machine's own user: it always may.
const SCREEN_POLICIES = [["off", "No one", "No paired computer sees this screen"],
  ["admins", "Computers with control", "Computers with control may watch, and take control with a lease"],
  ["users", "Every paired computer", "Every paired computer may take control with a lease; those with control may also watch"]];
export function screenSharingHtml(x, sharing = true) {
  const server = !x.manage ? `<span class="muted">only computers with control of ${esc(state.where)} see its server</span>` : x.server ? `${badge("running", "ok")} <span class="muted">${esc(x.server)} at <code>${esc(x.vnc)}</code></span>`
    : `${badge("not running", "")} <span class="muted">nothing answers at <code>${esc(x.vnc)}</code></span>`;
  const ro = !!state.where;                 // [node] host_screen: that computer's own setting
  const opts = SCREEN_POLICIES.map(([v, label, tip]) => `<label title="${esc(tip)}"><input type="radio" name="spolicy" value="${v}"${x.policy === v ? " checked" : ""}${ro ? " disabled" : ""}>${label}</label>`).join("");
  const pw = x.manage ? `<dt>Password</dt><dd>${x.password ? badge("set", "ok") : badge("not set", "warn")}
        <form id="spw" class="row" style="display:inline-flex;gap:6px;margin-left:8px"><input class="text" type="password" name="pw" placeholder="the server's VNC password" autocomplete="new-password">
        <button>${x.password ? "Change" : "Set"}</button>${x.password ? guardBtn("Remove", { spwclear: "1", tip: "wjtest can't connect to this screen if its server asks for the password." }) : ""}</form></dd>` : "";
  const intro = ro || sharing ? "" : `<p class="asmall" style="margin:0 2px 10px">${badge("remote access off", "warn")}
      no one can connect until it's on (<a href="${whereLink("", "lab")}">the Lab</a>).</p>`;
  return `${intro}
    <div class="panel"><dl class="facts">
      <dt>VNC server</dt><dd>${server}${x.problem ? `<div class="asmall" style="margin-top:4px">${badge("no picture", "bad")} ${esc(x.problem)}</div>` : ""}</dd>
      ${pw}
      <dt>Who may</dt><dd><div class="row" style="gap:8px"><div class="seg${ro ? " ro" : ""}" id="spolicy" title="${esc(SCREEN_POLICIES.find(([v]) => v === x.policy)?.[2] || "")}">${opts}</div>${ro ? roBadge() : ""}</div></dd>
      ${x.holder ? `<dt>Control</dt><dd><strong>${esc(x.holder)}</strong> has control${x.pair ? ` (paired with ${esc(x.pair)})` : ""}</dd>` : ""}
    </dl></div>`;
}
export function wireScreenSharing() {
  const put = async (path, body, msg) => {
    try { await api(path, { method: "PUT", body }); toast(msg); route(); } catch (e) { toast(e.message, true); }
  };
  document.getElementById("spolicy")?.addEventListener("change", (ev) =>
    put("/host/screen/policy", { policy: ev.target.value }, SCREEN_POLICIES.find(([v]) => v === ev.target.value)[2]));
  document.getElementById("spw")?.addEventListener("submit", (ev) => {
    ev.preventDefault();
    if (ev.target.pw.value) put("/host/screen/password", { password: ev.target.pw.value }, "password set");
  });
  $main.querySelector("[data-spwclear]")?.addEventListener("click", (ev) => {
    ev.preventDefault();
    put("/host/screen/password", { password: "" }, "password removed");
  });
}

// Where wjtest's files go: by machine and by kind, with the clean-up buttons.
function storageHtml(st) {
  const pf = st.parts_files || {}, pp = st.per_files || {};
  // Each size's tooltip: the files' own sizes too, in both units, for comparing with a file manager.
  const filesTip = (used, files) => files == null ? "" :
    ` title="${sizeTxt(used)} taken on disk; the files add up to ${sizeTxt(files)} = ${(files / 1e9).toFixed(1)} GB in decimal units (as a file manager shows them). VM disks are sparse: they take less than their size."`;
  const cell = (b, files) => `<td class="num"${filesTip(b, files)}>${sizeTxt(b)}</td>`;
  const home = sumOf(st.parts);
  const homeFiles = st.parts_files ? sumOf(pf) : null;
  // By kind: the ones that matter, the small ones folded into one row (opened on a click).
  const kinds = Object.entries(st.parts).sort((a, b) => b[1] - a[1]);
  const share = (v) => (home ? Math.round((100 * v) / home) : 0);
  const kindRow = ([k, v], cls = "") => `<tr class="${cls}"><td>${esc(k)}</td>${cell(v, pf[k])}<td class="num"><span class="sharebar"><span style="width:${share(v)}%"></span></span>${share(v)}%</td></tr>`;
  const main = kinds.filter(([, v]) => home && v / home >= 0.01), small = kinds.filter((x) => !main.includes(x));
  const smallSum = small.reduce((x, [, v]) => x + v, 0);
  const kindRows = main.map((x) => kindRow(x)).join("") + (small.length
    ? `<tr class="fold" data-fold="smallkinds" title="${small.map(([k]) => esc(k)).join(", ")}"><td>${small.length} smaller ones</td><td class="num">${sizeTxt(smallSum)}</td><td class="num">${share(smallSum)}%</td></tr>`
      + small.map((x) => kindRow(x, "smallkinds folded")).join("") : "");
  // By machine: a heading row per kind (with its total), its machines under it.
  const groups = Object.entries(st.per).map(([kind, m]) => [kind, m, sumOf(m)]).filter(([, , t]) => t > 0).sort((a, b) => b[2] - a[2]);
  const perRows = groups.map(([kind, m, t]) => `<tr class="grouphead"><td>${esc(kind)}</td>${cell(t, pp[kind] ? sumOf(pp[kind]) : null)}</tr>`
    + Object.entries(m).sort((a, b) => b[1] - a[1]).map(([k, v]) => `<tr class="groupitem"><td>${esc(k)}</td>${cell(v, pp[kind]?.[k])}</tr>`).join("")).join("");
  return `<div class="phead sysdisk">
      <div class="sub">${gb(home)} in <code title="${esc(st.root)}">${esc(st.root)}</code></div>
      <div class="acts">
      ${guardBtn("Clean up downloads", { act: "/storage/clean", label: "clean", title: "Deletes the installers and images that machines were built from: downloaded again when needed. Built machines keep working." })}
      ${holdBtn("Remove unused images", { act: "/images/gc", label: "image gc", tip: "Deletes the image versions and layers nothing uses: older versions, the layers built on them, failed builds, saved layers past their date." })}</div></div>
    <div class="two storage">
      <div class="panel scroll"><table><thead><tr><th>By machine</th><th class="num">On disk</th></tr></thead>
        <tbody>${perRows || '<tr><td class="muted">Nothing yet.</td><td></td></tr>'}</tbody></table></div>
      <div class="panel scroll"><table><thead><tr><th>By kind</th><th class="num">On disk</th><th class="num">Share</th></tr></thead>
        <tbody>${kindRows}</tbody><tfoot><tr class="total"><td>Total</td>${cell(home, homeFiles)}<td></td></tr></tfoot></table></div></div>`;
}

// Lab › Browsers, drawn in el: the local network UI and the browsers paired with this computer, or
// (read-only) with the node picked.
export async function browsersPart(el) {
  if (state.where) {
    const x = await api("/lan", { quiet: true }).catch((e) => e);     // refused unless this user is its admin: said here
    if (!el.isConnected) return;
    if (x instanceof Error) { el.innerHTML = remoteDenied(x, `${state.where}'s paired browsers`); return; }
    const rows = (x.devices || []).map((dv) => `<tr><td><strong>${esc(dv.name)}</strong></td>
        <td class="muted">${esc((dv.paired || "").replace("T", " "))}</td><td class="muted">${esc((dv.last_seen || "").replace("T", " "))}</td>
        <td class="mono muted">${esc(dv.ip || "")}</td></tr>`).join("");
    el.innerHTML = `<div class="panel sharepanel"><label class="switch"><input type="checkbox" disabled ${x.running ? "checked" : ""}><span class="track"></span>
        <span><strong>Web UI on the local network</strong> ${roBadge()}<span class="muted asmall">${x.running
          ? `On: ${x.urls.slice(0, 2).map((u) => `<code>${esc(u)}</code>`).join(" · ")}` : `Off: ${esc(state.where)}'s UI is available on ${esc(state.where)} only.`}</span></span></label></div>
      <div class="phead" style="margin:18px 0 8px"><h2 style="margin:0">Paired browsers</h2></div>
      <div class="panel${x.running ? "" : " dimmed"}">${rows ? `<table class="lantable"><thead><tr><th>Browser</th><th>Paired</th><th>Last seen</th><th>From</th></tr></thead><tbody>${rows}</tbody></table>`
        : `<div class="empty">No paired browsers.</div>`}</div>`;
    return;
  }
  lanPanel(el);
}

// Phones and other devices on the local network (lan.py): the web UI there on or off, pairing
// with a QR code, the paired browsers (each can be removed). Seen from a paired browser itself: its
// list only (turning it on or off and pairing are for this machine's own UI).
async function lanPanel(el) {
  let x, you = "";
  try {
    if (onLan()) { const dv = await api("/devices", { local: true }); x = { devices: dv.devices, running: true, remote: true }; you = dv.you; }
    else x = await api("/lan", { local: true });
  } catch (e) { el.innerHTML = ""; return; }
  if (!el.isConnected) return;
  const rows = (x.devices || []).map((dv) => `<tr><td><strong>${esc(dv.name)}</strong>${dv.id === you ? ` ${badge("this browser", "ok")}` : ""}</td>
      <td class="muted">${esc((dv.paired || "").replace("T", " "))}</td><td class="muted">${esc((dv.last_seen || "").replace("T", " "))}</td>
      <td class="mono muted">${esc(dv.ip || "")}</td>
      <td class="acts">${guardBtn("Remove", { lanrevoke: dv.id, confirm: `Remove ${dv.name}? It has to pair again to use wjtest.` })}</td></tr>`).join("");
  const devices = rows ? `<table class="lantable"><thead><tr><th>Browser</th><th>Paired</th><th>Last seen</th><th>From</th><th></th></tr></thead><tbody>${rows}</tbody></table>`
    : `<div class="empty">No paired browsers.</div>`;
  const lanTitle = '<strong>Web UI on the local network</strong>';
  el.innerHTML = x.remote ? `<div class="panel"><p class="muted" style="margin:0">This session runs in a paired browser. Pairing browsers and switching the local network UI
      are done on the computer itself.</p></div><div class="phead" style="margin:18px 0 8px"><h2 style="margin:0">Paired browsers</h2></div><div class="panel">${devices}</div>`
    : `<div class="panel sharepanel">
      <label class="switch"><input type="checkbox" id="lanswitch" ${x.running ? "checked" : ""}><span class="track"></span><span>${lanTitle}</span></label>
      ${x.running ? `<p class="asmall" style="margin-bottom:0">${badge("on", "ok")} Available at ${x.urls.slice(0, 2).map((u) => `<code>${esc(u)}</code>`).join(" · ")}${x.urls.length > 2 ? " …" : ""}</p>`
        : `<p class="muted asmall" style="margin-bottom:0">Off: the UI is available on this computer only.${(x.devices || []).length ? " Paired browsers stay paired." : ""}</p>`}</div>
    <div class="phead" style="margin:18px 0 8px"><h2 style="margin:0">Paired browsers ${help(browsersInfo())}</h2>
      <div class="acts">${x.running ? btn("Pair a browser…", { lanpair: "1" }, "primary") : ""}</div>
      ${x.running || !(x.devices || []).length ? "" : '<div class="sub">Paired browsers cannot connect while the local network UI is off.</div>'}</div>
    <div class="panel${x.running ? "" : " dimmed"}">${devices}</div>`;
  el.querySelector("#lanswitch")?.addEventListener("change", async (ev) => {
    ev.target.disabled = true;
    try { await api("/lan", { method: "POST", local: true, body: { enabled: ev.target.checked } }); } catch (e) { toast(e.message, true); }
    if (el.isConnected) lanPanel(el);
  });
  el.onclick = async (ev) => {
    const b = ev.target.closest("button");
    if (!b) return;
    const d = b.dataset;
    try {
      if (d.lanon || d.lanoff) { b.disabled = true; await api("/lan", { method: "POST", local: true, body: { enabled: !!d.lanon } }); }
      if (d.lanrevoke) { await api(`DELETE /devices/${encodeURIComponent(d.lanrevoke)}`, { local: true }); toast("removed"); }
      if (d.lanpair) await pairDialog();
    } catch (e) { toast(e.message, true); }
    if (el.isConnected) lanPanel(el);
  };
}
// The pairing code as a QR code (and its addresses), until a device uses it or it runs out.
async function pairDialog() {
  const p = await api("/devices/pair", { method: "POST", local: true });
  // wjtest's themed code (qrart.js, at level H: its mark covers the middle), or a plain one
  // (level M, square modules) for a camera that won't read the styled one.
  const [{ qrCode }, { qrArt }] = await Promise.all([import("/ui/qr.js"), import("/ui/qrart.js")]);
  let plain = false;
  const draw = (box, u) => {
    const qr = qrCode(u, plain ? "M" : "H");
    if (!qr) { box.textContent = "(the address is too long for a QR code: type it instead)"; return; }
    // Twice the size it's shown at (sharp on dense screens), a whole number of pixels a module.
    const cell = Math.max(2, Math.floor((240 * 2) / (qr.size + 8)));
    const { canvas } = qrArt(qr, cell * (qr.size + 8), { plain });
    canvas.setAttribute("role", "img");
    canvas.setAttribute("aria-label", `QR code: ${u.split("#")[0]}`);
    box.replaceChildren(canvas);
  };
  const before = (await api("/devices", { local: true })).devices.length;
  let timer = 0;
  const f = dialog("Pair a browser", `
    <div class="pairbox"><div class="pairqr"><div id="pairqr"></div>
        <label class="opt pairplain"><input type="checkbox" id="pairplainbox"><span class="asmall">Plain code <small class="muted">(if the camera won't read this one)</small></span></label></div>
      <div class="pairtext"><p style="margin-top:0">Scan this with the phone's camera (or the other computer's), and open the link.</p>
        ${p.urls.length > 1 ? `${field("Address", `<select id="pairurl">${p.urls.map((u) => `<option value="${esc(u)}">${esc(u.split("#")[0])}</option>`).join("")}</select>`,
          "if the phone can't reach the first one, another of this computer's")}` : ""}
        <p class="muted asmall">Its browser then warns that the certificate isn't trusted: it's this computer's own, made by wjtest
          (${esc((p.fingerprint || "").slice(0, 23))}…). Continue, and the browser is paired.</p>
        <p class="asmall" id="pairstate"><span class="pspin"></span> waiting for the browser · <span id="pairleft">${Math.round(p.expires_in / 60)} min</span> left, works once</p>
        <details><summary class="muted asmall">The address, to type instead</summary><code class="pairlink" id="pairlink">${esc(p.urls[0])}</code></details></div></div>`,
  { submit: "", wide: true, onOpen: (dlg) => {
    const t0 = Date.now();
    const box = dlg.querySelector("#pairqr"), current = () => dlg.querySelector("#pairurl")?.value || p.urls[0];
    draw(box, current());
    dlg.querySelector("#pairurl")?.addEventListener("change", (ev) => {
      draw(box, ev.target.value);
      dlg.querySelector("#pairlink").textContent = ev.target.value;
    });
    dlg.querySelector("#pairplainbox").addEventListener("change", (ev) => { plain = ev.target.checked; draw(box, current()); });
    timer = setInterval(async () => {
      const left = p.expires_in - (Date.now() - t0) / 1000;
      const st = dlg.querySelector("#pairstate");
      if (left <= 0) { st.innerHTML = `${badge("expired", "warn")} make a new code to pair another browser`; clearInterval(timer); return; }
      dlg.querySelector("#pairleft").textContent = left > 90 ? `${Math.round(left / 60)} min` : `${Math.round(left)} s`;
      try {
        const now = (await api("/devices", { local: true })).devices;
        if (now.length > before) {
          st.innerHTML = `${badge("paired", "ok")} <strong>${esc(now[now.length - 1].name)}</strong> can use wjtest now`;
          clearInterval(timer);
        }
      } catch (_) { /* next time */ }
    }, 2000);
  } });
  await f;
  clearInterval(timer);
}

// A remote computer's own settings, shown as they are there: what only that computer may
// change (its paired browsers, its remote access) is read-only here.
export const roBadge = (why = `changed on ${state.where} itself`) => `<span class="badge ro" title="${esc(why)}">read-only</span>`;
const remoteDenied = (e, what) => `<div class="panel"><div class="empty"><p style="margin-top:0"><strong>${esc(what)}</strong></p>
    <p class="muted">${e.status === 403 ? `Only computers with control of ${esc(state.where)} see this.`
      : esc(e.message)}</p></div></div>`;

// What runs once every module is loaded (ui/app.js calls it, in the modules' order).
export function start() {
  window.addEventListener("error", (ev) => reportUiError(`${ev.message || "error"}`, `${ev.filename || ""}:${ev.lineno || ""}:${ev.colno || ""}\n${ev.error?.stack || ""}`));
  window.addEventListener("unhandledrejection", (ev) => {
    const r = ev.reason;
    if (r && r.status) return;   // a request the daemon refused: it keeps that one itself
    // A fetch or stream cut off (the page left, the computer restarted): not a bug in the page.
    if (r?.name === "AbortError" || /NetworkError|Failed to fetch|Load failed|input stream|network error/i.test(String(r?.message || r))) return;
    reportUiError(`unhandled: ${r?.message || r}`, r?.stack || String(r));
  });
}
