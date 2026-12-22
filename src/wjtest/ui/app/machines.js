// wjtest's web UI: Machines: where tests run (VMs, containers, real computers); its sidebar, engines and host actions. (ui/app.js loads the modules.)
import { $main, link, state } from "./core.js";
import { api, esc, ORIGIN, toast } from "./helpers.js";
import { btn, whereLink } from "./screentools.js";
import { viewHardware } from "./hardware.js";
import { viewDashboard, viewLabDashboard, viewMachines } from "./dashboard.js";
import { viewContainers } from "./docker.js";
import { nodeColor, nodeDot } from "./settings.js";
import { hostTermKey } from "./running.js";
import { labSeen } from "./labactivity.js";
import { route, routeLeft, routeNow } from "./routing.js";
import { waitJob } from "./disks.js";
import { hostScreenUseful } from "./hostscreen.js";
import { netsCountHtml, netsLoad, netsShown, viewNetworks } from "./networks.js";

// ---- Machines: where tests run (VMs, containers, real computers), one page with a sidebar ------
// The sidebar (#hubside, beside #main) lists the sections: the Dashboard (what's in use, the
// default), then each engine. An engine this computer can't use yet (engines.py: not installed,
// no access, turned off, or impossible here) is still listed, marked, and its section says why
// and what to do.
export const HUB = [["dashboard", "Dashboard"], ["applevirt", "Apple Virt"], ["qemu", "QEMU"], ["docker", "Docker"], ["physical", "Physical"]];
export const DOCKER_SUBS = [["", "Images"], ["others", "Other containers"], ["networks", "Networks"], ["registries", "Registries"], ["cleanup", "Clean up"]];
export const engineOf = (g) => (g.physical ? "physical" : g.os === "macos" ? "applevirt" : "qemu");
// The sidebars' icons (Machines, Settings, Start, Activity, Blueprints): one line drawing each,
// 16 px, in the text's color, so the rows don't run together. sico(k): the icon, "" if none.
const SIDE_ICO = {
  file: '<path d="M4 1.8h5l3.5 3.5v8.4c0 .3-.2.5-.5.5H4c-.3 0-.5-.2-.5-.5V2.3c0-.3.2-.5.5-.5z"/><path d="M9 1.8v3.5h3.5"/>',
  extlink: '<path d="M9.5 2.5h4v4M13.5 2.5L7.5 8.5M11.5 9.5v3.2c0 .5-.4.8-.8.8H3.3c-.5 0-.8-.4-.8-.8V5.3c0-.5.4-.8.8-.8h3.2"/>',
  dashboard: '<rect x="2" y="2" width="5" height="5" rx="1"/><rect x="9" y="2" width="5" height="5" rx="1"/><rect x="2" y="9" width="5" height="5" rx="1"/><rect x="9" y="9" width="5" height="5" rx="1"/>',
  lab: '<circle cx="8" cy="3.5" r="1.8"/><circle cx="3.5" cy="12" r="1.8"/><circle cx="12.5" cy="12" r="1.8"/><path d="M7 5l-2.6 5.3M9 5l2.6 5.3M5.3 12h5.4"/>',
  applevirt: '<rect x="3" y="3" width="10" height="7" rx="1"/><path d="M1.5 12.5h13"/>',
  qemu: '<rect x="1.5" y="2.5" width="13" height="9" rx="1.2"/><path d="M5.5 14h5M8 11.5V14"/>',
  docker: '<path d="M8 1.8l5.5 3.1v6.2L8 14.2l-5.5-3.1V4.9z"/><path d="M2.5 4.9L8 8l5.5-3.1M8 8v6.2"/>',
  physical: '<rect x="4" y="1.5" width="8" height="13" rx="1.2"/><path d="M6.5 4.5h3M6.5 7h3"/><circle cx="8" cy="11.5" r=".6"/>',
  network: '<rect x="6" y="1.5" width="4" height="4" rx=".8"/><rect x="1.5" y="10.5" width="4" height="4" rx=".8"/><rect x="10.5" y="10.5" width="4" height="4" rx=".8"/><path d="M8 5.5V8M3.5 10.5V8h9v2.5"/>',
  remote: '<circle cx="8" cy="8" r="6.2"/><path d="M1.8 8h12.4M8 1.8c-2.2 2.4-2.2 10 0 12.4M8 1.8c2.2 2.4 2.2 10 0 12.4"/>',
  appearance: '<circle cx="8" cy="8" r="6.2"/><path d="M8 1.8v12.4" /><path d="M8 3.5a4.5 4.5 0 0 1 0 9" />',
  licences: '<path d="M3.5 1.5h6l3 3v10h-9z"/><path d="M9.5 1.5v3h3M5.5 8h5M5.5 10.5h3"/>',
  system: '<rect x="4" y="4" width="8" height="8" rx="1"/><rect x="6.3" y="6.3" width="3.4" height="3.4"/><path d="M6 1.5V4M10 1.5V4M6 12v2.5M10 12v2.5M1.5 6H4M1.5 10H4M12 6h2.5M12 10h2.5"/>',
  storage: '<ellipse cx="8" cy="3.8" rx="5.5" ry="2"/><path d="M2.5 3.8v8.4c0 1.1 2.5 2 5.5 2s5.5-.9 5.5-2V3.8M2.5 8c0 1.1 2.5 2 5.5 2s5.5-.9 5.5-2"/>',
  access: '<circle cx="5.5" cy="8" r="3"/><path d="M8.5 8h6M12.5 8v2.5M14.5 8v2"/>',
  devices: '<rect x="4.5" y="1.5" width="7" height="13" rx="1.5"/><path d="M7 12h2"/>',
  errors: '<path d="M8 2L14.5 13.5h-13z"/><path d="M8 6.5v3.2M8 11.6v.2"/>',
  recipes: '<path d="M3 2.5h8.5a1.5 1.5 0 0 1 1.5 1.5v10H4.5A1.5 1.5 0 0 1 3 12.5z"/><path d="M3 12.5A1.5 1.5 0 0 1 4.5 11H13M6 5.5h4M6 8h4"/>',
  examples: '<path d="M6 1.5h4M6.6 1.5v4.4L2.6 12.9a1 1 0 0 0 .9 1.6h9a1 1 0 0 0 .9-1.6L9.4 5.9V1.5"/><path d="M4.4 10h7.2"/>',
  // What was started (Start's Recent): by what it did.
  build: '<path d="M10.2 2.2a3.3 3.3 0 0 0-3.9 4.3L2 10.8a1.6 1.6 0 0 0 2.2 2.2l4.3-4.3a3.3 3.3 0 0 0 4.3-3.9l-2 2-2-.6-.6-2z"/>',
  terminal: '<rect x="1.5" y="2.5" width="13" height="11" rx="1.2"/><path d="M4.5 6.5L6.8 8.5 4.5 10.5M8.5 10.5h3"/>',
  browser: '<rect x="1.5" y="2.5" width="13" height="11" rx="1.2"/><path d="M1.5 5.5h13M3.6 4h.1M5.4 4h.1"/>',
  install: '<path d="M8 1.8v8M4.8 6.8L8 10l3.2-3.2M2 10.5v2.3c0 .7.5 1.2 1.2 1.2h9.6c.7 0 1.2-.5 1.2-1.2v-2.3"/>',
  check: '<rect x="3" y="2.5" width="10" height="12" rx="1.2"/><path d="M6 1.5h4v2H6zM5.6 9l1.7 1.7 3.2-3.4"/>',
  copy: '<path d="M4 1.5h5.5l3 3v10H4z"/><path d="M9.5 1.5v3h3"/>',
  map: '<path d="M1.5 3.5h4.2l1.4 1.6h7.4v8.4H1.5z"/>',
  // Where a group of Activity came from.
  cli: '<path d="M2.5 4.5L6 8l-3.5 3.5M7.5 12h6"/>',
  ui: '<rect x="1.5" y="2.5" width="13" height="11" rx="1.2"/><path d="M1.5 5.5h13"/>',
  mobile: '<rect x="4.5" y="1.5" width="7" height="13" rx="1.5"/><path d="M7 3.5h2"/><circle cx="8" cy="12.2" r=".6"/>',
  tray: '<path d="M1.5 9.5l2-6.5h9l2 6.5v3.5h-13z"/><path d="M1.5 9.5h4l1 1.5h3l1-1.5h4"/>',
  daemon: '<circle cx="8" cy="8" r="2.2"/><path d="M8 1.5v2M8 12.5v2M1.5 8h2M12.5 8h2M3.4 3.4l1.4 1.4M11.2 11.2l1.4 1.4M3.4 12.6l1.4-1.4M11.2 4.8l1.4-1.4"/>',
  earlier: '<circle cx="8" cy="8" r="6.2"/><path d="M8 4.5V8l2.5 1.5"/>',
  custom: '<path d="M10.5 2.5l3 3-8 8H2.5v-3z"/><path d="M9 4l3 3"/>',
};
// A machine's system (its card on Machines, the dashboards): as its blueprint's (bpOsIco); a
// real computer's: the computer, its OS in the tooltip.
export const machIco = (g) => (g.physical || g.self ? sico("physical", g.os ? `A real computer · ${g.os}` : "A real computer")
  : bpOsIco({ system: { os: g.os, family: g.os && g.os !== "windows" && g.os !== "macos" ? g.os : "" }, name: g.catalog || g.guest, chain: [g.built_from?.name].filter(Boolean) }));
export const sico = (k, title = "", color = "") => (SIDE_ICO[k] ? `<svg class="sico${color ? " oscol" : ""}" viewBox="0 0 16 16" aria-hidden="true"${color ? ` style="color:${color}"` : ""}>${title ? `<title>${esc(title)}</title>` : ""}${SIDE_ICO[k]}</svg>` : "");
// Linux distros by the start of their names, with their colors.
const OS_COLOR = { debian: "#d0234e", ubuntu: "#e95420", fedora: "#3c79c8", alma: "#d9a31a", centos: "#9c4fbf", "rocky": "#10b981",
  opensuse: "#4ba84b", arch: "#1793d1", alpine: "#0d9488", kali: "#367bf0", raspbian: "#c51a4a", linuxmint: "#87b83e", pop: "#48b9c7",
  manjaro: "#35bf5c", rhel: "#ee0000", windows: "#2b88d8" };
const OS_NAME = { debian: "Debian", ubuntu: "Ubuntu", fedora: "Fedora", alma: "AlmaLinux", centos: "CentOS Stream", rocky: "Rocky Linux",
  opensuse: "openSUSE", arch: "Arch Linux", alpine: "Alpine", kali: "Kali Linux", raspbian: "Raspberry Pi OS", linuxmint: "Linux Mint",
  pop: "Pop!_OS", manjaro: "Manjaro", rhel: "Red Hat Enterprise Linux" };
// A computer's own system (its /info's system: {os, id, like, name}) as an icon: Windows,
// macOS, its distro's penguin (its ID, else the one it's like), else a grey penguin.
// color: in that color instead (a computer's own, as compIco draws it).
function sysIco(sy, color = "") {
  if (!sy?.os) return "";
  if (sy.os === "windows") return sico("windows", sy.name || "Windows", color || OS_COLOR.windows);
  if (sy.os === "macos") return sico("macos", sy.name || "macOS", color);
  const ids = [sy.id, ...String(sy.like || "").split(/\s+/)].filter(Boolean);
  const d = ids.map((i) => Object.keys(OS_NAME).find((k) => i === k || i.startsWith(k))).find(Boolean);
  return sico("linux", sy.name || (d ? OS_NAME[d] : "Linux"), color || (d ? OS_COLOR[d] : ""));
}
// Each computer's system, asked once (this one's: state.info); compIco(w) is its icon in place
// of its dot, in its color (nodeColor), filled in where it's drawn when the answer comes. One that doesn't say (older,
// away): its dot.
export const compSys = {};
export function compIco(w) {
  const sy = compSys[w];
  if (w && !(w in compSys)) {
    compSys[w] = null;
    api("/info", { where: w, quiet: true }).then((i) => {
      compSys[w] = i?.system || null;
      document.querySelectorAll(`[data-compico="${CSS.escape(w)}"]`).forEach((el) => { el.innerHTML = sysIco(compSys[w], nodeColor(w)) || nodeDot(w); });
    }, () => { /* away: no icon */ });
  }
  return `<span class="compico" data-compico="${esc(w)}">${sysIco(sy, nodeColor(w)) || nodeDot(w)}</span>`;
}
// A blueprint's system as an icon: Windows, macOS, a distro's penguin (its system's distro, else
// its own name's or the built-in one it's made from), else a machine or a container.
export function bpOsIco(b) {
  const os = b.system?.os;
  if (os === "windows") return sico("windows", "Windows", OS_COLOR.windows);
  if (os === "macos") return sico("macos", "macOS");
  const names = [b.system?.distro, b.name, ...(b.chain || [])].filter(Boolean).map(String);
  for (const n of names) {
    const d = Object.keys(OS_NAME).find((k) => n.startsWith(k));
    if (d) return sico("linux", OS_NAME[d], OS_COLOR[d]);
  }
  if (b.system?.family) return sico("linux", "Linux");
  return sico(b.kind === "container" ? "container" : "machine");
}
// What an environment is for, from its tools (an icon's name).
export function envKind(x) {
  const t = new Set([].concat(x.toolsets || []).map((id) => String(id).split("=")[0]));
  const any = (...l) => l.some((k) => t.has(k));
  if (any("nsis", "inno", "deb", "rpm")) return ["package", "Installers and packages"];
  if (any("qt6", "gtk")) return ["gui", "Desktop apps"];
  if (any("debug", "valgrind", "coverage")) return ["bug", "Debugging and checks"];
  if (any("c", "clang", "msvc2022", "msys2", "autotools", "poco")) return ["braces", "C and C++"];
  if (any("python", "node", "go", "rust", "java")) return ["code", "A language"];
  return ["toolbox", x.base ? `Built on ${x.base}` : "Tools"];
}
// The systems an environment goes on, as icons, when it isn't all of them.
export function envOsIcos(x) {
  const f = x.families || [];
  const has = { linux: f.some((k) => k !== "windows" && k !== "macos"), windows: f.includes("windows"), macos: f.includes("macos") };
  if (!f.length || (has.linux && has.windows && has.macos)) return "";
  return `<span class="envos">${has.linux ? sico("linux", "Linux") : ""}${has.windows ? sico("windows", "Windows", OS_COLOR.windows) : ""}${has.macos ? sico("macos", "macOS") : ""}</span>`;
}
// An Activity group's origin, as an icon's name.
export const originIco = (o) => (!o ? "earlier" : o === ORIGIN || o === "ui" || o.startsWith("ui:") ? "ui" : o === "cli" || o.startsWith("cli:") ? "cli"
  : o.startsWith("remote:") ? "remote" : o === "tray" ? "tray" : o === "daemon" ? "daemon" : "");
// A machine card's engine: QEMU (with its CPU, and "emulated" when this computer can't run it
// natively), Apple Virt, or a physical machine's OS.
export function engineTag(g) {
  const k = engineOf(g);
  if (k === "physical") return `<span class="etag" title="A real computer, tested as one of its accounts">Physical · ${esc(g.os)}</span>`;
  if (k === "applevirt") return '<span class="etag" title="Apple\'s Virtualization framework (a Mac with Apple Silicon)">Apple Virt</span>';
  return `<span class="etag${g.emulated ? " slow" : ""}" title="${g.emulated ? "QEMU emulates this CPU here: correct, but many times slower" : "QEMU, at native speed"}">QEMU · ${esc(g.arch)}${g.emulated ? " · emulated" : ""}</span>`;
}
// An engine this kind of computer never runs (Apple Virt off a Mac): not offered. One that can't
// run on this computer in particular (a Mac that is a VM, no KVM) has a checklist saying why: its
// section stays, to say so.
export const engineHidden = (e) => e?.state === "unsupported" && !e.steps?.length;
export const ENGINE_STATE = { missing: "not installed", "no-access": "no access", "not-running": "stopped", unsupported: "n/a" };
export function hubMark(e, w = state.where) {
  if (!e) return "";
  if (!e.enabled && e.state !== "unsupported") return '<span class="hubmark" title="Turned off on this computer">off</span>';
  if (w && e.mode === "local") return `<span class="hubmark" title="${esc(w)} keeps ${esc(e.label)} to its own user">private</span>`;
  return ENGINE_STATE[e.state] ? `<span class="hubmark" title="${esc(e.summary)}">${ENGINE_STATE[e.state]}</span>` : "";
}
// The sidebar: a group for each computer of the lab (this one, then its nodes), each with its
// sections (the engines they have) with what's on each (hubNHtml), and what runs on it
// altogether (labNote), or that it doesn't answer. With more than three computers, the others start folded (remembered per computer).
const HUB_FOLD = "wjtest.hubFold";
export const hubFolds = () => { try { return JSON.parse(localStorage.getItem(HUB_FOLD) || "{}"); } catch (_) { return {}; } };
export const hubComputers = () => ["", ...(state.nodes || []).map((x) => x.name)];
export const hubEngs = {};                       // computer -> its engines (/engines), as last seen
function hubSideHtml(section, sub, engs, n) {
  hubEngs[state.where] = engs;
  const comps = hubComputers();
  const lab = comps.length > 1;
  const folds = hubFolds();
  const group = (w) => {
    const cur = w === state.where;
    const es = hubEngs[w];
    const item = (k, label) => {
      const e = es?.[k];
      // An engine the computer never runs (engineHidden): not offered, in its group or another's
      // (only marked while its own page is open, reached by an old link).
      if (k !== "dashboard" && (cur ? engineHidden(e) && k !== section : !es || engineHidden(e))) return "";
      const mark = hubMark(e, w);
      const tag = mark && k !== "dashboard" ? "" : `<span class="hubn" data-hubn="${esc(w)}/${k}">${hubNHtml(w, k)}</span>`;
      return `<a class="hubitem${cur && k === section ? " on" : ""}${mark ? " dim" : ""}" href="${whereLink(w, k !== "dashboard" ? `machines/${k}` : w ? "" : "machines/dashboard")}">${sico(k)}${esc(label)}<span class="spacer"></span>${mark || tag}</a>`;
    };
    const folded = !cur && (folds[w] ?? comps.length > 3);
    const name = w || state.info?.name || "this computer";
    return `<div class="hubgrp${cur ? " cur" : ""}${folded ? " folded" : ""}" data-hubgrp="${esc(w)}">
      <div class="hubghead"><button type="button" class="hubfold" data-hubfold="${esc(w)}" aria-label="${folded ? "unfold" : "fold"}" aria-expanded="${!folded}"${cur ? " disabled" : ""}>▾</button>
        <a href="${whereLink(w, w ? "" : "machines/dashboard")}" title="${esc(w ? `${w}'s dashboard` : "This computer's dashboard")}">${compIco(w)}<span class="hubgname">${esc(name)}</span></a>
        <span class="spacer"></span><span class="hubgcount" data-hubcount="${esc(w)}">${hubCountHtml(w)}</span></div>
      <nav class="hubnav">${HUB.map(([k, l]) => item(k, l)).join("")}</nav></div>`;
  };
  return `<div class="hubhead">Machines</div>
    ${lab || netsShown() ? `<nav class="hubnav hublab">${lab ? `<a class="hubitem${section === "lab" ? " on" : ""}" href="#/" title="What's in use on every computer of the lab">${sico("lab")}Dashboard<span class="spacer"></span><span data-hubcount="*">${labSeen.total ? `<span class="badge navcount runcount">${labSeen.total}</span>` : ""}</span></a>` : ""}
      ${netsShown() ? `<a class="hubitem${section === "networks" ? " on" : ""}" href="#/machines/networks" title="The networks made on this computer">${sico("network")}Networks<span class="spacer"></span><span data-netcount>${netsCountHtml()}</span></a>` : ""}</nav><div class="hubsep"></div>` : ""}
    ${comps.map(group).join("")}`;
}
// What's on each section: how many machines or images it lists (grey), and how many run or are
// being built now (teal). The teal ones: /status's sections (labSeen), what every badge shows,
// the dashboard's the sum; a computer with an older wjtestd: hubItems' run and building, from its
// /targets and /counts. hubItems: each computer's, as last asked ({run, building, items}; items
// missing: not known).
const hubItems = {};
function hubActive(w) {
  const sec = labSeen.sections[w];
  if (!sec) return { run: hubItems[w]?.run || {}, building: hubItems[w]?.building || {} };
  const run = {}, building = {};
  for (const [k, v] of Object.entries(sec)) { run[k] = v.run || 0; building[k] = v.building || 0; }
  run.dashboard = Object.values(run).reduce((a, b) => a + b, 0);
  building.dashboard = Object.values(building).reduce((a, b) => a + b, 0);
  return { run, building };
}
function hubNHtml(w, k) {
  const x = hubActive(w);
  const run = x.run[k] || 0, built = x.building[k] || 0, all = hubItems[w]?.items?.[k];
  const what = k === "docker" ? "image" : "machine";
  const tip = [run ? `${run} running` : "", built ? `${built} building` : ""].filter(Boolean).join(", ");
  return `${run + built ? `<span class="badge navcount runcount" title="${tip}">${run + built}</span>` : ""}${all
    ? `<span class="hubcount" title="${all} ${what}${all === 1 ? "" : "s"}">${all}</span>` : ""}`;
}
function hubNDraw(w) {
  document.querySelectorAll("#hubside [data-hubn]").forEach((el) => {
    const [cw, k] = [el.dataset.hubn.slice(0, el.dataset.hubn.lastIndexOf("/")), el.dataset.hubn.split("/").pop()];
    if (cw !== w) return;
    el.innerHTML = hubNHtml(w, k);
    // Nothing there: the name steps back (not when it isn't known).
    el.closest(".hubitem").classList.toggle("none", hubItems[w]?.items?.[k] === 0 && !hubActive(w).run[k]);
  });
}
// The other computers' numbers, asked at most every 20 s each, after the page is drawn.
const hubAsked = {};
async function hubOthers() {
  await Promise.all(hubComputers().filter((w) => w !== state.where && labSeen.per[w] !== null && Date.now() - (hubAsked[w] || 0) > 20000).map(async (w) => {
    hubAsked[w] = Date.now();
    try {
      const [c, t] = await Promise.all([api("/counts", { where: w }), api("/targets", { where: w })]);
      hubItems[w] = hubNums(t, c);
    } catch (_) { return; }                 // it doesn't answer: as last seen
    hubNDraw(w);
  }));
}
// Machines from /targets; images from /counts (when it answers).
function hubItemsOf(t, counts) {
  const n = (k) => t.vms.filter((g) => engineOf(g) === k).length;
  return { applevirt: n("applevirt"), qemu: n("qemu"), physical: n("physical"), ...(counts?.items ? { docker: counts.items.docker } : {}) };
}
// A computer's count in the sidebar (what runs on it), or that it doesn't answer.
function hubCountHtml(w) {
  const x = labSeen.per[w];
  return x === null ? '<span class="hubmark" title="It doesn\'t answer">away</span>' : x ? `<span class="badge navcount runcount" title="${x} running or being built">${x}</span>` : "";
}
// Every badge again, from the status just seen: the lab's, each computer's and its sections'.
export function hubSideCounts() {
  document.querySelectorAll("#hubside [data-hubcount]").forEach((el) => {
    el.innerHTML = el.dataset.hubcount === "*" ? (labSeen.total ? `<span class="badge navcount runcount">${labSeen.total}</span>` : "") : hubCountHtml(el.dataset.hubcount);
  });
  hubComputers().forEach(hubNDraw);
}
// What runs in each section, for the sidebar's counts.
function hubCounts(t, counts) {
  const run = (k) => t.vms.filter((g) => engineOf(g) === k && k !== "physical").reduce((s, g) => s + g.instances.filter((i) => i.running).length, 0);
  const n = { applevirt: run("applevirt"), qemu: run("qemu"), docker: Number(counts?.containers) || 0, physical: Number(counts?.hardware) || 0 };
  n.dashboard = n.applevirt + n.qemu + n.docker + n.physical;
  return n;
}
// What's being built in each section: a machine's image (create, update, setup), its
// environments' layers (a job each) and project layers (held while built); Docker's images.
function hubBuilding(t, counts) {
  const built = (k) => t.vms.filter((g) => engineOf(g) === k).reduce((s, g) => s + new Set([...(g.building || []).map((b) => b.id),
    ...(g.env_rows || []).map((r) => r.building).filter(Boolean)]).size + (g.layer_builds || []).length, 0);
  const n = { applevirt: built("applevirt"), qemu: built("qemu"), docker: Number(counts?.containers_building) || 0 };
  n.dashboard = n.applevirt + n.qemu + n.docker;
  return n;
}
const hubNums = (t, counts) => ({ run: hubCounts(t, counts), building: hubBuilding(t, counts), items: hubItemsOf(t, counts) });
// The sidebar's counts of the computer shown and the others, again (at most every 5 s): the page
// itself may redraw only its own part (the lab's dashboard), and what's built changes without it.
let hubSideAt = 0;
export function hubNetsCount() {
  const el = document.querySelector("#hubside [data-netcount]");
  if (el) el.innerHTML = netsCountHtml();
}
export async function hubSideRefresh() {
  if (!document.body.classList.contains("hub") || hubSidePage !== "machines" || Date.now() - hubSideAt < 5000) return;
  hubSideAt = Date.now();
  const where = state.where;
  const [t, c] = await Promise.all([api("/targets", { quiet: true }).catch(() => null), api("/counts", { quiet: true }).catch(() => null), netsLoad()]);
  hubNetsCount();
  if (!t || state.where !== where || hubSidePage !== "machines") return;
  hubItems[where] = hubNums(t, c);
  hubNDraw(where);
  hubOthers();
}
export async function viewHub(section, sub) {
  // Machines' own page: the lab's dashboard (with nodes), else this computer's.
  if (!section) section = !state.where && (state.nodes || []).length ? "lab" : "dashboard";
  // The networks are this computer's alone.
  if (section === "networks" && state.where) { location.replace("#/machines/networks"); return; }
  if (section !== "lab" && section !== "networks" && !HUB.some(([k]) => k === section)) section = "dashboard";
  state.hubLast = location.hash;
  document.body.classList.add("hub");
  const me = routeNow();
  const others = hubComputers().filter((w) => w !== state.where && !hubEngs[w]);
  const [eng, t, counts, mine] = await Promise.all([api("/engines").catch(() => null), api("/targets"), api("/counts").catch(() => null),
    // This computer's environments on that one's machines: shown there with its own.
    state.where ? api(`/env-rows?node=${encodeURIComponent(state.where)}`, { local: true, quiet: true }).catch(() => ({})) : {},
    // The other computers' engines (which sections they have): once, then as last seen.
    ...others.map((w) => api("/engines", { where: w }).then((l) => { hubEngs[w] = Object.fromEntries(l.map((e) => [e.id, e])); }, () => {})), netsLoad()]);
  if (routeLeft(me)) return;            // another page was asked for meanwhile
  const engs = Object.fromEntries((eng || []).map((e) => [e.id, e]));
  const side = document.getElementById("hubside");
  const nums = hubCounts(t, counts);
  hubItems[state.where] = hubNums(t, counts);
  for (const v of t.vms || []) if (mine[v.guest]) v.env_rows = [...(v.env_rows || []), ...mine[v.guest].map((r) => ({ ...r, mine: true }))];
  hubSideAt = Date.now();
  side.innerHTML = hubSideHtml(section, sub, engs, nums);
  hubComputers().forEach(hubNDraw);
  hubOthers();
  hubSide("machines");
  side.hidden = false;
  if (section === "lab") return viewLabDashboard();
  if (section === "networks") return viewNetworks(t);
  if (section === "dashboard") return viewDashboard(t, engs);
  if (section === "physical") return viewHardware(t, engs.physical);
  if (section === "docker") return viewContainers(DOCKER_SUBS.some(([k]) => k === sub) ? sub : "", engs.docker);
  return viewMachines(section, t, engs[section]);
}
// The sidebar's width (#hubside, the Machines and Activity pages): dragged on #hubresize, kept for
// each page, within what leaves the page room; as the Blueprints page's (bpResizer).
const HUB_SIDE_W = { machines: 210, activity: 290, start: 290, settings: 230 };
let hubSidePage = "machines";
function hubSideWidth(w) {
  const max = Math.max(180, Math.min(560, window.innerWidth * 0.45));
  return Math.round(Math.max(160, Math.min(max, w)));
}
function hubSideSet(w, keep) {
  const v = hubSideWidth(w);
  document.documentElement.style.setProperty("--hubside", `${v}px`);
  document.getElementById("hubresize").setAttribute("aria-valuenow", String(v));
  if (keep) { try { localStorage.setItem(`wjtest.hubSideW.${hubSidePage}`, String(v)); } catch (_) { /* private mode */ } }
}
// The page showing the sidebar: its own width.
export function hubSide(page) {
  hubSidePage = page;
  let saved = HUB_SIDE_W[page];
  try { saved = Number(localStorage.getItem(`wjtest.hubSideW.${page}`)) || saved; } catch (_) { /* private mode */ }
  hubSideSet(saved, false);
}
function hubResizer() {
  const bar = document.getElementById("hubresize");
  bar.addEventListener("pointerdown", (ev) => {
    if (ev.button !== 0) return;
    ev.preventDefault();
    bar.setPointerCapture(ev.pointerId);
    document.body.classList.add("hubresizing");
    const move = (e) => hubSideSet(e.clientX, false);
    const up = (e) => {
      bar.removeEventListener("pointermove", move);
      bar.removeEventListener("pointerup", up);
      bar.removeEventListener("pointercancel", up);
      document.body.classList.remove("hubresizing");
      hubSideSet(e.clientX, true);
    };
    bar.addEventListener("pointermove", move);
    bar.addEventListener("pointerup", up);
    bar.addEventListener("pointercancel", up);
  });
  bar.addEventListener("dblclick", () => hubSideSet(HUB_SIDE_W[hubSidePage], true));
  bar.addEventListener("keydown", (ev) => {
    const d = { ArrowLeft: -16, ArrowRight: 16 }[ev.key];
    if (!d) return;
    ev.preventDefault();
    hubSideSet(document.getElementById("hubside").offsetWidth + d, true);
  });
  // A smaller window: the width kept within what leaves the page room.
  window.addEventListener("resize", () => hubSide(hubSidePage));
}
// The way back to the Machines page from one of its machines' pages: the section last shown.
export const hubBack = () => (state.hubLast && state.hubLast.startsWith(link("")) ? state.hubLast : link(""));

// An engine this computer can't use (yet): why, and what to do. Commands are to copy and run
// in a terminal (they need sudo; wjtestd never runs it); on a Mac, Homebrew installs without
// sudo, so a button does it as a job. Turned off ([host] features): a button turns it on.
export function hubUnavailable(e) {
  if (e && state.where && e.mode === "local") {
    return `<div class="panel eunavail"><div class="eblock"><h3>Not shared</h3>
      <p class="muted">${esc(state.where)} keeps ${esc(e.label)} to its own user: its machines aren't offered to other computers. Its Remote access switch, there, shares them.</p></div></div>`;
  }
  // Usable, or only turned off (its Enabled switch is marked): nothing to say (a warning step,
  // QEMU emulated on a Mac without the Hypervisor framework, shows on its machines as "emulated").
  if (!e || e.state === "ok") return "";
  const local = !state.where;
  const title = { missing: "Not installed", "no-access": "Not usable by this account", "not-running": "Not running",
    unsupported: "Can't run on this computer" }[e.state];
  const cmdsOf = (commands) => commands.length ? `<div class="ecmds">${commands.map((c) => `<div class="ecmd"><code>${esc(c)}</code>
      <button class="ecopy" data-copy="${esc(c.replace(/\s+#.*$/, ""))}" title="Copy">Copy</button></div>`).join("")}
      <div class="row ehostacts" data-ehostacts="${esc(commands.map((c) => c.replace(/\s+#.*$/, "")).join(" && "))}"></div>
      <p class="muted asmall">Run ${commands.length === 1 ? "it" : "them"} in a terminal on ${state.where ? esc(state.where) : "this computer"}, then <a href="#" data-erecheck="1">check again</a>.</p></div>` : "";
  const installOf = (i) => i && local ? btn(i.label, { einstall: i.what, title: "Runs as a job (the Activity page shows it); no password needed" }, "primary") : "";
  const linkOf = (u) => u ? `<a href="${esc(u)}" target="_blank" rel="noopener">${esc(new URL(u).host)} ↗</a>` : "";
  // A checklist (steps): what's done, then the first thing that isn't, with how; the rest after it.
  const steps = e.steps?.length ? (() => {
    const now = e.steps.findIndex((x) => !x.ok && !x.warn);
    return `<ol class="esteps">${e.steps.map((x, i) => {
      const cls = x.ok ? "done" : x.warn ? "warn" : i === now ? "now" : "later";
      const how = i === now ? `${cmdsOf(x.commands)}${x.install || x.link ? `<div class="row" style="gap:10px">${installOf(x.install)}${linkOf(x.link)}</div>` : ""}` : "";
      return `<li class="estep ${cls}"><span class="emark" aria-label="${x.ok ? "done" : "to do"}">${x.ok ? "✓" : x.warn ? "!" : i === now ? "✗" : ""}</span>
        <div class="ebody"><b>${esc(x.label)}</b>${x.detail ? `<div class="muted asmall">${esc(x.detail)}</div>` : ""}${how}</div></li>`;
    }).join("")}</ol>`;
  })() : "";
  const cmds = steps || cmdsOf(e.commands);
  const install = steps ? "" : installOf(e.install);
  const state_ = e.state !== "ok" ? `<div class="eblock"><h3>${title}</h3><p>${esc(e.summary)}</p>${cmds}
      ${steps ? "" : `<div class="row" style="gap:10px">${install}${linkOf(e.link)}</div>`}</div>` : "";
  const notes = e.notes?.length ? `<ul class="enotes muted">${e.notes.map((x) => `<li>${esc(x)}</li>`).join("")}</ul>` : "";
  return `<div class="panel eunavail">${state_}${notes}</div>`;
}
// Beside an engine page's title: Enabled (whether this computer uses the engine
// at all) and Remote access (whether the computers paired with it may). Only the computer itself
// changes them ([engines], a policy); another computer's are shown as they are.
export function engineSwitches(e) {
  if (!e?.mode || e.state === "unsupported") return "";
  const on = e.mode !== "off", shared = e.mode === "on";
  const where = state.where;
  const sw = (k, checked, label, tip, dis) => `<label class="eswitch${dis ? " dim" : ""}" title="${esc(where ? `${tip} Only ${where} itself changes this.` : tip)}">
      <input type="checkbox" role="switch" data-eswitch="${k}"${checked ? " checked" : ""}${dis || where ? " disabled" : ""}><span class="track"></span>${label}</label>`;
  const self = where ? esc(where) : "this computer";
  // Turned off: the switches outlined in warning yellow (the page below shows its machines as
  // they are; nothing starts on them).
  return `<div class="eswitches${on ? "" : " off"}" data-eid="${esc(e.id)}"${on ? "" : ` title="${esc(`${e.label} is turned off on ${self}: nothing starts on it, from ${where ? "it" : "this computer"} or from computers paired with it.`)}"`}>
    ${sw("on", on, "Enabled", on ? `On: ${e.label} runs ${e.what || "machines"} on ${self}. Off: nothing starts on it, from here or from other computers.`
      : `Off: nothing starts on ${e.label} on ${self}.`)}
    ${sw("remote", on && shared, "Remote access", on && shared ? `On: computers paired with ${self} may use its ${e.what || `${e.label} machines`}, as their access allows (Lab).`
      : `Off: ${e.label} on ${self} is for its own user only; paired computers don't see its ${e.what || "machines"}.`, !on)}</div>`;
}
async function engineSwitched(el) {
  const box = el.closest("[data-eid]");
  const eid = box.dataset.eid;
  const on = box.querySelector('[data-eswitch="on"]').checked;
  const remote = box.querySelector('[data-eswitch="remote"]').checked;
  // Turned on again: for this computer only, until Remote access shares it.
  const mode = !on ? "off" : el.dataset.eswitch === "on" ? "local" : remote ? "on" : "local";
  box.querySelectorAll("input").forEach((i) => { i.disabled = true; });
  try {
    await api("/settings", { method: "PATCH", body: { [`engines.${eid}`]: mode } });
    const label = { qemu: "QEMU", applevirt: "Apple Virt", docker: "Docker", physical: "Physical", devices: "Devices" }[eid] || eid;
    toast({ off: `${label} turned off`, local: `${label}: this computer only`, on: `${label}: shared with paired computers` }[mode]);
  } catch (e) { toast(e.message, true); }
  await api("/engines?fresh=1").catch(() => null);
  state.info = await api("/info").catch(() => state.info);
  route();
}
// An install panel's commands, where they can be run from here: in a terminal on that computer
// (Running's Terminal tab: when its daemon's user may use sudo, and this computer may open one there), or
// typed on its own screen (another computer's, when this one has control of it). Typed, not run.
const hostActsSeen = {};                  // base -> {at, info, screen}
export async function fillHostActions() {
  const els = [...document.querySelectorAll("[data-ehostacts]")];
  if (!els.length) return;
  const base = state.base;
  let seen = hostActsSeen[base];
  if (!seen || Date.now() - seen.at > 30000) {
    const [info, screen] = await Promise.all([api("/host/terminal/info", { quiet: true }).catch(() => null),
      state.where || hostScreenUseful() ? api("/host/screen", { quiet: true }).catch(() => null) : null]);
    seen = hostActsSeen[base] = { at: Date.now(), info, screen };
  }
  if (base !== state.base) return;
  const where = state.where || "this computer";
  for (const el of els) {
    const acts = [];
    if (seen.info?.allowed && seen.info.sudo) acts.push(btn("Run in a terminal", { ehostrun: "1", title: `Opens a terminal on ${where} (Running) with ${el.dataset.ehostacts.includes("&&") ? "these commands" : "this command"} typed in: check, then press Enter` }, "primary"));
    if (state.where && seen.screen?.access) acts.push(btn("Type on its screen", { ehostscreen: "1", title: `Opens ${where}'s screen (Running) and types it into what has the focus there (open a terminal on it first): check, then press Enter${seen.screen.access === "input" ? "" : `. Control of it is needed: ${seen.screen.holder ? `${seen.screen.holder} has it` : "take it there"}`}` }));
    if (seen.info?.allowed && !seen.info.sudo && !acts.length) acts.push(`<span class="muted asmall">wjtest there runs as ${esc(seen.info.user)}, who can't use sudo: run ${el.dataset.ehostacts.includes("&&") ? "these" : "it"} as an admin of ${esc(where)}</span>`);
    el.innerHTML = acts.join("");
  }
}

// What runs once every module is loaded (ui/app.js calls it, in the modules' order).
export function start() {
  SIDE_ICO.vms = SIDE_ICO.qemu;
  SIDE_ICO.machine = SIDE_ICO.qemu;
  SIDE_ICO.container = SIDE_ICO.docker;
  SIDE_ICO.openfile = SIDE_ICO.copy;
  // Systems (Blueprints, Environments): drawn plainly, not their makers' logos; Linux distros
  // are the penguin, each in its own color (OS_COLOR).
  Object.assign(SIDE_ICO, {
    windows: '<rect x="2" y="2.5" width="12" height="11" rx="1"/><path d="M8 2.5v11M2 8h12"/>',
    macos: '<path d="M6 6h4v4H6zM6 6V4.5A1.5 1.5 0 1 0 4.5 6H6M10 6V4.5A1.5 1.5 0 1 1 11.5 6H10M6 10v1.5A1.5 1.5 0 1 1 4.5 10H6M10 10v1.5a1.5 1.5 0 1 0 1.5-1.5H10"/>',
    linux: '<path d="M8 1.8c-1.9 0-2.8 1.5-2.8 3.4 0 1-.4 1.8-1.2 3-.8 1.2-1.3 2.4-1.1 3.6.2 1 1.1 1.7 2.2 1.7h5.8c1.1 0 2-.7 2.2-1.7.2-1.2-.3-2.4-1.1-3.6-.8-1.2-1.2-2-1.2-3 0-1.9-.9-3.4-2.8-3.4z"/><ellipse cx="8" cy="10.4" rx="2" ry="2.5"/><path d="M7.1 4.3h.1M8.9 4.3h.1M7.3 5.9h1.4L8 6.6z"/>',
    // What an environment is for (envKind).
    package: '<path d="M2.5 5l5.5-3 5.5 3v6l-5.5 3-5.5-3z"/><path d="M2.5 5L8 8l5.5-3M8 8v6M5.2 3.5l5.5 3"/>',
    gui: '<rect x="1.5" y="2.5" width="13" height="11" rx="1.2"/><path d="M1.5 5.5h13M4 8h3.5M4 10.5h2.5"/><rect x="9.5" y="8" width="3" height="3" rx=".5"/>',
    bug: '<rect x="5" y="5" width="6" height="8.5" rx="3"/><path d="M6 5.2a2 2 0 0 1 4 0M8 7.5v6M2.5 6.5L5 8M13.5 6.5L11 8M2 10h3M11 10h3M2.5 13.5L5.2 12M13.5 13.5L10.8 12"/>',
    braces: '<path d="M5.5 2.5c-1.5 0-2 .6-2 1.8v1.8c0 1-.5 1.6-1.5 1.9 1 .3 1.5.9 1.5 1.9v1.8c0 1.2.5 1.8 2 1.8M10.5 2.5c1.5 0 2 .6 2 1.8v1.8c0 1 .5 1.6 1.5 1.9-1 .3-1.5.9-1.5 1.9v1.8c0 1.2-.5 1.8-2 1.8"/>',
    code: '<path d="M5 4.5L1.8 8 5 11.5M11 4.5L14.2 8 11 11.5M9.2 3L6.8 13"/>',
    layers: '<path d="M8 2l6 3-6 3-6-3z"/><path d="M2 8l6 3 6-3M2 11l6 3 6-3"/>',
    // An environment: a toolbox (the header's Environments, the env and tools tags).
    toolbox: '<rect x="1.5" y="5" width="13" height="8.5" rx="1.2"/><path d="M5.5 5V3.3c0-.5.4-.8.8-.8h3.4c.4 0 .8.3.8.8V5M1.5 8.8h13M6.5 8v1.6M9.5 8v1.6"/>',
    disc: '<circle cx="8" cy="8" r="6.2"/><circle cx="8" cy="8" r="1.8"/><path d="M8 1.8a6.2 6.2 0 0 1 6.2 6.2"/>',
    bookmark: '<path d="M4 1.8h8v12.4l-4-3-4 3z"/>',
  });
  document.getElementById("hubside").addEventListener("click", (ev) => {
    const b = ev.target.closest("[data-hubfold]");
    if (!b || b.disabled) return;
    const w = b.dataset.hubfold;
    const g = b.closest(".hubgrp");
    const folded = !g.classList.contains("folded");
    g.classList.toggle("folded", folded);
    b.setAttribute("aria-expanded", String(!folded));
    const f = hubFolds();
    f[w] = folded;
    try { localStorage.setItem(HUB_FOLD, JSON.stringify(f)); } catch (_) { /* no storage */ }
  });
  hubResizer();
  document.addEventListener("change", (ev) => {
    const el = ev.target.closest("[data-eswitch]");
    if (el && $main.contains(el)) engineSwitched(el);
  });
  document.addEventListener("click", async (ev) => {
    const el = ev.target.closest("[data-copy],[data-einstall],[data-eenable],[data-erecheck],[data-ehostrun],[data-ehostscreen]");
    if (!el || !$main.contains(el)) return;
    ev.preventDefault();
    ev.stopPropagation();
    const cmds = el.closest("[data-ehostacts]")?.dataset.ehostacts || "";
    if (el.dataset.ehostrun) {
      try { sessionStorage.setItem(hostTermKey(), cmds); } catch (_) { /* no storage */ }
      location.hash = link("running/terminal");
      return;
    }
    if (el.dataset.ehostscreen) {
      try { sessionStorage.setItem(`wjtest.screentype:${state.base}`, cmds); } catch (_) { /* no storage */ }
      location.hash = link("running/screen");
      return;
    }
    if (el.dataset.copy !== undefined) {
      try { await navigator.clipboard.writeText(el.dataset.copy); toast("copied"); }
      catch (_) { toast("couldn't copy: select the command instead", true); }
    } else if (el.dataset.einstall) {
      try {
        const j = await api(`/engines/${el.dataset.einstall}/install`, { method: "POST" });
        toast(`${j.id} installing: the Activity page follows it`);
        waitJob(j.id).then(async () => { await api("/engines?fresh=1").catch(() => null); route(); });
      } catch (e) { toast(e.message, true); }
    } else if (el.dataset.eenable) {
      try {
        await api(`/engines/${el.dataset.eenable}/enable`, { method: "POST" });
        state.info = await api("/info");
        toast("turned on");
        route();
      } catch (e) { toast(e.message, true); }
    } else if (el.dataset.erecheck) {
      await api("/engines?fresh=1").catch(() => null);
      route();
    }
  }, true);
}
