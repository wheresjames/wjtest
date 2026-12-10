// wjtest's web UI: Running's tabs (viewRunning): a machine's page stays alive while another is shown. (ui/app.js loads the modules.)
import { $main, API, authHeaders, state } from "./core.js";
import { api, esc, pageTasks, toast } from "./helpers.js";
import { holdBtn, left } from "./screentools.js";
import { layoutStage, setTerms, showTab, terms } from "./activity.js";
import { route } from "./routing.js";

// ---- Running's tabs (viewRunning): a machine's page stays alive while another is shown ----
// A tab's page draws into an element of its own (state.pageEl) and has its own cleanups, timers,
// refresh, terminals and show/hide hooks: a context. Shown, they are the page's (state.*);
// hidden, its element is out of the document (its ids with it), its screen disconnected
// (layoutCtl's hide hook), its terminals, console and output streams going on.
export const tabCtx = new Map();                 // its key (running/<key>) -> its context
const BODY_PAGE = ["fill", "lay-tabs", "lay-screen", "lay-focus"];
export const runCalm = (f) => { try { f(); } catch (_) { /* gone */ } };
export function ctxMake(key, draw) {
  const el = document.createElement("div");
  el.className = "rpage";
  return { key, el, draw, drawn: false, stale: false, loading: null, body: [], cleanup: [], timers: [], refresh: null,
    addTerm: null, terms: new Map(), show: [], hide: [] };
}
function ctxEnter(c) {
  Object.assign(state, { cleanup: c.cleanup, timers: c.timers, refresh: c.refresh, addTerm: c.addTerm, show: c.show, hide: c.hide,
    pageEl: c.el, ctx: c });
  setTerms(c.terms);
}
function ctxSave(c) {
  Object.assign(c, { cleanup: state.cleanup, timers: state.timers, refresh: state.refresh, addTerm: state.addTerm,
    show: state.show, hide: state.hide, terms });
}
function ctxExit() {
  Object.assign(state, { cleanup: [], timers: [], refresh: null, addTerm: null, show: [], hide: [], pageEl: null, ctx: null });
  setTerms(new Map());
}
// The tab shown, hidden (route(), before anything else).
export function ctxSuspend() {
  const c = state.ctx;
  if (!c) return;
  ctxSave(c);
  c.hide.forEach(runCalm);
  c.body = BODY_PAGE.filter((k) => document.body.classList.contains(k));
  document.body.classList.remove(...BODY_PAGE);
  c.el.remove();
  ctxExit();
}
// A tab's page shown in `host`: drawn the first time, or if it asked to be while hidden.
export async function ctxShow(c, host) {
  host.appendChild(c.el);
  ctxEnter(c);
  if (!c.drawn || c.stale) { await ctxDraw(c); return; }
  document.body.classList.add(...c.body);
  c.show.forEach(runCalm);
  requestAnimationFrame(layoutStage);
  if (c.refresh) c.refresh();
}
// (Re)draws the tab shown: what its page had let go, then drawn afresh.
async function ctxDraw(c) {
  if (state.ctx !== c) { c.stale = true; return; }
  state.cleanup.forEach(runCalm);
  state.timers.forEach(clearInterval);
  document.body.classList.remove(...BODY_PAGE);
  Object.assign(c, { cleanup: [], timers: [], refresh: null, addTerm: null, terms: new Map(), show: [], hide: [], stale: false, drawn: true });
  ctxEnter(c);
  c.el.innerHTML = '<p class="muted" style="padding:0 16px">Loading…</p>';
  c.loading = c.draw().catch((e) => {
    if (e.message !== "unauthorized") c.el.innerHTML = `<p class="panel" style="margin:0 16px"><span class="badge bad">error</span> ${esc(e.message)}</p>`;
  });
  await c.loading;
  c.loading = null;
}
// A tab closed: its page let go for good.
export function ctxDrop(key) {
  const c = tabCtx.get(key);
  if (!c) return;
  tabCtx.delete(key);
  if (state.ctx === c) ctxSuspend();
  c.cleanup.forEach(runCalm);
  c.timers.forEach(clearInterval);
  c.el.remove();
}
// How a page asks to be drawn again (its machine started or stopped): route() for a page; a
// Running tab's own draw (when it's shown next, if it's hidden). Taken before the page's first await.
export function pageRedraw() {
  const c = state.ctx;
  if (!c) return () => route();
  return () => { if (state.ctx === c) ctxDraw(c); else c.stale = true; };
}
export const pageRoot = () => state.pageEl || $main;

export async function streamLog(jid, pre) {
  const box = document.getElementById("otask");
  if (pre.id === "log" && box) {
    // Something else started here: its output replaces the last task's (one under way goes on, unseen).
    const t = pageTasks.get(box.dataset.ref);
    if (t) { clearInterval(t.timer); pageTasks.delete(box.dataset.ref); }
    box.hidden = true;
    document.querySelector('#tabbar [data-tab="output"] .tmark')?.replaceChildren();
  }
  if (pre.id === "log" && document.getElementById("tabbar")) showTab("output");
  return streamText(`${API}${state.base}/jobs/${jid}/log?follow=1`, pre);
}

// Text that keeps coming (a job's or a run's log) into a <pre>: without the terminal's
// control sequences; a line redrawn with \r keeps its last state; scrolled along while at the end.
export async function streamText(url, pre) {
  pre.textContent = "";
  const r = await fetch(url, { credentials: "same-origin", headers: authHeaders() });
  if (!r.ok) { pre.textContent = await r.text(); return; }
  const reader = r.body.getReader();
  const dec = new TextDecoder();
  let cancelled = false;
  state.cleanup.push(() => { cancelled = true; reader.cancel(); });
  while (!cancelled) {
    let chunk;
    try { chunk = await reader.read(); } catch (_) { break; }   // cut off (the page left, the stream ended badly)
    const { value, done } = chunk;
    if (done) break;
    const atEnd = pre.scrollTop + pre.clientHeight >= pre.scrollHeight - 20;
    pre.textContent = (pre.textContent + dec.decode(value, { stream: true }).replace(/\x1b\][^\x07\x1b]*(\x07|\x1b\\)/g, "")
      .replace(/\x1b\[[0-9;?]*[ -\/]*[@-~]/g, "").replace(/\x1b[@-_]/g, "").replace(/\r\n/g, "\n"))
      .replace(/[^\n]*\r(?!\n)/g, "");
    if (pre.textContent.length > 2000000) pre.textContent = pre.textContent.slice(-1500000);
    if (atEnd) pre.scrollTop = pre.scrollHeight;
  }
}

// Refused, as someone is using it: said beside the button (at: where it was, as the page may have
// been redrawn), with a held button that does it anyway. True when that's held; false when it's
// closed, or after a click elsewhere.
export const atBtn = (b) => {
  const shown = [b, b?.closest(".menu")?.querySelector(".menubtn")].find((x) => x?.getClientRects().length);
  return shown?.getBoundingClientRect() || { left: window.innerWidth / 2 - 160, bottom: 80, top: 80 };
};
let closeAnyway = null;
export function askAnyway(at, message, label) {
  closeAnyway?.();
  return new Promise((done) => {
    const el = document.createElement("div");
    el.className = "anyway";
    el.setAttribute("role", "alertdialog");
    el.innerHTML = `<p>${esc(message.replace(/; force it to .*$/, ""))}.</p><div class="row">${holdBtn(label, { title: "They lose what they're doing there." })}<button type="button" data-anywayno="1">Close</button></div>`;
    document.body.appendChild(el);
    const left = Math.max(8, Math.min(at.left, window.innerWidth - el.offsetWidth - 8));
    const top = at.bottom + 6 + el.offsetHeight > window.innerHeight - 8 ? Math.max(8, at.top - 6 - el.offsetHeight) : at.bottom + 6;
    Object.assign(el.style, { left: `${left}px`, top: `${top}px` });
    const end = (yes) => {
      el.remove();
      document.removeEventListener("pointerdown", out, true);
      document.removeEventListener("keydown", key, true);
      window.removeEventListener("hashchange", no);
      closeAnyway = null;
      done(yes);
    };
    const no = () => end(false);
    const out = (ev) => { if (!el.contains(ev.target)) no(); };
    const key = (ev) => { if (ev.key === "Escape") no(); };
    closeAnyway = no;
    document.addEventListener("pointerdown", out, true);
    document.addEventListener("keydown", key, true);
    window.addEventListener("hashchange", no);
    el.addEventListener("click", (ev) => {
      const b = ev.target.closest("button");
      if (b?.dataset.anywayno) no();
      else if (b?.dataset.held) end(true);
    });
    el.querySelector("button.hold").focus();
  });
}

// An action that may be refused while someone holds the instance (askAnyway). b: its button.
export async function act(path, label, b = null) {
  const at = atBtn(b);
  try {
    const job = await api(path, { method: "POST" });
    toast(`${job.id || ""} ${label}`);
    return job;
  } catch (e) {
    if (e.status !== 409 || !/held by/.test(e.message)) { toast(e.message, true); return null; }
    if (!await askAnyway(at, e.message, "Do it anyway")) return null;
    try {
      const job = await api(`${path}${path.includes("?") ? "&" : "?"}force=1`, { method: "POST" });
      toast(`${job.id || ""} ${label} (forced)`);
      return job;
    } catch (e2) { toast(e2.message, true); return null; }
  }
}
