// wjtest's web UI: Running: what runs in the lab, and a tab for each machine opened. (ui/app.js loads the modules.)
import { $main, API, ticketed, wsUrl, link, state, vncColours } from "./core.js";
import { api, esc, menuOpen } from "./helpers.js";
import { badge, dur, left, pageHead, whereLink } from "./screentools.js";
import { ctxDrop, ctxMake, ctxShow, pageRoot, runCalm, tabCtx } from "./runningtabs.js";
import { progHtml, progSlot } from "./views.js";
import { lifeBadge } from "./hardware.js";
import { bpOsIco, machIco, sico } from "./machines.js";
import { idleLine, labHead, labLinks } from "./dashboard.js";
import { actHm, terminalAt, viewInstance } from "./activity.js";
import { termButtons } from "./clipboard.js";
import { viewContainer } from "./containers.js";
import { nodeDot } from "./settings.js";
import { labNote, labSeen } from "./labactivity.js";
import { apart, groupFactsAgain, groupFold } from "./groups.js";
import { netChip, netsLoad } from "./networks.js";
import { routeLeft, routeNow } from "./routing.js";
import { viewScreen } from "./hostscreen.js";
import { viewDevice } from "./device.js";

// ---- Running: what runs in the lab, and a tab for each machine opened ------------------------
// The Overview: the lab, a section for each computer (this one, the nodes it uses, the physical
// machines it drives) with its tests under way and a tile per machine running; the user's VMs,
// or every user's. A tab: a machine opened (from here, Machines, Start, Activity) on any
// computer, its page kept alive while another is shown (ctxShow). A tab is its computer's: shown,
// the page's actions and events are that computer's. Tabs are kept in this browser; one whose
// machine stopped or went stays, greyed, until it's closed. A computer's own screen and a
// terminal on it are tabs too, opened from its links (the Overview, the Machines sidebar).
const RUN_TABS = "wjtest.running.tabs";
const runKey = (where, path) => `${where}|${path}`;
const runSplit = (key) => { const i = key.indexOf("|"); return [key.slice(0, i), key.slice(i + 1)]; };
function runTabsGet() {
  let l = null;
  try { l = JSON.parse(localStorage.getItem(RUN_TABS) || "null"); } catch (_) { /* no storage */ }
  if (Array.isArray(l)) return l;
  // From before tabs had their computer: a list for each computer.
  l = [];
  try {
    const old = [];
    for (let i = 0; i < localStorage.length; i++) {
      const k = localStorage.key(i);
      if (k.startsWith("wjtest.running.") && k !== RUN_TABS) old.push(k);
    }
    for (const k of old) {
      const where = k.slice("wjtest.running.".length);
      for (const p of JSON.parse(localStorage.getItem(k) || "[]")) l.push(runKey(where, p));
      localStorage.removeItem(k);
    }
  } catch (_) { /* no storage, or not a list */ }
  runTabsPut(l);
  return l;
}
function runTabsPut(l) { try { localStorage.setItem(RUN_TABS, JSON.stringify(l)); } catch (_) { /* no storage */ } }
const runHref = (key) => {
  if (!key) return link("running");
  const [w, p] = runSplit(key);
  return `#/${w ? `@${encodeURIComponent(w)}/` : ""}running/${p.split("/").map(encodeURIComponent).join("/")}`;
};
const runTitle = (key) => {
  const [, p] = runSplit(key);
  return p === "screen" ? "Screen" : p === "terminal" ? "Terminal" : p.split("/").slice(1).join("/");      // a computer's: its name beside it
};
export const apiBase = (where) => (where ? `/nodes/${encodeURIComponent(where)}` : "");

// What each tab's machine is doing (on: running, off: stopped, gone), each computer's: from its
// /targets and /containers. ok: whether the computer answered (an unreachable node's tabs: "?").
const runSeen = { states: {}, ok: {}, guests: {} };   // guests: "<where>|<guest>" -> its /targets entry (its icon)
async function runStatesOf(where) {
  const [t, c, dv] = await Promise.all([api("/targets", { where }).catch(() => null), api("/containers", { where }).catch(() => null),
    api("/host-devices", { where }).catch(() => null)]);
  const st = {};
  for (const g of t?.vms || []) {
    runSeen.guests[runKey(where, g.guest)] = g;
    for (const i of g.instances || []) st[runKey(where, `vm/${g.guest}/${i.instance}`)] = i.running ? "on" : "off";
  }
  for (const r of [...(c?.running || []), ...(c?.others || [])]) {
    const up = r.up ?? String(r.state).toLowerCase() === "running";
    st[runKey(where, `container/${r.name}`)] = up ? "on" : "off";
  }
  for (const x of dv?.devices || []) st[runKey(where, `device/${x.serial}`)] = "on";
  for (const k of Object.keys(runSeen.states)) if (k.startsWith(`${where}|`)) delete runSeen.states[k];
  Object.assign(runSeen.states, st);
  runSeen.ok[where] = !!t;
  return { where, t, c, devs: dv?.devices || [] };
}
// A tab's icon: its machine's system (machIco), a container's box, a computer's screen or terminal.
function runTabIco(w, p) {
  const [kind, guest] = p.split("/");
  if (p === "screen") return sico("ui", "Its own desktop");
  if (p === "terminal") return sico("cli", "A shell on it");
  if (kind === "container") return sico("docker");
  if (kind === "device") return sico("mobile", "An Android device");
  if (kind === "vm") { const g = runSeen.guests[runKey(w, guest)]; return g ? machIco(g) : bpOsIco({ name: guest, system: {} }); }
  return "";
}
const runStates = (wheres) => Promise.all([...new Set(wheres)].map(runStatesOf));
function runBarDraw(cur) {
  const bar = document.getElementById("rtabs");
  if (!bar) return;
  const tab = (key, pinned) => {
    const [w, p] = runSplit(key);
    const s = p === "screen" || p === "terminal" ? "on" : runSeen.ok[w] === undefined ? "" : !runSeen.ok[w] ? "away" : runSeen.states[key] || "gone";
    const tip = { on: "running", off: "stopped", gone: "gone: it no longer exists", away: `${w} doesn't answer` }[s] || "";
    return `<a class="rtab ${key === cur ? "on" : ""} st-${s || "unknown"}" href="${runHref(key)}" title="${esc(w ? `${w}: ` : "")}${esc(runTitle(key))}${tip ? ` · ${esc(tip)}` : ""}">
      <span class="rdot st-${s || "unknown"}"></span>${runTabIco(w, p)}${w ? `<span class="rwhere">${nodeDot(w)}${esc(w)}</span>` : ""}<span class="rname">${esc(runTitle(key))}</span>${pinned ? "" : `<button type="button" class="rx" data-rclose="${esc(key)}" title="Close this tab (the machine goes on)" aria-label="close">×</button>`}</a>`;
  };
  bar.innerHTML = `<a class="rtab ${cur ? "" : "on"}" href="${runHref("")}" title="The lab: every computer, and what runs on it">${sico("lab")}Overview${labSeen.total ? ` <span class="badge navcount runcount">${labSeen.total}</span>` : ""}</a>
    ${runTabsGet().map((k) => tab(k, false)).join("")}`;
}
let runBarBusy = false;
export async function runBarRefresh() {
  if (runBarBusy || !document.getElementById("rtabs")) return;
  runBarBusy = true;
  try { await runStates([state.where, ...runTabsGet().map((k) => runSplit(k)[0])]); } finally { runBarBusy = false; }
  runBarDraw(state.ctx?.key || "");
}
export async function viewRunning(kind, a, b, { again = false, shownTab = "" } = {}) {
  const path = kind === "vm" && a && b ? `vm/${a}/${b}` : kind === "container" && a ? `container/${a}` : kind === "device" && a ? `device/${a}` : kind === "screen" ? "screen"
    : kind === "terminal" ? "terminal" : "";
  if (kind && !path) { location.replace(runHref("")); return; }
  const key = path ? runKey(state.where, path) : "";
  if (path) {
    const l = runTabsGet();
    if (!l.includes(key)) { l.push(key); runTabsPut(l); }
  }
  $main.innerHTML = '<nav class="rtabs" id="rtabs" aria-label="Running"></nav><div class="rhost" id="rhost"></div>';
  const bar = document.getElementById("rtabs");
  runBarDraw(key);
  bar.addEventListener("click", (ev) => {
    const x = ev.target.closest("[data-rclose]");
    if (!x) return;
    ev.preventDefault();
    ev.stopPropagation();
    const k = x.dataset.rclose;
    runTabsPut(runTabsGet().filter((y) => y !== k));
    ctxDrop(k);
    if (k === (state.ctx?.key || key)) location.hash = runHref("");
    else runBarDraw(state.ctx?.key || "");
  });
  runBarRefresh();
  // What changes without an event (a container stopped outside wjtest, another computer): every 15 s.
  state.timers.push(setInterval(() => { if (!document.hidden) runBarRefresh(); }, 15000));
  const host = document.getElementById("rhost");
  if (!key) { await runOverview(host); return; }
  let c = tabCtx.get(key);
  if (!c) {
    c = ctxMake(key, kind === "vm" ? () => viewInstance(a, b) : kind === "container" ? () => viewContainer(a) : kind === "device" ? () => viewDevice(a)
      : kind === "terminal" ? () => viewHostTerminal() : () => viewScreen());
    tabCtx.set(key, c);
  }
  if (again && shownTab === key) c.stale = true;       // the page asked to be drawn again
  await ctxShow(c, host);
}

// Running's Terminal tab: a shell on the computer itself, as its daemon's user (GET
// /host/terminal: its own UI and its admins). What an install panel's "Run in a terminal" asks
// for (hostTermKey, this tab's session) is typed in, not run: whoever looks presses Enter.
export const hostTermKey = () => `wjtest.hostterm:${state.base}`;
export function takeTyped(key) {
  try { const t = sessionStorage.getItem(key) || ""; sessionStorage.removeItem(key); return t; } catch (_) { return ""; }
}
async function viewHostTerminal() {
  const root = pageRoot();
  const info = await api("/host/terminal/info").catch((e) => ({ allowed: false, why: e.message }));
  const where = state.where || state.info?.name || "this computer";
  if (!info.allowed) {
    root.innerHTML = `<div class="hostterm"><div class="panel empty">No terminal on ${esc(where)}: ${esc(info.why)}</div></div>`;
    return;
  }
  // Inside WSL2 a second shell: Windows' PowerShell (as the Windows user WSL runs for).
  const shells = info.shells || ["sh"];
  const pick = shells.length > 1 ? `<select id="htshell" title="Which shell">${shells.map((s) =>
    `<option value="${s}">${s === "powershell" ? "PowerShell (Windows)" : "Shell (Linux)"}</option>`).join("")}</select>` : "";
  root.innerHTML = `<div class="hostterm"><div class="row hostbar"><span class="dot" id="htdot"></span><strong>Terminal on ${esc(where)}</strong>
      <span class="muted">a shell as ${esc(info.user)}${info.sudo ? ", who may use sudo" : ", who can't use sudo here"}</span>${pick}<div class="spacer"></div>${termButtons()}</div>
    <div class="term" id="hostterm"></div></div>`;
  const dot = root.querySelector("#htdot");
  const open = (shell, typed = "") => terminalAt("/host/terminal" + (shell && shell !== "sh" ? `?shell=${shell}` : ""),
    root.querySelector("#hostterm"), (st) => { dot.className = `dot ${st}`; }, typed);
  let t = await open("sh", takeTyped(hostTermKey()));
  root.querySelector("#htshell")?.addEventListener("change", async (e) => {
    t.close();
    root.querySelector("#hostterm").innerHTML = "";
    t = await open(e.target.value);
  });
  root.querySelector(".hostbar").addEventListener("click", (ev) => { const b = ev.target.closest("[data-termclip]"); if (b) t[b.dataset.termclip](); });
  // Shown again (the tab was alive) with something new to type: typed now.
  state.show.push(() => { const x = takeTyped(hostTermKey()); if (x) t.type(x); });
}

// The Overview. Previews: this computer's headless VMs live (view only, over VNC: QEMU can't
// screendump a GL screen); another computer's as a screenshot every 12 s (relayed screens cost
// its network), live while the pointer is on the tile; a VM with a window of its own, a
// screenshot. The tiles are made again only when what runs changes; on other events their lines.
async function runOverview(host) {
  const me = routeNow();
  let all = false, sig = null;
  const lives = new Map();                 // tile key -> RFB
  try { all = localStorage.getItem("wjtest.runningAll") === "1"; } catch (_) { /* no storage */ }
  const user = state.info?.user || "";
  const who = (i) => i.lease?.user || i.owner || "";
  const letGo = (k) => { const r = lives.get(k); if (r) { lives.delete(k); runCalm(() => r.disconnect()); } };
  const letAllGo = () => [...lives.keys()].forEach(letGo);
  state.cleanup.push(letAllGo);
  const vmMeta = (w, i) => {
    const facts = [who(i) && who(i) !== user ? esc(who(i)) : "", i.uptime_s != null ? `up ${dur(i.uptime_s)}` : "", i.lease && !i.lease.kept ? esc(left(i.lease)) : ""].filter(Boolean);
    return `${i.ico || ""}<strong>${esc(i.ref)}</strong>${i.hold ? badge(i.hold.label, "run") : ""}${lifeBadge(i)}${netChip(w, i.ref)}<span class="muted">${facts.join(" · ")}</span>${progSlot(i.ref, i.progress)}`;
  };
  const ctrMeta = (w, x) => `${sico("docker")}<strong>${esc(x.name)}</strong>${x.run ? badge("run", "") : ""}${netChip(w, x.name)}<span class="muted">up ${esc(String(x.since || x.status || "").replace(/ ago$/, ""))}</span>`;
  const testLine = (t) => `<div class="rtest">${sico("check")}${badge("testing", "run")} <strong>${esc(t.label || "a test")}</strong> <span class="muted">on ${esc(t.ref || "")}${t.user ? ` · ${esc(t.user)}` : ""}${t.since ? ` · since ${actHm(t.since)}` : ""}</span>
      ${t.progress != null || t.status ? progHtml({ progress: t.progress, status: t.status }) : ""}</div>`;
  // An image build (the Running count has them): its job, or a machine set up by hand waiting
  // for its person, its install screen.
  const handWait = (b) => b.by_hand || (b.state === "running" && /set it up by hand|Setup Assistant: an account named/.test(b.status || ""));
  // An Android device on a computer: its holder, how long it has run; its tab shows its screen.
  // An Android device on the computer itself: a tile as a VM's, its screen's picture (taken by
  // its computer every few seconds at most) for a preview.
  const devMeta = (x) => `${sico("mobile")}<strong>${esc(`${x.kept || x.device || "android"} ${x.serial}`)}</strong>${badge("device", "live")}<span class="muted">${[x.holder ? (x.mine ? "this user's" : esc(x.holder)) : "",
      x.started ? `up ${dur(Date.now() / 1000 - x.started)}` : "", x.window ? "in a window" : "headless"].filter(Boolean).join(" · ")}</span>`;
  const devTile = (c, x) => `<a class="rtile rdev" href="${runHref(runKey(c.where, `device/${x.serial}`))}" title="Open its tab">
      <div class="rshot" data-shot="${esc(`${API}${apiBase(c.where)}/host-devices/${encodeURIComponent(x.serial)}/screenshot?preview=1`)}"><span class="muted">no preview yet</span></div>
      <div class="rmeta" data-rmeta="${esc(runKey(c.where, `device/${x.serial}`))}">${devMeta(x)}</div></a>`;
  const buildLine = (c, b0) => { const b = { ...b0, by_hand: handWait(b0) }; return `<div class="rtest">${sico(b.by_hand ? "install" : "build")}${b.by_hand ? badge("input needed", "warn") : badge(b.state === "queued" ? "queued" : "building", "run")}
      <a href="${whereLink(c.where, b.by_hand ? `install/${encodeURIComponent(b.ref)}` : `job/${b.id}`)}"><strong>${esc(b.title)}</strong></a>
      <span class="muted">${b.by_hand ? "set it up by hand on its install screen" : esc(b.status || "")}${b.user && b.user !== user ? ` · ${esc(b.user)}` : ""}${b.since ? ` · since ${actHm(b.since)}` : ""}</span>
      ${!b.by_hand && b.progress != null ? progHtml({ progress: b.progress }) : ""}</div>`; };
  // A computer's head (labHead): the same columns as Machines › Dashboard's.
  const runHead = (c) => labHead({ where: c.where, cpu: c.row?.cpu, t: c.t, n: c.vms.length + c.ctrs.length + c.groups.length + c.tests.length + c.builds.length,
    down: !c.ok, error: c.error, links: labLinks(c.where, "running") });
  // Each computer on its own: drawn as soon as this one has answered, the others added as each
  // does (one slow to answer holds up only its own section: "asking…" meanwhile).
  const lastOf = {};
  const draw = async () => {
    const [lab] = await Promise.all([api("/status?lab=1", { local: true }).catch(() => null), netsLoad()]);
    labNote(lab);
    const nodeRows = (lab?.lab || []).filter((x) => x.kind === "node");
    const phys = (lab?.lab || []).filter((x) => x.kind === "physical");
    // Drawn again: each computer's last answer until its new one comes ("asking…" only before its first).
    const of = { ...lastOf };
    const asked = ["", ...nodeRows.filter((n) => n.ok).map((n) => n.name)].map((w) => runStatesOf(w).then((r) => { of[w] = r; lastOf[w] = r; }));
    await asked[0];
    if (routeLeft(me)) return;
    runBarDraw("");
    let queue = Promise.resolve();
    const again = () => (queue = queue.then(() => (routeLeft(me) ? null : paint(lab, nodeRows, phys, of))));
    asked.slice(1).forEach((a) => a.then(again));
    await again();
  };
  const paint = async (lab, nodeRows, phys, of) => {
    let others = 0;
    const comps = [{ where: "", name: state.info?.name || "this computer", ok: true, row: { ...(lab?.resources || {}), tests: lab?.tests || [], items: { builds: lab?.builds || [] } } },
      ...nodeRows.map((n) => ({ where: n.name, name: n.name, ok: n.ok, error: n.error, row: n }))].map((c) => {
      const r = of[c.where];
      const vms = (r?.t?.vms || []).flatMap((g) => (g.instances || []).filter((i) => i.running).map((i) => ({ ...i, ico: machIco(g) })));
      const shown = all ? vms : vms.filter((i) => !who(i) || who(i) === user);
      others += vms.length - shown.length;
      // A group's containers are one entry, its stopped nodes with it.
      const { rest, groups: gs } = apart(r?.c?.running || []);
      const ctrs = rest.filter((x) => x.up && !x.name.startsWith("wjtest-browse-"));
      const groups = gs.filter((g) => g.up);
      // Tests on a VM shown as a tile say so there; the others (containers, physical) here.
      const onTiles = new Set(shown.map((i) => i.ref));
      const tests = (c.row?.tests || []).filter((t) => !onTiles.has(t.ref));
      // Image builds: every user's (the count in Running's tab has them all).
      const builds = c.row?.items?.builds || [];
      // Android devices on the computer itself (hosts' emulators): every user's, the caller's marked.
      const devs = r?.devs || [];
      return { ...c, vms: shown, ctrs, groups, tests, builds, devs, t: r?.t, hidden: vms.length - shown.length, waiting: c.ok && !r };
    });
    const now = JSON.stringify([all, comps.map((c) => [c.where, c.ok, c.waiting, c.vms.map((i) => [i.ref, i.vnc]), c.ctrs.map((x) => x.name), c.groups.map((g) => g.all.map((x) => [x.name, x.up])), c.tests.map((t) => t.ref), c.builds.map((b) => [b.id, b.state, handWait(b)]), c.devs.map((x) => x.serial)]),
      phys.map((p) => [p.name, (p.tests || []).length, p.leased_by]), others]);
    if (now === sig) {
      // The same machines: their lines only (time left, uptime, progress, load).
      for (const c of comps) {
        c.vms.forEach((i) => { const m = host.querySelector(`[data-rmeta="${CSS.escape(runKey(c.where, i.ref))}"]`); if (m) m.innerHTML = vmMeta(c.where, i); });
        c.ctrs.forEach((x) => { const m = host.querySelector(`[data-rmeta="${CSS.escape(runKey(c.where, x.name))}"]`); if (m) m.innerHTML = ctrMeta(c.where, x); });
        c.groups.forEach((g) => groupFactsAgain(host, c.where, g));
        const l = host.querySelector(`[data-rhead="${CSS.escape(c.where)}"]`);
        if (l) l.outerHTML = runHead(c);
        const ts = host.querySelector(`[data-rtests="${CSS.escape(c.where)}"]`);
        if (ts) ts.innerHTML = c.tests.map(testLine).join("") + c.builds.map((b) => buildLine(c, b)).join("");
        c.devs.forEach((x) => { const m = host.querySelector(`[data-rmeta="${CSS.escape(runKey(c.where, `device/${x.serial}`))}"]`); if (m) m.innerHTML = devMeta(x); });
      }
      shots();
      return;
    }
    sig = now;
    letAllGo();
    const vmTile = (c, i) => {
      const base = apiBase(c.where), g = encodeURIComponent(i.guest), n = encodeURIComponent(i.instance);
      const live = i.vnc && !c.where;
      return `<a class="rtile" href="${runHref(runKey(c.where, `vm/${i.guest}/${i.instance}`))}" title="Open its tab">
        <div class="rshot" data-key="${esc(runKey(c.where, i.ref))}"${i.vnc ? ` data-vnc="${esc(`${base}/instances/${g}/${n}/vnc`)}"` : ""}${live ? ' data-live="1"' : ` data-shot="${esc(`${API}${base}/instances/${g}/${n}/screenshot`)}"`}>
          <span class="muted">${live ? "connecting…" : i.vnc ? "no preview yet · point at it to watch" : "no preview"}</span><span class="rcover"></span></div>
        <div class="rmeta" data-rmeta="${esc(runKey(c.where, i.ref))}">${vmMeta(c.where, i)}</div></a>`;
    };
    const ctrTile = (c, x) => `<a class="rtile" href="${runHref(runKey(c.where, `container/${x.name}`))}" title="Open its tab">
        <div class="rshot"><span class="muted">container · ${esc(String(x.image || ""))}</span></div>
        <div class="rmeta" data-rmeta="${esc(runKey(c.where, x.name))}">${ctrMeta(c.where, x)}</div></a>`;
    const section = (c) => {
      if (c.waiting) return `<section class="rcomp idle"><div class="rchead"><strong>${esc(c.name)}</strong><span class="muted asmall"> asking…</span></div></section>`;
      const tiles = c.vms.map((i) => vmTile(c, i)).join("") + c.devs.map((x) => devTile(c, x)).join("") + c.ctrs.map((x) => ctrTile(c, x)).join("");
      const idle = c.ok && !tiles && !c.groups.length && !c.tests.length && !c.builds.length && !c.devs.length;
      const head = runHead(c);
      // Nothing shown: a line saying so (others' VMs hidden: how many).
      const empty = !idle ? "" : idleLine(c.hidden ? `None running for this user: ${c.hidden} for other users (<em>All users</em> shows them)` : undefined);
      return `<section class="rcomp${c.ok ? "" : " idle"}">${head}${empty}
        <div data-rtests="${esc(c.where)}">${c.tests.map(testLine).join("")}${c.builds.map((b) => buildLine(c, b)).join("")}</div>
        ${c.groups.map((g) => groupFold(c.where, g)).join("")}
        ${tiles ? `<div class="rgrid">${tiles}</div>` : ""}</section>`;
    };
    const physSection = phys.length ? `<section class="rcomp"><div class="rchead"><strong>Physical machines</strong></div>
        ${phys.map((p) => (p.tests || []).length ? (p.tests || []).map(testLine).join("")
          : `<div class="rtest">${sico("physical")}<strong>${esc(p.name)}</strong> <span class="muted">${p.leased_by ? `leased by ${esc(p.leased_by)}` : "idle"}</span></div>`).join("")}</section>` : "";
    const anything = comps.some((c) => c.vms.length || c.ctrs.length || c.groups.length || c.tests.length || c.builds.length || c.devs.length) || phys.some((p) => (p.tests || []).length);
    const toggle = `<div class="seg rall" id="rall" role="radiogroup" aria-label="VMs by owner">
      <label title="VMs leased or owned by ${esc(user)}"><input type="radio" name="rall" value=""${all ? "" : " checked"}>${esc(user || "this user")}</label>
      <label title="VMs of every user (other users': view only)"><input type="radio" name="rall" value="1"${all ? " checked" : ""}>All users</label></div>`;
    host.innerHTML = `<div class="roverview labwrap">${pageHead("Running", { acts: toggle,
        info: "The lab: every computer (this one, the nodes it uses, the physical machines it drives) and what runs on it. Click a machine to open it in a tab of its own; tabs stay until closed, and switching between them keeps their terminals." })}
      ${comps.map(section).join("")}${physSection}
      ${anything && others ? `<p class="muted asmall">${others} more for other users: <em>All users</em> shows them.</p>` : ""}</div>`;
    host.querySelector("#rall").addEventListener("change", (ev) => {
      all = ev.target.value === "1";
      try { localStorage.setItem("wjtest.runningAll", all ? "1" : ""); } catch (_) { /* no storage */ }
      draw();
    });
    // Another computer's screen, live while the pointer is on it (and a moment after).
    host.querySelectorAll(".rshot[data-vnc]:not([data-live])").forEach((box) => {
      let t = 0;
      box.closest(".rtile").addEventListener("mouseenter", () => { clearTimeout(t); watch(box); });
      box.closest(".rtile").addEventListener("mouseleave", () => { t = setTimeout(() => { letGo(box.dataset.key); box.classList.remove("live"); }, 1500); });
    });
    host.querySelectorAll(".rshot[data-live]").forEach(watch);
    shots();
  };
  async function watch(box) {
    if (lives.has(box.dataset.key) || !box.isConnected) return;
    lives.set(box.dataset.key, null);
    const { default: RFB } = await import("/ui/vendor/novnc/core/rfb.js");
    if (routeLeft(me) || !box.isConnected || !lives.has(box.dataset.key)) { lives.delete(box.dataset.key); return; }
    let view = box.querySelector(".rlive");
    if (!view) { view = document.createElement("div"); view.className = "rlive"; box.prepend(view); }
    view.innerHTML = "";
    const rfb = new RFB(view, await wsUrl(`${box.dataset.vnc}`), { wsProtocols: ["binary"] });
    vncColours(rfb, view);
    rfb.viewOnly = true;
    rfb.scaleViewport = true;
    rfb.focusOnClick = false;
    rfb.qualityLevel = 3;
    rfb.compressionLevel = 9;
    rfb.addEventListener("connect", () => box.classList.add("has", "live"));
    rfb.addEventListener("disconnect", () => { box.classList.remove("live"); if (!box.querySelector("img")) box.classList.remove("has"); });
    lives.set(box.dataset.key, rfb);
  }
  // Screenshots: each loaded in turn, then again 12 s later (a tile watched live: not).
  const shots = () => {
    for (const box of host.querySelectorAll(".rshot[data-shot]")) {
      if (box.classList.contains("live")) continue;
      let img = box.querySelector("img");
      if (!img) { img = document.createElement("img"); img.alt = ""; box.prepend(img); }
      const next = new Image();
      next.onload = () => { img.src = next.src; box.classList.add("has"); };
      ticketed(`${box.dataset.shot}?t=${Date.now()}`).then((u) => { next.src = u; }, () => {});
    }
  };
  await draw();
  state.refresh = draw;
  // Other computers' events don't reach this page: the lab again every 12 s.
  state.timers.push(setInterval(() => { if (!document.hidden && !routeLeft(me) && !menuOpen()) draw(); }, 12000));
}
