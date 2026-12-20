// wjtest's web UI: Helpers: escaping, the API, toasts, dialogs' small parts. (ui/app.js loads the modules.)
import { $main, API, authHeaders, link, session, state } from "./core.js";
import { drawTask } from "./screentools.js";
import { layoutStage, showTab } from "./activity.js";
import { notPairedHtml, onLan } from "./theme.js";

// ---- helpers ------------------------------------------------------------------------------
// Text for HTML, an attribute's value too (double- or single-quoted).
// A menu open on the page: a page that draws itself again waits until it's closed (drawn
// again, the page would close it under the pointer).
export const menuOpen = () => !!document.querySelector(".menu.open");
export const esc = (s) => String(s ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
  .replace(/"/g, "&quot;").replace(/'/g, "&#39;");
// HTML with every value escaped unless it's raw(): html`<b>${name}</b>${raw(btn("Stop"))}`. For new
// code: a value forgotten can't become markup (a guest's, a recipe's or another node's text).
class RawHtml { constructor(s) { this.s = String(s ?? ""); } toString() { return this.s; } }
export const raw = (s) => (s instanceof RawHtml ? s : new RawHtml(s));
export function html(strings, ...vals) {
  const one = (v) => (v instanceof RawHtml ? v.s : Array.isArray(v) ? v.map(one).join("") : esc(v));
  return new RawHtml(strings.reduce((out, str, i) => out + str + (i < vals.length ? one(vals[i]) : ""), ""));
}

// This tab, for the daemon's job grouping (X-Wjtest-Origin): the jobs it starts show
// together on the Jobs page.
export const ORIGIN = (() => {
  let id = "";
  try { id = sessionStorage.getItem("wjtest.origin") || ""; } catch (_) { /* no storage */ }
  if (!id) {
    id = "ui:" + Math.random().toString(16).slice(2, 8);
    try { sessionStorage.setItem("wjtest.origin", id); } catch (_) { /* no storage */ }
  }
  return id;
})();

// path may start with "DELETE " (actions kept as data attributes).
// Refused on this computer: wjtestd couldn't tell this browser is its own user's (another user's,
// or a system where it can't look: daemon/localpeer.py). wjtest's link signs it in instead.
export const signInHtml = () => `<div class="panel"><h3>This browser isn't signed in</h3>
  <p>The UI opens without signing in for the user wjtest runs as. This browser wasn't recognised as
  theirs, so open the UI from the tray icon, or with <code>wjtest ui</code>: that link signs this
  browser in, and it stays signed in after that.</p></div>`;

export async function api(path, opts = {}) {
  let method = opts.method || "GET";
  if (path.startsWith("DELETE ")) { method = "DELETE"; path = path.slice(7); }
  // opts.where: another computer's (a Running tab's, the Overview's), whatever the picker says.
  const base = opts.local ? "" : opts.where !== undefined ? (opts.where ? `/nodes/${encodeURIComponent(opts.where)}` : "") : state.base;
  const r = await fetch(API + base + path, {
    credentials: "same-origin", method,
    // A lab-wide fetch (another computer's, opts.where) or a poll that may fail (opts.quiet: a
    // computer starting again): its failure isn't kept as an error.
    headers: { ...authHeaders(), "X-Wjtest-Origin": ORIGIN, ...(opts.body ? { "Content-Type": "application/json" } : {}),
      ...(opts.quiet || (method === "GET" && opts.where !== undefined && opts.where !== state.where) ? { "X-Wjtest-Quiet": "1" } : {}) },
    body: opts.body ? JSON.stringify(opts.body) : undefined,
  });
  if (r.status === 401) {
    if (!onLan()) session.set("");                 // a session that ended: not sent again
    $main.innerHTML = onLan() ? notPairedHtml() : signInHtml();
    throw new Error("unauthorized");
  }
  if (!r.ok) { const e = new Error((await r.text()) || r.statusText); e.status = r.status; throw e; }
  return (r.headers.get("content-type") || "").includes("json") ? r.json() : r.text();
}

export function toast(msg, bad = false) {
  const t = document.createElement("div");
  t.className = "toast";
  t.innerHTML = `<span class="badge ${bad ? "bad" : "ok"}">${bad ? "error" : "ok"}</span> ${esc(msg)}${bad ? ` <a href="${link("errors")}" class="muted" style="white-space:nowrap">· Errors</a>` : ""}`;
  document.body.appendChild(t);
  setTimeout(() => t.remove(), bad ? 8000 : 3500);
}

// A VM page's task of several steps (Save and restart): shown at the top of its Output tab, the
// jobs' logs under it. Kept here, not in the page: the page redraws when the VM stops and starts,
// and draws the task again (and the tab it was on). Until the VM's next task.
export const pageTasks = new Map();             // ref -> {title, steps, log, cur, end, timer}
export const instTabs = new Map();              // a VM or container page's tab, kept across its redraws (by its tabs' data-memo)
export const taskPage = (ref) => document.getElementById("otask")?.dataset.ref === ref;
export function pageTask(ref, title, labels) {
  const old = pageTasks.get(ref);
  if (old) clearInterval(old.timer);
  const t = { ref, title, steps: labels.map((label) => ({ label, state: "todo", t0: 0, t1: 0 })), log: "", cur: "", end: null };
  t.timer = setInterval(() => drawTask(t), 1000);
  pageTasks.set(ref, t);
  if (taskPage(ref)) showTab("output");
  drawTask(t);
  return t;
}
// A VM or container page's layout: the screen and the tabs (both), the tabs only (the screen
// disconnected), or the screen only (the tabs folded to their strip; a tab clicked unfolds them).
// Remembered per page in this browser. ctl: {start, stop} of its screen; none: tabs only.
const LAYOUTS = [
  ["both", "Screen and tabs", '<svg viewBox="0 0 16 16"><rect x="1.5" y="1.5" width="13" height="13" rx="1.5"/><path d="M1.5 10h13"/></svg>'],
  ["tabs", "Tabs only (the screen hidden and disconnected)", '<svg viewBox="0 0 16 16"><rect x="1.5" y="1.5" width="13" height="13" rx="1.5"/><path d="M1.5 5h13M5 1.5V5"/></svg>'],
  ["screen", "Screen only (the tabs folded: click one to unfold them)", '<svg viewBox="0 0 16 16"><rect x="1.5" y="1.5" width="13" height="10" rx="1.5"/><path d="M5.5 14.5h5"/></svg>'],
  ["focus", "Focus: the screen as big as the window, without the page's header or tabs (another layout brings them back)",
    '<svg viewBox="0 0 16 16"><path d="M1.5 5.5v-4h4M10.5 1.5h4v4M14.5 10.5v4h-4M5.5 14.5h-4v-4"/></svg>'],
];
const layoutsSaved = () => { try { return JSON.parse(localStorage.getItem("wjtest.layouts") || "{}"); } catch (_) { return {}; } };
export function layoutCtl(memo, ctl) {
  const el = document.getElementById("layoutsw");
  let mode = ctl ? layoutsSaved()[memo] || "both" : "tabs", started = false;
  const draw = () => {
    if (!el) return;
    el.innerHTML = LAYOUTS.map(([m, title, icon]) => `<button type="button" class="${m === mode ? "on" : ""}" data-layout="${m}" title="${esc(ctl ? title : "No screen: its tabs only")}"
      aria-label="${esc(title)}" aria-pressed="${m === mode}"${ctl ? "" : " disabled"}>${icon}</button>`).join("");
  };
  const apply = async (m) => {
    mode = m;
    document.body.classList.toggle("lay-tabs", m === "tabs");
    document.body.classList.toggle("lay-screen", m === "screen");
    document.body.classList.toggle("lay-focus", m === "focus");
    draw();
    if (ctl && m === "tabs" && started) { ctl.stop(); started = false; }
    if (ctl && m !== "tabs" && !started) { started = true; await ctl.start(); }
    requestAnimationFrame(layoutStage);
  };
  const choose = (m) => {
    const saved = layoutsSaved();
    saved[memo] = m;
    try { localStorage.setItem("wjtest.layouts", JSON.stringify(saved)); } catch (_) { /* no storage */ }
    apply(m);
  };
  el?.addEventListener("click", (ev) => { const b = ev.target.closest("[data-layout]"); if (b && ctl) choose(b.dataset.layout); });
  // Screen only: a tab clicked unfolds the tabs again.
  document.getElementById("tabbar")?.addEventListener("click", (ev) => { if (mode === "screen" && ev.target.closest(".tab")) choose("both"); });
  state.cleanup.push(() => { if (started) ctl?.stop(); document.body.classList.remove("lay-tabs", "lay-screen", "lay-focus"); });
  // A Running tab hidden: its screen let go; shown again: as it was.
  state.hide.push(() => { if (started) { ctl.stop(); started = false; } });
  state.show.push(() => apply(mode));
  apply(mode);
}

// A file sent to POST /uploads of a computer (base: "" here, /nodes/<name> a node's), its
// progress(percent) told as it goes, until signal (an AbortSignal) says stop: {id, name}.
export function uploadTo(base, file, progress = () => {}, signal = null) {
  return new Promise((ok, bad) => {
    const x = new XMLHttpRequest();
    x.open("POST", `${API}${base}/uploads?name=${encodeURIComponent(file.name)}`);
    x.withCredentials = true;
    x.setRequestHeader("Content-Type", "application/octet-stream");
    x.setRequestHeader("X-Wjtest-Origin", ORIGIN);
    Object.entries(authHeaders()).forEach(([k, v]) => x.setRequestHeader(k, v));
    x.upload.onprogress = (e) => { if (e.lengthComputable) progress(Math.round((100 * e.loaded) / e.total)); };
    x.onload = () => (x.status === 200 ? ok(JSON.parse(x.responseText)) : bad(new Error(x.responseText || x.statusText)));
    x.onerror = () => bad(new Error("the connection failed"));
    x.onabort = () => bad(new Error("cancelled"));
    if (signal?.aborted) { bad(new Error("cancelled")); return; }
    signal?.addEventListener("abort", () => x.abort());
    x.send(file);
  });
}
