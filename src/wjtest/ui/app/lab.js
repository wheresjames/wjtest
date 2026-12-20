// wjtest's web UI: Lab: the computers around this one (or the one picked, #/@<node>/lab), in
// tabs. Overview: three rows joined by lines: the computers that use it (paired with it: Test,
// Control), the computer itself, and the computers it uses (its nodes, each with the nodes of
// its own beneath it); a card picked shows its details below the map (#/lab,
// #/lab/node/<name>, #/lab/paired/<name>); requests to pair, both ways, wait above it. Access:
// remote access, the paired computers and pairing codes. Policies. Screen: who may see and
// control its desktop. (ui/app.js loads the modules.)
import { $main, link, state } from "./core.js";
import { api, esc, menuOpen, toast } from "./helpers.js";
import { badge, btn, guardBtn, help, holdBtn, memBar, memInfo, pageHead, warnTip, whereLink } from "./screentools.js";
import { browsersPart, roBadge, screenSharingHtml, wireScreenSharing } from "./errors.js";
import { menu } from "./hardware.js";
import { loadNodes, NODE_COLORS, nodeColor, nodeDot } from "./settings.js";
import { route, routeLeft, routeNow } from "./routing.js";
import { dialog, field } from "./workbench.js";
import { settingsHtml, wireSettings } from "./limits.js";

const mayText = (x) => x.control ? "test and control" : x.test ? "test" : "nothing (paused)";
// On a card, the one that says it all (control includes test).
const mayBadge = (x) => x.control ? badge("control", "run") : x.test ? badge("test", "ok") : badge("paused", "warn");
const mayBadges = (x) => x.control ? `${badge("test", "ok")} ${badge("control", "run")}` : x.test ? badge("test", "ok") : badge("paused", "warn");
const day = (t) => (t ? new Date(t * 1000).toLocaleDateString() : "?");
const at = (w) => (w ? `/nodes/${encodeURIComponent(w)}` : "");
const pause = (ms) => new Promise((ok) => setTimeout(ok, ms));

// What a node says about itself beyond /nodes, asked when it's picked (not for every node on
// every drawing): the nodes it uses, and, with control, who uses it; kept, so picking it again
// shows it at once while it's asked again.
const extras = new Map();                 // name -> {nodes, paired, you, at}
const EXTRA_MS = 8000;
const timed = (p) => Promise.race([p, pause(EXTRA_MS).then(() => { throw new Error("no answer in 8 s"); })]);
async function loadExtra(n) {
  const [ns, p, i] = await Promise.allSettled([timed(api(`${at(n.name)}/nodes`, { local: true, quiet: true })),
    n.control ? timed(api(`${at(n.name)}/paired`, { local: true, quiet: true })) : Promise.resolve(null),
    timed(api(`${at(n.name)}/info`, { local: true, quiet: true }))]);
  extras.set(n.name, { nodes: ns.status === "fulfilled" ? ns.value : null, paired: p.status === "fulfilled" ? p.value : null,
    you: i.status === "fulfilled" ? i.value.you || "" : "", at: Date.now() });
}

// ---- the page ---------------------------------------------------------------------------------
const TABS = [["", "Overview"], ["browsers", "Browsers"], ["policies", "Policies"], ["screen", "Screen"]];
const COMPACT = 8;                         // more computers than this in a row: the healthy ones as chips
const VIEW_KEY = "wjtest.labview";         // Map or List, kept in this browser
let L = null;                              // what the page shows now (lab())
let filterText = "";                       // the Overview's filter, kept while the page is drawn again
let sortKey = "";                          // the list's order: "" (problems first), name, dir, state
export async function viewLab(kind = "", name = "") {
  if (kind === "access") { location.replace(link("lab")); return; }
  if (kind === "devices") { location.replace(link("lab/browsers")); return; }      // the Overview has it all
  const mine = routeNow();
  L = await lab();
  if (routeLeft(mine)) return;
  L.tab = TABS.some(([k]) => k && k === kind) ? kind : "";
  L.sel = kind === "node" || kind === "paired" ? `${kind}:${name}` : "";
  L.view = localStorage.getItem(VIEW_KEY) === "list" ? "list" : "map";
  draw();
  pickedExtra(mine);
  poll(mine);
}

// The node picked: what it says about itself, then its details drawn again.
async function pickedExtra(mine) {
  const [k, n] = L.sel ? L.sel.split(/:(.*)/) : ["", ""];
  const node = !L.tab && L.here && k === "node" && L.nodes.find((m) => m.name === n && m.ok);
  if (!node) return;
  await loadExtra(node);
  if (routeLeft(mine) || L.sel !== `node:${n}`) return;
  const el = document.getElementById("labdetail");
  if (!el || el.contains(document.activeElement) && document.activeElement !== document.body) return;
  el.innerHTML = detailHtml();
  wireDetail();
}

async function lab() {
  const here = !state.where;
  const [info, share, paired, nodes, reqs, waiting, me, sd] = await Promise.all([api("/info"), api("/sharing").catch(() => null),
    api("/paired").catch((e) => e),
    here ? api("/nodes?status=1", { local: true }) : api("/nodes").catch(() => []),
    here ? api("/nodes/requests", { local: true }).catch(() => []) : Promise.resolve([]),
    here ? api("/nodes/waiting", { local: true }).catch(() => ({})) : Promise.resolve({}),
    api("/identity").catch(() => null), api("/settings").catch(() => null)]);
  const p = paired instanceof Error ? null : paired;
  // A computer paired both ways: once, in the row of the computers this one uses.
  const prints = new Set(nodes.map((n) => n.fingerprint).filter(Boolean));
  return { here, info, share, p, denied: paired instanceof Error, nodes, reqs: reqs.filter((r) => r.state !== "approved"), waiting, me, sd,
    users: (p?.computers || []).filter((x) => !(here && prints.has(x.fingerprint))),
    mutual: (fp) => (p?.computers || []).find((x) => fp && x.fingerprint === fp) || null,
    name: here ? state.info?.name || info.name || "this computer" : state.where };
}

// New requests (to pair with it or its nodes, or answers to this computer's): the page drawn again.
function poll(mine) {
  const sig = (p, r, w) => JSON.stringify([(p?.requests || []).map((x) => x.id), r.map((x) => [x.id, x.state]),
    Object.entries(w || {}).map(([k, v]) => [k, v.map((x) => x.id)])]);
  const was = sig(L.p, L.reqs, L.waiting);
  state.timers.push(setInterval(async () => {
    if (routeLeft(mine) || menuOpen() || document.querySelector("dialog[open]")) return;
    try {
      const [p, r, w] = await Promise.all([api("/paired", { quiet: true }).catch(() => null),
        L.here ? api("/nodes/requests", { local: true, quiet: true }).catch(() => []) : Promise.resolve([]),
        L.here ? api("/nodes/waiting", { local: true, quiet: true }).catch(() => L.waiting) : Promise.resolve({})]);
      if (sig(p, r.filter((x) => x.state !== "approved"), w) !== was) route();
    } catch (_) { /* next time */ }
  }, 3000));
}

// Out of date: another version, or the same one with other code (a development build's
// version stays the same).
const behind = (n) => n.ok && ((n.version && L.info.version && n.version !== L.info.version) || (n.code && L.info.code && n.code !== L.info.code));
const behindBadge = (n) => !behind(n) ? ""
  : n.version !== L.info.version ? ` <span class="badge warn" title="This computer runs ${esc(L.info.version)}: Update wjtest sends it">not ${esc(L.info.version)}</span>`
    : ` <span class="badge warn" title="Its code is ${esc(n.code)}, this computer's ${esc(L.info.code)}: Update wjtest sends this computer's">other code</span>`;
// What needs a look first: a node that can't be reached, then one on other code, then one
// that paused this computer's access; the rest by name.
const nodeRank = (n) => (!n.ok ? 0 : behind(n) ? 1 : !(n.test || n.control) ? 2 : 3);
const userRank = (x) => (x.test || x.control ? 3 : 2);
const byRank = (rank) => (a, b) => rank(a) - rank(b) || a.name.localeCompare(b.name);

function draw() {
  const stale = L.here && !L.tab ? L.nodes.filter((n) => behind(n) && n.control).map((n) => n.name) : [];
  const acts = L.here ? `${stale.length ? guardBtn(`Update all (${stale.length})`, { nupdateall: stale.join(" "),
    title: `Send this computer's wjtest (${L.info.version}, code ${L.info.code}) to ${stale.join(", ")}: each checks it, switches to it when nothing runs there, and starts again.` }, "warn") : ""}
    ${btn("Add a computer…", { addnodedlg: "1" }, "primary")}` : "";
  const info = `<p>Above: the computers that use ${L.here ? "this computer" : esc(L.name)}, paired with it, each allowed to <strong>test</strong> (lease and use its machines) or also to <strong>control</strong> it (manage it). Below: the computers it uses, its nodes.</p>
    <p>Pairing: a computer asks by the other's address and is allowed there once both show the same 6-digit code, or uses a one-time pairing code made there. Over mutual TLS, paired computers' certificates only.</p>`;
  // A node's lab: its name in the title, the way back to this computer's (its card picked there),
  // and a band of its color under the header (onNodeBand).
  const mine = state.info?.name || "this computer";
  const title = L.here ? "Lab" : `<a class="titleback" href="${whereLink("", `lab/node/${encodeURIComponent(L.name)}`)}" title="Back to ${esc(mine)}'s lab" aria-label="Back to ${esc(mine)}'s lab">←</a><span class="labwho">${nodeDot(L.name)}${esc(L.name)}</span> Lab`;
  const head = `${pageHead(title, { small: L.here ? "" : `a node of ${esc(mine)}`, acts, info })}${tabsHtml()}`;
  if (L.here) setPairCount(waitingOf(L.p, L.waiting));
  onNodeBand();
  if (L.tab === "policies") {
    $main.innerHTML = `${head}<div class="labdetail">${policiesHtml()}</div>`;
    wireDetail();
    return;
  }
  if (L.tab === "browsers") {
    $main.innerHTML = `${head}<div class="labdetail">
      <div id="labbrowsers"><p class="muted">Loading…</p></div></div>`;
    browsersPart(document.getElementById("labbrowsers"));
    return;
  }
  if (L.tab === "screen") {
    $main.innerHTML = `${head}<div class="labdetail"><div id="labscreen"><p class="muted">Loading…</p></div></div>`;
    screenPart();
    return;
  }
  $main.innerHTML = `${head}<div id="labattn">${attentionHtml()}</div>${barHtml()}
    <div class="labsplit"><div id="labview">${viewHtml()}</div>
    <div id="labdetail" class="labdetail">${detailHtml()}</div></div>`;
  // Wide enough (app.css): the page wider, and the details beside the map or list.
  document.body.classList.add("labwide");
  state.cleanup.push(() => document.body.classList.remove("labwide"));
  const view = document.getElementById("labview");
  view.addEventListener("click", (ev) => {
    if (ev.target.closest("label.switch, button:not([data-labsel]):not([data-labsort])")) return;   // a row's own switches and buttons
    const s = ev.target.closest("[data-labsort]");
    if (s) { sortKey = s.dataset.labsort; showView(); return; }
    const c = ev.target.closest("[data-labsel]");
    if (!c || ev.target.closest(".menu")) return;
    select(c.dataset.labsel);
  });
  const bar = document.getElementById("labbar");
  bar?.addEventListener("click", (ev) => {
    const b = ev.target.closest("[data-labview]");
    if (!b || b.dataset.labview === L.view) return;
    L.view = b.dataset.labview;
    localStorage.setItem(VIEW_KEY, L.view);
    bar.querySelectorAll("[data-labview]").forEach((x) => x.setAttribute("aria-pressed", String(x === b)));
    showView();
  });
  bar?.querySelector("input[type=search]")?.addEventListener("input", (ev) => {
    filterText = ev.target.value.trim().toLowerCase();
    showView();
  });
  const ro = new ResizeObserver(() => { const m = document.getElementById("labmap"); if (m) drawEdges(m); });
  ro.observe(view);
  state.cleanup.push(() => ro.disconnect());
  showView();
  wireDetail();
  tickVisible();
}

// On a node's lab, a band of its color under the header: the page is that computer's, not this
// one's. Gone with the page (clearView runs state.cleanup).
function onNodeBand() {
  document.body.classList.toggle("onnode", !L.here);
  if (L.here) return;
  document.body.style.setProperty("--onnode", nodeColor(L.name));
  state.cleanup.push(() => { document.body.classList.remove("onnode"); document.body.style.removeProperty("--onnode"); });
}

// Map or List, and the filter (once there are more than a few computers).
const count = () => L.users.length + (L.p?.requests || []).length + L.nodes.length + L.reqs.length;
function barHtml() {
  const seg = (k, l) => `<button type="button" class="btn" data-labview="${k}" aria-pressed="${L.view === k}">${l}</button>`;
  return `<div class="row labbar" id="labbar"><div class="labseg" role="group" aria-label="Show as">${seg("map", "Map")}${seg("list", "List")}</div>
    ${count() > COMPACT ? `<input class="text" type="search" placeholder="Filter: name, address, state" aria-label="Filter the computers" value="${esc(filterText)}">` : ""}</div>`;
}
const viewHtml = () => (L.view === "list" ? listHtml() : `<div class="labmap" id="labmap">${mapHtml()}<svg class="labedges" aria-hidden="true"></svg></div>`);
function showView() {
  const v = document.getElementById("labview");
  if (!v) return;
  v.innerHTML = viewHtml();
  wireSwitches(v);
  const m = document.getElementById("labmap");
  if (m) drawEdges(m);
}
// What a filter looks through: names, addresses, devices, and what a computer's state is called.
const matches = (...texts) => !filterText || texts.some((t) => String(t || "").toLowerCase().includes(filterText));
const nodeWords = (n) => [n.name, n.address, n.ok ? "online" : "unreachable", behind(n) ? "update other code" : "", mayText(n), L.mutual(n.fingerprint) ? "both ways" : ""];
const userWords = (x) => [x.name, x.device, mayText(x)];

const tabsHtml = () => `<nav class="ptabs" aria-label="Sections">${TABS.map(([k, l]) => `<a href="${link(k ? `lab/${k}` : "lab")}"${k === L.tab ? ' class="on" aria-current="page"' : ""}>${l}</a>`).join("")}</nav>`;

// The header's Lab link: a count of the requests to pair waiting for an answer here (on this
// computer, or on a node it controls), on every page. theme.js asks again on each "paired" event
// and once a minute; the Lab page sets it from what it shows.
const waitingOf = (p, w) => (p?.requests || []).length + Object.values(w || {}).reduce((t, v) => t + v.length, 0);
function setPairCount(n) {
  const b = document.getElementById("labcount");
  if (!b) return;
  b.hidden = !n;
  b.textContent = n ? String(n) : "";
  b.title = n ? `${n} request${n === 1 ? "" : "s"} to pair: the Lab` : "";
}
export async function pairNote() {
  if (document.hidden || state.view === "lab") return;
  try {
    const [p, w] = await Promise.all([api("/paired", { local: true, quiet: true }).catch(() => null),
      api("/nodes/waiting", { local: true, quiet: true }).catch(() => ({}))]);
    setPairCount(waitingOf(p, w));
  } catch (_) { /* next time */ }
}

function select(sel) {
  if (sel === L.sel) return;
  L.sel = sel;
  const [k, n] = sel ? sel.split(/:(.*)/) : ["", ""];
  history.replaceState(null, "", link(sel ? `lab/${k}/${encodeURIComponent(n)}` : "lab"));
  document.querySelectorAll("#labview [data-labsel]").forEach((c) => c.classList.toggle("on", c.dataset.labsel === sel));
  state.timers.forEach(clearInterval);       // the poll, started again
  state.timers = [];
  document.getElementById("labdetail").innerHTML = detailHtml();
  wireDetail();
  tickVisible();
  pickedExtra(routeNow());
  poll(routeNow());
}

// ---- the map ----------------------------------------------------------------------------------
// A card: data-labsel to pick it, data-edge its line's style (control, test, paused, wait, bad).
const card = (sel, inner, cls = "", edge = "", title = "") => sel === null
  ? `<div class="labcard ${cls}"${edge ? ` data-edge="${edge}"` : ""}${title ? ` title="${esc(title)}"` : ""}>${inner}</div>`
  : `<button type="button" class="labcard ${cls}${sel === L.sel ? " on" : ""}" data-labsel="${esc(sel)}"${edge ? ` data-edge="${edge}"` : ""}${title ? ` title="${esc(title)}"` : ""}>${inner}</button>`;
const edgeOf = (x) => x.control ? "control" : x.test ? "test" : "paused";
// A healthy computer in a crowded row: a chip, its dot and name; the rest in its tooltip.
const chip = (sel, dot, name, edge, title) => card(sel, `<span class="lcname">${dot}${esc(name)}<span class="lcmark lm-${edge}" aria-hidden="true"></span></span>`, "compact", edge, title);

function mapHtml() {
  const X = L.here ? "this computer" : esc(L.name);
  // Above: who asks to use it, then who uses it (paused first).
  const many = L.users.length + (L.p?.requests || []).length > COMPACT;
  const asking = (L.p?.requests || []).filter((r) => matches(r.name, r.ip, "asks to pair")).map((r) => card(null, `<span class="lcname">${esc(r.name)}</span><span class="lcsub">${esc(r.ip || "")}</span>
      <span class="lcbadges">${badge("asks to pair", "warn")}</span>`, "pending", "wait"));
  const me = (x) => !L.here && x.name === L.info.you;
  const users = L.users.filter((x) => matches(...userWords(x))).sort(byRank(userRank)).map((x) => many && userRank(x) === 3 && !me(x)
    ? chip(`paired:${x.name}`, "", x.name, edgeOf(x), `${x.name}${x.device ? ` (${x.device})` : ""}: may ${mayText(x)}`)
    : card(`paired:${x.name}`, `<span class="lcname">${esc(x.name)}</span>
      <span class="lcsub">${esc(x.device || "")}</span><span class="lcbadges">${mayBadge(x)}${me(x) ? ` ${badge("this computer", "run")}` : ""}</span>`, "", edgeOf(x)));
  const upAll = L.users.length + (L.p?.requests || []).length;
  const up = [...asking, ...users].join("") || `<div class="labempty">${upAll ? "No match"
    : L.denied ? `Only computers with control of ${X} see who uses it.`
      : !L.here ? "None" : visibleLeft() > 0 ? "None yet: visible, waiting for a request" : `None ${btn("Make visible", { labvisible: String(VISIBLE_S) })}`}</div>`;
  // The middle: the computer itself.
  const host = (L.share?.address || "").replace(/:\d+$/, "");
  const mid = card("", `<span class="lcname">${L.here ? "" : nodeDot(L.name)}${esc(L.name)}</span><span class="lcsub">${L.here ? "this computer" : "a node of this computer"}</span>
      <span class="lcbadges">${visibleLeft() > 0 ? `${badge("visible", "run")} ` : ""}${L.share?.on ? `${badge("remote access on", "ok")}${host ? ` <code>${esc(host)}</code>` : ""}` : L.share ? badge("remote access off", "") : ""}</span>`, "me");
  // Below: the computers it uses; what needs a look first, and full; the rest chips when many.
  const manyDown = L.nodes.length + L.reqs.length > COMPACT;
  const nodeCard = (n) => {
    const both = L.mutual(n.fingerprint);
    if (manyDown && nodeRank(n) === 3) {
      return chip(`node:${n.name}`, nodeDot(n.name), n.name, edgeOf(n), `${n.name} · ${n.address} · online · this computer may ${mayText(n)}${both ? " · paired both ways" : ""}`);
    }
    const st = !n.ok ? badge("unreachable", "bad") : `${badge("online", "ok")}${behindBadge(n)}`;
    return card(`node:${n.name}`, `<span class="lcname">${nodeDot(n.name)}${esc(n.name)}${both ? ' <span class="lcboth" title="Paired both ways: it uses this computer too">⇅</span>' : ""}</span>
        <span class="lcsub">${esc(n.address)}</span><span class="lcbadges">${st} ${n.ok ? mayBadge(n) : ""}</span>
        <span class="lcop" data-nodeop="${esc(n.name)}">${nodeOpHtml(n.name)}</span>`, "", !n.ok ? "bad" : edgeOf(n));
  };
  const shown = L.here ? L.nodes.filter((n) => matches(...nodeWords(n))).sort(byRank(nodeRank)) : L.nodes.filter((n) => matches(n.name, n.address));
  const stateTxt = { pending: badge("waiting there", "warn"), denied: badge("denied", "bad"), expired: badge("expired", "bad") };
  const asked = L.reqs.filter((r) => matches(r.name, r.address, r.state)).map((r) => card(null, `<span class="lcname">${esc(r.name)}</span><span class="lcsub">${esc(r.address)}</span>
      <span class="lcbadges">${stateTxt[r.state] || esc(r.state)}</span>`, "pending", r.state === "pending" ? "wait" : "bad"));
  const nodes = L.here ? shown.map(nodeCard) : shown.map((n) => card(null, `<span class="lcname">${esc(n.name)}</span><span class="lcsub">${esc(n.address || "")}</span>`, "", "test"));
  const first = L.here ? shown.filter((n) => nodeRank(n) < 3).length : 0;
  const down = [...nodes.slice(0, first), ...asked, ...nodes.slice(first)].join("")
    || `<div class="labempty">${L.nodes.length + L.reqs.length ? "No match" : `None${L.here ? ` ${btn("Add a computer…", { addnodedlg: "1" })}` : ""}`}</div>`;
  return `<div class="labtier" data-tier="up"><div class="labtl">Using ${X}</div><div class="labcards">${up}</div></div>
    <div class="labtier" data-tier="me"><div class="labtl"></div><div class="labcards">${mid}</div></div>
    <div class="labtier" data-tier="down"><div class="labtl">${L.here ? "This computer uses" : `${X} uses`}</div><div class="labcards">${down}</div></div>`;
}

// The lines, as an organisation chart's: a trunk from the computer in the middle to a rail
// along each row of cards (the rows past the first joined by a spine at their side, clear of
// the cards), and a short drop from the rail to each card in its line's style. However many
// cards a row wraps into, no line crosses one.
const RAIL = 14;                           // a rail's distance from its row's cards
function drawEdges(map) {
  const svg = map.querySelector("svg.labedges"), mid = map.querySelector('[data-tier="me"] .labcard');
  if (!svg || !mid) return;
  const box = map.getBoundingClientRect(), c = mid.getBoundingClientRect();
  const cx = c.left + c.width / 2 - box.left;
  const seg = (cls, d) => `<path class="le ${cls}" d="${d}"/>`;
  const out = [];
  const tier = (name, up) => {
    const els = [...map.querySelectorAll(`[data-tier="${name}"] [data-edge]`)].map((el) => [el, el.getBoundingClientRect()]);
    if (!els.length) return;
    const rows = new Map();                    // by the top of its cards, nearest the middle first
    els.forEach((e) => { const k = Math.round(e[1].top / 8); rows.set(k, [...(rows.get(k) || []), e]); });
    const list = [...rows.values()].sort((a, b) => (up ? b[0][1].top - a[0][1].top : a[0][1].top - b[0][1].top));
    const ys = list.map((row) => (up ? Math.max(...row.map(([, r]) => r.bottom)) - box.top + RAIL : Math.min(...row.map(([, r]) => r.top)) - box.top - RAIL));
    const spine = Math.min(...els.map(([, r]) => r.left - box.left)) - RAIL;
    out.push(seg("trunk", `M${cx},${up ? c.top - box.top : c.bottom - box.top} V${ys[0]}`));
    list.forEach((row, i) => {
      const xs = row.map(([, r]) => r.left + r.width / 2 - box.left);
      const lo = Math.min(...xs, ...(i === 0 ? [cx] : [spine])), hi = Math.max(...xs, ...(i === 0 ? [cx] : []));
      out.push(seg("trunk", `M${lo},${ys[i]} H${hi}`));
      row.forEach(([el, r], j) => out.push(seg(`drop le-${el.dataset.edge}`, `M${xs[j]},${ys[i]} V${(up ? r.bottom : r.top) - box.top}`)));
    });
    if (list.length > 1) {
      out.push(seg("trunk", `M${Math.min(cx, spine)},${ys[0]} H${Math.max(cx, spine)}`));
      out.push(seg("trunk", `M${spine},${ys[0]} V${ys[ys.length - 1]}`));
    }
  };
  tier("up", true);
  tier("down", false);
  svg.setAttribute("width", box.width);
  svg.setAttribute("height", box.height);
  svg.innerHTML = out.join("");
}

// ---- the list ---------------------------------------------------------------------------------
// Every computer of the map in one table, both ways round, sortable; a row picked as a card is.
function listHtml() {
  const rows = [];
  const X = L.here ? "this computer" : esc(L.name);
  (L.p?.requests || []).forEach((r) => rows.push({ sel: null, rank: 0, name: r.name, sub: r.ip, dir: `asks to use ${X}`, may: "",
    st: `${badge("asks to pair", "warn")} <code class="vcode">${esc(r.code)}</code>`, stw: "asks to pair", words: [r.name, r.ip, "asks to pair"] }));
  const you = L.here ? "" : L.info.you;
  const sw = (x, k) => `<label class="switch" title="${swTitle[k]}"><input type="checkbox" data-pset="${esc(x.name)}" data-pk="${k}" data-pwhere="${esc(state.where)}"${you && x.name === you ? ' data-pself="1"' : ""} ${x[k] ? "checked" : ""}><span class="track"></span><span>${k === "test" ? "Test" : "Control"}</span></label>`;
  L.users.forEach((x) => rows.push({ sel: `paired:${x.name}`, rank: userRank(x), name: x.name, sub: x.device, dir: `uses ${X}`, may: `<div class="row labsw">${sw(x, "test")}${sw(x, "control")}</div>`,
    st: "", stw: "", words: userWords(x) }));
  L.nodes.forEach((n) => {
    const both = L.mutual(n.fingerprint);
    rows.push({ sel: L.here ? `node:${n.name}` : null, rank: L.here ? nodeRank(n) : 3, name: n.name, dot: L.here ? nodeDot(n.name) : "", sub: n.address,
      dir: both ? "both ways" : L.here ? "this computer uses" : `${X} uses`,
      may: `${L.here && n.ok ? mayBadges(n) : ""}${both ? `<div class="row labsw labback" title="What ${esc(both.name)} may do on this computer">${sw(both, "test")}${sw(both, "control")}<span class="muted asmall">here${both.name === n.name ? "" : `, as ${esc(both.name)}`}</span></div>` : ""}`,
      st: !L.here ? "" : n.ok ? `${badge("online", "ok")} <span class="muted asmall">wjtest ${esc(n.version || "")}</span>${behindBadge(n)}` : `${badge("unreachable", "bad")} <span class="muted asmall">${esc(n.error || "")}</span>`,
      stw: !L.here ? "" : n.ok ? (behind(n) ? "online, other code" : "online") : "unreachable", mem: L.here && n.ok && n.capacity_mb ? `<span class="nmem">${memBar(n)}${esc(memInfo(n).short)}</span>` : "",
      words: L.here ? nodeWords(n) : [n.name, n.address] });
  });
  const stateTxt = { pending: "waiting there", denied: "denied", expired: "expired" };
  L.reqs.forEach((r) => rows.push({ sel: null, rank: 0, name: r.name, sub: r.address, dir: "this computer asked", may: "",
    st: badge(stateTxt[r.state] || r.state, r.state === "pending" ? "warn" : "bad"), stw: r.state, words: [r.name, r.address, r.state] }));
  const shown = rows.filter((r) => matches(...r.words));
  const cmp = { "": (a, b) => a.rank - b.rank || a.name.localeCompare(b.name), name: (a, b) => a.name.localeCompare(b.name),
    dir: (a, b) => a.dir.localeCompare(b.dir) || a.name.localeCompare(b.name), state: (a, b) => a.stw.localeCompare(b.stw) || a.name.localeCompare(b.name) }[sortKey];
  shown.sort(cmp);
  const th = (k, l) => `<th><button type="button" class="labsort${sortKey === k ? " on" : ""}" data-labsort="${k}">${l}</button></th>`;
  if (!shown.length) return `<div class="panel"><div class="empty">${rows.length ? "No match" : "No other computers."}</div></div>`;
  return `<div class="panel scroll labtable"><table><thead><tr>${th("name", "Computer")}${th("dir", "Direction")}<th>May</th>${th("state", "State")}${L.here ? "<th>Memory</th>" : ""}</tr></thead>
    <tbody>${shown.map((r) => `<tr${r.sel ? ` data-labsel="${esc(r.sel)}" class="pick${r.sel === L.sel ? " on" : ""}"` : ""}>
      <td><span class="lcname">${r.dot || ""}${esc(r.name)}</span><div class="muted asmall mono">${esc(r.sub || "")}</div></td>
      <td>${esc(r.dir)}</td><td>${r.may}</td><td>${r.st}</td>${L.here ? `<td>${r.mem || ""}</td>` : ""}</tr>`).join("")}</tbody></table></div>`;
}

// ---- requests waiting -------------------------------------------------------------------------
function attentionHtml() {
  const allow = (r, w, what) => `<tr><td><strong>${esc(r.name)}</strong> <span class="muted">${what}</span><div class="muted asmall">${esc(r.device || "?")} · ${esc(r.ip)}</div></td>
      <td><code class="vcode" title="That computer shows a code too: allow it only if it's the same">${esc(r.code)}</code></td>
      <td class="acts"><div class="row">${btn("Allow", { pallow: r.id, pwhere: w }, "primary")}${btn("Allow with control", { pallow: r.id, pctl: "1", pwhere: w })}${btn("Deny", { pdeny: r.id, pwhere: w }, "danger")}</div></td></tr>`;
  const X = L.here ? "this computer" : esc(L.name);
  const rows = [...(L.p?.requests || []).map((r) => allow(r, state.where, `asks to use ${X}`)),
    ...Object.entries(L.waiting || {}).flatMap(([n, reqs]) => reqs.map((r) => allow(r, n, `asks to use ${esc(n)}`)))];
  const stateTxt = { pending: "waiting to be allowed there", denied: "denied there", expired: "expired: not answered in time" };
  const mine = L.reqs.map((r) => `<tr><td><strong>${esc(r.name)}</strong> <span class="muted">${esc(r.address)}</span>
      <div class="muted asmall">${esc(stateTxt[r.state] || r.state)}${r.error ? ` · ${esc(r.error)}` : ""}</div></td>
      <td>${r.state === "pending" ? `<code class="vcode" title="${esc(r.name)} shows this code with the request">${esc(r.code)}</code>` : ""}</td>
      <td class="acts">${btn(r.state === "pending" ? "Cancel" : "Clear", { ncancel: r.id })}</td></tr>`);
  if (!rows.length && !mine.length) return "";
  return `<div class="panel attention">${rows.length ? `<h3 style="margin-top:0">Requests to pair ${warnTip("Allow a computer only once its code matches the one it shows. <strong>Test</strong> lets it use the machines; <strong>control</strong> lets it manage the computer too.", "before allowing")}</h3>
      <div class="scroll"><table><tbody>${rows.join("")}</tbody></table></div>` : ""}
    ${mine.length ? `<h3${rows.length ? "" : ' style="margin-top:0"'}>Asked by this computer</h3><div class="scroll"><table><tbody>${mine.join("")}</tbody></table></div>` : ""}</div>`;
}

// ---- the details of the card picked -----------------------------------------------------------
// The picked computer's details in one box: its name and buttons in the box's head, a stripe of
// its color (a node's; this computer's own; none for a computer using it), and every part of it
// below, each part's heading saying whose it is.
const sect = (head, body, color = "") => `<section class="labsect"${color ? ` style="--sc:${color}"` : ""}>
    <div class="row labdhead">${head}</div><div class="lsbody">${body}</div></section>`;
function detailHtml() {
  const [k, n] = L.sel ? L.sel.split(/:(.*)/) : ["", ""];
  if (k === "node") {
    const x = L.nodes.find((m) => m.name === n);
    if (x) return nodeDetail(x);
  }
  if (k === "paired") {
    const x = (L.p?.computers || []).find((m) => m.name === n);
    if (x) return sect(`<h2>${esc(x.name)}</h2><span class="muted">uses ${esc(L.name)}</span>`, pairedPanel(x, state.where, L.here ? "" : L.info.you));
  }
  return thisDetail();
}

// A computer paired with w ("" this computer): what it may do there, its limits, its name.
const swTitle = { test: "Test: it may lease and use the computer's machines", control: "Control: it may manage the computer (machines, images, storage, pairings, updates); includes Test" };
function pairedPanel(x, w, you = "") {
  const self = you && x.name === you;
  const sw = (k) => `<label class="switch" title="${swTitle[k]}"><input type="checkbox" data-pset="${esc(x.name)}" data-pk="${k}" data-pwhere="${esc(w)}"${self ? ' data-pself="1"' : ""} ${x[k] ? "checked" : ""}><span class="track"></span><span>${k === "test" ? "Test" : "Control"}</span></label>`;
  return `<div class="panel"><dl class="facts">
      <dt>May</dt><dd><div class="row" style="gap:14px">${sw("test")}${sw("control")}${self ? badge("this computer", "run") : ""}</div></dd>
      <dt>Paired</dt><dd>${day(x.added)}${x.device ? ` <span class="muted">· it calls itself ${esc(x.device)}</span>` : ""}</dd>
      ${limitsText(x.limits) ? `<dt>Limits</dt><dd>${esc(limitsText(x.limits))}</dd>` : ""}
    </dl><div class="row">${btn("Limits…", { plimits: x.name, pwhere: w, title: `What ${x.name} may use: VMs at once, kept VMs and storage` })}${btn("Rename", { prename: x.name, pwhere: w })}
      ${holdBtn("Unpair", { punpair: x.name, pwhere: w, confirm: `Unpair ${x.name}: it can't connect any more, and pairs again only when allowed.` })}</div></div>`;
}

// The computers paired with w, a row each: its switches and its buttons.
function pairedTable(list, w, you = "") {
  if (!list.length) return '<p class="muted">No paired computers.</p>';
  const sw = (x, k) => `<label class="switch" title="${swTitle[k]}"><input type="checkbox" data-pset="${esc(x.name)}" data-pk="${k}" data-pwhere="${esc(w)}"${you && x.name === you ? ' data-pself="1"' : ""} ${x[k] ? "checked" : ""}><span class="track"></span></label>`;
  return `<div class="panel scroll"><table><thead><tr><th>Computer</th><th>Test</th><th>Control</th><th></th></tr></thead><tbody>${list.map((x) => `<tr>
      <td><strong>${esc(x.name)}</strong>${you && x.name === you ? ` ${badge("this computer", "run")}` : ""}${x.test || x.control ? "" : ` ${badge("paused", "warn")}`}
        <div class="muted asmall">${x.device ? `${esc(x.device)} · ` : ""}paired ${day(x.added)}${limitsText(x.limits) ? ` · ${esc(limitsText(x.limits))}` : ""}</div></td>
      <td>${sw(x, "test")}</td><td>${sw(x, "control")}</td>
      <td class="acts"><div class="row">${btn("Limits…", { plimits: x.name, pwhere: w, title: `What ${x.name} may use: VMs at once, kept VMs and storage` })}${btn("Rename", { prename: x.name, pwhere: w })}
        ${holdBtn("Unpair", { punpair: x.name, pwhere: w, confirm: `Unpair ${x.name}: it can't connect any more, and pairs again only when allowed.` })}</div></td></tr>`).join("")}</tbody></table></div>`;
}

function nodeDetail(n) {
  const e = extras.get(n.name);
  const both = L.mutual(n.fingerprint);
  const colorPick = `<div class="menu left ncolor"><button class="ndotbtn" data-menu="1" title="${esc(n.name)}'s color: ${esc(n.color)}" aria-label="change ${esc(n.name)}'s color">${nodeDot(n.name)}</button>
      <div class="menuitems">${NODE_COLORS.map((c) => `<button data-setncolor="${c}" data-node="${esc(n.name)}" class="${c === n.color ? "on" : ""}"><span class="ndot" style="--nc:var(--n-${c})"></span>${c}</button>`).join("")}</div></div>`;
  const ops = n.control && n.ok ? menu([guardBtn("Update wjtest", { nupdate: n.name, title: `Send this computer's wjtest (${L.info.version}) to ${n.name}: it checks it, switches to it when nothing runs there, and starts again.` }),
    guardBtn("Restart wjtest", { nrestart: n.name, title: `Start ${n.name}'s wjtestd again (with the code installed there now), and its tray and desktop widget if they run.` })]) : "";
  const others = e?.paired ? e.paired.computers : null;
  const users = !n.control ? `<p class="muted">Only computers with control of ${esc(n.name)} see who uses it.</p>`
    : !others ? `<p class="muted">${n.ok ? "Loading…" : "Not known while it can't be reached."}</p>`
      : pairedTable(others, n.name, e.you);
  return sect(`${colorPick}<h2>${esc(n.name)}</h2><span class="muted">a node of this computer${both ? '</span><span class="muted" title="Paired both ways">· ⇅ uses this computer too' : ""}</span><span class="spacer"></span>
      <a class="btn" href="${whereLink(n.name, "")}">Its machines</a><a class="btn" href="${whereLink(n.name, "lab")}" title="Its remote access, policies and screen sharing">Its lab</a>${ops}
      ${guardBtn("Remove", { rmnode: n.name, confirm: `Remove ${n.name} from this computer's list. Active leases there end after its grace period.` })}`,
  `<div class="panel"><dl class="facts">
      <dt>State</dt><dd>${n.ok ? `${badge("online", "ok")} wjtest ${esc(n.version)}${behindBadge(n)}` : `${badge("unreachable", "bad")} <span class="muted">${esc(n.error || "")}</span>`}
        <div data-nodeop="${esc(n.name)}">${nodeOpHtml(n.name)}</div></dd>
      <dt>This computer may</dt><dd>${n.ok ? `${mayBadges(n)}${n.test || n.control ? "" : ` <span class="muted">${esc(n.name)} has paused this computer's access</span>`}` : "–"}${e?.you ? ` <span class="muted">· paired there as ${esc(e.you)}</span>` : ""}</dd>
      ${n.capacity_mb ? `<dt>Memory</dt><dd><span class="nmem">${memBar(n)}${esc(memInfo(n).text)}${n.wsl ? ' <span class="muted" title="Inside WSL2 on Windows: the memory of WSL\'s VM">WSL</span>' : ""}</span></dd>` : ""}
      <dt>Address</dt><dd><code>${esc(n.address)}</code></dd>
      <dt>Added</dt><dd>${day(n.added)}</dd>
      ${e?.nodes?.length ? `<dt>It uses</dt><dd>${e.nodes.map((m) => `<span class="labchip">${esc(m.name)}</span>`).join(" ")}</dd>` : ""}
    </dl></div>
    ${both ? `<h3>${esc(n.name)} on this computer</h3>${pairedPanel(both, "")}` : ""}
    <h3>Computers using ${esc(n.name)} ${help(`<p>Changed here with control of ${esc(n.name)}: what each paired computer may do there.</p>`)}</h3>${users}`, nodeColor(n.name));
}

// Remote access: its switch (this computer's own; a node's shown as it is there) and the address
// other computers pair with.
function accessSwitch() {
  const share = L.share || {}, on = share.on, host = (share.address || "").replace(/:\d+$/, "");
  return `<div class="panel sharepanel"><label class="switch"><input type="checkbox" id="sharing" ${on ? "checked" : ""} ${share.locked || !L.here ? "disabled" : ""}>
      <span class="track"></span><span><strong>Allow remote access</strong>${L.here ? "" : ` ${roBadge()}`}</span></label>
    ${share.locked ? '<p class="muted asmall">Set by WJTEST_LISTEN for this daemon.</p>' : ""}
    ${on ? `<p class="asmall" style="margin-bottom:0" title="Ports ${share.port} and ${share.enrol_port} (pairing) must be reachable">${badge("on", "ok")} Paired computers connect at <code>${esc(host)}</code></p>`
      : `<p class="muted asmall" style="margin-bottom:0">Off: no connections or pairing requests are accepted.${share.paired ? ` ${share.paired} paired computer${share.paired === 1 ? " keeps its" : "s keep their"} access for when it's on again.` : ""}</p>`}</div>`;
}
// Visible: found by scans on this network and taking requests to pair, for a while (as
// Bluetooth); a countdown while it is (tickVisible), and Stop.
const VISIBLE_S = 600;
const visibleLeft = () => Math.max(0, Math.round((L?.share?.visible_until || 0) - Date.now() / 1000));
const mmss = (t) => `${Math.floor(t / 60)}:${String(t % 60).padStart(2, "0")}`;
function visibleHtml() {
  if (!L.share || L.share.locked && !L.share.on) return "";
  const left = visibleLeft(), can = L.here || !L.denied;
  const X = L.here ? "this computer" : esc(L.name);
  if (left > 0) {
    return `<div class="panel labvis on"><div class="row"><span class="visdot" aria-hidden="true"></span><strong>Visible as ${esc(L.share.name || L.name)}</strong> ${help(visibleInfo(X))}
      <span class="muted asmall" id="labvisleft" title="Ends by itself, or once a computer is paired">${mmss(left)}</span><span class="spacer"></span>${can ? btn("Stop", { labvisible: "0" }) : ""}</div>
      </div>`;
  }
  return `<div class="panel labvis"><div class="row"><strong>Not visible</strong> ${help(visibleInfo(X))}
      <span class="spacer"></span>${can ? btn("Make visible", { labvisible: String(VISIBLE_S), title: L.share.on ? "For 10 minutes" : "For 10 minutes; remote access is turned on" }, "primary") : ""}</div>
    <p class="asmall muted" style="margin-bottom:0">Other computers can't find ${X} or ask to pair${L.share.on ? "" : "; making it visible turns remote access on"}.</p></div>`;
}
// What visible means, in the ⓘ beside it.
const visibleInfo = (X) => `<p>Visible for 10 minutes: other computers on the same network find ${X} in their Lab › Add a computer,
    and may ask to pair; a computer elsewhere asks by its address.</p>
  <p>Each request is allowed or denied here, after comparing its 6-digit code. Visible ends by itself, or once a computer is
    paired. Computers paired already connect whether it's visible or not.</p>`;
// The countdown, each second while visible; the page drawn again when it ends.
let visTimer = 0;
function tickVisible() {
  clearInterval(visTimer);
  if (visibleLeft() <= 0) return;
  visTimer = setInterval(() => {
    const left = visibleLeft(), el = document.getElementById("labvisleft");
    if (state.view !== "lab") { clearInterval(visTimer); return; }
    if (left <= 0) { clearInterval(visTimer); route(); return; }
    if (el) el.textContent = mmss(left);
  }, 1000);
}

const deniedHtml = () => `<div class="panel"><p style="margin-top:0"><strong>${esc(L.name)} lets this computer ${mayText(L.info)}.</strong></p>
    <p class="muted" style="margin-bottom:0">Paired there as ${esc(L.info.you || "?")}. Only computers with control of it see more.</p></div>`;

// The computer in the middle, picked on the Overview: remote access, and the other tabs.
function thisDetail() {
  const n = (L.p?.computers || []).length;
  const to = (k, label, what) => `<a class="labto" href="${link(`lab/${k}`)}"><strong>${label}</strong><span class="muted">${what}</span></a>`;
  return sect(`${L.here ? "" : nodeDot(L.name)}<h2>${esc(L.name)}</h2><span class="muted">${L.here ? "this computer" : "a node of this computer"}${L.denied ? "" : ` · ${n} paired computer${n === 1 ? "" : "s"}`}</span>`, `${accessSwitch()}${visibleHtml()}
    ${L.denied ? deniedHtml() : `${pairingHtml()}<div class="labtos">${to("browsers", "Browsers", "phones and computers that open this UI")}${to("policies", "Policies", "engines, terminal, updates, sessions")}${to("screen", "Screen", "who may see and control its desktop")}</div>`}`, nodeColor(state.where));
}

// Pairing without a request: a one-time code (once remote access is on); and the certificate
// the 6-digit codes come from.
function pairingHtml() {
  const on = L.share?.on || !L.here;
  const codes = L.p?.codes?.length ? `<span class="asmall muted">${L.p.codes.length} code${L.p.codes.length === 1 ? "" : "s"} waiting to be used</span> ${btn("Cancel", { pcodecancel: "1", pwhere: state.where })}` : "";
  return `<div class="panel labpair"><div class="row"><strong>Pairing code</strong> ${help("<p>A one-time code, valid 15 minutes: another computer pairs with it at once, without a request to allow. For scripts, or when no one is at this computer.</p>")}
      <span class="spacer"></span>${on ? `${btn("Create code", { pcode: "1", pwhere: state.where })}${btn("Create code with control", { pcode: "1", pctl: "1", pwhere: state.where })}` : '<span class="muted asmall">once remote access is on</span>'}</div>
      ${codes ? `<div class="row">${codes}</div>` : ""}<pre class="log" id="p-code" style="display:none"></pre>
    ${L.me ? `<div class="asmall muted labfp" title="The 6-digit codes shown when pairing come from it">Certificate <code>${esc(L.me.fingerprint)}</code></div>` : ""}</div>`;
}

// Policies: what reaches the computer from other computers and browsers.
function policiesHtml() {
  if (!L.sd) return `<p class="muted">${L.denied ? `Only computers with control of ${esc(L.name)} see its policies.` : "Its policies couldn't be read."}</p>`;
  return `<div id="policies">${settingsHtml(L.sd, ["policy", "guests", "engines"], !L.sd.can_change_local)}</div>`;
}

// Its screen for paired computers, below the policies (its own request: a VNC check).
async function screenPart() {
  const el = document.getElementById("labscreen");
  if (!el) return;
  const x = await api("/host/screen").catch(() => null);
  if (!x || !document.body.contains(el)) return;
  el.innerHTML = `<div class="phead" style="margin:0 0 8px"><h2 style="margin:0">Its desktop for paired computers ${help(`<p>${L.here ? "This computer" : esc(L.name)}'s own desktop, for the computers paired with it, in the Screen tab of their Running page.</p>
      <p>wjtest relays a VNC server it doesn't run itself: on Linux, x11vnc (X11) or wayvnc (Wayland) listening on 127.0.0.1;
      on macOS, Screen Sharing (System Settings › General › Sharing). A node's install can set it up. Stopping it turns the screen off.</p>`)}</h2></div>${screenSharingHtml(x, !!L.share?.on || !L.here)}`;
  wireScreenSharing();
}

// A paired computer's Test and Control switches (in the details, or a row of the list).
function wireSwitches(root) {
  root.querySelectorAll("input[data-pset]:not([data-wired])").forEach((b) => { b.dataset.wired = "1"; b.addEventListener("change", async () => {
    const name = b.dataset.pset, w = b.dataset.pwhere, body = { [b.dataset.pk]: b.checked };
    if (b.dataset.pself && !b.checked) {
      if (!confirm(`Take this computer's own ${b.dataset.pk === "test" ? "access to" : "control of"} ${w} away? Only ${w} itself, or another computer with control of it, can give it back.`)) {
        b.checked = true;
        return;
      }
      body.self = true;
    }
    b.disabled = true;
    try {
      const r = await api(`${at(w)}/paired/${encodeURIComponent(name)}`, { method: "PATCH", local: true, body });
      toast(`${r.name} may ${mayText(r)}${w ? ` on ${w}` : ""}`);
    } catch (e) { toast(e.message, true); }
    route();
  }); });
}

function wireDetail() {
  const box = document.getElementById("sharing");
  box?.addEventListener("change", async () => {
    box.disabled = true;
    try {
      const r = await api("/sharing", { method: "POST", local: true, body: { on: box.checked } });
      toast(r.on ? `remote access on: listening on ${r.address}` : "remote access off: no connections accepted");
    } catch (e) { toast(e.message, true); }
    route();
  });
  // The switches: control on turns test on, test off turns control off (the daemon does the
  // same). Taking this computer's own control of a node away: asked first.
  wireSwitches($main);
  const pol = document.getElementById("policies");
  if (pol && L.sd) wireSettings(pol, L.sd, !L.sd.can_change_local);
}

// Add a computer: which way round. To use another one: the computers visible on this network,
// scanned again every few seconds while the dialog is open, picked with a click; or its address,
// or a pairing code made there. To let another use this one: this one made visible.
const SCAN_MS = 3000;
export async function addNodeDialog() {
  const r = await dialog("Add a computer", `
    <div class="labdir" role="radiogroup">
      <label><input type="radio" name="dir" value="use" checked><span><strong>Use another computer</strong><small>its machines, here: it becomes a node of this computer</small></span></label>
      <label><input type="radio" name="dir" value="let"><span><strong>Let another computer use this one</strong><small>this computer's machines, there: it pairs with this computer</small></span></label></div>
    <div data-dir="use">
      <div class="row labscanhead"><strong>Visible on this network</strong><span class="muted asmall" id="scanstate">Looking…</span></div>
      <div class="labscan" id="labscan" role="list"></div>
      <input type="hidden" name="fp" value=""><input type="hidden" name="pport" value="">
      ${field("Or its address, or a pairing code", '<input class="text" name="what" placeholder="mac1.local, 192.168.1.20, or wjtest-pair:…" autocomplete="off">',
        "a computer elsewhere (another network, a VPN), visible there too")}
      ${field("Name", '<input class="text" name="name" placeholder="optional: lab1, mac1" autocomplete="off">', "what to call it here")}</div>
    <div data-dir="let" hidden><p class="asmall">This computer is made visible for 10 minutes${L.share?.on ? "" : ", and remote access turned on"}. Requests show here, each with a 6-digit code to compare before allowing it.</p></div>`,
  { submit: "Continue", wide: true, onOpen: (dlg) => {
    const show = () => {
      const v = dlg.querySelector("input[name=dir]:checked").value;
      dlg.querySelectorAll("[data-dir]").forEach((x) => { x.hidden = x.dataset.dir !== v; });
      dlg.querySelector("button[value=ok]").textContent = v === "let" ? "Make visible" : "Continue";
    };
    dlg.querySelectorAll("input[name=dir]").forEach((x) => x.addEventListener("change", show));
    show();
    // Typing an address: not the computer picked from the scan.
    dlg.querySelector("input[name=what]").addEventListener("input", () => { dlg.querySelector("input[name=fp]").value = ""; dlg.querySelector("input[name=pport]").value = ""; });
    dlg.querySelector("#labscan").addEventListener("click", (ev) => {
      const b = ev.target.closest("button[data-scanip]");
      if (!b || b.disabled) return;
      dlg.querySelector("input[name=what]").value = b.dataset.scanip;
      dlg.querySelector("input[name=fp]").value = b.dataset.fp;
      dlg.querySelector("input[name=pport]").value = b.dataset.pport;
      dlg.querySelector("button[value=ok]").click();
    });
    scanLoop(dlg);
  } });
  if (!r) return;
  if (r.dir === "let") { await letUse(); return; }
  const what = r.what.trim();
  if (!what) { toast("a computer to pair with: pick one found, or give its address", true); return; }
  if (/^wjtest-(pair|invite):/.test(what)) {
    const q = await api("/nodes", { method: "POST", local: true, body: { name: r.name.trim() || null, code: what } });
    toast(q.warning ? q.warning : `paired with ${q.name}`, !!q.warning);
    await loadNodes();
  } else {
    const q = await api("/nodes/requests", { method: "POST", local: true, body: { address: what, name: r.name.trim() || null,
      fingerprint: r.fp || "", ...(r.pport ? { enrol_port: Number(r.pport) } : {}) } });
    if (q.state === "approved") {
      toast(q.warning || `${q.name} has this computer paired already: added again`, !!q.warning);
      await loadNodes();
    } else {
      waitForAnswer(q);
    }
  }
  location.hash = whereLink("", "lab");
  route();
}

async function scanLoop(dlg) {
  const list = dlg.querySelector("#labscan"), st = dlg.querySelector("#scanstate");
  while (dlg.isConnected && dlg.open) {
    if (!dlg.querySelector("[data-dir=use]").hidden) {
      try {
        const found = await api("/nodes/scan", { local: true, quiet: true });
        if (!dlg.isConnected) return;
        st.textContent = found.length ? "" : "Looking…";
        list.innerHTML = found.length ? found.map((x) => {
          const here = x.node_here ? `a node here, as ${esc(x.node_here)}` : x.asked === "pending" ? "asked: waiting there" : "";
          const left = Math.max(0, Math.round(x.until - Date.now() / 1000));
          return `<button type="button" class="labscanrow" role="listitem" data-scanip="${esc(x.ip)}:${esc(String(x.port || 7311))}" data-fp="${esc(x.fingerprint)}"
              data-pport="${esc(String(x.pair_port || ""))}"${x.node_here ? " disabled" : ""}>
            <span class="lsname"><strong>${esc(x.node || x.ip)}</strong><span class="muted asmall">${esc(x.ip)} · ${esc(x.os || "")} · wjtest ${esc(x.version || "?")}</span></span>
            <span class="muted asmall">${here || `visible ${mmss(left)}`}</span>${x.node_here ? "" : '<span class="lspair">Pair</span>'}</button>`;
        }).join("") : `<div class="muted asmall labscanempty">No visible computer found yet.</div>`;
      } catch (e) {
        st.textContent = "";
        list.innerHTML = `<div class="muted asmall labscanempty">Scanning isn't possible here: ${esc(e.message)}. Its address works.</div>`;
        return;
      }
    }
    await pause(SCAN_MS);
  }
}

// After asking by address: the code to compare there, until it's answered (the request goes on
// when this is closed: its card on the map says how it ends).
function waitForAnswer(q) {
  const dlg = document.createElement("dialog");
  dlg.className = "dlg labwait";
  dlg.innerHTML = `<form method="dialog"><h3>Asked ${esc(q.name)} to pair</h3><div class="dlgbody">
      <p>On ${esc(q.name)}, allow the request once it shows the same code:</p>
      <div class="vcode labbigcode">${esc(q.code)}</div>
      <p class="muted asmall" id="waitstate">Waiting for the answer there…</p></div>
    <div class="row dlgbtns"><div class="spacer"></div><button value="close">Close</button></div></form>`;
  document.body.appendChild(dlg);
  dlg.addEventListener("close", () => dlg.remove());
  dlg.showModal();
  (async () => {
    while (dlg.isConnected) {
      await pause(2000);
      const x = (await api("/nodes/requests", { local: true, quiet: true }).catch(() => [])).find((m) => m.id === q.id);
      if (!dlg.isConnected) return;
      if (!x || x.state === "pending") continue;
      if (x.state === "approved") {
        dlg.close();
        toast(`paired: ${q.name} added`);
        await loadNodes();
        if (state.view === "lab") route();
        return;
      }
      dlg.querySelector("#waitstate").textContent = `${x.state}${x.error ? `: ${x.error}` : ""}`;
      dlg.querySelector("#waitstate").className = "asmall bad";
      return;
    }
  })();
}

// A request to pair with this computer, on whatever page is open (the Overview shows it at the
// top already): its code, and the answer.
export async function pairPrompt(e) {
  if (state.view === "lab" && !L?.tab && !state.where) return;
  if (document.querySelector("dialog[open]")) return;            // the header's Lab link counts it
  const p = await api("/paired", { local: true, quiet: true }).catch(() => null);
  const r = (p?.requests || []).find((x) => x.id === e.id);
  if (!r || document.querySelector("dialog[open]")) return;
  const dlg = document.createElement("dialog");
  dlg.className = "dlg labwait";
  dlg.innerHTML = `<form method="dialog"><h3>${esc(r.name)} asks to use this computer</h3><div class="dlgbody">
      <p class="muted asmall">${esc(r.device || r.name)} · from ${esc(r.ip || "?")}</p>
      <p>Allow it only if ${esc(r.name)} shows the same code:</p>
      <div class="vcode labbigcode">${esc(r.code)}</div></div>
    <div class="row dlgbtns"><button value="later" formnovalidate>Later</button><div class="spacer"></div>
      <button value="deny" class="bad">Deny</button><button value="allow">Allow</button><button value="control" class="primary" title="It may manage this computer too">Allow with control</button></div></form>`;
  document.body.appendChild(dlg);
  dlg.addEventListener("close", async () => {
    const v = dlg.returnValue;
    dlg.remove();
    try {
      if (v === "deny") { await api(`/paired/requests/${r.id}`, { method: "DELETE", local: true }); toast(`${r.name} denied`); }
      else if (v === "allow" || v === "control") {
        const x = await api(`/paired/requests/${r.id}/allow`, { method: "POST", local: true, body: { control: v === "control" } });
        toast(`${x.name} may ${mayText(x)} on this computer`);
      }
    } catch (err) { toast(err.message, true); }
    pairNote();
  });
  dlg.showModal();
}

// Another computer to use this one: this computer visible (remote access turned on), and the
// Overview, where its countdown and the request to come show.
async function letUse() {
  await api("/sharing/visible", { method: "POST", local: true, body: { seconds: VISIBLE_S } });
  if (location.hash === whereLink("", "lab")) route();
  else location.hash = whereLink("", "lab");
}

// ---- what's done to a node (Update wjtest, Restart wjtest), step by step ----------------------
// Shown on its card and in its details: kept here, so it outlives the page being drawn again; a
// finished one shows for two minutes.
const nodeOps = new Map();                // name -> {text, st: run | wait | ask | ok | bad, at, acts, token}
export function nodeOpHtml(name) {
  const o = nodeOps.get(name);
  if (!o || (!["run", "wait", "ask"].includes(o.st) && Date.now() - o.at > 120000)) return "";
  const mark = { run: '<span class="pspin"></span>', wait: '<span class="pspin"></span>', ok: '<span class="ook">✓</span>', ask: '<span class="oask">!</span>' }[o.st]
    || '<span class="obad">✕</span>';
  return `<div class="nodeop ${o.st}">${mark}<span>${esc(o.text)}</span>${o.acts || ""}</div>`;
}
// st "wait": under way, waiting (an update for idle), "ask": stopped for a decision; both with a
// held button (acts) to take it further (Switch now, Restart anyway).
function nodeOp(name, text, st = "run", acts = "") {
  const token = nodeOps.get(name)?.token;
  nodeOps.set(name, { text, st, at: Date.now(), acts, token });
  document.querySelectorAll(`[data-nodeop="${CSS.escape(name)}"]`).forEach((el) => { el.innerHTML = nodeOpHtml(name); });
  if (st === "ok" || st === "bad") toast(`${name}: ${text}`, st === "bad");
}
// A new operation on a computer: its token; an older one's loop sees it's been replaced and stops.
function nodeOpStart(name) {
  const token = Symbol(name);
  nodeOps.set(name, { ...(nodeOps.get(name) || {}), token });
  return token;
}
const nodeOpMine = (name, token) => nodeOps.get(name)?.token === token;
// A finished operation: the computers again, and the Lab drawn again with them, once no menu is
// open there (a menu opened meanwhile, to update the next one, stays open until it's closed).
async function nodesChanged() {
  await loadNodes();
  const page = location.hash;
  while (menuOpen()) {
    await pause(500);
    if (location.hash !== page) return;               // another page: it drew with the new list
  }
  if (state.view === "lab" && location.hash === page) route();
}

// Update wjtest on a node (its admins): this computer's wjtest sent there (POST
// /nodes/<name>/update); it's checked there and switched to when nothing runs (or now, asked),
// and its daemon starts again. Followed until it's back on it, or rolled back.
async function updateNode(name, now = false) {
  if (nodeOps.get(name)?.st === "run" && !now) { toast(`${name}: ${nodeOps.get(name).text}`); return; }
  const base = at(name);
  const token = nodeOpStart(name);
  nodeOp(name, now ? "updating now: sending this computer's wjtest…" : "updating: sending this computer's wjtest…");
  let r;
  try {
    r = await api(`${base}/update${now ? "?now=1" : ""}`, { method: "POST", local: true });
  } catch (e) {
    nodeOp(name, `not updated: ${e.message}`, "bad");
    return;
  }
  const switchNow = (busy) => guardBtn("Switch now", { nupdatenow: name, title: `Switch ${name} to it now, stopping what runs there: ${busy.join("; ")}.` });
  if (r.restart === "when idle") {
    nodeOp(name, `updating to ${r.to}: checked there, switching when nothing runs there (${r.busy.length} busy: ${r.busy[0]})`, "wait", switchNow(r.busy));
  } else {
    nodeOp(name, `updating to ${r.to}: checked there, starting again…`);
  }
  // Followed until it's back on it (an hour at most when it waits for idle).
  const end = Date.now() + (r.restart === "when idle" ? 3600000 : 180000);
  while (Date.now() < end) {
    await pause(r.restart === "when idle" ? 5000 : 2000);
    if (!nodeOpMine(name, token)) return;            // switched now: that one follows it
    let st;
    try { st = await api(`${base}/daemon/update`, { local: true, quiet: true }); } catch (_) { nodeOp(name, `updating to ${r.to}: starting again…`); continue; }
    if (st.last?.id === r.id && st.last.state === "up") { nodeOp(name, `updated: wjtest ${st.version}`, "ok"); await nodesChanged(); return; }
    if (st.last?.id === r.id && st.last.state === "rolled back") { nodeOp(name, `the new daemon didn't come up: back on ${r.from} (its wjtestd.log says why)`, "bad"); return; }
    if (st.pending?.id === r.id && st.busy?.length) nodeOp(name, `updating to ${r.to}: waiting until nothing runs there (${st.busy.length} busy: ${st.busy[0]})`, "wait", switchNow(st.busy));
    else if (st.pending?.id !== r.id) nodeOp(name, `updating to ${r.to}: starting again…`);
  }
  nodeOp(name, `not back on ${r.to} yet: wjtest doctor there says more`, "bad");
}

// Restart wjtest on a node (its admins): its wjtestd starts again with the code installed
// there, and its tray and widget if they run. Busy (jobs, leased VMs): asked first. Then
// followed until it answers again, by its start time changing.
async function restartNode(name, force = false) {
  if (nodeOps.get(name)?.st === "run") { toast(`${name}: ${nodeOps.get(name).text}`); return; }
  const base = at(name);
  const token = nodeOpStart(name);
  nodeOp(name, "restarting wjtest…");
  let r;
  try {
    r = await api(`${base}/daemon/restart${force ? "?force=1" : ""}`, { method: "POST", local: true });
  } catch (e) {
    if (e.status === 409 && /busy/.test(e.message)) {
      const what = e.message.replace(/^busy; restarting now stops these:\s*/, "").split("\n").filter(Boolean);
      nodeOp(name, `not restarted: busy (${what.length}: ${what[0] || ""})`, "ask",
        guardBtn("Restart anyway", { nrestartforce: name, title: `Restart ${name} now, stopping: ${what.join("; ")}.` }));
      return;
    }
    nodeOp(name, `not restarted: ${e.message}`, "bad");
    return;
  }
  const t0 = Date.now();
  while (Date.now() - t0 < 90000) {
    await pause(1500);
    if (!nodeOpMine(name, token)) return;
    try {
      const i = await api(`${base}/info`, { local: true, quiet: true });
      if (i.started && i.started !== r.started) { nodeOp(name, `restarted: wjtest ${i.version}`, "ok"); await nodesChanged(); return; }
    } catch (_) { /* still restarting */ }
  }
  nodeOp(name, "no answer for 90 seconds since its restart: wjtest doctor there says more", "bad");
}

// ---- a paired computer's own limits -----------------------------------------------------------
const LIMITS = [["vms", "VMs at once", "VMs", "Leased VMs at the same time"],
  ["kept", "Kept VMs", "VMs", "Kept until discarded"], ["kept_gb", "Kept storage", "GiB", "Kept VMs and saved layers together"]];
const LIMIT_WORDS = { vms: (n) => (n ? `${n} VM${n === 1 ? "" : "s"} at once` : "any number of VMs"),
  kept: (n) => (n ? `${n} kept VM${n === 1 ? "" : "s"}` : "any number of kept VMs"), kept_gb: (n) => (n ? `${n} GiB kept` : "unlimited kept storage") };
const limitsText = (lim) => LIMITS.filter(([k]) => lim?.[k] != null).map(([k]) => LIMIT_WORDS[k](lim[k])).join(", ");

// Limits… on a paired computer: its own limits, each empty for that computer's default.
async function limitsDialog(name, w) {
  const p = await api(`${at(w)}/paired`, { local: true });
  const x = p.computers.find((r) => r.name === name);
  if (!x) return;
  const fld = ([k, label, unit, what]) => {
    const d = p.defaults[k];
    const off = k !== "vms" && x.control;            // kept limits: not for computers with control
    return `<div class="limrow"><div class="limk"><strong>${esc(label)}</strong>
        <small>${off ? "Not applied while it has control" : esc(what)} · default ${d ? `${esc(String(d))} ${unit}` : "no limit"}</small></div>
      <span class="snum"><input type="number" name="${k}" min="0" step="${k === "kept_gb" ? "any" : "1"}" value="${x.limits?.[k] ?? ""}"
        placeholder="${d ? esc(String(d)) : "—"}" aria-label="${esc(label)}"><span class="sunit">${esc(unit)}</span></span></div>`;
  };
  const r = await dialog(`Limits for ${name}${w ? ` on ${w}` : ""}`, `<div class="limrows">${LIMITS.map(fld).join("")}</div>
    <p class="limnote">Empty: the computer's default (Settings › System › Limits). 0: no limit.</p>`, { submit: "Save" });
  if (!r) return;
  const limits = Object.fromEntries(LIMITS.map(([k]) => [k, r[k].trim() === "" ? null : Number(r[k])]));
  const bad = LIMITS.find(([k]) => limits[k] != null && !(limits[k] >= 0));
  if (bad) { toast(`${bad[1]}: 0 or more`, true); return; }
  const row = await api(`${at(w)}/paired/${encodeURIComponent(name)}`, { method: "PATCH", local: true, body: { limits } });
  toast(limitsText(row.limits) ? `${name}: ${limitsText(row.limits)}` : `${name}: the computer's defaults`);
  route();
}

// The Lab's buttons (theme.js passes them on): requests, pairings and nodes. A pairing's are
// the computer's in data-pwhere ("" this computer, else a node of it).
export async function nodeAction(d) {
  const w = d.pwhere || "";
  try {
    if (d.labaccess) {
      await letUse();
    } else if (d.labvisible !== undefined) {
      const x = await api("/sharing/visible", { method: "POST", body: { seconds: Number(d.labvisible) } });
      toast(x.visible_until ? `${x.name} is visible for 10 minutes` : `${x.name} isn't visible any more`);
      route();
    } else if (d.ncancel) {
      await api(`/nodes/requests/${d.ncancel}`, { method: "DELETE", local: true });
      route();
    } else if (d.nrestart) {
      restartNode(d.nrestart);
    } else if (d.nupdateall) {
      d.nupdateall.split(" ").filter(Boolean).forEach((name) => updateNode(name));   // each followed on its card
    } else if (d.nupdate) {
      updateNode(d.nupdate);
    } else if (d.nupdatenow) {
      updateNode(d.nupdatenow, true);
    } else if (d.nrestartforce) {
      restartNode(d.nrestartforce, true);
    } else if (d.rmnode) {
      await api(`/nodes/${encodeURIComponent(d.rmnode)}`, { method: "DELETE", local: true });
      toast(`${d.rmnode} removed`);
      extras.delete(d.rmnode);
      await loadNodes();
      location.hash = whereLink("", "lab");
      route();
    } else if (d.pallow) {
      const r = await api(`${at(w)}/paired/requests/${d.pallow}/allow`, { method: "POST", local: true, body: { control: d.pctl === "1" } });
      toast(`paired with ${r.name}: it may ${mayText(r)}${w ? ` on ${w}` : ""}`);
      route();
    } else if (d.pdeny) {
      await api(`${at(w)}/paired/requests/${d.pdeny}`, { method: "DELETE", local: true });
      toast("denied");
      route();
    } else if (d.pcode) {
      const r = await api(`${at(w)}/paired/code`, { method: "POST", local: true, body: { control: d.pctl === "1" } });
      const pre = document.getElementById("p-code");
      pre.style.display = "";
      pre.textContent = `valid 15 minutes, once (${r.control ? "test and control" : "test"}). On the other computer, Lab › Add a computer with:\n\n${r.code}\n\nor: wjtest pair ${r.code}`;
    } else if (d.pcodecancel) {
      await api(`${at(w)}/paired/code`, { method: "DELETE", local: true });
      route();
    } else if (d.plimits) {
      await limitsDialog(d.plimits, w);
    } else if (d.prename) {
      const r = await dialog(`Rename ${d.prename}`, field("Name", `<input class="text" name="name" value="${esc(d.prename)}" autocomplete="off">`,
        "lowercase letters, digits, _ . -"), { submit: "Rename" });
      if (!r || !r.name.trim() || r.name.trim() === d.prename) return;
      await api(`${at(w)}/paired/${encodeURIComponent(d.prename)}`, { method: "PATCH", local: true, body: { name: r.name.trim() } });
      route();
    } else if (d.punpair) {
      await api(`${at(w)}/paired/${encodeURIComponent(d.punpair)}`, { method: "DELETE", local: true });
      toast(`${d.punpair} unpaired${w ? ` from ${w}` : ""}`);
      route();
    }
  } catch (e) { toast(e.message, true); }
}
