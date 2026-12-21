// wjtest's web UI: Add an image (Docker): a blueprint, an environment, an alias. (ui/app.js loads the modules.)
import { $main, link, state } from "./core.js";
import { api, esc, toast } from "./helpers.js";
import { badge, btn, onNode, pageHead, problemTip } from "./screentools.js";
import { acardHtml, afld, dimCard, startTile } from "./addmachine.js";
import { addSteps } from "./addsteps.js";
import { envNameFor } from "./docker.js";
import { envWhyNot } from "./environments.js";
import { routeLeft, routeNow } from "./routing.js";
import { newToolPicker, PACKAGE_RE, toolPickerHtml, tpAsked, tpChosen, tpExtra, tpNeedsMsys2, wireToolPicker } from "./toolpicker.js";

// ---- Add an image (Docker): a blueprint, an environment if wanted, an alias if wanted ----------
// acState.bp: the blueprint chosen; env: "" none, "+" a new one (its tools: ps), else a name.
const acState = { list: [], envs: [], bp: "", filter: "", env: "", envName: "", named: false, alias: "", ps: newToolPicker(() => acRender()) };
export const bpDesktop = (det) => Object.entries(det?.manifest?.desktops || {})[0];
export async function viewAddContainer(want = "") {
  const me = routeNow();
  const [list, c, catalog, al, envl] = await Promise.all([api("/blueprints"), api("/containers"), api("/toolsets").catch(() => []),
    api("/aliases").catch(() => ({})), state.where ? [] : api("/envs").catch(() => [])]);
  if (routeLeft(me)) return;
  const st = acState;
  Object.assign(st, { list: list.filter((b) => !b.has_errors && b.kind === "container"), envs: envl, env: "", envName: "", named: false, alias: "", filter: "",
    built: new Set(c.targets.filter((t) => t.built || t.building).map((t) => t.target)),
    aliasesOf: Object.fromEntries(c.targets.map((t) => [t.target, t.aliases || []])),
    names: { ...(al.aliases || {}), ...(al.layers || {}) }, ps: newToolPicker(() => acRender()), details: {} });
  st.ps.catalog = catalog;
  if (want) st.bp = want;
  if (!st.list.some((b) => b.name === st.bp)) st.bp = "";
  await acRender();
  $main.onclick = acClick;
  state.cleanup.push(() => { $main.onclick = null; });
  state.refresh = () => {};                // a form: not redrawn by the node's events
}
// Step 1, the same whichever is chosen.
export const acStartCard = (cur) => acardHtml(1, "Start from", "", `<div class="atiles small">
  ${startTile("acstart", cur, "bp", "blueprint", "A blueprint", "built-in or custom", "")}
  ${startTile("acstart", cur, "own", "container", "Custom image", "Any Docker image, optionally with a desktop", "")}</div>`);
// The blueprints to choose from: one's own, those with a desktop, those without.
function acListHtml() {
  const st = acState, q = st.filter.trim().toLowerCase();
  const shown = st.list.filter((b) => !q || `${b.name} ${b.description || ""} ${b.source?.image || ""} ${b.system?.family || ""}`.toLowerCase().includes(q));
  const desk = (b) => (b.desktops || []).length > 0;
  const groups = [["Custom", shown.filter((b) => !b.builtin)], ["With a desktop", shown.filter((b) => b.builtin && desk(b))], ["No desktop", shown.filter((b) => b.builtin && !desk(b))]];
  const row = (b) => `<button type="button" class="bprow${b.name === st.bp ? " on" : ""}" data-acbp="${esc(b.name)}" aria-pressed="${b.name === st.bp}">
      <span class="bpradio" aria-hidden="true"></span><span class="bprname"><strong>${esc(b.name)}</strong><small>${esc((b.description || "").replace(/\.$/, ""))}</small></span>
      ${st.built.has(b.name) ? badge("built", "ok") : ""}</button>`;
  return groups.filter(([, l]) => l.length).map(([g, l]) => `<div class="tghead">${g}</div>${l.map(row).join("")}`).join("")
    || `<div class="tempty muted">No blueprint matches “${esc(st.filter.trim())}”.</div>`;
}
export const acEnvName = (st = acState) => (st.env === "+" ? st.envName : st.env);
async function acRender() {
  const st = acState, ps = st.ps;
  if (st.bp) st.details[st.bp] ??= await api(`/blueprints/${encodeURIComponent(st.bp)}`).catch(() => null);
  const det = st.details[st.bp], sys = det?.manifest?.system || {};
  Object.assign(ps, { family: sys.family || "", distro: sys.distro || "" });
  const top = `<a class="back" href="${link("machines/docker")}">← Docker</a>${pageHead("Add an image", { small: onNode() })}`;
  const listTop = $main.querySelector(".bprows")?.scrollTop;
  const filtering = document.activeElement?.id === "ac-filter";
  const envCard = state.where || !det ? "" : acEnvCard();
  const env = acEnvName(), n = state.where ? 3 : 4;
  const runAs = st.alias.trim() || (env ? `${env}@${st.bp}` : st.bp);
  const built = st.built.has(st.bp) && !env;
  $main.innerHTML = `${top}<div class="addpage">
    ${acStartCard("bp")}
    ${acardHtml(2, "Blueprint", "", `
      <div class="tbar"><input id="ac-filter" class="text" type="search" autocomplete="off" spellcheck="false" placeholder="Find a blueprint" value="${esc(st.filter)}"></div>
      <div class="tlist bprows">${acListHtml()}</div>`)}
    ${!det ? `${state.where ? "" : dimCard(3, "Environment", "its tools (optional)")}${dimCard(n, "Alias", "a short name (optional)")}${dimCard(n + 1, "Review", "once a blueprint is chosen")}` : `${envCard}
    ${acardHtml(n, "Alias", "", `<div class="afields acfields">${afld("Alias", `<input id="ac-alias" class="text" autocomplete="off" spellcheck="false" value="${esc(st.alias)}" placeholder="optional, e.g. ${esc((bpDesktop(det)?.[0] || "deb").slice(0, 12))}">`,
      `<span id="ac-aliasnote">${acAliasNote()}</span>`)}</div>`)}
    ${acardHtml(n + 1, "Review", "", `<p class="acsays" id="ac-says">${acSays()}</p>
      <details class="abase"${st.dfOpen ? " open" : ""}><summary>Dockerfile</summary><h3 class="dfile">The blueprint's</h3><pre class="log" data-lang="dockerfile">${esc(det.preview?.dockerfile || "")}</pre>
        ${env ? '<h3 class="dfile">The environment\'s, on top</h3><pre class="log" id="ac-tdf" data-lang="dockerfile"># …</pre>' : ""}</details>`)}
    <div class="afoot"><div class="afootinfo"><span class="muted">Run it as <code id="ac-runas">${esc(runAs)}</code></span></div><div class="afootbtns">${env ? btn("Add only", { acadd: "0", title: "Add it now, build it later" }) : ""}${btn(built ? "Build again" : "Build", { acadd: "1" }, "primary")}</div></div>`}
    </div>`;
  const rows = $main.querySelector(".bprows");
  if (listTop !== undefined) rows.scrollTop = listTop;
  else rows.querySelector(".bprow.on")?.scrollIntoView({ block: "center" });
  const fi = document.getElementById("ac-filter");
  if (filtering) { fi.focus(); fi.setSelectionRange(fi.value.length, fi.value.length); }
  fi.addEventListener("input", () => { st.filter = fi.value; rows.innerHTML = acListHtml(); rows.scrollTop = 0; });
  const note = () => {
    const env2 = acEnvName();
    document.getElementById("ac-aliasnote").innerHTML = acAliasNote();
    document.getElementById("ac-says").innerHTML = acSays();
    document.getElementById("ac-runas").textContent = st.alias.trim() || (env2 ? `${env2}@${st.bp}` : st.bp);
  };
  document.getElementById("ac-alias")?.addEventListener("input", (ev) => { st.alias = ev.target.value; note(); });
  wireEnvCard(st, () => acRender());
  document.getElementById("ac-envname")?.addEventListener("input", (ev) => { st.envName = ev.target.value.trim(); st.named = !!st.envName; note(); });
  const tp = document.getElementById("ac-tools");
  if (tp) wireToolPicker(tp, ps);
  $main.querySelector("details.abase")?.addEventListener("toggle", (ev) => { st.dfOpen = ev.target.open; if (st.dfOpen) acToolsPreview(); });
  if (st.dfOpen) acToolsPreview();
  addSteps($main.querySelector(".addpage"), "image");
}
// The tools of the environment chosen: {toolsets, packages}.
function acRequest(st = acState) {
  if (st.env === "+") {
    const x = tpExtra(st.ps);            // Windows' are MSYS2's, as a list of their own
    return { toolsets: tpAsked(st.ps), packages: st.ps.family === "windows" && x.length ? { msys2: x } : x };
  }
  const x = st.envs.find((y) => y.name === st.env);
  return x ? { toolsets: x.toolsets, packages: x.packages } : null;
}
async function acToolsPreview() {
  const pre = document.getElementById("ac-tdf"), req = acRequest();
  if (!pre || !req) return;
  let text = "";
  try { text = (await api("/containers/tools/preview", { method: "POST", body: { target: acState.bp, family: acState.ps.family, distro: acState.ps.distro, ...req } })).dockerfile; }
  catch (e) { text = `# ${e.message}`; }
  if (pre.isConnected) pre.outerHTML = `<pre class="log" id="ac-tdf" data-lang="dockerfile">${esc(text)}</pre>`;
}
// Why an environment can't go on this blueprint ("": it can).
function acEnvWhy(x, st = acState) {
  if (x.on.some((p) => p.target === st.bp)) return "already on it";
  return envWhyNot(x, st.ps.catalog, st.ps) || x.problem || "";
}
// A tool's short name in the catalog ("MSVC", "gdb, strace"): its label up to a colon or bracket.
const toolShort = (t) => t.label.split(/[:(]|,? with /)[0].trim();
// The environments: None or a new one (tiles), else one picked from a searchable list, those
// that can't go on this machine apart (collapsed, each with its reason).
export function acEnvCard(st = acState, n = 3) {
  if (st.env && st.env !== "+" && acEnvWhy(st.envs.find((x) => x.name === st.env) || { on: [], toolsets: [] }, st)) st.env = "";
  if (st.env === "+" && !st.named) {
    const t = tpChosen(st.ps), x = tpExtra(st.ps);
    st.envName = t.length || x.length ? envNameFor(t.length ? t : x, new Set([...st.envs.map((y) => y.name), ...st.list.map((y) => y.name), ...Object.keys(st.names)]), st.ps.catalog) : "";
  }
  const tiles = `<div class="atiles small">
    ${startTile("acenv", st.env === "" ? "" : "x", "", "none", "None", "the machine as it is", "")}
    ${startTile("acenv", st.env === "+" ? "+" : "x", "+", "tools", "New environment", "tools picked here, named, reusable", "")}</div>`;
  const body = st.env === "+"
    ? `<div class="afields acfields" style="margin:12px 0">${afld("Environment name", `<input id="ac-envname" class="text" autocomplete="off" spellcheck="false" value="${esc(st.envName)}" placeholder="named from its tools">`)}</div>
      <div id="ac-tools">${toolPickerHtml(st.ps)}</div>`
    : `<div class="tbar"><input id="ac-envfilter" class="text" type="search" autocomplete="off" spellcheck="false" placeholder="Find an environment" value="${esc(st.envFilter || "")}"></div>
      <div class="tlist bprows envrows">${acEnvListHtml(st)}</div>`;
  return acardHtml(n, "Environment", "", `<div id="ac-env">${tiles}${body}</div>`);
}
function acEnvListHtml(st) {
  return envListHtml(st.envs, { cur: st.env, filter: st.envFilter, catalog: st.ps.catalog, why: (x) => acEnvWhy(x, st), attr: "acenv" });
}
// Environments as rows (the Add pages' Environment step, Add an environment): Custom, Built in,
// those that can't go there apart (collapsed, each with its reason); their tools as chips.
// why(x): "" when it can; attr: the rows' data- attribute, the name in it. cur: the one chosen, or a
// Set of them (several can be); note(x): a word beside it.
export function envListHtml(envs, { cur = "", filter = "", catalog = [], why = () => "", attr, off = "Not for this machine", note = () => "" }) {
  const q = (filter || "").trim().toLowerCase();
  const tool = (id) => catalog.find((t) => t.id === id.split("=")[0]);
  const chips = (x) => `<span class="envchips">${(x.toolsets || []).map((id) => { const t = tool(id); return `<span class="envchip" title="${esc(t?.label || id)}">${esc(t ? toolShort(t) : id)}${id.includes("=") ? ` ${esc(id.split("=")[1])}` : ""}</span>`; }).join("")}${(Array.isArray(x.packages) ? x.packages : []).map((p) => `<span class="envchip mono">${esc(p)}</span>`).join("")}</span>`;
  const shown = envs.filter((x) => !q || `${x.name} ${x.description || ""} ${(x.toolsets || []).map((id) => tool(id)?.label || id).join(" ")}`.toLowerCase().includes(q));
  const whys = new Map(shown.map((x) => [x.name, why(x)]));
  const used = (x) => ((x.on || []).length ? `<span class="badge" title="${esc(x.on.map((o) => o.target).join(", "))}">on ${x.on.length}</span>` : "");
  const is = (x) => (cur instanceof Set ? cur.has(x.name) : x.name === cur);
  const row = (x) => `<button type="button" class="bprow${is(x) ? " on" : ""}" data-${attr}="${esc(x.name)}" aria-pressed="${is(x)}">
      <span class="bpradio" aria-hidden="true"></span><span class="bprname"><strong>${esc(x.name)}</strong>${chips(x)}</span>${note(x) || used(x)}</button>`;
  const offRow = (x) => `<div class="bprow off"><span class="bprname"><strong>${esc(x.name)}</strong>${chips(x)}</span>${problemTip(whys.get(x.name))}</div>`;
  const ok = shown.filter((x) => !whys.get(x.name)), no = shown.filter((x) => whys.get(x.name));
  const groups = [["Custom", ok.filter((x) => !x.builtin)], ["Built in", ok.filter((x) => x.builtin)]];
  return groups.filter(([, l]) => l.length).map(([g, l]) => `<div class="tghead">${g}</div>${l.map(row).join("")}`).join("")
    + (no.length ? `<details class="envoff"${q ? " open" : ""}><summary class="tghead">${esc(off)} (${no.length})</summary>${no.map(offRow).join("")}</details>` : "")
    || `<div class="tempty muted">${q ? `No environment matches “${esc(q)}”.` : "No environments."}</div>`;
}
// The card's own clicks and search, on either page; again: the page drawn again.
export function wireEnvCard(st, again) {
  const box = document.getElementById("ac-env");
  if (!box) return;
  box.addEventListener("click", (ev) => {
    const b = ev.target.closest("[data-acenv]");
    if (!b) return;
    ev.stopPropagation();
    st.env = b.dataset.acenv;
    again();
  });
  const fi = document.getElementById("ac-envfilter"), rows = box.querySelector(".envrows");
  fi?.addEventListener("input", () => { st.envFilter = fi.value; rows.innerHTML = acEnvListHtml(st); });
  rows?.querySelector(".bprow.on")?.scrollIntoView({ block: "nearest" });
}
export function acAliasNote(st = acState) {
  const a = st.alias.trim(), now = st.names[a];
  if (!a) return "optional";
  if (st.list.some((b) => b.name === a)) return `<span class="warn">${esc(a)} is a blueprint's name. Choose another.</span>`;
  return now ? `<span class="warn">${esc(a)} runs ${esc(now.replace(/^env:/, "").replace("@", " on ").replace(" on vm:", " on "))} now. It will move here.</span>` : "";
}
function acSays() {
  const st = acState, env = acEnvName(), a = st.alias.trim();
  return `<strong>${esc(st.bp)}</strong>${st.env ? ` with the tools in <strong>${esc(env || "a new environment")}</strong>` : ", with no extra tools"}${a ? `, run as <strong>${esc(a)}</strong>` : ""}.${st.env === "+" ? " The environment is saved for reuse." : ""}`;
}
// What's wrong with the environment or alias chosen (thrown); a new environment is saved.
export async function acEnvSave(st) {
  const env = acEnvName(st), alias = st.alias.trim().toLowerCase();
  if (alias && !/^[a-z0-9][a-z0-9_-]{0,47}$/.test(alias)) throw new Error(`Alias ${alias}: use lowercase letters, digits, _ and - (no dots).`);
  if (alias && st.list.some((x) => x.name === alias)) throw new Error(`${alias} is a blueprint's name. Choose another alias.`);
  if (st.env === "+") {
    const req = acRequest(st);
    const names = Array.isArray(req.packages) ? req.packages : Object.values(req.packages).flat();
    tpNeedsMsys2(req.toolsets, req.packages);
    const bad = names.filter((x) => !PACKAGE_RE.test(x));
    if (bad.length) throw new Error(`Other packages: ${bad.join(", ")} ${bad.length === 1 ? "isn't a package name" : "aren't package names"}.`);
    if (!req.toolsets.length && !names.length) throw new Error("Choose at least one tool for the new environment, or choose None.");
    if (!/^[a-z0-9][a-z0-9_-]{0,47}$/.test(env)) throw new Error("The environment's name: lowercase letters, digits, _ and - (no dots).");
    if (st.envs.some((x) => x.name === env)) throw new Error(`There's already an environment ${env}. Choose another name, or pick it from the list.`);
    await api(`/envs/${encodeURIComponent(env)}`, { method: "PUT", body: req });
  }
  return { env, alias };
}
async function acClick(ev) {
  const b = ev.target.closest("button");
  if (!b) return;
  const st = acState;
  if (b.dataset.acstart === "own") { location.hash = link("addown"); return; }
  if (b.dataset.acstart) return;
  if (b.dataset.acbp) { st.bp = b.dataset.acbp; await acRender(); return; }
  if (!b.dataset.acadd) return;
  const build = b.dataset.acadd === "1";
  try {
    const { env, alias } = await acEnvSave(st);
    b.disabled = true;
    if (env) {
      await api(`/envs/${encodeURIComponent(env)}/places`, { method: "POST", body: { target: st.bp } });
      if (alias) await api("/names", { method: "POST", body: { name: alias, value: `env:${env}@${st.bp}` } });
    } else if (alias) {
      await api(`/containers/${encodeURIComponent(st.bp)}`, { method: "PATCH", body: { aliases: [...new Set([...(st.aliasesOf[st.bp] || []), alias])] } });
    }
    const job = !build ? null : env ? await api("/containers/tools", { method: "POST", body: { name: `${env}@${st.bp}` } })
      : await api(`/containers/${encodeURIComponent(st.bp)}/build`, { method: "POST" });
    toast(job ? `building ${env ? `${env} on ${st.bp}` : st.bp} (${job.id})` : `${env} added to ${st.bp}`);
    st.bp = "";
    location.hash = link("machines/docker");
  } catch (e) { b.disabled = false; toast(e.message, true); }
}
