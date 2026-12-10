// wjtest's web UI: AI agents (agents.py, daemon/api/agents.py). What each agent has running (VMs,
// containers, jobs, kept runs) with a Stop all; what agents ask to be allowed (one click allows
// it for 30 minutes, its menu longer: only here, or the tray, or the user's terminal; never an
// agent itself); what every agent may do ahead of any request, and for how long; and
// each agent's record of the screens it looked at and the input it sent (#/agents/<agent>).
import { $main, authHeaders, link, state } from "./core.js";
import { api, esc, html, raw, toast } from "./helpers.js";
import { ago } from "./views.js";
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

function agentHtml(a) {
  const rec = a.record;
  const things = a.running.map((x) => html`<li><span class="muted">${x.what}</span> ${x.name}</li>`);
  return html`<div class="panel agcard">
    <div class="row"><strong>${short(a.agent)}</strong><span class="muted">${a.agent.split(":")[1] || ""}</span>
      ${a.requests ? raw(`<span class="badge warn">${a.requests} asking</span>`) : ""}
      <div class="spacer"></div>
      ${rec ? raw(btn("What it did", { href: link(`agents/${enc(a.agent)}`), title: "The screens it looked at and the input it sent" })) : ""}
      ${a.running.length ? raw(btn("Stop all", { agstop: a.agent, title: "End its VMs, containers, jobs and kept runs" }, "danger")) : ""}</div>
    ${a.running.length ? html`<ul class="aglist">${things}</ul>` : raw('<p class="muted">Nothing running.</p>')}
    ${rec ? html`<p class="muted asmall">${rec.entries} screen actions, ${rec.shots} pictures · last ${ago(rec.last)}</p>` : ""}
  </div>`;
}

export async function viewAgents(agent = "") {
  if (agent) return viewAgent(agent);
  const d = await api("/agents", { local: true });
  const busy = d.agents.some((a) => a.running.length);
  if (d.warn_s) warnS = d.warn_s;
  $main.innerHTML = pageHead("AI agents", { info: "<p>What AI agents (Claude Code, Codex, Copilot …) do with wjtest on this computer: what "
      + "they ask to be allowed, what they have running, and what they did on screens.</p><p>Their limits: <code>wjtest agent status</code>.</p>",
    acts: busy ? btn("Stop all AI work", { agstop: "", title: "End every AI agent's VMs, containers, jobs and kept runs" }, "danger") : "" }) + String(html`
    ${raw(requestsHtml(d.requests))}
    ${raw(allowancesHtml(d.allowances, d.lab))}
    ${d.agents.length ? raw(d.agents.map(agentHtml).join("")) : raw('<div class="panel empty">No AI agent has used wjtest here lately.</div>')}`);
  wire(() => viewAgents());
  // The time left, kept current; the page is drawn again when one ends (wjtestd says so).
  const tick = setInterval(() => $main.querySelectorAll("[data-aguntil]").forEach((el) => {
    const until = Number(el.dataset.aguntil);
    el.querySelector("b").textContent = left(until);
    el.classList.toggle("soon", until - Date.now() / 1000 <= warnS);
  }), 15000);
  state.cleanup.push(() => clearInterval(tick));
}

async function viewAgent(agent) {
  const rows = await api(`/agents/log/${enc(agent)}?limit=300`, { local: true });
  $main.innerHTML = `<p><a href="${link("agents")}">← AI agents</a></p>` + pageHead(esc(short(agent)), { small: esc(agent.split(":")[1] || ""),
    sub: "The screens it looked at and the input it sent, newest first (the last 300).",
    acts: btn("Forget", { agforget: agent, title: "Delete this record" }) }) + String(html`
    <div class="agstrip">${rows.slice().reverse().map((r) => html`<div class="agstep agstep-${r.kind}">
      <div class="muted asmall">${new Date(r.t * 1000).toLocaleTimeString()} · ${r.ref}</div>
      ${r.frame ? raw(`<img class="agshot" alt="" data-agframe="${esc(r.frame)}" loading="lazy">`) : html`<div class="agdid">${r.did || r.kind}</div>`}
    </div>`)}</div>
    ${rows.length ? "" : raw('<div class="panel empty">Nothing yet.</div>')}`);
  // The pictures, a few at a time as they come into view.
  const io = new IntersectionObserver((es) => es.forEach(async (e) => {
    if (!e.isIntersecting) return;
    io.unobserve(e.target);
    const u = await frameUrl(agent, e.target.dataset.agframe);
    if (u) { e.target.src = u; state.cleanup.push(() => URL.revokeObjectURL(u)); }
  }));
  $main.querySelectorAll("img[data-agframe]").forEach((i) => io.observe(i));
  state.cleanup.push(() => io.disconnect());
  wire(() => viewAgent(agent));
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
        const c = JSON.parse(b.dataset.agchoice), how = c.always ? "until you take it back" : `for ${left(Date.now() / 1000 + c.minutes * 60)}`;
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
