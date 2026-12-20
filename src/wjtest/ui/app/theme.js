// wjtest's web UI: The theme, and the page's start (init). (ui/app.js loads the modules.)
import { $main, API, authHeaders, session, ticketed, wsUrl, link, state } from "./core.js";
import { api, esc, menuOpen, ORIGIN, toast } from "./helpers.js";
import { badge, whereLink, whereName } from "./screentools.js";
import { act, askAnyway, atBtn, streamLog } from "./runningtabs.js";
import { ago, markStopping, progHtml, rebuildChoice } from "./views.js";
import { addHostEnv, hwCheck } from "./hardware.js";
import { startDevice, startDeviceDialog } from "./addenv.js";
import { hostEnvDetails, keptDeviceDetails, phoneDetails } from "./hostenvdetail.js";
import { compSys, hubEngs } from "./machines.js";
import { updateAll } from "./dashboard.js";
import { addMachine, arow } from "./addmachine.js";
import { startSel, startSide, startState } from "./startinput.js";
import { containerAction, imageDetails, startContainer } from "./containers.js";
import { copiesPoll, downloadInfo, errorsPoll } from "./errors.js";
import { agentsPoll, allowanceNotice } from "./agents.js";
import { loadNodes } from "./settings.js";
import { addNodeDialog, nodeAction, pairNote, pairPrompt } from "./lab.js";
import { acceptLicence, withdrawLicence } from "./licences.js";
import { runBarRefresh } from "./running.js";
import { labPoll } from "./labactivity.js";
import { route, setHashNav } from "./routing.js";
import { dialog, diskDetail, field, machineAliases, machineAppearance, machineHardware, saveLayer, startVm } from "./workbench.js";
import { browseDisk, refreshCounts } from "./disks.js";

// ---- the theme: this browser's own (the gear menu); auto follows the system's -------------
const THEME_KEY = "wjtest.theme";
// Auto, light, dark: Settings › Appearance's (with labels) and the header's (icons only).
const THEME_OPTS = [
  ["auto", "Auto", '<rect x="2" y="3" width="12" height="8.5" rx="1.5"/><path d="M5.5 14h5M8 11.5V14"/>', "As the system is (it changes with it)"],
  ["light", "Light", '<circle cx="8" cy="8" r="3"/><path d="M8 1.5v1.5M8 13v1.5M1.5 8H3M13 8h1.5M3.4 3.4l1.06 1.06M11.54 11.54l1.06 1.06M3.4 12.6l1.06-1.06M11.54 4.46l1.06-1.06"/>', "Light"],
  ["dark", "Dark", '<path d="M13.5 9.6A5.5 5.5 0 0 1 6.4 2.5a5.5 5.5 0 1 0 7.1 7.1z"/>', "Dark"],
];
export const themeButtons = (labels) => THEME_OPTS.map(([k, l, d, tip]) => `<button type="button" data-uitheme="${k}" title="Theme: ${esc(tip)}"${labels ? "" : ` aria-label="${l} theme"`}><svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${d}</svg>${labels ? l : ""}</button>`).join("");
export function markTheme() {
  const t = document.documentElement.dataset.theme || "auto";
  document.querySelectorAll("[data-uitheme]").forEach((b) => { b.classList.toggle("on", b.dataset.uitheme === t); b.setAttribute("aria-pressed", b.dataset.uitheme === t); });
}
function setTheme(t) {
  const root = document.documentElement;
  if (t === "light" || t === "dark") root.dataset.theme = t;
  else delete root.dataset.theme;
  try {
    if (t === "light" || t === "dark") localStorage.setItem(THEME_KEY, t);
    else localStorage.removeItem(THEME_KEY);
  } catch (_) { /* no storage: for this page only */ }
  markTheme();
}


// A menu opens against the window (fixed), so no scrolling panel or card clips it: under its
// button, or above it when there's no room below; right-aligned with it when it fits.
function toggleMenu(b) {
  const m = b.parentElement;
  document.querySelectorAll(".menu.open").forEach((x) => { if (x !== m) x.classList.remove("open"); });
  if (!m.classList.toggle("open")) return;
  const items = m.querySelector(".menuitems");
  const r = b.getBoundingClientRect();
  Object.assign(items.style, { position: "fixed", top: "0", left: "0", right: "auto" });
  if (m.classList.contains("wheresel")) items.style.minWidth = `${r.width}px`;     // as wide as its button
  const w = items.offsetWidth, h = items.offsetHeight;
  const left = Math.max(8, Math.min(m.classList.contains("wherepick") || m.classList.contains("left") ? r.left : r.right - w,
    window.innerWidth - w - 8));
  const top = r.bottom + 4 + h > window.innerHeight - 8 && r.top - 4 - h > 8 ? r.top - 4 - h : r.bottom + 4;
  Object.assign(items.style, { top: `${top}px`, left: `${left}px` });
}



let refreshTimer = null;
// Pages that show the node's state are redrawn when it changes; a page whose view keeps live
// connections (a VM's) redraws only its parts (state.refresh). Not while someone types in a
// field of the page: then a little later.
const LIVE_VIEWS = ["environments", "", "machines", "jobs", "downloads", "node", "nodes", "errors", "blueprints", "agents"];
// Waits for a burst of events to settle (400 ms), but no longer than a second after the
// first: a steady stream (a test run's containers, jobs) would otherwise put it off for good.
let refreshFirst = 0;
let nodesChanged = false;              // a node went down or came back: the Lab too
export function refreshSoon(delay = 400) {
  const now = Date.now();
  if (refreshTimer && refreshFirst && now - refreshFirst > 1000 && delay > 0) return;   // due any moment
  if (!refreshTimer) refreshFirst = now;
  clearTimeout(refreshTimer);
  refreshTimer = setTimeout(() => {
    refreshTimer = null;
    refreshFirst = 0;
    const typing = document.activeElement && $main.contains(document.activeElement) &&
      ["INPUT", "TEXTAREA", "SELECT"].includes(document.activeElement.tagName);
    if (typing) { refreshSoon(2000); return; }
    if (menuOpen()) { refreshSoon(1000); return; }          // after it's closed
    if (state.refresh) state.refresh();
    else if (LIVE_VIEWS.includes(state.view) || (nodesChanged && ["settings", "lab"].includes(state.view))) route();
    nodesChanged = false;
    if (document.body.classList.contains("running") && state.ctx) runBarRefresh();   // its tabs' states
  }, delay);
}

function setConn(text) {
  const el = document.getElementById("conn");
  if (!el) return;
  el.textContent = text;
  el.style.display = text ? "" : "none";
}

// The events of the node being shown (forwarded for a remote one).
let eventsWant = null;                // the base a connection is being made for (its ticket first)
export async function connectEvents() {
  if (state.events && state.eventsBase === state.base) return;
  if (eventsWant === state.base) return;
  if (state.events) { state.events.onclose = null; state.events.close(); state.events = null; }
  const base = eventsWant = state.base;
  let url;
  try { url = await wsUrl(`${base}/events`); } catch (_) { url = null; } finally { eventsWant = null; }
  if (!url) { setConn("reconnecting…"); setTimeout(connectEvents, 2000); return; }   // the daemon is away
  if (base !== state.base || state.events) return;          // moved on meanwhile: that call connects
  const ws = new WebSocket(url);
  state.events = ws;
  state.eventsBase = base;
  ws.onopen = () => {
    // Back after a gap (the daemon restarted): what changed meanwhile sent no events here.
    if (state.eventsLost) { state.eventsLost = false; setConn(""); refreshSoon(0); }
  };
  ws.onmessage = (m) => {
    const e = JSON.parse(m.data);
    if (e.kind === "agent") {
      agentsPoll();
      if (String(e.event).startsWith("allowance-")) allowanceNotice(e);
      if (state.view === "agents" && e.event !== "shot" && e.event !== "input") refreshSoon(500);
      return;
    }
    if (e.kind === "error") {
      errorsPoll();                                    // the lab's count, this one's changed
      // Only the Errors page shows them: another page drawn again would close its open menu
      // (and a refused request it makes would come round again).
      if (state.view !== "errors") return;
    }
    if (e.kind !== "error" && e.kind !== "progress") refreshCounts();
    if (e.kind === "job" && e.state === "failed") labPoll();       // Activity's red count
    if (e.kind === "node" && (e.event === "up" || e.event === "down")) { labPoll(); nodesChanged = true; }
    if (e.kind === "paired") pairNote();                           // the Lab link's count of requests to pair
    if (e.kind === "paired" && e.event === "requested") pairPrompt(e);
    if (e.kind === "progress") {
      document.querySelectorAll(`[data-prog="${CSS.escape(e.ref)}"]`).forEach((el) => { el.innerHTML = progHtml(e.progress); });
      return;
    }
    if (e.kind === "lease" && e.event === "granted" && e.lease.target.startsWith("qemu:")) toast(`${e.lease.ref} is ready`);
    // A staged start (Start, made ready first), when its page isn't the one showing it.
    // Start's Recent, when it shows: a staged start that ended (failed: it's listed; started: by what it started).
    if (e.kind === "start" && (e.event === "started" || e.event === "failed")
      && document.querySelector("#hubside:not([hidden]) > .actside[data-side=start]")) startSide(startSel);
    if (e.kind === "start" && startState.busy !== e.id && (e.event === "started" || e.event === "failed")) {
      toast(e.event === "started" ? "Start: what was made ready has started (Running)" : `Start didn't: ${e.error || "see Activity"}`, e.event === "failed");
    }
    if (e.kind === "lease" && e.event === "warning") toast(`${e.lease.ref}: lease ends soon (${e.detail})`, true);
    if (e.kind === "lease" && e.event === "released" && e.detail === "the VM stopped by itself") toast(`${e.lease.ref} stopped by itself`);
    refreshSoon();
  };
  ws.onclose = async () => {
    state.events = null;
    state.eventsLost = true;
    setConn("reconnecting…");
    // A session the daemon no longer knows (the UI opened before its token was kept): say so.
    try {
      const r = await fetch(`${API}/info`, { credentials: "same-origin", headers: authHeaders() });
      if (r.status === 401) { setConn("not signed in: open the UI from the tray or wjtest ui"); return; }
    } catch (_) { /* the daemon is away: keep trying */ }
    setTimeout(connectEvents, 2000);
  };
}

// The UI opened from another device on the local network (lan.py): over HTTPS, by an address of
// the machine's. A pairing link (#pair=<code>, from its QR code) pairs this device first.
export const onLan = () => location.protocol === "https:";
export const notPairedHtml = () => `<div class="panel pairnote"><h2 style="margin-top:0">This device isn't paired</h2>
  <p>To use wjtest from here, pair this device with the computer it runs on (${esc(location.hostname)}):</p>
  <ol><li>On that computer, open wjtest's <strong>Lab › Browsers</strong> and choose <strong>Pair a browser…</strong>
    (or run <code>wjtest pair</code>).</li><li>Scan the code it shows with this device's camera, or type the address under it.</li></ol>
  <p class="muted">A code works once, for 10 minutes.</p></div>`;
function deviceName() {
  const ua = navigator.userAgent;
  const what = /iPhone/.test(ua) ? "iPhone" : /iPad/.test(ua) ? "iPad" : /Android/.test(ua) ? (/Mobile/.test(ua) ? "Android phone" : "Android tablet")
    : /Windows/.test(ua) ? "Windows computer" : /Mac OS X/.test(ua) ? "Mac" : /Linux/.test(ua) ? "Linux computer" : "a device";
  const browser = /Edg\//.test(ua) ? "Edge" : /Firefox\//.test(ua) ? "Firefox" : /CriOS|Chrome\//.test(ua) ? "Chrome" : /Safari\//.test(ua) ? "Safari" : "";
  return browser ? `${what} (${browser})` : what;
}
async function pairFromLink() {
  const code = new URLSearchParams(location.hash.slice(1)).get("pair");
  history.replaceState(null, "", location.pathname);        // the code out of the address bar and history
  const r = await fetch(`${API}/devices/claim`, { method: "POST", credentials: "same-origin",
    headers: { "Content-Type": "application/json", "X-Wjtest-Origin": ORIGIN }, body: JSON.stringify({ code, name: deviceName() }) });
  if (!r.ok) {
    $main.innerHTML = `<div class="panel pairnote"><h2 style="margin-top:0">Pairing didn't work</h2><p>${esc(await r.text())}</p>
      <p class="muted">Create a new code on the computer running wjtest (Lab › Browsers › Pair a browser…) and scan it again.</p></div>`;
    return false;
  }
  const x = await r.json();
  toast(`paired: ${x.name}`);
  return true;
}

// Opened by `wjtest ui` or the tray: /?code=<one-time code>. Traded for this browser's session
// (kept in its storage), and the code taken out of the address bar and the history.
async function sessionFromLink() {
  const q = new URLSearchParams(location.search);
  const code = q.get("code");
  if (!code) return;
  history.replaceState(null, "", location.pathname + location.hash);
  const r = await fetch(`${API}/ui/session`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ code }) });
  if (r.ok) session.set((await r.json()).session);
  else toast(`couldn't start a session: ${await r.text()}`, true);
}

// A link to the daemon's files (a download, an export, a recording) carries no header: it's
// followed with a ticket instead (a middle click or Ctrl+click too, into a new tab).
function ticketLinks() {
  const follow = async (ev, newTab) => {
    const a = ev.target.closest?.("a[href]");
    if (!a || !a.getAttribute("href").startsWith(API)) return;
    ev.preventDefault();
    const url = await ticketed(a.href);
    if (newTab || a.target === "_blank") { window.open(url, "_blank", "noopener"); return; }
    const t = document.createElement("a");
    t.href = url;
    if (a.hasAttribute("download")) t.download = a.getAttribute("download");
    document.body.appendChild(t);
    t.click();
    t.remove();
  };
  document.addEventListener("click", (ev) => { if (ev.button === 0) follow(ev, ev.ctrlKey || ev.metaKey); }, true);
  document.addEventListener("auxclick", (ev) => { if (ev.button === 1) follow(ev, true); }, true);
}

export async function init() {
  if (onLan() && location.hash.startsWith("#pair=") && !(await pairFromLink())) return;
  if (!onLan()) {
    await sessionFromLink();
    ticketLinks();
  }
  state.info = await api("/info", { local: true });
  // An AI agent's own session (its link from `wjtest ui --print`): said, so nobody takes it for theirs.
  if (state.info?.agent) {
    document.querySelector(".brand")?.insertAdjacentHTML("afterend", `<span class="agentmark" title="This page is an AI agent's session: it is limited to what agents are allowed (wjtest agent status)">AI agent: ${esc(state.info.agent.split(":")[0])}</span>`);
  }
  compSys[""] = state.info?.system || null;          // this computer's (state.info may be another's later)
  // (the lab's errors: counted once the nodes are known, below)
  await loadNodes();
  window.addEventListener("hashchange", () => { setHashNav(true); route(); });
  connectEvents();
  route();
  refreshCounts();
  // What starts and stops without an event here (a container a CLI run started): checked now and then.
  setInterval(() => { if (!document.hidden) refreshCounts(); }, 30000);
  // The lab's activity (Running's count, the picker's): now and every 15 s.
  labPoll();
  setInterval(labPoll, 15000);
  errorsPoll();
  setInterval(errorsPoll, 60000);
  pairNote();
  setInterval(pairNote, 60000);
  agentsPoll();
  setInterval(agentsPoll, 5000);
  copiesPoll();
}

// What runs once every module is loaded (ui/app.js calls it, in the modules' order).
export function start() {
  document.getElementById("toptheme").innerHTML = themeButtons(false);
  markTheme();
  markTheme();
  // Another tab of this browser changed it: this one follows.
  window.addEventListener("storage", (ev) => {
    if (ev.key !== THEME_KEY) return;
    const t = ev.newValue;
    if (t === "light" || t === "dark") document.documentElement.dataset.theme = t;
    else delete document.documentElement.dataset.theme;
    markTheme();
  });
  // A page picked in a header menu closes it (the same page again changes no hash).
  document.addEventListener("click", (ev) => {
    const a = ev.target.closest(".top .menuitems a");
    if (a) a.closest(".menu")?.classList.remove("open");
  });
  // A fixed menu would float away from its button: scrolling closes it.
  document.addEventListener("scroll", (ev) => document.querySelectorAll(".menu.open").forEach((m) => {
    if (ev.target === document || ev.target.contains?.(m)) m.classList.remove("open");
  }), true);
  document.addEventListener("click", (ev) => {
    // Clicks outside an open menu close it.
    document.querySelectorAll(".menu.open").forEach((m) => { if (!m.contains(ev.target)) m.classList.remove("open"); });
  });
  document.addEventListener("click", async (ev) => {
    const b = ev.target.closest("button");
    if (!b || b.closest("dialog")) return;
    const d = b.dataset;
    if (d.menu) { toggleMenu(b); return; }
    if (d.help) return;                    // a caution sign in a menu leaves it open
    b.closest(".menu")?.classList.remove("open");
    if (d.uitheme !== undefined) { setTheme(d.uitheme); return; }
    if (d.wherego !== undefined) { location.hash = whereLink(d.wherego, d.wherepage); return; }
    if (d.setncolor) {
      try {
        await api(`/nodes/${encodeURIComponent(d.node)}`, { method: "PATCH", local: true, body: { color: d.setncolor } });
        await loadNodes();
        route();
      } catch (e) { toast(e.message, true); }
      return;
    }
    if (d.startvm) { await startVm(d.guest, d.startvm, d.iso); return; }
    if (d.machinehw) { await machineHardware(d.machinehw); return; }
    if (d.machinesignin) { const { signinDialog } = await import("./password.js"); await signinDialog(d.machinesignin); return; }
    if (d.machinelook) { await machineAppearance(d.machinelook); return; }
    if (d.vmlayername) {
      const f = await dialog(`Names of ${d.vmlayername}`, field("Names", `<input name="n" class="text" value="${esc(d.names || "")}" autocomplete="off" placeholder="e.g. mybuild">`,
        "custom short names, spaces between them: wjtest run, lease and vm up take them"), { submit: "Save" });
      if (!f) return;
      try {
        const want = f.n.split(/[\s,]+/).filter(Boolean), had = (d.names || "").split(" ");
        const al = await api("/aliases").catch(() => ({}));
        const used = want.find((a) => !had.includes(a) && (al.aliases?.[a] || al.layers?.[a]));
        if (used) throw new Error(`The name ${used} is already taken. Choose another name.`);
        await api("/layer-aliases", { method: "PUT", body: { value: `layer:${d.machine}/${d.vmlayername}`, names: want } });
        toast("Names saved");
        refreshSoon(0);
      } catch (e) { toast(e.message, true); }
      return;
    }
    if (d.machinealias) { await machineAliases(d.machinealias); return; }
    if (d.savelayer || d.checkpoint) { await saveLayer(d, !!d.checkpoint); return; }
    if (d.detail) { await diskDetail(d.guest, d.detail, d.dtab || ""); return; }
    if (d.dlinfo) { await downloadInfo(d.dlinfo); return; }
    if (d.letin) {
      try {
        await api(`/images/${encodeURIComponent(d.letin)}/bootstrap`, { method: "POST" });
        location.hash = link(`install/${encodeURIComponent(d.letin)}`);
      } catch (e) { toast(e.message, true); }
      return;
    }
    if (d.cleftvms) {
      const bad = [];
      for (const n of d.cleftvms.split(" ")) {
        try { await api(`/machines/leftover/${encodeURIComponent(n)}`, { method: "DELETE" }); } catch (e) { bad.push(`${n}: ${e.message}`); }
      }
      if (bad.length) toast(bad.join("; "), true); else toast("Left-over disks removed");
      refreshSoon(0);
      return;
    }
    if (d.cleftall) {
      // Each leftover target in turn: one failing (a container Docker won't let go) leaves the rest done.
      const bad = [];
      for (const t of d.cleftall.split(" ")) {
        try { await api(`/containers/leftover/${encodeURIComponent(t)}`, { method: "DELETE" }); } catch (e) { bad.push(`${t}: ${e.message}`); }
      }
      if (bad.length) toast(bad.join("; "), true); else toast("Leftover images removed");
      refreshSoon(0);
      return;
    }
    // Container layers: naming one, rebuilding one on the current setup, what one
    // has, saving a container as one.
    if (d.cnameit !== undefined && d.full) {
      const f = await dialog("Name this saved layer", field("Name", '<input name="n" class="text" required pattern="[a-z0-9][a-z0-9_\\-]{0,47}" autocomplete="off" placeholder="e.g. mybuild">',
        "a custom name: wjtest test, run and term take it"), { submit: "Name it" });
      if (!f) return;
      try {
        const al = await api("/aliases").catch(() => ({}));
        if (al.aliases?.[f.n.trim()] || al.layers?.[f.n.trim()]) throw new Error(`The name ${f.n.trim()} is already taken. Choose another name.`);
        await api(`/aliases/${encodeURIComponent(f.n.trim())}`, { method: "PUT", body: { value: `image:${d.full}` } });
        toast(`${f.n.trim()} names it`);
        refreshSoon(0);
      } catch (e) { toast(e.message, true); }
      return;
    }
    if (d.crebuild) {
      try {
        const job = await api(`/containers/tools/${encodeURIComponent(d.crebuild)}/rebuild`, { method: "POST" });
        toast(`${job.id || ""} rebuilding it`);
      } catch (e) { toast(e.message, true); }
      return;
    }
    if (d.ctoolinfo) {
      let r;
      try { r = await api(`/containers/tools/${encodeURIComponent(d.ctoolinfo)}`); } catch (e) { toast(e.message, true); return; }
      const sp = r.spec || {};
      await dialog(`Tools layer ${r.key}`, `<div class="arows">
      ${arow("Target", `${esc(r.target)} <span class="muted">· on ${esc(String(r.parent || "").slice(7, 19))}</span>`)}
      ${arow("Asked for", `${esc((r.request?.toolsets || []).join(", ") || "-")}${(r.request?.packages || []).length ? ` <span class="muted">+ ${esc(JSON.stringify(r.request.packages))}</span>` : ""}`)}
      ${arow("Installs", `<span class="mono">${esc([...(sp.packages || []), ...(sp.other || [])].join(" ") || "-")}</span>`)}
      ${Object.keys(sp.installers || {}).length ? arow("Installers", Object.entries(sp.installers).map(([k, v]) => `${esc(k)} ${esc(v.version)}`).join(", ")) : ""}
      ${arow("Built", r.built ? `${ago(r.built)}${r.outdated ? ` ${badge("outdated", "warn")}` : ""}${r.on_old_setup ? ` ${badge("on an old setup", "warn")}` : ""}${r.superseded ? ` ${badge(`superseded by ${r.superseded}`, "warn")}` : ""}` : "-")}
      ${arow("Contents", r.contents ? `${esc(r.contents.digest)} <span class="muted">· ${r.contents.packages} packages</span>` : "-")}
      ${arow("Session check", r.check ? `${r.check.ok ? badge("ok", "ok") : badge("failed", "bad")} <span class="muted">${esc(r.check.detail || "")}</span>` : "-")}
      ${arow("Used by", (r.users || []).map((u) => `${esc(u.kind)} ${esc(u.name)}`).join(", ") || '<span class="muted">nothing</span>')}</div>
      ${r.contents_text ? `<details><summary>What it got <span class="muted">(${r.contents?.packages || 0} packages, versions)</span></summary><pre class="log" style="max-height:340px">${esc(r.contents_text)}</pre></details>` : ""}`,
      { submit: "", closeX: true, wide: true });
      return;
    }
    if (d.csave) {
      const f = await dialog(`Save ${d.csave} as a layer`, `<p class="muted" style="margin-top:0">What's in it now becomes a layer on the image it was started from. wjtest's session check runs on it; a layer that breaks it is kept, marked broken, with why.</p>
      ${field("Alias", '<input name="alias" class="text" pattern="[a-z0-9][a-z0-9_\\-]{0,47}" autocomplete="off" placeholder="optional, e.g. mybuild">', "a name for it (image:<its id>): runs on it as on any target")}
      ${field("Note", '<input name="name" class="text" autocomplete="off" placeholder="optional: what changed">')}`, { submit: "Save" });
      if (!f) return;
      toast(`saving ${d.csave}…`);
      try {
        const r = await api(`/docker/containers/${encodeURIComponent(d.csave)}/save`, { method: "POST", body: { alias: f.alias.trim(), name: f.name.trim() || d.csave } });
        toast(r.check?.ok ? `saved as ${r.image.slice(7, 19)}${f.alias.trim() ? ` (${f.alias.trim()})` : ""}` : `saved, but it breaks wjtest's session: ${r.check?.detail || ""}`, !r.check?.ok);
        refreshSoon(0);
      } catch (e) { toast(e.message, true); }
      return;
    }
    if (d.copycancel) {
      const f = await dialog("Stop the copy", `<p style="margin-top:0">Stop copying ${esc(d.cwhat)}?</p>
      <label class="opt"><input type="checkbox" name="discard"><span>Also throw away what has arrived there</span></label>
      <p class="muted" style="margin-bottom:0">Kept, copying it again carries on from where it stopped.</p>`, { submit: "Stop copying" });
      if (!f) return;
      try {
        await api(`/copies/${encodeURIComponent(d.copycancel)}/cancel`, { method: "POST", local: true, body: { discard: !!f.discard } });
        toast("cancelling the copy…");
      } catch (e) { toast(e.message, true); }
      copiesPoll();
      return;
    }
    if (d.copyunit) {
      const from = d.cfrom || "";
      let tos = ["", ...(state.nodes || []).map((n) => n.name)].filter((w) => w !== from);
      if (d.cmac) {
        // macOS runs only on Apple silicon Macs: the computers whose Apple Virt isn't unsupported
        // (as the sidebar shows them; asked for any not seen yet).
        await Promise.all(tos.filter((w) => !hubEngs[w]).map((w) => api("/engines", { where: w, quiet: true })
          .then((l) => { hubEngs[w] = Object.fromEntries(l.map((e) => [e.id, e])); }, () => {})));
        tos = tos.filter((w) => hubEngs[w]?.applevirt && hubEngs[w].applevirt.state !== "unsupported");
        if (!tos.length) {
          await dialog(`Copy ${d.cwhat}`, `<p style="margin-top:0">There's no other Mac to copy it to: macOS VMs run only on Macs with Apple silicon.
          A Mac this computer is paired with shows here (Lab).</p>`, { submit: "", closeX: true });
          return;
        }
      }
      const opt = (w) => `<option value="${esc(w || "here")}">${esc(w || `${state.info?.name || "this computer"} (this computer)`)}</option>`;
      const f = await dialog(`Copy ${d.cwhat}`, `<p class="muted" style="margin-top:0">From ${whereName(from)}. What it stands on goes first where the other computer lacks it;
      stopped half-way, copying again carries on. ${d.copyunit === "vm" ? "There it's kept (persistent)." : ""}</p>
      ${field("To", `<select name="to">${tos.map(opt).join("")}</select>`)}
      ${d.copyunit === "vm" ? field("Name there", '<input name="as" class="text" pattern="[a-z0-9][a-z0-9_\\-]{0,47}" autocomplete="off" placeholder="optional: its own name">') : ""}`, { submit: "Copy" });
      if (!f) return;
      try {
        const job = await api("/copy", { method: "POST", local: true, body: { kind: d.copyunit, ref: d.cref, from: from || "here", to: f.to, ...(f.as?.trim() ? { as: f.as.trim() } : {}) } });
        toast(`copying ${d.cwhat} to ${f.to === "here" ? "this computer" : f.to} (${job.id})`);
        setTimeout(copiesPoll, 1500);
      } catch (e) { toast(e.message, true); }
      return;
    }
    if (d.cmakecurrent) {
      try {
        await api(`/containers/${encodeURIComponent(d.target)}/make-current`, { method: "POST", body: { setup: d.cmakecurrent } });
        toast(`${d.target}: ${d.cmakecurrent} is current`);
      } catch (e) { toast(e.message, true); }
      refreshSoon(0);
      return;
    }
    if (d.makecurrent) {
      try {
        const r = await api(`/images/${encodeURIComponent(d.guest)}/make-current`, { method: "POST", body: { version: d.makecurrent } });
        toast(`${d.guest}: ${r.current} is current${r.was ? ` (was ${r.was})` : ""}`);
      } catch (e) { toast(e.message, true); }
      refreshSoon(0);
      return;
    }
    if (d.dbrowse) {
      browseDisk(d.guest, d.dbrowse, d.blabel || d.dbrowse);
      return;
    }
    if (d.delothers) {
      // Children first (hardware.js deleteOthers' order); a refusal (a running VM, say) stops it.
      let n = 0;
      for (const key of d.delothers.split(" ")) {
        try { await api(`DELETE /layers/${encodeURIComponent(d.guest)}/${encodeURIComponent(key)}?with=1`); n++; }
        catch (e) { toast(`${key}: ${e.message}`, true); break; }
      }
      if (n) toast(`${d.guest}: ${n} layer${n === 1 ? "" : "s"} deleted`);
      refreshSoon(0);
      return;
    }
    if (d.delversions) {
      for (const v of d.delversions.split(" ")) {
        try { await api(`DELETE /images/${encodeURIComponent(d.guest)}/versions/${encodeURIComponent(v)}${d.cascade ? "?with=1" : ""}`); toast(`${d.guest}: ${v} deleted`); }
        catch (e) { toast(e.message, true); break; }
      }
      refreshSoon(0);
      return;
    }
    if (d.dlcancel) {
      b.disabled = true;
      try { await api(`/downloads/${encodeURIComponent(d.dlcancel)}/cancel`, { method: "POST" }); toast(`${d.dlcancel}: download cancelled`); }
      catch (e) { toast(e.message, true); b.disabled = false; }
      return;
    }
    if (d.rebuildchoice) { await rebuildChoice(d.rebuildchoice, d.name); return; }
    if (d.cstart) { await startContainer(d.cstart, d.cwjtest === "1"); return; }
    if (d.imgdetail) { await imageDetails(d.imgdetail); return; }
    if (d.updall) { await updateAll(); return; }
    if (d.dact) { await containerAction(d); return; }
    if (d.keep) {
      try {
        const r = await api(`/instances/${d.guest}/${d.inst}/keep`, { method: "POST", body: { kept: d.keep === "1" } });
        toast(`${r.ref}: ${r.kept ? "kept until discarded" : "temporary again"}`);
        route();
      } catch (e) { toast(e.message, true); }
      return;
    }
    if (d.href) { location.hash = d.href; return; }
    if (d.openurl) { window.open(d.openurl, "_blank", "noopener"); return; }
    if (d.addnodedlg) { try { await addNodeDialog(); } catch (e) { toast(e.message, true); } return; }
    if (d.labaccess || d.labvisible !== undefined || d.rmnode || d.ncancel || d.pallow || d.pdeny || d.pcode || d.pcodecancel || d.prename || d.punpair || d.plimits
      || d.nrestart || d.nupdate || d.nupdateall || d.nupdatenow || d.nrestartforce) { await nodeAction(d); return; }
    if (d.add) { await addMachine(d.add === "1"); return; }
    if (d.act) {
      const job = await act(d.act, d.label, b);
      // A VM stopping: shown as such (with Stop now) until its job ends; a guest that ignores the
      // power button takes the full 60 s otherwise without a sign.
      const m = /^\/instances\/([^/]+)\/([^/]+)\/stop$/.exec(d.act);
      if (job?.id && m) {
        const ref = decodeURIComponent(m[2]) === "default" ? decodeURIComponent(m[1]) : `${decodeURIComponent(m[1])}/${decodeURIComponent(m[2])}`;
        markStopping(ref, job.id).then(() => refreshSoon(0));
        refreshSoon(0);
      }
      if (job && d.after) { location.hash = d.after; return; }
      if (job && d.reload) { route(); return; }
      const log = document.getElementById("log");
      if (job && job.id && log && state.view === "instance") streamLog(job.id, log);
    } else if (d.release) {
      const at = atBtn(b);
      try { await api(`/leases/${d.release}`, { method: "DELETE" }); toast(`${d.release} released`); }
      catch (e) {
        if (e.status !== 409 || !/held by/.test(e.message)) toast(e.message, true);
        else if (await askAnyway(at, e.message, "Release anyway")) {
          try { await api(`/leases/${d.release}?force=1`, { method: "DELETE" }); toast(`${d.release} released (forced)`); }
          catch (e2) { toast(e2.message, true); }
        }
      }
    } else if (d.hwwidget) {
      toast(`${d.hwwidget}: asking…`);
      try {
        const w = await api(`/physical/${encodeURIComponent(d.hwwidget)}/widget`);
        toast(w.error ? `${d.hwwidget}: ${w.error}` : `${d.hwwidget}: the widget is ${!w.installed ? "not installed"
          : w.running ? "running" : "installed, not running"}${w.at_login ? ", starts at login" : ""}${w.qt ? "" : "; no Qt for Python there"}`, !!w.error);
      } catch (e) { toast(e.message, true); }
    } else if (d.hedetail) {
      await hostEnvDetails(d.hedetail);
    } else if (d.keptdetail) {
      await keptDeviceDetails(d.keptdetail);
    } else if (d.phdetail) {
      await phoneDetails(d.phdetail);
    } else if (d.startdev !== undefined) {
      await startDeviceDialog(Number(d.startdev) || 0);
    } else if (d.startkept) {
      const m = /^android-(\d+)(?::([a-z0-9-]+))?$/.exec(d.keptdevice || "");
      startDevice(m ? Number(m[1]) : 0, m?.[2] || "", state.where, d.startkept, d.keptenv || "");
    } else if (d.phset) {
      try {
        await api(`/phones/${encodeURIComponent(d.phset)}`, { method: "PATCH", body: { [d.phkey]: d.phval === "1" } });
        route();
      } catch (e) { toast(e.message, true); }
    } else if (d.addhostenv) {
      await addHostEnv(d.addhostenv === "1" ? "" : d.addhostenv);
    } else if (d.hwtest) {
      const el = document.querySelector(`[data-health="${CSS.escape(d.hwtest)}"]`);
      if (el) el.innerHTML = '<span class="muted">checking…</span>';
      await hwCheck(d.hwtest, true);
    } else if (d.physlease) {
      try {
        const l = await api("/leases", { method: "POST", body: { target: `qemu:${d.physlease}` } });
        toast(l.state === "queued" ? `${d.physlease}: queued (${l.position} ahead)` : `${d.physlease}: leased (${l.id})`);
        refreshSoon(0);
      } catch (e) { toast(e.message, true); }
    } else if (d.extend) {
      try { await api(`/leases/${d.extend}/extend`, { method: "POST" }); toast("extended"); route(); } catch (e) { toast(e.message, true); }
    } else if (d.newrun) {
      location.hash = link("start");
    } else if (d.reciperun) {
      try { const job = await api(`/recipes/${encodeURIComponent(d.reciperun)}/run`, { method: "POST", where: "" }); toast(`started: ${job.title || job.id}`); location.hash = whereLink("", `job/${job.id}`); }
      catch (e) { toast(e.message, true); }
    } else if (d.recipedel) {
      try { await api(`/recipes/${encodeURIComponent(d.recipedel)}`, { method: "DELETE", where: "" }); toast(`${d.recipedel} deleted`);
        // From its own form: back to Start's list; elsewhere, the page again.
        if (location.hash.includes("/start/recipe/")) location.hash = link("start/recipes"); else route(); }
      catch (e) { toast(e.message, true); }
    } else if (d.licaccept) {
      if (await acceptLicence(d.licaccept) && location.hash.includes("settings/licences")) route();
    } else if (d.licwithdraw) {
      await withdrawLicence(d.licwithdraw);
      route();
    } else if (d.runagain) {
      try {
        const job = await api(`/runs/${d.runagain}/again`, { method: "POST", body: { latest: d.latest === "1" } });
        toast(`started (${job.id})`);
        location.hash = link(`job/${job.id}`);
      } catch (e) { toast(e.message, true); }
    } else if (d.runrebuild) {
      try {
        const job = await api(`/runs/${d.runrebuild}/rebuild`, { method: "POST" });
        toast(`rebuilding (${job.id})`);
        location.hash = link(`job/${job.id}`);
      } catch (e) { toast(e.message, true); }
    } else if (d.runstop) {
      try { await api(`/runs/${d.runstop}`, { method: "DELETE", ...(d.cwhere !== undefined ? { where: d.cwhere } : {}) }); toast("asked to stop: its terminal stops it"); refreshSoon(0); } catch (e) { toast(e.message, true); }
    } else if (d.rundiscard) {
      try { await api(`/runs/${d.rundiscard}/discard`, { method: "POST" }); toast("discarded"); refreshSoon(0); } catch (e) { toast(e.message, true); }
    } else if (d.cancel) {
      try { await api(`/jobs/${d.cancel}`, { method: "DELETE", ...(d.cwhere !== undefined ? { where: d.cwhere } : {}) }); toast("stopping"); } catch (e) { toast(e.message, true); }
    }
  });
}
