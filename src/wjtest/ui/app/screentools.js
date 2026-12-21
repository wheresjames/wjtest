// wjtest's web UI: A screen's tools (the VM, container, host screen and install pages). (ui/app.js loads the modules.)
import { link, state } from "./core.js";
import { api, esc, instTabs, taskPage, toast } from "./helpers.js";
import { showTab } from "./activity.js";
import { nodeDot } from "./settings.js";
import { clipMenu } from "./clipboard.js";

// ---- A screen's tools (the VM, container, host screen and install pages): full screen, and its
// own window. Full screen gives the screen the whole display; pop out opens it in a browser window
// of its own (a second monitor), while the page's copy disconnects and shows again when that
// window closes. (Focus, the screen without the page around it, is a layout: layoutCtl.)
export const SCREEN_ICONS = {
  full: '<svg viewBox="0 0 16 16"><rect x="1.5" y="2.5" width="13" height="11" rx="1.5"/><path d="M4.5 7.5v-2h2.5M11.5 8.5v2H9"/></svg>',
  pop: '<svg viewBox="0 0 16 16"><path d="M9.5 1.5h5v5M14.5 1.5 8 8"/><path d="M12.5 9.5v4a1 1 0 0 1-1 1h-9a1 1 0 0 1-1-1v-9a1 1 0 0 1 1-1h4"/></svg>',
};
// The windows of their own say so on this channel while they're open (and answer `ask`), so a
// page drawn again, or reloaded, knows its screen is out.
export const screenChan = typeof BroadcastChannel === "function" ? new BroadcastChannel("wjtest-screens") : null;
const screensOut = new Set();          // keys of the screens in windows of their own
const screenWatch = new Set();         // the pages' syncs, told when that changes
export let popKey = "";                       // this window's screen, when it is one of them
export const screenKey = (path) => `${state.where}|${path}`;
// Chrome and Edge lock the keyboard in full screen: Esc, Alt+Tab, the Windows key go to the screen
// (Esc held leaves). Other browsers keep them.
export const fullTitle = () => (navigator.keyboard?.lock
  ? "Full screen: keys such as Alt+Tab and the Windows key go to the screen; hold Esc to leave it"
  : "Full screen: Esc leaves it (this browser keeps Esc and keys such as Alt+Tab to itself)");
export async function screenFull(el) {
  if (document.fullscreenElement) { await document.exitFullscreen().catch(() => {}); return; }
  try { await el.requestFullscreen({ navigationUI: "hide" }); } catch (e) { toast(`Full screen: ${e.message}`, true); return; }
  try { await navigator.keyboard?.lock?.(); } catch (_) { /* not offered: the browser keeps its keys */ }
  el.querySelector("canvas")?.focus();
}
// o: {path: the pop-out page's (screenpop/…), viewer, bar: where its buttons go, note(text): the
// page's word on its screen, clip: its clipboard menu's (clipMenu)}. Returns {wrap(ctl)}: the screen's start and stop for layoutCtl,
// held while it is out.
export function screenTools(o) {
  const key = screenKey(o.path);
  const t = {};
  let ctl = null, shown = false, out = screensOut.has(key), waitBack = 0;
  const draw = () => {
    if (!o.bar) return;
    o.bar.innerHTML = `<button type="button" data-scr="full" aria-label="full screen" title="${esc(fullTitle())}"${out ? " disabled" : ""}>${SCREEN_ICONS.full}</button>`
      + `<button type="button" data-scr="pop" class="${out ? "on" : ""}" aria-label="its own window" aria-pressed="${out}"
        title="${out ? "In a window of its own: click to bring that window forward" : "In a window of its own (pop out): this page's copy disconnects meanwhile"}">${SCREEN_ICONS.pop}</button>`;
  };
  const away = () => {
    o.viewer.innerHTML = `<div class="sdown"><p><strong>In a window of its own</strong></p>
      <p class="muted">The screen shows in its own browser window; it comes back here when that window closes.</p>${btn("Show it here", { scrback: "1" })}</div>`;
    o.viewer.querySelector("[data-scrback]").addEventListener("click", () => {
      screenChan?.postMessage({ close: key });
      // That window gone without a word (crashed, another browser profile): taken back anyway.
      clearTimeout(waitBack);
      waitBack = setTimeout(() => { screensOut.delete(key); sync(); }, 1500);
    });
    o.note?.("in its own window");
  };
  const sync = async () => {
    const now = screensOut.has(key);
    if (now === out) return;
    out = now;
    draw();
    if (!ctl || !shown) return;
    if (out) { ctl.stop(); away(); }
    else { clearTimeout(waitBack); o.viewer.innerHTML = '<span class="muted">connecting…</span>'; await ctl.start(); }
  };
  screenWatch.add(sync);
  state.cleanup.push(() => { screenWatch.delete(sync); clearTimeout(waitBack); });
  screenChan?.postMessage({ ask: 1 });
  const popOut = () => {
    const w = Math.round(Math.min(screen.availWidth * 0.7, 1600)), h = Math.round(w / 1.6) + 36;
    const win = window.open(`${location.pathname}${location.search}${link(o.path)}`, `wjtest-${key.replace(/\W/g, "_")}`,
      `popup,width=${w},height=${h}`);
    if (!win) { toast("The browser blocked the window: allow pop-ups for this page", true); return; }
    win.focus();
    if (!out) { screensOut.add(key); sync(); }      // at once; the window says so itself too
  };
  o.bar?.addEventListener("click", (ev) => {
    const b = ev.target.closest("[data-scr]");
    if (!b) return;
    if (b.dataset.scr === "full") screenFull(o.viewer);
    else if (b.dataset.scr === "pop") popOut();
  });
  t.wrap = (c) => {
    ctl = c;
    return c && {
      start: async () => {
        shown = true;
        if (out) { away(); return; }
        await c.start();
        // Out while it was connecting (a window of its own answered just now): let go after all.
        if (out && shown) { c.stop(); away(); }
      },
      stop: () => { shown = false; if (!out) c.stop(); },
    };
  };
  draw();
  if (o.clip) clipMenu(o.bar, o.clip);
  return t;
}

// After a page with tabs is drawn (again): the tab it was on, if it still has it.
export function restoreTab(memo) {
  const tab = instTabs.get(memo);
  if (tab && document.querySelector(`#tabbar [data-tab="${tab}"]`)) showTab(tab);
  else instTabs.set(memo, "console");
}
export function taskStep(t, k) {                // step k runs now; the ones before it are done
  t.steps.forEach((x, n) => {
    if (n < k && x.state !== "done") { x.state = "done"; x.t1 ||= Date.now(); x.t0 ||= x.t1; }
    if (n === k && x.state !== "run") { x.state = "run"; x.t0 = Date.now(); }
  });
  drawTask(t);
}
export function taskEnd(t, msg, bad = false) {
  const x = t.steps.find((y) => y.state === "run");
  if (bad && x) { x.state = "fail"; x.t1 = Date.now(); }
  if (!bad) t.steps.forEach((y) => { if (y.state !== "done") { y.state = "done"; y.t1 ||= Date.now(); y.t0 ||= y.t1; } });
  t.end = { msg, bad, at: Date.now() };
  clearInterval(t.timer);
  drawTask(t);
  if (!taskPage(t.ref)) toast(msg, bad);   // left the VM's page meanwhile: said where they are
}
export function drawTask(t) {
  if (!taskPage(t.ref)) return;
  const box = document.getElementById("otask"), pre = document.getElementById("log");
  const secs = (x) => `${Math.round(((x.t1 || Date.now()) - x.t0) / 1000)} s`;
  box.hidden = false;
  box.innerHTML = `<div class="otitle">${t.end ? badge(t.end.bad ? "failed" : "done", t.end.bad ? "bad" : "ok") : '<span class="pspin"></span>'}
      <strong>${esc(t.title)}</strong>${t.end ? `<span class="${t.end.bad ? "obad" : "muted"}">${esc(t.end.msg)}</span>` : ""}</div>
    <ol class="psteps">${t.steps.map((x) => `<li class="${x.state}"><span class="pmark">${{ done: "✓", fail: "✕" }[x.state] || ""}</span>${esc(x.label)}${x.state === "todo" ? "" : ` <span class="muted">${secs(x)}</span>`}</li>`).join("")}</ol>`;
  const atEnd = pre.scrollTop + pre.clientHeight >= pre.scrollHeight - 20;
  pre.textContent = t.log + t.cur;
  if (atEnd) pre.scrollTop = pre.scrollHeight;
  const mark = document.querySelector('#tabbar [data-tab="output"] .tmark');
  if (mark) mark.innerHTML = t.end ? (t.end.bad ? '<span class="obad">✕</span>' : '<span class="ook">✓</span>') : '<span class="pspin"></span>';
}

// Follows a job to its end, telling `tick` its log so far every second.
export async function followJob(id, tick) {
  for (;;) {
    const j = await api(`/jobs/${id}`);
    try {
      tick(String(await api(`/jobs/${id}/log`)).replace(/\x1b\[[0-9;?]*[ -\/]*[@-~]/g, "").replace(/\r\n/g, "\n"));
    } catch (_) { /* the next second */ }
    if (!["queued", "running"].includes(j.state)) return j;
    await new Promise((ok) => setTimeout(ok, 1000));
  }
}

// Sizes in binary units (GiB = 1024³ bytes), as df -h and du -h count; a file manager shows
// decimal GB, about 7% more for the same bytes.
export const gb = (b) => (b / 1024 ** 3).toFixed(b >= 10 * 1024 ** 3 ? 0 : 1) + " GiB";
export const dur = (s) => { if (s == null) return ""; const m = Math.floor(s / 60), h = Math.floor(m / 60); return h ? `${h}h${String(m % 60).padStart(2, "0")}` : `${m}m`; };
export const left = (lease) => {
  if (!lease) return "";
  if (lease.kept) return "kept";
  const l = lease.left_s || {};
  const ks = Object.keys(l);
  if (!ks.length) return "";
  const k = ks.reduce((a, b) => (l[a] <= l[b] ? a : b));
  return `${k} ${dur(l[k])}`;
};
// wjtest's memory on a computer (GET /info, /targets, /status): a bar of the computer's whole
// memory, in segments (other programs; wjtest's VMs, Android devices and containers as they
// are; what it has reserved and they haven't taken yet; free) and a tick at wjtest's limit. Its
// key is a popover. text: "6 / 23 GiB · 17 free" (reserved of the limit; the computer's free
// memory); short: without the free memory, for narrow rows.
const gibOf = (mb) => { const g = (mb || 0) / 1024; return g >= 10 || g === 0 ? String(Math.round(g)) : g.toFixed(1); };
export function memInfo(m) {
  const cap = m?.capacity_mb || 0, used = m?.used_mb || 0;
  const conts = m?.containers_mb || 0, vmsRes = Math.max(0, (m?.leases_mb ?? used) - conts), devRes = m?.devices_mb || 0;
  const rss = m?.rss_mb;
  const vms = rss ? rss.vms : vmsRes, devs = rss ? rss.devices : devRes;
  const pending = Math.max(0, vmsRes - vms) + Math.max(0, devRes - devs);
  const total = m?.total_mb || cap, free = m?.free_mb;
  const other = m?.total_mb && free != null ? Math.max(0, total - free - vms - devs - conts) : 0;
  const rest = free != null ? Math.max(0, free - pending) : 0;
  const segs = [["other", other, "Other programs"], ["vm", vms, "VMs"], ["dev", devs, "Android devices"],
    ["cont", conts, "Containers (reserved)"], ["res", pending, "Reserved, not yet taken"], ["free", rest, "Free"]];
  const pct = (mb) => (total ? (100 * Math.max(0, mb)) / total : 0);
  return { cap, used, total, free, segs, pct, limitPct: m?.total_mb ? pct(cap) : 100,
    text: cap ? `${gibOf(used)} / ${gibOf(cap)} GiB${free != null ? ` · ${gibOf(free)} GiB free` : ""}` : "–",
    short: cap ? `${gibOf(used)} / ${gibOf(cap)} GiB` : "–" };
}
export function memBar(m, cls = "") {
  const x = memInfo(m);
  const bar = x.segs.filter(([k]) => k !== "free").map(([k, mb]) => `<i class="ms-${k}" style="width:${x.pct(mb)}%"></i>`).join("");
  const key = x.segs.filter(([k, mb]) => mb > 0 || k === "free" || k === "other").map(([k, mb, l]) =>
    `<span class="mk"><i class="ms-${k}"></i>${l}</span><span>${gibOf(mb)} GiB</span>`).join("");
  return `<span class="help memhelp"><span class="helpanchor membar ${cls}" tabindex="0" aria-label="memory: ${esc(x.text)}">${bar}<b class="ms-limit" style="left:${x.limitPct}%"></b></span>
    <span class="helptip memkey" role="tooltip">${key}<span class="mk"><b class="ms-limit"></b>wjtest's limit</span><span>${gibOf(x.cap)} GiB</span>
    <span class="mk muted">The computer</span><span class="muted">${gibOf(x.total)} GiB</span></span></span>`;
}
// A machines page's head (QEMU, Apple Virt, Docker, Physical): "Memory 6 / 23 GiB · 17 free" and its bar.
export function memMeter(m) {
  if (!m?.capacity_mb) return "";
  return `<span class="memhead"><span class="muted">Memory ${esc(memInfo(m).text)}</span>${memBar(m)}</span>`;
}

export const badge = (s, cls) => {
  cls ??= { active: "ok", done: "ok", running: "run", queued: "warn", failed: "bad", cancelled: "warn", held: "run" }[s] ?? "";
  return `<span class="badge ${cls}">${esc(s)}</span>`;
};
// Explanations that matter once (what a page is, how something works): behind a "?" beside its
// heading, shown on hover, focus or a click (a tap on a phone), so they don't fill every page.
// What's true right now (off, read-only, nothing answers) stays visible instead.
export const help = (html) => `<span class="help"><button type="button" class="helpbtn" data-help="1" aria-label="what's this?">?</button><span class="helptip" role="tooltip">${html}</span></span>`;
// The same, for what something is (a description) rather than how it works: an "i".
// A menu item copying a command for a terminal (the UI shows no command lines; see AGENTS.md).
export const copyCmd = (label, cmd) => `<button type="button" data-copy="${esc(cmd)}" title="${esc(cmd)}">${esc(label)}</button>`;
export const infoTip = (html) => `<span class="help info"><button type="button" class="helpbtn" data-help="1" aria-label="about it">i</button><span class="helptip" role="tooltip">${html}</span></span>`;
// Why something can't be (a pick that can't go on its machine): a red "!", the reason in its popover.
export const problemTip = (text) => `<span class="help problem"><button type="button" class="helpbtn" data-help="1" aria-label="why not">!</button><span class="helptip" role="tooltip">${esc(text)}</span></span>`;
// Shown against the window (fixed), so no panel clips it: under the "?", or above when there's no room.
function placeHelp(h) {
  const tip = h.querySelector(".helptip"), r = h.querySelector(".helpbtn, .helpanchor").getBoundingClientRect();
  Object.assign(tip.style, { top: "0px", left: "0px" });
  const w = tip.offsetWidth, ht = tip.offsetHeight;
  const left = Math.max(8, Math.min(r.left - 12, window.innerWidth - w - 8));
  const top = r.bottom + 6 + ht > window.innerHeight - 8 && r.top - 6 - ht > 8 ? r.top - 6 - ht : r.bottom + 6;
  Object.assign(tip.style, { top: `${top}px`, left: `${left}px` });
}

// A page's heading: the title (small: what follows it), a line under it, actions on the right.
export const pageHead = (title, { small = "", sub = "", acts = "", info = "", side = "" } = {}) => `<div class="phead"><h1>${title}${small ? ` <small>${small}</small>` : ""}${info ? help(info) : ""}</h1>${side}
  ${acts ? `<div class="acts">${acts}</div>` : ""}${sub ? `<div class="sub">${sub}</div>` : ""}</div>`;
export const onNode = () => (state.where ? `on ${esc(state.where)}` : "");
// A page on a computer of the lab (no header picker: a page says which computer it's about).
export const whereLink = (w, p = "") => `#/${w ? `@${encodeURIComponent(w)}/` : ""}${p}`;
// A setup page's computer (Blueprints): a menu of the computers, each with its color's dot
// (a select's options can't show one); picking one opens the page on it (data-wherego).
export const whereName = (w) => (w ? esc(w) : `${esc(state.info?.name || "this computer")} <span class="muted">(this computer)</span>`);
export const whereSel = (page) => ((state.nodes || []).length
  ? `<div class="menu left wheresel"><button type="button" class="wherebtn" data-menu="1" aria-haspopup="menu" title="The computer this page is about">
      ${nodeDot(state.where)}<span class="wname">${whereName(state.where)}</span><span class="caret">▾</span></button>
    <div class="menuitems" role="menu">${["", ...state.nodes.map((n) => n.name)].map((w) =>
      `<button type="button" role="menuitem" data-wherego="${esc(w)}" data-wherepage="${esc(page)}"${w === state.where ? ' class="on"' : ""}>${nodeDot(w)}<span class="wname">${whereName(w)}</span></button>`).join("")}</div></div>`
  : onNode());
// The header's sections, each on the computer it was last on (Machines, Activity, the setup
// pages); Running, Start and Errors are the lab's.
export const NAV_KEEPS = ["", "jobs", "blueprints"];
export const navWhere = {};
export const btn = (label, { title, ...data }, cls = "") => `<button class="${cls}"${title ? ` title="${esc(title)}"` : ""} ${Object.entries(data).map(([k, v]) => `data-${k}="${esc(v)}"`).join(" ")}>${esc(label)}</button>`;

// No action asks for confirmation in a popup. One that should give pause is held down instead, for
// as long as it matters (a bar fills the button meanwhile):
//   longBtn   half a second  takes a while, or much disk or network
//   guardBtn  a second       interrupts work, or removes what wjtest can make again
//   holdBtn   2 seconds, red loses something for good
// What it does (title, or confirm as the older ones say it) is its tooltip, and is said when it's
// only clicked (a phone has no tooltips). tip: a surprising effect, behind a caution sign beside it.
const HOLD_MS = 2000;
const GUARD_MS = 1000;
const LONG_MS = 500;
const msTxt = (ms) => (ms === 500 ? "half a second" : `${ms / 1000} second${ms === 1000 ? "" : "s"}`);
export const warnTip = (html, label = "before proceeding") => `<span class="help caution"><button type="button" class="helpbtn" data-help="1" aria-label="${label}">!</button><span class="helptip" role="tooltip">${html}</span></span>`;
const heldBtn = (label, { title, confirm: why, tip, ...data }, ms, cls) => {
  const say = [title, why].filter(Boolean).join(" ");
  const b = `<button type="button" class="${cls ? `${cls} ` : ""}hold" data-hold="1" data-holdms="${ms}" data-why="${esc(say || tip || "")}" style="--hold-ms:${ms}ms"
    title="${esc(`${say ? `${say} ` : ""}Hold for ${msTxt(ms)}.`)}" ${Object.entries(data).map(([k, v]) => `data-${k}="${esc(v)}"`).join(" ")}><span>${esc(label)}</span></button>`;
  return tip ? `<span class="btntip">${b}${warnTip(esc(tip))}</span>` : b;
};
export const holdBtn = (label, data) => heldBtn(label, data, HOLD_MS, "danger");
export const guardBtn = (label, data, cls = "") => heldBtn(label, data, GUARD_MS, cls);
export const longBtn = (label, data, cls = "") => heldBtn(label, data, LONG_MS, cls);
// Stopping a run or a job: held, as it loses what it did so far; one still waiting has done nothing.
export const stopBtn = (j, data) => (j.state === "queued" ? btn("Stop", data)
  : j.state === "running" ? guardBtn("Stop", { ...data, title: "Stops it: what it has done so far is lost." }) : "");
// Update (an outdated base or setup): in the outdated badges' yellow.
export const updateHoldBtn = (label, data) => longBtn(label, data, "warn");
const holdTxt = (b) => msTxt(Number(b.dataset.holdms) || HOLD_MS);

export function clearView() {
  state.refresh = null;
  state.addTerm = null;
  state.show = [];
  state.hide = [];
  document.body.classList.remove("fill", "lay-tabs", "lay-screen", "lay-focus");
  state.timers.forEach(clearInterval);
  state.timers = [];
  state.cleanup.forEach((f) => { try { f(); } catch (_) { /* gone */ } });
  state.cleanup = [];
}

// What runs once every module is loaded (ui/app.js calls it, in the modules' order).
export function start() {
  screenChan?.addEventListener("message", (ev) => {
    const m = ev.data || {};
    if (m.out) screensOut.add(m.out);
    if (m.back) screensOut.delete(m.back);
    if (popKey && m.ask) screenChan.postMessage({ out: popKey });
    if (popKey && m.close === popKey) window.close();
    screenWatch.forEach((f) => f());
  });
  addEventListener("pagehide", () => { if (popKey) screenChan?.postMessage({ back: popKey }); });
  document.addEventListener("fullscreenchange", () => { if (!document.fullscreenElement) navigator.keyboard?.unlock?.(); });
  document.addEventListener("mouseover", (ev) => { const h = ev.target.closest?.(".help"); if (h && !h.contains(ev.relatedTarget)) placeHelp(h); });
  document.addEventListener("focusin", (ev) => { const h = ev.target.closest?.(".help"); if (h) placeHelp(h); });
  document.addEventListener("click", (ev) => {
    const b = ev.target.closest?.(".helpbtn");
    if (ev.target.closest?.("label .helptip")) ev.preventDefault();   // a tip's text in a checkbox's label: not a click on it
    document.querySelectorAll(".help.open").forEach((h) => { if (!b || !h.contains(b)) h.classList.remove("open"); });
    if (b) { ev.preventDefault(); const h = b.parentElement; if (h.classList.toggle("open")) placeHelp(h); }
  }, true);
  document.addEventListener("scroll", () => document.querySelectorAll(".help.open").forEach((h) => h.classList.remove("open")), true);
  (() => {
    let cur = null;   // {b, timer}
    let fired = null; // activated, its key or pointer still down: that release's own click is no click
    const flash = (b) => {
      const r = b.getBoundingClientRect(), f = document.createElement("div");
      f.className = `holdflash${b.classList.contains("warn") ? " warn" : b.classList.contains("danger") ? "" : " plain"}`;
      Object.assign(f.style, { left: `${r.left}px`, top: `${r.top}px`, width: `${r.width}px`, height: `${r.height}px` });
      (b.closest("dialog") || document.body).appendChild(f);       // a dialog is above the body
      setTimeout(() => f.remove(), 500);
    };
    // A page redrawn while a button is held: the same button, as it is now, goes on.
    const same = (b) => [...document.querySelectorAll("button.hold")].find((x) => x.textContent === b.textContent
      && JSON.stringify({ ...x.dataset }) === JSON.stringify({ ...b.dataset }));
    const follow = () => {
      if (!cur || cur.b.isConnected) return;
      const b = same(cur.b);
      if (!b || b.disabled) { stop(); return; }
      cur.b = b;
      b.classList.add("holding");
    };
    const stop = () => {
      if (!cur) return;
      clearTimeout(cur.timer);
      clearInterval(cur.watch);
      cur.b.classList.remove("holding");
      cur = null;
    };
    const start = (b) => {
      stop();
      fired = null;
      b.classList.remove("held");
      b.classList.add("holding");
      cur = { b, watch: setInterval(follow, 60), timer: setTimeout(() => {
        follow();
        if (!cur) return;
        clearInterval(cur.watch);
        b = cur.b;
        cur = null;
        b.classList.remove("holding");
        b.classList.add("held");
        flash(b);
        fired = b;
        setTimeout(() => b.classList.remove("held"), 400);
        b.dataset.held = "1";
        b.click();
        delete b.dataset.held;
      }, Number(b.dataset.holdms) || HOLD_MS) };
    };
    document.addEventListener("pointerdown", (ev) => {
      const b = ev.target.closest("button.hold");
      if (b && ev.button === 0 && !b.disabled) start(b);
    });
    ["pointerup", "pointercancel"].forEach((t) => document.addEventListener(t, stop));
    document.addEventListener("pointerout", (ev) => { if (cur && ev.target.closest("button.hold") === cur.b && !cur.b.contains(ev.relatedTarget)) stop(); });
    document.addEventListener("contextmenu", (ev) => { if (ev.target.closest("button.hold")) ev.preventDefault(); });   // a long touch
    // The keyboard: Space or Enter held down.
    document.addEventListener("keydown", (ev) => {
      const b = ev.target.closest?.("button.hold");
      if (!b || (ev.key !== " " && ev.key !== "Enter")) return;
      ev.preventDefault();
      if (!ev.repeat) start(b);
    });
    document.addEventListener("keyup", (ev) => {
      if (ev.key !== " " && ev.key !== "Enter") return;
      if (ev.target.closest?.("button.hold")) ev.preventDefault();   // Space's own click comes on keyup
      stop();
    });
    // A plain click does nothing but say how.
    document.addEventListener("click", (ev) => {
      const b = ev.target.closest("button.hold");
      if (b && !b.dataset.held) {
        ev.stopImmediatePropagation();
        ev.preventDefault();
        if (b === fired) { fired = null; return; }      // letting go after it activated
        toast(`Hold “${b.textContent.trim()}” for ${holdTxt(b)}.${b.dataset.why ? ` ${b.dataset.why}` : ""}`);
      }
    }, true);
  })();
}

// popKey as other modules set it (an import can't be assigned to).
export function setPopKey(value) { popKey = value; }
