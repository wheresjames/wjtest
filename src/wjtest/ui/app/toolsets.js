// wjtest's web UI: the Toolsets page: the tools an environment is made of, wjtest's and this
// computer's own, and the definitions of the devices some of them run. (ui/app.js loads the modules.)
import { $main, FAMILY_NAMES, state } from "./core.js";
import { api, esc, toast } from "./helpers.js";
import { badge, btn, help, holdBtn, infoTip, warnTip } from "./screentools.js";
import { menuSep } from "./views.js";
import { menu } from "./hardware.js";
import { sico } from "./machines.js";
import { route, routeLeft, routeNow } from "./routing.js";
import { dialog, field } from "./workbench.js";
import { bpNarrow, bpResizer } from "./blueprints.js";
import { copyText } from "./errors.js";
import { filesEditor, langOf, leaveOk, tomlOut, tomlUnder, tsFile, tsTable, tsText } from "./fileview.js";
import { HOST_SYSTEMS, VM_SYSTEMS } from "./toolpicker.js";

// Laid out as Blueprints and Environments are: the list in a sidebar (Built in, Custom), the one
// chosen on the right. Narrow: the list is the page, and the one chosen slides in over it.
// This computer's only: its own toolsets are made, changed and reviewed here, by its user.
const tsLink = (id = "", sub = "") => `#/toolsets${id ? `/${encodeURIComponent(id)}` : ""}${sub ? `/${sub}` : ""}`;
const tsPage = { leaving: false, side: "", find: "", list: [] };
const TS_SIDE = [["builtin", "Built in"], ["custom", "Custom"]];
const tsSideOf = (t) => (t.custom ? "custom" : "builtin");
const LINUX = Object.keys(FAMILY_NAMES);
const okOn = (t, f) => !!t.method?.[f] && !t.why_not?.[f];
// Where a toolset goes, short: "Linux · Windows · macOS · computers".
function tsSystems(t) {
  if (t.error) return [];
  const lin = LINUX.filter((f) => okOn(t, f));
  return [lin.length ? "Linux" : "", ...Object.keys(VM_SYSTEMS).filter((f) => okOn(t, f)).map((f) => VM_SYSTEMS[f]),
    Object.keys(HOST_SYSTEMS).some((f) => okOn(t, f)) ? "computers" : ""].filter(Boolean);
}
const reviewBadge = (t) => (t.error ? badge("problem", "bad") : t.review === "new" ? badge("not reviewed", "warn")
  : t.review === "changed" ? badge("changed", "warn") : "");
const TS_INFO = `<p>A toolset is a tool, or a few that go together: how it's installed on each system (packages, an installer script,
      conda-forge's packages on a computer itself) and how it's checked. An environment is a list of them.</p>
      <p>The built-in ones are wjtest's. A custom one is this computer's own, reviewed before it's built here and again after each change.</p>
      <p>Some run devices: their definition names the driver, the presets and the start command.</p>`;

function tsTabsHtml(list) {
  return TS_SIDE.map(([k, l]) => `<button role="tab" class="${k === tsPage.side ? "on" : ""}" data-tsside="${k}" aria-selected="${k === tsPage.side}">${sico(k === "builtin" ? "recipes" : "custom")}${l} <span class="bpn">${list.filter((t) => tsSideOf(t) === k).length}</span></button>`).join("");
}
function tsItemsHtml(list, id) {
  const q = tsPage.find.trim().toLowerCase();
  const items = list.filter((t) => tsSideOf(t) === tsPage.side
    && (!q || [t.id, t.label, t.group].some((s) => String(s || "").toLowerCase().includes(q))));
  if (!items.length) {
    if (q) return '<div class="muted bpnone">Nothing matches.</div>';
    return tsPage.side === "custom" ? `<div class="muted bpnone">None yet.
        <div class="row" style="margin-top:10px">${btn("New toolset…", { href: "#/newtoolset" })}</div></div>` : '<div class="muted bpnone">None.</div>';
  }
  // Under each group, in the catalog's order.
  const groups = [];
  for (const t of items) {
    const g = groups.find((x) => x[0] === (t.group || "Other")) || (groups.push([t.group || "Other", []]), groups[groups.length - 1]);
    g[1].push(t);
  }
  const item = (t) => `<a class="bpitem${t.id === id ? " on" : ""}" href="${tsLink(t.id)}">
      <div class="bpitemhead"><span class="tslabel">${esc(t.label || t.id)}</span><span class="spacer"></span><span class="tid" title="Its short name">${esc(t.id)}</span></div>
      <div class="bpitemmeta">${t.error ? `<span class="muted bpdesc" title="${esc(t.error)}">${esc(t.error.replace(`${t.id}: `, ""))}</span>` : `<span class="muted">${esc(tsSystems(t).join(" · "))}</span>`}<span class="spacer"></span>${t.devices ? '<span class="tsdev" title="Runs devices">devices</span>' : ""}${reviewBadge(t)}</div></a>`;
  return groups.map(([g, ts], k) => `<div class="bpmore tsgroup${k ? "" : " first"}">${esc(g)}</div>${ts.map(item).join("")}`).join("");
}
function tsLayout(list, id) {
  let shell = $main.querySelector(":scope > .bpshell.tsshell");
  const fresh = !shell;
  if (fresh) {
    $main.innerHTML = `<div class="bpshell tsshell">
      <aside class="bpside">
        <div class="bpbar"><h1>Toolsets${help(TS_INFO)}</h1>
          <span class="spacer"></span>${btn("New…", { href: "#/newtoolset", title: "A toolset of this computer's own" })}</div>
        <div class="bpsidetabs" role="tablist"></div>
        <div class="tsfind"><input type="search" placeholder="Find a toolset" aria-label="Find a toolset" autocomplete="off" spellcheck="false"></div>
        <div class="bpitems"></div>
      </aside>
      <div class="bpresize" role="separator" aria-orientation="vertical" aria-label="sidebar width" tabindex="0" title="Drag to resize (double-click: as it was)"></div>
      <section class="bpdetail"></section></div>`;
    shell = $main.querySelector(".bpshell");
    bpResizer(shell);
    const redraw = () => {
      shell.querySelector(".bpsidetabs").innerHTML = tsTabsHtml(tsPage.list);
      const items = shell.querySelector(".bpitems");
      items.innerHTML = tsItemsHtml(tsPage.list, shell.dataset.id || "");
      items.scrollTop = 0;
    };
    shell.addEventListener("click", (ev) => {
      const t = ev.target.closest("[data-tsside]");
      if (!t) return;
      tsPage.side = t.dataset.tsside;
      try { localStorage.setItem("wjtest.tsSide", tsPage.side); } catch (_) { /* private mode */ }
      redraw();
    });
    const find = shell.querySelector(".tsfind input");
    find.value = tsPage.find;
    find.addEventListener("input", () => { tsPage.find = find.value; redraw(); });
    find.addEventListener("keydown", (ev) => {
      if (ev.key === "Enter") shell.querySelector(".bpitems .bpitem")?.click();
      if (ev.key === "Escape" && find.value) { ev.stopPropagation(); find.value = ""; tsPage.find = ""; redraw(); }
    });
  }
  const chosen = id && list.find((t) => t.id === id);
  if (!tsPage.side) { try { tsPage.side = localStorage.getItem("wjtest.tsSide") || ""; } catch (_) { /* private mode */ } }
  if (chosen && (fresh || shell.dataset.id !== id)) tsPage.side = tsSideOf(chosen);
  if (!TS_SIDE.some(([k]) => k === tsPage.side)) tsPage.side = list.some((t) => t.custom) ? "custom" : "builtin";
  tsPage.list = list;
  shell.dataset.id = id || "";
  shell.querySelector(".bpsidetabs").innerHTML = tsTabsHtml(list);
  const items = shell.querySelector(".bpitems");
  items.innerHTML = tsItemsHtml(list, id || "");
  // Wide: the one open is in view in the list (narrow, the list is the page: it stays at its top).
  if (chosen && fresh && !bpNarrow()) items.querySelector(".bpitem.on")?.scrollIntoView({ block: "nearest" });
  const pane = shell.querySelector(".bpdetail");
  const was = shell.classList.contains("picked");
  if (id && !was) {
    if (fresh) shell.classList.add("instant");
    void pane.offsetWidth;
    shell.classList.add("picked");
    if (fresh) requestAnimationFrame(() => requestAnimationFrame(() => shell.classList.remove("instant")));
  } else if (!id) shell.classList.remove("picked");
  document.body.classList.add("bpwide");
  document.body.classList.toggle("bpopen", !!id);
  if (!tsPage.leaving) {
    tsPage.leaving = true;
    state.cleanup.push(() => {
      tsPage.leaving = false;
      if (!/^#\/(toolsets|newtoolset)(\/|\?|$)/.test(location.hash)) document.body.classList.remove("bpwide", "bpopen");
    });
  }
  return { pane, slidingOut: !id && was && bpNarrow() };
}
const tsHead = (title, small, acts = "", back = tsLink()) => `<div class="bpbar"><a class="bpback" href="${back}" title="All toolsets" aria-label="All toolsets">←</a><h1>${title}${small ? ` <small>${small}</small>` : ""}</h1>
  <span class="spacer"></span><div class="acts">${acts}</div></div>`;

// The catalog's rows with this computer's own toolsets' review state, and its own that are wrong.
async function tsList() {
  const [rows, own] = await Promise.all([api("/toolsets", { local: true }), api("/toolsets/own", { local: true }).catch(() => [])]);
  const mine = Object.fromEntries(own.map((o) => [o.id, o]));
  return [...rows.map((r) => (mine[r.id] ? { ...r, review: mine[r.id].review } : r)),
    ...own.filter((o) => o.error).map((o) => ({ ...o, custom: "this computer" }))];
}

export async function viewToolsets(id = "", sub = "") {
  if (state.where || sub === "edit") { location.replace(tsLink(id)); return; }
  const me = routeNow();
  const [list, envs] = await Promise.all([tsList(), api("/envs", { local: true }).catch(() => [])]);
  if (routeLeft(me)) return;
  if (sub === "copy") return tsEditor(list, id);
  const tab = sub === "overview" ? "overview" : "files";
  const { pane, slidingOut } = tsLayout(list, id);
  const row = id && list.find((t) => t.id === id);
  let d = null, live = null;
  if (row) {
    try { d = await api(`/toolsets/${encodeURIComponent(id)}`, { local: true }); } catch (e) { d = { id, error: e.message }; }
    // The android-emulator's presets as this computer has them: the lab's and its own beside the built-in ones.
    if (tab === "overview" && id === "android-emulator") live = await api("/android/devices", { local: true, quiet: true }).catch(() => null);
    if (routeLeft(me)) return;
  }
  // Redrawn when something changes elsewhere, but not the Files tab (its editor, its edits).
  state.refresh = () => { if (!(tab === "files" && row)) route(); };
  const fill = () => {
    if (!id && $main.querySelector(".bpshell.picked")) return;
    if (!id) {
      const n = list.filter((t) => t.custom).length;
      pane.innerHTML = `${tsHead('<span class="muted" style="font-weight:400">No toolset open</span>', "")}<div class="bpintro"><div class="bpintrobox">
        <h2>Pick a toolset</h2>
        <p class="muted">${list.length - n} built in${n ? `, ${n} of this computer's own` : ""}</p>
        <div class="row" style="justify-content:center">${btn("New toolset…", { href: "#/newtoolset" })}</div></div></div>`;
      return;
    }
    if (!row) { pane.innerHTML = `${tsHead(esc(id), "")}<div class="bpbody"><div class="empty">There's no toolset ${esc(id)} (any more).</div></div>`; return; }
    pane.innerHTML = tsDetailHtml(row, d || {}, envs, list, tab);
    const body = pane.querySelector("#tsbody");
    if (tab === "overview") { body.innerHTML = overviewHtml(row, d || {}, envs, list, live); return; }
    const own = !!row.custom;
    filesEditor(body, {
      groups: toolsetGroups(d || {}, { id, editable: own }),
      add: own ? addScript : null,
      save: async (files) => {
        await api(`/toolsets/${encodeURIComponent(id)}`, { method: "PUT", local: true, quiet: true, body: { ...tsSave(files, id), new: false } });
        toast(`${id} saved. Review it before it's built on this computer.`);
        route();
      },
    });
  };
  if (slidingOut) setTimeout(fill, 300); else fill();
  $main.onclick = async (ev) => {
    const pb = ev.target.closest("[data-tspreset]");
    if (pb && live) {
      try { if (await presetDialog(live, pb.dataset.tspreset)) route(); } catch (err) { toast(err.message, true); }
      return;
    }
    const c = ev.target.closest("[data-tscopy]");
    if (c) { await copyText(c.dataset.tscopy, `${c.dataset.tscopy} copied`); return; }
    const b = ev.target.closest("[data-tsreview]");
    if (!b) return;
    try { await tsReview(d); } catch (err) { toast(err.message, true); }
  };
  state.cleanup.push(() => { $main.onclick = null; });
}

// ---- a toolset ---------------------------------------------------------------------------------

const chips = (l, cls = "pkchip") => `<span class="chiplist">${l.map((t) => `<span class="${cls}">${esc(t)}</span>`).join("")}</span>`;
const tsRef = (list, id) => { const t = list.find((x) => x.id === id); return `<a href="${tsLink(id)}" title="${esc(t?.label || "")}">${esc(id)}</a>`; };
// How it goes on one family or system: its packages, its installer, or why not (its note there,
// when it isn't the toolset's own).
function howOn(t, d, f) {
  if (!t.method?.[f]) return '<span class="muted">not available</span>';
  const why = t.why_not?.[f];
  const pk = t.by_family?.[f];
  const table = d.entry?.[f] && typeof d.entry[f] === "object" ? d.entry[f] : null;
  const script = table?.script || (f.startsWith("conda-") ? "" : d.entry?.script);
  const how = pk && pk.length ? chips(pk) : script ? `<span class="muted">installer</span> <span class="mono">${esc(script)}</span>` : '<span class="muted">installer</span>';
  const ver = t.versions?.[f] || (!pk?.length && !f.startsWith("conda-") ? t.version : "");
  const note = t.notes?.[f] && t.notes[f] !== d.entry?.note ? t.notes[f] : "";
  return `${how}${ver ? ` <span class="muted">· ${esc(ver)}</span>` : ""}${why ? ` <span class="tswhy">${esc(why)}</span>` : ""}${note ? `<div class="muted tsnote">${esc(note)}</div>` : ""}`;
}
const SHORT = { apt: "Debian, Ubuntu", dnf: "Fedora, Alma", zypper: "openSUSE", pacman: "Arch", apk: "Alpine" };
// Its systems in three groups, those it goes on the same way in one row.
function whereHtml(t, d) {
  const groups = [
    ["Linux images and VMs", LINUX.map((f) => [FAMILY_NAMES[f], f]), "every Linux"],
    ["VMs", Object.entries(VM_SYSTEMS).map(([f, n]) => [n, f]), ""],
    ["On a computer itself (environment@host)", Object.entries(HOST_SYSTEMS).map(([f, n]) => [n, f]), ""],
  ];
  return `<table class="tswhere">${groups.map(([g, systems, all]) => {
    const rows = [];
    for (const [n, f] of systems) {
      const html = howOn(t, d, f), ok = okOn(t, f);
      const same = rows.find((r) => r.html === html);
      if (same) same.names.push([n, f]); else rows.push({ html, ok, names: [[n, f]] });
    }
    const name = (r) => (all && r.names.length === systems.length ? all : r.names.map(([n, f]) => (r.names.length > 1 ? SHORT[f] || n : n)).join(" · "));
    return `<tr class="tswhereg"><th colspan="2">${esc(g)}</th></tr>${rows.map((r) => `<tr class="${r.ok ? "" : "tsoff"}"><td class="tssys">${esc(name(r))}</td><td>${r.html}</td></tr>`).join("")}`;
  }).join("")}</table>`;
}
const PRESET_COLS = [["device", "Hardware"], ["memory", "Memory", (v) => `${v} MB`], ["cpus", "CPUs"], ["storage", "Storage", (v) => `${v} GB`]];
const LEVELS = { builtin: ["built in", ""], lab: ["the lab's", "ok"], computer: ["this computer's", "warn"] };
function deviceHtml(dev, err, live) {
  if (err) return `<div>${badge("problem", "bad")} <span class="muted">${esc(err)}</span></div>`;
  if (!dev) return "";
  const screen = (p) => (p.width && p.height ? `${p.width}×${p.height}${p.density ? ` · ${p.density} dpi` : ""}` : '<span class="muted">its own</span>');
  // Live: every preset at its nearest level (this computer's, the lab's, built in), with what it replaces.
  const presets = live ? live.profiles.map((p) => [p.id, p]) : Object.entries(dev.presets || {});
  const edit = live?.can_edit;
  const level = (p) => (live ? `<td>${badge(...LEVELS[p.level])}${(p.overrides || []).length ? `<div class="muted tsnote">in place of the ${esc(p.overrides.map((l) => (l === "builtin" ? "built-in" : LEVELS[l][0].replace("'s", ""))).join(" and "))} one</div>` : ""}${p.from ? `<div class="muted tsnote">from ${esc(p.from)}</div>` : ""}</td>` : "");
  const acts = (n, p) => (edit ? `<td class="tsacts">${n === dev.default ? "" : btn(p.level === "builtin" || p.from ? "Replace…" : "Change…", { tspreset: n, title: p.level === "builtin" || p.from ? `A preset of this name for this computer or the lab, in place of ${p.from ? `the one ${p.from} sent` : "the built-in one"}` : "" })}${p.level !== "builtin" && !p.from ? holdBtn("Remove", { act: `DELETE /android/profiles/${n}?level=${p.level}`, label: `remove preset ${n}`, reload: "1", confirm: `Remove ${LEVELS[p.level][0]} preset ${n}?${(p.overrides || []).length ? " The one it replaced is used again." : ""}` }) : ""}</td>` : (live ? "<td></td>" : ""));
  const limits = Object.entries(dev.limits || {}).map(([k, [lo, hi]]) => `${k} ${lo}–${hi}`).join(" · ");
  return `<div class="tsdevhead"><span class="tsdev big" title="The driver that runs its devices, and the version of the contract it's written for">${esc(dev.driver)}@${esc(dev.contract)}</span>
      <span class="muted">a device takes its preset's memory and ${esc(dev.overhead_mb)} MB more for the emulator</span></div>
    <table class="tspresets"><thead><tr><th>Preset</th>${live ? "<th>Level</th>" : ""}${PRESET_COLS.map(([, l]) => `<th>${l}</th>`).join("")}<th>Screen</th>${live ? "<th></th>" : ""}</tr></thead>
      <tbody>${presets.map(([n, p]) => `<tr><td><span class="mono">${esc(n)}</span>${n === dev.default ? ` ${badge("default", "ok")}` : ""}${p.label && p.label !== n ? `<div class="muted tsnote">${esc(p.label)}</div>` : ""}</td>${level(p)}
        ${PRESET_COLS.map(([k, , fmt]) => `<td>${p[k] === undefined || p[k] === "" ? '<span class="muted">–</span>' : esc(fmt ? fmt(p[k]) : String(p[k]))}</td>`).join("")}<td>${screen(p)}</td>${acts(n, p)}</tr>`).join("")}</tbody></table>
    ${edit ? `<div class="row" style="margin-top:8px">${btn("Add preset…", { tspreset: "" })}${infoTip("The nearest preset of a name is used: this computer's, then the lab's, then the built-in one. The lab's are sent with each request to another computer of the lab; this computer's stay here, for what its hardware runs.")}</div>` : ""}
    ${limits ? `<div class="muted tsnote">Limits: ${esc(limits)}</div>` : ""}
    <div class="tscmd"><span class="muted">Starts with</span> <code>${esc((dev.start || []).join(" "))}</code></div>`;
}
function reviewHtml(d) {
  if (d.error && !d.entry) return `<div class="tsbanner bad">${badge("problem", "bad")} <span>${esc(d.error)}</span><span class="spacer"></span></div>`;
  if (!d.review) return "";
  if (d.review === "accepted") return `<div class="tsbanner ok">${badge("reviewed", "ok")} <span class="muted">accepted as it is now</span></div>`;
  return `<div class="tsbanner warn">${badge(d.review === "new" ? "not reviewed" : "changed since reviewed", "warn")}
    <span>not built on this computer until it's reviewed</span>${warnTip(`Its scripts run on this computer as ${esc(state.info.user || "its user")} when an environment here has it.`)}
    <span class="spacer"></span>${btn("Review…", { tsreview: d.id }, "primary")}</div>`;
}
const tsIdBtn = (id) => `<button type="button" class="tid" data-tscopy="${esc(id)}" title="Its short name: copy">${esc(id)}</button>`;
function tsDetailHtml(t, d, envs, list, tab) {
  const own = !!t.custom;
  const acts = own ? menu([
    btn("Copy…", { href: tsLink(t.id, "copy"), title: "Another toolset of this computer's own, starting as this one" }), menuSep,
    holdBtn("Remove", { act: `DELETE /toolsets/${t.id}`, label: `remove toolset ${t.id}`, after: tsLink(),
      confirm: `Remove the toolset ${t.id}? Its scripts stay in the config folder's toolsets/; environments built with it stay until they're removed.` })])
    : btn("Copy…", { href: tsLink(t.id, "copy"), title: "A toolset of this computer's own, starting as this one, to change" });
  const tabs = t.error ? [["files", "Files"]] : [["files", "Files"], ["overview", "Overview"]];
  const tabsHtml = `<div class="bptabs">${tabs.map(([k, l]) => `<a href="${tsLink(t.id, k === "files" ? "" : k)}" class="${k === tab ? "on" : ""}">${l}</a>`).join("")}</div>`;
  if (t.error) {
    return `${tsHead(tsIdBtn(t.id), "this computer's · can't be used", acts)}<div class="bpinfo">${reviewHtml({ ...d, id: t.id, error: t.error, entry: null })}</div>
      ${tabsHtml}<div class="bpbody fill" id="tsbody"></div>`;
  }
  const usedBy = envs.filter((x) => [].concat(x.toolsets || []).some((s) => s.split("=")[0] === t.id));
  const sys = tsSystems(t);
  const facts = [sys.length ? `goes on ${sys.join(" · ")}` : "goes nowhere on this wjtest",
    t.default_version ? `version ${t.default_version}${t.offered?.length > 1 ? ` (of ${t.offered.length})` : ""}` : "",
    t.size || "", d.device ? `runs devices (${d.device.driver}@${d.device.contract})` : ""].filter(Boolean);
  const entry = d.entry || {};
  return `${tsHead(`<span class="tshlabel" title="${esc(t.label)}">${esc(t.label)}</span> ${tsIdBtn(t.id)}`, `${esc(t.group || "")} · ${own ? "this computer's" : "built in"}`, acts)}
    <div class="bpinfo">${entry.note ? `${esc(entry.note)} <span class="muted">· </span>` : ""}<span class="muted">${esc(facts.join(" · "))}
      · in ${usedBy.length ? usedBy.slice(0, 4).map((x) => `<a href="#/environments/${encodeURIComponent(x.name)}">${esc(x.name)}</a>`).join(", ")
        + (usedBy.length > 4 ? ` <span title="${esc(usedBy.slice(4).map((x) => x.name).join(", "))}">+${usedBy.length - 4}</span>` : "") : "no environment here"}</span>
      ${reviewHtml({ ...d, id: t.id })}</div>
    ${tabsHtml}<div class="bpbody${tab === "files" ? " fill" : ""}" id="tsbody"></div>`;
}
function overviewHtml(t, d, envs, list, live = null) {
  const lic = Object.values(t.licenses || {})[0];
  const offered = (t.offered || []).map((v) => `${v.version}${v.name && v.name !== v.version ? ` (${v.name})` : ""}${v.version === t.default_version ? " · default" : ""}`);
  const entry = d.entry || {};
  return `<h3 class="bpsub">Where it goes</h3>${whereHtml(t, d)}
      ${offered.length ? `<h3 class="bpsub">Versions</h3>${chips(offered)}` : ""}
      ${t.requires?.length || t.conflicts?.length ? `<h3 class="bpsub">With other toolsets</h3>
        ${t.requires?.length ? `<div>Brings ${t.requires.map((r) => tsRef(list, r)).join(", ")} with it</div>` : ""}
        ${t.conflicts?.length ? `<div>Can't be in one environment with ${t.conflicts.map((r) => tsRef(list, r)).join(", ")}</div>` : ""}` : ""}
      ${lic ? `<h3 class="bpsub">Licence</h3><div><a href="${esc(lic.url)}" target="_blank" rel="noopener">${esc(lic.url)}</a>${lic.note ? `<div class="muted tsnote">${esc(lic.note)}</div>` : ""}</div>` : ""}
      ${entry.check || entry.path ? `<h3 class="bpsub">Checked with</h3>${entry.check ? `<code>${esc(entry.check)}</code>` : ""}${entry.path ? `<div class="muted tsnote">On PATH: ${esc([].concat(entry.path).join(", "))}</div>` : ""}` : ""}
      ${d.device || d.device_error ? `<h3 class="bpsub">Devices</h3>${deviceHtml(d.device, d.device_error, live)}` : ""}`;
}

// ---- a device preset: this computer's or the lab's ---------------------------------------------

// Saved with PUT /android/profiles/<name>; true when it was.
async function presetDialog(live, name) {
  const p = live.profiles.find((x) => x.id === name) || { level: "computer", device: "pixel_6", memory: 4096, cpus: 4, storage: 8, width: 0, height: 0, density: 0, label: "" };
  const replacing = p.level === "builtin" || !!p.from;           // a built-in one, or one another computer sent
  const level = replacing ? "lab" : p.level;
  const num = (n, v, min, attrs = "") => `<input name="${n}" type="number" min="${min}" value="${esc(v ?? "")}" ${attrs}>`;
  const lvl = (v, l, hint) => `<label class="radio"><input type="radio" name="level" value="${v}"${level === v ? " checked" : ""}${!replacing && name ? " disabled" : ""}> ${l} <span class="muted">${hint}</span></label>`;
  const got = await dialog(name ? (replacing ? `Replace preset ${name}` : `Preset ${name}`) : "New device preset", `
    ${name ? `<input type="hidden" name="id" value="${esc(name)}">` : field("Name", '<input name="id" required pattern="[a-z0-9][a-z0-9-]{0,31}" placeholder="big-tablet" autocomplete="off">', "lower-case letters, digits and -")}
    <div class="fld"><span>For</span>${lvl("lab", "The lab", "sent with each request to another computer")}${lvl("computer", "This computer", "its hardware's; stays here")}</div>
    ${field("Label", `<input name="label" value="${esc(p.label && p.label !== name ? p.label : "")}" placeholder="Big tablet" maxlength="80">`)}
    ${field("Hardware", `<input name="device" required value="${esc(p.device)}" pattern="[A-Za-z0-9_.\-]{1,64}">`, "the emulator's device definition: pixel_9, pixel_tablet, small_phone, …")}
    <div class="row">${field("Memory (MB)", num("memory", p.memory, 0))}${field("CPUs", num("cpus", p.cpus, 1))}${field("Storage (GB)", num("storage", p.storage, 1))}</div>
    <div class="row">${field("Screen width", num("width", p.width || "", 0, 'placeholder="its own"'))}${field("Height", num("height", p.height || "", 0, 'placeholder="its own"'))}${field("Density (dpi)", num("density", p.density || "", 0, 'placeholder="its own"'))}</div>`,
  { submit: "Save", cls: "tspresetdlg" });
  if (!got) return false;
  const id = got.id || name;
  const lv = !replacing && name ? p.level : got.level || level;
  const r = await api(`/android/profiles/${encodeURIComponent(id)}`, { method: "PUT", local: true, quiet: true,
    body: { level: lv, device: got.device, memory: got.memory, cpus: got.cpus, storage: got.storage, width: got.width, height: got.height, density: got.density, label: got.label } });
  toast(`${r.id}: ${lv === "lab" ? "the lab's" : "this computer's"} preset saved`);
  return true;
}

// ---- review: shown in full, accepted as it was shown ----------------------------------------

async function tsReview(d) {
  if (!d?.digest) return;
  const f = await dialog(`Review ${d.id}`, `<p class="tsrisk">${badge("runs here", "warn")} Its scripts run on this computer as <b>${esc(state.info.user || "its user")}</b>,
      with that user's files and access, whenever an environment here has this toolset. Accept it only when everything below is as it should be.</p>
    <h4 class="tsrevh">Definition</h4><pre class="tscode" data-lang="toml">${esc(tsText(d, d.id, true))}</pre>
    ${(d.scripts || []).map((s) => `<h4 class="tsrevh mono">${esc(s.name)}</h4><pre class="tscode" data-lang="${langOf(s.name)}">${esc(s.text)}</pre>`).join("")
      || '<p class="muted">No scripts: its tools come from packages.</p>'}`,
  { submit: "Accept", wide: true, cls: "tsreviewdlg" });
  if (!f) return;
  await api(`/toolsets/${encodeURIComponent(d.id)}/review`, { method: "POST", body: { digest: d.digest }, local: true });
  toast(`${d.id} accepted: built here when an environment has it`);
  route();
}

// ---- its files ----------------------------------------------------------------------------------

const addScript = {
  label: "Add a script…", title: "A script the definition names (script = \"x.sh\"): .sh, or .ps1 for Windows", group: 1,
  make: async () => {
    const f = await dialog("Add a script", field("File name", `<input name="n" class="text mono" required pattern="[a-z0-9][a-z0-9._\\-]{0,63}\\.(sh|ps1)" autocomplete="off" spellcheck="false" placeholder="host-mytool.sh">`,
      "as the definition names it: .sh for Linux, macOS and computers, .ps1 for Windows"), { submit: "Add" });
    if (!f) return null;
    const name = f.n.trim();
    return { name, text: name.endsWith(".ps1") ? "# Installs it into C:\\tools\\<id>, as the administrator.\n" : "#!/bin/sh\nset -eu\n" };
  },
};
// A toolset as two groups: its definition, its scripts. The definition is a table of a bigger file,
// shown with its headings as they are there; edited, its own heading (its short name) stays as it is.
function toolsetGroups(d, { id, editable, added = false }) {
  const ro = editable ? "" : "built in: read-only (Copy… to change it)";
  return [
    { label: "Definition", files: [{ name: tsFile(editable), text: editable ? tomlUnder(d.toml || "", tsTable(id, true)) : tsText(d, id, false),
      head: editable ? `[${tsTable(id, true)}]` : "", editable, added, info: ["this toolset's part", ro].filter(Boolean).join(" · ") }] },
    { label: "Scripts", empty: "None: packages only.", files: (d.scripts || []).map((x) => ({ name: x.name, text: x.text, editable, added, removable: added, info: ro })) },
  ];
}
const tsSave = (files, id) => ({ toml: tomlOut(files[0].text, tsTable(id, true)), scripts: Object.fromEntries(files.slice(1).filter((f) => f.changed).map((f) => [f.name, f.text])) });

// ---- a new one, or a copy -----------------------------------------------------------------------

const NEW_TOML = `label = "My tool"
note = "what it is, shown where it's picked"

# The same package names on every Linux family; apt = [...], dnf = [...] for a family's own.
packages = ["mytool"]
# On a computer itself (an environment@host): conda-forge's names.
conda = ["mytool"]
check = "mytool --version"

# An installer instead, where there are no packages: script = "x.sh" (added beside),
# with version, url and sha256. A Windows VM's: [toolsets.mytool.windows] with script = "x.ps1".
`;
const ID_PATTERN = "[a-z0-9][a-z0-9\\-]{0,31}";
async function tsEditor(list, id) {
  const { pane } = tsLayout(list, "");
  $main.querySelector(".bpshell").classList.add("picked");
  document.body.classList.add("bpopen");
  state.refresh = () => {};
  let d = null;
  if (id) {
    try { d = await api(`/toolsets/${encodeURIComponent(id)}`, { local: true }); } catch (e) { toast(e.message, true); location.replace(tsLink()); return; }
  }
  // A copy: wjtest's scripts under their own names (android/make-device.sh: make-device.sh).
  let toml = d ? d.toml : NEW_TOML;
  const scripts = (d ? d.scripts : []).map((x) => {
    const name = x.name.split("/").pop();
    if (name !== x.name) toml = toml.split(JSON.stringify(x.name)).join(JSON.stringify(name));
    return { name, text: x.text };
  });
  if (d) toml = toml.replace(/^label = "(.*)"$/m, (m, l) => `label = ${JSON.stringify(`${JSON.parse(`"${l}"`)} (custom)`)}`);
  const taken = new Set(list.map((t) => t.id));
  let newId = "";
  if (id) { newId = `${id}-custom`.slice(0, 32); for (let n = 2; taken.has(newId); n++) newId = `${id}-custom${n}`.slice(0, 32); }
  const back = id ? tsLink(id) : tsLink();
  pane.innerHTML = `${tsHead(id ? `Copy ${esc(d.label)}` : "New toolset", "a toolset of this computer's own",
    `${infoTip("The keys are recipes/toolsets.toml's (its header lists them). Saved, it's checked, then reviewed before it's built on this computer: its scripts run here as this computer's user.")}${btn("Cancel", { href: back })}`, back)}
    <div class="bpinfo"><label class="tsidrow"><span>Short name</span><input class="text mono" name="tsid" value="${esc(newId)}" pattern="${ID_PATTERN}" required autocomplete="off" spellcheck="false" placeholder="mytool">
      <small class="muted">lower-case letters, digits and -</small></label></div>
    <div class="bpbody fill" id="tsbody"></div>`;
  const idIn = pane.querySelector("[name=tsid]");
  const def = { toml, scripts };
  let named = newId || "mytool";             // the name its headings have
  const fv = await filesEditor(pane.querySelector("#tsbody"), {
    groups: toolsetGroups(def, { id: named, editable: true, added: true }), add: addScript, creating: true,
    save: async (files) => {
      const tid = idIn.value.trim();
      if (!new RegExp(`^${ID_PATTERN}$`).test(tid)) { idIn.focus(); throw new Error("Its short name: lower-case letters, digits and -."); }
      if (taken.has(tid)) { idIn.focus(); throw new Error(`There's already a toolset ${tid}: give this one another short name.`); }
      await api(`/toolsets/${encodeURIComponent(tid)}`, { method: "PUT", local: true, quiet: true, body: { ...tsSave(files, named), new: true } });
      leaveOk();
      toast(`${tid} saved. Review it before it's built on this computer.`);
      location.hash = tsLink(tid);
    },
  });
  const rename = () => {
    const to = idIn.value.trim(), f = fv.files[0];
    if (to === named || !new RegExp(`^${ID_PATTERN}$`).test(to)) return;
    fv.setText(f.name, fv.textOf(f).split(`[${tsTable(named, true)}.`).join(`[${tsTable(to, true)}.`));
    named = to;
    fv.setHead(f, `[${tsTable(to, true)}]`);
  };
  idIn.addEventListener("input", rename);
  rename();                                  // typed while the editor loaded
}
export async function viewNewToolset() {
  if (state.where) { location.replace("#/newtoolset"); return; }
  const me = routeNow();
  const list = await tsList();
  if (routeLeft(me)) return;
  return tsEditor(list, "");
}
