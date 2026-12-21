// wjtest's web UI: The tool picker. (ui/app.js loads the modules.)
import { FAMILY_NAMES } from "./core.js";
import { esc, toast } from "./helpers.js";
import { badge, warnTip } from "./screentools.js";
import { afld } from "./addmachine.js";
import { envWhyNot } from "./environments.js";

// ---- the tool picker: Add image's Tools step, the Blueprints page's Tools tab, Environments'
// New environment, and Add an environment on a computer (ps.host: an environment on the
// computer itself, ps.family its conda family; no Other packages there). Its state (newToolPicker) is the page's: what's chosen (Set of ids), what's
// locked (inherited: id -> the blueprint it's from), Other packages as typed, and its own
// filter, tab, Show and scroll. ps.catalog is GET /toolsets'; ps.family and ps.distro the
// image's; ps.have ({id: where}) what the layers below have already. ps.onChange(): a tick, a chip's ×, Other packages left; the page redraws from it.
// Other packages: a name as toolsets.PACKAGE_RE has it.
export const PACKAGE_RE = /^[A-Za-z0-9][A-Za-z0-9.+_:@=<>~-]{0,127}$/;
export function newToolPicker(onChange) {
  return { catalog: [], family: "", distro: "", chosen: new Set(), extra: "", extraFam: "",
    filter: "", group: "", away: false, scroll: 0, onChange, any: false, sys: "" };
}
// An environment's tools, versions and other packages ({toolsets, packages}) into the picker. Its
// other packages are a list per package family ("": every one without its own); listFor: the one shown.
export function tpLoad(ps, { toolsets, packages = [] }, listFor = "") {
  const ts = [].concat(toolsets || []);
  ps.chosen = new Set(ts.map((t) => t.split("=")[0]));
  ps.pins = Object.fromEntries(ts.filter((t) => t.includes("=")).map((t) => [t.split("=")[0], t.slice(t.indexOf("=") + 1)]));
  const all = (f) => (f === "all" || f === "*" ? "" : f), own = !Array.isArray(packages);
  ps.lists = own ? Object.fromEntries(Object.entries(packages).map(([f, l]) => [all(f), [].concat(l).join(" ")])) : { "": packages.join(" ") };
  ps.noneFor = own ? Object.keys(packages).filter((f) => !packages[f].length) : [];      // an empty list: none there
  ps.listFor = listFor;
  ps.extra = ps.lists[listFor] || "";
}
// Other packages as an environment keeps them: one list, or {family: list} ("all": the rest).
export function tpPackages(ps) {
  const split = (t) => [...new Set(String(t || "").split(/[\s,]+/).filter(Boolean))];
  const lists = { ...ps.lists, [ps.listFor]: ps.extra };
  const out = {};
  for (const [f, t] of Object.entries(lists)) if (split(t).length || ps.noneFor.includes(f)) out[f || "all"] = split(t);
  return Object.keys(out).some((f) => f !== "all") ? out : out.all || [];
}
// Each VM system's own list of other packages, and the tool that installs them.
export const PK_LIST = { windows: "msys2", macos: "macos" };
export const tpMsys2Why = (toolsets, packages) => (packages.msys2?.length && !toolsets.includes("msys2")
  ? "Other packages on Windows need the MSYS2 tool: choose it too, or take the packages out."
  : packages.macos?.length && !toolsets.includes("homebrew") ? "Other packages on macOS need the Homebrew tool: choose it too, or take the packages out." : "");
export function tpNeedsMsys2(toolsets, packages) {
  const no = tpMsys2Why(toolsets, packages);
  if (no) throw new Error(no);
}
// For any system (ps.any): the families a tool is on, and what they're called.
export const VM_SYSTEMS = { windows: "Windows", macos: "macOS" };       // not Linux: no package families
export const TP_FAMILIES = [...Object.keys(FAMILY_NAMES), ...Object.keys(VM_SYSTEMS)];
const tpFamilies = (t) => TP_FAMILIES.filter((f) => t.method?.[f] && !t.why_not?.[f]);
// A computer's own environments (on the computer itself): the conda families.
export const HOST_SYSTEMS = { "conda-linux": "Linux", "conda-macos": "macOS", "conda-windows": "Windows" };
const tpOn = (t) => {
  const fs = tpFamilies(t), lin = fs.filter((f) => !VM_SYSTEMS[f]);
  const hosts = Object.keys(HOST_SYSTEMS).filter((f) => t.method?.[f] && !t.why_not?.[f]).map((f) => HOST_SYSTEMS[f]);
  return [lin.length === Object.keys(FAMILY_NAMES).length ? "Linux" : lin.length ? `Linux (${lin.join(", ")})` : "", ...fs.map((f) => VM_SYSTEMS[f]),
    hosts.length ? `a computer (${hosts.join(", ")})` : ""].filter(Boolean);
};
// Where what's chosen can go, as families; and why nowhere ("": somewhere).
function tpFits(ps) {
  const req = { toolsets: [...ps.chosen], packages: tpPackages(ps) };
  return TP_FAMILIES.filter((f) => !envWhyNot(req, ps.catalog, { family: f, distro: "" }));
}
export function tpTogether(ps) {
  if (!ps.any || !ps.chosen.size || tpFits(ps).length) return "";
  const ts = tpChosen(ps).map((id) => tpTool(ps, id)), fits = (l) => TP_FAMILIES.some((f) => l.every((t) => tpFamilies(t).includes(f)));
  // Those picked, before those they brought.
  const brought = (t) => ts.some((o) => (o.requires || []).includes(t.id));
  ts.sort((a, b) => brought(a) - brought(b));
  for (const a of ts) for (const b of ts) if (a !== b && !fits([a, b])) return `${a.label} (${tpOn(a).join(", ")}) and ${b.label} (${tpOn(b).join(", ")}) can't be in one environment: no system has both.`;
  return fits(ts) ? "These packages and tools can't be in one environment: no system has both." : "These tools can't be in one environment: no system has them all.";
}
export const tpExtra = (ps) => [...new Set(ps.extra.split(/[\s,]+/).filter(Boolean))];
// What's chosen, in the catalog's order.
export const tpChosen = (ps) => ps.catalog.filter((t) => ps.chosen.has(t.id)).map((t) => t.id);
// ... as an environment keeps them: each with the version asked for, if one is (qt6=6.12.*).
export const tpAsked = (ps) => tpChosen(ps).map((id) => (ps.pins?.[id] ? `${id}=${ps.pins[id]}` : id));
export const TP_VERSION = /^[A-Za-z0-9][A-Za-z0-9.+~:_#-]{0,79}\*?$/;
const tpTool = (ps, id) => ps.catalog.find((t) => t.id === id);
// Why a tool can't be had on this image ("": it can): the daemon's why for the family (its
// family, C library, this computer's architecture), else its distributions.
export function tpWhy(ps, t) {
  if (!ps.family) return "";
  return t.why_not?.[ps.family] || (t.distros?.length && ps.distro && !t.distros.includes(ps.distro) ? `${t.distros.join(", ")} only` : "");
}
// A tool and what it requires, each once (toolsets.with_required's order).
function tpWithRequired(ps, id, out = []) {
  for (const r of tpTool(ps, id)?.requires || []) if (!out.includes(r)) tpWithRequired(ps, r, out);
  if (!out.includes(id)) out.push(id);
  return out;
}
function tpTick(ps, id, on) {
  const label = (x) => tpTool(ps, x)?.label || x;
  if (on) {
    const add = tpWithRequired(ps, id).filter((x) => !ps.chosen.has(x) && !ps.have?.[x]);
    // Two that can't be together (two versions of one compiler): the one just picked stays.
    const out = [...ps.chosen].filter((x) => add.some((a) => (tpTool(ps, a)?.conflicts || []).includes(x)));
    out.forEach((x) => ps.chosen.delete(x));
    if (out.length) toast(`${out.map(label).join(", ")} left out: an environment can have only one of them.`);
    add.forEach((x) => ps.chosen.add(x));
    const extra = add.filter((x) => x !== id);
    if (extra.length) toast(`${label(id)} brings ${extra.map(label).join(", ")}`);
  } else {
    // What needs it goes too (it couldn't be built without it).
    const gone = [id];
    for (let more = true; more;) {
      more = false;
      for (const x of ps.chosen) if (!gone.includes(x) && (tpTool(ps, x)?.requires || []).some((r) => gone.includes(r))) { gone.push(x); more = true; }
    }
    gone.forEach((x) => ps.chosen.delete(x));
    if (gone.length > 1) toast(`Also left out, as they need ${label(id)}: ${gone.slice(1).map(label).join(", ")}`);
  }
}
// A chosen tool's license warning, in its chip: the family's, or every system's while there's none.
function tpLicenseTip(ps, t) {
  const all = t.licenses || {};
  const urls = new Map((ps.family ? [all[ps.family]] : Object.values(all)).filter(Boolean).map((x) => [x.url, x]));
  return urls.size ? warnTip([...urls.values()].map((x) => `<p>Check that its license permits this use. ${esc(x.note)} <a href="${esc(x.url)}" target="_blank" rel="noopener">Read the license ↗</a></p>`).join(""), "license warning") : "";
}
export function toolPickerHtml(ps) {
  const fam = ps.family;
  const extra = tpExtra(ps);
  const chosen = tpChosen(ps).map((id) => tpTool(ps, id));
  const groups = [...new Set(ps.catalog.map((t) => t.group))];
  const pkgs = chosen.reduce((n, t) => n + (t.method?.[fam] === "packages" ? (t.by_family[fam] || []).length : 0), 0);
  const inst = chosen.filter((t) => t.method?.[fam] === "script").length;
  const tab = (g, label) => `<label><input type="radio" name="tpgroup" value="${esc(g)}"${(ps.group || "") === g ? " checked" : ""}>${esc(label)}</label>`;
  const placeholder = { apt: "e.g. libsdl2-dev libgtk-3-dev", dnf: "e.g. SDL2-devel gtk3-devel", zypper: "e.g. libSDL2-devel gtk3-devel",
    msys2: "e.g. mingw-w64-ucrt-x86_64-SDL2", macos: "e.g. jq sdl2", pacman: "e.g. sdl2-compat gtk3", apk: "e.g. sdl2-dev gtk+3.0-dev" }[ps.lists ? ps.listFor : PK_LIST[fam] || fam] || "e.g. libsdl2-dev";
  const pin = (t) => (ps.pins || {})[t.id] || "";
  // Its version: one of those it declares (a menu, its default first), else any typed.
  const verMenu = (t) => {
    const def = t.offered.find((v) => v.version === t.default_version);
    return `<select class="tpver tpvermenu" data-tpver="${esc(t.id)}" aria-label="${esc(t.label)}: its version" title="Its version">
      <option value="">${esc(def ? def.name : "default")}</option>${t.offered.filter((v) => v.version !== t.default_version)
        .map((v) => `<option value="${esc(v.version)}"${pin(t) === v.version ? " selected" : ""}>${esc(v.name)}</option>`).join("")}</select>`;
  };
  const verText = (t) => `<input class="tpver${pin(t) && !TP_VERSION.test(pin(t)) ? " bad" : ""}" data-tpver="${esc(t.id)}" value="${esc(pin(t))}" placeholder="any" size="${Math.max(3, pin(t).length + 1)}" autocomplete="off" spellcheck="false" aria-label="${esc(t.label)}: its version" title="Its version: empty for any (the newest there is when it's built), 4.4.2 for that one, 4.4.* for the newest 4.4">`;
  const chip = (t) => `<span class="tchip">${esc(t.label)}${t.offered?.length ? verMenu(t) : verText(t)}${tpLicenseTip(ps, t)}${`<button type="button" data-tpx="${esc(t.id)}" aria-label="Remove ${esc(t.label)}" title="Remove">×</button>`}</span>`;
  const sys = (v, label) => `<label><input type="radio" name="tpsys" value="${v}"${ps.sys === v ? " checked" : ""}>${label}</label>`;
  const fits = ps.any && (chosen.length || extra.length) ? tpFits(ps) : [];
  const fitsTxt = fits.length ? `<p class="muted anote tpnote">Can go on: ${[fits.filter((f) => !VM_SYSTEMS[f]).length === Object.keys(FAMILY_NAMES).length ? "every Linux" : fits.filter((f) => !VM_SYSTEMS[f]).map((f) => esc(FAMILY_NAMES[f])).join(", "), ...fits.map((f) => VM_SYSTEMS[f])].filter(Boolean).join("; ")}</p>` : "";
  return `${!fam && !ps.any ? '<p class="muted anote" style="margin-top:0">Check the image first: what each tool installs depends on its package family.</p>' : ""}
    <div class="tchosen">${chosen.length ? chosen.map(chip).join("")
      : '<span class="muted">No tools chosen: pick from the list.</span>'}</div>
    <p class="anote tpno"></p>
    ${ps.any ? `<div class="tbar"><div class="seg tpsysseg" role="group" aria-label="Which tools to show">${sys("", "Every system")}${sys("linux", "Linux")}${sys("windows", "Windows")}${sys("macos", "macOS")}</div></div>` : ""}
    <div class="tbar"><input class="text tpfilter" type="search" autocomplete="off" spellcheck="false" placeholder="Filter tools" value="${esc(ps.filter)}">
      <div class="seg">${tab("", "All")}${groups.map((g) => tab(g, g)).join("")}</div></div>
    <div class="tlist">${toolRowsHtml(ps)}</div>
    ${ps.host ? "" : `<div class="afields tother">${ps.lists ? `<label class="afld tpfamfld"><span>Other packages</span><select class="tpfam" aria-label="For which system">${["", ...Object.keys(FAMILY_NAMES), "msys2", "macos"].map((f) =>
      `<option value="${f}"${f === ps.listFor ? " selected" : ""}>${f ? (FAMILY_NAMES[f] ? `${f}: ${esc(FAMILY_NAMES[f])}` : f === "macos" ? "macOS: Homebrew" : "Windows: MSYS2") : "Every Linux"}${ps.listFor !== f && String(ps.lists[f] || "").trim() ? " ✓" : ""}</option>`).join("")}</select></label>` : ""}${afld(ps.lists ? "Names" : "Other packages", `<input class="text tpextra" autocomplete="off" spellcheck="false" value="${esc(ps.extra)}" placeholder="${esc(ps.lists && !ps.listFor ? "e.g. jq tree" : placeholder)}">`,
      ps.lists ? (ps.listFor === "msys2" ? "full names; spaces between them" : ps.listFor === "macos" ? "Homebrew's names, with the Homebrew tool; spaces between them" : ps.listFor ? `used instead of the list for every Linux; spaces between them` : "for each Linux without its own list; spaces between them")
        : `${fam === "windows" ? "MSYS2's full names, with the MSYS2 tool" : fam === "macos" ? "Homebrew's names, with the Homebrew tool" : fam ? `${esc(fam)} names` : "this distribution's own names"}, spaces between them`)}</div>`}
    ${extra.length && fam && fam !== "windows" && !ps.lists && ps.extraFam && ps.extraFam !== fam ? `<p class="anote">${badge("note", "warn")} These were given as ${esc(ps.extraFam)} names; this image is ${esc(fam)}, where some may be called something else.</p>` : ""}
    ${ps.any ? fitsTxt : ""}<p class="muted anote tpnote"${ps.any ? " hidden" : ""}>${pkgs || inst || extra.length ? `${[pkgs ? `${pkgs} package${pkgs === 1 ? "" : "s"}` : "", inst ? `${inst} installer${inst === 1 ? "" : "s"}` : "",
      extra.length ? `${extra.length} custom` : ""].filter(Boolean).join(", ")}: installed in ${ps.host ? "an environment of their own on the computer" : "a layer of their own"}, and each tool checked.` : ""}</p>`;
}
// The list's rows, by the filter and the group tab: a heading per group under All; those not
// available here at the end, behind Show (one chosen stays in sight, to be unticked).
function toolRowsHtml(ps) {
  const fam = ps.family;
  const q = ps.filter.trim().toLowerCase();
  const onSys = (t) => !ps.any || !ps.sys || tpFamilies(t).some((f) => (VM_SYSTEMS[f] ? f : "linux") === ps.sys);
  const match = (t) => onSys(t) && (!ps.group || t.group === ps.group) && (!q || `${t.label} ${t.id} ${t.group} ${(fam && t.by_family[fam] || []).join(" ")}`.toLowerCase().includes(q));
  const shown = ps.catalog.filter(match);
  const here = (t) => !fam || !tpWhy(ps, t) || ps.chosen.has(t.id) || ps.have?.[t.id];
  const away = fam ? shown.filter((t) => !here(t)) : [];
  const row = (t) => {
    const why = tpWhy(ps, t), on = ps.chosen.has(t.id), below = !on && ps.have?.[t.id];
    const off = below || (ps.any ? !tpFamilies(t).length && !on : !fam || (!!why && !on));
    const meth = fam ? t.method?.[fam] : null;
    const ver = t.versions?.[fam] || t.version, size = t.sizes?.[fam] ?? t.size;
    const what = ps.any ? tpOn(t).join(" · ") : meth === "script" ? `installer · v${ver}${size ? ` · ${size}` : ""}` : meth === "packages" ? (t.by_family[fam] || []).join(" ") : "";
    const sub = below ? `in ${below} already` : why || (fam ? t.notes?.[fam] || "" : "");
    const req = (t.requires || []).length ? `with ${t.requires.map((r) => tpTool(ps, r)?.label || r).join(", ")}` : "";
    return `<label class="trow${on ? " on" : ""}${off && !on ? " off" : ""}"><input type="checkbox" data-tptool="${esc(t.id)}"${on || below ? " checked" : ""}${off ? " disabled" : ""}>
      <span class="tname">${esc(t.label)} <span class="tid" title="Its short name">${esc(t.id)}</span>${sub || req ? `<small>${esc([sub, req].filter(Boolean).join(" · "))}</small>` : ""}</span>
      <span class="tpk${meth === "script" || ps.any ? " tinst" : ""}" title="${esc(meth === "script" ? `Installed by wjtest: ${t.label} ${ver}, its download's sha256 checked` : what && fam ? `${fam}: ${what}` : "")}">${esc(what)}</span></label>`;
  };
  const list = shown.filter(here);
  const byGroup = ps.group || q ? [["", list]] : [...new Set(list.map((t) => t.group))].map((g) => [g, list.filter((t) => t.group === g)]);
  const body = byGroup.map(([g, ts]) => `${g ? `<div class="tghead">${esc(g)}</div>` : ""}${ts.map(row).join("")}`).join("");
  return (body || `<div class="tempty muted">No tool matches${q ? ` “${esc(ps.filter.trim())}”` : ""}.</div>`)
    + (away.length ? `<button type="button" class="tmore" data-tpaway="1" aria-expanded="${ps.away}"><span class="tmchev">${ps.away ? "▾" : "▸"}</span>${ps.away ? "Hide" : "Show"} ${away.length} not available here</button>
      ${ps.away ? away.map(row).join("") : ""}` : "");
}
// Its events, on the element holding toolPickerHtml(ps). The list redraws by itself as it's
// filtered (the filter keeps its focus); the rest goes to ps.onChange().
export function wireToolPicker(root, ps) {
  const tl = root.querySelector(".tlist");
  if (!tl) return;
  tl.scrollTop = ps.scroll;
  tl.addEventListener("scroll", () => { ps.scroll = tl.scrollTop; });
  const relist = () => { tl.innerHTML = toolRowsHtml(ps); tl.scrollTop = 0; };
  root.querySelector(".tpfilter")?.addEventListener("input", (ev) => { ps.filter = ev.target.value; relist(); });
  root.querySelectorAll("[name=tpgroup]").forEach((x) => x.addEventListener("change", () => { ps.group = x.value; relist(); }));
  root.querySelectorAll("[name=tpsys]").forEach((x) => x.addEventListener("change", () => {
    ps.sys = x.value;
    ps.scroll = 0;
    const f = PK_LIST[ps.sys] || (Object.values(PK_LIST).includes(ps.listFor) ? "" : ps.listFor);       // its own packages with it
    if (f !== ps.listFor) { ps.lists[ps.listFor] = ps.extra; ps.listFor = f; ps.extra = ps.lists[f] || ""; }
    ps.onChange();
    document.querySelector("dialog[open] [name=tpsys]:checked")?.focus();
  }));
  // A tool's version, typed in its chip: kept as it's typed (the chip isn't drawn again, to keep the focus).
  root.addEventListener("input", (ev) => {
    const v = ev.target.closest("[data-tpver]");
    if (!v) return;
    ps.pins = { ...(ps.pins || {}), [v.dataset.tpver]: v.value.trim() };
    if (v.tagName === "SELECT") { ps.check?.(); ps.onVersion?.(); return; }
    v.size = Math.max(3, v.value.length + 1);
    v.classList.toggle("bad", !!v.value.trim() && !TP_VERSION.test(v.value.trim()));
    ps.check?.();
  });
  root.addEventListener("change", (ev) => {
    if (ev.target.closest("[data-tpver]")) return;
    const x = ev.target.closest("[data-tptool]");
    if (!x) return;
    tpTick(ps, x.dataset.tptool, x.checked);
    ps.onChange();
  });
  root.addEventListener("click", (ev) => {
    const x = ev.target.closest("[data-tpx]");
    if (x) { tpTick(ps, x.dataset.tpx, false); ps.onChange(); return; }
    if (ev.target.closest("[data-tpaway]")) { ps.away = !ps.away; relist(); }
  });
  root.querySelector(".tpfam")?.addEventListener("change", (ev) => {
    ps.lists[ps.listFor] = ps.extra;
    ps.listFor = ev.target.value;
    ps.extra = ps.lists[ps.listFor] || "";
    ps.onChange();
  });
  const ex = root.querySelector(".tpextra");
  ex?.addEventListener("input", () => { ps.extra = ex.value; ps.extraFam = ps.family; ps.check?.(); });
  ex?.addEventListener("change", () => { ps.extra = ex.value; ps.extraFam = ps.family; ps.onChange(); });
  ex?.addEventListener("keydown", (ev) => { if (ev.key === "Enter") { ev.preventDefault(); ex.blur(); } });
}
