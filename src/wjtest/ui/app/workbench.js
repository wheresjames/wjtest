// wjtest's web UI: The workbench dialogs. (ui/app.js loads the modules.)
import { API, link, state } from "./core.js";
import { api, esc, pageTask, toast } from "./helpers.js";
import { badge, btn, drawTask, followJob, gb, holdBtn, infoTip, taskEnd, taskStep } from "./screentools.js";
import { act, streamLog, tabCtx } from "./runningtabs.js";
import { kindTag, when } from "./views.js";
import { below } from "./hardware.js";
import { layerContents, layerPins, packagesHtml } from "./dashboard.js";
import { addState } from "./addmachine.js";
import { shq } from "./dockerparts.js";
import { showTab } from "./activity.js";
import { copyText } from "./errors.js";
import { route } from "./routing.js";
import { browseDisk, diffDisks, exportDisk, sizeTxt, waitJob } from "./disks.js";
import { refreshSoon } from "./theme.js";
import { typeInto } from "./install.js";

// ---- the workbench dialogs --------------------------------------------
// A modal form outside #main, so the page refreshing underneath doesn't take it away.
// closeX: a ✕ at the top right instead of the Close button at the bottom (a dialog with
// nothing to submit, such as the file browser).
export function dialog(title, body, { submit = "OK", wide = false, cls = "", onOpen = null, closeX = false } = {}) {
  return new Promise((resolve) => {
    const dlg = document.createElement("dialog");
    dlg.className = "dlg" + (wide ? " wide" : "") + (cls ? ` ${cls}` : "");
    const x = closeX && !submit;
    dlg.innerHTML = `<form method="dialog">${x ? `<div class="dlghead"><h3>${esc(title)}</h3>
        <button value="cancel" class="dlgx" formnovalidate title="Close (Esc)" aria-label="Close">✕</button></div>` : `<h3>${esc(title)}</h3>`}
      <div class="dlgbody">${body}</div>
      ${x ? "" : `<div class="row dlgbtns"><div class="spacer"></div><button value="cancel" formnovalidate>${submit ? "Cancel" : "Close"}</button>
      ${submit ? `<button value="ok" class="primary">${esc(submit)}</button>` : ""}</div>`}</form>`;
    document.body.appendChild(dlg);
    dlg.addEventListener("close", () => {
      const data = Object.fromEntries([...dlg.querySelectorAll("[name]")].map((x) =>
        [x.name, x.type === "checkbox" ? x.checked : x.type === "radio" ? (x.checked ? x.value : undefined) : x.value])
        .filter(([, v]) => v !== undefined));
      dlg.querySelectorAll("input[type=radio]:checked").forEach((x) => { data[x.name] = x.value; });
      resolve(dlg.returnValue === "ok" ? data : null);
      dlg.remove();
    });
    dlg.showModal();
    const first = dlg.querySelector("input:not([type=radio]):not([type=checkbox]), textarea");
    if (first) first.focus();
    if (onOpen) onOpen(dlg);
  });
}

export const field = (label, html, hint = "") => `<label class="fld"><span>${esc(label)}</span>${html}${hint ? `<small class="muted">${hint}</small>` : ""}</label>`;

// A machine's hardware (its definition: a preset and parts it sets itself), from each VM's
// next start. From the machine card, or a VM's page (where it can restart the VM to try it).
export const hardwareItem = (g) => (g.user_defined ? btn("Hardware…", { machinehw: g.guest, title: "Its virtual disk, network card and access, display and firmware" }) : "");
// A desktop's look (appearance.py, a Docker target's appearance.sh): light or dark, a solid
// background colour; "" each: the desktop's own. Fields named <p>theme and <p>bg. A machine's
// (machine): a solid colour unless it's "picture" (the desktop's own), as appearance.py has it:
// VNC sends a solid colour far faster than a picture.
// A VM layer's own names (aliases layer:<machine>/<layer>): after its name, and Names… to change them.
export const layerNames = (l) => (l?.aliases || []).map((a) => `<span class="achip">${esc(a)}</span>`).join(" ");
// A saved layer's own names.
export const nameLayerItem = (g, n) => (state.where ? "" : btn("Names…", { vmlayername: n.key, machine: g.guest,
  names: ((g.layers || []).find((x) => x.key === n.key)?.aliases || []).join(" "), title: "Custom short names for this layer" }));
// Copy to…: another computer (this one, or a node) gets this unit, as a job here
// running wjtest copy. Only when there's another computer to copy to; a macOS unit (mac) only
// to a Mac.
export const copyItem = (kind, ref, what, mac = false) => ((state.nodes || []).length
  ? btn("Copy to…", { copyunit: kind, cref: ref, cwhat: what, cfrom: state.where || "", ...(mac ? { cmac: "1" } : {}),
    title: "Copy it to another computer (a node, or this one): what it stands on goes too, where that one lacks it" }) : "");
export const aliasesItem = (g) => (!g.physical ? btn("Aliases…", { machinealias: g.guest, title: "Custom short names for it, accepted wherever it's named" }) : "");
export const signinItem = (g) => (g.physical ? "" : btn("Sign-in…", { machinesignin: g.guest, title: "tester's password on it: see it, copy it, or choose its own" }));
export const appearanceItem = (g) => (g.user_defined && !g.physical ? btn("Appearance…", { machinelook: g.guest, title: "Its desktop's theme (light or dark) and background colour" }) : "");
export const DEFAULT_BACKGROUND = "#2b3440";       // appearance.DEFAULT_BACKGROUND
export function appearanceFields(theme = "", bg = "", p = "ap", machine = true) {
  const opt = (v, l) => `<label><input type="radio" name="${p}theme" value="${v}"${(theme || "") === v ? " checked" : ""}>${l}</label>`;
  // A machine: solid unless "picture"; a container target: its own unless a colour.
  const isSolid = machine ? bg !== "picture" : !!bg;
  const colour = /^#[0-9a-f]{6}$/i.test(bg || "") ? bg : DEFAULT_BACKGROUND;
  const solid = (v, l, title = "") => `<label${title ? ` title="${esc(title)}"` : ""}><input type="radio" name="${p}solid" value="${v}"${isSolid === !!v ? " checked" : ""}>${l}</label>`;
  const choices = machine ? `${solid("1", "Solid colour", "Fastest over VNC")}${solid("", "Its picture", "The desktop's own: slower over VNC")}`
    : `${solid("", "Its own")}${solid("1", "Solid colour")}`;
  return `<div class="fld"><span>Theme</span><div class="seg">${opt("", "Its own")}${opt("light", "Light")}${opt("dark", "Dark")}</div></div>
    <div class="fld"><span>Background</span><div class="lookbg"><div class="seg">${choices}</div>
      <input type="color" name="${p}bg" value="${esc(colour)}"${isSolid ? "" : " hidden"} aria-label="Background colour" title="Pick the colour"></div></div>`;
}
// Its values from a form: {theme, background} (a machine's: a colour or "picture").
export function appearanceValues(root, p = "ap", machine = true) {
  const theme = root.querySelector(`[name=${p}theme]:checked`)?.value || "";
  const solid = !!root.querySelector(`[name=${p}solid]:checked`)?.value;
  return { theme, background: solid ? root.querySelector(`[name=${p}bg]`).value : machine ? "picture" : "" };
}
// Each part's choices: [value, name, what it's for].
export const HW_PARTS = {
  disk_bus: ["Disk", [["virtio", "virtio", "fast; needs virtio drivers"], ["sata", "SATA (AHCI)", "nearly every system"],
    ["nvme", "NVMe", "Windows 10 and later, current Linux and BSDs"]]],
  nic: ["Network", [["virtio", "virtio", "fast; needs virtio drivers"], ["e1000", "Intel e1000", "nearly every system"],
    ["e1000e", "Intel e1000e", "newer Windows"], ["rtl8139", "Realtek RTL8139", "very old systems"]]],
  video: ["Display", [["virtio-gl", "virtio with GL", "3D in the guest; can't be suspended"], ["virtio", "virtio", "VGA-compatible, no 3D"],
    ["std", "Standard VGA", "nearly every system"], ["cirrus", "Cirrus", "very old systems (BIOS firmware)"]]],
};
const HW_FIRMWARE = [["uefi", "UEFI", "current systems"], ["bios", "BIOS", "older systems, MBR disks"],
  ["uefi-secure", "UEFI with Secure Boot", "Windows 11"]];
// Network access of a machine's VMs (QEMU's restrict=on when blocked: SSH still works).
const HW_NETWORK = [["on", "Allowed", "the internet and this computer, as usual"],
  ["off", "Blocked", "no internet, no reaching this computer; wjtest still gets in over SSH. Image builds keep it"]];
async function machineHw(name) {
  const g = (await api("/targets")).vms.find((v) => v.guest === name);
  if (!g?.hw || g.hw.error) throw new Error(g?.hw?.error || `no machine ${name}`);
  return { ...g.hw, editable: !!g.user_defined };
}
// The settings themselves (the VM page's Hardware tab, and the machine card's dialog). `side`:
// what goes at the right of the preset's row (the tab's Save buttons, pinned there).
// A macOS machine's sound card (wjtest-vz --sound): virtio sound to the Mac's own output.
const HW_SOUND = [["off", "None", "as a Mac VM has by default: some apps and videos stall without one"],
  ["on", "Sound card", "plays through the Mac's own output (not to this page); output only, no microphone. Its VMs may boot instead of resuming a saved state: a minute or two slower"]];
function hwFormHtml(hw, vm, side = "") {
  if (hw.vz) return macHwFormHtml(hw, vm, side);
  const fws = HW_FIRMWARE.filter(([v]) => v !== "uefi-secure" || hw.windows || hw.firmware === "uefi-secure")
    .map(([v, l, h]) => [v, v === hw.firmware_default ? `${l} (as built)` : l, h]);
  const sel = (key, label, opts, cur) => `<label class="fld hwfld"><span>${esc(label)}</span><select name="${key}">${opts.map(([v, l, h]) =>
    `<option value="${v}" data-hint="${esc(h)}"${v === cur ? " selected" : ""}>${esc(l)}</option>`).join("")}</select>
    <small class="muted hwhint">${esc((opts.find(([v]) => v === cur) || opts[0])[2])}</small></label>`;
  return `<div class="hwhead"><div class="row hwpreset"><span class="alabel">Preset</span><div class="seg">
      ${["modern", "compatible"].map((p) => `<label><input type="radio" name="hardware" value="${p}"${hw.preset === p ? " checked" : ""}>${p === "modern" ? "Modern" : "Legacy"}</label>`).join("")}</div>
      <span class="hwcustom">${hw.custom ? badge("custom", "warn") : ""}</span></div>${side ? `<div class="spacer"></div>${side}` : ""}</div>
    <div class="hwgrid">${Object.entries(HW_PARTS).map(([k, [label, opts]]) => sel(k, label, opts, hw[k])).join("")}
      ${sel("firmware", "Firmware", fws, hw.firmware)}
      ${hw.network_supported ? sel("network", "Network access", HW_NETWORK, hw.network === false ? "off" : "on") : ""}</div>
    <div class="hwfoot"><details class="hwmore"${hw.qemu_args ? " open" : ""}><summary>Extra QEMU arguments</summary>
      <input name="qemu_args" class="text mono" value="${esc(hw.qemu_args || "")}" placeholder="-device virtio-keyboard-pci" autocomplete="off" spellcheck="false">
      <small class="muted">Added to QEMU's command line as written, for anything the settings above don't cover. A mistake can stop the VM from starting.</small></details>
      <div class="hwrun"></div></div>
    <p class="muted hwnote">For the machine's VMs from their next start. ${vm?.suspended ? "This VM is suspended: it resumes on the hardware it was saved with (discard its saved memory to start it on these). " : ""}Changing
      the firmware or the disk of an installed system can stop it from booting.</p>`;
}
// A macOS machine's (Virtualization.framework's): none of QEMU's parts, its network and sound only.
function macHwFormHtml(hw, vm, side) {
  const sel = (key, label, opts, cur) => `<label class="fld hwfld"><span>${esc(label)}</span><select name="${key}">${opts.map(([v, l, h]) =>
    `<option value="${v}" data-hint="${esc(h)}"${v === cur ? " selected" : ""}>${esc(l)}</option>`).join("")}</select>
    <small class="muted hwhint">${esc((opts.find(([v]) => v === cur) || opts[0])[2])}</small></label>`;
  return `${side ? `<div class="hwhead"><div class="spacer"></div>${side}</div>` : ""}
    <div class="hwgrid">${hw.network_supported ? sel("network", "Network access", HW_NETWORK, hw.network === false ? "off" : "on") : ""}
      ${hw.sound_supported ? sel("sound", "Sound", HW_SOUND, hw.sound ? "on" : "off") : ""}</div>
    <div class="hwfoot"><div class="hwrun"></div></div>
    <p class="muted hwnote">For the machine's VMs from their next start. ${vm?.suspended ? "This VM is suspended: it resumes on the hardware it was saved with (discard its saved memory to start it on these). " : ""}</p>`;
}
// A preset fills in its parts; the custom badge follows what differs from it.
function wireHwForm(root, hw) {
  const hint = (sel) => { sel.closest(".hwfld").querySelector(".hwhint").textContent = sel.selectedOptions[0]?.dataset.hint || ""; };
  if (hw.vz) { root.querySelectorAll(".hwfld select").forEach((x) => x.addEventListener("change", () => hint(x))); return; }
  const custom = () => {
    const p = root.querySelector("[name=hardware]:checked").value;
    const differs = Object.keys(HW_PARTS).some((k) => root.querySelector(`[name=${k}]`).value !== hw.presets[p][k])
      || root.querySelector("[name=qemu_args]").value.trim();
    root.querySelector(".hwcustom").innerHTML = differs ? badge("custom", "warn") : "";
  };
  root.querySelectorAll("[name=hardware]").forEach((r) => r.addEventListener("change", () => {
    for (const k of Object.keys(HW_PARTS)) root.querySelector(`[name=${k}]`).value = hw.presets[r.value][k];   // firmware and extra arguments stay
    custom();
  }));
  root.querySelectorAll("select, [name=qemu_args]").forEach((x) => x.addEventListener("input", custom));
  // Each choice's note under its setting.
  root.querySelectorAll(".hwfld select").forEach((x) => x.addEventListener("change", () => hint(x)));
  root.querySelectorAll("[name=hardware]").forEach((r) => r.addEventListener("change", () => root.querySelectorAll(".hwfld select").forEach(hint)));
}
// A macOS machine's form gives its network and sound only.
const readHwForm = (root) => (!root.querySelector("[name=hardware]") ? Object.fromEntries(["network", "sound"]
  .filter((k) => root.querySelector(`[name=${k}]`)).map((k) => [k, root.querySelector(`[name=${k}]`).value !== "off"])) : readQemuHwForm(root));
const readQemuHwForm = (root) => Object.fromEntries(["disk_bus", "nic", "video", "firmware", "qemu_args"].map((k) => [k, root.querySelector(`[name=${k}]`).value])
  .concat([["hardware", root.querySelector("[name=hardware]:checked").value]],
    root.querySelector("[name=network]") ? [["network", root.querySelector("[name=network]").value !== "off"]] : []));
// Saves them; with a running VM and restart, stops it cleanly and starts it again to try them.
async function saveHardware(name, values, vm, restart) {
  try {
    await api(`/machines/${encodeURIComponent(name)}`, { method: "PATCH", body: values });
  } catch (e) { toast(e.message, true); return false; }
  if (!restart) { toast(`${name}: hardware saved, from its VMs' next start`); return true; }
  // The restart, step by step in the VM page's Output tab (the jobs' logs under the steps).
  const p = `/instances/${encodeURIComponent(vm.guest)}/${encodeURIComponent(vm.instance)}`;
  const t = pageTask(vm.ref, `Restarting ${vm.ref} with the new hardware`,
    ["Settings saved", "Shutting down cleanly (stopped anyway after 60 s)", "Starting"]);
  const run = async (action, k) => {
    const id = (await api(`${p}/${action}`, { method: "POST" })).id;
    taskStep(t, k);
    const j = await followJob(id, (text) => { t.cur = text; drawTask(t); });
    t.log += t.cur.replace(/\n*$/, "\n");
    t.cur = "";
    return j;
  };
  try {
    const stop = await run("stop", 1);
    if (stop.state !== "done") { taskEnd(t, `${vm.ref} didn't stop (${stop.state}); the hardware is saved for its next start.`, true); return true; }
    const start = await run("start", 2);
    if (start.state !== "done") { taskEnd(t, `${vm.ref} didn't start (${start.state}).`, true); return true; }
    taskEnd(t, `${vm.ref} is running with the new hardware.`);
  } catch (e) { taskEnd(t, e.message, true); }
  return true;
}
// The machine card's Hardware…: the same settings in a dialog.
// A machine's desktop look: applied to its running VMs at once, the others as they start.
// A machine's aliases (aliases.py): short names accepted wherever it's named.
export async function machineAliases(name) {
  let hw;
  try { hw = await machineHw(name); } catch (e) { toast(e.message, true); return; }
  const f = await dialog(`Aliases of ${name}`, `<div class="fld"><span>Aliases</span>
      <input name="ialiases" class="text" value="${esc((hw.aliases || []).join(" "))}" placeholder="e.g. work" autocomplete="off">
      <small class="muted">Nicknames for ${esc(name)}, accepted wherever it's named (wjtest lease, run, ssh…): space or comma between them. A nickname means one thing: one given here leaves whatever had it (a Docker target too).</small></div>`, { submit: "Save" });
  if (!f) return;
  try {
    const r = await api(`/machines/${encodeURIComponent(name)}`, { method: "PATCH", body: { aliases: (f.ialiases || "").split(/[\s,]+/).filter(Boolean) } });
    toast(`${name}: ${(r.aliases || []).join(", ") || "no aliases"}`);
    refreshSoon(0);
  } catch (e) { toast(e.message, true); }
}

export async function machineAppearance(name) {
  let hw;
  try { hw = await machineHw(name); } catch (e) { toast(e.message, true); return; }
  if (hw.console) { toast(`${name} has no desktop (console only)`, true); return; }
  const f = await dialog(`Appearance of ${name}`, `${appearanceFields(hw.theme, hw.background)}
    <p class="muted">Its VMs take it as they start, and running ones at once. Set in the desktop's own settings, so a
      VM keeps it; nothing in its images changes.</p>`, { submit: "Save" });
  if (!f) return;
  const v = { theme: f.aptheme || "", background: f.apsolid ? f.apbg : "picture" };
  try {
    await api(`/machines/${encodeURIComponent(name)}`, { method: "PATCH", body: v });
    toast(`${name}: ${v.theme || "its own"} theme, ${v.background === "picture" ? "its picture as" : v.background} background${(state.targets?.vms || []).find((x) => x.guest === name)?.instances?.some((i) => i.running) ? " (applying to its running VMs)" : ""}`);
    refreshSoon(0);
  } catch (e) { toast(e.message, true); }
}

export async function machineHardware(name) {
  let hw;
  try { hw = await machineHw(name); } catch (e) { toast(e.message, true); return; }
  const f = await dialog(`Hardware of ${name}`, `<div class="hwform">${hwFormHtml(hw)}</div>`,
    { submit: "Save", onOpen: (dlg) => wireHwForm(dlg, hw) });
  if (!f) return;
  const { hardware, disk_bus, nic, video, firmware, qemu_args, network, sound } = f;
  const values = hw.vz ? { ...(network ? { network: network !== "off" } : {}), ...(sound ? { sound: sound === "on" } : {}) }
    : { hardware, disk_bus, nic, video, firmware, qemu_args, ...(network ? { network: network !== "off" } : {}) };
  if (await saveHardware(name, values)) refreshSoon(0);
}
// The VM page's Hardware tab: the machine's settings (Save pinned at the top), and what this
// VM runs with.
export async function hwPane(i, el) {
  let hw;
  try { hw = await machineHw(i.guest); } catch (e) { el.innerHTML = `<p class="muted">${esc(e.message)}</p>`; return; }
  const buttons = hw.editable ? `<div class="row hwbtns">${i.running ? btn("Save and restart", { hwsave: "restart", title: `Save, then shut ${i.ref} down cleanly and start it again with them` }, "primary") : ""}
      ${btn("Save", { hwsave: "1", title: `For ${i.guest}'s VMs from their next start` }, i.running ? "" : "primary")}</div>`
    : `<span class="muted">${esc(i.guest)} is built in: its hardware can't be changed here</span>`;
  el.innerHTML = `<form class="hwform hwtab" onsubmit="return false">${hwFormHtml(hw, i, buttons)}</form>`;
  const form = el.querySelector(".hwform");
  wireHwForm(form, hw);
  showRun(i.guest, i.instance, form.querySelector(".hwrun"));
  form.querySelectorAll("[data-hwsave]").forEach((b) => b.addEventListener("click", async () => {
    form.querySelectorAll(".hwbtns button").forEach((x) => { x.disabled = true; });
    const restart = b.dataset.hwsave === "restart";
    await saveHardware(i.guest, readHwForm(form), i, restart);
    if (!restart) hwPane(i, el);           // a restart redraws the page when the VM comes back
  }));
}

// The VM page's Network tab (netwatch.py): what the guest sends and gets back, per destination,
// and its DNS lookups. Watching starts when the tab is first shown (headers only, while the VM
// runs; a VM whose network is blocked is watched from boot). Recording whole packets to a pcap
// file, to download, is separate and only on asking.
const NET_STATE = { answered: ["answered", "ok"], refused: ["refused", "warn"], "no answer": ["no answer", "bad"],
  "in only": ["in only", ""], failed: ["failed", "warn"], "not sent": ["not sent", "bad"], cached: ["cached", ""],
  "local resolver": ["local resolver", ""] };
const NET_STATE_HINT = { "not sent": "Tried inside the guest, never on the wire (no route, a blocked network, or refused there)",
  cached: "Looked up by the program, answered from the guest's cache", "local resolver": "Sent to the guest's own resolver, which asks on" };
// Who made it (a traced guest): name (pid), its parents in the tooltip.
const netProcs = (ps) => (ps?.length ? ps.slice(0, 3).map((p) => `<span title="${esc([`${p.comm} (pid ${p.pid})`, p.parent, ...(p.ancestors || [p.grandparent])].filter((x) => x && x !== "?").join(" ← "))}">${esc(p.comm)}</span>`).join(", ")
  + (ps.length > 3 ? ` <span class="muted">+${ps.length - 3}</span>` : "") : '<span class="muted">—</span>');
const NET_KIND = { internet: "Internet", host: "This computer", dns: "DNS", wjtest: "wjtest's own", setup: "Network setup" };
export async function netPane(i, el) {
  const p = `/instances/${encodeURIComponent(i.guest)}/${encodeURIComponent(i.instance)}/net`;
  const pane = el.closest(".pane");
  let x = null, all = false, sys = false, userStopped = false, busy = false, autoFor = null, idleRestarted = false;
  const when = (t) => (t ? new Date(t * 1000).toLocaleTimeString() : "");
  const VIA = { tls: "the name the guest asked the server for (TLS)", http: "the name the guest asked the server for (HTTP's Host)",
    dns: "the name a lookup gave this address (it may be one of several names of a shared server)" };
  const dest = (f) => `${f.name ? `<strong title="${esc(VIA[f.name_via] || "")}">${esc(f.name)}</strong> <span class="muted mono">${esc(f.addr)}</span>` : `<span class="mono">${esc(f.addr)}</span>`}`;
  const state = (k) => { const [l, c] = NET_STATE[k] || [k, ""]; return NET_STATE_HINT[k] ? `<span title="${esc(NET_STATE_HINT[k])}">${badge(l, c)}</span>` : badge(l, c); };
  const act = async (action) => {
    busy = true;
    try { x = await api(`${p}/${action}`, { method: "POST" }); } catch (e) { toast(e.message, true); }
    busy = false;
    draw();
  };
  const draw = () => {
    if (!x || !el.isConnected) return;
    const dot = document.querySelector('#tabbar [data-tab="network"] .tdot');
    const procs = x.procs ? (x.procs.state === "running" ? "" : x.procs.state === "starting" ? '<span class="muted">tracing processes…</span>'
      : `<span class="muted" title="${esc(x.procs.error || "")}">processes not traced${x.procs.state === "unavailable" ? ": no bpftrace in the guest" : ""}</span>`) : "";
    const tried = x.flows.filter((f) => f.kind !== "wjtest" && f.kind !== "setup" && !f.system && ["no answer", "not sent"].includes(f.state)).length
      + x.lookups.filter((l) => !l.system && l.state === "no answer").length;
    if (dot) { dot.className = `tdot ${x.watching ? (tried ? "warn" : "ok") : ""}`; dot.title = x.watching ? `Watching${tried ? `: ${tried} unanswered` : ""}` : "Not watching"; }
    // wjtest's own and the network's setting up, and the system's own (time, updates,
    // certificate checks, telemetry: netwatch.classify), each shown only on asking.
    const quiet = (f) => ["wjtest", "setup"].includes(f.kind);
    const flows = x.flows.filter((f) => (all || !quiet(f)) && (sys || !f.system));
    const lookups = x.lookups.filter((l) => sys || !l.system);
    const hidden = x.flows.filter(quiet).length;
    const sysN = x.flows.filter((f) => f.system).length + x.lookups.filter((l) => l.system).length;
    const watchLine = x.running
      ? x.watching ? `Watching since ${when(x.started)} · ${x.packets} packet${x.packets === 1 ? "" : "s"} ${btn("Stop watching", { netact: "unwatch" })}`
        : `${x.error ? `<span class="bad">${esc(x.error)}</span> ` : x.idle ? '<span class="muted">Stopped: nobody looked for 15 minutes.</span> ' : "Not watching. "}${btn("Watch", { netact: "watch", title: "Its packets' headers, summed up here while it runs" }, "primary")}`
      : `<span class="muted">${i.ref} isn't running${x.packets ? `: what it did when it last ran, as watched then` : ""}.</span>`;
    const rec = x.recording ? (() => { const r = x.recordings.find((y) => y.name === x.recording); return `${badge("recording", "live")} <span class="mono">${esc(x.recording)}</span> ${r ? `<span class="muted">${sizeTxt(r.size)}</span>` : ""} ${btn("Stop recording", { netact: "unrecord" })}`; })()
      : x.running ? btn("Record packets…", { netact: "record", title: "Whole packets to a pcap file (for Wireshark) until stopped or the VM stops" }) : "";
    el.innerHTML = `<div class="row" style="flex-wrap:wrap;gap:8px 14px">
        <span>Network ${x.network ? badge("allowed", "ok") : `<span title="Blocked in the machine's hardware: what it tries gets no answer">${badge("blocked", "warn")}</span>`}</span>
        <span>${watchLine}</span>${procs ? `<span>${procs}</span>` : ""}<div class="spacer"></div><span>${rec}</span></div>
      <h3 style="margin:14px 0 6px">Connections <span class="muted asmall">${flows.length}${sysN ? ` · <label title="Time, updates, certificate checks, telemetry: known system processes and hosts"><input type="checkbox" data-netsys${sys ? " checked" : ""}> show the system's own (${sysN})</label>` : ""}${hidden ? ` · <label><input type="checkbox" data-netall${all ? " checked" : ""}> show ${hidden} of wjtest's own and network setup</label>` : ""}</span></h3>
      ${flows.length ? `<div class="scroll"><table class="df-table"><thead><tr><th>Destination</th><th>Port</th><th>What</th>${x.procs ? "<th>Process</th>" : ""}<th class="num">Packets out / in</th><th class="num">Data out / in</th><th>First</th><th>Last</th><th></th></tr></thead><tbody>
        ${flows.map((f) => `<tr><td>${dest(f)}${f.inbound ? ' <span class="muted">(in)</span>' : ""}</td><td class="mono">${f.proto}${f.port != null ? `/${f.port}` : ""}</td>
          <td class="muted">${NET_KIND[f.kind] || f.kind}</td>${x.procs ? `<td>${netProcs(f.processes)}</td>` : ""}<td class="num">${f.out_packets} / ${f.in_packets}</td>
          <td class="num">${sizeTxt(f.out_bytes)} / ${sizeTxt(f.in_bytes)}</td><td class="muted">${when(f.first)}</td><td class="muted">${when(f.last)}</td>
          <td>${state(f.state)}${f.attempts > 1 && f.state !== "answered" ? ` <span class="muted asmall">×${f.attempts}</span>` : ""}</td></tr>`).join("")}</tbody></table></div>`
        : `<p class="muted">${x.watching ? "Nothing yet." : "Nothing seen."}</p>`}
      <h3 style="margin:14px 0 6px">DNS lookups <span class="muted asmall">${lookups.length}</span></h3>
      ${lookups.length ? `<div class="scroll"><table class="df-table"><thead><tr><th>Name</th><th>Type</th>${x.procs ? "<th>Process</th>" : ""}<th class="num">Asked</th><th>Addresses</th><th>Last</th><th></th></tr></thead><tbody>
        ${lookups.map((l) => `<tr><td class="mono">${esc(l.name)}</td><td class="muted"${l.mdns ? ' title="Multicast DNS: asked of the local network, not a DNS server"' : ""}>${esc(l.type)}${l.mdns ? " · mDNS" : ""}</td>${x.procs ? `<td>${netProcs(l.processes)}</td>` : ""}<td class="num">${l.asked}</td>
          <td class="mono muted">${esc(l.addrs.join(", "))}</td><td class="muted">${when(l.last)}</td><td>${state(l.state)}</td></tr>`).join("")}</tbody></table></div>`
        : '<p class="muted">None.</p>'}
      ${x.recordings.length ? `<h3 style="margin:14px 0 6px">Recordings</h3><table class="df-table"><tbody>
        ${x.recordings.map((r) => `<tr><td class="mono">${esc(r.name)}</td><td class="num">${sizeTxt(r.size)}</td><td class="muted">${new Date(r.modified * 1000).toLocaleString()}</td>
          <td class="acts"><div class="row"><a href="${API}${state.base}${p}/recordings/${encodeURIComponent(r.name)}" download>Download</a>
          ${r.name === x.recording ? "" : holdBtn("Delete", { netdel: r.name, title: "Deletes this recording." })}</div></td></tr>`).join("")}</tbody></table>` : ""}
      <p class="muted asmall" style="margin-top:12px">From the packets' headers as QEMU passes them on: what the guest sends is seen even when its network is blocked.
        Names come from the guest's own DNS lookups. ${x.procs ? "Processes are traced inside the guest (bpftrace): who connected, who looked a name up. " : ""}Watching stops when the VM stops.</p>`;
    el.querySelectorAll("[data-netact]").forEach((b) => b.addEventListener("click", () => {
      if (b.dataset.netact === "unwatch") userStopped = true;
      if (b.dataset.netact === "watch") userStopped = false;
      act(b.dataset.netact);
    }));
    el.querySelector("[data-netall]")?.addEventListener("change", (ev) => { all = ev.target.checked; draw(); });
    el.querySelector("[data-netsys]")?.addEventListener("change", (ev) => { sys = ev.target.checked; draw(); });
    el.querySelectorAll("[data-netdel]").forEach((b) => b.addEventListener("click", async () => {
      try { await api(`${p}/recordings/${encodeURIComponent(b.dataset.netdel)}`, { method: "DELETE" }); } catch (e) { toast(e.message, true); }
      tick(true);
    }));
  };
  // Read again every 2 s while the tab shows; the first time it shows on a running VM, watching starts.
  const tab = state.ctx;                   // a Running tab's page: hidden, it waits, then goes on
  const tick = async (force = false) => {
    if (!el.isConnected) {
      if (tab && tabCtx.get(tab.key) === tab && !tab.stale) setTimeout(tick, 2000);
      return;
    }
    if ((force || !pane.hidden) && !busy) {
      try {
        x = await api(p);
        // Once per run of the VM (a stopped watch, or one that failed, isn't started again), and
        // again after one that stopped because nobody looked.
        if (!x.watching && x.running && !userStopped && !pane.hidden && (autoFor !== x.booted || (x.idle && !idleRestarted))) {
          if (x.idle) idleRestarted = true;
          autoFor = x.booted; await act("watch");
        } else { if (x.watching) idleRestarted = false; draw(); }
      } catch (e) { el.innerHTML = `<p class="muted">${esc(e.message)}</p>`; }
    }
    setTimeout(tick, 2000);
  };
  tick(true);
}

// The VM page's Tools tab: whether wjtest's tools are in this VM (checked over SSH), with the
// tab's dot saying so at a glance: green ok, yellow needs updating or attention, red not there.
// Not there: how to install them, the command to copy or type into the VM's screen.
export let pageRfb = null;
const TOOLS_DOT = { ok: "ok", outdated: "warn", attention: "warn", missing: "bad", stopped: "" };
export async function toolsPane(i, el) {
  let t;
  try { t = await api(`/instances/${encodeURIComponent(i.guest)}/${encodeURIComponent(i.instance)}/tools`); } catch (e) {
    el.innerHTML = `<p class="muted">${esc(e.message)}</p>`;
    return;
  }
  if (!el.isConnected) return;
  const dot = document.querySelector('#tabbar [data-tab="tools"] .tdot');
  if (dot) { dot.className = `tdot ${TOOLS_DOT[t.status] || ""}`; dot.title = `wjtest tools: ${t.status}`; }
  const rec = t.record || {};
  const what = [rec.name || rec.id, rec.package_manager].filter(Boolean).map(esc).join(" · ");
  const canType = i.running && i.input && i.vnc;
  const line = (label, cmd) => `<div class="tline"><div class="muted asmall">${label}</div><div class="row"><code class="mono">${esc(cmd)}</code>
    ${btn("Copy", { tcopy: cmd })}${canType ? btn("Type into screen", { ttype: cmd, title: "Types it into the VM's screen, without Enter: check it there, then press Enter" }) : ""}</div></div>`;
  const commands = t.windows ? line("In an elevated PowerShell", t.lines.windows)
    : `${line("As root, or a user with sudo", t.lines.linux)}${line("Without curl or sudo", t.lines.linux_wget)}`;
  const steps = `<ol class="tsteps">
      <li>Install the system onto the disk and boot into it.${t.boots_iso ? ` <span class="muted">Not on the live CD's own session: the command refuses it, since nothing there would be kept.</span>` : ""}</li>
      <li>Log in on its screen ${t.windows ? "and open an elevated PowerShell" : "as root (or a user with sudo), on a console or in a terminal"}. It needs its network (DHCP).</li>
      <li>Run the command: Copy it, or Type into screen and press Enter there.${canType ? "" : i.running ? ' <span class="muted">(Typing needs control of the screen.)</span>' : ""}</li></ol>
    ${commands}
    <p class="muted asmall">It creates the <code>tester</code> user with wjtest's SSH key and sudo, and starts an SSH server: wjtest can then reach the VM (Terminal, <code>wjtest ssh</code>, <code>wjtest run</code>). The VM keeps running; this tab turns green when it's done.</p>`;
  const head = (cls, title, sub) => `<div class="thead">${badge(title, cls)}${sub ? `<span class="muted">${sub}</span>` : ""}<div class="spacer"></div>${btn("Check again", { tcheck: "1" })}</div>`;
  let body;
  if (t.status === "ok") {
    body = `${head("ok", "installed", t.built_in && !t.record ? "built into this machine" : what || "wjtest can reach this VM")}
      <p class="muted">wjtest reaches it over SSH as <code>tester</code>${rec.installed ? ` · installed ${esc(rec.installed.replace("T", " "))}` : ""}.</p>
      ${i.input ? `<div class="row">${btn("Open a terminal", { tterm: "1" })}</div>` : ""}`;
  } else if (t.status === "outdated") {
    body = `${head("warn", "needs updating", `${what ? `${what} · ` : ""}an older version of the tools`)}
      <p class="muted">wjtest can update them itself, over SSH: the VM keeps running.</p>
      <div class="row">${btn("Update", { tupdate: "1" }, "primary")}</div>`;
  } else if (t.status === "attention") {
    body = `${head("warn", "not answering", t.record ? `installed${what ? ` (${what})` : ""}, but SSH doesn't answer` : "this machine has them, but SSH doesn't answer")}
      <p class="muted">Still booting? Give it a moment. Otherwise its SSH server may be stopped, or the key changed: running the command again in it repairs both.</p>${commands}`;
  } else if (t.status === "missing") {
    body = `${head("bad", "not installed", "wjtest can't reach this VM: its screen only")}${steps}`;
  } else {
    body = `${head("", "stopped", t.record ? `tools installed${what ? ` (${what})` : ""}` : t.built_in ? "this machine has them built in" : "no tools installed yet")}
      <p class="muted">Start the VM to check them${t.record || t.built_in ? "" : " or install them"}.</p>`;
  }
  el.innerHTML = `<div class="tpane">${body}</div>`;
  el.onclick = async (ev) => {
    const b = ev.target.closest("button");
    if (!b) return;
    const d = b.dataset;
    if (d.tcopy) await copyText(d.tcopy);
    if (d.ttype && !pageRfb) toast("No screen here to type into (hidden, or in a window of its own): Copy, then paste it there", true);
    if (d.ttype && pageRfb) { typeInto(pageRfb, d.ttype); pageRfb.focus(); toast("typed into its screen: check it there, then press Enter"); }
    if (d.tcheck) { b.disabled = true; await toolsPane(i, el); }
    if (d.tterm) document.getElementById("addterm")?.click();
    if (d.tupdate) {
      b.disabled = true;
      try {
        const job = await api(`/instances/${encodeURIComponent(i.guest)}/${encodeURIComponent(i.instance)}/tools/update`, { method: "POST" });
        streamLog(job.id, document.getElementById("log"));
        await waitJob(job.id);
      } catch (e) { toast(e.message, true); }
      showTab("tools");
      await toolsPane(i, el);
    }
  };
  // Not there yet while it runs: looked at again every few seconds (the command may be running).
  clearTimeout(el._recheck);
  if (i.running && t.status !== "ok" && t.status !== "outdated") {
    el._recheck = setTimeout(() => { if (el.isConnected) toolsPane(i, el); }, 5000);
    state.cleanup.push(() => clearTimeout(el._recheck));
  }
}

// How a VM was last started: its hardware, and QEMU's command line (one option a line) under it.
async function showRun(guest, inst, el) {
  let r;
  try { r = await api(`/instances/${encodeURIComponent(guest)}/${encodeURIComponent(inst)}/run`); } catch (e) {
    el.innerHTML = `<span class="muted">${esc(e.message)}</span>`;
    return;
  }
  const label = (k, v) => ([...(HW_PARTS[k]?.[1] || []), ...(k === "firmware" ? HW_FIRMWARE : [])].find(([x]) => x === v)?.[1] || v || "");
  const text = (r.cmd || []).map(shq).join(" ").replace(/ (?=-[a-z])/g, " \\\n  ");
  if (r.provider === "vz") {     // a macOS VM: Virtualization.framework's, no QEMU command line
    el.innerHTML = `<p class="muted">${r.running ? "Running with" : "Last started with"}: ${r.sound ? "a sound card" : "no sound card"}
      · ${esc(r.memory || "")} · ${esc(r.cpus || "")} CPUs</p>`;
    return;
  }
  el.innerHTML = `<details class="qcmd"><summary>${r.running ? "Running with" : "Last started with"}: <span class="muted">${esc(label("disk_bus", r.disk_bus))}
      · ${esc(label("nic", r.nic))} · ${esc(label("video", r.video))} · ${esc(label("firmware", r.firmware))} · ${esc(r.memory || "")} · ${esc(r.cpus || "")} CPUs${r.qemu_args ? " · extra arguments" : ""}</span></summary>
    ${r.cmd ? `<div class="row qcmdhead"><strong>QEMU command line</strong>${btn("Copy", { qcopy: "1" }, "small")}</div><pre class="log">${esc(text)}</pre>` : ""}</details>`;
  el.querySelector("[data-qcopy]")?.addEventListener("click", (ev) => { ev.preventDefault(); copyText((r.cmd || []).map(shq).join(" ")); });
}

// The Start dialog's "separate window": as last chosen in this browser (headless at first).
const startWindow = () => { try { return localStorage.getItem("wjtest.startWindow") === "1"; } catch (_) { return false; } };
export async function startVm(guest, spec, iso) {
  const g = (state.targets?.vms || []).find((v) => v.guest === guest) || {};
  const gbDefault = g.mem_mb ? Math.round(g.mem_mb / 1024) : 6;
  // Started from an ISO row: the ISO boots first, on a disk of the machine (its base by default).
  const isoFile = iso && (g.disks || []).find((x) => x.id === `source:${iso}`)?.files?.find((f) => /\.iso$/i.test(f.file))?.file;
  const disks = iso ? (g.disks || []).filter((x) => x.spec && !x.failed && !x.incomplete && !x.missing) : [];
  const diskName = (x) => `${x.kind === "base" ? "base" : x.kind === "setup" ? "setup" : "layer"} ${x.key || x.version}${x.current ? " (current)" : ""}`;
  const lifeOpt = (v, label, hint, checked) => `<label class="opt"><input type="radio" name="life" value="${v}"${checked ? " checked" : ""}>
    <span><strong>${label}</strong><br><small class="muted">${hint}</small></span></label>`;
  const f = await dialog(iso ? `Start a VM from ${isoFile || "its ISO"}` : `Start a VM on ${spec}`, `
    ${iso ? `<p class="muted">A separate VM that boots <code>${esc(isoFile || iso)}</code> first (the disk after it, and
      the ISO stays attached while the VM lives). What it writes goes to its own disk; the disk it starts on never changes.</p>
      ${field("Disk", `<select name="on">${disks.map((x) => `<option value="${esc(x.spec)}"${x.spec === spec ? " selected" : ""}>${esc(diskName(x))}</option>`).join("")}</select>`,
        "the VM's own disk is made on this one")}`
    : `<p class="muted">A separate VM on <code>${esc(guest)}</code>'s <code>${esc(spec)}</code> layer. What it writes goes
      to its own disk; the layer never changes.</p>`}
    ${field("Name", `<input name="name" placeholder="dbg-…  (left empty: a name is made up)" pattern="[a-z0-9][a-z0-9\\-]{0,31}" autocomplete="off">`,
      g.instances && !g.instances.some((x) => x.instance === "default") && !state.where
        ? `<code>default</code> makes it the VM the machine's bare name means (<code>wjtest ssh ${esc(guest)}</code>)` : "")}
    <div class="fld"><span>Lifetime</span><div class="opts">
      ${lifeOpt("temporary", "Temporary", "like a lease: deleted when released, or after 30 min idle", true)}
      ${lifeOpt("kept", "Kept", "stays, stopped or running, until discarded", false)}
      ${lifeOpt("readonly", "Read-only", "keeps nothing: what it writes is gone when it stops", false)}</div></div>
    ${state.where ? "" : `<label class="opt"><input type="checkbox" name="window"${startWindow() ? " checked" : ""}><span>Open in a separate window on this desktop
      ${infoTip("<p>Smoother graphics, and sound. Unticked, it's shown here in the browser, where it can be popped out or made full screen.</p>")}</span></label>`}
    ${field("Memory", `<span class="row"><input name="memory" type="number" min="1" max="${Math.floor((state.targets?.capacity_mb || 8192) / 1024)}" value="${gbDefault}"> GiB</span>`)}
    ${g.netwatch ? `<label class="opt"><input type="checkbox" name="netwatch"><span>Watch its network from boot
      ${infoTip("<p>Its Network tab then has everything it sent from the start, and keeps watching while it runs, whether or not anyone looks.</p><p>Unticked, watching starts when the tab is first opened.</p>")}</span></label>` : ""}`,
  { submit: "Start" });
  if (!f) return;
  if (!state.where) { try { localStorage.setItem("wjtest.startWindow", f.window ? "1" : ""); } catch (_) { /* no storage */ } }
  try {
    const l = await api(`/instances/${encodeURIComponent(guest)}`, { method: "POST",
      body: { on: f.on || spec, name: f.name, life: f.life, display: !state.where && f.window ? "window" : "headless", memory_mb: Math.round(Number(f.memory) * 1024),
        ...(iso ? { iso } : {}), ...(f.netwatch ? { netwatch: true } : {}) } });
    toast(`${l.ref}: ${l.state}${l.position ? ` (#${l.position} in the queue)` : ""}`);
    const [gg, ii] = l.ref.split("/");
    location.hash = link(`running/vm/${gg}/${ii}`);
  } catch (e) { toast(e.message, true); }
}

export async function saveLayer(d, checkpoint) {
  const ref = `${d.guest}/${d.inst}`;
  const f = await dialog(checkpoint ? `Checkpoint the disk of ${ref}` : `Save ${ref} as a layer`, `
    ${checkpoint ? `<p class="muted" style="margin-bottom:6px">Its disk as it is now becomes a saved layer; the VM carries on, on top of it.
      The guest's file systems are frozen for a moment while it's taken.</p>
      <p class="anote dsknote"><strong>Only the disk is saved, not memory.</strong> A VM started on this layer boots fresh, like a computer
      switched on: running programs, unsaved work and anything that lives only in memory aren't in it (a live CD's whole session is).</p>`
    : `<p class="muted">${d.running ? "The VM shuts down cleanly, and its disk becomes a saved layer that other VMs can start on."
      : "Its disk becomes a saved layer that other VMs can start on."}</p>`}
    ${field("Name", '<input name="name" required pattern="[a-z0-9][a-z0-9_.\\-]{0,80}" placeholder="login-fix" autocomplete="off">', "lowercase letters, digits, . _ -")}
    ${field("Note", '<input name="note" placeholder="what is in it" autocomplete="off">')}
    ${checkpoint ? "" : `<label class="opt"><input type="checkbox" name="cont" checked><span>Start it again on the new layer</span></label>`}`,
  { submit: checkpoint ? "Checkpoint disk" : "Save" });
  if (!f) return;
  try {
    const job = await api(`/instances/${d.guest}/${d.inst}/${checkpoint ? "checkpoint" : "save-layer"}`, { method: "POST",
      body: { name: f.name, note: f.note, continue: !!f.cont } });
    toast(`${job.id} ${checkpoint ? "disk checkpoint of" : "save"} ${ref} as ${job.layer}`);
    const log = document.getElementById("log");
    if (log && state.view === "instance") streamLog(job.id, log);
    // How it ended, wherever the user is by then: a failure would otherwise only be in Activity.
    const j = await waitJob(job.id);
    if (j.state === "done") toast(`${job.layer} saved${checkpoint ? " (its disk; not memory)" : ""}: under ${d.guest}'s disks on the Machines page`);
    else {
      const why = String(await api(`/jobs/${job.id}/log`).catch(() => "")).replace(/\x1b\[[0-9;]*m/g, "").trim().split("\n").pop();
      toast(`${checkpoint ? "Disk checkpoint" : "Save"} of ${ref} ${j.state}${why ? `: ${why}` : ""}`, true);
    }
  } catch (e) { toast(e.message, true); }
}

// One disk in detail, in tabs: Overview (what it is, what it stands on and what stands on it),
// Files (looking inside, comparing, exporting), Settings (its label, its VMs' network, a saved
// layer's name, note and expiry), Packages and Log (its console log and record). The tab last
// shown opens again; `tab` asks for one (the saved layer's Edit… opens Settings).
const DISK_TAB = "wjtest.diskTab";
// A details dialog in tabs (a disk's, a Docker image's): a fixed size whatever the tab, a
// summary line and the tabs on top, each tab scrolling under them. tabs: [key, label, html];
// the one shown last (kept under `memo`) opens again unless `tab` asks for another. Copy
// buttons (data-dcopy) and Enter in a setting (saving it: [data-dsave]) work by themselves;
// onClick(ev, dlg) gets the other clicks.
export function tabsDialog(title, summary, tabs, { memo, tab = "", onClick = null }) {
  let cur = tab || (() => { try { return localStorage.getItem(memo) || ""; } catch (_) { return ""; } })();
  if (!tabs.some(([k]) => k === cur)) cur = tabs[0][0];
  return dialog(title, `${summary}<nav class="dtabs" role="tablist">${tabs.map(([k, l]) => `<button type="button" role="tab" data-dtab="${k}"${k === cur ? ' class="on" aria-selected="true"' : ""}>${l}</button>`).join("")}</nav>
    <div class="dpanes">${tabs.map(([k, , html]) => `<section class="dpane dpane-${k}" data-dpane="${k}"${k === cur ? "" : " hidden"}>${html}</section>`).join("")}</div>`,
  { submit: "", wide: true, cls: "diskdlg", closeX: true, onOpen: (dlg) => {
    // Enter in a setting saves it (rather than closing the dialog, the form's own default).
    dlg.addEventListener("keydown", (ev) => {
      if (ev.key === "Enter" && ev.target.closest(".dset input")) { ev.preventDefault(); dlg.querySelector("[data-dsave]")?.click(); }
    });
    dlg.addEventListener("click", (ev) => {
      const tb = ev.target.closest("[data-dtab]");
      if (tb) {
        dlg.querySelectorAll("[data-dtab]").forEach((b) => { const on = b === tb; b.classList.toggle("on", on); b.setAttribute("aria-selected", String(on)); });
        dlg.querySelectorAll("[data-dpane]").forEach((p) => { p.hidden = p.dataset.dpane !== tb.dataset.dtab; });
        try { localStorage.setItem(memo, tb.dataset.dtab); } catch (_) { /* no storage */ }
        return;
      }
      const cp = ev.target.closest("[data-dcopy]");
      if (cp) { navigator.clipboard?.writeText(cp.dataset.dcopy).then(() => toast("copied"), () => {}); return; }
      if (ev.target.closest("a[href^='#']")) { dlg.close(); return; }      // a link to another page: there
      if (onClick) onClick(ev, dlg);
    });
  } });
}
export async function diskDetail(guest, id, tab = "") {
  const g = (state.targets?.vms || []).find((v) => v.guest === guest);
  let x;
  try { x = await api(`/disks/${encodeURIComponent(guest)}?id=${encodeURIComponent(id)}`); } catch (e) { toast(e.message, true); return; }
  const n = x.node, st = x.settings || {};
  const all = g ? g.disks : [];
  const byId = new Map(all.map((m) => [m.id, m]));
  const name = (m) => m.kind === "instance" ? `vm ${m.instance}` : m.kind === "base" ? `base ${m.version}` : m.kind === "setup" ? `setup (${m.version})` : m.key || m.id;
  // Another disk of the tree, opening its own details.
  const go = (m) => `<button type="button" class="linkish" data-dgo="${esc(m.id)}">${esc(name(m))}</button>${m.label ? ` <span class="muted">${esc(m.label)}</span>` : ""}`;
  const chain = [];
  for (let p = byId.get(n.parent); p && p.kind !== "source"; p = byId.get(p.parent)) chain.push(p);
  const kids = new Map();
  all.forEach((m) => { if (!kids.has(m.parent)) kids.set(m.parent, []); kids.get(m.parent).push(m); });
  const deps = below(n, kids);
  const direct = kids.get(n.id) || [];
  const freed = [n, ...deps].reduce((a, m) => a + (m.bytes || 0), 0);
  const vm = n.kind === "instance" ? (g?.instances || []).find((i) => i.instance === n.instance) : null;
  const others = all.filter((m) => m.id !== n.id && m.path && m.kind !== "source");
  const fromName = (f) => (!f ? "the machine" : f.kind === "base" ? `base ${f.name}` : f.kind === "setup" ? `setup (${f.name})` : f.name);
  const onOff = (v) => (v ? "on" : "off");

  const overview = `<table class="kv"><tbody>
      ${n.spec ? `<tr><th>Start on it as</th><td><code>${esc(n.spec)}</code> <button type="button" class="ecopy" data-dcopy="${esc(n.spec)}" title="Copy">Copy</button></td></tr>` : ""}
      <tr><th>Size</th><td>${gb(n.bytes || 0)} on disk${x.virtual_bytes ? ` <span class="muted">· the guest sees ${gb(x.virtual_bytes)}</span>` : ""}</td></tr>
      <tr><th>Stands on</th><td>${chain.length ? chain.map((m) => `${go(m)} <span class="muted">(${gb(m.bytes || 0)})</span>`).join(" → ") : '<span class="muted">nothing: a full disk</span>'}</td></tr>
      <tr><th>On it</th><td>${direct.length ? direct.map(go).join(", ") : '<span class="muted">nothing</span>'}${deps.length ? `<br><span class="muted">deleting it and the ${deps.length} disk${deps.length === 1 ? "" : "s"} on it frees ${gb(freed)}</span>` : ""}</td></tr>
      ${st.in_force || st.inherited ? `<tr><th>Network</th><td>${st.in_force ? `${onOff(st.in_force.network)} <span class="muted">· from ${esc(fromName(st.from?.network))}</span>`
        : "network" in (st.own || {}) ? `${onOff(st.own.network)} <span class="muted">· set here</span>` : `${onOff(st.inherited.network)} <span class="muted">· from ${esc(fromName(st.from?.network))}</span>`}</td></tr>` : ""}
      ${n.owner ? `<tr><th>Owner</th><td>${esc(n.owner)}</td></tr>` : ""}
      ${layerPins(x.record?.tools)}
      ${n.note ? `<tr><th>Note</th><td>${esc(n.note)}</td></tr>` : ""}
      ${n.consistency ? `<tr><th>Saved</th><td>${esc(n.consistency)}${n.saved_from ? ` from ${esc(n.saved_from)}` : ""}</td></tr>` : ""}
      ${n.expires ? `<tr><th>Expires</th><td>${esc(n.expires)}</td></tr>` : ""}
      ${n.life ? `<tr><th>Lifetime</th><td>${esc(n.life)}</td></tr>` : ""}
      <tr><th>File</th><td class="dfile"><code>${esc(n.path || "none yet")}</code>${n.path ? ` <button type="button" class="ecopy" data-dcopy="${esc(n.path)}" title="Copy the path">Copy</button>` : ""}</td></tr>
    </tbody></table>`;

  // Looking inside it (libguestfs) and exporting it; a VM's disk only while it is stopped.
  const files = !n.path ? '<p class="muted">No file yet: it is made when the VM first starts.</p>'
    : vm && vm.running ? '<p class="muted">Files, diffs and export: stop the VM first (or checkpoint it and look at the checkpoint).</p>'
      : `<div class="dtools">
        <div class="dtool"><button type="button" data-tool="browse">Browse files</button><span class="muted">its files, read-only, without starting it</span></div>
        ${chain.length ? `<div class="dtool"><button type="button" data-tool="diff">Diff with parent</button><span class="muted">what it changed on ${esc(name(chain[0]))}</span></div>` : ""}
        ${others.length ? `<div class="dtool"><button type="button" data-tool="compare">Compare with</button><select data-tool-other>${others.map((m) => `<option value="${esc(m.id)}">${esc(name(m))}</option>`).join("")}</select></div>` : ""}
        <div class="dtool"><button type="button" data-tool="export">Export…</button><span class="muted">as one disk file (qcow2, raw, VMDK, VHDX…), with what it stands on</span></div></div>`;

  // Its own settings, each against what it would be without (the disks under it, else the machine).
  let settings = "";
  if (st.editable) {
    const own = st.own || {};
    const net = "network" in own ? (own.network ? "on" : "off") : "inherit";
    const inh = `${onOff(st.inherited.network)}, from ${fromName(st.from?.network)}`;
    settings = `<div class="dset">
      ${st.renamable ? field("Name", `<input name="dname" value="${esc(n.key)}" required pattern="[a-z0-9][a-z0-9_.\\-]{0,80}" autocomplete="off">`,
        "what VMs and scripts start on it by (lowercase letters, digits, . _ -); the VMs and layers on it follow a new one")
        : `<div class="fld"><span>Name</span><div><code>${esc(n.spec || name(n))}</code></div><small class="muted">${n.kind === "project" ? "a project layer's: from its project and what it builds" : "wjtest's version name"}: give it a label instead</small></div>`}
      ${field("Label", `<input name="dlabel" value="${esc(own.label || "")}" maxlength="80" placeholder="${esc(name(n))}" autocomplete="off">`, "shown beside its name here and on the Machines page")}
      <div class="fld"><span>Network</span><div class="seg" id="dnet">${[["inherit", `Inherit (${onOff(st.inherited.network)})`], ["on", "On"], ["off", "Off"]].map(([v, l]) =>
        `<label><input type="radio" name="dnet" value="${v}"${v === net ? " checked" : ""}>${esc(l)}</label>`).join("")}</div>
        <small class="muted">For the VMs started on it and on what's saved on it, unless one of those says otherwise. Off: they reach neither this computer nor the network, only SSH. Inherited: ${esc(inh)}.</small></div>
      ${n.kind === "saved" ? `${field("Note", `<input name="dnote" value="${esc(n.note || "")}" maxlength="500" autocomplete="off">`)}
        ${field("Expires", `<input name="dexpires" type="date" value="${esc(n.expires || "")}">`, "after this date, Remove unused images deletes it if nothing uses it; empty: never")}` : ""}
      </div><div class="dfoot"><span class="muted">Changes apply from each VM's next start.</span><div class="spacer"></div><button type="button" class="primary" data-dsave="1">Save settings</button></div>`;
  } else if (st.in_force) {
    settings = `<table class="kv"><tbody><tr><th>Network</th><td>${onOff(st.in_force.network)} <span class="muted">· from ${esc(fromName(st.from?.network))}</span></td></tr></tbody></table>
      <p class="muted">A VM takes its settings from the disks it stands on, else from its machine (its menu: Hardware…). Set them on ${chain.length ? go(chain[0]) : "the layer it stands on"}.</p>`;
  }

  const rec = x.record ? `<details><summary>Record</summary><pre class="log">${esc(JSON.stringify(x.record, null, 2))}</pre></details>` : "";
  const log = x.log_tail ? `<div class="muted asmall dlogname" title="${esc(x.log)}">${esc(x.log)}, the end</div><pre class="log dlog">${esc(x.log_tail)}</pre>` : "";
  const tabs = [["overview", "Overview", overview], ["files", "Files", files], settings ? ["settings", "Settings", settings] : null,
    x.packages || x.record?.tools ? ["packages", "Packages", layerContents(x.record) + (x.packages ? packagesHtml(x.packages).replace("<details>", x.record?.tools ? "<details>" : "<details open>").replace("<summary>Packages ", `<summary>${x.record?.tools ? "What its installers put in" : "Packages"} `) : "")] : null,
    log || rec ? ["log", "Log", `${log || '<p class="muted">No console log.</p>'}${rec}`] : null].filter(Boolean);
  const title = `${guest}: ${name(n)}`;
  // What it is at a glance, above the tabs: its kind, label, state and size.
  const badgeNow = n.kind === "instance" ? (vm?.running ? badge("running", "live") : "") : n.current ? badge("current", "ok")
    : n.failed ? badge("failed", "bad") : n.incomplete ? badge("unfinished", "warn") : "";
  const summary = `<div class="dsum">${kindTag(n.kind === "project" ? "layer" : n.kind, n.kind === "instance" ? "vm" : undefined)}
    ${n.label ? `<span class="dsumlabel">${esc(n.label)}</span>` : ""}${badgeNow}
    <span class="spacer"></span><span class="muted">${gb(n.bytes || 0)}${n.owner ? ` · ${esc(n.owner)}` : ""}</span></div>`;
  await tabsDialog(title, summary, tabs, { memo: DISK_TAB, tab, onClick: async (ev, dlg) => {
    const other = ev.target.closest("[data-dgo]");
    if (other) { dlg.close(); diskDetail(guest, other.dataset.dgo); return; }
    if (ev.target.closest("[data-dsave]")) {
      const nameIn = dlg.querySelector("[name=dname]");
      if (nameIn && !nameIn.reportValidity()) return;
      const body = { spec: st.spec, label: dlg.querySelector("[name=dlabel]").value.trim() || null };
      const net = dlg.querySelector("[name=dnet]:checked")?.value || "inherit";
      body.network = net === "inherit" ? null : net === "on";
      if (n.kind === "saved") {
        body.note = dlg.querySelector("[name=dnote]").value;
        body.expires = dlg.querySelector("[name=dexpires]").value || null;
      }
      try {
        await api(`/disks/${encodeURIComponent(guest)}/settings`, { method: "PATCH", body });
        const to = nameIn ? nameIn.value.trim().toLowerCase() : "";
        if (to && to !== n.key) {
          const r = await api(`/layers/${encodeURIComponent(guest)}/${encodeURIComponent(n.key)}/rename`, { method: "POST", body: { name: to } });
          toast(`${n.key} is now ${r.key}`);
        } else toast(`${name(n)}: settings saved`);
        dlg.close();
        route();
      } catch (e) { toast(e.message, true); }
      return;
    }
    const t = ev.target.closest("[data-tool]");
    if (!t) return;
    const label = name(n);
    dlg.close();
    if (t.dataset.tool === "browse") browseDisk(guest, n.id, label);
    else if (t.dataset.tool === "diff") diffDisks(guest, n.id, null, label, name(byId.get(n.parent)));
    else if (t.dataset.tool === "compare") {
      const o = dlg.querySelector("[data-tool-other]").value;
      diffDisks(guest, n.id, o, label, name(byId.get(o)));
    } else if (t.dataset.tool === "export") exportDisk(guest, n, label, [n, ...chain].reduce((a, m) => a + (m.bytes || 0), 0));
  } });
}

// What runs once every module is loaded (ui/app.js calls it, in the modules' order).
export function start() {
  // The colour swatch shows with "Solid colour"; the Add page keeps what's chosen across its redraws.
  document.addEventListener("change", (ev) => {
    const c = ev.target.closest?.("input[type=radio][name$=solid]");
    const picker = c?.closest(".lookbg")?.querySelector("input[type=color]");
    if (picker) picker.hidden = !c.value;
    const look = ev.target.closest?.(".alook");
    if (look) addState.look = appearanceValues(look, "nl");
    if (ev.target.id === "f-byhand") addState.byHand = ev.target.checked;
  });
}

// pageRfb as other modules set it (an import can't be assigned to).
export function setPageRfb(value) { pageRfb = value; }
