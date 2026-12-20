// wjtest's web UI: Start's run form, and its input: what it is, and what can be done with it. (ui/app.js loads the modules.)
import { link, state } from "./core.js";
import { api, esc, toast } from "./helpers.js";
import { btn, onNode, whereLink } from "./screentools.js";
import { ago } from "./views.js";
import { hubSide, sico } from "./machines.js";
import { jobDots } from "./start.js";
import { actLoad, actv } from "./activity.js";
import { nodeDot } from "./settings.js";
import { routeLeft, routeNow } from "./routing.js";

// The run form (Start's Build and test): what it starts from (a past run, a recipe, a target,
// or nothing), and the form. Embedded in Start, its Source is Start's own input (hidden here).
// here: this computer's machines and Docker targets, when the caller asked for them already.
export async function runFormData(mode, arg, recs, here = null) {
  const [t, c] = await (here || Promise.all([api("/targets").catch(() => ({ vms: [] })), api("/containers").catch(() => ({ targets: [] }))]));
  // What the form starts from: a past run, a recipe, or nothing.
  let from = {}, title = "New run", note = "";
  if (mode === "edit" && arg) {
    const r = await api(`/runs/${arg}`).catch(() => null);
    if (r) {
      const o = r.options || {};
      const [url, ref] = (o.git || "").split("#");
      from = { git: url || (r.source?.kind === "git" ? r.source.url : ""), ref: ref || r.source?.ref || "",
        source: r.source?.kind === "dir" ? r.source.path : "", on: o.on || [r.target?.name].filter(Boolean),
        command: o.command || (r.argv || [])[0] || "", packages: o.packages, artifacts: o.artifacts || [], setup: o.setup || "",
        env: o.env || {}, timeout: o.timeout ? `${Math.round(o.timeout)}s` : "", after: o.after || "", keep: !!o.keep, keep_failed: !!o.keep_failed,
        setup_windows: o.setup_windows || "", command_windows: o.command_windows || "", recipe: o.recipe || "",
        // A recipe's keys, as the run had them (startopts.formFields spreads them into fields).
        ...Object.fromEntries(["toolsets", "steps", "on_os", "params", "install", "try", "stages", "package", "dir", "needs", "submodules", "lfs"]
          .filter((k) => o[k] !== undefined).map((k) => [k, o[k]])) };
      title = `Edit and run again: ${r.name || r.id}`;
      note = `From <a href="${link(`run/${esc(r.id)}`)}">${esc(r.id)}</a> (${esc(r.target?.name || "")}, ${esc(r.state)}${r.rc ? `, exit ${r.rc}` : ""}).`;
    }
  } else if (mode === "on" && arg) {
    from = { on: [arg] };
    title = `New run on ${arg}`;
  } else if (mode === "recipe" && arg) {
    const r = recs.find((x) => x.name === arg);
    if (r) {
      from = { ...r, git: r.git || "", ref: r.ref || "", source: r.source || "", on: [r.on || []].flat(), recipe: r.name, save: r.editable ? r.name : "",
        timeout: r.timeout || "", keep: !!r.keep, keep_failed: !!r.keep_failed,
        setup_windows: r.on_os?.windows?.setup || "", command_windows: r.on_os?.windows?.command || "" };
      title = `Recipe: ${r.name}`;
      note = `${esc(r.description || "")} <span class="muted">(${esc(r.from || "")})</span>`;
    }
  }
  return { t, c, from, title, note };
}
// ---- Start's input: what it is, and what can be done with it ----------------------
export const START_KINDS = [["git", "git repository"], ["web", "web page"], ["installer", "installer"], ["apk", "Android app"], ["file", "file"], ["folder", "folder"]];
// An Android app: on an Android device (startapk.js), not a machine.
export const APK_RE = /\.apk$/i;
export const INSTALLER_RE = /\.(deb|rpm|msi|exe|pkg|dmg|appimage|flatpak|flatpakref|snap)$/i;
// Archives Start unpacks in the VM (launch.py ARCHIVE_EXTS): its copy and open act on the folder.
export const ARCHIVE_RE = /\.(zip|tar|tgz|tbz2?|txz|tzst|gz|bz2|xz|zst)$/i;
// Unpack and start: for a run's artifact (its [try] names the program); another archive only unpacks.
export const RUN_ARCHIVE = ["run", "Unpack and start", "manual: a fresh VM with it unpacked and the program the run names started, checked as it goes (a report), then its screen handed over"];
export const ARCHIVE_ACTIONS = [["copy", "Unpack, open a terminal", "manual: a fresh VM (or a container) with it unpacked in Downloads, a terminal in its folder"],
  ["openfile", "Unpack, open the folder", "manual: a fresh VM with it unpacked in Downloads, its folder open in the desktop's file browser"]];
// A file of a run's artifacts (<runs>/<name>/<id>/artifacts/…): the run names what to start.
export const RUN_ARTIFACT_RE = /\/runs\/.+\/artifacts\/[^/]+/;
export const INSTALLER_OS = { deb: "linux", rpm: "linux", appimage: "linux", flatpak: "linux", flatpakref: "linux", snap: "linux",
  msi: "windows", exe: "windows", pkg: "macos", dmg: "macos" };
// Installers checked with nobody at the screen (launch.py CHECKABLE): the rest need someone.
export const CHECKABLE_RE = /\.(deb|rpm|appimage|flatpak|snap|msi|exe|pkg|dmg)$/i;
// A link to a file (not a page): archives, documents, images, disk images…
const FILE_LINK_RE = /\.(zip|tar|gz|tgz|xz|bz2|zst|7z|rar|pdf|txt|csv|json|xml|iso|img|qcow2|png|jpe?g|gif|svg|mp4|mkv|webm|mp3|ogg|odt|ods|docx?|xlsx?|pptx?|ttf|otf)$/i;
const GIT_HOSTS = /^(github\.com|gitlab\.com|bitbucket\.org|codeberg\.org|git\.sr\.ht|gitea\.com)$/i;
const isPath = (x) => /^(~|\/|\.{1,2}\/|[A-Za-z]:\\)/.test(x.trim());
export const fileKind = (name) => (APK_RE.test(name) ? "apk" : INSTALLER_RE.test(name) ? "installer" : "file");
export function startDetect(text) {
  const x = text.trim();
  if (!x) return "";
  if (/^(ssh|git):\/\//i.test(x) || /^[\w.-]+@[\w.-]+:\S+$/.test(x)) return "git";
  if (/^https?:\/\//i.test(x)) {
    let u;
    try { u = new URL(x); } catch (_) { return "web"; }
    if (APK_RE.test(u.pathname)) return "apk";
    if (INSTALLER_RE.test(u.pathname)) return "installer";
    if (/\.git\/?$/.test(u.pathname)) return "git";
    const seg = u.pathname.split("/").filter(Boolean);
    if (GIT_HOSTS.test(u.hostname) && (seg.length === 2 || (seg.length >= 4 && seg[2] === "tree"))) return "git";
    if (FILE_LINK_RE.test(u.pathname)) return "file";
    return "web";
  }
  if (isPath(x)) {
    if (APK_RE.test(x)) return "apk";
    if (INSTALLER_RE.test(x)) return "installer";
    return /\/?[^/\\]+\.[A-Za-z0-9]{1,8}$/.test(x) ? "file" : "folder";
  }
  return "";
}
// A git host's page of a branch (github.com/o/r/tree/<branch>): the repository, and the branch.
export function startGitOf(text) {
  try {
    const u = new URL(text.trim());
    const seg = u.pathname.split("/").filter(Boolean);
    if (GIT_HOSTS.test(u.hostname) && seg.length >= 4 && seg[2] === "tree") return { git: `${u.origin}/${seg[0]}/${seg[1]}`, ref: seg.slice(3).join("/") };
  } catch (_) { /* not a URL */ }
  return { git: text.trim(), ref: "" };
}
// What each kind offers: [action, label, what it does]. auto: no handover (a run with a report).
export const START_ACTIONS = {
  git: [["build", "Build and test", "automatic: built and tested in containers or VMs, its results, report and artifacts recorded"],
    ["terminal", "Open in a terminal", "manual: a fresh VM (or a container) with it cloned, a terminal in its folder"]],
  web: [["browser", "Open in the browser", "manual: a fresh VM, its browser on the page"]],
  installer: [["run", "Install and start", "manual: a fresh VM, installed and started with nobody at the screen (a report of how it went), then its screen handed over"],
    ["install", "Install and hand over", "manual: a fresh VM, installed (Linux) or its installer started (Windows, macOS), its screen handed over"],
    ["check", "Install and run checks", "automatic: installed with nobody at the screen, started, a run with a report for each VM"]],
  apk: [["apkopen", "Install and open", "manual: an Android device (a new one, a running one, or one in a fresh VM), the app installed and started, its screen opened here; the device stays this user's until stopped"],
    ["apkcheck", "Install and check", "automatic: installed, started and checked (I1 to I5: copied, installed, its package, its launcher, still running after a while) on a device started for it and stopped after; the results in its log"]],
  file: [["copy", "Copy in, open a terminal", "manual: a fresh VM (or a container) with the file in Downloads, a terminal beside it"],
    ["openfile", "Open with its default app", "manual: a fresh VM, the file opened by its desktop's own app"]],
  folder: [["build", "Build and test", "automatic: its files copied in (those git doesn't ignore), built and tested there"],
    ["copy", "Copy in, open a terminal", "manual: a fresh VM (or a container) with a copy, a terminal in it"],
    ["map", "Map, open a terminal", "manual: the folder itself in a fresh Linux VM (virtiofs) or a container, a terminal in it"]],
};
export const START_LABEL = Object.fromEntries(Object.values(START_ACTIONS).flat().map(([a, l]) => [a, l]));
// An open job's label: an archive's copy and open say they unpack it (wjtest open --unpack).
export const openLabel = (o) => (o.unpack && ARCHIVE_ACTIONS.find(([a]) => a === o.action)?.[1]) || START_LABEL[o.action] || o.action;
export const startState = { kind: "", kindSet: false, action: "", upload: null, file: null };

// What an `open` job did (a manual start, in Activity and Recent): {action, what, ref, file}.
export function openJobInfo(j) {
  const a = j.argv || [];
  const opt = (k) => { const i = a.indexOf(k); return i > 0 ? a[i + 1] || "" : ""; };
  const has = (k) => a.includes(k);
  const action = has("--git") ? "terminal" : has("--url") ? "browser" : has("--mount") ? "map"
    : has("--hand-over") ? "run" : has("--check") ? "check" : has("--install") ? "install" : has("--show") ? "openfile" : "copy";
  const file = opt("--file");
  const what = opt("--git") || opt("--url") || opt("--from") || opt("--name") || file;
  return { action, unpack: has("--unpack"), what, ref: a[1] || "", git: opt("--git"), gitref: opt("--ref"), url: opt("--url") || (/^https?:/.test(file) ? file : ""),
    path: opt("--from") || (file && !/^https?:/.test(file) && !file.includes("/state/uploads/") ? file : ""),
    uploaded: file.includes("/state/uploads/"), writable: has("--mount") && !has("--read-only") };
}
export const machinePage = (ref, where = state.where) => (ref.startsWith("container:") ? whereLink(where, `running/container/${encodeURIComponent(ref.slice(10))}`)
  : whereLink(where, `running/vm/${ref.split("/").map(encodeURIComponent).join("/")}`));
// An Activity item's page, on its computer (x.where: from the lab's list); and its computer,
// shown beside it when it isn't this one.
export const ilink = (x, p) => (x.where !== undefined ? whereLink(x.where, p) : link(p));
export const iwhere = (x) => (x.where ? `<span class="itemwhere" title="on ${esc(x.where)}">${nodeDot(x.where)}${esc(x.where)}</span> ` : "");
export const iw = (x) => (x.where !== undefined ? { cwhere: x.where } : {});

// The sidebar, as Blueprints' is: New, then tabs of Recipes, Examples and Recent (the last runs
// and manual starts, to start again), each a list; one opens in the form beside it (narrow: the
// list is the page, and the form slides in over it). Start's Recent, cleared (this browser, each computer): what was started before then isn't
// listed there any more; Activity still has it all.
const startClearedKey = () => `wjtest.startCleared.${state.base || "-"}`;
const startCleared = () => { try { return Number(localStorage.getItem(startClearedKey())) || 0; } catch (_) { return 0; } };
export let startSel = "new";
const START_SIDE = [["recipes", "Recipes"], ["examples", "Examples"], ["recent", "Recent"]];
export const startTab = { side: (() => { try { return localStorage.getItem("wjtest.startSide") || "recipes"; } catch (_) { return "recipes"; } })() };
// The tab a pick is in (a recipe, an example, a start again); "" leaves it as it is.
const tabOfSel = (sel) => (sel.startsWith("recipe:") ? "recipes" : sel.startsWith("example:") ? "examples" : /^(edit|again|staged):/.test(sel) ? "recent" : "");
const startStaged = { list: [] };     // this computer's staged starts (GET /start/staged), newest first
export const startExamples = { list: [] };   // wjtest's examples (GET /examples): the same for its whole run
function startRecent() {
  const since = startCleared();
  const sets = new Map();
  for (const r of [...actv.runs.values()].sort((a, b) => b.created - a.created)) {
    if (r.created <= since) continue;
    // Only what Start can start again: a run from a git source, or with its form's options
    // (a project's deploy and check from a terminal aren't).
    if (r.source?.kind !== "git" && !r.options) continue;
    const k = r.set || r.id;
    if (!sets.has(k)) sets.set(k, { kind: "run", created: r.created, runs: [] });
    sets.get(k).runs.push(r);
  }
  const opens = [...actv.jobs.values()].filter((j) => (j.argv || [])[0] === "open" && j.created > since).map((j) => ({ kind: "open", created: j.created, job: j }));
  // Staged starts (made ready first) that didn't start: no open job or run lists them. One
  // that started is listed by what it started.
  const staged = state.where ? [] : startStaged.list.filter((x) => x.state !== "started" && x.created > since)
    .map((x) => ({ kind: "staged", created: x.created, rec: x }));
  return [...sets.values(), ...opens, ...staged].sort((a, b) => b.created - a.created).slice(0, 25);
}
function startRecentItem(x, sel) {
  if (x.kind === "run") {
    const r0 = x.runs[0];
    const src = r0.source?.url || r0.source?.path || "";
    return `<a class="actitem${sel === `edit:${r0.id}` ? " on" : ""}" href="${link(`start/edit/${esc(r0.id)}`)}" title="Build and test again, or change it first">
      <div class="actline">${sico("build")}<span class="actname">${esc(r0.name || r0.id)}</span><span class="spacer"></span><span class="acttime">${ago(x.created)}</span></div>
      <div class="actline"><span class="actcmd">${esc(src.replace(/^https?:\/\//, "") || "build and test")}</span><span class="spacer"></span>${jobDots(x.runs)}</div></a>`;
  }
  if (x.kind === "staged") {
    const r = x.rec, q = r.request || {};
    const what = r.mode === "run" ? q.git || "build and test" : q.git || q.url || q.path || (q.upload ? "an uploaded file" : "");
    const label = r.mode === "run" ? "Build and test" : START_LABEL[q.action] || q.action || "Start";
    const st = r.state === "failed" ? "failed" : "running";
    return `<a class="actitem${sel === `staged:${r.id}` ? " on" : ""}" href="${link(`start/staged/${esc(r.id)}`)}"
        title="${esc(r.state === "failed" ? `It didn't start: ${r.error}` : "Being made ready")}\nOn ${esc(r.picks.map((p) => p.label).join(", "))}\nClick: start it again (or change it first)">
      <div class="actline">${sico(r.mode === "run" ? "build" : q.action)}<span class="actname plain">${esc(label)}</span><span class="spacer"></span><span class="acttime">${ago(x.created)}</span></div>
      <div class="actline"><span class="actcmd">${esc(String(what).replace(/^https?:\/\//, ""))}</span><span class="spacer"></span>${jobDots([{ state: st }])}</div></a>`;
  }
  const o = openJobInfo(x.job);
  return `<a class="actitem${sel === `again:${x.job.id}` ? " on" : ""}" href="${link(`start/again/${esc(x.job.id)}`)}" title="Start it again">
    <div class="actline">${sico(o.action)}<span class="actname plain">${esc(openLabel(o))}</span><span class="spacer"></span><span class="acttime">${ago(x.created)}</span></div>
    <div class="actline"><span class="actcmd">${esc(o.what.replace(/^https?:\/\//, ""))}</span><span class="spacer"></span>${jobDots([x.job])}</div></a>`;
}
const OS_LABEL = { linux: "Linux", windows: "Windows", macos: "macOS", android: "Android" };
function recipeItem(r, sel) {
  const on = [r.on || []].flat();
  const src = r.git || r.url || r.path || r.source || "";
  return `<a class="bpitem${sel === `recipe:${r.name}` ? " on" : ""}" href="${link(`start/recipe/${encodeURIComponent(r.name)}`)}" title="Its form: change it, run it, save it">
    <div class="bpitemhead">${sico(r.action || "build")}<span class="mono">${esc(r.name)}</span></div>
    <div class="muted bpdesc">${esc(r.description || src.replace(/^https?:\/\//, ""))}</div>
    <div class="bpitemmeta"><span class="muted">${esc(START_LABEL[r.action || "build"] || r.action)}</span>${on.length ? `<span class="muted" title="${esc(on.join(", "))}">on ${esc(on.length > 2 ? `${on.slice(0, 2).join(", ")} +${on.length - 2}` : on.join(", "))}</span>` : ""}</div></a>`;
}
function exampleItem(x, sel) {
  const ex = x.example || {};
  const oses = [...new Set((ex.targets || []).map((t) => OS_LABEL[t.os] || t.os))];
  // Its source's own page, beside the item (a link of its own: not inside the item's).
  const home = /^https:\/\//.test(ex.home || "") ? ex.home : /^https:\/\//.test(x.git || "") ? x.git : "";
  return `<div class="exwrap"><a class="bpitem${sel === `example:${x.name}` ? " on" : ""}" href="${link(`start/example/${encodeURIComponent(x.name)}`)}" title="Open it in the form: run it, or change it and save it as a custom recipe">
    <div class="bpitemhead">${sico("examples")}<span class="mono stexname">${esc(ex.title || x.name)}</span>${ex.license ? `<span class="muted">${esc(ex.license)}</span>` : ""}</div>
    <div class="muted bpdesc" title="${esc(ex.summary || x.description || "")}">${esc(ex.summary || x.description || "")}</div>
    ${oses.length ? `<div class="bpitemmeta"><span class="muted">${oses.map(esc).join(" · ")}</span></div>` : ""}</a>${home
      ? `<a class="exlink" href="${esc(home)}" target="_blank" rel="noopener noreferrer" title="Its source code: ${esc(home.replace(/^https:\/\//, ""))}" aria-label="Its source code (opens a new tab)">${sico("extlink")}</a>` : ""}</div>`;
}
function startSideHtml(sel) {
  const recent = startRecent();
  const n = { recipes: actv.recipes.length, examples: startExamples.list.length, recent: recent.length };
  const tab = START_SIDE.some(([k]) => k === startTab.side) ? startTab.side : "recipes";
  const body = tab === "recipes" ? actv.recipes.map((r) => recipeItem(r, sel)).join("")
      || `<div class="muted bpnone">None yet.</div>`
    : tab === "examples" ? startExamples.list.map((x) => exampleItem(x, sel)).join("") || '<div class="muted bpnone">No examples in this wjtest.</div>'
    : recent.length ? `<div class="actday startrecent">Started<button type="button" class="linkish" data-startclear="1" title="Clear this list (Activity keeps them all)">Clear</button></div>${recent.map((x) => startRecentItem(x, sel)).join("")}`
    : startCleared() ? `<div class="muted actnone">Nothing started since the list was cleared. <button type="button" class="linkish" data-startunclear="1">Show them again</button></div>`
    : '<div class="muted actnone">Nothing started yet.</div>';
  return `<div class="actside stside" data-side="start" data-owner="${esc(state.base)}">
    <div class="stsidehead"><span class="acthead">Start${state.where ? ` <small>${onNode()}</small>` : ""}</span><span class="spacer"></span>
      ${btn("+ New", { href: link("start/new"), title: "An empty form: test something" }, sel === "new" ? "primary" : "")}</div>
    <div class="bpsidetabs" role="tablist">${START_SIDE.map(([k, l]) => `<button type="button" role="tab" class="${k === tab ? "on" : ""}" data-stside="${k}" aria-selected="${k === tab}" title="${k === "recipes" ? "Saved starts: custom ones, and the project's" : k === "examples" ? "Projects wjtest knows how to build, and make installers of" : "What was started here lately, to start again"}">${l} <span class="bpn">${n[k]}</span></button>`).join("")}</div>
    <div class="stsideitems">${body}</div>
    <div class="actfoot"><a class="muted" href="${link("jobs")}">The whole history: Activity</a></div></div>`;
}
export async function startSide(sel, tab = "") {
  const me = routeNow();
  await Promise.all([actLoad().catch(() => { /* the page without its list */ }),
    state.where ? null : api("/start/staged", { local: true, quiet: true }).then((l) => { startStaged.list = l; }, () => { /* an older wjtestd */ }),
    startExamples.list.length ? null : api("/examples", { where: "", quiet: true }).then((l) => { startExamples.list = l; }, () => { /* an older wjtestd */ })]);
  if (routeLeft(me)) return;
  const side = document.getElementById("hubside");
  const same = side.querySelector(":scope > .actside")?.dataset.side === "start" && !side.hidden;
  const scroll = side.scrollTop;
  startSel = sel;
  const t = tab || tabOfSel(sel);
  if (t) startTab.side = t;
  side.innerHTML = startSideHtml(sel);
  hubSide("start");
  side.hidden = false;
  if (same) side.scrollTop = scroll;
}

// What runs once every module is loaded (ui/app.js calls it, in the modules' order).
export function start() {
  document.addEventListener("click", (ev) => {
    const t = ev.target.closest?.("[data-stside]");
    if (!t) return;
    startTab.side = t.dataset.stside;
    try { localStorage.setItem("wjtest.startSide", startTab.side); } catch (_) { /* private mode */ }
    document.getElementById("hubside").innerHTML = startSideHtml(startSel);
  });
  document.addEventListener("click", (ev) => {
    const b = ev.target.closest?.("[data-startclear], [data-startunclear]");
    if (!b) return;
    try {
      if (b.dataset.startclear) localStorage.setItem(startClearedKey(), String(Date.now() / 1000));
      else localStorage.removeItem(startClearedKey());
    } catch (_) { toast("this browser keeps no settings", true); return; }
    const side = document.getElementById("hubside");
    if (side.querySelector(":scope > .actside[data-side=start]")) side.innerHTML = startSideHtml(startSel);
    if (b.dataset.startclear) toast("Recent cleared: Activity still has them all");
  });
}
