// wjtest's web UI: Hardware: tests on real computers, not VMs, and on this computer. (ui/app.js loads the modules.)
import { $main, link, state } from "./core.js";
import { api, esc } from "./helpers.js";
import { badge, btn, gb, guardBtn, holdBtn, memMeter, onNode, pageHead, problemTip, stopBtn, updateHoldBtn } from "./screentools.js";
import { ago, changedBtn, changedTag, instanceActions, instanceFacts, kindTag, menuSep, outdatedBadge, progSlot, rebuildBaseBtn, rebuildSetupBtn, size, treeCell, treeWidth, when } from "./views.js";
import { engineSwitches, engineTag, hubUnavailable, machIco } from "./machines.js";
import { vcpkgAsked } from "./dashboard.js";
import { addEnvHere, addEnvLink, aliasCell, cancelBuild, envBuild, envItems, envRef, envState, nameEnvIcon, nameEnvItem, projChip, projNames, toolNames } from "./docker.js";
import { runDur, stateCell, testsText } from "./start.js";
import { routeLeft, routeNow } from "./routing.js";
import { copyItem, layerNames, nameLayerItem } from "./workbench.js";
import { refreshSoon } from "./theme.js";
import { starting } from "./addenv.js";
import { TermText } from "./termtext.js";
import { netChip } from "./networks.js";

// ---- Hardware: tests on real computers, not VMs (wjtest physical), and on this computer ----
// What runs on each now (deploys, checks, tasks and runs, live), what ran last, whether wjtest
// gets in and what its checks would lack. Activity keeps the whole history.
const hwHealth = {};               // machine -> its last health answer (asked once a minute at most)
const ACTIVE = ["queued", "running"];
const runTarget = (r) => (typeof r.target === "string" ? { name: r.target } : r.target || {});


// Physical's cards: this computer (its `run --on host` runs, or its physical machine) and each
// other computer; on the Dashboard (inUse) only those held or running something.
export function physicalCards(t, runs, inUse = false, hostEnvs = null, devices = 0) {
  const phys = t.vms.filter((g) => g.physical);
  // This computer: a physical machine reached on its own loopback, else a card of its own for
  // the runs on it (`wjtest run --on host`, and a paired computer's --on <node>/host here). Not a
  // run of this computer's on a node's (its target's node): that node's.
  const self = phys.find((g) => g.physical.this);
  const runsOf = (c) => runs.filter((r) => {
    const tg = runTarget(r);
    return (c.guest && (tg.name === c.guest || tg.ref === c.guest)) || ((c.self || c.physical?.this) && tg.kind === "host" && !tg.node);
  });
  // In use: a run on it, a lease, a hold; this computer itself, an Android device running on it.
  const busy = (c) => ((c.self || c.physical?.this) && devices > 0) || runsOf(c).some((r) => ACTIVE.includes(r.state)) ||
    (c.instances || []).some((i) => i.running || i.lease || i.hold) || (c.queued || []).length;
  const cards = [...(self ? [self] : [{ guest: "", self: true }]), ...phys.filter((g) => g !== self)]
    .filter((c) => !inUse || busy(c));
  return { html: cards.map((c) => hwCard(c, runsOf(c), c.self || c.physical?.this ? hostEnvs : null)).join(""), phys, n: cards.length };
}
// The live lines of what runs, and each machine's health (cached; Test asks again).
export function wirePhysical(phys) {
  $main.querySelectorAll("[data-tail]").forEach(async (el) => {
    const text = await api(`/runs/${encodeURIComponent(el.dataset.tail)}/log?tail=4000`).catch(() => "");
    const term = new TermText();
    term.feed(String(text));
    const lines = term.text().split("\n").filter((x) => x.trim());
    el.textContent = lines.slice(-4).join("\n");
    el.hidden = !lines.length;
  });
  for (const g of phys) {
    if (!hwHealth[g.guest] || Date.now() / 1000 - hwHealth[g.guest].checked > 60) hwCheck(g.guest, false);
  }
}
export async function viewHardware(t, e) {
  const me = routeNow();
  // The environments kept on this computer (or the picked node's: its admins'), each with the
  // devices running from it; null when not ours to see.
  const [runs, hostEnvs, ph] = await Promise.all([api("/runs?limit=300").catch(() => []), api("/hostenvs").catch(() => null),
    api("/phones").catch(() => null)]);
  if (routeLeft(me)) return;            // another page was asked for meanwhile
  const { html, phys } = physicalCards(t, runs, false, hostEnvs);
  $main.innerHTML = `${pageHead("Physical", { small: onNode(), info: `<p>Tests here run on real computers rather than in a VM or container. That can be this computer, or another one added with <code>wjtest physical add</code>.</p>
      <p>Not a sandbox: the tests run as the computer's account, with everything it may do.</p>`, side: engineSwitches(e),
    // As Add machine on QEMU's: in the page's head (environments are this computer's, or the picked node's).
    acts: memMeter(t) + (hostEnvs ? btn("Add environment", { addhostenv: "1", title: "Install an environment on this computer, kept for the runs and devices after" }) : "")
      + (ph?.manage ? btn("Add device", { href: link("adddevice"), title: "A phone or tablet plugged into this computer, joined as a test device" }) : "") })}
    ${hubUnavailable(e)}
    ${devicesSwitch()}
    <div class="mcards">${html}${phoneCards(ph)}</div>
`;
  wirePhysical(phys);
  followBuilds();                       // an environment being installed: its line, and the tree when it's done
}

// The Devices setting: Android emulators on this computer and the phones joined to it, a
// switch of its own (Physical's own switches are for tests on the computer itself).
function devicesSwitch() {
  const mode = state.info?.devices;
  if (!mode) return "";
  return `<div class="devswitch"><span class="muted">Android devices</span>${engineSwitches({ id: "devices", label: "Devices", what: "Android devices", mode, state: "ok" })}</div>`;
}

// ---- phones and tablets plugged into this computer (wjtest android add; GET /phones) ----
const PHONE_ICO = `<svg class="sico" viewBox="0 0 24 24" aria-hidden="true"><rect x="6.5" y="2.5" width="11" height="19" rx="2.2"/><path d="M10.5 18.5h3"/></svg>`;
export const PHONE_STATE = {
  ready: ["ready", "ok"], locked: ["locked", "warn"], unplugged: ["unplugged", "warn"], unauthorized: ["not allowed yet", "warn"],
  offline: ["not answering", "warn"], taken: ["held by another adb", "warn"], "no-permission": ["no USB access", "bad"], "no-tools": ["no adb here", "bad"],
};
export const phoneWhat = (p) => [[p.make, p.model].filter(Boolean).join(" "), p.release ? `Android ${p.release}` : ""].filter(Boolean).join(" · ");

export function phoneCards(ph) {
  if (!ph?.phones?.length) return "";
  return ph.phones.map((p) => phoneCard(p, ph.manage)).join("");
}

function phoneCard(p, manage) {
  const h = p.health || {}, [label, tone] = PHONE_STATE[h.state] || [h.state || "unknown", "warn"];
  const usable = ["ready", "locked"].includes(h.state);
  const facts = [h.battery != null ? `${h.battery}%${h.charging ? " charging" : ""}` : "", h.screen_on != null ? `screen ${h.screen_on ? "on" : "off"}` : ""]
    .filter(Boolean).join(" · ");
  // Its settings (the menu's) and who added it: the name's tooltip, not lines of their own.
  const about = `${p.awake !== false ? "Screen kept on while in use" : "Screen left as it is"}; ${p.tidy !== false ? "the apps a run installs are removed after" : "the apps runs install are kept"}. Added by ${p.added_by || "?"} ${ago(p.added)}.`;
  const set = (k, on, text, title) => btn(text, { phset: p.name, phkey: k, phval: on ? "0" : "1", title });
  return `<div class="panel list mcard hwcard phcard" data-phone="${esc(p.name)}">
  <div class="lrow guest">
    <div class="lname">${PHONE_ICO}<button class="linkish" data-phdetail="${esc(p.name)}" title="${esc(about)}"><strong>${esc(p.name)}</strong></button><span class="etag">Phone</span> <span class="muted desc">${esc(phoneWhat(p) || p.serial)}</span></div>
    <div class="lmeta"><div class="row" style="gap:6px">${p.held ? badge(`in use · ${p.held}`, "live") : badge(label, tone)}${!p.held && h.why ? problemTip(h.why) : ""}${facts ? `<span class="muted">${facts}</span>` : ""}</div>
      <div class="muted" style="font-size:13px" title="serial ${esc(p.serial)}"><code>host/${esc(p.name)}</code>${p.device !== "android" ? ` · ${esc(p.device)}` : ""}</div></div>
    <div class="lact">${usable ? btn("Open", { href: link(`running/device/${encodeURIComponent(p.serial)}`), title: "Its screen, live: touch, keys and typing; its apps, logs and a shell" }, "primary") : ""}
      ${manage ? menu([
        set("awake", p.awake !== false, p.awake !== false ? "Don't keep the screen on" : "Keep the screen on during runs",
          "While a run holds it, its screen stays on (svc power stayon usb) and a lock screen without a PIN is dismissed"),
        set("tidy", p.tidy !== false, p.tidy !== false ? "Keep the apps runs install" : "Remove the apps runs install",
          "After a run: the apps it installed uninstalled, the home screen shown; nothing else on the phone is touched"),
        menuSep,
        guardBtn("Remove", { act: `DELETE /phones/${p.name}`, label: `forgetting ${p.name}`, reload: "1",
          confirm: `Forget ${p.name}? The phone itself is left as it is; adding it again needs no new Allow.` })]) : ""}</div>
  </div></div>`;
}

export async function hwCheck(name, fresh) {
  // Another computer's physical machines: their health is for its own users only (not asked).
  if (state.where) hwHealth[name] = { error: `only ${state.where}'s own users see its health`, checked: Date.now() / 1000 };
  else try { hwHealth[name] = await api(`/physical/${encodeURIComponent(name)}/health${fresh ? "?fresh=1" : ""}`); }
  catch (e) { hwHealth[name] = { error: e.message, checked: Date.now() / 1000 }; }
  const el = document.querySelector(`[data-health="${CSS.escape(name)}"]`);
  if (el) el.innerHTML = hwHealthHtml(name);
}

function hwHealthHtml(name) {
  const h = hwHealth[name];
  if (!h) return '<span class="muted">checking whether wjtest gets in…</span>';
  if (h.error) return `${badge("unknown", "warn")} <span class="muted">${esc(h.error)}</span>`;
  if (!h.reachable) return `${badge("no SSH", "bad")}${h.why ? problemTip(h.why) : ""}`;
  // Wayland sessions with a check driver: KDE, GNOME, labwc (and other wlroots compositors).
  const wl = /^wayland/.test(h.session || "") && !/GNOME|KDE|labwc|wlroots/.test(h.session);
  const s = !h.session ? "no desktop session recorded (checks need one: log in to its desktop)"
    : wl ? `session ${esc(h.session)}: no check driver for it (switch it to X11, or to labwc)`
      : `session ${esc(h.session)}`;
  return `${badge("reachable", "")} <span class="muted">${s}${h.missing.length ? ` · checks lack ${esc(h.missing.join(", "))}` : ""}</span>`;
}

function hwRun(r) {
  const secs = (r.ended || Date.now() / 1000) - (r.started || r.created);
  const live = ACTIVE.includes(r.state);
  return `<div class="hwrun${live ? " live" : ""}">
    <div class="hwrunhead">${stateCell(r)} <a href="${link(`run/${esc(r.id)}`)}"><strong>${esc(r.label || r.name || r.id)}</strong></a>
      <span class="muted">· ${runDur(secs)}${r.tests ? ` · ${testsText(r.tests)}` : r.status && live ? ` · ${esc(r.status)}` : ""}${live ? "" : ` · ${ago(r.ended || r.created)}`}</span>
      <span class="spacer"></span>${btn("Open", { href: link(`run/${r.id}`) })}${live ? stopBtn(r, { runstop: r.id }) : ""}</div>
    ${live ? `<pre class="hwtail" data-tail="${esc(r.id)}" hidden></pre>` : ""}</div>`;
}

// The real machine's tree (Phase 2: environments on the host): under it, each environment
// installed there (hostenvs.py; versions side by side, as their own folders), kept or a cache,
// and under one each device running from it (an instance of the environment, as a VM is of
// its machine).
// Installing an environment on this computer (or the picked node's): a named environment, or
// toolsets with versions, built as a job (POST /hostenvs). What it can't have is greyed out
// with why. On a node: this computer's own licence acceptances go with it (the node uses them
// as for a run there, unless its [node] licences_from_others is off).
// Add environment: the Add an environment page (addenv.js), the environment named picked.
export function addHostEnv(envName = "") {
  location.hash = link(`addenv${envName ? `/${encodeURIComponent(envName)}` : ""}`);
}
// The Android version of an environment row (its android-emulator toolset's pin, else the default).
const rowApi = (r) => Number(((r.toolsets || []).find((t) => t.split(/[=<>]/)[0] === "android-emulator") || "").split("=")[1]) || 0;

// When a device's lease stops it (its idle time, its maximum time): the sooner one.
function leaseEnds(l) {
  const ends = Object.entries(l?.ends || {}).sort((a, b) => a[1] - b[1]);
  if (!ends.length) return "";
  const [why, at] = ends[0], min = Math.max(0, Math.round((at - Date.now() / 1000) / 60));
  return ` · stops ${why === "idle" ? "when idle " : ""}in ${min < 90 ? `${min} min` : `${Math.round(min / 60)} h`}`;
}

function hostEnvTree(envs) {
  if (!envs) return "";
  const building = envs.filter((r) => r.building);
  const waiting = envs.filter((r) => r.queued_device);
  envs = envs.filter((r) => !r.building && !r.queued_device);
  // Devices waiting their turn (their lease is queued: wjtest's memory, a kept device in use).
  const queued = waiting.map((q) => `<div class="lrow inst disk building" style="${treeWidth([])}">${treeCell([], !envs.length && !building.length)}
    <div class="lname">${kindTag("instance", "device")} <strong>${esc(q.kept || q.device || "android")}</strong> <span class="muted mono">${esc(q.id)}</span></div>
    <div class="lmeta">${badge("waiting", "run")} <span class="muted what">${esc(q.user)} · ${esc(q.waiting || "its turn")}${q.position ? ` · ${q.position} in line` : ""}${q.label ? ` · ${esc(q.label)}` : ""}</span></div>
    <div class="lact">${q.mine ? guardBtn("Cancel", { act: `DELETE /leases/${q.id}`, label: `cancelling ${q.id}`, reload: "1",
      title: "It stops waiting: the device isn't started" }) : ""}</div></div>`).join("");
  const builds = queued + building.map((b) => `<div class="lrow inst disk building" style="${treeWidth([])}">${treeCell([], !envs.length)}
    <div class="lname">${kindTag("env", "environment")} <strong>${esc(b.title)}</strong></div>
    <div class="lmeta">${b.state === "queued" ? badge("queued", "run") : buildStatus(b.job)}</div>
    <div class="lact">${buildLog(b.job)}${buildCancel(b.job, `installing ${b.title}`)}</div></div>`).join("");
  if (!envs.length && builds) return `<div class="hwenvs">${builds}</div>`;
  if (!envs.length) return "";
  const max = Math.max(...envs.map((r) => r.bytes || 0));
  const rows = [];
  envs.forEach((r, i) => {
    const last = i === envs.length - 1, devs = r.devices || [];
    const pre = [];
    const label = (r.envs || []).length ? r.envs.join(", ") : (r.toolsets || []).join(" ") || r.name;
    const pins = (r.toolsets || []).filter((x) => /[=<>]/.test(x));
    const meta = r.complete
      ? `${size(r.bytes || 0, max)}${r.kept ? badge("kept", "ok") : ""}${r.in_use ? badge("in use", "live") : ""}
         <span class="muted what">${esc((r.toolsets || []).join(" "))}${r.used ? ` · used ${ago(Date.parse(r.used) / 1000)}` : ""}</span>`
      : `${size(r.bytes || 0, max)}${badge("unfinished", "warn")} <span class="muted what">a build that didn't finish (or one under way)</span>`;
    const phones = r.complete && (r.toolsets || []).some((t) => t.split(/[=<>]/)[0] === "android-emulator");
    // Start… (an Android environment's devices) on the row; the rest in its menu.
    const acts = !r.complete ? "" : `${phones ? btn("Start", { startdev: String(rowApi(r) || ""),
        title: "An Android device from it: its version and profile, and whether its state is kept between starts" }) : ""}
      ${menu([r.kept
      ? btn("Don't keep", { act: `/hostenvs/${encodeURIComponent(r.name)}/keep?on=0`, label: `${r.name}: a cache again`, reload: "1",
        title: "Removed again when unused for [host] unused_tools_days (Clean up)" })
      : btn("Keep", { act: `/hostenvs/${encodeURIComponent(r.name)}/keep?on=1`, label: `keeping ${r.name}`, reload: "1",
        title: "Never removed by Clean up: it stays installed for the runs and devices after" }),
      r.in_use ? "" : holdBtn("Remove", { act: `DELETE /hostenvs/${r.name}`, label: `remove ${r.name}`, reload: "1",
        confirm: `Remove ${r.name} from this computer? It's built again when next used.` })])}`;
    rows.push(`<div class="lrow inst disk" style="${treeWidth(pre)}">${treeCell(pre, last)}
      <div class="lname" title="${esc(r.name)}">${kindTag("env", "environment")} <button class="linkish" data-hedetail="${esc(r.name)}" title="details: ${esc(r.name)}"><strong>${esc(label)}</strong></button>${pins.length ? ` <span class="muted">(${esc(pins.join(", "))})</span>` : ""}</div>
      <div class="lmeta">${meta}</div><div class="lact">${acts}</div></div>`);
    // Starts under way from this page (the start's request answers once it has booted).
    const boot = starting.filter((x) => x.env === r.name && x.where === (state.where || ""));
    const kept = (r.kept_devices || []).filter((x) => !boot.some((b) => b.kept === x.name));
    boot.forEach((x, k) => {
      const dpre = [!last];
      rows.push(`<div class="lrow inst disk" style="${treeWidth(dpre)}">${treeCell(dpre, k === boot.length - 1 && !devs.length && !kept.length)}
        <div class="lname">${kindTag("instance", "device")} <strong>${esc(x.label)}</strong>${x.kept ? ` <span class="muted">${esc(x.device)}</span>${badge("kept", "ok")}` : ""}</div>
        <div class="lmeta"><span class="badge run"><span class="pspin"></span> starting</span> <span class="muted what">${x.profile && x.profile !== "phone"
          ? "a profile's first start on a version makes its device: about a minute" : "booting from its snapshot: a few seconds"}</span></div>
        <div class="lact"></div></div>`);
    });
    devs.forEach((d, k) => {
      const dpre = [!last];
      rows.push(`<div class="lrow inst disk" style="${treeWidth(dpre)}">${treeCell(dpre, k === devs.length - 1 && !kept.length)}
        <div class="lname">${kindTag("instance", "device")} <strong>${esc(d.kept || d.device || "android")}</strong> <span class="muted mono">${esc(d.serial)}</span>${d.kept ? badge("kept", "ok") : ""}</div>
        <div class="lmeta">${badge("running", "live")} <span class="muted what">${d.holder ? `${esc(d.holder)} · ` : ""}started ${ago(d.started)}${d.window ? " · in a window on the desktop (Screen)" : " · headless"}${leaseEnds(d.lease)}</span></div>
        <div class="lact">${btn(d.mine ? "View" : "Watch", { href: link(`running/device/${d.serial}`),
            title: d.mine ? "Its screen, live: touch, keys and typing" : `Its screen, live (${d.holder || "another user"}'s: watched, not touched)` }, d.mine ? "primary" : "")}
          ${d.window ? btn("Screen", { href: link("running/screen"), title: "The computer's desktop, with the device's window" }) : ""}
          ${guardBtn("Stop", { act: `DELETE /host-devices/${d.serial}`, label: `stopping ${d.serial}`, reload: "1",
            confirm: d.kept ? `Stop the kept device ${d.kept}? Its state is saved; it starts again as it was left.`
              : `Stop ${d.device || d.serial}? What was done on it is lost (it starts again from its snapshot).` })}</div></div>`);
    });
    kept.forEach((x, k) => {
      const dpre = [!last];
      rows.push(`<div class="lrow inst disk" style="${treeWidth(dpre)}">${treeCell(dpre, k === kept.length - 1)}
        <div class="lname">${kindTag("instance", "device")} <button class="linkish" data-keptdetail="${esc(x.name)}" title="details"><strong>${esc(x.name)}</strong></button> <span class="muted">${esc(x.device || "")}</span>${badge("kept", "ok")}</div>
        <div class="lmeta">${badge("stopped", "")} <span class="muted what">${x.owner ? `${esc(x.owner)} · ` : ""}made ${ago(x.made)}</span></div>
        <div class="lact">${x.mine || x.may_start ? btn("Start", { startkept: x.name, keptdevice: x.device || "", keptenv: r.name,
            title: x.mine ? "Started as it was left" : `${x.owner || "another user"}'s kept device: started as it was left, held by this user while it runs` }, "primary") : ""}
          ${menu([holdBtn("Remove", { act: `DELETE /host-devices/kept/${x.name}`, label: `removing ${x.name}`, reload: "1",
            confirm: `Remove the kept device ${x.name}, with everything done on it?` })])}</div></div>`);
    });
  });
  return `<div class="hwenvs">${builds}${rows.join("")}</div>`;
}

function hwCard(g, runs, envs = null) {
  const active = runs.filter((r) => ACTIVE.includes(r.state));
  const recent = runs.filter((r) => !ACTIVE.includes(r.state)).slice(0, 3);
  // Its Android devices running (in its environments' tree): in use too.
  const devs = (envs || []).flatMap((e) => e.devices || []).length;
  const inUse = [active.length ? `${active.length} running` : "", devs ? `${devs} device${devs === 1 ? "" : "s"}` : ""].filter(Boolean).join(" · ");
  if (g.self) {
    return `<div class="panel list mcard hwcard"><div class="lrow guest"><div class="lname">${machIco(g)}<strong>This computer</strong><span class="etag">Host</span>
      <span class="muted desc">${esc(state.info?.name || "")}</span></div>
      <div class="lmeta"><div class="row" style="gap:6px">${inUse ? badge(inUse, "live") : badge("idle", "")}</div></div>
      <div class="lact"></div></div>
      ${hostEnvTree(envs)}
      <div class="hwbody">${active.map(hwRun).join("")}
      ${recent.length ? `<div class="hwrecent"><span class="muted">Last:</span>${recent.map(hwRun).join("")}</div>` : ""}</div></div>`;
  }
  const p = g.physical;
  const inst = (g.instances || []).find((i) => i.instance === "default");
  const lease = inst?.lease;
  const held = Boolean(inst?.running);
  const queued = (g.queued || []).length;
  const hold = inst?.hold;
  return `<div class="panel list mcard hwcard" data-mcard="${esc(g.guest)}">
  <div class="lrow guest">
    <div class="lname">${machIco(g)}<strong>${esc(g.guest)}</strong>${engineTag(g)} <span class="muted desc">${esc(g.desc)}</span></div>
    <div class="lmeta"><div class="row" style="gap:6px">${held ? badge(lease ? `held by ${lease.user}` : "held", "live") : badge("free", "")}${queued ? badge(`${queued} queued`, "run") : ""}${hold ? badge(`${hold.label} · ${hold.user}`, "run") : ""}${inst ? progSlot(inst.ref, inst.progress) : ""}</div>
      <div class="muted" style="font-size:13px">${esc(g.os)} · ${esc(g.arch)} · <code>${esc(p.user)}@${esc(p.address)}${p.port !== 22 ? `:${p.port}` : ""}</code>${p.this ? " · this computer" : ""}</div></div>
    <div class="lact">${lease ? guardBtn("Release", { release: lease.id, title: "End the lease.", tip: "The files wjtest copied to this computer are deleted." })
      : held ? "" : btn("Lease", { physlease: g.guest, title: "Hold it for testing (one holder at a time; wjtest lease from the CLI)" }, "primary")}
      ${menu([btn("Test again", { hwtest: g.guest, title: "Ask again whether wjtest gets in and what its checks would lack" }),
        ...(p.this ? [] : [menuSep,
          btn("Widget status", { hwwidget: g.guest, title: "Whether the desktop widget is installed there and running (asked over SSH)" }),
          btn("Install widget", { act: `/physical/${encodeURIComponent(g.guest)}/widget/install`, label: `installing the widget on ${g.guest}`,
            title: "The desktop widget on its desktop, now and at each login: who tests it from here, its load (wjtest physical widget). Needs PyQt6 there" }),
          btn("Install widget and PySide6", { act: `/physical/${encodeURIComponent(g.guest)}/widget/install?pip=1`, label: `installing the widget (and PyQt6) on ${g.guest}`,
            title: "The same, installing PySide6 for the account with pip first when it has no Qt for Python" }),
          btn("Remove widget", { act: `/physical/${encodeURIComponent(g.guest)}/widget/uninstall`, label: `removing the widget from ${g.guest}` })]),
        menuSep,
        guardBtn("Remove machine", { act: `DELETE /machines/${g.guest}`, label: `remove ${g.guest}`, reload: "1",
          confirm: `Forget the physical machine ${g.guest}? The computer itself is left as it is.` })])}</div>
  </div>
  ${hostEnvTree(envs)}
  <div class="hwbody">
    <div class="hwhealth" data-health="${esc(g.guest)}">${hwHealthHtml(g.guest)}</div>
    ${active.map(hwRun).join("")}
    ${recent.length ? `<div class="hwrecent"><span class="muted">Last:</span>${recent.map(hwRun).join("")}</div>` : ""}
  </div></div>`;
}

export function diskRows(g) {
  const insts = new Map(g.instances.map((i) => [i.instance, i]));
  const lays = new Map((g.layers || []).map((l) => [l.key, l]));
  let nodes = g.disks.map((n) => ({ ...n }));
  // One download row per file: installs from the same download (Rebuild base reuses the one in
  // downloads) hang under it together. Matched by file name; two recorded checksums that
  // differ keep them apart (a file of the same name downloaded again).
  const seen = new Map(), into = new Map();
  for (const n of nodes.filter((x) => x.kind === "source")) {
    const names = n.files.length ? n.files.map((f) => f.file).join("|") : n.imported ? `import:${n.imported}` : "";
    if (!names) continue;
    const sha = n.files.map((f) => f.sha256 || "").join("|").replace(/^\|+$/, "");
    let key = names, hit = seen.get(key);
    if (hit && hit.sha && sha && hit.sha !== sha) { key = `${names}#${sha}`; hit = seen.get(key); }
    if (!hit) { seen.set(key, { node: n, sha }); continue; }
    into.set(n.id, hit.node.id);
    hit.sha ||= sha;
    // What one recorded and the other didn't (an older install's is worked out, not recorded).
    hit.node.files = hit.node.files.map((f, i) => ({ ...n.files[i], ...Object.fromEntries(Object.entries(f).filter(([, v]) => v !== "" && v != null)) }));
  }
  nodes = nodes.filter((n) => !into.has(n.id)).map((n) => (into.has(n.parent) ? { ...n, parent: into.get(n.parent) } : n));
  // While a new base is being built, its version (an unfinished base, and the source row it
  // has before the build records one) is the build row: not shown twice.
  if ((g.building || []).some((b) => b.action !== "setup")) {
    const half = new Set(nodes.filter((n) => n.kind === "base" && n.incomplete && !n.failed).map((n) => n.id));
    const srcs = new Set(nodes.filter((n) => half.has(n.id)).map((n) => n.parent));
    nodes = nodes.filter((n) => !half.has(n.id) && !(srcs.has(n.id) && n.kind === "source"
      && !nodes.some((m) => m.parent === n.id && !half.has(m.id))));
  }
  // The environments put on this machine: each under its current setup, with its layer's row when
  // it has one (a tools layer's node), else a row of its own.
  const eRows = g.env_rows || [];
  const eSetup = nodes.find((n) => n.kind === "setup" && n.version === g.image) || nodes.find((n) => n.kind === "base" && n.current);
  for (const r of eRows) {
    r.lb = (g.layer_builds || []).find((b) => r.want && b.key === r.want);      // being built: on its own row
    const n = nodes.find((x) => x.kind === "project" && x.key === r.id);
    // Not built: under the layer it goes on (a stack's level below) when that's there.
    const on = r.on && nodes.find((x) => x.kind === "project" && x.key === r.on);
    if (n && !n.erow) { n.erow = r; r.node = n.id; }
    else if (eSetup || on) nodes.push({ kind: "env", id: r.node = `env:${envRef(r)}`, parent: (on || eSetup).id, erow: r, bytes: 0, waits: !on && !!r.on });
  }
  // Not built, on a layer that isn't there yet: under that one's own row, or its build's; else its
  // row says what it goes on.
  for (const n of nodes.filter((x) => x.waits)) {
    const under = eRows.find((x) => x !== n.erow && x.node && x.want === n.erow.on);
    const lb = !under && (g.layer_builds || []).find((b) => b.key === n.erow.on);
    if (under) n.parent = under.node; else if (lb) n.parent = `build:${lb.key}`;
    n.waits = !under && !lb;
  }
  if (eSetup && !(state.where && g.plain) && ["linux", "windows", "macos"].includes(g.os)) nodes.push({ kind: "envadd", id: "env:add", parent: eSetup.id, bytes: 0 });
  const rank = { source: 0, base: 1, setup: 2, env: 3, project: 3, saved: 4, instance: 5, envadd: 6 };
  const kids = new Map();
  for (const n of nodes) {
    const p = n.parent?.startsWith("build:") || nodes.some((m) => m.id === n.parent) ? n.parent : "";
    if (!kids.has(p)) kids.set(p, []);
    kids.get(p).push(n);
  }
  const order = new Map(nodes.map((n, k) => [n.id, k]));
  for (const [parent, list] of kids) {
    // The top: one tree per image version, in the daemon's order (the current version first);
    // a version that shares an earlier one's base starts at that base, not at a download.
    if (parent === "") { list.sort((a, b) => order.get(a.id) - order.get(b.id)); continue; }
    list.sort((a, b) => rank[a.kind] - rank[b.kind] ||
      (a.kind === "instance" ? (a.instance === "default" ? -1 : b.instance === "default" ? 1 : a.instance.localeCompare(b.instance, undefined, { numeric: true })) : 0));
  }
  // The current branch: the current setup (or, on a flat image, the current base), what it
  // stands on and what's on it. Marked (diskRow's .cur) when there's another branch beside it.
  const curTop = nodes.find((n) => n.kind === "setup" && n.version === g.image) || nodes.find((n) => n.kind === "base" && n.current);
  const byId = new Map(nodes.map((n) => [n.id, n]));
  // The download the current install came from: a new base (create, update) is built from it.
  let curSource = null;
  for (let p = curTop; p; p = byId.get(p.parent)) if (p.kind === "source") curSource = p;
  if (curSource && !curSource.files?.length) curSource = null;     // an import: nothing to build from
  if (curTop) {
    const branch = new Set([curTop, ...below(curTop, kids)]);
    nodes.filter((n) => n.parent?.startsWith("build:")).forEach((n) => [n, ...below(n, kids)].forEach((x) => branch.add(x)));
    for (let p = byId.get(curTop.parent); p && !branch.has(p); p = byId.get(p.parent)) branch.add(p);
    if (nodes.some((n) => n.kind !== "source" && !branch.has(n))) branch.forEach((n) => { n.cur = true; });
  }
  const max = Math.max(1, ...nodes.filter((n) => n.kind !== "source").map((n) => n.bytes));
  const roots = kids.get("") || [];
  const queued = g.queued || [];
  const out = [];
  const builds = g.building || [];
  const buildRow = (b, pre, last) => {
    const base = b.action === "setup";
    return `<div class="lrow inst disk building" style="${treeWidth(pre)}">${treeCell(pre, last)}
      <div class="lname">${kindTag(base ? "setup" : "base")} <span class="muted">${base ? "new version" : g.installing ? "installing by hand" : "new install"}</span></div>
      <div class="lmeta">${badge(b.state === "queued" ? "queued" : g.installing ? "installing" : "building", "run")} ${buildStatus(b.id, b.started)}</div>
      <div class="lact">${g.installing && !base ? btn("Install screen", { href: link(`install/${encodeURIComponent(g.guest)}`), title: "Its screen: install the OS there, then run the setup command to install wjtest tools" }, "primary") : ""}${buildLog(b.id)}${buildCancel(b.id, `building ${g.guest}`)}</div></div>`;
  };
  // A layer being built under a hold (a CLI's prepare, wjtest test): first under the setup it
  // goes on, with the hold's progress (each step, the boot's wait for SSH counted).
  const layerBuilds = (g.layer_builds || []).filter((b) => !(eSetup && eRows.some((r) => r.lb === b)));
  // Each under the layer it goes on when that's in the tree (a stack's level, a project's on an
  // environment's), else under the current setup.
  const lbOn = (lb) => (lb.on && nodes.some((x) => x.kind === "project" && x.key === lb.on) ? lb.on : "");
  // An environment's build says its name (its hold's label: "<env> tools"), else it's unnamed.
  const lbName = (lb) => (lb.tools ? (/ tools$/.test(lb.label || "") ? lb.label.replace(/ tools$/, "") : "unnamed") : lb.key);
  const layerBuildRow = (lb, pre, last) => `<div class="lrow inst disk building" style="${treeWidth(pre)}">${treeCell(pre, last)}
      <div class="lname">${lb.tools ? kindTag("env", "env") : kindTag("layer")} <span${lbName(lb) === "unnamed" ? ' class="muted"' : ""} title="${esc(lb.key)}">${esc(lbName(lb))}</span></div>
      <div class="lmeta">${badge("building", "run")} ${progSlot(`${g.guest}/${lb.key}`, lb.progress || { progress: null, status: "starting…" })}
        <span class="muted" data-jobsince="${esc(lb.since)}"></span> <span class="muted">${esc(lb.user)}${lb.tools ? "" : ` · ${esc(lb.label)}`}</span></div>
      <div class="lact">${state.where ? "" : cancelBuild(g.guest, lb.key, "", lbName(lb) === "unnamed" ? "" : lbName(lb))}</div></div>`;
  // A new base (create, update): first under the download it's built from (the current
  // install's), else above the tree; a new setup: first under the base it goes on.
  const newBases = builds.filter((b) => b.action !== "setup");
  if (!curSource) newBases.forEach((b) => out.push(buildRow(b, [], false)));
  const walk = (n, pre, last) => {
    out.push(diskRow(g, n, treeCell(pre, last), max, insts, lays, treeWidth(pre), kids));
    if (n === curSource) newBases.forEach((b) => out.push(buildRow(b, [...pre, !last], !(kids.get(n.id) || []).length)));
    const here = layerBuilds.filter((lb) => (n.kind === "project" ? lbOn(lb) === n.key : n === curTop && !lbOn(lb)));
    here.forEach((lb, k) => {
      const end = k === here.length - 1 && !(kids.get(n.id) || []).length, on = kids.get(`build:${lb.key}`) || [];
      out.push(layerBuildRow(lb, [...pre, !last], end));
      on.forEach((c, i) => walk(c, [...pre, !last, !end], i === on.length - 1));
    });
    if (n.kind === "base" && n.current) builds.filter((b) => b.action === "setup").forEach((b) => out.push(buildRow(b, [...pre, !last], !(kids.get(n.id) || []).length)));
    const ch = kids.get(n.id) || [];
    ch.forEach((c, k) => walk(c, [...pre, !last], k === ch.length - 1));
  };
  // The installs under their downloads (each base says whether it's current or older, each
  // setup what still stands on it); disks that belong to none under a heading of their own.
  let others = false;
  roots.forEach((r, k) => {
    if (!(r.kind === "source" || r.version) && !others) {
      others = true;
      out.push(`<div class="lrow vhead others"><div class="lname">Other disks</div><div class="lmeta"></div><div class="lact">${deleteOthers(g, roots.filter((x) => !(x.kind === "source" || x.version)), kids)}</div></div>`);
    }
    walk(r, [], k === roots.length - 1 && !queued.length);
  });
  queued.forEach((q, k) => out.push(`<div class="lrow inst disk" style="${treeWidth([])}">${treeCell([], k === queued.length - 1)}<div class="lname"><span class="muted">${esc(q.id)}</span></div>
    <div class="lmeta">${badge("queued")} <span class="muted">${esc(q.user)} waits for memory</span></div>
    <div class="lact">${menu([btn("Cancel", { release: q.id })])}</div></div>`));
  return out.join("");
}

// Other disks' Delete all: every project and saved layer under the heading, the deepest first
// (each with the stopped VMs on it), so nothing waits on what's under it. Disks whose version is
// gone: what they were built on can't come back.
function deleteOthers(g, roots, kids) {
  const order = [];
  const walk = (n) => { (kids.get(n.id) || []).forEach(walk); if (n.kind === "project" || n.kind === "saved") order.push(n); };
  roots.forEach(walk);
  if (!order.length) return "";
  const bytes = order.reduce((t, n) => t + (n.bytes || 0), 0);
  const saved = order.filter((n) => n.kind === "saved").length;
  return menu([holdBtn(`Delete all (${order.length} layer${order.length === 1 ? "" : "s"})`, { delothers: order.map((n) => n.key).join(" "), guest: g.guest,
    confirm: `Delete all ${order.length} layer${order.length === 1 ? "" : "s"} under Other disks (${gb(bytes)}), with the stopped VMs on them?${saved ? ` ${saved} ${saved === 1 ? "is a saved layer" : "are saved layers"}: ${saved === 1 ? "it" : "they"} can't be made again.` : ""}` })]);
}

// What a VM or a run's image stands on, top first: [{kind, name, current?}] from the daemon.
export function chainLine(chain) {
  if (!chain || !chain.length) return "";
  const tag = { project: "layer", saved: "saved", setup: "setup", base: "base", layer: "layer", image: "image", disk: "disk" };
  return `<span class="chain">${chain.map((c) => `<span class="link">${kindTag(c.kind === "project" ? "layer" : c.kind, tag[c.kind] || c.kind)} <span>${esc(c.name)}</span>${c.id ? ` <span class="muted mono">${esc(c.id)}</span>` : ""}${c.current === false ? ` <span title="Not what the target is built from now: rebuilt since">${badge("older", "warn")}</span>` : ""}</span>`).join('<span class="arrow">→</span>')}</span>`;
}

// A build under way, in a tree's row: a moving bar, the latest line of its log (followed),
// how long it's been going, its log a click away.
export const buildStatus = (jid, started) => `<span class="prog buildprog"><span class="pbar busy"><span></span></span>
  <span class="pstatus" data-jobline="${esc(jid)}">starting…</span>${started ? `<span class="muted" data-jobsince="${esc(started)}"></span>` : ""}</span>`;
export const buildLog = (jid) => btn("Log", { href: link(`job/${jid}`), title: "the build's whole output, as it comes" });
// Cancelling a build (held, as other destructive actions): its VM stops, what it built so far goes.
export const buildCancel = (jid, what, at = {}) => guardBtn("Cancel", { ...at, act: `DELETE /jobs/${jid}`, label: `cancel ${what}`, reload: "1",
  confirm: `Cancel ${what}? Its VM stops and what it built so far is removed; what was there before stays.` });
export function followBuilds() {
  const tick = async () => {
    document.querySelectorAll("[data-jobsince]").forEach((e) => { e.textContent = `· ${runDur(Date.now() / 1000 - Number(e.dataset.jobsince))}`; });
    for (const id of new Set([...document.querySelectorAll("[data-jobline]")].map((e) => e.dataset.jobline))) {
      try {
        const j = await api(`/jobs/${encodeURIComponent(id)}/status`);
        document.querySelectorAll(`[data-jobline="${CSS.escape(id)}"]`).forEach((e) => {
          e.textContent = j.line || j.state;
          e.title = j.line || "";
          // Downloading: the bar shows how far (its line says "45% of 570 MB"); else it moves.
          const prog = e.closest(".prog"), bar = prog?.querySelector(".pbar");
          if (bar) {
            bar.classList.toggle("busy", j.progress == null);
            bar.firstElementChild.style.width = j.progress == null ? "" : `${j.progress}%`;
          }
          // While it downloads its image: Cancel (the build stops, saying so).
          const cur = prog?.querySelector("[data-dlcancel]");
          if (prog && j.download && cur?.dataset.dlcancel !== j.download) {
            cur?.remove();
            prog.insertAdjacentHTML("beforeend", guardBtn("Cancel download", { dlcancel: j.download, title: "Stops the download, and the build." }, "small"));
          } else if (!j.download) cur?.remove();
        });
        if (!["queued", "running"].includes(j.state)) refreshSoon(0);   // done: the tree as it is now
      } catch (_) { /* gone */ }
    }
  };
  if (!document.querySelector("[data-jobline], [data-jobsince]")) return;
  tick();
  state.timers.push(setInterval(tick, 2000));
}

// An image version's heading in the disk tree.
// What a project or saved layer was built on: the version's setup, marked when it isn't the
// current one (a project layer is built again on the current setup when next used).
function builtOn(g, n) {
  if (!n.image) return "";
  const older = n.image !== g.image;
  return ` <span class="onsetup">${older ? `<span title="${n.kind === "project"
    ? `Built on version ${esc(n.image)}'s setup, an older one: the project's next lease builds it again on the current one`
    : `Saved on version ${esc(n.image)}'s setup, an older one: VMs started on it keep that version`}">${badge(`older setup ${esc(n.image)}`, "warn")}</span>`
    : `<span class="muted">on setup ${esc(n.image)}</span>`}</span>`;
}

// What stands on a disk, for a Delete that takes it along: its VMs (with what's in them) and
// project layers go too; a saved layer on it blocks the Delete (it can't be made again).
function standingOn(on) {
  const vms = on.filter((x) => x.kind === "instance" && !x.empty).map((x) => x.instance);
  const lays = on.filter((x) => x.kind === "project").map((x) => x.key);
  const saved = on.filter((x) => x.kind === "saved").map((x) => x.key);
  const n = (k, w) => `${k} ${w}${k === 1 ? "" : "s"}`;
  const what = [vms.length ? n(vms.length, "VM") : "", lays.length ? n(lays.length, "layer") : ""].filter(Boolean);
  const detail = [vms.length ? `VM${vms.length === 1 ? "" : "s"} ${vms.join(", ")} (everything in ${vms.length === 1 ? "it" : "them"})` : "",
    lays.length ? `layer${lays.length === 1 ? "" : "s"} ${lays.join(", ")} (rebuilt when next needed)` : ""].filter(Boolean).join(", ");
  return { saved, what, detail, label: what.length ? `Delete (with ${what.join(", ")})` : "Delete" };
}
const savedBlock = (saved) => `<span class="muted" style="padding:4px 8px">Saved layers on it (${esc(saved.join(", "))}): delete them to delete it</span>`;

// An older version (its setup), or an older base with the versions it carries: Delete, with
// what stands on it.
function deleteVersion(g, n, on, versions = [n.version]) {
  const w = standingOn(on);
  if (w.saved.length) return [menuSep, savedBlock(w.saved)].join("");
  const vers = `version${versions.length > 1 ? "s" : ""} ${versions.join(", ")}`;
  return [menuSep, holdBtn(w.label, { delversions: versions.join(" "), guest: g.guest, ...(w.what.length ? { cascade: "1" } : {}),
    confirm: `Delete ${g.guest}'s ${n.failed ? "failed " : ""}${vers}${w.what.length ? ` and what's on ${versions.length > 1 ? "them" : "it"}: ${w.detail}` : ""}? The current version stays.` })].join("");
}

// Delete what's on it: what stands on a layer (its project layers, its stopped VMs), the layer
// itself kept: a run's build dependencies on an environment, say, without the environment.
function deleteOnIt(g, n, on) {
  const w = standingOn(on);
  if (!w.what.length || w.saved.length) return "";
  const again = !on.some((x) => x.kind === "instance" && !x.empty);      // only what's made again
  return (again ? guardBtn : holdBtn)(`Delete what's on it (${w.what.join(", ")})`, {
    act: `DELETE /layers/${g.guest}/${n.key}/on`, label: `delete what's on layer ${n.key}`, reload: "1",
    confirm: `Delete what's built on ${n.tools ? "this environment" : `layer ${n.key}`}: ${w.detail}? The layer itself stays.` });
}

// A project or saved layer: Delete, with what stands on it.
function deleteLayer(g, n, on) {
  const w = standingOn(on);
  if (w.saved.length) return [menuSep, savedBlock(w.saved)].join("");
  const what = n.kind === "saved" ? `the saved layer ${n.key} (${gb(n.bytes)})` : `the layer ${n.key}`;
  const after = n.kind === "saved" ? "It can't be made again from anything." : `${n.project || "The project"} builds it again when it next needs it.`;
  const again = n.kind !== "saved" && !on.some((x) => x.kind === "instance" && !x.empty);      // nothing that can't be made again
  return [menuSep, deleteOnIt(g, n, on), (again ? guardBtn : holdBtn)(w.label, { act: `DELETE /layers/${g.guest}/${n.key}${w.what.length ? "?with=1" : ""}`, label: `delete layer ${n.key}`, reload: "1",
    confirm: `Delete ${what}${w.what.length ? ` and what's on it: ${w.detail}` : ""}? ${after}` })].join("");
}

// The current version can't be deleted: new VMs and project layers start from it. Shown (greyed)
// so the menu reads the same everywhere, saying what to do instead.
function deleteCurrent(g, older) {
  const why = `The current version: new VMs and project layers start from it. Delete machine (the machine's menu) removes everything${older ? `; Make current on ${older} switches back to it, then this one can be deleted` : ""}.`;
  return [menuSep, `<button disabled title="${esc(why)}">Delete</button>`].join("");
}

// The newest finished version older than the current one (where Make current usually goes).
const canMakeCurrent = (g, v) => v !== g.image && (g.usable_versions || []).includes(v);
const olderOf = (g) => newestOf((g.usable_versions || []).filter((v) => v !== g.image && vkey(v) < vkey(g.image || "")));
// Another finished version: make it the current one (a short hold against a stray click).
const makeCurrentItem = (g, version) => guardBtn("Make current", { makecurrent: version, guest: g.guest,
  title: `Make version ${version} current: new VMs and project layers start from it; VMs on ${g.image || "the current version"} keep theirs until reset.` });
// An older base: Make current when one finished version stands on it (a flat image, which has
// no setup of its own, or a base with one setup); with several, greyed out: which setup is
// for the setup rows to say.
function baseMakeCurrent(g, versions) {
  const ok = versions.filter((v) => canMakeCurrent(g, v));
  if (ok.length === 1) return makeCurrentItem(g, ok[0]);
  if (ok.length > 1) return `<button disabled title="${esc(`Several setups on it (${ok.join(", ")}): use Make current on the intended one`)}">Make current</button>`;
  return "";
}
// The newest of a base's versions (YYYYMMDD, then .2, .3 ...).
const vkey = (v) => String(v).split(".").map((x) => x.padStart(10, "0")).join(".");
const newestOf = (vs) => [...vs].sort((a, b) => (vkey(a) < vkey(b) ? 1 : -1))[0];

// The disks below one in the tree, itself not included.
export function below(n, kids) {
  const out = [];
  const walk = (x) => (kids.get(x.id) || []).forEach((c) => { out.push(c); walk(c); });
  walk(n);
  return out;
}

// What can be done with a frozen disk: start a VM on it (the workbench).
// Out of date (old: why): still a layer that works, started as it is; Rebuild beside it makes the new one.
const startHere = (g, n, old = "") => (n.spec ? btn("Start", { startvm: n.spec, guest: g.guest,
  title: old ? `Start a separate VM on ${n.spec} as it is: out of date (${old}), not built again` : `Start a separate VM on ${n.spec}` }) : "");
// The details dialog of a row, as a menu item (its name opens it too).
const detailItem = (g, n) => btn("Details…", { detail: n.id, guest: g.guest });
// Its files (libguestfs, read-only), as the Docker page's Browse files; a VM's while it's stopped.
const diskLabel = (n) => (n.kind === "instance" ? `vm ${n.instance}` : n.kind === "base" ? `base ${n.version}` : n.kind === "setup" ? `setup (${n.version})` : n.key || n.id);
const browseItem = (g, n, running = false) => (!n.path ? ""
  : running ? '<button disabled title="Stop the VM first (or checkpoint it and browse the checkpoint)">Browse files</button>'
    : btn("Browse files", { dbrowse: n.id, guest: g.guest, blabel: diskLabel(n) }));
// The name of a row opens its details.
// A frozen disk's own settings in the tree: its label, and its VMs' network when it sets it.
// Its label, with a pen: the label and the pen open its Settings, where it's changed (here, not on another computer's page).
const ownTags = (n, g) => `${!n.label ? "" : g && n.id && !state.where
  ? ` <button type="button" class="dlabel dledit" data-detail="${esc(n.id)}" data-guest="${esc(g.guest)}" data-dtab="settings" title="${esc(n.label)}: its label (edit it in Settings)"><span class="dltext">${esc(n.label)}</span><span class="apen">✎</span></button>`
  : ` <span class="dlabel">${esc(n.label)}</span>`}${n.network === false ? ` <span title="Its VMs start without network (its Settings)">${badge("no network", "")}</span>`
  : n.network === true ? ` <span title="Its VMs start with network, whatever the machine says (its Settings)">${badge("network", "")}</span>` : ""}`;
const settingsItem = (g, n) => btn("Settings…", { detail: n.id, guest: g.guest, dtab: "settings", title: "Its label and its VMs' network" });
const detailLink = (g, n, html) => (n.id && !String(n.id).startsWith("source:") && !String(n.id).endsWith(":none")
  ? `<button class="linkish" data-detail="${esc(n.id)}" data-guest="${esc(g.guest)}" title="details">${html}</button>` : html);

// Whether this image version is the one a build of the machine is making now: its newest, while
// a build runs (an older unfinished one is a build that stopped).
function beingBuilt(g, version) {
  if (!(g.busy || []).length) return false;
  const vnum = (v) => String(v || "").split(".").map((x) => x.padStart(8, "0")).join(".");
  const newest = (g.disks || []).filter((d) => d.kind === "base" || d.kind === "source").map((d) => d.version)
    .sort((a, b) => (vnum(a) < vnum(b) ? 1 : -1))[0];
  return version === newest;
}

function diskRow(g, n, prefix, max, insts, lays, tw, kids) {
  const row = (cls, name, meta, actions = "") => `<div class="lrow inst disk ${cls}${n.cur ? " cur" : ""}" style="${tw}">${prefix}
    <div class="lname">${name}</div><div class="lmeta">${meta}</div><div class="lact">${actions}</div></div>`;
  const broken = n.broken ? ` ${badge("backing file missing", "bad")} <span class="muted" title="${esc(n.broken)}">${esc(n.broken.split("/").slice(-3).join("/"))}</span>` : "";
  const deps = below(n, kids).filter((x) => !["source", "env", "envadd"].includes(x.kind));
  if (n.kind === "source") {
    const files = n.files.map((f) => `<button class="linkish" data-dlinfo="${esc(f.file)}" title="${esc(f.url || f.file)}: details">${esc(f.file)}</button>${f.kind ? ` <span class="muted">(${esc(f.kind)})</span>` : ""}
      ${f.downloaded ? `<span class="muted">· downloaded ${esc(String(f.downloaded).slice(0, 10))}</span>` : ""}
      ${f.present ? `<span class="muted">· ${gb(f.bytes)} in downloads</span>`
        : f.replaced ? `<span class="muted" title="The file of that name in downloads now is a later download, not the one this was installed from">· replaced in downloads by a later copy</span>`
        : `<span class="muted">· removed from downloads${f.bytes ? ` (was ${gb(f.bytes)})` : ""}</span>`}`);
    const what = files.length ? files.join("<br>") : n.imported ? `<span class="muted">imported from</span> ${esc(n.imported)}`
      : n.unfinished && beingBuilt(g, n.version) ? '<span class="muted">nothing recorded yet: being built</span>'
      : n.unfinished ? '<span class="muted">nothing recorded: its build didn\'t finish</span>' : '<span class="muted">not recorded</span>';
    // An installer ISO still in downloads: Start boots a VM from it, on the base it installed
    // (or another disk of the machine, chosen in the dialog).
    const iso = n.files.find((f) => /\.iso$/i.test(f.file));
    const onto = (kids.get(n.id) || []).find((x) => x.kind === "base" && x.spec && !x.failed && !x.incomplete);
    // Its file's format (QCOW2, ISO, a compressed one...), as the daemon read it from the file.
    const fmt = (n.files.find((f) => f.format) || {}).format;
    return row("source", kindTag("source", iso ? "ISO" : fmt ? fmt.toUpperCase() : files.length ? "download" : n.unfinished ? "none" : "import"),
      `<span class="sz"></span><span class="what">${what}</span>`,
      iso?.present && onto ? btn("Start", { startvm: onto.spec, iso: n.version, guest: g.guest, title: `Start a VM that boots ${iso.file}` }) : "");
  }
  if (n.kind === "base") {
    const building = n.incomplete && beingBuilt(g, n.version);
    const st = n.failed ? badge("failed", "bad") : building ? badge("building", "run") : n.incomplete ? badge("unfinished", "warn") : n.missing ? badge("no disk", "bad") : n.current ? badge("current", "ok") : badge("older", "warn");
    const desc = n.plain ? (n.live ? "plain, booting its ISO (a live machine): nothing of wjtest's in it" : "plain, as it is: nothing of wjtest's in it")
      : n.by_hand && n.layout === "flat" ? "installed by hand: SSH, no wjtest setup"
        : n.layout === "flat" ? "the OS, desktop and wjtest's setup in one (flat)" : "the OS and desktop";
    const old = n.current && g.base_outdated
      ? ` ${outdatedBadge("outdated", "Rebuild base")}` : "";
    // One base disk can carry several versions' setups (Rebuild setup: a new version on it).
    const vs = n.versions || [];
    return row("base", `${kindTag("base")} ${detailLink(g, n, `<span>${esc(n.version)}</span>`)}${ownTags(n, g)}`,
      `${size(n.bytes, max)}${st}${old} <span class="muted what">${desc}${n.created ? ` · installed ${esc(n.created)}` : ""}${vs.length > 1 ? ` · under versions ${vs.map(esc).join(", ")}` : ""}${n.expires && !n.current ? ` · evaluation until ${esc(n.expires)}` : ""}</span>`,
      (n.failed || n.incomplete || n.missing ? "" : startHere(g, n)) +
        menu([detailItem(g, n), n.spec ? settingsItem(g, n) : "", browseItem(g, n), n.current ? rebuildBaseBtn(g) : "",
          n.failed || n.incomplete || n.missing || !n.version || n.layout !== "flat" ? "" : copyItem("image", `${g.guest}@${n.version}`, `${g.guest}'s image ${n.version}`, g.os === "macos"),
          // Not current (older, failed, stopped): deleted with the versions it carries and
          // what stands on them.
          n.current ? "" : baseMakeCurrent(g, vs.length ? vs : [n.version]),
          n.current ? deleteCurrent(g, olderOf(g)) : deleteVersion(g, n, below(n, kids), vs.length ? vs : [n.version])]));
  }
  if (n.kind === "setup") {
    const mine = n.version === g.image;
    const old = mine && g.setup_outdated ? ` ${outdatedBadge("outdated", "Rebuild setup")}` : "";
    // Each version is its setup layer on a base: current (new VMs and project layers start
    // here), else what still stands on it until reset.
    const on = below(n, kids);
    const vms = on.filter((x) => x.kind === "instance").length, lays = on.filter((x) => x.kind === "project" || x.kind === "saved").length;
    const what = [vms ? `${vms} VM${vms === 1 ? "" : "s"}` : "", lays ? `${lays} layer${lays === 1 ? "" : "s"}` : ""].filter(Boolean).join(", ");
    const state = mine ? `<span title="New VMs and project layers start here">${badge("current", "ok")}</span>`
      : `<span title="Not the current setup: new VMs and layers start on version ${esc(g.image || "")}'s">${badge("older", "warn")}</span> <span class="muted" title="${what ? "Until they're reset; Remove unused images deletes the version after" : "Remove unused images (System page) deletes it"}">${what ? `${what} still on it` : "nothing on it"} ·</span>`;
    return row("setup", `${kindTag("setup")} ${detailLink(g, n, `<span title="version ${esc(n.version)}">${esc(n.version)}</span>`)}${ownTags(n, g)}`,
      `${size(n.bytes, max)}${mine ? `${aliasCell("machine", g.guest, g.hw?.aliases || [])} ` : ""}${state}${old} <span class="muted what">wjtest's agent, SSH and session${n.built ? ` · ${when(n.built)}` : ""}</span>${broken}`,
      startHere(g, n) + menu([detailItem(g, n), mine && !g.plain ? addEnvHere(`vm:${g.guest}`) : "", settingsItem(g, n), browseItem(g, n), mine ? rebuildSetupBtn(g) : canMakeCurrent(g, n.version) ? makeCurrentItem(g, n.version) : "",
        copyItem("image", `${g.guest}@${n.version}`, `${g.guest}'s image ${n.version}`, g.os === "macos"),
        mine ? deleteCurrent(g, olderOf(g)) : deleteVersion(g, n, on)]));
  }
  if (n.kind === "project") {
    const l = lays.get(n.key) || {};
    // Its tools, then its vcpkg libraries: the first few on the row, all of them on hover (and
    // with their versions in its details' Packages).
    const asked = n.tools ? [...(n.tools.toolsets || []), ...(Array.isArray(n.tools.packages) ? n.tools.packages : [])].join(", ") : "";
    const vc = vcpkgAsked(n.tools);
    const tools = n.tools ? [asked, vc.length ? `vcpkg: ${vc.join(", ")}` : ""].filter(Boolean).join(" · ") || "packages" : "";
    const what = n.tools ? esc([asked, vc.length ? `vcpkg: ${vc.slice(0, 3).join(", ")}${vc.length > 3 ? ` +${vc.length - 3}` : ""}` : ""].filter(Boolean).join(" · ") || "packages")
      : `${esc(n.project || "")} build dependencies`;
    const r = n.erow;
    // An environment's layer that isn't one of config.toml's: a project's (named, defined in its
    // wjtest.toml), or unnamed (only its list of tools).
    const theirs = n.tools && !r && (l.envs || []).length;
    // On another computer's machine: the level below one of this computer's environments.
    const under = n.tools && !r && (g.env_rows || []).find((x) => x.on_name && x.on === n.key);
    const label = r ? esc(r.env) : theirs ? esc(l.envs.join(", ")) : under ? esc(under.on_name)
      : n.tools ? '<span class="muted">unnamed</span>' : esc(n.key);
    const nameIt = n.tools && !r && !l.building && !state.where;
    // Out of date by its own record (today's wjtest, or the setup under it, makes another): as
    // config.toml's environments are, with Rebuild (from that record; its aliases go along).
    const old = n.tools && !r && l.outdated;
    const oldBadge = !old ? "" : l.replaced
      ? `<span title="Out of date: ${esc(l.why)}. It's been built again (${esc(l.now)}); this one stays while something uses it.">${badge("out of date", "warn")}</span> `
      : `<span title="Out of date: ${esc(l.why)}. It's built again when it's next used, or with Rebuild.">${badge("out of date", "warn")}</span> `;
    const rebuild = old && !l.replaced && !state.where
      ? updateHoldBtn("Rebuild", { layerrebuild: n.key, guest: g.guest, title: `Out of date: ${l.why}. Builds it again from what it recorded: the same tools, in its place${(l.aliases || []).length ? "; its aliases move to it" : ""}.` }) : "";
    return row("layer", `${n.tools ? kindTag("env", "env") : kindTag("layer")} ${detailLink(g, n, `<span title="${esc(n.key)}">${label}</span>`)}${theirs ? [...new Set(l.envs.map((e) => l.env_projects?.[e] || ""))].map(projChip).join("") : ""}${nameIt && !theirs ? nameEnvIcon(`vm:${g.guest}`, n.tools) : ""}${ownTags(n, g)}`,
      `${size(n.bytes, max)}${r ? `${aliasCell("env", envRef(r), r.alias ? [r.alias] : [])} ${envState(r)} `
        // An environment's layer not in config.toml: aliases of the layer itself (a Rebuild moves them).
        : n.tools && !state.where && !l.building ? `${aliasCell("layer", `${g.guest}/${n.key}`, l.aliases || [])} ${oldBadge}${(l.changed || []).length ? `${changedTag(l.changed)} ` : ""}` : ""}${l.building ? badge("building", "run") + " " : ""}<span class="muted what" title="${esc(tools)}">${what}${n.built ? ` · ${when(n.built)}` : ""}</span>${builtOn(g, n)}${broken}`,
      l.building ? cancelBuild(g.guest, n.key, r?.building, r?.env) : (r ? envBuild(r) : changedBtn(l.changed, `vm:${g.guest}`) || rebuild) + startHere(g, n, r?.state === "old" ? r.why : old ? l.why : "") + menu([detailItem(g, n), settingsItem(g, n), browseItem(g, n),
        l.building ? "" : copyItem("layer", `${g.guest}/${n.key}`, `layer ${n.key}`, g.os === "macos"),
        ...(r ? [...envItems(r), deleteOnIt(g, n, deps)] : [theirs && !state.where && !l.building && !l.env_projects?.[l.envs[0]] ? addEnvHere(`vm:${g.guest}`, l.envs[0]) : "", nameIt ? nameEnvItem(`vm:${g.guest}`, n.tools, !!theirs, theirs ? projNames(l) : "") : "", deleteLayer(g, n, deps)])]));
  }
  if (n.kind === "env") {
    const r = n.erow;
    return row("layer", `${kindTag("env", "env")} <span>${esc(r.env)}</span>`,
      `${aliasCell("env", envRef(r), r.alias ? [r.alias] : [])} ${envState(r)} <span class="muted what">${esc(toolNames(r).join(", "))}</span>${n.waits && r.base ? ` <span class="muted">on ${esc(r.base)}</span>` : ""}`, envBuild(r) + menu(envItems(r)));
  }
  if (n.kind === "envadd") return row("layer", addEnvLink(`vm:${g.guest}`), "");
  if (n.kind === "saved") {
    const facts = [n.note ? esc(n.note) : "saved by hand", n.owner ? `by ${esc(n.owner)}` : "", n.built ? when(n.built) : "",
      n.consistency && n.consistency !== "clean shutdown" ? esc(n.consistency) : "", n.expires ? `until ${esc(n.expires)}` : ""].filter(Boolean);
    return row("saved", `${kindTag("saved")} ${detailLink(g, n, `<span title="${esc(n.key)}">${esc(n.key)}</span>`)}${ownTags(n, g)}`,
      `${size(n.bytes, max)}${layerNames(lays.get(n.key))} <span class="muted what">${facts.join(" · ")}</span>${builtOn(g, n)}${broken}`,
      startHere(g, n) + menu([detailItem(g, n), settingsItem(g, n), nameLayerItem(g, n), browseItem(g, n),
        copyItem("layer", `${g.guest}/${n.key}`, `the saved layer ${n.key}`, g.os === "macos"), deleteLayer(g, n, deps)]));
  }
  const i = insts.get(n.instance);
  if (!i || n.empty) {
    return row("", `${kindTag("instance", "vm")} <span class="muted">${esc(n.instance)}</span>`,
      `<span class="sz"></span><span class="muted">no disk yet (made on its layer when it starts)</span>`,
      i ? instanceActions(i, true) : "");
  }
  return row("", `${kindTag("instance", "vm")} <a href="${link(`running/vm/${esc(i.guest)}/${esc(i.instance)}`)}">${esc(i.instance)}</a>
      ${lifeBadge(i)}${i.running ? netChip(state.where, i.ref) : ""}`,
    `${size(n.bytes, max)}${instanceFacts(i)}${broken}`, instanceActions(i, true, [browseItem(g, n, i.running)]));
}

// How long an instance lives (the workbench): kept until discarded, temporary (a lease), or
// read-only (nothing kept).
export function lifeBadge(i) {
  const life = i.life || "temporary";
  const label = { kept: "kept", temporary: "temporary", readonly: "read-only" }[life] || life;
  // The owner shows here only when no lease names the user already.
  return `<span class="life" title="${esc(i.on ? `made on ${i.on}` : "")}">${label}${i.owner && !i.lease ? ` · ${esc(i.owner)}` : ""}</span>`;
}

// A small menu of further actions.
export const menu = (items) => {
  const html = items.filter(Boolean).filter((x, k, a) => x !== menuSep || (k > 0 && k < a.length - 1)).join("");
  return html ? `<div class="menu"><button class="menubtn" data-menu="1" title="more" aria-label="more actions">⋯</button><div class="menuitems">${html}</div></div>` : "";
};
