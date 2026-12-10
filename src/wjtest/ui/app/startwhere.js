// wjtest's web UI: Start's Where: what it runs on. (ui/app.js loads the modules.)
import { state } from "./core.js";
import { api, esc, toast } from "./helpers.js";
import { badge, help } from "./screentools.js";
import { act } from "./runningtabs.js";
import { startState } from "./startinput.js";
import { CONTAINER_OK, startFits, startTarget } from "./start.js";
import { dialog, field } from "./workbench.js";

// ---- Start's Where: what it runs on --------------------------------------------------------------
// A pick: {where: "" | <node>, kind: vm | docker, machine (a machine's or a Docker target's
// name), env (this computer's environment on it), make: {blueprint, desktop, arch} (a VM
// machine like that: found there, else added, marked "made by Start")}. Saved (recipes, runs)
// as a run's own spelling: vm:[node/]machine, env@vm:[node/]machine, docker:[env@]target.
export const pickSpec = (p) => (p.kind === "vm" ? `${p.env ? `${p.env}@` : ""}vm:${p.where ? `${p.where}/` : ""}${p.machine}`
  : `docker:${p.env ? `${p.env}@` : ""}${p.where ? `${p.where}/` : ""}${p.machine}`);
export const pickKey = (p) => (p.make ? `make:${p.where}|${p.make.blueprint}|${p.make.desktop}|${p.make.arch}|${p.env || ""}` : pickSpec(p));
export const compName = (w) => w || state.info?.node || "this computer";
// A saved spelling back to a pick: a run's (vm:, docker:, env@...), a manual start's (a bare
// machine, container:<target>), with the lab to tell a bare name's kind.
export function pickOf(spec, lab = []) {
  let s = String(spec || "").trim(), kind = "", env = "", where = "";
  if (!s || s.startsWith("image:") || s === "host") return null;
  if (s.startsWith("container:")) { kind = "docker"; s = s.slice(10); } else if (s.startsWith("docker:")) { kind = "docker"; s = s.slice(7); }
  const at = s.lastIndexOf("@");          // the last @ starts the place: the environment may be a+b or a@b
  if (at > 0 && !s.slice(0, at).includes("/")) { env = s.slice(0, at); s = s.slice(at + 1); }
  if (s.startsWith("vm:")) { kind = "vm"; s = s.slice(3); }
  const sl = s.indexOf("/");
  if (sl > 0 && (lab.some((x) => x.w === s.slice(0, sl)) || (state.nodes || []).some((n) => n.name === s.slice(0, sl)))) {
    where = s.slice(0, sl); s = s.slice(sl + 1);
  }
  if (s.includes("/")) return null;               // a VM of a machine (machine/instance): not a pick
  if (!kind) {
    const L = lab.find((x) => x.w === where);
    const vm = (L?.vms || []).some((v) => v.guest === s), dk = (L?.conts || []).some((c) => c.target === s);
    kind = dk && !vm ? "docker" : "vm";
  }
  return { where, kind, machine: s, env };
}
// Combined environments: a+b merged in one layer, a@b each on the next.
export const isCombined = (n) => /[+@]/.test(n || "");
export const envLabel = (n) => String(n || "").split("@").map((x) => x.split("+").join(" and ")).join(" on ");
export const placeTarget = (w, kind, machine) => (kind === "vm" ? `vm:${w ? `${w}/` : ""}${machine}` : machine);
// What /envs/check says of a combination on a place ({state, levels, problem}), asked once per
// page; the page drawn again when it answers (startState.redraw).
export const envChecks = new Map();
const envCheckNow = (name, target) => envChecks.get(`${target}|${name}`)?.done;
function envCheck(name, target) {
  const k = `${target}|${name}`;
  if (!envChecks.has(k)) {
    const rec = { done: null };
    envChecks.set(k, rec);
    api(`/envs/check?name=${encodeURIComponent(name)}&target=${encodeURIComponent(target)}`, { local: true, quiet: true })
      .catch((e) => ({ problem: e.message, levels: [], state: "" }))
      .then((c) => { rec.done = c; startState.redraw?.(); });
  }
  return envCheckNow(name, target);
}
// The environments on a machine (this computer's [envs], put there, and the combinations built
// there before): [{name, state}].
export function envsOn(w, kind, row) {
  const names = kind === "vm" ? [row.guest, ...(row.hw?.aliases || [])].map((m) => `vm:${w ? `${w}/` : ""}${m}`) : [row.target];
  if (kind === "docker" && w) return [];
  const placed = (startData.envs || []).flatMap((e) => (e.on || []).filter((o) => names.includes(o.target)).map((o) => ({ name: e.name, state: o.state })));
  const combos = (startData.combos || []).filter((c) => names.includes(c.target) && !c.problem && !placed.some((x) => x.name === c.name))
    .map((c) => ({ name: c.name, state: c.state || "none" }));
  return [...placed, ...combos];
}
// Combine…: environments stacked in layers, bottom first, each built on the one below (and kept,
// so stacks that share a bottom share its build); several in one layer are merged into one.
// Drawn as it's built: the top layer first, the machine at the bottom; the whole name (the tag a
// pick or a command uses) above it. Checked on the place as it's made (target: placeTarget(); "":
// a machine to be made, checked as a name only). Its name, or (Save it as) the environment made
// of it, built on it; null when cancelled.
export async function combineDialog(target) {
  const fam = target ? placeFamily(target) : "";
  const names = (startData.envs || []).filter((e) => !e.problem && envFits(e, fam)).map((e) => e.name);
  if (!names.length) throw new Error(fam ? "None of this computer's environments can go on it." : "No environments yet: make some on the Environments page first.");
  const levels = [[]];
  const nameOf = () => levels.filter((l) => l.length).map((l) => l.join("+")).reverse().join("@");
  const machine = target ? target.replace(/^vm:/, "") : "";
  const tagOf = (name) => (!target ? name : target.startsWith("vm:") ? `${name}@${target}` : `docker:${name}@${target}`);
  let ready = "", asked = "", checked = null;
  const f = await dialog("Stack environments", `
    <div class="cbtag"></div>
    <div class="cbstack"></div>
    ${field("Save it as", `<input name="save" class="text" pattern="[a-z0-9][a-z0-9_\\-]{0,47}" autocomplete="off" spellcheck="false" placeholder="optional">`,
      "a name for this stack, for any machine (the Environments page lists it); empty: for this pick only")}`,
  { submit: "Add", wide: true, cls: "cbdlg", onOpen: (dlg) => {
    const tag = dlg.querySelector(".cbtag"), box = dlg.querySelector(".cbstack"), ok = dlg.querySelector("button.primary");
    const drawTag = () => {
      const name = nameOf();
      tag.innerHTML = !name ? '<p class="muted">Pick an environment for the bottom layer.</p>'
        : `<div class="cbtagline"><code class="mono">${esc(tagOf(name))}</code><button type="button" class="linkish" data-cbcopy="${esc(tagOf(name))}">Copy</button></div>
           <div class="muted asmall">${esc(envLabel(name))}${machine ? ` on ${esc(machine)}` : ""}</div>
           ${checked?.problem ? `<p>${badge("problem", "bad")} ${esc(checked.problem)}</p>` : ""}`;
    };
    const check = async () => {
      const name = nameOf();
      ready = "";
      checked = null;
      ok.disabled = true;
      drawTag();
      if (!name) return;
      asked = name;
      const c = await api(`/envs/check?name=${encodeURIComponent(name)}&target=${encodeURIComponent(target)}`, { local: true, quiet: true })
        .catch((e) => ({ problem: e.message, levels: [] }));
      if (asked !== name) return;
      checked = c;
      if (!c.problem) {
        ready = name;
        if (target) envChecks.set(`${target}|${name}`, { done: c });
      }
      ok.disabled = !ready;
      draw(false);
    };
    // A layer's check (its state, its tools): the check's levels are the layers that aren't empty, bottom first.
    const levelInfo = (i) => {
      if (!checked || checked.problem || !levels[i].length) return null;
      const k = levels.slice(0, i).filter((l) => l.length).length;
      return checked.levels?.length === levels.filter((l) => l.length).length ? checked.levels[k] : null;
    };
    const draw = (recheck = true) => {
      const top = levels.length - 1;
      const rows = levels.map((l, i) => ({ l, i })).reverse().map(({ l, i }) => {
        const info = levelInfo(i);
        const left = names.filter((n) => !l.includes(n));
        const state = !l.length ? "" : !checked ? '<span class="muted asmall">checking…</span>'
          : info ? (info.state === "built" ? badge("built", "ok") : badge("to build", "warn")) : "";
        const tools = info ? (info.toolsets || []).join(", ") || "its packages" : "";
        return `<div class="cblayer${l.length ? "" : " empty"}">
          <span class="cbnum" title="${i === 0 ? "the bottom layer: built on the machine" : `built on layer ${i}`}">${i + 1}</span>
          <div class="cbbody">
            <div class="cbenvs">${l.map((n) => `<span class="cbenv">${esc(n)}<button type="button" data-cbout="${i}" data-env="${esc(n)}" aria-label="take ${esc(n)} out" title="take it out">×</button></span>`).join('<span class="muted">+</span>')}
              ${left.length ? `<select data-cbadd="${i}" class="cbadd"><option value="">${l.length ? "+ merge in" : "pick an environment"}</option>${left.map((n) => `<option value="${esc(n)}">${esc(n)}</option>`).join("")}</select>` : ""}</div>
            ${tools ? `<div class="muted asmall">${esc(tools)}</div>` : ""}
          </div>
          <div class="cbstate">${state}${levels.length > 1 ? `<button type="button" class="linkish" data-cbrm="${i}" title="remove this layer">remove</button>` : ""}</div></div>`;
      });
      const canAdd = levels[top].length > 0;
      box.innerHTML = `<div class="cbtop"><button type="button" class="cbup"${canAdd ? "" : " disabled"}>+ Add a layer on top</button>${help(
        "<p>Each layer is built on the one below it, and kept: put a slow one that many stacks share (MSVC) at the bottom, so each stack builds only what it adds.</p><p>Several environments in one layer are merged into it.</p>")}</div>
        ${rows.join("")}
        <div class="cblayer base"><span class="cbnum">0</span><div class="cbbody"><strong>${esc(machine || "the machine")}</strong>
          <span class="muted asmall">its setup: what every stack is built on</span></div></div>`;
      if (recheck) check(); else drawTag();
    };
    dlg.addEventListener("change", (ev) => {
      const t = ev.target;
      if (t.dataset.cbadd === undefined || !t.value) return;
      levels[Number(t.dataset.cbadd)].push(t.value);
      draw();
    });
    dlg.addEventListener("click", async (ev) => {
      const b = ev.target.closest("button");
      if (!b) return;
      if (b.classList.contains("cbup")) { levels.push([]); draw(false); }
      else if (b.dataset.cbrm) { levels.splice(Number(b.dataset.cbrm), 1); if (!levels.length) levels.push([]); draw(); }
      else if (b.dataset.cbout) { const i = Number(b.dataset.cbout); levels[i] = levels[i].filter((x) => x !== b.dataset.env); draw(); }
      else if (b.dataset.cbcopy) {
        try { await navigator.clipboard.writeText(b.dataset.cbcopy); toast("copied"); } catch (_) { toast("couldn't copy: select the text and copy it", true); }
      }
    });
    draw();
  } });
  if (!f || !ready) return null;
  const save = (f.save || "").trim();
  if (!save) return ready;
  if (names.includes(save)) throw new Error(`There's already an environment ${save}. Choose another name.`);
  await api(`/envs/${encodeURIComponent(save)}`, { method: "PUT", body: { toolsets: [], packages: [], base: ready }, local: true });
  startData.envs = [...(startData.envs || []), { name: save, base: ready, toolsets: [], packages: [], on: [] }];
  toast(`${save} saved: built on ${envLabel(ready)}`);
  return save;
}
// A pick as its name reads, env@…@machine (each level of a combination, then the machine), each
// part yellow (.todo) while it's still to be built there.
export function pickNameHtml(p) {
  const L = startData.lab.find((x) => x.w === p.where);
  const row = p.kind === "vm" ? (L?.t?.vms || []).find((v) => v.guest === p.machine) : (L?.c?.targets || []).find((x) => x.target === p.machine);
  const mTodo = p.make ? !row?.image : row ? (p.kind === "vm" ? !row.image : !row.built) : false;
  const what = p.make && !row ? `${p.make.blueprint}${p.make.desktop ? `-${p.make.desktop}` : ""}` : p.machine;
  const machine = `<strong class="${mTodo ? "todo" : ""}" title="${esc(mTodo ? `${what}: built first` : what)}">${esc(what)}</strong>`;
  if (!p.env) return machine;
  const parts = p.env.split("@");
  const placed = envsOn(p.where, p.kind, p.kind === "vm" ? row || { guest: p.machine } : { target: p.machine }).find((e) => e.name === p.env);
  const c = envCheckNow(p.env, placeTarget(p.where, p.kind, p.machine));
  // Built, each part (top first): by its level where the check names them one for one, else as a whole.
  const built = c?.levels?.length === parts.length ? [...c.levels].reverse().map((lv) => lv.state === "built")
    : parts.map(() => (placed ? placed.state === "built" : c?.state === "built"));
  return parts.map((x, i) => `<span class="lv${built[i] ? "" : " todo"}" title="${esc(`${x.split("+").join(" and ")}: ${built[i] ? "built" : "built first"}`)}">${esc(x)}</span>`)
    .join('<span class="sep">@</span>') + `<span class="sep">@</span>${machine}`;
}
// A place's package family or system (apt, windows...: /env-places), "" when it isn't known; and
// whether an environment's tools can go there (its families, from /envs).
export const placeFamily = (target) => (startData.places || []).find((x) => x.value === target)?.family || "";
export const envFits = (e, family) => !family || !e.families || e.families.includes(family);
// What an environment pick waits for ("": nothing): a combination says which of its levels.
function envWork(p, on) {
  if (!p.env || on.some((e) => e.name === p.env && e.state === "built")) return "";
  if (on.some((e) => e.name === p.env)) return `${envLabel(p.env)} built first`;
  // Not put there (a combination, one saved from Combine…): asked what's built there.
  const c = envCheck(p.env, placeTarget(p.where, p.kind, p.machine));
  if (c?.state === "built") return "";
  const todo = (c?.levels || []).filter((lv) => lv.state !== "built").map((lv) => envLabel(lv.name));
  return `${todo.length ? todo.join(", ") : envLabel(p.env)} built first`;
}
// Why a pick can't take what's started ("" when it can).
export function pickWhy(p, row) {
  const act = startState.action, build = act === "build";
  if (p.env && !p.make) {
    const c = envCheckNow(p.env, placeTarget(p.where, p.kind, p.machine));
    if (c?.problem) return c.problem;
  }
  if (startState.kind === "folder" && !build && p.where) return "a folder of this computer: this computer's machines only, for now";
  if (p.kind === "docker") {
    if (build && p.where) return `a run from here uses this computer's Docker (${p.where}'s: its own Start page)`;
    if (!build && !CONTAINER_OK.includes(act)) return "VMs only (it needs a desktop)";
    return "";
  }
  if (!row) return "";
  if (row.emulated) return `would run emulated on ${compName(p.where)}: many times slower`;
  return build ? "" : startFits(act, startTarget(document.getElementById("st-in")?.value || ""), row);
}
// What a pick has to wait for: the machine (or target) built, its environment built.
export function pickWork(p) {
  if (p.make) return "made first";
  const L = startData.lab.find((x) => x.w === p.where);
  if (p.kind === "vm") {
    const row = (L?.t?.vms || []).find((v) => v.guest === p.machine);
    if (row && !row.image) return "built first";
    return envWork(p, envsOn(p.where, "vm", row || { guest: p.machine }));
  }
  const row = (L?.c?.targets || []).find((x) => x.target === p.machine);
  if (row && !row.built) return "built first";
  return envWork(p, envsOn("", "docker", { target: p.machine }));
}

export const startData = { lab: [], envs: [], bps: {}, engines: {}, info: {} };
export const START_STEPS = { build: "Run", check: "Install and check" };

// Each computer's arch, blueprints and engines, for Make one (fetched when it's first chosen).
export async function startComputer(w) {
  if (startData.bps[w]) return;
  const [bps, eng, info] = await Promise.all([api("/blueprints", { where: w }).catch(() => []), api("/engines", { where: w }).catch(() => []),
    w === state.where && state.info ? Promise.resolve(state.info) : api("/info", { where: w }).catch(() => ({}))]);
  startData.bps[w] = bps;
  startData.engines[w] = Object.fromEntries((eng || []).map((e) => [e.id, e]));
  startData.info[w] = info || {};
}
// A blueprint's architectures (blueprints.entry's arches): x86_64 by its own source, others by theirs.
function bpArches(b) {
  const src = b.source || {};
  if (src.kind === "ipsw") return ["aarch64"];
  const own = ["url", "index", "file"].some((k) => src[k]) ? ["x86_64"] : [];
  return [...own, ...["aarch64"].filter((a) => src[a])];
}
// The VM blueprints a computer can make a machine of (Add machine's: cloud images and
// unattended installs; macOS where Apple Virt runs), each with the arch it runs natively there.
export function makeBlueprints(w) {
  const arch = startData.info[w]?.host_arch || "x86_64";
  const mac = startData.engines[w]?.applevirt && startData.engines[w].applevirt.state !== "unsupported";
  return (startData.bps[w] || []).filter((b) => !b.has_errors && !b.abstract && (b.kind === "cloud-image" || (b.kind === "unattended" && (b.system?.os !== "macos" || mac))))
    .map((b) => ({ ...b, arch: bpArches(b).includes(arch) ? arch : "" }));
}
