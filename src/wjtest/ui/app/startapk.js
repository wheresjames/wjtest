// Start with an Android app (an .apk: a path, a link or a dropped file; Start's kind "apk"): its
// step 2 is devices rather than machines, by their target names (android-35@host,
// lin1/android-35@host/emulator-5600, android-35@vm:debian-13-xfce). Those ready now are chips
// (a computer's own android-emulator environment installed, a running device of the user's, a
// machine whose android-emulator layer is built); + Add a device makes another (a computer, then
// itself or one of its Linux machines, then the device), saying what is built first. Several can
// be picked: Start submits a job on each one's computer (wjtest android open, POST
// /android/open), and the page shows how each goes; one device's screen (Install and open) or
// log (Install and check) opens when it ends.
import { api, esc, toast } from "./helpers.js";
import { badge, btn, whereLink } from "./screentools.js";
import { hubComputers } from "./machines.js";
import { acardHtml, afld } from "./addmachine.js";
import { compName } from "./startwhere.js";
import { startState } from "./startinput.js";
import { nodeDot } from "./settings.js";
import { progHtml } from "./views.js";
import { routeLeft } from "./routing.js";

const RESULT = "wjtest-android-open: ";          // the job's last line (androidcmds.RESULT)
const DEVICES = ["android-35"];                   // android.DEFAULT_API: the device a computer starts by default
// The devices a place can have: on a computer itself, each version installed there (the default
// too, built first when missing) in each profile; in a VM, every version (the android-emulator
// toolset's; one whose layer isn't built yet is built first) in each profile.
function devicesOf(L, place) {
  const def = L?.t?.default_api || 35;
  const all = (L?.t?.versions || [{ api: def, name: `API ${def}` }]).map((v) => v.api);
  const apis = place === "host" ? [...new Set([...(L?.t?.apis || []), def])].sort((a, b) => b - a) : all;
  const name = (a) => L?.t?.versions?.find((v) => v.api === a)?.name || `API ${a}`;
  const first = (a) => (place === "host" ? !(L?.t?.apis || []).includes(a)
    : a !== def || !(L?.t?.vm_ready || []).includes(place.replace(/^vm:/, "")));
  const profs = L?.t?.profiles?.length ? L.t.profiles : [{ id: "phone", label: "Phone" }];
  return apis.flatMap((a) => profs.map((p) => ({ value: `android-${a}${p.id === "phone" ? "" : `:${p.id}`}`,
    label: `${name(a)} · ${p.label}${first(a) ? (place === "host" ? " (installed first)" : " (its layer built first)") : ""}` })));
}
const ENV_NOTE = "its android-emulator environment installed first (about 5 minutes, 9 GB; kept)";
const LAYER_NOTE = "a fresh VM: its android-emulator layer built first (about 10 GB, several minutes; kept), the emulator on its desktop";

// The page's state: {lab: [{w, t, vms, error}] | null, picks: [spec], extra: [choice], mk: {open, w, place, device}}.
export const apk = () => (startState.apk ||= { lab: null, picks: [], extra: [], mk: { open: false, w: "", place: "", device: DEVICES[0] }, asking: false });

const specOf = (w, device, on) => `${w ? `${w}/` : ""}${device}@${on}`;
const linuxVms = (vms) => (vms || []).filter((v) => v.os && !["windows", "macos", "android"].includes(v.os));
const vmWhy = (v) => (v.arch && !/^(x86_64|amd64)$/.test(v.arch) ? `${v.arch}: the Android emulator is for x86_64 machines only` : "");
const hostWhy = (h) => (h ? h.why || (h.free_mb != null && h.free_mb < h.device_mb ? `${h.free_mb} MB of memory free; a device takes about ${h.device_mb} MB` : "") : "no answer");

// A choice: {spec, w, on (android-35@…, as POST /android/open takes it), device, hint, todo (what
// is built first, or ""), running}.
function choice(w, device, place, hint, todo = "", running = false) {
  return { spec: specOf(w, device, place), w, on: `${device}@${place}`, device, hint, todo, running };
}

// Ready now, on each computer.
function readyOf(L) {
  const out = [];
  const h = L.t?.host;
  if (h && !hostWhy(h) && h.installed) out.push(choice(L.w, DEVICES[0], "host", "a new device on the computer itself, from its android-emulator environment: in seconds"));
  for (const d of L.t?.devices || []) {
    out.push(choice(L.w, d.device, `host/${d.serial}`, `the running device ${d.serial}${d.kept ? `, kept as ${d.kept}: what is installed stays` : ""}`, "", true));
  }
  for (const v of linuxVms(L.vms)) {
    if ((L.t?.vm_ready || []).includes(v.guest) && !vmWhy(v)) out.push(choice(L.w, DEVICES[0], `vm:${v.guest}`, "a fresh VM on its android-emulator layer, the emulator on its desktop"));
  }
  return out;
}
export const apkChoices = () => {
  const A = apk();
  const all = [...(A.lab || []).flatMap(readyOf), ...A.extra];
  return all.filter((c, i) => all.findIndex((x) => x.spec === c.spec) === i);
};
export const apkPicked = () => { const A = apk(), all = apkChoices(); return A.picks.map((s) => all.find((c) => c.spec === s)).filter(Boolean); };

// Every computer's answer: its places (GET /android/targets) and Linux machines (Start's lab,
// asked already: vmsOf(w); else asked here).
export async function apkLoad(vmsOf, after) {
  const A = apk();
  if (A.lab || A.asking) return;
  A.asking = true;
  A.lab = await Promise.all(hubComputers().map(async (w) => {
    const known = vmsOf(w);
    const [t, tg] = await Promise.all([api("/android/targets", { where: w, quiet: true }).catch((e) => ({ error: e.message })),
      known ? null : api("/targets", { where: w, quiet: true }).catch(() => null)]);
    if (t?.error) return { w, t: null, vms: [], error: t.error };
    return { w, t, vms: known || (tg?.vms || []).filter((v) => !v.physical && !v.plain) };
  }));
  A.asking = false;
  // Picked first: a new device on a computer itself (this one's first), as it's quickest.
  if (!A.picks.length) {
    const c = apkChoices().find((x) => x.on.endsWith("@host")) || apkChoices()[0];
    if (c) A.picks = [c.spec];
  }
  after();
}

// + Add a device: the places of the computer chosen, each with what it needs or why it can't.
function places(L) {
  if (!L) return [];
  const h = L.t?.host;
  const out = [{ value: "host", label: `${compName(L.w)} itself`, why: hostWhy(h), todo: h?.installed ? "" : ENV_NOTE }];
  for (const v of linuxVms(L.vms)) {
    const ready = (L.t?.vm_ready || []).includes(v.guest);
    out.push({ value: `vm:${v.guest}`, label: `${v.guest} (a fresh VM)`, why: vmWhy(v), todo: ready ? "" : LAYER_NOTE });
  }
  return out;
}
function makerHtml(A) {
  const mk = A.mk, L = A.lab.find((x) => x.w === mk.w) || A.lab[0];
  const ps = places(L);
  if (!ps.some((p) => p.value === mk.place && !p.why)) mk.place = ps.find((p) => !p.why)?.value || "";
  const p = ps.find((x) => x.value === mk.place);
  const devs = devicesOf(L, mk.place);
  if (!devs.some((d) => d.value === mk.device)) mk.device = devs[0]?.value || DEVICES[0];
  const prev = !p ? `<span class="muted">Nothing on ${esc(compName(L?.w ?? ""))} takes an Android device${L?.error ? `: ${esc(L.error)}` : ""}.</span>`
    : `<code>${esc(specOf(L.w, mk.device, p.value))}</code> <span class="muted">${esc(p.todo || (p.value === "host" ? "ready: a new device in seconds" : "ready: its layer is built"))}</span>`;
  return `<div class="stmake akmake">
    <div class="stmgrid">
      ${afld("Computer", `<select id="akmk-w">${A.lab.map((x) => `<option value="${esc(x.w)}"${x.w === L?.w ? " selected" : ""}>${esc(compName(x.w))}${x.w ? "" : " (this computer)"}</option>`).join("")}</select>`)}
      ${afld("Where", `<select id="akmk-place">${ps.map((x) => `<option value="${esc(x.value)}"${x.value === mk.place ? " selected" : ""}${x.why ? " disabled" : ""}>${esc(x.label)}${x.why ? ` — ${esc(x.why)}` : ""}</option>`).join("")}</select>`)}
      ${afld("Device", `<select id="akmk-dev">${devs.map((d) => `<option value="${esc(d.value)}"${d.value === mk.device ? " selected" : ""}>${esc(d.label)}</option>`).join("")}</select>`)}</div>
    <div class="stmprev">${prev}</div>
    <div class="row"><button type="button" class="primary" data-akmkadd="1"${p ? "" : " disabled"}>Add to picks</button>
      <button type="button" class="linkish" data-akmk="0">Close</button></div></div>`;
}

// Step 2's card.
export function apkWhereHtml(n) {
  const A = apk();
  if (!A.lab) return acardHtml(n, "Devices", "Asking each computer where a device can go…", "");
  const picked = apkPicked().map((c) => `<span class="stpick" title="${esc(c.todo || c.hint)}">${c.w ? nodeDot(c.w) : ""}${c.todo ? '<span class="stnew">new</span>' : ""}
    <span class="stpname">${esc(c.spec)}</span><button type="button" class="stx" data-akunpick="${esc(c.spec)}" aria-label="remove">×</button></span>`).join("");
  const multi = A.lab.length > 1;
  const ready = A.lab.map((L) => {
    const cs = readyOf(L);
    if (!cs.length) return "";
    return `<div class="stcomp">${multi ? `<div class="stchead">${nodeDot(L.w)}<strong>${esc(compName(L.w))}</strong>${L.w ? "" : '<span class="lh-here">this computer</span>'}</div>` : ""}
      <div class="chips akchips">${cs.map((c) => `<label class="chip" title="${esc(c.hint)}"><input type="checkbox" data-akpick="${esc(c.spec)}"${A.picks.includes(c.spec) ? " checked" : ""}>
        <span class="tick"></span><span class="mono">${esc(c.spec)}</span>${c.running ? " <small>running</small>" : ""}</label>`).join("")}</div></div>`;
  }).join("");
  const body = `<div class="stpicked">${picked || '<span class="muted">Nothing picked yet: pick below, or add a device.</span>'}</div>
    <div class="stlist flow">${ready || '<p class="muted asmall stnone">No device is ready on any computer: add one, and what it needs is built first.</p>'}</div>
    ${A.mk.open ? makerHtml(A) : '<button type="button" class="akadd" data-akmk="1">+ Add a device</button>'}`;
  return acardHtml(n, "Devices", "", body);
}

// The card's clicks and changes; true when one was its own (redraw() then).
export function apkEvent(ev, redraw) {
  const A = apk(), t = ev.target;
  if (ev.type === "change") {
    if (t.dataset.akpick) {
      A.picks = t.checked ? [...A.picks, t.dataset.akpick] : A.picks.filter((s) => s !== t.dataset.akpick);
    } else if (t.id === "akmk-w") { A.mk.w = t.value; A.mk.place = ""; } else if (t.id === "akmk-place") A.mk.place = t.value;
    else if (t.id === "akmk-dev") A.mk.device = t.value;
    else return false;
    redraw();
    return true;
  }
  const b = t.closest?.("[data-akmk], [data-akmkadd], [data-akunpick]");
  if (!b) return false;
  if (b.dataset.akunpick) A.picks = A.picks.filter((s) => s !== b.dataset.akunpick);
  else if (b.dataset.akmk) A.mk.open = b.dataset.akmk === "1";
  else {
    const L = A.lab.find((x) => x.w === A.mk.w) || A.lab[0];
    const p = places(L).find((x) => x.value === A.mk.place && !x.why);
    if (!p) return true;
    const c = choice(L.w, A.mk.device, p.value, p.value === "host" ? "a new device on the computer itself" : "a fresh VM, the emulator on its desktop", p.todo);
    if (!apkChoices().some((x) => x.spec === c.spec)) A.extra.push(c);
    if (!A.picks.includes(c.spec)) A.picks.push(c.spec);
    A.mk.open = false;
  }
  redraw();
  return true;
}

// This computer's own licence acceptances, for an environment a node builds for it.
export async function apkLicences() {
  const lic = await api("/licenses", { where: "" }).catch(() => null);
  return Object.fromEntries((lic?.licenses || []).filter((l) => l.accepted && l.state).map((l) => [l.id, { version: l.accepted_version, accepted: l.accepted }]));
}

const screenOf = (c, res) => whereLink(c.w, `running/${res.ref.startsWith("host/") ? `device/${res.ref.slice(5)}` : `vm/${res.ref.split("/").map(encodeURIComponent).join("/")}`}`);

// Started: srcOf(w) is {path} | {upload} | {url} as computer w takes it (sent there already);
// a row each in foot as it goes. One device: its screen or its log opens when it ends; several:
// each row links to its own. back(): the form again.
export async function apkGo(me, { srcOf, picks, check, name, licenses }, foot, back) {
  const label = check ? "Install and check" : "Install and open";
  const rows = picks.map((c) => ({ c, state: "starting", job: "", line: "", error: "", res: null }));
  const draw = () => {
    const failed = rows.every((r) => r.state === "failed");
    const html = rows.map((r) => {
      const [st, cls] = { starting: ["starting", "run"], running: ["working", "run"], done: [check ? r.res?.check || "done" : "done", r.res?.check === "FAIL" ? "bad" : "ok"], failed: ["failed", "bad"] }[r.state];
      const links = [r.job && `<a href="${whereLink(r.c.w, `job/${encodeURIComponent(r.job)}`)}">its log</a>`,
        r.res && !check && `<a href="${screenOf(r.c, r.res)}">its screen</a>`].filter(Boolean).join(" · ");
      return `<div class="stprow">${badge(st, cls)}<div class="stpwhat"><strong class="mono">${esc(r.c.spec)}</strong>
        <div class="muted asmall">${r.error ? `<span class="bad">${esc(r.error)}</span> ` : esc(r.c.todo ? `${r.c.todo} · ` : "")}${links}</div>
        ${r.state === "running" && r.line ? progHtml({ progress: null, status: r.line.replace(/^==> /, "") }) : ""}</div></div>`;
    }).join("");
    foot.innerHTML = `<section class="acard stprog"><header class="ahead"><span class="anum">${failed ? "!" : "→"}</span>
        <div class="atitle"><h2>${failed ? "It didn't start" : esc(label)}</h2><p>${esc(name)} on ${rows.length === 1 ? "one device" : `${rows.length} devices`}. This page can be closed: it carries on, a job each in Activity${check ? "" : "; the devices are in Running"}.</p></div>
        ${rows.some((r) => r.state === "failed") ? `<div class="aside">${btn("Change it", { akback: "1" })}</div>` : ""}</header>${html}</section>`;
    foot.querySelector("[data-akback]")?.addEventListener("click", back);
  };
  draw();
  await Promise.all(rows.map(async (r) => {
    try {
      const src = await srcOf(r.c.w);
      r.job = (await api("/android/open", { method: "POST", body: { ...src, on: r.c.on, check, ...(r.c.w ? { licenses } : {}) }, where: r.c.w })).id;
      r.state = "running";
    } catch (e) { Object.assign(r, { state: "failed", error: e.message }); }
    draw();
  }));
  while (rows.some((r) => r.state === "running")) {
    await new Promise((ok) => setTimeout(ok, 1500));
    if (routeLeft(me)) return;
    await Promise.all(rows.filter((r) => r.state === "running").map(async (r) => {
      const j = await api(`/jobs/${r.job}`, { where: r.c.w, quiet: true }).catch(() => null);
      const lines = String(await api(`/jobs/${r.job}/log`, { where: r.c.w, quiet: true }).catch(() => "")).trim().split("\n").filter(Boolean);
      r.line = lines.filter((l) => !l.startsWith(RESULT)).pop() || r.line;
      if (!j || ["queued", "running"].includes(j.state)) return;
      const line = [...lines].reverse().find((l) => l.startsWith(RESULT));
      r.res = line ? JSON.parse(line.slice(RESULT.length)) : null;
      if (j.state !== "done" && !(r.res && check)) Object.assign(r, { state: "failed", error: r.line || j.state });
      else {
        r.state = "done";
        if (r.res && !check) toast(`${r.res.package} started on ${r.c.spec}`);
      }
    }));
    draw();
  }
  if (rows.length === 1 && rows[0].state === "done") {
    const r = rows[0];
    location.hash = check || !r.res ? whereLink(r.c.w, `job/${r.job}`) : screenOf(r.c, r.res);
  }
}
