// wjtest's web UI: The lab's activity, for the header. (ui/app.js loads the modules.)
import { $main, wsUrl, state, vncColours } from "./core.js";
import { api, esc } from "./helpers.js";
import { fullTitle, popKey, SCREEN_ICONS, screenChan, screenFull, screenKey, setPopKey } from "./screentools.js";
import { hubSideCounts, hubSideRefresh } from "./machines.js";
import { route, routeLeft, routeNow } from "./routing.js";
import { fitNav, navTip } from "./disks.js";
import { clipMenu } from "./clipboard.js";

// ---- the lab's activity, for the header: Running's count, and each computer's in the picker ----
// From this computer's /status?lab=1 (its own and its nodes' summaries, cached there for a few
// seconds): what runs and is built on each, by Machines section (sections: {qemu, applevirt,
// docker, physical: {run, building}}), the one count every badge shows; per: each computer's
// total; null: it doesn't answer. An older wjtestd sends no sections: its tests, VMs running and
// builds instead.
export const labSeen = { total: 0, per: {}, sections: {}, at: 0 };
const sectionsSum = (x) => Object.values(x).reduce((s, v) => s + (v.run || 0) + (v.building || 0), 0);
export function labNote(st) {
  if (!st) return;
  const sections = {};
  const per = {};
  if (st.sections) { sections[""] = st.sections; per[""] = sectionsSum(st.sections); }
  else {
    per[""] = (st.tests || []).length + (st.running || []).length + (st.builds || []).length;
    for (const r of st.lab || []) if (r.kind === "physical") per[""] += (r.tests || []).length;
  }
  for (const r of st.lab || []) {
    if (r.kind !== "node") continue;
    if (!r.ok) per[r.name] = null;
    else if (r.sections) { sections[r.name] = r.sections; per[r.name] = sectionsSum(r.sections); }
    else per[r.name] = (r.tests || []).length + (r.running || 0) + (r.builds || 0);
  }
  labSeen.per = per;
  labSeen.sections = sections;
  // Activity's count: the jobs and runs under way on each computer (an older wjtestd: none).
  const busy = { "": st.under_way || 0 };
  for (const r of st.lab || []) if (r.kind === "node" && r.ok) busy[r.name] = r.under_way || 0;
  actRunPaint(busy);
  labSeen.total = Object.values(per).reduce((s, n) => s + (n || 0), 0);
  actFailNote([...(st.failed || []).map((f) => ({ ...f, where: "" })),
    ...(st.lab || []).filter((r) => r.kind === "node" && r.ok).flatMap((r) => (r.failed || []).map((f) => ({ ...f, where: r.name })))]);
  labSeen.at = Date.now();
  const el = document.querySelector('#mainnav [data-count="lab"]');
  if (el) {
    const n = labSeen.total;
    el.textContent = n > 99 ? "99+" : String(n);
    el.hidden = !n;
    const lines = Object.entries(per).map(([w, x]) => `${w || "this computer"}: ${x == null ? "doesn't answer" : `${x} running`}`);
    el.title = lines.join("\n");
    navTip(el.parentElement, lines.join("\n"), "\n");
  }
  if (state.view === "" || state.view === "machines") hubSideCounts();
  fitNav();
}
function actRunPaint(busy) {
  const el = document.getElementById("actrun");
  if (!el) return;
  const n = Object.values(busy).reduce((s, x) => s + x, 0);
  el.textContent = n > 99 ? "99+" : String(n);
  el.hidden = !n;
  const lines = Object.entries(busy).filter(([, x]) => x).map(([w, x]) => `${w || "this computer"}: ${x} under way`);
  el.title = lines.join("\n");
  el.parentElement.dataset.running = String(n);
  actTip(el.parentElement);
}
// Activity's tooltip: what the page is, what's under way, what failed since Activity was last opened.
const actTip = (tab) => navTip(tab, [...tab.querySelectorAll(".navcount:not([hidden])")].map((b) => b.title).filter(Boolean).join("\n"), "\n");
// Jobs that failed lately on any computer (each one's /status), and those not seen yet: a red
// count on Activity's tab, until Activity is opened. Seen: kept in this browser.
const ACT_SEEN = "wjtest.actseen";
const actFail = { list: [], seen: null };
const actFailKey = (f) => `${f.where}|${f.id}`;
function actFailSeen() {
  if (actFail.seen) return actFail.seen;
  try { const v = JSON.parse(localStorage.getItem(ACT_SEEN) || "null"); actFail.seen = Array.isArray(v) ? new Set(v) : null; } catch (_) { /* none */ }
  return actFail.seen;
}
function actFailSave() {
  try { localStorage.setItem(ACT_SEEN, JSON.stringify([...actFail.seen].slice(-300))); } catch (_) { /* no storage */ }
}
function actFailNote(list) {
  actFail.list = list;
  if (!actFailSeen()) { actFail.seen = new Set(list.map(actFailKey)); actFailSave(); }  // the first time: what failed before isn't news
  if (["jobs", "job", "run"].includes(state.view)) actFailClear();
  else actFailPaint();
}
export function actFailClear() {
  if (!actFailSeen()) actFail.seen = new Set();
  const n = actFail.seen.size;
  actFail.list.forEach((f) => actFail.seen.add(actFailKey(f)));
  if (actFail.seen.size !== n) actFailSave();
  actFailPaint();
}
function actFailPaint() {
  const el = document.getElementById("actfail");
  if (!el) return;
  const fresh = actFail.list.filter((f) => !actFail.seen?.has(actFailKey(f)));
  const n = fresh.length;
  el.textContent = n > 99 ? "99+" : String(n || "");
  el.hidden = !n;
  el.title = n ? `${n} failed since last viewed:\n${fresh.slice(0, 8).map((f) => `${f.where ? `${f.where}: ` : ""}${f.title}`).join("\n")}` : "";
  actTip(el.parentElement);
  fitNav();
}
export async function labPoll() {
  if (document.hidden) return;
  try { labNote(await api("/status?lab=1", { local: true })); } catch (_) { /* next time */ }
  hubSideRefresh();
}

// A screen in a window of its own (screenTools' pop out): the screen filling the window under a
// thin bar. It keeps trying (the VM restarting, a container's desktop still starting).
export async function viewScreenPop(kind, a, b) {
  const me = routeNow();
  const path = ["screenpop", kind, a, b].filter(Boolean).map(encodeURIComponent).join("/");
  setPopKey(screenKey(path));
  const ea = encodeURIComponent(a), eb = encodeURIComponent(b);
  let src = "", title = "", input = true, why = "";
  try {
    if (kind === "vm") {
      const i = await api(`/instances/${ea}/${eb}`);
      title = i.ref;
      input = !!i.input;
      if (i.running && i.vnc) src = `/instances/${ea}/${eb}/vnc`;
      else why = i.running ? "it has a window of its own on that desktop" : "not running";
    } else if (kind === "container") {
      const x = await api(`/docker/containers/${ea}`);
      title = a;
      if (x.running && x.vnc_port) src = `/docker/containers/${ea}/vnc`;
      else why = x.running ? "it has no screen" : "not running";
    } else if (kind === "host") {
      const x = await api("/host/screen");
      title = `Screen of ${state.where || "this machine"}`;
      input = x.access === "input";
      if (x.access && !(x.manage && !x.server)) src = "/host/screen/vnc";
      else why = x.access ? "no screen server answers" : "no access to this screen";
    } else if (kind === "install") {
      const x = await api(`/images/${ea}/install`);
      title = `Installing ${a}`;
      if (x.vnc) src = `/images/${ea}/install/vnc`;
      else why = "the install VM isn't running";
    } else why = "no such screen";
  } catch (e) { why = e.message; }
  if (routeLeft(me)) return;
  title ||= a || "Screen";
  document.title = `${title} · wjtest`;
  $main.innerHTML = `<div class="popbar"><strong>${esc(title)}</strong>${state.where ? `<span class="muted">on ${esc(state.where)}</span>` : ""}
      <span class="muted" id="popnote">${esc(why || "connecting…")}</span><div class="spacer"></div>
      <div class="laysw" id="poptools"><button type="button" id="popfull" aria-label="full screen" title="${esc(fullTitle())}">${SCREEN_ICONS.full}</button></div>
      <button type="button" id="popclose" title="Close this window: the screen shows on its page again">Close</button></div>
    <div class="popview" id="popview"></div>`;
  screenChan?.postMessage({ out: popKey });
  const view = document.getElementById("popview");
  const note = (t) => { const n = document.getElementById("popnote"); if (n) n.textContent = t; };
  document.getElementById("popfull").onclick = () => screenFull(view);
  document.getElementById("popclose").onclick = () => window.close();
  const again = (ms) => { const tm = setTimeout(() => { if (!routeLeft(me)) route(); }, ms); state.cleanup.push(() => clearTimeout(tm)); };
  if (!src) {
    view.innerHTML = `<div class="sdown"><p><strong>${esc(why)}</strong></p><p class="muted">It shows here when it can: this window keeps trying.</p></div>`;
    again(4000);
    return;
  }
  const { default: RFB } = await import("/ui/vendor/novnc/core/rfb.js");
  if (routeLeft(me)) return;
  const rfb = new RFB(view, await wsUrl(`${state.base}${src}`), { wsProtocols: ["binary"] });
  vncColours(rfb, view);
  rfb.scaleViewport = true;
  rfb.resizeSession = false;
  rfb.focusOnClick = true;
  rfb.viewOnly = !input;          // the node drops a watcher's input anyway
  let gone = false;
  rfb.addEventListener("connect", () => { note(input ? "live" : "view only"); rfb.focus(); });
  rfb.addEventListener("disconnect", () => {
    gone = true;
    if (routeLeft(me)) return;
    note("disconnected: trying again…");
    again(3000);
  });
  state.cleanup.push(() => { if (!gone) rfb.disconnect(); });
  clipMenu(document.getElementById("poptools"), { input, rfb: () => (gone ? null : rfb), what: kind === "vm" ? "VM" : "container",
    path: kind === "vm" ? `/instances/${ea}/${eb}` : kind === "container" ? `/docker/containers/${ea}` : "" });
}
