// wjtest's web UI: Views: the pages' shared parts. (ui/app.js loads the modules.)
import { $main, link, state } from "./core.js";
import { esc } from "./helpers.js";
import { badge, btn, dur, gb, guardBtn, holdBtn, infoTip, left, longBtn, updateHoldBtn } from "./screentools.js";
import { act } from "./runningtabs.js";
import { waitJob } from "./disks.js";
import { buildCancel, diskRows, menu } from "./hardware.js";
import { engineTag, machIco, sico } from "./machines.js";
import { needsPerson } from "./dashboard.js";
import { aliasCell, envItems, envRef, envState, toolNames } from "./docker.js";
import { newRunItem } from "./dockerparts.js";
import { copySlot } from "./errors.js";
import { aliasesItem, appearanceItem, copyItem, dialog, hardwareItem, signinItem } from "./workbench.js";
import { refreshSoon } from "./theme.js";
import { bpLink } from "./blueprints.js";

// ---- views --------------------------------------------------------------------------------
// What can be done with an instance: the everyday actions in sight, the destructive ones
// (held down to act) in its menu, after the workbench's.
// VMs being stopped from this page (their stop job under way): "<computer>|<ref>" -> {job, t0}.
// Keyed by computer too: a VM on a node and one here may share a name.
export const vmStopping = new Map();
const stopKey = (ref, where = state.where) => `${where || ""}|${ref}`;
export function markStopping(ref, job) {
  const where = state.where || "", key = stopKey(ref, where);
  vmStopping.set(key, { job, t0: Date.now() });
  // Its job's end, asked of the computer it runs on (not whichever page is open by then); a
  // job that can't be read (gone, the daemon restarted) ends the mark too.
  return waitJob(job, undefined, where).catch(() => null).finally(() => vmStopping.delete(key));
}
// A VM's stop under way, if any. A stop takes at most 60 s before QEMU is stopped anyway: a mark
// much older is stale (its end missed), and goes.
export function stoppingOf(ref) {
  const key = stopKey(ref), x = vmStopping.get(key);
  if (x && Date.now() - x.t0 > 150000) { vmStopping.delete(key); return null; }
  return x || null;
}
export function instanceActionParts(i) {
  const p = `/instances/${encodeURIComponent(i.guest)}/${encodeURIComponent(i.instance)}`;
  const main = [], danger = [];
  const stopping = i.running && stoppingOf(i.ref);
  if (stopping) {
    // Asked to shut down: the guest has up to 60 s before QEMU is stopped anyway; Stop now
    // doesn't wait.
    main.push(`<button disabled data-stopping="${esc(i.ref)}" title="The guest was asked to shut down; QEMU is stopped anyway after 60 s">Shutting down… ${Math.round((Date.now() - stopping.t0) / 1000)} s</button>`,
      guardBtn("Stop now", { act: `${p}/kill`, label: `kill ${i.ref}`, title: "Don't wait for the guest: stop it at once, like pulling the plug." }));
    return { main, danger, more: [] };
  }
  if (i.running) {
    // Stopping loses work when it isn't on the disk: a read-only VM's writes, a live system's
    // session (a VM booting an ISO). Then Stop is held for a second, against a stray click.
    const stop = { act: `${p}/stop`, label: `stop ${i.ref}` };
    main.push(btn("Watch", { href: link(`running/vm/${i.guest}/${i.instance}`) }),
      i.life === "readonly" || i.boots_iso ? guardBtn("Stop", stop) : btn("Stop", stop));
    // Suspend: its memory saved, its next start carries on where it was. Kept VMs only; the
    // reason shows when it can't (GL graphics, Windows, temporary).
    if (i.life === "kept" && i.suspend_refusal !== undefined) {
      main.push(i.suspend_refusal
        ? `<button disabled title="${esc(`Can't suspend: ${i.suspend_refusal}`)}">Suspend</button>`
        : btn("Suspend", { act: `${p}/suspend`, label: `suspend ${i.ref}`,
          title: "Save its memory and stop it: starting it again carries on exactly where it was" }));
    }
    danger.push(holdBtn("Kill", { act: `${p}/kill`, label: `kill ${i.ref}`, confirm: `Kill ${i.ref} now? Like pulling the plug: unsaved state in the guest is lost.` }));
  } else {
    if (i.life === "kept") {
      main.push(i.suspended ? btn("Resume", { act: `${p}/start`, label: `resume ${i.ref}`, start: "1", title: "Carry on where it was suspended" })
        : btn("Start", { act: `${p}/start`, label: `start ${i.ref}`, start: "1" }));
    }
    if (i.suspended) {
      danger.push(holdBtn("Discard saved memory", { act: `${p}/forget-state`, label: `forget ${i.ref}'s saved memory`,
        confirm: `Throw away ${i.ref}'s saved memory? Starting it then boots it fresh from its disk.` }));
    }
    // `default` resets to the current image; other VMs to the layer they were made on.
    danger.push(holdBtn("Reset", { act: `${p}/reset`, label: `reset ${i.ref}`, confirm: i.instance === "default"
        ? `Reset ${i.ref}? What it wrote is thrown away (deployed builds too); it starts again on the current image.`
        : `Reset ${i.ref}? What it wrote is thrown away; it starts again on ${i.on || "its layer"}.` }),
      holdBtn("Discard", { act: `${p}/discard`, label: `discard ${i.ref}`, reload: "1", confirm: i.instance === "default"
        ? `Delete ${i.ref} and everything in it (deployed builds, settings)? Using the machine's name (wjtest vm up ${i.guest}) makes a new one on the current image.`
        : `Delete ${i.ref} and everything it wrote?` }));
  }
  if (i.lease && !i.lease.kept) {
    main.push(btn("Extend", { extend: i.lease.id, title: "Reset the lease's idle timer" }));
    danger.push(holdBtn("Release", { release: i.lease.id, confirm: `Release ${i.ref}? A leased instance is stopped and deleted.` }));
  }
  return { main, danger, more: workbenchActions(i) };
}
export const menuSep = "<hr>";
export function instanceActions(i, compact = false, extra = []) {
  const { main, danger, more: own } = instanceActionParts(i);
  const more = [...extra, ...own];
  if (compact) {
    // In the tree: Start in sight (a stopped VM), everything else in its menu.
    const start = main.filter((b) => b.includes('data-start="1"'));
    const rest = main.filter((b) => !start.includes(b));
    return start.join("") + menu([...rest, ...more, ...(danger.length && (rest.length || more.length) ? [menuSep] : []), ...danger]);
  }
  return main.join("") + more.join("") + menu(danger);
}

// Saving and keeping (the workbench).
function workbenchActions(i) {
  const ref = { guest: i.guest, inst: i.instance };
  const out = [];
  if (i.life !== "readonly" && i.disk) out.push(btn("Save as layer…", { savelayer: "1", ...ref, running: i.running ? "1" : "" }));
  if (i.life !== "readonly" && i.running) out.push(btn("Checkpoint disk…", { checkpoint: "1", ...ref,
    title: "Save its disk as a layer while it keeps running. Memory isn't kept: a VM started on it boots fresh" }));
  if (i.instance !== "default" && i.life !== "readonly" && (i.lease || i.life === "kept")) {
    if (i.life === "kept") { if (i.lease) out.push(btn("Make temporary", { keep: "0", ...ref })); }
    else out.push(btn("Keep", { keep: "1", ...ref, title: "keep it until discarded, with no idle or time limit" }));
  }
  if (i.life === "kept" && !i.running && !i.suspended) out.push(copyItem("vm", `${i.guest}/${i.instance}`, i.ref || `${i.guest}/${i.instance}`, i.os === "macos"));
  return out.filter(Boolean);
}

// What runs against an instance (or a container target): a bar when there's a percentage,
// the status line, who set it in the tooltip. Updated in place by "progress" events.
export function progHtml(p) {
  if (!p) return "";
  const pct = p.progress == null ? null : Math.round(p.progress);
  return `<span class="prog" title="${esc(p.by || "")}">${pct == null ? '<span class="pbar busy"><span></span></span>'
    : `<span class="pbar"><span style="width:${pct}%"></span></span><span class="pct">${pct}%</span>`}<span class="pstatus" title="${esc(p.status || "")}">${esc(p.status || "")}</span></span>`;
}
export const progSlot = (ref, p) => `<span class="progslot" data-prog="${esc(ref)}">${progHtml(p)}</span>`;

// One line of facts about an instance.
export function instanceFacts(i) {
  const facts = [];
  if (i.lease) facts.push(esc(i.lease.user), i.lease.kept ? "" : esc(left(i.lease)));
  if (i.running && i.uptime_s != null) facts.push(`up ${dur(i.uptime_s)}`);
  if (i.port && !state.where) facts.push(`ssh ${i.port}`);   // a node's ports are its own
  const suspended = !i.running && i.suspended
    ? `<span title="Its memory is saved: starting it carries on where it was${typeof i.suspended === "string" ? ` (suspended ${esc(i.suspended.replace("T", " "))})` : ""}">${badge("suspended", "run")}</span>` : "";
  return `${i.running ? (stoppingOf(i.ref) ? badge("stopping", "warn") : badge("running", "live")) : suspended || badge("stopped", "")}
    ${i.hold ? badge(`${i.hold.label} · ${i.hold.user}`, "run") : ""}
    <span class="muted">${facts.filter(Boolean).join(" · ")}</span>${progSlot(i.ref, i.progress)}`;
}

// Tree lines in front of a row: a │ for each ancestor with more below it, then ├ or └.
// They go in a column of their own (.ltree), as wide as the row is deep (the row's --tw), which
// spans the row's lines when the name, facts and actions stack on a narrow screen.
export const treeCell = (pre, last) => `<div class="ltree">${treePrefix(pre, last)}</div>`;
export const treeWidth = (pre) => `--tw:${(pre.length + 1) * 20}px`;
export const treePrefix = (pre, last) => pre.map((more) => `<span class="tl${more ? " pipe" : ""}"></span>`).join("") +
  `<span class="branch${last ? "" : " mid"}"></span>`;
export const when = (s) => (s ? esc(String(s).slice(0, 16).replace("T", " ")) : "");
// A disk's size, with a bar against the machine's largest disk.
export const size = (b, max) => `<span class="sz" title="${(b / 1024 ** 2).toFixed(0)} MiB on disk"><span class="szbar"><span style="width:${max ? Math.max(2, Math.round((100 * b) / max)) : 0}%"></span></span>${gb(b)}</span>`;
// With its icon (sico; KIND_ICO: a disk's kind, a container image's), when it has one.
const KIND_ICO = { source: "install", base: "disc", setup: "daemon", layer: "layers", project: "layers", env: "toolbox", tools: "toolbox",
  saved: "bookmark", tweak: "bookmark", instance: "qemu", container: "docker", image: "disc" };
export const kindTag = (k, label) => `<span class="kind k-${k}">${KIND_ICO[k] ? sico(KIND_ICO[k]) : ""}${esc(label || k)}</span>`;

// "3 days ago": how long since an epoch time.
export function ago(t) {
  const s = Date.now() / 1000 - t;
  if (s < 90) return "just now";
  for (const [n, unit] of [[86400 * 30, "month"], [86400 * 7, "week"], [86400, "day"], [3600, "hour"], [60, "minute"]]) {
    if (s >= n) { const k = Math.floor(s / n); return `${k} ${unit}${k === 1 ? "" : "s"} ago`; }
  }
  return "just now";
}

// Machines and containers: the most recently used first; one not used within `days` (local
// calendar days; 1: today) starts folded, unless opened or closed by hand (remembered per name,
// under `key`).
function foldState(key) {
  try { return JSON.parse(localStorage.getItem(key) || "{}"); } catch (_) { return {}; }
}
export function foldOpen(key, name, lastActive, keepOpen, days = 1) {
  const saved = foldState(key);
  if (name in saved) return saved[name];
  const since = new Date();
  since.setHours(0, 0, 0, 0);
  since.setDate(since.getDate() - (days - 1));
  return Boolean(keepOpen || (lastActive && lastActive * 1000 >= since.getTime()));
}
// The ▸/▾ buttons (data-fold="<name>") fold their nearest `selector`, remembered under `key`.
export function wireFolds(key, selector) {
  // Only the fold buttons of these cards (the Dashboard has machines' and Docker's), once each.
  $main.querySelectorAll(`${selector} [data-fold]:not([data-wired])`).forEach((b) => (b.dataset.wired = "1") && b.addEventListener("click", () => {
    const open = b.closest(selector).classList.toggle("folded") === false;
    b.textContent = open ? "▾" : "▸";
    b.setAttribute("aria-expanded", String(open));
    b.title = open ? "fold" : "unfold";
    const s = foldState(key);
    s[b.dataset.fold] = open;
    try { localStorage.setItem(key, JSON.stringify(s)); } catch (_) { /* no storage */ }
  }));
}
export const foldBtn = (name, open) => `<button class="mtoggle" data-fold="${esc(name)}" aria-expanded="${open}" title="${open ? "fold" : "unfold"}">${open ? "▾" : "▸"}</button>`;
export const usedAgo = (t) => (t ? `<span title="${esc(new Date(t * 1000).toLocaleString())}">used ${ago(t)}</span>` : "not used yet");
export const byRecent = (name) => (a, b) => (b.last_active || 0) - (a.last_active || 0) || a[name].localeCompare(b[name]);
// The most recently used first, as the page first drew them: its live refreshes keep that
// order (no rows jumping about while it's open); new ones go at the end. Taken afresh each
// time the page is opened (route() forgets it when the view changes).
export function stableOrder(key, items, name) {
  const fresh = [...items].sort(byRecent(name));
  const known = state.orders[key];
  if (!known) {
    state.orders[key] = fresh.map((x) => x[name]);
    return fresh;
  }
  const at = new Map(known.map((n, i) => [n, i]));
  const out = [...items.filter((x) => at.has(x[name])).sort((a, b) => at.get(a[name]) - at.get(b[name])),
    ...fresh.filter((x) => !at.has(x[name]))];
  state.orders[key] = out.map((x) => x[name]);
  return out;
}

// Building a machine's layers again, from its menu, its current base
// and setup rows: a new image version either way; the VMs on the current one stay there
// until reset. The setup: on the same base, in minutes. The base: from the download up.
export function rebuildSetupBtn(g, label = g.setup_outdated ? "Rebuild setup (outdated)" : "Rebuild setup") {
  // A Windows image (flat: its setup is in its base) or a macOS one without a setup layer: the whole image again.
  if (!g.image || ((g.os === "windows" || g.os === "macos") && g.versions.find((v) => v.current)?.layout !== "layered")) return "";
  // On an outdated base: asks whether to rebuild the base too.
  if (g.base_outdated) return btn(`${label}…`, { rebuildchoice: "vm", name: g.guest, title: "wjtest's setup layer again (its base is outdated too: a choice follows)" });
  return longBtn(label, { act: `/images/${g.guest}/setup`, label: `rebuild ${g.guest}'s setup`,
    title: "wjtest's setup layer again: a new version on the same base (a few minutes, no download). " +
      "The VMs on the current version stay there until reset, and project layers rebuild when next used." });
}
// Outdated: one button beside the machine's menu that brings both up to date (a fresh install,
// then wjtest's setup on it), as Rebuild base does. Its border matches the outdated badges.
function updateBtn(g) {
  const cur = g.versions.find((v) => v.current);
  // Only what's outdated: the setup alone on the base there is (minutes, no download) when the
  // base is up to date; a fresh install, then the setup, when the base isn't.
  if (!g.base_outdated) {
    return updateHoldBtn("Update", { act: `/images/${g.guest}/setup`, label: `update ${g.guest}'s setup`,
      title: "Setup outdated: wjtest's setup layer again, on the base there is (a few minutes, no download); " +
        "the VMs on the current version stay there until reset, and project layers rebuild when next used." });
  }
  return updateHoldBtn("Update", { act: `/images/${g.guest}/update`, label: `update ${g.guest}`,
    title: `${g.setup_outdated ? "Base and setup" : "Base"} outdated: ` +
      `a fresh install, then wjtest's setup on it (20-60 min, about ${cur ? gb(cur.bytes + cur.setup_bytes) : "10 GiB"} of disk); ` +
      `the current version stays until the VMs using it are reset.` +
      (needsPerson(g) ? " Set up by hand: the new base waits on its install screen for manual setup." : "") });
}

export function rebuildBaseBtn(g, label = g.base_outdated ? "Rebuild base (outdated)" : "Rebuild base") {
  if (!g.image) return "";
  const cur = g.versions.find((v) => v.current);
  return longBtn(label, { act: `/images/${g.guest}/update`, label: `rebuild ${g.guest}`,
    title: g.os === "windows" ? "A fresh install of Windows, then wjtest's setup on it."
      : g.os === "macos" ? "A fresh install of macOS from its restore image (Setup Assistant again), then wjtest's setup on it."
      : "A fresh install of the OS and desktop, then wjtest's setup on it.",
    tip: `It downloads and installs (20-60 min) and needs about ${cur ? gb(cur.bytes + cur.setup_bytes) : "10 GiB"} of disk; ` +
      `the current version stays until the VMs using it are reset.` });
}
// Rebuilding setup on an outdated base: the setup alone, on the base there is (minutes), or
// the base and then the setup (a fresh install). Never the base without saying so.
export async function rebuildChoice(kind, name) {
  const opt = (v, label, hint, checked) => `<label class="opt"><input type="radio" name="what" value="${v}"${checked ? " checked" : ""}>
    <span><strong>${label}</strong><br><small class="muted">${hint}</small></span></label>`;
  const vm = kind === "vm";
  const f = await dialog(`Rebuild ${name}'s setup`, `<p>${esc(name)}'s base is outdated too: it was built from an older
      recipe than wjtest's.</p><div class="opts">
    ${opt("setup", "The setup only, on the base it has", vm ? "A few minutes, no download; the base stays as it is." : "The setup image again; the base image stays as it is.", true)}
    ${opt("both", "The base and the setup", vm ? "A fresh install (20-60 min, downloads), then the setup on it." : "A fresh distribution image and desktop, then the setup on it.", false)}</div>
    <p class="muted">${vm ? "Either way it's a new version: the VMs on the current one stay there until reset." : "Running containers keep their images; project images rebuild on their next run."}</p>`,
  { submit: "Rebuild" });
  if (!f) return;
  const action = f.what === "both" ? "update" : "setup";
  const path = vm ? `/images/${name}/${action}` : `/containers/${name}/${action}`;
  if (await act(path, f.what === "both" ? `rebuild ${name}` : `rebuild ${name}'s setup`)) refreshSoon(0);
}

export const outdatedBadge = (what, fix) => `<span title="Built from an older recipe than wjtest's: ${fix}">${badge(what, "warn")}</span>`;

// What removing a machine takes along besides its disks.
const machEnvs = (g) => { const own = (g.env_rows || []).filter((r) => !r.mine), al = [...(g.hw?.aliases || []), ...own.map((r) => r.alias).filter(Boolean)], e = own.map((r) => r.env);
  return `${e.length ? ` Its environments come off it: ${e.join(", ")}. The lists of tools stay.` : ""}${al.length ? ` Its alias${al.length === 1 ? "" : "es"} ${al.join(", ")} go${al.length === 1 ? "es" : ""} too.` : ""}`; };
// Its current setup has a row (where its alias box is).
const hasSetupRow = (g) => (g.disks || []).some((n) => n.kind === "setup" && n.version === g.image);
// The machine row, then its disks as a tree: what each image version was built from, its base
// and setup layers, the project layers on them and the instances on those.
// An environment's layer whose environment asks for something else now (envs.changed_since):
// said on it (and on what's built on it, onIt); its next use builds a new one, this one stays.
const changedWhat = (ch) => [ch.added.length ? `adds ${ch.added.join(", ")}` : "", ch.removed.length ? `drops ${ch.removed.join(", ")}` : "",
  ch.vcpkg ? "other vcpkg libraries" : ""].filter(Boolean).join("; ");
export const changedTag = (changed, onIt = false) => (changed || []).map((ch) => {
  const what = `${ch.name} has changed since ${onIt ? "the layer under this image was" : "this was"} built: it ${changedWhat(ch) || "asks for something else"} now.`;
  if (onIt) return `<span title="${esc(`${what} Its next run builds this project image again, on ${ch.name} as it is now.`)}">${badge("older env", "warn")}</span>`;
  if (ch.building) return `<a href="${link(`job/${encodeURIComponent(ch.building)}`)}" title="${esc(`${what} It's being built as it is now, beside this one (which stays): its log.`)}">${badge("building", "run")}</a>`;
  return ch.replaced
    ? `<span title="${esc(`${what} The current ${ch.name} is built beside it; this one stays (with what was built on it) until removed.`)}">${badge("older", "warn")}</span>`
    : `<span title="${esc(`${what} Rebuild builds the current ${ch.name} beside it (else its next use does); this one stays.`)}">${badge("out of date", "warn")}</span>`;
}).join(" ");
// Its Rebuild: the environment as it is now, built beside it (POST /containers/tools <env>@<place>).
export const changedBtn = (changed, place) => {
  const busy = (changed || []).find((x) => x.building);
  if (busy) return state.where ? "" : buildCancel(busy.building, `building ${busy.name}`);
  const ch = (changed || []).find((x) => !x.replaced);
  return ch && !state.where ? updateHoldBtn("Rebuild", { envbuild: `${ch.name}@${place}`,
    title: `${ch.name} ${changedWhat(ch) ? `${changedWhat(ch)} now` : "has changed"}: builds it as it is now, beside this one (which stays).` }) : "";
};
export function guestRows(g) {
  const cur = g.versions.find((v) => v.current);
  const image = cur ? `image ${esc(cur.version)} · ${gb(g.disk_bytes)} on disk`
    : g.image ? "" : "not built yet";
  // The blueprint it's made from (a link), with the version its current image was built from.
  const bf = g.built_from || {};
  const from = g.catalog ? ` · <a href="${bpLink(g.catalog)}" title="${esc(bf.name ? `its image was built from ${bf.name} v${bf.version || "?"} (${(bf.hash || "").slice(0, 12)})` : "its blueprint")}">${esc(g.catalog)}</a>${bf.version ? ` v${esc(bf.version)}` : ""}${g.desktop ? "/" + esc(g.desktop) : ""}` : "";
  const del = `Delete ${g.guest}? This removes ALL its image versions and instances, including the default ` +
    `instance's disk (with whatever is deployed in it). Getting it back means creating the image again (20-60 min, downloads).`;
  const building = g.busy.length > 0;
  const running = g.instances.filter((i) => i.running).length;
  const open = foldOpen("wjtest.machineOpen", g.guest, g.last_active,
    building || (g.queued || []).length || running || !g.image, 3);
  const used = usedAgo(g.last_active);
  const nvm = g.instances.length;
  const rows = [`<div class="lrow guest${g.image ? "" : " notbuilt"}">
    <div class="lname">${foldBtn(g.guest, open)}${machIco(g)}<strong>${esc(g.guest)}</strong>${(g.hw?.aliases || []).length && !hasSetupRow(g) ? ` <span class="muted calias" title="Its aliases: also accepted wherever it's named (its menu: Aliases…)">also ${g.hw.aliases.map(esc).join(", ")}</span>` : ""}${engineTag(g)}${g.made_by === "start" ? ' <span class="stnew" title="Added by Start to run something on (Start, Make one): like any other machine">from Start</span>' : ""}${(g.same_as || []).length ? ` <span title="${esc(`Built from the same blueprint and desktop as ${g.same_as.join(", ")}: one of them is enough, unless their hardware differs. One machine runs many VMs at once.`)}">${badge(`same as ${g.same_as.join(", ")}`, "warn")}</span>` : ""}
      <span class="muted desc">${esc(g.desc)}</span></div>
    <div class="lmeta"><div class="row" style="gap:6px">${g.plain ? `<span title="No wjtest tools installed: screen access only (no SSH, no checks). Install them from the machine's menu: Install wjtest tools">${badge(g.live ? "plain · live CD" : "plain", "")}</span>` : ""}${running ? badge(`${running} running`, "live") : ""}${g.setup_outdated ? outdatedBadge("setup outdated", "Rebuild setup") : ""}${g.base_outdated ? outdatedBadge("base outdated", "Rebuild base") : ""}${building ? g.busy.map((b) => badge(b, "run")).join(" ") : ""}
      <span class="muted">${nvm ? `${nvm} VM${nvm === 1 ? "" : "s"} · ` : ""}${used}</span></div>
      ${copySlot(g.guest)}
      <div class="muted" style="font-size:13px">${image}${from}${g.expires ? ` · evaluation until ${esc(g.expires)}` : ""} · ${Math.round(g.mem_mb / 1024)} GiB RAM${g.hw?.sound ? ' · <span title="Its VMs have a sound card, playing through the Mac\'s own output (its menu: Hardware…)">sound</span>' : ""}${g.hw?.custom ? ` · <span title="${esc(`Disk ${g.hw.disk_bus}, network ${g.hw.nic}, display ${g.hw.video}${g.hw.qemu_args ? ", extra QEMU arguments" : ""} (its menu: Hardware…)`)}">custom hardware</span>`
      : g.hardware === "compatible" ? ' · <span title="A SATA disk, an e1000 network card, a standard VGA">legacy hardware</span>' : ""}</div></div>
    <div class="lact">${g.image
      ? (!building && (g.setup_outdated || g.base_outdated) ? updateBtn(g) : "") + menu([g.plain ? "" : newRunItem(g.guest),
          g.plain && !g.live && !building ? longBtn("Install wjtest tools", { letin: g.guest, title: "Copies its disk into a new version and opens it in the install screen, which says what to run. It adds SSH access for wjtest and its setup.",
            tip: "The current version stays, and its VMs run on it, until nothing uses it. On a live CD, install the OS onto the disk first: the setup command refuses a live system." }) : "",
          rebuildSetupBtn(g), rebuildBaseBtn(g), hardwareItem(g), appearanceItem(g), signinItem(g), hasSetupRow(g) ? "" : aliasesItem(g),
          // Its current image (each version's own row has one for that version).
          copyItem("image", `${g.guest}@${g.image}`, `${g.guest}'s image ${g.image}`, g.os === "macos"),
          menuSep, holdBtn("Delete machine", { act: `DELETE /images/${g.guest}`, label: `delete ${g.guest}`, confirm: del })])
      : (building ? "" : `<span class="muted asmall" style="align-self:center">20–60 min</span> ${longBtn("Build", { act: `/images/${g.guest}/create`, label: `build ${g.guest}`, title: "It downloads and installs: 20 to 60 minutes." }, "primary")}`) +
        (g.user_defined && !building ? menu([hardwareItem(g), appearanceItem(g), signinItem(g), aliasesItem(g), menuSep, (g.has_disks ?? ((g.versions || []).length || (g.instances || []).length || (g.layers || []).length))
          ? holdBtn("Remove machine and its disks", { act: `DELETE /machines/${g.guest}?images=1`, label: `remove ${g.guest}`, reload: "1",
              confirm: `Remove the machine ${g.guest}: its images, layers and VMs (with what's in them), then its definition?${machEnvs(g)}` })
          : holdBtn("Remove machine", { act: `DELETE /machines/${g.guest}`, label: `remove ${g.guest}`, reload: "1", confirm: `Remove the machine ${g.guest} (its definition)?${machEnvs(g)}` })]) : "")}</div>
  </div>`];
  return `<div class="panel list mcard${open ? "" : " folded"}" data-mcard="${esc(g.guest)}">${rows.join("")}
    <div class="mbody">${diskRows(g)}${g.image ? "" : (g.env_rows || []).map((r) => `<div class="lrow inst disk"><div class="lname">${kindTag("env", "env")} <span>${esc(r.env)}</span></div>
      <div class="lmeta">${aliasCell("env", envRef(r), r.alias ? [r.alias] : [])} ${envState(r)} <span class="muted what">${esc(toolNames(r).join(", "))}</span></div><div class="lact">${menu(envItems(r))}</div></div>`).join("")}</div></div>`;
}

// Left over: disk folders (images, layers, instances) of no machine defined here: its
// definition deleted or renamed by hand. Nothing lists them otherwise, so each is here with
// Remove (refused while a VM still runs from them).
export function leftoverMachinesCard(left) {
  if (!left.length) return "";
  const open = foldOpen("wjtest.machineOpen", "leftover", null, false, 3);
  const rows = left.map((x) => `<div class="lrow inst"><div class="lname"><strong class="mono">${esc(x.name)}</strong>${x.running ? ` ${badge("running", "live")}` : ""}</div>
      <div class="lmeta muted" style="font-size:13px">${x.dirs.map((dd) => `<span title="${esc(dd.path)}">${esc(dd.kind)} ${esc(dd.size)}</span>`).join(" · ")}${x.catalog ? ` · from <a href="${bpLink(x.catalog)}">${esc(x.catalog)}</a>` : ""}</div>
      <div class="lact">${x.running ? `<button disabled title="A VM still runs from these disks: stop it first">Remove</button>`
        : holdBtn("Remove", { act: `DELETE /machines/leftover/${x.name}`, label: `remove ${x.name}'s left-over disks`, reload: "1",
          confirm: `Delete ${x.name}'s disk folders (${x.dirs.map((dd) => `${dd.kind} ${dd.size}`).join(", ")}), with everything in them?` })}</div></div>`);
  const free = left.filter((x) => !x.running);
  return `<div class="panel list mcard${open ? "" : " folded"}" data-mcard="leftover"><div class="lrow guest">
      <div class="lname">${foldBtn("leftover", open)}<strong>Left over</strong> ${infoTip("<p>Disks of no machine defined here: its definition was deleted or renamed by hand. Nothing builds or runs them. To keep one, add its definition back to <code>~/.config/wjtest/machines/</code> under the same name.</p>")}</div>
      <div class="lmeta"><span class="muted">${left.length} machine${left.length === 1 ? "" : "s"}' disks</span></div>
      <div class="lact">${free.length ? holdBtn("Remove all", { cleftvms: free.map((x) => x.name).join(" "),
        confirm: `Delete the left-over disks of ${free.map((x) => x.name).join(", ")}, with everything in them?` }) : ""}</div></div>
    <div class="mbody">${rows.join("")}</div></div>`;
}

// What runs once every module is loaded (ui/app.js calls it, in the modules' order).
export function start() {
  setInterval(() => {                      // the counters on Shutting down… buttons
    document.querySelectorAll("[data-stopping]").forEach((el) => {
      const x = stoppingOf(el.dataset.stopping);
      if (x) el.textContent = `Shutting down… ${Math.round((Date.now() - x.t0) / 1000)} s`;
    });
  }, 1000);
}
