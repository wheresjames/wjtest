// wjtest's web UI: Machines › Networks: the networks made on this computer, who is on them and the faults in force; and the
// name of its network beside each VM, container and group elsewhere. (ui/app.js loads the modules.)
import { $main, link, state } from "./core.js";
import { api, esc, menuOpen, toast } from "./helpers.js";
import { badge, btn, copyCmd, guardBtn, pageHead, whereLink } from "./screentools.js";
import { compIco, hubNetsCount, sico } from "./machines.js";
import { menu } from "./hardware.js";
import { kindTag, menuSep } from "./views.js";
import { containerLink } from "./containers.js";
import { dialog, startVm } from "./workbench.js";
import { routeLeft, routeNow } from "./routing.js";

const PAGE = "#/machines/networks";
// The networks with members here (GET /networks): those made on this computer, and the parts other computers have here.
// Always this computer's own list: another one doesn't tell of its networks. null: not for this browser (a paired device).
let nets = [];
export async function netsLoad() {
  try { nets = await api("/networks", { local: true, quiet: true }); } catch (e) { if (e.status === 403) nets = null; }
  return nets || [];
}
const mine = () => (nets || []).filter((n) => !n.hub);
export const netsShown = () => nets !== null;
export const netsCountHtml = () => (mine().length ? `<span class="badge navcount runcount" title="${mine().length} up">${mine().length}</span>` : "");

// The network something on computer w ("": this one) is on, as a small link, or "": a VM by its ref, a container by its name.
const chip = (n) => (n.hub ? `<span class="netchip" title="A network made on ${esc(n.hub)}">${sico("network")}${esc(n.name)}</span>`
  : `<a class="netchip" href="${PAGE}" title="On the network ${esc(n.name)}">${sico("network")}${esc(n.name)}</a>`);
const at = (w) => w || "local";
export function netChip(w, on) {
  const n = (nets || []).find((x) => x.members.some((m) => m.on === on && m.at === at(w)));
  return n ? chip(n) : "";
}
// A group's (groups.js): not its own network, which has its name.
export function groupChip(w, g) {
  const n = (nets || []).find((x) => !x.own && x.members.some((m) => m.group === g.name && m.at === at(w)) && (w || (x.hub || "") === g.from));
  return n ? chip(n) : "";
}

// ---- Machines › Docker › Networks: every network of the engine, wjtest's and others' --------------------------
export async function engineNets() {
  try { return (await Promise.all([api("/docker/networks", { quiet: true }), netsLoad()]))[0]; } catch (e) { return { error: e.message }; }
}
// The VMs of this computer on a network of wjtest's: on its switch, which the engine doesn't know of.
const vmsOn = (n) => ((state.where ? [] : nets || []).find((x) => x.name === n.wjtest && (x.hub || "") === n.hub)?.members || [])
  .filter((m) => m.kind === "vm" && m.at === "local" && m.on);
export function engineNetsHtml(list) {
  if (!Array.isArray(list)) return `<div class="panel">${badge("error", "bad")} ${esc(list?.error || "")}</div>`;
  if (!list.length) return '<div class="panel empty">No networks.</div>';
  const rows = list.map((n) => {
    const vms = vmsOn(n), all = n.containers.length + vms.length;
    const open = !n.hub && !state.where && mine().some((x) => x.name === n.wjtest);
    const running = n.containers.filter((c) => c.state === "running").length;
    const name = `<strong class="mono">${esc(n.name)}</strong>`;
    const tags = [n.wjtest ? badge("wjtest", "live") : "", n.built_in ? badge("built in", "") : "", n.internal ? badge("no way out", "") : ""].join(" ");
    const of = n.wjtest ? `network ${esc(n.wjtest)}${n.hub ? ` from ${esc(n.hub)}` : ""}` : n.project ? `Compose project ${esc(n.project)}` : "";
    const last = (k) => (k === all - 1 ? "└" : "├");
    const row = (k, tag, what, note, st, ip) => `<tr class="sub d1"><td><span class="ctree">${last(k)}</span> ${tag} ${what}${note ? ` <span class="muted">· ${esc(note)}</span>` : ""}</td>
      <td>${st ? badge(st, LIVE[st] ?? "") : ""}</td><td class="mono muted">${esc(ip)}</td></tr>`;
    return `<tr class="oimage" data-enginenet="${esc(n.name)}"><td>${sico("network")} ${open ? `<a href="${PAGE}" title="Its members and faults">${name}</a>` : name} ${tags}${of ? ` <span class="muted">${of}</span>` : ""}</td>
      <td class="muted">${!all ? "not in use" : n.containers.length ? `${running} of ${n.containers.length} running` : ""}</td><td class="mono muted">${esc([n.driver, ...n.subnets].filter(Boolean).join(" · "))}</td></tr>${
      n.containers.map((c, k) => row(k, kindTag("container", "container"), containerLink(c.name, `<strong>${esc(c.name)}</strong>`),
        c.shares ? `shares ${c.shares}'s` : c.project && c.project !== n.project ? c.project : "", c.state, c.ip)).join("")}${
      vms.map((m, k) => row(n.containers.length + k, kindTag("instance", "vm"), `<a href="${link(`running/vm/${m.on.split("/").map(encodeURIComponent).join("/")}`)}"><strong>${esc(m.on)}</strong></a>`,
        m.name, "", m.ip)).join("")}`;
  }).join("");
  return `<div class="panel"><div class="scroll"><table class="otable ctable enginenets"><thead><tr><th>Network, container</th><th>State</th><th>Address</th></tr></thead><tbody>${rows}</tbody></table></div></div>`;
}

// ---- the page --------------------------------------------------------------------------------------------
const SEEN = {};                         // a network's state (GET /networks/<name>), as last answered; {error} when it didn't
const LIVE = { running: "live", paused: "warn", stopped: "", unknown: "warn" };
const what = (m) => (m.kind === "node" ? `group ${m.group}` : m.kind === "vm" ? "VM" : m.kind);
const hours = (t) => { const h = Math.max(0, t - Date.now() / 1000) / 3600; return h >= 1 ? `${h.toFixed(1)} h left` : `${Math.ceil(h * 60)} min left`; };
const faults = (m) => m.faults.split(", ").filter(Boolean);

function memberRow(n, m) {
  const w = m.computer === "local" ? "" : m.computer;
  const page = !m.on ? "" : m.kind === "vm" ? `running/vm/${m.on.split("/").map(encodeURIComponent).join("/")}` : `running/container/${encodeURIComponent(m.on)}`;
  const down = faults(m).includes("netdown"), slow = faults(m).filter((f) => f.includes("="));
  const d = { netof: n.network, netwho: m.name };
  // A test's own container has no name in the steps: its faults can't be set.
  const acts = m.test ? "" : (down ? btn("Reconnect", { ...d, netfault: `netup ${m.name}` }, "small") : btn("Disconnect", { ...d, netfault: `netdown ${m.name}` }, "small"))
    + (slow.length ? btn("Clear delay and loss", { ...d, netfault: `net ${m.name} ok` }, "small") : "");
  return `<div class="ldrow netrow" data-member="${esc(m.name)}">${sico(m.kind === "vm" ? "qemu" : m.kind === "terminal" ? "terminal" : "docker")}
    ${badge(m.state, LIVE[m.state] ?? "bad")}${page ? `<a href="${whereLink(w, page)}"><strong>${esc(m.name)}</strong></a>` : `<strong>${esc(m.name)}</strong>`}
    <span class="muted">${esc(what(m))}<span class="mono">${esc(m.ip)}</span></span>
    ${faults(m).map((f) => badge(f === "netdown" ? "disconnected" : f, "warn")).join("")}<span class="netacts">${acts}</span></div>`;
}
function netHtml(name, own, vms) {
  const s = SEEN[name];
  const title = `${sico("network")}<strong>${esc(name)}</strong>${own ? badge("group's own", "") : ""}`;
  if (!s) return `<section class="rcomp ldcomp" data-net="${esc(name)}"><div class="rchead">${title}<span class="muted">asking…</span></div></section>`;
  if (!s.members) return `<section class="rcomp ldcomp" data-net="${esc(name)}"><div class="rchead">${title}${badge("no state", "bad")}<span class="muted">${esc(s.error)}</span><span class="spacer"></span>${menu([removeBtn(name, own, [])])}</div></section>`;
  const n = s;
  const split = n.split.filter((x) => x.length);
  const facts = [n.range, `${n.members.length} member${n.members.length === 1 ? "" : "s"}`, n.internal ? "no way out" : "", hours(n.expires)].filter(Boolean).join(" · ");
  const comps = [...new Set(["local", ...Object.keys(n.links), ...n.members.map((m) => m.computer)])]
    .filter((c) => c !== "local" || n.members.some((m) => m.computer === "local") || Object.keys(n.links).length);
  const several = comps.length > 1;
  const link = (c) => { const l = n.links[c]; return !l || (c === "local" && l.up) ? "" : `<span title="${esc(l.why || "")}">${badge(l.up ? "connected" : "connection lost", l.up ? "ok" : "bad")}</span>`; };
  const comp = (c) => {
    const w = c === "local" ? "" : c, of = n.members.filter((m) => m.computer === c);
    return `${several ? `<div class="ldrow nethead">${compIco(w)}<strong>${esc(w || state.info?.name || "this computer")}</strong>${link(c)}</div>` : ""}
      ${of.map((m) => memberRow(n, m)).join("") || (several ? '<div class="ldrow ldidle"><span class="muted">no members</span></div>' : "")}`;
  };
  const start = vms.length ? `<div class="menu"><button data-menu="1" aria-haspopup="menu">Start a VM ▾</button><div class="menuitems">${
    vms.map((g) => btn(g.guest, { netvm: name, guest: g.guest })).join("")}</div></div>`
    : '<button disabled title="No Linux machine built here can join a network">Start a VM</button>';
  return `<section class="rcomp ldcomp" data-net="${esc(name)}">
    <div class="rchead">${title}<span class="muted">${esc(facts)}</span><span class="spacer"></span>${start}
      ${n.members.filter((m) => !m.test).length > 1 ? btn("Split…", { netsplit: name }) : ""}${split.length ? btn("Heal", { netof: name, netfault: "heal", title: "Ends the split" }) : ""}
      ${menu([copyCmd("Copy state command", `wjtest network ps ${name}`), menuSep, copyCmd("Copy removal command", own ? `wjtest group down ${name}` : `wjtest network down ${name}`), removeBtn(name, own, n.members)])}</div>
    ${n.error ? `<div class="ldrow">${badge("incomplete", "warn")}<span class="muted">${esc(n.error)}</span></div>` : ""}
    ${split.length ? `<div class="ldrow">${badge("split", "warn")}<span class="netsides">${split.map((x) => `<span>${x.map(esc).join(", ")}</span>`).join('<b aria-label="cut off from">|</b>')}</span></div>` : ""}
    ${comps.map(comp).join("") || '<div class="ldrow ldidle"><span class="muted">no members</span></div>'}</section>`;
}

// Its groups go with it; anything else on it goes on without it.
function removeBtn(name, own, members) {
  const groups = [...new Set(members.filter((m) => m.group && !m.test).map((m) => m.group))], others = members.filter((m) => !m.group && !m.test).map((m) => m.name);
  const what = own ? `Removes the group ${name} and its network.`
    : [`Removes ${name}${groups.length ? ` and the group${groups.length === 1 ? "" : "s"} ${groups.join(", ")}` : ""}.`, others.length ? `${others.join(", ")} ${others.length === 1 ? "is" : "are"} disconnected.` : ""].filter(Boolean).join(" ");
  return guardBtn(own ? "Remove group" : "Remove", { netdown: name, confirm: what });
}

export async function viewNetworks(t) {
  state.targets = t;
  const me = routeNow();
  const vms = t.vms.filter((g) => g.joins && g.image && startOn(g));
  let shown = null;
  const paint = () => {
    if (routeLeft(me) || menuOpen()) return;
    const list = mine();
    const html = list.map((n) => netHtml(n.name, n.own, vms)).join("")
      || `<div class="panel empty">No network is up.<br>${copyCmd("Copy start command", "wjtest network up lan")}</div>`;
    if (html === shown) return;              // what is pointed at or focused stays
    shown = html;
    $main.innerHTML = `${pageHead("Networks", { small: "made on this computer" })}<div class="labwrap">${html}</div>`;
  };
  let asking = false;
  const draw = async () => {
    if (asking) return;
    asking = true;
    try {
      await netsLoad();
      hubNetsCount();
      Object.keys(SEEN).filter((k) => !mine().some((n) => n.name === k)).forEach((k) => delete SEEN[k]);
      paint();
      await Promise.all(mine().map(async ({ name }) => {
        try { SEEN[name] = await api(`/networks/${encodeURIComponent(name)}`, { local: true, quiet: true }); } catch (e) { SEEN[name] = { error: e.message }; }
        paint();
      }));
    } finally { asking = false; }
  };
  state.refresh = draw;
  // What a command does to a network sends no event.
  state.timers.push(setInterval(() => { if (!document.hidden && !routeLeft(me)) draw(); }, 5000));
  await draw();
}

// ---- what can be done -------------------------------------------------------------------------------------
async function fault(name, text) {
  await api(`/networks/${encodeURIComponent(name)}`, { method: "PATCH", local: true, body: { fault: text } });
}
// The sides of a split: each member on one, or on neither (it reaches both).
async function split(name) {
  const s = SEEN[name], members = s.members.filter((m) => !m.test).map((m) => m.name), now = s.split;
  const sideOf = (m) => { const i = now.findIndex((x) => x.includes(m)); return i < 0 ? "" : i ? "2" : "1"; };
  const f = await dialog(`Split ${name}`, `<table class="netsplit"><thead><tr><th></th><th>Side 1</th><th>Side 2</th><th>Reaches both</th></tr></thead><tbody>
    ${members.map((m) => `<tr><th>${esc(m)}</th>${["1", "2", ""].map((v) =>
      `<td><input type="radio" name="side:${esc(m)}" value="${v}" aria-label="${esc(m)}: ${v ? `side ${v}` : "reaches both"}"${sideOf(m) === v ? " checked" : ""}></td>`).join("")}</tr>`).join("")}</tbody></table>`,
  { submit: "Split", onOpen: (dlg) => {
    const ok = dlg.querySelector("button[value=ok]");
    const check = () => { ok.disabled = !["1", "2"].every((v) => dlg.querySelector(`input[value="${v}"]:checked`)); ok.title = ok.disabled ? "Each side needs a member" : ""; };
    dlg.addEventListener("change", check);
    check();
  } });
  const side = (v) => members.filter((m) => f[`side:${m}`] === v).join(",");
  return f ? `split ${side("1")} ${side("2")}` : "";
}
// The disk a new VM starts on: the current setup.
const startOn = (g) => (g.disks || []).find((x) => x.kind === "setup" && x.version === g.image && x.spec)?.spec || "";

export function start() {
  document.addEventListener("click", async (ev) => {
    const el = ev.target.closest("[data-netfault],[data-netsplit],[data-netvm],[data-netdown]");
    if (!el || !$main.contains(el)) return;
    const d = el.dataset;
    if (d.netvm) {
      const g = state.targets.vms.find((x) => x.guest === d.guest);
      await startVm(g.guest, startOn(g), "", d.netvm);
      return;
    }
    if (d.netdown) {
      el.disabled = true;
      toast(`removing ${d.netdown}…`);
      try { await api(`/networks/${encodeURIComponent(d.netdown)}`, { method: "DELETE", local: true }); toast(`removed ${d.netdown}`); } catch (e) { toast(e.message, true); }
      el.disabled = false;
      if (state.refresh) await state.refresh();
      return;
    }
    const name = d.netof || d.netsplit;
    const text = d.netsplit ? await split(name) : d.netfault;
    if (!text) return;
    el.disabled = true;
    try { await fault(name, text); } catch (e) { toast(e.message, true); }
    el.disabled = false;
    if (state.refresh) await state.refresh();
  });
}
