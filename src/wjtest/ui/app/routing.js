// wjtest's web UI: Routing and events. (ui/app.js loads the modules.)
import { $main, link, state } from "./core.js";
import { esc } from "./helpers.js";
import { clearView, NAV_KEEPS, navWhere, whereLink } from "./screentools.js";
import { ctxSuspend } from "./runningtabs.js";
import { fillHostActions, viewHub } from "./machines.js";
import { viewAdd } from "./addmachine.js";
import { viewAddEnv } from "./addenv.js";
import { viewPlaceEnv } from "./placeenv.js";
import { viewAddDevice } from "./adddevice.js";
import { viewEnvironments } from "./environments.js";
import { viewNewToolset, viewToolsets } from "./toolsets.js";
import { showLibNav } from "./library.js";
import { viewStart } from "./start.js";
import { actAllOn, viewActivity, viewJob, viewRun } from "./activity.js";
import { errorsPoll, viewErrors } from "./errors.js";
import { showWhere, viewSettings } from "./settings.js";
import { viewRunning } from "./running.js";
import { actFailClear, viewScreenPop } from "./labactivity.js";
import { fitNav, refreshCounts, setRunCounts } from "./disks.js";
import { connectEvents } from "./theme.js";
import { viewBlueprint, viewBlueprints, viewImport } from "./blueprints.js";
import { viewAddContainer } from "./addimage.js";
import { viewNewBlueprint } from "./newblueprint.js";
import { viewInstall } from "./install.js";
import { viewAgents } from "./agents.js";
import { viewLab } from "./lab.js";

// ---- routing and events -------------------------------------------------------------------
// Each route() has its number: a page still loading when another is asked for doesn't draw
// over it (routeLeft()).
let routeNo = 0;
export const routeNow = () => routeNo;
export const routeLeft = (n) => n !== routeNo;
const LOADING_MS = 200;
export let hashNav = false;                    // this route() is the address changing (not a page redrawing)
export async function route() {
  const byHash = hashNav;
  hashNav = false;
  // A Running tab still drawing: let it finish (its cleanups and timers land in its context).
  const busy = state.ctx?.loading;
  if (busy) await Promise.race([busy, new Promise((ok) => setTimeout(ok, 3000))]);
  routeNo += 1;
  const mine = routeNo;
  const shownTab = state.ctx?.key || "";
  ctxSuspend();
  clearView();
  const parts = location.hash.replace(/^#\/?/, "").split("/").filter(Boolean).map(decodeURIComponent);
  const where = parts[0] && parts[0].startsWith("@") ? parts.shift().slice(1) : "";
  if (where !== state.where) {
    state.where = where;
    state.base = where ? `/nodes/${encodeURIComponent(where)}` : "";
    connectEvents();
    // The Errors count is the computer's shown: its events keep it current from here.
    errorsPoll();
    setRunCounts(null);
    refreshCounts();
  }
  showWhere();
  {
    const sect = ["", "machines", "add", "addenv", "envto", "adddevice", "install", "addcontainer"].includes(parts[0] || "") ? ""
      : ["job", "run"].includes(parts[0]) ? "jobs" : ["blueprint", "blueprint-import", "newblueprint"].includes(parts[0]) ? "blueprints" : parts[0];
    if (NAV_KEEPS.includes(sect)) navWhere[sect] = sect === "jobs" && actAllOn() ? "" : where;
    showLibNav(parts[0] || "");
    document.querySelectorAll(".top a[data-p]").forEach((a) => { a.href = whereLink(NAV_KEEPS.includes(a.dataset.p) ? navWhere[a.dataset.p] || "" : "", a.dataset.p); });
  }
  // Screen shows a computer's own desktop: a remote one's, or this one's from a paired device.
  // Here, on this machine's own UI, it would be this desktop inside itself.
  // The Machines page's sidebar: shown on its sections only (viewHub draws it).
  const hub = !parts.length || parts[0] === "machines";
  // Activity's (actSide): its list, and whether something in it is picked (narrow: the list or it).
  // Runs pages are Start's; a machine's page and the host's screen are tabs of Running.
  if (["instance", "container", "screen"].includes(parts[0])) {
    const to = parts[0] === "instance" ? ["running", "vm", ...parts.slice(1)] : parts[0] === "container" ? ["running", "container", ...parts.slice(1)] : ["running", "screen"];
    location.replace(link(to.map(encodeURIComponent).join("/")));
    return;
  }
  if (parts[0] === "runs") {
    const to = { "": "start", on: "start/on", edit: "start/edit", recipe: "start/recipe", recipes: "start/recipes" }[parts[1] || ""] || "start";
    location.replace(link([to, ...parts.slice(2).map(encodeURIComponent)].join("/")));
    return;
  }
  // A screen in a window of its own (screenTools): only the screen.
  document.body.classList.toggle("bare", parts[0] === "screenpop");
  const activity = ["jobs", "job", "run"].includes(parts[0]);
  if (activity) actFailClear();
  const starting = parts[0] === "start";
  document.body.classList.toggle("act", activity || starting);
  // Start's form says itself whether it's open (viewStart), once it's drawn.
  if (!starting) document.body.classList.toggle("actpicked", activity && !(parts[0] === "jobs" && !parts[1]));
  document.body.classList.toggle("startpg", starting);
  const settings = parts[0] === "settings";
  if (!hub && !activity && !starting && !settings) {
    document.getElementById("hubside").hidden = true;
    document.body.classList.remove("hub");
  }
  if (activity || starting || settings) document.body.classList.add("hub");
  const who = `${state.info.user}@${state.info.name}`;            // this user, here: whatever page is shown
  document.getElementById("node").textContent = who;

  document.body.classList.toggle("running", parts[0] === "running");
  // Running's tabs are their pages' views (what the page's actions look for).
  const view = parts[0] === "running" ? { vm: "instance", container: "container", screen: "screen" }[parts[1]] || "running" : parts[0] || "";
  if (view !== state.view || where !== state.orderWhere) { state.orders = {}; state.orderWhere = where; }
  // Another page: the last one's content goes now, not when the new one has its data (Back
  // from Blueprints showed it under the Machines sidebar until the Docker page drew).
  // Not into Running: its tabs keep their pages (and its frame) in it themselves.
  if (byHash && view !== state.view && parts[0] !== "running") $main.replaceChildren();
  // A page taking a moment (its data on its way): a bar along the top, and on an emptied page a
  // line saying so, after LOADING_MS (a quick one shows neither). Not for a page drawn again.
  const loading = byHash ? setTimeout(() => {
    if (routeLeft(mine)) return;
    document.body.classList.add("pageloading");
    if (!$main.children.length) $main.innerHTML = '<div class="pgload"><span class="pgspin" aria-hidden="true"></span>Loading…</div>';
  }, LOADING_MS) : 0;
  state.view = view;
  const navView = ["add", "addenv", "envto", "adddevice", "install", "addcontainer", "addown", "machines"].includes(state.view) ? "" : state.view;
  document.querySelectorAll(".top a[data-v]").forEach((a) => a.classList.toggle("on", a.dataset.v.split(" ").includes(navView)));

  document.querySelectorAll(".menu.open").forEach((m) => m.classList.remove("open"));
  fitNav();
  // Bookmarked addresses lead to where those pages are: remote computers, who may use a computer
  // and paired browsers on the Lab; Downloads and System in Settings.
  const moved = parts[0] === "nodes" ? whereLink("", "lab") : parts[0] === "people" ? link("lab")
    : parts[0] === "node" && parts[1] === "devices" ? link("lab/browsers") : parts[0] === "node" ? link("settings/system")
      : parts[0] === "downloads" ? link("settings/storage")
        : parts[0] === "sharing" ? (parts[1] === "devices" ? link("lab/browsers") : parts[1] ? link("lab") : whereLink("", "lab")) : "";
  if (moved) { location.replace(moved); return; }
  try {
    if (parts[0] === "settings") await viewSettings(parts[1] || "", parts[2] || "");
    else if (hub) await viewHub(parts[1] || "", parts[2] || "");
    else if (parts[0] === "jobs") await viewActivity(parts[1] || "", parts[2] || "");
    else if (parts[0] === "job") await viewJob(parts[1]);
    else if (parts[0] === "run") await viewRun(parts[1]);
    else if (parts[0] === "start") await viewStart(parts[1] || "", parts[2] || "");
    else if (parts[0] === "running") await viewRunning(parts[1] || "", parts[2] || "", parts[3] || "", { again: !byHash && shownTab !== "", shownTab });
    else if (parts[0] === "errors") await viewErrors();
    else if (parts[0] === "agents") await viewAgents(parts[1] || "");
    else if (parts[0] === "lab") await viewLab(parts[1] || "", parts[2] || "");
    else if (parts[0] === "add") await viewAdd();
    else if (parts[0] === "addenv") await viewAddEnv(parts[1] || "");
    else if (parts[0] === "envto") await viewPlaceEnv(parts[1] || "", parts[2] || "");
    else if (parts[0] === "adddevice") await viewAddDevice();
    else if (parts[0] === "blueprints") await viewBlueprints();
    else if (parts[0] === "blueprint") await viewBlueprint(parts[1], parts[2] || "files");
    else if (parts[0] === "newblueprint") await viewNewBlueprint();
    else if (parts[0] === "addown") await viewNewBlueprint(true);
    else if (parts[0] === "blueprint-import") await viewImport(parts[1]);
    else if (parts[0] === "environments") await viewEnvironments(parts[1] || "", parts[2] || "");
    else if (parts[0] === "newenv") await viewEnvironments("", "new");
    else if (parts[0] === "toolsets") await viewToolsets(parts[1] || "", parts[2] || "");
    else if (parts[0] === "newtoolset") await viewNewToolset();
    else if (parts[0] === "addcontainer") await viewAddContainer(parts[1] || "");
    else if (parts[0] === "install") await viewInstall(parts[1]);
    else if (parts[0] === "screenpop") await viewScreenPop(parts[1] || "", parts[2] || "", parts[3] || "");
    else $main.innerHTML = '<p>Not found. <a href="#/">Machines</a></p>';
    fillHostActions();
  } catch (e) {
    if (e.message !== "unauthorized") $main.innerHTML = `<p class="panel"><span class="badge bad">error</span> ${esc(e.message)}</p>`;
  } finally {
    clearTimeout(loading);
    if (!routeLeft(mine)) document.body.classList.remove("pageloading");
  }
}

// hashNav as other modules set it (an import can't be assigned to).
export function setHashNav(value) { hashNav = value; }
