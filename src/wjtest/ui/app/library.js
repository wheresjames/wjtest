// wjtest's web UI: the Library: Blueprints, Environments and Toolsets, one header tab with a
// row of its pages under the header. (ui/app.js loads the modules.)
import { navWhere, whereLink } from "./screentools.js";

const ICO = {
  blueprints: '<rect x="2" y="2" width="12" height="12" rx="1.8"/><path d="M2 6h12M6 6v8M8.3 8.6h3.7M8.3 11h2.4"/>',
  environments: '<rect x="1.5" y="5" width="13" height="8.5" rx="1.2"/><path d="M5.5 5V3.3c0-.5.4-.8.8-.8h3.4c.4 0 .8.3.8.8V5M1.5 8.8h13M6.5 8v1.6M9.5 8v1.6"/>',
  toolsets: '<path d="M10.2 2.3a3.3 3.3 0 0 0-3.9 4.3L2.4 10.5a1.5 1.5 0 0 0 2.1 2.1l3.9-3.9a3.3 3.3 0 0 0 4.3-3.9l-2 2-1.8-.4-.4-1.8z"/>',
};
// [page, label, what it is]
export const LIB_PAGES = [
  ["blueprints", "Blueprints", "What machines and container images are made from"],
  ["environments", "Environments", "Lists of tools, put on images, VMs and computers"],
  ["toolsets", "Toolsets", "The tools an environment is made of, and how devices run"],
];
// A route's Library page ("": not one of the Library's).
export function libPageOf(first) {
  if (["blueprints", "blueprint", "blueprint-import", "newblueprint"].includes(first)) return "blueprints";
  if (["environments", "newenv"].includes(first)) return "environments";
  if (["toolsets", "newtoolset"].includes(first)) return "toolsets";
  return "";
}
const libIco = (k, cls = "") => `<svg class="navico${cls}" viewBox="0 0 16 16" aria-hidden="true">${ICO[k]}</svg>`;
export function libLast() {
  try { return libPageOf(localStorage.getItem("wjtest.libPage") || "") || "blueprints"; } catch (_) { return "blueprints"; }
}
// The row of the Library's pages under the header, on its pages only; the header's Library tab
// opens the one last shown.
export function showLibNav(first) {
  const page = libPageOf(first);
  const bar = document.getElementById("libnav");
  document.body.classList.toggle("lib", !!page);
  if (page) { try { localStorage.setItem("wjtest.libPage", page); } catch (_) { /* private mode */ } }
  const tab = document.querySelector('.top a[data-lib]');
  if (tab) tab.dataset.p = page || libLast();
  if (!bar) return;
  bar.hidden = !page;
  if (!page) return;
  const about = LIB_PAGES.find(([k]) => k === page)[2];
  bar.innerHTML = `<div class="libtabs" role="tablist">${LIB_PAGES.map(([k, l, t]) => `<a role="tab" href="${k === "blueprints" ? whereLink(navWhere.blueprints || "", k) : `#/${k}`}"
      class="${k === page ? "on" : ""}" aria-selected="${k === page}" title="${t}">${libIco(k)}<span>${l}</span></a>`).join("")}</div>
    <span class="libabout">${about}</span>`;
}
