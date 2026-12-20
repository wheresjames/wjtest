// wjtest's web UI: Add an environment to a computer (Physical › Add environment), in steps as
// the Start page is: its tabs with the action beside them, under them a chip per decision, what
// it will do, and Back / Next. What to start from (a named environment, toolsets,
// Android devices) decides the steps after it. Toolsets are picked with the tool picker (toolpicker.js) on the computer's conda
// family, a version for any of them (a menu for one that declares its versions). Android: the
// versions to install (an environment each: GET /android/devices), and the device to start on
// it, by profile (its memory, CPUs, storage and screen); a computer's own profile can be made
// here (PUT /android/profiles/<id>). (ui/app.js loads the modules.)
import { $main, link, state } from "./core.js";
import { api, esc, toast } from "./helpers.js";
import { badge, btn, holdBtn, onNode, pageHead } from "./screentools.js";
import { acardHtml, afld } from "./addmachine.js";
import { envListHtml } from "./addimage.js";
import { dialog, field } from "./workbench.js";
import { waitJob } from "./disks.js";
import { refreshSoon } from "./theme.js";
import { newToolPicker, tpAsked, TP_VERSION, toolPickerHtml, wireToolPicker } from "./toolpicker.js";

const ICONS = {
  android: `<svg viewBox="0 0 24 24" aria-hidden="true"><rect x="6.5" y="2.5" width="11" height="19" rx="2.2"/><path d="M10.5 18.5h3"/></svg>`,
  env: `<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 3l8 4.5v9L12 21l-8-4.5v-9z"/><path d="M4 7.5l8 4.5 8-4.5M12 12v9"/></svg>`,
  tools: `<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M14.5 6.5a4 4 0 0 0-5.3 5.3L3.5 17.5l3 3 5.7-5.7a4 4 0 0 0 5.3-5.3l-2.6 2.6-2.4-.6-.6-2.4z"/></svg>`,
  small: `<svg viewBox="0 0 24 24" aria-hidden="true"><rect x="8" y="5" width="8" height="14" rx="1.8"/><path d="M11 16.5h2"/></svg>`,
  tablet: `<svg viewBox="0 0 24 24" aria-hidden="true"><rect x="2.5" y="5" width="19" height="14" rx="2.2"/><path d="M19 10.5v3"/></svg>`,
  fold: `<svg viewBox="0 0 24 24" aria-hidden="true"><rect x="3" y="4.5" width="18" height="15" rx="2.2"/><path d="M12 4.5v15" stroke-dasharray="1.6 1.6"/></svg>`,
  custom: `<svg viewBox="0 0 24 24" aria-hidden="true"><rect x="6.5" y="2.5" width="11" height="19" rx="2.2" stroke-dasharray="2.4 2"/><path d="M12 8.5v7M8.5 12h7"/></svg>`,
};
// Device definitions the emulator has (avdmanager list device), offered for a profile of one's own.
const DEFINITIONS = ["pixel_9", "pixel_9_pro", "pixel_9_pro_xl", "pixel_9_pro_fold", "pixel_8", "pixel_7", "pixel_6",
  "pixel_6a", "pixel_4a", "small_phone", "medium_phone", "pixel_fold", "foldable_4_3", "small_tablet", "medium_tablet",
  "pixel_tablet", "desktop_small", "desktop_medium"];
const PROFILE_ICON = { "small-phone": "small", tablet: "tablet", foldable: "fold" };
const blankCustom = () => ({ id: "", device: "pixel_9", memory: "2560", cpus: "4", storage: "8", screen: "", density: "" });
const ae = { kind: "android", opts: null, dev: null, apis: new Set(), api: 0, profile: "phone", custom: blankCustom(),
  start: true, keep: true, env: "", ps: null, filter: "", busy: false, step: "source" };
// The steps of each kind, in order: [key, label].
const STEPS = {
  android: [["source", "Start from"], ["versions", "Versions"], ["device", "Device"]],
  env: [["source", "Start from"], ["env", "Environment"], ["tools", "More toolsets"]],
  tools: [["source", "Start from"], ["tools", "Toolsets"]],
};
const KIND_LABEL = { android: "Android devices", env: "A named environment", tools: "Toolsets" };

const GB = (mb) => `${(mb / 1024).toFixed(mb % 1024 ? 1 : 0)} GB`;
const androidWhy = () => ae.opts?.toolsets.find((t) => t.id === "android-emulator")?.why || "";
const installed = (api) => Boolean(ae.dev?.versions.find((v) => v.api === api)?.env);
const versionName = (api) => ae.dev?.versions.find((v) => v.api === api)?.name || `API ${api}`;

// This computer's own licence acceptances, for a node's build to use (never another's it was given).
export async function broughtLicences() {
  if (!state.where) return undefined;
  const lic = await api("/licenses", { where: "" }).catch(() => null);
  return Object.fromEntries((lic?.licenses || []).filter((l) => l.accepted && l.state)
    .map((l) => [l.id, { version: l.accepted_version, accepted: l.accepted }]));
}

// A node's presets, with this computer's lab presets it has no own one of: those are sent with the
// start (labSent), and the node uses them as the lab's.
const labSent = {};
const lvlOf = (p) => p.level || (p.builtin ? "builtin" : "computer");          // an older node's: no level
export async function devicesAt(where = state.where) {
  const dev = await api("/android/devices", { where }).catch(() => null);
  if (!where || !dev) return dev;
  const mine = await api("/android/devices", { where: "" }).catch(() => null);
  for (const p of (mine?.profiles || []).filter((x) => x.level === "lab" && !x.from)) {
    const i = dev.profiles.findIndex((x) => x.id === p.id);
    if (i >= 0 && dev.profiles[i].level === "computer") continue;
    const sent = { ...p, from: "this computer", builtin: false };
    if (i >= 0) dev.profiles[i] = sent; else dev.profiles.push(sent);
    labSent[p.id] = Object.fromEntries(["device", "memory", "cpus", "storage", "width", "height", "density", "label", "note"].filter((k) => p[k] !== undefined && p[k] !== "").map((k) => [k, p[k]]));
  }
  return dev;
}

export async function viewAddEnv(pick = "") {
  const [opts, dev] = await Promise.all([api("/hostenvs/options"), devicesAt()]);
  const catalog = await api(`/toolsets?family=${encodeURIComponent(opts.family)}`);
  const ps = newToolPicker(render);
  Object.assign(ps, { catalog, family: opts.family, host: true, check: checkTools });
  Object.assign(ae, { opts, dev, ps, filter: "", busy: false, custom: blankCustom(), profile: "phone", start: true, keep: true,
    step: pick ? "" : "source" });
  const named = opts.envs.find((x) => x.name === pick);
  ae.kind = pick === "android-emulator" ? "android" : named || !pick ? "env" : "tools";
  ae.env = named && pick !== "android-emulator" ? pick : "";
  const def = dev?.versions.find((v) => v.default)?.api;
  ae.apis = new Set(def && !installed(def) ? [def] : []);
  ae.api = def || 0;
  // An environment named (its row's Install on this computer): its own step next.
  if (!ae.step) ae.step = STEPS[ae.kind][1][0];
  state.refresh = () => {};                // a form: not redrawn by the node's events
  render();
}

// The page again, keeping the focus (and the caret) of the field being typed in.
function render() {
  const f = document.activeElement, id = f?.id, at = f?.selectionStart;
  const steps = STEPS[ae.kind];
  if (!steps.some(([k]) => k === ae.step)) ae.step = "source";
  const tabs = steps.map(([k, l], i) => `<button type="button" role="tab" data-aestep="${k}" class="${k === ae.step ? "on" : ""}" aria-selected="${k === ae.step}">
    <span class="anum">${i + 1}</span><span>${esc(l)}</span></button>`).join("");
  $main.innerHTML = `<a class="back" href="${link("machines/physical")}">← Physical</a>${pageHead("Add an environment", { small: onNode() || "on this computer" })}
    <div class="addpage startpage aepage">
      <div class="sttabrow"><nav class="ptabs sttabs" role="tablist" aria-label="Steps">${tabs}</nav>
        <div class="stbar">${bar()}</div></div>
      <div class="stmsgline"><span class="stchips">${chips()}</span><span class="muted st-msg">${esc(summary().info)}</span><span class="stnav">${nav()}</span></div>
      <div class="stpane">${pane()}</div>
    </div>`;
  const pick = $main.querySelector(".aepick");
  if (pick) {
    pick.innerHTML = toolPickerHtml(ae.ps);
    wireToolPicker(pick, ae.ps);
    checkTools();
  }
  if (id) {
    const el = document.getElementById(id);
    el?.focus();
    if (el && at != null && el.setSelectionRange) el.setSelectionRange(at, at);
  }
  wire();
}

// The step shown: its cards.
function pane() {
  if (ae.step === "source") return startCard();
  if (ae.kind === "android") return ae.step === "versions" ? versionsCard() : deviceCard();
  if (ae.step === "env") return envCard();
  return toolsCard();
}

// Whether a step has what it needs (Next stands out once it has).
function stepOk(k) {
  if (k === "source") return ae.kind !== "android" || (!androidWhy() && Boolean(ae.dev));
  if (k === "versions") return canStart().length > 0;
  if (k === "device") return ae.profile !== "+" || /^[a-z0-9][a-z0-9-]{0,31}$/.test(ae.custom.id);
  if (k === "env") return Boolean(ae.env);
  if (k === "tools") return ae.kind === "env" || plan().tools.length > 0;
  return true;
}

function nav() {
  const ks = STEPS[ae.kind].map(([k]) => k), i = ks.indexOf(ae.step);
  const next = STEPS[ae.kind][i + 1];
  return `<button type="button" data-aestep="${ks[i - 1] || ""}"${i > 0 ? "" : " disabled"}>← Back</button>
    ${next ? `<button type="button" data-aestep="${next[0]}"${stepOk(ae.step) ? ' class="primary"' : ""} title="${esc(next[1])}">Next →</button>` : ""}`;
}

// Under the tabs: what's decided so far, a chip each (a click goes to its step).
function chips() {
  const chip = (k, t, title = t) => `<button type="button" class="stchip" data-aestep="${k}" title="${esc(title)}">${esc(t)}</button>`;
  const out = [chip("source", KIND_LABEL[ae.kind])];
  if (ae.kind === "android" && ae.dev) {
    const { todo } = plan();
    if (todo.length) out.push(chip("versions", todo.map(versionName).join(", "), "To install"));
    const pl = ae.profile === "+" ? ae.custom.id || "custom" : ae.dev.profiles.find((p) => p.id === ae.profile)?.label || ae.profile;
    if (ae.start && ae.api) out.push(chip("device", `${versionName(ae.api)} · ${pl}`, "The device to start"));
  } else if (ae.kind === "env" && ae.env) {
    out.push(chip("env", ae.env));
  }
  const tools = ae.kind === "android" ? [] : plan().tools;
  if (tools.length) out.push(chip("tools", tools.length <= 2 ? tools.join(", ") : `${tools.length} toolsets`, tools.join(", ")));
  return out.join("");
}

// The action beside the tabs: its label, whether it can go, and what it will do.
function summary() {
  if (ae.kind === "android") {
    const { todo, start } = plan();
    const pl = ae.profile === "+" ? ae.custom.id || "a custom profile" : ae.dev?.profiles.find((p) => p.id === ae.profile)?.label || ae.profile;
    return { info: [todo.length ? `Installs ${todo.map(versionName).join(", ")} (about ${todo.length * 9} GB)` : "",
      start ? `${todo.length ? "then starts" : "Starts"} ${versionName(start.api)} · ${pl}` : ""].filter(Boolean).join(", ") || "Nothing chosen yet",
    label: todo.length ? (start ? "Install and start" : "Install") : "Start the device",
    ok: !androidWhy() && Boolean(ae.dev) && Boolean(todo.length || start) && stepOk("device") };
  }
  const tools = plan().tools;
  if (ae.kind === "env") {
    return { info: ae.env ? `Installs ${ae.env}${tools.length ? ` with ${tools.join(", ")}` : ""}` : "No environment chosen",
      label: "Install", ok: Boolean(ae.env) && !badVersion() };
  }
  return { info: tools.length ? `Installs ${tools.join(", ")}` : "No toolset chosen", label: "Install", ok: tools.length > 0 && !badVersion() };
}

function bar() {
  const { label, ok } = summary();
  return `${btn("Cancel", { href: link("machines/physical") })}${ok && !ae.busy ? btn(label, { aego: "1" }, "primary")
    : `<button type="button" class="primary" disabled>${esc(label)}</button>`}`;
}

function tile(attr, cur, v, icon, title, sub, eg = "", off = "") {
  return `<button type="button" class="atile${cur === v ? " on" : ""}" data-${attr}="${esc(v)}" aria-pressed="${cur === v}"${off ? ` disabled title="${esc(off)}"` : ""}>
    <span class="aticon">${ICONS[icon]}</span>
    <span class="attext"><strong>${esc(title)}</strong><span class="atsub">${esc(sub)}</span>${eg ? `<span class="ateg">${eg}</span>` : ""}</span>
    <span class="atcheck" aria-hidden="true"><svg viewBox="0 0 16 16"><path d="M3.5 8.5l3 3 6-7"/></svg></span></button>`;
}

// "Android 13 to 16": the versions the android-emulator toolset declares.
function versionSpan() {
  const vs = (ae.dev?.versions || []).map((v) => v.name);
  return vs.length > 1 ? `${vs[vs.length - 1]} to ${vs[0].replace(/^Android /, "")}` : vs[0] || "Android";
}

function startCard() {
  const why = androidWhy() || (ae.dev ? "" : "Android devices aren't available here");
  return acardHtml(1, "Start from", "", `<div class="atiles aetiles">
    ${tile("aekind", ae.kind, "env", "env", "A named environment", "Build tools that go together: android, c-cmake, python, ...")}
    ${tile("aekind", ae.kind, "tools", "tools", "Toolsets", "Tools chosen one by one, a version for any of them")}
    ${tile("aekind", ae.kind, "android", "android", "Android devices", "The emulator and Android versions, for devices on this computer", why ? esc(why) : `${esc(versionSpan())}, phones, tablets and foldables`)}</div>`);
}

// ---- Android ---------------------------------------------------------------------------------------

// The versions there are, installed ones first, and those ticked to install.
function canStart() {
  return [...new Set([...(ae.dev?.versions || []).filter((v) => v.env).map((v) => v.api), ...ae.apis])].sort((a, b) => b - a);
}

function versionsCard() {
  const why = androidWhy();
  if (why || !ae.dev) {
    return acardHtml(2, "Android versions", "", `<p class="muted">${esc(why || "This computer's wjtestd has no Android devices yet (an older version).")}</p>`);
  }
  // One installed: marked so, with Remove (no checkbox: this step picks what to install).
  // Another: a checkbox, ticked to install it.
  const rows = ae.dev.versions.map((v) => {
    const head = `<strong>${esc(v.name)}</strong> <span class="muted">API ${v.api}</span>${v.default ? ` ${badge("default", "")}` : ""}`;
    if (v.env) {
      return `<div class="trow aeinst"><span class="aeok" aria-hidden="true"><svg viewBox="0 0 16 16"><path d="M3.5 8.5l3 3 6-7"/></svg></span>
        <span class="tname">${head}<small>${esc(v.env)}</small></span>
        <span class="tpk aeinstacts"><span class="aeinstd">Installed</span>${holdBtn("Remove", { aevrm: v.env,
          title: `Removes ${v.name}'s environment (about 9 GB); refused while a device runs from it.` })}</span></div>`;
    }
    const on = ae.apis.has(v.api);
    return `<label class="trow${on ? " on" : ""}"><input type="checkbox" data-aeapi="${v.api}"${on ? " checked" : ""}>
      <span class="tname">${head}<small>the emulator and a Google APIs system image, about 9 GB</small></span><span class="tpk"></span></label>`;
  }).join("");
  return `${acardHtml(2, "Android versions", "",
    `<div class="tlist">${rows}</div>
    <label class="opt aekeep"><input type="checkbox" id="ae-keep"${ae.keep ? " checked" : ""}> Keep the environments (never removed by Clean up)</label>`)}`;
}

function deviceCard() {
  if (androidWhy() || !ae.dev) return versionsCard();
  const can = canStart();
  if (!can.includes(ae.api)) ae.api = can[0] || 0;
  return `${acardHtml(3, "Device", "", `
      <div class="atiles aeprofiles">${ae.dev.profiles.map(profileTile).join("")}
        ${ae.dev.can_edit ? tile("aeprof", ae.profile, "+", "custom", "Custom…", "A profile of this computer's own: its device definition, memory, CPUs, storage and screen") : ""}</div>
      ${ae.profile === "+" ? customFields() : profileNote()}
      <div class="afields aestart">
        ${afld("Start on", `<select id="ae-api"${can.length ? "" : " disabled"}>${can.map((a) => `<option value="${a}"${a === ae.api ? " selected" : ""}>${esc(versionName(a))}${installed(a) ? "" : " (when installed)"}</option>`).join("") || "<option>no version chosen</option>"}</select>`)}
      </div>
      <label class="opt"><input type="checkbox" id="ae-start"${ae.start ? " checked" : ""}${can.length ? "" : " disabled"}> Start a device when installed
        <small class="muted">headless, held by this user; its screen is on Running</small></label>`)}`;
}

function profileTile(p) {
  const free = ae.dev.free_mb;
  const tight = free != null && free < p.need_mb ? ` · <span class="warn">${GB(free)} free</span>` : "";
  const screen = p.width ? ` · ${p.width} × ${p.height}` : "";
  return tile("aeprof", ae.profile, p.id, PROFILE_ICON[p.id] || "android", p.label + ({ computer: " (this computer's)", lab: " (the lab's)" }[lvlOf(p)] || ""), p.note || p.device,
    `${GB(p.memory)} · ${p.cpus} CPU${p.cpus === 1 ? "" : "s"} · ${p.storage} GB${screen} · needs about ${GB(p.need_mb)}${tight}`);
}

function profileNote() {
  const p = ae.dev.profiles.find((x) => x.id === ae.profile);
  if (!p) return "";
  const made = p.id === "phone" ? "The environment's own device: made with it." : "Made the first time it starts on a version (about a minute), then it starts in seconds too.";
  return `<p class="muted anote">${esc(made)}${lvlOf(p) === "computer" && ae.dev.can_edit ? ` ${btn("Remove this profile", { aeprofrm: p.id })}` : ""}</p>`;
}

function customFields() {
  const c = ae.custom;
  const inp = (k, attrs = "") => `<input id="ae-c-${k}" class="text" autocomplete="off" value="${esc(c[k])}" ${attrs}>`;
  return `<div class="ainset aecustom"><div class="afields">
    ${afld("Name", inp("id", 'placeholder="my-phone" pattern="[a-z0-9][a-z0-9-]{0,31}"'), "lower-case letters, digits and -")}
    ${afld("Device definition", inp("device", 'list="ae-defs" spellcheck="false"') + `<datalist id="ae-defs">${DEFINITIONS.map((d) => `<option value="${d}">`).join("")}</datalist>`, "its screen and frame")}
    ${afld("Memory (MB)", inp("memory", 'inputmode="numeric"'))}
    ${afld("CPUs", inp("cpus", 'inputmode="numeric"'))}
    ${afld("Storage (GB)", inp("storage", 'inputmode="numeric"'))}
    ${afld("Screen", inp("screen", 'placeholder="the definition\'s"'), "width × height in pixels, e.g. 1080x2400")}
    ${afld("Density (dpi)", inp("density", 'inputmode="numeric" placeholder="the definition\'s"'))}
  </div></div>`;
}

// ---- a named environment, toolsets --------------------------------------------------------------------

function envCard() {
  return `${acardHtml(2, "Environment", "", `
      <div class="tbar"><input id="ae-filter" class="text" type="search" autocomplete="off" spellcheck="false" placeholder="Find an environment" value="${esc(ae.filter)}"></div>
      <div class="tlist bprows envrows">${envRows()}</div>`)}`;
}
const envRows = () => envListHtml(ae.opts.envs, { cur: ae.env, filter: ae.filter, catalog: ae.ps?.catalog || [], why: (x) => x.why, attr: "aeenv", off: "Not on this computer" });

function toolsCard() {
  const card = ae.kind === "env"
    ? acardHtml(3, "More toolsets", "", '<div class="aepick"></div>')
    : acardHtml(2, "Toolsets", "", '<div class="aepick"></div>');
  return `${card}${optsCard(ae.kind === "env" ? 4 : 3)}`;
}

// A version typed that isn't one: said in the picker, and nothing is installed.
function badVersion() {
  const ps = ae.ps;
  return Object.entries(ps.pins || {}).find(([id, v]) => ps.chosen.has(id) && v && !TP_VERSION.test(v));
}
function checkTools() {
  const bad = badVersion();
  const el = $main.querySelector(".aepick .tpno");
  if (el) el.innerHTML = bad ? `${badge("problem", "bad")} ${esc(`${bad[0]}: "${bad[1]}" isn't a version (4.4.2, or 4.4.* for the newest 4.4)`)}` : "";
  const go = $main.querySelector("[data-aego]");
  if (go) go.disabled = Boolean(bad);
}

function optsCard(n) {
  return acardHtml(n, "Keep", "", `<label class="opt"><input type="checkbox" id="ae-keep"${ae.keep ? " checked" : ""}> Keep it (never removed by Clean up)</label>`);
}

// ---- the footer, and what it does -----------------------------------------------------------------------

function plan() {
  if (ae.kind === "android") {
    const todo = [...ae.apis].filter((a) => !installed(a)).sort((a, b) => b - a);
    const start = ae.start && ae.api ? { api: ae.api, profile: ae.profile } : null;
    return { todo, start };
  }
  return { tools: tpAsked(ae.ps) };
}

async function saveCustom() {
  const c = ae.custom;
  const [w, h] = c.screen ? c.screen.toLowerCase().split(/[x×*\s]+/) : ["", ""];
  const p = await api(`/android/profiles/${encodeURIComponent(c.id)}`, { method: "PUT",
    body: { device: c.device, memory: c.memory, cpus: c.cpus, storage: c.storage, width: w || "", height: h || "", density: c.density } });
  return p.id;
}

async function go() {
  ae.busy = true;
  render();
  try {
    const licenses = await broughtLicences();
    const lic = licenses ? { licenses } : {};
    if (ae.kind !== "android") {
      const toolsets = plan().tools;
      // A node's build: the toolsets of this computer's own it needs go with it (reviewed here first).
      const defs = state.where && toolsets.length ? await api(`/toolsets/bundle?ids=${encodeURIComponent(toolsets.map((t) => t.split("=")[0]).join(","))}`, { where: "" }) : {};
      const own = Object.keys(defs || {}).length ? { toolsets_defs: defs } : {};
      const body = ae.kind === "env" ? { env: ae.env, toolsets, keep: ae.keep, ...lic, ...own } : { env: "", toolsets, keep: ae.keep, ...lic, ...own };
      const job = await api("/hostenvs", { method: "POST", body });
      toast(`installing ${ae.kind === "env" ? ae.env : toolsets.join(" ")} (${job.id})`);
      location.hash = link("machines/physical");
      return;
    }
    const { todo, start } = plan();
    let profile = ae.profile;
    if (profile === "+") {
      if (!/^[a-z0-9][a-z0-9-]{0,31}$/.test(ae.custom.id)) throw new Error("the profile's name: lower-case letters, digits and -");
      profile = await saveCustom();
      toast(`profile ${profile} saved`);
    }
    const jobs = {};
    for (const a of todo) {
      const spec = ae.dev.versions.find((v) => v.api === a)?.spec || "android-emulator";
      const job = await api("/hostenvs", { method: "POST", body: { env: spec, toolsets: [], keep: ae.keep, ...lic } });
      jobs[a] = job.id;
      toast(`installing ${versionName(a)} (${job.id})`);
    }
    location.hash = link("machines/physical");
    if (start) startAfter(start.api, profile, jobs[start.api]);
  } catch (e) {
    toast(e.message, true);
    ae.busy = false;
    if ($main.querySelector(".addpage")) render();
  }
}

// The device started once its version's environment is installed (its job done), as the page
// that asked has moved on: said in toasts.
async function startAfter(api_, profile, job) {
  const where = state.where;
  if (job) {
    const j = await waitJob(job, null, where);
    if (j.state !== "done") { toast(`${versionName(api_)} wasn't installed (${j.state}): no device started`, true); return; }
  }
  await startDevice(api_, profile, where);
}

// Devices being started (a start takes from seconds to a minute): Physical shows each under its
// environment (env: its name) on its computer (where) while it boots.
export const starting = [];

export async function startDevice(api_, profile = "", where = state.where, kept = "", env = "") {
  const device = `android-${api_}${profile && profile !== "phone" ? `:${profile}` : ""}`;
  const one = { env, where: where || "", label: kept || device, kept, device, profile };
  starting.push(one);
  refreshSoon(0);
  try {
    const presets = where && labSent[profile] ? { [profile]: labSent[profile] } : null;
    const r = await api("/host-devices", { method: "POST", body: { device, ...(kept ? { kept } : {}), ...(presets ? { presets } : {}) }, where });
    toast(r.serial ? `${kept || r.device || device}: ${r.serial}, booted in ${r.boot_s} s`
      : `${kept || device}: waiting for ${r.waiting || "its turn"}; it starts then`);
  } catch (e) { toast(e.message, true); }
  starting.splice(starting.indexOf(one), 1);
  refreshSoon(0);
}

// Physical's Start… on an Android environment: the version, the profile, and whether it's a
// kept device (its state saved between starts, under a name).
export async function startDeviceDialog(api_) {
  const dev = await devicesAt();
  if (!dev) { toast("this computer's wjtestd has no device profiles yet", true); return; }
  const free = dev.free_mb;
  const opts = dev.profiles.map((p) => `<option value="${esc(p.id)}"${free != null && free < p.need_mb ? " disabled" : ""}>${esc(p.label)}: ${esc(GB(p.memory))}, ${p.cpus} CPUs${p.width ? `, ${p.width} × ${p.height}` : ""}${free != null && free < p.need_mb ? ` (needs ${GB(p.need_mb)}; ${GB(free)} free)` : ""}</option>`).join("");
  const vers = dev.versions.filter((v) => v.env);
  const f = await dialog("Start a device", `
    ${field("Android", `<select name="api">${vers.map((v) => `<option value="${v.api}"${v.api === api_ ? " selected" : ""}>${esc(v.name)} (API ${v.api})</option>`).join("")}</select>`)}
    ${field("Profile", `<select name="profile">${opts}</select>`, "A profile other than Phone is made at its first start on a version (about a minute).")}
    <label class="opt"><input type="checkbox" name="keep" id="sd-keep"> Keep it</label>
    <div id="sd-name" hidden>${field("Name", '<input name="name" pattern="[a-z0-9][a-z0-9-]{0,31}" autocomplete="off" placeholder="my-phone">',
    "Lower-case letters, digits and -.")}</div>`,
  { submit: "Start", onOpen: (dlg) => {
    const box = dlg.querySelector("#sd-keep"), name = dlg.querySelector("#sd-name"), inp = name.querySelector("input");
    box.addEventListener("change", () => { name.hidden = !box.checked; inp.required = box.checked; if (box.checked) inp.focus(); });
  } });
  if (!f) return;
  const keep = f.keep === true || f.keep === "on";
  startDevice(Number(f.api), f.profile, state.where, keep ? f.name : "", vers.find((v) => v.api === Number(f.api))?.env || "");
}

function wire() {
  const root = $main.querySelector(".addpage");
  if (!root) return;
  root.addEventListener("click", async (ev) => {
    const b = ev.target.closest("[data-aestep],[data-aekind],[data-aeprof],[data-aeenv],[data-aego],[data-aeprofrm],[data-aevrm]");
    if (!b || b.disabled) return;
    if (b.dataset.aevrm) {
      try {
        await api(`/hostenvs/${encodeURIComponent(b.dataset.aevrm)}`, { method: "DELETE" });
        toast(`removed ${b.dataset.aevrm}`);
        ae.dev = await devicesAt();
        render();
      } catch (e) { toast(e.message, true); }
      return;
    }
    if (b.dataset.aestep) { ae.step = b.dataset.aestep; render(); window.scrollTo({ top: 0 }); }
    else if (b.dataset.aekind) { ae.kind = b.dataset.aekind; render(); }
    else if (b.dataset.aeprof) { ae.profile = b.dataset.aeprof; render(); }
    else if (b.dataset.aeenv) { ae.env = b.dataset.aeenv; render(); }
    else if (b.dataset.aeprofrm) {
      try {
        await api(`/android/profiles/${encodeURIComponent(b.dataset.aeprofrm)}`, { method: "DELETE" });
        ae.dev = await devicesAt();
        ae.profile = "phone";
        render();
      } catch (e) { toast(e.message, true); }
    } else if (b.dataset.aego) await go();
  });
  root.addEventListener("change", (ev) => {
    const t = ev.target;
    if (t.dataset.aeapi) { const a = Number(t.dataset.aeapi); if (t.checked) ae.apis.add(a); else ae.apis.delete(a); render(); }
    else if (t.id === "ae-api") { ae.api = Number(t.value); render(); }
    else if (t.id === "ae-start") { ae.start = t.checked; render(); }
    else if (t.id === "ae-keep") ae.keep = t.checked;
  });
  root.addEventListener("input", (ev) => {
    const t = ev.target;
    if (t.id === "ae-filter") { ae.filter = t.value; render(); }
    else if (t.id?.startsWith("ae-c-")) {
      ae.custom[t.id.slice(5)] = t.value.trim();
      if (t.id === "ae-c-id") render();             // its name decides whether Install can go
    }
  });
}
