// wjtest's web UI: Settings: a sidebar of sections. (ui/app.js loads the modules.)
import { $main, link, state } from "./core.js";
import { api, esc, toast } from "./helpers.js";
import { badge, btn, guardBtn, help, holdBtn, left, pageHead, whereLink } from "./screentools.js";
import { compIco, hubComputers, hubFolds, hubSide, sico } from "./machines.js";
import { roBadge, screenSharingHtml, sharingTabs, viewDevices, viewDownloads, viewNode, viewNodes, wireScreenSharing } from "./errors.js";
import { route } from "./routing.js";
import { dialog, field } from "./workbench.js";
import { markTheme, themeButtons } from "./theme.js";
import { settingsHtml, wireSettings } from "./limits.js";

// ---- Settings: a sidebar of sections (as the Machines page's) -------------------------------
// This computer's list of remote computers and this browser's look, once; then a group for each
// computer of the lab with what's set on it: System, Storage (its downloads), Access (who may use
// it), Screen sharing, Paired devices. Errors at the end (the header's mark, a page of its own).
const SET_LOCAL = [["remote", "Remote computers"], ["appearance", "Appearance"]];
const SET_EACH = [["system", "System"], ["storage", "Storage"], ["access", "Access"], ["devices", "Paired devices"]];
function settingsSideHtml(section) {
  const comps = hubComputers();
  const folds = hubFolds();
  const one = (w, k, l, cur) => `<a class="hubitem${cur ? " on" : ""}" href="${whereLink(w, `settings/${k}`)}">${sico(k)}${esc(l)}</a>`;
  const group = (w) => {
    const cur = w === state.where && SET_EACH.some(([k]) => k === section);
    const folded = comps.length > 3 && !cur && (folds[`set:${w}`] ?? true);
    const name = w || state.info?.node || "this computer";
    return `<div class="hubgrp${cur ? " cur" : ""}${folded ? " folded" : ""}">
      <div class="hubghead"><button type="button" class="hubfold" data-hubfold="set:${esc(w)}" aria-expanded="${!folded}"${cur ? " disabled" : ""}>▾</button>
        <span class="hubgtitle">${compIco(w)}<span class="hubgname">${esc(name)}${w ? "" : ' <small class="muted">this computer</small>'}</span></span></div>
      <nav class="hubnav">${SET_EACH.map(([k, l]) => one(w, k, l, w === state.where && k === section)).join("")}</nav></div>`;
  };
  return `<div class="hubhead">Settings</div>
    <nav class="hubnav">${SET_LOCAL.map(([k, l]) => one("", k, l, k === section && !state.where)).join("")}</nav><div class="hubsep"></div>
    ${comps.map(group).join("")}<div class="hubsep"></div>
    <nav class="hubnav"><a class="hubitem" href="#/errors">${sico("errors")}Errors<span class="spacer"></span>${(() => { const n = Number(document.getElementById("errcount")?.textContent) || 0; return n ? `<span class="badge bad navcount">${n}</span>` : ""; })()}</a></nav>`;
}
export async function viewSettings(section, sub = "") {
  if (section === "screen") { location.replace(link("settings/access")); return; }     // the screen's settings: on Access
  const all = [...SET_LOCAL, ...SET_EACH].map(([k]) => k);
  if (!all.includes(section)) section = (state.nodes || []).length && !state.where ? "remote" : "system";
  // Remote computers and Appearance are this computer's and this browser's.
  if (SET_LOCAL.some(([k]) => k === section) && state.where) { location.replace(whereLink("", `settings/${section}`)); return; }
  const side = document.getElementById("hubside");
  side.innerHTML = settingsSideHtml(section);
  hubSide("settings");
  side.hidden = false;
  return ({ remote: viewNodes, appearance: viewAppearance, system: () => viewNode(sub), storage: viewDownloads, access: viewPeople,
    devices: viewDevices })[section]();
}
// Settings › Appearance: this browser's theme (kept in it; its other tabs follow).
function viewAppearance() {
  $main.innerHTML = `${pageHead("Appearance", { info: "This browser's own choice, kept in it: other tabs of the browser follow it." })}
    <div class="panel"><div class="fld"><span>Theme</span>
      <span class="themeseg" role="group" aria-label="Theme">${themeButtons(true)}</span>
      <small class="muted">Auto is light or dark as the system is, and changes with it.</small></div></div>`;
  markTheme();
}

// What's being done to a remote computer (Update wjtest…, Restart wjtest…), step by step, in
// its row on Settings › Remote computers: kept here, so it outlives the page being drawn again;
// a finished one shows for two minutes.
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
  const el = document.querySelector(`[data-nodeop="${CSS.escape(name)}"]`);
  if (el) el.innerHTML = nodeOpHtml(name);
  if (st === "ok" || st === "bad") toast(`${name}: ${text}`, st === "bad");
}
// A new operation on a computer: its token; an older one's loop sees it's been replaced and stops.
function nodeOpStart(name) {
  const token = Symbol(name);
  nodeOps.set(name, { ...(nodeOps.get(name) || {}), token });
  return token;
}
const nodeOpMine = (name, token) => nodeOps.get(name)?.token === token;
const pause = (ms) => new Promise((ok) => setTimeout(ok, ms));

// Update wjtest… on a remote computer (its admins): this computer's wjtest sent there
// (POST /nodes/<name>/update); it's checked there and switched to when nothing runs (or now,
// asked), and its daemon starts again. Followed until it's back on it, or rolled back.
async function updateNode(name, now = false) {
  if (nodeOps.get(name)?.st === "run" && !now) { toast(`${name}: ${nodeOps.get(name).text}`); return; }
  const at = `/nodes/${encodeURIComponent(name)}`;
  const token = nodeOpStart(name);
  nodeOp(name, now ? "updating now: sending this computer's wjtest…" : "updating: sending this computer's wjtest…");
  let r;
  try {
    r = await api(`${at}/update${now ? "?now=1" : ""}`, { method: "POST", local: true });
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
    try { st = await api(`${at}/daemon/update`, { local: true, quiet: true }); } catch (_) { nodeOp(name, `updating to ${r.to}: starting again…`); continue; }
    if (st.last?.id === r.id && st.last.state === "up") { nodeOp(name, `updated: wjtest ${st.version}`, "ok"); await loadNodes(); if (state.view === "settings") route(); return; }
    if (st.last?.id === r.id && st.last.state === "rolled back") { nodeOp(name, `the new daemon didn't come up: back on ${r.from} (its wjtestd.log says why)`, "bad"); return; }
    if (st.pending?.id === r.id && st.busy?.length) nodeOp(name, `updating to ${r.to}: waiting until nothing runs there (${st.busy.length} busy: ${st.busy[0]})`, "wait", switchNow(st.busy));
    else if (st.pending?.id !== r.id) nodeOp(name, `updating to ${r.to}: starting again…`);
  }
  nodeOp(name, `not back on ${r.to} yet: wjtest doctor there says more`, "bad");
}

// Restart wjtest… on a remote computer (its admins): its wjtestd starts again with the code
// installed there, and its tray and widget if they run. Busy (jobs, leased VMs): asked first.
// Then followed until it answers again, by its start time changing.
async function restartNode(name, force = false) {
  if (nodeOps.get(name)?.st === "run") { toast(`${name}: ${nodeOps.get(name).text}`); return; }
  const at = `/nodes/${encodeURIComponent(name)}`;
  const token = nodeOpStart(name);
  nodeOp(name, "restarting wjtest…");
  let r;
  try {
    r = await api(`${at}/daemon/restart${force ? "?force=1" : ""}`, { method: "POST", local: true });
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
      const i = await api(`${at}/info`, { local: true, quiet: true });
      if (i.started && i.started !== r.started) { nodeOp(name, `restarted: wjtest ${i.version}`, "ok"); await loadNodes(); if (state.view === "settings") route(); return; }
    } catch (_) { /* still restarting */ }
  }
  nodeOp(name, "no answer for 90 seconds since its restart: wjtest doctor there says more", "bad");
}

// "Add a computer…": pairs with it by its address (it's allowed there after comparing the code
// both sides show), or by a pairing code made there.
export async function addNodeDialog() {
  const r = await dialog("Add a computer", `
    ${field("Address, or pairing code", '<input class="text" name="what" placeholder="mac1.local, 192.168.1.20, or wjtest-pair:…" autocomplete="off">',
      "the computer's name or IP address on the network; it must have remote access on (its Settings › Access)")}
    ${field("Name", '<input class="text" name="name" placeholder="optional: lab1, mac1" autocomplete="off">', "what to call it here")}
    <p class="muted asmall">That computer shows the request with a 6-digit code, and allows it once the code matches the one shown here.
      A pairing code (from its Settings › Access) pairs at once.</p>`,
  { submit: "Pair", onOpen: (dlg) => dlg.querySelector("input[name=what]").focus() });
  if (!r) return;
  const what = r.what.trim();
  if (!what) { toast("the computer's address", true); return; }
  if (/^wjtest-(pair|invite):/.test(what)) {
    const q = await api("/nodes", { method: "POST", local: true, body: { name: r.name.trim() || null, code: what } });
    toast(q.warning ? q.warning : `paired with ${q.name}`, !!q.warning);
    await loadNodes();
  } else {
    const q = await api("/nodes/requests", { method: "POST", local: true, body: { address: what, name: r.name.trim() || null } });
    toast(`asked ${q.address} to pair; verification code ${q.code}`);
  }
  route();
}

// Settings › Access, its last part: the computer's own screen (who may see and control it, who
// has control, its VNC server).
async function screenPanel() {
  const x = await api("/host/screen").catch(() => null);
  if (!x) return "";
  return `<div class="phead" style="margin:18px 0 8px"><h2 style="margin:0">Screen ${help(`<p>${state.where ? esc(state.where) : "This computer"}'s own desktop, for the computers paired with it, in the Screen tab of their Running page.</p>
      <p>wjtest relays a VNC server it doesn't run itself: on Linux, x11vnc (X11) or wayvnc (Wayland) on 127.0.0.1, e.g.
      <code>x11vnc -display :0 -localhost -forever -rfbauth ~/.vnc/passwd</code>; on macOS, System Settings › General › Sharing › Screen Sharing
      (<code>sudo wjtest node install --screen</code> on a node). Stopping it turns the screen off.</p>`)}</h2></div>${screenSharingHtml(x, true)}`;
}
// Settings › Access: remote access on or off, then the computers paired with this one (or with
// the node picked, one this computer has control of): each with its two switches, Test and
// Control, changed at any time. Requests to pair at the top, with their codes.
const mayText = (x) => x.control ? "test and control" : x.test ? "test" : "nothing (paused)";
async function viewPeople() {
  const info = await api("/info");
  // Remote access: changed on this computer only (through a node it could cut off whoever flips
  // it). A remote computer's is shown as it is there: on, since that's how it's reached.
  const share = await api("/sharing", { local: !state.where });
  const on = share.on;
  const host = (share.address || "").replace(/:\d+$/, "");
  const switchPanel = `<div class="panel sharepanel">
      <label class="switch"><input type="checkbox" id="sharing" ${on ? "checked" : ""} ${share.locked || state.where ? "disabled" : ""}>
        <span class="track"></span><span><strong>Allow remote access</strong>${state.where ? ` ${roBadge()}` : ""}</span></label>
      ${share.locked ? '<p class="muted asmall">Set by WJTEST_LISTEN for this daemon.</p>' : ""}
      ${on ? `<p class="asmall" style="margin-bottom:0" title="Ports ${share.port} and ${share.enrol_port} (pairing) must be reachable">${badge("on", "ok")} Other computers pair with it at <code>${esc(host)}</code> (their Settings › Remote computers › Add a computer)</p>`
        : `<p class="muted asmall" style="margin-bottom:0">Off: no connections or pairing requests are accepted.${share.paired ? ` ${share.paired} paired computer${share.paired === 1 ? " keeps its" : "s keep their"} access for when it's on again.` : ""}</p>`}</div>`;
  if (state.where && !info.control) {
    $main.innerHTML = `${sharingTabs("people")}${switchPanel}
      <div class="phead" style="margin:18px 0 8px"><h2 style="margin:0">Paired computers</h2></div><div class="panel"><div class="empty">
      <p style="margin-top:0"><strong>${esc(state.where)} lets this computer ${mayText(info)}.</strong></p>
      <p class="muted">Paired as ${esc(info.you || "?")}. Only computers with control of ${esc(state.where)} manage its pairings.</p></div></div>
      ${await screenPanel()}`;
    return;
  }
  const [p, sd] = await Promise.all([api("/paired"), api("/settings")]);
  pairedDefaults = p.defaults;
  pairedRows = p.computers;
  const sw = (x, k) => `<label class="switch" title="${k === "test" ? "Test: it may lease and use this computer's machines" : "Control: it may manage this computer (machines, images, storage, pairings, updates); includes Test"}">
      <input type="checkbox" data-pset="${esc(x.name)}" data-pk="${k}" ${x[k] ? "checked" : ""}><span class="track"></span></label>`;
  const rows = p.computers.map((x) => `<tr><td><strong>${esc(x.name)}</strong>${state.where && x.name === info.you ? ` ${badge("this computer", "run")}` : ""}${x.test || x.control ? "" : ` ${badge("paused", "warn")}`}
        <div class="muted asmall">${x.device ? `${esc(x.device)} · ` : ""}paired ${x.added ? esc(new Date(x.added * 1000).toLocaleDateString()) : "?"}${limitsText(x.limits) ? ` · <span title="Its own limits; the rest are this computer's defaults">${esc(limitsText(x.limits))}</span>` : ""}</div></td>
      <td>${sw(x, "test")}</td><td>${sw(x, "control")}</td>
      <td class="acts"><div class="row">${btn("Limits…", { plimits: x.name, title: `What ${x.name} may use here: VMs at once, kept VMs and storage` })}${btn("Rename", { prename: x.name })}
        ${holdBtn("Unpair", { punpair: x.name, confirm: `Unpair ${x.name}: it can't connect any more, and pairs again only when allowed here.` })}</div></td></tr>`).join("");
  const reqs = p.requests.map((r) => `<tr><td><strong>${esc(r.name)}</strong><div class="muted asmall">${esc(r.device || "?")} · ${esc(r.ip)}</div></td>
      <td><code class="vcode" title="That computer shows a code too: allow it only if it's the same">${esc(r.code)}</code></td>
      <td class="acts"><div class="row">${btn("Allow", { pallow: r.id }, "primary")}${btn("Allow with control", { pallow: r.id, pctl: "1" })}${btn("Deny", { pdeny: r.id }, "danger")}</div></td></tr>`).join("");
  const codes = p.codes.length ? `<p class="asmall">${p.codes.length} code${p.codes.length === 1 ? "" : "s"} waiting to be used ${btn("Cancel", { pcodecancel: "1" })}</p>` : "";
  $main.innerHTML = `${sharingTabs("people")}${switchPanel}
    ${reqs ? `<div class="panel attention"><h3 style="margin-top:0">Requests to pair</h3>
        <p class="muted asmall">Allow a computer only once its code matches the one shown here. Test lets it use the machines; control lets it manage this computer too.</p>
        <div class="scroll"><table><tbody>${reqs}</tbody></table></div></div>` : ""}
    <div class="phead" style="margin:18px 0 8px"><h2 style="margin:0">Paired computers ${help(`<p><strong>Test</strong>: it may lease and use ${state.where ? esc(state.where) : "this computer"}'s machines: VMs, containers, their screens and files.</p>
        <p><strong>Control</strong>: it may also manage it: machines, images, storage, other computers' leases, pairings and updates.</p>
        <p>Both off pauses it: it stays paired, but can do nothing until one is on again.</p>`)}</h2></div>
    <div class="panel scroll${on ? "" : " dimmed"}">${rows ? `<table><thead><tr><th>Computer</th><th>Test</th><th>Control</th><th></th></tr></thead><tbody>${rows}</tbody></table>`
      : `<div class="empty">No paired computers.${on ? ` On another computer: Settings › Remote computers › Add a computer, <code>${esc(host)}</code>.` : " Turn on remote access to pair."}</div>`}</div>
    ${on ? `<details class="ident"${p.codes.length ? " open" : ""}><summary class="muted">Pairing code <span class="asmall">(pairs at once: for scripts, or when no one is here to allow a request)</span></summary>
      <div class="panel"><p class="asmall" style="margin-top:0">A one-time code, valid 15 minutes: on the other computer, Add a computer with it, or <code>wjtest pair &lt;code&gt;</code>.</p>
        <div class="row">${btn("Create code", { pcode: "1" }, "primary")}${btn("Create code with control", { pcode: "1", pctl: "1" })}</div>
        <pre class="log" id="p-code" style="display:none"></pre>${codes}</div></details>` : ""}
    <div id="policies">${settingsHtml(sd, ["policy", "guests", "engines"], !sd.can_change_local)}</div>
    ${await screenPanel()}`;
  wireSharing();
  wireScreenSharing();
  wirePaired(info);
  wireSettings(document.getElementById("policies"), sd, !sd.can_change_local);
  // New requests show up without a reload.
  const sig = JSON.stringify(p.requests.map((r) => r.id));
  state.timers.push(setInterval(async () => {
    try {
      const now = await api("/paired", { quiet: true });
      if (JSON.stringify(now.requests.map((r) => r.id)) !== sig) route();
    } catch (_) { /* next time */ }
  }, 3000));
}

// A paired computer's own limits, in words ("" when it has none: the defaults apply).
let pairedDefaults = {}, pairedRows = [];
const LIMITS = [["vms", "VMs at once", "VMs", "Leased VMs at the same time"],
  ["kept", "Kept VMs", "VMs", "Kept until discarded"], ["kept_gb", "Kept storage", "GiB", "Kept VMs and saved layers together"]];
const LIMIT_WORDS = { vms: (n) => (n ? `${n} VM${n === 1 ? "" : "s"} at once` : "any number of VMs"),
  kept: (n) => (n ? `${n} kept VM${n === 1 ? "" : "s"}` : "any number of kept VMs"), kept_gb: (n) => (n ? `${n} GiB kept` : "unlimited kept storage") };
const limitsText = (lim) => LIMITS.filter(([k]) => lim?.[k] != null).map(([k]) => LIMIT_WORDS[k](lim[k])).join(", ");

// Limits… on a paired computer's row: its own limits, each empty for this computer's default.
async function limitsDialog(name) {
  const x = pairedRows.find((r) => r.name === name);
  if (!x) return;
  const fld = ([k, label, unit, what]) => {
    const d = pairedDefaults[k];
    const off = k !== "vms" && x.control;            // kept limits: not for computers with control
    return `<div class="limrow"><div class="limk"><strong>${esc(label)}</strong>
        <small>${off ? "Not applied while it has control" : esc(what)} · default ${d ? `${esc(String(d))} ${unit}` : "no limit"}</small></div>
      <span class="snum"><input type="number" name="${k}" min="0" step="${k === "kept_gb" ? "any" : "1"}" value="${x.limits?.[k] ?? ""}"
        placeholder="${d ? esc(String(d)) : "—"}" aria-label="${esc(label)}"><span class="sunit">${esc(unit)}</span></span></div>`;
  };
  const r = await dialog(`Limits for ${name}`, `<div class="limrows">${LIMITS.map(fld).join("")}</div>
    <p class="limnote">Empty: this computer's default (Settings › System › Limits). 0: no limit.</p>`, { submit: "Save" });
  if (!r) return;
  const limits = Object.fromEntries(LIMITS.map(([k]) => [k, r[k].trim() === "" ? null : Number(r[k])]));
  const bad = LIMITS.find(([k]) => limits[k] != null && !(limits[k] >= 0));
  if (bad) { toast(`${bad[1]}: 0 or more`, true); return; }
  const row = await api(`/paired/${encodeURIComponent(name)}`, { method: "PATCH", body: { limits } });
  toast(limitsText(row.limits) ? `${name}: ${limitsText(row.limits)}` : `${name}: this computer's defaults`);
  route();
}

// The switches: control on turns test on, test off turns control off (the daemon does the
// same). Taking this computer's own control of a node away: asked first.
function wirePaired(info) {
  document.querySelectorAll("input[data-pset]").forEach((box) => box.addEventListener("change", async () => {
    const name = box.dataset.pset, body = { [box.dataset.pk]: box.checked };
    if (state.where && name === info.you && !box.checked) {
      if (!confirm(`Take this computer's own control of ${state.where} away? Only ${state.where} itself, or another computer with control of it, can give it back.`)) {
        box.checked = true;
        return;
      }
      body.self = true;
    }
    box.disabled = true;
    try {
      const r = await api(`/paired/${encodeURIComponent(name)}`, { method: "PATCH", body });
      toast(`${r.name} may ${mayText(r)}`);
    } catch (e) { toast(e.message, true); }
    route();
  }));
}

function wireSharing() {
  const box = document.getElementById("sharing");
  if (!box) return;
  box.addEventListener("change", async () => {
    box.disabled = true;
    try {
      const r = await api("/sharing", { method: "POST", local: true, body: { on: box.checked } });
      toast(r.on ? `remote access on: listening on ${r.address}` : "remote access off: no connections accepted");
    } catch (e) { toast(e.message, true); }
    route();
  });
}

export async function nodeAction(d) {
  try {
    if (d.ncancel) {
      await api(`/nodes/requests/${d.ncancel}`, { method: "DELETE", local: true });
      route();
    } else if (d.nrestart) {
      restartNode(d.nrestart);
    } else if (d.nupdate) {
      updateNode(d.nupdate);
    } else if (d.nupdatenow) {
      updateNode(d.nupdatenow, true);
    } else if (d.nrestartforce) {
      restartNode(d.nrestartforce, true);
    } else if (d.rmnode) {
      await api(`/nodes/${d.rmnode}`, { method: "DELETE", local: true });
      toast(`${d.rmnode} removed`);
      if (d.rmnode === state.where) location.hash = "#/settings/remote";      // it was the one shown: back to this machine
      await loadNodes();
      route();
    } else if (d.pallow) {
      const r = await api(`/paired/requests/${d.pallow}/allow`, { method: "POST", body: { control: d.pctl === "1" } });
      toast(`paired with ${r.name}: it may ${mayText(r)}`);
      route();
    } else if (d.pdeny) {
      await api(`/paired/requests/${d.pdeny}`, { method: "DELETE" });
      toast("denied");
      route();
    } else if (d.pcode) {
      const r = await api("/paired/code", { method: "POST", body: { control: d.pctl === "1" } });
      const pre = document.getElementById("p-code");
      pre.style.display = "";
      pre.textContent = `valid 15 minutes, once (${r.control ? "test and control" : "test"}). On the other computer, Add a computer with:\n\n${r.code}\n\nor: wjtest pair ${r.code}`;
    } else if (d.pcodecancel) {
      await api("/paired/code", { method: "DELETE" });
      route();
    } else if (d.plimits) {
      await limitsDialog(d.plimits);
    } else if (d.prename) {
      const r = await dialog(`Rename ${d.prename}`, field("Name", `<input class="text" name="name" value="${esc(d.prename)}" autocomplete="off">`,
        "lowercase letters, digits, _ . -"), { submit: "Rename" });
      if (!r || !r.name.trim() || r.name.trim() === d.prename) return;
      await api(`/paired/${encodeURIComponent(d.prename)}`, { method: "PATCH", body: { name: r.name.trim() } });
      route();
    } else if (d.punpair) {
      await api(`/paired/${encodeURIComponent(d.punpair)}`, { method: "DELETE" });
      toast(`${d.punpair} unpaired`);
      route();
    }
  } catch (e) { toast(e.message, true); }
}

// Each remote computer's color (nodes.PALETTE, stored when it's added; app.css --n-<key>), so
// the header says at a glance which computer this is: a bar under it, a dot in the picker and
// in Sharing's list. This machine is grey, and has no bar.
export const nodeColor = (name) => name ? `var(--n-${(state.nodes || []).find((n) => n.name === name)?.color || "teal"})` : "var(--n-home)";
export const NODE_COLORS = ["teal", "orange", "pink", "blue", "cyan", "purple", "brown", "indigo"];   // nodes.PALETTE
export const nodeDot = (name) => `<span class="ndot" style="--nc:${nodeColor(name)}"></span>`;

// The node picker: this machine, or one of the nodes it uses.
export async function loadNodes() {
  let ns = [];
  try { ns = await api("/nodes", { local: true }); } catch (_) { /* none */ }
  state.nodes = ns;
  showWhere();
}

// The picker (a menu, so its entries can have their dots), the header's bar and the tab title.
export function showWhere() {
  // No picker: the page says which computer it's about (its heading, its tab, its sidebar
  // group); the header is the same everywhere.
  document.title = state.where ? `${state.where} · wjtest` : "wjtest";
}

// Another node: the same section of the UI there (the nav tab that's on). A page of one thing
