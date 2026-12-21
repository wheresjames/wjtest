// wjtest's web UI: Add an environment to a Docker image or a VM (its "+ Add environment"), in
// steps as Add an environment on a computer is (addenv.js): Start from (one environment or more, a
// copy of one, a new one), Tools (with the tool picker), Review (its name, alias, and what it
// installs). Several environments are layers, each on the one below or merged with it, and tools
// or packages of one's own a layer on top: kept as an environment built on them (its base:
// a+b, a@b). Above the steps, the whole as one name (tool:conda@toolbox), to read, copy or type.
// Add and Add and build are beside the tabs, usable from any step once the choices are
// complete. (ui/app.js loads the modules.)
import { $main, state } from "./core.js";
import { api, esc, toast } from "./helpers.js";
import { badge, btn, infoTip, pageHead } from "./screentools.js";
import { acardHtml, afld, arow, startTile } from "./addmachine.js";
import { envListHtml } from "./addimage.js";
import { buildEnv, envNameFor, placeName, sameTools } from "./docker.js";
import { envBaseNames, envFileOf, envToolOf, envWhyNot } from "./environments.js";
import { copyText } from "./errors.js";
import { hubBack } from "./machines.js";
import { routeLeft, routeNow } from "./routing.js";
import { newToolPicker, PACKAGE_RE, PK_LIST, toolPickerHtml, TP_VERSION, tpAsked, tpChosen, tpExtra, tpLoad, tpMsys2Why, tpPackages, tpTogether, tpWhy, wireToolPicker } from "./toolpicker.js";

const NAME_RE = /^[a-z0-9][a-z0-9_-]{0,47}$/;
// picks: the environments chosen, and tools typed among them (tool:conda), bottom first ({name, merge: in one layer with the one below}).
// drafts: what's made here, per kind (env: the layer of its own on the picks), each kept while
// another is looked at. wrong: why the full name typed can't be used ({text, bad: once it's left}).
// check: what /envs/check says of what's below it ({name, levels, problem}).
const pe = { target: "", at: {}, list: [], catalog: [], taken: new Set(), kind: "env", step: "source", picks: [], wrong: null, check: null, filter: "", alias: "", drafts: {}, saved: "", busy: false };
const STEPS = {
  env: [["source", "Start from"], ["tools", "Add tools"], ["review", "Review"]],
  copy: [["source", "Start from"], ["tools", "Tools"], ["review", "Review"]],
  new: [["source", "Start from"], ["tools", "Tools"], ["review", "Review"]],
};
const KIND_LABEL = { env: "Existing environment", copy: "Copy", new: "New environment" };

function newDraft(x = {}, from = "") {
  const ps = newToolPicker(() => { pe.wrong = null; drawPicker(); });
  Object.assign(ps, { catalog: pe.catalog, family: pe.at.family || "", distro: pe.at.distro || "", any: !pe.at.family, have: {}, check: refresh, onVersion: () => { pe.wrong = null; refresh(); } });
  tpLoad(ps, x, PK_LIST[ps.family] || "");
  return { ps, from, base: x.base || "", vcpkg: x.vcpkg, description: x.description ? `${x.description} (custom)` : "",
    name: from ? envNameFor([`${from}-custom`], pe.taken) : "", named: !!from };
}
const draft = () => pe.drafts[pe.kind];
// The picks' name: a+b merged, a@b each on the next.
function picksName() {
  const levels = [];
  for (const p of pe.picks) if (p.merge && levels.length) levels[levels.length - 1].push(p.name); else levels.push([p.name]);
  return levels.map((l) => l.join("+")).reverse().join("@");
}
// The whole as one name that means the same everywhere: each tool as tool:<name>.
const canon = (text) => text.split(/([+@])/).map((t) => (/^[+@]?$/.test(t) || !envToolOf(t, pe.list) ? t : `tool:${t.replace(/^tool:/, "")}`)).join("");
function fullName() {
  const d = draft(), base = baseName(), env = pe.kind === "env";
  if (!d || (env && !base)) return "";
  return [(env ? extras(d) : tpAsked(d.ps)).map((t) => `tool:${t}`).join("+"), canon(base)].filter(Boolean).join("@");
}
// A full name typed, with or without the machine: {picks, tools (of the layer on top)} or {error}.
function parseFull(text) {
  let t = text.trim();
  for (const end of [pe.target, placeName(pe.target)]) if (!named(end) && t.endsWith(`@${end}`)) { t = t.slice(0, -end.length - 1); break; }
  if (!t) return { picks: [], tools: [] };
  const seen = new Set(), levels = [];
  for (const part of t.split("@").reverse()) {
    const level = [];
    for (const item of part.split("+").map((s) => s.trim())) {
      if (!item) return { error: "A name is missing beside a + or @" };
      const id = envToolOf(item, pe.list) || (item.startsWith("tool:") ? "?" : ""), tool = id && pe.catalog.find((c) => c.id === id);
      if (id && !tool) return { error: `No environment or tool ${item}` };
      const v = item.includes("=") ? item.slice(item.indexOf("=") + 1) : null;
      if (v !== null && !TP_VERSION.test(v)) return { error: `${id}: "${v}" isn't a version (4.4.2, or 4.4.* for the newest 4.4)` };
      const why = tool ? (pe.at.family ? tpWhy(pe.drafts.env.ps, tool) : "") : whyNot(named(item));
      if (why) return { error: `${item}: ${why}` };
      if (seen.has(id ? `tool:${id}` : item)) return { error: `${item} is there twice` };
      seen.add(id ? `tool:${id}` : item);
      level.push({ name: canon(item), merge: level.length > 0 });
    }
    levels.push(level);
  }
  // Tools alone on top are the layer Add tools makes, unless one's below already (its version is
  // then for the one below).
  const top = levels[levels.length - 1], below = toolsIn(levels.slice(0, -1).flat().map((p) => p.name).join("+"));
  const own = levels.length > 1 && top.every((p) => p.name.startsWith("tool:") && !below[envToolOf(p.name, pe.list)]);
  return { picks: (own ? levels.slice(0, -1) : levels).flat(), tools: own ? top.map((p) => p.name.slice(5)) : [] };
}
function typeFull(text) {
  const got = parseFull(text), { ps } = pe.drafts.env;
  pe.wrong = got.error ? { text: got.error, bad: false } : null;
  if (!got.error) {
    pe.picks = got.picks;
    ps.chosen = new Set(got.tools.map((t) => t.split("=")[0]));
    ps.pins = Object.fromEntries(got.tools.filter((t) => t.includes("=")).map((t) => [t.split("=")[0], t.slice(t.indexOf("=") + 1)]));
  }
  if (pe.step === "source") drawPicked(); else drawStep();
}
const extras = (d) => tpAsked(d.ps).filter((t) => !d.ps.have[t.split("=")[0]]);
// Whether an environment is made here: not one there is already, as it is.
const making = () => pe.kind !== "env" || pe.picks.length > 1 || (pe.picks.length > 0 && (!named(pe.picks[0].name) || extras(draft()).length > 0 || packageNames(tpPackages(draft().ps)).length > 0));
const baseName = () => (pe.kind === "env" ? picksName() : draft()?.base || "");
const named = (n) => pe.list.find((x) => x.name === n);
const onIt = (x) => x.on.some((p) => p.target === pe.target);
// The tools a name brings, and which environment (or the name itself) each is from: {id: from}.
function toolsIn(text, out = {}, depth = 0) {
  for (const item of envBaseNames(text)) {
    const tool = envToolOf(item, pe.list), x = tool ? null : named(item);
    for (const o of withRequired(tool ? [tool] : [].concat(x?.toolsets || []))) out[o.id] ||= tool || item;
    if (x?.base && depth < 8) toolsIn(x.base, out, depth + 1);
  }
  return out;
}
// Why an environment can't go here ("": it can).
function whyNot(x) {
  if (x.problem) return x.problem;
  return envWhyNot(x, pe.catalog, pe.at)
    || (pe.at.family && x.families && !x.families.includes(pe.at.family) ? "its tools can't be together here" : "");
}

// on: what it goes on there, chosen already (an environment's name, or a combined one).
export async function viewPlaceEnv(target, on = "") {
  const mine = routeNow();
  const [list, catalog, places, al] = await Promise.all([api("/envs"), api("/toolsets"), api("/env-places"), api("/aliases").catch(() => ({}))]);
  if (routeLeft(mine)) return;
  Object.assign(pe, { target, list, catalog, at: places.find((p) => p.value === target) || {}, step: "source", picks: [], wrong: null, check: null, filter: "", alias: "", saved: "", busy: false,
    taken: new Set([...Object.keys(al.aliases || {}), ...Object.keys(al.layers || {}), ...list.map((x) => x.name), ...catalog.map((t) => t.id)]) });
  pe.drafts = { env: newDraft(), new: newDraft(), copy: null };
  pe.kind = list.some((x) => !whyNot(x)) ? "env" : "new";
  state.refresh = () => {};                // a form: not redrawn by the node's events
  if (on) pe.kind = "env";
  render();
  if (on) {
    $main.querySelector("#pe-full").value = on;
    typeFull(on);
    if (pe.wrong) { pe.wrong.bad = true; refresh(); }
  }
}

// The environment there is already with the same layers, tools and packages, used in place of
// another like it; not when a name of one's own is typed. (vcpkg libraries aren't compared.)
const sameBase = (a, b) => { const k = (t) => canon(t || "").split("@").map((l) => l.split("+").sort().join("+")).join("@"); return k(a) === k(b); };
function twin() {
  const d = draft();
  if (!d || !making() || d.vcpkg) return null;
  const x = { toolsets: pe.kind === "env" ? extras(d) : tpAsked(d.ps), packages: tpPackages(d.ps) }, base = baseName();
  const all = pe.list.filter((y) => (!d.named || y.name === d.name) && !/^vcpkg\b/m.test(y.toml || "") && !whyNot(y) && sameBase(y.base, base) && sameTools(y, x));
  return all.find((y) => !onIt(y)) || all[0] || null;
}
// What it adds: {name, toolsets, packages, base}, or null while nothing is chosen.
function chosen() {
  const d = draft();
  if (!making()) return named(pe.picks[0]?.name) || null;
  return d && { name: d.name, toolsets: pe.kind === "env" ? extras(d) : tpAsked(d.ps), packages: tpPackages(d.ps), base: baseName() };
}
const packageNames = (pk) => (Array.isArray(pk) ? pk : Object.values(pk || {}).flat());

// What's wrong with the tools chosen ("": nothing).
function toolsProblem() {
  const d = draft(), x = making() ? chosen() : null;
  if (!x) return "";
  const bad = Object.entries(d.ps.pins || {}).find(([id, v]) => d.ps.chosen.has(id) && v && !TP_VERSION.test(v));
  if (bad) return `${bad[0]}: "${bad[1]}" isn't a version (4.4.2, or 4.4.* for the newest 4.4)`;
  const names = packageNames(x.packages).filter((p) => !PACKAGE_RE.test(p));
  if (names.length) return `Other packages: ${names.join(", ")} ${names.length === 1 ? "isn't a package name" : "aren't package names"}.`;
  for (const n of envBaseNames(x.base)) {
    const b = named(n), tool = envToolOf(n, pe.list);
    const why = tool ? (pe.catalog.some((t) => t.id === tool) ? "" : "there's no such environment or tool") : b.problem || envWhyNot(b, pe.catalog, pe.at);
    if (why) return `Built on ${n}: ${why}.`;
  }
  const label = (id) => pe.catalog.find((t) => t.id === id)?.label || id;
  for (const id of x.toolsets.map((t) => t.split("=")[0])) {
    const not = Object.keys(d.ps.have).find((h) => pe.catalog.find((t) => t.id === id)?.conflicts?.includes(h));
    if (not) return `${label(id)} can't be with ${label(not)}, in ${d.ps.have[not]}.`;
  }
  // Those packages are installed by the tool's own layer.
  const pk = x.packages, by = pk.msys2?.length && d.ps.have.msys2 || pk.macos?.length && d.ps.have.homebrew;
  if (by) return `Other packages go in the layer that installs ${pk.msys2?.length ? "MSYS2" : "Homebrew"}: add them to a copy of ${by}.`;
  const why = envWhyNot(x, pe.catalog, pe.at);
  return tpTogether(d.ps) || tpMsys2Why(x.toolsets, x.packages) || (why ? `${why}.` : "");
}
// What keeps it from being added: {text, bad: a mistake, not just something not chosen yet}, or null.
function problem() {
  const x = chosen(), todo = (text) => ({ text, bad: false }), bad = (text) => ({ text, bad: true });
  if (pe.kind === "env" && pe.wrong) return pe.wrong;
  if (!x) return todo(pe.kind === "copy" ? "Choose the environment to copy" : "Choose an environment");
  if (pe.check?.name === baseBelow() && pe.check.problem) return bad(pe.check.problem);
  const same = twin();
  if (same) {
    const no = toolsProblem();
    if (no) return bad(no);
    if (onIt(same)) return todo(`${same.name} is the same, and on ${placeName(pe.target)} already`);
  } else if (!making()) {
    if (onIt(x)) return todo(`${x.name} is on ${placeName(pe.target)} already: add tools or another environment to it`);
  } else {
    if (!x.base && !x.toolsets.length && !packageNames(x.packages).length) return todo("Choose at least one tool or package");
    const no = toolsProblem();
    if (no) return bad(no);
    if (!x.name) return todo("Name the environment");
    if (!NAME_RE.test(x.name)) return bad("Its name: lower-case letters, digits, _ and -.");
    if (pe.saved !== x.name && pe.catalog.some((t) => t.id === x.name)) return bad(`${x.name} is a tool's name: choose another.`);
    if (pe.taken.has(x.name) && pe.saved !== x.name) return bad(`The name ${x.name} is already taken.`);
  }
  if (pe.alias && !NAME_RE.test(pe.alias)) return bad("Its alias: lower-case letters, digits, _ and -.");
  if (pe.alias && (pe.taken.has(pe.alias) || pe.alias === x.name)) return bad(`The alias ${pe.alias} is already taken.`);
  return null;
}

// What's below the layer made here, or the environment itself: what /envs/check is asked about.
const baseBelow = () => (making() ? baseName() : pe.picks[0]?.name || "");
let asking = 0;
function askCheck() {
  const name = baseBelow();
  if ((pe.check?.name || "") === name) return;
  pe.check = name ? { name } : null;
  clearTimeout(asking);
  if (!name) return;
  const mine = routeNow(), { target } = pe;
  asking = setTimeout(async () => {
    const c = await api(`/envs/check?name=${encodeURIComponent(name)}&target=${encodeURIComponent(target)}`, { quiet: true })
      .catch((e) => ({ problem: e.message, levels: [] }));
    if (routeLeft(mine) || pe.check?.name !== name) return;
    pe.check = { ...c, name };
    drawLayers();
    refresh();
  }, 200);
}

// ---- the page --------------------------------------------------------------------------------------

function render() {
  $main.innerHTML = `<a class="back" href="${esc(hubBack())}">← Machines</a>${pageHead("Add an environment", { small: `to ${placeName(pe.target)}` })}
    <div class="addpage startpage aepage pepage">
      <div class="sttabrow"><nav class="ptabs sttabs" role="tablist" aria-label="Steps"></nav><div class="stbar"></div></div>
      <div class="stmsgline"><span class="stchips"></span><span class="muted st-msg" role="status"></span><span class="stnav"></span></div>
      <div class="pefull"><label for="pe-full">Full name</label>
        <span class="pefullbox"><input id="pe-full" class="mono" autocomplete="off" autocapitalize="off" spellcheck="false"><span class="mono muted">@${esc(pe.target)}</span></span>
        ${btn("Copy", { pecopy: "1", title: "Copy the full name" })}
        ${infoTip("<span class=\"mono\">a@b</span>: a in a layer on b. <span class=\"mono\">a+b</span>: both in one layer. <span class=\"mono\">tool:conda</span>: a tool by its short name; <span class=\"mono\">tool:</span> can be left out where no environment has the name. <span class=\"mono\">tool:cmake=3.31.*</span>: that version.")}
        <span class="muted pefullpk"></span></div>
      <div class="stpane"></div>
    </div>`;
  const root = $main.querySelector(".pepage");
  root.addEventListener("click", click);
  root.addEventListener("input", typed);
  root.addEventListener("change", (ev) => {
    const i = ev.target.dataset.pemerge;
    if (ev.target.id === "pe-full") { if (pe.wrong) pe.wrong.bad = true; else ev.target.value = fullName(); refresh(); }
    else if (i !== undefined) { pe.wrong = null; pe.picks[i].merge = ev.target.checked; drawPicked(); $main.querySelector(`[data-pemerge="${i}"]`)?.focus(); }
    else if (ev.target.id === "pe-base") drawPicker();      // what it brings is marked in the list
  });
  drawStep();
}
function drawStep() {
  const pane = $main.querySelector(".pepage .stpane");
  if (!pane) return;
  pane.innerHTML = pe.step === "source" ? sourceCard() : pe.step === "tools" ? toolsCard() : reviewCard();
  drawPicker();
}
// The tool picker, drawn again at a tick; the focus stays on the tool ticked.
function drawPicker() {
  const box = $main.querySelector(".pepage .aepick"), d = draft();
  if (d) d.ps.have = toolsIn(baseName());
  if (box && d) {
    const tool = document.activeElement?.dataset?.tptool;
    const root = document.createElement("div");       // a new one: the old one's events go with it
    root.innerHTML = toolPickerHtml(d.ps);
    box.replaceChildren(root);
    wireToolPicker(root, d.ps);
    if (tool) root.querySelector(`[data-tptool="${CSS.escape(tool)}"]`)?.focus({ preventScroll: true });
  }
  refresh();
}
// Only what changed is drawn again: a button pressed as a field is left stays where it is.
const drawn = new WeakMap();
function put(el, html) {
  if (drawn.get(el) === html) return;
  drawn.set(el, html);
  el.innerHTML = html;
}
// The tabs, the buttons, the chips and what's said beside them, as the choices are now.
function refresh() {
  const root = $main.querySelector(".pepage");
  if (!root) return;
  const d = draft();
  if (d) d.ps.have = toolsIn(baseName());
  if (d && !d.named) {
    const t = tpChosen(d.ps).filter((id) => !d.ps.have[id]), p = tpExtra(d.ps), picks = pe.kind === "env" ? pe.picks.map((x) => envToolOf(x.name, pe.list) || x.name) : [];
    d.name = t.length || p.length || picks.length > 1 ? envNameFor([...picks, ...(t.length ? t : p)], pe.taken, pe.catalog) : "";
  }
  const same = twin();
  if (same) d.name = same.name;
  askCheck();
  drawFull(root);
  const steps = STEPS[pe.kind], i = steps.findIndex(([k]) => k === pe.step), no = problem(), x = chosen();
  put(root.querySelector(".sttabs"), steps.map(([k, l], n) => `<button type="button" role="tab" data-pestep="${k}" class="${n === i ? "on" : ""}" aria-selected="${n === i}">
    <span class="anum">${n + 1}</span><span>${l}</span></button>`).join(""));
  const off = no || pe.busy ? ` disabled title="${esc(no?.text || "")}"` : "";
  put(root.querySelector(".stbar"), `${btn("Cancel", { pecancel: "1" })}
    <button type="button" data-peadd="0"${off || ' title="Built when it\'s first used"'}>Add</button>
    <button type="button" class="primary" data-peadd="1"${off}>Add and build</button>`);
  const chip = (k, t, title = t) => `<button type="button" class="stchip" data-pestep="${k}" title="${esc(title)}">${esc(t)}</button>`;
  const tools = x && making() ? [...x.toolsets, ...packageNames(x.packages)] : [];
  put(root.querySelector(".stchips"), [chip("source", pe.kind === "copy" && d ? `Copy of ${d.from}` : pe.kind === "env" && x ? picksName() : KIND_LABEL[pe.kind]),
    tools.length ? chip("tools", tools.length <= 3 ? tools.join(", ") : `${tools.length} tools${tools.length > x.toolsets.length ? " and packages" : ""}`, tools.join(", ")) : "",
    x?.name && making() ? chip("review", x.name) : "", pe.alias ? chip("review", pe.alias, "Its alias") : ""].join(""));
  put(root.querySelector(".st-msg"), no ? (no.bad ? `${badge("problem", "bad")} ${esc(no.text)}` : esc(no.text)) : same ? `Uses the ${same.builtin ? "built-in" : "existing"} environment ${esc(same.name)}` : `Adds ${esc(x.name)} to ${esc(placeName(pe.target))}`);
  // One there is already has its description; its name in the field, until another is typed.
  const nameIn = root.querySelector("#pe-name"), desc = root.querySelector("#pe-desc")?.closest(".afld");
  if (nameIn && document.activeElement !== nameIn && nameIn.value !== d.name) nameIn.value = d.name;
  if (nameIn) put(nameIn.closest(".afld").querySelector("small"), same ? `${esc(same.name)} has the same layers and tools: another name makes a separate one` : "lower-case letters, digits, _ and -");
  if (desc) desc.hidden = !!same;
  const next = steps[i + 1], ok = pe.step === "source" || pe.kind === "env" ? !!x && !toolsProblem() : !toolsProblem() && tools.length + (x?.base ? 1 : 0) > 0;
  put(root.querySelector(".stnav"), `<button type="button" data-pestep="${steps[i - 1]?.[0] || ""}"${i ? "" : " disabled"}>← Back</button>
    ${next ? `<button type="button" data-pestep="${next[0]}"${ok ? ' class="primary"' : " disabled"} title="${next[1]}">Next →</button>` : ""}`);
  const say = root.querySelector(".aepick .tpno"), bad = toolsProblem();
  if (say) say.innerHTML = bad ? `${badge("problem", "bad")} ${esc(bad)}` : "";
}

// The full name's field: as the choices are, but not under what's being typed, or was wrong.
function drawFull(root) {
  const el = root.querySelector("#pe-full"), env = pe.kind === "env", name = fullName(), d = draft();
  if (!(env && (pe.wrong || document.activeElement === el)) && el.value !== name) el.value = name;
  el.readOnly = !env;
  el.placeholder = env ? "Choose below, or type it: tool:conda@toolbox" : "";
  root.querySelector("[data-pecopy]").disabled = !name || (env && !!pe.wrong);
  const pk = d && name ? packageNames(tpPackages(d.ps)) : [];
  put(root.querySelector(".pefullpk"), pk.length ? `with ${esc(pk.join(", "))} (packages aren't in the name)` : "");
}

function rows() {
  const copy = pe.kind === "copy";
  return envListHtml(pe.list, { cur: copy ? pe.drafts.copy?.from || "" : new Set(pe.picks.map((p) => p.name)), filter: pe.filter, catalog: pe.catalog,
    why: copy ? (x) => x.problem : whyNot, attr: "peenv", off: `Not for ${placeName(pe.target)}`,
    note: (x) => (onIt(x) ? badge("on it", "ok") : "") });
}
// The layers, the top one first, on the machine: the one made here, then the picks, each to be
// moved, merged with the one below or taken out.
function layersHtml() {
  const d = draft(), top = [...extras(d), ...packageNames(tpPackages(d.ps))], n = pe.picks.length;
  const state = (name) => { const lv = pe.check?.levels?.find((l) => l.names?.join() === name || l.name === name); return lv?.state === "built" ? badge("built", "ok") : ""; };
  const ico = (act, i, sign, title, off) => `<button type="button" class="peico" data-pelayer="${act}" data-i="${i}" title="${title}" aria-label="${title}: ${esc(pe.picks[i].name)}"${off ? " disabled" : ""}>${sign}</button>`;
  return `<div class="alabel">Layers</div>
    <button type="button" class="pelayer peown" data-pestep="tools"${n ? "" : " disabled"}>${top.length ? `<strong>${esc(top.join(", "))}</strong>` : "+ Add tools or packages"}</button>
    ${pe.picks.map((p, i) => `<div class="pelayer${p.merge ? " merged" : ""}"><strong>${esc(p.name)}</strong>${state(p.name)}<span class="spacer"></span>
      ${n > 1 ? ico("up", i, "↑", "Move up", i === n - 1) + ico("down", i, "↓", "Move down", i === 0) : ""}${ico("out", i, "×", "Take out", false)}
      ${i ? `<label class="opt pemerge"><input type="checkbox" data-pemerge="${i}"${p.merge ? " checked" : ""}> In one layer with ${esc(pe.picks[i - 1].name)}</label>` : ""}</div>`).reverse().join("")
      || '<div class="pelayer muted">Choose from the list</div>'}
    <div class="pelayer pebase">${esc(placeName(pe.target))}</div>`;
}
function drawLayers() {
  const box = $main.querySelector(".pepage .pelayers");
  if (box) box.innerHTML = layersHtml();
  const row = $main.querySelector(".pepage .pechain");
  if (row) row.innerHTML = chainHtml();
}
// The machine, then each layer on it, whether built: Review's.
function chainHtml() {
  const x = chosen(), part = (name, state) => `<span class="pestep">${esc(name)}${state === "built" ? ` ${badge("built", "ok")}` : state ? ` ${badge("to build", "warn")}` : ""}</span>`;
  const own = making() && (x.toolsets.length || packageNames(x.packages).length);
  return [part(placeName(pe.target), ""), ...(pe.check?.levels || []).map((l) => part(l.names?.length ? l.names.join(" + ") : (l.toolsets || []).join(", "), l.state || "none")),
    ...(own ? [part([...x.toolsets, ...packageNames(x.packages)].join(", "), "none")] : [])].join('<span class="muted" aria-hidden="true"> → </span>');
}
function sourceCard() {
  const tile = (v, icon, title, sub) => startTile("pekind", pe.kind, v, icon, title, sub, "");
  return acardHtml(1, "Start from", "", `<div class="atiles">
      ${tile("env", "container", "Existing environments", "one, or several in layers")}
      ${tile("copy", "blueprint", "A copy of one", "its tools, to change under a new name")}
      ${tile("new", "tools", "New environment", "tools picked one by one")}</div>
    ${pe.kind === "new" ? "" : `<div class="tbar"><input id="pe-filter" class="text" type="search" autocomplete="off" spellcheck="false" aria-label="Find an environment" placeholder="Find an environment" value="${esc(pe.filter)}"></div>
      <div class="pepicks${pe.kind === "env" ? " two" : ""}"><div class="tlist bprows envrows${pe.kind === "env" ? " multi" : ""}">${rows()}</div>
        ${pe.kind === "env" ? `<div class="pelayers">${layersHtml()}</div>` : ""}</div>`}`);
}
function toolsCard() {
  const d = draft();
  if (!d) return acardHtml(2, "Tools", "", '<p class="muted anote">Choose the environment to copy first.</p>');
  if (pe.kind === "env") {
    return acardHtml(2, "Add tools", pe.picks.length ? `A layer of its own on ${esc(picksName())}. Optional.` : "", pe.picks.length ? '<div class="aepick"></div>' : '<p class="muted anote">Choose an environment first.</p>');
  }
  return acardHtml(2, "Tools", "", `<div class="aepick"></div>
    <div class="afields">${afld("Built on", `<input id="pe-base" class="text mono" list="pe-bases" autocomplete="off" spellcheck="false" value="${esc(d.base)}" placeholder="nothing: the machine's own setup">
      <datalist id="pe-bases">${pe.list.filter((x) => !x.problem && !envWhyNot(x, pe.catalog, pe.at)).map((x) => `<option value="${esc(x.name)}">`).join("")}</datalist>`,
    "environments or tools that are there already: <span class=\"mono\">a</span>, <span class=\"mono\">a+b</span> (merged) or <span class=\"mono\">a@b</span> (a on b)")}</div>`);
}
// Each tool with those it brings, once: [{t, id, version, by}].
function withRequired(toolsets) {
  const out = [];
  const add = (asked, by) => {
    const [id, ...v] = asked.split("="), t = pe.catalog.find((y) => y.id === id);
    if (out.some((o) => o.id === id)) return;
    out.push({ t, id, version: v.join("="), by });
    for (const r of t?.requires || []) if (!toolsets.some((a) => a.split("=")[0] === r)) add(r, t.label);
  };
  toolsets.forEach((a) => add(a, ""));
  return out;
}
function reviewCard() {
  const x = chosen(), d = making() ? draft() : null, fam = pe.at.family;
  if (!x) return acardHtml(3, "Review", "", `<p class="muted anote">${esc(problem().text)}.</p>`);
  const how = (t) => (t?.method?.[fam] === "script" ? `installer ${t.versions?.[fam] || t.version || ""}` : (t?.by_family?.[fam] || []).join(" "));
  const tools = withRequired([].concat(x.toolsets || [])).filter((o) => !d?.ps.have[o.id]).map(({ t, id, version, by }) => `<div class="petool"><strong>${esc(t?.label || id)}</strong>${version ? ` ${esc(version)}` : ""}
    <span class="muted">${esc([version ? "" : how(t), by ? `with ${by}` : ""].filter(Boolean).join(" · "))}</span></div>`).join("");
  const pk = x.packages || [], here = Array.isArray(pk) ? pk : pk[PK_LIST[fam] || fam] || pk[fam] || pk.all || pk["*"] || [];
  const below = Object.keys(toolsIn(x.base)).map((id) => pe.catalog.find((t) => t.id === id)?.label || id);
  const input = (id, v, hint) => `<input id="${id}" class="text${id === "pe-desc" ? "" : " mono"}" autocomplete="off" spellcheck="false" value="${esc(v)}" placeholder="${esc(hint)}">`;
  return acardHtml(3, "Name", "", `<div class="afields penames">
      ${d ? afld("Name", input("pe-name", d.name, "git-python"), "lower-case letters, digits, _ and -") : ""}
      ${afld("Alias", input("pe-alias", pe.alias, "none"), `a short name for it on ${esc(placeName(pe.target))}`)}
      ${d ? afld("Description", input("pe-desc", d.description, "what it's for")) : ""}</div>`)
    + acardHtml(4, "Installs", "", `<div class="arows">
      ${d ? "" : arow("Environment", `<strong>${esc(x.name)}</strong>${x.description ? ` <span class="muted">${esc(x.description)}</span>` : ""}`)}
      ${arow("Layers", `<span class="pechain">${chainHtml()}</span>`)}
      ${tools ? arow("Tools", tools) : ""}
      ${below.length ? arow("From below", `<span class="muted">${esc(below.join(", "))}</span>`) : ""}
      ${here.length ? arow("Packages", `<span class="chiplist">${here.map((p) => `<span class="pkchip">${esc(p)}</span>`).join("")}</span>`) : ""}</div>`);
}

// ---- its events, and what it does --------------------------------------------------------------------

async function click(ev) {
  const b = ev.target.closest("button");
  if (!b || b.disabled) return;
  const { pestep, pekind, peenv, peadd, pelayer } = b.dataset;
  if (pekind || pelayer || (peenv && pe.kind === "env")) pe.wrong = null;
  if (b.dataset.pecopy) await copyText(`${fullName()}@${pe.target}`, "Full name copied");
  else if (b.dataset.pecancel) location.hash = hubBack();
  else if (pestep) { pe.step = STEPS[pe.kind].some(([k]) => k === pestep) ? pestep : "source"; drawStep(); window.scrollTo({ top: 0 }); }
  else if (pekind) { pe.kind = pekind; drawStep(); $main.querySelector(`[data-pekind="${pekind}"]`)?.focus(); }
  else if (pelayer) moveLayer(pelayer, Number(b.dataset.i));
  else if (peenv) await pick(peenv);
  else if (peadd) await add(peadd === "1");
}
function moveLayer(act, i) {
  const l = pe.picks, name = l[i].name;
  if (act === "out") l.splice(i, 1);
  else { const j = act === "up" ? i + 1 : i - 1; [l[i], l[j]] = [l[j], l[i]]; }
  if (l[0]) l[0].merge = false;             // nothing below it
  drawPicked();
  const k = l.findIndex((p) => p.name === name);
  $main.querySelector(`.pelayers [data-pelayer="${act}"][data-i="${k}"]:not(:disabled)`)?.focus();
}
async function pick(name) {
  if (pe.kind === "env") {
    const i = pe.picks.findIndex((p) => p.name === name);
    if (i < 0) pe.picks.push({ name, merge: false });
    else pe.picks.splice(i, 1);
    if (pe.picks[0]) pe.picks[0].merge = false;
  }
  else if (pe.drafts.copy?.from !== name) {
    const x = named(name), mine = routeNow();
    try {
      // Read from its file: the vcpkg libraries it has are only there.
      const f = await api("/envs/parse", { method: "POST", body: { toml: x.toml } });
      if (routeLeft(mine)) return;
      pe.drafts.copy = newDraft(f, name);
    } catch (e) { toast(e.message, true); return; }
  }
  drawPicked();
  $main.querySelector(`.pepage .envrows [data-peenv="${CSS.escape(name)}"]`)?.focus({ preventScroll: true });
}
// The list and the layers, as the picks are now.
function drawPicked() {
  const list = $main.querySelector(".pepage .envrows");
  if (list) {
    const top = list.scrollTop;
    list.innerHTML = rows();
    list.scrollTop = top;
  }
  refresh();
  drawLayers();
}
function typed(ev) {
  const { id, value } = ev.target, d = draft();
  if (id === "pe-filter") {
    pe.filter = value;
    $main.querySelector(".pepage .envrows").innerHTML = rows();
    return;
  }
  if (id === "pe-full") { typeFull(value); return; }
  if (id === "pe-alias") pe.alias = value.trim().toLowerCase();
  else if (id === "pe-base") d.base = value.trim();
  else if (id === "pe-desc") d.description = value.trim();
  else if (id === "pe-name") { d.name = value.trim(); d.named = !!d.name; }
  else return;
  refresh();
}
async function add(build) {
  if (pe.busy || problem()) return;
  const x = chosen(), d = making() && !twin() ? draft() : null, { target, alias } = pe, mine = routeNow(), env = encodeURIComponent(x.name);
  pe.busy = true;
  refresh();
  try {
    if (d) {
      await api(`/envs/${env}`, { method: "PUT", body: { toml: envFileOf({ ...x, description: d.description, vcpkg: d.vcpkg }) } });
      pe.saved = x.name;                   // made: trying again after a later step failed isn't a name taken
    }
    await api(`/envs/${env}/places`, { method: "POST", body: { target } });
    if (alias) await api("/names", { method: "POST", body: { name: alias, value: `env:${x.name}@${target}` } });
    if (build) await buildEnv(`${x.name}@${target}`);
    else toast(`${x.name} added to ${placeName(target)}`);
    if (!routeLeft(mine)) location.hash = hubBack();
  } catch (e) { toast(e.message, true); } finally {
    pe.busy = false;
    if (!routeLeft(mine)) refresh();
  }
}
