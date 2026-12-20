// wjtest's web UI: Start's Plan and its machines: what a found item (or a
// recipe) runs as steps, the ticked items merged into one run, and the machines suggested for it.
// No drawing here: start.js draws. (ui/app.js loads the modules.)
import { pickOf, pickSpec } from "./startwhere.js";

const SYSTEMS = ["linux", "macos", "windows"];
export const SYSTEM_LABEL = { linux: "Linux", macos: "macOS", windows: "Windows" };
const osList = (o) => (!o ? [] : Array.isArray(o) ? o : [o]);
// A step's os as a recipe has it: left out for every system, a string for one.
const osValue = (list) => { const l = SYSTEMS.filter((x) => list.includes(x)); return l.length === 3 || !l.length ? undefined : l.length === 1 ? l[0] : l; };

// A machine's system, from the lab (a Docker target: Linux); "" when it isn't here.
export function systemOf(spec, lab) {
  const p = typeof spec === "string" ? pickOf(spec, lab) : spec;
  if (!p) return "";
  if (p.kind === "docker") return "linux";
  const L = lab.find((x) => x.w === p.where);
  return L?.vms.find((v) => v.guest === p.machine)?.os || "";
}

// A recipe's work as steps: its own steps; else its command (on the systems its per-system
// commands leave, and those `systems` allows) and each system's command, a step each.
export function asSteps(r, title, systems = null) {
  if (r.steps?.length) return r.steps.map((s) => ({ ...s }));
  const oso = r.on_os || {}, per = SYSTEMS.filter((o) => oso[o]?.command), out = [];
  if (String(r.command || "").trim()) {
    const on = SYSTEMS.filter((o) => !per.includes(o) && (!systems || systems.includes(o)));
    const os = osValue(on);
    out.push({ name: title, run: r.command, ...(os ? { os } : {}), ...(r.reports ? { reports: [r.reports].flat() } : {}) });
  }
  for (const o of per) out.push({ name: `${title} (${SYSTEM_LABEL[o]})`, run: oso[o].command, os: o });
  return out;
}

// A row's parts: its steps by name, each ticked on or off as one ("build" on Linux and on
// Windows: one part). A step made into the machine's layer (cache = "layer": its tools) isn't
// one: it goes with the row's other steps. {name, on, steps, oses: the systems, null for all}.
const hasRun = (st) => !!String(st.run || st.script || "").trim();
export const isPrep = (st) => !!st.cache;
export function rowParts(row) {
  const out = [];
  for (const st of row.steps) {
    if (isPrep(st)) continue;
    const name = st.name || "step";
    let p = out.find((x) => x.name === name);
    if (!p) out.push((p = { name, on: false, steps: [], os: new Set() }));
    p.steps.push(st);
    if (!st.off) p.on = true;
    (osList(st.os).length ? osList(st.os) : SYSTEMS).forEach((o) => p.os.add(o));
  }
  return out.map((p) => ({ name: p.name, on: p.on, steps: p.steps, oses: p.os.size === 3 ? null : SYSTEMS.filter((o) => p.os.has(o)) }));
}
// The steps a ticked row runs: its parts ticked on, and its layer's steps when any of those is.
export function activeSteps(row) {
  const on = row.steps.filter((st) => !isPrep(st) && !st.off);
  return on.some(hasRun) ? row.steps.filter((st) => isPrep(st) || !st.off) : on;
}
// A row's Try it: null (it has none), "on", "off" (left out), or "blocked": the parts that make
// its artifacts (a step's own artifacts) are all left out, so there's nothing to install.
export function tryState(row) {
  const r = row.recipe || {};
  if (!r.try && !r.install) return null;
  if (row.tryOff) return "off";
  const makers = row.steps.filter((st) => !isPrep(st) && [st.artifacts || []].flat().length);
  return makers.length && makers.every((st) => st.off) ? "blocked" : "on";
}
// The parts that make what Try it installs, by name.
export const tryMakers = (row) => rowParts(row).filter((p) => p.steps.some((st) => [st.artifacts || []].flat().length)).map((p) => p.name);

// A plan row from what Suggest found: its steps (an optional one left out at first), its other
// keys, the machines it names. Its install check ([try]) left out at first: the run page's Try
// it is how a person tries what it made.
export function rowOf(c) {
  const r = c.recipe || {};
  const steps = asSteps(r, c.title, c.systems).map((st) => (st.optional ? { ...st, off: true } : st));
  return { id: c.id, title: c.title, from: c.from, about: c.about || "", left: c.left || [], systems: c.systems || null,
    on: [r.on || []].flat(), recipe: r, steps, ticked: false, open: false, tryOff: true };
}
// A custom plan row: one step, its command empty, ticked.
export const ownRow = (n, cmd = "", name = "build") => ({ id: `own:${n}`, title: "Custom command", from: "custom", about: "", left: [], systems: null,
  on: [], recipe: {}, steps: [{ name, run: cmd }], ticked: true, open: true, own: true });

// The systems a row's steps run on (lab: to tell the machines it names); null: any.
export function rowSystems(row, lab) {
  const named = [...new Set(row.on.map((s) => systemOf(s, lab)).filter(Boolean))];
  let any = false;
  const got = new Set();
  for (const st of activeSteps(row)) { const l = osList(st.os); if (!l.length) any = true; l.forEach((x) => got.add(x)); }
  if (any) (named.length ? named : row.systems || SYSTEMS).forEach((x) => got.add(x));
  const l = SYSTEMS.filter((x) => got.has(x));
  return l.length === 3 && !named.length && !row.systems ? null : l;
}

const seconds = (t) => { const m = /^\s*(\d+(?:\.\d+)?)\s*([smhd]?)\s*$/.exec(String(t || "")); return m ? Number(m[1]) * { "": 1, s: 1, m: 60, h: 3600, d: 86400 }[m[2]] : 0; };
const duration = (s) => (s % 3600 === 0 ? `${s / 3600}h` : s % 60 === 0 ? `${s / 60}m` : `${s}s`);

// The ticked rows as one run: their ticked steps in order (a name used before on the same
// system is prefixed with its row's; a row that names machines has its steps kept to their
// systems), the toolsets each system gets, packages, artifacts and variables combined, time
// limits summed, the first Try it left in. {recipe, on, left, noTry}: the machines the rows name,
// what couldn't be merged, and whether every Try it among them is left out.
export function mergePlan(rows, lab) {
  const used = new Map(), steps = [], left = [], on = [];
  const sysOf = (s) => (osList(s.os).length ? osList(s.os) : SYSTEMS);
  const clash = (s) => !s.name || sysOf(s).some((o) => used.get(s.name)?.has(o));
  let tries = 0, tried = 0;
  const tools = Object.fromEntries(SYSTEMS.map((o) => [o, []]));
  const out = { artifacts: [], env: {}, params: {} };
  let pk = null, secs = 0;
  for (const row of rows.filter((x) => x.ticked)) {
    const r = row.recipe || {}, sys = rowSystems(row, lab) || SYSTEMS;
    const named = [...new Set(row.on.map((s) => systemOf(s, lab)).filter(Boolean))];
    on.push(...row.on);
    for (const st of activeSteps(row)) {
      if (!hasRun(st)) continue;
      const s = { ...st };
      delete s.off; delete s.optional;
      if (!osList(s.os).length && named.length) { const os = osValue(named); if (os) s.os = os; }
      if (clash(s)) s.name = `${row.title} ${s.name || "step"}`.trim();
      if (!used.has(s.name)) used.set(s.name, new Set());
      sysOf(s).forEach((o) => used.get(s.name).add(o));
      steps.push(s);
    }
    for (const o of sys) tools[o].push(...[r.toolsets || []].flat(), ...[(r.on_os || {})[o]?.toolsets || []].flat());
    for (const o of SYSTEMS) { const setup = (r.on_os || {})[o]?.setup; if (setup) (out.on_os ||= {})[o] = { ...(out.on_os?.[o] || {}), setup }; }
    if (r.packages) {
      if (!pk) pk = Array.isArray(r.packages) ? [...r.packages] : { ...r.packages };
      else if (Array.isArray(pk) && Array.isArray(r.packages)) pk.push(...r.packages.filter((x) => !pk.includes(x)));
      else if (!Array.isArray(pk) && !Array.isArray(r.packages)) for (const [k, v] of Object.entries(r.packages)) pk[k] = [...new Set([...(pk[k] || []), ...v])];
      else left.push(`${row.title}: its packages (one names them per package family, another doesn't)`);
    }
    out.artifacts.push(...[r.artifacts || []].flat().filter((x) => !out.artifacts.includes(x)));
    for (const k of ["env", "params"]) for (const [n, v] of Object.entries(r[k] || {})) {
      if (n in out[k] && out[k][n] !== String(v)) left.push(`${row.title}: ${k === "env" ? "variable" : "parameter"} ${n}=${v} (another row sets it)`);
      else out[k][n] = String(v);
    }
    secs += seconds(r.timeout);
    const ts = tryState(row);
    if (ts) tries += 1;
    if (ts === "on") tried += 1;
    if (r.install && ts === "on" && !out.install) out.install = r.install;     // what its Try it installs ([install])
    if (r.try && ts === "on" && !out.try) out.try = r.try;
    else if (r.try && ts === "on") left.push(`${row.title}: its Try it (the first row's is used)`);
    if (r.submodules) out.submodules = true;
    if (r.lfs) out.lfs = true;
    if (r.dir && !out.dir) out.dir = r.dir;
    if (r.envs) out.envs = { ...(out.envs || {}), ...r.envs };
  }
  const ts = SYSTEMS.map((o) => [...new Set(tools[o])]);
  if (ts.every((t) => t.join() === ts[0].join())) { if (ts[0].length) out.toolsets = ts[0]; }
  else SYSTEMS.forEach((o, i) => { if (ts[i].length) (out.on_os ||= {})[o] = { ...(out.on_os?.[o] || {}), toolsets: ts[i] }; });
  if (pk) out.packages = pk;
  if (secs) out.timeout = duration(secs);
  out.steps = steps;
  for (const k of ["artifacts"]) if (!out[k].length) delete out[k];
  for (const k of ["env", "params"]) if (!Object.keys(out[k]).length) delete out[k];
  return { recipe: out, on: [...new Set(on)], left, noTry: tries > 0 && !tried };
}

// The systems the plan's steps run on: {system: needed (a step is only for it, or a row's
// machines are of it) | "any" (steps for every system)}.
export function planSystems(rows, lab) {
  const need = {};
  for (const row of rows.filter((x) => x.ticked && activeSteps(x).some(hasRun))) {
    const sys = rowSystems(row, lab);
    if (!sys) SYSTEMS.forEach((o) => { need[o] ||= "any"; });
    else sys.forEach((o) => { need[o] = "needed"; });
  }
  return need;
}

// Machines for the plan, a group per system it can run on: the machines its rows name first,
// then this computer's made ones of that system (Linux: its Docker targets, then VMs), then
// other computers', then ones not built yet. `tick`: the one ticked when wjtest picks (a
// system steps need; Linux, too, when some run anywhere).
export function suggestMachines(rows, lab, buildDocker = true) {
  const need = planSystems(rows, lab), named = mergePlan(rows, lab).on;
  const groups = [];
  for (const o of SYSTEMS.filter((x) => need[x])) {
    const items = [];
    const add = (p, label, ready, why = "") => { if (!items.some((x) => pickSpec(x.p) === pickSpec(p))) items.push({ p, label, ready, why }); };
    for (const s of named) {
      const p = pickOf(s, lab);
      if (p && systemOf(p, lab) === o) add(p, pickSpec(p).replace(/^vm:|^docker:/, ""), true, "the plan names it");
    }
    for (const L of lab) {
      if (o === "linux" && buildDocker && !L.w) for (const c of L.conts.filter((x) => x.built)) add({ where: "", kind: "docker", machine: c.target, env: "" }, c.target, true, "a container");
      for (const v of L.vms.filter((x) => x.os === o && x.image)) add({ where: L.w, kind: "vm", machine: v.guest, env: "" }, v.guest, true, L.w ? `on ${L.w}` : "a VM");
    }
    for (const L of lab) for (const v of L.vms.filter((x) => x.os === o && !x.image)) add({ where: L.w, kind: "vm", machine: v.guest, env: "" }, v.guest, false, "not built yet: built first");
    const tick = items.find((x) => x.ready) || null;
    const anyHere = rows.some((r) => r.ticked && activeSteps(r).some((st) => hasRun(st) && !osList(st.os).length) && !rowSystems(r, lab));
    groups.push({ system: o, need: need[o], items, tick: need[o] === "needed" || (o === "linux" && anyHere) ? tick : null });
  }
  return groups;
}
