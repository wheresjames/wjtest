// wjtest's web UI: Settings: a sidebar of sections. (ui/app.js loads the modules.)
import { $main, link, state } from "./core.js";
import { api, esc } from "./helpers.js";
import { pageHead, whereLink } from "./screentools.js";
import { compIco, hubComputers, hubFolds, hubSide, sico } from "./machines.js";
import { viewDownloads, viewNode } from "./errors.js";
import { markTheme, themeButtons } from "./theme.js";
import { viewLicences } from "./licences.js";

// ---- Settings: a sidebar of sections (as the Machines page's) -------------------------------
// This browser's look and this computer's licences, once; then a group for each computer of the
// lab with what's set on it: System, Storage (its downloads). Errors at the end (the header's
// mark, a page of its own). The computers, who may use them and the paired browsers: the Lab (lab.js).
const SET_LOCAL = [["appearance", "Appearance"], ["licences", "Licences"]];
const SET_EACH = [["system", "System"], ["storage", "Storage"]];
function settingsSideHtml(section) {
  const comps = hubComputers();
  const folds = hubFolds();
  const one = (w, k, l, cur) => `<a class="hubitem${cur ? " on" : ""}" href="${whereLink(w, `settings/${k}`)}">${sico(k)}${esc(l)}</a>`;
  const group = (w) => {
    const cur = w === state.where && SET_EACH.some(([k]) => k === section);
    const folded = comps.length > 3 && !cur && (folds[`set:${w}`] ?? true);
    const name = w || state.info?.name || "this computer";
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
  // Remote computers, Access, the screen's settings and paired browsers: on the Lab.
  if (section === "remote") { location.replace(whereLink("", "lab")); return; }
  if (section === "devices") { location.replace(link("lab/browsers")); return; }
  if (section === "access") { location.replace(link("lab")); return; }
  if (section === "screen") { location.replace(link("lab/screen")); return; }
  const all = [...SET_LOCAL, ...SET_EACH].map(([k]) => k);
  if (!all.includes(section)) section = "system";
  // Appearance and Licences are this computer's and this browser's.
  if (SET_LOCAL.some(([k]) => k === section) && state.where) { location.replace(whereLink("", `settings/${section}`)); return; }
  const side = document.getElementById("hubside");
  side.innerHTML = settingsSideHtml(section);
  hubSide("settings");
  side.hidden = false;
  return ({ appearance: viewAppearance, licences: viewLicences, system: () => viewNode(sub), storage: viewDownloads })[section]();
}
// Settings › Appearance: this browser's theme (kept in it; its other tabs follow).
function viewAppearance() {
  $main.innerHTML = `${pageHead("Appearance", { info: "This browser's own choice, kept in it: other tabs of the browser follow it." })}
    <div class="panel"><div class="fld"><span>Theme</span>
      <span class="themeseg" role="group" aria-label="Theme">${themeButtons(true)}</span></div></div>`;
  markTheme();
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
