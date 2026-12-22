// wjtest's web UI: Activity: jobs and runs in an IDE's layout. (ui/app.js loads the modules.)
import { $main, API, authHeaders, ticketed, wsUrl, link, state, vncColours } from "./core.js";
import { api, esc, instTabs, layoutCtl, menuOpen, pageTasks, toast } from "./helpers.js";
import { badge, btn, copyCmd, drawTask, dur, holdBtn, left, onNode, pageHead, restoreTab, screenTools, stopBtn, whereLink } from "./screentools.js";
import { pageRedraw, pageRoot, streamLog, streamText } from "./runningtabs.js";
import { instanceActionParts, menuSep, progSlot } from "./views.js";
import { chainLine, lifeBadge, menu } from "./hardware.js";
import { hubBack, hubComputers, hubSide, originIco, sico } from "./machines.js";
import { ARCHIVE_RE, INSTALLER_OS, INSTALLER_RE, iwhere, machinePage } from "./startinput.js";
import { handoffKey, jobDots, startGo, startNow, jobGroups, jobsTable, originLabel, runDur, sequenceLine, stateCell, testsText } from "./start.js";
import { nodeDot } from "./settings.js";
import { licenceNoteHtml } from "./licences.js";
import { labNote, labSeen } from "./labactivity.js";
import { route, routeLeft, routeNow } from "./routing.js";
import { portsPane } from "./ports.js";
import { hwPane, netPane, pageRfb, setPageRfb, toolsPane } from "./workbench.js";
import { sizeTxt } from "./disks.js";
import { clipMenu, termButtons, termCopy, termKeys, termPaste } from "./clipboard.js";

// ---- Activity: jobs and runs in an IDE's layout (as Machines and Runs) -----------------------
// The sidebar (#hubside): Live at the top (what runs now, what just ended, what failed lately),
// then the groups (jobGroups), newest first under day headings; older ones when asked
// (?before=). The main area: Live, a group's jobs and runs, or one job or run (viewJob,
// viewRun), with the sidebar kept, its place in the list too. Narrow windows: the list is the
// page (#/jobs), and what's picked replaces it, with ← Activity back.
//
//   #/jobs           Live (narrow: the list)      #/jobs/g/<group>   a group
//   #/jobs/live      Live                         #/job/<id>, #/run/<id>   one of them
const ACT_PAGE = 200;
const ACT_RECENT_S = 600;      // finished: on Live this long
const ACT_FAILED_S = 3600;     // failed: on Live this long
export const actv = { base: null, jobs: new Map(), runs: new Map(), more: { jobs: true, runs: true }, at: 0, groups: [], sel: "", recipes: [] };
const ACT_ACTIVE = ["running", "queued"];

async function actFetch(kind, before) {
  const q = `?limit=${ACT_PAGE}${before != null ? `&before=${before}` : ""}`;
  return api(`/${kind}${q}`);
}
// A page into what's known. The newest page again: what's in its span and not in it is gone.
function actMerge(kind, list, newest) {
  const m = actv[kind];
  const full = list.length >= ACT_PAGE;
  if (newest) {
    const from = full ? Math.min(...list.map((x) => x.created)) : -Infinity;
    const ids = new Set(list.map((x) => x.id));
    for (const [id, x] of m) if (x.created >= from && !ids.has(id)) m.delete(id);
  }
  let added = 0;
  for (const x of list) { if (!m.has(x.id)) added++; m.set(x.id, x); }
  return { full, added };
}
// The newest jobs and runs (again only when `force`d, or after a few seconds).
// Activity across the lab ("All", the default with nodes): every computer's recent jobs and
// runs, each marked with its computer (x.where); its history further back is a computer's own
// (the sidebar's computer row). One computer: its history, page by page.
export const actAllOn = () => !state.where && (state.nodes || []).length > 0 && (() => { try { return localStorage.getItem("wjtest.actAll") !== "0"; } catch (_) { return true; } })();
async function actLoadAll(force) {
  if (actv.base !== "*") {
    Object.assign(actv, { base: "*", jobs: new Map(), runs: new Map(), more: { jobs: false, runs: false }, at: 0, groups: [], recipes: [] });
  }
  if (!force && actv.at && Date.now() - actv.at < 3000) return;
  const comps = hubComputers().filter((w) => labSeen.per[w] !== null);
  const got = await Promise.all(comps.map((w) => Promise.all([
    api(`/jobs?limit=${ACT_PAGE}`, { where: w }).catch(() => []), api(`/runs?limit=${ACT_PAGE}`, { where: w }).catch(() => [])])
    .then(([jobs, runs]) => ({ w, jobs, runs }))));
  const recipes = await api("/recipes", { where: "" }).catch(() => null);
  if (actv.base !== "*") return;
  const jobs = new Map(), runs = new Map();
  for (const { w, jobs: js, runs: rs } of got) {
    js.forEach((j) => jobs.set(j.id, { ...j, where: w }));
    rs.forEach((r) => runs.set(r.id, { ...r, where: w }));
  }
  Object.assign(actv, { jobs, runs, at: Date.now(), ...(recipes ? { recipes } : {}) });
}
export async function actLoad(force = false) {
  if (actAllOn()) return actLoadAll(force);
  if (actv.base !== state.base) {
    Object.assign(actv, { base: state.base, jobs: new Map(), runs: new Map(), more: { jobs: true, runs: true }, at: 0, groups: [],
      recipes: [] });
  }
  if (!force && actv.at && Date.now() - actv.at < 3000) return;
  const base = state.base;
  // Recipes are this computer's (Start's), whichever computer's history this is.
  const [jobs, runs, recipes] = await Promise.all([actFetch("jobs"), actFetch("runs"), api("/recipes", { where: "" }).catch(() => null)]);
  if (base !== actv.base) return;           // another computer was picked meanwhile
  if (recipes) actv.recipes = recipes;
  const first = !actv.at;
  for (const [k, l] of [["jobs", jobs], ["runs", runs]]) {
    const { full } = actMerge(k, l, true);
    if (first) actv.more[k] = full;
  }
  actv.at = Date.now();
}
const actOldest = (kind) => Math.min(...[...actv[kind].values()].map((x) => x.created), Infinity);
// Before this the history isn't complete yet (one of the lists has older pages to come):
// shown from here on, so a group isn't missing its runs or its jobs.
const actHorizon = () => Math.max(-Infinity, ...["jobs", "runs"].filter((k) => actv.more[k]).map(actOldest));
async function actOlder() {
  // The list whose loaded part ends soonest is the one holding the history back.
  const k = ["jobs", "runs"].filter((x) => actv.more[x]).sort((a, b) => actOldest(b) - actOldest(a))[0];
  if (!k) return;
  const list = await actFetch(k, actOldest(k));
  const { full, added } = actMerge(k, list, false);
  // The start of it.
  if (!full || !added) actv.more[k] = false;
}
// The jobs and runs as the groups' items: a run wjtestd started is a job too; the run shows,
// not its job (unless no run came of it).
function actItems() {
  const runs = [...actv.runs.values()];
  const started = new Set(runs.map((x) => x.job).filter(Boolean));
  const h = actHorizon();
  return [...[...actv.jobs.values()].filter((j) => !started.has(j.id)),
    ...runs.map((x) => ({ ...x, run: true, title: `${x.name} on ${x.target?.name || ""}`, target: x.target?.name || "",
      sequence: x.job ? actv.jobs.get(x.job)?.sequence : undefined,
      refs: x.target?.name ? [x.target.name] : [], command: x.command || "" }))].filter((x) => x.created >= h);
}
// A group by its id; one whose first job is now in an older one (loaded since): by that job.
function actFind(gid) {
  const id = gid.slice(gid.lastIndexOf("|") + 1);
  return actv.groups.find((g) => g.id === gid) || actv.groups.find((g) => g.jobs.some((j) => j.id === id));
}
// The group a job or a run is in (a run's job: its run's).
const actGroupOf = (id) => actv.groups.find((g) => g.jobs.some((j) => j.id === id || j.job === id));
// A group's name, as the list shows it: its project, else where it came from.
const actName = (g) => g.project || originLabel(g.origin);
export const actHm = (t) => new Date(t * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
function actDay(t) {
  const d = new Date(t * 1000);
  const today = new Date();
  today.setHours(0, 0, 0, 0);
  const days = Math.round((today - new Date(d.getFullYear(), d.getMonth(), d.getDate())) / 86400000);
  if (days === 0) return "Today";
  if (days === 1) return "Yesterday";
  return d.toLocaleDateString([], { weekday: "short", month: "short", day: "numeric",
    ...(d.getFullYear() !== today.getFullYear() ? { year: "numeric" } : {}) });
}
const actSpan = (g) => `${actHm(g.first)}${g.last - g.first > 60 ? `–${actHm(g.last)}` : ""}`;
const actLink = (g) => link(`jobs/g/${encodeURIComponent(g.id)}`);

// What's on Live: running and queued, failed lately, finished just now.
function actLive(items) {
  const now = Date.now() / 1000;
  const end = (j) => j.ended || j.started || j.created;
  return {
    active: items.filter((j) => ACT_ACTIVE.includes(j.state)).sort((a, b) => b.created - a.created),
    failed: items.filter((j) => j.state === "failed" && now - end(j) < ACT_FAILED_S).sort((a, b) => end(b) - end(a)),
    done: items.filter((j) => !ACT_ACTIVE.includes(j.state) && j.state !== "failed" && now - end(j) < ACT_RECENT_S)
      .sort((a, b) => end(b) - end(a)),
  };
}

// A group in the list, as a mail client's: what it was (its project, else where it came from)
// and when; the command typed and its results. Where from and on which machines: its tooltip.
function actGroupItem(g, on) {
  const newest = g.jobs[g.jobs.length - 1];
  const what = g.sequence ? sequenceLine(g) : g.commands[0] || newest.title || "";
  const name = g.sequence ? `${g.project ? `${g.project}: ` : ""}${g.sequence.name}` : g.project || originLabel(g.origin);
  const tip = [g.commands.join("\n") || what, `${originLabel(g.origin)} · ${actSpan(g)}`, g.refs.join(", ")].filter(Boolean).join("\n");
  return `<a class="actitem${on ? " on" : ""}" href="${actLink(g)}" title="${esc(tip)}">
    <div class="actline"><span class="actorig" title="${esc(originLabel(g.origin))}">${sico(originIco(g.origin))}</span><span class="actname${g.project ? "" : " plain"}">${esc(name)}</span><span class="spacer"></span><span class="acttime">${actHm(g.last)}</span></div>
    <div class="actline"><span class="actcmd">${esc(what)}${g.commands.length > 1 ? ` <span class="actmore">+${g.commands.length - 1}</span>` : ""}</span><span class="spacer"></span>${jobDots(g.jobs)}</div></a>`;
}

function actSideHtml() {
  const live = actLive(actItems());
  let days = "";
  let day = "";
  for (const g of actv.groups) {
    const d = actDay(g.jobs[g.jobs.length - 1].created);
    if (d !== day) { days += `<div class="actday">${esc(d)}</div>`; day = d; }
    days += actGroupItem(g, actv.sel === g.id);
  }
  const more = actv.more.jobs || actv.more.runs;
  const h = actHorizon();
  const all = actAllOn();
  const comps = hubComputers();
  const chip = (w, label, on) => `<a class="actwchip${on ? " on" : ""}" data-actall="${w === "*" ? "1" : "0"}" href="${w === "*" ? "#/jobs" : whereLink(w, "jobs")}"
      title="${w === "*" ? "Every computer's recent activity" : `${esc(w || "this computer")}: its history`}">${w === "*" ? "" : nodeDot(w)}${esc(label)}</a>`;
  const whereRow = comps.length > 1 ? `<div class="actwhere">${chip("*", "All", all)}${comps.map((w) => chip(w, w || "this computer", !all && w === state.where)).join("")}</div>` : "";
  return `<div class="actside" data-side="activity" data-owner="${esc(actv.base)}">
    <div class="actsticky"><div class="acthead">Activity</div>${whereRow}
      <a class="actlive${actv.sel === "live" ? " on" : ""}" href="${link("jobs/live")}"><span class="actpulse${live.active.length ? " on" : ""}"></span>Live
        <span class="spacer"></span>${live.active.length ? `<span class="badge run jcount" title="running or queued">${live.active.length}</span>` : ""}${live.failed.length ? `<span class="badge bad jcount" title="failed in the last hour">${live.failed.length}</span>` : ""}</a></div>
    <div class="actgroups">${days || '<div class="muted actnone">Nothing yet.</div>'}</div>
    <div class="actfoot">${all ? "" : more ? `<button data-actolder="1" title="Load the history before ${esc(new Date(h * 1000).toLocaleString())}">Load older</button>`
      : actv.groups.length ? '<span class="muted">The start of the history</span>' : ""}</div></div>`;
}
// The sidebar drawn (again), its place in the list kept; a fresh one shows what's picked.
function actDrawSide() {
  const side = document.getElementById("hubside");
  const el = side.querySelector(":scope > .actside");
  const same = el?.dataset.side === "activity" && el.dataset.owner === actv.base && !side.hidden;
  const scroll = side.scrollTop;
  side.innerHTML = actSideHtml();
  hubSide("activity");
  side.hidden = false;
  if (same) side.scrollTop = scroll;
  else side.querySelector(".actitem.on")?.scrollIntoView({ block: "center" });
}
// The sidebar for a page of Activity: loaded, grouped, `sel` (live, a group's id, "") marked.
async function actSide(force = false) {
  const me = routeNow();
  await actLoad(force);
  if (routeLeft(me)) return;
  actv.groups = jobGroups(actItems());
  actDrawSide();
}
// Kept current from the node's events (refreshSoon): the sidebar, then the page's own part.
function actLiveRefresh(draw) {
  state.refresh = async () => {
    try { await actSide(true); } catch (_) { return; }
    await draw();
  };
}
// Activity's list beside a page: `sel` marked (new, live, recipes, a group's id), or by default
// the group of the job or run `id` (its list not loaded: the page anyway).
async function actPick(id, sel = undefined) {
  const me = routeNow();
  try {
    await actLoad();
    if (routeLeft(me)) return;
    actv.groups = jobGroups(actItems());
    actv.sel = sel !== undefined ? sel : (id && actGroupOf(id)?.id) || "";
    actDrawSide();
  } catch (_) { /* the page without it */ }
}
const actBackHtml = () => `<a class="back actback" href="${link("jobs")}">← Activity</a>`;
// A job's or a run's way back: its group (on a narrow window, the list).
function actBack(id) {
  const g = actGroupOf(id);
  return g ? `<a class="back" href="${actLink(g)}">← ${esc(actName(g))} <span class="muted">· ${esc(actDay(g.first))} ${actSpan(g)}</span></a>`
    : `<a class="back" href="${link("jobs")}">← Activity</a>`;
}

export async function viewActivity(sub, arg) {
  actv.missing = false;
  actv.sel = sub === "g" ? arg : "live";
  await actSide();
  if (sub === "g") return actGroupView(arg);
  return actLiveView();
}

// Recipes: saved runs (wjtest run --save, Save recipe under the form), as a list: each one's
// form (its name), Run as it is, Delete.
async function actLiveView() {
  const me = routeNow();
  const draw = async () => {
    const all = actAllOn();
    const st = await api(all ? "/status?lab=1" : "/status", all ? { local: true } : {}).catch(() => null);
    if (routeLeft(me)) return;
    if (all) labNote(st);
    const live = actLive(actItems());
    const panel = (title, rows, empty, cls = "") => `<section class="panel actpanel ${cls}"><h3>${title}</h3>
      ${rows.length ? `<div class="scroll">${jobsTable(rows)}</div>` : `<p class="muted actempty">${empty}</p>`}</section>`;
    // Tests on this computer's machines (wjtest check holds one): not jobs of their own.
    // In "All": every computer's tests (the lab's), each marked with its computer.
    const tested = [...(st?.tests || []).map((t) => (all ? { ...t, where: "" } : t)),
      ...(all ? (st?.lab || []).filter((r) => r.kind === "node").flatMap((r) => (r.tests || []).map((t) => ({ ...t, where: r.name }))) : [])];
    const tests = tested.map((t) => {
      const page = ["qemu", "physical", undefined].includes(t.kind) && t.ref.includes("/") ? machinePage(t.ref, t.where ?? state.where) : "";
      return `<tr><td class="st"><span class="badge run">testing</span></td>
        <td>${iwhere(t)}${page ? `<a href="${page}"><strong>${esc(t.ref)}</strong></a>` : `<strong>${esc(t.ref)}</strong>`}${t.label ? ` <span class="muted">· ${esc(t.label)}</span>` : ""}
          ${progSlot(t.ref, t.progress != null || t.status ? { progress: t.progress, status: t.status } : null)}</td>
        <td class="muted tm">${t.user ? esc(t.user) : ""}</td><td class="muted tm">${t.since ? `since ${actHm(t.since)}` : ""}</td>
        <td class="acts">${page && t.kind !== "physical" ? btn("Watch", { href: page, title: "Its tab in Running: its screen, console and a terminal" }) : ""}</td></tr>`;
    }).join("");
    // A terminal's builds and long commands: no jobs of wjtestd's either.
    const termRows = (x, where) => [...(x?.builds || []).filter((b) => b.layer), ...(x?.activity || [])].map((b) => ({ ...b, where }));
    const term = [...termRows(st, all ? "" : undefined),
      ...(all ? (st?.lab || []).filter((r) => r.kind === "node").flatMap((r) => termRows(r.items, r.name)) : [])];
    const terms = term.map((b) => `<tr><td class="st"><span class="badge run">${b.layer ? "building" : "running"}</span></td>
        <td>${iwhere(b)}<strong>${esc(b.ref || b.label)}</strong>${b.layer ? ` <span class="muted">· ${esc(b.label)}</span>` : ""}
          ${b.ref ? progSlot(b.ref, b.progress != null || b.status ? { progress: b.progress, status: b.status } : null) : ""}</td>
        <td class="muted tm">${b.user ? esc(b.user) : ""}</td><td class="muted tm">${b.since ? `since ${actHm(b.since)}` : ""}</td></tr>`).join("");
    const machines = st ? [st.leases?.length ? `${st.leases.length} leased` : "", st.queued?.length ? `${st.queued.length} waiting for a machine` : "",
      st.running?.length ? `${st.running.length} running` : ""].filter(Boolean).join(" · ") : "";
    $main.innerHTML = `${actBackHtml()}${pageHead("Live", { small: all ? "every computer" : onNode(), acts: btn("Start…", { href: link("start"), title: "Test something: build and test a repository, open it in a VM…" }),
        info: "What runs now, what failed in the last hour and what finished in the last few minutes. The groups in the sidebar keep the whole history." })}
      ${tests ? `<section class="panel actpanel"><h3>Testing now</h3><div class="scroll"><table class="jtable"><tbody>${tests}</tbody></table></div></section>` : ""}
      ${terms ? `<section class="panel actpanel"><h3>In a terminal</h3><div class="scroll"><table class="jtable"><tbody>${terms}</tbody></table></div></section>` : ""}
      ${panel(`Running and queued${live.active.length ? ` <span class="badge run jcount">${live.active.length}</span>` : ""}`, live.active, "Nothing running.")}
      ${live.failed.length ? panel(`Failed in the last hour <span class="badge bad jcount">${live.failed.length}</span>`, live.failed, "", "actfailed") : ""}
      ${panel("Finished in the last 10 minutes", live.done, "Nothing finished lately.")}
      ${st ? `<p class="muted actmachines">Machines: ${machines || "none in use"} · <a href="${link("")}">Machines › Dashboard</a></p>` : ""}`;
  };
  await draw();
  actLiveRefresh(draw);
  // What's recent ages out (and running times go on) without an event to say so.
  state.timers.push(setInterval(() => { if (!document.hidden && !menuOpen()) draw(); }, 15000));
}

function actGroupView(gid) {
  const draw = () => {
    const g = actFind(gid);
    actv.missing = !g;
    if (!g) {
      $main.innerHTML = `${actBackHtml()}<div class="panel empty">This group isn't in the history loaded${actv.more.jobs || actv.more.runs
        ? ": <em>Load older</em> at the end of the list may bring it" : " (gone: its jobs were deleted)"}. <a href="${link("jobs")}">Live</a></div>`;
      return;
    }
    if (g.id !== actv.sel) { actv.sel = g.id; actDrawSide(); }
    const day = actDay(g.first);
    const fact = (k, v) => (v ? `<dt>${k}</dt><dd>${v}</dd>` : "");
    const busy = g.jobs.filter((j) => ACT_ACTIVE.includes(j.state)).length;
    $main.innerHTML = `${actBackHtml()}${pageHead(esc(actName(g)), { small: onNode(), acts: btn("Start…", { href: link("start"), title: "Test something: build and test a repository, open it in a VM…" }),
        sub: `<span class="row" style="gap:8px">${jobDots(g.jobs)}<span>${g.sequence ? `${esc(g.sequence.name)}, ${g.sequence.of} runs in order: ${esc(sequenceLine(g))} · ` : ""}${jobCount(g.jobs)} · ${esc(day)} ${actSpan(g)}${busy ? " · under way" : ""}</span></span>` })}
      <div class="panel actfacts"><dl class="facts">
        ${fact("Started from", `${esc(originLabel(g.origin))}${!g.origin || /^(ui|cli)(:|$)/.test(g.origin) ? "" : ` <span class="muted">· ${esc(g.origin)}</span>`}`)}
        ${fact("By", [...new Set(g.jobs.map((j) => j.agent ? `${j.user || ""}\u0000${j.agent}` : j.user).filter(Boolean))].map((w) => {
          const [u, a] = w.split("\u0000");
          return a ? `${esc(u)} (<a href="${link(`agents/${encodeURIComponent(a)}`)}" title="What this agent did">${esc(a)}</a>)` : esc(u);
        }).join(", "))}
        ${fact("Project", g.project ? esc(g.project) : "")}
        ${fact(g.commands.length > 1 ? "Commands" : "Command", g.commands.map((c) => `<code>${esc(c)}</code>`).join("<br>"))}
        ${fact("Machines", g.refs.map(esc).join(", "))}
      </dl></div>
      <section class="panel actpanel"><h3>${g.sequence ? 'Its runs <span class="muted">(in order)</span>' : 'Jobs and runs <span class="muted">(newest first)</span>'}</h3>
        <div class="scroll">${jobsTable(g.sequence ? [...g.jobs].sort((a, b) => (a.sequence?.n || 0) - (b.sequence?.n || 0)) : [...g.jobs].reverse())}</div></section>`;
  };
  draw();
  actLiveRefresh(draw);
}

const jobCount = (items) => {
  const runs = items.filter((x) => x.run).length;
  const jobs = items.length - runs;
  return [runs ? `${runs} run${runs === 1 ? "" : "s"}` : "", jobs ? `${jobs} job${jobs === 1 ? "" : "s"}` : ""].filter(Boolean).join(", ");
};

// A log as tall as the window has room for below its top (the page scrolled to the top), so
// its end is on screen; 240 px at least, the page scrolling when there's less. Fitted again
// as the window or anything above it changes size.
function fitLog(pre) {
  const fit = () => {
    if (!pre.isConnected) return;
    const top = pre.getBoundingClientRect().top + window.scrollY;
    pre.style.maxHeight = `${Math.max(240, Math.floor(window.innerHeight - top - 32))}px`;
  };
  const ro = new ResizeObserver(fit);
  for (let el = pre; el && el !== $main; el = el.parentElement)
    for (let sib = el.previousElementSibling; sib; sib = sib.previousElementSibling) ro.observe(sib);
  window.addEventListener("resize", fit);
  state.cleanup.push(() => { ro.disconnect(); window.removeEventListener("resize", fit); });
  fit();
}

// An Android device a run tried its app on, left running: its page, and the edit-and-try loop
// (Rebuild & reinstall: the build again from the source as it is, installed over it). On every
// run page of its set: the build's too, where Rebuild & reinstall lands.
function keptDevice(r, active) {
  const ref = String(r.kept.ref || ""), i = ref.indexOf("host/"), node = i > 0 ? ref.slice(0, i - 1) : "", serial = ref.slice(i + 5);
  const page = `#/${node ? `@${encodeURIComponent(node)}/` : ""}running/device/${encodeURIComponent(serial)}`;
  return `<div class="panel" style="margin-top:12px"><div class="row"><strong>Kept open</strong>
      <span>${esc(r.kept.device)} <code>${esc(ref)}</code> · <a href="${page}">its screen</a></span><div class="spacer"></div>
      ${active ? "" : btn("Rebuild & reinstall", { runrebuild: r.id, title: "Build it again from the source as it is now, install it over the app on this device, start it" }, "primary")}
      ${holdBtn("Stop the device", { rundiscard: r.id, title: "Stops the device; what's on it goes." })}</div></div>`;
}

// A run: what ran where, from which source, its tests and artifacts,
// what it kept, and its log (live while it runs).
export async function viewRun(id) {
  let [r] = await Promise.all([api(`/runs/${id}`), actPick(id)]);
  const setRows = async () => {
    if (!r.set || r.set === r.id) return "";
    const set = await api(`/runs?set=${encodeURIComponent(r.set)}`).catch(() => []);
    const dev = r.kept ? null : set.find((x) => x.id !== r.id && x.kept?.device);
    const busy = set.some((x) => ["running", "queued"].includes(x.state));
    return (dev ? keptDevice(dev, busy) : "") + (set.length > 1 ? runSet(set, r.id) : "");
  };
  $main.innerHTML = `<div id="runhead">${runHead(r)}</div><div id="runtry"></div><div id="runset">${await setRows()}</div>
    <div class="logwrap"><div class="loghead">Log</div><div id="firsterr"></div><pre class="log" id="log"></pre></div>`;
  const pre = document.getElementById("log");
  fitLog(pre);
  const watchErr = setInterval(() => firstError(pre, r), 1500);
  state.cleanup.push(() => clearInterval(watchErr));
  streamText(`${API}${state.base}/runs/${encodeURIComponent(id)}/log?follow=1`, pre).then(() => firstError(pre, r));
  const tryEl = document.getElementById("runtry");
  drawTry(tryEl, r);
  tryEl.addEventListener("click", (ev) => startTry(ev, r));
  actLiveRefresh(async () => {
    try {
      r = await api(`/runs/${id}`);
      redraw(document.getElementById("runhead"), runHead(r));
      drawTry(tryEl, r);
      redraw(document.getElementById("runset"), await setRows());
    } catch (_) { /* deleted */ }
  });
}

// ---- Try it: what a finished run made, on a fresh VM, started, its screen handed over ----

// The artifact to try: the one [install] names for the run's system, else its first installer
// for that system, else an archive (Windows: a .zip).
const globRe = (g) => new RegExp(`(^|/)${g.split("*").map((x) => x.replace(/[.+^${}()|[\]\\?]/g, "\\$&")).join("[^/]*")}$`, "i");
const extOf = (p) => ((p.match(/\.([A-Za-z0-9]+)$/) || [])[1] || "").toLowerCase();
function tryArtifact(r) {
  const os = r.target?.os || "", arts = r.artifacts || [];
  const inst = (r.options?.install || {})[os];
  const pat = inst && typeof inst === "object" ? inst.file : inst;
  if (pat && !pat.includes("{")) { const a = arts.find((x) => globRe(pat).test(x.path)); if (a) return a; }
  return arts.find((a) => INSTALLER_RE.test(a.path) && INSTALLER_OS[extOf(a.path)] === os && !/\.flatpakref$/i.test(a.path))
    || arts.find((a) => ARCHIVE_RE.test(a.path) && (os !== "windows" || /\.zip$/i.test(a.path))) || null;
}
// A fresh VM for it: the machine the run was on (a container's: the VM of the same name),
// else this computer's first built one of that system.
let tryVms = null;
async function tryMachine(r) {
  tryVms ||= api("/targets", { quiet: true }).then((t) => (t.vms || []).filter((v) => !v.physical && !v.plain && v.image)).catch(() => []);
  const vms = await tryVms, t = r.target || {};
  return (vms.find((v) => v.guest === t.name && v.os === t.os) || vms.find((v) => v.os === t.os))?.guest || "";
}
async function drawTry(el, r) {
  const a = r.state === "done" && r.dir && !state.where ? tryArtifact(r) : null;
  if (!a) { redraw(el, ""); return; }
  const m = await tryMachine(r);
  const path = `${r.dir}/artifacts/${a.path}`, name = a.path.split("/").pop();
  const app = (() => { const x = r.options?.try?.app; const v = x && typeof x === "object" ? x[r.target?.os] : x; return v ? String(v).split(/[/\\]/).pop() : ""; })();
  const how = `${esc(name)} ${INSTALLER_RE.test(name) ? "installed" : "unpacked"} on a fresh ${m ? `<strong>${esc(m)}</strong>` : ""} VM, ${app ? `<code>${esc(app)}</code>` : "its program"} started, then its screen is handed over for interactive use`;
  const html = `<section class="panel trypanel">${sico("install")}
    <div class="trytext"><strong>Try it</strong><div class="muted">${m ? how : `${esc(name)}: no built ${esc(r.target?.os || "")} VM here to try it on: pick or make one`}</div></div>
    <span class="spacer"></span>
    <a class="linkish" href="${link(`start/path/${encodeURIComponent(path)}`)}" title="Start with it: another machine, or another way">${m ? "another machine…" : ""}</a>
    ${m ? `<button type="button" class="primary" data-trystart="${esc(m)}" data-trypath="${esc(path)}">Run it on ${esc(m)}</button>`
      : btn("Pick a machine…", { href: link(`start/path/${encodeURIComponent(path)}`) }, "primary")}</section>`;
  redraw(el, html);
}
async function startTry(ev, r) {
  const b = ev.target.closest("[data-trystart]");
  if (!b || b.disabled) return;
  b.disabled = true;
  b.textContent = "Starting…";
  try {
    const res = await startNow({ action: "run", path: b.dataset.trypath, on: [b.dataset.trystart] }, "screen");
    startGo([{ w: "", r: res }], "run");
  } catch (e) {
    toast(e.message, true);
    b.disabled = false;
    b.textContent = `Run it on ${b.dataset.trystart}`;
  }
}

// A live part of a page drawn again: not when nothing changed (a selection, a hover stay), and
// what's open stays open (a <details data-keep="name">, the artifacts list).
function redraw(el, html) {
  if (!el || el.dataset.html === html) return;
  const open = new Set([...el.querySelectorAll("details[data-keep]")].filter((d) => d.open).map((d) => d.dataset.keep));
  const shut = new Set([...el.querySelectorAll("details[data-keep]")].filter((d) => !d.open).map((d) => d.dataset.keep));
  el.innerHTML = html;
  el.dataset.html = html;
  for (const d of el.querySelectorAll("details[data-keep]")) {
    if (open.has(d.dataset.keep)) d.open = true;
    else if (shut.has(d.dataset.keep)) d.open = false;
  }
}

// The targets of one `wjtest run` side by side.
function runSet(set, current) {
  set.sort((a, b) => (a.target?.name || "").localeCompare(b.target?.name || ""));
  return `<div class="panel scroll" style="margin-top:12px"><table class="runset"><thead><tr><th>Same run, ${set.length} targets</th><th>State</th><th>Tests</th><th>Time</th><th>Failed</th></tr></thead><tbody>
    ${set.map((x) => `<tr class="${x.id === current ? "sel" : ""}"><td><a href="${link(`run/${esc(x.id)}`)}">${esc(x.target?.name || x.id)}</a></td>
      <td>${stateCell(x)}</td>
      <td>${x.tests ? testsText(x.tests) : '<span class="muted">-</span>'}</td>
      <td class="muted">${runDur((x.ended || Date.now() / 1000) - (x.started || x.created))}</td>
      <td>${(x.failures || []).slice(0, 3).map((f) => `<code>${esc(f)}</code>`).join(" ")}${(x.failures || []).length > 3 ? ` <span class="muted">+${x.failures.length - 3}</span>` : ""}</td></tr>`).join("")}
    </tbody></table></div>`;
}

// A failed run's first error line, above the log: click to scroll there.
// Whether there *was* an error comes from the run's state / exit code, never the log;
// the patterns only pick which line to point at. The shouty tokens (FAILED, ERROR)
// stay case-sensitive so a summary like "0 tests failed" isn't the line picked.
const ERROR_LINE_I = /(^|\s)(error|fatal)(\[\w+\])?:|CMake Error|undefined reference|make(\[\d+\])?: \*\*\*|^Traceback \(most recent/i;
const ERROR_LINE_CS = /\bFAILED\b|\*\*\*Failed|npm ERR!|^\s*✗|\bERROR\b|\b[1-9]\d* tests? failed out of/;
const ERROR_LINE = { test: (l) => ERROR_LINE_I.test(l) || ERROR_LINE_CS.test(l) };
function firstError(pre, run) {
  const box = document.getElementById("firsterr");
  if (!box || box.dataset.found || run?.state !== "failed") return;
  const lines = pre.textContent.split("\n");
  const i = lines.findIndex((l) => ERROR_LINE.test(l) && !l.startsWith("-- "));
  const exit = run.rc != null ? `exit ${run.rc}` : "failed";
  box.dataset.found = "1";
  box.innerHTML = licenceNoteHtml(pre.textContent) + (i < 0
    ? `<button class="firsterr" title="scroll to the end of the log">Failed (${esc(exit)}): no error line recognised; see the end of the log</button>`
    : `<button class="firsterr" title="scroll the log to it">Failed (${esc(exit)}), first error at line ${i + 1}: <code>${esc(lines[i].trim().slice(0, 200))}</code></button>`);
  box.querySelector("button.firsterr").addEventListener("click", () => {
    pre.scrollTop = i < 0 ? pre.scrollHeight : Math.max(0, (i / Math.max(1, lines.length)) * pre.scrollHeight - 60);
  });
}

// An artifact's buttons: an installer tried, an archive unpacked, in a fresh VM (Start, with
// this computer's own runs: Start takes a path here); and any of them downloaded.
function artifactActs(r, a) {
  const start = (label, title) => btn(label, { href: link(`start/path/${encodeURIComponent(`${r.dir}/artifacts/${a.path}`)}`), title });
  const here = r.dir && !state.where;
  const open = !here ? ""
    : INSTALLER_RE.test(a.path) ? start("Try it on a machine…", "Start with it: install it in a fresh VM and try it, or install and check it")
    : ARCHIVE_RE.test(a.path) ? start("Open in a VM…", "Start with it: unpacked in a fresh VM (or a container), a terminal or its file browser in the folder")
    : "";
  // An APK: on an Android device, picked on Start (startapk.js): any computer's, or a VM's.
  const apk = here && /\.apk$/i.test(a.path) ? start("Try it on a device…", "Start with it: installed on an Android device (this computer's, a node's, or in a fresh VM) and opened, or checked") : "";
  const url = `${API}${state.base}/runs/${encodeURIComponent(r.id)}/artifacts/${a.path.split("/").map(encodeURIComponent).join("/")}`;
  return `${apk}${open}<a class="btn" href="${esc(url)}" download="${esc(a.path.split("/").pop())}" title="Download ${esc(a.path)} (${sizeTxt(a.bytes)})">Download</a>`;
}

export function runHead(r) {
  const active = ["running", "queued"].includes(r.state);
  const src = r.source || {};
  const t = r.target || {};
  const secs = (r.ended || Date.now() / 1000) - (r.started || r.created);
  const where = src.url ? `${esc(src.url)}${src.ref ? ` @ ${esc(src.ref)}` : ""}` : src.path ? `<code>${esc(src.path)}</code>` : esc(src.name || "-");
  const commit = src.commit ? ` · <code>${esc(src.commit)}</code>${src.branch ? ` (${esc(src.branch)})` : ""}${src.dirty ? ' <span class="badge warn" title="uncommitted changes went in">+ changes</span>' : ""}` : "";
  const on = `${esc(t.kind || "")} <strong>${esc(t.name || "")}</strong>${t.image ? ` · <code>${esc(t.image)}</code>` : ""}${t.layer ? ` · layer <code>${esc(t.layer)}</code>` : ""}${t.ref && t.ref !== t.name ? ` · ${esc(t.ref)}` : ""}`;
  const phases = Object.entries(r.phases || {}).map(([k, v]) => `${esc(k)} ${runDur(v)}`).join(", ");
  const kdev = r.kept?.device ? keptDevice(r, active) : "";
  const kept = kdev || (r.kept ? `<div class="panel" style="margin-top:12px"><div class="row"><strong>Kept for a look</strong>
      <span>${r.kept.kind === "container" ? `container <code>${esc(r.kept.name)}</code>${r.kept.expires ? ` <span class="muted">until ${new Date(r.kept.expires * 1000).toLocaleString()}</span>` : ""}`
      : `VM <code>${esc(r.kept.ref)}</code>`}</span><div class="spacer"></div>
      ${holdBtn("Discard", { rundiscard: r.id, title: "Deletes it and what's in it." })}</div></div>` : "");
  const fails = (r.failures || []).length ? `<div class="panel" style="margin-top:12px"><strong>${r.failures.length} failed test${r.failures.length === 1 ? "" : "s"}</strong>
      <ul class="runfails">${r.failures.map((f) => `<li><code>${esc(f)}</code></li>`).join("")}</ul></div>` : "";
  // What the run kept: open from the start (a run's result), each file with what it can do.
  const n = (r.artifacts || []).length;
  const total = (r.artifacts || []).reduce((t, a) => t + (a.bytes || 0), 0);
  const arts = n ? `<details class="panel artpanel" data-keep="artifacts" open><summary class="arthead">${sico("package")}<strong>Artifacts</strong>
        <span class="badge">${n}</span><span class="muted">${sizeTxt(total)}</span></summary>
      <ul class="artlist">${r.artifacts.map((a) => {
        const slash = a.path.lastIndexOf("/");
        const ico = INSTALLER_RE.test(a.path) ? "install" : ARCHIVE_RE.test(a.path) ? "package" : "file";
        return `<li class="artrow">${sico(ico)}<span class="artname" title="${esc(a.path)}">${slash > 0 ? `<span class="muted">${esc(a.path.slice(0, slash + 1))}</span>` : ""}${esc(a.path.slice(slash + 1))}</span>
          <span class="artsize muted">${sizeTxt(a.bytes)}</span><span class="artacts">${artifactActs(r, a)}</span></li>`;
      }).join("")}</ul>
      <div class="artwhere muted">in <code>${esc(r.dir || "")}/artifacts</code></div></details>` : "";
  const again = !active && r.source?.kind === "git"
    ? btn("Run again", { runagain: r.id, title: "Same source, same commit" }, "primary") + (r.source?.ref ? btn(`Run latest ${r.source.ref}`, { runagain: r.id, latest: "1" }) : "")
    : "";
  const copies = [!active && r.source?.kind === "dir" ? copyCmd("Copy run-again command", `wjtest runs again ${r.id}`) : "",
    ...(r.kept && !kdev ? r.kept.kind === "container"
      ? [copyCmd("Copy shell command", `wjtest shell ${r.id}`), copyCmd("Copy commit command", `wjtest runs commit ${r.id}`)]
      : [copyCmd("Copy SSH command", `wjtest ssh ${r.kept.ref}`)] : [])].filter(Boolean);
  // Its report (wjtest-report.html, and the PDF when one was made), in a tab of its own.
  const files = `${API}${state.base}/runs/${encodeURIComponent(r.id)}/files`;
  const report = !active && r.report ? btn("Report", { openurl: `${files}/wjtest-report.html`, title: "wjtest's report of this run" }, again ? "" : "primary")
    + (r.report.pdf ? btn("PDF", { openurl: `${files}/wjtest-report.pdf`, title: "The report as one PDF file" }) : "") : "";
  const acts = active ? stopBtn(r, { runstop: r.id })
    : report + again + menu([r.options ? btn("Edit and run again", { href: link(`start/edit/${r.id}`) }) : "",
      ...(copies.length ? [menuSep, ...copies] : []), menuSep, holdBtn("Delete run", { act: `DELETE /runs/${r.id}`, label: `delete ${r.id}`, after: link("jobs"), confirm: `Delete the record and log of ${r.id}? Its directory (${r.dir || "-"}) stays.` })]);
  const fact = (k, v) => (v ? `<dt>${k}</dt><dd>${v}</dd>` : "");
  return `${actBack(r.id)}
    ${pageHead(`${esc(r.name || r.id)}`, { small: `on ${esc(t.name || "")}`, acts,
      sub: `<span class="row" style="gap:8px">${stateCell(r)}${r.tests ? `<span>${testsText(r.tests)}</span>` : ""}<span>${runDur(secs)}</span>${active && r.status ? `<span>${esc(r.status)}</span>` : ""}</span>` })}
    <div class="panel"><dl class="facts">
      ${fact("Command", `<code class="runcmd">${esc((r.argv || [])[0] || "")}</code>`)}
      ${fact("Target", on)}
      ${fact("Built on", chainLine(t.chain))}
      ${fact("Source", where + commit)}
      ${fact("Started", `${new Date(r.created * 1000).toLocaleString()}${phases ? ` <span class="muted">· ${phases}</span>` : ""}`)}
      ${fact("By", `${esc(r.user || "")} <span class="muted">· ${esc(originLabel(r.origin))} · ${esc(r.id)}</span>`)}
      ${fact("Results", r.dir ? `<code>${esc(r.dir)}</code>` : "")}
      ${fact("Secrets", (r.secrets || []).length ? `${r.secrets.map(esc).join(", ")} <span class="muted">(masked)</span>` : "")}
    </dl></div>${fails}${kept}${arts}`;
}

// A job, beside Activity's list (its group marked): its log, followed; its state kept current.
export async function viewJob(jid) {
  const [j] = await Promise.all([api(`/jobs/${jid}`), actPick(jid)]);
  // A machine's build that waits for a person (installed by hand: its install VM up): its
  // install screen, where it's set up; the log alone can't do that.
  let installOf = "";
  const checkInstall = async (j) => {
    const m = (j.refs || [])[0];
    if (j.state !== "running" || !m || !["create", "update"].includes((j.argv || [])[1])) { installOf = ""; return; }
    try { installOf = (await api(`/images/${encodeURIComponent(m)}/install`)).installing ? m : ""; } catch (_) { installOf = ""; }
  };
  await checkInstall(j);
  const head = (j) => `${actBack(j.id)}
    ${installOf ? `<div class="panel row" style="gap:10px;margin-bottom:12px">${badge("input needed", "warn")}
      <span>${esc(installOf)} is set up by hand: its screen and the steps are on its install screen.</span>
      ${btn("Open its install screen", { href: link(`install/${encodeURIComponent(installOf)}`) }, "primary")}</div>` : ""}
    ${pageHead(esc(j.title), { acts: stopBtn(j, { cancel: j.id }),
      sub: `<span class="row" style="gap:8px">${stateCell(j)}<span>${esc(j.user)} · ${new Date(j.created * 1000).toLocaleString()} · ${esc(j.id)}</span></span>` })}`;
  $main.innerHTML = `<div id="jobhead">${head(j)}</div><div id="licnote"></div>
    <div class="logwrap"><div class="loghead">Log</div><pre class="log" id="log"></pre></div>`;
  fitLog(document.getElementById("log"));
  const pre = document.getElementById("log");
  // One that stopped for a licence: Review licence… above its log.
  streamLog(jid, pre).then(() => { const n = document.getElementById("licnote"); if (n) n.innerHTML = licenceNoteHtml(pre.textContent); });
  // A run wjtestd started (New run, Run again, a recipe): its run's page once the run is
  // recorded (the first target's; it lists the others).
  const toRun = () => {
    const r = [...actv.runs.values()].filter((x) => x.job === jid).sort((a, b) => a.created - b.created)[0];
    if (r && location.hash === link(`job/${jid}`)) location.replace(link(`run/${r.id}`));
    return !!r;
  };
  if (toRun()) return;
  actLiveRefresh(async () => {
    if (toRun()) return;
    try { const j2 = await api(`/jobs/${jid}`); await checkInstall(j2); document.getElementById("jobhead").innerHTML = head(j2); } catch (_) { /* deleted */ }
  });
}

// The serial console of an instance: its boot messages, kernel and login prompt (all the
// guest prints there); followed while the page is open.
async function followConsole(guest, inst, pre) {
  const r = await fetch(`${API}${state.base}/instances/${guest}/${inst}/console?follow=1`, { credentials: "same-origin", headers: authHeaders() });
  if (!r.ok) { pre.textContent = await r.text(); return; }
  const reader = r.body.getReader();
  const dec = new TextDecoder();
  let cancelled = false;
  state.cleanup.push(() => { cancelled = true; reader.cancel(); });
  pre.textContent = "";
  while (!cancelled) {
    let chunk;
    try { chunk = await reader.read(); } catch (_) { break; }   // cut off (the page left, the stream ended badly)
    const { value, done } = chunk;
    if (done) break;
    const atEnd = pre.scrollTop + pre.clientHeight >= pre.scrollHeight - 20;
    // Without the terminal's control sequences (colours, cursor moves, titles).
    pre.textContent += dec.decode(value, { stream: true }).replace(/\x1b\][^\x07\x1b]*(\x07|\x1b\\)/g, "")
      .replace(/\x1b\[[0-9;?]*[ -\/]*[@-~]/g, "").replace(/\x1b[@-_]/g, "").replace(/[\x00-\x08\x0b-\x1f\x7f]/g, "");
    if (pre.textContent.length > 200000) pre.textContent = pre.textContent.slice(-150000);
    if (atEnd) pre.scrollTop = pre.scrollHeight;
  }
  if (!pre.textContent) pre.innerHTML = '<span class="muted">nothing on the console yet</span>';
}

export const loaded = {};
export function loadScript(src) {
  loaded[src] ??= new Promise((ok, bad) => {
    const el = document.createElement("script");
    el.src = src;
    el.onload = ok;
    el.onerror = () => bad(new Error(`could not load ${src}`));
    document.head.appendChild(el);
  });
  return loaded[src];
}

// A shell in the guest (xterm.js over the daemon's terminal WebSocket: SSH with a pty), in
// `el`; onStatus hears connected/closed. Returns {close, focus}.
// cwd: a terminal that starts in that folder (Start's project folder).
const terminal = (guest, inst, el, onStatus, cwd = "", keep = null) =>
  terminalAt(`/instances/${guest}/${inst}/terminal${cwd ? `?cwd=${encodeURIComponent(cwd)}` : ""}`, el, onStatus, "", keep);
// A terminal on any of the daemon's terminal WebSockets (a VM's SSH, a container's exec, the
// computer's own shell). typeText: typed in once it's up (not Enter: whoever looks presses it).
// keep: {id, told(x)}: one that outlives the page (daemon/terminals.py), a new one without an id;
// told hears what it is ({session}), {pinned}, {gone} and {ended}. From a wjtest that keeps none,
// a plain one. Returns {close, focus, type(text), copy, paste, claim, pin(on), end}.
export async function terminalAt(path, el, onStatus, typeText = "", keep = null) {
  const { base, cleanup } = state;             // this page's (another may be showing after a wait)
  if (!document.querySelector('link[href$="xterm.css"]')) {
    const css = document.createElement("link");
    css.rel = "stylesheet";
    css.href = "/ui/vendor/xterm/xterm.css";
    document.head.appendChild(css);
  }
  await loadScript("/ui/vendor/xterm/xterm.js");
  await loadScript("/ui/vendor/xterm/addon-fit.js");
  const theme = document.documentElement.dataset.theme;
  const dark = theme === "dark" || (theme !== "light" && matchMedia("(prefers-color-scheme: dark)").matches);
  const term = new window.Terminal({ fontFamily: "ui-monospace, SFMono-Regular, Menlo, Consolas, monospace", fontSize: 13,
    cursorBlink: true, theme: dark ? { background: "#0e1116" } : { background: "#ffffff", foreground: "#1d2330", cursor: "#1d2330", selectionBackground: "#c7d7f5" } });
  el.style.background = dark ? "#0e1116" : "#ffffff";
  const fit = new window.FitAddon.FitAddon();
  term.loadAddon(fit);
  term.open(el);
  termKeys(term);
  const enc = new TextEncoder();
  // kept: wjtestd keeps it. active: its size and keyboard are this view's (else another's, of
  // the size it said). quiet: its earlier output is being drawn, whose questions were answered then.
  let ws = null, kept = false, active = true, quiet = false, over = false, tries = 0;
  const send = (x) => { if (ws?.readyState === 1) ws.send(typeof x === "string" ? enc.encode(x) : x instanceof Uint8Array ? x : JSON.stringify(x)); };
  // Only while it is shown: a hidden tab has no size to fit.
  const resize = () => {
    if (!el.offsetWidth || quiet) return;
    let d;
    try { d = fit.proposeDimensions(); } catch (_) { return; }
    if (!d || !d.cols || !d.rows) return;
    if (active) fit.fit();
    send({ resize: [d.cols, d.rows] });
  };
  const claim = () => {
    if (active || !kept) return;
    active = true;
    el.classList.remove("others");
    send({ active: true });
    resize();
  };
  const typeIn = (text) => { if (text) { claim(); send(text); } };
  const heard = (x) => {
    if (x.session) {
      kept = true;
      quiet = true;
      tries = 0;
      keep.id = x.session.id;
      term.reset();
      term.resize(...x.session.size);
    } else if (x.live) {
      term.write("", () => { quiet = false; resize(); });
    } else if (x.size) {
      active = x.active;
      el.classList.toggle("others", !active);
      if (!active) term.resize(...x.size);
    } else if (x.gone || x.ended) over = true;
    keep.told(x);
  };
  const connect = async () => {
    let url;
    const at = keep ? `${path}${path.includes("?") ? "&" : "?"}session=${encodeURIComponent(keep.id || "new")}` : path;
    try { url = await wsUrl(`${base}${at}`); } catch (_) { gone(); return; }
    if (over) return;
    ws = new WebSocket(url);
    ws.binaryType = "arraybuffer";
    // A shell prints its prompt first: what's typed comes after it.
    ws.onopen = () => {
      onStatus("connected");
      if (!keep?.id) resize();
      if (!keep) term.focus();
      if (typeText) { const t = typeText; typeText = ""; setTimeout(() => typeIn(t), 700); }
    };
    ws.onmessage = (m) => {
      if (typeof m.data !== "string") term.write(new Uint8Array(m.data));
      else if (keep) heard(JSON.parse(m.data));
      else term.write(m.data);
    };
    ws.onclose = gone;
  };
  // The connection went, not the terminal: a few tries to reach it again.
  const gone = () => {
    if (kept && !over && tries < 6) { onStatus(""); tries += 1; setTimeout(() => { if (!over) connect(); }, 1000 * tries); return; }
    over = true;
    onStatus("closed");
    term.write("\r\n[closed]\r\n");
  };
  term.onData((data) => { if (!quiet) send(data); });
  term.onBinary((data) => { if (!quiet) send(Uint8Array.from(data, (c) => c.charCodeAt(0))); });
  ["keydown", "pointerdown", "paste"].forEach((t) => el.addEventListener(t, claim, true));
  const ro = new ResizeObserver(resize);
  ro.observe(el);
  const close = () => { over = true; ro.disconnect(); if (ws) { ws.onclose = null; ws.close(); } term.dispose(); };
  // Not connected (yet, or again): it's ended as soon as a connection is there.
  const end = async () => {
    if (!keep || over) return;
    let w = ws;
    ws = null;
    over = true;
    if (!w || w.readyState > 1) {
      if (!keep.id) return;
      try { w = new WebSocket(await wsUrl(`${base}${path}${path.includes("?") ? "&" : "?"}session=${encodeURIComponent(keep.id)}`)); } catch (_) { return; }
    }
    const bye = () => { w.send(JSON.stringify({ end: true })); w.close(); };
    w.onmessage = w.onclose = null;
    if (w.readyState === 1) bye(); else w.onopen = bye;
  };
  cleanup.push(close);
  await connect();
  return { close, claim, end, focus: () => { resize(); term.focus(); }, type: (text) => { typeIn(text); term.focus(); },
    copy: () => termCopy(term), paste: () => { claim(); return termPaste(term); },
    pin: (on) => send({ pin: on }) };
}

// How the screen is shown: a word in the bar, the sentence in its tooltip and the Info tab.
export function viewNote(short, long) {
  const n = document.getElementById("viewnote");
  if (n) { n.textContent = short; n.title = long; }
  const l = document.getElementById("viewlong");
  if (l) l.textContent = long;
}

// The VM's bar (name, facts, buttons) goes above the screen or beside it, whichever leaves
// the screen (16:10) bigger in the space there is; it is measured, not guessed, as the bar's
// height above depends on how its buttons wrap.
const SIDE_W = 250;
export function layoutStage() {
  const stage = document.getElementById("istage");
  const bar = document.getElementById("ibar");
  if (!stage || !document.body.classList.contains("fill") || getComputedStyle(stage).display !== "flex") return;
  if (document.body.classList.contains("lay-tabs")) { stage.classList.remove("side"); return; }
  const W = stage.clientWidth - 32, H = stage.clientHeight;
  const side = stage.classList.contains("side");
  // The bar's height when above: measured while it is, else what it was then.
  if (!side) state.topBarH = bar.offsetHeight + 10;
  const top = Math.min(W, (H - (state.topBarH || 90)) * 1.6);
  const beside = Math.min(W - SIDE_W - 16, H * 1.6);
  const want = beside > top * 1.03;
  if (want !== side) {
    stage.classList.toggle("side", want);
    if (!want) state.topBarH = bar.offsetHeight + 10;
  }
}
export function wireStage() {
  state.topBarH = 0;
  const stage = document.getElementById("istage");
  const ro = new ResizeObserver(() => requestAnimationFrame(layoutStage));
  ro.observe(stage);
  state.cleanup.push(() => ro.disconnect());
  layoutStage();
}

// The bar between the screen and the tabs: drag it to give the tabs more or less height
// (remembered in this browser).
export function wireDragbar() {
  const bar = document.getElementById("dragbar");
  const tabs = document.getElementById("tabs");
  const set = (h) => {
    h = Math.max(90, Math.min(h, window.innerHeight - 220));
    tabs.style.flexBasis = `${h}px`;
    return h;
  };
  try { const h = Number(localStorage.getItem("wjtest.tabsHeight")); if (h) set(h); } catch (_) { /* no storage */ }
  bar.addEventListener("pointerdown", (ev) => {
    ev.preventDefault();
    bar.setPointerCapture(ev.pointerId);
    const y0 = ev.clientY, h0 = tabs.getBoundingClientRect().height;
    document.body.classList.add("dragging");
    const move = (e) => set(h0 + (y0 - e.clientY));
    const up = () => {
      bar.removeEventListener("pointermove", move);
      document.body.classList.remove("dragging");
      try { localStorage.setItem("wjtest.tabsHeight", String(Math.round(tabs.getBoundingClientRect().height))); } catch (_) { /* no storage */ }
    };
    bar.addEventListener("pointermove", move);
    bar.addEventListener("pointerup", up, { once: true });
    bar.addEventListener("pointercancel", up, { once: true });
  });
}

// The VM page's tabs. Terminals are numbered; each is its own SSH session, ended with its ×.
export let terms = new Map();               // the page's (a Running tab's: swapped with it, ctxEnter)
export function showTab(name) {
  const page = document.getElementById("tabs")?.dataset.memo;
  if (page) instTabs.set(page, name);     // a VM or container page: kept across its redraws
  document.querySelectorAll("#tabbar .tab[data-tab]").forEach((t) => t.classList.toggle("on", t.dataset.tab === name));
  document.querySelectorAll("#tabpanes .pane").forEach((p) => { p.hidden = p.dataset.pane !== name; });
  const clip = document.getElementById("termclip");
  if (clip) clip.hidden = !/^term\d/.test(name);
  terms.get(name)?.focus();
}
const PIN = '<svg viewBox="0 0 16 16"><path d="M5.5 2h5M6.3 2v4.2L4 9h8L9.7 6.2V2M8 9v5"/></svg>';
// openTerm(el, onStatus, cwd, keep): a terminal in el (a VM's, a container's). list: the API path of
// its pinned ones. They outlive the page: its own come back when it's loaded again (this browser
// tab remembers them), pinned ones show in every view. Returns what looks for those again.
export function wireTabs(openTerm, list = "") {
  terms = new Map();
  if (state.ctx) state.ctx.terms = terms;
  const mine = terms, tabs = new Map();        // a terminal's tab: name -> {id, n, pinned, cwd, st}
  let n = 0, left = false;
  const bar = document.getElementById("tabbar"), panes = document.getElementById("tabpanes");
  const memo = document.getElementById("tabs")?.dataset.memo, stored = `wjtest.terms:${state.base}:${memo}`;
  const tabOf = (name) => bar.querySelector(`[data-tab="${name}"]`);
  const save = () => {
    if (!list || left) return;
    const on = tabs.get(bar.querySelector(".tab.on")?.dataset.tab)?.id;
    const all = [...tabs.values()].filter((k) => k.id && !k.over).map(({ id, n: no, pinned, cwd }) => ({ id, n: no, pinned, cwd }));
    try { if (all.length) sessionStorage.setItem(stored, JSON.stringify({ all, on })); else sessionStorage.removeItem(stored); } catch (_) { /* no storage */ }
  };
  const draw = (name) => {
    const k = tabs.get(name), t = tabOf(name);
    if (!t) return;
    t.innerHTML = `<span class="dot ${k.st}"></span>Terminal${k.n ? ` ${k.n}` : ""}${k.cwd ? ` <span class="muted">${esc(k.cwd)}</span>` : ""}
      ${k.id && !k.over ? `<button type="button" class="tpin" data-pin="${name}" aria-pressed="${!!k.pinned}" title="${k.pinned
        ? "Pinned: stays without this page, in every view" : "Pin: keep it without this page, and show it in every view"}">${PIN}</button>` : ""}
      ${k.pinned && !k.over ? holdBtn("×", { close: name, title: "Ends this terminal in every view." }) : `<button type="button" class="x" data-close="${name}" title="close">×</button>`}`;
  };
  const drop = (name) => {
    mine.get(name)?.close();
    mine.delete(name);
    tabs.delete(name);
    tabOf(name)?.remove();
    panes.querySelector(`[data-pane="${name}"]`)?.remove();
    if (!bar.querySelector(".tab.on")) showTab([...mine.keys()].pop() || "console");
    save();
  };
  bar.querySelector(".spacer")?.insertAdjacentHTML("afterend", `<span id="termclip" hidden>${termButtons("tab")}</span>`);
  bar.addEventListener("click", async (ev) => {
    const clip = ev.target.closest("[data-termclip]");
    if (clip) { await mine.get(bar.querySelector(".tab.on")?.dataset.tab)?.[clip.dataset.termclip](); return; }
    const x = ev.target.closest("[data-close]");
    if (x) { mine.get(x.dataset.close)?.end(); drop(x.dataset.close); return; }
    const p = ev.target.closest("[data-pin]");
    if (p) { mine.get(p.dataset.pin)?.pin(!tabs.get(p.dataset.pin).pinned); return; }
    const t = ev.target.closest("[data-tab]");
    if (t) { showTab(t.dataset.tab); mine.get(t.dataset.tab)?.claim(); save(); return; }
    if (ev.target.closest("#addterm")) await newTerm();
  });
  bar.addEventListener("keydown", (ev) => {
    if (ev.target.matches("div.tab") && (ev.key === "Enter" || ev.key === " ")) { ev.preventDefault(); showTab(ev.target.dataset.tab); }
  });
  // A terminal tab; cwd: one that starts in that folder (Start's handover). was: one wjtestd keeps.
  async function newTerm(cwd = "", was = null) {
    if (!bar.querySelector("#addterm")) return;
    n += 1;
    const name = `term${n}`;
    const k = { id: "", n: list ? 0 : n, pinned: false, cwd, st: "", over: false, ...was };
    tabs.set(name, k);
    bar.querySelector("#addterm").insertAdjacentHTML("beforebegin",
      `<div class="tab" role="tab" tabindex="0" data-tab="${name}"${k.cwd ? ` title="${esc(k.cwd)}"` : ""}></div>`);
    panes.insertAdjacentHTML("beforeend", `<div class="pane" data-pane="${name}" hidden><div class="term"></div></div>`);
    draw(name);
    if (!was) showTab(name);
    k.told = (x) => {
      if (x.gone || (x.ended && x.by)) { if (mine.has(name)) drop(name); else k.over = "gone"; return; }
      if (x.session) Object.assign(k, { n: x.session.n, pinned: x.session.pinned, cwd: x.session.cwd });
      else if ("pinned" in x) k.pinned = x.pinned;
      else if (x.ended) k.over = true;
      else return;
      draw(name);
      save();
    };
    const t2 = await openTerm(panes.querySelector(`[data-pane="${name}"] .term`), (st) => {
      k.st = st;
      const dot = tabOf(name)?.querySelector(".dot");
      if (dot) dot.className = `dot ${st}`;
      if (st && !k.id && !k.n) setTimeout(() => { if (!k.n) { k.n = n; draw(name); } }, 1500);   // a wjtest that keeps none
    }, k.cwd, list ? k : null);
    if (!tabs.has(name)) { t2.end(); t2.close(); return; }        // closed meanwhile
    mine.set(name, t2);
    if (k.over === "gone") { drop(name); return; }
    if (tabOf(name)?.classList.contains("on")) t2.focus();
  }
  state.addTerm = newTerm;
  if (!list) return () => {};
  let was = null, on = "";
  try { was = JSON.parse(sessionStorage.getItem(stored) || "null"); } catch (_) { /* no storage */ }
  for (const s of was?.all || []) {
    newTerm("", s);
    if (s.id === was.on) on = `term${n}`;
  }
  if (on || /^term\d/.test(instTabs.get(memo) || "")) instTabs.set(memo, on || "console");
  addEventListener("pagehide", save);
  state.cleanup.push(() => { save(); left = true; removeEventListener("pagehide", save); });
  const where = state.where;
  const look = async () => {
    const all = await api(list, { where, quiet: true }).catch(() => []);       // a wjtest that keeps none
    if (left) return;
    all.filter((s) => ![...tabs.values()].some((k) => k.id === s.id)).forEach((s) => newTerm("", s));
  };
  look();
  return look;
}

// A VM page's heading and its panel of facts and buttons: redrawn on events without touching
// the screen, console and terminal next to them.
function instHead(i) {
  const lease = i.lease;
  const facts = [lifeBadge(i), i.on ? `on ${esc(i.on)}` : "", lease ? `${esc(lease.user)}${lease.kept ? "" : ` · ${esc(left(lease))}`}` : "",
    i.running && i.uptime_s != null ? `up ${dur(i.uptime_s)}` : "",
    i.joined?.up ? `<span title="${esc(i.joined.ip)}${i.joined.faults ? ` · ${esc(i.joined.faults)}` : ""}">${esc(i.joined.name)} on the network ${esc(i.joined.network)}</span>`
      : i.joined ? `<span title="Its next start is without it, unless it is up again">the network ${esc(i.joined.network)} is not up</span>` : ""].filter(Boolean);
  return `<h2 style="margin:0">${state.where ? esc(state.where) + "/" : ""}${esc(i.ref)}</h2>${i.running ? badge("running", "live") : badge("stopped", "")}
      ${i.hold ? badge(`${i.hold.label} · ${i.hold.user}`, "run") : ""}<span class="muted">${facts.join(" · ")}</span>${progSlot(i.ref, i.progress)}
      ${i.chain && i.chain.length ? `<div class="chainrow" title="What this VM's disk stands on">${chainLine(i.chain)}</div>` : ""}`;
}
// On its own page: the actions without Watch (this is it).
const instPanel = (i) => {
  const { main, danger, more } = instanceActionParts(i);
  const ref = `${state.where ? `${state.where}/` : ""}${i.ref}`;
  return [...main.filter((b) => !b.includes(">Watch<")), ...more].join("")
    + menu([copyCmd("Copy SSH command", `wjtest ssh ${ref}`), copyCmd("Copy check command", `wjtest check ${ref}`), ...(danger.length ? [menuSep, ...danger] : [])]);
};

export async function viewInstance(guest, inst) {
  const redraw = pageRedraw(), root = pageRoot();
  const i = await api(`/instances/${guest}/${inst}`);
  let lookTerms = () => {};
  state.refresh = async () => {
    let j;
    try { j = await api(`/instances/${guest}/${inst}`); } catch (e) { return; }
    if (!j.running && !j.disk && !j.lease && i.disk) {
      // Discarded: nothing left to show.
      document.getElementById("ihead").innerHTML = `<h2 style="margin:0">${esc(j.ref)}</h2> ${badge("gone", "warn")}
        <span class="muted">discarded; <a href="${hubBack()}">back to the machines</a></span>`;
      document.getElementById("ipanel").innerHTML = '<span class="muted">This VM no longer exists.</span>';
      return;
    }
    if (j.running !== i.running || j.input !== i.input) { redraw(); return; }   // the screen comes or goes
    // Start's setup job began (what it brings in): drawn again to follow it.
    if ((j.lease?.info?.setup_job || "") !== (i.lease?.info?.setup_job || "")) { redraw(); return; }
    document.getElementById("ihead").innerHTML = instHead(j);
    document.getElementById("ipanel").innerHTML = instPanel(j);
    lookTerms();
    layoutStage();
  };
  // For whoever may use its terminal; a VM on another computer: its ports open on this one,
  // whatever wjtest that one has.
  const ports = (i.ports ?? !!state.where) && i.input;
  // The screen first and as big as fits; below it, tabs: the serial console, the output of
  // what was started here, and any number of terminals.
  root.innerHTML = `
    <div class="istage" id="istage">
      <div class="ibar" id="ibar"><div class="ibarstart"><a class="back" href="${hubBack()}" style="margin:0">← Machines</a><div class="laysw" id="layoutsw"></div><div class="laysw" id="scrtools"></div></div>
        <div class="row" id="ihead">${instHead(i)}</div>
        <span class="muted viewnote" id="viewnote"></span>
        <div class="spacer"></div><div class="row lact" id="ipanel">${instPanel(i)}</div></div>
      <div class="viewbox"><div class="viewer big" id="viewer"><span class="muted">${i.running ? "connecting…" : "not running"}</span></div></div>
    </div>
    <div class="dragbar" id="dragbar" title="drag to resize"></div>
    <div class="tabs" id="tabs" data-memo="vm:${esc(i.ref)}">
      <div class="tabbar" id="tabbar">
        <button class="tab on" data-tab="console">Console</button><button class="tab" data-tab="output">Output<span class="tmark"></span></button><button class="tab" data-tab="hardware">Hardware</button><button class="tab" data-tab="tools">Tools<span class="tdot" title="wjtest tools"></span></button>${i.netwatch ? '<button class="tab" data-tab="network">Network<span class="tdot" title="Network activity"></span></button>' : ""}${ports ? '<button class="tab" data-tab="ports">Ports<span class="tdot" title="No port open"></span></button>' : ""}
        ${i.running && i.input ? '<button class="tab add" id="addterm" title="a shell in the guest, as tester (SSH)">+ Terminal</button>' : ""}
        <div class="spacer"></div><button class="tab" data-tab="info">Info</button>
      </div>
      <div class="tabpanes" id="tabpanes">
        <div class="pane" data-pane="console"><pre class="log console" id="console"><span class="muted">${i.disk ? "…" : "not started yet"}</span></pre></div>
        <div class="pane opane" data-pane="output" hidden><div class="otask" id="otask" data-ref="${esc(i.ref)}" hidden></div>
          <pre class="log" id="log"></pre></div>
        <div class="pane info" data-pane="hardware" hidden><div id="ihw"><span class="muted">…</span></div></div>
        <div class="pane info" data-pane="tools" hidden><div id="itools"><span class="muted">…</span></div></div>
        ${i.netwatch ? '<div class="pane info" data-pane="network" hidden><div id="inet"><span class="muted">…</span></div></div>' : ""}
        ${ports ? '<div class="pane info" data-pane="ports" hidden><div id="iports"><span class="muted">…</span></div></div>' : ""}
        <div class="pane info" data-pane="info" hidden><p class="muted" id="viewlong"></p></div>
      </div>
    </div>`;
  // The page fills the window: the screen takes what the bar and the tabs leave.
  document.body.classList.add("fill");
  if (i.disk) followConsole(guest, inst, document.getElementById("console"));
  hwPane(i, document.getElementById("ihw"));
  toolsPane(i, document.getElementById("itools"));
  if (i.netwatch) netPane(i, document.getElementById("inet"));
  if (ports) portsPane(`/instances/${encodeURIComponent(guest)}/${encodeURIComponent(inst)}`, "VM", document.getElementById("iports"));
  lookTerms = wireTabs((el, cb, cwd, keep) => terminal(guest, inst, el, cb, cwd, keep), i.input ? `/instances/${guest}/${inst}/terminals` : "");
  // Redrawn (the VM stopped or started): the tab it was on, and its task if one is under way or
  // just ended (one that ended over 10 minutes ago is let go).
  const task = pageTasks.get(i.ref);
  if (task?.end && Date.now() - task.end.at > 600000) pageTasks.delete(i.ref);
  restoreTab(`vm:${i.ref}`);
  if (pageTasks.get(i.ref)) drawTask(pageTasks.get(i.ref));
  startHandover(i);
  wireDragbar();
  wireStage();
  if (!i.running) { layoutCtl(`vm:${i.ref}`, null); return; }
  const viewer = document.getElementById("viewer");
  let stopScreen = null;
  const start = async () => {
    if (i.vnc) {
      const { default: RFB } = await import("/ui/vendor/novnc/core/rfb.js");
      viewer.innerHTML = "";
      const rfb = new RFB(viewer, await wsUrl(`${state.base}/instances/${guest}/${inst}/vnc`), { wsProtocols: ["binary"] });
      vncColours(rfb, viewer);
      rfb.scaleViewport = true;
      rfb.resizeSession = false;
      // The node decides (and drops a viewer's input anyway): the holder, or whoever they pair with.
      rfb.viewOnly = !i.input;
      let gone = false;      // closed by the other end (the VM stopped): nothing to disconnect after
      rfb.addEventListener("disconnect", () => { gone = true; if (pageRfb === rfb) setPageRfb(null); if (stopScreen) viewNote("disconnected", "the screen's connection ended"); });
      setPageRfb(rfb);         // the Tools tab types its command into it
      if (rfb.viewOnly) viewNote("view only", "watching: the keyboard and mouse go to the guest only for its lease's holder");
      else viewNote("live", "live: the keyboard and mouse go to the guest");
      stopScreen = () => { if (pageRfb === rfb) setPageRfb(null); if (!gone) rfb.disconnect(); };
    } else {
      const img = new Image();
      viewer.innerHTML = "";
      viewer.appendChild(img);
      const load = () => { ticketed(`${API}${state.base}/instances/${guest}/${inst}/screenshot?t=${Date.now()}`).then((u) => { img.src = u; }, () => {}); };
      load();
      const timer = setInterval(load, 3000);
      viewNote("screenshots", "screenshots every 3 s: this VM has its own window on this desktop");
      stopScreen = () => clearInterval(timer);
    }
  };
  // Hidden (tabs only): disconnected, and connected again when it's shown.
  const clip = { input: i.input, path: `/instances/${encodeURIComponent(guest)}/${encodeURIComponent(inst)}`, what: "VM" };
  const stop = () => { const f = stopScreen; stopScreen = null; f?.(); viewNote("screen hidden", "the screen is hidden and disconnected: the layout buttons show it again"); };
  // Its own window and full screen: a VNC screen's (one in a window on this desktop has those already).
  if (!i.vnc) { clipMenu(document.getElementById("scrtools"), clip); layoutCtl(`vm:${i.ref}`, { start, stop }); return; }
  const st = screenTools({ path: `screenpop/vm/${encodeURIComponent(guest)}/${encodeURIComponent(inst)}`, viewer,
    bar: document.getElementById("scrtools"), clip: { ...clip, rfb: () => pageRfb }, note: (t) => viewNote(t, "the screen shows in a browser window of its own; it comes back here when that window closes") });
  layoutCtl(`vm:${i.ref}`, st.wrap({ start, stop }));
}

// Start's handover: a VM started from Start, by this tab. While it boots, its
// console; once what Start brings in is under way (its setup job), its output in Output; when
// that's done, a terminal in the project's folder (or the screen, as asked). Once.
function startHandover(i) {
  let ho = null;
  try { ho = JSON.parse(sessionStorage.getItem(handoffKey(i.ref)) || "null"); } catch (_) { /* no storage */ }
  if (!ho) return;
  if (Date.now() - (ho.at || 0) > 2 * 3600 * 1000) { sessionStorage.removeItem(handoffKey(i.ref)); return; }
  const sj = i.lease?.info?.setup_job;
  const addTerm = state.addTerm;          // this page's (a Running tab may be hidden by then)
  if (!i.running || !sj) {
    viewNote("starting", i.running ? "started: bringing it in next" : "starting the VM: it opens when it's ready");
    return;                              // drawn again when it runs, and when the setup job starts
  }
  streamLog(sj, document.getElementById("log"));
  let busy = false;
  const check = async () => {
    if (busy) return;
    busy = true;
    try {
      const j = await api(`/jobs/${sj}`).catch(() => null);
      if (!j || ["queued", "running"].includes(j.state)) return;
      clearInterval(timer);
      sessionStorage.removeItem(handoffKey(i.ref));
      if (j.state !== "done") { toast(`${i.ref}: ${j.title}: ${j.state} (its Output tab says why)`, true); return; }
      toast(`${i.ref} is ready`);
      if (ho.show === "terminal" && ho.dir) await addTerm?.(ho.dir);
    } finally { busy = false; }
  };
  const timer = setInterval(check, 1500);
  state.timers.push(timer);
  check();
}

// Start's handover on a container's page: once its setup job is done, a terminal in its folder.
export function startHandoverContainer(name) {
  const key = handoffKey(`container:${name}`);
  let ho = null;
  try { ho = JSON.parse(sessionStorage.getItem(key) || "null"); } catch (_) { /* no storage */ }
  if (!ho?.job) return;
  const addTerm = state.addTerm;          // this page's (a Running tab may be hidden by then)
  let busy = false;
  const check = async () => {
    if (busy) return;
    busy = true;
    try {
      const j = await api(`/jobs/${ho.job}`).catch(() => null);
      if (!j || ["queued", "running"].includes(j.state)) return;
      clearInterval(timer);
      sessionStorage.removeItem(key);
      if (j.state !== "done") { toast(`${name}: ${j.title}: ${j.state} (see its job: Activity)`, true); return; }
      toast(`${name} is ready`);
      if (ho.dir) await addTerm?.(ho.dir);
    } finally { busy = false; }
  };
  const timer = setInterval(check, 1500);
  state.timers.push(timer);
  check();
}

// What runs once every module is loaded (ui/app.js calls it, in the modules' order).
export function start() {
  // A row of a jobs table (jobsTable): all of it opens its run or job, not only its name. Not a
  // click on its own links and buttons, or one that ends a selection of its text.
  document.addEventListener("click", (ev) => {
    const tr = ev.target.closest?.("tr[data-href]");
    if (!tr || ev.defaultPrevented || ev.button !== 0 || ev.target.closest("a, button, input, select, textarea, label")) return;
    if (String(window.getSelection?.() || "")) return;
    if (ev.ctrlKey || ev.metaKey) window.open(tr.dataset.href, "_blank");
    else location.hash = tr.dataset.href.replace(/^#/, "");
  });
  document.getElementById("hubside").addEventListener("click", async (ev) => {
    const c = ev.target.closest("[data-actall]");
    if (c) {
      ev.preventDefault();
      try { localStorage.setItem("wjtest.actAll", c.dataset.actall); } catch (_) { /* no storage */ }
      const to = c.getAttribute("href");
      if (location.hash === to) route(); else location.hash = to;
      return;
    }
    const b = ev.target.closest("[data-actolder]");
    if (!b) return;
    b.disabled = true;
    b.textContent = "Loading…";
    try {
      await actOlder();
      actv.groups = jobGroups(actItems());
      actDrawSide();
      if (actv.missing) route();              // the group asked for may be in what came
    } catch (e) { toast(e.message, true); b.disabled = false; b.textContent = "Load older"; }
  });
}

// terms as other modules set it (an import can't be assigned to).
export function setTerms(value) { terms = value; }
