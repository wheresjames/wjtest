// wjtest's web UI: AI agents (agents.py, daemon/api/agents.py). What each agent has running (VMs,
// containers, jobs, kept runs) with a Stop all; what agents ask to be allowed (one click allows
// it for 30 minutes, its menu longer: only here, or the tray, or the user's terminal; never an
// agent itself); what every agent may do ahead of any request, and for how long; and
// each agent: whether it's active now, what it's doing, and its record of the wjtest commands it
// ran, what it was refused, the screens it looked at and the input it sent (#/agents/<agent>).
import { $main, authHeaders, link, state } from "./core.js";
import { api, esc, html, raw, toast } from "./helpers.js";
import { refreshSoon } from "./theme.js";
import { ago, foldBtn, foldOpen, wireFolds } from "./views.js";
import { pageTabs } from "./errors.js";
import { btn, pageHead } from "./screentools.js";

const short = (a) => String(a || "").split(":")[0];
const enc = encodeURIComponent;

// The picture of an entry: fetched with this browser's session (an <img> can't send it).
async function frameUrl(agent, frame) {
  const r = await fetch(`/api/v1/agents/log/${enc(agent)}/${enc(frame)}.png`, { headers: authHeaders() });
  return r.ok ? URL.createObjectURL(await r.blob()) : "";
}

// ---- allowances: what every agent may do, allowed ahead of any request ----------------------------
const PERM_NAMES = { others: "Others' things", change: "Changes", keep: "Kept VMs", screen: "This screen", admin: "Admin" };
const cap = (t) => t.charAt(0).toUpperCase() + t.slice(1);
// Minutes to midnight here (the rest of the day), for one click; at most a day.
const restOfDay = () => { const m = new Date(); m.setHours(24, 0, 0, 0); return Math.max(1, Math.min(1440, Math.round((m - Date.now()) / 60000))); };
const CHOICES = () => [["30 minutes", { minutes: 30 }], ["2 hours", { minutes: 120 }], ["Rest of the day", { minutes: restOfDay() }],
  ["Always", { always: true }]];
const clock = (min) => new Date(Date.now() + min * 60000).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
// The menu's choices: each with when it would end, on the right; Always set apart.
const choiceItems = (attrs) => `<div class="agmhead">Allow every agent for</div>` + CHOICES().map(([l, c]) => {
  const hint = c.always ? "until taken back" : l === "Rest of the day" ? "until midnight" : `until ${clock(c.minutes)}`;
  return `${c.always ? '<div class="agmsep"></div>' : ""}<button role="menuitem" class="agmitem" ${attrs} data-agchoice='${esc(JSON.stringify(c))}'>`
    + `<span>${esc(l)}</span><span class="agmhint">${esc(hint)}</span></button>`;
}).join("");
let warnS = 300;

export function left(until) {
  const s = Math.max(0, Math.round(until - Date.now() / 1000));
  if (s < 60) return "under a minute";
  const h = Math.floor(s / 3600), m = Math.round((s % 3600) / 60);
  return h ? `${h} h${m ? ` ${m} min` : ""}` : `${m} min`;
}

function stateHtml(a) {
  if (a.always) return '<span class="agstate on"><i></i><span>Allowed · <b>always</b></span></span>';
  if (!a.until) return '<span class="agstate"><i></i><span>Not allowed</span></span>';
  const soon = a.until - Date.now() / 1000 <= warnS;
  return `<span class="agstate on${soon ? " soon" : ""}" data-aguntil="${a.until}"><i></i><span>Allowed · <b>${left(a.until)}</b> left</span></span>`;
}

// A button and its menu of how long: on a request (data-agreq) or a permission (data-agperm).
function allowMenu(label, data, cls = "") {
  const attrs = Object.entries(data).map(([k, v]) => `data-${k}="${esc(v)}"`).join(" ");
  return `<div class="menu agallow"><button class="menubtn ${cls}" data-menu="1" aria-haspopup="menu">${esc(label)} <span class="agcaret">▾</span></button>
    <div class="menuitems agmenu" role="menu">${choiceItems(attrs)}</div></div>`;
}

function allowancesHtml(rows, lab) {
  if (!rows?.length) return "";
  const n = rows.filter((a) => a.always || a.until).length;
  return String(html`<section class="panel agallowed">
    <div class="row aghead"><h3>What agents may do</h3>
      <span class="badge ${n ? "ok" : "ro"}">${n ? `${n} allowed` : "only their own things"}</span>
      <div class="spacer"></div>
      <span class="muted asmall">One allowance covers every AI agent on this computer, here and on the nodes it has control of.
        Without one, they ask.</span></div>
    <div class="aglist2">${rows.map((a) => html`<div class="agperm${a.always || a.until ? " is-on" : ""}">
      <div class="agpname"><strong>${PERM_NAMES[a.perm] || a.perm}</strong><code>${a.perm}</code>
        <div class="muted asmall">${cap(a.what)}</div></div>
      ${raw(stateHtml(a))}
      <div class="agpacts">
        ${a.until && !a.always ? raw(btn("+30 min", { agadd: a.perm, title: "30 minutes more" })) : ""}
        ${a.always ? "" : raw(allowMenu(a.until ? "Change" : "Allow", { agperm: a.perm }, a.until ? "" : "primary"))}
        ${a.always || a.until ? raw(btn("Take back", { agtake: a.perm, title: "Agents ask again before they do this" }, "danger")) : ""}
      </div></div>`)}</div>
    <div class="agfoot"><label class="eswitch" title="On: when a computer with control of this one (Settings › Access) sends its AI agents here, they may do what that computer allows, and their requests are asked there. Off: what this computer allows, asked here.">
      <input type="checkbox" role="switch" data-aglab="1"${lab === "own" ? "" : " checked"}><span class="track"></span>Agents from computers with control of this one follow those computers' allowances</label>
      <span class="muted asmall">${lab === "own" ? "Off: they go by what's allowed here, and ask here." : "Their requests are asked on their own computer."}</span></div>
  </section>`);
}

function requestsHtml(reqs) {
  if (!reqs.length) return "";
  return html`<section class="panel agreqs"><h3>Asking to be allowed</h3>
    ${reqs.map((r) => html`<div class="row agreq">
      <span class="badge warn">${r.perm}</span>
      <span><strong>${short(r.agent)}</strong> <span class="muted">${r.agent.split(":")[1] || ""}</span>: ${r.why}
        <span class="muted"> · ${ago(r.t)}</span></span>
      <div class="spacer"></div>
      <div class="split">${raw(btn("Allow for 30 min", { aggrant: r.id, title: `Agents may ${r.what}, for 30 minutes` }, "primary"))}${raw(
        `<div class="menu agallow"><button class="menubtn primary agsplit" data-menu="1" aria-haspopup="menu" title="Allow for longer" aria-label="Allow for longer">▾</button>
        <div class="menuitems agmenu" role="menu">${choiceItems(`data-agreq="${esc(r.id)}"`)}</div></div>`)}</div>
      ${raw(btn("Refuse", { agrefuse: r.id }))}</div>`)}
  </section>`;
}

// What an agent did, one entry of its record: a wjtest command, a refusal, input it sent, a
// picture it took. The command without --json (the MCP tools' way of running it).
const KIND = { command: ["Ran", "agk-cmd"], refused: ["Refused", "agk-no"], input: ["Input", "agk-in"], shot: ["Looked at", "agk-shot"] };
const cmdText = (c) => String(c || "").replace(/^wjtest\s+(--json\s+)?/, "wjtest ");
// When: its time today, else its day and time.
function when(t) {
  const d = new Date(t * 1000), hm = d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  return d.toDateString() === new Date().toDateString() ? hm : `${d.toLocaleDateString([], { month: "short", day: "numeric" })} ${hm}`;
}
function entryHtml(e, agent, pictures = false, day = false) {
  const [label, cls] = KIND[e.kind] || [e.kind, ""];
  const text = e.kind === "command" ? cmdText(e.did) : e.kind === "shot" ? `the screen of ${e.ref}`
    : e.kind === "input" ? `${e.ref}: ${e.did || ""}` : `${e.did || ""}${e.command ? ` (${cmdText(e.command)})` : ""}`;
  return html`<div class="agent-e ${cls}">
    <span class="agk">${label}</span>
    <span class="agt" title="${new Date(e.t * 1000).toLocaleString()}">${day ? new Date(e.t * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }) : when(e.t)}</span>
    <span class="agtxt">${e.kind === "command" ? raw(`<code>${esc(text)}</code>`) : text}${e.n > 1 ? raw(` <span class="badge">${e.n}×</span>`) : ""}${e.project ? raw(` <span class="muted">· ${esc(e.project)}</span>`) : ""}${pictures && e.cwd ? raw(` <span class="muted">· in ${esc(e.cwd)}</span>`) : ""}</span>
    ${pictures && e.frame ? raw(`<img class="agshot" alt="" data-agframe="${esc(e.frame)}" loading="lazy">`) : ""}
  </div>`;
}

// Active now (a request within the last minute and a half), else when it was last seen.
// Active now (a request within the last minute and a half); else whether its program still runs
// (its session is open, or has ended), with when it was last active.
function presence(a) {
  if (a.active) return '<span class="agpres on"><i></i>Active now</span>';
  const seen = a.seen || a.record?.last || 0;
  const state = a.alive === true ? ["open", "Session open", "Its program still runs: it may act again"]
    : a.alive === false ? ["ended", "Session ended", "Its program isn't running any more"] : ["", "", ""];
  const last = seen ? `Last active ${esc(ago(seen))}` : "Not seen";
  return `<span class="agpres ${state[0]}"${state[2] ? ` title="${state[2]}"` : ""}${seen ? ` data-agseen="${seen}" data-agpre="${state[1] ? `${state[1]} · ` : ""}"` : ""}><i></i>${state[1] ? `${state[1]} · ` : ""}${last}</span>`;
}

// Where it runs: the folder its program was started in, the program's pid and since when, the
// terminal its commands come from. Its command line in the tooltip.
function whereHtml(a) {
  const p = a.process;
  const term = String(a.origin || "").replace(/^cli:/, "");
  const parts = [p?.cwd ? `started in <code>${esc(p.cwd)}</code>` : a.cwd ? `in <code>${esc(a.cwd)}</code>` : "",
    p?.pid ? `pid ${p.pid}` : "", p?.started ? `since ${esc(when(p.started))}` : "", term ? `terminal ${esc(term)}` : ""].filter(Boolean);
  return parts.length ? `<div class="agwhere muted asmall"${p?.cmdline ? ` title="${esc(p.cmdline)}"` : ""}>${parts.join(" · ")}</div>` : "";
}

// What it has running, each a link where the UI has a page for it.
function runningItem(x) {
  const href = x.what === "job" ? link(`job/${enc(x.name)}`) : x.what === "kept run" ? link(`run/${enc(x.name)}`)
    : x.what === "VM" ? link(`running/vm/${x.name.split("/").map(enc).join("/")}`) : "";
  return html`<li><span class="badge run">${x.what}</span> ${href ? raw(`<a href="${href}">${esc(x.name)}</a>`) : x.name}</li>`;
}

// The same entry several times in a row (screenshots while waiting): once, with how many.
function folded(es) {
  const out = [];
  for (const e of es) {
    const p = out[out.length - 1];
    if (p && p.kind === e.kind && p.did === e.did && p.ref === e.ref) p.n = (p.n || 1) + 1;
    else out.push({ ...e });
  }
  return out;
}

// What a card shows under its heading: where it runs, what it's doing now, what it has running,
// what it did lately.
function cardBody(a) {
  const recent = folded(a.recent || []);
  const doing = a.active && a.command ? cmdText(a.command) : "";
  // The command's folder, when it isn't the one the program was started in.
  const elsewhere = doing && a.cwd && a.cwd !== a.process?.cwd ? a.cwd : "";
  return html`${raw(whereHtml(a))}
    ${doing ? html`<div class="agnow"><span class="muted">Now</span> <code>${doing}</code>${elsewhere ? raw(` <span class="muted">in</span> <code>${esc(elsewhere)}</code>`) : ""}</div>` : ""}
    <div class="agcols${a.running.length ? "" : " one"}">
      ${a.running.length ? html`<div><div class="agsub">Running</div><ul class="aglist">${a.running.map(runningItem)}</ul></div>` : ""}
      <div><div class="agsub">Lately</div>
        ${recent.length ? html`<div class="agrecent">${recent.map((e) => entryHtml(e, a.agent))}</div>` : raw('<p class="muted asmall">Nothing recorded.</p>')}</div>
    </div>`;
}

// Its project and folder: as its latest request said, else as its newest entries recorded them
// (a daemon restarted since it was last here knows them only from those).
const projectOf = (a) => a.project || (a.recent || []).find((e) => e.project)?.project || "";
const folderOf = (a) => a.process?.cwd || a.cwd || (a.recent || []).find((e) => e.cwd)?.cwd || "";

const allItDid = (a) => (a.record ? btn("All it did", { href: link(`agents/${enc(a.agent)}`), title: "Its commands, refusals, input and the screens it looked at" }) : "");

// A session at work (active now, its program still running, something running, a request waiting):
// a card of its own. The others, one line each.
const live = (a) => a.active || a.alive === true || a.running.length || a.requests;

function agentHtml(a) {
  const [name, session] = [short(a.agent), a.agent.split(":")[1] || ""];
  return html`<section class="panel agcard${a.active ? " is-active" : ""}">
    <div class="row aghead2">
      <strong class="agname">${name}</strong>${session ? raw(`<span class="muted agsess">${esc(session)}</span>`) : ""}
      ${raw(presence(a))}
      ${projectOf(a) ? raw(`<span class="pkchip" title="The project it works in">${esc(projectOf(a))}</span>`) : ""}
      ${a.requests ? raw(`<span class="badge warn">${a.requests} asking</span>`) : ""}
      ${a.running.length ? "" : raw('<span class="muted asmall">· nothing running</span>')}
      <div class="spacer"></div>
      ${raw(allItDid(a))}
      ${a.running.length ? raw(btn("Stop all", { agstop: a.agent, title: "End its VMs, containers, jobs and kept runs" }, "danger")) : ""}</div>
    ${cardBody(a)}
  </section>`;
}

// An earlier session: one line (who, where, when, how much), its card when unfolded.
function lineHtml(a) {
  const [name, session] = [short(a.agent), a.agent.split(":")[1] || ""];
  const open = foldOpen(LINES_KEY, a.agent, 0, false);
  const where = folderOf(a);
  const n = a.record?.commands || 0;
  return html`<div class="agline${open ? "" : " folded"}">
    <div class="row aglhead">${raw(foldBtn(a.agent, open))}
      <strong>${name}</strong>${session ? raw(`<span class="muted agsess">${esc(session)}</span>`) : ""}
      ${raw(presence(a))}
      ${projectOf(a) ? raw(`<span class="pkchip">${esc(projectOf(a))}</span>`) : ""}
      ${where ? raw(`<code class="agwcode" title="Started in">${esc(where)}</code>`) : ""}
      ${n ? raw(`<span class="muted asmall">${n} command${n === 1 ? "" : "s"}</span>`) : ""}
      <div class="spacer"></div>${raw(allItDid(a))}</div>
    <div class="agbody">${cardBody(a)}</div>
  </div>`;
}

// The earlier sessions by the day each was last active, newest first: today's open, older days
// folded (both remembered once opened or closed by hand).
const LINES_KEY = "wjtest.agentlines", DAYS_KEY = "wjtest.agentdays";
function dayLabel(t) {
  const d = new Date(t * 1000), today = new Date();
  const y = new Date(); y.setDate(today.getDate() - 1);
  return d.toDateString() === today.toDateString() ? "Today" : d.toDateString() === y.toDateString() ? "Yesterday"
    : d.toLocaleDateString([], { weekday: "long", month: "short", day: "numeric" });
}
function earlierHtml(agents) {
  if (!agents.length) return "";
  const days = [];
  for (const a of agents) {
    const t = a.seen || a.record?.last || 0;
    const key = new Date(t * 1000).toDateString();
    if (!days.length || days[days.length - 1].key !== key) days.push({ key, t, label: dayLabel(t), agents: [] });
    days[days.length - 1].agents.push(a);
  }
  return `<div class="agsub agearlier">Earlier</div>` + days.map((d) => {
    const open = foldOpen(DAYS_KEY, d.key, d.t, false);
    return `<section class="panel agday2${open ? "" : " folded"}"><div class="row agdhead">${foldBtn(d.key, open)}
      <strong>${esc(d.label)}</strong><span class="muted asmall">${d.agents.length} session${d.agents.length === 1 ? "" : "s"}</span></div>
      <div class="agdaybody">${d.agents.map(lineHtml).join("")}</div></section>`;
  }).join("");
}

// The page's tabs: what agents do (Activity), and what they may do (Permissions); an agent's
// own record is agents/<agent>. What they ask to be allowed shows above both.
const TABS = [["", "Activity"], ["permissions", "Permissions"]];
export async function viewAgents(sub = "") {
  if (sub && !TABS.some(([k]) => k === sub)) return viewAgent(sub);
  const d = await api("/agents", { local: true });
  const busy = d.agents.some((a) => a.running.length);
  const activeN = d.agents.filter((a) => a.active).length;
  const allowedN = (d.allowances || []).filter((a) => a.always || a.until).length;
  if (d.warn_s) warnS = d.warn_s;
  $main.innerHTML = pageHead("AI agents", { info: "<p>What AI agents (Claude Code, Codex, Copilot …) do with wjtest on this computer: what "
      + "they ask to be allowed, what they have running, and what they did on screens.</p><p>Their limits: <code>wjtest agent status</code>.</p>",
    acts: busy ? btn("Stop all AI work", { agstop: "", title: "End every AI agent's VMs, containers, jobs and kept runs" }, "danger") : "" }) + String(html`
    ${raw(requestsHtml(d.requests))}
    ${raw(pageTabs(TABS.map(([k, l]) => [k, `${l}<span class="ptabn">${k ? allowedN || "" : activeN || ""}</span>`]), sub, "agents"))}
    ${sub === "permissions" ? raw(allowancesHtml(d.allowances, d.lab))
      : d.agents.length ? raw(`<p class="muted asmall agsect">${activeN ? `${activeN} active now · ` : ""}the agents seen in the last two weeks: those at work first, the others by day</p>`
        + d.agents.filter(live).map(agentHtml).join("") + earlierHtml(d.agents.filter((a) => !live(a))))
        : raw('<div class="panel empty">No AI agent has used wjtest here lately.</div>')}`);
  wire(() => viewAgents(sub));
  // The lines first: their buttons are inside the days' (each wired once).
  wireFolds(LINES_KEY, ".agline");
  wireFolds(DAYS_KEY, ".agday2");
  // The time left, kept current; the page is drawn again when one ends (wjtestd says so).
  const tick = setInterval(() => {
    $main.querySelectorAll("[data-aguntil]").forEach((el) => {
      const until = Number(el.dataset.aguntil);
      el.querySelector("b").textContent = left(until);
      el.classList.toggle("soon", until - Date.now() / 1000 <= warnS);
    });
    $main.querySelectorAll("[data-agseen]").forEach((el) => { el.lastChild.textContent = `${el.dataset.agpre || ""}Last active ${ago(Number(el.dataset.agseen))}`; });
  }, 15000);
  // Active now goes stale without a request: drawn again a minute and a half after the last one.
  if (d.agents.some((a) => a.active)) {
    const again = setTimeout(() => refreshSoon(0), 95000);
    state.cleanup.push(() => clearTimeout(again));
  }
  state.cleanup.push(() => clearInterval(tick));
}

// An agent's record, PAGE entries at a time (Show earlier: the PAGE before the oldest shown).
const PAGE = 100;
async function viewAgent(agent, more = null, done = false) {
  const rows = more || await api(`/agents/log/${enc(agent)}?limit=${PAGE}`, { local: true });
  // The same command several times in a row: once, with how many (pictures and input, each one).
  const newest = [];
  for (const e of rows.slice().reverse()) {
    const p = newest[newest.length - 1];
    if (p && e.kind === "command" && p.kind === "command" && p.did === e.did && p.cwd === e.cwd
        && new Date(p.t * 1000).toDateString() === new Date(e.t * 1000).toDateString()) p.n = (p.n || 1) + 1;
    else newest.push({ ...e });
  }
  // By day, newest first: its commands and refusals as lines, its input and pictures with them.
  const days = [];
  for (const e of newest) {
    const day = new Date(e.t * 1000).toLocaleDateString([], { weekday: "long", month: "short", day: "numeric" });
    if (!days.length || days[days.length - 1][0] !== day) days.push([day, []]);
    days[days.length - 1][1].push(e);
  }
  const counts = ["command", "refused", "input", "shot"].map((k) => [k, rows.filter((r) => r.kind === k).length]).filter(([, n]) => n);
  const maybeMore = !done && rows.length >= PAGE;
  $main.innerHTML = `<p><a href="${link("agents")}">← AI agents</a></p>` + pageHead(esc(short(agent)), { small: esc(agent.split(":")[1] || ""),
    sub: `What it did, newest first: ${counts.map(([k, n]) => `${n} ${{ command: "commands", refused: "refused", input: "input", shot: "screens" }[k]}`).join(", ") || "nothing yet"}.`,
    acts: btn("Forget", { agforget: agent, title: "Delete this record" }) }) + String(html`
    ${days.map(([day, es]) => html`<section class="panel agday"><h3>${day}</h3>
      <div class="agtimeline">${es.map((e) => entryHtml(e, agent, true, true))}</div></section>`)}
    ${rows.length ? "" : raw('<div class="panel empty">Nothing yet.</div>')}
    ${maybeMore ? raw(`<p class="agmorep">${btn("Show earlier", { agearlier: String(rows[0].t), title: `The ${PAGE} before these` })}</p>`) : ""}`);
  // The pictures, a few at a time as they come into view.
  const io = new IntersectionObserver((es) => es.forEach(async (e) => {
    if (!e.isIntersecting) return;
    io.unobserve(e.target);
    const u = await frameUrl(agent, e.target.dataset.agframe);
    if (u) { e.target.src = u; state.cleanup.push(() => URL.revokeObjectURL(u)); }
  }));
  $main.querySelectorAll("img[data-agframe]").forEach((i) => io.observe(i));
  state.cleanup.push(() => io.disconnect());
  // Show earlier: the page before the oldest shown, added below (where the reader is).
  const moreBtn = $main.querySelector("button[data-agearlier]");
  moreBtn?.addEventListener("click", async () => {
    moreBtn.disabled = true;
    try {
      const before = Number(moreBtn.dataset.agearlier);
      const older = (await api(`/agents/log/${enc(agent)}?limit=${PAGE}&before=${before}`, { local: true })).filter((e) => e.t < before);
      const y = window.scrollY;
      await viewAgent(agent, [...older, ...rows], older.length < PAGE);
      window.scrollTo(0, y);
    } catch (err) { toast(err.message, true); moreBtn.disabled = false; }
  });
  wire(() => viewAgent(agent, rows, done));
  // Drawn again as it goes on (wjtestd's events): the newest page again, unless earlier ones were
  // loaded (that would take them away while they're being read).
  state.refresh = () => (more ? null : viewAgent(agent));
}

// One click handler for the page, whichever of its views is drawn (drawn again: the same one).
let onClick = null;
function wire(redraw) {
  if (onClick) $main.removeEventListener("click", onClick);
  onClick = (e) => clicked(e, redraw);
  $main.addEventListener("click", onClick);
  const mine = onClick;
  state.cleanup.push(() => { $main.removeEventListener("click", mine); if (onClick === mine) onClick = null; });
}

async function clicked(e, redraw) {
  {
    const sw = e.target.closest("input[data-aglab]");
    if (sw) {
      try {
        await api("/agents/lab", { local: true, method: "PUT", body: { mode: sw.checked ? "controller" : "own" } });
        toast(sw.checked ? "Agents of computers with control of this one follow their allowances" : "Agents of other computers follow this one's allowances");
      } catch (err) { toast(err.message, true); }
      redraw();
      return;
    }
    const img = e.target.closest("img.agshot");
    if (img?.src) { window.open(img.src, "_blank", "noopener"); return; }
    const b = e.target.closest("button[data-aggrant],button[data-agrefuse],button[data-agstop],button[data-agforget],button[data-href],"
      + "button[data-agchoice],button[data-agadd],button[data-agtake]");
    if (!b) return;
    if (b.dataset.href) { location.hash = b.dataset.href; return; }
    b.disabled = true;
    try {
      if (b.dataset.agchoice) {
        const c = JSON.parse(b.dataset.agchoice), how = c.always ? "until revoked" : `for ${left(Date.now() / 1000 + c.minutes * 60)}`;
        if (b.dataset.agreq) {
          await api(`/agents/requests/${enc(b.dataset.agreq)}`, { local: true, method: "POST", body: { grant: true, ...c } });
          toast(`Allowed ${how}`);
        } else {
          await api(`/agents/allowances/${enc(b.dataset.agperm)}`, { local: true, method: "POST", body: c });
          toast(`${PERM_NAMES[b.dataset.agperm]}: allowed for every agent ${how}`);
        }
      } else if (b.dataset.agadd) {
        const r = await api(`/agents/allowances/${enc(b.dataset.agadd)}`, { local: true, method: "POST", body: { add_minutes: 30 } });
        toast(`${PERM_NAMES[b.dataset.agadd]}: ${left(r.until)} left`);
      } else if (b.dataset.agtake) {
        await api(`DELETE /agents/allowances/${enc(b.dataset.agtake)}`, { local: true });
        toast(`${PERM_NAMES[b.dataset.agtake]}: taken back; agents ask again`);
      } else if (b.dataset.aggrant || b.dataset.agrefuse) {
        await api(`/agents/requests/${enc(b.dataset.aggrant || b.dataset.agrefuse)}`, { local: true, method: "POST", body: { grant: !!b.dataset.aggrant } });
        toast(b.dataset.aggrant ? "Allowed for 30 minutes" : "Refused");
      } else if ("agstop" in b.dataset) {
        const who = b.dataset.agstop;
        if (!confirm(who ? `End everything ${short(who)} has running?` : "End everything every AI agent has running?")) { b.disabled = false; return; }
        const r = await api("/agents/stop", { local: true, method: "POST", body: who ? { agent: who } : {} });
        const n = ((r.data || {}).ended || []).length;
        toast(r.ok === false ? `Not all of it ended: ${r.error || ""}` : `${n} ended`, r.ok === false);
      } else if (b.dataset.agforget) {
        await api(`DELETE /agents/log/${enc(b.dataset.agforget)}`, { local: true });
        location.hash = link("agents");
        return;
      }
    } catch (err) {
      toast(err.message, true);
    }
    redraw();
  }
}

// The header's AI mark: its count of requests waiting for an answer, glowing while there are
// any; a new one also says so in a notice that stays until it's answered or closed.
const announced = new Set();
export async function agentsPoll() {
  const n = document.getElementById("agcount");
  if (!n) return;
  let reqs;
  try { reqs = await api("/agents/requests", { local: true, quiet: true }); } catch (_) { return; }   // an older wjtestd
  const mark = document.getElementById("aglink");
  n.textContent = reqs.length || "";
  n.hidden = !reqs.length;
  mark.hidden = false;
  mark.classList.toggle("asking", reqs.length > 0);
  mark.title = reqs.length ? `An AI agent asks to be allowed (${reqs.length}): answer on the AI agents page`
    : "AI agents: what they ask, what they have running, what they did";
  const ids = new Set(reqs.map((r) => r.id));
  document.querySelectorAll(".agnotice[data-req]").forEach((t) => { if (!ids.has(t.dataset.req)) t.remove(); });
  for (const r of reqs) {
    if (announced.has(r.id)) continue;
    announced.add(r.id);
    if (state.view === "agents") continue;                 // it's on the page in front of them
    const t = document.createElement("div");
    t.className = "toast agnotice";
    t.dataset.req = r.id;
    t.setAttribute("role", "alert");
    t.innerHTML = String(html`<span class="badge warn">AI agent</span> <strong>${short(r.agent)}</strong> asks: ${r.why}.
      <a href="${link("agents")}">Answer…</a> <button class="linkish agnx" title="Close" aria-label="close">✕</button>`);
    t.querySelector("a").addEventListener("click", () => t.remove());
    t.querySelector(".agnx").addEventListener("click", () => t.remove());
    document.body.appendChild(t);
  }
}

// An allowance about to end (wjtestd says so WARN_S before): a notice with one click for more.
export function allowanceNotice(e) {
  document.querySelectorAll(`.agnotice[data-perm="${e.perm}"]`).forEach((t) => t.remove());
  if (e.event !== "allowance-ending") return;
  const t = document.createElement("div");
  t.className = "toast agnotice agending";
  t.dataset.perm = e.perm;
  t.setAttribute("role", "status");
  t.innerHTML = String(html`<span class="badge warn">AI agents</span> <span><strong>${PERM_NAMES[e.perm] || e.perm}</strong>:
    allowed for ${left(Date.now() / 1000 + e.left)} more.</span>
    <button class="agmore primary">Add 30 min</button> <button class="linkish agnx" title="Close" aria-label="close">✕</button>`);
  t.querySelector(".agmore").addEventListener("click", async () => {
    try {
      const r = await api(`/agents/allowances/${enc(e.perm)}`, { local: true, method: "POST", body: { add_minutes: 30 } });
      toast(`${PERM_NAMES[e.perm] || e.perm}: ${left(r.until)} left`);
    } catch (err) { toast(err.message, true); }
    t.remove();
  });
  t.querySelector(".agnx").addEventListener("click", () => t.remove());
  document.body.appendChild(t);
}
