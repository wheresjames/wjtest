// wjtest's web UI: Machines › Docker: its cards, aliases, and environments where they're put. (ui/app.js loads the modules.)
import { $main, link, state } from "./core.js";
import { api, esc, toast } from "./helpers.js";
import { badge, btn, copyCmd, guardBtn, holdBtn, infoTip, longBtn, memMeter, onNode, pageHead, updateHoldBtn, whereLink } from "./screentools.js";
import { ago, changedBtn, changedTag, foldBtn, foldOpen, kindTag, menuSep, outdatedBadge, progSlot, stableOrder, usedAgo, wireFolds } from "./views.js";
import { buildCancel, buildLog, buildStatus, menu } from "./hardware.js";
import { bpOsIco, DOCKER_SUBS, engineSwitches, hubUnavailable, sico } from "./machines.js";
import { envDialog } from "./environments.js";
import { cnameWrap, newRunItem, reclaimCard, wireDocker } from "./dockerparts.js";
import { otherContainers, registriesPanel } from "./start.js";
import { containerLink, imageDetailBtn, imageLink, knowAdmin, layerLink, startContainerBtn, startImageBtn } from "./containers.js";
import { copySlot, pageTabs } from "./errors.js";
import { routeLeft, routeNow } from "./routing.js";
import { copyItem, dialog, field } from "./workbench.js";
import { sizeTxt } from "./disks.js";
import { refreshSoon } from "./theme.js";
import { apart, groupHint, groupMember, groupNodes } from "./groups.js";
import { bpLink } from "./blueprints.js";
import { engineNets, engineNetsHtml, groupChip, netChip } from "./networks.js";

// Docker's cards: each target (its images and containers as a tree), and the runs on other
// images; on the Dashboard (inUse) only what's busy. Each card is a table of its own, with
// the same column widths (dtable), so the cards line up.
// A Docker image row's aliases, edited in place (✎): a target's (its setup image is what its
// name and aliases run on), a tools layer's (layer:<key>), a saved layer's (image:<id>).
// The pencil sticks to the last alias (or "no alias"), so it never wraps onto a line of its own.
// An environment where it's put (r: envs.env_rows() or vmenvs.env_rows()): built, out of date or not built.
// r.mine: this computer's, on another computer's machine (vmenvs.node_env_rows()), on that one's
// page: changed as one here is, always asked of this computer. The page's own ones aren't.
const theirs = (r) => state.where && !r.mine;
const HERE = { cwhere: "" };
export const placeName = (p) => p.replace(/^vm:/, "");
export const envRef = (r) => `${r.env}@${r.target}`;
const envQ = (r) => `/envs/${encodeURIComponent(r.env)}/places?target=${encodeURIComponent(r.target)}`;
const jobLink = (r) => (r.mine ? whereLink("", `job/${r.building}`) : link(`job/${r.building}`));
export function envState(r) {
  if (r.lb) {
    const b = badge("building", "run");
    return `${r.building ? `<a href="${jobLink(r)}">${b}</a>` : b} ${progSlot(`${r.mine ? r.target.split("/").pop() : placeName(r.target)}/${r.lb.key}`, r.lb.progress || { progress: null, status: "starting…" })}`;
  }
  if (r.building) return `<a href="${jobLink(r)}">${badge("building", "run")}</a>`;
  if (r.problem) return `<span title="${esc(r.problem)}">${badge("problem", "bad")}</span>`;
  return r.state === "old" ? `<span title="Out of date: ${esc(r.why)}. It's built again when it's next run, or with Rebuild.">${badge("out of date", "warn")}</span>`
    : r.state === "none" ? `<span class="muted">not built</span>` : "";
}
// Build and Rebuild start a long build (a VM installing tools, often many GB): held, as an update is.
// While it builds: Cancel (its job's, or the CLI's that builds it, as Ctrl+C there).
export const envBuild = (r) => (theirs(r) ? "" : r.mine && r.building ? buildCancel(r.building, `building ${r.env}`, HERE) : r.mine && r.lb ? "" : r.building || r.lb ? cancelBuild(r.target.startsWith("vm:") ? r.target.slice(3) : "", r.lb?.key, r.building, r.env)
  : r.problem || r.state === "built" ? ""
  : r.state === "old" ? updateHoldBtn("Rebuild", { envbuild: envRef(r), title: `Out of date: ${r.why}. Builds it again.` })
  : longBtn("Build", { envbuild: envRef(r), title: "Build it now (else: when it's first run)." }));
// A layer's build: its job's Cancel, else (a CLI builds it: term, lease, check) the CLI asked to
// stop, as Ctrl+C would.
export const cancelBuild = (guest, key, job, what) => (job ? buildCancel(job, `building ${what || key}`)
  : guest && key ? guardBtn("Cancel", { act: `DELETE /layers/${encodeURIComponent(guest)}/${encodeURIComponent(key)}/hold`, label: `cancel building ${what || key}`, reload: "1",
    confirm: `Cancel building ${what || key}? The command building it (wjtest term, lease, check…) stops as with Ctrl+C: its VM stops, and what it built so far is kept as ${key}.failed.` })
  : "");
// What else happens when a layer goes, for its Remove's question ("": nothing to say).
function layerGoes(users, projs = []) {
  const of = (k) => users.filter((u) => u.kind === k && !u.blocks).map((u) => u.name);
  const envs = of("environment"), above = of("tools layer"), runs = of("run");
  return [envs.length ? ` ${envs.join(", ")} ${envs.length > 1 ? "are" : "is"} built again when next run.` : "",
    above.length ? ` The tools layer${above.length > 1 ? "s" : ""} on it go${above.length > 1 ? "" : "es"} too.` : "",
    projs.length ? ` The project images on it go too (${[...new Set(projs.map((p) => p.project || p.tag))].join(", ")}): their next run builds them again.` : "",
    runs.length ? " Runs that used it keep their results." : ""].join("");
}
// A saved layer's Remove: kept only by an alias naming it or what's saved on it.
const tweakRemove = (tw) => {
  const users = tw.users || [], stop = users.filter((u) => u.blocks);
  return stop.length ? `<button disabled title="${esc(`Kept by ${stop.map((u) => `${u.kind} ${u.name}`).join(", ")}: remove ${stop.length > 1 ? "those" : "that"} first`)}">Remove</button>`
    : holdBtn("Remove", { act: `DELETE /docker/layers/${tw.image}`, label: `remove saved layer ${tw.image}`, reload: "1", confirm: `Remove the saved layer ${tw.image}?${layerGoes(users)}` });
};
export const envItems = (r) => (theirs(r) ? [] : [r.problem ? "" : addEnvHere(r.target.startsWith("vm:") && r.mine ? `vm:${r.target.split("/").pop()}` : r.target, r.env),
  btn("Edit environment…", { envtools: r.env }),
  menuSep,
  r.id ? guardBtn("Delete image", { ...HERE, act: `DELETE ${envQ(r)}&image=1`, label: `delete ${r.env}'s image`, reload: "1",
    confirm: `Delete the image of ${r.env} on ${placeName(r.target)}? ${r.env} stays here, not built.` }) : "",
  guardBtn(`Take off this ${r.target.startsWith("vm:") ? "machine" : "image"}`, { ...HERE, act: `DELETE ${envQ(r)}`, label: `take ${r.env} off ${placeName(r.target)}`, reload: "1",
    confirm: `Take ${r.env} off ${placeName(r.target)}? Its image goes too, when nothing else needs it. The environment itself stays.` }),
  envDelItem(r)]);
// Delete environment, in that menu: whether it can be is asked as the menu opens (envKnown: the
// environments as last asked). A built-in one has none.
let envKnown = null;
function envDelItem(r) {
  const x = envKnown?.find((y) => y.name === r.env);
  if (x?.builtin) return "";
  const slot = `data-envdelslot="${esc(JSON.stringify({ env: r.env, target: r.target, building: !!(r.building || r.lb) }))}"`;
  const others = x?.on.map((p) => p.target).filter((t) => t !== r.target) || [];
  const on = (envKnown || []).filter((y) => y.name !== r.env && envParts(y.base).includes(r.env)).map((y) => y.name);
  const why = !envKnown ? "Checking what uses it" : !x ? "It isn't one of this computer's environments" : r.building || r.lb ? "It's being built: cancel that first"
    : others.length ? `Also on ${others.map(placeName).join(", ")}: take it off there first` : on.length ? `${on.join(", ")} ${on.length > 1 ? "are" : "is"} built on it` : "";
  return `<span class="envdel" ${slot}>${why ? `<button type="button" disabled title="${esc(why)}">Delete environment</button>`
    : holdBtn("Delete environment", { envdelete: r.env, target: r.target, title: `Takes ${r.env} off ${placeName(r.target)} and out of Environments` })}</span>`;
}
const envParts = (base) => String(base || "").split(/[+@]/);
async function envDelAsk(slots) {
  try { envKnown = await api("/envs", { quiet: true, local: true }); } catch (_) { return; }
  for (const el of slots) el.outerHTML = envDelItem(JSON.parse(el.dataset.envdelslot));
}
async function envDelete(env, target) {
  await api(envQ({ env, target }), { method: "DELETE", local: true });
  await api(`/envs/${encodeURIComponent(env)}`, { method: "DELETE", local: true });
  toast(`${env} deleted`);
}
// Add environment's page for a place on the page shown (another computer's machine too; its Docker
// images take none of this computer's). on: an environment it starts from.
const envTo = (target, on = "") => (state.where && !target.startsWith("vm:") ? ""
  : whereLink("", `envto/${encodeURIComponent(state.where ? `vm:${state.where}/${target.slice(3)}` : target)}${on ? `/${encodeURIComponent(on)}` : ""}`));
export const addEnvLink = (target) => (envTo(target) ? `<a class="addenv" href="${envTo(target)}">+ Add environment</a>` : "");
export const addEnvHere = (target, on = "") => (envTo(target) ? btn("Add environment here…", { href: envTo(target, on), title: on ? `An environment in a layer on ${on}` : "An environment on this setup" }) : "");
// An unnamed one: built from a list of tools, which isn't in Environments. Naming puts it there.
const nameEnvAttrs = (target, tools) => ({ envname: target, envtoolset: JSON.stringify({ toolsets: tools.toolsets || [], packages: tools.packages || [] }) });
// copy: a project's environment (its wjtest.toml); `from` names the project(s) when known.
export const nameEnvItem = (target, tools, copy = false, from = "") => btn(copy ? "Copy to environments…" : "Name it…", { ...nameEnvAttrs(target, tools),
  title: copy ? `Defined in ${from ? `${from}'s` : "a project's"} wjtest.toml, so it's changed there. This keeps a copy of its list of tools in Environments (config.toml), under a custom name: the project's stays as it is` : "Keep its list of tools in Environments, under a name" });
// An environment defined in a project's wjtest.toml: the project's name beside it ("project": not
// recorded which).
export const projChip = (p) => ` <span class="pchip" title="${esc(p ? `Defined in ${p}'s wjtest.toml: change it there` : "Not in config.toml: defined in a project's wjtest.toml, or taken out of config.toml since")}">${esc(p || "project")}</span>`;
// The project(s) whose wjtest.toml defines a layer's environment, "" when not recorded.
export const projNames = (l) => [...new Set((l.envs || []).map((e) => l.env_projects?.[e]).filter(Boolean))].join(", ");
export const nameEnvIcon = (target, tools) => { const a = nameEnvAttrs(target, tools); return ` <span class="help nameenv"><button type="button" class="helpbtn" data-envname="${esc(a.envname)}" data-envtoolset="${esc(a.envtoolset)}" aria-label="name this environment">
    <svg viewBox="0 0 16 16" width="11" height="11" aria-hidden="true"><path d="M2 2h5.5L14 8.5 8.5 14 2 7.5z" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linejoin="round"/><circle cx="5.2" cy="5.2" r="1.1" fill="currentColor"/></svg></button><span class="helptip" role="tooltip"><p>Built from a list of tools, so it can be built again.</p><p>Click to name it and keep it in Environments.</p></span></span>`; };
export const sameTools = (a, b) => {
  const k = (x) => JSON.stringify([[...new Set([].concat(x.toolsets || []))].sort(), Array.isArray(x.packages) || !x.packages ? [...(x.packages || [])].sort()
    : Object.entries(x.packages).filter(([, l]) => l.length).sort().map(([f, l]) => [f, [...l].sort()])]);
  return k(a) === k(b);
};
async function nameEnv(target, tools) {
  const [list, al, catalog] = await Promise.all([api("/envs"), api("/aliases").catch(() => ({})), api("/toolsets").catch(() => [])]);
  const same = list.find((x) => !x.base && sameTools(x, tools));
  const told = (n, l) => toast(l.find((x) => x.name === n)?.on.find((p) => p.target === target)?.state === "built"
    ? `${n} is in Environments, and uses this install.` : `${n} is in Environments. This install can't be used as it is, so its tools are installed again when ${n} is next used.`);
  if (same) {
    if (same.on.some((p) => p.target === target)) throw new Error(`${same.name} has these tools and is on ${placeName(target)} already. This is an older install of it.`);
    if (!await dialog(`Use ${same.name}?`, `<p>The environment <strong>${esc(same.name)}</strong> has the same tools. Add it to ${esc(placeName(target))}?</p>`, { submit: "Add" })) return;
    await api(`/envs/${encodeURIComponent(same.name)}/places`, { method: "POST", body: { target } });
    told(same.name, await api("/envs").catch(() => []));
    refreshSoon(0);
    return;
  }
  const taken = new Set([...Object.keys(al.aliases || {}), ...Object.keys(al.layers || {}), ...list.map((y) => y.name)]);
  const words = toolNames(tools);
  const f = await dialog("Name this environment", field("Name", `<input name="n" class="text" value="${esc(words.length ? envNameFor([words.slice(0, 4).join("-")], taken, catalog) : "")}" pattern="[a-z0-9][a-z0-9_\\-]{0,47}" required autocomplete="off">`), { submit: "Save" });
  if (!f) return;
  const name = f.n.trim();
  if (taken.has(name)) throw new Error(`The name ${name} is already taken. Choose another name.`);
  await api(`/envs/${encodeURIComponent(name)}`, { method: "PUT", body: tools });
  await api(`/envs/${encodeURIComponent(name)}/places`, { method: "POST", body: { target } });
  told(name, await api("/envs").catch(() => []));
  refreshSoon(0);
}
export const toolNames = (r) => [...(r.toolsets || []), ...(Array.isArray(r.packages) ? r.packages : [])];
export async function buildEnv(ref) {
  const job = await api("/containers/tools", { method: "POST", body: { name: ref }, local: true });
  toast(`building ${ref.split("@")[0]} (${job.id})`);
  refreshSoon(0);
}
// A name to start with: what's in it (git-python); one tool's alone would be the tool's (catalog):
// conda-env.
export function envNameFor(tools, taken, catalog = []) {
  let stem = tools.slice(0, 3).join("-").replace(/[^a-z0-9-]+/g, "-").replace(/^-+|-+$/g, "").slice(0, 40) || "tools";
  if (catalog.some((t) => t.id === stem)) stem += "-env";
  let n = stem;
  for (let i = 2; taken.has(n); i++) n = `${stem}-${i}`;
  return n;
}
export const aliasCell = (kind, ref, names, rest = "") => {
  const chip = (n) => `<span class="achip" title="${esc(n)}">${esc(n)}</span>`;
  const tip = `${kind === "env" ? "Edit its alias: a short name that runs it. Clear it to remove it."
    : kind === "layer" ? "Edit its aliases: names that start VMs on this layer as it is (not on what replaces it when it's built again)"
    : "Edit its aliases: custom short names that run on it"}`;
  // The last bubble (or "no alias") is the button that edits them, its pen inside.
  const last = names.length ? `<button type="button" class="achip abtn aedit" title="${tip}" aria-label="Edit aliases"><span class="aname">${esc(names[names.length - 1])}</span> <span class="apen">✎</span></button>`
    : `<button type="button" class="achip abtn anone aedit" title="${tip}" aria-label="Add an alias">no alias <span class="apen">✎</span></button>`;
  return `<span class="acell" data-akind="${kind}" data-aref="${esc(ref)}" data-anames="${esc(names.join(" "))}">${names.slice(0, -1).map(chip).join(" ")}${names.length > 1 ? " " : ""}<span class="alast">${last}</span></span>${rest ? ` <span class="muted">${rest}</span>` : ""}`;
};
export const DCARD = '<div class="panel list mcard dcard"><table class="ctable dtable"><colgroup><col class="c1"><col class="c2"><col class="c3"><col class="c4"></colgroup>';
export const DCARD_END = "</table></div>";
const dockerTag = (c) => `<span class="etag" title="Containers, by ${esc(c.engine || "docker")}">${c.engine === "podman" ? "Podman" : "Docker"}</span>`;
export function dockerCards(c, inUse = false) {
  const targets = c.targets.map((t) => t.target);
  const targetOf = (name) => targets.filter((t) => name.startsWith(`wjtest-${t}-`)).sort((a, b) => b.length - a.length)[0];
  // A container's target: the image it was made from (a test run's, a `wjtest run`'s), else its name.
  const imageTarget = (img) => targets.find((t) => img === `wjtest-${t}` || String(img).startsWith(`wjtest-${t}:`));
  // The target its image says (labels are inherited: a tools layer's, a saved layer's), else
  // by its image's name, else by its own.
  const targetFor = (r) => (r.target && targets.includes(r.target) ? r.target : "") || imageTarget(r.image || "") || targetOf(r.name);
  const { rest: single, groups } = apart(c.running);       // a group's containers: a card of its own
  const runs = single.filter((r) => !r.name.startsWith("wjtest-browse-") && targetFor(r));
  // A container: made from an image, running or stopped (a run kept for a look).
  // A run's (wjtest run) shows by its run, linked; one kept for a look says until when, and
  // Discard ends it as the run's page does.
  const runRow = (t, r, last, depth, older, cur = false) => {
    const id = groupMember(r.name)?.part || (r.run ? r.run : r.name.startsWith(`wjtest-${t.target}-`) ? r.name.slice(`wjtest-${t.target}-`.length) : r.name);
    const hint = groupHint(r.name);                      // a group's: what its image's labels say of a run isn't its own
    const runOf = r.run && !hint ? ` <a href="${link(`run/${encodeURIComponent(r.run)}`)}" class="muted" title="the run it's from">run</a>` : "";
    const keptTag = r.kept ? ` <span title="${esc(r.kept.expires ? `Kept for a look until ${new Date(r.kept.expires * 1000).toLocaleString()} (wjtest shell ${r.run})` : `Kept for a look (wjtest shell ${r.run})`)}">${badge("kept", "")}</span>` : "";
    const browse = `<button data-cbrowse="${esc(t.target)}" data-container="${esc(r.name)}">Browse files</button>`;
    const gone = r.kept ? holdBtn("Discard", { act: `/runs/${encodeURIComponent(r.run)}/discard`, label: `discard ${r.run}'s container`, reload: "1",
      confirm: `Discard ${r.run}'s kept container and what's in it?` })
      : holdBtn("Remove", { dact: "remove", name: r.name, confirm: `Remove ${r.name} and what it wrote?` });
    const who = (t.leases || []).map((l) => badge(`${l.user}${l.label ? ` · ${l.label}` : ""}`, "run")).join(" ");
    const paused = r.state === "paused";
    const state = paused ? `${badge("paused", "run")} <span class="muted">${esc(r.status || "")}</span>`
      : r.up ? `${badge("running", "live")} <span class="muted">up ${esc(String(r.since || r.status).replace(/ ago$/, ""))}</span>`
        : `${badge(r.state || "stopped", "")} <span class="muted">${esc(r.status || "")}</span>`;
    return `<tr class="sub run d${depth}${cur ? " cur" : ""}"><td><span class="ctree">${last ? "└" : "├"}</span>
        ${kindTag("container", "container")} ${containerLink(r.name, `<span class="mono" title="${esc(r.name)}">${esc(id)}</span>`)}${runOf}${hint || !r.up ? "" : netChip(state.where, r.name)}${keptTag}${older ? ` <span title="Made from an image that has been replaced since">${badge("older image", "warn")}</span>` : ""}</td>
      <td>${state}</td>
      <td>${r.up ? `${who || '<span class="muted">-</span>'}${progSlot(t.target, t.progress)}` : ""}</td>
      <td class="acts"><div class="row">${hint ? menu([btn("Watch", { href: link(`running/container/${encodeURIComponent(r.name)}`) }), r.up ? browse : browseBtn(t.target, r.name)]) : paused ? btn("Resume", { dact: "unpause", name: r.name, title: "Carry on where it was paused" }) : ""}${hint ? "" : r.up || paused ? holdBtn("Stop", { dact: "stop", name: r.name,
          confirm: `Stop ${r.name}? A test run's: that ends ${t.target}'s part of it (it shows as failed); the run's other targets carry on. One removed when it stops goes with what it wrote; a kept one stays, stopped.` }) +
        menu([btn("Watch", { href: link(`running/container/${encodeURIComponent(r.name)}`) }),
          r.up ? btn("Pause", { dact: "pause", name: r.name, title: "Freeze it where it is (a test run's waits meanwhile, and may time out)" }) : "",
          browse, btn("Save as layer…", { csave: r.name, title: "What's in it now, saved as a named layer to start from" })])
        : (r.kept ? browseBtn(t.target, r.name) : startContainerBtn(r.name, "Start it again: the same container"))
          + menu([btn("Watch", { href: link(`running/container/${encodeURIComponent(r.name)}`) }), r.kept ? startContainerBtn(r.name, "Start it again: the same container (wjtest shell does too)") : browseBtn(t.target, r.name),
            btn("Save as layer…", { csave: r.name, title: "What's in it, saved as a named layer to start from" }),
            menuSep, gone])}</div></td></tr>`;
  };
  // " · 1 running", " · 2 containers (1 running)": what's made from an image, by state.
  const countUp = (kids) => { const n = kids.filter((r) => r.up).length;
    return !kids.length ? "" : n === kids.length ? ` · ${n} running` : ` · ${kids.length} container${kids.length === 1 ? "" : "s"}${n ? ` (${n} running)` : ""}`; };
  const browseBtn = (target, name) => `<button data-cbrowse="${esc(target)}" data-container="${esc(name)}" data-stopped="1" title="Its files as it left them">Browse files</button>`;
  // Rebuilding a target's setup image (asking first when its base is outdated too) or its base.
  const rebuildSetupC = (t) => (t.base_outdated
    ? btn(t.setup_outdated ? "Rebuild setup (outdated)…" : "Rebuild setup…", { rebuildchoice: "container", name: t.target })
    : longBtn(t.setup_outdated ? "Rebuild setup (outdated)" : "Rebuild setup", { act: `/containers/${t.target}/setup`, label: `rebuild ${t.target}'s setup`,
      title: `wjtest's setup image again, on the base there is. Running containers keep theirs; the project images on it are rebuilt by their next run.` }));
  const rebuildBaseC = (t) => longBtn(t.base_outdated ? "Rebuild base (outdated)" : "Rebuild base", { act: `/containers/${t.target}/update`, label: `rebuild ${t.target}`,
    title: "A fresh distribution image and desktop, then wjtest's setup on it.",
    tip: `It downloads packages, and the project images on it are rebuilt by their next run.` });
  // Outdated: one button on the target's row that brings both up to date (a fresh base, then
  // the setup on it), as Rebuild base does.
  // Only what's outdated: the setup alone on the base there is (seconds) when the base is up to
  // date; a fresh base (the distribution's image pulled again), then the setup, when it isn't.
  const updateC = (t) => (!t.base_outdated
    ? updateHoldBtn("Update", { act: `/containers/${t.target}/setup`, label: `update ${t.target}'s setup`,
      title: "Setup outdated: wjtest's setup image again, on the base there is. Running containers keep theirs; project images rebuild on their next run." })
    : updateHoldBtn("Update", { act: `/containers/${t.target}/update`, label: `update ${t.target}`,
      title: `${t.setup_outdated ? "Base and setup" : "Base"} outdated: ` +
        "a fresh distribution image and desktop, then wjtest's setup on it. Running containers keep theirs; project images rebuild on their next run." }));
  // Like machines: only the targets that are built (or being built); the others are added.
  // Built or building, and custom ones not built yet (saved with Add only): as VMs lists a machine before it's built.
  const networkItemC = (t) => `<button data-cnetwork="${esc(t.target)}" data-on="${t.network === false ? "" : "1"}" title="Whether its containers may reach the network">Network access…</button>`;
  // On the Dashboard (inUse): only those running a container, building or leased.
  const busy = (t) => t.building || (t.leases || []).length || runs.some((r) => r.up && targetFor(r) === t.target);
  const shown = stableOrder(inUse ? "containers-inuse" : "containers", c.targets.filter((t) => (inUse ? busy(t) : t.built || t.building || t.custom || (t.env_rows || []).length)), "target");
  const rows = shown.map((t) => {
    const mine = runs.filter((r) => targetFor(r) === t.target);
    const up = mine.filter((r) => r.up);
    const on = (ref) => mine.filter((r) => r.image === ref);
    const known = new Set([`wjtest-${t.target}`, `wjtest-${t.target}:latest`, ...(t.projects || []).map((x) => `wjtest-${t.target}:${x.tag}`)]);
    const onDesktop = [...on(`wjtest-${t.target}`), ...on(`wjtest-${t.target}:latest`)];
    // Made from an untagged image: an older setup image the tree shows (its id), else gone.
    const oldSetups = (t.tree?.bases || []).flatMap((b) => b.setups).filter((st) => !st.current && st.id);
    const onOld = (st) => mine.filter((r) => !known.has(r.image) && String(r.image).replace(/^sha256:/, "").startsWith(st.id));
    // On a tools layer or a saved layer: shown under that layer's row.
    const onLayer = (r) => /^wjtest-(tools|tweak|image):/.test(String(r.image)) || ["tools", "tweak"].includes(r.layer);
    const orphans = mine.filter((r) => !known.has(r.image) && !onLayer(r) && !oldSetups.some((st) => onOld(st).includes(r)));
    const desktopKids = [...onDesktop.map((r) => ({ r, older: false })), ...orphans.map((r) => ({ r, older: true }))];
    const projects = (t.projects || []);
    // As a machine's disks: each base, the setup images on it (the tagged one, older untagged
    // ones something still stands on), and the project images on each setup, where Docker
    // has them (layer_tree() in the daemon); the containers running on each.
    // No tree: nothing built yet (a first build: only its building row).
    const tree = t.tree || { bases: [], unplaced: [] };
    const byTag = new Map(projects.map((x) => [x.tag, x]));
    const when = (iso) => (iso ? `<span class="muted" title="${esc(iso)}">· ${ago(Date.parse(iso) / 1000)}</span>` : "");
    const lines = [];
    // An environment's layer whose environment asks for something else now (envs.changed_since):
    // said on it, and on the project images built on it; its next use builds a new one.
    const projectRow = (x, last, depth, cur = false, changed = []) => {
      const kids = on(`wjtest-${t.target}:${x.tag}`);
      lines.push(`<tr class="sub d${depth}${cur ? " cur" : ""}"><td><span class="ctree">${last ? "└" : "├"}</span>
          ${kindTag("layer", "project")} ${imageLink(`wjtest-${t.target}:${x.tag}`, `<span title="${esc(`${x.tag}${x.packages?.length ? `: ${x.packages.join(" ")}` : ""}`)}">${esc(x.project || x.tag)}</span>`)} <span class="muted mono">${esc(x.tag.split("-").pop())}</span>${changed.length ? ` ${changedTag(changed, true)}` : ""}</td>
        <td>${esc(x.size || "")} <span class="muted">· ${esc(x.created || "")}</span></td>
        <td class="muted">${countUp(kids).replace(/^ · /, "")}</td>
        <td class="acts"><div class="row">${startImageBtn(`wjtest-${t.target}:${x.tag}`, true)}${menu([imageDetailBtn(`wjtest-${t.target}:${x.tag}`), `<button data-cbrowse="${esc(t.target)}" data-image="${esc(x.tag)}">Browse files</button>`,
            `<button data-cadded="${esc(t.target)}" data-image="${esc(x.tag)}" title="the files and packages it adds to the ${esc(t.target)} image">What it adds</button>`,
            menuSep, guardBtn("Remove image", { act: `DELETE /containers/${t.target}/images/${x.tag}`, label: `remove ${t.target}:${x.tag}`,
              confirm: `Remove ${x.project}'s ${t.target} image? Its next test run builds it again.` })])}</div></td></tr>`);
      kids.forEach((r, i) => lines.push(runRow(t, r, i === kids.length - 1, depth + 1, false, cur)));
    };
    const many = tree.bases.reduce((n, b) => n + b.setups.length, 0) + (tree.unplaced.length ? 1 : 0) > 1;
    // "current": which base and setup the target's name runs on, said only when there's an
    // older one beside them to tell apart (alone, every image is the current one).
    const curTag = `<span title="The one ${esc(t.target)} runs on: new containers and project images start from it; the untagged ones are older">${badge("current", "ok")}</span>`;
    // Tools layers: each with its toolsets, what uses it (aliases, projects,
    // runs), its state, the saved layers (tweaks) on it, and what's built or running on those.
    const layerAliases = Object.entries(c.layer_aliases || {});
    const aliasesFor = (full) => layerAliases.filter(([, v]) => full && v.startsWith("image:")
      && full.replace(/^sha256:/, "").startsWith(v.replace(/^image:(sha256:)?/, ""))).map(([a]) => a);
    // The environments put on this target, each with its image's row when it has one.
    const envRows = t.env_rows || [];
    const rowOf = new Map();
    const walkRows = (l) => (l || []).forEach((x) => { rowOf.set(x.full, x); walkRows(x.children); });
    tree.bases.forEach((b) => b.setups.forEach((st) => walkRows(st.tools)));
    walkRows(tree.tools_unplaced);
    walkRows(t.loose_tools);
    const asEnv = new Set(envRows.filter((r) => rowOf.has(r.id)).map((r) => r.id));
    // Two with the same tools share an image: what's on it is drawn once, under the first.
    const drawn = new Set();
    const envItemsOn = envRows.map((r) => {
      const x = rowOf.get(r.id);
      const again = x && drawn.has(r.id);
      if (x) drawn.add(r.id);
      return { ...(x || { toolsets: r.toolsets, packages: Array.isArray(r.packages) ? r.packages : [], users: [], key: r.key }),
        ...(again || !x ? { tweaks: [], projects: [], children: [] } : {}), again, r, image: !!x };
    });
    // What Remove on the card takes along.
    const envAliases = envRows.map((r) => r.alias).filter(Boolean);
    const envsGo = envRows.length ? ` Its environments come off it with their images: ${envRows.map((r) => r.env).join(", ")}${envAliases.length ? ` (alias${envAliases.length === 1 ? "" : "es"} ${envAliases.join(", ")})` : ""}. The lists of tools stay.` : "";
    const othersOn = (l) => (l || []).filter((x) => !asEnv.has(x.full));
    const toolsRows = (rowsT, depth, cur, lastGroup) => {
      rowsT.forEach((x, i) => {
        const r0 = x.r, image = r0 ? x.image : true;
        const ref = x.current ? `wjtest-tools:${x.key}` : x.full;
        const kids = x.again || !image ? [] : mine.filter((r) => r.image === ref || (x.current && r.layer === "tools" && r.key === x.key && r.image === ref));
        const projs = (x.projects || []).map((tag) => byTag.get(tag)).filter(Boolean);
        const last = lastGroup && i === rowsT.length - 1;
        // An environment of this computer's built here (a run used it) but not added here: said,
        // with Add to this image in its menu. Only when the layer is that one environment's now.
        const unplaced = !r0 && x.current && !state.where && (x.current_for || []).length === 1 ? x.current_for[0] : "";
        const usedBy = [...new Set(projs.map((p) => p.project || p.tag))];
        const notAdded = unplaced ? `<span title="${esc(`Built because ${usedBy.length ? `${usedBy.join(", ")}'s runs use` : "a run used"} ${unplaced}, but ${unplaced} isn't one of ${t.target}'s environments. Add it here (its menu: Add to this image) to keep it up to date, start containers from it and give it an alias.`)}">${badge("not added", "")}</span>` : "";
        const badges = [r0 || x.current || (x.envs || []).length ? "" : `<span title="An Update made a newer one">${badge("older", "")}</span>`, notAdded,
          r0 ? envState(r0) + (!image && r0.base ? ` <span class="muted">on ${esc(r0.base)}</span>` : "") : x.on_old_setup ? `<span title="The setup under it was rebuilt">${badge("on an old setup", "warn")}</span>` : "",
          r0?.state === "built" && x.outdated ? `<span title="Its packages are more than a month old: Get newer packages, in its menu">${badge("old packages", "")}</span>` : "",
          x.check && !x.check.ok ? badge("broken", "bad") : ""].filter(Boolean).join(" ");
        const users = x.users || [];
        // Kept only by what can't be had again (an alias naming its image, a container saved on
        // it); what's built again is said when it goes.
        const stop = users.filter((u) => u.blocks);
        // An environment's, or one no environment makes now: a project's own, or one left behind.
        const projUse = users.filter((u) => u.kind === "project").map((u) => u.name);
        const made = (x.envs || []).join(", ");
        const label = r0 ? esc(r0.env) : projUse.length ? `<span class="muted">for ${esc(projUse.join(", "))}</span>`
          : `<span class="muted">${made ? esc(made) : "unnamed"}</span>`;
        const nameIt = !r0 && !projUse.length && x.recorded && !state.where;
        const asked = { toolsets: x.toolsets, packages: x.packages };
        const oldTag = (x.changed || []).length && !state.where ? changedTag(x.changed)
          : r0 || projUse.length || !made || (x.current_for || []).length ? "" : `<span title="No environment makes it now: ${esc(made)} isn't there any more, or doesn't ask for this">${badge("left over", "")}</span>`;
        lines.push(`<tr class="sub d${depth}${cur ? " cur" : ""}"><td><span class="ctree">${last ? "└" : "├"}</span>
            ${kindTag("env", "env")} ${image ? layerLink(ref, label, x.current ? ref : `image:${String(x.full || x.id || "").replace(/^sha256:/, "").slice(0, 12)}`) : `<span>${label}</span>`}${nameIt && !made ? nameEnvIcon(t.target, asked) : ""} <span class="chiplist fit">${x.toolsets.map((n) => `<span class="pkchip">${esc(n)}</span>`).join("")}${x.packages.length ? `<span class="pkchip" title="${esc(x.packages.join(" "))}">+${x.packages.length} packages</span>` : ""}<button type="button" class="pkchip pkmore" hidden></button></span> ${oldTag} ${badges}</td>
          <td>${image ? `${sizeTxt(x.size)} ${when(x.created)}` : ""}</td>
          <td>${r0 ? aliasCell("env", envRef(r0), r0.alias ? [r0.alias] : [], esc(countUp(kids).replace(/^ · /, "")))
            : `<span class="muted">${esc(countUp(kids).replace(/^ · /, ""))}</span>`}</td>
          <td class="acts"><div class="row">${r0 ? envBuild(r0) : changedBtn(x.changed, t.target)}${image && r0?.state !== "old" ? startImageBtn(ref, true) : ""}${menu([image ? imageDetailBtn(ref) : "", image && x.recorded ? btn("What it has…", { ctoolinfo: x.key }) : "",
            image && x.recorded && x.key ? copyItem("docker", x.key, `tools layer ${x.key}`) : "",
            r0?.state === "built" ? btn("Get newer packages", { act: `/containers/tools/${x.key}/update`, label: `rebuild ${r0.env}`, title: "Built again with the newest packages" }) : "",
            !r0 && x.recorded && x.on_old_setup ? longBtn("Rebuild on the current setup", { crebuild: x.key, title: "Its tools, built on the current setup: a new layer. The old one stays while something uses it." }) : "",
            ...(r0 ? envItems(r0) : [unplaced ? btn("Add to this image", { envplace: unplaced, target: t.target, title: `${unplaced} becomes one of ${t.target}'s environments, on this layer (nothing is built)` }) : "", unplaced ? addEnvHere(t.target, unplaced) : "",
              nameIt ? nameEnvItem(t.target, asked) : "", menuSep, !stop.length ? guardBtn("Remove", { act: x.current ? `DELETE /containers/tools/${x.key}` : `DELETE /docker/layers/${x.id}?with_above=1`, label: `remove ${made || "tools layer"} ${x.key || x.id}`, reload: "1",
              confirm: `Remove ${made ? `this ${made} layer` : `tools layer ${x.key || x.id}`} (${x.toolsets.join(", ") || "packages"})?${layerGoes(users, projs)}${!x.current && (x.children || []).length ? ` The ${plural(countLayers(x.children), "layer")} on it go${countLayers(x.children) === 1 ? "es" : ""} too.` : ""}${x.current ? "" : " Containers made from any of them are stopped and deleted."}` })
              : `<button disabled title="${esc(`Kept by ${stop.map((u) => `${u.kind} ${u.name}`).join(", ")}: remove ${stop.length > 1 ? "those" : "that"} first`)}">Remove</button>`])])}</div></td></tr>`);
        x.tweaks.forEach((tw, k) => {
          const tref = `wjtest-tweak:${tw.image}`;
          const tal = aliasesFor(tw.full);
          const tkids = mine.filter((r) => r.image === tref);
          const tprojs = projs.filter((p) => p.built_on === tw.full);
          lines.push(`<tr class="sub d${depth + 1}${cur ? " cur" : ""}"><td><span class="ctree">${k === x.tweaks.length - 1 && !projs.length && !kids.length ? "└" : "├"}</span>
              ${kindTag("tweak", "saved")} ${imageLink(tref, `<span class="mono">${esc(tw.image)}</span>`)} <span class="muted">${esc(tw.name || "")}</span>
              ${tw.check && !tw.check.ok ? `<span title="${esc(`wjtest's session check failed on it: ${tw.check.detail}`)}">${badge("broken", "bad")}</span>` : ""}</td>
            <td>${sizeTxt(tw.size)} <span class="muted">· ${tw.saved ? ago(tw.saved) : ""}</span></td>
            <td>${aliasCell("image", tw.full, tal, countUp(tkids))}</td>
            <td class="acts"><div class="row">${startImageBtn(tref, true)}${menu([imageDetailBtn(tref), btn("Name it…", { cnameit: "", full: tw.full }),
              copyItem("docker", tw.image, `saved container ${tw.image}`), menuSep, tweakRemove(tw)])}</div></td></tr>`);
          tprojs.forEach((p, j) => projectRow(p, j === tprojs.length - 1 && !tkids.length, depth + 2, cur));
          tkids.forEach((r, j) => lines.push(runRow(t, r, j === tkids.length - 1, depth + 2, false, cur)));
        });
        const own = projs.filter((p) => !x.tweaks.some((tw) => p.built_on === tw.full));
        // Tools layers on this one (a project's [prepare] toolsets on its environment's).
        if ((x.children || []).length) toolsRows(x.children, depth + 1, cur, !own.length && !kids.length);
        own.forEach((p, j) => projectRow(p, j === own.length - 1 && !kids.length, depth + 1, cur, x.changed || []));
        kids.forEach((r, j) => lines.push(runRow(t, r, j === kids.length - 1, depth + 1, false, cur)));
      });
    };
    // A build under way: a new base (update, a first build) above the tree; a new setup image
    // first under its base.
    // A first build (nothing under it yet) is one job for both: its base, then its setup.
    const first = !tree.bases.length && !tree.unplaced.length;
    const buildRow = (depth, label) => `<tr class="sub d${depth} building"><td><span class="ctree">${first ? "└" : "├"}</span>
        ${kindTag(label === "base" ? "base" : "setup")} <span class="muted">${first ? "building, then its setup…" : "building…"}</span></td>
      <td colspan="2">${buildStatus(t.building, null)}</td><td class="acts"><div class="row">${buildLog(t.building)}${buildCancel(t.building, `building ${t.target}`)}</div></td></tr>`;
    if (t.building && t.build_action !== "setup") lines.push(buildRow(1, "base"));
    // Remove an older base and everything on it: its setups, their project images, and the
    // containers made from any of them (the confirmation counts each).
    const plural = (n, w) => `${n} ${w}${n === 1 ? "" : "s"}`;
    // Removing what's built on a layer: its environment layers (each with those on it) and project
    // images, for the button's label and its question.
    const countLayers = (rows) => (rows || []).reduce((n, r) => n + 1 + countLayers(r.children), 0);
    const projectsIn = (rows) => (rows || []).flatMap((r) => [...(r.projects || []), ...projectsIn(r.children)]);
    const withWhat = (rows, projects) => {
      const n = countLayers(rows), p = (projects || []).length + projectsIn(rows).length;
      const parts = [n ? plural(n, "environment layer") : "", p ? plural(p, "project image") : ""].filter(Boolean);
      return parts.length ? `Remove (with ${parts.join(", ")})` : "Remove";
    };
    const onIt = (rows, projects) => {
      const n = countLayers(rows), tags = [...(projects || []), ...projectsIn(rows)];
      return [n ? `: ${plural(n, "environment layer")} (built again when an environment next needs one)` : "",
        tags.length ? `${n ? "," : ":"} ${plural(tags.length, "project image")} (${tags.join(", ")}: their next runs build them again on the current setup)` : ""].join("");
    };
    const removeOldBase = (b) => {
      const tags = b.setups.flatMap((st) => st.projects);
      const ctrs = new Set([...mine.filter((r) => String(r.image).replace(/^sha256:/, "").startsWith(b.id)),
        ...b.setups.flatMap((st) => onOld(st)), ...tags.flatMap((tag) => on(`wjtest-${t.target}:${tag}`))]);
      const parts = [plural(b.setups.length, "setup image"), tags.length ? plural(tags.length, "project image") : "",
        ctrs.size ? plural(ctrs.size, "container") : ""].filter(Boolean);
      return (ctrs.size ? holdBtn : guardBtn)(`Remove (with ${parts.join(", ")})`, {
        act: `DELETE /containers/${t.target}/bases/${b.id}`, label: `remove ${t.target}'s older base ${b.id}`, reload: "1",
        confirm: `Remove the older base image ${b.id} and everything on it: ${parts.join(", ")}${tags.length ? ` (${tags.join(", ")}): their next runs build them again on the current setup` : ""}?${ctrs.size ? " Its containers are stopped and deleted." : ""}` });
    };
    // Make current: an older setup and its base take the target's tags (a short hold against a
    // stray click); on a base, only when one setup stands on it (else the setup rows say which).
    const makeCurrentC = (sid) => guardBtn("Make current", { cmakecurrent: sid, target: t.target,
      title: `Make setup ${sid} and its base current: new containers and project images start from them; the images they replace stay, untagged, until removed.` });
    const baseMakeCurrentC = (b) => (b.setups.length === 1 ? makeCurrentC(b.setups[0].id)
      : b.setups.length > 1 ? `<button disabled title="${esc(`Several setups on it (${b.setups.map((x) => x.id).join(", ")}): use Make current on the intended one`)}">Make current</button>` : "");
    // The current base and setup can't be deleted: shown greyed, saying what to do instead.
    const deleteCurrentC = () => [menuSep, `<button disabled title="${esc(`The current image: new containers and project images start from it. Remove (the target's menu) removes the target's images${many ? "; Make current on an older one switches back, then this one can be removed" : ""}.`)}">Delete</button>`].join("");
    tree.bases.forEach((b, bi) => {
      const lastB = bi === tree.bases.length - 1 && !tree.unplaced.length;
      // The current branch (the tagged base, its setup and what's on it), marked when the
      // tree has another (older images something still stands on).
      const curB = many && b.current;
      lines.push(`<tr class="sub d1${curB ? " cur" : ""}"><td><span class="ctree">${lastB ? "└" : "├"}</span>
          ${kindTag("base")} ${b.id ? (b.current ? `${imageLink(`wjtest-${t.target}:base`, `<span class="mono">wjtest-${esc(t.target)}:base</span>`)} <span class="muted mono">${esc(b.id)}</span>${many ? ` ${curTag}` : ""}`
            : `${imageLink(b.id, `<span class="mono">${esc(b.id)}</span>`)} <span class="muted">untagged</span>`) : `<span class="muted" title="Built before base and setup were separate: no base image of its own">no separate base</span>`}${b.current && t.base_outdated ? ` ${outdatedBadge("outdated", "Rebuild base")}` : ""}</td>
        <td>${b.id ? `${sizeTxt(b.size)} ${when(b.created)}` : ""}</td>
        <td></td>
        <td class="acts"><div class="row">${b.id ? startImageBtn(b.current ? `wjtest-${t.target}:base` : b.id, true) : ""}${b.id || !tree.bases.some((x) => x.current) ? menu([b.id ? imageDetailBtn(b.current ? `wjtest-${t.target}:base` : b.id) : "",
          b.current ? `<button data-cbrowse="${esc(t.target)}" data-image="base">Browse files</button>` : "", b.current || !b.id ? rebuildBaseC(t) : "",
          b.id && !b.current ? baseMakeCurrentC(b) : "",
          b.current ? deleteCurrentC(t) : b.id ? [menuSep, removeOldBase(b)].join("") : ""]) : ""}</div></td></tr>`);
      if (t.building && t.build_action === "setup" && (b.current || !b.id) && bi === 0) lines.push(buildRow(2, "setup"));
      b.setups.forEach((st, si) => {
        const lastS = si === b.setups.length - 1;
        const stTag = st.current ? (many ? ` ${curTag}` : "") + (t.setup_outdated ? ` ${outdatedBadge("outdated", "Rebuild setup")}` : "")
          : ` <span class="muted" title="Untagged since another setup became current; Remove (its menu) or Clean up deletes it">untagged</span>`;
        // The aliases column: the target's on its current setup; nothing on an older one.
        const what = st.current ? aliasCell("target", t.target, t.aliases || []) : "";
        const curS = many && st.current;
        lines.push(`<tr class="sub d2${curS ? " cur" : ""}"><td><span class="ctree">${lastS ? "└" : "├"}</span>
            ${kindTag("setup")} ${st.current ? `${imageLink(`wjtest-${t.target}`, `<span class="mono">wjtest-${esc(t.target)}</span>`)} <span class="muted mono">${esc(st.id)}</span>`
              : st.id ? imageLink(st.id, `<span class="mono">${esc(st.id)}</span>`) : ""}${stTag}</td>
          <td>${st.size ? `${sizeTxt(st.size)} ${when(st.created)}` : ""}</td>
          <td class="${st.current ? "" : "muted"}">${what}</td><td class="acts"><div class="row">${st.id ? startImageBtn(st.current ? `wjtest-${t.target}` : st.id, true) : ""}${st.current ? menu([imageDetailBtn(`wjtest-${t.target}`), addEnvHere(t.target),
            `<button data-cbrowse="${esc(t.target)}" data-image="">Browse files</button>`, rebuildSetupC(t), deleteCurrentC(t)])
            : st.id ? menu([imageDetailBtn(st.id), b.id ? makeCurrentC(st.id) : "", menuSep, guardBtn(withWhat(st.tools, st.projects), {
              act: `DELETE /containers/${t.target}/setups/${st.id}`, label: `remove ${t.target}'s older setup ${st.id}`, reload: "1",
              confirm: `Remove the older setup image ${st.id} and everything built on it${onIt(st.tools, st.projects)}${b.id && !b.current && b.setups.length === 1 ? `, and the older base under it` : ""}? Containers made from any of them are stopped and deleted.` })]) : ""}</div></td></tr>`);
        const adding = st.current && !state.where && !inUse;
        toolsRows([...(st.current ? envItemsOn : []), ...othersOn(st.tools)], 3, curS, !adding && !st.projects.length && !(st.current && desktopKids.length));
        const kids = st.projects.map((tag) => byTag.get(tag)).filter(Boolean);
        kids.forEach((x, k) => projectRow(x, !adding && k === kids.length - 1 && !(st.current && desktopKids.length), 3, curS));
        if (st.current) desktopKids.forEach(({ r, older }, i) => lines.push(runRow(t, r, !adding && i === desktopKids.length - 1, 3, older, curS)));
        else onOld(st).forEach((r, i, a) => lines.push(runRow(t, r, i === a.length - 1, 3, false)));
        if (adding) lines.push(`<tr class="sub d3${curS ? " cur" : ""}"><td><span class="ctree">└</span> ${addEnvLink(t.target)}</td><td></td><td></td><td></td></tr>`);
      });
    });
    // Not built at all yet: its environments still show.
    if (!tree.bases.some((b) => b.setups.some((st) => st.current)) && envItemsOn.length) toolsRows(envItemsOn, 1, false, !tree.unplaced.length);
    // A setup that's gone: what was built on it can only go, all of it at once (both groups: one call).
    const goneTools = othersOn(tree.tools_unplaced);
    const goneMenu = () => (state.where ? "" : menu([guardBtn(withWhat(goneTools, tree.unplaced), {
      act: `DELETE /containers/${t.target}/gone`, label: `remove what was on ${t.target}'s setup that's gone`, reload: "1",
      confirm: `Remove everything built on ${t.target}'s setup that's gone${onIt(goneTools, tree.unplaced)}? Containers made from any of them are stopped and deleted.` })]));
    if (goneTools.length) {
      lines.push(`<tr class="sub d1"><td><span class="ctree">${tree.unplaced.length ? "├" : "└"}</span> ${kindTag("setup")} <span class="muted">one that's gone</span></td>
        <td></td><td></td><td class="acts"><div class="row">${goneMenu()}</div></td></tr>`);
      toolsRows(goneTools, 2, false, !tree.unplaced.length);
    }
    if (tree.unplaced.length) {
      lines.push(`<tr class="sub d1"><td><span class="ctree">└</span> ${kindTag("setup")} <span class="muted">one that's gone</span></td>
        <td></td><td></td><td class="acts"><div class="row">${goneTools.length ? "" : goneMenu()}</div></td></tr>`);
      const kids = tree.unplaced.map((tag) => byTag.get(tag)).filter(Boolean);
      kids.forEach((x, k) => projectRow(x, k === kids.length - 1, 2));
    }
    const job = t.building ? ` <a href="${link(`job/${t.building}`)}"${t.build_note ? ` title="${esc(t.build_note)}"` : ""}>${t.build_state === "queued" ? badge("waiting", "warn") : badge("building", "run")}</a>` : "";
    const open = foldOpen("wjtest.containerOpen", t.target, t.last_active, t.building || up.length || t.leases.length, 3);
    const folded = lines.length && !open ? " folded" : "";
    return `${DCARD}<tbody class="cgroup${folded}"><tr class="cdesk"><td>${lines.length ? foldBtn(t.target, open) : '<span class="mtoggle"></span>'}${bpOsIco({ name: t.target, kind: "container", system: {} })}<strong>${esc(t.target)}</strong>${dockerTag(c)}${t.desc || t.version !== undefined ? ` ${infoTip(`${t.desc ? `<p>${esc(t.desc)}</p>` : ""}${t.version !== undefined ? `<p class="muted"><a href="${bpLink(t.target)}">${t.custom ? "Custom" : "Built in"}${t.version ? ` v${esc(t.version)}` : ""}</a>${t.extends ? ` on ${esc(t.extends)}` : ""}${t.built_version && t.built_version !== t.version ? ` · built from v${esc(t.built_version)}` : ""}</p>` : ""}`)}` : ""}${job}${t.setup_outdated ? ` ${outdatedBadge("setup outdated", "Rebuild setup")}` : ""}${t.base_outdated ? ` ${outdatedBadge("base outdated", "Rebuild base")}` : ""}${t.network === false ? ` <span title="Its containers start with no network (its menu: Network access…)">${badge("no network", "warn")}</span>` : ""}${copySlot(t.target)}${up.length ? "" : progSlot(t.target, t.progress)}</td>
      <td>${t.image ? "" : t.building ? '<span class="muted">being built</span>' : '<span class="muted">not built yet</span>'}</td>
      <td>${up.length ? `${up.length} running` : `<span class="muted">${usedAgo(t.last_active)}${projects.length ? ` · ${projects.length} project image${projects.length === 1 ? "" : "s"}` : ""}</span>`}</td>
      <td class="acts"><div class="row">${t.built && !t.building && (t.setup_outdated || t.base_outdated) ? updateC(t) : ""}${t.built ? menu([newRunItem(t.target),
          `<button data-cbrowse="${esc(t.target)}" data-image="">Browse files</button>`,
          networkItemC(t), rebuildSetupC(t), rebuildBaseC(t),
          menuSep, guardBtn(t.custom ? "Remove image" : "Remove", { act: `DELETE /containers/${t.target}`, label: `remove ${t.target}`, confirm: `Remove the ${t.target} image${projects.length ? ` and the ${projects.length} project image${projects.length === 1 ? "" : "s"} on it` : ""}?${envsGo}${t.custom ? " Its blueprint stays: Build makes it again." : ""}` }),
          t.custom ? holdBtn("Remove image and its blueprint", { act: `DELETE /containers/${t.target}?blueprint=1`, label: `remove ${t.target}`, reload: "1",
            confirm: `Remove the ${t.target} image${projects.length ? `, the ${projects.length} project image${projects.length === 1 ? "" : "s"} on it,` : ""} and its custom blueprint?${envsGo}` }) : ""])
          : t.building ? "" : t.custom ? btn("Build", { act: `/containers/${t.target}/build`, label: `build ${t.target}`, title: "Build its image from its blueprint (a few minutes)" }, "primary")
            + menu([btn("Its blueprint", { href: bpLink(t.target) }), menuSep, holdBtn("Remove", { act: `DELETE /containers/${t.target}?blueprint=1`, label: `remove ${t.target}`, reload: "1", confirm: `Remove ${t.target} (its custom blueprint: nothing is built)?${envsGo}` })])
          : envRows.length ? menu([btn("Build", { act: `/containers/${t.target}/build`, label: `build ${t.target}` }), menuSep,
            guardBtn("Remove", { act: `DELETE /containers/${t.target}`, label: `remove ${t.target}`, reload: "1", confirm: `Remove ${t.target}?${envsGo}` })]) : ""}</div></td></tr>${lines.join("")}</tbody>${DCARD_END}`;
  }).join("");
  // The group of no target: shown with or without any target's card. Left over is the Clean
  // up tab's.
  const extra = groupCards() + savedGroup() + otherRunsGroup();
  // Groups (wjtest group): a card each, folded until it's opened, its containers in it.
  function groupCards() {
    return groups.filter((g) => !inUse || g.up).map((g) => {
      const open = foldOpen("wjtest.containerOpen", `group:${g.id}`, null, false);
      return `${DCARD}<tbody class="cgroup${open ? "" : " folded"}"><tr class="cdesk"><td>${foldBtn(`group:${g.id}`, open)}<strong>${esc(g.name)}</strong> ${badge("group", g.up ? "live" : "")}${dockerTag(c)}${g.from ? ` <span class="muted asmall">from ${esc(g.from)}</span>` : ""}${groupChip(state.where, g)}</td>
        <td></td><td style="white-space:nowrap">${esc(groupNodes(g))}</td><td class="acts">${g.from ? "" : copyCmd("Copy removal command", `wjtest group down ${g.name}`)}</td></tr>
        ${g.all.map((r, k) => runRow({ target: "run", leases: [] }, r, k === g.all.length - 1, 1, false)).join("")}</tbody>${DCARD_END}`;
    }).join("");
  }
  // Saved layers not on a tools layer (on a setup, a run's image, another saved layer): no row
  // above has them.
  function savedGroup() {
    const rowsS = Object.entries(c.saved_layers || {}).flatMap(([target, l]) => l.map((tw) => ({ ...tw, target })));
    if (!rowsS.length || inUse) return "";
    const lines = rowsS.map((tw, i) => {
      const tref = `wjtest-tweak:${tw.image}`, users = tw.users || [];
      return `<tr class="sub d1"><td><span class="ctree">${i === rowsS.length - 1 ? "└" : "├"}</span>
          ${kindTag("tweak", "saved")} ${imageLink(tref, `<span class="mono">${esc(tw.image)}</span>`)} <span class="muted">${esc(tw.name || "")} · on ${esc(tw.on)}</span>
          ${tw.check && !tw.check.ok ? `<span title="${esc(`wjtest's session check failed on it: ${tw.check.detail}`)}">${badge("broken", "bad")}</span>` : ""}</td>
        <td>${sizeTxt(tw.size)} <span class="muted">· ${tw.saved ? ago(tw.saved) : ""}</span></td>
        <td>${aliasCell("image", tw.full, users.filter((u) => u.kind === "alias").map((u) => u.name))}</td>
        <td class="acts"><div class="row">${startImageBtn(tref, true)}${menu([imageDetailBtn(tref), btn("Name it…", { cnameit: "", full: tw.full }),
          copyItem("docker", tw.image, `saved container ${tw.image}`), menuSep, tweakRemove(tw)])}</div></td></tr>`;
    });
    const open = foldOpen("wjtest.containerOpen", "saved", null, true, 3);
    return `${DCARD}<tbody class="cgroup${open ? "" : " folded"}"><tr class="cdesk"><td>${foldBtn("saved", open)}${sico("bookmark")}<strong>Saved layers</strong>${dockerTag(c)} ${infoTip("<p>Containers saved as layers on something other than a tools layer.</p>")}</td>
      <td></td><td><span class="muted">${rowsS.length} layer${rowsS.length === 1 ? "" : "s"}</span></td><td class="acts"></td></tr>${lines.join("")}</tbody>${DCARD_END}`;
  }
  // Runs and groups on other images (image:<ref>): their run images (wjtest-run:*) and the
  // containers made from them, kept ones included; no target's, so a group of their own.
  function otherRunsGroup() {
    const imgs = c.run_images || [];
    const ctrs = single.filter((r) => String(r.image).startsWith("wjtest-run:") && !r.name.startsWith("wjtest-browse-"));
    if (!imgs.length && !ctrs.length) return "";
    const pseudo = { target: "run", leases: [] };
    const lines = [];
    const tags = new Set(imgs.map((x) => x.tag));
    imgs.forEach((x, i) => {
      const kids = ctrs.filter((r) => r.image === `wjtest-run:${x.tag}`);
      const name = String(x.tag).replace(/^run-/, "").replace(/-[0-9a-f]{12}$/, "");
      const lastI = i === imgs.length - 1 && !ctrs.some((r) => !tags.has(r.image.slice(11)));
      lines.push(`<tr class="sub d1"><td><span class="ctree">${lastI ? "└" : "├"}</span>
          ${kindTag("layer", "run")} ${imageLink(`wjtest-run:${x.tag}`, `<span title="wjtest-run:${esc(x.tag)}">${esc(name)}</span>`)} <span class="muted">${x.on ? `on ${esc(x.on)}` : esc(String(x.tag).split("-").pop())}${(x.packages || []).length ? ` · ${esc(x.packages.slice(0, 4).join(", "))}${x.packages.length > 4 ? ` +${x.packages.length - 4}` : ""}` : ""}</span></td>
        <td>${x.own != null ? `<span title="${esc(`${x.size} with the image it is on`)}">${sizeTxt(x.own)}</span>` : esc(x.size || "")} <span class="muted">· ${esc(x.created || "")}</span></td>
        <td class="muted">${[kids.length ? `${kids.length} container${kids.length === 1 ? "" : "s"}` : "", x.use ? `${esc(x.use)}, ${ago(x.last)}` : ""].filter(Boolean).join(" · ")}</td>
        <td class="acts"><div class="row">${menu([imageDetailBtn(`wjtest-run:${x.tag}`), menuSep,
          kids.length ? `<button disabled title="${esc(`Its container${kids.length === 1 ? "" : "s"} use${kids.length === 1 ? "s" : ""} it: remove ${kids.length === 1 ? "that" : "those"} first`)}">Remove image</button>`
            : guardBtn("Remove image", { act: `DELETE /containers/run/images/${x.tag}`, label: `remove wjtest-run:${x.tag}`, reload: "1",
              confirm: `Remove the image ${name} (wjtest-run:${x.tag})? A run or a group that needs it again builds it again.` })])}</div></td></tr>`);
      kids.forEach((r, k) => lines.push(runRow(pseudo, r, k === kids.length - 1, 2, false)));
    });
    const lost = ctrs.filter((r) => !tags.has(r.image.slice("wjtest-run:".length)));
    lost.forEach((r, k) => lines.push(runRow(pseudo, r, k === lost.length - 1, 1, true)));
    const up = ctrs.filter((r) => r.up).length;
    if (inUse && !up) return "";
    const open = foldOpen("wjtest.containerOpen", "run", null, up || ctrs.some((r) => r.kept), 3);
    return `${DCARD}<tbody class="cgroup${open ? "" : " folded"}"><tr class="cdesk"><td>${foldBtn("run", open)}<strong>Runs and groups on other images</strong>${dockerTag(c)} ${infoTip("<p>What runs and groups on <code>image:&lt;ref&gt;</code> start from: that image with their packages and setup, kept for the next start. One that was removed is built again when needed.</p>")}</td>
      <td></td><td>${up ? `${up} running` : `<span class="muted">${ctrs.length ? `${ctrs.length} container${ctrs.length === 1 ? "" : "s"}` : ""}</span>`}</td>
      <td class="acts"></td></tr>${lines.join("")}</tbody>${DCARD_END}`;
  }
  // Left over: wjtest's images no card above shows (leftover_images() in the daemon: a renamed
  // or removed target's, a base without its setup, another platform's, the file browser's),
  // each name with why and Remove (the containers made from them go too).
  function leftoverGroup() {
    const left = Object.entries(c.leftovers || {}).sort(([a], [b]) => a.localeCompare(b));
    const layerLeft = c.layer_leftovers || [];
    if (!left.length && !layerLeft.length) return "";
    const n = left.reduce((k, [, g]) => k + g.images.length, 0) + layerLeft.length;
    const lines = [];
    // Tools layers and saved layers no record explains.
    layerLeft.forEach((x, i) => lines.push(`<tr class="sub d1"><td><span class="ctree">${i === layerLeft.length - 1 && !left.length ? "└" : "├"}</span>
        ${kindTag(x.tag.startsWith("wjtest-tools:") ? "tools" : "tweak", x.tag.startsWith("wjtest-tools:") ? "tools" : "saved")} ${imageLink(x.full, `<span class="mono">${esc(x.tag || x.id)}</span>`)}</td>
      <td>${sizeTxt(x.size)}</td><td class="muted"><span title="${esc(x.why)}">${esc(x.why)}</span></td>
      <td class="acts"><div class="row">${(x.tag.startsWith("wjtest-tools:") ? guardBtn : holdBtn)("Remove", { act: `DELETE /docker/layers/${x.id}`, label: `remove ${x.tag || x.id}`, reload: "1",
        confirm: `Remove ${x.tag || x.id} (${x.why})?` })}</div></td></tr>`));
    left.forEach(([t, { why, images: imgs }], ti) => {
      const lastT = ti === left.length - 1;
      const kids = c.running.filter((r) => imgs.some((i) => r.image === `${i.repo}:${i.tag}` || (i.tag === "latest" && r.image === i.repo)));
      lines.push(`<tr class="sub d1"><td><span class="ctree">${lastT ? "└" : "├"}</span> <strong class="mono">${esc(t)}</strong></td>
        <td></td><td class="muted"><span title="${esc(why)}">${esc(why)}</span>${kids.length ? ` · ${kids.length} container${kids.length === 1 ? "" : "s"}` : ""}</td>
        <td class="acts"><div class="row">${holdBtn("Remove", { act: `DELETE /containers/leftover/${t}`, label: `remove ${t}'s leftover images`, reload: "1",
          confirm: `Remove ${t}'s ${imgs.length} image${imgs.length === 1 ? "" : "s"} (${imgs.map((i) => i.tag).join(", ")})${kids.length ? ` and the ${kids.length} container${kids.length === 1 ? "" : "s"} made from them` : ""}?` })}</div></td></tr>`);
      imgs.forEach((i, k) => {
        const kind = i.tag === "base" ? "base" : i.tag === "latest" ? "setup" : "layer";
        lines.push(`<tr class="sub d2"><td><span class="ctree">${k === imgs.length - 1 ? "└" : "├"}</span>
            ${kindTag(kind, kind === "layer" ? "project" : kind)} ${imageLink(`${i.repo}:${i.tag}`, `<span class="mono">${esc(i.tag === "latest" ? i.repo : `${i.repo}:${i.tag}`)}</span>`)} <span class="muted mono">${esc(i.id || "")}</span></td>
          <td>${esc(i.size || "")} <span class="muted">· ${esc(i.created || "")}</span></td><td></td>
          <td class="acts"><div class="row">${menu([imageDetailBtn(`${i.repo}:${i.tag}`)])}</div></td></tr>`);
      });
    });
    const open = foldOpen("wjtest.containerOpen", "leftover", null, true, 3);
    return `${DCARD}<tbody class="cgroup${open ? "" : " folded"}"><tr class="cdesk"><td>${foldBtn("leftover", open)}<strong>Left over</strong>${dockerTag(c)} ${infoTip("<p>wjtest's images that no card on the Images tab shows: a renamed or removed target's, a base whose setup image is gone, another platform's, the file browser's leftovers. Each says why it's here.</p>")}</td>
      <td></td><td><span class="muted">${left.length ? `${left.length} target${left.length === 1 ? "" : "s"} · ` : ""}${n} image${n === 1 ? "" : "s"}</span></td>
      <td class="acts"><div class="row">${left.length ? holdBtn("Remove all", { cleftall: left.map(([t]) => t).join(" "),
        confirm: `Remove every leftover target's images (of ${left.map(([t]) => t).join(", ")}) and the containers made from them?` }) : ""}</div></td></tr>${lines.join("")}</tbody>${DCARD_END}`;
  }
  return { html: cnameWrap(rows + extra), shown, extra: cnameWrap(extra), leftover: inUse ? "" : cnameWrap(leftoverGroup()) };
}

export async function viewContainers(sub = "", e = null) {
  const me = routeNow();
  const [c, regs, , mem, nets] = await Promise.all([api("/containers"), sub === "registries" ? api("/docker/registries").catch(() => null) : null, knowAdmin(),
    api("/info").catch(() => null),              // wjtest's memory here, for the head's meter
    sub === "networks" ? engineNets() : null]);
  if (routeLeft(me)) return;            // another page was asked for meanwhile
  const { html: rows, shown, extra, leftover } = dockerCards(c);
  const addBtn = (cls = "") => (c.engine ? `<button class="${cls}" data-addcontainer="1">Add image</button>` : "");
  const usable = !e || (e.enabled && e.state === "ok");
  const body = sub === "others" ? otherContainers(c.others || [], true)
    : sub === "networks" ? `<div id="enginenets">${engineNetsHtml(nets)}</div>`
    : sub === "registries" ? registriesPanel(regs)
      : sub === "cleanup" ? `<div class="mcards">${leftover}<div class="panel empty" id="reclaim-wait">Looking for what can be freed…</div></div>`
      : `<div class="mcards">${shown.length ? rows
        : (usable && c.engine ? `<div class="panel empty">No images yet.<br>${addBtn("primary")}</div>` : "") + extra}</div>`;
  // Its sections as tabs on the page (Images, Other containers, Registries, Clean up). Clean up
  // is marked while wjtest has images there (left over or unused), so none go unnoticed.
  const nLeft = Object.values(c.leftovers || {}).reduce((k, g) => k + g.images.length, 0) + (c.layer_leftovers || []).length;
  const tabs = !e || e.state === "ok" ? pageTabs(DOCKER_SUBS.map(([k, l]) => [k, k === "cleanup" ? `${l}<span class="ptabn" id="cleanup-n">${nLeft || ""}</span>` : l]),
    sub, "machines/docker") : "";
  $main.innerHTML = `${pageHead("Docker", { small: [c.engine && c.engine !== "docker" ? esc(c.engine) : "", onNode()].filter(Boolean).join(" "), side: engineSwitches(e),
      acts: (usable ? memMeter(mem) : "") + (!sub && usable && c.engine && shown.length ? addBtn() : "") })}
    ${tabs}${hubUnavailable(e)}${body}`;
  wireDocker();
  if (sub === "networks") {
    // Another program's network, or a container joining one, isn't an event here.
    let shown = engineNetsHtml(nets);
    state.timers.push(setInterval(async () => {
      if (document.hidden || routeLeft(me)) return;
      const html = engineNetsHtml(await engineNets()), el = document.getElementById("enginenets");
      if (!el || routeLeft(me) || html === shown) return;
      shown = html;
      el.innerHTML = html;
    }, 5000));
  }
  // What can be freed (wjtest's unused untagged images, Docker's build cache), asked after the
  // page (it inspects every image): the Clean up tab's cards, and its count on every tab.
  // Another computer's: its own user's to look at (refused from here).
  if (!c.engine) return;
  if (state.where) {
    const wait = document.getElementById("reclaim-wait");
    if (wait) wait.outerHTML = `<div class="panel empty">Unused images and the build cache on ${esc(state.where)} are shown there, in its own wjtest.</div>`;
    return;
  }
  Promise.all([api("/docker/unused").catch(() => []), sub === "cleanup" ? api("/docker/buildcache").catch(() => null) : null,
    api("/docker/unused-layers").catch(() => [])]).then(([unused0, cache, layersUnused]) => {
    // Tools layers and saved layers nothing refers to count as unused too.
    const unused = [...unused0, ...layersUnused.map((x) => ({ ...x, what: x.kind, layer: true, created: x.created }))];
    const n = document.getElementById("cleanup-n");
    if (!n?.isConnected) return;
    n.textContent = nLeft + unused.length || "";
    n.title = `${nLeft ? `${nLeft} left-over image${nLeft === 1 ? "" : "s"}` : ""}${nLeft && unused.length ? ", " : ""}${unused.length ? `${unused.length} unused image${unused.length === 1 ? "" : "s"}` : ""}`;
    const wait = document.getElementById("reclaim-wait");
    if (!wait) return;
    const html = reclaimCard(unused, cache);
    wait.outerHTML = html || (nLeft ? "" : '<div class="panel empty">Nothing to clean up: no left-over or unused images of wjtest\'s, and no build cache.</div>');
    wireFolds("wjtest.containerOpen", ".cgroup");
  });
}

// What runs once every module is loaded (ui/app.js calls it, in the modules' order).
export function start() {
  document.addEventListener("click", async (ev) => {
    const b = ev.target.closest?.("[data-layerrebuild]");
    if (!b) return;
    ev.preventDefault();
    try {
      const job = await api(`/layers/${encodeURIComponent(b.dataset.guest)}/${encodeURIComponent(b.dataset.layerrebuild)}/rebuild`, { method: "POST" });
      toast(`rebuilding ${b.dataset.layerrebuild} (${job.id})`);
    } catch (e) { toast(e.message, true); }
    refreshSoon(0);
  });
  document.addEventListener("click", (ev) => {
    const slots = ev.target.closest?.("[data-menu]")?.parentElement.querySelectorAll("[data-envdelslot]");
    if (slots?.length) envDelAsk([...slots]);
  }, true);
  document.addEventListener("click", async (ev) => {
    const b = ev.target.closest?.("[data-envdelete]");
    if (!b) return;
    ev.preventDefault();
    try { await envDelete(b.dataset.envdelete, b.dataset.target); } catch (e) { toast(e.message, true); }
    refreshSoon(0);
  });
  document.addEventListener("click", async (ev) => {
    const b = ev.target.closest?.("[data-envbuild], [data-envtools], [data-envname], [data-envplace]");
    if (!b) return;
    ev.preventDefault();
    try {
      if (b.dataset.envplace) {
        await api(`/envs/${encodeURIComponent(b.dataset.envplace)}/places`, { method: "POST", body: { target: b.dataset.target } });
        toast(`${b.dataset.envplace} added to ${placeName(b.dataset.target)}`);
        refreshSoon(0);
      } else if (b.dataset.envname) await nameEnv(b.dataset.envname, JSON.parse(b.dataset.envtoolset));
      else if (b.dataset.envbuild) await buildEnv(b.dataset.envbuild);
      else {
        const [list, catalog, places] = await Promise.all(["/envs", "/toolsets", "/env-places"].map((p) => api(p, { local: true })));
        await envDialog(list.find((x) => x.name === b.dataset.envtools), { list, catalog, places });
      }
    } catch (e) { toast(e.message, true); }
  });
  document.addEventListener("click", (ev) => {
    const b = ev.target.closest?.(".acell .aedit");
    if (!b) return;
    const cell = b.closest(".acell");
    const { akind: kind, aref: ref, anames: names } = cell.dataset;
    cell.innerHTML = `<input class="text ainput" value="${esc(names)}" placeholder="${kind === "env" ? "a short name" : "names, spaces between them"}" spellcheck="false" autocomplete="off">`;
    const inp = cell.querySelector("input");
    inp.focus();
    inp.select();
    let done = false;
    const finish = async (save) => {
      if (done) return;
      done = true;
      const list = inp.value.split(/[\s,]+/).map((x) => x.trim().toLowerCase()).filter(Boolean);
      if (save && list.join(" ") !== names) {
        try {
          if (kind === "machine") await api(`/machines/${encodeURIComponent(ref)}`, { method: "PATCH", body: { aliases: list } });
          else if (kind === "env") {
            if (list.length > 1) throw new Error("One alias only.");
            const r = await api("/names", { method: "POST", body: { name: list[0] || "", value: `env:${ref}` }, ...(state.where && ref.includes(`@vm:${state.where}/`) ? { local: true } : {}) });
            toast(!list.length ? "alias removed" : r.moved ? `${list[0]} moved here from ${r.moved}` : `alias: ${list[0]}`);
          } else if (kind === "target") await api(`/containers/${encodeURIComponent(ref)}`, { method: "PATCH", body: { aliases: list } });
          else await api("/layer-aliases", { method: "PUT", body: { value: kind === "layer" ? `layer:${ref}` : `image:${ref}`, names: list } });
          if (kind !== "env") toast(list.length ? `aliases: ${list.join(", ")}` : "no aliases");
        } catch (e) { toast(e.message, true); }
      }
      inp.blur();
      refreshSoon(0);
    };
    inp.addEventListener("keydown", (e) => {
      if (e.key === "Enter") { e.preventDefault(); finish(true); }
      if (e.key === "Escape") { e.preventDefault(); finish(false); }
    });
    inp.addEventListener("blur", () => finish(true));
  });
}
