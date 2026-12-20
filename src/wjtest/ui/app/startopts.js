// wjtest's web UI: Start's Options for a build: its sections, each system's
// tabs, the steps, Try it and a pack's files; and the form's fields to and from a recipe.
// (ui/app.js loads the modules; start.js draws them and handles their events.)
import { esc } from "./helpers.js";
import { listOf } from "./dockerparts.js";
import { infoTip } from "./screentools.js";
import { field } from "./workbench.js";

export const OSES = [["linux", "Linux"], ["macos", "macOS"], ["windows", "Windows"]];
const OS_TABS = [["all", "All"], ...OSES];

// The sections, as the Blueprints page has its files: [key, title, what it is].
export const RUN_OPT_SECS = [
  ["build", "Build and test", "What runs in each machine, in the repository's folder: one command, or steps, each with its own shell and systems. A system's tab: where it differs."],
  ["packages", "Tools and packages", "wjtest's toolsets (go, node=22.*, rust, msvc2022…), the system's packages and a setup. Kept with the machine's image: done once, not on every run."],
  ["artifacts", "Artifacts", "Files copied back with the results, and which one Try it installs on each system."],
  ["try", "Install check", "After the build, with nobody at the screen: what it made, installed on a fresh machine without the build's tools, started, its window waited for, a screenshot; the machine released after. To try it interactively: Try it, on the run's page."],
  ["variables", "Variables", "Environment variables, and parameters: {name} in the other fields."],
  ["run", "Run", "How long it may take, what's kept when it fails, the source's extras, and what a machine needs."],
  ["files", "Files", "The pack's own files: scripts its steps run, files they need. A recipe with files is saved as a folder (a pack)."],
  ["file", "As a file", "What Save recipe writes, under the recipe's name: wjtest's own folder of recipes (a pack's folder when it has files). Nothing is written until it's saved."],
  ["cli", "As a command", "The same run from a terminal: wjtest run with these options."],
];
const STEP_SHELLS = [["", "default"], ["sh", "sh"], ["bash", "bash"], ["pwsh", "PowerShell"], ["msys2", "MSYS2 (Windows)"],
  ["vsdev", "PowerShell + MSVC (Windows)"], ["cmd", "cmd (Windows)"]];
const STEP_OSES = [["", "every system"], ["linux", "Linux"], ["macos", "macOS"], ["windows", "Windows"], ["linux,macos", "Linux and macOS"]];

export const pkText = (p) => (!p ? "" : Array.isArray(p) ? p.join(", ") : typeof p === "object" ? Object.entries(p).map(([k, v]) => `${k}=${[v].flat().join(",")}`).join(" ") : String(p));
export const envTextOf = (env) => (typeof env === "string" ? env : Object.entries(env || {}).map(([k, v]) => `${k}=${v}`).join("\n"));
const per = (v, os) => (v && typeof v === "object" && !Array.isArray(v) ? v[os] : v);
const tsText = (t) => [t || []].flat().join(", ");

// A recipe (or a run's options) as the form's fields: each system's command, toolsets, setup,
// install and app in a field of its own; the rest as they are.
export function formFields(r) {
  const oso = r.on_os || {}, f = {};
  for (const [os] of OSES) {
    const t = oso[os] || {};
    if (os !== "windows") f[`command_${os}`] = t.command || "";
    f[`toolsets_${os}`] = t.toolsets ? tsText(t.toolsets) : t.toolsets_add ? `+${tsText(t.toolsets_add)}` : "";
    const inst = (r.install || {})[os];
    f[`install_${os}`] = typeof inst === "object" && inst ? inst.file || "" : inst || "";
    f[`try_app_${os}`] = per((r.try || {}).app, os) || "";
  }
  f.install_android = typeof (r.install || {}).android === "string" ? r.install.android : "";   // an APK's (no field: from the Plan or the run)
  const iw = (r.install || {}).windows;
  f.install_args_windows = typeof iw === "object" && iw ? iw.args || "" : "";
  f.setup_macos = oso.macos?.setup || "";
  f.toolsets = tsText(r.toolsets);
  const t = r.try || {};
  f.try_args = [per(t.args, "linux") || per(t.args, "windows") || []].flat().join(" ");
  f.try_window = per(t.window, "linux") || per(t.window, "windows") || "";
  f.try_wait = t.wait || "";
  f.try_screenshot = t.screenshot !== false;
  f.try_on = [(r.stages || {}).try || []].flat().join(", ");
  f.params = envTextOf(r.params);
  f.dir = r.dir || "";
  f.submodules = r.submodules !== false;
  f.lfs = !!r.lfs;
  f.needs_memory = (r.needs || {}).memory || "";
  f.needs_cpus = (r.needs || {}).cpus ? String(r.needs.cpus) : "";
  f.steps = (r.steps || []).map((s) => ({ ...s }));
  return f;
}

// The form's fields back as a recipe's keys (what /runs/start and PUT /recipes take beside the
// old ones): base, the recipe it came from, keeps what the form doesn't show (a family's table,
// a step's env).
export function recipeKeys(o, base = {}) {
  const out = {}, oso = {}, bo = JSON.parse(JSON.stringify(base.on_os || {}));
  for (const [k, v] of Object.entries(bo)) if (!OSES.some(([os]) => os === k)) oso[k] = v;
  for (const [os] of OSES) {
    const t = { ...(bo[os] || {}) };
    delete t.command; delete t.toolsets; delete t.toolsets_add;
    if (os !== "linux") delete t.setup;
    if (os === "windows") delete t.command;          // Windows' command and setup: command_windows, setup_windows
    const cmd = os === "windows" ? "" : String(o[`command_${os}`] || "").trim();
    if (cmd && !o.steps?.length) t.command = cmd;
    const ts = String(o[`toolsets_${os}`] || "").trim();
    if (ts.startsWith("+")) t.toolsets_add = listOf(ts.slice(1).replace(/\s+/g, ","));
    else if (ts) t.toolsets = listOf(ts.replace(/\s+/g, ","));
    if (os === "macos" && String(o.setup_macos || "").trim()) t.setup = o.setup_macos.trim();
    if (Object.keys(t).length) oso[os] = t;
  }
  if (Object.keys(oso).length) out.on_os = oso;
  const ts = listOf(String(o.toolsets || "").replace(/\s+/g, ","));
  if (ts.length) out.toolsets = ts;
  if (o.steps?.length) out.steps = o.steps.map((s) => Object.fromEntries(Object.entries(s).filter(([, v]) => v !== "" && v != null && v !== false)));
  const params = {};
  String(o.params || "").split("\n").map((x) => x.trim()).filter((x) => x.includes("=") && !x.startsWith("#"))
    .forEach((x) => { params[x.slice(0, x.indexOf("=")).trim()] = x.slice(x.indexOf("=") + 1).trim(); });
  if (Object.keys(params).length) out.params = params;
  const install = { ...(base.install || {}) };
  for (const [os] of OSES) {
    const file = String(o[`install_${os}`] || "").trim(), args = os === "windows" ? String(o.install_args_windows || "").trim() : "";
    if (args) install[os] = { ...(file ? { file } : {}), args };
    else if (file) install[os] = file;
    else delete install[os];
  }
  if (String(o.install_android || "").trim()) install.android = o.install_android.trim();
  if (Object.keys(install).length) out.install = install;
  const tr = { ...(base.try || {}) }, app = {};
  for (const [os] of OSES) if (String(o[`try_app_${os}`] || "").trim()) app[os] = o[`try_app_${os}`].trim();
  if (Object.keys(app).length) tr.app = app; else delete tr.app;
  const args = String(o.try_args || "").trim();
  if (args) tr.args = args.match(/"[^"]*"|\S+/g).map((a) => a.replace(/^"|"$/g, "")); else delete tr.args;
  for (const [k, f] of [["window", "try_window"], ["wait", "try_wait"]]) { const v = String(o[f] || "").trim(); if (v) tr[k] = v; else delete tr[k]; }
  if (o.try_screenshot === false) tr.screenshot = false; else delete tr.screenshot;
  if (Object.keys(tr).length) out.try = tr;
  const stages = { ...(base.stages || {}) }, on = listOf(o.try_on || "");
  if (on.length) stages.try = on; else delete stages.try;
  if (Object.keys(stages).length) out.stages = stages;
  if (String(o.dir || "").trim()) out.dir = o.dir.trim();
  if (o.submodules === false) out.submodules = false;
  if (o.lfs) out.lfs = true;
  const needs = { ...(base.needs || {}) };
  if (String(o.needs_memory || "").trim()) needs.memory = o.needs_memory.trim(); else delete needs.memory;
  if (Number(o.needs_cpus)) needs.cpus = Number(o.needs_cpus); else delete needs.cpus;
  if (Object.keys(needs).length) out.needs = needs;
  return out;
}

// The steps from their fields (into o.steps, each keeping the keys it has that aren't shown).
export function readSteps(card, o) {
  const steps = (o.steps || []).map((s) => ({ ...s }));
  card.querySelectorAll("[data-stepf]").forEach((el) => {
    const [i, k] = el.dataset.stepf.split(":"), s = steps[Number(i)];
    if (!s) return;
    if (k === "cache") { if (el.checked) s.cache = "layer"; else delete s.cache; return; }
    if (k === "continue") { if (el.checked) s.continue = true; else delete s.continue; return; }
    if (k === "os") { const v = el.value; if (!v) delete s.os; else s.os = v.includes(",") ? v.split(",") : v; return; }
    if (el.value) s[k] = el.value; else if (k !== "run") delete s[k]; else s.run = "";
  });
  o.steps = steps;
}

// Each section's line in the list: [text, "set" | "bad" | "warn" | ""].
export function runOptSums(o, picks, files = []) {
  // A script's first line that says something (not set -e, a comment, if ($LASTEXITCODE)…).
  const first = (t) => { const l = String(t || "").split("\n").map((x) => x.trim()).filter(Boolean);
    return l.find((x) => !/^(set -|#|if \(\$LASTEXITCODE\))/.test(x)) || l[0] || ""; };
  const few = (l, none) => (!l.length ? [none, ""] : [l.length > 3 ? `${l.slice(0, 3).join(", ")} +${l.length - 3}` : l.join(", "), "set"]);
  const pk = listOf(pkText(o.packages).replace(/\s+/g, ","));
  const vars = envTextOf(o.env).split("\n").map((x) => x.trim()).filter((x) => x && !x.startsWith("#"));
  const params = String(o.params || "").split("\n").filter((x) => x.includes("="));
  const oses = new Set(picks.map((p) => (/windows/i.test(p.machine) ? "windows" : /mac/i.test(p.machine) ? "macos" : "linux")));
  const cmds = { all: o.command, linux: o.command_linux, macos: o.command_macos, windows: o.command_windows };
  const per = OSES.filter(([k]) => String(cmds[k] || "").trim()).map(([, t]) => t);
  const steps = o.steps || [];
  const missing = !steps.length && !String(o.command || "").trim() && [...oses].some((k) => !String(cmds[k] || "").trim());
  const ts = listOf(String(o.toolsets || "").replace(/\s+/g, ","));
  const tsOs = OSES.filter(([k]) => String(o[`toolsets_${k}`] || "").trim()).map(([, t]) => t);
  const run = [o.timeout && `${String(o.timeout).trim()} limit`, o.keep ? "kept open" : o.keep_failed && "keeps failed", listOf(o.images).length && `+${listOf(o.images).length} image${listOf(o.images).length === 1 ? "" : "s"}`,
    o.dir && `in ${o.dir}`, o.submodules === false && "no submodules", o.lfs && "lfs", (o.needs_memory || o.needs_cpus) && "needs"].filter(Boolean);
  const apps = OSES.filter(([k]) => String(o[`try_app_${k}`] || "").trim()).map(([, t]) => t);
  const tryOn = listOf(o.try_on || ""), inst = [...OSES.filter(([k]) => String(o[`install_${k}`] || "").trim()).map(([, t]) => t),
    ...(String(o.install_android || "").trim() ? ["Android"] : [])];
  const tryish = apps.length || tryOn.length || inst.length || String(o.try_window || "").trim();
  return {
    build: steps.length ? [`${steps.length} step${steps.length === 1 ? "" : "s"}: ${steps.map((s) => s.name || "?").join(", ")}`, "set"]
      : String(o.command || "").trim() ? [first(o.command) + (per.length ? ` · ${per.join(", ")} own` : ""), "set"]
        : per.length ? [`${per.join(", ")} only`, missing ? "warn" : "set"] : ["needed: the command", "bad"],
    packages: ts.length || tsOs.length || pk.length || String(o.setup || "").trim() || String(o.setup_windows || "").trim() || String(o.setup_macos || "").trim()
      ? [[ts.length ? few(ts, "")[0] : tsOs.length ? `toolsets: ${tsOs.join(", ")}` : "", pk.length ? few(pk, "")[0] : "",
        (o.setup || o.setup_windows || o.setup_macos) ? "setup" : ""].filter(Boolean).join(" · "), "set"] : ["none", ""],
    artifacts: listOf(o.artifacts).length ? [few(listOf(o.artifacts), "")[0] + (inst.length ? ` · installs: ${inst.join(", ")}` : ""), "set"]
      : inst.length ? [`installs: ${inst.join(", ")}`, "set"] : ["none: only the results", ""],
    try: tryish ? [[apps.length ? `app: ${apps.join(", ")}` : "its installer's app", tryOn.length ? `on ${tryOn.length}` : ""].filter(Boolean).join(" · "), "set"]
      : ["off: build only", ""],
    variables: vars.length || params.length ? [[...params.map((x) => `{${x.split("=")[0].trim()}}`), ...vars.map((x) => x.split("=")[0])].join(", "), "set"] : ["none", ""],
    run: run.length ? [run.join(" · "), "set"] : ["defaults", ""],
    files: [files.length ? `${files.length} file${files.length === 1 ? "" : "s"}` : "none", files.length ? "set" : ""],
    cli: ["copy it to a terminal", ""],
  };
}

// A row of system tabs (one field per system below it, the others hidden).
function osTabs(group, cur, tabs, set = {}) {
  return `<div class="stos" role="tablist" aria-label="Systems">${tabs.map(([k, t]) => `<button type="button" role="tab" class="stostab${k === cur ? " on" : ""}${set[k] ? " set" : ""}"
    data-stos="${group}:${k}" aria-selected="${k === cur}">${esc(t)}</button>`).join("")}</div>`;
}
const osPane = (group, k, cur, body) => `<div class="stospane" data-stospane="${group}:${k}"${k === cur ? "" : " hidden"}>${body}</div>`;

function stepsHtml(steps) {
  const sel = (i, k, opts, v) => `<select data-stepf="${i}:${k}" aria-label="${k === "os" ? "Systems" : "Shell"}">${opts.map(([val, t]) => `<option value="${esc(val)}"${val === v ? " selected" : ""}>${esc(t)}</option>`).join("")}</select>`;
  return `<div class="ststeps">${steps.map((s, i) => `<div class="ststep">
      <div class="ststephead"><span class="ststepn">${i + 1}</span>
        <input data-stepf="${i}:name" value="${esc(s.name || "")}" placeholder="name" aria-label="Step name" autocomplete="off">
        ${sel(i, "os", STEP_OSES, [s.os || ""].flat().join(","))}${sel(i, "shell", STEP_SHELLS, s.shell || "")}
        <label class="ststepchk" title="Built into the machine's image with the packages: done once, not on every run (dependencies)"><input type="checkbox" data-stepf="${i}:cache"${s.cache ? " checked" : ""}> cached</label>
        <label class="ststepchk" title="When it fails, the steps after it still run; the run fails at the end"><input type="checkbox" data-stepf="${i}:continue"${s.continue ? " checked" : ""}> carry on</label>
        <span class="ststepacts"><button type="button" class="linkish" data-stepmv="${i}:-1" title="Up" aria-label="Up"${i ? "" : " disabled"}>↑</button><button
          type="button" class="linkish" data-stepmv="${i}:1" title="Down" aria-label="Down"${i < steps.length - 1 ? "" : " disabled"}>↓</button><button
          type="button" class="linkish" data-stepdel="${i}" title="Remove the step" aria-label="Remove the step">✕</button></span></div>
      ${s.script ? `<p class="muted ststepscript">runs <code>${esc(s.script)}</code> (the pack's: Files)</p>`
        : `<textarea data-stepf="${i}:run" rows="5" data-code="shell" placeholder="${i ? "ctest --test-dir build" : "cmake -B build && cmake --build build"}">${esc(s.run || "")}</textarea>`}
    </div>`).join("")}
    <div class="row"><button type="button" data-stepadd="1">+ Step</button>
      <button type="button" class="linkish" data-onecmd="1"${steps.length > 1 ? ' disabled title="one step or none: then a single command"' : ""}>Back to one command</button></div></div>`;
}

// The Options card: the list of sections, and each one's fields (all in the page, one shown).
// tabs: each system group's tab ({build, tools, setup, try}); files: a pack's.
// skip: sections left out (Start's Review: Build and test is its Plan).
// lead: a section of the caller's before the others ([key, title, about, body]: Start's Review).
export function runOptionsHtml(from, sec, tabs = {}, files = [], skip = [], lead = null) {
  const envText = envTextOf(from.env);
  const shown = [...(lead ? [lead] : []), ...RUN_OPT_SECS.filter(([k]) => (k !== "files" || files.length) && !skip.includes(k))];
  const pane = (k, body) => {
    const [, title, about] = shown.find((x) => x[0] === k);
    return `<div class="stoptpane" data-stoptpane="${k}"${k === sec ? "" : " hidden"}><h3>${esc(title)}</h3><p class="muted stoptabout">${esc(about)}</p>${body}</div>`;
  };
  const steps = from.steps || [];
  // Afterwards: with the build; with Run when the build's section is left out.
  const afterField = field("Afterwards", `<input name="after" value="${esc(from.after || "")}" placeholder="ctest --test-dir build --rerun-failed --output-on-failure" autocomplete="off">`, "runs even when the build failed: to collect logs, or clean up");
  const bt = tabs.build || "all", tt = tabs.tools || "all", st = tabs.setup || "linux", at = tabs.try || "linux";
  const cmds = { all: from.command, linux: from.command_linux, macos: from.command_macos, windows: from.command_windows };
  const cmdName = (k) => (k === "all" ? "command" : `command_${k}`);
  const setupName = { linux: "setup", macos: "setup_macos", windows: "setup_windows" };
  const build = steps.length ? stepsHtml(steps) : `${osTabs("build", bt, OS_TABS, Object.fromEntries(OS_TABS.map(([k]) => [k, String(cmds[k] || "").trim()])))}
      ${OS_TABS.map(([k, t]) => osPane("build", k, bt, field(k === "all" ? "Command" : `Command on ${t}`,
        `<textarea name="${cmdName(k)}" rows="13" data-code="shell" placeholder="${k === "all" ? "cmake -B build && cmake --build build -j && ctest --test-dir build --output-junit junit.xml"
          : k === "windows" ? "PowerShell: cmake -B build; cmake --build build --config Release" : "the same as All"}">${esc(cmds[k] || "")}</textarea>`,
        k === "all" ? '<button type="button" class="linkish" data-usesteps="1">Use steps instead</button>'
          : k === "windows" ? "PowerShell, instead of All's: Windows runs no sh" : `instead of All's, on ${t}`))).join("")}`;
  return `<section class="acard stoptcard"><div class="stoptgrid">
    <nav class="stoptnav" role="tablist" aria-label="Options">${shown.map(([k, title]) => `<button type="button" role="tab" class="stoptitem${k === sec ? " on" : ""}${k === "file" ? " stoptcli" : ""}"
      data-stoptsec="${k}" aria-selected="${k === sec}"><span class="stoptname">${esc(title)}</span><span class="stoptsum muted" data-sum="${k}"></span></button>`).join("")}</nav>
    <div class="runform embedded stopts">
      ${lead ? pane(lead[0], lead[3]) : ""}
      ${skip.includes("build") ? "" : pane("build", `${build}
        ${afterField}`)}
      ${pane("packages", `${osTabs("tools", tt, OS_TABS, Object.fromEntries(OS_TABS.map(([k]) => [k, String(k === "all" ? from.toolsets || "" : from[`toolsets_${k}`] || "").trim()])))}
        ${OS_TABS.map(([k, t]) => osPane("tools", k, tt, field(k === "all" ? "Toolsets" : `Toolsets on ${t}`,
          `<input name="${k === "all" ? "toolsets" : `toolsets_${k}`}" value="${esc(k === "all" ? from.toolsets || "" : from[`toolsets_${k}`] || "")}" placeholder="${k === "all" ? "go, node=22.*, cmake, ninja" : k === "windows" ? "msvc2022, cmake  (or +msys2 to add to All's)" : "the same as All"}" autocomplete="off">`,
          k === "all" ? "wjtest's: each checked, a version pinned with = (node=22.*); one layer shared by every recipe asking the same" : `instead of All's on ${t}; start with + to add to them (+msys2)`))).join("")}
        ${field("Packages", `<input name="packages" value="${esc(pkText(from.packages))}" placeholder="cmake, g++, make" autocomplete="off">`,
          "Linux's own · names per family: <code>apt=g++ dnf=gcc-c++</code> · with toolsets: <code>msys2=…</code> on Windows, <code>brew=…</code> on macOS")}
        ${osTabs("setup", st, OSES, Object.fromEntries(OSES.map(([k]) => [k, String(from[setupName[k]] || "").trim()])))}
        ${OSES.map(([k, t]) => osPane("setup", k, st, field(`Setup on ${t}`, `<textarea name="${setupName[k]}" rows="4" data-code="shell" placeholder="${k === "windows" ? "PowerShell, as the administrator: choco install …" : "as root, after the packages: curl -fsSL https://… | sh"}">${esc(from[setupName[k]] || "")}</textarea>`,
          k === "windows" ? "PowerShell, as the machine's administrator" : "as root, after the packages: what they don't have"))).join("")}`)}
      ${pane("artifacts", `${field("Files to keep", `<input name="artifacts" value="${esc([from.artifacts || []].flat().join(", "))}" placeholder="build/*.so, dist/*.exe, *.tar.gz" autocomplete="off">`,
          "patterns, from the repository's folder, comma-separated; <code>**</code> for any depth")}
        <div class="two-in">${OSES.map(([k, t]) => field(`Installs on ${t}`, `<input name="install_${k}" value="${esc(from[`install_${k}`] || "")}" placeholder="${{ linux: "*.AppImage", windows: "*-setup.exe", macos: "*.dmg" }[k]}" autocomplete="off">`)).join("")}</div>
        <p class="muted asmall">Left empty: the first installer. ${infoTip("Which artifact Try it installs, as a pattern; left empty, the system's first installer (.exe, .msi, .zip; .dmg, .pkg; .AppImage, .deb, .rpm, archives).")}</p>
        ${field("Windows installer's switches", `<input name="install_args_windows" value="${esc(from.install_args_windows || "")}" placeholder="/S  (only for an .exe that isn't Inno Setup or NSIS)" autocomplete="off">`)}`)}
      ${pane("try", `${osTabs("try", at, OSES, Object.fromEntries(OSES.map(([k]) => [k, String(from[`try_app_${k}`] || "").trim()])))}
        ${OSES.map(([k, t]) => osPane("try", k, at, field(`The app on ${t}`, `<input name="try_app_${k}" value="${esc(from[`try_app_${k}`] || "")}" placeholder="${{ linux: "~/Applications/app/app  (left empty: the installer's launcher)", windows: "{programs}/App/app.exe", macos: "/Applications/App.app" }[k]}" autocomplete="off">`,
          "where the installer puts it; {programs}: Program Files (Windows), /Applications (macOS)"))).join("")}
        <div class="two-in">${field("Its arguments", `<input name="try_args" value="${esc(from.try_args || "")}" placeholder="--safe-mode" autocomplete="off">`)}
          ${field("Its window's title", `<input name="try_window" value="${esc(from.try_window || "")}" placeholder="App" autocomplete="off">`, "waited for; left empty: still running is enough")}
          ${field("Wait", `<input name="try_wait" value="${esc(from.try_wait || "")}" placeholder="12s" autocomplete="off">`)}</div>
        ${field("Try on", `<input name="try_on" value="${esc(from.try_on || "")}" placeholder="the machines it built on, fresh" autocomplete="off">`, "machines, comma-separated: plain ones, so the installer has to bring what the app needs")}
        <label class="opt"><input type="checkbox" name="try_screenshot"${from.try_screenshot !== false ? " checked" : ""}><span><strong>A screenshot</strong></span></label>`)}
      ${pane("variables", `${field("Variables", `<textarea name="env" rows="5" data-code="shell" placeholder="NAME=value, one per line">${esc(envText)}</textarea>`)}
        ${field("Parameters", `<textarea name="params" rows="4" data-code="shell" placeholder="version=2.1.8">${esc(from.params || "")}</textarea>`, "NAME=value, one per line: {NAME} in the other fields (a ref of v{version}); also {os}, {arch}, {target}")}`)}
      ${pane("run", `${skip.includes("build") ? afterField : ""}<div class="two-in">${field("Time limit", `<input name="timeout" value="${esc(from.timeout || "")}" placeholder="30m" autocomplete="off">`, "per machine: 45m, 2h")}
          ${field("In the folder", `<input name="dir" value="${esc(from.dir || "")}" placeholder="packages/app" autocomplete="off">`, "where the commands start: a monorepo's package")}</div>
        <label class="opt"><input type="checkbox" name="keep"${from.keep ? " checked" : ""}><span><strong>Keep it open afterwards</strong> <small class="muted">24 hours</small></span></label>
        <label class="opt"><input type="checkbox" name="keep_failed"${from.keep_failed ? " checked" : ""}><span><strong>Keep a failed machine</strong></span></label>
        <div class="row stchks"><label><input type="checkbox" name="submodules"${from.submodules !== false ? " checked" : ""}> Submodules</label>
          <label><input type="checkbox" name="lfs"${from.lfs ? " checked" : ""}> Large files (git lfs)</label></div>
        <div class="two-in">${field("Needs memory", `<input name="needs_memory" value="${esc(from.needs_memory || "")}" placeholder="8G" autocomplete="off">`)}
          ${field("Needs CPUs", `<input name="needs_cpus" value="${esc(from.needs_cpus || "")}" placeholder="4" inputmode="numeric" autocomplete="off">`, "a machine with less is refused, with why")}</div>
        ${field("Also on any Docker image", `<input name="images" value="${esc(from.images || "")}" placeholder="debian:13, fedora:41" autocomplete="off">`, "an image as it is, by its name: pulled here, beside the machines picked in Where")}`)}
      ${files.length ? pane("files", `<ul class="stfiles">${files.map((f) => `<li><button type="button" class="linkish" data-stfile="${esc(f)}">${esc(f)}</button></li>`).join("")}</ul>
        <div class="row"><button type="button" data-stfileadd="1">+ File</button></div>`) : ""}
      ${pane("file", `<p class="asmall stfilepath muted">…</p>
        <textarea class="nr-fileta" rows="14" data-code="toml" readonly aria-label="The recipe's file"></textarea>
        <p class="asmall muted stfilemore"></p>
        <div class="row"><button type="button" data-stfilecopy="1">Copy</button></div>`)}
      ${pane("cli", `<textarea class="nr-cmdta" rows="14" data-code="shell" readonly aria-label="The command"></textarea>
        <div class="row"><button type="button" data-nrcopy="1">Copy</button></div>`)}
    </div></div></section>`;
}

// The keys a command line has no flags for: one --recipe-json (as wjtestd passes them on).
export function cliExtras(keys) {
  const k = Object.fromEntries(Object.entries(keys).filter(([, v]) => v !== undefined && v !== null && v !== ""
    && !(Array.isArray(v) && !v.length) && !(typeof v === "object" && !Array.isArray(v) && !Object.keys(v).length)));
  delete k.toolsets;
  if (k.on_os) {
    const oso = {};
    for (const [os, t] of Object.entries(k.on_os)) { const x = { ...t }; if (os === "windows") { delete x.command; delete x.setup; } if (Object.keys(x).length) oso[os] = x; }
    if (Object.keys(oso).length) k.on_os = oso; else delete k.on_os;
  }
  return Object.keys(k).length ? JSON.stringify(k) : "";
}
